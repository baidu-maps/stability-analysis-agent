#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""标准 std::mutex 成员提取与整组事务写回。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.services.code_fixer import CodeFixer
from core.services.cpp_group_apply import order_declaration_edits_first
from core.services.cpp_sync_declaration import (
    UnboundSyncDeclaration,
    plan_standard_mutex_edits,
)
from tools.fix_code_extractor_tool import FixCodeExtractorTool


class StandardMutexPlanTests(unittest.TestCase):
    def test_plan_binds_mutable_mutex_without_existing_same_type(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            header = root / "BmModelRenderObj.h"
            source = root / "BmModelRenderObj.cpp"
            header.write_text(
                "#ifndef H\n#define H\n"
                "#include \"BmRenderObj.h\"\n"
                "class BmModelRenderBase {\n"
                "public:\n"
                "    std::shared_ptr<Node3D> getNode3D() {return m_spNode3D; }\n"
                "protected:\n"
                "    std::shared_ptr<Node3D> m_spNode3D;\n"
                "    bool m_bScaleByLevel;\n"
                "};\n"
                "#endif\n",
                encoding="utf-8",
            )
            source.write_text(
                "void BmModelRenderBase::setNode3D(BmModel3DHub* pData)\n"
                "{\n"
                "    m_spNode3D = pData->creatNode3D();\n"
                "}\n",
                encoding="utf-8",
            )
            analysis = """
```cpp
    std::shared_ptr<Node3D> m_spNode3D;
    mutable std::mutex m_node3DMutex;
```
```cpp
std::shared_ptr<Node3D> getNode3D()
{
    std::lock_guard<std::mutex> lock(m_node3DMutex);
    return m_spNode3D;
}
```
"""
            functions = [
                {
                    "file": str(header),
                    "function_signature": "std::shared_ptr<Node3D> getNode3D()",
                    "replacement_code": (
                        "std::shared_ptr<Node3D> getNode3D()\n"
                        "{\n"
                        "    std::lock_guard<std::mutex> lock(m_node3DMutex);\n"
                        "    return m_spNode3D;\n"
                        "}\n"
                    ),
                },
                {
                    "file": str(source),
                    "function_signature": "void BmModelRenderBase::setNode3D(BmModel3DHub* pData)",
                    "replacement_code": (
                        "void BmModelRenderBase::setNode3D(BmModel3DHub* pData)\n"
                        "{\n"
                        "    std::lock_guard<std::mutex> lock(m_node3DMutex);\n"
                        "    m_spNode3D = pData->creatNode3D();\n"
                        "}\n"
                    ),
                },
            ]
            edits = plan_standard_mutex_edits(
                analysis, functions, {"crash_summary": {}}, [str(root)]
            )
            self.assertGreaterEqual(len(edits), 1)
            member = next(e for e in edits if e["edit_type"] == "member_declaration")
            self.assertIn("mutable std::mutex m_node3DMutex;", member["new_text"])
            self.assertIn("m_spNode3D;", member["old_text"])
            include = next(e for e in edits if e["edit_type"] == "include_directive")
            self.assertEqual(include["include"], "#include <mutex>")

    def test_plan_binds_mutex_after_nested_template_member(self):
        """嵌套模板成员（unordered_map<K, shared_ptr<T>>）也可作为锚点。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            header = root / "walk_map_manager.h"
            source = root / "walk_map_manager.cpp"
            header.write_text(
                "#pragma once\n"
                "#include <memory>\n"
                "#include <unordered_map>\n"
                "class WalkMapManager {\n"
                "    std::unordered_map<int, std::shared_ptr<int>> m_walkMaps;\n"
                "    std::unordered_map<unsigned, std::shared_ptr<int>> m_multiMaps;\n"
                "};\n",
                encoding="utf-8",
            )
            source.write_text(
                "void WalkMapManager::DestroyMaps()\n{\n    m_multiMaps.clear();\n}\n",
                encoding="utf-8",
            )
            analysis = """
```cpp
    std::unordered_map<unsigned, std::shared_ptr<int>> m_multiMaps;
    mutable std::mutex m_mapsMutex;
```
"""
            functions = [
                {
                    "file": str(source),
                    "function_signature": "void WalkMapManager::DestroyMaps()",
                    "replacement_code": (
                        "void WalkMapManager::DestroyMaps()\n"
                        "{\n"
                        "    std::lock_guard<std::mutex> lock(m_mapsMutex);\n"
                        "    m_multiMaps.clear();\n"
                        "}\n"
                    ),
                }
            ]
            edits = plan_standard_mutex_edits(analysis, functions, {}, [str(root)])
            member = next(e for e in edits if e["edit_type"] == "member_declaration")
            self.assertIn("mutable std::mutex m_mapsMutex;", member["new_text"])
            self.assertIn("m_multiMaps;", member["old_text"])

    def test_unbound_mutex_raises(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            source = root / "x.cpp"
            source.write_text("void Foo::bar() {}\n", encoding="utf-8")
            functions = [
                {
                    "file": str(source),
                    "replacement_code": (
                        "void Foo::bar()\n{\n"
                        "  std::lock_guard<std::mutex> lock(m_missingMutex);\n"
                        "}\n"
                    ),
                }
            ]
            with self.assertRaises(UnboundSyncDeclaration):
                plan_standard_mutex_edits("no decl block", functions, {}, [str(root)])


class SyncGroupApplyTests(unittest.TestCase):
    def test_extractor_and_apply_write_mutex_then_functions(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            header = root / "BmModelRenderObj.h"
            source = root / "BmModelRenderObj.cpp"
            header.write_text(
                "#ifndef H\n#define H\n"
                "#include \"BmRenderObj.h\"\n"
                "class BmModelRenderBase {\n"
                "public:\n"
                "    std::shared_ptr<Node3D> getNode3D() {return m_spNode3D; }\n"
                "    void setNode3D(BmModel3DHub* pData);\n"
                "protected:\n"
                "    std::shared_ptr<Node3D> m_spNode3D;\n"
                "    bool m_bScaleByLevel;\n"
                "};\n"
                "#endif\n",
                encoding="utf-8",
            )
            source.write_text(
                "void BmModelRenderBase::setNode3D(BmModel3DHub* pData)\n"
                "{\n"
                "    if (pData) {\n"
                "        m_spNode3D = pData->creatNode3D();\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            analysis = """
## 修复代码
```cpp
    std::shared_ptr<Node3D> m_spNode3D;
    mutable std::mutex m_node3DMutex;
```
```cpp
std::shared_ptr<Node3D> getNode3D()
{
    std::lock_guard<std::mutex> lock(m_node3DMutex);
    return m_spNode3D;
}
```
```cpp
void BmModelRenderBase::setNode3D(BmModel3DHub* pData)
{
    if (pData) {
        std::lock_guard<std::mutex> lock(m_node3DMutex);
        m_spNode3D = pData->creatNode3D();
    }
}
```
"""
            code_context = {
                "crash_summary": {
                    "owner_class_context": {
                        "class_name": "BmModelRenderBase",
                        "definition_file": str(header),
                        "member_fields": ["m_spNode3D", "m_bScaleByLevel"],
                    }
                },
                "graph": {
                    "nodes": [
                        {
                            "type": "function",
                            "file": str(header),
                            "signature": "std::shared_ptr<Node3D> getNode3D()",
                            "snippet": [
                                "std::shared_ptr<Node3D> getNode3D() {return m_spNode3D; }"
                            ],
                        },
                        {
                            "type": "function",
                            "file": str(source),
                            "signature": (
                                "void BmModelRenderBase::setNode3D(BmModel3DHub* pData)"
                            ),
                            "snippet": [
                                "void BmModelRenderBase::setNode3D(BmModel3DHub* pData)",
                                "{",
                                "    if (pData) {",
                                "        m_spNode3D = pData->creatNode3D();",
                                "    }",
                                "}",
                            ],
                        },
                    ]
                },
            }
            extracted = FixCodeExtractorTool().execute(
                {
                    "analysis_text": analysis,
                    "code_context": code_context,
                    "code_roots": [str(root)],
                }
            )
            self.assertTrue(extracted.get("success"), extracted)
            edits = extracted["fix_plan"]["edits"]
            self.assertTrue(
                any(e.get("edit_type") == "member_declaration" for e in edits),
                edits,
            )
            self.assertTrue(
                any(e.get("edit_type") == "include_directive" for e in edits),
                edits,
            )
            ordered = order_declaration_edits_first(edits)
            self.assertEqual(ordered[0]["edit_type"], "include_directive")
            self.assertEqual(ordered[1]["edit_type"], "member_declaration")

            from core.services.code_fixer import extract_candidate_nodes

            result = CodeFixer(llm_adapter=None).apply_fix_plan(
                extracted["fix_plan"],
                extract_candidate_nodes(code_context),
                [str(root)],
                backup_original_sources=False,
                code_context=code_context,
            )
            self.assertTrue(result.success, result.to_dict())
            header_text = header.read_text(encoding="utf-8")
            self.assertIn("#include <mutex>", header_text)
            self.assertIn("mutable std::mutex m_node3DMutex;", header_text)
            self.assertIn("lock(m_node3DMutex)", source.read_text(encoding="utf-8"))
            applied_types = {
                str(item.get("edit_type") or "function_replacement")
                for item in result.applied
                if item.get("status") == "applied"
            }
            self.assertIn("member_declaration", applied_types)
            self.assertIn("include_directive", applied_types)
            self.assertTrue(
                any(
                    item.get("status") == "applied"
                    and "m_node3DMutex" in str(item.get("replaced_preview") or "")
                    for item in result.applied
                ),
                result.to_dict(),
            )

    def test_partial_failure_rolls_back_member(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            header = root / "Layer.h"
            source = root / "Layer.cpp"
            header.write_text(
                "class Layer {\n"
                "public:\n"
                "    void touch();\n"
                "    int m_value;\n"
                "};\n",
                encoding="utf-8",
            )
            source.write_text(
                "void Layer::touch()\n{\n    m_value = 1;\n}\n",
                encoding="utf-8",
            )
            fix_plan = {
                "summary": "partial",
                "edits": [
                    {
                        "file": str(source),
                        "function_signature": "void Layer::touch()",
                        "replacement_code": (
                            "void Layer::touch()\n{\n"
                            "    std::lock_guard<std::mutex> lock(m_valueMutex);\n"
                            "    m_value = 1;\n"
                            "}\n"
                        ),
                    },
                    {
                        "file": str(header),
                        "edit_type": "member_declaration",
                        "old_text": "    int m_value;",
                        "new_text": (
                            "    int m_value;\n"
                            "    mutable std::mutex m_valueMutex;"
                        ),
                        "reason": "新增同步成员 m_valueMutex，插在 m_value 之后",
                    },
                ],
            }
            # Break the function apply by pointing to a non-existent signature body mismatch
            # after member would succeed: use invalid replacement braces to force skip.
            fix_plan["edits"][0]["replacement_code"] = (
                "void Layer::touch()\n{\n"
                "    std::lock_guard<std::mutex> lock(m_valueMutex);\n"
                "    m_value = 1;\n"
                # missing closing brace → invalid replacement
            )
            result = CodeFixer(llm_adapter=None).apply_fix_plan(
                fix_plan,
                [
                    {
                        "type": "function",
                        "file": str(source),
                        "function_signature": "void Layer::touch()",
                        "snippet": ["void Layer::touch()", "{", "    m_value = 1;", "}"],
                    }
                ],
                [str(root)],
                backup_original_sources=False,
            )
            self.assertFalse(result.success, result.to_dict())
            header_text = header.read_text(encoding="utf-8")
            self.assertNotIn("m_valueMutex", header_text)
            self.assertIn("已回滚", result.error or "")


if __name__ == "__main__":
    unittest.main()
