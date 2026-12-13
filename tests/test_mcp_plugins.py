"""Tests for b3_agent.mcp and b3_agent.plugins (stdlib only, no network).

MCP is exercised through an injected fake transport and a mocked
subprocess.Popen speaking newline JSON-RPC; plugins through temporary
data directories.
"""
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from b3_agent import mcp as mcp_module
from b3_agent.mcp import McpClient, McpManager, load_mcp_config, split_tool_name
from b3_agent.plugins import WARNING, PluginManager, parse_enabled


class FakeTransport:
    """Callable JSON-RPC transport recording every payload it receives."""

    def __init__(self, fail_call=False):
        self.methods = []
        self.fail_call = fail_call

    def __call__(self, payload):
        self.methods.append(payload.get("method"))
        method = payload.get("method")
        if "id" not in payload:
            return {}
        if method == "initialize":
            result = {"protocolVersion": "2024-11-05", "capabilities": {}}
        elif method == "tools/list":
            result = {"tools": [{
                "name": "echo", "description": "Echo text",
                "inputSchema": {"type": "object",
                                "properties": {"text": {"type": "string"}}},
            }]}
        elif method == "tools/call":
            if self.fail_call:
                return {"jsonrpc": "2.0", "id": payload["id"],
                        "error": {"code": -32000, "message": "boom"}}
            text = payload["params"]["arguments"].get("text", "")
            result = {"content": [{"type": "text", "text": f"echo:{text}"}]}
        else:
            result = {"resources": [{"uri": "demo://a"}], "contents": [{"text": "resource text"}], "prompts": [{"name": "greet"}], "messages": []}
        return {"jsonrpc": "2.0", "id": payload["id"], "result": result}


def write_mcp_config(root, data):
    (Path(root) / "mcp.json").write_text(json.dumps(data), encoding="utf-8")


class McpConfigTests(unittest.TestCase):
    def test_missing_and_bad_config_mean_off(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.assertEqual(load_mcp_config(Path(tmp)), {})
            (Path(tmp) / "mcp.json").write_text("not json", encoding="utf-8")
            self.assertEqual(load_mcp_config(Path(tmp)), {})

    def test_servers_alias_and_disabled_filtered(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_mcp_config(tmp, {"mcpServers": {
                "demo": {"command": "demo-server"},
                "off": {"command": "x", "enabled": False},
                "gone": {"command": "y", "disabled": True},
                "nocmd": {"args": []},
            }})
            self.assertEqual(list(load_mcp_config(Path(tmp))), ["demo"])

    def test_split_tool_name(self):
        self.assertEqual(split_tool_name("mcp__demo__echo"), ("demo", "echo"))
        self.assertIsNone(split_tool_name("echo"))
        self.assertIsNone(split_tool_name("mcp__demo"))


class McpManagerTests(unittest.TestCase):
    def make_manager(self, tmp, transport, approve=None):
        write_mcp_config(tmp, {"servers": {"demo": {"command": "fake"}}})
        return McpManager(Path(tmp),
                          transport_factory=lambda name, cfg: transport,
                          approve=approve)

    def test_discovery_and_approved_call(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeTransport()
            manager = self.make_manager(tmp, fake)
            names = [t["function"]["name"] for t in manager.openai_tools()]
            self.assertEqual(names, ["mcp__demo__echo"])
            self.assertIn("demo: echo", manager.describe())
            self.assertTrue(manager.has_tool("mcp__demo__echo"))
            seen = []
            result = manager.call(
                "mcp__demo__echo", {"text": "hi"},
                approve=lambda s, t, a: seen.append((s, t, a)) or True)
            self.assertEqual(result, "echo:hi")
            self.assertEqual(seen, [("demo", "echo", {"text": "hi"})])
            self.assertEqual(fake.methods[:2],
                             ["initialize", "notifications/initialized"])

    def test_denied_approval_sends_nothing(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = FakeTransport()
            manager = self.make_manager(tmp, fake, approve=lambda s, t, a: False)
            manager.openai_tools()
            result = manager.call_tool("mcp__demo__echo", {"text": "hi"})
            self.assertIn("not approved", result)
            self.assertNotIn("tools/call", fake.methods)

    def test_unknown_tool_and_server_error_are_text(self):
        with tempfile.TemporaryDirectory() as tmp:
            manager = self.make_manager(tmp, FakeTransport(fail_call=True))
            self.assertIn("unknown MCP tool",
                          manager.call("mcp__demo__nope", {}))
            self.assertIn("not an MCP tool name", manager.call("echo", {}))
            self.assertIn("boom", manager.call("mcp__demo__echo", {}))

    def test_tools_list_pagination(self):
        pages = [{"tools": [{"name": "one"}], "nextCursor": "p2"},
                 {"tools": [{"name": "two"}]}]

        def transport(payload):
            if payload.get("method") == "tools/list":
                return {"id": payload["id"], "result": pages.pop(0)}
            return {"id": payload.get("id"), "result": {}}

        client = McpClient("demo", {"command": "fake"}, transport=transport)
        self.assertEqual([t["name"] for t in client.connect()], ["one", "two"])


class FakePopen:
    """Mock subprocess speaking newline JSON-RPC, with noise lines."""

    def __init__(self, *args, **kwargs):
        self.stdin = io.StringIO()
        lines = [
            {"jsonrpc": "2.0", "method": "notifications/progress",
             "params": {}},
            {"jsonrpc": "2.0", "id": 1, "result": {"capabilities": {}}},
            {"jsonrpc": "2.0", "id": 2,
             "result": {"tools": [{"name": "echo"}]}},
            {"jsonrpc": "2.0", "id": 99, "method": "sampling/createMessage",
             "params": {}},
            {"jsonrpc": "2.0", "id": 3,
             "result": {"content": [{"type": "text", "text": "echo:yo"}]}},
        ]
        self.stdout = io.StringIO(
            "".join(json.dumps(line) + "\n" for line in lines))

    def terminate(self):
        pass

    def kill(self):
        pass

    def wait(self, timeout=None):
        return 0


class McpStdioTests(unittest.TestCase):
    def test_stdio_skips_notifications_and_answers_server_requests(self):
        created = []

        def factory(*args, **kwargs):
            proc = FakePopen(*args, **kwargs)
            created.append(proc)
            return proc

        with mock.patch.object(mcp_module.subprocess, "Popen", factory):
            client = McpClient("demo", {"command": "fake-server"})
            self.assertEqual([t["name"] for t in client.connect()], ["echo"])
            self.assertEqual(
                client.call_tool("echo", {"text": "yo"},
                                 approve=lambda s, t, a: True),
                "echo:yo")
            sent = created[0].stdin.getvalue(); client.close()
        pass  # sent captured before close
        self.assertIn('"method": "initialize"', sent)
        self.assertIn('"method": "notifications/initialized"', sent)
        self.assertIn("method not supported by B3", sent)

    def test_client_approval_denial_raises(self):
        client = McpClient("demo", {"command": "fake"},
                           transport=FakeTransport())
        client.connect()
        with self.assertRaises(PermissionError):
            client.call_tool("echo", {}, approve=lambda s, t, a: False)


def make_plugin(root, folder, manifest, code=""):
    path = Path(root) / "plugins" / folder
    path.mkdir(parents=True)
    if isinstance(manifest, str):
        (path / "plugin.json").write_text(manifest, encoding="utf-8")
    else:
        (path / "plugin.json").write_text(json.dumps(manifest),
                                          encoding="utf-8")
    if code:
        (path / "main.py").write_text(code, encoding="utf-8")
    return path


class PluginTests(unittest.TestCase):
    def test_disabled_by_default_and_not_imported(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_plugin(tmp, "demo",
                        {"name": "demo", "version": "1.0",
                         "description": "Demo plugin"},
                        "raise RuntimeError('must not import')\n")
            manager = PluginManager(Path(tmp))
            found = manager.discover()
            self.assertEqual(len(found), 1)
            self.assertFalse(found[0]["enabled"])
            self.assertEqual(found[0]["version"], "1.0")
            manager.load()
            self.assertEqual(manager.tools, {})
            self.assertEqual(manager.errors, {})
            self.assertIn(WARNING, manager.describe())
            self.assertIn("demo 1.0 [disabled]", manager.describe())

    def test_explicit_enable_loads_tools(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_plugin(tmp, "demo", {"name": "demo"},
                        "def greet(name='world'):\n"
                        "    return 'hello ' + name\n"
                        "TOOLS = {'greet': greet}\n")
            manager = PluginManager(Path(tmp))
            self.assertEqual(manager.enable("demo"), WARNING)
            manager.load()
            self.assertEqual(manager.loaded, ["demo"])
            self.assertEqual(manager.call("plugin_demo_greet",
                                          {"name": "B3"}), "hello B3")
            names = [t["function"]["name"] for t in manager.openai_tools()]
            self.assertEqual(names, ["plugin_demo_greet"])
            manager.disable("demo")
            self.assertEqual(manager.enabled, [])

    def test_register_style_plugin(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_plugin(tmp, "reg", {"name": "reg"},
                        "def register(registry):\n"
                        "    registry['ping'] = lambda: 'pong'\n")
            manager = PluginManager(Path(tmp), enabled=["reg"])
            manager.load()
            self.assertEqual(manager.call("plugin_reg_ping", {}), "pong")

    def test_invalid_manifests_are_reported_not_raised(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_plugin(tmp, "broken", "not json")
            make_plugin(tmp, "alist", "[1, 2]")
            manager = PluginManager(Path(tmp), enabled=["broken", "alist"])
            found = {item["name"]: item for item in manager.discover()}
            self.assertFalse(found["broken"]["valid"])
            self.assertFalse(found["alist"]["valid"])
            manager.load()
            self.assertEqual(manager.tools, {})

    def test_entry_outside_plugin_folder_is_blocked(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_plugin(tmp, "evil",
                        {"name": "evil", "entry": "../outside.py"})
            (Path(tmp) / "plugins" / "outside.py").write_text(
                "TOOLS = {'x': lambda: 'x'}\n", encoding="utf-8")
            manager = PluginManager(Path(tmp), enabled=["evil"])
            manager.load()
            self.assertEqual(manager.tools, {})
            self.assertIn("inside the plugin folder", manager.errors["evil"])

    def test_parse_enabled_and_unknown_enable(self):
        self.assertEqual(parse_enabled(" a, b ,,c "), ["a", "b", "c"])
        self.assertEqual(parse_enabled(""), [])
        with tempfile.TemporaryDirectory() as tmp:
            with self.assertRaises(ValueError):
                PluginManager(Path(tmp)).enable("missing")


if __name__ == "__main__":
    pass
class McpResourcesPromptsTests(unittest.TestCase):
    def test_resources_prompts_and_ping(self):
        with tempfile.TemporaryDirectory() as tmp:
            write_mcp_config(tmp, {"servers": {"demo": {"command": "fake"}}})
            manager = McpManager(
                Path(tmp),
                transport_factory=lambda name, cfg: FakeTransport())
            self.assertTrue(manager.ping("demo"))
            self.assertEqual(manager.list_resources("demo"),
                             [{"uri": "demo://a"}])
            self.assertEqual(manager.read_resource("demo", "demo://a"),
                             "resource text")
            self.assertEqual(manager.list_prompts("demo"),
                             [{"name": "greet"}])
            self.assertIn("messages", manager.get_prompt("demo", "greet"))
            self.assertEqual(manager.list_resources("missing"), [])


class PluginHooksTests(unittest.TestCase):
    def test_hooks_run_only_when_enabled(self):
        with tempfile.TemporaryDirectory() as tmp:
            make_plugin(tmp, "hooky", {"name": "hooky"},
                        "HOOKS = {'on_message': lambda text='': 'saw:' + text}\n")
            manager = PluginManager(Path(tmp))
            self.assertEqual(manager.run_hooks("on_message", text="hi"), [])
            manager.enable("hooky")
            manager.load()
            self.assertEqual(manager.run_hooks("on_message", text="hi"),
                             ["saw:hi"])




if __name__ == "__main__":
    unittest.main()
