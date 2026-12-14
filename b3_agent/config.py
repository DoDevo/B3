"""Configuration for B3.

Settings come from environment variables or a local .env file. Any
OpenAI-compatible API can be used: set B3_BASE_URL, B3_API_KEY and
B3_MODEL. The default is a specific free OpenRouter model that
supports tools (see DEFAULT_MODEL); the openrouter/free router can
route to models without tool support, so B3 does not default to it.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
# Meta: Muse Ember 1.1 (free) on OpenRouter: supported_parameters
# includes tools/tool_choice (verified via /api/v1/models). Prefer a
# specific tool-capable free model over openrouter/free routing.
DEFAULT_MODEL = "meta/muse-ember-1.1:free"
DEFAULT_SYSTEM_PROMPT = (
    "You are B3, a helpful AI agent running in a terminal. "
    "Keep answers clear, practical, and concise. "
    "Use tools when they help you complete the user's task."
)
SETUP_TEXT = """B3 needs an API key to work. There is no demo mode.

Default (free): get an OpenRouter key at https://openrouter.ai/keys
Custom API: any OpenAI-compatible base URL works.

Run b3 and B3 will guide you through setup inside the terminal,
or copy .env.example to .env and edit it:
     B3_API_KEY=your-api-key-here
     B3_BASE_URL=https://openrouter.ai/api/v1
     B3_MODEL=meta/muse-ember-1.1:free"""


def load_dotenv(path=".env"):
    found = {}
    try:
        lines = Path(path).read_text(encoding="utf-8").splitlines()
    except (FileNotFoundError, OSError):
        return found
    for line in lines:
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip().strip('"').strip("'")
        found[key] = value
        os.environ.setdefault(key, value)
    return found


def _as_float(value, default):
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _as_int(value, default):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _as_bool(value, default=True):
    if value is None or str(value).strip() == "":
        return default
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class Config:
    api_key: str = ""
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    temperature: float = 0.7
    max_tokens: int | None = None
    timeout: float = 120.0
    max_retries: int = 3
    stream: bool = True
    provider: str = "openrouter"
    fallback_model: str = ""
    approval_policy: str = "ask-write-run"
    language: str = "en"
    profile: str = "default"
    backend: str = "local"
    theme: str = "default"
    toolsets: str = ""
    token_budget: int = 0
    persona: str = "default"
    plugins_enabled: str = ""
    auto_upgrade: bool = True
    memory_enabled: bool = True
    skills_enabled: bool = True
    self_improve_enabled: bool = True
    system_prompt: str = field(default=DEFAULT_SYSTEM_PROMPT)

    @classmethod
    def from_env(cls, env=None, dotenv_path=".env"):
        if env is None:
            if dotenv_path:
                load_dotenv(dotenv_path)
            env = os.environ
        max_tokens = env.get("B3_MAX_TOKENS", "").strip()
        return cls(
            api_key=(env.get("B3_API_KEY", "").strip()
                     or env.get("OPENAI_API_KEY", "").strip()),
            base_url=(env.get("B3_BASE_URL", "").strip()
                      or env.get("OPENAI_BASE_URL", "").strip()
                      or DEFAULT_BASE_URL),
            model=env.get("B3_MODEL", "").strip() or DEFAULT_MODEL,
            temperature=_as_float(env.get("B3_TEMPERATURE"), 0.7),
            max_tokens=_as_int(max_tokens, None) if max_tokens else None,
            timeout=_as_float(env.get("B3_TIMEOUT"), 120.0),
            max_retries=max(0, _as_int(env.get("B3_MAX_RETRIES"), 3)),
            provider=env.get("B3_PROVIDER", "openrouter"),
            fallback_model=env.get("B3_FALLBACK_MODEL", ""),
            approval_policy=env.get("B3_APPROVAL_POLICY", "ask-write-run"),
            language=env.get("B3_LANGUAGE", "").strip() or env.get("B3_LANG", "en"),
            profile=env.get("B3_PROFILE", "default"),
            backend=env.get("B3_BACKEND", "local"),
            theme=env.get("B3_THEME", "default"),
            toolsets=env.get("B3_TOOLSETS", ""),
            token_budget=_as_int(env.get("B3_TOKEN_BUDGET"), 0),
            persona=env.get("B3_PERSONA", "default"),
            plugins_enabled=env.get("B3_PLUGINS_ENABLED", ""),
            auto_upgrade=_as_bool(env.get("B3_AUTO_UPGRADE"), True),
            memory_enabled=_as_bool(env.get("B3_MEMORY"), True),
            skills_enabled=_as_bool(env.get("B3_SKILLS"), True),
            self_improve_enabled=_as_bool(env.get("B3_SELF_IMPROVE"), True),
            system_prompt=(env.get("B3_SYSTEM_PROMPT", "").strip()
                           or DEFAULT_SYSTEM_PROMPT),
        )

    @property
    def profile_dir(self):
        from .profiles import profile_dir as _profile_dir

        return _profile_dir(self.profile or "default")

    @property
    def has_api_key(self):
        return bool(self.api_key.strip()) or (self.provider or "").strip().lower() in {"ollama", "local", "llama.cpp", "lmstudio"} or "localhost" in (self.base_url or "") or "127.0.0.1" in (self.base_url or "")

    @property
    def _api_root(self):
        url = (self.base_url or DEFAULT_BASE_URL).strip().rstrip("/")
        if url.endswith("/chat/completions"):
            url = url[: -len("/chat/completions")]
        return url

    @property
    def chat_completions_url(self):
        return self._api_root + "/chat/completions"

    @property
    def models_url(self):
        return self._api_root + "/models"

    def masked_key(self):
        key = self.api_key.strip()
        if not key:
            return "(not set)"
        if len(key) <= 8:
            return "****"
        return key[:3] + "..." + key[-4:]

    def describe(self):
        def on_off(value):
            return "on" if value else "off"
        lines = [
            "API base URL: " + self.base_url,
            "Chat endpoint: " + self.chat_completions_url,
            "Model: " + self.model,
            "API key: " + self.masked_key(),
            "Temperature: " + str(self.temperature),
            "Streaming: " + on_off(self.stream),
            "Provider: " + (getattr(self, "provider", "") or "custom"),
            "Fallback model: " + (getattr(self, "fallback_model", "") or "(none)"),
            "Approval policy: " + getattr(self, "approval_policy", "ask-write-run"),
            "Persona: " + getattr(self, "persona", "default"),
            "Language: " + self.language + "  Profile: " + self.profile + "  Backend: " + self.backend,
            "Token budget: " + (str(self.token_budget) if getattr(self, "token_budget", 0) else "(none)"),
            "Auto-upgrade: " + on_off(self.auto_upgrade),
            "Memory: " + on_off(self.memory_enabled),
            "Skills: " + on_off(self.skills_enabled),
            "Self-improvement: " + on_off(self.self_improve_enabled),
            "Timeout: " + str(self.timeout) + "s",
            "Max retries: " + str(self.max_retries),
        ]
        if self.max_tokens:
            lines.append("Max tokens: " + str(self.max_tokens))
        return "\n".join(lines)

    def save_env(self, path=".env"):
        target = Path(path)
        lines = [
            "B3_API_KEY=" + self.api_key,
            "B3_BASE_URL=" + self.base_url,
            "B3_MODEL=" + self.model,
            "B3_TEMPERATURE=" + str(self.temperature),
            f"B3_STREAM={'1' if self.stream else '0'}",
            f"B3_PROVIDER={getattr(self, 'provider', 'openrouter')}",
            f"B3_FALLBACK_MODEL={getattr(self, 'fallback_model', '')}",
            f"B3_APPROVAL_POLICY={getattr(self, 'approval_policy', 'ask-write-run')}",
            f"B3_TOOLSETS={getattr(self, 'toolsets', '')}",
            f"B3_TOKEN_BUDGET={getattr(self, 'token_budget', 0)}",
            f"B3_PERSONA={getattr(self, 'persona', 'default')}",
            f"B3_LANGUAGE={self.language}",
            f"B3_PROFILE={self.profile}",
            f"B3_BACKEND={self.backend}",
            f"B3_THEME={self.theme}",
            f"B3_PLUGINS_ENABLED={getattr(self, 'plugins_enabled', '')}",
            "B3_AUTO_UPGRADE=" + str(self.auto_upgrade).lower(),
            "B3_MEMORY=" + str(self.memory_enabled).lower(),
            "B3_SKILLS=" + str(self.skills_enabled).lower(),
            "B3_SELF_IMPROVE=" + str(self.self_improve_enabled).lower(),
        ]
        if "\n" not in self.system_prompt:
            lines.append("B3_SYSTEM_PROMPT=" + self.system_prompt)
        target.write_text("\n".join(lines) + "\n", encoding="utf-8")
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        return target
