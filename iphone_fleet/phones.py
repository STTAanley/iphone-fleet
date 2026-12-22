"""The ways to see and touch one iPhone. Every coordinate here is a 0..1 fraction of the screen.

NativePhone  iOS 27+    Apple's own mirroring channel, nothing is installed on the phone
WdaPhone     iOS 15-26  WebDriverAgent, which must be signed and installed once

This file is the only one that touches pymobiledevice3, including some of its private methods,
which is why pyproject.toml pins the exact version.
"""

import asyncio
import base64
import contextlib
import json

from packaging.version import Version

NATIVE_MIN_IOS = Version("27.0")
SCROLLS = {  # finger path that reveals content in the named direction
    "down": (0.5, 0.72, 0.5, 0.28),
    "up": (0.5, 0.28, 0.5, 0.72),
    "right": (0.85, 0.5, 0.15, 0.5),
    "left": (0.15, 0.5, 0.85, 0.5),
}
BUTTONS = ("home", "lock", "volume-up", "volume-down")
KEYS = ("enter", "backspace")


class NeedsAction(Exception):
    """The user has to do something on the phone before it can be used."""


class Phone:
    live_url = None  # set when the backend has a full live viewer of its own

    def __init__(self, udid, live_port):
        self.udid, self.live_port = udid, live_port
        self.status, self.detail, self.ios, self.name = "connecting", "", "", ""

    async def run(self):
        """Connect, set status to "ready", and return or raise once the connection is over."""
        raise NotImplementedError

    async def image(self):
        """The current screen as PNG or JPEG bytes."""
        raise NotImplementedError

    async def apps(self):
        """Installed apps as {display name: bundle id}."""
        raise NotImplementedError

    async def drag(self, x1, y1, x2, y2, seconds):
        raise NotImplementedError

    async def press(self, x, y, seconds):
        raise NotImplementedError

    async def type(self, text):
        raise NotImplementedError

    async def key(self, name):
        raise NotImplementedError

    async def button(self, name):
        raise NotImplementedError

    async def launch(self, bundle_id):
        raise NotImplementedError

    async def frames(self):
        """Live JPEG/PNG frames, for backends without a live_url."""
        while True:
            yield await self.image()
            await asyncio.sleep(0.15)

    async def act(self, a):
        """Run one action, e.g. {"action": "tap", "x": 0.5, "y": 0.5}. Raises ValueError on a bad one."""
        kind = a.get("action")
        if kind == "tap":
            await self.press(_unit(a, "x"), _unit(a, "y"), 0.06)
        elif kind == "double_tap":
            x, y = _unit(a, "x"), _unit(a, "y")
            await self.press(x, y, 0.05)
            await asyncio.sleep(0.08)
            await self.press(x, y, 0.05)
        elif kind == "long_press":
            await self.press(_unit(a, "x"), _unit(a, "y"), 1.0)
        elif kind == "swipe":
            points = [_unit(a, k) for k in ("x1", "y1", "x2", "y2")]
            seconds = float(a.get("seconds", 0.35))
            if not 0.05 <= seconds <= 5:
                raise ValueError("seconds must be between 0.05 and 5")
            await self.drag(*points, seconds)
        elif kind == "scroll":
            if a.get("direction") not in SCROLLS:
                raise ValueError(f"direction must be one of {list(SCROLLS)}")
            await self.drag(*SCROLLS[a["direction"]], 0.35)
        elif kind == "type":
            if not isinstance(a.get("text"), str) or not a["text"]:
                raise ValueError("text must be a non-empty string")
            await self.type(a["text"])
        elif kind == "key":
            if a.get("key") not in KEYS:
                raise ValueError(f"key must be one of {KEYS}")
            await self.key(a["key"])
        elif kind == "button":
            if a.get("button") not in BUTTONS:
                raise ValueError(f"button must be one of {BUTTONS}")
            await self.button(a["button"])
        elif kind == "open_app":
            await self.launch(await self._bundle_id(str(a.get("app", ""))))
        else:
            raise ValueError(f"unknown action {kind!r}")

    async def _bundle_id(self, wanted):
        apps = await self.apps()
        if wanted in apps.values():
            return wanted
        matches = {n: b for n, b in apps.items() if n.lower() == wanted.lower()}
        if not matches:
            raise ValueError(f"app {wanted!r} is not installed")
        return next(iter(matches.values()))


def _unit(a, key):
    try:
        value = float(a[key])
    except (KeyError, TypeError, ValueError):
        raise ValueError(f"{key} must be a number") from None
    if not 0 <= value <= 1:  # also rejects NaN
        raise ValueError(f"{key} is outside the screen")
    return value


async def _connect(phone):
    """Pair over USB and make sure Developer Mode is on. Returns the lockdown client."""
    from pymobiledevice3.exceptions import PairingError, PasswordRequiredError
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.amfi import AmfiService

    phone.detail = "Unlock the phone and tap Trust if it asks"
    try:
        lockdown = await create_using_usbmux(serial=phone.udid, connection_type="USB", pair_timeout=60)
    except PasswordRequiredError:
        raise NeedsAction("Unlock the phone with its passcode") from None
    except PairingError as e:
        raise NeedsAction(f"Unlock the phone, reconnect the cable and tap Trust ({type(e).__name__})") from None
    phone.ios = lockdown.product_version
    phone.name = lockdown.all_values.get("DeviceName", "")
    if Version(phone.ios) >= Version("16.0") and not await lockdown.get_developer_mode_status():
        with contextlib.suppress(Exception):
            await AmfiService(lockdown).reveal_developer_mode_option_in_ui()
        raise NeedsAction("Turn on Settings > Privacy & Security > Developer Mode, then restart the phone")
    return lockdown


async def _mount(provider):
    from pymobiledevice3.exceptions import AlreadyMountedError
    from pymobiledevice3.services.mobile_image_mounter import auto_mount

    with contextlib.suppress(AlreadyMountedError):
        await auto_mount(provider)


async def _list_apps(provider):
    from pymobiledevice3.services.installation_proxy import InstallationProxyService

    async with InstallationProxyService(provider) as proxy:
        found = await proxy.get_apps()
    return {
        info.get("CFBundleDisplayName") or info.get("CFBundleName") or bundle: bundle
        for bundle, info in found.items()
        if "hidden" not in (info.get("SBAppTags") or [])
    }


class NativePhone(Phone):
    async def run(self):
        from pymobiledevice3.remote.core_device.screen_capture_service import ScreenCaptureService
        from pymobiledevice3.remote.core_device.screen_stream import ScreenStreamServer
        from pymobiledevice3.remote.userspace_tunnel import UserspaceRsdTunnel

        own_hosts = {f"127.0.0.1:{self.live_port}", f"localhost:{self.live_port}"}

        class LocalStream(ScreenStreamServer):
            # The stock check lets "Origin: null" and rebound DNS names through, and with them
            # any web page the user visits could tap on the phone.
            def _refuse_request(self, headers):
                origin = headers.get("origin")
                if headers.get("host", "") not in own_hosts or (
                    origin is not None and origin.removeprefix("http://") not in own_hosts
                ):
                    return b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n"
                return super()._refuse_request(headers)

        async with await _connect(self):
            pass
        self.detail = "Opening the tunnel"
        async with UserspaceRsdTunnel(serial=self.udid) as self.rsd:
            self.detail = "Mounting Apple's developer image (the first time downloads it)"
            await _mount(self.rsd)
            self.detail = "Starting the screen stream"
            self.stream = LocalStream(self.rsd, http_port=self.live_port, audio_default_on=False)
            serving = asyncio.create_task(self.stream.serve())
            try:
                async with ScreenCaptureService(self.rsd) as self.capture:
                    self.display = await self.capture.active_display_unique_id()
                    await self._wait_for_viewer(serving)
                    self.live_url = f"http://127.0.0.1:{self.live_port}/"
                    self.status, self.detail = "ready", ""
                    await serving
            finally:
                self.live_url = None
                serving.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await serving

    async def _wait_for_viewer(self, serving):
        while True:
            if serving.done():
                await serving  # raises what went wrong
                raise ConnectionError("the screen stream stopped")
            with contextlib.suppress(OSError):
                _, writer = await asyncio.open_connection("127.0.0.1", self.live_port)
                writer.close()
                return
            await asyncio.sleep(0.2)

    async def image(self):
        # ponytail: assumes the framebuffer and touch axes agree, true in portrait. Rotate by
        # stream._display_rotation if landscape apps turn out to need it.
        return (await self.capture.capture_screenshot(self.display))["image"]

    async def apps(self):
        return await _list_apps(self.rsd)

    async def _hid(self, handler, **body):
        """Send input through the stream server, which knows the active display and keyboard."""
        payload = json.dumps(body).encode()
        # iOS drops touches while no screen stream is running. The server starts one by itself, but
        # after a failed start or repeated stalls it waits for a viewer, and usually nobody has one open.
        await self.stream._ensure_fresh_stream(force=self.stream._device_silent)
        try:
            code, message = await getattr(self.stream, handler)(payload)
        except Exception:  # a dead input channel stays dead until it is reopened
            await self.stream._stop_hid()
            code, message = await getattr(self.stream, handler)(payload)
        if code != 200:
            raise ValueError(message.decode())

    async def drag(self, x1, y1, x2, y2, seconds):
        steps = max(2, round(seconds * 60))
        try:
            for i in range(steps + 1):
                t = i / steps
                await self._touch("contact", x1 + (x2 - x1) * t, y1 + (y2 - y1) * t)
                await asyncio.sleep(seconds / steps)
        finally:
            await self._touch("release", x2, y2)

    async def press(self, x, y, seconds):
        try:
            await self._touch("contact", x, y)
            await asyncio.sleep(seconds)
        finally:
            await self._touch("release", x, y)

    async def _touch(self, kind, x, y):
        await self._hid("_handle_touch", type=kind, x=round(x * 65535), y=round(y * 65535))

    async def _keys(self, *usages):
        await self._hid("_handle_key", usages=list(usages))
        await asyncio.sleep(0.03)

    async def type(self, text):
        # Pasting handles every alphabet and is not touched by autocorrect.
        from pymobiledevice3.remote.core_device.hid_service import KEY_LEFT_GUI, KEY_V

        await self.stream._clipboard_set(text=text)
        await self._keys(KEY_LEFT_GUI)
        await self._keys(KEY_LEFT_GUI, KEY_V)
        await self._keys(KEY_LEFT_GUI)
        await self._keys()

    async def key(self, name):
        from pymobiledevice3.remote.core_device.hid_service import KEY_BACKSPACE, KEY_ENTER

        await self._keys({"enter": KEY_ENTER, "backspace": KEY_BACKSPACE}[name])
        await self._keys()

    async def button(self, name):
        await self._hid("_handle_button", name=name)

    async def launch(self, bundle_id):
        from pymobiledevice3.remote.core_device.app_service import AppServiceService

        async with AppServiceService(self.rsd) as service:
            await service.launch_application(bundle_id, kill_existing=False)


class WdaPhone(Phone):
    MJPEG_PORT = 9100

    async def run(self):
        from pymobiledevice3.remote.userspace_tunnel import UserspaceRsdTunnel

        async with await _connect(self) as self.lockdown:
            if Version(self.ios) >= Version("17.0"):
                self.detail = "Opening the tunnel"
                async with UserspaceRsdTunnel(serial=self.udid) as rsd:
                    await self._serve(rsd)
            else:
                await self._serve(self.lockdown)

    async def _serve(self, provider):
        from pymobiledevice3.services.dvt.testmanaged.xcuitest import TestConfig, XCUITestService
        from pymobiledevice3.services.installation_proxy import InstallationProxyService
        from pymobiledevice3.services.wda import WdaServiceClient

        async with InstallationProxyService(self.lockdown) as proxy:
            runner = next((b for b in await proxy.get_apps() if "WebDriverAgentRunner" in b), None)
        if not runner:
            raise NeedsAction(f"iOS {self.ios} needs WebDriverAgent installed once, see docs/webdriveragent.md")
        self.detail = "Mounting Apple's developer image (the first time downloads it)"
        await _mount(provider)
        self.detail = "Starting WebDriverAgent"
        test = asyncio.create_task(XCUITestService(provider).run(await TestConfig.create_for(provider, runner)))
        self.wda = WdaServiceClient(self.lockdown, timeout=20)
        try:
            await self._wait_for_wda(test)
            await self._new_session()
            self.status, self.detail = "ready", ""
            await test
        finally:
            test.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await test

    async def _wait_for_wda(self, test):
        for _ in range(120):
            if test.done():
                await test  # raises what went wrong
                raise ConnectionError("WebDriverAgent stopped right after starting")
            try:
                await self.wda.get_status()
                return
            except Exception:
                await asyncio.sleep(0.5)
        raise TimeoutError("WebDriverAgent did not answer within a minute")

    async def _new_session(self):
        await self.wda.start_session()
        size = await self.wda.get_window_size()
        self.size = size["width"], size["height"]

    async def _call(self, path, payload):
        """POST to the session, opening a new one when WebDriverAgent has dropped it."""
        from pymobiledevice3.exceptions import WdaError

        for attempt in (1, 2):
            try:
                return await self.wda._request_json("POST", f"/session/{self.wda.session_id}{path}", payload)
            except WdaError as e:
                if attempt == 2 or "session" not in str(e).lower():
                    raise
                await self._new_session()

    async def image(self):
        return base64.b64decode((await self.wda._request_json("GET", "/screenshot"))["value"])

    async def apps(self):
        return await _list_apps(self.lockdown)

    async def drag(self, x1, y1, x2, y2, seconds):
        w, h = self.size

        def move(x, y, ms):
            return {"type": "pointerMove", "duration": ms, "x": round(x * w, 1), "y": round(y * h, 1)}

        held = (x1, y1) == (x2, y2)
        middle = {"type": "pause", "duration": int(seconds * 1000)} if held else move(x2, y2, int(seconds * 1000))
        finger = [move(x1, y1, 0), {"type": "pointerDown", "button": 0}, middle, {"type": "pointerUp", "button": 0}]
        await self._call(
            "/actions",
            {
                "actions": [
                    {"type": "pointer", "id": "finger1", "parameters": {"pointerType": "touch"}, "actions": finger}
                ]
            },
        )

    async def press(self, x, y, seconds):
        await self.drag(x, y, x, y, seconds)

    async def type(self, text):
        await self._call("/wda/keys", {"value": list(text)})

    async def key(self, name):
        await self.type({"enter": "\n", "backspace": "\b"}[name])

    async def button(self, name):
        if name == "home":
            await self.wda._request_json("POST", "/wda/homescreen", {})
        elif name == "lock":
            await self._call("/wda/lock", {})
        else:
            await self._call("/wda/pressButton", {"name": {"volume-up": "volumeUp", "volume-down": "volumeDown"}[name]})

    async def launch(self, bundle_id):
        await self._call("/wda/apps/launch", {"bundleId": bundle_id})

    async def frames(self):
        """WebDriverAgent's own MJPEG stream, split into JPEG frames."""
        conn = await self.lockdown.create_service_connection(self.MJPEG_PORT)
        async with conn:
            await conn.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
            split = MjpegSplitter()
            while chunk := await conn.recv_any(65536):
                for frame in split.feed(chunk):
                    yield frame


class MjpegSplitter:
    """Cuts a multipart MJPEG byte stream into frames by their Content-Length."""

    def __init__(self):
        self.buffer = b""

    def feed(self, chunk):
        self.buffer += chunk
        while True:
            lower = self.buffer.lower()
            at = lower.find(b"content-length:")
            body = lower.find(b"\r\n\r\n", at)
            if at < 0 or body < 0:
                return
            length = int(lower[at + 15 : lower.index(b"\r\n", at)])
            if len(self.buffer) < body + 4 + length:
                return
            yield self.buffer[body + 4 : body + 4 + length]
            self.buffer = self.buffer[body + 4 + length :]


async def open_phone(udid, live_port):
    """Pick the backend for a connected phone by its iOS version."""
    from pymobiledevice3.lockdown import create_using_usbmux

    if udid.startswith("demo"):
        from .demo import DemoPhone

        return DemoPhone(udid, live_port)
    async with await create_using_usbmux(serial=udid, autopair=False) as lockdown:
        ios = Version(lockdown.product_version)
    return (NativePhone if ios >= NATIVE_MIN_IOS else WdaPhone)(udid, live_port)
