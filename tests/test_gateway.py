"""Gateway tests: mock HTTP only, never a real token or network."""

import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from b3_agent.gateway import (
    GatewayConfig,
    GatewayConfigError,
    GatewayError,
    GatewayMessage,
    GatewayRouter,
    TelegramGateway,
    gateway_status,
)

FAKE_TOKEN = "123456:fake-token-for-tests"


def env(**overrides):
    base = {
        "B3_GATEWAY": "1",
        "B3_TELEGRAM_TOKEN": FAKE_TOKEN,
        "B3_TELEGRAM_ALLOWLIST": "111, 222",
    }
    base.update(overrides)
    return base


def update(update_id, chat_id=111, user_id=7, text="hello", chat_type="private"):
    return {
        "update_id": update_id,
        "message": {
            "message_id": update_id * 10,
            "from": {"id": user_id, "username": "tester"},
            "chat": {"id": chat_id, "type": chat_type},
            "text": text,
        },
    }


class FakeHttp:
    """Queued responses; an exception instance is raised instead."""

    def __init__(self, responses):
        self.responses = list(responses)
        self.calls = []

    def post_json(self, url, payload, timeout):
        self.calls.append((url, payload))
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response

    def methods(self):
        return [url.rsplit("/", 1)[-1] for url, _ in self.calls]


class ConfigTests(unittest.TestCase):
    def test_off_by_default(self):
        config = GatewayConfig.from_env({})
        self.assertFalse(config.enabled)
        self.assertTrue(config.problems())
        with self.assertRaises(GatewayConfigError):
            config.require_ready()

    def test_env_names_and_aliases(self):
        config = GatewayConfig.from_env(env())
        self.assertTrue(config.enabled)
        self.assertEqual(config.allowed_chat_ids, frozenset({"111", "222"}))
        alias = GatewayConfig.from_env(
            {
                "B3_GATEWAY_ENABLED": "true",
                "B3_TELEGRAM_BOT_TOKEN": FAKE_TOKEN,
                "B3_TELEGRAM_ALLOWED_CHAT_IDS": "333",
            }
        )
        self.assertTrue(alias.enabled)
        self.assertEqual(alias.allowed_chat_ids, frozenset({"333"}))

    def test_token_never_shown(self):
        config = GatewayConfig.from_env(env())
        self.assertNotIn(FAKE_TOKEN, repr(config))
        self.assertNotIn(FAKE_TOKEN, gateway_status(env()))
        self.assertIn("Ready: yes", gateway_status(env()))

    def test_allowlist_required_to_run(self):
        http = FakeHttp([])
        gateway = TelegramGateway(
            handler=lambda message: "hi",
            environ=env(B3_TELEGRAM_ALLOWLIST=""),
            http_client=http,
        )
        with self.assertRaises(GatewayConfigError):
            gateway.run_polling(max_polls=1)
        self.assertEqual(http.calls, [])

    def test_user_allowlist_is_extra_check(self):
        config = GatewayConfig.from_env(env(B3_TELEGRAM_ALLOWED_USER_IDS="7"))
        self.assertTrue(config.is_authorized(111, 7))
        self.assertFalse(config.is_authorized(111, 8))
        self.assertFalse(config.is_authorized(999, 7))


class RouterTests(unittest.TestCase):
    def router(self, handler, **kwargs):
        return GatewayRouter(GatewayConfig.from_env(env()), handler=handler, **kwargs)

    def message(self, text="hello", chat_id="111", user_id="7", chat_type="private"):
        return GatewayMessage(
            platform="telegram",
            chat_id=chat_id,
            user_id=user_id,
            text=text,
            chat_type=chat_type,
        )

    def test_unauthorized_chat_ignored_silently(self):
        seen = []
        router = self.router(lambda message: seen.append(message) or "hi")
        self.assertIsNone(router.dispatch(self.message(chat_id="999")))
        self.assertEqual(seen, [])

    def test_authorized_message_routed_with_session(self):
        seen = []
        router = self.router(lambda message: seen.append(message) or "reply")
        reply = router.dispatch(self.message())
        self.assertEqual(reply.text, "reply")
        self.assertEqual(seen[0].session_key, "telegram:111")

    def test_group_senders_get_separate_sessions(self):
        keys = []
        router = self.router(lambda message: keys.append(message.session_key) or "ok")
        router.dispatch(self.message(user_id="7", chat_type="group"))
        router.dispatch(self.message(user_id="8", chat_type="group"))
        self.assertEqual(keys, ["telegram:111:7", "telegram:111:8"])

    def test_new_resets_session_and_notifies(self):
        keys = []
        resets = []

        class Handler:
            def __call__(self, message):
                keys.append(message.session_key)
                return "ok"

            def reset_session(self, session_key):
                resets.append(session_key)

        router = self.router(Handler())
        router.dispatch(self.message())
        reply = router.dispatch(self.message(text="/new"))
        router.dispatch(self.message())
        self.assertIn("fresh", reply.text)
        self.assertEqual(keys, ["telegram:111", "telegram:111#1"])
        self.assertEqual(resets, ["telegram:111"])

    def test_gateway_commands_and_passthrough(self):
        seen = []
        router = self.router(lambda message: seen.append(message.text) or "from b3")
        self.assertIn("listening", router.dispatch(self.message(text="/start")).text)
        self.assertIn("Telegram gateway", router.dispatch(self.message(text="/gateway status")).text)
        self.assertEqual(router.dispatch(self.message(text="/memory")).text, "from b3")
        self.assertEqual(seen, ["/memory"])  # Other B3 commands pass through.

    def test_handler_error_is_generic(self):
        def boom(message):
            raise RuntimeError("secret detail")

        reply = self.router(boom).dispatch(self.message())
        self.assertNotIn("secret detail", reply.text)
        self.assertIn("error", reply.text)

    def test_hooks_observe_but_cannot_break(self):
        events = []
        router = self.router(
            lambda message: "ok",
            on_message=lambda message, session: events.append("in"),
            on_reply=lambda message, reply, session: (_ for _ in ()).throw(ValueError()),
        )
        self.assertEqual(router.dispatch(self.message()).text, "ok")
        self.assertEqual(events, ["in"])

    def test_agent_callback_gets_source_and_session(self):
        calls = []

        class Agent:
            def handle(self, text, source=None, session_key=None):
                calls.append((text, source, session_key))
                return "agent reply"

        router = GatewayRouter(GatewayConfig.from_env(env()), agent=Agent())
        self.assertEqual(router.dispatch(self.message()).text, "agent reply")
        self.assertEqual(calls, [("hello", "telegram", "telegram:111")])

    def test_plain_agent_handle_still_works(self):
        class Agent:
            def handle(self, text):
                return "plain: " + text

        router = GatewayRouter(GatewayConfig.from_env(env()), agent=Agent())
        self.assertEqual(router.dispatch(self.message()).text, "plain: hello")


class TelegramAdapterTests(unittest.TestCase):
    def gateway(self, http, handler=None):
        return TelegramGateway(
            handler=handler or (lambda message: "echo: " + message.text),
            environ=env(),
            http_client=http,
        )

    def test_parse_update_skips_non_messages(self):
        self.assertIsNone(TelegramGateway.parse_update({"edited_message": {}}))
        bot = update(1)
        bot["message"]["from"]["is_bot"] = True
        self.assertIsNone(TelegramGateway.parse_update(bot))
        self.assertIsNone(TelegramGateway.parse_update(update(2, text="  ")))
        parsed = TelegramGateway.parse_update(update(3, text="/help@b3bot please"))
        self.assertEqual(parsed.command, ("help", "please"))

    def test_poll_once_routes_and_acknowledges(self):
        http = FakeHttp(
            [
                {
                    "ok": True,
                    "result": [update(5), update(6, chat_id=999), {"update_id": 7, "edited_message": {}}],
                },
                {"ok": True, "result": {}},
            ]
        )
        gateway = self.gateway(http)
        self.assertEqual(gateway.poll_once(), 3)
        self.assertEqual(gateway.offset, 8)
        self.assertEqual(http.methods(), ["getUpdates", "sendMessage"])
        sent = http.calls[1][1]
        self.assertEqual(sent["chat_id"], "111")
        self.assertEqual(sent["text"], "echo: hello")

    def test_send_chunks_long_text(self):
        http = FakeHttp([{"ok": True, "result": {}}] * 3)
        gateway = self.gateway(http)
        self.assertEqual(gateway.send("111", "x" * 9000), 3)
        for _, payload in http.calls:
            self.assertLessEqual(len(payload["text"]), 4096)

    def test_api_error_hides_token(self):
        http = FakeHttp([{"ok": False, "description": "chat not found"}])
        gateway = self.gateway(http)
        with self.assertRaises(GatewayError) as caught:
            gateway.send("111", "hi")
        self.assertIn("chat not found", str(caught.exception))
        self.assertNotIn(FAKE_TOKEN, str(caught.exception))

    def test_polling_backs_off_after_error(self):
        http = FakeHttp([GatewayError("offline"), {"ok": True, "result": []}])
        gateway = self.gateway(http)
        sleeps = []
        self.assertEqual(gateway.run_polling(max_polls=2, sleep=sleeps.append), 2)
        self.assertEqual(sleeps, [1.0])


if __name__ == "__main__":
    unittest.main()


class Lane4GatewayTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self._tmp = tempfile.TemporaryDirectory()
        self._old = os.environ.get('B3_HOME')
        os.environ['B3_HOME'] = self._tmp.name
    def tearDown(self):
        if self._old is None:
            os.environ.pop('B3_HOME', None)
        else:
            os.environ['B3_HOME'] = self._old
        self._tmp.cleanup()
    def test_pairing_flow_and_reuse(self):
        from b3_agent.gateway import PairingStore
        store = PairingStore()
        code = store.request('telegram', 42, 42)
        self.assertEqual(len(code), 8)
        self.assertEqual(store.request('telegram', 42, 42), code)
        self.assertFalse(store.is_approved('telegram', 42))
        self.assertIsNotNone(store.approve(code.lower()))
        self.assertTrue(store.is_approved('telegram', 42))
        store.revoke('telegram', 42)
        self.assertFalse(store.is_approved('telegram', 42))
    def test_silence_home_platforms_webhook(self):
        import hashlib, hmac
        from b3_agent.gateway import (PLATFORMS, home_channel, is_silent,
            normalize_webhook, set_home_channel, verify_webhook_signature)
        self.assertTrue(is_silent('[SILENT]'))
        self.assertTrue(is_silent('NO_REPLY\nextra'))
        self.assertFalse(is_silent('hello'))
        set_home_channel('telegram', 99)
        self.assertEqual(home_channel('telegram')['chat_id'], '99')
        self.assertIn('discord', PLATFORMS)
        self.assertEqual(normalize_webhook({'content': 'hi', 'channel_id': 5})['text'], 'hi')
        sig = hmac.new(b's', b'body', hashlib.sha256).hexdigest()
        self.assertTrue(verify_webhook_signature(b'body', 'sha256=' + sig, 's'))
        self.assertFalse(verify_webhook_signature(b'body', sig, ''))
