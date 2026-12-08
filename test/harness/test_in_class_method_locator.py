#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""类体内联方法不写 Class::method 时，仍能按限定符号定位。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.services.code_locator import LocatorConfig, LocatorContext, SymbolLocator
from core.services.ctags_function_index import CtagsFunctionIndex
from core.context.context_source_resolver import CodeContextRequestResolver


HEADER = """\
class Other {
    void helper() {
        GetRunLoopQueue();
    }
    inline void GetRunLoopQueue(){ }
};

class CVMapSchedule {
    inline CVRunLoopQueue* GetRunLoopQueue(){return m_runlooperQueue;}
};
"""


class InClassMethodLocatorTests(unittest.TestCase):
    """内联成员与类外定义的定位。"""

    def test_qualified_symbol_finds_inline_method_inside_class(self) -> None:
        """CVMapSchedule::GetRunLoopQueue 命中类体内联定义，而不是其它类的同名方法。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            header = root / "MapSchedule.h"
            header.write_text(HEADER, encoding="utf-8")
            locator = SymbolLocator(LocatorContext(LocatorConfig()))
            found = locator.find_function_definition_location_for_symbol(
                "CVMapSchedule::GetRunLoopQueue",
                [str(root)],
            )
            self.assertIsNotNone(found)
            assert found is not None
            self.assertEqual(Path(found[0]).name, "MapSchedule.h")
            line = header.read_text(encoding="utf-8").splitlines()[found[1] - 1]
            self.assertIn("return m_runlooperQueue", line)
            self.assertTrue(
                CodeContextRequestResolver._resolved_function_matches_symbol(
                    "CVMapSchedule::GetRunLoopQueue",
                    found[0],
                    found[1],
                    line,
                    line,
                )
            )
            self.assertTrue(
                CodeContextRequestResolver._resolved_snippet_matches_symbol(
                    "CVMapSchedule::GetRunLoopQueue",
                    line,
                    line,
                )
            )

    def test_out_of_line_definition_still_preferred(self) -> None:
        """存在 Class::method 定义时，不改走类体内联搜索。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "MapSchedule.cpp"
            source.write_text(
                "CVRunLoopQueue* CVMapSchedule::GetRunLoopQueue() {\n"
                "    return m_runlooperQueue;\n"
                "}\n",
                encoding="utf-8",
            )
            locator = SymbolLocator(LocatorContext(LocatorConfig()))
            found = locator.find_function_definition_location_for_symbol(
                "CVMapSchedule::GetRunLoopQueue",
                [str(root)],
            )
            self.assertIsNotNone(found)
            assert found is not None
            self.assertEqual(Path(found[0]).name, "MapSchedule.cpp")
            self.assertEqual(found[1], 1)

    def test_ready_index_does_not_scan_the_whole_tree(self) -> None:
        """索引里没有的符号，以及类名对得上的候选，都不再启动全仓 rg。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            other = root / "other.cpp"
            target = root / "target.cpp"
            other.write_text("void Other::Get() { return; }\n", encoding="utf-8")
            target.write_text("void Target::Get() { return; }\n", encoding="utf-8")
            index = CtagsFunctionIndex([])
            index._parse_tags_stream([
                f"Get\t{other}\tline:1",
                f"Get\t{target}\tline:1",
            ])
            index._ready = True
            locator = SymbolLocator(LocatorContext(LocatorConfig()))
            locator._ctx._ctags_index = index

            def _forbidden_rg(*_args, **_kwargs):
                raise AssertionError("ctags 已就绪，不应再全仓 rg")

            locator._ctx.rg_grep_lines = _forbidden_rg
            found = locator.find_function_definition_location_for_symbol(
                "Target::Get",
                [str(root)],
            )
            self.assertIsNotNone(found)
            assert found is not None
            self.assertEqual(Path(found[0]).name, "target.cpp")
            self.assertEqual(found[1], 1)
            self.assertIsNone(
                locator.find_function_definition_location("fts5TriDelete", [str(root)])
            )


if __name__ == "__main__":
    unittest.main()
