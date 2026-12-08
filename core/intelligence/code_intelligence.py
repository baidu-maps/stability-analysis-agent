#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一代码智能门面，复用现有代码索引和定位实现。"""

from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from core.intelligence.models import (
    CallRelation,
    CodeLocation,
    CodeSearchResult,
    RepositoryInfo,
    SourceContext,
    VariableUsage,
)


class CodeIntelligence:
    """面向 Agent 的代码搜索、定位、上下文和关系分析服务。"""

    def __init__(self, code_roots: Iterable[str], *, locator: Optional[Any] = None, config: Optional[Any] = None) -> None:
        """创建一个绑定代码根目录的代码智能服务。

        ``config`` 可为 ``CodeIntelConfig`` / dict / ``None``，用于选择各能力的
        权威后端并关闭重复工具（见 ``core.intelligence.config``）。
        """
        from core.intelligence.config import adaptive_config
        from core.intelligence.search.search_matrix import default_anchor_local

        self.code_roots = [str(Path(root).expanduser().resolve()) for root in code_roots if str(root).strip()]
        self.locator = locator
        # Large repos default semantic=off (lexical fallback) to protect latency;
        # explicit config values are respected verbatim.
        self.config = adaptive_config(self.code_roots, config)
        self._prefer_anchor_local = default_anchor_local(config, self.config)

    def _locator(self) -> Any:
        """延迟创建现有代码定位服务。"""
        if self.locator is None:
            from core.services.code_locator import CodeLocatorService, LocatorConfig

            self.locator = CodeLocatorService(LocatorConfig(use_ctags_index=self.config.symbol_backend == "ctags"))
        return self.locator

    def locate_source(self, resolved_file: str) -> Optional[CodeLocation]:
        """根据符号化文件名定位源码文件。"""
        if self.config.symbol_backend == "rg" and self.config.file_backend == "walk":
            from core.intelligence.scope.source_paths import local_source_path
            path = local_source_path(resolved_file, self.code_roots)
        else:
            path = self._locator().find_source_file(resolved_file, self.code_roots)
        if not path:
            return None
        # 记录为崩溃锚点文件，供后续轮 fast 档「锚点局部向上搜索」使用。
        anchor = str(Path(path).resolve())
        anchors = getattr(self, "_crash_anchor_files", None)
        if not isinstance(anchors, list):
            anchors = []
            self._crash_anchor_files = anchors
        if anchor not in anchors:
            anchors.append(anchor)
        return CodeLocation(path=str(path), confidence=0.8, source="code_locator")

    def locate_symbol(self, symbol: str, *, anchor_files: Optional[Iterable[str]] = None,
                      prefer_anchor_local: Optional[bool] = None) -> List[CodeLocation]:
        """定位符号；fast 默认只查锚点邻域，无锚点或降级时返回空列表。

        ``prefer_anchor_local=False`` 显式允许全库定位。需要区分局部未命中、
        无锚点、预算耗尽和后端失败时，使用 ``search("symbol", ...)``。
        """
        local = self._prefer_anchor_local if prefer_anchor_local is None else prefer_anchor_local
        if local:
            options = {"anchor_files": anchor_files} if anchor_files is not None else {}
            out = self.search_code(symbol, mode="find_symbol", prefer_anchor_local=True,
                                   max_matches=5, **options)
            return self._locations_from_result(out.get("definitions"), symbol=symbol,
                                               confidence=0.85, source="anchor_local_search")
        result = self._locator().find_function_definition_for_symbol(symbol, self.code_roots)
        return self._locations_from_result(result, symbol=symbol)

    def find_callers(self, symbol: str) -> List[CallRelation]:
        """查找符号调用者，并标注结果来源。"""
        return self.find_callers_with_context(symbol, with_snippet=False)

    def find_callers_with_context(
        self,
        symbol: str,
        *,
        with_snippet: bool = True,
        stack_priority_files: Optional[List[str]] = None,
        max_search_files: Optional[int] = None,
    ) -> List[CallRelation]:
        """查找调用者；``with_snippet`` 时保留函数体片段与文件路径。"""
        result = self._locator().find_callers(
            symbol,
            self.code_roots,
            stack_priority_files=stack_priority_files,
            max_search_files=max_search_files,
        )
        relations: List[CallRelation] = []
        for item in result or []:
            if isinstance(item, dict):
                caller = str(item.get("name") or item.get("caller") or "")
                file_path = str(item.get("file") or "")
                snippet = list(item.get("snippet") or []) if with_snippet else []
            else:
                caller = str(getattr(item, "name", "") or getattr(item, "caller", ""))
                file_path = str(getattr(item, "file", "") or "")
                raw_snippet = getattr(item, "snippet", None) or []
                snippet = [str(line) for line in raw_snippet] if with_snippet else []
            if caller:
                relations.append(
                    CallRelation(
                        caller=caller,
                        callee=symbol,
                        relation="caller",
                        confidence=0.7,
                        evidence=file_path,
                        file=file_path,
                        snippet=snippet,
                    )
                )
        return relations

    def find_variable_usages(
        self,
        shared_vars: List[str],
        crash_function_name: str,
        *,
        stack_priority_files: Optional[List[str]] = None,
        crash_local_files: Optional[List[str]] = None,
        owner_class: Optional[str] = None,
        owner_member_fields: Optional[List[str]] = None,
        owner_definition_files: Optional[List[str]] = None,
    ) -> List[VariableUsage]:
        """查找以读 / 写 / 释放等方式使用共享变量的函数。"""
        result = self._locator().find_variable_usages(
            list(shared_vars or []),
            crash_function_name,
            self.code_roots,
            stack_priority_files=stack_priority_files,
            crash_local_files=crash_local_files,
            owner_class=owner_class,
            owner_member_fields=owner_member_fields,
            owner_definition_files=owner_definition_files,
        )
        usages: List[VariableUsage] = []
        for item in result or []:
            if isinstance(item, dict):
                variable = str(item.get("variable") or "")
                relation = str(item.get("relation") or "")
                function = str(item.get("name") or item.get("function") or "")
                file_path = str(item.get("file") or "")
                snippet = [str(line) for line in (item.get("snippet") or [])]
            else:
                variable = str(getattr(item, "variable", "") or "")
                relation = str(getattr(item, "relation", "") or "")
                function = str(getattr(item, "name", "") or getattr(item, "function", "") or "")
                file_path = str(getattr(item, "file", "") or "")
                snippet = [str(line) for line in (getattr(item, "snippet", None) or [])]
            if variable and function:
                usages.append(
                    VariableUsage(
                        variable=variable,
                        relation=relation or "unknown",
                        function=function,
                        file=file_path,
                        snippet=snippet,
                    )
                )
        return usages

    def extract_function_body(
        self,
        lines: List[str],
        target_line_index: int,
        target_function_name: Optional[str] = None,
    ) -> Optional[str]:
        """从源码行列表中提取完整函数体。"""
        return self._locator().extract_function_body(
            lines, target_line_index, target_function_name,
        )

    def capabilities(self) -> Any:
        """Report engine contract versions so upper agents can negotiate."""
        from core.intelligence.knowledge.project_knowledge import capabilities as knowledge_capabilities

        return {
            "code_intelligence": "v1",
            "knowledge": knowledge_capabilities(),
            "providers": {
                "clang": self.clang().capabilities(),
                "lsp": self.lsp().capabilities(),
                "runtime_trace": self.runtime_trace().capabilities(),
            },
        }

    def knowledge(self, **options: Any) -> Any:
        """Return the project knowledge engine (derived knowledge plus providers)."""
        from core.intelligence.knowledge.project_knowledge import ProjectKnowledgeEngine

        return ProjectKnowledgeEngine(self, **options)

    def architecture(self, **options: Any) -> Any:
        """Return the project architecture analyzer."""
        from core.intelligence.architecture.project_architecture import ProjectArchitecture

        return ProjectArchitecture(self, **options)

    def thread_model(self, **options: Any) -> Any:
        """Return the thread model analyzer (threads, task flow, locks)."""
        from core.intelligence.thread.thread_model import ThreadModelAnalyzer

        return ThreadModelAnalyzer(self, **options)

    def runtime_trace(self, provider: Optional[Any] = None) -> Any:
        """Return the runtime trace provider, defaulting to the unavailable one."""
        from core.intelligence.runtime.runtime_trace import UnavailableTraceProvider

        return provider if provider is not None else UnavailableTraceProvider(self.code_roots)

    def retrieve(self, query: str, **options: Any) -> Any:
        """Fuse keyword, symbol, semantic and call channels into one ranking."""
        from core.intelligence.retrieval.hybrid_retriever import HybridRetriever

        return HybridRetriever(self).retrieve(query, **options)

    def graph(self) -> Any:
        """Return the code knowledge graph facade.

        The graph auto-wires a Clang call-edge provider when libclang and a
        compilation database are available, so ``build()`` upgrades call edges
        from text heuristics to AST precision without extra caller setup.
        """
        from core.intelligence.graph.code_graph import CodeGraph

        graph = CodeGraph(self)
        graph._call_edge_mode = self.config.call_edge
        # Only auto-wire the clang provider when call_edge allows clang; and skip
        # it entirely when call_edge is "rg"/"off" to avoid needless libclang probes.
        if self.config.call_edge in {"auto", "clang", "both"}:
            try:
                from core.intelligence.clang.clang_adapter import ClangCallEdgeProvider

                provider = ClangCallEdgeProvider(self.code_roots)
                if provider.adapter.capabilities().get("available"):
                    graph._clang_call_edge_provider = provider
            except Exception:  # noqa: BLE001 - 探测失败则退回文本调用边
                pass
        return graph

    def semantic(self) -> Any:
        """Return the syntax-chunked semantic code index.

        When ``config.semantic == "off"`` (large-repo default), returns a small
        stub whose ``search`` reports ``available=False`` with a lexical-fallback
        reason, so callers degrade to lexical retrieval without building the
        embedding index.
        """
        if self.config.semantic == "off":
            return _SemanticDisabled()
        from core.intelligence.semantic.code_semantic_index import CodeSemanticIndex

        return CodeSemanticIndex(self)

    def lsp(self, adapter: Optional[Any] = None) -> Any:
        """Return an LSP adapter.

        Precedence: explicit ``adapter`` > auto-detected clangd transport (when
        clangd and a compilation database are available) > the not-configured stub.
        Auto-detection never raises; callers should still check ``capabilities()``.
        """
        from core.intelligence.lsp.lsp_adapter import LspNotConfiguredAdapter

        if adapter is not None:
            return adapter
        if self.config.lsp == "off":
            from core.intelligence.lsp.lsp_adapter import LspNotConfiguredAdapter

            return LspNotConfiguredAdapter(self.code_roots)
        try:
            from core.intelligence.lsp.clangd_adapter import ClangdLspAdapter

            candidate = ClangdLspAdapter(self.code_roots)
            if candidate.capabilities().get("available"):
                return candidate
        except Exception:  # noqa: BLE001 - 探测失败退回未配置桩
            pass
        return LspNotConfiguredAdapter(self.code_roots)

    def clang(self) -> Any:
        """Return the Clang type-analysis adapter (unavailable without a compile database)."""
        from core.intelligence.clang.clang_adapter import ClangTypeAdapter

        return ClangTypeAdapter(self.code_roots)

    def compile_database(self, *, run: Optional[bool] = None) -> Dict[str, Any]:
        """Detect (and optionally generate) ``compile_commands.json`` for the roots.

        ``run`` defaults to the config's ``compile_db`` policy: ``generate`` runs a
        generator, ``check``/``off`` only detect. Generation only ever runs a
        registered generator (never a silent full build); returns a degraded
        result with a ``reason`` when unavailable.
        """
        from core.intelligence.clang import compile_database

        if run is None:
            run = self.config.compile_db == "generate"
        return compile_database.ensure(self.code_roots, run=run)

    def ensure_compile_database(self) -> Dict[str, Any]:
        """Ensure a compile DB exists, generating via a registered generator if needed.

        Called from the observe stage so an engine repo (e.g. engine-dev with a
        ``*_engine_build_verify`` skill) gets ``compile_commands.json`` produced
        on demand, enabling clang call edges / clangd LSP for this run. No-op when
        the config policy is ``off`` or a DB already exists.
        """
        if self.config.compile_db == "off":
            return {"available": False, "source": "off", "degraded": True, "reason": "compile_db=off"}
        return self.compile_database(run=True)

    def anchor_scope(self, crash_symbols: Any, **options: Any) -> Dict[str, Any]:
        """Bound code location/understanding to the crash anchors' neighbourhood.

        Returns ``{anchors, files, symbols, hops, truncated, degraded, reason}``.
        An empty ``files`` list with ``degraded`` means "use all roots".
        """
        from core.intelligence.scope.anchor_scope import anchor_scope

        return anchor_scope(self, crash_symbols, **options)

    def syntax(self) -> Any:
        """Return the shared incremental Tree-sitter syntax index."""
        from core.intelligence.syntax.syntax_index import get_syntax_index_for_roots

        return get_syntax_index_for_roots(self.code_roots)

    def history(self) -> Any:
        """Return the Git-backed code history and evolution facade."""
        from core.intelligence.history.code_history import CodeHistory

        return CodeHistory(self)

    def build_context(self, symbol: str, **options: Any) -> Any:
        """Build a bounded seven-priority code context package."""
        from core.intelligence.context.context_builder import ContextBuilder

        return ContextBuilder(self, **options).build(symbol, **options)

    def understand(self) -> Any:
        """Return the code understanding facade."""
        from core.intelligence.understanding.code_understanding import CodeUnderstanding

        return CodeUnderstanding(self)

    def index(self) -> Any:
        """Return the unified four-category code index facade."""
        from core.intelligence.index.code_index import CodeIndex

        return CodeIndex(self.code_roots)

    def repository_info(self) -> RepositoryInfo:
        """Return lightweight language, module and build-system metadata."""
        from core.intelligence.repo.repository_scanner import RepositoryScanner

        return RepositoryScanner().scan(self.code_roots)

    def _search_matrix(self) -> Any:
        from core.intelligence.search.search_matrix import CodeSearchMatrix

        return CodeSearchMatrix(self.code_roots, config=self.config,
                                prefer_anchor_local=self._prefer_anchor_local,
                                anchor_files=getattr(self, "_crash_anchor_files", None))

    def search(self, mode: str, query: str, **options: Any) -> Dict[str, Any]:
        """Run one strategy from the unified code search matrix."""
        return self._search_matrix().search(mode, query, **options)

    def search_filename(self, filename: str) -> CodeSearchResult:
        """按文件名搜索源码；``file_backend=walk`` 时不建索引。"""
        if self.config.file_backend == "walk":
            from core.intelligence.search.search_matrix import walk_filename_matches

            basename = str(filename or "").strip().replace("\\", "/").rsplit("/", 1)[-1]
            paths = walk_filename_matches(self.code_roots, basename, exact=True) if basename else []
            source = "walk"
        else:
            from core.services.code_index_service import get_code_index_for_roots

            index = get_code_index_for_roots(self.code_roots)
            index.wait_ready(timeout=3.0)
            paths = index.lookup(filename)
            source = "filename_index"
        locations = [CodeLocation(path=path, confidence=0.6, source=source) for path in paths]
        return CodeSearchResult(query=filename, locations=locations, total=len(locations))

    def search_code(self, query: str, **options: Any) -> Dict[str, Any]:
        """执行 grep、符号、引用或文件读取检索。"""
        return self._search_matrix().search_code(query, **options)

    def search_index(
        self,
        query: str,
        *,
        mode: str = "full_text",
        limit: int = 20,
        prefer_terms: Optional[Iterable[str]] = None,
    ) -> List[Dict[str, Any]]:
        """从增量源码证据索引返回带行号和片段的候选。"""
        from core.context.code_evidence_index import CodeEvidenceIndex

        index = CodeEvidenceIndex()
        index.update(self.code_roots, prefer_terms=list(prefer_terms or []))
        return [item.to_dict() for item in index.search(query, mode=mode, limit=limit)]

    def find_history(self, file_path: str, *, line: int = 0, symbol: str = "") -> Dict[str, Any]:
        """读取文件 blame 或符号变更历史；失败时返回结构化降级结果。"""
        from core.context.repository_evidence import RepositoryEvidenceService

        return RepositoryEvidenceService(self.code_roots).find_history(
            file_path, line=line, symbol=symbol,
        )

    def find_tests(self, symbol: str) -> Dict[str, Any]:
        """查找与符号相关的候选测试文件。"""
        from core.context.repository_evidence import RepositoryEvidenceService

        return RepositoryEvidenceService(self.code_roots).find_tests(symbol)

    @staticmethod
    def _locations_from_result(result: Any, *, symbol: str, confidence: float = 0.9,
                               source: str = "symbol_locator") -> List[CodeLocation]:
        """将现有 locator 的多种返回形式归一化为 CodeLocation。"""
        if result is None:
            return []
        values = result if isinstance(result, list) else [result]
        locations: List[CodeLocation] = []
        for item in values:
            if isinstance(item, tuple) and len(item) >= 2:
                path = str(item[0] or "")
                line_start = int(item[1] or 0)
                line_end = line_start
            elif isinstance(item, dict):
                path = str(item.get("file") or item.get("path") or "")
                line_start = int(item.get("line_start") or item.get("line") or 0)
                line_end = int(item.get("line_end") or line_start)
            else:
                path = str(getattr(item, "file", "") or getattr(item, "path", ""))
                line_start = int(getattr(item, "line_start", 0) or getattr(item, "line", 0) or 0)
                line_end = int(getattr(item, "line_end", line_start) or line_start)
            if path:
                locations.append(
                    CodeLocation(
                        path=path,
                        line_start=line_start,
                        line_end=line_end,
                        symbol=symbol,
                        confidence=confidence,
                        source=source,
                    )
                )
        return locations


class _SemanticDisabled:
    """Stub semantic index used when ``config.semantic == "off"`` (large repos).

    Reports ``available=False`` with a lexical-fallback reason so callers degrade
    to lexical retrieval instead of building an embedding index.
    """

    def search(self, query: str, **options: Any) -> Dict[str, Any]:
        return {
            "available": False,
            "query": query,
            "items": [],
            "provider": "lexical-fallback",
            "degraded": True,
            "degradation_reason": "semantic index disabled (large repo); use lexical retrieval",
        }
