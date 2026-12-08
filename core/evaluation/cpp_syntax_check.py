"""Baseline-relative Clang syntax probe; never invokes project build commands.

A standalone translation unit is useful for dependency-light code. Without the
target's include paths/defines it may not compile even before the change; that
is missing coverage, not a reason to reject the patch or claim a target build.
"""
from __future__ import annotations

import re
import shutil
import subprocess
import time
from pathlib import Path
from typing import Any, Dict, Optional


_DIAGNOSTIC = re.compile(r"^<stdin>:(\d+):(\d+): (?:fatal )?error: (.+)$", re.M)
# Without target flags a newly used platform symbol/type or language feature
# may legitimately be unknown to host clang. Only gate unambiguous parse errors.
_PARSE_ERROR = re.compile(
    r"a type specifier is required|requires a type specifier|extra qualification|"
    r"expected (?:';'|'\)'|'\}'|'\]'|expression\b)"
)


def check_cpp_syntax(path: Path, text: str, original: Optional[str], deadline: float) -> Dict[str, Any]:
    result: Dict[str, Any] = {"file": str(path), "provider": "clang_standalone", "status": "unavailable"}
    clang = shutil.which("clang++")
    if not clang:
        return {**result, "reason": "compiler_not_found"}
    # -iquote reproduces resolution of local includes for the stdin buffer.
    # Use fixed arguments: do not run hooks, response files or commands from the repo.
    args = [clang, "-x", "objective-c++" if path.suffix.lower() == ".mm" else "c++",
            "-std=c++17", "-fsyntax-only", "-fno-color-diagnostics", "-ferror-limit=5",
            "-Wno-everything", "-iquote", str(path.parent), "-"]

    def parse(source: str) -> subprocess.CompletedProcess:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(args, 0)
        return subprocess.run(args, input=source, capture_output=True, encoding="utf-8",
                              errors="replace", timeout=min(remaining, 3.0), check=False)

    try:
        candidate = parse(text)
        if candidate.returncode == 0:
            return {**result, "status": "passed"}
        diagnostics = _DIAGNOSTIC.findall(candidate.stderr)
        # A follow-on "expected expression" after an unresolved project type
        # is not an independent syntax defect.
        if not diagnostics or not _PARSE_ERROR.search(diagnostics[0][2]) or original is None:
            detail = (diagnostics or [("", "", candidate.stderr.strip())])[0][2]
            return {**result, "reason": "standalone_context_incomplete", "detail": detail[:350]}
        if parse(original).returncode:
            return {**result, "reason": "baseline_not_compilable"}
        line, _, message = diagnostics[0]
        return {**result, "status": "failed", "line": int(line), "diagnostic": message}
    except subprocess.TimeoutExpired:
        return {**result, "reason": "timeout"}
    except OSError as exc:
        return {**result, "reason": "compiler_unavailable", "detail": str(exc)}
