#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Contract tests for the bounded domain planner (P2 planning extension)."""

import unittest

from core.planning.planner import BoundedPlanner
from domain import PLAN_STEP_KINDS, PlanGoal, PlanResult, PlanStep


class BoundedPlannerTests(unittest.TestCase):
    def test_deterministic_decomposition_from_anchors(self) -> None:
        planner = BoundedPlanner(max_steps=8)
        result = planner.plan(
            PlanGoal(anchors={"stack_symbols": ["crash_nullptr"], "problem_types": ["uaf"]})
        )
        self.assertIsInstance(result, PlanResult)
        self.assertTrue(result.complete)
        kinds = [s.kind for s in result.steps]
        self.assertIn("locate", kinds)
        self.assertIn("find_callers", kinds)
        self.assertIn("inspect_tests", kinds)  # uaf triggers test inspection
        for step in result.steps:
            self.assertIn(step.kind, PLAN_STEP_KINDS)

    def test_max_steps_is_a_hard_cap(self) -> None:
        planner = BoundedPlanner(max_steps=2)
        result = planner.plan(
            PlanGoal(anchors={"stack_symbols": ["f"], "fields": ["a", "b"]})
        )
        self.assertEqual(len(result.steps), 2)
        self.assertTrue(result.truncated)
        self.assertFalse(result.complete)

    def test_empty_goal_is_incomplete(self) -> None:
        result = BoundedPlanner().plan(PlanGoal())
        self.assertEqual(result.steps, [])
        self.assertFalse(result.complete)
        self.assertEqual(result.reason, "no_steps")

    def test_llm_proposal_is_validated_and_bounded(self) -> None:
        def proposer(goal):
            return [
                {"kind": "collect_evidence", "target": "x"},   # valid
                {"kind": "not_a_kind", "target": "y"},          # invalid -> dropped
            ]

        planner = BoundedPlanner(max_steps=8, llm_proposer=proposer)
        result = planner.plan(PlanGoal(anchors={"stack_symbols": ["f"]}))
        kinds = [s.kind for s in result.steps]
        self.assertIn("collect_evidence", kinds)
        self.assertNotIn("not_a_kind", kinds)

    def test_plan_result_roundtrip(self) -> None:
        result = BoundedPlanner().plan(PlanGoal(anchors={"stack_symbols": ["f"]}))
        restored = PlanResult.from_dict(result.to_dict())
        self.assertEqual(len(restored.steps), len(result.steps))
        self.assertEqual(restored.steps[0].kind, result.steps[0].kind)

    def test_plan_step_rejects_unknown_kind(self) -> None:
        with self.assertRaises(ValueError):
            PlanStep(kind="bogus")
        self.assertIsNone(PlanStep.from_dict({"kind": "bogus"}))

    def test_tool_system_shim_exposes_planner(self) -> None:
        from core.orchestration import BoundedPlanner as ShimPlanner
        self.assertIs(ShimPlanner, BoundedPlanner)

    def test_run_context_roundtrips_plan(self) -> None:
        from domain import RunContext

        result = BoundedPlanner().plan(PlanGoal(anchors={"stack_symbols": ["f"]}))
        ctx = RunContext(run_id="r1")
        ctx.plan = result
        restored = RunContext.from_dict(ctx.to_dict())
        self.assertIsNotNone(restored.plan)
        self.assertEqual(restored.plan.steps[0].kind, result.steps[0].kind)

    def test_orchestrator_attaches_plan_to_context(self) -> None:
        from core.pipeline import RunOrchestrator, PlatformStrategy
        from domain import PreparedAnalysis

        class Strat(PlatformStrategy):
            def platform_name(self) -> str:
                return "android"

            def prepare(self, problem):
                return PreparedAnalysis(initial_prompt="x")

        orch = RunOrchestrator(strategy=Strat(), planner=BoundedPlanner())
        ctx = orch.run({"crash_log": "x", "anchors": {"stack_symbols": ["crash_fn"]}})
        self.assertIsNotNone(ctx.plan)
        kinds = [s.kind for s in ctx.plan.steps]
        self.assertIn("locate", kinds)


if __name__ == "__main__":
    unittest.main()