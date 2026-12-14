"""Provider catalogue, model listing, fallback and doctor for B3.

Original B3 implementation by MD BIPLOB HOSSAIN. B3 speaks one
OpenAI-compatible shape to any base URL. The catalogue covers the provider
set a professional terminal agent offers: API-key providers, OAuth/device
providers, cloud providers, local servers and a custom endpoint. Where a
provider only supports another app's proprietary OAuth client, B3 says so
honestly and connects with the user's own API key/custom base URL instead
of impersonating that client. Secrets are redacted in every report.

Parity notes (adapted, not copied): some providers' native transport is
not OpenAI-shaped (Anthropic/MiniMax/Kimi messages, Bedrock SigV4, Vertex
ADC, Azure Entra). For those, ``base_url`` is the provider's
OpenAI-compatible endpoint where one exists and ``transport``/``notes``
state what the generic client cannot do, rather than pretending it works.
"""
from __future__ import annotations

import ipaddress
import json
import os
import re
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Tuple
from urllib.parse import urlparse

from .auth import CredentialStore, connected_status
from .platform_detect import data_dir

try:
    from .platform_detect import detect_platform as detect
except ImportError:  # pragma: no cover - platform module always ships
    def detect():
        return sys.platform

AUTH_TYPES = (
    "api_key", "oauth_browser", "oauth_external", "device_code",
    "local", "custom", "aws", "gcp", "azure",
)

# Placeholder keys local servers accept/ignore. They are not secrets and
# must never be treated as a real credential for a remote provider.
LOCAL_PLACEHOLDERS = frozenset({"ollama", "lmstudio", "local", "lm-studio", "none"})


@dataclass(frozen=True)
class ProviderProfile:
    name: str
    label: str
    base_url: str
    default_model: str = ""
    needs_key: bool = True
    notes: str = ""
    auth_type: str = "api_key"
    auth_url: str = ""
    env_var: str = ""
    aliases: Tuple[str, ...] = ()
    extra_env_vars: Tuple[str, ...] = ()
    base_env_vars: Tuple[str, ...] = ()
    # True when a key may legitimately be blank (custom/local/cloud IAM).
    key_optional: bool = False
    supports_model_listing: bool = True
    transport: str = "openai"

    @property
    def all_env_vars(self) -> Tuple[str, ...]:
        seen: List[str] = []
        for var in (self.env_var,) + tuple(self.extra_env_vars):
            if var and var not in seen:
                seen.append(var)
        return tuple(seen)

    @property
    def is_local(self) -> bool:
        return self.auth_type == "local"

    def env_key(self, environ: Optional[Mapping[str, str]] = None) -> str:
        env = os.environ if environ is None else environ
        for var in self.all_env_vars:
            value = str(env.get(var, "") or "").strip()
            if value and not is_placeholder_key(value):
                return value
        return ""

    def env_base_url(self, environ: Optional[Mapping[str, str]] = None) -> str:
        env = os.environ if environ is None else environ
        for var in self.base_env_vars:
            value = str(env.get(var, "") or "").strip()
            if value:
                return value
        return ""


def _p(name, label, base, model="", auth="api_key", url="", env="", notes="",
       aliases=(), extra_env=(), base_env=(), key_optional=False,
       listing=True, transport="openai"):
    return ProviderProfile(
        name, label, base, model, auth != "local", notes, auth, url, env,
        tuple(aliases), tuple(extra_env), tuple(base_env), key_optional,
        listing, transport,
    )


# id, label, base_url, default_model, auth_type, auth/key URL, env var, notes
_CATALOGUE = [
    _p("nous", "Nous Portal", "https://inference-api.nousresearch.com/v1", "",
       "api_key", "https://portal.nousresearch.com", "NOUS_API_KEY",
       "Log in at the Nous Portal, add credits, create or copy your own Nous "
       "API key there, then paste it into B3 (hidden input). Browser " "authentication only with an official B3 client id " "(B3_NOUS_CLIENT_ID); Nous has no general third-party OAuth. " "B3 never sees "
       "your portal password.", aliases=("nous-portal", "portal", "nousresearch")),
    _p("openrouter", "OpenRouter", "https://openrouter.ai/api/v1", "meta/muse-ember-1.1:free",
       "api_key", "https://openrouter.ai/keys", "OPENROUTER_API_KEY",
       "One key, many models; free models end with :free. Default meta/muse-ember-1.1:free verified free + tool-capable 2026-12-14 (alternatives: nvidia/nemotron-3-ultra-550b-a55b:free, nvidia/nemotron-3.5-super-vl:free); openrouter/free may route to models without tool support.",
       base_env=("OPENROUTER_BASE_URL",)),
    _p("openai", "OpenAI", "https://api.openai.com/v1", "", "api_key",
       "https://platform.openai.com/api-keys", "OPENAI_API_KEY", "",
       base_env=("OPENAI_BASE_URL", "OPENAI_API_BASE")),
    _p("openai-codex", "OpenAI Codex (ChatGPT)", "https://chatgpt.com/backend-api/codex", "",
       "oauth_external", "https://chatgpt.com", "",
       "ChatGPT subscription OAuth is tied to OpenAI's own clients; B3 cannot "
       "impersonate it. Use the openai provider with your own API key, or a "
       "custom base URL you are entitled to use.",
       aliases=("codex", "chatgpt", "openai_codex"), key_optional=True,
       listing=False, transport="external"),
    _p("anthropic", "Anthropic", "https://api.anthropic.com/v1", "", "api_key",
       "https://console.anthropic.com/settings/keys", "ANTHROPIC_API_KEY",
       "OpenAI-compatible endpoint; model listing uses x-api-key. Native "
       "Messages-only features are not available through this transport.",
       aliases=("claude",), extra_env=("ANTHROPIC_TOKEN",),
       base_env=("ANTHROPIC_BASE_URL",)),
    _p("google-gemini", "Google Gemini",
       "https://generativelanguage.googleapis.com/v1beta/openai", "", "api_key",
       "https://aistudio.google.com/apikey", "GEMINI_API_KEY", "",
       aliases=("gemini", "google", "google_ai"), extra_env=("GOOGLE_API_KEY",)),
    _p("xai", "xAI", "https://api.x.ai/v1", "", "api_key",
       "https://console.x.ai", "XAI_API_KEY", "",
       aliases=("grok", "x-ai", "x.ai")),
    _p("deepseek", "DeepSeek", "https://api.deepseek.com/v1", "deepseek-chat",
       "api_key", "https://platform.deepseek.com/api_keys", "DEEPSEEK_API_KEY", ""),
    _p("alibaba", "Alibaba Cloud (DashScope)",
       "https://dashscope-intl.aliyuncs.com/compatible-mode/v1", "", "api_key",
       "https://bailian.console.alibabacloud.com", "DASHSCOPE_API_KEY",
       "International endpoint; set DASHSCOPE_BASE_URL for a regional endpoint.",
       aliases=("dashscope", "aliyun", "bailian"), extra_env=("ALIBABA_API_KEY",),
       base_env=("DASHSCOPE_BASE_URL", "ALIBABA_BASE_URL")),
    _p("alibaba-coding-plan", "Alibaba Coding Plan",
       "https://coding-intl.dashscope.aliyuncs.com/v1", "qwen3-coder-plus",
       "api_key", "https://bailian.console.alibabacloud.com",
       "ALIBABA_CODING_PLAN_API_KEY", "Coding-plan keys are not DashScope keys.",
       aliases=("alibaba-coding", "coding-plan"), extra_env=("DASHSCOPE_API_KEY",),
       base_env=("ALIBABA_CODING_PLAN_BASE_URL",)),
    _p("qwen-oauth", "Qwen", "https://portal.qwen.ai/v1", "", "oauth_external",
       "https://chat.qwen.ai", "QWEN_API_KEY",
       "Qwen OAuth is tied to Qwen's own clients; B3 cannot impersonate it. "
       "Use your own Qwen/DashScope API key (see alibaba) or a custom base URL.",
       aliases=("qwen", "qwen-portal"), key_optional=True, transport="external"),
    _p("kimi-coding", "Kimi Coding", "https://api.kimi.com/coding/v1", "kimi-for-coding",
       "api_key", "https://www.kimi.com/code", "KIMI_API_KEY",
       "Kimi Code plan endpoint (OpenAI-compatible path). Moonshot platform "
       "keys use a different endpoint: connect custom with that base URL.",
       aliases=("kimi", "moonshot"), extra_env=("KIMI_CODING_API_KEY",),
       base_env=("KIMI_BASE_URL",)),
    _p("minimax", "MiniMax", "https://api.minimax.io/v1", "", "api_key",
       "https://platform.minimax.io", "MINIMAX_API_KEY",
       "Browser authentication only with an official B3 client id " "(B3_MINIMAX_CLIENT_ID); otherwise your own API key from " "platform.minimax.io (trial/Coding Plan claimed there by you). " "CN endpoint: https://api.minimaxi.com/v1.",
       extra_env=("MINIMAX_CN_API_KEY",), base_env=("MINIMAX_BASE_URL",)),
    _p("zai", "Z.AI (GLM)", "https://api.z.ai/api/paas/v4", "", "api_key",
       "https://z.ai/manage-apikey/apikey-list", "GLM_API_KEY", "",
       aliases=("glm", "z-ai", "z.ai", "zhipu"),
       extra_env=("ZAI_API_KEY", "Z_AI_API_KEY"), base_env=("ZAI_BASE_URL",)),
    _p("ollama", "Ollama (local)", "http://localhost:11434/v1", "", "local",
       "https://ollama.com/download", "OLLAMA_API_KEY",
       "No key needed; run ollama serve and pull a model first.",
       aliases=("ollama-local",), base_env=("OLLAMA_HOST", "OLLAMA_BASE_URL")),
    _p("ollama-cloud", "Ollama Cloud", "https://ollama.com/v1", "", "api_key",
       "https://ollama.com/settings/keys", "OLLAMA_API_KEY", "",
       aliases=("ollama_cloud",)),
    _p("lmstudio", "LM Studio (local)", "http://127.0.0.1:1234/v1", "", "local",
       "https://lmstudio.ai", "LM_API_KEY",
       "No key needed; start the LM Studio local server and load a model. "
       "LM_API_KEY is only needed if you enabled server authentication.",
       aliases=("lm-studio", "lm_studio"), extra_env=("LMSTUDIO_API_KEY",),
       base_env=("LM_BASE_URL", "LMSTUDIO_BASE_URL")),
    _p("local", "Local server", "http://localhost:1234/v1", "", "local", "", "",
       "Any local OpenAI-compatible server; no key needed.",
       aliases=("local-llm",), base_env=("LOCAL_BASE_URL",)),
    _p("custom", "Custom endpoint", "", "", "custom", "", "CUSTOM_API_KEY",
       "Any OpenAI-compatible base URL. A key is optional: leave it blank "
       "for a no-key endpoint.", aliases=("custom-endpoint", "byo"),
       base_env=("CUSTOM_BASE_URL",), key_optional=True),
    _p("actual", "Actual", "https://api.actual.inc/v1", "", "api_key",
       "https://actual.inc", "ACTUAL_API_KEY", ""),
    _p("ai-gateway", "Vercel AI Gateway", "https://ai-gateway.vercel.sh/v1", "",
       "api_key", "https://vercel.com/ai-gateway", "AI_GATEWAY_API_KEY", "",
       aliases=("vercel", "vercel-ai-gateway")),
    _p("arcee", "Arcee AI", "https://api.arcee.ai/api/v1", "", "api_key",
       "https://arcee.ai", "ARCEEAI_API_KEY", "", extra_env=("ARCEE_API_KEY",)),
    _p("azure-foundry", "Azure AI Foundry", "", "", "azure",
       "https://ai.azure.com", "AZURE_FOUNDRY_API_KEY",
       "Needs your own Azure resource endpoint (AZURE_FOUNDRY_BASE_URL) and "
       "deployment/model name. Entra ID sign-in is not done by the generic "
       "client; use a resource API key.",
       aliases=("azure", "azure-openai"),
       extra_env=("AZURE_API_KEY", "AZURE_OPENAI_API_KEY"),
       base_env=("AZURE_FOUNDRY_BASE_URL", "AZURE_OPENAI_ENDPOINT", "AZURE_BASE_URL"),
       key_optional=True, transport="azure"),
    _p("bedrock", "Amazon Bedrock", "", "", "aws",
       "https://aws.amazon.com/bedrock", "AWS_BEARER_TOKEN_BEDROCK",
       "Set AWS_REGION (or BEDROCK_BASE_URL). A Bedrock API key works as a "
       "bearer token; IAM SigV4 signing is not done by the generic client, "
       "so plain AWS access keys alone will not authenticate chat.",
       aliases=("aws", "amazon-bedrock"),
       extra_env=("AWS_ACCESS_KEY_ID",), base_env=("BEDROCK_BASE_URL",),
       key_optional=True, transport="aws"),
    _p("commandcode", "CommandCode", "https://api.commandcode.ai/provider/v1", "",
       "api_key", "https://commandcode.ai", "COMMANDCODE_API_KEY", "",
       aliases=("command-code",)),
    _p("deepinfra", "DeepInfra", "https://api.deepinfra.com/v1/openai", "",
       "api_key", "https://deepinfra.com/dash/api_keys", "DEEPINFRA_API_KEY", ""),
    _p("fireworks", "Fireworks AI", "https://api.fireworks.ai/inference/v1", "",
       "api_key", "https://fireworks.ai/account/api-keys", "FIREWORKS_API_KEY", ""),
    _p("gmi", "GMI Cloud", "https://api.gmi-serving.com/v1", "", "api_key",
       "https://www.gmicloud.ai", "GMI_API_KEY", "", aliases=("gmi-cloud",)),
    _p("huggingface", "Hugging Face", "https://router.huggingface.co/v1", "",
       "api_key", "https://huggingface.co/settings/tokens", "HF_TOKEN", "",
       aliases=("hf", "hugging-face"), extra_env=("HUGGINGFACE_API_KEY", "HUGGING_FACE_HUB_TOKEN")),
    _p("kilocode", "Kilo Code", "https://api.kilo.ai/api/gateway", "", "api_key",
       "https://kilo.ai", "KILOCODE_API_KEY", "",
       aliases=("kilo", "kilo-code"), extra_env=("KILO_API_KEY",)),
    _p("meta-ai", "Meta AI", "https://api.meta.ai/v1", "", "api_key",
       "https://api.meta.ai", "MODEL_API_KEY", "",
       aliases=("meta", "llama-api"), extra_env=("META_API_KEY",)),
    _p("nebius-token-factory", "Nebius Token Factory", "https://api.tokenfactory.nebius.com/v1", "",
       "api_key", "https://console.nebius.com", "NEBIUS_API_KEY", "",
       aliases=("nebius", "token-factory")),
    _p("novita", "Novita AI", "https://api.novita.ai/openai", "", "api_key",
       "https://novita.ai", "NOVITA_API_KEY", ""),
    _p("nvidia", "NVIDIA NIM", "https://integrate.api.nvidia.com/v1", "", "api_key",
       "https://build.nvidia.com", "NVIDIA_API_KEY", "",
       aliases=("nim", "nvidia-nim"), extra_env=("NGC_API_KEY",)),
    _p("opencode-zen", "OpenCode Zen", "https://opencode.ai/zen/v1", "", "api_key",
       "https://opencode.ai/auth", "OPENCODE_ZEN_API_KEY", "",
       aliases=("opencode", "zen"), extra_env=("OPENCODE_API_KEY",)),
    _p("router", "Router", "https://api.router.com/v1", "", "api_key",
       "https://router.com", "ROUTER_API_KEY", ""),
    _p("stepfun", "StepFun", "https://api.stepfun.ai/step_plan/v1", "step-3.5-flash",
       "api_key", "https://platform.stepfun.ai", "STEPFUN_API_KEY",
       "Step Plan endpoint; set STEPFUN_BASE_URL for the pay-as-you-go endpoint.",
       aliases=("step", "stepfun-ai"), base_env=("STEPFUN_BASE_URL",)),
    _p("tencent-tokenhub", "Tencent TokenHub", "https://tokenhub.tencentmaas.com/v1", "",
       "api_key", "https://cloud.tencent.com", "TENCENT_TOKENHUB_API_KEY", "",
       aliases=("tencent", "tokenhub"), extra_env=("TENCENT_API_KEY",)),
    _p("upstage", "Upstage", "https://api.upstage.ai/v1", "", "api_key",
       "https://console.upstage.ai", "UPSTAGE_API_KEY", "", aliases=("solar",)),
    _p("vertex", "Google Vertex AI", "https://aiplatform.googleapis.com/v1", "", "gcp",
       "https://cloud.google.com/vertex-ai", "GOOGLE_CLOUD_API_KEY",
       "Needs a Google Cloud project/location endpoint (VERTEX_BASE_URL). "
       "Application Default Credentials are not minted by the generic "
       "client; use an API key where your project allows one.",
       aliases=("vertex-ai", "google-vertex", "gcp"),
       extra_env=("VERTEX_API_KEY",), base_env=("VERTEX_BASE_URL", "GOOGLE_CLOUD_BASE_URL"),
       key_optional=True, transport="gcp"),
    _p("xiaomi", "Xiaomi MiMo", "https://api.xiaomimimo.com/v1", "", "api_key",
       "https://www.xiaomimimo.com", "XIAOMI_API_KEY", "",
       aliases=("mimo", "xiaomi-mimo"), extra_env=("MIMO_API_KEY",)),
]

_ProfileDict = type("_ProfileDict", (dict,), {"__iter__": lambda self: iter(self.values())}); PROFILES = _ProfileDict((p.name, p) for p in _CATALOGUE)


def normalize_provider_name(name: Any) -> str:
    text = str(getattr(name, "name", name) or "").strip().lower()
    text = re.sub(r"[\s_]+", "-", text)
    return re.sub(r"-+", "-", text).strip("-")


_ALIASES: Dict[str, str] = {}
for _profile in _CATALOGUE:
    _ALIASES[normalize_provider_name(_profile.name)] = _profile.name
    for _alias in _profile.aliases:
        _ALIASES.setdefault(normalize_provider_name(_alias), _profile.name)


def get_profile(name: str) -> ProviderProfile:
    key = _ALIASES.get(normalize_provider_name(name))
    if key is None:
        raise KeyError(
            "unknown provider %r; known: %s" % (name, ", ".join(sorted(PROFILES.keys())))
        )
    return PROFILES[key]


def find_profile(name: str) -> Optional[ProviderProfile]:
    try:
        return get_profile(name)
    except KeyError:
        return None


def provider_names() -> List[str]:
    return [p.name for p in _CATALOGUE]


def setup_profiles() -> List[ProviderProfile]:
    """Setup-wizard order: every catalogue provider, Nous first."""
    return list(_CATALOGUE)


def search_profiles(query: str) -> List[ProviderProfile]:
    needle = normalize_provider_name(query)
    if not needle:
        return setup_profiles()
    return [
        p for p in _CATALOGUE
        if needle in normalize_provider_name(p.name)
        or needle in normalize_provider_name(p.label)
        or any(needle in normalize_provider_name(a) for a in p.aliases)
    ]


def is_placeholder_key(value: Any) -> bool:
    return str(value or "").strip().lower() in LOCAL_PLACEHOLDERS


def _is_private_host(host: str) -> bool:
    host = (host or "").strip().lower().strip("[]")
    if host in {"localhost"} or host.endswith(".local"):
        return True
    try:
        ip = ipaddress.ip_address(host)
    except ValueError as exc:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local


def validate_base_url(url: str, *, allow_http: bool = False) -> str:
    """Normalize a user-supplied base URL or raise ValueError.

    Rejects embedded credentials/query/fragment (they leak into logs and
    break path joining) and plain http to a public host, which would send
    the API key in clear text. Local/LAN http stays allowed.
    """
    text = str(url or "").strip().rstrip("/")
    if not text:
        raise ValueError("base URL is empty")
    if "://" not in text:
        text = "http://" + text if _is_private_host(text.split("/")[0].split(":")[0]) else "https://" + text
    parsed = urlparse(text)
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        raise ValueError("base URL must be an http(s) URL: %r" % url)
    if parsed.username or parsed.password:
        raise ValueError("base URL must not contain credentials")
    if parsed.query or parsed.fragment:
        raise ValueError("base URL must not contain a query string or fragment")
    if parsed.scheme == "http" and not allow_http and not _is_private_host(parsed.hostname):
        raise ValueError("refusing plain http to a public host (API key would leak); use https")
    return text


def resolve_base_url(profile: ProviderProfile, base_url: str = "",
                     environ: Optional[Mapping[str, str]] = None) -> str:
    """Explicit base > provider base-env > region-derived > catalogue."""
    env = os.environ if environ is None else environ
    candidate = str(base_url or "").strip() or profile.env_base_url(env)
    if candidate:
        # Ollama's OLLAMA_HOST is often host:port without /v1.
        if profile.name == "ollama" and not candidate.rstrip("/").endswith("/v1"):
            candidate = candidate.rstrip("/") + "/v1"
        return validate_base_url(candidate)
    if profile.name == "bedrock":
        region = str(env.get("AWS_REGION") or env.get("AWS_DEFAULT_REGION") or "").strip()
        if region:
            if not re.fullmatch(r"[a-z]{2}(?:-gov)?-[a-z]+-\d", region):
                raise ValueError("invalid AWS region %r" % region)
            return "https://bedrock-runtime.%s.amazonaws.com" % region
    if profile.base_url:
        return profile.base_url
    raise ValueError(
        "%s needs a base URL: pass one or set %s"
        % (profile.label, " or ".join(profile.base_env_vars) or "CUSTOM_BASE_URL")
    )


def apply_profile(_config_or_profile: Any, name: Any = None, api_key: str = "", model: str = "", 
                  base_url: str = "", environ: Optional[Mapping[str, str]] = None, env: Any = None, **_kw: Any) -> str:
    """Point ``config`` at a provider, clearing stale state.

    Switching providers never carries the previous provider's key, base
    URL or model across: a missing key/base/model becomes empty (or the
    local placeholder), not whatever was there before.
    """
    config = _config_or_profile; environ = environ if environ is not None else env; profile = config if hasattr(config, "name") and hasattr(config, "base_url") else get_profile(config if isinstance(config, str) else name); config = _kw.get("config", config) if isinstance(config, str) or hasattr(config, "name") else config
    key = str(api_key or "").strip()
    if not key and not profile.is_local:
        key = profile.env_key(environ)
    if profile.is_local and (not key or is_placeholder_key(key)):
        key = profile.name  # placeholder local servers ignore
    elif is_placeholder_key(key):
        key = ""
    config.provider = profile.name
    try:
        config.base_url = resolve_base_url(profile, base_url, environ)
    except ValueError as exc:
        if base_url or "invalid AWS region" in str(exc):
            raise
        config.base_url = ""  # caller must prompt; never keep the old one
    config.api_key = key
    config.model = str(model or "").strip() or profile.default_model
    return _connected_message(profile, config.model)


def profile_for_url(url: str) -> Optional[ProviderProfile]:
    text = str(url or "").strip()
    if not text:
        return None
    parsed = urlparse(text if "://" in text else "https://" + text)
    host = (parsed.hostname or "").lower()
    if not host:
        return None
    port = parsed.port
    best: Optional[ProviderProfile] = None
    best_score = -1
    for profile in _CATALOGUE:
        if not profile.base_url:
            continue
        known = urlparse(profile.base_url)
        if (known.hostname or "").lower() != host:
            continue
        score = 1
        if port is not None and known.port == port:
            score += 2
        if parsed.path and known.path and parsed.path.startswith(known.path):
            score += 1
        # localhost:11434 is Ollama, localhost:1234 is LM Studio/local:
        # the port must decide, not catalogue order.
        if _is_private_host(host) and port is not None and known.port not in (None, port):
            continue
        if score > best_score:
            best, best_score = profile, score
    return best


def redact(value: Any) -> str:
    text = str(value or "")
    if not text:
        return "(none)"
    if is_placeholder_key(text):
        return "(local placeholder)"
    if len(text) <= 8:
        return "********"
    return "********" + text[-4:]


def _models_url(base_url: str) -> str:
    base = validate_base_url(base_url)
    if base.endswith("/models"):
        return base
    return base + "/models"


def _auth_headers(profile: Optional[ProviderProfile], api_key: str) -> Dict[str, str]:
    headers = {"Accept": "application/json", "User-Agent": "B3"}
    key = str(api_key or "").strip()
    if not key or is_placeholder_key(key):
        return headers
    if profile is not None and profile.name == "anthropic":
        headers["x-api-key"] = key
        headers["anthropic-version"] = "2023-06-01"
    elif profile is not None and profile.name == "azure-foundry":
        headers["api-key"] = key
        headers["Authorization"] = "Bearer " + key
    else:
        headers["Authorization"] = "Bearer " + key
    return headers


def _parse_models(payload: Any) -> List[str]:
    items: Any = []
    if isinstance(payload, dict):
        for field in ("data", "models", "items"):
            if isinstance(payload.get(field), list):
                items = payload[field]
                break
    elif isinstance(payload, list):
        items = payload
    names: List[str] = []
    for item in items if isinstance(items, list) else []:
        if isinstance(item, str):
            name = item
        elif isinstance(item, dict):
            name = str(item.get("id") or item.get("name") or item.get("model") or "")
            # Gemini-style ids arrive as models/<id>.
            if name.startswith("models/"):
                name = name[len("models/"):]
        else:
            continue
        name = name.strip()
        if name and name not in names:
            names.append(name)
    return sorted(names, key=str.lower)


def list_models(base_url: str, api_key: str = "", timeout: float = 15,
                opener: Optional[Callable[..., Any]] = None,
                provider: str = "", transport: Any = None, **_kw: Any) -> List[str]:
    """List model ids from an OpenAI-compatible /models endpoint.

    Raises ValueError for a bad/empty base URL and RuntimeError (with the
    HTTP status, never the key) when the provider refuses.
    """
    provider = provider or getattr(base_url, "provider", ""); api_key = api_key or getattr(base_url, "api_key", ""); base_url = getattr(base_url, "base_url", base_url); profile = find_profile(provider) if provider else profile_for_url(base_url)
    if profile is not None and not profile.supports_model_listing:
        raise RuntimeError("%s does not offer model listing; type a model name" % profile.label)
    url = _models_url(base_url)
    request = urllib.request.Request(url, headers=_auth_headers(profile, api_key))
    open_fn = opener or transport or urllib.request.urlopen; _wrap = lambda r: r if hasattr(r, "__enter__") else __import__("contextlib").nullcontext(r)
    try:
        with _wrap(open_fn(request, timeout=timeout)) as response:
            raw = response.read() if hasattr(response, "read") else json.dumps(response) if isinstance(response, (dict, list)) else response
    except urllib.error.HTTPError as exc:
        raise RuntimeError("model listing failed: HTTP %s from %s" % (exc.code, url)) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError("model listing failed: %s" % type(exc).__name__) from None
    try:
        payload = json.loads(raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw)
    except (ValueError, TypeError):
        raise RuntimeError("model listing failed: provider did not return JSON") from None
    return _parse_models(payload)


def ping_provider(base_url: str, api_key: str = "", timeout: float = 15,
                  opener: Optional[Callable[..., Any]] = None,
                  provider: str = "") -> Tuple[bool, str]:
    """Verify a credential/endpoint by listing models; never leaks the key."""
    try:
        models = list_models(base_url, api_key, timeout=timeout, opener=opener,
                             provider=provider)
    except (ValueError, RuntimeError) as exc:
        return False, str(exc)
    if models:
        return True, "ok (%d models)" % len(models)
    return True, "ok (endpoint answered; no models listed)"


def _is_retryable(exc: BaseException) -> bool:
    text = "%s %s %s" % (type(exc).__name__, exc, getattr(exc, "status", getattr(exc, "status_code", getattr(exc, "code", ""))))
    if re.search(r"\b(400|401|403|404|422)|unauthori[sz]ed|forbidden|authentication|invalid.{0,24}(api.?key|token|credential)|permission denied\b", text):
        return False
    if isinstance(exc, (TimeoutError, ConnectionError, OSError)):
        return True
    return bool(re.search(r"\b(408|409|425|429|5\d\d)\b|timeout|timed out|temporar|rate.?limit|overloaded|connection|\bdown\b|unavailable|network|broken pipe|reset by peer|refused|gateway|internal server|try again|eof occurred|name resolution|dns", text, re.I))


def chat_with_fallback(config: Any, messages: Any,
                       chat_fn: Any = None, transport: Any = None,
                       fallback_models: Iterable[str] = ()) -> Any:
    """Try the configured model, then fallbacks on transient errors only.

    Auth/validation errors are raised at once (a different model will not
    fix a bad key). The original model is always restored.
    """
    original = getattr(config, "model", ""); messages, chat_fn = ((chat_fn if isinstance(chat_fn, (list, tuple)) else []), messages) if callable(messages) else (messages, chat_fn); fallback_models, transport = (transport, None) if isinstance(transport, (list, tuple)) and not fallback_models else (fallback_models, transport)
    chat_fn = chat_fn or transport; fallback_models = list(fallback_models) or ([getattr(config, "fallback_model", "")] if getattr(config, "fallback_model", "") else []) + list(getattr(config, "fallback_models", []) or []); candidates = [original] + [m for m in fallback_models if m and m != original]
    last: Optional[BaseException] = None
    try:
        for index, model in enumerate(candidates):
            config.model = model
            try:
                return chat_fn(config, messages)
            except Exception as exc:  # provider boundary
                last = exc
                if index == len(candidates) - 1 or not _is_retryable(exc):
                    raise
    finally:
        config.model = original
    raise last  # pragma: no cover - loop always returns or raises


def doctor_report(config: Any, ping: Optional[Callable[[Any], Any]] = None,
                  gateway_token: str = "") -> str:
    lines = ["B3 doctor", "platform: %s" % detect()]
    try:
        lines.append("data dir: %s" % data_dir())
    except Exception:
        lines.append("data dir: (unknown)")
    provider = str(getattr(config, "provider", "") or "")
    profile = find_profile(provider)
    lines.append("provider: %s" % (provider or "(unset)"))
    if profile is not None:
        lines.append("auth: %s%s" % (profile.auth_type,
                                     " (no key needed)" if profile.is_local else ""))
        if profile.notes:
            lines.append("note: %s" % profile.notes)
    lines.append("base_url: %s" % (getattr(config, "base_url", "") or "(unset)"))
    lines.append("model: %s" % (getattr(config, "model", "") or "(unset)")); lines.extend(_doctor_model_lines(provider, config))
    lines.append("api_key: %s" % redact(getattr(config, "api_key", "")))
    if gateway_token:
        lines.append("gateway token: %s" % redact(gateway_token))
    try:
        lines.append(connected_status(config, store=CredentialStore()))
    except Exception:
        lines.append("credentials: (unreadable)")
    if ping is not None:
        try:
            result = ping(config)
            ok, detail = result if isinstance(result, tuple) else (bool(result), "")
            lines.append("ping: %s%s" % ("ok" if ok else "failed",
                                         (" - " + str(detail)) if detail else ""))
        except Exception as exc:
            lines.append("ping: failed - %s" % type(exc).__name__)
    return "\n".join(lines)


__all__ = [
    "AUTH_TYPES", "LOCAL_PLACEHOLDERS", "PROFILES", "ProviderProfile",
    "apply_profile", "chat_with_fallback", "doctor_report", "find_profile",
    "get_profile", "is_placeholder_key", "list_models",
    "normalize_provider_name", "ping_provider", "profile_for_url",
    "provider_names", "redact", "resolve_base_url", "search_profiles",
    "setup_profiles", "validate_base_url", "OPENROUTER_DEFAULT_MODEL", "OPENROUTER_FREE_ROUTER", "OPENROUTER_RECOMMENDED_FREE_MODELS", "describe_providers", "is_free_model", "list_model_details", "model_supports_tools", "parse_model_details", "rank_free_tool_models", "recommended_models", "tool_capability_warning",
]


def describe_providers(config: Any = None) -> str:
    """List the provider catalogue (Hermes providers.py listing behaviour,
    renamed for B3; see NOTICE.md). Marks the configured provider and
    shows auth type, key requirement and the sign-in URL, if any."""
    current = normalize_provider_name(str(getattr(config, "provider", "") or ""))
    lines = ["B3 providers (use /connect <provider> or /provider <provider>):"]
    for profile in PROFILES:
        mark = "*" if profile.name == current else "-"
        key = "no key needed" if profile.is_local else profile.auth_type
        line = "%s %s - %s (%s)" % (mark, profile.name, profile.label, key)
        if profile.default_model:
            line += " model: " + profile.default_model + _recommended_suffix(profile)
        if profile.auth_url:
            line += " sign in: " + profile.auth_url
        lines.append(line)
    return "\n".join(lines)



# MIT notice: provider-profile concepts adapted for B3 (renamed) from
# Hermes Agent (NousResearch/hermes-agent, providers/base.py).
# MIT License -- Copyright (c) 2025 Nous Research. Permission is hereby
# granted, free of charge, to any person obtaining a copy of this software
# and associated documentation files, to deal in the Software without
# restriction, subject to including the above copyright notice and this
# permission notice in all copies or substantial portions of the Software.
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND.
# Nous Portal in B3 is a third-party static-API-key flow via
# https://portal.nousresearch.com, not Hermes Portal OAuth.


# OpenRouter free models verified 2026-12-14 against the public models API
# (GET https://openrouter.ai/api/v1/models and each model's /endpoints
# record): pricing prompt/completion both "0" and "tools"/"tool_choice"
# in supported_parameters. Ranked by OpenRouter top-weekly use among free
# tool-capable models; the first is also the newest of the three
# (2026-12-08, 1,048,576-token context, 16.3T tokens that week, vs 3.97T
# and 2.46T for the two Nemotron models). The catalogue default above is
# OPENROUTER_DEFAULT_MODEL's value. The free catalogue churns, so
# re-verify before trusting this list; rank_free_tool_models() re-ranks
# live model details when online.
OPENROUTER_RECOMMENDED_FREE_MODELS = (
    "meta/muse-ember-1.1:free",
    "nvidia/nemotron-3-ultra-550b-a55b:free",
    "nvidia/nemotron-3.5-super-vl:free",
)
OPENROUTER_DEFAULT_MODEL = OPENROUTER_RECOMMENDED_FREE_MODELS[0]
# "openrouter/free" is not a model: its models-API description says the
# router "selects free models at random", so the routed model may lack
# tool support. B3 never defaults to it and warns if it is chosen.
OPENROUTER_FREE_ROUTER = "openrouter/free"


def recommended_models(provider: Any = "") -> List[str]:
    """Models B3 recommends for a provider, in picker order."""
    profile = find_profile(str(getattr(provider, "name", provider) or ""))
    if profile is not None and profile.name == "openrouter":
        return list(OPENROUTER_RECOMMENDED_FREE_MODELS)
    if profile is not None and profile.default_model:
        return [profile.default_model]
    return []


def parse_model_details(payload: Any) -> List[Dict[str, Any]]:
    """Model records from a /models payload (id, pricing,
    supported_parameters, created, context_length), unlike list_models()
    which keeps only ids. Also accepts a single-model /endpoints record."""
    items: Any = []
    if isinstance(payload, dict):
        data = payload.get("data")
        if isinstance(data, list):
            items = data
        elif isinstance(data, dict):
            items = [data]
        else:
            for field in ("models", "items"):
                if isinstance(payload.get(field), list):
                    items = payload[field]
                    break
            else:
                items = [payload] if payload.get("id") else []
    elif isinstance(payload, list):
        items = payload
    return [dict(item) for item in items if isinstance(item, dict) and item.get("id")]


def _supported_parameters(details: Any) -> Optional[List[str]]:
    if isinstance(details, (list, tuple, set, frozenset)):
        return [str(param) for param in details]
    if isinstance(details, dict):
        params = details.get("supported_parameters")
        if isinstance(params, (list, tuple, set, frozenset)):
            return [str(param) for param in params]
        endpoints = details.get("endpoints")
        if isinstance(endpoints, list):
            merged: List[str] = []
            for endpoint in endpoints:
                for param in _supported_parameters(endpoint) or []:
                    if param not in merged:
                        merged.append(param)
            return merged or None
    return None


def model_supports_tools(details: Any = None) -> Optional[bool]:
    """True/False from model metadata; None when it says nothing.

    Accepts a models-API record, an endpoint record, or a bare
    supported_parameters list."""
    params = _supported_parameters(details)
    if params is None:
        return None
    return "tools" in params


def is_free_model(details: Any) -> bool:
    """True only when pricing is present and prompt+completion are zero."""
    if not isinstance(details, dict):
        return False
    pricing = details.get("pricing")
    if not isinstance(pricing, dict):
        endpoints = details.get("endpoints")
        return isinstance(endpoints, list) and any(
            is_free_model(endpoint) for endpoint in endpoints
        )
    try:
        return float(pricing.get("prompt", "nan")) == 0 and float(
            pricing.get("completion", "nan")
        ) == 0
    except (TypeError, ValueError):
        return False


def rank_free_tool_models(details: Iterable[Any], limit: int = 5) -> List[str]:
    """Free, tool-capable model ids from live /models details, newest
    first, then largest context. Routers and ~latest aliases are excluded:
    B3 recommends a concrete model, never a blind route."""
    ranked = []
    for item in details or []:
        if not isinstance(item, dict):
            continue
        model_id = str(item.get("id") or "").strip()
        if not model_id or model_id == OPENROUTER_FREE_ROUTER or model_id.startswith("~"):
            continue
        if not is_free_model(item) or model_supports_tools(item) is not True:
            continue
        try:
            created = float(item.get("created") or 0)
        except (TypeError, ValueError):
            created = 0.0
        top = item.get("top_provider")
        try:
            context = float(
                item.get("context_length")
                or (top.get("context_length") if isinstance(top, dict) else 0)
                or 0
            )
        except (TypeError, ValueError):
            context = 0.0
        ranked.append((created, context, model_id))
    ranked.sort(key=lambda row: (row[0], row[1]), reverse=True)
    ids: List[str] = []
    for _created, _context, model_id in ranked:
        if model_id not in ids:
            ids.append(model_id)
    return ids[:limit] if limit and limit > 0 else ids


def tool_capability_warning(
    provider: Any = "", model: str = "", details: Any = None
) -> str:
    """Warning when a chosen model is known not to support tools, else "".

    Pass the model's /models record as ``details`` to check any model;
    without it only the random free router is judged (and B3's verified
    list is known-good), so an unverified model is never falsely accused.
    """
    model_id = str(model or "").strip()
    if model_id == OPENROUTER_FREE_ROUTER:
        return (
            "warning: openrouter/free routes to a random free model, which may "
            "not support tools; use %s instead" % OPENROUTER_DEFAULT_MODEL
        )
    if details is None and model_id in OPENROUTER_RECOMMENDED_FREE_MODELS:
        return ""
    if model_supports_tools(details) is False:
        profile = find_profile(str(getattr(provider, "name", provider) or ""))
        hint = ""
        if profile is not None and profile.name == "openrouter":
            hint = "; free tool-capable options: " + ", ".join(
                OPENROUTER_RECOMMENDED_FREE_MODELS
            )
        return (
            "warning: model %s does not list 'tools' in supported_parameters, "
            "so B3 tool calls may fail%s" % (model_id or "(unset)", hint)
        )
    return ""


def list_model_details(
    base_url: str,
    api_key: str = "",
    timeout: float = 15,
    opener: Optional[Callable[..., Any]] = None,
    provider: str = "",
) -> List[Dict[str, Any]]:
    """Like list_models(), but keeps pricing/supported_parameters so a
    picker can rank free tool-capable models and warn about the rest.
    The OpenRouter models API needs no key for this listing."""
    profile = find_profile(provider) if provider else profile_for_url(str(base_url or ""))
    if profile is not None and not profile.supports_model_listing:
        raise RuntimeError(
            "%s does not offer model listing; type a model name" % profile.label
        )
    url = _models_url(base_url)
    request = urllib.request.Request(url, headers=_auth_headers(profile, api_key))
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        raise RuntimeError(
            "model listing failed: HTTP %s from %s" % (exc.code, url)
        ) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise RuntimeError("model listing failed: %s" % type(exc).__name__) from None
    try:
        payload = json.loads(
            raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw
        )
    except (ValueError, TypeError):
        raise RuntimeError("model listing failed: provider did not return JSON") from None
    return parse_model_details(payload)


def _connected_message(profile: ProviderProfile, model: str) -> str:
    message = "Connected %s (%s)" % (profile.label, profile.name)
    warning = tool_capability_warning(profile.name, model)
    return message + ("\n" + warning if warning else "")


def _doctor_model_lines(provider: str, config: Any) -> List[str]:
    lines: List[str] = []
    warning = tool_capability_warning(provider, str(getattr(config, "model", "") or ""))
    if warning:
        lines.append(warning)
    profile = find_profile(provider)
    if profile is not None and profile.name == "openrouter":
        lines.append(
            "recommended free tool-capable models: "
            + ", ".join(OPENROUTER_RECOMMENDED_FREE_MODELS)
        )
    return lines


def _recommended_suffix(profile: ProviderProfile) -> str:
    if profile.name != "openrouter":
        return ""
    return " recommended free (tool-capable): " + ", ".join(
        OPENROUTER_RECOMMENDED_FREE_MODELS
    )
