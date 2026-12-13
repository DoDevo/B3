"""Conversation session: history, token usage, JSON persistence."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from .persistence import StateDB
from .platform_detect import data_dir


def default_session_path():
    return data_dir() / "session.json"


@dataclass
class Session:
    messages: list = field(default_factory=list)
    prompt_tokens: int = 0
    completion_tokens: int = 0
    total_tokens: int = 0

    def add(self, role, content):
        self.messages.append({"role": role, "content": content})

    def add_usage(self, usage):
        if not usage:
            return
        self.prompt_tokens += int(usage.get("prompt_tokens") or 0)
        self.completion_tokens += int(usage.get("completion_tokens") or 0)
        total = usage.get("total_tokens")
        if total is None:
            total = (usage.get("prompt_tokens") or 0) + (
                usage.get("completion_tokens") or 0)
        self.total_tokens += int(total or 0)

    def clear(self):
        """Forget the conversation, keeping any system prompt."""
        self.messages = [m for m in self.messages if m.get("role") == "system"]
        self.prompt_tokens = 0
        self.completion_tokens = 0
        self.total_tokens = 0

    def usage_text(self):
        return "\n".join([
            "Prompt tokens: " + str(self.prompt_tokens),
            "Completion tokens: " + str(self.completion_tokens),
            "Total tokens: " + str(self.total_tokens),
            "Messages: " + str(len(self.messages)),
        ])

    def history_text(self):
        visible = [m for m in self.messages if m.get("role") != "system"]
        if not visible:
            return "No messages yet."
        lines = []
        for message in visible:
            who = "You" if message.get("role") == "user" else "B3"
            lines.append(who + ": " + str(message.get("content", "")))
        return "\n".join(lines)

    def to_dict(self):
        return {
            "messages": self.messages,
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "total_tokens": self.total_tokens,
        }

    @classmethod
    def from_dict(cls, data):
        return cls(
            messages=list(data.get("messages") or []),
            prompt_tokens=int(data.get("prompt_tokens") or 0),
            completion_tokens=int(data.get("completion_tokens") or 0),
            total_tokens=int(data.get("total_tokens") or 0),
        )

    def save(self, path=None):
        StateDB().kv_set("session", {"messages": self.messages, "prompt_tokens": self.prompt_tokens, "completion_tokens": self.completion_tokens, "total_tokens": self.total_tokens})
        target = Path(path) if path else default_session_path()
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(
            json.dumps(self.to_dict(), indent=2), encoding="utf-8")
        return target

    @classmethod
    def load(cls, path=None):
        target = Path(path) if path else default_session_path()
        try:
            data = json.loads(target.read_text(encoding="utf-8"))
        except (FileNotFoundError, OSError, ValueError):
            return cls()
        return cls.from_dict(data)
