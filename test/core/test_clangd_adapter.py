"""Tests for the clangd LSP transport adapter."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.intelligence.lsp.clangd_adapter import ClangdLspAdapter, _path_to_uri, _uri_to_path
from core.intelligence.lsp.lsp_adapter import LspNotConfiguredAdapter


class ClangdAdapterTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_unavailable_without_compile_commands(self) -> None:
        adapter = ClangdLspAdapter([str(self.root)], clangd_path="/usr/bin/clangd")
        status = adapter.capabilities()
        # No compile_commands.json under the root -> unavailable with a reason.
        self.assertFalse(status["available"])
        self.assertTrue(status["reason"])

    def test_unavailable_without_clangd(self) -> None:
        adapter = ClangdLspAdapter([str(self.root)], clangd_path="")
        status = adapter.capabilities()
        self.assertFalse(status["available"])
        self.assertIn("clangd", status["reason"])

    def test_query_degrades_when_unavailable(self) -> None:
        adapter = ClangdLspAdapter([str(self.root)], clangd_path="")
        out = adapter.definition("foo")
        self.assertFalse(out["available"])
        self.assertIn("reason", out)

    def test_uri_roundtrip(self) -> None:
        uri = _path_to_uri(str(self.root))
        self.assertTrue(uri.startswith("file://"))
        self.assertEqual(_uri_to_path(uri), str(self.root.resolve()))

    def test_facade_falls_back_to_not_configured(self) -> None:
        from core.intelligence import CodeIntelligence

        ci = CodeIntelligence([str(self.root)])
        adapter = ci.lsp()
        # Either a real clangd (if a db exists) or the stub; never raises.
        self.assertIsNotNone(adapter)
        self.assertIn("available", adapter.capabilities())


if __name__ == "__main__":
    unittest.main()