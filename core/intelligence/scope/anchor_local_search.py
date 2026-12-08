"""Bounded symbol search over explicit files near crash anchors."""
from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

_MAX_RG_CALLS = 12
_MAX_TOTAL_SEC = 6.0
_MAX_FILES = 300
_MAX_DIRECTORY_ENTRIES = 2000


def is_definition_candidate(symbol: str, file: str, line: int) -> bool:
    """Conservatively verify a named definition, not a call or prototype.

    This is lexical evidence, not compiler-level overload resolution. Ambiguous
    or unusually formatted signatures can be missed rather than reported as facts.
    """
    try:
        lines = Path(file).read_text(encoding="utf-8", errors="ignore").splitlines()
    except OSError:
        return False
    if not 1 <= line <= len(lines):
        return False
    text = lines[line - 1].strip()
    name = re.escape(symbol)
    if "::" not in symbol:
        name = rf"(?:[A-Za-z_]\w*::)*{name}"
    match = re.search(rf"(?<![\w:]){name}\s*\(", text)
    if not match and "::" in symbol:
        from core.services.code_locator import SymbolLocator
        owner, method = symbol.rsplit("::", 1)
        if SymbolLocator.source_line_is_in_class_method(lines, line, owner.split("::")[-1], method):
            match = re.search(rf"\b{re.escape(method)}\s*\(", text)
    if not match or text.startswith(("//", "/*", "*", "#")):
        return False
    prefix = text[:match.start()]
    if re.search(r"[{};=().]|->|\b(return|throw|new|delete|if|while|switch)\b", prefix):
        return False
    if text.startswith(("def ", "async def ")):
        return True
    if not prefix.strip() and "::" not in symbol:
        return False
    tail = "\n".join(lines[line - 1:line + 11])[match.end():]
    # Require a body opening before a prototype terminator.
    brace, semi = tail.find("{"), tail.find(";")
    return brace >= 0 and (semi < 0 or brace < semi)


def anchor_local_search(
    symbol: str, *, anchors: Iterable[str], code_roots: List[str],
    rg_lines_fn: Any, max_depth: int = 4, max_hits: int = 5,
    diagnostics: Optional[Dict[str, Any]] = None,
    request_type: str = "function",
) -> List[Dict[str, Any]]:
    """Search anchor files, then immediate files in neighbouring directories.

    Never pass directories to rg: upward traversal cannot turn into a recursive
    whole-repository scan. Limits apply across all anchors in this request.
    """
    from core.services.code_locator import LocatorConfig

    diag = diagnostics if diagnostics is not None else {}
    diag.update(status="not_found_in_scope", files_searched=0, rg_calls=0)
    if not symbol.strip() or not code_roots:
        return []
    config = LocatorConfig(use_ctags_index=False)
    roots = [Path(r).expanduser().resolve() for r in code_roots]
    deadline = time.monotonic() + _MAX_TOTAL_SEC
    seen_files, seen_dirs = set(), set()
    entries = 0

    def allowed(path: Path) -> bool:
        return any(path == root or root in path.parents for root in roots)

    def search(paths: Iterable[Path]) -> List[Dict[str, Any]]:
        files = []
        for path in paths:
            path = path.resolve()
            if path in seen_files or not allowed(path) or path.suffix not in config.supported_extensions:
                continue
            if len(seen_files) >= _MAX_FILES or time.monotonic() >= deadline:
                diag["status"] = "budget_exhausted"
                break
            seen_files.add(path)
            try:
                if path.is_file() and path.stat().st_size <= config.max_file_size:
                    files.append(str(path))
            except OSError:
                continue
        if not files:
            return []
        remaining = deadline - time.monotonic()
        if remaining <= 0 or diag["rg_calls"] >= _MAX_RG_CALLS:
            diag["status"] = "budget_exhausted"
            return []
        diag["rg_calls"] += 1
        diag["files_searched"] += len(files)
        token = symbol.rsplit("::", 1)[-1]
        pattern = (rf"\b{re.escape(token)}\s*\(" if request_type in {"function", "callers"}
                   else rf"\b{re.escape(token)}\b")
        try:
            rows = rg_lines_fn(pattern, files,
                               max_matches=300, max_count_per_file=20,
                               timeout_sec=min(3.0, remaining))
        except Exception:
            rows = None
        if rows is None:
            diag["status"] = "unavailable_or_timeout"
            return []
        hits = []
        for fp, ln, text in rows:
            if time.monotonic() >= deadline:
                diag["status"] = "budget_exhausted"
                break
            if request_type == "function":
                accepted = is_definition_candidate(symbol, fp, ln)
            elif request_type == "class":
                accepted = bool(re.search(rf"\b(?:class|struct)\s+{re.escape(token)}\b", text))
            elif request_type == "field":
                accepted = False  # Cannot prove field ownership from a text hit.
            else:
                accepted = not text.lstrip().startswith(("//", "/*", "*"))
                if request_type == "callers":
                    accepted = accepted and not is_definition_candidate(token, fp, ln)
            if allowed(Path(fp).resolve()) and accepted:
                hits.append({"file": fp, "line": ln, "line_text": text.strip(),
                             "kind": "definition_candidate" if request_type == "function" else "text_candidate"})
                if len(hits) >= max_hits:
                    break
        if hits:
            diag["status"] = "definition_found"
        return hits

    def children(directory: Path) -> List[Path]:
        nonlocal entries
        result = []
        try:
            with os.scandir(directory) as scan:
                for entry in scan:
                    entries += 1
                    if entries > _MAX_DIRECTORY_ENTRIES or time.monotonic() >= deadline:
                        diag["status"] = "budget_exhausted"
                        break
                    if entry.name not in config.exclude_dirs and not entry.name.startswith("."):
                        result.append(Path(entry.path))
        except OSError:
            pass
        return sorted(result)

    anchor_paths = [Path(a).expanduser().resolve() for a in anchors if a]
    hits = search(p for p in anchor_paths if p.is_file())
    if hits:
        return hits
    for anchor in anchor_paths:
        directory = anchor if anchor.is_dir() else anchor.parent
        for _ in range(max_depth + 1):
            if not allowed(directory):
                break
            scopes = [directory]
            if directory not in seen_dirs:
                items = children(directory)
                scopes.extend(p for p in items if p.is_dir() and not p.is_symlink())
            for scope in scopes:
                if scope in seen_dirs or not allowed(scope):
                    continue
                seen_dirs.add(scope)
                if diag["status"] in {"budget_exhausted", "unavailable_or_timeout"}:
                    return []
                hits = search(p for p in children(scope) if p.is_file())
                if hits:
                    return hits
            directory = directory.parent
    return []
