"""One question with one screenshot to any model: `await ask(provider, system, text, jpeg)`.

A provider is a dict: id, name, type, base_url, model, api_key, coords, max_parallel.
"""

import asyncio
import atexit
import base64
import json
import os
import random
import shutil
import subprocess
import tempfile
import threading
import time
from pathlib import Path

import httpx

# coords: how the model likes to point. Claude and GPT answer best in pixels of the image they
# got, while Gemini and the open vision models were trained on a 0-1000 grid.
PRESETS = {
    "chatgpt": {
        "name": "ChatGPT (subscription, via Codex CLI)",
        "type": "codex_cli",
        "coords": "pixel",
        "max_parallel": 4,
    },
    "openai": {
        "name": "OpenAI API",
        "type": "openai",
        "base_url": "https://api.openai.com/v1",
        "coords": "pixel",
        "max_parallel": 20,
    },
    "claude": {
        "name": "Claude (subscription, via Claude Code)",
        "type": "claude_cli",
        "model": "sonnet",
        "coords": "pixel",
        "max_parallel": 4,
    },
    "anthropic": {
        "name": "Anthropic API",
        "type": "anthropic",
        "model": "claude-opus-5-6",
        "coords": "pixel",
        "max_parallel": 20,
    },
    "gemini": {
        "name": "Google Gemini",
        "type": "openai",
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
        "coords": "norm1000",
        "max_parallel": 20,
    },
    "openrouter": {
        "name": "OpenRouter",
        "type": "openai",
        "base_url": "https://openrouter.ai/api/v1",
        "coords": "norm1000",
        "max_parallel": 20,
    },
    "ollama": {
        "name": "Ollama (local)",
        "type": "ollama",
        "base_url": "http://127.0.0.1:11434",
        "coords": "norm1000",
        "max_parallel": 1,
    },
    "lmstudio": {
        "name": "LM Studio (local)",
        "type": "openai",
        "base_url": "http://127.0.0.1:1234/v1",
        "coords": "norm1000",
        "max_parallel": 1,
    },
}
TYPES = {"openai", "ollama", "anthropic", "claude_cli", "codex_cli"}
TIMEOUT = 180
CLI_TIMEOUT = 60  # Claude Code answers one step in seconds, so past this it is stuck and a new one is quicker
CLI_PATIENCE = 12
SPARE_SECONDS = 30


class LLMError(Exception):
    pass


async def ask(p, system, text, jpeg):
    """Returns (answer, input tokens, output tokens). Raises LLMError with a readable reason."""
    call = {
        "openai": _openai,
        "ollama": _ollama,
        "anthropic": _anthropic,
        "claude_cli": _claude_cli,
        "codex_cli": _codex_cli,
    }[p["type"]]
    return await call(p, system, text, jpeg)


async def models(p):
    """Model names the provider offers, or [] when it cannot list them."""
    if p["type"] in ("openai", "ollama"):
        root = p["base_url"].rstrip("/") if p["type"] == "openai" else _ollama_root(p) + "/v1"
        async with httpx.AsyncClient(timeout=15) as http:
            try:
                r = await http.get(root + "/models", headers=_bearer(p))
            except httpx.HTTPError as e:
                raise LLMError(f"cannot reach {p['base_url']}: {type(e).__name__}") from None
        if r.status_code != 200:
            raise LLMError(_reason(r))
        return sorted(m["id"].removeprefix("models/") for m in r.json().get("data", []))
    if p["type"] == "anthropic":
        import anthropic

        try:
            async with anthropic.AsyncAnthropic(api_key=p.get("api_key") or None) as client:
                return [m.id async for m in client.models.list()]
        except Exception as e:
            raise LLMError(str(e)[:300]) from None
    return ["sonnet", "opus", "haiku"] if p["type"] == "claude_cli" else []


def _bearer(p):
    return {"Authorization": f"Bearer {p['api_key']}"} if p.get("api_key") else {}


def _reason(response):
    try:
        body = response.json()
        body = body[0] if isinstance(body, list) else body
        message = body["error"]["message"] if isinstance(body["error"], dict) else body["error"]
    except Exception:
        message = response.text
    return f"HTTP {response.status_code}: {str(message)[:300]}"


async def _post(p, url, body):
    async with httpx.AsyncClient(timeout=TIMEOUT) as http:
        for attempt in range(5):
            try:
                r = await http.post(url, json=body, headers=_bearer(p))
                problem = None if r.status_code == 200 else _reason(r)
                retry = r.status_code == 429 or r.status_code >= 500
            except httpx.HTTPError as e:
                problem, retry = f"cannot reach {p['base_url']}: {type(e).__name__}", True
            if problem is None:
                return r.json()
            if not retry or attempt == 4:
                raise LLMError(problem)
            await asyncio.sleep(2**attempt + random.random())


async def _openai(p, system, text, jpeg):
    url = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()
    content = [{"type": "text", "text": text}, {"type": "image_url", "image_url": {"url": url}}]
    body = {
        "model": p.get("model", ""),
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
    }
    data = await _post(p, p["base_url"].rstrip("/") + "/chat/completions", body)
    try:
        answer = data["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        raise LLMError(f"unexpected answer: {str(data)[:300]}") from None
    usage = data.get("usage") or {}
    return answer, usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)


def _ollama_root(p):
    return p["base_url"].rstrip("/").removesuffix("/v1")


def _action(names, **fields):
    names = {"action": {"enum": names.split()}}
    return {
        "type": "object",
        "properties": names | fields,
        "required": ["action", *fields],
        "additionalProperties": False,
    }


_WORDS, _NUMBER, _POINT = {"type": "string"}, {"type": "number"}, {"type": "integer", "minimum": 0, "maximum": 3000}
# Ollama makes the model keep to this, which small models need more than any instruction
REPLY = {
    "type": "object",
    "properties": {
        "thought": {"type": "string", "maxLength": 200},
        "actions": {
            "type": "array",
            "minItems": 1,
            "maxItems": 3,
            "items": {
                "anyOf": [
                    _action("tap_text", text=_WORDS),
                    _action("open_app", app=_WORDS),
                    _action("open_url", url=_WORDS),
                    _action("tap double_tap long_press", x=_POINT, y=_POINT),
                    _action("swipe", x1=_POINT, y1=_POINT, x2=_POINT, y2=_POINT),
                    _action("scroll", direction={"enum": ["down", "up", "left", "right"]}),
                    _action("type", text=_WORDS),
                    _action("key", key={"enum": ["enter", "backspace"]}),
                    _action("button", button={"enum": ["home"]}),
                    _action("set_location", latitude=_NUMBER, longitude=_NUMBER),
                    _action("reset_location"),
                    _action("login", login=_WORDS, field={"enum": ["user", "password"]}),
                    _action("wait", seconds=_NUMBER),
                    _action("ask_user", question=_WORDS),
                    _action("done", success={"type": "boolean"}, result=_WORDS),
                ]
            },
        },
        "risky": {"type": "boolean"},
    },
    "required": ["thought", "actions", "risky"],
}


async def asleep(p):
    """Is this a local model that has to be loaded first? That takes up to a minute, which looks like a hang."""
    if p["type"] != "ollama":
        return False
    try:
        async with httpx.AsyncClient(timeout=3) as http:
            running = (await http.get(_ollama_root(p) + "/api/ps")).json()["models"]
        return p.get("model") not in [m["name"] for m in running]
    except (httpx.HTTPError, ValueError, KeyError):
        return False


async def _ollama(p, system, text, jpeg):
    """Ollama's own API, because its OpenAI one can neither switch off thinking nor make room for a long history."""
    body = {
        "model": p.get("model", ""),
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": text, "images": [base64.b64encode(jpeg).decode()]},
        ],
        "stream": False,
        "think": False,
        "format": REPLY,
        "keep_alive": "30m",
        "options": {"num_ctx": 8192, "num_predict": 500, "temperature": min(0.5 * p.get("stuck", 0), 1.0)},
    }
    data = await _post(p, _ollama_root(p) + "/api/chat", body)
    try:
        answer = data["message"]["content"]
    except (KeyError, TypeError):
        raise LLMError(f"unexpected answer: {str(data)[:300]}") from None
    return answer, data.get("prompt_eval_count", 0), data.get("eval_count", 0)


async def _anthropic(p, system, text, jpeg):
    import anthropic

    image = {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(jpeg).decode()}
    try:
        # With no key the SDK uses ANTHROPIC_API_KEY or an `ant auth login` profile
        async with anthropic.AsyncAnthropic(api_key=p.get("api_key") or None, max_retries=4, timeout=TIMEOUT) as client:
            r = await client.messages.create(
                model=p["model"],
                max_tokens=16000,
                system=system,
                messages=[
                    {"role": "user", "content": [{"type": "image", "source": image}, {"type": "text", "text": text}]}
                ],
            )
    except anthropic.APIStatusError as e:
        raise LLMError(f"HTTP {e.status_code}: {e.message}"[:300]) from None
    except (anthropic.AnthropicError, TypeError) as e:  # TypeError: no credentials found
        raise LLMError(str(e)[:300]) from None
    if r.stop_reason == "refusal":
        raise LLMError("the model refused this step")
    return "".join(b.text for b in r.content if b.type == "text"), r.usage.input_tokens, r.usage.output_tokens


def _run(name, args, stdin, cwd):
    path = shutil.which(name)
    if not path:
        raise LLMError(f"the `{name}` command is not installed")
    try:
        done = subprocess.run(
            [path, *args],
            input=stdin.encode(),
            capture_output=True,
            timeout=TIMEOUT,
            cwd=cwd,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            env={k: v for k, v in os.environ.items() if k != "CLAUDECODE"},
        )
    except subprocess.TimeoutExpired:
        raise LLMError(f"`{name}` did not answer in {TIMEOUT} s") from None
    return done.returncode, done.stdout.decode(errors="replace"), done.stderr.decode(errors="replace")


_spares = {}  # args -> [(process, timer that ends it)]: Claude Code already started for the next step
_cwd = []


def _claude_start(args):
    path = shutil.which("claude")
    if not path:
        raise LLMError("the `claude` command is not installed")
    if not _cwd:  # one empty folder for all of them: nothing of the user's to load, and nothing is written
        _cwd.append(tempfile.mkdtemp(prefix="iphone-fleet-"))
        atexit.register(lambda: [process.kill() for spares in _spares.values() for process, _ in spares])
        atexit.register(shutil.rmtree, _cwd[0], ignore_errors=True)
    process = subprocess.Popen(
        [path, *args],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        cwd=_cwd[0],
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        env={k: v for k, v in os.environ.items() if k != "CLAUDECODE"},
    )
    return process, _end_after(SPARE_SECONDS, process)


def _end_after(seconds, process):
    timer = threading.Timer(seconds, process.kill)
    timer.daemon = True
    timer.start()
    return timer


def _claude_take(args):
    """A started Claude Code for these arguments, and one more for the step after this."""
    try:
        process, timer = _spares.setdefault(args, []).pop()
        timer.cancel()
    except IndexError:
        process = None
    if process is None or process.poll() is not None:
        process, timer = _claude_start(args)
        timer.cancel()
    _spares[args].append(_claude_start(args))  # starting takes about a second, which this one spends thinking
    return process, _end_after(CLI_TIMEOUT + 5, process)  # whatever becomes of the run that asked for it


def _claude_answer(lines):
    """(answer, input tokens, output tokens) from Claude Code's stream of JSON lines, as early as it is complete."""
    answer, line = "", b""
    for line in lines:
        try:
            event = json.loads(line)
            kind, inner, message = event.get("type"), event.get("event") or {}, event.get("message") or {}
        except (ValueError, AttributeError):
            continue
        if kind == "assistant" and not event.get("error") and message.get("model") != "<synthetic>":
            answer = "".join(b.get("text", "") for b in message.get("content") or []) or answer
            continue
        if kind == "result" and event.get("is_error"):
            raise LLMError(str(event.get("result") or event.get("errors"))[:300])
        # "message_delta" ends the model's message. "result" has the same, but only after Claude Code has
        # also written a summary that nobody reads, which can take over a second.
        if kind == "result" or (answer and kind == "stream_event" and inner.get("type") == "message_delta"):
            u = (event if kind == "result" else inner).get("usage") or {}
            read = sum(
                u.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
            )
            return event.get("result") or answer, read, u.get("output_tokens", 0)
    raise ConnectionError(f"claude stopped without an answer: {line.decode(errors='replace')[-300:].strip()}")


def _claude_read(process, message):
    try:
        process.stdin.write(message)
        process.stdin.close()
    except OSError:
        pass
    return _claude_answer(process.stdout)


async def _claude_cli(p, system, text, jpeg):
    """Claude Code in print mode, with no tools and none of the user's own setup loaded."""
    image = {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(jpeg).decode()}
    content = [{"type": "image", "source": image}, {"type": "text", "text": text}]
    message = json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"
    args = ("-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose")
    args += ("--include-partial-messages",)  # for the "message_delta" that _claude_answer waits for
    args += ("--safe-mode", "--tools", "", "--no-session-persistence", "--system-prompt", system)
    if p.get("model"):
        args += ("--model", p["model"])

    async def once():
        process, timer = await asyncio.to_thread(_claude_take, args)
        try:
            return await asyncio.to_thread(_claude_read, process, message.encode())
        finally:
            timer.cancel()
            process.kill()  # also when the run is stopped, and instead of the second it takes to exit by itself

    # Now and then one request hangs for half a minute, so a slow one gets a second beside it and the first answer wins
    asked, why = set(), f"`claude` did not answer in {CLI_TIMEOUT} s"
    try:
        for patience in (CLI_PATIENCE, CLI_TIMEOUT):
            asked.add(asyncio.create_task(once()))
            end = time.monotonic() + patience
            while asked and time.monotonic() < end:
                done, asked = await asyncio.wait(
                    asked, timeout=end - time.monotonic(), return_when=asyncio.FIRST_COMPLETED
                )
                for task in done:
                    try:
                        return task.result()
                    except ConnectionError as e:
                        why = str(e)
        raise LLMError(why)
    finally:
        for task in asked:
            task.cancel()


async def _codex_cli(p, system, text, jpeg):
    """Codex in exec mode, signed in with `codex login`, so it runs on a ChatGPT plan."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as cwd:
        Path(cwd, "screen.jpg").write_bytes(jpeg)
        args = ["exec", "--skip-git-repo-check", "--ephemeral", "--ignore-user-config", "--ignore-rules"]
        args += ["--sandbox", "read-only", "--output-last-message", "answer.txt", "--image", "screen.jpg"]
        if p.get("model"):
            args += ["--model", p["model"]]
        prompt = f"{system}\n\nDo not run commands or read files. Answer from the attached image only.\n\n{text}"
        code, out, err = await asyncio.to_thread(_run, "codex", [*args, "-"], prompt, cwd)
        answer = Path(cwd, "answer.txt")
        if code or not answer.exists():
            raise LLMError(f"codex exited with code {code}: {(err or out)[-300:]}")
        return answer.read_text(encoding="utf-8", errors="replace"), 0, 0
