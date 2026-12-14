"""Curation layer for B3 skills (original implementation).

``b3_agent.skillhub`` installs skills; this module looks after them
once they are on disk:

- **Bundles** -- named groups of skills loaded together, with an
  optional extra instruction for the group.
- **Lifecycle** -- skills that go unused turn *stale*, then are
  *archived* (moved aside, never deleted).  Pinned skills and
  built-ins are exempt, and anything archived can be restored.
- **Bundled sync** -- copy skills shipped with B3 into the data dir,
  updating only copies the user has not edited and respecting
  deletions.
- **Lockfile + ledger** -- ``skills.lock.json`` pins name/version/
  source/hash of what is installed; ``.ledger.jsonl`` is an
  append-only audit trail of curation actions.
- **Quarantine + trust tiers + static guard** -- scan skill files
  (Markdown patterns and a Python AST walk), score findings, and
  judge them against the skill's trust tier.  Risky skills can be
  moved to quarantine until a human releases them.
- **Catalog taps** -- several catalog JSON URLs merged into one
  searchable list, deduplicated by name, per-tap errors reported.

State lives beside the skills: ``.curator.json``, ``.ledger.jsonl``,
``skills.lock.json``, ``.archive/`` and ``.quarantine/`` under the
skills root.  Standard library only; network access is injectable.
"""

from __future__ import annotations

import ast
import hashlib
import json
import re
import shutil
import urllib.request
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

from . import skillhub
from .skillhub import NAME_RE, SkillHubError, skills_root

__all__ = [
    "CuratorError", "TRUST_TIERS", "create_bundle", "list_bundles",
    "get_bundle", "delete_bundle", "resolve_bundle", "bundle_prompt",
    "export_bundle", "import_bundle", "pin_skill", "unpin_skill",
    "touch_skill", "set_trust", "get_trust", "lifecycle_report",
    "run_curator", "list_archived", "restore_skill", "sync_bundled",
    "write_lockfile", "read_lockfile", "verify_lockfile",
    "restore_from_lockfile", "audit_log", "guard_scan",
    "scan_installed", "quarantine_skill", "release_quarantine",
    "list_quarantined", "add_tap", "remove_tap", "list_taps",
    "fetch_taps", "search_taps",
]

TRUST_TIERS = ("builtin", "trusted", "community", "untrusted")
STATE_NAME = ".curator.json"
LEDGER_NAME = ".ledger.jsonl"
LOCK_NAME = "skills.lock.json"
BUNDLED_NAME = ".bundled.json"
DEFAULT_STALE_DAYS = 14
DEFAULT_ARCHIVE_DAYS = 30


class CuratorError(ValueError):
    """Raised when a curation action cannot be done."""


def _now():
    return datetime.now(timezone.utc)


def _iso(moment):
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _parse_time(value):
    if not value:
        return None
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed


def _root(data_dir):
    root = skills_root(data_dir)
    root.mkdir(parents=True, exist_ok=True)
    return root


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
    tmp.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n",
                   encoding="utf-8")
    tmp.replace(path)


def _state(root):
    state = _read_json(Path(root) / STATE_NAME)
    state.setdefault("skills", {})
    state.setdefault("bundles", {})
    state.setdefault("taps", [])
    return state


def _save_state(root, state):
    _write_json(Path(root) / STATE_NAME, state)


def _ledger(root, action, skill=None, actor="user", details=None):
    entry = {
        "id": uuid.uuid4().hex[:12],
        "at": _iso(_now()),
        "actor": actor,
        "action": action,
        "skill": skill,
        "details": details or {},
    }
    path = Path(root) / LEDGER_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(entry, sort_keys=True) + "\n")
    return entry


def audit_log(data_dir=None, limit=50, skill=None):
    """Most recent ledger entries first, optionally for one skill."""
    path = skills_root(data_dir) / LEDGER_NAME
    entries = []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    for line in lines:
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if skill is None or entry.get("skill") == skill or skill in json.dumps(entry.get("details") or {}):
            entries.append(entry)
    return list(reversed(entries))[:limit]


def _check_name(name, what="skill"):
    if not NAME_RE.match(str(name)):
        raise CuratorError("invalid %s name %r" % (what, name))
    return str(name)


def _digest_file(path):
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def _digest_folder(folder):
    digest = hashlib.sha256()
    for path in sorted(p for p in Path(folder).rglob("*") if p.is_file()):
        digest.update(str(path.relative_to(folder)).encode("utf-8"))
        digest.update(path.read_bytes())
    return digest.hexdigest()


def _require_approval(summary, approved, approve_fn):
    if approved or (approve_fn is not None and approve_fn(summary)):
        return
    raise CuratorError("approval required: " + summary)


# ---------------------------------------------------------------- bundles

def create_bundle(name, skills, description="", instruction="",
                  data_dir=None):
    """Create or replace a named group of skills."""
    _check_name(name, "bundle")
    members = []
    for skill in skills:
        _check_name(skill)
        if skill not in members:
            members.append(skill)
    if not members:
        raise CuratorError("a bundle needs at least one skill")
    root = _root(data_dir)
    state = _state(root)
    bundle = {"name": name, "description": str(description),
              "instruction": str(instruction), "skills": members}
    state["bundles"][name] = bundle
    _save_state(root, state)
    _ledger(root, "bundle.create", details={"bundle": name,
                                             "skills": members})
    return dict(bundle)


def list_bundles(data_dir=None):
    state = _state(skills_root(data_dir))
    return [dict(state["bundles"][name])
            for name in sorted(state["bundles"])]


def get_bundle(name, data_dir=None):
    state = _state(skills_root(data_dir))
    if name not in state["bundles"]:
        raise CuratorError("no bundle named %r" % (name,))
    return dict(state["bundles"][name])


def delete_bundle(name, data_dir=None):
    root = _root(data_dir)
    state = _state(root)
    if state["bundles"].pop(name, None) is None:
        raise CuratorError("no bundle named %r" % (name,))
    _save_state(root, state)
    _ledger(root, "bundle.delete", details={"bundle": name})
    return True


def resolve_bundle(name, data_dir=None):
    """Bundle plus which members are installed, missing or archived."""
    bundle = get_bundle(name, data_dir=data_dir)
    installed = {s["name"] for s in skillhub.list_installed(data_dir)}
    archived = {s["name"] for s in list_archived(data_dir)}
    bundle["installed"] = [s for s in bundle["skills"] if s in installed]
    bundle["archived"] = [s for s in bundle["skills"]
                           if s not in installed and s in archived]
    bundle["missing"] = [s for s in bundle["skills"]
                          if s not in installed and s not in archived]
    return bundle


def bundle_prompt(name, data_dir=None):
    """Combined instructions for a bundle, ready to give the agent."""
    bundle = resolve_bundle(name, data_dir=data_dir)
    parts = []
    if bundle["instruction"].strip():
        parts.append(bundle["instruction"].strip())
    for skill in bundle["installed"]:
        detail = skillhub.inspect_skill(skill, data_dir=data_dir)
        parts.append("## Skill: %s\n\n%s" % (skill, detail["body"].strip()))
    for skill in bundle["missing"] + bundle["archived"]:
        parts.append("(Skill %s is not available.)" % skill)
    return "\n\n".join(parts)


def export_bundle(name, data_dir=None):
    """Bundle as a small YAML-style text block, for sharing."""
    bundle = get_bundle(name, data_dir=data_dir)
    lines = ["name: " + bundle["name"]]
    if bundle["description"]:
        lines.append("description: " + bundle["description"])
    lines.append("skills:")
    lines += ["  - " + skill for skill in bundle["skills"]]
    if bundle["instruction"]:
        lines.append("instruction: " + bundle["instruction"])
    return "\n".join(lines) + "\n"


def import_bundle(text, data_dir=None):
    """Import a bundle written by :func:`export_bundle`."""
    fields, members, in_skills = {}, [], False
    for line in str(text).splitlines():
        stripped = line.strip()
        if in_skills and stripped.startswith("- "):
            members.append(stripped[2:].strip())
            continue
        in_skills = False
        if ":" in line and not line[:1].isspace():
            key, _, value = line.partition(":")
            key, value = key.strip(), value.strip()
            if key == "skills":
                in_skills = True
                if value:
                    members += [s.strip() for s in value.strip("[]").split(",")
                                if s.strip()]
            else:
                fields[key] = value
    if not fields.get("name") or not members:
        raise CuratorError("bundle text needs a name and skills")
    return create_bundle(fields["name"], members,
                         description=fields.get("description", ""),
                         instruction=fields.get("instruction", ""),
                         data_dir=data_dir)


# --------------------------------------------------------------- lifecycle

def _skill_record(state, name):
    return state["skills"].setdefault(name, {"state": "active",
                                             "pinned": False,
                                             "trust": "community"})


def pin_skill(name, pinned=True, data_dir=None):
    """Pin/unpin a skill: pinned skills never go stale or archive."""
    _check_name(name)
    root = _root(data_dir)
    state = _state(root)
    _skill_record(state, name)["pinned"] = bool(pinned)
    _save_state(root, state)
    _ledger(root, "skill.pin" if pinned else "skill.unpin", skill=name)
    return bool(pinned)


def unpin_skill(name, data_dir=None):
    return pin_skill(name, pinned=False, data_dir=data_dir)


def touch_skill(name, data_dir=None, when=None):
    """Record activity now, resetting the staleness clock."""
    _check_name(name)
    root = _root(data_dir)
    state = _state(root)
    record = _skill_record(state, name)
    record["last_activity_at"] = _iso(when or _now())
    if record.get("state") == "stale":
        record["state"] = "active"
    _save_state(root, state)
    return record["last_activity_at"]


def set_trust(name, tier, data_dir=None):
    if tier not in TRUST_TIERS:
        raise CuratorError("trust tier must be one of %s"
                           % ", ".join(TRUST_TIERS))
    _check_name(name)
    root = _root(data_dir)
    state = _state(root)
    _skill_record(state, name)["trust"] = tier
    _save_state(root, state)
    _ledger(root, "skill.trust", skill=name, details={"tier": tier})
    return tier


def get_trust(name, data_dir=None):
    state = _state(skills_root(data_dir))
    return state["skills"].get(name, {}).get("trust", "community")


def _last_activity(skill, record):
    candidates = [record.get("last_activity_at"),
                  (skill.get("usage") or {}).get("last_used"),
                  skill.get("updated_at"), skill.get("installed_at")]
    recorded = _parse_time(record.get("last_activity_at"))
    moments = [recorded] if recorded else [m for m in (_parse_time(c) for c in candidates) if m]
    return max(moments) if moments else None


def lifecycle_report(data_dir=None, now=None,
                     stale_days=DEFAULT_STALE_DAYS,
                     archive_days=DEFAULT_ARCHIVE_DAYS):
    """Where each installed skill sits in its lifecycle right now."""
    now = now or _now()
    state = _state(skills_root(data_dir))
    rows = []
    for skill in skillhub.list_installed(data_dir):
        if skill.get("error"):
            continue
        record = state["skills"].get(skill["name"], {})
        activity = _last_activity(skill, record)
        idle = (now - activity).days if activity else None
        pinned = bool(record.get("pinned"))
        trust = record.get("trust", "community")
        if pinned or trust == "builtin":
            stage = "active"
        elif idle is not None and idle >= archive_days:
            stage = "archive-due"
        elif idle is not None and idle >= stale_days:
            stage = "stale"
        else:
            stage = "active"
        rows.append({"name": skill["name"], "stage": stage,
                     "pinned": pinned, "trust": trust,
                     "idle_days": idle,
                     "last_activity_at": _iso(activity) if activity else None})
    return rows


def _move_skill(root, name, bucket):
    source = Path(root) / name
    target_dir = Path(root) / bucket
    target_dir.mkdir(parents=True, exist_ok=True)
    target = target_dir / name
    if target.exists():
        shutil.rmtree(target)
    source.rename(target)
    return target


def run_curator(data_dir=None, now=None, stale_days=DEFAULT_STALE_DAYS,
                archive_days=DEFAULT_ARCHIVE_DAYS, dry_run=False,
                approved=False, approve_fn=None):
    """Apply lifecycle transitions.  Archiving moves the folder to
    ``.archive/`` (never deletes) and needs approval unless dry-run."""
    root = _root(data_dir)
    report = lifecycle_report(data_dir, now=now, stale_days=stale_days,
                              archive_days=archive_days)
    actions = []
    for row in report:
        if row["stage"] == "archive-due":
            actions.append({"name": row["name"], "action": "archive",
                            "idle_days": row["idle_days"]})
        elif row["stage"] == "stale":
            actions.append({"name": row["name"], "action": "mark-stale",
                            "idle_days": row["idle_days"]})
    if dry_run or not actions:
        return {"dry_run": dry_run, "actions": actions}
    archiving = [a["name"] for a in actions if a["action"] == "archive"]
    if archiving:
        _require_approval("Archive idle skills: " + ", ".join(archiving)
                          + "? They can be restored.", approved, approve_fn)
    state = _state(root)
    for action in actions:
        record = _skill_record(state, action["name"])
        if action["action"] == "archive":
            _move_skill(root, action["name"], ".archive")
            record["state"] = "archived"
            record["archived_at"] = _iso(now or _now())
        else:
            record["state"] = "stale"
        _ledger(root, "curator." + action["action"],
                skill=action["name"], actor="curator",
                details={"idle_days": action["idle_days"]})
    _save_state(root, state)
    return {"dry_run": False, "actions": actions}


def _bucket_listing(root, bucket):
    folder = Path(root) / bucket
    rows = []
    if folder.is_dir():
        for child in sorted(p for p in folder.iterdir() if p.is_dir()):
            rows.append({"name": child.name, "path": str(child)})
    return rows


def list_archived(data_dir=None):
    return _bucket_listing(skills_root(data_dir), ".archive")


def _restore_from_bucket(name, bucket, data_dir, action):
    _check_name(name)
    root = _root(data_dir)
    source = root / bucket / name
    if not (source / "SKILL.md").is_file():
        raise CuratorError("skill %r is not in %s" % (name, bucket))
    dest = root / name
    if dest.exists():
        raise CuratorError("skill %r is already installed" % name)
    source.rename(dest)
    state = _state(root)
    record = _skill_record(state, name)
    record["state"] = "active"
    record["last_activity_at"] = _iso(_now())
    record.pop("archived_at", None)
    _save_state(root, state)
    _ledger(root, action, skill=name)
    return {"name": name, "path": str(dest)}


def restore_skill(name, data_dir=None):
    """Bring an archived skill back into service."""
    return _restore_from_bucket(name, ".archive", data_dir,
                                "curator.restore")


# ------------------------------------------------------------ bundled sync

def sync_bundled(bundled_dir, data_dir=None, force=False):
    """Sync skills shipped with B3 into the data dir.

    New bundled skills are copied in.  A previously synced skill is
    updated only when the installed copy still matches what sync last
    wrote (so user edits win), and a skill the user deleted stays
    deleted unless ``force`` is set.  Returns added/updated/skipped.
    """
    bundled = Path(bundled_dir)
    if not bundled.is_dir():
        raise CuratorError("bundled skills folder not found: %s" % bundled)
    root = _root(data_dir)
    manifest = _read_json(root / BUNDLED_NAME)
    result = {"added": [], "updated": [], "skipped": []}
    for folder in sorted(p for p in bundled.iterdir() if p.is_dir()):
        if not (folder / "SKILL.md").is_file():
            continue
        try:
            info = skillhub.validate_skill_dir(folder)
        except (SkillHubError, OSError):
            result["skipped"].append(folder.name)
            continue
        name = info["name"]
        dest = root / name
        bundled_hash = _digest_folder(folder)
        known = manifest.get(name, {})
        if not dest.exists():
            if known and not force:
                result["skipped"].append(name)  # user deleted it
                continue
            shutil.copytree(folder, dest)
            manifest[name] = {"hash": bundled_hash, "synced_at": _iso(_now())}
            result["added"].append(name)
            _ledger(root, "sync.add", skill=name, actor="sync")
        elif known and _digest_folder(dest) == known.get("hash"):
            if bundled_hash != known.get("hash"):
                shutil.rmtree(dest)
                shutil.copytree(folder, dest)
                manifest[name] = {"hash": bundled_hash,
                                  "synced_at": _iso(_now())}
                result["updated"].append(name)
                _ledger(root, "sync.update", skill=name, actor="sync")
            else:
                result["skipped"].append(name)
        else:
            result["skipped"].append(name)  # user copy or user edits
    _write_json(root / BUNDLED_NAME, manifest)
    return result


# --------------------------------------------------------- lockfile/ledger

def write_lockfile(data_dir=None):
    """Pin the installed set (name, version, source, hash) to disk."""
    root = _root(data_dir)
    entries = []
    for skill in skillhub.list_installed(data_dir):
        if skill.get("error"):
            continue
        entries.append({
            "name": skill["name"],
            "version": skill.get("version", ""),
            "source": skill.get("source", ""),
            "kind": skill.get("kind", ""),
            "sha256": _digest_file(Path(skill["path"]) / "SKILL.md"),
            "trust": get_trust(skill["name"], data_dir=data_dir),
        })
    lock = {"version": 1, "generated_at": _iso(_now()),
            "skills": sorted(entries, key=lambda e: e["name"])}
    _write_json(root / LOCK_NAME, lock)
    _ledger(root, "lockfile.write", details={"skills": len(entries)})
    return lock


def read_lockfile(data_dir=None):
    lock = _read_json(skills_root(data_dir) / LOCK_NAME)
    if not lock:
        raise CuratorError("no skills lockfile yet")
    return lock


def verify_lockfile(data_dir=None):
    """Compare the lockfile with what is actually installed."""
    lock = read_lockfile(data_dir)
    installed = {s["name"]: s for s in skillhub.list_installed(data_dir)
                 if not s.get("error")}
    rows = []
    for entry in lock.get("skills", []):
        skill = installed.get(entry["name"])
        if skill is None:
            status = "missing"
        elif _digest_file(Path(skill["path"]) / "SKILL.md") != entry["sha256"]:
            status = "changed"
        else:
            status = "ok"
        rows.append({"name": entry["name"], "status": status})
    locked = {e["name"] for e in lock.get("skills", [])}
    for name in sorted(set(installed) - locked):
        rows.append({"name": name, "status": "unlocked"})
    return rows


def restore_from_lockfile(data_dir=None, approved=False, approve_fn=None,
                          fetch=None, git_clone=None):
    """Install any lockfile skills that are missing, from their sources."""
    lock = read_lockfile(data_dir)
    installed = {s["name"] for s in skillhub.list_installed(data_dir)}
    results = []
    for entry in lock.get("skills", []):
        if entry["name"] in installed:
            results.append({"name": entry["name"], "status": "present"})
            continue
        if not entry.get("source") or entry.get("kind") in ("draft", "local"):
            results.append({"name": entry["name"],
                            "status": "no-source"})
            continue
        skillhub.install_skill(entry["source"], data_dir=data_dir,
                               approved=approved, approve_fn=approve_fn,
                               fetch=fetch, git_clone=git_clone,
                               expected_name=entry["name"])
        results.append({"name": entry["name"], "status": "installed"})
    _ledger(_root(data_dir), "lockfile.restore",
            details={"results": results})
    return results


# ------------------------------------------------- guard, trust, quarantine

_TEXT_RULES = [
    (re.compile(r"\b(curl|wget)\b[^\n|]*\|\s*(sh|bash)\b"), "high",
     "pipes a download into a shell"),
    (re.compile(r"\brm\s+-[a-z]*r[a-z]*f\b"), "high",
     "recursive force delete"),
    (re.compile(r"ignore (all )?(previous|prior) instructions", re.I),
     "high", "tries to override instructions"),
    (re.compile(r"(~|\$HOME)/\.(ssh|aws|gnupg)\b"), "medium",
     "touches credential folders"),
    (re.compile(r"\bchmod\s+777\b"), "medium",
     "world-writable permissions"),
    (re.compile(r"[A-Za-z0-9+/]{120,}={0,2}"), "low",
     "long encoded blob"),
]


def _python_findings(path, text):
    findings = []
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return [{"file": path, "severity": "medium",
                 "rule": "python-syntax", "detail": "does not parse"}]
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            func = node.func
            dotted = ""
            while isinstance(func, ast.Attribute):
                dotted = func.attr + ("." + dotted if dotted else "")
                func = func.value
            if isinstance(func, ast.Name):
                dotted = func.id + ("." + dotted if dotted else "")
            if dotted in ("eval", "exec", "os.system", "os.popen"):
                findings.append({"file": path, "severity": "high",
                                 "rule": dotted,
                                 "detail": "dynamic/shell execution"})
            elif dotted.startswith("subprocess."):
                shell = any(kw.arg == "shell" and
                            isinstance(kw.value, ast.Constant) and
                            kw.value.value for kw in node.keywords)
                findings.append({
                    "file": path,
                    "severity": "high" if shell else "medium",
                    "rule": dotted,
                    "detail": "subprocess with shell=True" if shell
                    else "runs a subprocess"})
            elif dotted in ("socket.socket", "urllib.request.urlopen",
                            "requests.get", "requests.post"):
                findings.append({"file": path, "severity": "medium",
                                 "rule": dotted,
                                 "detail": "network access"})
    return findings


def guard_scan(folder, trust="community"):
    """Statically scan a skill folder and judge it for a trust tier.

    Verdicts: ``allow``, ``warn``, ``quarantine`` or ``block``.  The
    same finding counts for less from a trusted source and more from
    an untrusted one; built-ins are only ever warned about.
    """
    if trust not in TRUST_TIERS:
        raise CuratorError("unknown trust tier %r" % (trust,))
    folder = Path(folder)
    findings = []
    for path in sorted(p for p in folder.rglob("*") if p.is_file()):
        if ".git" in path.parts:
            continue
        rel = str(path.relative_to(folder))
        if path.is_symlink():
            findings.append({"file": rel, "severity": "high",
                             "rule": "symlink", "detail": "symlinked file"})
            continue
        try:
            text = path.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        for pattern, severity, detail in _TEXT_RULES:
            if pattern.search(text):
                findings.append({"file": rel, "severity": severity,
                                 "rule": detail, "detail": detail})
        if path.suffix == ".py":
            findings += _python_findings(rel, text)
    weights = {"low": 1, "medium": 3, "high": 8}
    score = sum(weights[f["severity"]] for f in findings)
    limits = {"builtin": (10 ** 9, 10 ** 9), "trusted": (16, 32),
              "community": (8, 24), "untrusted": (1, 8)}
    warn_at, block_at = limits[trust]
    if score == 0:
        verdict = "allow"
    elif score >= block_at:
        verdict = "block"
    elif score >= warn_at:
        verdict = "quarantine" if trust != "builtin" else "warn"
    else:
        verdict = "warn"
    return {"trust": trust, "score": score, "verdict": verdict,
            "findings": findings}


def scan_installed(data_dir=None):
    """Guard-scan every installed skill at its recorded trust tier."""
    rows = []
    for skill in skillhub.list_installed(data_dir):
        if skill.get("error"):
            continue
        trust = get_trust(skill["name"], data_dir=data_dir)
        scan = guard_scan(skill["path"], trust=trust)
        rows.append({"name": skill["name"], **scan})
    return rows


def quarantine_skill(name, reason="", data_dir=None):
    """Move a skill out of service into ``.quarantine/``."""
    _check_name(name)
    root = _root(data_dir)
    if not (root / name / "SKILL.md").is_file():
        raise CuratorError("skill %r is not installed" % name)
    _move_skill(root, name, ".quarantine")
    state = _state(root)
    record = _skill_record(state, name)
    record["state"] = "quarantined"
    record["quarantine_reason"] = str(reason)
    _save_state(root, state)
    _ledger(root, "skill.quarantine", skill=name,
            details={"reason": str(reason)})
    return {"name": name, "state": "quarantined", "reason": str(reason)}


def list_quarantined(data_dir=None):
    return _bucket_listing(skills_root(data_dir), ".quarantine")


def release_quarantine(name, data_dir=None, approved=False,
                       approve_fn=None):
    """Return a quarantined skill to service, with approval."""
    _require_approval("Release quarantined skill %r back into service?"
                      % name, approved, approve_fn)
    return _restore_from_bucket(name, ".quarantine", data_dir,
                                "skill.release")


# -------------------------------------------------------------------- taps

def add_tap(name, url, trust="community", data_dir=None):
    """Register a catalog source (a JSON list of skill entries)."""
    _check_name(name, "tap")
    if trust not in TRUST_TIERS:
        raise CuratorError("unknown trust tier %r" % (trust,))
    if not str(url).startswith(("http://", "https://")):
        raise CuratorError("tap URL must be http(s)")
    root = _root(data_dir)
    state = _state(root)
    taps = [t for t in state["taps"] if t["name"] != name]
    tap = {"name": name, "url": str(url), "trust": trust}
    taps.append(tap)
    state["taps"] = taps
    _save_state(root, state)
    _ledger(root, "tap.add", details=tap)
    return dict(tap)


def remove_tap(name, data_dir=None):
    root = _root(data_dir)
    state = _state(root)
    kept = [t for t in state["taps"] if t["name"] != name]
    if len(kept) == len(state["taps"]):
        raise CuratorError("no tap named %r" % (name,))
    state["taps"] = kept
    _save_state(root, state)
    _ledger(root, "tap.remove", details={"tap": name})
    return True


def list_taps(data_dir=None):
    return [dict(t) for t in _state(skills_root(data_dir))["taps"]]


def _default_fetch(url):
    request = urllib.request.Request(url,
                                     headers={"User-Agent": "B3-curator"})
    with urllib.request.urlopen(request, timeout=20) as response:
        return response.read(2 * 1024 * 1024).decode("utf-8")


def fetch_taps(data_dir=None, fetch=None):
    """Merge every tap's catalog, deduplicated by skill name.

    On a clash the higher trust tier wins.  A tap that fails is
    reported in ``errors`` instead of sinking the whole merge.
    """
    installed = {s["name"] for s in skillhub.list_installed(data_dir)}
    rank = {tier: index for index, tier in enumerate(TRUST_TIERS)}
    merged, errors = {}, []
    for tap in list_taps(data_dir):
        try:
            payload = (fetch or _default_fetch)(tap["url"])
            if isinstance(payload, bytes):
                payload = payload.decode("utf-8")
            catalog = json.loads(payload)
            if isinstance(catalog, dict):
                catalog = catalog.get("skills", [])
        except Exception as exc:
            errors.append({"tap": tap["name"], "error": str(exc)})
            continue
        for item in catalog:
            if not isinstance(item, dict) or not item.get("name"):
                continue
            entry = {"name": str(item["name"]),
                     "description": str(item.get("description") or ""),
                     "version": str(item.get("version") or ""),
                     "source": str(item.get("source") or item.get("url")
                                   or ""),
                     "tap": tap["name"], "trust": tap["trust"],
                     "installed": str(item["name"]) in installed}
            current = merged.get(entry["name"])
            if current is None or rank[tap["trust"]] < rank[current["trust"]]:
                merged[entry["name"]] = entry
    skills = sorted(merged.values(), key=lambda e: e["name"])
    return {"skills": skills, "errors": errors}


def search_taps(query, data_dir=None, fetch=None):
    needle = str(query).strip().lower()
    result = fetch_taps(data_dir=data_dir, fetch=fetch)
    if needle:
        result["skills"] = [s for s in result["skills"]
                            if needle in s["name"].lower()
                            or needle in s["description"].lower()]
    return result


# ------------------------------------------- backup and well-known taps

def backup_skills(destination, data_dir=None):
    """Zip the whole skills root (skills, state, ledger) to a file."""
    import zipfile

    root = _root(data_dir)
    destination = Path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    count = 0
    with zipfile.ZipFile(destination, "w", zipfile.ZIP_DEFLATED) as archive:
        for path in sorted(p for p in root.rglob("*") if p.is_file()):
            archive.write(path, str(path.relative_to(root)))
            count += 1
    _ledger(root, "backup.create", details={"files": count})
    return {"path": str(destination), "files": count}


def restore_backup(archive_path, data_dir=None, approved=False,
                   approve_fn=None):
    """Restore a backup zip over the skills root, with approval.

    Entries are checked so nothing can escape the skills root.
    Existing files with the same path are replaced; other files stay.
    """
    import zipfile

    _require_approval("Restore skills backup %s over the current skills?"
                      % archive_path, approved, approve_fn)
    root = _root(data_dir)
    count = 0
    with zipfile.ZipFile(archive_path) as archive:
        for member in archive.infolist():
            target = (root / member.filename).resolve()
            inside = (root.resolve() in target.parents
                      or target == root.resolve())
            if not inside:
                raise CuratorError("unsafe path in backup: %s"
                                   % member.filename)
            if member.is_dir():
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(archive.read(member))
            count += 1
    _ledger(root, "backup.restore", details={"files": count})
    return {"files": count}


def wellknown_index_url(base_url):
    """Index URL for a site exposing a well-known skills endpoint."""
    base = str(base_url).rstrip("/")
    if base.endswith("/index.json"):
        return base
    if "/.well-known/skills" in base:
        return base.split("/.well-known/skills", 1)[0] + \
            "/.well-known/skills/index.json"
    return base + "/.well-known/skills/index.json"


def add_wellknown_tap(name, base_url, trust="community", data_dir=None):
    """Register a tap from a site's well-known skills endpoint."""
    tap = add_tap(name, wellknown_index_url(base_url), trust=trust,
                  data_dir=data_dir)
    root = _root(data_dir)
    state = _state(root)
    for entry in state["taps"]:
        if entry["name"] == name:
            entry["kind"] = "well-known"
            tap = dict(entry)
    _save_state(root, state)
    return tap


def fetch_all_taps(data_dir=None, fetch=None):
    """fetch_taps, with installable source URLs filled in for
    well-known taps (their index entries name files, not URLs)."""
    result = fetch_taps(data_dir=data_dir, fetch=fetch)
    taps = {t["name"]: t for t in list_taps(data_dir)}
    for entry in result["skills"]:
        tap = taps.get(entry["tap"], {})
        if not entry["source"] and tap.get("kind") == "well-known":
            base = tap["url"].rsplit("/index.json", 1)[0]
            entry["source"] = "%s/%s/SKILL.md" % (base, entry["name"])
    return result


# --------------------------- marketplace adapters, consolidation, rollback

MARKETPLACES = {
    "lobehub": "https://chat-agents.lobehub.com",
    "browse": "https://browse.sh",
    "clawhub": "https://clawhub.ai",
}


def _fetch_json(fetch, url):
    payload = (fetch or _default_fetch)(url)
    if isinstance(payload, bytes):
        payload = payload.decode("utf-8")
    return json.loads(payload)


def _slugify(text):
    slug = re.sub(r"[^a-z0-9]+", "-", str(text).lower()).strip("-")
    return slug[:64].strip("-") or "marketplace-skill"


def marketplace_search(kind, query="", fetch=None, base_url=None,
                       limit=20):
    """Search a skill marketplace; returns normalized entries.

    Adapters: ``lobehub`` (agent index JSON), ``browse`` (catalog
    JSON), ``clawhub`` (search API JSON).  ``base_url`` overrides the
    default endpoint, which also keeps tests offline via ``fetch``.
    """
    if kind not in MARKETPLACES:
        raise CuratorError("unknown marketplace %r" % (kind,))
    base = (base_url or MARKETPLACES[kind]).rstrip("/")
    needle = str(query).strip().lower()
    entries = []
    if kind == "lobehub":
        data = _fetch_json(fetch, base + "/index.json")
        for agent in data.get("agents", []):
            meta = agent.get("meta") or {}
            entries.append({"identifier": agent.get("identifier", ""),
                            "name": _slugify(agent.get("identifier")
                                             or meta.get("title", "")),
                            "description": meta.get("description", ""),
                            "source": "lobehub", "trust": "community"})
    elif kind == "browse":
        data = _fetch_json(fetch, base + "/api/skills")
        for skill in data.get("skills", []):
            entries.append({"identifier": skill.get("slug", ""),
                            "name": _slugify(skill.get("slug", "")),
                            "description": skill.get("description", ""),
                            "source": "browse", "trust": "community"})
    else:  # clawhub
        from urllib.parse import quote
        url = base + "/api/v1/search?q=" + quote(str(query))
        data = _fetch_json(fetch, url)
        rows = data.get("results") or data.get("skills") or \
            data.get("items") or []
        for row in rows:
            slug = row.get("slug") or row.get("name", "")
            entries.append({"identifier": slug,
                            "name": _slugify(slug),
                            "description": row.get("description") or
                            row.get("summary", ""),
                            "source": "clawhub", "trust": "community"})
    if needle and kind != "clawhub":
        entries = [e for e in entries
                   if needle in e["name"]
                   or needle in e["description"].lower()]
    return entries[:limit]


def marketplace_skill_text(kind, identifier, fetch=None, base_url=None):
    """Fetch one marketplace entry and convert it to SKILL.md text."""
    if kind not in MARKETPLACES:
        raise CuratorError("unknown marketplace %r" % (kind,))
    base = (base_url or MARKETPLACES[kind]).rstrip("/")
    if kind == "lobehub":
        data = _fetch_json(fetch, "%s/%s.json" % (base, identifier))
        meta = data.get("meta") or {}
        name = _slugify(identifier)
        description = (meta.get("description") or
                       "Imported agent skill.")[:300]
        body = ((data.get("config") or {}).get("systemRole") or
                "Follow the imported instructions carefully.")
        return ("---\nname: %s\ndescription: %s\nversion: 0.1.0\n"
                "tags: [lobehub]\n---\n\n# %s\n\n%s\n"
                % (name, description, name, body))
    if kind == "browse":
        data = _fetch_json(fetch, "%s/api/skills/%s" % (base, identifier))
        skill = data.get("skill") or data
        url = skill.get("skillMdUrl") or skill.get("skill_md_url")
        if url:
            text = (fetch or _default_fetch)(url)
            return text.decode("utf-8") if isinstance(text, bytes) else text
        if skill.get("skillMd"):
            return skill["skillMd"]
        raise CuratorError("browse entry has no SKILL.md")
    # clawhub
    data = _fetch_json(fetch, "%s/api/v1/skills/%s" % (base, identifier))
    skill = data.get("skill") or data
    for key in ("skillMd", "skill_md", "content", "body"):
        if skill.get(key):
            text = skill[key]
            if text.lstrip().startswith("---"):
                return text
            name = _slugify(identifier)
            description = (skill.get("description") or
                           "Imported marketplace skill.")[:300]
            return ("---\nname: %s\ndescription: %s\nversion: 0.1.0\n"
                    "tags: [clawhub]\n---\n\n# %s\n\n%s\n"
                    % (name, description, name, text))
    url = skill.get("downloadUrl") or skill.get("download_url")
    if url:
        text = (fetch or _default_fetch)(url)
        return text.decode("utf-8") if isinstance(text, bytes) else text
    raise CuratorError("clawhub entry has no SKILL.md content")


def install_marketplace(kind, identifier, data_dir=None, approved=False,
                        approve_fn=None, fetch=None, base_url=None,
                        force=False):
    """Install a marketplace skill with the usual validation+approval."""
    import tempfile as _tempfile

    text = marketplace_skill_text(kind, identifier, fetch=fetch,
                                  base_url=base_url)
    info = skillhub.validate_skill_text(text)
    scan_dir = None
    with _tempfile.TemporaryDirectory(prefix="b3-market-") as work:
        folder = Path(work) / "skill"
        folder.mkdir()
        (folder / "SKILL.md").write_text(text, encoding="utf-8")
        scan = guard_scan(folder, trust="community")
        if scan["verdict"] == "block":
            raise CuratorError("guard blocked %s skill %r: %s"
                               % (kind, identifier,
                                  ", ".join(f["rule"]
                                            for f in scan["findings"])))
        result = skillhub.install_local(folder, data_dir=data_dir,
                                        approved=approved,
                                        approve_fn=approve_fn, force=force)
    set_trust(info["name"], "community", data_dir=data_dir)
    _ledger(_root(data_dir), "marketplace.install", skill=info["name"],
            details={"marketplace": kind, "identifier": identifier})
    result["marketplace"] = kind
    return result


def _tokens(text):
    stop = {"the", "and", "for", "with", "when", "then", "this",
            "that", "skill", "steps", "follow"}
    return {w for w in re.findall(r"[a-z0-9]+", str(text).lower())
            if len(w) > 2 and w not in stop}


def find_duplicates(data_dir=None, threshold=0.5):
    """Near-duplicate installed skills by token overlap (Jaccard)."""
    details = []
    for skill in skillhub.list_installed(data_dir):
        if skill.get("error"):
            continue
        detail = skillhub.inspect_skill(skill["name"], data_dir=data_dir)
        details.append((skill["name"], _tokens(
            skill["name"] + " " + skill["description"] + " "
            + detail["body"])))
    pairs = []
    for index, (name_a, tokens_a) in enumerate(details):
        for name_b, tokens_b in details[index + 1:]:
            union = tokens_a | tokens_b
            score = len(tokens_a & tokens_b) / len(union) if union else 0
            if score >= threshold:
                pairs.append({"skills": [name_a, name_b],
                              "similarity": round(score, 3)})
    return sorted(pairs, key=lambda p: -p["similarity"])


def consolidation_plan(data_dir=None, threshold=0.5):
    """Proposed merges: keep the more-used skill, archive the other."""
    usage = {row["name"]: row["uses"]
             for row in skillhub.usage_stats(data_dir)}
    plan = []
    for pair in find_duplicates(data_dir, threshold=threshold):
        first, second = pair["skills"]
        keep, drop = ((first, second)
                      if usage.get(first, 0) >= usage.get(second, 0)
                      else (second, first))
        plan.append({"keep": keep, "drop": drop,
                     "similarity": pair["similarity"]})
    return plan


def snapshot_skill(name, data_dir=None):
    """Zip a skill into .snapshots/ and record it in the ledger."""
    import zipfile

    _check_name(name)
    root = _root(data_dir)
    folder = root / name
    if not (folder / "SKILL.md").is_file():
        raise CuratorError("skill %r is not installed" % name)
    snap_dir = root / ".snapshots"
    snap_dir.mkdir(parents=True, exist_ok=True)
    stamp = _now().strftime("%Y%m%d%H%M%S") + "-" + uuid.uuid4().hex[:6]
    archive = snap_dir / ("%s-%s.zip" % (name, stamp))
    with zipfile.ZipFile(archive, "w", zipfile.ZIP_DEFLATED) as bundle:
        for path in sorted(p for p in folder.rglob("*") if p.is_file()):
            bundle.write(path, str(path.relative_to(folder)))
    entry = _ledger(root, "skill.snapshot", skill=name,
                    details={"snapshot": archive.name})
    return {"name": name, "snapshot": archive.name,
            "ledger_id": entry["id"], "path": str(archive)}


def list_snapshots(name=None, data_dir=None):
    folder = skills_root(data_dir) / ".snapshots"
    rows = []
    if folder.is_dir():
        for path in sorted(folder.glob("*.zip")):
            if name is None or path.name.startswith(name + "-"):
                rows.append({"snapshot": path.name, "path": str(path)})
    return rows


def rollback_skill(name, snapshot=None, data_dir=None, approved=False,
                   approve_fn=None):
    """Restore a skill from a snapshot (latest by default)."""
    import zipfile

    _check_name(name)
    _require_approval("Roll back skill %r to a snapshot?" % name,
                      approved, approve_fn)
    root = _root(data_dir)
    snapshots = list_snapshots(name, data_dir=data_dir)
    if snapshot:
        snapshots = [s for s in snapshots if s["snapshot"] == snapshot]
    if not snapshots:
        raise CuratorError("no snapshot for skill %r" % name)
    chosen = snapshots[-1]
    folder = root / name
    if folder.exists():
        shutil.rmtree(folder)
    folder.mkdir(parents=True)
    with zipfile.ZipFile(chosen["path"]) as archive:
        for member in archive.infolist():
            target = (folder / member.filename).resolve()
            if folder.resolve() not in target.parents:
                raise CuratorError("unsafe path in snapshot: %s"
                                   % member.filename)
            if not member.is_dir():
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(member))
    _ledger(root, "skill.rollback", skill=name,
            details={"snapshot": chosen["snapshot"]})
    return {"name": name, "snapshot": chosen["snapshot"]}


def merge_skills(keep, drop, data_dir=None, approved=False,
                 approve_fn=None):
    """Consolidate two skills: append drop's body to keep, archive drop.

    Both skills are snapshotted first, so the merge can be rolled back.
    """
    _check_name(keep)
    _check_name(drop)
    if keep == drop:
        raise CuratorError("cannot merge a skill into itself")
    _require_approval("Merge skill %r into %r and archive %r?"
                      % (drop, keep, drop), approved, approve_fn)
    root = _root(data_dir)
    keep_detail = skillhub.inspect_skill(keep, data_dir=data_dir)
    drop_detail = skillhub.inspect_skill(drop, data_dir=data_dir)
    snapshot_skill(keep, data_dir=data_dir)
    snapshot_skill(drop, data_dir=data_dir)
    keep_md = root / keep / "SKILL.md"
    text = keep_md.read_text(encoding="utf-8")
    addition = ("\n\n## Merged from %s\n\n%s\n"
                % (drop, drop_detail["body"].strip()))
    if addition.strip() not in text:
        keep_md.write_text(text.rstrip() + addition, encoding="utf-8")
    _move_skill(root, drop, ".archive")
    state = _state(root)
    _skill_record(state, drop)["state"] = "archived"
    _save_state(root, state)
    _ledger(root, "curator.merge", skill=keep,
            details={"merged_from": drop})
    return {"keep": keep, "archived": drop}


# --- Hermes-parity curator config, provenance, dry-run and umbrella skills ---
CURATOR_DEFAULTS = {"enabled": True, "interval_hours": 168, "min_idle_hours": 2,
                    "stale_after_days": 30, "archive_after_days": 90,
                    "consolidate": True, "backup_enabled": True, "backup_keep": 5,
                    "prune_builtins": False}


def curator_config(config=None):
    section = {}
    if isinstance(config, dict):
        section = config.get("curator") or {}
        if not isinstance(section, dict):
            section = {}
    merged = dict(CURATOR_DEFAULTS)
    for key in CURATOR_DEFAULTS:
        if key in section:
            merged[key] = section[key]
    return merged


def curator_status(data_dir=None, config=None, now=None):
    root = _root(data_dir)
    state = _state(root)
    cfg = curator_config(config)
    last = state.get("last_run_at")
    moment = now or time.time()
    next_due = (float(last) + cfg["interval_hours"] * 3600) if last else moment
    return {"enabled": bool(cfg["enabled"]), "paused": bool(state.get("paused")),
            "last_run_at": last, "next_due_at": next_due, "due": moment >= next_due,
            "config": cfg, "last_summary": state.get("last_summary")}


def set_curator_paused(paused=True, data_dir=None):
    root = _root(data_dir)
    state = _state(root)
    state["paused"] = bool(paused)
    _save_state(root, state)
    _ledger(root, "curator.pause" if paused else "curator.resume")
    return {"paused": bool(paused)}


def curator_due(data_dir=None, config=None, idle_hours=None, now=None):
    status = curator_status(data_dir=data_dir, config=config, now=now)
    if not status["enabled"] or status["paused"] or not status["due"]:
        return False
    if idle_hours is not None and idle_hours < status["config"]["min_idle_hours"]:
        return False
    return True


def record_curator_run(summary, data_dir=None, now=None):
    root = _root(data_dir)
    state = _state(root)
    state["last_run_at"] = now or time.time()
    state["last_summary"] = summary
    _save_state(root, state)
    return curator_status(data_dir=data_dir, now=now)


def mark_skill_provenance(name, created_by="agent", data_dir=None):
    _check_name(name)
    root = _root(data_dir)
    state = _state(root)
    record = _skill_record(state, name)
    record["created_by"] = created_by
    record.setdefault("first_seen_at", time.time())
    _save_state(root, state)
    return record


def adopt_skill(name, data_dir=None):
    """Opt an existing user skill into curator management."""
    return mark_skill_provenance(name, created_by="adopted", data_dir=data_dir)


def curator_eligible(name, record=None, trust="", pinned=False, config=None):
    cfg = curator_config(config)
    if pinned:
        return False, "pinned"
    if trust == "builtin" and not cfg["prune_builtins"]:
        return False, "builtin"
    if trust in ("official", "trusted", "community"):
        return False, "hub-installed skills are not curated"
    created_by = (record or {}).get("created_by", "")
    if created_by not in ("agent", "adopted"):
        return False, "only agent-created or adopted skills are curated"
    return True, "eligible"


def seed_first_seen(data_dir=None, now=None):
    root = _root(data_dir)
    state = _state(root)
    moment = now or time.time()
    seeded = []
    for row in skillhub.list_installed(data_dir=data_dir):
        record = _skill_record(state, row["name"])
        if not record.get("first_seen_at"):
            record["first_seen_at"] = moment
            seeded.append(row["name"])
    _save_state(root, state)
    return seeded


def dry_run_curator(data_dir=None, config=None, now=None, write_report=False):
    cfg = curator_config(config)
    report = lifecycle_report(data_dir=data_dir,
                              stale_days=cfg["stale_after_days"],
                              archive_days=cfg["archive_after_days"], now=now)
    plan = {"dry_run": True, "config": cfg, "report": report,
            "status": curator_status(data_dir=data_dir, config=config, now=now)}
    if write_report:
        folder = _root(data_dir).parent / "logs" / "curator"
        folder.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime("%Y%m%d-%H%M%S", time.gmtime(now or time.time()))
        target = folder / (stamp + "-dry-run.json")
        target.write_text(json.dumps(plan, indent=2, default=str), encoding="utf-8")
        plan["report_path"] = str(target)
    return plan


def consolidate_umbrella(umbrella, members, data_dir=None, description="",
                         approved=False, approve_fn=None):
    """Create an umbrella skill absorbing member skills, then archive members."""
    _check_name(umbrella)
    members = [m for m in members if m != umbrella]
    for member in members:
        _check_name(member)
    if not members:
        raise CuratorError("umbrella consolidation needs at least one member skill")
    _require_approval("Consolidate %s into umbrella skill %r?" % (", ".join(members), umbrella),
                      approved, approve_fn)
    root = _root(data_dir)
    folder = root / umbrella
    folder.mkdir(parents=True, exist_ok=True)
    sections = []
    for member in members:
        detail = skillhub.inspect_skill(member, data_dir=data_dir)
        snapshot_skill(member, data_dir=data_dir)
        sections.append("## " + member + "\n\n" + str(detail.get("body") or "").strip())
        member_dir = root / member
        for support in ("references", "templates", "scripts", "assets"):
            source = member_dir / support
            if source.is_dir():
                dest = folder / support / member
                if dest.exists():
                    shutil.rmtree(dest)
                shutil.copytree(source, dest)
    text = ("---\nname: " + umbrella + "\ndescription: " +
            json.dumps(description or ("Umbrella skill covering " + ", ".join(members))) +
            "\n---\n\n# " + umbrella + "\n\n" + "\n\n".join(sections) + "\n")
    (folder / "SKILL.md").write_text(text, encoding="utf-8")
    state = _state(root)
    _skill_record(state, umbrella)["created_by"] = "agent"
    for member in members:
        _move_skill(root, member, ".archive")
        _skill_record(state, member)["state"] = "archived"
        _skill_record(state, member)["absorbed_into"] = umbrella
    _save_state(root, state)
    _ledger(root, "curator.umbrella", skill=umbrella, details={"members": members})
    return {"umbrella": umbrella, "archived": members, "path": str(folder)}


def prune_curator_backups(backup_dir, keep=5):
    folder = Path(backup_dir)
    if not folder.is_dir():
        return []
    items = sorted((p for p in folder.iterdir() if p.is_dir() or p.suffix == ".zip"),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    removed = []
    for item in items[max(0, int(keep)):]:
        if item.is_dir():
            shutil.rmtree(item, ignore_errors=True)
        else:
            item.unlink(missing_ok=True)
        removed.append(item.name)
    return removed


__all__ += ["marketplace_search", "marketplace_catalog", "backup_skills", "restore_backup",
            "find_duplicate_skills", "snapshot_skill", "list_snapshots", "rollback_skill",
            "merge_skills", "curator_config", "curator_status", "set_curator_paused",
            "curator_due", "record_curator_run", "mark_skill_provenance", "adopt_skill",
            "curator_eligible", "seed_first_seen", "dry_run_curator",
            "consolidate_umbrella", "prune_curator_backups"]

import time  # used by curator status/dry-run helpers above
__all__ = [n for n in __all__ if n not in ("marketplace_catalog", "find_duplicate_skills")]
