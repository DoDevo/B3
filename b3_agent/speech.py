"""Speech and voice-memo pipeline for B3 (stdlib only).

Text-to-speech and speech-to-text talk to configured OpenAI-compatible
HTTP endpoints (``/audio/speech`` and ``/audio/transcriptions``).  Nothing
is bundled: no model, no audio library, no provider SDK.  When an endpoint
or a local player/recorder is not configured, every entry point returns a
graceful ``{"ok": False, "unavailable": True, ...}`` dict instead of
raising, matching the result style used by :mod:`b3_agent.webtools`.

Configuration comes from the environment (optionally seeded from a B3
``Config``-like object passed in by the caller):

- ``B3_TTS_BASE_URL`` / ``B3_STT_BASE_URL`` (fall back to ``B3_BASE_URL``)
- ``B3_TTS_API_KEY`` / ``B3_STT_API_KEY`` (fall back to ``B3_API_KEY``)
- ``B3_TTS_MODEL`` (default ``tts-1``), ``B3_TTS_VOICE`` (``alloy``),
  ``B3_TTS_FORMAT`` (``mp3``), ``B3_STT_MODEL`` (``whisper-1``),
  ``B3_STT_LANGUAGE`` (optional ISO code)
- ``B3_AUDIO_DIR`` (default ``~/.b3/audio``) for generated voice memos
- ``B3_AUDIO_PLAYER`` / ``B3_AUDIO_RECORDER`` external command templates
  using ``{file}`` / ``{output}`` and ``{seconds}`` placeholders
"""

from __future__ import annotations

import json
import mimetypes
import os
import re
import shlex
import shutil
import subprocess
import time
import uuid
import wave
from dataclasses import dataclass
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

AUDIO_MIME = {
    ".mp3": "audio/mpeg",
    ".wav": "audio/wav",
    ".ogg": "audio/ogg",
    ".oga": "audio/ogg",
    ".opus": "audio/opus",
    ".m4a": "audio/mp4",
    ".mp4": "audio/mp4",
    ".webm": "audio/webm",
    ".flac": "audio/flac",
    ".aac": "audio/aac",
}
TTS_FORMATS = ("mp3", "opus", "aac", "flac", "wav", "pcm")
DEFAULT_CHUNK_CHARS = 1200
DEFAULT_MAX_AUDIO_BYTES = 25 * 1024 * 1024
_PLAYERS = ("ffplay", "mpv", "afplay", "aplay", "paplay", "play")


def _ok(**fields):
    return {"ok": True, **fields}


def _err(message, unavailable=False, **fields):
    return {"ok": False, "error": message, "unavailable": unavailable, **fields}


@dataclass
class SpeechConfig:
    tts_base_url: str = ""
    stt_base_url: str = ""
    tts_api_key: str = ""
    stt_api_key: str = ""
    tts_model: str = "tts-1"
    tts_voice: str = "alloy"
    tts_format: str = "mp3"
    stt_model: str = "whisper-1"
    stt_language: str = ""
    audio_dir: str = ""
    timeout: float = 60.0
    chunk_chars: int = DEFAULT_CHUNK_CHARS
    max_audio_bytes: int = DEFAULT_MAX_AUDIO_BYTES

    @classmethod
    def from_env(cls, config=None, env=None):
        env = os.environ if env is None else env
        base = env.get("B3_BASE_URL") or getattr(config, "base_url", "") or ""
        key = env.get("B3_API_KEY") or getattr(config, "api_key", "") or ""
        timeout = env.get("B3_SPEECH_TIMEOUT") or getattr(config, "timeout", 60) or 60
        return cls(
            tts_base_url=(env.get("B3_TTS_BASE_URL") or base).rstrip("/"),
            stt_base_url=(env.get("B3_STT_BASE_URL") or base).rstrip("/"),
            tts_api_key=env.get("B3_TTS_API_KEY") or key,
            stt_api_key=env.get("B3_STT_API_KEY") or key,
            tts_model=env.get("B3_TTS_MODEL") or "tts-1",
            tts_voice=env.get("B3_TTS_VOICE") or "alloy",
            tts_format=(env.get("B3_TTS_FORMAT") or "mp3").lower(),
            stt_model=env.get("B3_STT_MODEL") or "whisper-1",
            stt_language=env.get("B3_STT_LANGUAGE") or "",
            audio_dir=env.get("B3_AUDIO_DIR") or str(Path.home() / ".b3" / "audio"),
            timeout=float(timeout),
        )

    @property
    def tts_configured(self):
        return bool(self.tts_base_url)

    @property
    def stt_configured(self):
        return bool(self.stt_base_url)


def _cfg(config):
    if isinstance(config, SpeechConfig):
        return config
    return SpeechConfig.from_env(config)


def _endpoint(base_url, path):
    base = base_url.rstrip("/")
    if base.endswith(path):
        return base
    return base + path


def guess_mime(path):
    suffix = Path(str(path)).suffix.lower()
    return AUDIO_MIME.get(suffix) or mimetypes.guess_type(str(path))[0] or "application/octet-stream"


def is_audio_file(path):
    return Path(str(path)).suffix.lower() in AUDIO_MIME


def audio_info(path):
    """Metadata for an audio file; WAV duration via stdlib ``wave``."""
    p = Path(str(path)).expanduser()
    if not p.is_file():
        return _err(f"audio file not found: {p}")
    info = {
        "path": str(p),
        "name": p.name,
        "format": p.suffix.lower().lstrip("."),
        "mime": guess_mime(p),
        "bytes": p.stat().st_size,
        "duration_seconds": None,
    }
    if info["format"] == "wav":
        try:
            with wave.open(str(p), "rb") as handle:
                rate = handle.getframerate()
                if rate:
                    info["duration_seconds"] = round(handle.getnframes() / rate, 3)
        except (wave.Error, EOFError, OSError):
            pass
    return _ok(**info)


def clean_text_for_speech(text):
    """Strip markdown/code/URLs so TTS does not read markup aloud."""
    text = str(text or "")
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = re.sub(r"!\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", text)
    text = re.sub(r"https?://\S+", " link ", text)
    text = re.sub(r"(?m)^\s{0,3}#{1,6}\s*", "", text)
    text = re.sub(r"[*_~>]+", "", text)
    return re.sub(r"\s+", " ", text).strip()


def split_text(text, limit=DEFAULT_CHUNK_CHARS):
    """Split text into <=limit chunks on sentence, then word, boundaries."""
    text = re.sub(r"\s+", " ", str(text or "")).strip()
    if not text:
        return []
    if len(text) <= limit:
        return [text]
    chunks, current = [], ""
    for sentence in re.split(r"(?<=[.!?])\s+", text):
        while len(sentence) > limit:
            cut = sentence.rfind(" ", 0, limit) or limit
            piece, sentence = sentence[:cut].strip(), sentence[cut:].strip()
            if current:
                chunks.append(current)
                current = ""
            if piece:
                chunks.append(piece)
        if not sentence:
            continue
        if current and len(current) + 1 + len(sentence) > limit:
            chunks.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        chunks.append(current)
    return chunks


def _headers(api_key, content_type=None):
    headers = {"User-Agent": "B3 speech"}
    if api_key:
        headers["Authorization"] = f"Bearer {api_key}"
    if content_type:
        headers["Content-Type"] = content_type
    return headers


def _http_error(exc):
    try:
        detail = exc.read().decode("utf-8", "replace")[:300]
    except Exception:
        detail = ""
    return _err(f"speech endpoint returned HTTP {exc.code}: {detail}".strip())


def _default_memo_path(cfg, fmt):
    stamp = time.strftime("%Y%m%d-%H%M%S")
    return Path(cfg.audio_dir).expanduser() / f"voice-{stamp}-{uuid.uuid4().hex[:8]}.{fmt}"


def synthesize(text, out_path=None, config=None, voice=None, fmt=None, clean=True):
    """Synthesize speech to an audio file via the configured TTS endpoint.

    Long text is chunked; chunks are concatenated (valid for mp3/opus and
    acceptable as a single memo file for the other streamed formats).
    """
    cfg = _cfg(config)
    spoken = clean_text_for_speech(text) if clean else str(text or "").strip()
    if not spoken:
        return _err("no text to synthesize")
    if not cfg.tts_configured:
        return _err(
            "text-to-speech is not configured; set B3_TTS_BASE_URL or B3_BASE_URL",
            unavailable=True,
        )
    fmt = (fmt or cfg.tts_format or "mp3").lower()
    if fmt not in TTS_FORMATS:
        return _err(f"unsupported TTS format: {fmt}")
    url = _endpoint(cfg.tts_base_url, "/audio/speech")
    audio = bytearray()
    chunks = split_text(spoken, cfg.chunk_chars)
    for chunk in chunks:
        payload = json.dumps({
            "model": cfg.tts_model,
            "voice": voice or cfg.tts_voice,
            "input": chunk,
            "response_format": fmt,
        }).encode("utf-8")
        request = Request(url, data=payload, method="POST",
                          headers=_headers(cfg.tts_api_key, "application/json"))
        try:
            with urlopen(request, timeout=cfg.timeout) as response:
                audio.extend(response.read())
        except HTTPError as exc:
            return _http_error(exc)
        except (URLError, TimeoutError, OSError) as exc:
            return _err(f"text-to-speech request failed: {exc}", unavailable=True)
    if not audio:
        return _err("text-to-speech endpoint returned no audio")
    dest = Path(out_path).expanduser() if out_path else _default_memo_path(cfg, fmt)
    if dest.suffix.lower() != f".{fmt}":
        dest = dest.with_suffix(f".{fmt}")
    try:
        dest.parent.mkdir(parents=True, exist_ok=True)
        tmp = dest.with_suffix(dest.suffix + ".part")
        tmp.write_bytes(bytes(audio))
        tmp.replace(dest)
    except OSError as exc:
        return _err(f"could not write audio file: {exc}")
    return _ok(path=str(dest), format=fmt, mime=guess_mime(dest),
               bytes=len(audio), chunks=len(chunks), voice=voice or cfg.tts_voice,
               model=cfg.tts_model, characters=len(spoken))


def make_voice_memo(text, config=None, voice=None, fmt=None):
    """Create a timestamped voice-memo file a gateway can send as-is."""
    result = synthesize(text, config=config, voice=voice, fmt=fmt)
    if result.get("ok"):
        result["memo"] = {
            "path": result["path"], "mime": result["mime"],
            "format": result["format"], "bytes": result["bytes"],
        }
    return result


def _multipart(fields, file_field, filename, mime, data):
    boundary = f"----b3-{uuid.uuid4().hex}"
    body = bytearray()
    for name, value in fields.items():
        body += f"--{boundary}\r\n".encode()
        body += f'Content-Disposition: form-data; name="{name}"\r\n\r\n'.encode()
        body += f"{value}\r\n".encode()
    body += f"--{boundary}\r\n".encode()
    body += (
        f'Content-Disposition: form-data; name="{file_field}"; '
        f'filename="{filename}"\r\n'
    ).encode()
    body += f"Content-Type: {mime}\r\n\r\n".encode()
    body += data + f"\r\n--{boundary}--\r\n".encode()
    return bytes(body), f"multipart/form-data; boundary={boundary}"


def transcribe(path, config=None, language=None, prompt=None):
    """Transcribe an audio file via the configured STT endpoint."""
    cfg = _cfg(config)
    info = audio_info(path)
    if not info.get("ok"):
        return info
    if not is_audio_file(path):
        return _err(f"unsupported audio format: {info['format'] or 'unknown'}")
    if info["bytes"] == 0:
        return _err("audio file is empty")
    if info["bytes"] > cfg.max_audio_bytes:
        return _err(f"audio file exceeds {cfg.max_audio_bytes} bytes")
    if not cfg.stt_configured:
        return _err(
            "speech-to-text is not configured; set B3_STT_BASE_URL or B3_BASE_URL",
            unavailable=True,
        )
    fields = {"model": cfg.stt_model, "response_format": "json"}
    lang = language or cfg.stt_language
    if lang:
        fields["language"] = lang
    if prompt:
        fields["prompt"] = prompt
    data = Path(info["path"]).read_bytes()
    body, content_type = _multipart(fields, "file", info["name"], info["mime"], data)
    request = Request(_endpoint(cfg.stt_base_url, "/audio/transcriptions"),
                      data=body, method="POST",
                      headers=_headers(cfg.stt_api_key, content_type))
    try:
        with urlopen(request, timeout=cfg.timeout) as response:
            raw = response.read().decode("utf-8", "replace")
    except HTTPError as exc:
        return _http_error(exc)
    except (URLError, TimeoutError, OSError) as exc:
        return _err(f"speech-to-text request failed: {exc}", unavailable=True)
    try:
        parsed = json.loads(raw)
    except ValueError:
        parsed = {"text": raw.strip()}
    text = str(parsed.get("text") or "").strip() if isinstance(parsed, dict) else ""
    if not text:
        return _err("speech-to-text endpoint returned no transcript")
    return _ok(text=text, language=parsed.get("language") or lang or None,
               duration_seconds=parsed.get("duration") or info["duration_seconds"],
               segments=parsed.get("segments") or [], model=cfg.stt_model,
               source=info)


def process_voice_memo(path, reply_text=None, config=None, language=None):
    """Voice-memo pipeline: transcribe an incoming memo, optionally
    synthesize a spoken reply memo for the gateway to send back."""
    heard = transcribe(path, config=config, language=language)
    if not heard.get("ok"):
        return heard
    result = _ok(transcript=heard["text"], language=heard.get("language"),
                 source=heard.get("source"), reply_memo=None)
    if reply_text:
        spoken = make_voice_memo(reply_text, config=config)
        if not spoken.get("ok"):
            result["reply_error"] = spoken.get("error")
            result["reply_unavailable"] = spoken.get("unavailable", False)
        else:
            result["reply_memo"] = spoken["memo"]
    return result


def _external_command(template, values):
    parts = shlex.split(template)
    return [part.format(**values) for part in parts]


def find_player(env=None):
    env = os.environ if env is None else env
    if env.get("B3_AUDIO_PLAYER"):
        return env["B3_AUDIO_PLAYER"]
    for name in _PLAYERS:
        if shutil.which(name):
            return name
    return ""


def play_audio(path, config=None, env=None):
    """Play an audio file with a configured/detected external player."""
    env = os.environ if env is None else env
    info = audio_info(path)
    if not info.get("ok"):
        return info
    template = find_player(env)
    if not template:
        return _err("no audio player found; set B3_AUDIO_PLAYER", unavailable=True)
    if "{file}" in template:
        command = _external_command(template, {"file": info["path"]})
    else:
        command = shlex.split(template) + [info["path"]]
    try:
        done = subprocess.run(command, capture_output=True, text=True, timeout=600)
    except (OSError, subprocess.SubprocessError) as exc:
        return _err(f"audio playback failed: {exc}", unavailable=True)
    if done.returncode != 0:
        return _err(f"audio player exited {done.returncode}: {(done.stderr or '')[:200]}")
    return _ok(path=info["path"], player=command[0])


def record_audio(out_path=None, seconds=10, config=None, env=None):
    """Record a memo with a configured external recorder, if present.

    ``B3_AUDIO_RECORDER`` is a command template with ``{output}`` and
    ``{seconds}`` placeholders, e.g. an ffmpeg/arecord/sox invocation the
    user already trusts.  B3 bundles no recorder of its own.
    """
    env = os.environ if env is None else env
    cfg = _cfg(config)
    template = env.get("B3_AUDIO_RECORDER") or ""
    if not template:
        return _err("no audio recorder configured; set B3_AUDIO_RECORDER",
                    unavailable=True)
    dest = Path(out_path).expanduser() if out_path else _default_memo_path(cfg, "wav")
    dest.parent.mkdir(parents=True, exist_ok=True)
    command = _external_command(template, {"output": str(dest), "seconds": int(seconds)})
    try:
        done = subprocess.run(command, capture_output=True, text=True,
                              timeout=int(seconds) + 60)
    except (OSError, subprocess.SubprocessError) as exc:
        return _err(f"audio recording failed: {exc}", unavailable=True)
    if done.returncode != 0 or not dest.is_file() or dest.stat().st_size == 0:
        return _err(f"recorder produced no audio: {(done.stderr or '')[:200]}")
    return audio_info(dest)


def speech_status(config=None, env=None):
    cfg = _cfg(config)
    env = os.environ if env is None else env
    return _ok(
        tts_configured=cfg.tts_configured, stt_configured=cfg.stt_configured,
        tts_model=cfg.tts_model, tts_voice=cfg.tts_voice, tts_format=cfg.tts_format,
        stt_model=cfg.stt_model, stt_language=cfg.stt_language or None,
        audio_dir=cfg.audio_dir, player=find_player(env) or None,
        recorder_configured=bool(env.get("B3_AUDIO_RECORDER")),
    )


# Tool specs for the tools lane to register (see docs/VOICE.md).
TOOL_SPECS = [
    {"name": "speak", "description": "Synthesize text to a voice-memo audio file.",
     "parameters": {"type": "object", "properties": {
         "text": {"type": "string"}, "voice": {"type": "string"}},
         "required": ["text"]}},
    {"name": "transcribe", "description": "Transcribe an audio/voice-memo file to text.",
     "parameters": {"type": "object", "properties": {
         "path": {"type": "string"}, "language": {"type": "string"}},
         "required": ["path"]}},
    {"name": "speech_status", "description": "Report TTS/STT configuration.",
     "parameters": {"type": "object", "properties": {}}},
]


# --- Lane 7 parity: Hermes canonical TTS/STT names + voice loop (original B3 code) ---
text_to_speech = synthesize
speech_to_text = transcribe
VOICE_STOP_PHRASES = ("stop", "goodbye", "bye", "that is all", "that's all", "exit voice")

def _voice_text(result):
    if isinstance(result, dict):
        return str(result.get("text") or result.get("transcript") or "").strip()
    return str(result or "").strip()

def _default_voice_listen():
    recorded = record_audio()
    path = recorded.get("path") if isinstance(recorded, dict) else recorded
    if not path:
        return recorded
    return transcribe(path)

def _default_voice_speak(text):
    made = synthesize(text)
    path = made.get("path") if isinstance(made, dict) else None
    return play_audio(path) if path else made

def voice_loop(responder, max_turns=20, listen_fn=None, speak_fn=None, stop_phrases=VOICE_STOP_PHRASES):
    """Continuous Hermes-style voice loop: listen -> respond -> speak."""
    if not callable(responder):
        return {"ok": False, "error": "responder must be callable", "turns": []}
    listen = listen_fn or _default_voice_listen
    speak = speak_fn or _default_voice_speak
    turns = []
    for _ in range(max(1, min(int(max_turns or 20), 200))):
        heard = listen()
        if isinstance(heard, dict) and heard.get("ok") is False:
            return {"ok": False, "error": heard.get("error") or "listen failed", "unavailable": bool(heard.get("unavailable")), "turns": turns}
        transcript = _voice_text(heard)
        if not transcript:
            break
        if transcript.lower().strip(" .!") in stop_phrases:
            turns.append({"user": transcript, "assistant": "", "stopped": True})
            break
        reply = _voice_text(responder(transcript))
        spoken = speak(reply) if reply else None
        turns.append({"user": transcript, "assistant": reply, "spoken": spoken})
    return {"ok": True, "turns": turns, "count": len(turns)}
