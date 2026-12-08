#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""推理轨迹：把每一轮整理成 thought / action / observation / evaluation。"""

from __future__ import annotations

from typing import Any, Dict, List, Sequence


def build_reasoning_trace(rounds: Sequence[Dict[str, Any]], evaluation: Dict[str, Any]) -> List[Dict[str, Any]]:
    """从轮次记录与门禁记录生成轨迹，不含源码与分析全文。"""
    verdicts = {item.get("round_index"): item for item in evaluation.get("rounds") or []}
    trace: List[Dict[str, Any]] = []
    for item in rounds:
        index = item.get("round", item.get("round_index"))
        resolved = [x for x in item.get("resolved_context") or [] if isinstance(x, dict)]
        verdict = verdicts.get(index)
        trace.append({
            "round": index,
            "thought": [h.get("statement") for h in item.get("hypotheses") or [] if isinstance(h, dict)],
            "action": {
                "next_action": dict(item.get("next_action") or {}),
                "requests": [
                    {"type": r.get("type"), "target": r.get("symbol") or r.get("file")}
                    for r in item.get("context_requests") or [] if isinstance(r, dict)
                ],
            },
            "observation": {"resolved": len(resolved), "success": sum(bool(x.get("success")) for x in resolved)},
            "evaluation": {"action": verdict["action"], "reason": verdict["reason"]} if verdict else None,
        })
    return trace
