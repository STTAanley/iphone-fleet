"""What does somebody standing THERE see when searching for a place? For local businesses and those who advise them.

Puts the phones at given places, searches in Apple Maps, and collects the order of the results with a screenshot of
each place as proof. No AI and no cost. It reads the screen with ocr.py, so it works on Windows only.
"""

import asyncio
import csv
import io
import re
import time
from urllib.parse import quote

from . import ocr
from .phones import EMPTY_MAP

DISTANCE = re.compile(r"^(\d+(?:[.,]\d+)?) ?(m|km)\b\W*(.*)")  # "300 m · Mikołajska 16, Kraków"
RATING = re.compile(r"(\d[.,]\d) ?\((\d[\d .]*)")  # "4.5 (64) (Tripadvisor)"
SHARE = re.compile(r"(\d{1,3}) ?%")  # "89% recommend", instead of a rating
TOTAL = re.compile(r"^(\d+) (?:znalezion|found|result)")
COLUMNS = [
    "phrase",
    "time",
    "place",
    "found",
    "position",
    "yours",
    "name",
    "metres",
    "details",
    "hours",
    "rating",
    "reviews",
]
POLISH = [
    "hasło",
    "czas",
    "miejsce",
    "znaleziono",
    "pozycja",
    "Twój",
    "nazwa",
    "metry",
    "opis",
    "godziny",
    "ocena",
    "opinie",
]


def results(texts):
    """The entries on one screen: the name stands right above the distance, hours and rating right below."""
    left = sorted((t for t in texts if t[1] < 0.6), key=lambda t: t[2])
    found = []
    marks = [y for text, _, y in left if DISTANCE.match(text)]
    for text, _, y in left:
        m = DISTANCE.match(text)
        above = [t for t, _, y2 in left if 0.008 < y - y2 < 0.035]
        if not m or not above:
            continue
        end = min([y + 0.1, *(other - 0.035 for other in marks if other > y)])  # up to the next entry's name
        below = [t for t, _, y2 in left if y + 0.008 < y2 < end]
        rating = next((r for r in map(RATING.search, below) if r), None)
        share = next((s for s in map(SHARE.search, below) if s), None)
        found.append(
            {
                "name": above[-1],
                "metres": round(float(m[1].replace(",", ".")) * (1000 if m[2] == "km" else 1)),
                "details": m[3].strip(" ·•.-"),
                "hours": next((t for t in below if re.search(r"\d:\d\d|24", t) and not RATING.search(t)), ""),
                "rating": rating[1].replace(",", ".") if rating else f"{share[1]}%" if share else "",
                "reviews": re.sub(r"\D", "", rating[2]) if rating else "",
            }
        )
    return found


class Ranking:
    """One search at many places, shared out among the phones. `rows` fills up while it runs."""

    def __init__(self, phrase, places, folder, mine="", language="en", top=20, pause=1.0):
        self.phrase, self.places, self.top, self.pause = phrase, places, top, pause
        self.mine, self.language = mine.strip().lower(), language
        self.started, self.total, self.done = time.strftime("%Y-%m-%d %H:%M"), len(places), 0
        safe = re.sub(r"[^\w -]", "", phrase)[:40]
        self.folder = folder / f"{time.strftime('%Y-%m-%d %H.%M.%S')} {safe}"
        self.rows, self.errors, self.job = [], [], None

    def view(self):
        state = {k: getattr(self, k) for k in ("phrase", "started", "total", "done", "rows", "errors")}
        return state | {"busy": bool(self.job and not self.job.done()), "folder": str(self.folder)}

    async def run(self, phones):
        self.folder.mkdir(parents=True, exist_ok=True)
        waiting = list(self.places)

        async def work(phone):  # every phone takes the next place until none is left
            async with phone.busy:
                try:
                    while waiting:
                        place, *point = waiting.pop(0)
                        try:
                            order, found = await self.look(phone, place, *point)
                            now = {"phrase": self.phrase, "time": time.strftime("%Y-%m-%d %H:%M"), "place": place}
                            for i, entry in enumerate(order, 1):
                                yours = "x" if self.mine and self.mine in entry["name"].lower() else ""
                                self.rows.append(now | {"found": found, "position": i, "yours": yours} | entry)
                        except Exception as e:
                            self.errors.append(f"{place}: {getattr(e, 'detail', None) or e}")
                        self.done += 1
                finally:
                    await phone.act({"action": "open_url", "url": EMPTY_MAP})
                    await phone.act({"action": "reset_location"})
                    await phone.act({"action": "button", "button": "home"})

        await asyncio.gather(*map(work, phones), return_exceptions=True)
        (self.folder / "ranking.csv").write_bytes(self.table())

    def table(self):
        """For Excel, which wants a mark at the start to show ą and ł, and in Europe semicolons."""
        out = io.StringIO()
        writer = csv.DictWriter(out, COLUMNS, delimiter=";", lineterminator="\r\n")
        writer.writerow(dict(zip(COLUMNS, POLISH if self.language == "pl" else COLUMNS, strict=True)))
        for row in sorted(self.rows, key=lambda r: (r["place"], r["position"])):  # a name like "=1+1" is no formula
            writer.writerow(
                {k: "'" + v if isinstance(v, str) and v.startswith(tuple("=+-@")) else v for k, v in row.items()}
            )
        return ("\ufeff" + out.getvalue()).encode()

    async def look(self, phone, place, latitude, longitude):
        await phone.act({"action": "set_location", "latitude": latitude, "longitude": longitude})
        # Maps searches in the part of the map it showed last, so without this the same place gives other results
        await phone.act({"action": "open_url", "url": EMPTY_MAP})
        await asyncio.sleep(2 * self.pause)
        near = f"&sll={latitude},{longitude}&sspn=0.03,0.03"
        await phone.act({"action": "open_url", "url": f"maps://?q={quote(self.phrase)}{near}"})
        await asyncio.sleep(5 * self.pause)
        safe = re.sub(r"[^\w -]", "", place) or "place"
        seen, total = {}, None
        pull = {"action": "swipe", "x1": 0.5, "y1": 0.66, "x2": 0.5, "y2": 0.1, "seconds": 0.3}  # the list over the map
        further = {"action": "swipe", "x1": 0.5, "y1": 0.8, "x2": 0.5, "y2": 0.4, "seconds": 0.5}
        for page in range(12):
            picture, _ = await phone.screen(1792)
            (self.folder / f"{safe} {page}.jpg").write_bytes(picture)
            before, texts = len(seen), await ocr.read(picture)
            total = total or next((int(m[1]) for m in (TOTAL.match(t) for t, _, _ in texts) if m), None)
            for entry in results(texts):
                key = entry["name"].lower(), entry["metres"]
                # An entry cut off at the edge of one screen is whole on the next
                if key not in seen or len(str(entry)) > len(str(seen[key])):
                    seen[key] = entry
            if len(seen) >= min(self.top, total or self.top) or (page and len(seen) == before):
                break
            await phone.act(further if page else pull)
            await asyncio.sleep(1.3 * self.pause)
        return list(seen.values())[: self.top], total or len(seen)
