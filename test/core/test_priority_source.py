import tempfile
import unittest
from pathlib import Path

from core.context.priority_source import prioritize_source
from core.context.context_engine import ContextEngine


def record(file, signature, body, tags=()):
    return {'node': {'file': str(file), 'signature': signature, 'snippet': body.splitlines()},
            'tags': set(tags), 'norm_id': signature, 'priority': 9}


class PrioritySourceTests(unittest.TestCase):
    def test_first_prompt_discovers_writer_and_lock_scope(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            render = root / 'Render.h'
            render.write_text('class Render {\npublic:\n int getNode() { return m_node; }\n};\n')
            (root / 'Render.cpp').write_text('void Render::setNode() { m_node = 2; }\n')
            model = root / 'Model.cpp'
            model.write_text('#include "Render.h"\nint Model::value() { return render.getNode(); }\n'
                             'void Model::paint() { render.setNode(); }\n')
            layer = root / 'Layer.cpp'
            layer.write_text('void Layer::read() { Guard lock(m_backMutex); prepare(); finish(); }\n'
                             'void Layer::prepare() { model.value(); }\n'
                             'void Layer::finish() { Guard lock(m_drawMutex); work(); }\n'
                             'void Layer::paint() { Guard lock(m_drawMutex); model.paint(); }\n')
            records = [record(model, 'int Model::value()', 'int Model::value() { return render.getNode(); }', ['崩溃函数']),
                       record(layer, 'void Layer::read()', 'void Layer::read() { Guard lock(m_backMutex); prepare(); finish(); }', ['栈序保留']),
                       record(model, 'void Noise::irrelevant()', 'void Noise::irrelevant() {' + 'work();'*3000 + '}')]
            selected, audit = prioritize_source(records, [tmp], max_chars=5000)
            names = audit['selected']
            for name in ['getNode', 'Render::setNode', 'Model::paint', 'Layer::paint', 'Layer::finish']:
                self.assertIn(name, names)
            self.assertLess(names.index('Render::setNode'), names.index('Layer::paint'))
            self.assertLessEqual(audit['estimated_chars'], 5000)
            self.assertNotIn('Noise::irrelevant', names)
            self.assertTrue(any('候选' in r['evidence_reason'] for r in selected))

    def test_budget_drops_whole_body_and_no_duplicates(self):
        r = record('/missing.cpp', 'int A::get()', 'int A::get() { return m_value; }', ['崩溃函数'])
        selected, audit = prioritize_source([r, r], [], max_chars=500, seconds=0)
        self.assertEqual(len(selected), 1)
        selected, audit = prioritize_source([r], [], max_chars=10, seconds=0)
        self.assertEqual(selected, [])
        self.assertIn('A::get', audit['omitted'])

    def test_compression_preserves_whole_priority_sources(self):
        code = '### 优先源码 P0: int Model::value()\n- 文件: Model.cpp\nint Model::value() { return m_node; }'
        noise = '### 优先源码 P6: void Noise::work()\n' + 'noise '*400
        text = '## Evidence Contract\nFacts only.\n' + code + '\n' + noise
        compacted = ContextEngine._compress_stable_context(text, 500)
        self.assertIn(code, compacted)
        self.assertNotIn('noise noise', compacted)
        self.assertLessEqual(len(compacted), 500)

    def test_later_stateless_request_keeps_priority_source(self):
        source = "## 函数源码\n### 优先源码 P2: void R::set()\nvoid R::set() { m_node = next; }\n## 本轮任务\nFix."
        folded = ContextEngine._fold_prior_analysis(source, "Need setter coverage.")
        self.assertIn("void R::set() { m_node = next; }", folded)
        self.assertNotIn("本轮不重复粘贴函数体", folded)

    def test_workflow_emits_prioritized_body_once(self):
        from workflows.crash_analysis_workflow import GenericCrashAnalyzeWorkflow
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'Model.cpp'
            body = 'int Model::value() { return m_value; }'
            path.write_text(body)
            node_id = 'func|' + str(path) + '|int Model::value()'
            context = {'crash_summary': {'analysis_entry_function': 'Model::value()',
                                        'analysis_entry_file': str(path), 'node_id': node_id},
                       'graph': {'nodes': [{'id': node_id, 'type': 'function',
                                            'signature': 'int Model::value()', 'file': str(path),
                                            'snippet': [body], 'snippet_start_line': 1}],
                                 'edges': [], 'call_chain_from_code': [{'nodes': [node_id]}]}}
            text = GenericCrashAnalyzeWorkflow()._build_prompt_final_tip(
                {}, {'resolved_frames': []}, context,
                problem={'intel_profile': 'fast', 'code_roots': [tmp]})
            self.assertIn('### 优先源码 P0:', text)
            self.assertEqual(text.count(body), 1)
            self.assertIn('priority_source', context['diagnostics']['prompt_context_meta'])
