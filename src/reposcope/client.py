"""Minimal OpenAI-compatible client for SubQ Savant, with retries and usage capture."""

from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx

DEFAULT_BASE_URL = "https://api.subq.ai/v1"
DEFAULT_MODEL = "subq-savant-1.4"


def load_dotenv(path: Path = Path(".env")) -> None:
    """Minimal .env loader: KEY=VALUE lines, never overriding real env vars."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        if key and key not in os.environ:
            os.environ[key] = value


@dataclass
class SavantConfig:
    api_key: str
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    timeout: float = 1800.0  # a 2M-token prefill is slow; be patient

    @classmethod
    def from_env(cls) -> "SavantConfig":
        load_dotenv()
        key = os.environ.get("SUBQ_API_KEY", "")
        if not key:
            raise RuntimeError("SUBQ_API_KEY is not set")
        return cls(
            api_key=key,
            base_url=os.environ.get("SUBQ_BASE_URL", DEFAULT_BASE_URL).rstrip("/"),
            model=os.environ.get("SUBQ_MODEL", DEFAULT_MODEL),
        )


@dataclass
class ChatResult:
    text: str
    usage: dict = field(default_factory=dict)
    latency_s: float = 0.0
    finish_reason: str | None = None


class SavantClient:
    def __init__(self, config: SavantConfig | None = None) -> None:
        self.config = config or SavantConfig.from_env()
        self._http = httpx.Client(
            base_url=self.config.base_url,
            headers={"Authorization": f"Bearer {self.config.api_key}"},
            timeout=httpx.Timeout(self.config.timeout, connect=30.0),
        )

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "SavantClient":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def chat(
        self,
        messages: list[dict],
        *,
        max_tokens: int = 16_000,
        temperature: float | None = None,
        response_format: dict | None = None,
        reasoning_effort: str | None = None,
        prompt_cache_key: str | None = None,
        stream: bool = False,
        max_retries: int = 5,
    ) -> ChatResult:
        payload: dict = {
            "model": self.config.model,
            "messages": messages,
            "max_tokens": max_tokens,
        }
        if temperature is not None:
            payload["temperature"] = temperature
        if response_format is not None:
            payload["response_format"] = response_format
        if reasoning_effort is not None:
            payload["reasoning_effort"] = reasoning_effort
        if prompt_cache_key is not None:
            payload["prompt_cache_key"] = prompt_cache_key
        if stream:
            payload["stream"] = True
            payload["stream_options"] = {"include_usage": True}

        started = time.monotonic()
        for attempt in range(max_retries):
            try:
                if stream:
                    return self._stream_once(payload, started)
                return self._post_once(payload, started)
            except httpx.TransportError as exc:
                if attempt == max_retries - 1:
                    raise
                wait = 2 ** attempt
                print(f"[client] transport error ({exc}); retrying in {wait}s")
                time.sleep(wait)
            except _RetryableHTTP as exc:
                if attempt == max_retries - 1:
                    raise RuntimeError(str(exc)) from exc
                wait = min(60, 2 ** attempt * 2)
                print(f"[client] HTTP {exc.status}; retrying in {wait}s")
                time.sleep(wait)

        raise RuntimeError("unreachable")

    def _post_once(self, payload: dict, started: float) -> ChatResult:
        resp = self._http.post("/chat/completions", json=payload)
        self._raise_if_retryable(resp)
        if resp.status_code >= 400:
            raise RuntimeError(f"HTTP {resp.status_code} from {resp.request.url}: {resp.text[:2000]}")
        data = resp.json()
        choice = data["choices"][0]
        return ChatResult(
            text=choice["message"]["content"] or "",
            usage=data.get("usage", {}),
            latency_s=time.monotonic() - started,
            finish_reason=choice.get("finish_reason"),
        )

    def _stream_once(self, payload: dict, started: float) -> ChatResult:
        parts: list[str] = []
        usage: dict = {}
        finish: str | None = None
        done = False
        with self._http.stream("POST", "/chat/completions", json=payload) as resp:
            self._raise_if_retryable(resp)
            if resp.status_code >= 400:
                body = resp.read().decode("utf-8", "replace")
                raise RuntimeError(f"HTTP {resp.status_code} from {resp.request.url}: {body[:2000]}")
            for raw in resp.iter_lines():
                line = raw.strip()
                if not line:
                    continue
                if line.startswith("data:"):
                    line = line[5:].strip()
                if line == "[DONE]":
                    done = True
                    break
                try:
                    data = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if data.get("usage"):
                    usage = data["usage"]
                for choice in data.get("choices", []):
                    delta = choice.get("delta") or {}
                    if delta.get("content"):
                        parts.append(delta["content"])
                    if choice.get("finish_reason"):
                        finish = choice["finish_reason"]
        if not done:
            # Per the API docs: a stream ending before [DONE] is a failed request.
            raise httpx.ReadError("stream ended before [DONE]")
        return ChatResult(
            text="".join(parts),
            usage=usage,
            latency_s=time.monotonic() - started,
            finish_reason=finish,
        )

    @staticmethod
    def _raise_if_retryable(resp: httpx.Response) -> None:
        if resp.status_code in (429, 500, 502, 503, 504):
            raise _RetryableHTTP(resp.status_code)


class _RetryableHTTP(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(f"HTTP {status}")
        self.status = status
