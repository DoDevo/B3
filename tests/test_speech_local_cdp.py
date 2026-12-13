"""Tests for speech_local and browser_cdp (mocked subprocess/transport)."""

import base64
import json
import socket
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import URLError

from b3_agent import browser_cdp, speech_local


class LocalSpeechTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.whisper_model = self.dir / "ggml-tiny.bin"
        self.whisper_model.write_bytes(b"model")
        self.piper_model = self.dir / "voice.onnx"
        self.piper_model.write_bytes(b"voice")
        self.cfg = speech_local.LocalSpeechConfig(
            whisper_cmd="whisper-cli", whisper_model=str(self.whisper_model),
            piper_cmd="piper", piper_model=str(self.piper_model),
            ffmpeg_cmd="ffmpeg", audio_dir=str(self.dir))

    def _audio(self, name="memo.wav", data=b"audio"):
        path = self.dir / name
        path.write_bytes(data)
        return path

    def test_convert_to_voice_note(self):
        source = self._audio("memo.mp3")
        seen = {}

        def fake_run(command, **kwargs):
            seen["command"] = command
            Path(command[-1]).write_bytes(b"opus-bytes")
            return subprocess.CompletedProcess(command, 0, "", "")

        with patch.object(speech_local.subprocess, "run", fake_run):
            result = speech_local.to_voice_note(source, config=self.cfg)
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["format"], "opus")
        self.assertIn("libopus", seen["command"])
        self.assertIn("48000", seen["command"])

    def test_convert_unavailable_without_ffmpeg_and_noop_same_format(self):
        cfg = speech_local.LocalSpeechConfig(ffmpeg_cmd="", audio_dir=str(self.dir))
        source = self._audio("memo.mp3")
        result = speech_local.convert_audio(source, fmt="opus", config=cfg)
        self.assertTrue(result["unavailable"])
        wav = self._audio("same.wav")
        noop = speech_local.convert_audio(wav, out_path=wav, fmt="wav", config=cfg)
        self.assertTrue(noop["ok"])
        self.assertFalse(noop["converted"])

    def test_transcribe_local_whisper_cpp(self):
        source = self._audio("memo.wav")
        seen = {}

        def fake_run(command, **kwargs):
            seen["command"] = command
            prefix = command[command.index("-of") + 1]
            Path(prefix + ".txt").write_text(" hello local world \n")
            return subprocess.CompletedProcess(command, 0, "", "")

        with patch.object(speech_local.subprocess, "run", fake_run):
            result = speech_local.transcribe_local(source, config=self.cfg,
                                                   language="en")
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["text"], "hello local world")
        self.assertEqual(result["engine"], "whisper.cpp")
        self.assertIn("--no-timestamps", seen["command"])
        self.assertIn("en", seen["command"])

    def test_transcribe_local_converts_non_wav_first(self):
        source = self._audio("memo.ogg")
        commands = []

        def fake_run(command, **kwargs):
            commands.append(command)
            if command[0] == "ffmpeg":
                Path(command[-1]).write_bytes(b"wav")
                self.assertIn("16000", command)
            else:
                prefix = command[command.index("-of") + 1]
                Path(prefix + ".txt").write_text("converted")
            return subprocess.CompletedProcess(command, 0, "", "")

        with patch.object(speech_local.subprocess, "run", fake_run):
            result = speech_local.transcribe_local(source, config=self.cfg)
        self.assertTrue(result["ok"], result)
        self.assertEqual([c[0] for c in commands], ["ffmpeg", "whisper-cli"])

    def test_local_engines_unavailable(self):
        source = self._audio()
        cfg = speech_local.LocalSpeechConfig(audio_dir=str(self.dir))
        self.assertTrue(speech_local.transcribe_local(source, config=cfg)["unavailable"])
        self.assertTrue(speech_local.synthesize_local("hi", config=cfg)["unavailable"])
        cfg.whisper_cmd = "whisper-cli"  # binary without a model is still unusable
        self.assertTrue(speech_local.transcribe_local(source, config=cfg)["unavailable"])

    def test_synthesize_local_piper_and_convert(self):
        commands = []
        seen = {}

        def fake_run(command, **kwargs):
            commands.append(command)
            if command[0] == "piper":
                seen["stdin"] = kwargs.get("input")
                out = command[command.index("--output_file") + 1]
                Path(out).write_bytes(b"wav-bytes")
            else:
                Path(command[-1]).write_bytes(b"opus-bytes")
            return subprocess.CompletedProcess(command, 0, "", "")

        out = self.dir / "reply.opus"
        with patch.object(speech_local.subprocess, "run", fake_run):
            result = speech_local.synthesize_local("**Hello** there", out_path=out,
                                                   config=self.cfg)
        self.assertTrue(result["ok"], result)
        self.assertEqual(seen["stdin"], "Hello there")
        self.assertEqual(result["format"], "opus")
        self.assertEqual([c[0] for c in commands], ["piper", "ffmpeg"])

    def test_wake_phrase_matching(self):
        match = speech_local.match_wake_phrase("Hey B3, what time is it?")
        self.assertTrue(match["matched"])
        self.assertEqual(match["command"], "what time is it")
        bare = speech_local.match_wake_phrase("hey b3")
        self.assertTrue(bare["matched"])
        self.assertEqual(bare["command"], "")
        self.assertFalse(speech_local.match_wake_phrase("hello there")["matched"])

    def test_detect_wake_word_command_and_transcript(self):
        clip = self._audio("clip.wav")
        cfg = speech_local.LocalSpeechConfig(wake_cmd="wake {file}",
                                             audio_dir=str(self.dir))

        def fake_run(command, **kwargs):
            return subprocess.CompletedProcess(
                command, 0, json.dumps({"detected": True, "score": 0.9}), "")

        with patch.object(speech_local.subprocess, "run", fake_run):
            result = speech_local.detect_wake_word(clip, config=cfg)
        self.assertTrue(result["matched"])
        self.assertEqual(result["score"], 0.9)
        heard = speech_local.detect_wake_word(
            clip, config=self.cfg,
            transcribe_fn=lambda p: {"ok": True, "text": "hey b3 play music"})
        self.assertTrue(heard["matched"])
        self.assertEqual(heard["command"], "play music")

    def test_voice_loop_wake_command_and_stop(self):
        clips = ["a.wav", "b.wav", "c.wav", "d.wav"]
        transcripts = {"a.wav": "random chatter", "b.wav": "hey b3",
                       "c.wav": "what time is it", "d.wav": "hey b3 stop"}
        spoken = []
        loop = speech_local.VoiceLoop(
            respond_fn=lambda command: f"answer: {command}",
            record_fn=lambda: clips.pop(0) if clips else None,
            transcribe_fn=lambda p: {"ok": True, "text": transcripts[p]},
            speak_fn=lambda text: spoken.append(text) or {"ok": True, "path": "r.wav"},
            config=self.cfg)
        result = loop.run(max_turns=10)
        self.assertTrue(result["ok"], result)
        self.assertTrue(result["stopped"])
        self.assertEqual(len(loop.turns), 1)
        self.assertEqual(loop.turns[0]["command"], "what time is it")
        self.assertEqual(spoken, ["answer: what time is it"])

    def test_stream_reply_sentences(self):
        spoken = []
        events = list(speech_local.stream_reply_sentences(
            ["Hello wor", "ld. How are", " you? Fine"],
            lambda s: spoken.append(s) or {"ok": True}))
        self.assertEqual(spoken, ["Hello world.", "How are you?", "Fine"])
        self.assertEqual(len(events), 3)

    def test_status(self):
        status = speech_local.local_speech_status(config=self.cfg)
        self.assertTrue(status["whisper_model_configured"])
        self.assertTrue(status["piper_model_configured"])
        self.assertEqual(status["ffmpeg_cmd"], "ffmpeg")


class FakeConnection:
    def __init__(self, handler):
        self.handler = handler
        self.sent = []
        self._replies = []

    def send_text(self, text):
        message = json.loads(text)
        self.sent.append(message)
        result = self.handler(message)
        if isinstance(result, list):
            self._replies.extend(result)
        else:
            self._replies.append({"id": message["id"], "result": result})

    def recv_text(self):
        return json.dumps(self._replies.pop(0))

    def close(self):
        pass


class FakeHTTPResponse:
    def __init__(self, body):
        self._body = body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def read(self):
        return self._body


class CDPTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.cfg = browser_cdp.CDPConfig(output_dir=str(self.dir))

    def _session(self, handler):
        connection = FakeConnection(handler)
        client = browser_cdp.CDPClient(connection=connection)
        session = browser_cdp.BrowserSession(client, "sess-1", "tab-1",
                                             config=self.cfg)
        return session, connection

    def test_websocket_frame_roundtrip_and_fragmentation(self):
        left, right = socket.socketpair()
        self.addCleanup(left.close)
        self.addCleanup(right.close)
        connection = browser_cdp.WebSocketConnection(left)
        right.sendall(bytes([0x01, 3]) + b"hel" + bytes([0x80, 2]) + b"lo")
        self.assertEqual(connection.recv_text(), "hello")
        connection.send_text("ping-payload")
        frame = right.recv(4096)
        self.assertEqual(frame[0], 0x81)
        self.assertTrue(frame[1] & 0x80)  # client frames are masked
        mask, masked = frame[2:6], frame[6:]
        payload = bytes(b ^ mask[i % 4] for i, b in enumerate(masked))
        self.assertEqual(payload, b"ping-payload")
        self.assertEqual(browser_cdp.encode_frame(b"x" * 200)[1] & 0x7F, 126)
        self.assertEqual(browser_cdp.encode_frame(b"x" * 70000)[1] & 0x7F, 127)

    def test_websocket_ping_gets_pong(self):
        left, right = socket.socketpair()
        self.addCleanup(left.close)
        self.addCleanup(right.close)
        connection = browser_cdp.WebSocketConnection(left)
        right.sendall(bytes([0x89, 1]) + b"x" + bytes([0x81, 2]) + b"hi")
        self.assertEqual(connection.recv_text(), "hi")
        self.assertEqual(right.recv(64)[0], 0x8A)

    def test_list_tabs_and_status_unavailable(self):
        tabs = [{"id": "1", "type": "page", "title": "Example",
                 "url": "https://example.com", "webSocketDebuggerUrl": "ws://x"},
                {"id": "2", "type": "worker", "title": "", "url": ""}]
        with patch.object(browser_cdp, "urlopen",
                          lambda req, timeout=None: FakeHTTPResponse(
                              json.dumps(tabs).encode())):
            result = browser_cdp.list_tabs(config=self.cfg)
        self.assertTrue(result["ok"])
        self.assertEqual(len(result["pages"]), 1)
        with patch.object(browser_cdp, "urlopen",
                          side_effect=URLError("refused")):
            status = browser_cdp.cdp_status(config=self.cfg)
        self.assertTrue(status["unavailable"])

    def test_new_tab_needs_approval(self):
        result = browser_cdp.new_tab("https://example.com", config=self.cfg)
        self.assertTrue(result.get("needs_approval"))

    def test_snapshot_is_read_only(self):
        def handler(message):
            self.assertEqual(message["method"], "Runtime.evaluate")
            self.assertEqual(message["sessionId"], "sess-1")
            return {"result": {"value": {
                "url": "https://example.com", "title": "Example",
                "text": "Hello", "elements": [{"tag": "a", "text": "Next",
                "href": "https://example.com/next", "selector": "#next"}]}}}

        session, _ = self._session(handler)
        result = session.snapshot()
        self.assertTrue(result["ok"], result)
        self.assertEqual(result["title"], "Example")
        self.assertEqual(result["elements"][0]["selector"], "#next")

    def test_navigate_click_type_approval_and_success(self):
        methods = []

        def handler(message):
            methods.append(message["method"])
            if message["method"] == "Runtime.evaluate":
                return {"result": {"value": True}}
            return {"frameId": "f1"}

        session, _ = self._session(handler)
        self.assertTrue(session.navigate("https://example.com").get("needs_approval"))
        self.assertTrue(session.click("#go").get("needs_approval"))
        approve = lambda *a: True
        self.assertTrue(session.navigate("https://example.com", approve=approve)["ok"])
        self.assertTrue(session.click("#go", approve=approve)["ok"])
        typed = session.type_text("#q", "hello", approve=approve)
        self.assertTrue(typed["ok"], typed)
        self.assertIn("Input.insertText", methods)

    def test_cookies_approval_and_screenshot(self):
        def handler(message):
            if message["method"] == "Network.getCookies":
                return {"cookies": [{"name": "sid", "value": "secret"}]}
            return {"data": base64.b64encode(b"png-bytes").decode()}

        session, _ = self._session(handler)
        self.assertTrue(session.cookies().get("needs_approval"))
        approve = lambda *a: True
        cookies = session.cookies(approve=approve)
        self.assertEqual(cookies["cookies"][0]["name"], "sid")
        shot = session.screenshot(approve=approve)
        self.assertTrue(shot["ok"], shot)
        self.assertEqual(Path(shot["path"]).read_bytes(), b"png-bytes")

    def test_events_collected_and_errors_raised(self):
        def handler(message):
            return [{"method": "Page.loadEventFired", "params": {}},
                    {"id": message["id"], "result": {"frameId": "f"}}]

        client = browser_cdp.CDPClient(connection=FakeConnection(handler))
        self.assertEqual(client.call("Page.navigate", {"url": "https://x"}),
                         {"frameId": "f"})
        self.assertEqual(client.events[0]["method"], "Page.loadEventFired")

        def failing(message):
            return [{"id": message["id"],
                     "error": {"code": -32000, "message": "boom"}}]

        client = browser_cdp.CDPClient(connection=FakeConnection(failing))
        with self.assertRaises(browser_cdp.CDPError):
            client.call("Page.navigate")


if __name__ == "__main__":
    unittest.main()
