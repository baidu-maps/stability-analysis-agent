"""Verify first-pass tool dispatch, including the balanced control path."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from workflows.crash_analysis_workflow import GenericCrashAnalyzeWorkflow


class FirstPassDispatchTests(unittest.TestCase):
    def test_fast_recovers_cpp_frame_from_mixed_objcxx_stack_without_ctags(self):
        from tools.code_content_provider_tool import CodeContentProviderTool

        with tempfile.TemporaryDirectory() as root:
            src = Path(root, "buf.mm")
            src.write_text("namespace render {\nvoid Buffer::refresh() { draw(); }\n}\n")
            frames = [
                {"address": "0x1", "resolved_function": "-[Reporter record:]"},
                {"address": "0x2", "resolved_function": "render::Buffer::refresh"},
            ]
            result = CodeContentProviderTool(backend="regex").execute({
                "intel_profile": "fast", "code_roots": [root],
                "resolved_stack": json.dumps({"os_type": "ios", "resolved_threads": [
                    {"is_crash_thread": True, "frames": frames}]}),
            })
            self.assertTrue(any(
                Path(node.get("file", "")).name == src.name and "draw();" in "\n".join(node.get("snippet", []))
                for node in result.get("graph", {}).get("nodes", [])
            ), result.get("error"))

    def test_fast_skips_global_enrichment_but_keeps_callsite_and_crash_source(self):
        frame = {"address": "0x1000", "resolved_function": "Example::read"}
        parsed = {"meta_info": {}, "stack_frames": [frame]}
        resolved = {"resolved_threads": [{"is_crash_thread": True, "frames": [frame]}]}
        code = {"graph": {"nodes": [{"type": "function", "snippet": ["int read() { return x; }"]}]}}

        with tempfile.TemporaryDirectory() as root:
            path = str(Path(root, "Example.cpp"))
            for profile in ("fast", "balanced"):
                with self.subTest(profile=profile):
                    outputs = {
                        "crash_log_parser": parsed, "add2line_resolver": resolved,
                        "symbol_callsite_finder": {"candidate_files": [path]},
                        "code_content_provider": code, "lifecycle_code_search": {"findings": [path]},
                        "vector_memory_retriever": {},
                    }
                    run = Mock(side_effect=lambda name, args: outputs[name])
                    context = SimpleNamespace(execute_tool=run, llm=None, evidence=None)
                    problem = {"crash_log": "demo", "code_roots": [root], "scope": "full",
                               "intel_profile": profile, "max_sibling_member_functions": 24,
                               "apply_ai_fixes": False, "enable_domain_knowledge": False}
                    with patch("core.knowledge_plane.api.collect_seed_symbols", return_value=[]) as seed, \
                         patch("workflows.crash_analysis_workflow.enterprise_skip_symbol_resolve_enabled",
                               return_value=False), \
                         patch("core.reasoning.conclusion_readiness.evaluate_conclusion_readiness",
                               return_value={"ready": True}):
                        result = GenericCrashAnalyzeWorkflow().solve(problem, context)
                    self.assertEqual(result.get("status"), "success", result.get("error"))
                    self.assertEqual(result["code_context"], code)
                    calls = dict(call.args for call in run.call_args_list)
                    self.assertEqual(calls["code_content_provider"]["_candidate_callsite_files"], [path])
                    if profile == "fast":
                        seed.assert_not_called()
                        self.assertNotIn("lifecycle_code_search", calls)
                        self.assertFalse(calls["code_content_provider"]["use_filename_index"])
                        self.assertEqual(calls["code_content_provider"]["max_sibling_member_functions"], 4)
                        self.assertLessEqual(calls["symbol_callsite_finder"]["timeout_sec"], 10)
                    else:
                        seed.assert_called_once()
                        self.assertIn("lifecycle_code_search", calls)
                        self.assertEqual(calls["code_content_provider"]["max_sibling_member_functions"], 24)
