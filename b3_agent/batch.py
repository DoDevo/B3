"""Resumable batch prompt runner for B3 (original, stdlib only).

Input is JSONL/JSON of {id, prompt, metadata?} or plain-text lines.
Results append to a JSONL output; a small JSON checkpoint records the
input fingerprint and completed ids, so an interrupted run resumes by
skipping finished items instead of re-billing them.  Checkpoint and
output writes are flushed per item.  Failures are recorded per item and
do not abort the batch unless fail_fast is set; failed ids are retried
on resume only when retry_failed=True.

Integration note for the CLI lane: `b3 batch <input> --out out.jsonl
[--checkpoint ckpt.json] [--mock] [--limit N] [--retry-failed]` should
delegate to main() here.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Iterable

from .evals import ApiResponder, MockResponder, _normalise

Responder = Callable[[str], Any]


@dataclass
class BatchItem:
    id: str
    prompt: str
    metadata: dict = field(default_factory=dict)


def load_items(path: str | Path) -> list[BatchItem]:
    text = Path(path).read_text(encoding="utf-8")
    items: list[BatchItem] = []
    stripped = text.strip()
    rows: list[Any] = []
    if stripped.startswith("["):
        rows = json.loads(stripped)
    else:
        for line in text.splitlines():
            line = line.strip()
            if not line:
                continue
            rows.append(json.loads(line) if line.startswith("{") else {"prompt": line})
    for i, row in enumerate(rows):
        if isinstance(row, str):
            row = {"prompt": row}
        prompt = str(row.get("prompt") or row.get("input") or "").strip()
        if not prompt:
            raise ValueError(f"batch item {i}: non-empty prompt required")
        items.append(BatchItem(str(row.get("id") or f"item-{i + 1}"), prompt,
                               dict(row.get("metadata") or {})))
    ids = [it.id for it in items]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate batch item ids")
    return items


def fingerprint(items: Iterable[BatchItem]) -> str:
    digest = hashlib.sha256()
    for item in items:
        digest.update(item.id.encode())
        digest.update(b"\0")
        digest.update(item.prompt.encode())
        digest.update(b"\0")
    return digest.hexdigest()


class Checkpoint:
    """Atomic JSON checkpoint: fingerprint + completed/failed ids."""

    def __init__(self, path: str | Path, expected_fingerprint: str = ""):
        self.path = Path(path)
        self.fingerprint = expected_fingerprint
        self.completed: list[str] = []
        self.failed: list[str] = []
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            if expected_fingerprint and data.get("fingerprint") not in ("", expected_fingerprint):
                raise ValueError("checkpoint belongs to a different batch input; "
                                 "use a new checkpoint/output or delete it")
            self.fingerprint = data.get("fingerprint", expected_fingerprint)
            self.completed = list(data.get("completed", []))
            self.failed = list(data.get("failed", []))

    def save(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        tmp.write_text(json.dumps({"fingerprint": self.fingerprint,
                                   "completed": self.completed,
                                   "failed": self.failed}, indent=2) + "\n", encoding="utf-8")
        os.replace(tmp, self.path)

    def mark(self, item_id: str, ok: bool) -> None:
        for lst in (self.completed, self.failed):
            if item_id in lst:
                lst.remove(item_id)
        (self.completed if ok else self.failed).append(item_id)
        self.save()


def _done_ids_from_output(path: Path) -> set[str]:
    """Recover completed ids from existing output if checkpoint was lost."""
    done: set[str] = set()
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if row.get("status") == "ok" and row.get("id"):
                done.add(str(row["id"]))
    return done


def run_batch(items: list[BatchItem], responder: Responder, out_path: str | Path,
              checkpoint_path: str | Path | None = None, limit: int | None = None,
              retry_failed: bool = False, fail_fast: bool = False,
              delay_s: float = 0.0) -> dict:
    out = Path(out_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    ckpt = Checkpoint(checkpoint_path or str(out) + ".checkpoint.json", fingerprint(items))
    skip = set(ckpt.completed) | _done_ids_from_output(out)
    if not retry_failed:
        skip |= set(ckpt.failed)
    summary = {"total": len(items), "skipped": 0, "ok": 0, "failed": 0}
    attempted = 0
    with out.open("a", encoding="utf-8") as sink:
        for item in items:
            if item.id in skip:
                summary["skipped"] += 1
                continue
            if limit is not None and attempted >= limit:
                break
            attempted += 1
            started = time.perf_counter()
            try:
                text, usage = _normalise(responder(item.prompt))
                row = {"id": item.id, "status": "ok", "prompt": item.prompt,
                       "response": text, "usage": usage, "metadata": item.metadata}
                ok = True
            except Exception as exc:
                row = {"id": item.id, "status": "error", "prompt": item.prompt,
                       "response": "", "error": f"{type(exc).__name__}: {exc}",
                       "metadata": item.metadata}
                ok = False
            row["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
            sink.write(json.dumps(row, ensure_ascii=False) + "\n")
            sink.flush()
            ckpt.mark(item.id, ok)
            summary["ok" if ok else "failed"] += 1
            if not ok and fail_fast:
                break
            if delay_s:
                time.sleep(delay_s)
    summary["remaining"] = summary["total"] - summary["skipped"] - summary["ok"] - summary["failed"]
    summary["checkpoint"] = str(ckpt.path)
    summary["output"] = str(out)
    return summary


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="b3 batch", description="Run prompts in batch, resumably")
    parser.add_argument("input")
    parser.add_argument("--out", required=True)
    parser.add_argument("--checkpoint")
    parser.add_argument("--mock", action="store_true")
    parser.add_argument("--mock-answer", default="mock response")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--retry-failed", action="store_true")
    parser.add_argument("--fail-fast", action="store_true")
    parser.add_argument("--delay", type=float, default=0.0, help="seconds between items")
    args = parser.parse_args(argv)
    responder: Responder = MockResponder(default=args.mock_answer) if args.mock else ApiResponder()
    summary = run_batch(load_items(args.input), responder, args.out, args.checkpoint,
                        limit=args.limit, retry_failed=args.retry_failed,
                        fail_fast=args.fail_fast, delay_s=args.delay)
    print(json.dumps(summary, indent=2))
    return 1 if summary["failed"] else 0


if __name__ == "__main__":
    raise SystemExit(main())


# -- audit additions: output statistics + concurrent runner --
def batch_stats(out_path) -> dict:
    path = Path(out_path)
    rows = []
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            try:
                rows.append(json.loads(line))
            except ValueError:
                rows.append({"status": "error", "error": "ValueError: bad json"})
    lat = sorted(float(r["latency_ms"]) for r in rows if r.get("latency_ms") is not None)
    errors = {}
    for row in rows:
        if row.get("status") != "ok":
            kind = str(row.get("error", "unknown")).split(":", 1)[0]
            errors[kind] = errors.get(kind, 0) + 1
    return {"rows": len(rows), "ok": sum(1 for r in rows if r.get("status") == "ok"),
            "failed": sum(1 for r in rows if r.get("status") != "ok"),
            "prompt_tokens": sum(int((r.get("usage") or {}).get("prompt_tokens") or 0) for r in rows),
            "completion_tokens": sum(int((r.get("usage") or {}).get("completion_tokens") or 0) for r in rows),
            "mean_latency_ms": round(sum(lat) / len(lat), 3) if lat else 0.0,
            "p95_latency_ms": lat[min(len(lat) - 1, int(0.95 * len(lat)))] if lat else 0.0,
            "errors_by_type": errors}


def _run_one(args_tuple):
    item, responder = args_tuple
    started = time.perf_counter()
    try:
        text, usage = _normalise(responder(item.prompt))
        row = {"id": item.id, "status": "ok", "prompt": item.prompt, "response": text,
               "usage": usage, "metadata": item.metadata}
        ok = True
    except Exception as exc:
        row = {"id": item.id, "status": "error", "prompt": item.prompt, "response": "",
               "error": f"{type(exc).__name__}: {exc}", "metadata": item.metadata}
        ok = False
    row["latency_ms"] = round((time.perf_counter() - started) * 1000, 3)
    return row, ok


def run_batch_concurrent(items, responder, out_path, checkpoint_path=None,
                         workers: int = 4, retry_failed: bool = False) -> dict:
            from concurrent.futures import ThreadPoolExecutor, as_completed
            workers = max(1, int(workers))
            out = Path(out_path)
            out.parent.mkdir(parents=True, exist_ok=True)
            ckpt = Checkpoint(checkpoint_path or str(out) + ".checkpoint.json", fingerprint(items))
            skip = set(ckpt.completed) | _done_ids_from_output(out)
            if not retry_failed:
                skip = skip | set(ckpt.failed)
            todo = [item for item in items if item.id not in skip]
            summary = {"total": len(items), "skipped": len(items) - len(todo), "ok": 0, "failed": 0}
            with out.open("a", encoding="utf-8") as sink:
                with ThreadPoolExecutor(workers) as pool:
                    futures = [pool.submit(_run_one, (item, responder)) for item in todo]
                    for future in as_completed(futures):
                        row, ok = future.result()
                        sink.write(json.dumps(row, ensure_ascii=False) + "\n")
                        sink.flush()
                        ckpt.mark(row["id"], ok)
                        summary["ok" if ok else "failed"] += 1
            summary["remaining"] = 0
            summary["checkpoint"] = str(ckpt.path)
            summary["output"] = str(out)
            return summary


# --- Lane 7 parity: batch dry-run / progress (original B3 code) ---
def batch_progress(total, done, failed=0):
    total = max(0, int(total or 0))
    done = max(0, min(int(done or 0), total)) if total else 0
    return {"total": total, "done": done, "failed": int(failed or 0), "remaining": total - done, "percent": round(100.0 * done / total, 1) if total else 100.0}

def dry_run_batch(items, limit=None):
    rows = list(items or [])
    if limit:
        rows = rows[:max(0, int(limit))]
    ids = [str(item.get("id")) if isinstance(item, dict) else str(getattr(item, "id", i)) for i, item in enumerate(rows)]
    return {"dry_run": True, "count": len(rows), "ids": ids, "progress": batch_progress(len(rows), 0)}
