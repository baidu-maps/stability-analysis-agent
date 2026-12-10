"""Optional repair-call reservation; not tied to intel_profile=fast anymore.

``intel_profile=fast`` only tightens code location / understanding. LLM call
counts, wall-clock budgets, and model failover follow the same defaults as
other profiles unless the caller explicitly opts into a repair reserve.
"""
from dataclasses import dataclass
from typing import Any, Optional


def fast_apply(problem: Any) -> bool:
    """True when fast intel is combined with auto-apply (legacy helper name)."""
    from core.intelligence.config import is_fast_intel_profile

    return (
        isinstance(problem, dict)
        and is_fast_intel_profile(problem.get("intel_profile"))
        and bool(problem.get("apply_ai_fixes"))
    )


# One patch-generation call and one review/correction call, when explicitly reserved.
REPAIR_CALLS = 2
# Kept for replay/tests that still mention the old fast+apply default.
DEFAULT_FAST_APPLY_CALLS = 3 + REPAIR_CALLS


def _wants_repair_reserve(problem: Any) -> bool:
    """Explicit opt-in only; fast+apply no longer implies a 2-call holdback."""
    if not isinstance(problem, dict):
        return False
    raw = problem.get("reserve_repair_llm_calls")
    if raw is None:
        return False
    if isinstance(raw, str):
        return raw.strip().lower() in {"1", "true", "yes", "on"}
    return bool(raw)


@dataclass(frozen=True)
class AnalysisAllocation:
    rounds: int
    repair_reserve: int

    @property
    def auxiliary_reserve(self) -> int:
        """Optional summaries/mining may only use surplus over planned turns."""
        return self.rounds + self.repair_reserve

    @classmethod
    def for_run(cls, problem: Any, budget: Any, rounds: int) -> Optional["AnalysisAllocation"]:
        if not _wants_repair_reserve(problem) or budget is None or budget.max_llm_calls <= 0:
            return None
        available = max(0, budget.max_llm_calls - budget.llm_calls)
        reserve = min(REPAIR_CALLS, max(0, available - 1))
        # If already exhausted the normal gateway admission reports the error.
        return cls(min(rounds, max(1, available - reserve)), reserve)
