"""Lane 1 (providers/auth/setup) parity tests. Original B3 tests."""
import io
import json
import os
import stat
import sys
import time
import urllib.error
from pathlib import Path
from types import SimpleNamespace


sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from b3_agent import auth, providers  # noqa: E402
from b3_agent.auth import AuthError, CredentialStore  # noqa: E402
from b3_agent.providers import (  # noqa: E402
    PROFILES, apply_profile, chat_with_fallback, doctor_report, get_profile,
    list_models, ping_provider, profile_for_url, redact, setup_profiles,
    validate_base_url,
)

HERMES_IDS = {
    "actual", "ai-gateway", "alibaba", "alibaba-coding-plan", "anthropic",
    "arcee", "azure-foundry", "bedrock", "commandcode", "custom",
    "deepinfra", "deepseek", "fireworks", "gmi", "huggingface",
    "kilocode", "kimi-coding", "lmstudio", "meta-ai", "minimax", "nebius-token-factory",
    "nous", "novita", "nvidia", "ollama-cloud", "openai-codex",
    "opencode-zen", "openrouter", "qwen-oauth", "router", "stepfun",
    "tencent-tokenhub", "upstage", "vertex", "xai", "xiaomi", "zai",
}


def cfg(**kw):
    base = dict(provider="openai", base_url="https://api.openai.com/v1",
                model="old-model", api_key="sk-old-secret-1234")
    base.update(kw)
    return SimpleNamespace(**base)


class FakeResponse:
    def __init__(self, payload):
        self._raw = json.dumps(payload).encode()

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def opener_for(payloads, seen=None):
    queue = list(payloads)

    def opener(request, timeout=None):
        if seen is not None:
            seen.append(request)
        return FakeResponse(queue.pop(0))

    return opener



# --- Stdlib-only runner (B3 CI has no pytest; Test #433 import failure) ---
import inspect as _inspect  # noqa: E402
import re as _re  # noqa: E402
import tempfile as _tempfile  # noqa: E402
import unittest as _unittest  # noqa: E402


class _Raises:
    """Stand-in for pytest.raises with match= and .value."""

    def __init__(self, exc, match=None):
        self.exc = exc
        self.match = match
        self.value = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        if exc_type is None:
            raise AssertionError(f"did not raise {self.exc}")
        if not issubclass(exc_type, self.exc):
            return False
        self.value = exc
        if self.match and not _re.search(self.match, str(exc)):
            raise AssertionError(f"{exc!r} does not match {self.match!r}")
        return True


class _PytestShim:
    raises = staticmethod(lambda exc, match=None: _Raises(exc, match))


pytest = _PytestShim()


def _run(fn):
    params = _inspect.signature(fn).parameters
    kwargs = {}
    if "tmp_path" in params:
        kwargs["tmp_path"] = Path(_tempfile.mkdtemp(prefix="b3-test-"))
    if "monkeypatch" in params:
        raise AssertionError("monkeypatch fixture not supported by stdlib runner")
    fn(**kwargs)


class ProvidersAuthTests(_unittest.TestCase):
    """Expose the plain test_* functions above to unittest discovery."""


for _name, _fn in list(globals().items()):
    if _name.startswith("test_") and callable(_fn):
        setattr(ProvidersAuthTests, _name, lambda self, fn=_fn: _run(fn))


if __name__ == "__main__":
    _unittest.main()

# ---------------------------------------------------------------- catalogue
def test_catalogue_covers_every_provider_exactly_once():
    assert HERMES_IDS <= set(PROFILES.keys())
    assert {"openai", "google-gemini", "ollama", "local"} <= set(PROFILES.keys())
    assert len(PROFILES) == 41
    assert [p.name for p in setup_profiles()] == list(PROFILES.keys())
    assert setup_profiles()[0].name == "nous"  # wizard lists Nous first


def test_catalogue_entries_are_complete_and_honest():
    for profile in PROFILES.values():
        assert profile.auth_type in providers.AUTH_TYPES, profile.name
        assert profile.label
        if profile.auth_url:
            assert profile.auth_url.startswith("https://"), profile.name
        if profile.auth_type == "api_key":
            assert profile.base_url.startswith("https://"), profile.name
            assert profile.all_env_vars, profile.name
        if profile.is_local:
            assert not profile.needs_key, profile.name
    # Endpoints that used to be blank/wrong.
    assert get_profile("stepfun").base_url == "https://api.stepfun.ai/step_plan/v1"
    assert get_profile("gmi").base_url == "https://api.gmi-serving.com/v1"
    assert get_profile("kilocode").base_url == "https://api.kilo.ai/api/gateway"
    assert get_profile("ai-gateway").base_url == "https://ai-gateway.vercel.sh/v1"
    assert get_profile("actual").base_url == "https://api.actual.inc/v1"
    assert get_profile("qwen-oauth").base_url == "https://portal.qwen.ai/v1"
    assert get_profile("tencent").env_var == "TENCENT_TOKENHUB_API_KEY"
    assert get_profile("lmstudio").env_var == "LM_API_KEY"
    # No impersonating another app's OAuth client.
    for name in ("openai-codex", "qwen-oauth"):
        assert "api key" in get_profile(name).notes.lower()
        assert get_profile(name).auth_type == "oauth_external"


def test_aliases_resolve_without_collisions():
    expected = {
        "codex": "openai-codex", "chatgpt": "openai-codex", "qwen": "qwen-oauth",
        "gemini": "google-gemini", "google": "google-gemini", "claude": "anthropic",
        "lm-studio": "lmstudio", "aws": "bedrock", "gcp": "vertex",
        "azure": "azure-foundry", "kimi": "kimi-coding", "glm": "zai",
        "grok": "xai", "hf": "huggingface", "opencode": "opencode-zen",
        "nous-portal": "nous", "mimo": "xiaomi", "dashscope": "alibaba",
    }
    for alias, canonical in expected.items():
        assert get_profile(alias).name == canonical, alias
        assert get_profile(alias.upper()).name == canonical, alias
    with pytest.raises(KeyError):
        get_profile("no-such-provider")


# ------------------------------------------------------------- apply_profile
def test_switching_provider_never_leaks_stale_key_base_or_model():
    config = cfg()
    apply_profile(config, "deepseek", environ={})
    assert config.provider == "deepseek"
    assert config.api_key == ""  # old OpenAI key must not follow
    assert config.base_url == "https://api.deepseek.com/v1"
    assert config.model == "deepseek-chat"
    apply_profile(config, "custom", environ={})
    assert config.base_url == "" and config.api_key == "" and config.model == ""


def test_local_providers_need_no_key_and_custom_key_is_optional():
    for name in ("ollama", "lmstudio", "local"):
        config = cfg()
        apply_profile(config, name, environ={})
        assert config.api_key == name  # harmless placeholder only
        assert "localhost" in config.base_url or "127.0.0.1" in config.base_url
    config = cfg()
    apply_profile(config, "custom", base_url="http://localhost:9999/v1", environ={})
    assert config.api_key == "" and config.base_url.endswith(":9999/v1")
    assert get_profile("custom").key_optional


def test_env_key_and_base_url_resolution():
    config = cfg()
    apply_profile(config, "anthropic", environ={"ANTHROPIC_TOKEN": "sk-ant-x"})
    assert config.api_key == "sk-ant-x"
    apply_profile(config, "ollama", environ={"OLLAMA_HOST": "http://192.168.1.5:11434"})
    assert config.base_url == "http://192.168.1.5:11434/v1"
    apply_profile(config, "bedrock", environ={"AWS_REGION": "eu-west-1"})
    assert config.base_url == "https://bedrock-runtime.eu-west-1.amazonaws.com"
    with pytest.raises(ValueError):
        apply_profile(cfg(), "bedrock", environ={"AWS_REGION": "not a region!"})
    apply_profile(config, "azure-foundry",
                  environ={"AZURE_FOUNDRY_BASE_URL": "https://res.example.com/v1"})
    assert config.base_url == "https://res.example.com/v1"


def test_validate_base_url():
    assert validate_base_url("api.example.com/v1") == "https://api.example.com/v1"
    assert validate_base_url("localhost:11434/v1") == "http://localhost:11434/v1"
    for bad in ("", "http://api.example.com/v1", "https://user:pw@api.example.com/v1",
                "https://api.example.com/v1?key=secret", "ftp://api.example.com"):
        with pytest.raises(ValueError):
            validate_base_url(bad)


def test_profile_for_url_uses_port_for_local_servers():
    assert profile_for_url("http://localhost:11434/v1").name == "ollama"
    assert profile_for_url("http://127.0.0.1:1234/v1").name == "lmstudio"
    assert profile_for_url("https://openrouter.ai/api/v1").name == "openrouter"
    assert profile_for_url("https://unknown.example.com/v1") is None
    assert profile_for_url("") is None


# -------------------------------------------------------------- model listing
def test_list_models_parses_dedupes_and_sorts():
    opener = opener_for([{"data": [{"id": "b-model"}, {"id": "A-model"},
                                    {"id": "b-model"}, {"name": "models/gem-1"}, ""]}])
    assert list_models("https://api.example.com/v1", "sk-x", opener=opener) == [
        "A-model", "b-model", "gem-1"]
    assert list_models("https://api.example.com/v1", opener=opener_for([["m2", "m1"]])) == ["m1", "m2"]


def test_list_models_auth_headers_per_provider():
    seen = []
    list_models("https://api.anthropic.com/v1", "sk-ant-secret",
                opener=opener_for([{"data": []}], seen), provider="anthropic")
    headers = {k.lower(): v for k, v in seen[0].header_items()}
    assert headers.get("x-api-key") == "sk-ant-secret"
    assert "authorization" not in headers
    seen.clear()
    list_models("http://localhost:11434/v1", "ollama",
                opener=opener_for([{"data": []}], seen), provider="ollama")
    headers = {k.lower(): v for k, v in seen[0].header_items()}
    assert "authorization" not in headers  # placeholder never sent as a key


def test_list_models_errors_never_leak_the_key():
    def failing(request, timeout=None):
        raise urllib.error.HTTPError(request.full_url, 401, "no", {}, io.BytesIO(b"{}"))

    with pytest.raises(RuntimeError) as caught:
        list_models("https://api.example.com/v1", "sk-super-secret", opener=failing)
    assert "401" in str(caught.value) and "sk-super-secret" not in str(caught.value)
    ok, detail = ping_provider("https://api.example.com/v1", "sk-super-secret", opener=failing)
    assert not ok and "sk-super-secret" not in detail
    with pytest.raises(ValueError):
        list_models("", "sk-x")


def test_ping_provider_ok():
    ok, detail = ping_provider("http://localhost:11434/v1", "",
                               opener=opener_for([{"data": [{"id": "llama"}]}]),
                               provider="ollama")
    assert ok and "1 models" in detail


def test_redact_and_doctor_never_show_secret_prefix():
    assert redact("sk-live-abcdefgh1234") == "********1234"
    assert redact("short") == "********"
    assert redact("") == "(none)"
    report = doctor_report(cfg(api_key="sk-live-abcdefgh1234"))
    assert "sk-live" not in report and "********1234" in report


def test_fallback_only_on_transient_errors_and_restores_model():
    calls = []

    def flaky(config, messages):
        calls.append(config.model)
        if config.model == "old-model":
            raise RuntimeError("HTTP 429 rate limit")
        return "ok"

    config = cfg()
    assert chat_with_fallback(config, [], flaky, ["backup"]) == "ok"
    assert calls == ["old-model", "backup"] and config.model == "old-model"

    def unauthorized(config, messages):
        calls.append(config.model)
        raise RuntimeError("HTTP 401 unauthorized")

    calls.clear()
    with pytest.raises(RuntimeError):
        chat_with_fallback(config, [], unauthorized, ["backup"])
    assert calls == ["old-model"] and config.model == "old-model"


# -------------------------------------------------------------------- auth
def test_store_accepts_bare_key_string_and_aliases(tmp_path):
    store = CredentialStore(tmp_path)
    store.set("codex", "sk-bare-key")  # connect.py passes a bare string
    assert store.get("openai-codex")["api_key"] == "sk-bare-key"
    assert store.providers() == ["openai-codex"]
    assert store.remove("chatgpt") is True
    assert store.get("openai-codex") is None
    with pytest.raises(AuthError):
        store.set("openai", "  ")


def test_store_file_is_private_and_corruption_is_quarantined(tmp_path):
    store = CredentialStore(tmp_path)
    store.set("openai", "sk-one")
    if os.name == "posix":
        assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    store.path.write_text("{not json", encoding="utf-8")
    with pytest.raises(AuthError):
        store.get("openai")
    store.set("anthropic", "sk-two")  # quarantines, does not destroy
    assert store.get("anthropic")["api_key"] == "sk-two"
    assert list(tmp_path.glob("credentials.json.corrupt-*"))


def test_is_expired_formats():
    assert auth.is_expired(None)
    assert not auth.is_expired({"api_key": "sk-x"})
    assert auth.is_expired({"expires_at": time.time() - 10})
    assert not auth.is_expired({"expires_at": "2999-01-01T00:00:00Z"})
    assert not auth.is_expired({"expires_at": "not-a-date"})
    assert auth.is_expired({"obtained_at": 1000, "expires_in": 10}, now=2000)


def test_store_token_preserves_non_rotated_refresh(tmp_path):
    store = CredentialStore(tmp_path)
    auth.store_token(store, "nous", {"access_token": "a1", "refresh_token": "r1",
                                     "expires_in": 3600})
    entry = auth.store_token(store, "nous", {"access_token": "a2", "expires_in": 3600})
    assert entry["refresh_token"] == "r1" and entry["access_token"] == "a2"
    assert entry["expires_at"] > time.time()
    with pytest.raises(AuthError):
        auth.store_token(store, "nous", {"error": "invalid_grant"})


def test_refresh_token_flow_and_error(tmp_path):
    store = CredentialStore(tmp_path)
    auth.store_token(store, "nous", {"access_token": "a1", "refresh_token": "r1"})
    entry = auth.refresh_token(store, "nous", "https://idp.example.com/token",
                               "my-client", opener=opener_for(
                                   [{"access_token": "a2", "expires_in": 60}]))
    assert entry["access_token"] == "a2" and entry["refresh_token"] == "r1"
    with pytest.raises(AuthError):
        auth.refresh_token(store, "nous", "https://idp.example.com/token", "my-client",
                           opener=opener_for([{"error": "invalid_grant",
                                               "access_token": "must-not-leak"}]))
    with pytest.raises(AuthError):
        auth.refresh_token(store, "openai", "https://idp.example.com/token", "my-client")


def test_device_code_login_pending_and_slow_down(tmp_path):
    store = CredentialStore(tmp_path)
    payloads = [
        {"device_code": "dc", "user_code": "ABCD", "interval": 1,
         "expires_in": 60, "verification_uri": "https://idp.example.com/device"},
        {"error": "authorization_pending"},
        {"error": "slow_down", "interval": 2},
        {"access_token": "tok", "refresh_token": "ref", "expires_in": 3600},
    ]
    printed, slept = [], []
    entry = auth.device_code_login(
        "nous", "my-client", "https://idp.example.com/device",
        "https://idp.example.com/token", store=store,
        opener=opener_for(payloads), print_fn=printed.append,
        sleep=slept.append, open_browser=False)
    assert entry["access_token"] == "tok"
    assert store.get("nous")["refresh_token"] == "ref"
    assert any("ABCD" in line for line in printed)
    assert slept[0] == 1 and slept[-1] >= 2


def test_device_code_login_denied_and_https_required(tmp_path):
    payloads = [
        {"device_code": "dc", "user_code": "ABCD", "interval": 1,
         "expires_in": 60, "verification_uri": "https://idp.example.com/device"},
        {"error": "access_denied"},
    ]
    with pytest.raises(AuthError, match="denied"):
        auth.device_code_login("nous", "c", "https://idp.example.com/device",
                               "https://idp.example.com/token",
                               store=CredentialStore(tmp_path),
                               opener=opener_for(payloads), print_fn=lambda s: None,
                               sleep=lambda s: None, open_browser=False)
    with pytest.raises(AuthError):
        auth.device_code_login("nous", "c", "http://idp.example.com/device",
                               "https://idp.example.com/token")


def test_pkce_and_authorization_url():
    verifier, challenge = auth.pkce_pair()
    assert verifier and challenge and verifier != challenge
    url = auth.authorization_url("https://idp.example.com/authorize", "my-client",
                                 "http://localhost:8765/callback", scope="openid",
                                 state="xyz", code_challenge=challenge)
    assert "code_challenge_method=S256" in url and "state=xyz" in url
    with pytest.raises(AuthError):
        auth.authorization_url("https://idp.example.com/authorize", "", "http://localhost/cb")


def test_connected_status_local_env_store_expired_and_masked(tmp_path):
    store = CredentialStore(tmp_path)
    assert "no key needed" in auth.connected_status("ollama", store=store, environ={})
    status = auth.connected_status("openai", store=store,
                                   environ={"OPENAI_API_KEY": "sk-env-secret-9999"})
    assert "OPENAI_API_KEY" in status and "sk-env-secret" not in status
    assert "********9999" in status
    auth.store_token(store, "nous", {"access_token": "tok-secret-1111",
                                     "refresh_token": "r", "expires_at": 1})
    status = auth.connected_status("nous", store=store, environ={})
    assert "expired" in status and "refresh" in status
    status = auth.connected_status("deepseek", store=store, environ={})
    assert "not connected" in status and "/connect deepseek" in status
    assert "optional" in auth.connected_status("custom", store=store, environ={})


def test_resolve_and_disconnect(tmp_path):
    store = CredentialStore(tmp_path)
    store.set("openai", "sk-stored")
    config = cfg(api_key="sk-config")
    assert auth.resolve_credential(config, store, {}) == ("sk-stored", "credential store")
    key, source = auth.resolve_credential(config, store, {"OPENAI_API_KEY": "sk-env"})
    assert key == "sk-env" and "OPENAI_API_KEY" in source
    message = auth.disconnect(config, store)
    assert "Disconnected openai" in message
    assert store.get("openai") is None and config.api_key == ""
    local = cfg(provider="ollama", api_key="ollama")
    assert auth.resolve_credential(local, store, {})[0] == "ollama"


def test_auth_status_all_covers_catalogue_masked(tmp_path):
    store = CredentialStore(tmp_path)
    store.set("openai", "sk-all-secret-7777")
    report = auth.auth_status_all(store=store, environ={})
    lines = report.splitlines()
    assert len(lines) == len(PROFILES)
    assert "sk-all-secret" not in report and "********7777" in report



for _name, _fn in list(globals().items()):
    if _name.startswith("test_") and callable(_fn):
        setattr(ProvidersAuthTests, _name, lambda self, fn=_fn: _run(fn))


if __name__ == "__main__":
    _unittest.main()
