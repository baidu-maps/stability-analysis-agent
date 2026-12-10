#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Unit tests for daemon RunRequest → CLI argv mapping."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from cli.main import build_parser
from core.protocol.models import RunRequest, run_request_from_dict
from daemon.server import _build_cli_cmd, _cli_analysis_defaults


def _argv_from_cmd(cmd: list) -> list:
    """Strip `python3 -u cli/main.py` so leftover tokens are CLI flags."""
    try:
        idx = next(i for i, part in enumerate(cmd) if str(part).endswith("cli/main.py"))
    except StopIteration:
        return cmd
    return cmd[idx + 1 :]


class BuildCliCmdTests(unittest.TestCase):
    def test_fast_profile_and_zero_symbol_rescues_are_forwarded(self):
        req = run_request_from_dict({"crash_log": "/tmp/demo.crash", "intel_profile": "fast",
                                     "max_symbol_only_rescues": 0})
        cmd, _ = _build_cli_cmd(req)
        args = build_parser().parse_args(_argv_from_cmd(cmd))
        self.assertEqual(args.intel_profile, "fast")
        self.assertEqual(args.max_symbol_only_rescues, 0)

    def test_legacy_balanced_profile_normalizes_to_deep(self):
        req = run_request_from_dict({"crash_log": "/tmp/demo.crash", "intel_profile": "balanced"})
        self.assertEqual(req.intel_profile, "deep")
        cmd, _ = _build_cli_cmd(req)
        args = build_parser().parse_args(_argv_from_cmd(cmd))
        self.assertEqual(args.intel_profile, "deep")

    def test_knowledge_plane_flags_are_forwarded(self) -> None:
        req = run_request_from_dict(
            {
                "crash_log": "/tmp/a.crash",
                "knowledge_pack_dirs": ["/tmp/packs-a", "/tmp/packs-b"],
                "knowledge_pack_id": "demo-app",
                "knowledge_max_hits": 6,
                "knowledge_max_chars": 7000,
                "domain_knowledge": False,
            }
        )
        cmd, _ = _build_cli_cmd(req)
        argv = _argv_from_cmd(cmd)
        parsed = build_parser().parse_args(argv)
        self.assertEqual(parsed.knowledge_pack_dir, ["/tmp/packs-a", "/tmp/packs-b"])
        self.assertEqual(parsed.knowledge_pack, "demo-app")
        self.assertEqual(parsed.knowledge_max_hits, 6)
        self.assertEqual(parsed.knowledge_max_chars, 7000)
        self.assertFalse(parsed.domain_knowledge)

    def test_crash_log_dir_preferred(self) -> None:
        req = run_request_from_dict(
            {
                "crash_log_dir": "/tmp/logs",
                "crash_log": "/tmp/ignored.crash",
                "library_dir": "/tmp/lib",
                "code_roots": ["/tmp/code"],
            }
        )
        cmd, stdin = _build_cli_cmd(req)
        self.assertIsNone(stdin)
        self.assertIn("--crash-log-dir", cmd)
        self.assertIn("/tmp/logs", cmd)
        self.assertNotIn("--crash-log", cmd)
        self.assertIn("--library-dir", cmd)
        self.assertIn("--code-roots", cmd)

    def test_no_apply_ai_fixes_and_no_backup(self) -> None:
        req = run_request_from_dict(
            {
                "crash_log": "/tmp/a.crash",
                "apply_ai_fixes": False,
                "backup_original_sources": False,
                "scope": "full",
            }
        )
        cmd, _ = _build_cli_cmd(req)
        self.assertIn("--no-apply-ai-fixes", cmd)
        self.assertIn("--no-backup-original-sources", cmd)

    def test_no_bypass_repair_gate(self) -> None:
        """HTTP false maps to --no-bypass-repair-gate; default true omits the flag."""
        req = run_request_from_dict(
            {
                "crash_log": "/tmp/a.crash",
                "bypass_repair_gate": False,
            }
        )
        cmd, _ = _build_cli_cmd(req)
        self.assertIn("--no-bypass-repair-gate", cmd)

        default_req = run_request_from_dict({"crash_log": "/tmp/a.crash"})
        default_cmd, _ = _build_cli_cmd(default_req)
        self.assertNotIn("--no-bypass-repair-gate", default_cmd)
        self.assertNotIn("--bypass-repair-gate", default_cmd)

    def test_bypass_code_location_gate(self) -> None:
        """HTTP true maps to --bypass-code-location-gate; default false omits the flag."""
        req = run_request_from_dict(
            {
                "crash_log": "/tmp/a.crash",
                "bypass_code_location_gate": True,
            }
        )
        cmd, _ = _build_cli_cmd(req)
        self.assertIn("--bypass-code-location-gate", cmd)
        self.assertNotIn("--no-bypass-code-location-gate", cmd)

        default_req = run_request_from_dict({"crash_log": "/tmp/a.crash"})
        default_cmd, _ = _build_cli_cmd(default_req)
        self.assertNotIn("--bypass-code-location-gate", default_cmd)
        self.assertNotIn("--no-bypass-code-location-gate", default_cmd)

    def test_no_reuse_crash_cache(self) -> None:
        """HTTP false 映射为 --no-reuse-crash-cache；默认 true 不传旗标。"""
        req = run_request_from_dict(
            {
                "crash_log": "/tmp/a.crash",
                "reuse_crash_cache": False,
            }
        )
        cmd, _ = _build_cli_cmd(req)
        self.assertIn("--no-reuse-crash-cache", cmd)

        default_req = run_request_from_dict({"crash_log": "/tmp/a.crash"})
        default_cmd, _ = _build_cli_cmd(default_req)
        self.assertNotIn("--no-reuse-crash-cache", default_cmd)
        self.assertNotIn("--reuse-crash-cache", default_cmd)

    def test_no_reuse_source_cache(self) -> None:
        """HTTP false 映射为 --no-reuse-source-cache；默认 true 不传旗标。"""
        req = run_request_from_dict(
            {
                "crash_log": "/tmp/a.crash",
                "reuse_source_cache": False,
            }
        )
        cmd, _ = _build_cli_cmd(req)
        self.assertIn("--no-reuse-source-cache", cmd)

        default_req = run_request_from_dict({"crash_log": "/tmp/a.crash"})
        default_cmd, _ = _build_cli_cmd(default_req)
        self.assertNotIn("--no-reuse-source-cache", default_cmd)
        self.assertNotIn("--reuse-source-cache", default_cmd)

    def test_force_and_llm_flags(self) -> None:
        req = run_request_from_dict(
            {
                "crash_log": "/tmp/a.crash",
                "force_disassembly": True,
                "force_anr_analysis": True,
                "force_memory_analysis": True,
                "force_timeline_analysis": True,
                "llm_mode": "auto",
                "llm_profile": "strong",
                "include_memory_in_05": True,
                "external_agent_evaluation": True,
                "native_leak_dir": "/tmp/leak",
                "engine": "langgraph",
                "scope": "parse_stack_only",
                "prompt_mode": "fix",
                "agent_loop": "single",
                "streaming": True,
            }
        )
        cmd, _ = _build_cli_cmd(req)
        for flag in (
            "--force-disassembly",
            "--force-anr-analysis",
            "--force-memory-analysis",
            "--force-timeline-analysis",
            "--include-memory-in-05",
            "--external-agent-evaluation",
            "--streaming",
        ):
            self.assertIn(flag, cmd)
        self.assertIn("--llm-mode", cmd)
        self.assertIn("auto", cmd)
        self.assertIn("--llm-profile", cmd)
        self.assertIn("strong", cmd)
        self.assertIn("--native-leak-dir", cmd)
        self.assertIn("--engine", cmd)
        self.assertIn("langgraph", cmd)
        self.assertIn("--scope", cmd)
        self.assertIn("parse_stack_only", cmd)
        self.assertNotIn("--prompt-mode", cmd)
        self.assertIn("--agent-loop", cmd)
        self.assertIn("single", cmd)

    def test_invalid_engine_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            run_request_from_dict({"crash_log": "/tmp/a.crash", "engine": "sequential"})

    def test_web_daemon_non_interactive_vector_db_flags(self) -> None:
        req = run_request_from_dict({"crash_log": "/tmp/a.crash", "scope": "full"})
        cmd, _ = _build_cli_cmd(req)
        self.assertIn("--no-interactive", cmd)
        self.assertIn("--no-save-to-vector-db", cmd)

    def test_runtime_verification_is_disabled_by_default(self) -> None:
        req = run_request_from_dict({"crash_log": "/tmp/a.crash"})
        cmd, _ = _build_cli_cmd(req)
        self.assertNotIn("--enable-runtime-verification", cmd)
        self.assertNotIn("--skip-runtime-verification", cmd)
        parsed = build_parser().parse_args(_argv_from_cmd(cmd))
        self.assertFalse(parsed.enable_runtime_verification)
        self.assertFalse(parsed.skip_runtime_verification)

    def test_http_runtime_verification_requires_explicit_opt_in(self) -> None:
        req = run_request_from_dict(
            {
                "crash_log": "/tmp/a.crash",
                "enable_runtime_verification": True,
                "verification": {
                    "effectiveness": {"issue": {"class": "local_scripts:Issue"}}
                },
            }
        )
        cmd, _ = _build_cli_cmd(req)
        self.assertIn("--enable-runtime-verification", cmd)
        self.assertTrue(req.enable_runtime_verification)

    def test_http_runtime_verification_false_is_preserved(self) -> None:
        req = run_request_from_dict(
            {"crash_log": "/tmp/a.crash", "enable_runtime_verification": False}
        )
        self.assertFalse(req.enable_runtime_verification)


    def test_http_skip_runtime_verification_maps_to_explicit_cli_flag(self) -> None:
        req = run_request_from_dict(
            {"crash_log": "/tmp/a.crash", "skip_runtime_verification": True}
        )
        cmd, _ = _build_cli_cmd(req)
        self.assertIn("--skip-runtime-verification", cmd)
        self.assertNotIn("--enable-runtime-verification", cmd)

    def test_content_uses_stdin(self) -> None:
        req = run_request_from_dict({"crash_log_content": "SIGSEGV\n"})
        cmd, stdin = _build_cli_cmd(req)
        self.assertEqual(stdin, "SIGSEGV\n")
        self.assertIn("--crash-log-file", cmd)
        self.assertIn("-", cmd)
        self.assertNotIn("--crash-log", cmd)

    def test_missing_crash_log_omits_empty_crash_log_file_flag(self) -> None:
        """Do not emit `--crash-log-file ""` so overlays can inject a real path."""
        req = run_request_from_dict({})
        cmd, stdin = _build_cli_cmd(req)
        self.assertIsNone(stdin)
        self.assertNotIn("--crash-log-file", cmd)
        self.assertNotIn("--crash-log-dir", cmd)

    def test_omitted_agent_flags_match_cli_argparse_defaults(self) -> None:
        """HTTP 省略字段时，除 daemon 固定的非交互/禁写库外，不应覆盖 CLI 默认值。"""
        defaults = _cli_analysis_defaults()
        req = run_request_from_dict({"crash_log": "/tmp/a.crash"})
        cmd, _ = _build_cli_cmd(req)
        argv = _argv_from_cmd(cmd)

        omitted_when_default = [
            "--engine",
            "--scope",
            "--prompt-mode",
            "--max-agent-rounds",
            "--max-context-requests-per-round",
            "--streaming",
            "--no-streaming",
            "--output-format",
            "--vector-db-path",
            "--vector-db-max-results",
            "--vector-db-record-usage",
            "--rule-confidence-threshold",
            "--use-ctags-index",
            "--no-use-ctags-index",
            "--plugin-module",
            "--max-sibling-member-functions",
            "--max-stack-frames-symbol-enrich",
            "--max-stack-frames-in-prompt",
            "--max-shared-var-related-functions",
            "--min-key-read-related-functions",
            "--code-context-timeout-sec",
            "--find-source-timeout-sec",
            "--consultation",
        ]
        for flag in omitted_when_default:
            self.assertNotIn(flag, argv, msg=f"default request should omit {flag}")

        parsed = build_parser().parse_args(argv)
        self.assertEqual(parsed.engine, defaults.engine)
        self.assertEqual(parsed.scope, defaults.scope)
        self.assertEqual(parsed.prompt_mode, defaults.prompt_mode)
        self.assertEqual(parsed.max_agent_rounds, defaults.max_agent_rounds)
        self.assertEqual(parsed.max_context_requests_per_round, defaults.max_context_requests_per_round)
        self.assertEqual(parsed.streaming, defaults.streaming)
        self.assertEqual(parsed.vector_db_path, defaults.vector_db_path)
        self.assertEqual(parsed.vector_db_max_results, defaults.vector_db_max_results)
        self.assertEqual(parsed.include_memory_in_05, defaults.include_memory_in_05)
        self.assertEqual(parsed.use_ctags_index, defaults.use_ctags_index)
        self.assertTrue(parsed.use_ctags_index)
        self.assertEqual(
            parsed.external_agent_evaluation,
            defaults.external_agent_evaluation,
        )
        self.assertFalse(parsed.external_agent_evaluation)
        self.assertEqual(parsed.max_sibling_member_functions, defaults.max_sibling_member_functions)
        self.assertEqual(defaults.max_sibling_member_functions, 0)
        self.assertEqual(parsed.max_stack_frames_symbol_enrich, defaults.max_stack_frames_symbol_enrich)
        self.assertEqual(defaults.max_stack_frames_symbol_enrich, 8)
        self.assertEqual(parsed.max_stack_frames_in_prompt, defaults.max_stack_frames_in_prompt)
        self.assertEqual(defaults.max_stack_frames_in_prompt, 4)
        self.assertTrue(parsed.interactive is False)
        self.assertTrue(parsed.no_save_to_vector_db)

    def test_explicit_max_agent_rounds_one_is_forwarded(self) -> None:
        req = run_request_from_dict({"crash_log": "/tmp/a.crash", "max_agent_rounds": 1})
        cmd, _ = _build_cli_cmd(req)
        argv = _argv_from_cmd(cmd)
        self.assertIn("--max-agent-rounds", argv)
        self.assertEqual(argv[argv.index("--max-agent-rounds") + 1], "1")
        parsed = build_parser().parse_args(argv)
        self.assertEqual(parsed.max_agent_rounds, 1)

    def test_streaming_false_forwards_no_streaming(self) -> None:
        req = run_request_from_dict({"crash_log": "/tmp/a.crash", "streaming": False})
        cmd, _ = _build_cli_cmd(req)
        argv = _argv_from_cmd(cmd)
        self.assertIn("--no-streaming", argv)
        parsed = build_parser().parse_args(argv)
        self.assertIs(parsed.streaming, False)

    def test_consultation_is_ignored(self) -> None:
        req = run_request_from_dict(
            {
                "crash_log": "/tmp/a.crash",
                "consultation": True,
                "prompt": "hello",
            }
        )
        cmd, _ = _build_cli_cmd(req)
        self.assertNotIn("--consultation", cmd)
        self.assertNotIn("--prompt", cmd)
        build_parser().parse_args(_argv_from_cmd(cmd))

    def test_timeouts_plugins_and_vector_flags_are_forwarded(self) -> None:
        req = run_request_from_dict(
            {
                "crash_log": "/tmp/a.crash",
                "vector_db_path": "/tmp/vdb",
                "vector_db_max_results": 7,
                "vector_db_record_usage": True,
                "rule_confidence_threshold": 0.5,
                "use_ctags_index": True,
                "plugin_modules": ["pkg.ext_a", "pkg.ext_b"],
                "max_sibling_member_functions": 12,
                "max_stack_frames_symbol_enrich": 10,
                "max_stack_frames_in_prompt": 6,
                "max_shared_var_related_functions": 8,
                "min_key_read_related_functions": 1,
                "code_context_timeout_sec": 600,
                "find_source_timeout_sec": 90,
            }
        )
        cmd, _ = _build_cli_cmd(req)
        argv = _argv_from_cmd(cmd)
        parsed = build_parser().parse_args(argv)
        self.assertEqual(parsed.vector_db_path, "/tmp/vdb")
        self.assertEqual(parsed.vector_db_max_results, 7)
        self.assertTrue(parsed.vector_db_record_usage)
        self.assertEqual(parsed.rule_confidence_threshold, 0.5)
        self.assertTrue(parsed.use_ctags_index)
        self.assertEqual(parsed.plugin_modules, ["pkg.ext_a", "pkg.ext_b"])
        self.assertIn("--max-sibling-member-functions", argv)
        self.assertEqual(parsed.max_sibling_member_functions, 12)
        self.assertEqual(parsed.max_stack_frames_symbol_enrich, 10)
        self.assertEqual(parsed.max_stack_frames_in_prompt, 6)
        self.assertEqual(parsed.max_shared_var_related_functions, 8)
        self.assertEqual(parsed.min_key_read_related_functions, 1)
        self.assertEqual(parsed.code_context_timeout_sec, 600.0)
        self.assertEqual(parsed.find_source_timeout_sec, 90.0)

    def test_run_request_defaults_do_not_override_cli_sentinels(self) -> None:
        req = RunRequest(crash_log="/tmp/a.crash")
        self.assertIsNone(req.max_agent_rounds)
        self.assertIsNone(req.max_context_requests_per_round)
        self.assertIsNone(req.streaming)

    def test_use_ctags_index_defaults_on_when_argv_empty(self) -> None:
        parsed = build_parser().parse_args([])
        self.assertTrue(parsed.use_ctags_index)

    def test_no_use_ctags_index_flag_turns_off(self) -> None:
        parsed = build_parser().parse_args(["--no-use-ctags-index"])
        self.assertFalse(parsed.use_ctags_index)

    def test_use_ctags_index_false_forwards_no_use_ctags_index(self) -> None:
        req = run_request_from_dict({"crash_log": "/tmp/a.crash", "use_ctags_index": False})
        cmd, _ = _build_cli_cmd(req)
        argv = _argv_from_cmd(cmd)
        self.assertIn("--no-use-ctags-index", argv)
        self.assertNotIn("--use-ctags-index", argv)
        parsed = build_parser().parse_args(argv)
        self.assertFalse(parsed.use_ctags_index)


if __name__ == "__main__":
    unittest.main()
