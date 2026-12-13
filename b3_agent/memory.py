"""Long-term memory for B3.

Stored locally as JSON in the per-platform data directory
(Windows %APPDATA%\\B3, Linux/Termux ~/.local/share/b3, macOS
~/Library/Application Support/B3). Memory never leaves the device
except as context sent to the user's own configured API, and it
survives upgrades because it lives outside the repository.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

from .platform_detect import data_dir


def default_memory_path():
    return data_dir() / "memory.json"


@dataclass
class MemoryEntry:
    id: int
    text: str
    tags: list = field(default_factory=list)
    created_at: str = ""

    def to_dict(self):
        return {"id": self.id, "text": self.text, "tags": self.tags,
                "created_at": self.created_at}

    @classmethod
    def from_dict(cls, data):
        return cls(id=int(data.get("id") or 0), text=str(data.get("text") or ""),
                   tags=list(data.get("tags") or []),
                   created_at=str(data.get("created_at") or ""))

    def describe(self):
        tags = " [" + ", ".join(self.tags) + "]" if self.tags else ""
        return "#" + str(self.id) + " " + self.text + tags


class MemoryStore:
    """Persistent facts, preferences, project context, and lessons."""

    def __init__(self, path=None):
        self.path = Path(path) if path else default_memory_path()
        self.entries = self._load()

    def _load(self):
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, ValueError):
            return []
        if isinstance(data, dict):
            data = data.get("entries") or []
        return [MemoryEntry.from_dict(item) for item in data]

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"entries": [entry.to_dict() for entry in self.entries]}
        self.path.write_text(json.dumps(payload, indent=2), encoding="utf-8")

    def __len__(self):
        return len(self.entries)

    def add(self, text, tags=None):
        text = str(text).strip()
        if not text:
            raise ValueError("Nothing to remember")
        next_id = max([entry.id for entry in self.entries], default=0) + 1
        entry = MemoryEntry(
            id=next_id, text=text, tags=list(tags or []),
            created_at=datetime.now(timezone.utc).isoformat(timespec="seconds"))
        self.entries.append(entry)
        self._save()
        return entry

    def list(self, limit=None):
        entries = list(reversed(self.entries))
        return entries[:limit] if limit else entries

    def search(self, query, limit=20):
        words = [word for word in re.findall(r"[a-z0-9]+", str(query).lower())
                 if len(word) > 2]
        if not words:
            return self.list(limit=limit)
        scored = []
        for entry in self.entries:
            haystack = (entry.text + " " + " ".join(entry.tags)).lower()
            score = sum(1 for word in words if word in haystack)
            if score:
                scored.append((score, entry.id, entry))
        scored.sort(key=lambda item: (item[0], item[1]), reverse=True)
        return [entry for _score, _id, entry in scored[:limit]]

    def forget(self, entry_id):
        try:
            entry_id = int(entry_id)
        except (TypeError, ValueError):
            return False
        before = len(self.entries)
        self.entries = [e for e in self.entries if e.id != entry_id]
        if len(self.entries) == before:
            return False
        self._save()
        return True

    def clear(self):
        count = len(self.entries)
        self.entries = []
        self._save()
        return count

    def export_markdown(self):
        lines = ["# B3 memory", ""]
        if not self.entries:
            lines.append("(no memories yet)")
        for entry in self.entries:
            tags = " [" + ", ".join(entry.tags) + "]" if entry.tags else ""
            when = " (" + entry.created_at + ")" if entry.created_at else ""
            lines.append("- #" + str(entry.id) + " " + entry.text + tags + when)
        return "\n".join(lines) + "\n"

    def context_text(self, query="", limit=10, max_chars=2000):
        """Recent + keyword-matched memories for the system context."""
        chosen = []
        seen = set()
        candidates = self.search(query, limit=limit) if query else []
        candidates = candidates + self.list(limit=limit)
        for entry in candidates:
            if entry.id in seen:
                continue
            seen.add(entry.id)
            chosen.append(entry)
            if len(chosen) >= limit:
                break
        if not chosen:
            return ""
        lines = ["What B3 remembers about the user and their work:"]
        for entry in chosen:
            lines.append("- " + entry.text)
        return "\n".join(lines)[:max_chars]
