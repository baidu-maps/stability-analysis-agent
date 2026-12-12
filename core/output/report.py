#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一报告模型与渲染：CLI 的 final_output.md、daemon 的 /result 都从这里取。

``RunReport`` 只收集各阶段已有的结论（分析正文、门禁、评判、改码结果），
不重新计算；``render_markdown`` / ``render_json`` 负责输出格式。
"""

from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

_SUPPLEMENT_HEADING_RE = re.compile(
    r"^#{1,6}[ \t]+(?:\d+\.\s*)?需补充材料\s*$",
    re.MULTILINE,
)
_NEXT_HEADING_RE = re.compile(r"^#{1,6}[ \t]+\S", re.MULTILINE)
_EMPTY_FENCE_RE = re.compile(r"```(?:json)?[ \t]*\n?[ \t]*```", re.IGNORECASE)
_CONTROL_KEYS = {"agent_can_fetch_more", "context_requests", "next_action"}

REPORT_FILE = "final_report.json"
_LEVEL_LABELS = {"L0": "静态门禁", "L1": "编译验证", "L2": "运行复现"}
_STATUS_LABELS = {"passed": "通过", "failed": "未通过", "skipped": "未执行"}


def _dict(value: Any) -> Dict[str, Any]:
    """非 dict 一律当空 dict。"""
    return value if isinstance(value, dict) else {}


@dataclass
class RunReport:
    """一次运行对外的统一结论。"""

    run_id: str = ""
    status: str = ""
    analysis: str = ""
    structured: Dict[str, Any] = field(default_factory=dict)
    evaluation: Dict[str, Any] = field(default_factory=dict)
    verification_levels: Dict[str, Any] = field(default_factory=dict)
    judge: Dict[str, Any] = field(default_factory=dict)
    decision: str = ""
    fix: Dict[str, Any] = field(default_factory=dict)
    plan: Dict[str, Any] = field(default_factory=dict)
    termination_reason: str = ""

    @classmethod
    def from_result(cls, result: Dict[str, Any], *, run_id: str = "",
                    applied_fix: Optional[Dict[str, Any]] = None) -> "RunReport":
        """从工作流结果字典收集结论。"""
        value = _dict(result)
        metadata = _dict(value.get("metadata"))
        session = _dict(value.get("context_session"))
        judge = _dict(value.get("judge"))
        evaluation = _dict(value.get("evaluation_gates")) or _dict(session.get("evaluation"))
        applied = _dict(applied_fix) or _dict(value.get("applied_ai_fixes"))
        fix = {
            "applied": bool(applied.get("success")),
            "no_fix_reason": str(applied.get("no_fix_reason") or metadata.get("no_fix_reason") or "") or None,
            "changed_files": list(applied.get("changed_files") or []),
        }
        return cls(
            run_id=str(run_id or value.get("run_id") or ""),
            status=str(value.get("status") or ""),
            analysis=str(value.get("analysis") or ""),
            structured=_dict(metadata.get("structured_analysis")),
            evaluation=evaluation,
            verification_levels=_dict(judge.get("verification_levels")),
            judge={k: judge.get(k) for k in ("verdict", "confidence", "reasons") if k in judge},
            decision=str(_dict(value.get("decide")).get("decision") or value.get("decision") or ""),
            fix=fix,
            plan=_dict(session.get("plan_execution")),
            termination_reason=str(value.get("termination_reason") or session.get("termination_reason") or ""),
        )

    @classmethod
    def load(cls, report_dir: Path) -> Optional["RunReport"]:
        """从报告目录读取 final_report.json。"""
        try:
            payload = json.loads((Path(report_dir) / REPORT_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(payload, dict):
            return None
        known = {name for name in cls.__dataclass_fields__}
        return cls(**{key: value for key, value in payload.items() if key in known})

    def to_dict(self) -> Dict[str, Any]:
        """序列化。"""
        return {"schema_version": 1, **asdict(self)}


def evaluation_section(report: RunReport) -> str:
    """门禁与验证分级的说明段落；没有评估时返回空串。"""
    evaluation = report.evaluation
    if not evaluation.get("evaluated"):
        return ""
    lines: List[str] = ["### 自动评估结论", ""]
    status = str(evaluation.get("status") or "")
    if status == "passed":
        lines.append("- 静态门禁：通过（回复结构、证据与方案、改动记录）")
    elif status == "failed":
        failed = evaluation.get("failed_gates") or []
        names = "、".join(str(item.get("gate") or "") for item in failed if isinstance(item, dict)) or "未知"
        reason = str(evaluation.get("stop_reason") or "")
        lines.append(f"- 静态门禁：**未通过**（{names}；停止原因：{reason or '未知'}）")
        for item in failed[:6]:
            if isinstance(item, dict) and item.get("feedback"):
                text = str(item["feedback"]).splitlines()[0][:200]
                lines.append(f"  - `{item.get('gate')}`：{text}")
        if evaluation.get("blocks_apply"):
            lines.append("- 改码：改动类门禁未通过，修复代码未写入工作区，仅保留在上文供人工参考")
    else:
        lines.append("- 静态门禁：未执行")
    levels = _dict(report.verification_levels.get("levels"))
    for level in ("L1", "L2"):
        state = _STATUS_LABELS.get(str(levels.get(level) or "skipped"), "未执行")
        lines.append(f"- {_LEVEL_LABELS[level]}：{state}")
    if str(levels.get("L1") or "skipped") != "passed":
        lines.append("- 说明：本结论未经过编译和运行验证")
    return "\n".join(lines) + "\n"


def _json_object_spans(text: str) -> List[tuple]:
    """返回文本里花括号配平的 JSON 对象区间。"""
    spans: List[tuple] = []
    index = 0
    length = len(text)
    while index < length:
        if text[index] != "{":
            index += 1
            continue
        start = index
        depth = 0
        in_string = False
        escaped = False
        cursor = index
        while cursor < length:
            char = text[cursor]
            if in_string:
                if escaped:
                    escaped = False
                elif char == "\\":
                    escaped = True
                elif char == '"':
                    in_string = False
            elif char == '"':
                in_string = True
            elif char == "{":
                depth += 1
            elif char == "}":
                depth -= 1
                if depth == 0:
                    spans.append((start, cursor + 1))
                    break
            cursor += 1
        index = cursor + 1 if cursor < length else length
    return spans


def _is_control_object(blob: str) -> bool:
    """只含多轮控制字段的对象不进入对外报告。"""
    try:
        payload = json.loads(blob)
    except ValueError:
        return False
    if not isinstance(payload, dict) or "agent_can_fetch_more" not in payload:
        return False
    return set(payload).issubset(_CONTROL_KEYS)


def present_analysis(text: str) -> str:
    """去掉对外报告不展示的补充材料章节和 Agent 控制 JSON。"""
    body = str(text or "")
    heading = _SUPPLEMENT_HEADING_RE.search(body)
    if heading is not None:
        rest = body[heading.end():]
        nxt = _NEXT_HEADING_RE.search(rest)
        end = heading.end() + nxt.start() if nxt else len(body)
        body = body[:heading.start()] + body[end:]
    pieces: List[str] = []
    cursor = 0
    for start, end in _json_object_spans(body):
        if not _is_control_object(body[start:end]):
            continue
        pieces.append(body[cursor:start])
        cursor = end
    pieces.append(body[cursor:])
    body = _EMPTY_FENCE_RE.sub("", "".join(pieces))
    body = re.sub(r"\n{3,}", "\n\n", body).strip()
    return body


def render_markdown(report: RunReport) -> str:
    """对外分析正文。不附带补充材料、控制 JSON 和自动评估结论。"""
    body = present_analysis(report.analysis)
    return body + ("\n" if body else "")


def render_json(report: RunReport) -> str:
    """JSON 文本。"""
    return json.dumps(report.to_dict(), ensure_ascii=False, indent=2) + "\n"


def write_report(report_dir: Path, report: RunReport) -> Path:
    """写出 final_report.json，返回路径。"""
    path = Path(report_dir) / REPORT_FILE
    path.write_text(render_json(report), encoding="utf-8")
    return path
