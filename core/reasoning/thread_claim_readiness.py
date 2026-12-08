"""Gate that forces evidence when a conclusion claims cross-thread behaviour.

A model often asserts a data race or a cross-thread release without listing the
read thread, the write thread and the lock coverage on both sides.  This gate
reports the missing evidence and the context request that would supply it, so
the loop can fetch it instead of accepting the claim.
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Mapping, Optional

#: Conclusion phrases that require thread and lock evidence.
_CLAIM_PATTERNS = (
    re.compile(r"数据竞态|data\s?race", re.IGNORECASE),
    re.compile(r"跨线程|多线程同时|并发访问", re.IGNORECASE),
    re.compile(r"释放后仍被访问|use[- ]after[- ]free|\bUAF\b", re.IGNORECASE),
)
_EVIDENCE_FIELDS = ("thread_affinity", "lock_coverage")


def _analysis_text(analysis: Any) -> str:
    if isinstance(analysis, str):
        return analysis
    if isinstance(analysis, Mapping):
        return json.dumps(analysis, ensure_ascii=False, default=str)
    return ""


def _resolved_types(resolved_context: Any) -> set:
    types = set()
    for item in resolved_context or []:
        if not isinstance(item, Mapping) or not item.get("success"):
            continue
        request = item.get("request") if isinstance(item.get("request"), Mapping) else {}
        status = str(item.get("status") or "")
        if status and status != "success":
            continue
        types.add(str(request.get("type") or item.get("context_type") or "").lower())
    return types


def evaluate_thread_claim_readiness(
    *,
    analysis: Any,
    resolved_context: Optional[List[Dict[str, Any]]] = None,
) -> Dict[str, Any]:
    """Return whether a cross-thread claim carries the required evidence."""
    text = _analysis_text(analysis)
    claims = [pattern.pattern for pattern in _CLAIM_PATTERNS if pattern.search(text)]
    available = _resolved_types(resolved_context)
    missing = [field for field in _EVIDENCE_FIELDS if field not in available]
    ready = not claims or not missing
    requests: List[Dict[str, Any]] = []
    for field in missing:
        if not claims:
            continue
        requests.append({
            "type": field,
            "symbol": "crash_function",
            "expected_return_form": f"{field}_evidence",
            "reason": "结论涉及跨线程访问，需要线程归属与锁覆盖证据",
            "priority": "critical",
        })
    return {
        "schema_version": 1,
        "gate": "thread_claim_readiness",
        "ready": ready,
        "claims": claims,
        "available_evidence": sorted(available),
        "missing_evidence": missing if claims else [],
        "required_requests": requests,
        "note": "unverified 证据只能作为待验证线索，不能单独支撑竞态结论",
    }