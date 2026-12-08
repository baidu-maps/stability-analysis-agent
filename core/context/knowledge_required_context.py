#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""领域知识要求的栈函数和行窗，终局前必须有正文。"""

from __future__ import annotations

import re
from typing import Any, List, Sequence

_KNOWLEDGE_HEADER = "## 代码库领域知识"
_FUNC_SRC_HEADER = "## 函数源码"
_QUALIFIED_RE = re.compile(
    r"(?:`)?((?:[A-Z][A-Za-z0-9_]*)(?:::(?:~?[A-Za-z_][A-Za-z0-9_]*))+)\(?(?:`)?"
)
_READ_RANGE_RE = re.compile(
    r"`([^`\n]+\.(?:cpp|cc|cxx|c|h|hpp|hh|hxx|m|mm))`"
    r"[^\n]{0,80}?第\s*(\d+)\s*[\-\u2013\u2014]\s*(\d+)\s*行"
)
_READ_CACHE_ATTR = "_knowledge_read_cache"
_SKIP_MARKERS = ("std::", "std::__", "operator", "shared_ptr", "unique_ptr")


def _section_after(text: str, header: str) -> str:
    """返回某个二级标题到下一个二级标题之间的正文。"""
    start = text.find(header)
    if start < 0:
        return ""
    rest = text[start + len(header):]
    nxt = re.search(r"\n## ", rest)
    return rest if nxt is None else rest[: nxt.start()]


def _looks_like_project_symbol(symbol: str) -> bool:
    """过滤标准库、allocator 与运算符。"""
    text = str(symbol or "").strip()
    if "::" not in text:
        return False
    lowered = text.lower()
    if any(marker in lowered for marker in _SKIP_MARKERS):
        return False
    tail = text.split("::")[-1]
    if tail.startswith("_"):
        return False
    return True


def missing_knowledge_stack_functions(prompt: str) -> List[str]:
    """知识章节点名、栈上出现、但「函数源码」没有完整体的工程函数。"""
    text = str(prompt or "")
    knowledge = _section_after(text, _KNOWLEDGE_HEADER)
    if not knowledge.strip():
        return []
    source = _section_after(text, _FUNC_SRC_HEADER)
    named: List[str] = []
    seen = set()
    for match in _QUALIFIED_RE.finditer(knowledge):
        symbol = match.group(1).strip()
        if not _looks_like_project_symbol(symbol) or symbol in seen:
            continue
        seen.add(symbol)
        named.append(symbol)
    missing: List[str] = []
    for symbol in named:
        if symbol not in text:
            continue
        short = symbol.split("::")[-1]
        if symbol in source or f"::{short}" in source:
            continue
        missing.append(symbol)
    return missing[:6]


def build_prefetch_requests(symbols: Sequence[str]) -> List[dict]:
    """把缺失符号编成 function 请求。"""
    requests: List[dict] = []
    for symbol in symbols:
        name = str(symbol or "").strip()
        if not name:
            continue
        requests.append(
            {
                "type": "function",
                "symbol": name,
                "reason": "领域知识点名且出现在崩溃栈，首轮必须有完整函数体",
                "priority": "critical",
                "expected_return_form": "function_source",
            }
        )
    return requests


def _snippet_text(item: Any) -> str:
    """从 resolver 结果取出函数体；成功项可能只有 snippet 列表、没有 content。"""
    if not isinstance(item, dict):
        return ""
    snippet = item.get("snippet")
    if isinstance(snippet, list) and snippet:
        return "\n".join(str(line) for line in snippet)
    return str(item.get("content") or item.get("source_content") or "").strip()


def format_prefetched_function_source(item: Any) -> str:
    """把已定位的函数体编成「函数源码」块，直接写入首轮提示，避开 24k evidence 预算。"""
    if not isinstance(item, dict):
        return ""
    body = _snippet_text(item)
    if not body.strip():
        return ""
    request = item.get("request") if isinstance(item.get("request"), dict) else {}
    signature = str(
        item.get("function_signature") or request.get("symbol") or ""
    ).strip()
    if not signature:
        return ""
    file_path = str(item.get("file") or request.get("file") or "N/A").strip() or "N/A"
    return "\n".join(
        [
            f"#### 函数源码: {signature}",
            f"- 文件: {file_path}",
            "- 来源标签: 领域知识栈函数, 预取",
            "- 代码片段:",
            body,
            "",
        ]
    )


def insert_function_source_blocks(prompt: str, blocks: Sequence[str]) -> str:
    """把预取函数体插入「函数源码」节，避免再走会裁掉它的 build_prompt。"""
    text = str(prompt or "")
    usable = [str(block).strip() for block in blocks if str(block).strip()]
    if not usable:
        return text
    chunk = "\n\n".join(usable)
    start = text.find(_FUNC_SRC_HEADER)
    if start < 0:
        return text.rstrip() + "\n\n" + _FUNC_SRC_HEADER + "\n\n" + chunk + "\n"
    rest_start = start + len(_FUNC_SRC_HEADER)
    rest = text[rest_start:]
    nxt = re.search(r"\n## ", rest)
    if nxt is None:
        return text.rstrip() + "\n\n" + chunk + "\n"
    insert_at = rest_start + nxt.start()
    return text[:insert_at].rstrip() + "\n\n" + chunk + "\n" + text[insert_at:]


def inject_resolved_function_sources(prompt: str, resolved: Sequence[Any]) -> str:
    """把 resolve 成功的函数体插入提示词的「函数源码」。"""
    blocks = [format_prefetched_function_source(item) for item in resolved]
    return insert_function_source_blocks(prompt, blocks)


def knowledge_read_ranges(prompt: str) -> List[Dict[str, Any]]:
    """领域知识里写明的源码路径和行号。"""
    knowledge = _section_after(str(prompt or ""), _KNOWLEDGE_HEADER)
    found: List[Dict[str, Any]] = []
    seen = set()
    for match in _READ_RANGE_RE.finditer(knowledge):
        path = match.group(1).strip()
        start = int(match.group(2))
        end = int(match.group(3))
        if end < start:
            start, end = end, start
        key = (path, start, end)
        if key in seen:
            continue
        seen.add(key)
        found.append({"file": path, "line_number": start, "line_end": end})
        if len(found) >= 5:
            break
    return found


def _file_matches(actual: str, wanted: str) -> bool:
    """绝对路径或相对路径是否指向知识里的那个文件。"""
    left = str(actual or "").replace("\\", "/").rstrip("/")
    right = str(wanted or "").replace("\\", "/").lstrip("/")
    return bool(right) and (left == right or left.endswith("/" + right))


def _span(item: Dict[str, Any]) -> tuple:
    """从 read_file 结果或账本条目取出起止行。"""
    request = item.get("request") if isinstance(item.get("request"), dict) else {}
    provenance = item.get("provenance") if isinstance(item.get("provenance"), dict) else {}

    def _as_int(value: Any) -> int:
        try:
            return int(value or 0)
        except (TypeError, ValueError):
            return 0

    start = _as_int(
        item.get("snippet_start_line")
        or item.get("line_start")
        or provenance.get("line_start")
        or item.get("line_number")
        or request.get("line_number")
    )
    end = _as_int(
        item.get("snippet_end_line")
        or item.get("line_end")
        or provenance.get("line_end")
        or request.get("line_end")
    )
    return start, end


def range_covered(item: Any, wanted: Dict[str, Any]) -> bool:
    """一次成功的 read_file 是否盖住知识要求的行窗。"""
    if not isinstance(item, dict):
        return False
    success = item.get("success") is True or str(item.get("status") or "") == "success"
    if not success:
        return False
    request = item.get("request") if isinstance(item.get("request"), dict) else {}
    kind = str(item.get("context_type") or item.get("type") or request.get("type") or "")
    if kind and kind != "read_file":
        return False
    file_text = str(item.get("file") or request.get("file") or "")
    if not _file_matches(file_text, str(wanted.get("file") or "")):
        return False
    start, end = _span(item)
    need_start = int(wanted.get("line_number") or 0)
    need_end = int(wanted.get("line_end") or 0)
    if start <= 0 or end < start:
        return False
    return start <= need_start and end >= need_end


def _prompt_without_knowledge(prompt: str) -> str:
    """去掉知识章节，避免「第 N–M 行」被当成已经读过。"""
    text = str(prompt or "")
    knowledge = _section_after(text, _KNOWLEDGE_HEADER)
    if not knowledge:
        return text
    return text.replace(knowledge, "", 1)


def _prompt_covers_range(prompt: str, wanted: Dict[str, Any]) -> bool:
    """提示词正文里已经印出该文件的行号范围。"""
    visible = _prompt_without_knowledge(prompt)
    path = str(wanted.get("file") or "")
    if not path or path not in visible:
        return False
    marker = "行号范围: {0}～{1}".format(wanted.get("line_number"), wanted.get("line_end"))
    start = 0
    while True:
        at = visible.find(path, start)
        if at < 0:
            return False
        if marker in visible[at:at + 800]:
            return True
        start = at + len(path)


def ranges_absent_from_prompt(prompt: str) -> List[Dict[str, Any]]:
    """知识要求的行窗里，当前提示词还没有正文的那些。"""
    return [
        item for item in knowledge_read_ranges(prompt)
        if not _prompt_covers_range(prompt, item)
    ]


def build_read_range_requests(ranges: Sequence[Dict[str, Any]]) -> List[dict]:
    """把缺失行窗编成 read_file 请求。"""
    requests: List[dict] = []
    for item in ranges:
        path = str(item.get("file") or "").strip()
        if not path:
            continue
        requests.append({
            "type": "read_file",
            "symbol": "",
            "file": path,
            "line_number": int(item.get("line_number") or 1),
            "line_end": int(item.get("line_end") or 1),
            "reason": "领域知识指定的行号还没有读到，终局前必须取回这段正文",
            "priority": "critical",
            "expected_return_form": "file_snippet",
        })
    return requests


def remember_knowledge_reads(context_engine: Any, resolved: Sequence[Any]) -> None:
    """记住已经读到的行窗，提示词被重建后还能再插回去。"""
    cache = getattr(context_engine, _READ_CACHE_ATTR, None)
    if not isinstance(cache, list):
        cache = []
        setattr(context_engine, _READ_CACHE_ATTR, cache)
    for item in resolved or []:
        if isinstance(item, dict) and item.get("success") is True:
            cache.append(item)


def cached_reads_for(
    context_engine: Any,
    missing: Sequence[Dict[str, Any]],
) -> tuple:
    """把缓存里能盖住的行窗分出来，剩下的仍要向代码库读取。"""
    cache = getattr(context_engine, _READ_CACHE_ATTR, None)
    cached = list(cache) if isinstance(cache, list) else []
    hits: List[Dict[str, Any]] = []
    pending: List[Dict[str, Any]] = []
    for wanted in missing:
        match = next((item for item in cached if range_covered(item, wanted)), None)
        if match is None:
            pending.append(wanted)
        else:
            hits.append(match)
    return hits, pending


def format_prefetched_read_range(item: Any) -> str:
    """把 read_file 结果编成带行号范围的源码块。"""
    if not isinstance(item, dict) or item.get("success") is not True:
        return ""
    body = _snippet_text(item)
    if not body.strip():
        return ""
    request = item.get("request") if isinstance(item.get("request"), dict) else {}
    path = str(item.get("file") or request.get("file") or "").strip()
    start, end = _span(item)
    if not path or start <= 0:
        return ""
    return "\n".join([
        "#### 函数源码: {0}:{1}-{2}".format(path, start, end),
        "- 文件: {0}".format(path),
        "- 行号范围: {0}～{1}".format(start, end),
        "- 来源标签: 领域知识行窗, 预取",
        "- 代码片段:",
        body,
        "",
    ])


def inject_resolved_read_ranges(prompt: str, resolved: Sequence[Any]) -> str:
    """把读到的行窗插入「函数源码」。"""
    blocks = [format_prefetched_read_range(item) for item in resolved]
    return insert_function_source_blocks(prompt, blocks)


def prefetch_knowledge_read_ranges(context_engine: Any, prompt: str) -> str:
    """首轮前按领域知识的路径和行号读取正文。"""
    missing = ranges_absent_from_prompt(prompt)
    if not missing:
        return prompt
    resolved = context_engine.resolve_requests(
        build_read_range_requests(missing),
        round_index=0,
    )
    remember_knowledge_reads(context_engine, resolved)
    injected = inject_resolved_read_ranges(prompt, resolved)
    return injected if injected != prompt else prompt


def prefetch_missing_knowledge_functions(
    context_engine: Any,
    *,
    stable_prompt: str,
    assembled_prompt: str,
) -> str:
    """在首轮模型调用前补齐知识要求的栈函数；失败时原样返回 assembled_prompt。"""
    prompt = assembled_prompt or stable_prompt
    missing = missing_knowledge_stack_functions(prompt)
    if not missing:
        return prompt
    requests = build_prefetch_requests(missing)
    if not requests:
        return prompt
    resolved = context_engine.resolve_requests(requests, round_index=0)
    injected = inject_resolved_function_sources(prompt, resolved)
    if injected == prompt:
        return prompt
    return injected
