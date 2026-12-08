"""Pluggable build/test verification for the autonomous coding loop.

A user-supplied provider only needs ``build`` and ``test``; the loop consumes
the structured ``VerificationOutcome`` so iteration decisions never depend on
parsing free-form logs.  ``compile_commands`` availability is reported as a
capability because a real build is impossible without it.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional, Protocol

STAGE_BUILD = "build"
STAGE_TEST = "test"

NEXT_FIX = "fix"
NEXT_ROLLBACK = "rollback"
NEXT_MANUAL = "manual"
NEXT_DONE = "done"


@dataclass(frozen=True)
class VerificationOutcome:
    """Structured result of one build or test invocation."""

    stage: str
    status: str
    exit_code: int = 0
    diagnostics: List[Dict[str, Any]] = field(default_factory=list)
    next_action: str = NEXT_MANUAL
    duration_ms: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class VerificationProvider(Protocol):
    """Interface a user implements to plug in their own build and test commands."""

    def capabilities(self) -> Dict[str, Any]:
        ...

    def build(self, **options: Any) -> VerificationOutcome:
        ...

    def test(self, **options: Any) -> VerificationOutcome:
        ...


class IterationPolicy:
    """Bound the autonomous loop so it cannot iterate forever."""

    def __init__(self, *, max_iterations: int = 3, max_seconds: float = 0.0) -> None:
        self.max_iterations = max(1, int(max_iterations))
        self.max_seconds = max(0.0, float(max_seconds))
        self.iterations = 0
        self.elapsed_seconds = 0.0

    def next_action(self, outcome: VerificationOutcome) -> str:
        """Decide whether to keep fixing, roll back, stop or finish."""
        self.iterations += 1
        if outcome.status == "passed":
            return NEXT_DONE
        if outcome.next_action == NEXT_ROLLBACK:
            return NEXT_ROLLBACK
        if self.iterations >= self.max_iterations:
            return NEXT_MANUAL
        if self.max_seconds and self.elapsed_seconds >= self.max_seconds:
            return NEXT_MANUAL
        return NEXT_FIX

    def to_dict(self) -> Dict[str, Any]:
        return {"iterations": self.iterations, "max_iterations": self.max_iterations, "elapsed_seconds": self.elapsed_seconds}


class CompileCommandsProvider:
    """Default provider: only real when a compilation database is present."""

    def __init__(self, code_roots: List[str]) -> None:
        self.code_roots = list(code_roots or [])

    def capabilities(self) -> Dict[str, Any]:
        from core.intelligence.repo.repository_scanner import find_compile_commands

        database = find_compile_commands(self.code_roots)
        return {
            "available": False,
            "database_available": bool(database),
            "compile_commands": database,
            "reason": "no build command/provider configured" if database else "compile_commands.json is not available",
        }

    def build(self, **options: Any) -> VerificationOutcome:
        status = self.capabilities()
        if not status["available"]:
            return VerificationOutcome(stage=STAGE_BUILD, status="unavailable", next_action=NEXT_MANUAL)
        return VerificationOutcome(stage=STAGE_BUILD, status="unavailable", next_action=NEXT_MANUAL)

    def test(self, **options: Any) -> VerificationOutcome:
        return VerificationOutcome(stage=STAGE_TEST, status="unavailable", next_action=NEXT_MANUAL)
