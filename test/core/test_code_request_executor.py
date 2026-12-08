"""Tests for CodeRequestExecutor cross-round result cache."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.intelligence import CodeIntelligence
from core.intelligence.coding.code_request_executor import CodeRequestExecutor
from core.intelligence.coding.llm_code_request import LLMCodeRequest


class CodeRequestExecutorCacheTest(unittest.TestCase):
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

    def test_second_request_hits_cache(self) -> None:
        ci = CodeIntelligence([str(self.root)], config="fast")
        ci._crash_anchor_files = [str(self.root / "a.cpp")]
        ex = CodeRequestExecutor(ci)
        r1 = ex.execute(LLMCodeRequest(type="function", symbol="target_fn"))
        self.assertTrue(r1.status == "found")
        self.assertFalse(r1.cached)
        # 第二次相同请求：命中缓存，复用内容，不重新定位。
        r2 = ex.execute(LLMCodeRequest(type="function", symbol="target_fn"))
        self.assertTrue(r2.cached)
        self.assertEqual(r1.content, r2.content)

    def test_not_found_not_cached(self) -> None:
        ci = CodeIntelligence([str(self.root)], config="fast")
        ex = CodeRequestExecutor(ci)
        r1 = ex.execute(LLMCodeRequest(type="function", symbol="nope_missing"))
        self.assertEqual(r1.status, "not_found_local")
        # 失败不缓存：第二次仍会尝试（这里仍 not_found，但 cached=False）。
        r2 = ex.execute(LLMCodeRequest(type="function", symbol="nope_missing"))
        self.assertFalse(r2.cached)


if __name__ == "__main__":
    unittest.main()