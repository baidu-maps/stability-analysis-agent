"""Fuse several retrieval channels into one crash-aware candidate ranking.

Each channel keeps its own strength: ripgrep for text, ctags/tree-sitter for
symbols, embeddings for intent, and the code graph for call relations.  The
fused result is deduplicated by ``file:line`` and ranked with reciprocal rank
fusion, then boosted by crash context so stack-adjacent code wins.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

from core.intelligence.scope.source_paths import local_source_path

_RRF_K = 60
_CHANNEL_WEIGHTS = {"keyword": 1.0, "symbol": 1.2, "semantic": 1.0, "call": 1.3}


class HybridRetriever:
    """Run all channels and return one ranked, deduplicated candidate list."""

    def __init__(self, code_intelligence: Any) -> None:
        self.code_intelligence = code_intelligence

    def _default_channels(self) -> Tuple[str, ...]:
        """Omit semantic/call when CodeIntelConfig turns those backends off."""
        config = getattr(self.code_intelligence, "config", None)
        channels: List[str] = ["keyword", "symbol"]
        if config is None or str(getattr(config, "semantic", "on")) != "off":
            channels.append("semantic")
        if config is None or str(getattr(config, "call_edge", "auto")) != "off":
            channels.append("call")
        return tuple(channels)

    def retrieve(
        self,
        query: str,
        *,
        limit: int = 20,
        prefer_files: Optional[Iterable[str]] = None,
        prefer_symbols: Optional[Iterable[str]] = None,
        variables: Optional[Iterable[str]] = None,
        channels: Optional[Iterable[str]] = None,
        call_edge_provider: Optional[Any] = None,
        runtime_trace_provider: Optional[Any] = None,
    ) -> Dict[str, Any]:
        """Return fused candidates with the channels that produced them."""
        wanted = set(self._default_channels())
        if channels is not None:
            wanted.intersection_update(str(item).lower() for item in channels)
        # Preserve stack order for bounded symbol lookup; relative hints are
        # relative to the code roots, not necessarily the process cwd.
        preferred = list(dict.fromkeys(
            path for item in (prefer_files or []) if item
            and (path := local_source_path(str(item), self.code_intelligence.code_roots))
        ))
        prefer_file_set = set(preferred)
        prefer_symbol_set = {str(item) for item in (prefer_symbols or [])}
        ranked: Dict[str, Dict[str, Any]] = {}
        used: List[str] = []
        if "keyword" in wanted:
            used.append("keyword")
            self._merge(ranked, self._keyword(query), "keyword")
        if "symbol" in wanted:
            used.append("symbol")
            self._merge(ranked, self._symbol(query, preferred), "symbol")
        if "semantic" in wanted:
            used.append("semantic")
            self._merge(ranked, self._semantic(query), "semantic")
        if "call" in wanted:
            used.append("call")
            self._merge(ranked, self._call(
                query,
                prefer_symbols=prefer_symbol_set,
                variables=variables,
                call_edge_provider=call_edge_provider,
                runtime_trace_provider=runtime_trace_provider,
            ), "call")
        self._score(ranked, prefer_file_set, prefer_symbol_set)
        items = sorted(ranked.values(), key=lambda row: (-row["score"], row["file"], row["line"]))[: max(1, int(limit))]
        return {"query": query, "channels": used, "items": items, "total": len(items)}

    def _keyword(self, query: str) -> List[Dict[str, Any]]:
        out = self.code_intelligence.search_code(query, mode="grep")
        rows = []
        for match in out.get("matches") or []:
            rows.append({"file": str(match.get("file") or ""), "line": int(match.get("line") or 0), "symbol": "", "snippet": str(match.get("line_text") or "")})
        return rows

    def _symbol(self, query: str, preferred: List[str]) -> List[Dict[str, Any]]:
        options = {"anchor_files": preferred} if preferred else {}
        out = self.code_intelligence.search_code(query, mode="find_symbol", **options)
        rows = []
        for item in out.get("definitions") or []:
            rows.append({"file": str(item.get("file") or ""), "line": int(item.get("line") or 0), "symbol": str(item.get("name") or query), "snippet": str(item.get("line_text") or "")})
        return rows

    def _semantic(self, query: str) -> List[Dict[str, Any]]:
        out = self.code_intelligence.search("semantic", query)
        rows = []
        for item in out.get("locations") or []:
            rows.append({
                "file": str(item.get("file") or ""),
                "line": int(item.get("line_start") or item.get("line") or 0),
                "symbol": str(item.get("symbol") or ""),
                "snippet": str(item.get("content") or item.get("content_fingerprint") or "")[:400],
            })
        return rows

    def _call(
        self,
        query: str,
        *,
        prefer_symbols: Iterable[str],
        variables: Optional[Iterable[str]],
        call_edge_provider: Optional[Any] = None,
        runtime_trace_provider: Optional[Any] = None,
    ) -> List[Dict[str, Any]]:
        graph = self.code_intelligence.graph()
        graph.build(
            call_edge_provider=call_edge_provider,
            runtime_trace_provider=runtime_trace_provider,
        )
        rows: List[Dict[str, Any]] = []
        symbols = list(prefer_symbols) or [query]
        for symbol in symbols:
            for row in graph.ancestors(symbol, max_depth=2)["chains"]:
                node = graph._nodes.get(str(row.get("symbol")), {})
                rows.append({"file": str(node.get("file") or ""), "line": int(node.get("line") or 0), "symbol": str(row.get("symbol") or ""), "snippet": ""})
        for variable in variables or []:
            flow = graph.resource_flow(variable)
            for usage in flow.get("usages") or []:
                rows.append({"file": str(usage.get("file") or ""), "line": 0, "symbol": str(usage.get("function") or ""), "snippet": str(usage.get("relation") or "")})
        return rows

    def _merge(self, ranked: Dict[str, Dict[str, Any]], rows: List[Dict[str, Any]], channel: str) -> None:
        for position, row in enumerate(rows, start=1):
            key = f"{row.get('file', '')}:{row.get('line', 0)}"
            entry = ranked.setdefault(key, {
                "file": row.get("file", ""),
                "line": int(row.get("line") or 0),
                "symbol": row.get("symbol", ""),
                "snippet": row.get("snippet", ""),
                "channels": [],
                "ranks": {},
                "score": 0.0,
                "reasons": [],
            })
            if channel not in entry["channels"]:
                entry["channels"].append(channel)
            entry["ranks"][channel] = position
            if row.get("symbol") and not entry["symbol"]:
                entry["symbol"] = str(row["symbol"])
            if row.get("snippet") and not entry["snippet"]:
                entry["snippet"] = str(row["snippet"])

    def _score(self, ranked: Dict[str, Dict[str, Any]], prefer_files: Iterable[str], prefer_symbols: Iterable[str]) -> None:
        for entry in ranked.values():
            score = 0.0
            for channel, position in entry["ranks"].items():
                score += _CHANNEL_WEIGHTS.get(channel, 1.0) * (1.0 / (_RRF_K + position))
                entry["reasons"].append(f"{channel}_rank_{position}")
            if entry["file"] and entry["file"] in prefer_files:
                score += 0.05
                entry["reasons"].append("stack_file_match")
            if entry["symbol"] and entry["symbol"] in prefer_symbols:
                score += 0.05
                entry["reasons"].append("crash_symbol_match")
            if len(entry["channels"]) > 1:
                score += 0.02 * (len(entry["channels"]) - 1)
                entry["reasons"].append("multi_channel_match")
            entry["score"] = round(score, 6)