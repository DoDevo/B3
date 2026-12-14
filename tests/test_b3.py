"""Tests for B3 v0.3.0. API and git are mocked; no real key/network."""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

_ORIGINAL_CWD = None
_ORIGINAL_ENV_BYTES = None
_TEST_TMPDIR = None


def setUpModule():
    """Run every test in a temp cwd so tests never touch the real .env.

    agent.handle("/model ...") persists via Config.save_env(".env")
    relative to cwd; without this, running tests overwrote the
    developer's real .env.
    """
    global _ORIGINAL_CWD, _ORIGINAL_ENV_BYTES, _TEST_TMPDIR
    _ORIGINAL_CWD = os.getcwd()
    env_path = Path(_ORIGINAL_CWD) / ".env"
    _ORIGINAL_ENV_BYTES = env_path.read_bytes() if env_path.exists() else None
    _TEST_TMPDIR = tempfile.TemporaryDirectory(prefix="b3-tests-")
    os.chdir(_TEST_TMPDIR.name)


def tearDownModule():
    if _ORIGINAL_CWD:
        os.chdir(_ORIGINAL_CWD)
    if _TEST_TMPDIR:
        _TEST_TMPDIR.cleanup()

import b3_agent
from b3_agent.agent import (Agent, TOOL_SCHEMAS, is_tool_payload_error, normalize_tool_schema)
from b3_agent.cli import self_check
from b3_agent.client import APIClient, APIError, parse_sse_line
from b3_agent.config import DEFAULT_MODEL, Config
from b3_agent.memory import MemoryStore
from b3_agent.platform_detect import (
    data_dir, detect_platform, install_instructions)
from b3_agent.prompt import (Prompt, complete, decode_windows_key, filter_commands, suggestion_lines)
from b3_agent.self_improve import (
    apply_improvement, list_lessons, propose_improvement, record_lesson)
from b3_agent.session import Session
from b3_agent.skills import (
    load_skills, parse_skill_text, rollback_skill, save_user_skill)
from b3_agent.tools import calculate, read_text_file
from b3_agent.updater import auto_upgrade_check, run_upgrade


class FakeResponse:
    def __init__(self, payload=None, lines=None):
        self.body = json.dumps(payload or {}).encode("utf-8")
        self.lines = lines or []

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self):
        return self.body

    def __iter__(self):
        return iter(self.lines)


def chat_payload(content="Hello from the model", tool_calls=None):
    message = {"content": content}
    if tool_calls:
        message["tool_calls"] = tool_calls
    return {"model": "meta/muse-ember-1.1:free",
            "choices": [{"message": message}],
            "usage": {"prompt_tokens": 10, "completion_tokens": 5,
                      "total_tokens": 15}}


def make_agent(**kwargs):
    config = kwargs.pop("config", Config(api_key="test", memory_enabled=False))
    return Agent(config=config, **kwargs)


class TestConfig(unittest.TestCase):
    def test_defaults_are_tool_capable_free_model(self):
        config = Config()
        self.assertEqual(config.base_url, "https://openrouter.ai/api/v1")
        self.assertEqual(config.model, "meta/muse-ember-1.1:free")
        self.assertTrue(config.auto_upgrade)
        self.assertTrue(config.memory_enabled)

    def test_custom_base_url_trailing_slash(self):
        config = Config(base_url="https://api.example.com/v1/")
        self.assertEqual(config.chat_completions_url,
                         "https://api.example.com/v1/chat/completions")

    def test_full_endpoint_base_url(self):
        config = Config(base_url="https://api.example.com/v1/chat/completions")
        self.assertEqual(config.chat_completions_url,
                         "https://api.example.com/v1/chat/completions")
        self.assertEqual(config.models_url, "https://api.example.com/v1/models")

    def test_masked_key_hides_secret(self):
        config = Config(api_key="sk-or-secret-value-1234")
        self.assertNotIn("secret-value", config.masked_key())
        self.assertNotIn("secret-value", config.describe())

    def test_from_env_fallbacks_and_toggles(self):
        config = Config.from_env(env={
            "OPENAI_API_KEY": "fallback-key",
            "OPENAI_BASE_URL": "https://api.example.com/v1",
            "B3_MODEL": "custom-model", "B3_TEMPERATURE": "0.2",
            "B3_AUTO_UPGRADE": "0", "B3_MEMORY": "false"})
        self.assertEqual(config.api_key, "fallback-key")
        self.assertEqual(config.model, "custom-model")
        self.assertFalse(config.auto_upgrade)
        self.assertFalse(config.memory_enabled)


class TestPlatform(unittest.TestCase):
    def test_detect_windows(self):
        info = detect_platform(env={}, system="Windows")
        self.assertEqual(info.name, "windows")
        folder = data_dir(info, env={"APPDATA": "C:/Users/test/AppData/Roaming"})
        self.assertEqual(folder.name, "B3")

    def test_detect_linux(self):
        info = detect_platform(env={}, system="Linux")
        self.assertEqual(info.name, "linux")
        folder = data_dir(info, env={"HOME": "/home/test"})
        self.assertEqual(folder.parts[-5:], ("home", "test", ".local", "share", "b3"))

    def test_detect_termux(self):
        info = detect_platform(env={"TERMUX_VERSION": "0.118"}, system="Linux")
        self.assertEqual(info.name, "termux")

    def test_install_instructions_per_device(self):
        windows = detect_platform(env={}, system="Windows")
        termux = detect_platform(env={"TERMUX_VERSION": "1"}, system="Linux")
        self.assertIn("install.ps1", install_instructions(windows))
        self.assertIn("pkg install", install_instructions(termux))


class TestToolsAndAgent(unittest.TestCase):
    def test_version(self):
        self.assertEqual(b3_agent.__version__, "0.3.0")

    def test_calculator_and_safety(self):
        self.assertEqual(calculate("2+3*4"), 14)
        with self.assertRaises(Exception):
            calculate("__import__('os').system('echo hi')")

    def test_help_and_key_required(self):
        agent = make_agent(config=Config(api_key="", memory_enabled=False))
        self.assertIn("/settings", agent.handle("/help"))
        self.assertIn("/upgrade", agent.handle("/help"))
        self.assertIn("API key", agent.handle("hello"))

    def test_model_switch(self):
        agent = make_agent()
        agent.handle("/model my-model")
        self.assertEqual(agent.config.model, "my-model")

    def test_read_file_and_run_approval(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "note.txt"
            target.write_text("hello b3", encoding="utf-8")
            self.assertEqual(read_text_file(target), "hello b3")
        agent = make_agent()
        self.assertIn("Refused", agent.handle("/run echo hello"))
        approved = make_agent(approve_action=lambda description: True)
        self.assertIn("hello-b3", approved.handle("/run echo hello-b3"))

    def test_write_tool_refused_without_approval(self):
        agent = make_agent()
        output = agent.execute_tool(
            "write_file", {"path": "nope.txt", "content": "x"})
        self.assertTrue(output.startswith("Refused"))


class TestAPIAndToolLoop(unittest.TestCase):
    def test_chat_usage_tracking(self):
        agent = make_agent(config=Config(api_key="sk-or-test",
                                         memory_enabled=False))
        with mock.patch("b3_agent.client.urllib.request.urlopen",
                        return_value=FakeResponse(chat_payload())) as urlopen:
            reply = agent.handle("hello")
        self.assertEqual(reply, "Hello from the model")
        self.assertEqual(agent.session.total_tokens, 15)
        request = urlopen.call_args[0][0]
        payload = json.loads(request.data.decode("utf-8"))
        self.assertIn("tools", payload)

    def test_custom_base_url_and_model_request(self):
        config = Config(api_key="custom", memory_enabled=False,
                        base_url="https://api.example.com/v1/",
                        model="my-custom-model")
        agent = make_agent(config=config)
        with mock.patch("b3_agent.client.urllib.request.urlopen",
                        return_value=FakeResponse(
                            chat_payload("Custom reply"))) as urlopen:
            self.assertEqual(agent.handle("hello"), "Custom reply")
        request = urlopen.call_args[0][0]
        self.assertEqual(request.full_url,
                         "https://api.example.com/v1/chat/completions")

    def test_tool_call_loop_executes_and_answers(self):
        tool_call = {"id": "call1", "type": "function", "function": {
            "name": "calculate",
            "arguments": json.dumps({"expression": "2+3*4"})}}
        responses = [FakeResponse(chat_payload("", [tool_call])),
                     FakeResponse(chat_payload("The answer is 14"))]
        agent = make_agent()
        with mock.patch("b3_agent.client.urllib.request.urlopen",
                        side_effect=responses):
            reply = agent.handle("what is 2+3*4?")
        self.assertIn("⚙ calculate", reply)
        self.assertIn("The answer is 14", reply)

    def test_retry_on_429(self):
        client = APIClient(Config(api_key="test", max_retries=2))
        error = urllib.error.HTTPError(
            "https://api.example.com", 429, "Too Many", hdrs=None,
            fp=io.BytesIO(b"slow down"))
        with mock.patch("b3_agent.client.time.sleep"):
            with mock.patch("b3_agent.client.urllib.request.urlopen",
                            side_effect=[error, FakeResponse(
                                chat_payload("After retry"))]) as urlopen:
                result = client.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(result.content, "After retry")
        self.assertEqual(urlopen.call_count, 2)

    def test_sse_and_stream(self):
        line = 'data: {"choices": [{"delta": {"content": "hi"}}]}'
        self.assertEqual(parse_sse_line(line), "hi")
        self.assertIsNone(parse_sse_line("data: [DONE]"))
        client = APIClient(Config(api_key="test"))
        lines = [b'data: {"choices": [{"delta": {"content": "Hel"}}]}\n',
                 b'data: {"choices": [{"delta": {"content": "lo"}}]}\n',
                 b"data: [DONE]\n"]
        with mock.patch("b3_agent.client.urllib.request.urlopen",
                        return_value=FakeResponse(lines=lines)):
            pieces = list(client.stream_chat([{"role": "user", "content": "hi"}]))
        self.assertEqual("".join(pieces), "Hello")


class TestPrompt(unittest.TestCase):
    def test_slash_filter_and_complete(self):
        self.assertEqual([n for n, _ in filter_commands("/mo")], ["/model"])
        self.assertEqual(complete("/mo"), "/model")
        self.assertEqual(filter_commands("hello"), [])
        self.assertTrue(len(filter_commands("/")) >= 10)
        self.assertIn("/model", suggestion_lines("/mo")[0])


class FakeGit:
    def __init__(self, count=0, dirty="", fetch_code=0):
        self.count = count
        self.dirty = dirty
        self.fetch_code = fetch_code
        self.calls = []
        self.pulled = False

    def __call__(self, command, cwd=None, timeout=300):
        self.calls.append(command)
        joined = " ".join(command)
        def done(code=0, out="", err=""):
            return subprocess.CompletedProcess(command, code, out, err)
        if "pip" in command:
            return done(0, "installed")
        if command[:2] == ["git", "--version"]:
            return done(0, "git version 2.0")
        if "rev-parse" in command and "--short" in command:
            return done(0, "def5678" if self.pulled else "abc1234")
        if "fetch" in command:
            return done(self.fetch_code, "", "offline" if self.fetch_code else "")
        if "symbolic-full-name" in joined:
            return done(0, "origin/main")
        if "rev-list" in command:
            return done(0, str(self.count))
        if "status" in command:
            return done(0, self.dirty)
        if "log" in command:
            return done(0, "def5678 New feature")
        if "pull" in command:
            self.pulled = True
            return done(0, "Fast-forward")
        if "--check" in command:
            return done(0, "PASS")
        return done(0, "")


def make_repo(folder):
    root = Path(folder)
    (root / ".git").mkdir()
    (root / "b3_agent").mkdir()
    (root / "b3_agent" / "__init__.py").write_text(
        '__version__ = "0.3.0"\n', encoding="utf-8")
    return root


class TestUpdater(unittest.TestCase):
    def tearDown(self):
        os.environ.pop("B3_SKIP_AUTO_UPGRADE", None)

    def test_up_to_date(self):
        with tempfile.TemporaryDirectory() as folder:
            result = run_upgrade(root=make_repo(folder), runner=FakeGit(0),
                                 print_fn=lambda line: None)
        self.assertEqual(result["status"], "up_to_date")

    def test_update_available_pulls(self):
        fake = FakeGit(count=1)
        with tempfile.TemporaryDirectory() as folder:
            result = run_upgrade(root=make_repo(folder), runner=fake,
                                 print_fn=lambda line: None)
        self.assertEqual(result["status"], "updated")
        self.assertTrue(fake.pulled)

    def test_dirty_tree_refused(self):
        fake = FakeGit(count=1, dirty=" M b3.py")
        with tempfile.TemporaryDirectory() as folder:
            result = run_upgrade(root=make_repo(folder), runner=fake,
                                 print_fn=lambda line: None)
        self.assertEqual(result["status"], "dirty")
        self.assertFalse(fake.pulled)

    def test_pip_fallback(self):
        with tempfile.TemporaryDirectory() as folder:
            result = run_upgrade(root=Path(folder), runner=FakeGit(),
                                 print_fn=lambda line: None)
        self.assertEqual(result["status"], "pip")

    def test_auto_update_pulls_and_restarts(self):
        fake = FakeGit(count=1)
        restarted = []
        with tempfile.TemporaryDirectory() as folder:
            result = auto_upgrade_check(
                config=Config(), root=make_repo(folder), runner=fake,
                print_fn=lambda line: None,
                exec_fn=lambda *args: restarted.append(args), env={})
        self.assertEqual(result["status"], "updated")
        self.assertTrue(fake.pulled)
        self.assertEqual(len(restarted), 1)

    def test_auto_up_to_date_no_pull(self):
        fake = FakeGit(count=0)
        with tempfile.TemporaryDirectory() as folder:
            result = auto_upgrade_check(
                config=Config(), root=make_repo(folder), runner=fake,
                print_fn=lambda line: None, env={})
        self.assertEqual(result["status"], "up_to_date")
        self.assertFalse(fake.pulled)

    def test_auto_disabled_no_fetch(self):
        fake = FakeGit(count=1)
        result = auto_upgrade_check(
            config=Config(auto_upgrade=False), runner=fake,
            print_fn=lambda line: None, env={})
        self.assertEqual(result["status"], "disabled")
        self.assertEqual(fake.calls, [])

    def test_auto_offline_opens_normally(self):
        fake = FakeGit(count=1, fetch_code=1)
        with tempfile.TemporaryDirectory() as folder:
            result = auto_upgrade_check(
                config=Config(), root=make_repo(folder), runner=fake,
                print_fn=lambda line: None, env={})
        self.assertEqual(result["status"], "error")
        self.assertFalse(fake.pulled)

    def test_auto_dirty_notice_only(self):
        fake = FakeGit(count=1, dirty=" M b3.py")
        with tempfile.TemporaryDirectory() as folder:
            result = auto_upgrade_check(
                config=Config(), root=make_repo(folder), runner=fake,
                print_fn=lambda line: None, env={})
        self.assertEqual(result["status"], "dirty")
        self.assertFalse(fake.pulled)


class TestMemorySkillsImprove(unittest.TestCase):
    def test_memory_add_search_forget_export(self):
        with tempfile.TemporaryDirectory() as folder:
            memory = MemoryStore(Path(folder) / "memory.json")
            entry = memory.add("User prefers short answers", tags=["preference"])
            memory.add("Project B3 is a terminal agent")
            self.assertEqual(len(memory.search("short answers")), 1)
            self.assertIn("short answers", memory.export_markdown())
            self.assertTrue(memory.forget(entry.id))
            self.assertEqual(len(memory), 1)

    def test_memory_injected_into_context(self):
        with tempfile.TemporaryDirectory() as folder:
            memory = MemoryStore(Path(folder) / "memory.json")
            memory.add("User name is Biplob and likes Bangla examples")
            agent = Agent(config=Config(api_key="test"), memory_store=memory)
            system = agent.session.messages[0]["content"]
            self.assertIn("Biplob", system)
            self.assertEqual(agent.memory_count, 1)

    def test_skill_parsing_and_builtins(self):
        skill = parse_skill_text(
            "---\nname: demo\ndescription: Demo skill\n---\n\nDo the thing.")
        self.assertEqual(skill.name, "demo")
        self.assertEqual(skill.description, "Demo skill")
        names = [item.name for item in load_skills(user_dir="/nonexistent")]
        for expected in ("coding", "research", "file-organisation",
                         "terminal-help"):
            self.assertIn(expected, names)

    def test_user_skill_save_and_rollback(self):
        with tempfile.TemporaryDirectory() as folder:
            save_user_skill("demo", "First", "Version one", user_dir=folder)
            save_user_skill("demo", "Second", "Version two", user_dir=folder)
            self.assertTrue(rollback_skill("demo", user_dir=folder))
            loaded = load_skills(builtin_dir="/nonexistent", user_dir=folder)
            self.assertEqual(loaded[0].description, "First")

    def test_lesson_and_improve_requires_approval(self):
        with tempfile.TemporaryDirectory() as folder:
            memory = MemoryStore(Path(folder) / "memory.json")
            record_lesson(memory, "Tests first worked well")
            self.assertEqual(len(list_lessons(memory)), 1)
            session = Session()
            session.add("user", "fix the coding bug")
            proposal = propose_improvement(session=session, memory=memory)
            saved = apply_improvement(
                proposal, memory, approve_fn=lambda text: False,
                user_skills_dir=Path(folder) / "skills")
            self.assertFalse(saved)
            self.assertFalse((Path(folder) / "skills").exists())
            saved = apply_improvement(
                proposal, memory, approve_fn=lambda text: True,
                user_skills_dir=Path(folder) / "skills")
            self.assertTrue(saved)


class TestSession(unittest.TestCase):
    def test_session_save_and_load(self):
        session = Session()
        session.add("user", "hello")
        session.add_usage({"prompt_tokens": 3, "completion_tokens": 2,
                           "total_tokens": 5})
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "session.json"
            session.save(target)
            loaded = Session.load(target)
        self.assertEqual(loaded.total_tokens, 5)

    def test_self_check_passes_without_key(self):
        self.assertEqual(self_check(), 0)


class TestToolPayloadAndPromptFixes(unittest.TestCase):
    def assert_tool_shape(self, tools):
        self.assertTrue(tools)
        for tool in tools:
            self.assertEqual(tool["type"], "function")
            function = tool["function"]
            self.assertTrue(function["name"])
            self.assertIn("description", function)
            self.assertIsInstance(function["parameters"], dict)

    def test_bare_tool_spec_is_wrapped(self):
        wrapped = normalize_tool_schema({
            "name": "read_file",
            "description": "Read a file",
            "parameters": {"type": "object", "properties": {}},
        })
        self.assert_tool_shape([wrapped])
        self.assertEqual(wrapped["function"]["name"], "read_file")
        self.assertIsNone(normalize_tool_schema({"description": "no name"}))
        self.assertIsNone(normalize_tool_schema("nope"))

    def test_core_and_external_tools_are_wrapped(self):
        # Regression: _external_tools() sent raw
        # {name, description, parameters} specs; OpenRouter/NVIDIA
        # rejected them with HTTP 400 "missing field type" and B3
        # fell back to plain chat on a tool-capable model.
        self.assert_tool_shape(TOOL_SCHEMAS)
        self.assert_tool_shape(make_agent()._external_tools())

    def test_tool_payload_error_wording(self):
        for error in (
            APIError("Provider returned error", status=400),
            APIError("missing field type", status=400),
            APIError("HTTP 400 Bad Request", status=400),
            APIError("tools are not supported by this model"),
            Exception("Provider returned error"),
        ):
            self.assertTrue(is_tool_payload_error(error), error)
        self.assertFalse(is_tool_payload_error(
            APIError("rate limited", status=429)))
        self.assertFalse(is_tool_payload_error(
            APIError("unauthorized", status=401)))

    def test_default_model_is_tool_capable_free(self):
        self.assertEqual(DEFAULT_MODEL, "meta/muse-ember-1.1:free")
        self.assertEqual(Config(api_key="test").model, DEFAULT_MODEL)

    def test_model_switch_never_touches_real_env(self):
        agent = make_agent()
        agent.handle("/model my-model")
        self.assertIn("my-model", Path(".env").read_text(encoding="utf-8"))
        original = Path(_ORIGINAL_CWD) / ".env"
        current = original.read_bytes() if original.exists() else None
        self.assertEqual(current, _ORIGINAL_ENV_BYTES)

    def test_lf_submits_like_enter(self):
        self.assertEqual(decode_windows_key("\n"), "enter")
        self.assertEqual(decode_windows_key("\r"), "enter")

    def test_eof_returns_none(self):
        with mock.patch("builtins.input", side_effect=EOFError):
            self.assertIsNone(Prompt()._fallback("B3 "))





class TestPing(unittest.TestCase):
    def test_ping_returns_connected_string(self):
        # Regression: ping() returned a list of model ids, so /ping and
        # doctor crashed concatenating it to a string (TypeError).
        payload = {"data": [{"id": "a"}, {"id": "b"}]}
        with mock.patch(
            "b3_agent.client.urllib.request.urlopen",
            return_value=FakeResponse(payload),
        ):
            result = APIClient(Config(api_key="test")).ping()
        self.assertEqual("✓ " + result, "✓ Connected. 2 models available.")



if __name__ == "__main__":
    unittest.main()
