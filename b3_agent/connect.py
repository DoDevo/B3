"""Interactive provider connection: browser authentication, else API key.

B3 modification by MD BIPLOB HOSSAIN. For Nous and MiniMax, /connect first
tries real browser authentication (approval URL + code, poll, ping verify)
when an official B3 OAuth client id is configured; otherwise it explains
exactly why no approval URL can be offered and falls back to the honest
portal API-key flow (open portal, hidden paste, ping). Nothing is reported
connected until a real ping succeeds.
"""

from __future__ import annotations

import copy
import getpass

from .auth import (CredentialStore, MINIMAX_AUTH_UNAVAILABLE,
                   NOUS_AUTH_UNAVAILABLE, minimax_client_id,
                   minimax_device_login, nous_client_id, nous_device_login)
from .client import APIClient
from .providers import apply_profile, get_profile


def _call(fn):
    try:
        return fn(), None
    except Exception as exc:
        return None, exc


def connect_instructions(profile):
    lines = [f"Connect {profile.label}", profile.notes]
    if profile.auth_url:
        lines.append("Open this URL in your browser: " + profile.auth_url)
    if profile.name == "nous":
        lines.append("Log in at https://portal.nousresearch.com yourself, then create or copy your static Nous API key (API Keys) from the portal.")
        lines.append("Nous API use may require credits or a subscription; check your portal balance.")
        lines.append(NOUS_AUTH_UNAVAILABLE)
    if profile.name == "minimax":
        lines.append("Log in at https://platform.minimax.io yourself; any free-trial or Coding Plan offer is claimed there by you, never by B3.")
        lines.append(MINIMAX_AUTH_UNAVAILABLE)
    lines.append("Then paste the key at the hidden prompt below (leave empty to cancel; nothing is saved until a real ping succeeds).")
    return "\n".join(lines)


def _connect_local(config, profile):
    apply_profile(config, profile)
    config.save_env(".env")
    return f"Connected {profile.label} ({profile.base_url}); no API key needed. Model: {config.model}"


def _ping(config, profile, key, base_url, ping_fn):
    probe = copy.copy(config)
    probe.api_key, probe.base_url, probe.provider = key, base_url, profile.name
    if profile.default_model:
        probe.model = profile.default_model
    result, exc = _call(lambda: ping_fn(probe) if ping_fn is not None else APIClient(probe).ping())
    if exc is not None:
        return str(exc)
    if isinstance(result, tuple) and not result[0]:
        return str(result[1])
    return None


def _try_authentication(config, profile, store, print_fn, ping_fn, environ, auth_login_fn):
    """Browser-approval authentication; returns message or None to fall back."""
    if profile.name not in ("nous", "minimax"):
        return None
    login_fn = auth_login_fn
    if login_fn is None:
        client_id, exc = _call(lambda: nous_client_id(environ) if profile.name == "nous" else minimax_client_id(environ))
        if exc is not None:
            print_fn(str(exc))
            return None
        if not client_id:
            return None  # instructions explain why; API-key fallback follows
        login_fn = nous_device_login if profile.name == "nous" else minimax_device_login
    entry, exc = _call(lambda: login_fn(store=store, environ=environ, print_fn=print_fn))
    if exc is not None or not entry:
        print_fn(f"{profile.label} authentication did not complete ({exc}); falling back to API key.")
        return None
    key = entry.get("api_key") or entry.get("access_token") or ""
    base_url = entry.get("base_url") or profile.base_url
    error = _ping(config, profile, key, base_url, ping_fn)
    if error:
        remove, _ = _call(lambda: store.remove(profile.name))
        return f"Not connected: authentication succeeded but ping to {base_url} failed ({error}). Token removed; nothing saved."
    apply_profile(config, profile, api_key=key)
    config.base_url = base_url
    config.model = profile.default_model
    config.save_env(".env")
    model_note = config.model or "(set one with /model <name>; see /models)"
    return f"Connected {profile.label} via browser authentication; verified by ping to {base_url}. Model: {model_note}"


def connect_provider(config, name, *, getpass_fn=None, ping_fn=None, store=None, print_fn=print, environ=None, auth_login_fn=None):
    profile, _exc = _call(lambda: get_profile(name))
    if profile is None:
        return f"Unknown provider {name!r}. Run /providers to see the catalogue."
    if not profile.needs_key:
        return _connect_local(config, profile)
    store = store or CredentialStore()
    authenticated = _try_authentication(config, profile, store, print_fn, ping_fn, environ, auth_login_fn)
    if authenticated:
        return authenticated
    print_fn(connect_instructions(profile))
    prompt = getpass_fn or getpass.getpass
    key, exc = _call(lambda: prompt(f"Paste your {profile.label} API key (hidden): ").strip())
    if exc is not None or not key:
        return "Cancelled; nothing saved."
    error = _ping(config, profile, key, profile.base_url, ping_fn)
    if error:
        return f"Not connected: ping to {profile.base_url} failed ({error}). Nothing saved."
    store.set(profile.name, key)
    apply_profile(config, profile, api_key=key)
    config.model = profile.default_model
    config.save_env(".env")
    model_note = config.model or "(set one with /model <name>; see /models)"
    return f"Connected {profile.label}; verified by ping to {profile.base_url}. Model: {model_note}"


# MIT notice: provider-connect concepts adapted for B3 (renamed) from
# Hermes Agent (NousResearch/hermes-agent). MIT License -- Copyright (c)
# 2025 Nous Research. Permission is hereby granted, free of charge, to any
# person obtaining a copy of this software and associated documentation
# files, to deal in the Software without restriction, subject to including
# the above copyright notice and this permission notice in all copies or
# substantial portions of the Software. THE SOFTWARE IS PROVIDED "AS IS",
# WITHOUT WARRANTY OF ANY KIND. Browser authentication runs only with an
# official B3 OAuth client id; B3 never impersonates Hermes/OpenClaw.
