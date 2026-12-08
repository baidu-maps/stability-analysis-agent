"""Code Investigation Agent：代码智能引擎的子 Agent 外壳。

它不重写检索逻辑，只把 :class:`~core.intelligence.code_intelligence.CodeIntelligence`
的能力按任务裁剪成结构化证据：符号定位、调用关系、生命周期、近期 Git 修改。
引擎不可用的能力显式降级，不伪造结果。
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from core.agents.base import CAP_CODE, understand_evidence
from core.agents.contract import (
    AgentReport, CONFIDENCE_HIGH, CONFIDENCE_LOW, Evidence, GRADE_FACT,
    GRADE_INFERENCE, GRADE_UNVERIFIED, MissingContext, STATUS_DEGRADED, STATUS_OK, Task,
)


class CodeInvestigationAgent:
    """按任务调查符号实现、调用关系与近期修改。"""

    name = "code_agent"

    def __init__(self, code_intelligence: Optional[Any] = None, *, llm: Any = None) -> None:
        self._ci = code_intelligence
        self._llm = llm
        capabilities = [CAP_CODE]
        if code_intelligence is not None:
            try:
                available = code_intelligence.capabilities()
                capabilities.append("code-intelligence")
                self._capability_payload: Dict[str, Any] = (
                    available.to_dict() if hasattr(available, "to_dict") else dict(available or {}))
            except Exception:
                self._capability_payload = {}
        else:
            self._capability_payload = {}
        self.capabilities = capabilities

    def run(self, task: Task) -> AgentReport:
        report = AgentReport(agent=self.name, task_id=task.task_id)
        if self._ci is None:
            report.status = STATUS_DEGRADED
            report.reason = "code intelligence is not configured"
            report.missing_context.append(MissingContext(
                kind="code_roots", detail="未配置代码仓库根目录",
                suggestion="运行时加上 --code-roots <path> 以便检索实现与调用关系。"))
            return report
        symbols = list(task.symbols) or self._symbols_from_crash(task.crash)
        if not symbols:
            report.status = STATUS_DEGRADED
            report.reason = "no symbol to investigate"
            report.missing_context.append(MissingContext(
                kind="symbol", detail="任务未提供待查符号",
                suggestion="先完成符号化（04a）或指定可疑函数名。"))
            return report
        for symbol in symbols[:4]:
            self._collect_symbol(report, symbol, task)
        report.status = STATUS_OK if report.evidence else STATUS_DEGRADED
        report.confidence = CONFIDENCE_HIGH if report.fact_evidence else CONFIDENCE_LOW
        report.summary = f"已调查 {len(symbols)} 个符号的实现/调用/历史。"
        understand_evidence(report, task, self._llm)
        return report

    def _collect_symbol(self, report: AgentReport, symbol: str, task: Task) -> None:
        locations = self._safe(report, "locate_symbol", symbol) or []
        for location in locations[:3]:
            report.evidence.append(Evidence(
                source="code", ref=self._ref(location), grade=GRADE_FACT,
                detail=f"{symbol} 定义位置", hypothesis_id=task.hypothesis_id))
            path = getattr(location, "path", "") or (location.get("path") or location.get("file") if isinstance(location, dict) else "")
            context = self._safe(report, "search_code", "", mode="read_file", file_path=path,
                                 line_start=max(1, getattr(location, "line_start", 1)),
                                 line_end=max(1, getattr(location, "line_start", 1)) + 80) if path else None
            if isinstance(context, dict) and context.get("success"):
                report.evidence.append(Evidence(
                    source="code", ref=self._ref(location), grade=GRADE_FACT,
                    detail=f"{symbol} 源码上下文", quote=str(context.get("content") or context.get("snippet") or "")[:6000],
                    hypothesis_id=task.hypothesis_id))
        callers = self._safe(report, "find_callers", symbol) or []
        for relation in callers[:5]:
            report.evidence.append(Evidence(
                source="code-callgraph", ref=self._ref(relation), grade=GRADE_INFERENCE,
                detail=f"{symbol} 的调用方", hypothesis_id=task.hypothesis_id))
        if not callers:
            report.evidence.append(Evidence(
                source="code-callgraph", ref=symbol, grade=GRADE_UNVERIFIED,
                detail=f"未找到 {symbol} 的调用方（可能通过指针/虚函数间接调用）",
                hypothesis_id=task.hypothesis_id))
        history = self._safe(report, "find_history", "", symbol=symbol) or {}
        if isinstance(history, dict) and history.get("available"):
            report.evidence.append(Evidence(
                source="git", ref=str(history.get("file") or symbol), grade=GRADE_INFERENCE,
                detail=str(history.get("summary") or "近期修改"),
                hypothesis_id=task.hypothesis_id))
        for capability, payload in self._capability_payload.items():
            if isinstance(payload, dict) and payload.get("available") is False:
                report.missing_context.append(MissingContext(
                    kind=capability, detail=str(payload.get("reason") or "能力不可用"),
                    suggestion="补齐对应依赖（如 compile_commands.json / libclang）后重跑。"))

    @staticmethod
    def _symbols_from_crash(crash: Dict[str, Any]) -> List[str]:
        values = crash.get("symbols") or crash.get("functions") or []
        return [str(item) for item in values if str(item).strip()] if isinstance(values, list) else []

    @staticmethod
    def _ref(value: Any) -> str:
        if hasattr(value, "path"):
            return f"{value.path}:{getattr(value, 'line_start', 0)}"
        if hasattr(value, "file"):
            return str(value.file)
        if hasattr(value, "file_path"):
            line = getattr(value, "line_number", 0) or 0
            return f"{value.file_path}:{line}" if line else str(value.file_path)
        if isinstance(value, dict):
            path = str(value.get("file_path") or value.get("file") or "")
            line = value.get("line_number") or value.get("line") or 0
            return f"{path}:{line}" if line else path
        return str(value)

    def _safe(self, report: AgentReport, method: str, *args: Any, **kwargs: Any) -> Any:
        """引擎某能力抛错时降级为缺失信息，不影响其它证据。"""
        try:
            return getattr(self._ci, method)(*args, **kwargs)
        except Exception as exc:  # noqa: BLE001 - 降级路径
            report.missing_context.append(MissingContext(
                kind=method, detail=f"能力调用失败: {exc}",
                suggestion="检查代码根目录与索引是否可用。"))
            return None
