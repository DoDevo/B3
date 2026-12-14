"""Agent Client Protocol (ACP) style server for B3, stdlib only.

Editors that speak ACP launch an agent as a subprocess and exchange
newline-delimited JSON-RPC 2.0 messages over its stdin/stdout.  This
module implements that shape for B3:

* ``initialize`` / ``authenticate`` handshake with honest capabilities
* ``session/new``, ``session/list``, ``session/close``, ``session/resume``
* ``session/prompt`` with ``session/update`` notifications streamed back
  (message chunks, thought chunks, tool calls and tool call updates)
* ``session/cancel`` notifications and ``session/set_mode`` /
  ``session/set_config_option`` / ``session/set_model``
* tool approvals bridged to the editor through the client method
  ``session/request_permission`` (allow once / always / reject)

Nothing here copies another implementation: the wire shapes follow the
public ACP method names, and the code is written against B3's own
``Agent.handle(message, on_status=...)`` / ``approve_action`` interface.

Run it with ``python -m b3_agent.acp`` (add ``--mock`` for an offline
echo agent used by editors' smoke tests and by ``tests/test_acp_lsp.py``).
Stdout is reserved for protocol frames; diagnostics go to stderr.
"""

from __future__ import annotations

import argparse
import inspect
import json
import os
import sys
import threading
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Dict, List, Optional

PROTOCOL_VERSION = 1

MODES = [
    {"id": "default", "name": "Default",
     "description": "Tools run after editor approval where B3 requires it."},
    {"id": "readonly", "name": "Read only",
     "description": "Every tool approval is denied automatically."},
    {"id": "plan", "name": "Plan",
     "description": "Discuss a plan; tool approvals are denied."},
]

AVAILABLE_COMMANDS = [
    {"name": "help", "description": "Show B3 commands"},
    {"name": "status", "description": "Show session and model status"},
    {"name": "model", "description": "Show or switch the model",
     "input": {"hint": "provider/model"}},
    {"name": "clear", "description": "Clear the conversation"},
    {"name": "compact", "description": "Compress conversation context"},
    {"name": "tools", "description": "List available tools"},
]

PERMISSION_OPTIONS = [
    {"optionId": "allow_once", "name": "Allow once", "kind": "allow_once"},
    {"optionId": "allow_always", "name": "Always allow this action",
     "kind": "allow_always"},
    {"optionId": "reject_once", "name": "Reject", "kind": "reject_once"},
]


class AcpError(Exception):
    """JSON-RPC error with a protocol error code."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def prompt_text(blocks: Any) -> str:
    """Flatten ACP prompt content blocks into one B3 message string."""
    if isinstance(blocks, str):
        return blocks
    parts: List[str] = []
    for block in blocks or []:
        if not isinstance(block, dict):
            parts.append(str(block))
            continue
        kind = block.get("type", "text")
        if kind == "text":
            parts.append(str(block.get("text", "")))
        elif kind == "resource":
            resource = block.get("resource") or {}
            text = resource.get("text")
            if text:
                uri = resource.get("uri", "embedded resource")
                parts.append(f"[Resource: {uri}]\n{text}")
        elif kind == "resource_link":
            name = block.get("name") or block.get("uri", "")
            parts.append(f"[Linked resource: {name} ({block.get('uri', '')})]")
        elif kind in ("image", "audio"):
            parts.append(f"[{kind} content omitted: B3 ACP does not "
                         f"advertise {kind} prompt support]")
        elif block.get("text"):
            parts.append(str(block["text"]))
    return "\n".join(p for p in parts if p).strip()


def tool_kind(description: str) -> str:
    """Best-effort ACP tool kind from B3's approval description."""
    text = description.lower()
    if any(w in text for w in ("write", "create file", "save")):
        return "edit"
    if any(w in text for w in ("edit", "replace", "patch", "delete file")):
        return "edit"
    if any(w in text for w in ("read", "open file", "list_dir", "list dir")):
        return "read"
    if any(w in text for w in ("search", "grep", "find")):
        return "search"
    if any(w in text for w in ("fetch", "http", "download", "web")):
        return "fetch"
    if any(w in text for w in ("run", "shell", "command", "exec")):
        return "execute"
    return "other"


@dataclass
class AcpSession:
    session_id: str
    cwd: str
    agent: Any = None
    mode: str = "default"
    title: str = ""
    created_at: str = field(default_factory=_now)
    updated_at: str = field(default_factory=_now)
    cancelled: bool = False
    busy: bool = False
    tool_counter: int = 0
    last_tool_id: str = ""
    always_allowed: set = field(default_factory=set)
    mcp_servers: List[Any] = field(default_factory=list)

    def modes_payload(self) -> Dict[str, Any]:
        return {"currentModeId": self.mode, "availableModes": MODES}

    def config_options(self) -> List[Dict[str, Any]]:
        return [{
            "id": "mode", "name": "Mode", "type": "select",
            "currentValue": self.mode,
            "options": [{"value": m["id"], "name": m["name"]} for m in MODES],
        }]


class EchoAgent:
    """Offline mock agent: echoes prompts, asks approval on demand."""

    def __init__(self, approve_action=None):
        self.approve_action = approve_action or (lambda description: False)

    def handle(self, message, on_status=None, session_key=None):
        if on_status:
            on_status("\u2699 echo")
        if message.startswith("approve:"):
            description = message[len("approve:"):].strip() or "mock action"
            allowed = self.approve_action(description)
            if on_status:
                on_status("\u2713 echo" if allowed else "\u2717 echo")
            return "approved: " + description if allowed else "denied: " + description
        if on_status:
            on_status("\u2713 echo")
        return "Echo: " + message


def _default_factory(approve, cwd, session_id):
    """Build a real B3 agent; imported lazily to keep this module light."""
    if cwd and os.path.isdir(cwd):
        try:
            os.chdir(cwd)
        except OSError:
            pass
    from .agent import Agent
    return Agent(approve_action=approve)


def _call_factory(factory, approve, cwd, session_id):
    """Accept factories taking (approve, cwd, session_id) or just approve."""
    try:
        params = [p for p in inspect.signature(factory).parameters.values()
                  if p.kind in (p.POSITIONAL_ONLY, p.POSITIONAL_OR_KEYWORD)]
        count = len(params)
    except (TypeError, ValueError):
        count = 3
    if count >= 3:
        return factory(approve, cwd, session_id)
    if count == 2:
        return factory(approve, cwd)
    if count == 1:
        return factory(approve)
    return factory()


class AcpServer:
    """One ACP connection: sessions, prompts, approvals, stdio peer."""

    def __init__(self, agent_factory=None, send=None, client_request=None,
                 permission_timeout: float = 300.0, version: str = ""):
        self.agent_factory = agent_factory or _default_factory
        self._send = send  # callable(dict) for notifications/requests
        self._client_request = client_request  # callable(method, params)->result
        self.permission_timeout = permission_timeout
        self.version = version or self._package_version()
        self.sessions: Dict[str, AcpSession] = {}
        self.client_capabilities: Dict[str, Any] = {}
        self._write_lock = threading.Lock()
        self._pending: Dict[Any, Any] = {}
        self._early: Dict[Any, Any] = {}
        self._request_counter = 0
        self._serving = False
        self._closed = False
        self._out = None

    @staticmethod
    def _package_version() -> str:
        try:
            from . import __version__
            return str(__version__)
        except Exception:
            return "0.2.0"

    # -- transport ------------------------------------------------------
    def _emit(self, message: Dict[str, Any]) -> None:
        if self._out is not None:
            line = json.dumps(message, ensure_ascii=False)
            with self._write_lock:
                self._out.write(line + "\n")
                self._out.flush()
        elif self._send is not None:
            self._send(message)

    def notify(self, method: str, params: Dict[str, Any]) -> None:
        self._emit({"jsonrpc": "2.0", "method": method, "params": params})

    def session_update(self, session_id: str, update: Dict[str, Any]) -> None:
        self.notify("session/update",
                    {"sessionId": session_id, "update": update})

    def request_client(self, method: str, params: Dict[str, Any]) -> Any:
        """Send a request to the editor and wait for its response."""
        if self._client_request is not None:
            return self._client_request(method, params)
        if not self._serving:
            raise RuntimeError("no editor connection for client request")
        with self._write_lock:
            self._request_counter += 1
            request_id = f"b3-{self._request_counter}"
        box: Dict[str, Any] = {}
        event = threading.Event()
        early = self._early.pop(request_id, None)
        if early is not None:
            return self._unwrap(early)
        self._pending[request_id] = (event, box)
        self._emit({"jsonrpc": "2.0", "id": request_id,
                    "method": method, "params": params})
        if not event.wait(self.permission_timeout):
            self._pending.pop(request_id, None)
            raise TimeoutError(f"editor did not answer {method}")
        return self._unwrap(box.get("message") or {})

    @staticmethod
    def _unwrap(message: Dict[str, Any]) -> Any:
        if "error" in message:
            error = message.get("error") or {}
            raise RuntimeError(str(error.get("message", "client error")))
        return message.get("result")

    def serve(self, stdin=None, stdout=None) -> int:
        """Serve newline-delimited JSON-RPC until EOF.

        Requests run on worker threads so a ``session/prompt`` that is
        waiting on a permission answer does not block the reader from
        delivering that answer, or a ``session/cancel`` notification.
        """
        stdin = stdin if stdin is not None else sys.stdin
        self._out = stdout if stdout is not None else sys.stdout
        self._serving = True
        workers: List[threading.Thread] = []
        try:
            for raw in stdin:
                line = raw.strip()
                if not line:
                    continue
                try:
                    message = json.loads(line)
                except ValueError:
                    self._emit({"jsonrpc": "2.0", "id": None, "error": {
                        "code": -32700, "message": "Parse error"}})
                    continue
                if not isinstance(message, dict):
                    continue
                if "method" not in message and "id" in message:
                    pending = self._pending.pop(message["id"], None)
                    if pending is None:
                        self._early[message["id"]] = message
                    else:
                        event, box = pending
                        box["message"] = message
                        event.set()
                    continue
                if "id" not in message:  # notification, handle inline
                    self.handle_message(message)
                    continue
                worker = threading.Thread(
                    target=self._serve_request, args=(message,), daemon=True)
                workers.append(worker)
                worker.start()
        finally:
            self._closed = True
            for event, box in list(self._pending.values()):
                box["message"] = {"error": {"message": "connection closed"}}
                event.set()
            self._pending.clear()
            for worker in workers:
                worker.join(timeout=10)
            self._serving = False
            self._out = None
        return 0

    def _serve_request(self, message: Dict[str, Any]) -> None:
        response = self.handle_message(message)
        if response is not None:
            self._emit(response)

    # -- approvals --------------------------------------------------------
    def request_tool_approval(self, session: AcpSession,
                              description: str) -> bool:
        """Ask the editor; deny on cancel, readonly/plan, or any failure."""
        if session.cancelled or session.mode in ("readonly", "plan"):
            return False
        if description in session.always_allowed:
            return True
        session.tool_counter += 1
        tool_id = f"tool-{session.tool_counter}"
        session.last_tool_id = tool_id
        self.session_update(session.session_id, {
            "sessionUpdate": "tool_call", "toolCallId": tool_id,
            "title": description, "kind": tool_kind(description),
            "status": "pending", "rawInput": {"description": description},
        })
        try:
            result = self.request_client("session/request_permission", {
                "sessionId": session.session_id,
                "toolCall": {
                    "toolCallId": tool_id, "title": description,
                    "kind": tool_kind(description), "status": "pending",
                    "rawInput": {"description": description},
                },
                "options": PERMISSION_OPTIONS,
            })
        except Exception as exc:  # no editor, timeout, client error: deny
            print(f"b3 acp: permission denied ({exc})", file=sys.stderr)
            return False
        outcome = result.get("outcome") if isinstance(result, dict) else result
        if outcome is True:
            return True
        if not isinstance(outcome, dict):
            return False
        if outcome.get("outcome") != "selected":
            return False
        option = outcome.get("optionId", "")
        if option == "allow_always":
            session.always_allowed.add(description)
            return True
        return option == "allow_once"

    # -- dispatch ----------------------------------------------------------
    def handle_message(self, message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """Handle one JSON-RPC message; returns a response or None."""
        method = message.get("method", "")
        params = message.get("params") or {}
        if not isinstance(params, dict):
            params = {}
        request_id = message.get("id")
        try:
            result = self._dispatch(method, params)
        except AcpError as exc:
            if request_id is None:
                return None
            return {"jsonrpc": "2.0", "id": request_id, "error": {
                "code": exc.code, "message": exc.message}}
        except Exception as exc:
            if request_id is None:
                print(f"b3 acp: {method} failed: {exc}", file=sys.stderr)
                return None
            return {"jsonrpc": "2.0", "id": request_id, "error": {
                "code": -32603, "message": str(exc)}}
        if request_id is None:
            return None
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def _dispatch(self, method: str, params: Dict[str, Any]) -> Any:
        handler = {
            "initialize": self._initialize,
            "authenticate": lambda p: {},
            "ping": lambda p: {},
            "session/new": self._session_new,
            "session/list": self._session_list,
            "session/close": self._session_close,
            "session/resume": self._session_resume,
            "session/prompt": self._session_prompt,
            "session/cancel": self._session_cancel,
            "session/set_mode": self._session_set_mode,
            "session/set_config_option": self._session_set_config,
            "session/set_model": self._session_set_model,
        }.get(method)
        if handler is None:
            raise AcpError(-32601, f"Method not found: {method}")
        return handler(params)

    def _initialize(self, params):
        self.client_capabilities = params.get("clientCapabilities") or {}
        try:
            client_version = int(params.get("protocolVersion") or PROTOCOL_VERSION)
        except (TypeError, ValueError):
            client_version = PROTOCOL_VERSION
        return {
            "protocolVersion": min(client_version, PROTOCOL_VERSION),
            "agentCapabilities": {
                "loadSession": False,
                "promptCapabilities": {
                    "image": False, "audio": False, "embeddedContext": True,
                },
                "mcpCapabilities": {"http": False, "sse": False},
                "sessionCapabilities": {"close": {}, "list": {}, "resume": {}},
            },
            "agentInfo": {"name": "b3", "title": "B3", "version": self.version},
            "authMethods": [],
        }

    def _get_session(self, params) -> AcpSession:
        session_id = params.get("sessionId") or ""
        session = self.sessions.get(session_id)
        if session is None:
            raise AcpError(-32602, f"Unknown session: {session_id}")
        return session

    def _session_new(self, params):
        cwd = params.get("cwd") or os.getcwd()
        if not os.path.isabs(cwd):
            raise AcpError(-32602, "session/new requires an absolute cwd")
        session = AcpSession(session_id=uuid.uuid4().hex, cwd=cwd,
                             mcp_servers=params.get("mcpServers") or [])
        approve = lambda description: self.request_tool_approval(session, description)
        session.agent = _call_factory(self.agent_factory, approve, cwd,
                                      session.session_id)
        self.sessions[session.session_id] = session
        self.session_update(session.session_id, {
            "sessionUpdate": "available_commands_update",
            "availableCommands": AVAILABLE_COMMANDS,
        })
        result = {"sessionId": session.session_id,
                  "modes": session.modes_payload(),
                  "configOptions": session.config_options()}
        model = getattr(getattr(session.agent, "config", None), "model", "")
        if model:
            result["models"] = {
                "currentModelId": str(model),
                "availableModels": [{"modelId": str(model), "name": str(model)}],
            }
        return result

    def _session_list(self, params):
        return {"sessions": [{
            "sessionId": s.session_id, "cwd": s.cwd,
            "title": s.title or "B3 session", "updatedAt": s.updated_at,
        } for s in self.sessions.values()]}

    def _session_close(self, params):
        session = self._get_session(params)
        session.cancelled = True
        self.sessions.pop(session.session_id, None)
        return {}

    def _session_resume(self, params):
        session = self._get_session(params)
        session.cancelled = False
        return {"modes": session.modes_payload(),
                "configOptions": session.config_options()}

    def _session_cancel(self, params):
        session = self.sessions.get(params.get("sessionId") or "")
        if session is not None:
            session.cancelled = True
        return {}

    def _session_set_mode(self, params):
        session = self._get_session(params)
        mode = params.get("modeId") or ""
        if mode not in {m["id"] for m in MODES}:
            raise AcpError(-32602, f"Unknown mode: {mode}")
        session.mode = mode
        self.session_update(session.session_id, {
            "sessionUpdate": "current_mode_update", "currentModeId": mode})
        return {}

    def _session_set_config(self, params):
        session = self._get_session(params)
        if params.get("configId") != "mode":
            raise AcpError(-32602, "Only the mode config option is supported")
        self._session_set_mode({"sessionId": session.session_id,
                                "modeId": params.get("value")})
        return {"configOptions": session.config_options()}

    def _session_set_model(self, params):
        session = self._get_session(params)
        model = params.get("modelId") or ""
        config = getattr(session.agent, "config", None)
        if config is None or not hasattr(config, "model"):
            raise AcpError(-32602, "This agent does not expose a model setting")
        config.model = model
        return {}

    def _status_update(self, session: AcpSession, line: str) -> None:
        line = str(line).strip()
        if not line:
            return
        if line.startswith("\u2699"):
            session.tool_counter += 1
            session.last_tool_id = f"tool-{session.tool_counter}"
            title = line[1:].strip() or "tool"
            self.session_update(session.session_id, {
                "sessionUpdate": "tool_call",
                "toolCallId": session.last_tool_id, "title": title,
                "kind": tool_kind(title), "status": "in_progress"})
        elif line[:1] in ("\u2713", "\u2717") and session.last_tool_id:
            self.session_update(session.session_id, {
                "sessionUpdate": "tool_call_update",
                "toolCallId": session.last_tool_id,
                "status": "completed" if line[0] == "\u2713" else "failed"})
        else:
            self.session_update(session.session_id, {
                "sessionUpdate": "agent_thought_chunk",
                "content": {"type": "text", "text": line}})

    def _session_prompt(self, params):
        session = self._get_session(params)
        if session.busy:
            raise AcpError(-32000, "Session already has a prompt in progress")
        text = prompt_text(params.get("prompt"))
        if not text:
            raise AcpError(-32602, "session/prompt requires prompt content")
        session.cancelled = False
        session.busy = True
        session.updated_at = _now()
        if not session.title:
            session.title = text.splitlines()[0][:80]
        try:
            reply = session.agent.handle(
                text,
                on_status=lambda line: self._status_update(session, line),
                session_key=session.session_id)
        finally:
            session.busy = False
            session.updated_at = _now()
        if session.cancelled:
            return {"stopReason": "cancelled"}
        reply = "" if reply is None else str(reply)
        if reply:
            self.session_update(session.session_id, {
                "sessionUpdate": "agent_message_chunk",
                "content": {"type": "text", "text": reply}})
        result: Dict[str, Any] = {"stopReason": "end_turn"}
        usage = getattr(getattr(session.agent, "session", None),
                        "usage_text", "")
        if usage:
            result["_meta"] = {"b3Usage": str(usage)}
        return result


def run_acp_server(agent_factory=None, stdin=None, stdout=None,
                   mock: bool = False) -> int:
    """Entry point used by a future ``b3 acp`` subcommand."""
    if mock:
        agent_factory = lambda approve: EchoAgent(approve_action=approve)
    return AcpServer(agent_factory=agent_factory).serve(stdin, stdout)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(
        prog="b3 acp", description="Serve B3 to editors over ACP (stdio).")
    parser.add_argument("--mock", action="store_true",
                        help="use the offline echo agent instead of B3")
    parser.add_argument("--cwd", default="",
                        help="workspace directory to start in")
    args = parser.parse_args(argv)
    if args.cwd:
        os.chdir(args.cwd)
    return run_acp_server(mock=args.mock)


if __name__ == "__main__":
    raise SystemExit(main())

__all__ = ["AcpError", "AcpServer", "AcpSession", "EchoAgent",
           "prompt_text", "run_acp_server", "tool_kind", "main"]


# --- ACP session/load (Hermes parity): resume + replay history as
# session/update notifications before returning. Original B3 code.
def _acp_session_load(self, params):
    result = self._session_resume(params)
    session_id = params.get('sessionId') or params.get('session_id')
    session = self.sessions.get(session_id) if hasattr(self, 'sessions') else None
    agent = getattr(session, 'agent', None) if session else None
    history = getattr(agent, 'history', None) or getattr(agent, 'messages', None) or []
    for item in history:
        if isinstance(item, dict):
            role = item.get('role') or 'assistant'
            text = item.get('content') or item.get('text') or ''
        else:
            role = getattr(item, 'role', 'assistant')
            text = getattr(item, 'content', '') or getattr(item, 'text', '')
        if not isinstance(text, str) or not text:
            continue
        kind = 'user_message_chunk' if role == 'user' else 'agent_message_chunk'
        self.session_update(session_id, {
            'sessionUpdate': kind, 'content': {'type': 'text', 'text': text}})
    return result
_orig_acp_handle = lambda self, method, params=None: self._dispatch(method, params or {})
def _acp_handle_request(self, method, params):
    if method == 'session/load':
        return _acp_session_load(self, params or {})
    result = _orig_acp_handle(self, method, params)
    if method == 'initialize' and isinstance(result, dict):
        caps = result.get('agentCapabilities')
        if isinstance(caps, dict):
            caps['loadSession'] = True
    return result
AcpServer._session_load = _acp_session_load
AcpServer.handle_request = _acp_handle_request
