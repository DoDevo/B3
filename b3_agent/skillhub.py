"""Skill hub and learning-loop helpers for B3 (original implementation).

A skill is a folder containing ``SKILL.md``: a small frontmatter block
(``name``, ``description``, optional ``version``/``tags``) followed by
Markdown instructions.  Supporting files may sit beside it.  Installed
skills live under ``<data-dir>/skills/<name>/`` -- the same place
``b3_agent.skills`` already reads user skills from -- so a hub install
needs no extra wiring to be discovered.

Trust model: nothing fetched from the network is written until it has
been validated *and* explicitly approved (``approved=True`` or an
``approve_fn`` that accepts the summary text).  Validation checks the
frontmatter, size limits, symlinks and a short list of risky shell
patterns, which are reported as warnings for the approver to judge.

Bookkeeping is two JSON sidecars in the skills root: ``.hub.json``
(where each skill came from) and ``.usage.json`` (how often it ran).
Only the standard library is used; network and git access go through
injectable callables so tests never touch the real network.
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
import urllib.request
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from .skills import user_skills_dir

__all__ = [
    "SkillHubError", "parse_frontmatter", "validate_skill_text",
    "validate_skill_dir", "skills_root", "install_skill",
    "list_installed", "list_available", "update_skill",
    "remove_skill", "record_usage", "usage_stats",
    "draft_skill_from_lesson", "format_installed",
    "format_available", "format_stats",
]

NAME_RE = re.compile(r"^[a-z0-9][a-z0-9-]{0,63}$")
MAX_SKILL_BYTES = 128 * 1024
MAX_FILES = 200
MAX_TOTAL_BYTES = 5 * 1024 * 1024
REGISTRY_NAME = ".hub.json"
USAGE_NAME = ".usage.json"

# Patterns worth surfacing to whoever approves an install.  These are
# warnings, not verdicts: a legitimate skill may mention them.
_RISKY = [
    (re.compile(r"\b(curl|wget)\b[^\n|]*\|\s*(sh|bash)\b"), "pipes a download into a shell"),
    (re.compile(r"\brm\s+-[a-z]*r[a-z]*f\b"), "recursive force delete"),
    (re.compile(r"\b(eval|exec)\s*\("), "dynamic code execution"),
    (re.compile(r"\bchmod\s+777\b"), "world-writable permissions"),
    (re.compile(r"(~|\$HOME)/\.(ssh|aws|gnupg)\b"), "touches credential folders"),
    (re.compile(r"ignore (all )?(previous|prior) instructions", re.I), "tries to override instructions"),
]


class SkillHubError(ValueError):
    """Raised when a skill cannot be validated, installed or removed."""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def skills_root(data_dir=None):
    """Folder holding installed skills for a B3 data directory."""
    if data_dir is None:
        return Path(user_skills_dir())
    return Path(data_dir) / "skills"


def parse_frontmatter(text):
    """Split ``---`` frontmatter from the body. Returns (meta, body).

    Only flat ``key: value`` pairs are understood; ``tags`` may be a
    comma list or ``[a, b]``.  Missing frontmatter gives ({}, text).
    """
    text = str(text).replace("\r\n", "\n")
    if not text.startswith("---\n"):
        return {}, text
    end = text.find("\n---", 3)
    if end == -1:
        return {}, text
    meta = {}
    for line in text[4:end].splitlines():
        if ":" not in line or line[:1].isspace():
            continue
        key, _, value = line.partition(":")
        key = key.strip().lower()
        value = value.strip().strip("\"'")
        if key == "tags":
            value = value.strip("[]")
            meta[key] = [t.strip().strip("\"'") for t in value.split(",") if t.strip()]
        elif key:
            meta[key] = value
    body = text[end + 4:].lstrip("\n")
    return meta, body


def _warnings(text):
    return [label for pattern, label in _RISKY if pattern.search(text)]


def validate_skill_text(text, expected_name=None):
    """Validate SKILL.md text; return {name, description, version,
    tags, body, warnings} or raise SkillHubError listing problems."""
    if isinstance(text, bytes):
        text = text.decode("utf-8", "strict")
    problems = []
    if len(text.encode("utf-8")) > MAX_SKILL_BYTES:
        problems.append("SKILL.md is larger than %d bytes" % MAX_SKILL_BYTES)
    meta, body = parse_frontmatter(text)
    name = str(meta.get("name") or "").strip()
    description = str(meta.get("description") or "").strip()
    if not meta:
        problems.append("missing --- frontmatter block")
    if not NAME_RE.match(name):
        problems.append("name must be lowercase letters, digits and hyphens")
    if expected_name and name != expected_name:
        problems.append("name %r does not match expected %r" % (name, expected_name))
    if len(description) < 10:
        problems.append("description needs at least 10 characters")
    if len(description) > 300:
        problems.append("description is longer than 300 characters")
    if not body.strip():
        problems.append("skill body is empty")
    if problems:
        raise SkillHubError("invalid skill: " + "; ".join(problems))
    return {
        "name": name,
        "description": description,
        "version": str(meta.get("version") or ""),
        "tags": list(meta.get("tags") or []),
        "body": body,
        "warnings": _warnings(text),
    }


def _skill_files(folder):
    files = []
    for path in sorted(Path(folder).rglob("*")):
        if ".git" in path.parts:
            continue
        if path.is_symlink():
            raise SkillHubError("skill contains a symlink: %s" % path.name)
        if path.is_file():
            files.append(path)
    return files


def validate_skill_dir(folder, expected_name=None):
    """Validate a skill folder on disk (SKILL.md plus support files)."""
    folder = Path(folder)
    skill_md = folder / "SKILL.md"
    if not skill_md.is_file():
        raise SkillHubError("no SKILL.md in %s" % folder)
    files = _skill_files(folder)
    if len(files) > MAX_FILES:
        raise SkillHubError("skill has more than %d files" % MAX_FILES)
    total = sum(p.stat().st_size for p in files)
    if total > MAX_TOTAL_BYTES:
        raise SkillHubError("skill files total more than %d bytes" % MAX_TOTAL_BYTES)
    info = validate_skill_text(skill_md.read_text(encoding="utf-8"), expected_name)
    info["files"] = [str(p.relative_to(folder)) for p in files]
    return info


def _read_json(path):
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp-" + uuid.uuid4().hex[:8])
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    tmp.replace(path)


def _registry(root):
    return _read_json(Path(root) / REGISTRY_NAME)


def _require_approval(summary, approved, approve_fn):
    if approved:
        return
    if approve_fn is not None and approve_fn(summary):
        return
    raise SkillHubError(
        "approval required before writing this skill. " + summary)


def _approval_note(info, source):
    note = "Install '%s' from %s? Review its instructions first; " % (info["name"], source)
    note += "skills guide the agent, so only approve sources you trust."
    if info.get("warnings"):
        note += " Warnings: " + ", ".join(info["warnings"]) + "."
    return note


def _default_fetch(url):
    request = urllib.request.Request(url, headers={"User-Agent": "B3-skillhub"})
    with urllib.request.urlopen(request, timeout=20) as response:
        data = response.read(MAX_TOTAL_BYTES + 1)
    if len(data) > MAX_TOTAL_BYTES:
        raise SkillHubError("download is too large")
    return data.decode("utf-8")


def _default_git_clone(url, dest):
    result = subprocess.run(
        ["git", "clone", "--depth", "1", "--", url, str(dest)],
        capture_output=True, text=True, timeout=120)
    if result.returncode != 0:
        raise SkillHubError("git clone failed: " + (result.stderr or "").strip()[-300:])


def _classify(source):
    source = str(source).strip()
    if source.startswith("git@") or source.endswith(".git"):
        return "git"
    parsed = urlparse(source)
    if parsed.scheme in ("http", "https"):
        if parsed.path.lower().endswith(".md"):
            return "raw"
        if parsed.netloc in ("github.com", "www.github.com"):
            return "git"
    raise SkillHubError(
        "unsupported skill source %r: use a git URL or a raw SKILL.md URL" % source)


def _candidate_from_git(source, work, git_clone):
    clone_dir = Path(work) / "clone"
    (git_clone or _default_git_clone)(source, clone_dir)
    found = [p for p in clone_dir.rglob("SKILL.md") if ".git" not in p.parts]
    if not found:
        raise SkillHubError("no SKILL.md found in %s" % source)
    found.sort(key=lambda p: (len(p.parts), str(p)))
    return found[0].parent


def _place(candidate, root, name, force):
    """Copy a validated candidate folder into root/<name> atomically."""
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    dest = root / name
    if dest.exists() and not force:
        raise SkillHubError("skill '%s' is already installed (use update)" % name)
    stage = Path(tempfile.mkdtemp(prefix=".stage-", dir=str(root)))
    backup = None
    try:
        for path in _skill_files(candidate):
            target = stage / path.relative_to(candidate)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(path, target)
        if dest.exists():
            backup = root / (".old-" + uuid.uuid4().hex[:8])
            dest.rename(backup)
        try:
            stage.rename(dest)
        except OSError:
            if backup is not None and not dest.exists():
                backup.rename(dest)
                backup = None
            raise
    finally:
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)
        if backup is not None and backup.exists():
            shutil.rmtree(backup, ignore_errors=True)
    return dest


def _record_install(root, info, source, kind):
    registry = _registry(root)
    previous = registry.get(info["name"], {})
    digest = hashlib.sha256(
        (Path(root) / info["name"] / "SKILL.md").read_bytes()).hexdigest()
    registry[info["name"]] = {
        "source": source,
        "kind": kind,
        "version": info.get("version", ""),
        "sha256": digest,
        "installed_at": previous.get("installed_at") or _now(),
        "updated_at": _now(),
    }
    _write_json(Path(root) / REGISTRY_NAME, registry)
    return registry[info["name"]]


def install_skill(source, data_dir=None, approved=False, approve_fn=None,
                  fetch=None, git_clone=None, force=False, expected_name=None):
    """Install one skill from a git URL or a raw SKILL.md URL.

    Nothing is written until the skill validates and the caller
    approves (``approved=True`` or ``approve_fn(note)`` returning
    True).  Returns a dict describing the installed skill, including
    the ``approval_note`` shown to the approver and any ``warnings``.
    """
    kind = _classify(source)
    root = skills_root(data_dir)
    with tempfile.TemporaryDirectory(prefix="b3-skill-") as work:
        if kind == "raw":
            text = (fetch or _default_fetch)(source)
            candidate = Path(work) / "skill"
            candidate.mkdir()
            if isinstance(text, bytes):
                text = text.decode("utf-8")
            (candidate / "SKILL.md").write_text(str(text), encoding="utf-8")
        else:
            candidate = _candidate_from_git(source, work, git_clone)
        info = validate_skill_dir(candidate, expected_name)
        note = _approval_note(info, source)
        _require_approval(note, approved, approve_fn)
        dest = _place(candidate, root, info["name"], force)
    record = _record_install(root, info, str(source), kind)
    return {
        "name": info["name"], "description": info["description"],
        "version": info["version"], "tags": info["tags"],
        "path": str(dest), "source": str(source), "kind": kind,
        "warnings": info["warnings"], "approval_note": note,
        "installed_at": record["installed_at"],
        "updated_at": record["updated_at"],
    }


def list_installed(data_dir=None):
    """Installed skills, merged with hub provenance and usage counts."""
    root = skills_root(data_dir)
    registry = _registry(root)
    usage = _read_json(root / USAGE_NAME)
    skills = []
    if root.is_dir():
        for folder in sorted(p for p in root.iterdir() if p.is_dir()):
            if folder.name.startswith(".") or not (folder / "SKILL.md").is_file():
                continue
            try:
                info = validate_skill_dir(folder)
            except (SkillHubError, OSError, UnicodeDecodeError) as exc:
                skills.append({"name": folder.name, "path": str(folder),
                               "error": str(exc)})
                continue
            entry = {
                "name": info["name"], "description": info["description"],
                "version": info["version"], "tags": info["tags"],
                "path": str(folder), "warnings": info["warnings"],
            }
            entry.update(registry.get(info["name"], {}))
            entry["usage"] = usage.get(info["name"], {"uses": 0})
            skills.append(entry)
    return sorted(skills, key=lambda s: s["name"])


def list_available(catalog=None, data_dir=None, fetch=None):
    """Skills offered by a catalog, flagged with ``installed``.

    ``catalog`` is a list of dicts (name/description/source) or the
    URL of a JSON list of such dicts.  With no catalog, returns [].
    """
    if catalog is None:
        return []
    if isinstance(catalog, str):
        payload = (fetch or _default_fetch)(catalog)
        if isinstance(payload, bytes):
            payload = payload.decode("utf-8")
        catalog = json.loads(payload)
        if isinstance(catalog, dict):
            catalog = catalog.get("skills", [])
    installed = {s["name"] for s in list_installed(data_dir)}
    available = []
    for item in catalog:
        if not isinstance(item, dict) or not item.get("name"):
            continue
        available.append({
            "name": str(item["name"]),
            "description": str(item.get("description") or ""),
            "version": str(item.get("version") or ""),
            "source": str(item.get("source") or item.get("url") or ""),
            "installed": str(item["name"]) in installed,
        })
    return sorted(available, key=lambda s: s["name"])


def update_skill(name=None, data_dir=None, approved=False, approve_fn=None,
                 fetch=None, git_clone=None):
    """Re-install one skill (or every hub skill) from its recorded source."""
    root = skills_root(data_dir)
    registry = _registry(root)
    if name is not None:
        record = registry.get(name)
        if not record or not record.get("source") or record.get("kind") == "draft":
            raise SkillHubError("skill '%s' has no hub source to update from" % name)
        return install_skill(record["source"], data_dir=data_dir,
                             approved=approved, approve_fn=approve_fn,
                             fetch=fetch, git_clone=git_clone, force=True,
                             expected_name=name)
    results = []
    for skill_name in sorted(registry):
        try:
            updated = update_skill(skill_name, data_dir=data_dir,
                                   approved=approved, approve_fn=approve_fn,
                                   fetch=fetch, git_clone=git_clone)
            results.append({"name": skill_name, "ok": True, "skill": updated})
        except Exception as exc:  # keep updating the rest
            results.append({"name": skill_name, "ok": False, "error": str(exc)})
    return results


def remove_skill(name, data_dir=None, approved=False, approve_fn=None,
                 purge_usage=False):
    """Remove an installed skill after approval. Returns True."""
    if not NAME_RE.match(str(name)):
        raise SkillHubError("invalid skill name %r" % (name,))
    root = skills_root(data_dir)
    dest = root / name
    if not (dest / "SKILL.md").is_file():
        raise SkillHubError("skill '%s' is not installed" % name)
    _require_approval("Remove installed skill '%s'?" % name, approved, approve_fn)
    shutil.rmtree(dest)
    registry = _registry(root)
    if registry.pop(name, None) is not None:
        _write_json(root / REGISTRY_NAME, registry)
    if purge_usage:
        usage = _read_json(root / USAGE_NAME)
        if usage.pop(name, None) is not None:
            _write_json(root / USAGE_NAME, usage)
    return True


def record_usage(name, success=None, data_dir=None, when=None):
    """Count one use of a skill; ``success`` True/False/None (unknown)."""
    if not NAME_RE.match(str(name)):
        raise SkillHubError("invalid skill name %r" % (name,))
    root = skills_root(data_dir)
    usage = _read_json(root / USAGE_NAME)
    entry = usage.setdefault(name, {"uses": 0, "successes": 0, "failures": 0})
    entry["uses"] = int(entry.get("uses", 0)) + 1
    if success is True:
        entry["successes"] = int(entry.get("successes", 0)) + 1
        entry["last_outcome"] = "success"
    elif success is False:
        entry["failures"] = int(entry.get("failures", 0)) + 1
        entry["last_outcome"] = "failure"
    entry["last_used"] = when or _now()
    _write_json(root / USAGE_NAME, usage)
    return dict(entry)


def usage_stats(data_dir=None):
    """Per-skill usage rows (installed skills included at zero),
    most-used first, each with a success rate when outcomes are known."""
    root = skills_root(data_dir)
    usage = _read_json(root / USAGE_NAME)
    names = {s["name"] for s in list_installed(data_dir)} | set(usage)
    rows = []
    for name in names:
        entry = usage.get(name, {})
        successes = int(entry.get("successes", 0))
        failures = int(entry.get("failures", 0))
        known = successes + failures
        rows.append({
            "name": name,
            "uses": int(entry.get("uses", 0)),
            "successes": successes,
            "failures": failures,
            "success_rate": round(successes / known, 3) if known else None,
            "last_used": entry.get("last_used"),
            "last_outcome": entry.get("last_outcome"),
        })
    return sorted(rows, key=lambda r: (-r["uses"], r["name"]))


def _slug(text, fallback="learned-skill"):
    words = [w for w in re.findall(r"[a-z0-9]+", str(text).lower())
             if w not in {"the", "and", "for", "with", "when", "then", "this", "that"}]
    slug = "-".join(words[:5]).strip("-")
    return (slug or fallback)[:64].strip("-") or fallback


def draft_skill_from_lesson(lesson, name=None, description=None, steps=None,
                            data_dir=None, save=False, approved=False,
                            approve_fn=None, force=False):
    """Turn a lesson from experience into a draft skill.

    Returns {name, description, body, text, approval_note, saved}.
    The draft is only written when ``save=True`` *and* it is approved,
    mirroring B3's rule that learned skills need the user's say-so.
    """
    lesson = str(lesson).strip()
    if not lesson:
        raise SkillHubError("a lesson is required to draft a skill")
    skill_name = _slug(name) if name else _slug(lesson)
    if not NAME_RE.match(skill_name):
        raise SkillHubError("invalid skill name %r" % skill_name)
    desc = (description or ("Learned workflow: " + lesson))[:300].strip()
    if len(desc) < 10:
        desc = (desc + " (learned from experience)")[:300]
    step_lines = [str(s).strip() for s in (steps or []) if str(s).strip()]
    if not step_lines:
        step_lines = [
            "Recall the lesson below before starting similar work.",
            "Work in small steps and check each result before continuing.",
            "Ask for approval before writing files or running commands.",
            "Verify the outcome, then record what changed as a new lesson.",
        ]
    body_lines = ["# " + skill_name, "", "Lesson learned:", "", lesson, "",
                  "## Steps", ""]
    body_lines += ["%d. %s" % (i, s) for i, s in enumerate(step_lines, 1)]
    body = "\n".join(body_lines) + "\n"
    text = ("---\nname: %s\ndescription: %s\nversion: 0.1.0\n"
            "tags: [learned]\n---\n\n%s" % (skill_name, desc, body))
    info = validate_skill_text(text)
    note = _approval_note(info, "a lesson from your own sessions")
    draft = {"name": skill_name, "description": desc, "body": body,
             "text": text, "approval_note": note, "saved": False}
    if not save:
        return draft
    _require_approval(note, approved, approve_fn)
    root = skills_root(data_dir)
    with tempfile.TemporaryDirectory(prefix="b3-draft-") as work:
        candidate = Path(work) / "skill"
        candidate.mkdir()
        (candidate / "SKILL.md").write_text(text, encoding="utf-8")
        dest = _place(candidate, root, skill_name, force)
    _record_install(root, info, "lesson-draft", "draft")
    draft["saved"] = True
    draft["path"] = str(dest)
    return draft


def format_installed(skills):
    if not skills:
        return "No skills installed yet."
    lines = []
    for skill in skills:
        if skill.get("error"):
            lines.append("- %s (broken: %s)" % (skill["name"], skill["error"]))
            continue
        version = " v" + skill["version"] if skill.get("version") else ""
        uses = skill.get("usage", {}).get("uses", 0)
        lines.append("- %s%s: %s (used %d time%s)"
                     % (skill["name"], version, skill["description"],
                        uses, "" if uses == 1 else "s"))
    return "\n".join(lines)


def format_available(skills):
    if not skills:
        return "No catalog skills available."
    return "\n".join(
        "- %s%s: %s" % (s["name"], " [installed]" if s.get("installed") else "",
                         s["description"]) for s in skills)


def format_stats(rows):
    if not rows:
        return "No skill usage recorded yet."
    lines = []
    for row in rows:
        rate = ("%.0f%% success" % (row["success_rate"] * 100)
                if row.get("success_rate") is not None else "no outcomes yet")
        lines.append("- %s: %d uses, %s, last used %s"
                     % (row["name"], row["uses"], rate,
                        row.get("last_used") or "never"))
    return "\n".join(lines)


# Wider hub coverage: search, inspect, update checks, toggles,
# local/zip installs and export.  Same approval rules apply.

def search_available(query, catalog=None, data_dir=None, fetch=None):
    """Catalog entries whose name or description matches query."""
    needle = str(query).strip().lower()
    rows = list_available(catalog, data_dir=data_dir, fetch=fetch)
    if not needle:
        return rows
    return [r for r in rows if needle in r["name"].lower()
            or needle in r["description"].lower()]


def inspect_skill(name, data_dir=None):
    """Full detail for one installed skill, body and files included."""
    if not NAME_RE.match(str(name)):
        raise SkillHubError("invalid skill name %r" % (name,))
    root = skills_root(data_dir)
    folder = root / name
    if not (folder / "SKILL.md").is_file():
        raise SkillHubError("skill '%s' is not installed" % name)
    info = validate_skill_dir(folder)
    info["path"] = str(folder)
    info.update(_registry(root).get(name, {}))
    info["usage"] = _read_json(root / USAGE_NAME).get(name, {"uses": 0})
    info.setdefault("enabled", True)
    return info


def set_enabled(name, enabled, data_dir=None):
    """Enable/disable an installed skill without deleting it."""
    inspect_skill(name, data_dir=data_dir)
    root = skills_root(data_dir)
    registry = _registry(root)
    record = registry.setdefault(name, {"source": "", "kind": "local"})
    record["enabled"] = bool(enabled)
    _write_json(root / REGISTRY_NAME, registry)
    return bool(enabled)


def is_enabled(name, data_dir=None):
    record = _registry(skills_root(data_dir)).get(name, {})
    return bool(record.get("enabled", True))


def _remote_digest(source, fetch, git_clone):
    kind = _classify(source)
    with tempfile.TemporaryDirectory(prefix="b3-check-") as work:
        if kind == "raw":
            text = (fetch or _default_fetch)(source)
            if isinstance(text, bytes):
                text = text.decode("utf-8")
            info = validate_skill_text(str(text))
            digest = hashlib.sha256(str(text).encode("utf-8")).hexdigest()
        else:
            candidate = _candidate_from_git(source, work, git_clone)
            info = validate_skill_dir(candidate)
            digest = hashlib.sha256(
                (candidate / "SKILL.md").read_bytes()).hexdigest()
    return info, digest


def check_updates(name=None, data_dir=None, fetch=None, git_clone=None):
    """Compare installed skills with their sources, without writing."""
    registry = _registry(skills_root(data_dir))
    names = [name] if name else sorted(registry)
    rows = []
    for skill_name in names:
        record = registry.get(skill_name, {})
        if not record.get("source") or record.get("kind") in ("draft", "local"):
            if name:
                raise SkillHubError(
                    "skill '%s' has no hub source to check" % skill_name)
            continue
        try:
            info, digest = _remote_digest(record["source"], fetch, git_clone)
            rows.append({
                "name": skill_name,
                "update_available": digest != record.get("sha256"),
                "current_version": record.get("version", ""),
                "remote_version": info.get("version", ""),
            })
        except Exception as exc:
            rows.append({"name": skill_name, "update_available": False,
                         "error": str(exc)})
    return rows


def install_local(path, data_dir=None, approved=False, approve_fn=None,
                  force=False):
    """Install from a local skill folder or a .zip containing one."""
    import zipfile

    source = Path(path)
    root = skills_root(data_dir)
    with tempfile.TemporaryDirectory(prefix="b3-local-") as work:
        if source.is_dir():
            candidate = source
            if not (candidate / "SKILL.md").is_file():
                found = sorted(source.rglob("SKILL.md"),
                               key=lambda p: (len(p.parts), str(p)))
                if not found:
                    raise SkillHubError("no SKILL.md under %s" % source)
                candidate = found[0].parent
        elif source.is_file() and source.suffix.lower() == ".zip":
            unpacked = Path(work) / "zip"
            unpacked.mkdir()
            with zipfile.ZipFile(source) as archive:
                for member in archive.infolist():
                    target = (unpacked / member.filename).resolve()
                    inside = (unpacked.resolve() in target.parents
                              or target == unpacked.resolve())
                    if not inside:
                        raise SkillHubError(
                            "unsafe path in zip: %s" % member.filename)
                    if not member.is_dir():
                        target.parent.mkdir(parents=True, exist_ok=True)
                        target.write_bytes(archive.read(member))
            found = sorted(unpacked.rglob("SKILL.md"),
                           key=lambda p: (len(p.parts), str(p)))
            if not found:
                raise SkillHubError("no SKILL.md in %s" % source)
            candidate = found[0].parent
        else:
            raise SkillHubError("not a skill folder or .zip: %s" % source)
        info = validate_skill_dir(candidate)
        note = _approval_note(info, str(source))
        _require_approval(note, approved, approve_fn)
        dest = _place(candidate, root, info["name"], force)
    record = _record_install(root, info, str(source), "local")
    return {"name": info["name"], "description": info["description"],
            "version": info["version"], "tags": info["tags"],
            "path": str(dest), "source": str(source), "kind": "local",
            "warnings": info["warnings"], "approval_note": note,
            "installed_at": record["installed_at"],
            "updated_at": record["updated_at"]}


def export_skill(name, destination, data_dir=None):
    """Zip an installed skill to destination; return its path."""
    import zipfile

    info = inspect_skill(name, data_dir=data_dir)
    folder = Path(info["path"])
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in _skill_files(folder):
            archive.write(path, str(Path(name) / path.relative_to(folder)))
    return str(destination)


# --- Hermes-parity identifiers, taps, well-known index, quarantine, bundles ---
import re as _re2
import time as _time2
from urllib.parse import urljoin as _urljoin

OFFICIAL_SKILL_REPOS = {"nousresearch/hermes-agent", "dodevo/b3"}


def parse_skill_identifier(identifier):
    text = str(identifier or "").strip()
    if not text:
        raise SkillHubError("empty skill identifier")
    if text.startswith("well-known:"):
        rest = text[len("well-known:"):]
        name = rest.rstrip("/").rsplit("/", 1)[-1]
        return {"kind": "well-known", "identifier": text, "name": name,
                "source": rest, "trust": "community"}
    if text.startswith(("http://", "https://")):
        name = text.rstrip("/").rsplit("/", 1)[-1]
        if name == "SKILL.md":
            name = text.rstrip("/").split("/")[-2]
        trust = "official" if any(r in text.lower() for r in OFFICIAL_SKILL_REPOS) else "community"
        return {"kind": "url", "identifier": text, "name": name, "source": text, "trust": trust}
    if text.startswith("official/"):
        return {"kind": "official", "identifier": text, "name": text.split("/", 1)[1],
                "source": "official", "trust": "official"}
    if "@" in text:
        repo, _, name = text.partition("@")
        trust = "official" if repo.lower() in OFFICIAL_SKILL_REPOS else "community"
        return {"kind": "github", "identifier": text, "name": name, "repo": repo,
                "source": repo, "trust": trust}
    parts = [p for p in text.split("/") if p]
    if len(parts) >= 3:
        repo = parts[0] + "/" + parts[1]
        trust = "official" if repo.lower() in OFFICIAL_SKILL_REPOS else "community"
        return {"kind": "github", "identifier": text, "name": parts[-1], "repo": repo,
                "path": "/".join(parts[2:-1]), "source": repo, "trust": trust}
    if len(parts) == 2:
        return {"kind": "catalog", "identifier": text, "name": parts[1],
                "source": parts[0], "trust": "community"}
    return {"kind": "name", "identifier": text, "name": text, "source": "", "trust": "community"}


def _taps_file(data_dir=None):
    return skills_root(data_dir) / ".hub" / "taps.json"


def list_taps(data_dir=None):
    try:
        data = json.loads(_taps_file(data_dir).read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def add_tap(repo, path="skills", trust="community", data_dir=None):
    repo = str(repo or "").strip().strip("/")
    if not _re2.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", repo):
        raise SkillHubError("tap repo must be owner/repo: " + repo)
    if trust not in ("official", "trusted", "community"):
        raise SkillHubError("tap trust must be official, trusted or community")
    taps = [t for t in list_taps(data_dir) if t.get("repo") != repo]
    entry = {"repo": repo, "path": str(path or "skills").strip("/"), "trust": trust,
             "added_at": _time2.time()}
    taps.append(entry)
    target = _taps_file(data_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(taps, indent=2), encoding="utf-8")
    return entry


def remove_tap(repo, data_dir=None):
    taps = list_taps(data_dir)
    kept = [t for t in taps if t.get("repo") != repo]
    target = _taps_file(data_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(kept, indent=2), encoding="utf-8")
    return len(taps) - len(kept)


def trust_for_source(source, data_dir=None):
    text = str(source or "").lower()
    if text in OFFICIAL_SKILL_REPOS or text == "official":
        return "official"
    for tap in list_taps(data_dir):
        if str(tap.get("repo", "")).lower() == text:
            return tap.get("trust", "community")
    return "community"


def parse_wellknown_index(data, base_url=""):
    if isinstance(data, (str, bytes)):
        data = json.loads(data)
    entries = data.get("skills") if isinstance(data, dict) else data
    rows = []
    for entry in entries or []:
        if not isinstance(entry, dict) or not entry.get("name"):
            continue
        files = entry.get("files") or ["SKILL.md"]
        rows.append({"name": str(entry["name"]),
                     "description": str(entry.get("description") or ""),
                     "version": str(entry.get("version") or ""),
                     "source": "well-known", "kind": "well-known", "trust": "community",
                     "files": [str(f) for f in files],
                     "url": _urljoin(base_url, str(entry.get("url") or entry["name"] + "/")) if base_url else str(entry.get("url") or "")})
    return rows


def fetch_wellknown_index(base_url, fetch=None):
    base = str(base_url).rstrip("/") + "/"
    index_url = _urljoin(base, ".well-known/skills/index.json")
    fetcher = fetch or _default_fetch
    return parse_wellknown_index(fetcher(index_url), base_url=base)


def _quarantine_root(data_dir=None):
    return skills_root(data_dir) / ".quarantine"


def quarantine_skill(source_folder, data_dir=None, trust="community", reason=""):
    from .skill_admin import scan_skill_dir, skill_content_hash
    source = Path(source_folder)
    info = validate_skill_dir(source)
    digest = skill_content_hash(source)[:8]
    dest = _quarantine_root(data_dir) / (info["name"] + "-" + digest)
    if dest.exists():
        shutil.rmtree(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, dest)
    scan = scan_skill_dir(dest, trust=trust)
    meta = {"name": info["name"], "source": str(source), "trust": trust, "reason": reason,
            "quarantined_at": _time2.time(), "verdict": scan["verdict"], "score": scan["score"],
            "findings": scan["findings"]}
    (dest / ".quarantine.json").write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return {"name": info["name"], "path": str(dest), "id": dest.name, **meta}


def list_quarantine(data_dir=None):
    root = _quarantine_root(data_dir)
    rows = []
    if root.is_dir():
        for folder in sorted(p for p in root.iterdir() if p.is_dir()):
            try:
                meta = json.loads((folder / ".quarantine.json").read_text(encoding="utf-8"))
            except Exception:
                meta = {"name": folder.name}
            rows.append({"id": folder.name, "path": str(folder), **meta})
    return rows


def approve_quarantine(quarantine_id, data_dir=None, force=False):
    root = skills_root(data_dir)
    folder = _quarantine_root(data_dir) / str(quarantine_id)
    if not folder.is_dir():
        matches = [r for r in list_quarantine(data_dir) if r.get("name") == quarantine_id]
        if len(matches) != 1:
            raise SkillHubError("quarantined skill not found: " + str(quarantine_id))
        folder = Path(matches[0]["path"])
    meta_file = folder / ".quarantine.json"
    try:
        meta = json.loads(meta_file.read_text(encoding="utf-8"))
    except Exception:
        meta = {}
    if meta.get("verdict") == "dangerous" and not force:
        raise SkillHubError("quarantined skill scanned dangerous; pass force to approve anyway")
    info = validate_skill_dir(folder)
    if meta_file.exists():
        meta_file.unlink()
    dest = _place(folder, root, info["name"], force)
    _record_install(root, info, meta.get("source", "quarantine"), "quarantine")
    return {"name": info["name"], "path": str(dest), "approved": True}


def reject_quarantine(quarantine_id, data_dir=None):
    folder = _quarantine_root(data_dir) / str(quarantine_id)
    if not folder.is_dir():
        raise SkillHubError("quarantined skill not found: " + str(quarantine_id))
    shutil.rmtree(folder)
    return True


def prune_quarantine(max_age_days=30, data_dir=None, now=None):
    cutoff = (now or _time2.time()) - max_age_days * 86400
    removed = []
    for row in list_quarantine(data_dir):
        if float(row.get("quarantined_at") or 0) < cutoff:
            shutil.rmtree(row["path"], ignore_errors=True)
            removed.append(row["id"])
    return removed


def parse_skill_bundle(text):
    if isinstance(text, dict):
        data = text
    elif str(text).lstrip().startswith("{"):
        data = json.loads(text)
    else:
        data = {"skills": []}
        in_skills = False
        for raw in str(text).splitlines():
            stripped = raw.strip()
            if stripped.startswith("- ") and in_skills:
                data["skills"].append(stripped[2:].strip().strip("\"'"))
            elif ":" in stripped and not raw[:1].isspace():
                key, _, value = stripped.partition(":")
                key, value = key.strip(), value.strip().strip("\"'")
                in_skills = key == "skills"
                if key == "skills" and value.startswith("["):
                    data["skills"] = [p.strip().strip("\"'") for p in value.strip("[]").split(",") if p.strip()]
                elif key != "skills":
                    data[key] = value
    skills = [str(s) for s in (data.get("skills") or [])]
    if not data.get("name") or not skills:
        raise SkillHubError("bundle needs a name and at least one skill")
    return {"name": str(data["name"]), "description": str(data.get("description") or ""),
            "skills": skills, "instruction": str(data.get("instruction") or "")}


def bundles_dir(data_dir=None):
    return skills_root(data_dir).parent / "skill-bundles"


def save_bundle(bundle, data_dir=None):
    parsed = parse_skill_bundle(bundle)
    folder = bundles_dir(data_dir)
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / (parsed["name"] + ".json")
    target.write_text(json.dumps(parsed, indent=2), encoding="utf-8")
    return {**parsed, "path": str(target)}


def list_bundles(data_dir=None):
    folder = bundles_dir(data_dir)
    rows = []
    if folder.is_dir():
        for item in sorted(folder.iterdir()):
            if item.suffix.lower() in (".json", ".yaml", ".yml") and item.is_file():
                try:
                    rows.append({**parse_skill_bundle(item.read_text(encoding="utf-8")), "path": str(item)})
                except Exception:
                    continue
    return rows


def load_bundle(name, data_dir=None):
    for row in list_bundles(data_dir):
        if row["name"] == name:
            return row
    raise SkillHubError("bundle not found: " + str(name))


def delete_bundle(name, data_dir=None):
    bundle = load_bundle(name, data_dir=data_dir)
    Path(bundle["path"]).unlink()
    return True


def render_bundle_invocation(bundle, user_instruction=""):
    parsed = parse_skill_bundle(bundle)
    lines = ["Load and follow these skills together: " + ", ".join(parsed["skills"]) + "."]
    if parsed["instruction"]:
        lines.append(parsed["instruction"])
    if user_instruction:
        lines.append(str(user_instruction))
    return "\n".join(lines)


def install_bundle(bundle, data_dir=None, approved=False, approve_fn=None, installer=None):
    parsed = parse_skill_bundle(bundle)
    install = installer or (lambda ident: install_skill(ident, data_dir=data_dir,
                                                       approved=approved, approve_fn=approve_fn))
    results = []
    for identifier in parsed["skills"]:
        try:
            results.append({"identifier": identifier, "ok": True, "result": install(identifier)})
        except Exception as exc:
            results.append({"identifier": identifier, "ok": False, "error": str(exc)})
    return {"bundle": parsed["name"], "results": results,
            "installed": sum(1 for r in results if r["ok"])}


def _lock_file(data_dir=None):
    return skills_root(data_dir) / ".hub" / "lock.json"


def write_hub_lock(data_dir=None):
    from .skill_admin import skill_content_hash
    root = skills_root(data_dir)
    entries = {}
    for row in list_installed(data_dir=data_dir):
        folder = root / row["name"]
        if folder.is_dir():
            entries[row["name"]] = {"source": row.get("source", ""), "kind": row.get("kind", ""),
                                    "version": row.get("version", ""),
                                    "content_hash": skill_content_hash(folder)}
    target = _lock_file(data_dir)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps({"version": 1, "skills": entries}, indent=2, sort_keys=True), encoding="utf-8")
    return entries


def read_hub_lock(data_dir=None):
    try:
        data = json.loads(_lock_file(data_dir).read_text(encoding="utf-8"))
        return data.get("skills", {}) if isinstance(data, dict) else {}
    except Exception:
        return {}


def audit_installed(data_dir=None):
    from .skill_admin import audit_skills
    return audit_skills(skills_root(data_dir), lock=read_hub_lock(data_dir))


def search_catalog(query, catalog, source=None):
    rows = search_available(query, catalog=catalog)
    if source:
        rows = [r for r in rows if str(r.get("source", "")).lower() == str(source).lower()]
    return rows


__all__ += ["search_available", "inspect_skill", "set_enabled", "check_updates",
            "install_local", "export_skill", "parse_skill_identifier", "list_taps",
            "add_tap", "remove_tap", "trust_for_source", "parse_wellknown_index",
            "fetch_wellknown_index", "quarantine_skill", "list_quarantine",
            "approve_quarantine", "reject_quarantine", "prune_quarantine",
            "parse_skill_bundle", "bundles_dir", "save_bundle", "list_bundles",
            "load_bundle", "delete_bundle", "render_bundle_invocation", "install_bundle",
            "write_hub_lock", "read_hub_lock", "audit_installed", "search_catalog"]
