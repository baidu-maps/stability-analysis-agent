"""Feed verification results back into the multi-round investigation.

A failed build or test is evidence, not a dead end: it is recorded against the
open hypotheses and the loop is told to inspect again with the diagnostics.  The
iteration policy bounds the loop so it cannot alternate between patching and
verifying forever.
"""
from __future__ import annotations

from typing import Any, Dict, List, Optional

from core.programming.verification_provider import (
    NEXT_DONE,
    NEXT_FIX,
    NEXT_MANUAL,
    NEXT_ROLLBACK,
    IterationPolicy,
    VerificationOutcome,
)

#: next_action kinds understood by the context loop.
ACTION_INSPECT = "inspect"
ACTION_PROPOSE_FIX = "propose_fix"
ACTION_FINAL = "final"


def outcome_to_observation(outcome: VerificationOutcome, *, round_index: int) -> Dict[str, Any]:
    """Map a verification outcome onto an observation the engine can ingest."""
    passed = str(outcome.status) == "passed"
    return {
        "kind": f"verification_{outcome.stage}",
        "source": "verification_provider",
        "status": "passed" if passed else "failed",
        "summary": f"{outcome.stage} {outcome.status}(exit={outcome.exit_code})",
        "round": int(round_index),
        "diagnostics": list(outcome.diagnostics),
        "stage": outcome.stage,
    }


def next_action_for(
    outcome: VerificationOutcome,
    policy: IterationPolicy,
    *,
    round_index: int = 0,
    elapsed_seconds: float = 0.0,
) -> Dict[str, Any]:
    """Decide the next loop action after one verification attempt."""
    policy.elapsed_seconds = float(elapsed_seconds)
    decision = policy.next_action(outcome)
    if decision == NEXT_DONE:
        return {"kind": ACTION_FINAL, "reason": "verification passed"}
    if decision == NEXT_ROLLBACK:
        return {"kind": ACTION_FINAL, "reason": "verification failed and rollback is required"}
    if decision == NEXT_MANUAL:
        return {
            "kind": ACTION_FINAL,
            "reason": "verification did not pass within the iteration budget",
        }
    return {
        "kind": ACTION_INSPECT if decision == NEXT_FIX else ACTION_PROPOSE_FIX,
        "reason": f"{outcome.stage} {outcome.status}; 请结合诊断继续分析",
        "diagnostics": list(outcome.diagnostics)[:8],
    }


def should_continue(policy: IterationPolicy, outcome: VerificationOutcome) -> bool:
    """True while another fix/verify attempt is allowed."""
    return policy.next_action(outcome) == NEXT_FIX