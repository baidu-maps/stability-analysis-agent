"""Dispatch the supported code retrieval strategies through one result schema."""
from __future__ import annotations

import fnmatch
import os
from itertools import islice
from pathlib import Path
from typing import Any, Dict, Iterable, Iterator, List, Optional

from core.intelligence.models import CodeLocation


def default_anchor_local(config: Any, resolved: Any) -> bool:
    """Keep the named scope policy separate from individually selected backends."""
    from core.intelligence.config import is_fast_intel_profile, normalize_intel_profile

    if isinstance(config, str):
        return is_fast_intel_profile(config)
    if isinstance(config, dict) and "profile" in config:
        return normalize_intel_profile(config.get("profile")) == "fast"
    # A resolved config has no profile name. Recognise the fast backend pair,
    # not every custom/deep configuration that happens to use rg.
    return resolved.symbol_backend == "rg" and resolved.file_backend == "walk"


def walk_filename_matches(roots: Iterable[str], pattern: str, *, exact: bool) -> Iterator[str]:
    """Yield distinct paths; filename lookup is exact, matrix glob/text is fuzzy."""
    seen = set()
    for root in roots:
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [name for name in dirnames if name not in {".git", "build", "out", "node_modules", "third_party", "vendor"}]
            for name in filenames:
                match = (name == pattern if exact else
                         pattern in name.lower() or fnmatch.fnmatch(name.lower(), pattern))
                if match:
                    path = str(Path(dirpath, name).resolve())
                    if path not in seen:
                        seen.add(path)
                        yield path


class _CodeIntelligenceView:
    """Minimal view so the semantic index can reuse the syntax cache by roots."""

    def __init__(self, code_roots: Iterable[str]) -> None:
        self.code_roots = list(code_roots)


class CodeSearchMatrix:
    """Search source code by file, text, symbol, AST, embedding or history."""

    MODES = frozenset({"file", "glob", "text", "keyword", "regex", "symbol", "ast", "semantic", "history", "lsp"})

    def __init__(self, code_roots: Iterable[str], *, lsp_adapter: Optional[Any] = None,
                 config: Optional[Any] = None, anchor_files: Optional[Iterable[str]] = None,
                 prefer_anchor_local: Optional[bool] = None) -> None:
        from core.intelligence.config import resolve_config

        self.code_roots = [str(Path(root).expanduser().resolve()) for root in code_roots if str(root).strip()]
        self.lsp_adapter = lsp_adapter
        self.config = resolve_config(config)
        self.anchor_files = anchor_files
        self.prefer_anchor_local = (default_anchor_local(config, self.config)
                                    if prefer_anchor_local is None else prefer_anchor_local)

    def search_code(self, query: str, **options: Any) -> Dict[str, Any]:
        """Dispatch a raw repo search using the same scope as the search matrix."""
        from core.context.repo_search import RepoSearchService

        if str(options.get("mode") or "").strip().lower() in {"find_symbol", "symbol"}:
            if options.get("prefer_anchor_local") is None:
                options["prefer_anchor_local"] = self.prefer_anchor_local
            if "anchors" not in options:
                options.setdefault("anchor_files", self.anchor_files)
        return RepoSearchService(
            self.code_roots, use_ctags_index=self.config.symbol_backend == "ctags",
            text_search=self.config.text_search,
        ).execute({"query": query, **options})

    def search(self, mode: str, query: str, **options: Any) -> Dict[str, Any]:
        normalized = str(mode or "").strip().lower()
        # keyword/regex/grep are one capability (text search); collapse to "text".
        aliases = {
            "grep": "text", "keyword": "text", "regex": "text",
            "find_symbol": "symbol", "find_references": "symbol",
            "blame": "history", "log": "history",
        }
        normalized = aliases.get(normalized, normalized)
        if normalized not in self.MODES:
            return self._result(normalized, query, success=False, error=f"unsupported mode: {mode}")
        if not self.code_roots:
            return self._result(normalized, query, success=False, error="code_roots is empty")
        if normalized == "lsp":
            return self._lsp(query, **options)
        handlers = {
            "file": self._file,
            "glob": self._file,
            "text": self._text,
            "symbol": self._symbol,
            "ast": self._ast,
            "semantic": self._semantic,
            "history": self._history,
        }
        try:
            return handlers[normalized](query, **options)
        except Exception as exc:
            return self._result(normalized, query, success=False, error=str(exc))

    def _result(self, mode: str, query: str, *, success: bool, locations: Optional[List[Dict[str, Any]]] = None, **extra: Any) -> Dict[str, Any]:
        rows = locations or []
        payload = {"success": success, "mode": mode, "query": query, "locations": rows, "total": len(rows)}
        payload.update(extra)
        return payload

    @staticmethod
    def _location(path: str, line: int = 0, symbol: str = "", source: str = "") -> Dict[str, Any]:
        return CodeLocation(path=path, line_start=line, line_end=line, symbol=symbol or None, confidence=0.7, source=source).to_dict()

    def _file(self, query: str, **options: Any) -> Dict[str, Any]:
        # Prefer the shared filename index (CodeIndexService) over a raw walk so
        # there is one authoritative file resolver; fall back to walk when index off.
        if self.config.file_backend == "index":
            try:
                from core.services.code_index_service import get_code_index_for_roots

                index = get_code_index_for_roots(self.code_roots)
                index.wait_ready(timeout=2.0)
                limit = int(options.get("limit") or 100)
                rows = [
                    {"location": self._location(path, source="filename_index"), "file": path}
                    for path in index.lookup(query)[:limit]
                ]
                return self._result("file", query, success=True, locations=rows, provider="filename_index")
            except Exception:  # noqa: BLE001 - fall through to walk
                pass
        pattern = str(query or "").strip().lower()
        paths = walk_filename_matches(self.code_roots, pattern, exact=False)
        rows = [{"location": self._location(path, source="glob"), "file": path}
                for path in islice(paths, max(1, int(options.get("limit") or 100)))]
        return self._result("file", query, success=True, locations=rows)

    def _text(self, query: str, **options: Any) -> Dict[str, Any]:
        # Single authoritative text-search path (ripgrep via RepoSearchService,
        # python fallback). keyword/regex/grep all collapse here.
        out = self.search_code(query, mode="grep", **options)
        return self._result("text", query, success=bool(out.get("success")), locations=out.get("matches") or [], error=out.get("error"), provider=out.get("stats"))

    def _symbol(self, query: str, **options: Any) -> Dict[str, Any]:
        # ctags is the authoritative symbol backend; rg/walk are fallbacks chosen
        # by config.symbol_backend. RepoSearchService already does ctags->rg.
        out = self.search_code(query, mode="find_symbol", **options)
        rows = out.get("definitions") or out.get("matches") or []
        detail = {k: out[k] for k in ("status", "diagnostics", "degraded", "degradation_reason", "truncated") if k in out}
        return self._result("symbol", query, success=bool(out.get("success")), locations=rows, error=out.get("error"), **detail)

    def _ast(self, query: str, **options: Any) -> Dict[str, Any]:
        # No standalone AST parser yet; ast is a degraded alias of symbol.
        out = self._symbol(query, **options)
        out["provider"] = "anchor_local_search" if "diagnostics" in out else "symbol"
        out["degraded"] = True
        if not out.get("degradation_reason"):
            out["degradation_reason"] = "AST parser unavailable; symbol search used"
        return out

    def _semantic(self, query: str, **options: Any) -> Dict[str, Any]:
        if self.config.semantic == "off":
            return self._result("semantic", query, success=False, degraded=True,
                                error="semantic search disabled by configuration")
        index = options.pop("semantic_index", None)
        if index is None:
            from core.intelligence.semantic.code_semantic_index import CodeSemanticIndex

            index = CodeSemanticIndex(_CodeIntelligenceView(self.code_roots))
        out = index.search(query, limit=int(options.get("limit") or 10))
        return self._result("semantic", query, success=bool(out.get("available")), locations=out.get("items") or [], provider=out.get("provider"), degraded=out.get("degraded", False), error=out.get("degradation_reason"))

    def _history(self, query: str, **options: Any) -> Dict[str, Any]:
        from core.context.repository_evidence import RepositoryEvidenceService
        service = RepositoryEvidenceService(self.code_roots)
        symbol = str(options.get("symbol") or query or "")
        out = service.find_history(str(options.get("file_path") or options.get("path") or ""), line=int(options.get("line") or 0), symbol=symbol)
        return self._result("history", query, success=bool(out.get("success")), error=out.get("error"), evidence=out)

    def _lsp(self, query: str, **options: Any) -> Dict[str, Any]:
        adapter = options.pop("lsp_adapter", None) or self.lsp_adapter
        if adapter is None:
            return self._result("lsp", query, success=False, error="LSP adapter is not configured")
        status = adapter.capabilities()
        if not status.get("available"):
            return self._result("lsp", query, success=False, error=status.get("reason", "LSP unavailable"))
        out = adapter.references(query, **options)
        return self._result("lsp", query, success=True, locations=out.get("locations") or [], evidence=out)