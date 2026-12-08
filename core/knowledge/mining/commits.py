#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""读取提交记录、改动文件与 diff，并从 diff 中抽取改动的函数符号。"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Iterator, List, Optional

from .repo_info import RepoInfo, git

SOURCE_SUFFIXES = (".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".hh", ".m", ".mm")
_RECORD_SEP = "\x1e"
_FIELD_SEP = "\x1f"
_HUNK_CONTEXT_RE = re.compile(r"^@@[^@]*@@\s*(.*)$")
_FUNC_NAME_RE = re.compile(r"([A-Za-z_~][\w]*(?:::[A-Za-z_~][\w]*)*)\s*\(")
_NOT_FUNCS = {"if", "for", "while", "switch", "return", "sizeof", "catch", "defined", "static_cast"}


@dataclass
class FileChange:
    """单个文件的增删行数。"""

    path: str
    added: int
    deleted: int

    def is_source(self) -> bool:
        """是否是 C/C++/ObjC 源文件。"""
        return self.path.lower().endswith(SOURCE_SUFFIXES)


@dataclass
class Commit:
    """一个提交及其改动信息；diff 按需加载。"""

    repo: RepoInfo
    sha: str
    date: str
    author: str
    subject: str
    body: str
    files: List[FileChange] = field(default_factory=list)
    _diff: Optional[str] = None

    @property
    def short(self) -> str:
        """10 位短提交号。"""
        return self.sha[:10]

    @property
    def message(self) -> str:
        """完整提交信息（标题 + 正文）。"""
        return f"{self.subject}\n{self.body}".strip()

    def source_files(self) -> List[FileChange]:
        """改动的源码文件。"""
        return [f for f in self.files if f.is_source()]

    def diff(self, max_chars: int = 20000) -> str:
        """源码文件的 unified diff（首次访问时从 git 读取并缓存）。"""
        if self._diff is None:
            paths = [f.path for f in self.source_files()]
            text = git(self.repo.path, "show", "--format=", "--unified=3", self.sha, "--", *paths) if paths else ""
            self._diff = text
        return self._diff[:max_chars]

    def added_lines(self) -> List[str]:
        """diff 中新增的代码行（不含 +++ 文件头）。"""
        return [ln[1:] for ln in self.diff().splitlines() if ln.startswith("+") and not ln.startswith("+++")]

    def changed_symbols(self, limit: int = 8) -> List[str]:
        """从 hunk 头与改动行里抽取改动所在的函数名，按出现次数排序。"""
        counts: dict = {}
        for line in self.diff().splitlines():
            if line.startswith("@@"):
                match = _HUNK_CONTEXT_RE.match(line)
                candidates = _FUNC_NAME_RE.findall(match.group(1)) if match else []
                weight = 3
            elif line[:1] in "+-" and not line.startswith(("+++", "---")):
                candidates = [n for n in _FUNC_NAME_RE.findall(line) if "::" in n]
                weight = 1
            else:
                continue
            for name in candidates:
                if name.split("::")[-1] in _NOT_FUNCS or len(name) < 3:
                    continue
                counts[name] = counts.get(name, 0) + weight
        ranked = sorted(counts.items(), key=lambda kv: (-kv[1], kv[0]))
        return [name for name, _ in ranked[:limit]]


def _parse_numstat(lines: List[str]) -> List[FileChange]:
    """解析 ``git log --numstat`` 的文件行。"""
    files = []
    for line in lines:
        parts = line.split("\t")
        if len(parts) != 3:
            continue
        added = int(parts[0]) if parts[0].isdigit() else 0
        deleted = int(parts[1]) if parts[1].isdigit() else 0
        files.append(FileChange(path=parts[2], added=added, deleted=deleted))
    return files


def iter_commits(
    repo: RepoInfo,
    since: str = "",
    until: str = "",
    limit: int = 0,
    after: str = "",
    search: str = "",
) -> Iterator[Commit]:
    """按时间倒序列出仓库的非合并提交，附带改动文件统计。

    ``after`` 给出时只列出该提交之后、当前 HEAD 能走到的提交，不含该提交本身。
    ``search`` 给出时只列出增删了该字符串的提交（``git log -S``），用于按函数名定向挖掘。
    """
    fmt = _FIELD_SEP.join(["%H", "%ad", "%an", "%s", "%b"])
    args = ["log", "--no-merges", "--date=short", "--numstat", f"--format={_RECORD_SEP}{fmt}{_FIELD_SEP}"]
    if since:
        args.append(f"--since={since}")
    if until:
        args.append(f"--until={until}")
    if limit:
        args.append(f"-n{limit}")
    if search.strip():
        args.append(f"-S{search.strip()}")
    if after.strip():
        args.append(f"{after.strip()}..HEAD")
    for record in git(repo.path, *args, timeout=600).split(_RECORD_SEP):
        if not record.strip():
            continue
        fields = record.split(_FIELD_SEP)
        if len(fields) < 6:
            continue
        sha, date, author, subject, body, stat = fields[:6]
        yield Commit(
            repo=repo,
            sha=sha.strip(),
            date=date.strip(),
            author=author.strip(),
            subject=subject.strip(),
            body=body.strip(),
            files=_parse_numstat(stat.strip().splitlines()),
        )
