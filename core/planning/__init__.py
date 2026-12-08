#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Planning：把崩溃调查目标拆成有界、带依赖的步骤，并按 DAG 执行与重规划。

- ``planner.BoundedPlanner``：规则优先的有界拆解（可选 LLM 提议，须过类型校验）。
- ``executor.PlanExecutor``：按 ``depends_on`` 顺序执行、记账、失败上限、重规划。
- ``session.InvestigationPlan``：一次分析的计划会话，接在 ContextEngine 上逐轮对账。
"""

from core.planning.executor import PlanExecutor, request_step_id, step_to_request
from core.planning.planner import BoundedPlanner
from core.planning.session import InvestigationPlan

__all__ = ["BoundedPlanner", "InvestigationPlan", "PlanExecutor", "request_step_id", "step_to_request"]
