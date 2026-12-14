"""Prompt evaluation for B3.

Original, standard-library-only implementation.  An eval set is JSON or
JSONL; each case has a prompt plus deterministic checks (contains,
not_contains, regex, exact, json_keys, max_chars).  Cases run against any
callable responder, a built-in mock, or the configured OpenAI-compatible
API (B3_BASE_URL / B3_API_KEY / B3_MODEL).  Nothing is uploaded: reports
are written only to a path the caller chooses.

Integration note for the CLI lane: add a `b3 eval <file> [--mock]
[--out report.json] [--min-score 0.8]` subcommand delegating to main()
here; do not duplicate scoring in cli.py.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import time
import urllib.request
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable

Responder = Callable[[str], Any]


@dataclass
class EvalCase:
    id: str
    prompt: str
    contains: list[str] = field(default_factory=list)
    not_contains: list[str] = field(default_factory=list)
    regex: list[str] = field(default_factory=list)
    exact: str | None = None
    json_keys: list[str] = field(default_factory=list)
    max_chars: int | None = None
    weight: float = 1.0
    tags: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, raw: dict, index: int = 0) -> "EvalCase":
        if not isinstance(raw, dict) or not str(raw.get("prompt", "")).strip():
            raise ValueError(f"eval case {index}: non-empty 'prompt' required")
        known = {f for f in cls.__dataclass_fields__}
        data = {k: v for k, v in raw.items() if k in known}
        data.setdefault("id", f"case-{index + 1}")
        case = cls(**data)
        if case.weight <= 0:
            raise ValueError(f"eval case {case.id}: weight must be positive")
        return case


@dataclass
class CaseResult:
    id: str
    passed: bool
    score: float
    response: str
    checks: list[dict]
    latency_ms: float
    error: str = ""
    usage: dict = field(default_factory=dict)
    tags: list[str] = field(default_factory=list)


def load_cases(path: str | Path) -> list[EvalCase]:
    text = Path(path).read_text(encoding="utf-8").strip()
    if not text:
        return []
    if text.startswith("["):
        rows = json.loads(text)
    elif text.startswith("{") and '"cases"' in text[:200]:
        rows = json.loads(text).get("cases", [])
    else:
        rows = [json.loads(line) for line in text.splitlines() if line.strip()]
    cases = [EvalCase.from_dict(row, i) for i, row in enumerate(rows)]
    ids = [c.id for c in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate eval case ids")
    return cases


def _check(name: str, ok: bool, detail: str = "") -> dict:
    return {"check": name, "passed": bool(ok), "detail": detail}


def score_response(case: EvalCase, response: str) -> tuple[float, list[dict]]:
    checks: list[dict] = []
    low = response.lower()
    for needle in case.contains:
        checks.append(_check(f"contains:{needle}", needle.lower() in low))
    for needle in case.not_contains:
        checks.append(_check(f"not_contains:{needle}", needle.lower() not in low))
    for pattern in case.regex:
        try:
            ok = re.search(pattern, response, re.S) is not None
        except re.error as exc:
            checks.append(_check(f"regex:{pattern}", False, str(exc)))
        else:
            checks.append(_check(f"regex:{pattern}", ok))
    if case.exact is not None:
        checks.append(_check("exact", response.strip() == case.exact.strip()))
    if case.json_keys:
        try:
            parsed = json.loads(response)
            missing = [k for k in case.json_keys if not isinstance(parsed, dict) or k not in parsed]
        except (ValueError, TypeError):
            missing = list(case.json_keys)
        checks.append(_check("json_keys", not missing, ",".join(missing)))
    if case.max_chars is not None:
        checks.append(_check("max_chars", len(response) <= case.max_chars, str(len(response))))
    if not checks:
        checks.append(_check("non_empty", bool(response.strip())))
    score = sum(c["passed"] for c in checks) / len(checks)
    return round(score, 6), checks


class MockResponder:
    """Deterministic offline responder: exact prompt map, then default."""

    def __init__(self, answers: dict[str, str] | None = None, default: str = "mock response"):
        self.answers = dict(answers or {})
        self.default = default
        self.calls: list[str] = []

    def __call__(self, prompt: str) -> dict:
        self.calls.append(prompt)
        text = self.answers.get(prompt, self.default)
        return {"content": text, "usage": {"prompt_tokens": len(prompt.split()),
                "completion_tokens": len(text.split())}, "model": "mock"}


class ApiResponder:
    """Configured OpenAI-compatible chat endpoint via urllib (stdlib)."""

    def __init__(self, base_url: str | None = None, api_key: str | None = None,
                 model: str | None = None, timeout: float = 120.0):
        self.base_url = (base_url or os.environ.get("B3_BASE_URL", "")).rstrip("/")
        self.api_key = api_key or os.environ.get("B3_API_KEY", "")
        self.model = model or os.environ.get("B3_MODEL", "")
        self.timeout = timeout
        if not self.base_url or not self.model:
            raise ValueError("set B3_BASE_URL and B3_MODEL (or pass them) for API evals")

    def __call__(self, prompt: str) -> dict:
        url = self.base_url + ("" if self.base_url.endswith("/chat/completions")
                               else "/chat/completions")
        body = json.dumps({"model": self.model, "temperature": 0,
                           "messages": [{"role": "user", "content": prompt}]}).encode()
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(url, data=body, headers=headers, method="POST")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        choice = (payload.get("choices") or [{}])[0]
        message = choice.get("message") or {}
        return {"content": message.get("content") or choice.get("text") or "",
                "usage": payload.get("usage") or {}, "model": payload.get("model", self.model)}


def _normalise(raw: Any) -> tuple[str, dict]:
    if isinstance(raw, str):
        return raw, {}
    if isinstance(raw, dict):
        return str(raw.get("content") or raw.get("text") or ""), dict(raw.get("usage") or {})
    return str(getattr(raw, "content", raw)), dict(getattr(raw, "usage", {}) or {})


def run_evals(cases: list[EvalCase], responder: Responder) -> dict:
    results: list[CaseResult] = []
    for case in cases:
        started = time.perf_counter()
        try:
            text, usage = _normalise(responder(case.prompt))
            score, checks = score_response(case, text)
            error = ""
        except Exception as exc:  # one bad case must not lose the whole run
            text, usage, score, checks, error = "", {}, 0.0, [], f"{type(exc).__name__}: {exc}"
        latency = round((time.perf_counter() - started) * 1000, 3)
        results.append(CaseResult(case.id, score == 1.0 and not error, score, text,
                                  checks, latency, error, usage, list(case.tags)))
    total_weight = sum(c.weight for c in cases) or 1.0
    weighted = sum(r.score * c.weight for r, c in zip(results, cases)) / total_weight
    return {
        "summary": {
            "cases": len(results),
            "passed": sum(r.passed for r in results),
            "failed": sum(not r.passed for r in results),
            "score": round(weighted, 6),
            "mean_latency_ms": round(sum(r.latency_ms for r in results) / len(results), 3) if results else 0.0,
            "prompt_tokens": sum(int(r.usage.get("prompt_tokens") or 0) for r in results),
            "completion_tokens": sum(int(r.usage.get("completion_tokens") or 0) for r in results),
        },
        "results": [asdict(r) for r in results],
    }


def format_report(report: dict) -> str:
    s = report["summary"]
    lines = [f"evals: {s['passed']}/{s['cases']} passed, score={s['score']:.3f}, "
             f"mean_latency_ms={s['mean_latency_ms']}"]
    for r in report["results"]:
        mark = "PASS" if r["passed"] else "FAIL"
        extra = f" error={r['error']}" if r["error"] else ""
        lines.append(f"{mark} {r['id']} score={r['score']:.3f}{extra}")
    return "\n".join(lines)


def write_report(report: dict, path: str | Path) -> Path:
    out = Path(path)
    out.parent.mkdir(parents=True, exist_ok=True)
    if out.suffix == ".md":
        out.write_text("# B3 eval report\n\n```\n" + format_report(report) + "\n```\n", encoding="utf-8")
    else:
        out.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    return out


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="b3 eval", description="Run a B3 prompt eval set")
    parser.add_argument("input", help="JSON/JSONL eval set")
    parser.add_argument("--mock", action="store_true", help="use the offline mock responder")
    parser.add_argument("--mock-answer", default="mock response")
    parser.add_argument("--out", help="write JSON (or .md) report here")
    parser.add_argument("--min-score", type=float, default=1.0)
    args = parser.parse_args(argv)
    responder: Responder = MockResponder(default=args.mock_answer) if args.mock else ApiResponder()
    report = run_evals(load_cases(args.input), responder)
    print(format_report(report))
    if args.out:
        write_report(report, args.out)
    return 0 if report["summary"]["score"] >= args.min_score else 1


if __name__ == "__main__":
    raise SystemExit(main())


# -- audit additions: regression comparison, per-tag, repeats --
def compare_reports(baseline: dict, current: dict) -> dict:
    """Diff two eval reports: regressions, fixes, score delta per case."""
    base = {r["id"]: r for r in baseline.get("results", [])}
    cur = {r["id"]: r for r in current.get("results", [])}
    regressions, fixes, deltas = [], [], {}
    for case_id in sorted(set(base) | set(cur)):
        before, after = base.get(case_id), cur.get(case_id)
        if before and after:
            deltas[case_id] = round(after["score"] - before["score"], 6)
            if before["passed"] and not after["passed"]:
                regressions.append(case_id)
            if after["passed"] and not before["passed"]:
                fixes.append(case_id)
    return {"regressions": regressions, "fixes": fixes, "deltas": deltas,
            "added": sorted(set(cur) - set(base)),
            "removed": sorted(set(base) - set(cur)),
            "score_delta": round(current["summary"]["score"] -
                                 baseline["summary"]["score"], 6)}


def aggregate_by_tag(report: dict) -> dict:
    tags: dict[str, dict] = {}
    for result in report.get("results", []):
        for tag in result.get("tags") or ["(untagged)"]:
            entry = tags.setdefault(tag, {"cases": 0, "passed": 0, "score_sum": 0.0})
            entry["cases"] += 1
            entry["passed"] += 1 if result["passed"] else 0
            entry["score_sum"] += result["score"]
    for entry in tags.values():
        entry["mean_score"] = round(entry.pop("score_sum") / entry["cases"], 6)
    return tags


def run_repeated(cases: list[EvalCase], responder: Responder, repeats: int = 3) -> dict:
    """Run the set N times; report mean/min/max score (flakiness view)."""
    if repeats < 1:
        raise ValueError("repeats must be >= 1")
    reports = [run_evals(cases, responder) for _ in range(repeats)]
    scores = [r["summary"]["score"] for r in reports]
    per_case: dict[str, list[float]] = {}
    for report in reports:
        for result in report["results"]:
            per_case.setdefault(result["id"], []).append(result["score"])
    flaky = sorted(cid for cid, vals in per_case.items() if len(set(vals)) > 1)
    return {"repeats": repeats, "scores": scores,
            "mean_score": round(sum(scores) / len(scores), 6),
            "min_score": min(scores), "max_score": max(scores),
            "flaky_cases": flaky, "last_report": reports[-1]}


# --- Lane 7 parity: pass@k / eval summary (original B3 code) ---
def _result_passed(item):
    if isinstance(item, dict):
        return bool(item.get("passed") or item.get("ok") or item.get("score") == 1)
    return bool(getattr(item, "passed", False))

def pass_at_k(results, k=1):
    rows = list(results or [])
    if not rows:
        return {"k": k, "total": 0, "pass_at_k": 0.0}
    groups = {}
    for item in rows:
        key = item.get("id") or item.get("case_id") or "case" if isinstance(item, dict) else getattr(item, "id", "case")
        groups.setdefault(key, []).append(_result_passed(item))
    solved = sum(1 for vals in groups.values() if any(vals[:max(1, int(k))]))
    return {"k": int(k), "total": len(groups), "solved": solved, "pass_at_k": round(solved / len(groups), 4)}

def eval_summary(results):
    rows = list(results or [])
    passed = sum(1 for item in rows if _result_passed(item))
    lat = sorted(float(item.get("latency_ms") or 0) for item in rows if isinstance(item, dict))
    return {"total": len(rows), "passed": passed, "failed": len(rows) - passed, "pass_rate": round(passed / len(rows), 4) if rows else 0.0, "latency_ms_p50": lat[len(lat) // 2] if lat else 0.0, "latency_ms_p95": lat[min(len(lat) - 1, int(len(lat) * 0.95))] if lat else 0.0}
