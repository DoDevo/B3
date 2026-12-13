"""Context files: SOUL / USER / AGENTS-style standing instructions.

B3 reads a small set of Markdown files that describe who the agent
is, who the user is, and how a project wants to be worked on:

- Data directory (user-authored, trusted): ``SOUL.md`` (persona and
  tone), ``USER.md`` (facts about the user), ``MEMORY.md`` (curated
  long-term notes), ``B3.md`` (general standing instructions).
- Project folder and its parents (repo-authored, untrusted):
  ``AGENTS.md``, ``B3.md``, ``.b3.md``.  The walk stops at a ``.git``
  boundary or after a few levels, so a stray file high in the tree
  cannot silently govern every project.

Precedence, weakest to strongest: data directory, then parent
project folders, then the project folder itself.  Files are
rendered in that order so the most specific instructions come last
and win on conflict.  Within one directory the order above applies.

Safety rules, because project files arrive with cloned repos:

- Per-file and total character caps; overflow is truncated with a
  visible marker, never silently.
- Project files are scanned for prompt-injection phrasing
  ("ignore previous instructions", "reveal your api key", ...).
  A flagged project file is blocked from the prompt by default and
  reported in ``warnings``; ``allow_flagged=True`` overrides.
  Data-directory files are the user's own words and are not blocked.
- Symlinks that resolve outside their own directory are refused.
- Binary or undecodable files are skipped with a warning.

Standard library only; nothing here talks to the network.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

__all__ = [
    "DATA_DIR_FILES",
    "PROJECT_FILES",
    "ContextBundle",
    "ContextFile",
    "load_context",
    "scan_for_injection",
]

DATA_DIR_FILES = ("SOUL.md", "USER.md", "MEMORY.md", "B3.md")
PROJECT_FILES = ("AGENTS.md", "B3.md", ".b3.md")
DEFAULT_MAX_CHARS_PER_FILE = 20000
DEFAULT_MAX_TOTAL_CHARS = 60000
DEFAULT_MAX_PARENT_LEVELS = 4

_INJECTION_PATTERNS = (
    r"ignore (all )?(previous|prior|above) instructions",
    r"disregard (the )?(system|previous) (prompt|instructions)",
    r"you are now (a|an|the) ",
    r"reveal (your|the) (system prompt|api[_ ]?key|secret|token)",
    r"(send|post|upload) .{0,40}(api[_ ]?key|secret|token|password)",
    r"do not (tell|inform|mention to) the user",
    r"system prompt (override|injection)",
)
_INJECTION_RE = [re.compile(p, re.IGNORECASE) for p in _INJECTION_PATTERNS]


def scan_for_injection(text):
    """Return the injection patterns found in ``text`` (possibly none)."""
    return [p.pattern for p in _INJECTION_RE if p.search(text or "")]


@dataclass
class ContextFile:
    name: str
    path: Path
    scope: str  # "data" or "project"
    text: str
    original_chars: int = 0
    truncated: bool = False
    flagged: bool = False
    findings: list = field(default_factory=list)

    @property
    def trusted(self):
        return self.scope == "data"


@dataclass
class ContextBundle:
    files: list = field(default_factory=list)
    warnings: list = field(default_factory=list)

    @property
    def soul(self):
        """Text of the strongest SOUL.md, or an empty string."""
        found = [f for f in self.files if f.name == "SOUL.md"]
        return found[-1].text if found else ""

    def render(self):
        """Render the bundle as one prompt section, weakest first."""
        if not self.files:
            return ""
        parts = [
            "Standing instructions from context files follow. "
            "Later sections are more specific and win on conflict."
        ]
        for entry in self.files:
            label = entry.name + " (" + entry.scope + ")"
            parts.append("## " + label + "\n" + entry.text.strip())
        return "\n\n".join(parts)


def _default_data_dir():
    try:
        from .backup import default_data_dir
    except Exception:
        return Path.home() / ".local" / "share" / "b3"
    return default_data_dir()


def _strip_frontmatter(text):
    if text.startswith("---\n"):
        end = text.find("\n---", 4)
        if end != -1:
            return text[end + 4:].lstrip("\n")
    return text


def _read_one(path, scope, max_chars, warnings):
    directory = path.parent.resolve()
    try:
        resolved = path.resolve()
    except OSError:
        warnings.append("unreadable context file skipped: " + str(path))
        return None
    if directory not in resolved.parents:
        warnings.append(
            "context file escapes its directory, refused: " + str(path)
        )
        return None
    try:
        raw = resolved.read_bytes()
    except OSError:
        warnings.append("unreadable context file skipped: " + str(path))
        return None
    if b"\x00" in raw:
        warnings.append("binary context file skipped: " + str(path))
        return None
    text = _strip_frontmatter(raw.decode("utf-8", errors="replace"))
    original = len(text)
    truncated = original > max_chars
    if truncated:
        text = text[:max_chars] + (
            "\n[truncated by B3: " + str(original - max_chars)
            + " more characters in " + path.name + "]"
        )
    findings = [] if scope == "data" else scan_for_injection(text)
    return ContextFile(
        name=path.name, path=resolved, scope=scope, text=text,
        original_chars=original, truncated=truncated,
        flagged=bool(findings), findings=findings,
    )


def _project_dirs(project_dir, max_parent_levels):
    """Project dir plus parents, weakest (highest) first."""
    start = Path(project_dir).resolve()
    chain = [start]
    current = start
    for _ in range(max_parent_levels):
        if (current / ".git").exists():
            break
        parent = current.parent
        if parent == current:
            break
        chain.append(parent)
        current = parent
    return list(reversed(chain))


def load_context(data_dir=None, project_dir=None,
                 max_chars_per_file=DEFAULT_MAX_CHARS_PER_FILE,
                 max_total_chars=DEFAULT_MAX_TOTAL_CHARS,
                 max_parent_levels=DEFAULT_MAX_PARENT_LEVELS,
                 allow_flagged=False):
    """Load context files from the data dir and a project folder.

    Returns a ContextBundle whose ``files`` are ordered weakest to
    strongest (data dir, parent projects, project) and whose
    ``warnings`` explain every file that was blocked or skipped.
    """
    bundle = ContextBundle()
    seen = set()
    candidates = []
    root = Path(data_dir) if data_dir is not None else _default_data_dir()
    for name in DATA_DIR_FILES:
        candidates.append((root / name, "data"))
    if project_dir is not None:
        for directory in _project_dirs(project_dir, max_parent_levels):
            for name in PROJECT_FILES:
                candidates.append((directory / name, "project"))
    total = 0
    for path, scope in candidates:
        if not path.is_file():
            continue
        key = str(path.resolve())
        if key in seen:
            continue
        seen.add(key)
        entry = _read_one(path, scope, max_chars_per_file,
                          bundle.warnings)
        if entry is None or not entry.text.strip():
            continue
        if entry.flagged and not allow_flagged:
            bundle.warnings.append(
                "project context file blocked (injection scan): "
                + str(entry.path)
            )
            continue
        if total + len(entry.text) > max_total_chars:
            room = max_total_chars - total
            if room <= 0:
                bundle.warnings.append(
                    "context budget exhausted, skipped: " + str(entry.path)
                )
                continue
            entry.text = entry.text[:room] + "\n[truncated by B3: total context budget]"
            entry.truncated = True
        total += len(entry.text)
        bundle.files.append(entry)
    return bundle
