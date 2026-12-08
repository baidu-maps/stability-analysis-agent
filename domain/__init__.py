#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Domain layer for the Stability Analysis Agent.

These are the typed, in-process objects that carry a run through prepare,
analysis, context-loop, repair, verification and decision stages.  They are
the canonical boundary between adapters (CLI/daemon/VSCode) and the core
orchestration layer, replacing ad-hoc ``Dict`` payloads that previously flowed
through the codebase.

Public helpers and existing shared objects (``ContextRequest``,
``AgentDecision``, ``RepairPlan``, ``VerificationPlan``, ``EvidenceItem``) are
re-exported from their canonical homes so other modules import a single source
of truth.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional

from .models import (
    AgentTurn,
    EVIDENCE_TIERS,
    CrashAnalysisRequest,
    EvidenceAssessment,
    ModelProposal,
    PLAN_STEP_KINDS,
    PlanGoal,
    PlanResult,
    PlanStep,
    PreparedAnalysis,
    RunContext,
    RunDecision,
    RUNTIME_OWNED_LOOP_FLAG,
)

__all__ = [
    "AgentTurn",
    "PreparedAnalysis",
    "RunContext",
    "RunDecision",
    "CrashAnalysisRequest",
    "EvidenceAssessment",
    "ModelProposal",
    "PlanStep",
    "PlanGoal",
    "PlanResult",
    "PLAN_STEP_KINDS",
    "EVIDENCE_TIERS",
    "RUNTIME_OWNED_LOOP_FLAG",
    "runtime_owns_context_loop",
    "ContextRequest",
    "AgentDecision",
    "RepairPlan",
    "VerificationPlan",
    "EvidenceItem",
]


def runtime_owns_context_loop(problem: Any) -> bool:
    """Return whether the runtime (not the workflow) owns the context loop.

    This is the typed, single source of truth for the ownership handoff that
    previously relied on scattered ``problem.get("_runtime_owned_context_loop")``
    checks.  Callers should use this instead of reaching into raw payload keys.
    """
    if isinstance(problem, dict):
        return bool(problem.get(RUNTIME_OWNED_LOOP_FLAG))
    return False


def __getattr__(name: str) -> Any:
    """Re-export shared objects from their canonical modules.

    This indirection keeps the domain package a single import point without
    duplicating the definitions that already exist in ``services``.
    """
    if name == "ContextRequest":
        from core.reasoning.agent_schema import ContextRequest
        return ContextRequest
    if name == "AgentDecision":
        from core.reasoning.agent_schema import AgentDecision
        return AgentDecision
    if name == "RepairPlan":
        from core.reasoning.agent_schema import RepairPlan
        return RepairPlan
    if name == "VerificationPlan":
        from core.evaluation.verification_plan import VerificationPlan
        return VerificationPlan
    if name == "EvidenceItem":
        from core.context.evidence_store import EvidenceItem
        return EvidenceItem
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")