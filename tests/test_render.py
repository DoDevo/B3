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


from b3_agent.prompt import (
    LineEditor, complete, decode_csi, decode_windows_key,
    filter_commands, suggestion_lines,
)
from b3_agent.render import StreamRenderer, format_elapsed, supports_unicode


class ColourDecisionTests(unittest.TestCase):
    def test_force_color_zero_and_clicolor_zero_disable(self):
        self.assertFalse(supports_color(FakeStream(True), {"FORCE_COLOR": "0"}))
        self.assertFalse(supports_color(FakeStream(True), {"CLICOLOR_FORCE": "false"}))
        self.assertFalse(supports_color(FakeStream(True), {"CLICOLOR": "0"}))
        self.assertFalse(supports_color(FakeStream(True), {"NO_COLOR": "", "FORCE_COLOR": "1"}))
    def test_unicode_decision(self):
        self.assertTrue(supports_unicode(FakeStream(True), {}))
        self.assertFalse(supports_unicode(FakeStream(True), {"B3_ASCII": "1"}))
        self.assertFalse(supports_unicode(FakeStream(True), {"TERM": "dumb"}))
        legacy = FakeStream(True, encoding="cp1252")
        self.assertFalse(supports_unicode(legacy, {}))
        self.assertTrue(supports_unicode(legacy, {"WT_SESSION": "1"}))
    def test_elapsed_hours_and_token_promotion(self):
        self.assertEqual(format_elapsed(3661), "1h 01m")
        self.assertEqual(format_elapsed(-5), "0.0s")
        self.assertEqual(format_tokens(999950), "1.0M")
        self.assertEqual(format_tokens(-1), "0")


class RendererParityTests(unittest.TestCase):
    def test_banner_version_prefix_and_hints(self):
        text = plain().banner(version="v1.2.3", model="m", width=60)
        self.assertIn("B3 v1.2.3", text)
        self.assertNotIn("vv1", text)
        self.assertIn("/ commands", text)
        self.assertIn("Enter send", text)
    def test_status_line_from_config_object(self):
        class Config:
            model = "m1"
            provider = "p1"
            device = "laptop"
            context_used = 50000
            context_limit = 100000
        line = plain().status_line(Config(), width=80)
        self.assertIn("ready", line)
        self.assertIn("m1", line)
        self.assertIn("50%", line)
    def test_footer_hints_include_tab_esc_and_ctrl_d_when_wide(self):
        hints = plain().footer_hints(width=120)
        self.assertIn("Tab complete", hints)
        self.assertIn("Esc close", hints)
        self.assertIn("Ctrl+D exit", hints)
        self.assertIn("Ctrl+J newline", hints)
    def test_suggestions_window_contains_selection(self):
        items = [(f"/cmd{i}", f"does {i}") for i in range(20)]
        rows = plain().suggestions(items, selected=15, max_rows=5).splitlines()
        self.assertTrue(any(row.startswith("> /cmd15") for row in rows))
        self.assertIn("+15 more", rows[-1])
    def test_input_box_multiline(self):
        text = plain().input_box("first\nsecond", width=40)
        self.assertIn("first", text)
        self.assertIn("second", text)
    def test_truncate_ansi_closes_colour(self):
        text = truncate(ESC + "[31mabcdef" + ESC + "[0m", 5)
        self.assertLessEqual(visible_width(text), 5)
        self.assertTrue(text.endswith(ESC + "[0m"))
    def test_strip_ansi_osc_hyperlink(self):
        link = ESC + "]8;;https://example.com" + chr(7) + "text" + ESC + "]8;;" + chr(7)
        self.assertEqual(strip_ansi(link), "text")


class MarkdownParityTests(unittest.TestCase):
    def test_numbered_task_table_link_and_italic(self):
        text = plain().markdown("1. first\n2. second\n- [x] done\n- [ ] todo\nsee [docs](https://example.com) and *soft* ~~old~~\n\n| Name | Value |\n| --- | --- |\n| a | b |", width=60)
        self.assertIn("1. first", text)
        self.assertIn("[x] done", text)
        self.assertIn("[ ] todo", text)
        self.assertIn("docs (https://example.com)", text)
        self.assertIn("soft", text)
        self.assertNotIn("~~", text)
        self.assertIn("Name | Value", text)
        self.assertIn("a | b", text)
    def test_tilde_fence_and_code_span_protection(self):
        text = plain().markdown("~~~py\nprint(2)\n~~~\nuse `**literal**`", width=60)
        self.assertIn("print(2)", text)
        self.assertIn("**literal**", text)
    def test_nested_bullet_indents(self):
        text = plain().markdown("- top\n  - nested", width=60)
        self.assertIn("  - nested", text)


class StreamingTests(unittest.TestCase):
    def test_partial_lines_wait_for_newline(self):
        stream = StreamRenderer(plain())
        self.assertEqual(stream.feed("hel"), "")
        self.assertEqual(stream.feed("lo\nwor"), "hello\n")
        self.assertEqual(stream.flush(), "wor\n")
    def test_fence_and_crlf_split_across_chunks(self):
        stream = StreamRenderer(plain())
        out = stream.feed("```py\r")
        out += stream.feed("\nprint(1)\n``")
        out += stream.feed("`\ndone\n")
        self.assertIn("print(1)", out)
        self.assertIn("done", out)
        self.assertNotIn("```", out)


COMMANDS_FOR_TEST = [("/help", "show help"), ("/model", "choose model"), ("/models", "list models"), ("/quit", "exit")]


def editor_with(text="", history=None):
    editor = LineEditor(COMMANDS_FOR_TEST, history if history is not None else [])
    for char in text:
        editor.handle(char)
    return editor


class SlashPopupTests(unittest.TestCase):
    def test_filter_case_insensitive_and_stops_at_arguments(self):
        self.assertEqual([n for n, _ in filter_commands("/MO", COMMANDS_FOR_TEST)], ["/model", "/models"])
        self.assertEqual(filter_commands("/model gpt", COMMANDS_FOR_TEST), [])
        self.assertEqual(filter_commands("hello", COMMANDS_FOR_TEST), [])
    def test_tab_completes_highlighted(self):
        editor = editor_with("/mo")
        editor.handle("down")
        editor.handle("tab")
        self.assertEqual(editor.buffer, "/models")
    def test_enter_runs_highlighted_prefix(self):
        editor = editor_with("/mo")
        editor.handle("down")
        self.assertEqual(editor.handle("enter"), "submit")
        self.assertEqual(editor.buffer, "/models")
    def test_enter_runs_exact_command_as_typed(self):
        editor = editor_with("/model")
        editor.handle("down")
        editor.handle("enter")
        self.assertEqual(editor.buffer, "/model")
    def test_esc_closes_popup_then_enter_runs_typed_text(self):
        editor = editor_with("/mo")
        editor.handle("esc")
        self.assertEqual(editor.matches, [])
        editor.handle("enter")
        self.assertEqual(editor.buffer, "/mo")
    def test_second_esc_clears_line(self):
        editor = editor_with("/mo")
        editor.handle("esc")
        editor.handle("esc")
        self.assertEqual(editor.buffer, "")
    def test_arrows_wrap_and_shift_tab_moves_up(self):
        editor = editor_with("/")
        editor.handle("up")
        self.assertEqual(editor.selected, 3)
        editor.handle("shift-tab")
        self.assertEqual(editor.selected, 2)
    def test_suggestion_lines_window_and_width(self):
        commands = [(f"/cmd{i}", "x" * 40) for i in range(20)]
        lines = suggestion_lines("/cmd", 15, commands, limit=5, width=30)
        self.assertTrue(any(line.startswith("❯ /cmd15") for line in lines))
        self.assertIn("+15 more", lines[-1])
        for line in lines:
            self.assertLessEqual(visible_width(line), 29)
    def test_complete_unknown_text_unchanged(self):
        self.assertEqual(complete("hello", 0, COMMANDS_FOR_TEST), "hello")


class LineEditorTests(unittest.TestCase):
    def test_ctrl_c_cancels_and_ctrl_d_eof(self):
        editor = editor_with("draft")
        self.assertEqual(editor.handle("ctrl-c"), "cancel")
        self.assertEqual(editor.buffer, "")
        self.assertEqual(editor.handle("ctrl-d"), "eof")
    def test_ctrl_d_deletes_under_cursor(self):
        editor = editor_with("abc")
        editor.handle("home")
        self.assertIsNone(editor.handle("ctrl-d"))
        self.assertEqual(editor.buffer, "bc")
    def test_history_preserves_draft(self):
        editor = editor_with("draft", history=["first", "second"])
        editor.handle("up")
        self.assertEqual(editor.buffer, "second")
        editor.handle("up")
        self.assertEqual(editor.buffer, "first")
        editor.handle("down")
        editor.handle("down")
        self.assertEqual(editor.buffer, "draft")
    def test_word_and_line_editing(self):
        editor = editor_with("hello wide world")
        editor.handle("ctrl-w")
        self.assertEqual(editor.buffer, "hello wide ")
        editor.handle("ctrl-left")
        self.assertEqual(editor.cursor, 6)
        editor.handle("ctrl-u")
        self.assertEqual(editor.buffer, "wide ")
        editor.handle("ctrl-a")
        editor.handle("ctrl-k")
        self.assertEqual(editor.buffer, "")
    def test_multiline_and_paste(self):
        editor = editor_with("one")
        editor.handle("ctrl-j")
        for char in "two":
            editor.handle(char)
        self.assertEqual(editor.buffer, "one\ntwo")
        editor.handle(("paste", "\nthree\r\nfour"))
        self.assertEqual(editor.buffer, "one\ntwo\nthree\nfour")
    def test_submit_records_history_once(self):
        history = []
        editor = editor_with("hello", history=history)
        editor.handle("enter")
        self.assertEqual(history, ["hello"])


class KeyDecodingTests(unittest.TestCase):
    def test_csi_sequences(self):
        self.assertEqual(decode_csi("", "A"), "up")
        self.assertEqual(decode_csi("3", "~"), "delete")
        self.assertEqual(decode_csi("1", "~"), "home")
        self.assertEqual(decode_csi("4", "~"), "end")
        self.assertEqual(decode_csi("1;5", "C"), "ctrl-right")
        self.assertEqual(decode_csi("", "Z"), "shift-tab")
        self.assertEqual(decode_csi("200", "~"), "paste-start")
        self.assertEqual(decode_csi("13;2", "u"), "shift-enter")
    def test_windows_keys(self):
        self.assertEqual(decode_windows_key(chr(0), "H"), "up")
        self.assertEqual(decode_windows_key(chr(224), "S"), "delete")
        self.assertEqual(decode_windows_key(chr(27)), "esc")
        self.assertEqual(decode_windows_key(chr(1)), "ctrl-a")
        self.assertEqual(decode_windows_key(chr(10)), "ctrl-j")
