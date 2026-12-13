# Voice, speech, and the browser tool

B3 speech (`b3_agent/speech.py`) and browser automation
(`b3_agent/browser_tool.py`) are stdlib-only and bundle nothing: no speech
model, no audio library, and no browser engine. Speech talks to configured
OpenAI-compatible HTTP endpoints; real-browser work is delegated to an
external tool the user already has. Anything unconfigured returns
`{"ok": False, "unavailable": True, "error": ...}` instead of raising, so
the agent can say what is missing and carry on in text.

## Speech configuration

| Variable | Meaning | Default |
| --- | --- | --- |
| `B3_TTS_BASE_URL` | TTS endpoint base (falls back to `B3_BASE_URL`) | unset |
| `B3_STT_BASE_URL` | STT endpoint base (falls back to `B3_BASE_URL`) | unset |
| `B3_TTS_API_KEY` / `B3_STT_API_KEY` | bearer keys (fall back to `B3_API_KEY`) | unset |
| `B3_TTS_MODEL` / `B3_TTS_VOICE` / `B3_TTS_FORMAT` | speech model, voice, format | `tts-1` / `alloy` / `mp3` |
| `B3_STT_MODEL` / `B3_STT_LANGUAGE` | transcription model, optional language | `whisper-1` / auto |
| `B3_AUDIO_DIR` | where generated voice memos are written | `~/.b3/audio` |
| `B3_AUDIO_PLAYER` | player command template with `{file}` | auto-detect ffplay/mpv/afplay/aplay |
| `B3_AUDIO_RECORDER` | recorder template with `{output}` and `{seconds}` | unset |
| `B3_SPEECH_TIMEOUT` | HTTP timeout in seconds | `60` |

A base URL may already include the path (`.../v1/audio/speech`); B3 only
appends `/audio/speech` or `/audio/transcriptions` when it is missing.
Pointing `B3_BASE_URL` at an OpenAI-compatible provider therefore enables
both directions with no extra setup, and TTS/STT can still be split onto
different providers (for example a local whisper server for STT).

## Speech API

```python
from b3_agent import speech

speech.speech_status()                 # what is configured?
speech.synthesize("Hello", out_path="hi.mp3")
memo = speech.make_voice_memo("Reply text")   # timestamped file + memo dict
heard = speech.transcribe("memo.ogg", language="en")
result = speech.process_voice_memo("memo.ogg", reply_text="Answer")
speech.play_audio(memo["path"])        # external player, if present
speech.record_audio(seconds=10)        # external recorder, if configured
```

Notes:

- Markdown, code fences, and URLs are stripped before synthesis, and long
  text is split on sentence boundaries (about 1200 characters per request)
  and concatenated into one memo file.
- Transcription validates the file first: known audio extension
  (mp3/wav/ogg/opus/m4a/webm/flac/aac), non-empty, at most 25 MB.
  `audio_info()` reports size/MIME and, for WAV, duration via stdlib `wave`.
- `process_voice_memo()` is the gateway pipeline: incoming memo in,
  transcript out, and optionally a spoken reply memo (`reply_memo` with
  `path`/`mime`/`format`/`bytes`) ready for a platform `sendVoice`-style
  call. If TTS is unavailable the transcript still returns, with
  `reply_error` explaining why there is no audio reply.

## Browser tool configuration

| Variable | Meaning |
| --- | --- |
| `B3_BROWSER_SCREENSHOT_CMD` | template with `{url}`, `{output}`, `{width}`, `{height}` |
| `B3_BROWSER_ACTION_CMD` | template with `{action}`, `{url}`, `{selector}`, `{text}` |
| `B3_BROWSER_TIMEOUT` / `B3_BROWSER_MAX_BYTES` | fetch limits (30 s / 2 MB) |
| `B3_BROWSER_ALLOW_PRIVATE` | `1` allows localhost/private URLs (blocked by default) |
| `B3_BROWSER_OUTPUT_DIR` | screenshot directory (default `~/.b3/browser`) |
| `B3_APPROVAL_POLICY` | `never`/`auto`/`allow`/`preapproved` pre-approves external-tool actions |

Read-only browsing needs no browser at all: `fetch_page()` / `render_text()`
use `urllib` + `html.parser`, return title, readable text (scripts/styles
removed), and resolved links, and refuse non-http(s) and private/local URLs
unless explicitly allowed. Screenshots and mutating actions
(click/type/submit/eval/upload/download) run only through the configured
external command and only after approval: pass an
`approve(action, url, detail)` callback, or pre-approve via the policy
above. Without approval the result is `needs_approval: True` and nothing
runs; without a configured command it is `unavailable: True`.

```python
from b3_agent import browser_tool

page = browser_tool.render_text("https://example.com")
shot = browser_tool.screenshot("https://example.com", approve=ask_user)
browser_tool.browser_action("click", "https://example.com", selector="#go",
                            approve=ask_user)
```

## Integration notes (for the tools / cli / config / gateway lanes)

These modules intentionally do not edit `tools.py`, `agent.py`, `cli.py`,
`config.py`, or the gateway. To wire them in:

1. **Tools:** register `speech.TOOL_SPECS` (`speak`, `transcribe`,
   `speech_status`) and `browser_tool.TOOL_SPECS` (`browser_render`,
   `browser_screenshot`, `browser_action`), dispatching to the functions
   above and passing the live `Config` plus the approval callback.
2. **CLI:** suggested commands `/voice status`, `/speak <text>`,
   `/transcribe <file>`, `/browser <url>`, `/screenshot <url>`.
3. **Config:** optionally persist the `B3_TTS_*` / `B3_STT_*` /
   `B3_BROWSER_*` settings; both modules already read a `Config`-like
   object (`base_url`, `api_key`, `timeout`, `approval_policy`) as a
   fallback, so no config change is required to start.
4. **Gateway:** on an incoming voice/audio message, download the file and
   call `process_voice_memo(path)`; feed `transcript` to the agent; if the
   user prefers voice replies, call it again with `reply_text` (or
   `make_voice_memo`) and send `reply_memo["path"]` back as a voice note.
   Fall back to a text reply when `reply_unavailable` is set.
5. **Approval:** reuse the existing approval prompt as the `approve`
   callback so screenshots/clicks follow the same policy as shell tools.
   Note `approval_policy="always"` means always ask here, never
   pre-approved.

## Local speech engines and conversion (`b3_agent/speech_local.py`)

Offline speech drives binaries the user installs; nothing is bundled.

| Variable | Meaning |
| --- | --- |
| `B3_WHISPER_CMD` / `B3_WHISPER_MODEL` | whisper.cpp binary (auto-detect `whisper-cli`) and ggml model path |
| `B3_PIPER_CMD` / `B3_PIPER_MODEL` / `B3_PIPER_SPEAKER` | Piper binary, `.onnx` voice, optional speaker id |
| `B3_FFMPEG_CMD` | ffmpeg for conversion (auto-detect from PATH) |
| `B3_WAKE_WORD` | wake phrase(s), comma separated (default `hey b3`) |
| `B3_WAKE_CMD` | optional wake detector template with `{file}`, printing JSON or yes/no |

- `transcribe_local(path)` converts non-WAV input to 16 kHz mono WAV with
  ffmpeg, then runs whisper.cpp (`--output-txt --no-timestamps`).
- `synthesize_local(text, out_path)` pipes cleaned text to Piper; a
  non-WAV destination (e.g. `.opus`) is converted with ffmpeg afterwards.
- `convert_audio(path, fmt=...)` / `to_voice_note(path)` convert between
  mp3/opus/ogg/wav/m4a/flac/aac/webm with voice-note-friendly encoders;
  same-format conversion is a no-op. Missing ffmpeg/binary/model returns
  `unavailable: True` with the variable to set.
- Try local first and fall back to the cloud pipeline in `speech.py`
  (or the reverse) in the CLI/gateway wiring; both return the same dict
  shape.

## Wake word and streaming voice loop

`match_wake_phrase(transcript)` matches a wake phrase at the start of a
transcript and returns the command after it. `detect_wake_word(clip)`
uses `B3_WAKE_CMD` when configured (openWakeWord/Porcupine-style wrapper),
otherwise transcribes the clip locally and matches in text — clip-based
detection, not an always-listening engine.

`VoiceLoop` is the loop abstraction with injectable stages
(`record_fn`, `transcribe_fn`, `respond_fn`, `speak_fn`, `on_event`):
clips without the wake phrase are ignored, a bare wake phrase means
"listen for the command next", stop phrases end the loop, and every stage
emits an event (`listening`/`transcript`/`wake`/`reply`/`audio`).
`stream_reply_sentences(chunks, speak_fn)` speaks a streamed reply
sentence by sentence so playback can start before the model finishes;
that is sentence-level, not sample-level, streaming.

## CDP browser sessions (`b3_agent/browser_cdp.py`)

For a real, logged-in browser session, start Chromium yourself with
remote debugging and point B3 at it:

```bash
chromium --remote-debugging-port=9222 --user-data-dir=~/.b3/chrome
# B3_CDP_ENDPOINT=http://127.0.0.1:9222 (default)
```

The client is stdlib-only, including a minimal RFC 6455 WebSocket
implementation. `list_tabs()` / `cdp_status()` use the DevTools HTTP
endpoints; `connect()` attaches to a tab (flatten-mode session) and
`BrowserSession` offers `snapshot()` (URL/title/text/interactive elements
with selectors, read-only), plus approval-gated `navigate()`, `click()`,
`type_text()`, `press_key()`, `screenshot()`, `evaluate()`, and cookie
access (`cookies()` / `set_cookie()` / `delete_cookies()` — cookies are
secrets, so they need approval too). `new_tab()` / `close_tab()` are
also approval-gated; `activate_tab()` is not. Register
`speech_local.TOOL_SPECS` and `browser_cdp.TOOL_SPECS` alongside the
earlier specs, passing the same approval callback.

## Not covered yet

- Always-listening capture with VAD/barge-in and sample-level streaming
  audio; the loop above works on recorded clips and sentences.
- Bundled models/binaries or model downloading for whisper.cpp/Piper,
  and provider-specific speech APIs beyond OpenAI-compatible endpoints.
- CDP extras: auto-reconnect, request interception, file upload/download
  handling, multiple simultaneous sessions, and an accessibility-tree
  snapshot (the current snapshot is a DOM summary).
- Launching/supervising the Chromium process itself; the user (or the
  CLI lane) starts it with `--remote-debugging-port`.
