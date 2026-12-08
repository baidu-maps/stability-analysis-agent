#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""编程执行层：补丁生成、应用和验证。"""

from core.programming.execution import ProgrammingExecutor
from core.programming.models import PatchCandidate, PatchResult, VerificationResult
from core.programming.verification_provider import (
    NEXT_DONE,
    NEXT_FIX,
    NEXT_MANUAL,
    NEXT_ROLLBACK,
    CompileCommandsProvider,
    IterationPolicy,
    VerificationOutcome,
    VerificationProvider,
)
from core.programming.phases import (
    PHASE_ACTION_NAMES,
    PHASE_APPLY,
    PHASE_ROLLBACK,
    PHASE_VERIFY,
    PROGRAMMING_PHASES,
    ProgrammingPhaseRunner,
    build_repair_phase_fns,
)

__all__ = [
    "PHASE_ACTION_NAMES",
    "PHASE_APPLY",
    "PHASE_ROLLBACK",
    "PHASE_VERIFY",
    "PROGRAMMING_PHASES",
    "CompileCommandsProvider",
    "IterationPolicy",
    "NEXT_DONE",
    "NEXT_FIX",
    "NEXT_MANUAL",
    "NEXT_ROLLBACK",
    "PatchCandidate",
    "PatchResult",
    "ProgrammingExecutor",
    "ProgrammingPhaseRunner",
    "VerificationOutcome",
    "VerificationProvider",
    "VerificationResult",
    "build_repair_phase_fns",
]
