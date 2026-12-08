"""定向挖掘：记忆未命中时按崩溃栈函数查修改历史（闭源 ``mining/targeted.py`` 开源版）。

只看增删了这些函数名的提交（``git log -S``），不再按提交信息关键词筛选，
所以提交信息写得简单的修复也能找回来；是否是崩溃修复仍由大模型判断。
带三重停止：命中即停、次数上限、时间上限。
"""
from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

from core.knowledge.mining.commits import iter_commits
from core.knowledge.mining.grouping import KnowledgeIndex, group_commits
from core.knowledge.mining.ledger import Ledger
from core.knowledge.mining.repo_info import discover_repos
from core.knowledge.mining.rules import RuleSet

logger = logging.getLogger(__name__)

LlmFn = Callable[[str], str]
OutFn = Callable[[str], None]

#: 定向挖掘的规则：只要求改了源码，不看提交信息关键词。
TARGET_RULES = {
    "exclude": {"message_regex": [r"^\s*Revert\b"],
                "only_paths": ["**/test/**", "**/tests/**", "*.md", "**/*.md"]},
    "require": {"source_suffixes": [".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".m", ".mm"],
                "max_source_files": 20},
    "include": {"source_suffixes": [".c", ".cc", ".cpp", ".cxx", ".h", ".hpp", ".m", ".mm"]},
}

#: 停止原因。
TARGET_HIT = "targeted_hit"
TARGET_DONE = "targeted_done"
TARGET_NO_LLM = "targeted_no_llm"
TARGET_BUDGET = "targeted_budget"


def pick_functions(frames: Sequence[str], limit: int = 3) -> List[str]:
    """取栈里最靠前的几个业务函数（限定名，去掉系统与标准库）。"""
    picked: List[str] = []
    for name in frames:
        text = str(name).split("(")[0].strip()
        if "::" not in text or text.startswith(("std::", "__")) or text in picked:
            continue
        picked.append(text)
        if len(picked) >= limit:
            break
    return picked


def targeted_mine(
    code_roots: Sequence[Path],
    functions: Sequence[str],
    llm: Optional[LlmFn],
    *,
    pack_id: Optional[str] = None,
    max_commits: int = 30,
    max_seconds: float = 0.0,
    out: OutFn = lambda *_: None,
    cancellation: Optional[object] = None,
) -> Dict[str, object]:
    """按函数名查修改历史，大模型认定是崩溃修复的写进候选池。

    命中第一条可用候选即停止（``stop_reason=targeted_hit``）；``max_seconds``
    给出时超时也停止。返回 ``{"actions", "stop_reason", "hits"}``。
    """
    from core.knowledge.candidates import pool_dir
    from core.knowledge.mining.mine import process_group
    from core.knowledge.home import memories_dir

    counts: Dict[str, int] = {}
    hits: List[Dict[str, str]] = []
    started = time.monotonic()
    stop_reason = TARGET_DONE
    if llm is None:
        return {"actions": {}, "stop_reason": TARGET_NO_LLM, "hits": []}
    ruleset = RuleSet.from_mapping(TARGET_RULES)
    for code_root in code_roots:
        if cancellation is not None:
            cancellation.raise_if_cancelled()
        try:
            repos = discover_repos(Path(code_root))
        except SystemExit:
            continue
        for repo in repos:
            repo_pack = pack_id or repo.name.replace("/", "-")
            ledger = Ledger.for_pack(repo_pack)
            known = KnowledgeIndex.build(memories_dir() / repo_pack, pool_dir(repo_pack))
            items = []
            for function in functions:
                simple = function.split("::")[-1]
                for commit in iter_commits(repo, limit=max_commits, search=simple):
                    if cancellation is not None:
                        cancellation.raise_if_cancelled()
                    if max_seconds and time.monotonic() - started > max_seconds:
                        return {"actions": counts, "stop_reason": TARGET_BUDGET, "hits": hits}
                    result = ruleset.evaluate(commit)
                    if result.included and any(function in s or simple in s
                                               for s in commit.changed_symbols(20)):
                        items.append((commit, [f"targeted={function}"]))
            for group in group_commits(items):
                if ledger.decided(group) or known.covering(group):
                    continue
                if max_seconds and time.monotonic() - started > max_seconds:
                    stop_reason = TARGET_BUDGET
                    break
                result = process_group(group, llm, repo_pack)
                if cancellation is not None:
                    cancellation.raise_if_cancelled()
                action = str(result.get("action"))
                counts[action] = counts.get(action, 0) + 1
                if action != "llm_failed":
                    ledger.record(group, action, reason=str(result.get("reason") or ""),
                                  doc=str(result.get("path") or ""), origin="targeted")
                out(f"定向 {repo.label()} {group.primary.short}: {action}")
                if action in {"candidate", "candidate_updated"}:
                    hits.append({"function": ", ".join(functions),
                                 "path": str(result.get("path") or ""),
                                 "subject": group.primary.subject})
                    stop_reason = TARGET_HIT
                    break
            if stop_reason in {TARGET_HIT, TARGET_BUDGET}:
                break
        if stop_reason in {TARGET_HIT, TARGET_BUDGET}:
            break
    return {"actions": counts, "stop_reason": stop_reason, "hits": hits}
