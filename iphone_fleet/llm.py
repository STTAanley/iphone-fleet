"""One question with one screenshot to any model: `await ask(provider, system, text, jpeg)`.

A provider is a dict: id, name, type, base_url, model, api_key, coords, max_parallel.
"""

import asyncio
import base64
import json
import os
import random
import shutil
import subprocess
import tempfile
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
        "type": "openai",
        "base_url": "http://127.0.0.1:11434/v1",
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
TYPES = {"openai", "anthropic", "claude_cli", "codex_cli"}
TIMEOUT = 180


class LLMError(Exception):
    pass


async def ask(p, system, text, jpeg):
    """Returns (answer, input tokens, output tokens). Raises LLMError with a readable reason."""
    call = {"openai": _openai, "anthropic": _anthropic, "claude_cli": _claude_cli, "codex_cli": _codex_cli}[p["type"]]
    return await call(p, system, text, jpeg)


async def models(p):
    """Model names the provider offers, or [] when it cannot list them."""
    if p["type"] == "openai":
        async with httpx.AsyncClient(timeout=15) as http:
            try:
                r = await http.get(p["base_url"].rstrip("/") + "/models", headers=_bearer(p))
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


async def _openai(p, system, text, jpeg):
    url = "data:image/jpeg;base64," + base64.b64encode(jpeg).decode()
    content = [{"type": "text", "text": text}, {"type": "image_url", "image_url": {"url": url}}]
    body = {
        "model": p.get("model", ""),
        "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
    }
    async with httpx.AsyncClient(timeout=TIMEOUT) as http:
        for attempt in range(5):
            try:
                r = await http.post(p["base_url"].rstrip("/") + "/chat/completions", json=body, headers=_bearer(p))
                problem = None if r.status_code == 200 else _reason(r)
                retry = r.status_code == 429 or r.status_code >= 500
            except httpx.HTTPError as e:
                problem, retry = f"cannot reach {p['base_url']}: {type(e).__name__}", True
            if problem is None:
                break
            if not retry or attempt == 4:
                raise LLMError(problem)
            await asyncio.sleep(2**attempt + random.random())
    data = r.json()
    try:
        answer = data["choices"][0]["message"]["content"] or ""
    except (KeyError, IndexError, TypeError):
        raise LLMError(f"unexpected answer: {str(data)[:300]}") from None
    usage = data.get("usage") or {}
    return answer, usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0)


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


async def _claude_cli(p, system, text, jpeg):
    """Claude Code in print mode, with no tools and none of the user's own setup loaded."""
    image = {"type": "base64", "media_type": "image/jpeg", "data": base64.b64encode(jpeg).decode()}
    content = [{"type": "image", "source": image}, {"type": "text", "text": text}]
    message = json.dumps({"type": "user", "message": {"role": "user", "content": content}}) + "\n"
    args = ["-p", "--input-format", "stream-json", "--output-format", "stream-json", "--verbose"]
    args += ["--safe-mode", "--tools", "", "--no-session-persistence", "--system-prompt", system]
    if p.get("model"):
        args += ["--model", p["model"]]
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as cwd:
        code, out, err = await asyncio.to_thread(_run, "claude", args, message, cwd)
    for line in reversed(out.splitlines()):
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if isinstance(event, dict) and event.get("type") == "result":
            if event.get("is_error"):
                raise LLMError(str(event.get("result") or event.get("errors"))[:300])
            u = event.get("usage") or {}
            read = sum(
                u.get(k) or 0 for k in ("input_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")
            )
            return event.get("result", ""), read, u.get("output_tokens", 0)
    raise LLMError(f"claude exited with code {code}: {(err or out)[-300:]}")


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
