"""Regressions for autonomous retrieval, unrelated writers and JSON output."""
import json
import tempfile
import unittest
from unittest.mock import MagicMock, patch
from pathlib import Path

from core.intelligence import CodeIntelligence
from core.intelligence.coding.code_request_executor import CodeRequestExecutor
from core.intelligence.coding.llm_code_request import LLMCodeRequest
from core.evaluation.base import EvaluationSubject
from core.evaluation.gates import PatchApplyabilityGate, WritePathCompletenessGate
from core.evaluation.toctou_write_completeness import should_revise_for_incomplete_write_fixes
from core.reasoning.analyze_pipeline import merge_analyze_prepare_result
from core.reasoning.agent_context_loop import ContextLoopResult
from core.orchestration.llm.llm_adapter import LLMResponse


class CrashCasePipelineRegressions(unittest.TestCase):
    def test_read_file_resolves_unique_basename_and_preserves_failure(self):
        from core.context.context_repo_search_resolver import ReadFileContextResolver
        from core.context.repo_search import RepoSearchService
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)/'inc'
            folder.mkdir()
            (folder/'Render.h').write_text('class Render {};\n')
            resolver = ReadFileContextResolver(code_roots=[tmp])
            found = resolver.resolve({'type': 'read_file', 'file': 'Render.h'})
            self.assertTrue(found['success'])
            self.assertIn('class Render {};', found['snippet'])
            self.assertFalse(resolver.resolve({'type': 'read_file', 'file': 'Missing.h'})['success'])
            self.assertFalse(RepoSearchService([tmp]).execute({'mode': 'read_file', 'file_path': 'Missing.h'})['success'])

    def test_fast_thread_requests_never_build_global_graph(self):
        from core.context.context_engine import ContextEngine, ContextEngineConfig, ContextResolverRegistry
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp)/'Node.cpp'
            source.write_text('void Node::write() { m_node.reset(); }\n')
            ci = CodeIntelligence([tmp], config='fast')
            ci._crash_anchor_files = [str(source)]
            engine = ContextEngine(ContextEngineConfig(), ContextResolverRegistry([]))
            engine.code_intelligence = ci
            with patch.object(ci, 'thread_model') as model, patch.object(ci, 'knowledge') as knowledge:
                for kind in ['thread_affinity', 'lock_coverage', 'call_path']:
                    out = engine.resolve_via_intelligence({'type': kind, 'symbol': 'm_node'})
                    self.assertFalse(out['success'])
                    self.assertIn('m_node.reset', out['content'])
                model.assert_not_called()
                knowledge.assert_not_called()

    def test_model_wait_does_not_consume_retrieval_budget(self):
        from core.reasoning.analyze_pipeline import run_analyze_context_loop
        from core.context.context_engine import ContextResolverRegistry
        clock = [0.0]
        callbacks = {}
        def registry(**kwargs):
            callbacks['resolve'] = kwargs['code_resolver']
            return ContextResolverRegistry([])
        def retrieve(requests, *args, **kwargs):
            clock[0] += 2
            return [{'request': requests[0], 'success': True, 'content': 'source'}]
        def loop(**kwargs):
            clock[0] += 180  # Model response, not source lookup.
            self.assertTrue(callbacks['resolve']({'type': 'function', 'symbol': 'a'})['success'])
            clock[0] += 180
            self.assertTrue(callbacks['resolve']({'type': 'function', 'symbol': 'b'})['success'])
            self.assertFalse(callbacks['resolve']({'type': 'function', 'symbol': 'c'})['success'])
            return ContextLoopResult('done', 'prompt')
        context = MagicMock()
        context.config = {}
        context.select_prompt = lambda p: p
        context.observations = None
        with patch('time.monotonic', side_effect=lambda: clock[0]), \
             patch('core.reasoning.analyze_pipeline.build_context_resolver_registry', side_effect=registry), \
             patch('core.reasoning.analyze_pipeline.CodeContextRequestResolver.resolve_requests', side_effect=retrieve), \
             patch('core.reasoning.analyze_pipeline.run_agent_context_loop', side_effect=loop):
            run_analyze_context_loop(context=context, prepare={'initial_prompt': 'prompt', 'code_roots': []},
                                     problem={'scope': 'full', 'code_context_timeout_sec': 3})

    def test_fast_source_and_ambiguous_candidates_reach_prompt(self):
        from core.context.context_request_contract import format_context_resolution
        from core.context.context_engine import ContextEngine, ContextEngineConfig, ContextResolverRegistry
        engine = ContextEngine(ContextEngineConfig(), ContextResolverRegistry([]),
                               format_resolution=format_context_resolution)
        for kind, success in [('function', True), ('class', True), ('function', False)]:
            result = {'request': {'type': kind, 'symbol': 'Node'}, 'context_type': kind,
                      'provider': 'code-request-fast', 'success': success,
                      'content': 'void Node::set() { m_node = next; }',
                      'error': '' if success else 'ambiguous_definitions'}
            delta = engine.evidence_delta([result], round_index=1)
            self.assertIn('m_node = next', delta[0]['content'])
            if not success:
                self.assertIn('候选证据', delta[0]['content'])
                self.assertEqual(delta[0]['kind'], 'context_result')

    def test_short_method_and_separate_include_tree_without_file_hint(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            src = root / 'src/model'
            inc = root / 'inc/render'
            src.mkdir(parents=True)
            inc.mkdir(parents=True)
            anchor = src / 'Model.cpp'
            anchor.write_text('#include "RenderObjects.h"\nvoid Model::read() {}\n')
            (inc / 'RenderObjects.h').write_text('class RenderBase {\npublic:\n void setNode();\n};\n')
            (inc / 'RenderObjects.cpp').write_text('void RenderBase::setNode() {\n m_node = next;\n}\n')
            ci = CodeIntelligence([tmp], config='fast')
            ci._crash_anchor_files = [str(anchor)]
            ex = CodeRequestExecutor(ci)
            result = ex.execute(LLMCodeRequest(symbol='setNode'))
            self.assertEqual(result.status, 'found')
            self.assertIn('m_node = next', result.content)
            alternative = ex.execute(LLMCodeRequest(symbol='RenderObjects::setNode'))
            self.assertEqual(alternative.status, 'degraded')
            self.assertIn('RenderBase::setNode', alternative.content)
            self.assertIn('requested_owner_not_found', alternative.reason)
            result = ex.execute(LLMCodeRequest(type='class', symbol='RenderObjects'))
            self.assertEqual(result.status, 'degraded')
            self.assertIn('class RenderBase', result.content)
            self.assertIn('named_type_unverified', result.reason)

    def test_overloads_return_evidence_without_picking_one(self):
        with tempfile.TemporaryDirectory() as tmp:
            p = Path(tmp)/'Model.cpp'
            p.write_text('void A::setNode() { x=1; }\nvoid B::setNode() { y=2; }\n')
            ci = CodeIntelligence([tmp], config='fast')
            ci._crash_anchor_files = [str(p)]
            result = CodeRequestExecutor(ci).execute(LLMCodeRequest(symbol='setNode'))
            self.assertEqual(result.status, 'degraded')
            self.assertIn('A::setNode', result.content)
            self.assertIn('B::setNode', result.content)

    def test_manual_review_is_not_patch_proposal(self):
        subject = EvaluationSubject(analysis_text='存在竞态假设。\n### 修复代码\n无法生成修复代码，需人工处理。',
                                    next_action_kind='manual_review', apply_ai_fixes=True)
        self.assertFalse(subject.proposes_fix)
        self.assertEqual(PatchApplyabilityGate().check(subject).status, 'skipped')
        self.assertEqual(WritePathCompletenessGate().check(subject).status, 'skipped')

    def test_gate_requires_writer_of_same_member(self):
        prompt = ('### 写路径函数源码（压缩保活）\n'
                  '#### 写路径函数源码: void X::Unrelated()\n'
                  '- 完整性: 完整函数体\nvoid X::Unrelated() { m_other.clear(); }\n'
                  '#### 写路径函数源码: void X::Writer()\n'
                  '- 完整性: 完整函数体\nvoid X::Writer() { m_node.reset(); }\n')
        analysis = ('存在共享成员竞态。\n## 修复代码\n```cpp\n'
                    'void X::Reader() {\n m_lock.Lock();\n auto node=m_node;\n m_lock.Unlock();\n}\n```')
        self.assertEqual(should_revise_for_incomplete_write_fixes(prompt=prompt, analysis=analysis), ['void X::Writer()'])

    def test_loop_result_is_json_serializable(self):
        response = LLMResponse(content='analysis', usage={'total_tokens': 10})
        out = merge_analyze_prepare_result({'status': 'success', '_llm_response': response},
                                          ContextLoopResult('analysis', 'prompt', last_response=response))
        self.assertEqual(json.loads(json.dumps(out))['analysis'], 'analysis')
        self.assertNotIn('_llm_response', out)

    def test_cli_drops_repair_router_handle_before_json(self):
        from cli.main import _reportable_analysis_result
        result = {'status': 'success', '_llm_router_state': object(),
                  '_llm_response': LLMResponse('done'), 'metadata': {'model': 'test'}}
        public = json.loads(json.dumps(_reportable_analysis_result(result)))
        self.assertEqual(public, {'status': 'success', 'metadata': {'model': 'test'}})
