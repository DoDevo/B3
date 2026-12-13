"""The B3 agent: chat commands plus real API conversations."""

from __future__ import annotations

from datetime import datetime

from .client import APIClient, APIError
from .config import SETUP_TEXT, Config
from .platform_detect import describe as describe_platform
from .session import Session
from .tools import calculate, read_text_file, run_command, system_info

HELP_TEXT = """Commands:
  /help              Show this help
  /time              Show the current date and time
  /calc 2+3*4        Calculate a simple maths expression
  /sys               Show device and system information
  /platform          Show detected device and its install steps
  /read <file>       Read a local text file
  /run <command>     Run a shell command (asks for approval first)
  /model [name]      Show or change the model
  /config            Show configuration (API key is masked)
  /usage             Show token usage for this session
  /history           Show conversation history
  /clear             Clear conversation history
  /save [file]       Save the session as JSON
  /exit              Quit B3
Anything else is sent to the AI model through the configured API."""


class Agent:
    def __init__(self, config=None, client=None, session=None,
                 approve_run=None):
        self.config = config or Config.from_env()
        self.client = client or APIClient(self.config)
        self.session = session or Session()
        self.approve_run = approve_run
        if not any(m.get("role") == "system" for m in self.session.messages):
            self.session.messages.insert(
                0, {"role": "system", "content": self.config.system_prompt})

    def handle(self, message):
        """Return B3's reply for one user message or command."""
        text = (message or "").strip()
        if not text:
            return ""
        if text.startswith("/"):
            return self._command(text)
        if not self.config.has_api_key:
            return SETUP_TEXT
        outgoing = self.session.messages + [
            {"role": "user", "content": text}]
        try:
            result = self.client.chat(outgoing)
        except APIError as error:
            return "API error: " + str(error)
        self.session.add("user", text)
        self.session.add("assistant", result.content)
        self.session.add_usage(result.usage)
        return result.content

    def stream(self, message):
        """Yield reply pieces; commands and errors yield one piece."""
        text = (message or "").strip()
        if not text or text.startswith("/"):
            reply = self.handle(text)
            if reply:
                yield reply
            return
        if not self.config.has_api_key:
            yield SETUP_TEXT
            return
        outgoing = self.session.messages + [
            {"role": "user", "content": text}]
        pieces = []
        try:
            for piece in self.client.stream_chat(outgoing):
                pieces.append(piece)
                yield piece
        except APIError as error:
            yield "API error: " + str(error)
            return
        self.session.add("user", text)
        self.session.add("assistant", "".join(pieces))

    def _command(self, text):
        parts = text.split(maxsplit=1)
        command = parts[0].lower()
        argument = parts[1].strip() if len(parts) > 1 else ""
        if command == "/help":
            return HELP_TEXT
        if command == "/time":
            return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        if command == "/calc":
            if not argument:
                return "Usage: /calc 2+3*4"
            try:
                return str(calculate(argument))
            except Exception:
                return "Sorry, I could not calculate that. Example: /calc 2+3*4"
        if command == "/sys":
            return system_info()
        if command == "/platform":
            return describe_platform()
        if command == "/read":
            if not argument:
                return "Usage: /read <file>"
            try:
                return read_text_file(argument)
            except (FileNotFoundError, OSError) as error:
                return "Error: " + str(error)
        if command == "/run":
            if not argument:
                return "Usage: /run <command>"
            if self.approve_run is None or not self.approve_run(argument):
                return (
                    "Refused: /run requires human approval, "
                    "and approval was not given.")
            return run_command(argument)
        if command == "/model":
            if argument:
                self.config.model = argument
                return "Model set to " + argument
            return "Current model: " + self.config.model
        if command == "/config":
            return self.config.describe()
        if command == "/usage":
            return self.session.usage_text()
        if command == "/history":
            return self.session.history_text()
        if command == "/clear":
            self.session.clear()
            return "Conversation cleared."
        if command == "/save":
            target = self.session.save(argument or None)
            return "Session saved to " + str(target)
        return "Unknown command: " + command + "\n" + HELP_TEXT
