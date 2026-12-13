"""The B3 agent: one-screen terminal chat that also does work.

Normal messages go to the configured API with tool calling enabled.
The model can read/write files, list folders, run approved commands,
calculate, and inspect the system, all inside the same terminal.
"""

from __future__ import annotations

import json
from datetime import datetime

from .client import APIClient, APIError
from .config import SETUP_TEXT, Config
from .platform_detect import describe as describe_platform
from .session import Session
from .tools import (
    calculate,
    list_directory,
    read_text_file,
    run_command,
    system_info,
    write_text_file,
)

# Central command registry: /help and slash suggestions share this list.
COMMANDS = [
    ("/help", "Show this help"),
    ("/settings", "Basic settings menu (base URL, model, streaming)"),
    ("/setup", "Model setup wizard with connection test"),
    ("/model", "Show or change the model: /model <name>"),
    ("/ping", "Test the API connection"),
    ("/config", "Show configuration (API key is masked)"),
    ("/time", "Show the current date and time"),
    ("/calc", "Calculate: /calc 2+3*4"),
    ("/sys", "Show device and system information"),
    ("/platform", "Detected device and its install steps"),
    ("/read", "Read a local text file: /read <file>"),
    ("/run", "Run a shell command (asks for approval first)"),
    ("/usage", "Show token usage for this session"),
    ("/history", "Show conversation history"),
    ("/clear", "Clear conversation history"),
    ("/save", "Save the session as JSON"),
    ("/exit", "Quit B3"),
]


def help_text():
    lines = ["Commands (type / to see suggestions):"]
    for name, description in COMMANDS:
        lines.append("  " + name.ljust(12) + description)
    lines.append(
        "Anything else: just type naturally and B3 will do the work "
        "here, using tools when needed.")
    return "\n".join(lines)


HELP_TEXT = help_text()
MAX_TOOL_STEPS = 10


def _tool(name, description, properties, required):
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": description,
            "parameters": {
                "type": "object",
                "properties": properties,
                "required": required,
            },
        },
    }


def _string(description):
    return {"type": "string", "description": description}


TOOL_SCHEMAS = [
    _tool("read_file", "Read a local text file",
          {"path": _string("File path")}, ["path"]),
    _tool("write_file", "Write a text file (needs user approval)",
          {"path": _string("File path"),
           "content": _string("Full file content")},
          ["path", "content"]),
    _tool("list_dir", "List a directory",
          {"path": _string("Directory path, default .")}, []),
    _tool("run_command", "Run a shell command (needs user approval)",
          {"command": _string("Shell command")}, ["command"]),
    _tool("calculate", "Calculate a maths expression",
          {"expression": _string("Expression like 2+3*4")}, ["expression"]),
    _tool("system_info", "Device and system information", {}, []),
]


class Agent:
    def __init__(self, config=None, client=None, session=None,
                 approve_run=None, approve_action=None):
        self.config = config or Config.from_env()
        self.client = client or APIClient(self.config)
        self.session = session or Session()
        self.approve_run = approve_run
        self.approve_action = approve_action or approve_run
        self._tool_fallback_noted = False
        if not any(m.get("role") == "system" for m in self.session.messages):
            self.session.messages.insert(
                0, {"role": "system", "content": self.config.system_prompt})

    # -- approval ------------------------------------------------------
    def _approved(self, description):
        if self.approve_action is None:
            return False
        return bool(self.approve_action(description))

    # -- tools -----------------------------------------------------------
    def execute_tool(self, name, arguments):
        """Execute one tool call; write/run always need approval."""
        args = arguments or {}
        try:
            if name == "read_file":
                return read_text_file(args.get("path", ""))
            if name == "list_dir":
                return list_directory(args.get("path") or ".")
            if name == "calculate":
                return str(calculate(args.get("expression", "")))
            if name == "system_info":
                return system_info()
            if name == "write_file":
                path = args.get("path", "")
                content = args.get("content", "")
                description = (
                    "write_file " + str(path) + " ("
                    + str(len(str(content))) + " characters)")
                if not self._approved(description):
                    return "Refused: user did not approve writing " + str(path)
                return write_text_file(path, content)
            if name == "run_command":
                command = args.get("command", "")
                if not self._approved("run_command " + str(command)):
                    return "Refused: user did not approve running: " + str(command)
                return run_command(command)
        except (FileNotFoundError, OSError, ValueError) as error:
            return "Error: " + str(error)
        return "Error: unknown tool " + str(name)

    @staticmethod
    def _tool_summary(name, args):
        detail = (
            args.get("path") or args.get("command")
            or args.get("expression") or "")
        return (name + " " + str(detail)).strip()

    # -- chat with tool loop --------------------------------------------
    def handle(self, message, on_status=None):
        text = (message or "").strip()
        if not text:
            return ""
        if text.startswith("/"):
            return self._command(text)
        if not self.config.has_api_key:
            return SETUP_TEXT
        status_lines = []

        def status(line):
            status_lines.append(line)
            if on_status is not None:
                on_status(line)

        messages = self.session.messages + [
            {"role": "user", "content": text}]
        final = ""
        for _step in range(MAX_TOOL_STEPS + 1):
            try:
                result = self.client.chat(messages, tools=TOOL_SCHEMAS)
            except APIError as error:
                if "tool" in str(error).lower():
                    if not self._tool_fallback_noted:
                        status(
                            "Note: this model/API does not support tools; "
                            "using plain chat.")
                        self._tool_fallback_noted = True
                    try:
                        result = self.client.chat(messages)
                    except APIError as plain_error:
                        return "API error: " + str(plain_error)
                else:
                    return "API error: " + str(error)
            self.session.add_usage(result.usage)
            if not result.tool_calls:
                final = result.content
                break
            assistant_message = dict(result.message or {})
            assistant_message.setdefault("role", "assistant")
            assistant_message.setdefault("content", result.content or "")
            assistant_message["tool_calls"] = result.tool_calls
            messages.append(assistant_message)
            for call in result.tool_calls:
                function = call.get("function") or {}
                name = function.get("name", "")
                raw_args = function.get("arguments") or {}
                if isinstance(raw_args, str):
                    try:
                        args = json.loads(raw_args) if raw_args else {}
                    except ValueError:
                        args = {}
                else:
                    args = raw_args
                status("⚙ " + self._tool_summary(name, args))
                output = self.execute_tool(name, args)
                if output.startswith("Refused"):
                    status("✗ " + output)
                else:
                    status("✓ done")
                messages.append({
                    "role": "tool",
                    "tool_call_id": call.get("id", name),
                    "content": str(output)[:8000],
                })
        else:
            final = (
                "Stopped after " + str(MAX_TOOL_STEPS)
                + " tool steps. Ask me to continue if needed.")
        self.session.add("user", text)
        self.session.add("assistant", final)
        if status_lines and on_status is None:
            return "\n".join(status_lines + [final])
        return final

    def stream(self, message):
        """Yield reply pieces for plain streaming chat."""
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

    # -- slash commands ---------------------------------------------------
    def _command(self, text):
        parts = text.split(maxsplit=1)
        command = parts[0].lower()
        argument = parts[1].strip() if len(parts) > 1 else ""
        if command == "/help":
            return HELP_TEXT
        if command in ("/settings", "/setup"):
            return (
                "Use " + command + " inside the interactive b3 terminal "
                "to change settings without leaving B3.\n"
                + self.config.describe())
        if command == "/ping":
            if not self.config.has_api_key:
                return SETUP_TEXT
            try:
                return "✓ " + self.client.ping()
            except APIError as error:
                return "✗ Connection failed: " + str(error)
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
            if not self._approved("run_command " + argument):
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
