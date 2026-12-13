"""OpenAI-compatible API client for B3 (standard library only)."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from .config import SETUP_TEXT, Config

RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class APIError(Exception):
    """Raised when the API cannot return a reply."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


@dataclass
class ChatResult:
    content: str
    usage: dict = field(default_factory=dict)
    model: str = ""
    raw: dict = field(default_factory=dict)


def parse_sse_line(line):
    """Return the text delta from one Server-Sent Events line, or None."""
    if isinstance(line, bytes):
        line = line.decode("utf-8", "replace")
    line = line.strip()
    if not line or not line.startswith("data:"):
        return None
    data = line[5:].strip()
    if data == "[DONE]":
        return None
    try:
        payload = json.loads(data)
        choice = payload["choices"][0]
    except (ValueError, KeyError, IndexError, TypeError):
        return None
    delta = choice.get("delta") or {}
    if delta.get("content"):
        return delta["content"]
    message = choice.get("message") or {}
    return message.get("content") or None


class APIClient:
    """Chat client for OpenRouter or any OpenAI-compatible endpoint."""

    def __init__(self, config=None):
        self.config = config or Config.from_env()

    def _payload(self, messages, stream=False):
        payload = {
            "model": self.config.model,
            "messages": list(messages),
            "temperature": self.config.temperature,
        }
        if self.config.max_tokens:
            payload["max_tokens"] = self.config.max_tokens
        if stream:
            payload["stream"] = True
        return payload

    def _request(self, messages, stream=False):
        if not self.config.has_api_key:
            raise APIError(SETUP_TEXT)
        return urllib.request.Request(
            self.config.chat_completions_url,
            data=json.dumps(self._payload(messages, stream)).encode("utf-8"),
            headers={
                "Authorization": "Bearer " + self.config.api_key,
                "Content-Type": "application/json",
                "HTTP-Referer": "https://github.com/DoDevo/B3",
                "X-Title": "B3",
            },
            method="POST",
        )

    def _open(self, request):
        """Open the request, retrying transient failures with backoff."""
        attempts = self.config.max_retries + 1
        for attempt in range(attempts):
            try:
                return urllib.request.urlopen(
                    request, timeout=self.config.timeout)
            except urllib.error.HTTPError as error:
                detail = error.read().decode("utf-8", "replace")[:300]
                if error.code in RETRYABLE_STATUS and attempt < attempts - 1:
                    time.sleep(min(0.2 * (2 ** attempt), 5.0))
                    continue
                raise APIError(
                    "HTTP " + str(error.code) + ": " + detail,
                    status=error.code)
            except urllib.error.URLError as error:
                if attempt < attempts - 1:
                    time.sleep(min(0.2 * (2 ** attempt), 5.0))
                    continue
                raise APIError("Network error: " + str(error))
        raise APIError("API request failed")

    def chat(self, messages):
        """Send messages and return a ChatResult with content and usage."""
        request = self._request(messages)
        with self._open(request) as response:
            data = json.loads(response.read().decode("utf-8"))
        try:
            content = data["choices"][0]["message"]["content"].strip()
        except (KeyError, IndexError, TypeError, AttributeError):
            raise APIError("Unexpected API response: " + str(data)[:300])
        return ChatResult(
            content=content,
            usage=data.get("usage") or {},
            model=data.get("model") or self.config.model,
            raw=data,
        )

    def stream_chat(self, messages):
        """Yield reply text pieces as they stream in (SSE)."""
        request = self._request(messages, stream=True)
        with self._open(request) as response:
            for line in response:
                piece = parse_sse_line(line)
                if piece:
                    yield piece
