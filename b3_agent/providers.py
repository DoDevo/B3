"""Provider profiles, model catalogue, fallback and doctor for B3.

Original B3 implementation by MD BIPLOB HOSSAIN. B3 speaks one
OpenAI-compatible shape to any base URL; profiles are presets that fill in
sensible defaults, never a lock-in. Secrets are redacted in every report.
"""

from __future__ import annotations

import json
import os
import sys
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import urlparse

from .platform_detect import data_dir, detect


@dataclass(frozen=True)
class ProviderProfile:
    name: str
    label: str
    base_url: str
    default_model: str
    needs_key: bool = True
    notes: str = ""


PROFILES: Dict[str, ProviderProfile] = {
    "openrouter": ProviderProfile("openrouter", "OpenRouter", "https://openrouter.ai/api/v1",
                                  "openrouter/free", True, "One key, many models; free models end with :free."),
    "custom": ProviderProfile("custom", "Custom OpenAI-compatible", "", "", True,
                              "Any base URL, key and model your provider documents."),
    "ollama": ProviderProfile("ollama", "Local Ollama", "http://localhost:11434/v1", "llama3.1", False,
                              "Runs on your machine; any non-empty key value works."),
    "openai": ProviderProfile("openai", "OpenAI-compatible hosted", "https://api.openai.com/v1", "", True, ""),
    "local": ProviderProfile("local", "Local server", "http://localhost:1234/v1", "", False,
                             "LM Studio or any local OpenAI-compatible server."),
}


def get_profile(name: str) -> Optional[ProviderProfile]:
    return PROFILES.get((name or "").strip().lower())


def profile_for_url(base_url: str) -> ProviderProfile:
    host = (urlparse(base_url or "").hostname or "").lower()
    if "openrouter" in host:
        return PROFILES["openrouter"]
    if host in {"localhost", "127.0.0.1", "::1"}:
        return PROFILES["ollama"] if "11434" in (base_url or "") else PROFILES["local"]
    if host == "api.openai.com":
        return PROFILES["openai"]
    return PROFILES["custom"]


def apply_profile(config: Any, name: str) -> str:
    profile = get_profile(name)
    if profile is None:
        return "Unknown provider profile. Choose: " + ", ".join(sorted(PROFILES))
    if profile.base_url:
        config.base_url = profile.base_url
    if profile.default_model:
        config.model = profile.default_model
    if not profile.needs_key and not getattr(config, "api_key", ""):
        config.api_key = profile.name
    try:
        config.provider = profile.name
    except Exception:
        pass
    return (f"Provider profile: {profile.label}\nBase URL: {config.base_url}\n"
            f"Model: {config.model}\n{profile.notes}".strip())


def models_url(base_url: str) -> str:
    url = (base_url or "").rstrip("/")
    if url.endswith("/chat/completions"):
        url = url[: -len("/chat/completions")]
    return url + "/models"


def list_models(config: Any, opener: Optional[Callable[..., Any]] = None,
                timeout: int = 20) -> List[str]:
    """Fetch the model catalogue from {base_url}/models when supported."""
    request = urllib.request.Request(models_url(config.base_url), method="GET")
    if getattr(config, "api_key", ""):
        request.add_header("Authorization", f"Bearer {config.api_key}")
    open_fn = opener or urllib.request.urlopen
    with open_fn(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    items = payload.get("data") or payload.get("models") or []
    names: List[str] = []
    for item in items:
        if isinstance(item, dict):
            name = item.get("id") or item.get("name")
        else:
            name = str(item)
        if name:
            names.append(str(name))
    return sorted(names)


def redact(value: str) -> str:
    value = value or ""
    if not value:
        return "(not set)"
    if len(value) <= 6:
        return "***"
    return value[:3] + "..." + value[-2:] + f" ({len(value)} chars)"


def doctor_report(config: Any, ping: Optional[Callable[[], str]] = None,
                  root: Optional[Path] = None) -> str:
    """Diagnostics with secrets redacted; never raises."""
    root = Path(root) if root else data_dir()
    info = detect()
    profile = profile_for_url(getattr(config, "base_url", ""))
    lines = ["B3 doctor", "---------",
             f"Python: {sys.version.split()[0]} ({sys.executable})",
             f"Platform: {info.summary()}",
             f"Provider profile: {profile.label} ({profile.name})",
             f"Base URL: {getattr(config, 'base_url', '')}",
             f"Model: {getattr(config, 'model', '')}",
             f"Fallback model: {getattr(config, 'fallback_model', '') or '(none)'}",
             f"API key: {redact(getattr(config, 'api_key', ''))}",
             f"Approval policy: {getattr(config, 'approval_policy', 'ask-write-run')}",
             f"Data directory: {root} (exists: {root.exists()})"]
    for name in ("memory.json", "sessions", "skills", "checkpoints", "schedules.json",
                 "profiles.json", "plugins", "mcp.json"):
        path = root / name
        detail = ""
        if path.is_dir():
            try:
                detail = f" ({len(list(path.iterdir()))} entries)"
            except OSError:
                detail = ""
        lines.append(f"- {name}: {'present' if path.exists() else 'not created yet'}{detail}")
    lines.append(f"Gateway token env: {'set' if os.environ.get('B3_TELEGRAM_TOKEN') else 'not set'} (value hidden)")
    if ping is not None:
        try:
            lines.append(f"API ping: {ping()}")
        except Exception as exc:  # doctor must report, not crash
            lines.append(f"API ping: FAILED ({type(exc).__name__}: {exc})")
    else:
        lines.append("API ping: skipped (use /ping for a live test)")
    return "\n".join(lines)


def chat_with_fallback(client: Any, config: Any, messages: List[Dict[str, Any]],
                       tools: Any = None) -> Any:
    """Call the model; on failure retry once with the fallback model."""
    try:
        return client.chat(messages, tools=tools)
    except Exception:
        fallback = (getattr(config, "fallback_model", "") or "").strip()
        if not fallback or fallback == getattr(config, "model", ""):
            raise
        original = config.model
        try:
            config.model = fallback
            return client.chat(messages, tools=tools)
        finally:
            config.model = original
