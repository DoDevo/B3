"""Mocked tests for B3 advanced components. Original B3 tests."""
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from b3_agent import providers
from b3_agent.auth import CredentialStore, device_code_flow, refresh_token
from b3_agent.checkpoints import CheckpointStore, needs_approval
from b3_agent.compress import budget_status, compress_messages, estimate_tokens
from b3_agent.config import Config
from b3_agent.scheduler import Scheduler, cron_matches, valid_schedule
from b3_agent.search import SearchIndex, export_session, format_results
from b3_agent.skill_admin import SkillUsage, validate_skill_text

HERMES_IDS = ["actual","ai-gateway","alibaba-coding-plan","alibaba","anthropic","arcee","azure-foundry","bedrock","commandcode","custom","deepinfra","deepseek","fireworks","gmi","huggingface","kilocode","kimi-coding","lmstudio","meta-ai","minimax","nebius-token-factory","nous","novita","nvidia","ollama-cloud","openai-codex","opencode-zen","openrouter","qwen-oauth","router","stepfun","tencent-tokenhub","upstage","vertex","xai","xiaomi","zai"]

class ProviderTests(unittest.TestCase):
    def test_catalogue_has_37_hermes_ids(self):
        names = {p.name for p in providers.PROFILES}
        self.assertTrue(set(HERMES_IDS).issubset(names))
        self.assertGreaterEqual(len(providers.PROFILES), 40)
    def test_auth_types_valid(self):
        for profile in providers.PROFILES:
            self.assertIn(profile.auth_type, providers.AUTH_TYPES)
    def test_nous_honest(self):
        nous = providers.get_profile("nous")
        self.assertIn("nousresearch.com", nous.base_url + nous.auth_url)
        self.assertTrue("credit" in nous.notes.lower() or "subscription" in nous.notes.lower())
    def test_codex_honest(self):
        self.assertIn("api key", providers.get_profile("openai-codex").notes.lower())
    def test_apply_profile(self):
        config = Config()
        providers.apply_profile(config, providers.get_profile("deepseek"), api_key="k", model="m")
        self.assertEqual((config.provider, config.model, config.api_key), ("deepseek", "m", "k"))
    def test_doctor_redacts(self):
        config = Config(api_key="secret-key-123")
        self.assertNotIn("secret-key-123", providers.doctor_report(config))
    def test_list_models_mocked(self):
        payload = json.dumps({"data": [{"id": "model-a"}]}).encode()
        class Response:
            def read(self): return payload
            def __enter__(self): return self
            def __exit__(self, *args): return False
        with mock.patch("b3_agent.providers.urllib.request.urlopen", return_value=Response()):
            self.assertEqual(providers.list_models(Config()), ["model-a"])
    def test_fallback_restores_model(self):
        config = Config(model="primary", fallback_model="backup")
        calls = []
        def fake(messages, tools=None):
            calls.append(config.model)
            if config.model == "primary": raise RuntimeError("down")
            return "ok"
        result = providers.chat_with_fallback(config, fake, [])
        self.assertEqual((result, config.model), ("ok", "primary"))

class AuthTests(unittest.TestCase):
    def test_credential_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            store = CredentialStore(Path(tmp))
            store.set("openrouter", {"api_key": "k"})
            self.assertEqual(store.get("openrouter")["api_key"], "k")
            store.delete("openrouter")
            self.assertIsNone(store.get("openrouter"))
    def test_device_flow_success(self):
        responses = [{"device_code": "d", "user_code": "U", "verification_url": "https://example.com", "interval": 0, "expires_in": 60}, {"error": "authorization_pending"}, {"access_token": "tok"}]
        token = device_code_flow("https://example.com/device", "https://example.com/token", "client", opener=lambda url, data: responses.pop(0), show=lambda text: None, open_browser=False, sleep=lambda seconds: None)
        self.assertEqual(token["access_token"], "tok")
    def test_device_flow_timeout(self):
        responses = [{"device_code": "d", "user_code": "U", "verification_url": "https://example.com", "interval": 0, "expires_in": 0}]
        with self.assertRaises(Exception):
            device_code_flow("https://example.com/device", "https://example.com/token", "client", opener=lambda url, data: responses.pop(0), show=lambda text: None, open_browser=False, sleep=lambda seconds: None)
    def test_refresh_mocked(self):
        result = refresh_token("https://example.com/token", "client", "refresh", opener=lambda url, data: {"access_token": "new"})
        self.assertEqual(result["access_token"], "new")

class ComponentTests(unittest.TestCase):
    def test_estimate_and_budget(self):
        self.assertGreater(estimate_tokens("hello world"), 0)
        self.assertIn("budget", str(budget_status(10, 100)).lower())
    def test_compress_local_fallback(self):
        messages = [{"role": "user", "content": "fact " + str(i)} for i in range(20)]
        compressed = compress_messages(messages, keep_recent=4)
        self.assertLess(len(compressed), len(messages))
    def test_checkpoint_undo_existing_and_new(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp); target = root / "a.txt"; target.write_text("old")
            store = CheckpointStore(root / "data")
            store.snapshot(str(target)); target.write_text("new"); store.undo_last()
            self.assertEqual(target.read_text(), "old")
            created = root / "b.txt"; store.snapshot(str(created)); created.write_text("x"); store.undo_last()
            self.assertFalse(created.exists())
    def test_approval_policies(self):
        self.assertTrue(needs_approval("ask", "read"))
        self.assertFalse(needs_approval("ask-write-run", "read"))
        self.assertFalse(needs_approval("trusted", "run"))
    def test_search_and_export(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "session.json").write_text(json.dumps({"messages": [{"role": "user", "content": "banana topic"}]}))
            index = SearchIndex(root); index.rebuild()
            self.assertIn("banana", format_results(index.search("banana"), "banana"))
            self.assertIn("banana", export_session({"messages": [{"role": "user", "content": "banana"}]}))
    def test_skill_validation_and_usage(self):
        good = "---\nname: demo\ndescription: Demo skill\nversion: 1.0.0\n---\n# Demo\nDo it.\n"
        self.assertTrue(validate_skill_text(good)["ok"] if isinstance(validate_skill_text(good), dict) else validate_skill_text(good))
        with tempfile.TemporaryDirectory() as tmp:
            usage = SkillUsage(Path(tmp)); usage.record("demo", True)
            self.assertIn("demo", usage.summary())
    def test_scheduler(self):
        self.assertTrue(valid_schedule("daily 09:00"))
        self.assertTrue(cron_matches("0 9 * * *", __import__("datetime").datetime(2026, 12, 14, 9, 0)))
        with tempfile.TemporaryDirectory() as tmp:
            scheduler = Scheduler(Path(tmp))
            scheduler.add("every 30m", "check mail")
            self.assertIn("check mail", scheduler.describe())
    def test_config_new_fields_round_trip(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / ".env"
            Config(provider="nous", fallback_model="m2", token_budget=500).save_env(str(path))
            text = path.read_text()
            self.assertIn("B3_PROVIDER=nous", text)
            self.assertIn("B3_TOKEN_BUDGET=500", text)
    def test_advanced_commands_registered(self):
        from b3_agent.advanced import ADVANCED_COMMANDS
        for name in ("/providers", "/connect", "/compress", "/undo", "/delegate", "/gateway", "/audit"):
            self.assertIn(name, ADVANCED_COMMANDS)
    def test_all_commands_include_advanced(self):
        from b3_agent.agent import all_commands
        self.assertIn("/providers", {name for name, _ in all_commands()})
    def test_cli_subcommand_doctor(self):
        from b3_agent import cli
        with mock.patch("builtins.print") as printed:
            self.assertEqual(cli._subcommand(["doctor"]), 0)
            self.assertTrue(printed.called)
    def test_gateway_status_no_token_leak(self):
        from b3_agent.gateway import gateway_status
        with mock.patch.dict(os.environ, {"B3_TELEGRAM_TOKEN": "secret-token"}):
            self.assertNotIn("secret-token", gateway_status())

if __name__ == "__main__":
    unittest.main()
