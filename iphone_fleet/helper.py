"""Installs WebDriverAgent, the helper app without which iOS 15 and 16 cannot be touched from a computer.

Apple only runs apps signed by a member of its Developer Program. With that member's App Store Connect key this
module does the rest: it registers the phone, creates the certificate and the profile, signs the app and installs it.
The talking to Apple and the signing is done by go-ios, https://github.com/danielpaulus/go-ios.
"""

import asyncio
import base64
import contextlib
import datetime
import hashlib
import io
import json
import logging
import plistlib
import re
import secrets
import shutil
import subprocess
import sys
import time
import zipfile

import httpx

from .vault import seal, unseal

log = logging.getLogger("helper")
# Pinned by checksum, because this computer runs the first one and the phones run the second
GO_IOS = (
    "https://github.com/danielpaulus/go-ios/releases/download/v1.3.2/go-ios-win.zip",
    "939c6bcaafed183a92afb9f79cc11b1f935fa6389bfc94d3902e3f52c4dff3fe",
)
AGENT = (
    "https://github.com/appium/WebDriverAgent/releases/download/v16.15.3/WebDriverAgentRunner-Runner.zip",
    "2176793538d902f6b1e61291e9997f68d306541f222ea715d256a7c6ce9d4fc5",
)
APPLE = "https://api.appstoreconnect.apple.com"
RENEW_DAYS = 14  # a profile that ends sooner than this is replaced
_one_at_a_time = asyncio.Lock()  # so that twenty phones do not ask for twenty certificates


class HelperError(ValueError):
    """Something the owner can act on."""


def check_key(body, old=None):
    """The three parts of an App Store Connect key, as they come from the panel."""
    key_id, issuer = str(body.get("key_id") or "").strip(), str(body.get("issuer_id") or "").strip()
    private = str(body.get("private_key") or "").strip()
    if not re.fullmatch(r"[A-Z0-9]{8,14}", key_id):
        raise HelperError("The Key ID is 10 capital letters and digits, like 2X9R4HXF34")
    if not re.fullmatch(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", issuer):
        raise HelperError("The Issuer ID looks like 57246542-96fe-1a63-e053-0824d011072a")
    if not private and old and old["key_id"] == key_id:
        return {**old, "issuer_id": issuer}
    if "BEGIN PRIVATE KEY" not in private:
        raise HelperError("Choose the .p8 file that Apple let you download once")
    return {"key_id": key_id, "issuer_id": issuer, "private_key": seal(private)}


async def ask_apple(key, what="devices", transport=None):
    """Everything of one kind in the Apple account, which also shows whether the key is right."""
    import jwt

    now = int(time.time())
    claims = {"iss": key["issuer_id"], "iat": now, "exp": now + 600, "aud": "appstoreconnect-v1"}
    try:
        token = jwt.encode(claims, unseal(key["private_key"]), "ES256", headers={"kid": key["key_id"]})
    except Exception:
        raise HelperError("The .p8 file is damaged. Download a new key from Apple") from None
    async with httpx.AsyncClient(transport=transport, timeout=30) as http:
        for attempt in range(4):
            try:
                r = await http.get(
                    f"{APPLE}/v1/{what}", params={"limit": 200}, headers={"Authorization": f"Bearer {token}"}
                )
                break
            except httpx.TransportError as e:
                if attempt == 3:
                    raise HelperError(f"Apple does not answer ({type(e).__name__}), check the internet") from None
                await asyncio.sleep(1)
    if r.status_code == 401:
        raise HelperError("Apple refused the key. Check the Key ID, the Issuer ID and the .p8 file")
    if r.status_code >= 400:
        raise HelperError(f"Apple answered: {_apple_says(r)}")
    return r.json()["data"]


async def _certificate_id(key, cert, password):
    """Apple's id of the certificate in our file, or None when it is gone, revoked or over."""
    from cryptography.hazmat.primitives.serialization import Encoding, pkcs12

    try:
        mine = pkcs12.load_key_and_certificates(cert.read_bytes(), password.encode())[1]
    except (OSError, ValueError):
        return None
    if mine.not_valid_after_utc < datetime.datetime.now(datetime.UTC):
        return None
    der = mine.public_bytes(Encoding.DER)
    for known in await ask_apple(key, "certificates"):
        if base64.b64decode(known["attributes"].get("certificateContent") or "") == der:
            return known["id"]
    return None


def _apple_says(r):
    with contextlib.suppress(Exception):
        return r.json()["errors"][0]["detail"]
    return f"error {r.status_code}"


async def _fetch(what, folder):
    """Download an archive once, make sure it is the one we know, and unpack it."""
    url, checksum = what
    place = folder / checksum[:12]
    if place.exists():
        return place
    async with httpx.AsyncClient(follow_redirects=True, timeout=60) as http:
        for attempt in range(8):
            try:
                data = (await http.get(url)).raise_for_status().content
                break
            except httpx.HTTPError as e:
                if attempt == 7:
                    raise HelperError(f"Could not download {url.rsplit('/', 1)[1]}, check the internet") from e
                await asyncio.sleep(2)
    if hashlib.sha256(data).hexdigest() != checksum:
        raise HelperError(f"{url.rsplit('/', 1)[1]} is not the file it should be, so it was not used")
    unpacked = place.with_suffix(".part")
    await asyncio.to_thread(zipfile.ZipFile(io.BytesIO(data)).extractall, unpacked)
    unpacked.replace(place)
    return place


_installing = set()  # installations under way, which may be broken off when the program closes


def stop():
    for process in list(_installing):
        process.kill()


def sweep(home):
    """Remove what an installation left behind that was cut short, above all the readable key."""
    shutil.rmtree(home / "helper" / "temp", ignore_errors=True)


def _run(command):
    """Run go-ios. It reports in JSON lines and can fail with exit code 0."""
    hidden = getattr(subprocess, "CREATE_NO_WINDOW", 0)
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, creationflags=hidden)
    if "install" in command:
        _installing.add(process)
    try:
        out, err = process.communicate(timeout=240 if "install" in command else 90)
    except subprocess.TimeoutExpired:  # its own text would show the command, and with it a password
        process.kill()
        raise HelperError("Signing took too long, trying again later") from None
    finally:
        _installing.discard(process)
    lines = []
    for line in (out + b"\n" + err).decode(errors="replace").splitlines():
        with contextlib.suppress(ValueError):
            if isinstance(parsed := json.loads(line), dict):
                lines.append(parsed)
    bad = next((x for x in lines if x.get("level") in ("ERROR", "FATAL")), None)
    if bad or process.returncode:
        raise HelperError(_explain(str((bad or {}).get("err") or (bad or {}).get("msg") or "signing failed")))
    return lines


def _explain(error):
    if "401 Unauthorized" in error:
        return "Apple refused the key. Check the Key ID, the Issuer ID and the .p8 file"
    if "creating certificate" in error and re.search(r"already have|maximum|limit", error):
        return "This Apple account has no room for another development certificate. Revoke an old one at developer.apple.com"
    return error[:300]


def _plist(profile):
    """The readable part of a signed provisioning profile."""
    return plistlib.loads(profile[profile.index(b"<?xml") : profile.index(b"</plist>") + 8])


def _still_good(profile):
    if not profile.exists():
        return False
    ends = _plist(profile.read_bytes())["ExpirationDate"]
    return ends > datetime.datetime.now() + datetime.timedelta(days=RENEW_DAYS)


async def _to_the_end(work):
    """Even when the program closes meanwhile: a certificate that Apple made must not get lost."""
    task = asyncio.ensure_future(work)
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        await asyncio.wait([task])
        raise


async def install(udid, key, home, run=_run):
    """Sign WebDriverAgent for this phone and install it. Raises HelperError with what to do about it.
    Returns the profile's id for trust()."""
    if sys.platform != "win32":  # ponytail: only the Windows build of go-ios is pinned, add the others when wanted
        raise HelperError("Automatic installation works on Windows. Elsewhere follow docs/webdriveragent.md")
    folder = home / "helper"
    async with _one_at_a_time:
        sweep(home)
        tool = str(await _fetch(GO_IOS, folder) / "ios.exe")
        agent = await _fetch(AGENT, folder) / "WebDriverAgentRunner-Runner.app"
        mine, temp = folder / key["issuer_id"], folder / "temp"  # a certificate belongs to an Apple account
        mine.mkdir(parents=True, exist_ok=True)
        temp.mkdir()
        saved, cert = mine / "identity.json", mine / "identity.p12"
        if saved.exists():
            identity = json.loads(saved.read_text())
        else:  # saved first, so that nothing is lost when the next step is cut short
            identity = {
                "password": seal(secrets.token_hex(16)),
                # an app's name must be unique in the whole world. It stays, or a phone would end up with two
                "bundle": f"fleet.{secrets.token_hex(4)}.WebDriverAgentRunner.xctrunner",
            }
            saved.write_text(json.dumps(identity))
        word, bundle = unseal(identity["password"]), f"--bundleid={identity['bundle']}"

        async def with_key(*command):
            private = temp / "key.p8"
            account = [f"--asc-key-id={key['key_id']}", f"--asc-issuer-id={key['issuer_id']}"]
            try:
                private.write_text(unseal(key["private_key"]))
                command = [tool, *command, *account, f"--asc-private-key={private}"]
                return await _to_the_end(asyncio.to_thread(run, command))
            finally:
                private.unlink(missing_ok=True)

        certificate = await _certificate_id(key, cert, word)
        if not certificate:
            made = await with_key(
                "sign", "certificate", "appstoreconnect", f"--p12-output={cert}", f"--p12password={word}"
            )
            certificate = next(x["certificateID"] for x in made if x.get("certificateID"))
        profile = mine / f"{udid}-{certificate}.mobileprovision"  # good only together with its certificate
        if not _still_good(profile):
            options = [bundle, f"--udid={udid}", f"--certificate-id={certificate}", f"--profile-output={profile}"]
            await with_key("sign", "provision", "appstoreconnect", *options)
        command = [tool, "ui", "install", "wda", f"--path={agent}", f"--p12file={cert}", f"--profile={profile}"]
        command += [f"--p12password={word}", bundle, f"--udid={udid}", f"--output={temp / 'signed.app'}"]
        uuid = _plist(profile.read_bytes())["UUID"]
        try:
            await asyncio.to_thread(run, command)
        except HelperError:
            profile.unlink(missing_ok=True)  # perhaps it was the reason, so the next try gets a new one
            raise
        finally:
            sweep(home)
    return uuid


async def trust(udid, profile_uuid):
    """What tapping Trust in Settings does. Not every iOS needs or offers it."""
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.amfi import AmfiService

    with contextlib.suppress(Exception):
        async with await create_using_usbmux(serial=udid, connection_type="USB", autopair=False) as lockdown:
            await AmfiService(lockdown).trust_app_signer(profile_uuid)
