"""Six metrics that decide whether multi-round analysis pays off.

All metrics are computed from a finished session plus optional ground truth, so
single-round and multi-round runs stay comparable.  ``expected`` carries the
labelled root cause and the functions that must change.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Mapping, Optional


def _stats(session: Mapping[str, Any]) -> Dict[str, Any]:
    value = session.get("stats") if isinstance(session.get("stats"), Mapping) else {}
    return dict(value or {})


def root_cause_accuracy(*, final_report: Mapping[str, Any], expected: Mapping[str, Any]) -> Optional[float]:
    """1.0 when the reported main root cause matches the label, else 0.0."""
    expected_value = str(expected.get("root_cause") or expected.get("main_root_cause") or "").strip()
    if not expected_value:
        return None
    actual = str(final_report.get("root_cause") or final_report.get("main_root_cause") or "").strip()
    if not actual:
        return 0.0
    return 1.0 if expected_value in actual or actual in expected_value else 0.0


def evidence_coverage(*, final_report: Mapping[str, Any], expected: Mapping[str, Any]) -> Optional[float]:
    """Share of the evidence items the label requires that the report cites."""
    required = [str(item) for item in (expected.get("required_evidence") or []) if str(item).strip()]
    if not required:
        return None
    text = str(final_report.get("evidence") or final_report.get("citations") or final_report)
    hit = sum(1 for item in required if item in text)
    return round(hit / len(required), 4)


def tool_call_efficiency(*, session: Mapping[str, Any], expected: Mapping[str, Any]) -> Optional[float]:
    """Useful resolutions per tool call; lower bound is the labelled budget."""
    stats = _stats(session)
    resolved = int(stats.get("resolved_requests") or 0)
    calls = resolved + int(stats.get("invalid_requests") or 0)
    if calls <= 0:
        return None
    efficiency = round(resolved / calls, 4)
    budget = expected.get("tool_call_budget")
    return efficiency if budget is None else round(min(efficiency, float(budget)), 4)


def average_latency_ms(*, sessions: Iterable[Mapping[str, Any]]) -> Optional[float]:
    """Mean wall-clock cost per analysed crash."""
    values = [int(_stats(item).get("elapsed_ms") or 0) for item in sessions]
    values = [value for value in values if value > 0]
    return round(sum(values) / len(values), 3) if values else None


def token_cost(*, session: Mapping[str, Any]) -> Optional[int]:
    """Total tokens spent; None when the provider did not report usage."""
    total = int(_stats(session).get("total_tokens") or 0)
    if total:
        return total
    prompt = int(_stats(session).get("prompt_tokens") or 0)
    completion = int(_stats(session).get("completion_tokens") or 0)
    return prompt + completion or None


def resolution_rate(*, sessions: Iterable[Mapping[str, Any]]) -> Optional[float]:
    """Share of runs that ended without a blocking failure."""
    items = list(sessions)
    if not items:
        return None
    ok = sum(1 for item in items if str(item.get("status") or "") == "finished")
    return round(ok / len(items), 4)


def subagent_metrics(*, session: Mapping[str, Any]) -> Dict[str, Any]:
    """子 Agent 用量：调用次数、报告数与 Token 占比（无子 Agent 时为 None）。"""
    stats = _stats(session)
    reports = int(stats.get("subagent_reports") or 0)
    calls = int(stats.get("subagent_calls") or 0)
    total_tokens = token_cost(session=session)
    subagent_tokens = int(stats.get("subagent_tokens") or 0)
    return {
        "reports": reports or None,
        "calls": calls or None,
        "token_share": (round(subagent_tokens / total_tokens, 4)
                        if subagent_tokens and total_tokens else None),
        "stop_reason": stats.get("subagent_stop_reason") or None,
    }


def knowledge_metrics(*, session: Mapping[str, Any]) -> Dict[str, Any]:
    """知识口径：与闭源 ``bd-sa-knowledge metrics`` 的采纳率对齐。

    闭源按 ``report_hits ⋈ memories`` 算 ``adopted/hits``；开源侧同一口径由会话
    统计里的 ``knowledge_hits`` / ``knowledge_adopted`` 提供，挖掘产出用
    ``knowledge_candidates``（候选池条数）。
    """
    stats = _stats(session)
    hits = int(stats.get("knowledge_hits") or 0)
    adopted = int(stats.get("knowledge_adopted") or 0)
    return {
        "hits": hits or None,
        "adopted": adopted or None,
        "adoption_rate": round(adopted / hits, 4) if hits else None,
        "candidates": int(stats.get("knowledge_candidates") or 0) or None,
    }


def collect(
    *,
    session: Mapping[str, Any],
    expected: Optional[Mapping[str, Any]] = None,
    sessions: Optional[Iterable[Mapping[str, Any]]] = None,
) -> Dict[str, Any]:
    """Return the six metrics with None where data is missing."""
    expected = expected or {}
    final_report = session.get("final_report") if isinstance(session.get("final_report"), Mapping) else {}
    group = list(sessions) if sessions is not None else [session]
    return {
        "schema_version": 2,
        "root_cause_accuracy": root_cause_accuracy(final_report=final_report, expected=expected),
        "evidence_coverage": evidence_coverage(final_report=final_report, expected=expected),
        "tool_call_efficiency": tool_call_efficiency(session=session, expected=expected),
        "average_latency_ms": average_latency_ms(sessions=group),
        "token_cost": token_cost(session=session),
        "resolution_rate": resolution_rate(sessions=group),
        # 旁路统计：多 Agent 用量与知识采纳口径，不参与门禁。
        "subagents": subagent_metrics(session=session),
        "knowledge": knowledge_metrics(session=session),
    }