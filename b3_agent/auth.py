"""Provider authentication and credential storage for B3.

Original B3 implementation by MD BIPLOB HOSSAIN. Credentials live only in
the per-platform data directory (credentials.json, private permissions) or
the user's .env. They are never committed, logged, or shown unmasked.

Flows supported, all with the user's own client/keys (B3 never
impersonates another app's OAuth client):

* API key paste (stored per provider, masked everywhere it is shown)
* OAuth device-code grant (RFC 8628): request a code, show the
  verification URL and user code, poll until approved/expired, store and
  refresh the token
* OAuth authorization-code + PKCE (RFC 7636) URL/exchange helpers for a
  client_id the user registered themselves
* Refresh-token grant, preserving a non-rotated refresh token
* Local/no-key providers and environment-variable credentials, reported
  honestly by :func:`connected_status`
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import webbrowser
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Mapping, Optional, Tuple, Union

from .platform_detect import data_dir

_PLACEHOLDERS = frozenset({"ollama", "lmstudio", "local", "lm-studio", "none"})
_SECRET_FIELDS = ("api_key", "access_token", "token", "key")


class AuthError(RuntimeError):
    pass


def _normalize(name: Any) -> str:
    text = re.sub(r"[\s_]+", "-", str(name or "").strip().lower())
    return re.sub(r"-+", "-", text).strip("-")


def canonical_provider(name: Any) -> str:
    """Canonical catalogue id for a name/alias (lazy import: no cycle)."""
    try:
        from .providers import find_profile

        profile = find_profile(str(name or ""))
        if profile is not None:
            return profile.name
    except Exception:
        pass
    return _normalize(name)


def mask_secret(value: Any) -> str:
    text = str(value or "")
    if not text:
        return "(none)"
    if text.strip().lower() in _PLACEHOLDERS:
        return "(local placeholder)"
    if len(text) <= 8:
        return "********"
    return "********" + text[-4:]


def _secret_of(credential: Mapping[str, Any]) -> str:
    for field in _SECRET_FIELDS:
        value = str(credential.get(field) or "").strip()
        if value:
            return value
    return ""


class CredentialStore:
    """Per-provider credentials in ``<data_dir>/credentials.json``.

    Writes are atomic (temp file in the same directory, fsync, replace)
    and private (0600 file, 0700 directory where the OS supports it), so a
    crash or a second B3 process cannot leave a half-written or
    world-readable secrets file. A corrupt file is quarantined to
    ``credentials.json.corrupt-<timestamp>`` instead of being silently
    overwritten, so stored credentials are never destroyed by a parse error.
    """

    def __init__(self, root: Optional[Union[Path, str]] = None) -> None:
        self.root = Path(root) if root else data_dir()
        self.path = self.root / "credentials.json"

    # -- storage ------------------------------------------------------
    def _load(self, quarantine: bool = False) -> Dict[str, Any]:
        try:
            raw = self.path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return {}
        except OSError as exc:
            raise AuthError("cannot read credentials file: %s" % exc) from None
        try:
            data = json.loads(raw) if raw.strip() else {}
        except ValueError:
            data = None
        if not isinstance(data, dict):
            if quarantine:
                backup = self.path.with_name(
                    "credentials.json.corrupt-%d" % int(time.time()))
                try:
                    os.replace(self.path, backup)
                except OSError:
                    pass
                return {}
            raise AuthError(
                "credentials file is corrupt; fix or move %s" % self.path)
        return {str(k): v for k, v in data.items() if isinstance(v, dict)}

    def _save(self, data: Dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        try:
            os.chmod(self.root, 0o700)
        except OSError:
            pass  # Windows/Termux may not support POSIX modes
        fd, tmp = tempfile.mkstemp(dir=str(self.root), prefix=".credentials-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump(data, handle, indent=2, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fsync(handle.fileno())
            try:
                os.chmod(tmp, 0o600)
            except OSError:
                pass
            os.replace(tmp, self.path)
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                pass
        except BaseException:
            try:
                os.unlink(tmp)
            except OSError:
                pass
            raise

    # -- CRUD ---------------------------------------------------------
    def get(self, provider: str) -> Optional[Dict[str, Any]]:
        key = canonical_provider(provider)
        data = self._load()
        if key in data:
            return dict(data[key])
        for stored_key, credential in data.items():  # legacy alias keys
            if canonical_provider(stored_key) == key:
                return dict(credential)
        return None

    def set(self, provider: str, credential: Union[str, Mapping[str, Any]]) -> Dict[str, Any]:
        """Store a credential dict, or a bare API-key string."""
        key = canonical_provider(provider)
        if not key:
            raise AuthError("provider name is empty")
        if isinstance(credential, str):
            entry: Dict[str, Any] = {"type": "api_key", "api_key": credential.strip()}
        elif isinstance(credential, Mapping):
            entry = dict(credential)
            entry.setdefault("type", "api_key" if entry.get("api_key") else "oauth")
        else:
            raise AuthError("credential must be a string or a mapping")
        if entry.get("type") not in {"local", "none"} and not _secret_of(entry):
            raise AuthError("refusing to store an empty credential for %s" % key)
        entry["updated_at"] = int(time.time())
        data = self._load(quarantine=True)
        for stored_key in list(data):  # drop legacy alias duplicates
            if canonical_provider(stored_key) == key:
                del data[stored_key]
        data[key] = entry
        self._save(data)
        return dict(entry)

    def remove(self, provider: str) -> bool:
        key = canonical_provider(provider)
        data = self._load(quarantine=True)
        removed = False
        for stored_key in list(data):
            if canonical_provider(stored_key) == key:
                del data[stored_key]
                removed = True
        if removed:
            self._save(data)
        return removed

    delete = remove

    def providers(self) -> List[str]:
        return sorted({canonical_provider(k) for k in self._load()})

    names = providers

    def __contains__(self, provider: str) -> bool:
        return self.get(provider) is not None


def _expiry_epoch(credential: Mapping[str, Any]) -> Optional[float]:
    raw = credential.get("expires_at")
    if raw not in (None, ""):
        if isinstance(raw, (int, float)):
            return float(raw)
        text = str(raw).strip()
        try:
            return float(text)
        except ValueError:
            pass
        try:  # ISO-8601, with or without Z
            parsed = datetime.fromisoformat(text.replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            return parsed.timestamp()
        except ValueError:
            return None
    expires_in = credential.get("expires_in")
    obtained = credential.get("obtained_at") or credential.get("updated_at")
    if expires_in not in (None, "") and obtained not in (None, ""):
        try:
            return float(obtained) + float(expires_in)
        except (TypeError, ValueError):
            return None
    return None


def is_expired(credential: Optional[Mapping[str, Any]], skew: float = 60,
               now: Optional[float] = None) -> bool:
    if not credential:
        return True
    expiry = _expiry_epoch(credential)
    if expiry is None:
        return False  # API keys and undated tokens do not expire here
    return expiry <= (time.time() if now is None else now) + skew


def store_token(store: CredentialStore, provider: str,
                payload: Mapping[str, Any]) -> Dict[str, Any]:
    """Store an OAuth token response, preserving a non-rotated refresh token."""
    if not isinstance(payload, Mapping):
        raise AuthError("token response was not an object")
    access = str(payload.get("access_token") or "").strip()
    if not access:
        raise AuthError("token response had no access_token")
    existing = store.get(provider) or {}
    now = int(time.time())
    entry: Dict[str, Any] = {
        "type": "oauth",
        "access_token": access,
        "refresh_token": str(payload.get("refresh_token") or "").strip()
        or str(existing.get("refresh_token") or ""),
        "token_type": str(payload.get("token_type") or existing.get("token_type") or "Bearer"),
        "scope": str(payload.get("scope") or existing.get("scope") or ""),
        "obtained_at": now,
    }
    expiry = _expiry_epoch(dict(payload, obtained_at=now))
    if expiry is not None:
        entry["expires_at"] = int(expiry)
    if payload.get("id_token"):
        entry["id_token"] = str(payload["id_token"])
    return store.set(provider, entry)


save_token = store_token


def _require_https(url: str, what: str) -> str:
    text = str(url or "").strip()
    parsed = urllib.parse.urlparse(text)
    host = (parsed.hostname or "").lower()
    if parsed.scheme == "https" and host:
        return text
    if parsed.scheme == "http" and host in {"localhost", "127.0.0.1", "::1"}:
        return text  # local development IdP / test server
    raise AuthError("%s must be an https URL" % what)


def _post_form(url: str, data: Mapping[str, str],
               opener: Optional[Callable[..., Any]] = None,
               timeout: float = 30) -> Dict[str, Any]:
    """POST a form, returning parsed JSON. Errors never echo secrets."""
    _require_https(url, "token endpoint")
    body = urllib.parse.urlencode({k: v for k, v in data.items() if v != ""}).encode()
    request = urllib.request.Request(
        url, data=body, method="POST",
        headers={"Content-Type": "application/x-www-form-urlencoded",
                 "Accept": "application/json", "User-Agent": "B3"})
    open_fn = opener or urllib.request.urlopen
    try:
        with open_fn(request, timeout=timeout) as response:
            raw = response.read()
    except urllib.error.HTTPError as exc:
        try:
            payload = json.loads(exc.read().decode("utf-8", "replace"))
        except Exception:
            payload = {}
        if isinstance(payload, dict) and payload.get("error"):
            return payload  # device-flow polling states arrive as 400s
        raise AuthError("auth request failed: HTTP %s" % exc.code) from None
    except (urllib.error.URLError, TimeoutError, OSError) as exc:
        raise AuthError("auth request failed: %s" % type(exc).__name__) from None
    try:
        payload = json.loads(raw.decode("utf-8", "replace") if isinstance(raw, bytes) else raw)
    except (ValueError, TypeError):
        raise AuthError("auth endpoint did not return JSON") from None
    if not isinstance(payload, dict):
        raise AuthError("auth endpoint returned an unexpected response")
    return payload


def _oauth_error(payload: Mapping[str, Any], context: str) -> AuthError:
    code = str(payload.get("error") or "unknown_error")
    description = str(payload.get("error_description") or "").strip()
    # Only the standard error fields; never the whole payload (it may
    # contain device codes or tokens echoed back by a broken server).
    return AuthError("%s: %s%s" % (context, code,
                                   (" - " + description[:200]) if description else ""))


def refresh_token(store: CredentialStore, provider: str, token_url: str,
                  client_id: str, client_secret: str = "",
                  opener: Optional[Callable[..., Any]] = None,
                  timeout: float = 30) -> Dict[str, Any]:
    credential = store.get(provider) or {}
    refresh = str(credential.get("refresh_token") or "").strip()
    if not refresh:
        raise AuthError("no refresh token stored for %s; sign in again" % provider)
    if not str(client_id or "").strip():
        raise AuthError("a client_id you registered is required to refresh")
    payload = _post_form(token_url, {
        "grant_type": "refresh_token",
        "refresh_token": refresh,
        "client_id": str(client_id).strip(),
        "client_secret": str(client_secret or ""),
    }, opener=opener, timeout=timeout)
    if payload.get("error") or not payload.get("access_token"):
        raise _oauth_error(payload, "token refresh failed; sign in again")
    return store_token(store, provider, payload)


def device_code_login(provider: str, client_id: str, device_url: str,
                      token_url: str, scope: str = "",
                      store: Optional[CredentialStore] = None,
                      opener: Optional[Callable[..., Any]] = None,
                      print_fn: Any = None, show: Any = None,
                      sleep: Callable[[float], Any] = time.sleep,
                      open_browser: bool = True,
                      timeout: float = 30) -> Dict[str, Any]:
    """RFC 8628 device-code login with the user's own registered client."""
    if not str(client_id or "").strip():
        raise AuthError("a client_id you registered is required for device login")
    start = _post_form(device_url, {
        "client_id": str(client_id).strip(), "scope": str(scope or ""),
    }, opener=opener, timeout=timeout)
    if start.get("error"):
        raise _oauth_error(start, "device login failed")
    device_code = str(start.get("device_code") or "").strip()
    user_code = str(start.get("user_code") or "").strip()
    verify = str(start.get("verification_uri_complete")
                 or start.get("verification_uri")
                 or start.get("verification_url") or "").strip()
    if not device_code or not user_code or not verify:
        raise AuthError("device login response was incomplete")
    _require_https(verify, "verification URL")
    try:
        interval = max(1.0, float(start.get("interval") or 5))
        expires_in = max(interval, float(start.get("expires_in") or 600))
    except (TypeError, ValueError):
        interval, expires_in = 5.0, 600.0
    print_fn = print_fn or show or print; print_fn("Open %s and enter code %s" % (verify, user_code))
    if open_browser:
        try:
            webbrowser.open(verify)
        except Exception:
            pass  # the printed URL/code are the fallback
    deadline = time.time() + expires_in
    while time.time() < deadline:
        sleep(min(interval, max(0.0, deadline - time.time())))
        payload = _post_form(token_url, {
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "device_code": device_code,
            "client_id": str(client_id).strip(),
        }, opener=opener, timeout=timeout)
        if payload.get("access_token"):
            return store_token(store or CredentialStore(), provider, payload)
        error = str(payload.get("error") or "")
        if error == "authorization_pending":
            continue
        if error == "slow_down":
            try:
                interval = max(interval + 5, float(payload.get("interval") or 0))
            except (TypeError, ValueError):
                interval += 5
            continue
        if error in {"expired_token", "access_denied"}:
            raise AuthError("device login %s; run it again" %
                            ("expired" if error == "expired_token" else "was denied"))
        raise _oauth_error(payload, "device login failed")
    raise AuthError("device login timed out; run it again")


def pkce_pair() -> Tuple[str, str]:
    """(code_verifier, S256 code_challenge) for authorization-code flow."""
    verifier = base64.urlsafe_b64encode(secrets.token_bytes(32)).rstrip(b"=").decode()
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode()
    return verifier, challenge


def authorization_url(authorize_url: str, client_id: str, redirect_uri: str,
                      scope: str = "", state: str = "",
                      code_challenge: str = "") -> str:
    _require_https(authorize_url, "authorization endpoint")
    if not str(client_id or "").strip():
        raise AuthError("a client_id you registered is required")
    params = {
        "response_type": "code",
        "client_id": str(client_id).strip(),
        "redirect_uri": str(redirect_uri or ""),
        "scope": str(scope or ""),
        "state": str(state or secrets.token_urlsafe(16)),
    }
    if code_challenge:
        params["code_challenge"] = code_challenge
        params["code_challenge_method"] = "S256"
    query = urllib.parse.urlencode({k: v for k, v in params.items() if v})
    separator = "&" if "?" in authorize_url else "?"
    return authorize_url + separator + query


def exchange_code(store: CredentialStore, provider: str, token_url: str,
                  client_id: str, code: str, redirect_uri: str = "",
                  code_verifier: str = "", client_secret: str = "",
                  opener: Optional[Callable[..., Any]] = None,
                  timeout: float = 30) -> Dict[str, Any]:
    payload = _post_form(token_url, {
        "grant_type": "authorization_code",
        "code": str(code or "").strip(),
        "redirect_uri": str(redirect_uri or ""),
        "client_id": str(client_id or "").strip(),
        "client_secret": str(client_secret or ""),
        "code_verifier": str(code_verifier or ""),
    }, opener=opener, timeout=timeout)
    if payload.get("error") or not payload.get("access_token"):
        raise _oauth_error(payload, "code exchange failed")
    return store_token(store, provider, payload)


def resolve_credential(config: Any, store: Optional[CredentialStore] = None,
                       environ: Optional[Mapping[str, str]] = None) -> Tuple[str, str]:
    """(secret, source) for the configured provider: env > store > config."""
    provider = canonical_provider(getattr(config, "provider", ""))
    env = os.environ if environ is None else environ
    try:
        from .providers import find_profile

        profile = find_profile(provider)
    except Exception:
        profile = None
    if profile is not None:
        if profile.is_local:
            return profile.name, "local (no key needed)"
        env_key = profile.env_key(env)
        if env_key:
            var = next(v for v in profile.all_env_vars if str(env.get(v) or "").strip())
            return env_key, "environment (%s)" % var
    credential = (store or CredentialStore()).get(provider) if provider else None
    if credential:
        secret = _secret_of(credential)
        if secret and secret.strip().lower() not in _PLACEHOLDERS:
            return secret, "credential store"
    config_key = str(getattr(config, "api_key", "") or "").strip()
    if config_key and config_key.lower() not in _PLACEHOLDERS:
        return config_key, "config"
    return "", ""


def connected_status(config: Any, store: Optional[CredentialStore] = None,
                     environ: Optional[Mapping[str, str]] = None) -> str:
    """One honest, masked status line for a provider/config."""
    if isinstance(config, str):
        provider, config_obj = canonical_provider(config), None
    else:
        provider = canonical_provider(getattr(config, "provider", ""))
        config_obj = config
    if not provider:
        return "credentials: no provider selected; run /connect <provider>"
    profile = None
    try:
        from .providers import find_profile

        profile = find_profile(provider)
    except Exception:
        pass
    label = profile.label if profile is not None else provider
    if profile is not None and profile.is_local:
        return "%s (%s): connected (local, no key needed)" % (label, provider)
    env = os.environ if environ is None else environ
    if profile is not None:
        env_key = profile.env_key(env)
        if env_key:
            var = next(v for v in profile.all_env_vars if str(env.get(v) or "").strip())
            return "%s (%s): connected via %s %s" % (label, provider, var, mask_secret(env_key))
    try:
        credential = (store or CredentialStore()).get(provider)
    except AuthError as exc:
        return "%s (%s): %s" % (label, provider, exc)
    if credential:
        secret = _secret_of(credential)
        if secret and secret.strip().lower() not in _PLACEHOLDERS:
            if is_expired(credential):
                if credential.get("refresh_token"):
                    return "%s (%s): token expired; will refresh on next use" % (label, provider)
                return "%s (%s): token expired; run /connect %s" % (label, provider, provider)
            return "%s (%s): connected %s" % (label, provider, mask_secret(secret))
    config_key = str(getattr(config_obj, "api_key", "") or "").strip() if config_obj else ""
    if config_key and config_key.lower() not in _PLACEHOLDERS:
        return "%s (%s): connected via config %s" % (label, provider, mask_secret(config_key))
    hint = ""
    if profile is not None and profile.auth_url:
        hint = "; get a key at %s" % profile.auth_url
    if profile is not None and profile.key_optional:
        return "%s (%s): no key stored (key is optional for this provider)%s" % (label, provider, hint)
    return "%s (%s): not connected; run /connect %s%s" % (label, provider, provider, hint)


def auth_status_all(store: Optional[CredentialStore] = None,
                    environ: Optional[Mapping[str, str]] = None) -> str:
    """Masked status for every catalogue provider (for /auth)."""
    from .providers import setup_profiles

    store = store or CredentialStore()
    return "\n".join(
        connected_status(profile.name, store=store, environ=environ)
        for profile in setup_profiles())


def disconnect(config: Any, store: Optional[CredentialStore] = None,
               provider: str = "") -> str:
    """Remove a stored credential and clear it from config if active.

    Environment variables are the user's own shell/.env and are not
    touched; the message says so when one is still set.
    """
    target = canonical_provider(provider or getattr(config, "provider", ""))
    if not target:
        return "No provider selected; nothing to disconnect."
    removed = (store or CredentialStore()).remove(target)
    if canonical_provider(getattr(config, "provider", "")) == target:
        config.api_key = ""
    message = ("Disconnected %s; stored credential removed." % target if removed
               else "No stored credential for %s." % target)
    try:
        from .providers import find_profile

        profile = find_profile(target)
        if profile is not None:
            still = [v for v in profile.all_env_vars if str(os.environ.get(v) or "").strip()]
            if still:
                message += " %s is still set in your environment." % ", ".join(still)
    except Exception:
        pass
    return message


__all__ = [
    "AuthError", "CredentialStore", "auth_status_all", "authorization_url",
    "canonical_provider", "connected_status", "device_code_login", "device_code_flow", "device_flow",
    "disconnect", "exchange_code", "is_expired", "mask_secret", "pkce_pair",
    "refresh_token", "resolve_credential", "save_token", "store_token",
]


# Hermes hermes_cli/auth_device_flow.py parity (renamed for B3; see
# NOTICE.md): shared device-code polling with pending/slow_down/expired
# handling. No Hermes client id or secret is used; callers pass their own.
def device_code_flow(device_url, token_url, client_id, *, scope="", opener=None, print_fn=print, show=None, open_browser=False, sleep=time.sleep, timeout=None):
    post = opener or (lambda url, data: _post_form(url, data))
    payload = post(device_url, {"client_id": client_id, **({"scope": scope} if scope else {})})
    if not isinstance(payload, dict) or not payload.get("device_code"):
        raise AuthError("Device authorization failed: " + str(payload.get("error") if isinstance(payload, dict) else payload))
    verify = payload.get("verification_uri_complete") or payload.get("verification_uri") or payload.get("verification_url") or ""
    user_code = str(payload.get("user_code") or "")
    ((open_browser(verify) if callable(open_browser) else webbrowser.open(verify)) if open_browser else None); (show or print_fn or (lambda *a: None))("Open " + str(verify) + (" and enter code " + user_code if user_code else "") + " to approve sign-in.")
    interval = max(0.0, float(payload.get("interval") if payload.get("interval") not in (None, "") else 5))
    deadline = time.time() + float(timeout if timeout is not None else (payload.get("expires_in") if payload.get("expires_in") not in (None, "") else 900))
    while True:
        if time.time() >= deadline:
            raise AuthError("Device authorization timed out; run /connect again.")
        sleep(min(interval, max(0.0, deadline - time.time())))
        token = post(token_url, {"grant_type": "urn:ietf:params:oauth:grant-type:device_code", "device_code": payload["device_code"], "client_id": client_id})
        if isinstance(token, dict) and token.get("access_token"):
            return token
        error = str(token.get("error") or "") if isinstance(token, dict) else ""
        if error == "authorization_pending":
            continue
        if error == "slow_down":
            interval += 5
            continue
        raise AuthError("Device authorization failed: " + (error or str(token)))


device_flow = device_code_flow
_refresh_token_store = refresh_token


def refresh_token(store, provider="", token_url="", client_id="", client_secret="", opener=None):
    if isinstance(store, str):
        post = opener or (lambda url, data: _post_form(url, data))
        data = {"grant_type": "refresh_token", "refresh_token": token_url, "client_id": provider}
        if client_id:
            data["client_secret"] = client_id
        payload = post(store, data)
        if not isinstance(payload, dict) or not payload.get("access_token"):
            raise AuthError("Token refresh failed: " + str(payload.get("error") if isinstance(payload, dict) else payload))
        payload.setdefault("refresh_token", token_url)
        return payload
    return _refresh_token_store(store, provider, token_url, client_id, client_secret, opener)



# MIT notice: auth/device-flow concepts adapted for B3 (renamed) from
# Hermes Agent (NousResearch/hermes-agent, hermes_cli/auth*). MIT License
# -- Copyright (c) 2025 Nous Research. Permission is hereby granted, free
# of charge, to any person obtaining a copy of this software and associated
# documentation files, to deal in the Software without restriction, subject
# to including the above copyright notice and this permission notice in all
# copies or substantial portions of the Software. THE SOFTWARE IS PROVIDED
# "AS IS", WITHOUT WARRANTY OF ANY KIND. No Hermes/Nous OAuth client id or
# secret is reused; Nous Portal for B3 is a static API key from
# https://portal.nousresearch.com (third-party flow, not Portal OAuth).

# --- Browser authentication (Nous Portal + MiniMax Portal) -----------------
# B3 modification by MD BIPLOB HOSSAIN. Structure/logic adapted (renamed
# hermes -> B3, ~/.hermes -> ~/.b3) from Hermes Agent auth files
# (hermes_cli/auth_constants.py, auth_device_flow.py, auth_nous.py,
# auth_minimax.py); Nous MIT notice retained above. B3 never impersonates
# another app's OAuth client: Hermes sends client_id "hermes-cli" to Nous
# Portal (POST /api/oauth/device/code, scope inference:invoke) and Nous
# documents no general third-party OAuth, so B3 runs this exact approve-in-
# browser flow only with an official B3 client id from B3_NOUS_CLIENT_ID.
# MiniMax Portal OAuth (POST /oauth/code + /oauth/token, PKCE) is likewise
# run only with B3_MINIMAX_CLIENT_ID; the shared Hermes/OpenClaw portal
# client id is rejected below and never sent. Without a B3 client id the
# caller falls back to the honest API-key connect flow; no fake connected.
NOUS_PORTAL_URL = "https://portal.nousresearch.com"
NOUS_INFERENCE_URL = "https://inference-api.nousresearch.com/v1"
NOUS_SCOPE = "inference:invoke"
NOUS_AUTH_UNAVAILABLE = (
    "Nous browser authentication needs an official B3 OAuth client id "
    "(set B3_NOUS_CLIENT_ID). Nous Portal issues its approval URL only to "
    "Hermes' registered client and offers no general third-party OAuth, "
    "so B3 will not impersonate Hermes; use a Portal API key instead."
)
MINIMAX_SCOPE = "group_id profile model.completion"
MINIMAX_REGIONS = {
    "global": ("https://api.minimax.io", "https://api.minimax.io/v1"),
    "cn": ("https://api.minimaxi.com", "https://api.minimaxi.com/v1"),
}
MINIMAX_AUTH_UNAVAILABLE = (
    "MiniMax browser authentication needs an official B3 OAuth client id "
    "(set B3_MINIMAX_CLIENT_ID). Hermes/OpenClaw use a shared MiniMax "
    "Portal client that B3 will not impersonate; use a MiniMax API key "
    "from https://platform.minimax.io instead. Any free-trial/Coding Plan "
    "offer is claimed by you on MiniMax's own site, never by B3."
)
# Rejected identifiers only (never sent): Hermes' Nous client and the shared
# MiniMax Portal client used by Hermes/OpenClaw.
_REJECTED_CLIENT_IDS = {"hermes-cli", "78257093-7e40-4613-99e0-527b14b39113"}


def _b3_client_id(env_name, environ=None):
    env = os.environ if environ is None else environ
    value = str(env.get(env_name) or "").strip()
    if value.lower() in _REJECTED_CLIENT_IDS:
        raise AuthError(
            env_name + " is another app's OAuth client id; B3 will not "
            "impersonate Hermes/OpenClaw. Register a B3 client instead."
        )
    return value


def nous_client_id(environ=None):
    return _b3_client_id("B3_NOUS_CLIENT_ID", environ)


def minimax_client_id(environ=None):
    return _b3_client_id("B3_MINIMAX_CLIENT_ID", environ)


def _poll_token(post, url, data, interval, deadline, sleep):
    while True:
        if time.time() >= deadline:
            raise AuthError("Authentication timed out; run /connect again.")
        sleep(min(interval, max(0.0, deadline - time.time())))
        try:
            token = post(url, data)
        except AuthError as exc:
            message = str(exc)
            if "authorization_pending" in message or '"pending"' in message:
                continue
            if "slow_down" in message:
                interval += 5
                continue
            raise
        if isinstance(token, dict) and token.get("access_token"):
            return token
        error = str(token.get("error") or "") if isinstance(token, dict) else ""
        status = str(token.get("status") or "") if isinstance(token, dict) else ""
        if error == "authorization_pending" or status == "pending":
            continue
        if error == "slow_down":
            interval += 5
            continue
        raise AuthError("Authentication failed: " + (error or status or str(token)))


def _show_approval(payload, label, print_fn, open_browser):
    verify = (payload.get("verification_uri_complete")
              or payload.get("verification_uri") or "")
    user_code = str(payload.get("user_code") or "")
    if print_fn:
        print_fn(label + " authentication: open this URL and approve:")
        if verify:
            print_fn("  " + verify)
        if user_code:
            print_fn("  Code: " + user_code)
        print_fn("Waiting for approval...")
    if verify and open_browser:
        try:
            open_browser(verify) if callable(open_browser) else webbrowser.open(verify)
        except Exception:
            pass
    return verify


def _store_auth_token(store, provider, token, extra):
    store = store or CredentialStore()
    entry = store_token(store, provider, token)
    entry = entry if isinstance(entry, dict) else (store.get(provider) if hasattr(store, "get") else None); entry = entry if isinstance(entry, dict) else {}; entry.setdefault("api_key", token.get("access_token", "")); entry.setdefault("access_token", token.get("access_token", "")); entry.update(extra)
    store.set(provider, entry)
    return entry


def nous_device_login(store=None, environ=None, opener=None, print_fn=print,
                      open_browser=True, sleep=time.sleep, timeout=None):
    """Nous Portal device-code login (approve in browser -> connected).

    Same user-facing function as Hermes, with B3 identity: request a device
    code, show/open the approval URL + code, poll until approved, store the
    token in ~/.b3. Requires an official B3 client id (see above)."""
    client_id = nous_client_id(environ)
    if not client_id:
        raise AuthError(NOUS_AUTH_UNAVAILABLE)
    post = opener or (lambda url, data: _post_form(url, data))
    payload = post(NOUS_PORTAL_URL + "/api/oauth/device/code",
                   {"client_id": client_id, "scope": NOUS_SCOPE})
    if not isinstance(payload, dict) or not payload.get("device_code"):
        raise AuthError("Nous authentication failed: " + str(payload))
    _show_approval(payload, "Nous Portal", print_fn, open_browser)
    interval = max(1.0, float(payload.get("interval") or 5))
    expires = float(timeout if timeout is not None else payload.get("expires_in") or 900)
    token = _poll_token(
        post, NOUS_PORTAL_URL + "/api/oauth/token",
        {"grant_type": "device_code", "client_id": client_id,
         "device_code": payload["device_code"]},
        interval, time.time() + expires, sleep)
    return _store_auth_token(store, "nous", token, {
        "auth_method": "oauth_device_code", "base_url": NOUS_INFERENCE_URL})


def minimax_device_login(store=None, environ=None, region="global", opener=None,
                         print_fn=print, open_browser=True, sleep=time.sleep,
                         timeout=None):
    """MiniMax Portal OAuth login (approve in browser -> connected).

    Adapted from Hermes auth_minimax.py: PKCE user-code request to
    POST {oauth_base}/oauth/code, approval URL shown/opened, poll
    POST {oauth_base}/oauth/token until approved, token stored in ~/.b3
    with its region/base_url. Requires an official B3 client id."""
    client_id = minimax_client_id(environ)
    if not client_id:
        raise AuthError(MINIMAX_AUTH_UNAVAILABLE)
    region = str(region or "global").lower()
    if region not in MINIMAX_REGIONS:
        raise AuthError("MiniMax region must be 'global' or 'cn'.")
    oauth_base, inference_base = MINIMAX_REGIONS[region]
    post = opener or (lambda url, data: _post_form(url, data))
    verifier = base64.urlsafe_b64encode(os.urandom(32)).decode().rstrip("=")
    challenge = base64.urlsafe_b64encode(
        hashlib.sha256(verifier.encode()).digest()).decode().rstrip("=")
    state = base64.urlsafe_b64encode(os.urandom(16)).decode().rstrip("=")
    payload = post(oauth_base + "/oauth/code", {
        "response_type": "code", "client_id": client_id, "scope": MINIMAX_SCOPE,
        "code_challenge": challenge, "code_challenge_method": "S256",
        "state": state})
    if not isinstance(payload, dict) or not payload.get("user_code"):
        raise AuthError("MiniMax authentication failed: " + str(payload))
    _show_approval(payload, "MiniMax Portal", print_fn, open_browser)
    interval = float(payload.get("interval") or 2000)
    interval = interval / 1000.0 if interval > 100 else max(1.0, interval)
    expires = float(timeout if timeout is not None
                    else payload.get("expired_in") or payload.get("expires_in") or 300000)
    if timeout is None and expires > 10000:
        expires /= 1000.0
    token = _poll_token(
        post, oauth_base + "/oauth/token",
        {"grant_type": "urn:ietf:params:oauth:grant-type:user_code",
         "client_id": client_id, "user_code": payload["user_code"],
         "code_verifier": verifier},
        interval, time.time() + expires, sleep)
    if token.get("expires_in") and float(token["expires_in"]) > 10000:
        token = dict(token, expires_in=float(token["expires_in"]) / 1000.0)
    return _store_auth_token(store, "minimax", token, {
        "auth_method": "oauth_device_code", "region": region,
        "base_url": inference_base})


def refresh_provider_token(store, provider, environ=None, opener=None):
    """Refresh a stored Nous/MiniMax OAuth token; returns updated entry."""
    store = store or CredentialStore()
    entry = store.get(provider) or {}
    refresh = entry.get("refresh_token")
    if not refresh:
        raise AuthError("No refresh token stored for " + provider + "; reconnect.")
    post = opener or (lambda url, data: _post_form(url, data))
    if provider == "nous":
        url = NOUS_PORTAL_URL + "/api/oauth/token"
        client_id = nous_client_id(environ)
    elif provider == "minimax":
        oauth_base, _ = MINIMAX_REGIONS.get(entry.get("region") or "global",
                                            MINIMAX_REGIONS["global"])
        url = oauth_base + "/oauth/token"
        client_id = minimax_client_id(environ)
    else:
        raise AuthError("Token refresh is not supported for " + provider + ".")
    if not client_id:
        raise AuthError("Set the official B3 client id to refresh " + provider + ".")
    token = post(url, {"grant_type": "refresh_token", "client_id": client_id,
                       "refresh_token": refresh})
    if not isinstance(token, dict) or not token.get("access_token"):
        raise AuthError("Token refresh failed for " + provider + ".")
    token.setdefault("refresh_token", refresh)
    extra = {k: entry[k] for k in ("auth_method", "region", "base_url") if k in entry}
    return _store_auth_token(store, provider, token, extra)
