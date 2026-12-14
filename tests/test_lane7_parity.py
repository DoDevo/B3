"""Lane 7 Hermes-parity tests: tools/web/voice/browser/delegate/eval/batch/usage."""
import os

def test_file_tools_roundtrip(tmp_path):
    from b3_agent import tools
    target = tmp_path / "sub" / "a.txt"
    assert "Wrote" in tools.write_file(str(target), "alpha\nbeta\nalpha\n")
    assert "2|beta" in tools.read_file(str(target), offset=2, limit=1)
    assert "matches 2" in tools.patch(str(target), "alpha", "gamma")
    assert "Patched" in tools.patch(str(target), "beta", "delta")
    assert "delta" in tools.search_files("delta", path=str(tmp_path))
    assert "a.txt" in tools.search_files("*.txt", path=str(tmp_path), target="files")
    assert {s["name"] for s in tools.FILE_TOOL_SCHEMAS} == {"read_file", "write_file", "patch", "search_files", "terminal", "list_directory", "file_info", "hash_file", "calculate"}
    assert "hello" in tools.dispatch_file_tool("terminal", {"command": "echo hello"})

def test_web_aliases_and_x_search_unavailable(monkeypatch):
    from b3_agent import webtools
    monkeypatch.delenv("XAI_API_KEY", raising=False)
    monkeypatch.delenv("B3_X_API_KEY", raising=False)
    assert callable(webtools.vision_analyze)
    assert callable(webtools.video_analyze)
    assert webtools.x_search("b3")["unavailable"] is True

def test_voice_loop_injected():
    from b3_agent import speech
    heard = iter(["hello", "stop"])
    spoken = []
    result = speech.voice_loop(lambda text: "reply:" + text, listen_fn=lambda: next(heard), speak_fn=lambda text: spoken.append(text))
    assert result["ok"] is True
    assert spoken == ["reply:hello"]
    assert result["turns"][-1]["stopped"] is True
    assert speech.text_to_speech is speech.synthesize
    assert speech.speech_to_text is speech.transcribe

def test_speech_local_aliases():
    from b3_agent import speech_local
    assert speech_local.text_to_speech_local is speech_local.synthesize_local
    assert speech_local.speech_to_text_local is speech_local.transcribe_local
    caps = speech_local.local_voice_capabilities()
    assert set(caps) >= {"tts", "stt", "wake_word", "status"}

def test_browser_snapshot_and_dispatch():
    from b3_agent import browser_tool
    html = '<html><body><p>Hi</p><img src="/a.png"></body></html>'
    snap = browser_tool.browser_snapshot(url="https://example.com/", html=html)
    assert snap["ok"] is True
    assert snap["images"] == ["https://example.com/a.png"]
    assert browser_tool.browser_dispatch("browser_console")["unavailable"] is True
    assert "browser_snapshot" in browser_tool.HERMES_BROWSER_ACTIONS

def test_cdp_methods_exist():
    from b3_agent.browser_cdp import BrowserSession
    for name in ("scroll", "back", "forward", "reload", "get_images", "wait_for", "select_option", "hover"):
        assert callable(getattr(BrowserSession, name)), name

def test_delegate_task_parallel(monkeypatch):
    from b3_agent import subagent
    monkeypatch.setattr(subagent, "delegate", lambda parent, task, max_steps=None: {"status": "completed", "result": task})
    out = subagent.delegate_task(object(), tasks=[{"goal": "one"}, {"goal": "two", "context": "ctx"}])
    assert out["count"] == 2
    assert out["results"][0]["summary"] == "one"
    assert "Context:" in out["results"][1]["summary"]

def test_evals_batch_monitoring():
    from b3_agent import batch, evals, monitoring
    rows = [{"id": "a", "passed": False}, {"id": "a", "passed": True}, {"id": "b", "passed": True, "latency_ms": 5}]
    assert evals.pass_at_k(rows, k=2)["pass_at_k"] == 1.0
    assert evals.eval_summary(rows)["passed"] == 2
    assert batch.batch_progress(4, 1)["percent"] == 25.0
    assert batch.dry_run_batch([{"id": "x"}])["count"] == 1
    assert monitoring.budget_status({"cost_usd": 3.0}, 2.0)["over_budget"] is True
    assert "budget" in monitoring.usage_export({"cost_usd": 1.0}, 2.0)


import tempfile
import unittest
from pathlib import Path as _Path

class _MonkeyPatch:
    def __init__(self):
        self._undo = []
    def delenv(self, name, raising=True):
        self._undo.append(("env", name, os.environ.get(name)))
        os.environ.pop(name, None)
    def setattr(self, obj, name, value):
        self._undo.append(("attr", obj, name, getattr(obj, name)))
        setattr(obj, name, value)
    def undo(self):
        for item in reversed(self._undo):
            if item[0] == "env" and item[2] is None:
                os.environ.pop(item[1], None)
            elif item[0] == "env":
                os.environ[item[1]] = item[2]
            else:
                setattr(item[1], item[2], item[3])

class Lane7ParityTests(unittest.TestCase):
    def test_all(self):
                mp = _MonkeyPatch()
                try:
                    with tempfile.TemporaryDirectory() as tmp:
                        test_file_tools_roundtrip(_Path(tmp))
                    test_web_aliases_and_x_search_unavailable(mp)
                    test_voice_loop_injected()
                    test_speech_local_aliases()
                    test_browser_snapshot_and_dispatch()
                    test_cdp_methods_exist()
                    test_delegate_task_parallel(mp)
                    test_evals_batch_monitoring()
                finally:
                    mp.undo()
