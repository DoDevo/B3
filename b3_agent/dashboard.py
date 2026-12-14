"""Local, read-only web dashboard for B3 (Python standard library only).

Run it directly::

    python -m b3_agent.dashboard
    python -m b3_agent.dashboard --port 8765 --open

The server binds to 127.0.0.1 by default. Binding to any non-loopback
address requires a token: pass ``--token``, set ``B3_DASHBOARD_TOKEN``,
or let the server generate one and print it at startup. The dashboard
never writes to B3 data files and never displays an API key.
"""

from __future__ import annotations

import argparse
import html
import ipaddress
import json
import os
import platform as platform_module
import secrets
import socket
import sys
import time
import webbrowser
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence
from urllib.parse import parse_qs, unquote, urlsplit

try:  # Package import (normal) and direct-module import (tests/tools).
    from .dashboard_assets import CSS, JS, render_login, render_shell
except ImportError:  # pragma: no cover - exercised only outside the package
    from dashboard_assets import CSS, JS, render_login, render_shell  # type: ignore

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8765
TOKEN_ENV = "B3_DASHBOARD_TOKEN"
COOKIE_NAME = "b3_dashboard_token"
MAX_PREVIEW = 160

PAGE_ROUTES = {
    "/": "status",
    "/status": "status",
    "/sessions": "sessions",
    "/memory": "memory",
    "/skills": "skills",
    "/usage": "usage",
}
API_ROUTES = {
    "/api/status": "status",
    "/api/sessions": "sessions",
    "/api/memory": "memory",
    "/api/skills": "skills",
    "/api/usage": "usage",
}


# ---------------------------------------------------------------------------
# Data locations and defensive readers
# ---------------------------------------------------------------------------

def resolve_data_dir(
    environ: Optional[Mapping[str, str]] = None,
    system: Optional[str] = None,
    home: Optional[Path] = None,
) -> Path:
    """Return B3's per-user data directory without creating it."""
    env = os.environ if environ is None else environ
    override = env.get("B3_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser()
    home = Path.home() if home is None else home
    system = (system or platform_module.system()).lower()
    if system == "windows":
        base = env.get("APPDATA", "").strip()
        return (Path(base) if base else home / "AppData" / "Roaming") / "B3"
    if system == "darwin":
        return home / "Library" / "Application Support" / "B3"
    xdg = env.get("XDG_DATA_HOME", "").strip()
    return (Path(xdg) if xdg else home / ".local" / "share") / "b3"


def _load_json(path: Path) -> Any:
    try:
        with path.open("r", encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError, ValueError):
        return None


def _as_int(value: Any) -> int:
    try:
        return max(0, int(value or 0))
    except (TypeError, ValueError):
        return 0


def _clean_text(value: Any, limit: int = MAX_PREVIEW) -> str:
    text = " ".join(str(value or "").split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "..."


def _mtime_iso(path: Path) -> str:
    try:
        stamp = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)
    except OSError:
        return ""
    return stamp.strftime("%Y-%m-%d %H:%M UTC")


def _dotenv_hints() -> dict[str, str]:
    """Read only non-secret display hints from a local .env, if present.

    API keys are reduced to a yes/no flag; their values never leave here.
    """
    hints: dict[str, str] = {}
    for candidate in (Path.cwd() / ".env",):
        try:
            lines = candidate.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        for line in lines:
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or "=" not in stripped:
                continue
            key, _, value = stripped.partition("=")
            key, value = key.strip(), value.strip().strip('"').strip("'")
            if key in ("B3_API_KEY", "OPENAI_API_KEY"):
                if value:
                    hints["api_key_set"] = "1"
            elif key in ("B3_MODEL", "B3_BASE_URL") and value:
                hints[key] = value
    return hints


def collect_memory(data_dir: Path) -> list[dict[str, Any]]:
    """Normalize memory.json (list, or dict holding entries) for display."""
    raw = _load_json(Path(data_dir) / "memory.json")
    if isinstance(raw, dict):
        entries = raw.get("entries") or raw.get("memories") or raw.get("items") or []
    else:
        entries = raw
    result: list[dict[str, Any]] = []
    if not isinstance(entries, list):
        return result
    for index, entry in enumerate(entries, start=1):
        if isinstance(entry, dict):
            text = entry.get("text") or entry.get("content") or entry.get("fact") or ""
            result.append({
                "id": entry.get("id", index),
                "text": _clean_text(text, 500),
                "category": _clean_text(entry.get("category") or entry.get("kind") or "", 60),
                "created_at": _clean_text(
                    entry.get("created_at") or entry.get("created") or "", 40),
            })
        elif entry:
            result.append({"id": index, "text": _clean_text(entry, 500),
                           "category": "", "created_at": ""})
    return [item for item in result if item["text"]]


def _session_summary(path: Path, raw: Any) -> Optional[dict[str, Any]]:
    if isinstance(raw, list):
        raw = {"messages": raw}
    if not isinstance(raw, dict):
        return None
    messages = raw.get("messages")
    if not isinstance(messages, list):
        messages = []
    usage = raw.get("usage") if isinstance(raw.get("usage"), dict) else {}
    prompt = _as_int(raw.get("prompt_tokens") or usage.get("prompt_tokens")
                     or usage.get("input_tokens"))
    completion = _as_int(raw.get("completion_tokens")
                         or usage.get("completion_tokens")
                         or usage.get("output_tokens"))
    total = _as_int(raw.get("total_tokens") or usage.get("total_tokens"))
    if not total:
        total = prompt + completion
    preview = ""
    roles = {"user": 0, "assistant": 0, "system": 0, "tool": 0}
    for message in messages:
        if not isinstance(message, dict):
            continue
        role = str(message.get("role") or "")
        if role in roles:
            roles[role] += 1
        if not preview and role == "user":
            preview = _clean_text(message.get("content"))
    title = _clean_text(raw.get("title") or raw.get("name") or preview, 90)
    return None if not (messages or total or raw.get("title") or raw.get("model")) else {
        "id": _clean_text(raw.get("id") or path.stem, 80),
        "title": title or path.stem,
        "model": _clean_text(raw.get("model") or "", 80),
        "message_count": len(messages),
        "user_messages": roles["user"],
        "assistant_messages": roles["assistant"],
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "total_tokens": total,
        "preview": preview,
        "updated_at": _clean_text(raw.get("updated_at") or "", 40) or _mtime_iso(path),
        "file": path.name,
    }


def collect_sessions(data_dir: Path) -> list[dict[str, Any]]:
    """Read session.json plus any sessions/*.json, newest first."""
    data_dir = Path(data_dir)
    paths: list[Path] = []
    single = data_dir / "session.json"
    if single.is_file():
        paths.append(single)
    folder = data_dir / "sessions"
    if folder.is_dir():
        paths.extend(sorted(folder.glob("*.json")))
    sessions = []
    for path in paths:
        summary = _session_summary(path, _load_json(path))
        if summary is not None:
            sessions.append(summary)
    sessions.sort(key=lambda item: item["updated_at"], reverse=True)
    return sessions


def _skill_summary(folder: Path, source: str) -> Optional[dict[str, Any]]:
    skill_file = folder / "SKILL.md"
    if not skill_file.is_file():
        return None
    name, description = folder.name, ""
    try:
        lines = skill_file.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        lines = []
    in_front_matter = bool(lines and lines[0].strip() == "---")
    for line in lines[:60]:
        stripped = line.strip()
        if in_front_matter and stripped == "---" and line is not lines[0]:
            in_front_matter = False
            continue
        if in_front_matter and ":" in stripped:
            key, _, value = stripped.partition(":")
            if key.strip() == "name" and value.strip():
                name = value.strip().strip('"').strip("'")
            elif key.strip() == "description" and value.strip():
                description = value.strip().strip('"').strip("'")
        elif stripped.startswith("# ") and name == folder.name:
            name = stripped[2:].strip() or name
        elif stripped and not stripped.startswith(("#", "---")) and not description:
            description = stripped
        if description and name != folder.name:
            break
    return {"name": _clean_text(name, 80), "slug": folder.name,
            "description": _clean_text(description, 220), "source": source}


def collect_skills(data_dir: Path,
                   builtin_dir: Optional[Path] = None) -> list[dict[str, Any]]:
    """List built-in and user skills; a user skill overrides a built-in."""
    if builtin_dir is None:
        builtin_dir = Path(__file__).resolve().parent.parent / "skills"
    found: dict[str, dict[str, Any]] = {}
    for source, root in (("built-in", Path(builtin_dir)),
                         ("user", Path(data_dir) / "skills")):
        if not root.is_dir():
            continue
        for folder in sorted(root.iterdir(), key=lambda p: p.name.lower()):
            if folder.is_dir():
                summary = _skill_summary(folder, source)
                if summary is not None:
                    found[folder.name.lower()] = summary
    return sorted(found.values(), key=lambda item: item["name"].lower())


def collect_usage(sessions: Optional[Sequence[Mapping[str, Any]]] = None,
                  data_dir: Optional[Path] = None) -> dict[str, Any]:
    """Aggregate token and message counts across saved sessions."""
    if sessions is None:
        sessions = collect_sessions(data_dir or resolve_data_dir())
    by_model: dict[str, dict[str, int]] = {}
    totals = {"sessions": len(sessions), "messages": 0, "prompt_tokens": 0,
              "completion_tokens": 0, "total_tokens": 0}
    for session in sessions:
        model = str(session.get("model") or "unknown")
        bucket = by_model.setdefault(model, {"sessions": 0, "messages": 0,
                                             "total_tokens": 0})
        bucket["sessions"] += 1
        for key in ("messages", "prompt_tokens", "completion_tokens", "total_tokens"):
            field = "message_count" if key == "messages" else key
            totals[key] += _as_int(session.get(field))
        bucket["messages"] += _as_int(session.get("message_count"))
        bucket["total_tokens"] += _as_int(session.get("total_tokens"))
    models = [{"model": name, **values} for name, values in sorted(
        by_model.items(), key=lambda item: item[1]["total_tokens"], reverse=True)]
    return {**totals, "by_model": models}


def _version() -> str:
    try:
        from . import __version__  # type: ignore
        return str(__version__)
    except Exception:
        return "unknown"


def collect_status(data_dir: Optional[Path] = None,
                   environ: Optional[Mapping[str, str]] = None,
                   started_at: Optional[float] = None) -> dict[str, Any]:
    """Snapshot for the status page and /api/status. Never includes keys."""
    data_dir = Path(data_dir) if data_dir is not None else resolve_data_dir(environ)
    hints = {} if environ is not None else _dotenv_hints()
    env: Mapping[str, str] = os.environ if environ is None else environ
    sessions = collect_sessions(data_dir)
    memory = collect_memory(data_dir)
    skills = collect_skills(data_dir)
    usage = collect_usage(sessions)
    return {
        "ok": True,
        "read_only": True,
        "version": _version(),
        "model": env.get("B3_MODEL") or hints.get("B3_MODEL") or "openrouter/free",
        "base_url": (env.get("B3_BASE_URL") or hints.get("B3_BASE_URL")
                     or "https://openrouter.ai/api/v1"),
        "api_key_set": bool(env.get("B3_API_KEY") or env.get("OPENAI_API_KEY")
                            or hints.get("api_key_set")),
        "python": platform_module.python_version(),
        "platform": " ".join(part for part in (
            platform_module.system(), platform_module.release(),
            platform_module.machine()) if part),
        "data_dir": str(data_dir),
        "counts": {"sessions": len(sessions), "memory": len(memory),
                   "skills": len(skills)},
        "usage": {key: usage[key] for key in
                  ("messages", "prompt_tokens", "completion_tokens", "total_tokens")},
        "uptime_seconds": (max(0, int(time.time() - started_at))
                           if started_at else 0),
    }


def collect_section(name: str, data_dir: Path,
                    environ: Optional[Mapping[str, str]] = None,
                    started_at: Optional[float] = None) -> Any:
    if name == "status":
        return collect_status(data_dir, environ, started_at)
    if name == "sessions":
        return {"sessions": collect_sessions(data_dir)}
    if name == "memory":
        return {"memory": collect_memory(data_dir)}
    if name == "skills":
        return {"skills": collect_skills(data_dir)}
    if name == "usage":
        return collect_usage(data_dir=data_dir)
    raise KeyError(name)


# ---------------------------------------------------------------------------
# HTML rendering (every dynamic value is escaped)
# ---------------------------------------------------------------------------

def _esc(value: Any) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _cards(cards: Iterable[tuple[str, Any, str]]) -> str:
    return '<section class="grid">' + "".join(
        f'<div class="card"><div class="label">{_esc(label)}</div>'
        f'<div class="value">{_esc(value)}</div>'
        f'<div class="hint">{_esc(hint)}</div></div>'
        for label, value, hint in cards) + "</section>"


def _table(headers: Sequence[str], rows: Sequence[Sequence[str]],
           table_id: str, empty: str) -> str:
    """Build a table; ``rows`` cells must already be escaped HTML."""
    if not rows:
        return f'<section class="panel"><p class="empty">{_esc(empty)}</p></section>'
    head = "".join(f"<th>{_esc(header)}</th>" for header in headers)
    body = "".join("<tr>" + "".join(f"<td>{cell}</td>" for cell in row) + "</tr>"
                   for row in rows)
    return (f'<div class="toolbar"><input type="search" data-filter="{table_id}" '
            f'placeholder="Filter..." aria-label="Filter table"></div>'
            f'<section class="panel"><table id="{table_id}"><thead><tr>{head}'
            f"</tr></thead><tbody>{body}</tbody></table></section>")


def _page(title: str, active: str, lede: str, body: str) -> str:
    content = f"<h2>{_esc(title)}</h2><p class=\"lede\">{_esc(lede)}</p>{body}"
    return render_shell(title, active, content)


def render_status_page(status: Mapping[str, Any]) -> str:
    counts = status.get("counts", {})
    key_badge = ('<span class="badge ok">API key configured</span>'
                 if status.get("api_key_set") else
                 '<span class="badge warn">No API key found</span>')
    body = _cards([
        ("B3 version", status.get("version", ""), "Installed package"),
        ("Model", status.get("model", ""), "Configured default"),
        ("Sessions", counts.get("sessions", 0), "Saved conversations"),
        ("Memory entries", counts.get("memory", 0), "Long-term facts"),
        ("Skills", counts.get("skills", 0), "Built-in and user"),
        ("Total tokens", f"{_as_int(status.get('usage', {}).get('total_tokens')):,}",
         "Across saved sessions"),
    ])
    rows = [
        ("API endpoint", f'<span class="mono">{_esc(status.get("base_url"))}</span>'),
        ("Credentials", key_badge + ' <span class="muted">(value never shown)</span>'),
        ("Python", _esc(status.get("python"))),
        ("Platform", _esc(status.get("platform"))),
        ("Data directory", f'<span class="mono">{_esc(status.get("data_dir"))}</span>'),
        ("Dashboard uptime", f"{_as_int(status.get('uptime_seconds'))} seconds"),
        ("Mode", "Read-only local dashboard"),
    ]
    body += _table(["Setting", "Value"], rows, "status-table", "No status available.")
    return _page("Status", "status",
                 "A snapshot of this B3 installation. Refresh to re-read local data.",
                 body)


def render_sessions_page(sessions: Sequence[Mapping[str, Any]]) -> str:
    rows = [(
        f"<strong>{_esc(item.get('title'))}</strong>"
        + (f'<div class="muted">{_esc(item.get("preview"))}</div>'
           if item.get("preview") and item.get("preview") != item.get("title") else ""),
        _esc(item.get("model") or "unknown"),
        _esc(item.get("message_count", 0)),
        f"{_as_int(item.get('total_tokens')):,}",
        _esc(item.get("updated_at")),
    ) for item in sessions]
    body = _cards([
        ("Saved sessions", len(sessions), "session.json and sessions/"),
        ("Messages", sum(_as_int(s.get("message_count")) for s in sessions),
         "All roles"),
        ("Total tokens", f"{sum(_as_int(s.get('total_tokens')) for s in sessions):,}",
         "Recorded usage"),
    ]) + _table(["Session", "Model", "Messages", "Tokens", "Updated"], rows,
                "sessions-table", "No saved sessions yet. Chat with B3 first.")
    return _page("Sessions", "sessions", "Saved conversations on this machine.", body)


def render_memory_page(memory: Sequence[Mapping[str, Any]]) -> str:
    rows = [(_esc(item.get("id")), _esc(item.get("text")),
             _esc(item.get("category") or "-"), _esc(item.get("created_at") or "-"))
            for item in memory]
    body = _cards([("Memory entries", len(memory), "Stored locally in memory.json")])
    body += _table(["#", "Memory", "Category", "Created"], rows, "memory-table",
                   "No memories saved yet. Use /remember inside B3.")
    return _page("Memory", "memory",
                 "Long-term facts B3 loads into context. Editing stays in the terminal.",
                 body)


def render_skills_page(skills: Sequence[Mapping[str, Any]]) -> str:
    rows = [(f"<strong>{_esc(item.get('name'))}</strong>"
             f'<div class="muted mono">{_esc(item.get("slug"))}</div>',
             _esc(item.get("description") or "No description."),
             f'<span class="badge">{_esc(item.get("source"))}</span>')
            for item in skills]
    user = sum(1 for item in skills if item.get("source") == "user")
    body = _cards([("Skills", len(skills), "Available to B3"),
                   ("User skills", user, "Override built-ins with the same folder"),
                   ("Built-in skills", len(skills) - user, "Shipped with B3")])
    body += _table(["Skill", "Description", "Source"], rows, "skills-table",
                   "No skills found.")
    return _page("Skills", "skills", "Skill folders B3 can load with /skill.", body)


def render_usage_page(usage: Mapping[str, Any]) -> str:
    models = usage.get("by_model") or []
    peak = max((_as_int(item.get("total_tokens")) for item in models), default=0)
    rows = []
    for item in models:
        tokens = _as_int(item.get("total_tokens"))
        width = round(100 * tokens / peak) if peak else 0
        rows.append((_esc(item.get("model")), _esc(item.get("sessions", 0)),
                     _esc(item.get("messages", 0)), f"{tokens:,}",
                     f'<div class="bar" aria-hidden="true"><i style="width:{width}%">'
                     "</i></div>"))
    body = _cards([
        ("Total tokens", f"{_as_int(usage.get('total_tokens')):,}", "All saved sessions"),
        ("Prompt tokens", f"{_as_int(usage.get('prompt_tokens')):,}", "Sent to the model"),
        ("Completion tokens", f"{_as_int(usage.get('completion_tokens')):,}",
         "Returned by the model"),
        ("Messages", _as_int(usage.get("messages")), "All roles"),
    ]) + _table(["Model", "Sessions", "Messages", "Tokens", "Share"], rows,
                "usage-table", "No usage recorded yet.")
    return _page("Usage", "usage",
                 "Token counts recorded in saved sessions; providers may bill differently.",
                 body)


def render_section_page(name: str, data: Any) -> str:
    if name == "status":
        return render_status_page(data)
    if name == "sessions":
        return render_sessions_page(data.get("sessions", []))
    if name == "memory":
        return render_memory_page(data.get("memory", []))
    if name == "skills":
        return render_skills_page(data.get("skills", []))
    if name == "usage":
        return render_usage_page(data)
    raise KeyError(name)


# ---------------------------------------------------------------------------
# HTTP server
# ---------------------------------------------------------------------------

def is_loopback_host(host: str) -> bool:
    """True only for localhost / loopback binds (empty host binds all)."""
    cleaned = (host or "").strip().strip("[]").lower()
    if cleaned == "localhost":
        return True
    try:
        return ipaddress.ip_address(cleaned).is_loopback
    except ValueError:
        return False


class DashboardServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True
    token: str = ""
    token_generated: bool = False
    data_dir: Path = Path(".")
    environ: Optional[Mapping[str, str]] = None
    started_at: float = 0.0


class _DashboardServerV6(DashboardServer):
    address_family = socket.AF_INET6


class DashboardHandler(BaseHTTPRequestHandler):
    server_version = "B3Dashboard"
    sys_version = ""

    # -- plumbing ---------------------------------------------------------
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        sys.stderr.write("b3-dashboard: %s\n" % (format % args))

    @property
    def _token(self) -> str:
        return str(getattr(self.server, "token", "") or "")

    def _presented_tokens(self, query: Mapping[str, list[str]]) -> list[str]:
        presented: list[str] = []
        authorization = self.headers.get("Authorization", "")
        if authorization.lower().startswith("bearer "):
            presented.append(authorization[7:].strip())
        header_token = self.headers.get("X-B3-Token", "").strip()
        if header_token:
            presented.append(header_token)
        presented.extend(value for value in query.get("token", []) if value)
        for part in self.headers.get("Cookie", "").split(";"):
            name, _, value = part.strip().partition("=")
            if name == COOKIE_NAME and value:
                presented.append(value)
        return presented

    def _authorized(self, query: Mapping[str, list[str]]) -> bool:
        expected = self._token
        if not expected:
            return True
        return any(secrets.compare_digest(candidate, expected)
                   for candidate in self._presented_tokens(query))

    def _send(self, status: int, body: bytes, content_type: str,
              query: Optional[Mapping[str, list[str]]] = None,
              extra: Optional[Mapping[str, str]] = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; img-src 'self' data:; "
                         "style-src 'self' 'unsafe-inline'; script-src 'self'; "
                         "base-uri 'none'; frame-ancestors 'none'")
        if self._token and query and self._token in query.get("token", []):
            self.send_header(
                "Set-Cookie",
                f"{COOKIE_NAME}={self._token}; Path=/; HttpOnly; SameSite=Strict")
        for key, value in (extra or {}).items():
            self.send_header(key, value)
        self.end_headers()
        if getattr(self, "command", "GET") != "HEAD":
            self.wfile.write(body)

    def _send_html(self, status: int, text: str,
                   query: Optional[Mapping[str, list[str]]] = None,                    extra: Optional[Mapping[str, str]] = None) -> None:
        self._send(status, text.encode("utf-8"), "text/html; charset=utf-8", query)

    def _send_json(self, status: int, payload: Any,
                   query: Optional[Mapping[str, list[str]]] = None,                    extra: Optional[Mapping[str, str]] = None) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self._send(status, body, "application/json; charset=utf-8", query, extra)

    # -- routes -----------------------------------------------------------
    def do_GET(self) -> None:
        split = urlsplit(self.path)
        path = unquote(split.path)
        if len(path) > 1:
            path = path.rstrip("/") or "/"
        query = parse_qs(split.query)
        if path == "/api/health":
            self._send_json(200, {"ok": True}, query)
            return
        if path == "/assets/app.css":
            self._send(200, CSS.encode("utf-8"), "text/css; charset=utf-8", query)
            return
        if path == "/assets/app.js":
            self._send(200, JS.encode("utf-8"),
                       "text/javascript; charset=utf-8", query)
            return
        if path == "/favicon.ico":
            self._send(204, b"", "image/x-icon", query)
            return
        is_page, is_api = path in PAGE_ROUTES, path in API_ROUTES
        if not (is_page or is_api):
            if path.startswith("/api/"):
                self._send_json(404, {"ok": False, "error": "not found"}, query)
            else:
                self._send_html(404, _page(
                    "Not found", "", "That dashboard page does not exist.",
                    '<p><a href="/">Back to status</a></p>'), query)
            return
        if not self._authorized(query):
            if is_api:
                self._send_json(401, {"ok": False, "error": "token required"}, query)
            else:
                message = ("That token was not accepted." if query.get("token")
                           else "")
                self._send_html(401, render_login(message), query)
            return
        name = PAGE_ROUTES.get(path) or API_ROUTES[path]
        data_dir = Path(getattr(self.server, "data_dir", resolve_data_dir()))
        data = collect_section(name, data_dir,
                               getattr(self.server, "environ", None),
                               getattr(self.server, "started_at", None) or None)
        if is_api:
            self._send_json(200, data, query)
        else:
            self._send_html(200, render_section_page(name, data), query)

    do_HEAD = do_GET

    def _method_not_allowed(self) -> None:
        self._send_json(405, {"ok": False, "error": "dashboard is read-only"},
                        extra={"Allow": "GET, HEAD"})

    do_POST = _method_not_allowed
    do_PUT = _method_not_allowed
    do_PATCH = _method_not_allowed
    do_DELETE = _method_not_allowed


def create_server(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
                  token: Optional[str] = None,
                  data_dir: Optional[Path] = None,
                  environ: Optional[Mapping[str, str]] = None) -> DashboardServer:
    """Create (but do not start) a dashboard server.

    A non-loopback bind always ends up token-protected: an explicit token
    wins, then ``B3_DASHBOARD_TOKEN``, then a generated token exposed as
    ``server.token`` with ``server.token_generated`` set.
    """
    env: Mapping[str, str] = os.environ if environ is None else environ
    resolved_token = (token or env.get(TOKEN_ENV, "") or "").strip()
    generated = False
    if not is_loopback_host(host) and not resolved_token:
        resolved_token = secrets.token_urlsafe(32)
        generated = True
    server_class = _DashboardServerV6 if ":" in host else DashboardServer
    server = server_class((host, int(port)), DashboardHandler)
    server.token = resolved_token
    server.token_generated = generated
    server.data_dir = (Path(data_dir) if data_dir is not None
                       else resolve_data_dir(env))
    server.environ = environ
    server.started_at = time.time()
    return server


def serve(host: str = DEFAULT_HOST, port: int = DEFAULT_PORT,
          token: Optional[str] = None, data_dir: Optional[Path] = None,
          open_browser: bool = False) -> int:
    """Serve until Ctrl+C. Returns a process exit code."""
    server = create_server(host, port, token, data_dir)
    actual_port = server.server_address[1]
    display_host = "127.0.0.1" if host in ("", "0.0.0.0", "::") else host
    if ":" in display_host and not display_host.startswith("["):
        display_host = f"[{display_host}]"
    url = f"http://{display_host}:{actual_port}/"
    print(f"B3 dashboard: {url}")
    if server.token_generated:
        print("Generated access token (keep it private):", server.token)
        print("Open the URL above and paste the token, or set "
              f"{TOKEN_ENV} to choose your own.")
    elif server.token:
        print("Token authentication is on for this dashboard.")
    else:
        print("Bound to localhost only; no token needed on this machine.")
    print("Press Ctrl+C to stop.")
    if open_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nB3 dashboard stopped.")
    finally:
        server.server_close()
    return 0


def main(argv: Optional[Sequence[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="b3 dashboard",
        description="Serve the read-only B3 local web dashboard.")
    parser.add_argument("--host", default=DEFAULT_HOST,
                        help="bind address (default: %(default)s, localhost only)")
    parser.add_argument("--port", type=int, default=DEFAULT_PORT,
                        help="port to listen on (default: %(default)s)")
    parser.add_argument("--token", default=None,
                        help="access token (default: $B3_DASHBOARD_TOKEN; "
                             "auto-generated for non-localhost binds)")
    parser.add_argument("--data-dir", default=None,
                        help="B3 data directory (default: per-user location)")
    parser.add_argument("--open", action="store_true", dest="open_browser",
                        help="open the dashboard in the default browser")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        parser.error("--port must be between 0 and 65535")
    return serve(args.host, args.port, args.token,
                 Path(args.data_dir) if args.data_dir else None,
                 args.open_browser)


if __name__ == "__main__":
    raise SystemExit(main())


# --- Hermes-parity dashboard sections (original B3 code): Cron, Logs,
# Config (masked), Gateway. Read-only like the rest of this dashboard;
# Hermes' editable config/chat are adapted to read-only for safety.
EXTRA_SECTIONS = ('cron', 'logs', 'config', 'gateway')
for _name in EXTRA_SECTIONS:
    PAGE_ROUTES['/' + _name] = _name
    API_ROUTES['/api/' + _name] = _name
def _dash_home():
    return Path(os.environ.get('B3_HOME') or Path.home() / '.b3')
def _read_json_file(path, default):
    try:
        return json.loads(Path(path).read_text(encoding='utf-8'))
    except Exception:
        return default
def load_cron():
    data = _read_json_file(_dash_home() / 'schedules.json', {})
    jobs = data.get('jobs') if isinstance(data, dict) else data
    return {'jobs': jobs or []}
def load_logs(limit=200):
    lines = []
    for path in sorted(_dash_home().glob('*.log'))[-5:]:
        try:
            tail = path.read_text(encoding='utf-8', errors='replace').splitlines()[-limit:]
        except OSError:
            continue
        lines.extend('%s: %s' % (path.name, ln) for ln in tail)
    return {'lines': [ln[:300] for ln in lines[-limit:]]}
def load_config_masked():
    keys = sorted(k for k in os.environ if k.startswith(('B3_', 'TELEGRAM_'))
                  or k.endswith(('_API_KEY', '_TOKEN')))
    return {'env': {k: ('set' if os.environ.get(k) else 'empty') for k in keys},
            'note': 'values are never shown; edit via CLI/env'}
def load_gateway():
    pairing = _read_json_file(_dash_home() / 'gateway_pairing.json', {})
    home = _read_json_file(_dash_home() / 'gateway_home.json', {})
    try:
        from .gateway import PLATFORMS
    except Exception:
        PLATFORMS = {}
    return {'platforms': PLATFORMS, 'home': home,
            'pairing_pending': len(pairing.get('pending') or {}),
            'pairing_approved': len(pairing.get('approved') or [])}
_EXTRA_LOADERS = {'cron': load_cron, 'logs': load_logs,
                  'config': load_config_masked, 'gateway': load_gateway}
_orig_collect_section = collect_section
def collect_section(name, *args, **kwargs):
    if name in _EXTRA_LOADERS:
        return _EXTRA_LOADERS[name]()
    return _orig_collect_section(name, *args, **kwargs)
_orig_render_section_body = lambda section, data=None: "<p>" + html.escape(str(data or section)) + "</p>"
def render_section_body(name, data, *args, **kwargs):
    if name in _EXTRA_LOADERS:
        pretty = html.escape(json.dumps(data, indent=2, default=str))
        return '<h2>%s</h2><pre>%s</pre>' % (html.escape(name.title()), pretty)
    return _orig_render_section_body(name, data, *args, **kwargs)
__all__ = list(globals().get('__all__', [])) + ['EXTRA_SECTIONS',
    'load_config_masked', 'load_cron', 'load_gateway', 'load_logs']
