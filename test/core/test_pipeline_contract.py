#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Contract tests for the shared CrashAnalysisPipeline skeleton (P2 anchor)."""

import unittest

from core.pipeline import CrashAnalysisPipeline, PipelineStage, PlatformStrategy, RunOrchestrator, StageResult
from domain import PreparedAnalysis


class _FakeStrategy(PlatformStrategy):
    def platform_name(self) -> str:
        return "android"

    def prepare(self, problem):
        return PreparedAnalysis(initial_prompt=str(problem.get("crash_log", "")[:10]))


class PipelineContractTests(unittest.TestCase):
    def test_run_prepares_and_returns_prepared_snapshot(self) -> None:
        pipeline = CrashAnalysisPipeline(strategy=_FakeStrategy())
        result = pipeline.run({"crash_log": "SIGSEGV at 0x", "run_id": "r1"})
        self.assertEqual(result.get("status"), "prepared")
        self.assertIn("prepared", result)
        # FakeStrategy slices crash_log[:10].
        self.assertEqual(result["prepared"]["initial_prompt"], "SIGSEGV at")

    def test_prepare_stage_failure_is_captured(self) -> None:
        class Broken(PlatformStrategy):
            def platform_name(self) -> str:
                return "ios"

            def prepare(self, problem):
                raise RuntimeError("parse failed")

        result = CrashAnalysisPipeline(strategy=Broken()).run({"crash_log": "x"})
        self.assertEqual(result.get("status"), "failed")
        self.assertIn("parse failed", result.get("error", ""))
        self.assertFalse(result["prepare"]["ok"])

    def test_stage_order_matches_enum(self) -> None:
        self.assertEqual(PipelineStage.PREPARE.value, "prepare")
        self.assertEqual(PipelineStage.ANALYZE.value, "analyze")
        self.assertEqual(PipelineStage.VERIFY.value, "verify")
        self.assertEqual(PipelineStage.FINALIZE.value, "finalize")

    def test_stage_result_serializes(self) -> None:
        sr = StageResult(PipelineStage.PREPARE, True, {"k": "v"})
        payload = sr.to_dict()
        self.assertEqual(payload["stage"], "prepare")
        self.assertEqual(payload["payload"], {"k": "v"})

    def test_run_orchestrator_produces_typed_context_with_request(self) -> None:
        orch = RunOrchestrator(strategy=_FakeStrategy(), engine="langgraph")
        ctx = orch.run({"crash_log": "SIGSEGV at 0x", "run_id": "orch-1", "scope": "gen_prompt_only"})
        self.assertEqual(ctx.run_id, "orch-1")
        self.assertEqual(ctx.engine, "langgraph")
        self.assertIsNotNone(ctx.request)
        self.assertEqual(ctx.request.scope, "gen_prompt_only")
        self.assertEqual(ctx.request.crash_log, "SIGSEGV at 0x")
        self.assertEqual(ctx.metadata["status"], "prepared")

    def test_run_orchestrator_captures_failure(self) -> None:
        class Broken(PlatformStrategy):
            def platform_name(self) -> str:
                return "ios"

            def prepare(self, problem):
                raise RuntimeError("boom")

        ctx = RunOrchestrator(strategy=Broken()).run({"crash_log": "x"})
        self.assertEqual(ctx.metadata["status"], "failed")
        self.assertIn("boom", ctx.metadata.get("error", ""))


if __name__ == "__main__":
    unittest.main()