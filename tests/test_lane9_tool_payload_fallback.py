"""Lane 9/10 regression tests: tool payload shape and model fallback.

Covers the 74c2433 fix. Bare MCP-style tool specs must be normalized to
the OpenAI {"type": "function", "function": {...}} envelope before they
are sent to a provider, and a provider rejection of a tools payload
must be recognised so the agent falls back to plain chat instead of
surfacing the error. Pure unit tests: no network, no API key, and
deterministic on every CI OS (ubuntu/windows/macos).
"""

import copy
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from b3_agent.agent import is_tool_payload_error, normalize_tool_schema  # noqa: E402

DEFAULT_PARAMS = {"type": "object", "properties": {}}


class NormalizeToolSchemaTests(unittest.TestCase):
    def test_bare_spec_is_wrapped_in_function_envelope(self):
        spec = {
            "name": "read_file",
            "description": "Read a file",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        }
        self.assertEqual(
            normalize_tool_schema(spec),
            {"type": "function", "function": spec},
        )

    def test_already_wrapped_spec_is_idempotent(self):
        wrapped = {
            "type": "function",
            "function": {
                "name": "run_shell",
                "description": "Run a command",
                "parameters": DEFAULT_PARAMS,
            },
        }
        self.assertEqual(normalize_tool_schema(wrapped), wrapped)
        once = normalize_tool_schema({"name": "run_shell"})
        self.assertEqual(normalize_tool_schema(once), once)

    def test_missing_description_and_parameters_get_defaults(self):
        self.assertEqual(
            normalize_tool_schema({"name": "ping"}),
            {
                "type": "function",
                "function": {
                    "name": "ping",
                    "description": "",
                    "parameters": DEFAULT_PARAMS,
                },
            },
        )

    def test_non_dict_parameters_are_replaced_with_default(self):
        for bad in (None, "object", [], 42):
            with self.subTest(parameters=bad):
                result = normalize_tool_schema(
                    {"name": "ping", "parameters": bad}
                )
                self.assertEqual(
                    result["function"]["parameters"], DEFAULT_PARAMS
                )

    def test_invalid_specs_return_none(self):
        for bad in (
            None,
            "read_file",
            [],
            {},
            {"description": "no name"},
            {"name": ""},
            {"type": "function", "function": {"description": "no name"}},
            {"type": "function", "function": "read_file"},
        ):
            with self.subTest(spec=bad):
                self.assertIsNone(normalize_tool_schema(bad))

    def test_extra_keys_are_dropped_and_input_is_not_mutated(self):
        spec = {"name": "ping", "description": "d", "extra": 1}
        original = copy.deepcopy(spec)
        result = normalize_tool_schema(spec)
        self.assertEqual(spec, original)
        self.assertEqual(
            set(result["function"]), {"name", "description", "parameters"}
        )


class _StatusError(Exception):
    def __init__(self, message, status):
        super().__init__(message)
        self.status = status


class ToolPayloadFallbackTests(unittest.TestCase):
    """is_tool_payload_error gates the plain-chat model fallback."""

    def test_http_400_status_triggers_fallback(self):
        self.assertTrue(
            is_tool_payload_error(_StatusError("opaque provider error", 400))
        )

    def test_provider_rejection_markers_trigger_fallback(self):
        messages = [
            "tools are not supported by this model",
            "Missing field: tools[0].function",
            "Provider returned error",
            "HTTP 400 from provider",
            "400 Bad Request",
            "Invalid request: malformed payload",
            "Unsupported parameter: tools",
            "this model does not support tool calling",
            "TOOL CALLING FAILED",
        ]
        for message in messages:
            with self.subTest(message=message):
                self.assertTrue(is_tool_payload_error(RuntimeError(message)))

    def test_unrelated_errors_do_not_trigger_fallback(self):
        errors = [
            RuntimeError("connection reset by peer"),
            TimeoutError("request timed out"),
            ValueError("invalid api key"),
            RuntimeError("rate limit exceeded, retry later"),
            _StatusError("internal server error", 500),
            _StatusError("unauthorized", 401),
        ]
        for error in errors:
            with self.subTest(error=str(error)):
                self.assertFalse(is_tool_payload_error(error))


if __name__ == "__main__":
    unittest.main()
