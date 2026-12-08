"""Chunk source code along syntax boundaries for semantic retrieval."""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List


def build_chunks(syntax_index: Any, *, max_lines: int = 400) -> List[Dict[str, Any]]:
    """Turn cached syntax items into function/class level code chunks."""
    chunks: List[Dict[str, Any]] = []
    for path, parsed in getattr(syntax_index, "_cache", {}).items():
        try:
            lines = Path(path).read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        for item in parsed.get("items", []):
            if str(item.get("kind", "")) not in {"function_definition", "method_definition", "class_specifier", "class_declaration", "struct_specifier", "struct_declaration"}:
                continue
            start = max(1, int(item.get("line") or 1))
            end = _block_end(lines, start, max_lines)
            body = "\n".join(lines[start - 1:end]).strip()
            if not body:
                continue
            chunks.append({
                "file": path,
                "symbol": str(item.get("name") or ""),
                "kind": str(item.get("kind") or ""),
                "line_start": start,
                "line_end": end,
                "content": body,
            })
    return chunks


def _block_end(lines: List[str], start: int, max_lines: int) -> int:
    """Approximate a definition end by brace balance, capped by max_lines."""
    depth = 0
    started = False
    limit = min(len(lines), start - 1 + max_lines)
    for index in range(start - 1, limit):
        line = lines[index]
        depth += line.count("{") - line.count("}")
        if "{" in line:
            started = True
        if started and depth <= 0:
            return index + 1
    return limit