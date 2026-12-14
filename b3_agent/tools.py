"""Local tools for B3: calculator, system info, files, commands.

Tool contract (see docs/TOOLS.md):

* ``FILE_TOOL_SCHEMAS`` are the internal bare specs
  ``{name, description, parameters}`` (kept for existing callers/tests).
* ``FILE_TOOL_DEFINITIONS`` / ``file_tool_definitions()`` are the
  provider-facing shape every OpenAI-compatible API expects:
  ``{"type": "function", "function": {name, description, parameters}}``.
  Sending the bare spec is what providers reject with HTTP 400
  ("missing field `type`"); never send ``FILE_TOOL_SCHEMAS`` as-is.
* ``write_file``, ``patch`` and ``terminal`` mutate/execute and require
  human approval: see ``APPROVAL_REQUIRED_TOOLS`` and the ``approve`` /
  ``require_approval`` arguments of ``dispatch_file_tool``.
* ``dispatch_file_tool`` never raises for a tool error; it returns a
  string starting with ``"Error: "`` that says what was wrong and,
  where useful, how to fix the call. Direct function calls may raise
  the documented ``ValueError``/``OSError`` instead.
* Credential paths (``.env``, ``.ssh/``, private keys, ...) are refused
  by every file tool here, including through symlinks.
"""

from __future__ import annotations

import ast
import copy
import difflib
import fnmatch
import hashlib
import json
import math
import operator
import os
import platform as _platform
import re
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

from . import __version__
from .platform_detect import data_dir, detect_platform

__all__ = [
    "APPROVAL_REQUIRED_TOOLS", "FILE_TOOL_DEFINITIONS", "FILE_TOOL_SCHEMAS",
    "READ_ONLY_TOOLS", "TOOL_DEFINITIONS", "calculate", "dispatch_file_tool",
    "dispatch_tool", "file_info", "file_tool_definitions", "hash_file",
    "list_directory", "patch", "read_file", "read_text_file",
    "requires_approval", "run_command", "search_files", "system_info",
    "terminal", "tool_definition", "validate_tool_definitions",
    "write_file", "write_text_file",
]

# --- shared guards -------------------------------------------------------

_SENSITIVE_NAMES = {
    "id_rsa", "id_ed25519", "id_ecdsa", "id_dsa", ".netrc", "credentials",
    "credentials.json", "shadow", ".git-credentials",
}
_SENSITIVE_DIRS = {".ssh", ".gnupg", ".aws", ".azure", ".kube"}
_SENSITIVE_SUFFIXES = {".pem", ".key", ".p12", ".pfx", ".keystore"}
_ENV_OK = {".env.example", ".env.sample", ".env.template"}
_SKIP_DIRS = {".git", "__pycache__", ".venv", "venv", "node_modules",
              ".tox", ".mypy_cache"}


def _resolve(path):
    """Absolute, symlink-resolved path (relative paths are cwd-relative)."""
    p = Path(str(path or ".")).expanduser()
    if not p.is_absolute():
        p = Path.cwd() / p
    return p.resolve()


def _guard(target):
    """Refuse credential paths, case-insensitively (Windows-safe)."""
    target = Path(target)
    parts = {part.lower() for part in target.parts}
    name = target.name.lower()
    is_env = (name == ".env" or name.startswith(".env.")) and name not in _ENV_OK
    if (parts & _SENSITIVE_DIRS or name in _SENSITIVE_NAMES or is_env
            or target.suffix.lower() in _SENSITIVE_SUFFIXES):
        raise PermissionError(
            "refusing to access credential path: " + str(target)
            + " (secrets are never read or written by tools)")
    return target


def _int_arg(value, default, name, low, high):
    """Coerce a model-supplied integer argument, clamped to [low, high]."""
    if value is None or value == "":
        return default
    if isinstance(value, bool):
        raise ValueError(name + " must be an integer, got " + repr(value))
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError(name + " must be an integer, got " + repr(value)) from None
    if isinstance(value, float) and not value.is_integer():
        raise ValueError(name + " must be an integer, got " + repr(value))
    return max(low, min(number, high))


def _atomic_write(target, text):
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".b3tmp")
    tmp.write_text(text, encoding="utf-8")
    os.replace(tmp, target)


# --- calculator ----------------------------------------------------------

_OPERATORS = {
    ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
    ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv,
    ast.Mod: operator.mod, ast.Pow: operator.pow,
    ast.USub: operator.neg, ast.UAdd: operator.pos,
}


def _eval_node(node):
    if isinstance(node, ast.Expression):
        return _eval_node(node.body)
    if (isinstance(node, ast.Constant)
            and isinstance(node.value, (int, float))
            and not isinstance(node.value, bool)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPERATORS:
        left, right = _eval_node(node.left), _eval_node(node.right)
        if isinstance(node.op, ast.Pow):
            # 9**9**9 must fail fast, not hang or exhaust memory.
            if abs(right) > 1000 or (
                    right > 0 and abs(left) > 1
                    and right * math.log10(abs(left)) > 1000):
                raise ValueError("result too large: exponent is capped")
        return _OPERATORS[type(node.op)](left, right)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPERATORS:
        return _OPERATORS[type(node.op)](_eval_node(node.operand))
    raise ValueError(
        "unsupported expression: only numbers, parentheses and "
        "+ - * / // % ** are allowed")


def calculate(expression):
    """Safely calculate a maths expression like 2+3*4 (never eval)."""
    text = "" if expression is None else str(expression).strip()
    if not text:
        raise ValueError("expression is required, e.g. '2+3*4'")
    if len(text) > 500:
        raise ValueError("expression is too long (max 500 characters)")
    try:
        tree = ast.parse(text, mode="eval")
    except SyntaxError as exc:
        raise ValueError("invalid expression: " + str(exc.msg)) from None
    try:
        result = _eval_node(tree)
    except ZeroDivisionError:
        raise ValueError("division by zero") from None
    except OverflowError:
        raise ValueError("result too large") from None
    if isinstance(result, int) and result.bit_length() > 10000:
        raise ValueError("result too large")
    if isinstance(result, float) and result.is_integer():
        result = int(result)
    return result


# --- system / legacy helpers (used by agent.py and cli.py) ---------------

def system_info(info=None):
    info = info or detect_platform()
    lines = [
        "B3 version: " + __version__,
        "Device: " + info.label + " (" + info.name + ")",
        "Operating system: " + _platform.system() + " " + _platform.release(),
        "Machine: " + (_platform.machine() or "unknown"),
        "Python: " + sys.version.split()[0],
        "Data directory: " + str(data_dir(info)),
        "Working directory: " + str(Path.cwd()),
    ]
    return "\n".join(lines)


def read_text_file(path, max_chars=20000):
    """Read a text file, capped at max_chars characters."""
    if not path:
        raise ValueError("path is required")
    target = _guard(_resolve(path))
    if target.is_dir():
        raise IsADirectoryError(
            "not a file (it is a directory): " + str(path)
            + " - use list_directory")
    if not target.is_file():
        raise FileNotFoundError("No such file: " + str(path))
    cap = _int_arg(max_chars, 20000, "max_chars", 1, 200000)
    raw = target.read_bytes()
    if b"\x00" in raw[:8192]:
        raise ValueError("binary file (" + str(len(raw)) + " bytes): " + str(path))
    text = raw.decode("utf-8", errors="replace")
    if len(text) > cap:
        text = text[:cap] + "\n... [truncated]"
    return text


def run_command(command, timeout=30, max_output=4000):
    """Run a shell command with a timeout and capped output.

    Only call this after explicit human approval (see Agent /run).
    """
    if not command or not str(command).strip():
        return "Error: command is required"
    seconds = _int_arg(timeout, 30, "timeout", 1, 600)
    cap = _int_arg(max_output, 4000, "max_output", 1, 200000)
    try:
        completed = subprocess.run(
            str(command), shell=True, capture_output=True, text=True,
            timeout=seconds)
    except subprocess.TimeoutExpired:
        return "Error: command timed out after " + str(seconds) + " seconds."
    except OSError as exc:
        return "Error: could not run command: " + str(exc)
    output = ((completed.stdout or "") + (completed.stderr or "")).strip()
    if len(output) > cap:
        output = output[:cap] + "\n... [truncated]"
    if completed.returncode != 0:
        suffix = "(exit code " + str(completed.returncode) + ")"
        output = (output + "\n" + suffix).strip()
    return output or "(no output)"


def write_text_file(path, content):
    """Write a text file, creating parent folders.

    Only call this after explicit human approval (see Agent tools).
    """
    if not path:
        raise ValueError("path is required")
    target = _guard(_resolve(path))
    text = "" if content is None else str(content)
    _atomic_write(target, text)
    return "Wrote " + str(len(text)) + " characters to " + str(target)


def list_directory(path=".", max_entries=100):
    """List a directory, folders first, capped at max_entries."""
    target = _guard(_resolve(path or "."))
    if target.is_file():
        raise NotADirectoryError(
            "not a directory (it is a file): " + str(path) + " - use read_file")
    if not target.is_dir():
        raise FileNotFoundError("No such directory: " + str(path))
    cap = _int_arg(max_entries, 100, "max_entries", 1, 1000)
    entries = sorted(target.iterdir(),
                     key=lambda item: (not item.is_dir(), item.name.lower()))
    lines = [entry.name + ("/" if entry.is_dir() else "")
             for entry in entries[:cap]]
    if len(entries) > cap:
        lines.append("... and " + str(len(entries) - cap) + " more")
    return "\n".join(lines) if lines else "(empty directory)"


# --- file/search/terminal tool surface -----------------------------------

def read_file(path, offset=1, limit=500):
    """Read a text file with 1-based line numbers; offset/limit paginate.

    Streams the file, so paging a large log does not load it into memory.
    """
    if not path:
        return "Error: path is required"
    target = _guard(_resolve(path))
    if target.is_dir():
        return ("Error: not a file (it is a directory): " + str(target)
                + " - use list_directory")
    if not target.is_file():
        return "Error: no such file: " + str(target)
    start = _int_arg(offset, 1, "offset", 1, 10 ** 9)
    count = _int_arg(limit, 500, "limit", 1, 2000)
    with target.open("rb") as handle:
        if b"\x00" in handle.read(8192):
            return ("Error: binary file (" + str(target.stat().st_size)
                    + " bytes): " + str(target) + " - use file_info/hash_file")
    chunk, total = [], 0
    with target.open("r", encoding="utf-8", errors="replace") as handle:
        for total, line in enumerate(handle, 1):
            if start <= total < start + count:
                chunk.append("{:6d}|".format(total) + line.rstrip("\r\n"))
    if total == 0:
        return "(empty file)"
    if start > total:
        return ("[no lines at offset " + str(start) + ": file has "
                + str(total) + " lines]")
    note = ""
    if start - 1 + count < total:
        note = ("\n[truncated: " + str(total) + " lines total, next offset "
                + str(start + count) + "]")
    return "\n".join(chunk) + note


def write_file(path, content):
    """Write/overwrite a file, creating parents. Approval required."""
    if not path:
        return "Error: path is required"
    if content is None:
        return "Error: content is required (pass '' for an empty file)"
    target = _guard(_resolve(path))
    if target.is_dir():
        return "Error: not a file (it is a directory): " + str(target)
    text = str(content)
    try:
        _atomic_write(target, text)
    except OSError as exc:
        return "Error: could not write " + str(target) + ": " + str(exc)
    return "Wrote " + str(len(text.encode("utf-8"))) + " bytes to " + str(target)


def patch(path, old_string=None, new_string="", replace_all=False):
    """Exact-match edit with diff. Approval required."""
    if not path:
        return "Error: path is required"
    target = _guard(_resolve(path))
    if not target.is_file():
        return "Error: no such file: " + str(target)
    if not old_string:
        return "Error: old_string is required"
    new_string = "" if new_string is None else str(new_string)
    if old_string == new_string:
        return "Error: old_string and new_string are identical (no change made)"
    try:
        before = target.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        return "Error: could not read " + str(target) + ": " + str(exc)
    hits = before.count(old_string)
    if hits == 0:
        return ("Error: old_string not found in " + str(target)
                + " (no change made); re-read the file and copy it exactly")
    if hits > 1 and not replace_all:
        return ("Error: old_string matches " + str(hits)
                + " places; add surrounding context or replace_all=True"
                + " (no change made)")
    after = before.replace(old_string, new_string)
    try:
        _atomic_write(target, after)
    except OSError as exc:
        return "Error: could not write " + str(target) + ": " + str(exc)
    diff = "\n".join(list(difflib.unified_diff(
        before.splitlines(), after.splitlines(),
        fromfile=str(target), tofile=str(target), lineterm=""))[:200])
    return "Patched " + str(target) + " (" + str(hits) + " replacement(s))\n" + diff


def search_files(pattern, path=".", target="content", file_glob=None,
                 limit=50, offset=0, context=0):
    """Regex content search or filename glob under a path."""
    if not pattern or not str(pattern).strip():
        return "Error: pattern is required"
    pattern = str(pattern)
    if target not in ("content", "files"):
        return ("Error: target must be 'content' or 'files', got "
                + repr(target))
    root = _guard(_resolve(path or "."))
    if not root.exists():
        return "Error: no such path: " + str(root)
    limit = _int_arg(limit, 50, "limit", 1, 500)
    offset = _int_arg(offset, 0, "offset", 0, 10 ** 9)
    context = _int_arg(context, 0, "context", 0, 10)
    if target == "files":
        if Path(pattern).is_absolute() or ".." in Path(pattern).parts:
            return ("Error: filename pattern must stay under path "
                    + "(no absolute paths or '..'): " + repr(pattern))
        try:
            hits = sorted(root.rglob(pattern), key=str)
        except (ValueError, OSError, NotImplementedError) as exc:
            return "Error: invalid filename pattern " + repr(pattern) + ": " + str(exc)
        results = []
        for hit in hits:
            if any(part in _SKIP_DIRS for part in hit.parts):
                continue
            try:
                _guard(hit)
            except PermissionError:
                continue
            results.append(str(hit))
        page = results[offset:offset + limit]
        if not page:
            return "No matches for " + repr(pattern) + " under " + str(root) + "."
        note = ("\n[" + str(len(results)) + " total]"
                if len(results) > offset + limit else "")
        return "\n".join(page) + note
    try:
        regex = re.compile(pattern)
    except re.error as exc:
        return "Error: invalid regex " + repr(pattern) + ": " + str(exc)
    if root.is_file():
        files = [root]
    else:
        files = [p for p in sorted(root.rglob("*"), key=str) if p.is_file()
                 and not any(part in _SKIP_DIRS for part in p.parts)]
    results, scanned = [], 0
    for fp in files:
        if scanned >= 5000:
            results.append("[scan stopped after 5000 files; narrow path or file_glob]")
            break
        if file_glob and not fnmatch.fnmatch(fp.name, file_glob):
            continue
        try:
            _guard(fp.resolve())
            if fp.stat().st_size > 2_000_000:
                continue
            raw = fp.read_bytes()
        except (OSError, PermissionError):
            continue
        scanned += 1
        if b"\x00" in raw[:8192]:
            continue
        lines = raw.decode("utf-8", errors="replace").splitlines()
        matched = {i for i, line in enumerate(lines) if regex.search(line)}
        shown = sorted({j for i in matched
                        for j in range(max(0, i - context),
                                       min(len(lines), i + context + 1))})
        for j in shown:
            mark = ":" if j in matched else "-"
            results.append(str(fp) + mark + str(j + 1) + mark + lines[j][:300])
    page = results[offset:offset + limit]
    if not page:
        return "No matches for " + repr(pattern) + " under " + str(root) + "."
    note = ("\n[" + str(len(results)) + " total matches]"
            if len(results) > offset + limit else "")
    return "\n".join(page) + note


def terminal(command, timeout=60, workdir=None):
    """Run a shell command, optionally in workdir. Approval required."""
    if not command or not str(command).strip():
        return "Error: command is required"
    seconds = _int_arg(timeout, 60, "timeout", 1, 600)
    cwd = None
    if workdir:
        cwd = _guard(_resolve(workdir))
        if not cwd.is_dir():
            return "Error: workdir is not a directory: " + str(workdir)
    try:
        proc = subprocess.run(
            str(command), shell=True, cwd=str(cwd) if cwd else None,
            capture_output=True, text=True, timeout=seconds)
    except subprocess.TimeoutExpired:
        return "Error: command timed out after " + str(seconds) + "s"
    except OSError as exc:
        return "Error: could not run command: " + str(exc)
    out = (proc.stdout or "") + (("\n[stderr]\n" + proc.stderr) if proc.stderr else "")
    out = out.strip()
    if len(out) > 20000:
        out = out[:20000] + "\n... [truncated]"
    return (out or "(no output)") + "\n[exit " + str(proc.returncode) + "]"


# --- new read-only tools (safe: no writes, no execution, no network) -----

def file_info(path):
    """Metadata for a file/directory: type, size, modified time, lines."""
    if not path:
        return "Error: path is required"
    target = _guard(_resolve(path))
    if not target.exists():
        return "Error: no such path: " + str(target)
    stat = target.stat()
    kind = "directory" if target.is_dir() else "file" if target.is_file() else "other"
    lines = ["Path: " + str(target), "Type: " + kind,
             "Size: " + str(stat.st_size) + " bytes",
             "Modified (UTC): " + datetime.fromtimestamp(
                 stat.st_mtime, tz=timezone.utc).isoformat()]
    if target.is_dir():
        try:
            lines.append("Entries: " + str(sum(1 for _ in target.iterdir())))
        except OSError as exc:
            lines.append("Entries: unreadable (" + str(exc) + ")")
    elif target.is_file() and stat.st_size <= 10_000_000:
        with target.open("rb") as handle:
            head = handle.read(8192)
            if b"\x00" in head:
                lines.append("Content: binary")
            else:
                count = head.count(b"\n")
                for chunk in iter(lambda: handle.read(65536), b""):
                    count += chunk.count(b"\n")
                lines.append("Lines: " + str(count))
    return "\n".join(lines)


def hash_file(path, algorithm="sha256"):
    """Checksum a file (streamed). For integrity checks, not passwords."""
    if not path:
        return "Error: path is required"
    algo = str(algorithm or "sha256").lower()
    if algo not in ("sha256", "sha512", "sha1"):
        return "Error: algorithm must be sha256, sha512 or sha1, got " + repr(algorithm)
    target = _guard(_resolve(path))
    if not target.is_file():
        return "Error: no such file: " + str(target)
    digest = hashlib.new(algo)
    with target.open("rb") as handle:
        for chunk in iter(lambda: handle.read(65536), b""):
            digest.update(chunk)
    return (algo + ":" + digest.hexdigest() + "  " + str(target)
            + " (" + str(target.stat().st_size) + " bytes)")


# --- schemas --------------------------------------------------------------

def _spec(name, description, properties, required):
    return {"name": name, "description": description, "parameters": {
        "type": "object", "properties": properties, "required": required,
        "additionalProperties": False}}


def _prop(type_, description, **extra):
    return dict({"type": type_, "description": description}, **extra)


FILE_TOOL_SCHEMAS = [
    _spec("read_file",
          "Read a text file with line numbers; use offset/limit to paginate.",
          {"path": _prop("string", "File path, relative to the working directory or absolute."),
           "offset": _prop("integer", "1-based first line.", default=1, minimum=1),
           "limit": _prop("integer", "Max lines to return.", default=500, minimum=1, maximum=2000)},
          ["path"]),
    _spec("write_file",
          "Create or overwrite a file with full content. Requires human approval.",
          {"path": _prop("string", "File path to write."),
           "content": _prop("string", "Full new file content ('' for an empty file).")},
          ["path", "content"]),
    _spec("patch",
          "Replace an exact unique old_string with new_string; returns a diff. Requires human approval.",
          {"path": _prop("string", "File path to edit."),
           "old_string": _prop("string", "Exact text to replace, copied from read_file."),
           "new_string": _prop("string", "Replacement text ('' deletes old_string)."),
           "replace_all": _prop("boolean", "Replace every match instead of requiring a unique match.", default=False)},
          ["path", "old_string", "new_string"]),
    _spec("search_files",
          "Regex content search (target=content) or filename glob (target=files) under path.",
          {"pattern": _prop("string", "Regex (content) or glob like '*.py' (files)."),
           "path": _prop("string", "Directory or file to search.", default="."),
           "target": _prop("string", "What to match.", enum=["content", "files"], default="content"),
           "file_glob": _prop("string", "Only search files whose name matches this glob."),
           "limit": _prop("integer", "Max result lines.", default=50, minimum=1, maximum=500),
           "offset": _prop("integer", "Result lines to skip.", default=0, minimum=0),
           "context": _prop("integer", "Context lines around each match.", default=0, minimum=0, maximum=10)},
          ["pattern"]),
    _spec("terminal",
          "Run a shell command, optionally in workdir, with timeout. Requires human approval.",
          {"command": _prop("string", "Shell command to run."),
           "timeout": _prop("integer", "Seconds before the command is killed.", default=60, minimum=1, maximum=600),
           "workdir": _prop("string", "Directory to run in (default: working directory).")},
          ["command"]),
    _spec("list_directory", "List a directory, folders first.",
          {"path": _prop("string", "Directory to list.", default="."),
           "max_entries": _prop("integer", "Max entries to return.", default=100, minimum=1, maximum=1000)},
          []),
    _spec("file_info", "File/directory metadata: type, size, modified time, line count.",
          {"path": _prop("string", "Path to inspect.")}, ["path"]),
    _spec("hash_file", "SHA-256/512 or SHA-1 checksum of a file, for integrity checks.",
          {"path": _prop("string", "File to checksum."),
           "algorithm": _prop("string", "Checksum algorithm.", enum=["sha256", "sha512", "sha1"], default="sha256")},
          ["path"]),
    _spec("calculate", "Calculate a maths expression like '2+3*4'. Numbers and + - * / // % ** only.",
          {"expression": _prop("string", "Expression to evaluate.")}, ["expression"]),
]

APPROVAL_REQUIRED_TOOLS = frozenset({"write_file", "patch", "terminal"})
READ_ONLY_TOOLS = frozenset(
    {"read_file", "search_files", "list_directory", "file_info",
     "hash_file", "calculate"})


def requires_approval(name):
    """True if the tool mutates files or executes commands."""
    return name in APPROVAL_REQUIRED_TOOLS


def tool_definition(spec):
    """Wrap a bare spec in the provider shape {type: function, function: ...}.

    Already-wrapped definitions are returned (deep-copied) unchanged, so
    this is safe to apply to a mixed list.
    """
    if not isinstance(spec, dict):
        raise ValueError("tool spec must be a dict, got " + type(spec).__name__)
    if spec.get("type") == "function" and isinstance(spec.get("function"), dict):
        return copy.deepcopy(spec)
    missing = [key for key in ("name", "description", "parameters")
               if key not in spec]
    if missing:
        raise ValueError("tool spec is missing: " + ", ".join(missing))
    return {"type": "function", "function": copy.deepcopy(
        {key: spec[key] for key in ("name", "description", "parameters")})}


def file_tool_definitions():
    """Provider-ready tool definitions (fresh copies; safe to mutate)."""
    return [tool_definition(spec) for spec in FILE_TOOL_SCHEMAS]


FILE_TOOL_DEFINITIONS = file_tool_definitions()
TOOL_DEFINITIONS = file_tool_definitions()


def validate_tool_definitions(definitions=None):
    """Return a list of schema problems ([] means provider-ready)."""
    if definitions is None:
        definitions = FILE_TOOL_DEFINITIONS
    problems, seen = [], set()
    for index, item in enumerate(definitions):
        where = "tools[" + str(index) + "]"
        if not isinstance(item, dict) or item.get("type") != "function":
            problems.append(where + ": missing type='function' wrapper")
            continue
        fn = item.get("function")
        if not isinstance(fn, dict):
            problems.append(where + ": missing 'function' object")
            continue
        name = fn.get("name")
        if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", name):
            problems.append(where + ": invalid tool name " + repr(name))
            continue
        if name in seen:
            problems.append(where + ": duplicate tool name " + repr(name))
        seen.add(name)
        if not fn.get("description"):
            problems.append(name + ": missing description")
        params = fn.get("parameters")
        if not isinstance(params, dict) or params.get("type") != "object":
            problems.append(name + ": parameters must be an object schema")
            continue
        properties = params.get("properties") or {}
        for required in params.get("required") or []:
            if required not in properties:
                problems.append(name + ": required " + repr(required)
                                + " is not in properties")
        for prop_name, prop in properties.items():
            if not isinstance(prop, dict) or "type" not in prop:
                problems.append(name + "." + prop_name + ": missing type")
    return problems


# --- dispatch -------------------------------------------------------------

_TOOL_TABLE = {
    "read_file": read_file, "write_file": write_file, "patch": patch,
    "search_files": search_files, "terminal": terminal,
    "list_directory": list_directory, "file_info": file_info,
    "hash_file": hash_file, "calculate": calculate,
}
_SPECS_BY_NAME = {spec["name"]: spec for spec in FILE_TOOL_SCHEMAS}


def dispatch_file_tool(name, args=None, approve=None, require_approval=False):
    """Run a tool by name; always returns a string, never raises.

    Approval: for ``APPROVAL_REQUIRED_TOOLS``, pass ``approve`` as a
    callable ``approve(name, args) -> bool``; a falsy answer (or an
    exception from the approver) blocks the call with no change made.
    With ``require_approval=True`` and no approver, mutating tools are
    refused outright. With neither, the caller is responsible for having
    obtained approval first (legacy behaviour for existing callers).
    ``args`` may be a dict or a JSON-object string, as models emit both.
    """
    fn = _TOOL_TABLE.get(name) if isinstance(name, str) else None
    if fn is None:
        return ("Error: unknown tool " + repr(name) + ". Available tools: "
                + ", ".join(sorted(_TOOL_TABLE)))
    if args is None:
        args = {}
    elif isinstance(args, str):
        try:
            args = json.loads(args) if args.strip() else {}
        except ValueError as exc:
            return "Error: arguments for " + name + " are not valid JSON: " + str(exc)
    if not isinstance(args, dict):
        return ("Error: arguments for " + name + " must be an object, got "
                + type(args).__name__)
    spec = _SPECS_BY_NAME[name]["parameters"]
    allowed = set(spec["properties"])
    unexpected = sorted(set(args) - allowed)
    if unexpected:
        return ("Error: unexpected argument(s) for " + name + ": "
                + ", ".join(unexpected) + ". Allowed: "
                + (", ".join(sorted(allowed)) or "(none)"))
    missing = [key for key in spec["required"] if key not in args]
    if missing:
        return ("Error: missing required argument(s) for " + name + ": "
                + ", ".join(missing))
    if requires_approval(name):
        if approve is not None:
            try:
                approved = approve(name, dict(args))
            except Exception as exc:  # approver failed: fail closed
                return ("Error: approval check for " + name + " failed ("
                        + str(exc) + "); no change made.")
            if not approved:
                return "Error: approval denied for " + name + "; no change made."
        elif require_approval:
            return ("Error: " + name + " requires human approval, but no "
                    + "approver was provided; no change made.")
    try:
        result = fn(**args)
    except PermissionError as exc:
        return "Error: " + str(exc)
    except (OSError, ValueError, TypeError) as exc:
        return "Error: " + name + " failed: " + str(exc)
    except Exception as exc:  # tool boundary: report, never crash the agent
        return "Error: " + name + " failed unexpectedly: " + str(exc)
    if result is None:
        return "(no output)"
    return result if isinstance(result, str) else str(result)


dispatch_tool = dispatch_file_tool
