"""Model Context Protocol (MCP) client for B3 over stdio JSON-RPC.

Original B3 implementation by MD BIPLOB HOSSAIN. Servers are configured in
mcp.json inside the user data directory, for example:
  {"servers": {"files": {"command": "my-mcp-server", "args": ["--root", "."],
                          "enabled": true}}}
No server is required: with no config, MCP is simply off and B3 chats
normally. MCP tools are exposed to the agent as mcp__<server>__<tool> and
write/run-like tools follow the same approval policy as built-in tools.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from .platform_detect import data_dir

PROTOCOL_VERSION = "2024-11-05"


def load_mcp_config(root: Optional[Path] = None) -> Dict[str, Dict[str, Any]]:
    root = Path(root) if root else data_dir()
    path = root / "mcp.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    servers = data.get("servers", {}) if isinstance(data, dict) else {}
    if not isinstance(servers, dict):
        return {}
    return {str(name): cfg for name, cfg in servers.items()
            if isinstance(cfg, dict) and cfg.get("enabled", True) and cfg.get("command")}


def tool_name(server: str, tool: str) -> str:
    return f"mcp__{server}__{tool}"


def split_tool_name(name: str) -> Optional[tuple]:
    if not name.startswith("mcp__"):
        return None
    parts = name.split("__", 2)
    if len(parts) != 3:
        return None
    return parts[1], parts[2]


def to_openai_tool(server: str, tool: Dict[str, Any]) -> Dict[str, Any]:
    return {"type": "function", "function": {
        "name": tool_name(server, str(tool.get("name", "tool"))),
        "description": str(tool.get("description") or f"MCP tool from {server}"),
        "parameters": tool.get("inputSchema") or {"type": "object", "properties": {}}}}


class McpClient:
    """One MCP server process speaking newline-delimited JSON-RPC."""

    def __init__(self, name: str, config: Dict[str, Any],
                 transport: Optional[Callable[[Dict[str, Any]], Optional[Dict[str, Any]]]] = None) -> None:
        self.name = name
        self.config = config
        self.transport = transport  # injectable for tests
        self.process: Optional[subprocess.Popen] = None
        self._next_id = 1
        self.tools: List[Dict[str, Any]] = []

    def _start(self) -> None:
        if self.transport is not None or self.process is not None:
            return
        env = dict(os.environ)
        env.update({str(k): str(v) for k, v in (self.config.get("env") or {}).items()})
        self.process = subprocess.Popen(
            [str(self.config["command"])] + [str(a) for a in self.config.get("args") or []],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            text=True, encoding="utf-8", env=env,
            cwd=str(self.config.get("cwd") or Path.cwd()))

    def _request(self, method: str, params: Optional[Dict[str, Any]] = None) -> Any:
        message = {"jsonrpc": "2.0", "id": self._next_id, "method": method,
                   "params": params or {}}
        self._next_id += 1
        if self.transport is not None:
            response = self.transport(message)
        else:
            self._start()
            assert self.process and self.process.stdin and self.process.stdout
            self.process.stdin.write(json.dumps(message) + "\n")
            self.process.stdin.flush()
            line = self.process.stdout.readline()
            if not line:
                raise RuntimeError(f"MCP server {self.name} closed the connection")
            response = json.loads(line)
        if not response:
            return {}
        if response.get("error"):
            raise RuntimeError(f"MCP {method} failed: {response['error']}")
        return response.get("result") or {}

    def _notify(self, method: str) -> None:
        message = {"jsonrpc": "2.0", "method": method, "params": {}}
        if self.transport is not None:
            self.transport(message)
            return
        self._start()
        assert self.process and self.process.stdin
        self.process.stdin.write(json.dumps(message) + "\n")
        self.process.stdin.flush()

    def connect(self) -> List[Dict[str, Any]]:
        self._request("initialize", {"protocolVersion": PROTOCOL_VERSION,
                                     "capabilities": {},
                                     "clientInfo": {"name": "B3", "version": "0.3.0"}})
        self._notify("notifications/initialized")
        result = self._request("tools/list")
        self.tools = list(result.get("tools") or [])
        return self.tools

    def call_tool(self, tool: str, arguments: Dict[str, Any]) -> str:
        result = self._request("tools/call", {"name": tool, "arguments": arguments or {}})
        content = result.get("content") if isinstance(result, dict) else None
        if isinstance(content, list):
            texts = [str(item.get("text", "")) for item in content if isinstance(item, dict)]
            return "\n".join(text for text in texts if text) or json.dumps(result)
        return json.dumps(result)

    def close(self) -> None:
        if self.process is not None:
            try:
                self.process.terminate()
            except OSError:
                pass
            self.process = None


class McpManager:
    def __init__(self, root: Optional[Path] = None,
                 clients: Optional[Dict[str, McpClient]] = None) -> None:
        self.root = Path(root) if root else data_dir()
        self.configs = load_mcp_config(self.root)
        self.clients: Dict[str, McpClient] = clients or {}
        self.errors: Dict[str, str] = {}

    def describe(self) -> str:
        if not self.configs and not self.clients:
            return ("No MCP servers configured. Add mcp.json to your B3 data "
                    "directory to enable MCP tools.")
        lines = ["MCP servers:"]
        for name in sorted(set(self.configs) | set(self.clients)):
            status = self.errors.get(name) or ("connected" if name in self.clients else "configured")
            lines.append(f"- {name}: {status}")
        return "\n".join(lines)

    def openai_tools(self) -> List[Dict[str, Any]]:
        tools: List[Dict[str, Any]] = []
        for name, config in self.configs.items():
            try:
                client = self.clients.get(name) or McpClient(name, config)
                if name not in self.clients:
                    client.connect()
                    self.clients[name] = client
                tools.extend(to_openai_tool(name, tool) for tool in client.tools)
            except Exception as exc:  # a broken server must not break B3
                self.errors[name] = f"error: {exc}"
        for name, client in self.clients.items():
            if name not in self.configs:
                tools.extend(to_openai_tool(name, tool) for tool in client.tools)
        return tools

    def call(self, name: str, arguments: Dict[str, Any]) -> str:
        split = split_tool_name(name)
        if split is None:
            return f"Error: not an MCP tool: {name}"
        server, tool = split
        client = self.clients.get(server)
        if client is None:
            config = self.configs.get(server)
            if config is None:
                return f"Error: MCP server not configured: {server}"
            client = McpClient(server, config)
            client.connect()
            self.clients[server] = client
        return client.call_tool(tool, arguments)
