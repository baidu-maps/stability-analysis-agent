"""Call allocation for a fast run that will actually attempt a repair."""
from dataclasses import dataclass
from typing import Any, Optional


def fast_apply(problem: Any) -> bool:
    return (isinstance(problem, dict) and problem.get("intel_profile") == "fast"
            and bool(problem.get("apply_ai_fixes")))


# One patch-generation call and one review/correction call, not extra quota.
REPAIR_CALLS = 2
DEFAULT_FAST_APPLY_CALLS = 3 + REPAIR_CALLS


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
        if not fast_apply(problem) or budget is None or budget.max_llm_calls <= 0:
            return None
        available = max(0, budget.max_llm_calls - budget.llm_calls)
        reserve = min(REPAIR_CALLS, max(0, available - 1))
        # If already exhausted the normal gateway admission reports the error.
        return cls(min(rounds, max(1, available - reserve)), reserve)
