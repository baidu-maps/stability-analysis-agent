"""Tests for CodeIntelConfig and tool de-duplication wiring."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from core.intelligence import CodeIntelligence
from core.intelligence.config import (
    CodeIntelConfig,
    adaptive_config,
    normalize_intel_profile,
    resolve_config,
)


class CodeIntelConfigTest(unittest.TestCase):
    def test_defaults(self) -> None:
        cfg = CodeIntelConfig()
        self.assertEqual(cfg.call_edge, "auto")
        self.assertEqual(cfg.symbol_backend, "ctags")
        self.assertEqual(cfg.file_backend, "index")

    def test_invalid_value_falls_back(self) -> None:
        cfg = CodeIntelConfig(call_edge="bogus")
        self.assertEqual(cfg.call_edge, "auto")

    def test_with_overrides_and_resolve(self) -> None:
        cfg = CodeIntelConfig().with_overrides(call_edge="clang", semantic="off")
        self.assertEqual(cfg.call_edge, "clang")
        self.assertEqual(cfg.semantic, "off")
        self.assertEqual(resolve_config({"call_edge": "rg"}).call_edge, "rg")
        self.assertEqual(resolve_config(None).call_edge, "off")  # default profile = fast
        self.assertEqual(resolve_config(None).symbol_backend, "rg")

    def test_facade_accepts_config(self) -> None:
        ci = CodeIntelligence(["/tmp"], config={"call_edge": "off"})
        self.assertEqual(ci.config.call_edge, "off")
        graph = ci.graph()
        # call_edge=off -> no clang provider auto-wired
        self.assertIsNone(getattr(graph, "_clang_call_edge_provider", None))
        self.assertEqual(graph._call_edge_mode, "off")

    def test_adaptive_small_repo_semantic_on(self) -> None:
        # deep + small repo keeps semantic on (default profile is fast and pins semantic=off).
        cfg = adaptive_config(
            ["examples/crash_cases/demo_basic/code_dir"],
            {"profile": "deep"},
        )
        self.assertEqual(cfg.semantic, "on")

    def test_explicit_semantic_respected(self) -> None:
        # Explicit semantic=on is never overridden by large-repo heuristic.
        cfg = adaptive_config(["/tmp"], {"semantic": "on"})
        self.assertEqual(cfg.semantic, "on")

    def test_pinned_configs_never_walk_for_repo_size(self) -> None:
        configs = (
            "fast", {"profile": "fast"}, {"profile": "fast", "semantic": "on"},
            {"semantic": "off"}, CodeIntelConfig(semantic="on"),
            resolve_config("fast"),
        )
        with patch("core.intelligence.config.is_large_repo") as size:
            for config in configs:
                with self.subTest(config=config):
                    self.assertEqual(adaptive_config(["/repo"], config), resolve_config(config))
            size.assert_not_called()

    def test_unpinned_deep_still_adapts(self) -> None:
        with patch("core.intelligence.config.is_large_repo", return_value=True) as size:
            self.assertEqual(adaptive_config(["/repo"], {"profile": "deep"}).semantic, "off")
            size.assert_called_once_with(["/repo"])

    def test_legacy_balanced_alias_adapts_like_deep(self) -> None:
        with patch("core.intelligence.config.is_large_repo", return_value=True) as size:
            self.assertEqual(adaptive_config(["/repo"], {"profile": "balanced"}).semantic, "off")
            size.assert_called_once_with(["/repo"])

    def test_semantic_off_returns_stub(self) -> None:
        ci = CodeIntelligence(["/tmp"], config={"semantic": "off"})
        out = ci.semantic().search("foo")
        self.assertFalse(out["available"])
        self.assertEqual(out["provider"], "lexical-fallback")

    def test_profile_fast_preset(self) -> None:
        cfg = resolve_config("fast")
        self.assertEqual(cfg.text_search, "rg")
        self.assertEqual(cfg.symbol_backend, "rg")
        self.assertEqual(cfg.call_edge, "off")
        self.assertEqual(cfg.semantic, "off")

    def test_profile_deep_preset(self) -> None:
        cfg = resolve_config("deep")
        self.assertEqual(cfg.symbol_backend, "ctags")
        self.assertEqual(cfg.file_backend, "index")
        self.assertEqual(cfg.call_edge, "auto")
        self.assertEqual(cfg.compile_db, "check")

    def test_legacy_aliases_normalize_to_deep(self) -> None:
        self.assertEqual(normalize_intel_profile("balanced"), "deep")
        self.assertEqual(normalize_intel_profile("precise"), "deep")
        self.assertEqual(resolve_config("balanced").to_dict(), resolve_config("deep").to_dict())
        self.assertEqual(resolve_config("precise").to_dict(), resolve_config("deep").to_dict())

    def test_profile_dict_override_wins(self) -> None:
        cfg = resolve_config({"profile": "fast", "text_search": "python"})
        self.assertEqual(cfg.text_search, "python")  # override
        self.assertEqual(cfg.symbol_backend, "rg")    # from preset

    def test_unknown_profile_falls_back_default_fast(self) -> None:
        cfg = resolve_config("nonsense")
        self.assertEqual(cfg.symbol_backend, "rg")
        self.assertEqual(cfg.call_edge, "off")


class SearchMatrixDedupTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        (self.root / "a.cpp").write_text("int foo() { return 1; }\n", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_keyword_regex_grep_collapse_to_text(self) -> None:
        ci = CodeIntelligence([str(self.root)])
        for mode in ("keyword", "regex", "grep"):
            out = ci.search(mode, "foo")
            self.assertEqual(out["mode"], "text")

    def test_file_uses_index_backend(self) -> None:
        ci = CodeIntelligence([str(self.root)], config={"profile": "deep"})
        out = ci.search("file", "a.cpp")
        self.assertEqual(out["mode"], "file")
        self.assertTrue(out["success"])


if __name__ == "__main__":
    unittest.main()
