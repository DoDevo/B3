"""Terminal rendering for B3: banner, status line, prompt, and messages.

Original, standard-library-only presentation helpers. Everything is a
pure string builder (nothing prints), so the CLI, a future full-screen
TUI, and tests share one look: boxed startup banner, one-line status
bar with context meter, ``B3 >`` prompt and input box, footer key
hints, slash-command suggestions, spinner/thinking/tool/notice lines,
light Markdown, and a line-buffered streaming renderer.

Colour decision: ``NO_COLOR`` (any value), ``CLICOLOR=0``,
``FORCE_COLOR=0``, ``TERM=dumb``, or a non-TTY stream turns colour
off, and B3's plain fallback is then ASCII-only (``+--+`` boxes,
``-\\|/`` spinner) so redirected output and legacy Windows consoles
stay readable. ``FORCE_COLOR``/``CLICOLOR_FORCE`` with a truthy value
forces colour on. Unicode glyphs need colour on plus a UTF-8-capable
terminal (Windows Terminal/ConEmu count despite a legacy code page);
either can be forced explicitly for tests. Width is re-read on every
access unless fixed, so a terminal resize shows in the next redraw.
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
    """True when ANSI colour is welcome on ``stream`` (see module docs)."""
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
    """True when the terminal can show box/spinner glyphs.

    ``B3_ASCII`` or ``TERM=dumb`` forces ASCII. Windows Terminal,
    ConEmu, and ANSICON count as Unicode despite reporting a legacy
    code page. Otherwise the stream encoding, then the locale.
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

    Applies to stdout and stderr (status/spinner lines may go to
    either), checks the current mode first, no-op elsewhere, and is
    safe to call repeatedly. Returns True when VT is available.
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
        for handle_id in (-11, -12):
            handle = kernel32.GetStdHandle(handle_id)
            mode = ctypes.c_uint32()
            if not kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
                continue
            new_mode = mode.value | 0x0004 | 0x0001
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


def truncate(text: str, width: int, ellipsis: str = "...") -> str:
    """Fit ``text`` into ``width`` columns, ANSI-aware.

    Escapes are kept whole and count as zero, wide characters are
    never split, and truncated coloured text is closed with a reset.
    """
    text = str(text)
    if width <= 0:
        return ""
    if visible_width(text) <= width:
        return text
    mark = ellipsis if visible_width(ellipsis) <= width else "." * width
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


def pad(text: str, width: int, align: str = "left") -> str:
    """Pad/truncate ``text`` to exactly ``width`` columns."""
    fitted = truncate(text, width, ellipsis="")
    gap = " " * max(0, width - visible_width(fitted))
    if align == "right":
        return gap + fitted
    if align == "center":
        left = len(gap) // 2
        return gap[:left] + fitted + gap[left:]
    return fitted + gap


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
    """Word-wrap to ``width`` columns with ``indent``; keeps line
    breaks, expands tabs, hard-splits an over-long word."""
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


def format_tokens(count) -> str:
    """Compact token count: ``?``, ``999``, ``1.5k``, ``84k``, ``1.5M``."""
    if count is None:
        return "?"
    try:
        value = max(0.0, float(count))
    except (TypeError, ValueError):
        return "?"
    for limit, suffix, scale in ((999_950, "M", 1_000_000), (999.5, "k", 1_000)):
        if value >= limit:
            scaled = value / scale
            text = f"{scaled:.1f}"
            if text.endswith(".0") and scaled >= 10:
                text = text[:-2]
            return text + suffix
    return str(int(value))


def format_elapsed(seconds) -> str:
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
    """Context usage 0-100, or None when either side is unknown."""
    if used is None or total is None:
        return None
    try:
        used_f, total_f = float(used), float(total)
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
    accent: str = "36"
    success: str = "32"
    warning: str = "33"
    error: str = "31"
    dim: str = "2"
    bold: str = "1"


class Renderer:
    """Builds every piece of B3 terminal chrome as strings.

    ``width=None`` follows the live terminal (resizes included); an
    explicit width is fixed, and most builders also accept a per-call
    ``width``. ``env`` overrides the environment used for colour and
    Unicode decisions; ``color``/``unicode`` force them directly.
    """
    SPINNER_UNICODE = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
    SPINNER_ASCII = "-\\|/"
    DEFAULT_HINTS = (
        "/ commands", "Enter send", "Tab complete", "Esc close",
        "Ctrl+J newline", "↑↓ history", "Ctrl+C cancel", "Ctrl+D exit",
    )

    def __init__(self, stream=None, env: Optional[Mapping[str, str]] = None,
                 width: Optional[int] = None, color: Optional[bool] = None,
                 unicode: Optional[bool] = None,
                 palette: Optional[Palette] = None):
        self.stream = sys.stdout if stream is None else stream
        self.env = env
        self._fixed_width = max(20, int(width)) if width else None
        self.color = supports_color(self.stream, env) if color is None else bool(color)
        if unicode is None:
            unicode = self.color and supports_unicode(self.stream, env)
        self.unicode = bool(unicode)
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

    def _width(self, width: Optional[int]) -> int:
        return max(20, int(width)) if width else self.width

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

    def box(self, lines: Sequence[str], title: str = "",
            width: Optional[int] = None) -> str:
        """Boxed lines, optionally titled in the top border."""
        width = self._width(width)
        inner = width - 4
        if self.unicode:
            top_left, top_right, bottom_left, bottom_right = "╭", "╮", "╰", "╯"
            horizontal, side = "─", "│"
        else:
            top_left = top_right = bottom_left = bottom_right = "+"
            horizontal, side = "-", "|"
        if _clean(title):
            label = " " + self._fit(_clean(title), max(4, width - 8)) + " "
            top = top_left + horizontal + label
            top += horizontal * max(0, width - visible_width(top) - 1) + top_right
        else:
            top = top_left + horizontal * (width - 2) + top_right
        bottom = bottom_left + horizontal * (width - 2) + bottom_right
        body = []
        for line in lines:
            for part in str(line).splitlines() or [""]:
                fitted = self._fit(part, inner)
                body.append(f"{side} {fitted}{' ' * (inner - visible_width(fitted))} {side}")
        return "\n".join([top, *body, bottom])

    def rule(self, label: str = "", width: Optional[int] = None) -> str:
        """Horizontal rule, optionally labelled, exactly ``width`` wide."""
        width = self._width(width)
        char = self.glyph("─", "-")
        if not _clean(label):
            return self.paint(char * width, self.palette.dim)
        prefix = char * 2 + " " + self._fit(_clean(label), max(4, width - 6)) + " "
        return self.paint(prefix + char * max(0, width - visible_width(prefix)),
                          self.palette.dim)

    def banner(self, version: str = "", model: str = "", provider: str = "",
               device: str = "", session: str = "", cwd: str = "",
               used=None, total=None, context_used=None, context_limit=None,
               hints: Optional[Sequence[str]] = None,
               width: Optional[int] = None) -> str:
        """Boxed startup banner: brand, model/provider, context, hints."""
        width = self._width(width)
        inner = max(10, width - 4)
        used = context_used if context_used is not None else used
        total = context_limit if context_limit is not None else total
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
            facts.append(("context", f"{self.context_meter(used, total)} "
                                     f"{format_tokens(used)}/{format_tokens(total)}"))
        label_width = max((len(name) for name, _ in facts), default=0)
        for name, value in facts:
            lines.append(f"{name.ljust(label_width)}  {value}")
        lines.append(self.footer_hints(inner, hints))
        return self.box(lines, width=width)

    def context_meter(self, used=None, total=None, cells: int = 10) -> str:
        """``ctx [█████░░░░░] 50%``; ``12k tokens`` when total unknown;
        empty when nothing is known."""
        if used is None:
            return ""
        percent = context_percent(used, total)
        if percent is None:
            return f"{format_tokens(used)} tokens"
        cells = max(1, int(cells or 10))
        filled = max(0, min(cells, round(cells * percent / 100)))
        bar = self.glyph("█", "#") * filled + self.glyph("░", "-") * (cells - filled)
        if percent >= 90:
            bar = self.paint(bar, self.palette.error)
        elif percent >= 75:
            bar = self.paint(bar, self.palette.warning)
        return f"ctx [{bar}] {percent}%"

    def status_line(self, config=None, *, model: str = "", provider: str = "",
                    device: str = "", session: str = "", used=None, total=None,
                    context_used=None, context_limit=None, state: str = "ready",
                    elapsed: Optional[float] = None,
                    width: Optional[int] = None) -> str:
        """One-line status: state, device, provider, model, context.

        Accepts keyword facts or a config object/dict, so a caller
        holding only the config still gets a truthful line. When the
        line is too wide, provider drops first, then device, session,
        elapsed, and token counts; model and meter stay longest.
        """
        width = self._width(width)
        if isinstance(config, str) and not model:
            model = config
        elif config is not None:
            model = model or str(_field(config, "model", "model_name"))
            provider = provider or str(_field(config, "provider", "provider_name"))
            device = device or str(_field(config, "device", "device_name"))
            session = session or str(_field(config, "session", "session_id"))
            if used is None:
                used = _field(config, "used", "used_tokens", "context_used") or None
            if total is None:
                total = _field(config, "total", "total_tokens", "context_total",
                               "context_limit", "context_window") or None
            state = str(_field(config, "state") or state)
        used = context_used if context_used is not None else used
        total = context_limit if context_limit is not None else total
        icons = {
            "ready": ("●", "*", self.palette.success),
            "thinking": ("◐", "~", self.palette.accent),
            "working": ("◐", "~", self.palette.accent),
            "tool": ("⚙", "@", self.palette.accent),
            "error": ("✗", "[x]", self.palette.error),
            "done": ("✓", "[ok]", self.palette.success),
        }
        icon, ascii_icon, code = icons.get(str(state).lower(), icons["ready"])
        head = self.paint(self.glyph(icon, ascii_icon), code)
        head += f" B3 {_clean(state).lower() or 'ready'}"
        # (drop priority, text); lower drops earlier.
        parts = [(9, head)]
        if _clean(device):
            parts.append((2, _clean(device)))
        if _clean(provider):
            parts.append((1, _clean(provider)))
        if _clean(model):
            parts.append((8, _clean(model)))
        if _clean(session):
            parts.append((3, f"session {_clean(session)}"))
        if elapsed is not None:
            parts.append((4, format_elapsed(elapsed)))
        meter = self.context_meter(used, total)
        if meter:
            parts.append((9, meter))
        if context_percent(used, total) is not None:
            parts.append((5, f"{format_tokens(used)}/{format_tokens(total)}"))
        separator = f" {self.glyph('·', '|')} "
        while len(parts) > 1 and visible_width(
                separator.join(text for _, text in parts)) > width:
            drop = min(range(len(parts)), key=lambda i: parts[i][0])
            if parts[drop][0] >= 9:
                break
            parts.pop(drop)
        line = separator.join(text for _, text in parts)
        return self._fit(line, width) if visible_width(line) > width else line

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

    def footer(self, config=None, hints: Optional[Sequence[str]] = None,
               width: Optional[int] = None) -> str:
        """Dim footer line under the prompt (config arg accepted, unused)."""
        if isinstance(config, (list, tuple)) and hints is None:
            hints = config  # type: ignore[assignment]
        return self.paint(self.footer_hints(self._width(width), hints),
                          self.palette.dim)

    def prompt(self, label: str = "") -> str:
        """``B3 ❯ `` (plain: ``B3 > ``), optionally with a label."""
        text = f"B3 {self.glyph('❯', '>')} "
        if _clean(label):
            text += _clean(label) + " "
        return self.paint(text, self.palette.bold, self.palette.accent)

    def input_box(self, text: str = "",
                  placeholder: str = "Ask B3 anything...",
                  width: Optional[int] = None) -> str:
        """Boxed input area; multi-line text keeps its line breaks."""
        prefix = f"B3 {self.glyph('❯', '>')} "
        lines = []
        for index, raw in enumerate(str(text).splitlines() or [""]):
            head = prefix if index == 0 else " " * visible_width(prefix)
            if raw:
                lines.append(head + raw)
            elif index == 0 and placeholder:
                lines.append(head + self.paint(_clean(placeholder), self.palette.dim))
            else:
                lines.append(head.rstrip())
        return self.box(lines, width=self._width(width))

    def suggestions(self, items: Sequence, selected: int = 0,
                    max_rows: int = 8, limit: Optional[int] = None,
                    width: Optional[int] = None) -> str:
        """Slash popup rows; the window always contains the selection.

        Items are ``(name, description)`` pairs or bare names. Hidden
        matches are counted on a final ``+N more`` row.
        """
        rows = []
        for item in items or []:
            if isinstance(item, (tuple, list)):
                name = str(item[0])
                desc = _clean(item[1]) if len(item) > 1 else ""
            else:
                name, desc = str(item), ""
            rows.append((name if name.startswith("/") else "/" + name.lstrip("/"), desc))
        if not rows:
            return ""
        max_rows = max(1, int(limit or max_rows or 8))
        selected %= len(rows)
        start = min(max(0, selected - max_rows // 2), max(0, len(rows) - max_rows))
        window = rows[start:start + max_rows]
        name_width = max(len(name) for name, _ in window)
        marker = self.glyph("❯", ">")
        room = max(8, self._width(width) - 1)
        lines = []
        for offset, (name, desc) in enumerate(window):
            index = start + offset
            row = f"{marker if index == selected else ' '} {name.ljust(name_width)}"
            if desc:
                row += " " * 2 + desc
            row = self._fit(row.rstrip(), room)
            code = (self.palette.bold, self.palette.accent) if index == selected else (self.palette.dim,)
            lines.append(self.paint(row, *code))
        hidden = len(rows) - len(window)
        if hidden > 0:
            lines.append(self.paint(f"+{hidden} more", self.palette.dim))
        return "\n".join(lines)

    def spinner(self, tick: int = 0, label: str = "Thinking",
                elapsed: Optional[float] = None) -> str:
        frames = self.SPINNER_UNICODE if self.unicode else self.SPINNER_ASCII
        frame = frames[int(tick or 0) % len(frames)]
        text = _clean(label) or "Thinking"
        if not text.endswith(("...", "…", ".")):
            text += "..."
        line = f"{self.paint(frame, self.palette.accent)} {text}"
        if elapsed is not None:
            line += f" ({format_elapsed(elapsed)})"
        return self._fit(line, self.width)

    def thinking_line(self, tick: int = 0, elapsed: Optional[float] = None,
                      label: str = "Thinking") -> str:
        return self.spinner(tick, label, elapsed)

    def thinking(self, tick: int = 0, elapsed: Optional[float] = None,
                 label: str = "Thinking") -> str:
        return self.thinking_line(tick, elapsed, label)

    def tool_line(self, name: str, detail: str = "", state: str = "running",
                  elapsed: Optional[float] = None) -> str:
        """One tool-activity row: running / ``[ok]`` done / ``[x]`` error."""
        state = str(state or "running").lower()
        if state in ("done", "ok", "success", "complete", "completed"):
            icon, ascii_icon, code = "✓", "[ok]", self.palette.success
        elif state in ("error", "failed", "failure"):
            icon, ascii_icon, code = "✗", "[x]", self.palette.error
        else:
            icon, ascii_icon, code = "⚙", "*", self.palette.accent
        line = f"{self.paint(self.glyph(icon, ascii_icon), code)} {_clean(name)}"
        if _clean(detail):
            line += " " * 2 + self.paint(_clean(detail), self.palette.dim)
        if elapsed is not None:
            line += f" ({format_elapsed(elapsed)})"
        return self._fit(line, self.width)

    def notice(self, text: str, level: str = "info") -> str:
        """One-line notice: info / success / warning / error."""
        icons = {
            "info": ("●", "[i]", self.palette.accent),
            "success": ("✓", "[ok]", self.palette.success),
            "ok": ("✓", "[ok]", self.palette.success),
            "warning": ("⚠", "[!]", self.palette.warning),
            "warn": ("⚠", "[!]", self.palette.warning),
            "error": ("✗", "[x]", self.palette.error),
        }
        icon, ascii_icon, code = icons.get(str(level).lower(), icons["info"])
        line = f"{self.paint(self.glyph(icon, ascii_icon), code)} {_clean(text)}"
        return self._fit(line, self.width)

    def message(self, role: str, text: str,
                width: Optional[int] = None) -> str:
        """A chat message: role heading, Markdown body indented two."""
        width = self._width(width)
        key = _clean(role).lower()
        if key in ("user", "you", "human"):
            head = f"{self.glyph('❯', '>')} You"
        elif key in ("assistant", "b3", "ai", ""):
            head = "B3"
        else:
            head = _clean(role).title()
        head = self.paint(head, self.palette.bold, self.palette.accent)
        body = self.markdown(text, width=max(20, width - 2))
        if not body:
            return head
        indented = "\n".join(" " * 2 + line if line else ""
                              for line in body.splitlines())
        return f"{head}\n{indented}"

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

    def markdown(self, text: str, width: Optional[int] = None) -> str:
        """Light Markdown to terminal text, wrapped to ``width``.

        ATX/setext headings, bold/italic/code/links, bullet, numbered
        and task lists (nested), blockquotes, tables, rules, and
        fenced code (``` or ~~~) with a language label. Unknown
        markup is shown as-is rather than swallowed.
        """
        width = self._width(width)
        raw_lines = str(text or "").replace("\r\n", "\n").replace("\r", "\n").split("\n")
        out, index, fence = [], 0, None
        while index < len(raw_lines):
            line = raw_lines[index].rstrip()
            stripped = line.strip()
            fence_match = re.match(r"^\s*(`{3,}|~{3,})\s*([\w+.-]*)\s*$", line)
            if fence is not None:
                if fence_match and fence_match.group(1)[0] == fence[0] and len(fence_match.group(1)) >= fence[1]:
                    fence = None
                else:
                    out.append(self._fit(" " * 2 + line.expandtabs(4), width))
                index += 1
                continue
            if fence_match:
                fence = (fence_match.group(1)[0], len(fence_match.group(1)))
                if fence_match.group(2):
                    out.append(self.paint(" " * 2 + fence_match.group(2), self.palette.dim))
                index += 1
                continue
            if not stripped:
                out.append("")
                index += 1
                continue
            if "|" in line and index + 1 < len(raw_lines) and "-" in raw_lines[index + 1] and re.match(r"^\s*\|?[\s:|-]+\|?\s*$", raw_lines[index + 1]):
                rows = []
                while index < len(raw_lines) and "|" in raw_lines[index]:
                    if not re.match(r"^\s*\|?[\s:|-]+\|?\s*$", raw_lines[index]):
                        rows.append([c.strip() for c in raw_lines[index].strip().strip("|").split("|")])
                    index += 1
                joiner = f" {self.glyph('│', '|')} "
                for row in rows:
                    out.extend(wrap_text(joiner.join(self._inline(c) for c in row), width, indent=" " * 2))
                continue
            heading = re.match(r"^(#{1,6})\s+(.*?)\s*#*\s*$", stripped)
            setext = index + 1 < len(raw_lines) and re.match(r"^\s*(=+|-+)\s*$", raw_lines[index + 1]) and not re.match(r"^\s*([-*+]|\d+[.)])\s", line)
            if heading or setext:
                title = heading.group(2) if heading else stripped
                rendered = self.paint(self._inline(title), self.palette.bold, self.palette.accent)
                out.extend(wrap_text(rendered, width))
                index += 1 if heading else 2
                continue
            if re.match(r"^([-*_])(\s*\1){2,}\s*$", stripped):
                out.append(self.paint(self.glyph("─", "-") * min(width, 40), self.palette.dim))
                index += 1
                continue
            quote = re.match(r"^\s*>\s?(.*)$", line)
            if quote:
                out.extend(wrap_text(self._inline(quote.group(1)), width, indent=f"{self.glyph('│', '|')} "))
                index += 1
                continue
            task = re.match(r"^(\s*)[-*+]\s+\[( |x|X)\]\s+(.*)$", line)
            bullet = re.match(r"^(\s*)[-*+]\s+(.*)$", line)
            numbered = re.match(r"^(\s*)(\d+)[.)]\s+(.*)$", line)
            if task or bullet or numbered:
                match = task or bullet or numbered
                indent = " " * 2 * min(4, len(match.group(1).expandtabs(4)) // 2)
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

    def code_block(self, code: str, language: str = "",
                   width: Optional[int] = None) -> str:
        """Fenced code with a language label; long lines clip with ..."""
        fence = f"```{language}" if language else "```"
        return self.markdown(f"{fence}\n{code}\n```", width=width)

    def stream(self) -> "StreamRenderer":
        return StreamRenderer(self)


class StreamRenderer:
    """Line-buffered streaming Markdown for token-by-token replies.

    Chunks may split anywhere -- mid-word, mid-fence, between ``\r``
    and ``\n``. Only completed lines are rendered and returned (with
    a trailing newline), so partial Markdown never flashes
    half-formatted and a fence opened in one chunk stays open across
    chunks. Call :meth:`flush` at end of stream.
    """
    def __init__(self, renderer: Optional[Renderer] = None):
        self.renderer = renderer or Renderer()
        self._buffer = ""
        self._fence = None

    def _render_line(self, line: str) -> str:
        fence_match = re.match(r"^\s*(`{3,}|~{3,})\s*([\w+.-]*)\s*$", line)
        if self._fence is not None:
            if fence_match and fence_match.group(1)[0] == self._fence[0] and len(fence_match.group(1)) >= self._fence[1]:
                self._fence = None
                return ""
            return self.renderer._fit(" " * 2 + line.expandtabs(4), self.renderer.width)
        if fence_match:
            self._fence = (fence_match.group(1)[0], len(fence_match.group(1)))
            if fence_match.group(2):
                return self.renderer.paint(" " * 2 + fence_match.group(2), self.renderer.palette.dim)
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
