"""Runs the real hub with simulated phones and a scripted stand-in for the AI provider."""

import asyncio
import io
import json
import os
import subprocess
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from PIL import Image

from iphone_fleet.agent import parse_reply
from iphone_fleet.hub import free_port
from iphone_fleet.phones import DirectPhone, MjpegSplitter, NativePhone, WdaPhone


def test_parse_reply():
    assert parse_reply('Sure! ```json\n{"thought":"t","action":{"action":"tap","x":100,"y":50}}```', "pixel", (200, 400)) == (
        "t", {"action": "tap", "x": 0.5, "y": 0.125}, False)  # fmt: skip
    assert parse_reply('{"action":"tap","x":"500","y":1000,"risky":true}', "norm1000", (200, 400))[1:] == (
        {"action": "tap", "x": 0.5, "y": 1.0}, True)  # fmt: skip
    for bad in (
        "no json",
        '{"action": 5}',
        '{"action":{"action":"tap","x":1200,"y":5}}',
        '{"action":{"action":"tap","x":NaN,"y":5}}',
    ):
        with pytest.raises(ValueError):
            parse_reply(bad, "norm1000", (200, 400))


def test_mjpeg_splitter_with_any_chunking():
    head = b"--BoundaryString\r\nContent-type: image/jpeg\r\nContent-Length: %d\r\n\r\n"
    frames = [b"\xff\xd8one\r\n\r\n", b"\xff\xd8second"]
    stream = b"HTTP/1.0 200 OK\r\nServer: WDA\r\n\r\n" + b"".join(head % len(f) + f + b"\r\n\r\n" for f in frames)
    for size in (1, 7, 4096):
        split = MjpegSplitter()
        assert [f for i in range(0, len(stream), size) for f in split.feed(stream[i : i + size])] == frames


def test_native_touch_revives_the_stream_and_the_input_channel():
    calls = []

    class Stream:
        _device_silent = True

        async def _ensure_fresh_stream(self, force):
            calls.append(("stream", force))
            self._device_silent = False

        async def _stop_hid(self):
            calls.append("reopen")

        async def _handle_touch(self, body):
            touch = json.loads(body)
            calls.append((touch["type"], touch["x"], touch["y"]))
            if len(calls) == 2:
                raise ConnectionError("input channel died")
            return 200, b"ok"

    phone = NativePhone("x", 0)
    phone.stream = Stream()
    asyncio.run(phone.act({"action": "tap", "x": 0.5, "y": 1}))
    contact, release = ("contact", 32768, 65535), ("release", 32768, 65535)
    assert calls == [("stream", True), contact, "reopen", contact, ("stream", False), release]


def test_direct_touch_marks_edge_swipes_and_reports_a_lost_service():
    class Finger:
        edges, sent = [], []

        async def drag(self, *path, edge):
            self.edges.append(edge)

        async def tap(self, *where):
            raise ConnectionError("the phone closed the channel")

        async def send_button(self, page, usage, state):
            self.sent.append(usage)

    async def scenario():
        phone = DirectPhone("x", 0)
        phone.finger, phone.broken = Finger(), asyncio.get_running_loop().create_future()
        for x1, y1, x2, y2 in ((0.5, 1, 0.5, 0.3), (0.5, 0, 0.5, 0.5), (0, 0.5, 0.6, 0.5), (0.5, 0.7, 0.5, 0.3)):
            await phone.act({"action": "swipe", "x1": x1, "y1": y1, "x2": x2, "y2": y2})
        assert Finger.edges == [3, 1, 2, 0]  # bottom, top, left, none
        assert phone.awake_until > time.monotonic()  # a phone in use stays lit
        await phone.act({"action": "button", "button": "lock"})
        assert phone.awake_until == 0  # and a locked one stays dark
        for color, presses in (("black", 3), ("white", 1)):  # a sleeping phone has to be woken and unlocked first
            picture = io.BytesIO()
            Image.new("RGB", (8, 8), color).save(picture, "PNG")
            phone.image = lambda picture=picture: asyncio.sleep(0, picture.getvalue())
            Finger.sent.clear()
            await phone.act({"action": "button", "button": "home"})
            assert Finger.sent == [0x40] * presses * 2  # down and up
        reports = []
        phone._keys = lambda *down: asyncio.sleep(0, reports.append(down))
        await phone.act({"action": "key", "key": "Ą"})  # Shift, then Option, then the letter, then let go
        assert reports == [(0xE1,), (0xE1, 0xE2), (0xE1, 0xE2, 4), ()]
        with pytest.raises(ValueError):
            await phone.act({"action": "key", "key": "ab"})
        moments = []
        phone._point = lambda *what: asyncio.sleep(0, moments.append(what))
        await phone.act({"action": "touch", "phase": "move", "x": 0.5, "y": 0.5})  # nothing is down yet
        for phase, y in (("down", 0.99), ("move", 0.6), ("up", 0.3)):
            await phone.act({"action": "touch", "phase": phase, "x": 0.5, "y": y})
        assert moments == [("down", 0.5, 0.99, 3), ("move", 0.5, 0.6, 3), ("up", 0.5, 0.3, 3)]  # from the bottom edge
        with pytest.raises(ConnectionError):
            await phone.act({"action": "tap", "x": 0.5, "y": 0.5})
        assert isinstance(phone.broken.exception(), ConnectionError)  # run() sees this and reconnects

    asyncio.run(scenario())


def test_ios_16_without_the_helper_app_can_be_watched_but_not_touched():
    started = []

    class Starter:
        async def launch(self, bundle_id, kill_existing):
            started.append(bundle_id)

    phone = WdaPhone("x", 0)
    phone.starter = Starter()
    asyncio.run(phone.act({"action": "button", "button": "home"}))
    assert started == ["com.apple.springboard"]
    for action in (
        {"action": "tap", "x": 0.5, "y": 0.5},
        {"action": "scroll", "direction": "down"},
        {"action": "type", "text": "a"},
        {"action": "button", "button": "lock"},
    ):
        with pytest.raises(ValueError, match="WebDriverAgent"):
            asyncio.run(phone.act(action))


def test_screenshots_take_over_when_the_video_stops():
    class Agent:
        async def frames(self):
            yield b"1"
            yield b"2"

    async def watch():
        phone = DirectPhone("x", 0)
        phone.agent, phone.streams = Agent(), True
        seen = [frame async for frame in phone.frames()]
        return seen, phone.streams

    assert asyncio.run(watch()) == ([b"1", b"2"], False)


def test_developer_mode_is_turned_on_only_when_allowed(monkeypatch, tmp_path):
    from iphone_fleet import hub as module

    turned_on = []

    async def enable(udid):
        turned_on.append(udid)
        if udid == "locked":
            raise ValueError("The phone has a passcode")

    monkeypatch.setattr(module, "HOME", tmp_path)
    monkeypatch.setattr(module, "enable_developer_mode", enable)
    monkeypatch.setattr(module.Device, "start", lambda self: None)
    monkeypatch.setattr(module.Device, "refresh", lambda self: asyncio.sleep(0))

    async def scenario():
        hub = module.Hub()
        hub.connected = lambda: asyncio.sleep(0, ["open", "locked", "fine"])
        hub.devices = {u: module.Device(u, None, {}) for u in ("open", "locked", "fine")}
        for u in ("open", "locked"):
            hub.devices[u].state = {"status": "needs_action", "detail": "Turn on Settings > ... > Developer Mode"}
        for allowed in (False, True):
            hub.settings["auto_developer_mode"] = allowed
            watching = asyncio.create_task(hub.watch())
            await asyncio.sleep(1.3)  # two rounds
            watching.cancel()
            assert sorted(turned_on) == (["locked", "open"] if allowed else [])  # and each only once
        assert not any(d.switching for d in hub.devices.values())

    asyncio.run(scenario())


class FakeAI(BaseHTTPRequestHandler):
    """Answers with the next line of the script that the task names; the step number is read from the prompt."""

    scripts = {
        "note": [
            {"action": "open_app", "app": "Notes"},
            {"action": "tap", "x": 500, "y": 200},
            {"action": "type", "text": "żółw"},
            {"action": "tap", "x": 795, "y": 290, "risky": True},
            {"action": "ask_user", "question": "Color?"},
            {"action": "done", "success": True, "result": "saved"},
        ],
        "forever": [{"action": "wait", "seconds": 0.5}] * 100,
        "nonsense": ["what?"] * 9,
    }

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        text, image = body["messages"][1]["content"]
        assert image["image_url"]["url"].startswith("data:image/jpeg;base64,")
        assert self.headers["authorization"] == "Bearer secret-key"
        name = text["text"].split()[1]
        done = (
            0
            if "nothing yet" in text["text"]
            else text["text"].split("Done so far:")[1].split("Texts on the screen")[0].strip().count("\n") + 1
        )
        reply = {
            "choices": [{"message": {"content": json.dumps(self.scripts[name][done])}}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 2},
        }
        data = json.dumps(reply).encode()
        self.send_response(200)
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture(scope="module")
def hub(tmp_path_factory):
    home = tmp_path_factory.mktemp("home")
    ai = ThreadingHTTPServer(("127.0.0.1", 0), FakeAI)
    threading.Thread(target=ai.serve_forever, daemon=True).start()
    port = free_port()
    command = [sys.executable, "-m", "iphone_fleet", "--demo", "2", "--port", str(port), "--no-browser"]
    process = subprocess.Popen(command, env={**os.environ, "IPHONE_FLEET_HOME": str(home), "FAKE_KEY": "secret-key"})
    http = httpx.Client(base_url=f"http://127.0.0.1:{port}", timeout=20)
    provider = {
        "name": "Fake",
        "type": "openai",
        "base_url": f"http://127.0.0.1:{ai.server_port}/v1",
        "coords": "norm1000",
        "max_parallel": 2,
        "api_key": "env:FAKE_KEY",
    }

    def up():
        try:
            return [d["status"] for d in http.get("/api/state").json()["devices"]] == ["ready", "ready"]
        except httpx.HTTPError:
            return False

    try:
        wait(up, 40)
        assert http.put("/api/providers/fake", json=provider).status_code == 200
        http.port, http.home, http.provider = port, home, provider
        yield http
    finally:
        process.terminate()


def wait(condition, seconds=20):
    end = time.monotonic() + seconds
    while not (value := condition()):
        assert time.monotonic() < end, "timed out"
        time.sleep(0.1)
    return value


def start(hub, task, *udids, **more):
    return [
        r["id"]
        for r in hub.post("/api/runs", json={"udids": udids, "task": task, "provider": "fake", **more})
        .raise_for_status()
        .json()
    ]


def run_in(hub, run_id, status):
    return wait(lambda: (r := hub.get(f"/api/runs/{run_id}").json())["status"] == status and r)


def test_two_phones_with_approval_and_question(hub):
    for run_id in start(hub, "note", "demo-01", "demo-02"):
        assert run_in(hub, run_id, "waiting")["question"]["kind"] == "approval"
        hub.post(f"/api/runs/{run_id}/answer", json={"answer": True}).raise_for_status()
        wait(lambda: (hub.get(f"/api/runs/{run_id}").json()["question"] or {}).get("kind") == "question")
        assert hub.post(f"/api/runs/{run_id}/answer", json={"answer": " "}).status_code == 400
        hub.post(f"/api/runs/{run_id}/answer", json={"answer": "blue"}).raise_for_status()
        done = run_in(hub, run_id, "done")
        assert done["result"] == "saved" and done["tokens_in"] == 60
        assert [s["outcome"] for s in done["steps"]] == ["ok"] * 4 + ["the owner answered: blue", "finished"]


def test_refused_step_is_not_done(hub):
    (run_id,) = start(hub, "note", "demo-01")
    run_in(hub, run_id, "waiting")
    before = hub.get("/api/devices/demo-01/screen").content
    hub.post(f"/api/runs/{run_id}/answer", json={"answer": "yes"})  # only a real true allows it
    wait(lambda: hub.get(f"/api/runs/{run_id}").json()["step_count"] == 5)
    assert hub.get(f"/api/runs/{run_id}").json()["steps"][3]["outcome"] == "the owner refused this step"
    assert hub.get("/api/devices/demo-01/screen").content == before
    hub.post(f"/api/runs/{run_id}/stop")
    run_in(hub, run_id, "stopped")


def test_pause_stop_and_queue(hub):
    first, second = start(hub, "forever", "demo-01") + start(hub, "forever", "demo-01")
    wait(lambda: hub.get(f"/api/runs/{first}").json()["step_count"] >= 2)
    assert hub.get(f"/api/runs/{second}").json()["status"] == "queued"
    hub.post(f"/api/runs/{first}/pause")
    steps = run_in(hub, first, "paused")["step_count"]
    time.sleep(1.5)
    assert hub.get(f"/api/runs/{first}").json()["step_count"] == steps
    hub.post(f"/api/runs/{first}/resume")
    wait(lambda: hub.get(f"/api/runs/{first}").json()["step_count"] > steps)
    hub.post("/api/stop_all")
    run_in(hub, first, "stopped"), run_in(hub, second, "stopped")


def test_limits_and_unusable_model(hub):
    a, b = start(hub, "nonsense", "demo-01") + start(hub, "forever", "demo-02", max_steps=2)
    assert "unusable replies" in run_in(hub, a, "failed")["result"]
    assert run_in(hub, b, "failed")["step_count"] == 2


def test_keys_stay_on_this_computer(hub):
    assert "FAKE_KEY" not in hub.get("/api/state").text

    # saving without a key keeps it, unless the address changed: then it would leak to the new one
    def saved():
        return json.loads((hub.home / "config.json").read_text())["providers"]["fake"]["api_key"]

    hub.put("/api/providers/fake", json={**hub.provider, "api_key": ""})
    assert saved() == "env:FAKE_KEY"
    hub.put("/api/providers/fake", json={**hub.provider, "api_key": "", "base_url": "http://elsewhere/v1"})
    assert saved() == ""
    hub.put("/api/providers/fake", json=hub.provider)


def test_other_sites_are_refused(hub):
    for headers in (
        {"origin": "http://evil.example"},
        {"origin": "null"},
        {"host": "evil.example"},
        {"sec-fetch-site": "cross-site"},
    ):
        assert hub.get("/api/state", headers=headers).status_code == 403, headers


def test_location(hub):
    act = lambda **a: hub.post("/api/devices/demo-02/act", json=a).status_code
    place = lambda: next(d for d in hub.get("/api/state").json()["devices"] if d["udid"] == "demo-02")["location"]
    assert act(action="set_location", latitude=91, longitude=0) == 400
    assert act(action="set_location", latitude=-33.8568, longitude=151.2153) == 200
    wait(lambda: place() == [-33.8568, 151.2153])
    assert act(action="reset_location") == 200
    wait(lambda: place() is None)


def test_one_action_on_many_phones(hub):
    both = ["demo-01", "demo-02"]
    place = {"action": "set_location", "latitude": 50, "longitude": 20}
    assert hub.post("/api/act", json={"udids": both, "action": place}).json() == {"demo-01": None, "demo-02": None}
    wait(lambda: all(d["location"] == [50, 20] for d in hub.get("/api/state").json()["devices"]))
    wrong = hub.post("/api/act", json={"udids": both, "action": {"action": "tap", "x": 7, "y": 0}}).json()
    assert set(wrong) == set(both) and all("between 0 and 1" in e for e in wrong.values())
    assert hub.post("/api/act", json={"udids": ["nobody"], "action": place}).status_code == 404
    assert hub.post("/api/act", json={"udids": both, "action": {"action": "reset_location"}}).status_code == 200


def test_pictures_of_all_phones_over_one_connection(hub):
    seen, data, asked = {}, b"", False
    with hub.stream("GET", "/api/pictures/panel1") as r:
        for chunk in r.iter_raw():
            if not asked:
                asked = hub.post("/api/watch/panel1", json={"demo-01": [400, 4], "demo-02": [800, 1]}).json()["ok"]
            data += chunk
            while len(data) >= 5 and len(data) >= 5 + data[4] + (size := int.from_bytes(data[:4], "big")):
                udid, picture = data[5 : 5 + data[4]].decode(), data[5 + data[4] : 5 + data[4] + size]
                data = data[5 + len(udid) + size :]
                if udid:
                    seen[udid] = Image.open(io.BytesIO(picture)).size[1]
            if seen == {"demo-01": 400, "demo-02": 800}:
                break
    assert hub.post("/api/watch/nobody", json={}).json() == {"ok": False}


def test_a_panel_opened_later_sees_the_pictures_at_once(hub):
    """Nothing moves on the phones, so without that it would stay black."""
    for panel in ("first", "second"):
        with hub.stream("GET", f"/api/pictures/{panel}", timeout=10) as stream:
            data = stream.iter_raw()
            next(data)
            hub.post(f"/api/watch/{panel}", json={"demo-01": [500, 1], "demo-02": [500, 1]})
            got = b""
            while not (b"demo-01" in got and b"demo-02" in got):
                got += next(data)
            if panel == "first":
                with hub.stream("GET", "/api/pictures/beside", timeout=10) as beside:  # the same size, so no new fetch
                    more = beside.iter_raw()
                    next(more)
                    hub.post("/api/watch/beside", json={"demo-01": [500, 1]})
                    assert len(next(more)) > 500


def test_a_login_is_typed_but_never_shown(hub):
    login = {"name": "Shop", "user": "ann", "password": "s3cret pass", "phones": ["demo-01"]}
    assert hub.put("/api/logins/shop", json=login).status_code == 200
    assert hub.put("/api/logins/shop", json={**login, "password": ""}).status_code == 200  # empty keeps it
    config = (hub.home / "config.json").read_text()
    assert "s3cret" not in hub.get("/api/state").text and (sys.platform != "win32" or "s3cret" not in config)
    act = lambda udid, **a: hub.post(f"/api/devices/{udid}/act", json=a).status_code
    screen = lambda: hub.get("/api/devices/demo-01/screen").content
    assert act("demo-01", action="open_app", app="Shop") == 200
    assert act("demo-01", action="tap", x=0.5, y=0.29) == 200
    before = screen()
    assert act("demo-01", action="login", login="shop", field="password") == 200
    assert screen() != before
    if sys.platform == "win32":  # where the program can read the screen: in an ordinary field it is deleted again
        assert act("demo-01", action="open_app", app="Notes") == act("demo-01", action="tap", x=0.5, y=0.2) == 200
        before = screen()
        assert act("demo-01", action="login", login="shop", field="password") == 400
        assert screen() == before
    assert act("demo-02", action="login", login="shop", field="password") == 400  # meant for the other phone
    assert act("demo-01", action="login", login="shop", field="pin") == 400
    assert "s3cret" not in "".join(f.read_text(errors="replace") for f in (hub.home / "logs").glob("*.log"))
    hub.delete("/api/logins/shop")


def test_settings(hub):
    assert hub.put("/api/settings", json={"rules": "Be brief", "nonsense": 1}).json()["rules"] == "Be brief"
    assert hub.put("/api/settings", json={"auto_developer_mode": "yes"}).status_code == 400
    assert "nonsense" not in hub.get("/api/state").json()["settings"]


def test_mcp(hub):
    from mcp import ClientSession, StdioServerParameters
    from mcp.client.stdio import stdio_client

    async def talk():
        server = StdioServerParameters(
            command=sys.executable, args=["-m", "iphone_fleet", "mcp", "--port", str(hub.port)]
        )
        async with stdio_client(server) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            await session.call_tool("act", {"udid": "demo-02", "action": {"action": "open_app", "app": "Settings"}})
            shot = await session.call_tool("screenshot", {"udid": "demo-02"})
            bad = await session.call_tool("act", {"udid": "demo-02", "action": {"action": "fly"}})
            login = {"action": "login", "login": "x", "field": "password"}
            assert (
                "start_task" in (await session.call_tool("act", {"udid": "demo-02", "action": login})).content[0].text
            )
            return shot.content[0], bad

    shot, bad = asyncio.run(talk())
    assert shot.type == "image" and len(shot.data) > 1000
    assert "unknown action" in bad.content[0].text


def test_what_a_first_time_user_tripped_over(hub):
    udids = ["demo-01", "demo-02"]
    hub.post("/api/act", json={"udids": udids, "action": {"action": "button", "button": "home"}})
    typed = hub.post("/api/act", json={"udids": udids, "action": {"action": "type", "text": "a"}}).json()
    assert all("no text field" in e for e in typed.values())  # it used to look as if it had worked
    # The ids of real apps work on practice phones too, so that scripts can be tried there
    opened = {"udids": udids, "action": {"action": "open_app", "app": "com.apple.Preferences"}}
    assert hub.post("/api/act", json=opened).json() == dict.fromkeys(udids)
    assert "'nobody'" in hub.post("/api/act", json={"udids": ["nobody"], "action": {}}).json()["detail"]
    assert "open_url" in hub.post("/api/act", json={"udids": udids, "action": {"action": "x"}}).json()["demo-01"]
    run = hub.post(
        "/api/runs", json={"udids": udids[:1], "task": "note", "provider": "fake", "names": {"demo-01": "Till"}}
    )
    assert run.json()[0]["device"] == "Till"
    hub.post("/api/stop_all")


def test_the_program_can_be_closed_from_the_panel(hub):
    """Has to be the last one."""
    assert hub.post("/api/quit").status_code == 200

    def gone():
        try:
            hub.get("/api/state")
        except httpx.HTTPError:
            return True

    wait(gone, 15)
