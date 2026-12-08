"""Regression tests for the actual fast search backend and scope contract."""
import shutil
import tempfile
import unittest
from importlib import import_module
from pathlib import Path
from unittest.mock import patch

from core.context.repo_search import RepoSearchService
from core.intelligence import CodeIntelligence
from core.intelligence.search.search_matrix import CodeSearchMatrix
from core.intelligence.scope.anchor_local_search import anchor_local_search
from core.services.code_locator import LocatorConfig, LocatorContext


requires_rg = unittest.skipUnless(shutil.which('rg'), 'ripgrep required')


class FastSearchContractTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name).resolve()
        self.anchor = self.root / 'anchor.cpp'
        self.anchor.write_text('int caller() { return target(); }\nint target();\n')
        self.impl = self.root / 'impl.cpp'
        self.impl.write_text('int target() { return 1; }\n')
        self.ci = CodeIntelligence([str(self.root)], config='fast')

    @requires_rg
    def test_fast_symbol_entry_points_never_build_ctags(self):
        self.ci.locate_source('anchor.cpp')
        with patch('core.services.ctags_function_index.get_ctags_index_for_roots',
                   side_effect=AssertionError('fast must not build ctags')) as build:
            self.assertTrue(self.ci.search('symbol', 'target')['locations'])
            self.assertTrue(self.ci.search_code('target', mode='find_symbol')['definitions'])
            self.assertTrue(self.ci.locate_symbol('target'))
            build.assert_not_called()

    def test_python_backend_is_executable_without_rg(self):
        ci = CodeIntelligence([str(self.root)], config={'profile': 'fast', 'text_search': 'python'})
        with patch.object(LocatorContext, 'rg_grep_lines', side_effect=AssertionError('unexpected rg')):
            self.assertTrue(ci.search('text', 'target')['locations'])
            self.assertTrue(ci.search_code('target')['matches'])

    def test_disabled_semantic_never_constructs_index(self):
        with patch('core.intelligence.semantic.code_semantic_index.CodeSemanticIndex',
                   side_effect=AssertionError('unexpected semantic index')) as index:
            self.assertFalse(self.ci.search('semantic', 'target')['success'])
            index.assert_not_called()

    @requires_rg
    def test_local_search_verifies_definition_and_passes_only_files(self):
        ctx = LocatorContext(LocatorConfig(use_ctags_index=False))
        def rg(pattern, paths, **options):
            self.assertTrue(all(Path(p).is_file() for p in paths))
            self.assertLessEqual(options['timeout_sec'], 3)
            return ctx.rg_grep_lines(pattern, paths, **options)
        hits = anchor_local_search('target', anchors=[str(self.anchor)],
                                  code_roots=[str(self.root)], rg_lines_fn=rg)
        self.assertEqual([h['file'] for h in hits], [str(self.impl)])

    @requires_rg
    def test_local_search_does_not_recurse_into_deep_subtrees(self):
        self.impl.unlink()
        deep = self.root / 'one' / 'two' / 'three'
        deep.mkdir(parents=True)
        (deep / 'impl.cpp').write_text('int target() { return 1; }\n')
        ctx = LocatorContext(LocatorConfig(use_ctags_index=False))
        self.assertEqual(anchor_local_search('target', anchors=[str(self.anchor)],
                         code_roots=[str(self.root)], rg_lines_fn=ctx.rg_grep_lines), [])

    def test_unavailable_search_is_not_reported_as_absence(self):
        diag = {}
        self.assertEqual(anchor_local_search('target', anchors=[str(self.anchor)],
                         code_roots=[str(self.root)], rg_lines_fn=lambda *a, **kw: None,
                         diagnostics=diag), [])
        self.assertEqual(diag['status'], 'unavailable_or_timeout')

    @requires_rg
    def test_single_explicit_file_preserves_filename(self):
        ctx = LocatorContext(LocatorConfig(use_ctags_index=False))
        rows = ctx.rg_grep_lines('target', [str(self.impl)])
        self.assertEqual(rows[0][:2], (str(self.impl), 1))

    def test_locate_symbol_with_anchors_does_not_full_repo_rg(self):
        # Definition is deeper than the 4-layer neighbor budget → local miss.
        # Must not fall back to full-repo locator/rg.
        self.impl.unlink()
        deep = self.root / 'one' / 'two' / 'three' / 'four' / 'five'
        deep.mkdir(parents=True)
        (deep / 'impl.cpp').write_text('int target() { return 1; }\n')
        self.ci._crash_anchor_files = [str(self.anchor)]
        with patch.object(self.ci, '_locator') as locator:
            self.assertEqual(self.ci.locate_symbol('target'), [])
            locator.assert_not_called()

    def test_no_anchor_fast_search_skips_all_backends_and_aliases(self):
        # A definition exists at the repo root: an accidental global search
        # would find it. Never even build the optional repo map.
        with patch.object(LocatorContext, 'rg_grep_lines') as rg, \
             patch.object(LocatorContext, 'ensure_ctags_index') as ctags, \
             patch('core.context.crash_repo_map.CrashRepoMap.build') as repo_map, \
             patch.object(self.ci, '_locator') as locator:
            matrix = CodeSearchMatrix([self.root], config='fast')
            for mode in ('symbol', 'ast', 'find_symbol', 'find_references'):
                for search in (matrix.search, self.ci.search):
                    with self.subTest(mode=mode, search=search):
                        out = search(mode, 'target', use_repo_map=True)
                        self.assertEqual(out['locations'], [])
                        self.assert_no_anchors(out)
            for mode in ('find_symbol', 'symbol'):
                out = self.ci.search_code('target', mode=mode, prefer_anchor_local=None)
                self.assertEqual(out['definitions'], [])
                self.assertFalse(out['stats']['rg_used'])
                self.assert_no_anchors(out)
            self.assertEqual(self.ci.locate_symbol('target'), [])
            rg.assert_not_called()
            ctags.assert_not_called()
            repo_map.assert_not_called()
            locator.assert_not_called()

    def assert_no_anchors(self, out):
        self.assertTrue(out['degraded'])
        self.assertFalse(out['success'])
        self.assertEqual(out['status'], 'no_anchors')
        self.assertEqual(out['degradation_reason'], 'no_anchors')
        self.assertEqual(out['diagnostics'], {'status': 'no_anchors', 'rg_calls': 0, 'files_searched': 0})

    def test_missing_and_directory_hints_are_not_file_anchors(self):
        with patch.object(LocatorContext, 'rg_grep_lines') as rg:
            for hint in (self.root, self.root / 'removed.cpp'):
                out = self.ci.search_code('target', mode='find_symbol', anchor_files=[hint])
                self.assert_no_anchors(out)
            rg.assert_not_called()

    @requires_rg
    def test_explicit_global_opt_in_and_non_fast_defaults(self):
        for anchors in ([], [str(self.anchor)]):
            self.ci._crash_anchor_files = anchors
            for mode in ('symbol', 'find_symbol', 'find_references', 'ast'):
                self.assertEqual(self.ci.search(mode, 'target', prefer_anchor_local=False)
                                 ['locations'][0]['source'], 'rg')
            self.assertEqual(self.ci.search_code('target', mode='find_symbol', prefer_anchor_local=False)
                             ['definitions'][0]['source'], 'rg')
            self.assertTrue(self.ci.locate_symbol('target', prefer_anchor_local=False))
        custom = CodeIntelligence([self.root], config={'profile': 'balanced', 'symbol_backend': 'rg'})
        self.assertEqual(custom.search('symbol', 'target')['locations'][0]['source'], 'rg')
        direct = RepoSearchService([str(self.root)], use_ctags_index=False)
        self.assertTrue(direct.execute({'mode': 'find_symbol', 'query': 'target'})['definitions'])

    def test_local_diagnostics_propagate_without_an_unbounded_retry(self):
        backend = import_module('core.intelligence.scope.anchor_local_search')
        for status in ('not_found_in_scope', 'budget_exhausted', 'unavailable_or_timeout', 'definition_found'):
            def search(pattern, files, **kwargs):
                if status == 'unavailable_or_timeout':
                    return None
                if status == 'definition_found' and str(self.impl) in files:
                    return [(str(self.impl), 1, 'int target() { return 1; }')]
                return []

            with self.subTest(status=status), \
                 patch.object(backend, '_MAX_RG_CALLS', 0 if status == 'budget_exhausted' else 12), \
                 patch.object(LocatorContext, 'rg_grep_lines', side_effect=search) as rg, \
                 patch.object(self.ci, '_locator') as locator:
                # Both the accepted explicit hint spellings and stored anchors
                # resolve to the same file. Duplicate hints only consume one slot.
                self.ci._crash_anchor_files = ['removed.cpp']
                outputs = [self.ci.search_code('target', mode='find_symbol', anchors=['anchor.cpp', self.anchor])]
                self.ci._crash_anchor_files = ['anchor.cpp']
                outputs.extend(self.ci.search(mode, 'target') for mode in ('symbol', 'ast'))
                calls = {'not_found_in_scope': 2, 'definition_found': 2,
                         'unavailable_or_timeout': 1, 'budget_exhausted': 0}[status]
                for out in outputs:
                    self.assertEqual(out['diagnostics'], {'status': status, 'files_searched': calls, 'rg_calls': calls})
                    self.assertEqual(out['status'], status)
                    failed = status in ('budget_exhausted', 'unavailable_or_timeout')
                    self.assertEqual(out['success'], not failed)
                    if failed:
                        self.assertTrue(out['degraded'])
                        self.assertEqual(out['degradation_reason'], status)
                self.assertEqual(bool(self.ci.locate_symbol('target')), status == 'definition_found')
                self.assertEqual(rg.call_count, 4 * calls)
                self.assertTrue(all(Path(p).is_file() for call in rg.call_args_list for p in call.args[1]))
                locator.assert_not_called()

    def test_named_fast_keeps_scope_with_overridden_symbol_backend(self):
        custom = CodeIntelligence([self.root], config={'profile': 'fast', 'symbol_backend': 'ctags'})
        with patch.object(LocatorContext, 'ensure_ctags_index') as index:
            self.assert_no_anchors(custom.search('symbol', 'target'))
            index.assert_not_called()

    def test_search_filename_walk_never_builds_index(self):
        nested = self.root / 'nested'
        nested.mkdir()
        (nested / 'impl.cpp').touch()
        (nested / 'myimpl.cpp').touch()
        (nested / 'impl.cpp.old').touch()
        with patch('core.services.code_index_service.get_code_index_for_roots',
                   side_effect=AssertionError('walk backend must not build index')):
            for query in ('impl.cpp', 'nested/impl.cpp', '/different/checkout/impl.cpp', r'build\impl.cpp'):
                result = self.ci.search_filename(query)
                self.assertEqual(result.total, 2)
                self.assertEqual({row.path for row in result.locations}, {str(self.impl), str(nested / 'impl.cpp')})
            self.assertEqual(self.ci.search_filename('').locations, [])

    def test_hybrid_retriever_omits_semantic_and_call_under_fast(self):
        with patch.object(self.ci, 'semantic') as semantic, patch.object(self.ci, 'graph') as graph:
            result = self.ci.retrieve('target', limit=5)
            self.assertEqual(set(result['channels']), {'keyword', 'symbol'})
            self.assertFalse(any('symbol' in row['channels'] for row in result['items']))
            for selection in (['semantic', 'call'], []):
                self.assertEqual(self.ci.retrieve('target', channels=selection)['channels'], [])
            semantic.assert_not_called()
            graph.assert_not_called()

    @requires_rg
    def test_hybrid_uses_preferred_file_as_local_anchor(self):
        out = self.ci.retrieve('target', prefer_files=iter(['anchor.cpp']), channels=['symbol'])
        self.assertEqual([row['file'] for row in out['items']], [str(self.impl)])
        self.assertEqual(out['items'][0]['channels'], ['symbol'])
        self.ci.locate_source('anchor.cpp')
        stale_hint = self.ci.retrieve('target', prefer_files=['removed.cpp'], channels=['symbol'])
        self.assertEqual([row['file'] for row in stale_hint['items']], [str(self.impl)])
