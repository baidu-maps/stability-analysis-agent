"""Knowledge Mining Agent：异步挖掘历史修复知识。

挖掘流水线由闭源 ``bd_sa.knowledge`` 迁入 :mod:`core.knowledge.mining`：规则筛选
（exclude → require → include）、按卡片/标题分组、台账增量、大模型判断后写候选池。
挖掘在后台线程跑，不阻塞主分析链路；无 LLM 时只做规则筛选并显式标注。
"""
from __future__ import annotations

import logging
import os
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Sequence

from core.agents.base import CAP_KNOWLEDGE
from core.agents.contract import (
    AgentReport, CONFIDENCE_LOW, Evidence, GRADE_INFERENCE, MissingContext,
    STATUS_DEGRADED, STATUS_OK, Task,
)
from core.knowledge.mining.mine import build_parser as _build_parser
from core.knowledge.mining.mine import collect_groups, run as run_mining
from core.knowledge.mining.repo_info import discover_repos
from core.knowledge.mining.rules import RuleSet
from core.orchestration.runtime import CancellationToken

logger = logging.getLogger(__name__)

#: 提交信息命中这些关键字才视为「修复类」提交（规则文件未覆盖时的兜底判断）。
FIX_KEYWORDS = ("fix", "crash", "null", "nullptr", "race", "deadlock", "leak",
                "use-after-free", "double free", "overflow", "修复", "崩溃", "空指针")
DEFAULT_MAX_COMMITS = 200


def _build_args(root: str, max_commits: int) -> Any:
    """构造挖掘参数：限定单仓库、提交数与默认规则文件。"""
    return _build_parser().parse_args([
        "--code-root", str(root), f"--limit={max(1, int(max_commits))}",
    ])


def _merge(left: Dict[str, int], right: Dict[str, int]) -> Dict[str, int]:
    """合并两次挖掘的动作计数。"""
    merged = dict(left)
    for key, value in (right or {}).items():
        merged[key] = int(merged.get(key, 0)) + int(value)
    return merged


@contextmanager
def _knowledge_home(home: Path) -> Iterator[None]:
    """临时把知识根目录指向 Agent 的 home（线程局部，不动进程环境）。"""
    from core.knowledge.home import use_knowledge_home

    with use_knowledge_home(Path(home)):
        yield


class KnowledgeMiningAgent:
    """后台增量挖掘修复知识，产出候选文档。"""

    name = "knowledge_agent"

    def __init__(self, code_roots: Optional[List[str]] = None, *,
                 home: Optional[str] = None,
                 llm: Optional[Callable[[str], str]] = None,
                 max_commits: int = DEFAULT_MAX_COMMITS,
                 auto_llm: bool = False,
                 max_targeted_attempts: int = 2) -> None:
        self.code_roots = [str(item) for item in code_roots or []]
        self.home = Path(home).expanduser() if home else Path.home() / ".stability-analysis-agent" / "knowledge"
        self._llm = llm
        self.max_commits = max(1, int(max_commits))
        #: 未注入 LLM 时是否按 Agent 配置自动构造（默认关闭，避免测试触发真实调用）。
        self._auto_llm_enabled = bool(auto_llm)
        self.capabilities = [CAP_KNOWLEDGE]
        self._lock = threading.Lock()
        self._thread: Optional[threading.Thread] = None
        self._status: Dict[str, Any] = {"state": "idle"}
        #: 定向挖掘：每个符号只挖一次，整轮分析内次数有上限。
        self._targeted_thread: Optional[threading.Thread] = None
        self._targeted_attempts = 0
        self._targeted_done: List[str] = []
        self._pending: List[Dict[str, Any]] = []
        self.max_targeted_attempts = max(1, int(max_targeted_attempts))
        self._cancel = CancellationToken()

    def cancel(self) -> None:
        self._cancel.cancel()

    # ==================== 调度 ====================

    def schedule(self, task: Optional[Task] = None) -> Dict[str, Any]:
        """幂等调度：scheduled/running/done 不重复拉起。"""
        with self._lock:
            state = str(self._status.get("state") or "idle")
            if state in {"scheduled", "running", "done"}:
                return dict(self._status)
            self._status = {"state": "scheduled", "task_id": getattr(task, "task_id", "")}
            self._thread = threading.Thread(target=self._run, args=(task,), daemon=True)
            self._thread.start()
            return dict(self._status)

    def schedule_targeted(self, symbols: Sequence[str], *,
                          task: Optional[Task] = None,
                          max_commits: int = 30,
                          max_seconds: float = 20.0) -> Dict[str, Any]:
        """记忆未命中时的异步定向挖掘；带冷却、次数上限与命中即停。"""
        wanted = [str(item) for item in symbols if str(item).strip()]
        with self._lock:
            if self._cancel.cancel_requested:
                return {"state": "cancelled"}
            if not wanted:
                return {"state": "skipped", "reason": "no_symbol"}
            if self._targeted_attempts >= self.max_targeted_attempts:
                return {"state": "skipped", "reason": "targeted_attempts_exhausted"}
            fresh = [item for item in wanted if item not in self._targeted_done]
            if not fresh:
                return {"state": "skipped", "reason": "targeted_cooldown"}
            if self._targeted_thread is not None and self._targeted_thread.is_alive():
                return {"state": "running", "reason": "targeted_running"}
            self._targeted_attempts += 1
            self._targeted_done.extend(fresh)
            self._status = {"state": "targeted", "symbols": fresh}
            self._targeted_thread = threading.Thread(
                target=self._run_targeted, args=(fresh, task, max_commits, max_seconds),
                daemon=True)
            self._targeted_thread.start()
            return dict(self._status)

    def drain(self) -> List[Dict[str, Any]]:
        """取走异步产出的报告，交给主循环注入下一轮。"""
        with self._lock:
            pending = self._pending
            self._pending = []
        return pending

    def status(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._status)

    def join(self, *, timeout: float = 0.0) -> Dict[str, Any]:
        if self._thread is not None:
            self._thread.join(timeout=timeout or None)
        if self._targeted_thread is not None:
            self._targeted_thread.join(timeout=timeout or None)
        return self.status()

    # ==================== 执行 ====================

    def run(self, task: Task) -> AgentReport:
        """同步入口（测试与需要即时结果时使用）。"""
        return self._mine(task)

    def _run(self, task: Optional[Task]) -> None:
        try:
            report = self._mine(task)
            with self._lock:
                self._status = {"state": "done", "report": report.to_dict()}
                self._pending.append(report.to_dict())
        except Exception as exc:  # noqa: BLE001 - 后台任务不得抛出
            logger.warning("知识挖掘失败: %s", exc)
            with self._lock:
                self._status = {"state": "error", "reason": str(exc)}

    def _mine(self, task: Optional[Task]) -> AgentReport:
        report = AgentReport(agent=self.name, task_id=getattr(task, "task_id", ""))
        context = getattr(task, "context", {}) or {}
        roots = list(context.get("code_roots") or self.code_roots)
        if not roots:
            report.status = STATUS_DEGRADED
            report.reason = "no code root to mine"
            return report
        llm = self._llm if self._llm is not None else (self._auto_llm() if self._auto_llm_enabled else None)
        totals: Dict[str, int] = {}
        logs: List[str] = []
        with _knowledge_home(self.home):
            for root in roots:
                args = _build_args(root, self.max_commits)
                totals = _merge(totals, run_mining(args, llm=llm, out=logs.append))
        written = int(totals.get("candidate", 0)) + int(totals.get("candidate_updated", 0))
        report.status = STATUS_OK if written else STATUS_DEGRADED
        report.confidence = CONFIDENCE_LOW
        report.summary = f"挖掘完成：候选 {written} 条，各组结果 {totals or '无'}。"
        report.evidence.append(Evidence(
            source="knowledge-mining", ref=str(self.home), grade=GRADE_INFERENCE,
            detail=report.summary))
        report.metrics["candidates"] = written
        report.metrics["written"] = written
        report.metrics["actions"] = totals
        report.metrics["log_tail"] = logs[-5:]
        if llm is None:
            report.missing_context.append(MissingContext(
                kind="llm", detail="无可用 LLM，只做了规则筛选",
                suggestion="配置 configs/agent_config.local.json 后挖掘才会调用大模型判断。"))
        return report

    @staticmethod
    def _auto_llm() -> Optional[Callable[[str], str]]:
        from core.knowledge.llm import optional_llm

        return optional_llm(None)

    # ==================== 定向挖掘 ====================

    def _run_targeted(self, symbols: List[str], task: Optional[Task],
                      max_commits: int, max_seconds: float) -> None:
        """后台跑定向挖掘；挖到就把报告放进 pending，由主循环注入下一轮。"""
        from core.knowledge.mining.targeted import targeted_mine

        try:
            deadline = CancellationToken(deadline_sec=max_seconds)
            llm = self._llm if self._llm is not None else (
                self._auto_llm() if self._auto_llm_enabled else None)
            def guarded_llm(prompt):
                self._cancel.raise_if_cancelled()
                deadline.raise_if_cancelled()
                result = llm(prompt)
                self._cancel.raise_if_cancelled()
                deadline.raise_if_cancelled()
                return result
            roots = list((getattr(task, "context", {}) or {}).get("code_roots") or self.code_roots)
            with _knowledge_home(self.home):
                outcome = targeted_mine(
                    [Path(item) for item in roots], symbols, guarded_llm if llm else None,
                    max_commits=max_commits, max_seconds=max_seconds,
                    cancellation=self._cancel)
            report = self._targeted_report(symbols, task, outcome)
            with self._lock:
                self._pending.append(report.to_dict())
                self._status = {"state": "done", "stop_reason": outcome.get("stop_reason"),
                                "report": report.to_dict()}
        except Exception as exc:  # noqa: BLE001 - 后台任务不得抛出
            logger.warning("定向挖掘失败: %s", exc)
            with self._lock:
                self._status = {"state": "error", "reason": str(exc)}

    @staticmethod
    def _targeted_report(symbols: List[str], task: Optional[Task],
                         outcome: Dict[str, Any]) -> AgentReport:
        """把定向挖掘结果转成结构化报告（命中才有 fact 级证据）。"""
        hits = list(outcome.get("hits") or [])
        report = AgentReport(
            agent="knowledge_agent", task_id=getattr(task, "task_id", ""),
            status=STATUS_OK if hits else STATUS_DEGRADED,
            confidence=CONFIDENCE_LOW,
            summary=(f"定向挖掘命中 {len(hits)} 条历史修复。" if hits
                     else f"定向挖掘未命中（{outcome.get('stop_reason')}）。"),
            reason=str(outcome.get("stop_reason") or ""))
        for item in hits:
            report.evidence.append(Evidence(
                source="knowledge-targeted", ref=str(item.get("path") or ""),
                grade=GRADE_INFERENCE,
                detail=f"{item.get('function')} 的历史修复：{item.get('subject')}",
                hypothesis_id=str(getattr(task, "hypothesis_id", "") or "")))
        report.metrics["actions"] = dict(outcome.get("actions") or {})
        report.metrics["stop_reason"] = outcome.get("stop_reason")
        report.metrics["symbols"] = list(symbols)
        report.metrics["revision"] = (getattr(task, "context", {}) or {}).get("revision", "")
        report.metrics["lookup_status"] = "hit" if hits else (
            "unavailable" if outcome.get("stop_reason") == "targeted_no_llm" else "miss")
        if not hits:
            report.missing_context.append(MissingContext(
                kind="knowledge", detail=f"未挖到 {', '.join(symbols)} 的历史修复",
                suggestion="按栈帧补充符号，或提供已符号化的完整调用栈。"))
        return report

    def _scan(self, root: str) -> List[Dict[str, Any]]:
        """兼容旧调用：只返回候选组摘要，不写盘。"""
        args = _build_args(root, self.max_commits)
        groups, stats = collect_groups(
            discover_repos(Path(root).expanduser()), RuleSet.load(Path(args.rules)), limit=self.max_commits)
        return [{"root": root, "key": group.key, "commits": group.shas} for group in groups] if stats else []

    @staticmethod
    def _is_fix(subject: str) -> bool:
        lowered = str(subject or "").lower()
        return any(keyword in lowered for keyword in FIX_KEYWORDS)
