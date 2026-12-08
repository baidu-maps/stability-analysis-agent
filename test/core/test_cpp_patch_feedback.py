"""C++ patch rejection must feed the existing bounded LLM repair loop."""
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

from core.actions.repair_actions import RepairActionDeps
from core.evaluation.patch_static_check import run_patch_static_check
from core.services.repair_pipeline import _run_patch_static_gate
from core.services.repair_edit_loop import resolve_max_repair_edit_rounds


class CppPatchFeedbackTests(unittest.TestCase):
    def setup_case(self, root, patched, original='struct Render { int get() { return 0; } };'):
        header = root / 'Render.h'
        backup = root / 'before.txt'
        header.write_text(patched)
        backup.write_text(original)
        applied = {'success': True, 'applied': [{'file': str(header), 'status': 'applied',
                   'backup_path': str(backup), 'function_signature': 'int Render::get()'}]}
        return header, applied

    def test_reject_extra_qualification_but_not_legal_calls(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            bad = 'struct Render {\npublic:\n int Render::get() { return 1; }\n};'
            header, applied = self.setup_case(root, bad)
            report = run_patch_static_check(applied, code_roots=[tmp])
            self.assertEqual(report['status'], 'failed')
            issue = next(i for i in report['issues'] if i['rule'] == 'cpp_extra_qualification')
            self.assertEqual(issue['line'], 3)
            self.assertIn('Render::get', issue['source_excerpt'])
            header.write_text('struct Render { static int get(); int use() { return Render::get(); } };\n'
                              'int Render::get() { return 1; }\n')
            self.assertNotIn('cpp_extra_qualification', [i['rule'] for i in
                run_patch_static_check(applied, code_roots=[tmp])['issues']])

    def test_comments_strings_friends_and_decltype_are_not_declarations(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            text = ('struct Render {\n int get();\n'
                    ' // int Render::get() {}\n'
                    ' const char* s = "Render::get()";\n'
                    ' using R = decltype(Render::get());\n};\n'
                    'struct Other { friend int Render::get(); };\n')
            _, applied = self.setup_case(root, text)
            self.assertNotIn('cpp_extra_qualification', [i['rule'] for i in
                run_patch_static_check(applied, code_roots=[tmp])['issues']])

    def test_failed_patch_reaches_llm_and_corrected_patch_is_rechecked(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            header, applied = self.setup_case(root, 'struct Render {\n int Render::get() { return 1; }\n};')
            prompts = []
            class Model:
                def chat(self, messages, **kwargs):
                    prompts.append(messages[0]['content'])
                    return SimpleNamespace(content=json.dumps({'summary': 'Remove class qualification', 'edits': [{
                        'file': str(header), 'edit_type': 'function_replacement',
                        'function_signature': 'int Render::get()',
                        'replacement_code': 'int get() { return 1; }'}]}))
            deps = RepairActionDeps(result={}, code_roots=[tmp], report_dir=root/'report', run_id='test',
                                   llm_adapter=Model(), request_record={'max_repair_edit_rounds': 2},
                                   applied_fix_result=applied, changed_files=[str(header)])
            report = _run_patch_static_gate(deps=deps, action_context={}, code_roots=[tmp], report_dir=root/'report')
            self.assertEqual(report['status'], 'passed', report)
            self.assertEqual(len(prompts), 1)
            self.assertIn('cpp_extra_qualification', prompts[0])
            self.assertIn(str(header) + ':2:', prompts[0])
            self.assertIn('int Render::get()', prompts[0])
            self.assertNotIn('int Render::get()', header.read_text())
            self.assertEqual(len(report['edit_rounds']), 1)
            self.assertEqual(Path(applied['applied'][0]['backup_path']).read_text(),
                             'struct Render { int get() { return 0; } };')

    def test_explicit_zero_rounds_disables_retry(self):
        self.assertEqual(resolve_max_repair_edit_rounds({'max_repair_edit_rounds': 0}), 0)

    def test_missing_backup_and_disabled_retry_still_reject_patch(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            header, applied = self.setup_case(root, 'struct Render { int Render::get() { return 1; } };')
            Path(applied['applied'][0]['backup_path']).unlink()
            (root/'report').mkdir()
            deps = RepairActionDeps(result={}, code_roots=[tmp], report_dir=root/'report', run_id='test',
                                   request_record={'max_repair_edit_rounds': 0},
                                   applied_fix_result=applied, changed_files=[str(header)])
            report = _run_patch_static_gate(deps=deps, action_context={}, code_roots=[tmp], report_dir=root/'report')
            self.assertEqual(report['status'], 'failed')
            self.assertEqual(report['edit_rounds'], [])
            self.assertIn('cpp_extra_qualification', [i['rule'] for i in report['issues']])

    def test_full_pipeline_retries_before_sync_and_rolls_back_on_exhaustion(self):
        import os
        import subprocess
        from unittest.mock import patch
        from core.services.repair_pipeline import run_repair_pipeline
        from core.services.git_worktree_manager import cleanup_isolated_workspace
        for recover in [True, False]:
            with self.subTest(recover=recover), tempfile.TemporaryDirectory() as tmp:
                base = Path(tmp)
                root = base/'repo'
                root.mkdir()
                source = root/'Render.h'
                original = 'struct Render {\n int get() { return 0; }\n};\n'
                source.write_text(original)
                for args in [['init', '-q'], ['add', 'Render.h'],
                             ['-c', 'user.email=test@example.com', '-c', 'user.name=test', 'commit', '-qm', 'initial']]:
                    subprocess.run(['git', *args], cwd=root, check=True)
                state = {'calls': 0}
                def apply_fix(**kwargs):
                    target = Path(kwargs['code_roots'][0])/'Render.h'
                    state['target'] = target
                    backup = base/'before.txt'
                    backup.write_text(target.read_text())
                    target.write_text('struct Render {\n int Render::get() { return 1; }\n};\n')
                    return {'success': True, 'applied': [{'file': str(target), 'status': 'applied',
                            'backup_path': str(backup), 'function_signature': 'int Render::get()'}]}
                class Model:
                    def chat(self, messages, **kwargs):
                        state['calls'] += 1
                        # Invalid worktree edits must never be synced before verification.
                        assert source.read_text() == original
                        assert 'cpp_extra_qualification' in messages[0]['content']
                        code = 'int get() { return 2; }' if recover and state['calls'] == 2 else 'int Render::get() { return 3; }'
                        return SimpleNamespace(content=json.dumps({'summary': 'revision', 'edits': [{
                            'file': str(state['target']), 'edit_type': 'function_replacement',
                            'function_signature': 'int Render::get()', 'replacement_code': code}]}))
                with patch.dict(os.environ, {'STABILITY_AGENT_WORKTREE_DIR': str(base/'worktrees')}):
                    outcome = run_repair_pipeline(result={'status': 'success', 'analysis': 'fix', 'code_context': {}},
                        code_roots=[str(root)], report_dir=base/'report', run_id='feedback',
                        verification_config=None, llm_adapter=Model(), apply_fix_fn=apply_fix,
                        request_record={'max_repair_edit_rounds': 2})
                try:
                    self.assertEqual(state['calls'], 2, outcome.applied_fix_result)
                    report = json.loads((base/'report'/'08_patch_static_check.json').read_text())
                    self.assertEqual([r['round_index'] for r in report['edit_rounds']], [0, 1])
                    if recover:
                        self.assertEqual(report['status'], 'passed')
                        self.assertIn('return 2', source.read_text())
                        self.assertNotIn('Render::get', source.read_text())
                    else:
                        self.assertEqual(outcome.verification_result['status'], 'static_check_failed')
                        self.assertFalse(outcome.verification_result['adoptable'])
                        self.assertFalse(outcome.applied_fix_result['success'])
                        self.assertEqual(source.read_text(), original)
                        self.assertEqual(state['target'].read_text(), original)
                finally:
                    if outcome.isolated_workspace:
                        cleanup_isolated_workspace(outcome.isolated_workspace, force=True)
