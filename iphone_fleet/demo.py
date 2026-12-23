"""A drawn iPhone with three tiny apps, to try the panel and the agent without hardware."""

import asyncio
import io
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps

from .phones import Phone

W, H = 390, 844
WALLPAPERS = [
    ("#ff9e7d", "#3b1d5e"),
    ("#7de0ff", "#14306b"),
    ("#ffd27d", "#8a2f4b"),
    ("#9ef0c4", "#0f4a55"),
    ("#d8b4ff", "#2b2a78"),
]
APPS = {"Notes": "#f7c948", "Settings": "#8e8e93", "Messages": "#34c759", "Shop": "#ff375f"}
# Named as on a real iPhone, so that scripts and tasks work the same
BUNDLES = {
    "Notes": "com.apple.mobilenotes",
    "Settings": "com.apple.Preferences",
    "Messages": "com.apple.MobileSMS",
    "Shop": "demo.shop",
}


def _font(size):
    for name in ("segoeui.ttf", "Helvetica.ttc", "DejaVuSans.ttf"):  # Pillow's own font has no ą, ł, ż
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            pass
    return ImageFont.load_default(size)


class DemoPhone(Phone):
    def __init__(self, udid, live_port):
        super().__init__(udid, live_port)
        self.ios, self.name = "demo", udid.replace("demo-", "Demo ")
        # The drawn screens have the shape of an iPhone 12 or newer, so the demo shows such models
        shapes = json.loads((Path(__file__).parent / "web" / "iphones.json").read_text(encoding="utf-8"))
        kinds = [k for k, s in shapes.items() if s["top"] in ("notch", "island") and "open" not in s]
        self.product = kinds[int(udid.split("-")[1]) * 5 % len(kinds)]
        self.model = shapes[self.product]["name"]
        self.app = None
        self.notes, self.sent, self.signed_in = [], [], ""
        self.written, self.focused = {}, ""  # what stands in the fields of the app, and which one is active
        self.wifi = True
        self.drawn = None, b""
        self.cameras = 4
        top, bottom = WALLPAPERS[int(udid.split("-")[1]) % len(WALLPAPERS)]
        shade = Image.radial_gradient("L").resize((W * 2, H + 300)).crop((W // 2, 300, W // 2 + W, H + 300))
        self.wallpaper = ImageOps.colorize(shade, top, bottom)

    async def run(self):
        self.status = "ready"
        await asyncio.Event().wait()

    # The buttons on the current screen as (x1, y1, x2, y2, label, fill, handler)
    def _targets(self):
        if self.app is None:
            return [
                (24 + 90 * i, 120, 96 + 90 * i, 192, name, color, lambda n=name: self._open(n))
                for i, (name, color) in enumerate(APPS.items())
            ]
        if self.app == "Settings":
            state = "ON" if self.wifi else "OFF"
            return [(20, 140, 370, 200, f"Wi-Fi: {state}", "#34c759" if self.wifi else "#c7c7cc", self._toggle)]
        if self.app == "Shop":
            user, password = self.written.get("user"), "•" * len(self.written.get("password", ""))
            return [
                (20, 140, 370, 200, user or "User name", "#ffffff", lambda: self._focus("user")),
                (20, 215, 370, 275, password or "Password", "#ffffff", lambda: self._focus("password")),
                (250, 295, 370, 345, "Sign in", "#007aff", self._submit),
            ]
        label = {"Notes": "Save", "Messages": "Send"}[self.app]
        return [
            (20, 140, 370, 200, self.written.get("text") or "Tap to write", "#ffffff", lambda: self._focus("text")),
            (250, 220, 370, 270, label, "#007aff", self._submit),
        ]

    def _open(self, name):
        self.app, self.written, self.focused = name, {}, ""

    def _toggle(self):
        self.wifi = not self.wifi

    def _focus(self, field):
        self.focused = field

    def _submit(self):
        if self.app == "Shop" and self.written.get("user") and self.written.get("password"):
            self.signed_in = self.written["user"]
        elif self.written.get("text"):
            (self.notes if self.app == "Notes" else self.sent).append(self.written["text"])
        self.written, self.focused = {}, ""

    async def image(self, camera=0):
        await asyncio.sleep(0.1)  # a real phone needs at least this long
        looks = (self.app, str(self.written), self.focused, self.signed_in, self.wifi, len(self.notes), len(self.sent))
        if looks != self.drawn[0]:
            self.drawn = looks, await asyncio.to_thread(self._draw)
        return self.drawn[1]

    def _draw(self):
        img = self.wallpaper.copy() if self.app is None else Image.new("RGB", (W, H), "#f2f2f7")
        d = ImageDraw.Draw(img)
        d.text((20, 14), "9:41", fill="white" if self.app is None else "black", font=_font(16))
        if self.app:
            d.text((20, 80), self.app, fill="black", font=_font(32))
        for x1, y1, x2, y2, label, fill, _ in self._targets():
            field = fill == "#ffffff"
            empty = label in ("Tap to write", "User name", "Password")
            active = field and self.focused and (self.app != "Shop" or (y1 < 200) == (self.focused == "user"))
            outline = "#007aff" if active else None
            d.rounded_rectangle((x1, y1, x2, y2), 16, fill=fill, outline=outline, width=2)
            if self.app is None:
                d.text(((x1 + x2) / 2, y2 + 14), label, fill="white", font=_font(16), anchor="mm")
            else:
                color = ("#8e8e93" if empty else "black") if field else "white"
                d.text((x1 + 16, (y1 + y2) / 2), label, fill=color, font=_font(18), anchor="lm")
        lines = {"Notes": self.notes, "Messages": self.sent}.get(self.app, [])
        if self.app == "Shop" and self.signed_in:
            lines = [f"Signed in as {self.signed_in}"]
        for i, line in enumerate(lines[-10:]):
            d.text((24, (380 if self.app == "Shop" else 300) + 34 * i), f"- {line}", fill="black", font=_font(18))
        out = io.BytesIO()
        img.save(out, "PNG")
        return out.getvalue()

    async def simulate_location(self, place):
        pass

    async def apps(self):
        return BUNDLES

    async def press(self, x, y, seconds):
        x, y = x * W, y * H
        for x1, y1, x2, y2, _, _, handler in self._targets():
            if x1 <= x <= x2 and y1 <= y <= y2:
                return handler()
        self.focused = ""

    async def drag(self, x1, y1, x2, y2, seconds):
        if y1 > 0.93 and y2 < y1:
            self.app, self.focused = None, ""

    async def type(self, text):
        if not self.focused:
            raise ValueError("no text field is active, tap one first")
        self.written[self.focused] = self.written.get(self.focused, "") + text

    async def key(self, name):
        if name == "backspace" and self.focused:
            self.written[self.focused] = self.written.get(self.focused, "")[:-1]
        elif self.focused:
            self._submit()

    async def button(self, name):
        if name == "home":
            self.app, self.focused = None, ""

    async def launch(self, bundle_id, fresh=False):
        self._open(next(name for name, bundle in BUNDLES.items() if bundle == bundle_id))
