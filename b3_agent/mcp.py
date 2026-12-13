"""Model Context Protocol (MCP) client for B3 over stdio JSON-RPC.

Original B3 implementation by MD BIPLOB HOSSAIN. Servers are configured in
``mcp.json`` inside the user data directory, for example::

    {"servers": {"files": {"command": "my-mcp-server", "args": ["--root", "."],
                            "env": {"TOKEN": "${MY_TOKEN}"}, "enabled": true}}}

``mcpServers`` is accepted as an alias for ``servers``. With no config MCP
is simply off. Tools are exposed to the agent as ``mcp__<server>__<tool>``.
Every tool call may pass through an approval hook
``approve(server, tool, arguments) -> bool``; a hook that returns a falsy
value (or raises) blocks the call before anything is sent to the server.
Stdlib only.
"""
from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .mcp_http import transport_from_config
from .platform_detect import data_dir

PROTOCOL_VERSION = "2024-11-05"
ApprovalHook = Callable[[str, str, Dict[str, Any]], bool]


def load_mcp_config(root: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    """Enabled server configs from ``<data dir>/mcp.json`` ({} if absent/bad)."""
    root = Path(root) if root else data_dir()
    try:
        data = json.loads((root / "mcp.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    if not isinstance(data, dict):
        return {}
    servers = data.get("servers", data.get("mcpServers", {}))
    if not isinstance(servers, dict):
        return {}
    return {
        str(name): cfg
        for name, cfg in servers.items()
        if isinstance(cfg, dict)
        and cfg.get("enabled", True)
        and not cfg.get("disabled")
        and (cfg.get("command") or cfg.get("url"))
    }


def tool_name(server: str, tool: str) -> str:
    return f"mcp__{server}__{tool}"


def split_tool_name(name: str) -> Optional[tuple]:
    if not name.startswith("mcp__"):
        return None
    parts = name.split("__", 2)
    if len(parts) != 3 or not parts[1] or not parts[2]:
        return None
    return parts[1], parts[2]


def to_openai_tool(server: str, tool: Dict[str, Any]) -> Dict[str, Any]:
    schema = tool.get("inputSchema")
    if not isinstance(schema, dict):
        schema = {"type": "object", "properties": {}}
    return {
        "type": "function",
        "function": {
            "name": tool_name(server, str(tool.get("name", "tool"))),
            "description": str(tool.get("description") or f"MCP tool from {server}"),
            "parameters": schema,
        },
    }


class McpClient:
    """One MCP server process speaking newline-delimited JSON-RPC on stdio.

    ``transport`` (tests) is a callable taking a request dict and returning
    a response dict; when given, no subprocess is started.
    """

    def __init__(self, name: str, config: Dict[str, Any], transport=None):
        self.name = name
        self.config = config or {}
        self.transport = transport
        self.proc = None
        self._next_id = 0
        self.tools: List[Dict[str, Any]] = []

    def _start(self) -> None:
        if self.transport is not None or self.proc is not None:
            return
        env = dict(os.environ)
        for key, value in (self.config.get("env") or {}).items():
            env[str(key)] = os.path.expandvars(str(value))
        command = [str(self.config["command"])] + [
            os.path.expandvars(str(arg)) for arg in self.config.get("args") or []
        ]
        self.proc = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            encoding="utf-8",
            env=env,
            cwd=self.config.get("cwd") or None,
        )

    def _send(self, payload: Dict[str, Any]) -> None:
        self.proc.stdin.write(json.dumps(payload) + "\n")
        self.proc.stdin.flush()

    def _request(self, method: str, params: Optional[Dict[str, Any]] = None):
        self._next_id += 1
        request_id = self._next_id
        payload = {"jsonrpc": "2.0", "id": request_id, "method": method,
                   "params": params or {}}
        if self.transport is not None:
            response = self.transport(payload)
        else:
            self._start()
            self._send(payload)
            response = self._read_response(request_id)
        if not isinstance(response, dict):
            raise RuntimeError(f"MCP server {self.name} sent an invalid response")
        if response.get("error"):
            error = response["error"]
            message = error.get("message", error) if isinstance(error, dict) else error
            raise RuntimeError(f"MCP server {self.name}: {message}")
        return response.get("result") or {}

    def _read_response(self, request_id: int) -> Dict[str, Any]:
        """Read lines until the response to ``request_id`` arrives.

        Notifications and unrelated messages are skipped; a request from
        the server is answered with method-not-found so it cannot hang.
        """
        while True:
            line = self.proc.stdout.readline()
            if not line:
                raise RuntimeError(f"MCP server {self.name} exited unexpectedly")
            line = line.strip()
            if not line:
                continue
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if not isinstance(message, dict):
                continue
            if message.get("id") == request_id and "method" not in message:
                return message
            if "method" in message and "id" in message:
                self._send({"jsonrpc": "2.0", "id": message["id"],
                            "error": {"code": -32601,
                                      "message": "method not supported by B3"}})

    def _notify(self, method: str) -> None:
        payload = {"jsonrpc": "2.0", "method": method, "params": {}}
        if self.transport is not None:
            self.transport(payload)
        else:
            self._start()
            self._send(payload)

    def connect(self) -> List[Dict[str, Any]]:
        """Initialize the session and discover tools (following cursors)."""
        self._request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": {"name": "B3", "version": "1.0"},
        })
        self._notify("notifications/initialized")
        tools: List[Dict[str, Any]] = []
        cursor = None
        for _ in range(20):
            params = {"cursor": cursor} if cursor else {}
            result = self._request("tools/list", params)
            for tool in result.get("tools") or []:
                if isinstance(tool, dict) and tool.get("name"):
                    tools.append(tool)
            cursor = result.get("nextCursor")
            if not cursor:
                break
        self.tools = tools
        return tools

    def call_tool(self, tool: str, arguments: Optional[Dict[str, Any]] = None,
                  approve: Optional[ApprovalHook] = None) -> str:
        arguments = dict(arguments or {})
        if approve is not None:
            try:
                allowed = bool(approve(self.name, tool, arguments))
            except Exception:
                allowed = False
            if not allowed:
                raise PermissionError(
                    f"MCP tool call not approved: {tool_name(self.name, tool)}")
        result = self._request("tools/call",
                               {"name": tool, "arguments": arguments})
        return self._result_text(result)

    @staticmethod
    def _result_text(result: Dict[str, Any]) -> str:
        if not isinstance(result, dict):
            return str(result)
        parts = []
        for block in result.get("content") or []:
            if isinstance(block, dict):
                if block.get("type") == "text":
                    parts.append(str(block.get("text", "")))
                else:
                    parts.append(json.dumps(block))
            else:
                parts.append(str(block))
        if not parts and result.get("structuredContent") is not None:
            parts.append(json.dumps(result["structuredContent"]))
        text = "\n".join(part for part in parts if part)
        if result.get("isError"):
            return f"Error: {text or 'MCP tool reported an error'}"
        return text or "(no output)"

    def close(self) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        try:
            if proc.stdin:
                proc.stdin.close()
        except Exception:
            pass
        try:
            proc.terminate()
            proc.wait(timeout=3)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


class McpManager:
    """Owns every configured MCP client and routes ``mcp__*`` tool calls.

    ``approve`` is the default approval hook for all calls; a per-call
    hook passed to :meth:`call` takes precedence.
    """

    def __init__(self, root: Optional[Path] = None, transport_factory=None,
                 approve: Optional[ApprovalHook] = None):
        self.root = Path(root) if root else data_dir()
        self.transport_factory = transport_factory
        self.approve = approve
        self.clients: Dict[str, McpClient] = {}
        self.errors: List[str] = []
        self._loaded = False

    def _ensure(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        for name, cfg in load_mcp_config(self.root).items():
            transport = (self.transport_factory(name, cfg)
                         if self.transport_factory else (transport_from_config(name, cfg) if cfg.get("url") else None))
            client = McpClient(name, cfg, transport=transport)
            try:
                client.connect()
                self.clients[name] = client
            except Exception as exc:
                self.errors.append(f"MCP server {name}: {exc}" + ((" Authorize at: " + str(getattr(exc, "authorization_url", ""))) if getattr(exc, "authorization_url", "") else ""))
                client.close()

    def tools(self) -> List[Dict[str, Any]]:
        """OpenAI-style tool schemas for every discovered MCP tool."""
        self._ensure()
        return [to_openai_tool(name, tool)
                for name, client in self.clients.items()
                for tool in client.tools]

    def server_names(self) -> List[str]:
        self._ensure()
        return sorted(self.clients)

    def call(self, name: str, arguments: Optional[Dict[str, Any]] = None,
             approve: Optional[ApprovalHook] = None) -> str:
        """Call ``mcp__<server>__<tool>``; errors come back as text."""
        self._ensure()
        parsed = split_tool_name(name)
        if parsed is None:
            return f"Error: not an MCP tool name: {name}"
        server, tool = parsed
        client = self.clients.get(server)
        if client is None:
            return f"Error: MCP server not available: {server}"
        if tool not in {str(t.get("name")) for t in client.tools}:
            return f"Error: unknown MCP tool: {name}"
        try:
            return client.call_tool(tool, arguments,
                                    approve=approve or self.approve)
        except PermissionError as exc:
            return f"Error: {exc}"
        except Exception as exc:
            return f"Error: MCP tool {name} failed: {exc}"

    def close(self) -> None:
        for client in self.clients.values():
            client.close()
        self.clients.clear()
        self._loaded = False


    def openai_tools(self) -> List[Dict[str, Any]]:
        return self.tools()

    def has_tool(self, name: str) -> bool:
        return any(t["function"]["name"] == name for t in self.tools())

    def call_tool(self, name: str, arguments: Optional[Dict[str, Any]] = None,
                  approve: Optional[ApprovalHook] = None) -> str:
        return self.call(name, arguments, approve=approve)

    def describe(self) -> str:
        self._ensure()
        lines = []
        for name in sorted(self.clients):
            tools = ", ".join(str(t.get("name")) for t in self.clients[name].tools)
            lines.append(f"{name}: {tools or 'no tools'}")
        lines.extend(self.errors)
        return "\n".join(lines) if lines else "No MCP servers configured (mcp.json)."


    def request(self, server: str, method: str,
                params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        """Generic JSON-RPC request to one connected server."""
        self._ensure()
        client = self.clients.get(server)
        if client is None:
            raise RuntimeError(f"MCP server not available: {server}")
        return client._request(method, params or {})

    def ping(self, server: str) -> bool:
        try:
            self.request(server, "ping")
            return True
        except Exception:
            return False

    def list_resources(self, server: str) -> List[Dict[str, Any]]:
        try:
            result = self.request(server, "resources/list")
        except Exception:
            return []
        return [r for r in result.get("resources") or []
                if isinstance(r, dict)]

    def read_resource(self, server: str, uri: str) -> str:
        result = self.request(server, "resources/read", {"uri": uri})
        parts = []
        for block in result.get("contents") or []:
            if isinstance(block, dict) and block.get("text"):
                parts.append(str(block["text"]))
        return "\n".join(parts)

    def list_prompts(self, server: str) -> List[Dict[str, Any]]:
        try:
            result = self.request(server, "prompts/list")
        except Exception:
            return []
        return [p for p in result.get("prompts") or []
                if isinstance(p, dict)]

    def get_prompt(self, server: str, name: str,
                   arguments: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        return self.request(server, "prompts/get",
                            {"name": name, "arguments": arguments or {}})
