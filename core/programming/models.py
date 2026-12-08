#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""编程执行层的数据模型。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass(frozen=True)
class PatchCandidate:
    """模型或规则生成的待应用补丁。"""

    diff: str
    files: List[str] = field(default_factory=list)
    rationale: str = ""
    confidence: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        """序列化补丁候选。"""
        return {
            "diff": self.diff,
            "files": list(self.files),
            "rationale": self.rationale,
            "confidence": self.confidence,
        }


@dataclass(frozen=True)
class PatchResult:
    """补丁应用结果。"""

    status: str
    changed_files: List[str] = field(default_factory=list)
    error: Optional[str] = None
    diff: str = ""

    def to_dict(self) -> Dict[str, Any]:
        """序列化补丁应用结果。"""
        return {
            "status": self.status,
            "changed_files": list(self.changed_files),
            "error": self.error,
            "diff": self.diff,
        }


@dataclass(frozen=True)
class VerificationResult:
    """构建、测试或复现验证结果。"""

    status: str
    checks: List[Dict[str, Any]] = field(default_factory=list)
    error: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """序列化验证结果。"""
        return {
            "status": self.status,
            "checks": [dict(item) for item in self.checks],
            "error": self.error,
        }
