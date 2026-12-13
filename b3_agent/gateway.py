"""Optional messaging gateway for B3 (off by default).

Original B3 implementation by MD BIPLOB HOSSAIN. The first adapter is
Telegram long polling. The bot token comes only from the environment
(B3_TELEGRAM_TOKEN), never from the repository, and an allowlist of chat
IDs (B3_TELEGRAM_ALLOWLIST, comma separated) is required before B3 answers
anyone. The gateway reuses the same agent, memory, skills and approval
rules as the terminal. Start it with `B3 gateway`.
"""

from __future__ import annotations

import json
import os
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Set


@dataclass
class GatewayConfig:
    token: str = ""
    allowlist: Set[str] = field(default_factory=set)
    enabled: bool = False

    @classmethod
    def from_env(cls, env: Optional[Dict[str, str]] = None) -> "GatewayConfig":
        env = env if env is not None else os.environ
        token = env.get("B3_TELEGRAM_TOKEN", "").strip()
        allow = {part.strip() for part in env.get("B3_TELEGRAM_ALLOWLIST", "").split(",")
                 if part.strip()}
        enabled = env.get("B3_GATEWAY", "").strip().lower() in {"1", "on", "true", "yes"}
        return cls(token=token, allowlist=allow, enabled=enabled)

    def problems(self) -> List[str]:
        issues = []
        if not self.token:
            issues.append("B3_TELEGRAM_TOKEN is not set")
        if not self.allowlist:
            issues.append("B3_TELEGRAM_ALLOWLIST is empty (required)")
        return issues

    def status(self) -> str:
        issues = self.problems()
        state = "ready" if not issues else "not configured: " + "; ".join(issues)
        return (f"Gateway: Telegram long polling, {state}. "
                f"Allowlisted chats: {len(self.allowlist)}. Token: hidden.")


class TelegramAdapter:
    def __init__(self, config: GatewayConfig,
                 opener: Optional[Callable[..., Any]] = None) -> None:
        self.config = config
        self.opener = opener or urllib.request.urlopen
        self.offset = 0

    def _call(self, method: str, params: Dict[str, Any]) -> Any:
        url = f"https://api.telegram.org/bot{self.config.token}/{method}"
        data = urllib.parse.urlencode(params).encode("utf-8")
        request = urllib.request.Request(url, data=data, method="POST")
        with self.opener(request, timeout=35) as response:
            payload = json.loads(response.read().decode("utf-8"))
        if not payload.get("ok"):
            raise RuntimeError(f"Telegram {method} failed: {payload.get('description')}")
        return payload.get("result")

    def get_updates(self, timeout: int = 25) -> List[Dict[str, Any]]:
        result = self._call("getUpdates", {"offset": self.offset, "timeout": timeout})
        updates = list(result or [])
        for update in updates:
            self.offset = max(self.offset, int(update.get("update_id", 0)) + 1)
        return updates

    def send_message(self, chat_id: str, text: str) -> Any:
        # Telegram messages are capped at 4096 characters.
        chunks = [text[i:i + 4000] for i in range(0, len(text), 4000)] or [""]
        result = None
        for chunk in chunks:
            result = self._call("sendMessage", {"chat_id": chat_id, "text": chunk})
        return result

    def allowed(self, chat_id: Any) -> bool:
        return str(chat_id) in self.config.allowlist

    def handle_update(self, agent: Any, update: Dict[str, Any]) -> Optional[str]:
        message = update.get("message") or {}
        chat_id = (message.get("chat") or {}).get("id")
        text = (message.get("text") or "").strip()
        if chat_id is None or not text:
            return None
        if not self.allowed(chat_id):
            return None  # silently ignore strangers
        reply = agent.handle(text)
        self.send_message(str(chat_id), reply)
        return reply

    def run_polling(self, agent: Any, max_rounds: Optional[int] = None) -> int:
        problems = self.config.problems()
        if problems:
            raise RuntimeError("; ".join(problems))
        handled = 0
        rounds = 0
        while max_rounds is None or rounds < max_rounds:
            rounds += 1
            for update in self.get_updates():
                if self.handle_update(agent, update) is not None:
                    handled += 1
        return handled
