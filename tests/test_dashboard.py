"""Tests for the B3 local dashboard (mocked handler plus one real socket)."""

from __future__ import annotations

import http.client
import io
import json
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

from b3_agent import dashboard
from b3_agent.dashboard import (
    DashboardHandler,
    collect_memory,
    collect_sessions,
    collect_skills,
    collect_status,
    collect_usage,
    create_server,
    is_loopback_host,
    resolve_data_dir,
)
from b3_agent.dashboard_assets import CSS, JS, NAV_ITEMS, render_login, render_shell


class CaptureHandler(DashboardHandler):
    """DashboardHandler with the socket replaced by in-memory buffers."""

    def send_response(self, code, message=None):  # noqa: D102 - test double
        self.status = code

    def send_header(self, keyword, value):  # noqa: D102 - test double
        self.response_headers[keyword] = value

    def end_headers(self):  # noqa: D102 - test double
        pass

    def log_message(self, format, *args):  # noqa: A002,D102 - keep tests quiet
        pass


def make_request(data_dir, path, token="", headers=None, method="GET",
                 environ=None):
    handler = object.__new__(CaptureHandler)
    handler.path = path
    handler.command = method
    handler.headers = dict(headers or {})
    handler.wfile = io.BytesIO()
    handler.response_headers = {}
    handler.status = None
    handler.server = SimpleNamespace(
        token=token, data_dir=Path(data_dir),
        environ={} if environ is None else environ, started_at=0.0)
    if method == "GET":
        handler.do_GET()
    elif method == "HEAD":
        handler.do_HEAD()
    else:
        getattr(handler, "do_" + method)()
    return handler.status, handler.response_headers, handler.wfile.getvalue().decode()


class DashboardDataTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name)
        (self.data / "memory.json").write_text(json.dumps({"entries": [
            {"id": 1, "text": "Prefers short answers", "category": "preference"},
            {"id": 2, "text": "<script>alert(1)</script>", "category": "fact"},
        ]}), encoding="utf-8")
        (self.data / "session.json").write_text(json.dumps({
            "model": "model-a", "prompt_tokens": 10, "completion_tokens": 5,
            "messages": [
                {"role": "user", "content": "Hello B3"},
                {"role": "assistant", "content": "Hi there"},
            ]}), encoding="utf-8")
        folder = self.data / "sessions"
        folder.mkdir()
        (folder / "extra.json").write_text(json.dumps({
            "title": "Second chat", "model": "model-b",
            "usage": {"input_tokens": 7, "output_tokens": 3},
            "messages": [{"role": "user", "content": "Again"}]}),
            encoding="utf-8")

    def test_collect_memory_and_sessions(self):
        memory = collect_memory(self.data)
        self.assertEqual([item["text"] for item in memory][0],
                         "Prefers short answers")
        sessions = collect_sessions(self.data)
        self.assertEqual(len(sessions), 2)
        by_model = {item["model"]: item for item in sessions}
        self.assertEqual(by_model["model-a"]["total_tokens"], 15)
        self.assertEqual(by_model["model-a"]["preview"], "Hello B3")
        self.assertEqual(by_model["model-b"]["total_tokens"], 10)

    def test_collect_usage_aggregates_by_model(self):
        usage = collect_usage(data_dir=self.data)
        self.assertEqual(usage["sessions"], 2)
        self.assertEqual(usage["messages"], 3)
        self.assertEqual(usage["total_tokens"], 25)
        self.assertEqual(usage["by_model"][0]["model"], "model-a")

    def test_corrupt_and_missing_files_are_empty_not_errors(self):
        (self.data / "memory.json").write_text("{not json", encoding="utf-8")
        (self.data / "session.json").write_text("[]", encoding="utf-8")
        self.assertEqual(collect_memory(self.data), [])
        self.assertEqual(len(collect_sessions(self.data)), 1)  # extra.json
        empty = self.data / "nowhere"
        self.assertEqual(collect_memory(empty), [])
        self.assertEqual(collect_sessions(empty), [])

    def test_user_skill_overrides_builtin(self):
        builtin = self.data / "builtin"
        (builtin / "coding").mkdir(parents=True)
        (builtin / "coding" / "SKILL.md").write_text(
            "# Coding\nBuilt-in coding help.\n", encoding="utf-8")
        user = self.data / "skills" / "coding"
        user.mkdir(parents=True)
        (user / "SKILL.md").write_text(
            "---\nname: My Coding\ndescription: Personal coding rules.\n---\n"
            "# Ignored heading\n", encoding="utf-8")
        skills = collect_skills(self.data, builtin_dir=builtin)
        self.assertEqual(len(skills), 1)
        self.assertEqual(skills[0]["name"], "My Coding")
        self.assertEqual(skills[0]["source"], "user")
        self.assertEqual(skills[0]["description"], "Personal coding rules.")

    def test_status_never_contains_api_key(self):
        status = collect_status(
            self.data, environ={"B3_API_KEY": "secret-value-123",
                                "B3_MODEL": "model-a"})
        self.assertTrue(status["api_key_set"])
        self.assertEqual(status["model"], "model-a")
        self.assertNotIn("secret-value-123", json.dumps(status))
        self.assertEqual(status["counts"]["memory"], 2)
        self.assertEqual(status["counts"]["sessions"], 2)

    def test_resolve_data_dir_platforms_and_override(self):
        home = Path("/home/tester")
        self.assertEqual(resolve_data_dir({}, "Linux", home),
                         home / ".local" / "share" / "b3")
        self.assertEqual(
            resolve_data_dir({"XDG_DATA_HOME": "/xdg"}, "Linux", home),
            Path("/xdg") / "b3")
        self.assertEqual(resolve_data_dir({}, "Darwin", home),
                         home / "Library" / "Application Support" / "B3")
        self.assertEqual(
            resolve_data_dir({"APPDATA": "C:/Users/t/AppData/Roaming"},
                             "Windows", home),
            Path("C:/Users/t/AppData/Roaming") / "B3")
        self.assertEqual(
            resolve_data_dir({"B3_DATA_DIR": "/custom"}, "Linux", home),
            Path("/custom"))


class DashboardHttpTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.data = Path(self.tmp.name)
        (self.data / "memory.json").write_text(json.dumps(
            [{"text": "<script>alert(1)</script>"}]), encoding="utf-8")
        (self.data / "session.json").write_text(json.dumps({
            "model": "model-a", "total_tokens": 4,
            "messages": [{"role": "user", "content": "<b>hi</b>"}]}),
            encoding="utf-8")

    def test_all_pages_render_and_escape_data(self):
        for path, heading in (("/", "Status"), ("/sessions", "Sessions"),
                              ("/memory", "Memory"), ("/skills", "Skills"),
                              ("/usage", "Usage")):
            status, headers, body = make_request(self.data, path)
            self.assertEqual(status, 200, path)
            self.assertIn(heading, body)
            self.assertIn("B3 dashboard", body)
            self.assertNotIn("<script>alert(1)</script>", body)
            self.assertEqual(headers["X-Content-Type-Options"], "nosniff")
        _, _, memory_page = make_request(self.data, "/memory")
        self.assertIn("&lt;script&gt;", memory_page)

    def test_api_assets_health_and_errors(self):
        status, _, body = make_request(self.data, "/api/status")
        self.assertEqual(status, 200)
        self.assertTrue(json.loads(body)["ok"])
        status, _, body = make_request(self.data, "/api/usage")
        self.assertEqual(json.loads(body)["total_tokens"], 4)
        status, _, body = make_request(self.data, "/api/health")
        self.assertEqual(json.loads(body), {"ok": True})
        for path in ("/assets/app.css", "/assets/app.js"):
            status, _, body = make_request(self.data, path)
            self.assertEqual(status, 200, path)
            self.assertTrue(body.strip())
        self.assertEqual(make_request(self.data, "/nope")[0], 404)
        self.assertEqual(make_request(self.data, "/api/nope")[0], 404)
        status, headers, _ = make_request(self.data, "/", method="POST")
        self.assertEqual(status, 405)
        self.assertEqual(headers["Allow"], "GET, HEAD")
        status, _, body = make_request(self.data, "/", method="HEAD")
        self.assertEqual((status, body), (200, ""))

    def test_token_required_and_accepted_three_ways(self):
        status, _, body = make_request(self.data, "/", token="s3cret")
        self.assertEqual(status, 401)
        self.assertIn("Access token", body)
        status, _, body = make_request(self.data, "/api/status", token="s3cret")
        self.assertEqual(status, 401)
        self.assertEqual(json.loads(body)["error"], "token required")
        # Health and assets stay public so the login page can render.
        self.assertEqual(make_request(self.data, "/api/health",
                                      token="s3cret")[0], 200)
        self.assertEqual(make_request(self.data, "/assets/app.css",
                                      token="s3cret")[0], 200)
        bearer = {"Authorization": "Bearer s3cret"}
        self.assertEqual(make_request(self.data, "/", token="s3cret",
                                      headers=bearer)[0], 200)
        header = {"X-B3-Token": "s3cret"}
        self.assertEqual(make_request(self.data, "/", token="s3cret",
                                      headers=header)[0], 200)
        status, headers, _ = make_request(self.data, "/?token=s3cret",
                                          token="s3cret")
        self.assertEqual(status, 200)
        self.assertIn("b3_dashboard_token=s3cret", headers["Set-Cookie"])
        self.assertIn("HttpOnly", headers["Set-Cookie"])
        cookie = {"Cookie": "b3_dashboard_token=s3cret"}
        self.assertEqual(make_request(self.data, "/", token="s3cret",
                                      headers=cookie)[0], 200)
        wrong = {"Authorization": "Bearer wrong"}
        self.assertEqual(make_request(self.data, "/", token="s3cret",
                                      headers=wrong)[0], 401)

    def test_loopback_detection(self):
        for host in ("127.0.0.1", "127.5.0.9", "localhost", "::1", "[::1]"):
            self.assertTrue(is_loopback_host(host), host)
        for host in ("", "0.0.0.0", "::", "192.168.1.5", "example.com"):
            self.assertFalse(is_loopback_host(host), host)

    def test_create_server_token_policy(self):
        server = create_server("127.0.0.1", 0, data_dir=self.data, environ={})
        try:
            self.assertEqual(server.token, "")
            self.assertFalse(server.token_generated)
        finally:
            server.server_close()
        server = create_server("0.0.0.0", 0, data_dir=self.data, environ={})
        try:
            self.assertTrue(server.token)
            self.assertTrue(server.token_generated)
        finally:
            server.server_close()
        server = create_server("0.0.0.0", 0, token="chosen",
                               data_dir=self.data, environ={})
        try:
            self.assertEqual(server.token, "chosen")
            self.assertFalse(server.token_generated)
        finally:
            server.server_close()
        server = create_server("127.0.0.1", 0, data_dir=self.data,
                               environ={"B3_DASHBOARD_TOKEN": "from-env"})
        try:
            self.assertEqual(server.token, "from-env")
        finally:
            server.server_close()

    def test_real_loopback_round_trip(self):
        server = create_server("127.0.0.1", 0, data_dir=self.data, environ={})
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            port = server.server_address[1]
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
            connection.request("GET", "/api/health")
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertEqual(json.loads(response.read()), {"ok": True})
            connection.request("GET", "/usage")
            response = connection.getresponse()
            self.assertEqual(response.status, 200)
            self.assertIn("Usage", response.read().decode())
            connection.close()
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)


class DashboardAssetTests(unittest.TestCase):
    def test_assets_are_self_contained(self):
        for asset in (CSS, JS):
            self.assertNotIn("http://", asset)
            self.assertNotIn("https://", asset)
            self.assertNotIn("@import", asset)
        self.assertEqual([item[0] for item in NAV_ITEMS],
                         ["status", "sessions", "memory", "skills", "usage", "cron", "logs", "config", "gateway"])

    def test_shell_and_login_escape_titles(self):
        page = render_shell("<b>x</b>", "status", "<p>body</p>")
        self.assertIn("&lt;b&gt;x&lt;/b&gt;", page)
        self.assertIn('aria-current="page"', page)
        login = render_login("<i>bad</i>")
        self.assertIn("&lt;i&gt;bad&lt;/i&gt;", login)
        self.assertIn('name="token"', login)

    def test_module_defaults_are_localhost(self):
        self.assertEqual(dashboard.DEFAULT_HOST, "127.0.0.1")
        self.assertTrue(is_loopback_host(dashboard.DEFAULT_HOST))


if __name__ == "__main__":
    unittest.main()


class Lane4DashboardTests(unittest.TestCase):
    def test_extra_sections_routes_and_nav(self):
        from b3_agent.dashboard import API_ROUTES, EXTRA_SECTIONS, PAGE_ROUTES
        from b3_agent.dashboard_assets import NAV_ITEMS
        for name in ('cron', 'logs', 'config', 'gateway'):
            self.assertIn(name, EXTRA_SECTIONS)
            self.assertEqual(PAGE_ROUTES['/' + name], name)
            self.assertEqual(API_ROUTES['/api/' + name], name)
        self.assertTrue({'cron', 'logs', 'config', 'gateway'} <= {n[0] for n in NAV_ITEMS})
    def test_config_masked_and_gateway(self):
        from b3_agent.dashboard import collect_section
        cfg = collect_section('config')
        self.assertTrue(all(v in ('set', 'empty') for v in cfg['env'].values()))
        gw = collect_section('gateway')
        self.assertIn('telegram', gw['platforms'])
        self.assertIn('jobs', collect_section('cron'))
        self.assertIn('lines', collect_section('logs'))
