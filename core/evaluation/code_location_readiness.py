#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Gate C：改码前的代码定位可行性检查。

Gate B 只判断证据是否足以下结论；即使 Gate B 通过，04b 也可能只给出周边
片段而没有可替换的崩溃函数。此模块在调用大模型前判断“这次是否具备自动改码
的最小条件”，避免在不可能落盘的情况下强行进入 fix 模式。
"""

from __future__ import annotations

from typing import Any, Dict, Optional

from tools.code_context_errors import (
    NO_EXTRACTABLE_CONTEXT,
    NO_FRAMES_IN_CODE_ROOT,
    code_context_has_usable_code,
)

NO_EDITABLE_FUNCTION = "NO_EDITABLE_FUNCTION"

_ANDROID_LIKE = {"android", "harmony", "ohos", "ios"}


def _platform(problem: Optional[Dict[str, Any]]) -> str:
    """读取平台；未知时返回空串。"""
    text = str((problem or {}).get("platform") or "").strip().lower()
    return text


def _user_message(reason: str, platform: str) -> str:
    """按平台和失败点生成补材料/改卡片的说明。"""
    if reason == NO_FRAMES_IN_CODE_ROOT:
        return (
            "无法在代码目录中定位崩溃栈。"
            "请确认 iCafe 的「代码分支」与崩溃版本一致，且崩溃函数在本次源码范围内。"
        )
    if reason == NO_EXTRACTABLE_CONTEXT:
        return (
            "未能从堆栈提取可分析的源码上下文。"
            "请确认符号化结果与崩溃版本一致；Android/Harmony 需 C++ 符号，"
            "iOS/macOS 会跳过纯系统库帧。"
        )
    if platform in _ANDROID_LIKE and platform != "ios":
        return (
            "已定位到源码片段，但没有找到可替换的崩溃函数候选。"
            "请先确认符号化后的函数能在本次「代码分支」中找到；"
            "若符号缺失，请补充与崩溃版本一致的 so/符号。"
        )
    return (
        "已定位到源码片段，但没有找到可替换的崩溃函数候选。"
        "请确认日志中的崩溃函数能在本次「代码分支」中找到。"
        "iOS 默认使用日志内函数名，不需要额外 so。"
    )


def evaluate_code_location_readiness(
    code_context: Any,
    *,
    platform: str = "",
    prompt_mode: str = "fix",
    apply_ai_fixes: bool = True,
    scope: str = "full",
    bypass: bool = False,
) -> Dict[str, Any]:
    """判断是否具备自动改码的代码定位条件。

    返回 ``ready`` 和 ``blocking``。只有 full + fix + 自动改码且确实没有
    可替换函数时才 blocking；analysis、只解析 scope 和显式 bypass 不阻断。
    """
    context = code_context if isinstance(code_context, dict) else {}
    usable = code_context_has_usable_code(context)
    candidates: list = []
    if usable:
        try:
            from core.services.code_fixer import extract_candidate_nodes

            candidates = extract_candidate_nodes(context)
        except Exception:
            candidates = []
    configured_reason = str(context.get("error_code") or "").strip()
    if configured_reason:
        reason = configured_reason
    elif not usable:
        reason = NO_EXTRACTABLE_CONTEXT
    else:
        reason = NO_EDITABLE_FUNCTION
    enabled = (
        str(scope or "").strip() == "full"
        and str(prompt_mode or "").strip().lower() == "fix"
        and bool(apply_ai_fixes)
        and not bypass
    )
    blocking = bool(enabled and not candidates)
    return {
        "gate": "code_location_readiness",
        "ready": bool(candidates),
        "blocking": blocking,
        "candidate_count": len(candidates),
        "reason_code": None if candidates else reason,
        "platform": str(platform or "").strip().lower() or None,
        "user_message": "" if candidates else _user_message(reason, str(platform or "")),
    }
