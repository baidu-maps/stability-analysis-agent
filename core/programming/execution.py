#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""编程执行层门面，复用现有修复与验证流水线。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from core.actions.protocol import ActionRequest, ActionResult
from core.programming.models import PatchCandidate, PatchResult, VerificationResult

#: Programming action names, in execution order.
PROGRAMMING_ACTION_NAMES = ("patch.apply", "verification.run", "patch.rollback")


class ProgrammingExecutor:
    """将修复计划交给现有 repair pipeline 执行。"""

    def __init__(self, backend: Optional[Any] = None, phases: Optional[Any] = None) -> None:
        """创建编程执行器；``phases`` 可注入独立阶段实现。"""
        self.backend = backend
        self.phases = phases
        #: Pending action context, set by execute() for dispatch_action().
        self._pending_context: Optional[Dict[str, Any]] = None

    def phase_runner(self) -> Any:
        """返回阶段执行器；未注入时创建回退到整体 pipeline 的默认实现。"""
        if self.phases is None:
            from core.programming.phases import ProgrammingPhaseRunner

            self.phases = ProgrammingPhaseRunner(pipeline_fn=self.backend)
        return self.phases

    @classmethod
    def from_repair_deps(
        cls,
        deps: Any,
        *,
        state: Any,
        trace: Any = None,
        policy: Any = None,
        approval: Optional[Dict[str, Any]] = None,
        backend: Optional[Any] = None,
    ) -> "ProgrammingExecutor":
        """用现有 repair action 依赖构造逐阶段执行的编程执行器。

        阶段实现直接复用 ``build_repair_action_executor`` 注册的
        apply_patch / verify / rollback，因此权限与审计边界不变。
        """
        from core.actions.repair_actions import build_repair_action_executor
        from core.programming.phases import ProgrammingPhaseRunner

        executor = build_repair_action_executor(
            state=state, trace=trace, deps=deps, policy=policy,
        )
        return cls(
            backend=backend,
            phases=ProgrammingPhaseRunner.from_repair_executor(
                executor, approval=approval, pipeline_fn=backend,
            ),
        )

    def run_phases(self, actions: List[ActionRequest], **kwargs: Any) -> Dict[str, Any]:
        """按 Action 计划逐阶段执行，返回阶段结果与执行记录。"""
        runner = self.phase_runner()
        results = runner.run_plan(actions, **kwargs)
        return {
            "phase_results": [item.to_dict() for item in results],
            "phase_state": runner.to_dict(),
        }

    def dispatch_action(self, action: ActionRequest) -> Dict[str, Any]:
        """Dispatch a single programming action.

        When called within an active execute() context, the action is
        recorded but not re-executed (the pipeline handles all phases
        together).  When called standalone, returns a description of
        what would be executed.
        """
        if self._pending_context is not None:
            return {
                "action": action.name,
                "status": "delegated_to_pipeline",
                "arguments": dict(action.arguments),
            }
        return {
            "action": action.name,
            "status": "not_executed",
            "reason": "no active execution context; call execute() first",
        }

    def build_action_plan(
        self,
        *,
        result: Dict[str, Any],
        code_roots: list,
        report_dir: Path,
        run_id: str,
        verification_config: Optional[Dict[str, Any]],
        llm_adapter: Any,
        **options: Any,
    ) -> List[ActionRequest]:
        """将修复流水线表示为有序 Action 列表。

        这些 Action 描述了编程执行阶段的完整计划。实际执行时，
        ProgrammingExecutor.execute() 会将它们作为一个整体交给
        后端 pipeline 处理，以保持现有行为不变。
        """
        return [
            ActionRequest(
                name="patch.apply",
                arguments={
                    "code_roots": list(code_roots or []),
                    "report_dir": str(report_dir),
                    "backup_original_sources": bool(options.get("backup_original_sources", True)),
                },
                purpose="在隔离 worktree 中应用 AI 修复补丁",
                risk="workspace_write",
                requires_approval=False,
            ),
            ActionRequest(
                name="verification.run",
                arguments={
                    "verification_config": dict(verification_config or {}),
                    "report_dir": str(report_dir),
                },
                purpose="执行构建、测试或复现验证",
                risk="execute",
                requires_approval=True,
            ),
            ActionRequest(
                name="patch.rollback",
                arguments={
                    "report_dir": str(report_dir),
                    "code_roots": list(code_roots or []),
                },
                purpose="验证失败时回滚补丁",
                risk="destructive",
                requires_approval=True,
            ),
        ]

    def execute(
        self,
        *,
        result: Dict[str, Any],
        code_roots: list,
        report_dir: Path,
        run_id: str,
        verification_config: Optional[Dict[str, Any]],
        llm_adapter: Any,
        **options: Any,
    ) -> Dict[str, Any]:
        """执行现有修复流水线并返回统一编程阶段结果。"""
        self._pending_context = {"result": result, "code_roots": code_roots}
        try:
            action_plan = self.build_action_plan(
                result=result,
                code_roots=code_roots,
                report_dir=report_dir,
                run_id=run_id,
                verification_config=verification_config,
                llm_adapter=llm_adapter,
                **options,
            )
            backend = self.backend
            if backend is None:
                from core.services.repair_pipeline import run_repair_pipeline

                backend = run_repair_pipeline
            pipeline = backend(
                result=result,
                code_roots=list(code_roots or []),
                report_dir=Path(report_dir),
                run_id=str(run_id or ""),
                verification_config=verification_config,
                llm_adapter=llm_adapter,
                **options,
            )
            patch_status = "success" if pipeline.applied_fix_result else "skipped"
            verification_status = str(
                (pipeline.verification_result or {}).get("status") or "skipped"
            )
            action_results = [
                ActionResult(
                    name=action.name,
                    status="success" if patch_status == "success" else "skipped",
                    step_id=action.name,
                ).to_dict()
                for action in action_plan[:1]
            ]
            action_results.append(
                ActionResult(
                    name="verification.run",
                    status=verification_status,
                    step_id="verification.run",
                ).to_dict()
            )
            return {
                "pipeline": pipeline,
                "action_plan": [action.to_dict() for action in action_plan],
                "action_results": action_results,
                "patch": PatchResult(
                    status=patch_status,
                    changed_files=list(
                        (pipeline.applied_fix_result or {}).get("changed_files") or []
                    ),
                    error=(pipeline.applied_fix_result or {}).get("error"),
                ).to_dict(),
                "verification": VerificationResult(
                    status=verification_status,
                    checks=list((pipeline.verification_result or {}).get("checks") or []),
                    error=(pipeline.verification_result or {}).get("error"),
                ).to_dict(),
            }
        finally:
            self._pending_context = None
