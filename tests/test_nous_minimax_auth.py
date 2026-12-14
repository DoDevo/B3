"""Nous/MiniMax browser-authentication tests (no network, no credentials).

B3 modification by MD BIPLOB HOSSAIN.
"""

import os
import tempfile
import unittest

from b3_agent.auth import (AuthError, minimax_device_login,
                           nous_device_login, refresh_provider_token)
from b3_agent.config import Config
from b3_agent.connect import connect_provider


class FakeStore:
    def __init__(self):
        self.data = {}

    def get(self, provider):
        return self.data.get(provider)

    def set(self, provider, value):
        self.data[provider] = value

    def remove(self, provider):
        self.data.pop(provider, None)


class NousMiniMaxAuthTests(unittest.TestCase):
    def test_nous_without_b3_client_never_impersonates_hermes(self):
        with self.assertRaisesRegex(AuthError, "official B3 OAuth client"):
            nous_device_login(store=FakeStore(), environ={}, print_fn=lambda *_: None)
        with self.assertRaisesRegex(AuthError, "impersonate"):
            nous_device_login(store=FakeStore(),
                              environ={"B3_NOUS_CLIENT_ID": "hermes-cli"},
                              print_fn=lambda *_: None)

    def test_nous_device_login_approve_poll_store(self):
        calls, shown = [], []
        responses = [
            {"device_code": "dev", "user_code": "ABCD",
             "verification_uri_complete": "https://portal.example/approve?code=ABCD",
             "interval": 1, "expires_in": 60},
            {"error": "authorization_pending"},
            {"access_token": "tok", "refresh_token": "ref", "expires_in": 3600},
        ]

        def opener(url, data):
            calls.append((url, data))
            return responses.pop(0)

        store = FakeStore()
        entry = nous_device_login(
            store=store, environ={"B3_NOUS_CLIENT_ID": "b3-cli"}, opener=opener,
            print_fn=shown.append, open_browser=False, sleep=lambda *_: None)
        self.assertTrue(calls[0][0].endswith("/api/oauth/device/code"))
        self.assertEqual(calls[0][1], {"client_id": "b3-cli", "scope": "inference:invoke"})
        self.assertEqual(calls[1][1]["grant_type"], "device_code")
        self.assertTrue(any("approve?code=ABCD" in line for line in shown))
        self.assertEqual(entry["auth_method"], "oauth_device_code")
        self.assertEqual(store.data["nous"]["api_key"], "tok")

    def test_minimax_without_b3_client_and_shared_client_rejected(self):
        with self.assertRaisesRegex(AuthError, "official B3 OAuth client"):
            minimax_device_login(store=FakeStore(), environ={}, print_fn=lambda *_: None)
        with self.assertRaisesRegex(AuthError, "impersonate"):
            minimax_device_login(
                store=FakeStore(),
                environ={"B3_MINIMAX_CLIENT_ID": "78257093-7e40-4613-99e0-527b14b39113"},
                print_fn=lambda *_: None)

    def test_minimax_device_login_pkce_poll_store_region(self):
        calls = []
        responses = [
            {"user_code": "uc", "verification_uri": "https://minimax.example/approve",
             "interval": 2000, "expired_in": 300000},
            {"status": "pending"},
            {"access_token": "mtok", "refresh_token": "mref", "expires_in": 3600000},
        ]

        def opener(url, data):
            calls.append((url, data))
            return responses.pop(0)

        store = FakeStore()
        entry = minimax_device_login(
            store=store, environ={"B3_MINIMAX_CLIENT_ID": "b3-minimax"},
            opener=opener, print_fn=lambda *_: None, open_browser=False,
            sleep=lambda *_: None)
        self.assertEqual(calls[0][0], "https://api.minimax.io/oauth/code")
        self.assertEqual(calls[0][1]["code_challenge_method"], "S256")
        self.assertEqual(calls[0][1]["scope"], "group_id profile model.completion")
        self.assertEqual(calls[1][0], "https://api.minimax.io/oauth/token")
        self.assertTrue(calls[1][1]["code_verifier"])
        self.assertEqual(entry["region"], "global")
        self.assertEqual(entry["base_url"], "https://api.minimax.io/v1")
        self.assertEqual(store.data["minimax"]["api_key"], "mtok")

    def test_refresh_provider_token_keeps_region(self):
        store = FakeStore()
        store.data["minimax"] = {"api_key": "old", "refresh_token": "r",
                                 "region": "cn", "base_url": "https://api.minimaxi.com/v1",
                                 "auth_method": "oauth_device_code"}
        entry = refresh_provider_token(
            store, "minimax", environ={"B3_MINIMAX_CLIENT_ID": "b3-minimax"},
            opener=lambda url, data: {"access_token": "new", "expires_in": 3600})
        self.assertEqual(entry["api_key"], "new")
        self.assertEqual(entry["region"], "cn")

    def test_connect_nous_authentication_first_ping_verified(self):
        store = FakeStore()

        def login(store, environ, print_fn):
            entry = {"api_key": "tok", "base_url": "https://inference-api.nousresearch.com/v1"}
            store.set("nous", entry)
            return entry

        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                result = connect_provider(
                    Config(), "nous", store=store, environ={},
                    ping_fn=lambda cfg: (True, "ok"), auth_login_fn=login,
                    print_fn=lambda *_: None)
            finally:
                os.chdir(cwd)
        self.assertIn("browser authentication", result)
        self.assertIn("verified by ping", result)

    def test_connect_minimax_no_client_falls_back_honestly(self):
        shown = []
        with tempfile.TemporaryDirectory() as tmp:
            cwd = os.getcwd()
            os.chdir(tmp)
            try:
                result = connect_provider(
                    Config(), "minimax", store=FakeStore(), environ={},
                    getpass_fn=lambda prompt: "", ping_fn=lambda cfg: (True, "ok"),
                    print_fn=shown.append)
            finally:
                os.chdir(cwd)
        self.assertEqual(result, "Cancelled; nothing saved.")
        text = "\n".join(shown)
        self.assertIn("platform.minimax.io", text)
        self.assertIn("official B3 OAuth client", text)


if __name__ == "__main__":
    unittest.main()
