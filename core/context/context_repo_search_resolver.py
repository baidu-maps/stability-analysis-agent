"""Context-loop resolvers backed by RepoSearchService (grep / read_file)."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Set

from core.context.repo_search import RepoSearchService, normalize_code_roots, render_repo_search_context

_HEADER_SUFFIXES = {".h", ".hh", ".hpp", ".hxx", ".h++", ".inl"}
_CLASS_REQUEST_HINT = re.compile(
    r"(类\s*声明|类完整声明|class\s+declaration|member\s+declaration|成员声明|"
    r"已有\s*(mutex|锁)|mutex\s*成员|类声明块)",
    re.IGNORECASE,
)
_PASCAL_NAME = re.compile(r"\b([A-Z][A-Za-z0-9_]{2,})\b")
_SKIP_CLASS_TOKENS = {
    "NULL",
    "TRUE",
    "FALSE",
    "TODO",
    "FIXME",
    "JSON",
    "HTTP",
    "SDK",
    "API",
    "CPU",
    "GPU",
    "OSX",
    "IOS",
    "AND",
    "THE",
    "FOR",
    "NOT",
}


class GrepContextResolver:
    request_type = "grep"

    def __init__(
        self,
        *,
        code_roots: List[str],
        trace: Any = None,
    ):
        self.code_roots = normalize_code_roots(code_roots)
        self.trace = trace

    def resolve(self, request: Dict[str, Any]) -> Dict[str, Any]:
        pattern = str(request.get("symbol") or "").strip()
        if not pattern:
            return {
                "request": dict(request),
                "success": False,
                "error": "grep requires symbol (search pattern)",
            }
        if not self.code_roots:
            return {
                "request": dict(request),
                "success": False,
                "lookup_exhausted": True,
                "error": "code_roots unavailable for repo search",
            }
        service = RepoSearchService(code_roots=self.code_roots, trace=self.trace)
        path_glob = str(request.get("file") or "").strip()
        payload: Dict[str, Any] = {
            "mode": "grep",
            "code_roots": self.code_roots,
            "query": pattern,
        }
        if path_glob:
            payload["path_glob"] = path_glob
        out = service.execute(payload)
        matches = out.get("matches") or []
        if not matches:
            return {
                "request": dict(request),
                "success": False,
                "lookup_exhausted": True,
                "error": str(out.get("error") or "grep returned no matches"),
                "matches": [],
            }
        snippet_text = render_repo_search_context(out)
        snippet = [line for line in snippet_text.splitlines() if line.strip()]
        return {
            "request": dict(request),
            "success": True,
            "context_type": "grep",
            "matches": out.get("matches") or [],
            "snippet": snippet,
            "repo_search": out,
        }


class ReadFileContextResolver:
    request_type = "read_file"

    def __init__(
        self,
        *,
        code_roots: List[str],
        trace: Any = None,
    ):
        self.code_roots = normalize_code_roots(code_roots)
        self.trace = trace
        from core.intelligence.scope.source_candidates import SourceCandidates
        self._source_candidates = SourceCandidates(self.code_roots)

    @staticmethod
    def _parse_line_number(raw: Any, *, default: int = 1) -> int:
        try:
            value = int(raw)
        except (TypeError, ValueError):
            return default
        return value if value > 0 else default

    @classmethod
    def _wants_class_declaration(cls, request: Dict[str, Any], file_path: str) -> bool:
        reason = str(request.get("reason") or "")
        expected = str(request.get("expected_return_form") or "").strip()
        if expected in {"class_declaration", "member_declaration"}:
            return True
        if _CLASS_REQUEST_HINT.search(reason):
            return True
        suffix = Path(file_path).suffix.lower()
        if suffix not in _HEADER_SUFFIXES:
            return False
        # Header read with no explicit window → prefer whole class bodies over a short head slice.
        has_explicit_end = request.get("line_end") not in (None, "", 0, "0")
        raw_start = request.get("line_number", request.get("line"))
        try:
            start = int(raw_start) if raw_start not in (None, "") else 0
        except (TypeError, ValueError):
            start = 0
        return (not has_explicit_end) and start <= 1

    @classmethod
    def _class_names_from_request(cls, request: Dict[str, Any]) -> List[str]:
        blob = " ".join(
            str(request.get(key) or "")
            for key in ("reason", "symbol", "class_name", "fulfillment_note")
        )
        names: List[str] = []
        seen: Set[str] = set()
        for name in _PASCAL_NAME.findall(blob):
            if name in _SKIP_CLASS_TOKENS or name in seen:
                continue
            seen.add(name)
            names.append(name)
        return names

    @classmethod
    def _extract_class_matches_from_file(
        cls,
        file_path: str,
        class_names: Sequence[str],
    ) -> List[Dict[str, Any]]:
        try:
            text = Path(file_path).read_text(encoding="utf-8", errors="ignore")
        except OSError:
            return []
        lines = text.splitlines()
        if not lines:
            return []
        from core.context.context_source_resolver import CodeContextRequestResolver

        wanted = [str(name).strip() for name in class_names if str(name).strip()]
        if not wanted:
            # Fall back to every top-level class/struct in this header (capped).
            for idx, line in enumerate(lines, start=1):
                matched = re.search(r"\b(?:class|struct)\s+([A-Z][A-Za-z0-9_]*)\b", line)
                if not matched:
                    continue
                if re.search(r"\bfriend\b", line):
                    continue
                wanted.append(matched.group(1))
                if len(wanted) >= 4:
                    break
        matches: List[Dict[str, Any]] = []
        seen: Set[str] = set()
        for class_name in wanted:
            if class_name in seen:
                continue
            class_re = re.compile(rf"\b(?:class|struct)\s+{re.escape(class_name)}\b")
            for idx, line in enumerate(lines, start=1):
                if not class_re.search(line):
                    continue
                if re.search(r"\bfriend\b", line):
                    continue
                start, end = CodeContextRequestResolver._extract_class_declaration_span(lines, idx)
                context = lines[start - 1 : end]
                if not context:
                    continue
                seen.add(class_name)
                matches.append(
                    {
                        "file": file_path,
                        "line_number": idx,
                        "line_text": line.strip(),
                        "match_kind": "class_declaration",
                        "match_kind_label": "类声明",
                        "context_start_line": start,
                        "context_end_line": end,
                        "context": context,
                        "class_name": class_name,
                    }
                )
                break
        return matches

    def resolve(self, request: Dict[str, Any]) -> Dict[str, Any]:
        file_path = str(request.get("file") or request.get("file_path") or "").strip()
        if not file_path:
            return {
                "request": dict(request),
                "success": False,
                "error": "read_file requires file path",
            }
        if not self.code_roots:
            return {
                "request": dict(request),
                "success": False,
                "lookup_exhausted": True,
                "error": "code_roots unavailable for repo search",
            }
        from core.intelligence.scope.source_paths import local_source_path
        local = local_source_path(file_path, self.code_roots)
        if local:
            file_path = local
        elif Path(file_path).name == file_path:
            candidates = self._source_candidates.related(Path(file_path).stem, [])
            candidates = [p for p in candidates if Path(p).name == file_path]
            if len(candidates) == 1:
                file_path = candidates[0]
            elif len(candidates) > 1:
                return {"request": dict(request), "success": False,
                        "error": "ambiguous file basename; provide full path", "candidate_files": candidates}
        if self._wants_class_declaration(request, file_path):
            matches = self._extract_class_matches_from_file(
                file_path,
                self._class_names_from_request(request),
            )
            if matches:
                return {
                    "request": dict(request),
                    "success": True,
                    "context_type": "class",
                    "expected_return_form": "class_declaration",
                    "file": file_path,
                    "matches": matches,
                    "snippet_start_line": matches[0].get("context_start_line"),
                    "snippet_end_line": matches[-1].get("context_end_line"),
                    "snippet": [
                        line
                        for match in matches
                        for line in (match.get("context") or [])
                    ],
                }
        line_start = self._parse_line_number(
            request.get("line_number", request.get("line")),
            default=1,
        )
        try:
            line_end = int(request.get("line_end") or 0)
        except (TypeError, ValueError):
            line_end = 0
        if line_end <= 0:
            # Headers often need more than 80 lines to reach member blocks.
            suffix = Path(file_path).suffix.lower()
            span = 240 if suffix in _HEADER_SUFFIXES else 79
            line_end = line_start + span
        service = RepoSearchService(code_roots=self.code_roots, trace=self.trace)
        out = service.execute({
            "mode": "read_file",
            "code_roots": self.code_roots,
            "file_path": file_path,
            "line_start": max(1, line_start),
            "line_end": max(line_start, line_end),
        })
        if not out.get("success"):
            return {
                "request": dict(request),
                "success": False,
                "lookup_exhausted": True,
                "error": str(out.get("error") or "read_file failed"),
            }
        content = str(out.get("content") or "")
        snippet = content.splitlines() if content else []
        return {
            "request": dict(request),
            "success": True,
            "context_type": "read_file",
            "file": out.get("file_path") or file_path,
            "snippet_start_line": out.get("line_start"),
            "snippet_end_line": out.get("line_end"),
            "snippet": snippet,
            "repo_search": out,
        }


def build_repo_search_resolvers(
    *,
    code_roots: List[str],
    trace: Any = None,
) -> List[Any]:
    roots = normalize_code_roots(code_roots)
    return [
        GrepContextResolver(code_roots=roots, trace=trace),
        ReadFileContextResolver(code_roots=roots, trace=trace),
    ]
