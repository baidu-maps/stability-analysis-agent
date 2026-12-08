"""主 Agent 的子 Agent 调度器：按问题特征挑选，而不是每次都全调。

路由规则（可配置覆盖）：
- 日志混乱/字段缺失 → Log Agent
- 默认 → Code Agent
- 怀疑线程竞争（多线程、锁关键字、线程名命中）→ Thread Agent
- 已有修复方案 → Verify Agent
- 知识挖掘始终异步，不占同步预算
"""
from __future__ import annotations

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Callable, Dict, List, Optional, Sequence

from core.agents.base import AgentRegistry, CAP_CODE, CAP_LOG, CAP_THREAD, CAP_VERIFY
from core.agents.budget import (
    AgentBudget, ReportCache, STOP_CONTRADICTION, STOP_ENOUGH_EVIDENCE, STOP_NONE,
    enough_evidence, has_contradiction,
)
from core.agents.contract import (
    AgentReport, Contradiction, Evidence, Hypothesis, MissingContext, STATUS_FAILED,
    Task, payload_hash,
)

logger = logging.getLogger(__name__)

#: 触发 Thread Agent 的关键字（含崩溃栈常见的线程/锁/同步符号）。
_THREAD_HINTS = ("thread", "线程", "render", "main", "worker", "queue", "mutex",
                 "lock", "cond", "race", "deadlock", "join",
                 # 崩溃栈层面的线程/锁/同步语义符号（不只看关键字，也覆盖栈帧函数名）。
                 "pthread", "futex", "condvar", "semaphore", "dispatch", "glthread",
                 "taskflow", "critical", "shared_lock", "unique_lock", "atomic", "barrier")
#: 判定日志不规范的信号：解析字段过少或显式标记。
_LOG_MALFORMED_KEYS = ("log_malformed", "malformed", "unstructured")


@dataclass
class RouteRule:
    """一条路由规则：命中 ``hints`` 且 ``predicate`` 为真时选中 ``agent``。"""

    agent: str
    capability: str
    hints: Sequence[str] = ()
    requires: Sequence[str] = ()


@dataclass
class DispatchResult:
    """一次派发的结果：结构化报告 + 停止原因 + 预算快照。"""

    reports: List[AgentReport] = field(default_factory=list)
    selected: List[str] = field(default_factory=list)
    stop_reason: str = STOP_NONE
    budget: Dict[str, Any] = field(default_factory=dict)
    cache_hits: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "selected": list(self.selected),
            "stop_reason": self.stop_reason,
            "reports": [item.to_dict() for item in self.reports],
            "budget": dict(self.budget),
            "cache_hits": list(self.cache_hits),
        }


DEFAULT_RULES = (
    RouteRule(agent="log_agent", capability=CAP_LOG, hints=_LOG_MALFORMED_KEYS),
    RouteRule(agent="code_agent", capability=CAP_CODE),
    RouteRule(agent="thread_agent", capability=CAP_THREAD, hints=_THREAD_HINTS),
    RouteRule(agent="verify_agent", capability=CAP_VERIFY, requires=("fix_proposed", "hypotheses")),
)


def report_from_dict(agent: str, task_id: str, payload: Dict[str, Any]) -> AgentReport:
    """从缓存字典还原完整报告（证据不能丢）。"""
    def _build(cls: Any, items: Any) -> List[Any]:
        return [item for item in (cls.from_mapping(value) for value in items or [])
                if item is not None]

    return AgentReport(
        agent=str(payload.get("agent") or agent),
        task_id=str(payload.get("task_id") or task_id),
        status=str(payload.get("status") or "ok"),
        summary=str(payload.get("summary") or ""),
        confidence=str(payload.get("confidence") or "low"),
        evidence=_build(Evidence, payload.get("evidence")),
        hypotheses=_build(Hypothesis, payload.get("hypotheses")),
        missing_context=_build(MissingContext, payload.get("missing_context")),
        contradictions=_build(Contradiction, payload.get("contradictions")),
        guidance=[str(item) for item in payload.get("guidance") or []],
        metrics=dict(payload.get("metrics") or {}),
        reason=str(payload.get("reason") or ""),
    )


class AgentDispatcher:
    """按特征挑选子 Agent，受控并行，带缓存与停止判定。"""

    def __init__(self, registry: AgentRegistry, *,
                 budget: Optional[AgentBudget] = None,
                 rules: Optional[Sequence[RouteRule]] = None,
                 cache: Optional[ReportCache] = None,
                 model_config: Optional[Dict[str, Any]] = None,
                 runner: Optional[Callable[..., Any]] = None) -> None:
        self._registry = registry
        self.budget = budget or AgentBudget()
        self._rules = list(rules or DEFAULT_RULES)
        self._cache = cache or ReportCache()
        self._model_config = dict(model_config or {})
        self._runner = runner
        #: 跨轮累积的上游结论（去重后），审核型子 Agent 依赖它。
        self._history: List[AgentReport] = []
        self._history_evidence: List[Evidence] = []
        #: 异步子 Agent 回流的结论，主循环按轮取走。
        self._async_reports: List[AgentReport] = []
        self._async_lock = threading.Lock()

    # ==================== 路由 ====================

    def route(self, features: Optional[Dict[str, Any]] = None) -> List[str]:
        """返回候选子 Agent 名称（未裁剪，由预算裁剪）。"""
        values = dict(features or {})
        selected: List[str] = []
        for rule in self._rules:
            if rule.agent in selected:
                continue
            if not self._registry.get(rule.agent):
                continue
            if rule.requires and not any(values.get(key) for key in rule.requires):
                continue
            if rule.hints and not any(self._hit(values, hint) for hint in rule.hints):
                continue
            selected.append(rule.agent)
        return selected

    @staticmethod
    def _hit(features: Dict[str, Any], hint: str) -> bool:
        if features.get(hint):
            return True
        blob = " ".join(str(value) for value in features.values()).lower()
        return str(hint).lower() in blob

    # ==================== 派发 ====================

    def dispatch(self, task: Task, *, features: Optional[Dict[str, Any]] = None) -> DispatchResult:
        candidates = self.route(features)
        selected = self.budget.select(candidates)
        result = DispatchResult(selected=selected)
        if not selected:
            result.stop_reason = STOP_NONE
            result.budget = self.budget.to_dict()
            return result
        # 独立调查任务允许并行；Verify 依赖上游结论，放到最后串行跑。
        parallel = [name for name in selected if name != "verify_agent"]
        serial = [name for name in selected if name == "verify_agent"]
        if parallel:
            self._run_group(parallel, task, result, parallel_allowed=True)
        for name in serial:
            if result.stop_reason:
                break
            # 审核型子 Agent 必须看到上游结论，否则只会判「无可审证据」。
            self._run_one(name, self._with_upstream(name, task, result), result)
        if not result.stop_reason:
            if has_contradiction(result.reports):
                result.stop_reason = STOP_CONTRADICTION
            elif enough_evidence(result.reports, min_facts=self.budget.min_facts_to_stop):
                result.stop_reason = STOP_ENOUGH_EVIDENCE
        self._remember(result.reports)
        result.budget = self.budget.to_dict()
        result.budget["cache"] = self._cache.stats()
        return result

    def _with_upstream(self, name: str, task: Task, result: DispatchResult) -> Task:
        """给审核型子 Agent 补上历史结论与当前假设 id。"""
        context = dict(task.context or {})
        context["reports"] = [item.to_dict() for item in self._history] + [item.to_dict() for item in result.reports]
        hypotheses = context.get("hypotheses") or []
        hypothesis_id = str(task.hypothesis_id or "")
        if not hypothesis_id and hypotheses and isinstance(hypotheses[0], dict):
            hypothesis_id = str(hypotheses[0].get("hypothesis_id") or hypotheses[0].get("id") or "")
        return Task(task_id=task.task_id, agent=name, goal=task.goal, symbols=list(task.symbols),
                    files=list(task.files), crash=dict(task.crash),
                    hypothesis_id=hypothesis_id, context=context)

    def _remember(self, reports: List[AgentReport]) -> None:
        """跨轮累积去重后的证据，供后续审核与停止判定。"""
        for report in reports:
            seen = {(item.source, item.ref, item.detail) for item in self._history_evidence}
            fresh = [item for item in report.evidence
                     if (item.source, item.ref, item.detail) not in seen]
            if not fresh:
                continue
            self._history_evidence.extend(fresh)
            self._history.append(AgentReport(
                agent=report.agent, task_id=report.task_id, status=report.status,
                summary=report.summary, confidence=report.confidence, evidence=fresh,
                hypotheses=list(report.hypotheses), missing_context=list(report.missing_context),
                contradictions=list(report.contradictions), guidance=list(report.guidance),
                metrics=dict(report.metrics), reason=report.reason))

    def _run_group(self, names: List[str], task: Task, result: DispatchResult,
                   *, parallel_allowed: bool) -> None:
        workers = max(1, min(self.budget.max_parallel, len(names))) if parallel_allowed else 1
        if workers == 1:
            for name in names:
                if result.stop_reason:
                    break
                self._run_one(name, task, result)
            return
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futures = {pool.submit(self._call, name, task): name for name in names}
            for future, name in futures.items():
                report = future.result()
                if report is not None:
                    result.reports.append(report)

    def _run_one(self, name: str, task: Task, result: DispatchResult) -> None:
        report = self._call(name, task)
        if report is not None:
            result.reports.append(report)

    def _call(self, name: str, task: Task) -> Optional[AgentReport]:
        """单个子 Agent 的调用边界：预算、缓存、异常隔离都在这里。"""
        agent = self._registry.get(name)
        if agent is None:
            return self._registry.skipped(name, task, "agent is not registered")
        key = ReportCache.key(task, model_config=self._model_config, agent=name,
                              revision=str(task.context.get("revision") or ""))
        cached = self._cache.get(key)
        if cached:
            # 缓存命中也要带完整证据，否则审核型子 Agent 会判「无可审证据」。
            cached["reason"] = "cache-hit"
            return report_from_dict(name, task.task_id, cached)
        stop = self.budget.acquire(name)
        if stop:
            return self._registry.skipped(name, task, stop)
        try:
            if self._runner is not None:
                report = self._runner(agent, task)
            else:
                report = agent.run(task)
        except Exception as exc:  # noqa: BLE001 - 子 Agent 失败不影响主链路
            logger.warning("子 Agent '%s' 失败: %s", name, exc)
            return AgentReport(agent=name, task_id=task.task_id, status=STATUS_FAILED,
                               reason=str(exc))
        usage = (report.metrics or {}).get("token_usage")
        stop = self.budget.record_usage(usage)
        if stop:
            report.reason = stop
        self._cache.put(key, report)
        return report

    # ==================== 异步结论回流 ====================

    def push_async(self, report: AgentReport) -> None:
        """异步子 Agent（如知识挖掘）把结论交回主循环。"""
        with self._async_lock:
            self._async_reports.append(report)
        self._remember([report])

    def drain_async(self) -> List[AgentReport]:
        """取走异步结论，供主循环注入下一轮提示词。"""
        with self._async_lock:
            items = self._async_reports
            self._async_reports = []
        return items


def build_default_registry(*, code_intelligence: Optional[Any] = None,
                          verification_provider: Optional[Any] = None,
                          llm: Optional[Callable[[str], str]] = None,
                          code_roots: Optional[List[str]] = None,
                          knowledge_home: Optional[str] = None,
                          knowledge_agent: Any = None) -> AgentRegistry:
    """装配默认子 Agent 集合；未配置的能力由各自 Agent 显式降级。"""
    from core.agents.agents.code_agent import CodeInvestigationAgent
    from core.agents.agents.knowledge_agent import KnowledgeMiningAgent
    from core.agents.agents.log_agent import LogNormalizationAgent
    from core.agents.agents.thread_agent import ThreadAnalysisAgent
    from core.agents.agents.verify_agent import VerificationAgent

    return AgentRegistry([
        LogNormalizationAgent(llm=llm),
        CodeInvestigationAgent(code_intelligence, llm=llm),
        ThreadAnalysisAgent(code_intelligence, llm=llm),
        VerificationAgent(verification_provider, llm=llm),
        knowledge_agent if knowledge_agent is not None else KnowledgeMiningAgent(code_roots, home=knowledge_home, llm=llm),
    ])
