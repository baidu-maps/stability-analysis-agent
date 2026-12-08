#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把候选提交按卡片号或改动文件分组，并检查知识域是否已覆盖。"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Dict, List

from .commits import Commit

CARD_RE = re.compile(r"(?<![A-Za-z0-9_])([A-Za-z][A-Za-z0-9]*(?:-[A-Za-z][A-Za-z0-9]*)*-\d{3,})")


def cards_of(commit: Commit) -> List[str]:
    """提交信息里的 iCafe 卡片号。"""
    return sorted(set(CARD_RE.findall(commit.message)))


@dataclass
class CandidateGroup:
    """同一修复的一组提交（同卡片号，或同标题的 cherry-pick）。"""

    key: str
    commits: List[Commit] = field(default_factory=list)
    hits: List[str] = field(default_factory=list)

    @property
    def primary(self) -> Commit:
        """改动最多的那个提交作为代表。"""
        return max(self.commits, key=lambda c: sum(f.added + f.deleted for f in c.source_files()))

    @property
    def cards(self) -> List[str]:
        """组内全部卡片号。"""
        return sorted({card for commit in self.commits for card in cards_of(commit)})

    @property
    def shas(self) -> List[str]:
        """组内全部 10 位提交号。"""
        return [commit.short for commit in self.commits]

    def symbols(self, limit: int = 8) -> List[str]:
        """组内改动的函数符号（去重，保持顺序）。"""
        seen: List[str] = []
        for commit in self.commits:
            for name in commit.changed_symbols(limit):
                if name not in seen:
                    seen.append(name)
        return seen[:limit]


def _normalize_subject(subject: str) -> str:
    """去掉卡片号、括号标签后的标题，用来识别 cherry-pick。"""
    text = CARD_RE.sub("", subject)
    text = re.sub(r"【[^】]*】|\[[^\]]*\]", "", text)
    return re.sub(r"\s+", "", text).lower()


def group_commits(items: List[tuple]) -> List[CandidateGroup]:
    """``items`` 为 (commit, hits)；按卡片号分组，没有卡片号时按规范化标题分组。"""
    groups: Dict[str, CandidateGroup] = {}
    for commit, hits in items:
        cards = cards_of(commit)
        key = "card:" + cards[0] if cards else "subject:" + hashlib.sha1(
            _normalize_subject(commit.subject).encode("utf-8")).hexdigest()[:12]
        group = groups.setdefault(key, CandidateGroup(key=key))
        group.commits.append(commit)
        for hit in hits:
            if hit not in group.hits:
                group.hits.append(hit)
    ordered = sorted(groups.values(), key=lambda g: max(c.date for c in g.commits), reverse=True)
    return ordered


@dataclass
class KnowledgeIndex:
    """知识域里出现过的提交号、卡片号与符号，用于判断候选是否已沉淀。"""

    docs: Dict[str, str] = field(default_factory=dict)

    @classmethod
    def build(cls, *pack_roots: Path) -> "KnowledgeIndex":
        """读取一个或多个知识包目录下的文档与配方（不含评测用例）。"""
        docs = {}
        for pack_root in pack_roots:
            if pack_root is None or not Path(pack_root).is_dir():
                continue
            for path in sorted(Path(pack_root).rglob("*")):
                if not path.is_file() or path.suffix not in {".md", ".json"}:
                    continue
                if ".review" in path.parts or path.parent.name == "evals":
                    continue
                docs[str(path)] = path.read_text(encoding="utf-8", errors="ignore")
        return cls(docs=docs)

    def covering(self, group: CandidateGroup) -> List[str]:
        """返回已经提到该组提交号、卡片号，或命中两个及以上改动符号的文档。"""
        found = []
        symbols = [s for s in group.symbols() if "::" in s]
        for path, text in self.docs.items():
            if any(sha[:9] in text for sha in group.shas) or any(card in text for card in group.cards):
                found.append(path)
                continue
            if len([s for s in symbols if s in text]) >= 2:
                found.append(path)
        return found
