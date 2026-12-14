"""Chrome DevTools Protocol (CDP) browser session client for B3.

Stdlib only: the WebSocket transport is implemented here over ``socket``
(+ ``ssl`` for wss), and tab discovery uses the DevTools HTTP endpoints.
B3 bundles no browser; this talks to a Chromium-family browser the user
started themselves with remote debugging, e.g.::

    chromium --remote-debugging-port=9222 --user-data-dir=~/.b3/chrome

Configuration: ``B3_CDP_ENDPOINT`` (default ``http://127.0.0.1:9222``),
``B3_CDP_TIMEOUT``, ``B3_APPROVAL_POLICY``.  Read-only calls (list tabs,
snapshot) need no approval; anything that changes the browser or reads
secrets (navigate, click, type, cookies, new/close tab, evaluate) goes
through the same approval gate as :mod:`b3_agent.browser_tool`.

Honest limits: one connection per session, no auto-reconnect, no
request interception, and snapshots are a DOM summary (title/text/
interactive elements), not an accessibility tree.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import socket
import ssl
import struct
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

_WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
_PREAPPROVED = ("never", "auto", "allow", "preapproved")


def _ok(**fields):
    return {"ok": True, **fields}


def _err(message, unavailable=False, **fields):
    return {"ok": False, "error": message, "unavailable": unavailable, **fields}


class CDPError(Exception):
    pass


# --- Minimal WebSocket client (RFC 6455, client side) -------------------

def encode_frame(payload, opcode=1, mask_key=None):
    """Encode one masked client frame."""
    payload = bytes(payload)
    mask_key = mask_key or os.urandom(4)
    header = bytearray([0x80 | opcode])
    length = len(payload)
    if length < 126:
        header.append(0x80 | length)
    elif length <= 0xFFFF:
        header.append(0x80 | 126)
        header += struct.pack(">H", length)
    else:
        header.append(0x80 | 127)
        header += struct.pack(">Q", length)
    masked = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
    return bytes(header) + mask_key + masked


class WebSocketConnection:
    def __init__(self, sock, buffered=b""):
        self.sock = sock
        self._buffer = bytearray(buffered)

    def _read_exact(self, count):
        while len(self._buffer) < count:
            chunk = self.sock.recv(65536)
            if not chunk:
                raise CDPError("websocket closed by peer")
            self._buffer += chunk
        data = bytes(self._buffer[:count])
        del self._buffer[:count]
        return data

    def send_text(self, text):
        self.sock.sendall(encode_frame(str(text).encode("utf-8"), opcode=1))

    def _send_frame(self, payload, opcode):
        self.sock.sendall(encode_frame(payload, opcode=opcode))

    def recv_text(self):
        """Receive one complete text message, answering pings on the way."""
        fragments = []
        while True:
            first, second = self._read_exact(2)
            fin, opcode = bool(first & 0x80), first & 0x0F
            masked, length = bool(second & 0x80), second & 0x7F
            if length == 126:
                length = struct.unpack(">H", self._read_exact(2))[0]
            elif length == 127:
                length = struct.unpack(">Q", self._read_exact(8))[0]
            mask_key = self._read_exact(4) if masked else b""
            payload = self._read_exact(length) if length else b""
            if masked:
                payload = bytes(b ^ mask_key[i % 4] for i, b in enumerate(payload))
            if opcode == 9:  # ping -> pong
                self._send_frame(payload, opcode=10)
                continue
            if opcode == 8:
                raise CDPError("websocket closed by peer")
            if opcode in (1, 2, 0):
                fragments.append(payload)
                if fin:
                    return b"".join(fragments).decode("utf-8", "replace")

    def close(self):
        try:
            self._send_frame(b"", opcode=8)
        except OSError:
            pass
        try:
            self.sock.close()
        except OSError:
            pass


def connect_websocket(url, timeout=10.0):
    parsed = urlparse(url)
    if parsed.scheme not in ("ws", "wss") or not parsed.hostname:
        raise CDPError(f"unsupported websocket URL: {url!r}")
    port = parsed.port or (443 if parsed.scheme == "wss" else 80)
    sock = socket.create_connection((parsed.hostname, port), timeout=timeout)
    if parsed.scheme == "wss":
        sock = ssl.create_default_context().wrap_socket(
            sock, server_hostname=parsed.hostname)
    sock.settimeout(timeout)
    key = base64.b64encode(os.urandom(16)).decode()
    path = parsed.path or "/"
    if parsed.query:
        path += "?" + parsed.query
    host = parsed.hostname if not parsed.port else f"{parsed.hostname}:{parsed.port}"
    handshake = (
        f"GET {path} HTTP/1.1\r\nHost: {host}\r\nUpgrade: websocket\r\n"
        f"Connection: Upgrade\r\nSec-WebSocket-Key: {key}\r\n"
        "Sec-WebSocket-Version: 13\r\n\r\n")
    sock.sendall(handshake.encode())
    response = b""
    while b"\r\n\r\n" not in response:
        chunk = sock.recv(4096)
        if not chunk:
            raise CDPError("websocket handshake failed: connection closed")
        response += chunk
    head, _, rest = response.partition(b"\r\n\r\n")
    if b" 101" not in head.split(b"\r\n", 1)[0]:
        raise CDPError(f"websocket handshake failed: {head[:200]!r}")
    expected = base64.b64encode(
        hashlib.sha1((key + _WS_GUID).encode()).digest()).decode()
    if expected.encode() not in head:
        raise CDPError("websocket handshake failed: bad Sec-WebSocket-Accept")
    return WebSocketConnection(sock, buffered=rest)


# --- CDP JSON-RPC over the websocket ------------------------------------

class CDPClient:
    """Synchronous CDP caller; events seen while waiting are collected."""

    def __init__(self, connection=None, ws_url="", timeout=10.0):
        self.connection = connection or connect_websocket(ws_url, timeout=timeout)
        self.timeout = timeout
        self.events = []
        self._next_id = 0

    def call(self, method, params=None, session_id=None):
        self._next_id += 1
        message = {"id": self._next_id, "method": method, "params": params or {}}
        if session_id:
            message["sessionId"] = session_id
        self.connection.send_text(json.dumps(message))
        while True:
            reply = json.loads(self.connection.recv_text())
            if reply.get("id") != self._next_id:
                self.events.append(reply)
                continue
            if "error" in reply:
                raise CDPError(f"{method} failed: {reply['error']}")
            return reply.get("result") or {}

    def close(self):
        close = getattr(self.connection, "close", None)
        if close:
            close()


@dataclass
class CDPConfig:
    endpoint: str = "http://127.0.0.1:9222"
    timeout: float = 10.0
    approval_policy: str = "prompt"
    output_dir: str = ""

    @classmethod
    def from_env(cls, config=None, env=None):
        env = os.environ if env is None else env
        return cls(
            endpoint=(env.get("B3_CDP_ENDPOINT") or "http://127.0.0.1:9222").rstrip("/"),
            timeout=float(env.get("B3_CDP_TIMEOUT") or 10),
            approval_policy=(env.get("B3_APPROVAL_POLICY")
                             or getattr(config, "approval_policy", "prompt") or "prompt"),
            output_dir=env.get("B3_BROWSER_OUTPUT_DIR")
            or str(Path.home() / ".b3" / "browser"),
        )


def _cfg(config):
    if isinstance(config, CDPConfig):
        return config
    return CDPConfig.from_env(config)


def _approval(action, detail, cfg, approve):
    if approve is not None:
        try:
            granted = bool(approve(action, detail))
        except TypeError:
            granted = bool(approve())
        return None if granted else _err(
            f"browser action not approved: {action} {detail}",
            needs_approval=True, action=action)
    if cfg.approval_policy.lower() in _PREAPPROVED:
        return None
    return _err(f"browser action needs approval: {action} {detail}; pass an "
                "approve callback or set B3_APPROVAL_POLICY=never",
                needs_approval=True, action=action)


def _http_json(cfg, path, method="GET"):
    request = Request(cfg.endpoint + path, method=method)
    try:
        with urlopen(request, timeout=cfg.timeout) as response:
            raw = response.read().decode("utf-8", "replace")
    except HTTPError as exc:
        return _err(f"DevTools endpoint returned HTTP {exc.code} for {path}")
    except (URLError, TimeoutError, OSError) as exc:
        return _err(f"no DevTools browser at {cfg.endpoint} ({exc}); start "
                    "Chromium with --remote-debugging-port", unavailable=True)
    try:
        return _ok(data=json.loads(raw) if raw.strip() else None)
    except ValueError:
        return _ok(data=raw.strip())


def cdp_status(config=None):
    cfg = _cfg(config)
    result = _http_json(cfg, "/json/version")
    if not result.get("ok"):
        return result
    version = result["data"] or {}
    return _ok(endpoint=cfg.endpoint, browser=version.get("Browser"),
               protocol=version.get("Protocol-Version"),
               websocket=version.get("webSocketDebuggerUrl"))


def list_tabs(config=None):
    cfg = _cfg(config)
    result = _http_json(cfg, "/json/list")
    if not result.get("ok"):
        return result
    tabs = [{"id": t.get("id"), "type": t.get("type"), "title": t.get("title"),
             "url": t.get("url"),
             "websocket": t.get("webSocketDebuggerUrl")}
            for t in (result["data"] or [])]
    return _ok(tabs=tabs, pages=[t for t in tabs if t["type"] == "page"])


def new_tab(url="about:blank", config=None, approve=None):
    cfg = _cfg(config)
    denied = _approval("new_tab", url, cfg, approve)
    if denied:
        return denied
    result = _http_json(cfg, f"/json/new?{quote(str(url), safe='')}", method="PUT")
    if not result.get("ok"):
        result = _http_json(cfg, f"/json/new?{quote(str(url), safe='')}")
    if not result.get("ok"):
        return result
    tab = result["data"] or {}
    return _ok(id=tab.get("id"), url=tab.get("url"),
               websocket=tab.get("webSocketDebuggerUrl"))


def close_tab(target_id, config=None, approve=None):
    cfg = _cfg(config)
    denied = _approval("close_tab", target_id, cfg, approve)
    if denied:
        return denied
    result = _http_json(cfg, f"/json/close/{quote(str(target_id), safe='')}")
    return _ok(id=target_id) if result.get("ok") else result


def activate_tab(target_id, config=None):
    cfg = _cfg(config)
    result = _http_json(cfg, f"/json/activate/{quote(str(target_id), safe='')}")
    return _ok(id=target_id) if result.get("ok") else result


_SNAPSHOT_JS = """(() => {
  const selector = (el) => el.id ? '#' + CSS.escape(el.id)
    : el.tagName.toLowerCase() + (typeof el.className === 'string' && el.className.trim()
        ? '.' + el.className.trim().split(/\\s+/).join('.') : '');
  const elements = [...document.querySelectorAll(
      'a,button,input,textarea,select,[role="button"]')].slice(0, 200).map((el) => ({
    tag: el.tagName.toLowerCase(), type: el.getAttribute('type') || '',
    text: (el.innerText || el.value || el.getAttribute('aria-label') || '').trim().slice(0, 120),
    href: el.href || '', selector: selector(el)}));
  return {url: location.href, title: document.title,
          text: (document.body ? document.body.innerText : '').slice(0, 20000),
          elements};
})()"""


class BrowserSession:
    """An attached tab session (flatten-mode CDP session id)."""

    def __init__(self, client, session_id, target_id="", config=None):
        self.client = client
        self.session_id = session_id
        self.target_id = target_id
        self.cfg = _cfg(config)

    def _call(self, method, params=None):
        try:
            return _ok(result=self.client.call(method, params,
                                               session_id=self.session_id))
        except (CDPError, OSError, ValueError) as exc:
            return _err(str(exc), unavailable=isinstance(exc, OSError))

    def evaluate(self, expression, approve=None):
        denied = _approval("evaluate", str(expression)[:80], self.cfg, approve)
        if denied:
            return denied
        return self._evaluate(expression)

    def _evaluate(self, expression):
        result = self._call("Runtime.evaluate", {
            "expression": expression, "returnByValue": True,
            "awaitPromise": True})
        if not result.get("ok"):
            return result
        payload = result["result"]
        if payload.get("exceptionDetails"):
            detail = payload["exceptionDetails"]
            return _err(f"page evaluation failed: "
                        f"{detail.get('text', detail)}")
        return _ok(value=(payload.get("result") or {}).get("value"))

    def snapshot(self):
        """Read-only DOM summary: url, title, text, interactive elements."""
        result = self._evaluate(_SNAPSHOT_JS)
        if not result.get("ok"):
            return result
        value = result.get("value") or {}
        return _ok(url=value.get("url"), title=value.get("title"),
                   text=value.get("text", ""),
                   elements=value.get("elements", []))

    def navigate(self, url, approve=None, wait_seconds=0):
        denied = _approval("navigate", url, self.cfg, approve)
        if denied:
            return denied
        result = self._call("Page.navigate", {"url": str(url)})
        if not result.get("ok"):
            return result
        if result["result"].get("errorText"):
            return _err(f"navigation failed: {result['result']['errorText']}")
        if wait_seconds:
            deadline = time.time() + wait_seconds
            while time.time() < deadline:
                state = self._evaluate("document.readyState")
                if state.get("value") == "complete":
                    break
                time.sleep(0.1)
        return _ok(url=str(url), frame_id=result["result"].get("frameId"))

    def click(self, selector, approve=None):
        denied = _approval("click", selector, self.cfg, approve)
        if denied:
            return denied
        script = ("(() => { const el = document.querySelector("
                  + json.dumps(selector) + "); if (!el) return false; "
                  "el.scrollIntoView(); el.click(); return true; })()")
        result = self._evaluate(script)
        if result.get("ok") and not result.get("value"):
            return _err(f"element not found: {selector}")
        return _ok(selector=selector) if result.get("ok") else result

    def type_text(self, selector, text, approve=None):
        denied = _approval("type", selector, self.cfg, approve)
        if denied:
            return denied
        script = ("(() => { const el = document.querySelector("
                  + json.dumps(selector) + "); if (!el) return false; "
                  "el.focus(); return true; })()")
        focused = self._evaluate(script)
        if not focused.get("ok"):
            return focused
        if not focused.get("value"):
            return _err(f"element not found: {selector}")
        result = self._call("Input.insertText", {"text": str(text)})
        return _ok(selector=selector, characters=len(str(text))) \
            if result.get("ok") else result

    def press_key(self, key, approve=None):
        denied = _approval("press_key", key, self.cfg, approve)
        if denied:
            return denied
        for kind in ("keyDown", "keyUp"):
            result = self._call("Input.dispatchKeyEvent",
                                {"type": kind, "key": str(key)})
            if not result.get("ok"):
                return result
        return _ok(key=str(key))

    def screenshot(self, out_path=None, approve=None):
        denied = _approval("screenshot", self.target_id or "tab", self.cfg, approve)
        if denied:
            return denied
        result = self._call("Page.captureScreenshot", {"format": "png"})
        if not result.get("ok"):
            return result
        data = result["result"].get("data") or ""
        if not data:
            return _err("CDP screenshot returned no data")
        dest = (Path(out_path).expanduser() if out_path else
                Path(self.cfg.output_dir).expanduser()
                / f"cdp-{time.strftime('%Y%m%d-%H%M%S')}.png")
        dest.parent.mkdir(parents=True, exist_ok=True)
        raw = base64.b64decode(data)
        dest.write_bytes(raw)
        return _ok(path=str(dest), bytes=len(raw), format="png")

    def cookies(self, approve=None, urls=None):
        """Cookies are secrets: approval is always required by default."""
        denied = _approval("cookies", self.target_id or "tab", self.cfg, approve)
        if denied:
            return denied
        result = self._call("Network.getCookies",
                            {"urls": urls} if urls else {})
        if not result.get("ok"):
            return result
        return _ok(cookies=result["result"].get("cookies", []))

    def set_cookie(self, name, value, url=None, domain=None, approve=None):
        denied = _approval("set_cookie", name, self.cfg, approve)
        if denied:
            return denied
        params = {"name": name, "value": value}
        if url:
            params["url"] = url
        if domain:
            params["domain"] = domain
        result = self._call("Network.setCookie", params)
        if result.get("ok") and not result["result"].get("success", True):
            return _err(f"cookie was not set: {name}")
        return _ok(name=name) if result.get("ok") else result

    def delete_cookies(self, name, url=None, domain=None, approve=None):
        denied = _approval("delete_cookies", name, self.cfg, approve)
        if denied:
            return denied
        params = {"name": name}
        if url:
            params["url"] = url
        if domain:
            params["domain"] = domain
        result = self._call("Network.deleteCookies", params)
        return _ok(name=name) if result.get("ok") else result

    def close(self):
        self.client.close()


def connect(target_id=None, config=None):
    """Attach to a tab (first page tab by default); returns BrowserSession.

    Raises CDPError with a human-readable message when no DevTools
    browser is reachable or the tab has no websocket URL.
    """
    cfg = _cfg(config)
    tabs = list_tabs(cfg)
    if not tabs.get("ok"):
        raise CDPError(tabs["error"])
    pages = tabs["pages"]
    tab = next((t for t in pages if t["id"] == target_id), None) if target_id \
        else (pages[0] if pages else None)
    if not tab:
        raise CDPError("no page tab found in the DevTools browser")
    if not tab.get("websocket"):
        raise CDPError("tab has no webSocketDebuggerUrl")
    client = CDPClient(ws_url=tab["websocket"], timeout=cfg.timeout)
    attached = client.call("Target.attachToTarget",
                           {"targetId": tab["id"], "flatten": True})
    session = BrowserSession(client, attached.get("sessionId", ""),
                             target_id=tab["id"], config=cfg)
    for domain in ("Page", "Runtime", "Network", "DOM"):
        session._call(f"{domain}.enable")
    return session


# Tool specs for the tools lane to register (see docs/VOICE.md).
TOOL_SPECS = [
    {"name": "browser_tabs", "description": "List tabs in the user's CDP browser.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "browser_snapshot", "description": "Snapshot the current tab: text and interactive elements.",
     "parameters": {"type": "object", "properties": {}}},
    {"name": "browser_cdp_action", "description": "Navigate/click/type in the CDP browser (approval required).",
     "parameters": {"type": "object", "properties": {
         "action": {"type": "string"}, "url": {"type": "string"},
         "selector": {"type": "string"}, "text": {"type": "string"}},
         "required": ["action"]}},
]


# --- Lane 7 parity: Hermes browser_scroll/back/get_images/wait over CDP (original B3 code) ---
def _cdp_scroll(self, direction="down", amount=600, approve=None):
    step = int(amount or 600) * (-1 if str(direction).lower() in ("up", "left") else 1)
    axis = "x" if str(direction).lower() in ("left", "right") else "y"
    expr = "window.scrollBy(%d, %d); window.scrollY" % (step if axis == "x" else 0, step if axis == "y" else 0)
    return self.evaluate(expr, approve=approve)

def _cdp_back(self, approve=None):
    return self.evaluate("history.back(); location.href", approve=approve)

def _cdp_forward(self, approve=None):
    return self.evaluate("history.forward(); location.href", approve=approve)

def _cdp_reload(self, approve=None):
    return self.evaluate("location.reload(); location.href", approve=approve)

def _cdp_get_images(self, approve=None):
    return self.evaluate("Array.from(document.images).map(i => i.currentSrc || i.src)", approve=approve)

def _cdp_wait_for(self, selector=None, text=None, timeout=10, approve=None):
    deadline = time.time() + max(0.1, min(float(timeout or 10), 60))
    while time.time() < deadline:
        if selector:
            expr = "!!document.querySelector(" + json.dumps(selector) + ")"
        elif text:
            expr = "document.body && document.body.innerText.includes(" + json.dumps(text) + ")"
        else:
            return {"ok": False, "error": "selector or text required"}
        result = self.evaluate(expr, approve=approve)
        value = result.get("value") if isinstance(result, dict) else result
        if value:
            return {"ok": True, "found": True, "selector": selector, "text": text}
        time.sleep(0.25)
    return {"ok": False, "found": False, "error": "timed out waiting", "selector": selector, "text": text}

def _cdp_select_option(self, selector, value, approve=None):
    expr = "(() => { const el = document.querySelector(" + json.dumps(selector) + "); if (!el) return false; el.value = " + json.dumps(value) + "; el.dispatchEvent(new Event('change', {bubbles: true})); return el.value; })()"
    return self.evaluate(expr, approve=approve)

def _cdp_hover(self, selector, approve=None):
    expr = "(() => { const el = document.querySelector(" + json.dumps(selector) + "); if (!el) return false; el.dispatchEvent(new MouseEvent('mouseover', {bubbles: true})); return true; })()"
    return self.evaluate(expr, approve=approve)

BrowserSession.scroll = _cdp_scroll
BrowserSession.back = _cdp_back
BrowserSession.forward = _cdp_forward
BrowserSession.reload = _cdp_reload
BrowserSession.get_images = _cdp_get_images
BrowserSession.wait_for = _cdp_wait_for
BrowserSession.select_option = _cdp_select_option
BrowserSession.hover = _cdp_hover
CDPSession = BrowserSession
