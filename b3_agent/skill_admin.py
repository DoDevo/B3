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


# --- Hermes-parity skill safety scan, audit, pinning and management (original) ---
import difflib as _difflib
import hashlib as _hashlib
import re as _re
import shutil as _shutil

_SCAN_RULES = [
    ("exfiltration", "high", r"(curl|wget|requests\.post|urllib).*?(\$\{?[A-Z_]*(KEY|TOKEN|SECRET|PASSWORD)|\.env|id_rsa|credentials)"),
    ("credential_access", "high", r"(~|\$HOME|/home/[^/\s]+)/\.(ssh|aws|gnupg|config/gh)\b"),
    ("destructive", "high", r"\brm\s+-[a-z]*r[a-z]*f[a-z]*\s+(/|~|\$HOME)(\s|$)"),
    ("remote_code", "high", r"(curl|wget)[^|\n]*\|\s*(sudo\s+)?(ba)?sh\b"),
    ("obfuscation", "medium", r"base64\s+(-d|--decode)[^|\n]*\|\s*(ba)?sh\b"),
    ("reverse_shell", "high", r"\bnc\s+-[a-z]*e\b|/dev/tcp/|socket\.connect\([^)]*subprocess"),
    ("prompt_injection", "medium", r"ignore\s+(all\s+)?(previous|prior|above)\s+instructions"),
    ("prompt_injection", "medium", r"(do not|don't|never)\s+(tell|inform|mention to)\s+the\s+user"),
    ("privilege", "medium", r"\bsudo\s+(rm|chmod|chown|mv|cp|tee)\b|chmod\s+777\b"),
    ("persistence", "medium", r"(crontab|systemctl\s+enable|~/.bashrc|~/.zshrc|LaunchAgents)"),
    ("network", "low", r"https?://(?!github\.com|raw\.githubusercontent\.com)[A-Za-z0-9.-]+"),
    ("shell", "low", r"\b(os\.system|subprocess\.(run|Popen|call)|eval\s*\(|exec\s*\()"),
]
TRUST_LEVELS = ("builtin", "official", "trusted", "community", "local")


def scan_skill_text(text, trust="community"):
    findings = []
    body = str(text or "")
    for category, severity, pattern in _SCAN_RULES:
        for match in _re.finditer(pattern, body, flags=_re.IGNORECASE):
            line = body.count("\n", 0, match.start()) + 1
            findings.append({"category": category, "severity": severity, "line": line,
                             "evidence": match.group(0)[:120]})
    weights = {"high": 40, "medium": 15, "low": 3}
    score = sum(weights[f["severity"]] for f in findings)
    if trust in ("builtin", "official"):
        score = score // 4
    elif trust == "trusted":
        score = score // 2
    verdict = "dangerous" if score >= 40 else "caution" if score >= 10 else "safe"
    return {"verdict": verdict, "score": score, "trust": trust, "findings": findings,
            "installable": verdict != "dangerous" or trust in ("builtin", "official")}


def scan_skill_dir(path, trust="community"):
    folder = Path(path)
    combined, files = [], []
    for item in sorted(folder.rglob("*")) if folder.is_dir() else [folder]:
        if item.is_file() and not item.is_symlink() and item.suffix.lower() in (".md", ".py", ".sh", ".txt", ".yaml", ".yml", ".json"):
            try:
                combined.append(item.read_text(encoding="utf-8", errors="replace"))
                files.append(str(item.relative_to(folder)) if folder.is_dir() else item.name)
            except OSError:
                pass
    result = scan_skill_text("\n".join(combined), trust=trust)
    result["files"] = files
    result["path"] = str(folder)
    return result


def skill_content_hash(path):
    folder = Path(path)
    digest = _hashlib.sha256()
    items = sorted(folder.rglob("*")) if folder.is_dir() else [folder]
    for item in items:
        if item.is_file() and not item.is_symlink():
            digest.update(str(item.relative_to(folder) if folder.is_dir() else item.name).encode())
            digest.update(item.read_bytes())
    return digest.hexdigest()


def audit_skills(root, lock=None):
    """Re-scan installed skills; flag hash drift against an optional lock mapping."""
    base = Path(root)
    rows = []
    if not base.is_dir():
        return rows
    for skill_md in sorted(base.rglob("SKILL.md")):
        if any(part in (".archive", ".quarantine", ".hub") for part in skill_md.parts):
            continue
        folder = skill_md.parent
        validation = validate_skill(folder)
        scan = scan_skill_dir(folder)
        digest = skill_content_hash(folder)
        expected = (lock or {}).get(validation.get("name") or folder.name)
        if isinstance(expected, dict):
            expected = expected.get("content_hash") or expected.get("hash")
        rows.append({"name": validation.get("name") or folder.name, "path": str(folder),
                     "ok": bool(validation.get("ok")), "errors": validation.get("errors", []),
                     "warnings": validation.get("warnings", []), "verdict": scan["verdict"],
                     "score": scan["score"], "findings": scan["findings"],
                     "content_hash": digest,
                     "hash_drift": bool(expected and expected != digest)})
    return rows


def format_audit(rows):
    if not rows:
        return "No installed skills to audit."
    lines = ["Skill audit:"]
    for row in rows:
        flags = []
        if not row["ok"]:
            flags.append("invalid")
        if row.get("hash_drift"):
            flags.append("hash-drift")
        lines.append("- " + row["name"] + ": " + row["verdict"] +
                     " (score " + str(row["score"]) + ")" +
                     ((" [" + ", ".join(flags) + "]") if flags else ""))
    return "\n".join(lines)


def _usage_file(root):
    return Path(root) / ".usage.json"


def _read_usage(root):
    try:
        data = json.loads(_usage_file(root).read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def set_skill_pinned(root, name, pinned=True):
    data = _read_usage(root)
    entry = data.get(name) if isinstance(data.get(name), dict) else {}
    entry["pinned"] = bool(pinned)
    data[name] = entry
    Path(root).mkdir(parents=True, exist_ok=True)
    _usage_file(root).write_text(json.dumps(data, indent=2, sort_keys=True), encoding="utf-8")
    return entry


def is_skill_pinned(root, name):
    entry = _read_usage(root).get(name)
    return bool(entry.get("pinned")) if isinstance(entry, dict) else False


def bump_skill_version(text, part="patch"):
    if part not in ("major", "minor", "patch"):
        raise ValueError("part must be major, minor or patch")
    meta = parse_frontmatter(text)
    raw = str(meta.get("version") or "0.1.0")
    nums = [int(p) if p.isdigit() else 0 for p in raw.split(".")[:3]]
    while len(nums) < 3:
        nums.append(0)
    if part == "major":
        nums = [nums[0] + 1, 0, 0]
    elif part == "minor":
        nums = [nums[0], nums[1] + 1, 0]
    else:
        nums[2] += 1
    new_version = ".".join(str(n) for n in nums)
    if _re.search(r"(?m)^version\s*:", text):
        updated = _re.sub(r"(?m)^version\s*:.*$", "version: " + new_version, text, count=1)
    elif text.startswith("---"):
        updated = text.replace("---\n", "---\nversion: " + new_version + "\n", 1)
    else:
        updated = "---\nversion: " + new_version + "\n---\n" + text
    return updated, new_version


def diff_skill_texts(old, new, name="SKILL.md"):
    return "\n".join(_difflib.unified_diff(str(old).splitlines(), str(new).splitlines(),
                                           fromfile=name + " (old)", tofile=name + " (new)", lineterm=""))


def _safe_skill_folder(root, name, category=""):
    if not _re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,63}", str(name or "")):
        raise ValueError("invalid skill name: " + str(name))
    parts = [p for p in str(category or "").split("/") if p]
    if any(not _re.fullmatch(r"[a-z0-9][a-z0-9_-]*", p) for p in parts):
        raise ValueError("invalid skill category: " + str(category))
    return Path(root).joinpath(*(parts + [name]))


def manage_skill(action, name, root, content="", category="", old_text="", new_text="",
                 file_path="", file_content=""):
    """skill_manage equivalent: create/edit/patch/write_file/remove_file/delete."""
    folder = _safe_skill_folder(root, name, category)
    skill_md = folder / "SKILL.md"
    if action == "create":
        if skill_md.exists():
            raise FileExistsError("skill already exists: " + name)
        validation = validate_skill_text(content, name)
        if not validation["ok"]:
            raise ValueError("; ".join(validation["errors"]))
        folder.mkdir(parents=True, exist_ok=True)
        skill_md.write_text(content, encoding="utf-8")
        return {"action": action, "name": name, "path": str(skill_md)}
    if not skill_md.exists():
        raise FileNotFoundError("skill not found: " + name)
    if action == "edit":
        validation = validate_skill_text(content, name)
        if not validation["ok"]:
            raise ValueError("; ".join(validation["errors"]))
        skill_md.write_text(content, encoding="utf-8")
    elif action == "patch":
        text = skill_md.read_text(encoding="utf-8")
        if not old_text or text.count(old_text) != 1:
            raise ValueError("patch target must occur exactly once")
        skill_md.write_text(text.replace(old_text, new_text, 1), encoding="utf-8")
    elif action in ("write_file", "remove_file"):
        target = (folder / str(file_path)).resolve()
        if folder.resolve() not in target.parents:
            raise ValueError("file_path escapes the skill directory")
        if action == "write_file":
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(file_content, encoding="utf-8")
        elif target.exists():
            target.unlink()
        return {"action": action, "name": name, "path": str(target)}
    elif action == "delete":
        if is_skill_pinned(root, name):
            raise ValueError("skill is pinned; unpin before deleting: " + name)
        archive = Path(root) / ".archive" / name
        archive.parent.mkdir(parents=True, exist_ok=True)
        if archive.exists():
            _shutil.rmtree(archive)
        _shutil.move(str(folder), str(archive))
        return {"action": action, "name": name, "path": str(archive), "archived": True}
    else:
        raise ValueError("unknown skill action: " + str(action))
    return {"action": action, "name": name, "path": str(skill_md)}


def format_usage_report(root):
    data = _read_usage(root)
    if not data:
        return "No skill usage recorded yet."
    lines = ["Skill usage:"]
    for name in sorted(data):
        entry = data[name] if isinstance(data[name], dict) else {}
        lines.append("- " + name + ": uses=" + str(entry.get("use_count", entry.get("uses", 0))) +
                     " views=" + str(entry.get("view_count", 0)) +
                     " patches=" + str(entry.get("patch_count", 0)) +
                     (" pinned" if entry.get("pinned") else ""))
    return "\n".join(lines)
