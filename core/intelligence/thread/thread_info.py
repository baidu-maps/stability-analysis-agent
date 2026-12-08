"""Data structures for the thread model, kept separate from the call graph.

Threads describe where code runs, task edges describe asynchronous hand-off, and
locks/access rows describe how shared data is protected.  Every row carries an
``evidence_origin`` so static inference is never confused with runtime proof.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List

EVIDENCE_STATIC = "static"
EVIDENCE_TRACE = "trace"

CONFIRMED = "confirmed"
LIKELY = "likely"
POSSIBLE = "possible"


@dataclass(frozen=True)
class ThreadInfo:
    """One thread or logical queue discovered in the project."""

    thread_id: str
    name: str = ""
    entry_function: str = ""
    executed_functions: List[str] = field(default_factory=list)
    logical: bool = False
    evidence_origin: str = EVIDENCE_STATIC

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class TaskEdge:
    """An asynchronous hand-off from one function to another."""

    source_function: str
    target_function: str
    dispatch_api: str = ""
    asynchronous: bool = True
    queue_or_topic: str = ""
    enclosing_function: str = ""
    evidence_origin: str = EVIDENCE_STATIC

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class LockInfo:
    """A lock or mutex and the functions that acquire it."""

    lock_name: str
    lock_type: str = ""
    acquire_functions: List[str] = field(default_factory=list)
    evidence_origin: str = EVIDENCE_STATIC

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class AccessInfo:
    """One function's access to a shared variable, with lock coverage."""

    variable: str
    function: str
    access: str = "unknown"
    lock_name: str = ""
    holds_lock: bool = False
    evidence_origin: str = EVIDENCE_STATIC

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)