#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""P2 契约：工具目录 / MCP、原生 function calling、记忆后端、输出报告、RAG 评测。"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from core.actions.catalog import (
    CONTEXT_TOOL_NAME,
    context_requests_from_tool_calls,
    export_tool_specs,
    to_anthropic_tools,
    to_mcp_tools,
    to_openai_tools,
)
from core.actions.mcp_server import McpServer
from core.memory.store import AgentMemory, EpisodicMemory, JsonDirBackend, SqliteBackend, backend_from_config
from core.orchestration.llm.function_calling import openai_tools_payload, parse_tool_calls
from core.output.report import RunReport, evaluation_section, present_analysis, render_json, render_markdown
from core.rag.eval import evaluate


class _Tool:
    """只读测试工具。"""

    def __init__(self):
        """定义一个只读工具。"""
        self.definition = SimpleNamespace(name="demo", description="demo tool",
                                          input_schema={"type": "object", "properties": {"x": {"type": "integer"}}},
                                          output_schema={}, category="analysis", risk="read_only",
                                          side_effect=False, requires_approval=False)

    def execute(self, data):
        """返回输入。"""
        return {"ok": True, "x": data.get("x")}


class _Registry:
    """最小注册表。"""

    def __init__(self):
        """注册 demo 工具。"""
        self.tool = _Tool()

    def list_all_tools(self):
        """工具名列表。"""
        return ["demo"]

    def get_tool(self, name):
        """按名取工具。"""
        return self.tool if name == "demo" else None


class ToolCatalogTests(unittest.TestCase):
    def test_export_and_formats(self):
        specs = export_tool_specs(_Registry())
        self.assertEqual(specs[0]["name"], CONTEXT_TOOL_NAME)
        self.assertEqual(len(to_openai_tools(specs)), 2)
        self.assertEqual(to_anthropic_tools(specs)[1]["input_schema"]["type"], "object")
        mcp = to_mcp_tools(specs)
        self.assertEqual(mcp[1]["inputSchema"]["type"], "object")
        self.assertTrue(mcp[1]["annotations"]["readOnlyHint"])

    def test_tool_calls_translate_to_context_requests(self):
        arguments = {"type": "function", "symbol": "Foo::bar", "reason": "看定义"}
        call = {"id": "1", "function": {"name": CONTEXT_TOOL_NAME, "arguments": json.dumps(arguments)}}
        requests = context_requests_from_tool_calls([call])
        self.assertEqual(requests[0]["symbol"], "Foo::bar")
        self.assertEqual(context_requests_from_tool_calls([{"function": {"name": "other", "arguments": "{}"}}]), [])

    def test_openai_payload_and_parse(self):
        payload = openai_tools_payload([{"name": "a", "input_schema": {"type": "object"}}])
        self.assertEqual(payload[0]["function"]["name"], "a")
        calls = parse_tool_calls({"tool_calls": [{"id": "x", "function": {"name": "a", "arguments": "{\"k\":1}"}}]})
        self.assertEqual(calls[0]["function"]["arguments"], {"k": 1})
        self.assertIsNone(parse_tool_calls({"tool_calls": []}))

    def test_mcp_server_lists_and_calls_through_gateway(self):
        class _Gateway:
            def execute(self, name, tool, data):
                return {"echo": data}

        server = McpServer(_Registry(), gateway=_Gateway())
        listed = server.handle({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        self.assertEqual(len(listed["result"]["tools"]), 1)
        called = server.handle({
            "jsonrpc": "2.0", "id": 2, "method": "tools/call",
            "params": {"name": "demo", "arguments": {"x": 3}},
        })
        self.assertEqual(json.loads(called["result"]["content"][0]["text"])["echo"]["x"], 3)
        unknown = server.handle({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "nope"}})
        self.assertEqual(unknown["error"]["code"], -32601)
        self.assertIsNone(server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}))


class MemoryBackendTests(unittest.TestCase):
    def test_backends_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            for backend in (JsonDirBackend(Path(tmp) / "j"), SqliteBackend(Path(tmp) / "m.sqlite3"),
                            backend_from_config({"backend": "json", "path": str(Path(tmp) / "c")})):
                backend.put("ns", "k", {"v": 1})
                self.assertEqual(backend.get("ns", "k"), {"v": 1})
                self.assertEqual([k for k, _ in backend.items("ns")], ["k"])
                self.assertTrue(backend.delete("ns", "k"))
                self.assertIsNone(backend.get("ns", "k"))

    def test_agent_memory_isolates_runs(self):
        memory = AgentMemory(run_id="r1")
        memory.working.remember("focus", {"goal": "x"})
        self.assertEqual(memory.working.recall("focus"), {"goal": "x"})
        self.assertEqual(AgentMemory(run_id="r2").working.recall("focus"), None)
        self.assertIn("observations", memory.working.snapshot())


class OutputReportTests(unittest.TestCase):
    def _result(self, blocks_apply):
        return {"status": "success", "analysis": "正文", "termination_reason": "model_final",
                "metadata": {"structured_analysis": {"root_cause": "x"}},
                "context_session": {"plan_execution": {"counts": {"done": 2}}},
                "evaluation_gates": {"evaluated": True, "status": "failed", "blocks_apply": blocks_apply,
                                     "stop_reason": "max_rounds",
                                     "failed_gates": [{"gate": "fix_format", "layer": "change", "feedback": "占位"}]},
                "judge": {"verdict": "pending", "verification_levels": {"levels": {"L0": "failed", "L1": "skipped"}}}}

    def test_markdown_hides_internal_sections(self):
        """对外报告不展示补充材料、控制 JSON 和自动评估结论。"""
        report = RunReport.from_result(self._result(True), run_id="r")
        report.analysis = "\n".join([
            "### 7. Crash 复现场景",
            "正文",
            "### 8. 需补充材料",
            "- [x] 是否需要完整源码：需要继续检索。",
            "```json",
            '{"agent_can_fetch_more": false, "context_requests": []}',
            "```",
        ])
        text = render_markdown(report)
        self.assertIn("正文", text)
        self.assertNotIn("需补充材料", text)
        self.assertNotIn("agent_can_fetch_more", text)
        self.assertNotIn("自动评估结论", text)
        self.assertNotIn("未经过编译和运行验证", text)
        gate = evaluation_section(report)
        self.assertIn("未通过", gate)
        self.assertIn("未写入工作区", gate)
        payload = json.loads(render_json(RunReport.from_result(self._result(False))))
        self.assertTrue(payload["evaluation"]["evaluated"])

    def test_present_analysis_keeps_report_body(self):
        """只删除控制对象，保留正文里的其它 JSON。"""
        kept = present_analysis('正文 {"note": "keep"}\n')
        self.assertIn("keep", kept)
        self.assertIn("正文", kept)

    def test_load_roundtrip(self):
        with tempfile.TemporaryDirectory() as tmp:
            report = RunReport.from_result(self._result(True), run_id="r")
            path = Path(tmp) / "final_report.json"
            path.write_text(render_json(report), encoding="utf-8")
            self.assertEqual(RunReport.load(Path(tmp)).run_id, "r")
            self.assertIsNone(RunReport.load(Path(tmp) / "missing"))


class RagEvalTests(unittest.TestCase):
    def test_hit_rate_and_mrr(self):
        cases = [{"query": "uaf", "expected": ["p1"]}, {"query": "race", "expected": ["p9"]}]
        out = evaluate(lambda q: [{"pattern_id": "p1"}] if q == "uaf" else [], cases)
        self.assertEqual(out["hit_rate"], 0.5)
        self.assertEqual(out["mrr"], 0.5)
        self.assertEqual(out["mean_recall"], 0.5)


if __name__ == "__main__":
    unittest.main()