"""Provider interface for curated knowledge, e.g. the closed-source packs.

Providers are read-only: the engine never writes back.  ``origin`` decides
precedence, so a curated answer always overrides a derived inference.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Protocol

ORIGIN_DERIVED = "derived"
ORIGIN_CURATED = "curated"

FACT = "fact"
INFERENCE = "inference"
UNVERIFIED = "unverified"


class KnowledgeProvider(Protocol):
    """Read-only knowledge source plugged into the engine."""

    def capabilities(self) -> Dict[str, Any]:
        ...

    def query(self, subject: str, **options: Any) -> List[Dict[str, Any]]:
        ...


class InMemoryKnowledgeProvider:
    """Simple provider useful for tests and small curated sets."""

    def __init__(self, rows: Optional[Iterable[Dict[str, Any]]] = None, *, origin: str = ORIGIN_CURATED) -> None:
        self.rows = [dict(row) for row in (rows or [])]
        self.origin = origin

    def capabilities(self) -> Dict[str, Any]:
        return {"available": bool(self.rows), "origin": self.origin, "provider": "memory"}

    def query(self, subject: str, **options: Any) -> List[Dict[str, Any]]:
        found = []
        for row in self.rows:
            if not subject or subject in str(row.get("subject") or "") or subject in str(row.get("name") or ""):
                item = dict(row)
                item.setdefault("origin", self.origin)
                found.append(item)
        return found