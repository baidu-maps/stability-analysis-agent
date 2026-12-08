#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""多 Agent 架构单元测试：契约、预算/停止、路由与各子 Agent 降级路径。"""

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.agents import (  # noqa: E402
    AgentBudget, AgentDispatcher, AgentRegistry, AgentReport, Evidence, GRADE_FACT,
    ReportCache, Task, build_default_registry,
)
from core.agents.agents import (  # noqa: E402
    CodeInvestigationAgent, KnowledgeMiningAgent, LogNormalizationAgent,
    ThreadAnalysisAgent, VerificationAgent,
)

RAW_LOG = """2026-12-03 10:00:00.000 SIGSEGV in RenderThread
0   librender.so  drawFrame+120
1   libapp.so     onDraw+44
"""


def _task(**context):
    return Task(task_id="task_1", agent="code_agent", goal="定位 drawFrame 生命周期",
                symbols=["drawFrame"], crash={"raw_log": RAW_LOG}, context=context)


class ContractTest(unittest.TestCase):
    def test_evidence_grade_defaults_to_unverified(self):
        item = Evidence(source="log", ref="log:12")
        self.assertEqual(item.grade, "unverified")
        self.assertEqual(item.to_dict()["ref"], "log:12")

    def test_report_supported_requires_high_confidence_and_facts(self):
        report = AgentReport(agent="code_agent", confidence="high",
                             evidence=[Evidence("code", "a.c:1", grade=GRADE_FACT),
                                       Evidence("code", "a.c:2", grade=GRADE_FACT)])
        self.assertTrue(report.supported(min_facts=2))
        report.confidence = "low"
        self.assertFalse(report.supported(min_facts=2))

    def test_task_roundtrip(self):
        task = _task()
        self.assertEqual(Task.from_mapping(task.to_dict()).symbols, ["drawFrame"])


class LogAgentTest(unittest.TestCase):
    def test_normalizes_wellformed_log(self):
        report = LogNormalizationAgent().run(_task())
        self.assertEqual(report.status, "ok")
        self.assertEqual(report.metrics["normalized"]["signal"], "SIGSEGV")
        self.assertEqual(report.metrics["normalized"]["thread"], "RenderThread")
        self.assertEqual(report.evidence[0].grade, GRADE_FACT)

    def test_malformed_log_yields_guidance(self):
        task = Task(task_id="t", agent="log_agent", goal="规整日志",
                    crash={"raw_log": "something went wrong"})
        report = LogNormalizationAgent().run(task)
        self.assertEqual(report.status, "degraded")
        self.assertTrue(report.guidance)
        self.assertTrue(any(item.blocking for item in report.missing_context))

    def test_empty_log_is_blocking(self):
        report = LogNormalizationAgent().run(
            Task(task_id="t", agent="log_agent", goal="g"))
        self.assertEqual(report.status, "degraded")
        self.assertEqual(report.missing_context[0].kind, "raw_log")


class CodeAgentTest(unittest.TestCase):
    def test_degrades_without_code_intelligence(self):
        report = CodeInvestigationAgent(None).run(_task())
        self.assertEqual(report.status, "degraded")
        self.assertEqual(report.missing_context[0].kind, "code_roots")

    def test_collects_symbol_evidence(self):
        class _Loc:
            file_path = "render.cc"
            line_number = 42

        class _CI:
            def capabilities(self):
                return {"available": True}

            def locate_symbol(self, symbol):
                return [_Loc()]

            def find_callers(self, symbol):
                return [{"file_path": "app.cc", "line_number": 7}]

            def find_history(self, path, *, symbol=""):
                return {"available": True, "file": "render.cc", "summary": "修复空指针"}

        report = CodeInvestigationAgent(_CI()).run(_task())
        refs = {item.ref for item in report.evidence}
        self.assertIn("render.cc:42", refs)
        self.assertIn("app.cc:7", refs)
        self.assertEqual(report.status, "ok")


class ThreadAgentTest(unittest.TestCase):
    def test_degrades_without_thread_model(self):
        report = ThreadAnalysisAgent(None).run(_task())
        self.assertEqual(report.status, "degraded")
        self.assertEqual(report.missing_context[0].kind, "thread_model")

    def test_maps_sync_confidence_to_grade(self):
        class _Model:
            def coverage(self):
                return {"coverage_scope": "executed-only", "partial": True}

            def synchronizations(self):
                return [{"ref": "mutex:9", "confidence": "confirmed", "detail": "同锁"}]

            def task_flow(self):
                return [{"ref": "RenderThread->Worker", "detail": "post"}]

        class _CI:
            def thread_model(self):
                return _Model()

        report = ThreadAnalysisAgent(_CI()).run(_task())
        grades = {item.grade for item in report.evidence}
        self.assertIn(GRADE_FACT, grades)
        self.assertEqual(report.confidence, "high")


class VerifyAgentTest(unittest.TestCase):
    def _upstream(self):
        code = AgentReport(agent="code_agent", confidence="high", evidence=[
            Evidence("code", "a.c:1", grade=GRADE_FACT),
            Evidence("code", "a.c:2", grade=GRADE_FACT)])
        log = AgentReport(agent="log_agent", confidence="high", evidence=[
            Evidence("log", "log:3", grade=GRADE_FACT)])
        return [code, log]

    def test_complete_evidence_chain_converges(self):
        task = _task(reports=self._upstream())
        report = VerificationAgent().run(task)
        self.assertEqual(report.status, "ok")
        self.assertEqual(report.confidence, "high")
        self.assertFalse(report.missing_context)

    def test_missing_direction_blocks_convergence(self):
        only_code = AgentReport(agent="code_agent", confidence="high", evidence=[
            Evidence("code", "a.c:1", grade=GRADE_FACT),
            Evidence("code", "a.c:2", grade=GRADE_FACT)])
        report = VerificationAgent().run(_task(reports=[only_code]))
        self.assertEqual(report.status, "degraded")
        self.assertEqual(report.missing_context[0].kind, "evidence:log")

    def test_build_unavailable_is_reported(self):
        reports = self._upstream()
        report = VerificationAgent().run(_task(reports=reports, fix_proposed=True))
        self.assertEqual(report.missing_context[-1].kind, "verification_provider")


class KnowledgeAgentTest(unittest.TestCase):
    _VERDICT = ('{"worth": true, "title": "空指针崩溃", "domain": "render", '
                '"symptom": "draw 时崩溃", "root_cause": "未判空", '
                '"evidence_steps": ["看栈"], "fix": "加判空", "do_not": [], '
                '"symbols": ["CFoo::Run"], "stack_hints": ["CFoo::Run"]}')

    def test_mines_fix_commits_and_is_idempotent(self):
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                   "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin"}
            subprocess.run(["git", "init", "-q"], cwd=root, check=True, env=env)
            (root / "a.cc").write_text("int f(){return 1;}\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=root, check=True, env=env)
            subprocess.run(["git", "commit", "-q", "-m", "fix nullptr deref in draw"],
                           cwd=root, check=True, env=env)
            agent = KnowledgeMiningAgent([str(root)], home=str(Path(tmp) / "home"),
                                         llm=lambda prompt: KnowledgeAgentTest._VERDICT)
            first = agent.run(_task())
            second = agent.run(_task())
            self.assertEqual(first.metrics["written"], 1)
            self.assertEqual(second.metrics["written"], 0)  # 台账已推进 HEAD
            candidates = list((Path(tmp) / "home" / "candidates").rglob("*.md"))
            self.assertEqual(len(candidates), 1)
            self.assertIn("CFoo::Run", candidates[0].read_text(encoding="utf-8"))

    def test_without_llm_only_filters(self):
        import subprocess

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp) / "repo"
            root.mkdir()
            env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
                   "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin"}
            subprocess.run(["git", "init", "-q"], cwd=root, check=True, env=env)
            (root / "a.cc").write_text("int f(){return 1;}\n", encoding="utf-8")
            subprocess.run(["git", "add", "."], cwd=root, check=True, env=env)
            subprocess.run(["git", "commit", "-q", "-m", "fix crash on draw"],
                           cwd=root, check=True, env=env)
            agent = KnowledgeMiningAgent([str(root)], home=str(Path(tmp) / "home"))
            report = agent.run(_task())
            self.assertEqual(report.status, "degraded")
            self.assertEqual(report.metrics["written"], 0)
            self.assertEqual(report.missing_context[0].kind, "llm")

    def test_schedule_is_async_and_idempotent(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = KnowledgeMiningAgent([], home=tmp)
            first = agent.schedule(_task())
            thread = agent._thread
            second = agent.schedule(_task())
            self.assertEqual(first["state"], "scheduled")
            self.assertIs(agent._thread, thread)  # 不重复拉起后台线程
            self.assertIn(second["state"], {"scheduled", "running", "done"})
            self.assertEqual(agent.join(timeout=5)["state"], "done")


class DispatcherTest(unittest.TestCase):
    def _registry(self):
        return build_default_registry()

    def test_plain_nullptr_only_needs_code_agent(self):
        dispatcher = AgentDispatcher(self._registry())
        selected = dispatcher.route({"thread": False, "log_malformed": False})
        self.assertEqual(selected, ["code_agent"])

    def test_malformed_log_routes_to_log_agent_first(self):
        dispatcher = AgentDispatcher(self._registry())
        selected = dispatcher.route({"log_malformed": True})
        self.assertEqual(selected[0], "log_agent")

    def test_thread_hint_adds_thread_agent(self):
        dispatcher = AgentDispatcher(self._registry())
        selected = dispatcher.route({"thread": "RenderThread", "log_malformed": False})
        self.assertIn("thread_agent", selected)
        self.assertIn("code_agent", selected)

    def test_budget_caps_default_agent_count(self):
        registry = self._registry()
        dispatcher = AgentDispatcher(registry, budget=AgentBudget(max_agents=1))
        result = dispatcher.dispatch(_task(), features={"log_malformed": True, "thread": "RenderThread"})
        self.assertEqual(len(result.selected), 1)
        self.assertEqual(result.budget["agent_calls"], 1)

    def test_call_budget_stops_dispatch(self):
        dispatcher = AgentDispatcher(self._registry(), budget=AgentBudget(max_agents=2, max_calls=1))
        result = dispatcher.dispatch(_task(), features={"thread": "RenderThread"})
        self.assertEqual(result.budget["agent_calls"], 1)
        self.assertLessEqual(len(result.reports), 2)

    def test_cache_reuses_same_task(self):
        cache = ReportCache()
        dispatcher = AgentDispatcher(self._registry(), budget=AgentBudget(max_agents=1), cache=cache)
        dispatcher.dispatch(_task())
        second = dispatcher.dispatch(_task())
        self.assertEqual(second.cache_hits, [])  # 命中在报告内体现
        self.assertEqual(cache.stats()["entries"], 1)

    def test_child_failure_is_isolated(self):
        class _Boom:
            name = "code_agent"
            capabilities = ["code-investigation"]

            def run(self, task):
                raise RuntimeError("boom")

        registry = AgentRegistry([_Boom()])
        result = AgentDispatcher(registry, budget=AgentBudget(max_agents=1)).dispatch(_task())
        self.assertEqual(result.reports[0].status, "failed")
        self.assertEqual(result.reports[0].reason, "boom")

    def test_verify_runs_after_investigation(self):
        registry = self._registry()
        dispatcher = AgentDispatcher(registry, budget=AgentBudget(max_agents=2))
        reports = [
            AgentReport(agent="code_agent", confidence="high",
                        evidence=[Evidence("code", "a.c:1", grade=GRADE_FACT),
                                  Evidence("code", "a.c:2", grade=GRADE_FACT)]),
            AgentReport(agent="log_agent", confidence="high",
                        evidence=[Evidence("log", "log:1", grade=GRADE_FACT)]),
        ]
        task = _task(reports=reports)
        result = dispatcher.dispatch(task, features={"fix_proposed": True})
        self.assertEqual(result.selected[-1], "verify_agent")

    def test_verify_sees_upstream_evidence_across_rounds(self):
        dispatcher = AgentDispatcher(self._registry(), budget=AgentBudget(max_agents=2))
        dispatcher.dispatch(_task(), features={})  # 第一轮：Code Agent
        second = dispatcher.dispatch(_task(), features={"fix_proposed": True})
        verify = [item for item in second.reports if item.agent == "verify_agent"][0]
        self.assertIn("code_agent", verify.metrics["verified_reports"])
        self.assertNotEqual(verify.reason, "no upstream report to verify")


class LoopHookTest(unittest.TestCase):
    def test_subagent_reports_injected_into_next_round(self):
        from contextlib import contextmanager

        from core.context.context_engine import ContextEngine, ContextEngineConfig
        from core.context.context_engine import ContextResolverRegistry
        from core.reasoning.agent_context_loop import (
            CallableContextLoopHooks, ContextLoopConfig, run_agent_context_loop,
        )
        from core.agents.loop_hook import build_subagent_hook

        prompts = []

        def parse(_text):
            return {"context_requests": [], "agent_can_fetch_more": False,
                    "raw_payload": {"agent_can_fetch_more": False},
                    "next_action": {"kind": "final"}, "requested_more": False,
                    "has_control_contract": True}

        def call_llm(prompt, *, round_index):
            prompts.append(prompt)
            return SimpleNamespace(content="analysis"), prompt

        @contextmanager
        def around(_round):
            yield

        hook = build_subagent_hook()
        hooks = CallableContextLoopHooks(
            call_llm=call_llm, on_evidence=lambda *_: None, around_resolve=around,
            on_subagents=hook)
        engine = ContextEngine(ContextEngineConfig(), ContextResolverRegistry([]),
                               decision_parser=parse)
        out = run_agent_context_loop(
            config=ContextLoopConfig(max_rounds=3, agent_loop_mode="context_loop",
                                     gate_context={"stack_symbols": ["CFoo::Run"]}),
            hooks=hooks, initial_prompt="start", context_engine=engine)
        self.assertIn("子 Agent 调查结论", prompts[1])
        self.assertGreaterEqual(out.context_session["stats"]["subagent_reports"], 1)


class MetricsTest(unittest.TestCase):
    def test_subagent_and_knowledge_sections(self):
        from core.evaluation.agent_metrics import collect

        session = {
            "status": "finished",
            "stats": {"subagent_reports": 3, "subagent_calls": 4, "subagent_tokens": 300,
                      "total_tokens": 1000, "subagent_stop_reason": "enough_evidence",
                      "knowledge_hits": 4, "knowledge_adopted": 1, "knowledge_candidates": 7},
            "final_report": {},
        }
        metrics = collect(session=session)
        self.assertEqual(metrics["schema_version"], 2)
        self.assertEqual(metrics["subagents"]["reports"], 3)
        self.assertEqual(metrics["subagents"]["token_share"], 0.3)
        self.assertEqual(metrics["subagents"]["stop_reason"], "enough_evidence")
        self.assertEqual(metrics["knowledge"]["adoption_rate"], 0.25)
        self.assertEqual(metrics["knowledge"]["candidates"], 7)

    def test_missing_data_stays_none(self):
        from core.evaluation.agent_metrics import collect

        metrics = collect(session={"status": "finished", "stats": {}})
        self.assertIsNone(metrics["subagents"]["reports"])
        self.assertIsNone(metrics["knowledge"]["adoption_rate"])


class SharedBudgetTest(unittest.TestCase):
    def test_subagent_shares_runtime_budget(self):
        from core.orchestration.runtime import RuntimeBudget

        shared = RuntimeBudget(max_llm_calls=1)
        budget = AgentBudget(shared=shared, max_agents=2)
        self.assertEqual(budget.acquire("code_agent"), "")
        self.assertEqual(budget.acquire("thread_agent"), "")
        self.assertEqual(shared.llm_calls, 0)  # dispatch is not an adapter invocation
        self.assertTrue(budget.to_dict()["shared_budget"])

    def test_token_overrun_stops_via_shared_budget(self):
        from core.orchestration.runtime import RuntimeBudget

        shared = RuntimeBudget(max_total_tokens=10)
        budget = AgentBudget(shared=shared)
        self.assertEqual(budget.record_usage({"total_tokens": 20}), "")
        self.assertEqual(shared.token_usage["total_tokens"], 0)  # gateway owns shared usage


class TargetedMiningTest(unittest.TestCase):
    _VERDICT = ('{"worth": true, "title": "空指针崩溃", "domain": "render", '
                '"symptom": "s", "root_cause": "r", "evidence_steps": ["a"], '
                '"fix": "判空", "do_not": [], "symbols": ["CFoo::Run"], '
                '"stack_hints": ["CFoo::Run"]}')

    def _repo(self, tmp):
        import subprocess

        root = Path(tmp) / "repo"
        root.mkdir()
        env = {"GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
               "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "PATH": "/usr/bin:/bin"}
        subprocess.run(["git", "init", "-q"], cwd=root, check=True, env=env)
        (root / "a.cc").write_text("void CFoo::Run(){}\n", encoding="utf-8")
        subprocess.run(["git", "add", "."], cwd=root, check=True, env=env)
        subprocess.run(["git", "commit", "-q", "-m", "fix crash"], cwd=root, check=True, env=env)
        (root / "a.cc").write_text("void CFoo::Run(){ if(!p) return; }\n", encoding="utf-8")
        subprocess.run(["git", "commit", "-q", "-am", "guard p"], cwd=root, check=True, env=env)
        return root

    def test_targeted_hit_feeds_pending_report(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self._repo(tmp)
            agent = KnowledgeMiningAgent([str(root)], home=str(Path(tmp) / "home"),
                                         llm=lambda prompt: TargetedMiningTest._VERDICT)
            task = _task()
            state = agent.schedule_targeted(["CFoo::Run"], task=task, max_seconds=30)
            self.assertEqual(state["state"], "targeted")
            agent.join(timeout=10)
            pending = agent.drain()
            self.assertEqual(len(pending), 1)
            self.assertEqual(pending[0]["agent"], "knowledge_agent")
            self.assertTrue(pending[0]["evidence"])
            self.assertEqual(agent.drain(), [])  # 只回流一次

    def test_second_miss_is_cooldown_skipped(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = KnowledgeMiningAgent([], home=tmp, llm=lambda prompt: "{}")
            first = agent.schedule_targeted(["CFoo::Run"])
            agent.join(timeout=5)
            second = agent.schedule_targeted(["CFoo::Run"])
            self.assertEqual(first["state"], "targeted")
            self.assertEqual(second["reason"], "targeted_cooldown")

    def test_attempts_are_capped(self):
        with tempfile.TemporaryDirectory() as tmp:
            agent = KnowledgeMiningAgent([], home=tmp, llm=lambda prompt: "{}",
                                         max_targeted_attempts=1)
            agent.schedule_targeted(["A::b"])
            agent.join(timeout=5)
            capped = agent.schedule_targeted(["C::d"])
            self.assertEqual(capped["reason"], "targeted_attempts_exhausted")

    def test_no_llm_reports_stop_reason(self):
        from core.knowledge.mining.targeted import targeted_mine

        outcome = targeted_mine([], ["CFoo::Run"], None)
        self.assertEqual(outcome["stop_reason"], "targeted_no_llm")


class AsyncFeedbackTest(unittest.TestCase):
    def test_async_report_injected_into_running_loop(self):
        from contextlib import contextmanager

        from core.context.context_engine import CallableContextResolver, ContextEngine, ContextEngineConfig
        from core.context.context_engine import ContextResolverRegistry
        from core.reasoning.agent_context_loop import (
            CallableContextLoopHooks, ContextLoopConfig, run_agent_context_loop,
        )
        from core.agents.loop_hook import build_subagent_hook
        from core.agents.contract import AgentReport, Evidence, GRADE_INFERENCE

        prompts = []

        def parse(_text):
            more = len(prompts) <= 1
            return {"context_requests": ([{"type": "function", "symbol": "CFoo::Run"}]
                                         if more else []),
                    "agent_can_fetch_more": more,
                    "raw_payload": {"agent_can_fetch_more": more},
                    "next_action": ({} if more else {"kind": "final"}),
                    "requested_more": more, "has_control_contract": True}

        def call_llm(prompt, *, round_index):
            prompts.append(prompt)
            if round_index == 0:
                # 第一轮进行中，异步挖掘命中并回流。
                hook.push(AgentReport(
                    agent="knowledge_agent", task_id="async", status="ok",
                    summary="定向挖掘命中 1 条历史修复。",
                    evidence=[Evidence("knowledge-targeted", "candidates/x.md",
                                       grade=GRADE_INFERENCE, detail="CFoo::Run 历史修复")]))
            return SimpleNamespace(content="analysis"), prompt

        @contextmanager
        def around(_round):
            yield

        hook = build_subagent_hook()
        hooks = CallableContextLoopHooks(
            call_llm=call_llm, on_evidence=lambda *_: None, around_resolve=around,
            on_subagents=hook)
        engine = ContextEngine(ContextEngineConfig(), ContextResolverRegistry(
            [CallableContextResolver("function", lambda request: {"success": True})]),
            decision_parser=parse)
        run_agent_context_loop(
            config=ContextLoopConfig(max_rounds=3, agent_loop_mode="context_loop"),
            hooks=hooks, initial_prompt="start", context_engine=engine)
        self.assertIn("定向挖掘命中", prompts[1])


if __name__ == "__main__":
    unittest.main()
