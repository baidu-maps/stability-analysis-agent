"""多 Agent 的成本与停止机制。

多 Agent 最容易失控的地方是 A 让 B 查、B 又让 C 查。这里把三件事钉死：
默认只跑 1~2 个子 Agent、独立任务才并行、调用次数/Token/时间都有上限，
并且相同输入+相同模型配置直接复用缓存结果。
"""
from __future__ import annotations

import logging
import threading
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from core.agents.contract import AgentReport, payload_hash

logger = logging.getLogger(__name__)

#: 预算耗尽时的停止原因。
STOP_BUDGET = "agent_budget_exhausted"
STOP_ENOUGH_EVIDENCE = "enough_evidence"
STOP_CONTRADICTION = "contradiction"
STOP_NONE = ""


@dataclass
class AgentBudget:
    """一次分析内所有子 Agent 共享的预算；0 表示不限。"""

    max_agents: int = 2
    max_calls: int = 4
    max_total_tokens: int = 0
    max_total_seconds: float = 0.0
    max_parallel: int = 2
    #: 证据足够即停所需的最少 fact 级证据条数。
    min_facts_to_stop: int = 2
    agent_calls: int = 0
    total_tokens: int = 0
    calls_by_agent: Dict[str, int] = field(default_factory=dict)
    token_usage: Dict[str, int] = field(default_factory=lambda: {
        "input_tokens": 0, "output_tokens": 0, "total_tokens": 0,
    })
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)
    #: 共享的运行期预算（``core.orchestration.runtime.RuntimeBudget``）：
    #: 子 Agent 的 LLM 调用与主循环记在同一本账上，0 表示不限。
    shared: Any = None

    def select(self, candidates: List[str]) -> List[str]:
        """按候选顺序裁剪到 ``max_agents`` 个，默认只跑 1~2 个。"""
        ordered = [str(item) for item in candidates if str(item).strip()]
        limit = self.max_agents if self.max_agents > 0 else len(ordered)
        if "verify_agent" in ordered and limit > 0:
            return [item for item in ordered if item != "verify_agent"][:max(0, limit - 1)] + ["verify_agent"]
        return ordered[:limit]

    def acquire(self, agent: str) -> Optional[str]:
        """申请一次调用额度；返回空串表示允许，否则返回停止原因。"""
        with self._lock:
            # Dispatch is not an LLM call. Only the actual client may charge
            # the shared runtime ledger, including retries and mining.
            if self.max_calls > 0 and self.agent_calls >= self.max_calls:
                return STOP_BUDGET
            self.agent_calls += 1
            key = str(agent or "unknown")
            self.calls_by_agent[key] = int(self.calls_by_agent.get(key, 0)) + 1
        return ""

    def record_usage(self, usage: Optional[Dict[str, Any]]) -> Optional[str]:
        """累计 Token；超限返回停止原因。"""
        value = usage if isinstance(usage, dict) else {}
        input_tokens = int(value.get("input_tokens") or value.get("prompt_tokens") or 0)
        output_tokens = int(value.get("output_tokens") or value.get("completion_tokens") or 0)
        total = int(value.get("total_tokens") or input_tokens + output_tokens)
        with self._lock:
            self.token_usage["input_tokens"] += max(0, input_tokens)
            self.token_usage["output_tokens"] += max(0, output_tokens)
            self.total_tokens += max(0, total)
            self.token_usage["total_tokens"] = self.total_tokens
            if self.max_total_tokens > 0 and self.total_tokens > self.max_total_tokens:
                return STOP_BUDGET
        return ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "max_agents": self.max_agents,
            "max_calls": self.max_calls,
            "max_total_tokens": self.max_total_tokens,
            "agent_calls": self.agent_calls,
            "total_tokens": self.total_tokens,
            "calls_by_agent": dict(self.calls_by_agent),
            "token_usage": dict(self.token_usage),
            "shared_budget": self.shared is not None,
        }


class ReportCache:
    """相同输入 + 相同模型配置复用结果，避免重复付费。"""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._entries: Dict[str, Dict[str, Any]] = {}

    @staticmethod
    def key(task: Any, *, model_config: Optional[Dict[str, Any]] = None,
            agent: str = "", revision: str = "") -> str:
        return payload_hash({"task": task.to_dict() if hasattr(task, "to_dict") else task,
                             "model": model_config or {}, "agent": agent, "revision": revision})

    def get(self, key: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            hit = self._entries.get(str(key))
            return dict(hit) if hit else None

    def put(self, key: str, report: AgentReport) -> None:
        with self._lock:
            self._entries[str(key)] = report.to_dict()

    def stats(self) -> Dict[str, Any]:
        with self._lock:
            return {"entries": len(self._entries)}


def enough_evidence(reports: List[AgentReport], *, min_facts: int = 2) -> bool:
    """已有足够证据时停止调查。"""
    return any(report.agent == "verify_agent" and report.status == "ok"
               and report.supported(min_facts=min_facts) for report in reports)


def has_contradiction(reports: List[AgentReport]) -> bool:
    """出现证据冲突时交给主 Agent 裁决，不再继续放大任务。"""
    return any(report.contradictions for report in reports)
