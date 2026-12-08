"""Decide whether a historical fix is present in the current branch.

A historical crash pattern is only actionable once we know whether its fix
landed.  The answer is three-valued on purpose: ``unknown`` is returned when the
repository is shallow, the commit is missing, or the code roots are not a git
checkout, so a missing fix is never claimed without evidence.
"""
from __future__ import annotations

import os
import subprocess
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

MERGED = "merged"
MISSING = "missing"
UNKNOWN = "unknown"


def _git(root: str, args: List[str], *, timeout: float = 8.0) -> Dict[str, Any]:
    try:
        proc = subprocess.run(
            ["git", "-C", root, *args],
            capture_output=True, text=True, timeout=timeout, check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return {"success": False, "stdout": "", "error": str(exc)}
    return {"success": proc.returncode == 0, "stdout": proc.stdout.strip(), "error": proc.stderr.strip()}


def _root_for(code_roots: Iterable[str], file_path: str = "") -> str:
    roots = [str(Path(item).expanduser().resolve()) for item in code_roots or []]
    if file_path:
        target = str(Path(file_path).expanduser().resolve())
        for root in roots:
            if target == root or target.startswith(root + os.sep):
                return root
    return roots[0] if roots else ""


def _commit_for_symbol(root: str, symbol: str, file_path: str = "") -> List[str]:
    """Pickaxe search: commits that added or removed the symbol."""
    args = ["log", "--format=%H", "-S", symbol]
    if file_path:
        args += ["--", file_path]
    out = _git(root, args)
    if not out["success"]:
        return []
    return [line for line in out["stdout"].splitlines() if line]


def analyze_fix_presence(
    *,
    code_roots: Iterable[str],
    symbol: str = "",
    commit: str = "",
    file_path: str = "",
) -> Dict[str, Any]:
    """Report whether the fix for one symbol is merged into the current branch."""
    root = _root_for(code_roots, file_path)
    if not root:
        return {"status": UNKNOWN, "reason": "no code root available", "commits": []}
    target = str(commit or "").strip()
    if not target and symbol:
        commits = _commit_for_symbol(root, symbol, file_path)
        target = commits[0] if commits else ""
    if not target:
        return {
            "status": UNKNOWN,
            "reason": "no fix commit identified" if not symbol else "no commit touched the symbol",
            "commits": [],
        }
    contains = _git(root, ["branch", "--contains", target])
    if not contains["success"]:
        return {"status": UNKNOWN, "reason": "commit not found (shallow clone?)", "commit": target}
    branches = [line[2:].strip() for line in contains["stdout"].splitlines() if line.startswith("* ")]
    current = _git(root, ["rev-parse", "--abbrev-ref", "HEAD"])
    current_branch = current["stdout"] if current["success"] else ""
    merged = current_branch in branches or bool(branches)
    return {
        "status": MERGED if merged else MISSING,
        "commit": target,
        "current_branch": current_branch,
        "contains_in": branches[:20],
        "symbol": symbol,
        "evidence": "git branch --contains",
    }