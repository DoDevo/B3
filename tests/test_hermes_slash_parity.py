"""Hermes slash-command parity regressions for B3 (split 4/5).

Adapted from Hermes Agent (NousResearch/hermes-agent, MIT License;
see NOTICE.md) hermes_cli/commands.py, renamed for B3: one command
registry drives help and dispatch. Command names below are a factual
inventory of the core Hermes names B3 has adapted; this is original
B3 test code. The full inventory audit lives in
tests/test_commands_audit.py; this file pins the regressions that
broke it: parser --platform, all_commands binding TypeError, and
help/dispatch.
"""

import contextlib
import io
import unittest
from unittest import mock

from b3_agent.agent import all_commands as _all_commands
from b3_agent.agent import help_text as _help_text
from b3_agent.cli import build_parser, main

CORE_HERMES_SLASH = (
    "help h commands new clear model fallback personality voice busy "
    "yolo memory tools toolsets browser skills cron mcp plugins profile "
    "resume sessions usage status context whoami version quit exit reset "
    "compact tasks undo retry title compress rollback snapshot "
    "checkpoints stop approve deny background agents queue goal plan moa "
    "fast verbose reasoning theme skin reload reload-mcp reload-skills "
    "export copy image update restart debug insights platforms gateway "
    "topup"
).split()


def _pairs():
    raw = _all_commands()
    items = raw.items() if hasattr(raw, "items") else raw
    return [(str(name).lstrip("/"), str(desc)) for name, desc in items]


class HermesSlashParityTests(unittest.TestCase):
    # Regression: assigning a plain function to a test class makes it a
    # descriptor, so self.all_commands() passed self and raised
    # TypeError. Bind as staticmethod, as test_commands_audit.py does.
    all_commands = staticmethod(_all_commands)
    help_text = staticmethod(_help_text)

    def test_all_commands_callable_via_instance_no_typeerror(self):
        self.assertTrue(self.all_commands())
        self.assertIn("/help", self.help_text())
        self.assertEqual(_pairs(), _pairs())

    def test_core_hermes_slash_names_registered_once(self):
        names = [name for name, _desc in _pairs()]
        self.assertEqual(len(names), len(set(names)), "duplicate slash names")
        missing = [name for name in CORE_HERMES_SLASH if name not in names]
        self.assertEqual(missing, [], "core Hermes slash names missing in B3")

    def test_core_hermes_slash_names_in_help_with_descriptions(self):
        descriptions = dict(_pairs())
        help_body = _help_text()
        for name in CORE_HERMES_SLASH:
            with self.subTest(command=name):
                self.assertTrue(descriptions[name].strip())
                self.assertIn("/" + name, help_body)

    def test_cli_help_dispatch_aliases(self):
        outputs = []
        for argv in (["help"], ["h"], ["commands"], ["HELP"]):
            buffer = io.StringIO()
            with contextlib.redirect_stdout(buffer):
                self.assertEqual(main(argv), 0, argv)
            outputs.append(buffer.getvalue())
            self.assertIn("/help", outputs[-1])
        self.assertEqual(len(set(outputs)), 1, "help aliases must agree")

    def test_platform_flag_optional_value(self):
        parser = build_parser()
        self.assertFalse(parser.parse_args([]).platform)
        # B3 documented form: bare flag shows the detected platform.
        self.assertIs(parser.parse_args(["--platform"]).platform, True)
        # Hermes-style form: an explicit value must not be an unknown
        # positional argument.
        self.assertEqual(
            parser.parse_args(["--platform", "linux"]).platform, "linux"
        )
        args = parser.parse_args(["--platform", "--check"])
        self.assertIs(args.platform, True)
        self.assertTrue(args.check)

    def test_status_dispatch_imports_doctor_report(self):
        buffer = io.StringIO()
        with mock.patch(
            "b3_agent.providers.doctor_report", return_value="doctor-ok"
        ), contextlib.redirect_stdout(buffer):
            self.assertEqual(main(["status"]), 0)
        self.assertIn("doctor-ok", buffer.getvalue())

    def test_gateway_dispatch_imports_gateway_status(self):
        buffer = io.StringIO()
        with mock.patch(
            "b3_agent.gateway.gateway_status", return_value="gateway-ok"
        ), contextlib.redirect_stdout(buffer):
            self.assertEqual(main(["whatsapp"]), 0)
        self.assertIn("gateway-ok", buffer.getvalue())


if __name__ == "__main__":
    unittest.main()
