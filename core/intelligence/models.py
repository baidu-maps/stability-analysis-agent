#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""代码智能层的数据模型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class RepositoryInfo:
    """Lightweight metadata describing a scanned source repository."""

    root_path: str
    languages: List[str] = field(default_factory=list)
    modules: List[str] = field(default_factory=list)
    build_systems: List[str] = field(default_factory=list)
    compile_commands: List[str] = field(default_factory=list)
    capabilities: Dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> Dict[str, Any]:
        """Serialize repository metadata."""
        return {
            "root_path": self.root_path,
            "languages": list(self.languages),
            "modules": list(self.modules),
            "build_systems": list(self.build_systems),
            "compile_commands": list(self.compile_commands),
            "capabilities": dict(self.capabilities),
        }


@dataclass(frozen=True)
class CodeLocation:
    """源码中的一个定位结果。"""

    path: str
    line_start: int = 0
    line_end: int = 0
    symbol: Optional[str] = None
    confidence: float = 0.0
    source: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """序列化源码定位。"""
        return {
            "path": self.path,
            "line_start": self.line_start,
            "line_end": self.line_end,
            "symbol": self.symbol,
            "confidence": self.confidence,
            "source": self.source,
        }


@dataclass(frozen=True)
class CodeSearchResult:
    """一次代码搜索返回的候选结果。"""

    query: str
    locations: List[CodeLocation] = field(default_factory=list)
    total: int = 0

    def to_dict(self) -> Dict[str, Any]:
        """序列化代码搜索结果。"""
        return {
            "query": self.query,
            "locations": [item.to_dict() for item in self.locations],
            "total": self.total,
        }


@dataclass(frozen=True)
class SourceContext:
    """围绕一个源码位置构建的上下文。"""

    location: CodeLocation
    content: str
    related_symbols: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """序列化源码上下文。"""
        return {
            "location": self.location.to_dict(),
            "content": self.content,
            "related_symbols": list(self.related_symbols),
        }


@dataclass(frozen=True)
class VariableUsage:
    """变量读写关系：某函数以何种方式使用某变量。"""

    variable: str
    relation: str
    function: str
    file: str = ""
    snippet: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """序列化变量使用关系。"""
        return {
            "variable": self.variable,
            "relation": self.relation,
            "function": self.function,
            "file": self.file,
            "snippet": list(self.snippet),
        }


@dataclass(frozen=True)
class CallRelation:
    """调用者或被调用者关系。"""

    caller: str
    callee: str
    relation: str = "unknown"
    confidence: float = 0.0
    evidence: str = ""
    #: 调用者所在文件，便于继续读取上下文。
    file: str = ""
    #: 调用者函数体片段；仅带上下文的查询会填充。
    snippet: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        """序列化调用关系。"""
        return {
            "caller": self.caller,
            "callee": self.callee,
            "relation": self.relation,
            "confidence": self.confidence,
            "evidence": self.evidence,
            "file": self.file,
            "snippet": list(self.snippet),
        }
