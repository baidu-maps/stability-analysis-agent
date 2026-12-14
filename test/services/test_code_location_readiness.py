#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Gate C：改码前的代码定位可行性。"""

from __future__ import annotations

import unittest

from core.evaluation.code_location_readiness import evaluate_code_location_readiness


def _code_context(*, with_file: bool = True) -> dict:
    """构造带一个崩溃函数的 code_context。"""
    node = {
        "id": "Foo::run",
        "type": "function",
        "signature": "void Foo::run()",
        "snippet": ["void Foo::run() {", "}"],
        "snippet_start_line": 10,
        "snippet_end_line": 11,
    }
    if with_file:
        node["file"] = "/src/foo.cpp"
    return {"graph": {"nodes": [node]}}


class CodeLocationReadinessTest(unittest.TestCase):
    """改码前的代码定位门。"""

    def test_editable_function_is_ready(self) -> None:
        result = evaluate_code_location_readiness(
            _code_context(), platform="android", prompt_mode="fix", scope="full",
        )
        self.assertTrue(result["ready"])
        self.assertFalse(result["blocking"])
        self.assertEqual(result["candidate_count"], 1)

    def test_usable_code_without_candidate_blocks_fix(self) -> None:
        result = evaluate_code_location_readiness(
            _code_context(with_file=False),
            platform="android",
            prompt_mode="fix",
            scope="full",
        )
        self.assertFalse(result["ready"])
        self.assertTrue(result["blocking"])
        self.assertEqual(result["reason_code"], "NO_EDITABLE_FUNCTION")
        self.assertIn("符号化后的函数", result["user_message"])

    def test_analysis_or_bypass_does_not_block(self) -> None:
        context = _code_context(with_file=False)
        self.assertFalse(evaluate_code_location_readiness(
            context, prompt_mode="analysis", scope="full",
        )["blocking"])
        self.assertFalse(evaluate_code_location_readiness(
            context, prompt_mode="fix", scope="full", bypass=True,
        )["blocking"])

    def test_ios_message_does_not_ask_for_so(self) -> None:
        result = evaluate_code_location_readiness(
            _code_context(with_file=False), platform="ios", prompt_mode="fix", scope="full",
        )
        self.assertIn("不需要额外 so", result["user_message"])

    def test_no_frames_with_null_files_asks_for_symbols(self) -> None:
        """全帧 file=null 时引导补符号，而不是改代码分支。"""
        context = {
            "error_code": "NO_FRAMES_IN_CODE_ROOT",
            "resolved_frames": [
                {"resolved_function": "Foo::run", "resolved_file": None, "file": None},
                {"resolved_function": "Bar::go", "resolved_file": "", "file": "?"},
            ],
        }
        result = evaluate_code_location_readiness(
            context, platform="harmony", prompt_mode="fix", scope="full",
        )
        self.assertFalse(result["ready"])
        self.assertEqual(result["reason_code"], "NO_FRAMES_IN_CODE_ROOT")
        self.assertIn("DWARF", result["user_message"])
        self.assertIn("不要先改", result["user_message"])


if __name__ == "__main__":
    unittest.main()
