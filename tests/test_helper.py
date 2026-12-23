"""Installing WebDriverAgent, with Apple, go-ios and the phone replaced by stand-ins."""

import asyncio
import datetime
import json
import plistlib
import sys
from pathlib import Path

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec

from iphone_fleet import helper

PRIVATE = ec.generate_private_key(ec.SECP256R1())
P8 = PRIVATE.private_bytes(
    serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
).decode()
FORM = {"key_id": "ABCDE12345", "issuer_id": "57246542-96fe-1a63-e053-0824d011072a", "private_key": P8}


def test_the_key_is_checked_and_never_stored_readable():
    key = helper.check_key(FORM)
    if sys.platform == "win32":
        assert "PRIVATE" not in json.dumps(key)
    assert helper.check_key({**FORM, "private_key": ""}, key) == key  # an empty file field keeps the saved one
    for wrong in ({"key_id": "abc"}, {"issuer_id": "me"}, {"private_key": "x"}, {"private_key": ""}):
        with pytest.raises(helper.HelperError):
            helper.check_key({**FORM, **wrong})


def test_apple_is_asked_with_a_valid_signature():
    import jwt

    def apple(request):
        token = request.headers["authorization"].removeprefix("Bearer ")
        try:
            claims = jwt.decode(token, PRIVATE.public_key(), ["ES256"], audience="appstoreconnect-v1")
        except jwt.PyJWTError:
            return httpx.Response(401)
        assert claims["iss"] == FORM["issuer_id"] and jwt.get_unverified_header(token)["kid"] == FORM["key_id"]
        return httpx.Response(200, json={"data": [{}, {}]})

    ask = lambda form, answer=apple: asyncio.run(helper.ask_apple(helper.check_key(form), httpx.MockTransport(answer)))
    assert ask(FORM) == 2
    other = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    with pytest.raises(helper.HelperError, match="refused the key"):
        ask({**FORM, "private_key": other.decode()})
    unpaid = httpx.Response(403, json={"errors": [{"detail": "A required agreement is missing"}]})
    with pytest.raises(helper.HelperError, match="agreement is missing"):
        ask(FORM, lambda request: unpaid)


@pytest.mark.skipif(sys.platform != "win32", reason="only the Windows tool is pinned")
def test_twenty_phones_share_one_certificate(monkeypatch, tmp_path):
    calls, days = [], [365]

    async def fetched(what, folder):
        return tmp_path / "unpacked"

    def go_ios(command):
        calls.append(command)
        options = dict(x.split("=", 1) for x in command if x.startswith("--"))
        if "certificate" in command:
            assert "BEGIN PRIVATE KEY" in Path(options["--asc-private-key"]).read_text()
            open(options["--p12-output"], "wb").close()
            return [{"msg": "created signing certificate", "certificateID": "CERT1"}]
        if "provision" in command:
            assert options["--certificate-id"] == "CERT1"
            ends = datetime.datetime.now() + datetime.timedelta(days=days[0])
            body = plistlib.dumps({"UUID": options["--udid"], "ExpirationDate": ends})
            with open(options["--profile-output"], "wb") as f:
                f.write(b"signed\x00" + body + b"\x00by Apple")
        return []

    monkeypatch.setattr(helper, "_fetch", fetched)
    key = helper.check_key(FORM)
    install = lambda udid: helper.install(udid, key, tmp_path, go_ios)

    async def all_at_once():
        return await asyncio.gather(*(install(f"phone{i}") for i in range(20)))

    assert asyncio.run(all_at_once()) == [f"phone{i}" for i in range(20)]
    kinds = [next(w for w in ("certificate", "provision", "install") if w in c) for c in calls]
    assert [kinds.count(k) for k in ("certificate", "provision", "install")] == [1, 20, 20]
    assert not any("--revoke-existing" in c for c in calls)
    assert len({x for c in calls for x in c if x.startswith("--bundleid=")}) == 1
    assert not list(tmp_path.rglob("*.p8"))  # the key does not stay on the disk

    calls.clear()
    asyncio.run(install("phone3"))
    assert len(calls) == 1  # everything is still good, so it is only installed
    days[0] = 3  # a profile about to end is replaced
    (tmp_path / "helper" / "ABCDE12345" / "phone3.mobileprovision").unlink()
    asyncio.run(install("phone3"))
    calls.clear()
    asyncio.run(install("phone3"))
    assert ["provision" in c for c in calls] == [True, False]


def test_failures_of_the_tool_are_told_without_the_password(tmp_path):
    script = tmp_path / "ios.py"
    script.write_text("""import sys, json
print(json.dumps({"level": "WARN", "msg": "no agent"}))
if "bad" in sys.argv: print(json.dumps({"level": "ERROR", "msg": "failed", "err": "GET /v1 failed: 401 Unauthorized"}))
if "limit" in sys.argv: print(json.dumps({"level": "ERROR", "err": "failed creating certificate: You already have a current one"}))
if "crash" in sys.argv: sys.exit(3)
""")
    run = lambda word: helper._run([sys.executable, str(script), word, "--p12password=geheim"])
    assert run("fine") == [{"level": "WARN", "msg": "no agent"}]
    for word, told in (("bad", "refused the key"), ("limit", "no room"), ("crash", "signing failed")):
        with pytest.raises(helper.HelperError, match=told) as e:
            run(word)
        assert "geheim" not in str(e.value)


def test_old_phones_get_the_app_by_themselves_and_new_ones_only_when_asked(monkeypatch, tmp_path):
    from iphone_fleet import hub as module
    from iphone_fleet.phones import NO_TOUCH

    installed = []

    async def install(udid, key, home):
        installed.append(udid)
        if udid == "unlucky":
            raise helper.HelperError("Apple refused the key")
        return "profile"

    monkeypatch.setattr(module, "HOME", tmp_path)
    monkeypatch.setattr(helper, "install", install)
    monkeypatch.setattr(helper, "trust", lambda *_: asyncio.sleep(0))
    monkeypatch.setattr(module.Device, "start", lambda self: None)
    monkeypatch.setattr(module.Device, "stop", lambda self: installed.append("restart " + self.udid))
    monkeypatch.setattr(module.Device, "refresh", lambda self: asyncio.sleep(0))

    async def scenario():
        hub = module.Hub()
        hub.connected = lambda: asyncio.sleep(0, ["old", "unlucky", "new"])
        hub.devices = {u: module.Device(u, None, {}) for u in ("old", "unlucky", "new")}
        for u, detail in (("old", "iOS 16.7 " + NO_TOUCH), ("unlucky", "iOS 15.8 " + NO_TOUCH), ("new", "")):
            hub.devices[u].state = {"status": "ready", "detail": detail}
        for key in (None, {"key_id": "A"}):
            hub.apple_key = key
            watching = asyncio.create_task(hub.watch())
            await asyncio.sleep(2.3)
            watching.cancel()
            assert sorted(installed) == (["old", "restart old", "unlucky"] if key else [])  # and each only once
        assert hub.devices["unlucky"].help_error == "Apple refused the key"
        assert not any(d.switching for d in hub.devices.values())

    asyncio.run(scenario())


def test_a_free_model_goes_on_downloading_when_the_line_breaks(monkeypatch):
    from iphone_fleet import local

    tries = []

    def ollama(request):
        if request.url.path == "/api/version":
            return httpx.Response(200)
        tries.append(json.loads(request.content)["model"])
        if len(tries) == 1:
            raise httpx.ReadError("reset")
        lines = [{"status": "pulling", "total": 3_300_000_000, "completed": 1_650_000_000}]
        lines.append({"error": "connection reset"} if len(tries) == 2 else {"status": "success"})
        return httpx.Response(200, text="\n".join(map(json.dumps, lines)))

    client, ready, sleep = httpx.AsyncClient, [], asyncio.sleep
    monkeypatch.setattr(local.httpx, "AsyncClient", lambda **_: client(transport=httpx.MockTransport(ollama)))
    monkeypatch.setattr(local.asyncio, "sleep", lambda _: sleep(0))

    async def scenario():
        model = local.LocalModel()
        model.start(ready.append)
        await model.job
        return model.view()

    view = asyncio.run(scenario())
    assert tries == [local.MODEL] * 3 and view["step"] == "ready" and view["percent"] == 50 and not view["error"]
    assert ready[0]["type"] == "ollama" and ready[0]["model"] == local.MODEL
