#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把一组修复提交整理成大模型素材，并把大模型结论写成知识文档。"""

from __future__ import annotations

import re
from typing import Any, Dict, List

from core.knowledge.document import build_prompt, clean_symbols, render_document

from .grouping import CARD_RE, CandidateGroup

_DOMAIN_HINTS = (
    ("render", ("render", "gdi", "opengl", "shader", "metal", "bgl")),
    ("networking", ("http", "socket", "ssl", "longlink", "net")),
    ("threading", ("thread", "runloop", "taskqueue", "vsi", "mutex", "lock")),
    ("data", ("dataengine", "bvde", "dbu", "syncdata", "offline")),
    ("navigation", ("walk", "navi", "route")),
)
_INTRO = "你在为代码仓库沉淀 Crash 修复知识。下面是一组修复提交（同一卡片或 cherry-pick），判断它修的是不是崩溃类问题。"


def clean_title(subject: str) -> str:
    """去掉卡片号与【】/[] 标签，得到可读标题。"""
    text = CARD_RE.sub("", subject)
    text = re.sub(r"【[^】]*】|\[[^\]]*\]", " ", text)
    text = re.sub(r"\s+", " ", text).strip(" -:：")
    return text or subject.strip()


def guess_domain(paths: List[str]) -> str:
    """按改动路径猜领域，猜不到返回 engine。"""
    joined = " ".join(paths).lower()
    for domain, words in _DOMAIN_HINTS:
        if any(word in joined for word in words):
            return domain
    return "engine"


def slug_for(group: CandidateGroup) -> str:
    """文件名：优先卡片号，否则代表提交号。"""
    base = group.cards[0] if group.cards else group.primary.short
    return re.sub(r"[^a-z0-9-]+", "-", base.lower()).strip("-")


def diff_excerpt(group: CandidateGroup, max_files: int = 3, max_lines: int = 60) -> str:
    """代表提交里每个源码文件的前若干行 diff。"""
    blocks: List[str] = []
    current: List[str] = []
    name = ""
    for line in group.primary.diff().splitlines():
        if line.startswith("diff --git"):
            if current:
                blocks.append(f"`{name}`\n\n```diff\n" + "\n".join(current[:max_lines]) + "\n```")
            current, name = [], line.split(" b/")[-1]
            continue
        if line.startswith(("index ", "--- ", "+++ ")):
            continue
        current.append(line)
    if current:
        blocks.append(f"`{name}`\n\n```diff\n" + "\n".join(current[:max_lines]) + "\n```")
    return "\n\n".join(blocks[:max_files])


def group_prompt(group: CandidateGroup) -> str:
    """一组提交的判断加起草提示词。"""
    primary = group.primary
    material = (
        f"仓库: {primary.repo.name}\n提交: {', '.join(group.shas)}\n卡片: {', '.join(group.cards) or '无'}\n"
        f"改动符号: {', '.join(group.symbols()) or '未识别'}\n"
        f"提交信息:\n{primary.message}\n\ndiff:\n{primary.diff(8000)}"
    )
    return build_prompt(_INTRO, material)


def render_group_document(group: CandidateGroup, fields: Dict[str, Any]) -> Dict[str, Any]:
    """按大模型结论生成文档，返回 ``{"text", "symbols", "stack_hints"}``。"""
    primary = group.primary
    symbols = clean_symbols(fields.get("symbols")) or group.symbols()
    hints = clean_symbols(fields.get("stack_hints")) or [s for s in symbols if "::" in s]
    paths = [f.path for c in group.commits for f in c.source_files()]
    merged = dict(fields)
    merged.setdefault("domain", guess_domain(paths))
    merged["title"] = str(fields.get("title") or clean_title(primary.subject))
    files = "\n".join(
        f"- `{primary.repo.relpath(f.path)}` (+{f.added} -{f.deleted})" for f in primary.source_files()
    )
    appendix = "\n".join([
        "## 原始提交信息",
        "",
        "```text",
        primary.message,
        "```",
        "",
        "## 改动文件",
        "",
        files or "- 无源码文件",
        "",
        "## 修复前后关键代码",
        "",
        diff_excerpt(group) or "（无 diff）",
    ])
    cards_note = f"，卡片 {', '.join(group.cards)}" if group.cards else ""
    text = render_document(
        merged,
        source_type="model_inferred",
        origin="commit_history",
        symbols=symbols,
        cards=group.cards,
        commits=group.shas,
        source_note=f"来源：{primary.repo.name}@{', '.join(group.shas)}（{primary.date}）{cards_note}。",
        appendix=appendix,
    )
    return {"text": text, "symbols": symbols, "stack_hints": hints}
