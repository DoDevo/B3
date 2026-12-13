"""Provider authentication and credential storage for B3.

Original B3 implementation by MD BIPLOB HOSSAIN. Credentials live only in
the per-platform data directory (credentials.json, private permissions) or
the user's .env. They are never committed, logged, or shown unmasked.
Device-code flow follows the standard OAuth device grant: request a code,
show the verification URL and user code, poll the token endpoint until the
user approves, then store the token and refresh it when expired.
"""

from __future__ import annotations

import json
import os
import time
import urllib.parse
import urllib.request
import webbrowser
from pathlib import Path
from typing import Any, Callable, Dict, Optional

from .platform_detect import data_dir


class AuthError(RuntimeError):
    pass


class CredentialStore:
    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = Path(root) if root else data_dir()
        self.path = self.root / "credentials.json"

    def _load(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def _save(self, data: Dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        try:
            os.chmod(self.path, 0o600)
        except OSError:
            pass  # Windows ACLs differ; file still stays in the user data dir

    def set(self, provider: str, credential: Dict[str, Any]) -> None:
        data = self._load()
        entry = dict(credential)
        entry["saved_at"] = time.time()
        data[provider] = entry
        self._save(data)

    def get(self, provider: str) -> Optional[Dict[str, Any]]:
        entry = self._load().get(provider)
        return entry if isinstance(entry, dict) else None

    def delete(self, provider: str) -> bool:
        data = self._load()
        if provider not in data:
            return False
        del data[provider]
        self._save(data)
        return True

    def providers(self) -> list:
        return sorted(self._load().keys())

    def is_expired(self, provider: str, skew: int = 60) -> bool:
        entry = self.get(provider) or {}
        expires = float(entry.get("expires_at") or 0)
        return bool(expires) and time.time() + skew >= expires


def _post_form(url: str, params: Dict[str, str],
               opener: Optional[Callable[..., Any]] = None,
               timeout: int = 30) -> Dict[str, Any]:
    data = urllib.parse.urlencode(params).encode("utf-8")
    request = urllib.request.Request(url, data=data, method="POST")
    request.add_header("Content-Type", "application/x-www-form-urlencoded")
    request.add_header("Accept", "application/json")
    open_fn = opener or urllib.request.urlopen
    try:
        if opener is not None:
            result = opener(url, params)
            return result if isinstance(result, dict) else json.loads(result)
        with open_fn(request, timeout=timeout) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        try:
            return json.loads(exc.read().decode("utf-8"))
        except Exception:
            raise AuthError(f"auth request failed: HTTP {exc.code}")


def device_code_flow(device_url: str, token_url: str, client_id: str,
                     scope: str = "", opener: Optional[Callable[..., Any]] = None,
                     show: Callable[[str], None] = print,
                     open_browser: bool = True,
                     sleep: Callable[[float], None] = time.sleep,
                     now: Callable[[], float] = time.time) -> Dict[str, Any]:
    """Run an OAuth device-code flow and return the token payload."""
    params = {"client_id": client_id}
    if scope:
        params["scope"] = scope
    start = _post_form(device_url, params, opener=opener)
    device_code = start.get("device_code")
    user_code = start.get("user_code", "")
    verify_url = (start.get("verification_uri_complete") or start.get("verification_uri") or start.get("verification_url") or start.get("verify_url") or "")
    if not device_code or not verify_url:
        raise AuthError(f"provider did not return a device code: {start.get('error', start)}")
        show(f"Open this URL to connect: {verify_url}")
        if user_code:
            show(f"Enter this code: {user_code}")
        if open_browser:
            try:
                webbrowser.open(verify_url)
            except Exception:
                pass
        interval = max(1, int(start.get("interval") or 5))
        deadline = now() + int(start.get("expires_in") or 900)
        while now() < deadline:
            sleep(interval)
            result = _post_form(token_url, {
                "client_id": client_id, "device_code": device_code,
                "grant_type": "urn:ietf:params:oauth:grant-type:device_code"}, opener=opener)
            if result.get("access_token"):
                return result
            error = result.get("error", "")
            if error == "authorization_pending":
                continue
            if error == "slow_down":
                interval += 5
                continue
            raise AuthError(f"device auth failed: {error or result}")
        raise AuthError("device auth timed out; run /connect again")


def refresh_token(token_url: str, client_id: str, refresh: str,
                  opener: Optional[Callable[..., Any]] = None) -> Dict[str, Any]:
    result = _post_form(token_url, {"client_id": client_id, "refresh_token": refresh,
                                    "grant_type": "refresh_token"}, opener=opener)
    if not result.get("access_token"):
        raise AuthError(f"token refresh failed: {result.get('error', result)}")
    return result


def store_token(store: CredentialStore, provider: str, payload: Dict[str, Any]) -> Dict[str, Any]:
    entry = {"type": "oauth", "access_token": payload.get("access_token", ""),
             "refresh_token": payload.get("refresh_token", ""),
             "expires_at": time.time() + int(payload.get("expires_in") or 3600)}
    store.set(provider, entry)
    return entry


def connected_status(provider_id: str, config: Any,
                     store: Optional[CredentialStore] = None) -> str:
    """Real status: stored credential or matching saved key, never cosmetic."""
    store = store or CredentialStore()
    entry = store.get(provider_id)
    if entry and entry.get("access_token"):
        return "connected (expired, will refresh)" if store.is_expired(provider_id) else "connected"
    if entry and entry.get("api_key"):
        return "connected"
    if getattr(config, "provider", "") == provider_id and getattr(config, "api_key", ""):
        return "connected"
    return "not connected"
