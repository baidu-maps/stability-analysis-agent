"""Timeouts should respect config and reach the next model before budget expiry."""
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from core.orchestration.llm.llm_adapter import DirectLLMAdapter
from core.orchestration.llm.llm_router import resolve_for_run
from core.orchestration.runtime import RuntimeBudget
from core.reasoning.analyze_llm import _analysis_request_timeout, call_analyze_llm_with_retries


class TimeoutFailoverTests(unittest.TestCase):
    def state(self):
        return resolve_for_run({
            'active_provider': 'example', 'routing': {'failover_enabled': True, 'health_check': False},
            'providers': {'example': {'api_key': 'test-secret', 'model': 'primary',
                'models': ['backup'], 'base_url': 'https://example.invalid/v1', 'request_timeout': 180}},
        })

    def context(self, budget):
        return SimpleNamespace(llm=SimpleNamespace(timeout=180, max_tokens=4096, model='primary'),
                               trace=SimpleNamespace(budget=budget))

    def test_reserve_time_only_when_fallback_can_be_called(self):
        b = RuntimeBudget(max_total_seconds=360, max_llm_calls=4, llm_calls=2, started_perf=0)
        c = self.context(b)
        state = self.state()
        with patch('core.reasoning.analyze_llm.time.perf_counter', return_value=229):
            self.assertEqual(_analysis_request_timeout(c, state), 71)
            self.assertEqual(_analysis_request_timeout(c, state, reserve_calls=1), 131)
            state.failover_enabled = False
            self.assertEqual(_analysis_request_timeout(c, state), 131)
        with patch('core.reasoning.analyze_llm.time.perf_counter', return_value=361):
            with self.assertRaisesRegex(RuntimeError, 'no time for model failover'):
                _analysis_request_timeout(c, state)
        b.llm_calls = 4
        with self.assertRaisesRegex(RuntimeError, 'no calls available for model failover'):
            _analysis_request_timeout(c, state)

    def test_disabled_failover_does_not_retry_timeout(self):
        state = self.state()
        state.failover_enabled = False
        c = self.context(RuntimeBudget())
        with patch('core.reasoning.analyze_llm._prepare_router_for_round'), patch.object(
            c, 'call_llm', create=True, side_effect=TimeoutError('timed out')
        ) as call:
            with self.assertRaisesRegex(RuntimeError, 'timed out'):
                call_analyze_llm_with_retries(c, 'prompt', {'_llm_router_state': state})
            self.assertEqual(call.call_count, 1)

    def test_timeout_switches_once_without_same_model_token_retries(self):
        for exhausted in (False, True):
            with self.subTest(exhausted=exhausted):
                state = self.state()
                b = RuntimeBudget(max_total_seconds=360, max_llm_calls=4, llm_calls=2, started_perf=0)
                c = self.context(b)
                now = [229.0]
                seen = []
                def call(prompt, **kwargs):
                    seen.append((c.llm.model, kwargs['timeout']))
                    b.llm_calls += 1
                    if len(seen) == 1:
                        now[0] = 361 if exhausted else now[0] + kwargs['timeout']
                        raise TimeoutError('The read operation timed out')
                    return SimpleNamespace(content='complete', usage={}, metadata={'stop_reason': 'end_turn'})
                c.call_llm = call
                def switch(context, ep):
                    context.llm = SimpleNamespace(timeout=180, max_tokens=4096, model=ep.model)
                with patch('core.reasoning.analyze_llm._prepare_router_for_round'), \
                     patch('core.reasoning.analyze_llm._apply_router_endpoint', side_effect=switch), \
                     patch('core.reasoning.analyze_llm.time.perf_counter', side_effect=lambda: now[0]):
                    if exhausted:
                        with self.assertRaisesRegex(RuntimeError, 'model failover unavailable.*budget exceeded'):
                            call_analyze_llm_with_retries(c, 'prompt', {'_llm_router_state': state})
                        self.assertEqual(len(seen), 1)
                        self.assertFalse(state.failover_occurred)
                    else:
                        response, _ = call_analyze_llm_with_retries(c, 'prompt', {'_llm_router_state': state})
                        self.assertEqual(response.content, 'complete')
                        self.assertEqual(seen, [('primary', 71), ('backup', 60)])
                        self.assertTrue(state.failover_occurred)

    def test_http_timeouts_never_extend_provider_config(self):
        for fmt, method in [('anthropic_messages_compatible', '_anthropic_messages_http_chat'),
                            ('openai_responses_compatible', '_openai_responses_http_chat')]:
            adapter = DirectLLMAdapter({'provider': 'openai', 'model': 'example-thinking',
                'request_format': fmt, 'base_url': 'https://example.invalid/v1',
                'api_key': 'test-secret', 'timeout': 180})
            for override, expected in [(None, 180), (600, 180), (42, 42)]:
                with self.subTest(fmt=fmt, override=override), patch(
                    'core.orchestration.llm.llm_adapter.urllib_urlopen', side_effect=TimeoutError('test')
                ) as request:
                    with self.assertRaises(TimeoutError):
                        getattr(adapter, method)([{'role': 'user', 'content': 'test'}],
                                                **({'timeout': override} if override else {}))
                    self.assertEqual(request.call_args.kwargs['timeout'], expected)
