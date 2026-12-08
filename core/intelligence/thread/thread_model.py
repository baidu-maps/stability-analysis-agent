"""ThreadModelAnalyzer: build the thread, task and synchronization graphs.

Thread creation APIs and dispatch APIs are configurable because large projects
wrap them in their own frameworks.  Static scanning produces candidates only;
``coverage`` states that concurrency was not verified without runtime evidence.
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from core.intelligence.thread.thread_info import (
    CONFIRMED,
    EVIDENCE_STATIC,
    EVIDENCE_TRACE,
    LIKELY,
    POSSIBLE,
    AccessInfo,
    LockInfo,
    TaskEdge,
    ThreadInfo,
)

_DEFAULT_THREAD_APIS = (
    "std::thread",
    "pthread_create",
    "std::jthread",
    "CreateThread",
    "TaskPool",
    "DispatchQueue",
)
_DEFAULT_DISPATCH_APIS = (
    "PostTask",
    "PostDelayedTask",
    "Submit",
    "Dispatch",
    "Enqueue",
    "Push",
    "Schedule",
    "post",
    "sendMessage",
)
_LOCK_PATTERN = re.compile(r"\b(lock_guard|unique_lock|shared_lock|scoped_lock|mutex|RecursiveMutex|SpinLock|lock)\b")


class ThreadModelAnalyzer:
    """Analyze threads, asynchronous task flow and lock coverage."""

    def __init__(
        self,
        code_intelligence: Any,
        *,
        thread_apis: Optional[Iterable[str]] = None,
        dispatch_apis: Optional[Iterable[str]] = None,
    ) -> None:
        self.code_intelligence = code_intelligence
        self.thread_apis = tuple(thread_apis or _DEFAULT_THREAD_APIS)
        self.dispatch_apis = tuple(dispatch_apis or _DEFAULT_DISPATCH_APIS)
        self.threads: List[ThreadInfo] = []
        self.task_edges: List[TaskEdge] = []
        self.locks: List[LockInfo] = []
        self.accesses: List[AccessInfo] = []

    def build(
        self,
        *,
        runtime_trace_provider: Optional[Any] = None,
        changed_files: Optional[Iterable[str]] = None,
        previous: Optional[Dict[str, Any]] = None,
    ) -> Dict[str, Any]:
        """Populate the three graphs; ``changed_files`` limits file scanning."""
        incremental = changed_files is not None
        changed_set = {str(Path(item).expanduser().resolve()) for item in (changed_files or [])}
        if incremental and previous:
            self.threads = list(previous.get("threads") or [])
            self.task_edges = list(previous.get("task_edges") or [])
            self.locks = list(previous.get("locks") or [])
            self.accesses = list(previous.get("accesses") or [])
        else:
            self.threads = []
            self.task_edges = []
            self.locks = []
            self.accesses = []
        functions = self._functions(changed_files=changed_set if incremental else None)
        if not incremental:
            self._scan_file_threads()
        for symbol in functions:
            body = self._body(symbol)
            if not body:
                continue
            self._scan_thread_creation(symbol, body)
            self._scan_dispatch(symbol, body)
            self._scan_locks(symbol, body)
        runtime = self._apply_runtime(runtime_trace_provider)
        return {
            "threads": len(self.threads),
            "task_edges": len(self.task_edges),
            "locks": len(self.locks),
            "accesses": len(self.accesses),
            "incremental": incremental,
            "recomputed_files": len(changed_set) if incremental else 0,
            "runtime": runtime,
            "coverage": self.coverage(),
        }

    def snapshot(self) -> Dict[str, Any]:
        """Return current rows so the caller can feed them back for incrementality."""
        return {
            "threads": list(self.threads),
            "task_edges": list(self.task_edges),
            "locks": list(self.locks),
            "accesses": list(self.accesses),
        }

    def coverage(self) -> Dict[str, Any]:
        """State what the model does and does not prove."""
        return {
            "concurrency_verified": any(row.evidence_origin == EVIDENCE_TRACE for row in self.accesses),
            "coverage_scope": "static-plus-runtime" if any(row.evidence_origin == EVIDENCE_TRACE for row in self.accesses) else "static-candidates",
            "note": "static analysis lists candidates; it does not prove thread safety",
        }

    def threads_report(self) -> List[Dict[str, Any]]:
        return [row.to_dict() for row in self.threads]

    def task_flow(self, *, thread_id: str = "") -> List[Dict[str, Any]]:
        rows = [row.to_dict() for row in self.task_edges]
        return [row for row in rows if not thread_id or row["target_function"] == thread_id]

    def synchronizations(self, *, variable: str = "") -> Dict[str, Any]:
        accesses = [row.to_dict() for row in self.accesses if not variable or row.variable == variable]
        locks = [row.to_dict() for row in self.locks]
        unprotected = [row for row in accesses if not row["holds_lock"]]
        if not accesses:
            level = POSSIBLE
        elif unprotected:
            level = LIKELY
        else:
            level = CONFIRMED if any(row["evidence_origin"] == EVIDENCE_TRACE for row in accesses) else POSSIBLE
        return {"variable": variable, "accesses": accesses, "locks": locks, "unprotected": unprotected, "confidence": level}

    def _functions(self, *, changed_files: Optional[Iterable[str]] = None) -> List[str]:
        from core.intelligence.syntax.syntax_index import get_syntax_index_for_roots

        syntax = get_syntax_index_for_roots(self.code_intelligence.code_roots)
        syntax.update()
        wanted = {str(item) for item in changed_files} if changed_files is not None else None
        names: List[str] = []
        for path, parsed in getattr(syntax, "_cache", {}).items():
            if wanted is not None and path not in wanted:
                continue
            for item in parsed.get("items", []):
                if "function" in str(item.get("kind", "")) and item.get("name"):
                    names.append(str(item["name"]))
        return names

    def _body(self, symbol: str) -> str:
        locations = self.code_intelligence.locate_symbol(symbol)
        simple = symbol.rsplit("::", 1)[-1]
        for location in locations:
            try:
                with open(location.path, encoding="utf-8", errors="ignore") as source_file:
                    lines = source_file.read().splitlines()
            except OSError:
                continue
            body = self.code_intelligence.extract_function_body(lines, max(0, location.line_start - 1), simple)
            if body:
                return body
        return ""

    def _scan_file_threads(self) -> None:
        """Record thread-creation APIs seen at file scope, e.g. includes or globals."""
        from core.intelligence.syntax.syntax_index import get_syntax_index_for_roots

        syntax = get_syntax_index_for_roots(self.code_intelligence.code_roots)
        for path in getattr(syntax, "_cache", {}):
            try:
                with open(path, encoding="utf-8", errors="ignore") as source_file:
                    text = source_file.read()
            except OSError:
                continue
            for api in self.thread_apis:
                if api in text:
                    self.threads.append(ThreadInfo(
                        thread_id=path,
                        name=api,
                        logical=api in {"TaskPool", "DispatchQueue"},
                        evidence_origin=EVIDENCE_STATIC,
                    ))
                    break

    def _scan_thread_creation(self, symbol: str, body: str) -> None:
        for api in self.thread_apis:
            if api in body:
                self.threads.append(ThreadInfo(
                    thread_id=symbol,
                    name=api,
                    entry_function=symbol,
                    logical=api in {"TaskPool", "DispatchQueue"},
                    evidence_origin=EVIDENCE_STATIC,
                ))
                return

    def _scan_dispatch(self, symbol: str, body: str) -> None:
        for api in self.dispatch_apis:
            if api in body:
                target = self._called_symbol(body)
                self.task_edges.append(TaskEdge(
                    source_function=symbol,
                    target_function=target or symbol,
                    dispatch_api=api,
                    asynchronous=True,
                    enclosing_function=symbol,
                    evidence_origin=EVIDENCE_STATIC,
                ))
                return

    def _scan_locks(self, symbol: str, body: str) -> None:
        match = _LOCK_PATTERN.search(body)
        lock_name = match.group(1) if match else ""
        if lock_name:
            self.locks.append(LockInfo(lock_name=lock_name, acquire_functions=[symbol], evidence_origin=EVIDENCE_STATIC))
        for variable in self._member_variables(body):
            self.accesses.append(AccessInfo(
                variable=variable,
                function=symbol,
                access="read/write",
                lock_name=lock_name,
                holds_lock=bool(lock_name),
                evidence_origin=EVIDENCE_STATIC,
            ))

    @staticmethod
    def _member_variables(body: str) -> List[str]:
        """Collect member-looking identifiers used in one function body."""
        names: List[str] = []
        for name in re.findall(r"\b(m_[A-Za-z_]\w*)\b", body):
            if name not in names:
                names.append(name)
        return names

    def _called_symbol(self, body: str) -> str:
        match = re.search(r"(?:->|\.)\s*(\w+)\s*\(", body)
        return match.group(1) if match else ""

    def _apply_runtime(self, provider: Optional[Any]) -> Dict[str, Any]:
        if provider is None:
            return {"available": False, "reason": "runtime trace provider is not configured"}
        try:
            status = provider.capabilities()
        except Exception as exc:
            return {"available": False, "reason": str(exc)}
        if not status.get("available"):
            return {"available": False, "reason": status.get("reason", "runtime trace unavailable")}
        try:
            bundle = provider.trace()
        except Exception as exc:
            return {"available": False, "reason": str(exc)}
        observed: Dict[str, List[str]] = {}
        for row in getattr(bundle, "rows", []) or []:
            thread = str(getattr(row, "thread", "") or "")
            function = str(getattr(row, "function", "") or "")
            if thread and function:
                observed.setdefault(thread, []).append(function)
        for thread_id, functions in observed.items():
            self.threads.append(ThreadInfo(
                thread_id=thread_id,
                name=thread_id,
                executed_functions=functions,
                evidence_origin=EVIDENCE_TRACE,
            ))
        return {"available": True, "threads": sorted(observed), "coverage_scope": "executed-only"}
