"""Local scheduled tasks for B3.

Original B3 implementation by MD BIPLOB HOSSAIN. Jobs are stored in the user
data directory and survive upgrades. B3 checks for due jobs when it opens;
`B3 --run-due` runs them from system cron, Windows Task Scheduler or Termux
cron. Supported schedules: `every 30m`, `every 2h`, `daily 09:00`, and a
simple five-field cron expression such as `0 9 * * 1-5`.
"""

from __future__ import annotations

import json
import re
import time
import uuid
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .platform_detect import data_dir


def _field_matches(field: str, value: int) -> bool:
    for part in field.split(","):
        part = part.strip()
        if part == "*":
            return True
        if part.startswith("*/"):
            step = int(part[2:])
            if step > 0 and value % step == 0:
                return True
        elif "-" in part:
            low, high = part.split("-", 1)
            if int(low) <= value <= int(high):
                return True
        elif part.isdigit() and int(part) == value:
            return True
    return False


def cron_matches(expression: str, moment: datetime) -> bool:
    fields = expression.split()
    if len(fields) != 5:
        return False
    values = [moment.minute, moment.hour, moment.day, moment.month,
              (moment.weekday() + 1) % 7]  # cron: Sunday=0
    return all(_field_matches(field, value) for field, value in zip(fields, values))


def next_run(schedule: str, after: Optional[datetime] = None,
             last_run: float = 0) -> Optional[float]:
    after = after or datetime.now()
    schedule = (schedule or "").strip().lower()
    match = re.match(r"^every\s+(\d+)\s*([mh])$", schedule)
    if match:
        amount = int(match.group(1))
        seconds = amount * (60 if match.group(2) == "m" else 3600)
        base = last_run or after.timestamp()
        return base + seconds
    match = re.match(r"^daily\s+(\d{1,2}):(\d{2})$", schedule)
    if match:
        target = after.replace(hour=int(match.group(1)), minute=int(match.group(2)),
                               second=0, microsecond=0)
        if target <= after:
            target += timedelta(days=1)
        return target.timestamp()
    if len(schedule.split()) == 5:
        moment = after.replace(second=0, microsecond=0) + timedelta(minutes=1)
        for _ in range(60 * 24 * 366):
            if cron_matches(schedule, moment):
                return moment.timestamp()
            moment += timedelta(minutes=1)
    return None


def valid_schedule(schedule: str) -> bool:
    return next_run(schedule) is not None


class Scheduler:
    def __init__(self, root: Optional[Path] = None) -> None:
        self.root = Path(root) if root else data_dir()
        self.path = self.root / "schedules.json"

    def _load(self) -> List[Dict[str, Any]]:
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
            return data if isinstance(data, list) else []
        except (OSError, ValueError):
            return []

    def _save(self, jobs: List[Dict[str, Any]]) -> None:
        self.root.mkdir(parents=True, exist_ok=True)
        self.path.write_text(json.dumps(jobs, indent=2), encoding="utf-8")

    def add(self, schedule: str, prompt: str) -> Dict[str, Any]:
        if not valid_schedule(schedule):
            raise ValueError("schedule must be 'every 30m', 'every 2h', 'daily 09:00' "
                             "or a five-field cron expression")
        if not prompt.strip():
            raise ValueError("scheduled task needs a prompt")
        job = {"id": uuid.uuid4().hex[:8], "schedule": schedule.strip(),
               "prompt": prompt.strip(), "enabled": True, "created": time.time(),
               "last_run": 0, "next_run": next_run(schedule)}
        jobs = self._load()
        jobs.append(job)
        self._save(jobs)
        return job

    def list(self) -> List[Dict[str, Any]]:
        return self._load()

    def remove(self, job_id: str) -> bool:
        jobs = self._load()
        kept = [job for job in jobs if job.get("id") != job_id]
        if len(kept) == len(jobs):
            return False
        self._save(kept)
        return True

    def due(self, now: Optional[float] = None) -> List[Dict[str, Any]]:
        now = time.time() if now is None else now
        return [job for job in self._load()
                if job.get("enabled", True) and float(job.get("next_run") or 0) <= now]

    def mark_run(self, job_id: str, when: Optional[float] = None) -> None:
        when = time.time() if when is None else when
        jobs = self._load()
        for job in jobs:
            if job.get("id") == job_id:
                job["last_run"] = when
                job["next_run"] = next_run(job["schedule"],
                                            datetime.fromtimestamp(when), when)
        self._save(jobs)

    def run_due(self, runner: Callable[[str], str],
                now: Optional[float] = None) -> List[Dict[str, Any]]:
        results = []
        for job in self.due(now):
            try:
                output = runner(job["prompt"])
                error = ""
            except Exception as exc:
                output, error = "", f"{type(exc).__name__}: {exc}"
            self.mark_run(job["id"], now)
            results.append({"id": job["id"], "prompt": job["prompt"],
                            "output": output, "error": error})
        return results

    def describe(self) -> str:
        jobs = self.list()
        if not jobs:
            return ("No scheduled tasks. Add one with: "
                    "/schedule add daily 09:00 Summarise my project")
        lines = ["Scheduled tasks:"]
        for job in jobs:
            when = time.strftime("%Y-%m-%d %H:%M", time.localtime(job.get("next_run") or 0))
            lines.append(f"- {job['id']} [{job['schedule']}] next {when}: {job['prompt']}")
        return "\n".join(lines)
