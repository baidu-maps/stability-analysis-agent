#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""OpenAI Chat Completions 原生 function calling 的请求/响应转换。"""

from __future__ import annotations

import json
from typing import Any, Dict, List, Optional, Sequence


def openai_tools_payload(tools: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """把 catalog 的工具描述转成 OpenAI ``tools``；已是该格式则原样保留。"""
    payload: List[Dict[str, Any]] = []
    for item in tools or []:
        if item.get("type") == "function" and isinstance(item.get("function"), dict):
            payload.append(dict(item))
            continue
        payload.append({
            "type": "function",
            "function": {"name": item["name"], "description": item.get("description", ""),
                         "parameters": item.get("input_schema") or {"type": "object", "properties": {}}},
        })
    return payload


def openai_tool_choice(tool_choice: Any) -> Any:
    """``auto`` / ``required`` / ``none`` 或 ``{"type": "function", ...}``。"""
    if tool_choice in (None, "auto", "required", "none"):
        return tool_choice
    if isinstance(tool_choice, dict) and tool_choice.get("type") == "function":
        return dict(tool_choice)
    return "auto"


def parse_tool_calls(message: Any) -> Optional[List[Dict[str, Any]]]:
    """从 OpenAI message（dict 或 SDK 对象）中取 tool_calls，统一成 dict。"""
    raw = message.get("tool_calls") if isinstance(message, dict) else getattr(message, "tool_calls", None)
    if not raw:
        return None
    calls: List[Dict[str, Any]] = []
    for item in raw:
        if isinstance(item, dict):
            function = dict(item.get("function") or {})
            arguments = function.get("arguments")
            if isinstance(arguments, str):
                try:
                    arguments = json.loads(arguments or "{}")
                except ValueError:
                    arguments = {"_raw": arguments}
            calls.append({"id": str(item.get("id") or ""), "type": "function",
                          "function": {"name": str(function.get("name") or ""), "arguments": arguments}})
            continue
        function = getattr(item, "function", None)
        arguments = getattr(function, "arguments", None) if function is not None else None
        if isinstance(arguments, str):
            try:
                arguments = json.loads(arguments or "{}")
            except ValueError:
                arguments = {"_raw": arguments}
        calls.append({"id": str(getattr(item, "id", "") or ""), "type": "function",
                      "function": {"name": str(getattr(function, "name", "") or ""), "arguments": arguments or {}}})
    return calls or None