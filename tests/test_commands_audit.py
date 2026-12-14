"""Commands audit: B3 /help + dispatch + CLI vs the Hermes command surface.

Original B3 test code. Hermes names below are a factual command-name
inventory (read-only audit, 2026-12-14) used only as test data; no Hermes
code or text is reproduced. Known parity gaps are @unittest.expectedFailure
so CI stays meaningful: when the core lane closes a gap, the unexpected
success fails and this file + docs/COMMANDS.md must be updated.
"""
import ast
import os
import re
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
PKG = ROOT / "b3_agent"

HERMES_SLASH = (
    "help new clear redraw editor history save retry prompt undo title "
    "handoff branch compress rollback snapshot stop pause deny background "
    "bgreview agents journey queue steer goal subgoal loop plan moa model "
    "codex-runtime fallback personality footer statusbar battery timestamps "
    "verbose reasoning fast skin theme pet indicator voice busy yolo "
    "approvals memory tools toolsets browser skills learn bundles cron "
    "suggestions blueprint curator kanban reload reload-mcp reload-skills "
    "mcp plugins commands profile resume sessions usage status context "
    "whoami diff export copy paste image update restart debug insights "
    "platforms gateway sethome topup version quit"
).split()

HERMES_ALIASES = {
    "reset": "new", "fork": "branch", "compact": "compress",
    "tasks": "agents", "learning": "journey", "memory-graph": "journey",
    "q": "queue", "ctx": "context", "sb": "statusbar",
    "ts": "timestamps", "suggest": "suggestions", "bp": "blueprint",
    "v": "version", "exit": "quit", "bg": "background",
}

HERMES_CLI = (
    "chat model tools config gateway setup whatsapp login logout status cron "
    "doctor dump debug backup checkpoints skills plugins curator memory mcp "
    "sessions insights claw version update uninstall acp profile completion "
    "dashboard logs prompt-size pairing webhook kanban project computer-use "
    "auth secrets send proxy lsp hooks journey skin moa fallback pets "
    "approvals bundles serve migrate import export browser clipboard cloud codex-runtime connectors console egress gui monitoring pause peer security slack vault verify webapp worktree"
).split()

HERMES_FLAGS = (
    "-z --oneshot -q --query --provider -r --resume --yolo --reasoning "
    "-t --toolsets -s --skills --ignore-user-config --ignore-rules "
    "--safe-mode --tui --cli -w --worktree --accept-hooks "
    "--no-restore-cwd --pass-session-id --max-turns --run-budget"
).split()

DOCUMENTED_HIDDEN = {"/quit", "/mcp", "/disconnect", "/forget"}
SLASH_RE = re.compile(r"^/[a-z][a-z0-9-]*$")


def _tree(name):
    return ast.parse((PKG / name).read_text(encoding="utf-8"))


def _slash_constants(node):
    out = set()
    for sub in ast.walk(node):
        if isinstance(sub, ast.Constant) and isinstance(sub.value, str):
            if SLASH_RE.match(sub.value):
                out.add(sub.value)
    return out


def dispatched_slash():
    found = set()
    for name in ("agent.py", "advanced.py", "cli.py"):
        for node in ast.walk(_tree(name)):
            if isinstance(node, ast.Compare):
                found |= _slash_constants(node)
            elif isinstance(node, ast.Dict) and not all(isinstance(v, ast.Constant) for v in node.values):  # skip help str->str dicts
                for key in node.keys:
                    if key is not None:
                        found |= _slash_constants(key)
    return found


def cli_gate_and_handlers():
    gate, handlers = set(), set()
    for node in ast.walk(_tree("cli.py")):
        if not isinstance(node, ast.Compare):
            continue
        names = {n.id for n in ast.walk(node) if isinstance(n, ast.Name)}
        words = {
            n.value for n in ast.walk(node)
            if isinstance(n, ast.Constant) and isinstance(n.value, str)
            and re.match(r"^[a-z][a-z0-9-]*$", n.value)
        }
        if "argv" in names:
            gate |= words
        if "name" in names:
            handlers |= words
    return gate, handlers


def make_agent():
    from b3_agent.agent import Agent
    from b3_agent.config import Config
    return Agent(Config(api_key="", memory_enabled=False, auto_upgrade=False))


class HelpVsDispatch(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls._env = mock.patch.dict(os.environ, {
            "B3_HOME": cls.tmp.name, "HOME": cls.tmp.name,
            "B3_NO_UPGRADE": "1",
        })
        cls._env.start()
        from b3_agent.agent import COMMANDS, all_commands, help_text
        from b3_agent.advanced import ADVANCED_COMMANDS
        cls.commands, cls.advanced = COMMANDS, ADVANCED_COMMANDS
        cls.all_commands, cls.help_text = all_commands, help_text

    @classmethod
    def tearDownClass(cls):
        cls._env.stop()
        cls.tmp.cleanup()

    def test_inventory_is_well_formed(self):
        self.assertEqual(len(HERMES_SLASH), 89)
        self.assertEqual(len(set(HERMES_SLASH)), 89)
        self.assertEqual(len(set(HERMES_CLI)), len(HERMES_CLI))

    def test_help_enumerates_every_command_once(self):
        merged = self.all_commands()
        self.assertEqual(set(merged), set(self.commands) | set(self.advanced))
        text = self.help_text()
        for cmd, desc in merged.items():
            with self.subTest(cmd=cmd):
                self.assertTrue(SLASH_RE.match(cmd), cmd)
                self.assertTrue(desc.strip(), cmd)
                self.assertIn(cmd, text)

    def test_every_help_command_has_a_dispatch_branch(self):
        missing = set(self.all_commands()) - dispatched_slash()
        self.assertEqual(missing, set(),
                         f"in /help but no dispatch branch: {sorted(missing)}")

    def test_hidden_dispatch_is_documented(self):
        hidden = dispatched_slash() - set(self.all_commands())
        self.assertLessEqual(
            hidden, DOCUMENTED_HIDDEN,
            f"dispatched but not in /help or docs: {sorted(hidden)}")

    @unittest.expectedFailure
    def test_overlapping_help_descriptions_agree(self):
        for cmd in set(self.commands) & set(self.advanced):
            self.assertEqual(self.commands[cmd], self.advanced[cmd], cmd)

    @unittest.expectedFailure
    def test_help_output_has_no_duplicate_command_lines(self):
        out = make_agent().handle("/help")
        seen = [ln.split()[0] for ln in out.splitlines()
                if ln.strip().startswith("/")]
        self.assertEqual(len(seen), len(set(seen)),
                         f"duplicated in /help: "
                         f"{sorted({c for c in seen if seen.count(c) > 1})}")

    def test_unknown_command_is_reported_as_unknown(self):
        out = make_agent().handle("/definitely-not-a-command-xyz")
        self.assertIn("Unknown command", out)

    @unittest.expectedFailure
    def test_hermes_slash_parity(self):
        have = {c[1:] for c in self.all_commands()} | {
            c[1:] for c in dispatched_slash()}
        missing = [c for c in HERMES_SLASH if c not in have]
        self.assertEqual(missing, [], f"Hermes slash missing in B3: {missing}")

    @unittest.expectedFailure
    def test_hermes_alias_parity(self):
        have = {c[1:] for c in dispatched_slash()}
        missing = [a for a in HERMES_ALIASES if a not in have]
        self.assertEqual(missing, [], f"Hermes aliases missing: {missing}")

    @unittest.expectedFailure
    def test_sessions_plural_dispatches(self):
        out = make_agent().handle("/sessions")
        self.assertNotIn("Unknown command", out)

    def test_safe_commands_actually_dispatch(self):
        safe = [
            "/help", "/version", "/time", "/calc 2+2", "/platform",
            "/usage", "/history", "/memory", "/skills", "/lessons",
            "/new", "/undo", "/stop", "/session", "/persona",
            "/context", "/toolsets", "/checkpoints", "/fallback",
            "/backend", "/profile", "/lang",
        ]
        for text in safe:
            with self.subTest(cmd=text):
                with mock.patch("builtins.input", side_effect=EOFError):
                    out = make_agent().handle(text)
                self.assertIsInstance(out, str)
                self.assertTrue(out.strip(), text)
                self.assertNotIn("Unknown command", out, text)
                for stub in ("not implemented", "coming soon", "TODO"):
                    self.assertNotIn(stub, out, text)


class CliAudit(unittest.TestCase):
    def test_parser_flags_parse(self):
        from b3_agent.cli import build_parser
        parser = build_parser()
        cases = [
            [], ["--ask", "hi"], ["--check"], ["--setup"], ["--upgrade"],
            ["--no-upgrade"], ["--platform", "linux"],
            ["--base-url", "https://example.invalid"], ["--lang", "en"],
            ["--backend", "openai"], ["--theme", "dark"],
            ["--profile", "default"], ["--model", "m"],
            ["--temperature", "0.1"], ["--system", "s"], ["--stream"],
            ["--no-stream"], ["--continue"],
        ]
        for argv in cases:
            with self.subTest(argv=argv):
                parser.parse_args(argv)

    def test_version_flag_exits_zero(self):
        from b3_agent.cli import build_parser
        with self.assertRaises(SystemExit) as ctx:
            with mock.patch("sys.stdout"):
                build_parser().parse_args(["--version"])
        self.assertEqual(ctx.exception.code, 0)

    @unittest.expectedFailure
    def test_every_subcommand_handler_is_reachable_from_main(self):
        gate, handlers = cli_gate_and_handlers()
        self.assertLessEqual(handlers, gate,
                             f"unreachable handlers: {sorted(handlers - gate)}")

    @unittest.expectedFailure
    def test_hermes_cli_subcommand_parity(self):
        gate, handlers = cli_gate_and_handlers()
        have = gate | handlers
        missing = [c for c in HERMES_CLI if c not in have]
        self.assertEqual(missing, [], f"Hermes CLI missing in B3: {missing}")

    @unittest.expectedFailure
    def test_hermes_flag_parity(self):
        from b3_agent.cli import build_parser
        have = set()
        for action in build_parser()._actions:
            have.update(action.option_strings)
        missing = [f for f in HERMES_FLAGS if f not in have]
        self.assertEqual(missing, [], f"Hermes flags missing in B3: {missing}")


if __name__ == "__main__":
    unittest.main()
