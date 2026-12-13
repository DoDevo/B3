import io
import json
import os
import sys
import unittest
from unittest import mock

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

import b3


class TestB3(unittest.TestCase):
    def setUp(self):
        os.environ.pop("B3_API_KEY", None)

    def test_calculator(self):
        self.assertEqual(b3.calculate("2+3*4"), 14)
        self.assertEqual(b3.calculate("(10-4)/2"), 3)

    def test_calculator_rejects_code(self):
        with self.assertRaises(Exception):
            b3.calculate("__import__('os').system('echo hi')")

    def test_help_command(self):
        self.assertIn("/calc", b3.handle_message("/help", []))

    def test_api_key_is_required(self):
        self.assertIn("API key", b3.handle_message("hello", []))

    def test_default_model_is_free(self):
        self.assertEqual(b3.DEFAULT_MODEL, "openrouter/free")

    def test_chat_uses_openrouter_api(self):
        os.environ["B3_API_KEY"] = "sk-or-test-key"
        fake_response = io.BytesIO(
            json.dumps(
                {"choices": [{"message": {"content": "Hello from the model"}}]}
            ).encode("utf-8")
        )
        fake_response.__enter__ = lambda s: s
        fake_response.__exit__ = lambda s, *a: False
        with mock.patch("b3.urllib.request.urlopen", return_value=fake_response) as urlopen:
            reply = b3.handle_message("hello", [])
        self.assertEqual(reply, "Hello from the model")
        request = urlopen.call_args[0][0]
        self.assertEqual(request.full_url, "https://openrouter.ai/api/v1/chat/completions")
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["model"], "openrouter/free")


if __name__ == "__main__":
    unittest.main()
