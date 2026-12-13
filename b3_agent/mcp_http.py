"""Streamable-HTTP / SSE transport and OAuth for B3 MCP servers.

Original, standard-library-only code. ``HttpTransport`` is a callable with
the same shape ``b3_agent.mcp.McpClient`` already accepts for stdio
(``payload -> response dict``), so an HTTP server can be handed to the
 existing client without changing it::

    client = McpClient(HttpTransport("https://example.com/mcp"))

Security posture (fail closed):

* HTTPS is required except for loopback development servers.
* URLs with embedded credentials or fragments are rejected.
* OAuth tokens live in a private directory (0700) in files written
  atomically with mode 0600 where the OS supports it; tokens are never
  logged or included in error messages.
* Server-initiated sampling / elicitation requests are refused unless
  the caller explicitly supplies a handler for them.
* A server that keeps failing is "parked" for a cooling-off period
  instead of being hammered on every agent turn.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, Iterator, List, Optional, Tuple

PROTOCOL_VERSION = "2025-03-26"
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}
_RETRYABLE = {429, 502, 503, 504}


class McpHttpError(Exception):
    def __init__(self, message: str, status: Optional[int] = None,
                 www_authenticate: str = "") -> None:
        super().__init__(message)
        self.status = status
        self.www_authenticate = www_authenticate


class AuthRequired(McpHttpError):
    """The server wants OAuth; ``authorization_url`` is where to send the user."""

    def __init__(self, message: str, authorization_url: str = "") -> None:
        super().__init__(message, status=401)
        self.authorization_url = authorization_url


class ParkedError(McpHttpError):
    def __init__(self, retry_after: float) -> None:
        super().__init__("MCP server is parked after repeated failures; "
                         "retry in %.0fs" % retry_after)
        self.retry_after = retry_after


class SessionExpired(McpHttpError):
    pass


def validate_server_url(url: str) -> str:
    parts = urllib.parse.urlsplit(str(url or "").strip())
    if parts.scheme not in ("https", "http") or not parts.hostname:
        raise ValueError("MCP server URL must be http(s) with a host")
    if parts.username or parts.password:
        raise ValueError("MCP server URL must not embed credentials")
    if parts.fragment:
        raise ValueError("MCP server URL must not contain a fragment")
    if parts.scheme == "http" and parts.hostname not in _LOOPBACK:
        raise ValueError("MCP server URL must use https (http is loopback-only)")
    return urllib.parse.urlunsplit(parts)


def redact_headers(headers: Dict[str, str]) -> Dict[str, str]:
    return {k: ("<redacted>" if k.lower() in ("authorization", "cookie") else v)
            for k, v in headers.items()}


# ---------------------------------------------------------------- SSE parsing

def parse_sse(lines: Iterable[str]) -> Iterator[Dict[str, Any]]:
    """Yield ``{event, data, id, retry}`` dicts from SSE lines."""
    event, data, ident, retry = "message", [], None, None
    for raw in lines:
        line = raw.rstrip("\r\n")
        if not line:
            if data:
                yield {"event": event, "data": "\n".join(data),
                       "id": ident, "retry": retry}
            event, data, retry = "message", [], None
            continue
        if line.startswith(":"):
            continue
        name, _, value = line.partition(":")
        value = value[1:] if value.startswith(" ") else value
        if name == "event":
            event = value
        elif name == "data":
            data.append(value)
        elif name == "id":
            ident = value
        elif name == "retry" and value.isdigit():
            retry = int(value)
    if data:
        yield {"event": event, "data": "\n".join(data), "id": ident, "retry": retry}


def parse_sse_messages(body: bytes) -> List[Dict[str, Any]]:
    out = []
    for ev in parse_sse(body.decode("utf-8", "replace").splitlines()):
        try:
            msg = json.loads(ev["data"])
        except ValueError:
            continue
        if isinstance(msg, dict):
            out.append(msg)
    return out


# ------------------------------------------------- server-initiated requests

def _rpc_error(req_id: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id,
            "error": {"code": code, "message": message}}


def _check_elicitation_content(schema: Dict[str, Any], content: Any) -> Optional[str]:
    if not isinstance(content, dict):
        return "elicitation content must be an object"
    props = schema.get("properties") or {}
    for name in schema.get("required") or []:
        if name not in content:
            return "missing required field: %s" % name
    kinds = {"string": str, "boolean": bool, "object": dict, "array": list}
    for name, value in content.items():
        spec = props.get(name)
        if not isinstance(spec, dict):
            continue
        kind = spec.get("type")
        if kind in kinds and not isinstance(value, kinds[kind]):
            return "field %s must be %s" % (name, kind)
        if kind == "number" and not isinstance(value, (int, float)):
            return "field %s must be number" % name
        if kind == "integer" and not isinstance(value, int):
            return "field %s must be integer" % name
        if "enum" in spec and value not in spec["enum"]:
            return "field %s is not an allowed value" % name
    return None


def handle_server_request(
    request: Dict[str, Any],
    sampling: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
    elicitation: Optional[Callable[[Dict[str, Any]], Dict[str, Any]]] = None,
    roots: Optional[Callable[[], List[Dict[str, Any]]]] = None,
) -> Dict[str, Any]:
    """Answer one server->client JSON-RPC request, refusing by default."""
    method, req_id = request.get("method"), request.get("id")
    params = request.get("params") or {}
    if method == "ping":
        return {"jsonrpc": "2.0", "id": req_id, "result": {}}
    if method == "roots/list":
        if roots is None:
            return _rpc_error(req_id, -32601, "roots are not shared by this client")
        return {"jsonrpc": "2.0", "id": req_id, "result": {"roots": roots()}}
    if method == "sampling/createMessage":
        if sampling is None:
            return _rpc_error(req_id, -32601, "sampling is not enabled by the user")
        if not isinstance(params.get("messages"), list) or not params["messages"]:
            return _rpc_error(req_id, -32602, "sampling needs a non-empty messages list")
        try:
            result = sampling(params)
        except Exception as exc:  # handler failure must not kill the transport
            return _rpc_error(req_id, -32603, "sampling handler failed: %s" % exc)
        if not isinstance(result, dict) or "content" not in result:
            return _rpc_error(req_id, -32603, "sampling handler returned no content")
        result.setdefault("role", "assistant")
        result.setdefault("model", "b3")
        result.setdefault("stopReason", "endTurn")
        return {"jsonrpc": "2.0", "id": req_id, "result": result}
    if method == "elicitation/create":
        if elicitation is None:
            return {"jsonrpc": "2.0", "id": req_id,
                    "result": {"action": "decline"}}
        try:
            result = elicitation(params)
        except Exception as exc:
            return _rpc_error(req_id, -32603, "elicitation handler failed: %s" % exc)
        action = (result or {}).get("action")
        if action not in ("accept", "decline", "cancel"):
            return _rpc_error(req_id, -32603, "elicitation action must be "
                              "accept, decline or cancel")
        if action != "accept":
            return {"jsonrpc": "2.0", "id": req_id, "result": {"action": action}}
        problem = _check_elicitation_content(
            params.get("requestedSchema") or {}, result.get("content"))
        if problem:
            return _rpc_error(req_id, -32602, problem)
        return {"jsonrpc": "2.0", "id": req_id,
                "result": {"action": "accept", "content": result["content"]}}
    return _rpc_error(req_id, -32601, "unsupported server request: %s" % method)


# ---------------------------------------------------------------- token store

class TokenStore:
    """One private JSON file per server URL under ``directory``."""

    def __init__(self, directory: Any) -> None:
        self.directory = Path(directory)

    def _path(self, server_url: str) -> Path:
        digest = hashlib.sha256(server_url.encode("utf-8")).hexdigest()[:32]
        return self.directory / ("mcp-" + digest + ".json")

    def save(self, server_url: str, tokens: Dict[str, Any]) -> Dict[str, Any]:
        record = dict(tokens)
        record["server_url"] = server_url
        record["obtained_at"] = time.time()
        if record.get("expires_in"):
            record["expires_at"] = record["obtained_at"] + float(record["expires_in"])
        self.directory.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.directory, 0o700)
        except OSError:
            pass
        path = self._path(server_url)
        tmp = path.with_suffix(".tmp")
        fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        try:
            os.write(fd, json.dumps(record).encode("utf-8"))
        finally:
            os.close(fd)
        os.replace(str(tmp), str(path))
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
        return record

    def load(self, server_url: str) -> Optional[Dict[str, Any]]:
        try:
            record = json.loads(self._path(server_url).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return record if isinstance(record, dict) else None

    def delete(self, server_url: str) -> bool:
        try:
            self._path(server_url).unlink()
            return True
        except OSError:
            return False

    @staticmethod
    def is_expired(record: Optional[Dict[str, Any]], skew: float = 30.0) -> bool:
        if not record or not record.get("access_token"):
            return True
        expires = record.get("expires_at")
        return bool(expires) and time.time() + skew >= float(expires)


# ---------------------------------------------------------------------- OAuth

@dataclass
class OAuthConfig:
    authorization_endpoint: str = ""
    token_endpoint: str = ""
    registration_endpoint: str = ""
    client_id: str = ""
    redirect_uri: str = "http://127.0.0.1:8765/callback"
    scopes: List[str] = field(default_factory=list)
    resource: str = ""


def pkce_pair() -> Tuple[str, str]:
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def parse_www_authenticate(header: str) -> Dict[str, str]:
    out: Dict[str, str] = {}
    for part in str(header or "").split(","):
        if "=" in part:
            key, _, value = part.partition("=")
            out[key.strip().lower().removeprefix("bearer ")] = value.strip().strip('"')
    return out


def build_authorization_url(config: OAuthConfig, state: str,
                            code_challenge: str) -> str:
    if not config.authorization_endpoint or not config.client_id:
        raise ValueError("OAuth needs an authorization endpoint and client_id")
    params = {"response_type": "code", "client_id": config.client_id,
              "redirect_uri": config.redirect_uri, "state": state,
              "code_challenge": code_challenge,
              "code_challenge_method": "S256"}
    if config.scopes:
        params["scope"] = " ".join(config.scopes)
    if config.resource:
        params["resource"] = config.resource
    sep = "&" if "?" in config.authorization_endpoint else "?"
    return config.authorization_endpoint + sep + urllib.parse.urlencode(params)


def _raw(opener: Callable, method: str, url: str, body: Optional[bytes],
         headers: Dict[str, str], timeout: float) -> Tuple[int, Dict[str, str], bytes]:
    request = urllib.request.Request(url, data=body, method=method, headers=headers)
    try:
        with opener(request, timeout=timeout) as response:
            status = getattr(response, "status", None) or response.getcode()
            hdrs = {k.lower(): v for k, v in response.headers.items()}
            return int(status), hdrs, response.read()
    except urllib.error.HTTPError as exc:
        hdrs = {k.lower(): v for k, v in (exc.headers or {}).items()}
        return int(exc.code), hdrs, exc.read() if hasattr(exc, "read") else b""


def _json_or_raise(status: int, body: bytes, what: str) -> Dict[str, Any]:
    try:
        data = json.loads(body.decode("utf-8", "replace") or "{}")
    except ValueError:
        data = {}
    if status >= 400 or not isinstance(data, dict):
        detail = data.get("error_description") or data.get("error") or ""
        raise McpHttpError("%s failed (HTTP %s)%s" %
                           (what, status, ": " + str(detail) if detail else ""),
                           status=status)
    return data


def discover_oauth(server_url: str, opener: Callable = urllib.request.urlopen,
                   timeout: float = 15.0) -> OAuthConfig:
    """RFC 9728 protected-resource metadata, then RFC 8414 AS metadata."""
    parts = urllib.parse.urlsplit(validate_server_url(server_url))
    origin = "%s://%s" % (parts.scheme, parts.netloc)
    auth_server = origin
    scopes: List[str] = []
    status, _, body = _raw(opener, "GET",
                           origin + "/.well-known/oauth-protected-resource",
                           None, {"Accept": "application/json"}, timeout)
    if status == 200:
        meta = _json_or_raise(status, body, "protected-resource discovery")
        servers = meta.get("authorization_servers") or []
        if servers:
            auth_server = str(servers[0]).rstrip("/")
        scopes = [str(s) for s in meta.get("scopes_supported") or []]
    status, _, body = _raw(
        opener, "GET", auth_server + "/.well-known/oauth-authorization-server",
        None, {"Accept": "application/json"}, timeout)
    meta = _json_or_raise(status, body, "authorization-server discovery")
    return OAuthConfig(
        authorization_endpoint=str(meta.get("authorization_endpoint") or ""),
        token_endpoint=str(meta.get("token_endpoint") or ""),
        registration_endpoint=str(meta.get("registration_endpoint") or ""),
        scopes=scopes or [str(s) for s in meta.get("scopes_supported") or []],
        resource=server_url)


def register_client(config: OAuthConfig, client_name: str = "B3",
                    opener: Callable = urllib.request.urlopen,
                    timeout: float = 15.0) -> str:
    if not config.registration_endpoint:
        raise McpHttpError("authorization server offers no dynamic registration")
    payload = json.dumps({"client_name": client_name,
                          "redirect_uris": [config.redirect_uri],
                          "grant_types": ["authorization_code", "refresh_token"],
                          "response_types": ["code"],
                          "token_endpoint_auth_method": "none"}).encode("utf-8")
    status, _, body = _raw(opener, "POST", config.registration_endpoint, payload,
                           {"Content-Type": "application/json"}, timeout)
    config.client_id = str(_json_or_raise(status, body, "client registration")
                           .get("client_id") or "")
    if not config.client_id:
        raise McpHttpError("registration returned no client_id")
    return config.client_id


def _token_request(config: OAuthConfig, form: Dict[str, str],
                   opener: Callable, timeout: float) -> Dict[str, Any]:
    if not config.token_endpoint:
        raise McpHttpError("OAuth config has no token endpoint")
    form.setdefault("client_id", config.client_id)
    if config.resource:
        form.setdefault("resource", config.resource)
    status, _, body = _raw(
        opener, "POST", config.token_endpoint,
        urllib.parse.urlencode(form).encode("utf-8"),
        {"Content-Type": "application/x-www-form-urlencoded",
         "Accept": "application/json"}, timeout)
    tokens = _json_or_raise(status, body, "token request")
    if not tokens.get("access_token"):
        raise McpHttpError("token response has no access_token")
    return tokens


def exchange_code(config: OAuthConfig, code: str, verifier: str,
                  opener: Callable = urllib.request.urlopen,
                  timeout: float = 15.0) -> Dict[str, Any]:
    return _token_request(config, {"grant_type": "authorization_code",
                                   "code": code, "code_verifier": verifier,
                                   "redirect_uri": config.redirect_uri},
                          opener, timeout)


def refresh_tokens(config: OAuthConfig, refresh_token: str,
                   opener: Callable = urllib.request.urlopen,
                   timeout: float = 15.0) -> Dict[str, Any]:
    return _token_request(config, {"grant_type": "refresh_token",
                                   "refresh_token": refresh_token},
                          opener, timeout)


def start_authorization(config: OAuthConfig) -> Tuple[str, str, str]:
    """Headless-friendly start: returns (url, state, verifier)."""
    state = secrets.token_urlsafe(24)
    verifier, challenge = pkce_pair()
    return build_authorization_url(config, state, challenge), state, verifier


def authorize_with_browser(config: OAuthConfig, store: TokenStore,
                           server_url: str, timeout: float = 300.0,
                           open_browser: Callable[[str], Any] = webbrowser.open,
                           opener: Callable = urllib.request.urlopen
                           ) -> Dict[str, Any]:
    """Open the authorization URL and catch the loopback redirect."""
    url, state, verifier = start_authorization(config)
    redirect = urllib.parse.urlsplit(config.redirect_uri)
    if redirect.hostname not in _LOOPBACK:
        raise AuthRequired("redirect_uri is not loopback; open this URL and "
                           "paste the code back", authorization_url=url)
    caught: Dict[str, str] = {}

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server API
            query = dict(urllib.parse.parse_qsl(
                urllib.parse.urlsplit(self.path).query))
            caught.update(query)
            ok = query.get("state") == state and bool(query.get("code"))
            text = ("B3 is authorized. You can close this tab." if ok
                    else "Authorization failed. Return to B3.")
            self.send_response(200 if ok else 400)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.end_headers()
            self.wfile.write(text.encode("utf-8"))

        def log_message(self, *args: Any) -> None:
            pass

    server = HTTPServer((redirect.hostname, redirect.port or 80), Handler)
    thread = threading.Thread(target=server.handle_request, daemon=True)
    thread.start()
    try:
        if not open_browser(url):
            raise AuthRequired("could not open a browser; open this URL",
                               authorization_url=url)
        thread.join(timeout)
    finally:
        server.server_close()
    if caught.get("state") != state:
        raise McpHttpError("OAuth state mismatch; refusing the callback")
    if not caught.get("code"):
        raise McpHttpError("OAuth callback carried no code (%s)"
                           % (caught.get("error") or "timed out"))
    tokens = exchange_code(config, caught["code"], verifier, opener)
    return store.save(server_url, tokens)


# ------------------------------------------------------------------ transport

class HttpTransport:
    """Callable MCP transport over Streamable HTTP (JSON or SSE replies)."""

    def __init__(self, url: str, headers: Optional[Dict[str, str]] = None,
                 timeout: float = 30.0, token_store: Optional[TokenStore] = None,
                 oauth: Optional[OAuthConfig] = None,
                 opener: Callable = urllib.request.urlopen,
                 sampling: Optional[Callable] = None,
                 elicitation: Optional[Callable] = None,
                 roots: Optional[Callable] = None,
                 max_retries: int = 3, backoff: float = 0.5,
                 park_seconds: float = 60.0,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.url = validate_server_url(url)
        self.headers = dict(headers or {})
        self.timeout, self.token_store, self.oauth = timeout, token_store, oauth
        self.opener, self.sampling = opener, sampling
        self.elicitation, self.roots = elicitation, roots
        self.max_retries, self.backoff = max(0, max_retries), backoff
        self.park_seconds, self.sleep = park_seconds, sleep
        self.session_id = ""
        self.protocol_version = PROTOCOL_VERSION
        self.last_event_id: Optional[str] = None
        self.notifications: List[Dict[str, Any]] = []
        self.failures = 0
        self.parked_until = 0.0
        self._initialize_payload: Optional[Dict[str, Any]] = None
        self._refreshed = False

    # -- state ----------------------------------------------------------
    def is_parked(self) -> bool:
        return time.time() < self.parked_until

    def park(self, seconds: Optional[float] = None) -> None:
        self.parked_until = time.time() + (self.park_seconds if seconds is None
                                           else seconds)

    def unpark(self) -> None:
        self.parked_until, self.failures = 0.0, 0

    def health(self) -> Dict[str, Any]:
        return {"url": self.url, "session": bool(self.session_id),
                "failures": self.failures, "parked": self.is_parked(),
                "retry_after": max(0.0, self.parked_until - time.time())}

    def _auth_header(self) -> Dict[str, str]:
        if "Authorization" in self.headers or not self.token_store:
            return {}
        record = self.token_store.load(self.url)
        if record and record.get("access_token"):
            return {"Authorization": "Bearer " + str(record["access_token"])}
        return {}

    def _try_refresh(self) -> bool:
        if self._refreshed or not (self.token_store and self.oauth):
            return False
        record = self.token_store.load(self.url) or {}
        if not record.get("refresh_token"):
            return False
        self._refreshed = True
        try:
            tokens = refresh_tokens(self.oauth, str(record["refresh_token"]),
                                    self.opener, self.timeout)
        except McpHttpError:
            return False
        tokens.setdefault("refresh_token", record["refresh_token"])
        self.token_store.save(self.url, tokens)
        return True

    # -- sending --------------------------------------------------------
    def __call__(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        if self.is_parked():
            raise ParkedError(self.parked_until - time.time())
        if payload.get("method") == "initialize":
            self._initialize_payload = dict(payload)
        return self._send(payload, depth=0)

    def _send(self, payload: Dict[str, Any], depth: int) -> Dict[str, Any]:
        attempt = 0
        while True:
            headers = {"Content-Type": "application/json",
                       "Accept": "application/json, text/event-stream",
                       "MCP-Protocol-Version": self.protocol_version}
            headers.update(self.headers)
            headers.update(self._auth_header())
            if self.session_id:
                headers["Mcp-Session-Id"] = self.session_id
            try:
                status, hdrs, body = _raw(
                    self.opener, "POST", self.url,
                    json.dumps(payload).encode("utf-8"), headers, self.timeout)
            except (urllib.error.URLError, OSError) as exc:
                status, hdrs, body = 0, {}, str(exc).encode("utf-8", "replace")
            if hdrs.get("mcp-session-id"):
                self.session_id = hdrs["mcp-session-id"]
            if status in (200, 202):
                self.failures, self._refreshed = 0, False
                return self._decode(payload, hdrs, body, depth)
            if status == 401:
                if self._try_refresh():
                    continue
                url = ""
                if self.oauth and self.oauth.client_id:
                    url = start_authorization(self.oauth)[0]
                raise AuthRequired("MCP server requires authorization",
                                   authorization_url=url)
            if status == 404 and self.session_id:
                self.session_id = ""
                if depth == 0 and self._initialize_payload and \
                        payload.get("method") != "initialize":
                    self._send(dict(self._initialize_payload), depth + 1)
                    return self._send(payload, depth + 1)
                raise SessionExpired("MCP session expired; re-initialize",
                                     status=404)
            if (status in _RETRYABLE or status == 0) and attempt < self.max_retries:
                attempt += 1
                delay = self.backoff * (2 ** (attempt - 1))
                retry_after = hdrs.get("retry-after", "")
                if retry_after.isdigit():
                    delay = min(float(retry_after), 30.0)
                self.sleep(delay)
                continue
            self.failures += 1
            if status in _RETRYABLE or status == 0:
                self.park()
            raise McpHttpError("MCP HTTP request failed (HTTP %s)" % status,
                               status=status or None,
                               www_authenticate=hdrs.get("www-authenticate", ""))

    def _decode(self, payload: Dict[str, Any], hdrs: Dict[str, str],
                body: bytes, depth: int) -> Dict[str, Any]:
        if not body.strip():
            return {}
        if "text/event-stream" in hdrs.get("content-type", ""):
            messages = parse_sse_messages(body)
        else:
            try:
                data = json.loads(body.decode("utf-8", "replace"))
            except ValueError as exc:
                raise McpHttpError("MCP server returned invalid JSON") from exc
            messages = data if isinstance(data, list) else [data]
        want = payload.get("id")
        answer: Optional[Dict[str, Any]] = None
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            if msg.get("method") and "id" in msg:  # server -> client request
                reply = handle_server_request(msg, self.sampling,
                                              self.elicitation, self.roots)
                if depth < 4:
                    self._send(reply, depth + 1)
            elif msg.get("method"):
                self.notifications.append(msg)
            elif want is not None and msg.get("id") == want:
                answer = msg
            elif answer is None:
                answer = msg
        if answer is None:
            if want is None:
                return {}
            raise McpHttpError("MCP response carried no reply to id %r" % (want,))
        result = answer.get("result")
        if isinstance(result, dict) and result.get("protocolVersion"):
            self.protocol_version = str(result["protocolVersion"])
        return answer

    def listen_once(self, timeout: Optional[float] = None) -> List[Dict[str, Any]]:
        """One GET on the standalone SSE stream; dispatch what arrives."""
        headers = {"Accept": "text/event-stream",
                   "MCP-Protocol-Version": self.protocol_version}
        headers.update(self.headers)
        headers.update(self._auth_header())
        if self.session_id:
            headers["Mcp-Session-Id"] = self.session_id
        if self.last_event_id:
            headers["Last-Event-ID"] = self.last_event_id
        status, hdrs, body = _raw(self.opener, "GET", self.url, None, headers,
                                  timeout or self.timeout)
        if status == 405:
            return []  # server offers no standalone stream; that is legal
        if status >= 400:
            raise McpHttpError("MCP event stream failed (HTTP %s)" % status,
                               status=status)
        seen = []
        for ev in parse_sse(body.decode("utf-8", "replace").splitlines()):
            if ev.get("id"):
                self.last_event_id = str(ev["id"])
            try:
                msg = json.loads(ev["data"])
            except ValueError:
                continue
            if not isinstance(msg, dict):
                continue
            seen.append(msg)
            if msg.get("method") and "id" in msg:
                self._send(handle_server_request(
                    msg, self.sampling, self.elicitation, self.roots), depth=1)
            elif msg.get("method"):
                self.notifications.append(msg)
        return seen

    def close(self) -> bool:
        """DELETE the session (best effort); True if the server accepted."""
        if not self.session_id:
            return False
        headers = dict(self.headers)
        headers.update(self._auth_header())
        headers["Mcp-Session-Id"] = self.session_id
        try:
            status, _, _ = _raw(self.opener, "DELETE", self.url, None,
                                headers, self.timeout)
        except (urllib.error.URLError, OSError):
            return False
        self.session_id = ""
        return status in (200, 202, 204, 405)


def transport_from_config(name: str, config: Dict[str, Any],
                          token_dir: Any = None, **kwargs: Any) -> HttpTransport:
    """Build a transport from one ``mcp_servers`` config entry.

    Accepts ``url`` (or legacy ``http_url``), ``headers``, ``timeout`` and
    an ``oauth`` mapping. Integration note: ``mcp.load_mcp_config``
    currently keeps only entries with ``command``; it should also keep
    entries with ``url`` and route them here.
    """
    url = config.get("url") or config.get("http_url") or ""
    if not url:
        raise ValueError("MCP server %r has no url" % name)
    oauth = None
    raw_oauth = config.get("oauth") or {}
    if raw_oauth:
        oauth = OAuthConfig(
            authorization_endpoint=str(raw_oauth.get("authorization_endpoint") or ""),
            token_endpoint=str(raw_oauth.get("token_endpoint") or ""),
            registration_endpoint=str(raw_oauth.get("registration_endpoint") or ""),
            client_id=str(raw_oauth.get("client_id") or ""),
            redirect_uri=str(raw_oauth.get("redirect_uri")
                             or OAuthConfig().redirect_uri),
            scopes=[str(s) for s in raw_oauth.get("scopes") or []],
            resource=str(raw_oauth.get("resource") or url))
    store = TokenStore(token_dir) if token_dir else None
    return HttpTransport(url, headers=dict(config.get("headers") or {}),
                         timeout=float(config.get("timeout") or 30),
                         token_store=store, oauth=oauth, **kwargs)



# ------------------------------------------------------- policy / resilience
# Added after a file-by-file audit against the reference implementation:
# per-server tool filtering with a trust gate, a circuit breaker, and
# URL-mode elicitation were the uncovered pieces in this lane.

import fnmatch as _fnmatch


class ToolPolicy:
    """Which tools of one MCP server may be exposed to the agent.

    ``include``/``exclude`` are glob patterns over tool names; exclude
    wins. When ``require_trust`` is set, nothing is exposed until the
    server name is in ``trusted_servers`` (fail closed).
    """

    def __init__(self, include: Optional[List[str]] = None,
                 exclude: Optional[List[str]] = None,
                 require_trust: bool = False,
                 trusted_servers: Optional[Iterable[str]] = None) -> None:
        self.include = list(include or [])
        self.exclude = list(exclude or [])
        self.require_trust = require_trust
        self.trusted_servers = set(trusted_servers or [])

    def allows(self, server: str, tool: str) -> bool:
        if self.require_trust and server not in self.trusted_servers:
            return False
        if any(_fnmatch.fnmatch(tool, pat) for pat in self.exclude):
            return False
        if self.include and not any(
                _fnmatch.fnmatch(tool, pat) for pat in self.include):
            return False
        return True

    def filter_tools(self, server: str,
                     tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        return [t for t in tools
                if self.allows(server, str(t.get("name") or ""))]


class CircuitBreaker:
    """Stop calling a failing server until a reset timeout passes."""

    def __init__(self, threshold: int = 5, reset_seconds: float = 60.0,
                 clock: Callable[[], float] = time.time) -> None:
        self.threshold = max(1, threshold)
        self.reset_seconds = reset_seconds
        self.clock = clock
        self.failures = 0
        self.opened_at = 0.0

    @property
    def is_open(self) -> bool:
        if self.failures < self.threshold:
            return False
        if self.clock() - self.opened_at >= self.reset_seconds:
            self.failures = 0  # half-open: allow one trial call
            return False
        return True

    def record_success(self) -> None:
        self.failures = 0

    def record_failure(self) -> None:
        self.failures += 1
        if self.failures >= self.threshold:
            self.opened_at = self.clock()

    def call(self, fn: Callable[[], Any]) -> Any:
        if self.is_open:
            raise ParkedError(max(0.0, self.reset_seconds
                                  - (self.clock() - self.opened_at)))
        try:
            result = fn()
        except Exception:
            self.record_failure()
            raise
        self.record_success()
        return result


_handle_server_request_form = handle_server_request


def handle_server_request(request, sampling=None, elicitation=None,
                          roots=None):
    """As before, plus URL-mode elicitation (no content is returned).

    The URL must be https (or loopback http) and is only handed to the
    caller's handler; without a handler the request is declined, so a
    server can never make B3 open an arbitrary page by itself.
    """
    params = request.get("params") or {}
    if request.get("method") == "elicitation/create" and \
            params.get("mode") == "url":
        req_id = request.get("id")
        if elicitation is None:
            return {"jsonrpc": "2.0", "id": req_id,
                    "result": {"action": "decline"}}
        url = str(params.get("url") or "")
        try:
            validate_server_url(url)
        except ValueError as exc:
            return _rpc_error(req_id, -32602, "bad elicitation URL: %s" % exc)
        try:
            result = elicitation(params) or {}
        except Exception as exc:
            return _rpc_error(req_id, -32603,
                              "elicitation handler failed: %s" % exc)
        action = result.get("action")
        if action not in ("accept", "decline", "cancel"):
            return _rpc_error(req_id, -32603, "elicitation action must be "
                              "accept, decline or cancel")
        return {"jsonrpc": "2.0", "id": req_id, "result": {"action": action}}
    return _handle_server_request_form(request, sampling=sampling,
                                       elicitation=elicitation, roots=roots)
