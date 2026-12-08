"""Tests for fast-profile (ripgrep) context resolution path."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.context.context_source_resolver import CodeContextRequestResolver
from core.intelligence import CodeIntelligence


class FastResolveTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "a.cpp").write_text(
            "\n".join(f"int line{i} = {i};" for i in range(1, 100))
            + "\nint target_fn() { return 0; }\n",
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_fast_profile_uses_ripgrep_path(self) -> None:
        ci = CodeIntelligence([str(self.root)], config="fast")
        # fast 档禁用全库 rg：无锚点/无文件路径时结构化降级（不卡死、不失败退出）。
        out = CodeContextRequestResolver.resolve_requests(
            [{"type": "function", "symbol": "target_fn"}],
            [str(self.root)],
            max_requests=1,
            code_intelligence=ci,
        )
        self.assertFalse(out[0]["success"])
        self.assertEqual(out[0]["provider"], "code-request-fast")
        # 有锚点文件时，锚点局部搜索命中。
        ci2 = CodeIntelligence([str(self.root)], config="fast")
        ci2._crash_anchor_files = [str(self.root / "a.cpp")]
        out2 = CodeContextRequestResolver.resolve_requests(
            [{"type": "function", "symbol": "target_fn"}],
            [str(self.root)],
            max_requests=1,
            code_intelligence=ci2,
        )
        self.assertTrue(out2[0]["success"])
        self.assertIn("target_fn", out2[0]["content"])

    def test_read_window_bounds(self) -> None:
        window = CodeContextRequestResolver._read_window(str(self.root / "a.cpp"), 50, radius=5)
        self.assertTrue(window)
        self.assertLessEqual(len(window.splitlines()), 11)


if __name__ == "__main__":
    unittest.main()