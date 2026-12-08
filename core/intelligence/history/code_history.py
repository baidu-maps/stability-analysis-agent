"""Turn repository history into evidence-backed evolution clues."""
from __future__ import annotations

import re
from typing import Any, Dict, Iterable, List


class CodeHistory:
    """Analyze a symbol's current location and historical change evidence."""

    _PATTERNS = {
        "bug_fix": re.compile(r"\b(fix|fixed|bug|crash|defect|patch)\b", re.I),
        "revert": re.compile(r"\b(revert|rollback|回滚|撤销)\b", re.I),
        "use_after_free": re.compile(r"\b(uaf|use[- ]after[- ]free|释放后使用)\b", re.I),
        "race_condition": re.compile(r"\b(race|data race|竞态|并发)\b", re.I),
        "memory_safety": re.compile(r"\b(null|dangling|overflow|memory|safety|内存)\b", re.I),
    }

    def __init__(self, code_intelligence: Any) -> None:
        self.code_intelligence = code_intelligence

    def analyze_symbol(self, symbol: str, *, file_path: str = "", line: int = 0) -> Dict[str, Any]:
        locations = self.code_intelligence.locate_symbol(symbol)
        target_file = file_path or (locations[0].path if locations else "")
        target_line = line or (locations[0].line_start if locations else 0)
        history = self.code_intelligence.find_history(target_file, line=target_line, symbol=symbol) if target_file else {"success": False, "error": "symbol location unavailable"}
        commits = self._commits(history)
        return {
            "symbol": symbol,
            "current_definition": {"file": target_file, "line": target_line, "available": bool(locations)},
            "history_available": bool(history.get("success")),
            "commits": commits,
            "blame": history.get("blame_or_log", ""),
            "change_patterns": self._patterns(commits + [history.get("symbol_history", "")]),
            "evidence": history,
            "confidence": 0.7 if history.get("success") else 0.0,
        }

    @staticmethod
    def _commits(history: Dict[str, Any]) -> List[Dict[str, str]]:
        rows = []
        for line in str(history.get("symbol_history") or "").splitlines():
            parts = line.split("\t")
            if len(parts) >= 3:
                rows.append({"commit": parts[0], "date": parts[1], "summary": parts[2]})
        return rows

    def _patterns(self, texts: Iterable[str]) -> List[Dict[str, Any]]:
        found = []
        for name, pattern in self._PATTERNS.items():
            evidence = [text for text in texts if pattern.search(str(text or ""))]
            if evidence:
                found.append({"type": name, "confidence": 0.6, "evidence": evidence[:3], "kind": "inference"})
        return found