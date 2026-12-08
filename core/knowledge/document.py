#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""让大模型判断一段素材值不值得沉淀，并把结论写成知识包文档。

素材来自两处：历史修复提交（挖掘）和本次分析采纳的修复（分析后沉淀）。
大模型只依据给出的素材作答，拿不准写“待核实”；不值得沉淀时返回 None。
"""

from __future__ import annotations

import json
import re
from typing import Any, Callable, Dict, List, Optional

LlmFn = Callable[[str], str]
_SYMBOL_RE = re.compile(r"^[A-Za-z_~][\w~]*(?:::[A-Za-z_~][\w~]*)*$")
_FIELDS_HINT = (
    "只输出一个 JSON 对象，字段：worth（布尔，是否值得作为崩溃排查知识长期保存），"
    "reason（一句话说明判断依据），title（20 字内的问题名），domain（render/threading/networking/"
    "data/navigation/lifecycle/engine 之一），symptom（崩溃现象与栈特征），root_cause（根因机制），"
    "evidence_steps（取证步骤数组），fix（修复要点），do_not（不应采用的改法数组），"
    "symbols（相关 C++ 函数限定名数组，如 CFoo::Run），stack_hints（崩溃栈里能用来识别该问题的函数名数组）。"
    "每个文本字段不超过 200 字，数组不超过 5 项。"
)
_NOT_WORTH = (
    "以下情况 worth 填 false：只加日志或注释、纯重构或格式调整、与崩溃/卡死/内存/线程安全无关、"
    "素材不足以说明问题是什么。"
)


def build_prompt(intro: str, material: str) -> str:
    """拼装判断加起草的提示词。"""
    return (
        f"{intro}\n只依据下面的素材，拿不准的写“待核实”，不要编造日志或栈。\n"
        f"{_NOT_WORTH}\n{_FIELDS_HINT}\n\n{material}"
    )


def parse_reply(text: str) -> Optional[Dict[str, Any]]:
    """从大模型回复里取出 JSON 对象；不是完整 JSON 时返回 None。"""
    match = re.search(r"\{.*\}", text or "", re.DOTALL)
    if not match:
        return None
    try:
        data = json.loads(match.group(0))
    except ValueError:
        return None
    return data if isinstance(data, dict) else None


def judge_and_draft(llm: LlmFn, prompt: str) -> Dict[str, Any]:
    """调用大模型。返回 ``{"worth", "reason", "fields", "failed"}``；调用失败或回复不完整时 failed 为真。"""
    try:
        reply = llm(prompt)
    except Exception as exc:  # 大模型失败不阻断后续任务
        return {"worth": False, "reason": f"llm_error: {exc}", "fields": {}, "failed": True}
    data = parse_reply(reply)
    if data is None:
        return {"worth": False, "reason": "llm_reply_not_json", "fields": {}, "failed": True}
    worth = bool(data.get("worth")) and bool(str(data.get("title") or "").strip())
    return {"worth": worth, "reason": str(data.get("reason") or ""), "fields": data, "failed": False}


def clean_symbols(values: Any, limit: int = 10) -> List[str]:
    """只保留合法的 C++ 限定名，去重保序。"""
    items = values if isinstance(values, list) else []
    symbols = [str(item).strip() for item in items]
    return list(dict.fromkeys(s for s in symbols if _SYMBOL_RE.match(s)))[:limit]


def _bullets(items: Any) -> str:
    """数组转 Markdown 列表。"""
    values = items if isinstance(items, list) else [items] if items else []
    return "\n".join(f"- {v}" for v in values) or "- 待核实"


def _yaml_list(values: List[str]) -> str:
    """frontmatter 单行列表。"""
    return "[" + ", ".join(values) + "]"


def render_document(
    fields: Dict[str, Any],
    *,
    source_type: str,
    origin: str,
    symbols: List[str],
    cards: List[str],
    commits: List[str],
    source_note: str,
    appendix: str = "",
) -> str:
    """生成带 frontmatter 的知识文档正文。"""
    title = str(fields.get("title") or "未命名问题").strip().replace("\n", " ")
    front = [
        "---",
        f"title: {title}",
        "kb_layer: crash",
        f"domain: {str(fields.get('domain') or 'engine').strip()}",
        "confidence: medium",
        f"source_type: {source_type}",
        f"origin: {origin}",
        f"symbols: {_yaml_list(symbols)}",
        f"fixed_in: {_yaml_list(commits)}",
        f"cards: {_yaml_list(cards)}",
        "---",
    ]
    body = [
        f"# {title}",
        "",
        f"> 自动沉淀，未经人工确认。{source_note}",
        "",
        "## 崩溃现象与栈特征",
        "",
        str(fields.get("symptom") or "待核实"),
        "",
        "## 根因",
        "",
        str(fields.get("root_cause") or "待核实"),
        "",
        "## 取证步骤",
        "",
        _bullets(fields.get("evidence_steps")),
        "",
        "## 修复要点",
        "",
        str(fields.get("fix") or "待核实"),
        "",
        "## 不应采用的改法",
        "",
        _bullets(fields.get("do_not")),
        "",
    ]
    if appendix.strip():
        body.extend([appendix.strip(), ""])
    return "\n".join(front + [""] + body)
