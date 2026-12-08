#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Compatibility shim: ``tool_system`` -> ``core.orchestration`` (P2 migration).

The orchestration core now lives in ``core/orchestration``.  This package keeps
the historical ``tool_system.*`` import paths working by lazily forwarding to the
real modules (identity-preserving, not copies), so existing imports and
``isinstance`` checks are unaffected.  Imports are lazy to avoid an eager
import cycle through ``services`` during package initialization.
"""

from __future__ import annotations

__all__ = [
    "BaseTool",
    "ToolDefinition",
    "BaseWorkflow",
    "WorkflowDefinition",
    "WorkflowContext",
    "ToolAndWorkflowRegistry",
    "Priority",
    "get_registry",
    "set_registry",
    "register_tool",
    "register_workflow",
    "SystemConfig",
    "ToolConfig",
    "WorkflowConfig",
    "LLMConfig",
    "create_default_config",
    "ConfigDrivenExecutor",
    "create_executor",
    "create_executor_from_config_file",
    "BaseLLMAdapter",
    "DirectLLMAdapter",
    "LangChainLLMAdapter",
    "LangGraphLLMAdapter",
    "ReplayLLMAdapter",
    "LLMAdapterFactory",
    "LLMResponse",
    "RunTrace",
    "RuntimeBudget",
    "RuntimeCheckpoint",
    "RuntimeState",
    "RUN_STAGES",
    "value_hash",
    "AgentRuntime",
    "ToolExecutionGateway",
    "BoundedPlanner",
    "register_all_tools_and_workflows",
]

# Map each public name to the core.orchestration submodule that defines it.
_EXPORTS = {
    "BaseTool": "core.actions.tool",
    "ToolDefinition": "core.actions.tool",
    "BaseWorkflow": "workflow",
    "WorkflowDefinition": "workflow",
    "WorkflowContext": "workflow",
    "ToolAndWorkflowRegistry": "registry",
    "Priority": "registry",
    "get_registry": "registry",
    "set_registry": "registry",
    "register_tool": "registry",
    "register_workflow": "registry",
    "SystemConfig": "config",
    "ToolConfig": "config",
    "WorkflowConfig": "config",
    "LLMConfig": "config",
    "create_default_config": "config",
    "ConfigDrivenExecutor": "executor",
    "create_executor": "executor",
    "create_executor_from_config_file": "executor",
    "BaseLLMAdapter": "llm.llm_adapter",
    "DirectLLMAdapter": "llm.llm_adapter",
    "LangChainLLMAdapter": "llm.llm_adapter",
    "LangGraphLLMAdapter": "llm.llm_adapter",
    "ReplayLLMAdapter": "llm.llm_adapter",
    "LLMAdapterFactory": "llm.llm_adapter",
    "LLMResponse": "llm.llm_adapter",
    "RunTrace": "runtime",
    "RuntimeBudget": "runtime",
    "RuntimeCheckpoint": "runtime",
    "RuntimeState": "runtime",
    "RUN_STAGES": "runtime",
    "value_hash": "runtime",
    "AgentRuntime": "agent_runtime",
    "ToolExecutionGateway": "core.actions.tool_gateway",
    "BoundedPlanner": "core.planning.planner",
}


def register_all_tools_and_workflows(registry=None):
    """注册所有内置工具和工作流（延迟导入避免循环依赖）。"""
    from tools import register_all_tools
    from workflows import register_all_workflows

    if registry is None:
        registry = get_registry()
    register_all_tools(registry)
    register_all_workflows(registry)


def __getattr__(name):
    """Lazily forward a public name to its core.orchestration submodule."""
    import importlib

    module_name = _EXPORTS.get(name)
    if module_name is not None:
        target = module_name if module_name.startswith("core.") else f"core.orchestration.{module_name}"
        module = importlib.import_module(target)
        return getattr(module, name)
    # Fall back to the package-level attribute for anything else.
    import core.orchestration as _impl

    return getattr(_impl, name)