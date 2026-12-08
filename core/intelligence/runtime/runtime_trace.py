"""Runtime trace provider interface for dynamic call evidence.

A trace only covers executed paths, so ``coverage_scope`` is mandatory: callers
must never treat these edges as a complete call graph.  Concrete backends
(Perfetto / LTTng / Tracy / custom / sanitizer coverage) plug in by implementing
``RuntimeTraceProvider``; the default reports itself unavailable.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterable, List, Optional, Protocol

COVERAGE_EXECUTED_ONLY = "executed-only"

SOURCE_PERFETTO = "perfetto"
SOURCE_LTTNG = "lttng"
SOURCE_TRACY = "tracy"
SOURCE_CUSTOM = "custom"
SOURCE_SANITIZER_COVERAGE = "sanitizer-coverage"
SOURCE_CRASH_STACK = "crash-stack"


@dataclass(frozen=True)
class RuntimeTrace:
    """One observed call, tied to a thread and an execution order."""

    function: str
    source: str
    coverage_scope: str = COVERAGE_EXECUTED_ONLY
    thread: str = ""
    order: int = 0
    duration_ns: int = 0
    caller: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class RuntimeTraceBundle:
    """A captured trace plus the scenario it covered."""

    source: str
    rows: List[RuntimeTrace] = field(default_factory=list)
    scenario: str = ""
    coverage_scope: str = COVERAGE_EXECUTED_ONLY

    def to_dict(self) -> Dict[str, Any]:
        payload = asdict(self)
        payload["rows"] = [row.to_dict() for row in self.rows]
        return payload


class RuntimeTraceProvider(Protocol):
    """Interface a user implements to feed runtime evidence into the graph."""

    def capabilities(self) -> Dict[str, Any]:
        ...

    def trace(self, **options: Any) -> RuntimeTraceBundle:
        ...


class UnavailableTraceProvider:
    """Default provider used until a tracing backend is configured."""

    def __init__(self, code_roots: Optional[Iterable[str]] = None) -> None:
        self.code_roots = list(code_roots or [])

    def capabilities(self) -> Dict[str, Any]:
        """Report dynamic tracing as off with an explicit reason."""
        return {
            "available": False,
            "provider": "runtime-trace",
            "coverage_scope": COVERAGE_EXECUTED_ONLY,
            "reason": "runtime trace provider is not configured",
        }

    def trace(self, **options: Any) -> RuntimeTraceBundle:
        return RuntimeTraceBundle(source="none", rows=[], scenario="", coverage_scope=COVERAGE_EXECUTED_ONLY)