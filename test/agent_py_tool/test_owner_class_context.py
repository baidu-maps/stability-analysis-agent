#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""owner_class_context 条件落盘与 graph 节点解析。"""

import tempfile
import unittest
from pathlib import Path

from tools.code_content_provider_tool import CodeContentProvider
from tools.owner_class_context import (
    build_class_skeleton_node,
    resolve_owner_class_from_code_context,
    should_persist_owner_class_from_crash_summary,
)


class TestOwnerClassContext(unittest.TestCase):
    def test_should_persist_requires_crash_thread(self):
        self.assertFalse(
            should_persist_owner_class_from_crash_summary(
                {
                    "selected_analysis_is_crash_thread": False,
                    "selected_analysis_confidence": "investigation_hint",
                    "attributed_crash_location_status": "unresolved_crash_thread_no_business_frame",
                }
            )
        )
        self.assertTrue(
            should_persist_owner_class_from_crash_summary(
                {
                    "selected_analysis_is_crash_thread": True,
                    "selected_analysis_confidence": "direct_crash_thread",
                    "attributed_crash_location_status": "resolved_to_business_frame",
                }
            )
        )

    def test_resolve_from_graph_node(self):
        node = build_class_skeleton_node(
            {
                "class_name": "Foo",
                "definition_file": "/tmp/Foo.cpp",
                "member_fields": ["m_x"],
                "class_body_excerpt": ["class Foo {", "};"],
                "skeleton": ["class Foo {", "  void bar();", "};"],
            }
        )
        code_ctx = {
            "crash_summary": {"owner_class_node_id": node["id"]},
            "graph": {"nodes": [node]},
        }
        resolved = resolve_owner_class_from_code_context(code_ctx)
        self.assertIsNotNone(resolved)
        self.assertEqual(resolved.get("class_name"), "Foo")
        self.assertEqual(resolved.get("definition_file"), "/tmp/Foo.cpp")
        self.assertEqual(resolved.get("member_fields"), ["m_x"])
        self.assertEqual(len(resolved.get("skeleton") or []), 3)

    def test_resolve_legacy_crash_summary_blob(self):
        code_ctx = {
            "crash_summary": {
                "owner_class_context": {
                    "class_name": "Legacy",
                    "definition_file": "/tmp/L.cpp",
                    "member_fields": [],
                    "skeleton": ["class Legacy {};"],
                    "class_body_excerpt": [],
                }
            },
            "graph": {"nodes": []},
        }
        resolved = resolve_owner_class_from_code_context(code_ctx)
        self.assertEqual(resolved.get("class_name"), "Legacy")

    def test_owner_snapshot_prefers_header_for_fields_and_skeleton(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            hdr = root / "widget.h"
            src = root / "widget.cpp"
            hdr.write_text(
                "class Widget {\n"
                "public:\n"
                "    int Get();\n"
                "private:\n"
                "    CNMutex m_clStateMutex;			/**< state guard */\n"
                "    void* m_pObj;				/**< obj ref */\n"
                "};\n",
                encoding="utf-8",
            )
            src.write_text(
                '#include "widget.h"\n'
                "int Widget::Get()\n"
                "{\n"
                "    return m_pObj ? 1 : 0;\n"
                "}\n",
                encoding="utf-8",
            )
            provider = CodeContentProvider()
            snap = provider._build_owner_class_context_snapshot(
                "Widget::Get",
                str(src),
                [str(root)],
            )
            self.assertIsNotNone(snap)
            self.assertTrue(str(snap.get("definition_file") or "").endswith("widget.h"))
            fields = set(snap.get("member_fields") or [])
            self.assertIn("m_clStateMutex", fields)
            self.assertIn("m_pObj", fields)
            skel = "\n".join(snap.get("skeleton") or [])
            self.assertIn("m_clStateMutex", skel)

    def test_build_class_skeleton_node_keeps_member_fields_without_skeleton_text(self):
        node = build_class_skeleton_node(
            {
                "class_name": "OnlyFields",
                "definition_file": "/tmp/OnlyFields.h",
                "member_fields": ["m_a", "m_bMutex"],
                "skeleton": [],
                "class_body_excerpt": [],
            }
        )
        self.assertEqual(node.get("member_fields"), ["m_a", "m_bMutex"])
        self.assertEqual(node.get("skeleton"), "")

    def test_related_class_skeleton_from_shared_member_methods(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            header = root / "Render.h"
            source = root / "Render.cpp"
            header.write_text(
                "class RenderBase {\n"
                "public:\n"
                "    std::shared_ptr<Node3D> getNode3D() {return m_spNode3D; }\n"
                "    void setNode3D();\n"
                "protected:\n"
                "    std::shared_ptr<Node3D> m_spNode3D;\n"
                "};\n",
                encoding="utf-8",
            )
            source.write_text(
                '#include "Render.h"\n'
                "void RenderBase::setNode3D()\n"
                "{\n"
                "    m_spNode3D.reset();\n"
                "}\n",
                encoding="utf-8",
            )
            provider = CodeContentProvider()
            provider.current_code_roots = [str(root)]
            nodes = [
                {
                    "type": "function",
                    "signature": "std::shared_ptr<Node3D> getNode3D() {return m_spNode3D; }",
                    "file": str(header),
                    "snippet": ["std::shared_ptr<Node3D> getNode3D() {return m_spNode3D; }"],
                },
                {
                    "type": "function",
                    "signature": "void RenderBase::setNode3D()",
                    "file": str(source),
                    "snippet": [
                        "void RenderBase::setNode3D()",
                        "{",
                        "    m_spNode3D.reset();",
                        "}",
                    ],
                },
            ]
            related = provider._build_related_class_skeleton_nodes(
                nodes, [str(root)], owner_ctx=None
            )
            self.assertTrue(related, related)
            names = {str(item.get("class_name")) for item in related}
            self.assertIn("RenderBase", names)
            blob = "\n".join(str(item.get("skeleton") or "") for item in related)
            self.assertIn("m_spNode3D", blob)


if __name__ == "__main__":
    unittest.main()
