"""Code knowledge graph over syntax structure and repository references.

Edges carry a ``source`` so AST-derived relations can be trusted more than text
matches.  Inheritance and member edges come from the syntax index; call edges
reuse the existing caller locator and crash repo map instead of a third index.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple
from pathlib import Path

_UPSTREAM = frozenset({"calls", "references", "reads", "writes", "releases", "uses"})
_DOWNSTREAM = frozenset({"called_by", "referenced_by", "read_by", "written_by", "released_by", "used_by"})


class CodeGraph:
    """Query code relations as a directed graph."""

    def __init__(self, code_intelligence: Any) -> None:
        self.code_intelligence = code_intelligence
        self._nodes: Dict[str, Dict[str, Any]] = {}
        self._edges: List[Dict[str, Any]] = []

    def build(
        self,
        *,
        call_edge_provider: Optional[Any] = None,
        runtime_trace_provider: Optional[Any] = None,
        changed_files: Optional[Iterable[str]] = None,
        call_edge: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Populate nodes and edges; ``changed_files`` limits call-edge recomputation.

        ``call_edge`` (clang|rg|both|off|auto) selects the call-edge backend; when
        ``None`` it falls back to the config value, then ``auto``.
        """
        from core.intelligence.syntax.syntax_index import get_syntax_index_for_roots
        from core.context.crash_repo_map import CrashRepoMap

        if call_edge is None:
            call_edge = getattr(self, "_call_edge_mode", None) or "auto"
        incremental = changed_files is not None
        previous_calls = [edge for edge in self._edges if edge["relation"] == "calls"] if incremental else []
        changed_set = {str(Path(item).expanduser().resolve()) for item in (changed_files or [])}
        # Fall back to an auto-wired provider (e.g. Clang AST) when none is passed.
        if call_edge_provider is None:
            call_edge_provider = getattr(self, "_clang_call_edge_provider", None)

        syntax = get_syntax_index_for_roots(self.code_intelligence.code_roots)
        syntax.update()
        self._nodes = {}
        self._edges = []
        class_bases: Dict[str, List[str]] = {}
        for path, parsed in getattr(syntax, "_cache", {}).items():
            for item in parsed.get("items", []):
                name = str(item.get("name") or "")
                kind = str(item.get("kind") or "")
                if not name:
                    continue
                node = self._node(name)
                node["kind"] = kind
                node["file"] = path
                node["line"] = int(item.get("line") or 0)
                if item.get("members"):
                    node["members"] = [str(value) for value in item["members"]]
                if item.get("owner"):
                    node["owner"] = str(item["owner"])
                bases = item.get("bases")
                if bases:
                    class_bases[name] = [str(base) for base in bases]
        for name, bases in class_bases.items():
            for base in bases:
                self._edge(name, "extends", base, "ast")
        for name, node in list(self._nodes.items()):
            for member in node.get("members", []):
                self._edge(name, "owns", str(member), "ast")
            owner = str(node.get("owner") or "")
            if owner:
                self._edge(owner, "method_of", name, "ast")
        snapshot = CrashRepoMap(self.code_intelligence.code_roots).build()
        for row in snapshot.edges:
            source = str(row.get("source") or "")
            target = str(row.get("target") or "")
            if source and target:
                self._edge(source, "references", target, "text")
        self._add_call_edges(
            provider=call_edge_provider,
            changed_files=changed_set if incremental else None,
            previous_calls=previous_calls,
            call_edge=call_edge,
        )
        coverage = self._merge_runtime_trace(runtime_trace_provider)
        return {
            "nodes": len(self._nodes),
            "edges": len(self._edges),
            "incremental": incremental,
            "recomputed_files": len(changed_set) if incremental else 0,
            "runtime_coverage": coverage,
        }

    def _merge_runtime_trace(self, provider: Optional[Any]) -> Dict[str, Any]:
        """Confirm static edges from a runtime trace and add runtime-only ones.

        Runtime evidence never removes static edges; it only annotates them, so
        the graph keeps both possible and observed calls.
        """
        if provider is None:
            return {"available": False, "reason": "runtime trace provider is not configured"}
        try:
            status = provider.capabilities()
        except Exception as exc:
            return {"available": False, "reason": str(exc)}
        if not status.get("available"):
            return {"available": False, "reason": status.get("reason", "runtime trace unavailable")}
        try:
            bundle = provider.trace()
        except Exception as exc:
            return {"available": False, "reason": str(exc)}
        rows = list(getattr(bundle, "rows", []) or [])
        confirmed = 0
        runtime_only = 0
        threads = set()
        for row in rows:
            caller = str(getattr(row, "caller", "") or "")
            function = str(getattr(row, "function", "") or "")
            if not function:
                continue
            threads.add(str(getattr(row, "thread", "") or ""))
            if caller:
                edge = self._find_edge(caller, "calls", function)
                if edge is not None:
                    edge["runtime_confirmed"] = True
                    confirmed += 1
                else:
                    self._edge(caller, "calls", function, "runtime-trace")
                    runtime_only += 1
            node = self._node(function)
            node["runtime_observed"] = True
        return {
            "available": True,
            "source": str(getattr(bundle, "source", "") or ""),
            "scenario": str(getattr(bundle, "scenario", "") or ""),
            "coverage_scope": str(getattr(bundle, "coverage_scope", "") or "executed-only"),
            "confirmed_edges": confirmed,
            "runtime_only_edges": runtime_only,
            "threads": sorted(name for name in threads if name),
        }

    def _find_edge(self, source: str, relation: str, target: str) -> Optional[Dict[str, Any]]:
        for edge in self._edges:
            if edge["source"] == source and edge["relation"] == relation and edge["target"] == target:
                return edge
        return None

    def _add_call_edges(
        self,
        *,
        max_functions: int = 200,
        provider: Optional[Any] = None,
        changed_files: Optional[Iterable[str]] = None,
        previous_calls: Optional[List[Dict[str, Any]]] = None,
        call_edge: str = "auto",
    ) -> None:
        """Merge call edges from an optional provider, then the local fallbacks.

        A provider returns ``{"caller", "callee", "origin", "confidence"}`` rows;
        higher-trust origins win when the same caller/callee pair repeats.  With
        ``changed_files`` only functions in those files are recomputed and the
        previous call edges are carried over.

        ``call_edge`` selects the backend and avoids redundant work:
        ``clang`` uses only the AST provider (skips the rg text scan when the
        provider yields rows), ``rg`` uses only the local text scan, ``both``
        merges them, ``off`` adds no call edges, and ``auto`` (default) prefers
        clang when it produced rows and otherwise falls back to rg.
        """
        mode = str(call_edge or "auto").strip().lower()
        if mode not in {"auto", "clang", "rg", "both", "off"}:
            mode = "auto"
        if mode == "off":
            return
        merged: Dict[Tuple[str, str], Dict[str, Any]] = {}
        for edge in previous_calls or []:
            merged[(str(edge.get("source") or ""), str(edge.get("target") or ""))] = {
                "origin": str(edge.get("source_origin") or "caller-locator"),
                "confidence": 0.5,
            }
        provider_rows: List[Dict[str, Any]] = []
        if provider is not None and mode in {"auto", "clang", "both"}:
            try:
                provider_rows = list(provider.call_edges(self.code_intelligence.code_roots) or [])
            except Exception:
                provider_rows = []
            for row in provider_rows:
                caller = str((row or {}).get("caller") or "")
                callee = str((row or {}).get("callee") or "")
                if not caller or not callee or caller == callee:
                    continue
                origin = str((row or {}).get("origin") or "provider")
                confidence = float((row or {}).get("confidence") or 0.5)
                merged[(caller, callee)] = {"origin": origin, "confidence": confidence}
        # Decide whether to run the (expensive) rg text scan.
        if mode == "clang":
            run_local = False
        elif mode == "rg":
            run_local = True
        elif mode == "both":
            run_local = True
        else:  # auto: skip rg when clang already produced edges
            run_local = not provider_rows
        if run_local:
            for caller, callee in self._local_call_pairs(max_functions=max_functions, changed_files=changed_files):
                merged.setdefault((caller, callee), {"origin": "caller-locator", "confidence": 0.5})
        for (caller, callee), meta in merged.items():
            if not caller or not callee or caller == callee:
                continue
            self._edge(caller, "calls", callee, meta["origin"])

    def _local_call_pairs(
        self,
        *,
        max_functions: int = 200,
        changed_files: Optional[Iterable[str]] = None,
    ) -> List[Tuple[str, str]]:
        """Collect caller/callee pairs, optionally only for changed files."""
        pairs: List[Tuple[str, str]] = []
        functions = [name for name, node in self._nodes.items() if "function" in str(node.get("kind", ""))]
        if changed_files is not None:
            functions = [name for name in functions if str(self._nodes[name].get("file") or "") in changed_files]
        for name in functions[: max(1, int(max_functions))]:
            callers = set()
            try:
                for relation in self.code_intelligence.find_callers(name):
                    caller = str(getattr(relation, "caller", "") or "")
                    if caller and caller != name:
                        callers.add(caller)
            except Exception:
                pass
            for caller in self._enclosing_functions(name):
                if caller != name:
                    callers.add(caller)
            for caller in callers:
                pairs.append((caller, name))
        return pairs

    def _enclosing_functions(self, symbol: str) -> List[str]:
        """Map text references of one symbol back to their enclosing function."""
        from core.intelligence.syntax.syntax_index import get_syntax_index_for_roots

        syntax = get_syntax_index_for_roots(self.code_intelligence.code_roots)
        simple = symbol.rsplit("::", 1)[-1]
        try:
            out = self.code_intelligence.search_code(simple, mode="find_references")
        except Exception:
            return []
        spans: Dict[str, List[Tuple[int, int, str]]] = {}
        for path, parsed in getattr(syntax, "_cache", {}).items():
            rows = []
            for item in parsed.get("items", []):
                if "function" in str(item.get("kind", "")):
                    rows.append((int(item.get("line") or 0), 0, str(item.get("name") or "")))
            spans[path] = sorted(rows)
        found: List[str] = []
        for match in out.get("matches") or []:
            path = str(match.get("file") or "")
            line = int(match.get("line") or 0)
            candidates = [name for start, _, name in spans.get(path, []) if start <= line]
            if candidates:
                found.append(candidates[-1])
        return found

    def _node(self, name: str) -> Dict[str, Any]:
        return self._nodes.setdefault(name, {"name": name, "kind": "", "file": "", "line": 0})

    def _edge(self, source: str, relation: str, target: str, origin: str) -> None:
        self._node(source)
        self._node(target)
        self._edges.append({"source": source, "relation": relation, "target": target, "source_origin": origin})

    def neighbors(self, symbol: str, *, direction: str = "both") -> Dict[str, Any]:
        """Return direct neighbors; direction is upstream, downstream or both."""
        wanted = _UPSTREAM if direction == "upstream" else _DOWNSTREAM if direction == "downstream" else _UPSTREAM | _DOWNSTREAM
        rows = []
        for edge in self._edges:
            relation = edge["relation"]
            if relation == "extends":
                if direction in {"upstream", "both"} and edge["source"] == symbol:
                    rows.append({"symbol": edge["target"], "relation": relation, "origin": edge["source_origin"]})
                if direction in {"downstream", "both"} and edge["target"] == symbol:
                    rows.append({"symbol": edge["source"], "relation": relation, "origin": edge["source_origin"]})
                continue
            if relation in {"owns", "method_of"}:
                if direction in {"downstream", "both"} and edge["source"] == symbol:
                    rows.append({"symbol": edge["target"], "relation": relation, "origin": edge["source_origin"]})
                if direction in {"upstream", "both"} and edge["target"] == symbol:
                    rows.append({"symbol": edge["source"], "relation": relation, "origin": edge["source_origin"]})
                continue
            if relation not in wanted:
                continue
            if edge["target"] == symbol:
                rows.append({"symbol": edge["source"], "relation": relation, "origin": edge["source_origin"]})
            elif edge["source"] == symbol:
                rows.append({"symbol": edge["target"], "relation": relation, "origin": edge["source_origin"]})
        return {"symbol": symbol, "direction": direction, "neighbors": rows}

    def ancestors(self, symbol: str, *, max_depth: int = 3) -> Dict[str, Any]:
        """Walk upstream edges breadth-first and report the reached symbols."""
        seen = {symbol}
        frontier = [symbol]
        chains: List[Dict[str, Any]] = []
        for depth in range(1, max(1, int(max_depth)) + 1):
            next_frontier = []
            for current in frontier:
                for row in self.neighbors(current, direction="upstream")["neighbors"]:
                    name = str(row["symbol"])
                    chains.append({"symbol": name, "depth": depth, "relation": row["relation"], "origin": row["origin"]})
                    if name not in seen:
                        seen.add(name)
                        next_frontier.append(name)
            frontier = next_frontier
            if not frontier:
                break
        return {"symbol": symbol, "chains": chains}

    def resource_flow(self, variable: str, *, crash_function: str = "") -> Dict[str, Any]:
        """Trace which functions read, write or release one variable."""
        try:
            usages = self.code_intelligence.find_variable_usages([variable], crash_function)
        except Exception:
            usages = []
        rows = [item.to_dict() for item in usages]
        for row in rows:
            relation = str(row.get("relation") or "uses")
            function = str(row.get("function") or "")
            if function:
                self._edge(function, relation, variable, "variable-usage")
        stages = [row for row in rows if str(row.get("relation") or "") in {"write", "release", "free", "read"}]
        return {"variable": variable, "usages": rows, "stages": stages, "available": bool(rows)}