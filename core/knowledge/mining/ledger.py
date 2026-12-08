#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""挖矿台账：记录每组提交的处理结果，下次运行跳过已处理的组。"""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional

from .grouping import CandidateGroup


class Ledger:
    """``<知识根>/state/mining/<pack_id>.json`` 的读写封装。"""

    def __init__(self, path: Path) -> None:
        """加载已有台账，不存在时为空。"""
        self.path = path
        data: Dict[str, Any] = {}
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
            except ValueError:
                data = {}
        self.entries: Dict[str, Dict[str, Any]] = dict(data.get("entries") or {})
        self.scanned: List[Dict[str, Any]] = [
            item for item in list(data.get("scanned") or []) if isinstance(item, dict)
        ]
        self._known_shas = {sha for e in self.entries.values() for sha in e.get("commits") or []}

    @classmethod
    def for_pack(cls, pack_id: str) -> "Ledger":
        """某个知识包的台账，放在知识根目录的 state 下。"""
        from core.knowledge.home import home_state_dir

        return cls(home_state_dir() / "mining" / f"{pack_id}.json")

    def merge(self, other: Dict[str, Any]) -> None:
        """并入另一份台账（导入时用）：组记录取并集，扫描进度保留已有的。"""
        for key, entry in dict(other.get("entries") or {}).items():
            self.entries.setdefault(key, entry)
        known = {(item.get("repo"), item.get("branch")) for item in self.scanned}
        for item in other.get("scanned") or []:
            if isinstance(item, dict) and (item.get("repo"), item.get("branch")) not in known:
                self.scanned.append(item)
        self.save()

    def decided(self, group: CandidateGroup) -> Optional[Dict[str, Any]]:
        """该组（或组内任一提交）已有的处理记录。"""
        if group.key in self.entries:
            return self.entries[group.key]
        for sha in group.shas:
            if sha in self._known_shas:
                return {"decision": "seen", "commit": sha}
        return None

    def record(self, group: CandidateGroup, decision: str, **extra: Any) -> None:
        """写入一组的处理结果并立即落盘，中途退出也不丢。"""
        primary = group.primary
        self.entries[group.key] = {
            "decision": decision,
            "commits": group.shas,
            "cards": group.cards,
            "repo": primary.repo.name,
            "subject": primary.subject,
            "at": datetime.now(timezone.utc).isoformat(),
            **extra,
        }
        self._known_shas.update(group.shas)
        self.save()

    def scanned_head(self, repo: str, branch: str) -> str:
        """该仓库该分支上次扫到的提交；没扫过时返回空串。"""
        for item in self.scanned:
            if item.get("repo") == repo and item.get("branch") == branch:
                return str(item.get("head") or "")
        return ""

    def record_scan(self, repo: str, branch: str, head: str) -> None:
        """记下该仓库该分支已经扫到的提交。"""
        self.scanned = [
            item for item in self.scanned
            if not (item.get("repo") == repo and item.get("branch") == branch)
        ]
        self.scanned.append({
            "repo": repo,
            "branch": branch,
            "head": head,
            "at": datetime.now(timezone.utc).isoformat(),
        })
        self.save()

    def save(self) -> None:
        """写回台账文件。"""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = {"version": 1, "entries": self.entries, "scanned": self.scanned}
        self.path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    def summary(self) -> Dict[str, int]:
        """按处理结果统计条数。"""
        counts: Dict[str, int] = {}
        for entry in self.entries.values():
            key = str(entry.get("decision") or "unknown")
            counts[key] = counts.get(key, 0) + 1
        return counts

    def keys(self) -> List[str]:
        """全部已记录的组键。"""
        return list(self.entries)
