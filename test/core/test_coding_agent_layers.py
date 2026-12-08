#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Coding Agent 分层契约测试。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from core.actions.protocol import ActionRequest, ActionResult
from core.orchestration.runtime import RuntimeState
from domain import RunContext
from core.intelligence import CodeIntelligence
from core.programming.models import PatchCandidate, PatchResult, VerificationResult


class CodingAgentLayerTests(unittest.TestCase):
    """验证新分层的基础协议和代码智能适配器。"""

    def test_action_protocol_roundtrip(self) -> None:
        """动作请求和结果可以稳定序列化。"""
        request = ActionRequest(
            name="read_file",
            arguments={"file": "a.cpp"},
            purpose="读取崩溃函数",
        )
        self.assertEqual(ActionRequest.from_dict(request.to_dict()), request)
        result = ActionResult(name="read_file", status="success", output={"content": "x"})
        self.assertTrue(result.succeeded)
        self.assertEqual(result.to_dict()["output"]["content"], "x")

    def test_code_intelligence_reuses_filename_index(self) -> None:
        """代码智能层可以通过现有索引返回源码候选。"""
        with tempfile.TemporaryDirectory() as temp:
            source = Path(temp) / "demo.cpp"
            source.write_text("void demo() {}\n", encoding="utf-8")
            service = CodeIntelligence([temp])
            result = service.search_filename("demo.cpp")
            self.assertEqual(result.total, 1)
            self.assertEqual(Path(result.locations[0].path).resolve(), source.resolve())

    def test_code_intelligence_exposes_search_and_history(self) -> None:
        """代码智能门面统一暴露检索、索引历史和测试证据入口。"""
        service = CodeIntelligence(["/tmp"])
        for method in ("search_code", "search_index", "find_history", "find_tests"):
            self.assertTrue(callable(getattr(service, method, None)), method)

    def test_syntax_index_extracts_code_structures(self) -> None:
        """语法索引提取函数、类、结构体和变量并缓存增量结果。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "demo.cpp").write_text("class Demo { int value; };\nvoid Demo::Release() {}\n", encoding="utf-8")
            syntax = CodeIntelligence([temp]).syntax()
            first = syntax.update()
            extracted = syntax.extract("Release")
            second = syntax.update()
            self.assertGreaterEqual(first["cached_files"], 1)
            self.assertTrue(extracted["available"])
            self.assertEqual(second["updated_files"], 0)

    def test_repository_scanner_reports_compile_commands_capability(self) -> None:
        """仓库扫描报告编译数据库与 libclang 能力位。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "engine").mkdir()
            (root / "engine" / "render.cpp").write_text("void render() {}\n", encoding="utf-8")
            info = CodeIntelligence([temp]).repository_info()
            self.assertEqual(info.compile_commands, [])
            self.assertIn("libclang", info.capabilities)
            self.assertFalse(info.capabilities["compile_commands"])

            (root / "compile_commands.json").write_text("[]\n", encoding="utf-8")
            info = CodeIntelligence([temp]).repository_info()
            self.assertEqual(len(info.compile_commands), 1)

    def test_concurrent_reads_share_one_database(self) -> None:
        """多 Agent 并发读同一数据库不会互相阻塞或报错。"""
        import threading

        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "a.cpp").write_text("void demo() {}\n", encoding="utf-8")
            engine = CodeIntelligence([temp]).knowledge(db_path=str(Path(temp) / "k.sqlite"))
            engine.ingest()
            errors: List[str] = []

            def _read() -> None:
                try:
                    engine.query("demo")
                except Exception as exc:
                    errors.append(str(exc))

            threads = [threading.Thread(target=_read) for _ in range(4)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join()
            self.assertEqual(errors, [])
            engine.close()

    def test_agent_metrics_cover_six_dimensions(self) -> None:
        """六项指标可计算，缺数据时为 None 而不编造。"""
        from core.evaluation.agent_metrics import collect

        session = {
            "status": "finished",
            "stats": {
                "resolved_requests": 4, "invalid_requests": 1,
                "elapsed_ms": 1200, "total_tokens": 900,
            },
            "final_report": {"root_cause": "空指针访问", "evidence": "a.cpp:12 b.cpp:30"},
        }
        expected = {"root_cause": "空指针访问", "required_evidence": ["a.cpp:12", "c.cpp:9"]}
        metrics = collect(session=session, expected=expected, sessions=[session])
        self.assertEqual(metrics["root_cause_accuracy"], 1.0)
        self.assertEqual(metrics["evidence_coverage"], 0.5)
        self.assertEqual(metrics["tool_call_efficiency"], 0.8)
        self.assertEqual(metrics["average_latency_ms"], 1200.0)
        self.assertEqual(metrics["token_cost"], 900)
        self.assertEqual(metrics["resolution_rate"], 1.0)

        empty = collect(session={"status": "running", "stats": {}})
        self.assertIsNone(empty["token_cost"])
        self.assertIsNone(empty["root_cause_accuracy"])

    def test_cost_stats_defaults(self) -> None:
        """会话统计带成本控制字段，默认从零开始。"""
        from core.context.context_engine import ContextSession

        stats = ContextSession().to_dict()["stats"]
        for key in ("llm_calls", "empty_evidence_streak", "elapsed_ms", "prompt_chars", "total_tokens"):
            self.assertEqual(stats[key], 0)

    def test_session_carries_task_identity(self) -> None:
        """会话可携带 task_id / crash_info / final_report 并序列化。"""
        from core.context.context_engine import ContextSession

        session = ContextSession(task_id="crash-1", crash_info={"top_symbol": "Renderer::Draw"})
        payload = session.to_dict()
        self.assertEqual(payload["task_id"], "crash-1")
        self.assertEqual(payload["crash_info"]["top_symbol"], "Renderer::Draw")
        self.assertEqual(payload["final_report"], {})

        other = ContextSession(task_id="crash-2")
        self.assertEqual(other.crash_info, {})
        self.assertEqual(other.task_id, "crash-2")

    def test_verification_failure_feeds_next_round(self) -> None:
        """验证失败转成观测并回到 inspect，超过预算则终止。"""
        from core.programming.verification_provider import IterationPolicy, VerificationOutcome
        from core.reasoning.verification_feedback import (
            next_action_for,
            outcome_to_observation,
            should_continue,
        )

        failed = VerificationOutcome(stage="build", status="failed", exit_code=1, diagnostics=[{"file": "a.cpp"}])
        observation = outcome_to_observation(failed, round_index=2)
        self.assertEqual(observation["status"], "failed")
        self.assertEqual(observation["diagnostics"], [{"file": "a.cpp"}])

        policy = IterationPolicy(max_iterations=2)
        first = next_action_for(failed, policy)
        self.assertEqual(first["kind"], "inspect")
        second = next_action_for(failed, policy)
        self.assertEqual(second["kind"], "final")
        self.assertIn("iteration budget", second["reason"])
        self.assertFalse(should_continue(policy, failed))

    def test_fix_presence_is_three_valued(self) -> None:
        """修复合入判定返回 merged/missing/unknown，非 git 目录不误判。"""
        from core.intelligence.history.fix_presence import MISSING, UNKNOWN, analyze_fix_presence

        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "a.cpp").write_text("void demo() {}\n", encoding="utf-8")
            unknown = analyze_fix_presence(code_roots=[temp], symbol="demo")
            self.assertEqual(unknown["status"], UNKNOWN)
            self.assertTrue(unknown["reason"])

            empty = analyze_fix_presence(code_roots=[], symbol="demo")
            self.assertEqual(empty["status"], UNKNOWN)

            no_commit = analyze_fix_presence(code_roots=[temp], symbol="")
            self.assertIn(no_commit["status"], {UNKNOWN, MISSING})

    def test_tool_specs_are_capability_driven(self) -> None:
        """工具清单的类型来自当前能力，接入引擎后自动出现新类型。"""
        from core.actions.catalog import context_tool_schema
        from core.context.context_engine import ContextEngine, ContextEngineConfig

        base = ContextEngine(ContextEngineConfig(max_requests=2, max_chars=1000, max_tokens=0), mock.Mock())
        base_types = set(base.tool_specs()[0]["input_schema"]["properties"]["type"]["enum"])
        self.assertNotIn("lock_coverage", base_types)

        with tempfile.TemporaryDirectory() as temp:
            engine = ContextEngine(
                ContextEngineConfig(max_requests=2, max_chars=1000, max_tokens=0),
                mock.Mock(),
                code_intelligence=CodeIntelligence([temp]),
            )
            types = set(engine.tool_specs()[0]["input_schema"]["properties"]["type"]["enum"])
            self.assertTrue({"thread_affinity", "lock_coverage", "call_path", "history"} <= types)
            self.assertIn("lock_coverage", context_tool_schema(types)["properties"]["type"]["description"])

    def test_hypothesis_ledger_merges_and_gate_requires_resolution(self) -> None:
        """假设按 id 合并保留排除项，未解决的竞争假设会打回续轮。"""
        from core.context.context_engine import ContextEngine
        from core.reasoning.hypothesis_readiness import evaluate_hypothesis_readiness

        merged = ContextEngine._merge_hypotheses(
            [{"id": "h1", "statement": "空指针", "status": "open"}],
            [
                {"id": "h1", "statement": "空指针", "status": "refuted", "refutation": "偏移不符"},
                {"id": "h2", "statement": "UAF", "status": "open"},
            ],
        )
        self.assertEqual([row["id"] for row in merged], ["h1", "h2"])
        self.assertEqual(merged[0]["status"], "refuted")
        self.assertEqual(merged[0]["refutation"], "偏移不符")

        gate = evaluate_hypothesis_readiness(
            analysis="结论",
            investigation_state={"hypotheses": merged, "focus_hypothesis_id": "h2"},
        )
        self.assertFalse(gate["ready"])
        self.assertEqual([row["issue"] for row in gate["unresolved"]], ["still_open"])

        ok = evaluate_hypothesis_readiness(
            analysis="结论",
            investigation_state={"hypotheses": [
                {"id": "h1", "statement": "空指针", "status": "supported", "supporting_evidence": ["a.cpp:12"]},
                {"id": "h2", "statement": "UAF", "status": "unverifiable"},
            ]},
        )
        self.assertTrue(ok["ready"])
        self.assertEqual(len(ok["report_table"]), 2)

    def test_request_hypothesis_id_is_parsed(self) -> None:
        """请求可携带 hypothesis_id，证据按假设归属。"""
        from core.reasoning.agent_schema import ContextRequest

        request, error = ContextRequest.from_mapping({
            "type": "lock_coverage",
            "symbol": "m_texture",
            "hypothesis_id": "h2",
        })
        self.assertIsNone(error)
        self.assertEqual(request.hypothesis_id, "h2")
        self.assertEqual(request.to_dict()["hypothesis_id"], "h2")

    def test_intelligence_request_types_and_gate(self) -> None:
        """新请求类型可解析，跨线程结论缺证据时门禁要求补查。"""
        from core.context.context_request_contract import normalize_expected_return_form
        from core.reasoning.agent_schema import CONTEXT_INTELLIGENCE_REQUEST_TYPES
        from core.reasoning.thread_claim_readiness import evaluate_thread_claim_readiness

        self.assertEqual(
            set(CONTEXT_INTELLIGENCE_REQUEST_TYPES),
            {"thread_affinity", "lock_coverage", "call_path", "history", "lsp"},
        )
        self.assertEqual(
            normalize_expected_return_form("lock_coverage", None),
            "lock_coverage_evidence",
        )

        gate = evaluate_thread_claim_readiness(analysis="存在数据竞态，读线程与写线程并发访问")
        self.assertFalse(gate["ready"])
        self.assertEqual(
            [row["type"] for row in gate["required_requests"]],
            ["thread_affinity", "lock_coverage"],
        )
        ok = evaluate_thread_claim_readiness(
            analysis="存在数据竞态",
            resolved_context=[{"status": "success", "success": True, "request": {"type": "thread_affinity"}}],
        )
        self.assertEqual(ok["missing_evidence"], ["lock_coverage"])

    def test_context_engine_resolves_intelligence_types(self) -> None:
        """ContextEngine 对新类型走引擎并带证据级别。"""
        from core.context.context_engine import ContextEngine, ContextEngineConfig

        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "a.cpp").write_text("void demo() {}\n", encoding="utf-8")
            engine = ContextEngine(
                ContextEngineConfig(max_requests=4, max_chars=20000, max_tokens=0),
                mock.Mock(),
                code_intelligence=CodeIntelligence([temp]),
            )
            item = engine.resolve_via_intelligence({"type": "call_path", "symbol": "demo"})
            self.assertIsNotNone(item)
            self.assertEqual(item["context_type"], "call_path")
            self.assertIn(item["evidence_level"], {"fact", "inference", "unverified"})

    def test_agent_view_is_read_only_and_quoted(self) -> None:
        """按 Agent 角色的只读视图带配额，且只有 coding 可 ingest。"""
        from core.intelligence.knowledge import view_for

        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "a.cpp").write_text("void demo() {}\n", encoding="utf-8")
            engine = CodeIntelligence([temp]).knowledge()
            review = view_for(engine, "review", quota=1)
            caps = review.capabilities()
            self.assertTrue(caps["read_only"])
            self.assertFalse(caps["can_ingest"])
            self.assertEqual(caps["quota"], 1)
            self.assertTrue(view_for(engine, "coding").capabilities()["can_ingest"])
            with self.assertRaises(ValueError):
                view_for(engine, "unknown")

    def test_capabilities_expose_schema_and_contract_versions(self) -> None:
        """门面暴露 schema/query contract 版本与 provider 能力。"""
        caps = CodeIntelligence(["/tmp"]).capabilities()
        self.assertEqual(caps["knowledge"]["schema_version"], 2)
        self.assertEqual(caps["knowledge"]["query_contract"], "knowledge-query-v1")
        self.assertIn("clang", caps["providers"])

    def test_incremental_build_only_recomputes_changed_files(self) -> None:
        """分区增量只重算变化文件的调用边，并清理已删除文件的节点。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            first = root / "a.cpp"
            second = root / "b.cpp"
            first.write_text("void A::f() {}\nvoid B::g() {\n  f();\n}\n", encoding="utf-8")
            second.write_text("void C::h() {}\n", encoding="utf-8")

            service = CodeIntelligence([temp])
            graph = service.graph()
            full = graph.build()
            self.assertFalse(full["incremental"])

            graph = service.graph()
            partial = graph.build(changed_files=[str(second.resolve())])
            self.assertTrue(partial["incremental"])
            self.assertEqual(partial["recomputed_files"], 1)

            engine = service.knowledge(db_path=str(root / "k.sqlite"))
            engine.ingest()
            second.write_text("void C::changed() {}\n", encoding="utf-8")
            result = engine.ingest()
            self.assertEqual(result["skipped"], False)
            self.assertGreaterEqual(result["changed_files"], 1)
            engine.close()

    def test_knowledge_engine_records_provenance_and_marks_stale(self) -> None:
        """知识行带 branch/compile_config/analyzed_at/confidence，revision 变化时标 stale。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "a.cpp").write_text("void demo() {}\n", encoding="utf-8")
            engine = CodeIntelligence([temp]).knowledge(db_path=str(root / "k.sqlite"))
            first = engine.ingest()
            self.assertEqual(first["skipped"], False)

            row = engine.query("demo")["derived"]["nodes"][0]
            for key in ("branch", "compile_config", "analyzed_at", "confidence", "extractor_version"):
                self.assertIn(key, row)

            self.assertEqual(engine.ingest()["skipped"], True)

            engine.revision = "deadbeef"
            self.assertTrue(engine.query("demo")["stale"])
            engine.close()

    def test_knowledge_engine_exports_unverified_candidates(self) -> None:
        """知识引擎导出 unverified/inference 线索，且不写入 curated。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Renderer.cpp").write_text(
                "void Renderer::RenderFrame() {\n  m_texture.Release();\n}\n",
                encoding="utf-8",
            )
            engine = CodeIntelligence([temp]).knowledge(db_path=str(root / "k.sqlite"))
            engine.ingest()
            candidates = engine.export_candidates()
            self.assertTrue(candidates)
            self.assertTrue(all(row["status"] == "candidate" for row in candidates))
            self.assertTrue(all(row["origin"] == "derived" for row in candidates))
            engine.close()

    def test_knowledge_engine_ingests_and_curated_overrides(self) -> None:
        """知识引擎写入派生知识，查询时 curated 覆盖 derived 并报告冲突。"""
        from core.intelligence.knowledge import InMemoryKnowledgeProvider

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "Renderer.cpp").write_text(
                "void Renderer::RenderFrame() {\n  scene.Draw();\n}\n",
                encoding="utf-8",
            )
            provider = InMemoryKnowledgeProvider([
                {"subject": "Renderer::RenderFrame", "name": "Renderer::RenderFrame", "conclusion": "curated note"}
            ])
            engine = CodeIntelligence([temp]).knowledge(
                db_path=str(root / "knowledge.sqlite"),
                providers=[provider],
            )
            status = engine.ingest()
            self.assertGreaterEqual(status["nodes"], 1)

            result = engine.query("Renderer::RenderFrame")
            self.assertTrue(result["curated"])
            self.assertEqual(result["curated"][0]["origin"], "curated")
            self.assertEqual(result["precedence"], "curated>derived")
            self.assertTrue(result["conflicts"])
            engine.close()

    def test_project_architecture_extracts_targets_and_marks_ambiguous(self) -> None:
        """架构模块提取 CMake target 与依赖，并把单信号目录标为 ambiguous。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "CMakeLists.txt").write_text(
                "add_library(MapCore STATIC)\n"
                "target_link_libraries(MapCore PUBLIC Geometry)\n"
                "add_executable(MapRender)\n",
                encoding="utf-8",
            )
            engine = root / "engine"
            engine.mkdir()
            (engine / "Scene.cpp").write_text("namespace Render { void draw() {} }\n", encoding="utf-8")
            plain = root / "misc"
            plain.mkdir()
            (plain / "util.cpp").write_text("void util() {}\n", encoding="utf-8")

            arch = CodeIntelligence([temp]).architecture(cache_dir=str(root / "cache"))
            status = arch.analyze()
            self.assertEqual(status["cached"], False)
            self.assertEqual(arch.snapshot.build_systems, ["cmake"])
            self.assertEqual({row.name for row in arch.snapshot.targets}, {"MapCore", "MapRender"})
            compile_edges = arch.dependencies_report(kind="compile")
            self.assertEqual(compile_edges[0]["target"], "Geometry")
            ambiguous = [row for row in arch.modules_report() if row["ambiguous"]]
            self.assertTrue(any(row["name"] == "misc" for row in ambiguous))
            self.assertFalse(any(row["name"] == "engine" for row in ambiguous))
            self.assertTrue(arch.snapshot.build_command_hint["available"])

            self.assertEqual(arch.analyze()["cached"], True)

    def test_thread_model_separates_threads_tasks_and_locks(self) -> None:
        """线程模型输出线程、任务边与锁覆盖，并标注未验证并发。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "RenderThread.cpp").write_text(
                "#include <thread>\n"
                "std::thread g_worker;\n"
                "void AddTexture() {\n"
                "  std::lock_guard<std::mutex> lock(m_mutex);\n"
                "  m_textures.push_back();\n"
                "}\n"
                "void ReleaseTexture() {\n"
                "  m_textures.clear();\n"
                "}\n"
                "void RenderThread_PostTask() {\n"
                "  scheduler.Submit();\n"
                "}\n",
                encoding="utf-8",
            )
            model = CodeIntelligence([temp]).thread_model()
            status = model.build()
            self.assertGreaterEqual(status["threads"], 1)
            self.assertGreaterEqual(status["task_edges"], 1)
            self.assertFalse(status["coverage"]["concurrency_verified"])

            sync = model.synchronizations(variable="m_textures")
            self.assertIn("m_textures", [row["variable"] for row in sync["accesses"]])
            self.assertEqual(sync["confidence"], "likely")
            self.assertTrue(sync["unprotected"])

    def test_runtime_trace_confirms_and_extends_static_edges(self) -> None:
        """动态 Trace 确认静态边并补充 runtime-only 边，且标注覆盖范围。"""
        from core.intelligence.runtime import RuntimeTrace, RuntimeTraceBundle

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "a.cpp").write_text(
                "void A::f() {}\nvoid B::g() {\n  f();\n}\nvoid C::h() {}\n",
                encoding="utf-8",
            )

            class _Provider:
                def capabilities(self):
                    return {"available": True}

                def trace(self, **options):
                    return RuntimeTraceBundle(
                        source="perfetto",
                        scenario="render one frame",
                        rows=[
                            RuntimeTrace(function="A::f", source="perfetto", caller="B::g", thread="render"),
                            RuntimeTrace(function="C::h", source="perfetto", caller="B::g", thread="render"),
                        ],
                    )

            graph = CodeIntelligence([temp]).graph()
            status = graph.build(runtime_trace_provider=_Provider())
            self.assertTrue(status["runtime_coverage"]["available"])
            self.assertEqual(status["runtime_coverage"]["confirmed_edges"], 1)
            self.assertEqual(status["runtime_coverage"]["runtime_only_edges"], 1)
            self.assertEqual(status["runtime_coverage"]["coverage_scope"], "executed-only")
            self.assertIn("runtime-trace", [edge["source_origin"] for edge in graph._edges])

            default_status = CodeIntelligence([temp]).graph().build(
                runtime_trace_provider=CodeIntelligence([temp]).runtime_trace()
            )
            self.assertFalse(default_status["runtime_coverage"]["available"])

    def test_code_graph_accepts_call_edge_provider(self) -> None:
        """图谱可注入调用边提供者，provider 结果优先于本地回退。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "a.cpp").write_text(
                "void A::f() {}\nvoid B::g() {\n  f();\n}\n",
                encoding="utf-8",
            )

            class _Provider:
                def call_edges(self, roots):
                    return [{"caller": "Custom::h", "callee": "A::f", "origin": "clang", "confidence": 0.9}]

            graph = CodeIntelligence([temp]).graph()
            graph.build(call_edge_provider=_Provider(), call_edge="both")
            calls = [edge for edge in graph._edges if edge["relation"] == "calls"]
            self.assertIn("clang", [edge["source_origin"] for edge in calls])
            self.assertIn("caller-locator", [edge["source_origin"] for edge in calls])

    def test_verification_provider_contract_and_iteration_policy(self) -> None:
        """验证提供者契约可注入，迭代策略在失败时按上限终止。"""
        from core.programming import (
            CompileCommandsProvider,
            IterationPolicy,
            NEXT_DONE,
            NEXT_FIX,
            NEXT_MANUAL,
            VerificationOutcome,
        )

        class _Provider:
            def capabilities(self):
                return {"available": True}

            def build(self, **options):
                return VerificationOutcome(stage="build", status="failed", exit_code=1, next_action=NEXT_FIX)

            def test(self, **options):
                return VerificationOutcome(stage="test", status="passed", next_action=NEXT_DONE)

        provider = _Provider()
        policy = IterationPolicy(max_iterations=2)
        first = policy.next_action(provider.build())
        second = policy.next_action(provider.build())
        self.assertEqual(first, NEXT_FIX)
        self.assertEqual(second, NEXT_MANUAL)
        self.assertEqual(policy.next_action(provider.test()), NEXT_DONE)

        with tempfile.TemporaryDirectory() as temp:
            default_provider = CompileCommandsProvider([temp])
            self.assertFalse(default_provider.capabilities()["available"])
            self.assertEqual(default_provider.build().status, "unavailable")

    def test_context_builder_consumes_hybrid_candidates(self) -> None:
        """Context Builder 使用混合检索候选填充调用相关优先级。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            crash_file = root / "TextureManager.cpp"
            crash_file.write_text(
                "void TextureManager::ReleaseTexture() {\n  delete m_texture;\n}\n",
                encoding="utf-8",
            )
            package = CodeIntelligence([temp]).build_context(
                "ReleaseTexture",
                budget_chars=20000,
                prefer_files=[str(crash_file.resolve())],
            )
            sources = {item.source for item in package.items}
            self.assertIn("hybrid-retrieval", sources)

    def test_hybrid_retriever_fuses_and_boosts_crash_context(self) -> None:
        """混合检索融合多通道结果，并对崩溃栈文件加权。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            crash_file = root / "TextureManager.cpp"
            crash_file.write_text(
                "void TextureManager::ReleaseTexture() {\n  delete m_texture;\n}\n",
                encoding="utf-8",
            )
            (root / "Other.cpp").write_text("void other() {}\n", encoding="utf-8")
            result = CodeIntelligence([temp]).retrieve(
                "ReleaseTexture",
                prefer_files=[str(crash_file.resolve())],
                prefer_symbols=["TextureManager::ReleaseTexture"],
                limit=5,
            )
            self.assertIn("keyword", result["channels"])
            self.assertTrue(result["items"])
            top = result["items"][0]
            self.assertEqual(top["file"], str(crash_file.resolve()))
            self.assertIn("stack_file_match", top["reasons"])

    def test_syntax_index_persists_and_reloads_from_disk(self) -> None:
        """语法索引落盘后可在新实例复用，损坏缓存则回退冷启动。"""
        from core.intelligence.syntax.syntax_index import SyntaxIndex

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "demo.cpp").write_text("void demo() {}\n", encoding="utf-8")
            cache = root / "cache"
            first = SyntaxIndex([temp], cache_dir=str(cache))
            first.update()
            self.assertTrue(any(cache.rglob("*.json")))

            second = SyntaxIndex([temp], cache_dir=str(cache))
            status = second.update()
            self.assertGreaterEqual(status["loaded_from_disk"], 1)
            self.assertEqual(status["updated_files"], 0)

            for path in cache.rglob("*.json"):
                path.write_text("not-json", encoding="utf-8")
            third = SyntaxIndex([temp], cache_dir=str(cache))
            self.assertEqual(third._cache, {})

    def test_code_graph_exposes_inheritance_and_upstream(self) -> None:
        """代码图谱提供继承边、上游调用链与资源流查询。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "TextureManager.cpp").write_text(
                "class GPUTexture : public Texture {\n};\n"
                "class Texture {\npublic:\n  void Release();\n  int m_texture;\n};\n"
                "void Texture::Release() {}\n"
                "void GPUTexture::Destroy() {\n  Release();\n}\n",
                encoding="utf-8",
            )
            graph = CodeIntelligence([temp]).graph()
            graph.build()
            inheritance = graph.neighbors("GPUTexture", direction="upstream")["neighbors"]
            members = graph.neighbors("Texture", direction="downstream")["neighbors"]
            methods = graph.neighbors("Texture", direction="downstream")["neighbors"]
            upstream = graph.ancestors("Texture::Release", max_depth=2)["chains"]
            flow = graph.resource_flow("m_texture")
            self.assertIn("extends", [row["relation"] for row in inheritance])
            self.assertIn("owns", [row["relation"] for row in members])
            self.assertIn("method_of", [row["relation"] for row in methods])
            self.assertTrue(any(row["symbol"] == "GPUTexture::Destroy" for row in upstream))
            self.assertIn("available", flow)

    def test_semantic_index_chunks_syntax_and_degrades(self) -> None:
        """语义索引按语法边界切分代码块，并支持降级检索。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "TextureManager.cpp").write_text(
                "class TextureManager {\npublic:\n  void ReleaseTexture() {\n    delete m_texture;\n  }\n};\n",
                encoding="utf-8",
            )
            service = CodeIntelligence([temp])
            status = service.semantic().update()
            self.assertGreaterEqual(status["chunks"], 1)
            result = service.search("semantic", "release texture resource")
            self.assertIn("provider", result)
            self.assertTrue(result["success"] or result["degraded"])

    def test_lsp_adapter_interface_is_reserved_and_degrades(self) -> None:
        """LSP 接口已预留，未配置时四个查询都显式降级。"""
        from core.intelligence.lsp import LspAdapter, LspServerSpec

        with tempfile.TemporaryDirectory() as temp:
            adapter = CodeIntelligence([temp]).lsp()
            self.assertIsInstance(adapter, LspAdapter)
            self.assertFalse(adapter.capabilities()["available"])
            for result in (adapter.definition("demo"), adapter.references("demo"), adapter.symbols(), adapter.type_info("demo")):
                self.assertFalse(result["available"])
                self.assertTrue(result["reason"])
            spec = LspServerSpec(language="cpp", command=["clangd"], root_markers=["compile_commands.json"])
            self.assertEqual(spec.to_dict()["language"], "cpp")

    def test_clang_adapter_is_unavailable_without_compile_commands(self) -> None:
        """缺少编译数据库时 Clang 适配器显式返回不可用。"""
        with tempfile.TemporaryDirectory() as temp:
            (Path(temp) / "demo.cpp").write_text("void demo() {}\n", encoding="utf-8")
            adapter = CodeIntelligence([temp]).clang()
            status = adapter.capabilities()
            result = adapter.analyze("demo", file_path=str(Path(temp) / "demo.cpp"))
            self.assertFalse(status["available"])
            self.assertEqual(status["provider"], "libclang")
            self.assertFalse(result["available"])
            self.assertTrue(result["reason"])

    def test_syntax_index_shares_cache_and_filters_kinds(self) -> None:
        """语法索引跨调用复用缓存，支持类型过滤和删除文件清理。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "demo.cpp"
            source.write_text("class Demo { int value; };\nvoid Demo::Release() {}\n", encoding="utf-8")
            service = CodeIntelligence([temp])
            first = service.syntax().update()
            second = service.syntax().update()
            functions = service.syntax().extract("Release", kind="function")
            source.unlink()
            third = service.syntax().update()
            self.assertEqual(second["updated_files"], 0)
            self.assertTrue(functions["available"])
            self.assertEqual(third["removed_files"], 1)

    def test_code_history_reports_evolution_evidence(self) -> None:
        """代码历史模块返回当前定义、历史可用性和演进线索。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "TextureManager.cpp").write_text("void TextureManager::ReleaseTexture() {}\n", encoding="utf-8")
            report = CodeIntelligence([temp]).history().analyze_symbol("ReleaseTexture")
            self.assertIn("current_definition", report)
            self.assertIn("change_patterns", report)
            self.assertFalse(report["history_available"])

    def test_context_builder_uses_priority_and_budget(self) -> None:
        """Context Builder 按优先级生成上下文包并执行预算裁剪。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "TextureManager.cpp").write_text("void TextureManager::ReleaseTexture() {}\n", encoding="utf-8")
            package = CodeIntelligence([temp]).build_context("ReleaseTexture", max_chars=1000)
            self.assertEqual(package.budget_chars, 1000)
            self.assertTrue(any(item.priority == 1 for item in package.items))
            self.assertTrue(package.used_chars <= package.budget_chars)

    def test_code_understanding_reports_available_and_unavailable(self) -> None:
        """代码理解门面报告已有分析结果和未配置的 CFG/DFG/LSP 能力。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "TextureManager.cpp").write_text("void TextureManager::ReleaseTexture() {}\n", encoding="utf-8")
            report = CodeIntelligence([temp]).understand().analyze("ReleaseTexture")
            self.assertTrue(report["syntax"]["available"])
            self.assertTrue(report["call_graph"]["available"])
            self.assertFalse(report["semantic"]["available"])
            self.assertFalse(report["control_flow"]["available"])

    def test_code_index_facade_reports_four_categories(self) -> None:
        """统一索引门面报告四类索引并明确语义索引降级。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "TextureManager.cpp").write_text("void TextureManager::ReleaseTexture() {}\n", encoding="utf-8")
            index = CodeIntelligence([temp]).index()
            status = index.update()
            self.assertTrue(status["file"]["available"])
            self.assertTrue(status["symbol"]["available"])
            self.assertTrue(status["reference"]["available"])
            self.assertFalse(status["semantic"]["available"])
            self.assertFalse(index.search("semantic", "texture release")["success"])

    def test_search_matrix_supports_core_modes(self) -> None:
        """统一检索矩阵支持文件、关键词、符号、语义降级和 LSP 未配置状态。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "TextureManager.cpp").write_text("void TextureManager::ReleaseTexture() {}\n", encoding="utf-8")
            service = CodeIntelligence([temp])
            file_result = service.search("file", "TextureManager.cpp")
            keyword_result = service.search("keyword", "ReleaseTexture")
            symbol_result = service.search("symbol", "ReleaseTexture")
            semantic_result = service.search("semantic", "release texture")
            lsp_result = service.search("lsp", "ReleaseTexture")
            self.assertTrue(file_result["success"])
            self.assertTrue(keyword_result["success"])
            self.assertTrue(symbol_result["success"])
            self.assertIn(semantic_result["provider"], {"chromadb", "lexical-fallback"})
            self.assertFalse(lsp_result["success"])

    def test_repository_scanner_builds_metadata(self) -> None:
        """RepositoryScanner 返回语言、模块和构建系统元数据。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / "engine").mkdir()
            (root / "engine" / "render.cpp").write_text("void render() {}\n", encoding="utf-8")
            (root / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.20)\n", encoding="utf-8")
            (root / "build" / "ignored.cpp").parent.mkdir()
            (root / "build" / "ignored.cpp").write_text("void ignored() {}\n", encoding="utf-8")

            info = CodeIntelligence([temp]).repository_info()
            self.assertEqual(info.root_path, str(root.resolve()))
            self.assertIn("cpp", info.languages)
            self.assertIn("engine", info.modules)
            self.assertIn("cmake", info.build_systems)
            self.assertNotIn("build", info.modules)

    def test_programming_models_are_structured(self) -> None:
        """编程执行层模型提供统一结果结构。"""
        patch = PatchCandidate(diff="diff --git", files=["a.cpp"])
        applied = PatchResult(status="success", changed_files=["a.cpp"])
        verification = VerificationResult(status="passed", checks=[{"name": "build"}])
        self.assertEqual(patch.to_dict()["files"], ["a.cpp"])
        self.assertEqual(applied.to_dict()["status"], "success")
        self.assertEqual(verification.to_dict()["checks"][0]["name"], "build")

    def test_programming_executor_builds_action_plan(self) -> None:
        """ProgrammingExecutor 产生有序的编程 Action 计划。"""
        from core.programming.execution import ProgrammingExecutor, PROGRAMMING_ACTION_NAMES

        executor = ProgrammingExecutor()
        plan = executor.build_action_plan(
            result={}, code_roots=["/tmp"], report_dir=Path("/tmp/r"),
            run_id="r1", verification_config=None, llm_adapter=None,
        )
        names = [a.name for a in plan]
        self.assertEqual(names, list(PROGRAMMING_ACTION_NAMES))
        self.assertEqual(plan[0].risk, "workspace_write")
        self.assertTrue(plan[1].requires_approval)

    def test_action_dispatcher_routes_correctly(self) -> None:
        """ActionDispatcher 将代码动作路由到 tool executor，编程动作路由到 programming executor。"""
        from core.actions.dispatcher import ActionDispatcher

        tool_calls: list = []
        def tool_exec(name, data):
            tool_calls.append(name)
            return {"content": "ok"}

        dispatcher = ActionDispatcher(tool_executor=tool_exec)
        action = ActionRequest(name="context.function", arguments={"symbol": "Foo"})
        result = dispatcher.dispatch(action)
        self.assertTrue(result.succeeded)
        self.assertEqual(tool_calls, ["context.function"])

        prog_action = ActionRequest(name="patch.apply", arguments={})
        prog_result = dispatcher.dispatch(prog_action)
        self.assertEqual(prog_result.status, "failed")
        self.assertIn("no programming executor", prog_result.error)

    def test_phase_runner_uses_injected_phases(self) -> None:
        """注入阶段实现后按 apply/verify/rollback 顺序独立执行。"""
        from core.programming.phases import (
            PHASE_APPLY,
            PHASE_ROLLBACK,
            PHASE_VERIFY,
            ProgrammingPhaseRunner,
        )

        calls: list = []
        runner = ProgrammingPhaseRunner(
            apply_fn=lambda **kw: calls.append("apply") or {"status": "success"},
            verify_fn=lambda **kw: calls.append("verify") or {"status": "passed"},
            rollback_fn=lambda **kw: calls.append("rollback") or {"status": "skipped"},
        )
        plan = [
            ActionRequest(name=PHASE_APPLY, arguments={}),
            ActionRequest(name=PHASE_VERIFY, arguments={}),
            ActionRequest(name=PHASE_ROLLBACK, arguments={}),
        ]
        results = runner.run_plan(plan)
        self.assertEqual(calls, ["apply", "verify", "rollback"])
        self.assertEqual(len(results), 3)
        self.assertTrue(runner.to_dict()["completed"])

    def test_phase_runner_stops_on_failure(self) -> None:
        """阶段失败时停止后续阶段。"""
        from core.programming.phases import (
            PHASE_APPLY,
            PHASE_VERIFY,
            ProgrammingPhaseRunner,
        )

        runner = ProgrammingPhaseRunner(
            apply_fn=lambda **kw: {"status": "failed"},
            verify_fn=lambda **kw: {"status": "passed"},
        )
        plan = [
            ActionRequest(name=PHASE_APPLY, arguments={}),
            ActionRequest(name=PHASE_VERIFY, arguments={}),
        ]
        results = runner.run_plan(plan)
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0].status, "failed")

    def test_repair_phase_fns_map_to_runtime_actions(self) -> None:
        """阶段实现映射到现有 repair runtime action 并可逐个执行。"""
        from core.programming.phases import (
            PHASE_APPLY,
            PHASE_ROLLBACK,
            PHASE_VERIFY,
            build_repair_phase_fns,
        )

        calls: list = []

        class _Executor:
            def execute(self, name, payload, approval=None):
                calls.append(name)
                return {"status": "success", "action": name}

        fns = build_repair_phase_fns(_Executor())
        self.assertEqual(fns[PHASE_APPLY](artifact_dir="/tmp/a")["action"], "apply_patch")
        self.assertEqual(fns[PHASE_VERIFY](artifact_dir="/tmp/a")["action"], "verify")
        self.assertEqual(fns[PHASE_ROLLBACK](artifact_dir="/tmp/a")["action"], "rollback")
        self.assertEqual(calls, ["apply_patch", "verify", "rollback"])

    def test_phase_runner_from_repair_executor(self) -> None:
        """from_repair_executor 构造的执行器不再回退到整体 pipeline。"""
        from core.programming.phases import (
            PHASE_APPLY,
            PHASE_VERIFY,
            ProgrammingPhaseRunner,
        )

        class _Executor:
            def execute(self, name, payload, approval=None):
                return {"status": "success", "action": name}

        runner = ProgrammingPhaseRunner.from_repair_executor(_Executor())
        self.assertTrue(runner.has_injected_phases())
        results = runner.run_plan([
            ActionRequest(name=PHASE_APPLY, arguments={"artifact_dir": "/tmp/a"}),
            ActionRequest(name=PHASE_VERIFY, arguments={"artifact_dir": "/tmp/a"}),
        ])
        self.assertEqual([item.status for item in results], ["success", "success"])

    def test_programming_executor_from_repair_deps(self) -> None:
        """ProgrammingExecutor 可用 repair deps 构造逐阶段执行器。"""
        from core.programming.execution import ProgrammingExecutor

        class _Deps:
            revision_provider = None

        executor = ProgrammingExecutor.from_repair_deps(
            _Deps(), state=RuntimeState(), trace=None, policy=None,
        )
        runner = executor.phase_runner()
        self.assertTrue(runner.has_injected_phases())
        self.assertEqual(
            set(runner.to_dict()["phases"]),
            {"patch.apply", "verification.run", "patch.rollback"},
        )

    def test_executor_last_views_are_run_context_backed(self) -> None:
        """executor 的运行态视图只读 current_run，不再持有独立可变状态。"""
        from core.orchestration.executor import ConfigDrivenExecutor

        executor = object.__new__(ConfigDrivenExecutor)
        executor.current_run = None
        executor._workflow_context = mock.Mock(trace="default-trace")

        self.assertEqual(executor.run_trace, "default-trace")
        self.assertEqual(executor.run_execution_events, [])
        self.assertIs(executor.run_workflow_context, executor._workflow_context)

        executor.current_run = RunContext(run_id="r1", engine="direct")
        executor.current_run.trace = "trace-1"
        executor.current_run.workflow_context = "ctx-1"
        executor.current_run.workflow_instance = "wf-1"
        executor.current_run.metadata["execution_events"] = [{"name": "tool"}]

        self.assertEqual(executor.run_trace, "trace-1")
        self.assertEqual(executor.run_workflow_context, "ctx-1")
        self.assertEqual(executor.run_workflow_instance, "wf-1")
        self.assertEqual(executor.run_execution_events, [{"name": "tool"}])
        self.assertFalse(hasattr(ConfigDrivenExecutor, "last_run_trace"))

    def test_engine_registry_normalizes_and_declares(self) -> None:
        """引擎注册表归一化名称并声明能力。"""
        from core.orchestration.engines import (
            DEFAULT_ENGINE,
            get_engine,
            list_engines,
            normalize_engine_name,
        )

        self.assertEqual(normalize_engine_name("LANGGRAPH"), "langgraph")
        self.assertEqual(normalize_engine_name("unknown"), DEFAULT_ENGINE)
        self.assertEqual(normalize_engine_name(None), DEFAULT_ENGINE)

        direct = get_engine("direct")
        self.assertFalse(direct.supports_tools())
        self.assertTrue(direct.supports_resume())
        self.assertTrue(get_engine("langchain").supports_tools())
        self.assertEqual(
            {item["name"] for item in list_engines()},
            {"direct", "langchain", "langgraph"},
        )

    def test_agent_runtime_exposes_engine_capabilities(self) -> None:
        """AgentRuntime 通过统一引擎接口暴露能力，未知引擎显式拒绝。"""
        from core.orchestration.agent_runtime import AgentRuntime

        with self.assertRaises(ValueError):
            AgentRuntime(executor=mock.Mock(), engine="unknown")

        runtime = AgentRuntime(executor=mock.Mock(), engine="direct")
        self.assertFalse(runtime.supports_tools)
        self.assertTrue(runtime.supports_resume)

        tool_runtime = AgentRuntime(executor=mock.Mock(), engine="langchain")
        self.assertTrue(tool_runtime.supports_tools)


if __name__ == "__main__":
    unittest.main()
