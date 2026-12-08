"""Tests for LSP request resolution in the context engine."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.context.context_engine import ContextEngine, ContextEngineConfig, ContextResolverRegistry
from core.reasoning.agent_schema import CONTEXT_INTELLIGENCE_REQUEST_TYPES


class ContextEngineLspTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_lsp_is_intelligence_request_type(self) -> None:
        self.assertIn("lsp", CONTEXT_INTELLIGENCE_REQUEST_TYPES)

    def test_lsp_degrades_without_clangd(self) -> None:
        from core.intelligence import CodeIntelligence

        ci = CodeIntelligence([str(self.root)])
        engine = ContextEngine(ContextEngineConfig(), ContextResolverRegistry(), code_intelligence=ci)
        out = engine.resolve_via_intelligence({"type": "lsp", "symbol": "foo"})
        # No clangd/db -> structured degraded result, not an exception.
        self.assertIsNotNone(out)
        self.assertFalse(out.get("success"))
        self.assertTrue(out.get("degraded"))


if __name__ == "__main__":
    unittest.main()