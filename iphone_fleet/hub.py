"""The hub: finds phones, keeps one worker process per phone, runs the agents and serves the panel."""

import asyncio
import contextlib
import json
import logging
import os
import re
import secrets
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from pathlib import Path

import httpx
import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, JSONResponse, Response, StreamingResponse

from . import agent, llm
from .phones import enable_developer_mode

log = logging.getLogger("hub")
HOME = Path(os.environ.get("IPHONE_FLEET_HOME", Path.home() / ".iphone-fleet"))
WEB = Path(__file__).parent / "web"
MAX_RUNS_KEPT = 300


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Device:
    """A phone, reached through its worker process."""

    def __init__(self, udid, http):
        self.udid, self.http = udid, http
        self.token = secrets.token_hex(16)
        self.port, self.live_port = free_port(), free_port()
        self.state = {"status": "connecting", "detail": "Starting"}
        self.busy = asyncio.Lock()  # one task at a time, the others queue here
        self.process = None

    def start(self):
        (HOME / "logs").mkdir(parents=True, exist_ok=True)
        with open(HOME / "logs" / f"{self.udid}.log", "ab") as logfile:
            self.process = subprocess.Popen(
                [sys.executable, "-m", "iphone_fleet", "worker", self.udid, str(self.port), str(self.live_port)],
                stdin=subprocess.PIPE,
                stdout=logfile,
                stderr=logfile,
                env={**os.environ, "FLEET_TOKEN": self.token},
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )

    def stop(self):
        """Ask the worker to let go of the phone, and kill it if it does not."""
        if not self.process:
            return
        self.process.stdin.close()
        try:
            self.process.wait(15)
        except subprocess.TimeoutExpired:
            self.process.kill()

    async def call(self, method, path, **kw):
        try:
            r = await self.http.request(
                method, f"http://127.0.0.1:{self.port}{path}", headers={"x-fleet-token": self.token}, **kw
            )
        except httpx.HTTPError as e:
            raise HTTPException(503, f"the phone's process does not answer ({type(e).__name__})") from None
        if r.status_code >= 400:
            try:
                detail = r.json()["detail"]
            except Exception:
                detail = r.text[:300]
            if r.status_code == 400:
                raise ValueError(detail)
            raise HTTPException(r.status_code, detail)
        return r

    async def refresh(self):
        if self.process.poll() is not None:
            self.state = {"status": "error", "detail": f"The phone's process stopped, see {HOME / 'logs'}. Restarting"}
            self.port, self.live_port = free_port(), free_port()
            self.start()
            return
        try:
            self.state = (await self.call("GET", "/state", timeout=5)).json()
        except HTTPException:
            pass  # still starting

    async def wait_ready(self, seconds=60):
        deadline = time.monotonic() + seconds
        while self.state["status"] != "ready":
            if time.monotonic() > deadline:
                raise RuntimeError(f"the phone is not ready: {self.state.get('detail')}")
            await asyncio.sleep(0.5)

    # What agent.execute needs
    async def screen(self, long_edge=1280):
        r = await self.call("GET", "/screen", params={"long_edge": long_edge})
        return r.content, (int(r.headers["x-width"]), int(r.headers["x-height"]))

    async def act(self, action):
        await self.call("POST", "/act", json=action)

    async def apps(self):
        return (await self.call("GET", "/apps")).json()


def phone_label(state):
    """Its own name, or the model for the many phones that are just called "iPhone"."""
    name = state.get("name")
    return state.get("model") or name if name == "iPhone" else name


class Hub:
    def __init__(self, demo=0):
        self.demo = [f"demo-{i + 1:02}" for i in range(demo)]
        self.devices, self.runs, self.limits = {}, {}, {}
        self.usb_error = None
        self.http = httpx.AsyncClient(timeout=45, limits=httpx.Limits(max_connections=None))
        self.config_file = HOME / "config.json"
        self.providers = {}
        if self.config_file.exists():
            self.providers = json.loads(self.config_file.read_text(encoding="utf-8"))["providers"]

    def save(self):
        HOME.mkdir(parents=True, exist_ok=True)
        temp = self.config_file.with_suffix(".tmp")
        temp.write_text(json.dumps({"providers": self.providers}, indent=2), encoding="utf-8")
        temp.replace(self.config_file)

    async def connected(self):
        from pymobiledevice3.usbmux import list_devices

        try:
            found = await asyncio.wait_for(list_devices(), 5)
            self.usb_error = None
        except Exception as e:
            log.debug("usbmux: %r", e)
            self.usb_error = "no_usbmux"
            return []
        return [d.serial for d in found if d.connection_type == "USB"]

    async def watch(self):
        """Match the workers to the phones that are plugged in."""
        missing = {}
        while True:
            try:
                present = self.demo or await self.connected()  # a demo never touches a real phone
                for udid in present:
                    missing.pop(udid, None)
                    if udid not in self.devices:
                        device = Device(udid, self.http)
                        device.start()
                        self.devices[udid] = device
                for udid in set(self.devices) - set(present):
                    missing[udid] = missing.get(udid, 0) + 1
                    if missing[udid] >= 5:  # a phone drops off for a moment when it is unlocked or restarted
                        del missing[udid]
                        threading.Thread(target=self.devices.pop(udid).stop).start()
                await asyncio.gather(*(d.refresh() for d in self.devices.values()))
            except Exception:
                log.exception("watch")
            await asyncio.sleep(1)

    def device(self, udid):
        if udid not in self.devices:
            raise HTTPException(404, "this phone is not connected")
        return self.devices[udid]

    def run(self, run_id):
        if run_id not in self.runs:
            raise HTTPException(404, "no such run")
        return self.runs[run_id]

    def provider(self, provider_id):
        if provider_id not in self.providers:
            raise HTTPException(400, "add an AI provider first")
        return with_key({"id": provider_id, **self.providers[provider_id]})

    def start_run(self, udid, task, provider_id, max_steps, approval):
        device, provider = self.device(udid), self.provider(provider_id)
        run = agent.Run(udid, phone_label(device.state) or udid, task, provider, max_steps, approval)
        for old in [r for r in self.runs.values() if r.status in agent.FINAL][: max(0, len(self.runs) - MAX_RUNS_KEPT)]:
            del self.runs[old.id]
        self.runs[run.id] = run
        run.job = asyncio.create_task(self.drive(run, device))
        return run

    async def drive(self, run, device):
        slots = run.provider["max_parallel"]
        limit = self.limits.setdefault((run.provider["id"], slots), asyncio.Semaphore(slots))
        try:
            async with device.busy:
                run.status = "running"
                await device.wait_ready()
                run.status = "done" if await agent.execute(run, device, limit) else "failed"
        except asyncio.CancelledError:
            run.status, run.result = "stopped", "Stopped by the owner"
        except Exception as e:
            if not isinstance(e, (HTTPException, llm.LLMError, RuntimeError)):
                log.exception("run %s", run.id)
            run.status, run.result = "failed", str(getattr(e, "detail", None) or e) or type(e).__name__
        finally:
            run.finished = time.time()
            with contextlib.suppress(OSError):
                HOME.mkdir(parents=True, exist_ok=True)
                with open(HOME / "history.jsonl", "a", encoding="utf-8") as f:
                    f.write(json.dumps(run.view(), ensure_ascii=False) + "\n")

    def shutdown(self):
        stops = [threading.Thread(target=d.stop) for d in self.devices.values()]
        for t in stops:
            t.start()
        for t in stops:
            t.join()


def with_key(provider):
    """Resolve an api_key written as env:NAME."""
    key = provider.get("api_key", "")
    if key.startswith("env:"):
        key = os.environ.get(key[4:], "")
    return {**provider, "api_key": key}


def check_provider(body, old):
    p = {k: str(body.get(k) or "").strip() for k in ("name", "type", "base_url", "model", "api_key", "coords")}
    if p["type"] not in llm.TYPES:
        raise HTTPException(400, "unknown provider type")
    if p["type"] == "openai" and not re.match(r"https?://", p["base_url"]):
        raise HTTPException(400, "the address must start with http:// or https://")
    if p["coords"] not in agent.COORDS:
        raise HTTPException(400, "unknown coordinate style")
    try:
        p["max_parallel"] = min(max(int(body.get("max_parallel", 1)), 1), 50)
    except (TypeError, ValueError):
        raise HTTPException(400, "max_parallel must be a number") from None
    # The panel never receives saved keys, so an empty one means "unchanged", but only for the same address
    if not p["api_key"] and old and old["base_url"] == p["base_url"] and old["type"] == p["type"]:
        p["api_key"] = old["api_key"]
    p["name"] = p["name"] or p["type"]
    return p


def build_app(hub, port):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)
    hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}

    @app.middleware("http")
    async def only_this_computer(request, call_next):
        """The panel has no password, so no other web site may reach it through the user's browser."""
        origin = request.headers.get("origin")
        foreign = origin is not None and origin.removeprefix("http://") not in hosts
        embedded = request.headers.get("sec-fetch-site") in ("cross-site", "same-site") and request.url.path != "/"
        if request.headers.get("host") not in hosts or foreign or embedded:
            return JSONResponse({"detail": "forbidden"}, 403)
        response = await call_next(request)
        response.headers["x-frame-options"] = "DENY"
        response.headers["cache-control"] = "no-store"
        return response

    @app.exception_handler(ValueError)
    async def bad_value(request, e):
        return JSONResponse({"detail": str(e)}, 400)

    @app.get("/")
    async def index():
        return FileResponse(WEB / "index.html")

    @app.get("/api/state")
    async def state():
        devices = [{"udid": d.udid, **d.state} for d in hub.devices.values()]
        providers = [
            {"id": i, **{k: v for k, v in p.items() if k != "api_key"}, "has_key": bool(p.get("api_key"))}
            for i, p in hub.providers.items()
        ]
        return {
            "devices": sorted(devices, key=lambda d: (d.get("name") or "~", d["udid"])),
            "runs": [r.view(steps=False) for r in reversed(hub.runs.values())],
            "providers": providers,
            "usb_error": hub.usb_error,
        }

    @app.get("/api/devices/{udid}/preview")
    async def preview(udid: str):
        r = await hub.device(udid).call("GET", "/preview")
        return Response(r.content, r.status_code, media_type=r.headers.get("content-type"))

    @app.get("/api/devices/{udid}/screen")
    async def screen(udid: str, long_edge: int = 1280):
        jpeg, (w, h) = await hub.device(udid).screen(long_edge)
        return Response(jpeg, media_type="image/jpeg", headers={"x-width": str(w), "x-height": str(h)})

    @app.get("/api/devices/{udid}/live")
    async def live(udid: str):
        device = hub.device(udid)
        request = hub.http.build_request(
            "GET", f"http://127.0.0.1:{device.port}/live", headers={"x-fleet-token": device.token}, timeout=None
        )
        try:
            r = await hub.http.send(request, stream=True)
        except httpx.HTTPError:
            raise HTTPException(503, "the phone's process does not answer") from None

        async def body():
            try:
                async for chunk in r.aiter_raw():
                    yield chunk
            except httpx.HTTPError:
                pass  # the phone went away
            finally:
                await r.aclose()

        return StreamingResponse(body(), r.status_code, media_type=r.headers.get("content-type"))

    @app.get("/api/devices/{udid}/apps")
    async def apps(udid: str):
        return await hub.device(udid).apps()

    @app.post("/api/devices/{udid}/developer-mode")
    async def developer_mode(udid: str):
        # Done here because the phone's own process ends when the phone restarts
        hub.device(udid)
        try:
            await enable_developer_mode(udid)
        except ValueError:
            raise
        except Exception as e:
            log.exception("developer mode")
            raise HTTPException(502, f"{type(e).__name__}: {e}"[:300]) from None
        return {"ok": True}

    icons = {}  # bundle id -> PNG, the same on every phone

    @app.get("/api/devices/{udid}/icons/{bundle_id}")
    async def icon(udid: str, bundle_id: str):
        if bundle_id not in icons:
            icons[bundle_id] = (await hub.device(udid).call("GET", f"/icon/{bundle_id}")).content
        return Response(icons[bundle_id], media_type="image/png")

    @app.post("/api/act")
    async def act_together(request: Request):
        """The same action on many phones at the same time. Returns {udid: null, or what went wrong}."""
        body = await request.json()
        if not isinstance(body.get("udids"), list) or not isinstance(body.get("action"), dict):
            raise HTTPException(400, "udids must be a list and action an object")
        devices = [hub.device(udid) for udid in dict.fromkeys(body["udids"])]
        done = await asyncio.gather(*(d.act(body["action"]) for d in devices), return_exceptions=True)
        return {
            d.udid: getattr(e, "detail", None) or str(e) if isinstance(e, Exception) else None
            for d, e in zip(devices, done, strict=True)
        }

    @app.post("/api/devices/{udid}/act")
    async def act(udid: str, request: Request):
        await hub.device(udid).act(await request.json())
        return {"ok": True}

    @app.post("/api/runs")
    async def start(request: Request):
        body = await request.json()
        task, udids = str(body.get("task") or "").strip(), body.get("udids")
        if not task:
            raise HTTPException(400, "write a task first")
        if not isinstance(udids, list) or not udids:
            raise HTTPException(400, "choose at least one phone")
        approval = body.get("approval", "risky")
        if approval not in agent.APPROVALS:
            raise HTTPException(400, f"approval must be one of {agent.APPROVALS}")
        steps = min(max(int(body.get("max_steps", 40)), 1), 500)
        provider = body.get("provider") or next(iter(hub.providers), "")
        hub.provider(provider)
        for udid in udids:  # check them all before starting any
            hub.device(udid)
        return [hub.start_run(u, task, provider, steps, approval).view(steps=False) for u in dict.fromkeys(udids)]

    @app.get("/api/runs/{run_id}")
    async def one_run(run_id: str):
        return hub.run(run_id).view()

    @app.post("/api/runs/{run_id}/{command}")
    async def control(run_id: str, command: str, request: Request):
        run = hub.run(run_id)
        if command == "stop":
            run.job.cancel()
        elif command == "pause":
            run.unpaused.clear()
        elif command == "resume":
            run.unpaused.set()
        elif command == "answer":
            answer = (await request.json()).get("answer")
            if not run.answer or run.answer.done():
                raise HTTPException(409, "this run is not waiting for an answer")
            if run.question["kind"] == "approval":
                answer = answer is True
            elif not str(answer or "").strip():
                raise HTTPException(400, "write an answer first")
            run.answer.set_result(answer)
        else:
            raise HTTPException(404, "unknown command")
        return {"ok": True}

    @app.post("/api/stop_all")
    async def stop_all():
        for run in hub.runs.values():
            if run.status not in agent.FINAL:
                run.job.cancel()
        return {"ok": True}

    @app.get("/api/presets")
    async def presets():
        return llm.PRESETS

    @app.put("/api/providers/{provider_id}")
    async def save_provider(provider_id: str, request: Request):
        if not re.fullmatch(r"[a-z0-9-]{1,40}", provider_id):
            raise HTTPException(400, "bad provider id")
        hub.providers[provider_id] = check_provider(await request.json(), hub.providers.get(provider_id))
        hub.save()
        return {"ok": True}

    @app.delete("/api/providers/{provider_id}")
    async def delete_provider(provider_id: str):
        hub.providers.pop(provider_id, None)
        hub.save()
        return {"ok": True}

    @app.post("/api/providers/{provider_id}/{command}")
    async def try_provider(provider_id: str, command: str, request: Request):
        """List the models of, or test, the provider as it is in the form, saved or not."""
        if command not in ("models", "check"):
            raise HTTPException(404, "unknown command")
        provider = with_key(check_provider(await request.json(), hub.providers.get(provider_id)))
        try:
            return await (llm.models if command == "models" else agent.check)(provider)
        except llm.LLMError as e:
            raise HTTPException(502, str(e)) from None

    return app


async def serve(port, demo, browser):
    hub = Hub(demo)
    config = uvicorn.Config(build_app(hub, port), host="127.0.0.1", port=port, log_level="warning", access_log=False)
    config.timeout_graceful_shutdown = 2
    watching = asyncio.create_task(hub.watch())
    url = f"http://127.0.0.1:{port}/"
    print(f"iPhone Fleet: {url}  (Ctrl+C stops it)")
    if browser:
        asyncio.get_running_loop().call_later(1, webbrowser.open, url)
    try:
        await uvicorn.Server(config).serve()
    finally:
        watching.cancel()
        for run in hub.runs.values():
            run.job.cancel()
        await asyncio.to_thread(hub.shutdown)
        await hub.http.aclose()


def main(port, demo, browser):
    logging.basicConfig(level=logging.WARNING, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    with socket.socket() as probe:
        if probe.connect_ex(("127.0.0.1", port)) == 0:
            with contextlib.suppress(httpx.HTTPError):
                if "<title>iPhone Fleet</title>" in httpx.get(f"http://127.0.0.1:{port}/", timeout=3).text:
                    print(f"iPhone Fleet is already running: http://127.0.0.1:{port}/")
                    if browser:
                        webbrowser.open(f"http://127.0.0.1:{port}/")
                    return
            sys.exit(f"Port {port} is taken. Is iPhone Fleet already running? Otherwise pick another with --port.")
    with contextlib.suppress(KeyboardInterrupt):
        asyncio.run(serve(port, demo, browser), loop_factory=asyncio.SelectorEventLoop)
