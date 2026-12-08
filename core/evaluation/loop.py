#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""评估闭环：门禁结果决定多轮循环是「采纳 / 续轮 / 停止」。

门禁不另起重试循环，只占用多轮 Agent 自己的轮次：

- 全部通过：采纳本轮结论。
- 可修正的失败：把失败原因作为下一轮反馈，续一轮。
- 同一问题连续两轮未改好、问题不可修正或已到轮次上限：停止，降级输出最后一轮，
  并写明哪几项门禁未通过。
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional

from core.evaluation.base import EvalResult, Evaluator, EvaluationSubject

ACCEPT = "accept"
REVISE = "revise"
STOP = "stop"


@dataclass(frozen=True)
class LoopVerdict:
    """一次门禁评估后对循环的决定。"""

    action: str
    reason: str
    result: EvalResult

    def to_dict(self) -> Dict[str, Any]:
        """序列化为 JSON 友好的字典。"""
        return {"action": self.action, "reason": self.reason, **self.result.to_dict()}


@dataclass
class EvaluationLoopController:
    """记录每轮门禁结果，并给出采纳、续轮或停止的决定。"""

    evaluator: Evaluator
    repeat_limit: int = 2
    history: List[LoopVerdict] = field(default_factory=list)
    _streak: Dict[str, int] = field(default_factory=dict)

    def evaluate(self, subject: EvaluationSubject, *, rounds_left: int) -> LoopVerdict:
        """评估本轮输出；``rounds_left`` 为本轮之后还剩的轮次。"""
        result = self.evaluator.evaluate(subject)
        if result.passed:
            self._streak.clear()
            verdict = LoopVerdict(ACCEPT, "gates_passed", result)
        else:
            current = set(result.signatures())
            self._streak = {sig: self._streak.get(sig, 0) + 1 for sig in current}
            if not result.fixable:
                verdict = LoopVerdict(STOP, "unfixable", result)
            elif any(count >= self.repeat_limit for count in self._streak.values()):
                verdict = LoopVerdict(STOP, "repeated_failure", result)
            elif rounds_left <= 0:
                verdict = LoopVerdict(STOP, "max_rounds", result)
            else:
                verdict = LoopVerdict(REVISE, "gates_failed", result)
        self.history.append(verdict)
        return verdict

    @property
    def last(self) -> Optional[LoopVerdict]:
        """最近一次评估。"""
        return self.history[-1] if self.history else None

    def summary(self, *, final: bool = False) -> Dict[str, Any]:
        """给报告和下游阶段用的汇总；``final`` 时未解决的续轮按失败处理。"""
        last = self.last
        if last is None:
            return {"schema_version": 1, "evaluated": False, "status": "skipped", "rounds": []}
        if last.action == ACCEPT:
            checked = any(item.passed for item in last.result.findings)
            status = "passed" if checked else "skipped"
        elif last.action == STOP:
            status = "failed"
        else:
            status = "failed" if final else "pending"
        failed = [item.to_dict() for item in last.result.failures]
        return {
            "schema_version": 1,
            "evaluated": True,
            "status": status,
            "stop_reason": last.reason if last.action == STOP else ("unresolved" if status == "failed" else ""),
            "level": last.result.level,
            "score": last.result.score,
            "failed_gates": failed,
            # 只有改动类（C 层）失败才阻止写入；报告类与证据类失败只在报告里标注。
            "blocks_apply": status == "failed" and any(item["layer"] == "change" for item in failed),
            "rounds": [item.to_dict() for item in self.history],
        }
