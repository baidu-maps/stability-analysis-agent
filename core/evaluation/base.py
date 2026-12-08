#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一评估接口：门禁结果、评估器协议与验证分级。

门禁只看模型回复、修复方案和改动记录，不编译、不运行。编译（L1）和运行复现（L2）
只留接口，当前固定返回 ``skipped``；``skipped`` 永远不能算作通过。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Mapping, Optional, Protocol, Sequence

# 门禁层：A 回复结构，B 证据与方案，C 改动记录。
GATE_LAYERS = ("response", "evidence", "change")

# 验证分级。L0 为静态门禁，L1/L2 当前只留接口。
VERIFICATION_LEVELS = ("L0", "L1", "L2")

# 只有 passed 算通过；skipped / failed / error 都不能当作通过。
EVAL_STATUSES = ("passed", "failed", "skipped", "error")


@dataclass(frozen=True)
class GateFinding:
    """单项门禁的检查结果。"""

    gate: str
    layer: str
    status: str
    reason: str = ""
    feedback: str = ""
    # 可修正：再给模型一轮能改好（格式、补丁不完整、缺证据引用）。
    # 不可修正：输入本身不足，重做也没用，直接降级结束。
    fixable: bool = True
    details: Dict[str, Any] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """校验层与状态取值。"""
        if self.layer not in GATE_LAYERS:
            raise ValueError(f"unknown gate layer: {self.layer}")
        if self.status not in EVAL_STATUSES:
            raise ValueError(f"unknown gate status: {self.status}")

    @property
    def passed(self) -> bool:
        """只有 passed 算通过。"""
        return self.status == "passed"

    @property
    def blocking(self) -> bool:
        """失败或出错的门禁会阻止本轮结束。"""
        return self.status in {"failed", "error"}

    def signature(self) -> str:
        """同一门禁、同一原因视为同一个问题，用于判断是否原地打转。"""
        progress = {k: self.details[k] for k in ("missing_count", "missing_signatures", "missing") if k in self.details}
        # 缺口变小说明模型在改进，不算同一个问题。
        return f"{self.gate}:{self.reason}:{progress}"

    def to_dict(self) -> Dict[str, Any]:
        """序列化为 JSON 友好的字典。"""
        return {
            "gate": self.gate,
            "layer": self.layer,
            "status": self.status,
            "reason": self.reason,
            "feedback": self.feedback,
            "fixable": self.fixable,
            "details": dict(self.details),
        }


@dataclass(frozen=True)
class EvalResult:
    """一次评估（一组门禁）的汇总结果。"""

    findings: List[GateFinding] = field(default_factory=list)
    round_index: int = 0
    level: str = "L0"

    @property
    def passed(self) -> bool:
        """没有阻断项即通过；全部 skipped 也视为本层未阻断。"""
        return not any(item.blocking for item in self.findings)

    @property
    def failures(self) -> List[GateFinding]:
        """返回所有阻断项。"""
        return [item for item in self.findings if item.blocking]

    @property
    def fixable(self) -> bool:
        """所有阻断项都可修正时，才值得再给模型一轮。"""
        failures = self.failures
        return bool(failures) and all(item.fixable for item in failures)

    @property
    def score(self) -> float:
        """非 skipped 门禁中通过的比例。"""
        counted = [item for item in self.findings if item.status != "skipped"]
        if not counted:
            return 1.0
        return round(sum(1 for item in counted if item.passed) / len(counted), 4)

    def signatures(self) -> List[str]:
        """阻断项签名列表，有序去重。"""
        seen: List[str] = []
        for item in self.failures:
            sig = item.signature()
            if sig not in seen:
                seen.append(sig)
        return seen

    def feedback(self) -> str:
        """把阻断项拼成下一轮反馈。"""
        lines = ["## 门禁未通过（本轮结论/补丁暂不采纳）", "请针对以下问题修正后再给出最终结论："]
        for index, item in enumerate(self.failures, start=1):
            text = item.feedback or item.reason
            lines.append(f"{index}. [{item.gate}] {text}")
        return "\n".join(lines)

    def to_dict(self) -> Dict[str, Any]:
        """序列化为 JSON 友好的字典。"""
        return {
            "schema_version": 1,
            "round_index": self.round_index,
            "level": self.level,
            "passed": self.passed,
            "fixable": self.fixable,
            "score": self.score,
            "findings": [item.to_dict() for item in self.findings],
        }


@dataclass
class EvaluationSubject:
    """门禁检查对象：某一轮的模型输出及其上下文。"""

    analysis_text: str
    round_index: int = 0
    next_action_kind: str = ""
    apply_ai_fixes: bool = False
    prompt: str = ""
    structured: Optional[Dict[str, Any]] = None
    code_context: Optional[Dict[str, Any]] = None
    code_roots: Sequence[str] = ()
    stack_symbols: Sequence[str] = ()
    problem_types: Sequence[str] = ()
    evidence_tiers: Mapping[str, int] = field(default_factory=dict)
    extra: Dict[str, Any] = field(default_factory=dict)

    @property
    def proposes_fix(self) -> bool:
        """模型是否声明要改码。"""
        if self.next_action_kind:
            return self.next_action_kind == "propose_fix"
        from core.evaluation.gates import fix_fences
        return bool(fix_fences(self.analysis_text))


class Gate(Protocol):
    """单项门禁协议。"""

    name: str
    layer: str

    def check(self, subject: EvaluationSubject) -> GateFinding:
        """检查一次输出并返回结果。"""
        ...


class Evaluator(Protocol):
    """评估器协议：规则门禁、LLM Judge 以及将来的编译/运行验证都实现它。"""

    level: str

    def evaluate(self, subject: EvaluationSubject) -> EvalResult:
        """评估一次输出。"""
        ...


class GateEvaluator:
    """按顺序执行一组门禁的 L0 评估器。"""

    level = "L0"

    def __init__(self, gates: Sequence[Gate]):
        """保存门禁列表。"""
        self.gates = list(gates)

    def evaluate(self, subject: EvaluationSubject) -> EvalResult:
        """逐项执行门禁；单项异常记为 skipped（不算通过、不阻断），不中断其它门禁。"""
        findings: List[GateFinding] = []
        for gate in self.gates:
            try:
                findings.append(gate.check(subject))
            except Exception as exc:  # noqa: BLE001 - 门禁异常不能打断分析循环
                findings.append(GateFinding(
                    gate=getattr(gate, "name", type(gate).__name__),
                    layer=getattr(gate, "layer", "response"),
                    status="skipped",
                    reason="gate_exception",
                    details={"error": str(exc)},
                ))
        return EvalResult(findings=findings, round_index=subject.round_index, level=self.level)


class SkippedEvaluator:
    """L1 编译 / L2 运行复现的占位实现：固定返回 skipped。"""

    def __init__(self, level: str, reason: str):
        """记录级别与跳过原因。"""
        if level not in VERIFICATION_LEVELS:
            raise ValueError(f"unknown verification level: {level}")
        self.level = level
        self.reason = reason

    def evaluate(self, subject: EvaluationSubject) -> EvalResult:
        """返回一条 skipped 结果。"""
        finding = GateFinding(
            gate=f"{self.level.lower()}_verification",
            layer="change",
            status="skipped",
            reason=self.reason,
        )
        return EvalResult(findings=[finding], round_index=subject.round_index, level=self.level)


def default_verification_evaluators() -> List[Evaluator]:
    """当前的 L1/L2 实现：都未接入，固定 skipped。"""
    return [
        SkippedEvaluator("L1", "compile_verification_not_configured"),
        SkippedEvaluator("L2", "runtime_verification_not_configured"),
    ]


def verification_summary(results: Sequence[EvalResult]) -> Dict[str, Any]:
    """汇总各级验证结果，写进报告。最高「已通过」级别只认 passed。"""
    levels: Dict[str, str] = {}
    for result in results:
        statuses = {item.status for item in result.findings}
        if "failed" in statuses or "error" in statuses:
            levels[result.level] = "failed"
        elif statuses == {"skipped"} or not statuses:
            levels[result.level] = "skipped"
        else:
            levels[result.level] = "passed"
    highest = ""
    for level in VERIFICATION_LEVELS:
        if levels.get(level) == "passed":
            highest = level
        else:
            break
    return {"levels": levels, "highest_passed_level": highest}
