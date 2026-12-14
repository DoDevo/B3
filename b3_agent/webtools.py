"""Optional web, vision, image and voice tools for B3 (stdlib only).

Everything here is opt-in and degrades gracefully:

* ``web_fetch`` works with no configuration, with strict size, time and
  address checks so a model-supplied URL cannot reach the local network.
* ``web_search`` needs a search endpoint the user configures
  (``B3_SEARCH_ENDPOINT`` / ``B3_SEARCH_API_KEY``); without one it reports
  itself unavailable instead of guessing a provider.
* Vision, image generation, text-to-speech and transcription talk to the
  same OpenAI-compatible base URL B3 already uses for chat
  (``B3_BASE_URL`` / ``B3_API_KEY``, or the ``OPENAI_*`` spellings). If the
  provider does not offer those routes, the helpers return a plain error
  dict rather than raising into the agent loop.

All public helpers return dicts: ``{"ok": True, ...}`` on success and
``{"ok": False, "error": "..."}`` (plus ``"unavailable": True`` when the
feature is simply not configured) on failure.
"""

import base64
import ipaddress
import json
import mimetypes
import os
import re
# Adapted from Hermes (NousResearch/hermes-agent), renamed for B3; MIT, see LICENSE.
import socket
import threading
import urllib.error
import urllib.parse
import urllib.request
import uuid
from html.parser import HTMLParser
from pathlib import Path

USER_AGENT = "B3-webtools/1.0 (+https://github.com/DoDevo/B3)"
DEFAULT_TIMEOUT = 20
DNS_TIMEOUT = 5  # urlopen timeout does not bound getaddrinfo (Hermes); bound DNS so macOS cannot hang
MAX_TIMEOUT = 120
DEFAULT_MAX_BYTES = 512_000
MAX_MAX_BYTES = 4_000_000
DEFAULT_MAX_CHARS = 20_000
MAX_IMAGE_BYTES = 10_000_000
MAX_AUDIO_BYTES = 25_000_000
MAX_TTS_CHARS = 4_000

_SKIP_TAGS = {"script", "style", "noscript", "svg", "iframe", "template"}
_BLOCK_TAGS = {
    "address", "article", "aside", "blockquote", "br", "dd", "div", "dl",
    "dt", "fieldset", "figcaption", "figure", "footer", "form", "h1",
    "h2", "h3", "h4", "h5", "h6", "header", "hr", "li", "main", "nav",
    "ol", "p", "pre", "section", "table", "tr", "ul",
}


def _clamp(value, low, high, default):
    try:
        value = type(default)(value)
    except (TypeError, ValueError):
        return default
    return max(low, min(high, value))


def _env(env, *names):
    source = os.environ if env is None else env
    for name in names:
        value = str(source.get(name) or "").strip()
        if value:
            return value
    return ""


def _fail(error, unavailable=False, **extra):
    result = {"ok": False, "error": str(error)}
    if unavailable:
        result["unavailable"] = True
    result.update(extra)
    return result


# ---------------------------------------------------------------------------
# HTML to text
# ---------------------------------------------------------------------------

class _TextExtractor(HTMLParser):
    """Collect readable text, the page title and link targets."""

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts = []
        self.title_parts = []
        self._skip_depth = 0
        self._in_title = False
        self._href = ""

    def handle_starttag(self, tag, attrs):
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if self._skip_depth:
            return
        if tag == "title":
            self._in_title = True
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")
        elif tag == "a":
            self._href = dict(attrs).get("href") or ""
        elif tag == "img":
            alt = (dict(attrs).get("alt") or "").strip()
            if alt:
                self.parts.append("[image: %s] " % alt)
        elif tag in ("td", "th"):
            self.parts.append(" | ")

    def handle_endtag(self, tag):
        tag = tag.lower()
        if tag in _SKIP_TAGS:
            self._skip_depth = max(0, self._skip_depth - 1)
            return
        if self._skip_depth:
            return
        if tag == "title":
            self._in_title = False
        elif tag == "a":
            href, self._href = self._href, ""
            if href.startswith(("http://", "https://")):
                self.parts.append(" (%s) " % href)
        elif tag in _BLOCK_TAGS:
            self.parts.append("\n")

    def handle_data(self, data):
        if self._skip_depth:
            return
        if self._in_title:
            self.title_parts.append(data)
        elif data.strip():
            self.parts.append(data)

    @property
    def title(self):
        return " ".join("".join(self.title_parts).split())

    def text(self):
        raw = "".join(self.parts)
        lines = []
        for line in raw.splitlines():
            line = re.sub(r"[ \t]+", " ", line).strip(" |")
            if line:
                lines.append(line)
        return "\n".join(lines)


def html_to_text(html):
    """Return ``(title, text)`` for an HTML string; never raises."""
    parser = _TextExtractor()
    try:
        parser.feed(html or "")
        parser.close()
    except Exception:
        pass
    return parser.title, parser.text()


# ---------------------------------------------------------------------------
# URL safety and bounded HTTP
# ---------------------------------------------------------------------------

def _resolve_bounded(host):
    # Daemon thread + join timeout: a stuck macOS resolver cannot hang caller/tests.
    box = {}
    def run():
        try:
            box["infos"] = socket.getaddrinfo(host, None)
        except BaseException as exc:  # surfaced below as OSError path
            box["error"] = exc
    worker = threading.Thread(target=run, daemon=True, name="b3-dns")
    worker.start()
    worker.join(DNS_TIMEOUT)
    if worker.is_alive():
        raise TimeoutError(f"DNS resolution timed out for {host}")
    if "error" in box:
        raise box["error"]
    return box.get("infos") or []


def _address_is_public(host):
    """True when every address ``host`` resolves to is a public one."""
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        literal = None
    if literal is not None:
        return literal.is_global
    lowered = host.lower().rstrip(".")
    if lowered in ("localhost",) or lowered.endswith((".localhost", ".local", ".internal", ".example", ".invalid", ".test")):
        return False
    try:
        infos = _resolve_bounded(host)
    except OSError:
        return False
    if not infos:
        return False
    for info in infos:
        try:
            address = ipaddress.ip_address(info[4][0])
        except ValueError:
            return False
        if not address.is_global:
            return False
    return True


def validate_url(url, allow_private=False):
    """Return an error string, or ``""`` when ``url`` may be fetched."""
    try:
        parts = urllib.parse.urlsplit(str(url or "").strip())
    except ValueError:
        return "That URL could not be parsed."
    if parts.scheme not in ("http", "https"):
        return "Only http:// and https:// URLs can be fetched."
    if not parts.hostname:
        return "That URL has no host name."
    if parts.username or parts.password:
        return "URLs with embedded credentials are not fetched."
    if not allow_private and not _address_is_public(parts.hostname):
        return "That URL points at a local or private address, so it was not fetched."
    return ""


class _CheckedRedirects(urllib.request.HTTPRedirectHandler):
    """Re-check every redirect hop with the same rules as the first URL."""

    def __init__(self, allow_private=False):
        self.allow_private = allow_private

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        problem = validate_url(newurl, allow_private=self.allow_private)
        if problem:
            raise urllib.error.URLError(problem)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(request, timeout, opener=None, allow_private=False):
    if opener is not None:
        return opener(request, timeout=timeout)
    built = urllib.request.build_opener(_CheckedRedirects(allow_private))
    return built.open(request, timeout=timeout)


def _header(response, name):
    headers = getattr(response, "headers", None) or {}
    try:
        return headers.get(name) or ""
    except AttributeError:
        return ""


def _read_bounded(response, max_bytes):
    data = response.read(max_bytes + 1) or b""
    truncated = len(data) > max_bytes
    return data[:max_bytes], truncated


def _decode(data, response):
    charset = ""
    headers = getattr(response, "headers", None)
    get_param = getattr(headers, "get_param", None)
    if callable(get_param):
        charset = get_param("charset") or ""
    if not charset:
        match = re.search(r"charset=([\w.-]+)", _header(response, "Content-Type"), re.I)
        charset = match.group(1) if match else "utf-8"
    try:
        return data.decode(charset, errors="replace")
    except (LookupError, UnicodeError):
        return data.decode("utf-8", errors="replace")


def _http_error(exc):
    detail = ""
    try:
        body, _ = _read_bounded(exc, 2_000)
        detail = body.decode("utf-8", errors="replace").strip()
    except Exception:
        pass
    message = "HTTP %s" % getattr(exc, "code", "error")
    if detail:
        message += ": " + detail[:500]
    return _fail(message, status=getattr(exc, "code", None))


# ---------------------------------------------------------------------------
# Web fetch and search
# ---------------------------------------------------------------------------

def web_fetch(url, max_bytes=DEFAULT_MAX_BYTES, max_chars=DEFAULT_MAX_CHARS,
              timeout=DEFAULT_TIMEOUT, allow_private=False, opener=None):
    """Fetch one public page and return its readable text.

    Downloads are capped by ``max_bytes`` and the returned text by
    ``max_chars``; ``truncated`` says whether either cap was hit.
    """
    url = str(url or "").strip()
    problem = validate_url(url, allow_private=allow_private)
    if problem:
        return _fail(problem, url=url)
    max_bytes = _clamp(max_bytes, 1_024, MAX_MAX_BYTES, DEFAULT_MAX_BYTES)
    max_chars = _clamp(max_chars, 200, 200_000, DEFAULT_MAX_CHARS)
    timeout = _clamp(timeout, 1, MAX_TIMEOUT, DEFAULT_TIMEOUT)
    request = urllib.request.Request(url, headers={
        "User-Agent": USER_AGENT,
        "Accept": "text/html, text/plain, application/json;q=0.9, */*;q=0.5",
    })
    try:
        with _open(request, timeout, opener, allow_private) as response:
            final_url = response.geturl() if hasattr(response, "geturl") else url
            problem = validate_url(final_url, allow_private=allow_private)
            if problem:
                return _fail(problem, url=url)
            content_type = (_header(response, "Content-Type") or "").split(";")[0].strip().lower()
            data, truncated = _read_bounded(response, max_bytes)
            status = getattr(response, "status", 200)
            body = _decode(data, response)
    except urllib.error.HTTPError as exc:
        return _http_error(exc)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return _fail("Could not fetch that page: %s" % exc, url=url)
    title = ""
    looks_html = "html" in content_type or body.lstrip()[:1] == "<"
    if looks_html:
        title, text = html_to_text(body)
    elif content_type.startswith("text/") or "json" in content_type or not content_type:
        text = body.strip()
    else:
        return _fail("That page is %s, not readable text." % content_type,
                     url=url, content_type=content_type)
    if len(text) > max_chars:
        text = text[:max_chars].rstrip() + "\n... [truncated]"
        truncated = True
    return {
        "ok": True, "url": url, "final_url": final_url, "status": status,
        "content_type": content_type, "title": title, "text": text,
        "truncated": truncated, "bytes_read": len(data),
    }


def _search_rows(payload):
    """Normalise the many shapes search APIs return into one row list."""
    if isinstance(payload, list):
        rows = payload
    elif isinstance(payload, dict):
        rows = []
        for key in ("results", "items", "data", "web", "organic", "hits"):
            value = payload.get(key)
            if isinstance(value, list):
                rows = value
                break
            if isinstance(value, dict):
                nested = _search_rows(value)
                if nested:
                    rows = nested
                    break
    else:
        rows = []
    cleaned = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        url = str(row.get("url") or row.get("link") or row.get("href") or "").strip()
        if not url or url in seen:
            continue
        seen.add(url)
        cleaned.append({
            "title": str(row.get("title") or row.get("name") or url).strip(),
            "url": url,
            "snippet": str(row.get("snippet") or row.get("description")
                           or row.get("content") or "").strip(),
        })
    return cleaned


def web_search(query, limit=5, endpoint=None, api_key=None, timeout=DEFAULT_TIMEOUT,
               opener=None, env=None):
    """Search through a user-configured endpoint.

    Set ``B3_SEARCH_ENDPOINT`` (aliases ``B3_WEB_SEARCH_ENDPOINT``) and,
    when the provider needs one, ``B3_SEARCH_API_KEY``. An endpoint
    containing ``{query}`` is called with GET; any other endpoint receives
    a JSON POST of ``{"query": ..., "limit": ..., "count": ...}``.
    Without an endpoint this returns ``unavailable`` rather than failing.
    """
    query = str(query or "").strip()
    if not query:
        return _fail("A search query is required.")
    endpoint = (endpoint or _env(env, "B3_SEARCH_ENDPOINT", "B3_WEB_SEARCH_ENDPOINT")).strip()
    if not endpoint:
        return _fail(
            "Web search is not configured. Set B3_SEARCH_ENDPOINT "
            "(and B3_SEARCH_API_KEY if your provider needs a key).",
            unavailable=True)
    api_key = (api_key or _env(env, "B3_SEARCH_API_KEY", "B3_WEB_SEARCH_API_KEY")).strip()
    limit = _clamp(limit, 1, 10, 5)
    timeout = _clamp(timeout, 1, MAX_TIMEOUT, DEFAULT_TIMEOUT)
    headers = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
        headers["X-Api-Key"] = api_key
    if "{query}" in endpoint:
        target = endpoint.replace("{query}", urllib.parse.quote_plus(query))
        target = target.replace("{limit}", str(limit))
        request = urllib.request.Request(target, headers=headers)
    else:
        payload = json.dumps({"query": query, "limit": limit, "count": limit}).encode("utf-8")
        headers["Content-Type"] = "application/json"
        request = urllib.request.Request(endpoint, data=payload, headers=headers, method="POST")
    try:
        with _open(request, timeout, opener) as response:
            data, _ = _read_bounded(response, DEFAULT_MAX_BYTES)
            payload = json.loads(_decode(data, response))
    except urllib.error.HTTPError as exc:
        return _http_error(exc)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return _fail("Search request failed: %s" % exc)
    except ValueError:
        return _fail("The search endpoint did not return JSON.")
    results = _search_rows(payload)[:limit]
    for index, row in enumerate(results, 1):
        row["position"] = index
    return {"ok": True, "query": query, "results": results, "count": len(results)}


# ---------------------------------------------------------------------------
# OpenAI-compatible media helpers (vision, image, voice)
# ---------------------------------------------------------------------------

def _api_settings(env=None, base_url=None, api_key=None):
    base = (base_url or _env(env, "B3_BASE_URL", "OPENAI_BASE_URL")).strip().rstrip("/")
    if base.endswith("/chat/completions"):
        base = base[: -len("/chat/completions")]
    key = (api_key or _env(env, "B3_API_KEY", "OPENAI_API_KEY")).strip()
    return base, key


def _api_unavailable(env=None, base_url=None, api_key=None):
    base, key = _api_settings(env, base_url, api_key)
    if base and key:
        return None
    return _fail(
        "This tool needs B3_BASE_URL and B3_API_KEY (the same settings "
        "B3 uses for chat); one of them is missing.", unavailable=True)


def _api_request(path, env=None, base_url=None, api_key=None, payload=None,
                 body=None, content_type="application/json"):
    base, key = _api_settings(env, base_url, api_key)
    data = body if body is not None else json.dumps(payload or {}).encode("utf-8")
    return urllib.request.Request(base + path, data=data, method="POST", headers={
        "Authorization": "Bearer " + key,
        "Content-Type": content_type,
        "User-Agent": USER_AGENT,
    })


def _api_json(path, payload, timeout=DEFAULT_TIMEOUT, opener=None, env=None,
              base_url=None, api_key=None):
    missing = _api_unavailable(env, base_url, api_key)
    if missing:
        return missing
    timeout = _clamp(timeout, 1, MAX_TIMEOUT, DEFAULT_TIMEOUT)
    request = _api_request(path, env, base_url, api_key, payload=payload)
    try:
        with _open(request, timeout, opener) as response:
            data, _ = _read_bounded(response, MAX_MAX_BYTES)
            return {"ok": True, "data": json.loads(_decode(data, response))}
    except urllib.error.HTTPError as exc:
        return _http_error(exc)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return _fail("Request to the configured API failed: %s" % exc)
    except ValueError:
        return _fail("The configured API did not return JSON.")


def _image_reference(image):
    """Turn a URL, data URL or local path into an image_url value."""
    image = str(image or "").strip()
    if not image:
        return "", "An image URL or file path is required."
    if image.startswith(("http://", "https://", "data:image/")):
        return image, ""
    path = Path(image).expanduser()
    if not path.is_file():
        return "", "Image file not found: %s" % image
    if path.stat().st_size > MAX_IMAGE_BYTES:
        return "", "That image is larger than %d bytes." % MAX_IMAGE_BYTES
    mime = mimetypes.guess_type(path.name)[0] or "image/png"
    if not mime.startswith("image/"):
        return "", "That file does not look like an image (%s)." % mime
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return "data:%s;base64,%s" % (mime, encoded), ""


def vision_describe(image, prompt="Describe this image in detail.", model=None,
                    timeout=60, opener=None, env=None, base_url=None, api_key=None):
    """Ask the configured chat model about an image (URL, data URL or path).

    Model: ``model`` argument, else ``B3_VISION_MODEL``, else ``B3_MODEL``.
    """
    reference, problem = _image_reference(image)
    if problem:
        return _fail(problem)
    model = (model or _env(env, "B3_VISION_MODEL", "B3_MODEL", "OPENAI_MODEL")).strip()
    if not model:
        return _fail("No vision model is configured. Set B3_VISION_MODEL or B3_MODEL.",
                     unavailable=True)
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": str(prompt or "Describe this image.")},
            {"type": "image_url", "image_url": {"url": reference}},
        ]}],
    }
    result = _api_json("/chat/completions", payload, timeout, opener, env, base_url, api_key)
    if not result.get("ok"):
        return result
    try:
        content = result["data"]["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return _fail("The API reply did not contain a description.")
    if isinstance(content, list):
        content = "".join(str(part.get("text") or "") for part in content
                          if isinstance(part, dict))
    return {"ok": True, "model": model, "description": str(content).strip()}


def image_generate(prompt, model=None, size="1024x1024", timeout=90, opener=None,
                   env=None, base_url=None, api_key=None, include_b64=False):
    """Generate one image via ``/images/generations`` on the configured API.

    Model: ``model`` argument, else ``B3_IMAGE_MODEL``, else ``gpt-image-1``.
    Base64 payloads are only returned when ``include_b64`` is true, so tool
    results stay small enough for a chat context.
    """
    prompt = str(prompt or "").strip()
    if not prompt:
        return _fail("An image prompt is required.")
    model = (model or _env(env, "B3_IMAGE_MODEL") or "gpt-image-1").strip()
    payload = {"model": model, "prompt": prompt, "n": 1, "size": str(size)}
    result = _api_json("/images/generations", payload, timeout, opener, env, base_url, api_key)
    if not result.get("ok"):
        return result
    images = []
    for item in (result["data"].get("data") or []):
        if not isinstance(item, dict):
            continue
        entry = {"url": item.get("url") or "",
                 "revised_prompt": item.get("revised_prompt") or "",
                 "has_b64": bool(item.get("b64_json"))}
        if include_b64 and item.get("b64_json"):
            entry["b64_json"] = item["b64_json"]
        images.append(entry)
    if not images:
        return _fail("The API reply did not contain an image.")
    return {"ok": True, "model": model, "images": images}


def text_to_speech(text, output_path=None, model=None, voice="alloy",
                   audio_format="mp3", timeout=60, opener=None, env=None,
                   base_url=None, api_key=None):
    """Synthesise speech via ``/audio/speech``.

    Writes to ``output_path`` when given (creating parent folders) and
    returns the path; otherwise returns the audio as ``audio_bytes``.
    Model: ``model`` argument, else ``B3_TTS_MODEL``, else ``tts-1``.
    """
    text = str(text or "").strip()
    if not text:
        return _fail("Text to speak is required.")
    if len(text) > MAX_TTS_CHARS:
        return _fail("Text is longer than %d characters; split it first." % MAX_TTS_CHARS)
    missing = _api_unavailable(env, base_url, api_key)
    if missing:
        return missing
    model = (model or _env(env, "B3_TTS_MODEL") or "tts-1").strip()
    payload = {"model": model, "voice": str(voice or "alloy"),
               "input": text, "response_format": str(audio_format or "mp3")}
    timeout = _clamp(timeout, 1, MAX_TIMEOUT, 60)
    request = _api_request("/audio/speech", env, base_url, api_key, payload=payload)
    try:
        with _open(request, timeout, opener) as response:
            audio, truncated = _read_bounded(response, MAX_AUDIO_BYTES)
    except urllib.error.HTTPError as exc:
        return _http_error(exc)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return _fail("Speech request failed: %s" % exc)
    if truncated:
        return _fail("The audio reply was larger than %d bytes." % MAX_AUDIO_BYTES)
    if not audio:
        return _fail("The API returned no audio.")
    result = {"ok": True, "model": model, "voice": payload["voice"],
              "format": payload["response_format"], "bytes": len(audio)}
    if output_path:
        path = Path(output_path).expanduser()
        try:
            if str(path.parent) not in ("", "."):
                path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(audio)
        except OSError as exc:
            return _fail("Could not write audio file: %s" % exc)
        result["path"] = str(path)
    else:
        result["audio_bytes"] = audio
    return result


def _multipart(fields, file_field, filename, file_bytes, file_type):
    boundary = "b3-" + uuid.uuid4().hex
    chunks = []
    for name, value in fields.items():
        chunks.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"\r\n\r\n%s\r\n"
                       % (boundary, name, value)).encode("utf-8"))
    chunks.append(("--%s\r\nContent-Disposition: form-data; name=\"%s\"; "
                   "filename=\"%s\"\r\nContent-Type: %s\r\n\r\n"
                   % (boundary, file_field, filename, file_type)).encode("utf-8"))
    chunks.append(file_bytes)
    chunks.append(("\r\n--%s--\r\n" % boundary).encode("utf-8"))
    return b"".join(chunks), "multipart/form-data; boundary=" + boundary


def transcribe_audio(audio, filename=None, model=None, language=None, timeout=90,
                     opener=None, env=None, base_url=None, api_key=None):
    """Transcribe an audio file path (or raw bytes) via ``/audio/transcriptions``.

    Model: ``model`` argument, else ``B3_STT_MODEL``, else ``whisper-1``.
    """
    if isinstance(audio, (bytes, bytearray)):
        data = bytes(audio)
        filename = filename or "audio.mp3"
    else:
        path = Path(str(audio or "")).expanduser()
        if not path.is_file():
            return _fail("Audio file not found: %s" % audio)
        if path.stat().st_size > MAX_AUDIO_BYTES:
            return _fail("That audio file is larger than %d bytes." % MAX_AUDIO_BYTES)
        data = path.read_bytes()
        filename = filename or path.name
    if not data:
        return _fail("That audio is empty.")
    missing = _api_unavailable(env, base_url, api_key)
    if missing:
        return missing
    model = (model or _env(env, "B3_STT_MODEL") or "whisper-1").strip()
    fields = {"model": model}
    if language:
        fields["language"] = str(language)
    mime = mimetypes.guess_type(filename)[0] or "application/octet-stream"
    body, content_type = _multipart(fields, "file", filename, data, mime)
    timeout = _clamp(timeout, 1, MAX_TIMEOUT, 90)
    request = _api_request("/audio/transcriptions", env, base_url, api_key,
                           body=body, content_type=content_type)
    try:
        with _open(request, timeout, opener) as response:
            raw, _ = _read_bounded(response, DEFAULT_MAX_BYTES)
            payload = json.loads(_decode(raw, response))
    except urllib.error.HTTPError as exc:
        return _http_error(exc)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return _fail("Transcription request failed: %s" % exc)
    except ValueError:
        return _fail("The configured API did not return JSON.")
    text = str(payload.get("text") or "").strip() if isinstance(payload, dict) else ""
    if not text:
        return _fail("The API reply did not contain a transcript.")
    return {"ok": True, "model": model, "text": text}


# ---------------------------------------------------------------------------
# Toolset description for the agent / settings layers
# ---------------------------------------------------------------------------

TOOLSETS = {
    "web": ["web_fetch", "web_search"],
    "vision": ["vision_describe", "image_generate"],
    "voice": ["text_to_speech", "transcribe_audio"],
}


def availability(env=None):
    """Which of these tools can actually run with the current settings."""
    base, key = _api_settings(env)
    api_ready = bool(base and key)
    return {
        "web_fetch": True,
        "web_search": bool(_env(env, "B3_SEARCH_ENDPOINT", "B3_WEB_SEARCH_ENDPOINT")),
        "vision_describe": api_ready,
        "image_generate": api_ready,
        "text_to_speech": api_ready,
        "transcribe_audio": api_ready,
    }


def _spec(name, description, properties, required):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties,
                       "required": required},
    }}


def openai_tools(env=None, include_unavailable=False):
    """Function-calling schemas, hiding tools that are not configured."""
    specs = [
        _spec("web_fetch", "Fetch a public web page and return its readable text.",
              {"url": {"type": "string"},
               "max_chars": {"type": "integer", "minimum": 200, "maximum": 200000}},
              ["url"]),
        _spec("web_search", "Search the web through the configured search endpoint.",
              {"query": {"type": "string"},
               "limit": {"type": "integer", "minimum": 1, "maximum": 10}},
              ["query"]),
        _spec("vision_describe", "Describe an image given by URL or local file path.",
              {"image": {"type": "string"}, "prompt": {"type": "string"}},
              ["image"]),
        _spec("image_generate", "Generate an image from a text prompt.",
              {"prompt": {"type": "string"}, "size": {"type": "string"}},
              ["prompt"]),
        _spec("text_to_speech", "Turn text into a speech audio file.",
              {"text": {"type": "string"}, "output_path": {"type": "string"},
               "voice": {"type": "string"}},
              ["text", "output_path"]),
        _spec("transcribe_audio", "Transcribe a local audio file to text.",
              {"audio": {"type": "string"}, "language": {"type": "string"}},
              ["audio"]),
    ]
    if include_unavailable:
        return specs
    ready = availability(env)
    return [spec for spec in specs if ready.get(spec["function"]["name"], False)]


_HANDLERS = {
    "web_fetch": lambda args, env: web_fetch(
        args.get("url"), max_chars=args.get("max_chars", DEFAULT_MAX_CHARS)),
    "web_search": lambda args, env: web_search(
        args.get("query"), limit=args.get("limit", 5), env=env),
    "vision_describe": lambda args, env: vision_describe(
        args.get("image"), prompt=args.get("prompt") or "Describe this image in detail.",
        env=env),
    "image_generate": lambda args, env: image_generate(
        args.get("prompt"), size=args.get("size") or "1024x1024", env=env),
    "text_to_speech": lambda args, env: text_to_speech(
        args.get("text"), output_path=args.get("output_path"),
        voice=args.get("voice") or "alloy", env=env),
    "transcribe_audio": lambda args, env: transcribe_audio(
        args.get("audio"), language=args.get("language"), env=env),
}


def call_tool(name, arguments=None, env=None):
    """Dispatch one tool call by name; unknown names return an error dict."""
    handler = _HANDLERS.get(str(name or ""))
    if handler is None:
        return _fail("Unknown web tool: %s" % name)
    try:
        return handler(dict(arguments or {}), env)
    except Exception as exc:  # a tool must never crash the agent loop
        return _fail("Tool %s failed: %s" % (name, exc))


# ---------------------------------------------------------------------------
# Additional tools: batch extraction, links, image editing, video
# ---------------------------------------------------------------------------

class _LinkExtractor(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.hrefs = []

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "a":
            href = (dict(attrs).get("href") or "").strip()
            if href:
                self.hrefs.append(href)


def extract_links(html, base_url="", limit=100):
    """Return de-duplicated absolute http(s) links found in ``html``."""
    parser = _LinkExtractor()
    try:
        parser.feed(html or "")
        parser.close()
    except Exception:
        pass
    links = []
    seen = set()
    for href in parser.hrefs:
        absolute = urllib.parse.urljoin(base_url, href).split("#")[0]
        if absolute.startswith(("http://", "https://")) and absolute not in seen:
            seen.add(absolute)
            links.append(absolute)
            if len(links) >= _clamp(limit, 1, 500, 100):
                break
    return links


def web_extract(urls, max_chars=DEFAULT_MAX_CHARS, timeout=DEFAULT_TIMEOUT,
                allow_private=False, opener=None):
    """Fetch up to five pages in one call (the batch form of web_fetch)."""
    if isinstance(urls, str):
        urls = [urls]
    wanted = [str(url).strip() for url in (urls or []) if str(url).strip()][:5]
    if not wanted:
        return _fail("At least one URL is required.")
    results = [web_fetch(url, max_chars=max_chars, timeout=timeout,
                         allow_private=allow_private, opener=opener)
               for url in wanted]
    return {"ok": any(row.get("ok") for row in results), "results": results,
            "count": len(results),
            "succeeded": sum(1 for row in results if row.get("ok"))}


def _image_items(payload, include_b64=False):
    images = []
    for item in ((payload or {}).get("data") or []):
        if not isinstance(item, dict):
            continue
        entry = {"url": item.get("url") or "",
                 "revised_prompt": item.get("revised_prompt") or "",
                 "has_b64": bool(item.get("b64_json"))}
        if include_b64 and item.get("b64_json"):
            entry["b64_json"] = item["b64_json"]
        images.append(entry)
    return images


def image_edit(image, prompt, model=None, size="1024x1024", timeout=90,
               opener=None, env=None, base_url=None, api_key=None,
               include_b64=False):
    """Edit a local image file (or raw bytes) via ``/images/edits``."""
    prompt = str(prompt or "").strip()
    if not prompt:
        return _fail("An edit prompt is required.")
    if isinstance(image, (bytes, bytearray)):
        data, filename = bytes(image), "image.png"
    else:
        path = Path(str(image or "")).expanduser()
        if not path.is_file():
            return _fail("Image file not found: %s" % image)
        if path.stat().st_size > MAX_IMAGE_BYTES:
            return _fail("That image is larger than %d bytes." % MAX_IMAGE_BYTES)
        data, filename = path.read_bytes(), path.name
    if not data:
        return _fail("That image is empty.")
    missing = _api_unavailable(env, base_url, api_key)
    if missing:
        return missing
    model = (model or _env(env, "B3_IMAGE_MODEL") or "gpt-image-1").strip()
    mime = mimetypes.guess_type(filename)[0] or "image/png"
    body, content_type = _multipart(
        {"model": model, "prompt": prompt, "size": str(size)},
        "image", filename, data, mime)
    timeout = _clamp(timeout, 1, MAX_TIMEOUT, 90)
    request = _api_request("/images/edits", env, base_url, api_key,
                           body=body, content_type=content_type)
    try:
        with _open(request, timeout, opener) as response:
            raw, _ = _read_bounded(response, MAX_MAX_BYTES)
            payload = json.loads(_decode(raw, response))
    except urllib.error.HTTPError as exc:
        return _http_error(exc)
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        return _fail("Image edit request failed: %s" % exc)
    except ValueError:
        return _fail("The configured API did not return JSON.")
    images = _image_items(payload, include_b64)
    if not images:
        return _fail("The API reply did not contain an image.")
    return {"ok": True, "model": model, "images": images}


def video_describe(video, prompt="Describe this video.", model=None, timeout=90,
                   opener=None, env=None, base_url=None, api_key=None):
    """Ask a video-capable model about a video URL or local video file.

    Provider support varies; when the configured API rejects video input
    the error is returned as a plain dict. Model: ``B3_VIDEO_MODEL``, else
    ``B3_VISION_MODEL``, else ``B3_MODEL``.
    """
    video = str(video or "").strip()
    if video.startswith(("http://", "https://", "data:video/")):
        reference = video
    else:
        path = Path(video).expanduser()
        if not path.is_file():
            return _fail("Video file not found: %s" % video)
        if path.stat().st_size > MAX_AUDIO_BYTES:
            return _fail("That video is larger than %d bytes." % MAX_AUDIO_BYTES)
        mime = mimetypes.guess_type(path.name)[0] or "video/mp4"
        if not mime.startswith("video/"):
            return _fail("That file does not look like a video (%s)." % mime)
        reference = "data:%s;base64,%s" % (
            mime, base64.b64encode(path.read_bytes()).decode("ascii"))
    model = (model or _env(env, "B3_VIDEO_MODEL", "B3_VISION_MODEL", "B3_MODEL")).strip()
    if not model:
        return _fail("No video model is configured. Set B3_VIDEO_MODEL or B3_MODEL.",
                     unavailable=True)
    payload = {"model": model, "messages": [{"role": "user", "content": [
        {"type": "text", "text": str(prompt or "Describe this video.")},
        {"type": "video_url", "video_url": {"url": reference}},
    ]}]}
    result = _api_json("/chat/completions", payload, timeout, opener, env,
                       base_url, api_key)
    if not result.get("ok"):
        return result
    try:
        content = result["data"]["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        return _fail("The API reply did not contain a description.")
    if isinstance(content, list):
        content = "".join(str(part.get("text") or "") for part in content
                          if isinstance(part, dict))
    return {"ok": True, "model": model, "description": str(content).strip()}


# Friendly aliases matching the names other agents/settings may use.
describe_image = vision_describe
speech_to_text = transcribe_audio

# Register the additional tools alongside the originals above.
TOOLSETS["web"].append("web_extract")
TOOLSETS["vision"].extend(["image_edit", "video_describe"])
_HANDLERS.update({
    "web_extract": lambda args, env: web_extract(
        args.get("urls") or args.get("url"),
        max_chars=args.get("max_chars", DEFAULT_MAX_CHARS)),
    "image_edit": lambda args, env: image_edit(
        args.get("image"), args.get("prompt"),
        size=args.get("size") or "1024x1024", env=env),
    "video_describe": lambda args, env: video_describe(
        args.get("video"), prompt=args.get("prompt") or "Describe this video.",
        env=env),
})

_availability_core = availability
_openai_tools_core = openai_tools


def availability(env=None):
    """Availability for every tool in this module, extras included."""
    ready = _availability_core(env)
    base, key = _api_settings(env)
    ready["web_extract"] = True
    ready["image_edit"] = bool(base and key)
    ready["video_describe"] = bool(base and key)
    return ready


def openai_tools(env=None, include_unavailable=False):
    """Function-calling schemas for every tool, extras included."""
    specs = _openai_tools_core(env, include_unavailable=True)
    specs.extend([
        _spec("web_extract", "Fetch up to five public web pages as readable text.",
              {"urls": {"type": "array", "items": {"type": "string"},
                        "maxItems": 5}},
              ["urls"]),
        _spec("image_edit", "Edit a local image file from a text prompt.",
              {"image": {"type": "string"}, "prompt": {"type": "string"}},
              ["image", "prompt"]),
        _spec("video_describe", "Describe a video given by URL or local file path.",
              {"video": {"type": "string"}, "prompt": {"type": "string"}},
              ["video"]),
    ])
    if include_unavailable:
        return specs
    ready = availability(env)
    return [spec for spec in specs if ready.get(spec["function"]["name"], False)]


# --- Lane 7 parity: Hermes canonical tool names (original B3 code) ---
def vision_analyze(image_url=None, question=None, *args, **kwargs):
    """Hermes vision_analyze equivalent (wraps vision_describe)."""
    if image_url is not None:
        kwargs.setdefault("image", image_url)
    if question is not None:
        kwargs.setdefault("prompt", question)
    try:
        return vision_describe(*args, **kwargs)
    except TypeError:
        kwargs.pop("prompt", None)
        return vision_describe(*args, **kwargs)

def video_analyze(video_url=None, question=None, *args, **kwargs):
    """Hermes video_analyze equivalent (wraps video_describe)."""
    if video_url is not None:
        kwargs.setdefault("video", video_url)
    if question is not None:
        kwargs.setdefault("prompt", question)
    try:
        return video_describe(*args, **kwargs)
    except TypeError:
        kwargs.pop("prompt", None)
        return video_describe(*args, **kwargs)

def x_search(query, limit=5, **kwargs):
    """Hermes x_search equivalent: needs an X/xAI key; never fabricates results."""
    import os as _os
    if not (_os.environ.get("XAI_API_KEY") or _os.environ.get("B3_X_API_KEY")):
        return {"ok": False, "unavailable": True, "error": "x_search not configured (set XAI_API_KEY)"}
    return web_search(f"site:x.com {query}", count=limit, **kwargs)

HERMES_WEB_ALIASES = {"vision_analyze": vision_analyze, "video_analyze": video_analyze, "x_search": x_search}
try:
    for _set_name, _names in list(TOOLSETS.items()):
        if _set_name in ("vision", "video", "web"):
            for _alias in HERMES_WEB_ALIASES:
                if _alias not in _names:
                    _names.append(_alias)
except Exception:
    pass

try:
    _HANDLERS.update({
        "vision_analyze": lambda args, env: vision_analyze(args.get("image_url") or args.get("image"), args.get("question") or args.get("prompt"), env=env),
        "video_analyze": lambda args, env: video_analyze(args.get("video_url") or args.get("video"), args.get("question") or args.get("prompt"), env=env),
        "x_search": lambda args, env: x_search(args.get("query") or "", limit=args.get("limit", 5)),
    })
except Exception:
    pass

# Correct x_search to web_search's limit= parameter.
def x_search(query, limit=5, **kwargs):
    import os as _os
    if not (_os.environ.get("XAI_API_KEY") or _os.environ.get("B3_X_API_KEY")):
        return {"ok": False, "unavailable": True, "error": "x_search not configured (set XAI_API_KEY)"}
    return web_search(f"site:x.com {query}", limit=limit, **kwargs)
HERMES_WEB_ALIASES["x_search"] = x_search
try:
    _HANDLERS["x_search"] = lambda args, env: x_search(args.get("query") or "", limit=args.get("limit", 5))
except Exception:
    pass
