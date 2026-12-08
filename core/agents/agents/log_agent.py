"""Log Agent：把不规范的日志整理成主 Agent 可分析的结构。

确定性程序负责解析（正则抽取 signal / 线程 / 栈帧），只有解析失败时才交给
LLM 兜底；无论成功与否都产出面向用户的材料整改建议（``guidance``）。
"""
from __future__ import annotations

import re
from typing import Any, Callable, Dict, List, Optional

from core.agents.base import CAP_LOG
from core.agents.contract import (
    AgentReport, CONFIDENCE_HIGH, CONFIDENCE_LOW, CONFIDENCE_MEDIUM, Evidence,
    GRADE_FACT, GRADE_INFERENCE, GRADE_UNVERIFIED, MissingContext, STATUS_DEGRADED,
    STATUS_OK, Task,
)

_SIGNAL_RE = re.compile(r"\b(SIG[A-Z]+|EXC_[A-Z_]+|SIGSEGV|SIGABRT)\b")
#: 两种线程写法：显式标签 ``thread: X`` 或以 Thread 结尾的名字 ``RenderThread``。
_THREAD_LABEL_RE = re.compile(r"(?:thread|Thread|线程)[ \t]*[:#-][ \t]*([A-Za-z0-9_.\-]+)")
_THREAD_NAME_RE = re.compile(r"\b([A-Za-z0-9_]*[A-Z][A-Za-z0-9_]*(?:Thread|线程))\b")
_FRAME_RE = re.compile(r"^\s*(\d+)[ \t]+(.+?)[ \t]*\+[ \t]*(\d+)\b", re.M)
_TIMESTAMP_RE = re.compile(r"\b\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?\b")
_HEADER_HINTS = ("backtrace", "stack", "crash", "signal", "fault", "abort", "thread")


class LogNormalizationAgent:
    """把原始日志规整成 ``normalized`` 结构，并给出材料整改建议。"""

    name = "log_agent"

    def __init__(self, *, llm: Optional[Callable[[str], str]] = None) -> None:
        self._llm = llm
        self.capabilities = [CAP_LOG]

    def run(self, task: Task) -> AgentReport:
        raw = str(task.crash.get("raw_log") or task.context.get("raw_log") or "")
        report = AgentReport(agent=self.name, task_id=task.task_id, summary="")
        parsed = task.context.get("parse_result") or task.crash.get("parse_result")
        if isinstance(parsed, dict) and parsed:
            report.status = STATUS_OK
            report.confidence = CONFIDENCE_HIGH
            report.summary = "复用确定性parser产物，不重复LLM解析。"
            report.metrics["normalized"] = parsed
            report.evidence.append(Evidence(source="log", ref="parse_result",
                                            grade=GRADE_FACT, detail=report.summary))
            return report
        if not raw.strip():
            report.status = STATUS_DEGRADED
            report.reason = "raw log is empty"
            report.missing_context.append(MissingContext(
                kind="raw_log", detail="未提供原始日志文本", blocking=True,
                suggestion="请提供完整 crash 日志（含 signal、线程名与完整调用栈）。"))
            report.guidance.append("补齐原始日志：至少需要 signal/异常类型、崩溃线程名、完整调用栈。")
            return report
        normalized, matched = self._normalize(raw)
        report.evidence.append(Evidence(
            source="log", ref="raw_log", grade=GRADE_FACT if matched else GRADE_UNVERIFIED,
            detail=f"匹配到 {matched} 个结构字段",
            quote=_TIMESTAMP_RE.search(raw).group(0) if _TIMESTAMP_RE.search(raw) else ""))
        report.metrics["matched_fields"] = matched
        report.metrics["normalized"] = normalized
        if matched >= 3:
            report.status = STATUS_OK
            report.confidence = CONFIDENCE_HIGH
            report.summary = "日志结构可解析，已规整 signal/线程/栈帧。"
            return report
        report.status = STATUS_DEGRADED
        report.confidence = CONFIDENCE_MEDIUM
        report.summary = f"日志仅解析出 {matched} 个结构字段，需要用户补充材料或 LLM 兜底。"
        report.guidance.extend(self._guidance(normalized, matched))
        report.missing_context.extend(self._missing(normalized, matched))
        if matched == 0 and self._llm is not None:
            # 规则完全失效才用 LLM 兜底，避免把不确定性前移。
            extracted = str(self._llm(raw[:4000]) or "").strip()
            report.metrics["llm_used"] = True
            report.evidence.append(Evidence(
                source="log-llm", ref="raw_log", grade=GRADE_INFERENCE,
                detail=extracted or "LLM 未能抽取结构字段"))
        return report

    @staticmethod
    def _normalize(raw: str) -> tuple[Dict[str, Any], int]:
        signal = _SIGNAL_RE.search(raw)
        thread = _THREAD_LABEL_RE.search(raw) or _THREAD_NAME_RE.search(raw)
        frames = _FRAME_RE.findall(raw)
        normalized: Dict[str, Any] = {
            "signal": signal.group(1) if signal else "",
            "thread": thread.group(1) if thread else "",
            "frames": [f"{group.split()[-1]}+{offset}" for _, group, offset in frames[:32]],
            "timestamp": _TIMESTAMP_RE.search(raw).group(0) if _TIMESTAMP_RE.search(raw) else "",
        }
        matched = sum(1 for key in ("signal", "thread", "timestamp") if normalized[key])
        matched += 1 if normalized["frames"] else 0
        return normalized, matched

    @staticmethod
    def _guidance(normalized: Dict[str, Any], matched: int) -> List[str]:
        tips: List[str] = []
        if not normalized["signal"]:
            tips.append("日志缺少 signal/异常类型：请保留包含 SIGSEGV/SIGABRT/EXC_* 的那一段。")
        if not normalized["thread"]:
            tips.append("日志缺少崩溃线程名：请确认抓取的是崩溃线程（如 RenderThread）而不是主线程。")
        if not normalized["frames"]:
            tips.append("未识别到带偏移的栈帧：请提供已符号化的完整调用栈，或先用 04a 产物。")
        if matched < 2:
            tips.append("可先按 parse_log_only 跑一遍解析，把 01/03 产物一并提供。")
        return tips

    @staticmethod
    def _missing(normalized: Dict[str, Any], matched: int) -> List[MissingContext]:
        items: List[MissingContext] = []
        if not normalized["signal"]:
            items.append(MissingContext(kind="signal", detail="缺少 signal/异常类型",
                                        suggestion="补充崩溃信号行"))
        if not normalized["thread"]:
            items.append(MissingContext(kind="thread_name", detail="缺少崩溃线程名",
                                        suggestion="补充崩溃线程名与线程列表"))
        if not normalized["frames"]:
            items.append(MissingContext(kind="stack_frames", detail="缺少符号化调用栈",
                                        blocking=matched == 0,
                                        suggestion="提供符号化后的完整调用栈"))
        return items
