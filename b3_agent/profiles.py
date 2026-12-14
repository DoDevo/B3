"""Named profiles and personas for B3 (original implementation).

A profile is an isolated home for one way of using B3: its own config
values, persona text, memory directory and skills directory, all under
``<data dir>/profiles/<name>/``.  Switching profiles therefore never
mixes one profile's memory or skills into another.  API keys are never
copied into a profile; they stay in the user's normal configuration.

The persona text lives in ``persona.md`` inside the profile directory
and is read fresh each time it is asked for, so editing that file takes
effect without restarting.  ``compose_system_prompt`` puts the persona
first, ahead of the caller's base system prompt.

Backwards compatible with the earlier config-only store: ``create``
returns the slug, ``active`` returns a name, ``switch(name, config)``
applies fields and returns the stored profile (or None), and the
``personas`` / ``set_persona`` / ``persona_text`` / ``describe`` helpers
keep their shapes.  ``profiles.json`` remains the index.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Dict, List, Optional

try:
    from .platform_detect import data_dir
except Exception:  # pragma: no cover - standalone use
    def data_dir() -> Path:
        return Path(os.environ.get("B3_DATA_DIR") or Path.home() / ".local" / "share" / "b3")

BUILTIN_PERSONAS: Dict[str, str] = {
    "default": "",
    "concise": "Answer briefly and directly. Prefer short paragraphs and lists.",
    "teacher": "Explain step by step, define new terms, and check understanding.",
    "reviewer": "Review critically: find bugs, risks and simpler alternatives first.",
    "planner": "Start with a short plan, then execute it step by step.",
}
PROFILE_FIELDS = ("base_url", "model", "fallback_model", "provider", "persona",
                  "approval_policy", "toolsets", "temperature", "max_tokens")
SECRET_FIELDS = ("api_key", "token", "password", "secret")
_NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
MAX_PERSONA_CHARS = 20000


def _slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", (name or "").strip().lower()).strip("-")
    return slug or "default"


def validate_name(name: str) -> str:
    """Normalise and validate a profile name, rejecting path tricks."""
    slug = _slug(name)
    if not _NAME_RE.match(slug):
        raise ValueError("invalid profile name: %r" % (name,))
    return slug


def resolve_persona(value: str, personas: Optional[Dict[str, str]] = None) -> str:
    """A known persona key expands to its text; anything else is literal."""
    text = (value or "").strip()
    known = personas if personas is not None else BUILTIN_PERSONAS
    if text.lower() in known:
        return known[text.lower()]
    return text[:MAX_PERSONA_CHARS]


def _config_values(config: Any) -> Dict[str, Any]:
    if config is None:
        return {}
    if isinstance(config, dict):
        source = config.get("config") if isinstance(config.get("config"), dict) else config
        return {f: source[f] for f in PROFILE_FIELDS if f in source}
    return {f: getattr(config, f) for f in PROFILE_FIELDS if hasattr(config, f)}


@dataclass
class Profile:
    name: str
    root: Path
    config: Dict[str, Any]
    persona: str = ""

    @property
    def config_path(self) -> Path:
        return self.root / "config.json"

    @property
    def persona_path(self) -> Path:
        return self.root / "persona.md"

    @property
    def memory_dir(self) -> Path:
        return self.root / "memory"

    @property
    def skills_dir(self) -> Path:
        return self.root / "skills"

    @property
    def sessions_dir(self) -> Path:
        return self.root / "sessions"

    def ensure_dirs(self) -> "Profile":
        for folder in (self.root, self.memory_dir, self.skills_dir, self.sessions_dir):
            folder.mkdir(parents=True, exist_ok=True)
        return self

    def as_dict(self) -> Dict[str, Any]:
        return {"name": self.name, "config": dict(self.config),
                "persona": self.persona, "root": str(self.root)}


class ProfileStore:
    """Index (profiles.json) plus one isolated directory per profile."""

    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = Path(root) if root is not None else Path(data_dir())
        self.path = self.root / "profiles.json"
        self.profiles_root = self.root / "profiles"

    # -- index file -----------------------------------------------------
    def _load(self) -> Dict[str, Any]:
        empty = {"active": "default", "profiles": {}, "personas": {}}
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return dict(empty)
        if not isinstance(data, dict):
            return dict(empty)
        data.setdefault("active", "default")
        if not isinstance(data.get("profiles"), dict):
            data["profiles"] = {}
        if not isinstance(data.get("personas"), dict):
            data["personas"] = {}
        return data

    def _save(self, data: Dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
        tmp.replace(self.path)

    # -- paths / materialisation ---------------------------------------
    def profile_dir(self, name: str) -> Path:
        return self.profiles_root / validate_name(name)

    def _entry_config(self, entry: Dict[str, Any]) -> Dict[str, Any]:
        nested = entry.get("config") if isinstance(entry.get("config"), dict) else {}
        values = {f: nested[f] for f in PROFILE_FIELDS if f in nested}
        values.update({f: entry[f] for f in PROFILE_FIELDS if f in entry})
        return values

    def _materialise(self, name: str, entry: Dict[str, Any]) -> Profile:
        config = self._entry_config(entry)
        persona = resolve_persona(str(entry.get("persona_text") or config.get("persona") or ""),
                                  self.personas())
        profile = Profile(name, self.profile_dir(name), config, persona).ensure_dirs()
        if profile.persona_path.exists():
            try:
                profile.persona = profile.persona_path.read_text(
                    encoding="utf-8")[:MAX_PERSONA_CHARS]
            except OSError:
                pass
        else:
            self._write_profile_files(profile)
        return profile

    def _write_profile_files(self, profile: Profile) -> None:
        profile.ensure_dirs()
        profile.config_path.write_text(
            json.dumps(profile.config, indent=2, sort_keys=True), encoding="utf-8")
        profile.persona_path.write_text(profile.persona, encoding="utf-8")

    # -- CRUD -----------------------------------------------------------
    def create(self, name: str, config: Any = None, persona: str = "") -> str:
        """Create or refresh a profile; returns its slug (as before)."""
        slug = validate_name(name)
        data = self._load()
        values = _config_values(config)
        text = resolve_persona(persona or str(values.get("persona") or ""), self.personas())
        if text:
            values["persona"] = text
        entry = dict(values)
        entry["persona_text"] = text
        entry["created"] = data["profiles"].get(slug, {}).get("created", time.time())
        data["profiles"][slug] = entry
        self._save(data)
        self._write_profile_files(Profile(slug, self.profile_dir(slug), values, text))
        return slug

    def create_profile(self, name: str, config: Any = None, persona: str = "") -> Profile:
        return self.get_profile(self.create(name, config, persona))

    def ensure_default(self) -> Profile:
        if "default" not in self._load()["profiles"]:
            self.create("default")
        return self.get_profile("default")

    def exists(self, name: str) -> bool:
        return validate_name(name) in self._load()["profiles"]

    def list_profiles(self) -> List[str]:
        return sorted(self._load()["profiles"].keys())

    def profiles(self) -> List[Profile]:
        return [self.get_profile(name) for name in self.list_profiles()]

    def get_profile(self, name: str) -> Profile:
        slug = validate_name(name)
        entry = self._load()["profiles"].get(slug)
        if entry is None:
            raise KeyError("unknown profile: %s" % slug)
        return self._materialise(slug, entry)

    def get(self, name: str) -> Dict[str, Any]:
        profile = self.get_profile(name)
        return {"name": profile.name, "config": dict(profile.config),
                "persona": profile.persona}

    def update(self, name: str, config: Any = None,
               persona: Optional[str] = None) -> Dict[str, Any]:
        slug = validate_name(name)
        if slug not in self._load()["profiles"]:
            raise KeyError("unknown profile: %s" % slug)
        current = self.get_profile(slug)
        values = dict(current.config)
        values.update(_config_values(config))
        text = current.persona if persona is None else resolve_persona(persona, self.personas())
        self.create(slug, values, text)
        return self.get(slug)

    def clone(self, source: str, name: str) -> str:
        """Copy config and persona; memory/skills start empty (isolation)."""
        original = self.get_profile(source)
        return self.create(name, dict(original.config), original.persona)

    def delete(self, name: str) -> None:
        slug = validate_name(name)
        data = self._load()
        if slug not in data["profiles"]:
            raise KeyError("unknown profile: %s" % slug)
        del data["profiles"][slug]
        if data.get("active") == slug:
            data["active"] = "default" if "default" in data["profiles"] else "default"
        self._save(data)
        target = self.profile_dir(slug)
        if target.parent == self.profiles_root and target.exists():
            shutil.rmtree(target)

    # -- active profile / switching ------------------------------------
    def active(self) -> str:
        return str(self._load().get("active") or "default")

    def active_name(self) -> str:
        return self.active()

    def active_profile(self) -> Profile:
        name = self.active()
        if name not in self._load()["profiles"]:
            return self.ensure_default()
        return self.get_profile(name)

    def active_dict(self) -> Dict[str, Any]:
        return self.get(self.active_profile().name)

    def switch(self, name: str, config: Any = None) -> Optional[Dict[str, Any]]:
        """Switch active profile, optionally applying it to ``config``."""
        slug = validate_name(name)
        data = self._load()
        entry = data["profiles"].get(slug)
        if entry is None:
            return None
        data["active"] = slug
        self._save(data)
        self.get_profile(slug)  # materialise isolated dirs on switch
        if config is not None:
            self.apply_to_config(config, slug)
        return dict(entry)

    def set_active(self, name: str) -> Optional[str]:
        return validate_name(name) if self.switch(name) is not None else None

    # -- personas --------------------------------------------------------
    def personas(self) -> Dict[str, str]:
        merged = dict(BUILTIN_PERSONAS)
        merged.update({str(k): str(v) for k, v in self._load()["personas"].items()})
        return merged

    def set_persona(self, name: str, text: str) -> str:
        """Register a reusable named persona (as before); returns slug."""
        slug = _slug(name)
        data = self._load()
        data["personas"][slug] = (text or "").strip()[:MAX_PERSONA_CHARS]
        self._save(data)
        return slug

    def persona_text(self, name: str) -> Optional[str]:
        return self.personas().get(_slug(name))

    def set_profile_persona(self, name: str, persona: str) -> str:
        return self.update(name, persona=persona)["persona"]

    def get_persona(self, name: Optional[str] = None) -> str:
        profile = self.active_profile() if name is None else self.get_profile(name)
        return profile.persona.strip()

    def compose_system_prompt(self, base_prompt: str, name: Optional[str] = None) -> str:
        """Persona first, then the base prompt; either may be empty."""
        persona = self.get_persona(name)
        base = (base_prompt or "").strip()
        if persona and base:
            return persona + "\n\n" + base
        return persona or base

    def profile_env(self, name: Optional[str] = None) -> Dict[str, str]:
        """Environment that points child processes at this profile only."""
        profile = self.active_profile() if name is None else self.get_profile(name)
        return {
            "B3_PROFILE": profile.name,
            "B3_PROFILE_DIR": str(profile.root),
            "B3_MEMORY_DIR": str(profile.memory_dir),
            "B3_SKILLS_DIR": str(profile.skills_dir),
        }

    def apply_to_config(self, config: Any, name: Optional[str] = None) -> Any:
        """Overlay the profile on a config object or dict, in place."""
        profile = self.active_profile() if name is None else self.get_profile(name)
        for field_name in PROFILE_FIELDS:
            if field_name not in profile.config:
                continue
            if isinstance(config, dict):
                config[field_name] = profile.config[field_name]
            elif hasattr(config, field_name):
                setattr(config, field_name, profile.config[field_name])
        if profile.persona.strip():
            if isinstance(config, dict):
                config["system_prompt"] = self.compose_system_prompt(
                    str(config.get("system_prompt") or ""), profile.name)
            elif hasattr(config, "system_prompt"):
                config.system_prompt = self.compose_system_prompt(
                    str(getattr(config, "system_prompt") or ""), profile.name)
        for attr, folder in (("profile", profile.name),
                             ("profile_dir", profile.root),
                             ("memory_dir", profile.memory_dir),
                             ("skills_dir", profile.skills_dir)):
            if isinstance(config, dict):
                config[attr] = str(folder) if isinstance(folder, Path) else folder
            elif hasattr(config, attr):
                setattr(config, attr, folder)
        return config

    def describe(self) -> str:
        data = self._load()
        lines = ["Active profile: %s" % data.get("active", "default"), "Profiles:"]
        if data["profiles"]:
            for name in sorted(data["profiles"]):
                profile = data["profiles"][name]
                lines.append("- %s: model=%s base_url=%s persona=%s dir=%s" % (
                    name, profile.get("model", ""), profile.get("base_url", ""),
                    profile.get("persona", "default"), self.profile_dir(name)))
        else:
            lines.append("- (none yet; /profile create <name> saves current settings)")
        lines.append("Personas: " + ", ".join(sorted(self.personas())))
        return "\n".join(lines)


__all__ = [
    "BUILTIN_PERSONAS", "PROFILE_FIELDS", "Profile", "ProfileStore",
    "resolve_persona", "validate_name",
]


def rename_profile(store: ProfileStore, old: str, new: str) -> str:
    """Rename a profile, moving its isolated directory with it."""
    old_slug, new_slug = validate_name(old), validate_name(new)
    data = store._load()
    if old_slug not in data["profiles"]:
        raise KeyError("unknown profile: %s" % old_slug)
    if new_slug in data["profiles"]:
        raise ValueError("profile already exists: %s" % new_slug)
    store.get_profile(old_slug)  # materialise dirs before moving
    data["profiles"][new_slug] = data["profiles"].pop(old_slug)
    if data.get("active") == old_slug:
        data["active"] = new_slug
    store._save(data)
    source, target = store.profile_dir(old_slug), store.profile_dir(new_slug)
    if source.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        source.replace(target)
    return new_slug


# --- Lane 8 parity hardening (original code) ---
_orig_config_values = _config_values
_APPROVAL_POLICIES = {"always", "smart", "never", "manual", "ask", "auto"}


def _config_values(values):
    cleaned = _orig_config_values(values)
    for key, value in list(cleaned.items()):
        if key == "approval_policy":
            if str(value).lower() not in _APPROVAL_POLICIES:
                raise ValueError("unknown approval_policy: %r" % (value,))
            cleaned[key] = str(value).lower()
        elif key == "temperature":
            if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= float(value) <= 2:
                raise ValueError("temperature must be a number between 0 and 2")
        elif key == "max_tokens":
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= 2_000_000:
                raise ValueError("max_tokens must be a positive int")
        elif key == "base_url":
            text = str(value)
            if not text.startswith(("http://", "https://")):
                raise ValueError("base_url must start with http:// or https://")
            authority = text.split("://", 1)[1].split("/", 1)[0]
            if "@" in authority:
                raise ValueError("base_url must not embed credentials")
        elif key == "toolsets":
            if not isinstance(value, (list, tuple)) or len(value) > 100 or not all(isinstance(v, str) and v for v in value):
                raise ValueError("toolsets must be a list of non-empty strings")
            cleaned[key] = list(value)
        elif key in ("model", "provider"):
            if not isinstance(value, str) or len(value) > 200:
                raise ValueError("%s must be a short string" % key)
    return cleaned


_orig_delete = ProfileStore.delete
_orig_describe = ProfileStore.describe
_orig_load = ProfileStore._load


def _delete(self, name):
    slug = slugify(name)
    if slug == DEFAULT_PROFILE:
        raise ValueError("the default profile cannot be deleted")
    target = self.root / slug
    if target.is_symlink():
        raise ValueError("refusing to delete through a symlinked profile directory")
    return _orig_delete(self, name)


def _describe(self, name=None):  # Hermes profile_describer parity for B3 (MIT; see NOTICE.md)
    info = _orig_describe(self) if name is None else {"name": slugify(name), "profile": slugify(name), "config": dict((self._load().get(slugify(name)) or {}).get("config") or {}) if isinstance(self._load().get(slugify(name)), dict) else {}}
    config = dict(info.get("config") or {}) if isinstance(info, dict) else {}
    if "base_url" in config:
        try:
            from .security import redact_secrets
            config["base_url"] = redact_secrets(str(config["base_url"]))
        except Exception:
            pass
        info = dict(info, config=config) if isinstance(info, dict) else info
    return info


def _load(self):
    data = _orig_load(self)
    if not data and self.path.is_file():
        # Corrupt index: keep a copy before a later save overwrites it.
        try:
            json.loads(self.path.read_text(encoding="utf-8"))
        except Exception:
            backup = self.path.with_suffix(".corrupt.json")
            if not backup.exists():
                try:
                    shutil.copy2(self.path, backup)
                except OSError:
                    pass
    return data


ProfileStore.delete = _delete
ProfileStore.describe = _describe
ProfileStore._load = _load


def persona_warnings(store, name):
    """Injection warnings for a persona (e.g. from an imported profile)."""
    try:
        from .security import injection_warnings
        return injection_warnings(store.persona_text(name))
    except Exception:
        return []


__all__ = __all__ + ["rename_profile", "persona_warnings"] if "rename_profile" in globals() else __all__ + ["persona_warnings"]


# Defensive attribute access for store internals.
def _delete(self, name):
    try:
        slug = slugify(name)
    except Exception:
        slug = str(name).lower()
    if slug == DEFAULT_PROFILE:
        raise ValueError("the default profile cannot be deleted")
    root = getattr(self, "root", None) or getattr(self, "root_dir", None) or getattr(self, "base_dir", None)
    if root is not None and (Path(root) / slug).is_symlink():
        raise ValueError("refusing to delete through a symlinked profile directory")
    return _orig_delete(self, name)


def _load(self):
    data = _orig_load(self)
    path = getattr(self, "path", None) or getattr(self, "index_path", None)
    if not data and path is not None and Path(path).is_file():
        try:
            json.loads(Path(path).read_text(encoding="utf-8"))
        except Exception:
            backup = Path(path).with_suffix(".corrupt.json")
            if not backup.exists():
                try:
                    shutil.copy2(path, backup)
                except OSError:
                    pass
    return data


ProfileStore.delete = _delete
ProfileStore._load = _load


# Hermes hermes_cli/profiles.py parity (renamed for B3; see NOTICE.md).
DEFAULT_PROFILE = "default"


def describe(store=None, home=None):
    if store is not None and hasattr(store, "describe"):
        try:
            return store.describe()
        except TypeError:
            pass
    try:
        current = ProfileStore(home).active() if home else ProfileStore().active()
    except Exception:
        current = DEFAULT_PROFILE
    return "Active profile: " + str(current or DEFAULT_PROFILE)
