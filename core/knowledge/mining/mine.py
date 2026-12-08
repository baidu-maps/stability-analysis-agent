"""历史提交挖掘驱动（闭源 ``bd_sa.knowledge.mining.mine`` 的开源版）。

与闭源的差异只在平台层：知识包/目录换成 :mod:`core.knowledge.home`，
LLM 换成 :mod:`core.knowledge.llm`，不接向量库与准入流水线。
判定顺序保持不变：exclude → require → include → 分组 → 台账去重 → 大模型判断 → 候选池。
"""
from __future__ import annotations

import argparse
import logging
from pathlib import Path
from typing import Callable, Dict, List, Optional, Tuple

from core.knowledge.mining.commits import iter_commits
from core.knowledge.mining.drafting import (
    clean_title, group_prompt, render_group_document, slug_for,
)
from core.knowledge.mining.grouping import CandidateGroup, KnowledgeIndex, group_commits
from core.knowledge.mining.ledger import Ledger
from core.knowledge.mining.repo_info import RepoInfo, discover_repos, git
from core.knowledge.mining.rules import RuleSet, available_rules, load_plugins

logger = logging.getLogger(__name__)

HERE = Path(__file__).resolve().parent
DEFAULT_RULES = HERE / "rules.yaml"
LlmFn = Callable[[str], str]
OutFn = Callable[[str], None]


def build_parser() -> argparse.ArgumentParser:
    """命令行参数。"""
    parser = argparse.ArgumentParser(description="从 git 提交历史挖掘 Crash 修复知识。")
    parser.add_argument("--code-root", required=True, help="代码目录（git 仓库根，子模块一并扫描）")
    parser.add_argument("--since", default="", help="起始日期，如 2025-01-01；给出时不走增量")
    parser.add_argument("--until", default="", help="截止日期")
    parser.add_argument("--after", default="", help="只读取该提交之后的历史（不含该提交）")
    parser.add_argument("--limit", type=int, default=0, help="每个仓库最多读取的提交数，0 表示不限")
    parser.add_argument("--repos", default="", help="只扫这些仓库，逗号分隔的相对路径，'.' 为主仓库")
    parser.add_argument("--rules", default=str(DEFAULT_RULES), help="规则文件（YAML/JSON）")
    parser.add_argument("--rules-plugin", action="append", default=[], help="外部规则插件 .py，可多次指定")
    parser.add_argument("--max-groups", type=int, default=0, help="每个仓库本次最多处理的组数，0 表示不限")
    parser.add_argument("--include-covered", action="store_true", help="已被知识覆盖的组也处理")
    parser.add_argument("--include-decided", action="store_true", help="台账里处理过的组重新处理")
    parser.add_argument("--dry-run", action="store_true", help="只列出候选组，不调用大模型、不写文件")
    parser.add_argument("--list-rules", action="store_true", help="列出可用规则类型后退出")
    return parser


def collect_groups(repos: List[RepoInfo], ruleset: RuleSet, since: str = "",
                   until: str = "", limit: int = 0, after: str = "") -> Tuple[List[CandidateGroup], Dict[str, int]]:
    """读取提交、按规则筛选并分组；返回候选组与统计。"""
    stats: Dict[str, int] = {"commits": 0, "matched": 0}
    items: List[Tuple[object, List[str]]] = []
    for repo in repos:
        for commit in iter_commits(repo, since=since, until=until, limit=limit, after=after):
            stats["commits"] += 1
            result = ruleset.evaluate(commit)
            if result.included:
                stats["matched"] += 1
                items.append((commit, result.hits))
    groups = group_commits(items)
    stats["groups"] = len(groups)
    return groups, stats


def _incremental_after(repo: RepoInfo, ledger: Ledger) -> str:
    """台账里记下的上次 HEAD；该提交已不在本检出时返回空串，从头扫。"""
    previous = ledger.scanned_head(repo.name, repo.branch)
    if previous and git(repo.path, "rev-parse", "--verify", "--quiet", previous + "^{commit}").strip():
        return previous
    return ""


def process_group(group: CandidateGroup, llm: LlmFn, pack_id: str) -> Dict[str, object]:
    """让大模型判断一组提交，值得沉淀就写进候选池。"""
    from core.knowledge.candidates import write_candidate
    from core.knowledge.document import judge_and_draft

    verdict = judge_and_draft(llm, group_prompt(group))
    if verdict["failed"]:
        return {"action": "llm_failed", "reason": verdict["reason"]}
    if not verdict["worth"]:
        return {"action": "not_worth", "reason": verdict["reason"]}
    doc = render_group_document(group, verdict["fields"])
    if not doc["symbols"]:
        return {"action": "skipped", "reason": "no_symbols"}
    result = write_candidate(pack_id=pack_id, slug=slug_for(group), text=doc["text"],
                             symbols=doc["symbols"], origin="commit_history")
    return {**result, "llm_reason": verdict["reason"]}


def mine_repo(repo: RepoInfo, args: argparse.Namespace, ruleset: RuleSet,
              llm: Optional[LlmFn], out: OutFn) -> Dict[str, int]:
    """挖一个仓库：筛选、去重、交给大模型、写候选池，最后记下扫到的 HEAD。"""
    from core.knowledge.candidates import pool_dir
    from core.knowledge.home import memories_dir

    pack_id = repo.name.replace("/", "-")
    ledger = Ledger.for_pack(pack_id)
    incremental = not (args.since or args.after)
    after = _incremental_after(repo, ledger) if incremental else args.after
    groups, stats = collect_groups([repo], ruleset, args.since, args.until, args.limit, after)
    pool = pool_dir(pack_id)
    index = KnowledgeIndex.build(memories_dir() / pack_id, pool)
    pending: List[CandidateGroup] = []
    skipped_decided = skipped_covered = 0
    for group in groups:
        if not args.include_decided and ledger.decided(group):
            skipped_decided += 1
        elif not args.include_covered and index.covering(group):
            skipped_covered += 1
        else:
            pending.append(group)
    truncated = bool(args.max_groups) and len(pending) > args.max_groups
    if truncated:
        pending = pending[:args.max_groups]
    scope = f"{after[:10]}..HEAD" if after else f"{args.since or '最早'} 至 {args.until or '现在'}"
    out(f"[{repo.rel}] {repo.name} 分支 {repo.branch} 范围 {scope}：提交 {stats['commits']} 个，"
        f"命中规则 {stats['matched']} 个，分为 {stats['groups']} 组；台账已处理 {skipped_decided} 组，"
        f"知识已覆盖 {skipped_covered} 组，本次处理 {len(pending)} 组")
    counts: Dict[str, int] = {}
    if args.dry_run or llm is None:
        if llm is None and pending:
            out("无可用 LLM：本次不判断、不写候选池。")
        return counts
    for group in pending:
        result = process_group(group, llm, pack_id)
        action = str(result.get("action"))
        counts[action] = counts.get(action, 0) + 1
        out(f"  → {action}: {clean_title(group.primary.subject)} "
            f"{result.get('path') or result.get('reason') or ''}")
        if action == "llm_failed":
            # 大模型失败不记台账、不推进扫描进度，下次重试这一组。
            truncated = True
            continue
        ledger.record(group, action, reason=str(result.get("reason") or ""),
                      doc=str(result.get("path") or ""))
    if not truncated:
        head = git(repo.path, "rev-parse", "HEAD").strip()
        if head:
            ledger.record_scan(repo.name, repo.branch, head)
    return counts


def run(args: argparse.Namespace, llm: Optional[LlmFn] = None, out: OutFn = print) -> Dict[str, int]:
    """执行一次挖掘；``llm`` 为空时按 Agent 配置构造，构造失败则只筛选不写盘。"""
    load_plugins(args.rules_plugin)
    if args.list_rules:
        out("可用规则类型: " + ", ".join(available_rules()))
        return {}
    code_root = Path(args.code_root).expanduser().resolve()
    ruleset = RuleSet.load(Path(args.rules).expanduser())
    only = [item.strip() for item in args.repos.split(",") if item.strip()] or None
    repos = discover_repos(code_root, only)
    if llm is None and not args.dry_run:
        from core.knowledge.llm import optional_llm

        llm = optional_llm(None)
    totals: Dict[str, int] = {}
    for repo in repos:
        for action, count in mine_repo(repo, args, ruleset, llm, out).items():
            totals[action] = totals.get(action, 0) + count
    out("本次结果: " + (", ".join(f"{k}={v}" for k, v in sorted(totals.items())) or "无"))
    return totals


def main(argv: Optional[List[str]] = None) -> int:
    """命令行入口。"""
    run(build_parser().parse_args(argv))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())