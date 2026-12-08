"""结构化 Agent 间契约：Task / Evidence / Hypothesis / MissingContext。

子 Agent 之间不传自然语言，只传这些结构；``Evidence`` 必须带原始来源
（日志行号、文件路径、代码位置），保证主 Agent 的结论可追溯。
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

#: 证据分级，与 Code Intelligence Engine 保持一致。
GRADE_FACT = "fact"
GRADE_INFERENCE = "inference"
GRADE_UNVERIFIED = "unverified"
EVIDENCE_GRADES = frozenset({GRADE_FACT, GRADE_INFERENCE, GRADE_UNVERIFIED})

#: 可信度分级（有序，用于停止判定）。
CONFIDENCE_LOW = "low"
CONFIDENCE_MEDIUM = "medium"
CONFIDENCE_HIGH = "high"
CONFIDENCE_LEVELS = (CONFIDENCE_LOW, CONFIDENCE_MEDIUM, CONFIDENCE_HIGH)

#: 子 Agent 运行状态。
STATUS_OK = "ok"
STATUS_DEGRADED = "degraded"
STATUS_FAILED = "failed"
STATUS_SKIPPED = "skipped"


def confidence_rank(value: str) -> int:
    """返回可信度的序号，未知值按最低处理。"""
    try:
        return CONFIDENCE_LEVELS.index(str(value or "").strip().lower())
    except ValueError:
        return 0


def payload_hash(value: Any) -> str:
    """稳定、非敏感的指纹，用于缓存复用与幂等标记。"""
    try:
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True, default=str).encode("utf-8")
    except Exception:
        encoded = str(value).encode("utf-8", errors="replace")
    return hashlib.sha256(encoded).hexdigest()[:16]


@dataclass
class Evidence:
    """一条可追溯证据。``ref`` 必须是原始定位（file:line / 日志行号）。"""

    source: str
    ref: str = ""
    detail: str = ""
    grade: str = GRADE_UNVERIFIED
    hypothesis_id: str = ""
    quote: str = ""

    def __post_init__(self) -> None:
        self.source = str(self.source or "").strip()
        self.ref = str(self.ref or "").strip()
        self.grade = str(self.grade or GRADE_UNVERIFIED).strip().lower()
        if self.grade not in EVIDENCE_GRADES:
            self.grade = GRADE_UNVERIFIED

    @classmethod
    def from_mapping(cls, value: Any) -> Optional["Evidence"]:
        if not isinstance(value, dict):
            return None
        return cls(
            source=str(value.get("source") or ""),
            ref=str(value.get("ref") or value.get("location") or ""),
            detail=str(value.get("detail") or value.get("summary") or ""),
            grade=str(value.get("grade") or GRADE_UNVERIFIED),
            hypothesis_id=str(value.get("hypothesis_id") or ""),
            quote=str(value.get("quote") or ""),
        )

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "source": self.source,
            "grade": self.grade,
            "detail": self.detail,
        }
        if self.ref:
            payload["ref"] = self.ref
        if self.quote:
            payload["quote"] = self.quote
        if self.hypothesis_id:
            payload["hypothesis_id"] = self.hypothesis_id
        return payload


@dataclass
class Hypothesis:
    """根因假设。``refutation`` 是预先声明的可反驳条件。"""

    hypothesis_id: str
    statement: str
    confidence: str = CONFIDENCE_LOW
    refutation: str = ""
    evidence_refs: List[str] = field(default_factory=list)
    agent: str = ""

    def __post_init__(self) -> None:
        self.confidence = str(self.confidence or CONFIDENCE_LOW).strip().lower()
        if self.confidence not in CONFIDENCE_LEVELS:
            self.confidence = CONFIDENCE_LOW
        self.evidence_refs = [str(item) for item in (self.evidence_refs or [])]

    @classmethod
    def from_mapping(cls, value: Any, *, agent: str = "") -> Optional["Hypothesis"]:
        if not isinstance(value, dict):
            return None
        statement = str(value.get("statement") or value.get("root_cause") or "").strip()
        if not statement:
            return None
        hypothesis_id = str(value.get("hypothesis_id") or value.get("id") or "").strip()
        if not hypothesis_id:
            hypothesis_id = f"hyp_{payload_hash(statement)}"
        refs = value.get("evidence_refs") or value.get("evidence") or []
        return cls(
            hypothesis_id=hypothesis_id,
            statement=statement,
            confidence=str(value.get("confidence") or CONFIDENCE_LOW),
            refutation=str(value.get("refutation") or ""),
            evidence_refs=[str(item) for item in refs] if isinstance(refs, list) else [],
            agent=str(value.get("agent") or agent),
        )

    def to_dict(self) -> Dict[str, Any]:
        return {
            "hypothesis_id": self.hypothesis_id,
            "statement": self.statement,
            "confidence": self.confidence,
            "refutation": self.refutation,
            "evidence_refs": list(self.evidence_refs),
            "agent": self.agent,
        }


@dataclass
class MissingContext:
    """缺失信息。``suggestion`` 直接面向用户：需要补什么材料。"""

    kind: str
    detail: str = ""
    suggestion: str = ""
    blocking: bool = False

    @classmethod
    def from_mapping(cls, value: Any) -> Optional["MissingContext"]:
        if not isinstance(value, dict):
            return None
        return cls(
            kind=str(value.get("kind") or "unknown"),
            detail=str(value.get("detail") or ""),
            suggestion=str(value.get("suggestion") or ""),
            blocking=bool(value.get("blocking")),
        )

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {"kind": self.kind, "detail": self.detail}
        if self.suggestion:
            payload["suggestion"] = self.suggestion
        if self.blocking:
            payload["blocking"] = True
        return payload


@dataclass
class Contradiction:
    """证据冲突：两条证据指向不同结论。"""

    kind: str
    detail: str = ""
    evidence_refs: List[str] = field(default_factory=list)
    agents: List[str] = field(default_factory=list)

    @classmethod
    def from_mapping(cls, value: Any) -> Optional["Contradiction"]:
        if not isinstance(value, dict):
            return None
        refs = value.get("evidence_refs") or []
        agents = value.get("agents") or []
        return cls(
            kind=str(value.get("kind") or "conflict"),
            detail=str(value.get("detail") or ""),
            evidence_refs=[str(item) for item in refs] if isinstance(refs, list) else [],
            agents=[str(item) for item in agents] if isinstance(agents, list) else [],
        )

    def to_dict(self) -> Dict[str, Any]:
        return {"kind": self.kind, "detail": self.detail,
                "evidence_refs": list(self.evidence_refs), "agents": list(self.agents)}


@dataclass
class Task:
    """主 Agent 派发给子 Agent 的调查任务。"""

    task_id: str
    agent: str
    goal: str
    symbols: List[str] = field(default_factory=list)
    files: List[str] = field(default_factory=list)
    crash: Dict[str, Any] = field(default_factory=dict)
    hypothesis_id: str = ""
    context: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "task_id": self.task_id,
            "agent": self.agent,
            "goal": self.goal,
            "symbols": list(self.symbols),
            "files": list(self.files),
            "crash": dict(self.crash),
            "hypothesis_id": self.hypothesis_id,
            "context": dict(self.context),
        }

    @classmethod
    def from_mapping(cls, value: Any) -> Optional["Task"]:
        if not isinstance(value, dict):
            return None
        goal = str(value.get("goal") or "").strip()
        agent = str(value.get("agent") or "").strip()
        if not goal or not agent:
            return None
        return cls(
            task_id=str(value.get("task_id") or f"task_{payload_hash(value)}"),
            agent=agent,
            goal=goal,
            symbols=[str(item) for item in value.get("symbols") or [] if str(item).strip()],
            files=[str(item) for item in value.get("files") or [] if str(item).strip()],
            crash=dict(value.get("crash")) if isinstance(value.get("crash"), dict) else {},
            hypothesis_id=str(value.get("hypothesis_id") or ""),
            context=dict(value.get("context")) if isinstance(value.get("context"), dict) else {},
        )


@dataclass
class AgentReport:
    """子 Agent 的统一返回值——主 Agent 只消费这个结构。"""

    agent: str
    task_id: str = ""
    status: str = STATUS_OK
    summary: str = ""
    confidence: str = CONFIDENCE_LOW
    evidence: List[Evidence] = field(default_factory=list)
    hypotheses: List[Hypothesis] = field(default_factory=list)
    missing_context: List[MissingContext] = field(default_factory=list)
    contradictions: List[Contradiction] = field(default_factory=list)
    #: 面向用户的材料整改建议（日志不规范时由 Log Agent 产出）。
    guidance: List[str] = field(default_factory=list)
    metrics: Dict[str, Any] = field(default_factory=dict)
    reason: str = ""

    @property
    def fact_evidence(self) -> List[Evidence]:
        return [item for item in self.evidence if item.grade == GRADE_FACT]

    def supported(self, *, min_facts: int = 2) -> bool:
        """证据是否足以停止调查：高可信度 + 足够的 fact 级证据。"""
        return (self.status in {STATUS_OK, STATUS_DEGRADED}
                and confidence_rank(self.confidence) >= confidence_rank(CONFIDENCE_HIGH)
                and len(self.fact_evidence) >= max(1, int(min_facts)))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "agent": self.agent,
            "task_id": self.task_id,
            "status": self.status,
            "summary": self.summary,
            "confidence": self.confidence,
            "evidence": [item.to_dict() for item in self.evidence],
            "hypotheses": [item.to_dict() for item in self.hypotheses],
            "missing_context": [item.to_dict() for item in self.missing_context],
            "contradictions": [item.to_dict() for item in self.contradictions],
            "guidance": list(self.guidance),
            "metrics": dict(self.metrics),
            "reason": self.reason,
        }