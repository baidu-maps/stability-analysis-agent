"""Runtime / Thread Analysis Agent：只回答线程与锁的问题。

数据来源是 Code Intelligence 的线程模型（thread / task edge / lock / access），
它与调用图是两张独立的图；覆盖范围是 executed-only，未观测到的关系一律降级。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional
import json

from core.agents.base import CAP_THREAD, understand_evidence
from core.agents.contract import (
    AgentReport, CONFIDENCE_HIGH, CONFIDENCE_LOW, CONFIDENCE_MEDIUM, Contradiction,
    Evidence, GRADE_FACT, GRADE_INFERENCE, GRADE_UNVERIFIED, MissingContext,
    STATUS_DEGRADED, STATUS_OK, Task,
)

_GRADE_BY_CONFIDENCE = {
    "confirmed": (GRADE_FACT, CONFIDENCE_HIGH),
    "likely": (GRADE_INFERENCE, CONFIDENCE_MEDIUM),
    "possible": (GRADE_UNVERIFIED, CONFIDENCE_LOW),
}


class ThreadAnalysisAgent:
    """检查跨线程竞争、锁覆盖与任务流。"""

    name = "thread_agent"

    def __init__(self, code_intelligence: Optional[Any] = None, *, llm: Any = None) -> None:
        self._ci = code_intelligence
        self._llm = llm
        self.capabilities = [CAP_THREAD]

    def run(self, task: Task) -> AgentReport:
        report = AgentReport(agent=self.name, task_id=task.task_id)
        model = self._model(report)
        if model is None:
            report.status = STATUS_DEGRADED
            report.reason = "thread model is unavailable"
            report.missing_context.append(MissingContext(
                kind="thread_model", detail="线程模型不可用（缺少代码根目录或运行期 trace）",
                suggestion="提供 --code-roots，或补充运行期线程 trace 以观测真实竞争。"))
            return report
        coverage = self._call(model, "coverage") or {}
        report.metrics["coverage"] = coverage
        if coverage.get("coverage_scope"):
            report.evidence.append(Evidence(
                source="thread-model", ref=str(coverage.get("scope_ref") or "thread_model"),
                grade=GRADE_UNVERIFIED if coverage.get("partial") else GRADE_INFERENCE,
                detail=f"线程模型覆盖范围: {coverage.get('coverage_scope')}",
                hypothesis_id=task.hypothesis_id))
        self._collect_sync(report, model, task)
        self._collect_flow(report, model, task)
        report.status = STATUS_OK if report.evidence else STATUS_DEGRADED
        report.confidence = self._confidence(report)
        report.summary = "已检查线程同步点与任务流。"
        understand_evidence(report, task, self._llm)
        return report

    def _collect_sync(self, report: AgentReport, model: Any, task: Task) -> None:
        sync = self._call(model, "synchronizations") or []
        if isinstance(sync, dict):
            report.metrics["synchronizations"] = sync
            sync = list(sync.get("locks") or []) + list(sync.get("accesses") or [])
        for item in sync:
            confidence = str(self._get(item, "confidence") or "possible")
            grade, _ = _GRADE_BY_CONFIDENCE.get(confidence, (GRADE_UNVERIFIED, CONFIDENCE_LOW))
            report.evidence.append(Evidence(
                source="thread-lock", ref=str(self._get(item, "ref") or self._get(item, "location") or self._get(item, "lock_id") or self._get(item, "lock") or ""),
                grade=grade, detail=str(self._get(item, "detail") or "静态/trace同步候选"),
                quote=json.dumps(item.to_dict() if hasattr(item, "to_dict") else item,
                                 ensure_ascii=False, default=str),
                hypothesis_id=task.hypothesis_id))
            if confidence == "possible":
                report.missing_context.append(MissingContext(
                    kind="unproven-sync",
                    detail=f"同步关系未证实: {self._get(item, 'detail') or ''}",
                    suggestion="补充运行期trace以验证同步关系"))

    def _collect_flow(self, report: AgentReport, model: Any, task: Task) -> None:
        for item in self._call(model, "task_flow") or []:
            report.evidence.append(Evidence(
                source="thread-task-flow",
                ref=str(self._get(item, "ref") or self._get(item, "source_function") or self._get(item, "from") or ""),
                grade=GRADE_INFERENCE,
                detail=str(self._get(item, "detail") or "任务传递"),
                quote=json.dumps(item.to_dict() if hasattr(item, "to_dict") else item,
                                 ensure_ascii=False, default=str),
                hypothesis_id=task.hypothesis_id))

    def _model(self, report: AgentReport) -> Optional[Any]:
        if self._ci is None:
            return None
        try:
            model = self._ci.thread_model()
            if hasattr(model, "build"):
                report.metrics["build"] = model.build()
            return model
        except Exception as exc:  # noqa: BLE001 - 降级路径
            report.missing_context.append(MissingContext(
                kind="thread_model", detail=f"线程模型调用失败: {exc}",
                suggestion="检查代码根目录是否可扫描。"))
            return None

    def _call(self, model: Any, method: str) -> Any:
        try:
            return getattr(model, method)()
        except Exception:  # noqa: BLE001 - 单能力降级
            return None

    @staticmethod
    def _get(item: Any, key: str, default: Any = "") -> Any:
        if isinstance(item, dict):
            return item.get(key, default)
        return getattr(item, key, default)

    @staticmethod
    def _confidence(report: AgentReport) -> str:
        grades = {item.grade for item in report.evidence}
        if GRADE_FACT in grades:
            return CONFIDENCE_HIGH
        if GRADE_INFERENCE in grades:
            return CONFIDENCE_MEDIUM
        return CONFIDENCE_LOW
