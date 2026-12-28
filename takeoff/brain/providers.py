"""Streaming chat for Groq, Gemini (OpenAI-compatible) and Ollama (native API)."""

from __future__ import annotations

import asyncio
import base64
import json
import re
import time
from typing import AsyncIterator

import httpx

from ..config import Config


class ProviderError(RuntimeError):
    pass


class RateLimited(ProviderError):
    def __init__(self, retry_s: float, message: str):
        super().__init__(message)
        self.retry_s = retry_s


def _seconds(value: str) -> float:
    """'7.66', '2m59.56s', '1h2m', '120ms' -> seconds."""
    try:
        return float(value)
    except ValueError:
        units = {"h": 3600, "m": 60, "s": 1, "ms": 0.001}
        return sum(float(n) * units[u] for n, u in re.findall(r"([\d.]+)(ms|h|m|s)", value))


class Provider:
    def __init__(self, cfg: Config, transport: httpx.AsyncBaseTransport | None = None):
        self.cfg = cfg
        headers = {"Authorization": f"Bearer {cfg.api_key}"} if cfg.api_key else {}
        # A local model can take minutes to read a prompt on a CPU.
        read = 300.0 if cfg.provider == "ollama" else 15.0
        self.http = httpx.AsyncClient(
            headers=headers,
            timeout=httpx.Timeout(10.0, read=read),
            limits=httpx.Limits(max_keepalive_connections=4, keepalive_expiry=120),
            transport=transport,
        )
        self.ended = ""  # how the last reply ended: "stop", "length", or "" if it broke off
        self.requests_left: str | None = None  # as last reported by the server
        self._plain: set[str] = set()  # models that refused the reasoning options
        self._blocked: dict[str, float] = {}  # model -> monotonic time its limit resets
        self._warmed = 0.0

    async def close(self) -> None:
        await self.http.aclose()

    async def warm(self) -> None:
        """Open the connection while the user is still talking. It loads no model
        and uses no quota: the request is unauthenticated and goes to the root."""
        if self.cfg.provider == "ollama" or time.monotonic() - self._warmed < 60:
            return
        self._warmed = time.monotonic()
        try:
            root = httpx.URL(self.cfg.base_url).copy_with(path="/")
            await self.http.head(root, headers={"Authorization": ""}, timeout=4.0)
        except httpx.HTTPError:
            self._warmed = 0.0

    def pick(self, image: bool) -> str:
        """The model for this call: the same provider's backup model while the
        usual one is overloaded or over its limit."""
        usual, backup = self.cfg.vision_model if image else self.cfg.text_model, self.cfg.backup_model
        if backup and self._blocked.get(usual, 0) > time.monotonic() >= self._blocked.get(backup, 0):
            return backup
        return usual

    def available(self, model: str) -> bool:
        return time.monotonic() >= self._blocked.get(model, 0)

    def _options(self, model: str, max_tokens: int = 0) -> dict:
        """Settings that keep thinking short, and the reply limit."""
        if model in self._plain:
            return {}
        if self.cfg.provider == "gemini":
            # Gemini 3 cannot switch thinking off, and thinking counts toward the limit.
            lite = "flash-lite" in model
            effort = "medium" if max_tokens > 2500 else "minimal" if lite else "low"  # whole documents get more thought
            return {"reasoning_effort": effort, "max_completion_tokens": max(2500, max_tokens)}
        if self.cfg.provider != "groq":
            return {}
        if "gpt-oss" in model:
            return {"reasoning_effort": "low", "include_reasoning": False}
        if "qwen" in model:
            return {"reasoning_effort": "none"}
        return {}

    async def stream(self, system: str, user: str, image: bytes | None = None,
                     model: str | None = None, max_tokens: int = 900) -> AsyncIterator[str]:
        model = model or self.pick(image is not None)
        self.ended = ""
        if self.cfg.provider == "ollama":
            source = self._ollama(model, system, user, image, max_tokens)
        else:
            source = self._openai(model, system, user, image, max_tokens)
        try:
            async for piece in source:
                yield piece
        except httpx.TimeoutException:
            self._blocked[model] = time.monotonic() + 60
            raise RateLimited(2, f"{model} did not answer in time") from None
        except httpx.HTTPError as e:
            hint = " Is Ollama running?" if self.cfg.provider == "ollama" else " Check your connection."
            raise ProviderError(f"cannot reach {self.cfg.provider} ({type(e).__name__}).{hint}") from None

    async def complete(self, system: str, user: str, model: str, max_tokens: int = 300) -> str:
        return "".join([p async for p in self.stream(system, user, model=model, max_tokens=max_tokens)])

    async def _openai(self, model, system, user, image, max_tokens):
        content: str | list = user
        if image is not None:
            url = "data:image/jpeg;base64," + base64.b64encode(image).decode()
            content = [{"type": "text", "text": user}, {"type": "image_url", "image_url": {"url": url}}]
        body = {
            "model": model,
            "messages": [{"role": "system", "content": system}, {"role": "user", "content": content}],
            "stream": True,
            "temperature": 0.1,
            "max_completion_tokens": max_tokens,
        }
        for _ in range(2):
            options = self._options(model, max_tokens)
            # A long text is thought about before its first word.
            wait = httpx.Timeout(10.0, read=20.0) if max_tokens > 2500 else self.http.timeout
            async with self.http.stream("POST", f"{self.cfg.base_url}/chat/completions", json={**body, **options},
                                        timeout=wait) as r:
                self.requests_left = r.headers.get("x-ratelimit-remaining-requests", self.requests_left)
                if r.status_code == 400 and options:
                    text = await self._error(r)
                    if re.search("reasoning|thinking|max_completion", text, re.I):
                        self._plain.add(model)
                        continue
                    raise ProviderError(text)
                if r.status_code != 200:
                    await self._fail(r, model)
                async for line in r.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        return
                    event = json.loads(data)
                    if event.get("error"):
                        raise ProviderError(str(event["error"].get("message", "the model stopped"))[:300])
                    for choice in event.get("choices") or []:
                        self.ended = choice.get("finish_reason") or self.ended
                        if piece := (choice.get("delta") or {}).get("content"):
                            yield piece
                return
        raise ProviderError(f"{model} refused the request")

    async def _ollama(self, model, system, user, image, max_tokens):
        message = {"role": "user", "content": user}
        if image is not None:
            message["images"] = [base64.b64encode(image).decode()]
        body = {
            "model": model,
            "messages": [{"role": "system", "content": system}, message],
            "stream": True,
            "keep_alive": -1,  # keep the model loaded between requests
            "options": {"temperature": 0.1, "num_predict": max_tokens, "num_ctx": 8192},
        }
        async with self.http.stream("POST", f"{self.cfg.base_url}/api/chat", json=body) as r:
            if r.status_code != 200:
                await self._fail(r, model)
            async for line in r.aiter_lines():
                if not line.strip():
                    continue
                event = json.loads(line)
                if event.get("error"):
                    raise ProviderError(str(event["error"])[:300])
                if piece := (event.get("message") or {}).get("content"):
                    yield piece
                if event.get("done"):
                    self.ended = event.get("done_reason") or "stop"
                    return

    @staticmethod
    async def _error(r: httpx.Response) -> str:
        raw = (await r.aread()).decode("utf-8", "replace")
        try:
            data = json.loads(raw)
            if isinstance(data, list):
                data = data[0]
            error = data.get("error", data)
            if not isinstance(error, dict):
                return str(error)[:300]
            code = error.get("code", "")
            return (f"{code}: " if isinstance(code, str) and code else "") + str(error.get("message", error))[:600]
        except (ValueError, AttributeError, IndexError):
            return raw[:300]

    async def _fail(self, r: httpx.Response, model: str) -> None:
        text = await self._error(r)
        name = self.cfg.provider
        if r.status_code == 429:
            header = _seconds(r.headers.get("retry-after", ""))
            # Gemini sends no header; its message may say "retry in 12.3s".
            said = re.search(r"retry in ((?:[\d.]+(?:ms|h|m|s))+)", text, re.I)
            daily = re.search(r"quota_exceeded|per ?day|daily", text, re.I)
            if daily and not header:
                self._blocked[model] = time.monotonic() + 3600
                raise RateLimited(3600, f"{name}'s daily limit for {model} is used up")
            retry = header or (_seconds(said[1]) if said else 0) or 15.0
            self._blocked[model] = time.monotonic() + retry
            raise RateLimited(retry, f"{name} limit reached for {model}; it resets in about {_human(retry)}")
        if r.status_code in (500, 502, 503, 504, 529):
            self._blocked[model] = time.monotonic() + 60
            raise RateLimited(2, f"{model} is overloaded right now. Try again in a minute.")
        if r.status_code in (401, 403):
            raise ProviderError(f"{name} refused the API key ({r.status_code}). Check {self.cfg.key_name} in .env.")
        if r.status_code == 404:
            fix = f"Run: ollama pull {model}" if name == "ollama" else "Run: takeoff doctor --online"
            raise ProviderError(f"{name} has no model {model}. {fix}")
        if r.status_code == 413:
            raise ProviderError(f"{name} says this request is too large for your plan: {text}")
        raise ProviderError(f"{name} error {r.status_code}: {text}")


def _human(seconds: float) -> str:
    if seconds < 90:
        return f"{max(1, round(seconds))} s"
    if seconds < 5400:
        return f"{round(seconds / 60)} min"
    return f"{seconds / 3600:.1f} h"


async def with_retry(provider: Provider, status, make, image: bool):
    """Run `make()` (an async iterator factory). When a model is busy or over its
    limit, move to the backup model at once, or wait if the limit is short."""
    for attempt in range(3):
        used, started = provider.pick(image), False
        try:
            async for piece in make():
                started = True
                yield piece
            return
        except RateLimited as e:
            # After the first output, a retry could run the same command twice.
            if started or attempt == 2:
                raise
            other = provider.pick(image)
            if other != used and provider.available(other):
                await status("That model is busy; trying the backup")
                continue
            if e.retry_s > 65:  # per-minute limits pass; daily ones do not
                raise
            await status(f"Model busy: waiting {_human(e.retry_s)}")
            await asyncio.sleep(e.retry_s + 0.3)
