#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
配置驱动的执行器
"""

from __future__ import annotations

import logging
import os
from typing import Any, Dict, List, Optional, Generator

from .config import SystemConfig, ToolConfig, WorkflowConfig
from .registry import ToolAndWorkflowRegistry, Priority
from .workflow import WorkflowContext
from .runtime import RunTrace, RuntimeBudget
from .llm.llm_adapter import BaseLLMAdapter, LLMAdapterFactory, LLMResponse
from domain import CrashAnalysisRequest, RunContext, RUNTIME_OWNED_LOOP_FLAG
from core.actions.policy import PolicyEngine
from core.actions.tool_gateway import ToolExecutionGateway
from core.actions.action_security import ActionSecurityAnalyzer

logger = logging.getLogger(__name__)


class ConfigDrivenExecutor:
    """配置驱动的执行器"""

    def __init__(self,
                 registry: ToolAndWorkflowRegistry,
                 config: SystemConfig,
                 llm_adapter: Optional[BaseLLMAdapter] = None):
        """
        初始化执行器

        Args:
            registry: 工具和工作流注册表
            config: 系统配置
            llm_adapter: LLM 适配器（可选，不提供则根据配置创建）
        """
        self.registry = registry
        self.config = config
        #: Strongly-typed per-run boundary. ``last_*`` views read from this so a
        #: concurrent caller can never cross-contaminate two runs via implicit
        #: mutable ``last_*`` state; each run gets its own RunContext.
        self.current_run: Optional[RunContext] = None
        policy_config = config.metadata.get("policy", {}) if isinstance(config.metadata, dict) else {}
        self.policy = PolicyEngine(
            allowed_commands=policy_config.get("allowed_commands", []) if isinstance(policy_config, dict) else [],
            allowed_roots=policy_config.get("allowed_roots", []) if isinstance(policy_config, dict) else [],
            allow_network=bool(policy_config.get("allow_network", False)) if isinstance(policy_config, dict) else False,
            allow_destructive=bool(policy_config.get("allow_destructive", False)) if isinstance(policy_config, dict) else False,
        )
        self._tool_gateway = ToolExecutionGateway(self.policy, security_analyzer=ActionSecurityAnalyzer())

        # 初始化 LLM 适配器
        if llm_adapter is None:
            if config.llm:
                self.llm_adapter = LLMAdapterFactory.create(config.llm.to_dict())
            else:
                logger.warning("No LLM config, creating dummy adapter")
                self.llm_adapter = None
        else:
            self.llm_adapter = llm_adapter

        # 创建 WorkflowContext
        self._workflow_context = WorkflowContext(
            llm_adapter=self.llm_adapter,
            tool_registry=registry,
            config=config.metadata
        )
        self._pending_run_trace = None

        # 实例化缓存
        self._tool_instances: Dict[str, Any] = {}
        self._workflow_instances: Dict[str, Any] = {}

        # 执行初始化
        self._initialize()

    # ==================== 运行态只读视图 ====================
    # 状态唯一来源是 ``current_run``（RunContext）。下面几个视图只是便利读取，
    # 不再持有独立可变状态，避免 daemon 长驻进程跨任务污染。

    @property
    def run_trace(self) -> Any:
        """当前运行的 trace；无运行态时回退到默认 WorkflowContext 的 trace。"""
        if self.current_run is not None and self.current_run.trace is not None:
            return self.current_run.trace
        return getattr(self._workflow_context, "trace", None)

    @property
    def run_workflow_context(self) -> Any:
        """当前运行的 WorkflowContext；无运行态时回退到默认实例。"""
        if self.current_run is not None and self.current_run.workflow_context is not None:
            return self.current_run.workflow_context
        return self._workflow_context

    @property
    def run_workflow_instance(self) -> Any:
        """当前运行的工作流实例。"""
        return self.current_run.workflow_instance if self.current_run is not None else None

    @property
    def run_execution_events(self) -> List[Dict[str, Any]]:
        """当前运行的工具执行事件。"""
        if self.current_run is None:
            return []
        events = self.current_run.metadata.get("execution_events")
        return list(events) if isinstance(events, list) else []

    def _run_context(self) -> RunContext:
        """返回当前运行态；不存在时创建一个空的。"""
        if self.current_run is None:
            self.current_run = RunContext(run_id="", engine="direct")
        return self.current_run

    def _bind_run_context(self, trace: Any, workflow: Any, context: Any) -> RunContext:
        """把本次运行的 trace / 工作流 / 上下文绑定到 RunContext。"""
        run_context = self.current_run
        if run_context is None or not str(getattr(run_context, "run_id", "") or ""):
            run_context = RunContext(
                run_id=str(getattr(trace, "run_id", "") or ""),
                engine=str(getattr(trace, "engine", "") or "direct"),
            )
            self.current_run = run_context
        run_context.trace = trace
        run_context.workflow_instance = workflow
        run_context.workflow_context = context
        # 记住最近一次绑定的上下文：直接调用 call_llm 时也走同一本预算账。
        self.last_workflow_context = context
        context.code_intelligence = run_context.code_intelligence
        context.programming_executor = run_context.programming_executor
        run_context.metadata["execution_events"] = list(
            getattr(context, "execution_events", None) or []
        )
        return run_context

    def _initialize(self):
        """初始化实例"""
        logger.info("Initializing ConfigDrivenExecutor...")

        # 实例化启用的工具
        for tool_cfg in self.config.get_enabled_tools():
            try:
                tool = self._get_implementation(tool_cfg.name, is_tool=True)
                if tool:
                    # 如果是类，需要实例化
                    if isinstance(tool, type):
                        tool = tool(**tool_cfg.params)
                    self._tool_instances[tool_cfg.name] = tool
                    logger.info(f"Initialized tool: {tool_cfg.name}")
            except Exception as e:
                logger.error(f"Failed to initialize tool {tool_cfg.name}: {e}")

        # 实例化启用的工作流
        for workflow_cfg in self.config.get_enabled_workflows():
            try:
                workflow = self._get_implementation(workflow_cfg.name, is_tool=False)
                if workflow:
                    if isinstance(workflow, type):
                        workflow = workflow(**workflow_cfg.params)
                    self._workflow_instances[workflow_cfg.name] = workflow
                    logger.info(f"Initialized workflow: {workflow_cfg.name}")
            except Exception as e:
                logger.error(f"Failed to initialize workflow {workflow_cfg.name}: {e}")

    def _get_implementation(self, name: str, is_tool: bool) -> Any:
        """根据配置获取具体实现"""
        collection = self.config.tools if is_tool else self.config.workflows
        cfg = next((c for c in collection if c.name == name), None)

        if cfg and cfg.implementation:
            # 使用配置指定的实现
            impl = self.registry.get(cfg.implementation)
            if impl:
                logger.info(f"Using configured implementation for '{name}': {cfg.implementation}")
                return impl
            logger.warning(f"Configured implementation '{cfg.implementation}' not found, falling back to default")

        # 使用默认/最高优先级实现
        return self.registry.get(name)

    # ==================== Tool 执行 ====================

    def execute_tool(self, name: str, input_data: Dict[str, Any]) -> Dict[str, Any]:
        """
        执行工具

        Args:
            name: 工具名称
            input_data: 输入数据

        Returns:
            工具执行结果
        """
        tool = self._tool_instances.get(name)
        if tool is None:
            # 尝试动态获取
            tool = self._get_implementation(name, is_tool=True)
            if tool is None:
                raise ValueError(f"Tool '{name}' not found")
            if isinstance(tool, type):
                tool = tool()
                self._tool_instances[name] = tool

        self._tool_gateway.trace = self.run_trace
        self._tool_gateway.policy = self.policy
        return self._tool_gateway.execute(name, tool, input_data)

    @staticmethod
    def _validate_tool_input(name: str, tool: Any,
                             input_data: Dict[str, Any]) -> None:
        """Validate tool input before allowing a direct tool invocation."""
        validate_input = getattr(tool, "validate_input", None)
        if callable(validate_input):
            valid, error_msg = validate_input(input_data)
            if not valid:
                raise ValueError(f"Tool '{name}' input validation failed: {error_msg}")

    @classmethod
    def _execute_tool_with_validation(cls, name: str, tool: Any,
                                      input_data: Dict[str, Any],
                                      *, gateway: Any = None) -> Dict[str, Any]:
        cls._validate_tool_input(name, tool, input_data)
        if gateway is not None:
            return gateway.execute(name, tool, input_data)
        from core.actions.tool_gateway import ToolExecutionGateway
        return ToolExecutionGateway().execute(name, tool, input_data)

    def execute_tool_stream(self, name: str, input_data: Dict[str, Any]) -> Generator[str, None, None]:
        """执行工具（流式版本，如果有）"""
        tool = self._tool_instances.get(name)
        if tool is None:
            raise ValueError(f"Tool '{name}' not initialized")

        self._tool_gateway.trace = self.run_trace
        self._tool_gateway.policy = self.policy
        payload = dict(input_data or {})
        context = self.run_workflow_context or self._workflow_context
        if context is not None and hasattr(context, "observations"):
            payload.setdefault("_observation_store", context.observations)

        # 如果工具支持流式执行
        if hasattr(tool, "execute_stream"):
            for chunk in self._tool_gateway.execute_stream(name, tool, payload):
                yield chunk
        else:
            result = self._tool_gateway.execute(name, tool, payload)
            yield str(result)

    # ==================== Workflow 执行 ====================

    def _runtime_budget_from_config(self, problem: Optional[Dict[str, Any]] = None) -> RuntimeBudget:
        meta = self.config.metadata if isinstance(self.config.metadata, dict) else {}
        budget_cfg = meta.get("runtime_budget") if isinstance(meta.get("runtime_budget"), dict) else {}
        max_llm = int(budget_cfg.get("max_llm_calls") or 0)
        from core.reasoning.fast_apply_policy import DEFAULT_FAST_APPLY_CALLS, fast_apply

        if fast_apply(problem):
            # Rounds count analysis turns only; never reinterpret an explicit
            # zero (unlimited) as a limit including repair/review calls.
            max_llm = int(budget_cfg.get("max_llm_calls", DEFAULT_FAST_APPLY_CALLS) or 0)
        elif max_llm <= 0 and isinstance(problem, dict) and not (
            problem.get("intel_profile") == "fast" and "max_llm_calls" in budget_cfg
        ):
            try:
                rounds = int(problem.get("max_agent_rounds") or 0)
            except (TypeError, ValueError):
                rounds = 0
            if rounds > 0:
                max_llm = max(1, min(rounds, 8))
        return RuntimeBudget(
            max_llm_calls=max_llm,
            max_tool_calls=int(budget_cfg.get("max_tool_calls") or 0),
            max_total_seconds=float(budget_cfg.get("max_total_seconds") or 0),
            max_total_tokens=int(budget_cfg.get("max_total_tokens") or 0),
            max_estimated_cost=float(budget_cfg.get("max_estimated_cost") or 0),
            max_cost_class=dict(budget_cfg.get("max_cost_class") or {}),
        )

    @staticmethod
    def _resolve_run_id(problem: Optional[Dict[str, Any]] = None) -> Optional[str]:
        env_id = str(os.environ.get("STABILITY_AGENT_RUN_ID") or "").strip()
        if env_id:
            return env_id
        if isinstance(problem, dict):
            rid = str(problem.get("run_id") or "").strip()
            if rid:
                return rid
        return None

    def create_run_trace(self, *, engine: Optional[str] = None, problem: Optional[Dict[str, Any]] = None) -> RunTrace:
        """Create the single trace shared by Runtime and the workflow."""
        run_id = self._resolve_run_id(problem)
        self._pending_run_trace = RunTrace(
            run_id=run_id,
            engine=engine,
            budget=self._runtime_budget_from_config(problem),
        )
        self.current_run = RunContext(run_id=str(run_id or ""), engine=str(engine or "direct"), trace=self._pending_run_trace)
        if isinstance(problem, dict):
            self.current_run.request = CrashAnalysisRequest.from_mapping(problem)
            anchors = problem.get("anchors") if isinstance(problem.get("anchors"), dict) else {}
            if anchors:
                from core.planning.planner import BoundedPlanner
                from domain import PlanGoal

                self.current_run.plan = BoundedPlanner().plan(PlanGoal(anchors=anchors))
        return self._pending_run_trace

    def execute_workflow(self, name: str, problem: Dict[str, Any]) -> Dict[str, Any]:
        """
        执行工作流

        Args:
            name: 工作流名称
            problem: 问题数据

        Returns:
            工作流执行结果
        """
        workflow = self._workflow_instances.get(name)
        if workflow is None:
            # 尝试动态获取
            workflow = self._get_implementation(name, is_tool=False)
            if workflow is None:
                raise ValueError(f"Workflow '{name}' not found")
            if isinstance(workflow, type):
                workflow = workflow()
                self._workflow_instances[name] = workflow

        # 创建新的 WorkflowContext（包含当前 LLM 适配器）
        trace = self._pending_run_trace or RunTrace(
            run_id=self._resolve_run_id(problem),
            engine=str(getattr(self.config.llm, "engine", "") or "") or None,
            budget=self._runtime_budget_from_config(problem),
        )
        self._pending_run_trace = None
        context = WorkflowContext(
            llm_adapter=self.llm_adapter,
            tool_registry=self.registry,
            config=self.config.metadata,
            trace=trace,
            policy=self.policy,
            evidence_store=self.current_run.evidence if self.current_run is not None else None,
            observation_store=(
                self.current_run.observations if self.current_run is not None else None
            ),
        )
        # 先绑定运行态，再让 last_* 视图写入同一个 RunContext。
        self._bind_run_context(trace, workflow, context)
        context.trace.emit("workflow.started", kind="workflow", name=name, status="success")
        self._tool_gateway.trace = context.trace

        valid, error_msg = workflow.validate_problem(problem)
        if not valid:
            raise ValueError(f"Workflow '{name}' input validation failed: {error_msg}")

        result = workflow.solve(problem, context)
        context.trace.emit("workflow.finished", kind="workflow", name=name,
                           status="success" if isinstance(result, dict) and result.get("status") in {"success", "verification_pending"} else "failed")
        if isinstance(result, dict):
            metadata = result.get("metadata") if isinstance(result.get("metadata"), dict) else {}
            metadata["evidence_items"] = context.evidence_package().get("items", [])
            metadata["evidence_package"] = context.evidence_package()
            result["metadata"] = metadata
        # 运行态唯一来源是 current_run；这里只做一次绑定。
        self._bind_run_context(trace, workflow, context)
        return result

    def execute_workflow_prepare(self, name: str, problem: Dict[str, Any]) -> Dict[str, Any]:
        """Run workflow through prepare; context loop owned by AgentRuntime when flagged."""
        payload = dict(problem or {})
        payload[RUNTIME_OWNED_LOOP_FLAG] = True
        return self.execute_workflow(name, payload)

    def execute_workflow_stream(self, name: str, problem: Dict[str, Any]) -> Generator[str, None, None]:
        """执行工作流（流式版本）"""
        workflow = self._workflow_instances.get(name)
        if workflow is None:
            raise ValueError(f"Workflow '{name}' not initialized")

        # 如果工作流支持流式执行
        if hasattr(workflow, "solve_stream"):
            trace = self._pending_run_trace or RunTrace(
                engine=str(getattr(self.config.llm, "engine", "") or "") or None,
                budget=self._runtime_budget_from_config(problem),
            )
            context = WorkflowContext(
                llm_adapter=self.llm_adapter,
                tool_registry=self.registry,
                config=self.config.metadata,
                trace=trace,
                policy=self.policy,
            )
            self._pending_run_trace = None
            self._bind_run_context(trace, workflow, context)
            self._tool_gateway.trace = context.trace
            valid, error_msg = workflow.validate_problem(problem)
            if not valid:
                raise ValueError(f"Workflow '{name}' input validation failed: {error_msg}")
            for chunk in workflow.solve_stream(problem, context):
                yield chunk
        else:
            result = self.execute_workflow(name, problem)
            yield str(result)

    # ==================== LLM 调用 ====================

    def call_llm(self, prompt: str, **kwargs) -> LLMResponse:
        """直接调用 LLM"""
        if self.llm_adapter is None:
            raise RuntimeError("LLM adapter not initialized")

        context = self.last_workflow_context or self._workflow_context
        context.llm = self.llm_adapter
        return context.call_llm(prompt, **kwargs)

    def call_llm_stream(self, prompt: str, **kwargs) -> Generator[str, None, None]:
        """流式调用 LLM（与 call_llm 共用同一本预算账）"""
        if self.llm_adapter is None:
            raise RuntimeError("LLM adapter not initialized")

        context = self.last_workflow_context or self._workflow_context
        context.llm = self.llm_adapter
        return context.call_llm_stream(prompt, **kwargs)

    # ==================== 信息查询 ====================

    def list_active(self) -> Dict[str, List[str]]:
        """列出当前活跃的工具和工作流"""
        return {
            "tools": list(self._tool_instances.keys()),
            "workflows": list(self._workflow_instances.keys())
        }

    def get_tool_definition(self, name: str) -> Optional[Any]:
        """获取工具定义"""
        tool = self._tool_instances.get(name) or self._get_implementation(name, is_tool=True)
        if tool and hasattr(tool, "definition"):
            return tool.definition
        return None

    def get_workflow_definition(self, name: str) -> Optional[Any]:
        """获取工作流定义"""
        workflow = self._workflow_instances.get(name) or self._get_implementation(name, is_tool=False)
        if workflow and hasattr(workflow, "definition"):
            return workflow.definition
        return None

    def validate(self) -> List[str]:
        """验证配置是否完整有效"""
        errors = []

        # 检查 LLM
        if self.llm_adapter is None:
            errors.append("LLM adapter not initialized")

        # 检查工具
        for tool_cfg in self.config.get_enabled_tools():
            impl = self._get_implementation(tool_cfg.name, is_tool=True)
            if impl is None:
                errors.append(f"Tool '{tool_cfg.name}' not found in registry")

        # 检查工作流
        for workflow_cfg in self.config.get_enabled_workflows():
            impl = self._get_implementation(workflow_cfg.name, is_tool=False)
            if impl is None:
                errors.append(f"Workflow '{workflow_cfg.name}' not found in registry")

        return errors


# ==================== 工厂函数 ====================

def create_executor(config: Optional[SystemConfig] = None,
                   registry: Optional[ToolAndWorkflowRegistry] = None,
                   llm_adapter: Optional[BaseLLMAdapter] = None) -> ConfigDrivenExecutor:
    """
    创建配置驱动的执行器

    Args:
        config: 系统配置（默认从文件加载）
        registry: 工具和工作流注册表（默认创建新的）
        llm_adapter: LLM 适配器（默认根据配置创建）

    Returns:
        配置驱动的执行器
    """
    if config is None:
        config = SystemConfig.from_dict({})
        logger.info("Using empty config")

    if registry is None:
        from . import register_all_tools_and_workflows
        registry = ToolAndWorkflowRegistry()
        register_all_tools_and_workflows(registry)
        registry.freeze()

    return ConfigDrivenExecutor(registry, config, llm_adapter)


def create_executor_from_config_file(config_path: str,
                                      registry: Optional[ToolAndWorkflowRegistry] = None) -> ConfigDrivenExecutor:
    """从配置文件创建执行器"""
    config = SystemConfig.from_file(config_path)
    return create_executor(config, registry)
