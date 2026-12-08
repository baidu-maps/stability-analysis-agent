#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""识别代码目录对应的仓库、分支、HEAD 与已检出子模块。"""

from __future__ import annotations

import re
import subprocess
from contextvars import ContextVar
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import List, Optional


_GIT_TOKEN = ContextVar("mining_git_token", default=None)


@contextmanager
def git_cancellation(token):
    handle = _GIT_TOKEN.set(token)
    try:
        yield
    finally:
        _GIT_TOKEN.reset(handle)


def git(repo: Path, *args: str, timeout: int = 120) -> str:
    """在 ``repo`` 执行只读 git 命令，失败返回空串。"""
    token = _GIT_TOKEN.get()
    if token is not None:
        remaining = token.remaining_seconds()
        if remaining is not None:
            timeout = min(timeout, remaining)
    try:
        done = subprocess.run(
            ["git", "-C", str(repo), *args],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired:
        if token is not None:
            token.cancel()
            token.raise_if_cancelled()
        return ""
    except (OSError, subprocess.SubprocessError):
        return ""
    if token is not None:
        token.raise_if_cancelled()
    return done.stdout if done.returncode == 0 else ""


def _repo_name(repo: Path) -> str:
    """从 origin 地址推出 ``group/sub/name`` 形式的仓库名，取不到时用目录名。"""
    url = git(repo, "remote", "get-url", "origin").strip()
    if not url:
        return repo.name
    path = re.sub(r"^[a-z+]+://[^/]+/", "", url)
    path = re.sub(r"^[^@]+@[^:/]+[:/]", "", path)
    path = re.sub(r"^\d+/", "", path)
    path = path.rstrip("/")
    return path[:-4] if path.endswith(".git") else path


@dataclass
class RepoInfo:
    """一个待扫描的 git 仓库（主仓库或子模块）。"""

    path: Path
    name: str
    branch: str
    head: str
    rel: str  # 相对主仓库根的路径，主仓库为 "."

    def label(self) -> str:
        """用于展示的仓库标签。"""
        return self.name if self.rel == "." else f"{self.rel}"

    def relpath(self, path: str) -> str:
        """仓库内路径转成相对主仓库根的路径。"""
        return path if self.rel == "." else f"{self.rel}/{path}"


def inspect_repo(path: Path, rel: str = ".") -> Optional[RepoInfo]:
    """读取单个仓库的名称、分支与 HEAD；不是 git 仓库时返回 None。"""
    if not (path / ".git").exists():
        return None
    head = git(path, "rev-parse", "--short=10", "HEAD").strip()
    if not head:
        return None
    branch = git(path, "rev-parse", "--abbrev-ref", "HEAD").strip() or "HEAD"
    return RepoInfo(path=path, name=_repo_name(path), branch=branch, head=head, rel=rel)


def discover_repos(code_root: Path, only: Optional[List[str]] = None) -> List[RepoInfo]:
    """返回主仓库加已检出的子模块；``only`` 给出时只保留这些相对路径（"." 表示主仓库）。"""
    root = inspect_repo(code_root)
    if root is None:
        raise SystemExit(f"不是 git 仓库: {code_root}")
    repos = [root]
    for line in git(code_root, "submodule", "status").splitlines():
        parts = line.split()
        if len(parts) < 2:
            continue
        sub = inspect_repo(code_root / parts[1], rel=parts[1])
        if sub is not None:
            repos.append(sub)
    if only:
        wanted = set(only)
        repos = [repo for repo in repos if repo.rel in wanted]
    return repos
