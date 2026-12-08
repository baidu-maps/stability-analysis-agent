"""Coordinate the four code index categories with explicit degradation."""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional


class CodeIndex:
    """Unified facade over file, symbol, reference and semantic indexes."""

    def __init__(self, code_roots: Iterable[str]) -> None:
        self.code_roots = [str(Path(root).expanduser().resolve()) for root in code_roots if str(root).strip()]
        self._updated = False

    @staticmethod
    def _revision(root: str) -> Optional[str]:
        try:
            proc = subprocess.run(["git", "-C", root, "rev-parse", "HEAD"], capture_output=True, text=True, timeout=3, check=False)
            value = proc.stdout.strip()
            return value if proc.returncode == 0 and value else None
        except (OSError, subprocess.SubprocessError):
            return None

    def update(self) -> Dict[str, Any]:
        """Refresh available indexes and return their current status."""
        from core.context.code_evidence_index import CodeEvidenceIndex
        from core.context.crash_repo_map import CrashRepoMap
        from core.services.code_index_service import get_code_index_for_roots

        file_index = get_code_index_for_roots(self.code_roots)
        file_index.wait_ready(timeout=3.0)
        revision = next((value for value in (self._revision(root) for root in self.code_roots) if value), None)
        evidence = CodeEvidenceIndex().update(self.code_roots, revision=revision)
        repo_map = CrashRepoMap(self.code_roots).build()
        self._updated = True
        return {
            "revision": revision,
            "file": {"available": file_index.is_ready(), "incremental": True},
            "symbol": {"available": True, "incremental": True, "symbols": len(repo_map.symbols)},
            "reference": {"available": True, "incremental": True, "edges": len(repo_map.edges)},
            "semantic": {"available": False, "incremental": False, "reason": "source embedding index is not configured"},
            "evidence_fingerprint": evidence.fingerprint,
        }

    def status(self) -> Dict[str, Any]:
        """Return the last known index status without rescanning."""
        return {
            "updated": self._updated,
            "categories": ["file", "symbol", "reference", "semantic"],
            "semantic_available": False,
        }

    def search(self, category: str, query: str, **options: Any) -> Dict[str, Any]:
        """Query one index category; semantic queries explicitly degrade."""
        category = str(category or "").strip().lower()
        if category == "file":
            from core.services.code_index_service import get_code_index_for_roots
            paths = get_code_index_for_roots(self.code_roots).lookup(query)
            return {"success": True, "category": category, "locations": [{"file": path} for path in paths]}
        if category == "symbol":
            from core.intelligence.search.search_matrix import CodeSearchMatrix
            return CodeSearchMatrix(self.code_roots).search("symbol", query, **options)
        if category == "reference":
            from core.intelligence.search.search_matrix import CodeSearchMatrix
            return CodeSearchMatrix(self.code_roots).search("symbol", query, mode="find_references", **options)
        if category == "semantic":
            return {"success": False, "category": category, "error": "source semantic index is not configured", "degraded": True}
        return {"success": False, "category": category, "error": f"unknown index category: {category}"}