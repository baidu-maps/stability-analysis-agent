#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""工具目录：把注册的工具导出为统一 JSON Schema，供 function calling 与 MCP 使用。

模型侧现在仍通过 JSON ``context_requests`` 读代码；这里给出同一组能力的原生
function-calling 描述，以及把模型返回的 tool_call 翻译回 ContextRequest 的入口。
所有调用最终都走 ToolExecutionGateway / ContextEngine，不绕过权限与审计。
"""

from __future__ import annotations

import json
from typing import Any, Dict, Iterable, List, Optional, Sequence

from core.reasoning.agent_schema import CONTEXT_REQUEST_TYPES, ContextRequest

# 默认只开放只读工具；写盘 / 执行类工具需显式允许。
READ_ONLY_RISKS = frozenset({"read_only"})

# 上下文请求作为一个统一的“读代码”工具开放给模型。
CONTEXT_TOOL_NAME = "request_context"
CONTEXT_TOOL_SCHEMA: Dict[str, Any] = {
    "type": "object",
    "properties": {
        "type": {"type": "string", "enum": sorted(CONTEXT_REQUEST_TYPES), "description": "请求类型"},
        "symbol": {"type": "string", "description": "函数/字段/类名，grep 时为搜索模式"},
        "file": {"type": "string", "description": "源文件路径（read_file 必填）"},
        "line_number": {"type": "integer", "minimum": 0},
        "line_end": {"type": "integer", "minimum": 0},
        "reason": {"type": "string", "maxLength": 500, "description": "为什么需要、想验证什么假设"},
        "priority": {"type": "string", "enum": ["low", "normal", "high", "critical"]},
    },
    "required": ["type", "reason"],
    "additionalProperties": False,
}


#: 各请求类型的能力说明；新增类型只需在这里补一行即可被模型发现。
REQUEST_TYPE_DESCRIPTIONS: Dict[str, str] = {
    "function": "函数定义处完整源码",
    "class": "类或结构体声明块",
    "field": "成员声明或初始化",
    "references": "符号读写与引用位置",
    "callers": "调用方与调用点片段",
    "grep": "仓库文本/正则搜索",
    "read_file": "指定文件片段",
    "memory_pattern": "历史故障模式",
    "verification_log": "验证与执行日志",
    "trace_snippet": "运行时调用栈片段",
    "thread_affinity": "函数执行线程与任务投递路径",
    "lock_coverage": "共享变量读写与锁覆盖",
    "call_path": "多跳上下游调用路径",
    "history": "文件与符号的变更历史",
    "fix_presence": "历史修复是否已合入当前分支",
}


def context_tool_schema(request_types: Optional[Iterable[str]] = None) -> Dict[str, Any]:
    """按当前可用请求类型生成工具 Schema，能力变化自动反映到清单。"""
    types = sorted({str(item) for item in (request_types or CONTEXT_REQUEST_TYPES)})
    schema = dict(CONTEXT_TOOL_SCHEMA)
    schema["properties"] = dict(CONTEXT_TOOL_SCHEMA["properties"])
    schema["properties"]["type"] = {
        "type": "string",
        "enum": types,
        "description": "请求类型：" + "；".join(
            f"{item}={REQUEST_TYPE_DESCRIPTIONS.get(item, item)}" for item in types
        ),
    }
    return schema


def tool_spec(tool: Any) -> Dict[str, Any]:
    """单个工具的中立描述：名称、说明、参数 Schema 与运行策略。"""
    definition = tool.definition
    schema = dict(definition.input_schema or {"type": "object", "properties": {}})
    schema.setdefault("type", "object")
    return {
        "name": definition.name,
        "description": str(definition.description or "").strip(),
        "input_schema": schema,
        "output_schema": dict(definition.output_schema or {}),
        "category": definition.category,
        "risk": getattr(definition, "risk", "read_only"),
        "side_effect": bool(getattr(definition, "side_effect", False)),
        "requires_approval": bool(getattr(definition, "requires_approval", False)),
    }


def _instances(registry: Any) -> Iterable[Any]:
    """按名称排序取出工具实例（类则实例化）。"""
    for name in sorted(registry.list_all_tools()):
        tool = registry.get_tool(name)
        if tool is None:
            continue
        yield tool() if isinstance(tool, type) else tool


def export_tool_specs(registry: Any, *, allowed_risks: Optional[Sequence[str]] = READ_ONLY_RISKS,
                      include_context_tool: bool = True,
                      request_types: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
    """导出注册表中的工具；``allowed_risks=None`` 表示不过滤。"""
    specs: List[Dict[str, Any]] = []
    if include_context_tool:
        specs.append({
            "name": CONTEXT_TOOL_NAME,
            "description": "按需读取崩溃相关源码：函数、字段、调用方、引用、搜索或片段。",
            "input_schema": context_tool_schema(request_types),
            "output_schema": {},
            "category": "context",
            "risk": "read_only",
            "side_effect": False,
            "requires_approval": False,
        })
    for tool in _instances(registry):
        spec = tool_spec(tool)
        if allowed_risks is not None and spec["risk"] not in set(allowed_risks):
            continue
        specs.append(spec)
    return specs


def to_openai_tools(specs: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """OpenAI Chat Completions ``tools`` 格式。"""
    return [
        {"type": "function",
         "function": {"name": s["name"], "description": s["description"], "parameters": s["input_schema"]}}
        for s in specs
    ]


def to_anthropic_tools(specs: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Anthropic Messages ``tools`` 格式。"""
    return [{"name": s["name"], "description": s["description"], "input_schema": s["input_schema"]} for s in specs]


def to_mcp_tools(specs: Sequence[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """MCP ``tools/list`` 格式。"""
    return [
        {"name": s["name"], "description": s["description"], "inputSchema": s["input_schema"],
         "annotations": {"readOnlyHint": s["risk"] == "read_only", "destructiveHint": s["risk"] == "destructive"}}
        for s in specs
    ]


def tool_call_arguments(call: Dict[str, Any]) -> Dict[str, Any]:
    """兼容 OpenAI（function.arguments 为 JSON 字符串）与 Anthropic（input 为对象）。"""
    function = call.get("function") if isinstance(call.get("function"), dict) else {}
    raw = function.get("arguments", call.get("input", call.get("arguments")))
    if isinstance(raw, str):
        try:
            raw = json.loads(raw or "{}")
        except ValueError:
            return {}
    return dict(raw) if isinstance(raw, dict) else {}


def tool_call_name(call: Dict[str, Any]) -> str:
    """取 tool_call 的函数名。"""
    function = call.get("function") if isinstance(call.get("function"), dict) else {}
    return str(function.get("name") or call.get("name") or "")


def context_requests_from_tool_calls(tool_calls: Optional[Sequence[Dict[str, Any]]]
                                     ) -> List[Dict[str, Any]]:
    """把模型原生 tool_call 翻译为已校验的 ContextRequest；非法项丢弃。"""
    requests: List[Dict[str, Any]] = []
    for call in tool_calls or []:
        if not isinstance(call, dict) or tool_call_name(call) != CONTEXT_TOOL_NAME:
            continue
        request, _error = ContextRequest.from_mapping(tool_call_arguments(call))
        if request is not None:
            requests.append(request.to_dict())
    return requests
