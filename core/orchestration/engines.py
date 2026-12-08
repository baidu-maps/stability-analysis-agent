#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""统一引擎接口：把 direct / langchain / langgraph 收敛到同一协议。

三种引擎共享同一批 Crash 领域服务，差异只在编排策略。引擎本身不持有
可变运行态；每次运行的状态由 ``RunContext`` 承载，因此 daemon 长驻进程
可以安全地按引擎复用实例。
"""

from __future__ import annotations

from typing import Any, Callable, Dict, List, Optional, Protocol

ENGINE_TYPES = ("direct", "langchain", "langgraph")
DEFAULT_ENGINE = "direct"


class Engine(Protocol):
    """引擎协议：只描述能力，不持有运行态。"""

    name: str

    def supports_tools(self) -> bool:
        """是否允许 LLM 自主调用工具。"""
        ...

    def supports_resume(self) -> bool:
        """是否支持检查点与恢复。"""
        ...


class BaseEngine:
    """引擎基类；子类只覆盖能力声明。"""

    name = DEFAULT_ENGINE
    _supports_tools = False
    _supports_resume = False

    def supports_tools(self) -> bool:
        """返回是否允许工具编排。"""
        return self._supports_tools

    def supports_resume(self) -> bool:
        """返回是否支持恢复。"""
        return self._supports_resume

    def to_dict(self) -> Dict[str, Any]:
        """序列化引擎能力声明。"""
        return {
            "name": self.name,
            "supports_tools": self.supports_tools(),
            "supports_resume": self.supports_resume(),
        }


class DirectEngine(BaseEngine):
    """直连引擎：确定性流水线 + 单次 LLM 调用。"""

    name = "direct"
    _supports_tools = False
    _supports_resume = True


class LangChainEngine(BaseEngine):
    """工具编排引擎：允许 LLM 自主调用只读工具。"""

    name = "langchain"
    _supports_tools = True
    _supports_resume = False


class LangGraphEngine(BaseEngine):
    """状态图引擎：固定节点 + 条件路由 + 检查点。"""

    name = "langgraph"
    _supports_tools = False
    _supports_resume = True


_ENGINE_FACTORIES: Dict[str, Callable[[], Engine]] = {
    "direct": DirectEngine,
    "langchain": LangChainEngine,
    "langgraph": LangGraphEngine,
}


def normalize_engine_name(engine: Optional[str]) -> str:
    """归一化引擎名；未知值回退到默认引擎。"""
    name = str(engine or "").strip().lower()
    return name if name in _ENGINE_FACTORIES else DEFAULT_ENGINE


def get_engine(engine: Optional[str] = None) -> Engine:
    """返回引擎实例；引擎无状态，可安全复用。"""
    return _ENGINE_FACTORIES[normalize_engine_name(engine)]()


def register_engine(name: str, factory: Callable[[], Engine]) -> None:
    """注册自定义引擎实现。"""
    key = str(name or "").strip().lower()
    if not key or not callable(factory):
        raise ValueError("engine name and factory are required")
    _ENGINE_FACTORIES[key] = factory


def list_engines() -> List[Dict[str, Any]]:
    """列出已注册引擎的能力声明。"""
    return [get_engine(name).to_dict() for name in sorted(_ENGINE_FACTORIES)]


__all__ = [
    "ENGINE_TYPES",
    "DEFAULT_ENGINE",
    "Engine",
    "BaseEngine",
    "DirectEngine",
    "LangChainEngine",
    "LangGraphEngine",
    "normalize_engine_name",
    "get_engine",
    "register_engine",
    "list_engines",
]