#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""头文件内联默认虚函数的补丁提取与落盘回归。"""

from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.services.code_fixer import (
    CodeFixer,
    _candidate_node_from_defined_source,
    _extract_required_function_names_from_analysis,
    _select_required_targets,
    edit_allowed_by_prompt_complete_body,
    extract_analysis_file_hint_edits,
    extract_candidate_nodes,
    promote_read_file_function_candidates,
    sanitize_function_signature,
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

    def test_sanitize_strips_one_line_inline_body(self) -> None:
        self.assertEqual(
            sanitize_function_signature(
                "std::shared_ptr<Node3D> getNode3D() {return m_spNode3D; }"
            ),
            "std::shared_ptr<Node3D> getNode3D()",
        )
        self.assertEqual(
            sanitize_function_signature("int f(T x = T{})"),
            "int f(T x = T{})",
        )

    def test_qualified_replacement_applies_to_header_inline(self) -> None:
        """模型常输出 Class::method，目标却是头文件内联无限定名定义。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            header = root / "BmModelRenderObj.h"
            header.write_text(
                "class BmModelRenderBase {\n"
                "public:\n"
                "    std::shared_ptr<Node3D> getNode3D() {return m_spNode3D; }\n"
                "    std::shared_ptr<Node3D> m_spNode3D;\n"
                "};\n",
                encoding="utf-8",
            )
            signature = "std::shared_ptr<Node3D> getNode3D() {return m_spNode3D; }"
            code_context = {
                "graph": {
                    "nodes": [
                        {
                            "type": "function",
                            "file": str(header),
                            "signature": signature,
                            "snippet": [
                                "    std::shared_ptr<Node3D> getNode3D() {return m_spNode3D; }"
                            ],
                        }
                    ]
                }
            }
            plan = {
                "summary": "inline",
                "edits": [
                    {
                        "file": str(header),
                        "edit_type": "member_declaration",
                        "old_text": "    std::shared_ptr<Node3D> m_spNode3D;",
                        "new_text": (
                            "    std::shared_ptr<Node3D> m_spNode3D;\n"
                            "    mutable std::mutex m_spNode3DMutex;"
                        ),
                        "reason": "add mutex",
                    },
                    {
                        "file": str(header),
                        "function_signature": signature,
                        "replacement_code": (
                            "std::shared_ptr<Node3D> BmModelRenderBase::getNode3D()\n"
                            "{\n"
                            "    std::lock_guard<std::mutex> lock(m_spNode3DMutex);\n"
                            "    return m_spNode3D;\n"
                            "}\n"
                        ),
                        "reason": "test",
                    },
                ],
            }
            result = CodeFixer(llm_adapter=None).apply_fix_plan(
                plan,
                extract_candidate_nodes(code_context),
                [str(root)],
                backup_original_sources=False,
                code_context=code_context,
            )
            self.assertTrue(result.success, result.to_dict())
            text = header.read_text(encoding="utf-8")
            self.assertIn("lock(m_spNode3DMutex)", text)
            self.assertNotIn("BmModelRenderBase::getNode3D", text)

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

    def test_required_names_keep_objc_methods(self) -> None:
        """必改清单里的 ObjC 方法要能进入候选，不能只认带括号的 C++ 签名。"""
        names = _extract_required_function_names_from_analysis(
            "#### 需要修改的函数（必改，解释本次崩溃）\n"
            "- `ThreadPool::submit(const ThreadPoolTask& task_data)`\n"
            "- `- (void)p_updateApplicationState`\n"
            "- `- (NSDictionary *)debug_playInfoWith:(NSDictionary *)debugInfoDict`\n"
        )
        self.assertIn("ThreadPool::submit(const ThreadPoolTask& task_data)", names)
        self.assertIn("- (void)p_updateApplicationState", names)
        self.assertTrue(any("debug_playInfoWith:" in name for name in names))

    def test_promote_objc_method_from_read_file(self) -> None:
        """已读的 ObjC 方法在必改清单里时，补成可替换候选。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            source = root / "DuMediaApplicationStateMgr.m"
            source.write_text(
                "- (void)p_updateApplicationState {\n"
                "    if ([NSThread isMainThread]) {\n"
                "        self.cachedApplicationState = 0;\n"
                "    } else {\n"
                "        dispatch_sync(dispatch_get_main_queue(), ^{\n"
                "            self.cachedApplicationState = 0;\n"
                "        });\n"
                "    }\n"
                "}\n",
                encoding="utf-8",
            )
            analysis = (
                "#### 需要修改的函数（必改，解释本次崩溃）\n"
                "- `- (void)p_updateApplicationState`\n"
            )
            context = {"graph": {"nodes": []}}
            session = {
                "request_ledger": [
                    {
                        "type": "read_file",
                        "status": "success",
                        "file": str(source),
                    }
                ]
            }
            promoted = promote_read_file_function_candidates(
                context,
                analysis_text=analysis,
                context_session=session,
                code_roots=[str(root)],
            )
            self.assertEqual(len(promoted), 1)
            self.assertIn("p_updateApplicationState", promoted[0]["signature"])
            self.assertTrue(extract_candidate_nodes(context))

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

    def apply_edit(self, path, signature, replacement, nodes=()):
        return CodeFixer().apply_fix_plan(
            {"summary": "fix", "edits": [{"file": str(path), "function_signature": signature,
                                          "replacement_code": replacement}]},
            list(nodes), [str(path.parent)], backup_original_sources=False,
        )

    def test_qualified_then_missing_return_reuses_live_declaration(self):
        source = ("// 非 ASCII 字节不能导致落点偏移\n"
                  "class Cache {\r\npublic:\r\n\t[[nodiscard]]\r\n"
                  "\tstd::shared_ptr<Entry>\r\n\tget() {return ptr; }\r\n};\r\n")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Cache.hpp"
            path.write_bytes(source.encode())
            expected = source
            for spelling, old_body, new_body in [
                ("std::shared_ptr<Entry> Cache::get()", "{return ptr; }", "{ return latest; }"),
                ("get()", "{ return latest; }", "{ return cached; }"),
            ]:
                result = self.apply_edit(path, "Cache::get()", spelling + new_body)
                self.assertTrue(result.success, result.to_dict())
                expected = expected.replace(old_body, new_body)
                self.assertEqual(path.read_bytes(), expected.encode())
                self.assertIn("std::shared_ptr<Entry>", result.applied[0]["replaced_preview"])
                self.assertNotIn("Cache::get", result.applied[0]["diff"])

    def test_revision_on_previously_extra_qualified_definition(self):
        source = "struct Cache { private: Box<Entry> Cache::get() { return ptr; } };"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Cache.h"
            path.write_text(source)
            result = self.apply_edit(path, "Cache::get()", "get() { return latest; }")
            self.assertTrue(result.success, result.to_dict())
            self.assertEqual(path.read_text(), source.replace("Cache::get", "get").replace("ptr", "latest"))

    def test_qualified_target_selects_correct_span_even_if_snippet_is_identical(self):
        source = ("struct A { int value() { return 1; } };\n"
                  "struct B { int value() { return 1; } };\n")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Classes.h"
            path.write_text(source)
            # A stale name-only snippet points to A, with identical definition text.
            nodes = [{"file": str(path), "signature": "int value()", "snippet_start_line": 1,
                      "snippet": ["int value() { return 1; }"]}]
            result = self.apply_edit(path, "B::value()", "value() { return 2; }", nodes)
            self.assertTrue(result.success, result.to_dict())
            self.assertEqual(path.read_text(), source.replace("struct B { int value() { return 1;",
                                                              "struct B { int value() { return 2;"))

    def test_preserves_cv_ref_overloads_and_trailing_return(self):
        source = ("struct Query {\n"
                  "  auto read(long x) & -> int { return 0; }\n"
                  "  auto read(int x) & -> int { return 1; }\n"
                  "  auto read(int x) const & noexcept(false) -> int { return 2; }\n"
                  "  auto read(int x) && -> int { return 3; }\n};\n")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "Query.hxx"
            path.write_text(source)
            result = self.apply_edit(path, "auto Query::read(int) const & noexcept(false) -> int",
                                     "auto Query::read(\n int x\n) const& noexcept(false) -> int { return 9; }")
            self.assertTrue(result.success, result.to_dict())
            self.assertEqual(path.read_text(), source.replace("return 2;", "return 9;"))

    def test_unsafe_replacements_do_not_write(self):
        source = ("namespace left { struct A { long f(int x) const & {return x;} }; }\n"
                  "namespace right { struct A { long f(int x) const & {return x;} }; }\n")
        target = "long left::A::f(int x) const &"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "overloads.h"
            path.write_text(source)
            for sig, repl in [
                (target, "right::A::f(int x) const & {return 1;}"),
                (target, "f(long x) const & {return 1;}"),
                (target, "f(int y) const & {return y;}"),
                (target, "f(int x) && {return 1;}"),
                (target, "double f(int x) const & {return 1;}"),
                (target, "f(int x) const & {return 1;} int g() {return 0;}"),
                ("left::A::f(short x) const &", "f(int x) const & {return 1;}"),
                ("double left::A::f(int x) const &", "f(int x) const & {return 1;}"),
                ("left::A::f(int x) const & noexcept(false)", "f(int x) const & {return 1;}"),
                ("A::f(int x) const &", "f(int x) const & {return 1;}"),
                ("int g()", "f(int x) const & {return 1;}"),
            ]:
                with self.subTest(sig=sig, repl=repl):
                    result = self.apply_edit(path, sig, repl)
                    self.assertFalse(result.success, result.to_dict())
                    self.assertEqual(path.read_text(), source)
                    self.assertNotIn("diff", result.applied[0])

    def test_out_of_class_definition_and_overload_declaration_stay_qualified(self):
        source = ("struct A { const T& get() const; T get(int x); };\n"
                  "const T&\nA::get() const\n{ return value; }\n")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "A.cpp"
            path.write_text(source)
            result = self.apply_edit(path, "A::get() const", "get() const { return next; }")
            self.assertTrue(result.success, result.to_dict())
            self.assertEqual(path.read_text(), source.replace("return value;", "return next;"))

    def test_direct_helper_uses_parsed_body_not_braces_in_comments_or_strings(self):
        source = ('class A { int f(int x = T{1}) { const char *s = "}"; /* } */ return x; } };\n')
        new, old = CodeFixer.replace_function_block(
            source, "A::f(int x = T{1})", 'A::f(int x = T{1}) { return x + 1; }',
        )
        self.assertIn("return x;", old)
        self.assertEqual(new, 'class A { int f(int x = T{1}) { return x + 1; } };\n')

    def test_braced_default_and_trailing_semicolon_do_not_drop_const_selector(self):
        source = ("struct A {\n  int f(T x = T{}) {return 1;}\n"
                  "  int f(T x = T{}) const {return 2;}\n};\n")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "default.hpp"
            path.write_text(source)
            result = self.apply_edit(path, "A::f(T x = T{}) const;",
                                     'f(T x = T{}) const { /* } */ return 3; }')
            self.assertTrue(result.success, result.to_dict())
            self.assertEqual(path.read_text(), source.replace("return 2;", " /* } */ return 3; "))

    def test_constructors_are_not_missing_return_types(self):
        source = "struct A { int x; explicit A(int v) : x{v} { x++; } };"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "ctor.h"
            path.write_text(source)
            result = self.apply_edit(path, "A::A(int v)", "A(int v) : x{v} { x += 2; }")
            self.assertTrue(result.success, result.to_dict())
            expected = source.replace("x++;", "x += 2;")
            self.assertEqual(path.read_text(), expected)
            result = self.apply_edit(path, "A::A(int v)", "A(int v) : x{0} { x += 3; }")
            self.assertFalse(result.success)
            self.assertEqual(path.read_text(), expected)

    def test_unparsed_class_must_not_make_another_class_look_unique(self):
        source = ("class EXPORT_MACRO Hidden { public: int get() {return 1;} };\n"
                  "struct Visible { int get() {return 2;} };\n")
        new, old = CodeFixer.replace_function_block(source, "int get()", "get() { return 3; }")
        self.assertIsNone(old)
        self.assertEqual(new, source)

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
