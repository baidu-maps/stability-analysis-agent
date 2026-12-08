"""Build a project architecture view from build files, directories and symbols.

CMake targets are extracted with a coarse parser: a full build-system front end
is brittle across toolchains, so low confidence is recorded instead of guessing.
Module boundaries need two independent signals, otherwise they stay ``ambiguous``.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core.intelligence.architecture import models as model_types
from core.intelligence.architecture.models import (
    AMBIGUOUS,
    BOUNDARY_BUILD,
    BOUNDARY_DIRECTORY,
    BOUNDARY_NAMESPACE,
    BuildTarget,
    DependencyEdge,
    ModuleInfo,
)
from core.services.repo_scan_limits import MAX_INDEX_FILES, collapse_nested_roots

_BUILD_FILES = {
    "cmakelists.txt": "cmake",
    "makefile": "cmake",
    "gnumakefile": "make",
    "build.gradle": "gradle",
    "build.gradle.kts": "gradle",
    "build.xml": "ant",
    "package.json": "npm",
    "cargo.toml": "cargo",
    "go.mod": "go",
}
_TARGET_RE = re.compile(r"add_(library|executable)\s*\(\s*([\w.\-]+)", re.IGNORECASE)
_LINK_RE = re.compile(r"target_link_libraries\s*\(\s*([\w.\-]+)([^)]*)\)", re.IGNORECASE | re.DOTALL)
_EXCLUDE_DIRS = {".git", ".svn", ".hg", ".idea", ".vscode", "build", "out", "output", "bin", "obj", "node_modules", "third_party", "vendor", "external", "generated"}
_SCHEMA_VERSION = 1


class ProjectArchitecture:
    """Analyze whole-project structure and persist it per revision."""

    def __init__(self, code_intelligence: Any, *, cache_dir: Optional[str] = None, persist: bool = True) -> None:
        self.code_intelligence = code_intelligence
        self.code_roots = collapse_nested_roots(list(code_intelligence.code_roots))
        self.persist = persist
        self.snapshot = model_types.ProjectArchitecture(root_path=self.code_roots[0] if self.code_roots else "")
        self._cache_path: Optional[Path] = None
        if persist and self.code_roots and cache_dir:
            digest = hashlib.sha256("|".join(self.code_roots).encode("utf-8")).hexdigest()[:16]
            self._cache_path = Path(cache_dir) / "stability-analysis-agent" / "project-architecture" / f"{digest}-v{_SCHEMA_VERSION}.json"

    def analyze(self) -> Dict[str, Any]:
        """Rebuild the snapshot, reusing a persisted one when the commit matches."""
        cached = self._load()
        if cached is not None:
            self.snapshot = cached
            return {"cached": True, "revision": self.snapshot.revision, "modules": len(self.snapshot.modules)}
        build_systems, targets = self._scan_build_files()
        modules = self._modules(targets)
        dependencies = self._dependencies(targets)
        self.snapshot = model_types.ProjectArchitecture(
            root_path=self.snapshot.root_path,
            revision=self._revision(),
            build_systems=build_systems,
            targets=targets,
            modules=modules,
            dependencies=dependencies,
            compile_commands=self._compile_commands(),
            build_command_hint=self._build_hint(build_systems, targets),
        )
        self._save()
        return {"cached": False, "revision": self.snapshot.revision, "modules": len(self.snapshot.modules)}

    def modules_report(self) -> List[Dict[str, Any]]:
        return [row.to_dict() for row in self.snapshot.modules]

    def dependencies_report(self, *, kind: str = "") -> List[Dict[str, Any]]:
        rows = [row.to_dict() for row in self.snapshot.dependencies]
        return [row for row in rows if not kind or row["kind"] == kind]

    def to_dict(self) -> Dict[str, Any]:
        return self.snapshot.to_dict()

    def apply_thread_affinity(self) -> Dict[str, Any]:
        """Attach thread evidence to modules; names alone never imply affinity."""
        model = self.code_intelligence.thread_model()
        model.build()
        by_function: Dict[str, List[Dict[str, Any]]] = {}
        for row in model.threads_report():
            for function in row.get("executed_functions") or []:
                by_function.setdefault(str(function), []).append({
                    "thread_id": row.get("thread_id", ""),
                    "evidence_origin": row.get("evidence_origin", "static"),
                })
        updated = 0
        for module in self.snapshot.modules:
            affinity = []
            for path in module.paths:
                for function, rows in by_function.items():
                    if function in path:
                        affinity.extend(rows)
            if affinity:
                module.thread_affinity = affinity
                updated += 1
        return {"modules_with_affinity": updated, "coverage_scope": "executed-only"}

    def _revision(self) -> str:
        from core.intelligence.syntax.syntax_index import _git_commit

        for root in self.code_roots:
            commit = _git_commit(root)
            if commit:
                return commit
        return "no-git"

    def _load(self) -> Optional[model_types.ProjectArchitecture]:
        if self._cache_path is None or not self._cache_path.is_file():
            return None
        try:
            payload = json.loads(self._cache_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        if not isinstance(payload, dict) or int(payload.get("schema_version") or 0) != _SCHEMA_VERSION:
            return None
        if str(payload.get("revision") or "") != self._revision():
            return None
        data = payload.get("snapshot")
        if not isinstance(data, dict):
            return None
        return model_types.ProjectArchitecture(
            root_path=str(data.get("root_path") or ""),
            revision=str(data.get("revision") or ""),
            build_systems=[str(x) for x in data.get("build_systems") or []],
            targets=[BuildTarget(**row) for row in data.get("targets") or [] if isinstance(row, dict)],
            modules=[ModuleInfo(**row) for row in data.get("modules") or [] if isinstance(row, dict)],
            dependencies=[DependencyEdge(**row) for row in data.get("dependencies") or [] if isinstance(row, dict)],
            compile_commands=[str(x) for x in data.get("compile_commands") or []],
            build_command_hint=dict(data.get("build_command_hint") or {}),
        )

    def _save(self) -> None:
        if self._cache_path is None:
            return
        try:
            self._cache_path.parent.mkdir(parents=True, exist_ok=True)
            payload = {"schema_version": _SCHEMA_VERSION, "revision": self.snapshot.revision, "snapshot": self.snapshot.to_dict()}
            self._cache_path.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
        except OSError:
            return

    def _compile_commands(self) -> List[str]:
        from core.intelligence.repo.repository_scanner import find_compile_commands

        return find_compile_commands(self.code_roots)

    def _build_hint(self, build_systems: List[str], targets: List[BuildTarget]) -> Dict[str, Any]:
        """Report whether a build command can be inferred, without guessing one."""
        if not build_systems:
            return {"available": False, "reason": "no build system detected"}
        if not targets:
            return {"available": False, "reason": "no build target detected"}
        return {"available": True, "build_systems": build_systems, "targets": [row.name for row in targets]}

    def _scan_build_files(self) -> Tuple[List[str], List[BuildTarget]]:
        systems: List[str] = []
        targets: List[BuildTarget] = []
        remaining = MAX_INDEX_FILES
        for root in self.code_roots:
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = [name for name in dirnames if name not in _EXCLUDE_DIRS and not name.startswith(".")]
                for name in filenames:
                    if remaining <= 0:
                        return systems, targets
                    remaining -= 1
                    system = _BUILD_FILES.get(name.lower())
                    if not system:
                        continue
                    if system not in systems:
                        systems.append(system)
                    path = Path(dirpath, name)
                    targets.extend(self._parse_targets(path, system))
        return systems, targets

    @staticmethod
    def _parse_targets(path: Path, system: str) -> List[BuildTarget]:
        if system != "cmake":
            return []
        try:
            text = path.read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return []
        links: Dict[str, List[str]] = {}
        for name, rest in _LINK_RE.findall(text):
            values = [item for item in rest.split() if item not in {"PUBLIC", "PRIVATE", "INTERFACE"}]
            links.setdefault(name, []).extend(values)
        rows: List[BuildTarget] = []
        for kind, name in _TARGET_RE.findall(text):
            rows.append(BuildTarget(
                name=name,
                kind=kind.lower(),
                links=links.get(name, []),
                build_file=str(path),
                confidence="inferred",
            ))
        return rows

    def _modules(self, targets: List[BuildTarget]) -> List[ModuleInfo]:
        """Group directories into modules only with two agreeing signals."""
        target_by_dir: Dict[str, List[str]] = {}
        for row in targets:
            if row.build_file:
                target_by_dir.setdefault(str(Path(row.build_file).parent), []).append(row.name)
        modules: List[ModuleInfo] = []
        for root in self.code_roots:
            for dirpath, dirnames, _ in os.walk(root):
                dirnames[:] = [name for name in dirnames if name not in _EXCLUDE_DIRS and not name.startswith(".")]
                if dirpath == root:
                    continue
                evidence = [BOUNDARY_DIRECTORY]
                names = target_by_dir.get(dirpath)
                if names:
                    evidence.append(BOUNDARY_BUILD)
                namespaces = self._namespaces(dirpath)
                if namespaces:
                    evidence.append(BOUNDARY_NAMESPACE)
                modules.append(ModuleInfo(
                    name=Path(dirpath).name,
                    paths=[dirpath],
                    targets=names or [],
                    boundary_evidence=evidence,
                    ambiguous=len(set(evidence)) < 2,
                ))
        return modules

    @staticmethod
    def _namespaces(dirpath: str) -> List[str]:
        """Detect namespace declarations as an independent boundary signal."""
        found: List[str] = []
        try:
            entries = list(Path(dirpath).iterdir())
        except OSError:
            return found
        for entry in entries:
            if entry.suffix.lower() not in {".h", ".hpp", ".cpp", ".cc", ".cxx"}:
                continue
            try:
                text = entry.read_text(encoding="utf-8", errors="ignore")
            except OSError:
                continue
            match = re.search(r"^\s*namespace\s+([\w:]+)", text, re.MULTILINE)
            if match and match.group(1) not in found:
                found.append(match.group(1))
            if len(found) >= 3:
                break
        return found

    def _dependencies(self, targets: List[BuildTarget]) -> List[DependencyEdge]:
        edges: List[DependencyEdge] = []
        for row in targets:
            for link in row.links:
                edges.append(DependencyEdge(source=row.name, target=link, kind="compile", evidence=row.build_file))
        return edges