"""Skill validation, versions and usage statistics for B3.

Original B3 implementation by MD BIPLOB HOSSAIN. Usage counts live in the
user data directory and feed /improve, so frequently used skills are the
first candidates for refinement.
"""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .platform_detect import data_dir

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9_-]*$")
SECRET_RE = re.compile(r"(sk-[A-Za-z0-9_-]{12,}|api[_-]?key\s*[:=]\s*\S+|password\s*[:=]\s*\S+)", re.I)


def parse_frontmatter(text: str) -> Dict[str, str]:
    meta: Dict[str, str] = {}
    if not text.startswith("---"):
        return meta
    end = text.find("\n---", 3)
    if end == -1:
        return meta
    for line in text[3:end].splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            meta[key.strip().lower()] = value.strip().strip('"').strip("'")
    return meta


def validate_skill_text(text: str, folder_name: str = "") -> Dict[str, Any]:
    errors: List[str] = []
    warnings: List[str] = []
    meta = parse_frontmatter(text)
    name = meta.get("name", "")
    description = meta.get("description", "")
    version = meta.get("version", "")
    if not meta:
        errors.append("missing YAML frontmatter (--- name/description ---)")
    if not name:
        errors.append("frontmatter is missing name")
    elif not NAME_RE.match(name):
        errors.append(f"name {name!r} must be lowercase letters, digits, - or _")
    if folder_name and name and folder_name != name:
        warnings.append(f"folder {folder_name!r} does not match skill name {name!r}")
    if not description:
        errors.append("frontmatter is missing description")
    elif len(description) < 20:
        warnings.append("description is very short; B3 uses it to decide when the skill applies")
    if version and not re.match(r"^\d+(\.\d+){0,2}$", version):
        warnings.append(f"version {version!r} is not a simple number like 1.0")
    body = text.split("---", 2)[-1] if meta else text
    if len(body.strip()) < 80:
        warnings.append("skill body is very short")
    for section in ("when to use", "instructions"):
        if section not in text.lower():
            warnings.append(f"missing recommended section: {section}")
    if SECRET_RE.search(text):
        errors.append("skill appears to contain a secret; remove keys/passwords")
    return {"ok": not errors, "errors": errors, "warnings": warnings,
            "name": name, "description": description, "version": version or "unversioned"}


def validate_skill(path: Path) -> Dict[str, Any]:
    path = Path(path)
    file = path / "SKILL.md" if path.is_dir() else path
    try:
        text = file.read_text(encoding="utf-8")
    except OSError as exc:
        return {"ok": False, "errors": [str(exc)], "warnings": [], "name": "",
                "description": "", "version": "unversioned"}
    return validate_skill_text(text, file.parent.name)


def format_validation(result: Dict[str, Any]) -> str:
    lines = [f"Skill {result.get('name') or '(unnamed)'} v{result.get('version')}: "
             + ("OK" if result["ok"] else "INVALID")]
    lines += [f"- error: {item}" for item in result["errors"]]
    lines += [f"- warning: {item}" for item in result["warnings"]]
    return "\n".join(lines)


class SkillUsage:
    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = Path(root) if root else data_dir()
        self.path = self.root / "skill-usage.json"

    def _load(self) -> Dict[str, Any]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, dict) else {}
        except (OSError, ValueError):
            return {}

    def record(self, name: str, success: bool = True) -> Dict[str, Any]:
        if not name:
            return {}
        data = self._load()
        entry = data.get(name) or {"uses": 0, "successes": 0, "last_used": 0}
        entry["uses"] = int(entry.get("uses", 0)) + 1
        if success:
            entry["successes"] = int(entry.get("successes", 0)) + 1
        entry["last_used"] = time.time()
        data[name] = entry
        self.root.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(data, indent=2), encoding="utf-8")
        return entry

    def stats(self) -> Dict[str, Any]:
        return self._load()

    def summary(self) -> str:
        data = self._load()
        if not data:
            return "No skill usage recorded yet."
        lines = ["Skill usage (most used first):"]
        for name, entry in sorted(data.items(), key=lambda item: -int(item[1].get("uses", 0))):
            uses = int(entry.get("uses", 0))
            successes = int(entry.get("successes", 0))
            rate = round(100 * successes / uses) if uses else 0
            lines.append(f"- {name}: {uses} uses, {rate}% successful")
        lines.append("Tip: run /improve on a frequently used skill to refine it.")
        return "\n".join(lines)
