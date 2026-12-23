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
from PIL import Image, ImageChops

from .phones import NeedsAction, open_phone

log = logging.getLogger("worker")
BUSY_SECONDS = 2.5  # after a touch, pictures are taken back to back for this long
MOST_LANES = 4  # more gain little and fill the cable
SLOWEST = 2.0  # seconds between pictures of a phone on which nothing moves


def to_jpeg(data, long_edge, quality=75):
    img = Image.open(io.BytesIO(data)).convert("RGB")
    img.thumbnail((long_edge, long_edge))
    out = io.BytesIO()
    img.save(out, "JPEG", quality=quality)
    return out.getvalue(), img.size


def for_panel(data, long_edge):
    """A quickly made JPEG, and a tiny grey copy to tell real movement from the hands of the clock icon."""
    img = Image.open(io.BytesIO(data)).convert("RGB")
    img.thumbnail((long_edge, long_edge), Image.Resampling.BILINEAR, reducing_gap=1.5)
    out = io.BytesIO()
    img.save(out, "JPEG", quality=72)
    return out.getvalue(), img.resize((24, 48), Image.Resampling.BOX).convert("L")


class Worker:
    def __init__(self, udid, live_port):
        self.udid, self.live_port = udid, live_port
        self.phone = None
        self.status, self.detail = "connecting", "Looking for the phone"
        self.camera = asyncio.Lock()  # one screenshot at a time per phone
        self.finger = asyncio.Lock()  # and one gesture at a time
        self.frame, self.frame_no, self.newer = b"", 0, asyncio.Condition()
        self.raw, self.tiny, self.taken = b"", None, 0.0  # the picture on show, and when it was taken
        self.edge, self.lanes, self.viewers = 700, 1, 0
        self.asking = 0  # screenshots the agent is waiting for, which go before the panel's
        self.busy_until, self.pause, self.hurry = 0.0, 0.0, asyncio.Event()

    def state(self):
        p = self.phone
        if p and self.status == "connecting":
            return {
                "status": p.status,
                "detail": p.detail,
                "ios": p.ios,
                "name": p.name,
                "model": p.model,
                "product": p.product,
                "live_url": p.live_url,
                "location": p.location,
                "helper": p.helper,
            }
        known = {"ios": p.ios, "name": p.name, "model": p.model, "product": p.product} if p else {}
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
        self.asking += 1
        taken = time.monotonic()
        try:
            async with self.camera:
                data = await asyncio.wait_for(self.ready().image(), 20)
        finally:
            self.asking -= 1
        picture = await asyncio.to_thread(to_jpeg, data, long_edge)
        if self.viewers:
            await self.show(data, taken)
        return picture

    async def show(self, data, taken):
        """Offer a picture to the panel. Returns whether something moved."""
        if taken < self.taken or data == self.raw:
            return False
        self.taken, edge = taken, self.edge
        frame, tiny = await asyncio.to_thread(for_panel, data, edge)
        if taken < self.taken:  # a picture taken later was ready sooner
            return True
        moved = self.tiny is None or sum(ImageChops.difference(tiny, self.tiny).histogram()[10:]) > 6
        self.raw, self.tiny = (data if edge == self.edge else b""), tiny
        self.frame, self.frame_no = frame, self.frame_no + 1
        async with self.newer:
            self.newer.notify_all()
        return moved

    def touched(self):
        self.busy_until, self.pause = time.monotonic() + BUSY_SECONDS, 0.0
        self.hurry.set()

    async def keep_pictures(self, lane):
        """Photograph a watched phone: at full speed while something moves, rarely while nothing does.

        An iPhone packs each picture on one core, up to half a second for a colourful screen, but it does
        that for several connections at the same time. So every lane has its own, and lanes above the
        first only run while something moves."""
        while True:
            phone = self.phone
            most = 1 if phone and phone.streams else min(self.lanes, phone.cameras) if phone else 0
            if not self.viewers or self.state()["status"] != "ready" or lane >= max(1, most):
                await asyncio.sleep(0.15)
                continue
            if lane and self.pause:
                await self.wait(1)
                await asyncio.sleep(0.09 * lane)  # spread the lanes over the time one picture takes
                continue
            try:
                if phone.streams:
                    async for data in phone.frames():
                        await self.show(data, time.monotonic())
                        if not self.viewers:
                            break
                    await asyncio.sleep(0.1)
                    continue
                if self.asking and not lane:
                    await asyncio.sleep(0.05)
                    continue
                taken = time.monotonic()
                data = await asyncio.wait_for(phone.image(lane), 20)
                if await self.show(data, taken) or time.monotonic() < self.busy_until:
                    self.pause = 0.0
                elif not lane:
                    self.pause = min(SLOWEST, max(0.1, self.pause * 1.4))
            except Exception as e:
                log.warning("picture failed: %r", e)
                await asyncio.sleep(1)
            if not lane and self.pause:
                await self.wait(self.pause)

    async def wait(self, seconds):
        self.hurry.clear()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(self.hurry.wait(), seconds)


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

    @app.post("/look/{pixels}/{lanes}")
    async def look(pixels: int, lanes: int):
        """The size the panel shows this phone at, and how many pictures may be taken at the same time."""
        worker.edge, worker.lanes, worker.raw, worker.pause = min(max(pixels, 200), 2400), lanes, b"", 0.0
        worker.hurry.set()

    @app.get("/pictures")
    async def pictures():
        """Every new picture, each after its length in four bytes. Slow readers skip pictures."""

        async def parts():
            worker.viewers += 1
            seen = -1
            try:
                while True:
                    async with worker.newer:
                        await worker.newer.wait_for(lambda: worker.frame_no != seen and worker.frame)
                    seen, frame = worker.frame_no, worker.frame
                    yield len(frame).to_bytes(4, "big") + frame
            finally:
                worker.viewers -= 1

        return StreamingResponse(parts(), media_type="application/octet-stream")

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
                worker.touched()
                await asyncio.wait_for(phone.act(action), 30)
                worker.touched()
        except ValueError as e:
            raise HTTPException(400, str(e)) from None
        except Exception as e:
            log.exception("action failed")
            raise HTTPException(502, f"{type(e).__name__}: {e}"[:300]) from None
        return {"ok": True}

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
    tasks = [asyncio.create_task(worker.keep_connected())]
    tasks += [asyncio.create_task(worker.keep_pictures(lane)) for lane in range(MOST_LANES)]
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
