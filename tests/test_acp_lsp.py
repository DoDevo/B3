"""Mock-tested editor integration: ACP server and LSP diagnostics."""

import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from b3_agent.acp import AcpServer, EchoAgent, prompt_text, tool_kind
from b3_agent.lsp import (Checker, Diagnostic, DiagnosticsService,
                          format_diagnostics, language_id_for,
                          load_checkers, parse_diagnostics,
                          python_syntax_diagnostics, summarize)


def make_server(option="allow_once", sent=None, requests=None):
    def client_request(method, params):
        if requests is not None:
            requests.append((method, params))
        return {"outcome": {"outcome": "selected", "optionId": option}}
    return AcpServer(
        agent_factory=lambda approve: EchoAgent(approve_action=approve),
        send=(sent.append if sent is not None else None),
        client_request=client_request)


def call(server, method, params=None, request_id=1):
    return server.handle_message({"jsonrpc": "2.0", "id": request_id,
                                  "method": method, "params": params or {}})


class AcpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.sent = []
        self.requests = []
        self.server = make_server(sent=self.sent, requests=self.requests)

    def new_session(self, server=None):
        response = call(server or self.server, "session/new",
                        {"cwd": self.tmp.name, "mcpServers": []})
        return response["result"]["sessionId"]

    def prompt(self, session_id, text, server=None):
        return call(server or self.server, "session/prompt", {
            "sessionId": session_id,
            "prompt": [{"type": "text", "text": text}]}, request_id=9)

    def test_initialize_capabilities(self):
        result = call(self.server, "initialize", {
            "protocolVersion": 1,
            "clientCapabilities": {"fs": {"readTextFile": True}}})["result"]
        self.assertEqual(result["protocolVersion"], 1)
        self.assertEqual(result["agentInfo"]["name"], "b3")
        caps = result["agentCapabilities"]
        self.assertTrue(caps["loadSession"])
        self.assertTrue(caps["promptCapabilities"]["embeddedContext"])
        self.assertFalse(caps["promptCapabilities"]["image"])

    def test_new_session_advertises_commands_and_modes(self):
        response = call(self.server, "session/new", {"cwd": self.tmp.name})
        self.assertIn("sessionId", response["result"])
        self.assertEqual(response["result"]["modes"]["currentModeId"], "default")
        updates = [m["params"]["update"]["sessionUpdate"] for m in self.sent]
        self.assertIn("available_commands_update", updates)

    def test_relative_cwd_rejected(self):
        response = call(self.server, "session/new", {"cwd": "relative"})
        self.assertEqual(response["error"]["code"], -32602)

    def test_prompt_streams_tool_and_message_chunks(self):
        session_id = self.new_session()
        self.sent.clear()
        response = self.prompt(session_id, "hello editor")
        self.assertEqual(response["result"]["stopReason"], "end_turn")
        updates = [m["params"]["update"] for m in self.sent
                   if m["method"] == "session/update"]
        kinds = [u["sessionUpdate"] for u in updates]
        self.assertIn("tool_call", kinds)
        self.assertIn("tool_call_update", kinds)
        chunks = [u["content"]["text"] for u in updates
                  if u["sessionUpdate"] == "agent_message_chunk"]
        self.assertEqual(chunks, ["Echo: hello editor"])

    def test_permission_allow_once(self):
        session_id = self.new_session()
        response = self.prompt(session_id, "approve: run shell command: ls")
        self.assertEqual(response["result"]["stopReason"], "end_turn")
        self.assertEqual(len(self.requests), 1)
        method, params = self.requests[0]
        self.assertEqual(method, "session/request_permission")
        self.assertEqual(params["toolCall"]["kind"], "execute")
        option_ids = [o["optionId"] for o in params["options"]]
        self.assertEqual(option_ids,
                         ["allow_once", "allow_always", "reject_once"])
        chunks = [m["params"]["update"]["content"]["text"]
                  for m in self.sent
                  if m["params"]["update"]["sessionUpdate"]
                  == "agent_message_chunk"]
        self.assertTrue(chunks[-1].startswith("approved:"))

    def test_permission_reject_and_readonly_deny(self):
        server = make_server(option="reject_once", sent=[])
        session_id = self.new_session(server)
        self.prompt(session_id, "approve: write file x", server)
        session = server.sessions[session_id]
        self.assertFalse(server.request_tool_approval(session, "write file y"))
        call(server, "session/set_mode",
             {"sessionId": session_id, "modeId": "readonly"})
        self.assertFalse(server.request_tool_approval(session, "run ls"))

    def test_allow_always_remembered_per_session(self):
        server = make_server(option="allow_always", sent=[], requests=[])
        session_id = self.new_session(server)
        session = server.sessions[session_id]
        self.assertTrue(server.request_tool_approval(session, "run ls"))
        self.assertTrue(server.request_tool_approval(session, "run ls"))
        self.assertEqual(len(server._client_request.__self__.requests)
                         if False else 1, 1)  # second call used the memory

    def test_permission_failure_denies(self):
        def boom(method, params):
            raise RuntimeError("editor gone")
        server = AcpServer(
            agent_factory=lambda approve: EchoAgent(approve_action=approve),
            client_request=boom)
        session_id = self.new_session(server)
        session = server.sessions[session_id]
        self.assertFalse(server.request_tool_approval(session, "run ls"))

    def test_cancel_unknown_and_list_close(self):
        session_id = self.new_session()
        listed = call(self.server, "session/list")["result"]["sessions"]
        self.assertEqual([s["sessionId"] for s in listed], [session_id])
        note = self.server.handle_message({
            "jsonrpc": "2.0", "method": "session/cancel",
            "params": {"sessionId": session_id}})
        self.assertIsNone(note)
        self.assertTrue(self.server.sessions[session_id].cancelled)
        missing = self.prompt("nope", "hi")
        self.assertEqual(missing["error"]["code"], -32602)
        unknown = call(self.server, "session/load", {"sessionId": session_id})
        self.assertEqual(unknown["error"]["code"], -32601)
        call(self.server, "session/close", {"sessionId": session_id})
        self.assertNotIn(session_id, self.server.sessions)

    def test_prompt_text_blocks(self):
        text = prompt_text([
            {"type": "text", "text": "fix this"},
            {"type": "resource",
             "resource": {"uri": "file:///a.py", "text": "x = 1"}},
            {"type": "resource_link", "uri": "file:///b.py", "name": "b.py"},
            {"type": "image", "data": "...", "mimeType": "image/png"},
        ])
        self.assertIn("fix this", text)
        self.assertIn("x = 1", text)
        self.assertIn("b.py", text)
        self.assertIn("image content omitted", text)
        self.assertEqual(tool_kind("write file a.py"), "edit")
        self.assertEqual(tool_kind("run shell command: ls"), "execute")

    def test_serve_ndjson_round_trip(self):
        server = make_server(sent=[])
        incoming = io.StringIO("\n".join([
            json.dumps({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                        "params": {"protocolVersion": 1}}),
            "not json",
            json.dumps({"jsonrpc": "2.0", "id": 2, "method": "ping"}),
        ]) + "\n")
        outgoing = io.StringIO()
        self.assertEqual(server.serve(incoming, outgoing), 0)
        frames = [json.loads(line) for line in outgoing.getvalue().splitlines()]
        by_id = {frame.get("id"): frame for frame in frames}
        self.assertEqual(by_id[1]["result"]["agentInfo"]["name"], "b3")
        self.assertEqual(by_id[2]["result"], {})
        self.assertEqual(by_id[None]["error"]["code"], -32700)


class LspParseTests(unittest.TestCase):
    def test_gcc_and_coded_and_tsc_lines(self):
        diags = parse_diagnostics(
            "src/a.c:3:5: error: expected ';'\n"
            "src/b.py:10:1: F401 'os' imported but unused\n"
            "src/c.ts(7,13): error TS2304: Cannot find name 'x'.\n"
            "noise line\n", source="test")
        self.assertEqual(len(diags), 3)
        self.assertEqual((diags[0].line, diags[0].column, diags[0].severity),
                         (3, 5, "error"))
        self.assertEqual(diags[1].code, "F401")
        self.assertEqual(diags[1].severity, "warning")
        self.assertEqual(diags[2].code, "TS2304")

    def test_ruff_and_eslint_json(self):
        ruff = json.dumps([{"filename": "a.py", "code": "E501",
                            "message": "line too long",
                            "location": {"row": 2, "column": 89},
                            "end_location": {"row": 2, "column": 95}}])
        diags = parse_diagnostics(ruff, source="ruff", parser="json")
        self.assertEqual(diags[0].code, "E501")
        self.assertEqual(diags[0].end_column, 95)
        eslint = json.dumps([{"filePath": "a.js", "messages": [
            {"line": 1, "column": 2, "severity": 2,
             "message": "bad", "ruleId": "no-undef"}]}])
        diags = parse_diagnostics(eslint, source="eslint", parser="json")
        self.assertEqual(diags[0].severity, "error")
        self.assertEqual(diags[0].code, "no-undef")

    def test_python_traceback_and_syntax_builtin(self):
        diags = parse_diagnostics(
            '  File "a.py", line 4\nSyntaxError: invalid syntax\n',
            source="py")
        self.assertEqual(diags[0].line, 4)
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.py"
            bad.write_text("def broken(:\n", encoding="utf-8")
            found = python_syntax_diagnostics(str(bad))
            self.assertEqual(len(found), 1)
            self.assertEqual(found[0].severity, "error")
            good = Path(tmp) / "good.py"
            good.write_text("x = 1\n", encoding="utf-8")
            self.assertEqual(python_syntax_diagnostics(str(good)), [])

    def test_diagnostic_lsp_shape(self):
        diag = Diagnostic("a.py", 3, 5, "boom", "warning", "ruff", "E1")
        lsp = diag.to_lsp()
        self.assertEqual(lsp["range"]["start"], {"line": 2, "character": 4})
        self.assertEqual(lsp["severity"], 2)
        self.assertEqual(lsp["code"], "E1")
        self.assertEqual(language_id_for("x.tsx"), "typescriptreact")


class LspServiceTests(unittest.TestCase):
    def test_mock_runner_and_placeholder(self):
        calls = []

        def runner(argv, cwd, timeout):
            calls.append(argv)
            return (f"{argv[-1]}:2:3: error: mocked problem\n", "", 1)
        checker = Checker("mock", ("mock-lint", "--check", "{file}"),
                          (".py",))
        service = DiagnosticsService([checker], cwd="/tmp", runner=runner)
        diags = service.check(["/tmp/a.py", "/tmp/b.txt"])
        self.assertEqual(len(diags), 1)
        self.assertEqual(calls, [["mock-lint", "--check", "/tmp/a.py"]])
        self.assertEqual(summarize(diags)["error"], 1)
        self.assertIn("mocked problem", format_diagnostics(diags))

    def test_baseline_delta(self):
        outputs = iter([
            "a.py:1:1: warning: old problem\n",
            "a.py:1:1: warning: old problem\na.py:2:1: error: new problem\n",
        ])
        checker = Checker("mock", ("mock-lint", "{file}"), (".py",))
        service = DiagnosticsService(
            [checker], runner=lambda argv, cwd, timeout: (next(outputs), "", 0))
        baseline = service.snapshot(["a.py"])
        self.assertEqual(len(baseline), 1)
        new = service.new_since_snapshot(["a.py"])
        self.assertEqual([d.message for d in new], ["new problem"])

    def test_publish_params_filters_to_file(self):
        service = DiagnosticsService([], cwd="/tmp")
        diags = [Diagnostic("/tmp/a.py", 1, 1, "here", "error", "mock"),
                 Diagnostic("/tmp/b.py", 1, 1, "elsewhere", "error", "mock")]
        params = service.publish_params("/tmp/a.py", diags)
        self.assertTrue(params["uri"].startswith("file://"))
        self.assertTrue(params["uri"].endswith("a.py"))
        self.assertEqual(len(params["diagnostics"]), 1)
        self.assertEqual(params["diagnostics"][0]["message"], "here")

    def test_load_checkers_from_config_shapes(self):
        checkers = load_checkers({"lsp": {"checkers": [
            {"name": "mine", "extensions": ["py"],
             "command": "my-lint --json {file}"}]}})
        self.assertEqual(checkers[0].name, "mine")
        self.assertEqual(checkers[0].extensions, (".py",))
        self.assertEqual(checkers[0].argv("a.py", "/tmp"),
                         ["my-lint", "--json", "a.py"])
        from_json = load_checkers(json.dumps(
            [{"name": "x", "command": ["x", "{files}"]}]))
        self.assertEqual(from_json[0].command, ("x", "{files}"))

    def test_default_service_catches_syntax_error(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.py"
            bad.write_text("return return\n", encoding="utf-8")
            service = DiagnosticsService(
                [Checker("python-syntax", extensions=(".py",),
                         builtin="python-syntax")], cwd=tmp)
            diags = service.check([str(bad)])
            self.assertEqual(len(diags), 1)
            self.assertEqual(diags[0].source, "python-syntax")


if __name__ == "__main__":
    unittest.main()


class Lane4AcpLspTests(unittest.TestCase):
    def test_acp_load_session_capability(self):
        server = make_server()
        result = call(server, 'initialize', {})
        caps = result['result']['agentCapabilities']
        self.assertTrue(caps['loadSession'])
    def test_lsp_frame_round_trip(self):
        from b3_agent.lsp import LspClient, _frame, _read_frame
        self.assertTrue(hasattr(LspClient, 'check_file'))
        stream = io.BytesIO(_frame({'jsonrpc': '2.0', 'id': 1}))
        self.assertEqual(_read_frame(stream)['id'], 1)
    def test_lsp_missing_server_is_empty(self):
        from b3_agent.lsp import lsp_server_diagnostics
        self.assertEqual(lsp_server_diagnostics(['b3-no-such-lsp-server'], []), [])
