"""Agent context-loop orchestration shared by crash analysis workflows."""
from __future__ import annotations

import re
import time
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any, Callable, Dict, List, Optional, Protocol

from core.context.context_engine import ContextEngine, ContextTurn
from core.evaluation.base import EvaluationSubject
from core.reasoning.trace import build_reasoning_trace
from core.evaluation.loop import ACCEPT, REVISE, EvaluationLoopController
from core.evaluation.fix_applyability_gate import (
    build_applyability_revision_feedback,
    should_revise_for_applyability,
)
from core.evaluation.fix_format_completeness import should_revise_for_fix_format
from core.evaluation.toctou_write_completeness import (
    build_write_path_revision_feedback,
    should_revise_for_incomplete_write_fixes,
)

_SOURCE_FENCE_RE = re.compile(
    r"```(?:cpp|c\+\+|objc|objcpp|objective-c|cc|mm|c|h|hpp|java|kt|kotlin|swift|js|ts)\b",
    re.IGNORECASE,
)
_JSON_FIX_EDITS_RE = re.compile(
    r"```json[\s\S]*?\"fix_edits\"[\s\S]*?```", re.IGNORECASE
)


_KNOWLEDGE_FIX_NUDGE = (
    "领域知识指定的行号正文已经在上下文里，不要再请求类声明、构造函数或调用方。"
    "这些函数必须写入「需要修改的函数（必改）」，给出完整函数，"
    "并设置 next_action.kind 为 propose_fix。"
)


def _prompt_has_ready_knowledge_ranges(prompt: str) -> bool:
    """领域知识点名的行窗是否都已经印在提示词里。"""
    from core.context.knowledge_required_context import (
        knowledge_read_ranges,
        ranges_absent_from_prompt,
    )

    if not knowledge_read_ranges(prompt):
        return False
    return not ranges_absent_from_prompt(prompt)


def _reinject_knowledge_reads(context_engine: Any, prompt: str) -> str:
    """终局重写提示词后，把缓存里的领域知识行窗补回去。"""
    from core.context.knowledge_required_context import (
        cached_reads_for,
        inject_resolved_read_ranges,
        ranges_absent_from_prompt,
    )

    missing = ranges_absent_from_prompt(prompt)
    if not missing:
        return prompt
    hits, _pending = cached_reads_for(context_engine, missing)
    if not hits:
        return prompt
    return inject_resolved_read_ranges(prompt, hits)


def _analysis_has_applyable_fix(analysis_text: str) -> bool:
    """判断分析里是否已给出可落盘补丁（权威 JSON 或源码围栏）。"""
    text = str(analysis_text or "")
    if _JSON_FIX_EDITS_RE.search(text):
        return True
    return bool(_SOURCE_FENCE_RE.search(text))


def _fix_recovery_needed(analysis_text: str, turn_obj: ContextTurn) -> bool:
    """模型声称要改码（propose_fix 或 修复代码）却没有可落盘补丁时为真。"""
    next_kind = str((getattr(turn_obj, "next_action", None) or {}).get("kind") or "").strip().lower()
    proposed = next_kind == "propose_fix" or ("修复代码" in str(analysis_text or ""))
    if not proposed:
        return False
    return not _analysis_has_applyable_fix(analysis_text)


def _build_fix_recovery_feedback() -> str:
    """要求模型把修复重发为权威 JSON fix_edits 加每函数围栏。"""
    return (
        "本轮必须给出可落盘补丁，`next_action.kind` 设为 `propose_fix`，并同时输出：\n"
        "(a) 一个独立的 ```json 块，形如 "
        "{\"fix_edits\": [{\"file\": \"源文件名\", \"function_signature\": \"完整函数签名\", "
        "\"replacement_code\": \"完整函数定义\"}]}，作为自动改码的权威来源；\n"
        "(b) 每个要改的函数各用一个独立 ```cpp 围栏，围栏前单独一行写 \"### `文件名`\"。\n"
        "函数体必须完整，签名保持与源码一致，禁止 `...`、`// ...`、`省略`、`其他逻辑保持不变` 等占位。"
    )


def next_kind_of(parsed: Dict[str, Any]) -> str:
    """从解析结果中取 next_action.kind（小写）。"""
    return str((parsed.get("next_action") or {}).get("kind") or "").strip().lower()


def _default_evaluation_controller() -> EvaluationLoopController:
    """默认三层门禁（A 回复结构、B 证据与方案、C 改动记录）。"""
    from core.evaluation.gates import build_default_evaluator

    return EvaluationLoopController(build_default_evaluator())


@dataclass
class ContextLoopConfig:
    max_rounds: int = 1
    max_requests: int = 5
    agent_loop_mode: str = "single"
    # 门禁评估：None 时使用默认三层门禁。门禁失败只占用本循环的轮次，不另起重试。
    evaluation: Optional[EvaluationLoopController] = None
    # 门禁判断依据：崩溃栈函数、确定性诊断的问题类型等。
    gate_context: Dict[str, Any] = field(default_factory=dict)
    # 模型返回原生 tool_calls 时，是否合并进本轮 context_requests。
    function_calling: bool = False
    fast_apply: bool = False
    repair_reserve: int = 0


@dataclass
class ContextLoopResult:
    analysis_text: str
    prompt_used: str
    rounds: List[Dict[str, Any]] = field(default_factory=list)
    last_response: Any = None
    structured_analysis: Optional[Dict[str, Any]] = None
    context_session: Optional[Dict[str, Any]] = None
    termination_reason: Optional[str] = None
    repo_map: Optional[Dict[str, Any]] = None
    evaluation: Optional[Dict[str, Any]] = None


class ContextLoopHooks(Protocol):
    def call_llm(self, prompt: str, *, round_index: int) -> tuple[Any, str]: ...

    def on_evidence(self, resolved_context: List[Dict[str, Any]], *, round_index: int) -> None: ...

    def around_resolve(self, round_index: int) -> Any: ...

    def on_round_complete(self, round_index: int, round_payload: Dict[str, Any]) -> None: ...


def _noop_round_complete(_round_index: int, _payload: Dict[str, Any]) -> None:
    return None


def _render_subagent_reports(reports: List[Dict[str, Any]]) -> str:
    """把子 Agent 的结构化结论渲染成续轮证据块（保留原始来源）。"""
    lines = ["## 子 Agent 调查结论"]
    for item in reports:
        agent = str(item.get("agent") or "unknown")
        status = str(item.get("status") or "")
        lines.append(f"\n### {agent}（{status}，可信度 {item.get('confidence') or 'low'}）")
        if item.get("summary"):
            lines.append(str(item["summary"]))
        for evidence in item.get("evidence") or []:
            grade = evidence.get("grade") or "unverified"
            ref = evidence.get("ref") or "-"
            lines.append(f"- [{grade}] {evidence.get('source') or ''} {ref}：{evidence.get('detail') or ''}")
        for hypothesis in item.get("hypotheses") or []:
            lines.append(f"- 假设 {hypothesis.get('hypothesis_id')}：{hypothesis.get('statement')}"
                         f"（{hypothesis.get('confidence')}）")
        for missing in item.get("missing_context") or []:
            lines.append(f"- 缺失 {missing.get('kind')}：{missing.get('detail')}"
                         f" → {missing.get('suggestion') or ''}")
        for conflict in item.get("contradictions") or []:
            lines.append(f"- 冲突 {conflict.get('kind')}：{conflict.get('detail')}")
        for tip in item.get("guidance") or []:
            lines.append(f"- 材料建议：{tip}")
    return "\n".join(lines) + "\n"


@dataclass
class CallableContextLoopHooks:
    call_llm: Callable[..., tuple[Any, str]]
    on_evidence: Callable[[List[Dict[str, Any]], int], None]
    around_resolve: Callable[[int], Any]
    on_round_complete: Callable[[int, Dict[str, Any]], None] = field(default=_noop_round_complete)
    #: 可选：按本轮请求派发子 Agent，返回 AgentReport 字典列表。
    on_subagents: Optional[Callable[..., List[Dict[str, Any]]]] = None

    def __call__(self) -> ContextLoopHooks:
        return self


def run_agent_context_loop(
    *,
    config: ContextLoopConfig,
    hooks: ContextLoopHooks,
    initial_prompt: str,
    trace: Any = None,
    context_engine: ContextEngine,
) -> ContextLoopResult:
    """Run the bounded analyze loop; ContextEngine owns all per-turn context state."""
    context_engine.session.mode = config.agent_loop_mode

    max_rounds = max(1, int(config.max_rounds or 1))
    #: 连续多少轮没有新增证据就停止；默认 2。
    started_at = time.monotonic()
    max_empty_evidence_rounds = max(
        1, int(getattr(config, "max_empty_evidence_rounds", 2) or 2)
    )
    stable_prompt = str(initial_prompt or "")
    next_prompt = (
        context_engine.build_prompt(stable_prompt)
        if config.agent_loop_mode == "context_loop"
        else stable_prompt
    )
    if config.agent_loop_mode == "context_loop":
        try:
            from core.context.knowledge_required_context import (
                prefetch_knowledge_read_ranges,
                prefetch_missing_knowledge_functions,
            )

            next_prompt = prefetch_knowledge_read_ranges(context_engine, next_prompt)
            next_prompt = prefetch_missing_knowledge_functions(
                context_engine,
                stable_prompt=stable_prompt,
                assembled_prompt=next_prompt,
            )
        except Exception as exc:
            import logging

            logging.getLogger(__name__).info("knowledge prefetch skipped: %s", exc)
    force_final_reason: Optional[str] = None
    previous_analysis = ""
    last_nonempty_analysis = ""
    last_prompt_used = stable_prompt
    last_response: Any = None
    knowledge_revision_used = False
    knowledge_read_revision_used = False
    controller = config.evaluation or _default_evaluation_controller()
    gate_stopped = False
    gate_context = dict(config.gate_context or {})
    #: 子 Agent 的待注入结论：下一轮开头并进提示词。
    pending_subagent_reports: List[Dict[str, Any]] = []
    if not gate_context.get("stack_symbols"):
        anchors = context_engine.session.repo_map.get("investigation_anchors") or {}
        gate_context["stack_symbols"] = list(anchors.get("stack_symbols") or [])

    def _schedule_revision(
        round_index: int,
        turn_obj: ContextTurn,
        *,
        kind: str,
        source: str,
        feedback: str,
        trace_event: str,
        extra_trace: Optional[Dict[str, Any]] = None,
    ) -> None:
        """将反馈写入 evidence_delta 并续一轮。"""
        nonlocal next_prompt, force_final_reason
        context_engine.add_turn(turn_obj)
        hooks.on_round_complete(round_index, turn_obj.to_dict())
        evidence_delta = [
            {
                "kind": kind,
                "content": feedback,
                "source": source,
                "round": round_index + 1,
            }
        ]
        # 下一轮是最后一轮时直接标记终局，避免循环开头重建 prompt 丢掉这份反馈。
        force_final_reason = "max_rounds" if round_index + 1 >= max_rounds - 1 else None
        next_prompt = context_engine.build_prompt(
            stable_prompt,
            evidence_delta=evidence_delta,
            is_final_round=(round_index + 1 >= max_rounds - 1),
            early_final_reason=("max_rounds" if round_index + 1 >= max_rounds - 1 else None),
            prior_analysis=previous_analysis,
        )
        if trace is not None:
            payload = {
                "kind": "agent",
                "name": "context_loop",
                "status": "continue",
                "round_index": round_index,
            }
            if extra_trace:
                payload.update(extra_trace)
            trace.emit(trace_event, **payload)

    def _try_knowledge_read_revision(
        round_index: int,
        analysis_text: str,
        turn_obj: ContextTurn,
    ) -> bool:
        """领域知识指定的行窗还不在当前提示词里时，读完再给一轮。"""
        nonlocal knowledge_read_revision_used, next_prompt, force_final_reason
        del analysis_text
        if knowledge_read_revision_used or config.agent_loop_mode != "context_loop":
            return False
        if round_index >= max_rounds - 1:
            return False
        from core.context.knowledge_required_context import (
            build_read_range_requests,
            cached_reads_for,
            inject_resolved_read_ranges,
            ranges_absent_from_prompt,
            remember_knowledge_reads,
        )

        current = str(last_prompt_used or next_prompt)
        missing = ranges_absent_from_prompt(current)
        if not missing:
            return False
        hits, pending = cached_reads_for(context_engine, missing)
        resolved = list(hits)
        if pending:
            fetched = context_engine.resolve_requests(
                build_read_range_requests(pending),
                round_index=round_index + 1,
            )
            remember_knowledge_reads(context_engine, fetched)
            resolved.extend(fetched)
        injected = inject_resolved_read_ranges(current, resolved)
        knowledge_read_revision_used = True
        if injected == current:
            return False
        context_engine.add_turn(turn_obj)
        hooks.on_round_complete(round_index, turn_obj.to_dict())
        # 最后一轮开头会在 force_final_reason 为空时重写提示词，把刚补上的正文丢掉。
        force_final_reason = "knowledge_read"
        next_prompt = (
            injected.rstrip()
            + "\n\n## 系统续轮\n"
            + "已按领域知识的行号补齐正文。"
            + "这些函数必须写入「需要修改的函数（必改）」，给出完整函数，"
            + "并设置 next_action.kind 为 propose_fix。\n"
        )
        if trace is not None:
            trace.emit(
                "agent.knowledge_read_revision",
                kind="agent",
                name="context_loop",
                status="continue",
                round_index=round_index,
                missing_files=[str(item.get("file") or "") for item in missing[:8]],
            )
        return True

    def _try_knowledge_function_revision(
        round_index: int,
        analysis_text: str,
        turn_obj: ContextTurn,
    ) -> bool:
        """首轮仍缺领域知识点名的栈函数体时，强制补齐后再终局。"""
        nonlocal knowledge_revision_used, next_prompt, force_final_reason
        del analysis_text
        if knowledge_revision_used or config.agent_loop_mode != "context_loop":
            return False
        if round_index >= max_rounds - 1:
            return False
        from core.context.knowledge_required_context import (
            build_prefetch_requests,
            inject_resolved_function_sources,
            missing_knowledge_stack_functions,
        )

        missing = missing_knowledge_stack_functions(str(last_prompt_used or next_prompt))
        if not missing:
            return False
        resolved = context_engine.resolve_requests(
            build_prefetch_requests(missing),
            round_index=round_index + 1,
        )
        injected = inject_resolved_function_sources(str(last_prompt_used or next_prompt), resolved)
        if injected == str(last_prompt_used or next_prompt):
            return False
        knowledge_revision_used = True
        context_engine.add_turn(turn_obj)
        hooks.on_round_complete(round_index, turn_obj.to_dict())
        force_final_reason = None
        names = "、".join(missing)
        next_prompt = (
            injected.rstrip()
            + "\n\n## 系统续轮\n"
            + f"已补齐领域知识点名的栈函数：{names}。"
            + "请把这些函数一并写入必改，不要只写进需人工处理。\n"
        )
        if trace is not None:
            trace.emit(
                "agent.knowledge_function_revision",
                kind="agent",
                name="context_loop",
                status="continue",
                round_index=round_index,
                missing_signatures=list(missing)[:8],
            )
        return True

    def _gate_round(round_index: int, analysis_text: str, turn_obj: ContextTurn, next_kind: str) -> bool:
        """模型想结束时先过门禁；可修正的失败作为反馈续一轮，返回是否已续轮。"""
        nonlocal gate_stopped
        if _try_knowledge_read_revision(round_index, analysis_text, turn_obj):
            return True
        if _try_knowledge_function_revision(round_index, analysis_text, turn_obj):
            return True
        from core.reasoning.agent_output_parser import parse_analysis_report

        report, _ = parse_analysis_report(analysis_text)
        subject = EvaluationSubject(
            analysis_text=analysis_text,
            round_index=round_index,
            next_action_kind=next_kind,
            apply_ai_fixes=bool(getattr(context_engine, "apply_ai_fixes", False)),
            # 续轮 prompt 会折叠源码，门禁同时看首轮原文，避免把已有成员误判为臆造。
            prompt=stable_prompt + "\n" + str(last_prompt_used or ""),
            structured=report.to_dict() if report is not None else None,
            code_context=getattr(context_engine, "code_context", None),
            code_roots=list(getattr(context_engine, "code_roots", None) or []),
            stack_symbols=list(gate_context.get("stack_symbols") or []),
            problem_types=list(gate_context.get("problem_types") or []),
            evidence_tiers=dict(gate_context.get("evidence_tiers") or {}),
        )
        can_continue = config.agent_loop_mode == "context_loop"
        rounds_left = (max_rounds - 1 - round_index) if can_continue else 0
        verdict = controller.evaluate(subject, rounds_left=rounds_left)
        context_engine.session.evaluation = controller.summary()
        #: 多假设门禁：竞争假设未排除或未标未验证时先续一轮。
        from core.reasoning.hypothesis_readiness import evaluate_hypothesis_readiness

        hypothesis_gate = evaluate_hypothesis_readiness(
            analysis=analysis_text,
            investigation_state={
                "hypotheses": list(getattr(context_engine.session, "hypotheses", []) or []),
                "focus_hypothesis_id": (
                    (context_engine.session.focus_chain[-1] if context_engine.session.focus_chain else {})
                    or {}
                ).get("focus_hypothesis_id", ""),
            },
        )
        #: 验证失败作为证据回灌：记录到假设并回到 inspect 续轮。
        from core.programming.verification_provider import IterationPolicy
        from core.reasoning.verification_feedback import outcome_to_observation, should_continue

        verification = getattr(context_engine.session, "verification_outcome", None)
        if verification is not None:
            context_engine.ingest_observation(
                outcome_to_observation(verification, round_index=round_index),
                round_index=round_index,
            )
            policy = getattr(context_engine.session, "iteration_policy", None) or IterationPolicy()
            context_engine.session.iteration_policy = policy
            if should_continue(policy, verification) and rounds_left > 0 and verdict.action == ACCEPT:
                verdict = SimpleNamespace(
                    action=REVISE,
                    reason="verification_failed",
                    result=verdict.result,
                )
        if verdict.action == ACCEPT and hypothesis_gate["unresolved"] and rounds_left > 0:
            verdict = SimpleNamespace(
                action=REVISE,
                reason="hypothesis_not_resolved",
                result=verdict.result,
            )
        if trace is not None:
            trace.emit(
                "evaluation.gate",
                kind="evaluation",
                name="gates",
                status=verdict.action,
                round_index=round_index,
                reason=verdict.reason,
                failed_gates=[item.gate for item in verdict.result.failures],
                score=verdict.result.score,
            )
        if verdict.action == ACCEPT:
            return False
        if verdict.action == REVISE:
            _schedule_revision(
                round_index,
                turn_obj,
                kind="gate_revision",
                source="evaluation_gates",
                feedback=verdict.result.feedback(),
                trace_event="agent.gate_revision",
                extra_trace={"failed_gates": [item.gate for item in verdict.result.failures]},
            )
            return True
        gate_stopped = True
        return False

    for round_index in range(max_rounds):
        if trace is not None:
            trace.stage = "analyze"
            trace.emit(
                "analyze.round",
                kind="stage",
                name="analyze",
                status="running",
                round_index=round_index,
            )

        is_last_slot = round_index >= max_rounds - 1
        budget = getattr(trace, "budget", None)
        review_slot = bool(budget and budget.max_llm_calls > 0
                           and budget.max_llm_calls - budget.llm_calls <= 1 + config.repair_reserve)
        if config.agent_loop_mode == "context_loop" and (is_last_slot or review_slot) and force_final_reason is None:
            force_final_reason = "llm_review_reserve" if review_slot and not is_last_slot else "max_rounds"
            rebuilt = context_engine.build_prompt(
                stable_prompt,
                is_final_round=True,
                early_final_reason=force_final_reason,
                prior_analysis=previous_analysis,
            )
            next_prompt = _reinject_knowledge_reads(context_engine, rebuilt)
            if _prompt_has_ready_knowledge_ranges(next_prompt):
                next_prompt = next_prompt.rstrip() + "\n\n## 系统续轮\n" + _KNOWLEDGE_FIX_NUDGE + "\n"
        if getattr(hooks, "on_subagents", None) is not None or pending_subagent_reports:
            # 异步子 Agent（知识定向挖掘）可能在两轮之间命中，一并取回。
            subagent_hook = getattr(hooks, "on_subagents", None)
            drain = getattr(subagent_hook, "drain", None) if subagent_hook is not None else None
            if drain is not None:
                try:
                    async_reports = drain() or []
                except Exception:  # noqa: BLE001 - 回流失败不影响本轮
                    async_reports = []
                if async_reports:
                    pending_subagent_reports.extend(async_reports)
                    context_engine.session.stats["subagent_reports"] = int(
                        context_engine.session.stats.get("subagent_reports", 0)
                    ) + len(async_reports)
            if pending_subagent_reports:
                next_prompt = next_prompt.rstrip() + "\n\n" + _render_subagent_reports(
                    pending_subagent_reports)
                pending_subagent_reports = []
        if getattr(context_engine, "prompt_capacity_exceeded", False):
            turn = ContextTurn(
                round_index=round_index,
                kind="error",
                prompt=next_prompt,
                termination_reason="prompt_capacity_exceeded",
            )
            context_engine.add_turn(turn)
            context_engine.finish("prompt_capacity_exceeded", degraded=True)
            hooks.on_round_complete(round_index, turn.to_dict())
            break
        try:
            response, prompt_used = hooks.call_llm(next_prompt, round_index=round_index)
            context_engine.session.stats["llm_calls"] = int(
                context_engine.session.stats.get("llm_calls", 0)
            ) + 1
            context_engine.session.stats["prompt_chars"] = int(
                context_engine.session.stats.get("prompt_chars", 0)
            ) + len(str(prompt_used or ""))
            # 用量就在响应对象上；循环层之前把它丢了，这里补回来。
            usage = getattr(response, "usage", None)
            if not isinstance(usage, dict):
                usage = usage.to_dict() if hasattr(usage, "to_dict") else {}
            for key, stat in (
                ("prompt_tokens", "prompt_tokens"),
                ("completion_tokens", "completion_tokens"),
                ("total_tokens", "total_tokens"),
            ):
                value = int(usage.get(key) or 0)
                if value:
                    context_engine.session.stats[stat] = int(
                        context_engine.session.stats.get(stat, 0)
                    ) + value
        except Exception as exc:
            reason = "llm_budget_exhausted" if "budget exceeded" in str(exc).lower() else "llm_error"
            turn = ContextTurn(
                round_index=round_index,
                kind="error",
                prompt=next_prompt,
                decision={"error": str(exc)},
                termination_reason=reason,
            )
            context_engine.add_turn(turn)
            context_engine.finish(reason, degraded=True)
            hooks.on_round_complete(round_index, turn.to_dict())
            if trace is not None:
                trace.emit(
                    "agent.context_loop_terminated",
                    kind="agent",
                    name="context_loop",
                    status="failed",
                    round_index=round_index,
                    termination_reason=reason,
                    error=str(exc),
                )
            raise

        previous_analysis = str(getattr(response, "content", "") or "")
        if config.fast_apply:
            if budget is not None and budget.max_llm_calls > 0:
                # Transport failover used a real call, not another loop turn.
                # Apply the new ceiling before gates or retrieval schedule work.
                slots = max(0, budget.max_llm_calls - budget.llm_calls - config.repair_reserve)
                max_rounds = min(max_rounds, round_index + 1 + slots)
            if not previous_analysis.strip() and not getattr(response, "tool_calls", None):
                # No useful text: recover a prior report now. With no report
                # yet allow at most one final, feedback-bearing turn.
                max_rounds = min(max_rounds, round_index + (1 if last_nonempty_analysis else 2))
            is_last_slot = round_index >= max_rounds - 1
            if is_last_slot and config.agent_loop_mode == "context_loop":
                force_final_reason = force_final_reason or "max_rounds"
        if previous_analysis.strip():
            last_nonempty_analysis = previous_analysis
        last_response = response
        last_prompt_used = prompt_used
        parsed = context_engine.parse_decision(previous_analysis)
        if config.function_calling:
            parsed = context_engine.merge_tool_call_requests(parsed, getattr(response, "tool_calls", None))
        requests = list(parsed.get("context_requests") or [])
        #: 跨线程结论缺少线程与锁证据时，强制补查而不是接受结论。
        from core.reasoning.thread_claim_readiness import evaluate_thread_claim_readiness

        claim_gate = evaluate_thread_claim_readiness(
            analysis=previous_analysis,
            resolved_context=list(context_engine.ledger.entries()),
        )
        if claim_gate["required_requests"]:
            known = {
                (str(item.get("type") or ""), str(item.get("symbol") or ""))
                for item in requests
            }
            for extra in claim_gate["required_requests"]:
                key = (str(extra.get("type") or ""), str(extra.get("symbol") or ""))
                if key not in known:
                    requests.append(extra)
                    known.add(key)
        invalid_requests = list(parsed.get("invalid_context_requests") or [])
        context_engine.record_invalid_requests(invalid_requests, round_index=round_index)
        #: Derive uniform ActionRequest list for Runtime dispatch.
        from core.planning.executor import step_to_action
        from domain import PlanStep

        action_requests: List[Dict[str, Any]] = []
        for req in requests:
            req_type = str(req.get("type") or "")
            symbol = str(req.get("symbol") or req.get("file") or "")
            kind_map = {
                "function": "locate", "callers": "find_callers",
                "references": "find_references", "field": "inspect_field",
                "grep": "inspect_tests", "read_file": "read_candidate",
            }
            kind = kind_map.get(req_type)
            if kind is None:
                continue
            step = PlanStep(kind, symbol, str(req.get("reason") or ""))
            action = step_to_action(step)
            if action is not None:
                action_requests.append(action.to_dict())
        #: 主 Agent 按需派发子 Agent；结论作为下一轮证据注入，不改变本轮控制流。
        subagent_hook = getattr(hooks, "on_subagents", None)
        if subagent_hook is not None and not is_last_slot and force_final_reason is None:
            task_payload = {
                "task_id": f"round_{round_index}",
                "goal": str(gate_context.get("goal") or "crash root cause analysis"),
                "symbols": list(dict.fromkeys(
                    [str(item.get("symbol")) for item in requests if item.get("symbol")]
                    + list(gate_context.get("stack_symbols") or []))),
                "crash": dict(context_engine.session.crash_info or {}),
                "context": {
                    "parse_result": gate_context.get("parse_result") or {},
                    "raw_log": gate_context.get("raw_log") or "",
                    "evidence_review_llm": gate_context.get("evidence_review_llm", True),
                    "requests": [dict(item) for item in requests],
                    "hypotheses": [dict(item) for item in parsed.get("hypotheses") or []],
                    "fix_proposed": next_kind_of(parsed) == "propose_fix",
                },
            }
            try:
                produced = subagent_hook(task_payload, round_index=round_index) or []
            except Exception as exc:  # noqa: BLE001 - 子 Agent 失败不打断主链路
                import logging

                logging.getLogger(__name__).warning("subagent dispatch failed: %s", exc)
                produced = []
            if produced:
                pending_subagent_reports.extend(dict(item) for item in produced)
                stats = context_engine.session.stats
                stats["subagent_reports"] = int(stats.get("subagent_reports", 0)) + len(produced)
                stats["subagent_calls"] = int(stats.get("subagent_calls", 0)) + len(produced)
                last = (getattr(subagent_hook, "state", None) or {}).get("last") or {}
                if last.get("stop_reason"):
                    stats["subagent_stop_reason"] = str(last["stop_reason"])
                    if last["stop_reason"] in {"enough_evidence", "contradiction"}:
                        # Stop investigation, not adjudication: consume reports
                        # in one final main-model review before ending the loop.
                        force_final_reason = str(last["stop_reason"])
                        next_prompt = context_engine.build_prompt(
                            stable_prompt, is_final_round=True,
                            early_final_reason=force_final_reason,
                            prior_analysis=previous_analysis)
                        review_turn = ContextTurn(
                            round_index=round_index, kind="followup", prompt=prompt_used,
                            analysis=previous_analysis)
                        context_engine.add_turn(review_turn)
                        hooks.on_round_complete(round_index, review_turn.to_dict())
                        continue
                tokens = int((last.get("budget") or {}).get("total_tokens") or 0)
                if tokens:
                    stats["subagent_tokens"] = int(stats.get("subagent_tokens", 0)) + tokens
                if trace is not None:
                    trace.emit(
                        "agent.subagents_dispatched",
                        kind="agent",
                        name="context_loop",
                        round_index=round_index,
                        report_count=len(produced),
                    )
        turn = ContextTurn(
            round_index=round_index,
            kind="final" if force_final_reason else ("initial" if round_index == 0 else "followup"),
            prompt=prompt_used,
            analysis=previous_analysis,
            decision={
                "agent_can_fetch_more": bool(parsed.get("agent_can_fetch_more")),
                "requested_more": bool(parsed.get("requested_more")),
                "has_control_contract": bool(parsed.get("has_control_contract")),
            },
            context_requests=requests,
            invalid_context_requests=invalid_requests,
            hypotheses=list(parsed.get("hypotheses") or []),
            next_action=dict(parsed.get("next_action") or {}),
            action_requests=action_requests,
        )
        context_engine.update_investigation(parsed, round_index=round_index)

        if trace is not None:
            trace.emit(
                "agent.context_requests_parsed",
                kind="agent",
                name="context_loop",
                round_index=round_index,
                request_count=len(requests),
                invalid_count=len(invalid_requests),
            )
            if parsed.get("degraded") or invalid_requests:
                trace.emit(
                    "agent.schema_degraded",
                    kind="agent",
                    name="context_loop",
                    status="degraded",
                    round_index=round_index,
                    invalid_count=len(invalid_requests),
                    termination_reason="invalid_schema",
                )

        if force_final_reason is not None:
            gated_text = previous_analysis if previous_analysis.strip() else last_nonempty_analysis
            if _gate_round(round_index, gated_text, turn, next_kind_of(parsed)):
                continue
            context_engine.add_turn(turn)
            finish_reason = force_final_reason
            if finish_reason == "knowledge_read":
                finish_reason = "model_final"
            elif finish_reason == "all_requests_blocked_review":
                finish_reason = "all_requests_blocked"
            if config.fast_apply and finish_reason in {"enough_evidence", "contradiction", "llm_review_reserve"}:
                # These are prompt reasons, not public termination statuses.
                finish_reason = "model_final"
            degraded = force_final_reason == "invalid_schema" or gate_stopped
            if not previous_analysis.strip() and last_nonempty_analysis.strip():
                # 终局轮正文为空（思考耗尽输出预算）时沿用最近一轮分析，修复阶段再补全代码。
                previous_analysis = last_nonempty_analysis
                finish_reason = "model_final"
                degraded = True
                if trace is not None:
                    trace.emit(
                        "agent.empty_final_fallback",
                        kind="agent",
                        name="context_loop",
                        status="degraded",
                        round_index=round_index,
                        fallback_chars=len(previous_analysis),
                    )
            elif config.fast_apply and not previous_analysis.strip():
                finish_reason = "llm_error"
                turn.decision["error"] = "analysis response contained no text"
                degraded = True
            elif (
                force_final_reason == "invalid_schema"
                and not bool(parsed.get("requested_more"))
                and previous_analysis.strip()
            ):
                # 终局正文已写出、只是控制 JSON 缺失或被截断时，不因 invalid_schema 拦住修复。
                finish_reason = "model_final"
                degraded = True
            context_engine.finish(finish_reason, degraded=degraded or gate_stopped)
            hooks.on_round_complete(round_index, turn.to_dict())
            break

        next_action = dict(parsed.get("next_action") or {})
        next_kind = str(next_action.get("kind") or "").strip().lower()
        if config.agent_loop_mode == "context_loop" and next_kind == "propose_fix" and not is_last_slot:
            if _gate_round(round_index, previous_analysis, turn, next_kind):
                continue
            context_engine.add_turn(turn)
            context_engine.finish("ready_to_fix", degraded=gate_stopped)
            hooks.on_round_complete(round_index, turn.to_dict())
            break
        if config.agent_loop_mode == "context_loop" and next_kind in {"final", "insufficient_evidence"}:
            # 证据不足属于输入问题，续轮也补不上，不进门禁、不占轮次。
            if next_kind == "final" and _gate_round(round_index, previous_analysis, turn, next_kind):
                continue
            context_engine.add_turn(turn)
            termination = "insufficient_evidence" if next_kind == "insufficient_evidence" else "model_final"
            context_engine.finish(termination, degraded=bool(parsed.get("degraded")) or gate_stopped)
            hooks.on_round_complete(round_index, turn.to_dict())
            break

        if config.agent_loop_mode != "context_loop":
            _gate_round(round_index, previous_analysis, turn, next_kind)
            context_engine.add_turn(turn)
            context_engine.finish("model_final", degraded=gate_stopped)
            hooks.on_round_complete(round_index, turn.to_dict())
            break

        requested_more = bool(parsed.get("requested_more"))
        if parsed.get("degraded") and not parsed.get("has_control_contract") and not requests:
            # 控制契约解析失败时仍先过门禁，避免 TOCTOU 只交读侧就强制终局。
            if _gate_round(round_index, previous_analysis, turn, next_kind):
                continue
            context_engine.add_turn(turn)
            hooks.on_round_complete(round_index, turn.to_dict())
            if gate_stopped or round_index + 1 >= max_rounds:
                context_engine.finish("invalid_schema", degraded=True)
                break
            force_final_reason = "invalid_schema"
            next_prompt = context_engine.build_prompt(
                stable_prompt,
                is_final_round=True,
                early_final_reason="invalid_schema",
                prior_analysis=previous_analysis or last_nonempty_analysis,
            )
            continue
        if not requested_more:
            if _gate_round(round_index, previous_analysis, turn, next_kind):
                continue
            context_engine.add_turn(turn)
            context_engine.finish("model_final", degraded=bool(parsed.get("degraded")) or gate_stopped)
            hooks.on_round_complete(round_index, turn.to_dict())
            break

        if not requests:
            if _gate_round(round_index, previous_analysis, turn, next_kind):
                continue
            context_engine.add_turn(turn)
            hooks.on_round_complete(round_index, turn.to_dict())
            if gate_stopped or round_index + 1 >= max_rounds:
                context_engine.finish("invalid_schema", degraded=True)
                break
            force_final_reason = "invalid_schema"
            next_prompt = context_engine.build_prompt(
                stable_prompt,
                is_final_round=True,
                early_final_reason="invalid_schema",
                prior_analysis=previous_analysis or last_nonempty_analysis,
            )
            continue

        # 知识行窗已经齐了就停止补上下文，避免最后一轮重写提示词时丢掉正文。
        if _prompt_has_ready_knowledge_ranges(str(last_prompt_used or next_prompt)):
            context_engine.add_turn(turn)
            hooks.on_round_complete(round_index, turn.to_dict())
            force_final_reason = "knowledge_read"
            next_prompt = (
                str(last_prompt_used or next_prompt).rstrip()
                + "\n\n## 系统续轮\n"
                + _KNOWLEDGE_FIX_NUDGE
                + "\n"
            )
            if trace is not None:
                trace.emit(
                    "agent.knowledge_read_stop_fetch",
                    kind="agent",
                    name="context_loop",
                    status="continue",
                    round_index=round_index,
                )
            continue

        with hooks.around_resolve(round_index + 1):
            resolved_context = context_engine.resolve_requests(requests, round_index=round_index)
        turn.resolved_context = resolved_context
        context_engine.update_investigation(parsed, round_index=round_index, resolved=resolved_context)

        if trace is not None:
            trace.emit(
                "agent.context_resolved",
                kind="agent",
                name="context_loop",
                round_index=round_index,
                requested_count=len(requests),
                success_count=sum(1 for x in resolved_context if isinstance(x, dict) and x.get("success")),
                failed_count=sum(1 for x in resolved_context if isinstance(x, dict) and not x.get("success")),
            )
        hooks.on_evidence(resolved_context, round_index + 1)
        evidence_delta = context_engine.evidence_delta(resolved_context, round_index=round_index + 1)
        turn.evidence_delta = evidence_delta
        pre_round_add_res = context_engine.build_pre_round_add_res(
            source_round=round_index,
            target_round=round_index + 1,
            resolved_context=resolved_context,
        )
        turn.pre_round_add_res = pre_round_add_res
        has_success = any(bool(x.get("success")) for x in resolved_context if isinstance(x, dict))
        context_engine.add_turn(turn)
        hooks.on_round_complete(round_index, turn.to_dict())
        # 本轮请求的源码一个都没定位到时：fast 档禁用全库 rg 会常态出现，
        # 不直接结束，而是提示模型「用已有信息继续分析并尽量给修复」，避免=不改码。
        if not has_success:
            if config.fast_apply and round_index + 1 < max_rounds:
                # The existing final-round contract says what could not be
                # fetched and asks for a conclusion from the available evidence.
                max_rounds = round_index + 2
                force_final_reason = "all_requests_blocked"
                next_prompt = context_engine.build_prompt(
                    stable_prompt, evidence_delta=evidence_delta, is_final_round=True,
                    early_final_reason=force_final_reason, prior_analysis=previous_analysis)
                continue
            if pending_subagent_reports and round_index + 1 < max_rounds:
                force_final_reason = "all_requests_blocked_review"
                next_prompt = context_engine.build_prompt(
                    stable_prompt, evidence_delta=evidence_delta, is_final_round=True,
                    early_final_reason=force_final_reason, prior_analysis=previous_analysis)
                continue
            context_engine.finish("all_requests_blocked", degraded=True)
            break
        # 连续多轮没有新增证据说明继续检索收益为零，直接停止而不是耗尽轮数。
        empty_streak = 0 if evidence_delta else int(
            context_engine.session.stats.get("empty_evidence_streak", 0)
        ) + 1
        context_engine.session.stats["empty_evidence_streak"] = empty_streak
        if empty_streak >= max_empty_evidence_rounds:
            context_engine.finish("no_new_evidence", degraded=True)
            break
        if round_index + 1 >= max_rounds - 1:
            force_final_reason = "max_rounds"
        next_prompt = context_engine.build_prompt(
            stable_prompt,
            evidence_delta=evidence_delta,
            is_final_round=force_final_reason is not None,
            early_final_reason=force_final_reason,
            prior_analysis=previous_analysis,
        )

    if context_engine.session.status == "running":
        context_engine.finish("max_rounds")

    context_engine.session.stats["elapsed_ms"] = int((time.monotonic() - started_at) * 1000)
    rounds = [turn.to_dict() for turn in context_engine.session.turns]
    evaluation = controller.summary(final=True)
    context_engine.session.evaluation = evaluation
    context_engine.session.reasoning_trace = build_reasoning_trace(rounds, evaluation)
    from core.reasoning.agent_output_parser import parse_analysis_report

    structured: Optional[Dict[str, Any]] = None
    report, report_error = parse_analysis_report(previous_analysis)
    if report is not None:
        structured = report.to_dict()
    elif report_error and trace is not None:
        trace.emit(
            "schema_violation",
            kind="agent",
            name="analysis_report",
            status="degraded",
            error=report_error,
        )
    return ContextLoopResult(
        previous_analysis,
        last_prompt_used,
        rounds,
        last_response,
        structured,
        context_engine.session.to_dict(),
        context_engine.session.termination_reason,
        context_engine.session.repo_map,
        evaluation,
    )
