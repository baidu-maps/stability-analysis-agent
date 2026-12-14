#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""流式 LLM 的 wall-clock 总时长上限。"""

from __future__ import annotations

import time
import unittest

from core.orchestration.llm.llm_adapter import (
    _call_deadline_perf,
    _raise_if_past_deadline,
)


class LlmStreamDeadlineTests(unittest.TestCase):
    """request_timeout 应对整次流式调用生效。"""

    def test_deadline_uses_min_of_configured_and_override(self) -> None:
        """调用方 timeout 只能缩短，不能拉长。"""
        before = time.perf_counter()
        deadline = _call_deadline_perf(5, 30)
        self.assertGreater(deadline, before)
        self.assertLessEqual(deadline, before + 5.5)

    def test_raise_when_past_deadline(self) -> None:
        """超过截止时刻抛 TimeoutError。"""
        with self.assertRaises(TimeoutError):
            _raise_if_past_deadline(time.perf_counter() - 0.01, label="test")


if __name__ == "__main__":
    unittest.main()
