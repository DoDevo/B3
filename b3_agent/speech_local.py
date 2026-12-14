"""Local speech engines, audio conversion, and voice loop for B3.

Everything here drives external binaries the user installs themselves;
B3 bundles no model and no audio library (stdlib only):

- whisper.cpp (``whisper-cli``) for offline speech-to-text
- Piper (``piper``) for offline text-to-speech
- ffmpeg for audio format conversion (e.g. opus voice notes, 16 kHz WAV
  for whisper.cpp)
- an optional wake-word command (e.g. an openWakeWord/Porcupine wrapper)

Configuration (environment):

- ``B3_WHISPER_CMD`` binary/template, ``B3_WHISPER_MODEL`` ggml model path
- ``B3_PIPER_CMD`` binary/template, ``B3_PIPER_MODEL`` .onnx voice path,
  ``B3_PIPER_SPEAKER`` optional speaker id for multi-speaker voices
- ``B3_FFMPEG_CMD`` (default: ``ffmpeg`` from PATH)
- ``B3_WAKE_WORD`` phrase(s), comma separated (default ``hey b3``),
  ``B3_WAKE_CMD`` template with ``{file}`` printing JSON or yes/no
- ``B3_AUDIO_DIR``, ``B3_LOCAL_SPEECH_TIMEOUT``

Unconfigured pieces return ``{"ok": False, "unavailable": True, ...}``
like :mod:`b3_agent.speech`, whose cloud pipeline this complements: a
gateway/CLI can try local first and fall back to the endpoint, or the
reverse.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import tempfile
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

try:  # package import (normal) and direct-module import (tests/tools)
    from .speech import audio_info, clean_text_for_speech, guess_mime, is_audio_file
    from .speech import split_text as _split_sentences
except ImportError:  # pragma: no cover
    from speech import audio_info, clean_text_for_speech, guess_mime, is_audio_file
    from speech import split_text as _split_sentences

CONVERT_FORMATS = ("mp3", "opus", "ogg", "wav", "m4a", "flac", "aac", "webm")
# ffmpeg encoder arguments per target format (voice-note friendly defaults).
_ENCODERS = {
    "opus": ["-c:a", "libopus", "-b:a", "32k", "-ac", "1"],
    "ogg": ["-c:a", "libvorbis", "-q:a", "4"],
    "mp3": ["-c:a", "libmp3lame", "-b:a", "64k"],
    "m4a": ["-c:a", "aac", "-b:a", "64k"],
    "aac": ["-c:a", "aac", "-b:a", "64k"],
    "flac": ["-c:a", "flac"],
    "wav": ["-c:a", "pcm_s16le"],
    "webm": ["-c:a", "libopus", "-b:a", "32k"],
}
STOP_PHRASES = ("stop", "goodbye", "bye", "that is all", "that's all")


def _ok(**fields):
    return {"ok": True, **fields}


def _err(message, unavailable=False, **fields):
    return {"ok": False, "error": message, "unavailable": unavailable, **fields}


def find_binary(override, names):
    """Resolve a configured binary name/path, else search PATH for names."""
    if override:
        first = shlex.split(override)[0] if override.strip() else ""
        found = shutil.which(first) or (first if Path(first).is_file() else "")
        return override if found else ""
    for name in names:
        if shutil.which(name):
            return name
    return ""


@dataclass
class LocalSpeechConfig:
    whisper_cmd: str = ""
    whisper_model: str = ""
    piper_cmd: str = ""
    piper_model: str = ""
    piper_speaker: str = ""
    ffmpeg_cmd: str = ""
    wake_phrases: tuple = ("hey b3",)
    wake_cmd: str = ""
    audio_dir: str = ""
    timeout: float = 300.0

    @classmethod
    def from_env(cls, env=None):
        env = os.environ if env is None else env
        phrases = tuple(p.strip().lower() for p in
                        (env.get("B3_WAKE_WORD") or "hey b3").split(",") if p.strip())
        return cls(
            whisper_cmd=find_binary(env.get("B3_WHISPER_CMD") or "",
                                    ("whisper-cli", "whisper-cpp", "whisper")),
            whisper_model=env.get("B3_WHISPER_MODEL") or "",
            piper_cmd=find_binary(env.get("B3_PIPER_CMD") or "", ("piper",)),
            piper_model=env.get("B3_PIPER_MODEL") or "",
            piper_speaker=env.get("B3_PIPER_SPEAKER") or "",
            ffmpeg_cmd=find_binary(env.get("B3_FFMPEG_CMD") or "", ("ffmpeg",)),
            wake_phrases=phrases or ("hey b3",),
            wake_cmd=env.get("B3_WAKE_CMD") or "",
            audio_dir=env.get("B3_AUDIO_DIR") or str(Path.home() / ".b3" / "audio"),
            timeout=float(env.get("B3_LOCAL_SPEECH_TIMEOUT") or 300),
        )


def _cfg(config):
    if isinstance(config, LocalSpeechConfig):
        return config
    return LocalSpeechConfig.from_env()


def _run(command, timeout, stdin_text=None):
    try:
        done = subprocess.run(command, capture_output=True, text=True,
                              input=stdin_text, timeout=timeout)
    except subprocess.TimeoutExpired:
        return _err(f"command timed out after {timeout}s: {command[0]}",
                    unavailable=True)
    except (OSError, subprocess.SubprocessError) as exc:
        return _err(f"could not run {command[0]}: {exc}", unavailable=True)
    if done.returncode != 0:
        detail = (done.stderr or done.stdout or "").strip()[-300:]
        return _err(f"{command[0]} exited {done.returncode}: {detail}")
    return _ok(stdout=done.stdout or "", stderr=done.stderr or "")


def _command(template, values=None):
    parts = shlex.split(template)
    if values:
        parts = [part.format(**values) for part in parts]
    return parts


def convert_audio(path, out_path=None, fmt=None, config=None, sample_rate=None,
                  channels=None, bitrate=None):
    """Convert an audio file with ffmpeg, if present.

    ``fmt`` picks the target format (and default encoder); the destination
    defaults to the source name with the new suffix in ``B3_AUDIO_DIR``.
    Converting to the same format with no extra parameters is a no-op copy
    result, so callers can ask unconditionally.
    """
    cfg = _cfg(config)
    info = audio_info(path)
    if not info.get("ok"):
        return info
    if not is_audio_file(path):
        return _err(f"unsupported audio format: {info['format'] or 'unknown'}")
    fmt = (fmt or (Path(out_path).suffix.lstrip(".") if out_path else "")).lower()
    if fmt not in CONVERT_FORMATS:
        return _err(f"unsupported conversion target: {fmt or 'unknown'}")
    dest = (Path(out_path).expanduser() if out_path else
            Path(cfg.audio_dir).expanduser() / f"{Path(info['path']).stem}.{fmt}")
    if (info["format"] == fmt and not sample_rate and not channels
            and not bitrate and dest.resolve() == Path(info["path"]).resolve()):
        return _ok(path=info["path"], format=fmt, mime=info["mime"],
                   bytes=info["bytes"], converted=False)
    if not cfg.ffmpeg_cmd:
        return _err("ffmpeg is not installed or not configured; set B3_FFMPEG_CMD",
                    unavailable=True)
    dest.parent.mkdir(parents=True, exist_ok=True)
    command = _command(cfg.ffmpeg_cmd) + ["-y", "-i", info["path"]]
    command += _ENCODERS.get(fmt, [])
    if sample_rate:
        command += ["-ar", str(int(sample_rate))]
    if channels:
        command += ["-ac", str(int(channels))]
    if bitrate:
        command += ["-b:a", str(bitrate)]
    command.append(str(dest))
    result = _run(command, cfg.timeout)
    if not result.get("ok"):
        return result
    if not dest.is_file() or dest.stat().st_size == 0:
        return _err("ffmpeg produced no output file")
    return _ok(path=str(dest), format=fmt, mime=guess_mime(dest),
               bytes=dest.stat().st_size, converted=True)


def to_voice_note(path, config=None):
    """Convert to an opus voice note (Telegram/WhatsApp style)."""
    return convert_audio(path, fmt="opus", config=config, sample_rate=48000)


def _ensure_wav16k(path, cfg):
    info = audio_info(path)
    if info.get("ok") and info["format"] == "wav":
        return _ok(path=info["path"], temporary=False)
    converted = convert_audio(path, fmt="wav", config=cfg,
                              sample_rate=16000, channels=1)
    if converted.get("ok"):
        converted["temporary"] = True
    return converted


def transcribe_local(path, config=None, language=None):
    """Transcribe with a local whisper.cpp binary and ggml model."""
    cfg = _cfg(config)
    info = audio_info(path)
    if not info.get("ok"):
        return info
    if not cfg.whisper_cmd:
        return _err("whisper.cpp is not installed or not configured; "
                    "set B3_WHISPER_CMD", unavailable=True)
    if not cfg.whisper_model or not Path(cfg.whisper_model).expanduser().is_file():
        return _err("whisper model not found; set B3_WHISPER_MODEL to a ggml "
                    "model file", unavailable=True)
    wav = _ensure_wav16k(path, cfg)
    if not wav.get("ok"):
        return wav
    with tempfile.TemporaryDirectory(prefix="b3-whisper-") as tmp:
        prefix = str(Path(tmp) / "transcript")
        command = _command(cfg.whisper_cmd) + [
            "-m", str(Path(cfg.whisper_model).expanduser()),
            "-f", wav["path"], "--output-txt", "-of", prefix,
            "--no-timestamps",
        ]
        if language:
            command += ["-l", language]
        result = _run(command, cfg.timeout)
        if not result.get("ok"):
            return result
        text = ""
        output = Path(prefix + ".txt")
        if output.is_file():
            text = output.read_text(encoding="utf-8", errors="replace")
        if not text.strip():
            text = _strip_whisper_stdout(result["stdout"])
    text = " ".join(text.split()).strip()
    if not text:
        return _err("whisper.cpp returned no transcript")
    return _ok(text=text, language=language, engine="whisper.cpp",
               model=str(Path(cfg.whisper_model).expanduser().name), source=info)


def _strip_whisper_stdout(stdout):
    lines = []
    for line in str(stdout or "").splitlines():
        line = re.sub(r"^\[[0-9:.,\s\->]+\]\s*", "", line).strip()
        if line and not line.startswith(("whisper_", "system_info", "main:")):
            lines.append(line)
    return " ".join(lines)


def synthesize_local(text, out_path=None, config=None, fmt=None):
    """Synthesize with a local Piper voice; optionally convert the WAV."""
    cfg = _cfg(config)
    spoken = clean_text_for_speech(text)
    if not spoken:
        return _err("no text to synthesize")
    if not cfg.piper_cmd:
        return _err("Piper is not installed or not configured; set B3_PIPER_CMD",
                    unavailable=True)
    if not cfg.piper_model or not Path(cfg.piper_model).expanduser().is_file():
        return _err("Piper voice not found; set B3_PIPER_MODEL to an .onnx "
                    "voice file", unavailable=True)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    wav_dest = (Path(out_path).expanduser().with_suffix(".wav") if out_path else
                Path(cfg.audio_dir).expanduser()
                / f"voice-{stamp}-{uuid.uuid4().hex[:8]}.wav")
    wav_dest.parent.mkdir(parents=True, exist_ok=True)
    command = _command(cfg.piper_cmd) + [
        "--model", str(Path(cfg.piper_model).expanduser()),
        "--output_file", str(wav_dest)]
    if cfg.piper_speaker:
        command += ["--speaker", str(cfg.piper_speaker)]
    result = _run(command, cfg.timeout, stdin_text=spoken)
    if not result.get("ok"):
        return result
    if not wav_dest.is_file() or wav_dest.stat().st_size == 0:
        return _err("Piper produced no audio file")
    target = (fmt or (Path(out_path).suffix.lstrip(".") if out_path else "wav")).lower()
    if target == "wav":
        return _ok(path=str(wav_dest), format="wav", mime=guess_mime(wav_dest),
                   bytes=wav_dest.stat().st_size, engine="piper",
                   characters=len(spoken))
    converted = convert_audio(wav_dest, out_path=out_path, fmt=target, config=cfg)
    if converted.get("ok"):
        converted.update(engine="piper", characters=len(spoken))
    return converted


def normalize_phrase(text):
    text = re.sub(r"[^a-z0-9' ]+", " ", str(text or "").lower())
    return " ".join(text.split())


def match_wake_phrase(transcript, phrases=("hey b3",)):
    """Match a wake phrase at the start of a transcript.

    Returns the spoken command after the phrase (possibly empty when the
    user only said the wake phrase and the loop should listen again).
    """
    normalized = normalize_phrase(transcript)
    for phrase in phrases:
        wanted = normalize_phrase(phrase)
        if not wanted:
            continue
        if normalized == wanted:
            return _ok(matched=True, phrase=wanted, command="")
        if normalized.startswith(wanted + " "):
            return _ok(matched=True, phrase=wanted,
                       command=normalized[len(wanted):].strip(" ,."))
    return _ok(matched=False, phrase=None, command=normalized)


def detect_wake_word(path, config=None, transcribe_fn=None):
    """Detect the wake phrase in a short audio clip.

    Uses ``B3_WAKE_CMD`` when configured (it prints JSON such as
    ``{"detected": true, "score": 0.9}`` or a plain yes/no); otherwise
    transcribes the clip locally and matches the phrase in text.  This is
    clip-based detection, not an always-listening engine.
    """
    cfg = _cfg(config)
    info = audio_info(path)
    if not info.get("ok"):
        return info
    if cfg.wake_cmd:
        result = _run(_command(cfg.wake_cmd, {"file": info["path"]}), cfg.timeout)
        if not result.get("ok"):
            return result
        return _parse_wake_output(result["stdout"], cfg)
    heard = (transcribe_fn or (lambda p: transcribe_local(p, config=cfg)))(path)
    if not heard.get("ok"):
        return heard
    match = match_wake_phrase(heard.get("text", ""), cfg.wake_phrases)
    match.update(transcript=heard.get("text", ""), engine="transcript")
    return match


def _parse_wake_output(stdout, cfg):
    text = str(stdout or "").strip()
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        return _ok(matched=bool(parsed.get("detected") or parsed.get("matched")),
                   phrase=parsed.get("phrase") or cfg.wake_phrases[0],
                   score=parsed.get("score"), command=parsed.get("command", ""),
                   engine="wake-command")
    matched = text.lower() in ("yes", "true", "1", "detected", "wake")
    return _ok(matched=matched, phrase=cfg.wake_phrases[0] if matched else None,
               score=None, command="", engine="wake-command")


@dataclass
class VoiceLoop:
    """Wake-word voice loop abstraction with injectable stages.

    ``record_fn()`` returns a clip path (or None to stop),
    ``transcribe_fn(path)`` and ``speak_fn(text)`` return speech-style
    result dicts, and ``respond_fn(command)`` returns reply text.  With
    ``require_wake`` the loop ignores clips that do not start with a wake
    phrase; a bare wake phrase means "listen for the command next".
    """

    respond_fn: object
    record_fn: object = None
    transcribe_fn: object = None
    speak_fn: object = None
    config: object = None
    require_wake: bool = True
    on_event: object = None
    turns: list = field(default_factory=list)

    def _emit(self, events, event):
        events.append(event)
        if self.on_event:
            self.on_event(event)

    def _transcribe(self, path):
        if self.transcribe_fn:
            return self.transcribe_fn(path)
        return transcribe_local(path, config=_cfg(self.config))

    def run_once(self, path=None, awaiting_command=False):
        events = []
        if path is None:
            if not self.record_fn:
                return _err("no recorder configured for the voice loop",
                            unavailable=True, events=events)
            self._emit(events, {"type": "listening"})
            path = self.record_fn()
            if not path:
                return _ok(stopped=True, events=events)
        heard = self._transcribe(path)
        if not heard.get("ok"):
            return {**heard, "events": events}
        transcript = heard.get("text", "")
        self._emit(events, {"type": "transcript", "text": transcript})
        command = normalize_phrase(transcript)
        if self.require_wake and not awaiting_command:
            match = match_wake_phrase(transcript, _cfg(self.config).wake_phrases)
            self._emit(events, {"type": "wake", "matched": match["matched"],
                                "phrase": match["phrase"]})
            if not match["matched"]:
                return _ok(ignored=True, transcript=transcript, events=events)
            if not match["command"]:
                return _ok(awaiting_command=True, transcript=transcript,
                           events=events)
            command = match["command"]
        if command in STOP_PHRASES:
            self._emit(events, {"type": "stop", "command": command})
            return _ok(stopped=True, command=command, transcript=transcript,
                       events=events)
        reply = str(self.respond_fn(command) or "")
        self._emit(events, {"type": "reply", "command": command, "text": reply})
        audio = None
        if reply and self.speak_fn:
            spoken = self.speak_fn(reply)
            audio = spoken if isinstance(spoken, dict) else {"ok": True, "path": spoken}
            self._emit(events, {"type": "audio", "result": audio})
        turn = {"command": command, "transcript": transcript, "reply": reply,
                "audio": audio}
        self.turns.append(turn)
        return _ok(**turn, events=events)

    def run(self, max_turns=20):
        """Record/respond until stop, recorder exhaustion, or max_turns."""
        awaiting = False
        for _ in range(max_turns):
            result = self.run_once(awaiting_command=awaiting)
            if not result.get("ok") or result.get("stopped"):
                return result
            awaiting = bool(result.get("awaiting_command"))
        return _ok(stopped=True, reason="max_turns", turns=len(self.turns))


def stream_reply_sentences(text_chunks, speak_fn):
    """Speak a streamed reply sentence by sentence as text arrives.

    Yields one event per synthesized sentence, so playback of the first
    sentence can start before the model finishes the reply.  This is
    sentence-level streaming, not sample-level audio streaming.
    """
    buffer = ""
    for chunk in text_chunks:
        buffer += str(chunk or "")
        while True:
            match = re.search(r"[.!?]\s", buffer)
            if not match:
                break
            sentence, buffer = buffer[: match.end()].strip(), buffer[match.end():]
            if sentence:
                yield {"type": "sentence", "text": sentence,
                       "audio": speak_fn(sentence)}
    if buffer.strip():
        yield {"type": "sentence", "text": buffer.strip(),
               "audio": speak_fn(buffer.strip())}


def local_speech_status(config=None):
    cfg = _cfg(config)
    return _ok(
        whisper_cmd=cfg.whisper_cmd or None,
        whisper_model_configured=bool(cfg.whisper_model
                                      and Path(cfg.whisper_model).expanduser().is_file()),
        piper_cmd=cfg.piper_cmd or None,
        piper_model_configured=bool(cfg.piper_model
                                    and Path(cfg.piper_model).expanduser().is_file()),
        ffmpeg_cmd=cfg.ffmpeg_cmd or None,
        wake_phrases=list(cfg.wake_phrases),
        wake_cmd_configured=bool(cfg.wake_cmd),
        audio_dir=cfg.audio_dir,
    )


# Tool specs for the tools lane to register (see docs/VOICE.md).
TOOL_SPECS = [
    {"name": "transcribe_local", "description": "Transcribe audio offline with whisper.cpp.",
     "parameters": {"type": "object", "properties": {"path": {"type": "string"}},
                    "required": ["path"]}},
    {"name": "speak_local", "description": "Synthesize speech offline with Piper.",
     "parameters": {"type": "object", "properties": {"text": {"type": "string"}},
                    "required": ["text"]}},
    {"name": "convert_audio", "description": "Convert an audio file format with ffmpeg.",
     "parameters": {"type": "object", "properties": {
         "path": {"type": "string"}, "fmt": {"type": "string"}},
         "required": ["path", "fmt"]}},
]


# --- Lane 7 parity: Hermes canonical local TTS/STT names (original B3 code) ---
text_to_speech_local = synthesize_local
speech_to_text_local = transcribe_local
local_voice_status = local_speech_status

def local_voice_capabilities(config=None):
    """Summarise which local voice pieces are configured (Hermes voice status)."""
    status = local_speech_status(config)
    if not isinstance(status, dict):
        return {"ok": False, "unavailable": True, "error": "local speech status unavailable"}
    return {"ok": True, "tts": bool(status.get("tts") or status.get("piper") or status.get("synthesize")), "stt": bool(status.get("stt") or status.get("whisper") or status.get("transcribe")), "wake_word": bool(status.get("wake_word") or status.get("wake")), "status": status}

# Capability summary using local_speech_status's actual keys.
def local_voice_capabilities(config=None):
    status = local_speech_status(config)
    if not isinstance(status, dict):
        return {"ok": False, "unavailable": True, "error": "local speech status unavailable"}
    return {"ok": True, "tts": bool(status.get("piper_cmd") and status.get("piper_model_configured")), "stt": bool(status.get("whisper_cmd") and status.get("whisper_model_configured")), "wake_word": bool(status.get("wake_cmd_configured") or status.get("wake_phrases")), "convert": bool(status.get("ffmpeg_cmd")), "status": status}
