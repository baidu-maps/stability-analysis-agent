#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""修复代码格式门禁：禁止 class 骨架；标准 mutex 须经两行声明块授权。"""

from __future__ import annotations

import re
from typing import List, Optional, Sequence, Set

from core.evaluation.toctou_write_completeness import _extract_fix_oriented_text

_CODE_FENCE = re.compile(r"```(?:cpp|c\+\+|c|cc|cxx)?\s*\n(.*?)```", re.DOTALL | re.IGNORECASE)
_CLASS_SKELETON = re.compile(r"^\s*(?:class|struct)\s+\w+", re.MULTILINE)
_ELLIPSIS_PLACEHOLDER = re.compile(
    r"(?://\s*\.\.\.|/\*\s*\.\.\.\s*\*/|\.\.\.\s*其他|其他成员|省略|其他逻辑保持不变|\[其他代码\])"
)
_INVENTED_SYNC_MEMBER = re.compile(r"\bm_\w*(?:Mutex|Lock|mutex|lock)\b")
_MUTEX_DECL = re.compile(
    r"^\s*(?:mutable\s+)?std::(?:recursive_)?(?:timed_)?mutex\s+"
    r"(?P<name>m_\w*(?:Mutex|Lock))\s*;\s*$"
)
_INCLUDE_LINE = re.compile(r"^\s*#\s*include\s*[<\"]mutex[>\"]\s*$")
_STANDALONE_METHOD = re.compile(
    r"(?:^|\n)\s*(?:[\w:*&<>,\s]+?\s+)?(?:~?\w+::[~]?\w+)\s*\([^;{]*\)\s*(?:const\s*)?\{",
    re.MULTILINE,
)


def _fix_fences(analysis: str) -> List[str]:
    """返回修复导向章节内的代码围栏内容。"""
    text = _extract_fix_oriented_text(analysis)
    if not text:
        return []
    return [str(block or "") for block in _CODE_FENCE.findall(text)]


def analysis_has_class_skeleton_fix_fence(analysis: str) -> bool:
    """修复章节是否含带占位的 class/struct 骨架（会阻断旧版 fast-path）。"""
    for body in _fix_fences(analysis):
        if not _CLASS_SKELETON.search(body):
            continue
        if _ELLIPSIS_PLACEHOLDER.search(body) or "其他成员" in body:
            return True
        # 纯类声明 + 新成员、无完整 Class::method，也视为骨架噪声
        if not _STANDALONE_METHOD.search(body) and "{" in body:
            return True
    return False


def authorized_sync_members_from_declaration_blocks(analysis: str) -> Set[str]:
    """两行（或锚点+mutex，可含 #include）声明块中授权的新锁名。"""
    authorized: Set[str] = set()
    for body in _fix_fences(analysis):
        if _CLASS_SKELETON.search(body) or _STANDALONE_METHOD.search(body):
            continue
        lines = [ln for ln in str(body).splitlines() if ln.strip()]
        content = [ln for ln in lines if not _INCLUDE_LINE.match(ln)]
        if not (1 <= len(content) <= 3):
            continue
        mutex_names = []
        for ln in content:
            match = _MUTEX_DECL.match(ln)
            if match:
                mutex_names.append(match.group("name"))
        # 合法块：恰好一个 mutex 声明，其余行为锚点成员（或仅 mutex 一行不接受）
        if len(mutex_names) != 1:
            continue
        if len(content) < 2:
            continue
        authorized.add(mutex_names[0])
    return authorized


def invented_sync_members_in_fix(analysis: str, prompt: str) -> List[str]:
    """修复代码中引用、且既不在 prompt、也未经两行声明块授权的 m_*Mutex/m_*Lock。"""
    known: Set[str] = set(re.findall(r"\bm_\w+", str(prompt or "")))
    known |= authorized_sync_members_from_declaration_blocks(analysis)
    novel: List[str] = []
    seen: Set[str] = set()
    for body in _fix_fences(analysis):
        for name in _INVENTED_SYNC_MEMBER.findall(body):
            if name in known or name in seen:
                continue
            seen.add(name)
            novel.append(name)
    return novel


def should_revise_for_fix_format(*, prompt: str, analysis: str) -> Optional[str]:
    """若修复格式不合格需续轮，返回反馈文案；否则 None。"""
    text = str(analysis or "").strip()
    if not text:
        return None
    reasons: List[str] = []
    if analysis_has_class_skeleton_fix_fence(text):
        reasons.append(
            "检测到带占位（`// ...` /「其他成员」等）的 class/struct 骨架围栏；"
            "此类块不能用于自动替换，且会干扰提取。"
        )
    invented = invented_sync_members_in_fix(text, prompt)
    if invented:
        reasons.append(
            "修复代码引用了未授权的同步成员：{}。"
            "请用两行声明块授权（锚点已有成员 + 新 `mutable std::mutex`），"
            "或复用上下文已有锁名。".format(
                ", ".join(f"`{n}`" for n in invented[:8])
            )
        )
    if not reasons:
        return None
    return build_fix_format_revision_feedback(reasons, invented)


def build_fix_format_revision_feedback(
    reasons: Sequence[str],
    invented_members: Sequence[str] = (),
) -> str:
    """构造续轮反馈：去掉类骨架；标准锁须经两行声明块授权。"""
    lines = [
        "上一轮终局修复格式不合格（自动改码提取门禁）：",
        *[f"- {r}" for r in reasons],
        "",
        "本轮必须输出最终分析，并遵守：",
        "- 「修复代码」只允许完整可替换的 `Class::method` / 析构函数定义，每个函数独立 ```cpp 围栏；",
        "- 新增标准锁时必须另给一个只有两行的声明块：上一行是头文件已有成员，下一行是"
        " `mutable std::mutex m_*Mutex;`（可另有 `#include <mutex>`）；",
        "- **禁止**输出 class/struct 骨架或含 `// ...` /「其他成员」占位的类声明块；",
        "- 若「代码库领域知识」点名了锁，必须使用该名字；未点名时仍须用两行声明块新增标准 mutex，"
        "不得因此改为「需人工处理」而省略补丁；",
        "- 必须使用「需要修改的函数」列表（反引号签名），并与修复代码围栏一一对应。",
    ]
    if invented_members:
        lines.append("")
        lines.append("下列同步成员尚未经两行声明块或上下文授权：")
        for name in invented_members:
            lines.append(f"- `{name}`")
    return "\n".join(lines)
