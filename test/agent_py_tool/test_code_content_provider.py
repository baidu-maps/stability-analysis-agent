#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
code_content_provider（当前版本）单元测试（精简版）

目标：验证“add2line 解析结果 + code_root”能够产出当前结构化数据与 analysis_guidance。
说明：历史旧版接口（CodeContext/CrashContext/PromptContent 等）已不再维护，
这里不再用旧接口来约束当前实现，避免为了兼容测试而改动核心逻辑。
"""

import unittest
import json
import sys
import tempfile
from pathlib import Path

project_root = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(project_root))

try:
    from tools.code_content_provider_tool import CodeContentProvider, GraphNode
except ImportError:  # 兼容部分环境仍使用旧包名
    from stability_analyzer_agent.tools import CodeContentProvider  # type: ignore
    GraphNode = None  # type: ignore

try:
    from workflows.crash_analysis_workflow import iOSCrashAnalyzeWorkflow
except ImportError:
    iOSCrashAnalyzeWorkflow = None  # type: ignore


@unittest.skipUnless(iOSCrashAnalyzeWorkflow is not None, "workflow import failed")
class TestBuildPromptFinalTip(unittest.TestCase):
    def test_shared_var_sections_in_final_tip(self):
        crash_id = "func|/tmp/x.cpp|void Foo::bar()"
        code_ctx = {
            "crash_summary": {
                "node_id": crash_id + " {",
                "crash_line_number": 10,
                "crash_line_code": "x = y;",
                "error_type": "SIGSEGV",
            },
            "graph": {
                "nodes": [
                    {
                        "id": crash_id,
                        "type": "function",
                        "signature": "void Foo::bar()",
                        "file": "/tmp/x.cpp",
                        "snippet": ["void Foo::bar() {", "  head = 0;", "}"],
                    },
                    {
                        "id": "func|/tmp/x.cpp|void Foo::baz()",
                        "type": "function",
                        "signature": "void Foo::baz()",
                        "file": "/tmp/x.cpp",
                        "snippet": ["void Foo::baz() {", "  tail = 0;", "}"],
                    },
                    {
                        "id": "var|head",
                        "type": "variable",
                        "name": "head",
                        "signature": "int* head;",
                    },
                ],
                "edges": [
                    {
                        "type": "use_shared_var",
                        "from_id": crash_id,
                        "to_id": "var|head",
                        "relation": "write",
                    },
                    {
                        "type": "use_shared_var",
                        "from_id": "func|/tmp/x.cpp|void Foo::baz()",
                        "to_id": "var|head",
                        "relation": "write",
                    },
                ],
                "call_chain_from_code": [{"nodes": [crash_id]}],
            },
            "code_context_options": {"max_shared_var_related_functions": 10},
        }
        resolved = {
            "resolved_frames": [
                {
                    "resolved_function": "bar()",
                    "resolved_file": "x.cpp",
                    "resolved_line": 10,
                }
            ]
        }
        wf = iOSCrashAnalyzeWorkflow()
        text = wf._build_prompt_final_tip({}, resolved, code_ctx, problem={})
        self.assertIn("### 共享成员与写路径交叉（崩溃点关联）", text)
        self.assertIn("head", text)
        self.assertIn("## 函数源码", text)
        self.assertNotIn("改码依据:", text)
        self.assertNotIn("本轮改码与引用范围", text)
        self.assertIn("- 文件: /tmp/x.cpp", text)
        self.assertIn("void Foo::baz()", text)

    def test_add2line_stack_frames_included_in_final_tip(self):
        crash_id = "func|/tmp/Crash.h|bool Crash::hit() const"
        stack_b = "func|/tmp/Caller.cpp|void Caller::run()"
        stack_c = "func|/tmp/Util.h|void Util::cleanup()"
        code_ctx = {
            "crash_summary": {
                "node_id": crash_id + " {",
                "crash_line_number": 10,
                "crash_line_code": "return flag;",
                "error_type": "SIGSEGV",
            },
            "graph": {
                "nodes": [
                    {
                        "id": crash_id,
                        "type": "function",
                        "signature": "bool Crash::hit() const",
                        "file": "/tmp/Crash.h",
                        "snippet": ["bool Crash::hit() const { return flag; }"],
                    },
                    {
                        "id": stack_b,
                        "type": "function",
                        "signature": "void Caller::run()",
                        "file": "/tmp/Caller.cpp",
                        "snippet": ["void Caller::run() {", "  hit();", "}"],
                    },
                    {
                        "id": stack_c,
                        "type": "function",
                        "signature": "void Util::cleanup()",
                        "file": "/tmp/Util.h",
                        "snippet": ["void Util::cleanup() {", "  run();", "}"],
                    },
                ],
                "edges": [],
                "call_chain_from_code": [
                    {
                        "id": "path_0",
                        "nodes": [crash_id],
                        "description": "inferred_from_add2line_stack_order",
                    }
                ],
                "call_chain_from_add2line": [
                    {
                        "thread_id": "t1",
                        "nodes": [crash_id, stack_b, stack_c],
                    }
                ],
                "stack_kept_original_indices": [0, 1, 2],
            },
        }
        resolved = {
            "resolved_frames": [
                {"resolved_function": "Crash::hit()", "resolved_file": "Crash.h", "resolved_line": 10},
                {"resolved_function": "Caller::run()", "resolved_file": "Caller.cpp", "resolved_line": 2},
                {"resolved_function": "Util::cleanup()", "resolved_file": "Util.h", "resolved_line": 1},
            ]
        }
        wf = iOSCrashAnalyzeWorkflow()
        text = wf._build_prompt_final_tip({}, resolved, code_ctx, problem={})
        self.assertIn("void Caller::run()", text)
        self.assertIn("void Util::cleanup()", text)
        self.assertIn("- 文件: /tmp/Caller.cpp", text)
        self.assertIn("按堆栈顺序解析的函数/帧语义列表", text)
        self.assertNotIn("根据日志中堆栈顺序解析的函数/帧语义列表", text)
        self.assertNotIn("[第1帧][源码函数]", text)

    def test_stack_adjacent_verified_path_high_confidence_in_final_tip(self):
        crash_id = (
            "func|/tmp/DemoTempl.h|void DemoDestructElements(TYPE* pElements, int iCount)"
        )
        release_all_id = (
            "func|/tmp/DemoMapControl.cpp|void DemoMapControl::ReleaseAllLayers()"
        )
        release_id = "func|/tmp/DemoLayer.cpp|void DemoLayer::Release()"
        code_ctx = {
            "crash_summary": {
                "node_id": crash_id + " {",
                "crash_line_number": 10,
                "crash_line_code": "pElements->~TYPE();",
                "error_type": "SIGSEGV",
            },
            "graph": {
                "nodes": [
                    {
                        "id": crash_id,
                        "type": "function",
                        "signature": "void DemoDestructElements(TYPE* pElements, int iCount)",
                        "file": "/tmp/DemoTempl.h",
                        "snippet": [
                            "template<class TYPE>",
                            "void DemoDestructElements(TYPE* pElements, int iCount) {",
                            "  pElements->~TYPE();",
                            "}",
                        ],
                    },
                    {
                        "id": release_all_id,
                        "type": "function",
                        "signature": "void DemoMapControl::ReleaseAllLayers()",
                        "file": "/tmp/DemoMapControl.cpp",
                        "snippet": [
                            "void DemoMapControl::ReleaseAllLayers() {",
                            "  player->Release();",
                            "}",
                        ],
                    },
                    {
                        "id": release_id,
                        "type": "function",
                        "signature": "void DemoLayer::Release()",
                        "file": "/tmp/DemoLayer.cpp",
                        "snippet": [
                            "void DemoLayer::Release() {",
                            "  DemoDelete(this);",
                            "}",
                        ],
                    },
                ],
                "edges": [
                    {
                        "type": "calls_stack_verified",
                        "from_id": release_all_id,
                        "to_id": release_id,
                    },
                    {
                        "type": "calls_stack_verified",
                        "from_id": release_id,
                        "to_id": crash_id,
                    },
                ],
                "evidence_summary": {
                    "has_stack_adjacent_verified_chain": True,
                    "has_calls_direct": False,
                    "auto_fix_allowed": True,
                },
                "call_chain_from_code": [
                    {
                        "nodes": [release_all_id, release_id, crash_id],
                        "description": "stack_adjacent_verified",
                    },
                    {
                        "nodes": [
                            "func|/tmp/DemoMapControl.cpp|void DemoMapControl::InvokeLayersReq(bool needLoad)",
                            crash_id,
                        ],
                        "description": "static_repo_inferred",
                    },
                ],
                "call_chain_from_add2line": [
                    {
                        "thread_id": "1",
                        "is_crash_thread": True,
                        "nodes": [crash_id, release_all_id],
                    }
                ],
            },
        }
        wf = iOSCrashAnalyzeWorkflow()
        text = wf._build_prompt_final_tip({}, {"resolved_frames": []}, code_ctx)
        self.assertIn("栈相邻帧 + 源码调用链已校验", text)
        self.assertIn("DemoMapControl::ReleaseAllLayers()", text)
        self.assertIn("DemoLayer::Release()", text)
        self.assertIn("DemoDestructElements", text)
        self.assertIn("路径2: 共", text)

    def test_evidence_gate_message_in_final_tip(self):
        crash_id = "func|/tmp/Crash.h|void Crash::hit()"
        stack_b = "func|/tmp/Caller.cpp|void Caller::run()"
        code_ctx = {
            "crash_summary": {"node_id": crash_id + " {", "crash_line_number": 10},
            "graph": {
                "nodes": [
                    {
                        "id": crash_id,
                        "type": "function",
                        "signature": "void Crash::hit()",
                        "file": "/tmp/Crash.h",
                        "snippet": ["void Crash::hit() { x=1; }"],
                    },
                    {
                        "id": stack_b,
                        "type": "function",
                        "signature": "void Caller::run()",
                        "file": "/tmp/Caller.cpp",
                        "snippet": ["void Caller::run() { hit(); }"],
                    },
                ],
                "edges": [
                    {"type": "calls_stack_order", "from_id": stack_b, "to_id": crash_id},
                ],
                "evidence_summary": {
                    "auto_fix_allowed": False,
                    "has_calls_stack_order": True,
                    "auto_fix_block_reason": "test block",
                },
                "call_chain_from_code": [
                    {
                        "nodes": [crash_id, stack_b],
                        "inference": "inferred_from_add2line_stack_order",
                    }
                ],
                "call_chain_from_add2line": [{"thread_id": "t", "nodes": [crash_id, stack_b]}],
            },
        }
        wf = iOSCrashAnalyzeWorkflow()
        text = wf._build_prompt_final_tip({}, {"resolved_frames": []}, code_ctx)
        self.assertIn("auto_fix_allowed", text)
        self.assertIn("auto_fix_allowed=false", text)
        self.assertIn("calls_stack_order", text)

    def test_symbol_only_prompt_omits_crash_line_number_and_suspicious_snippet(self):
        crash_id = "func|/tmp/mtl.mm|void DemoVertexBuffer::createPrivateBuffer()"
        code_ctx = {
            "crash_summary": {
                "node_id": crash_id + " {",
                "crash_line_number": 9,
                "crash_line_code": '#include "mtl.h"',
                "error_type": "SIGSEGV",
                "crash_location_source": "from_log_deduce",
                "crash_line_note": "启发式展示，不是指令级精确崩溃位置。",
            },
            "graph": {
                "nodes": [
                    {
                        "id": crash_id,
                        "type": "function",
                        "signature": "void DemoVertexBuffer::createPrivateBuffer()",
                        "file": "/tmp/mtl.mm",
                        "snippet": ["void DemoVertexBuffer::createPrivateBuffer() {", "}"],
                    }
                ],
                "edges": [],
            },
        }
        resolved = {
            "resolved_frames": [
                {
                    "resolved_function": "DemoVertexBuffer::createPrivateBuffer()",
                    "resolved_file": None,
                    "resolved_line": None,
                }
            ]
        }
        wf = iOSCrashAnalyzeWorkflow()
        text = wf._build_prompt_final_tip({}, resolved, code_ctx, problem={})
        self.assertNotIn("crash_line_number:", text)
        self.assertNotIn("crash_location_source:", text)
        self.assertNotIn("crash_line_note:", text)
        self.assertNotIn("## 可疑代码片段", text)
        self.assertNotIn("可疑崩溃代码行", text)
        self.assertNotIn("#include", text)
        self.assertIn("## 崩溃摘要", text)
        self.assertIn("崩溃点定位信息有限", text)
        self.assertNotIn("启发式展示，不是指令级精确崩溃位置。", text)
        self.assertNotIn("自栈顶向下优先", text)

    def test_add2line_prompt_includes_suspicious_snippet_without_summary_line_number(self):
        crash_id = "func|/tmp/Crash.cpp|void Crash::hit()"
        code_ctx = {
            "crash_summary": {
                "node_id": crash_id + " {",
                "crash_line_number": 42,
                "crash_line_code": "*ptr = 0;",
                "error_type": "SIGSEGV",
                "crash_location_source": "from_add2line",
            },
            "graph": {
                "nodes": [
                    {
                        "id": crash_id,
                        "type": "function",
                        "signature": "void Crash::hit()",
                        "file": "/tmp/Crash.cpp",
                        "snippet": ["void Crash::hit() {", "  *ptr = 0;", "}"],
                    }
                ],
                "edges": [],
            },
        }
        resolved = {
            "resolved_frames": [
                {
                    "resolved_function": "Crash::hit()",
                    "resolved_file": "/tmp/Crash.cpp",
                    "resolved_line": 42,
                }
            ]
        }
        wf = iOSCrashAnalyzeWorkflow()
        text = wf._build_prompt_final_tip({}, resolved, code_ctx, problem={})
        self.assertNotIn("- crash_line_number:", text)
        self.assertNotIn("crash_location_source:", text)
        self.assertIn("## 崩溃摘要", text)
        self.assertIn("/tmp/Crash.cpp:42", text)
        self.assertIn("*ptr = 0;", text)
        self.assertIn("Crash::hit() (/tmp/Crash.cpp:42)", text)
        self.assertIn("根据日志中堆栈顺序解析的函数/帧语义列表", text)
        self.assertIn("void Crash::hit()", text)
        self.assertNotIn("## 可疑代码片段", text)
        self.assertNotIn("日志崩溃线程栈业务库帧", text)

    def test_structured_crash_point_merges_location_section_into_summary(self):
        crash_id = "func|/tmp/Crash.cpp|void Crash::hit()"
        code_ctx = {
            "crash_summary": {
                "node_id": crash_id + " {",
                "crash_line_number": 42,
                "crash_line_code": "*ptr = 0;",
                "error_type": "SIGSEGV",
                "crash_location_source": "from_add2line",
                "analysis_entry_file": "/tmp/Crash.cpp",
                "analysis_entry_function": "void Crash::hit()",
            },
            "graph": {
                "nodes": [
                    {
                        "id": crash_id,
                        "type": "function",
                        "signature": "void Crash::hit()",
                        "file": "/tmp/Crash.cpp",
                        "snippet": ["void Crash::hit() {", "  *ptr = 0;", "}"],
                    }
                ],
                "edges": [],
            },
        }
        resolved = {
            "resolved_frames": [
                {
                    "resolved_function": "Crash::hit()",
                    "resolved_file": "/tmp/Crash.cpp",
                    "resolved_line": 42,
                }
            ]
        }
        wf = iOSCrashAnalyzeWorkflow()
        text = wf._build_prompt_final_tip({}, resolved, code_ctx, problem={})
        self.assertIn("## 崩溃摘要", text)
        self.assertIn("Crash::hit() (/tmp/Crash.cpp:42)", text)
        self.assertIn("*ptr = 0;", text)
        self.assertNotIn("## 崩溃点定位", text)
        self.assertNotIn("可疑单行", text)

    def test_non_crash_thread_analysis_entry_is_not_rendered_as_crash_line(self):
        crash_id = "func|/tmp/DemoTaskQueue.cpp|void Loop(void)"
        code_ctx = {
            "crash_summary": {
                "error_type": "SIGSEGV",
                "crash_thread_id": "21840",
                "crash_thread_name": "main",
                "is_main_thread_crash": True,
                "crash_thread_has_business_frames": False,
                "selected_analysis_thread_id": "worker",
                "selected_analysis_thread_name": "22985",
                "selected_analysis_is_crash_thread": False,
                "selected_analysis_is_main_thread": False,
                "selected_analysis_confidence": "investigation_hint",
                "selected_analysis_note": "当前源码上下文来自其它业务线程。",
                "attributed_crash_location_status": "unresolved_crash_thread_no_business_frame",
                "analysis_entry_file": "/tmp/DemoTaskQueue.cpp",
                "analysis_entry_function": "void Loop(void)",
                "analysis_entry_line_number": 294,
                "analysis_entry_line_code": "while (!m_stop && m_tasks.empty())",
                "crash_line_number": None,
                "crash_line_code": None,
                "crash_location_source": "unresolved_crash_thread_no_business_frame",
            },
            "graph": {
                "nodes": [
                    {
                        "id": crash_id,
                        "type": "function",
                        "signature": "void Loop(void)",
                        "file": "/tmp/DemoTaskQueue.cpp",
                        "snippet": ["void Loop(void) {", "  while (!m_stop && m_tasks.empty()) {", "  }", "}"],
                    }
                ],
                "edges": [],
                "call_chain_from_code": [{"nodes": [crash_id]}],
                "call_chain_from_add2line": [
                    {
                        "thread_id": "22985",
                        "thread_name": "worker",
                        "is_crash_thread": False,
                        "is_main_thread": False,
                        "nodes": [crash_id],
                    }
                ],
            },
        }
        resolved = {
            "resolved_threads": [
                {
                    "tid": "21840",
                    "is_crash_thread": True,
                    "is_main_thread": True,
                    "frames": [{"module": "libace_compatible.z.so"}],
                },
                {
                    "tid": "22985",
                    "name": "worker",
                    "is_crash_thread": False,
                    "is_main_thread": False,
                    "frames": [
                        {
                            "resolved_function": "void Loop(void)",
                            "resolved_file": "/tmp/DemoTaskQueue.cpp",
                            "resolved_line": 298,
                            "module": "libapp.so",
                        }
                    ],
                },
            ]
        }
        wf = iOSCrashAnalyzeWorkflow()
        text = wf._build_prompt_final_tip({}, resolved, code_ctx, problem={})
        self.assertIn("结论：无法在日志崩溃线程上确定崩溃源码行", text)
        self.assertNotIn("根据日志中堆栈顺序解析的函数/帧语义列表", text)
        self.assertNotIn("[第1帧][源码函数]", text)
        self.assertNotIn("## 按线程符号化结果（02）", text)
        self.assertIn("崩溃承载线程/现象线程", text)
        self.assertIn("优先分析下文其它包含业务帧的线程", text)
        self.assertNotIn("日志崩溃线程栈业务库帧", text)
        self.assertNotIn("日志标记的崩溃线程栈帧未命中你提供的库目录", text)
        self.assertIn("## 代码结构线索", text)
        self.assertIn("线程ID=22985 线程名=worker", text)
        self.assertIn("非崩溃线程，非主线程", text)
        self.assertNotIn("崩溃线程=否", text)
        self.assertNotIn("crash=no", text)
        self.assertNotIn("tid=", text)
        self.assertNotIn("## 崩溃点定位", text)
        self.assertNotIn("当前业务分析入口", text)
        self.assertNotIn("业务排查入口上下文", text)
        self.assertNotIn("入口说明:", text)
        self.assertNotIn("可疑单行", text)
        self.assertNotIn("崩溃所属类骨架", text)

    def test_owner_class_context_not_in_prompt_summary(self):
        crash_id = "func|/tmp/mtl.mm|void DemoVertexBuffer::createPrivateBuffer()"
        skel_id = "class_skeleton|/tmp/mtl_render_vertex_buffer.mm|DemoVertexBuffer"
        code_ctx = {
            "crash_summary": {
                "node_id": crash_id + " {",
                "error_type": "SIGSEGV",
                "selected_analysis_is_crash_thread": True,
                "owner_class_node_id": skel_id,
            },
            "graph": {
                "nodes": [
                    {
                        "id": crash_id,
                        "type": "function",
                        "signature": "void DemoVertexBuffer::createPrivateBuffer()",
                        "file": "/tmp/mtl.mm",
                        "snippet": ["void DemoVertexBuffer::createPrivateBuffer() {", "}"],
                    },
                    {
                        "id": skel_id,
                        "type": "class_skeleton",
                        "class_name": "DemoVertexBuffer",
                        "file": "/tmp/mtl_render_vertex_buffer.mm",
                        "skeleton": "class DemoVertexBuffer {\n};",
                        "member_fields": ["VertexFormatInvalid", "_buffer"],
                    },
                ],
                "edges": [],
            },
        }
        wf = iOSCrashAnalyzeWorkflow()
        text = wf._build_prompt_final_tip({}, {"resolved_frames": []}, code_ctx, problem={})
        self.assertNotIn("### 崩溃所属类型/类上下文", text)
        self.assertNotIn("definition_file:", text)
        self.assertNotIn("member_fields:", text)
        self.assertNotIn("- class_name:", text)
        self.assertNotIn("owner_class_context", text)
        self.assertIn("### 崩溃所属类骨架（DemoVertexBuffer）", text)

    def test_owner_class_sync_keepalive_and_usage_examples_in_prompt(self):
        crash_id = "func|/tmp/demo_engine_control.cpp|Array<RenderStep> DemoEngineControl::GetDrawSteps()"
        skel_id = (
            "class_skeleton|/tmp/demo_engine_control.h|DemoEngineControl"
        )
        code_ctx = {
            "crash_summary": {
                "node_id": crash_id + " {",
                "error_type": "SIGSEGV",
                "selected_analysis_is_crash_thread": True,
                "owner_class_node_id": skel_id,
            },
            "graph": {
                "nodes": [
                    {
                        "id": crash_id,
                        "type": "function",
                        "signature": (
                            "Array<RenderStep> DemoEngineControl::GetDrawSteps()"
                        ),
                        "file": "/tmp/demo_engine_control.cpp",
                        "snippet": [
                            "Array<RenderStep> DemoEngineControl::GetDrawSteps()",
                            "{",
                            "    if (m_pCurrentItem) {",
                            "        return m_pCurrentItem->GetDrawSteps();",
                            "    }",
                            "    return Array<RenderStep>();",
                            "}",
                        ],
                    },
                    {
                        "id": "func|/tmp/demo_engine_control.cpp|GetRouteInfo",
                        "type": "function",
                        "signature": "DemoStatus DemoEngineControl::GetRouteInfo()",
                        "file": "/tmp/demo_engine_control.cpp",
                        "snippet": [
                            "DemoStatus DemoEngineControl::GetRouteInfo()",
                            "{",
                            "\tm_clRouteInfoMutex.Lock( V_INFINITY_WAIT );",
                            "\t// copy",
                            "\tm_clRouteInfoMutex.Unlock();",
                            "}",
                        ],
                    },
                    {
                        "id": skel_id,
                        "type": "class_skeleton",
                        "class_name": "DemoEngineControl",
                        "file": "/tmp/demo_engine_control.h",
                        "skeleton": (
                            "class DemoEngineControl {\n"
                            "\tCNMutex m_clRouteInfoMutex;\n"
                            "\tDemoRoute* m_pCurrentItem;\n"
                            "};\n"
                        ),
                        "member_fields": ["m_clRouteInfoMutex", "m_pCurrentItem"],
                    },
                ],
                "edges": [],
            },
        }
        wf = iOSCrashAnalyzeWorkflow()
        text = wf._build_prompt_final_tip({}, {"resolved_frames": []}, code_ctx, problem={})
        self.assertIn("### 关键同步与共享成员（DemoEngineControl，压缩保活）", text)
        self.assertIn("m_clRouteInfoMutex", text)
        self.assertIn("m_clRouteInfoMutex.Lock", text)
        self.assertIn("无接收者的 Lock()/Unlock()", text)
        # keepalive 出现在任务节之前
        self.assertLess(
            text.find("### 关键同步与共享成员"),
            text.find("# 崩溃分析任务"),
        )

    def test_fix_output_prompt_omits_no_change_optional_sections(self):
        crash_id = "func|/tmp/Crash.cpp|void Crash::hit()"
        code_ctx = {
            "crash_summary": {"node_id": crash_id + " {", "error_type": "SIGSEGV"},
            "graph": {
                "nodes": [
                    {
                        "id": crash_id,
                        "type": "function",
                        "signature": "void Crash::hit()",
                        "file": "/tmp/Crash.cpp",
                        "snippet": ["void Crash::hit() {", "}"],
                    }
                ],
                "edges": [],
            },
        }
        wf = iOSCrashAnalyzeWorkflow()
        text = wf._build_prompt_final_tip({}, {"resolved_frames": []}, code_ctx, problem={})
        self.assertNotIn("**可选提供**", text)
        self.assertNotIn("无需修改但与根因相关", text)
        self.assertNotIn("#### 无需修改但关键相关的函数", text)
        self.assertIn("「需要修改的函数（必改）」与「修复代码」必须一一对应", text)
        self.assertIn("**禁止**单独列出「无需修改的函数」章节", text)
        self.assertIn("建议修改的函数", text)
        self.assertIn("主根因", text)
        self.assertIn("多假说分级", text)
        self.assertIn("带 `// ...` /「其他成员」占位的 class/struct 骨架", text)
        self.assertIn("崩溃函数必须列入「需要修改的函数（必改）」", text)

    def test_unlocated_crash_symbol_is_not_a_required_edit(self):
        """前端崩溃点无源码时不可改；调用链上已定位的 native 函数可以改。"""
        native_id = "func|/tmp/player.cpp|void Player::read_thread()"
        code_ctx = {
            "crash_summary": {
                "node_id": "",
                "error_type": "SIGKILL",
                "analysis_entry_function": "-[FeedDict objectForKey:]",
            },
            "graph": {
                "nodes": [
                    {
                        "id": native_id,
                        "type": "function",
                        "signature": "void Player::read_thread()",
                        "file": "/tmp/player.cpp",
                        "snippet": [
                            "void Player::read_thread() {",
                            "  wait();",
                            "}",
                        ],
                    }
                ],
                "edges": [],
                "stack_function_symbols": [
                    {"function": "-[FeedDict objectForKey:]", "module": "App"},
                    {"function": "Player::read_thread()", "module": "player"},
                ],
                "call_chain_from_add2line": [
                    {"thread_id": "1", "is_crash_thread": True, "nodes": [native_id]},
                ],
            },
        }
        wf = iOSCrashAnalyzeWorkflow()
        text = wf._build_prompt_final_tip({}, {"resolved_frames": []}, code_ctx, problem={})
        self.assertIn("## 源码边界", text)
        self.assertIn("`-[FeedDict objectForKey:]`", text)
        self.assertIn("`void Player::read_thread()`", text)
        self.assertIn("禁止列入「需要修改的函数（必改）」", text)
        self.assertNotIn("崩溃函数必须列入「需要修改的函数（必改）」", text)
        self.assertIn("顶层帧只是主线程卡住的位置", text)
        self.assertIn("不要因为被定位到就修改等待本身", text)
        self.assertIn("`ThreadPool::expand_pool`", text)
        self.assertNotIn("没有调用/共享数据关系时，不要设置 propose_fix", text)


class TestCodeContentProviderV2(unittest.TestCase):
    def setUp(self):
        self.test_dir = tempfile.mkdtemp()
        self.code_root = Path(self.test_dir)

        (self.code_root / "main.cpp").write_text(
            (
                '#include <iostream>\n'
                '#include "my_lib.h"\n'
                "\n"
                "int main() {\n"
                "    call_example_function();\n"
                "    return 0;\n"
                "}\n"
            ),
            encoding="utf-8",
        )

        (self.code_root / "my_lib.h").write_text(
            (
                "#pragma once\n"
                'extern "C" { void call_example_function(); }\n'
            ),
            encoding="utf-8",
        )

        self.my_lib_cpp = self.code_root / "my_lib.cpp"
        self.my_lib_cpp.write_text(
            (
                '#include "my_lib.h"\n'
                "void call_example_function() {\n"
                "    int* ptr = nullptr;\n"
                "    *ptr = 42;  // crash\n"
                "}\n"
            ),
            encoding="utf-8",
        )

        crash_line = 1
        for i, line in enumerate(self.my_lib_cpp.read_text(encoding="utf-8").splitlines(), start=1):
            if "*ptr = 42" in line:
                crash_line = i
                break

        self.sample_add2line_json = json.dumps(
            {
                "resolved_frames": [
                    {
                        "address": "0x0000000100001234",
                        "resolved_function": "call_example_function()",
                        "resolved_file": "my_lib.cpp",
                        "resolved_line": crash_line,
                    },
                    {
                        "address": "0x0000000100001567",
                        "resolved_function": "main()",
                        "resolved_file": "main.cpp",
                        "resolved_line": 1,
                    },
                ],
                "os_type": "macos",
                "success_count": 2,
                "total_count": 2,
                "library_path": "/path/to/library",
            },
            ensure_ascii=False,
        )

    def tearDown(self):
        import shutil

        shutil.rmtree(self.test_dir, ignore_errors=True)

    def test_is_supported_file(self):
        p = CodeContentProvider(code_parser_backend="regex")
        self.assertTrue(p._is_supported_file("a.cpp"))
        self.assertTrue(p._is_supported_file("a.h"))
        self.assertFalse(p._is_supported_file("a.zip"))

    def test_named_function_wins_when_compile_line_is_elsewhere(self):
        """编译时行号落在别的函数里时，按符号函数名提取。"""
        import os

        path = os.path.join(self.test_dir, "VMapControl.cpp")
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(
                "void Init() {\n"
                "    int heatmap = 1;\n"
                "}\n"
                "void RemoveMapControl() {\n"
                "    int gone = 1;\n"
                "}\n"
            )
        provider = CodeContentProvider(code_parser_backend="regex")
        found = provider._extract_crash_function(
            "CVMapControl::RemoveMapControl()::$_0::operator()() const",
            path,
            2,
            [self.test_dir],
        )
        self.assertIsNotNone(found)
        self.assertIn("RemoveMapControl", found.signature)
        self.assertNotIn("heatmap", "\n".join(found.snippet))
        self.assertIn("gone", "\n".join(found.snippet))

    def test_code_content_provider_v2_output(self):
        p = CodeContentProvider(code_parser_backend="regex")
        out = json.loads(p.code_content_provider(self.sample_add2line_json, str(self.code_root)))

        for key in [
            "graph",
            "diagnostics",
            "location_trace",
        ]:
            self.assertIn(key, out)

        self.assertIn("nodes", out["graph"])
        self.assertEqual(out["diagnostics"]["code_parser_backend"], "regex")
        trace = out["location_trace"]
        self.assertIn("steps", trace)
        locate_steps = [
            step for step in trace["steps"] if step.get("kind") == "find_source_file"
        ]
        self.assertTrue(locate_steps)
        self.assertTrue(all(step.get("success") for step in locate_steps))

    def test_extract_shared_vars_skips_cpp_type_names(self):
        """std::string 等类型名不得作为共享变量候选。"""
        p = CodeContentProvider(code_parser_backend="regex")
        code = (
            "static napi_value Foo(napi_env env) {\n"
            "    std::string strJson = \"{}\";\n"
            "    napi_value item = nullptr;\n"
            "    return item;\n"
            "}\n"
        )
        shared = p._extract_shared_variables_from_code(code)
        self.assertNotIn("string", shared)
        self.assertNotIn("std", shared)

    def test_extract_class_name_rejects_namespace_only_prefix(self):
        """addr2line 的 ns::free_func 不得把命名空间当成 owner 类。"""
        p = CodeContentProvider(code_parser_backend="regex")
        root = Path(self.test_dir) / "ns_only"
        root.mkdir(parents=True, exist_ok=True)
        cpp = root / "napi.cpp"
        cpp.write_text(
            "namespace demo_fw {\n"
            "static int NapiDemo_GetNearObject() { return 0; }\n"
            "}\n",
            encoding="utf-8",
        )
        cls = p._extract_class_name_from_resolved(
            "demo_fw::NapiDemo_GetNearObject(napi_env env)",
            crash_file=str(cpp),
            code_roots=[str(root.resolve())],
        )
        self.assertIsNone(cls)

    def test_extract_class_name_accepts_real_class_member(self):
        p = CodeContentProvider(code_parser_backend="regex")
        root = Path(self.test_dir) / "cls_member"
        root.mkdir(parents=True, exist_ok=True)
        (root / "Worker.h").write_text(
            "class Worker {\npublic:\n    void Loop();\n};\n",
            encoding="utf-8",
        )
        cpp = root / "Worker.cpp"
        cpp.write_text("void Worker::Loop() { while (true) {} }\n", encoding="utf-8")
        cls = p._extract_class_name_from_resolved(
            "Worker::Loop()",
            crash_file=str(cpp),
            code_roots=[str(root.resolve())],
        )
        self.assertEqual(cls, "Worker")

    def test_merge_class_field_usage_into_shared_vars(self):
        """成员函数内未写 this-> 的成员名，应能从类定义合并进共享变量候选。"""
        root = Path(self.test_dir) / "cls_merge"
        root.mkdir(parents=True, exist_ok=True)
        (root / "Foo.h").write_text(
            "class Foo {\npublic:\n    int head;\n    int tail;\n};\n",
            encoding="utf-8",
        )
        cpp = root / "Foo.cpp"
        cpp.write_text(
            "void Foo::bar() {\n    head = tail;\n}\n",
            encoding="utf-8",
        )
        p = CodeContentProvider(code_parser_backend="regex")
        merged = p._merge_class_field_usage_into_shared_vars(
            [],
            "head = tail;",
            "Foo::bar",
            str(cpp),
            [str(root.resolve())],
        )
        self.assertIn("head", merged)
        self.assertIn("tail", merged)

    def test_resolve_stack_adjacent_indirect_chain_release_to_vdestruct(self):
        """ReleaseAllLayers -> Release -> DemoDelete 桥接应能连通 DemoDestructElements。"""
        root = Path(self.test_dir) / "stack_chain"
        root.mkdir(parents=True, exist_ok=True)
        templ = root / "DemoTempl.h"
        templ.write_text(
            "template<class TYPE>\n"
            "void DemoDestructElements(TYPE* pElements, int iCount) {\n"
            "  pElements->~TYPE();\n"
            "}\n"
            "template<class TYPE>\n"
            "void DemoDelete(TYPE* pObjects) {\n"
            "  DemoDestructElements<TYPE>(pObjects, 1);\n"
            "}\n",
            encoding="utf-8",
        )
        vmap = root / "DemoMapControl.cpp"
        vmap.write_text(
            "void DemoMapControl::ReleaseAllLayers() {\n"
            "  DemoLayer* player = nullptr;\n"
            "  player->Release();\n"
            "}\n",
            encoding="utf-8",
        )
        base = root / "DemoLayer.cpp"
        base.write_text(
            "void DemoLayer::Release() {\n"
            "  DemoDelete(this);\n"
            "}\n",
            encoding="utf-8",
        )
        code_roots = [str(root.resolve())]
        p = CodeContentProvider(code_parser_backend="regex")
        p.current_code_roots = code_roots

        crash_node = GraphNode(
            id="crash",
            type="function",
            name="DemoDestructElements",
            file=str(templ.resolve()),
            signature="void DemoDestructElements(TYPE* pElements, int iCount)",
            snippet=templ.read_text(encoding="utf-8").splitlines()[:5],
        )
        outer_node = GraphNode(
            id="outer",
            type="function",
            name="ReleaseAllLayers",
            file=str(vmap.resolve()),
            signature="void DemoMapControl::ReleaseAllLayers()",
            snippet=vmap.read_text(encoding="utf-8").splitlines(),
        )
        nodes: dict = {}

        def register_graph_node(gn):
            sig = (gn.signature or gn.name or "").strip()
            nid = f"func|{gn.file}|{sig}"
            if nid not in nodes:
                nodes[nid] = GraphNode(
                    id=nid,
                    type="function",
                    name=gn.name,
                    file=gn.file,
                    signature=sig,
                    snippet=gn.snippet,
                )
            return nid

        chain_ids = p._resolve_stack_adjacent_call_chain_ids(
            outer_node,
            crash_node,
            code_roots,
            [str(vmap.resolve()), str(base.resolve()), str(templ.resolve())],
            register_graph_node,
        )
        self.assertIsNotNone(chain_ids)
        self.assertGreaterEqual(len(chain_ids), 3)
        sigs = [nodes[cid].signature for cid in chain_ids]
        self.assertTrue(any("ReleaseAllLayers" in s for s in sigs))
        self.assertTrue(any("Release" in s and "ReleaseAllLayers" not in s for s in sigs))
        self.assertTrue(any("DemoDestructElements" in s for s in sigs))

    def test_objc_mm_function_snippet_excludes_namespace_macro(self):
        """readlines + 函数体提取不应产生双换行，snippet 不得从 NAMESPACE 宏起跨函数。"""
        mm = self.code_root / "mtl_render_vertex_buffer.mm"
        mm.write_text(
            '#include "mtl_render_vertex_buffer.h"\n\n'
            "NAMESPACE_BAIDU_VI_BEGIN\n\n"
            "void DemoVertexBuffer::createPrivateBuffer(id<MTLDevice> device, id<MTLCommandQueue> commandQueue, id<MTLBuffer> sharedBuffer)\n"
            "{\n"
            "    @autoreleasepool\n"
            "    {\n"
            "        id<MTLCommandBuffer> cmd_buffer = [commandQueue commandBuffer];\n"
            "    }\n"
            "}\n\n"
            "DemoVertexBuffer::DemoVertexBuffer(id<MTLDevice> device, size_t len, StorageMode type)\n"
            "{\n"
            "    if (device) {\n"
            "        _buffer = nil;\n"
            "    }\n"
            "}\n\n"
            "NAMESPACE_BAIDU_VI_END\n",
            encoding="utf-8",
        )
        sig = (
            "void DemoVertexBuffer::createPrivateBuffer(id<MTLDevice> device, "
            "id<MTLCommandQueue> commandQueue, id<MTLBuffer> sharedBuffer)"
        )
        p = CodeContentProvider(code_parser_backend="regex")
        p.current_code_roots = [str(self.code_root.resolve())]
        cf = p._extract_crash_function(sig, str(mm.resolve()), 5, [str(self.code_root.resolve())])
        self.assertIsNotNone(cf)
        self.assertEqual(cf.snippet_start_line, 5)
        self.assertEqual(cf.snippet_end_line, 11)
        self.assertTrue(cf.snippet[0].startswith("void DemoVertexBuffer::createPrivateBuffer"))
        self.assertFalse(any("NAMESPACE_BAIDU_VI_BEGIN" in ln for ln in cf.snippet))
        self.assertFalse(any("size_t len" in ln for ln in cf.snippet))
        self.assertEqual(len(cf.snippet), cf.snippet_end_line - cf.snippet_start_line + 1)

        refined_snippet, ss, se = p._refine_function_snippet_bounds(
            str(mm.resolve()), cf.snippet, sig, cf.snippet_start_line, cf.snippet_end_line
        )
        self.assertEqual(ss, 5)
        self.assertEqual(se, 11)
        self.assertEqual(refined_snippet[0], cf.snippet[0])

    def test_complete_crash_snippet_allows_auto_fix_without_graph_edges(self) -> None:
        """崩溃函数正文已完整时，即使没有图边也允许对该函数改码。"""
        crash_id = "func|/tmp/style_theme.cpp|VVoid CVStyleScene::Unload()"
        nodes = [{
            "id": crash_id,
            "type": "function",
            "signature": "VVoid CVStyleScene::Unload()",
            "snippet": [
                "VVoid CVStyleScene::Unload()",
                "{",
                "    V_free(it->second);",
                "}",
            ],
        }]
        provider = CodeContentProvider()
        self.assertTrue(provider._crash_node_has_complete_snippet(nodes, crash_id))
        summary = provider._build_graph_evidence_summary(
            [],
            crash_id,
            crash_snippet_complete=True,
        )
        self.assertTrue(summary["auto_fix_allowed"])
        self.assertTrue(summary["crash_function_snippet_complete"])
        self.assertIsNone(summary["auto_fix_block_reason"])

    def test_timeout_placeholder_snippet_does_not_allow_auto_fix(self) -> None:
        """超时占位文本不能当作完整崩溃函数源码。"""
        crash_id = "func|/tmp/style_theme.cpp|VVoid CVStyleScene::Unload()"
        nodes = [{
            "id": crash_id,
            "snippet": ["（代码上下文整阶段超时，未完成源码提取）"],
        }]
        provider = CodeContentProvider()
        self.assertFalse(provider._crash_node_has_complete_snippet(nodes, crash_id))
        summary = provider._build_graph_evidence_summary([], crash_id)
        self.assertFalse(summary["auto_fix_allowed"])
        self.assertIn("完整可替换函数体", summary["auto_fix_block_reason"])


class HarmonyArkNapiLocationTests(unittest.TestCase):
    """鸿蒙行号为 0 的 NAPI 函数，以及 Ark 导出名，都要进入源码定位。"""

    def _write_sources(self, root: Path) -> tuple:
        header = root / "inc" / "vi" / "vos" / "VBase.h"
        source = root / "platform" / "Harmony" / "nativeSrc" / "napi" / "NapiMapInterface.cpp"
        header.parent.mkdir(parents=True)
        source.parent.mkdir(parents=True)
        header.write_text(
            "namespace _baidu_vi {\n"
            "struct tagQuadrangle {\n"
            "    tagQuadrangle() {\n"
            "        int ready = 0;\n"
            "        (void)ready;\n"
            "    }\n"
            "};\n"
            "}\n",
            encoding="utf-8",
        )
        source.write_text(
            "namespace _baidu_framework {\n"
            "static int NapiMapIF_GeoPointToScreenPoint(void* env, void* info)\n"
            "{\n"
            "    int value = 1;\n"
            "    return value;\n"
            "}\n"
            "static int NapiMapIF_TransformScreenPt(void* env, void* info)\n"
            "{\n"
            "    int value = 2;\n"
            "    return value;\n"
            "}\n"
            "}\n"
            "#define DECLARE_NAPI_FUNCTION(name, func) { name, func }\n"
            "static const int kDescs[] = {\n"
            "    DECLARE_NAPI_FUNCTION(\"NapiMapCtrl_TransformScreen\", NapiMapIF_TransformScreenPt),\n"
            "};\n",
            encoding="utf-8",
        )
        ferry = (
            "/root/ONLINE_SERVICE/other/ferry/task_workspace/baidu/mapclient/engine-dev/"
            "platform/Harmony/nativeSrc/napi/NapiMapInterface.cpp"
        )
        return header, source, ferry

    def _provider(self) -> CodeContentProvider:
        return CodeContentProvider(
            use_ctags_index=False,
            code_context_timeout_sec=60,
            find_source_timeout_sec=20,
            max_direct_callers=1,
            max_crash_caller_search_files=8,
            max_shared_var_related_functions=1,
            max_symbol_only_rescues=5,
        )

    def _stack(self, header: Path, ferry: str, os_type: str) -> str:
        payload = {
            "os_type": os_type,
            "resolved_threads": [{
                "tid": "1",
                "name": "main",
                "is_crash_thread": True,
                "frames": [
                    {
                        "address": "00000000003ea478",
                        "resolved_function": "_baidu_vi::tagQuadrangle::tagQuadrangle()",
                        "resolved_file": str(header),
                        "resolved_line": 3,
                        "module": "libapp_BaiduMapApplib.so",
                    },
                    {
                        "address": "00000000003f79c4",
                        "resolved_function": (
                            "_baidu_framework::NapiMapIF_GeoPointToScreenPoint(void*, void*)"
                        ),
                        "resolved_file": ferry,
                        "resolved_line": 0,
                        "module": "libapp_BaiduMapApplib.so",
                    },
                ],
            }],
        }
        return json.dumps(payload)

    def test_harmony_keeps_line_zero_napi_and_ark_export(self) -> None:
        """行号 0 的命名空间函数和 Ark 的 TransformScreen 都要抽到源码。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            header, _source, ferry = self._write_sources(root)
            provider = self._provider()
            raw = provider.code_content_provider(
                self._stack(header, ferry, "harmonyos"),
                [str(root)],
                ark_napi_frames=[{
                    "function": "NapiMapCtrl_TransformScreen",
                    "file": "NativeAPI.js",
                    "line": 165,
                }],
            )
        data = json.loads(raw)
        self.assertNotEqual(data.get("error_code"), "NO_EXTRACTABLE_CONTEXT", raw[:500])
        self.assertIn("NapiMapIF_GeoPointToScreenPoint", raw)
        self.assertIn("NapiMapIF_TransformScreenPt", raw)
        summary = json.dumps(data.get("crash_summary") or {}, ensure_ascii=False)
        self.assertNotIn("tagQuadrangle", summary)

    def test_android_does_not_import_ark_napi_frames(self) -> None:
        """非鸿蒙即使带了 Ark 帧，也不把 NAPI 导出名送进定位。"""
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            header, _source, ferry = self._write_sources(root)
            provider = self._provider()
            raw = provider.code_content_provider(
                self._stack(header, ferry, "android"),
                [str(root)],
                ark_napi_frames=[{
                    "function": "NapiMapCtrl_TransformScreen",
                    "file": "NativeAPI.js",
                    "line": 165,
                }],
            )
        self.assertNotIn("NapiMapIF_TransformScreenPt", raw)

    def test_harmony_helper_reads_only_napi_names(self) -> None:
        """平台判定之后，只收集 Ark 栈上的 Napi 导出名。"""
        from workflows.crash_analysis_workflow import harmony_ark_napi_frames, is_harmony_analysis

        parse_result = {
            "meta_info": {"os_type": "harmonyos"},
            "threads": [{
                "is_crash_thread": True,
                "frames": [
                    {"function": "NapiMapCtrl_TransformScreen", "layer": "arkts", "line": 165},
                    {"function": "pixelToLL", "layer": "arkts", "line": 418},
                ],
            }],
        }
        self.assertTrue(is_harmony_analysis(parse_result, {"os_type": "harmonyos"}))
        self.assertFalse(is_harmony_analysis({"meta_info": {"os_type": "android"}}, {}))
        names = [item["function"] for item in harmony_ark_napi_frames(parse_result)]
        self.assertEqual(names, ["NapiMapCtrl_TransformScreen"])


if __name__ == "__main__":
    unittest.main()


