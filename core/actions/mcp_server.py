#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""最小 MCP Server（stdio，JSON-RPC 2.0，无第三方依赖）。

把只读工具开放给外部 Agent（Claude Code、Cursor 等）。每次调用都经过
ToolExecutionGateway，权限、超时与审计与 CLI 一致；写盘、执行类工具默认不开放。

启动：``python3 -m core.actions.mcp_server``
"""

from __future__ import annotations

import json
import sys
from typing import Any, Dict, IO, Optional, Sequence

from core.actions.catalog import READ_ONLY_RISKS, export_tool_specs, to_mcp_tools

PROTOCOL_VERSION = "2024-11-05"
SERVER_INFO = {"name": "stability-analysis-agent", "version": "1"}


class McpServer:
    """处理 initialize / tools/list / tools/call 三类请求。"""

    def __init__(self, registry: Any = None, *, allowed_risks: Sequence[str] = READ_ONLY_RISKS, gateway: Any = None):
        """``registry`` 为空时注册全部内置工具。"""
        if registry is None:
            from core.orchestration import ToolAndWorkflowRegistry, register_all_tools_and_workflows

            registry = ToolAndWorkflowRegistry()
            register_all_tools_and_workflows(registry)
        if gateway is None:
            from core.actions.tool_gateway import ToolExecutionGateway

            gateway = ToolExecutionGateway()
        self.registry = registry
        self.gateway = gateway
        self.specs = {s["name"]: s for s in export_tool_specs(registry, allowed_risks=allowed_risks,
                                                             include_context_tool=False)}

    def handle(self, message: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        """处理一条 JSON-RPC 消息；通知（无 id）返回 None。"""
        method = str(message.get("method") or "")
        msg_id = message.get("id")
        if msg_id is None:
            return None
        try:
            result = self._dispatch(method, message.get("params") or {})
        except KeyError as exc:
            return _error(msg_id, -32601, f"unknown method or tool: {exc}")
        except Exception as exc:  # noqa: BLE001 - 协议层把异常转成 JSON-RPC 错误
            return _error(msg_id, -32603, str(exc))
        return {"jsonrpc": "2.0", "id": msg_id, "result": result}

    def _dispatch(self, method: str, params: Dict[str, Any]) -> Dict[str, Any]:
        """按方法名分发。"""
        if method == "initialize":
            return {"protocolVersion": PROTOCOL_VERSION, "serverInfo": SERVER_INFO,
                    "capabilities": {"tools": {"listChanged": False}}}
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": to_mcp_tools(list(self.specs.values()))}
        if method == "tools/call":
            return self._call(str(params.get("name") or ""), dict(params.get("arguments") or {}))
        raise KeyError(method)

    def _call(self, name: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        """经网关执行工具；工具失败作为 isError 结果返回，而不是协议错误。"""
        if name not in self.specs:
            raise KeyError(name)
        tool = self.registry.get_tool(name)
        tool = tool() if isinstance(tool, type) else tool
        try:
            output = self.gateway.execute(name, tool, arguments)
            text = json.dumps(output, ensure_ascii=False, default=str)
            return {"content": [{"type": "text", "text": text}], "isError": False}
        except Exception as exc:  # noqa: BLE001
            return {"content": [{"type": "text", "text": str(exc)}], "isError": True}


def _error(msg_id: Any, code: int, message: str) -> Dict[str, Any]:
    """JSON-RPC 错误响应。"""
    return {"jsonrpc": "2.0", "id": msg_id, "error": {"code": code, "message": message}}


def serve(stdin: IO[str] = sys.stdin, stdout: IO[str] = sys.stdout, server: Optional[McpServer] = None) -> None:
    """逐行读取 JSON-RPC 请求并写回响应。"""
    server = server or McpServer()
    for line in stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except ValueError:
            response: Optional[Dict[str, Any]] = _error(None, -32700, "parse error")
        else:
            response = server.handle(message) if isinstance(message, dict) else _error(None, -32600, "bad request")
        if response is not None:
            stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
            stdout.flush()


if __name__ == "__main__":
    serve()
