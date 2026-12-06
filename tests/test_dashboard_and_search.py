from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from project_memory import cli
from project_memory.bootstrap import init
from project_memory.common import PMError
from project_memory.coordination import create_goal, defect_list, iter_runs, load_goal, start_run, verify_run
from project_memory.execution import run_command
from project_memory.workbench import SUPPORTED_ACTIONS, WORKBENCH_REDLINES, execute_workbench_action
from project_memory.dashboard import (
    CSP_HEADER,
    create_dashboard_server,
    dashboard_data,
    dashboard_html,
    dashboard_url,
)
from project_memory.experience import guide_markdown, guide_report
from project_memory.graph import build_graph, lexical_search, terms


class DashboardAndSearchTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='pm-dash-')
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        subprocess.run(['git', '-C', str(self.repo), 'init', '-q'], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'config', 'user.email', 'test@example.invalid'], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'config', 'user.name', 'Test'], check=True)
        (self.repo / 'README.md').write_text('# Demo\n', encoding='utf-8')
        subprocess.run(['git', '-C', str(self.repo), 'add', 'README.md'], check=True)
        subprocess.run(['git', '-C', str(self.repo), 'commit', '-qm', 'baseline'], check=True)

    def invoke(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main(list(args))
        return code, stdout.getvalue(), stderr.getvalue()

    def test_terms_splits_snake_and_camel_while_preserving_plain_words(self):
        self.assertEqual(terms('alpha beta'), ['alpha', 'beta'])
        t_snake = terms('trust_anchors last_verified_at')
        self.assertIn('trust_anchors', t_snake)
        self.assertIn('trust', t_snake)
        self.assertIn('anchors', t_snake)
        self.assertIn('verified', t_snake)
        t_camel = terms('ProjectMemoryDashboard')
        self.assertIn('projectmemorydashboard', t_camel)
        self.assertIn('project', t_camel)
        self.assertIn('memory', t_camel)
        self.assertIn('dashboard', t_camel)

    def test_lexical_search_bilingual_synonyms_and_title_boost(self):
        graph = {'nodes': [
            {
                'id': 'DOC:docs/body-only.md', 'type': 'document', 'path': 'docs/body-only.md',
                'title': 'Misc Notes', 'status': 'current', 'authority': 'canonical',
                'text': 'Random note mentioning trust_anchors once in passing.',
            },
            {
                'id': 'DOC:docs/trust_anchors.md', 'type': 'document', 'path': 'docs/trust_anchors.md',
                'title': 'Trust Anchors Design', 'status': 'current', 'authority': 'canonical',
                'text': 'How external signing anchors work.',
            },
            {
                'id': 'DOC:docs/isolation-zh.md', 'type': 'document', 'path': 'docs/isolation-zh.md',
                'title': '执行隔离说明', 'status': 'current', 'authority': 'canonical',
                'text': '使用 Linux Bubblewrap 进行进程与网络隔离。',
            },
            {
                'id': 'DOC:docs/auth-en.md', 'type': 'document', 'path': 'docs/auth-en.md',
                'title': 'Authentication Policy', 'status': 'current', 'authority': 'canonical',
                'text': 'Token authentication rules for read-only endpoints.',
            },
        ]}
        ranked = lexical_search(graph, 'trust anchors')
        self.assertEqual(ranked[0]['id'], 'DOC:docs/trust_anchors.md')

        syn_en_to_zh = lexical_search(graph, 'sandbox')
        self.assertTrue(any(r['id'] == 'DOC:docs/isolation-zh.md' for r in syn_en_to_zh))
        iso_hit = next(r for r in syn_en_to_zh if r['id'] == 'DOC:docs/isolation-zh.md')
        self.assertIn('expanded_terms', iso_hit)

        syn_zh_to_en = lexical_search(graph, '权限')
        self.assertTrue(any(r['id'] == 'DOC:docs/auth-en.md' for r in syn_zh_to_en))

    def test_dashboard_data_is_read_only_on_uninitialized_workspace_and_rich_repo(self):
        with tempfile.TemporaryDirectory(prefix='pm-nogit-') as raw:
            workspace = Path(raw)
            (workspace / 'notes.md').write_text('# Notes\n', encoding='utf-8')
            before = sorted(p.relative_to(workspace).as_posix() for p in workspace.rglob('*'))
            data = dashboard_data(workspace)
            after = sorted(p.relative_to(workspace).as_posix() for p in workspace.rglob('*'))
        self.assertEqual(before, after)
        self.assertEqual(data['kind'], 'project_dashboard_report')
        self.assertTrue(data['read_only'])
        self.assertIsNone(data['repo']['git_head'])
        self.assertFalse(data['repo']['initialized'])

        init(self.repo, 'agents')
        create_goal(self.repo, 'G-DASH', '可视化看板', '补齐只读图形视图', '提供只读面板', 'team',
                    ['支持静态导出与本机预览'], status='active', approved_by='lead@example.com')
        head = subprocess.run(['git', '-C', str(self.repo), 'rev-parse', 'HEAD'],
                              check=True, capture_output=True, text=True).stdout.strip()
        start_run(self.repo, 'G-DASH', 'T-1', 'run-1', 'codex', 'openai', 'gpt-5', 'sess-1',
                  base_sha=head)
        before_rich = sorted(p.relative_to(self.repo).as_posix() for p in self.repo.rglob('*'))
        rich = dashboard_data(self.repo)
        after_rich = sorted(p.relative_to(self.repo).as_posix() for p in self.repo.rglob('*'))
        self.assertEqual(before_rich, after_rich)
        self.assertEqual(len(rich['goals']), 1)
        self.assertEqual(len(rich['runs']), 1)
        self.assertGreater(len(rich['graph']['nodes']), 0)
        self.assertEqual(rich['activity']['days'], 84)
        self.assertEqual(len(rich['activity']['cells']), 84)
        self.assertGreaterEqual(rich['activity']['total_commits'], 1)
        self.assertGreaterEqual(rich['activity']['total_memory_events'], 2)

    def test_dashboard_html_escapes_untrusted_script_and_html_payloads(self):
        init(self.repo, 'none')
        evil = '</script><script>alert(1)</script><img src=x onerror=alert(2)>'
        create_goal(self.repo, 'G-XSS', f'Title {evil}', 'bg', f'Outcome {evil}', 'owner', ['C1'],
                    status='proposed')
        report = dashboard_data(self.repo)
        html = dashboard_html(report, live=False)
        self.assertNotIn('</script><script>alert(1)</script>', html)
        self.assertNotIn('<img src=x onerror=alert(2)>', html)
        self.assertIn('\\u003c/script\\u003e\\u003cscript\\u003ealert(1)', html)

    def test_dashboard_server_enforces_loopback_and_read_only_http(self):
        init(self.repo, 'agents')
        (self.repo / 'docs/isolation-note.md').write_text(
            '---\nid: DOC-ISO\nkind: canonical\ntitle: 隔离架构\nstatus: current\nowner: team\n---\n\n'
            'Linux 使用 Bubblewrap 隔离执行。\n',
            encoding='utf-8',
        )
        for bad_host in ('0.0.0.0', '192.168.1.10', 'example.com', ''):
            with self.subTest(host=bad_host):
                with self.assertRaises(PMError) as caught:
                    create_dashboard_server(self.repo, host=bad_host, port=0)
                self.assertEqual(caught.exception.code, 'DASHBOARD_HOST_REJECTED')

        with self.assertRaises(PMError) as bad_port:
            create_dashboard_server(self.repo, host='127.0.0.1', port=70000)
        self.assertEqual(bad_port.exception.code, 'INVALID_PORT')

        server = create_dashboard_server(self.repo, host='127.0.0.1', port=0)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = dashboard_url(server, '127.0.0.1').rstrip('/')
            with urllib.request.urlopen(f'{base}/') as resp:
                self.assertEqual(resp.status, 200)
                self.assertIn('text/html', resp.headers['Content-Type'])
                self.assertEqual(resp.headers['Content-Security-Policy'], CSP_HEADER)
                self.assertEqual(resp.headers['X-Frame-Options'], 'DENY')
                self.assertEqual(resp.headers['X-Content-Type-Options'], 'nosniff')
                body = resp.read().decode('utf-8')
                self.assertIn('Project Memory', body)

            with urllib.request.urlopen(f'{base}/api/dashboard') as resp:
                self.assertEqual(resp.status, 200)
                payload = json.loads(resp.read().decode('utf-8'))
                self.assertEqual(payload['kind'], 'project_dashboard_report')
                self.assertTrue(payload['read_only'])

            with urllib.request.urlopen(f'{base}/api/search?q=sandbox') as resp:
                self.assertEqual(resp.status, 200)
                search_res = json.loads(resp.read().decode('utf-8'))
                self.assertTrue(any('isolation-note.md' in r['path'] for r in search_res['results']))

            with urllib.request.urlopen(f'{base}/api/health') as resp:
                self.assertEqual(resp.status, 200)
                health = json.loads(resp.read().decode('utf-8'))
                self.assertTrue(health['ok'])
                self.assertTrue(health['read_only'])

            for method in ('POST', 'PUT', 'DELETE', 'PATCH'):
                req = urllib.request.Request(f'{base}/api/dashboard', method=method, data=b'{}')
                with self.assertRaises(urllib.error.HTTPError) as err:
                    urllib.request.urlopen(req)
                self.assertEqual(err.exception.code, 405)
                err_payload = json.loads(err.exception.read().decode('utf-8'))
                self.assertEqual(err_payload['code'], 'READ_ONLY_DASHBOARD')

            with self.assertRaises(urllib.error.HTTPError) as not_found:
                urllib.request.urlopen(f'{base}/../README.md')
            self.assertEqual(not_found.exception.code, 404)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

    def test_dashboard_and_guide_cli_entrypoints(self):
        init(self.repo, 'agents')
        out_html = self.repo / 'dashboard-export.html'
        code, stdout, stderr = self.invoke('dashboard', '--repo', str(self.repo), '--output', str(out_html))
        self.assertEqual((code, stderr), (0, ''))
        meta = json.loads(stdout)
        self.assertEqual(meta['kind'], 'dashboard_export_result')
        self.assertTrue(out_html.is_file())
        self.assertIn('pm-dashboard-data', out_html.read_text(encoding='utf-8'))

        code, stdout, stderr = self.invoke('--json-errors', 'dashboard', '--repo', str(self.repo),
                                           '--serve', '--output', str(out_html))
        self.assertEqual((code, stdout), (1, ''))
        self.assertEqual(json.loads(stderr)['code'], 'INVALID_ARGUMENTS')

        code, stdout, stderr = self.invoke('--json-errors', 'dashboard', '--repo', str(self.repo),
                                           '--writable')
        self.assertEqual((code, stdout), (1, ''))
        self.assertEqual(json.loads(stderr)['code'], 'INVALID_ARGUMENTS')

        code, stdout, stderr = self.invoke('guide', '--repo', str(self.repo), '--tier', 'starter',
                                           '--format', 'json')
        self.assertEqual((code, stderr), (0, ''))
        guide_data = json.loads(stdout)
        self.assertEqual(guide_data['kind'], 'command_guide_report')
        self.assertEqual([t['id'] for t in guide_data['tiers']], ['starter'])
        md = guide_markdown(guide_report(self.repo, tier='all'))
        self.assertIn('5 分钟轻量日常', md)
        self.assertIn('dashboard', md)

        help_text = cli.parser().format_help()
        self.assertIn('命令分层速查', help_text)
        self.assertIn('5 分钟轻量日常', help_text)
        self.assertIn('dashboard', help_text)
        self.assertIn('guide', help_text)
        self.assertIn('--writable', cli.parser()._subparsers._group_actions[0].choices['dashboard'].format_help())

    def test_workbench_writable_server_guards_and_actions_e2e(self):
        self.assertEqual(len(WORKBENCH_REDLINES), 4)
        self.assertIn('handoff', SUPPORTED_ACTIONS)

        # Standalone / read-only HTML must never contain a write token.
        ro_html = dashboard_html(dashboard_data(self.repo), live=True, writable=False, write_token='secret')
        self.assertIn('WRITABLE_MODE = false', ro_html)
        self.assertNotIn('secret', ro_html)

        server = create_dashboard_server(self.repo, host='127.0.0.1', port=0, writable=True)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            base = dashboard_url(server, '127.0.0.1').rstrip('/')
            port = server.server_address[1]
            token = server.write_token
            self.assertTrue(token and len(token) >= 32)

            with urllib.request.urlopen(f'{base}/api/health') as resp:
                health = json.loads(resp.read().decode('utf-8'))
                self.assertTrue(health['ok'])
                self.assertFalse(health['read_only'])
                self.assertTrue(health['writable'])

            with urllib.request.urlopen(f'{base}/') as resp:
                html = resp.read().decode('utf-8')
                self.assertIn('WRITABLE_MODE = true', html)
                self.assertIn(token, html)
                self.assertIn('tab-btn-workbench', html)

            def post_action(action, payload, *, headers=None, method='POST', raw_body=None):
                data = raw_body if raw_body is not None else json.dumps(payload).encode('utf-8')
                hdrs = {
                    'Content-Type': 'application/json',
                    'Origin': base,
                    'Sec-Fetch-Site': 'same-origin',
                    'X-PM-Write-Token': token,
                }
                if headers is not None:
                    hdrs = headers
                req = urllib.request.Request(f'{base}/api/actions/{action}', method=method, data=data, headers=hdrs)
                with urllib.request.urlopen(req) as resp:
                    return resp.status, json.loads(resp.read().decode('utf-8'))

            # Security negative tests: missing/wrong token, bad Host, foreign Origin, null Origin,
            # Sec-Fetch-Site: cross-site, non-JSON content-type, unsupported PUT, oversized body.
            bad_cases = [
                ('missing_token', {'Content-Type': 'application/json', 'Origin': base}, 'POST', None, 403, 'INVALID_WRITE_TOKEN'),
                ('wrong_token', {'Content-Type': 'application/json', 'Origin': base, 'X-PM-Write-Token': 'wrong'}, 'POST', None, 403, 'INVALID_WRITE_TOKEN'),
                ('bad_host', {'Host': 'evil.example:8765', 'Content-Type': 'application/json', 'X-PM-Write-Token': token}, 'POST', None, 403, 'FORBIDDEN_HOST'),
                ('wrong_port_host', {'Host': f'127.0.0.1:{port + 1}', 'Content-Type': 'application/json', 'X-PM-Write-Token': token}, 'POST', None, 403, 'FORBIDDEN_HOST'),
                ('foreign_origin', {'Content-Type': 'application/json', 'Origin': 'http://evil.example', 'X-PM-Write-Token': token}, 'POST', None, 403, 'FORBIDDEN_ORIGIN'),
                ('null_origin', {'Content-Type': 'application/json', 'Origin': 'null', 'X-PM-Write-Token': token}, 'POST', None, 403, 'FORBIDDEN_ORIGIN'),
                ('cross_site', {'Content-Type': 'application/json', 'Origin': base, 'Sec-Fetch-Site': 'cross-site', 'X-PM-Write-Token': token}, 'POST', None, 403, 'FORBIDDEN_ORIGIN'),
                ('bad_ctype', {'Content-Type': 'text/plain', 'Origin': base, 'X-PM-Write-Token': token}, 'POST', b'{}', 415, 'UNSUPPORTED_MEDIA_TYPE'),
                ('put_method', {'Content-Type': 'application/json', 'Origin': base, 'X-PM-Write-Token': token}, 'PUT', b'{}', 405, 'METHOD_NOT_ALLOWED'),
                ('oversized', {'Content-Type': 'application/json', 'Origin': base, 'X-PM-Write-Token': token}, 'POST', b'{' + b' ' * 70000 + b'}', 413, 'PAYLOAD_TOO_LARGE'),
            ]
            for name, hdrs, meth, raw, exp_status, exp_code in bad_cases:
                with self.subTest(guard=name):
                    with self.assertRaises(urllib.error.HTTPError) as err:
                        post_action('handoff', {}, headers=hdrs, method=meth, raw_body=raw)
                    self.assertEqual(err.exception.code, exp_status)
                    err_obj = json.loads(err.exception.read().decode('utf-8'))
                    self.assertEqual(err_obj['code'], exp_code)

            # Governance redlines must always fail closed (HTTP 403).
            for blocked_action, blocked_payload in [
                ('approval', {}),
                ('goal-transition', {}),
                ('verify', {}),
                ('test-run', {}),
                ('goal-create', {'id': 'G-BAD', 'title': 't', 'outcome': 'o', 'owner': 'me', 'criteria': ['C1'], 'status': 'active'}),
                ('defect-update', {'defect_id': 'D-1', 'status': 'verified'}),
            ]:
                with self.subTest(blocked=blocked_action):
                    with self.assertRaises(urllib.error.HTTPError) as err:
                        post_action(blocked_action, blocked_payload)
                    self.assertEqual(err.exception.code, 403)
                    self.assertEqual(json.loads(err.exception.read().decode('utf-8'))['code'], 'WORKBENCH_GOVERNANCE_BLOCKED')

            # End-to-end interactive workflow through HTTP workbench actions:
            st, r_init = post_action('init', {'install': 'none', 'profile': 'full'})
            self.assertEqual((st, r_init['ok']), (200, True))
            self.assertTrue((self.repo / '.project-memory/config.json').is_file())

            st, r_adr = post_action('decision', {
                'title': 'Use Loopback Workbench Token',
                'topic': 'security',
                'issue': 80,
                'owner': 'team',
                'rationale': 'Protect local writes against CSRF.',
            })
            self.assertEqual((st, r_adr['result']['status']), (200, 'proposed'))
            self.assertTrue((self.repo / r_adr['result']['path']).is_file())

            st, r_doc = post_action('new-doc', {
                'id': 'DOC-WB-001',
                'title': '工作台使用说明',
                'kind': 'canonical',
                'status': 'draft',
                'owner': 'team',
                'path': 'docs/workbench-guide.md',
            })
            self.assertEqual((st, r_doc['result']['status']), (200, 'draft'))
            self.assertTrue((self.repo / 'docs/workbench-guide.md').is_file())

            st, r_goal_dry = post_action('goal-create', {
                'id': 'G-WB-1',
                'title': '工作台交付',
                'outcome': '支持本地表单交互',
                'owner': 'team',
                'criteria': '支持 handoff 与 goal create',
                'dry_run': True,
            })
            self.assertEqual((st, r_goal_dry['dry_run']), (200, True))
            self.assertFalse((self.repo / '.project-memory/goals/G-WB-1.json').exists())

            st, r_goal = post_action('goal-create', {
                'id': 'G-WB-1',
                'title': '工作台交付',
                'outcome': '支持本地表单交互',
                'owner': 'team',
                'criteria': '支持 handoff 与 goal create',
                'dry_run': False,
            })
            self.assertEqual((st, r_goal['result']['goal']['status']), (200, 'proposed'))
            self.assertEqual(load_goal(self.repo, 'G-WB-1')['status'], 'proposed')

            st, r_ho = post_action('handoff', {
                'task': 'T-WB-1',
                'agent': 'human-workbench',
                'run_id': 'run-ho-1',
                'completed': '填写交接表单',
                'remaining': '独立验证',
            })
            self.assertEqual((st, r_ho['result']['status']), (200, 'reported_unverified'))
            self.assertIn('project-memory handoff --repo .', r_ho['cli_equivalent'])

            st, r_run = post_action('run-start', {
                'goal_id': 'G-WB-1',
                'task': 'T-WB-1',
                'run_id': 'run-exec-1',
                'agent': 'codex',
                'model_provider': 'openai',
                'model_id': 'gpt-5',
            })
            self.assertEqual((st, r_run['result']['run']['status']), (200, 'running'))

            st, r_cp = post_action('run-checkpoint', {
                'task': 'T-WB-1',
                'run_id': 'run-exec-1',
                'completed': '步骤 1 完成',
                'remaining': '步骤 2 待收尾',
                'note': 'checkpoint via UI',
            })
            self.assertEqual((st, r_cp['result']['created']), (200, True))

            st, r_fin = post_action('run-finish', {
                'task': 'T-WB-1',
                'run_id': 'run-exec-1',
                'completed': '全部表单验证完成',
                'remaining': '等待独立核验',
                'status': 'submitted',
            })
            self.assertEqual((st, r_fin['result']['run']['status']), (200, 'submitted'))

            st, r_sync = post_action('sync-tooling', {'write': False})
            self.assertEqual((st, r_sync['dry_run']), (200, True))

            st, r_rec = post_action('reconcile', {})
            self.assertEqual((st, r_rec['result']['kind']), (200, 'knowledge_reconciliation'))

            head = subprocess.run(['git', '-C', str(self.repo), 'rev-parse', 'HEAD'],
                                  check=True, capture_output=True, text=True).stdout.strip()
            start_run(self.repo, 'G-WB-1', 'T-WB-1', 'run-ver-1', 'verifier', 'anthropic', 'claude', base_sha=head, role='verifier')
            receipt = run_command(self.repo, [sys.executable, '-c', 'import sys; sys.exit(1)'], head, executed_by='verifier')
            v_fail = verify_run(
                self.repo, 'run-exec-1', 'run-ver-1', 'smoke', 'fail', 'locally_observed',
                test_receipt=receipt['path'],
                findings=[{'severity': 'medium', 'file': 'README.md', 'line': 1, 'summary': 'need note', 'repro': 'open'}],
            )
            defect_id = v_fail['defects'][0]['defect_id']
            st, r_def = post_action('defect-update', {
                'defect_id': defect_id,
                'status': 'fixed',
                'fixed_in_sha': head,
                'note': 'fixed via workbench',
            })
            self.assertEqual((st, r_def['result']['defect']['status']), (200, 'fixed'))
            self.assertEqual(defect_list(self.repo)['defects'][0]['status'], 'fixed')

            with urllib.request.urlopen(f'{base}/api/dashboard') as resp:
                live_data = json.loads(resp.read().decode('utf-8'))
                self.assertEqual(len(live_data['goals']), 1)
                self.assertEqual(len(live_data['runs']), 2)
                self.assertEqual(live_data['defects'][0]['status'], 'fixed')
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)

        with self.assertRaises(PMError) as unk:
            execute_workbench_action(self.repo, 'nonexistent', {})
        self.assertEqual(unk.exception.code, 'UNKNOWN_ACTION')

    def test_workbench_suggestions_git_and_non_git_fallback(self):
        import shutil
        from project_memory.workbench import _suggest_task_from_branch, workbench_suggestions

        self.assertEqual(_suggest_task_from_branch('main'), 'daily-work')
        self.assertEqual(_suggest_task_from_branch('dev/v1.0'), 'daily-work')
        self.assertEqual(_suggest_task_from_branch('fix/issue-325-auth'), '325')
        self.assertEqual(_suggest_task_from_branch('feat/auth-refresh'), 'feat-auth-refresh')

        subprocess.run(['git', '-C', str(self.repo), 'checkout', '-b', 'feat/auth-refresh'], check=True, capture_output=True)
        (self.repo / 'README.md').write_text('# Demo\nupdated line\n', encoding='utf-8')
        (self.repo / 'notes_draft.txt').write_text('wip\n', encoding='utf-8')

        sug = workbench_suggestions(self.repo)
        self.assertEqual(sug['kind'], 'workbench_suggestions')
        self.assertEqual(sug['source'], 'local_git')
        self.assertEqual(sug['branch'], 'feat/auth-refresh')
        self.assertTrue(sug['head_sha'])
        self.assertIn('README.md', sug['changed_files'])
        self.assertIn('notes_draft.txt', sug['changed_files'])
        self.assertEqual(sug['suggested_task'], 'feat-auth-refresh')
        self.assertEqual(sug['suggested_handoff']['task'], 'feat-auth-refresh')
        self.assertTrue(any('README.md' in line for line in sug['suggested_handoff']['completed']))
        self.assertTrue(sug['suggested_handoff']['remaining'])
        self.assertIn('README.md', sug['suggested_handoff']['evidence'])
        self.assertEqual(len(sug['ai_prompts']), 3)
        self.assertTrue(all(item.get('prompt') for item in sug['ai_prompts']))

        # Non-Git workspace degrades gracefully without error
        plain_dir = Path(tempfile.mkdtemp(prefix='pm-plain-ws-'))
        try:
            init(plain_dir, install='none')
            plain_sug = workbench_suggestions(plain_dir)
            self.assertEqual(plain_sug['source'], 'workspace_default')
            self.assertIsNone(plain_sug['branch'])
            self.assertEqual(plain_sug['changed_files'], [])
            self.assertEqual(plain_sug['suggested_task'], 'daily-work')
            self.assertEqual(len(plain_sug['ai_prompts']), 3)
        finally:
            shutil.rmtree(plain_dir, ignore_errors=True)

    def test_dashboard_v16_onboarding_and_suggestions_endpoint(self):
        data = dashboard_data(self.repo)
        self.assertIn('workbench_suggestions', data)
        html = dashboard_html(data, live=True, writable=True, write_token='tok-test-16')
        for marker in (
            'onboarding-3step-card',
            'wb-mode-simple',
            'wb-mode-expert',
            'wb-git-prefill-btn',
            'wb-advanced-fields',
            'friendlyStatus',
            'FRIENDLY_STATUS_MAP',
        ):
            self.assertIn(marker, html)

        # Verify GET /api/workbench/suggestions on both read-only and writable servers
        for writable_flag in (False, True):
            with self.subTest(writable=writable_flag):
                server = create_dashboard_server(self.repo, port=0, writable=writable_flag)
                base = dashboard_url(server, '127.0.0.1').rstrip('/')
                thread = threading.Thread(target=server.serve_forever, daemon=True)
                thread.start()
                try:
                    with urllib.request.urlopen(f'{base}/api/workbench/suggestions') as resp:
                        self.assertEqual(resp.status, 200)
                        body = json.loads(resp.read().decode('utf-8'))
                        self.assertEqual(body['kind'], 'workbench_suggestions')
                        self.assertEqual(body['source'], 'local_git')
                        self.assertEqual(len(body['ai_prompts']), 3)
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=3)

    def test_v17_relay_pack_timeline_and_inject_agent_rules(self):
        from project_memory.workbench import (
            build_context_pack,
            collect_memory_timeline,
            inject_agent_rules,
            list_handoffs,
        )

        init(self.repo, 'agents')
        subprocess.run(['git', '-C', str(self.repo), 'checkout', '-qb', 'feat/issue-77-memory'], check=True, capture_output=True)
        (self.repo / 'README.md').write_text('# Demo\nrelay test\n', encoding='utf-8')

        # Write a handoff via workbench action and verify immediate timeline + relay pack inclusion
        res_ho = execute_workbench_action(self.repo, 'handoff', {
            'task': '77',
            'agent': 'human-workbench',
            'run_id': 'run-v17-1',
            'completed': '重构为日常记忆优先工作区',
            'remaining': '补充端到端验证',
            'evidence': 'README.md',
        })
        self.assertTrue(res_ho['ok'])

        handoffs = list_handoffs(self.repo)
        self.assertEqual(len(handoffs), 1)
        self.assertEqual(handoffs[0]['task'], '77')
        self.assertIn('重构为日常记忆优先工作区', handoffs[0]['completed'])

        timeline = collect_memory_timeline(self.repo)
        self.assertTrue(any(item['kind'] == 'handoff' and item['task'] == '77' for item in timeline))
        self.assertTrue(any(item['kind'] == 'doc' and item.get('is_entry') for item in timeline))

        # CLI relay markdown + json + max-chars
        code, md_out, err = self.invoke('relay', '--repo', str(self.repo))
        self.assertEqual(code, 0, err)
        self.assertIn('# 项目记忆接力包：', md_out)
        self.assertIn('重构为日常记忆优先工作区', md_out)
        self.assertIn('feat/issue-77-memory', md_out)

        code_j, json_out, err_j = self.invoke('relay', '--repo', str(self.repo), '--format', 'json', '--max-chars', '2400')
        self.assertEqual(code_j, 0, err_j)
        pack = json.loads(json_out)
        self.assertEqual(pack['kind'], 'context_relay_pack')
        self.assertEqual(pack['counts']['handoffs'], 1)
        self.assertGreater(pack['approx_tokens'], 0)

        with self.assertRaises(PMError) as bad_lim:
            build_context_pack(self.repo, max_chars=100)
        self.assertEqual(bad_lim.exception.code, 'INVALID_LIMIT')

        # Safe non-destructive idempotent inject-agent-rules (rejects disallowed target)
        with self.assertRaises(PMError) as bad_target:
            inject_agent_rules(self.repo, target='../evil.md')
        self.assertEqual(bad_target.exception.code, 'INVALID_INPUT')

        (self.repo / 'AGENTS.md').write_text('# Existing Team Rules\n\nKeep code clean.\n', encoding='utf-8')
        dry = execute_workbench_action(self.repo, 'inject-agent-rules', {'target': 'AGENTS.md', 'dry_run': True})
        self.assertFalse(dry['result']['written'])
        self.assertNotIn('project-memory-rules', (self.repo / 'AGENTS.md').read_text(encoding='utf-8'))

        first = execute_workbench_action(self.repo, 'inject-agent-rules', {'target': 'AGENTS.md'})
        self.assertTrue(first['result']['written'])
        self.assertFalse(first['result']['already_configured'])
        agents_text = (self.repo / 'AGENTS.md').read_text(encoding='utf-8')
        self.assertIn('# Existing Team Rules', agents_text)
        self.assertIn('project-memory relay --repo .', agents_text)

        second = execute_workbench_action(self.repo, 'inject-agent-rules', {'target': 'AGENTS.md'})
        self.assertFalse(second['result']['written'])
        self.assertTrue(second['result']['already_configured'])
        self.assertEqual((self.repo / 'AGENTS.md').read_text(encoding='utf-8'), agents_text)

        # Dashboard HTML markers & live GET /api/context-pack
        data = dashboard_data(self.repo)
        self.assertIn('context_pack', data)
        self.assertIn('memory_timeline', data)
        self.assertIn('handoffs', data)
        html = dashboard_html(data, live=True, writable=True, write_token='tok-v17')
        for marker in (
            'ui-mode-memory',
            'ui-mode-governance',
            'memory-workspace',
            'governance-workspace',
            'mem-relay-card',
            'mem-copy-relay-btn',
            'mem-timeline-card',
            'mem-capture-card',
            'mem-auto-card',
        ):
            self.assertIn(marker, html)

        server = create_dashboard_server(self.repo, port=0, writable=False)
        base = dashboard_url(server, '127.0.0.1').rstrip('/')
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            with urllib.request.urlopen(f'{base}/api/context-pack?max_chars=2400') as resp:
                self.assertEqual(resp.status, 200)
                api_pack = json.loads(resp.read().decode('utf-8'))
                self.assertEqual(api_pack['kind'], 'context_relay_pack')
                self.assertIn('重构为日常记忆优先工作区', api_pack['markdown'])
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=3)


if __name__ == '__main__':
    unittest.main()
