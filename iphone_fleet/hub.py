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

from . import agent, helper, llm, local, ocr, ranking
from .phones import enable_developer_mode
from .vault import MARK, seal, unseal

log = logging.getLogger("hub")
HOME = Path(os.environ.get("IPHONE_FLEET_HOME", Path.home() / ".iphone-fleet"))
WEB = Path(__file__).parent / "web"
MAX_RUNS_KEPT = 300
SETTINGS = {"auto_developer_mode": False, "rules": ""}  # and their defaults
RESTARTING = "Turning on Developer Mode, the phone restarts"
INSTALLING = "Installing WebDriverAgent, this takes about a minute"
HELP_AGAIN = 6 * 3600  # seconds before a failed installation is tried again by itself


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Device:
    """A phone, reached through its worker process."""

    def __init__(self, udid, http, logins):
        self.udid, self.http, self.all_logins = udid, http, logins
        self.token = secrets.token_hex(16)
        self.port, self.live_port = free_port(), free_port()
        self.state = {"status": "connecting", "detail": "Starting"}
        self.busy = asyncio.Lock()  # one task at a time, the others queue here
        self.switching, self.switch_after = (
            "",
            0.0,
        )  # what is being done to the phone; when Developer Mode is tried next
        self.help_after, self.help_error = 0.0, ""  # when WebDriverAgent is installed next, and why it failed
        self.process = None
        self.frame, self.frame_no = b"", 0
        self.typed = set()  # saved passwords typed here, to keep them out of what the AI and the history get
        self.helping = False  # WebDriverAgent is being installed, or waits for its turn
        self.wanted, self.following = (0, 0), None  # (size, lanes) the panels want, and the task that fetches it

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
            self.state = (await self.call("GET", "/state", timeout=5)).json() | {"helper_error": self.help_error}
            if self.switching:
                self.state |= {"status": "connecting", "detail": self.switching}
        except HTTPException:
            pass  # still starting

    async def wait_ready(self, seconds=60):
        deadline = time.monotonic() + seconds
        while self.state["status"] != "ready":
            if time.monotonic() > deadline:
                raise RuntimeError(f"the phone is not ready: {self.state.get('detail')}")
            await asyncio.sleep(0.5)

    def look(self, wanted, announce):
        """Follow this phone's picture as (size, lanes), or stop with size 0."""
        if wanted == self.wanted:
            return
        self.wanted = wanted
        if wanted[0] and self.following:
            asyncio.get_running_loop().create_task(self.adjust())
        elif wanted[0]:
            self.following = asyncio.create_task(self.follow(announce))
        elif self.following:
            self.following.cancel()
            self.following = None

    async def adjust(self):
        with contextlib.suppress(HTTPException):
            await self.call("POST", "/look/{}/{}".format(*self.wanted))

    async def follow(self, announce):
        while True:
            try:
                await self.adjust()
                url, headers = f"http://127.0.0.1:{self.port}/pictures", {"x-fleet-token": self.token}
                async with self.http.stream("GET", url, headers=headers, timeout=None) as r:
                    data = b""
                    async for chunk in r.aiter_raw():
                        data += chunk
                        while len(data) >= 4 and len(data) >= 4 + (size := int.from_bytes(data[:4], "big")):
                            self.frame, data = data[4 : 4 + size], data[4 + size :]
                            self.frame_no += 1
                            announce()
            except httpx.HTTPError:
                pass  # the worker is starting or restarting
            await asyncio.sleep(0.5)

    # What agent.execute needs
    async def screen(self, long_edge=1280):
        r = await self.call("GET", "/screen", params={"long_edge": long_edge})
        return r.content, (int(r.headers["x-width"]), int(r.headers["x-height"]))

    async def act(self, action):
        if action.get("action") == "login":  # the password is filled in here, so no AI and no log ever has it
            wanted, field = str(action.get("login")), action.get("field")
            login = next((x for x in self.logins() if x["name"].lower() == wanted.lower()), None)
            if not login or field not in ("user", "password"):
                raise ValueError(f"no login {wanted!r} for this phone, or field is not user or password")
            action = {"action": "type", "text": unseal(login[field])}
            if not action["text"]:
                raise ValueError(f"the login {wanted!r} has no {field}")
            if field == "password":
                self.typed.add(action["text"])
                await agent.type_password(self, action["text"])
                return
        await self.call("POST", "/act", json=action)

    def hide(self, text):
        """The text without any saved password that was typed on this phone."""
        for password in self.typed:
            text = text.replace(password, "•••")
        return text

    def logins(self):
        """The logins meant for this phone, its own before the ones for every phone."""
        mine = [x for x in self.all_logins.values() if not x["phones"] or self.udid in x["phones"]]
        return sorted(mine, key=lambda x: not x["phones"])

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
        self.panels = {}  # open panels: id -> {"wants": {udid: (size, lanes)}, "news": Event}
        self.usb_error = None
        self.http = httpx.AsyncClient(timeout=45, limits=httpx.Limits(max_connections=None))
        self.config_file = HOME / "config.json"
        saved = json.loads(self.config_file.read_text(encoding="utf-8")) if self.config_file.exists() else {}
        self.providers, self.logins = saved.get("providers", {}), saved.get("logins", {})
        self.settings = SETTINGS | saved.get("settings", {})
        self.local = local.LocalModel()
        self.installing = asyncio.Lock()
        self.ranking = None  # the last one, see ranking.py
        helper.sweep(HOME)
        self.apple_key = saved.get("apple_key")  # signs WebDriverAgent, see helper.py

    def save(self):
        HOME.mkdir(parents=True, exist_ok=True)
        temp = self.config_file.with_suffix(".tmp")
        for p in self.providers.values():
            if not p.get("api_key", "").startswith((MARK, "env:")):
                p["api_key"] = seal(p.get("api_key", ""))
        config = {"providers": self.providers, "logins": self.logins, "settings": self.settings}
        config["apple_key"] = self.apple_key
        temp.touch(mode=0o600)
        temp.write_text(json.dumps(config, indent=2), encoding="utf-8")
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
                        device = Device(udid, self.http, self.logins)
                        device.start()
                        self.devices[udid] = device
                for udid in set(self.devices) - set(present):
                    missing[udid] = missing.get(udid, 0) + 1
                    # a phone drops off for a moment when it is unlocked, and longer when we restart it
                    if missing[udid] >= 5 and not self.devices[udid].switching:
                        del missing[udid]
                        self.devices[udid].look((0, 0), None)
                        threading.Thread(target=self.devices.pop(udid).stop).start()
                self.look()
                await asyncio.gather(*(d.refresh() for d in self.devices.values()))
                if self.settings["auto_developer_mode"]:
                    for device in self.devices.values():
                        off = device.state["status"] == "needs_action" and "Developer Mode" in device.state["detail"]
                        if off and not device.switching and time.monotonic() > device.switch_after:
                            device.switching = RESTARTING
                            task = asyncio.create_task(self.developer_mode(device))
                            task.add_done_callback(lambda t: t.cancelled() or t.exception())  # logged already
                if self.apple_key:
                    for device in self.devices.values():
                        # Newer phones work without it, so there it is only installed when asked for
                        untouchable = (
                            device.state["status"] == "ready" and "need WebDriverAgent" in device.state["detail"]
                        )
                        idle = not device.switching and not device.helping
                        if untouchable and idle and time.monotonic() > device.help_after:
                            device.helping = True
                            task = asyncio.create_task(self.install_helper(device))
                            task.add_done_callback(lambda t: t.cancelled() or t.exception())
            except Exception:
                log.exception("watch")
            await asyncio.sleep(1)

    async def developer_mode(self, device):
        """Turn it on from here, because the phone's own process ends when the phone restarts."""
        device.switching, device.switch_after = RESTARTING, time.monotonic() + 600
        try:
            await asyncio.wait_for(enable_developer_mode(device.udid), 240)
        except Exception as e:
            log.warning("developer mode of %s: %r", device.udid, e)
            raise
        finally:
            device.switching = ""

    async def install_helper(self, device):
        """Install WebDriverAgent, then connect to the phone anew, which starts it. One phone after another, and
        never during a task."""
        device.helping, device.help_after = True, time.monotonic() + HELP_AGAIN
        try:
            async with self.installing, device.busy:
                device.switching = INSTALLING
                await helper.trust(device.udid, await helper.install(device.udid, self.apple_key, HOME))
                device.help_error = ""
                await asyncio.to_thread(device.stop)  # refresh() starts it again
        except Exception as e:
            device.help_error = str(e) if isinstance(e, helper.HelperError) else f"{type(e).__name__}: {e}"[:300]
            log.warning("installing WebDriverAgent on %s: %r", device.udid, e)
            raise
        finally:
            device.switching, device.helping = "", False

    def look(self):
        """Fetch each phone's picture as large and as fast as any open panel wants it."""
        for udid, device in self.devices.items():
            wants = [p["wants"].get(udid, (0, 0)) for p in self.panels.values()] or [(0, 0)]
            device.look((max(size for size, _ in wants), max(lanes for _, lanes in wants)), self.announce)

    def announce(self):
        for panel in self.panels.values():
            panel["news"].set()

    def device(self, udid):
        if udid not in self.devices:
            raise HTTPException(404, f"no connected phone has the id {udid!r}, see /api/state")
        return self.devices[udid]

    def run(self, run_id):
        if run_id not in self.runs:
            raise HTTPException(404, "no such run")
        return self.runs[run_id]

    def provider(self, provider_id):
        if provider_id not in self.providers:
            raise HTTPException(400, "add an AI provider first")
        return with_key({"id": provider_id, **self.providers[provider_id]})

    def start_run(self, udid, task, provider_id, max_steps, approval, batch="", template="", name="", language=""):
        device, provider = self.device(udid), self.provider(provider_id)
        run = agent.Run(udid, name or phone_label(device.state) or udid, task, provider, max_steps, approval)
        run.batch, run.template, run.language = batch or run.id, template or task, language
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
                run.rules, run.logins = self.settings["rules"], device.logins()
                await device.wait_ready()
                run.status = "done" if await agent.execute(run, device, limit) else "failed"
        except asyncio.CancelledError:
            run.status, run.result = "stopped", "Stopped by the owner"
        except Exception as e:
            if not isinstance(e, (HTTPException, llm.LLMError, RuntimeError)):
                log.exception("run %s", run.id)
            why = str(getattr(e, "detail", None) or e) or type(e).__name__
            run.status, run.result = "failed", device.hide(why)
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


def shown(run):
    return {**run.view(steps=False), "batch": run.batch, "template": run.template}


def with_key(provider):
    """Resolve an api_key written as env:NAME."""
    key = unseal(provider.get("api_key", ""))
    if key.startswith("env:"):
        key = os.environ.get(key[4:], "")
    return {**provider, "api_key": key}


def check_provider(body, old):
    p = {k: str(body.get(k) or "").strip() for k in ("name", "type", "base_url", "model", "api_key", "coords")}
    if p["type"] not in llm.TYPES:
        raise HTTPException(400, "unknown provider type")
    if p["type"] in ("openai", "ollama") and not re.match(r"https?://", p["base_url"]):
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

    @app.get("/api/iphones")
    async def iphones():
        return FileResponse(WEB / "iphones.json")

    @app.get("/api/state")
    async def state():
        devices = [{"udid": d.udid, **d.state} for d in hub.devices.values()]
        providers = [
            {"id": i, **{k: v for k, v in p.items() if k != "api_key"}, "has_key": bool(p.get("api_key"))}
            for i, p in hub.providers.items()
        ]
        return {
            "devices": sorted(devices, key=lambda d: (d.get("name") or "~", d["udid"])),
            "runs": [shown(r) for r in reversed(hub.runs.values())],
            "providers": providers,
            "logins": [
                {"id": i, **{k: v for k, v in x.items() if k != "password"}, "has_password": bool(x["password"])}
                for i, x in hub.logins.items()
            ],
            "settings": hub.settings,
            "apple_key": hub.apple_key and {k: hub.apple_key[k] for k in ("key_id", "issuer_id")},
            "local": hub.local.view(),
            "ranking": hub.ranking and hub.ranking.view(),
            "usb_error": hub.usb_error,
        }

    @app.post("/api/watch/{panel}")
    async def watch(panel: str, request: Request):
        """What a panel shows: {udid: [height in pixels, pictures at the same time]}."""
        wants = {
            str(u): (min(max(int(h), 0), 2400), min(max(int(n), 1), 4)) for u, (h, n) in (await request.json()).items()
        }
        if panel in hub.panels:
            hub.panels[panel]["wants"] = wants
            hub.panels[panel]["news"].set()  # what is known already is shown at once, not when something moves
            hub.look()
        return {"ok": panel in hub.panels}

    @app.get("/api/pictures/{panel}")
    async def pictures(panel: str):
        """All phones' new pictures over one connection, because browsers allow only six.
        Each is: 4 bytes length of the JPEG, 1 byte length of the udid, udid, JPEG."""

        async def parts():
            me = hub.panels[panel] = {"wants": {}, "news": asyncio.Event()}
            sent = {}
            try:
                yield bytes(5)  # tells the panel that it can now say what it wants
                while True:
                    await me["news"].wait()
                    me["news"].clear()
                    for udid in list(me["wants"]):
                        device = hub.devices.get(udid)
                        if device and device.frame and sent.get(udid) != (device, device.frame_no):
                            sent[udid] = device, device.frame_no
                            yield (
                                len(device.frame).to_bytes(4, "big") + bytes([len(udid)]) + udid.encode() + device.frame
                            )
            finally:
                if hub.panels.get(panel) is me:
                    del hub.panels[panel]
                hub.look()

        return StreamingResponse(parts(), media_type="application/octet-stream")

    @app.get("/api/devices/{udid}/screen")
    async def screen(udid: str, long_edge: int = 1280):
        jpeg, (w, h) = await hub.device(udid).screen(long_edge)
        return Response(jpeg, media_type="image/jpeg", headers={"x-width": str(w), "x-height": str(h)})

    @app.get("/api/devices/{udid}/apps")
    async def apps(udid: str):
        return await hub.device(udid).apps()

    @app.post("/api/devices/{udid}/developer-mode")
    async def developer_mode(udid: str):
        if hub.device(udid).switching:
            return {"ok": True}
        try:
            await hub.developer_mode(hub.device(udid))
        except (ValueError, HTTPException):
            raise
        except Exception as e:
            raise HTTPException(502, f"{type(e).__name__}: {e}"[:300]) from None
        return {"ok": True}

    @app.post("/api/devices/{udid}/helper")
    async def install_helper(udid: str):
        """Install WebDriverAgent now. Returns at once, the phone's state tells how it goes."""
        device = hub.device(udid)
        if not hub.apple_key:
            raise HTTPException(400, "Add your Apple key in Settings > Phones first")
        if not device.switching and not device.helping:
            device.helping = True
            device.job = asyncio.create_task(hub.install_helper(device))
            device.job.add_done_callback(lambda t: t.cancelled() or t.exception())
        return {"ok": True}

    @app.put("/api/apple-key")
    async def save_apple_key(request: Request):
        """key_id, issuer_id and private_key, the text of the .p8 file. Saved only when Apple accepts it."""
        key = helper.check_key(await request.json(), hub.apple_key)
        registered = len(await helper.ask_apple(key))
        hub.apple_key = key
        for device in hub.devices.values():
            device.help_after, device.help_error = 0.0, ""
        hub.save()
        return {"registered": registered}

    @app.delete("/api/apple-key")
    async def delete_apple_key():
        hub.apple_key = None
        hub.save()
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
        texts, batch = body.get("texts") or {}, secrets.token_hex(6)  # texts: what differs per phone
        language = {"pl": "Polish", "en": "English"}.get(body.get("language"), "")
        names = body.get("names") or {}  # as the panel shows them, so that the AI knows them too
        return [
            shown(
                hub.start_run(
                    u,
                    str(texts.get(u) or task),
                    provider,
                    steps,
                    approval,
                    batch,
                    task,
                    str(names.get(u) or ""),
                    language,
                )
            )
            for u in dict.fromkeys(udids)
        ]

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

    @app.post("/api/local-model")
    async def local_model():
        """Set up a free model on this computer. Returns at once, the state tells how it goes."""

        def ready(provider):
            hub.providers["local"] = check_provider(provider, None)
            hub.save()

        hub.local.start(ready)
        return {"ok": True}

    @app.post("/api/ranking")
    async def start_ranking(request: Request):
        """phrase, places as [[name, latitude, longitude]] and udids: who comes first in Apple Maps there?"""
        body = await request.json()
        phrase, places = str(body.get("phrase") or "").strip()[:100], body.get("places")
        if not phrase or not isinstance(places, list) or not 0 < len(places) <= 500:
            raise HTTPException(400, "a ranking needs a phrase and places")
        try:
            places = [(str(name)[:60], float(a), float(b)) for name, a, b in places]
        except (TypeError, ValueError):
            raise HTTPException(400, "a place is a name, a latitude and a longitude") from None
        if not ocr.ready():
            raise HTTPException(400, "Reading the screen only works on Windows")
        phones = [hub.device(u) for u in dict.fromkeys(body.get("udids") or [])]
        phones = [d for d in phones if d.state["status"] == "ready" and "only shows" not in d.state["detail"]]
        if not phones:
            raise HTTPException(400, "none of these phones can be touched")
        if hub.ranking and hub.ranking.view()["busy"]:
            raise HTTPException(409, "a ranking is under way")
        hub.ranking = ranking.Ranking(
            phrase, places, HOME / "ranking", str(body.get("mine") or ""), body.get("language") or "en"
        )
        hub.ranking.job = asyncio.create_task(hub.ranking.run(phones))
        return hub.ranking.view()

    @app.get("/api/ranking/table")
    async def ranking_table():
        if not hub.ranking:
            raise HTTPException(404, "there is no ranking yet")
        name = {"content-disposition": 'attachment; filename="ranking.csv"'}
        return Response(hub.ranking.table(), media_type="text/csv", headers=name)

    @app.post("/api/quit")
    async def quit_program():
        hub.quit()
        return {"ok": True}

    @app.post("/api/stop_all")
    async def stop_all():
        if hub.ranking and hub.ranking.job:
            hub.ranking.job.cancel()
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

    @app.put("/api/settings")
    async def save_settings(request: Request):
        body = await request.json()
        for key, default in SETTINGS.items():
            if key in body:
                if type(body[key]) is not type(default):
                    raise HTTPException(400, f"{key} has the wrong type")
                hub.settings[key] = body[key]
        hub.save()
        return hub.settings

    @app.put("/api/logins/{login_id}")
    async def save_login(login_id: str, request: Request):
        """name, user, password (empty keeps the saved one), phones (none means all), ask (before each use)."""
        body, old = await request.json(), hub.logins.get(login_id)
        name, phones = str(body.get("name") or "").strip(), body.get("phones") or []
        if not re.fullmatch(r"[a-z0-9-]{1,40}", login_id) or not name or not isinstance(phones, list):
            raise HTTPException(400, "a login needs a name")
        hub.logins[login_id] = {
            "name": name[:80],
            "user": str(body.get("user") or "").strip(),
            "password": seal(str(body.get("password") or "")) or (old or {}).get("password", ""),
            "phones": [str(u) for u in phones],
            "ask": body.get("ask") is not False,
        }
        hub.save()
        return {"ok": True}

    @app.delete("/api/logins/{login_id}")
    async def delete_login(login_id: str):
        hub.logins.pop(login_id, None)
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
    print(f"iPhone Fleet: {url}  (Ctrl+C stops it)", flush=True)
    if browser:
        asyncio.get_running_loop().call_later(1, webbrowser.open, url)
    try:
        server = uvicorn.Server(config)
        hub.quit = lambda: setattr(server, "should_exit", True)
        await server.serve()
    finally:
        watching.cancel()
        helper.stop()
        hub.local.stop()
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
