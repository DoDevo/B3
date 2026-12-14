"""Cron-style scheduled tasks for B3 (original implementation).

Jobs live as JSON in B3's per-platform data directory, so they survive
upgrades and are shared by every B3 entry point.  There is no daemon:
B3 checks what is due when it opens (``check_due_on_open``), and an
external timer (system cron, Windows Task Scheduler, Termux cron) may
invoke the same run-due path headlessly.

Schedule syntax
---------------
* Five-field cron: ``minute hour day-of-month month day-of-week``
  supporting ``*``, lists, ranges, steps (``*/15``, ``9-17/2``, ``2/3``)
  and JAN-DEC / SUN-SAT names.  Sunday is 0 or 7.  When both day fields
  are restricted, a day matches if either field matches (standard cron).
* Aliases: ``@hourly``, ``@daily``, ``@midnight``, ``@weekly``,
  ``@monthly``, ``@yearly``.
* Intervals: ``every 30m``, ``every 2 hours``, ``every 1d``, ``every 90s``.
* Daily: ``daily 09:00`` or ``daily at 9:30``.
* One-shot: ``in 45m`` or ``at 2026-12-14 09:00``.

A job is either a prompt (handed to a caller-supplied runner, normally
the agent) or a command (an argv list, executed without a shell).
Command approval modes:

* ``auto`` (default): read-only allowlisted commands run unattended;
  anything else needs an approval callback at run time.
* ``always``: ask the approval callback before every run.
* ``preapproved``: run unattended; creating such a job for a command
  that is not allowlisted requires ``approved=True`` at creation time.

A small set of destructive commands is blocked outright and never runs,
even if approved.  When no approval callback is available for a job
that needs one, the job stays due with status ``awaiting_approval`` so
the next interactive B3 session can ask the user.

Run-due behaviour: a due job is claimed by persisting its next run time
(or disabling a one-shot) *before* it executes, so a crash mid-run does
not refire the same slot.  Missed recurring slots collapse into a single
run; the schedule then advances to the next future slot instead of
catching up slot by slot.  Results (status, truncated output, error)
are stored on the job and also returned / passed to an ``on_result``
delivery callback.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
import sys
import time
import uuid
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Sequence, Union

__all__ = [
    "Scheduler",
    "classify_command",
    "data_dir",
    "default_path",
    "next_run",
    "parse_schedule",
]

APPROVAL_MODES = ("auto", "always", "preapproved")
_MAX_OUTPUT = 4000
_LOCK_STALE_SECONDS = 600

_UNIT_SECONDS = {
    "s": 1, "sec": 1, "secs": 1, "second": 1, "seconds": 1,
    "m": 60, "min": 60, "mins": 60, "minute": 60, "minutes": 60,
    "h": 3600, "hr": 3600, "hrs": 3600, "hour": 3600, "hours": 3600,
    "d": 86400, "day": 86400, "days": 86400,
    "w": 604800, "week": 604800, "weeks": 604800,
}
_ALIASES = {
    "@hourly": "0 * * * *",
    "@daily": "0 0 * * *",
    "@midnight": "0 0 * * *",
    "@weekly": "0 0 * * 0",
    "@monthly": "0 0 1 * *",
    "@yearly": "0 0 1 1 *",
    "@annually": "0 0 1 1 *",
}
_MONTH_NAMES = {name: i + 1 for i, name in enumerate(
    ["JAN", "FEB", "MAR", "APR", "MAY", "JUN",
     "JUL", "AUG", "SEP", "OCT", "NOV", "DEC"])}
_DOW_NAMES = {name: i for i, name in enumerate(
    ["SUN", "MON", "TUE", "WED", "THU", "FRI", "SAT"])}
_INTERVAL_RE = re.compile(
    r"^(?:every\s+)?(\d+)\s*([a-z]+)$", re.IGNORECASE)
_DAILY_RE = re.compile(
    r"^daily(?:\s+at)?\s+(\d{1,2}):(\d{2})$", re.IGNORECASE)
_IN_RE = re.compile(r"^in\s+(\d+)\s*([a-z]+)$", re.IGNORECASE)
_AT_RE = re.compile(
    r"^at\s+(\d{4}-\d{2}-\d{2})[ T](\d{1,2}):(\d{2})$", re.IGNORECASE)


# ---------------------------------------------------------------------------
# Data directory
# ---------------------------------------------------------------------------

def _fallback_data_dir(platform=None, env=None, home=None):
    """Per-platform data directory, used when platform_detect is absent."""
    platform = sys.platform if platform is None else platform
    env = os.environ if env is None else env
    home = Path.home() if home is None else Path(home)
    if env.get("B3_DATA_DIR"):
        return Path(env["B3_DATA_DIR"]).expanduser()
    if platform.startswith("win"):
        base = env.get("APPDATA") or str(home / "AppData" / "Roaming")
        return Path(base) / "B3"
    if platform == "darwin":
        return home / "Library" / "Application Support" / "B3"
    # Linux and Termux (PREFIX under com.termux): XDG data home.
    xdg = env.get("XDG_DATA_HOME")
    return (Path(xdg) if xdg else home / ".local" / "share") / "b3"


def data_dir():
    """B3's data directory (``B3_DATA_DIR`` overrides everything)."""
    override = os.environ.get("B3_DATA_DIR")
    if override:
        return Path(override).expanduser()
    try:
        from .platform_detect import data_dir as _platform_data_dir
    except Exception:
        return _fallback_data_dir()
    return Path(_platform_data_dir())


def default_path():
    return data_dir() / "schedules.json"


# ---------------------------------------------------------------------------
# Schedule parsing
# ---------------------------------------------------------------------------

def _aware(value):
    """Return an aware datetime; naive values are read as local time."""
    if value.tzinfo is None:
        return value.astimezone()
    return value


def _now():
    return datetime.now().astimezone()


def _parse_field(field, low, high, names=None, sunday=False):
    """Parse one cron field into a sorted list of ints."""
    text = field.strip().upper()
    if names:
        for name, number in names.items():
            text = re.sub(r"\b" + name + r"\b", str(number), text)
    values = set()
    for part in text.split(","):
        part = part.strip()
        if not part:
            raise ValueError("empty item in cron field %r" % field)
        base, slash, step_text = part.partition("/")
        step = 1
        if slash:
            if not step_text.isdigit() or int(step_text) < 1:
                raise ValueError("bad step in cron field %r" % field)
            step = int(step_text)
        if base == "*":
            start, end = low, high
        elif "-" in base:
            lo_text, _, hi_text = base.partition("-")
            if not (lo_text.isdigit() and hi_text.isdigit()):
                raise ValueError("bad range in cron field %r" % field)
            start, end = int(lo_text), int(hi_text)
        elif base.isdigit():
            start = int(base)
            end = high if slash else start  # "2/3" means 2..max step 3
        else:
            raise ValueError("bad cron field %r" % field)
        limit = 7 if sunday else high
        if start < low or end > limit or start > end:
            raise ValueError(
                "value out of range %d-%d in cron field %r" % (low, limit, field))
        for value in range(start, end + 1, step):
            values.add(0 if (sunday and value == 7) else value)
    if not values:
        raise ValueError("cron field %r matches nothing" % field)
    return sorted(values)


def parse_schedule(text, now=None):
    """Parse a schedule string into a JSON-serialisable dict.

    Raises ValueError with a human-readable message for bad input.
    ``now`` only matters for one-shot ``in ...`` schedules.
    """
    if not isinstance(text, str) or not text.strip():
        raise ValueError("schedule must be a non-empty string")
    original = text.strip()
    lowered = original.lower()
    if lowered in _ALIASES:
        original = _ALIASES[lowered]
        lowered = original

    match = _DAILY_RE.match(original)
    if match:
        hour, minute = int(match.group(1)), int(match.group(2))
        if hour > 23 or minute > 59:
            raise ValueError("daily time must be within 00:00-23:59")
        return {"kind": "daily", "hour": hour, "minute": minute}

    match = _IN_RE.match(original)
    if match:
        seconds = _interval_seconds(match.group(1), match.group(2), text)
        base = _aware(now) if now is not None else _now()
        return {"kind": "once",
                "run_at": (base + timedelta(seconds=seconds)).isoformat()}

    match = _AT_RE.match(original)
    if match:
        try:
            when = datetime.strptime(
                "%s %02d:%s" % (match.group(1), int(match.group(2)),
                                 match.group(3)), "%Y-%m-%d %H:%M")
        except ValueError:
            raise ValueError("bad date/time in schedule %r" % text)
        return {"kind": "once", "run_at": _aware(when).isoformat()}

    match = _INTERVAL_RE.match(original)
    if match and match.group(2).lower() in _UNIT_SECONDS:
        # A bare "30m" is accepted too, but only with an explicit unit,
        # so it can never be confused with a cron field.
        seconds = _interval_seconds(match.group(1), match.group(2), text)
        return {"kind": "interval", "seconds": seconds}

    fields = original.split()
    if len(fields) == 5:
        minute, hour, dom, month, dow = fields
        return {
            "kind": "cron",
            "minute": _parse_field(minute, 0, 59),
            "hour": _parse_field(hour, 0, 23),
            "dom": _parse_field(dom, 1, 31),
            "month": _parse_field(month, 1, 12, _MONTH_NAMES),
            "dow": _parse_field(dow, 0, 6, _DOW_NAMES, sunday=True),
            "dom_restricted": dom != "*",
            "dow_restricted": dow != "*",
        }
    raise ValueError(
        "unrecognised schedule %r; use a 5-field cron expression, "
        "'every 30m', 'daily 09:00', 'in 45m' or 'at YYYY-MM-DD HH:MM'" % text)


def _interval_seconds(amount, unit, original):
    unit = unit.lower()
    if unit not in _UNIT_SECONDS:
        raise ValueError("unknown time unit in schedule %r" % original)
    seconds = int(amount) * _UNIT_SECONDS[unit]
    if seconds <= 0:
        raise ValueError("interval must be positive in schedule %r" % original)
    return seconds


def _cron_day_matches(parsed, day):
    dom_ok = day.day in parsed["dom"]
    # Python: Monday=0..Sunday=6.  Cron: Sunday=0..Saturday=6.
    dow_ok = ((day.weekday() + 1) % 7) in parsed["dow"]
    if parsed.get("dom_restricted") and parsed.get("dow_restricted"):
        return dom_ok or dow_ok
    return dom_ok and dow_ok


def _next_cron(parsed, after):
    candidate = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
    # Jump by month/day/hour where possible so sparse schedules such as
    # Feb 29 resolve in a handful of steps, not millions of minutes.
    for _ in range(100000):
        if candidate.month not in parsed["month"]:
            year = candidate.year + (1 if candidate.month == 12 else 0)
            month = 1 if candidate.month == 12 else candidate.month + 1
            candidate = candidate.replace(year=year, month=month, day=1,
                                          hour=0, minute=0)
        elif not _cron_day_matches(parsed, candidate):
            candidate = (candidate + timedelta(days=1)).replace(hour=0, minute=0)
        elif candidate.hour not in parsed["hour"]:
            candidate = (candidate + timedelta(hours=1)).replace(minute=0)
        elif candidate.minute not in parsed["minute"]:
            candidate += timedelta(minutes=1)
        else:
            return candidate
    raise ValueError("cron schedule has no run time in the next few years")


def next_run(schedule, after=None):
    """Next run time strictly after ``after`` (default: now).

    ``schedule`` may be a schedule string or a parsed dict.  One-shot
    schedules return their fixed time even if it is already past, so a
    missed one-shot is still due when B3 next opens.
    """
    parsed = parse_schedule(schedule, now=after) if isinstance(schedule, str) else schedule
    after = _aware(after) if after is not None else _now()
    kind = parsed.get("kind")
    if kind == "interval":
        return after + timedelta(seconds=int(parsed["seconds"]))
    if kind == "daily":
        candidate = after.replace(hour=int(parsed["hour"]),
                                  minute=int(parsed["minute"]),
                                  second=0, microsecond=0)
        if candidate <= after:
            candidate += timedelta(days=1)
        return candidate
    if kind == "once":
        return _aware(datetime.fromisoformat(parsed["run_at"]))
    if kind == "cron":
        return _next_cron(parsed, after)
    raise ValueError("unknown schedule kind %r" % (kind,))


# ---------------------------------------------------------------------------
# Command approval rules
# ---------------------------------------------------------------------------

_BLOCKED_PROGRAMS = {
    "format", "mkfs", "mke2fs", "fdisk", "diskpart", "shutdown",
    "reboot", "halt", "poweroff", "init",
}
_SAFE_PROGRAMS = {
    "echo", "pwd", "whoami", "hostname", "date", "ls", "dir", "df",
    "du", "uname", "ver", "id", "uptime", "which", "where",
}
_SAFE_GIT = {"status", "log", "diff", "show", "branch", "rev-parse"}
_ROOT_TARGETS = {"/", "/*", "~", "~/", ".", "..", "*", "c:", "c:\\", "c:/"}


def _argv_of(command):
    if isinstance(command, str):
        if not command.strip():
            raise ValueError("command must not be empty")
        return shlex.split(command, posix=(os.name != "nt"))
    argv = [str(part) for part in command]
    if not argv or not argv[0].strip():
        raise ValueError("command must not be empty")
    return argv


def classify_command(command):
    """Classify a command argv as safe / approval / blocked.

    Returns ``{"level": ..., "reason": ...}``.  This is a conservative
    allowlist: anything not clearly read-only needs approval, and a
    short list of destructive forms is blocked outright.
    """
    argv = _argv_of(command)
    program = os.path.basename(argv[0]).lower()
    if program.endswith(".exe"):
        program = program[:-4]
    args = [a.lower() for a in argv[1:]]
    joined = " ".join(args)

    def blocked(reason):
        return {"level": "blocked", "reason": reason}

    def approval(reason):
        return {"level": "approval", "reason": reason}

    if program in _BLOCKED_PROGRAMS or program.startswith("mkfs."):
        return blocked("%s is never run from a schedule" % program)
    if program == "rm":
        flags = "".join(a.lstrip("-") for a in args if a.startswith("-"))
        targets = [a for a in args if not a.startswith("-")]
        if "r" in flags and "f" in flags and any(t in _ROOT_TARGETS for t in targets):
            return blocked("recursive forced delete of a root/home target")
        return approval("rm deletes files")
    if program in ("del", "erase", "rd", "rmdir"):
        targets = [a for a in args if not a.startswith("/")]
        if any(t in _ROOT_TARGETS for t in targets):
            return blocked("recursive delete of a root target")
        return approval("%s deletes files" % program)
    if program == "dd" and any(a.startswith("of=/dev/") for a in args):
        return blocked("dd writing to a device")
    if program in ("chmod", "chown") and "777" in args and any(
            t in _ROOT_TARGETS for t in args):
        return blocked("world-writable permissions on a root target")
    if program in ("powershell", "pwsh") and any(
            a in ("-enc", "-encodedcommand", "-e") or "downloadstring" in a
            or "invoke-expression" in a or a == "iex" for a in args):
        return blocked("encoded/downloaded PowerShell is never scheduled")
    if any(a in ("|", "||", "&&", ";", ">", ">>") for a in argv[1:]):
        return approval("shell operators need a human look")
    if program in ("sudo", "doas", "runas"):
        return approval("privilege escalation")
    if program in _SAFE_PROGRAMS:
        return {"level": "safe", "reason": "read-only allowlisted command"}
    if program == "git" and args and args[0] in _SAFE_GIT:
        if args[0] == "branch" and any(a in ("-d", "-D") for a in argv[1:]):
            return approval("git branch deletion")
        return {"level": "safe", "reason": "read-only git command"}
    if program in ("python", "python3", "py", "node") and args in (
            ["--version"], ["-v"], ["-V".lower()]):
        return {"level": "safe", "reason": "version query"}
    if program in ("pip", "pip3") and args and args[0] in ("list", "show"):
        return {"level": "safe", "reason": "read-only pip query"}
    return approval("%s is not on the read-only allowlist" % program)


# ---------------------------------------------------------------------------
# Scheduler
# ---------------------------------------------------------------------------

class Scheduler:
    """JSON-backed store of scheduled prompt/command jobs.

    ``path`` may be the schedules file or a directory containing it.
    ``now_fn``, ``runner`` (a subprocess.run-compatible callable),
    ``approval_callback(job) -> bool`` and ``on_result(result)`` are
    injectable for tests and for the CLI's delivery/approval UI.
    """

    def __init__(self, path=None, *, now_fn=None, runner=None,
                 approval_callback=None, on_result=None):
        if path is None:
            self.path = default_path()
        else:
            candidate = Path(path).expanduser()
            self.path = candidate if candidate.suffix == ".json" else candidate / "schedules.json"
        self._now_fn = now_fn or _now
        self._runner = runner or subprocess.run
        self.approval_callback = approval_callback
        self.on_result = on_result
        self.load_error = None
        self.last_lock_error = None

    # -- storage ---------------------------------------------------------

    def _load(self):
        self.load_error = None
        if not self.path.exists():
            return []
        try:
            raw = json.loads(self.path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            # Quarantine a corrupt store instead of crashing B3 on open;
            # the original bytes stay available for manual recovery.
            self.load_error = str(exc)
            try:
                stamp = time.strftime("%Y%m%d%H%M%S")
                self.path.replace(self.path.with_name(
                    self.path.name + ".corrupt-" + stamp))
            except OSError:
                pass
            return []
        jobs = raw.get("jobs", []) if isinstance(raw, dict) else raw
        if not isinstance(jobs, list):
            self.load_error = "schedules file does not contain a job list"
            return []
        return [self._normalise(job) for job in jobs if isinstance(job, dict)]

    def _normalise(self, job):
        job = dict(job)
        job.setdefault("id", uuid.uuid4().hex[:12])
        job.setdefault("name", "job")
        job.setdefault("prompt", "")
        job.setdefault("command", None)
        job.setdefault("enabled", True)
        job.setdefault("approval", "auto")
        job.setdefault("run_count", 0)
        job.setdefault("last_run_at", None)
        job.setdefault("last_status", None)
        job.setdefault("last_error", None)
        job.setdefault("last_output", None)
        if "next_run_at" not in job:
            job["next_run_at"] = job.pop("next_run", None)
        if "parsed" not in job and job.get("schedule"):
            try:
                job["parsed"] = parse_schedule(job["schedule"])
            except ValueError:
                job["parsed"] = None
                job["enabled"] = False
                job["last_status"] = "invalid_schedule"
        if job.get("enabled") and not job.get("next_run_at") and job.get("parsed"):
            try:
                job["next_run_at"] = next_run(job["parsed"], self._now()).isoformat()
            except ValueError:
                job["next_run_at"] = None
        return job

    def _save(self, jobs):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_name(self.path.name + ".tmp-%d" % os.getpid())
        payload = json.dumps({"jobs": jobs}, indent=2, ensure_ascii=False)
        with open(tmp, "w", encoding="utf-8") as handle:
            handle.write(payload + "\n")
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp, self.path)  # atomic on Windows and POSIX

    def _update(self, job_id, **fields):
        """Reload, patch one job and save (preserves concurrent adds)."""
        jobs = self._load()
        for job in jobs:
            if job["id"] == job_id:
                job.update(fields)
                self._save(jobs)
                return deepcopy(job)
        return None

    def _now(self, now=None):
        return _aware(now) if now is not None else _aware(self._now_fn())

    # -- CRUD ------------------------------------------------------------

    def add(self, schedule, prompt="", *, name=None, command=None,
            approval="auto", approved=False, enabled=True,
            timeout=120, cwd=None, now=None):
        """Add a job and return a copy of the stored record.

        Exactly one of ``prompt`` / ``command`` should be given; a
        command may be an argv sequence or a string (split without a
        shell).  ``approved=True`` records the user's creation-time
        approval, which is required to preapprove a command that is
        not on the read-only allowlist.
        """
        if approval not in APPROVAL_MODES:
            raise ValueError("approval must be one of %s" % (APPROVAL_MODES,))
        if bool(prompt) == bool(command):
            raise ValueError("give exactly one of prompt= or command=")
        moment = self._now(now)
        parsed = parse_schedule(schedule, now=moment)
        argv = None
        if command:
            argv = _argv_of(command)
            verdict = classify_command(argv)
            if verdict["level"] == "blocked":
                raise ValueError("command blocked: " + verdict["reason"])
            if approved and approval == "auto":
                approval = "preapproved"
            if approval == "preapproved" and verdict["level"] != "safe" and not approved:
                raise PermissionError(
                    "preapproving this command needs approved=True "
                    "(%s)" % verdict["reason"])
        label = (name or (prompt or " ".join(argv or [])).strip()[:40] or "job")
        job = {
            "id": uuid.uuid4().hex[:12],
            "name": label,
            "schedule": schedule.strip(),
            "parsed": parsed,
            "prompt": prompt or "",
            "command": argv,
            "approval": approval,
            "enabled": bool(enabled),
            "timeout": int(timeout),
            "cwd": str(cwd) if cwd else None,
            "created_at": moment.isoformat(),
            "next_run_at": next_run(parsed, moment).isoformat(),
            "last_run_at": None,
            "last_status": None,
            "last_error": None,
            "last_output": None,
            "run_count": 0,
        }
        jobs = self._load()
        jobs.append(job)
        self._save(jobs)
        return deepcopy(job)

    def list_jobs(self, enabled_only=False):
        jobs = self._load()
        if enabled_only:
            jobs = [job for job in jobs if job.get("enabled")]
        return deepcopy(jobs)

    # Backwards-compatible short name.
    def list(self, enabled_only=False):  # noqa: A003 - public API name
        return self.list_jobs(enabled_only=enabled_only)

    def get(self, id_or_name):
        for job in self._load():
            if job["id"] == id_or_name or job["name"].lower() == str(id_or_name).lower():
                return deepcopy(job)
        return None

    def remove(self, id_or_name):
        jobs = self._load()
        kept = [job for job in jobs
                if not (job["id"] == id_or_name
                        or job["name"].lower() == str(id_or_name).lower())]
        if len(kept) == len(jobs):
            return False
        # Removing by name removes every job with that name; ids are exact.
        self._save(kept)
        return True

    def set_enabled(self, id_or_name, enabled, now=None):
        job = self.get(id_or_name)
        if job is None:
            return None
        fields = {"enabled": bool(enabled)}
        if enabled and job.get("parsed"):
            fields["next_run_at"] = next_run(job["parsed"], self._now(now)).isoformat()
        return self._update(job["id"], **fields)

    def pause(self, id_or_name):
        return self.set_enabled(id_or_name, False)

    def resume(self, id_or_name, now=None):
        return self.set_enabled(id_or_name, True, now=now)

    # -- due checks --------------------------------------------------------

    def due_jobs(self, now=None):
        moment = self._now(now)
        due = []
        for job in self._load():
            if not job.get("enabled") or not job.get("next_run_at"):
                continue
            try:
                when = _aware(datetime.fromisoformat(job["next_run_at"]))
            except ValueError:
                continue
            if when <= moment:
                due.append(deepcopy(job))
        return due

    def check_due_on_open(self, now=None, run_prompt=None,
                          approval_callback=None, run=False):
        """Call when B3 opens.

        With ``run=False`` (default) this only reports due jobs, for a
        greeting such as "2 scheduled jobs are due".  With ``run=True``
        it executes them via :meth:`run_due` and returns result dicts.
        """
        if run:
            return self.run_due(run_prompt, now=now,
                                approval_callback=approval_callback)
        return self.due_jobs(now=now)

    def due_summary(self, now=None):
        due = self.due_jobs(now=now)
        if not due:
            return ""
        names = ", ".join("%s (%s)" % (job["name"], job["schedule"]) for job in due)
        return "%d scheduled job(s) due: %s" % (len(due), names)

    def describe(self):
        jobs = self.list_jobs()
        if not jobs:
            return "No scheduled jobs."
        lines = []
        for job in jobs:
            state = "on" if job.get("enabled") else "off"
            what = (" ".join(job["command"]) if job.get("command")
                    else job.get("prompt", ""))
            lines.append(
                "[%s] %s | %s | %s | approval=%s | next=%s | last=%s | %s" % (
                    state, job["id"], job["name"], job["schedule"],
                    job.get("approval", "auto"),
                    job.get("next_run_at") or "-",
                    job.get("last_status") or "never", what[:80]))
        return "\n".join(lines)

    # -- running -----------------------------------------------------------

    def _acquire_lock(self):
        lock = self.path.with_name(self.path.name + ".lock")
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd = os.open(lock, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
        except FileExistsError:
            try:
                age = time.time() - lock.stat().st_mtime
            except OSError:
                age = 0
            if age <= _LOCK_STALE_SECONDS:
                self.last_lock_error = "another B3 process is running due jobs"
                return None
            try:
                lock.unlink()  # stale lock from a crashed process
            except OSError:
                return None
            return self._acquire_lock()
        except OSError as exc:
            self.last_lock_error = str(exc)
            return None
        os.write(fd, ("%d %d" % (os.getpid(), int(time.time()))).encode())
        os.close(fd)
        self.last_lock_error = None
        return lock

    def run_due(self, run_prompt=None, now=None, approval_callback=None):
        """Run every due job once; return a list of result dicts.

        ``run_prompt(prompt) -> str`` executes prompt jobs (normally the
        agent).  Without it, prompt jobs stay due and are reported as
        ``skipped_no_runner``.  Command jobs run via subprocess without
        a shell.  A fresh lock file means another process is already
        running due jobs, in which case an empty list is returned.
        """
        moment = self._now(now)
        lock = self._acquire_lock()
        if lock is None:
            return []
        try:
            return [self._run_one(job["id"], run_prompt, moment,
                                  approval_callback)
                    for job in self.due_jobs(now=moment)]
        finally:
            try:
                lock.unlink()
            except OSError:
                pass

    def _claim(self, job, moment):
        """Persist the next slot before execution; return missed count."""
        parsed = job.get("parsed") or parse_schedule(job["schedule"], now=moment)
        missed = 0
        fields = {
            "last_run_at": moment.isoformat(),
            "last_status": "running",
            "run_count": int(job.get("run_count") or 0) + 1,
        }
        if parsed.get("kind") == "once":
            fields.update(enabled=False, next_run_at=None)
        elif parsed.get("kind") == "interval":
            period = int(parsed["seconds"])
            scheduled = _aware(datetime.fromisoformat(job["next_run_at"]))
            elapsed = int((moment - scheduled).total_seconds() // period)
            missed = max(0, elapsed)  # extra slots collapsed into this run
            fields["next_run_at"] = (
                scheduled + timedelta(seconds=period * (elapsed + 1))).isoformat()
        else:
            fields["next_run_at"] = next_run(parsed, moment).isoformat()
        self._update(job["id"], **fields)
        return missed

    def _finish(self, job, moment, status, output="", error=None, missed=0):
        text = "" if output is None else str(output)
        result = {
            "id": job["id"],
            "name": job["name"],
            "schedule": job["schedule"],
            "status": status,
            "output": text[:_MAX_OUTPUT],
            "error": error,
            "missed_slots": missed,
            "ran_at": moment.isoformat(),
        }
        updated = self._update(
            job["id"], last_status=status, last_error=error,
            last_output=text[:_MAX_OUTPUT])
        result["next_run_at"] = (updated or {}).get("next_run_at")
        if self.on_result is not None:
            try:
                self.on_result(deepcopy(result))
            except Exception as exc:  # delivery must not fail the job
                result["delivery_error"] = str(exc)
        return result

    def _run_one(self, job_id, run_prompt, moment, approval_callback):
        job = self.get(job_id)
        if job is None or not job.get("enabled"):
            return {"id": job_id, "status": "skipped", "output": "",
                    "error": None, "missed_slots": 0}
        is_command = bool(job.get("command"))
        if not is_command and run_prompt is None:
            return {"id": job["id"], "name": job["name"],
                    "schedule": job["schedule"],
                    "status": "skipped_no_runner", "output": "",
                    "error": "no prompt runner supplied", "missed_slots": 0,
                    "next_run_at": job.get("next_run_at")}
        verdict = classify_command(job["command"]) if is_command else None
        if verdict and verdict["level"] == "blocked":
            missed = self._claim(job, moment)
            return self._finish(job, moment, "blocked",
                                error=verdict["reason"], missed=missed)
        needs_approval = job.get("approval") == "always" or (
            job.get("approval", "auto") == "auto"
            and verdict is not None and verdict["level"] == "approval")
        if needs_approval:
            callback = approval_callback or self.approval_callback
            if callback is None:
                self._update(job["id"], last_status="awaiting_approval")
                return {"id": job["id"], "name": job["name"],
                        "schedule": job["schedule"],
                        "status": "awaiting_approval", "output": "",
                        "error": (verdict or {}).get(
                            "reason", "approval required"),
                        "missed_slots": 0,
                        "next_run_at": job.get("next_run_at")}
            try:
                approved = bool(callback(deepcopy(job)))
            except Exception as exc:
                missed = self._claim(job, moment)
                return self._finish(job, moment, "error",
                                    error="approval check failed: %s" % exc,
                                    missed=missed)
            if not approved:
                missed = self._claim(job, moment)
                return self._finish(job, moment, "denied",
                                    error="approval denied", missed=missed)
        missed = self._claim(job, moment)
        try:
            if is_command:
                completed = self._runner(
                    list(job["command"]), shell=False, capture_output=True,
                    text=True, timeout=int(job.get("timeout") or 120),
                    cwd=job.get("cwd") or None)
                output = "".join(part for part in (
                    getattr(completed, "stdout", "") or "",
                    getattr(completed, "stderr", "") or "") if part)
                code = getattr(completed, "returncode", 0)
                if code:
                    return self._finish(job, moment, "failed", output=output,
                                        error="exit code %s" % code,
                                        missed=missed)
                return self._finish(job, moment, "success", output=output,
                                    missed=missed)
            output = run_prompt(job.get("prompt", ""))
            return self._finish(job, moment, "success", output=output or "",
                                missed=missed)
        except subprocess.TimeoutExpired as exc:
            partial = exc.stdout.decode() if isinstance(exc.stdout, bytes) else (exc.stdout or "")
            return self._finish(job, moment, "timeout", output=partial,
                                error="timed out", missed=missed)
        except Exception as exc:
            return self._finish(job, moment, "error", error=str(exc),
                                missed=missed)


# --- Hermes-parity cron fields/operations (original B3 code).
# Jobs may carry: repeat (max runs), deliver (local|origin|telegram|
# file:PATH), skills[], model, provider, context_from (job id whose
# last output is prepended), script + no_agent (run script, deliver
# stdout verbatim; [SILENT] suppresses), workdir, reasoning_effort,
# enabled_toolsets[]. Stored on the job dict; runners may honour them.
CRON_FIELDS = ('repeat', 'deliver', 'skills', 'model', 'provider',
    'context_from', 'script', 'no_agent', 'workdir', 'reasoning_effort',
    'enabled_toolsets', 'last_output')
def validate_cron_fields(fields):
    out = {}
    for key, value in dict(fields or {}).items():
        if key not in CRON_FIELDS:
            raise ValueError('unknown cron field: %s' % key)
        if key == 'repeat' and value is not None:
            value = int(value)
            if value < 1:
                raise ValueError('repeat must be >= 1')
        if key in ('skills', 'enabled_toolsets'):
            value = [str(v) for v in (value or [])]
        if key == 'no_agent':
            value = bool(value)
        out[key] = value
    if out.get('no_agent') and not out.get('script'):
        raise ValueError('no_agent jobs need a script')
    return out
def _sched_update_job(self, job_id, **fields):
    """Hermes cron update: change prompt/schedule/cron fields in place."""
    cron = {k: fields.pop(k) for k in list(fields) if k in CRON_FIELDS}
    changes = dict(fields); changes.update(validate_cron_fields(cron))
    if 'schedule' in changes:
        changes['next_run_at'] = _iso(next_run(changes['schedule']))
    return self._update(job_id, changes)
def _sched_trigger_job(self, job_id):
    """Hermes cron run: make a job due now without changing schedule."""
    return self._update(job_id, {'enabled': True,
        'next_run_at': _iso(datetime.now(timezone.utc))})
def _sched_pause_job(self, job_id):
    return self.set_enabled(job_id, False)
def _sched_resume_job(self, job_id):
    job = self.get_job(job_id)
    nxt = _iso(next_run(job['schedule'])) if job else None
    return self._update(job_id, {'enabled': True, 'next_run_at': nxt})
def cron_prompt_with_context(scheduler, job):
    """Prepend context_from job's last output (Hermes job chaining)."""
    prompt = str(job.get('prompt') or '')
    src_id = job.get('context_from')
    if src_id:
        src = scheduler.get_job(src_id) or {}
        last = str(src.get('last_output') or '').strip()
        if last:
            prompt = 'Context from job %s:\n%s\n\n%s' % (src_id, last, prompt)
    skills = job.get('skills') or []
    if skills:
        prompt = 'Use skills: %s\n\n%s' % (', '.join(skills), prompt)
    return prompt
def run_script_job(job, timeout=120):
    """no_agent mode: run script (argv, no shell), return stdout.
    Returns None when output is a silence token."""
    import subprocess as _sp
    script = str(job.get('script') or '')
    if not script:
        raise ValueError('script job has no script')
    argv = [sys.executable, script] if script.endswith('.py') else [script]
    proc = _sp.run(argv, cwd=job.get('workdir') or None, timeout=timeout,
                   capture_output=True, text=True, shell=False)
    out = (proc.stdout or '').strip()
    if proc.returncode:
        out = (out + '\n' + (proc.stderr or '')).strip()
    if out in ('[SILENT]', 'NO_REPLY') or out.startswith('[SILENT]\n'):
        return None
    return out
def deliver_result(job, text, send_fn=None):
    """Deliver per job['deliver']: local (default, no-op), file:PATH
    appends, anything else goes to send_fn(target, text) if given."""
    if text is None:
        return 'silent'
    target = str(job.get('deliver') or 'local')
    if target == 'local':
        return 'local'
    if target.startswith('file:'):
        with open(target[5:], 'a', encoding='utf-8') as fh:
            fh.write(str(text) + '\n')
        return target
    if send_fn is not None:
        send_fn(target, text); return target
    return 'undelivered:' + target
def repeat_exhausted(job):
    repeat = job.get('repeat')
    return bool(repeat) and int(job.get('run_count') or 0) >= int(repeat)
Scheduler.update_job = _sched_update_job
Scheduler.trigger_job = _sched_trigger_job
Scheduler.pause_job = _sched_pause_job
Scheduler.resume_job = _sched_resume_job
__all__ = list(globals().get('__all__', [])) + ['CRON_FIELDS',
    'cron_prompt_with_context', 'deliver_result', 'repeat_exhausted',
    'run_script_job', 'validate_cron_fields']
