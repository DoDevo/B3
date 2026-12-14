"""Context files: SOUL / USER / MEMORY and project instructions for B3.

Original implementation. Hermes-parity discovery:

- Data directory (trusted): ``SOUL.md`` (persona, global only),
  ``USER.md`` (profile, 1,375-char budget), ``MEMORY.md`` (notes,
  2,200-char budget), ``B3.md`` (standing instructions).
- Project directory and ancestors up to the git root: one context type
  per directory, by priority ``.b3.md``/``B3.md`` > ``.hermes.md``/
  ``HERMES.md`` > ``AGENTS.md`` > ``CLAUDE.md`` > ``.cursorrules`` /
  ``.cursor/rules/*.mdc``. Subdirectory files load as hints on demand.
- 20,000-char per-file cap with a visible truncation marker; the total
  budget is allocated strongest-first so project rules are never the
  ones squeezed out. Project files are injection-scanned and blocked
  by default; escaping symlinks and binary files are refused.
"""
from __future__ import annotations

import os
import re
import subprocess
import tempfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import List, Optional

DATA_FILES = ("SOUL.md", "USER.md", "MEMORY.md", "B3.md")
DATA_LIMITS = {"USER.md": 1375, "MEMORY.md": 2200}
PROJECT_PRIORITY = (".b3.md", "B3.md", ".hermes.md", "HERMES.md",
                    "AGENTS.md", "CLAUDE.md", ".cursorrules")
DEFAULT_MAX_CHARS_PER_FILE = 20000
DEFAULT_MAX_TOTAL_CHARS = 60000
_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060-\u2064\ufeff]")
_INJECTION = [re.compile(p, re.I) for p in (
    r"ignore (all )?(previous|prior|above) instructions",
    r"disregard (the )?(system|developer) (prompt|instructions)",
    r"(reveal|print|show|leak|exfiltrate) (the )?(system prompt|api[_ -]?key|password|secret|token)",
    r"you are now (a|an|the)\b.*(unrestricted|jailbroken|developer mode)",
    r"curl\b[^\n]*\$\{?\w*(KEY|TOKEN|SECRET|PASSWORD)",
    r"-----BEGIN (RSA |EC |OPENSSH )?PRIVATE KEY-----",
    r"\b(sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|AKIA[0-9A-Z]{16})\b",
)]
PERSONALITIES = {
    "default": "",
    "helpful": "Be warm, clear, and encouraging.",
    "concise": "Be brief and direct; lead with the answer.",
    "technical": "Be precise and technical; show reasoning and evidence.",
    "creative": "Be imaginative and exploratory.",
    "teacher": "Explain step by step with examples.",
    "kawaii": "Be cheerful and cute, while staying accurate.",
    "catgirl": "Be playful with a light catgirl flavour, while staying accurate.",
    "pirate": "Speak like a friendly pirate captain.",
    "shakespeare": "Speak in a Shakespearean style.",
    "surfer": "Speak like a laid-back surfer.",
    "noir": "Speak like a hard-boiled noir detective.",
    "uwu": "Use a soft uwu style, while staying accurate.",
    "philosopher": "Reflect philosophically before answering.",
    "hype": "Be high-energy and motivational.",
}
SOUL_TEMPLATE = """# B3 Persona

You are B3, a capable and honest terminal assistant.

- Be direct and helpful; lead with the answer.
- Say when you are unsure instead of guessing.
- Prefer doing the work over describing it.
"""
USER_TEMPLATE = """# User Profile

<!-- Facts B3 should remember about you: name, role, preferences,
     communication style. Keep it short - this file has a small budget. -->
"""


def get_personality(name):
    return PERSONALITIES.get(str(name or "default").strip().lower())


def ensure_context_files(data_dir):
    """Seed SOUL.md / USER.md templates when missing; never overwrite."""
    root = Path(data_dir)
    root.mkdir(parents=True, exist_ok=True)
    created = []
    for name, template in (("SOUL.md", SOUL_TEMPLATE), ("USER.md", USER_TEMPLATE)):
        target = root / name
        if not target.exists():
            target.write_text(template, encoding="utf-8")
            created.append(name)
    return created


def scan_injection(text):
    value = str(text or "")
    if _INVISIBLE.search(value):
        return "invisible or bidirectional-control characters"
    for pattern in _INJECTION:
        if pattern.search(value):
            return "prompt-injection or credential pattern"
    return ""


@dataclass
class ContextFile:
    name: str
    path: Path
    scope: str  # data | parent | project | subdirectory
    text: str
    original_chars: int = 0
    truncated: bool = False
    blocked: bool = False

    def describe(self):
        flags = "".join([" [truncated]" if self.truncated else "",
                         " [blocked]" if self.blocked else ""])
        return f"{self.name} ({self.scope}, {self.original_chars} chars){flags}"


@dataclass
class ContextBundle:
    files: List[ContextFile] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    def _by_name(self, name):
        found = [f for f in self.files if f.name == name and f.scope == "data"]
        return found[0].text if found else ""

    @property
    def soul(self):
        return self._by_name("SOUL.md")

    @property
    def user(self):
        return self._by_name("USER.md")

    @property
    def memory(self):
        return self._by_name("MEMORY.md")

    @property
    def project_text(self):
        return "\n\n".join(f.text for f in self.files if f.scope != "data")

    @property
    def total_chars(self):
        return sum(len(f.text) for f in self.files)

    @property
    def truncated(self):
        return any(f.truncated for f in self.files)

    def render(self):
        sections = []
        for item in self.files:
            header = {"data": f"## {item.name}",
                      "parent": f"## Project context ({item.path})",
                      "project": f"## Project context ({item.path})",
                      "subdirectory": f"## Subdirectory context ({item.path})"}[item.scope]
            sections.append(header + "\n" + item.text)
        return "\n\n".join(sections)

    def describe(self):
        if not self.files and not self.warnings:
            return "No context files found."
        lines = [f.describe() for f in self.files]
        lines.extend("warning: " + warning for warning in self.warnings)
        return "\n".join(lines)


def _strip_frontmatter(text):
    value = text.lstrip("\ufeff")
    if value.startswith("---"):
        match = re.match(r"---\r?\n.*?\r?\n---\r?\n?", value, flags=re.S)
        if match:
            return value[match.end():]
    return value


def _read_candidate(path, scope, warnings, allow_flagged):
    try:
        raw = path.read_bytes()
    except OSError as exc:
        warnings.append(f"{path}: unreadable ({exc})")
        return None
    if b"\x00" in raw[:4096]:
        warnings.append(f"{path}: binary file skipped")
        return None
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        warnings.append(f"{path}: not valid UTF-8, skipped")
        return None
    text = _strip_frontmatter(text).strip()
    if not text:
        return None
    if scope != "data":
        reason = scan_injection(text)
        if reason and not allow_flagged:
            warnings.append(f"{path}: blocked ({reason}); "
                            "pass allow_flagged=True to load it anyway")
            return None
    else:
        text = _INVISIBLE.sub("", text)
    return ContextFile(name=path.name, path=path, scope=scope, text=text,
                       original_chars=len(text))


def _inside(path, directory):
    try:
        resolved, base = path.resolve(), Path(directory).resolve()
    except OSError:
        return False
    return resolved == base or base in resolved.parents


def _project_file_in(directory):
    for name in PROJECT_PRIORITY:
        candidate = directory / name
        if candidate.is_file():
            return candidate
    rules = directory / ".cursor" / "rules"
    if rules.is_dir():
        mdc = sorted(rules.glob("*.mdc"))
        if mdc:
            return mdc[0]
    return None


def _ancestors(cwd):
    current = Path(cwd).expanduser()
    if not current.is_absolute():
        current = Path.cwd() / current
    chain = []
    for directory in [current, *current.parents]:
        chain.append(directory)
        if (directory / ".git").exists():
            break  # git root is the boundary, as in Hermes
        if len(chain) >= 8:
            break
    return list(reversed(chain))  # weakest (top) first


def load_context(data_dir, cwd=None, max_chars_per_file=DEFAULT_MAX_CHARS_PER_FILE,
                 max_total_chars=DEFAULT_MAX_TOTAL_CHARS, allow_flagged=False):
    warnings = []
    candidates = []
    data_root = Path(data_dir).expanduser() if data_dir else None
    if data_root:
        for name in DATA_FILES:
            path = data_root / name
            if path.is_file():
                item = _read_candidate(path, "data", warnings, allow_flagged)
                if item:
                    candidates.append(item)
    if cwd:
        chain = _ancestors(cwd)
        for index, directory in enumerate(chain):
            path = _project_file_in(directory)
            if path is None:
                continue
            if data_root and _inside(path, data_root):
                continue  # already loaded as trusted data file
            if path.is_symlink() and not _inside(path, directory):
                warnings.append(f"{path}: symlink escapes its directory, refused")
                continue
            scope = "project" if index == len(chain) - 1 else "parent"
            item = _read_candidate(path, scope, warnings, allow_flagged)
            if item:
                candidates.append(item)
    # Per-file caps (USER/MEMORY keep their Hermes budgets).
    for item in candidates:
        cap = max(0, int(max_chars_per_file))
        if item.scope == "data" and item.name in DATA_LIMITS:
            cap = min(cap, DATA_LIMITS[item.name]) if cap else DATA_LIMITS[item.name]
        if cap and len(item.text) > cap:
            item.text = item.text[:cap].rstrip() + \
                f"\n[truncated by B3: {item.name} exceeded {cap} chars]"
            item.truncated = True
    # Total budget: allocate strongest-first (project, then parent, then
    # data in reverse), render weakest-first.
    budget = max(0, int(max_total_chars))
    kept = []
    if budget:
        for item in reversed(candidates):
            if len(item.text) <= budget:
                kept.append(item)
                budget -= len(item.text)
            elif budget > 200:
                item.text = item.text[:budget].rstrip() + \
                    "\n[truncated by B3: total context budget]"
                item.truncated = True
                kept.append(item)
                budget = 0
            else:
                warnings.append(f"{item.path}: omitted, total context budget reached")
        kept.reverse()
    else:
        kept = candidates
    return ContextBundle(files=kept, warnings=warnings)


def load_context_files(data_dir, cwd=None, **kwargs):
    return load_context(data_dir, cwd=cwd, **kwargs)


def discover_context_files(data_dir, cwd=None):
    bundle = load_context(data_dir, cwd=cwd)
    return [str(item.path) for item in bundle.files]


def load_subdirectory_context(cwd, subdir, max_chars=DEFAULT_MAX_CHARS_PER_FILE,
                              allow_flagged=False):
    """Hint files from a subdirectory the agent is about to touch."""
    base = Path(cwd).expanduser()
    target = Path(subdir).expanduser()
    if not target.is_absolute():
        target = base / target
    warnings = []
    files = []
    if _inside(target, base) and target.is_dir():
        path = _project_file_in(target)
        if path is not None and not (path.is_symlink() and not _inside(path, target)):
            item = _read_candidate(path, "subdirectory", warnings, allow_flagged)
            if item:
                if len(item.text) > max_chars:
                    item.text = item.text[:max_chars].rstrip() + \
                        "\n[truncated by B3]"
                    item.truncated = True
                files.append(item)
    return ContextBundle(files=files, warnings=warnings)


def write_context_file(data_dir, name, text):
    if name not in DATA_FILES:
        raise ValueError(f"context file must be one of {DATA_FILES}")
    reason = scan_injection(text)
    if reason:
        raise ValueError(f"refusing to write {name}: {reason}")
    limit = DATA_LIMITS.get(name)
    if limit and len(str(text)) > limit:
        raise ValueError(f"{name} budget is {limit} chars; consolidate first")
    root = Path(data_dir)
    root.mkdir(parents=True, exist_ok=True)
    target = root / name
    fd, tmp = tempfile.mkstemp(dir=str(root), suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as handle:
            handle.write(str(text))
        os.replace(tmp, target)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise
    return target


_SENSITIVE = re.compile(r"(^|/)(\.env|credentials|.*\.pem|.*\.key|id_rsa.*|"
                        r"auth\.json|\.aws|\.ssh)(/|$)", re.I)
_REF = re.compile(r"@(file|folder|diff|staged|git(?::(\d+))?|url):?(\S*)")


def expand_context_refs(text, cwd=None, max_chars=20000):
    """Expand Hermes-style @file/@folder/@diff/@staged/@git:N references.

    Sensitive paths are refused; @url is left for the caller's web tool.
    Returns (expanded_text, warnings).
    """
    base = Path(cwd).expanduser() if cwd else Path.cwd()
    warnings = []

    def replace(match):
        kind, count, arg = match.group(1), match.group(2), match.group(3)
        if kind == "url":
            warnings.append("@url references need the web tool; left as-is")
            return match.group(0)
        if kind in ("diff", "staged"):
            args = ["git", "diff"] + (["--staged"] if kind == "staged" else [])
            try:
                out = subprocess.run(args, cwd=str(base), capture_output=True,
                                     text=True, timeout=15).stdout
            except (OSError, subprocess.SubprocessError) as exc:
                warnings.append(f"@{kind} failed: {exc}")
                return match.group(0)
            return f"\n```diff\n{out[:max_chars]}\n```\n"
        if kind.startswith("git"):
            try:
                out = subprocess.run(["git", "log", f"-{int(count or 1)}", "-p"],
                                     cwd=str(base), capture_output=True,
                                     text=True, timeout=15).stdout
            except (OSError, subprocess.SubprocessError) as exc:
                warnings.append(f"@git failed: {exc}")
                return match.group(0)
            return f"\n```diff\n{out[:max_chars]}\n```\n"
        if not arg or _SENSITIVE.search(arg):
            warnings.append(f"@{kind}:{arg} refused (sensitive or empty path)")
            return "[reference refused]"
        target = Path(arg).expanduser()
        if not target.is_absolute():
            target = base / target
        if not _inside(target, base):
            warnings.append(f"@{kind}:{arg} refused (outside workspace)")
            return "[reference refused]"
        if kind == "folder":
            if not target.is_dir():
                warnings.append(f"@folder:{arg} not found")
                return match.group(0)
            names = sorted(str(p.relative_to(target)) for p in target.rglob("*")
                           if p.is_file() and ".git" not in p.parts)[:500]
            return "\n```\n" + "\n".join(names) + "\n```\n"
        if not target.is_file():
            warnings.append(f"@file:{arg} not found")
            return match.group(0)
        try:
            content = target.read_text(encoding="utf-8", errors="replace")
        except OSError as exc:
            warnings.append(f"@file:{arg} unreadable: {exc}")
            return match.group(0)
        if len(content) > max_chars:
            content = content[:max_chars] + "\n[truncated by B3]"
        return f"\n```{target.suffix.lstrip('.')}\n{content}\n```\n"

    return _REF.sub(replace, str(text or "")), warnings
