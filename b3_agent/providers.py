"""Provider catalogue, model listing, fallback and doctor for B3.

Original B3 implementation by MD BIPLOB HOSSAIN. B3 speaks one
OpenAI-compatible shape to any base URL. The catalogue mirrors the provider
set a professional terminal agent offers: API-key providers, OAuth/device
providers, local servers and a custom endpoint. Where a provider only
supports another app's proprietary OAuth client, B3 says so honestly and
connects with the user's own API key/custom base URL instead of faking it.
Secrets are redacted in every report.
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

from .auth import CredentialStore, connected_status
from .platform_detect import data_dir
try:
    from .platform_detect import detect_platform as detect
except ImportError:
    def detect():
        return sys.platform

AUTH_TYPES = ("api_key", "oauth_browser", "device_code", "local", "custom")


@dataclass(frozen=True)
class ProviderProfile:
    name: str
    label: str
    base_url: str
    default_model: str
    needs_key: bool = True
    notes: str = ""
    auth_type: str = "api_key"
    auth_url: str = ""
    env_var: str = ""


def _p(name, label, base, model="", auth="api_key", url="", env="", notes=""):
    return ProviderProfile(name, label, base, model, auth not in {"local"}, notes, auth, url, env)


# id, label, base_url, default_model, auth_type, auth/key URL, env var, notes
_CATALOGUE = [
    ("nous", "Nous Portal", "https://inference-api.nousresearch.com/v1", "", "api_key",
     "https://portal.nousresearch.com", "NOUS_API_KEY",
     "Log in at the Nous Portal, create or copy your own Nous API key there, then paste it into B3 (hidden). B3 does not use another app's OAuth client. API use draws on Nous Portal credits/subscription; check your balance in the portal. B3 can also use your own Nous API key."),
    ("openrouter", "OpenRouter", "https://openrouter.ai/api/v1", "openrouter/free", "api_key",
     "https://openrouter.ai/keys", "OPENROUTER_API_KEY", "One key, many models; free models end with :free."),
    ("openai", "OpenAI", "https://api.openai.com/v1", "", "api_key",
     "https://platform.openai.com/api-keys", "OPENAI_API_KEY", ""),
    ("openai-codex", "OpenAI Codex (ChatGPT)", "", "", "oauth_browser",
     "https://auth.openai.com/oauth/authorize", "",
     "ChatGPT subscription OAuth is tied to OpenAI's own clients; B3 cannot impersonate it. Use the openai provider with your API key instead."),
    ("anthropic", "Anthropic", "https://api.anthropic.com/v1", "", "api_key",
     "https://console.anthropic.com/settings/keys", "ANTHROPIC_API_KEY", "OpenAI-compatible endpoint."),
    ("google-gemini", "Google Gemini", "https://generativelanguage.googleapis.com/v1beta/openai", "", "api_key",
     "https://aistudio.google.com/apikey", "GEMINI_API_KEY", ""),
    ("xai", "xAI", "https://api.x.ai/v1", "", "api_key",
     "https://console.x.ai", "XAI_API_KEY", "API key, or xAI account OAuth in supported clients."),
    ("deepseek", "DeepSeek", "https://api.deepseek.com/v1", "deepseek-chat", "api_key",
     "https://platform.deepseek.com/api_keys", "DEEPSEEK_API_KEY", ""),
    ("alibaba", "Alibaba Qwen", "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "", "api_key",
     "https://modelstudio.console.alibabacloud.com", "DASHSCOPE_API_KEY", ""),
    ("alibaba-coding-plan", "Alibaba Coding Plan", "", "", "api_key", "", "", "Use the base URL from your Coding Plan console."),
    ("qwen-oauth", "Qwen (OAuth)", "", "", "device_code", "https://chat.qwen.ai", "",
     "Qwen account device flow is tied to Qwen's own client; use alibaba with your API key in B3."),
    ("kimi-coding", "Kimi Coding", "", "", "api_key", "https://platform.moonshot.ai", "MOONSHOT_API_KEY",
     "Use the base URL from your Kimi/Moonshot console."),
    ("minimax", "MiniMax", "https://api.minimax.io/v1", "", "api_key",
     "https://platform.minimax.io", "MINIMAX_API_KEY", "API key, or MiniMax account OAuth in supported clients."),
    ("zai", "Z.AI (GLM)", "https://api.z.ai/api/paas/v4", "", "api_key",
     "https://z.ai/model-api", "ZAI_API_KEY", ""),
    ("ollama", "Ollama (local)", "http://localhost:11434/v1", "llama3.1", "local", "", "",
     "Runs on your machine; any non-empty key value works."),
    ("ollama-cloud", "Ollama Cloud", "https://ollama.com/v1", "", "api_key",
     "https://ollama.com/settings/keys", "OLLAMA_API_KEY", ""),
    ("lmstudio", "LM Studio (local)", "http://localhost:1234/v1", "", "local", "", "", "Local OpenAI-compatible server."),
    ("local", "Local server", "http://localhost:1234/v1", "", "local", "", "", "Any local OpenAI-compatible server."),
    ("custom", "Custom OpenAI-compatible", "", "", "custom", "", "", "Any base URL, key and model your provider documents."),
    ("actual", "Actual", "", "", "api_key", "", "", "Use the base URL from the provider console."),
    ("ai-gateway", "AI Gateway", "", "", "api_key", "", "", "Use the gateway base URL from your provider."),
    ("arcee", "Arcee", "https://api.arcee.ai/v1", "", "api_key", "", "ARCEE_API_KEY", ""),
    ("azure-foundry", "Azure AI Foundry", "", "", "api_key", "https://ai.azure.com", "AZURE_API_KEY",
     "Base URL includes your Azure resource name."),
    ("bedrock", "AWS Bedrock", "", "", "api_key", "https://console.aws.amazon.com/bedrock", "",
     "Bedrock uses AWS SigV4 signing, not a plain API key; use an OpenAI-compatible gateway in B3."),
    ("commandcode", "Command Code", "", "", "api_key", "", "", "Use the base URL from the provider console."),
    ("deepinfra", "DeepInfra", "https://api.deepinfra.com/v1/openai", "", "api_key",
     "https://deepinfra.com/dash/api_keys", "DEEPINFRA_API_KEY", ""),
    ("fireworks", "Fireworks", "https://api.fireworks.ai/inference/v1", "", "api_key",
     "https://fireworks.ai/api-keys", "FIREWORKS_API_KEY", ""),
    ("gmi", "GMI", "", "", "api_key", "", "", "Use the base URL from the provider console."),
    ("huggingface", "Hugging Face", "https://router.huggingface.co/v1", "", "api_key",
     "https://huggingface.co/settings/tokens", "HF_TOKEN", ""),
    ("kilocode", "Kilo Code", "", "", "api_key", "", "", "Use the base URL from the provider console."),
    ("meta-ai", "Meta AI", "", "", "api_key", "", "", "Use the base URL from the provider console."),
    ("nebius-token-factory", "Nebius Token Factory", "https://api.tokenfactory.nebius.com/v1", "", "api_key",
     "", "NEBIUS_API_KEY", ""),
    ("novita", "Novita", "https://api.novita.ai/v3/openai", "", "api_key",
     "https://novita.ai/settings/key-management", "NOVITA_API_KEY", ""),
    ("nvidia", "NVIDIA", "https://integrate.api.nvidia.com/v1", "", "api_key",
     "https://build.nvidia.com", "NVIDIA_API_KEY", ""),
    ("opencode-zen", "OpenCode Zen", "https://opencode.ai/zen/v1", "", "api_key", "", "", ""),
    ("router", "Router", "", "", "api_key", "", "", "Use the base URL from the provider console."),
    ("stepfun", "StepFun", "https://api.stepfun.com/v1", "", "api_key", "", "STEPFUN_API_KEY", ""),
    ("tencent-tokenhub", "Tencent TokenHub", "", "", "api_key", "", "", "Use the base URL from the provider console."),
    ("upstage", "Upstage", "https://api.upstage.ai/v1", "", "api_key", "", "UPSTAGE_API_KEY", ""),
    ("vertex", "Google Vertex AI", "", "", "api_key", "https://console.cloud.google.com/vertex-ai", "",
     "Vertex uses Google Cloud auth; use google-gemini with an API key in B3."),
    ("xiaomi", "Xiaomi", "https://api.xiaomimimo.com/v1", "", "api_key", "", "", ""),
]
class _ProfileCatalog(dict):
    # Mapping by provider id; iterating yields the profiles.

    def __iter__(self):
        return iter(self.values())


PROFILES: Dict[str, ProviderProfile] = _ProfileCatalog(
    (row[0], _p(*row)) for row in _CATALOGUE
)


def get_profile(name: str) -> Optional[ProviderProfile]:
    return PROFILES.get((name or "").strip().lower())


def profile_for_url(base_url: str) -> ProviderProfile:
    host = (urlparse(base_url or "").hostname or "").lower()
    for profile in PROFILES.values():
        if profile.base_url and urlparse(profile.base_url).hostname == host and host:
            return profile
    if host in {"localhost", "127.0.0.1", "::1"}:
        return PROFILES["ollama"] if "11434" in (base_url or "") else PROFILES["local"]
    return PROFILES["custom"]


def apply_profile(config: Any, name: Any, api_key: str = "", model: str = "") -> str:
    profile = name if isinstance(name, ProviderProfile) else get_profile(name)
    if profile is None:
        return "Unknown provider. See /providers for the full list."
    if profile.base_url:
        config.base_url = profile.base_url
    if profile.default_model:
        config.model = profile.default_model
    if not profile.needs_key:
        config.api_key = profile.name
    if api_key and profile.needs_key:
        config.api_key = api_key
    if model:
        config.model = model
    config.provider = profile.name
    lines = [f"Provider: {profile.label} ({profile.name})", f"Auth: {profile.auth_type}",
             f"Base URL: {config.base_url}", f"Model: {config.model}"]
    if profile.auth_url:
        lines.append(f"Connect / get a key: {profile.auth_url}")
    if profile.notes:
        lines.append(profile.notes)
    return "\n".join(lines)


def describe_providers(config: Any, store: Optional[CredentialStore] = None) -> str:
    store = store or CredentialStore()
    lines = [f"Providers ({len(PROFILES)}):"]
    for profile in PROFILES.values():
        status = connected_status(profile.name, config, store)
        lines.append(f"- {profile.name}: {profile.label} [{profile.auth_type}] {status}")
    lines.append("Connect with /connect <provider>; switch models with /model.")
    return "\n".join(lines)


def models_url(base_url: str) -> str:
    url = (base_url or "").rstrip("/")
    if url.endswith("/chat/completions"):
        url = url[: -len("/chat/completions")]
    return url + "/models"


def list_models(config: Any, opener: Optional[Callable[..., Any]] = None,
                timeout: int = 20) -> List[str]:
    request = urllib.request.Request(models_url(config.base_url), method="GET")
    if getattr(config, "api_key", ""):
        request.add_header("Authorization", f"Bearer {config.api_key}")
    open_fn = opener or urllib.request.urlopen
    with open_fn(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    items = payload.get("data") or payload.get("models") or []
    names: List[str] = []
    for item in items:
        name = (item.get("id") or item.get("name")) if isinstance(item, dict) else str(item)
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
    root = Path(root) if root else data_dir()
    info = detect()
    profile = get_profile(getattr(config, "provider", "")) or profile_for_url(getattr(config, "base_url", ""))
    lines = ["B3 doctor", "---------",
             f"Python: {sys.version.split()[0]} ({sys.executable})",
             f"Platform: {info.summary() if callable(getattr(info, 'summary', None)) else info}",
             f"Provider: {profile.label} ({profile.name}, auth {profile.auth_type})",
             f"Connected: {connected_status(profile.name, config)}",
             f"Base URL: {getattr(config, 'base_url', '')}",
             f"Model: {getattr(config, 'model', '')}",
             f"Fallback model: {getattr(config, 'fallback_model', '') or '(none)'}",
             f"API key: {redact(getattr(config, 'api_key', ''))}",
             f"Approval policy: {getattr(config, 'approval_policy', 'ask-write-run')}",
             f"Data directory: {root} (exists: {root.exists()})"]
    for name in ("memory.json", "session.json", "skills", "checkpoints", "schedules.json",
                 "profiles.json", "plugins", "mcp.json", "credentials.json"):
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
        except Exception as exc:
            lines.append(f"API ping: FAILED ({type(exc).__name__}: {exc})")
    else:
        lines.append("API ping: skipped (use /doctor ping or /ping for a live test)")
    return "\n".join(lines)


def chat_with_fallback(client: Any, config: Any, messages: List[Dict[str, Any]],
                       tools: Any = None) -> Any:
    if hasattr(client, "model") and callable(config):
        client, config = config, client
    _call = client.chat if hasattr(client, "chat") else client
    try:
        return _call(messages, tools=tools)
    except Exception:
        fallback = (getattr(config, "fallback_model", "") or "").strip()
        if not fallback or fallback == getattr(config, "model", ""):
            raise
        original = config.model
        try:
            config.model = fallback
            return _call(messages, tools=tools)
        finally:
            config.model = original
