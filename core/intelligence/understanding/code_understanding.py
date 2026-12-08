"""Expose syntax, semantic, flow, call graph and dependency understanding."""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional


class CodeUnderstanding:
    """Analyze source code using available local intelligence services."""

    def __init__(self, code_intelligence: Any, *, cfg_adapter: Optional[Any] = None, dfg_adapter: Optional[Any] = None, lsp_adapter: Optional[Any] = None) -> None:
        self.code_intelligence = code_intelligence
        self.cfg_adapter = cfg_adapter
        self.dfg_adapter = dfg_adapter
        self.lsp_adapter = lsp_adapter

    def analyze(self, symbol: str, **options: Any) -> Dict[str, Any]:
        """Return a structured understanding report for one symbol."""
        return {
            "symbol": symbol,
            "syntax": self.syntax(symbol, **options),
            "semantic": self.semantic(symbol, **options),
            "control_flow": self.control_flow(symbol, **options),
            "data_flow": self.data_flow(symbol, **options),
            "call_graph": self.call_graph(symbol, **options),
            "dependencies": self.dependencies(symbol, **options),
        }

    def syntax(self, symbol: str, **options: Any) -> Dict[str, Any]:
        locations = self.code_intelligence.locate_symbol(symbol)
        bodies = []
        for location in locations:
            try:
                with open(location.path, encoding="utf-8", errors="ignore") as source_file:
                    lines = source_file.read().splitlines()
                body = self.code_intelligence.extract_function_body(lines, max(0, location.line_start - 1), symbol)
                if body:
                    bodies.append({"file": location.path, "line": location.line_start, "body": body})
            except OSError:
                continue
        return {"available": bool(bodies), "provider": "tree-sitter/brace-parser", "functions": bodies}

    def semantic(self, symbol: str, **options: Any) -> Dict[str, Any]:
        adapter = options.pop("lsp_adapter", None) or self.lsp_adapter
        if adapter is None:
            return {"available": False, "provider": "lsp", "reason": "LSP adapter is not configured"}
        status = adapter.capabilities()
        if not status.get("available"):
            return {"available": False, "provider": "lsp", "reason": status.get("reason", "LSP unavailable")}
        return {"available": True, "provider": "lsp", "result": adapter.type_info(symbol, **options)}

    def control_flow(self, symbol: str, **options: Any) -> Dict[str, Any]:
        if self.cfg_adapter is None:
            return {"available": False, "provider": "cfg", "reason": "CFG adapter is not configured"}
        return {"available": True, "provider": "cfg", "result": self.cfg_adapter.analyze(symbol, **options)}

    def data_flow(self, symbol: str, **options: Any) -> Dict[str, Any]:
        variables = list(options.get("variables") or [])
        usages = self.code_intelligence.find_variable_usages(variables, symbol) if variables else []
        result = {"available": bool(usages), "provider": "variable-usage", "usages": [item.to_dict() for item in usages]}
        if self.dfg_adapter is not None:
            result["extended"] = self.dfg_adapter.analyze(symbol, **options)
        return result

    def call_graph(self, symbol: str, **options: Any) -> Dict[str, Any]:
        callers = self.code_intelligence.find_callers_with_context(symbol, with_snippet=False)
        return {"available": True, "provider": "caller-locator", "callers": [item.to_dict() for item in callers]}

    def dependencies(self, symbol: str, **options: Any) -> Dict[str, Any]:
        from core.context.crash_repo_map import CrashRepoMap
        snapshot = CrashRepoMap(self.code_intelligence.code_roots).build()
        edges = [edge for edge in snapshot.edges if symbol in edge.get("source", "") or symbol in edge.get("target", "")]
        return {"available": True, "provider": "crash-repo-map", "edges": edges}