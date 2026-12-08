#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""按依赖关系执行调查计划（任务 DAG），并在每轮结果回来后重规划。

执行器本身不调用工具：每一步由调用方提供的 ``runner`` 执行（通常是
ContextEngine 的上下文请求解析器），或由多轮循环里模型发出的请求“对账”完成。
这样计划、执行、重规划三件事都有记录，但所有读代码的动作仍走同一条受控通道。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Callable, Dict, Iterable, List, Mapping, Optional

from domain import PlanGoal, PlanResult, PlanStep
from core.actions.protocol import ActionRequest

# 计划步骤 → ContextRequest.type
STEP_REQUEST_TYPES = {
    "locate": "function",
    "find_callers": "callers",
    "find_references": "references",
    "inspect_field": "field",
    "inspect_tests": "grep",
    "read_candidate": "read_file",
}
REQUEST_STEP_KINDS = {value: key for key, value in STEP_REQUEST_TYPES.items()}

STEP_STATUSES = ("pending", "done", "failed")


def step_to_request(step: PlanStep) -> Optional[Dict[str, Any]]:
    """把计划步骤转成上下文请求；不能映射的步骤（如 verify）返回 None。"""
    request_type = STEP_REQUEST_TYPES.get(step.kind)
    if request_type is None:
        return None
    payload: Dict[str, Any] = {
        "type": request_type,
        "symbol": step.target if request_type != "read_file" else "",
        "reason": step.reason,
        "priority": step.priority,
    }
    if request_type == "read_file":
        payload["file"] = step.target
    if step.expected_return_form:
        payload["expected_return_form"] = step.expected_return_form
    return payload


def step_to_action(step: PlanStep) -> Optional[ActionRequest]:
    """把计划步骤转换为统一动作请求。"""
    request = step_to_request(step)
    if request is not None:
        request_type = str(request.get("type") or "")
        return ActionRequest(
            name=f"context.{request_type}",
            arguments=dict(request),
            purpose=step.reason,
            risk="read_only",
            step_id=step.step_id,
        )
    if step.kind == "collect_evidence":
        return ActionRequest(
            name="evidence.collect",
            arguments={"target": step.target},
            purpose=step.reason,
            risk="read_only",
            step_id=step.step_id,
        )
    if step.kind == "verify":
        return ActionRequest(
            name="verification.run",
            arguments={"target": step.target},
            purpose=step.reason,
            risk="execute",
            requires_approval=True,
            step_id=step.step_id,
        )
    return None


def request_step_id(request: Mapping[str, Any]) -> str:
    """上下文请求对应的计划步骤 ID（与 PlanStep 默认 step_id 规则一致）。"""
    kind = REQUEST_STEP_KINDS.get(str(request.get("type") or ""), str(request.get("type") or ""))
    target = str(request.get("symbol") or request.get("file") or "")
    return f"{kind}:{target}"


@dataclass
class StepState:
    """单个步骤的执行状态。"""

    step: PlanStep
    status: str = "pending"
    attempts: int = 0
    round_index: int = -1
    note: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """序列化为 JSON 友好的字典。"""
        return {**self.step.to_dict(), "status": self.status, "attempts": self.attempts,
                "round": self.round_index, "note": self.note}


@dataclass
class PlanExecutor:
    """有界 DAG 执行器。

    ``depends_on`` 是执行顺序约束：上游结束（成功或失败达上限）后下游才就绪。
    上游失败不阻断下游——调用方、引用查找等仍可能独立找到线索。
    """

    max_failures: int = 2
    max_steps: int = 16
    states: Dict[str, StepState] = field(default_factory=dict)
    order: List[str] = field(default_factory=list)
    replans: int = 0

    @classmethod
    def from_plan(cls, plan: PlanResult, **kwargs: Any) -> "PlanExecutor":
        """从 PlanResult 建立执行状态。"""
        executor = cls(**kwargs)
        executor.add_steps(plan.steps)
        return executor

    def add_steps(self, steps: Iterable[PlanStep]) -> List[str]:
        """追加新步骤（去重、受 max_steps 限制），返回实际加入的 step_id。"""
        added: List[str] = []
        for step in steps:
            if step.step_id in self.states or len(self.states) >= self.max_steps:
                continue
            self.states[step.step_id] = StepState(step)
            self.order.append(step.step_id)
            added.append(step.step_id)
        return added

    def _deps_finished(self, state: StepState) -> bool:
        """所有已知上游都已结束；不在计划里的依赖视为已满足。"""
        return all(
            self.states[dep].status != "pending"
            for dep in state.step.depends_on
            if dep in self.states
        )

    def ready_steps(self, limit: Optional[int] = None) -> List[PlanStep]:
        """依赖已满足、尚未执行的步骤，按计划顺序返回。"""
        ready = [self.states[sid].step for sid in self.order
                 if self.states[sid].status == "pending" and self._deps_finished(self.states[sid])]
        return ready[:limit] if limit is not None else ready

    def record(self, step_id: str, *, success: bool, round_index: int = -1, note: str = "") -> bool:
        """记录一次执行结果；不在计划里的 step_id 返回 False。"""
        state = self.states.get(step_id)
        if state is None or state.status != "pending":
            return False
        state.attempts += 1
        state.round_index = int(round_index)
        state.note = note
        if success:
            state.status = "done"
        elif state.attempts >= self.max_failures:
            state.status = "failed"
        return True

    def reconcile(self, resolved: Iterable[Mapping[str, Any]], *, round_index: int) -> List[str]:
        """把一轮上下文请求的解析结果对账到计划步骤上，返回命中的 step_id。"""
        matched: List[str] = []
        for item in resolved:
            if not isinstance(item, Mapping):
                continue
            request = item.get("request") if isinstance(item.get("request"), Mapping) else {}
            step_id = request_step_id(request)
            if self.record(step_id, success=bool(item.get("success")), round_index=round_index):
                matched.append(step_id)
        return matched

    def execute(self, runner: Callable[[PlanStep], Mapping[str, Any]], *, budget: int,
                round_index: int = 0) -> List[Dict[str, Any]]:
        """按拓扑顺序执行至多 ``budget`` 个就绪步骤；runner 返回含 success 的结果。"""
        outputs: List[Dict[str, Any]] = []
        while len(outputs) < max(0, int(budget)):
            ready = self.ready_steps(limit=1)
            if not ready:
                break
            step = ready[0]
            try:
                result = dict(runner(step) or {})
            except Exception as exc:  # noqa: BLE001 - 单步失败不能中断整个计划
                result = {"success": False, "error": str(exc)}
            self.record(step.step_id, success=bool(result.get("success")), round_index=round_index,
                        note=str(result.get("error") or ""))
            if self.states[step.step_id].status == "pending":
                # 失败但未达上限：本轮不再重试同一步，避免占满预算。
                self.states[step.step_id].note = self.states[step.step_id].note or "retry_later"
                outputs.append({"step_id": step.step_id, **result})
                break
            outputs.append({"step_id": step.step_id, **result})
        return outputs

    def replan(self, planner: Any, goal: PlanGoal) -> List[str]:
        """用新的目标/锚点重新规划，只追加还没出现过的步骤。"""
        plan = planner.plan(goal)
        added = self.add_steps(plan.steps)
        if added:
            self.replans += 1
        return added

    @property
    def finished(self) -> bool:
        """没有可执行、也没有在等待的步骤。"""
        return not any(state.status == "pending" for state in self.states.values())

    def to_dict(self) -> Dict[str, Any]:
        """序列化执行状态。"""
        counts: Dict[str, int] = {status: 0 for status in STEP_STATUSES}
        for state in self.states.values():
            counts[state.status] = counts.get(state.status, 0) + 1
        return {
            "schema_version": 1,
            "steps": [self.states[sid].to_dict() for sid in self.order],
            "counts": counts,
            "ready": [step.step_id for step in self.ready_steps()],
            "replans": self.replans,
            "finished": self.finished,
        }
