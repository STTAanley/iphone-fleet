"""The ways to see and touch one iPhone. Every coordinate here is a 0..1 fraction of the screen.

DirectPhone  iOS 17.4+  Apple's developer services, nothing is installed on the phone
NativePhone  iOS 27+    the same, with touch and picture through Apple's screen mirroring
WdaPhone     iOS 15-16  WebDriverAgent, which must be signed and installed once; watching works without it

This file is the only one that touches pymobiledevice3, including some of its private methods,
which is why pyproject.toml pins the exact version.
"""

import asyncio
import base64
import contextlib
import io
import json
import logging
import plistlib
import re
import time

from packaging.version import Version
from PIL import Image

log = logging.getLogger("phones")
NATIVE_MIN_IOS = Version("27.0")
DIRECT_MIN_IOS = Version("17.0")
SCROLLS = {  # finger path that reveals content in the named direction
    "down": (0.5, 0.72, 0.5, 0.28),
    "up": (0.5, 0.28, 0.5, 0.72),
    "right": (0.85, 0.5, 0.15, 0.5),
    "left": (0.15, 0.5, 0.85, 0.5),
}
BUTTONS = ("home", "lock", "volume-up", "volume-down")
KEYS = ("enter", "backspace")
# USB keyboard codes, with Shift (0xE1) or Option (0xE2) where needed. Option gives the Polish letters on a phone whose
# keyboard is Polish. ponytail: other layouts than US and Polish get some signs wrong, "type" pastes and never does.
CHARACTERS = {c: (4 + i,) for i, c in enumerate("abcdefghijklmnopqrstuvwxyz1234567890")} | {" ": (44,)}
CHARACTERS |= {c: (code,) for c, code in zip("-=[]\\;'`,./", (45, 46, 47, 48, 49, 51, 52, 53, 54, 55, 56), strict=True)}
CHARACTERS |= {c.upper(): (0xE1, *CHARACTERS[c]) for c in "abcdefghijklmnopqrstuvwxyz"}
_shifted = zip('!@#$%^&*()_+{}|:"~<>?', "1234567890-=[]\\;'`,./", strict=True)
CHARACTERS |= {c: (0xE1, *CHARACTERS[plain]) for c, plain in _shifted}
CHARACTERS |= {c: (0xE2, *CHARACTERS[plain]) for c, plain in zip("ąćęłńóśźż", "acelnosxz", strict=True)}
CHARACTERS |= {c.upper(): (0xE1, *CHARACTERS[c]) for c in "ąćęłńóśźż"}
SETTINGS_APP = "com.apple.Preferences"
EMPTY_MAP = "maps://?t=m"
# Lose nothing when started anew, and otherwise show an old search that confuses an AI
FRESH = {"com.apple.Maps", "com.apple.AppStore", "com.apple.weather"}
ACTIONS = [
    "tap",
    "double_tap",
    "long_press",
    "swipe",
    "touch",
    "scroll",
    "type",
    "key",
    "button",
    "open_app",
    "open_url",
    "set_location",
    "reset_location",
]
NO_TOUCH = "only shows its screen, opens apps and changes location. Touch and typing need WebDriverAgent"


class NeedsAction(Exception):
    """The user has to do something on the phone before it can be used."""


class Phone:
    live_url = None  # set when the backend has a full live viewer of its own
    streams = False  # True when frames() delivers pictures by itself
    cameras = 1  # how many pictures can be taken at the same time
    helper = ""  # WebDriverAgent is "running", "missing" or "broken"; "" where it is of no use

    def __init__(self, udid, live_port):
        self.udid, self.live_port = udid, live_port
        self.status, self.detail, self.ios, self.name = "connecting", "", "", ""
        self.model = ""  # what Apple calls it, e.g. "iPhone 11"
        self.product = ""  # and its technical name, e.g. "iPhone12,1"
        self.location = None  # the simulated [latitude, longitude], None for the real one
        self.provider = None  # what Apple's developer services are reached through
        self._gps = None
        self._down = None  # where and when a finger went down

    async def run(self):
        """Connect, set status to "ready", and return or raise once the connection is over."""
        raise NotImplementedError

    async def image(self, camera=0):
        """The current screen as PNG or JPEG bytes."""
        raise NotImplementedError

    async def apps(self):
        """Installed apps as {display name: bundle id}."""
        raise NotImplementedError

    async def icon(self, bundle_id):
        """The app's icon as PNG."""
        from pymobiledevice3.services.springboard import SpringBoardServicesService

        async with SpringBoardServicesService(self.provider) as springboard:
            return await springboard.get_icon_pngdata(bundle_id)

    async def drag(self, x1, y1, x2, y2, seconds):
        raise NotImplementedError

    async def press(self, x, y, seconds):
        raise NotImplementedError

    async def type(self, text):
        raise NotImplementedError

    async def forget(self):
        """Clear what typing a password may have left on the phone's clipboard."""

    async def key(self, name):
        raise NotImplementedError

    async def char(self, character):
        """Press the key of one character. Unlike pasting, this never adds a space next to a word."""
        await self.type(character)

    async def button(self, name):
        raise NotImplementedError

    async def launch(self, bundle_id, fresh=False):
        raise NotImplementedError

    async def open_url(self, url):
        """Show a web page in Safari, or a page of Settings for "prefs:root=General"."""
        raise ValueError("opening an address does not work on this phone, open the app instead")

    async def touch(self, phase, x, y):
        """One moment of a finger: "down", "move" or "up". Here the gesture is only done once it is known."""
        if phase == "down":
            self._down = x, y, time.monotonic()
        elif phase == "up" and self._down:
            (x0, y0, since), self._down = self._down, None
            seconds = min(max(time.monotonic() - since, 0.06), 3)
            await (self.drag(x0, y0, x, y, seconds) if abs(x - x0) + abs(y - y0) > 0.02 else self.press(x, y, seconds))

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
        elif kind == "touch":
            if a.get("phase") not in ("down", "move", "up"):
                raise ValueError("phase must be down, move or up")
            await self.touch(a["phase"], _unit(a, "x"), _unit(a, "y"))
        elif kind == "scroll":
            if a.get("direction") not in SCROLLS:
                raise ValueError(f"direction must be one of {list(SCROLLS)}")
            await self.drag(*SCROLLS[a["direction"]], 0.35)
        elif kind == "type":
            if not isinstance(a.get("text"), str) or not a["text"]:
                raise ValueError("text must be a non-empty string")
            try:
                await self.type(a["text"])
            finally:
                if a.get("secret"):
                    await self.forget()
        elif kind == "key":
            key = a.get("key")
            if key in KEYS:
                await self.key(key)
            elif isinstance(key, str) and len(key) == 1 and key.isprintable():
                await self.char(key)
            else:
                raise ValueError(f"key must be one character or one of {KEYS}")
        elif kind == "button":
            if a.get("button") not in BUTTONS:
                raise ValueError(f"button must be one of {BUTTONS}")
            await self.button(a["button"])
        elif kind == "open_app":
            bundle_id = await self._bundle_id(str(a.get("app", "")))
            await self.launch(bundle_id, a.get("fresh") is True and bundle_id in FRESH)
        elif kind == "open_url":
            url = str(a.get("url", "")).strip()
            if not re.match(r"(https?://|prefs:|maps:)\S+$", url):
                raise ValueError(
                    "url must start with https://, prefs: for a page of Settings, or maps: for the Maps app"
                )
            await self.open_url(url)
        elif kind == "set_location":
            place = [_number(a, "latitude", -90, 90), _number(a, "longitude", -180, 180)]
            await self.simulate_location(place)
            self.location = place
        elif kind == "reset_location":
            await self.simulate_location(None)
            self.location = None
        else:
            raise ValueError(f"unknown action {kind!r}, use one of {', '.join(ACTIONS)}")

    async def _photo(self, camera):
        """A screenshot from one of the connections of _cameras(). One that falls silent is not used again."""
        for number in [camera, *range(len(self.camera))]:
            if number not in self.silent:
                try:
                    return await asyncio.wait_for(self.camera[number].get_screenshot(), 5)
                except TimeoutError:
                    log.warning("screenshot connection %d fell silent", number)
                    self.silent.add(number)
        raise ConnectionError("no screenshot connection answers")

    async def simulate_location(self, place):
        """Make every app see [latitude, longitude], or the real position again for None."""
        from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
        from pymobiledevice3.services.dvt.instruments.location_simulation import LocationSimulation
        from pymobiledevice3.services.simulate_location import DtSimulateLocation

        if Version(self.ios) < Version("17.0"):
            gps = DtSimulateLocation(self.provider)
            await (gps.set(*place) if place else gps.clear())
            return
        # From iOS 17 on, the phone returns to its real position when this connection closes
        for attempt in (1, 2):
            try:
                if self._gps is None:
                    dvt = DvtProvider(self.provider)
                    await dvt.__aenter__()
                    self._gps = LocationSimulation(dvt)
                    await self._gps.__aenter__()
                await (self._gps.set(*place) if place else self._gps.clear())
                return
            except Exception:
                self._gps = None
                if attempt == 2:
                    raise

    async def _bundle_id(self, wanted):
        """The bundle id for a name as people, and models, write it."""
        apps = await self.apps()
        if wanted in apps.values():
            return wanted
        known = {_plain(name): bundle for name, bundle in apps.items()}
        name = _plain(wanted)
        found = known.get(name) or APPLE_APPS.get(name)  # nothing merely similar: "Gmail" is not Mail
        if not found:
            raise ValueError(f"app {wanted!r} is not installed. Installed: {', '.join(sorted(apps))}"[:600])
        return found


# English names, which models use also when the phone speaks another language
APPLE_APPS = {
    "settings": SETTINGS_APP,
    "app store": "com.apple.AppStore",
    "calculator": "com.apple.calculator",
    "calendar": "com.apple.mobilecal",
    "camera": "com.apple.camera",
    "clock": "com.apple.mobiletimer",
    "contacts": "com.apple.MobileAddressBook",
    "files": "com.apple.DocumentsApp",
    "mail": "com.apple.mobilemail",
    "maps": "com.apple.Maps",
    "messages": "com.apple.MobileSMS",
    "notes": "com.apple.mobilenotes",
    "phone": "com.apple.mobilephone",
    "photos": "com.apple.mobileslideshow",
    "reminders": "com.apple.reminders",
    "safari": "com.apple.mobilesafari",
    "weather": "com.apple.weather",
}


def _plain(name):
    return " ".join(name.lower().split())  # "App Store" has a space on the phone that is not the usual one


def _number(a, key, low, high):
    try:
        value = float(a[key])
    except (KeyError, TypeError, ValueError):
        raise ValueError(f"{key} must be a number") from None
    if not low <= value <= high:  # also rejects NaN
        raise ValueError(f"{key} must be between {low} and {high}")
    return value


def _edge(x, y):
    """iOS tells a swipe that starts at an edge (go home, go back, notifications) by this mark."""
    return 3 if y > 0.97 else 1 if y < 0.02 else 2 if x < 0.02 else 4 if x > 0.98 else 0


def _is_black(picture):
    return all(high < 6 for _, high in Image.open(io.BytesIO(picture)).convert("RGB").getextrema())


def _unit(a, key):
    return _number(a, key, 0, 1)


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
    phone.product = lockdown.product_type
    phone.model = (lockdown.display_name or "").split(" (")[0]  # "iPhone 8 (GSM)" is an iPhone 8
    if Version(phone.ios) >= Version("16.0") and not await lockdown.get_developer_mode_status():
        with contextlib.suppress(Exception):
            await AmfiService(lockdown).reveal_developer_mode_option_in_ui()
        raise NeedsAction("Turn on Settings > Privacy & Security > Developer Mode, then restart the phone")
    return lockdown


async def enable_developer_mode(udid):
    """Turn Developer Mode on, which restarts the phone. Takes about half a minute."""
    from pymobiledevice3.exceptions import DeviceHasPasscodeSetError
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.amfi import AmfiService

    async with await create_using_usbmux(serial=udid, connection_type="USB", pair_timeout=60) as lockdown:
        if await lockdown.get_developer_mode_status():
            return
        try:
            await AmfiService(lockdown).enable_developer_mode()
        except DeviceHasPasscodeSetError:
            raise ValueError(
                "The phone has a passcode, so Developer Mode can only be turned on in its Settings"
            ) from None


@contextlib.asynccontextmanager
async def _cameras(phone, provider, count):
    """Separate connections for screenshots, because each one takes only one at a time."""
    from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
    from pymobiledevice3.services.dvt.instruments.screenshot import Screenshot

    async with contextlib.AsyncExitStack() as stack:
        phone.camera, phone.silent = [], set()
        for _ in range(count):
            dvt = await stack.enter_async_context(DvtProvider(provider))
            phone.camera.append(await stack.enter_async_context(Screenshot(dvt)))
        phone.cameras = count
        yield


async def _mount(provider):
    from pymobiledevice3.exceptions import AlreadyMountedError
    from pymobiledevice3.services.mobile_image_mounter import auto_mount

    for attempt in range(8):
        try:
            with contextlib.suppress(AlreadyMountedError):
                await auto_mount(provider)
            return
        except OSError as e:  # the download broke off, which "requests" reports as a kind of OSError
            if attempt == 7:
                raise ConnectionError("could not download Apple's developer image, check the internet") from e
            await asyncio.sleep(2)


async def _find_agent(provider):
    """The bundle id of an installed WebDriverAgent, or None."""
    from pymobiledevice3.services.installation_proxy import InstallationProxyService

    async with InstallationProxyService(provider) as proxy:
        found = [b for b in await proxy.get_apps() if "WebDriverAgentRunner" in b]
    # The one that helper.py keeps signed goes before one installed by hand, whose signature may be over
    return min(found, key=lambda b: not b.startswith("fleet."), default=None)


class Agent:
    """WebDriverAgent running on a phone. Works as "async with", and .test ends when it does."""

    MJPEG_PORT = 9100
    # Enough to look smooth, small enough for twenty phones on one computer
    VIDEO = {"mjpegServerFramerate": 25, "mjpegServerScreenshotQuality": 45, "mjpegScalingFactor": 60}

    def __init__(self, provider, usb, runner):
        """provider starts it, usb is the lockdown client that reaches its ports."""
        from pymobiledevice3.services.wda import WdaServiceClient

        self.provider, self.usb, self.runner = provider, usb, runner
        self.client = WdaServiceClient(usb, timeout=20)

    async def __aenter__(self):
        from pymobiledevice3.services.dvt.testmanaged.xcuitest import TestConfig, XCUITestService

        config = await TestConfig.create_for(self.provider, self.runner)
        self.test = asyncio.create_task(XCUITestService(self.provider).run(config))
        try:
            await self._wait()
            await self.new_session()
        except BaseException:
            await self.__aexit__()
            raise
        return self

    async def __aexit__(self, *_):
        self.test.cancel()
        with contextlib.suppress(asyncio.CancelledError, Exception):
            await self.test

    async def _wait(self):
        for _ in range(120):
            if self.test.done():
                await self.test  # raises what went wrong
                raise ConnectionError("WebDriverAgent stopped right after starting")
            try:
                await self.client.get_status()
                return
            except Exception:
                await asyncio.sleep(0.5)
        raise TimeoutError("WebDriverAgent did not answer within a minute")

    async def new_session(self):
        await self.client.start_session()
        size = await self.client.get_window_size()
        self.size = size["width"], size["height"]
        with contextlib.suppress(Exception):  # without it the video is only slower
            await self.client._request_json(
                "POST", f"/session/{self.client.session_id}/appium/settings", {"settings": self.VIDEO}
            )

    async def frames(self):
        """Its MJPEG stream, split into JPEG frames."""
        conn = await self.usb.create_service_connection(self.MJPEG_PORT)
        async with conn:
            await conn.sendall(b"GET / HTTP/1.1\r\nHost: localhost\r\n\r\n")
            split = MjpegSplitter()
            while chunk := await conn.recv_any(65536):
                for frame in split.feed(chunk):
                    yield frame


async def _list_apps(provider):
    from pymobiledevice3.services.installation_proxy import InstallationProxyService

    async with InstallationProxyService(provider) as proxy:
        found = await proxy.get_apps()
    return {
        info.get("CFBundleDisplayName") or info.get("CFBundleName") or bundle: bundle
        for bundle, info in found.items()
        if "hidden" not in (info.get("SBAppTags") or [])
    }


class DirectPhone(Phone):
    HID = "com.apple.coredevice.hid.indigo"
    _let_go = None  # the timer that lifts a forgotten finger

    async def run(self):
        from pymobiledevice3.remote.core_device.hid_service import IndigoHIDService, UniversalHIDServiceService
        from pymobiledevice3.remote.userspace_tunnel import UserspaceRsdTunnel

        async with await _connect(self):
            pass
        if Version(self.ios) < Version("17.4"):  # the first iOS that opens this tunnel over USB
            raise NeedsAction(f"iOS {self.ios} does not accept touches from a computer, update the phone")
        self.detail = "Opening the tunnel"
        async with UserspaceRsdTunnel(serial=self.udid) as self.rsd:
            self.detail = "Mounting Apple's developer image (the first time downloads it)"
            await _mount(self.rsd)
            self.provider = self.rsd
        # The input services come from the developer image, so only a new tunnel is sure to list them
        async with UserspaceRsdTunnel(serial=self.udid) as self.rsd:
            self.provider = self.rsd
            if self.HID not in self.rsd.peer_info["Services"]:
                raise NeedsAction(f"iOS {self.ios} does not accept touches from a computer, update the phone")
            async with (
                _cameras(self, self.rsd, 4),
                IndigoHIDService(self.rsd) as self.finger,
                UniversalHIDServiceService(self.rsd) as self.board,
            ):
                self.board_id = None
                self.awake_until = 0
                self.broken = asyncio.get_running_loop().create_future()
                self.status, self.detail = "ready", ""
                video = asyncio.create_task(self._video())
                try:
                    await self._stay_connected()
                finally:
                    video.cancel()
                    await asyncio.wait([video])

    async def act(self, a):
        locking = a.get("action") == "button" and a.get("button") == "lock"
        self.awake_until = 0  # no Shift in the middle of a gesture or a paste
        try:
            await super().act(a)
        finally:
            self.awake_until = 0 if locking else time.monotonic() + 300

    async def _video(self):
        """With WebDriverAgent on the phone its video replaces the screenshots, which are slow for colourful
        screens. Whatever goes wrong with it, the screenshots go on."""
        from pymobiledevice3.lockdown import create_using_usbmux

        try:
            runner = await _find_agent(self.rsd)
            self.helper = "broken" if runner else "missing"
            if runner:
                async with (
                    await create_using_usbmux(serial=self.udid, connection_type="USB") as usb,
                    Agent(self.rsd, usb, runner) as self.agent,
                ):
                    self.streams, self.helper = True, "running"
                    await self.agent.test
        except Exception as e:
            log.warning("no video from WebDriverAgent: %r", e)
        finally:
            self.streams = False

    async def frames(self):
        """The video, for as long as it flows. After that the screenshots take over again."""
        video = self.agent.frames()
        try:
            while True:
                yield await asyncio.wait_for(anext(video), 5)
        except Exception as e:  # also the end of the video
            log.warning("the video stopped, back to screenshots: %r", e)
            self.streams = False
        finally:
            await video.aclose()

    async def _stay_connected(self):
        """Keep a phone in use lit, and raise as soon as it is gone or a service of it died."""
        while True:
            await asyncio.wait([self.broken], timeout=5)
            if self.broken.done():
                raise self.broken.exception()
            await asyncio.wait_for(self.rsd.service.ping(), 10)
            if time.monotonic() < self.awake_until:
                # iOS dims the screen before it locks, and the first touch then only lights it up again.
                # A press of Shift counts as use and does nothing else.
                for state in (1, 2):  # down, up
                    await self._use(self.finger.send_button(0x07, 0xE1, state))

    async def _use(self, call, seconds=15):
        """Await a call to the phone. If the service has failed, run() reconnects everything."""
        try:
            return await asyncio.wait_for(call, seconds)
        except Exception as e:
            if not self.broken.done():
                self.broken.set_exception(ConnectionError(f"lost a service of the phone: {e!r}"))
            raise

    async def image(self, camera=0):
        return await self._use(self._photo(camera), 20)

    async def apps(self):
        return await _list_apps(self.rsd)

    async def drag(self, x1, y1, x2, y2, seconds):
        steps = max(2, round(seconds * 60))
        await self._use(self.finger.drag(x1, y1, x2, y2, steps, seconds, edge=_edge(x1, y1)))

    async def touch(self, phase, x, y):
        if phase == "down":
            self._down = x, y, time.monotonic()
        elif not self._down:
            return
        x0, y0, since = self._down
        if phase == "up":
            self._down = None
            await asyncio.sleep(max(0, since + 0.05 - time.monotonic()))  # iOS misses shorter taps
        await self._point(phase, x, y, _edge(x0, y0))
        if self._let_go:
            self._let_go.cancel()
        if phase != "up":  # the panel repeats itself while a finger rests, so silence means it is gone
            self._let_go = asyncio.get_running_loop().call_later(
                3, lambda: asyncio.ensure_future(self.touch("up", x, y))
            )

    async def _point(self, phase, x, y, edge):
        await self._use(self.finger.send_digitizer(x, y, {"down": 0, "move": 1, "up": 2}[phase], edge=edge))

    async def press(self, x, y, seconds):
        await self._use(self.finger.tap(x, y, seconds))

    async def _copy(self, text):
        from pymobiledevice3.remote.core_device.pasteboard_service import PasteboardService

        async with PasteboardService(self.rsd) as pasteboard:
            await pasteboard.set_text(text)

    async def _keys(self, *usages):
        if self.board_id is None:
            self.board_id = await self._use(self.board.create_keyboard_service())
        await self._use(self.board.send_keyboard(self.board_id, usages))
        await asyncio.sleep(0.04)

    async def type(self, text):
        # Pasting handles every alphabet and is not touched by autocorrect.
        from pymobiledevice3.remote.core_device.hid_service import KEY_LEFT_GUI, KEY_V

        await self._copy(text)
        await self._keys(KEY_LEFT_GUI)
        await self._keys(KEY_LEFT_GUI, KEY_V)
        await self._keys(KEY_LEFT_GUI)
        await self._keys()

    async def forget(self):
        await asyncio.sleep(0.5)  # the paste has to be over
        await self._copy(" ")

    async def char(self, character):
        if character not in CHARACTERS:
            return await self.type(character)
        *held, key = CHARACTERS[character]
        for i in range(1, len(held) + 1):  # iOS ignores Shift and Option that go down together with the key
            await self._keys(*held[:i])
        await self._keys(*held, key)
        await self._keys()

    async def key(self, name):
        from pymobiledevice3.remote.core_device.hid_service import KEY_BACKSPACE, KEY_ENTER

        await self._keys({"enter": KEY_ENTER, "backspace": KEY_BACKSPACE}[name])
        await self._keys()

    async def button(self, name):
        usage = {"home": 0x40, "lock": 0x30, "volume-up": 0xE9, "volume-down": 0xEA}[name]
        # On a sleeping phone the first press lights it up, the second unlocks it and the third goes home
        times = 3 if name == "home" and await asyncio.to_thread(_is_black, await self.image()) else 1
        for i in range(times):
            if i:
                await asyncio.sleep(0.9)
            for state in (1, 2):  # down, up
                await self._use(self.finger.send_button(0x0C, usage, state))
                await asyncio.sleep(0.06)

    async def launch(self, bundle_id, fresh=False):
        if bundle_id == SETTINGS_APP:  # at its first page, not where somebody left it
            return await self.open_url("prefs:root=ROOT")
        if bundle_id == "com.apple.Maps" and fresh:  # it brings an old search back even after being closed
            return await self.open_url(EMPTY_MAP)
        await self._launch(bundle_id, fresh=fresh)

    async def open_url(self, url):
        apps = {"prefs": SETTINGS_APP, "maps": "com.apple.Maps"}
        await self._launch(apps.get(url.split(":")[0], "com.apple.mobilesafari"), url)

    async def _launch(self, bundle_id, url=None, fresh=False):
        """As pymobiledevice3's launch_application, which cannot pass an address."""
        from pymobiledevice3.remote.core_device.app_service import AppServiceService

        options = {
            "arguments": [],
            "environmentVariables": {},
            "standardIOUsesPseudoterminals": True,
            "startStopped": False,
            "terminateExisting": fresh or (bundle_id == SETTINGS_APP and bool(url)),
            "user": {"shortName": "mobile"},
            "platformSpecificOptions": plistlib.dumps({}),
        }
        if url:
            options["payloadURL"] = {"relative": url}
        request = {
            "applicationSpecifier": {"bundleIdentifier": {"_0": bundle_id}},
            "options": options,
            "standardIOIdentifiers": {},
        }
        async with AppServiceService(self.rsd) as service:
            await service.invoke("com.apple.coredevice.feature.launchapplication", request)


class NativePhone(DirectPhone):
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
            self.provider = self.rsd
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

    async def image(self, camera=0):
        # ponytail: assumes the framebuffer and touch axes agree, true in portrait. Rotate by
        # stream._display_rotation if landscape apps turn out to need it.
        return (await self.capture.capture_screenshot(self.display))["image"]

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

    async def _point(self, phase, x, y, edge):
        await self._touch("release" if phase == "up" else "contact", x, y)

    async def _touch(self, kind, x, y):
        await self._hid("_handle_touch", type=kind, x=round(x * 65535), y=round(y * 65535))

    async def _keys(self, *usages):
        await self._hid("_handle_key", usages=list(usages))
        await asyncio.sleep(0.03)

    async def _copy(self, text):
        await self.stream._clipboard_set(text=text)

    async def button(self, name):
        await self._hid("_handle_button", name=name)


class WdaPhone(Phone):
    wda = None  # stays None without WebDriverAgent: the phone can then be watched, but not touched

    async def run(self):
        async with await _connect(self) as lockdown:
            self.detail = "Mounting Apple's developer image (the first time downloads it)"
            await _mount(lockdown)
        # The services in the image are only offered to connections made after it was mounted
        async with await _connect(self) as self.lockdown:
            self.provider = self.lockdown
            await self._serve(self.lockdown)

    async def _serve(self, provider):
        runner = await _find_agent(self.lockdown)
        self.helper = "broken" if runner else "missing"
        if runner:
            self.detail = "Starting WebDriverAgent"
            try:
                async with Agent(provider, self.lockdown, runner) as self.agent:
                    self.wda, self.streams, self.helper = self.agent.client, True, "running"
                    self.status, self.detail = "ready", ""
                    await self.agent.test
                    return
            except Exception as e:
                if self.wda:  # it worked until now, so connect anew
                    raise
                log.warning("WebDriverAgent does not start: %r", e)
        await self._watch_only(provider)

    async def _watch_only(self, provider):
        from pymobiledevice3.services.dvt.instruments.dvt_provider import DvtProvider
        from pymobiledevice3.services.dvt.instruments.process_control import ProcessControl

        async with DvtProvider(provider) as dvt, ProcessControl(dvt) as self.starter, _cameras(self, provider, 3):
            broken = ", and the one on this phone does not start" if self.helper == "broken" else ""
            self.status, self.detail = "ready", f"iOS {self.ios} {NO_TOUCH}{broken}"
            while True:
                await asyncio.sleep(5)
                await asyncio.wait_for(self.image(), 15)  # raises when the phone is gone

    def _need_wda(self):
        if self.wda is None:
            raise ValueError(f"iOS {self.ios} {NO_TOUCH}")

    async def _call(self, path, payload):
        """POST to the session, opening a new one when WebDriverAgent has dropped it."""
        from pymobiledevice3.exceptions import WdaError

        self._need_wda()
        for attempt in (1, 2):
            try:
                return await self.wda._request_json("POST", f"/session/{self.wda.session_id}{path}", payload)
            except WdaError as e:
                if attempt == 2 or "session" not in str(e).lower():
                    raise
                await self.agent.new_session()

    async def image(self, camera=0):
        if self.wda is None:
            return await self._photo(camera)
        return base64.b64decode((await self.wda._request_json("GET", "/screenshot"))["value"])

    async def apps(self):
        return await _list_apps(self.lockdown)

    async def drag(self, x1, y1, x2, y2, seconds):
        self._need_wda()
        w, h = self.agent.size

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
        if name == "home" and self.wda is None:
            await self.starter.launch("com.apple.springboard", kill_existing=False)
        elif name == "home":
            await self.wda._request_json("POST", "/wda/homescreen", {})
        elif name == "lock":
            await self._call("/wda/lock", {})
        else:
            await self._call("/wda/pressButton", {"name": {"volume-up": "volumeUp", "volume-down": "volumeDown"}[name]})

    async def launch(self, bundle_id, fresh=False):
        if self.wda is None:
            await self.starter.launch(bundle_id, kill_existing=fresh)
            return
        await self._call("/wda/apps/launch", {"bundleId": bundle_id})

    async def open_url(self, url):
        await self._call("/url", {"url": url})

    def frames(self):
        return self.agent.frames()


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
    kind = NativePhone if ios >= NATIVE_MIN_IOS else DirectPhone if ios >= DIRECT_MIN_IOS else WdaPhone
    return kind(udid, live_port)
