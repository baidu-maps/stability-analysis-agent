#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Contract tests for the domain layer (typed per-run objects and loop helper)."""

import unittest

from domain import (
    AgentTurn,
    EVIDENCE_TIERS,
    CrashAnalysisRequest,
    EvidenceAssessment,
    ModelProposal,
    PreparedAnalysis,
    RUNTIME_OWNED_LOOP_FLAG,
    RunContext,
    RunDecision,
    runtime_owns_context_loop,
)


class DomainObjectContractTests(unittest.TestCase):
    def test_run_context_roundtrip(self) -> None:
        ctx = RunContext(run_id="r1", engine="langgraph", metadata={"k": "v"})
        restored = RunContext.from_dict(ctx.to_dict())
        self.assertEqual(restored.run_id, "r1")
        self.assertEqual(restored.engine, "langgraph")
        self.assertEqual(restored.metadata, {"k": "v"})

    def test_run_context_empty_mapping_returns_none(self) -> None:
        self.assertIsNone(RunContext.from_dict(None))
        self.assertIsNone(RunContext.from_dict("not-a-dict"))

    def test_prepared_analysis_roundtrip(self) -> None:
        prep = PreparedAnalysis(
            initial_prompt="analyze this",
            context_session={"stack": ["a"]},
            skip_context_loop=False,
        )
        restored = PreparedAnalysis.from_dict(prep.to_dict())
        self.assertEqual(restored.initial_prompt, "analyze this")
        self.assertEqual(restored.context_session, {"stack": ["a"]})

    def test_prepared_analysis_defaults(self) -> None:
        prep = PreparedAnalysis()
        self.assertEqual(prep.initial_prompt, "")
        self.assertEqual(prep.context_session, {})
        self.assertFalse(prep.skip_context_loop)

    def test_agent_turn_serializes_decision(self) -> None:
        turn = AgentTurn(round_index=2, termination_reason="exhausted")
        payload = turn.to_dict()
        self.assertEqual(payload["round_index"], 2)
        self.assertEqual(payload["termination_reason"], "exhausted")

    def test_run_decision_roundtrip(self) -> None:
        dec = RunDecision(decision="accept", status="completed", score=0.8, judge_verdict="accept")
        restored = RunDecision.from_dict(dec.to_dict())
        self.assertEqual(restored.decision, "accept")
        self.assertEqual(restored.score, 0.8)

    def test_runtime_owns_context_loop_helper(self) -> None:
        self.assertTrue(runtime_owns_context_loop({RUNTIME_OWNED_LOOP_FLAG: True}))
        self.assertFalse(runtime_owns_context_loop({}))
        self.assertFalse(runtime_owns_context_loop(None))
        self.assertFalse(runtime_owns_context_loop("not-a-dict"))

    def test_shared_objects_reexported(self) -> None:
        from domain import ContextRequest, EvidenceItem, RepairPlan, VerificationPlan as VP

        self.assertIsNotNone(ContextRequest)
        self.assertIsNotNone(RepairPlan)
        self.assertIsNotNone(VP)
        self.assertIsNotNone(EvidenceItem)

    def test_evidence_assessment_roundtrip_and_tiers(self) -> None:
        ev = EvidenceAssessment(claim="null deref at a.cpp:120", tier="verified", source="symbolizer")
        restored = EvidenceAssessment.from_dict(ev.to_dict())
        self.assertEqual(restored.tier, "verified")
        self.assertEqual(restored.claim, "null deref at a.cpp:120")
        self.assertEqual(EVIDENCE_TIERS[0], "proposed")
        self.assertIn("contradicted", EVIDENCE_TIERS)

    def test_evidence_assessment_rejects_invalid_tier(self) -> None:
        with self.assertRaises(ValueError):
            EvidenceAssessment(claim="x", tier="not-a-tier")
        self.assertIsNone(EvidenceAssessment.from_dict({"tier": "bad"}))

    def test_model_proposal_serializes(self) -> None:
        prop = ModelProposal(summary="root cause is race", reason="stack suggests", assertions=["race"])
        payload = prop.to_dict()
        self.assertEqual(payload["summary"], "root cause is race")
        self.assertEqual(payload["assertions"], ["race"])

    def test_crash_analysis_request_from_mapping_keeps_primary_fields(self) -> None:
        req = CrashAnalysisRequest.from_mapping(
            {
                "crash_log": "SIGSEGV",
                "library_dir": "/lib",
                "code_roots": ["/src"],
                "scope": "gen_prompt_only",
                "run_id": "run-1",
                "apply_ai_fixes": False,
            }
        )
        self.assertEqual(req.crash_log, "SIGSEGV")
        self.assertEqual(req.scope, "gen_prompt_only")
        self.assertEqual(req.code_roots, ["/src"])
        self.assertFalse(req.apply_ai_fixes)

    def test_crash_analysis_request_preserves_extra_and_roundtrips(self) -> None:
        req = CrashAnalysisRequest.from_mapping(
            {"crash_log": "x", "_runtime_owned_context_loop": True, "custom": 1}
        )
        self.assertIn("_runtime_owned_context_loop", req.extra)
        self.assertEqual(req.extra["custom"], 1)
        restored = CrashAnalysisRequest.from_dict(req.to_dict())
        self.assertEqual(restored.crash_log, "x")
        self.assertIn("custom", restored.extra)

    def test_run_context_carries_typed_request(self) -> None:
        ctx = RunContext(run_id="r1")
        ctx.request = CrashAnalysisRequest.from_mapping({"crash_log": "sig", "scope": "full"})
        restored = RunContext.from_dict(ctx.to_dict())
        self.assertEqual(restored.request.crash_log, "sig")
        self.assertEqual(restored.request.scope, "full")


if __name__ == "__main__":
    unittest.main()