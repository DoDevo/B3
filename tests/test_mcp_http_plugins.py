"""Tests for b3_agent.mcp_http and b3_agent.plugin_sources (mock HTTP)."""

import base64
import hashlib
import json
import os
import stat
import tempfile
import unittest
import urllib.parse
from pathlib import Path

from b3_agent.mcp_http import (
    AuthRequired, HttpTransport, McpHttpError, OAuthConfig, ParkedError,
    TokenStore, discover_oauth, exchange_code, handle_server_request,
    parse_sse, parse_www_authenticate, pkce_pair, register_client,
    start_authorization, transport_from_config, validate_server_url)
from b3_agent.plugin_sources import (
    CapabilityGrants, PluginSource, collect_registrations,
    discover_bundled, discover_entrypoints, discover_project,
    load_plugin, merge_sources)


class FakeResponse:
    def __init__(self, status=200, body=b"", headers=None):
        self.status = status
        self._body = body if isinstance(body, bytes) else body.encode()
        self.headers = headers or {}

    def read(self):
        return self._body

    def getcode(self):
        return self.status

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def json_response(payload, status=200, headers=None):
    merged = {"Content-Type": "application/json"}
    merged.update(headers or {})
    return FakeResponse(status, json.dumps(payload), merged)


class QueueOpener:
    """Returns queued responses; records (method, url, headers, body)."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def __call__(self, request, timeout=None):
        body = request.data or b""
        self.calls.append((request.get_method(), request.full_url,
                           dict(request.headers), body))
        if not self.responses:
            raise AssertionError("unexpected request to %s" % request.full_url)
        item = self.responses.pop(0)
        if isinstance(item, Exception):
            raise item
        return item


def rpc(req_id, result):
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


class UrlAndSseTests(unittest.TestCase):
    def test_url_validation(self):
        self.assertEqual(validate_server_url("https://x.example/mcp"),
                         "https://x.example/mcp")
        self.assertTrue(validate_server_url("http://127.0.0.1:9/mcp"))
        for bad in ("http://x.example/mcp", "https://u:p@x.example/mcp",
                    "https://x.example/mcp#frag", "ftp://x.example", ""):
            with self.assertRaises(ValueError):
                validate_server_url(bad)

    def test_sse_parsing(self):
        events = list(parse_sse([
            ": keepalive", "id: 7", 'data: {"a":', 'data: 1}', "",
            "event: ping", "data: {}", ""]))
        self.assertEqual(events[0]["id"], "7")
        self.assertEqual(json.loads(events[0]["data"]), {"a": 1})
        self.assertEqual(events[1]["event"], "ping")

    def test_www_authenticate_and_pkce(self):
        parsed = parse_www_authenticate(
            'Bearer resource_metadata="https://x.example/meta", scope="mcp"')
        self.assertEqual(parsed["scope"], "mcp")
        verifier, challenge = pkce_pair()
        expect = base64.urlsafe_b64encode(
            hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
        self.assertEqual(challenge, expect)


class TransportTests(unittest.TestCase):
    def test_json_round_trip_and_session(self):
        opener = QueueOpener([
            json_response(rpc(1, {"protocolVersion": "2025-03-26"}),
                          headers={"Mcp-Session-Id": "s-1"}),
            json_response(rpc(2, {"tools": []})),
        ])
        transport = HttpTransport("https://x.example/mcp", opener=opener)
        transport({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        answer = transport({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        self.assertEqual(answer["result"], {"tools": []})
        self.assertEqual(transport.session_id, "s-1")
        second_headers = {k.lower(): v for k, v in opener.calls[1][2].items()}
        self.assertEqual(second_headers["mcp-session-id"], "s-1")
        self.assertIn("text/event-stream", second_headers["accept"])

    def test_sse_reply_dispatches_sampling_request(self):
        stream = (
            'data: {"jsonrpc":"2.0","id":"srv-1",'
            '"method":"sampling/createMessage",'
            '"params":{"messages":[{"role":"user",'
            '"content":{"type":"text","text":"hi"}}]}}\n\n'
            'data: {"jsonrpc":"2.0","method":"notifications/progress",'
            '"params":{}}\n\n'
            'data: {"jsonrpc":"2.0","id":5,"result":{"ok":true}}\n\n')
        opener = QueueOpener([
            FakeResponse(200, stream, {"Content-Type": "text/event-stream"}),
            FakeResponse(202, b""),
        ])
        seen = []

        def sampling(params):
            seen.append(params)
            return {"content": {"type": "text", "text": "hello"}}

        transport = HttpTransport("https://x.example/mcp", opener=opener,
                                  sampling=sampling)
        answer = transport({"jsonrpc": "2.0", "id": 5, "method": "tools/call"})
        self.assertEqual(answer["result"], {"ok": True})
        self.assertEqual(len(seen), 1)
        self.assertEqual(len(transport.notifications), 1)
        reply = json.loads(opener.calls[1][3].decode())
        self.assertEqual(reply["id"], "srv-1")
        self.assertEqual(reply["result"]["content"]["text"], "hello")

    def test_retry_then_success_and_parking(self):
        sleeps = []
        opener = QueueOpener([FakeResponse(503, b"busy"),
                              json_response(rpc(1, {}))])
        transport = HttpTransport("https://x.example/mcp", opener=opener,
                                  sleep=sleeps.append, backoff=0.25)
        transport({"jsonrpc": "2.0", "id": 1, "method": "ping"})
        self.assertEqual(sleeps, [0.25])

        opener = QueueOpener([FakeResponse(503, b"busy")])
        transport = HttpTransport("https://x.example/mcp", opener=opener,
                                  max_retries=0, sleep=lambda s: None)
        with self.assertRaises(McpHttpError):
            transport({"jsonrpc": "2.0", "id": 1, "method": "ping"})
        self.assertTrue(transport.is_parked())
        with self.assertRaises(ParkedError):
            transport({"jsonrpc": "2.0", "id": 2, "method": "ping"})
        transport.unpark()
        self.assertFalse(transport.is_parked())

    def test_session_expiry_reinitializes_once(self):
        opener = QueueOpener([
            json_response(rpc(1, {"protocolVersion": "2025-03-26"}),
                          headers={"Mcp-Session-Id": "old"}),
            FakeResponse(404, b"gone"),
            json_response(rpc(1, {"protocolVersion": "2025-03-26"}),
                          headers={"Mcp-Session-Id": "new"}),
            json_response(rpc(2, {"tools": [1]})),
        ])
        transport = HttpTransport("https://x.example/mcp", opener=opener)
        transport({"jsonrpc": "2.0", "id": 1, "method": "initialize"})
        answer = transport({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})
        self.assertEqual(answer["result"], {"tools": [1]})
        self.assertEqual(transport.session_id, "new")

    def test_listen_once_405_is_legal(self):
        opener = QueueOpener([FakeResponse(405, b"no stream")])
        transport = HttpTransport("https://x.example/mcp", opener=opener)
        self.assertEqual(transport.listen_once(), [])

    def test_transport_from_config(self):
        transport = transport_from_config(
            "demo", {"url": "https://x.example/mcp", "timeout": 5,
                     "oauth": {"client_id": "abc",
                               "token_endpoint": "https://x.example/token"}})
        self.assertEqual(transport.timeout, 5.0)
        self.assertEqual(transport.oauth.client_id, "abc")
        with self.assertRaises(ValueError):
            transport_from_config("demo", {"command": "server"})


class ServerRequestTests(unittest.TestCase):
    def test_sampling_refused_by_default(self):
        reply = handle_server_request(
            {"id": 1, "method": "sampling/createMessage",
             "params": {"messages": [{"role": "user"}]}})
        self.assertEqual(reply["error"]["code"], -32601)

    def test_elicitation_decline_and_validation(self):
        request = {"id": 2, "method": "elicitation/create",
                   "params": {"message": "Name?",
                              "requestedSchema": {
                                  "type": "object",
                                  "properties": {"name": {"type": "string"}},
                                  "required": ["name"]}}}
        self.assertEqual(handle_server_request(request)["result"],
                         {"action": "decline"})
        bad = handle_server_request(
            request, elicitation=lambda p: {"action": "accept",
                                            "content": {"name": 3}})
        self.assertIn("error", bad)
        good = handle_server_request(
            request, elicitation=lambda p: {"action": "accept",
                                            "content": {"name": "Ada"}})
        self.assertEqual(good["result"]["content"], {"name": "Ada"})


class OAuthTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store = TokenStore(Path(self.tmp.name) / "tokens")
        self.config = OAuthConfig(
            authorization_endpoint="https://auth.example/authorize",
            token_endpoint="https://auth.example/token",
            client_id="b3-client", scopes=["mcp"],
            resource="https://x.example/mcp")

    def test_token_store_private_and_expiry(self):
        record = self.store.save("https://x.example/mcp",
                                 {"access_token": "secret", "expires_in": 3600})
        self.assertFalse(TokenStore.is_expired(record))
        self.assertTrue(TokenStore.is_expired({"access_token": "x",
                                               "expires_at": 1}))
        loaded = self.store.load("https://x.example/mcp")
        self.assertEqual(loaded["access_token"], "secret")
        if os.name == "posix":
            files = list((Path(self.tmp.name) / "tokens").glob("*.json"))
            self.assertEqual(stat.S_IMODE(files[0].stat().st_mode), 0o600)
        self.assertTrue(self.store.delete("https://x.example/mcp"))

    def test_authorization_url_has_pkce_and_state(self):
        url, state, verifier = start_authorization(self.config)
        query = dict(urllib.parse.parse_qsl(urllib.parse.urlsplit(url).query))
        self.assertEqual(query["code_challenge_method"], "S256")
        self.assertEqual(query["state"], state)
        self.assertTrue(verifier)

    def test_401_refreshes_once(self):
        self.store.save("https://x.example/mcp",
                        {"access_token": "old", "refresh_token": "r-1"})
        opener = QueueOpener([
            FakeResponse(401, b"expired"),
            json_response({"access_token": "fresh", "expires_in": 60}),
            json_response(rpc(1, {"ok": True})),
        ])
        transport = HttpTransport("https://x.example/mcp", opener=opener,
                                  token_store=self.store, oauth=self.config)
        answer = transport({"jsonrpc": "2.0", "id": 1, "method": "ping"})
        self.assertEqual(answer["result"], {"ok": True})
        headers = {k.lower(): v for k, v in opener.calls[2][2].items()}
        self.assertEqual(headers["authorization"], "Bearer fresh")
        self.assertEqual(self.store.load("https://x.example/mcp")
                         ["refresh_token"], "r-1")

    def test_401_without_refresh_needs_auth(self):
        opener = QueueOpener([FakeResponse(401, b"no")])
        transport = HttpTransport("https://x.example/mcp", opener=opener,
                                  token_store=self.store, oauth=self.config)
        with self.assertRaises(AuthRequired) as caught:
            transport({"jsonrpc": "2.0", "id": 1, "method": "ping"})
        self.assertIn("code_challenge", caught.exception.authorization_url)

    def test_discovery_registration_and_exchange(self):
        def opener(request, timeout=None):
            url = request.full_url
            if url.endswith("oauth-protected-resource"):
                return json_response({
                    "authorization_servers": ["https://auth.example"],
                    "scopes_supported": ["mcp"]})
            if url.endswith("oauth-authorization-server"):
                return json_response({
                    "authorization_endpoint": "https://auth.example/authorize",
                    "token_endpoint": "https://auth.example/token",
                    "registration_endpoint": "https://auth.example/register"})
            if url.endswith("/register"):
                return json_response({"client_id": "dyn-1"}, status=201)
            if url.endswith("/token"):
                form = dict(urllib.parse.parse_qsl(request.data.decode()))
                self.assertEqual(form["grant_type"], "authorization_code")
                return json_response({"access_token": "tok", "expires_in": 10})
            raise AssertionError(url)

        config = discover_oauth("https://x.example/mcp", opener=opener)
        self.assertEqual(config.scopes, ["mcp"])
        self.assertEqual(register_client(config, opener=opener), "dyn-1")
        tokens = exchange_code(config, "code-1", "verifier", opener=opener)
        self.assertEqual(tokens["access_token"], "tok")


def write_plugin(root, name, capabilities, body="TOOLS = {}\n"):
    directory = Path(root) / name
    directory.mkdir(parents=True)
    (directory / "plugin.json").write_text(json.dumps({
        "name": name, "version": "1.0", "capabilities": capabilities}))
    (directory / "plugin.py").write_text(body)
    return directory


class PluginSourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)

    def test_bundled_and_unknown_capability(self):
        write_plugin(self.root, "good", ["tools.register"])
        write_plugin(self.root, "bad", ["teleport"])
        found = {s.name: s for s in discover_bundled(self.root)}
        self.assertTrue(found["good"].enabled)
        self.assertFalse(found["bad"].enabled)
        self.assertIn("unknown capabilities", found["bad"].error)

    def test_project_plugins_need_trust(self):
        write_plugin(self.root / ".b3" / "plugins", "proj", ["hooks"])
        untrusted = discover_project(self.root)
        self.assertFalse(untrusted[0].enabled)
        with self.assertRaises(PermissionError):
            load_plugin(untrusted[0], CapabilityGrants(self.root / "g.json"))
        trusted = discover_project(self.root, trusted=True)
        self.assertTrue(trusted[0].enabled)

    def test_entrypoints_discovered_without_loading(self):
        class Dist:
            version = "2.0"
            metadata = {"B3-Capabilities": "network, tools.register"}

        class Point:
            name = "ext"
            dist = Dist()

            def load(self):
                raise AssertionError("discovery must not load")

        class Finder:
            def select(self, group):
                self.group = group
                return [Point()]

        found = discover_entrypoints(entry_points_fn=lambda: Finder())
        self.assertEqual(found[0].kind, "entrypoint")
        self.assertEqual(found[0].capabilities, ["network", "tools.register"])

    def test_merge_precedence(self):
        bundled = PluginSource(name="dup", kind="bundled")
        user = PluginSource(name="dup", kind="user")
        project = PluginSource(name="dup", kind="project")
        self.assertIs(merge_sources([bundled], [user])["dup"], user)
        self.assertIs(merge_sources([user], [project])["dup"], project)

    def test_grants_gate_loading_and_digest_reconsent(self):
        write_plugin(self.root, "needy", ["shell"],
                     body="TOOLS = {'run': lambda: 'ran'}\n")
        source = discover_bundled(self.root)[0]
        grants = CapabilityGrants(self.root / "grants.json")
        with self.assertRaises(PermissionError):
            load_plugin(source, grants)
        grants.grant(source, ["shell"])
        module = load_plugin(source, grants)
        self.assertEqual(collect_registrations(module)["tools"]["run"](), "ran")
        # Same plugin, new version asking for more: old grant no longer counts.
        changed = PluginSource(name="needy", kind="bundled", version="2.0",
                               capabilities=["shell", "network"],
                               path=source.path)
        self.assertEqual(sorted(grants.missing(changed)), ["network", "shell"])
        self.assertTrue(grants.revoke("needy"))


if __name__ == "__main__":
    unittest.main()



class AuditAdditionTests(unittest.TestCase):
    def test_tool_policy_trust_and_globs(self):
        from b3_agent.mcp_http import ToolPolicy
        policy = ToolPolicy(include=["read_*", "search"],
                            exclude=["read_secret*"],
                            require_trust=True, trusted_servers=["demo"])
        self.assertFalse(policy.allows("other", "search"))
        self.assertTrue(policy.allows("demo", "read_file"))
        self.assertFalse(policy.allows("demo", "read_secret_key"))
        self.assertFalse(policy.allows("demo", "delete_file"))
        tools = [{"name": "search"}, {"name": "delete_file"}]
        self.assertEqual(policy.filter_tools("demo", tools),
                         [{"name": "search"}])

    def test_circuit_breaker_opens_and_recovers(self):
        from b3_agent.mcp_http import CircuitBreaker
        now = [1000.0]
        breaker = CircuitBreaker(threshold=2, reset_seconds=30,
                                 clock=lambda: now[0])

        def boom():
            raise RuntimeError("down")

        for _ in range(2):
            with self.assertRaises(RuntimeError):
                breaker.call(boom)
        self.assertTrue(breaker.is_open)
        with self.assertRaises(ParkedError):
            breaker.call(lambda: "never")
        now[0] += 31
        self.assertEqual(breaker.call(lambda: "back"), "back")
        self.assertFalse(breaker.is_open)

    def test_url_mode_elicitation(self):
        request = {"id": 9, "method": "elicitation/create",
                   "params": {"mode": "url", "message": "Authorize",
                              "url": "https://auth.example/consent",
                              "elicitationId": "e-1"}}
        self.assertEqual(handle_server_request(request)["result"],
                         {"action": "decline"})
        accepted = handle_server_request(
            request, elicitation=lambda p: {"action": "accept"})
        self.assertEqual(accepted["result"], {"action": "accept"})
        bad = dict(request, params=dict(request["params"],
                                        url="http://evil.example/x"))
        reply = handle_server_request(
            bad, elicitation=lambda p: {"action": "accept"})
        self.assertIn("error", reply)

    def test_plugin_state_persists_and_only_disables(self):
        from b3_agent.plugin_sources import PluginState
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "state.json"
            state = PluginState(path)
            state.set_enabled("demo", False)
            reloaded = PluginState(path)
            self.assertFalse(reloaded.is_enabled("demo"))
            sources = {"demo": PluginSource(name="demo", kind="user"),
                       "keep": PluginSource(name="keep", kind="user",
                                            enabled=False, error="bad")}
            reloaded.apply(sources)
            self.assertFalse(sources["demo"].enabled)
            self.assertEqual(sources["keep"].error, "bad")
            reloaded.set_enabled("demo", True)
            self.assertTrue(PluginState(path).is_enabled("demo"))
