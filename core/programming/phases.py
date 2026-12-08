#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""编程执行阶段：把改码拆成可独立调度的 apply / verify / rollback 三个阶段。

默认实现把三个阶段整体委托给现有 repair pipeline，保持既有行为；调用方可以
注入单个阶段的实现，逐步把 pipeline 内部逻辑拆出来独立执行。
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from core.actions.protocol import ActionRequest, ActionResult

PHASE_APPLY = "patch.apply"
PHASE_VERIFY = "verification.run"
PHASE_ROLLBACK = "patch.rollback"
PROGRAMMING_PHASES = (PHASE_APPLY, PHASE_VERIFY, PHASE_ROLLBACK)


class ProgrammingPhaseRunner:
    """按阶段调度编程动作；未注入的阶段回退到整体 pipeline。"""

    def __init__(
        self,
        *,
        apply_fn: Optional[Callable[..., Dict[str, Any]]] = None,
        verify_fn: Optional[Callable[..., Dict[str, Any]]] = None,
        rollback_fn: Optional[Callable[..., Dict[str, Any]]] = None,
        pipeline_fn: Optional[Callable[..., Any]] = None,
    ) -> None:
        """创建阶段执行器；``pipeline_fn`` 默认取现有 repair pipeline。"""
        self.apply_fn = apply_fn
        self.verify_fn = verify_fn
        self.rollback_fn = rollback_fn
        self._pipeline_fn = pipeline_fn
        #: 已执行阶段记录，供审计与回放。
        self.executed: List[str] = []

    @classmethod
    def from_repair_executor(
        cls,
        executor: Any,
        *,
        approval: Optional[Any] = None,
        pipeline_fn: Optional[Callable[..., Any]] = None,
    ) -> "ProgrammingPhaseRunner":
        """用现有 repair runtime action 构造真实阶段执行器。"""
        fns = build_repair_phase_fns(executor, approval=approval)
        return cls(
            apply_fn=fns[PHASE_APPLY],
            verify_fn=fns[PHASE_VERIFY],
            rollback_fn=fns[PHASE_ROLLBACK],
            pipeline_fn=pipeline_fn,
        )

    def _pipeline(self) -> Callable[..., Any]:
        """延迟解析默认 pipeline 实现。"""
        if self._pipeline_fn is None:
            from core.services.repair_pipeline import run_repair_pipeline

            self._pipeline_fn = run_repair_pipeline
        return self._pipeline_fn

    def has_injected_phases(self) -> bool:
        """是否至少注入了一个独立阶段实现。"""
        return any((self.apply_fn, self.verify_fn, self.rollback_fn))

    def run_phase(self, phase: str, **kwargs: Any) -> ActionResult:
        """执行单个阶段；未注入实现时回退到整体 pipeline。"""
        handler = {
            PHASE_APPLY: self.apply_fn,
            PHASE_VERIFY: self.verify_fn,
            PHASE_ROLLBACK: self.rollback_fn,
        }.get(phase)
        if handler is None:
            return self._run_via_pipeline(phase, kwargs)
        try:
            output = dict(handler(**kwargs) or {})
            self.executed.append(phase)
            return ActionResult(
                name=phase, status=str(output.get("status") or "success"),
                output=output, step_id=phase,
            )
        except Exception as exc:
            self.executed.append(phase)
            return ActionResult(
                name=phase, status="failed", error=str(exc), step_id=phase,
            )

    def _run_via_pipeline(self, phase: str, kwargs: Dict[str, Any]) -> ActionResult:
        """把阶段委托给整体 pipeline，保持既有行为。"""
        try:
            pipeline = self._pipeline()(**kwargs)
            self.executed.append(phase)
            updates = getattr(pipeline, "result_updates", None)
            return ActionResult(
                name=phase,
                status="success" if phase != PHASE_ROLLBACK else "skipped",
                output=dict(updates) if isinstance(updates, dict) else {},
                step_id=phase,
            )
        except Exception as exc:
            self.executed.append(phase)
            return ActionResult(
                name=phase, status="failed", error=str(exc), step_id=phase,
            )

    def run_plan(self, actions: List[ActionRequest], **kwargs: Any) -> List[ActionResult]:
        """按 Action 计划顺序执行阶段，遇失败停止。"""
        results: List[ActionResult] = []
        for action in actions:
            if action.name not in PROGRAMMING_PHASES:
                continue
            result = self.run_phase(action.name, **kwargs)
            results.append(result)
            if result.status == "failed":
                break
        return results

    def to_dict(self) -> Dict[str, Any]:
        """序列化阶段执行记录。"""
        return {
            "phases": list(PROGRAMMING_PHASES),
            "executed": list(self.executed),
            "injected": self.has_injected_phases(),
            "completed": all(phase in self.executed for phase in PROGRAMMING_PHASES),
        }


def build_default_phases() -> Dict[str, Optional[Callable[..., Dict[str, Any]]]]:
    """返回默认阶段映射；值为 None 表示回退到整体 pipeline。"""
    return {PHASE_APPLY: None, PHASE_VERIFY: None, PHASE_ROLLBACK: None}


#: 编程阶段 → 现有 repair runtime action 名称。
PHASE_ACTION_NAMES = {
    PHASE_APPLY: "apply_patch",
    PHASE_VERIFY: "verify",
    PHASE_ROLLBACK: "rollback",
}


def build_repair_phase_fns(
    executor: Any,
    *,
    approval: Optional[Any] = None,
) -> Dict[str, Callable[..., Dict[str, Any]]]:
    """用现有 repair runtime action 构造三个真实阶段实现。

    ``executor`` 通常是 ``core.actions.repair_actions.build_repair_action_executor``
    的返回值；阶段函数把参数透给它，因此权限、审批、超时与审计仍走同一条边界。
    """
    approval_payload = approval if isinstance(approval, dict) else None

    def _run(action_name: str, kwargs: Dict[str, Any]) -> Dict[str, Any]:
        """调用指定 runtime action 并归一化返回值。"""
        payload = dict(kwargs or {})
        result = executor.execute(action_name, payload, approval=approval_payload)
        return dict(result) if isinstance(result, dict) else {"result": result}

    return {
        PHASE_APPLY: lambda **kwargs: _run(PHASE_ACTION_NAMES[PHASE_APPLY], kwargs),
        PHASE_VERIFY: lambda **kwargs: _run(PHASE_ACTION_NAMES[PHASE_VERIFY], kwargs),
        PHASE_ROLLBACK: lambda **kwargs: _run(PHASE_ACTION_NAMES[PHASE_ROLLBACK], kwargs),
    }


__all__ = [
    "PHASE_APPLY",
    "PHASE_VERIFY",
    "PHASE_ROLLBACK",
    "PHASE_ACTION_NAMES",
    "PROGRAMMING_PHASES",
    "ProgrammingPhaseRunner",
    "build_default_phases",
    "build_repair_phase_fns",
]