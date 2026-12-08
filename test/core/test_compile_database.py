"""Tests for the compile-database acquisition layer."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path

from core.intelligence.clang import compile_database as cd


class CompileDatabaseTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_check_degrades_when_no_database_and_no_generator(self) -> None:
        result = cd.check([str(self.root)])
        self.assertFalse(result["available"])
        self.assertTrue(result["degraded"])
        self.assertTrue(result["reason"])

    def test_check_reports_existing_database(self) -> None:
        (self.root / "compile_commands.json").write_text("[]", encoding="utf-8")
        result = cd.check([str(self.root)])
        self.assertTrue(result["available"])
        self.assertEqual(result["source"], "existing")

    def test_cmake_generator_can_handle_only_with_cmakelists(self) -> None:
        gen = cd.CMakeCompileDatabaseGenerator()
        self.assertFalse(gen.can_handle(str(self.root)))
        (self.root / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.10)\n",
                                                  encoding="utf-8")
        self.assertTrue(gen.can_handle(str(self.root)))

    def test_ensure_run_false_does_not_generate(self) -> None:
        (self.root / "CMakeLists.txt").write_text("cmake_minimum_required(VERSION 3.10)\n",
                                                  encoding="utf-8")
        result = cd.ensure([str(self.root)], run=False)
        self.assertFalse(result["available"])
        self.assertTrue(result["degraded"])
        self.assertFalse((self.root / ".crash_agent_cmake").exists())

    def test_skill_generator_wraps_runner_output(self) -> None:
        produced = self.root / "compile_commands.json"
        produced.write_text("[]", encoding="utf-8")

        def runner(repo_root: str):
            return [str(produced)]

        gen = cd.SkillCompileDatabaseGenerator(runner)
        result = gen.generate(str(self.root))
        self.assertTrue(result["available"])
        self.assertEqual(result["generator"], "skill")

    def test_skill_generator_degrades_on_exception(self) -> None:
        def runner(repo_root: str):
            raise RuntimeError("boom")

        gen = cd.SkillCompileDatabaseGenerator(runner)
        result = gen.generate(str(self.root))
        self.assertFalse(result["available"])
        self.assertTrue(result["degraded"])
        self.assertIn("boom", result["reason"])


if __name__ == "__main__":
    unittest.main()