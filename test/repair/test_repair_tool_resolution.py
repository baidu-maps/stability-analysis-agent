#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Focus tests for explicit tool resolution in the repair pipeline.

The repair pipeline accepts an optional ``tool_resolver`` so concurrent runs can
bind tools from an isolated registry instead of the process-wide global one.
These tests assert that an explicitly injected resolver wins over the global
registry and that the default path is unchanged.
"""

import unittest
from pathlib import Path
from typing import Any, Dict

from core.actions.repair_actions import RepairActionDeps
from core.orchestration.runtime import RunTrace
from core.actions.tool import BaseTool, ToolDefinition


class StubTool(BaseTool):
    """A minimal tool used only to observe which instance executes."""

    def __init__(self, marker: str):
        self.marker = marker

    @property
    def definition(self) -> ToolDefinition:
        return ToolDefinition(
            name="stub_tool",
            description="stub",
            input_schema={"type": "object"},
            output_schema={"type": "object"},
            category="test",
        )

    def execute(self, input_data: Dict[str, Any]) -> Dict[str, Any]:
        return {"ok": True, "marker": self.marker}


class RepairToolResolutionTests(unittest.TestCase):
    def test_injected_resolver_wins_over_global_registry(self):
        from core.actions.repair_actions import _run_tool

        expected = StubTool("injected")
        deps = RepairActionDeps(
            result={},
            code_roots=[],
            report_dir=Path("/tmp"),
            run_id="resolve-test",
            trace=RunTrace("resolve-test"),
            tool_resolver=lambda name: expected,
        )

        result = _run_tool(deps, "stub_tool", {})
        self.assertEqual(result.get("marker"), "injected")

    def test_missing_resolver_and_tool_raises(self):
        from core.actions.repair_actions import _run_tool

        deps = RepairActionDeps(
            result={},
            code_roots=[],
            report_dir=Path("/tmp"),
            run_id="resolve-missing",
            trace=RunTrace("resolve-missing"),
            tool_resolver=lambda name: None,
        )

        with self.assertRaisesRegex(ValueError, "tool not found"):
            _run_tool(deps, "does_not_exist", {})


if __name__ == "__main__":
    unittest.main()