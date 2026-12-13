"""Tests for b3_agent.speech and b3_agent.browser_tool (mocked I/O)."""

import json
import subprocess
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from b3_agent import browser_tool, speech


class FakeResponse:
    def __init__(self, body, url="https://example.com/", content_type="text/html"):
        self._body = body
        self._url = url
        self.status = 200
        self.headers = {"Content-Type": content_type}

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self, size=-1):
        return self._body if size is None or size < 0 else self._body[:size]

    def geturl(self):
        return self._url


class SpeechTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.cfg = speech.SpeechConfig(
            tts_base_url="https://api.example/v1",
            stt_base_url="https://api.example/v1",
            tts_api_key="test-key", stt_api_key="test-key",
            audio_dir=str(self.dir))

    def test_unavailable_without_endpoint(self):
        cfg = speech.SpeechConfig(audio_dir=str(self.dir))
        memo = self.dir / "memo.ogg"
        memo.write_bytes(b"audio")
        spoken = speech.synthesize("hello", config=cfg)
        heard = speech.transcribe(memo, config=cfg)
        self.assertFalse(spoken["ok"])
        self.assertTrue(spoken["unavailable"])
        self.assertFalse(heard["ok"])
        self.assertTrue(heard["unavailable"])

    def test_synthesize_writes_file_and_cleans_markdown(self):
        seen = {}

        def fake_urlopen(request, timeout=None):
            seen["url"] = request.full_url
            seen["payload"] = json.loads(request.data.decode())
            seen["auth"] = request.get_header("Authorization")
            return FakeResponse(b"ID3-fake-audio")

        out = self.dir / "reply.mp3"
        with patch.object(speech, "urlopen", fake_urlopen):
            result = speech.synthesize("**Hello** [world](https://x.example)",
                                       out_path=out, config=self.cfg)
        self.assertTrue(result["ok"], result)
        self.assertEqual(out.read_bytes(), b"ID3-fake-audio")
        self.assertTrue(seen["url"].endswith("/v1/audio/speech"))
        self.assertEqual(seen["payload"]["input"], "Hello world")
        self.assertEqual(seen["payload"]["model"], "tts-1")
        self.assertEqual(seen["auth"], "Bearer test-key")

    def test_synthesize_chunks_long_text(self):
        self.cfg.chunk_chars = 25
        calls = []

        def fake_urlopen(request, timeout=None):
            calls.append(json.loads(request.data.decode())["input"])
            return FakeResponse(b"ab")

        with patch.object(speech, "urlopen", fake_urlopen):
            result = speech.make_voice_memo(
                "First sentence here. Second sentence follows. Third one ends it.",
                config=self.cfg)
        self.assertTrue(result["ok"], result)
        self.assertGreater(len(calls), 1)
        self.assertTrue(all(len(call) <= 25 for call in calls))
        self.assertEqual(result["memo"]["mime"], "audio/mpeg")
        self.assertTrue(Path(result["path"]).is_file())

    def test_transcribe_multipart(self):
        memo = self.dir / "memo.ogg"
        memo.write_bytes(b"fake-ogg-bytes")
        seen = {}

        def fake_urlopen(request, timeout=None):
            seen["url"] = request.full_url
            seen["body"] = request.data
            seen["type"] = request.get_header("Content-type")
            return FakeResponse(json.dumps(
                {"text": "hello b3", "language": "en", "duration": 1.5}).encode())

        with patch.object(speech, "urlopen", fake_urlopen):
            result = speech.transcribe(memo, config=self.cfg, language="en")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["text"], "hello b3")
        self.assertTrue(seen["url"].endswith("/audio/transcriptions"))
        self.assertIn(b'filename="memo.ogg"', seen["body"])
        self.assertIn(b"whisper-1", seen["body"])
        self.assertIn(b"fake-ogg-bytes", seen["body"])
        self.assertIn("multipart/form-data", seen["type"])

    def test_transcribe_rejects_missing_and_non_audio(self):
        self.assertFalse(speech.transcribe(self.dir / "nope.ogg", config=self.cfg)["ok"])
        note = self.dir / "note.txt"
        note.write_text("hi")
        self.assertFalse(speech.transcribe(note, config=self.cfg)["ok"])

    def test_voice_memo_pipeline_with_spoken_reply(self):
        memo = self.dir / "in.webm"
        memo.write_bytes(b"voice")

        def fake_urlopen(request, timeout=None):
            if request.full_url.endswith("/audio/transcriptions"):
                return FakeResponse(json.dumps({"text": "what time is it"}).encode())
            return FakeResponse(b"reply-audio")

        with patch.object(speech, "urlopen", fake_urlopen):
            result = speech.process_voice_memo(memo, reply_text="It is noon.",
                                               config=self.cfg)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["transcript"], "what time is it")
        self.assertTrue(Path(result["reply_memo"]["path"]).is_file())

    def test_clean_split_and_wav_info(self):
        self.assertEqual(speech.clean_text_for_speech("# Hi `there`"), "Hi there")
        chunks = speech.split_text("One two three. Four five six seven.", limit=16)
        self.assertTrue(all(len(chunk) <= 16 for chunk in chunks))
        wav_path = self.dir / "tone.wav"
        with wave.open(str(wav_path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(8000)
            handle.writeframes(b"\x00\x00" * 8000)
        info = speech.audio_info(wav_path)
        self.assertTrue(info["ok"])
        self.assertEqual(info["duration_seconds"], 1.0)
        self.assertEqual(info["mime"], "audio/wav")

    def test_play_and_record_graceful_unavailable(self):
        memo = self.dir / "memo.mp3"
        memo.write_bytes(b"x")
        with patch.object(speech.shutil, "which", return_value=None):
            played = speech.play_audio(memo, env={})
        self.assertTrue(played["unavailable"])
        recorded = speech.record_audio(env={}, config=self.cfg)
        self.assertTrue(recorded["unavailable"])

    def test_record_with_external_tool(self):
        def fake_run(command, **kwargs):
            Path(command[1]).write_bytes(b"recorded")
            return subprocess.CompletedProcess(command, 0, "", "")

        out = self.dir / "rec.wav"
        with patch.object(speech.subprocess, "run", fake_run):
            result = speech.record_audio(
                out, seconds=3, config=self.cfg,
                env={"B3_AUDIO_RECORDER": "rec {output} {seconds}"})
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["bytes"], len(b"recorded"))

    def test_status(self):
        status = speech.speech_status(config=self.cfg, env={})
        self.assertTrue(status["tts_configured"])
        self.assertTrue(status["stt_configured"])


class BrowserToolTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.cfg = browser_tool.BrowserConfig(output_dir=str(self.dir))

    def test_fetch_renders_text_title_and_links(self):
        html = (b"<html><head><title>Example Page</title><style>x{}</style></head>"
                b"<body><h1>Hello</h1><p>Some <b>text</b>.</p>"
                b"<script>secret()</script>"
                b'<a href="/next">Next page</a></body></html>')

        def fake_urlopen(request, timeout=None):
            return FakeResponse(html, url="https://example.com/")

        with patch.object(browser_tool, "urlopen", fake_urlopen):
            page = browser_tool.fetch_page("https://example.com/", config=self.cfg)
        self.assertTrue(page["ok"], page)
        self.assertEqual(page["title"], "Example Page")
        self.assertIn("Hello", page["text"])
        self.assertIn("Some text.", page["text"])
        self.assertNotIn("secret", page["text"])
        self.assertEqual(page["links"],
                         [{"url": "https://example.com/next", "text": "Next page"}])

    def test_private_and_non_http_urls_blocked(self):
        for url in ("http://127.0.0.1/admin", "http://localhost:8000/",
                    "file:///etc/passwd", "https://192.168.1.1/"):
            result = browser_tool.fetch_page(url, config=self.cfg)
            self.assertFalse(result["ok"], url)
        allowed = browser_tool.BrowserConfig(allow_private=True)
        self.assertIsNone(browser_tool.validate_url("http://localhost:8000/", allowed))

    def test_screenshot_unavailable_without_external_tool(self):
        result = browser_tool.screenshot("https://example.com/", config=self.cfg,
                                         approve=lambda *a: True)
        self.assertFalse(result["ok"])
        self.assertTrue(result["unavailable"])

    def test_screenshot_requires_approval(self):
        cfg = browser_tool.BrowserConfig(
            screenshot_cmd="shot {url} {output}", output_dir=str(self.dir))
        needs = browser_tool.screenshot("https://example.com/", config=cfg)
        self.assertTrue(needs.get("needs_approval"))
        denied = browser_tool.screenshot("https://example.com/", config=cfg,
                                         approve=lambda *a: False)
        self.assertFalse(denied["ok"])

    def test_screenshot_with_external_tool(self):
        cfg = browser_tool.BrowserConfig(
            screenshot_cmd="shot {url} {output} {width} {height}",
            output_dir=str(self.dir))

        def fake_run(command, **kwargs):
            Path(command[2]).write_bytes(b"png-bytes")
            return subprocess.CompletedProcess(command, 0, "done", "")

        with patch.object(browser_tool.subprocess, "run", fake_run):
            result = browser_tool.screenshot("https://example.com/", config=cfg,
                                             approve=lambda *a: True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["bytes"], len(b"png-bytes"))

    def test_mutating_action_approval_then_unavailable(self):
        cfg = browser_tool.BrowserConfig(approval_policy="always")
        needs = browser_tool.browser_action("click", "https://example.com/",
                                            config=cfg, selector="#go")
        self.assertTrue(needs.get("needs_approval"))
        approved = browser_tool.browser_action(
            "click", "https://example.com/", config=cfg, selector="#go",
            approve=lambda *a: True)
        self.assertTrue(approved["unavailable"])

    def test_mutating_action_with_external_tool(self):
        cfg = browser_tool.BrowserConfig(
            action_cmd="drive {action} {url} {selector} {text}")
        seen = {}

        def fake_run(command, **kwargs):
            seen["command"] = command
            return subprocess.CompletedProcess(command, 0, "clicked", "")

        with patch.object(browser_tool.subprocess, "run", fake_run):
            result = browser_tool.browser_action(
                "click", "https://example.com/", config=cfg, selector="#go",
                approve=lambda *a: True)
        self.assertTrue(result["ok"], result)
        self.assertEqual(seen["command"][:4],
                         ["drive", "click", "https://example.com/", "#go"])

    def test_read_only_action_needs_no_approval(self):
        def fake_urlopen(request, timeout=None):
            return FakeResponse(b"<title>T</title><p>Body</p>",
                                url="https://example.com/")

        with patch.object(browser_tool, "urlopen", fake_urlopen):
            result = browser_tool.browser_action("render", "https://example.com/",
                                                 config=self.cfg)
        self.assertTrue(result["ok"], result)
        self.assertIn("Body", result["text"])

    def test_status(self):
        status = browser_tool.browser_status(config=self.cfg)
        self.assertTrue(status["ok"])
        self.assertFalse(status["screenshot_configured"])


if __name__ == "__main__":
    unittest.main()
