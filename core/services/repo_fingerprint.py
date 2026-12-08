"""Unified repository fingerprint for cache keys across code-intel indexes.

Branch/commit switches and submodule bumps must invalidate every derived cache
(syntax index, evidence index, crash repo map, ctags, ...). A single fingerprint
that folds in the parent HEAD, each checked-out submodule HEAD and the branch
name gives one cache key that changes on any of those, so a switch naturally
becomes "new key = new cache dir" while old caches stay reusable.

The fingerprint is intentionally cheap: a handful of ``git rev-parse`` /
``git submodule status`` calls, no full-tree walk. For non-git roots it falls
back to the resolved path so behaviour stays well-defined.
"""
from __future__ import annotations

import hashlib
import os
import subprocess
from pathlib import Path
from typing import List, Optional, Sequence


def central_cache_dir(*parts: str) -> Path:
    """Return ``${XDG_CACHE_HOME or ~/.cache}/stability-analysis-agent/<parts>``.

    Single source of truth for where rebuildable caches live, so nothing is
    written inside the user's source tree. Callers partition by repo fingerprint.
    """
    base = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
    return Path(base) / "stability-analysis-agent" / Path(*parts) if parts else Path(base) / "stability-analysis-agent"


def _git(root: Path, args: Sequence[str]) -> Optional[str]:
    try:
        completed = subprocess.run(
            ["git", "-C", str(root), *args],
            capture_output=True, text=True, check=False,
        )
    except OSError:
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()


def _head(root: Path) -> Optional[str]:
    return _git(root, ["rev-parse", "HEAD"])


def _branch(root: Path) -> Optional[str]:
    # ``--abbrev-ref HEAD`` returns "HEAD" when detached; keep the commit-only case.
    name = _git(root, ["rev-parse", "--abbrev-ref", "HEAD"])
    if not name or name == "HEAD":
        return None
    return name


def _submodule_heads(root: Path) -> List[str]:
    """Checked-out submodule identities as ``<path>@<sha>`` (recursive).

    Lines beginning with ``-`` are uninitialised and skipped; ``+``/``U`` markers
    are stripped so a dirty-but-checked-out submodule still contributes its SHA.
    """
    text = _git(root, ["submodule", "status", "--recursive"])
    if not text:
        return []
    heads: List[str] = []
    for line in text.splitlines():
        if not line or line[0] == "-":
            continue
        body = line[1:].strip() if line[0] in " +U" else line.strip()
        parts = body.split()
        if len(parts) >= 2 and parts[1]:
            sha = parts[0]
            heads.append(f"{parts[1]}@{sha}")
    return sorted(heads)


def repo_fingerprint(code_roots: Sequence[str]) -> Optional[str]:
    """Return a stable fingerprint for the roots (parent + submodules + branch).

    Returns ``None`` only when there is nothing to hash (no roots). Non-git roots
    contribute their resolved path so the key is still deterministic.
    """
    roots = [Path(str(root)).expanduser().resolve() for root in code_roots or [] if str(root).strip()]
    if not roots:
        return None
    parts: List[str] = []
    for root in roots:
        head = _head(root)
        if head is None:
            parts.append(f"path:{root}")
            continue
        branch = _branch(root)
        parts.append(f"repo:{root}:head:{head}:branch:{branch or 'detached'}")
        for sub in _submodule_heads(root):
            parts.append(f"sub:{root}:{sub}")
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def changed_files(old_rev: str, new_rev: str, code_roots: Sequence[str]) -> List[str]:
    """Files changed between two revisions per root (empty if not a git repo).

    Used to feed incremental recomputation (e.g. CodeGraph call edges) so only
    the diff set is rebuilt instead of the whole tree.
    """
    roots = [Path(str(root)).expanduser().resolve() for root in code_roots or [] if str(root).strip()]
    changed: List[str] = []
    for root in roots:
        if _head(root) is None:
            continue
        out = _git(root, ["diff", "--name-only", f"{old_rev}..{new_rev}"])
        if not out:
            continue
        for rel in out.splitlines():
            rel = rel.strip()
            if rel:
                resolved = str((root / rel).resolve())
                if resolved not in changed:
                    changed.append(resolved)
    return changed