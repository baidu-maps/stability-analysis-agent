#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Shared Crash-analysis pipeline skeleton for the P2 evolution.

This module defines the platform-agnostic pipeline contract that the existing
per-platform workflows (``crash_analysis``, ``anr_freeze``, ``native_leak``) can
progressively adopt.  It is an *evolution anchor*: it introduces the shared
stages and the platform-strategy seam without moving existing files, so no import
path is broken and the change is offline-verifiable.

The full ``core``/``adapters`` re-organization that consolidates ``services`` and
``tool_system`` is intentionally left as a follow-up; this skeleton establishes
the target shape.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Dict, Optional

from domain import RunContext, RunDecision, PreparedAnalysis


class PipelineStage(str, Enum):
    """The ordered stages shared by every crash-analysis pipeline."""

    PREPARE = "prepare"
    ANALYZE = "analyze"
    VERIFY = "verify"
    FINALIZE = "finalize"


@dataclass
class StageResult:
    """Output of a single pipeline stage."""

    stage: PipelineStage
    ok: bool
    payload: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        return {
            "stage": self.stage.value,
            "ok": self.ok,
            "error": self.error,
            "payload": dict(self.payload),
        }


class PlatformStrategy(ABC):
    """Seam for per-platform differences (Android/iOS/Harmony/ANR/Leak).

    A platform supplies its parser, symbolizer and verification primitives here;
    the shared pipeline drives the stages and the domain objects.
    """

    @abstractmethod
    def platform_name(self) -> str:
        """Return the platform identifier (e.g. ``android``, ``ios``)."""
        raise NotImplementedError

    def prepare(self, problem: Dict[str, Any]) -> PreparedAnalysis:
        """Run deterministic preparation (parse/symbolize)."""
        raise NotImplementedError

    def verify(self, result: Dict[str, Any], context: Any) -> Dict[str, Any]:
        """Run platform verification; return the verification payload."""
        raise NotImplementedError


@dataclass
class CrashAnalysisPipeline:
    """Shared pipeline that drives the common staged flow around a strategy.

    This is the target orchestrator that ``AgentRuntime``/workflows will converge
    on; today it is used by tests to lock the stage order and domain contracts.
    """

    strategy: PlatformStrategy
    context: Any = None

    def run(self, problem: Dict[str, Any], run_context: Optional[RunContext] = None) -> Dict[str, Any]:
        """Run the shared stages and return a final result payload."""
        ctx = run_context or RunContext(run_id=str(problem.get("run_id") or ""))
        results: Dict[str, Any] = {}
        # Stage 1: PREPARE (deterministic, no LLM).
        try:
            prepared = self.strategy.prepare(problem)
            ctx.prepared = prepared
            results["prepare"] = StageResult(PipelineStage.PREPARE, True, prepared.to_dict()).to_dict()
        except Exception as exc:
            results["prepare"] = StageResult(PipelineStage.PREPARE, False, error=str(exc)).to_dict()
            results["status"] = "failed"
            results["error"] = str(exc)
            return results
        # Stage 2: ANALYZE is owned by the context loop (AgentRuntime), so the
        # pipeline records the prepared snapshot as the handoff.
        results["prepare"] = results["prepare"]
        results["status"] = "prepared"
        results["prepared"] = prepared.to_dict()
        return results


class RunOrchestrator:
    """Target orchestration entry that owns a RunContext and drives the pipeline.

    This is the evolution anchor for P2: it is the shape a typical shell
    (CLI/daemon) will call instead of poking at executor ``last_*`` state.  It
    takes the raw ``problem`` map at the adapter boundary, builds a typed
    ``RunContext`` (carrying a ``CrashAnalysisRequest``), and drives a
    ``PlatformStrategy`` pipeline.  It does not move the existing
    ``services``/``tool_system`` files; it establishes the boundary they can
    converge on.
    """

    def __init__(self, strategy: PlatformStrategy, *, engine: str = "direct", planner: Any = None):
        self.strategy = strategy
        self.engine = engine
        self.planner = planner

    def run(self, problem: Dict[str, Any], *, run_id: str = "") -> RunContext:
        """Execute one run and return the typed RunContext carrying its state.

        On failure the returned context still carries any partial ``prepared``
        state and a failed pipeline result, so the shell can surface diagnostics.
        """
        from domain import CrashAnalysisRequest

        request = CrashAnalysisRequest.from_mapping(problem)
        ctx = RunContext(run_id=str(run_id or request.run_id or ""), engine=self.engine, request=request)
        # Planning: decompose the goal into a bounded plan when a planner is set.
        if self.planner is not None:
            try:
                from domain import PlanGoal

                anchors = problem.get("anchors") if isinstance(problem.get("anchors"), dict) else {}
                ctx.plan = self.planner.plan(PlanGoal(anchors=anchors))
            except Exception:
                ctx.plan = None
        pipeline = CrashAnalysisPipeline(strategy=self.strategy, context=ctx)
        result = pipeline.run(problem, run_context=ctx)
        ctx.metadata["pipeline_result"] = result
        ctx.metadata["status"] = result.get("status", "unknown")
        if result.get("status") == "failed":
            ctx.metadata["error"] = result.get("error")
        return ctx


__all__ = [
    "PipelineStage",
    "StageResult",
    "PlatformStrategy",
    "CrashAnalysisPipeline",
    "RunOrchestrator",
]