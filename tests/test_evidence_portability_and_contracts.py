"""Regression tests for portable Goal evidence, reconcile visibility, and CLI contracts."""
from __future__ import annotations

import contextlib
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from project_memory import __version__, authority, cli, execution, gh
from project_memory.bootstrap import init, sync_tooling
from project_memory.common import PMError, atomic_replace
from project_memory.coordination import (
    add_goal_evidence,
    create_goal,
    defect_show,
    evaluate_goal,
    finish_run,
    reconcile,
    resolve_verified_defects,
    start_run,
    update_defect,
    verify_run,
)
from project_memory.experience import doctor_report, status_markdown, status_report
from project_memory.knowledge import audit
from project_memory.verification_review import verification_review


class EvidencePortabilityAndContractsTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='pm-portability-')
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self.git('init', '-q')
        self.git('config', 'user.email', 'tester@example.com')
        self.git('config', 'user.name', 'Tester')
        (self.repo / 'README.md').write_text('# Demo\n', encoding='utf-8')
        self.git('add', 'README.md')
        self.git('commit', '-qm', 'init')
        init(self.repo, 'none')
        self.base = self.git('rev-parse', 'HEAD').stdout.strip()

    def git(self, *args: str):
        return subprocess.run(
            ['git', '-C', str(self.repo), *args],
            check=True,
            capture_output=True,
            text=True,
            encoding='utf-8',
        )

    def invoke(self, *argv: str) -> tuple[int, str, str]:
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main(list(argv))
        return code, stdout.getvalue(), stderr.getvalue()

    def make_active_goal(self, goal_id: str = 'G-PORT') -> None:
        create_goal(
            self.repo,
            goal_id,
            'Portable Evidence Goal',
            'Background for portable Goal evidence verification.',
            'Ensure Goal evidence remains verifiable across checkouts.',
            'owner-team',
            ['C1: Tests pass with portable log'],
            status='active',
            approved_by='owner@example.com',
        )

    def test_ephemeral_cache_paths_are_rejected_for_goal_test_evidence(self):
        self.make_active_goal()
        for rel in (
            '.pytest_cache/goal-release/install.log',
            '.project-memory/cache/run.log',
            'pkg/__pycache__/check.log',
            '.mypy_cache/typecheck.log',
        ):
            target = self.repo / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text('ok\n', encoding='utf-8')
            with self.subTest(path=rel):
                with self.assertRaises(PMError) as ctx:
                    add_goal_evidence(self.repo, 'G-PORT', 'C1', 'test', rel, exit_code=0)
                self.assertEqual(ctx.exception.code, 'EPHEMERAL_EVIDENCE_PATH')
                self.assertIn('.project-memory/evidence/', ctx.exception.next_command or '')

        # CLI --json-errors exposes the structured error cleanly.
        code, stdout, stderr = self.invoke(
            '--json-errors', 'goal', 'evidence',
            '--repo', str(self.repo), '--id', 'G-PORT', '--criterion', 'C1',
            '--kind', 'test', '--ref', '.pytest_cache/goal-release/install.log',
            '--exit-code', '0',
        )
        self.assertEqual((code, stdout), (1, ''))
        payload = json.loads(stderr)
        self.assertEqual(payload['code'], 'EPHEMERAL_EVIDENCE_PATH')
        self.assertIn('.project-memory/evidence/', payload['next_command'])

        # Persistent evidence path is accepted and strictly disk-idempotent on repeat.
        portable = self.repo / '.project-memory/evidence/c1-check.log'
        portable.parent.mkdir(parents=True, exist_ok=True)
        portable.write_text('10 passed\nexit_code=0\n', encoding='utf-8')
        first = add_goal_evidence(
            self.repo, 'G-PORT', 'C1', 'test', '.project-memory/evidence/c1-check.log', exit_code=0
        )
        goal_path = self.repo / '.project-memory/goals/G-PORT.json'
        disk_after_first = goal_path.read_bytes()
        second = add_goal_evidence(
            self.repo, 'G-PORT', 'C1', 'test', '.project-memory/evidence/c1-check.log', exit_code=0
        )
        self.assertTrue(first['added'])
        self.assertFalse(second['added'])
        self.assertEqual(len(first['goal']['success_criteria'][0]['evidence']), 1)
        self.assertEqual(len(second['goal']['success_criteria'][0]['evidence']), 1)
        self.assertEqual(first['goal']['revision'], second['goal']['revision'])
        self.assertEqual(first['goal']['updated_at'], second['goal']['updated_at'])
        self.assertEqual(goal_path.read_bytes(), disk_after_first)

    def test_reconcile_surfaces_legacy_invalid_goal_evidence_without_deleting_history(self):
        self.make_active_goal()
        goal_path = self.repo / '.project-memory/goals/G-PORT.json'
        goal = json.loads(goal_path.read_text(encoding='utf-8'))
        goal['success_criteria'][0]['evidence'].append({
            'kind': 'test',
            'ref': '.pytest_cache/goal-release/missing.log',
            'note': 'historical non-portable ref',
            'exit_code': 0,
        })
        goal_path.write_text(json.dumps(goal, ensure_ascii=False, indent=2), encoding='utf-8')

        evaluation = evaluate_goal(self.repo, 'G-PORT')
        self.assertEqual(evaluation['criteria'][0]['status'], 'insufficient_evidence')
        self.assertFalse(evaluation['criteria'][0]['evidence'][0]['ok'])
        self.assertEqual(evaluation['criteria'][0]['evidence'][0]['state'], 'invalid')

        report = reconcile(self.repo)
        invalid_items = [item for item in report['items'] if item['code'] == 'goal_invalid_evidence']
        self.assertEqual(len(invalid_items), 1)
        self.assertEqual(invalid_items[0]['severity'], 'medium')
        self.assertIn('.pytest_cache/goal-release/missing.log', invalid_items[0]['refs'])

        # --fail-on high stays exit 0; --fail-on medium fails closed with exit 2.
        code_high, _, _ = self.invoke('reconcile', '--repo', str(self.repo), '--fail-on', 'high')
        code_med, _, _ = self.invoke('reconcile', '--repo', str(self.repo), '--fail-on', 'medium')
        self.assertEqual(code_high, 0)
        self.assertEqual(code_med, 2)

        # Appending fresh portable evidence keeps history intact and upgrades criterion to needs_review.
        portable = self.repo / '.project-memory/evidence/c1-portable.log'
        portable.parent.mkdir(parents=True, exist_ok=True)
        portable.write_text('passed\n', encoding='utf-8')
        add_goal_evidence(
            self.repo, 'G-PORT', 'C1', 'test', '.project-memory/evidence/c1-portable.log', exit_code=0
        )
        updated_eval = evaluate_goal(self.repo, 'G-PORT')
        self.assertEqual(len(updated_eval['criteria'][0]['evidence']), 2)
        self.assertEqual(updated_eval['criteria'][0]['status'], 'needs_review')

    def test_audit_and_status_agree_on_strict_iso_date_format(self):
        entry = self.repo / 'docs/CURRENT_STATE.md'
        for bad_date in ('20261108', '2026-W45-1', '2026-11-08T00:00:00Z'):
            entry.write_text(
                '---\n'
                'id: "DOC-CURRENT-STATE"\n'
                'kind: "canonical"\n'
                'title: "Current State"\n'
                'status: "current"\n'
                'owner: "owner"\n'
                'updated_at: "2026-11-08"\n'
                f'last_verified_at: "{bad_date}"\n'
                '---\n\n# Current State\n',
                encoding='utf-8',
            )
            with self.subTest(date=bad_date):
                audit_report = audit(self.repo, scope='current')
                codes = {f['code'] for f in audit_report['findings']}
                self.assertIn('invalid_last_verified_at', codes)
                st = status_report(self.repo)
                self.assertFalse(st['entry']['fresh'])
                doc_check = next(c for c in doctor_report(self.repo)['checks'] if c['id'] == 'entry_doc')
                self.assertEqual(doc_check['status'], 'fail')

    def test_test_run_mode_errors_honor_json_errors_and_keep_exit_3(self):
        code, stdout, stderr = self.invoke(
            '--json-errors', 'test-run', '--repo', str(self.repo),
            '--command', 'echo ok', '--commit', self.base,
        )
        self.assertEqual((code, stdout), (3, ''))
        missing = json.loads(stderr)
        self.assertEqual(missing['code'], 'TEST_RUN_MODE_REQUIRED')
        self.assertIn('--trusted', missing['next_command'])

        code, stdout, stderr = self.invoke(
            '--json-errors', 'test-run', '--repo', str(self.repo),
            '--command', 'echo ok', '--commit', self.base,
            '--trusted', '--allow-local-untrusted',
        )
        self.assertEqual((code, stdout), (3, ''))
        conflict = json.loads(stderr)
        self.assertEqual(conflict['code'], 'TEST_RUN_MODE_CONFLICT')
        self.assertIn('--allow-local-untrusted', conflict['next_command'])

        # Plain stderr remains unchanged when --json-errors is omitted.
        code, stdout, stderr = self.invoke(
            'test-run', '--repo', str(self.repo),
            '--command', 'echo ok', '--commit', self.base,
        )
        self.assertEqual((code, stdout), (3, ''))
        self.assertTrue(stderr.startswith('project-memory: 拒绝执行：'))

    def test_receipt_persistence_uses_atomic_replace_and_leaves_no_temp_files(self):
        cmd = f'"{sys.executable}" -c "print(123)"'
        with mock.patch.object(execution, 'atomic_replace', wraps=atomic_replace) as patched:
            result = execution.run_command(
                self.repo, cmd, self.base, executed_by='tester', mode='local'
            )
        # Snapshot manifest, execution log, and receipt all persist via atomic_replace.
        self.assertEqual(patched.call_count, 3)
        checked = execution.verify_receipt(self.repo, result['path'], expected={'commit_sha': self.base})
        self.assertTrue(checked['valid'], checked['problems'])
        for subdir in ('receipts', 'logs', 'snapshots'):
            directory = self.repo / '.project-memory' / subdir
            leftovers = [p.name for p in directory.rglob('*') if '.tmp' in p.name or p.name.startswith('.pm-tmp-')]
            self.assertEqual(leftovers, [])

    def test_status_timing_hint_mentions_both_wsl2_and_linux_bubblewrap(self):
        entry = self.repo / 'docs/CURRENT_STATE.md'
        entry.write_text(
            '---\n'
            'id: "DOC-CURRENT-STATE"\n'
            'kind: "canonical"\n'
            'title: "Current State"\n'
            'status: "current"\n'
            'owner: "owner"\n'
            'updated_at: "2026-12-05"\n'
            'last_verified_at: "2026-12-05"\n'
            '---\n\n# Current State\n',
            encoding='utf-8',
        )
        report = status_report(self.repo)
        action = next(item for item in report['next_actions'] if 'test-run' in item)
        self.assertIn('WSL2/Linux Bubblewrap', action)

    def test_github_reader_sends_current_package_version_user_agent(self):
        captured = {}

        class FakeResponse:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def read(self):
                return b'{}'

        def fake_urlopen(request, timeout=12):
            captured['headers'] = dict(request.header_items())
            return FakeResponse()

        reader = gh.GitHubReader('owner/repo')
        with mock.patch.object(gh.urllib.request, 'urlopen', side_effect=fake_urlopen):
            reader.get('/repos/owner/repo')
        self.assertEqual(captured['headers'].get('User-agent'), f'project-memory/{__version__}')

    def test_skill_helper_scripts_use_lf_line_endings_and_stay_identical(self):
        root = Path(cli.__file__).resolve().parent.parent
        canonical = (root / 'skill/project-memory/scripts/pm.sh').read_bytes()
        mirror = (root / '.agents/skills/project-memory/scripts/pm.sh').read_bytes()
        self.assertNotIn(b'\r\n', canonical)
        self.assertEqual(canonical, mirror)

    def test_architecture_doc_reflects_v13_verifier_isolation_and_locking(self):
        root = Path(cli.__file__).resolve().parent.parent
        arch = (root / 'docs/ARCHITECTURE.zh-CN.md').read_text(encoding='utf-8')
        self.assertNotIn('用 OpenSSL 验证 detached signature', arch)
        self.assertNotIn('只在 WSL2 可用时', arch)
        self.assertIn('进程内纯 Python 验签器', arch)
        self.assertIn('Bubblewrap', arch)
        self.assertIn('record_lock', arch)
        self.assertIn('goal_invalid_evidence', arch)

    def test_init_and_sync_tooling_preserve_lf_bytes_for_pm_sh(self):
        init(self.repo, 'both')
        targets = (
            self.repo / '.agents/skills/project-memory/scripts/pm.sh',
            self.repo / '.claude/skills/project-memory/scripts/pm.sh',
            self.repo / '.project-memory/tooling/skill/project-memory/scripts/pm.sh',
        )
        for path in targets:
            with self.subTest(installed=path.relative_to(self.repo).as_posix()):
                self.assertNotIn(b'\r\n', path.read_bytes())

        # Corrupt the vendored pm.sh to CRLF; sync_tooling must detect and repair it to LF.
        vendored_sh = targets[2]
        vendored_sh.write_bytes(vendored_sh.read_bytes().replace(b'\n', b'\r\n'))
        self.assertIn(b'\r\n', vendored_sh.read_bytes())
        dry = sync_tooling(self.repo, write=False)
        self.assertIn('.project-memory/tooling/skill/project-memory/scripts/pm.sh', dry['changed'])
        applied = sync_tooling(self.repo, write=True)
        self.assertIn('.project-memory/tooling/skill/project-memory/scripts/pm.sh', applied['written'])
        self.assertNotIn(b'\r\n', vendored_sh.read_bytes())
        recheck = sync_tooling(self.repo, write=False)
        self.assertEqual(recheck['changed'], [])
        self.assertEqual(recheck['added'], [])

    def test_doctor_and_sync_tooling_warn_when_tooling_is_git_ignored(self):
        gitignore = self.repo / '.project-memory/.gitignore'
        gitignore.write_text(gitignore.read_text(encoding='utf-8') + 'tooling/\n', encoding='utf-8')

        sync_report = sync_tooling(self.repo, write=False)
        self.assertTrue(sync_report['tooling_git_ignored'])
        self.assertTrue(any('被 Git 忽略' in item for item in sync_report['manual_actions']))

        report = doctor_report(self.repo)
        check = next(item for item in report['checks'] if item['id'] == 'tooling_version')
        self.assertEqual(check['status'], 'warn')
        self.assertIn('被 Git 忽略', check['detail'])
        self.assertIsNone(check['next_command'])
        self.assertFalse(any('sync-tooling' in action for action in report['next_actions']))

    def test_status_markdown_explicitly_reports_omitted_goals_under_limit(self):
        for idx in range(1, 5):
            create_goal(
                self.repo,
                f'G-LIM-{idx}',
                f'Goal {idx}',
                'bg',
                'outcome',
                'owner',
                ['C1 pass'],
                status='active',
                approved_by='owner@example.com',
            )
        report = status_report(self.repo, limit=2)
        markdown = status_markdown(report)
        self.assertIn('另有 2 个目标未展开', markdown)
        self.assertIn('调大 --limit 查看全部', markdown)

        full_markdown = status_markdown(status_report(self.repo, limit=5))
        self.assertNotIn('个目标未展开', full_markdown)

    def test_fixed_high_defect_reverification_unblocks_review_and_upgrades_only_when_trusted(self):
        self.make_active_goal('G-DEF')
        self.git('add', '.project-memory/config.json', '.project-memory/goals/G-DEF.json', 'docs')
        self.git('commit', '-qm', 'seed goal')
        head1 = self.git('rev-parse', 'HEAD').stdout.strip()

        start_run(self.repo, 'G-DEF', 'T-1', 'dev-1', 'dev-agent', 'p', 'm1', base_sha=self.base)
        cmd = f'"{sys.executable}" -c "print(1)"'
        rec1 = execution.run_command(self.repo, cmd, head1, executed_by='dev-agent', mode='local')
        finish_run(self.repo, 'T-1', 'dev-1', ['v1'], [], head_sha=head1)
        start_run(self.repo, 'G-DEF', 'T-1', 'ver-1', 'ver-agent', 'p', 'm2', base_sha=head1, role='verifier')
        failed = verify_run(
            self.repo, 'dev-1', 'ver-1', 'check', 'fail', 'locally_observed',
            test_receipt=rec1['path'],
            findings=[{'severity': 'high', 'summary': 'boom', 'file': 'README.md', 'line': 1, 'repro': 'run'}],
        )
        defect_id = failed['defects'][0]['defect_id']

        # Commit fix and run fresh verification on head2
        (self.repo / 'README.md').write_text('# Fixed\n', encoding='utf-8')
        self.git('add', 'README.md')
        self.git('commit', '-qm', 'fix defect')
        head2 = self.git('rev-parse', 'HEAD').stdout.strip()

        start_run(self.repo, 'G-DEF', 'T-1', 'dev-2', 'dev-agent', 'p', 'm1', base_sha=head1)
        rec2 = execution.run_command(self.repo, cmd, head2, executed_by='dev-agent', mode='local')
        finish_run(self.repo, 'T-1', 'dev-2', ['fixed'], [], head_sha=head2)
        start_run(self.repo, 'G-DEF', 'T-1', 'ver-2', 'ver-agent', 'p', 'm3', base_sha=head2, role='verifier')

        # Still open -> cannot pass without fixing first
        with self.assertRaises(PMError):
            verify_run(
                self.repo, 'dev-2', 'ver-2', 'recheck', 'pass', 'locally_observed',
                test_receipt=rec2['path'], resolves_defects=[defect_id],
                coverage_claims=[['C1', 'covered']],
            )

        update_defect(self.repo, defect_id, 'fixed', fixed_in_sha=head2)
        draft = verify_run(
            self.repo, 'dev-2', 'ver-2', 'recheck', 'pass', 'locally_observed',
            test_receipt=rec2['path'], resolves_defects=[defect_id],
            coverage_claims=[['C1', 'fixed commit verified']],
        )
        vid = draft['verification']['verification_id']
        self.assertEqual(draft['verification']['resolves_defects'], [defect_id])
        # R-2: unsigned draft must keep defect in fixed state
        self.assertEqual(defect_show(self.repo, defect_id)['defect']['status'], 'fixed')
        self.assertEqual(resolve_verified_defects(self.repo, draft['verification']), [])

        # verification_review must NOT deadlock on the fixed defect explicitly resolved by this draft
        review = verification_review(self.repo, 'T-1', vid)
        self.assertEqual(review['resolves_defects'], [defect_id])
        self.assertNotIn('OPEN_HIGH_DEFECTS', {b['code'] for b in review['blockers']})

        # If defect is reopened (status='open'), verification_review MUST fail closed with OPEN_HIGH_DEFECTS
        dpath = self.repo / '.project-memory/defects/T-1' / f'{defect_id}.json'
        saved_defect = dpath.read_text(encoding='utf-8')
        reopened = json.loads(saved_defect)
        reopened['status'] = 'open'
        dpath.write_text(json.dumps(reopened, ensure_ascii=False, indent=2), encoding='utf-8')
        review_open = verification_review(self.repo, 'T-1', vid)
        self.assertIn('OPEN_HIGH_DEFECTS', {b['code'] for b in review_open['blockers']})
        dpath.write_text(saved_defect, encoding='utf-8')

        # Once verified and trusted, resolve_verified_defects upgrades fixed -> verified with verified_by
        trusted_record = {**draft['verification'], 'status': 'VERIFIED', 'verified': True}
        with mock.patch('project_memory.coordination._record_verified', return_value=True):
            upgraded = resolve_verified_defects(self.repo, trusted_record)
        self.assertEqual(upgraded, [defect_id])
        after = defect_show(self.repo, defect_id)['defect']
        self.assertEqual(after['status'], 'verified')
        self.assertEqual(after['verified_by'], vid)


if __name__ == '__main__':
    unittest.main()
