"""CodeRequestExecutor: resolve LLM code requests with a cross-round cache."""
from __future__ import annotations

import threading
import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.intelligence.coding.llm_code_request import (
    CodeRequestResult,
    LLMCodeRequest,
    STATUS_DEGRADED,
    STATUS_FOUND,
    STATUS_NOT_FOUND_LOCAL,
)


def _read_window(file_path: str, line_number: int, *, radius: int = 40) -> str:
    """Read a bounded line window around ``line_number`` (no parsing)."""
    try:
        lines = Path(file_path).read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return ""
    if not lines:
        return ""
    center = max(1, line_number)
    start = max(0, center - 1 - radius)
    end = min(len(lines), center + radius)
    return "\n".join(lines[start:end])


class CodeRequestExecutor:
    """Resolve code requests per profile, caching successful results per run.

    Cache key = ``(request.key, profile, repo_fingerprint, file_stamp)`` so a
    branch/commit switch or file change misses (re-fetch), while an identical
    re-request in a later round hits and re-injects the fetched content.
    Only ``found`` results are cached; failures are retried on the next round.
    """

    def __init__(self, code_intelligence: Any, *, max_entries: int = 512) -> None:
        self.ci = code_intelligence
        self.max_entries = max(1, int(max_entries))
        self._cache: Dict[str, CodeRequestResult] = {}
        self._lock = threading.Lock()
        self._rg_lines = None
        self._cache_stamps: Dict[str, str] = {}
        from core.intelligence.scope.source_candidates import SourceCandidates
        self._source_candidates = SourceCandidates(self.ci.code_roots)

    def _profile(self) -> str:
        return str(getattr(getattr(self.ci, "config", None), "symbol_backend", "ctags"))

    def _repo_key(self) -> str:
        try:
            from core.services.repo_fingerprint import repo_fingerprint

            return repo_fingerprint(self.ci.code_roots) or "no-git"
        except Exception:  # noqa: BLE001
            return "no-git"

    @staticmethod
    def _stamp(file_path: str) -> str:
        try:
            st = Path(file_path).stat()
            return f"{st.st_size}:{st.st_mtime_ns}"
        except OSError:
            return ""

    def _cache_key(self, req: LLMCodeRequest) -> str:
        stamp = self._stamp(req.file) if req.file else ""
        return f"{req.key()}|{req.file}|{self._profile()}|{self._repo_key()}|{stamp}"

    def _rg(self):
        if self._rg_lines is None:
            from core.services.code_locator import LocatorConfig, LocatorContext

            self._rg_lines = LocatorContext(LocatorConfig()).rg_grep_lines
        return self._rg_lines

    def execute(self, req: LLMCodeRequest) -> CodeRequestResult:
        """Return a cached hit or resolve fresh (found results are cached)."""
        key = self._cache_key(req)
        with self._lock:
            hit = self._cache.get(key)
        if hit is not None and self._cache_stamps.get(key) == self._stamp(hit.file):
            return CodeRequestResult(
                request=req, status=STATUS_FOUND, file=hit.file, line=hit.line,
                content=hit.content, reason="cache_hit", cached=True,
            )
        result = self._resolve(req)
        if result.status == STATUS_FOUND:
            with self._lock:
                if len(self._cache) >= self.max_entries:
                    self._cache.clear()
                    self._cache_stamps.clear()
                self._cache[key] = result
                self._cache_stamps[key] = self._stamp(result.file)
        return result

    def _resolve(self, req: LLMCodeRequest) -> CodeRequestResult:
        from core.intelligence.scope.anchor_local_search import anchor_local_search
        from core.intelligence.scope.source_paths import local_source_path

        roots = list(self.ci.code_roots)
        target = local_source_path(req.file, roots) if req.file else None
        if req.type == "field":
            return CodeRequestResult(req, STATUS_DEGRADED, reason="field ownership requires class context")
        if req.type not in {"function", "class", "references", "callers", "file", "read_file"}:
            return CodeRequestResult(req, STATUS_DEGRADED, reason="unsupported request type")
        if not req.symbol:
            if target and req.type in {"file", "read_file"} and req.line > 0:
                content = _read_window(target, req.line)
                return CodeRequestResult(req, STATUS_FOUND if content else STATUS_NOT_FOUND_LOCAL,
                                         target, req.line, content, reason="explicit_file_window")
            return CodeRequestResult(req, STATUS_DEGRADED, reason="symbol required for definition lookup")

        anchors = ([target] if target else []) + list(getattr(self.ci, "_crash_anchor_files", []) or [])
        # Rebase build paths even when the facade was constructed outside runtime.
        anchors = [p for a in anchors if (p := local_source_path(a, roots))]
        if anchors or req.type == "class" or "::" in req.symbol:
            anchors = self._source_candidates.related(req.symbol, anchors)
        diagnostics: Dict[str, Any] = {}
        hits = anchor_local_search(req.symbol, anchors=anchors, code_roots=roots,
                                   rg_lines_fn=self._rg(), max_depth=4,
                                   max_hits=20 if req.type in {"references", "callers"} else 5,
                                   diagnostics=diagnostics, request_type=req.type)
        if target and req.type in {"function", "class"}:
            hits = [hit for hit in hits if hit["file"] == target]
        if not hits and req.type == "function" and "::" in req.symbol:
            # A model can infer the wrong owner from a header filename. Supply
            # nearby definitions of the same method as explicitly unverified
            # alternatives, never silently substitute a different class.
            short = req.symbol.rsplit("::", 1)[-1]
            alternatives = anchor_local_search(short, anchors=anchors, code_roots=roots,
                                                rg_lines_fn=self._rg(), max_depth=0,
                                                request_type="function")
            bodies = []
            for hit in alternatives:
                body = _read_definition(hit['file'], hit['line'], short, 'function')
                if body:
                    bodies.append(f"{hit['file']}:{hit['line']}\n{body}")
            if bodies:
                return CodeRequestResult(req, STATUS_DEGRADED, content="\n\n".join(bodies),
                                         reason="requested_owner_not_found; alternative_method_definitions")
        if not hits and self._profile() != "rg":
            mode = "find_references" if req.type in {"references", "callers"} else "find_symbol"
            out = self.ci.search_code(req.symbol, mode=mode)
            hits = out.get("definitions") or out.get("matches") or []
        if req.type in {"references", "callers"} and hits:
            content = "\n".join(f"{h['file']}:{h['line']}: {h.get('line_text', '')}" for h in hits)
            # Text references are candidates, never a complete semantic caller graph.
            return CodeRequestResult(req, STATUS_DEGRADED, hits[0]["file"], hits[0]["line"],
                                     content, reason="local_text_candidates; completeness_unverified")
        valid = []
        for hit in hits:
            file, line = str(hit.get("file") or ""), int(hit.get("line") or 0)
            if not local_source_path(file, roots):
                continue
            body = _read_definition(file, line, req.symbol, req.type)
            if body:
                valid.append((file, line, body))
        if len(valid) == 1:
            file, line, body = valid[0]
            return CodeRequestResult(req, STATUS_FOUND, file, line, body, reason="complete_definition")
        if len(valid) > 1:
            # Overloads must be disambiguated, not selected by rg traversal order.
            if req.line > 0 and target:
                exact = [item for item in valid if item[1] == req.line]
                if len(exact) == 1:
                    file, line, body = exact[0]
                    return CodeRequestResult(req, STATUS_FOUND, file, line, body, reason="complete_definition")
            candidates = "\n\n".join(f"{file}:{line}\n{body}" for file, line, body in valid)
            return CodeRequestResult(req, STATUS_DEGRADED, content=candidates,
                                     reason="ambiguous_definitions; provide file and line")
        if req.type == "class":
            # The model may use a header basename as a class name. Return the
            # actual declarations as candidates, without claiming that type exists.
            header_name = req.symbol.rsplit("::", 1)[-1]
            for file in anchors:
                path = Path(file)
                if path.stem != header_name or path.suffix not in {".h", ".hpp", ".hxx"}:
                    continue
                try:
                    if path.stat().st_size <= 65536:
                        content = path.read_text(encoding="utf-8", errors="ignore")
                        return CodeRequestResult(req, STATUS_DEGRADED, file, 1, content,
                                                 reason="named_type_unverified; matching_header_declarations")
                except OSError:
                    pass
        status = diagnostics.get("status", "not_found_in_scope")
        return CodeRequestResult(req, STATUS_DEGRADED if hits or status in {
            "budget_exhausted", "unavailable_or_timeout"} else STATUS_NOT_FOUND_LOCAL,
            reason="definition_incomplete_or_unverified" if hits else str(status))


def _read_definition(file: str, line: int, symbol: str, kind: str) -> str:
    """Return a whole brace-delimited definition or no content; never truncate it.

    This bounded lexical extractor skips comments and quoted/raw strings. It is
    intentionally conservative for macros and non brace-delimited languages.
    """
    from core.intelligence.scope.anchor_local_search import is_definition_candidate
    path = Path(file)
    try:
        if path.stat().st_size > 1024 * 1024:
            return ""
        lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return ""
    if not 1 <= line <= len(lines):
        return ""
    if kind == "function" and not is_definition_candidate(symbol, file, line):
        return ""
    text = "\n".join(lines[line - 1:line + 599])
    if len(text) > 65536:
        text = text[:65536]
    # Keep offsets stable while masking comments, ordinary and C++ raw strings.
    pattern = re.compile(r'R"(?P<delim>[^ ()\\\t\r\n]{0,16})\(.*?\)(?P=delim)"|'
                         r'//[^\n]*|/\*.*?\*/|"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'', re.S)
    masked = pattern.sub(lambda m: " " * len(m.group()), text)
    opening = masked.find("{")
    if opening < 0 or ";" in masked[:opening]:
        return ""
    depth = 0
    for index in range(opening, len(masked)):
        if masked[index] == "{":
            depth += 1
        elif masked[index] == "}":
            depth -= 1
            if depth == 0:
                end = index + 1
                if end < len(text) and text[end] == ";":
                    end += 1
                return text[:end]
    return ""
