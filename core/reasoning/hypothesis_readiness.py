"""Gate that keeps multi-hypothesis verification honest.

A conclusion is accepted only when the competing hypotheses were either refuted
with evidence or explicitly marked unverifiable.  Evidence that was merely
retrieved does not count as support: the model must cite it.
"""
from __future__ import annotations

import json
from typing import Any, Dict, List, Mapping, Optional

SUPPORTED = "supported"
REFUTED = "refuted"
UNVERIFIABLE = "unverifiable"
OPEN_STATES = {"open", "testing"}


def _hypotheses(state: Any) -> List[Dict[str, Any]]:
    value = state if isinstance(state, Mapping) else {}
    rows = value.get("hypotheses") if isinstance(value.get("hypotheses"), list) else []
    return [dict(item) for item in rows if isinstance(item, Mapping)]


def _cites_evidence(hypothesis: Mapping[str, Any]) -> bool:
    return bool(hypothesis.get("supporting_evidence")) or bool(hypothesis.get("evidence_cited"))


def evaluate_hypothesis_readiness(
    *,
    analysis: Any,
    investigation_state: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Report whether competing hypotheses were resolved before accepting."""
    hypotheses = _hypotheses(investigation_state)
    if not hypotheses:
        return {
            "schema_version": 1,
            "gate": "hypothesis_readiness",
            "ready": True,
            "reason": "no structured hypotheses registered",
            "unresolved": [],
        }
    unresolved: List[Dict[str, Any]] = []
    for item in hypotheses:
        status = str(item.get("status") or "open").lower()
        if status == SUPPORTED and not _cites_evidence(item):
            unresolved.append({
                "id": item.get("id"),
                "issue": "supported_without_cited_evidence",
                "how_to_fix": "请引用支持该假设的具体证据（文件:行或观测），否则改回 open",
            })
        elif status in OPEN_STATES:
            unresolved.append({
                "id": item.get("id"),
                "issue": "still_open",
                "how_to_fix": "请给出反证并标 refuted，或说明缺什么证据并标 unverifiable",
            })
    ready = not unresolved
    return {
        "schema_version": 1,
        "gate": "hypothesis_readiness",
        "ready": ready,
        "focus_hypothesis_id": (investigation_state or {}).get("focus_hypothesis_id", ""),
        "counts": {
            state: sum(1 for item in hypotheses if str(item.get("status") or "open").lower() == state)
            for state in ("open", "testing", SUPPORTED, REFUTED, UNVERIFIABLE)
        },
        "unresolved": unresolved,
        "report_table": [
            {
                "id": item.get("id"),
                "statement": item.get("statement"),
                "status": item.get("status"),
                "confidence": item.get("confidence"),
                "refutation": item.get("refutation"),
            }
            for item in hypotheses
        ],
    }