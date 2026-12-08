#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Coding Agent 动作协议。"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, Optional


@dataclass(frozen=True)
class ActionRequest:
    """描述一个待执行的工具或编程动作。"""

    name: str
    arguments: Dict[str, Any] = field(default_factory=dict)
    purpose: str = ""
    risk: str = "read_only"
    requires_approval: bool = False
    step_id: Optional[str] = None

    def to_dict(self) -> Dict[str, Any]:
        """序列化动作请求。"""
        return {
            "name": self.name,
            "arguments": dict(self.arguments),
            "purpose": self.purpose,
            "risk": self.risk,
            "requires_approval": self.requires_approval,
            "step_id": self.step_id,
        }

    @classmethod
    def from_dict(cls, payload: Dict[str, Any]) -> "ActionRequest":
        """从字典创建动作请求。"""
        value = payload if isinstance(payload, dict) else {}
        arguments = value.get("arguments")
        if not isinstance(arguments, dict):
            arguments = {}
        return cls(
            name=str(value.get("name") or ""),
            arguments=dict(arguments),
            purpose=str(value.get("purpose") or ""),
            risk=str(value.get("risk") or "read_only"),
            requires_approval=bool(value.get("requires_approval", False)),
            step_id=value.get("step_id"),
        )


@dataclass(frozen=True)
class ActionResult:
    """描述动作执行结果及其可审计元数据。"""

    name: str
    status: str
    output: Dict[str, Any] = field(default_factory=dict)
    error: Optional[str] = None
    artifact_path: Optional[str] = None
    step_id: Optional[str] = None

    @property
    def succeeded(self) -> bool:
        """返回动作是否成功。"""
        return self.status == "success"

    def to_dict(self) -> Dict[str, Any]:
        """序列化动作结果。"""
        return {
            "name": self.name,
            "status": self.status,
            "output": dict(self.output),
            "error": self.error,
            "artifact_path": self.artifact_path,
            "step_id": self.step_id,
        }
