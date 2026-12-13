"""Unit tests for b3_agent.render (terminal presentation helpers)."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from b3_agent.render import (  # noqa: E402
    Renderer,
    context_percent,
    format_tokens,
    pad,
    strip_ansi,
    supports_color,
    truncate,
    visible_width,
)

ESC = "\x1b"


class FakeStream:
    def __init__(self, tty, encoding="utf-8"):
        self._tty = tty
        self.encoding = encoding

    def isatty(self):
        return self._tty


def plain(width=80):
    return Renderer(stream=FakeStream(False), env={}, width=width, color=False)


def coloured(width=80):
    return Renderer(stream=FakeStream(True), env={}, width=width,
                    color=True, unicode=True)


class ColourDetectionTests(unittest.TestCase):
    def test_tty_gets_colour(self):
        self.assertTrue(supports_color(FakeStream(True), {}))

    def test_pipe_gets_no_colour(self):
        self.assertFalse(supports_color(FakeStream(False), {}))

    def test_no_color_wins_over_tty_and_force(self):
        self.assertFalse(supports_color(FakeStream(True), {"NO_COLOR": ""}))
        self.assertFalse(supports_color(
            FakeStream(False), {"NO_COLOR": "1", "FORCE_COLOR": "1"}))

    def test_dumb_terminal_and_clicolor_zero(self):
        self.assertFalse(supports_color(FakeStream(True), {"TERM": "dumb"}))
        self.assertFalse(supports_color(FakeStream(True), {"CLICOLOR": "0"}))

    def test_force_color_on_pipe(self):
        self.assertTrue(supports_color(FakeStream(False), {"FORCE_COLOR": "1"}))

    def test_renderer_plain_fallback_is_ascii(self):
        renderer = Renderer(stream=FakeStream(True), env={"NO_COLOR": "1"},
                            width=80)
        self.assertFalse(renderer.color)
        self.assertFalse(renderer.unicode)

    def test_renderer_forced_colour_enables_unicode_on_utf8(self):
        renderer = Renderer(stream=FakeStream(False), env={"FORCE_COLOR": "1"},
                            width=80)
        self.assertTrue(renderer.color)
        self.assertTrue(renderer.unicode)


class TextHelperTests(unittest.TestCase):
    def test_visible_width_ignores_ansi_and_counts_wide_chars(self):
        self.assertEqual(visible_width(ESC + "[31mab" + ESC + "[0m"), 2)
        self.assertEqual(visible_width("你好"), 4)
        self.assertEqual(strip_ansi(ESC + "[1mhi" + ESC + "[0m"), "hi")

    def test_truncate_and_pad(self):
        self.assertEqual(truncate("abcdef", 5), "ab...")
        self.assertEqual(truncate("abc", 5), "abc")
        self.assertEqual(pad("ab", 5), "ab   ")
        self.assertEqual(pad("ab", 5, "right"), "   ab")

    def test_format_tokens(self):
        self.assertEqual(format_tokens(999), "999")
        self.assertEqual(format_tokens(1500), "1.5k")
        self.assertEqual(format_tokens(200_000), "200k")
        self.assertEqual(format_tokens(1_500_000), "1.5M")
        self.assertEqual(format_tokens(None), "?")

    def test_context_percent_clamps(self):
        self.assertEqual(context_percent(50, 200), 25)
        self.assertEqual(context_percent(300, 200), 100)
        self.assertIsNone(context_percent(None, 200))
        self.assertIsNone(context_percent(10, None))


class BannerTests(unittest.TestCase):
    def test_plain_banner_has_facts_and_no_escapes(self):
        text = plain().banner(version="0.2.0", model="model-x",
                              provider="provider-y", device="Termux (Android)",
                              cwd="/home/user/project",
                              context_used=84_000, context_limit=200_000)
        self.assertNotIn(ESC, text)
        self.assertIn("+--", text)
        self.assertIn("model-x", text)
        self.assertIn("provider-y", text)
        self.assertIn("Termux (Android)", text)
        self.assertIn("42%", text)
        self.assertIn("[####------]", text)
        for line in text.splitlines():
            self.assertLessEqual(visible_width(line), 80)

    def test_colour_banner_uses_rounded_box_and_ansi(self):
        text = coloured().banner(model="model-x", device="Linux")
        self.assertIn(ESC, text)
        self.assertIn("╭", text)
        self.assertIn("model-x", strip_ansi(text))

    def test_narrow_banner_stacks_and_fits(self):
        text = plain(width=40).banner(model="a-very-long-model-name-here",
                                      device="Windows", width=40)
        for line in text.splitlines():
            self.assertLessEqual(visible_width(line), 40)


class StatusLineTests(unittest.TestCase):
    def test_plain_status_line_segments(self):
        line = plain().status_line(device="Termux", model="model-x",
                                   provider="provider-y",
                                   context_used=84_000, context_limit=200_000)
        self.assertNotIn(ESC, line)
        for part in ("ready", "Termux", "model-x", "provider-y", "42%",
                     "84k/200k"):
            self.assertIn(part, line)

    def test_status_line_drops_provider_and_device_first(self):
        line = plain().status_line(device="Termux", model="model-x",
                                   provider="provider-y",
                                   context_used=84_000, context_limit=200_000,
                                   width=44)
        self.assertLessEqual(visible_width(line), 44)
        self.assertIn("model-x", line)
        self.assertNotIn("provider-y", line)

    def test_context_meter_thresholds_and_missing_limit(self):
        renderer = plain()
        self.assertIn("100%", renderer.context_meter(200, 200))
        self.assertIn("12k tokens", renderer.context_meter(12_000, None))
        self.assertEqual(renderer.context_meter(None, None), "")


class PromptAndHintsTests(unittest.TestCase):
    def test_prompt_plain_and_colour(self):
        self.assertEqual(plain().prompt(), "B3 > ")
        prompt = coloured().prompt()
        self.assertIn(ESC, prompt)
        self.assertEqual(strip_ansi(prompt), "B3 ❯ ")

    def test_input_box_placeholder_and_text(self):
        empty = plain().input_box(width=60)
        self.assertIn("Ask B3 anything...", empty)
        self.assertIn("B3 >", empty)
        filled = plain().input_box("hello B3", width=60)
        self.assertIn("hello B3", filled)
        for line in filled.splitlines():
            self.assertLessEqual(visible_width(line), 60)

    def test_footer_hints_drop_to_fit(self):
        hints = plain().footer_hints(width=30)
        self.assertIn("/ commands", hints)
        self.assertIn("Enter send", hints)
        self.assertNotIn("Ctrl+C", hints)
        self.assertLessEqual(visible_width(hints), 30)


class SuggestionTests(unittest.TestCase):
    ITEMS = [(f"/cmd{i}", f"desc{i}") for i in range(12)]

    def test_selected_marker_alignment_and_overflow(self):
        rows = plain().suggestions(self.ITEMS, selected=0, max_rows=5).splitlines()
        self.assertEqual(len(rows), 6)
        self.assertTrue(rows[0].startswith("> /cmd0"))
        self.assertEqual(rows[0].index("desc0"), rows[1].index("desc1"))
        self.assertIn("+7 more", rows[-1])

    def test_window_follows_selection(self):
        text = plain().suggestions(self.ITEMS, selected=11, max_rows=5)
        self.assertIn("> /cmd11", text)
        self.assertNotIn("/cmd0", text)

    def test_bare_names_gain_slash_and_empty_is_empty(self):
        self.assertIn("/help", plain().suggestions(["help"]))
        self.assertEqual(plain().suggestions([]), "")


class ActivityLineTests(unittest.TestCase):
    def test_spinner_cycles_plain_frames(self):
        renderer = plain()
        self.assertEqual(renderer.spinner(0, "Working", elapsed=3),
                         "- Working... (3.0s)")
        self.assertTrue(renderer.spinner(1).startswith(chr(92)))
        self.assertNotEqual(renderer.spinner(0), renderer.spinner(1))

    def test_thinking_and_tool_lines(self):
        renderer = plain()
        self.assertIn("Thinking...", renderer.thinking_line())
        self.assertEqual(
            renderer.tool_line("read_file", "notes.txt", state="done",
                               elapsed=1.2),
            "[ok] read_file  notes.txt (1.2s)")
        self.assertTrue(renderer.tool_line("shell", "ls").startswith("* shell"))
        self.assertTrue(renderer.tool_line("shell", state="error")
                        .startswith("[x] shell"))

    def test_notice_markers(self):
        self.assertTrue(plain().notice("boom", "error").startswith("[x] boom"))
        self.assertIn("✓", coloured().notice("done", "success"))


class MessageTests(unittest.TestCase):
    def test_code_block_frames_and_clips(self):
        text = plain().code_block("x = " + "1" * 100, "python", width=40)
        self.assertIn("python", text.splitlines()[0])
        self.assertIn("...", text)
        for line in text.splitlines():
            self.assertLessEqual(visible_width(line), 40)

    def test_markdown_plain_strips_markup_and_frames_code(self):
        text = plain().markdown(
            "# Title\n\n- **bold** and `code`\n\n```py\nprint(1)\n```",
            width=60)
        self.assertIn("Title", text)
        self.assertIn("- bold and code", text)
        self.assertIn("print(1)", text)
        self.assertNotIn("**", text)
        self.assertNotIn("```", text)
        self.assertNotIn(ESC, text)

    def test_message_labels_and_indents(self):
        text = plain().message("user", "hello there", width=60)
        self.assertTrue(text.startswith("> You"))
        self.assertIn("  hello there", text)
        reply = coloured().message("assistant", "hi", width=60)
        self.assertIn("B3", strip_ansi(reply))

    def test_box_title_and_rule_fit_width(self):
        renderer = plain()
        boxed = renderer.box(["body"], title="a very long title here", width=20)
        for line in boxed.splitlines():
            self.assertLessEqual(visible_width(line), 20)
        self.assertEqual(visible_width(renderer.rule("Hi", width=30)), 30)


if __name__ == "__main__":
    unittest.main()
