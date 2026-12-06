from __future__ import annotations

import contextlib
import io
import json
import subprocess
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

from project_memory import cli
from project_memory.bootstrap import init
from project_memory.common import PMError
from project_memory.coordination import create_goal, start_run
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


if __name__ == '__main__':
    unittest.main()
