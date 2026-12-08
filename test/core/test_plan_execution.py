#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Planning 执行契约：DAG 依赖、失败上限、对账与重规划、接入 ContextEngine。"""

import unittest
from unittest.mock import Mock

from core.context.context_engine import ContextEngine, ContextEngineConfig, ContextResolverRegistry
from core.planning.executor import PlanExecutor, request_step_id, step_to_action, step_to_request
from core.planning.planner import BoundedPlanner
from core.planning.session import InvestigationPlan
from domain import PlanGoal, PlanStep


class PlanExecutorTests(unittest.TestCase):
    def _plan(self):
        return BoundedPlanner().plan(PlanGoal(anchors={"stack_symbols": ["Foo::bar"], "fields": ["m_x"]}))

    def test_dependencies_gate_readiness(self):
        executor = PlanExecutor.from_plan(self._plan())
        ready = [step.step_id for step in executor.ready_steps()]
        self.assertIn("locate:Foo::bar", ready)
        self.assertNotIn("find_callers:Foo::bar", ready)
        executor.record("locate:Foo::bar", success=True)
        self.assertIn("find_callers:Foo::bar", [s.step_id for s in executor.ready_steps()])

    def test_failed_upstream_still_releases_downstream(self):
        executor = PlanExecutor.from_plan(self._plan(), max_failures=2)
        executor.record("locate:Foo::bar", success=False)
        self.assertEqual(executor.states["locate:Foo::bar"].status, "pending")
        executor.record("locate:Foo::bar", success=False)
        self.assertEqual(executor.states["locate:Foo::bar"].status, "failed")
        self.assertIn("find_callers:Foo::bar", [s.step_id for s in executor.ready_steps()])

    def test_execute_runs_in_topological_order_within_budget(self):
        executor = PlanExecutor.from_plan(self._plan())
        seen = []
        executor.execute(lambda step: seen.append(step.step_id) or {"success": True}, budget=3)
        self.assertEqual(seen[0], "locate:Foo::bar")
        self.assertEqual(len(seen), 3)
        executor.execute(lambda step: seen.append(step.step_id) or {"success": True}, budget=10)
        self.assertTrue(executor.finished)
        self.assertEqual(executor.to_dict()["counts"]["done"], len(executor.order))

    def test_reconcile_maps_context_requests_to_steps(self):
        executor = PlanExecutor.from_plan(self._plan())
        request = step_to_request(executor.states["locate:Foo::bar"].step)
        self.assertEqual(request_step_id(request), "locate:Foo::bar")
        matched = executor.reconcile([{"request": request, "success": True}], round_index=1)
        self.assertEqual(matched, ["locate:Foo::bar"])
        self.assertEqual(executor.states["locate:Foo::bar"].round_index, 1)

    def test_steps_have_uniform_action_protocol(self):
        """上下文步骤和验证步骤都能映射到统一动作协议。"""
        locate = step_to_action(PlanStep("locate", "Foo::bar"))
        verify = step_to_action(PlanStep("verify", "build"))
        self.assertEqual(locate.name, "context.function")
        self.assertEqual(verify.name, "verification.run")
        self.assertTrue(verify.requires_approval)

    def test_replan_only_adds_new_steps(self):
        planner = BoundedPlanner()
        executor = PlanExecutor.from_plan(self._plan())
        before = len(executor.order)
        self.assertEqual(executor.replan(planner, PlanGoal(anchors={"stack_symbols": ["Foo::bar"]})), [])
        added = executor.replan(planner, PlanGoal(anchors={"candidates": [{"file": "src/a.cpp"}]}))
        self.assertEqual(added, ["read_candidate:src/a.cpp"])
        self.assertEqual(len(executor.order), before + 1)
        self.assertEqual(executor.replans, 1)

    def test_step_budget_is_hard_cap(self):
        executor = PlanExecutor(max_steps=2)
        executor.add_steps([PlanStep("locate", f"f{i}") for i in range(5)])
        self.assertEqual(len(executor.order), 2)


class InvestigationPlanTests(unittest.TestCase):
    def test_start_suggests_ready_requests(self):
        plan = InvestigationPlan()
        steps = plan.start({"stack_symbols": ["Session::onCallback"], "problem_types": ["uaf"]})
        self.assertEqual([s.kind for s in steps], ["locate"])
        self.assertEqual(plan.suggestions()[0]["request"]["type"], "function")

    def test_observe_advances_and_replans(self):
        plan = InvestigationPlan()
        plan.start({"stack_symbols": ["Foo::bar"]})
        request = step_to_request(plan.next_steps()[0])
        nxt = plan.observe([{"request": request, "success": True}], round_index=1,
                           candidates=[{"file": "src/foo.cpp"}])
        kinds = {s.kind for s in nxt}
        self.assertTrue({"find_callers", "find_references", "read_candidate"} <= kinds)
        self.assertEqual(plan.to_dict()["counts"]["done"], 1)

    def test_run_ready_uses_context_request_runner(self):
        plan = InvestigationPlan()
        plan.start({"stack_symbols": ["Foo::bar"]})
        calls = []
        plan.run_ready(lambda req: calls.append(req["type"]) or {"success": True}, budget=5)
        self.assertEqual(calls[0], "function")
        self.assertIn("callers", calls)


class ContextEnginePlanTests(unittest.TestCase):
    def test_engine_reconciles_plan_after_resolution(self):
        plan = InvestigationPlan()
        engine = ContextEngine(ContextEngineConfig(), ContextResolverRegistry(), investigation_plan=plan)
        engine.session.repo_map["investigation_anchors"] = {"stack_symbols": ["Foo::bar"]}
        plan.start({"stack_symbols": ["Foo::bar"]})
        engine.sync_plan()
        self.assertEqual(engine.session.repo_map["investigation_plan"][0]["kind"], "locate")
        request = step_to_request(plan.next_steps()[0])
        engine.update_investigation({}, round_index=1, resolved=[{"request": request, "success": True}])
        session = engine.session.to_dict()
        self.assertEqual(session["plan_execution"]["counts"]["done"], 1)
        kinds = [item["kind"] for item in session["repo_map"]["investigation_plan"]]
        self.assertIn("find_callers", kinds)

    def test_hypothesis_update_refreshes_repository_candidates(self):
        retriever = Mock()
        retriever.retrieve.return_value = [{"file": "src/lifetime.cpp", "line_start": 9, "score": 0.9}]
        engine = ContextEngine(ContextEngineConfig(), ContextResolverRegistry(), evidence_retriever=retriever)
        engine.session.repo_map["investigation_anchors"] = {"stack_symbols": ["Foo::bar"]}
        engine.update_investigation({"hypotheses": [{"id": "h1", "statement": "lifetime issue"}]}, round_index=1)
        self.assertTrue(engine.session.repo_map["retrieval_candidates"])
        self.assertTrue(retriever.retrieve.called)


if __name__ == "__main__":
    unittest.main()
