"""多 Agent 架构：结构化契约 + 子 Agent + 受控调度。

设计约束：
- 子 Agent 各有独立任务与证据来源，不是把同一个问题问多个 LLM。
- Agent 之间只传 :class:`~core.agents.contract.AgentReport` 结构，不传自然语言。
- 默认只跑 1~2 个子 Agent，独立任务并行，调用/Token 有上限，证据足够即停。
"""
from core.agents.base import (
    AgentRegistry, CAP_CODE, CAP_KNOWLEDGE, CAP_LOG, CAP_THREAD, CAP_VERIFY, SubAgent,
)
from core.agents.budget import (
    AgentBudget, ReportCache, STOP_BUDGET, STOP_CONTRADICTION, STOP_ENOUGH_EVIDENCE,
    enough_evidence, has_contradiction,
)
from core.agents.contract import (
    AgentReport, CONFIDENCE_HIGH, CONFIDENCE_LOW, CONFIDENCE_MEDIUM, Contradiction,
    EVIDENCE_GRADES, Evidence, GRADE_FACT, GRADE_INFERENCE, GRADE_UNVERIFIED,
    Hypothesis, MissingContext, Task, confidence_rank, payload_hash,
)
from core.agents.dispatcher import AgentDispatcher, DispatchResult, RouteRule, build_default_registry

__all__ = [
    "AgentBudget", "AgentDispatcher", "AgentRegistry", "AgentReport", "CONFIDENCE_HIGH",
    "CONFIDENCE_LOW", "CONFIDENCE_MEDIUM", "Contradiction", "DispatchResult",
    "EVIDENCE_GRADES", "Evidence", "GRADE_FACT", "GRADE_INFERENCE", "GRADE_UNVERIFIED",
    "Hypothesis", "MissingContext", "ReportCache", "RouteRule", "STOP_BUDGET",
    "STOP_CONTRADICTION", "STOP_ENOUGH_EVIDENCE", "SubAgent", "Task",
    "CAP_CODE", "CAP_KNOWLEDGE", "CAP_LOG", "CAP_THREAD", "CAP_VERIFY",
    "build_default_registry", "confidence_rank", "enough_evidence",
    "has_contradiction", "payload_hash",
]