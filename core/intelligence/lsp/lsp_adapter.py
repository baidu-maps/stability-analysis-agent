"""Reserved LSP surface: capability probing plus a safe not-configured adapter.

A concrete transport (clangd / jdtls / sourcekit) can be plugged in later by
subclassing ``LspAdapter``; callers must check ``capabilities()`` first so a
missing language server degrades instead of producing guessed symbols.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Iterable, List, Optional


@dataclass(frozen=True)
class LspServerSpec:
    """How to start one language server."""

    language: str
    command: List[str] = field(default_factory=list)
    root_markers: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return {"language": self.language, "command": list(self.command), "root_markers": list(self.root_markers)}


class LspAdapter:
    """Interface every LSP-backed analysis must implement."""

    def capabilities(self) -> Dict[str, Any]:
        raise NotImplementedError

    def definition(self, symbol: str, **options: Any) -> Dict[str, Any]:
        raise NotImplementedError

    def references(self, symbol: str, **options: Any) -> Dict[str, Any]:
        raise NotImplementedError

    def symbols(self, **options: Any) -> Dict[str, Any]:
        raise NotImplementedError

    def type_info(self, symbol: str, **options: Any) -> Dict[str, Any]:
        raise NotImplementedError


class LspNotConfiguredAdapter(LspAdapter):
    """Default adapter used until a language server transport is wired in."""

    def __init__(self, code_roots: Iterable[str], *, servers: Optional[Iterable[LspServerSpec]] = None) -> None:
        self.code_roots = list(code_roots or [])
        self.servers = list(servers or [])

    def capabilities(self) -> Dict[str, Any]:
        """Report the reserved interface as unavailable with an explicit reason."""
        return {
            "available": False,
            "provider": "lsp",
            "configured_servers": [server.to_dict() for server in self.servers],
            "reason": "LSP transport is not configured",
        }

    def definition(self, symbol: str, **options: Any) -> Dict[str, Any]:
        return {"available": False, "symbol": symbol, **self.capabilities()}

    def references(self, symbol: str, **options: Any) -> Dict[str, Any]:
        return {"available": False, "symbol": symbol, **self.capabilities()}

    def symbols(self, **options: Any) -> Dict[str, Any]:
        return {"available": False, **self.capabilities()}

    def type_info(self, symbol: str, **options: Any) -> Dict[str, Any]:
        return {"available": False, "symbol": symbol, **self.capabilities()}