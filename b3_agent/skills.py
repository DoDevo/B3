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


# --- Hermes-parity skill metadata, discovery and rendering (original B3 code) ---
import json as _json
import os as _os
import sys as _sys
import time as _time

SKILL_SUPPORT_DIRS = ("references", "templates", "scripts", "assets")
SKILL_EXCLUDE_DIRS = {".archive", ".quarantine", ".hub", ".curator_backups", "__pycache__"}


def _scalar(value):
    value = value.strip()
    if value in ("", "~", "null", "Null", "NULL"):
        return "" if value == "" else None
    if value.lower() in ("true", "yes", "on"):
        return True
    if value.lower() in ("false", "no", "off"):
        return False
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        return [_scalar(p) for p in inner.split(",")] if inner else []
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
        try:
            return _json.loads(value) if value[0] == '"' else value[1:-1].replace("''", "'")
        except Exception:
            return value[1:-1]
    try:
        return int(value)
    except ValueError:
        pass
    try:
        return float(value)
    except ValueError:
        return value


def parse_skill_frontmatter(text):
    """Return (metadata dict, body) for --- frontmatter, incl. nested maps/lists."""
    lines = str(text or "").splitlines()
    if not lines or lines[0].strip() != "---":
        return {}, str(text or "").strip()
    end = None
    for i in range(1, len(lines)):
        if lines[i].strip() in ("---", "..."):
            end = i
            break
    if end is None:
        return {}, str(text or "").strip()
    root = {}
    # stack entries: (indent, container, parent_container, key_in_parent)
    stack = [(-1, root, None, None)]
    for raw in lines[1:end]:
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        indent = len(raw) - len(raw.lstrip(" "))
        stripped = raw.strip()
        while len(stack) > 1 and indent <= stack[-1][0]:
            stack.pop()
        _, parent, grandparent, parent_key = stack[-1]
        if isinstance(parent, dict) and "__block__" in parent and indent > stack[-1][0]:
            holder, key, style = parent["__block__"]
            sep = " " if style.startswith(">") and holder.get(key) else "\n" if holder.get(key) else ""
            holder[key] = str(holder.get(key) or "") + sep + stripped
            continue
        if stripped.startswith("- ") or stripped == "-":
            item = _scalar(stripped[1:].strip())
            if isinstance(parent, list):
                parent.append(item)
            elif grandparent is not None and parent_key is not None:
                if not isinstance(grandparent.get(parent_key), list):
                    grandparent[parent_key] = []
                grandparent[parent_key].append(item)
                stack[-1] = (stack[-1][0], grandparent[parent_key], grandparent, parent_key)
            continue
        if ":" not in stripped:
            continue
        if isinstance(parent, list):
            parent = {}
            if grandparent is not None and parent_key is not None:
                grandparent[parent_key] = parent
            stack[-1] = (stack[-1][0], parent, grandparent, parent_key)
        key, _, value = stripped.partition(":")
        key = key.strip().strip("\"'")
        value = value.strip()
        if value in ("|", ">", "|-", ">-"):
            parent[key] = ""
            stack.append((indent, {"__block__": (parent, key, value)}, parent, key))
        elif value == "":
            child = []
            parent[key] = child
            stack.append((indent, child, parent, key))
        else:
            parent[key] = _scalar(value)
    def _clean(node):
        if isinstance(node, dict):
            return {k: _clean(v) for k, v in node.items() if k != "__block__"}
        if isinstance(node, list):
            return [_clean(v) for v in node]
        return node
    cleaned = _clean(root)
    for k, v in list(cleaned.items()):
        if v == []:
            cleaned[k] = {}
    return cleaned, "\n".join(lines[end + 1:]).strip()


def _as_tuple(value):
    if value is None:
        return ()
    if isinstance(value, (list, tuple, set)):
        return tuple(str(v).strip() for v in value if str(v).strip())
    return tuple(p.strip() for p in str(value).replace(";", ",").split(",") if p.strip())


@dataclass
class SkillRecord:
    name: str
    description: str = ""
    body: str = ""
    path: str = ""
    source: str = "user"
    category: str = ""
    version: str = ""
    author: str = ""
    license: str = ""
    platforms: tuple = ()
    tags: tuple = ()
    related_skills: tuple = ()
    requires_tools: tuple = ()
    requires_toolsets: tuple = ()
    requires_env: tuple = ()
    fallback_for_tools: tuple = ()
    fallback_for_toolsets: tuple = ()
    config: dict = None
    metadata: dict = None

    @property
    def skill_dir(self):
        return str(Path(self.path).parent) if self.path else ""

    def qualified_name(self):
        return (self.category + "/" + self.name) if self.category else self.name

    def to_dict(self):
        return {"name": self.name, "description": self.description, "path": self.path,
                "source": self.source, "category": self.category, "version": self.version,
                "author": self.author, "license": self.license,
                "platforms": list(self.platforms), "tags": list(self.tags),
                "related_skills": list(self.related_skills),
                "requires_tools": list(self.requires_tools),
                "requires_toolsets": list(self.requires_toolsets),
                "requires_env": list(self.requires_env)}


def load_skill_record(path, source="user", category=""):
    path = Path(path)
    text = path.read_text(encoding="utf-8", errors="replace")
    meta, body = parse_skill_frontmatter(text)
    hermes = {}
    if isinstance(meta.get("metadata"), dict):
        hermes = meta["metadata"].get("hermes") or meta["metadata"].get("b3") or {}
        if not isinstance(hermes, dict):
            hermes = {}
    def pick(*keys):
        for src in (meta, hermes):
            for k in keys:
                if src.get(k) not in (None, "", {}, []):
                    return src[k]
        return ""
    name = str(pick("name") or path.parent.name)
    return SkillRecord(
        name=name, description=str(pick("description") or ""), body=body,
        path=str(path), source=source, category=category or str(pick("category") or ""),
        version=str(pick("version") or ""), author=str(pick("author") or ""),
        license=str(pick("license") or ""), platforms=_as_tuple(pick("platforms")),
        tags=_as_tuple(pick("tags")), related_skills=_as_tuple(pick("related_skills")),
        requires_tools=_as_tuple(pick("requires_tools")),
        requires_toolsets=_as_tuple(pick("requires_toolsets")),
        requires_env=_as_tuple(pick("requires_env", "required_environment_variables")),
        fallback_for_tools=_as_tuple(pick("fallback_for_tools")),
        fallback_for_toolsets=_as_tuple(pick("fallback_for_toolsets")),
        config=meta.get("config") if isinstance(meta.get("config"), dict) else {},
        metadata=meta)


def _platform_ok(platforms, platform=None):
    if not platforms:
        return True
    current = (platform or _sys.platform).lower()
    aliases = {"win32": ("windows", "win32", "win"), "darwin": ("macos", "darwin", "mac", "osx"),
               "linux": ("linux", "posix")}
    accepted = aliases.get(current, (current,))
    return any(str(p).lower() in accepted for p in platforms)


def skill_is_active(record, disabled=(), platform=None, available_tools=None,
                    available_toolsets=None, env=None):
    disabled = {str(d).strip().lower() for d in (disabled or ())}
    if record.name.lower() in disabled or record.qualified_name().lower() in disabled:
        return False
    if not _platform_ok(record.platforms, platform):
        return False
    tools = set(available_tools or ())
    toolsets = set(available_toolsets or ())
    if available_tools is not None and not set(record.requires_tools) <= tools:
        return False
    if available_toolsets is not None and not set(record.requires_toolsets) <= toolsets:
        return False
    if tools & set(record.fallback_for_tools):
        return False
    if toolsets & set(record.fallback_for_toolsets):
        return False
    environ = _os.environ if env is None else env
    if record.requires_env and any(not environ.get(k) for k in record.requires_env):
        return False
    return True


def discover_skill_records(root=None, external_dirs=(), disabled=(), platform=None,
                           available_tools=None, available_toolsets=None, env=None,
                           include_inactive=False):
    """Recursive category-aware discovery; local root wins over external dirs."""
    roots = [(Path(root) if root else user_skills_dir(), "user")]
    roots += [(Path(d).expanduser(), "external") for d in (external_dirs or ())]
    found = {}
    for base, source in roots:
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in _os.walk(base, followlinks=False):
            dirnames[:] = [d for d in dirnames if d not in SKILL_EXCLUDE_DIRS
                           and not (Path(dirpath) / d).is_symlink()]
            if "SKILL.md" not in filenames:
                continue
            skill_dir = Path(dirpath)
            rel = skill_dir.relative_to(base)
            category = "/".join(rel.parts[:-1])
            try:
                record = load_skill_record(skill_dir / "SKILL.md", source=source, category=category)
            except OSError:
                continue
            if record.name in found:
                continue
            if include_inactive or skill_is_active(record, disabled, platform, available_tools,
                                                   available_toolsets, env):
                found[record.name] = record
    return [found[k] for k in sorted(found)]


def external_skill_dirs(config=None, env=None):
    environ = _os.environ if env is None else env
    dirs = []
    skills_cfg = (config or {}).get("skills") if isinstance(config, dict) else None
    if isinstance(skills_cfg, dict):
        dirs += [str(d) for d in _as_tuple(skills_cfg.get("external_dirs"))]
    raw = environ.get("B3_SKILLS_EXTERNAL_DIRS") or environ.get("HERMES_SKILLS_EXTERNAL_DIRS") or ""
    dirs += [p for p in raw.split(_os.pathsep) if p.strip()]
    seen, out = set(), []
    for d in dirs:
        expanded = str(Path(d).expanduser())
        if expanded not in seen:
            seen.add(expanded)
            out.append(expanded)
    return out


def disabled_skill_names(config=None):
    skills_cfg = (config or {}).get("skills") if isinstance(config, dict) else None
    if isinstance(skills_cfg, dict):
        return list(_as_tuple(skills_cfg.get("disabled")))
    return []


def render_skill_body(body, skill_dir="", session_id="", run_inline_shell=False, shell_runner=None):
    text = str(body or "")
    for token in ("${B3_SKILL_DIR}", "${HERMES_SKILL_DIR}", "${SKILL_DIR}"):
        text = text.replace(token, str(skill_dir or ""))
    text = text.replace("${SESSION_ID}", str(session_id or ""))
    if run_inline_shell and shell_runner is not None:
        def _run(match):
            try:
                return str(shell_runner(match.group(1).strip()))
            except Exception as exc:
                return "[inline shell failed: " + str(exc) + "]"
        text = re.sub(r"!`([^`]+)`", _run, text)
    return text


def supporting_files(skill_dir):  # Hermes agent/skill_commands.py _supporting_files parity for B3 (MIT; see NOTICE.md)
    base = Path(skill_dir)
    out = {}
    for name in SKILL_SUPPORT_DIRS:
        folder = base / name
        out[name] = sorted(p.relative_to(base).as_posix() for p in folder.rglob("*")
                           if p.is_file() and not p.is_symlink()) if folder.is_dir() else []
    return out


def read_supporting_file(skill_dir, relative_path, max_bytes=262144):
    base = Path(skill_dir).resolve()
    target = (base / str(relative_path)).resolve()
    if base not in target.parents and target != base:
        raise ValueError("supporting file escapes the skill directory")
    if target.suffix.lower() in (".exe", ".dll", ".so", ".dylib", ".bin"):
        raise ValueError("binary supporting files are not loaded as text")
    return target.read_bytes()[:max_bytes].decode("utf-8", errors="replace")


def validate_skill_fields(name, description=""):
    problems = []
    if not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", str(name or "")):
        problems.append("name must be 1-64 chars of lowercase letters, digits, '-' or '_'")
    if len(str(description or "")) > 1024:
        problems.append("description must be at most 1024 characters")
    if "\n" in str(description or ""):
        problems.append("description must be a single line")
    return problems


def skill_frontmatter_text(name, description="", version="", author="", license="",
                           platforms=(), tags=(), related_skills=()):
    problems = validate_skill_fields(name, description)
    if problems:
        raise ValueError("; ".join(problems))
    lines = ["---", "name: " + _json.dumps(str(name)),
             "description: " + _json.dumps(str(description or ""))]
    for key, value in (("version", version), ("author", author), ("license", license)):
        if value:
            lines.append(key + ": " + _json.dumps(str(value)))
    for key, value in (("platforms", platforms), ("tags", tags), ("related_skills", related_skills)):
        if value:
            lines.append(key + ": [" + ", ".join(_json.dumps(str(v)) for v in value) + "]")
    lines.append("---")
    return "\n".join(lines) + "\n"


def _usage_path(home=None):
    return (Path(home) if home else user_skills_dir()) / ".usage.json"


def load_skill_usage(home=None):
    try:
        data = _json.loads(_usage_path(home).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def record_skill_use(name, kind="use", home=None, created_by=None):
    if kind not in ("use", "view", "patch"):
        raise ValueError("usage kind must be use, view or patch")
    path = _usage_path(home)
    path.parent.mkdir(parents=True, exist_ok=True)
    data = load_skill_usage(home)
    entry = data.get(name) if isinstance(data.get(name), dict) else {}
    now = _time.time()
    entry.setdefault("created_at", now)
    entry.setdefault("first_seen_at", now)
    if created_by:
        entry.setdefault("created_by", created_by)
    entry[kind + "_count"] = int(entry.get(kind + "_count") or 0) + 1
    entry["last_" + kind + "_at"] = now
    entry["last_used_at"] = now
    data[name] = entry
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(_json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    tmp.replace(path)
    return entry


def skill_usage_summary(home=None):
    rows = []
    for name, entry in sorted(load_skill_usage(home).items()):
        if isinstance(entry, dict):
            rows.append({"name": name, "use_count": int(entry.get("use_count") or 0),
                         "view_count": int(entry.get("view_count") or 0),
                         "patch_count": int(entry.get("patch_count") or 0),
                         "last_used_at": entry.get("last_used_at"),
                         "created_by": entry.get("created_by", ""),
                         "pinned": bool(entry.get("pinned"))})
    return rows


__all__ = ["Skill", "builtin_skills_dir", "user_skills_dir", "parse_skill_text",
           "load_skills", "find_skill", "save_user_skill", "rollback_skill",
           "SkillRecord", "parse_skill_frontmatter", "load_skill_record",
           "discover_skill_records", "skill_is_active", "external_skill_dirs",
           "disabled_skill_names", "render_skill_body", "supporting_files",
           "read_supporting_file", "validate_skill_fields", "skill_frontmatter_text",
           "load_skill_usage", "record_skill_use", "skill_usage_summary"]
