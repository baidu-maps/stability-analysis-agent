"""Tests for the Clang call-edge provider (graceful degradation focus)."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.intelligence.clang.clang_adapter import ClangCallEdgeProvider


class ClangCallEdgeTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_call_edges_empty_without_database(self) -> None:
        provider = ClangCallEdgeProvider([str(self.root)])
        self.assertEqual(provider.call_edges(), [])

    def test_call_edges_empty_when_unavailable(self) -> None:
        # No compile_commands.json -> capabilities unavailable -> no rows, no raise.
        (self.root / "compile_commands.json").write_text("[]", encoding="utf-8")
        provider = ClangCallEdgeProvider([str(self.root)])
        if not provider.adapter.capabilities().get("available"):
            self.assertEqual(provider.call_edges(), [])

    def test_graph_falls_back_when_clang_unavailable(self) -> None:
        from core.intelligence import CodeIntelligence

        ci = CodeIntelligence([str(self.root)])
        graph = ci.graph()
        # build() must succeed with text/caller-locator fallback regardless of clang.
        summary = graph.build()
        self.assertIn("edges", summary)


if __name__ == "__main__":
    unittest.main()