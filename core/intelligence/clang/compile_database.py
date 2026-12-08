"""Compile-database acquisition: detect, generate and degrade gracefully.

Clang-based analysis (types, precise call edges) needs ``compile_commands.json``.
This module separates three concerns so the open-source core stays generic:

- detection: is a database already present, and which generator could build one;
- generation: a registry of pluggable ``CompileDatabaseGenerator`` backends
  (CMake/Bazel/... in open source, a skill-backed one in the closed-source repo);
- degradation: an explicit ``degraded`` result with a ``reason`` instead of faking.

Nothing here runs a build implicitly. ``check()`` is cheap and side-effect free;
``ensure()`` only generates when a caller explicitly asks it to.
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from core.intelligence.repo.repository_scanner import find_compile_commands

_GENERATORS: Dict[str, "CompileDatabaseGenerator"] = {}


def register_generator(generator: "CompileDatabaseGenerator") -> None:
    """Register a generator instance under its ``name`` (last one wins)."""
    _GENERATORS[generator.name] = generator


def registered_generators() -> List[str]:
    """Return the names of currently registered generators in stable order."""
    return sorted(_GENERATORS)


class CompileDatabaseGenerator:
    """Interface for a backend that can produce ``compile_commands.json``."""

    name = "base"

    def can_handle(self, repo_root: str) -> bool:
        """Whether this generator recognises the build system at ``repo_root``."""
        raise NotImplementedError

    def generate(self, repo_root: str) -> Dict[str, Any]:
        """Attempt generation; return a result dict (never raise)."""
        raise NotImplementedError


def _result(
    *,
    available: bool,
    source: str,
    paths: Optional[Iterable[str]] = None,
    generator: str = "",
    reason: str = "",
    degraded: bool = False,
) -> Dict[str, Any]:
    return {
        "available": available,
        "source": source,
        "compile_commands": [str(item) for item in (paths or [])],
        "generator": generator,
        "reason": reason,
        "degraded": degraded,
    }


class CMakeCompileDatabaseGenerator(CompileDatabaseGenerator):
    """Generate a database by configuring a CMake project with export enabled.

    Only the configure stage runs (``cmake -S ... -B ...``); a full build is not
    required for ``compile_commands.json`` to be written.
    """

    name = "cmake"

    def __init__(self, *, build_subdir: Optional[str] = None, timeout_sec: int = 600) -> None:
        # ``build_subdir`` may be an absolute path (used verbatim) or a name under
        # the central cache. Default: central cache partitioned by repo fingerprint,
        # so no build artifacts are written inside the user's source tree.
        self.build_subdir = build_subdir
        self.timeout_sec = max(1, int(timeout_sec))

    def can_handle(self, repo_root: str) -> bool:
        return Path(repo_root, "CMakeLists.txt").is_file()

    def _build_dir(self, root: Path) -> Path:
        if self.build_subdir:
            candidate = Path(self.build_subdir).expanduser()
            return candidate if candidate.is_absolute() else root / candidate
        from core.services.repo_fingerprint import central_cache_dir, repo_fingerprint

        key = (repo_fingerprint([str(root)]) or "no-git")[:16]
        return central_cache_dir("compile-db", key)

    def generate(self, repo_root: str) -> Dict[str, Any]:
        root = Path(repo_root).expanduser().resolve()
        if shutil.which("cmake") is None:
            return _result(available=False, source="generated", generator=self.name,
                           reason="cmake is not installed", degraded=True)
        build_dir = self._build_dir(root)
        try:
            build_dir.mkdir(parents=True, exist_ok=True)
            completed = subprocess.run(
                [
                    "cmake", "-S", str(root), "-B", str(build_dir),
                    "-DCMAKE_EXPORT_COMPILE_COMMANDS=ON",
                ],
                check=False, capture_output=True, text=True, timeout=self.timeout_sec,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            return _result(available=False, source="generated", generator=self.name,
                           reason=f"cmake configure failed: {exc}", degraded=True)
        produced = build_dir / "compile_commands.json"
        if produced.is_file():
            return _result(available=True, source="generated", paths=[produced], generator=self.name)
        detail = (completed.stderr or completed.stdout or "").strip().splitlines()
        reason = detail[-1] if detail else f"cmake exited {completed.returncode}"
        return _result(available=False, source="generated", generator=self.name,
                       reason=f"compile_commands.json not produced: {reason}", degraded=True)


class SkillCompileDatabaseGenerator(CompileDatabaseGenerator):
    """Adapter that delegates generation to a skill-backed callable.

    The closed-source repo registers an instance whose ``runner`` invokes its
    ``*_engine_build_verify`` skill (which drives ``mk/cmake/build.sh`` with
    ``BUILD_EXPORT_CMD=ON``) and returns the produced database path(s).
    """

    name = "skill"

    def __init__(self, runner: Any, *, can_handle: Any = None) -> None:
        self._runner = runner
        self._can_handle = can_handle

    def can_handle(self, repo_root: str) -> bool:
        if self._can_handle is not None:
            return bool(self._can_handle(repo_root))
        return True

    def generate(self, repo_root: str) -> Dict[str, Any]:
        try:
            outcome = self._runner(repo_root)
        except Exception as exc:  # noqa: BLE001 - 生成失败降级而非崩溃
            return _result(available=False, source="generated", generator=self.name,
                           reason=f"skill generator failed: {exc}", degraded=True)
        if isinstance(outcome, dict):
            return outcome
        paths = [str(item) for item in (outcome or [])]
        if paths:
            return _result(available=True, source="generated", paths=paths, generator=self.name)
        return _result(available=False, source="generated", generator=self.name,
                       reason="skill generator produced no database", degraded=True)


def _default_generators() -> List[CompileDatabaseGenerator]:
    return [CMakeCompileDatabaseGenerator()]


def _existing_databases(roots: List[str]) -> List[str]:
    """Existing DBs under the roots plus any cached CMake build dir for a root."""
    found = list(find_compile_commands(roots))
    gen = CMakeCompileDatabaseGenerator()
    for root in roots:
        cached = gen._build_dir(Path(root)) / "compile_commands.json"
        resolved = str(cached.resolve())
        if cached.is_file() and resolved not in found:
            found.append(resolved)
    return found


def check(code_roots: Iterable[str]) -> Dict[str, Any]:
    """Report database availability without running any build.

    Returns existing databases if present; otherwise reports which registered
    generator *could* handle each root, and a degraded result when none can.
    """
    roots = [str(Path(root).expanduser().resolve()) for root in code_roots if str(root).strip()]
    existing = _existing_databases(roots)
    if existing:
        return _result(available=True, source="existing", paths=existing)
    candidates = []
    for root in roots:
        for gen in _GENERATORS.values():
            try:
                if gen.can_handle(root):
                    candidates.append({"root": root, "generator": gen.name})
                    break
            except Exception:  # noqa: BLE001
                continue
    if candidates:
        return _result(available=False, source="degraded", generator=candidates[0]["generator"],
                       reason="no database present; a generator can build one", degraded=True)
    return _result(available=False, source="degraded",
                   reason="no compile_commands.json and no generator can handle the roots",
                   degraded=True)


def ensure(code_roots: Iterable[str], *, run: bool = False) -> Dict[str, Any]:
    """Return a usable database, generating one only when ``run`` is True.

    Order: existing database -> first capable generator (executed if ``run``) ->
    degraded. Never raises.
    """
    roots = [str(Path(root).expanduser().resolve()) for root in code_roots if str(root).strip()]
    existing = _existing_databases(roots)
    if existing:
        return _result(available=True, source="existing", paths=existing)
    generators = list(_GENERATORS.values()) or _default_generators()
    for root in roots:
        for gen in generators:
            try:
                if not gen.can_handle(root):
                    continue
            except Exception:  # noqa: BLE001
                continue
            if not run:
                return _result(available=False, source="degraded", generator=gen.name,
                               reason="generator available but run=False", degraded=True)
            outcome = gen.generate(root)
            if outcome.get("available"):
                return outcome
            return outcome
    return _result(available=False, source="degraded",
                   reason="no generator could handle the roots", degraded=True)


def _bootstrap_default_generators() -> None:
    """Register the open-source default generators once at import time."""
    if not _GENERATORS:
        for gen in _default_generators():
            register_generator(gen)


_bootstrap_default_generators()