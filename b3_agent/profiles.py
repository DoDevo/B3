"""Config profiles and personas for B3.

Original B3 implementation by MD BIPLOB HOSSAIN. A profile is a named set of
non-secret settings (base URL, model, persona, approval policy, toolsets)
stored in the user data directory. API keys are never copied into profiles.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .platform_detect import data_dir

BUILTIN_PERSONAS: Dict[str, str] = {
    "default": "",
    "concise": "Answer briefly and directly. Prefer short paragraphs and lists.",
    "teacher": "Explain step by step, define new terms, and check understanding.",
    "reviewer": "Review critically: find bugs, risks and simpler alternatives first.",
    "planner": "Start with a short plan, then execute it step by step.",
}
PROFILE_FIELDS = ("base_url", "model", "fallback_model", "provider", "persona",
                  "approval_policy", "toolsets", "temperature", "max_tokens")


def _slug(name: str) -> str:
    slug = re.sub(r"[^a-z0-9_-]+", "-", (name or "").strip().lower()).strip("-")
    return slug or "default"


class ProfileStore:
    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = Path(root) if root else data_dir()
        self.path = self.root / "profiles.json"

    def _load(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("active", "default")
                data.setdefault("profiles", {})
                data.setdefault("personas", {})
                return data
        except (OSError, ValueError):
            pass
        return {"active": "default", "profiles": {}, "personas": {}}

    def _save(self, data: Dict[str, Any]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")

    def list_profiles(self) -> List[str]:
        return sorted(self._load()["profiles"].keys())

    def active(self) -> str:
        return str(self._load().get("active") or "default")

    def create(self, name: str, config: Any) -> str:
        slug = _slug(name)
        data = self._load()
        profile = {field: getattr(config, field) for field in PROFILE_FIELDS
                   if hasattr(config, field)}
        profile["created"] = time.time()
        data["profiles"][slug] = profile
        self._save(data)
        return slug

    def switch(self, name: str, config: Any) -> Optional[Dict[str, Any]]:
        slug = _slug(name)
        data = self._load()
        profile = data["profiles"].get(slug)
        if profile is None:
            return None
        for field in PROFILE_FIELDS:
            if field in profile and hasattr(config, field):
                setattr(config, field, profile[field])
        data["active"] = slug
        self._save(data)
        return profile

    def personas(self) -> Dict[str, str]:
        merged = dict(BUILTIN_PERSONAS)
        merged.update({str(k): str(v) for k, v in self._load()["personas"].items()})
        return merged

    def set_persona(self, name: str, text: str) -> str:
        slug = _slug(name)
        data = self._load()
        data["personas"][slug] = text.strip()
        self._save(data)
        return slug

    def persona_text(self, name: str) -> Optional[str]:
        return self.personas().get(_slug(name))

    def describe(self) -> str:
        data = self._load()
        lines = [f"Active profile: {data.get('active', 'default')}", "Profiles:"]
        if data["profiles"]:
            for name in sorted(data["profiles"]):
                profile = data["profiles"][name]
                lines.append(f"- {name}: model={profile.get('model', '')} "
                             f"base_url={profile.get('base_url', '')} "
                             f"persona={profile.get('persona', 'default')}")
        else:
            lines.append("- (none yet; /profile create <name> saves current settings)")
        lines.append("Personas: " + ", ".join(sorted(self.personas())))
        return "\n".join(lines)
