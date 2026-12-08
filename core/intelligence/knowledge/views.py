"""Per-agent read-only views over the shared knowledge engine.

Agents differ in what they may see: a review agent must not read uncurated
conclusions, and only the coding agent needs write intent.  Views never mutate
the engine and enforce a per-call result quota.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional

ROLE_CRASH = "crash"
ROLE_REVIEW = "review"
ROLE_CODING = "coding"
ROLE_PERFORMANCE = "performance"
ROLE_CONCURRENCY = "concurrency"

#: Curated rows are visible to every role; the flag keeps the policy explicit.
_ALLOWED_ROLES = frozenset({ROLE_CRASH, ROLE_REVIEW, ROLE_CODING, ROLE_PERFORMANCE, ROLE_CONCURRENCY})
_WRITE_ROLES = frozenset({ROLE_CODING})
_DEFAULT_QUOTA = 50


class AgentKnowledgeView:
    """Read-only projection of the engine for one agent role."""

    def __init__(self, engine: Any, role: str, *, quota: int = _DEFAULT_QUOTA) -> None:
        if role not in _ALLOWED_ROLES:
            raise ValueError(f"unknown agent role: {role}")
        self.engine = engine
        self.role = role
        self.quota = max(1, int(quota))

    def capabilities(self) -> Dict[str, Any]:
        """Report what this role is allowed to do."""
        base = self.engine.capabilities() if hasattr(self.engine, "capabilities") else {}
        return {
            "role": self.role,
            "read_only": self.role not in _WRITE_ROLES,
            "can_ingest": self.role in _WRITE_ROLES,
            "quota": self.quota,
            "engine": base,
        }

    def query(self, subject: str, **options: Any) -> Dict[str, Any]:
        """Return the engine answer trimmed to this role's quota."""
        result = self.engine.query(subject, **options)
        derived = dict(result.get("derived") or {})
        derived["nodes"] = list((derived.get("nodes") or []))[: self.quota]
        derived["edges"] = list((derived.get("edges") or []))[: self.quota]
        derived["facts"] = list((derived.get("facts") or []))[: self.quota]
        return {
            "role": self.role,
            "read_only": self.role not in _WRITE_ROLES,
            "subject": subject,
            "schema_version": result.get("schema_version"),
            "query_contract": result.get("query_contract"),
            "revision": result.get("revision"),
            "stale": result.get("stale"),
            "curated": list(result.get("curated") or [])[: self.quota],
            "derived": derived,
            "conflicts": result.get("conflicts") or [],
            "precedence": result.get("precedence"),
            "truncated": self._truncated(result),
        }

    def _truncated(self, result: Dict[str, Any]) -> bool:
        derived = result.get("derived") or {}
        for key in ("nodes", "edges", "facts"):
            if len(derived.get(key) or []) > self.quota:
                return True
        return len(result.get("curated") or []) > self.quota


def view_for(engine: Any, role: str, *, quota: int = _DEFAULT_QUOTA) -> AgentKnowledgeView:
    """Build a read-only view for one agent role."""
    return AgentKnowledgeView(engine, role, quota=quota)