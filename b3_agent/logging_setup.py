"""Rotating, structured, redacted file logging for B3.

Two files in the B3 data directory (or a caller-supplied directory):
  agent.log   INFO and above, one JSON object per line
  errors.log  WARNING and above, same format
Both rotate by size. Every record is passed through secret redaction
before it reaches disk. Standard library only; original code.
"""
from __future__ import annotations

import json
import logging
import logging.handlers
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable, Optional

from .security import RedactingFilter, audit_path, redact_secrets, redact_value

__all__ = ["JsonFormatter", "RedactingFormatter", "setup_logging",
           "shutdown_logging", "get_logger", "log_paths"]

_HANDLER_PREFIX = "b3-"
_EXTRA_FIELDS = ("event", "tool", "session_id", "decision", "risk", "model")
_configured_dir: Optional[Path] = None


class JsonFormatter(logging.Formatter):
    """One JSON object per record, secrets redacted."""

    def __init__(self, extra_values: Iterable[str] = ()):
        super().__init__()
        self._extras = tuple(extra_values)

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.fromtimestamp(record.created, timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "logger": record.name,
            "msg": redact_secrets(record.getMessage(), self._extras),
        }
        for field_name in _EXTRA_FIELDS:
            if hasattr(record, field_name):
                payload[field_name] = redact_value(getattr(record, field_name), self._extras)
        if record.exc_info and record.exc_info[0] is not None:
            payload["exc"] = redact_secrets(self.formatException(record.exc_info), self._extras)
        return json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)


class RedactingFormatter(logging.Formatter):
    """Plain-text formatter that scrubs secrets (for console output)."""

    def __init__(self, fmt: Optional[str] = None, extra_values: Iterable[str] = ()):
        super().__init__(fmt or "%(asctime)s %(levelname)s %(name)s: %(message)s")
        self._extras = tuple(extra_values)

    def format(self, record: logging.LogRecord) -> str:
        return redact_secrets(super().format(record), self._extras)


def log_paths(data_dir: str | Path | None = None) -> dict[str, Path]:
    base = Path(data_dir).expanduser() if data_dir is not None else audit_path().parent
    return {"agent": base / "agent.log", "errors": base / "errors.log"}


def _make_handler(path: Path, level: int, max_bytes: int, backup_count: int,
                  extras: tuple[str, ...]) -> logging.Handler:
    handler = logging.handlers.RotatingFileHandler(
        path, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8")
    handler.setLevel(level)
    handler.setFormatter(JsonFormatter(extras))
    handler.addFilter(RedactingFilter(extras))
    handler.set_name(_HANDLER_PREFIX + path.stem)
    try:
        os.chmod(path, 0o600)
    except OSError:
        pass
    return handler


def setup_logging(data_dir: str | Path | None = None, *,
                  level: int = logging.INFO, console: bool = False,
                  max_bytes: int = 1_000_000, backup_count: int = 3,
                  extra_values: Iterable[str] = (),
                  force: bool = False) -> dict[str, Path]:
    """Configure B3 file logging. Idempotent unless force=True.

    Returns the log file paths. Safe to call from CLI startup; a second
    call for the same directory does nothing.
    """
    global _configured_dir
    paths = log_paths(data_dir)
    base = paths["agent"].parent
    root = logging.getLogger("b3")
    if _configured_dir == base and not force:
        return paths
    shutdown_logging()
    base.mkdir(parents=True, exist_ok=True)
    extras = tuple(extra_values)
    root.setLevel(level)
    root.propagate = False
    root.addHandler(_make_handler(paths["agent"], level, max_bytes, backup_count, extras))
    root.addHandler(_make_handler(paths["errors"], logging.WARNING,
                                   max_bytes, backup_count, extras))
    if console:
        stream = logging.StreamHandler(sys.stderr)
        stream.setLevel(level)
        stream.setFormatter(RedactingFormatter(extra_values=extras))
        stream.set_name(_HANDLER_PREFIX + "console")
        root.addHandler(stream)
    _configured_dir = base
    return paths


def shutdown_logging() -> None:
    """Remove and close only the handlers setup_logging installed."""
    global _configured_dir
    root = logging.getLogger("b3")
    for handler in list(root.handlers):
        if (handler.get_name() or "").startswith(_HANDLER_PREFIX):
            root.removeHandler(handler)
            try:
                handler.close()
            except Exception:
                pass
    _configured_dir = None


def get_logger(name: str = "b3") -> logging.Logger:
    """Logger under the b3 namespace, e.g. get_logger('b3.tools')."""
    if name != "b3" and not name.startswith("b3."):
        name = f"b3.{name}"
    return logging.getLogger(name)
