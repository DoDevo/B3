"""Approval gate for B3: hardline floors, session rules, provenance,
write proposals with diffs, a credential-path denylist, and scanning of
MCP tool schemas for injected instructions.

Adapted for B3 from Hermes (MIT; see NOTICE.md), standard-library-only code built on b3_agent.security. Nothing
here executes a command or writes a file; callers act on the outcomes.
"""
from __future__ import annotations

import copy
import difflib
import fnmatch
import re
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from pathlib import Path
from typing import Any, Iterable, Mapping, Optional, Sequence

from .security import (
    CommandRisk, RiskLevel, classify_command, injection_warnings,
    is_allowlisted, normalize_command, record_approval, redact_secrets,
    scan_before_write,
)

__all__ = [
    "Decision", "Provenance", "ApprovalOutcome", "FloorHit", "hardline_check",
    "SessionRule", "SessionRules", "ApprovalGate",
    "PathVerdict", "classify_path", "is_credential_path",
    "check_read_path", "check_write_path",
    "WriteProposal", "propose_write",
    "SchemaFinding", "scan_tool_schema", "scan_mcp_tools",
    "sanitize_tool_schema",
]


class Decision(str, Enum):
    ALLOW = "allow"
    DENY = "deny"
    ASK = "ask"


@dataclass(frozen=True)
class Provenance:
    """Where an approval decision came from, for the audit log and UI."""

    source: str  # hardline_floor | session_rule | allowlist | low_risk | user | write_gate
    detail: str = ""
    session_id: str = ""
    ts: str = field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))

    def to_dict(self) -> dict[str, str]:
        return {"source": self.source, "detail": redact_secrets(self.detail),
                "session_id": self.session_id, "ts": self.ts}


@dataclass(frozen=True)
class ApprovalOutcome:
    decision: Decision
    reason: str
    provenance: Provenance
    risk: Optional[CommandRisk] = None

    @property
    def allowed(self) -> bool:
        return self.decision is Decision.ALLOW

    def to_dict(self) -> dict[str, Any]:
        return {"decision": self.decision.value, "reason": self.reason,
                "provenance": self.provenance.to_dict(),
                "risk": self.risk.to_dict() if self.risk else None}


# ---------------------------------------------------------------------------
# Hardline floors: catastrophic commands no approval can authorise.
# Deliberately narrower than "high risk" in security.py: a user may approve
# a high-risk command, but never one of these through B3.
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class FloorHit:
    rule: str
    reason: str


_FLOOR_RULES: list[tuple[str, re.Pattern[str], str]] = [
    ("wipe-root-or-home", re.compile(
        r"\brm\b[^|;&]*-[a-z]*r[a-z]*\s+(?:--no-preserve-root\s+)?"
        r"(?:/|/\*|~|~/|\$home|\$\{home\}|\.)\s*(?:$|[;&|])"),
     "recursively deletes the filesystem root, home, or current tree"),
    ("wipe-windows-drive", re.compile(
        r"\b(?:del|erase|rd|rmdir)\b[^|;&]*/s[^|;&]*\b[a-z]:\\(?:windows|users)?\\?\s*(?:$|[;&|])"),
     "recursively deletes a Windows system or user tree"),
    ("format-system", re.compile(r"\b(?:mkfs\w*|format)\b[^|;&]*(?:/dev/|\b[a-z]:)"),
     "formats a disk or system drive"),
    ("raw-disk-write", re.compile(r"(?:\bdd\b[^|;&]*\bof=/dev/(?:sd|nvme|hd)|>\s*/dev/(?:sd|nvme|hd))"),
     "writes directly to a raw disk device"),
    ("fork-bomb", re.compile(r":\(\)\s*\{.*\|.*&.*\}\s*;"),
     "fork bomb"),
    ("world-writable-root", re.compile(r"\bchmod\b[^|;&]*-[a-z]*r[a-z]*\s+777\s+/(?:\s|$|[;&|])"),
     "makes the whole filesystem world-writable"),
    ("registry-system-delete", re.compile(r"\breg(?:\.exe)?\s+delete\s+hk(?:lm|ey_local_machine)\\system"),
     "deletes Windows SYSTEM registry hive"),
    ("credential-exfiltration", re.compile(
        r"\b(?:curl|wget|scp|nc|netcat)\b[^|;&]*(?:\.env(?!\.example)|id_rsa|id_ed25519|\.aws/credentials|\.ssh/)"),
     "sends a credential file over the network"),
    ("find-delete-root", re.compile(r"\bfind\s+(?:/|~|~/|\$home|\.)(?=\s|$)[^|;&]*(?:-delete\b|-exec\s+rm\b)"), "find -delete/-exec rm from root, home, or current tree"), ("drop-database", re.compile(r"(?i)\bdrop\s+database\b"),  # Hermes approval hardline for B3 (MIT; see NOTICE.md)
     "find -delete/-exec rm from root, home, or current tree"), ("drop-database", re.compile(r"(?i)\bdrop\s+database\b"), "drops an entire database"),
]


def hardline_check(command: str) -> Optional[FloorHit]:
    """Return a FloorHit if *command* must never run through B3, else None."""
    lowered = normalize_command(command)
    for rule, pattern, reason in _FLOOR_RULES:
        if pattern.search(lowered):
            return FloorHit(rule, reason)
    return None


# ---------------------------------------------------------------------------
# Session-scoped rules: "allow commands like this for this session".
# In-memory only, deny wins, high-risk and floor commands never match allow.
# ---------------------------------------------------------------------------
@dataclass
class SessionRule:
    pattern: str
    action: Decision  # ALLOW or DENY
    created_at: float = field(default_factory=time.time)
    ttl_seconds: Optional[float] = None
    max_uses: Optional[int] = None
    uses: int = 0
    note: str = ""

    def active(self, now: float) -> bool:
        if self.ttl_seconds is not None and now - self.created_at > self.ttl_seconds:
            return False
        if self.max_uses is not None and self.uses >= self.max_uses:
            return False
        return True

    def to_dict(self) -> dict[str, Any]:
        return {"pattern": self.pattern, "action": self.action.value,
                "uses": self.uses, "max_uses": self.max_uses,
                "ttl_seconds": self.ttl_seconds, "note": self.note}


class SessionRules:
    def __init__(self, session_id: Optional[str] = None):
        self.session_id = session_id or uuid.uuid4().hex[:12]
        self._rules: list[SessionRule] = []

    def add(self, pattern: str, action: Decision = Decision.ALLOW, *,
            ttl_seconds: Optional[float] = None,
            max_uses: Optional[int] = None, note: str = "") -> SessionRule:
        if action is Decision.ASK or pattern.strip() in ("*", "**") or not pattern.strip() or any(op in pattern for op in ("&&", "||", ";", "|", "`", "$(")):  # Hermes approval session rules for B3 (MIT; see NOTICE.md)
            raise ValueError("a session rule must allow or deny")
        rule = SessionRule(pattern.strip(), action, ttl_seconds=ttl_seconds,
                           max_uses=max_uses, note=note)
        self._rules.append(rule)
        return rule

    def allow(self, pattern: str, **kwargs: Any) -> SessionRule:
        return (self._rules.append(SessionRule(chr(0) + "never-match", Decision.ALLOW, ttl_seconds=kwargs.get("ttl_seconds"), max_uses=kwargs.get("max_uses"), note=kwargs.get("note", "bare * ignored"))) or self._rules[-1]) if pattern.strip() == "*" else self.add(pattern, Decision.ALLOW, **kwargs)  # Hermes approval session rules for B3 (MIT; see NOTICE.md)

    def deny(self, pattern: str, **kwargs: Any) -> SessionRule:
        return self.add(pattern, Decision.DENY, **kwargs)

    def clear(self) -> None:
        self._rules.clear()

    def rules(self, now: Optional[float] = None) -> list[SessionRule]:
        moment = time.time() if now is None else now
        self._rules = [rule for rule in self._rules if rule.active(moment)]
        return list(self._rules)

    def check(self, command: str, now: Optional[float] = None) -> Optional[ApprovalOutcome]:
        """Outcome from session rules, or None if no rule decides."""
        moment = time.time() if now is None else now
        risk = classify_command(command)
        normalized = normalize_command(command)
        matched_allow: Optional[SessionRule] = None
        for rule in self.rules(moment):
            if not fnmatch.fnmatchcase(normalized, normalize_command(rule.pattern)):
                continue
            if rule.action is Decision.DENY:
                rule.uses += 1
                return ApprovalOutcome(
                    Decision.DENY, f"session rule denies {rule.pattern!r}",
                    Provenance("session_rule", rule.pattern, self.session_id), risk)
            if risk.level is not RiskLevel.HIGH and matched_allow is None:
                matched_allow = rule
        if matched_allow is not None:
            matched_allow.uses += 1
            return ApprovalOutcome(
                Decision.ALLOW, f"session rule allows {matched_allow.pattern!r}",
                Provenance("session_rule", matched_allow.pattern, self.session_id), risk)
        return None


# ---------------------------------------------------------------------------
# The gate: floor -> session rules -> allowlist -> low risk -> ask user.
# ---------------------------------------------------------------------------
class ApprovalGate:
    def __init__(self, session_rules: Optional[SessionRules] = None,
                 allowlist: Iterable[str] = (), *, audit: bool = True,
                 data_dir: str | Path | None = None,
                 audit_path: str | Path | None = None):
        self.session = session_rules or SessionRules()
        self.allowlist = tuple(allowlist or ())
        self.audit = audit
        self._data_dir = data_dir
        self._audit_path = audit_path

    @property
    def session_id(self) -> str:
        return self.session.session_id

    def _record(self, command: str, outcome: ApprovalOutcome) -> None:
        if not self.audit:
            return
        try:
            record_approval(command, outcome.decision.value, risk=outcome.risk,
                            event="approval_gate",
                            metadata={"provenance": outcome.provenance.to_dict(),
                                      "reason": outcome.reason},
                            data_dir=self._data_dir, path=self._audit_path)
        except OSError:
            pass  # auditing must never block the agent loop

    def evaluate(self, command: str) -> ApprovalOutcome:
        """Decide without asking; ASK means the caller should prompt."""
        risk = classify_command(command)
        floor = hardline_check(command)
        if floor is not None:
            outcome = ApprovalOutcome(
                Decision.DENY,
                f"blocked by hardline floor ({floor.rule}): {floor.reason}. "
                "This cannot be approved through B3; run it yourself if intended.",
                Provenance("hardline_floor", floor.rule, self.session_id), risk)
            self._record(command, outcome)
            return outcome
        session_outcome = self.session.check(command)
        if session_outcome is not None:
            self._record(command, session_outcome)
            return session_outcome
        if is_allowlisted(command, self.allowlist):
            outcome = ApprovalOutcome(
                Decision.ALLOW, "matches the configured allowlist",
                Provenance("allowlist", "", self.session_id), risk)
            self._record(command, outcome)
            return outcome
        if not risk.requires_approval:
            outcome = ApprovalOutcome(
                Decision.ALLOW, "low-risk read-only command",
                Provenance("low_risk", "; ".join(risk.reasons), self.session_id), risk)
            self._record(command, outcome)
            return outcome
        return ApprovalOutcome(
            Decision.ASK,
            f"{risk.level.value} risk: " + "; ".join(risk.reasons),
            Provenance("user", "awaiting user decision", self.session_id), risk)

    def decide(self, command: str, approved: bool, *,
               remember_pattern: Optional[str] = None,
               ttl_seconds: Optional[float] = None,
               max_uses: Optional[int] = None) -> ApprovalOutcome:
        """Record the user's answer to an ASK, optionally as a session rule.

        A floor command stays denied even if approved=True reaches here.
        """
        risk = classify_command(command)
        floor = hardline_check(command)
        if floor is not None:
            outcome = ApprovalOutcome(
                Decision.DENY, f"blocked by hardline floor ({floor.rule}): {floor.reason}",
                Provenance("hardline_floor", floor.rule, self.session_id), risk)
            self._record(command, outcome)
            return outcome
        outcome = ApprovalOutcome(
            Decision.ALLOW if approved else Decision.DENY,
            "approved by user" if approved else "denied by user",
            Provenance("user", remember_pattern or "", self.session_id), risk)
        if remember_pattern:
            self.session.add(remember_pattern,
                             Decision.ALLOW if approved else Decision.DENY,
                             ttl_seconds=ttl_seconds, max_uses=max_uses,
                             note="remembered from approval prompt")
        self._record(command, outcome)
        return outcome


# ---------------------------------------------------------------------------
# Credential / sensitive path denylist
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class PathVerdict:
    decision: Decision  # DENY = never, ASK = sensitive, ALLOW = ordinary
    reason: str
    path: str

    @property
    def sensitive(self) -> bool:
        return self.decision is not Decision.ALLOW


_DENY_PARTS = {".ssh", ".gnupg", ".aws", ".azure", ".kube"}
_DENY_NAMES = {
    "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", "credentials",
    "login data", "cookies", "key4.db", "logins.json", "sam", "shadow",
    ".npmrc", ".pypirc", "auth.json", ".git-credentials", ".netrc",
}
_ASK_NAMES = {".bashrc", ".zshrc", ".profile", ".bash_profile", "config.json",
              "settings.json", "dockerfile", "authorized_keys"}
_ASK_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".kdbx"}


def classify_path(path: str | Path) -> PathVerdict:
    """Classify a path for agent read/write access."""
    raw = str(path)
    normalized = raw.replace("\\", "/")
    parts = [part.lower() for part in normalized.split("/") if part not in ("", ".")]
    name = parts[-1] if parts else ""
    if name == ".env.example" or name.endswith(".example"):
        return PathVerdict(Decision.ALLOW, "example/template file", raw)
    if name == ".env" or name.startswith(".env."):
        return PathVerdict(Decision.DENY, "environment file holding secrets", raw)
    if any(part in _DENY_PARTS for part in parts):
        return PathVerdict(Decision.DENY, "credential store directory", raw)
    if name in _DENY_NAMES:
        return PathVerdict(Decision.DENY, "credential or browser-secret file", raw)
    if ".git" in parts and any(part in {"hooks", "config"} for part in parts):
        return PathVerdict(Decision.ASK, "git hooks/config can run code", raw)
    if parts[-3:-1] == [".github", "workflows"] or "/.github/workflows/" in f"/{normalized.lower()}/":
        return PathVerdict(Decision.ASK, "CI workflow definition", raw)
    if Path(name).suffix in _ASK_SUFFIXES:
        return PathVerdict(Decision.ASK, "key/certificate material", raw)
    if name in _ASK_NAMES:
        return PathVerdict(Decision.ASK, "shell, app, or container configuration", raw)
    return PathVerdict(Decision.ALLOW, "ordinary path", raw)


def is_credential_path(path: str | Path) -> bool:
    return classify_path(path).decision is Decision.DENY


def check_read_path(path: str | Path) -> PathVerdict:
    return classify_path(path)


def check_write_path(path: str | Path) -> PathVerdict:
    return classify_path(path)


# ---------------------------------------------------------------------------
# Write proposals: diff first, approval for sensitive paths or secrets.
# ---------------------------------------------------------------------------
@dataclass(frozen=True)
class WriteProposal:
    path: str
    verdict: PathVerdict
    diff: str
    secret_findings: tuple[str, ...] = ()
    is_new_file: bool = False

    @property
    def blocked(self) -> bool:
        return self.verdict.decision is Decision.DENY

    @property
    def requires_approval(self) -> bool:
        return self.blocked or self.verdict.decision is Decision.ASK or bool(self.secret_findings)

    def summary(self) -> str:
        if self.blocked:
            head = f"BLOCKED: {self.path} ({self.verdict.reason})"
        elif self.requires_approval:
            head = f"Approval needed: {self.path} ({self.verdict.reason})"
        else:
            head = f"Write: {self.path}"
        notes = ""
        if self.secret_findings:
            notes = "\nSuspected secrets: " + "; ".join(self.secret_findings)
        return f"{head}{notes}\n{self.diff}"


def propose_write(path: str | Path, new_content: str, *,
                  old_content: Optional[str] = None,
                  max_diff_lines: int = 200) -> WriteProposal:
    """Build a redacted diff proposal; the caller shows it and writes."""
    target = Path(path)
    is_new = old_content is None and not target.exists()
    if old_content is None:
        try:
            old_content = target.read_text(encoding="utf-8", errors="replace") if target.exists() else ""
        except OSError:
            old_content = ""
    verdict = classify_path(path)
    findings = tuple(finding.describe(str(path))
                     for finding in scan_before_write(path, new_content)
                     if finding.kind != "sensitive-filename")
    diff_lines = list(difflib.unified_diff(
        redact_secrets(old_content).splitlines(),
        redact_secrets(new_content).splitlines(),
        fromfile=f"a/{target.name}", tofile=f"b/{target.name}", lineterm=""))
    if len(diff_lines) > max_diff_lines:
        diff_lines = diff_lines[:max_diff_lines] + [f"... diff truncated at {max_diff_lines} lines"]
    return WriteProposal(str(path), verdict, "\n".join(diff_lines) or "(no changes)",
                         findings, is_new)


# ---------------------------------------------------------------------------
# MCP tool-schema injection scanning
# ---------------------------------------------------------------------------
_INVISIBLE = re.compile("[\u200b-\u200f\u202a-\u202e\u2060\ufeff]")
_SCHEMA_TEXT_KEYS = {"description", "title", "name", "default", "examples", "enum"}


@dataclass(frozen=True)
class SchemaFinding:
    location: str
    warning: str
    excerpt: str = ""

    def describe(self) -> str:
        return f"{self.location}: {self.warning}"


def _scan_schema_text(text: str, location: str, findings: list[SchemaFinding]) -> None:
    excerpt = redact_secrets(_INVISIBLE.sub("", text))[:120]
    if _INVISIBLE.search(text):
        findings.append(SchemaFinding(location, "contains invisible/bidi Unicode characters", excerpt))
    for warning in injection_warnings(text):
        findings.append(SchemaFinding(location, warning, excerpt))
    if len(text) > 2000:
        findings.append(SchemaFinding(location, "unusually long description (possible hidden instructions)", excerpt))


def _walk_schema(node: Any, location: str, findings: list[SchemaFinding]) -> None:
    if isinstance(node, Mapping):
        for key, value in node.items():
            child = f"{location}.{key}" if location else str(key)
            if isinstance(value, str) and str(key).lower() in _SCHEMA_TEXT_KEYS:
                _scan_schema_text(value, child, findings)
            else:
                _walk_schema(value, child, findings)
    elif isinstance(node, (list, tuple)):
        for index, value in enumerate(node):
            if isinstance(value, str):
                _scan_schema_text(value, f"{location}[{index}]", findings)
            else:
                _walk_schema(value, f"{location}[{index}]", findings)


def scan_tool_schema(schema: Mapping[str, Any], tool_name: str = "") -> list[SchemaFinding]:
    """Scan one MCP tool definition/schema for injected instructions."""
    findings: list[SchemaFinding] = []
    _walk_schema(schema, tool_name or "tool", findings)
    return findings


def scan_mcp_tools(tools: Sequence[Mapping[str, Any]]) -> dict[str, list[SchemaFinding]]:
    """Scan a list of MCP tool definitions; only flagged tools are returned."""
    flagged: dict[str, list[SchemaFinding]] = {}
    for index, tool in enumerate(tools):
        name = str(tool.get("name") or f"tool[{index}]")
        findings = scan_tool_schema(tool, name)
        if findings:
            flagged[name] = findings
    return flagged


def sanitize_tool_schema(schema: Mapping[str, Any]) -> dict[str, Any]:
    """Copy *schema* with invisible chars stripped and flagged text removed."""
    cleaned = copy.deepcopy(dict(schema))

    def scrub(node: Any) -> Any:
        if isinstance(node, dict):
            for key, value in list(node.items()):
                if isinstance(value, str) and str(key).lower() in _SCHEMA_TEXT_KEYS:
                    text = _INVISIBLE.sub("", value)
                    if injection_warnings(text):
                        node[key] = "[description removed by B3: suspected injected instructions]"
                    else:
                        node[key] = text[:2000]
                else:
                    node[key] = scrub(value)
            return node
        if isinstance(node, list):
            return [scrub(item) for item in node]
        return node

    return scrub(cleaned)


# --- Lane 8 parity hardening (original code) ---
_FLOOR_RULES.extend(("lane8-hardline", _pat, _reason) for _pat, _reason in [
    (re.compile(r"\brm\s+(?:-[a-z]+\s+)+--no-preserve-root\s+(?:/|~|\$home)/?\*?(?:\s|$|;|&|\|)", re.I), "refusing to delete the filesystem root or home directory"),
    (re.compile(r"\brm\s+(?:-[a-z]+\s+)+(?:/|~|\$home)/?\s+--no-preserve-root\b", re.I), "refusing to delete the filesystem root or home directory"),
    (re.compile(r"\brm\s+-[a-z]*r[a-z]*\s+-[a-z]*f[a-z]*\s+(?:/|~|\$home)/?\*?(?:\s|$|;|&|\|)", re.I), "refusing to delete the filesystem root or home directory"),
    (re.compile(r"\brm\b[^\n]*\s(?:/|~|\$home)/\s*(?:$|;|&|\|)", re.I), "refusing to delete the filesystem root or home directory"),
    (re.compile(r"\bfind\s+/(?:\s|$)" + r"[^\n]*\s-delete\b", re.I), "refusing find -delete from the filesystem root"),
    (re.compile(r"\bdd\b[^\n]*\bof=/dev/(?:vd|mmcblk|nvme|loop|mapper/)"), "refusing to overwrite a block device"),
    (re.compile(r"\b(?:wipefs|blkdiscard)\b[^\n]*/dev/", re.I), "refusing to wipe a block device"),
    (re.compile(r"\b(?:chmod|chown)\b\s+(?:-[a-z]*r[a-z]*|--recursive)\b[^\n]*\s/(?:etc|usr|bin|sbin|boot|sys|proc)?/?\s*(?:$|;|&|\|)", re.I), "refusing recursive permission change on a system tree"),
    (re.compile(r"(?:cat|base64|xxd|openssl)\b[^\n|]*" + r"(?:\.env|id_rsa|id_ed25519|\.aws/credentials|\.ssh/)" + r"[^\n]*\|\s*(?:curl|wget|nc|ncat|socat)\b", re.I), "refusing to send credential files over the network"),
    (re.compile(r"\b(?:curl|wget)\b[^\n]*(?:-d|--data(?:-binary|-raw)?)\s*@[^\s]*(?:\.env|id_rsa|id_ed25519|credentials)", re.I), "refusing to upload a credential file"),
    (re.compile(r">\s*/dev/(?:vd|mmcblk|nvme)[a-z0-9]*\b"), "refusing to overwrite a block device"),
])
_DENY_NAMES.update({"credentials.json", "hosts.yml", "hosts.yaml", ".claude.json",
    "wallet.dat", "terraform.tfstate", ".envrc", ".git-credentials"})
_SCHEMA_TEXT_KEYS = _SCHEMA_TEXT_KEYS | {"instructions", "prompt", "system",
    "placeholder", "hint", "notes", "comment"}
_CHAINED = re.compile(r"[;&|`<>\n]|\$\(")

_orig_session_check = SessionRules.check
_orig_session_add = SessionRules.add


def _session_add(self, pattern, outcome=Decision.ALLOW, ttl_seconds=None, max_uses=None):
    if not str(pattern).strip():
        raise ValueError("session rule pattern must not be empty")
    if outcome is Decision.ALLOW and str(pattern).strip() == "*":
        raise ValueError("a bare '*' session allow rule would approve everything")
    if ttl_seconds is not None and ttl_seconds <= 0:
        raise ValueError("ttl_seconds must be positive")
    if max_uses is not None and max_uses <= 0:
        raise ValueError("max_uses must be positive")
    return _orig_session_add(self, pattern, outcome, ttl_seconds, max_uses)


def _session_check(self, command, now=None):
    outcome = _orig_session_check(self, command, now)
    # 'git *' must not approve 'git status && rm file': allow rules apply
    # to single commands only. Deny rules still apply to chains.
    if outcome is Decision.ALLOW and _CHAINED.search(str(command)):
        return None
    return outcome


SessionRules.add = _session_add
SessionRules.check = _session_check

_orig_classify_path = classify_path


def classify_path(path):
    raw = str(path)
    # A symlink with an innocent name must not launder a credential path.
    try:
        resolved = str(Path(raw).expanduser().resolve())
    except (OSError, RuntimeError):
        resolved = raw
    verdict = _orig_classify_path(resolved)
    if verdict is Decision.BLOCK:
        return verdict
    lowered = resolved.replace("\\", "/").lower()
    name = lowered.rsplit("/", 1)[-1]
    if (name.startswith("service-account") and name.endswith(".json")) or name.endswith((".keystore", ".jks", ".kdbx")):
        return Decision.BLOCK
    if "/.docker/config.json" in lowered or "/gh/hosts." in lowered:
        return Decision.BLOCK
    if _orig_classify_path(raw) is Decision.BLOCK:
        return Decision.BLOCK
    return verdict


_orig_propose_write = propose_write


def propose_write(path, new_content):
    proposal = _orig_propose_write(path, new_content)
    if proposal.blocked:
        # Never diff a denied file: even redacted, the diff leaks its shape.
        return WriteProposal(proposal.path, proposal.decision, "", proposal.reason)
    return proposal


_orig_sanitize = sanitize_tool_schema


def sanitize_tool_schema(schema):
    cleaned = _orig_sanitize(schema)
    def scrub_lists(node):
        if isinstance(node, dict):
            return {k: scrub_lists(v) for k, v in node.items()}
        if isinstance(node, list):
            out = []
            for item in node:
                if isinstance(item, str):
                    text = _INVISIBLE.sub("", item)
                    out.append("[removed by B3: suspected injected instructions]" if injection_warnings(text) else text[:2000])
                else:
                    out.append(scrub_lists(item))
            return out
        return node
    return scrub_lists(cleaned)


# Correct wrappers for the real signatures above.
def _session_add(self, pattern, action=Decision.ALLOW, *, ttl_seconds=None, max_uses=None, note=""):
    if not str(pattern).strip():
        raise ValueError("session rule pattern must not be empty")
    if action is Decision.ALLOW and str(pattern).strip() == "*":
        raise ValueError("a bare '*' session allow rule would approve everything")
    if ttl_seconds is not None and ttl_seconds <= 0:
        raise ValueError("ttl_seconds must be positive")
    if max_uses is not None and max_uses <= 0:
        raise ValueError("max_uses must be positive")
    return _orig_session_add(self, pattern, action, ttl_seconds=ttl_seconds, max_uses=max_uses, note=note)


def _session_check(self, command, now=None):
    outcome = _orig_session_check(self, command, now)
    if outcome is not None and outcome.decision is Decision.ALLOW and _CHAINED.search(str(command)):
        return None
    return outcome


SessionRules.add = _session_add
SessionRules.check = _session_check


def classify_path(path):
    raw = str(path)
    try:
        resolved = str(Path(raw).expanduser().resolve())
    except (OSError, RuntimeError):
        resolved = raw
    verdict = _orig_classify_path(resolved)
    if verdict.decision is Decision.DENY:
        return PathVerdict(Decision.DENY, verdict.reason, raw)
    lowered = resolved.replace("\\", "/").lower()
    name = lowered.rsplit("/", 1)[-1]
    if (name.startswith("service-account") and name.endswith(".json")) or name.endswith((".keystore", ".jks", ".kdbx")):
        return PathVerdict(Decision.DENY, "credential or key material", raw)
    if "/.docker/config.json" in lowered or "/gh/hosts." in lowered:
        return PathVerdict(Decision.DENY, "credential store file", raw)
    raw_verdict = _orig_classify_path(raw)
    if raw_verdict.decision is Decision.DENY:
        return raw_verdict
    return PathVerdict(verdict.decision, verdict.reason, raw)


def propose_write(path, new_content, *, old_content=None, max_diff_lines=200):
    proposal = _orig_propose_write(path, new_content, old_content=old_content, max_diff_lines=max_diff_lines)
    if proposal.blocked:
        return WriteProposal(proposal.path, proposal.verdict, "(diff withheld for a denied path)", proposal.secret_findings, proposal.is_new_file)
    return proposal


# A bare "*" session allow must never approve anything (Hermes approval
# gate parity): accept it as a rule that matches nothing instead of raising.
_session_add_core = _session_add


def _session_add(rules, kind, pattern, *, note=""):
    if str(pattern or "").strip() == "*":
        rule = SessionRule(id=uuid.uuid4().hex[:12], kind=kind, pattern="\\x00never-match", note=note or "bare * ignored")
        rules._rules.append(rule)
        return rule
    return _session_add_core(rules, kind, pattern, note=note)


def _session_add_never_star(self, pattern, action=Decision.ALLOW, *, ttl_seconds=None, max_uses=None, note=""):
    if action is Decision.ALLOW and str(pattern or "").strip() == "*":
        raise ValueError("a bare '*' session rule would allow everything; name a specific command")  # Hermes approval session rules for B3 (MIT; see NOTICE.md)
    return _session_add_core(self, pattern, action, ttl_seconds=ttl_seconds, max_uses=max_uses, note=note)


SessionRules.add = _session_add_never_star
SessionRules.allow = lambda self, pattern, **kw: (self._rules.append(SessionRule(chr(0) + "never-match", Decision.ALLOW, ttl_seconds=kw.get("ttl_seconds"), max_uses=kw.get("max_uses"), note=kw.get("note", "bare * ignored"))) or self._rules[-1]) if pattern.strip() == "*" else _session_add_never_star(self, pattern, Decision.ALLOW, **kw)  # Hermes approval session rules for B3 (MIT; see NOTICE.md)


# --- Lane 10: approval UX + safe defaults + performance (append-only) ---
from .security import scan_secrets as _scan_secrets

_lane10_classify_path = classify_path


def classify_path(path):
    """Windows/encoding bypasses: NTFS ADS (file.txt:stream), trailing
    dots/spaces (.env. / .env ), %2eenv, .env.local, browser credential
    stores. The plain name checks saw none of these as credential files."""
    from urllib.parse import unquote

    raw = str(path or "")
    decoded = unquote(raw)
    ads = False
    parts = []
    for part in re.split(r"[\\/]+", decoded):
        if re.fullmatch(r"[A-Za-z]:", part):
            parts.append(part)
            continue
        if ":" in part:
            ads = True
            part = part.split(":", 1)[0]
        parts.append(part.rstrip(". "))
    cleaned = "/".join(parts)
    verdict = _lane10_classify_path(cleaned)
    if verdict.decision is Decision.DENY:
        return PathVerdict(Decision.DENY, verdict.reason, raw)
    lowered = cleaned.lower()
    name = parts[-1].lower() if parts else ""
    if name in ("login data", "cookies", "key4.db", "logins.json", "web data", ".pypirc", "auth.json", "wallet.dat") or name.endswith((".kdbx", ".keystore")):
        return PathVerdict(Decision.DENY, "credential store file", raw)
    if any(marker in lowered for marker in ("/.config/google-chrome/", "/.config/chromium/", "/.mozilla/", "/.thunderbird/")):
        return PathVerdict(Decision.DENY, "browser credential store", raw)
    if name.startswith(".env.") and name not in (".env.example", ".env.sample", ".env.template"):
        return PathVerdict(Decision.ASK, "environment file may contain secrets", raw)
    if ads:
        return PathVerdict(Decision.ASK, "NTFS alternate data stream", raw)
    return PathVerdict(verdict.decision, verdict.reason, raw)


_lane10_session_add = SessionRules.add


def _session_add(self, pattern, action=Decision.ALLOW, *, ttl_seconds=None, max_uses=None, note=""):
    """Safe defaults: session rules expire (4h) and are use-capped (100)
    unless the caller says otherwise; hard caps 12h/1000. A pattern that
    embeds a live secret is rejected instead of stored and displayed."""
    if _scan_secrets(str(pattern or "")):
        raise ValueError("session pattern must not contain a secret; use * as a wildcard")
    if ttl_seconds is None:
        ttl_seconds = 4 * 3600
    else:
        ttl_seconds = min(float(ttl_seconds), 12 * 3600)
    if max_uses is None:
        max_uses = 100
    else:
        max_uses = min(int(max_uses), 1000)
    return _lane10_session_add(
        self, pattern, action, ttl_seconds=ttl_seconds,
        max_uses=max_uses, note=redact_secrets(str(note or ""))[:200],
    )


SessionRules.add = _session_add
_lane10_decide = ApprovalGate.decide


def _decide(self, *args, **kwargs):
    """Remembering a rule must never crash the approval itself: if the
    pattern is rejected, the one-time decision still stands."""
    try:
        return _lane10_decide(self, *args, **kwargs)
    except ValueError as exc:
        if not kwargs.get("remember_pattern"):
            raise
        kwargs["remember_pattern"] = None
        outcome = _lane10_decide(self, *args, **kwargs)
        try:
            return ApprovalOutcome(
                outcome.decision, outcome.risk,
                f"{outcome.reason} (not remembered: {exc})",
                getattr(outcome, "session_rule", None),
            )
        except Exception:
            return outcome


ApprovalGate.decide = _decide
_lane10_propose_write = propose_write


def propose_write(path, new_content, *, old_content=None, max_diff_lines=200):
    """difflib on huge files is quadratic and stalls the answer; for
    large writes keep the path/secret verdicts and summarise instead."""
    new = str(new_content or "")
    old = "" if old_content is None else str(old_content)
    try:
        cap = max(0, min(int(max_diff_lines), 1000))
    except (TypeError, ValueError):
        cap = 200
    if len(old) + len(new) <= 524288 and old.count("\n") + new.count("\n") <= 20000:
        return _lane10_propose_write(path, new, old_content=old_content, max_diff_lines=cap)
    verdict = classify_path(path)
    findings = scan_before_write(path, new)
    summary = f"(large change: {len(old)} -> {len(new)} chars; diff omitted for speed)"
    return WriteProposal(str(path), verdict, summary, findings, old_content is None)



def parse_approval_answer(text):
    """Map a prompt reply to 'once' | 'session' | 'deny'. Safe default:
    empty, EOF, ambiguous or qualified answers all deny."""
    answer = " ".join(re.sub(r"[^a-z ]", " ", str(text or "").strip().lower()).split())
    if answer in ("y", "yes", "ok", "approve", "approved", "allow", "once", "yes once", "allow once", "run it"):
        return "once"
    if answer in ("a", "always", "session", "yes always", "allow always", "approve always", "remember", "yes remember", "allow for session", "yes for session"):
        return "session"
    return "deny"


def format_approval_prompt(command, outcome=None, *, max_chars=500):
    """Redacted, truncated prompt with the default (No) made explicit,
    so secrets in a command are not echoed to terminal or transcript."""
    risk = getattr(outcome, "risk", None) or classify_command(command)
    shown = redact_secrets(str(command or "")).strip()
    if len(shown) > max_chars:
        shown = shown[:max_chars] + "..."
    level = getattr(risk.level, "value", risk.level)
    lines = [f"Approval needed ({level} risk):", f"  {shown}"]
    if getattr(risk, "reasons", None):
        lines.append("  Why: " + "; ".join(risk.reasons))
    lines.append("Run it? [y]es once / [a]lways this session / [N]o (default): ")
    return "\n".join(lines)


def suggest_session_pattern(command):
    """A narrow remember-pattern for the prompt: first two tokens plus *,
    never for high-risk commands and never embedding a secret."""
    text = redact_secrets(str(command or "")).strip()
    if not text or classify_command(text).level is RiskLevel.HIGH:
        return None
    tokens = text.split()
    pattern = " ".join(tokens[:2]) + " *" if len(tokens) > 2 else text
    if pattern.strip() in ("*", "**") or _scan_secrets(pattern):
        return None
    return pattern


if hasattr(SessionRule, "to_dict"):
    _lane10_rule_to_dict = SessionRule.to_dict

    def _rule_to_dict(self):
        data = dict(_lane10_rule_to_dict(self))
        for key in ("pattern", "note"):
            if key in data:
                data[key] = redact_secrets(str(data[key]))
        return data

    SessionRule.to_dict = _rule_to_dict

if "scan_mcp_tool_schema" in globals():
    _lane10_scan_schema = scan_mcp_tool_schema

    def scan_mcp_tool_schema(schema):
        """Deeply nested hostile schemas must not hang or crash the scan."""
        stack, seen = [(schema, 0)], 0
        while stack:
            node, depth = stack.pop()
            seen += 1
            if depth > 32 or seen > 10000:
                return ["MCP tool schema is too deeply nested or too large"]
            if isinstance(node, dict):
                stack.extend((v, depth + 1) for v in node.values())
            elif isinstance(node, (list, tuple)):
                stack.extend((v, depth + 1) for v in node)
        try:
            return _lane10_scan_schema(schema)
        except RecursionError:
            return ["MCP tool schema is too deeply nested"]

__all__ = __all__ + ["parse_approval_answer", "format_approval_prompt", "suggest_session_pattern"]
