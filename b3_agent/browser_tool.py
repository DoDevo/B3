"""Browser automation abstraction for B3 (stdlib only, no bundled browser).

Read-only browsing (fetch a page, render it to text, list its links) is
done directly with ``urllib`` + ``html.parser``.  Anything that needs a
real browser engine -- screenshots, clicking, typing, submitting -- is
delegated to an external tool the user configures, and only runs after
approval.  When no external tool is configured those actions return a
graceful ``{"ok": False, "unavailable": True, ...}`` dict.

Environment configuration:

- ``B3_BROWSER_SCREENSHOT_CMD`` command template with ``{url}``,
  ``{output}``, ``{width}``, ``{height}`` placeholders, e.g. a headless
  Chromium/Playwright wrapper the user already has installed.
- ``B3_BROWSER_ACTION_CMD`` template with ``{action}``, ``{url}``,
  ``{selector}``, ``{text}`` placeholders for click/type/submit actions.
- ``B3_BROWSER_TIMEOUT`` seconds, ``B3_BROWSER_MAX_BYTES`` fetch cap,
  ``B3_BROWSER_ALLOW_PRIVATE=1`` to allow localhost/private URLs
  (blocked by default as an SSRF guard), ``B3_BROWSER_USER_AGENT``.
- ``B3_APPROVAL_POLICY`` / ``Config.approval_policy``: ``never``/``auto``
  pre-approves external-tool actions; anything else requires an
  ``approve`` callback that returns True for the specific action.
"""

from __future__ import annotations

import ipaddress
import os
import re
import shlex
import subprocess
import time
import uuid
import webbrowser
from dataclasses import dataclass
from html.parser import HTMLParser
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen

READ_ONLY_ACTIONS = ("navigate", "fetch", "render", "links", "screenshot")
MUTATING_ACTIONS = ("click", "type", "submit", "eval", "upload", "download")
_SKIP_TAGS = {"script", "style", "noscript", "svg", "template", "iframe"}
_BLOCK_TAGS = {"p", "div", "section", "article", "header", "footer", "nav",
               "li", "tr", "h1", "h2", "h3", "h4", "h5", "h6", "br", "pre",
               "blockquote", "table", "ul", "ol"}
_TRUTHY = {"1", "true", "yes", "on"}


def _ok(**fields):
    return {"ok": True, **fields}


def _err(message, unavailable=False, **fields):
    return {"ok": False, "error": message, "unavailable": unavailable, **fields}


@dataclass
class BrowserConfig:
    screenshot_cmd: str = ""
    action_cmd: str = ""
    timeout: float = 30.0
    max_bytes: int = 2_000_000
    max_chars: int = 20_000
    allow_private: bool = False
    approval_policy: str = "prompt"
    user_agent: str = "B3 browser tool"
    output_dir: str = ""

    @classmethod
    def from_env(cls, config=None, env=None):
        env = os.environ if env is None else env
        return cls(
            screenshot_cmd=env.get("B3_BROWSER_SCREENSHOT_CMD") or "",
            action_cmd=env.get("B3_BROWSER_ACTION_CMD") or "",
            timeout=float(env.get("B3_BROWSER_TIMEOUT") or getattr(config, "timeout", 30) or 30),
            max_bytes=int(env.get("B3_BROWSER_MAX_BYTES") or 2_000_000),
            allow_private=(env.get("B3_BROWSER_ALLOW_PRIVATE") or "").lower() in _TRUTHY,
            approval_policy=(env.get("B3_APPROVAL_POLICY")
                             or getattr(config, "approval_policy", "prompt") or "prompt"),
            user_agent=env.get("B3_BROWSER_USER_AGENT") or "B3 browser tool",
            output_dir=env.get("B3_BROWSER_OUTPUT_DIR")
            or str(Path.home() / ".b3" / "browser"),
        )


def _cfg(config):
    if isinstance(config, BrowserConfig):
        return config
    return BrowserConfig.from_env(config)


def validate_url(url, config=None):
    """Return an error dict, or None when the URL may be fetched."""
    cfg = _cfg(config)
    parsed = urlparse(str(url or "").strip())
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return _err(f"only http(s) URLs are supported: {url!r}")
    if cfg.allow_private:
        return None
    host = parsed.hostname.lower()
    if host == "localhost" or host.endswith((".local", ".internal", ".lan")):
        return _err(f"private/local URL blocked (set B3_BROWSER_ALLOW_PRIVATE=1): {host}")
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return None  # a DNS name; literal-IP and local-name checks above apply
    if (address.is_private or address.is_loopback or address.is_link_local
            or address.is_reserved or address.is_multicast or address.is_unspecified):
        return _err(f"private/local URL blocked (set B3_BROWSER_ALLOW_PRIVATE=1): {host}")
    return None


class _PageParser(HTMLParser):
    def __init__(self, base_url):
        super().__init__(convert_charrefs=True)
        self.base_url = base_url
        self.title_parts = []
        self.text_parts = []
        self.links = []
        self._skip_depth = 0
        self._in_title = False
        self._link_href = None
        self._link_parts = []

    def handle_starttag(self, tag, attrs):
        if tag in _SKIP_TAGS:
            self._skip_depth += 1
            return
        if tag == "title":
            self._in_title = True
        if tag == "a":
            href = dict(attrs).get("href") or ""
            self._link_href = urljoin(self.base_url, href) if href else None
            self._link_parts = []
        if tag in _BLOCK_TAGS:
            self.text_parts.append("\n")

    def handle_endtag(self, tag):
        if tag in _SKIP_TAGS and self._skip_depth:
            self._skip_depth -= 1
            return
        if tag == "title":
            self._in_title = False
        if tag == "a" and self._link_href:
            label = " ".join("".join(self._link_parts).split())
            self.links.append({"url": self._link_href, "text": label})
            self._link_href = None
        if tag in _BLOCK_TAGS:
            self.text_parts.append("\n")

    def handle_data(self, data):
        if self._skip_depth:
            return
        if self._in_title:
            self.title_parts.append(data)
        if self._link_href:
            self._link_parts.append(data)
        if data.strip():
            self.text_parts.append(data)

    @property
    def title(self):
        return " ".join("".join(self.title_parts).split())

    @property
    def text(self):
        lines = [" ".join(line.split()) for line in "".join(self.text_parts).splitlines()]
        return "\n".join(line for line in lines if line)


def html_to_text(html, base_url=""):
    parser = _PageParser(base_url)
    parser.feed(str(html or ""))
    parser.close()
    return {"title": parser.title, "text": parser.text, "links": parser.links}


def fetch_page(url, config=None, max_chars=None):
    """Fetch a URL and return status, title, rendered text, and links."""
    cfg = _cfg(config)
    problem = validate_url(url, cfg)
    if problem:
        return problem
    request = Request(str(url).strip(), headers={"User-Agent": cfg.user_agent,
                                                  "Accept": "text/html,*/*"})
    try:
        with urlopen(request, timeout=cfg.timeout) as response:
            raw = response.read(cfg.max_bytes + 1)
            status = getattr(response, "status", 200)
            final_url = response.geturl() if hasattr(response, "geturl") else str(url)
            headers = getattr(response, "headers", {}) or {}
            content_type = headers.get("Content-Type", "") if hasattr(headers, "get") else ""
    except HTTPError as exc:
        return _err(f"fetch failed with HTTP {exc.code} for {url}", status=exc.code)
    except (URLError, TimeoutError, OSError) as exc:
        return _err(f"fetch failed: {exc}", unavailable=True)
    truncated_bytes = len(raw) > cfg.max_bytes
    raw = raw[: cfg.max_bytes]
    charset = "utf-8"
    match = re.search(r"charset=([\w.-]+)", content_type or "")
    if match:
        charset = match.group(1)
    try:
        body = raw.decode(charset, "replace")
    except LookupError:
        body = raw.decode("utf-8", "replace")
    if "html" in (content_type or "") or body.lstrip().lower().startswith(("<!doctype", "<html")):
        parsed = html_to_text(body, final_url)
    else:
        parsed = {"title": "", "text": body.strip(), "links": []}
    limit = cfg.max_chars if max_chars is None else max_chars
    text = parsed["text"]
    return _ok(url=str(url), final_url=final_url, status=status,
               content_type=content_type, title=parsed["title"],
               text=text[:limit], text_truncated=len(text) > limit or truncated_bytes,
               links=parsed["links"][:200])


def render_text(url, config=None, max_chars=None):
    """Fetch a page and return just its readable text (with title header)."""
    page = fetch_page(url, config=config, max_chars=max_chars)
    if not page.get("ok"):
        return page
    header = f"# {page['title']}\n{page['final_url']}\n\n" if page["title"] else ""
    return _ok(url=page["url"], final_url=page["final_url"], title=page["title"],
               text=header + page["text"], links=page["links"],
               truncated=page["text_truncated"])


def _approval(action, url, cfg, approve, detail=""):
    """None when approved, else the dict to return to the caller."""
    if approve is not None:
        try:
            granted = bool(approve(action, url, detail))
        except TypeError:
            granted = bool(approve())
        if granted:
            return None
        return _err(f"browser action not approved: {action} {url}",
                    needs_approval=True, action=action, url=url)
    if cfg.approval_policy.lower() in ("never", "auto", "allow", "preapproved"):
        return None
    return _err(
        f"browser action needs approval: {action} {url}; pass an approve "
        "callback or set B3_APPROVAL_POLICY=never",
        needs_approval=True, action=action, url=url)


def _run_template(template, values, timeout):
    command = [part.format(**values) for part in shlex.split(template)]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return _err(f"external browser tool timed out after {timeout}s", unavailable=True)
    except (OSError, subprocess.SubprocessError) as exc:
        return _err(f"external browser tool failed to run: {exc}", unavailable=True)
    if done.returncode != 0:
        return _err(f"external browser tool exited {done.returncode}: "
                    f"{(done.stderr or done.stdout or '')[:300]}")
    return _ok(command=command[0], stdout=(done.stdout or "")[:4000])


def screenshot(url, out_path=None, config=None, approve=None, width=1280, height=800):
    """Screenshot via the configured external tool; never a bundled browser."""
    cfg = _cfg(config)
    problem = validate_url(url, cfg)
    if problem:
        return problem
    if not cfg.screenshot_cmd:
        return _err("no external browser screenshot tool configured; set "
                    "B3_BROWSER_SCREENSHOT_CMD", unavailable=True)
    denied = _approval("screenshot", url, cfg, approve)
    if denied:
        return denied
    if out_path:
        dest = Path(out_path).expanduser()
    else:
        stamp = time.strftime("%Y%m%d-%H%M%S")
        dest = Path(cfg.output_dir).expanduser() / f"shot-{stamp}-{uuid.uuid4().hex[:8]}.png"
    dest.parent.mkdir(parents=True, exist_ok=True)
    result = _run_template(cfg.screenshot_cmd,
                           {"url": str(url), "output": str(dest),
                            "width": int(width), "height": int(height)},
                           cfg.timeout + 60)
    if not result.get("ok"):
        return result
    if not dest.is_file() or dest.stat().st_size == 0:
        return _err("external browser tool produced no screenshot file")
    return _ok(url=str(url), path=str(dest), bytes=dest.stat().st_size,
               width=int(width), height=int(height))


def browser_action(action, url, config=None, approve=None, selector="", text=""):
    """Run a browser action through the configured external tool.

    Read-only actions (navigate/render/links) are served locally and need
    no approval.  Mutating actions (click/type/submit/eval/...) always go
    through approval first, then the external action command.
    """
    cfg = _cfg(config)
    action = str(action or "").lower()
    if action in ("navigate", "fetch", "render"):
        return render_text(url, config=cfg)
    if action == "links":
        page = fetch_page(url, config=cfg)
        if not page.get("ok"):
            return page
        return _ok(url=page["final_url"], title=page["title"], links=page["links"])
    if action == "screenshot":
        return screenshot(url, config=cfg, approve=approve)
    if action not in MUTATING_ACTIONS:
        return _err(f"unsupported browser action: {action!r}")
    problem = validate_url(url, cfg)
    if problem:
        return problem
    denied = _approval(action, url, cfg, approve, detail=selector or text)
    if denied:
        return denied
    if not cfg.action_cmd:
        return _err("no external browser action tool configured; set "
                    "B3_BROWSER_ACTION_CMD", unavailable=True)
    result = _run_template(cfg.action_cmd,
                           {"action": action, "url": str(url),
                            "selector": selector or "", "text": text or ""},
                           cfg.timeout + 60)
    if result.get("ok"):
        result.update(action=action, url=str(url))
    return result


def open_in_system_browser(url, config=None, approve=None):
    """Open a URL in the user's own browser, after approval."""
    cfg = _cfg(config)
    problem = validate_url(url, cfg)
    if problem:
        return problem
    denied = _approval("open", url, cfg, approve)
    if denied:
        return denied
    try:
        opened = webbrowser.open(str(url))
    except Exception as exc:  # webbrowser raises assorted errors headless
        return _err(f"could not open system browser: {exc}", unavailable=True)
    if not opened:
        return _err("no system browser available", unavailable=True)
    return _ok(url=str(url))


def browser_status(config=None):
    cfg = _cfg(config)
    return _ok(fetch=True, render_text=True,
               screenshot_configured=bool(cfg.screenshot_cmd),
               actions_configured=bool(cfg.action_cmd),
               approval_policy=cfg.approval_policy,
               allow_private=cfg.allow_private, output_dir=cfg.output_dir)


# Tool specs for the tools lane to register (see docs/VOICE.md).
TOOL_SPECS = [
    {"name": "browser_render", "description": "Fetch a URL and return readable text and links.",
     "parameters": {"type": "object", "properties": {"url": {"type": "string"}},
                    "required": ["url"]}},
    {"name": "browser_screenshot", "description": "Screenshot a URL via the configured external browser tool (approval required).",
     "parameters": {"type": "object", "properties": {"url": {"type": "string"}},
                    "required": ["url"]}},
    {"name": "browser_action", "description": "Click/type/submit via the configured external browser tool (approval required).",
     "parameters": {"type": "object", "properties": {
         "action": {"type": "string"}, "url": {"type": "string"},
         "selector": {"type": "string"}, "text": {"type": "string"}},
         "required": ["action", "url"]}},
]


# --- Lane 7 parity: Hermes browser_* action surface (original B3 code) ---
HERMES_BROWSER_ACTIONS = ("browser_navigate", "browser_snapshot", "browser_click", "browser_type", "browser_press", "browser_scroll", "browser_back", "browser_get_images", "browser_console", "browser_vision", "browser_dialog", "browser_exec", "browser_cdp")

def browser_get_images(html="", url=""):
    """List image URLs from HTML (Hermes browser_get_images equivalent)."""
    import re as _re
    from urllib.parse import urljoin as _urljoin
    found = _re.findall(r"<img[^>]+src=[\"']([^\"']+)[\"']", html or "", flags=_re.I)
    images = [_urljoin(url, src) if url else src for src in found]
    return {"ok": True, "images": images, "count": len(images)}

def browser_snapshot(url=None, html=None, config=None):
    """Text snapshot of a page (Hermes browser_snapshot equivalent)."""
    if html is not None:
        return {"ok": True, "url": url or "", "text": render_page_text(html), "links": extract_links(html, base=url or ""), "images": browser_get_images(html, url or "")["images"]}
    if not url:
        return {"ok": False, "error": "url or html required"}
    page = fetch_page(url, config=config)
    if isinstance(page, dict) and page.get("ok") is False:
        return page
    body = page.get("html") or page.get("text") or "" if isinstance(page, dict) else str(page)
    return {"ok": True, "url": url, "text": render_page_text(body), "links": extract_links(body, base=url), "images": browser_get_images(body, url)["images"]}

def browser_dispatch(action, url=None, selector=None, text=None, key=None, config=None, approve=None, **kwargs):
    """Dispatch a Hermes browser_* name; CDP-only actions report unavailable here."""
    name = str(action or "").strip()
    if name in ("browser_navigate", "browser_snapshot"):
        return browser_snapshot(url=url, config=config)
    if name == "browser_get_images":
        snap = browser_snapshot(url=url, config=config)
        return {"ok": snap.get("ok", False), "images": snap.get("images", []), "count": len(snap.get("images", []))} if snap.get("ok") else snap
    if name in ("browser_click", "browser_type", "browser_press", "browser_scroll", "browser_back", "browser_vision"):
        return browser_action(name.replace("browser_", ""), url=url, selector=selector, text=text or key, config=config, approve=approve)
    if name in ("browser_console", "browser_dialog", "browser_exec", "browser_cdp"):
        return {"ok": False, "unavailable": True, "error": name + " needs the CDP browser (see browser_cdp)"}
    return {"ok": False, "error": "unknown browser action: " + name}

# Snapshot built on this module's html_to_text/render_text helpers.
def browser_snapshot(url=None, html=None, config=None):
    if html is not None:
        parsed = html_to_text(html, url or "")
        text = parsed.get("text", "") if isinstance(parsed, dict) else str(parsed)
        links = parsed.get("links", []) if isinstance(parsed, dict) else []
        return {"ok": True, "url": url or "", "text": text, "links": links, "images": browser_get_images(html, url or "")["images"]}
    if not url:
        return {"ok": False, "error": "url or html required"}
    page = render_text(url, config=config)
    if isinstance(page, dict) and page.get("ok") is False:
        return page
    result = dict(page) if isinstance(page, dict) else {"ok": True, "text": str(page)}
    result.setdefault("url", url)
    result.setdefault("images", [])
    return result

# Hermes press/scroll/back/vision route through the same external action tool.
MUTATING_ACTIONS = tuple(dict.fromkeys(MUTATING_ACTIONS + ("press", "scroll", "back", "vision")))
