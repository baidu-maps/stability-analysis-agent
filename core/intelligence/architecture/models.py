"""Project architecture data structures.

Boundaries are recorded with the evidence that produced them, because directory
names alone do not define architecture.  Compile-time and runtime dependencies
are stored separately since dynamic registration and callbacks often diverge.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List

BOUNDARY_BUILD = "build-target"
BOUNDARY_DIRECTORY = "directory"
BOUNDARY_NAMESPACE = "namespace"
AMBIGUOUS = "ambiguous"

CONFIRMED = "confirmed"
INFERRED = "inferred"


@dataclass(frozen=True)
class BuildTarget:
    """One build target extracted from a build file."""

    name: str
    kind: str = ""
    sources: List[str] = field(default_factory=list)
    links: List[str] = field(default_factory=list)
    build_file: str = ""
    confidence: str = INFERRED

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ModuleInfo:
    """A module boundary with the evidence behind it."""

    name: str
    paths: List[str] = field(default_factory=list)
    targets: List[str] = field(default_factory=list)
    boundary_evidence: List[str] = field(default_factory=list)
    ambiguous: bool = False
    thread_affinity: List[Dict[str, Any]] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class DependencyEdge:
    """A compile-time or runtime dependency between two modules."""

    source: str
    target: str
    kind: str = "compile"
    evidence: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ProjectArchitecture:
    """Whole-project architecture snapshot."""

    root_path: str = ""
    revision: str = ""
    build_systems: List[str] = field(default_factory=list)
    targets: List[BuildTarget] = field(default_factory=list)
    modules: List[ModuleInfo] = field(default_factory=list)
    dependencies: List[DependencyEdge] = field(default_factory=list)
    compile_commands: List[str] = field(default_factory=list)
    build_command_hint: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        payload = asdict(self)
        payload["targets"] = [row.to_dict() for row in self.targets]
        payload["modules"] = [row.to_dict() for row in self.modules]
        payload["dependencies"] = [row.to_dict() for row in self.dependencies]
        return payload