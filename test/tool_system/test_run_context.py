#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Focus tests for RunContext lifecycle isolation on the executor."""

import unittest

from domain import RunContext
from core.orchestration import (
    ConfigDrivenExecutor,
    SystemConfig,
    ToolAndWorkflowRegistry,
    register_all_tools_and_workflows,
)


class RunContextIsolationTests(unittest.TestCase):
    def _executor(self) -> ConfigDrivenExecutor:
        registry = ToolAndWorkflowRegistry()
        register_all_tools_and_workflows(registry)
        config = SystemConfig(
            tools=[],
            workflows=[],
            llm=None,
        )
        return ConfigDrivenExecutor(registry, config, llm_adapter=None)

    def test_create_run_trace_builds_typed_context(self):
        executor = self._executor()
        trace = executor.create_run_trace(engine="langgraph", problem={"run_id": "run-a"})
        self.assertIsInstance(executor.current_run, RunContext)
        self.assertEqual(executor.current_run.run_id, "run-a")
        self.assertEqual(executor.current_run.engine, "langgraph")
        self.assertIs(executor.current_run.trace, trace)
        self.assertIs(executor.run_trace, trace)

    def test_new_run_replaces_context_without_cross_contamination(self):
        executor = self._executor()
        executor.create_run_trace(engine="direct", problem={"run_id": "run-1"})
        first = executor.current_run
        executor.create_run_trace(engine="langgraph", problem={"run_id": "run-2"})
        second = executor.current_run
        self.assertIsNot(first, second)
        # Each run keeps its own trace; the second run never leaks into the first.
        self.assertEqual(first.trace.run_id, "run-1")
        self.assertEqual(second.trace.run_id, "run-2")
        self.assertEqual(second.run_id, "run-2")
        self.assertEqual(first.run_id, "run-1")

    def test_run_context_is_roundtrippable(self):
        ctx = RunContext(run_id="r", engine="direct")
        restored = RunContext.from_dict(ctx.to_dict())
        self.assertEqual(restored.run_id, "r")
        self.assertEqual(restored.engine, "direct")


if __name__ == "__main__":
    unittest.main()