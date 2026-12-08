"""Live libclang regression test for AST call-edge extraction.

Skips cleanly when libclang is not installed, so it never breaks CI on
environments without the optional ``libclang`` wheel.
"""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.intelligence.clang.clang_adapter import (
    ClangCallEdgeProvider,
    _clang_parse_args,
)


def _libclang_available() -> bool:
    try:
        import clang.cindex  # noqa: F401
    except Exception:
        return False
    return True


@unittest.skipUnless(_libclang_available(), "libclang not installed")
class ClangCallEdgeLiveTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "sample.cpp").write_text(
            "int helper(int x) { return x + 1; }\n"
            "int compute(int y) { return helper(y) * 2; }\n",
            encoding="utf-8",
        )
        (self.root / "compile_commands.json").write_text(
            '[{"directory":"%s","command":"clang++ -c sample.cpp","file":"sample.cpp"}]'
            % self.root,
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_parse_args_strips_compiler_and_source(self) -> None:
        self.assertEqual(_clang_parse_args("clang++ -c sample.cpp"), [])
        self.assertEqual(
            _clang_parse_args("clang -I/inc -DFOO -c a.c -o a.o"),
            ["-I/inc", "-DFOO"],
        )

    def test_call_edges_detects_compute_calls_helper(self) -> None:
        provider = ClangCallEdgeProvider([str(self.root)])
        if not provider.adapter.capabilities().get("available"):
            self.skipTest("compile database/libclang unavailable")
        edges = provider.call_edges()
        pairs = {(row["caller"], row["callee"]) for row in edges}
        self.assertIn(("compute", "helper"), pairs)
        for row in edges:
            self.assertEqual(row["origin"], "clang-ast")
            self.assertGreater(row["confidence"], 0.5)


if __name__ == "__main__":
    unittest.main()