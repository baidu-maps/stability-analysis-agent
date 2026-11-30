#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""头文件内联默认虚函数的补丁提取与落盘回归。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from services.code_fixer import (
    CodeFixer,
    _candidate_node_from_defined_source,
    _extract_required_function_names_from_analysis,
    _select_required_targets,
    edit_allowed_by_prompt_complete_body,
    extract_analysis_file_hint_edits,
    extract_candidate_nodes,
)
from tools.fix_code_extractor_tool import FixCodeExtractorTool

_SIG = "virtual IVMapbaseInterface* CreateDuplicate()"


def _write_fixture(root: Path) -> tuple:
    """写入头文件、派生类实现和 JNI wrapper 三个样例文件。"""
    inc = root / "inc"
    src = root / "src"
    jni = root / "jni"
    inc.mkdir(parents=True)
    src.mkdir()
    jni.mkdir()
    header = inc / "BaseMapInterface.h"
    header.write_text(
        "class BaseMapInterface {\n"
        "public:\n"
        "\tvirtual IVMapbaseInterface* CreateDuplicate() {return V_NULL;}\n"
        "};\n",
        encoding="utf-8",
    )
    vmap = src / "VMapControl.cpp"
    vmap.write_text(
        "IVMapbaseInterface* CVMapControl::CreateDuplicate()\n"
        "{\n"
        "    return V_NULL;\n"
        "}\n",
        encoding="utf-8",
    )
    wrapper = jni / "native_basemap.cpp"
    wrapper.write_text(
        "jlong NABaseMap_nativeCreateDuplicate(JNIEnv *env, jobject obj, jlong addr)\n"
        "{\n"
        "    return (jlong)((IVMapbaseInterface *)addr)->CreateDuplicate();\n"
        "}\n",
        encoding="utf-8",
    )
    return header, vmap, wrapper


def _code_context(header: Path, vmap: Path, wrapper: Path) -> dict:
    """构造包含三个候选的 code_context。"""
    return {
        "graph": {
            "nodes": [
                {
                    "type": "function",
                    "file": str(wrapper),
                    "signature": (
                        "jlong NABaseMap_nativeCreateDuplicate"
                        "(JNIEnv *env, jobject obj, jlong addr)"
                    ),
                    "snippet": wrapper.read_text().splitlines(),
                },
                {
                    "type": "function",
                    "file": str(vmap),
                    "signature": "IVMapbaseInterface* CVMapControl::CreateDuplicate()",
                    "snippet": vmap.read_text().splitlines(),
                },
                {
                    "type": "function",
                    "file": str(header),
                    "signature": _SIG,
                    "snippet": [header.read_text().splitlines()[2]],
                },
            ]
        },
        "diagnostics": {"prompt_context_meta": {"included_complete_signatures": []}},
    }


def _analysis(body: str = "return nullptr;") -> str:
    """构造只改头文件默认实现的模型分析。"""
    return (
        "修改 `BaseMapInterface.h` 中的 `CreateDuplicate()`：\n\n"
        "### BaseMapInterface.h\n\n"
        "```cpp\n"
        "virtual IVMapbaseInterface* CreateDuplicate()\n"
        "{\n"
        f"    {body}\n"
        "}\n"
        "```\n"
    )


class HeaderInlineCandidateTests(unittest.TestCase):
    """候选提升与完整性门禁。"""

    def test_one_line_inline_is_a_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            header, _, _ = _write_fixture(Path(tmp))
            node = _candidate_node_from_defined_source(
                header, header.read_text(), _SIG
            )
        self.assertIsNotNone(node)
        assert node is not None
        self.assertIn("virtual IVMapbaseInterface*", "\n".join(node["snippet"]))

    def test_pure_virtual_declaration_is_not_candidate(self) -> None:
        """纯虚/仅有声明不能当成可替换函数体，不能吞掉下一个函数。"""
        source = (
            "class C {\n"
            "public:\n"
            "\tvirtual IVMapbaseInterface* CreateDuplicate();\n"
            "\tvirtual int Other() { return 0; }\n"
            "};\n"
        )
        self.assertIsNone(
            _candidate_node_from_defined_source(Path("x.h"), source, _SIG)
        )

    def test_prompt_gate_accepts_one_line_inline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            header, _, _ = _write_fixture(Path(tmp))
            context = {"graph": {"nodes": [{
                "type": "function",
                "file": str(header),
                "signature": _SIG,
                "snippet": [header.read_text().splitlines()[2]],
            }]}, "diagnostics": {"prompt_context_meta": {
                "included_complete_signatures": ["int Other()"],
            }}}
        self.assertIsNone(edit_allowed_by_prompt_complete_body(_SIG, context))

    def test_required_names_read_function_after_file_line(self) -> None:
        names = _extract_required_function_names_from_analysis(
            "需要修改的函数：\n- `BaseMapInterface.h:1449` `CreateDuplicate()`\n"
        )
        self.assertEqual(names, ["CreateDuplicate()"])

    def test_required_names_ignore_path_only(self) -> None:
        names = _extract_required_function_names_from_analysis(
            "需要修改的函数：\n- `BaseMapInterface.h:1449`\n"
        )
        self.assertEqual(names, [])

    def test_required_targets_prefer_cpp_over_header_stub(self) -> None:
        """同名 CreateDuplicate 时，即使头文件桩排在前面，也选 .cpp 实现。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            header, vmap, wrapper = _write_fixture(root)
            # 故意把头文件放在候选列表最前，复现服务端误选接口桩的顺序。
            context = {
                "graph": {
                    "nodes": [
                        {
                            "type": "function",
                            "file": str(header),
                            "signature": _SIG,
                            "snippet": [header.read_text().splitlines()[2]],
                        },
                        {
                            "type": "function",
                            "file": str(wrapper),
                            "signature": (
                                "jlong NABaseMap_nativeCreateDuplicate"
                                "(JNIEnv *env, jobject obj, jlong addr)"
                            ),
                            "snippet": wrapper.read_text().splitlines(),
                        },
                        {
                            "type": "function",
                            "file": str(vmap),
                            "signature": "IVMapbaseInterface* CVMapControl::CreateDuplicate()",
                            "snippet": vmap.read_text().splitlines(),
                        },
                    ]
                }
            }
            nodes = extract_candidate_nodes(context)
            targets = _select_required_targets(nodes, ["CreateDuplicate()"])
        self.assertEqual(len(targets), 1)
        self.assertEqual(Path(targets[0]["file"]).resolve(), vmap.resolve())
        self.assertIn("CVMapControl::CreateDuplicate", targets[0]["function_signature"])


class HeaderInlineExtractionTests(unittest.TestCase):
    """文件提示驱动的精确 edit。"""

    def test_hint_edit_targets_header_not_cpp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            header, vmap, wrapper = _write_fixture(root)
            context = _code_context(header, vmap, wrapper)
            edits = extract_analysis_file_hint_edits(
                _analysis(),
                candidate_nodes=extract_candidate_nodes(context),
                code_roots=[str(root)],
            )
        self.assertEqual(len(edits), 1)
        self.assertEqual(Path(edits[0]["file"]).resolve(), header.resolve())
        self.assertEqual(edits[0]["function_signature"], _SIG)
        self.assertIn("return nullptr;", edits[0]["replacement_code"])

    def test_basename_hint_resolves_without_candidate(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            header, _, _ = _write_fixture(root)
            edits = extract_analysis_file_hint_edits(
                _analysis(),
                candidate_nodes=[],
                code_roots=[str(root)],
            )
        self.assertEqual(len(edits), 1)
        self.assertEqual(Path(edits[0]["file"]).resolve(), header.resolve())

    def test_quoted_original_is_not_an_edit(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            _, _, _ = _write_fixture(root)
            edits = extract_analysis_file_hint_edits(
                _analysis("return V_NULL;"),
                candidate_nodes=[],
                code_roots=[str(root)],
            )
        self.assertEqual(edits, [])

    def test_extractor_keeps_header_edit_when_required_target_is_cpp(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            header, vmap, wrapper = _write_fixture(root)
            context = _code_context(header, vmap, wrapper)
            out = FixCodeExtractorTool().execute({
                "analysis_text": _analysis(),
                "code_context": context,
                "code_roots": [str(root)],
                "required_targets": [{
                    "file": str(vmap),
                    "function_signature": "IVMapbaseInterface* CVMapControl::CreateDuplicate()",
                }],
            })
        self.assertTrue(out["success"])
        edits = out["fix_plan"]["edits"]
        self.assertEqual(len(edits), 1)
        self.assertEqual(Path(edits[0]["file"]).resolve(), header.resolve())
        self.assertEqual(edits[0]["function_signature"], _SIG)
        self.assertEqual(
            out["missing_required"],
            [{
                "file": str(vmap),
                "function_signature": "IVMapbaseInterface* CVMapControl::CreateDuplicate()",
            }],
        )


class HeaderInlineApplyTests(unittest.TestCase):
    """端到端落盘：头文件被修改，派生类 .cpp 不受影响。"""

    def test_apply_preserves_access_specifier_and_indent(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            header, vmap, wrapper = _write_fixture(root)
            context = _code_context(header, vmap, wrapper)
            out = FixCodeExtractorTool().execute({
                "analysis_text": _analysis(),
                "code_context": context,
                "code_roots": [str(root)],
            })
            result = CodeFixer().apply_fix_plan(
                out["fix_plan"],
                extract_candidate_nodes(context),
                [str(root)],
                backup_original_sources=False,
                code_context=context,
            )
            header_text = header.read_text()
            vmap_text = vmap.read_text()
        self.assertTrue(result.success)
        self.assertEqual(result.applied[0]["status"], "applied")
        self.assertIn("public:", header_text)
        self.assertIn("return nullptr;", header_text)
        self.assertIn("\tvirtual IVMapbaseInterface* CreateDuplicate()", header_text)
        self.assertNotIn("virtual", vmap_text)


if __name__ == "__main__":
    unittest.main()
