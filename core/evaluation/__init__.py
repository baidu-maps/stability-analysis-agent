#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Evaluation：门禁、评判、打分与验证。

- ``base``：统一的 Evaluator / GateFinding / EvalResult 与 L0/L1/L2 验证分级。
- ``gates``：三层规则门禁（回复结构、证据与方案、改动记录）。
- ``loop``：门禁结果驱动多轮循环（采纳 / 续轮 / 停止）。
"""

from core.evaluation.base import (
    EVAL_STATUSES,
    GATE_LAYERS,
    VERIFICATION_LEVELS,
    EvalResult,
    EvaluationSubject,
    Evaluator,
    Gate,
    GateEvaluator,
    GateFinding,
    SkippedEvaluator,
    default_verification_evaluators,
    verification_summary,
)
from core.evaluation.loop import ACCEPT, REVISE, STOP, EvaluationLoopController, LoopVerdict

__all__ = [
    "EVAL_STATUSES",
    "GATE_LAYERS",
    "VERIFICATION_LEVELS",
    "EvalResult",
    "EvaluationSubject",
    "Evaluator",
    "Gate",
    "GateEvaluator",
    "GateFinding",
    "SkippedEvaluator",
    "default_verification_evaluators",
    "verification_summary",
    "ACCEPT",
    "REVISE",
    "STOP",
    "EvaluationLoopController",
    "LoopVerdict",
]
