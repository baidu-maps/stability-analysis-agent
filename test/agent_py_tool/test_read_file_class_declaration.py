#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""read_file 对类声明请求应回填完整 class/struct 体，而不是头文件前 80 行切片。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.context.context_repo_search_resolver import ReadFileContextResolver


class ReadFileClassDeclarationTests(unittest.TestCase):
    def test_header_class_request_returns_full_member_block(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            header = root / "BmModelRenderObj.h"
            # Member block intentionally past the old 80-line window.
            lines = [
                "// header",
                "#pragma once",
                "class BmModelRenderBase {",
                "public:",
            ]
            for index in range(70):
                lines.append(f"    void method{index}();")
            lines.extend(
                [
                    "protected:",
                    "    std::shared_ptr<Node3D> m_spNode3D;",
                    "    bool m_bScaleByLevel;",
                    "};",
                    "",
                    "class BmModel3DRenderObj : public BmModelRenderBase {",
                    "public:",
                    "    void draw();",
                    "private:",
                    "    int m_extra;",
                    "};",
                ]
            )
            header.write_text("\n".join(lines) + "\n", encoding="utf-8")
            resolver = ReadFileContextResolver(code_roots=[str(root)])
            out = resolver.resolve(
                {
                    "type": "read_file",
                    "file": str(header),
                    "line_number": 0,
                    "reason": (
                        "需要 BmModelRenderBase/BmModel3DRenderObj 类完整声明，"
                        "确认 m_spNode3D 声明位置与是否已有 mutex 成员"
                    ),
                    "expected_return_form": "file_snippet",
                }
            )
            self.assertTrue(out.get("success"), out)
            self.assertEqual(out.get("context_type"), "class")
            blob = "\n".join(
                str(line)
                for match in (out.get("matches") or [])
                for line in (match.get("context") or [])
            )
            self.assertIn("m_spNode3D;", blob)
            self.assertIn("class BmModelRenderBase", blob)
            self.assertIn("class BmModel3DRenderObj", blob)
            self.assertGreater(len(blob.splitlines()), 80)


if __name__ == "__main__":
    unittest.main()
