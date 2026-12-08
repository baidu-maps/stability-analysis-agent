"""把多 Agent 调度接到主分析循环的 hook 适配器。

主循环只多一个可选 hook：给出本轮任务描述，拿回结构化 ``AgentReport`` 列表。
调度、预算、缓存、停止判定都在 :class:`~core.agents.dispatcher.AgentDispatcher` 里，
循环内部逻辑不变。
"""
from __future__ import annotations

import logging
from typing import Any, Callable, Dict, List, Optional

from core.agents.budget import AgentBudget, ReportCache
from core.agents.contract import Task
from core.agents.dispatcher import AgentDispatcher, build_default_registry

logger = logging.getLogger(__name__)


def build_subagent_hook(
    *,
    code_intelligence: Optional[Any] = None,
    verification_provider: Optional[Any] = None,
    llm: Optional[Callable[[str], str]] = None,
    code_roots: Optional[List[str]] = None,
    budget: Optional[AgentBudget] = None,
    cache: Optional[ReportCache] = None,
    model_config: Optional[Dict[str, Any]] = None,
    runtime_budget: Optional[Any] = None,
    knowledge_agent: Optional[Any] = None,
    on_reports: Optional[Any] = None,
    revision: str = "",
) -> Callable[..., List[Dict[str, Any]]]:
    """构造 ``on_subagents`` hook；未配置的能力由子 Agent 自己降级。

    ``runtime_budget`` 给出时，子 Agent 的 LLM 调用与主循环共用同一本预算账。
    ``knowledge_agent`` 给出时，记忆未命中会触发异步定向挖掘，挖到的结论通过
    :func:`hook.drain` 回流到主循环的下一轮。
    """
    # 子 Agent 开关：``code_intelligence.config.subagents == "off"`` 时返回空 hook，
    # 主分析不受影响（等价禁用子 Agent 调度）。
    if getattr(getattr(code_intelligence, "config", None), "subagents", "auto") == "off":
        def _disabled_hook(task_payload: Dict[str, Any], *, round_index: int = 0) -> List[Dict[str, Any]]:
            return []

        _disabled_hook.drain = lambda: []  # type: ignore[attr-defined]
        _disabled_hook.push = lambda *a, **k: None  # type: ignore[attr-defined]
        _disabled_hook.on_knowledge_miss = lambda *a, **k: {"state": "disabled"}  # type: ignore[attr-defined]
        _disabled_hook.close = lambda: None  # type: ignore[attr-defined]
        return _disabled_hook
    registry = build_default_registry(
        code_intelligence=code_intelligence,
        verification_provider=verification_provider,
        llm=llm,
        code_roots=code_roots,
        knowledge_agent=knowledge_agent,
    )
    dispatcher = AgentDispatcher(
        registry,
        budget=budget or AgentBudget(shared=runtime_budget),
        cache=cache,
        model_config=model_config,
    )
    state: Dict[str, Any] = {"last": {}, "knowledge_misses": 0}

    def hook(task_payload: Dict[str, Any], *, round_index: int = 0) -> List[Dict[str, Any]]:
        """派发子 Agent 并返回结构化报告。"""
        nonlocal revision
        if code_roots:
            from core.services.workspace_revision import workspace_revisions
            _, revision = workspace_revisions(code_roots)
        payload = dict(task_payload or {})
        payload.setdefault("agent", "main")
        payload["task_id"] = str(payload.get("task_id") or f"round_{round_index}")
        payload.setdefault("context", {})["revision"] = revision
        payload["context"].setdefault("code_roots", list(code_roots or []))
        hypotheses = payload["context"].get("hypotheses") or []
        if hypotheses and isinstance(hypotheses[0], dict):
            payload.setdefault("hypothesis_id", str(hypotheses[0].get("hypothesis_id") or hypotheses[0].get("id") or ""))
        task = Task.from_mapping(payload)
        if task is None:
            logger.info("subagent task payload invalid, skipped")
            return []
        features = dict((task.context or {}).get("features") or {})
        features.setdefault("fix_proposed", bool((task.context or {}).get("fix_proposed")))
        features.setdefault("hypotheses", (task.context or {}).get("hypotheses"))
        features.setdefault("requests", (task.context or {}).get("requests"))
        state["task"] = task
        result = dispatcher.dispatch(task, features=features)
        for report in result.reports:
            report.metrics.setdefault("revision", revision)
        state["last"] = result.to_dict()
        reports = [item.to_dict() for item in result.reports]
        if on_reports:
            on_reports(reports, round_index)
        return reports

    def drain() -> List[Dict[str, Any]]:
        """异步子 Agent 的结论（知识挖掘命中）转成报告字典。"""
        reports = [item.to_dict() for item in dispatcher.drain_async()]
        if knowledge_agent is not None:
            reports.extend(knowledge_agent.drain())
        if on_reports:
            on_reports(reports, -1)
        return reports

    def on_knowledge_miss(symbol: str, *, task: Optional[Task] = None) -> Dict[str, Any]:
        """记忆未命中 → 异步定向挖掘；冷却与次数上限在 Agent 内部。"""
        if knowledge_agent is None or not str(symbol or "").strip():
            return {"state": "disabled"}
        state["knowledge_misses"] = int(state["knowledge_misses"]) + 1
        return knowledge_agent.schedule_targeted([str(symbol)], task=task or state.get("task"))

    def close() -> None:
        if knowledge_agent is not None and hasattr(knowledge_agent, "cancel"):
            knowledge_agent.cancel()

    hook.state = state  # type: ignore[attr-defined]
    hook.dispatcher = dispatcher  # type: ignore[attr-defined]
    hook.drain = drain  # type: ignore[attr-defined]
    hook.push = dispatcher.push_async  # type: ignore[attr-defined]
    hook.on_knowledge_miss = on_knowledge_miss  # type: ignore[attr-defined]
    hook.close = close  # type: ignore[attr-defined]
    return hook
