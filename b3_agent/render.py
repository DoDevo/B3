"""Terminal rendering for B3: banner, status line, prompt, and messages.

Original, standard-library-only presentation helpers. Everything here is a
pure string builder (nothing prints), so the CLI, a future full-screen TUI,
and tests can share the same look:

- a boxed startup banner with device / model / provider / context details
- a one-line status bar with a context-usage meter
- the input prompt, an input box, and footer key hints
- slash-command suggestion lists (the popup shown while typing "/")
- spinner, thinking, and tool-activity lines
- message and code-block framing with light Markdown handling

Colour and box-drawing characters are used only on a real terminal.
``NO_COLOR``, ``TERM=dumb``, ``CLICOLOR=0``, or a non-TTY stream (pipe, file,
CI log) all fall back to plain ASCII with no escape codes, which keeps
redirected output and Termux/legacy Windows consoles readable.
"""

from __future__ import annotations

import os
import re
import shutil
import sys
import textwrap
import unicodedata
from dataclasses import dataclass
from typing import Iterable, Mapping, Optional, Sequence, Tuple, Union

__all__ = [
    "Palette",
    "Renderer",
    "supports_color",
    "terminal_width",
    "strip_ansi",
    "visible_width",
    "truncate",
    "pad",
    "wrap_text",
    "format_tokens",
    "format_elapsed",
    "context_percent",
]

_ANSI_RE = re.compile(r"\x1b\[[0-9;]*m")


# ---------------------------------------------------------------------------
# Terminal capability detection
# ---------------------------------------------------------------------------

def supports_color(stream=None, env: Optional[Mapping[str, str]] = None) -> bool:
    """Return True when ANSI colour is welcome on ``stream``.

    ``NO_COLOR`` (any value, including empty) always wins, then an explicit
    ``FORCE_COLOR``/``CLICOLOR_FORCE``, then ``TERM=dumb`` / ``CLICOLOR=0``,
    and finally whether the stream is attached to a terminal.
    """
    env = os.environ if env is None else env
    if "NO_COLOR" in env:
        return False
    if env.get("FORCE_COLOR", "").lower() in {"1", "2", "3", "true"}:
        return True
    if env.get("CLICOLOR_FORCE", "") not in {"", "0"}:
        return True
    if env.get("TERM", "").lower() == "dumb":
        return False
    if env.get("CLICOLOR", "") == "0":
        return False
    stream = sys.stdout if stream is None else stream
    isatty = getattr(stream, "isatty", None)
    try:
        return bool(isatty and isatty())
    except Exception:
        return False


def terminal_width(stream=None, env: Optional[Mapping[str, str]] = None,
                   default: int = 80) -> int:
    """Best-effort terminal width in columns, clamped to a sane range."""
    env = os.environ if env is None else env
    columns = env.get("COLUMNS", "")
    if columns.isdigit() and int(columns) > 0:
        return max(20, min(int(columns), 240))
    try:
        width = shutil.get_terminal_size((default, 24)).columns
    except Exception:
        width = default
    return max(20, min(width or default, 240))


def _looks_utf8(stream, env: Mapping[str, str]) -> bool:
    encoding = (getattr(stream, "encoding", None) or "").lower()
    if "utf" in encoding:
        return True
    for key in ("LC_ALL", "LC_CTYPE", "LANG"):
        if "utf" in env.get(key, "").lower():
            return True
    return env.get("PYTHONUTF8", "") == "1"


def _enable_windows_ansi() -> None:
    """Turn on VT escape processing in legacy Windows consoles (best effort)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        kernel32 = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel32.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if kernel32.GetConsoleMode(handle, ctypes.byref(mode)):
            kernel32.SetConsoleMode(handle, mode.value | 0x0004)
    except Exception:
        pass


# ---------------------------------------------------------------------------
# Width-aware text helpers (ANSI escapes and wide characters do not count)
# ---------------------------------------------------------------------------

def strip_ansi(text: str) -> str:
    return _ANSI_RE.sub("", text)


def visible_width(text: str) -> int:
    width = 0
    for char in strip_ansi(text):
        if unicodedata.combining(char):
            continue
        width += 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
    return width


def truncate(text: str, width: int, ellipsis: str = "...") -> str:
    """Shorten plain ``text`` to at most ``width`` visible columns."""
    if width <= 0:
        return ""
    if visible_width(text) <= width:
        return text
    if width <= len(ellipsis):
        return ellipsis[:width]
    budget = width - len(ellipsis)
    out, used = [], 0
    for char in text:
        step = 2 if unicodedata.east_asian_width(char) in {"W", "F"} else 1
        if used + step > budget:
            break
        out.append(char)
        used += step
    return "".join(out).rstrip() + ellipsis


def pad(text: str, width: int, align: str = "left") -> str:
    """Pad ``text`` (ANSI-aware) to ``width`` visible columns."""
    gap = width - visible_width(text)
    if gap <= 0:
        return text
    if align == "right":
        return " " * gap + text
    if align == "center":
        left = gap // 2
        return " " * left + text + " " * (gap - left)
    return text + " " * gap


def wrap_text(text: str, width: int) -> list:
    """Wrap paragraphs to ``width`` columns, keeping blank lines."""
    width = max(8, width)
    lines: list = []
    for paragraph in str(text).split("\n"):
        if not paragraph.strip():
            lines.append("")
            continue
        lines.extend(textwrap.wrap(
            paragraph, width=width, break_long_words=True,
            break_on_hyphens=False, expand_tabs=True,
        ) or [""])
    return lines


def format_tokens(count: Optional[float]) -> str:
    """Compact token count: 950, 12.4k, 200k, 1.5M."""
    if count is None:
        return "?"
    count = float(count)
    if count < 1000:
        return str(int(count))
    if count < 1_000_000:
        value = count / 1000.0
        return (f"{value:.1f}".removesuffix(".0") + "k" if value < 100 else f"{value:.0f}k")
    value = count / 1_000_000.0
    return (f"{value:.1f}".removesuffix(".0") + "M" if value < 100 else f"{value:.0f}M")


def format_elapsed(seconds: Optional[float]) -> str:
    if seconds is None:
        return ""
    seconds = max(0.0, float(seconds))
    if seconds < 60:
        return f"{seconds:.1f}s" if seconds < 10 else f"{seconds:.0f}s"
    minutes, rest = divmod(int(seconds), 60)
    return f"{minutes}m {rest:02d}s"


def context_percent(used: Optional[float], limit: Optional[float]) -> Optional[int]:
    if used is None or not limit:
        return None
    return max(0, min(100, round(100.0 * float(used) / float(limit))))


# ---------------------------------------------------------------------------
# Palette and renderer
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Palette:
    """SGR parameter strings for each named role (B3 teal/violet scheme)."""

    accent: str = "38;5;44"     # teal
    accent2: str = "38;5;141"   # violet
    muted: str = "38;5;245"     # grey
    ok: str = "38;5;78"         # green
    warn: str = "38;5;214"      # amber
    danger: str = "38;5;203"    # red
    code: str = "38;5;117"      # pale blue


_STYLES = {"bold": "1", "dim": "2", "italic": "3", "underline": "4",
           "reverse": "7"}

# Original B3 wordmark, drawn for this project.
_WORDMARK = (
    " ____  ____  ",
    "| __ )|___ /  ",
    "|  _ \\  |_ \\  ",
    "| |_) |___) | ",
    "|____/|____/  ",
)

Suggestion = Union[str, Tuple[str, str]]


class Renderer:
    """Builds B3 terminal strings for one output stream.

    Parameters let callers (and tests) force behaviour: ``color`` and
    ``unicode`` default to auto-detection; ``width`` defaults to the
    terminal width. Plain mode (no colour) also uses ASCII framing unless
    ``unicode=True`` is passed explicitly.
    """

    def __init__(self, stream=None, env: Optional[Mapping[str, str]] = None,
                 width: Optional[int] = None, color: Optional[bool] = None,
                 unicode: Optional[bool] = None,
                 palette: Optional[Palette] = None) -> None:
        self.stream = sys.stdout if stream is None else stream
        self.env = os.environ if env is None else env
        self.width = width if width else terminal_width(self.stream, self.env)
        self.color = supports_color(self.stream, self.env) if color is None else color
        if unicode is None:
            unicode = bool(self.color and _looks_utf8(self.stream, self.env))
        self.unicode = unicode
        self.palette = palette or Palette()
        if self.color:
            _enable_windows_ansi()
        if self.unicode:
            self._box = ("╭", "╮", "╰", "╯", "─", "│")
        else:
            self._box = ("+", "+", "+", "+", "-", "|")

    # -- primitives --------------------------------------------------------

    def paint(self, text: str, *styles: str) -> str:
        """Wrap ``text`` in ANSI codes for named styles/roles (plain: no-op)."""
        if not self.color or not text or not styles:
            return text
        codes = []
        for style in styles:
            if style in _STYLES:
                codes.append(_STYLES[style])
            elif hasattr(self.palette, style):
                codes.append(getattr(self.palette, style))
        if not codes:
            return text
        return f"\x1b[{';'.join(codes)}m{text}\x1b[0m"

    @property
    def _sep(self) -> str:
        return " · " if self.unicode else " | "

    @property
    def _ellipsis(self) -> str:
        return "…" if self.unicode else "..."

    def _fit(self, text: str, width: int) -> str:
        return truncate(text, width, self._ellipsis)

    def rule(self, label: str = "", width: Optional[int] = None) -> str:
        width = max(10, width or self.width)
        line = self._box[4]
        if not label:
            return self.paint(line * width, "muted")
        label = " " + self._fit(label, width - 6) + " "
        left = line * 2
        right = line * max(0, width - 2 - visible_width(label))
        return self.paint(left, "muted") + self.paint(label, "accent", "bold") \
            + self.paint(right, "muted")

    def box(self, lines: Sequence[str], title: str = "",
            width: Optional[int] = None, style: str = "accent") -> str:
        """Frame ``lines`` in a rounded (or ASCII) box, title in the top edge."""
        width = max(12, width or min(self.width, 110))
        inner = width - 4
        tl, tr, bl, br, horiz, vert = self._box
        if title:
            shown = " " + self._fit(title, width - 7) + " "
            top = tl + horiz + shown + horiz * max(
                0, width - 3 - visible_width(shown)) + tr
        else:
            top = tl + horiz * (width - 2) + tr
        rows = [self.paint(top, style)]
        for line in lines:
            body = pad(line, inner) if visible_width(line) <= inner \
                else pad(self._fit(strip_ansi(line), inner), inner)
            rows.append(self.paint(vert, style) + " " + body + " "
                        + self.paint(vert, style))
        rows.append(self.paint(bl + horiz * (width - 2) + br, style))
        return "\n".join(rows)

    # -- banner ------------------------------------------------------------

    def banner(self, version: str = "", model: str = "", provider: str = "",
               device: str = "", cwd: str = "", session: str = "",
               context_used: Optional[float] = None,
               context_limit: Optional[float] = None,
               width: Optional[int] = None) -> str:
        """Startup banner: wordmark beside session facts, hints underneath.

        Wide terminals get two columns inside the box; narrow ones stack the
        wordmark above the facts so nothing is clipped.
        """
        width = max(32, width or min(self.width, 100))
        inner = width - 4
        facts = []
        heading = "B3" + (f" v{version}" if version else "")
        facts.append(self.paint(heading, "accent", "bold")
                     + self.paint("  terminal agent", "muted"))
        facts.append(self.paint("Ask anything, or type / for commands.", "muted"))
        rows = [("Device", device), ("Model", model), ("Provider", provider),
                ("Folder", cwd), ("Session", session)]
        for label, value in rows:
            if value:
                facts.append(self.paint(pad(label, 9), "muted") + str(value))
        percent = context_percent(context_used, context_limit)
        if percent is not None:
            facts.append(self.paint(pad("Context", 9), "muted")
                         + self.context_meter(context_used, context_limit))
        art = [self.paint(line, "accent" if i % 2 == 0 else "accent2", "bold")
               for i, line in enumerate(_WORDMARK)]
        art_width = max(visible_width(line) for line in _WORDMARK)
        if inner >= art_width + 34:
            info_width = inner - art_width - 3
            body = []
            for i in range(max(len(art), len(facts))):
                left = art[i] if i < len(art) else ""
                right = facts[i] if i < len(facts) else ""
                if visible_width(right) > info_width:
                    right = self._fit(strip_ansi(right), info_width)
                body.append(pad(left, art_width) + "   " + right)
        else:
            body = art + [""] + [self._fit(strip_ansi(f), inner)
                                 if visible_width(f) > inner else f
                                 for f in facts]
        body.append("")
        body.append(self.footer_hints(width=inner))
        return self.box(body, title="B3", width=width)

    # -- status line -------------------------------------------------------

    def context_meter(self, used: Optional[float], limit: Optional[float],
                      cells: int = 10) -> str:
        """``████░░░░░░ 42% (84k/200k)`` — ASCII ``[####------]`` when plain."""
        percent = context_percent(used, limit)
        if percent is None:
            if used is not None:
                return f"{format_tokens(used)} tokens"
            return ""
        filled = round(cells * percent / 100.0)
        if self.unicode:
            bar = "█" * filled + "░" * (cells - filled)
        else:
            bar = "[" + "#" * filled + "-" * (cells - filled) + "]"
        role = "ok" if percent < 70 else "warn" if percent < 90 else "danger"
        return (self.paint(bar, role) + f" {percent}% "
                + self.paint(f"({format_tokens(used)}/{format_tokens(limit)})",
                             "muted"))

    def status_line(self, device: str = "", model: str = "", provider: str = "",
                    state: str = "ready",
                    context_used: Optional[float] = None,
                    context_limit: Optional[float] = None,
                    width: Optional[int] = None) -> str:
        """One-line status: state, device, model, provider, context meter.

        When space runs out, provider is dropped first, then device; the
        state, model, and context meter are the last to go.
        """
        width = max(20, width or self.width)
        icons = {"ready": "●", "idle": "○", "working": "◐", "error": "✗"}
        roles = {"ready": "ok", "idle": "muted", "working": "warn",
                 "error": "danger"}
        label = state or "ready"
        shown_state = f"{icons.get(label, '●')} {label}" if self.unicode else label
        segments = [("state", self.paint(shown_state, roles.get(label, "accent")))]
        if device:
            segments.append(("device", self.paint(str(device), "muted")))
        if model:
            segments.append(("model", self.paint(str(model), "accent", "bold")))
        if provider:
            segments.append(("provider", self.paint(str(provider), "muted")))
        meter = self.context_meter(context_used, context_limit)
        if meter:
            segments.append(("context", meter))
        for drop in ("provider", "device"):
            joined = self.paint(self._sep, "muted").join(s for _, s in segments)
            if visible_width(joined) <= width:
                return joined
            segments = [(k, s) for k, s in segments if k != drop]
        joined = self.paint(self._sep, "muted").join(s for _, s in segments)
        if visible_width(joined) > width:
            joined = self._fit(strip_ansi(joined), width)
        return joined

    # -- prompt, input box, footer -----------------------------------------

    def prompt(self, label: str = "B3") -> str:
        """The input prompt, e.g. ``B3 ❯ `` (plain: ``B3 > ``)."""
        mark = "❯" if self.unicode else ">"
        return self.paint(label, "accent2", "bold") + " " \
            + self.paint(mark, "accent", "bold") + " "

    def input_box(self, text: str = "", width: Optional[int] = None,
                  placeholder: str = "Ask B3 anything") -> str:
        """Framed input area showing the prompt and current text/placeholder."""
        width = max(24, width or min(self.width, 100))
        inner = width - 4
        prompt = self.prompt()
        room = inner - visible_width(prompt)
        if text:
            shown = self._fit(text.replace("\n", " "), room)
        else:
            hint = placeholder + ("…" if self.unicode else "...")
            shown = self.paint(self._fit(hint, room), "muted", "italic")
        return self.box([prompt + shown], width=width, style="accent2")

    def footer_hints(self, hints: Optional[Sequence[Tuple[str, str]]] = None,
                     width: Optional[int] = None) -> str:
        """Dim key hints for under the input, dropped from the right to fit."""
        if hints is None:
            hints = [("/", "commands"), ("Enter", "send"),
                     ("Ctrl+C", "stop"), ("/exit", "quit")]
        width = max(10, width or self.width)
        parts = []
        for key, label in hints:
            part = self.paint(key, "accent") + " " + self.paint(label, "muted")
            trial = parts + [part]
            joined = self.paint(self._sep, "muted").join(trial)
            if visible_width(joined) > width and parts:
                break
            parts = trial
        return self.paint(self._sep, "muted").join(parts)

    # -- slash-command suggestions ------------------------------------------

    def suggestions(self, items: Iterable[Suggestion], selected: int = 0,
                    width: Optional[int] = None, max_rows: int = 8) -> str:
        """Slash-command popup rows: aligned names, dim descriptions.

        ``items`` are ``(name, description)`` pairs (as in ``prompt.COMMANDS``)
        or bare names. The selected row is marked and highlighted, the list
        windows around it, and overflow collapses to a ``+N more`` line.
        """
        entries = []
        for item in items:
            if isinstance(item, (tuple, list)):
                name = str(item[0])
                desc = str(item[1]) if len(item) > 1 else ""
            else:
                name, desc = str(item), ""
            entries.append((name if name.startswith("/") else "/" + name, desc))
        if not entries:
            return ""
        width = max(24, width or min(self.width, 80))
        max_rows = max(1, max_rows)
        selected = max(0, min(selected, len(entries) - 1))
        start = 0
        if len(entries) > max_rows:
            start = max(0, min(selected - max_rows // 2,
                               len(entries) - max_rows))
        shown = entries[start:start + max_rows]
        name_width = min(max(visible_width(n) for n, _ in shown), 20)
        marker = "▸" if self.unicode else ">"
        rows = []
        for offset, (name, desc) in enumerate(shown):
            index = start + offset
            is_selected = index == selected
            lead = marker if is_selected else " "
            name_text = pad(self._fit(name, name_width), name_width)
            room = width - 2 - name_width - 2
            desc_text = self._fit(desc, room) if desc and room > 0 else ""
            if is_selected:
                row = self.paint(f"{lead} {name_text}", "accent", "bold")
                if desc_text:
                    row += "  " + self.paint(desc_text, "accent2")
            else:
                row = f"{lead} " + self.paint(name_text, "accent")
                if desc_text:
                    row += "  " + self.paint(desc_text, "muted")
            rows.append(row.rstrip())
        hidden = len(entries) - len(shown)
        if hidden > 0:
            rows.append(self.paint(f"  +{hidden} more", "muted", "italic"))
        return "\n".join(rows)

    # -- activity lines ------------------------------------------------------

    _SPINNER_UNICODE = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
    _SPINNER_ASCII = "-\\\\|/"

    def spinner(self, tick: int, label: str = "Working",
                elapsed: Optional[float] = None) -> str:
        """One animation frame; callers redraw it in place with ``\\r``."""
        frames = self._SPINNER_UNICODE if self.unicode else self._SPINNER_ASCII
        frame = frames[tick % len(frames)]
        dots = "…" if self.unicode else "..."
        text = f"{frame} {label}{dots}"
        if elapsed is not None:
            text += f" ({format_elapsed(elapsed)})"
        return self.paint(text, "accent")

    def thinking_line(self, label: str = "Thinking",
                      elapsed: Optional[float] = None, tick: int = 0) -> str:
        frames = self._SPINNER_UNICODE if self.unicode else self._SPINNER_ASCII
        frame = frames[tick % len(frames)]
        dots = "…" if self.unicode else "..."
        text = f"{frame} {label}{dots}"
        if elapsed is not None:
            text += f" ({format_elapsed(elapsed)})"
        return self.paint(text, "muted", "italic")

    def tool_line(self, name: str, detail: str = "", state: str = "running",
                  elapsed: Optional[float] = None,
                  width: Optional[int] = None) -> str:
        """Tool activity: running / done / error, with optional detail+time."""
        width = max(20, width or self.width)
        if self.unicode:
            icon, role = {"running": ("⚙", "accent"), "done": ("✓", "ok"),
                          "error": ("✗", "danger")}.get(state, ("•", "muted"))
        else:
            icon, role = {"running": ("*", "accent"), "done": ("[ok]", "ok"),
                          "error": ("[x]", "danger")}.get(state, ("-", "muted"))
        head = f"{icon} {name}"
        tail = f" ({format_elapsed(elapsed)})" if elapsed is not None else ""
        room = width - visible_width(head) - visible_width(tail) - 2
        middle = ""
        if detail and room > 3:
            middle = "  " + self.paint(self._fit(str(detail), room), "muted")
        return self.paint(head, role, "bold" if state == "running" else "") \
            + middle + self.paint(tail, "muted")

    def notice(self, text: str, kind: str = "info") -> str:
        """Short info/success/warning/error line with a matching marker."""
        if self.unicode:
            icon, role = {"info": ("ℹ", "accent"), "success": ("✓", "ok"),
                          "warning": ("⚠", "warn"),
                          "error": ("✗", "danger")}.get(kind, ("•", "muted"))
        else:
            icon, role = {"info": ("i", "accent"), "success": ("[ok]", "ok"),
                          "warning": ("[!]", "warn"),
                          "error": ("[x]", "danger")}.get(kind, ("-", "muted"))
        return self.paint(f"{icon} ", role, "bold") + str(text)

    # -- messages and code ---------------------------------------------------

    def code_block(self, code: str, language: str = "",
                   width: Optional[int] = None) -> str:
        """Framed code with the language in the top edge; long lines clip."""
        width = max(24, width or min(self.width, 100))
        inner = width - 4
        lines = str(code).expandtabs(4).splitlines() or [""]
        body = [self.paint(self._fit(line, inner), "code") if line else ""
                for line in lines]
        return self.box(body, title=language or "code", width=width,
                        style="muted")

    def _inline(self, text: str) -> str:
        """Light inline Markdown: `code`, **bold**, [label](url)."""
        text = re.sub(r"\[([^\]]+)\]\(([^)]+)\)", r"\1 (\2)", text)
        parts = re.split(r"(`[^`]+`)", text)
        out = []
        for part in parts:
            if len(part) > 2 and part.startswith("`") and part.endswith("`"):
                out.append(self.paint(part[1:-1], "code"))
            else:
                out.append(re.sub(
                    r"\*\*([^*]+)\*\*",
                    lambda m: self.paint(m.group(1), "bold"), part))
        return "".join(out)

    def markdown(self, text: str, width: Optional[int] = None) -> str:
        """Render a chat message body: fences, headings, lists, quotes."""
        width = max(24, width or min(self.width, 100))
        out: list = []
        lines = str(text).split("\n")
        i = 0
        while i < len(lines):
            line = lines[i]
            fence = re.match(r"^```(\S*)\s*$", line.strip())
            if fence:
                code_lines = []
                i += 1
                while i < len(lines) and not lines[i].strip().startswith("```"):
                    code_lines.append(lines[i])
                    i += 1
                i += 1  # skip closing fence (or run past the end)
                out.append(self.code_block("\n".join(code_lines),
                                           fence.group(1), width))
                continue
            stripped = line.strip()
            if not stripped:
                out.append("")
            elif re.match(r"^#{1,6}\s+", stripped):
                heading = re.sub(r"^#{1,6}\s+", "", stripped)
                out.append(self.paint(self._inline(heading), "accent", "bold"))
            elif re.match(r"^([-*_])\1{2,}$", stripped):
                out.append(self.rule(width=width))
            elif stripped.startswith("> "):
                bar = "│ " if self.unicode else "| "
                for wrapped in wrap_text(stripped[2:], width - 2):
                    out.append(self.paint(bar, "muted")
                               + self.paint(self._inline(wrapped), "muted", "italic"))
            elif re.match(r"^[-*+]\s+", stripped):
                bullet = "• " if self.unicode else "- "
                item = re.sub(r"^[-*+]\s+", "", stripped)
                wrapped = wrap_text(item, width - 2)
                for j, chunk in enumerate(wrapped):
                    lead = bullet if j == 0 else "  "
                    out.append(self.paint(lead, "accent") + self._inline(chunk))
            else:
                for wrapped in wrap_text(line, width):
                    out.append(self._inline(wrapped))
            i += 1
        while out and out[-1] == "":
            out.pop()
        return "\n".join(out)

    def message(self, role: str, text: str,
                width: Optional[int] = None) -> str:
        """A labelled chat turn: header line plus indented Markdown body."""
        width = max(24, width or min(self.width, 100))
        labels = {"user": ("You", "accent2"), "assistant": ("B3", "accent"),
                  "system": ("System", "muted"), "tool": ("Tool", "warn")}
        label, role_style = labels.get(role.lower(), (role.title(), "accent"))
        mark = "❯" if self.unicode else ">"
        header = self.paint(f"{mark} {label}", role_style, "bold")
        body = self.markdown(text, width - 2)
        indented = "\n".join("  " + line if line else ""
                             for line in body.split("\n"))
        return header + "\n" + indented if indented.strip() else header
