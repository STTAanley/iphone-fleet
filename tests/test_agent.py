"""The agent loop against a phone and a model that are both scripted here: no network, no hardware."""

import asyncio
import io
import json
import threading

import pytest
from PIL import Image

from iphone_fleet import agent, llm

PROVIDER = {"id": "fake", "name": "Fake", "type": "ollama", "coords": "norm1000", "max_parallel": 1}


class Phone:
    """Its screen is one shade of grey, and every action in `works` makes it a new one."""

    def __init__(self, works=("tap", "type", "key")):
        self.works, self.shade, self.acted = works, 0, []

    async def screen(self):
        out, self.looks = io.BytesIO(), getattr(self, "looks", 0) + 1
        picture = Image.new("L", (64, 128), self.shade % 256)
        picture.putpixel(
            (self.looks % 64, 0), (self.shade + 40) % 256
        )  # as on a real phone, no two pictures are quite the same
        picture.save(out, "JPEG")
        return out.getvalue(), (64, 128)

    async def act(self, action):
        self.acted.append(action["action"])
        if action["action"] in self.works:
            self.shade += 40

    async def apps(self):
        return {}


def go(monkeypatch, phone, replies, approval="never", answers=(), max_steps=20, logins=()):
    """Run one task. Returns the run and how many times the model was asked."""
    replies, answers, asked = iter(replies), iter(answers), []

    async def ask(provider, system, text, jpeg):
        asked.append(text)
        return json.dumps(next(replies)), 10, 2

    async def owner(run):
        while run.status != "done":
            if run.answer and not run.answer.done():
                run.answer.set_result(next(answers))
            await asyncio.sleep(0.01)

    async def main():
        run = agent.Run("udid", "phone", "task", PROVIDER, max_steps, approval)
        run.logins, run.rules = list(logins), "Be brief"
        answering = asyncio.create_task(owner(run))
        ok = await agent.execute(run, phone, asyncio.Semaphore(1))
        run.status = "done"
        await answering
        return run, ok

    monkeypatch.setattr(llm, "ask", ask)
    monkeypatch.setattr(llm, "asleep", lambda p: asyncio.sleep(0, False))  # not the Ollama of this computer
    run, ok = asyncio.run(main())
    return run, ok, len(asked)


TAP = {"action": "tap", "x": 500, "y": 500}
DONE = {"action": {"action": "done", "result": "r"}}


def test_parse_steps():
    reply = {
        "thought": "t",
        "risky": False,
        "actions": [TAP, {"action": "type", "text": "a", "risky": True}, {"action": "key", "key": "enter"}],
    }
    thought, steps = agent.parse_steps(json.dumps(reply), "norm1000", (64, 128))
    assert thought == "t" and [(a["action"], risky) for a, risky in steps] == [
        ("tap", False), ("type", True), ("key", False)]  # fmt: skip
    assert steps[0][0] == {"action": "tap", "x": 0.5, "y": 0.5}
    # What was chosen on a screen that will be gone by then is left for the next look
    for later in (TAP, {"action": "done"}, {"action": "ask_user"}, {"action": "wait"}):
        reply = {"actions": [TAP, {"action": "type", "text": "a"}, later, {"action": "key", "key": "enter"}]}
        assert len(agent.parse_steps(json.dumps(reply), "norm1000", (64, 128))[1]) == 2
    for bad in ('{"actions": []}', '{"actions": ["tap"]}', '{"actions": [{"action": "tap", "x": 2000, "y": 1}]}'):
        with pytest.raises(ValueError):
            agent.parse_steps(bad, "norm1000", (64, 128))


def test_a_list_is_one_question_to_the_model_and_one_step_per_action(monkeypatch):
    phone = Phone()
    todo = {"thought": "fill it in", "actions": [TAP, {"action": "type", "text": "a"}, {"action": "key", "key": "x"}]}
    run, ok, asked = go(monkeypatch, phone, [todo, DONE])
    assert ok and asked == 2 and phone.acted == ["tap", "type", "key"]
    assert [s["n"] for s in run.steps] == [1, 2, 3, 4]
    assert [s["outcome"] for s in run.steps] == ["ok", "ok", "ok", "finished"]
    assert all({"n", "time", "thought", "action", "outcome", "risky"} <= s.keys() for s in run.steps)


def test_a_list_stops_at_the_action_that_changes_nothing(monkeypatch):
    phone = Phone(works=("tap", "key"))
    todo = {"actions": [TAP, {"action": "type", "text": "a"}, {"action": "key", "key": "x"}]}
    run, _, _ = go(monkeypatch, phone, [todo, DONE])
    assert phone.acted == ["tap", "type"]
    assert [s["outcome"].split(":")[0] for s in run.steps] == ["ok", "ok, but the screen did not change", "finished"]


def test_a_list_never_runs_past_the_step_limit(monkeypatch):
    phone = Phone()
    todo = {"actions": [TAP, {"action": "type", "text": "a"}, {"action": "key", "key": "x"}]}
    run, ok, _ = go(monkeypatch, phone, [todo], max_steps=2)
    assert not ok and phone.acted == ["tap", "type"] and len(run.steps) == 2


def test_every_action_of_a_list_is_approved_by_itself(monkeypatch):
    phone = Phone()
    todo = {"actions": [TAP, {"action": "type", "text": "a"}, {"action": "key", "key": "x"}]}
    run, _, _ = go(monkeypatch, phone, [todo, DONE], approval="every", answers=[True, False])
    assert phone.acted == ["tap"]  # the second was refused, which also ends the list
    assert [s["outcome"] for s in run.steps] == ["ok", "the owner refused this step", "finished"]

    phone = Phone()
    todo = {"actions": [TAP, {"action": "type", "text": "a", "risky": True}]}
    run, _, _ = go(monkeypatch, phone, [todo, DONE], approval="risky", answers=[True])
    assert phone.acted == ["tap", "type"] and [s["risky"] for s in run.steps] == [False, True, False]


def test_an_approval_is_void_once_the_screen_has_moved(monkeypatch):
    phone = Phone()

    def answers():
        yield True
        phone.shade += 40  # something happens on the phone while the owner decides about the second action
        yield True

    todo = {"actions": [TAP, {"action": "type", "text": "a"}]}
    run, _, _ = go(monkeypatch, phone, [todo, DONE], approval="every", answers=answers())
    assert phone.acted == ["tap"] and run.steps[1]["outcome"].startswith("not done: the screen changed")


def test_an_action_that_keeps_changing_nothing_is_not_sent_a_third_time(monkeypatch):
    phone = Phone(works=())
    run, _, _ = go(monkeypatch, phone, [{"action": TAP}] * 3 + [DONE])
    assert phone.acted == ["tap", "tap"]
    assert run.steps[2]["outcome"].startswith("not done")
    with pytest.raises(RuntimeError, match="gave up"):  # a model that will not try anything else
        go(monkeypatch, Phone(works=()), [{"action": TAP}] * 9)


def test_a_phone_that_drops_out_for_a_moment(monkeypatch):
    slept = []

    async def sleep(seconds):
        slept.append(seconds)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    phone, real, failures = Phone(), Phone.screen, [ConnectionError(), ConnectionError()]

    async def screen(self):
        if failures:
            raise failures.pop()
        return await real(self)

    async def act(self, action):
        self.acted.append(action["action"])
        raise ConnectionError

    monkeypatch.setattr(Phone, "screen", screen)
    monkeypatch.setattr(Phone, "act", act)
    shot = asyncio.run(agent.look(phone))
    assert slept == [1, 2]
    outcome, _ = asyncio.run(agent.perform(phone, {"action": "tap"}, shot))
    assert phone.acted == ["tap"] and outcome.startswith("unknown")  # a tap may have landed, so no second one


def test_claude_code_output_is_read_up_to_the_answer():
    def lines(*events):
        return [json.dumps(e).encode() for e in events]

    said = {"type": "assistant", "message": {"model": "sonnet", "content": [{"type": "text", "text": "hi"}]}}
    usage = {"input_tokens": 2, "cache_read_input_tokens": 3, "cache_creation_input_tokens": 5, "output_tokens": 7}
    end = {"type": "stream_event", "event": {"type": "message_delta", "usage": usage}}
    after = {"type": "result", "result": "not reached"}
    assert llm._claude_answer([b"a warning, not JSON", *lines(said, end, after)]) == ("hi", 10, 7)
    assert llm._claude_answer(lines({"type": "result", "result": "hi", "usage": usage})) == ("hi", 10, 7)
    limit = {
        "type": "assistant",
        "error": "rate_limit",
        "message": {"model": "<synthetic>", "content": [{"text": "x"}]},
    }
    with pytest.raises(llm.LLMError, match="resets 3pm"):
        llm._claude_answer(lines(limit, end, {"type": "result", "is_error": True, "result": "limit, resets 3pm"}))
    with pytest.raises(ConnectionError):
        llm._claude_answer(lines(said))


def test_a_request_that_hangs_gets_a_second_one_beside_it(monkeypatch):
    killed, let_go = [], threading.Event()

    class Process:
        def __init__(self, number):
            self.number = number

        def kill(self):
            killed.append(self.number)
            if self.number == 1:
                let_go.set()

    numbers = iter((1, 2))
    monkeypatch.setattr(llm, "CLI_PATIENCE", 0.1)
    monkeypatch.setattr(llm, "_claude_take", lambda args: (Process(next(numbers)), threading.Timer(9, print)))
    monkeypatch.setattr(llm, "_claude_read", lambda p, m: ("second", 1, 1) if p.number == 2 else let_go.wait(5))
    assert asyncio.run(llm._claude_cli({"model": ""}, "s", "t", b"")) == ("second", 1, 1)
    assert sorted(killed) == [1, 2]


def test_a_guarded_login_asks_even_when_the_task_never_does(monkeypatch):
    logins = [{"name": "Shop", "user": "ann", "ask": True}, {"name": "Mail", "user": "", "ask": False}]
    fill = lambda name, field: {"action": "login", "login": name, "field": field}
    replies = [
        {"actions": [TAP, fill("shop", "user"), fill("shop", "password")]},  # a password is never typed blind
        {"actions": [fill("shop", "password")]},
        {"actions": [fill("Mail", "password")]},
        DONE,
    ]
    phone = Phone(works=("tap", "login"))
    run, ok, _ = go(monkeypatch, phone, replies, answers=[True, False], logins=logins)
    assert ok and phone.acted == ["tap", "login", "login"]  # Shop's password refused, Mail not asked about
    assert [s["outcome"] for s in run.steps[:4]] == ["ok", "ok", "the owner refused this step", "ok"]


def test_tapping_by_text_and_opening_pages(monkeypatch):
    texts = [("Wi-Fi", 0.2, 0.1), ("Ogólne", 0.25, 0.5), ("Uaktualnienia Ogólne", 0.3, 0.9), ("Ogólne", 0.7, 0.8)]
    assert agent.find_text("ogólne", texts) == (0.25, 0.5)  # an exact match wins, and the first of two equal ones
    assert agent.find_text("Uaktualnienia", texts) == (0.3, 0.9)
    assert agent.find_text("0gólne", texts) == (0.25, 0.5)  # misread letters are forgiven
    with pytest.raises(ValueError, match="no text"):
        agent.find_text("Bateria", texts)
    dialog = [("Don't Allow", 0.3, 0.5), ("Allow While Using App", 0.5, 0.6), ("Book now", 0.5, 0.7)]
    assert agent.find_text("Allow", dialog) == (0.5, 0.6)  # and never the opposite button
    with pytest.raises(ValueError, match="no text"):
        agent.find_text("OK", dialog)
    entry = "muzeum narodowe\n250 km • al 3 maja 1, kraków"
    assert agent.find_text(entry, [("Muzeum Narodowe", 0.3, 0.4), ("250 km • al 3 Maja 1", 0.3, 0.43)]) == (0.3, 0.4)
    with pytest.raises(ValueError, match="any of"):
        agent.find_text("Allow", [*dialog, ("Allow Once", 0.5, 0.8)])

    async def read(jpeg):
        return texts

    monkeypatch.setattr(agent.ocr, "read", read)
    replies = [
        {"action": {"action": "tap_text", "text": "Bateria"}},
        {"action": {"action": "tap_text", "text": "Wi-Fi"}},
    ]
    phone = Phone()
    run, ok, _ = go(monkeypatch, phone, [*replies, DONE])
    assert ok and phone.acted == ["tap"] and "no text" in run.steps[0]["outcome"] and run.steps[1]["outcome"] == "ok"


def test_the_history_uses_the_scale_the_model_answers_in(monkeypatch):
    _, ok, _ = go(monkeypatch, Phone(), [{"action": TAP}, DONE])
    assert ok and agent.describe({"action": "tap", "x": 0.5, "y": 0.25}) == "tap(x=500, y=250)"
    assert agent.describe({"action": "tap", "x": 0.5, "y": 0.25}, "pixel", (590, 1280)) == "tap(x=295, y=320)"


class Leaky(Phone):
    """Its only field shows what is typed. `misread` is how the text recognition reads the password."""

    def __init__(self, secret, misread=None, deletes=True):
        super().__init__()
        self.password, self.misread, self.deletes = secret, misread or secret, deletes
        self.left, self.typed = 0, set()

    def hide(self, text):
        for password in self.typed:
            text = text.replace(password, "•••")
        return text

    async def act(self, action):
        if action["action"] == "login":  # as the hub does it
            self.typed.add(self.password)
            return await agent.type_password(self, self.password)
        await super().act(action)
        self.shade += 40
        if action["action"] == "type":
            self.left = len(self.password)
        elif action["action"] == "key" and self.deletes:
            self.left -= 1


def log_in(monkeypatch, phone, other=()):
    async def read(jpeg):
        field = [(phone.misread[: phone.left], 0.5, 0.5)] if phone.left else []
        return field + [(t, 0.5, 0.1) for t in other]

    monkeypatch.setattr(agent.ocr, "read", read)
    login = {"action": {"action": "login", "login": "Shop", "field": "password"}}
    done = {"thought": f"I read {phone.password}", "action": {"action": "done", "result": f"it is {phone.password}"}}
    logins = [{"name": "Shop", "user": "", "ask": False}]
    return go(monkeypatch, phone, [login, done], logins=logins)


@pytest.mark.parametrize(
    ("secret", "misread"), [("Tajne-1", None), ('Pa"ss\\w0rd', None), ("KOTEK2000", "K0TEK 2OOO"), ("500", None)]
)
def test_a_password_in_a_readable_field_is_deleted_and_never_told(monkeypatch, secret, misread):
    phone = Leaky(secret, misread)
    phone.typed.add("a much longer password typed here before")
    run, ok, _ = log_in(monkeypatch, phone)
    assert ok and phone.acted == ["type"] + ["key"] * len(secret)  # not one letter more: that would be the owner's
    assert "not for passwords" in run.steps[0]["outcome"]
    assert run.steps[1]["thought"] == "I read •••" and run.result == "it is •••"


def test_a_password_field_that_hides_it_is_left_alone(monkeypatch):
    phone = Leaky("anna1")
    phone.misread = "•••••"
    run, ok, _ = log_in(monkeypatch, phone, other=["anna1990"])  # the user name above it contains the password
    assert ok and phone.acted == ["type"] and run.steps[0]["outcome"] == "ok"


def test_a_password_that_cannot_be_deleted_ends_the_task(monkeypatch):
    with pytest.raises(agent.PasswordShown, match="can be read") as e:
        log_in(monkeypatch, Leaky("Tajne-1", deletes=False))
    assert "Tajne" not in str(e.value)


def test_a_text_is_not_typed_twice_by_a_forgetful_model(monkeypatch):
    phone, note = Phone(), {"action": {"action": "type", "text": "Zamówić chleb"}}

    async def read(jpeg):
        return [("- Zamówić chleb", 0.5, 0.5)] if "type" in phone.acted else []

    monkeypatch.setattr(agent.ocr, "read", read)
    run, ok, _ = go(monkeypatch, phone, [note, note, {"action": TAP}, note, DONE])
    assert ok and phone.acted == ["type", "tap"] and "typed this just now" in run.steps[1]["outcome"]


def test_a_tap_on_the_name_below_an_icon_opens_the_app(monkeypatch):
    names = ["App\u00a0Store", "Mapy", "Zegar", "Notatki", "Portfel", "Zdrowie"]
    home = [(n.replace("\u00a0", " "), 0.2 + 0.1 * i, 0.5) for i, n in enumerate(names)]
    opening = {"action": "open_app", "app": names[0]}
    for tap in ({"action": "tap_text", "text": "app store"}, {"action": "tap", "x": 0.21, "y": 0.505}):
        assert agent.on_home_screen(tap, home, names) == opening
        assert agent.on_home_screen(tap, home[:3], names) == tap  # inside an app that mentions a few others
    settings = [(t, 0.3, 0.1 * i) for i, (t, _, _) in enumerate(home)]  # there the row opens the app's settings
    assert agent.on_home_screen({"action": "tap_text", "text": "Mapy"}, settings, names)["action"] == "tap_text"
    icon = {"action": "tap", "x": 0.2, "y": 0.45}
    assert agent.on_home_screen(icon, home, names) == icon


def test_a_model_that_repeats_itself_is_stopped(monkeypatch):
    with pytest.raises(RuntimeError, match="useless"):  # though the screen changes a little every time
        go(monkeypatch, phone := Phone(), [{"action": TAP}] * 30, max_steps=30)
    assert len(phone.acted) == 3
    with pytest.raises(RuntimeError, match="useless"):
        go(monkeypatch, Phone(), [{"action": {"action": "tap_text", "text": "nowhere"}}] * 30, max_steps=30)
    monkeypatch.setitem(PROVIDER, "type", "fake")  # a larger model may press "+" seven times, or type an e-mail twice
    mail = {"action": {"action": "type", "text": "ann@example.com"}}
    _, ok, _ = go(monkeypatch, phone := Phone(), [{"action": TAP}] * 7 + [mail, {"action": TAP}, mail, DONE])
    assert ok and phone.acted == ["tap"] * 7 + ["type", "tap", "type"]
    scrolls = [{"action": {"action": "scroll", "direction": "down"}}] * 8
    _, ok, _ = go(monkeypatch, phone := Phone(works=("scroll",)), [*scrolls, DONE])
    assert ok and len(phone.acted) == 8  # a long list may need that many


def test_a_ranking_is_read_from_the_maps_app(monkeypatch, tmp_path):
    from iphone_fleet import ranking

    entry = lambda y, name, far, *more: [
        (t, 0.25, y + d) for t, d in zip((name, far, *more), (0, 0.026, 0.048, 0.076), strict=False)
    ]
    first = entry(0.80, "Santa Maria", "100 m Rynek 29", "Zamknięte 12:00 - 00:00", "* 4,5 (1 064) (Tripadvisor)")
    second = entry(0.93, "=Cyklop", "1,3 km Mikołajska 16")
    tall = [
        *entry(0.3, "=Cyklop", "1,3 km Mikołajska 16", "przy rynku"),
        ("Do 23:00", 0.25, 0.37),
        ("89% poleca", 0.25, 0.39),
    ]
    pages = [[("20 znaleziono", 0.4, 0.7), *first, *second], tall]

    class Mapped:
        def __init__(self):
            self.busy, self.acted, self.page = asyncio.Lock(), [], 0

        async def act(self, action):
            self.acted.append(action["action"])
            if action["action"] == "set_location" and action["latitude"] > 90:
                raise ValueError("no such place")
            self.page = 0 if action["action"] == "open_url" else self.page + (action["action"] == "swipe")

        async def screen(self, size):
            return str(min(self.page, 1)).encode(), (1, 1)

    async def read(picture):
        return pages[int(picture)]

    monkeypatch.setattr(ranking.ocr, "read", read)
    phone = Mapped()
    places = [("Rynek", 50.0, 19.0), ("Nowhere", 99.0, 19.0)]
    search = ranking.Ranking("pizza & co", places, tmp_path, "cyklop", "pl", pause=0)
    asyncio.run(search.run([phone]))
    assert [(r["position"], r["name"], r["metres"]) for r in search.rows] == [
        (1, "Santa Maria", 100),
        (2, "=Cyklop", 1300),
    ]
    assert search.rows[0]["rating"] == "4.5" and search.rows[0]["reviews"] == "1064"
    assert search.rows[1]["hours"] == "Do 23:00" and search.rows[1]["rating"] == "89%"  # whole after scrolling
    assert [(r["found"], r["yours"]) for r in search.rows] == [(20, ""), (20, "x")]
    assert search.done == 2 and search.errors == ["Nowhere: no such place"]
    assert phone.acted[-2:] == ["reset_location", "button"]  # a phone never stays at the wrong place
    table = (search.folder / "ranking.csv").read_text(encoding="utf-8-sig")
    assert (
        table.startswith("hasło;czas;miejsce;znaleziono;pozycja;Twój") and "'=Cyklop" in table and table.count("'") == 1
    )


def test_a_text_looked_for_is_pointed_out_when_it_appears(monkeypatch):
    phone, told = Phone(works=("scroll", "tap")), []

    async def read(jpeg):
        return [("Ogólne", 0.3, 0.5)] if "scroll" in phone.acted else [("Wi-Fi", 0.3, 0.5)]

    monkeypatch.setattr(agent.ocr, "read", read)
    find = {"action": {"action": "tap_text", "text": "Ogólne"}}
    replies = iter([find, {"action": {"action": "scroll", "direction": "down"}}, find, DONE])

    async def ask(provider, system, text, jpeg):
        told.append("that you looked for is on the screen now" in text)
        return json.dumps(next(replies)), 1, 1

    monkeypatch.setattr(llm, "ask", ask)
    monkeypatch.setattr(llm, "asleep", lambda p: asyncio.sleep(0, False))  # not the Ollama of this computer
    run = agent.Run("udid", "phone", "task", PROVIDER, 9, "never")
    assert asyncio.run(agent.execute(run, phone, asyncio.Semaphore(1)))
    assert told == [False, False, True, False] and phone.acted == ["scroll", "tap"]


def test_an_invented_number_is_sent_back_once(monkeypatch):
    async def read(jpeg):
        return [("Muzeum Narodowe", 0.3, 0.4), ("al. 3 Maja 1, 30-062 Kraków", 0.3, 0.5), ("4,5 (13 tys.)", 0.3, 0.6)]

    monkeypatch.setattr(agent.ocr, "read", read)
    done = lambda result: {"action": {"action": "done", "result": result}}
    run, ok, asked = go(monkeypatch, Phone(), [done("47° 59′ N"), done("al. 3 Maja 1, 30-062")])
    assert ok and asked == 2 and "47, 59 was on no screen" in run.steps[0]["outcome"] and "3 Maja" in run.result
    assert go(monkeypatch, Phone(), [done("4.5")])[2] == 1  # written in another way, but seen
    run, ok, asked = go(monkeypatch, Phone(), [done("123 456 789")] * 2)
    assert ok and run.result == "123 456 789 [not seen on any screen: 123, 456, 789]"
    assert go(monkeypatch, Phone(), [done("7 apps"), done("7 apps")])[2] == 2  # it counted them, and insists
