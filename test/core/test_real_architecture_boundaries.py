"""Offline boundary tests using real facades, not mocked workflow internals."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from concurrent.futures import ThreadPoolExecutor
import subprocess
import os
import threading
import sys

from core.agents.agents.code_agent import CodeInvestigationAgent
from core.agents.agents.thread_agent import ThreadAnalysisAgent
from core.agents.agents.verify_agent import VerificationAgent
from core.agents.agents.knowledge_agent import KnowledgeMiningAgent
from core.agents.base import AgentRegistry
from core.agents.budget import AgentBudget
from core.agents.contract import Task, AgentReport, Evidence
from core.agents.dispatcher import AgentDispatcher, RouteRule
from core.agents.loop_hook import build_subagent_hook
from core.intelligence.code_intelligence import CodeIntelligence
from core.orchestration.runtime import RunTrace, RuntimeBudget
from core.orchestration.workflow import WorkflowContext
from core.programming.verification_provider import CompileCommandsProvider
from core.reasoning.analyze_pipeline import run_analyze_context_loop, build_history_summarizer
from core.reasoning.analyze_llm import call_analyze_llm_with_retries

ROOT = Path(__file__).resolve().parents[2]


class OfflineAdapter:
    provider = "offline"
    model = "boundary"

    def __init__(self, replies=None):
        self.calls = []
        self.replies = list(replies or ['{"hypotheses":[]}'])

    def chat(self, messages, **kwargs):
        self.calls.append((messages, kwargs))
        return SimpleNamespace(content=self.replies[min(len(self.calls) - 1, len(self.replies) - 1)],
                               usage={"total_tokens": 3}, metadata={})


class RealArchitectureBoundaries(unittest.TestCase):
    def test_llm_review_validates_refs_and_never_adds_fact(self):
        payload = json.dumps({
            "contradictions": [{"detail": "日志和实现不一致", "evidence_refs": ["log:1", "code:2"]}],
            "missing_context": [],
            "refutation_tasks": [{"hypothesis_id": "h", "goal": "观测回调时序",
                                  "evidence_refs": ["code:2"]}]})
        context = WorkflowContext(OfflineAdapter([payload]), None, {})
        reviewer = VerificationAgent(llm=lambda p: context.call_llm(p).content)
        upstream = AgentReport("code_agent", "t", evidence=[
            Evidence("log", "log:1", "signal", "fact", "h"),
            Evidence("code", "code:2", "source", "fact", "h")])
        task = Task("v", "verify_agent", "challenge", hypothesis_id="h", context={
            "reports": [upstream.to_dict()], "hypotheses": [
                {"id": "h", "statement": "null", "refutation": "p is live"}]})
        report = reviewer.run(task)
        self.assertEqual(report.metrics["challenge_status"], "completed")
        self.assertEqual(len(report.contradictions), 1)
        self.assertEqual(len(report.evidence), 2)
        self.assertEqual(report.status, "degraded")
        self.assertEqual(context.trace.budget.llm_calls, 1)
        context.llm.replies = ['{"contradictions":[{"detail":"fake","evidence_refs":["unknown","code:2"]}]}']
        rejected = reviewer.run(task)
        self.assertFalse(rejected.contradictions)
        self.assertEqual(rejected.metrics["rejected_challenges"], 1)

    def test_review_rejects_model_authority_and_malformed_schema(self):
        upstream = AgentReport("code_agent", "t", evidence=[
            Evidence("log", "log:1", "signal", "fact", "h")])
        task = Task("v", "verify_agent", "review", hypothesis_id="h", context={
            "reports": [upstream.to_dict()], "hypotheses": [{"id": "h"}]})
        for payload in [
            {"contradictions": {}, "missing_context": [], "refutation_tasks": []},
            {"facts": [{"source": "code", "ref": "fake"}], "status": "ok", "authorized": True},
            {"contradictions": [], "missing_context": [], "refutation_tasks": []},
        ]:
            context = WorkflowContext(OfflineAdapter([json.dumps(payload)]), None, {})
            result = VerificationAgent(llm=lambda p: context.call_llm(p).content).run(task)
            self.assertEqual(result.status, "degraded")
            self.assertNotEqual(result.confidence, "high")
            self.assertEqual(len(result.evidence), 1)

    def test_repair_facade_delegates_actual_executor_and_rebinds_run_budget(self):
        from core.agents.agents.repair_agent import RepairAgent
        from core.programming import ProgrammingExecutor
        from core.services.repair_pipeline import RepairPipelineResult
        from core.orchestration.llm_gateway import budgeted_adapter
        actual = OfflineAdapter()
        old = RunTrace()
        run = RunTrace(budget=RuntimeBudget(max_llm_calls=1))
        received = []
        def backend(**kwargs):
            received.append(kwargs)
            kwargs["llm_adapter"].chat([{"role": "user", "content": "diagnose"}])
            return RepairPipelineResult()
        executor = ProgrammingExecutor(backend=backend)
        agent = RepairAgent(executor, trace=run)
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            result = agent.execute(result={}, code_roots=[], report_dir=Path(temp), run_id="r",
                                   verification_config={}, policy="unchanged-policy",
                                   llm_adapter=budgeted_adapter(actual, trace=old))
        self.assertEqual(len(received), 1)
        self.assertEqual(received[0]["policy"], "unchanged-policy")
        self.assertEqual(run.budget.llm_calls, 1)
        self.assertEqual(old.budget.llm_calls, 0)
        self.assertEqual(result["verification"]["status"], "skipped")
        self.assertIsNone(executor._pending_context)

    def test_review_real_adapter_and_repair_stream(self):
        from core.orchestration.llm.llm_adapter import DirectLLMAdapter
        from core.orchestration.llm_gateway import budgeted_adapter
        calls = []
        class Client:
            def __init__(self):
                self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))
            def with_options(self, **kwargs):
                self.options = kwargs
                return self
            def create(self, **kwargs):
                calls.append(kwargs)
                if kwargs.get("stream"):
                    return iter([
                        SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="first", tool_calls=[]))]),
                        SimpleNamespace(choices=[SimpleNamespace(delta=SimpleNamespace(content="last", tool_calls=[]))],
                                        usage=SimpleNamespace(prompt_tokens=2, completion_tokens=4))])
                return SimpleNamespace(choices=[SimpleNamespace(message=SimpleNamespace(
                    content='{"contradictions":[],"missing_context":[],"refutation_tasks":[]}',
                    tool_calls=[]))], usage=SimpleNamespace(prompt_tokens=2, completion_tokens=4))
        adapter = DirectLLMAdapter.__new__(DirectLLMAdapter)
        adapter.client = Client()
        adapter._request_format = ""
        adapter._use_stream = False
        adapter.model = "offline"
        adapter.timeout = 180
        adapter.temperature = 0
        adapter.max_tokens = 100
        adapter.config = {}
        trace = RunTrace(budget=RuntimeBudget(max_llm_calls=3, max_total_seconds=10))
        wrapped = budgeted_adapter(adapter, trace=trace)
        report = VerificationAgent(llm=lambda p: wrapped.invoke(p).content).run(
            Task("v", "verify_agent", "review", context={"evidence_review_llm": True,
                 "reports": [AgentReport("code_agent", "t", evidence=[
                     Evidence("log", "log:1", "signal", "fact"),
                     Evidence("code", "code:1", "source", "fact")]).to_dict()]}))
        self.assertEqual(report.status, "ok")
        self.assertLessEqual(calls[0]["timeout"], 10)
        stream = wrapped.stream([{"role": "user", "content": "repair"}])
        self.assertEqual(trace.budget.llm_calls, 1)  # lazy, not charged before iteration
        self.assertEqual("".join(stream), "firstlast")
        self.assertEqual(trace.budget.llm_calls, 2)
        self.assertEqual(trace.budget.token_usage["total_tokens"], 12)
        self.assertEqual(adapter.client.options, {"max_retries": 0})
        self.assertEqual(trace.events[-1]["usage_basis"], "reported")
        adapter._use_stream = True
        self.assertEqual(wrapped.chat([{"role": "user", "content": "repair"}]).content, "firstlast")
        self.assertEqual(trace.budget.llm_calls, 3)

    def test_lang_stack_stream_keeps_callback_out_of_transport(self):
        try:
            import langchain_core.messages
        except ImportError:
            self.skipTest("optional langchain_core not installed")
        from core.orchestration.llm.llm_adapter import LangChainLLMAdapter, LangGraphLLMAdapter
        from core.orchestration.llm_gateway import budgeted_adapter
        calls = []
        class Model:
            def stream(self, messages, **kwargs):
                calls.append(kwargs)
                yield SimpleNamespace(content="text", usage_metadata={
                    "input_tokens": 2, "output_tokens": 4, "total_tokens": 6})
        for cls in (LangChainLLMAdapter, LangGraphLLMAdapter):
            adapter = cls.__new__(cls)
            adapter.llm = Model()
            trace = RunTrace(budget=RuntimeBudget(max_total_seconds=10))
            self.assertEqual("".join(budgeted_adapter(adapter, trace=trace).stream(
                [{"role": "user", "content": "x"}])), "text")
            self.assertNotIn("_usage_callback", calls[-1])
            self.assertLessEqual(calls[-1]["timeout"], 10)
            self.assertEqual(trace.budget.token_usage["total_tokens"], 6)

    def test_partial_stream_is_charged(self):
        from core.orchestration.llm_gateway import budgeted_adapter
        class Streaming(OfflineAdapter):
            def stream(self, messages, **kwargs):
                yield "partial"
                yield "unconsumed"
        trace = RunTrace()
        stream = budgeted_adapter(Streaming(), trace=trace).stream([{"role": "user", "content": "x"}])
        next(stream)
        stream.close()
        self.assertEqual(trace.budget.llm_calls, 1)
        self.assertGreater(trace.budget.token_usage["total_tokens"], 0)
        self.assertEqual(trace.events[-1]["usage_basis"], "estimated_partial")

    def test_repair_proposal_and_existing_boundary_budget(self):
        from core.agents.agents.repair_agent import RepairAgent
        from core.services.repair_edit_loop import revise_fix_plan_with_llm
        from core.services.code_fixer import _chat_with_model_failover
        from core.orchestration.llm_gateway import budgeted_adapter
        trace = RunTrace(budget=RuntimeBudget(max_llm_calls=2))
        adapter = OfflineAdapter(['{"edits":[]}'])
        wrapped = budgeted_adapter(adapter, trace=trace)
        agent = RepairAgent(llm_adapter=wrapped)
        report = agent.run(Task("r", "repair_agent", "proposal"))
        self.assertEqual(report.metrics["execution"], "not_executed")
        revise_fix_plan_with_llm(llm_adapter=wrapped, overlay="diagnose", analysis_text="")
        self.assertEqual(trace.budget.llm_calls, 2)
        with self.assertRaises(RuntimeError):
            _chat_with_model_failover(wrapped, [{"role": "user", "content": "complete"}])
        self.assertEqual(len(adapter.calls), 2)
        with self.assertRaisesRegex(RuntimeError, "ProgrammingExecutor unavailable"):
            agent.execute()

    def test_git_actual_deadline_and_precancel(self):
        from core.knowledge.mining.repo_info import git, git_cancellation
        from core.orchestration.runtime import CancellationToken, CancelledError
        token = CancellationToken(deadline_sec=0.02)
        with git_cancellation(token), self.assertRaises(CancelledError):
            git(ROOT, "-c", "alias.pause=!python3 -c 'import time; time.sleep(0.2)'", "pause")
        self.assertTrue(token.cancel_requested)
        with git_cancellation(token), self.assertRaises(CancelledError):
            git(ROOT, "rev-parse", "HEAD")

    def test_http_deadline_and_usage_after_expiry(self):
        from core.orchestration.runtime import CancellationToken, CancelledError
        from core.orchestration.workflow import llm_cancellation
        class Expiring(OfflineAdapter):
            def chat(self, messages, **kwargs):
                response = super().chat(messages, **kwargs)
                token.cancel()
                return response
        context = WorkflowContext(Expiring(), None, {})
        token = CancellationToken(deadline_sec=2)
        with llm_cancellation(token), self.assertRaises(CancelledError):
            context.call_llm("x")
        self.assertLessEqual(context.llm.calls[0][1]["timeout"], 2)
        self.assertEqual(context.trace.budget.token_usage["total_tokens"], 3)

    def test_input_understanding_precedes_model_and_reuses_parser(self):
        from core.reasoning.analyze_pipeline import build_analyze_context_loop_hooks
        context = WorkflowContext(OfflineAdapter(), None, {})
        hooks = build_analyze_context_loop_hooks(
            context, {"input_understanding": True},
            prepare={"parse_result": {"signal": "SIGSEGV"}})
        reports = hooks.on_subagents.drain()
        self.assertEqual(reports[0]["agent"], "log_agent")
        self.assertEqual(reports[0]["status"], "ok")
        self.assertEqual(context.llm.calls, [])
        self.assertTrue(context.evidence.items())
        hooks.on_subagents.close()
    def test_real_memory_lookup_distinguishes_miss_and_unavailable(self):
        from core.context.context_observation_resolver import MemoryPatternResolver
        from core.knowledge.home import use_knowledge_home
        with tempfile.TemporaryDirectory(dir=ROOT) as temp, use_knowledge_home(Path(temp)):
            request = {"type": "memory_pattern", "symbol": "never_seen_function"}
            result = MemoryPatternResolver(prepare={}, problem={}, code_roots=[]).resolve(request)
            self.assertEqual(result["lookup_status"], "miss")
            self.assertTrue(result["knowledge_miss"])
            unavailable = MemoryPatternResolver(
                prepare={}, problem={"enable_domain_knowledge": False}, code_roots=[]).resolve(request)
            self.assertEqual(unavailable["lookup_status"], "unavailable")
            self.assertFalse(unavailable["knowledge_miss"])
    def test_cli_main_parse_only_without_local_config_or_network(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            env = {"PATH": os.environ.get("PATH", ""), "HOME": temp,
                   "STABILITY_AGENT_CONFIG_DIR": temp, "STABILITY_AGENT_REPORT_DIR": temp,
                   "STABILITY_AGENT_KNOWLEDGE_HOME": temp, "XDG_CACHE_HOME": temp,
                   "HF_HUB_OFFLINE": "1", "TRANSFORMERS_OFFLINE": "1",
                   "PYTHONDONTWRITEBYTECODE": "1"}
            proc = subprocess.run([
                sys.executable, "-B", str(ROOT / "cli" / "main.py"),
                "--crash-log-file", str(ROOT / "examples/crash_cases/demo_basic/logs/mac/NullPtr_SIGSEGV_2026-04-08_10-43-08.crash"),
                "--scope", "parse_log_only"], cwd=ROOT, env=env,
                capture_output=True, text=True, timeout=30)
            self.assertEqual(proc.returncode, 0, proc.stdout[-1500:] + proc.stderr[-1500:])
            self.assertTrue(list(Path(temp).rglob("01_crash_log_parser.json")))
            traces = list(Path(temp).rglob("00_runtime_trace.json"))
            for trace in traces:
                self.assertEqual(json.loads(trace.read_text())["budget"]["llm_calls"], 0)
    def test_executor_transfers_actual_run_capabilities(self):
        from core.orchestration.config import SystemConfig
        from core.orchestration.executor import ConfigDrivenExecutor
        from core.orchestration.registry import ToolAndWorkflowRegistry
        from domain import RunContext
        from core.programming import ProgrammingExecutor
        executor = ConfigDrivenExecutor(ToolAndWorkflowRegistry(), SystemConfig(),
                                        llm_adapter=OfflineAdapter())
        ci = CodeIntelligence([])
        programming = ProgrammingExecutor()
        executor.current_run = RunContext("real", code_intelligence=ci,
                                          programming_executor=programming)
        class Workflow:
            def validate_problem(self, problem):
                return True, None
            def solve(self, problem, context):
                self.context = context
                return {"status": "success"}
        workflow = Workflow()
        executor._workflow_instances["boundary"] = workflow
        executor.execute_workflow("boundary", {})
        self.assertIs(workflow.context.code_intelligence, ci)
        self.assertIs(workflow.context.programming_executor, programming)
        executor.call_llm("direct")
        self.assertEqual(workflow.context.trace.budget.llm_calls, 1)

    def test_real_retry_is_counted_and_budget_not_retried(self):
        class Truncated(OfflineAdapter):
            def chat(self, messages, **kwargs):
                result = super().chat(messages, **kwargs)
                result.metadata = {"stop_reason": "max_tokens" if len(self.calls) == 1 else "end_turn"}
                return result
        adapter = Truncated(["short", "complete"])
        context = WorkflowContext(adapter, None, {}, trace=RunTrace(budget=RuntimeBudget(max_llm_calls=2)))
        call_analyze_llm_with_retries(context, "prompt", {})
        self.assertEqual(len(adapter.calls), 2)
        self.assertEqual(context.trace.budget.llm_calls, 2)
        self.assertEqual(context.trace.budget.token_usage["total_tokens"], 6)
        with self.assertRaisesRegex(RuntimeError, "budget exceeded"):
            call_analyze_llm_with_retries(context, "prompt", {})
        self.assertEqual(len(adapter.calls), 2)

    def test_thread_local_knowledge_home(self):
        from core.knowledge.home import use_knowledge_home, knowledge_home
        barrier = threading.Barrier(2)
        def read_home(value):
            with use_knowledge_home(ROOT / value):
                barrier.wait()
                return knowledge_home()
        with ThreadPoolExecutor(max_workers=2) as pool:
            futures = [pool.submit(read_home, name) for name in ("first", "second")]
            self.assertEqual([f.result() for f in futures], [ROOT / "first", ROOT / "second"])

    def test_real_targeted_git_mining_uses_current_budgeted_adapter(self):
        verdict = json.dumps({"worth": True, "title": "guard", "domain": "render",
                              "symptom": "s", "root_cause": "r", "evidence_steps": ["a"],
                              "fix": "guard", "do_not": [], "symbols": ["CFoo::Run"],
                              "stack_hints": ["CFoo::Run"]})
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            repo = Path(temp) / "repo"
            repo.mkdir()
            env = {**os.environ, "GIT_AUTHOR_NAME": "test", "GIT_AUTHOR_EMAIL": "test@example.invalid",
                   "GIT_COMMITTER_NAME": "test", "GIT_COMMITTER_EMAIL": "test@example.invalid"}
            for args in (["init", "-q"],):
                subprocess.run(["git", *args], cwd=repo, env=env, check=True)
            (repo / "a.cc").write_text("void CFoo::Run(){ if(!p) return; }\n")
            subprocess.run(["git", "add", "."], cwd=repo, env=env, check=True)
            subprocess.run(["git", "commit", "-qm", "guard"], cwd=repo, env=env, check=True)
            context = WorkflowContext(OfflineAdapter([verdict]), None, {}, trace=RunTrace(
                budget=RuntimeBudget(max_llm_calls=3)))
            from core.reasoning.analyze_pipeline import build_analyze_context_loop_hooks
            hooks = build_analyze_context_loop_hooks(
                context, {"knowledge_home": str(Path(temp) / "knowledge")},
                prepare={"code_roots": [str(repo)]}, trace=context.trace)
            hook = hooks.on_subagents
            knowledge = hook.dispatcher._registry.get("knowledge_agent")
            hook.on_knowledge_miss("CFoo::Run")
            knowledge.join(timeout=3)
            reports = hook.drain()
            self.assertEqual(len(reports), 1)
            self.assertEqual(reports[0]["metrics"]["lookup_status"], "hit")
            self.assertEqual(context.trace.budget.llm_calls, len(context.llm.calls))
            self.assertGreater(context.trace.budget.llm_calls, 0)
            self.assertTrue(context.observations.items())
            self.assertTrue(context.evidence.items())
            hook.close()

    def test_real_llm_budget_and_usage_idempotence(self):
        trace = RunTrace(budget=RuntimeBudget(max_llm_calls=2))
        adapter = OfflineAdapter()
        context = WorkflowContext(adapter, None, {}, trace=trace)
        context.call_llm("one", count_against_budget=False, call_id="a")
        trace.emit_llm(call_id="a", token_usage={"total_tokens": 3})
        self.assertEqual(trace.budget.token_usage["total_tokens"], 3)
        with self.assertRaisesRegex(RuntimeError, "review reserve"):
            context.call_llm("reserved", reserve_llm_calls=1)
        context.call_llm("final")
        with self.assertRaises(RuntimeError):
            context.call_llm("blocked")
        self.assertEqual(len(adapter.calls), 2)
        self.assertEqual(trace.budget.llm_calls, 2)

    def test_atomic_parallel_admission(self):
        context = WorkflowContext(OfflineAdapter(), None, {},
                                  trace=RunTrace(budget=RuntimeBudget(max_llm_calls=1)))
        def invoke(_):
            try:
                context.call_llm("x")
                return True
            except RuntimeError:
                return False
        with ThreadPoolExecutor(max_workers=8) as pool:
            self.assertEqual(sum(pool.map(invoke, range(8))), 1)
        self.assertEqual(context.trace.budget.llm_calls, 1)

    def test_summary_is_an_actual_budgeted_call(self):
        context = WorkflowContext(OfflineAdapter(), None, {},
                                  trace=RunTrace(budget=RuntimeBudget(max_llm_calls=2)))
        build_history_summarizer(context, {"summarize_history": True})("old")
        self.assertEqual(context.trace.budget.llm_calls, 1)

    def test_real_code_and_thread_facades(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            path = Path(temp) / "worker.cpp"
            path.write_text("void work() {\n  std::mutex mutex;\n  mutex.lock();\n  PostTask(callback);\n}\n")
            ci = CodeIntelligence([temp])
            task = Task("real", "code_agent", "investigate", symbols=["work"],
                        hypothesis_id="h", context={"hypotheses": [{"statement": "race"}]})
            prompts = []
            code = CodeInvestigationAgent(ci, llm=lambda p: prompts.append(p) or '{"hypotheses":[]}').run(task)
            self.assertTrue(any(e.ref.startswith(str(path)) for e in code.evidence))
            self.assertTrue(any("std::mutex" in e.quote for e in code.evidence), code.to_dict())
            self.assertTrue(prompts)
            thread = ThreadAnalysisAgent(ci).run(task)
            self.assertIn("build", thread.metrics)
            self.assertIsInstance(thread.metrics["synchronizations"], dict)
            self.assertFalse(thread.contradictions)
            self.assertEqual(thread.metrics["coverage"]["coverage_scope"], "static-candidates")

    def test_database_does_not_execute_or_pass_build(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            (Path(temp) / "compile_commands.json").write_text("[]")
            provider = CompileCommandsProvider([temp])
            self.assertTrue(provider.capabilities()["database_available"])
            self.assertEqual(provider.build().status, "unavailable")
            report = VerificationAgent(provider).run(Task(
                "v", "verify_agent", "challenge", context={"fix_proposed": True, "reports": [
                    AgentReport("code_agent", "c", evidence=[
                        Evidence("log", "log:1", "signal", "fact"),
                        Evidence("code", "code:1", "definition", "fact")]).to_dict()]}))
            self.assertEqual(report.status, "degraded")
            self.assertNotEqual(report.confidence, "high")
            self.assertTrue(any(m.blocking for m in report.missing_context))

    def test_actual_agent_cache_identity_and_no_dispatch_llm_charge(self):
        registry = AgentRegistry([CodeInvestigationAgent(), ThreadAnalysisAgent()])
        budget = AgentBudget(shared=RuntimeBudget(max_llm_calls=1))
        dispatcher = AgentDispatcher(registry, budget=budget, rules=[
            RouteRule("code_agent", ""), RouteRule("thread_agent", "")])
        task = Task("t", "main", "investigate")
        reports = dispatcher.dispatch(task).reports
        self.assertEqual({r.agent for r in reports}, {"code_agent", "thread_agent"})
        count = budget.agent_calls
        dispatcher.dispatch(task)
        self.assertEqual(budget.agent_calls, count)
        self.assertEqual(budget.shared.llm_calls, 0)
        task.context["revision"] = "new"
        dispatcher.dispatch(task)
        self.assertGreater(budget.agent_calls, count)

    def test_single_knowledge_instance_and_real_pending_drain(self):
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            knowledge = KnowledgeMiningAgent([], home=temp)
            hook = build_subagent_hook(knowledge_agent=knowledge)
            self.assertIs(hook.dispatcher._registry.get("knowledge_agent"), knowledge)
            knowledge.schedule_targeted(["work"])
            knowledge.join(timeout=2)
            reports = hook.drain()
            self.assertEqual(len(reports), 1)
            self.assertEqual(reports[0]["metrics"]["lookup_status"], "unavailable")
            self.assertEqual(hook.drain(), [])
            hook.close()
            self.assertEqual(knowledge.schedule_targeted(["other"])["state"], "cancelled")

    def test_real_pipeline_entry_without_mocked_hooks(self):
        adapter = OfflineAdapter([json.dumps({
            "analysis": "No evidence available", "hypotheses": [],
            "context_requests": [], "next_action": {"kind": "insufficient_evidence"}
        })])
        context = WorkflowContext(adapter, None, {}, trace=RunTrace(
            budget=RuntimeBudget(max_llm_calls=2)))
        result = run_analyze_context_loop(
            context=context, prepare={"initial_prompt": "Investigate crash", "code_roots": []},
            problem={"scope": "full", "agent_loop": "context_loop", "max_agent_rounds": 1},
            trace=context.trace)
        self.assertTrue(result.analysis_text)
        self.assertEqual(len(adapter.calls), 1)
        self.assertEqual(context.trace.budget.llm_calls, 1)

    def test_final_pipeline_round_consumes_real_subagent_evidence(self):
        first = json.dumps({
            "analysis": "Need implementation", "hypotheses": [{"hypothesis_id": "h", "statement": "null"}],
            "context_requests": [{"type": "function", "symbol": "work", "reason": "read"}],
            "next_action": {"kind": "request_context"}, "agent_can_fetch_more": True,
            "requested_more": True})
        final = json.dumps({"analysis": "Insufficient runtime evidence", "context_requests": [],
                            "next_action": {"kind": "insufficient_evidence"}})
        class InvestigatingAdapter(OfflineAdapter):
            def chat(self, messages, **kwargs):
                result = super().chat(messages, **kwargs)
                result.content = '{"hypotheses":[]}' if "专业调查员" in messages[0]["content"] else (
                    first if len(self.calls) == 1 else final)
                return result
        with tempfile.TemporaryDirectory(dir=ROOT) as temp:
            path = Path(temp) / "a.cpp"
            path.write_text("void work() {\n  int *p = nullptr;\n  *p = 1;\n}\n")
            from core.orchestration.registry import ToolAndWorkflowRegistry
            from tools.snippet_extractor_tool import SnippetExtractorTool
            registry = ToolAndWorkflowRegistry()
            registry.register("snippet_extractor", SnippetExtractorTool())
            context = WorkflowContext(InvestigatingAdapter(), registry, {},
                                      code_intelligence=CodeIntelligence([temp]))
            result = run_analyze_context_loop(
                context=context, prepare={"initial_prompt": "crash", "code_roots": [temp],
                                          "resolved_stack": {"resolved_frames": [{"function": "work"}]}},
                problem={"scope": "full", "agent_loop": "context_loop", "max_agent_rounds": 2,
                         "disable_repo_map": True}, trace=context.trace)
            self.assertEqual(len(result.rounds), 2, (result.termination_reason, result.rounds))
            self.assertIn("code_agent", context.llm.calls[-1][0][0]["content"])
            items = context.evidence.items()
            self.assertTrue(any(item["kind"] == "subagent_evidence" for item in items))
            self.assertTrue(any(item["hypothesis_id"] for item in items))


if __name__ == "__main__":
    unittest.main()
