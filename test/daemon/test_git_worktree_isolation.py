#!/usr/bin/env python3
"""Git worktree isolation tests for daemon auto-fix runs."""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
import os
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from core.services.git_worktree_manager import (
    IsolatedCodeWorkspace,
    RepositoryWorktree,
    WorktreeIsolationError,
    adopt_prepared_checkout,
    collect_workspace_diff,
    prepare_isolated_workspace,
    write_workspace_artifacts,
)
from daemon import server
from core.protocol.models import RunRequest


def _git(repository: Path, *args: str) -> str:
    proc = subprocess.run(
        ["git", "-c", "protocol.file.allow=always", "-C", str(repository), *args],
        capture_output=True,
        text=True,
        check=False,
    )
    if proc.returncode != 0:
        raise AssertionError(proc.stderr or proc.stdout)
    return proc.stdout.strip()


class GitWorktreeIsolationTests(unittest.TestCase):
    def _make_repository(self, root: Path) -> Path:
        repository = root / "source"
        source_dir = repository / "src"
        source_dir.mkdir(parents=True)
        (source_dir / "main.cpp").write_text("int value() { return 1; }\n", encoding="utf-8")
        _git(repository, "init")
        _git(repository, "config", "user.email", "tests@example.invalid")
        _git(repository, "config", "user.name", "Test User")
        _git(repository, "add", "src/main.cpp")
        _git(repository, "commit", "-m", "initial")
        return repository

    def test_two_runs_are_isolated_from_source_and_each_other(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repository = self._make_repository(root)
            workspace_base = root / "worktrees"

            first = prepare_isolated_workspace(
                "run-first",
                [str(repository / "src")],
                workspace_base=workspace_base,
            )
            second = prepare_isolated_workspace(
                "run-second",
                [str(repository / "src")],
                workspace_base=workspace_base,
            )

            first_file = Path(first.isolated_code_roots[0]) / "main.cpp"
            second_file = Path(second.isolated_code_roots[0]) / "main.cpp"
            first_file.write_text("int value() { return 2; }\n", encoding="utf-8")
            second_file.write_text("int value() { return 3; }\n", encoding="utf-8")

            self.assertIn("return 1", (repository / "src" / "main.cpp").read_text(encoding="utf-8"))
            self.assertIn("return 2", first_file.read_text(encoding="utf-8"))
            self.assertIn("return 3", second_file.read_text(encoding="utf-8"))

    def test_writes_manifest_and_patch(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repository = self._make_repository(root)
            workspace = prepare_isolated_workspace(
                "run-patch",
                [str(repository / "src")],
                workspace_base=root / "worktrees",
            )
            isolated_file = Path(workspace.isolated_code_roots[0]) / "main.cpp"
            isolated_file.write_text("int value() { return 42; }\n", encoding="utf-8")

            artifacts = write_workspace_artifacts(workspace, root / "report")

            manifest = json.loads(Path(str(artifacts["manifest_path"])).read_text(encoding="utf-8"))
            patch = Path(str(artifacts["patch_path"])).read_text(encoding="utf-8")
            self.assertEqual(manifest["original_code_roots"], [str((repository / "src").resolve())])
            self.assertIn("+int value() { return 42; }", patch)

    def _init_repo(self, path: Path) -> None:
        path.mkdir(parents=True, exist_ok=True)
        _git(path, "init")
        _git(path, "config", "user.email", "tests@example.invalid")
        _git(path, "config", "user.name", "Test User")

    def test_checked_out_submodule_is_materialized_for_apply(self) -> None:
        """已检出的子模块在隔离工作区里有文件，未初始化的子模块不克隆。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vendor_src = root / "vendor-src"
            self._init_repo(vendor_src)
            (vendor_src / "render.cpp").write_text("void clear() { return; }\n", encoding="utf-8")
            _git(vendor_src, "add", "render.cpp")
            _git(vendor_src, "commit", "-m", "vendor")
            extra_src = root / "extra-src"
            self._init_repo(extra_src)
            (extra_src / "other.cpp").write_text("void other() {}\n", encoding="utf-8")
            _git(extra_src, "add", "other.cpp")
            _git(extra_src, "commit", "-m", "extra")

            super_repo = root / "super"
            self._init_repo(super_repo)
            (super_repo / "README").write_text("root\n", encoding="utf-8")
            _git(super_repo, "add", "README")
            _git(super_repo, "commit", "-m", "root")
            _git(super_repo, "submodule", "add", str(vendor_src), "vendor")
            _git(super_repo, "submodule", "add", str(extra_src), "extra")
            _git(super_repo, "commit", "-m", "add submodules")
            _git(super_repo, "submodule", "deinit", "-f", "extra")

            workspace = prepare_isolated_workspace(
                "run-submodule",
                [str(super_repo)],
                workspace_base=root / "worktrees",
            )
            isolated_file = Path(workspace.isolated_code_roots[0]) / "vendor" / "render.cpp"
            self.assertTrue(isolated_file.is_file())
            self.assertFalse((Path(workspace.isolated_code_roots[0]) / "extra" / "other.cpp").exists())
            repos = {item.repository.resolve() for item in workspace.repositories}
            self.assertIn((super_repo / "vendor").resolve(), repos)
            self.assertNotIn((super_repo / "extra").resolve(), repos)

            isolated_file.write_text("void clear() { return 1; }\n", encoding="utf-8")
            self.assertIn("return;", (vendor_src / "render.cpp").read_text(encoding="utf-8"))
            artifacts = write_workspace_artifacts(workspace, root / "report")
            patch = Path(str(artifacts["patch_path"])).read_text(encoding="utf-8")
            self.assertIn("render.cpp", patch)
            self.assertIn("+void clear() { return 1; }", patch)
            self.assertNotIn("Subproject commit", patch)

    def test_needed_paths_skip_parent_checkout(self) -> None:
        """改码文件都在子模块里时，父仓库不再检出无关大文件。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vendor_src = root / "vendor-src"
            self._init_repo(vendor_src)
            (vendor_src / "render.cpp").write_text("void clear() { return; }\n", encoding="utf-8")
            _git(vendor_src, "add", "render.cpp")
            _git(vendor_src, "commit", "-m", "vendor")

            super_repo = root / "super"
            self._init_repo(super_repo)
            (super_repo / "README").write_text("root\n", encoding="utf-8")
            (super_repo / "HUGE.bin").write_text("x" * 1024, encoding="utf-8")
            _git(super_repo, "add", "README", "HUGE.bin")
            _git(super_repo, "commit", "-m", "root")
            _git(super_repo, "submodule", "add", str(vendor_src), "vendor")
            _git(super_repo, "commit", "-m", "add submodule")

            needed = [str((super_repo / "vendor" / "render.cpp").resolve())]
            workspace = prepare_isolated_workspace(
                "run-sparse",
                [str(super_repo)],
                workspace_base=root / "worktrees",
                needed_paths=needed,
            )
            isolated_root = Path(workspace.isolated_code_roots[0])
            self.assertTrue((isolated_root / "vendor" / "render.cpp").is_file())
            self.assertFalse((isolated_root / "HUGE.bin").exists())
            self.assertFalse((isolated_root / "README").exists())

    def test_empty_needed_paths_still_skip_parent_files(self) -> None:
        """还不知道具体文件时，父仓库仍不检出，但要挂上全部已检子模块。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            vendor_src = root / "vendor-src"
            self._init_repo(vendor_src)
            (vendor_src / "render.cpp").write_text("void clear() { return; }\n", encoding="utf-8")
            _git(vendor_src, "add", "render.cpp")
            _git(vendor_src, "commit", "-m", "vendor")

            super_repo = root / "super"
            self._init_repo(super_repo)
            (super_repo / "README").write_text("root\n", encoding="utf-8")
            (super_repo / "HUGE.bin").write_bytes(b"\xb9" * 1024)
            _git(super_repo, "add", "README", "HUGE.bin")
            _git(super_repo, "commit", "-m", "root")
            _git(super_repo, "submodule", "add", str(vendor_src), "vendor")
            _git(super_repo, "commit", "-m", "add submodule")

            workspace = prepare_isolated_workspace(
                "run-empty-needed",
                [str(super_repo)],
                workspace_base=root / "worktrees",
                needed_paths=[],
            )
            isolated_root = Path(workspace.isolated_code_roots[0])
            self.assertTrue((isolated_root / "vendor" / "render.cpp").is_file())
            self.assertFalse((isolated_root / "HUGE.bin").exists())
            artifacts = write_workspace_artifacts(workspace, root / "report")
            self.assertTrue(Path(str(artifacts["manifest_path"])).is_file())
            self.assertIsNone(artifacts["patch_path"])
            isolated_file = isolated_root / "vendor" / "render.cpp"
            isolated_file.write_text("void clear() { return; }\n// patched\n", encoding="utf-8")
            diff = collect_workspace_diff(workspace)
            self.assertTrue(any("render.cpp" in path for path in diff["changed_files"]))
            self.assertFalse(any("HUGE.bin" in path for path in diff["changed_files"]))
            self.assertIn("patched", str(diff.get("diff_text") or ""))

    def test_untracked_nested_repository_is_not_a_patch_change(self) -> None:
        """未跟踪的嵌套仓库不计入本次改动，普通未跟踪源文件仍然计入。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repository = self._make_repository(root)
            nested = repository / "engine-com"
            nested.mkdir()
            _git(nested, "init")
            _git(nested, "config", "user.email", "tests@example.invalid")
            _git(nested, "config", "user.name", "Test User")
            (nested / "README").write_text("other\n", encoding="utf-8")
            _git(nested, "add", "README")
            _git(nested, "commit", "-m", "nested")
            (repository / "src" / "main.cpp").write_text(
                "int value() { return 7; }\n",
                encoding="utf-8",
            )
            (repository / "src" / "extra.cpp").write_text(
                "int extra() { return 1; }\n",
                encoding="utf-8",
            )
            head = _git(repository, "rev-parse", "HEAD")
            workspace = IsolatedCodeWorkspace(
                run_id="run-nested",
                root=repository,
                original_code_roots=[str(repository)],
                isolated_code_roots=[str(repository)],
                repositories=[RepositoryWorktree(repository, repository, head)],
            )
            changed = "\n".join(collect_workspace_diff(workspace)["changed_files"])
            self.assertIn("main.cpp", changed)
            self.assertIn("extra.cpp", changed)
            self.assertNotIn("engine-com", changed)

    def test_preexisting_dirty_file_is_not_this_run_change(self) -> None:
        """开跑前就脏、且这次没再改的文件，不计入补丁差异。"""
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repository = self._make_repository(root)
            old_file = repository / "src" / "main.cpp"
            old_file.write_text("int value() { return 2; }\n", encoding="utf-8")
            workspace = adopt_prepared_checkout("run-dirty", [str(repository)])
            new_file = repository / "src" / "extra.cpp"
            new_file.write_text("int extra() { return 1; }\n", encoding="utf-8")
            old_file.write_text("int value() { return 3; }\n", encoding="utf-8")
            changed = "\n".join(collect_workspace_diff(workspace)["changed_files"])
            self.assertIn("extra.cpp", changed)
            self.assertIn("main.cpp", changed)

            old_file.write_text("int value() { return 2; }\n", encoding="utf-8")
            changed = "\n".join(collect_workspace_diff(workspace)["changed_files"])
            self.assertIn("extra.cpp", changed)
            self.assertNotIn("main.cpp", changed)

    def test_non_git_directory_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            code_root = root / "plain"
            code_root.mkdir()
            with self.assertRaisesRegex(WorktreeIsolationError, "not inside a Git repository"):
                prepare_isolated_workspace(
                    "run-non-git",
                    [str(code_root)],
                    workspace_base=root / "worktrees",
                )

    def test_daemon_delegates_worktree_creation_to_agent_runtime(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repository = self._make_repository(root)
            request = RunRequest(
                crash_log="/tmp/crash.log",
                code_roots=[str(repository / "src")],
                apply_ai_fixes=True,
            )
            command, _ = server._build_cli_cmd(request)
            root_arg = command[command.index("--code-roots") + 1]
            self.assertTrue(os.path.samefile(root_arg, repository / "src"))
            self.assertFalse(hasattr(server, "_prepare_isolated_run"))

    def test_uncommitted_changes_in_code_root_are_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            repository = self._make_repository(root)
            (repository / "src" / "main.cpp").write_text("dirty\n", encoding="utf-8")
            with self.assertRaisesRegex(WorktreeIsolationError, "uncommitted changes"):
                prepare_isolated_workspace(
                    "run-dirty",
                    [str(repository / "src")],
                    workspace_base=root / "worktrees",
                )


if __name__ == "__main__":
    unittest.main()
