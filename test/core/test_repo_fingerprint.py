"""Tests for the unified repository fingerprint (submodule-aware)."""
from __future__ import annotations

import subprocess
import tempfile
import unittest
from pathlib import Path

from core.services.repo_fingerprint import changed_files, repo_fingerprint


def _git(root: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(root), *args], check=True,
                   capture_output=True, text=True)


def _init_repo(root: Path) -> None:
    root.mkdir(parents=True, exist_ok=True)
    _git(root, "init", "-q")
    _git(root, "config", "user.email", "t@t.t")
    _git(root, "config", "user.name", "t")
    (root / "a.txt").write_text("one", encoding="utf-8")
    _git(root, "add", "a.txt")
    _git(root, "commit", "-q", "-m", "c1")


class RepoFingerprintTest(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_none_for_empty(self) -> None:
        self.assertIsNone(repo_fingerprint([]))

    def test_non_git_uses_path(self) -> None:
        fp = repo_fingerprint([str(self.root)])
        self.assertIsNotNone(fp)
        self.assertEqual(len(fp), 64)

    def test_changes_on_new_commit(self) -> None:
        repo = self.root / "r"
        _init_repo(repo)
        fp1 = repo_fingerprint([str(repo)])
        (repo / "a.txt").write_text("two", encoding="utf-8")
        _git(repo, "add", "a.txt")
        _git(repo, "commit", "-q", "-m", "c2")
        fp2 = repo_fingerprint([str(repo)])
        self.assertNotEqual(fp1, fp2)

    def test_changed_files_between_commits(self) -> None:
        repo = self.root / "r"
        _init_repo(repo)
        old = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                             capture_output=True, text=True).stdout.strip()
        (repo / "b.txt").write_text("new", encoding="utf-8")
        _git(repo, "add", "b.txt")
        _git(repo, "commit", "-q", "-m", "c2")
        new = subprocess.run(["git", "-C", str(repo), "rev-parse", "HEAD"],
                             capture_output=True, text=True).stdout.strip()
        changed = changed_files(old, new, [str(repo)])
        self.assertEqual(changed, [str((repo / "b.txt").resolve())])


if __name__ == "__main__":
    unittest.main()