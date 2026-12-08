"""Anchor-neighbourhood scoping for crash-driven code location & understanding.

A Crash Agent starts from the symbolicated stack frames, not the whole repo.
Indexing/understanding the entire tree is wasteful and, on huge repos with
submodules, slow. This module bounds the working set to the *neighbourhood* of
the crash anchors: the anchor files themselves plus their K-hop callers/callees
and same-file symbols, capped by a file budget.

The scope is a hint consumed by callers (index build, graph build, evidence
retrieval) to restrict work. It degrades to "all roots" when no anchors are given
or the graph is unavailable, so behaviour is always well-defined.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence


DEFAULT_HOPS = 2
DEFAULT_FILE_BUDGET = 200


def _normalize(symbols: Iterable[str]) -> List[str]:
    seen: List[str] = []
    for item in symbols or []:
        text = str(item or "").strip()
        if text and text not in seen:
            seen.append(text)
    return seen


def anchor_scope(
    code_intelligence: Any,
    crash_symbols: Sequence[str],
    *,
    crash_files: Optional[Sequence[str]] = None,
    hops: int = DEFAULT_HOPS,
    file_budget: int = DEFAULT_FILE_BUDGET,
) -> Dict[str, Any]:
    """Compute a bounded neighbourhood scope around the crash anchors.

    Args:
        code_intelligence: CodeIntelligence facade (may be ``None``).
        crash_symbols: Resolved stack function names (the anchors).
        crash_files: Resolved stack file paths, when available.
        hops: Neighbourhood radius in call-graph hops.
        file_budget: Hard cap on the number of files in scope.

    Returns:
        ``{anchors, files, symbols, hops, truncated, degraded, reason}``.
        ``degraded`` with a ``reason`` means "use all roots" (no anchors or no
        graph); callers must treat an empty ``files`` list as unrestricted.
    """
    symbols = _normalize(crash_symbols)
    files: List[str] = [str(Path(item).expanduser().resolve()) for item in (crash_files or []) if str(item).strip()]
    base = {
        "anchors": symbols,
        "files": files,
        "symbols": symbols,
        "hops": max(0, int(hops)),
        "truncated": False,
        "degraded": False,
        "reason": "",
    }
    if code_intelligence is None or (not symbols and not files):
        return {**base, "degraded": True, "reason": "no anchors or code intelligence unavailable"}

    reached_files: List[str] = list(files)
    reached_symbols: List[str] = list(symbols)
    seen_files = set(reached_files)
    seen_symbols = set(reached_symbols)
    frontier = list(symbols)
    graph = None
    try:
        graph = code_intelligence.graph()
        graph.build()
    except Exception as exc:  # noqa: BLE001 - graph unavailable -> degrade to anchors only
        return {**base, "degraded": True, "reason": f"call graph unavailable: {exc}"}

    truncated = False
    for _ in range(max(0, int(hops))):
        next_frontier: List[str] = []
        for symbol in frontier:
            try:
                neighbours = graph.neighbors(symbol, direction="both").get("neighbors", [])
            except Exception:  # noqa: BLE001
                neighbours = []
            for row in neighbours:
                name = str(row.get("symbol") or "").strip()
                if not name or name in seen_symbols:
                    continue
                seen_symbols.add(name)
                reached_symbols.append(name)
                next_frontier.append(name)
                node_file = _node_file(graph, name)
                if node_file and node_file not in seen_files:
                    seen_files.add(node_file)
                    reached_files.append(node_file)
                    if len(reached_files) >= file_budget:
                        truncated = True
                        break
            if truncated:
                break
        frontier = next_frontier
        if truncated or not frontier:
            break

    if len(reached_files) > file_budget:
        reached_files = reached_files[:file_budget]
        truncated = True
    return {
        "anchors": symbols,
        "files": reached_files,
        "symbols": reached_symbols,
        "hops": max(0, int(hops)),
        "truncated": truncated,
        "degraded": False,
        "reason": "",
    }


def _node_file(graph: Any, symbol: str) -> str:
    """Best-effort file lookup for a graph node."""
    try:
        nodes = getattr(graph, "_nodes", {})
        node = nodes.get(symbol) if isinstance(nodes, dict) else None
        if isinstance(node, dict):
            return str(node.get("file") or "")
    except Exception:  # noqa: BLE001
        pass
    return ""