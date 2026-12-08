#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Typed run-scoped objects for the Stability Analysis Agent orchestrator.

These dataclasses encapsulate the state that previously travelled as loose
``Dict`` values across ``AgentRuntime``, ``WorkflowContext`` and ``Executor``.
They are intentionally small and dependency-free so the orchestration layer can
adopt them without introducing new runtime requirements.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional, Tuple

#: Payload key that signals the runtime (rather than the workflow) owns the
#: LLM context loop.  Centralized here so all workflows read one constant instead
#: of scattering string literals.
RUNTIME_OWNED_LOOP_FLAG = "_runtime_owned_context_loop"


@dataclass
class RunContext:
    """The single isolated boundary for one run.

    Everything that is per-run — identity, trace, budget, evidence, decisions,
    tool instances — hangs off this object so a concurrent daemon can never
    cross-contaminate two runs through shared mutable ``last_*`` state on an
    executor.  This is the value passed explicitly into workflow execution
    instead of reading implicit ``self.last_run_trace`` on the executor.
    """

    run_id: str
    engine: str = "direct"
    trace: Any = None
    budget: Any = None
    policy: Any = None
    tool_instances: Dict[str, Any] = field(default_factory=dict)
    workflow_instance: Any = None
    #: 本次运行使用的 WorkflowContext；由 executor 写入，替代 executor 上的
    #: ``last_workflow_context`` 可变状态，避免 daemon 长驻进程跨任务污染。
    workflow_context: Any = None
    prepared: Optional["PreparedAnalysis"] = None
    request: Optional["CrashAnalysisRequest"] = None
    plan: Optional["PlanResult"] = None
    repair_plan: Any = None
    verification: Any = None
    decision: Optional["RunDecision"] = None
    code_intelligence: Any = None
    programming_executor: Any = None
    #: 证据与观测存储挂在运行态上，WorkflowContext 只借用不拥有。
    evidence: Any = None
    observations: Any = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Serialize the run-scoped identity and lightweight metadata.

        Large objects (trace, policy, tool instances) are omitted here; they are
        already persisted through their own snapshot/artifact paths.
        """
        return {
            "run_id": self.run_id,
            "engine": self.engine,
            "budget": self.budget.to_dict() if hasattr(self.budget, "to_dict") else dict(self.budget or {}),
            "prepared": self.prepared.to_dict() if self.prepared is not None else None,
            "request": self.request.to_dict() if self.request is not None else None,
            "plan": self.plan.to_dict() if self.plan is not None else None,
            "decision": self.decision.to_dict() if self.decision is not None else None,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, payload: Optional[Dict[str, Any]]) -> Optional["RunContext"]:
        """Rehydrate a lightweight RunContext (trace/budget may be attached later)."""
        if not isinstance(payload, dict):
            return None
        prepared_value = payload.get("prepared")
        prepared = PreparedAnalysis.from_dict(prepared_value) if isinstance(prepared_value, dict) else None
        request_value = payload.get("request")
        request = CrashAnalysisRequest.from_dict(request_value) if isinstance(request_value, dict) else None
        plan_value = payload.get("plan")
        plan = PlanResult.from_dict(plan_value) if isinstance(plan_value, dict) else None
        decision_value = payload.get("decision")
        decision = RunDecision.from_dict(decision_value) if isinstance(decision_value, dict) else None
        return cls(
            run_id=str(payload.get("run_id") or ""),
            engine=str(payload.get("engine") or "direct"),
            budget=payload.get("budget"),
            prepared=prepared,
            request=request,
            plan=plan,
            decision=decision,
            metadata=dict(payload.get("metadata") or {}),
        )


@dataclass
class CrashAnalysisRequest:
    """Typed input boundary for a crash-analysis run.

    This is the adapter→core handoff for the request payload.  The in-workflow
    code still reads the raw mapping (for runtime-injected keys such as resume
    plan and restored trace), but the *primary* inputs are named here so callers
    no longer reach into a loose ``Dict`` for the well-known fields.
    """

    crash_log: str = ""
    library_dir: str = ""
    code_roots: List[str] = field(default_factory=list)
    scope: str = "full"
    run_id: str = ""
    apply_ai_fixes: bool = True
    agent_loop: str = "single"
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "crash_log": self.crash_log,
            "library_dir": self.library_dir,
            "code_roots": list(self.code_roots),
            "scope": self.scope,
            "run_id": self.run_id,
            "apply_ai_fixes": self.apply_ai_fixes,
            "agent_loop": self.agent_loop,
        }
        payload.update(self.extra)
        return payload

    @classmethod
    def from_mapping(cls, value: Any) -> "CrashAnalysisRequest":
        """Build a typed request from a raw payload, keeping unknown keys as extra."""
        raw = value if isinstance(value, dict) else {}
        code_roots = raw.get("code_roots")
        known_keys = {"crash_log", "library_dir", "code_roots", "scope", "run_id",
                      "apply_ai_fixes", "agent_loop"}
        extra = {k: v for k, v in raw.items() if k not in known_keys}
        return cls(
            crash_log=str(raw.get("crash_log") or ""),
            library_dir=str(raw.get("library_dir") or ""),
            code_roots=list(code_roots) if isinstance(code_roots, list) else [],
            scope=str(raw.get("scope") or "full"),
            run_id=str(raw.get("run_id") or ""),
            apply_ai_fixes=bool(raw.get("apply_ai_fixes", True)),
            agent_loop=str(raw.get("agent_loop") or "single"),
            extra=extra,
        )

    @classmethod
    def from_dict(cls, payload: Optional[Dict[str, Any]]) -> Optional["CrashAnalysisRequest"]:
        """Rehydrate a request from a serialized mapping (drops the extra bag)."""
        if not isinstance(payload, dict):
            return None
        return cls.from_mapping(payload)


@dataclass
class PreparedAnalysis:
    """The deterministic, set-up stage of a workflow before the LLM loop.

    ``initial_prompt`` is the assembled prompt; ``context_session`` carries the
    build-up (parsed crash, resolved stack, code context) that the context loop
    draws on; ``skip_context_loop`` lets workflows opt out of further rounds.
    """

    initial_prompt: str = ""
    context_session: Dict[str, Any] = field(default_factory=dict)
    skip_context_loop: bool = False
    early_final_reason: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "initial_prompt": self.initial_prompt,
            "context_session": dict(self.context_session),
            "skip_context_loop": self.skip_context_loop,
            "early_final_reason": self.early_final_reason,
            "metadata": dict(self.metadata),
        }

    @classmethod
    def from_dict(cls, payload: Optional[Dict[str, Any]]) -> "PreparedAnalysis":
        value = payload if isinstance(payload, dict) else {}
        return cls(
            initial_prompt=str(value.get("initial_prompt") or ""),
            context_session=dict(value.get("context_session") or {}),
            skip_context_loop=bool(value.get("skip_context_loop", False)),
            early_final_reason=value.get("early_final_reason"),
            metadata=dict(value.get("metadata") or {}),
        )


@dataclass
class AgentTurn:
    """One bounded interaction of the context loop."""

    round_index: int = 0
    prompt: str = ""
    decision: Any = None
    context_requests: List[Any] = field(default_factory=list)
    evidence_added: Dict[str, Any] = field(default_factory=dict)
    termination_reason: Optional[str] = None
    metadata: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "round_index": self.round_index,
            "decision": self.decision.to_dict() if hasattr(self.decision, "to_dict") else self.decision,
            "context_requests": [r.to_dict() if hasattr(r, "to_dict") else r for r in self.context_requests],
            "evidence_added": dict(self.evidence_added),
            "termination_reason": self.termination_reason,
            "metadata": dict(self.metadata),
        }


@dataclass
class RunDecision:
    """The terminal decision for a run: whether a fix was accepted/rejected."""

    decision: str = "pending"
    status: str = "running"
    reason: Optional[str] = None
    score: float = 0.0
    judge_verdict: Optional[str] = None
    details: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "decision": self.decision,
            "status": self.status,
            "reason": self.reason,
            "score": self.score,
            "judge_verdict": self.judge_verdict,
            "details": dict(self.details),
        }

    @classmethod
    def from_dict(cls, payload: Optional[Dict[str, Any]]) -> "RunDecision":
        value = payload if isinstance(payload, dict) else {}
        return cls(
            decision=str(value.get("decision") or "pending"),
            status=str(value.get("status") or "running"),
            reason=value.get("reason"),
            score=float(value.get("score") or 0.0),
            judge_verdict=value.get("judge_verdict"),
            details=dict(value.get("details") or {}),
        )


#: Evidence confidence tiers for a model-produced conclusion, ordered weakest to
#: strongest.  Final reports should only present ``verified``/``observed`` claims
#: as fact and label the rest as proposals.
EVIDENCE_TIERS = ("proposed", "inferred", "observed", "verified", "contradicted")


@dataclass
class EvidenceAssessment:
    """A single piece of evidence with its verified confidence tier.

    This separates *what the model proposed* from *what the pipeline actually
    observed/verified*, so reports do not present unfounded conclusions as facts.
    """

    claim: str = ""
    tier: str = "proposed"
    source: str = ""
    details: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.tier not in EVIDENCE_TIERS:
            raise ValueError(f"invalid evidence tier: {self.tier}")

    def to_dict(self) -> Dict[str, Any]:
        return {
            "claim": self.claim,
            "tier": self.tier,
            "source": self.source,
            "details": dict(self.details),
        }

    @classmethod
    def from_dict(cls, payload: Optional[Dict[str, Any]]) -> Optional["EvidenceAssessment"]:
        if not isinstance(payload, dict):
            return None
        try:
            return cls(
                claim=str(payload.get("claim") or ""),
                tier=str(payload.get("tier") or "proposed"),
                source=str(payload.get("source") or ""),
                details=dict(payload.get("details") or {}),
            )
        except ValueError:
            return None


@dataclass
class ModelProposal:
    """A hypothesis or conclusion proposed by the model, before evidence checks.

    A proposal is never reported as fact; it becomes an assertion only after an
    :class:`EvidenceAssessment` confirms it at an ``observed``/``verified`` tier.
    """

    summary: str = ""
    reason: str = ""
    assertions: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "summary": self.summary,
            "reason": self.reason,
            "assertions": list(self.assertions),
        }


#: Allowed kinds for a bounded plan step.  Kept small and typed so a planner can
#: never emit an arbitrary open-ended action.
PLAN_STEP_KINDS = (
    "locate",
    "find_callers",
    "find_references",
    "inspect_field",
    "inspect_tests",
    "read_candidate",
    "collect_evidence",
    "verify",
)


@dataclass
class PlanStep:
    """A single bounded, typed sub-task produced by the planner.

    A step never executes anything itself; it is a typed request the run
    orchestrator/gateway may validate and run.  ``depends_on`` carries the
    ordering constraints between steps.
    """

    kind: str
    target: str = ""
    reason: str = ""
    priority: str = "normal"
    depends_on: List[str] = field(default_factory=list)
    step_id: str = ""
    expected_return_form: str = ""

    def __post_init__(self) -> None:
        if self.kind not in PLAN_STEP_KINDS:
            raise ValueError(f"unsupported plan step kind: {self.kind}")
        if not self.step_id:
            self.step_id = f"{self.kind}:{self.target}"

    def to_dict(self) -> Dict[str, Any]:
        return {
            "step_id": self.step_id,
            "kind": self.kind,
            "target": self.target,
            "reason": self.reason,
            "priority": self.priority,
            "depends_on": list(self.depends_on),
            "expected_return_form": self.expected_return_form,
        }

    @classmethod
    def from_dict(cls, payload: Optional[Dict[str, Any]]) -> Optional["PlanStep"]:
        if not isinstance(payload, dict):
            return None
        try:
            return cls(
                kind=str(payload.get("kind") or ""),
                target=str(payload.get("target") or ""),
                reason=str(payload.get("reason") or ""),
                priority=str(payload.get("priority") or "normal"),
                depends_on=list(payload.get("depends_on") or []),
                step_id=str(payload.get("step_id") or ""),
                expected_return_form=str(payload.get("expected_return_form") or ""),
            )
        except ValueError:
            return None


@dataclass
class PlanGoal:
    """A bounded domain goal the planner decomposes into steps.

    ``goal_type`` selects a deterministic decomposition strategy; ``anchors``
    carries the crash anchors (stack symbols, fields, hypotheses) the planner
    reads.  ``extra`` keeps room for future goal-specific inputs.
    """

    goal_type: str = "crash_investigation"
    anchors: Dict[str, Any] = field(default_factory=dict)
    extra: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "goal_type": self.goal_type,
            "anchors": dict(self.anchors),
            "extra": dict(self.extra),
        }


@dataclass
class PlanResult:
    """The bounded, ordered plan produced for a goal.

    ``steps`` are ordered and dependency-constrained; ``truncated`` flags that
    the ``max_steps`` budget cut the plan short; ``complete`` is False when the
    planner could not cover the goal within budget.
    """

    goal: PlanGoal = field(default_factory=PlanGoal)
    steps: List[PlanStep] = field(default_factory=list)
    truncated: bool = False
    complete: bool = True
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "goal": self.goal.to_dict(),
            "steps": [s.to_dict() for s in self.steps],
            "truncated": self.truncated,
            "complete": self.complete,
            "reason": self.reason,
        }

    @classmethod
    def from_dict(cls, payload: Optional[Dict[str, Any]]) -> Optional["PlanResult"]:
        if not isinstance(payload, dict):
            return None
        goal_value = payload.get("goal")
        goal = PlanGoal(
            goal_type=str((goal_value or {}).get("goal_type") or "crash_investigation"),
            anchors=dict((goal_value or {}).get("anchors") or {}),
            extra=dict((goal_value or {}).get("extra") or {}),
        ) if isinstance(goal_value, dict) else PlanGoal()
        steps = [s for s in (PlanStep.from_dict(x) for x in payload.get("steps") or []) if s is not None]
        return cls(
            goal=goal,
            steps=steps,
            truncated=bool(payload.get("truncated", False)),
            complete=bool(payload.get("complete", True)),
            reason=str(payload.get("reason") or ""),
        )


__all__ = [
    "RunContext",
    "PreparedAnalysis",
    "AgentTurn",
    "RunDecision",
    "CrashAnalysisRequest",
    "EvidenceAssessment",
    "ModelProposal",
    "PlanStep",
    "PlanGoal",
    "PlanResult",
    "PLAN_STEP_KINDS",
    "EVIDENCE_TIERS",
]
