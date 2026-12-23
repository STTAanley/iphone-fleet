"""Installing WebDriverAgent, with Apple, go-ios and the phone replaced by stand-ins."""

import asyncio
import base64
import datetime
import json
import plistlib
import sys
from pathlib import Path

import httpx
import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, rsa
from cryptography.hazmat.primitives.serialization import pkcs12  # noqa: F401 - used as serialization.pkcs12
from cryptography.x509.oid import NameOID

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

    ask = lambda form, answer=apple: asyncio.run(
        helper.ask_apple(helper.check_key(form), transport=httpx.MockTransport(answer))
    )
    assert len(ask(FORM)) == 2
    other = ec.generate_private_key(ec.SECP256R1()).private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    )
    with pytest.raises(helper.HelperError, match="refused the key"):
        ask({**FORM, "private_key": other.decode()})
    unpaid = httpx.Response(403, json={"errors": [{"detail": "A required agreement is missing"}]})
    with pytest.raises(helper.HelperError, match="agreement is missing"):
        ask(FORM, lambda request: unpaid)


class Apple:
    """Apple's account and go-ios in one: certificates are real files, so that they can be compared."""

    def __init__(self, home, monkeypatch):
        self.home, self.calls, self.certificates, self.days, self.break_off = home, [], {}, 365, False

        async def fetched(what, folder):
            return home / "unpacked"

        async def ask(key, what="devices", transport=None):
            return [{"id": i, "attributes": {"certificateContent": c}} for i, c in self.certificates.items()]

        monkeypatch.setattr(helper, "_fetch", fetched)
        monkeypatch.setattr(helper, "ask_apple", ask)

    def go_ios(self, command):
        options = dict(x.split("=", 1) for x in command if x.startswith("--"))
        kind = next(w for w in ("certificate", "provision", "install") if w in command)
        self.calls.append((kind, options))
        if kind == "install":
            assert not list(self.home.rglob("*.p8"))  # the readable key is gone before the long part begins
            return []
        assert "BEGIN PRIVATE KEY" in Path(options["--asc-private-key"]).read_text()
        if kind == "certificate":
            number = f"CERT{len(self.certificates) + 1}"
            self.certificates[number] = make_certificate(options["--p12-output"], options["--p12password"])
            if self.break_off:
                raise helper.HelperError("the computer was switched off")
            return [{"msg": "created signing certificate", "certificateID": number}]
        assert options["--certificate-id"] in self.certificates
        ends = datetime.datetime.now() + datetime.timedelta(days=self.days)
        body = plistlib.dumps({"UUID": options["--udid"], "ExpirationDate": ends})
        Path(options["--profile-output"]).write_bytes(b"signed\x00" + body + b"\x00by Apple")
        return []

    def install(self, *udids):
        """Returns the kinds of commands it took."""
        self.calls.clear()
        key = helper.check_key(FORM)

        async def together():
            return await asyncio.gather(*(helper.install(u, key, self.home, self.go_ios) for u in udids))

        assert asyncio.run(together()) == list(udids)
        assert not list(self.home.rglob("*.p8"))
        return [kind for kind, _ in self.calls]


def make_certificate(path, password):
    key, now = rsa.generate_private_key(65537, 2048), datetime.datetime.now(datetime.UTC)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "test")])
    cert = x509.CertificateBuilder(name, name, key.public_key(), x509.random_serial_number())
    cert = cert.not_valid_before(now).not_valid_after(now + datetime.timedelta(days=365)).sign(key, hashes.SHA256())
    how = serialization.BestAvailableEncryption(password.encode())
    Path(path).write_bytes(serialization.pkcs12.serialize_key_and_certificates(b"x", key, cert, None, how))
    return base64.b64encode(cert.public_bytes(serialization.Encoding.DER)).decode()


@pytest.mark.skipif(sys.platform != "win32", reason="only the Windows tool is pinned")
def test_twenty_phones_share_one_certificate(monkeypatch, tmp_path):
    apple = Apple(tmp_path, monkeypatch)
    kinds = apple.install(*(f"phone{i}" for i in range(20)))
    assert [kinds.count(k) for k in ("certificate", "provision", "install")] == [1, 20, 20]
    bundles = {o["--bundleid"] for _, o in apple.calls if "--bundleid" in o}
    assert len(bundles) == 1 and not any("--revoke-existing" in o for _, o in apple.calls)
    assert apple.install("phone3") == ["install"]  # everything is still good
    # The owner revokes the certificate: a new one is made, for the same app, or the phone would get a second one
    apple.certificates = {"SOMEBODY ELSE'S": ""}
    apple.days = 3
    assert apple.install("phone3") == ["certificate", "provision", "install"]
    assert {o["--bundleid"] for _, o in apple.calls if "--bundleid" in o} == bundles
    assert apple.install("phone3") == ["provision", "install"]  # that profile was about to end


@pytest.mark.skipif(sys.platform != "win32", reason="only the Windows tool is pinned")
def test_a_certificate_survives_an_interruption(monkeypatch, tmp_path):
    apple = Apple(tmp_path, monkeypatch)
    apple.break_off = True
    with pytest.raises(helper.HelperError):
        apple.install("phone")
    assert not list(tmp_path.rglob("*.p8"))
    apple.break_off = False
    assert apple.install("phone") == ["provision", "install"]  # Apple allows one, so the first is found again
    left = tmp_path / "helper" / "temp"
    left.mkdir()
    (left / "key.p8").write_text("secret")  # as after a power cut
    helper.sweep(tmp_path)
    assert not left.exists()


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
