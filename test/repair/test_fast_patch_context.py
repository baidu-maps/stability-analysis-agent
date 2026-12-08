import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from core.services.code_fixer import _complete_missing_repair_code


class FastPatchContextTests(unittest.TestCase):
    def test_patch_generation_gets_live_class_and_first_round_writer_without_graph_nodes(self):
        calls = []

        class Adapter:
            supports_thinking_toggle = True
            supports_effort = True

            def chat(self, messages, **kwargs):
                calls.append((messages[0]["content"], kwargs))
                return SimpleNamespace(content="### view.cpp\n```cpp\nvoid View::set(int v) { field = v; }\n```")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / "view.h").write_text("struct View {\n int field;\n void set(int v);\n};\n")
            (root / "view.cpp").write_text("void View::set(int v) {\n field = v;\n}\n")
            session = {"rounds": [{"resolved_context": [
                {"success": True, "context_type": "class", "file": "view.h", "line_number": 1,
                 "symbol": "RemovedName", "content": "stale_class"},
                {"success": True, "context_type": "class", "file": "view.h", "line_number": 1,
                 "symbol": "View", "content": "stale_class"}]}]}
            priority = {"locations": [{"file": "view.cpp", "line": 1, "symbol": "View::set", "priority": 2}]}
            ctx = {"diagnostics": {"prompt_context_meta": {"priority_source": priority}}}
            out = _complete_missing_repair_code(Adapter(), "change View::set", context_session=session,
                                                code_roots=[tmp], code_context=ctx)
            self.assertIn("View::set", out)
            prompt, kwargs = calls[0]
            self.assertIn("struct View {", prompt)
            self.assertIn(" field = v;", prompt)
            self.assertNotIn("stale_class", prompt)
            self.assertNotIn("RemovedName", prompt)
            self.assertTrue(kwargs["disable_thinking"])
