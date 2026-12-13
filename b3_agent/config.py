"""Configuration for B3.

Settings come from environment variables or a local .env file. Any
OpenAI-compatible API can be used: set B3_BASE_URL, B3_API_KEY and
B3_MODEL. The default is OpenRouter with its free model router.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_MODEL = "openrouter/free"
DEFAULT_SYSTEM_PROMPT = (
    "You are B3, a helpful AI agent running in a terminal. "
    "Keep answers clear, practical, and concise."
)

SETUP_TEXT = """B3 needs an API key to work. There is no demo mode.

Default (free): get an OpenRouter key at https://openrouter.ai/keys
Custom API: any OpenAI-compatible base URL works.

1. Copy the example file:  cp .env.example .env
   (Windows PowerShell:     Copy-Item .env.example .env)
2. Edit .env:
     B3_API_KEY=your-api-key-here
     B3_BASE_URL=https://openrouter.ai/api/v1
     B3_MODEL=openrouter/free
   For a custom API, change B3_BASE_URL and B3_MODEL to that
   provider's base URL and model name.
3. Run again:              python b3.py"""


def load_dotenv(path=".env"):
    """Load simple KEY=value lines from a .env file into os.environ.

    Existing environment variables win. Returns the values found.
    """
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


@dataclass
class Config:
    """Runtime configuration for the B3 agent."""

    api_key: str = ""
    base_url: str = DEFAULT_BASE_URL
    model: str = DEFAULT_MODEL
    temperature: float = 0.7
    max_tokens: int | None = None
    timeout: float = 120.0
    max_retries: int = 3
    system_prompt: str = field(default=DEFAULT_SYSTEM_PROMPT)

    @classmethod
    def from_env(cls, env=None, dotenv_path=".env"):
        """Build a Config from the environment (and .env when env is None)."""
        if env is None:
            if dotenv_path:
                load_dotenv(dotenv_path)
            env = os.environ
        max_tokens = env.get("B3_MAX_TOKENS", "").strip()
        return cls(
            api_key=(
                env.get("B3_API_KEY", "").strip()
                or env.get("OPENAI_API_KEY", "").strip()
            ),
            base_url=(
                env.get("B3_BASE_URL", "").strip()
                or env.get("OPENAI_BASE_URL", "").strip()
                or DEFAULT_BASE_URL
            ),
            model=env.get("B3_MODEL", "").strip() or DEFAULT_MODEL,
            temperature=_as_float(env.get("B3_TEMPERATURE"), 0.7),
            max_tokens=_as_int(max_tokens, None) if max_tokens else None,
            timeout=_as_float(env.get("B3_TIMEOUT"), 120.0),
            max_retries=max(0, _as_int(env.get("B3_MAX_RETRIES"), 3)),
            system_prompt=(
                env.get("B3_SYSTEM_PROMPT", "").strip() or DEFAULT_SYSTEM_PROMPT
            ),
        )

    @property
    def has_api_key(self):
        return bool(self.api_key.strip())

    @property
    def chat_completions_url(self):
        """Chat endpoint for any base URL.

        Accepts https://api.example.com/v1, the same with a trailing
        slash, or a full .../chat/completions endpoint.
        """
        url = (self.base_url or DEFAULT_BASE_URL).strip().rstrip("/")
        if url.endswith("/chat/completions"):
            return url
        return url + "/chat/completions"

    def masked_key(self):
        key = self.api_key.strip()
        if not key:
            return "(not set)"
        if len(key) <= 8:
            return "****"
        return key[:3] + "..." + key[-4:]

    def describe(self):
        lines = [
            "API base URL: " + self.base_url,
            "Chat endpoint: " + self.chat_completions_url,
            "Model: " + self.model,
            "API key: " + self.masked_key(),
            "Temperature: " + str(self.temperature),
            "Timeout: " + str(self.timeout) + "s",
            "Max retries: " + str(self.max_retries),
        ]
        if self.max_tokens:
            lines.append("Max tokens: " + str(self.max_tokens))
        return "\n".join(lines)

    def save_env(self, path=".env"):
        """Write the essential settings to a .env file with private rights."""
        target = Path(path)
        target.write_text(
            "B3_API_KEY=" + self.api_key + "\n"
            "B3_BASE_URL=" + self.base_url + "\n"
            "B3_MODEL=" + self.model + "\n",
            encoding="utf-8",
        )
        try:
            os.chmod(target, 0o600)
        except OSError:
            pass
        return target
