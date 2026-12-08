"""Analyze-stage LLM invocation, routing, retry, and prompt-size handling."""
from __future__ import annotations

import logging
import os
import re
import sys
import time
from typing import Any, Dict, List, Optional, Tuple

from cli.phase_spinner import PhaseSpinner
from core.reasoning.fast_apply_policy import fast_apply


logger = logging.getLogger(__name__)


# 七段报告加修复代码大约 6k～8k token。配置里的 4096 会判成截断，
# 旧逻辑再降到 2048 后第三次才放行，同一份提示被完整生成三遍。
ANALYSIS_OUTPUT_TOKEN_FLOOR = 12288
ANALYSIS_OUTPUT_TOKEN_RAISE = 16384
# 思考型模型的思考与正文共用 max_tokens；网关报 max_tokens 截断时直接升到这一档。
ANALYSIS_OUTPUT_TOKEN_CEILING = 32000
_TRUNCATED_STOP_REASONS = frozenset({"max_tokens", "length"})
_COMPLETE_STOP_REASONS = frozenset({"end_turn", "stop", "stop_sequence"})
_previous_prompt_chars: Optional[int] = None


def format_llm_send_line(
    round_index: int,
    char_count: int,
    previous_chars: Optional[int],
) -> str:
    """发送前的容量行。第一轮不带环比，之后带相对上一轮的百分比。"""
    chars = max(0, int(char_count or 0))
    approx_tokens = chars // 4
    line = (
        f"[llm] 第{int(round_index) + 1}轮发送 {chars:,} 字"
        f"（约 {approx_tokens:,} token）"
    )
    if previous_chars is not None and int(previous_chars) > 0:
        delta = int(round((chars - int(previous_chars)) * 100 / int(previous_chars)))
        sign = "+" if delta > 0 else ""
        line += f"，较上一轮 {sign}{delta}%"
    return line


def _short_failure(cause: str) -> str:
    """把失败原因压成一行，避免网关正文刷屏。"""
    short = " ".join(str(cause or "").split())
    if len(short) > 80:
        return short[:79] + "…"
    return short or "调用失败"


def announce_llm_same_model_retry(model: str, cause: str) -> None:
    """同一模型的瞬时失败先重试一次。"""
    print(
        f"[llm] {model or '当前模型'} 调用失败，同模型重试一次（{_short_failure(cause)}）",
        file=sys.stderr,
        flush=True,
    )


def announce_llm_failover(previous_model: str, next_model: str, cause: str) -> None:
    """切换到下一个模型时打一行，方便从服务日志里看到路由。"""
    print(
        f"[llm] {previous_model or '当前模型'} 调用失败，改用 {next_model}（{_short_failure(cause)}）",
        file=sys.stderr,
        flush=True,
    )


def active_model_name(context: Any, router_state: Any) -> str:
    """当前这次调用实际使用的模型名。"""
    selected = getattr(router_state, "selected", None)
    model = str(getattr(selected, "model", "") or "").strip()
    if model:
        return model
    return str(getattr(getattr(context, "llm", None), "model", "") or "").strip()


def gateway_failure_from_response(response: Any) -> str:
    """成功响应里如果只剩网关过载文案，把它当成调用失败。"""
    from core.orchestration.llm.llm_router import gateway_error_text

    return gateway_error_text(str(getattr(response, "content", "") or ""))


_COOLING_MARKERS = (
    "refusal brake",
    "cooling down",
    "风控",
)


def should_failover_model_immediately(cause: str) -> bool:
    """超时/冷却直接换模型；调整输出长度不能解决连接或读取超时。"""
    text = str(cause or "")
    lowered = text.lower()
    return any(marker in text or marker in lowered for marker in (*_COOLING_MARKERS, "timeout", "timed out", "超时"))


def should_retry_same_model(cause: str, retries_left: int) -> bool:
    """过载和 5xx 先重试一次；超时和冷却不重复等待同一模型。"""
    from core.orchestration.llm.llm_router import classify_llm_failure

    if should_failover_model_immediately(cause):
        return False
    return int(retries_left or 0) > 0 and classify_llm_failure(cause) == "retryable"


def announce_llm_send(round_index: int, prompt: str) -> str:
    """在真正请求模型之前打一行容量。同一份提示的重试不再打。"""
    global _previous_prompt_chars
    line = format_llm_send_line(round_index, len(prompt or ""), _previous_prompt_chars)
    _previous_prompt_chars = len(prompt or "")
    print(line, file=sys.stderr, flush=True)
    return line


def reset_llm_send_baseline() -> None:
    """清空上一轮字数，供新任务和单测隔离。"""
    global _previous_prompt_chars
    _previous_prompt_chars = None


def analysis_token_attempts(configured_max_tokens: int) -> List[Optional[int]]:
    """分析阶段的输出预算只升不降。"""
    configured = max(0, int(configured_max_tokens or 0))
    first = max(ANALYSIS_OUTPUT_TOKEN_FLOOR, configured) if configured else ANALYSIS_OUTPUT_TOKEN_FLOOR
    attempts: List[Optional[int]] = [first]
    if ANALYSIS_OUTPUT_TOKEN_RAISE > first:
        attempts.append(ANALYSIS_OUTPUT_TOKEN_RAISE)
    attempts.append(None)
    return attempts


def output_looks_truncated(completion_tokens: int, max_tokens: Optional[int]) -> bool:
    """实际输出超过请求上限时，说明网关没有执行上限，这次已经是完整回答。"""
    if max_tokens is None or int(max_tokens) <= 0:
        return False
    produced = int(completion_tokens or 0)
    requested = int(max_tokens)
    if produced > requested:
        return False
    return produced >= requested * 0.95


def response_stop_reason(response: Any) -> str:
    """读取适配器记录的结束原因，统一为小写。"""
    metadata = getattr(response, "metadata", None) or {}
    if not isinstance(metadata, dict):
        return ""
    return str(metadata.get("stop_reason") or "").strip().lower()


def response_text_chars(response: Any) -> int:
    """正文去掉首尾空白后的字符数，空响应为 0。"""
    if response is None:
        return 0
    return len(str(getattr(response, "content", "") or "").strip())


def escalated_token_attempts(max_tokens: Optional[int]) -> List[Optional[int]]:
    """网关报截断后剩余的尝试档位；已在最高档时返回空列表。"""
    if max_tokens is not None and int(max_tokens) >= ANALYSIS_OUTPUT_TOKEN_CEILING:
        return []
    return [ANALYSIS_OUTPUT_TOKEN_CEILING]


def resolve_analysis_prompt_cap(problem: Optional[Dict[str, Any]]) -> Optional[int]:
    """只在显式配置为正数时裁剪提示。未配置时不再做二次裁剪。"""
    raw = problem.get("max_prompt_chars") if isinstance(problem, dict) else None
    if raw is None:
        raw = os.getenv("SA_MAX_PROMPT_CHARS")
    if raw in (None, ""):
        return None
    try:
        parsed = int(raw)
    except (TypeError, ValueError):
        return None
    if parsed > 0:
        return parsed
    return None


def _prompt_section_priority(title: str) -> int:
    if any(key in title for key in ("输出要求", "必须遵守", "崩溃分析任务")):
        return 100
    if any(key in title for key in ("崩溃证据", "已确认事实", "Abort message", "崩溃摘要")):
        return 95
    if any(key in title for key in ("崩溃函数", "函数源码")):
        return 90
    if "调用链" in title:
        return 45
    if any(key in title for key in ("变量", "兄弟", "共享")):
        return 15
    return 35


def _pack_prompt_sections_by_priority(prompt: str, prompt_cap: int) -> str:
    parts = [part for part in re.split(r"(?=^## )", prompt, flags=re.M) if part]
    if len(parts) < 3:
        return ""
    last_idx = len(parts) - 1
    required: List[Tuple[int, str]] = []
    optional: List[Tuple[int, int, str]] = []
    for index, part in enumerate(parts):
        first_line = part.splitlines()[0] if part.splitlines() else ""
        priority = _prompt_section_priority(first_line)
        if index in (0, last_idx) or priority >= 90:
            required.append((index, part))
        else:
            optional.append((index, priority, part))
    chosen = list(required)
    used = sum(len(part) for _index, part in chosen)
    optional.sort(key=lambda item: (-item[1], item[0]))
    dropped = 0
    for index, _priority, part in optional:
        if used + len(part) <= prompt_cap:
            chosen.append((index, part))
            used += len(part)
        else:
            dropped += 1
    if dropped:
        chosen.append((last_idx + 1, "\n\n...[PROMPT TRUNCATED]...\n\n"))
    chosen.sort(key=lambda item: item[0])
    return "".join(part for _index, part in chosen)


def truncate_analysis_prompt(prompt: str, prompt_cap: int) -> str:
    if len(prompt) <= prompt_cap:
        return prompt
    packed = _pack_prompt_sections_by_priority(prompt, prompt_cap)
    if packed:
        return packed
    logger.warning(
        "prompt section packing failed; keep original prompt (%s chars, cap=%s)",
        len(prompt),
        prompt_cap,
    )
    return prompt


def _apply_router_endpoint(context: Any, endpoint: Any) -> None:
    if endpoint is None:
        return
    try:
        from core.orchestration.llm.llm_adapter import LLMAdapterFactory
        from core.orchestration.llm.llm_router import build_llm_config_for_endpoint

        engine = str(getattr(getattr(context, "trace", None), "engine", "") or "direct")
        config = build_llm_config_for_endpoint(endpoint, engine=engine)
        context.llm = LLMAdapterFactory.create(config.to_dict())
    except Exception as exc:
        logger.warning("Failed to switch LLM adapter for failover: %s", exc)


def _prepare_router_for_round(
    context: Any,
    problem: Optional[Dict[str, Any]],
    *,
    round_index: int,
) -> None:
    if not isinstance(problem, dict):
        return
    state = problem.get("_llm_router_state")
    if state is None or getattr(state, "mode", "fixed") == "fixed":
        return
    try:
        from core.orchestration.llm.llm_router import re_resolve_tier
        from core.orchestration.llm.routing_policy import RoutingContext

        diagnosis = problem.get("_crash_diagnosis")
        if not isinstance(diagnosis, dict):
            diagnosis = None
        routing_context = RoutingContext(
            mode=str(getattr(state, "mode", "auto")),
            force_profile=getattr(state, "force_profile", None),
            prompt_mode=str(problem.get("prompt_mode") or "fix"),
            apply_ai_fixes=bool(problem.get("apply_ai_fixes")),
            agent_loop=str(problem.get("agent_loop") or "single"),
            round_index=int(round_index),
            crash_diagnosis=diagnosis,
        )
        selected = re_resolve_tier(state, routing_context)
        if selected is not None:
            _apply_router_endpoint(context, selected)
            logger.info(
                "LLM router round=%s tier=%s provider=%s model=%s reason=%s",
                round_index,
                getattr(state, "requested_tier", None),
                selected.provider_key,
                selected.model,
                getattr(state, "reason", None),
            )
    except Exception as exc:
        logger.debug("LLM re_resolve skipped: %s", exc)


def resolve_initial_analysis_effort(context: Any, problem: Optional[Dict[str, Any]]) -> Optional[str]:
    """fast 在支持的端点优先 low；其它档沿用端点配置。"""
    llm = getattr(context, "llm", None)
    if not bool(getattr(llm, "supports_effort", False)):
        return None
    if isinstance(problem, dict) and problem.get("intel_profile") == "fast":
        return "low"
    configured = str(getattr(llm, "effort", "") or "").strip().lower()
    if not configured:
        config = getattr(llm, "config", None)
        if isinstance(config, dict):
            configured = str(config.get("effort") or "").strip().lower()
    if configured:
        return configured
    if isinstance(problem, dict) and problem.get("apply_ai_fixes"):
        return "low"
    return None


def use_function_calling(context: Any, problem: Optional[Dict[str, Any]]) -> bool:
    """``function_calling=true`` 且适配器支持时，才发送原生 tools。"""
    value = problem if isinstance(problem, dict) else {}
    return bool(value.get("function_calling")) and hasattr(context, "tool_specs")


def _analysis_request_timeout(
    context: Any, router_state: Any, reserve_calls: int = 0, *, reserve_repair_time: bool = False,
) -> Optional[float]:
    """Bound each attempt and leave time for one available fallback endpoint."""
    configured = getattr(getattr(context, "llm", None), "timeout", None)
    timeout = float(configured) if configured is not None else None
    budget = getattr(getattr(context, "trace", None), "budget", None)
    if budget is None:
        return timeout
    if budget.max_llm_calls and budget.llm_calls + reserve_calls >= budget.max_llm_calls:
        raise RuntimeError("runtime budget exceeded: llm_calls; no calls available for model failover")
    if budget.max_total_seconds <= 0:
        return timeout
    remaining = budget.max_total_seconds - (time.perf_counter() - budget.started_perf)
    if remaining <= 0:
        raise RuntimeError("runtime budget exceeded: total_seconds; no time for model failover")
    if reserve_repair_time:
        # A call slot is useless if the current read timeout consumes the
        # entire deadline. Keep a modest window, including on fixed endpoints.
        remaining -= min(30.0 * reserve_calls, remaining / 2)
    has_next = router_state is not None and router_state.failover_enabled and any(
        ep.endpoint_id not in router_state.tried_ids and ep.health_status != "auth_failed"
        for ep in router_state.pool
    )
    calls_available = (not budget.max_llm_calls or
                       budget.max_llm_calls - budget.llm_calls - reserve_calls >= 2)
    if has_next and calls_available:
        # Reserve at most 60s, and never more than half the remaining time.
        remaining -= min(60.0, remaining / 2)
    return min(timeout, remaining) if timeout is not None else remaining


def call_analyze_llm_with_retries(
    context: Any,
    prompt: str,
    problem: Optional[Dict[str, Any]],
    *,
    round_index: int = 0,
    stage: str = "analysis",
    reserve_llm_calls: int = 0,
) -> Tuple[Any, str]:
    """分析轮调用：截断时升档/降effort，每次真实调用均计预算。"""
    prompt_cap = resolve_analysis_prompt_cap(problem)
    prompt_used = prompt
    if prompt_cap and len(prompt_used) > prompt_cap:
        original_length = len(prompt_used)
        prompt_used = truncate_analysis_prompt(prompt_used, prompt_cap)
        logger.warning(
            "analysis_prompt too long (%s chars), smart-truncated to %s chars (max_prompt_chars=%s)",
            original_length,
            len(prompt_used),
            prompt_cap,
        )
    announce_llm_send(round_index, prompt_used)

    _prepare_router_for_round(context, problem, round_index=round_index)
    llm_adapter = getattr(context, "llm", None)
    try:
        configured_max_tokens = int(
            (getattr(llm_adapter, "max_tokens", 0) if llm_adapter is not None else 0) or 0
        )
    except Exception:
        configured_max_tokens = 0
    quick_repair = fast_apply(problem)
    # Fast makes one generation per prompt. For thinking-capable endpoints the
    # output budget also pays for thinking: a 4k limit can yield zero answer
    # tokens even at low effort. Choose the floor on the *active* endpoint below.
    token_attempts = [None] if quick_repair else analysis_token_attempts(configured_max_tokens)

    router_state = problem.get("_llm_router_state") if isinstance(problem, dict) else None
    max_endpoint_attempts = 1
    if router_state is not None and getattr(router_state, "failover_enabled", False):
        max_endpoint_attempts = max(1, len(getattr(router_state, "pool", []) or []) or 1)
    if quick_repair:
        max_endpoint_attempts = min(2, max_endpoint_attempts)

    llm_response = None
    last_llm_exc: Optional[Exception] = None
    endpoint_switches = 0
    # One transport recovery: switch if there is another endpoint, otherwise
    # keep the single transient retry. Neither path bypasses runtime admission.
    same_model_retries_left = 0 if quick_repair and max_endpoint_attempts > 1 else 1
    while endpoint_switches < max_endpoint_attempts:
        llm_response = None
        best_response = None
        last_llm_exc = None
        call_started = time.perf_counter()
        attempts = list(token_attempts)
        attempt_index = 0
        effort: Optional[str] = resolve_initial_analysis_effort(context, problem)
        while attempt_index < len(attempts):
            max_tokens = attempts[attempt_index]
            attempt_index += 1
            active_adapter = getattr(context, "llm", None)
            if quick_repair and getattr(active_adapter, "supports_effort", False):
                max_tokens = max(ANALYSIS_OUTPUT_TOKEN_FLOOR,
                                 int(getattr(active_adapter, "max_tokens", 0) or 0))
            call_kwargs: Dict[str, Any] = {"temperature": 0}
            if quick_repair and getattr(active_adapter, "supports_thinking_toggle", False) is True:
                # On toggle-capable gateways low effort alone may still spend the
                # entire answer on hidden thinking. Use the fast output mode.
                call_kwargs["disable_thinking"] = True
            if reserve_llm_calls:
                call_kwargs["reserve_llm_calls"] = reserve_llm_calls
            specs = context.tool_specs() if use_function_calling(context, problem) else None
            if specs:
                call_kwargs["tools"] = specs
            if max_tokens is not None:
                call_kwargs["max_tokens"] = max_tokens
            if effort:
                call_kwargs["effort"] = effort
            try:
                timeout = _analysis_request_timeout(
                    context, router_state, reserve_llm_calls, reserve_repair_time=quick_repair)
                if timeout is not None:
                    call_kwargs["timeout"] = timeout
                logger.info(
                    "LLM attempt %s: max_tokens=%s effort=%s",
                    attempt_index,
                    max_tokens if max_tokens is not None else "default",
                    effort or "default",
                )
                llm_response = context.call_llm(prompt_used, **call_kwargs)
                if llm_response is not None and response_text_chars(llm_response) >= response_text_chars(
                    best_response
                ):
                    best_response = llm_response
                stop_reason = response_stop_reason(llm_response)
                if stop_reason in _TRUNCATED_STOP_REASONS:
                    if quick_repair:
                        logger.info("Fast apply: stop_reason=%s, retain %d response chars without regeneration",
                                    stop_reason, response_text_chars(llm_response))
                        break
                    # 网关按生成时长截断时加大 max_tokens 无效，支持 effort 的接口改为压低思考量重试。
                    supports_effort = bool(getattr(getattr(context, "llm", None), "supports_effort", False))
                    next_effort = "low" if supports_effort else effort
                    remaining = escalated_token_attempts(max_tokens)
                    if not remaining and next_effort != effort:
                        remaining = [max_tokens]
                    if remaining:
                        logger.warning(
                            "LLM stop_reason=%s (text_chars=%s, max_tokens=%s), retrying with max_tokens=%s effort=%s",
                            stop_reason,
                            response_text_chars(llm_response),
                            max_tokens if max_tokens is not None else "default",
                            remaining[0],
                            next_effort or "default",
                        )
                        effort = next_effort
                        attempts = attempts[:attempt_index] + remaining
                        continue
                    break
                if stop_reason in _COMPLETE_STOP_REASONS:
                    break
                if max_tokens is not None and llm_response is not None:
                    usage = getattr(llm_response, "usage", None) or {}
                    completion_tokens = usage.get("completion_tokens", 0) or 0
                    if output_looks_truncated(completion_tokens, max_tokens):
                        logger.warning(
                            "LLM output likely truncated (completion_tokens=%s, max_tokens=%s), retrying",
                            completion_tokens,
                            max_tokens,
                        )
                        continue
                break
            except Exception as exc:
                if "budget exceeded" in str(exc).lower():
                    if best_response is not None:
                        llm_response = best_response
                        break
                    raise
                last_llm_exc = exc
                logger.warning(
                    "LLM attempt %s failed (max_tokens=%s): %s",
                    attempt_index,
                    max_tokens if max_tokens is not None else "default",
                    exc,
                )
                # 超时/冷却：立刻离开 max_tokens 阶梯，按 models 列表换模型。
                if should_failover_model_immediately(str(exc)):
                    break
        if response_text_chars(best_response) > response_text_chars(llm_response):
            llm_response = best_response
        duration_ms = int(round((time.perf_counter() - call_started) * 1000))
        if llm_response is not None:
            gateway = gateway_failure_from_response(llm_response)
            if gateway:
                llm_response = None
                last_llm_exc = RuntimeError(gateway)
        if llm_response is not None:
            if router_state is not None:
                try:
                    from core.orchestration.llm.llm_router import record_call

                    record_call(
                        router_state,
                        stage=stage,
                        round_index=round_index,
                        status="success",
                        duration_ms=duration_ms,
                    )
                except Exception:
                    pass
            break
        cause = str(last_llm_exc or "llm_call_failed")
        if should_retry_same_model(cause, same_model_retries_left):
            same_model_retries_left -= 1
            if router_state is not None:
                try:
                    from core.orchestration.llm.llm_router import record_call

                    record_call(
                        router_state,
                        stage=stage,
                        round_index=round_index,
                        status="retry",
                        duration_ms=duration_ms,
                        error=cause,
                    )
                except Exception:
                    pass
            announce_llm_same_model_retry(active_model_name(context, router_state), cause)
            continue
        same_model_retries_left = 0 if quick_repair else 1
        if router_state is not None:
            try:
                from core.orchestration.llm.llm_router import failover_next, record_call

                previous_model = active_model_name(context, router_state)
                record_call(
                    router_state,
                    stage=stage,
                    round_index=round_index,
                    status="error",
                    duration_ms=duration_ms,
                    error=cause,
                )
                if quick_repair and endpoint_switches + 1 >= max_endpoint_attempts:
                    break
                # Do not announce a switch that cannot make another request.
                _analysis_request_timeout(context, router_state, reserve_llm_calls)
                next_endpoint = failover_next(router_state, cause=cause)
                if next_endpoint is None:
                    break
                _apply_router_endpoint(context, next_endpoint)
                if isinstance(problem, dict):
                    problem["_active_llm_adapter"] = getattr(context, "llm", None)
                announce_llm_failover(previous_model, next_endpoint.model, cause)
                logger.warning(
                    "LLM failover to provider=%s model=%s",
                    next_endpoint.provider_key,
                    next_endpoint.model,
                )
                endpoint_switches += 1
                continue
            except Exception as exc:
                logger.warning("LLM failover skipped: %s", exc)
                last_llm_exc = RuntimeError(f"{cause}; model failover unavailable: {exc}")
                break
        break
    if llm_response is None:
        raise RuntimeError(f"LLM call failed after retries: {last_llm_exc}")
    return llm_response, prompt_used


def call_analyze_llm_with_phase(
    context: Any,
    prompt: str,
    problem: Optional[Dict[str, Any]],
    *,
    step: int,
    total_steps: int,
    round_index: int,
    reserve_llm_calls: int = 0,
) -> Tuple[Any, str]:
    labels = ("第一轮", "第二轮", "第三轮", "第四轮", "第五轮", "第六轮", "第七轮", "第八轮")
    round_label = labels[round_index] if 0 <= round_index < len(labels) else f"第{round_index + 1}轮"
    prompt = context.select_prompt(prompt)
    with PhaseSpinner(f"{round_label}：AI推理分析", step=step, total_steps=total_steps) as spinner:
        response, prompt_used = call_analyze_llm_with_retries(
            context,
            prompt,
            problem,
            round_index=round_index,
            stage="analysis" if round_index == 0 else "context_followup",
            reserve_llm_calls=reserve_llm_calls,
        )
        usage = getattr(response, "usage", None) or {}
        if isinstance(usage, dict):
            spinner.set_tokens(
                input_tokens=usage.get("prompt_tokens"),
                output_tokens=usage.get("completion_tokens"),
            )
    return response, prompt_used
