import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.evaluation.patch_static_check import run_patch_static_check


class CppSyntaxGateTests(unittest.TestCase):
    def run_gate(self, before, after, suffix=".h"):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            path = root / ("object" + suffix)
            backup = root / "before"
            backup.write_text(before)
            path.write_text(after)
            return run_patch_static_check({"applied": [{"status": "applied", "file": str(path),
                                                        "backup_path": str(backup)}]}, code_roots=[tmp])

    def test_stripped_inline_return_type_without_project_sdk_or_clang(self):
        source = ('#include "sdk-types.h"\nclass View : public Base {\npublic:\n'
                  '  std::shared_ptr<Node> get() const { return ptr; }\n};')
        with patch("core.evaluation.cpp_syntax_check.shutil.which", return_value=None):
            report = self.run_gate(source, source.replace("std::shared_ptr<Node> ", ""))
        self.assertEqual(report["status"], "failed")
        self.assertEqual([(i["rule"], i["line"]) for i in report["issues"]],
                         [("cpp_missing_return_type", 4)])
        self.assertEqual(report["cpp_syntax_probes"][0]["reason"], "compiler_not_found")

    def test_multiline_return_type_constructors_conversions_and_calls(self):
        code = ("struct Value {\n Value() {}\n ~Value() {}\n operator int() const {return 1;}\n"
                " int\n get() const {return 1;}\n int use(){return get();}\n};")
        report = self.run_gate(code, code.replace("return 1;", "return 2;"), ".hh")
        self.assertEqual(report["status"], "passed", report)

    @unittest.skipUnless(shutil.which("clang++"), "clang++ unavailable")
    def test_frontend_rejects_new_parse_error_but_not_unavailable_project_includes(self):
        report = self.run_gate("int value(){return 1;}\n", "int value(){return (1+);}\n", ".cxx")
        self.assertEqual(report["status"], "failed", report)
        self.assertEqual(report["issues"][0]["rule"], "cpp_syntax_error")
        baseline = '#include "private_project_header.h"\nint value(){return 1;}\n'
        report = self.run_gate(baseline, baseline.replace("return 1", "return 2"), ".cpp")
        self.assertEqual(report["status"], "passed", report)
        self.assertEqual(report["cpp_syntax_probes"][0]["status"], "unavailable")
