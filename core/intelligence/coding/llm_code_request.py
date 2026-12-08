"""LLM code requests: parse, execute with cross-round result cache, and degrade.

Second-and-later rounds: the model asks for specific code (function body, class
declaration, references, ...). This module gives that request a first-class shape
and a per-run result cache so a symbol fetched in round 2 is reused (content
re-injected) when the model asks again in round 4 — without re-locating.

Design:
- ``LLMCodeRequest``: structured request (type/file/symbol/line/expected form).
- ``parse_code_requests``: parse the model's JSON into requests (schema aliases).
- ``CodeRequestResult``: found / not_found_local / degraded — never "disabled".
- ``CodeRequestExecutor``: resolve per profile backend with a result cache keyed
  by ``(symbol|file, profile, repo_fingerprint, file_stamp)``. A hit reuses the
  fetched content; a miss locates (path-join -> anchor-local -> [non-fast] full
  repo). Failures are NOT cached, so a later round may retry and succeed.
"""
from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional


STATUS_FOUND = "found"
STATUS_NOT_FOUND_LOCAL = "not_found_local"
STATUS_DEGRADED = "degraded"


@dataclass
class LLMCodeRequest:
    """One code request from the model."""

    type: str = "function"
    file: str = ""
    symbol: str = ""
    line: int = 0
    expected_return_form: str = ""
    reason: str = ""

    def key(self) -> str:
        return f"{self.type}|{self.symbol or self.file}|{self.line}"


@dataclass
class CodeRequestResult:
    """Result of resolving one request; ``status`` is never a permanent block."""

    request: LLMCodeRequest
    status: str = STATUS_DEGRADED
    file: str = ""
    line: int = 0
    content: str = ""
    reason: str = ""
    cached: bool = False

    def to_dict(self) -> Dict[str, Any]:
        return {
            "request": self.request.__dict__,
            "status": self.status,
            "success": self.status == STATUS_FOUND,
            "file": self.file,
            "line": self.line,
            "content": self.content,
            "reason": self.reason,
            "cached": self.cached,
        }


_TYPE_ALIASES = {
    "func": "function", "method": "function", "ref": "references",
    "refs": "references", "caller": "callers", "struct": "class",
    "type": "class", "class_declaration": "class", "member": "field",
}


def parse_code_requests(raw: Any) -> List[LLMCodeRequest]:
    """Parse the model's context_requests JSON into LLMCodeRequest objects."""
    items = raw if isinstance(raw, list) else []
    out: List[LLMCodeRequest] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        req_type = str(item.get("type") or "function").strip().lower()
        req_type = _TYPE_ALIASES.get(req_type, req_type)
        try:
            line = int(item.get("line_number") or item.get("line") or 0)
        except (TypeError, ValueError):
            line = 0
        out.append(LLMCodeRequest(
            type=req_type,
            file=str(item.get("file") or "").strip(),
            symbol=str(item.get("symbol") or "").strip(),
            line=line,
            expected_return_form=str(item.get("expected_return_form") or "").strip(),
            reason=str(item.get("reason") or "").strip(),
        ))
    return out