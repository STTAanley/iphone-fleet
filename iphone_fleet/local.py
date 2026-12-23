"""A free model on this computer, set up with one click: Ollama is installed and started, the model downloaded."""

import asyncio
import json
import logging
import os
import shutil
import subprocess
import sys

import httpx

log = logging.getLogger("local")
URL = "http://127.0.0.1:11434"
MODEL = "huihui_ai/qwen3.5-abliterated:4b"  # why this one: docs/modele-bez-ograniczen.md
TRIES = 60  # a download goes on where it broke off, so on a bad line it only needs patience


class LocalModel:
    def __init__(self, url=URL):
        self.url, self.step, self.percent, self.error, self.job = url, "", 0, "", None
        self.installer = None

    def view(self):
        busy = bool(self.job and not self.job.done())
        return {"model": MODEL, "busy": busy, "step": self.step, "percent": self.percent, "error": self.error}

    def stop(self):
        """The program closes. An installation that has begun would otherwise hold it open."""
        if self.job:
            self.job.cancel()
        if self.installer:
            self.installer.kill()

    def start(self, ready):
        """Set it up in the background, then call ready(provider)."""
        if self.job and not self.job.done():
            return
        self.step, self.percent, self.error = "start", 0, ""
        self.job = asyncio.create_task(self._work(ready))

    async def _work(self, ready):
        try:
            if not await self._answers():
                await self._start_ollama()
            await self._download()
            self.step = "ready"
            ready({"name": "Ollama", "type": "ollama", "base_url": self.url, "model": MODEL, "coords": "norm1000"})
        except Exception as e:
            log.warning("local model: %r", e)
            self.error = str(e) or type(e).__name__

    async def _answers(self):
        try:
            async with httpx.AsyncClient(timeout=3) as http:
                return (await http.get(self.url + "/api/version")).status_code == 200
        except httpx.HTTPError:
            return False

    async def _start_ollama(self):
        path = _find()
        if not path and sys.platform == "win32" and shutil.which("winget"):
            self.step = "install"
            command = "winget install --exact --id Ollama.Ollama --silent"
            command += " --accept-package-agreements --accept-source-agreements"
            hidden = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            self.installer = subprocess.Popen(  # noqa: ASYNC220 - waited for in a thread
                command.split(), stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=hidden
            )
            await asyncio.to_thread(self.installer.wait)
            path = _find()
        if not path:
            raise RuntimeError("Install Ollama from ollama.com, then click again")
        self.step = "start"
        if not await self._answers():  # its installer may have started it already
            hidden = getattr(subprocess, "CREATE_NO_WINDOW", 0)
            subprocess.Popen(  # noqa: ASYNC220 - it returns at once and outlives us
                [path, "serve"], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=hidden
            )
        for _ in range(60):
            if await self._answers():
                return
            await asyncio.sleep(1)
        raise RuntimeError("Ollama does not start. Open it once by hand, then click again")

    async def _download(self):
        self.step, errors = "download", []
        for attempt in range(TRIES):
            try:
                async with (
                    httpx.AsyncClient(timeout=httpx.Timeout(20, read=90)) as http,
                    http.stream("POST", self.url + "/api/pull", json={"model": MODEL}) as r,
                ):
                    async for line in r.aiter_lines():
                        news = json.loads(line)
                        if news.get("status") == "success":
                            return
                        if news.get("total", 0) > 50_000_000:  # the model itself, not its small companions
                            self.percent = int(100 * news.get("completed", 0) / news["total"])
                        if news.get("error"):
                            errors.append(news["error"])
                            log.info("download: %s", news["error"])
            except (httpx.HTTPError, ValueError) as e:
                log.info("download, attempt %d: %r", attempt, e)
            if len(errors) >= 5 and len(set(errors[-5:])) == 1:  # a full disk does not get better by trying
                raise RuntimeError(f"Ollama says: {errors[-1]}"[:300])
            await asyncio.sleep(2)
        raise RuntimeError("The download keeps breaking off, check the internet and click again")


def _find():
    usual = os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "Ollama", "ollama.exe")
    return shutil.which("ollama") or (usual if os.path.exists(usual) else None)
