"""Terminal rendering for B3: banner, status line, prompt, and messages.

Original, standard-library-only presentation helpers. Everything here is a
pure string builder (nothing prints), so the CLI, a future full-screen TUI,
and tests can share the same look: boxed startup banner, one-line status
bar with context meter, input prompt/box, footer key hints, slash-command
suggestions, spinner/thinking/tool lines, light Markdown, and a
line-buffered streaming renderer for token-by-token replies.

Colour and Unicode are decided separately. ``NO_COLOR`` (or ``CLICOLOR=0``
/ ``FORCE_COLOR=0``) removes colour but keeps box/spinner glyphs on a
UTF-8 terminal; ``TERM=dumb``, a non-UTF-8 encoding, ``B3_ASCII=1``, or a
non-TTY stream falls back to plain ASCII with no escape codes, keeping
redirected output and legacy Windows consoles readable. Width is re-read
on every access (unless fixed), so a resize shows in the next redraw.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import unicodedata
from dataclasses import dataclass
from typing import Mapping, Optional, Sequence, Tuple, Union

__all__ = [
    "Palette", "Renderer", "StreamRenderer", "supports_color",
    "supports_unicode", "enable_windows_vt", "terminal_width",
    "strip_ansi", "visible_width", "truncate", "pad", "wrap_text",
    "format_tokens", "format_elapsed", "context_percent",
]

# CSI (colour/cursor/erase), OSC (hyperlinks/titles), lone escapes.
_ANSI_RE = re.compile(
    r"\x1b(?:\[[0-9;:?]*[ -/]*[@-~]|\][^\x07\x1b]*(?:\x07|\x1b\\)|[@-Z\\-_])"
)
_FALSEY = {"", "0", "false", "no", "off"}


def _is_tty(stream) -> bool:
    try:
        return bool(stream is not None and stream.isatty())
    except Exception:
        return False


def supports_color(stream=None, env: Optional[Mapping[str, str]] = None) -> bool:
    """True when ANSI colour is welcome on ``stream``.

    ``NO_COLOR`` (any value) always wins. ``FORCE_COLOR``/
    ``CLICOLOR_FORCE`` then forces colour on, except a falsey value
    (``0``/``false``/``no``/``off``/empty), which forces it off. Then
    ``TERM=dumb`` / ``CLICOLOR=0``, then whether the stream is a TTY.
    """
    env = os.environ if env is None else env
    if "NO_COLOR" in env:
        return False
    for name in ("FORCE_COLOR", "CLICOLOR_FORCE"):
        if name in env:
            return str(env[name]).strip().lower() not in _FALSEY
    if str(env.get("TERM", "")).lower() == "dumb":
        return False
    if str(env.get("CLICOLOR", "")).strip() == "0":
        return False
    return _is_tty(sys.stdout if stream is None else stream)


def supports_unicode(stream=None, env: Optional[Mapping[str, str]] = None) -> bool:
    """True when box/spinner glyphs are safe on ``stream``.

    Independent of colour: ``NO_COLOR`` does not downgrade glyphs. Only
    ``B3_ASCII``, ``TERM=dumb``, a known non-UTF-8 encoding, or a stream
    with no encoding (pipes, ``io.StringIO``) falls back to ASCII.
    Modern Windows terminals report a legacy code page but render UTF-8
    fine, so Windows Terminal / ConEmu / ANSICON count as Unicode.
    """
    env = os.environ if env is None else env
    if str(env.get("B3_ASCII", "")).strip().lower() not in _FALSEY:
        return False
    if str(env.get("TERM", "")).lower() == "dumb":
        return False
    if any(env.get(name) for name in ("WT_SESSION", "ConEmuANSI", "ANSICON")):
        return True
    stream = sys.stdout if stream is None else stream
    encoding = str(getattr(stream, "encoding", "") or "").lower().replace("_", "-")
    if encoding in ("utf-8", "utf-8-sig", "utf8", "cp65001"):
        return True
    if encoding:
        return False
    locale = " ".join(str(env.get(n, "")) for n in ("LC_ALL", "LC_CTYPE", "LANG"))
    return "utf" in locale.lower()


_VT_ENABLED = False


def enable_windows_vt() -> bool:
    """Enable ANSI virtual-terminal processing on Windows consoles.

    Applies to stdout and stderr (status/spinner lines may go to either),
    checks the current mode first, no-op elsewhere. Safe to repeat.
    """
    global _VT_ENABLED
    if _VT_ENABLED:
        return True
    if os.name != "nt":
        _VT_ENABLED = True
        return True
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        ok = False
        for handle_id in (-11, -12):  # STD_OUTPUT_HANDLE, STD_ERROR_HANDLE
            handle = kernel32.GetStdHandle(handle_id)
            mode = ctypes.c_uint32()
            if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                continue
            new_mode = mode.value | 0x0004 | 0x0001  # VT processing | processed
            if new_mode == mode.value or kernel32.SetConsoleMode(handle, new_mode):
                ok = True
        _VT_ENABLED = ok
        return ok
    except Exception:
        return False


def terminal_width(stream=None, default: int = 80) -> int:
    """Current terminal width, re-read on every call (resize-safe)."""
    if stream is not None:
        try:
            columns = os.get_terminal_size(stream.fileno()).columns
            if columns > 0:
                return columns
        except Exception:
            pass
    try:
        columns = shutil.get_terminal_size((default, 24)).columns
    except Exception:
        columns = default
    return columns if columns > 0 else default


def strip_ansi(text: str) -> str:
    """Remove ANSI escapes (colour, cursor, OSC hyperlinks)."""
    return _ANSI_RE.sub("", str(text))


def _char_width(char: str) -> int:
    if char == "\t":
        return 4
    if unicodedata.combining(char) or char in "\u200d\ufe0f":
        return 0
    if unicodedata.category(char) in ("Cc", "Cf"):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1


def visible_width(text: str) -> int:
    """Display columns of ``text``, ignoring ANSI and control chars."""
    return sum(_char_width(char) for char in strip_ansi(text))


def truncate(text: str, width: int, ellipsis: Optional[str] = None) -> str:
    """Fit ``text`` into ``width`` columns, ANSI-aware.

    Escapes are kept whole and count as zero, wide characters are never
    split, and truncated coloured text is closed with a reset so colour
    cannot bleed into following output.
    """
    text = str(text)
    if width <= 0:
        return ""
    if visible_width(text) <= width:
        return text
    mark = "…" if ellipsis is None else ellipsis
    if visible_width(mark) > width:
        mark = "." * width
    budget = width - visible_width(mark)
    out, used, pos, coloured, stopped = [], 0, 0, False, False
    for match in _ANSI_RE.finditer(text):
        for char in text[pos:match.start()]:
            if used + _char_width(char) > budget:
                stopped = True
                break
            out.append(char)
            used += _char_width(char)
        if stopped:
            break
        out.append(match.group())
        coloured = coloured or match.group().endswith("m")
        pos = match.end()
    if not stopped:
        for char in text[pos:]:
            if used + _char_width(char) > budget:
                break
            out.append(char)
            used += _char_width(char)
    result = "".join(out) + mark
    if coloured and not result.endswith("\x1b[0m"):
        result += "\x1b[0m"
    return result


def pad(text: str, width: int) -> str:
    """Left-align ``text`` in ``width`` columns (truncating if needed)."""
    fitted = truncate(text, width, ellipsis="")
    return fitted + " " * max(0, width - visible_width(fitted))


def _split_long_word(word: str, width: int):
    chunks, current, used = [], "", 0
    for char in strip_ansi(word):
        if used + _char_width(char) > width and current:
            chunks.append(current)
            current, used = "", 0
        current += char
        used += _char_width(char)
    if current:
        chunks.append(current)
    return chunks or [""]


def wrap_text(text: str, width: int, indent: str = "") -> list:
    """Word-wrap to ``width`` columns with ``indent``; keeps line breaks,
    expands tabs, hard-splits a word longer than the width."""
    width = max(8, int(width))
    room = max(4, width - visible_width(indent))
    lines = []
    for raw in str(text).expandtabs(4).splitlines() or [""]:
        words = raw.split()
        if not words:
            lines.append("")
            continue
        current = ""
        for word in words:
            pieces = [word] if visible_width(word) <= room else _split_long_word(word, room)
            for piece in pieces:
                if not current:
                    current = piece
                elif visible_width(current) + 1 + visible_width(piece) <= room:
                    current += " " + piece
                else:
                    lines.append(indent + current)
                    current = piece
        if current:
            lines.append(indent + current)
    return lines


def format_tokens(count: Union[int, float]) -> str:
    """Compact token count: ``999``, ``1.2k``, ``128k``, ``1.0M``."""
    try:
        value = max(0.0, float(count or 0))
    except (TypeError, ValueError):
        value = 0.0
    for limit, suffix, scale in ((999_950, "M", 1_000_000), (999.5, "k", 1_000)):
        if value >= limit:
            scaled = value / scale
            text = f"{scaled:.1f}"
            if text.endswith(".0") and scaled >= 100:
                text = text[:-2]
            return text + suffix
    return str(int(value))


def format_elapsed(seconds: Union[int, float]) -> str:
    """Human elapsed time: ``0.4s``, ``12s``, ``2m 05s``, ``1h 02m``."""
    try:
        total = max(0.0, float(seconds or 0))
    except (TypeError, ValueError):
        total = 0.0
    if total < 10:
        return f"{total:.1f}s"
    whole = int(round(total))
    if whole < 60:
        return f"{whole}s"
    if whole < 3600:
        return f"{whole // 60}m {whole % 60:02d}s"
    return f"{whole // 3600}h {(whole % 3600) // 60:02d}m"


def context_percent(used, total) -> Optional[int]:
    """Context usage 0-100, or None when the total is unknown."""
    try:
        used_f, total_f = float(used or 0), float(total or 0)
    except (TypeError, ValueError):
        return None
    if total_f <= 0:
        return None
    return max(0, min(100, round(100 * max(0.0, used_f) / total_f)))


def _clean(value) -> str:
    return " ".join(strip_ansi(str(value or "")).split())


def _field(source, *names):
    for name in names:
        if isinstance(source, Mapping) and source.get(name) not in (None, ""):
            return source[name]
        value = getattr(source, name, None)
        if value not in (None, ""):
            return value
    return ""


@dataclass(frozen=True)
class Palette:
    """B3's own colours (256-colour friendly, no truecolour assumed)."""

    accent: str = "36"    # cyan: brand, prompt, headings
    success: str = "32"   # green: done / ok
    warning: str = "33"   # yellow: context getting full
    error: str = "31"     # red: failures
    dim: str = "2"        # hints, secondary text
    bold: str = "1"


class Renderer:
    """Builds every piece of B3 terminal chrome as strings.

    ``width=None`` follows the live terminal (resizes included); an
    explicit width is fixed. ``color``/``unicode`` default to what the
    stream supports and can be forced for tests or ``--plain``.
    """

    SPINNER_UNICODE = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
    SPINNER_ASCII = "*+x#"
    DEFAULT_HINTS = (
        "/ commands", "↑↓ history", "Tab complete", "Esc close",
        "Ctrl+J newline", "Ctrl+C cancel", "Ctrl+D exit",
    )

    def __init__(self, stream=None, width: Optional[int] = None,
                 color: Optional[bool] = None, unicode: Optional[bool] = None,
                 palette: Optional[Palette] = None):
        self.stream = sys.stdout if stream is None else stream
        self._fixed_width = max(20, int(width)) if width else None
        self.color = supports_color(self.stream) if color is None else bool(color)
        self.unicode = supports_unicode(self.stream) if unicode is None else bool(unicode)
        self.palette = palette or Palette()
        if self.color:
            enable_windows_vt()

    @property
    def width(self) -> int:
        """Current width; re-read from the terminal unless fixed."""
        return self._fixed_width or max(20, terminal_width(self.stream))

    @width.setter
    def width(self, value: Optional[int]) -> None:
        self._fixed_width = max(20, int(value)) if value else None

    def refresh(self) -> int:
        """Width after a possible resize (live unless fixed)."""
        return self.width

    def paint(self, text: str, *codes: str) -> str:
        if not self.color or not codes:
            return str(text)
        return "\x1b[" + ";".join(codes) + "m" + str(text) + "\x1b[0m"

    def glyph(self, unicode_char: str, ascii_char: str) -> str:
        return unicode_char if self.unicode else ascii_char

    def _fit(self, text: str, width: int) -> str:
        return truncate(text, width, ellipsis="…" if self.unicode else "...")

    def clear_line(self) -> str:
        """Sequence erasing the current line (spinner redraws)."""
        return "\r\x1b[K" if self.color else "\r"

    def banner(self, version: str = "", model: str = "", provider: str = "",
               device: str = "", session: str = "", cwd: str = "",
               used=0, total=0, hints: Optional[Sequence[str]] = None) -> str:
        """Boxed startup banner: brand, model/provider, context, hints."""
        width = self.width
        inner = max(10, width - 4)
        title = "B3"
        clean_version = _clean(version).lstrip("vV")
        if clean_version:
            title += f" v{clean_version}"
        lines = [self.paint(title, self.palette.bold, self.palette.accent),
                 self.paint("Your terminal AI agent — type a message, or / for commands",
                            self.palette.dim)]
        facts = []
        for name, value in (("model", model), ("provider", provider),
                            ("device", device), ("cwd", cwd), ("session", session)):
            if _clean(value):
                facts.append((name, _clean(value)))
        percent = context_percent(used, total)
        if percent is not None:
            facts.append(("context",
                          f"{format_tokens(used)}/{format_tokens(total)} ({percent}%)"))
        label_width = max((len(name) for name, _ in facts), default=0)
        for name, value in facts:
            lines.append(f"{name.ljust(label_width)}  {value}")
        lines.append(self.footer_hints(inner, hints))
        return self._box(lines, width)

    def _box(self, lines: Sequence[str], width: Optional[int] = None) -> str:
        width = max(20, int(width or self.width))
        inner = width - 4
        if self.unicode:
            top = "╭" + "─" * (width - 2) + "╮"
            bottom = "╰" + "─" * (width - 2) + "╯"
            side = "│"
        else:
            top = bottom = "+" + "-" * (width - 2) + "+"
            side = "|"
        body = []
        for line in lines:
            for part in str(line).splitlines() or [""]:
                fitted = self._fit(part, inner)
                body.append(f"{side} {fitted}{' ' * (inner - visible_width(fitted))} {side}")
        return "\n".join([top, *body, bottom])

    def context_meter(self, used=0, total=0, cells: int = 10) -> str:
        """``ctx [█████░░░░░] 50%`` (ASCII: ``ctx [#####-----] 50%``)."""
        cells = max(1, int(cells or 10))
        percent = context_percent(used, total)
        full_char, empty_char = self.glyph("█", "#"), self.glyph("░", "-")
        if percent is None:
            return f"ctx [{empty_char * cells}] ?"
        filled = max(0, min(cells, round(cells * percent / 100)))
        bar = full_char * filled + empty_char * (cells - filled)
        if percent >= 90:
            bar = self.paint(bar, self.palette.error)
        elif percent >= 75:
            bar = self.paint(bar, self.palette.warning)
        return f"ctx [{bar}] {percent}%"

    def status_line(self, config=None, *, model: str = "", provider: str = "",
                    session: str = "", used=0, total=0, state: str = "ready",
                    elapsed: Optional[float] = None) -> str:
        """One-line status: state, model/provider, session, context meter.

        Accepts keyword facts or a config object/dict carrying model /
        provider / session / token fields, so a caller holding only the
        config still gets a truthful line. Parts drop from the right
        (meter last) until the line fits the current width.
        """
        if isinstance(config, str) and not model:
            model = config
        elif config is not None:
            model = model or str(_field(config, "model", "model_name"))
            provider = provider or str(_field(config, "provider", "provider_name"))
            session = session or str(_field(config, "session", "session_id"))
            used = used or _field(config, "used", "used_tokens", "context_used") or 0
            total = total or _field(config, "total", "total_tokens",
                                    "context_total", "context_window") or 0
            state = str(_field(config, "state") or state)
        icons = {
            "ready": ("●", "*", self.palette.success),
            "thinking": ("◐", "~", self.palette.accent),
            "working": ("◐", "~", self.palette.accent),
            "tool": ("⚙", "@", self.palette.accent),
            "error": ("✗", "x", self.palette.error),
            "done": ("✓", "ok", self.palette.success),
        }
        icon, ascii_icon, code = icons.get(str(state).lower(), icons["ready"])
        head = self.paint(self.glyph(icon, ascii_icon), code) + " B3"
        if _clean(state) and str(state).lower() != "ready":
            head += f" {_clean(state).lower()}"
        parts = [head]
        identity = "/".join(p for p in (_clean(provider), _clean(model)) if p)
        if identity:
            parts.append(identity)
        if _clean(session):
            parts.append(f"session {_clean(session)}")
        if elapsed is not None:
            parts.append(format_elapsed(elapsed))
        meter = self.context_meter(used, total)
        separator = f" {self.glyph('·', '|')} "
        while len(parts) > 1 and visible_width(separator.join([*parts, meter])) > self.width:
            parts.pop()
        line = separator.join([*parts, meter])
        return self._fit(line, self.width) if visible_width(line) > self.width else line

    def footer_hints(self, width=None, hints: Optional[Sequence[str]] = None) -> str:
        """Key hints fitting ``width``; a non-numeric width means live."""
        if not isinstance(width, (int, float)) or isinstance(width, bool):
            width = self.width
        width = max(8, int(width))
        chosen = list(hints) if hints else list(self.DEFAULT_HINTS)
        if not self.unicode:
            chosen = [h.replace("↑↓", "Up/Down") for h in chosen]
        separator = f" {self.glyph('·', '|')} "
        kept = []
        for hint in chosen:
            if visible_width(separator.join([*kept, hint])) <= width:
                kept.append(hint)
            elif kept:
                break
            else:
                return self._fit(hint, width)
        return separator.join(kept)

    def footer(self, config=None, hints: Optional[Sequence[str]] = None) -> str:
        """Dim footer line under the prompt (config arg accepted, unused)."""
        if isinstance(config, (list, tuple)) and hints is None:
            hints = config  # type: ignore[assignment]
        return self.paint(self.footer_hints(self.width, hints), self.palette.dim)

    def prompt(self, label: str = "") -> str:
        text = f"{self.glyph('❯', '>')} {_clean(label)}".rstrip() + " "
        return self.paint(text, self.palette.bold, self.palette.accent)

    def input_box(self, text: str = "", placeholder: str = "Message B3…") -> str:
        """Boxed input area; multi-line text keeps its line breaks."""
        marker = self.glyph("❯", ">")
        lines = []
        for index, raw in enumerate(str(text).splitlines() or [""]):
            prefix = f"{marker} " if index == 0 else "  "
            if raw:
                lines.append(prefix + raw)
            elif index == 0 and placeholder:
                lines.append(prefix + self.paint(_clean(placeholder), self.palette.dim))
            else:
                lines.append(prefix.rstrip())
        return self._box(lines, self.width)

    def suggestions(self, items: Sequence[Tuple[str, str]], selected: int = 0,
                    limit: int = 8) -> str:
        """Slash popup rows; the window always contains the selection."""
        rows = [(str(name), _clean(desc)) for name, desc in items]
        if not rows:
            return ""
        limit = max(1, int(limit or 8))
        selected %= len(rows)
        start = min(max(0, selected - limit // 2), max(0, len(rows) - limit))
        window = rows[start:start + limit]
        name_width = min(20, max(len(name) for name, _ in window))
        marker = self.glyph("❯", ">")
        lines = []
        for offset, (name, desc) in enumerate(window):
            index = start + offset
            row = f"{marker if index == selected else ' '} {name.ljust(name_width)}"
            if desc:
                row += f"  {desc}"
            row = self._fit(row, max(8, self.width - 1))
            code = (self.palette.bold, self.palette.accent) if index == selected \
                else (self.palette.dim,)
            lines.append(self.paint(row, *code))
        hidden = len(rows) - len(window)
        if hidden > 0:
            lines.append(self.paint(f"  +{hidden} more", self.palette.dim))
        return "\n".join(lines)

    def spinner(self, tick: int = 0, label: str = "Thinking",
                elapsed: Optional[float] = None) -> str:
        frames = self.SPINNER_UNICODE if self.unicode else self.SPINNER_ASCII
        frame = frames[int(tick or 0) % len(frames)]
        text = _clean(label) or "Thinking"
        if not text.endswith(("…", "...", ".")):
            text += self.glyph("…", "...")
        line = f"{self.paint(frame, self.palette.accent)} {text}"
        if elapsed is not None:
            line += f" ({format_elapsed(elapsed)})"
        return self._fit(line, self.width)

    def thinking(self, tick: int = 0, elapsed: Optional[float] = None,
                 label: str = "Thinking") -> str:
        return self.spinner(tick, label, elapsed)

    def tool_line(self, name: str, detail: str = "", state: str = "running",
                  elapsed: Optional[float] = None) -> str:
        """One tool-activity row: ``⚙ name detail`` / ``✓`` / ``✗``."""
        state = str(state or "running").lower()
        if state in ("done", "ok", "success", "complete", "completed"):
            icon, ascii_icon, code = "✓", "ok", self.palette.success
        elif state in ("error", "failed", "failure"):
            icon, ascii_icon, code = "✗", "x", self.palette.error
        else:
            icon, ascii_icon, code = "⚙", "@", self.palette.accent
        line = f"{self.paint(self.glyph(icon, ascii_icon), code)} {_clean(name)}"
        if _clean(detail):
            line += f" {self.paint(_clean(detail), self.palette.dim)}"
        if elapsed is not None:
            line += f" ({format_elapsed(elapsed)})"
        return self._fit(line, self.width)

    def message(self, role: str, text: str) -> str:
        head = self.paint(_clean(role) or "B3", self.palette.bold, self.palette.accent)
        body = self.markdown(text)
        return f"{head}\n{body}" if body else head

    def _inline(self, text: str) -> str:
        """Inline Markdown: code, links, bold, italic, strikethrough.
        Code spans are protected so markup inside them stays literal."""
        out = []
        for part in re.split(r"(`[^`]+`)", str(text)):
            if len(part) > 1 and part.startswith("`") and part.endswith("`"):
                out.append(self.paint(part[1:-1], self.palette.accent))
                continue
            part = re.sub(r"!\[([^\]]*)\]\(([^)]+)\)",
                          lambda m: f"[image: {m.group(1) or m.group(2)}]", part)
            part = re.sub(r"\[([^\]]+)\]\(([^)\s]+)(?:\s+\"[^\"]*\")?\)",
                          lambda m: m.group(1) if m.group(1) == m.group(2)
                          else f"{m.group(1)} ({m.group(2)})", part)
            part = re.sub(r"\*\*([^*]+)\*\*",
                          lambda m: self.paint(m.group(1), self.palette.bold), part)
            part = re.sub(r"__([^_]+)__",
                          lambda m: self.paint(m.group(1), self.palette.bold), part)
            part = re.sub(r"~~([^~]+)~~", r"\1", part)
            part = re.sub(r"(?<!\*)\*([^\*\n]+)\*(?!\*)",
                          lambda m: self.paint(m.group(1), "3"), part)
            part = re.sub(r"(?<![\w])_([^_\n]+)_(?![\w])",
                          lambda m: self.paint(m.group(1), "3"), part)
            out.append(part)
        return "".join(out)

    def markdown(self, text: str) -> str:
        """Light Markdown to terminal text, wrapped to the live width.

        ATX/setext headings, bold/italic/code/links, bullet, numbered
        and task lists (nested), blockquotes, tables, rules, and fenced
        code (``` or ~~~) with a language label. Unknown markup is
        shown as-is rather than swallowed.
        """
        width = self.width
        raw_lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
        out, index, fence = [], 0, None
        while index < len(raw_lines):
            line = raw_lines[index].rstrip()
            stripped = line.strip()
            fence_match = re.match(r"^\s*(`{3,}|~{3,})\s*([\w+.-]*)\s*$", line)
            if fence is not None:
                if fence_match and fence_match.group(1)[0] == fence[0] \
                        and len(fence_match.group(1)) >= fence[1]:
                    fence = None
                else:
                    out.append(self._fit("  " + line.expandtabs(4), width))
                index += 1
                continue
            if fence_match:
                fence = (fence_match.group(1)[0], len(fence_match.group(1)))
                if fence_match.group(2):
                    out.append(self.paint(f"  {fence_match.group(2)}", self.palette.dim))
                index += 1
                continue
            if not stripped:
                out.append("")
                index += 1
                continue
            if "|" in line and index + 1 < len(raw_lines) and "-" in raw_lines[index + 1] \
                    and re.match(r"^\s*\|?[\s:|-]+\|?\s*$", raw_lines[index + 1]):
                rows = []
                while index < len(raw_lines) and "|" in raw_lines[index]:
                    if not re.match(r"^\s*\|?[\s:|-]+\|?\s*$", raw_lines[index]):
                        rows.append([c.strip() for c in
                                     raw_lines[index].strip().strip("|").split("|")])
                    index += 1
                joiner = f" {self.glyph('│', '|')} "
                for row in rows:
                    out.extend(wrap_text(joiner.join(self._inline(c) for c in row),
                                         width, indent="  "))
                continue
            heading = re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", stripped)
            setext = index + 1 < len(raw_lines) and re.match(
                r"^\s*(=+|-+)\s*$", raw_lines[index + 1]) and not re.match(
                r"^\s*([-*+]|\d+[.)])\s", line)
            if heading or setext:
                title = heading.group(2) if heading else stripped
                rendered = self.paint(self._inline(title),
                                      self.palette.bold, self.palette.accent)
                out.extend(wrap_text(rendered, width))
                index += 1 if heading else 2
                continue
            if re.match(r"^([-*_])(\s*\1){2,}\s*$", stripped):
                out.append(self.paint(self.glyph("─", "-") * min(width, 40),
                                      self.palette.dim))
                index += 1
                continue
            quote = re.match(r"^\s*>\s?(.*)$", line)
            if quote:
                out.extend(wrap_text(self._inline(quote.group(1)), width,
                                     indent=f"{self.glyph('│', '|')} "))
                index += 1
                continue
            task = re.match(r"^(\s*)[-*+]\s+\[( |x|X)\]\s+(.*)$", line)
            bullet = re.match(r"^(\s*)[-*+]\s+(.*)$", line)
            numbered = re.match(r"^(\s*)(\d+)[.)]\s+(.*)$", line)
            if task or bullet or numbered:
                match = task or bullet or numbered
                indent = "  " * min(4, len(match.group(1).expandtabs(4)) // 2)
                if task:
                    done = task.group(2).lower() == "x"
                    mark = self.glyph("☑" if done else "☐", "[x]" if done else "[ ]")
                    body = task.group(3)
                elif numbered:
                    mark, body = f"{numbered.group(2)}.", numbered.group(3)
                else:
                    mark, body = self.glyph("•", "-"), bullet.group(2)
                prefix = f"{indent}{mark} "
                wrapped = wrap_text(self._inline(body), width - visible_width(prefix))
                out.append(prefix + (wrapped[0] if wrapped else ""))
                out.extend(" " * visible_width(prefix) + part for part in wrapped[1:])
                index += 1
                continue
            out.extend(wrap_text(self._inline(stripped), width))
            index += 1
        while out and out[-1] == "":
            out.pop()
        while out and out[0] == "":
            out.pop(0)
        return "\n".join(out)

    def code_block(self, code: str, language: str = "") -> str:
        fence = f"```{language}" if language else "```"
        return self.markdown(f"{fence}\n{code}\n```")

    def stream(self) -> "StreamRenderer":
        return StreamRenderer(self)


class StreamRenderer:
    """Line-buffered streaming Markdown for token-by-token replies.

    Chunks may split anywhere -- mid-word, mid-fence, between ``\r``
    and ``\n``. Only completed lines are rendered and returned (with a
    trailing newline), so partial Markdown never flashes half-formatted
    and a fence opened in one chunk stays open across chunks. Call
    :meth:`flush` at end of stream for the final partial line.
    """

    def __init__(self, renderer: Optional[Renderer] = None):
        self.renderer = renderer or Renderer()
        self._buffer = ""
        self._fence = None

    def _render_line(self, line: str) -> str:
        fence_match = re.match(r"^\s*(`{3,}|~{3,})\s*([\w+.-]*)\s*$", line)
        if self._fence is not None:
            if fence_match and fence_match.group(1)[0] == self._fence[0] \
                    and len(fence_match.group(1)) >= self._fence[1]:
                self._fence = None
                return ""
            return self.renderer._fit("  " + line.expandtabs(4), self.renderer.width)
        if fence_match:
            self._fence = (fence_match.group(1)[0], len(fence_match.group(1)))
            if fence_match.group(2):
                return self.renderer.paint(f"  {fence_match.group(2)}",
                                           self.renderer.palette.dim)
            return ""
        return self.renderer.markdown(line) if line.strip() else ""

    def feed(self, chunk: str) -> str:
        """Add a chunk; return newly completed rendered lines."""
        self._buffer += str(chunk or "")
        rendered = []
        while True:
            match = re.search(r"\r\n|\n|\r(?!$)", self._buffer)
            if not match:
                break
            line = self._buffer[:match.start()]
            self._buffer = self._buffer[match.end():]
            rendered.append(self._render_line(line.rstrip()))
        return "\n".join(rendered) + "\n" if rendered else ""

    def flush(self) -> str:
        """Render whatever partial line remains at end of stream."""
        line, self._buffer, self._fence = self._buffer, "", None
        if not line.strip():
            return ""
        rendered = self._render_line(line.rstrip())
        return rendered + "\n" if rendered else ""
