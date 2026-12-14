"""Language-server style diagnostics for B3, stdlib only.

This is deliberately not a full LSP client.  B3 needs one thing from the
editor world after it edits a file: "did that introduce problems, and
where?"  So this module runs configured linters/compilers (never through
a shell), parses their output into one ``Diagnostic`` shape, and can
render that shape three ways:

* human/agent text (``format_diagnostics``),
* LSP ``textDocument/publishDiagnostics`` params (``publish_params``),
* a delta against a pre-edit baseline (``DiagnosticsService.snapshot``
  then ``new_since_snapshot``), so pre-existing problems stay quiet.

Defaults need no configuration: Python files always get an in-process
syntax check, and ruff/pyflakes/flake8/mypy, eslint, tsc, gcc/g++,
go vet and shellcheck are used when found on PATH.  Custom checkers come
from a dict/list, a JSON file, or the ``B3_LSP_CHECKERS`` environment
variable, e.g.::

    {"checkers": [{"name": "mine", "extensions": [".py"],
                   "command": ["my-linter", "--json", "{file}"]}]}

``{file}``, ``{files}`` and ``{cwd}`` placeholders are substituted in the
command argv; with no placeholder the file is appended.  Run manually
with ``python -m b3_agent.lsp path/to/file.py`` (exit 1 on errors).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

SEVERITY_RANK = {"error": 0, "warning": 1, "information": 2, "hint": 3}
LSP_SEVERITY = {"error": 1, "warning": 2, "information": 3, "hint": 4}

LANGUAGE_IDS = {
    ".py": "python", ".pyi": "python", ".js": "javascript",
    ".mjs": "javascript", ".cjs": "javascript", ".jsx": "javascriptreact",
    ".ts": "typescript", ".tsx": "typescriptreact", ".go": "go",
    ".rs": "rust", ".c": "c", ".h": "c", ".cpp": "cpp", ".cc": "cpp",
    ".hpp": "cpp", ".java": "java", ".rb": "ruby", ".php": "php",
    ".sh": "shellscript", ".bash": "shellscript", ".zsh": "shellscript",
    ".json": "json", ".md": "markdown", ".toml": "toml", ".yaml": "yaml",
    ".yml": "yaml", ".html": "html", ".css": "css", ".lua": "lua",
}


def normalize_severity(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text in ("error", "fatal", "err", "e", "1"):
        return "error"
    if text in ("warning", "warn", "w", "2"):
        return "warning"
    if text in ("hint", "4"):
        return "hint"
    if text in ("information", "info", "note", "3", "i"):
        return "information"
    return "warning"


def language_id_for(path: str) -> str:
    return LANGUAGE_IDS.get(Path(path).suffix.lower(), "plaintext")


def uri_for_path(path: str) -> str:
    return Path(path).expanduser().resolve().as_uri()


@dataclass(frozen=True)
class Diagnostic:
    """One problem.  Line/column are 1-based, as tools report them."""

    path: str
    line: int = 1
    column: int = 1
    message: str = ""
    severity: str = "error"
    source: str = ""
    code: str = ""
    end_line: int = 0
    end_column: int = 0

    def __post_init__(self):
        object.__setattr__(self, "line", max(1, int(self.line or 1)))
        object.__setattr__(self, "column", max(1, int(self.column or 1)))
        object.__setattr__(self, "severity", normalize_severity(self.severity))

    @property
    def key(self) -> Tuple[Any, ...]:
        return (os.path.abspath(self.path), self.line, self.column,
                self.severity, self.message, self.code)

    def sort_key(self):
        return (self.path, self.line, self.column,
                SEVERITY_RANK.get(self.severity, 9), self.message)

    def format(self, root: Optional[str] = None) -> str:
        path = self.path
        if root:
            try:
                path = os.path.relpath(path, root)
            except ValueError:
                pass
        code = f" [{self.code}]" if self.code else ""
        source = f" ({self.source})" if self.source else ""
        return (f"{path}:{self.line}:{self.column}: "
                f"{self.severity}: {self.message}{code}{source}")

    def to_lsp(self) -> Dict[str, Any]:
        """LSP Diagnostic object (0-based range) for publishDiagnostics."""
        end_line = self.end_line or self.line
        end_column = self.end_column or (self.column + 1)
        result: Dict[str, Any] = {
            "range": {
                "start": {"line": self.line - 1, "character": self.column - 1},
                "end": {"line": max(self.line, end_line) - 1,
                        "character": max(0, end_column - 1)},
            },
            "severity": LSP_SEVERITY[self.severity],
            "message": self.message,
        }
        if self.source:
            result["source"] = self.source
        if self.code:
            result["code"] = self.code
        return result

    def to_dict(self) -> Dict[str, Any]:
        return {"path": self.path, "line": self.line, "column": self.column,
                "endLine": self.end_line or self.line,
                "endColumn": self.end_column or self.column + 1,
                "severity": self.severity, "message": self.message,
                "source": self.source, "code": self.code}


@dataclass
class Checker:
    name: str
    command: Tuple[str, ...] = ()
    extensions: Tuple[str, ...] = ()
    parser: str = "auto"  # auto | text | json
    builtin: str = ""  # "python-syntax" runs in-process, no subprocess
    enabled: bool = True
    timeout: Optional[float] = None

    def applies(self, path: str) -> bool:
        if not self.enabled:
            return False
        if not self.extensions:
            return True
        return Path(path).suffix.lower() in self.extensions

    @property
    def available(self) -> bool:
        if self.builtin:
            return True
        return bool(self.command) and shutil.which(self.command[0]) is not None

    def argv(self, path: str, cwd: str) -> List[str]:
        argv: List[str] = []
        used_file = False
        for token in self.command:
            if token == "{files}":
                argv.append(path)
                used_file = True
            elif "{file}" in token or "{cwd}" in token:
                argv.append(token.replace("{file}", path).replace("{cwd}", cwd))
                used_file = used_file or "{file}" in token
            else:
                argv.append(token)
        if not used_file:
            argv.append(path)
        return argv

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "Checker":
        command = data.get("command") or data.get("cmd") or []
        if isinstance(command, str):
            command = shlex.split(command, posix=os.name != "nt")
        extensions = data.get("extensions") or data.get("exts") or []
        if isinstance(extensions, str):
            extensions = [extensions]
        normalized = tuple(
            (e if e.startswith(".") else "." + e).lower() for e in extensions)
        return cls(
            name=str(data.get("name") or (command[0] if command else "checker")),
            command=tuple(str(c) for c in command),
            extensions=normalized,
            parser=str(data.get("parser") or "auto"),
            builtin=str(data.get("builtin") or ""),
            enabled=bool(data.get("enabled", True)),
            timeout=data.get("timeout"),
        )


def default_checkers() -> List[Checker]:
    """Built-in syntax check plus well-known tools found on PATH."""
    candidates = [
        Checker("python-syntax", extensions=(".py", ".pyi"),
                builtin="python-syntax"),
        Checker("ruff", ("ruff", "check", "--output-format=json", "{file}"),
                (".py", ".pyi"), parser="json"),
        Checker("pyflakes", ("pyflakes", "{file}"), (".py", ".pyi")),
        Checker("flake8", ("flake8", "{file}"), (".py", ".pyi")),
        Checker("mypy", ("mypy", "--no-error-summary", "{file}"),
                (".py", ".pyi")),
        Checker("eslint", ("eslint", "--format", "json", "{file}"),
                (".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx"), parser="json"),
        Checker("tsc", ("tsc", "--noEmit", "--pretty", "false", "{file}"),
                (".ts", ".tsx")),
        Checker("gcc", ("gcc", "-fsyntax-only", "{file}"), (".c", ".h")),
        Checker("g++", ("g++", "-fsyntax-only", "{file}"),
                (".cpp", ".cc", ".cxx", ".hpp")),
        Checker("go vet", ("go", "vet", "{file}"), (".go",)),
        Checker("shellcheck", ("shellcheck", "-f", "gcc", "{file}"),
                (".sh", ".bash", ".zsh")),
        Checker("ruby", ("ruby", "-c", "{file}"), (".rb",)),
    ]
    # Avoid triple-reporting Python: prefer ruff, then pyflakes, then flake8.
    chosen: List[Checker] = []
    python_linter_seen = False
    for checker in candidates:
        if checker.name in ("ruff", "pyflakes", "flake8"):
            if python_linter_seen or not checker.available:
                continue
            python_linter_seen = True
        if checker.available:
            chosen.append(checker)
    return chosen


def load_checkers(source: Any = None) -> List[Checker]:
    """Checkers from a list/dict, JSON text/file, env var, or defaults."""
    if source is None:
        env = os.environ.get("B3_LSP_CHECKERS", "").strip()
        if env:
            source = env
        else:
            return default_checkers()
    if isinstance(source, (list, tuple)) and source and isinstance(source[0], Checker):
        return list(source)
    if isinstance(source, str):
        text = source.strip()
        if not text.startswith(("[", "{")) and os.path.isfile(text):
            text = Path(text).read_text(encoding="utf-8")
        source = json.loads(text)
    if isinstance(source, dict):
        for key in ("checkers", "diagnostics", "lsp"):
            if key in source:
                source = source[key]
                break
        else:
            source = [source]
    if isinstance(source, dict):  # {"lsp": {"checkers": [...]}}
        source = source.get("checkers") or []
    checkers = []
    for item in source or []:
        if isinstance(item, Checker):
            checkers.append(item)
        elif isinstance(item, dict):
            checkers.append(Checker.from_dict(item))
    return checkers


# -- parsing ---------------------------------------------------------------
_TSC = re.compile(r"^(?P<path>.+?)\((?P<line>\d+),(?P<col>\d+)\): "
                  r"(?P<sev>error|warning) (?P<code>TS\d+): (?P<msg>.+)$")
_GCC = re.compile(r"^(?P<path>.+?):(?P<line>\d+):(?P<col>\d+): "
                  r"(?P<sev>fatal error|error|warning|note): (?P<msg>.+)$")
_CODED = re.compile(r"^(?P<path>.+?):(?P<line>\d+):(?P<col>\d+): "
                    r"(?P<code>[A-Z]+\d+) (?P<msg>.+)$")
_LINE_SEV = re.compile(r"^(?P<path>.+?):(?P<line>\d+): "
                       r"(?P<sev>error|warning|note): (?P<msg>.+)$")
_PLAIN = re.compile(r"^(?P<path>.+?):(?P<line>\d+):(?P<col>\d+):? "
                    r"(?P<msg>.+)$")
_PY_FILE = re.compile(r'^\s*File "(?P<path>.+)", line (?P<line>\d+)')
_PY_ERR = re.compile(r"^(?P<kind>\w*(?:Syntax|Indentation|Tab)Error): "
                     r"(?P<msg>.+)$")


def _from_json_items(items: Any, source: str, default_path: str) -> List[Diagnostic]:
    found: List[Diagnostic] = []
    if isinstance(items, dict):
        items = items.get("diagnostics") or items.get("results") or [items]
    for item in items or []:
        if not isinstance(item, dict):
            continue
        if "messages" in item:  # eslint shape
            for msg in item.get("messages") or []:
                found.append(Diagnostic(
                    path=str(item.get("filePath") or default_path),
                    line=msg.get("line") or 1, column=msg.get("column") or 1,
                    end_line=msg.get("endLine") or 0,
                    end_column=msg.get("endColumn") or 0,
                    severity="error" if msg.get("severity") == 2 else "warning",
                    message=str(msg.get("message") or ""), source=source,
                    code=str(msg.get("ruleId") or "")))
            continue
        location = item.get("location") or {}
        end = item.get("end_location") or {}
        found.append(Diagnostic(
            path=str(item.get("filename") or item.get("path")
                     or item.get("file") or default_path),
            line=item.get("line") or location.get("row") or 1,
            column=item.get("column") or location.get("column") or 1,
            end_line=end.get("row") or 0, end_column=end.get("column") or 0,
            severity=item.get("severity") or "warning",
            message=str(item.get("message") or item.get("text") or ""),
            source=source,
            code=str(item.get("code") or item.get("rule") or "")))
    return [d for d in found if d.message]


def parse_diagnostics(text: str, source: str = "",
                      default_path: str = "", parser: str = "auto") -> List[Diagnostic]:
    """Parse linter/compiler output (JSON or text) into Diagnostics."""
    text = (text or "").strip()
    if not text:
        return []
    if parser in ("auto", "json") and text[:1] in "[{":
        try:
            return _from_json_items(json.loads(text), source, default_path)
        except ValueError:
            if parser == "json":
                return []
    found: List[Diagnostic] = []
    py_path, py_line = "", 1
    for raw in text.splitlines():
        line = raw.rstrip()
        if not line.strip():
            continue
        match = _PY_FILE.match(line)
        if match:
            py_path, py_line = match.group("path"), int(match.group("line"))
            continue
        match = _PY_ERR.match(line.strip())
        if match and py_path:
            found.append(Diagnostic(py_path, py_line, 1,
                                    match.group("msg"), "error", source,
                                    match.group("kind")))
            py_path = ""
            continue
        for pattern in (_TSC, _GCC, _CODED, _LINE_SEV, _PLAIN):
            match = pattern.match(line.strip())
            if match:
                groups = match.groupdict()
                found.append(Diagnostic(
                    path=groups.get("path") or default_path,
                    line=int(groups.get("line") or 1),
                    column=int(groups.get("col") or 1),
                    message=groups.get("msg") or "",
                    severity=groups.get("sev") or "warning",
                    source=source, code=groups.get("code") or ""))
                break
    return found


def python_syntax_diagnostics(path: str) -> List[Diagnostic]:
    """In-process compile check; writes no .pyc and runs no code."""
    try:
        source = Path(path).read_bytes()
    except OSError as exc:
        return [Diagnostic(path, 1, 1, f"cannot read file: {exc}",
                           "error", "python-syntax")]
    try:
        compile(source, path, "exec", dont_inherit=True)
    except SyntaxError as exc:
        return [Diagnostic(path, exc.lineno or 1, exc.offset or 1,
                           exc.msg or str(exc), "error", "python-syntax",
                           type(exc).__name__, exc.end_lineno or 0,
                           exc.end_offset or 0)]
    except ValueError as exc:  # e.g. null bytes in source
        return [Diagnostic(path, 1, 1, str(exc), "error", "python-syntax")]
    return []


# -- running -----------------------------------------------------------------
def _normalize_result(result: Any) -> Tuple[str, str, int]:
    if result is None:
        return "", "", 0
    if isinstance(result, str):
        return result, "", 0
    if isinstance(result, dict):
        return (str(result.get("stdout") or ""),
                str(result.get("stderr") or ""),
                int(result.get("returncode") or 0))
    if isinstance(result, (tuple, list)):
        values = list(result) + ["", "", 0]
        return str(values[0] or ""), str(values[1] or ""), int(values[2] or 0)
    return (str(getattr(result, "stdout", "") or ""),
            str(getattr(result, "stderr", "") or ""),
            int(getattr(result, "returncode", 0) or 0))


def _default_runner(argv, cwd, timeout):
    return subprocess.run(argv, cwd=cwd, timeout=timeout, shell=False,
                          capture_output=True, text=True,
                          encoding="utf-8", errors="replace")


class DiagnosticsService:
    """Run checkers over files, with an optional pre-edit baseline."""

    def __init__(self, checkers: Any = None, cwd: Optional[str] = None,
                 timeout: float = 30.0, runner: Optional[Callable] = None):
        self.checkers = load_checkers(checkers)
        self.cwd = cwd or os.getcwd()
        self.timeout = timeout
        self.runner = runner or _default_runner
        self.baseline: set = set()
        self.notes: List[str] = []

    def check(self, paths: Iterable[str]) -> List[Diagnostic]:
        self.notes = []
        found: List[Diagnostic] = []
        for path in paths:
            found.extend(self.check_file(path))
        unique = {d.key: d for d in found}
        return sorted(unique.values(), key=lambda d: d.sort_key())

    def check_file(self, path: str) -> List[Diagnostic]:
        path = str(path)
        found: List[Diagnostic] = []
        for checker in self.checkers:
            if not checker.applies(path):
                continue
            if checker.builtin == "python-syntax":
                found.extend(python_syntax_diagnostics(path))
                continue
            if not checker.command:
                continue
            if shutil.which(checker.command[0]) is None and self.runner is _default_runner:
                self.notes.append(f"{checker.name}: not found on PATH, skipped")
                continue
            argv = checker.argv(path, self.cwd)
            try:
                result = self.runner(argv, self.cwd,
                                     checker.timeout or self.timeout)
            except subprocess.TimeoutExpired:
                found.append(Diagnostic(path, 1, 1,
                                        f"{checker.name} timed out",
                                        "warning", checker.name))
                continue
            except OSError as exc:
                self.notes.append(f"{checker.name}: could not run ({exc})")
                continue
            stdout, stderr, _code = _normalize_result(result)
            parsed = parse_diagnostics(stdout, checker.name, path,
                                       checker.parser)
            if not parsed and stderr.strip():
                parsed = parse_diagnostics(stderr, checker.name, path,
                                           checker.parser)
            found.extend(parsed)
        unique = {d.key: d for d in found}
        return sorted(unique.values(), key=lambda d: d.sort_key())

    def snapshot(self, paths: Iterable[str]) -> List[Diagnostic]:
        """Record current diagnostics as the baseline; returns them."""
        current = self.check(paths)
        self.baseline = {d.key for d in current}
        return current

    def new_since_snapshot(self, paths: Iterable[str],
                           baseline: Optional[Iterable] = None) -> List[Diagnostic]:
        """Diagnostics present now that were not in the baseline."""
        known = set(self.baseline if baseline is None else baseline)
        return [d for d in self.check(paths) if d.key not in known]

    def publish_params(self, path: str,
                       diagnostics: Optional[Sequence[Diagnostic]] = None) -> Dict[str, Any]:
        """Params for an LSP textDocument/publishDiagnostics notification."""
        if diagnostics is None:
            diagnostics = self.check_file(path)
        target = os.path.abspath(path)
        own = [d for d in diagnostics if os.path.abspath(d.path) == target]
        return {"uri": uri_for_path(path),
                "diagnostics": [d.to_lsp() for d in own]}


def run_checkers(paths: Iterable[str], checkers: Any = None,
                 cwd: Optional[str] = None, timeout: float = 30.0,
                 runner: Optional[Callable] = None) -> List[Diagnostic]:
    return DiagnosticsService(checkers, cwd, timeout, runner).check(paths)


def summarize(diagnostics: Sequence[Diagnostic]) -> Dict[str, int]:
    counts = {"error": 0, "warning": 0, "information": 0, "hint": 0}
    for diag in diagnostics:
        counts[diag.severity] = counts.get(diag.severity, 0) + 1
    return counts


def format_diagnostics(diagnostics: Sequence[Diagnostic], limit: int = 50,
                       root: Optional[str] = None) -> str:
    """Compact text block suitable for feeding back to the agent."""
    if not diagnostics:
        return "No diagnostics."
    counts = summarize(diagnostics)
    header = (f"Diagnostics: {counts['error']} error(s), "
              f"{counts['warning']} warning(s)")
    lines = [header]
    lines.extend(d.format(root) for d in diagnostics[:limit])
    if len(diagnostics) > limit:
        lines.append(f"... and {len(diagnostics) - limit} more")
    return "\n".join(lines)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="b3 lsp", description="Run B3 diagnostics checkers on files.")
    parser.add_argument("files", nargs="+", help="files to check")
    parser.add_argument("--config", default="",
                        help="JSON file or text describing checkers")
    parser.add_argument("--timeout", type=float, default=30.0)
    parser.add_argument("--json", action="store_true",
                        help="emit diagnostics as JSON")
    args = parser.parse_args(argv)
    service = DiagnosticsService(args.config or None, timeout=args.timeout)
    diagnostics = service.check(args.files)
    for note in service.notes:
        print(note, file=sys.stderr)
    if args.json:
        print(json.dumps([d.to_dict() for d in diagnostics], indent=2))
    else:
        print(format_diagnostics(diagnostics, root=os.getcwd()))
    return 1 if summarize(diagnostics)["error"] else 0


if __name__ == "__main__":
    raise SystemExit(main())

__all__ = ["Checker", "Diagnostic", "DiagnosticsService",
           "default_checkers", "format_diagnostics", "language_id_for",
           "load_checkers", "main", "normalize_severity",
           "parse_diagnostics", "python_syntax_diagnostics",
           "run_checkers", "summarize", "uri_for_path"]


# Real stdio LSP client (Hermes parity: language servers, not only
# external checker commands). Original B3 implementation.
import threading as _th
_SEV = {1: 'error', 2: 'warning', 3: 'information', 4: 'hint'}
def _frame(obj):
    body = json.dumps(obj).encode()
    return b'Content-Length: %d\r\n\r\n' % len(body) + body
def _read_frame(stream):
    length = None
    while True:
        line = stream.readline()
        if not line:
            return None
        line = line.strip()
        if not line:
            break
        if line.lower().startswith(b'content-length:'):
            length = int(line.split(b':', 1)[1])
    if length is None:
        return None
    data = stream.read(length)
    return json.loads(data.decode('utf-8', 'replace')) if data else None
class LspClient:
    """Minimal LSP client: initialize, didOpen, publishDiagnostics,
    shutdown/exit. Works with pyright, typescript-language-server,
    gopls, rust-analyzer etc. when installed."""
    def __init__(self, command, cwd=None, timeout=15.0):
        self.command = list(command); self.cwd = cwd or os.getcwd()
        self.timeout = timeout; self.proc = None; self._id = 0
        self.diagnostics = {}; self._cond = _th.Condition()
    def start(self):
        self.proc = subprocess.Popen(self.command, stdin=subprocess.PIPE,
            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=self.cwd)
        _th.Thread(target=self._pump, daemon=True).start()
        root = uri_for_path(self.cwd)
        self.request('initialize', {'processId': os.getpid(), 'rootUri': root,
            'capabilities': {'textDocument': {'publishDiagnostics': {}}},
            'workspaceFolders': [{'uri': root, 'name': os.path.basename(self.cwd)}]})
        self.notify('initialized', {})
        return self
    def _pump(self):
        while self.proc and self.proc.stdout:
            try:
                msg = _read_frame(self.proc.stdout)
            except Exception:
                return
            if msg is None:
                return
            if msg.get('method') == 'textDocument/publishDiagnostics':
                p = msg.get('params') or {}
                with self._cond:
                    self.diagnostics[p.get('uri', '')] = p.get('diagnostics') or []
                    self._cond.notify_all()
            elif 'id' in msg:
                with self._cond:
                    self.diagnostics.setdefault('_replies', {})[msg['id']] = msg
                    self._cond.notify_all()
    def _send(self, obj):
        self.proc.stdin.write(_frame(obj)); self.proc.stdin.flush()
    def notify(self, method, params):
        self._send({'jsonrpc': '2.0', 'method': method, 'params': params})
    def request(self, method, params):
        self._id += 1; rid = self._id
        self._send({'jsonrpc': '2.0', 'id': rid, 'method': method, 'params': params})
        with self._cond:
            self._cond.wait_for(lambda: rid in self.diagnostics.get('_replies', {}), self.timeout)
        return (self.diagnostics.get('_replies', {}).pop(rid, {}) or {}).get('result')
    def check_file(self, path, wait=5.0):
        uri = uri_for_path(path)
        try:
            text = open(path, encoding='utf-8', errors='replace').read()
        except OSError:
            text = ''
        self.notify('textDocument/didOpen', {'textDocument': {'uri': uri,
            'languageId': language_id_for(path), 'version': 1, 'text': text}})
        with self._cond:
            self._cond.wait_for(lambda: uri in self.diagnostics, wait)
        out = []
        for d in self.diagnostics.get(uri, []):
            rng = (d.get('range') or {}).get('start') or {}
            out.append(Diagnostic(path=os.path.abspath(path),
                line=int(rng.get('line', 0)) + 1,
                column=int(rng.get('character', 0)) + 1,
                severity=_SEV.get(d.get('severity'), 'warning'),
                message=str(d.get('message') or ''),
                code=str(d.get('code') or ''), source=str(d.get('source') or 'lsp')))
        self.notify('textDocument/didClose', {'textDocument': {'uri': uri}})
        return out
    def close(self):
        if not self.proc:
            return
        try:
            self.request('shutdown', None); self.notify('exit', None)
            self.proc.wait(timeout=3)
        except Exception:
            try:
                self.proc.kill()
            except Exception:
                pass
        self.proc = None
    def __enter__(self):
        return self.start()
    def __exit__(self, *exc):
        self.close()
def lsp_server_diagnostics(command, paths, cwd=None, timeout=15.0):
    """Run a real language server over paths; [] if it cannot start."""
    try:
        client = LspClient(command, cwd=cwd, timeout=timeout).start()
    except Exception:
        return []
    try:
        out = []
        for p in paths:
            out.extend(client.check_file(p))
        return out
    finally:
        client.close()
__all__ += ['LspClient', 'lsp_server_diagnostics']
