"""Stable workspace fingerprints for Git and non-Git source roots."""
from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path
from typing import Optional, Sequence, Tuple


def workspace_revisions(code_roots: Sequence[str]) -> Tuple[Optional[str], Optional[str]]:
    roots = [Path(str(root)).expanduser().resolve() for root in code_roots or [] if str(root).strip()]
    source_parts = []
    worktree_parts = []
    for root in roots:
        try:
            git = subprocess.run(["git", "-C", str(root), "rev-parse", "HEAD"], capture_output=True, text=True, check=False)
            if git.returncode == 0:
                source_parts.append(git.stdout.strip())
        except OSError:
            pass
        for dirpath, dirs, filenames in os.walk(root):
            dirs[:] = sorted(d for d in dirs if d not in {
                ".git", ".cache", "__pycache__", "node_modules", "reports", ".venv"})
            for name in sorted(filenames):
                path = Path(dirpath) / name
                try:
                    stat = path.stat()
                    worktree_parts.append(f"{root}:{path.relative_to(root)}:{stat.st_size}:{stat.st_mtime_ns}")
                except OSError:
                    continue
    source = hashlib.sha256("\n".join(source_parts or worktree_parts).encode()).hexdigest() if source_parts or worktree_parts else None
    working = hashlib.sha256("\n".join(source_parts + worktree_parts).encode()).hexdigest() if source_parts or worktree_parts else None
    return source, working
