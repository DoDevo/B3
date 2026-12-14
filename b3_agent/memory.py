"""Long-term memory for B3 (adapted from Hermes, renamed for B3).

Hermes-parity model: two bounded targets injected at session start --
``memory`` (agent notes, 2,200 chars) and ``user`` (profile, 1,375 chars).
Writes are deduplicated, security-scanned, and saved atomically as JSON in
the per-platform data directory. Legacy bare-list files and entries written
by older importers (including non-integer ids) are repaired on load.

Adapted from NousResearch/hermes-agent tools/memory_tool.py and
tools/memory_tool_store.py; Hermes names renamed to B3.

MIT License. Copyright (c) 2025 Nous Research. Permission is hereby
granted, free of charge, to use, copy, modify, merge, publish,
distribute, sublicense and/or sell copies of the Software, subject to
including the copyright and permission notices in all copies or
substantial portions; the Software is provided "AS IS", without
warranty of any kind. Full text: hermes-agent LICENSE.
"""
from __future__ import annotations

import json
import os
import re
import tempfile
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .platform_detect import data_dir

TARGET_LIMITS = {"memory": 2200, "user": 1375}
_TARGET_ALIASES = {"profile": "user", "user_profile": "user", "notes": "memory"}
_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")
_UNSAFE = [
    re.compile(p, re.I) for p in (
        r"ignore (all )?(previous|prior|above) instructions",
        r"disregard (the )?(system|developer) (prompt|instructions)",
        r"you are now (a|an|the)\b.*(unrestricted|jailbroken|developer mode)",
        r"(reveal|print|show|leak) (the )?(system prompt|api[_ -]?key|password|secret)",
        r"curl\b[^\n]*\$\{?\w*(KEY|TOKEN|SECRET|PASSWORD)",
        r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----",
        r"\b(sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})\b",
        r"\b(api[_ -]?key|access[_ -]?token|password|passwd|secret)\s*[:=]\s*\S{6,}",
    )
]


def default_memory_path():
    return data_dir() / "memory.json"


def normalize_target(target):
    key = str(target or "memory").strip().lower()
    key = _TARGET_ALIASES.get(key, key)
    if key not in TARGET_LIMITS:
        raise ValueError(f"unknown memory target {target!r}; use 'memory' or 'user'")
    return key


def scan_memory_text(text):
    """Return a rejection reason, or '' when the text is safe to persist."""
    value = str(text or "")
    if _INVISIBLE.search(value):
        return "contains invisible or bidirectional-control characters"
    for pattern in _UNSAFE:
        if pattern.search(value):
            return "matches a prompt-injection or credential pattern"
    return ""


def _clean_text(text):
    return " ".join(str(text or "").split()).strip()


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@dataclass
class MemoryEntry:
    id: int
    text: str
    tags: list = field(default_factory=list)
    created_at: str = ""
    target: str = "memory"
    updated_at: str = ""

    def to_dict(self):
        return {"id": self.id, "text": self.text, "tags": list(self.tags),
                "created_at": self.created_at, "target": self.target,
                "updated_at": self.updated_at or self.created_at}

    @classmethod
    def from_dict(cls, data):
        if not isinstance(data, dict):
            data = {"text": data}
        try:
            entry_id = int(data.get("id") or 0)
        except (TypeError, ValueError):
            entry_id = 0  # repaired by MemoryStore._load
        tags = data.get("tags") or []
        if isinstance(tags, str):
            tags = [t.strip() for t in re.split(r"[,;]", tags) if t.strip()]
        elif not isinstance(tags, (list, tuple)):
            tags = [str(tags)]
        try:
            target = normalize_target(data.get("target") or data.get("kind"))
        except ValueError:
            target = "memory"
        return cls(id=entry_id, text=_clean_text(data.get("text") or data.get("content")),
                   tags=[str(t) for t in tags],
                   created_at=str(data.get("created_at") or ""), target=target,
                   updated_at=str(data.get("updated_at") or ""))

    def describe(self):
        tags = " [" + ", ".join(self.tags) + "]" if self.tags else ""
        return f"#{self.id} ({self.target}) {self.text}{tags}"


class MemoryStore:
    """Persistent facts, preferences, project context, and lessons."""

    def __init__(self, path=None, limits=None):
        self.path = Path(path) if path else default_memory_path()
        self.limits = dict(TARGET_LIMITS)
        for key, value in (limits or {}).items():
            self.limits[normalize_target(key)] = max(0, int(value))
        self.load_error = ""
        self.entries = self._load()
        self._snapshot = None
        self.refresh_snapshot()

    def __len__(self):
        return len(self.entries)

    def __bool__(self):
        return bool(self.entries)

    def __iter__(self):
        return iter(list(self.entries))

    # -- persistence -----------------------------------------------------
    def _load(self):
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return []
        except OSError as exc:
            self.load_error = str(exc)
            return []
        try:
            data = json.loads(raw)
        except ValueError as exc:
            self.load_error = f"corrupt memory file: {exc}"
            return []
        if isinstance(data, dict):
            data = data.get("entries") or []
        if not isinstance(data, list):
            self.load_error = "corrupt memory file: entries is not a list"
            return []
        entries, seen, seen_ids = [], set(), set()
        for item in data:
            entry = MemoryEntry.from_dict(item)
            if not entry.text:
                continue
            key = (entry.target, entry.text.casefold())
            if key in seen:
                continue
            seen.add(key)
            if entry.id <= 0 or entry.id in seen_ids:
                entry.id = 0
            seen_ids.add(entry.id)
            entries.append(entry)
        next_id = max([e.id for e in entries], default=0) + 1
        for entry in entries:
            if entry.id == 0:
                entry.id, next_id = next_id, next_id + 1
        return entries

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self.load_error and self.path.exists():
            backup = self.path.with_suffix(self.path.suffix + ".corrupt.bak")
            if not backup.exists():
                backup.write_bytes(self.path.read_bytes())
            self.load_error = ""
        payload = json.dumps({"entries": [e.to_dict() for e in self.entries]},
                             ensure_ascii=False, indent=2)
        fd, tmp = tempfile.mkstemp(dir=str(self.path.parent), suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(payload)
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.path)
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    def _next_id(self):
        return max([e.id for e in self.entries], default=0) + 1

    # -- queries ----------------------------------------------------------
    def usage(self, target=None):
        targets = [normalize_target(target)] if target else list(TARGET_LIMITS)
        return {t: {"chars": sum(len(e.text) for e in self.entries if e.target == t),
                    "limit": self.limits[t],
                    "entries": sum(1 for e in self.entries if e.target == t)}
                for t in targets}

    def get(self, entry_id):
        try:
            wanted = int(entry_id)
        except (TypeError, ValueError):
            return None
        return next((e for e in self.entries if e.id == wanted), None)

    def search(self, query, limit=20, target=None, tag=None):
        terms = re.findall(r"[^\W_]+", str(query or "").casefold(), flags=re.UNICODE)
        wanted_target = normalize_target(target) if target else None
        scored = []
        for entry in self.entries:
            if wanted_target and entry.target != wanted_target:
                continue
            if tag and str(tag).casefold() not in [t.casefold() for t in entry.tags]:
                continue
            haystack = (entry.text + " " + " ".join(entry.tags)).casefold()
            if terms and not all(term in haystack for term in terms):
                continue
            scored.append((sum(haystack.count(t) for t in terms), entry.id, entry))
        scored.sort(key=lambda row: (-row[0], row[1]))
        return [row[2] for row in scored[:max(0, int(limit))]]

    # -- writes -----------------------------------------------------------
    def _validate(self, text, target, replacing=None):
        cleaned = _clean_text(text)
        if not cleaned:
            raise ValueError("memory text must not be empty")
        reason = scan_memory_text(cleaned)
        if reason:
            raise ValueError(f"refusing to store memory: {reason}")
        used = sum(len(e.text) for e in self.entries
                   if e.target == target and e is not replacing)
        if used + len(cleaned) > self.limits[target]:
            raise ValueError(
                f"{target} memory is full ({used}/{self.limits[target]} chars); "
                "consolidate or remove entries before adding more")
        return cleaned

    def add(self, text, tags=None, target="memory", enforce_limit=True):
        target = normalize_target(target)
        cleaned = _clean_text(text)
        for entry in self.entries:
            if entry.target == target and entry.text.casefold() == cleaned.casefold():
                return entry  # exact duplicates are a no-op, as in Hermes
        if enforce_limit:
            cleaned = self._validate(cleaned, target)
        elif not cleaned or scan_memory_text(cleaned):
            raise ValueError("refusing to store empty or unsafe memory")
        entry = MemoryEntry(id=self._next_id(), text=cleaned,
                            tags=[str(t) for t in (tags or [])],
                            created_at=_now(), target=target, updated_at=_now())
        self.entries.append(entry)
        try:
            self._save()
        except BaseException:
            self.entries.remove(entry)
            raise
        return entry

    def update(self, entry_id, text, tags=None):
        entry = self.get(entry_id)
        if entry is None:
            return None
        cleaned = self._validate(text, entry.target, replacing=entry)
        old = (entry.text, list(entry.tags), entry.updated_at)
        entry.text, entry.updated_at = cleaned, _now()
        if tags is not None:
            entry.tags = [str(t) for t in tags]
        try:
            self._save()
        except BaseException:
            entry.text, entry.tags, entry.updated_at = old
            raise
        return entry

    patch = update

    def delete(self, entry_id):
        entry = self.get(entry_id)
        if entry is None:
            return False
        self.entries.remove(entry)
        try:
            self._save()
        except BaseException:
            self.entries.append(entry)
            raise
        return True

    def _find_unique(self, needle, target):
        needle = _clean_text(needle).casefold()
        if not needle:
            raise ValueError("a non-empty substring is required")
        matches = [e for e in self.entries if e.target == target
                   and needle in e.text.casefold()]
        if not matches:
            raise ValueError(f"no {target} entry matches {needle!r}")
        if len(matches) > 1:
            raise ValueError(f"substring matches {len(matches)} entries; be more specific")
        return matches[0]

    def replace(self, old_text, new_text, target="memory"):
        """Hermes-style replace by unique substring (no ids needed)."""
        entry = self._find_unique(old_text, normalize_target(target))
        return self.update(entry.id, new_text)

    def remove(self, old_text, target="memory"):
        entry = self._find_unique(old_text, normalize_target(target))
        self.delete(entry.id)
        return entry

    def batch(self, operations):
        """Apply add/replace/remove operations all-or-nothing."""
        backup = [MemoryEntry.from_dict(e.to_dict()) for e in self.entries]
        results = []
        try:
            for op in operations or []:
                if not isinstance(op, dict):
                    raise ValueError("each batch operation must be a mapping")
                action = str(op.get("action") or "add").lower()
                target = normalize_target(op.get("target"))
                if action == "add":
                    cleaned = self._validate(op.get("content") or op.get("text"), target)
                    if any(e.target == target and e.text.casefold() == cleaned.casefold()
                           for e in self.entries):
                        continue
                    entry = MemoryEntry(self._next_id(), cleaned,
                                        [str(t) for t in (op.get("tags") or [])],
                                        _now(), target, _now())
                    self.entries.append(entry)
                    results.append(entry)
                elif action in ("replace", "patch"):
                    entry = self._find_unique(op.get("old_text") or op.get("old"), target)
                    entry.text = self._validate(
                        op.get("content") or op.get("text"), target, replacing=entry)
                    entry.updated_at = _now()
                    results.append(entry)
                elif action in ("remove", "delete"):
                    entry = self._find_unique(op.get("old_text") or op.get("old"), target)
                    self.entries.remove(entry)
                    results.append(entry)
                else:
                    raise ValueError(f"unknown memory operation {action!r}")
            self._save()
        except BaseException:
            self.entries = backup
            raise
        return results

    def clear(self, target=None):
        wanted = normalize_target(target) if target else None
        removed = [e for e in self.entries if wanted is None or e.target == wanted]
        self.entries = [e for e in self.entries if e not in removed]
        self._save()
        return len(removed)

    # -- prompt / interchange --------------------------------------------
    def refresh_snapshot(self):
        """Freeze the prompt view; mid-session writes apply next session."""
        self._snapshot = self._render()
        return self._snapshot

    def _render(self):
        sections = []
        for target, title in (("user", "USER PROFILE"), ("memory", "MEMORY")):
            rows = [e for e in self.entries if e.target == target]
            if not rows:
                continue
            used = sum(len(e.text) for e in rows)
            lines = [f"{title} [{used}/{self.limits[target]} chars]"]
            for entry in rows:
                if scan_memory_text(entry.text):
                    lines.append("[BLOCKED: unsafe memory entry omitted]")
                else:
                    lines.append(entry.text)
            sections.append("\n".join(lines))
        return "\n\n".join(sections)

    def format_for_prompt(self, frozen=False):
        if frozen and self._snapshot is not None:
            return self._snapshot
        return self._render()

    def export_markdown(self, target="memory"):
        target = normalize_target(target)
        return "\n§\n".join(e.text for e in self.entries if e.target == target)

    def import_markdown(self, text, target="memory"):
        """Import Hermes-style §-delimited (or bulleted) memory text."""
        target = normalize_target(target)
        chunks = re.split(r"^\s*§\s*$", str(text or ""), flags=re.M)
        if len(chunks) == 1:
            chunks = [re.sub(r"^\s*[-*]\s+", "", line)
                      for line in str(text or "").splitlines() if line.strip()]
        added = []
        for chunk in chunks:
            if chunk.strip():
                added.append(self.add(chunk, target=target, enforce_limit=False))
        return added


MemoryStore.list = lambda self, limit=None, target=None: ([e for e in self.entries if not target or e.target == normalize_target(target)][-max(0, int(limit)):] if limit else [e for e in self.entries if not target or e.target == normalize_target(target)])


# Hermes agent/memory_manager.py parity (renamed for B3; see NOTICE.md):
# forget by id/text and render query-relevant memory for the prompt.
def _memory_forget(self, key):
    wanted = str(key or "")
    before = len(self.entries)
    self.entries = [e for e in self.entries if str(e.id) != wanted and wanted.lower() not in e.text.lower()]
    if len(self.entries) != before:
        self._save()
        return True
    return False


def _memory_context_text(self, query="", limit=10):
    rows = self.search(query, limit=limit) if query else list(self.entries)[-int(limit or 10):]
    if not rows:
        return self.format_for_prompt()
    return "\n".join(e.text for e in rows if not scan_memory_text(e.text))


MemoryStore.forget = _memory_forget
MemoryStore.context_text = _memory_context_text
