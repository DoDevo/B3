"""Interactive provider connection: portal URL, hidden key paste, ping."""

from __future__ import annotations

import copy
import getpass

from .auth import CredentialStore
from .client import APIClient
from .providers import apply_profile, get_profile


def _call(fn):
    try: return fn(), None
    except Exception as exc: return None, exc


def connect_instructions(profile):
    lines = [f"Connect {profile.label}", profile.notes]
    if profile.auth_url: lines.append("Open this URL in your browser: " + profile.auth_url)
    if profile.name == "nous": lines.append("Log in at https://portal.nousresearch.com yourself, then create or copy your static Nous API key (API Keys) from the portal.")
    if profile.name == "nous": lines.append("Nous API use may require credits or a subscription; check your portal balance.")
    if profile.name == "nous": lines.append("B3 has no Nous OAuth client of its own and does not impersonate another app, so there is no device-code approval URL to poll.")
    lines.append("Then paste the key at the hidden prompt below (leave empty to cancel; nothing is saved until a real ping succeeds).")
    return "\n".join(lines)


def _connect_local(config, profile):
    apply_profile(config, profile)
    config.save_env(".env")
    return f"Connected {profile.label} ({profile.base_url}); no API key needed. Model: {config.model}"


def connect_provider(config, name, *, getpass_fn=None, ping_fn=None, store=None, print_fn=print):
    profile, _exc = _call(lambda: get_profile(name))
    if profile is None: return f"Unknown provider {name!r}. Run /providers to see the catalogue."
    if not profile.needs_key: return _connect_local(config, profile)
    print_fn(connect_instructions(profile))
    prompt = getpass_fn or getpass.getpass
    key, exc = _call(lambda: prompt(f"Paste your {profile.label} API key (hidden): ").strip())
    if exc is not None or not key: return "Cancelled; nothing saved."
    probe = copy.copy(config)
    probe.api_key, probe.base_url, probe.provider = key, profile.base_url, profile.name
    if profile.default_model: probe.model = profile.default_model
    result, exc = _call(lambda: ping_fn(probe) if ping_fn is not None else APIClient(probe).ping())
    if exc is not None: return f"Not connected: ping to {profile.base_url} failed ({exc}). Nothing saved."
    if isinstance(result, tuple) and not result[0]: return f"Not connected: ping to {profile.base_url} failed ({result[1]}). Nothing saved."
    (store or CredentialStore()).set(profile.name, key)
    apply_profile(config, profile, api_key=key); config.model = profile.default_model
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
# WITHOUT WARRANTY OF ANY KIND. Nous Portal here is the honest third-party
# flow: user logs in at https://portal.nousresearch.com and pastes a static
# API key; B3 claims no Nous OAuth/device-code login of its own.
