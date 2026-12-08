#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""沙箱机制测试：隔离失败需审批、路径边界严格模式、命令包装与降级显式化。"""

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.actions.policy import PolicyEngine  # noqa: E402
from core.actions.policy_paths import paths_within_allowed_roots  # noqa: E402
from core.services.sandbox import (  # noqa: E402
    MODE_CONTAINER, MODE_WORKTREE, ContainerSandboxProvider, SandboxHandle,
    SandboxUnavailable, WorktreeSandboxProvider, command_env, resolve_provider,
    wrap_command,
)


class PathBoundaryTest(unittest.TestCase):
    def test_empty_roots_default_allows_for_compat(self):
        self.assertTrue(paths_within_allowed_roots(["/tmp/x"], []))

    def test_strict_mode_denies_without_roots(self):
        self.assertFalse(paths_within_allowed_roots(["/tmp/x"], [], strict=True))

    def test_policy_is_strict_by_default(self):
        policy = PolicyEngine()
        self.assertTrue(policy.require_allowed_roots)
        self.assertFalse(policy.check_tool(
            risk="read_only", workspace_paths=["/tmp/x"]).allowed)

    def test_policy_escape_hatch_env_relaxes_default(self):
        from unittest import mock

        with mock.patch.dict("os.environ", {"STABILITY_AGENT_ALLOW_UNBOUNDED_ROOTS": "1"}):
            policy = PolicyEngine()
        self.assertFalse(policy.require_allowed_roots)
        self.assertTrue(policy.check_tool(
            risk="read_only", workspace_paths=["/tmp/x"]).allowed)

    def test_policy_strict_requires_roots(self):
        policy = PolicyEngine(require_allowed_roots=True)
        decision = policy.check_tool(risk="execute", workspace_paths=["/tmp/x"])
        self.assertFalse(decision.allowed)
        self.assertIn("no allowed roots", decision.reason)

    def test_policy_command_strict_requires_roots(self):
        policy = PolicyEngine(require_allowed_roots=True)
        decision = policy.check_command(["make"], workspace="/tmp/x", approved=True)
        self.assertFalse(decision.allowed)

    def test_policy_allows_within_configured_root(self):
        with tempfile.TemporaryDirectory() as tmp:
            policy = PolicyEngine(allowed_roots=[tmp], require_allowed_roots=True)
            self.assertTrue(policy.check_tool(
                risk="execute", approved=True,
                workspace_paths=[str(Path(tmp) / "a.c")]).allowed)


class ProviderTest(unittest.TestCase):
    def test_default_provider_is_worktree(self):
        provider = resolve_provider({})
        self.assertEqual(provider.name, MODE_WORKTREE)
        status = provider.capabilities()
        self.assertTrue(status["write_isolation"])
        self.assertFalse(status["os_level_isolation"])

    def test_container_without_runtime_is_explicitly_unavailable(self):
        provider = ContainerSandboxProvider(runtime="")
        status = provider.capabilities()
        self.assertFalse(status["available"])
        self.assertTrue(status["reason"])
        with self.assertRaises(SandboxUnavailable):
            provider.prepare("run_1", ["/tmp/repo"])

    def test_in_place_mode_is_rejected(self):
        with self.assertRaises(SandboxUnavailable):
            resolve_provider({"mode": "in_place"})

    def test_unknown_mode_is_rejected(self):
        with self.assertRaises(SandboxUnavailable):
            resolve_provider({"mode": "chroot"})

    def test_worktree_provider_reports_capabilities(self):
        status = WorktreeSandboxProvider().capabilities()
        self.assertEqual(status["mode"], MODE_WORKTREE)
        self.assertFalse(status["network_isolation"])


class KnowledgeHomeTest(unittest.TestCase):
    """知识根目录：源码树优先，安装包退回用户目录。"""

    def test_source_tree_home_is_under_repo(self):
        from core.knowledge.home import SOURCE_TREE_SUBDIR, source_tree_home

        home = source_tree_home()
        self.assertIsNotNone(home)
        self.assertEqual(home.name, SOURCE_TREE_SUBDIR.name)
        self.assertTrue((home.parent.parent / "pyproject.toml").is_file())

    def test_env_override_wins(self):
        from unittest import mock

        from core.knowledge.home import knowledge_home

        with mock.patch.dict("os.environ", {"STABILITY_AGENT_KNOWLEDGE_HOME": "/tmp/kb"}):
            self.assertEqual(str(knowledge_home()), "/tmp/kb")

    def test_run_local_override_wins_over_source_tree(self):
        from core.knowledge.home import knowledge_home, use_knowledge_home

        with use_knowledge_home(Path("/tmp/run-kb")):
            self.assertEqual(str(knowledge_home()), "/tmp/run-kb")


class CommandWrapTest(unittest.TestCase):
    def test_no_handle_keeps_command(self):
        self.assertEqual(wrap_command(None, ["make", "test"]), ["make", "test"])
        self.assertEqual(command_env(None), {})

    def test_worktree_handle_keeps_command(self):
        handle = SandboxHandle(mode=MODE_WORKTREE, workspace=Path("/tmp/ws"))
        self.assertEqual(wrap_command(handle, ["make"]), ["make"])
        self.assertEqual(command_env(handle), {"STABILITY_AGENT_SANDBOX": MODE_WORKTREE})

    def test_container_handle_wraps_command(self):
        handle = SandboxHandle(mode=MODE_CONTAINER, workspace=Path("/tmp/ws"),
                               capabilities={"runtime": "podman"})
        wrapped = wrap_command(handle, ["make", "test"])
        self.assertEqual(wrapped[0], "podman")
        self.assertIn("--network", wrapped)
        self.assertIn("deny", wrapped)
        self.assertEqual(wrapped[-2:], ["make", "test"])


class RepairWorkspaceFallbackTest(unittest.TestCase):
    """隔离失败必须走审批，不得静默原地改码。"""

    def _out(self):
        from core.services.repair_pipeline import RepairPipelineResult

        return RepairPipelineResult()

    def test_fallback_without_approval_returns_pending(self):
        from unittest import mock

        from core.services import repair_pipeline as rp

        out = self._out()
        with mock.patch.object(rp, "prepare_isolated_workspace",
                               side_effect=rp.WorktreeIsolationError("dirty tree")), \
             mock.patch.object(rp, "adopt_prepared_checkout",
                               side_effect=rp.WorktreeIsolationError("dirty tree")):
            failure = rp._prepare_repair_workspace(
                out, result={}, code_roots=["/tmp/repo"], report_dir=Path("/tmp/report"),
                run_id="run_1", isolate_worktree=True, identity_input={})
        self.assertIsNotNone(failure)
        self.assertEqual(out.verification_result["status"], "pending")
        self.assertTrue(out.verification_result["approval"]["required"])
        self.assertFalse(out.verification_result["approval"]["granted"])
        self.assertEqual(
            out.result_updates["worktree_isolation_fallback"]["mode"], "pending_approval")

    def test_fallback_with_approval_degrades_to_in_place(self):
        from unittest import mock

        from core.evaluation.verification import make_approval
        from core.services import repair_pipeline as rp

        out = self._out()
        fingerprint = rp.unisolated_workspace_fingerprint("run_2", ["/tmp/repo"])
        approval = make_approval(run_id="run_2", tool_call_id="unisolated_workspace",
                                 command_fingerprint=fingerprint,
                                 scope="unisolated_workspace")
        approval["status"] = "granted"
        with mock.patch.object(rp, "prepare_isolated_workspace",
                               side_effect=rp.WorktreeIsolationError("dirty tree")), \
             mock.patch.object(rp, "adopt_prepared_checkout") as adopt:
            adopt.return_value = mock.Mock()
            failure = rp._prepare_repair_workspace(
                out, result={}, code_roots=["/tmp/repo"], report_dir=Path("/tmp/report"),
                run_id="run_2", isolate_worktree=True, identity_input={},
                verification_config={"unisolated_approval": approval})
        self.assertIsNone(failure)
        self.assertEqual(out.result_updates["worktree_isolation_fallback"]["mode"], "in_place")
        self.assertTrue(out.result_updates["worktree_isolation_fallback"]["approval_id"])


if __name__ == "__main__":
    unittest.main()