"""Installs WebDriverAgent, the helper app without which iOS 15 and 16 cannot be touched from a computer.

Apple only runs apps signed by a member of its Developer Program. With that member's App Store Connect key this
module does the rest: it registers the phone, creates the certificate and the profile, signs the app and installs it.
The talking to Apple and the signing is done by go-ios, https://github.com/danielpaulus/go-ios.
"""

import asyncio
import contextlib
import datetime
import hashlib
import io
import json
import logging
import plistlib
import re
import secrets
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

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


async def ask_apple(key, transport=None):
    """Check the key with Apple before anything is installed. Returns how many iPhones are registered."""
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
                    APPLE + "/v1/devices", params={"limit": 200}, headers={"Authorization": f"Bearer {token}"}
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
    return len(r.json()["data"])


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


def _run(command):
    """Run go-ios. It reports in JSON lines and can fail with exit code 0."""
    try:
        done = subprocess.run(
            command, capture_output=True, timeout=240, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
    except subprocess.TimeoutExpired:  # its own text would show the command, and with it a password
        raise HelperError("Signing took too long, trying again later") from None
    lines = []
    for line in (done.stdout + b"\n" + done.stderr).decode(errors="replace").splitlines():
        with contextlib.suppress(ValueError):
            if isinstance(parsed := json.loads(line), dict):
                lines.append(parsed)
    bad = next((x for x in lines if x.get("level") in ("ERROR", "FATAL")), None)
    if bad or done.returncode:
        raise HelperError(_explain(str((bad or {}).get("err") or (bad or {}).get("msg") or "signing failed")))
    return lines


def _explain(error):
    if "401" in error:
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


async def install(udid, key, home, run=_run):
    """Sign WebDriverAgent for this phone and install it. Raises HelperError with what to do about it.
    Returns the profile's id for trust()."""
    if sys.platform != "win32":  # ponytail: only the Windows build of go-ios is pinned, add the others when wanted
        raise HelperError("Automatic installation works on Windows. Elsewhere follow docs/webdriveragent.md")
    folder = home / "helper"
    async with _one_at_a_time:
        tool = str(await _fetch(GO_IOS, folder) / "ios.exe")
        agent = await _fetch(AGENT, folder) / "WebDriverAgentRunner-Runner.app"
        mine = folder / key["key_id"]  # a certificate belongs to one Apple account
        mine.mkdir(parents=True, exist_ok=True)
        saved, cert, profile = mine / "identity.json", mine / "identity.p12", mine / f"{udid}.mobileprovision"
        with tempfile.TemporaryDirectory() as temp:
            private = Path(temp) / "key.p8"
            account = [f"--asc-key-id={key['key_id']}", f"--asc-issuer-id={key['issuer_id']}"]
            account += [f"--asc-private-key={private}"]
            private.write_text(unseal(key["private_key"]))
            # Apple's certificates last a year
            if not cert.exists() or not saved.exists() or time.time() - saved.stat().st_mtime > 350 * 86400:
                for old in mine.glob("*.mobileprovision"):
                    old.unlink()
                word = secrets.token_hex(16)
                command = [tool, "sign", "certificate", "appstoreconnect", *account]
                lines = await asyncio.to_thread(run, [*command, f"--p12-output={cert}", f"--p12password={word}"])
                identity = {
                    "certificate": next(x["certificateID"] for x in lines if x.get("certificateID")),
                    "password": seal(word),
                    # an app's name must be unique in the whole world
                    "bundle": f"fleet.{secrets.token_hex(4)}.WebDriverAgentRunner.xctrunner",
                }
                saved.write_text(json.dumps(identity))
            identity = json.loads(saved.read_text())
            bundle = f"--bundleid={identity['bundle']}"
            if not _still_good(profile):
                command = [tool, "sign", "provision", "appstoreconnect", bundle, *account, f"--udid={udid}"]
                command += [f"--certificate-id={identity['certificate']}", f"--profile-output={profile}"]
                await asyncio.to_thread(run, command)
            command = [tool, "ui", "install", "wda", f"--path={agent}", f"--p12file={cert}", f"--profile={profile}"]
            command += [f"--p12password={unseal(identity['password'])}", bundle, f"--udid={udid}"]
            await asyncio.to_thread(run, [*command, f"--output={Path(temp) / 'signed.app'}"])
    return _plist(profile.read_bytes())["UUID"]


async def trust(udid, profile_uuid):
    """What tapping Trust in Settings does. Not every iOS needs or offers it."""
    from pymobiledevice3.lockdown import create_using_usbmux
    from pymobiledevice3.services.amfi import AmfiService

    with contextlib.suppress(Exception):
        async with await create_using_usbmux(serial=udid, connection_type="USB", autopair=False) as lockdown:
            await AmfiService(lockdown).trust_app_signer(profile_uuid)
