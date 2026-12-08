"""Type analysis via libclang, gated on a usable compilation database.

Without ``compile_commands.json`` Clang cannot resolve include paths or macros,
so the adapter reports itself unavailable instead of guessing types.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from core.intelligence.repo.repository_scanner import find_compile_commands


def _load_libclang() -> Optional[Any]:
    try:
        import clang.cindex as cindex
    except Exception:
        return None
    return cindex


def _clang_parse_args(command: str) -> List[str]:
    """Turn a compile-database command into libclang parse args.

    libclang's ``parse(args=...)`` wants compiler flags only: the compiler
    executable (arg0), the source file, and output selectors (``-c`` / ``-o
    <file>``) must be dropped, otherwise parsing fails.
    """
    tokens = str(command).split()
    if not tokens:
        return []
    # Drop the compiler executable (first token).
    tokens = tokens[1:]
    cleaned: List[str] = []
    skip_next = False
    for token in tokens:
        if skip_next:
            skip_next = False
            continue
        if token in {"-c", "-o"}:
            # ``-o`` consumes the following output path; ``-c`` stands alone.
            if token == "-o":
                skip_next = True
            continue
        # Drop the source file itself; libclang takes it as the parse path.
        if token.endswith((".c", ".cc", ".cpp", ".cxx", ".c++", ".m", ".mm")):
            continue
        cleaned.append(token)
    return cleaned


class ClangTypeAdapter:
    """Resolve symbol types with libclang when the environment allows it."""

    def __init__(self, code_roots: Iterable[str]) -> None:
        self.code_roots = [str(Path(root).expanduser().resolve()) for root in code_roots if str(root).strip()]
        self._cindex = _load_libclang()

    def capabilities(self) -> Dict[str, Any]:
        """Report availability and the reason Clang analysis is off."""
        compile_commands = find_compile_commands(self.code_roots)
        if self._cindex is None:
            reason = "libclang is not installed"
        elif not compile_commands:
            reason = "compile_commands.json is not available"
        else:
            reason = ""
        return {
            "available": not reason,
            "provider": "libclang",
            "libclang": self._cindex is not None,
            "compile_commands": compile_commands,
            "reason": reason,
        }

    def analyze(self, symbol: str, *, file_path: str = "", line: int = 0) -> Dict[str, Any]:
        """Return type information, or a structured unavailable result."""
        status = self.capabilities()
        if not status["available"]:
            return {"available": False, "symbol": symbol, **status}
        translation_unit = self._parse_translation_unit(file_path)
        if translation_unit is None:
            return {"available": False, "symbol": symbol, **status, "reason": "failed to parse translation unit"}
        location = self._find_cursor(translation_unit, symbol, line)
        if location is None:
            return {"available": False, "symbol": symbol, **status, "reason": "symbol not found in translation unit"}
        cursor, _ = location
        return {
            "available": True,
            "symbol": symbol,
            "provider": "libclang",
            "type": self._type_name(cursor),
            "kind": str(cursor.kind),
            "file": str(cursor.location.file) if cursor.location.file else file_path,
            "line": cursor.location.line,
        }

    def _parse_translation_unit(self, file_path: str) -> Optional[Any]:
        if not file_path or not Path(file_path).is_file():
            return None
        if not find_compile_commands(self.code_roots):
            return None
        try:
            index = self._cindex.Index.create()
            return index.parse(file_path, args=self._compile_args(file_path, find_compile_commands(self.code_roots)))
        except Exception:
            return None

    def translation_unit(self, file_path: str) -> Optional[Any]:
        """Public accessor so sibling adapters (e.g. call edges) reuse one parse."""
        return self._parse_translation_unit(file_path)

    @staticmethod
    def _compile_args(file_path: str, databases: Iterable[str]) -> List[str]:
        """Read the compile command entry so Clang sees the real flags."""
        import json

        for database in databases:
            try:
                entries = json.loads(Path(database).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for entry in entries if isinstance(entries, list) else []:
                if not isinstance(entry, dict):
                    continue
                if str(entry.get("file") or "").endswith(Path(file_path).name):
                    command = entry.get("command") or " ".join(entry.get("arguments") or [])
                    return _clang_parse_args(str(command))
        return []

    def _find_cursor(self, translation_unit: Any, symbol: str, line: int) -> Optional[Any]:
        for cursor in translation_unit.cursor.walk():
            if symbol in str(cursor.spelling or ""):
                return cursor, line
        return None

    @staticmethod
    def _type_name(cursor: Any) -> str:
        try:
            return str(cursor.type.spelling)
        except Exception:
            return ""


class ClangCallEdgeProvider:
    """Feed Clang-resolved call edges into the code graph when available.

    Walks each translation unit's AST for ``CallExpr`` nodes, resolves the
    enclosing function (``caller``) and the referenced callee, and emits
    ``{caller, callee, origin, confidence}`` rows. Returns ``[]`` when libclang
    or the compilation database is missing, so the graph falls back to the
    text/caller-locator edges instead of faking precision.
    """

    def __init__(self, code_roots: Iterable[str], *, max_files: int = 200) -> None:
        self.adapter = ClangTypeAdapter(code_roots)
        self.code_roots = list(code_roots or [])
        self.max_files = max(1, int(max_files))

    def call_edges(self, code_roots: Optional[Iterable[str]] = None) -> List[Dict[str, Any]]:
        """Return provider rows; empty when libclang or the database is missing."""
        if not self.adapter.capabilities().get("available"):
            return []
        cindex = self.adapter._cindex
        if cindex is None:
            return []
        rows: List[Dict[str, Any]] = []
        seen: set = set()
        for file_path in self._candidate_files():
            unit = self.adapter.translation_unit(file_path)
            if unit is None:
                continue
            for caller, callee in self._walk_calls(cindex, unit):
                key = (caller, callee)
                if not caller or not callee or caller == callee or key in seen:
                    continue
                seen.add(key)
                rows.append({"caller": caller, "callee": callee, "origin": "clang-ast", "confidence": 0.9})
            if len(rows) >= self.max_files * 10:
                break
        return rows

    def _candidate_files(self) -> List[str]:
        """Source files referenced by the compilation database (bounded).

        Entries may use paths relative to the database's ``directory``; resolve
        them so downstream ``is_file()`` checks succeed.
        """
        files: List[str] = []
        for database in find_compile_commands(self.code_roots):
            base = Path(database).parent
            try:
                entries = json.loads(Path(database).read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            for entry in entries if isinstance(entries, list) else []:
                if not isinstance(entry, dict):
                    continue
                name = str(entry.get("file") or "")
                if not name:
                    continue
                resolved = name if Path(name).is_absolute() else str(base / name)
                if resolved not in files:
                    files.append(resolved)
                if len(files) >= self.max_files:
                    return files
        return files

    def _walk_calls(self, cindex: Any, unit: Any) -> List[Tuple[str, str]]:
        """Yield (caller, callee) pairs from CallExpr cursors in one unit.

        libclang's ``walk_preorder`` cursors do not carry reliable parent links,
        so the enclosing function is tracked during a recursive descent rather
        than via ``semantic_parent``.
        """
        pairs: List[Tuple[str, str]] = []
        self._walk_calls_recursive(cindex, unit.cursor, caller="", pairs=pairs)
        return pairs

    def _walk_calls_recursive(self, cindex: Any, cursor: Any, *, caller: str, pairs: List[Tuple[str, str]]) -> None:
        kind = str(getattr(cursor, "kind", ""))
        current = caller
        if "FUNCTION_DECL" in kind or "CXX_METHOD" in kind or "CONSTRUCTOR" in kind or "DESTRUCTOR" in kind:
            current = str(getattr(cursor, "spelling", "") or "") or caller
        elif self._is_call(cindex, cursor) and current:
            callee = self._callee_name(cursor)
            if callee and callee != current:
                pairs.append((current, callee))
        for child in cursor.get_children():
            self._walk_calls_recursive(cindex, child, caller=current, pairs=pairs)

    @staticmethod
    def _walk(cursor: Any) -> Any:
        """Pre-order traversal compatible across libclang bindings."""
        walker = getattr(cursor, "walk_preorder", None) or getattr(cursor, "walk", None)
        if walker is not None:
            return walker()
        return iter(())

    @staticmethod
    def _is_call(cindex: Any, cursor: Any) -> bool:
        try:
            return cursor.kind == cindex.CursorKind.CALL_EXPR
        except Exception:
            return False

    @staticmethod
    def _callee_name(cursor: Any) -> str:
        """Resolve the referenced function name of a call expression."""
        # CALL_EXPR.spelling is usually the callee name already.
        spelling = str(getattr(cursor, "spelling", "") or "")
        if spelling:
            return spelling
        for child in cursor.get_children():
            child_spelling = str(getattr(child, "spelling", "") or "")
            if child_spelling:
                return child_spelling
            referenced = getattr(child, "referenced", None)
            if referenced is not None and referenced.spelling:
                return str(referenced.spelling)
        return ""

    @staticmethod
    def _enclosing_function(cursor: Any) -> str:
        """Walk up to the nearest FUNCTION_DECL / CXX_METHOD cursor."""
        node = cursor.semantic_parent
        while node is not None:
            kind = str(getattr(node, "kind", ""))
            if "FUNCTION_DECL" in kind or "CXX_METHOD" in kind or "CONSTRUCTOR" in kind or "DESTRUCTOR" in kind:
                return str(node.spelling or "")
            node = node.semantic_parent
        return ""