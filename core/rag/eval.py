#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""检索质量评测：命中率、MRR、被过滤原因分布。

输入是离线样例集（JSON），每条包含 ``query``（崩溃签名/模式）与 ``expected``
（期望命中的 pattern_id / 规则 ID 列表），``retriever`` 返回融合后的
``selected_hits``。不依赖向量库即可对融合与 rerank 做回归。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Callable, Dict, List, Sequence

Hit = Dict[str, Any]
Retriever = Callable[[str], Sequence[Hit]]


def hit_ids(hits: Sequence[Hit]) -> List[str]:
    """命中项的稳定标识。"""
    out: List[str] = []
    for hit in hits:
        value = hit.get("pattern_id") or hit.get("rule_id") or hit.get("strategy_id") or hit.get("path") or ""
        if value:
            out.append(str(value))
    return out


def score_case(query: str, expected: Sequence[str], hits: Sequence[Hit], *, k: int = 5) -> Dict[str, Any]:
    """单条样例：Recall@k、Hit@k、MRR@k。"""
    ids = hit_ids(hits)[:k]
    wanted = {str(x) for x in expected}
    found = [rank for rank, value in enumerate(ids, start=1) if value in wanted]
    recall = len(set(ids) & wanted) / len(wanted) if wanted else 0.0
    return {"query": query, "hit": bool(found), "recall": recall,
            "reciprocal_rank": 1.0 / found[0] if found else 0.0, "returned": ids}


def evaluate(retriever: Retriever, cases: Sequence[Dict[str, Any]], *, k: int = 5) -> Dict[str, Any]:
    """跑完整样例集，返回总体指标与逐条结果。"""
    rows = [score_case(str(case.get("query") or ""), list(case.get("expected") or []),
                       retriever(str(case.get("query") or "")), k=k) for case in cases]
    count = len(rows) or 1
    return {
        "schema_version": 1,
        "count": len(rows),
        "k": k,
        "hit_rate": round(sum(row["hit"] for row in rows) / count, 4),
        "mrr": round(sum(row["reciprocal_rank"] for row in rows) / count, 4),
        "mean_recall": round(sum(row["recall"] for row in rows) / count, 4),
        "cases": rows,
    }


def evaluate_file(retriever: Retriever, path: Path, *, k: int = 5) -> Dict[str, Any]:
    """从 JSON 文件读样例集再评测。"""
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    cases = payload.get("cases") if isinstance(payload, dict) else payload
    return evaluate(retriever, list(cases or []), k=k)