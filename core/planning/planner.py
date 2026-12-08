#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Bounded, domain-aware planning for the Stability Analysis Agent.

Unlike a free-form planner that decomposes an arbitrary goal into an open-ended
task tree, this planner is deliberately narrow: it turns a :class:`PlanGoal`
into an ordered, dependency-constrained list of :class:`PlanStep` objects drawn
from a small, typed vocabulary (``PLAN_STEP_KINDS``).  It never executes a tool
or invents a command; the run orchestrator/gateway validates and runs the steps.

Design principles (kept consistent with the rest of the agent):

- **Bounded**: ``max_steps`` is a hard cap; the plan is truncated, never unbounded.
- **Deterministic first**: rule-based decomposition; an optional LLM proposal is
  accepted only if it validates against the typed step schema and budget.
- **Verifiable**: every step carries an ``expected_return_form`` and can be
  reconciled against evidence after execution.
- **Recoverable**: :class:`PlanResult` serializes into the run snapshot.
"""

from __future__ import annotations

from typing import Any, Dict, List, Mapping, Optional

from domain import PlanGoal, PlanResult, PlanStep, PLAN_STEP_KINDS


class BoundedPlanner:
    """Create a bounded, ordered plan for a domain goal.

    The planner is deterministic by default.  When an ``llm_proposer`` callable
    is supplied it may *propose* additional steps, but each proposal is
    validated against :data:`PLAN_STEP_KINDS` and the ``max_steps`` budget before
    being merged; invalid or over-budget proposals are dropped.
    """

    def __init__(self, *, max_steps: int = 8, llm_proposer: Optional[Any] = None, max_candidates: int = 3):
        """``max_steps`` 为硬上限；``llm_proposer`` 可选，提议的步骤须通过类型校验。"""
        self.max_steps = max(1, min(int(max_steps), 32))
        self.max_candidates = max(0, int(max_candidates))
        self._llm_proposer = llm_proposer

    # ---- deterministic decomposition -------------------------------------

    @staticmethod
    def _values(anchors: Mapping[str, Any], key: str) -> List[str]:
        """取锚点里的字符串列表（兼容 dict 形式的栈帧）。"""
        raw = anchors.get(key) or []
        values: List[str] = []
        for item in raw if isinstance(raw, list) else [raw]:
            if isinstance(item, dict):
                item = item.get("function") or item.get("symbol") or item.get("name")
            text = str(item or "").strip()
            if text and text not in values:
                values.append(text)
        return values

    def _deterministic_steps(self, goal: PlanGoal) -> List[PlanStep]:
        """按崩溃锚点做规则拆解。"""
        anchors = goal.anchors if isinstance(goal.anchors, Mapping) else {}
        symbols = self._values(anchors, "stack_symbols") or self._values(anchors, "stack_frames")
        fields = self._values(anchors, "fields")
        problem_types = [str(x).lower() for x in self._values(anchors, "problem_types")]
        steps: List[PlanStep] = []
        locate_ids: List[str] = []
        if symbols:
            symbol = symbols[0]
            locate = PlanStep("locate", symbol, "确认崩溃栈帧对应的唯一函数定义", "critical",
                              expected_return_form="function_source")
            locate_ids.append(locate.step_id)
            steps.append(locate)
            # 先拿到函数定义再查调用方与引用，便于区分重载与同名符号。
            steps.append(PlanStep("find_callers", symbol, "确认调用线程、异步入口和生命周期路径",
                                  "high", depends_on=list(locate_ids), expected_return_form="caller_snippets"))
            steps.append(PlanStep("find_references", symbol, "确认函数及相关对象的跨文件引用", "high",
                                  depends_on=list(locate_ids), expected_return_form="read_write_references"))
        for field in fields[:2]:
            steps.append(PlanStep("inspect_field", field, "确认字段声明、初始化和释放关系", "high",
                                  expected_return_form="member_declaration"))
        if any(t in {"uaf", "use_after_free", "deadlock", "race", "oob"} for t in problem_types):
            steps.append(PlanStep("inspect_tests", "test", "查找覆盖当前生命周期或并发路径的测试",
                                  "normal", depends_on=list(locate_ids), expected_return_form="grep_matches"))
        for candidate in (anchors.get("candidates") or [])[: self.max_candidates]:
            if isinstance(candidate, Mapping):
                path = str(candidate.get("file") or "").strip()
                if path:
                    steps.append(PlanStep("read_candidate", path, "读取检索出的候选源码", "normal",
                                          expected_return_form="file_snippet"))
        return steps

    def _llm_steps(self, goal: PlanGoal) -> List[PlanStep]:
        """可选的模型提议步骤；任何异常都视为无提议。"""
        if self._llm_proposer is None:
            return []
        try:
            proposed = self._llm_proposer(goal)
        except Exception:
            return []
        steps: List[PlanStep] = []
        for item in proposed or []:
            step = PlanStep.from_dict(item) if isinstance(item, dict) else None
            if step is not None:
                steps.append(step)
        return steps

    # ---- public API -------------------------------------------------------

    def plan(self, goal: Optional[PlanGoal] = None, **anchors: Any) -> PlanResult:
        """Decompose ``goal`` into a bounded, ordered :class:`PlanResult`."""
        if goal is None:
            goal = PlanGoal(anchors=dict(anchors))
        merged: List[PlanStep] = []
        seen = set()
        for step in self._deterministic_steps(goal) + self._llm_steps(goal):
            if step.step_id in seen:
                continue
            seen.add(step.step_id)
            merged.append(step)
            if len(merged) >= self.max_steps:
                break
        truncated = len(merged) >= self.max_steps
        # A plan is complete only if it produced at least one step and was not
        # cut short by the budget.
        complete = bool(merged) and not truncated
        reason = "" if complete else ("no_steps" if not merged else "max_steps_reached")
        return PlanResult(goal=goal, steps=merged, truncated=truncated, complete=complete, reason=reason)


__all__ = ["BoundedPlanner"]