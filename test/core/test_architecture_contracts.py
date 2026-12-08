#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Coding Agent 架构契约测试：模块边界、状态归属与并发隔离。

这些测试不验证业务结果，只锁定分层边界，防止后续重构把职责重新混回
入口脚本或全局可变状态。
"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest import mock

from core.actions.protocol import ActionRequest
from domain import RunContext


class RunContextIsolationContract(unittest.TestCase):
    """RunContext 是运行态唯一来源，且不同运行互不可见。"""

    def test_two_run_contexts_do_not_share_state(self) -> None:
        """两个 RunContext 的 trace / plan / metadata 相互隔离。"""
        first = RunContext(run_id="r1", engine="direct")
        second = RunContext(run_id="r2", engine="langgraph")

        first.trace = "trace-1"
        first.metadata["execution_events"] = [{"name": "a"}]

        self.assertIsNone(second.trace)
        self.assertEqual(second.metadata.get("execution_events"), None)
        self.assertEqual(first.run_id, "r1")
        self.assertEqual(second.run_id, "r2")

    def test_executor_last_views_are_not_independent_state(self) -> None:
        """executor 的运行态视图只读 current_run，不再有 last_* 可变状态。"""
        from core.orchestration.executor import ConfigDrivenExecutor

        executor = object.__new__(ConfigDrivenExecutor)
        executor.current_run = RunContext(run_id="r1", engine="direct")
        executor._workflow_context = mock.Mock(trace="default")

        executor.current_run.workflow_instance = "wf"
        executor.current_run.metadata["execution_events"] = [{"name": "t"}]

        self.assertEqual(executor.run_workflow_instance, "wf")
        self.assertEqual(executor.run_execution_events, [{"name": "t"}])
        for legacy in (
            "last_run_trace",
            "last_workflow_context",
            "last_workflow_instance",
            "last_execution_events",
        ):
            self.assertFalse(hasattr(ConfigDrivenExecutor, legacy), legacy)


class LayerBoundaryContract(unittest.TestCase):
    """分层模块必须暴露稳定接口，且互不越权。"""

    def test_code_intelligence_surface(self) -> None:
        """代码智能层提供定位、调用关系与检索能力。"""
        from core.intelligence import CodeIntelligence

        service = CodeIntelligence(["/tmp"])
        for method in (
            "locate_source", "locate_symbol", "find_callers",
            "find_callers_with_context", "find_variable_usages",
            "extract_function_body", "search_filename", "search_code",
            "search_index", "find_history", "find_tests", "repository_info", "search", "index", "understand", "build_context", "history", "syntax", "clang", "lsp", "semantic", "graph", "retrieve", "runtime_trace", "thread_model", "architecture", "knowledge", "capabilities",
        ):
            self.assertTrue(callable(getattr(service, method, None)), method)

    def test_call_relation_carries_snippet(self) -> None:
        """调用关系可携带文件与函数体片段。"""
        from core.intelligence.models import CallRelation

        relation = CallRelation(
            caller="main", callee="Foo::bar", file="a.cpp", snippet=["void main() {"],
        )
        payload = relation.to_dict()
        self.assertEqual(payload["file"], "a.cpp")
        self.assertEqual(payload["snippet"], ["void main() {"])

    def test_programming_layer_surface(self) -> None:
        """编程执行层提供补丁、应用与验证模型及阶段执行。"""
        from core.programming import (
            PHASE_APPLY,
            PHASE_ROLLBACK,
            PHASE_VERIFY,
            PatchCandidate,
            PatchResult,
            ProgrammingExecutor,
            ProgrammingPhaseRunner,
            VerificationResult,
        )

        self.assertTrue(callable(ProgrammingExecutor.execute))
        self.assertTrue(callable(ProgrammingExecutor.run_phases))
        self.assertEqual(
            set(ProgrammingPhaseRunner(pipeline_fn=None).to_dict()["phases"]),
            {PHASE_APPLY, PHASE_VERIFY, PHASE_ROLLBACK},
        )
        self.assertEqual(PatchCandidate(diff="d").to_dict()["diff"], "d")
        self.assertEqual(PatchResult(status="success").to_dict()["status"], "success")
        self.assertEqual(VerificationResult(status="passed").to_dict()["status"], "passed")

    def test_engine_registry_contract(self) -> None:
        """引擎注册表固定三种引擎且未知值回退默认。"""
        from core.orchestration.engines import (
            DEFAULT_ENGINE,
            ENGINE_TYPES,
            get_engine,
            normalize_engine_name,
        )

        self.assertEqual(set(ENGINE_TYPES), {"direct", "langchain", "langgraph"})
        self.assertEqual(normalize_engine_name("nope"), DEFAULT_ENGINE)
        self.assertEqual(get_engine("langgraph").name, "langgraph")

    def test_dispatcher_only_handles_known_prefixes(self) -> None:
        """ActionDispatcher 只把 context.* 交给工具执行器。"""
        from core.actions.dispatcher import ActionDispatcher

        calls: list = []

        def tool_exec(name, data):
            calls.append(name)
            return {"ok": True}

        dispatcher = ActionDispatcher(tool_executor=tool_exec)
        results = dispatcher.dispatch_all([
            ActionRequest(name="context.callers", arguments={"symbol": "F"}),
            ActionRequest(name="patch.apply", arguments={}),
        ])

        self.assertEqual(calls, ["context.callers"])
        self.assertEqual(results[0].status, "success")
        self.assertEqual(results[1].status, "failed")


class ToolPolicyContract(unittest.TestCase):
    """工具权限声明：读写路径范围显式可声明，网关据此校验。"""

    def test_tool_definition_declares_path_scope(self) -> None:
        """ToolDefinition 可声明 read_paths/write_paths 并进入运行时策略。"""
        from core.actions.tool import ToolDefinition
        from core.actions.tool_gateway import _definition_allowed_roots

        definition = ToolDefinition(
            name="demo",
            description="demo",
            input_schema={"type": "object"},
            output_schema={},
            category="analysis",
            read_paths=["/tmp/read"],
            write_paths=["/tmp/write"],
        )
        policy = {
            "read_paths": list(getattr(definition, "read_paths", []) or []),
            "write_paths": list(getattr(definition, "write_paths", []) or []),
        }
        self.assertEqual(policy["read_paths"], ["/tmp/read"])
        self.assertEqual(policy["write_paths"], ["/tmp/write"])
        roots = {str(item) for item in _definition_allowed_roots(definition)}
        self.assertIn(str(Path("/tmp/read").resolve()), roots)
        self.assertIn(str(Path("/tmp/write").resolve()), roots)


class ProtocolCompatibilityContract(unittest.TestCase):
    """跨壳协议保持向后兼容：新增字段可选，未知字段被忽略。"""

    def test_run_request_ignores_unknown_fields(self) -> None:
        """RunRequest 丢弃未知字段而不是报错。"""
        from core.protocol.models import RunRequest, run_request_from_dict

        request = run_request_from_dict({"crash_log": "a.crash", "future_field": 1})
        self.assertIsInstance(request, RunRequest)
        self.assertEqual(request.crash_log, "a.crash")

    def test_run_request_rejects_removed_fields(self) -> None:
        """已删除字段必须显式报错，避免静默误用。"""
        from core.protocol.models import run_request_from_dict

        with self.assertRaises(ValueError):
            run_request_from_dict({"skip_ai": True})


class WorkflowContextOwnershipContract(unittest.TestCase):
    """WorkflowContext 只借用运行态存储，不拥有证据与观测状态。"""

    def test_context_uses_injected_stores(self) -> None:
        """注入 evidence/observation store 后上下文直接复用同一实例。"""
        from core.orchestration.workflow import WorkflowContext

        evidence = mock.Mock()
        observations = mock.Mock()
        context = WorkflowContext(
            llm_adapter=None,
            tool_registry=mock.Mock(),
            config={},
            evidence_store=evidence,
            observation_store=observations,
        )
        self.assertIs(context.evidence, evidence)
        self.assertIs(context.observations, observations)

    def test_context_creates_own_stores_when_standalone(self) -> None:
        """未注入时自建，保证独立可用。"""
        from core.orchestration.workflow import WorkflowContext

        context = WorkflowContext(
            llm_adapter=None, tool_registry=mock.Mock(), config={},
        )
        self.assertIsNotNone(context.evidence)
        self.assertIsNotNone(context.observations)


class ConcurrencyIsolationContract(unittest.TestCase):
    """并发运行不串状态：RunSession 各自持有 trace 与 metadata。"""

    def test_parallel_runs_keep_separate_traces(self) -> None:
        """两个 run 的 trace 事件不互相出现。"""
        from core.orchestration.runtime import RunTrace

        first = RunTrace(run_id="run-a", engine="direct")
        second = RunTrace(run_id="run-b", engine="langgraph")

        first.emit("session.started", kind="session", name="a")
        second.emit("session.started", kind="session", name="b")
        second.emit("tool.success", kind="tool", name="second-only")

        first_events = {event.get("name") for event in first.events}
        self.assertNotIn("second-only", first_events)
        self.assertEqual(len(second.events), 2)
        self.assertTrue(first.event_consistency()["consistent"])
        self.assertTrue(second.event_consistency()["consistent"])

    def test_budget_is_per_run(self) -> None:
        """预算消耗按 run 隔离，不共享计数。"""
        from core.orchestration.runtime import RuntimeBudget

        first = RuntimeBudget(max_llm_calls=1)
        second = RuntimeBudget(max_llm_calls=1)

        first.consume("llm")
        with self.assertRaises(RuntimeError):
            first.consume("llm")

        second.consume("llm")
        self.assertEqual(second.llm_calls, 1)


class ToolPolicyMatrixContract(unittest.TestCase):
    """工具权限矩阵：各 risk 级别的 allow / approval / deny 判定固定。"""

    def _policy(self):
        from core.actions.policy import PolicyEngine

        return PolicyEngine()

    def test_read_only_is_allowed(self) -> None:
        """只读工具默认放行。"""
        decision = self._policy().check_tool(risk="read_only")
        self.assertTrue(decision.allowed)

    def test_execute_requires_approval(self) -> None:
        """执行类工具必须显式批准。"""
        decision = self._policy().check_tool(risk="execute")
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.decision, "approval_required")

    def test_network_is_denied_by_default(self) -> None:
        """网络访问默认拒绝。"""
        decision = self._policy().check_tool(risk="network")
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.decision, "denied")

    def test_destructive_is_denied_by_default(self) -> None:
        """破坏性操作默认拒绝。"""
        decision = self._policy().check_tool(risk="destructive")
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.decision, "denied")

    def test_workspace_write_needs_approval_or_isolation(self) -> None:
        """写工作区需要批准或隔离 worktree。"""
        policy = self._policy()
        self.assertEqual(policy.check_tool(risk="workspace_write").decision, "approval_required")
        self.assertTrue(policy.check_tool(risk="workspace_write", isolated=True).allowed)


class EventReplayContract(unittest.TestCase):
    """事件流可回放：写入的 JSONL 与 manifest 保持一致。"""

    def test_write_observability_artifacts_are_replayable(self) -> None:
        """run_manifest 与 run_events 落盘后可校验一致性。"""
        import json

        from core.orchestration.runtime import RunTrace

        trace = RunTrace(run_id="run-replay", engine="direct")
        trace.emit("session.started", kind="session", name="crash_analysis")
        trace.emit("tool.success", kind="tool", name="crash_log_parser")

        with tempfile.TemporaryDirectory() as temp:
            paths = trace.write_observability_artifacts(Path(temp))
            manifest = json.loads(Path(paths["manifest"]).read_text(encoding="utf-8"))
            events = [
                json.loads(line)
                for line in Path(paths["events"]).read_text(encoding="utf-8").splitlines()
                if line.strip()
            ]

        self.assertTrue(manifest["consistent"])
        self.assertEqual(manifest["event_count"], 2)
        self.assertEqual(len(events), 2)
        self.assertEqual([event["seq"] for event in events], [1, 2])


if __name__ == "__main__":
    unittest.main()