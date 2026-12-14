"""Local usage / cost / latency monitoring for B3 (original, stdlib).

Events live in a local SQLite file only.  This module performs no
network I/O and uploads no telemetry, ever; summaries are computed
on-device for `b3 usage`-style views.  Costs are estimates from a
caller-supplied price table (USD per 1M tokens); unknown models cost
0.0 and are flagged in the summary rather than guessed.

Integration note for the CLI lane: `b3 usage [--days N] [--json]
[--db PATH]` delegates to main() here; the agent/client lane should
call UsageStore.record(...) after each API call with provider usage.
"""
from __future__ import annotations

import argparse
import json
import os
import sqlite3
import time
from dataclasses import dataclass
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS usage_events (
  id INTEGER PRIMARY KEY AUTOINCREMENT,
  ts REAL NOT NULL,
  model TEXT NOT NULL DEFAULT '',
  provider TEXT NOT NULL DEFAULT '',
  session_id TEXT NOT NULL DEFAULT '',
  prompt_tokens INTEGER NOT NULL DEFAULT 0,
  completion_tokens INTEGER NOT NULL DEFAULT 0,
  cached_tokens INTEGER NOT NULL DEFAULT 0,
  latency_ms REAL NOT NULL DEFAULT 0,
  cost_usd REAL NOT NULL DEFAULT 0,
  ok INTEGER NOT NULL DEFAULT 1,
  error TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS idx_usage_ts ON usage_events(ts);
CREATE INDEX IF NOT EXISTS idx_usage_model ON usage_events(model);
"""


def default_db_path() -> Path:
    home = os.environ.get("B3_HOME")
    base = Path(home) if home else Path.home() / ".b3"
    return base / "usage.db"


@dataclass(frozen=True)
class Price:
    input_per_mtok: float = 0.0
    output_per_mtok: float = 0.0
    cached_per_mtok: float | None = None


def load_prices(path: str | Path | None = None) -> dict[str, Price]:
    """Prices from a JSON file or B3_PRICES_JSON; {} when unset."""
    raw = ""
    if path:
        raw = Path(path).read_text(encoding="utf-8")
    elif os.environ.get("B3_PRICES_JSON"):
        raw = os.environ["B3_PRICES_JSON"]
    if not raw:
        return {}
    data = json.loads(raw)
    prices: dict[str, Price] = {}
    for model, spec in data.items():
        if isinstance(spec, (list, tuple)):
            spec = {"input_per_mtok": spec[0], "output_per_mtok": spec[1] if len(spec) > 1 else 0}
        prices[str(model)] = Price(float(spec.get("input_per_mtok", 0)),
                                   float(spec.get("output_per_mtok", 0)),
                                   spec.get("cached_per_mtok"))
    return prices


def estimate_cost(model: str, prompt_tokens: int, completion_tokens: int,
                  cached_tokens: int = 0, prices: dict[str, Price] | None = None) -> float | None:
    price = (prices or {}).get(model)
    if price is None:
        return None
    cached = min(max(cached_tokens, 0), max(prompt_tokens, 0))
    fresh = max(prompt_tokens, 0) - cached
    cached_rate = price.cached_per_mtok if price.cached_per_mtok is not None else price.input_per_mtok
    return round((fresh * price.input_per_mtok + cached * cached_rate +
                  max(completion_tokens, 0) * price.output_per_mtok) / 1_000_000, 8)


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    rank = min(len(ordered) - 1, max(0, int(round(pct / 100 * (len(ordered) - 1)))))
    return round(ordered[rank], 3)


class UsageStore:
    def __init__(self, path: str | Path | None = None, prices: dict[str, Price] | None = None):
        self.path = Path(path) if path else default_db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.prices = prices if prices is not None else load_prices()
        self._db = sqlite3.connect(str(self.path))
        self._db.row_factory = sqlite3.Row
        self._db.executescript(SCHEMA)
        self._db.commit()

    def close(self) -> None:
        self._db.close()

    def __enter__(self) -> "UsageStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def record(self, model: str = "", provider: str = "", session_id: str = "",
               prompt_tokens: int = 0, completion_tokens: int = 0, cached_tokens: int = 0,
               latency_ms: float = 0.0, ok: bool = True, error: str = "",
               usage: dict | None = None, ts: float | None = None) -> float:
        if usage:
            prompt_tokens = int(usage.get("prompt_tokens") or usage.get("input_tokens") or prompt_tokens)
            completion_tokens = int(usage.get("completion_tokens") or usage.get("output_tokens") or completion_tokens)
            details = usage.get("prompt_tokens_details") or {}
            cached_tokens = int(usage.get("cached_tokens") or details.get("cached_tokens") or cached_tokens)
        cost = estimate_cost(model, prompt_tokens, completion_tokens, cached_tokens, self.prices)
        self._db.execute(
            "INSERT INTO usage_events(ts,model,provider,session_id,prompt_tokens,"
            "completion_tokens,cached_tokens,latency_ms,cost_usd,ok,error) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?)",
            (ts if ts is not None else time.time(), model, provider, session_id,
             int(prompt_tokens), int(completion_tokens), int(cached_tokens),
             float(latency_ms), cost or 0.0, 1 if ok else 0, error[:500]))
        self._db.commit()
        return cost or 0.0

    def summary(self, days: float | None = 30, model: str | None = None) -> dict:
        clauses, params = [], []
        if days is not None:
            clauses.append("ts >= ?")
            params.append(time.time() - days * 86400)
        if model:
            clauses.append("model = ?")
            params.append(model)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self._db.execute(f"SELECT * FROM usage_events{where}", params).fetchall()
        latencies = [float(r["latency_ms"]) for r in rows if r["latency_ms"]]
        by_model: dict[str, dict] = {}
        unpriced: set[str] = set()
        for r in rows:
            entry = by_model.setdefault(r["model"] or "(unknown)",
                {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "cost_usd": 0.0, "errors": 0})
            entry["calls"] += 1
            entry["prompt_tokens"] += r["prompt_tokens"]
            entry["completion_tokens"] += r["completion_tokens"]
            entry["cost_usd"] = round(entry["cost_usd"] + r["cost_usd"], 8)
            entry["errors"] += 0 if r["ok"] else 1
            if r["model"] and r["model"] not in self.prices:
                unpriced.add(r["model"])
        return {
            "days": days,
            "calls": len(rows),
            "errors": sum(0 if r["ok"] else 1 for r in rows),
            "prompt_tokens": sum(r["prompt_tokens"] for r in rows),
            "completion_tokens": sum(r["completion_tokens"] for r in rows),
            "cached_tokens": sum(r["cached_tokens"] for r in rows),
            "cost_usd": round(sum(r["cost_usd"] for r in rows), 8),
            "latency_ms": {"mean": round(sum(latencies) / len(latencies), 3) if latencies else 0.0,
                           "p50": _percentile(latencies, 50), "p95": _percentile(latencies, 95)},
            "by_model": by_model,
            "unpriced_models": sorted(unpriced),
            "telemetry_upload": False,
        }

    def prune(self, older_than_days: float) -> int:
        cur = self._db.execute("DELETE FROM usage_events WHERE ts < ?",
                               (time.time() - older_than_days * 86400,))
        self._db.commit()
        return cur.rowcount


def format_summary(summary: dict) -> str:
    lat = summary["latency_ms"]
    lines = [f"usage (last {summary['days']} days, local only): "
             f"{summary['calls']} calls, {summary['errors']} errors, "
             f"{summary['prompt_tokens']} prompt + {summary['completion_tokens']} completion tokens, "
             f"est. cost ${summary['cost_usd']:.4f}, "
             f"latency mean/p50/p95 {lat['mean']}/{lat['p50']}/{lat['p95']} ms"]
    for model, e in sorted(summary["by_model"].items()):
        lines.append(f"  {model}: {e['calls']} calls, {e['prompt_tokens']}+{e['completion_tokens']} tok, ${e['cost_usd']:.4f}")
    if summary["unpriced_models"]:
        lines.append("  unpriced (cost unknown): " + ", ".join(summary["unpriced_models"]))
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="b3 usage", description="Show local B3 usage (no telemetry upload)")
    parser.add_argument("--days", type=float, default=30)
    parser.add_argument("--db")
    parser.add_argument("--prices", help="JSON price table file")
    parser.add_argument("--model")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--prune-days", type=float, help="delete events older than N days first")
    args = parser.parse_args(argv)
    with UsageStore(args.db, load_prices(args.prices)) as store:
        if args.prune_days:
            print(f"pruned {store.prune(args.prune_days)} old events")
        summary = store.summary(days=args.days, model=args.model)
    print(json.dumps(summary, indent=2) if args.json else format_summary(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())


# -- audit additions: generic events, redaction, health, local export --
import re as _re
import shutil as _shutil

_SECRET_PATTERNS = [
    _re.compile(r"(?i)(api[_-]?key|token|secret|password|authorization)(\s*[:=]\s*|\s+)(\S+)"),
    _re.compile(r"(?i)bearer\s+\S+"),
    _re.compile(r"sk-[A-Za-z0-9_-]{8,}"),
]


def redact(text: str) -> str:
    out = str(text)
    out = _SECRET_PATTERNS[0].sub(lambda m: m.group(1) + m.group(2) + "[redacted]", out)
    out = _SECRET_PATTERNS[1].sub("Bearer [redacted]", out)
    return _SECRET_PATTERNS[2].sub("[redacted]", out)


def redact_mapping(data: dict) -> dict:
    clean = {}
    for key, value in (data or {}).items():
        if _re.search(r"(?i)key|token|secret|password|authorization", str(key)):
            clean[key] = "[redacted]"
        elif isinstance(value, dict):
            clean[key] = redact_mapping(value)
        elif isinstance(value, str):
            clean[key] = redact(value)
        else:
            clean[key] = value
    return clean


class EventStore:
    """Local structured event log; stored redacted, exported only on
    explicit user request.  No emitter/upload path exists here."""

    def __init__(self, path=None):
        self.path = Path(path) if path else default_db_path()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._db = sqlite3.connect(str(self.path))
        self._db.row_factory = sqlite3.Row
        self._db.execute("CREATE TABLE IF NOT EXISTS events (id INTEGER PRIMARY KEY "
                         "AUTOINCREMENT, ts REAL NOT NULL, component TEXT NOT NULL, "
                         "level TEXT NOT NULL DEFAULT 'info', message TEXT NOT NULL, "
                         "fields TEXT NOT NULL DEFAULT '{}')")
        self._db.commit()

    def close(self):
        self._db.close()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def emit(self, component: str, message: str, level: str = "info", **fields) -> int:
        cur = self._db.execute(
            "INSERT INTO events(ts,component,level,message,fields) VALUES(?,?,?,?,?)",
            (time.time(), str(component), str(level), redact(message),
             json.dumps(redact_mapping(fields))))
        self._db.commit()
        return int(cur.lastrowid)

    def recent(self, component=None, level=None, limit: int = 50) -> list[dict]:
        clauses, params = [], []
        if component:
            clauses.append("component=?")
            params.append(component)
        if level:
            clauses.append("level=?")
            params.append(level)
        where = (" WHERE " + " AND ".join(clauses)) if clauses else ""
        rows = self._db.execute(f"SELECT * FROM events{where} ORDER BY id DESC LIMIT ?",
                                (*params, int(limit)))
        out = []
        for row in rows:
            data = dict(row)
            data["fields"] = json.loads(data["fields"] or "{}")
            out.append(data)
        return out

    def export_jsonl(self, path) -> int:
        rows = list(reversed(self.recent(limit=100000)))
        out = Path(path)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        return len(rows)


def health_check(path=None) -> dict:
    db_path = Path(path) if path else default_db_path()
    result = {"db": str(db_path), "exists": db_path.exists(), "integrity": "unknown",
              "writable": os.access(db_path.parent, os.W_OK) if db_path.parent.exists() else False,
              "free_disk_mb": None, "telemetry_upload": False}
    try:
        result["free_disk_mb"] = round(_shutil.disk_usage(db_path.parent).free / 1e6, 1)
    except OSError:
        pass
    if db_path.exists():
        try:
            conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            result["integrity"] = conn.execute("PRAGMA integrity_check").fetchone()[0]
            conn.close()
        except sqlite3.Error as exc:
            result["integrity"] = f"error: {exc}"
    result["ok"] = result["integrity"] in ("ok", "unknown") and result["writable"]
    return result


# --- Lane 7 parity: usage budget / export helpers (original B3 code) ---
def budget_status(summary, budget_usd=None):
    spent = float((summary or {}).get("cost_usd") or (summary or {}).get("total_cost_usd") or 0.0)
    if not budget_usd:
        return {"spent_usd": round(spent, 6), "budget_usd": None, "over_budget": False, "remaining_usd": None}
    budget = float(budget_usd)
    return {"spent_usd": round(spent, 6), "budget_usd": budget, "over_budget": spent > budget, "remaining_usd": round(budget - spent, 6), "percent_used": round(100.0 * spent / budget, 1) if budget else 0.0}

def usage_export(summary, budget_usd=None):
    data = dict(summary or {})
    data["budget"] = budget_status(data, budget_usd)
    return json.dumps(redact_mapping(data), indent=2, sort_keys=True, default=str)
