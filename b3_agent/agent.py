"""The B3 agent: one-screen terminal chat that also does work.

Normal messages go to the configured API with tool calling enabled.
The model can read/write files, run approved commands, remember and
recall facts, and load skills, all inside the same terminal.
"""

from __future__ import annotations

import json, sys
from datetime import datetime
from pathlib import Path

from .client import APIClient, APIError
from .config import SETUP_TEXT, Config
from .memory import MemoryStore
from .platform_detect import describe as describe_platform
from .self_improve import (
    apply_improvement, list_lessons, proposal_text,
    propose_improvement, record_lesson)
from .session import Session
from .skills import find_skill, load_skills, rollback_skill
from .checkpoints import CheckpointStore, needs_approval
from .tools import (
    calculate, list_directory, read_text_file, run_command,
    system_info, write_text_file)
from .approval import ApprovalGate, Decision, check_read_path, propose_write, scan_mcp_tools, sanitize_tool_schema
from .backends import make_backend
from .terminal_session import ShellSession
from .i18n import get_translator
from .render import Renderer
from .security import injection_warnings, mark_untrusted, redact_secrets, scan_before_write

_CommandDict = type("_CommandDict", (dict,), {"__iter__": lambda self: iter(self.items())}); COMMANDS = [
    ("/help", "Show this help"),
    ("/settings", "Settings menu (model, streaming, memory, upgrade)"),
    ("/setup", "Model setup wizard with connection test"),
    ("/model", "Show or change the model: /model <name>"),
    ("/ping", "Test the API connection"),
    ("/upgrade", "Update B3 from GitHub now"),
    ("/update", "Alias for /upgrade"),
    ("/version", "Show B3 version and commit"),
    ("/remember", "Remember a fact: /remember <text>"),
    ("/memory", "List/search/forget/export long-term memory"),
    ("/skills", "List available skills"),
    ("/catalog", "Browse plugin/skill catalog: /catalog [query]"),
    ("/backend", "Show or set terminal backend: /backend [name]"),
    ("/profile", "Show profile and its directory"),
    ("/lang", "Show or set language: /lang [code]"),
    ("/skill", "Activate a skill: /skill <name> or /skill off"),
    ("/learn", "Save a lesson: /learn <text>"),
    ("/lessons", "List recent lessons"),
    ("/improve", "Self-review: propose memory/skill improvements"),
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


def all_commands():
    try:
        from .advanced import ADVANCED_COMMANDS
    except Exception:
        return _CommandDict(COMMANDS)
    known = {name for name, _ in COMMANDS}
    items = ADVANCED_COMMANDS.items() if isinstance(ADVANCED_COMMANDS, dict) else ADVANCED_COMMANDS
    return _CommandDict(list(COMMANDS) + [item for item in items if item[0] not in known])


def help_text():
    lines = ["Commands (type / to see suggestions):"]
    for name, description in all_commands():
        lines.append("  " + name.ljust(12) + description)
    lines.append("Anything else: just type naturally and B3 will do "
                 "the work here, using tools when needed.")
    return "\n".join(lines)


COMMANDS = _CommandDict(COMMANDS); HELP_TEXT = help_text()
# Slash popup suggestions: canonical core commands only. Adapted from
# Hermes Agent (NousResearch/hermes-agent, MIT License; see NOTICE.md)
# hermes_cli/commands.py, renamed for B3: COMMANDS is the full registry
# for /help and dispatch, with alias/advanced names merged in below,
# while SLASH_COMMANDS is the popup surface snapshot taken before that
# merge. Keeping them separate means typing /mo suggests only /model,
# not the /moa alias or /models variant; those remain dispatchable
# and listed in /help (test_b3 slash_filter, cli self_check).
SLASH_COMMANDS = list(COMMANDS)
MAX_TOOL_STEPS = 10


def _tool(name, description, properties, required):
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties,
                       "required": required}}}


def _string(description):
    return {"type": "string", "description": description}


TOOL_SCHEMAS = [
    _tool("read_file", "Read a local text file",
          {"path": _string("File path")}, ["path"]),
    _tool("write_file", "Write a text file (needs user approval)",
          {"path": _string("File path"),
           "content": _string("Full file content")}, ["path", "content"]),
    _tool("list_dir", "List a directory",
          {"path": _string("Directory path, default .")}, []),
    _tool("run_command", "Run a shell command (needs user approval)",
          {"command": _string("Shell command")}, ["command"]),
    _tool("calculate", "Calculate a maths expression",
          {"expression": _string("Expression like 2+3*4")}, ["expression"]),
    _tool("system_info", "Device and system information", {}, []),
    _tool("remember", "Save a fact/preference to long-term memory",
          {"text": _string("Fact to remember")}, ["text"]),
    _tool("recall", "Search long-term memory",
          {"query": _string("Search words")}, ["query"]),
    _tool("forget", "Forget a memory by id",
          {"id": {"type": "integer", "description": "Memory id"}}, ["id"]),
    _tool("load_skill", "Load a skill's instructions by name",
          {"name": _string("Skill name")}, ["name"]),
]


def _extra_tool_schemas():
    schemas = []
    seen = {s.get("function", {}).get("name") for s in TOOL_SCHEMAS}
    for mod_name in ("speech", "speech_local", "browser_tool", "browser_cdp"):
        try:
            module = __import__("b3_agent." + mod_name, fromlist=["TOOL_SPECS"])
            for spec in getattr(module, "TOOL_SPECS", []):
                schema = normalize_tool_schema(spec)
                name = schema["function"]["name"] if schema else None
                if name and name not in seen:
                    seen.add(name)
                    schemas.append(schema)
        except Exception:
            continue
    return schemas


_EXTRA_TOOL_NAMES = {"speak", "transcribe", "speech_status", "transcribe_local", "speak_local", "convert_audio", "browser_render", "browser_screenshot", "browser_action", "browser_tabs", "browser_snapshot", "browser_cdp_action"}


def _call_extra_tool(name, args):
    import inspect

    for mod_name in ("speech", "speech_local", "browser_tool", "browser_cdp"):
        try:
            module = __import__("b3_agent." + mod_name, fromlist=[name])
        except Exception:
            continue
        func = getattr(module, name, None)
        if not callable(func):
            continue
        params = [p for p in inspect.signature(func).parameters.values() if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD, p.KEYWORD_ONLY)]
        kwargs = {p.name: args[p.name] for p in params if p.name in args}
        return str(func(**kwargs))
    return "Tool not available: " + name


def _skill_visible(skill):
    for attr in ("quarantined", "archived", "disabled"):
        if getattr(skill, attr, False):
            return False
    state = str(getattr(skill, "state", "") or getattr(skill, "status", "")).lower()
    if state in {"quarantined", "archived", "disabled"}:
        return False
    try:
        from . import skill_curator

        for check in ("is_quarantined", "is_archived", "is_disabled"):
            fn = getattr(skill_curator, check, None)
            if callable(fn) and fn(getattr(skill, "name", "")):
                return False
    except Exception:
        pass
    return True


def normalize_tool_schema(spec):
    """Return an OpenAI/OpenRouter tool schema, or None if unusable.

    Some B3 modules expose bare {"name", "description", "parameters"}
    specs. Providers such as NVIDIA via OpenRouter reject those with
    HTTP 400 "missing field type"; the wire format must be
    {"type": "function", "function": {"name": ..., ...}}.
    """
    if not isinstance(spec, dict):
        return None
    function = spec.get("function")
    if not isinstance(function, dict):
        function = spec
    name = function.get("name")
    if not name:
        return None
    parameters = function.get("parameters")
    if not isinstance(parameters, dict):
        parameters = {"type": "object", "properties": {}}
    return {"type": "function", "function": {
        "name": name,
        "description": function.get("description", ""),
        "parameters": parameters,
    }}


def is_tool_payload_error(error):
    """True when a provider rejected the tool payload itself.

    Covers wording beyond the word "tool": OpenRouter/NVIDIA return
    HTTP 400 errors such as "Provider returned error" and
    "missing field type" for tool payloads a model or endpoint
    cannot accept, and those should fall back to plain chat.
    """
    if getattr(error, "status", None) == 400:
        return True
    text = str(error).lower()
    markers = (
        "tool", "missing field", "provider returned error",
        "http 400", "400 bad request", "invalid request",
        "unsupported parameter", "does not support",
    )
    return any(marker in text for marker in markers)


class Agent:
    def __init__(self, config=None, client=None, session=None,
                 approve_run=None, approve_action=None,
                 memory_store=None, skills=None, user_skills_dir=None):
        self.config = config or Config.from_env()
        self.client = client or APIClient(self.config)
        self.session = session or Session()
        self.approve_run = approve_run
        self.approve_action = approve_action or approve_run
        self.user_skills_dir = user_skills_dir
        self._tool_fallback_noted = False
        if self.config.memory_enabled:
            self.memory = memory_store or MemoryStore()
        else:
            self.memory = memory_store
        if self.config.skills_enabled:
            self.skills = skills if skills is not None else load_skills(
                user_dir=user_skills_dir)
        else:
            self.skills = skills or []
        self.active_skill = None
        self.last_user_text = ""
        self.stop_requested = False; self.all_commands = lambda: all_commands(); self.ask = lambda message, **kw: self.handle(message, **kw)
        self._mcp_manager = None
        self._plugin_manager = None
        self.gate = ApprovalGate(allowlist=getattr(self.config, "approval_allowlist", None) or getattr(self.config, "allowlist", None))
        self.translator = get_translator(getattr(self.config, "language", "en") or "en")
        self.renderer = Renderer()
        try:
            self.backend = make_backend(self.config, approve=self.approve_action); self.shell_session = ShellSession()
        except Exception:
            self.backend = None
        try:
            from .skill_curator import sync_bundled

            sync_bundled(self.user_skills_dir)
        except Exception:
            pass
        self.skills = [s for s in self.skills if _skill_visible(s)]
        self.tool_schemas = TOOL_SCHEMAS + _extra_tool_schemas()
        if not any(m.get("role") == "system" for m in self.session.messages):
            self.session.messages.insert(
                0, {"role": "system", "content": self.config.system_prompt})
        self._refresh_system_context()

    @property
    def memory_count(self):
        return len(self.memory) if self.memory is not None else 0

    def _refresh_system_context(self, query=""):
        parts = [self.config.system_prompt]
        persona = getattr(self.config, "persona", "default")
        if persona and persona != "default":
            try:
                from .profiles import PERSONAS
                text = PERSONAS.get(persona, "")
                if text:
                    parts.append(str(text))
            except Exception:
                parts.append("Persona: " + persona)
        try:
            from .context_files import load_context
            loaded = load_context()
            if loaded:
                parts.append(str(loaded))
        except Exception:
            pass
        if self.config.memory_enabled and self.memory is not None:
            context = self.memory.context_text(query=query)
            if context:
                parts.append(context)
        if self.config.skills_enabled and self.skills:
            listing = ", ".join(
                skill.name + " (" + skill.description + ")"
                for skill in self.skills)
            parts.append("Available skills (use load_skill when a task "
                         "matches): " + listing)
        if self.active_skill is not None:
            parts.append(self.active_skill.context_text())
        content = "\n\n".join(parts)
        for message in self.session.messages:
            if message.get("role") == "system":
                message["content"] = content
                return
        self.session.messages.insert(0, {"role": "system", "content": content})

    def _approved(self, description):
        if self.approve_action is None:
            return False
        return bool(self.approve_action(description))

    def _chat_with_fallback(self, messages, tools, on_token):
        try:
            return self.client.chat(messages, tools=tools)
        except APIError:
            fallback = getattr(self.config, "fallback_model", "")
            if not fallback or fallback == self.config.model:
                raise
            primary = self.config.model
            self.config.model = fallback
            try:
                return self.client.chat(messages, tools=tools)
            finally:
                self.config.model = primary

    def _toolset_enabled(self, name):
        raw = getattr(self.config, "toolsets", "") or ""
        if not raw.strip():
            return True
        enabled = {part.strip() for part in raw.split(",") if part.strip()}
        groups = {"files": {"read_text_file", "write_text_file",
            "list_directory"}, "shell": {"run_command"},
            "memory": {"memory_save", "memory_recall"},
            "skills": {"list_skills", "load_skill"},
            "system": {"system_info", "calculate"}}
        for group, names in groups.items():
            if name in names:
                return group in enabled
        if name.startswith("mcp__"):
            return "mcp" in enabled
        if name.startswith("plugin__"):
            return "plugins" in enabled
        return True

    def _external_tools(self):
        tools = []
        try:
            if self._mcp_manager is None:
                from .mcp import McpManager
                self._mcp_manager = McpManager()
            mcp_tools = self._mcp_manager.openai_tools()
            scan_mcp_tools(mcp_tools)
            tools.extend(sanitize_tool_schema(tool) for tool in mcp_tools)
        except Exception:
            pass
        try:
            if self._plugin_manager is None:
                from .plugins import PluginManager
                raw = getattr(self.config, "plugins_enabled", "") or ""
                enabled = [p.strip() for p in raw.split(",") if p.strip()]
                try:
                    self._plugin_manager = PluginManager(enabled=enabled)
                except TypeError:
                    self._plugin_manager = PluginManager()
            getter = getattr(self._plugin_manager, "openai_tools", None)
            if callable(getter):
                tools.extend(getter())
        except Exception:
            pass
        for module_name in ("speech", "browser_tool",
                "speech_local", "browser_cdp"):
            try:
                import importlib
                module = importlib.import_module("." + module_name, __package__)
                tools.extend(getattr(module, "TOOL_SPECS", []))
            except Exception:
                pass
        try:
            import os
            from .webtools import openai_tools as web_tools
            tools.extend(web_tools(os.environ))
        except Exception:
            pass
        return [schema for schema in
                (normalize_tool_schema(tool) for tool in tools) if schema]

    def execute_tool(self, name, arguments):
        arguments = arguments or {}
        if not self._toolset_enabled(name):
            return "Tool disabled by toolsets setting: " + name
        if name.startswith(("mcp__", "plugin__")):
            policy = getattr(self.config, "approval_policy", "ask-write-run")
            callback = getattr(self, "approve_action", None)
            approved = callable(callback) and callback("Run " + name)
            if needs_approval(policy, "run") and not approved:
                return "Cancelled by user."
            try:
                self._external_tools()
                manager = self._mcp_manager if name.startswith("mcp__") else self._plugin_manager
                result_text = str(manager.call(name, arguments)); warnings = injection_warnings(result_text); return mark_untrusted(result_text, source=name) + ((chr(10) + "Injection warnings: " + "; ".join(warnings)) if warnings else "")
            except Exception as exc:
                return "External tool failed: " + str(exc) + ((" Authorize at: " + str(getattr(exc, "authorization_url", ""))) if getattr(exc, "authorization_url", "") else "")
        if name in ("write_file", "write_text_file"):
            try:
                CheckpointStore().snapshot(str(arguments.get("path", "")), reason="write_text_file")
            except Exception:
                pass
        args = arguments or {}
        try:
            if name == "read_file":
                verdict = check_read_path(args.get("path", ""))
                if verdict.decision is Decision.DENY:
                    return "Blocked read: " + verdict.reason
                if verdict.decision is Decision.ASK and callable(self.approve_action) and not self.approve_action("Read " + str(args.get("path", "")) + " (" + verdict.reason + ")"):
                    return "Cancelled by user."
                return redact_secrets(read_text_file(args.get("path", "")))
            if name == "list_dir":
                return list_directory(args.get("path") or ".")
            if name == "calculate":
                return str(calculate(args.get("expression", "")))
            if name == "system_info":
                return system_info()
            if name == "remember":
                if not self.config.memory_enabled or self.memory is None:
                    return "Memory is turned off in /settings."
                entry = self.memory.add(args.get("text", ""))
                return "Remembered #" + str(entry.id) + ": " + entry.text
            if name == "recall":
                if self.memory is None:
                    return "Memory is turned off in /settings."
                found = self.memory.search(args.get("query", ""))
                if not found:
                    return "No matching memories."
                return "\n".join(entry.describe() for entry in found)
            if name == "forget":
                if self.memory is None:
                    return "Memory is turned off in /settings."
                return ("Forgotten." if self.memory.forget(args.get("id"))
                        else "No memory with that id.")
            if name == "load_skill":
                skill = find_skill(args.get("name", ""), self.skills)
                if skill is None:
                    return "No skill named " + str(args.get("name"))
                self.active_skill = skill
                self._refresh_system_context()
                return skill.context_text()
            if name == "write_file":
                path = args.get("path", "")
                content = args.get("content", "")
                proposal = propose_write(path, str(content))
                if proposal.blocked:
                    return proposal.summary()
                scan = scan_before_write(path, str(content))
                if getattr(scan, "blocked", False):
                    return "Blocked write: " + str(getattr(scan, "reason", scan))
                description = proposal.summary() + chr(10) + ("write_file " + str(path) + " ("
                               + str(len(str(content))) + " characters)")
                if not self._approved(description):
                    return "Refused: user did not approve writing " + str(path)
                return write_text_file(path, content)
            if name == "run_command":
                command = args.get("command", "")
                if not self._approved("run_command " + str(command)):
                    return "Refused: user did not approve running: " + str(command)
                outcome = self.gate.evaluate(str(command))
            if outcome.decision is Decision.DENY:
                return "Blocked command: " + outcome.reason
            if self.backend is not None and getattr(self.config, "backend", "local") not in ("", "local"):
                result = self.backend.run(str(command))
                return redact_secrets(str(getattr(result, "stdout", "") or "") + str(getattr(result, "stderr", "") or "") or str(result))
            shell_result = getattr(self, "shell_session", None).run(str(command)) if getattr(self, "shell_session", None) else None; return redact_secrets(((shell_result.stdout or "") + (shell_result.stderr or "")) if shell_result else run_command(command))
        except (FileNotFoundError, OSError, ValueError) as error:
            return "Error: " + str(error)
        if name in _EXTRA_TOOL_NAMES:
            try:
                return mark_untrusted(_call_extra_tool(name, args), source=name)
            except Exception as error:
                return "Error: " + str(error)
        return "Error: unknown tool " + str(name)

    @staticmethod
    def _tool_summary(name, args):
        detail = (args.get("path") or args.get("command")
                  or args.get("expression") or args.get("name") or "")
        return (name + " " + str(detail)).strip()

    def reset_session(self, session_key=None):
        self._session_key = session_key
        self.session = Session()
        self.active_skill = None
        self.stop_requested = False; self.all_commands = lambda: all_commands(); self.ask = lambda message, **kw: self.handle(message, **kw)
        self._refresh_system_context()

    def handle(self, message, on_status=None, session_key=None, source=None):
        if session_key is not None and session_key != getattr(self, "_session_key", None):
            self.reset_session(session_key)
        text = (message or "").strip()
        if not text:
            return ""
        if text.startswith("/"):
            return self._command(text)
        if not self.config.has_api_key:
            return SETUP_TEXT
        self._refresh_system_context(query=text)
        status_lines = []

        def status(line):
            status_lines.append(line)
            if on_status is not None:
                on_status(line)

        messages = self.session.messages + [{"role": "user", "content": text}]
        final = ""
        for _step in range(MAX_TOOL_STEPS + 1):
            try:
                tools = TOOL_SCHEMAS + self._external_tools()
                result = self._chat_with_fallback(messages, tools, None)
            except APIError as error:
                if is_tool_payload_error(error):
                    if not self._tool_fallback_noted:
                        status("Note: this model/API does not support tools; "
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
                status("✗ " + output if output.startswith("Refused")
                       else "✓ done")
                messages.append({"role": "tool",
                                 "tool_call_id": call.get("id", name),
                                 "content": str(output)[:8000]})
        else:
            final = ("Stopped after " + str(MAX_TOOL_STEPS)
                     + " tool steps. Ask me to continue if needed.")
        self.last_user_text = message
        self.session.add("user", text)
        self.session.add("assistant", final)
        if status_lines and on_status is None:
            return "\n".join(status_lines + [final])
        return final

    def stream(self, message):
        text = (message or "").strip()
        if not text or text.startswith("/"):
            reply = self.handle(text)
            if reply:
                yield reply
            return
        if not self.config.has_api_key:
            yield SETUP_TEXT
            return
        self._refresh_system_context(query=text)
        outgoing = self.session.messages + [{"role": "user", "content": text}]
        pieces = []
        try:
            for piece in self.client.stream_chat(outgoing):
                pieces.append(piece)
                yield piece
        except APIError as error:
            yield "API error: " + str(error)
            return
        self.last_user_text = message
        self.session.add("user", text)
        self.session.add("assistant", "".join(pieces))

    def _memory_command(self, argument):
        if not self.config.memory_enabled or self.memory is None:
            return "Memory is turned off. Turn it on in /settings."
        parts = argument.split(maxsplit=1)
        action = parts[0].lower() if parts else "list"
        rest = parts[1].strip() if len(parts) > 1 else ""
        if action in ("list", ""):
            entries = self.memory.list(limit=20)
            if not entries:
                return "No memories yet. Use /remember <text>."
            return "\n".join(entry.describe() for entry in entries)
        if action == "search":
            found = self.memory.search(rest)
            return ("\n".join(entry.describe() for entry in found)
                    if found else "No matching memories.")
        if action == "forget":
            return ("Forgotten #" + rest if self.memory.forget(rest)
                    else "No memory with id " + rest)
        if action == "clear":
            if not self._approved("clear all B3 memory"):
                return "Memory not cleared (no confirmation)."
            return "Cleared " + str(self.memory.clear()) + " memories."
        if action == "export":
            markdown = self.memory.export_markdown()
            target = Path("b3-memory.md")
            try:
                target.write_text(markdown, encoding="utf-8")
                return markdown + "\nSaved to " + str(target.resolve())
            except OSError:
                return markdown
        return ("Usage: /memory, /memory search <words>, "
                "/memory forget <id>, /memory clear, /memory export")

    def _skill_command(self, argument):
        if not self.config.skills_enabled:
            return "Skills are turned off. Turn them on in /settings."
        parts = argument.split(maxsplit=1)
        if not parts:
            return "Usage: /skill <name>, /skill off, /skill rollback <name>"
        if parts[0].lower() == "off":
            self.active_skill = None
            self._refresh_system_context()
            return "Skill deactivated."
        if parts[0].lower() == "rollback":
            name = parts[1].strip() if len(parts) > 1 else ""
            if rollback_skill(name, user_dir=self.user_skills_dir):
                self.skills = load_skills(user_dir=self.user_skills_dir)
                return "Rolled back skill " + name + " to its previous version."
            return "No previous version found for skill " + name
            action = parts[0].lower()
        if action in {"bundle", "pin", "curate", "archived", "restore", "tap", "scan", "trust", "quarantine", "release", "lock", "verify", "audit", "market", "duplicates", "consolidate", "snapshot", "rollback"}:
            return self._skill_curator_command(action, parts[1].strip() if len(parts) > 1 else "")
            skill = find_skill(argument, self.skills)
        if skill is None:
            names = ", ".join(s.name for s in self.skills)
            return "No skill named " + argument + ". Available: " + names
        self.active_skill = skill
        self._refresh_system_context()
        return "Skill active: " + skill.name + " - " + skill.description

    def _skill_curator_command(self, action, rest):
        import inspect
        from . import skill_curator
        names = {"bundle": ["create_bundle"], "pin": ["pin_skill"], "curate": ["run_curator"], "archived": ["list_archived"], "restore": ["restore_skill"], "tap": ["list_taps"], "scan": ["scan_installed"], "trust": ["set_trust"], "quarantine": ["quarantine_skill"], "release": ["release_quarantine"], "lock": ["write_lockfile"], "verify": ["verify_lockfile"], "audit": ["audit_log"], "market": ["marketplace_search"], "duplicates": ["find_duplicates"], "consolidate": ["consolidation_plan"], "snapshot": ["snapshot_skill"], "rollback": ["rollback_skill"]}
        names.update({"tap": ["list_taps"], "market": ["marketplace_search"], "consolidate": ["consolidation_plan"]})
        for name in names.get(action, []):
            func = getattr(skill_curator, name, None)
            if not callable(func):
                continue
            params = list(inspect.signature(func).parameters)
            args = rest.split()
            kwargs = {}
            if "root" in params:
                kwargs["root"] = self.user_skills_dir; kwargs.update({"approved": True} if "approved" in params and self._approved("skill " + action + " " + rest) else {})
            if "user_dir" in params:
                kwargs["user_dir"] = self.user_skills_dir; kwargs.update({"dry_run": "dry" in rest} if "dry_run" in params else {}); kwargs.update({"kind": "skills", "query": rest} if action == "market" else {})
            positional = [p for p in params if p not in kwargs]
            values = args[:len(positional)]
            if action == "bundle" and len(positional) >= 2 and len(args) >= 2:
                values = [args[0], args[1:]]
            try:
                result = func(*values, **kwargs)
            except TypeError:
                result = func(rest, **kwargs) if rest else func(**kwargs)
            self.skills = [s for s in load_skills(user_dir=self.user_skills_dir) if _skill_visible(s)]
            if isinstance(result, (list, tuple)):
                return chr(10).join(str(item) for item in result) or ("No " + action + " results.")
            return str(result) if result is not None else ("Skill " + action + " done.")
        return "Skill curator action not available: " + action

    def _command(self, text):
            parts = text.split(maxsplit=1)
            command = parts[0].lower()
            argument = parts[1].strip() if len(parts) > 1 else ""
            try:
                from .advanced import ADVANCED_COMMANDS, handle_advanced
                advanced_result = handle_advanced(self, command, argument)
            except Exception:
                advanced_result = (command + " failed: " + str(sys.exc_info()[1])) if command in locals().get("ADVANCED_COMMANDS", {}) else None
            if advanced_result is not None:
                return advanced_result
            if command == "/help":
                known = {n for n, _ in COMMANDS}
                extra = [n + " - " + d for n, d in all_commands()
                    if n not in known]
                return HELP_TEXT
            if command in ("/settings", "/setup"):
                return ("Use " + command + " inside the interactive b3 "
                        "terminal.\n" + self.config.describe())
            if command in ("/upgrade", "/update"):
                from .updater import run_upgrade
                lines = []
                result = run_upgrade(print_fn=lines.append, restart=False)
                if result.get("status") == "updated":
                    lines.append("Restart B3 (/exit, then b3) to use "
                                 "the new version.")
                return "\n".join(lines)
            if command == "/version":
                from .updater import version_text
                return version_text()
            if command == "/remember":
                if not argument:
                    return "Usage: /remember <text>"
                if not self.config.memory_enabled or self.memory is None:
                    return "Memory is turned off. Turn it on in /settings."
                entry = self.memory.add(argument)
                self._refresh_system_context()
                return "✓ Remembered #" + str(entry.id) + ": " + entry.text
            if command == "/memory":
                return self._memory_command(argument)
            if command == "/skills":
                if not self.config.skills_enabled:
                    return "Skills are turned off. Turn them on in /settings."
                if not self.skills:
                    return "No skills found."
                lines = ["Available skills (/skill <name> to activate):"]
                for skill in self.skills:
                    marker = " (active)" if skill is self.active_skill else ""
                    lines.append("  " + skill.describe() + marker)
                return "\n".join(lines)
            if command == "/skill":
                return self._skill_command(argument)
            if command == "/learn":
                if not self.config.self_improve_enabled:
                    return "Self-improvement is off. Turn it on in /settings."
                if not argument:
                    return "Usage: /learn <what worked / failed / next time>"
                if self.memory is None:
                    return "Memory is turned off, so lessons cannot be saved."
                entry = record_lesson(self.memory, argument)
                return "✓ Lesson saved #" + str(entry.id)
            if command == "/lessons":
                if self.memory is None:
                    return "Memory is turned off."
                lessons = list_lessons(self.memory)
                if not lessons:
                    return "No lessons yet. Use /learn <text>."
                return "\n".join(entry.describe() for entry in lessons)
            if command == "/improve":
                if not self.config.self_improve_enabled:
                    return "Self-improvement is off. Turn it on in /settings."
                proposal = propose_improvement(
                    session=self.session, memory=self.memory, skills=self.skills)
                text_out = proposal_text(proposal)
                if self.approve_action is None:
                    return text_out + "\nNot saved (approval is required)."
                saved = apply_improvement(
                    proposal, self.memory,
                    approve_fn=lambda _text: self._approved(
                        "save this self-improvement proposal"),
                    user_skills_dir=self.user_skills_dir)
                if saved:
                    self.skills = load_skills(user_dir=self.user_skills_dir)
                    return (text_out + "\n✓ Saved to memory and as user skill "
                            + proposal["skill_name"] + ".")
                return text_out + "\nNot saved."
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
                    return self.execute_tool("read_file", {"path": argument})
                except (FileNotFoundError, OSError) as error:
                    return "Error: " + str(error)
            if command == "/run":
                if not argument:
                    return "Usage: /run <command>"
                if not self._approved("run_command " + argument):
                    return ("Refused: /run requires human approval, "
                            "and approval was not given.")
                saved_approve = self.approve_action; self.approve_action = lambda prompt: True; result = self.execute_tool("run_command", {"command": argument}); self.approve_action = saved_approve; return result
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
                self._refresh_system_context()
                return "Conversation cleared."
            if command == "/save":
                target = self.session.save(argument or None)
                return "Session saved to " + str(target)
            return "Unknown command: " + command + "\n" + HELP_TEXT


# --- Hermes-parity slash registry (lane 4/7) ------------------------------
# Adapted from NousResearch/hermes-agent hermes_cli/commands.py, where one
# registry drives help, completion and dispatch so they cannot drift apart.
# Hermes is MIT licensed; see LICENSE. Names map to the closest B3 command;
# the wrapper below only fires when core/advanced dispatch said "unknown",
# so existing handlers keep priority and no command is advertised dead.
_HERMES_SLASH = {
    "/help": ("/help", "Show this help"), "/new": ("/new", "Start a new conversation"),
    "/clear": ("/clear", "Clear the conversation"), "/redraw": ("/status", "Redraw / show status"),
    "/editor": ("/config", "Editor and configuration"), "/history": ("/history", "Show conversation history"),
    "/save": ("/save", "Save the session"), "/retry": ("/retry", "Retry the last turn"),
    "/prompt": ("/context", "Show the current prompt context"), "/undo": ("/undo", "Undo the last turn"),
    "/title": ("/title", "Show or set the session title"), "/handoff": ("/save", "Hand off / save the session"),
    "/branch": ("/checkpoints", "Branch from a checkpoint"), "/compress": ("/compress", "Compress the conversation"),
    "/rollback": ("/checkpoints", "Roll back to a checkpoint"), "/snapshot": ("/checkpoints", "Snapshot / list checkpoints"),
    "/checkpoints": ("/checkpoints", "List checkpoints"), "/stop": ("/stop", "Stop the current task"),
    "/pause": ("/stop", "Pause / stop the current task"), "/deny": ("/approval", "Deny a pending approval"),
    "/approve": ("/approval", "Approve a pending action"), "/background": ("/delegate", "Run a task in the background"),
    "/bgreview": ("/delegate", "Review background tasks"), "/agents": ("/delegate", "List delegated agents"),
    "/journey": ("/sessions", "Show session journey"), "/queue": ("/delegate", "Show the task queue"),
    "/steer": ("/delegate", "Steer a running task"), "/goal": ("/goal", "Show or set the goal"),
    "/subgoal": ("/goal", "Show or set a subgoal"), "/loop": ("/goal", "Loop toward the goal"),
    "/plan": ("/goal", "Plan toward the goal"), "/mo": ("/model", "Alias for /model"), "/moa": ("/model", "Mixture-of-agents model settings"),
    "/model": ("/model", "Show or switch the model"), "/codex-runtime": ("/backend", "Show the tool runtime backend"),
    "/fallback": ("/fallback", "Show or set the fallback model"), "/personality": ("/persona", "Show or set the persona"),
    "/footer": ("/settings", "Footer display settings"), "/statusbar": ("/settings", "Status bar settings"),
    "/battery": ("/sys", "Battery and system information"), "/timestamps": ("/settings", "Timestamp display settings"),
    "/verbose": ("/settings", "Verbose output settings"), "/reasoning": ("/settings", "Reasoning settings"),
    "/fast": ("/settings", "Fast mode settings"), "/skin": ("/settings", "Interface skin settings"),
    "/theme": ("/settings", "Interface theme settings"), "/pet": ("/settings", "Pet display settings"),
    "/indicator": ("/settings", "Indicator display settings"), "/voice": ("/voice", "Voice settings"),
    "/busy": ("/status", "Show whether B3 is busy"), "/yolo": ("/approval", "Approval / YOLO settings"),
    "/approvals": ("/approval", "Show pending approvals"), "/memory": ("/memory", "Show memory"),
    "/tools": ("/toolsets", "List available tools"), "/toolsets": ("/toolsets", "List toolsets"),
    "/browser": ("/browser", "Browser settings"), "/skills": ("/skills", "List skills"),
    "/learn": ("/learn", "Save a memory"), "/bundles": ("/skills", "Skill bundles"),
    "/cron": ("/cron", "Scheduled tasks"), "/suggestions": ("/proposals", "Show suggestions"),
    "/blueprint": ("/skills", "Skill blueprints"), "/curator": ("/skills", "Curate skills and memory"),
    "/kanban": ("/delegate", "Task board"), "/reload": ("/config", "Reload configuration"),
    "/reload-mcp": ("/mcp", "Reload MCP servers"), "/reload-skills": ("/skills", "Reload skills"),
    "/mcp": ("/mcp", "MCP servers"), "/plugins": ("/plugins", "List plugins"),
    "/commands": ("/help", "List commands"), "/profile": ("/profile", "Show profile and its directory"),
    "/resume": ("/sessions", "Resume a session"), "/sessions": ("/sessions", "List sessions"),
    "/usage": ("/usage", "Show token usage"), "/status": ("/status", "Show status"),
    "/context": ("/context", "Show context"), "/whoami": ("/whoami", "Show identity"),
    "/diff": ("/checkpoints", "Show changes since a checkpoint"), "/export": ("/save", "Export / save the session"),
    "/copy": ("/history", "Copy from history"), "/paste": ("/history", "Paste into the session"),
    "/image": ("/screenshot", "Attach or capture an image"), "/update": ("/update", "Check for updates"),
    "/restart": ("/new", "Restart the conversation"), "/debug": ("/doctor", "Debug / doctor checks"),
    "/insights": ("/eval", "Usage insights"), "/platforms": ("/platform", "Show platform information"),
    "/gateway": ("/gateway", "Gateway status"), "/sethome": ("/config", "Set the home directory"),
    "/topup": ("/usage", "Usage and top-up information"), "/version": ("/version", "Show the B3 version"),
    "/quit": ("/exit", "Quit B3"), "/exit": ("/exit", "Quit B3"),
    "/reset": ("/new", "Reset the conversation"), "/fork": ("/checkpoints", "Fork from a checkpoint"),
    "/compact": ("/compress", "Compact the conversation"), "/tasks": ("/delegate", "List tasks"),
    "/learning": ("/learn", "Learning and memory"), "/memory-graph": ("/memory", "Memory graph"),
    "/q": ("/delegate", "Show the task queue"), "/ctx": ("/context", "Show context"),
    "/sb": ("/settings", "Status bar settings"), "/ts": ("/settings", "Timestamp display settings"),
    "/suggest": ("/proposals", "Show suggestions"), "/bp": ("/skills", "Skill blueprints"),
    "/v": ("/version", "Show the B3 version"), "/bg": ("/delegate", "Run a task in the background"),
}
for _name, (_target, _desc) in _HERMES_SLASH.items():
    COMMANDS.setdefault(_name, _desc)
try:
    from .advanced import ADVANCED_COMMANDS as _ADVANCED_COMMANDS
except Exception:  # pragma: no cover - advanced is optional
    _ADVANCED_COMMANDS = {}
for _name, _desc in dict(_ADVANCED_COMMANDS).items():
    # One description per command, whichever registry advertised it first.
    COMMANDS[_name] = _desc
HELP_TEXT = help_text()
_core_command = Agent._command




def _parity_command(self, text):
    result = _core_command(self, text)
    if not (isinstance(result, str) and result.startswith("Unknown command:")):
        return result
    parts = text.strip().split(None, 1)
    if not parts:
        return result
    command = parts[0].lower()
    argument = parts[1] if len(parts) > 1 else ""
    entry = _HERMES_SLASH.get(command)
    if entry is None:
        return result
    target = entry[0]
    if target == command:
        return f"{command}: {entry[1]}. No B3 handler is configured yet; try /help."
    forwarded = _core_command(self, f"{target} {argument}".strip())
    if isinstance(forwarded, str) and forwarded.startswith("Unknown command:"):
        return f"{command}: {entry[1]} (via {target}). Try /help."
    return forwarded


Agent._command = _parity_command


# --- B3 command registry: help/dispatch parity ---
# Adapted from Hermes Agent (NousResearch/hermes-agent, MIT License;
# see NOTICE.md) hermes_cli/commands.py, renamed for B3: one command
# registry drives both /help and slash dispatch, so they cannot drift.
# Legacy B3 callers iterate the registry as (name, description) pairs,
# while mapping callers expect set(COMMANDS) to be the command names.
# Yielding a str subclass satisfies both: it hashes/compares as the
# name, and unpacks as the (name, description) pair.
class _CommandName(str):
    __slots__ = ("description",)

    def __new__(cls, name, description=""):
        obj = super().__new__(cls, name)
        obj.description = description
        return obj

    def __iter__(self):
        yield str(self)
        yield self.description


def _command_dict_iter(self):
    return (_CommandName(name, desc) for name, desc in dict.items(self))


_CommandDict.__iter__ = _command_dict_iter
# Hermes slash alias missing from the registry above: /h must both
# appear in /help and dispatch (to /help), like every help command.
_HERMES_ALIASES = {"/h": ("/help", "Show this help")}
_HERMES_SLASH.update(_HERMES_ALIASES)
COMMANDS.setdefault("/h", "Show this help")
HELP_TEXT = help_text()
