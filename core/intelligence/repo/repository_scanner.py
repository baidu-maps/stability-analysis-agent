"""Build lightweight repository metadata without parsing build files."""
from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Dict, Iterable, List

from core.intelligence.models import RepositoryInfo
from core.services.repo_scan_limits import MAX_INDEX_FILES, collapse_nested_roots


_LANGUAGE_BY_SUFFIX = {
    ".c": "c",
    ".h": "c",
    ".cc": "cpp",
    ".cpp": "cpp",
    ".cxx": "cpp",
    ".hpp": "cpp",
    ".hxx": "cpp",
    ".m": "objective-c",
    ".mm": "objective-cpp",
    ".java": "java",
    ".kt": "kotlin",
    ".swift": "swift",
    ".py": "python",
    ".ts": "typescript",
    ".tsx": "typescript",
    ".js": "javascript",
    ".jsx": "javascript",
}
_BUILD_FILES = {
    "cmakelists.txt": "cmake",
    "makefile": "make",
    "gnumakefile": "make",
    "build.gradle": "gradle",
    "build.gradle.kts": "gradle",
    "settings.gradle": "gradle",
    "settings.gradle.kts": "gradle",
    "gradlew": "gradle",
    "build.xml": "ant",
    "package.json": "npm",
    "pnpm-lock.yaml": "pnpm",
    "yarn.lock": "yarn",
    "cargo.toml": "cargo",
    "go.mod": "go",
    "build.sbt": "sbt",
}
_EXCLUDE_DIRS = {
    ".git", ".svn", ".hg", ".idea", ".vscode", "build", "builds", "out",
    "output", "bin", "obj", "node_modules", "third_party", "third-party",
    "vendor", "external", "generated", ".crash_agent",
}
_MODULE_IGNORES = _EXCLUDE_DIRS | {"src", "source", "sources", "include", "test", "tests"}


class RepositoryScanner:
    """Read bounded repository structure and return RepositoryInfo."""

    def __init__(self, max_files: int = MAX_INDEX_FILES) -> None:
        self.max_files = max(1, int(max_files))

    def scan(self, code_roots: Iterable[str]) -> RepositoryInfo:
        roots = collapse_nested_roots(code_roots)
        if not roots:
            return RepositoryInfo(root_path="")
        languages = set()
        modules = set()
        build_systems = set()
        remaining = self.max_files
        for root in roots:
            modules.add(Path(root).name)
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = sorted(name for name in dirnames if name not in _EXCLUDE_DIRS and not name.startswith("."))
                if dirpath == root:
                    modules.update(name for name in dirnames if name.lower() not in _MODULE_IGNORES)
                for name in filenames:
                    if remaining <= 0:
                        break
                    remaining -= 1
                    lower = name.lower()
                    build_system = _BUILD_FILES.get(lower)
                    if build_system:
                        build_systems.add(build_system)
                    language = _LANGUAGE_BY_SUFFIX.get(Path(name).suffix.lower())
                    if language:
                        languages.add(language)
                if remaining <= 0:
                    break
            if remaining <= 0:
                break
        return RepositoryInfo(
            root_path=roots[0],
            languages=sorted(languages),
            modules=sorted(modules),
            build_systems=sorted(build_systems),
            compile_commands=find_compile_commands(roots, max_files=self.max_files),
            capabilities=repository_capabilities(roots),
        )


#: compile_commands.json lives at the root or in a shallow build dir
#: (``build/``, ``out/<os>/<cfg>/``); a full-tree walk on a large repo costs
#: seconds and capabilities() is probed on every graph/LSP/clang call.
COMPILE_DB_MAX_DEPTH = 5


def find_compile_commands(
    roots: Iterable[str],
    *,
    max_files: int = MAX_INDEX_FILES,
    max_depth: int = COMPILE_DB_MAX_DEPTH,
) -> List[str]:
    """Locate compile_commands.json files, which Clang-based analysis requires.

    Includes databases produced by the compile-database generators in the
    central cache, so a DB generated at observe time is visible to libclang and
    clangd without being written into the source tree.
    """
    found: List[str] = []
    for root in collapse_nested_roots(roots):
        candidate = Path(root) / "compile_commands.json"
        if candidate.is_file():
            found.append(str(candidate.resolve()))
        base_depth = str(root).rstrip(os.sep).count(os.sep)
        for dirpath, dirnames, _ in os.walk(root):
            if dirpath.rstrip(os.sep).count(os.sep) - base_depth >= max(0, int(max_depth)):
                dirnames[:] = []
            else:
                dirnames[:] = [name for name in dirnames if not name.startswith(".") and name not in {"node_modules", "third_party", "vendor"}]
            candidate = Path(dirpath) / "compile_commands.json"
            if candidate.is_file():
                resolved = str(candidate.resolve())
                if resolved not in found:
                    found.append(resolved)
            if len(found) >= max(1, int(max_files)):
                return found
    return found


def repository_capabilities(roots: Iterable[str] = ()) -> Dict[str, Any]:
    """Report which optional analysis backends are installed in this environment.

    ``compile_commands`` reflects whether a real database was found under ``roots``
    (or a generator is available to build one), instead of a hardcoded ``False``.
    """
    from core.intelligence.clang import compile_database

    probe = compile_database.check(roots)
    return {
        "libclang": _libclang_available(),
        "compile_commands": bool(probe.get("available")),
        "compile_commands_source": probe.get("source"),
        "compile_commands_degraded": bool(probe.get("degraded")),
        "tree_sitter": _tree_sitter_available(),
    }


def _libclang_available() -> bool:
    try:
        import clang.cindex  # noqa: F401
    except Exception:
        return False
    return True


def _tree_sitter_available() -> bool:
    try:
        import tree_sitter_languages  # noqa: F401
    except Exception:
        return False
    return True