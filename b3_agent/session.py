"""Conversation session: history, usage, persistence, export (adapted from Hermes, renamed for B3).

Hermes-parity surface: timestamped session ids, unique sanitized titles,
source/model/cwd/parent-lineage metadata, pin/archive flags, turn undo/redo,
resume recap, and json/jsonl/markdown/html/trace/prompts-only export with
optional secret redaction. The JSON file remains the portable snapshot;
the SQLite StateDB mirror is written only for the default session path
(or an explicitly supplied db_path), never as a side effect of saving to
an unrelated custom path.

Adapted from NousResearch/hermes-agent gateway/session.py; Hermes
names renamed to B3.

MIT License. Copyright (c) 2025 Nous Research. Permission is hereby
granted, free of charge, to use, copy, modify, merge, publish,
distribute, sublicense and/or sell copies of the Software, subject to
including the copyright and permission notices in all copies or
substantial portions; the Software is provided "AS IS", without
warranty of any kind. Full text: hermes-agent LICENSE.
"""
from __future__ import annotations

import copy
import html as _html
import json
import os
import re
import secrets
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .platform_detect import data_dir

_SECRET = re.compile(
    r"(sk-[A-Za-z0-9_-]{12,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16}|"
    r"Bearer\s+\S+|(?:api[_ -]?key|access[_ -]?token|password|passwd|secret)"
    r"\s*[:=]\s*\S+)", re.I)
_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff\x00-\x1f\x7f]")


def default_session_path():
    return data_dir() / "session.json"


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def new_session_id(when=None):
    stamp = (when or datetime.now()).strftime("%Y%m%d_%H%M%S")
    return f"{stamp}_{secrets.token_hex(3)}"


def sanitize_title(title, limit=100):
    cleaned = " ".join(_INVISIBLE.sub("", str(title or "")).split())
    return cleaned[:max(0, int(limit))].strip()


def unique_title(title, taken):
    base = sanitize_title(title) or "Untitled session"
    existing = {sanitize_title(t).casefold() for t in (taken or [])}
    if base.casefold() not in existing:
        return base
    for number in range(2, 10000):
        candidate = sanitize_title(f"{base} #{number}")
        if candidate.casefold() not in existing:
            return candidate
    return base


def message_text(content):
    if content is None:
        return ""
    if isinstance(content, str):
        return content
    if isinstance(content, (list, tuple)):
        parts = []
        for part in content:
            if isinstance(part, dict):
                if part.get("type") in ("text", "input_text", "output_text") or "text" in part:
                    parts.append(str(part.get("text") or ""))
                elif part.get("type") in ("image_url", "image", "input_image"):
                    parts.append("[image]")
                else:
                    parts.append(f"[{part.get('type') or 'attachment'}]")
            else:
                parts.append(str(part))
        return "\n".join(p for p in parts if p)
    return str(content)


def redact_text(text):
    return _SECRET.sub("[REDACTED]", str(text or ""))


def _int(value):
    try:
        return max(0, int(float(value)))
    except (TypeError, ValueError):
        return 0


def _clean_messages(messages):
    cleaned = []
    for message in messages or []:
        if isinstance(message, dict):
            item = dict(message)
            item["role"] = str(item.get("role") or "user")
            item.setdefault("content", "")
            cleaned.append(item)
        elif message is not None:
            cleaned.append({"role": "user", "content": str(message)})
    return cleaned


@dataclass
class Session:
    messages: list = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0
    id: str = field(default_factory=new_session_id)
    title: str = ""
    source: str = "cli"
    model: str = ""
    cwd: str = ""
    parent_id: str = ""
    system_prompt: str = ""
    created_at: str = field(default_factory=_now)
    updated_at: str = ""
    ended_at: str = ""
    end_reason: str = ""
    pinned: bool = False
    archived: bool = False
    _redo: list = field(default_factory=list, repr=False, compare=False)

    def __post_init__(self):
        self.messages = _clean_messages(self.messages)
        self.prompt_tokens = _int(self.prompt_tokens)
        self.completion_tokens = _int(self.completion_tokens)
        self.total_tokens = max(
            _int(self.total_tokens), self.prompt_tokens + self.completion_tokens
        )
        self.title = sanitize_title(self.title)
        self.id = str(self.id or new_session_id())
        self.updated_at = self.updated_at or self.created_at

    def usage_text(self):
        return "Tokens: prompt=%s completion=%s total=%s" % (
            self.prompt_tokens,
            self.completion_tokens,
            self.total_tokens,
        )

    def __len__(self):
        return len(self.messages)

    def __iter__(self):
        return iter(list(self.messages))

    # -- conversation -----------------------------------------------------
    def add(self, role, content, **extra):
        message = {"role": str(role or "user"), "content": content}
        message.update(extra)
        message.setdefault("created_at", _now())
        self.messages.append(message)
        self._redo.clear()
        self.updated_at = _now()
        if not self.title and message["role"] == "user":
            words = message_text(content).split()
            if words:
                self.title = sanitize_title(" ".join(words[:7]))
        return message

    def add_usage(self, usage):
        if not isinstance(usage, dict):
            return
        prompt = _int(usage.get("prompt_tokens", usage.get("input_tokens")))
        completion = _int(usage.get("completion_tokens", usage.get("output_tokens")))
        total = _int(usage.get("total_tokens")) or prompt + completion
        self.prompt_tokens += prompt
        self.completion_tokens += completion
        self.total_tokens += total

    def clear(self, keep_system=True):
        self.messages = [m for m in self.messages if m.get("role") == "system"] \
            if keep_system else []
        self.prompt_tokens = self.completion_tokens = self.total_tokens = 0
        self._redo.clear()
        self.updated_at = _now()

    def rename(self, title, taken=()):
        self.title = unique_title(title, taken)
        self.updated_at = _now()
        return self.title

    def end(self, reason="done"):
        self.ended_at, self.end_reason = _now(), str(reason or "done")
        self.updated_at = self.ended_at

    def fork(self, title=""):
        child = Session(messages=copy.deepcopy(self.messages), source=self.source,
                        model=self.model, cwd=self.cwd, parent_id=self.id,
                        system_prompt=self.system_prompt,
                        title=title or (f"{self.title} (fork)" if self.title else ""))
        return child

    def undo_last_turn(self):
        """Remove the last user turn and everything after it (Hermes /undo)."""
        for index in range(len(self.messages) - 1, -1, -1):
            if self.messages[index].get("role") == "user":
                removed = self.messages[index:]
                self.messages = self.messages[:index]
                self._redo.append(removed)
                self.updated_at = _now()
                return removed
        return []

    def redo(self):
        if not self._redo:
            return []
        restored = self._redo.pop()
        self.messages.extend(restored)
        self.updated_at = _now()
        return restored

    def retry_prompt(self):
        """Undo the last turn and return its user text for /retry."""
        removed = self.undo_last_turn()
        return message_text(removed[0].get("content")) if removed else ""

    def history_text(self, limit=None):
        labels = {"user": "You", "assistant": "B3", "system": "System",
                  "tool": "Tool"}
        rows = self.messages[-int(limit):] if limit else self.messages
        lines = []
        for message in rows:
            role = str(message.get("role") or "user")
            text = message_text(message.get("content"))
            if message.get("tool_calls"):
                names = ", ".join(str((c.get("function") or {}).get("name") or "tool")
                                   if isinstance(c, dict) else "tool"
                                   for c in message["tool_calls"])
                text = (text + f"\n[tool calls: {names}]").strip()
            lines.append(f"{labels.get(role, role.title())}: {text}")
        return "\n\n".join(lines)

    def recap(self, exchanges=10):
        visible = [m for m in self.messages if m.get("role") in ("user", "assistant")]
        shown = visible[-max(1, int(exchanges)) * 2:]
        lines = []
        if len(visible) > len(shown):
            lines.append(f"... {len(visible) - len(shown)} earlier messages ...")
        for message in shown:
            cap = 300 if message["role"] == "user" else 200
            text = " ".join(message_text(message.get("content")).split())
            if len(text) > cap:
                text = text[:cap - 1].rstrip() + "…"
            marker = "●" if message["role"] == "user" else "◆"
            lines.append(f"{marker} {text}")
        return "\n".join(lines)

    # -- serialization ------------------------------------------------------
    def to_dict(self):
        return {"id": self.id, "title": self.title, "source": self.source,
                "model": self.model, "cwd": self.cwd, "parent_id": self.parent_id,
                "system_prompt": self.system_prompt,
                "created_at": self.created_at, "updated_at": self.updated_at,
                "ended_at": self.ended_at, "end_reason": self.end_reason,
                "pinned": bool(self.pinned), "archived": bool(self.archived),
                "messages": copy.deepcopy(self.messages),
                "prompt_tokens": self.prompt_tokens,
                "completion_tokens": self.completion_tokens,
                "total_tokens": self.total_tokens}

    @classmethod
    def from_dict(cls, data):
        if isinstance(data, list):
            data = {"messages": data}
        if not isinstance(data, dict):
            return cls()
        usage = data.get("usage") if isinstance(data.get("usage"), dict) else {}
        return cls(
            messages=data.get("messages") or [],
            prompt_tokens=data.get("prompt_tokens", usage.get("prompt_tokens", 0)),
            completion_tokens=data.get("completion_tokens",
                                       usage.get("completion_tokens", 0)),
            total_tokens=data.get("total_tokens", usage.get("total_tokens", 0)),
            id=str(data.get("id") or data.get("session_id") or new_session_id()),
            title=data.get("title") or "", source=str(data.get("source") or "cli"),
            model=str(data.get("model") or ""), cwd=str(data.get("cwd") or ""),
            parent_id=str(data.get("parent_id") or data.get("parent_session_id") or ""),
            system_prompt=str(data.get("system_prompt") or ""),
            created_at=str(data.get("created_at") or data.get("started_at") or _now()),
            updated_at=str(data.get("updated_at") or ""),
            ended_at=str(data.get("ended_at") or ""),
            end_reason=str(data.get("end_reason") or ""),
            pinned=bool(data.get("pinned")), archived=bool(data.get("archived")))

    def save(self, path=None, db_path=None):
        target = Path(path) if path else default_session_path()
        self.updated_at = _now()
        target.parent.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=str(target.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(self.to_dict(), handle, ensure_ascii=False, indent=2)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, target)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise
        if db_path is not None or target == default_session_path():
            try:
                from .persistence import StateDB
                db = StateDB(db_path) if db_path else StateDB()
                try:
                    db.save_session(self.to_dict())
                finally:
                    db.close()
            except Exception:
                pass  # JSON snapshot above is the portable record
        return target

    @classmethod
    def load(cls, path=None):
        target = Path(path) if path else default_session_path()
        try:
            return cls.from_dict(json.loads(target.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return cls()

    # -- export -------------------------------------------------------------
    def export(self, fmt="json", redact=False, only_user_prompts=False):
        fmt = str(fmt or "json").lower()
        data = self.to_dict()
        if only_user_prompts:
            prompts = [{"session_id": self.id, "index": i,
                        "created_at": m.get("created_at", ""),
                        "text": message_text(m.get("content"))}
                       for i, m in enumerate(self.messages) if m.get("role") == "user"]
            if fmt in ("md", "markdown", "qmd"):
                out = "\n\n".join(p["text"] for p in prompts)
            else:
                out = "\n".join(json.dumps(p, ensure_ascii=False) for p in prompts)
            return redact_text(out) if redact else out
        if fmt == "json":
            out = json.dumps(data, ensure_ascii=False, indent=2)
        elif fmt == "jsonl":
            out = json.dumps(data, ensure_ascii=False)
        elif fmt in ("md", "markdown", "qmd"):
            lines = [f"# {self.title or 'B3 session'}", "",
                     f"- Session: {self.id}", f"- Created: {self.created_at}",
                     f"- Source: {self.source}", ""]
            for message in self.messages:
                lines += [f"## {message.get('role', 'user')}", "",
                          message_text(message.get("content")), ""]
            out = "\n".join(lines)
        elif fmt == "html":
            rows = "".join(
                f"<section class='{ _html.escape(str(m.get('role','user')), quote=True)}'>"
                f"<h2>{_html.escape(str(m.get('role','user')))}</h2>"
                f"<pre>{_html.escape(message_text(m.get('content')))}</pre></section>"
                for m in self.messages)
            out = ("<!doctype html><meta charset='utf-8'>"
                   f"<title>{_html.escape(self.title or 'B3 session')}</title>"
                   f"<h1>{_html.escape(self.title or 'B3 session')}</h1>{rows}")
        elif fmt == "trace":
            out = "\n".join(json.dumps(
                {"type": m.get("role"), "session_id": self.id,
                 "timestamp": m.get("created_at", ""),
                 "message": {"role": m.get("role"),
                             "content": message_text(m.get("content"))}},
                ensure_ascii=False) for m in self.messages)
            redact = True  # traces are meant to leave the machine
        else:
            raise ValueError(f"unsupported session export format {fmt!r}")
        return redact_text(out) if redact else out

    @classmethod
    def import_text(cls, text):
        stripped = str(text or "").strip()
        if not stripped:
            return cls()
        try:
            return cls.from_dict(json.loads(stripped))
        except ValueError:
            first = stripped.splitlines()[0]
            return cls.from_dict(json.loads(first))


# -- prune / reload (split 3/5; adapted from Hermes session pruning,
# renamed for B3; MIT, see NOTICE.md) ------------------------------------
def prune_sessions(db=None, older_than_days=90, keep=0, dry_run=False, **kw):
    """Prune old unpinned sessions, keeping pinned and the newest ``keep``.

    ``db`` may be a StateDB, a database path, or None for the default
    store. ``keep_recent`` is accepted as an alias for ``keep`` (the
    test_lane6 name). Returns the pruned session ids; with ``dry_run``
    nothing is deleted and the would-be-pruned ids are returned.
    """
    if "keep_recent" in kw:
        keep = kw.pop("keep_recent")
    if kw:
        raise TypeError("unexpected arguments: " + ", ".join(sorted(kw)))
    if db is not None and hasattr(db, "prune_sessions"):
        return db.prune_sessions(
            older_than_days=older_than_days, keep=keep, dry_run=dry_run)
        from .persistence import StateDB
        store = StateDB(db) if db else StateDB()
        try:
            return store.prune_sessions(
                older_than_days=older_than_days, keep=keep, dry_run=dry_run)
        finally:
            store.close()


def _session_reload(self, store=None):
    """Reload this session in place from ``store``; no-op without a loader."""
    loader = getattr(store, "get_session", None) or getattr(
        store, "load_session", None)
    if loader is None:
        return self
    fresh = loader(self.id)
    if fresh is None:
        return self
    data = fresh.to_dict() if hasattr(fresh, "to_dict") else dict(fresh)
    for key, value in data.items():
        if hasattr(self, key):
            setattr(self, key, value)
    self.__post_init__()
    return self


Session.reload = _session_reload
