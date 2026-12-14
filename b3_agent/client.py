"""OpenAI-compatible API client for B3 (standard library only)."""

from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from .config import SETUP_TEXT, Config
from .monitoring import UsageStore

RETRYABLE_STATUS = {429, 500, 502, 503, 504}


class APIError(Exception):
    """Raised when the API cannot return a reply."""

    def __init__(self, message, status=None):
        super().__init__(message)
        self.status = status


@dataclass
class ChatResult:
    content: str = ""
    usage: dict = field(default_factory=dict)
    model: str = ""
    raw: dict = field(default_factory=dict)
    tool_calls: list = field(default_factory=list)
    message: dict = field(default_factory=dict)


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

    def _headers(self):
        return {
            "Authorization": "Bearer " + self.config.api_key,
            "Content-Type": "application/json",
            "HTTP-Referer": "https://github.com/DoDevo/B3",
            "X-Title": "B3",
        }

    def _payload(self, messages, stream=False, tools=None):
        payload = {
            "model": self.config.model,
            "messages": list(messages),
            "temperature": self.config.temperature,
        }
        if self.config.max_tokens:
            payload["max_tokens"] = self.config.max_tokens
        if stream:
            payload["stream"] = True
        if tools:
            payload["tools"] = tools
            payload["tool_choice"] = "auto"
        return payload

    def _request(self, messages, stream=False, tools=None):
        if not self.config.has_api_key:
            raise APIError(SETUP_TEXT)
        return urllib.request.Request(
            self.config.chat_completions_url,
            data=json.dumps(
                self._payload(messages, stream, tools)).encode("utf-8"),
            headers=self._headers(),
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

    def chat(self, messages, tools=None):
        """Send messages; return content, usage, and any tool calls."""
        request = self._request(messages, tools=tools)
        with self._open(request) as response:
            data = json.loads(response.read().decode("utf-8"))
        try:
            message = data["choices"][0]["message"]
        except (KeyError, IndexError, TypeError):
            raise APIError("Unexpected API response: " + str(data)[:300])
        content = (message.get("content") or "").strip(); UsageStore().record(model=data.get("model") or self.config.model, provider=getattr(self.config, "provider", ""), usage=data.get("usage") or {})
        return ChatResult(
            content=content,
            usage=data.get("usage") or {},
            model=data.get("model") or self.config.model,
            raw=data,
            tool_calls=message.get("tool_calls") or [],
            message=message,
        )

    def stream_chat(self, messages):
        """Yield reply text pieces as they stream in (SSE)."""
        request = self._request(messages, stream=True)
        with self._open(request) as response:
            for line in response:
                piece = parse_sse_line(line)
                if piece:
                    yield piece

    def ping(self):
        """Check the API connection via the /models endpoint.

        Returns a short success message; raises APIError on failure.
        """
        if not self.config.has_api_key:
            raise APIError(SETUP_TEXT)
        request = urllib.request.Request(
            self.config.models_url, headers=self._headers(), method="GET")
        with self._open(request) as response:
            body = response.read().decode("utf-8", "replace")
        try:
            data = json.loads(body)
            count = len(data.get("data") or [])
        except ValueError:
            count = 0
        if count:
            return "Connected. " + str(count) + " models available."
        return "Connected to " + self.config.base_url


# --- Lane 10: timeout/streaming hang + fast answers (append-only) ---
# A socket timeout alone never bounds a request: keepalive/trickle bytes
# reset it forever, retries multiply it, and a stream that never sends
# [DONE] (or sends it and keeps the socket open) hangs the answer.
import math as _math

from .security import redact_secrets as _redact

_MAX_RESPONSE_BYTES = 8 * 1024 * 1024
_STREAM_IDLE_CAP = 60.0
_STREAM_TOTAL_CAP = 900.0


def _bounded_timeout(value, cap=None):
    try:
        timeout = float(value)
    except (TypeError, ValueError):
        timeout = 60.0
    if not _math.isfinite(timeout):
        timeout = 60.0
    timeout = max(1.0, min(timeout, 300.0))
    return min(timeout, cap) if cap else timeout


def _retry_after(error):
    headers = getattr(error, "headers", None) or getattr(error, "hdrs", None)
    try:
        return float(headers.get("Retry-After")) if headers else None
    except (TypeError, ValueError, AttributeError):
        return None


def _set_socket_timeout(response, timeout):
    for chain in (("fp", "raw", "_sock"), ("fp", "_sock"), ("raw", "_sock")):
        obj = response
        try:
            for attr in chain:
                obj = getattr(obj, attr)
            obj.settimeout(max(0.1, timeout))
            return
        except Exception:
            continue


def _read_bounded(response, limit, deadline):
    chunks, total = [], 0
    while True:
        if time.monotonic() > deadline:
            raise APIError("Timed out reading the API response")
        try:
            chunk = response.read(65536)
        except TypeError:
            chunk = response.read()
            chunks.append(chunk or b"")
            break
        except (TimeoutError, OSError) as error:
            raise APIError("Timed out reading the API response: " + _redact(str(error))[:200])
        if not chunk:
            break
        if isinstance(chunk, str):
            chunk = chunk.encode("utf-8", "replace")
        total += len(chunk)
        if total > limit:
            raise APIError("API response was unexpectedly large")
        chunks.append(chunk)
    data = b"".join(chunks)
    if len(data) > limit:
        raise APIError("API response was unexpectedly large")
    return data


def _content_text(content):
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict) and isinstance(part.get("text"), str):
                parts.append(part["text"])
        return "".join(parts)
    return ""


def _open(self, request, *, deadline=None, timeout_cap=None):
    """Bounded retries under one overall deadline; Retry-After honoured
    up to a cap, beyond which we fail fast instead of sleeping."""
    timeout = _bounded_timeout(getattr(self.config, "timeout", 60), timeout_cap)
    try:
        retries = int(getattr(self.config, "max_retries", 2))
    except (TypeError, ValueError):
        retries = 2
    attempts = max(1, min(retries, 5) + 1)
    if deadline is None:
        deadline = time.monotonic() + timeout * attempts + 10
    last_error = None
    for attempt in range(attempts):
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise APIError("API request timed out")
        try:
            return urllib.request.urlopen(request, timeout=min(timeout, remaining))
        except urllib.error.HTTPError as error:
            try:
                detail = error.read(4096)
            except TypeError:
                detail = error.read()
            except Exception:
                detail = b""
            if isinstance(detail, bytes):
                detail = detail.decode("utf-8", "replace")
            detail = _redact(str(detail))[:300]
            last_error = APIError(f"HTTP {error.code}: {detail}", status=error.code)
            if error.code not in RETRYABLE_STATUS or attempt >= attempts - 1:
                raise last_error
            wait = _retry_after(error)
            if wait is not None and wait > 10:
                raise APIError(f"HTTP {error.code}: rate limited, retry in {int(wait)}s", status=error.code)
            delay = min(max(0.2 * (2 ** attempt), wait or 0), 5.0)
        except (urllib.error.URLError, TimeoutError, OSError) as error:
            last_error = APIError("Network error: " + _redact(str(error))[:300])
            if attempt >= attempts - 1:
                raise last_error
            delay = min(0.2 * (2 ** attempt), 5.0)
        if time.monotonic() + delay > deadline:
            raise APIError("API request timed out")
        time.sleep(delay)
    raise last_error or APIError("API request failed")


APIClient._open = _open



def _sse_event(line):
    """Return (piece, done, error) for one SSE line."""
    if isinstance(line, bytes):
        line = line.decode("utf-8", "replace")
    line = str(line or "").strip()
    if not line or not line.startswith("data:"):
        return None, False, None
    data = line[5:].strip()
    if data == "[DONE]":
        return None, True, None
    try:
        payload = json.loads(data)
    except ValueError:
        return None, False, None
    if not isinstance(payload, dict):
        return None, False, None
    if payload.get("error"):
        return None, False, _redact(str(payload["error"]))[:300]
    try:
        choice = payload["choices"][0]
    except (KeyError, IndexError, TypeError):
        return None, False, None
    if not isinstance(choice, dict):
        return None, False, None
    delta = choice.get("delta") or {}
    piece = _content_text(delta.get("content")) if isinstance(delta, dict) else ""
    if not piece:
        piece = _content_text(choice.get("text"))
    if not piece:
        message = choice.get("message") or {}
        piece = _content_text(message.get("content")) if isinstance(message, dict) else ""
    return piece or None, False, None


def parse_sse_line(line):
    return _sse_event(line)[0]


def _chat(self, messages, tools=None):
    if not self.config.has_api_key:
        raise APIError(SETUP_TEXT)
    timeout = _bounded_timeout(getattr(self.config, "timeout", 60))
    deadline = time.monotonic() + min(300.0, timeout * 2 + 15)
    with self._open(self._request(messages, tools=tools), deadline=deadline) as response:
        raw = _read_bounded(response, _MAX_RESPONSE_BYTES, deadline)
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except ValueError:
        raise APIError("API returned invalid JSON: " + _redact(raw[:200].decode("utf-8", "replace")))
    if not isinstance(data, dict):
        raise APIError("API returned an unexpected response")
    if data.get("error"):
        raise APIError("API error: " + _redact(str(data["error"]))[:300])
    try:
        message = data["choices"][0]["message"]
    except (KeyError, IndexError, TypeError):
        raise APIError("API response had no choices: " + _redact(str(data))[:300])
    content = _content_text(message.get("content")).strip()
    usage = data.get("usage") or {}
    try:
        UsageStore().record(getattr(self.config, "provider", ""), self.config.model, usage)
    except Exception:
        pass  # usage bookkeeping must never lose or delay the answer
    return ChatResult(
        content=content, usage=usage, model=data.get("model", self.config.model),
        raw=data, tool_calls=message.get("tool_calls") or [], message=message,
    )


APIClient.chat = _chat


def _stream_chat(self, messages, tools=None):
    """Idle + total deadlines, break on [DONE] even if the socket stays
    open, surface error payloads, and fail fast on an empty stream
    instead of silently returning nothing after a long wait."""
    if not self.config.has_api_key:
        raise APIError(SETUP_TEXT)
    timeout = _bounded_timeout(getattr(self.config, "timeout", 60))
    idle = min(timeout, _STREAM_IDLE_CAP)
    started = time.monotonic()
    total_deadline = started + min(_STREAM_TOTAL_CAP, max(300.0, timeout * 5))
    idle_deadline = started + idle
    request = self._request(messages, tools=tools, stream=True)
    try:
        request.add_header("Accept", "text/event-stream")
    except Exception:
        pass
    saw_piece = False
    with self._open(request, deadline=idle_deadline, timeout_cap=idle) as response:
        readline = getattr(response, "readline", None)
        lines = iter(readline, b"") if callable(readline) else iter(response)
        while True:
            now = time.monotonic()
            if now > idle_deadline:
                raise APIError(f"Stream timed out: no data for {int(idle)}s")
            if now > total_deadline:
                raise APIError("Stream timed out: total time limit reached")
            _set_socket_timeout(response, min(idle_deadline, total_deadline) - now)
            try:
                line = next(lines)
            except StopIteration:
                break
            except (TimeoutError, OSError) as error:
                raise APIError("Stream timed out: " + _redact(str(error))[:200])
            if not line:
                break
            if len(line) > 1048576:
                raise APIError("Stream sent an unexpectedly large event")
            idle_deadline = time.monotonic() + idle
            piece, done, error = _sse_event(line)
            if error:
                raise APIError("API stream error: " + error)
            if done:
                break
            if piece:
                saw_piece = True
                yield piece
    if not saw_piece:
        raise APIError("API stream returned no content")


APIClient.stream_chat = _stream_chat


def _ping(self):
    timeout = _bounded_timeout(getattr(self.config, "timeout", 60), cap=15)
    deadline = time.monotonic() + timeout
    request = urllib.request.Request(self.config.models_url, headers=self._headers())
    with self._open(request, deadline=deadline, timeout_cap=15) as response:
        data = json.loads(_read_bounded(response, 1048576, deadline).decode("utf-8", "replace"))
    return f"Connected. {len(data.get('data', [])) if isinstance(data, dict) else 0} models available."


APIClient.ping = _ping
