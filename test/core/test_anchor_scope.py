"""Tests for crash-anchor neighbourhood scoping."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.intelligence import CodeIntelligence
from core.intelligence.scope import anchor_scope


class AnchorScopeTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "a.cpp").write_text(
            "void helper() {}\nvoid crash_fn() { helper(); }\n", encoding="utf-8",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_degrades_without_anchors(self) -> None:
        out = anchor_scope(None, [])
        self.assertTrue(out["degraded"])
        self.assertEqual(out["files"], [])

    def test_scope_includes_anchor_file(self) -> None:
        ci = CodeIntelligence([str(self.root)])
        out = anchor_scope(ci, ["crash_fn"], crash_files=[str(self.root / "a.cpp")], hops=1)
        self.assertIn(str((self.root / "a.cpp").resolve()), out["files"])
        self.assertIn("crash_fn", out["symbols"])

    def test_facade_method(self) -> None:
        ci = CodeIntelligence([str(self.root)])
        out = ci.anchor_scope(["crash_fn"], hops=0)
        self.assertIn("crash_fn", out["anchors"])
        self.assertIn("degraded", out)


if __name__ == "__main__":
    unittest.main()