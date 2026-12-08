#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一动作调度器：将 ActionRequest 路由到 Tool Gateway 或 ProgrammingExecutor。"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional

from core.actions.protocol import ActionRequest, ActionResult

#: Action name prefixes that route to the programming executor.
_PROGRAMMING_PREFIXES = ("patch.", "verification.run")


class ActionDispatcher:
    """Route ActionRequests to the appropriate execution backend.

    Code-intelligence actions (``context.*``) are dispatched through the
    ToolExecutionGateway.  Programming actions (``patch.*``,
    ``verification.run``) are delegated to the ProgrammingExecutor.
    """

    def __init__(
        self,
        *,
        tool_executor: Optional[Callable[[str, Dict[str, Any]], Dict[str, Any]]] = None,
        programming_executor: Optional[Any] = None,
    ) -> None:
        """Create a dispatcher with optional backends."""
        self.tool_executor = tool_executor
        self.programming_executor = programming_executor

    def dispatch(self, action: ActionRequest) -> ActionResult:
        """Execute a single ActionRequest and return an ActionResult."""
        if action.name.startswith(_PROGRAMMING_PREFIXES):
            return self._dispatch_programming(action)
        return self._dispatch_tool(action)

    def dispatch_all(self, actions: List[ActionRequest]) -> List[ActionResult]:
        """Execute actions in order, stopping on the first failure."""
        results: List[ActionResult] = []
        for action in actions:
            result = self.dispatch(action)
            results.append(result)
            if not result.succeeded and result.status != "skipped":
                break
        return results

    def _dispatch_tool(self, action: ActionRequest) -> ActionResult:
        """Dispatch a code-intelligence action through the tool executor."""
        if self.tool_executor is None:
            return ActionResult(
                name=action.name, status="failed",
                error="no tool executor configured", step_id=action.step_id,
            )
        try:
            output = self.tool_executor(action.name, dict(action.arguments))
            return ActionResult(
                name=action.name, status="success",
                output=dict(output) if isinstance(output, dict) else {"result": output},
                step_id=action.step_id,
            )
        except Exception as exc:
            return ActionResult(
                name=action.name, status="failed",
                error=str(exc), step_id=action.step_id,
            )

    def _dispatch_programming(self, action: ActionRequest) -> ActionResult:
        """Dispatch a programming action through the ProgrammingExecutor."""
        if self.programming_executor is None:
            return ActionResult(
                name=action.name, status="failed",
                error="no programming executor configured", step_id=action.step_id,
            )
        try:
            output = self.programming_executor.dispatch_action(action)
            return ActionResult(
                name=action.name, status="success",
                output=dict(output) if isinstance(output, dict) else {"result": output},
                step_id=action.step_id,
            )
        except Exception as exc:
            return ActionResult(
                name=action.name, status="failed",
                error=str(exc), step_id=action.step_id,
            )