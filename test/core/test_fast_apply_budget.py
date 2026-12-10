"""Offline analysis → repair admission tests; no live case, model or edit."""
import json
import io
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from cli.main import _apply_runtime_budget_to_config, _build_replay_argv_from_record, build_parser, main
from core.orchestration.executor import ConfigDrivenExecutor
from core.orchestration.llm.llm_router import resolve_for_run
from core.orchestration.runtime import RunTrace, RuntimeBudget
from core.orchestration.workflow import WorkflowContext
from core.reasoning.analyze_llm import _analysis_request_timeout, call_analyze_llm_with_retries
from core.reasoning.analyze_pipeline import run_analyze_context_loop
from core.reasoning.fast_apply_policy import AnalysisAllocation


FAST_APPLY = {"intel_profile": "fast", "apply_ai_fixes": True}
# 显式预留改码名额（与是否 fast 解耦后的 opt-in）
FAST_APPLY_RESERVE = {**FAST_APPLY, "reserve_repair_llm_calls": True}


def reply(content, stop="end_turn"):
    return SimpleNamespace(content=content, usage={"total_tokens": 10}, metadata={"stop_reason": stop})


def request_source(symbol):
    return reply("已有栈证据；需要确认写入方。\n" + json.dumps({
        "agent_can_fetch_more": True, "context_requests": [{"type": "function", "symbol": symbol}],
    }))


class RecordedAdapter:
    supports_effort = True
    config = {"effort": "high"}
    max_tokens = 4096

    def __init__(self, replies):
        self.replies = iter(replies)
        self.calls = []

    def chat(self, messages, **kwargs):
        self.calls.append((messages[0]["content"], kwargs))
        value = next(self.replies)
        if isinstance(value, Exception):
            raise value
        return value


class FastApplyBudgetTests(unittest.TestCase):
    def context(self, limit, replies, **budget):
        return WorkflowContext(RecordedAdapter(replies), None, {},
                               trace=RunTrace(budget=RuntimeBudget(max_llm_calls=limit, **budget)),
                               code_intelligence=SimpleNamespace(config=SimpleNamespace(subagents="off")))

    def run_loop(self, ctx, *, found=True, problem=None, **extra):
        def locate(requests, *args, **kwargs):
            return [{"request": requests[0], "success": found, "provider": "code-request-fast",
                     "content": "void fetched_from_source() { keep_this(); }" if found else "",
                     "error": "" if found else "writer body not found"}]

        payload = dict(problem or FAST_APPLY, **extra)
        with patch("core.reasoning.analyze_pipeline.CodeContextRequestResolver.resolve_requests",
                   side_effect=locate):
            return run_analyze_context_loop(context=ctx, problem=payload,
                                            prepare={"initial_prompt": "mock crash stack"})

    def test_four_call_run_uses_requested_source_then_leaves_patch_and_review(self):
        ctx = self.context(4, [request_source("Writer"), reply("final report"), reply("patch"), reply("review")])
        out = self.run_loop(
            ctx,
            problem=FAST_APPLY_RESERVE,
            input_understanding=True,
            crash_log="unstructured input",
            max_agent_rounds=8,
        )
        self.assertEqual(len(out.rounds), 2)
        prompt = ctx.llm.calls[1][0]
        self.assertIn("void fetched_from_source()", prompt)
        self.assertIn("已有栈证据", prompt)
        self.assertIn("本轮为最终轮", prompt)
        self.assertEqual(out.context_session["budget"]["reserved_repair_llm_calls"], 2)
        self.assertEqual(ctx.trace.budget.llm_calls, 2)
        self.assertEqual(ctx.call_llm("generate patch", reserve_llm_calls=1).content, "patch")
        self.assertEqual(ctx.call_llm("review").content, "review")
        with self.assertRaisesRegex(RuntimeError, "budget exceeded"):
            ctx.call_llm("over limit")
        self.assertEqual(len(ctx.llm.calls), 4)

    def test_fast_apply_does_not_auto_reserve_repair_slots(self):
        final = reply('{"agent_can_fetch_more": false}\nfinal report')
        ctx = self.context(4, [request_source("Writer"), final])
        out = self.run_loop(ctx, max_agent_rounds=8)
        self.assertEqual(out.context_session["budget"].get("reserved_repair_llm_calls") or 0, 0)
        self.assertEqual(ctx.trace.budget.llm_calls, 2)

    def test_thinking_only_on_third_turn_recovers_text_without_regeneration(self):
        previous = request_source("Reader")
        ctx = self.context(5, [request_source("Writer"), previous, reply("", "max_tokens")])
        out = self.run_loop(ctx)
        self.assertEqual(out.analysis_text, previous.content)
        self.assertEqual(out.context_session["status"], "degraded")
        self.assertEqual(ctx.trace.budget.llm_calls, 3)
        self.assertEqual([kw["effort"] for _, kw in ctx.llm.calls], ["low"] * 3)
        self.assertIn("agent.empty_final_fallback", [e["event"] for e in ctx.trace.events])

    def test_missing_source_gets_one_final_with_actual_miss(self):
        ctx = self.context(10, [request_source("Writer"), reply("cannot locate body")])
        self.run_loop(ctx, found=False, max_agent_rounds=7)
        self.assertEqual(ctx.trace.budget.llm_calls, 2)
        self.assertIn("writer body not found", ctx.llm.calls[1][0])
        self.assertIn("本轮为最终轮", ctx.llm.calls[1][0])

    def test_empty_from_start_does_not_consume_all_analysis_turns(self):
        ctx = self.context(10, [reply("", "max_tokens"), reply("", "max_tokens")])
        out = self.run_loop(ctx, max_agent_rounds=8)
        self.assertEqual(out.termination_reason, "llm_error")
        self.assertEqual(out.context_session["status"], "degraded")
        self.assertEqual(ctx.trace.budget.llm_calls, 2)
        self.assertNotEqual(ctx.llm.calls[0][0], ctx.llm.calls[1][0])

    def test_single_remaining_call_is_admitted_and_no_overdraft_is_possible(self):
        ctx = self.context(2, [reply("last available analysis")], llm_calls=1)
        self.run_loop(ctx)
        self.assertIn("本轮为最终轮", ctx.llm.calls[0][0])
        with self.assertRaisesRegex(RuntimeError, "budget exceeded"):
            self.run_loop(ctx)
        self.assertEqual(len(ctx.llm.calls), 1)

    def test_transport_retry_is_charged_and_shortens_investigation(self):
        final = reply('{"agent_can_fetch_more": false}\nfinal report')
        ctx = self.context(5, [RuntimeError("HTTP 503"), request_source("Writer"), final])
        self.run_loop(ctx)
        self.assertEqual(ctx.trace.budget.llm_calls, 3)
        self.assertIn("fetched_from_source", ctx.llm.calls[-1][0])
        self.assertIn("Writer", ctx.llm.calls[-1][0])

    def test_gateway_failure_failovers_across_model_pool(self):
        state = resolve_for_run({
            "active_provider": "mock", "routing": {"failover_enabled": True, "health_check": False},
            "providers": {"mock": {"model": "a", "models": ["b", "c"], "api_key": "test-key",
                                   "base_url": "https://example.invalid"}},
        })
        # 超时直接换模型（不先同模重试），验证可沿 models 池连续 failover。
        ctx = self.context(8, [
            RuntimeError("The read operation timed out"),
            RuntimeError("HTTP 503 Service Unavailable"),
            RuntimeError("HTTP 502 Bad Gateway"),
        ])
        with patch("core.reasoning.analyze_llm._apply_router_endpoint") as switch, \
             self.assertRaisesRegex(RuntimeError, "502"):
            call_analyze_llm_with_retries(ctx, "prompt", dict(FAST_APPLY, _llm_router_state=state),
                                          reserve_llm_calls=0)
        self.assertEqual(switch.call_count, 2)
        self.assertEqual(ctx.trace.budget.llm_calls, 3)
        self.assertEqual(state.selected.model, "c")

    def test_fast_partial_response_not_regenerated_and_unsupported_effort_omitted(self):
        for reason in ("max_tokens", "length", ""):
            with self.subTest(reason=reason):
                partial = reply("partial useful text", reason)
                partial.usage = {"completion_tokens": 4096}
                ctx = self.context(9, [partial])
                ctx.llm.supports_effort = False
                result, _ = call_analyze_llm_with_retries(ctx, "prompt", FAST_APPLY)
                self.assertIs(result, partial)
                self.assertEqual(len(ctx.llm.calls), 1)
                self.assertNotIn("effort", ctx.llm.calls[0][1])
                self.assertNotIn("max_tokens", ctx.llm.calls[0][1])

    def test_balanced_retains_provider_effort_and_legacy_length_retry(self):
        ctx = self.context(4, [reply("", "max_tokens"), reply("final")])
        result, _ = call_analyze_llm_with_retries(ctx, "prompt", dict(FAST_APPLY, intel_profile="deep"))
        self.assertEqual(result.content, "final")
        self.assertEqual([(kw["max_tokens"], kw["effort"]) for _, kw in ctx.llm.calls],
                         [(12288, "high"), (32000, "low")])

    def test_fast_thinking_endpoint_leaves_space_for_answer_without_length_retry(self):
        for configured, expected in ((4096, 12288), (16384, 16384)):
            ctx = self.context(5, [reply("partial useful text", "max_tokens")])
            ctx.llm.max_tokens = configured
            result, _ = call_analyze_llm_with_retries(ctx, "prompt", FAST_APPLY)
            self.assertEqual(result.content, "partial useful text")
            self.assertEqual([(kw["max_tokens"], kw["effort"]) for _, kw in ctx.llm.calls],
                             [(expected, "low")])

    def test_native_thinking_switch_only_for_capable_fast_apply(self):
        from core.orchestration.llm.llm_adapter import DirectLLMAdapter

        for model, fast, override, expected in [
                ("DeepSeek-V4.1-Flash", True, None, True),
                ("DeepSeek-V4.1-Flash", False, None, False),
                ("DeepSeek-V4.1-Flash", True, False, False),
                ("another-model", True, None, False)]:
            with self.subTest(model=model, fast=fast, override=override):
                adapter = DirectLLMAdapter({"request_format": "anthropic_messages_compatible",
                                            "model": model, "supports_thinking_toggle": override,
                                            "base_url": "https://example.invalid", "api_key": "test-key"})
                ctx = self.context(5, [])
                ctx.llm = adapter
                raw = b'{"content":[{"type":"text","text":"answer"}],"stop_reason":"end_turn"}'
                with patch("core.orchestration.llm.llm_adapter.urllib_urlopen",
                           return_value=io.BytesIO(raw)) as send:
                    call_analyze_llm_with_retries(ctx, "question", {**FAST_APPLY,
                        "intel_profile": "fast" if fast else "deep"})
                body = json.loads(send.call_args.args[0].data)
                self.assertEqual(body.get("thinking"), {"type": "disabled"} if expected else None)
                if expected:
                    self.assertNotIn("output_config", body)

    def test_provider_can_opt_out_of_native_thinking_toggle_after_routing(self):
        from core.orchestration.llm.endpoint_pool import discover_candidates, endpoint_to_adapter_dict
        ep, = discover_candidates({"providers": {"openai": {
            "model": "DeepSeek-V4.1-Flash", "api_key": "test-key", "supports_thinking_toggle": False}}})
        self.assertIs(endpoint_to_adapter_dict(ep)["supports_thinking_toggle"], False)

    def test_allocation_requires_explicit_opt_in_and_respects_small_limits(self):
        self.assertIsNone(AnalysisAllocation.for_run(FAST_APPLY, RuntimeBudget(max_llm_calls=5), 8))
        for total, used, rounds, reserved in [(5, 0, 3, 2), (5, 1, 2, 2), (3, 0, 1, 2),
                                              (2, 0, 1, 1), (1, 0, 1, 0)]:
            with self.subTest(total=total, used=used):
                plan = AnalysisAllocation.for_run(
                    FAST_APPLY_RESERVE, RuntimeBudget(max_llm_calls=total, llm_calls=used), 8)
                self.assertEqual((plan.rounds, plan.repair_reserve), (rounds, reserved))
        self.assertIsNone(AnalysisAllocation.for_run(FAST_APPLY_RESERVE, RuntimeBudget(), 3))

    def test_timeout_keeps_a_repair_window_without_extending_smaller_provider_limit(self):
        ctx = self.context(4, [], max_total_seconds=100, started_perf=0)
        with patch("core.reasoning.analyze_llm.time.perf_counter", return_value=20):
            self.assertEqual(_analysis_request_timeout(ctx, None, 2, reserve_repair_time=True), 40)
            ctx.llm.timeout = 12
            self.assertEqual(_analysis_request_timeout(ctx, None, 2, reserve_repair_time=True), 12)

    def test_parsed_cli_budget_precedence_including_explicit_unlimited(self):
        for flags, configured, expected in [
            ([], {}, (8, 3600.0)), (["--no-apply-ai-fixes"], {}, (8, 3600.0)),
            ([], {"max_llm_calls": 3, "max_total_seconds": 18}, (3, 18)),
            ([], {"max_llm_calls": 0, "max_total_seconds": 0}, (0, 0)),
            (["--max-llm-calls", "2", "--max-runtime-seconds", "7"], {"max_llm_calls": 3}, (2, 7)),
            (["--max-llm-calls", "0", "--max-runtime-seconds", "0"], {"max_llm_calls": 3}, (0, 0)),
            (["--intel-profile", "deep"], {}, (8, 3600.0)),
            (["--intel-profile", "balanced"], {}, (8, 3600.0)),  # legacy alias → deep
        ]:
            with self.subTest(flags=flags, configured=configured):
                args = build_parser().parse_args(["--intel-profile", "fast", *flags])
                config = SimpleNamespace(metadata={"runtime_budget": configured})
                _apply_runtime_budget_to_config(config, args)
                budget = ConfigDrivenExecutor._runtime_budget_from_config(
                    SimpleNamespace(config=config), dict(vars(args), max_agent_rounds=3))
                self.assertEqual((budget.max_llm_calls, budget.max_total_seconds), expected)

    def test_interactive_and_replay_keep_explicit_zero_limits(self):
        state = {"crash_log": "not-opened.crash"}
        with patch("cli.main.collect_interactive_run_state", return_value=state), \
             patch("cli.main.execute_analysis", return_value=0) as execute:
            main(["--interactive", "--intel-profile", "fast", "--max-llm-calls", "0",
                  "--max-runtime-seconds", "7", "--max-agent-rounds", "1"])
        parsed = execute.call_args.args[0]
        self.assertEqual((parsed.max_llm_calls, parsed.max_runtime_seconds, parsed.max_agent_rounds), (0, 7, 1))
        flags, _ = _build_replay_argv_from_record(dict(state, intel_profile="fast", max_llm_calls=0,
                                                       max_total_seconds=0))
        replay = build_parser().parse_args(flags)
        self.assertEqual((replay.intel_profile, replay.max_llm_calls, replay.max_runtime_seconds), ("fast", 0, 0))
