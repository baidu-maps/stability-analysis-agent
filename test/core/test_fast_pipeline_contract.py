"""Fast profile contracts across CLI, first-pass helpers and follow-up retrieval."""
import json
import os
import shutil
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from core.intelligence import CodeIntelligence
from core.intelligence.config import apply_fast_analysis_policy
from core.intelligence.coding.code_request_executor import CodeRequestExecutor
from core.intelligence.coding.llm_code_request import LLMCodeRequest
from core.context.context_engine import resolve_max_agent_rounds
from core.services.code_locator import LocatorConfig, LocatorContext, CodeContextPhaseTimeout
from tools.symbol_callsite_finder_tool import SymbolCallsiteFinderTool


class FastPolicyTest(unittest.TestCase):
    def test_cli_prewarm_obeys_fast_without_separate_ctags_flag(self):
        from cli.main import _prepare_analysis_acceleration
        problem = {'intel_profile': 'fast', 'use_ctags_index': True,
                   'code_context_timeout_sec': 600, 'find_source_timeout_sec': 600}
        with patch('core.services.code_index_service.get_code_index_for_roots') as files, \
             patch('core.services.ctags_function_index.warm_ctags_index_for_roots') as tags:
            _prepare_analysis_acceleration(problem, ['/tmp'], 'full')
            files.assert_not_called()
            tags.assert_not_called()
        self.assertFalse(problem['use_ctags_index'])
        self.assertFalse(problem['use_filename_index'])
        self.assertTrue(problem['skip_knowledge_seed'])
        self.assertTrue(problem['skip_lifecycle_code_search'])
        self.assertEqual(problem['code_context_timeout_sec'], 60)
        self.assertEqual(problem['find_source_timeout_sec'], 20)
        self.assertEqual(problem['max_sibling_member_functions'], 4)
        self.assertEqual(problem['max_direct_callers'], 4)
        self.assertEqual(problem['lifecycle_search_max_results'], 0)

    def test_policy_preserves_smaller_limits_and_explicit_rounds(self):
        problem = {
            'intel_profile': 'fast',
            'code_context_timeout_sec': 4,
            'find_source_timeout_sec': 2,
            'max_sibling_member_functions': 0,
            'max_symbol_only_rescues': 0,
            'max_direct_callers': 2,
        }
        apply_fast_analysis_policy(problem)
        self.assertEqual(problem['code_context_timeout_sec'], 4)
        self.assertEqual(problem['find_source_timeout_sec'], 2)
        self.assertEqual(problem['max_sibling_member_functions'], 0)
        self.assertEqual(problem['max_symbol_only_rescues'], 0)
        self.assertEqual(problem['max_direct_callers'], 2)
        self.assertEqual(resolve_max_agent_rounds({'intel_profile': 'fast', 'scope': 'full'}), 3)
        self.assertEqual(resolve_max_agent_rounds({'intel_profile': 'fast', 'max_agent_rounds': 5}), 5)
        deep = {'intel_profile': 'balanced', 'use_ctags_index': True}
        apply_fast_analysis_policy(deep)
        # Legacy balanced is rewritten to deep; fast ceilings are not applied.
        self.assertEqual(deep, {'intel_profile': 'deep', 'use_ctags_index': True})

    def test_policy_normalizes_invalid_budgets_idempotently(self):
        for invalid in (None, '', 'not a number', [], float('nan'), float('inf')):
            with self.subTest(invalid=invalid):
                problem = {'intel_profile': 'fast', 'code_context_timeout_sec': invalid,
                           'find_source_timeout_sec': invalid, 'max_direct_callers': invalid}
                apply_fast_analysis_policy(problem)
                self.assertEqual(problem['code_context_timeout_sec'], 60)
                self.assertEqual(problem['find_source_timeout_sec'], 20)
                self.assertEqual(problem['max_direct_callers'], 4)
                once = problem.copy()
                apply_fast_analysis_policy(problem)
                self.assertEqual(problem, once)

    def test_policy_stores_effective_provider_floors(self):
        floors = {'max_symbol_only_rescues': 0, 'max_sibling_member_functions': 0,
                  'max_direct_callers': 1, 'max_shared_var_related_functions': 1,
                  'max_static_call_chain_depth': 1, 'max_nearby_module_scan_files': 32,
                  'max_crash_caller_search_files': 32}
        problem = dict.fromkeys(floors, '-1')
        problem.update(intel_profile='fast', code_context_timeout_sec='0.25', find_source_timeout_sec='0')
        apply_fast_analysis_policy(problem)
        self.assertEqual({k: problem[k] for k in floors}, floors)
        self.assertEqual(problem['code_context_timeout_sec'], 1)
        self.assertEqual(problem['find_source_timeout_sec'], 20)

    @staticmethod
    def _ccp_stack(source_path):
        return json.dumps({'resolved_threads': [{'is_crash_thread': True, 'tid': '1', 'frames': [{
            'address': '0x1000', 'module': 'libdemo.so', 'resolved_function': 'trigger(int*)',
            'resolved_file': str(source_path), 'resolved_line': 2,
        }]}]})

    def test_fast_enforced_at_real_provider_without_flags_or_with_prewarmed_index(self):
        from tools.code_content_provider_tool import CodeContentProvider, CodeContentProviderTool

        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ, {'STABILITY_AGENT_DISABLE_CODE_ACCELERATION': ''}), \
             patch('core.services.code_index_service.get_code_index_for_roots') as files, \
             patch('core.services.ctags_function_index.get_ctags_index_for_roots') as tags, \
             patch('core.intelligence.config.is_large_repo') as estimate, \
             patch('core.services.code_locator.CodeLocatorService.find_source_file') as heavy, \
             patch.object(CodeContentProvider, 'code_content_provider', autospec=True,
                          side_effect=CodeContentProvider.code_content_provider) as invoke:
            suffix = Path('engine/src/native/audio/detail/Crash.cpp')
            src = Path(tmp, suffix).resolve()
            src.parent.mkdir(parents=True)
            src.write_text('void trigger(int* p) {\n  *p = 1;\n}\n')
            prewarmed = Mock()
            for overrides in ({}, {'use_ctags_index': True, 'use_filename_index': True,
                                   '_code_index_service': prewarmed, 'max_symbol_only_rescues': 0,
                                   'max_sibling_member_functions': -7, 'max_direct_callers': 0,
                                   'max_static_call_chain_depth': -1, 'max_shared_var_related_functions': 0,
                                   'max_nearby_module_scan_files': 1, 'max_crash_caller_search_files': 0,
                                   'code_context_timeout_sec': 0, 'find_source_timeout_sec': '0.5'}):
                with self.subTest(overrides=overrides):
                    payload = dict(intel_profile='fast', resolved_stack=self._ccp_stack(Path('/builder', suffix)),
                                   code_roots=[tmp], **overrides)
                    original = payload.copy()
                    out = CodeContentProviderTool(backend='regex').execute(payload)
                    self.assertIn('  *p = 1;', out['graph']['nodes'][0]['snippet'])
                    self.assertEqual(payload, original)
                    provider = invoke.call_args.args[0]
                    ctx = provider._locator.ctx
                    self.assertEqual(provider.code_intelligence.code_roots, [str(Path(tmp).resolve())])
                    self.assertIn(str(src), provider.code_intelligence._crash_anchor_files)
                    self.assertFalse(ctx.config.use_ctags_index)
                    self.assertIsNone(ctx.code_index_service)
                    self.assertEqual(provider.code_intelligence.config.file_backend, 'walk')
                    self.assertEqual(provider.code_intelligence.config.symbol_backend, 'rg')
                    self.assertEqual(ctx.config.code_context_timeout_sec, 60)
                    self.assertEqual(ctx.config.find_source_timeout_sec, 1 if overrides else 20)
                    self.assertEqual(provider.max_symbol_only_rescues, 0 if overrides else 2)
                    self.assertEqual(provider.max_sibling_member_functions, 0 if overrides else 4)
                    self.assertEqual(ctx.config.max_direct_callers, 1 if overrides else 4)
                    self.assertEqual(ctx.config.max_shared_var_related_functions, 1 if overrides else 6)
                    self.assertEqual(provider.max_static_call_chain_nodes, 1 if overrides else 2)
                    self.assertEqual(ctx.config.max_nearby_module_scan_files, 32 if overrides else 64)
                    self.assertEqual(ctx.config.max_crash_caller_search_files, 32 if overrides else 64)
            files.assert_not_called()
            tags.assert_not_called()
            heavy.assert_not_called()
            estimate.assert_not_called()
            self.assertEqual(prewarmed.mock_calls, [])

    def test_reused_provider_rebinds_ordered_roots_and_drops_previous_crash_anchors(self):
        from tools.code_content_provider_tool import CodeContentProvider

        with tempfile.TemporaryDirectory() as tmp:
            p = CodeContentProvider(code_parser_backend='regex', fast_location=True)
            a, b = [Path(tmp, name).resolve() for name in ('long-checkout', 'b')]
            for root in (a, b):
                (root / 'src').mkdir(parents=True)
                for name in ('Crash.cpp', 'Other.cpp'):
                    (root / 'src' / name).write_text('void trigger(int* p) {\n  *p = 1;\n}\n')
            for roots, name in (([a, b], 'Crash.cpp'), ([a, b], 'Other.cpp'), ([b, a], 'Other.cpp')):
                with self.subTest(roots=roots, name=name):
                    roots = [str(root) for root in roots]
                    expected = str(Path(roots[0], 'src', name))
                    out = json.loads(p.code_content_provider(self._ccp_stack('/build/src/' + name), roots))
                    self.assertEqual(out['graph']['nodes'][0]['file'], expected)
                    self.assertEqual(p.code_intelligence.code_roots, roots)
                    self.assertEqual(p.code_intelligence._crash_anchor_files, [expected])
                    with patch.object(p._locator, 'find_callers', return_value=[]) as callers, \
                         patch.object(p._locator, 'find_variable_usages', return_value=[]) as usages:
                        p._find_callers_of_crash_site('trigger', roots)
                        p._find_variable_functions_for_vars(['value'], 'trigger', roots)
                        self.assertEqual(callers.call_args.args[1], roots)
                        self.assertEqual(usages.call_args.args[2], roots)

    @unittest.skipUnless(shutil.which('rg'), 'ripgrep required')
    def test_first_symbol_only_rescue_uses_locator_once_then_searches_local_anchors(self):
        from tools.code_content_provider_tool import CodeContentProvider

        with tempfile.TemporaryDirectory() as tmp:
            roots = [str(Path(tmp).resolve())]
            src = Path(roots[0], 'Crash.cpp')
            src.write_text('void trigger(int* p) {\n  *p = 1;\n}\nvoid neighbor() {}\n')
            p = CodeContentProvider(code_parser_backend='regex', fast_location=True, max_symbol_only_rescues=1)
            with patch.object(p._locator, 'find_function_definition',
                              wraps=p._locator.find_function_definition) as global_find:
                # Direct helper calls before a run must also honor the supplied roots.
                self.assertIsNone(p._find_function_definition_location('absent', roots))
                global_find.assert_called_once_with('absent', roots)
                global_find.reset_mock()
                out = json.loads(p.code_content_provider(self._ccp_stack(''), roots))
                self.assertIn('  *p = 1;', out['graph']['nodes'][0]['snippet'])
                global_find.assert_called_once_with('trigger', roots)
                self.assertIn(str(src), p.code_intelligence._crash_anchor_files)
                ctx = p._locator.ctx
                with patch.object(ctx, 'rg_grep_lines', wraps=ctx.rg_grep_lines) as rg:
                    self.assertEqual(p._find_function_definition_location('neighbor', roots), (str(src), 4))
                    self.assertIsNone(p._find_function_definition_location('absent', roots))
                    self.assertTrue(rg.called)
                    self.assertTrue(all(Path(path).is_file() for c in rg.call_args_list for path in c.args[1]))
                global_find.assert_called_once()  # a local miss never restarts the whole-repo scan
                def expire(*args, **kwargs):
                    ctx._code_context_deadline = time.monotonic() - 1
                    ctx.code_context_phase_check('rg')
                with patch.object(ctx, 'rg_grep_lines', side_effect=expire), self.assertRaises(CodeContextPhaseTimeout):
                    p._find_function_definition_location('neighbor', roots)
                global_find.assert_called_once()

    def test_filtered_mangled_frame_shares_the_symbol_only_rescue_budget(self):
        from tools.code_content_provider_tool import CodeContentProvider

        with tempfile.TemporaryDirectory() as tmp:
            stack = json.loads(self._ccp_stack('/build/nonexistent.cpp'))
            first = stack['resolved_threads'][0]['frames'][0]
            first['function'] = '_Z7triggerv'
            stack['resolved_threads'][0]['frames'].append(
                dict(first, address='0x2000', resolved_function='later(int*)', resolved_file='', function='later')
            )
            for limit in (0, 1):
                p = CodeContentProvider(code_parser_backend='regex', fast_location=True, max_symbol_only_rescues=limit)
                with patch.object(p._locator, 'find_function_definition', return_value=None) as search:
                    p.code_content_provider(json.dumps(stack), [tmp])
                    self.assertEqual(search.call_count, limit)

    def test_balanced_explicit_locator_is_authoritative_even_with_both_indexes_off(self):
        from tools.code_content_provider_tool import CodeContentProvider

        with tempfile.TemporaryDirectory() as tmp, patch('core.intelligence.config.is_large_repo') as estimate:
            roots = [tmp]
            for ctags, filenames in ((False, False), (True, False), (False, True), (True, True)):
                p = CodeContentProvider(code_parser_backend='regex', use_ctags_index=ctags,
                                        use_filename_index=filenames)
                p.current_code_roots = roots
                self.assertEqual(p.code_intelligence.config.file_backend, 'index' if filenames else 'walk')
                self.assertEqual(p._locator.ctx.config.use_ctags_index, ctags)
                with patch.object(p._locator, 'find_source_file', return_value=None) as files, \
                     patch.object(p._locator, 'find_function_definition', return_value=None) as symbols, \
                     patch.object(p._locator, 'find_function_definition_for_symbol') as second:
                    self.assertIsNone(p._find_source_file('missing.cpp', roots))
                    self.assertIsNone(p._find_function_definition_location('absent', roots))
                    files.assert_called_once_with('missing.cpp', roots)
                    symbols.assert_called_once_with('absent', roots)
                    second.assert_not_called()
            estimate.assert_not_called()

    def test_balanced_no_ctags_still_locates_via_filename_index(self):
        from tools.code_content_provider_tool import CodeContentProviderTool

        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ, {'STABILITY_AGENT_DISABLE_CODE_ACCELERATION': ''}), \
             patch('core.services.code_index_service.get_code_index_for_roots') as files, \
             patch('core.services.ctags_function_index.get_ctags_index_for_roots') as tags:
            src = Path(tmp, 'private', 'Crash.cpp')
            src.parent.mkdir()
            src.write_text('void trigger(int* p) {\n  *p = 1;\n}\n')
            files.return_value.is_ready.return_value = True
            files.return_value.lookup.return_value = [str(src)]
            out = CodeContentProviderTool(backend='regex').execute({
                'intel_profile': 'deep', 'use_ctags_index': False, 'code_roots': [tmp],
                'resolved_stack': self._ccp_stack('/build/elsewhere/Crash.cpp'),
            })
            self.assertIn('  *p = 1;', out['graph']['nodes'][0]['snippet'])
            self.assertIn('code_index_single', json.dumps(out['location_trace']))
            files.assert_called_once_with([tmp])
            files.return_value.lookup.assert_any_call('Crash.cpp')
            tags.assert_not_called()

    def test_cache_keeps_default_balanced_key_and_separates_effective_policies(self):
        from core.services import code_location_cache as cache
        from tools.code_content_provider_tool import CodeContentProvider, CodeContentProviderTool

        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ, {'XDG_CACHE_HOME': tmp, 'SA_DISABLE_CODE_LOCATION_CACHE': '',
                                     'STABILITY_AGENT_DISABLE_CODE_ACCELERATION': ''}), \
             patch.object(cache, '_git_commit', return_value='a' * 40), \
             patch.object(CodeContentProvider, 'code_content_provider', autospec=True,
                          side_effect=[json.dumps({'run': n}) for n in range(1, 5)]) as run:
            tool = CodeContentProviderTool(backend='regex')
            payload = {'code_roots': [tmp], 'resolved_stack': self._ccp_stack('Crash.cpp')}
            legacy = {'resolved_stack': payload['resolved_stack'], 'ark_napi_frames': [],
                      'exclude_dirs': [], 'include_subdirs': [], 'knobs': {'code_parser_backend': 'regex'}}
            cache.store(cache.compute_key([tmp], legacy), [tmp], {'run': 'legacy'})
            self.assertEqual(tool.execute(dict(payload, intel_profile='deep'))['run'], 'legacy')
            run.assert_not_called()
            self.assertEqual(tool.execute(dict(payload, use_filename_index=False))['run'], 1)
            self.assertEqual(tool.execute(dict(payload, use_filename_index=False, use_ctags_index=False))['run'], 2)
            fast = dict(payload, intel_profile='fast')
            self.assertEqual(tool.execute(fast)['run'], 3)
            apply_fast_analysis_policy(fast)
            self.assertEqual(tool.execute(fast)['run'], 3)  # workflow and direct tool share cached results
            del fast['intel_profile']  # same explicit budgets, but not the fast policy
            self.assertEqual(tool.execute(fast)['run'], 4)

    def test_policy_caps_large_scan_knobs(self):
        problem = {
            'intel_profile': 'fast',
            'max_sibling_member_functions': 24,
            'max_nearby_module_scan_files': 300,
            'lifecycle_search_max_results': 120,
        }
        apply_fast_analysis_policy(problem)
        self.assertEqual(problem['max_sibling_member_functions'], 4)
        self.assertEqual(problem['max_nearby_module_scan_files'], 64)
        self.assertEqual(problem['lifecycle_search_max_results'], 0)

    def test_fast_llm_budget_matches_other_profiles_and_explicit_limits_win(self):
        from cli.main import _apply_runtime_budget_to_config
        config = SimpleNamespace(metadata={})
        _apply_runtime_budget_to_config(config, SimpleNamespace(intel_profile='fast'))
        self.assertEqual(config.metadata['runtime_budget']['max_llm_calls'], 8)
        self.assertEqual(config.metadata['runtime_budget']['max_total_seconds'], 3600.0)
        _apply_runtime_budget_to_config(config, SimpleNamespace(intel_profile='fast', max_llm_calls=2))
        self.assertEqual(config.metadata['runtime_budget']['max_llm_calls'], 2)

    def test_locator_never_launches_rg_after_deadline(self):
        ctx = LocatorContext(LocatorConfig(use_ctags_index=False))
        ctx._code_context_deadline = time.monotonic() - 1
        with patch.object(LocatorContext, '_rg_available', True), \
             patch('core.services.code_locator.subprocess.run') as run:
            with self.assertRaises(CodeContextPhaseTimeout):
                ctx.rg_grep_lines('target', ['/tmp/a.cpp'])
            run.assert_not_called()

    def test_provider_and_locator_share_timeout_exception(self):
        from tools.code_content_provider_tool import CodeContentProvider, _CodeContextPhaseTimeout
        self.assertIs(_CodeContextPhaseTimeout, CodeContextPhaseTimeout)
        provider = CodeContentProvider(use_ctags_index=False, code_context_timeout_sec=2)
        provider._code_context_phase_start()
        self.assertEqual(provider._code_context_deadline, provider._locator.ctx._code_context_deadline)

    def test_find_source_twenty_seconds_is_shared_from_first_lookup(self):
        ctx = LocatorContext(LocatorConfig(find_source_timeout_sec=20))
        with patch('core.services.code_locator.time.monotonic', return_value=100) as clock:
            ctx.find_source_deadline_begin()
            self.assertEqual(ctx._find_source_deadline, 120)
            ctx.find_source_deadline_clear()
            clock.return_value = 110
            ctx.find_source_deadline_begin()
            self.assertEqual(ctx.find_source_budget_remaining_sec(), 10)
            self.assertLess(ctx._find_source_deadline, 120)
            ctx.find_source_deadline_clear()
            clock.return_value = 121
            ctx.find_source_deadline_begin()
            self.assertEqual(ctx.find_source_budget_remaining_sec(), 0)
            self.assertEqual(ctx._find_source_cur_timeout_sec, 0)

    def test_callsite_miss_and_timeout_never_trigger_second_scan(self):
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(SymbolCallsiteFinderTool, '_rg_available', True):
            tool = SymbolCallsiteFinderTool()
            for result in (subprocess.CompletedProcess(['rg'], 1, '', ''),
                           subprocess.TimeoutExpired('rg', 1)):
                with patch('tools.symbol_callsite_finder_tool.subprocess.run') as run, \
                     patch.object(tool, '_scan_via_python_walk') as walk:
                    if isinstance(result, Exception):
                        run.side_effect = result
                    else:
                        run.return_value = result
                    out = tool.execute({'symbol_name': 'target', 'code_roots': [tmp], 'timeout_sec': 1})
                    walk.assert_not_called()
                    self.assertLessEqual(run.call_args.kwargs['timeout'], 1)
                    self.assertEqual(out['stats']['status'], 'timeout' if isinstance(result, Exception) else 'complete')
                    self.assertTrue(SymbolCallsiteFinderTool._rg_available)


@unittest.skipUnless(shutil.which('rg'), 'ripgrep required')
class FastEvidenceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        (self.root / 'src/model/3D').mkdir(parents=True)
        (self.root / 'src/model/render').mkdir()
        self.anchor = self.root / 'src/model/3D/Model.cpp'
        self.anchor.write_text('double Model::getX() { return node->x; }\n')
        self.impl = self.root / 'src/model/render/Render.cpp'
        self.impl.write_text('void Render::update() {\n    lock(draw_mutex);\n' +
                             '    step();\n' * 100 + '    unlock(draw_mutex);\n}\n')
        self.ci = CodeIntelligence([str(self.root)], config='fast')
        self.ci._crash_anchor_files = [str(self.anchor)]
        self.executor = CodeRequestExecutor(self.ci)

    def test_build_path_maps_without_index_and_function_is_not_a_window(self):
        request = LLMCodeRequest(type='function', symbol='Render::update',
                                file='/build/checkout/src/model/render/Render.cpp')
        with patch('core.services.code_index_service.get_code_index_for_roots',
                   side_effect=AssertionError('no index')):
            result = self.executor.execute(request)
        self.assertEqual(result.status, 'found')
        self.assertIn('lock(draw_mutex)', result.content)
        self.assertIn('unlock(draw_mutex)', result.content)
        self.assertGreater(len(result.content.splitlines()), 100)
        self.assertEqual(result.file, str(self.impl))

    def test_sibling_writer_found_from_reader_anchor(self):
        result = self.executor.execute(LLMCodeRequest(type='function', symbol='Render::update'))
        self.assertEqual(result.status, 'found')
        self.assertEqual(result.file, str(self.impl))

    def test_valid_file_without_target_is_not_success(self):
        result = self.executor.execute(LLMCodeRequest(type='function', symbol='absent', file=str(self.impl)))
        self.assertNotEqual(result.status, 'found')
        self.assertFalse(result.content)

    def test_callers_are_candidates_not_a_definition(self):
        self.anchor.write_text('void caller() { update(); }\n')
        result = self.executor.execute(LLMCodeRequest(type='callers', symbol='update'))
        self.assertEqual(result.status, 'degraded')
        self.assertIn('caller()', result.content)
        self.assertIn('completeness_unverified', result.reason)

    def test_inline_member_in_class_can_be_verified(self):
        self.impl.write_text('class Render {\npublic:\n int value() { return 42; }\n};\n')
        result = self.executor.execute(LLMCodeRequest(type='function', symbol='Render::value', file=str(self.impl)))
        self.assertEqual(result.status, 'found')
        self.assertIn('return 42', result.content)

    def test_symbol_only_cache_invalidates_when_resolved_source_changes(self):
        req = LLMCodeRequest(type='function', symbol='Render::update')
        self.assertEqual(self.executor.execute(req).status, 'found')
        self.impl.write_text('void Render::update() { changed(); }\n')
        result = self.executor.execute(req)
        self.assertFalse(result.cached)
        self.assertIn('changed()', result.content)

    def test_unclosed_body_is_degraded_not_truncated_success(self):
        self.impl.write_text('void Render::update() {\n' + 'step();\n' * 700 + '}\n')
        result = self.executor.execute(LLMCodeRequest(type='function', symbol='Render::update'))
        self.assertEqual(result.status, 'degraded')
        self.assertEqual(result.reason, 'definition_incomplete_or_unverified')

    def test_prepare_build_paths_seed_local_anchors_not_repository_root(self):
        from core.orchestration.agent_runtime import AgentRuntime
        runtime = AgentRuntime(SimpleNamespace())
        runtime._seed_crash_anchors(self.ci, {'prepare': {
            'file': '/build/checkout/src/model/render/Render.cpp'}})
        self.assertIn(str(self.impl), self.ci._crash_anchor_files)
        self.assertNotIn(str(self.root), self.ci._crash_anchor_files)
