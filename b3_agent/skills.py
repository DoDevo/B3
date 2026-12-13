"""Skills for B3.

A skill is a folder with a SKILL.md: simple frontmatter (name,
description) plus instruction body. Built-in skills ship in the
repo `skills/` folder; user skills live in the data directory
`skills/` folder and override or add to built-ins.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass
from pathlib import Path

from .platform_detect import data_dir


def builtin_skills_dir():
    return Path(__file__).resolve().parent.parent / "skills"


def user_skills_dir():
    return data_dir() / "skills"


@dataclass
class Skill:
    name: str
    description: str = ""
    body: str = ""
    path: str = ""
    source: str = "builtin"

    def describe(self):
        return self.name + " - " + self.description + " (" + self.source + ")"

    def context_text(self):
        return ("Active skill: " + self.name + "\n" + self.description
                + "\n\n" + self.body).strip()


def parse_skill_text(text, path="", source="builtin", fallback_name=""):
    name = fallback_name
    description = ""
    body = text.strip()
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) == 3:
            frontmatter, body = parts[1], parts[2].strip()
            for line in frontmatter.splitlines():
                if ":" not in line:
                    continue
                key, value = line.split(":", 1)
                key = key.strip().lower()
                value = value.strip().strip('"').strip("'")
                if key == "name":
                    name = value
                elif key == "description":
                    description = value
    if not name:
        match = re.search(r"^#\s+(.+)$", body, flags=re.MULTILINE)
        name = (match.group(1).strip().lower().replace(" ", "-")
                if match else "skill")
    if not description:
        for line in body.splitlines():
            line = line.strip()
            if line and not line.startswith("#"):
                description = line[:120]
                break
    return Skill(name=name, description=description, body=body,
                 path=str(path), source=source)


def _load_from(folder, source):
    skills = {}
    folder = Path(folder)
    if not folder.is_dir():
        return skills
    for skill_file in sorted(folder.glob("*/SKILL.md")):
        try:
            text = skill_file.read_text(encoding="utf-8")
        except OSError:
            continue
        skill = parse_skill_text(text, path=skill_file, source=source,
                                 fallback_name=skill_file.parent.name)
        skills[skill.name] = skill
    return skills


def load_skills(builtin_dir=None, user_dir=None):
    skills = _load_from(builtin_dir or builtin_skills_dir(), "builtin")
    skills.update(_load_from(user_dir or user_skills_dir(), "user"))
    return [skills[name] for name in sorted(skills)]


def find_skill(name, skills=None):
    skills = load_skills() if skills is None else skills
    wanted = str(name).strip().lower()
    for skill in skills:
        if skill.name.lower() == wanted:
            return skill
    return None


def _safe_name(name):
    cleaned = re.sub(r"[^a-z0-9-]+", "-", str(name).strip().lower()).strip("-")
    return cleaned or "skill"


def save_user_skill(name, description, body, user_dir=None):
    """Save a user skill, keeping previous version as SKILL.md.bak."""
    safe = _safe_name(name)
    folder = Path(user_dir or user_skills_dir()) / safe
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / "SKILL.md"
    if target.exists():
        shutil.copyfile(target, folder / "SKILL.md.bak")
    content = ("---\nname: " + safe + "\ndescription: " + str(description)
               + "\n---\n\n" + str(body).strip() + "\n")
    target.write_text(content, encoding="utf-8")
    return parse_skill_text(content, path=target, source="user",
                            fallback_name=safe)


def rollback_skill(name, user_dir=None):
    folder = Path(user_dir or user_skills_dir()) / _safe_name(name)
    backup = folder / "SKILL.md.bak"
    target = folder / "SKILL.md"
    if not backup.exists():
        return False
    if target.exists():
        shutil.copyfile(target, folder / "SKILL.md.current")
    shutil.copyfile(backup, target)
    return True
