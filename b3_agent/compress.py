"""Context compression and token-budget helpers for B3.

Original B3 implementation by MD BIPLOB HOSSAIN. When a conversation grows
long, older turns are replaced by one summary message so the model keeps the
thread without resending every word. Summaries come from the configured API
when available and fall back to a local extractive trim when it is not, so
/compress also works offline.
"""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional, Tuple

Message = Dict[str, Any]

SUMMARY_PREFIX = "Summary of earlier conversation (compressed by B3):"


def estimate_tokens(text: str) -> int:
    """Rough token estimate: about four characters per token."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def messages_tokens(messages: List[Message]) -> int:
    total = 0
    for message in messages:
        content = message.get("content") or ""
        if isinstance(content, list):
            content = " ".join(str(part.get("text", "")) for part in content if isinstance(part, dict))
        total += estimate_tokens(str(content)) + 4
    return total


def budget_status(used_tokens: int, budget_tokens: int) -> Dict[str, Any]:
    """Describe usage against a budget; budget <= 0 means unlimited."""
    if budget_tokens <= 0:
        return {"used": used_tokens, "budget": 0, "percent": 0.0, "level": "ok",
                "message": f"{used_tokens} tokens used (no budget set)"}
    percent = round(100.0 * used_tokens / budget_tokens, 1)
    if percent >= 100:
        level = "over"
    elif percent >= 80:
        level = "warn"
    else:
        level = "ok"
    message = f"{used_tokens}/{budget_tokens} tokens ({percent}%)"
    if level == "warn":
        message += " - approaching budget; consider /compress"
    elif level == "over":
        message += " - over budget; run /compress or raise B3_TOKEN_BUDGET"
    return {"used": used_tokens, "budget": budget_tokens, "percent": percent,
            "level": level, "message": message}


def _plain(message: Message) -> str:
    content = message.get("content") or ""
    if isinstance(content, list):
        content = " ".join(str(p.get("text", "")) for p in content if isinstance(p, dict))
    return str(content).strip()


def extractive_summary(messages: List[Message], limit: int = 1200) -> str:
    """Local fallback summary: first sentence of each older turn."""
    lines: List[str] = []
    for message in messages:
        role = message.get("role", "user")
        if role == "system":
            continue
        text = re.sub(r"\s+", " ", _plain(message))
        if not text:
            continue
        first = re.split(r"(?<=[.!?])\s", text, maxsplit=1)[0]
        lines.append(f"- {role}: {first[:200]}")
    summary = "\n".join(lines)
    if len(summary) > limit:
        summary = summary[:limit].rsplit("\n", 1)[0] + "\n- ..."
    return summary or "(no earlier content)"


def summarise(messages: List[Message],
              summariser: Optional[Callable[[List[Message]], str]] = None) -> Tuple[str, str]:
    """Return (summary, source) where source is 'api' or 'local'."""
    if summariser is not None:
        try:
            text = (summariser(messages) or "").strip()
            if text:
                return text, "api"
        except Exception:
            pass
    return extractive_summary(messages), "local"


def compress_messages(messages: List[Message], keep_recent: int = 6,
                      summariser: Optional[Callable[[List[Message]], str]] = None
                      ) -> Tuple[List[Message], Dict[str, Any]]:
    """Replace older turns with one summary message.

    System messages and the most recent ``keep_recent`` messages are kept
    verbatim. Returns (new_messages, report). If there is nothing worth
    compressing, the original list is returned with report['changed']=False.
    """
    keep_recent = max(1, keep_recent)
    system = [m for m in messages if m.get("role") == "system"]
    rest = [m for m in messages if m.get("role") != "system"]
    if len(rest) <= keep_recent + 1:
        return list(messages), {"changed": False, "before_tokens": messages_tokens(messages),
                                "after_tokens": messages_tokens(messages), "source": "none",
                                "removed": 0}
    older, recent = rest[:-keep_recent], rest[-keep_recent:]
    summary, source = summarise(older, summariser)
    summary_message = {"role": "system", "content": SUMMARY_PREFIX + "\n" + summary}
    new_messages = system + [summary_message] + recent
    return new_messages, {"changed": True, "before_tokens": messages_tokens(messages),
                          "after_tokens": messages_tokens(new_messages), "source": source,
                          "removed": len(older)}


def make_api_summariser(client: Any, config: Any) -> Callable[[List[Message]], str]:
    """Build a summariser that asks the configured model for a summary."""
    def _summarise(messages: List[Message]) -> str:
        transcript = "\n".join(f"{m.get('role', 'user')}: {_plain(m)[:2000]}" for m in messages)
        prompt = [{"role": "system", "content": "Summarise this conversation for a coding "
                   "assistant. Keep goals, decisions, file names, errors and open tasks. "
                   "Be brief and factual."},
                  {"role": "user", "content": transcript[:24000]}]
        try:
            result = client.chat(prompt, tools=None)
        except TypeError:
            result = client.chat(prompt, config)
        if isinstance(result, dict):
            return str(result.get("content") or "")
        return str(result or "")
    return _summarise
