#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Evaluation 闭环契约：三层门禁、循环决策与 L1/L2 占位。"""

from __future__ import annotations

import unittest
from contextlib import contextmanager
from types import SimpleNamespace

from core.context.context_engine import (
    CallableContextResolver,
    ContextEngine,
    ContextEngineConfig,
    ContextResolverRegistry,
)
from core.evaluation import (
    EvalResult,
    EvaluationLoopController,
    EvaluationSubject,
    GateEvaluator,
    GateFinding,
    default_verification_evaluators,
    verification_summary,
)
from core.evaluation.gates import (
    ChangeScopeGate,
    ConfidenceConsistencyGate,
    FixMatchesDiagnosisGate,
    ForbiddenPatternGate,
    ReportStructureGate,
    RootCauseAnchorGate,
    problem_types_from_prepare,
    stack_symbols_from_prepare,
)
from core.reasoning.agent_context_loop import CallableContextLoopHooks, ContextLoopConfig, run_agent_context_loop

FINAL = '{"agent_can_fetch_more": false, "context_requests": [], "next_action": {"kind": "final"}}'


class _FixedGate:
    """按轮次返回预设结果的测试门禁。"""

    name = "fixed"
    layer = "response"

    def __init__(self, statuses, *, fixable=True, reason="r"):
        """statuses 为每次调用依次返回的状态。"""
        self.statuses = list(statuses)
        self.calls = 0
        self.fixable = fixable
        self.reason = reason

    def check(self, subject):
        """返回下一条预设结果。"""
        status = self.statuses[min(self.calls, len(self.statuses) - 1)]
        self.calls += 1
        return GateFinding(self.name, self.layer, status, reason=self.reason, feedback="补齐证据", fixable=self.fixable)


def _loop(texts, controller, *, max_rounds=4, mode="context_loop", gate_context=None):
    """用固定回复跑一遍多轮循环。"""
    calls = {"llm": 0, "prompts": []}

    def call_llm(prompt, *, round_index):
        calls["llm"] += 1
        calls["prompts"].append(prompt)
        return SimpleNamespace(content=texts[min(calls["llm"] - 1, len(texts) - 1)]), prompt

    def parse(_text):
        return {"context_requests": [], "agent_can_fetch_more": False, "raw_payload": {"agent_can_fetch_more": False},
                "next_action": {"kind": "final"}, "requested_more": False, "has_control_contract": True}

    @contextmanager
    def around(_round):
        yield

    hooks = CallableContextLoopHooks(call_llm=call_llm, on_evidence=lambda *_: None, around_resolve=around)
    registry = ContextResolverRegistry([CallableContextResolver("function", lambda r: {"success": True})])
    engine = ContextEngine(ContextEngineConfig(), registry, decision_parser=parse)
    out = run_agent_context_loop(
        config=ContextLoopConfig(max_rounds=max_rounds, agent_loop_mode=mode, evaluation=controller,
                                 gate_context=gate_context or {}),
        hooks=hooks, initial_prompt="start", context_engine=engine,
    )
    return out, calls


class GateUnitTests(unittest.TestCase):
    def test_skipped_never_counts_as_passed(self):
        summary = verification_summary([
            EvalResult([GateFinding("g", "response", "passed")], level="L0"),
            *[e.evaluate(EvaluationSubject("")) for e in default_verification_evaluators()],
        ])
        self.assertEqual(summary["levels"], {"L0": "passed", "L1": "skipped", "L2": "skipped"})
        self.assertEqual(summary["highest_passed_level"], "L0")

    def test_gate_exception_is_skipped_not_blocking(self):
        class Boom:
            name, layer = "boom", "change"

            def check(self, subject):
                raise RuntimeError("x")

        result = GateEvaluator([Boom()]).evaluate(EvaluationSubject("text"))
        self.assertTrue(result.passed)
        self.assertEqual(result.findings[0].reason, "gate_exception")

    def test_report_structure_only_when_contract_in_prompt(self):
        gate = ReportStructureGate()
        self.assertEqual(gate.check(EvaluationSubject("x", prompt="plain")).status, "skipped")
        failed = gate.check(EvaluationSubject("只有结论", prompt="### 2. 三级根因定位\n### 4. 置信度与证据等级"))
        self.assertEqual(failed.status, "failed")
        ok = gate.check(EvaluationSubject("根因… 证据链… 置信度：中", prompt="三级根因定位 置信度与证据等级"))
        self.assertTrue(ok.passed)

    def test_high_confidence_requires_evidence(self):
        gate = ConfidenceConsistencyGate()
        self.assertEqual(gate.check(EvaluationSubject("**整体置信度**：高。原因不明")).status, "failed")
        self.assertTrue(gate.check(EvaluationSubject("整体置信度：高【源码事实】`*p = 42;`")).passed)
        self.assertEqual(gate.check(EvaluationSubject("整体置信度：中")).status, "skipped")

    def test_root_cause_must_touch_stack(self):
        gate = RootCauseAnchorGate()
        subject = EvaluationSubject("根因在 Foo::bar", stack_symbols=["crash_nullptr()", "Foo::bar(int)"])
        self.assertTrue(gate.check(subject).passed)
        subject = EvaluationSubject("根因在别处", stack_symbols=["crash_nullptr()"])
        self.assertEqual(gate.check(subject).status, "failed")
        self.assertEqual(gate.check(EvaluationSubject("x", stack_symbols=["0x1234"])).status, "skipped")

    def test_fix_must_match_problem_type(self):
        gate = FixMatchesDiagnosisGate()
        guard_only = "### 修复代码\n```cpp\nvoid A::f() {\n  if (p == nullptr) return;\n  p->run();\n}\n```"
        uaf = EvaluationSubject(guard_only, next_action_kind="propose_fix", problem_types=["use_after_free"])
        self.assertEqual(gate.check(uaf).status, "failed")
        fixed = guard_only.replace("if (p == nullptr) return;", "auto s = weak.lock(); if (!s) return;")
        uaf_ok = EvaluationSubject(fixed, next_action_kind="propose_fix", problem_types=["uaf"])
        self.assertTrue(gate.check(uaf_ok).passed)
        npd = EvaluationSubject(guard_only, next_action_kind="propose_fix", problem_types=["null_pointer_dereference"])
        self.assertTrue(gate.check(npd).passed)
        self.assertEqual(gate.check(EvaluationSubject(guard_only, next_action_kind="propose_fix")).status, "skipped")

    def test_forbidden_patterns(self):
        gate = ForbiddenPatternGate()
        bad = "修复代码\n```cpp\nvoid f() {\n  try { run(); } catch (...) {}\n}\n```"
        self.assertEqual(gate.check(EvaluationSubject(bad)).status, "failed")
        good = "修复代码\n```cpp\nvoid f() {\n  if (!p) return;\n  run();\n}\n```"
        self.assertTrue(gate.check(EvaluationSubject(good)).passed)

    def test_change_scope_limits_lines(self):
        body = "\n".join(f"  x{i}();" for i in range(30))
        text = f"修复代码\n```cpp\nvoid f() {{\n{body}\n}}\n```"
        subject = EvaluationSubject(text, next_action_kind="propose_fix")
        self.assertEqual(ChangeScopeGate(max_fix_lines=10).check(subject).status, "failed")
        self.assertTrue(ChangeScopeGate(max_fix_lines=100).check(subject).passed)

    def test_prepare_helpers_only_trust_confident_diagnosis(self):
        prepare = {"crash_diagnosis": {
            "crash_classification": {"primary_pattern": "null_pointer_dereference", "confidence": 0.85},
            "stack_summary": {"crash_function": "crash_nullptr()", "top_frames": [{"function": "main"}]},
        }}
        self.assertEqual(problem_types_from_prepare(prepare), ["null_pointer_dereference"])
        self.assertEqual(stack_symbols_from_prepare(prepare), ["crash_nullptr()", "main"])
        prepare["crash_diagnosis"]["crash_classification"]["confidence"] = 0.3
        self.assertEqual(problem_types_from_prepare(prepare), [])


class EvaluationLoopTests(unittest.TestCase):
    def test_controller_decisions(self):
        controller = EvaluationLoopController(GateEvaluator([_FixedGate(["failed", "passed"])]))
        self.assertEqual(controller.evaluate(EvaluationSubject("a"), rounds_left=2).action, "revise")
        self.assertEqual(controller.evaluate(EvaluationSubject("b"), rounds_left=1).action, "accept")
        self.assertEqual(controller.summary()["status"], "passed")

    def test_repeated_same_failure_stops_early(self):
        controller = EvaluationLoopController(GateEvaluator([_FixedGate(["failed"])]))
        out, calls = _loop([FINAL], controller, max_rounds=6)
        self.assertEqual(calls["llm"], 2)
        self.assertEqual(out.evaluation["status"], "failed")
        self.assertEqual(out.evaluation["stop_reason"], "repeated_failure")
        self.assertEqual(out.context_session["status"], "degraded")

    def test_unfixable_failure_stops_without_spending_rounds(self):
        controller = EvaluationLoopController(GateEvaluator([_FixedGate(["failed"], fixable=False)]))
        out, calls = _loop([FINAL], controller, max_rounds=6)
        self.assertEqual(calls["llm"], 1)
        self.assertEqual(out.evaluation["stop_reason"], "unfixable")

    def test_failure_feedback_reaches_next_round_then_accepts(self):
        controller = EvaluationLoopController(GateEvaluator([_FixedGate(["failed", "passed"])]))
        out, calls = _loop(["first " + FINAL, "second " + FINAL], controller, max_rounds=4)
        self.assertEqual(calls["llm"], 2)
        self.assertIn("门禁未通过", calls["prompts"][1])
        self.assertIn("补齐证据", calls["prompts"][1])
        self.assertTrue(out.analysis_text.startswith("second"))
        self.assertEqual(out.evaluation["status"], "passed")

    def test_round_limit_stops_with_last_answer(self):
        controller = EvaluationLoopController(GateEvaluator([_FixedGate(["failed"], reason="a")]), repeat_limit=9)
        out, calls = _loop(["r1 " + FINAL, "r2 " + FINAL], controller, max_rounds=2)
        self.assertEqual(calls["llm"], 2)
        self.assertTrue(out.analysis_text.startswith("r2"))
        self.assertEqual(out.evaluation["stop_reason"], "max_rounds")

    def test_single_mode_evaluates_without_retry(self):
        controller = EvaluationLoopController(GateEvaluator([_FixedGate(["failed"])]))
        out, calls = _loop([FINAL], controller, mode="single")
        self.assertEqual(calls["llm"], 1)
        self.assertEqual(out.evaluation["status"], "failed")

    def test_failed_gates_block_repair_pipeline(self):
        from core.services.repair_pipeline import should_run_repair_pipeline

        advisory = {"status": "success", "evaluation_gates": {"status": "failed", "blocks_apply": False}}
        self.assertTrue(should_run_repair_pipeline(apply_ai_fixes=True, result=advisory, scope="full"))
        result = {"status": "success", "evaluation_gates": {"status": "failed", "blocks_apply": True}}
        self.assertFalse(should_run_repair_pipeline(apply_ai_fixes=True, result=result, scope="full"))
        self.assertEqual(result["metadata"]["no_fix_reason"], "evaluation_gates_failed")


if __name__ == "__main__":
    unittest.main()
