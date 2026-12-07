"""Async client for any OpenAI-compatible chat API.

All failures are turned into AIError so the bot can show its friendly
fallback line; technical details only ever go to the private log.
"""
from __future__ import annotations

import asyncio
import logging
import time
from typing import Any, Dict, Optional

import httpx

log = logging.getLogger("chitti.ai")


class AIError(Exception):
    def __init__(self, kind: str, detail: str = ""):
        super().__init__(f"{kind}: {detail}" if detail else kind)
        self.kind = kind


# Model ids that are not chat models (speech, safety filters, embeddings...).
_NOT_CHAT = ("whisper", "tts", "guard", "embed", "moderation", "speech",
             "transcri", "playai", "orpheus", "audio", "image", "rerank")
# Best fit first: quick, chatty models before slower "thinking" ones.
_PREFERRED = ("llama-3.3-70b", "70b-versatile", "versatile", "llama-4", "llama-3",
              "llama", "kimi", "gemma", "mistral", "mixtral", "gpt-4o-mini",
              "gpt-oss-20b", "gpt-oss", "qwen", "deepseek", "compound")


def choose_model(ids, exclude: str = "") -> Optional[str]:
    """Pick the most suitable chat model from the provider's own list."""
    usable = [m for m in ids
              if isinstance(m, str) and m and m != exclude
              and not any(bad in m.lower() for bad in _NOT_CHAT)]
    if not usable:
        return None

    def rank(model: str):
        low = model.lower()
        for i, want in enumerate(_PREFERRED):
            if want in low:
                return (i, len(model), model)
        return (len(_PREFERRED), len(model), model)
    return sorted(usable, key=rank)[0]


class AIClient:
    def __init__(self, cfg, transport: Optional[httpx.AsyncBaseTransport] = None,
                 sleep=asyncio.sleep):
        self.cfg = cfg
        self.model = cfg.ai_model     # replaced automatically if the provider drops it
        self._model_lookup_at = 0.0
        self._transport = transport
        self._client: Optional[httpx.AsyncClient] = None
        self._sleep = sleep
        self._use_completion_tokens = False
        self._more_room = False
        self._send_temperature = True
        self.last_ok: Optional[float] = None
        self.last_error: Optional[str] = None
        self.last_error_at: Optional[float] = None

    @property
    def configured(self) -> bool:
        key = self.cfg.ai_api_key
        return bool(key) and key != "YOUR_API_KEY_HERE"

    def status(self) -> Dict[str, Any]:
        return {"configured": self.configured, "model": self.model,
                "last_ok": self.last_ok, "last_error": self.last_error,
                "last_error_at": self.last_error_at}

    def _redact(self, text: str) -> str:
        key = self.cfg.ai_api_key
        return text.replace(key, "***") if key else text

    def _fail(self, kind: str, detail: str = "") -> AIError:
        self.last_error = kind
        self.last_error_at = time.time()
        log.error("AI request failed (%s) %s", kind, self._redact(detail)[:300])
        return AIError(kind, "")

    def _payload(self, system: str, user: str) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "model": self.model,
            "messages": [{"role": "system", "content": system},
                         {"role": "user", "content": user}],
        }
        key = "max_completion_tokens" if self._use_completion_tokens else "max_tokens"
        payload[key] = self.cfg.ai_max_tokens * (8 if self._more_room else 1)
        if self._send_temperature:
            payload["temperature"] = self.cfg.ai_temperature
        return payload

    async def _switch_model(self, headers: Dict[str, str]) -> bool:
        """The provider no longer offers our model: ask which ones it has and
        move to the best one. Returns True when a new model was chosen."""
        now = time.time()
        if now - self._model_lookup_at < 300:      # at most one lookup per 5 min
            return False
        self._model_lookup_at = now
        try:
            resp = await self._client.get(f"{self.cfg.ai_base_url}/models",
                                          headers=headers)
            if resp.status_code != 200:
                log.warning("Could not list AI models (HTTP %s)", resp.status_code)
                return False
            data = resp.json()
            items = data.get("data", data) if isinstance(data, dict) else data
            ids = [m.get("id") for m in items
                   if isinstance(m, dict) and m.get("active", True)]
        except Exception as exc:
            log.warning("Could not list AI models: %s", self._redact(repr(exc))[:200])
            return False
        new = choose_model(ids, exclude=self.model)
        if not new:
            log.warning("The AI provider lists no usable chat model")
            return False
        log.warning("AI model '%s' is not available on this account; "
                    "switching to '%s'", self.model, new)
        self.model = new
        return True

    async def complete(self, system: str, user: str) -> str:
        if not self.configured:
            raise self._fail("not_configured", "AI_API_KEY is not set")
        if self._client is None:
            self._client = httpx.AsyncClient(
                timeout=httpx.Timeout(self.cfg.ai_timeout, connect=10.0),
                transport=self._transport)
        url = f"{self.cfg.ai_base_url}/chat/completions"
        headers = {"Authorization": f"Bearer {self.cfg.ai_api_key}",
                   "Content-Type": "application/json"}
        kind, detail = "unknown", ""
        attempt = 0
        adapted = 0
        while attempt <= self.cfg.ai_max_retries:
            delay = min(1.0 * (2 ** attempt), 6.0)
            try:
                resp = await self._client.post(url, json=self._payload(system, user),
                                               headers=headers)
            except httpx.TimeoutException:
                kind, detail = "timeout", f"no answer within {self.cfg.ai_timeout}s"
            except httpx.HTTPError as exc:
                kind, detail = "network", repr(exc)
            else:
                code = resp.status_code
                body = resp.text[:500]
                if code == 200:
                    try:
                        text = resp.json()["choices"][0]["message"]["content"]
                    except Exception:
                        raise self._fail("bad_response", body)
                    if isinstance(text, str) and text.strip():
                        self.last_ok = time.time()
                        return text.strip()
                    if not self._more_room:
                        # "Thinking" models can use up the whole budget before
                        # writing a word: give them more room and ask again.
                        self._more_room = True
                        log.warning("AI gave an empty reply; allowing longer answers from now on")
                        continue
                    kind, detail = "empty", "provider returned an empty reply"
                elif code in (401, 403):
                    raise self._fail("auth", f"HTTP {code}: check AI_API_KEY. {body}")
                elif code == 404:
                    if "model" in body.lower() and await self._switch_model(headers):
                        continue
                    raise self._fail("not_found",
                                     f"HTTP 404: check AI_BASE_URL and AI_MODEL. {body}")
                elif code == 400:
                    low = body.lower()
                    # Some newer models reject max_tokens or a custom temperature.
                    if adapted < 2 and "max_tokens" in low and not self._use_completion_tokens:
                        self._use_completion_tokens = True
                        adapted += 1
                        continue
                    if adapted < 2 and "temperature" in low and self._send_temperature:
                        self._send_temperature = False
                        adapted += 1
                        continue
                    raise self._fail("bad_request", f"HTTP 400: {body}")
                elif code == 429:
                    kind, detail = "rate_limit", body
                    try:
                        delay = min(float(resp.headers.get("retry-after", delay)), 8.0)
                    except ValueError:
                        pass
                elif code >= 500:
                    kind, detail = "server", f"HTTP {code}: {body}"
                else:
                    raise self._fail("http", f"HTTP {code}: {body}")
            attempt += 1
            if attempt <= self.cfg.ai_max_retries:
                log.warning("AI request problem (%s), retry %d/%d in %.1fs",
                            kind, attempt, self.cfg.ai_max_retries, delay)
                await self._sleep(delay)
        raise self._fail(kind, detail)

    async def aclose(self) -> None:
        if self._client is not None:
            try:
                await self._client.aclose()
            finally:
                self._client = None
