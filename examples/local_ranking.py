"""What does somebody standing HERE see when searching for a place? For local businesses and those who advise them.

Puts the phones at the given places, searches in Apple Maps and writes the order of the results to a spreadsheet file,
with a screenshot of each place as proof. No AI and no cost. iphone-fleet has to be running, on Windows, with at least
one iPhone with iOS 17.4 or newer.

python examples/local_ranking.py "pizzeria" "Rynek 50.0617,19.9373" "Kazimierz 50.0515,19.9449" [--mine "Santa Maria"]
"""

import argparse
import asyncio
import csv
import re
import time
from pathlib import Path

import httpx

from iphone_fleet import ocr

DISTANCE = re.compile(r"^(\d+(?:[.,]\d+)?) ?(m|km)\b\W*(.*)")  # "300 m · Mikołajska 16, Kraków"


def results(texts):
    """[(name, metres, address)] from the texts of one screen: the name stands right above the distance."""
    left = sorted((t for t in texts if t[1] < 0.6), key=lambda t: t[2])
    found = []
    for i, (text, _, y) in enumerate(left):
        m = DISTANCE.match(text)
        above = [t for t, _, y2 in left[:i] if 0.008 < y - y2 < 0.035]
        if m and above:
            metres = float(m[1].replace(",", ".")) * (1000 if m[2] == "km" else 1)
            found.append((above[-1], round(metres), m[3].strip(" ·•.-")))
    return found


async def look(http, udid, phrase, name, lat, lon, top, folder):
    async def act(**action):
        (await http.post(f"/api/devices/{udid}/act", json=action)).raise_for_status()

    async def screen():
        r = await http.get(f"/api/devices/{udid}/screen", params={"long_edge": 1792})
        return r.raise_for_status().content

    await act(action="set_location", latitude=lat, longitude=lon)
    await asyncio.sleep(1.5)
    await act(action="open_url", url=f"maps://?q={phrase.replace(' ', '%20')}&sll={lat},{lon}&sspn=0.03,0.03")
    await asyncio.sleep(5)
    (folder / f"{name}.jpg").write_bytes(await screen())
    await act(action="swipe", x1=0.5, y1=0.66, x2=0.5, y2=0.1, seconds=0.3)  # pull the list up over the map
    seen = {}
    for _ in range(8):
        await asyncio.sleep(1.3)
        before = len(seen)
        for place, metres, address in results(await ocr.read(await screen())):
            seen.setdefault(place.lower(), (place, metres, address))
        if len(seen) >= top or len(seen) == before:
            break
        await act(action="swipe", x1=0.5, y1=0.8, x2=0.5, y2=0.35, seconds=0.5)
    return list(seen.values())[:top]


async def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("phrase")
    p.add_argument("places", nargs="+", help='"name latitude,longitude"')
    p.add_argument("--mine", default="", help="part of your own place's name, to be told its position")
    p.add_argument("--top", type=int, default=10)
    p.add_argument("--panel", default="http://127.0.0.1:8787")
    a = p.parse_args()
    places = [(n.strip(), *map(float, c.split(","))) for n, c in (x.rsplit(" ", 1) for x in a.places)]
    folder = Path(f"ranking {time.strftime('%Y-%m-%d %H.%M')}")
    folder.mkdir(exist_ok=True)
    async with httpx.AsyncClient(base_url=a.panel, timeout=60) as http:
        devices = (await http.get("/api/state")).json()["devices"]
        phones = [d["udid"] for d in devices if d["status"] == "ready" and d["ios"][:2] >= "17" and d["ios"] != "demo"]
        if not phones:
            raise SystemExit("No iPhone with iOS 17.4 or newer is ready")
        waiting, rows = asyncio.Queue(), []
        for place in places:
            waiting.put_nowait(place)

        async def work(udid):  # every phone takes the next place until none is left
            while not waiting.empty():
                name, lat, lon = waiting.get_nowait()
                order = await look(http, udid, a.phrase, name, lat, lon, a.top, folder)
                mine = next((i for i, r in enumerate(order, 1) if a.mine and a.mine.lower() in r[0].lower()), None)
                print(
                    f"{name}: {', '.join(r[0] for r in order[:3])}"
                    + (f" | yours: {mine or 'not found'}" if a.mine else "")
                )
                rows.extend([name, i, *r] for i, r in enumerate(order, 1))
            for action in ({"action": "reset_location"}, {"action": "button", "button": "home"}):
                await http.post(f"/api/devices/{udid}/act", json=action)

        await asyncio.gather(*map(work, phones))
    with open(folder / "ranking.csv", "w", newline="", encoding="utf-8-sig") as f:
        csv.writer(f, delimiter=";").writerows([["place", "position", "name", "metres", "address"], *sorted(rows)])
    print("Saved in:", folder.resolve())


if __name__ == "__main__":
    asyncio.run(main())
