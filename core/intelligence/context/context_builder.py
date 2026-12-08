"""Build a bounded, provenance-preserving code context package."""
from __future__ import annotations

import json
from dataclasses import asdict, dataclass, field
from typing import Any, Dict, Iterable, List, Optional


@dataclass(frozen=True)
class ContextItem:
    priority: int
    source: str
    content: str
    dedupe_key: str = ""
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ContextPackage:
    symbol: str
    items: List[ContextItem] = field(default_factory=list)
    omitted_priorities: List[int] = field(default_factory=list)
    budget_chars: int = 0
    used_chars: int = 0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "schema_version": 1,
            "symbol": self.symbol,
            "items": [item.to_dict() for item in self.items],
            "omitted_priorities": list(self.omitted_priorities),
            "budget_chars": self.budget_chars,
            "used_chars": self.used_chars,
        }


class ContextBuilder:
    """Collect seven evidence priorities and trim from lowest priority upward."""

    def __init__(self, code_intelligence: Any, *, max_chars: int = 24000, **options: Any) -> None:
        self.code_intelligence = code_intelligence
        self.max_chars = max(1000, int(options.get("budget_chars") or max_chars))

    def build(self, symbol: str, **options: Any) -> ContextPackage:
        groups = self._collect(symbol, **options)
        items: List[ContextItem] = []
        seen = set()
        used = 0
        omitted = []
        for priority in range(1, 8):
            group = groups.get(priority, [])
            if not group:
                continue
            kept = []
            for item in group:
                key = item.dedupe_key or f"{item.source}:{item.content}"
                if key in seen:
                    continue
                cost = len(item.content)
                if used + cost > self.max_chars and items:
                    omitted.append(priority)
                    break
                seen.add(key)
                kept.append(item)
                used += cost
            items.extend(kept)
        return ContextPackage(symbol=symbol, items=items, omitted_priorities=sorted(set(omitted)), budget_chars=self.max_chars, used_chars=used)

    def _collect(self, symbol: str, **options: Any) -> Dict[int, List[ContextItem]]:
        ci = self.code_intelligence
        locations = ci.locate_symbol(symbol)
        target = [ContextItem(1, "symbol-locator", json.dumps([x.to_dict() for x in locations]), symbol)]
        declaration = [ContextItem(2, "symbol-locator", item.path, f"decl:{item.path}") for item in locations]
        hybrid = self._hybrid(symbol, **options)
        callees = [ContextItem(3, "hybrid-retrieval", json.dumps(row), f"callee:{row.get('file')}:{row.get('line')}") for row in hybrid[:3]]
        callers = [ContextItem(4, "hybrid-retrieval", json.dumps(row), f"caller:{row.get('file')}:{row.get('line')}") for row in hybrid[3:8]]
        callers.extend(ContextItem(4, "caller-locator", json.dumps(x.to_dict()), f"caller:{x}") for x in ci.find_callers(symbol))
        variables = [ContextItem(5, "variable-usage", json.dumps(x.to_dict()), f"var:{x}") for x in ci.find_variable_usages(list(options.get("variables", [])), symbol)] if options.get("variables") else []
        types = [ContextItem(6, "repository-evidence", str(x), f"type:{x}") for x in options.get("types", [])]
        types.extend(ContextItem(6, "project-knowledge", json.dumps(row, default=str), f"knowledge:{row.get('kind')}:{row.get('subject')}")
                      for row in self._knowledge(symbol))
        history = []
        if options.get("file_path"):
            result = ci.find_history(str(options["file_path"]), symbol=symbol)
            if result.get("success"):
                history = [ContextItem(7, "git-history", json.dumps(result), f"history:{options['file_path']}")]
        return {1: target, 2: declaration, 3: callees, 4: callers, 5: variables, 6: types, 7: history}

    def _knowledge(self, symbol: str) -> List[Dict[str, Any]]:
        """Read derived and curated knowledge rows, keeping their evidence level."""
        try:
            out = self.code_intelligence.knowledge().query(symbol)
        except Exception:
            return []
        rows = []
        for item in out.get("derived", {}).get("facts") or []:
            rows.append({**item, "origin": "derived"})
        for item in out.get("curated") or []:
            rows.append({**item, "origin": "curated"})
        return rows

    def _hybrid(self, symbol: str, **options: Any) -> List[Dict[str, Any]]:
        """Use fused retrieval candidates when hybrid retrieval is enabled."""
        if not options.get("use_hybrid", True):
            return []
        prefer_files = options.get("prefer_files") or ([options["file_path"]] if options.get("file_path") else [])
        try:
            out = self.code_intelligence.retrieve(
                symbol,
                limit=int(options.get("hybrid_limit") or 8),
                prefer_files=prefer_files,
                prefer_symbols=[symbol],
                variables=options.get("variables") or [],
            )
        except Exception:
            return []
        return [row for row in out.get("items") or [] if row.get("file")]