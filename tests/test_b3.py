"""Tests for B3 v0.2.0. The API is mocked; no real key is needed."""

import io
import json
import os
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import b3_agent
from b3_agent.agent import Agent
from b3_agent.cli import self_check
from b3_agent.client import APIClient, parse_sse_line
from b3_agent.config import Config
from b3_agent.platform_detect import (
    data_dir, detect_platform, install_instructions)
from b3_agent.session import Session
from b3_agent.tools import calculate, read_text_file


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


def chat_payload(content="Hello from the model"):
    return {
        "model": "openrouter/free",
        "choices": [{"message": {"content": content}}],
        "usage": {
            "prompt_tokens": 10,
            "completion_tokens": 5,
            "total_tokens": 15,
        },
    }


class TestConfig(unittest.TestCase):
    def test_defaults_are_openrouter_free(self):
        config = Config()
        self.assertEqual(config.base_url, "https://openrouter.ai/api/v1")
        self.assertEqual(config.model, "openrouter/free")
        self.assertEqual(
            config.chat_completions_url,
            "https://openrouter.ai/api/v1/chat/completions")

    def test_custom_base_url_trailing_slash(self):
        config = Config(base_url="https://api.example.com/v1/")
        self.assertEqual(
            config.chat_completions_url,
            "https://api.example.com/v1/chat/completions")

    def test_full_endpoint_base_url(self):
        config = Config(
            base_url="https://api.example.com/v1/chat/completions")
        self.assertEqual(
            config.chat_completions_url,
            "https://api.example.com/v1/chat/completions")

    def test_masked_key_hides_secret(self):
        config = Config(api_key="sk-or-secret-value-1234")
        self.assertNotIn("secret-value", config.masked_key())
        self.assertNotIn("secret-value", config.describe())

    def test_from_env_fallbacks_and_advanced(self):
        config = Config.from_env(env={
            "OPENAI_API_KEY": "fallback-key",
            "OPENAI_BASE_URL": "https://api.example.com/v1",
            "B3_MODEL": "custom-model",
            "B3_TEMPERATURE": "0.2",
            "B3_MAX_RETRIES": "5",
        })
        self.assertEqual(config.api_key, "fallback-key")
        self.assertEqual(config.base_url, "https://api.example.com/v1")
        self.assertEqual(config.model, "custom-model")
        self.assertEqual(config.temperature, 0.2)
        self.assertEqual(config.max_retries, 5)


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
        self.assertEqual(str(folder), "/home/test/.local/share/b3")

    def test_detect_termux(self):
        info = detect_platform(
            env={"TERMUX_VERSION": "0.118"}, system="Linux")
        self.assertEqual(info.name, "termux")
        self.assertTrue(info.is_termux)

    def test_install_instructions_per_device(self):
        windows = detect_platform(env={}, system="Windows")
        termux = detect_platform(env={"TERMUX_VERSION": "1"}, system="Linux")
        self.assertIn("install.ps1", install_instructions(windows))
        self.assertIn("pkg install", install_instructions(termux))


class TestToolsAndAgent(unittest.TestCase):
    def test_version(self):
        self.assertEqual(b3_agent.__version__, "0.2.0")

    def test_calculator(self):
        self.assertEqual(calculate("2+3*4"), 14)
        self.assertEqual(calculate("(10-4)/2"), 3)

    def test_calculator_rejects_code(self):
        with self.assertRaises(Exception):
            calculate("__import__('os').system('echo hi')")

    def test_help_command(self):
        agent = Agent(config=Config(api_key=""))
        self.assertIn("/calc", agent.handle("/help"))
        self.assertIn("/run", agent.handle("/help"))

    def test_api_key_is_required(self):
        agent = Agent(config=Config(api_key=""))
        self.assertIn("API key", agent.handle("hello"))

    def test_model_switch(self):
        agent = Agent(config=Config(api_key="test"))
        self.assertIn("openrouter/free", agent.handle("/model"))
        agent.handle("/model my-model")
        self.assertEqual(agent.config.model, "my-model")

    def test_read_file(self):
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "note.txt"
            target.write_text("hello b3", encoding="utf-8")
            self.assertEqual(read_text_file(target), "hello b3")
            agent = Agent(config=Config(api_key="test"))
            self.assertEqual(agent.handle("/read " + str(target)), "hello b3")

    def test_run_refused_without_approval(self):
        agent = Agent(config=Config(api_key="test"))
        self.assertIn("Refused", agent.handle("/run echo hello"))

    def test_run_with_approval(self):
        agent = Agent(
            config=Config(api_key="test"),
            approve_run=lambda command: True)
        self.assertIn("hello-b3", agent.handle("/run echo hello-b3"))


class TestAPI(unittest.TestCase):
    def test_chat_usage_tracking(self):
        agent = Agent(config=Config(api_key="sk-or-test-key"))
        fake = FakeResponse(chat_payload())
        with mock.patch(
                "b3_agent.client.urllib.request.urlopen",
                return_value=fake) as urlopen:
            reply = agent.handle("hello")
        self.assertEqual(reply, "Hello from the model")
        self.assertEqual(agent.session.total_tokens, 15)
        request = urlopen.call_args[0][0]
        self.assertEqual(
            request.full_url,
            "https://openrouter.ai/api/v1/chat/completions")
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["model"], "openrouter/free")

    def test_custom_base_url_and_model_request(self):
        config = Config(
            api_key="custom-key",
            base_url="https://api.example.com/v1/",
            model="my-custom-model")
        agent = Agent(config=config)
        fake = FakeResponse(chat_payload("Custom reply"))
        with mock.patch(
                "b3_agent.client.urllib.request.urlopen",
                return_value=fake) as urlopen:
            reply = agent.handle("hello")
        self.assertEqual(reply, "Custom reply")
        request = urlopen.call_args[0][0]
        self.assertEqual(
            request.full_url, "https://api.example.com/v1/chat/completions")
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["model"], "my-custom-model")

    def test_retry_on_429(self):
        client = APIClient(Config(api_key="test", max_retries=2))
        error = urllib.error.HTTPError(
            "https://api.example.com", 429, "Too Many Requests",
            hdrs=None, fp=io.BytesIO(b"slow down"))
        fake = FakeResponse(chat_payload("After retry"))
        with mock.patch("b3_agent.client.time.sleep"):
            with mock.patch(
                    "b3_agent.client.urllib.request.urlopen",
                    side_effect=[error, fake]) as urlopen:
                result = client.chat([{"role": "user", "content": "hi"}])
        self.assertEqual(result.content, "After retry")
        self.assertEqual(urlopen.call_count, 2)

    def test_sse_parsing(self):
        line = 'data: {"choices": [{"delta": {"content": "hi"}}]}'
        self.assertEqual(parse_sse_line(line), "hi")
        self.assertIsNone(parse_sse_line("data: [DONE]"))
        self.assertIsNone(parse_sse_line(""))

    def test_stream_chat(self):
        client = APIClient(Config(api_key="test"))
        lines = [
            b'data: {"choices": [{"delta": {"content": "Hel"}}]}\n',
            b'data: {"choices": [{"delta": {"content": "lo"}}]}\n',
            b"data: [DONE]\n",
        ]
        fake = FakeResponse(lines=lines)
        with mock.patch(
                "b3_agent.client.urllib.request.urlopen", return_value=fake):
            pieces = list(client.stream_chat(
                [{"role": "user", "content": "hi"}]))
        self.assertEqual("".join(pieces), "Hello")


class TestSession(unittest.TestCase):
    def test_session_save_and_load(self):
        session = Session()
        session.add("user", "hello")
        session.add("assistant", "hi")
        session.add_usage({
            "prompt_tokens": 3, "completion_tokens": 2, "total_tokens": 5})
        with tempfile.TemporaryDirectory() as folder:
            target = Path(folder) / "session.json"
            session.save(target)
            loaded = Session.load(target)
        self.assertEqual(loaded.total_tokens, 5)
        self.assertIn("hello", loaded.history_text())

    def test_session_clear_keeps_system(self):
        session = Session()
        session.add("system", "be helpful")
        session.add("user", "hello")
        session.clear()
        self.assertEqual(len(session.messages), 1)
        self.assertEqual(session.messages[0]["role"], "system")

    def test_self_check_passes_without_key(self):
        self.assertEqual(self_check(), 0)


if __name__ == "__main__":
    unittest.main()
