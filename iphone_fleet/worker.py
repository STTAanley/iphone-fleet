"""One process per iPhone: pymobiledevice3 allows a single tunnel per process, and a phone that
misbehaves cannot take the others down. The hub talks to it over HTTP on 127.0.0.1."""

import asyncio
import contextlib
import hmac
import io
import logging
import os
import sys
import threading
import time

import uvicorn
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, Response, StreamingResponse
from PIL import Image

from .phones import NeedsAction, open_phone

log = logging.getLogger("worker")
PREVIEW_SECONDS = 1.0  # how often a watched phone is photographed for the overview grid
WATCHED_SECONDS = 10


def to_jpeg(data, long_edge, quality=75):
    img = Image.open(io.BytesIO(data))
    img.thumbnail((long_edge, long_edge))
    out = io.BytesIO()
    img.convert("RGB").save(out, "JPEG", quality=quality)
    return out.getvalue(), img.size


class Worker:
    def __init__(self, udid, live_port):
        self.udid, self.live_port = udid, live_port
        self.phone = None
        self.status, self.detail = "connecting", "Looking for the phone"
        self.preview, self.watched = None, 0.0
        self.camera = asyncio.Lock()  # one screenshot at a time per phone
        self.finger = asyncio.Lock()  # and one gesture at a time

    def state(self):
        p = self.phone
        if p and self.status == "connecting":
            return {
                "status": p.status,
                "detail": p.detail,
                "ios": p.ios,
                "name": p.name,
                "model": p.model,
                "live_url": p.live_url,
                "location": p.location,
            }
        known = {"ios": p.ios, "name": p.name, "model": p.model} if p else {}
        return {"status": self.status, "detail": self.detail, "live_url": None, **known}

    async def keep_connected(self):
        while True:
            try:
                self.phone = await open_phone(self.udid, self.live_port)
                self.status = "connecting"
                await self.phone.run()
                self.status, self.detail = "error", "The connection ended"
            except NeedsAction as e:
                self.status, self.detail = "needs_action", str(e)
            except Exception as e:
                log.exception("phone connection failed")
                self.status, self.detail = "error", f"{type(e).__name__}: {e}"[:300]
            await asyncio.sleep(5)

    def ready(self):
        if not self.phone or self.state()["status"] != "ready":
            raise HTTPException(503, self.state()["detail"] or "the phone is not ready")
        return self.phone

    async def shoot(self, long_edge):
        async with self.camera:
            data = await asyncio.wait_for(self.ready().image(), 20)
        return await asyncio.to_thread(to_jpeg, data, long_edge)

    async def keep_preview(self):
        while True:
            if time.monotonic() - self.watched < WATCHED_SECONDS and self.state()["status"] == "ready":
                try:
                    self.preview = (await self.shoot(700))[0]
                except Exception as e:
                    log.warning("preview failed: %r", e)
            await asyncio.sleep(PREVIEW_SECONDS)


def build_app(worker, token):
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def only_the_hub(request, call_next):
        if not hmac.compare_digest(request.headers.get("x-fleet-token", ""), token):
            return JSONResponse({"detail": "forbidden"}, 403)
        return await call_next(request)

    @app.get("/state")
    async def state():
        return worker.state()

    @app.get("/preview")
    async def preview():
        worker.watched = time.monotonic()
        if worker.preview is None or worker.state()["status"] != "ready":
            return Response(status_code=204)
        return Response(worker.preview, media_type="image/jpeg")

    @app.get("/screen")
    async def screen(long_edge: int = 1280):
        jpeg, (w, h) = await worker.shoot(min(max(long_edge, 200), 3000))
        return Response(jpeg, media_type="image/jpeg", headers={"x-width": str(w), "x-height": str(h)})

    @app.get("/apps")
    async def apps():
        return await worker.ready().apps()

    @app.get("/icon/{bundle_id}")
    async def icon(bundle_id: str):
        try:
            return Response(await asyncio.wait_for(worker.ready().icon(bundle_id), 10), media_type="image/png")
        except HTTPException:
            raise
        except Exception as e:
            raise HTTPException(404, f"no icon: {type(e).__name__}") from None

    @app.post("/act")
    async def act(request: Request):
        action = await request.json()
        phone = worker.ready()
        try:
            async with worker.finger:
                await asyncio.wait_for(phone.act(action), 30)
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except Exception as e:
            log.exception("action failed")
            raise HTTPException(502, f"{type(e).__name__}: {e}"[:300]) from None
        return {"ok": True}

    @app.get("/live")
    async def live():
        phone = worker.ready()

        async def parts():
            async for frame in phone.frames():
                if not frame.startswith(b"\xff\xd8"):  # a full size PNG is several MB
                    frame, _ = await asyncio.to_thread(to_jpeg, frame, 1300)
                head = b"--frame\r\nContent-Type: image/jpeg\r\nContent-Length: %d\r\n\r\n" % len(frame)
                yield head + frame + b"\r\n"

        return StreamingResponse(parts(), media_type="multipart/x-mixed-replace; boundary=frame")

    return app


async def serve(udid, port, live_port, token):
    worker = Worker(udid, live_port)
    server = uvicorn.Server(
        uvicorn.Config(build_app(worker, token), host="127.0.0.1", port=port, log_level="warning", access_log=False)
    )
    # The hub holds our stdin open. End of file means it asked us to stop, or died.
    loop = asyncio.get_running_loop()

    def watch_hub():
        sys.stdin.buffer.read()
        with contextlib.suppress(RuntimeError):
            loop.call_soon_threadsafe(setattr, server, "should_exit", True)

    threading.Thread(target=watch_hub, daemon=True).start()
    tasks = [asyncio.create_task(worker.keep_connected()), asyncio.create_task(worker.keep_preview())]
    server.config.timeout_graceful_shutdown = 2
    await server.serve()
    for task in tasks:
        task.cancel()
    await asyncio.wait(tasks, timeout=12)  # lets the phone end its "screen is being shared" state


def main(udid, port, live_port):
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(levelname)s %(message)s")
    token = os.environ["FLEET_TOKEN"]
    # pymobiledevice3 does not work on Windows' default event loop
    asyncio.run(serve(udid, port, live_port, token), loop_factory=asyncio.SelectorEventLoop)
