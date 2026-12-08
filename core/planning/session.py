#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""调查计划会话：规划 → 执行（对账）→ 重规划。

一次分析对应一个会话。``BoundedPlanner`` 负责拆解，``PlanExecutor`` 负责按依赖
执行与记账。分析循环每轮把模型请求的解析结果交给 :meth:`observe`，会话据此推进
步骤状态，并在拿到新的假设或候选源码时重规划。会话只产出“下一步建议”，读代码
仍由 ContextEngine 的解析器完成。
"""

from __future__ import annotations

from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional, Sequence

from core.planning.executor import PlanExecutor, step_to_request
from core.planning.planner import BoundedPlanner
from domain import PlanGoal, PlanStep


class InvestigationPlan:
    """崩溃调查的计划会话（替代原 InvestigationController）。"""

    def __init__(self, *, planner: Optional[BoundedPlanner] = None, max_steps: int = 16,
                 max_failures: int = 2, suggest_limit: int = 6):
        """``suggest_limit`` 为每轮给模型的建议步数上限。"""
        self.planner = planner or BoundedPlanner(max_steps=8)
        self.executor = PlanExecutor(max_failures=max_failures, max_steps=max_steps)
        self.suggest_limit = max(1, int(suggest_limit))
        self.goal: Optional[PlanGoal] = None

    @staticmethod
    def _goal(anchors: Optional[Mapping[str, Any]], candidates: Sequence[Mapping[str, Any]]) -> PlanGoal:
        """把锚点和候选源码合成规划目标。"""
        merged = dict(anchors or {})
        if candidates:
            merged["candidates"] = [dict(item) for item in candidates if isinstance(item, Mapping)]
        return PlanGoal(anchors=merged)

    def start(self, anchors: Optional[Mapping[str, Any]] = None,
              candidates: Sequence[Mapping[str, Any]] = ()) -> List[PlanStep]:
        """首次规划，返回第一批就绪步骤。"""
        self.goal = self._goal(anchors, candidates)
        self.executor.add_steps(self.planner.plan(self.goal).steps)
        return self.next_steps()

    def observe(self, resolved: Iterable[Mapping[str, Any]], *, round_index: int,
                anchors: Optional[Mapping[str, Any]] = None,
                candidates: Sequence[Mapping[str, Any]] = ()) -> List[PlanStep]:
        """对账一轮上下文结果并重规划，返回下一批就绪步骤。"""
        self.executor.reconcile(resolved, round_index=round_index)
        self.goal = self._goal(anchors if anchors is not None else (self.goal.anchors if self.goal else {}),
                               candidates)
        self.executor.replan(self.planner, self.goal)
        return self.next_steps()

    def run_ready(self, runner: Callable[[Dict[str, Any]], Mapping[str, Any]], *, budget: int,
                  round_index: int = 0) -> List[Dict[str, Any]]:
        """直接执行就绪步骤（runner 接收 ContextRequest 字典）。"""
        def _run(step: PlanStep) -> Mapping[str, Any]:
            request = step_to_request(step)
            if request is None:
                return {"success": False, "error": "step_not_executable"}
            return runner(request)

        return self.executor.execute(_run, budget=budget, round_index=round_index)

    def next_steps(self) -> List[PlanStep]:
        """当前可执行的建议步骤。"""
        return self.executor.ready_steps(limit=self.suggest_limit)

    def suggestions(self) -> List[Dict[str, Any]]:
        """给提示词和报告用的建议列表（含对应的上下文请求）。"""
        out: List[Dict[str, Any]] = []
        for step in self.next_steps():
            item = step.to_dict()
            request = step_to_request(step)
            if request is not None:
                item["request"] = request
            out.append(item)
        return out

    def to_dict(self) -> Dict[str, Any]:
        """序列化计划会话。"""
        return {
            **self.executor.to_dict(),
            "goal": self.goal.to_dict() if self.goal is not None else {},
        }
