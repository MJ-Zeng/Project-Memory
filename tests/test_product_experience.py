from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from project_memory import cli, linux_exec, trusted_exec
from project_memory.agent_contract import compact_payload, output_stats
from project_memory.bootstrap import init
from project_memory.common import PMError, ensure_inside_repo, git_sha
from project_memory.coordination import COVERAGE_REVIEW_STATUSES, create_goal, start_run
from project_memory.execution import create_snapshot, resolve_commit, run_command
from project_memory.experience import (_trusted_isolation_check, doctor_markdown,
                                       doctor_report, status_markdown, status_report)
from project_memory.knowledge import load_config
from project_memory.timing import timing_report


class ProductExperienceTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(prefix='pm-experience-')
        self.addCleanup(self.tmp.cleanup)
        self.repo = Path(self.tmp.name)
        self.git('init', '-q')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('config', 'user.name', 'Test')
        (self.repo / 'README.md').write_text('# Demo\n', encoding='utf-8')
        self.git('add', 'README.md')
        self.git('commit', '-qm', 'baseline')

    def git(self, *args):
        return subprocess.run(['git', '-C', str(self.repo), *args], check=True,
                              capture_output=True, text=True, encoding='utf-8')

    def link_directory(self, target, link):
        link.parent.mkdir(parents=True, exist_ok=True)
        if os.name == 'nt':
            result = subprocess.run(['cmd', '/c', 'mklink', '/J', str(link), str(target)],
                                    capture_output=True, text=True, encoding='gbk', errors='replace')
            if result.returncode:
                self.skipTest(f'本机无法创建目录联接：{result.stdout}{result.stderr}')
        else:
            link.symlink_to(target, target_is_directory=True)

    def remove_directory_link(self, link):
        if os.name == 'nt':
            os.rmdir(link)
        else:
            link.unlink()

    def invoke(self, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main(list(args))
        return code, stdout.getvalue(), stderr.getvalue()

    def without_installed_cli(self):
        real_which = shutil.which
        return mock.patch('project_memory.experience.shutil.which',
                          side_effect=lambda name: None if name == 'project-memory' else real_which(name))

    def configure_fresh_entry(self):
        config = self.repo / '.project-memory/config.json'
        config.parent.mkdir(parents=True)
        config.write_text(json.dumps({
            'entry_doc': 'docs/CURRENT.md', 'max_verified_age_days': 90,
            'doc_roots': ['docs'], 'adr_dir': 'docs/decisions',
        }), encoding='utf-8')
        entry = self.repo / 'docs/CURRENT.md'
        entry.parent.mkdir()
        today = dt.datetime.now(dt.timezone.utc).date().isoformat()
        entry.write_text(
            '---\nid: current\ntitle: Current\nkind: state\nstatus: current\n'
            f'owner: tester\nlast_verified_at: {today}\n---\n\nCurrent state.\n',
            encoding='utf-8')

    def test_uninitialized_status_and_doctor_give_recovery_actions(self):
        before = sorted(str(p.relative_to(self.repo)) for p in self.repo.rglob('*'))
        launcher = (Path(cli.__file__).resolve().parent.parent / 'bin'
                    / ('project-memory.cmd' if os.name == 'nt' else 'project-memory'))
        with self.without_installed_cli():
            report = status_report(self.repo)
            self.assertEqual(report['overall'], 'needs_attention')
            doctor = doctor_report(self.repo)
        self.assertEqual(doctor['status'], 'fail')
        for action in (report['next_actions'][0], doctor['next_actions'][0]):
            self.assertIn(str(launcher), action)
            self.assertIn('init --repo', action)
            self.assertIn(str(self.repo.resolve()), action)
            self.assertIn('--install both', action)
            self.assertNotIn(' -I -P -c ', action)
            self.assertNotIn('PYTHONPATH=', action)
        self.assertEqual(before, sorted(str(p.relative_to(self.repo)) for p in self.repo.rglob('*')))

    def test_recovery_action_targets_requested_repo_from_another_directory(self):
        target = Path(self.tmp.name) / 'target repo'
        outside = Path(self.tmp.name) / 'outside'
        target.mkdir()
        outside.mkdir()
        with self.without_installed_cli():
            action = status_report(target)['next_actions'][0]
        env = os.environ.copy()
        env['PYTHONUTF8'] = '1'
        result = subprocess.run(action, shell=True, cwd=outside, env=env,
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((target / '.project-memory/config.json').is_file())
        self.assertFalse((outside / '.project-memory').exists())

    def test_recovery_uses_overlay_for_an_existing_doc_directory(self):
        existing_doc = self.repo / 'doc/overview.md'
        existing_doc.parent.mkdir()
        existing_doc.write_text('Existing documentation\n', encoding='utf-8')
        with self.without_installed_cli():
            doctor = doctor_report(self.repo)
            status = status_report(self.repo)
        config_check = next(check for check in doctor['checks'] if check['id'] == 'config')
        action = config_check['next_command']
        self.assertIn('--profile overlay --docs-root doc', action)
        self.assertIn('--entry-doc doc/CURRENT_STATE.md', action)
        self.assertEqual(status['next_actions'][0], action)
        self.assertFalse((self.repo / '.project-memory').exists())
        result = subprocess.run(action, shell=True, cwd=self.repo, capture_output=True,
                                text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(load_config(self.repo)['doc_roots'], ['doc'])
        self.assertEqual(existing_doc.read_text(encoding='utf-8'), 'Existing documentation\n')
        self.assertFalse((self.repo / 'docs').exists())

    def test_doctor_guides_an_existing_docs_repo_to_a_draft_entry(self):
        existing_doc = self.repo / 'docs/index.rst'
        existing_doc.parent.mkdir()
        existing_doc.write_bytes(b'Existing documentation\n======================\n')
        with self.without_installed_cli():
            doctor = doctor_report(self.repo)
            status = status_report(self.repo)
        action = doctor['next_actions'][0]
        self.assertIn('--profile overlay --docs-root docs --entry-doc docs/CURRENT_STATE.md', action)
        self.assertFalse(any('sync-tooling' in item for item in doctor['next_actions']))
        self.assertEqual(status['next_actions'][0], action)
        result = subprocess.run(action, shell=True, cwd=self.repo, capture_output=True,
                                text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(load_config(self.repo)['entry_doc'], 'docs/CURRENT_STATE.md')
        self.assertFalse((self.repo / '.github').exists())
        self.assertEqual(existing_doc.read_bytes(), b'Existing documentation\n======================\n')
        finished = doctor_report(self.repo)
        entry = next(check for check in finished['checks'] if check['id'] == 'entry_doc')
        self.assertEqual(entry['status'], 'fail')
        self.assertIn('draft', entry['detail'])
        self.assertIn('通过审查后设为 current', entry['next_command'])

    def test_doctor_requires_layout_selection_when_both_doc_roots_exist(self):
        for root in ('docs', 'doc'):
            (self.repo / root).mkdir()
        doctor = doctor_report(self.repo)
        notice = doctor['next_actions'][0]
        self.assertIn('先确认规范文档根', notice)
        self.assertNotIn('--docs-root docs', notice)
        self.assertNotIn('--docs-root doc ', notice)
        self.assertEqual(status_report(self.repo)['next_actions'][0], notice)

    @unittest.skipUnless(os.name == 'nt', 'Windows PowerShell 恢复命令')
    def test_doctor_init_recovery_is_copyable_into_native_powershell(self):
        target = self.repo / 'target repo'
        target.mkdir()
        with self.without_installed_cli():
            report = doctor_report(target)
        action = next(check['next_command'] for check in report['checks'] if check['id'] == 'config')
        result = subprocess.run(['powershell.exe', '-NoProfile', '-NonInteractive', '-Command', action],
                                cwd=self.repo, capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('.project-memory/config.json', json.loads(result.stdout)['created'])
        self.assertFalse((self.repo / '.project-memory').exists())

    @staticmethod
    def _find_posix_sh() -> str | None:
        direct = shutil.which('sh')
        if direct:
            return direct
        if os.name == 'nt':
            git = shutil.which('git')
            if git:
                git_root = Path(git).resolve().parent.parent
                for rel in ('usr/bin/sh.exe', 'bin/sh.exe'):
                    candidate = git_root / rel
                    if candidate.is_file():
                        return str(candidate)
        return None

    def test_skill_helper_ignores_hostile_pythonpath(self):
        shell = self._find_posix_sh()
        if not shell:
            self.skipTest('当前环境没有可用的 POSIX sh')
        init(self.repo, 'both')
        script = self.repo / '.agents/skills/project-memory/scripts/pm.sh'
        hostile = Path(self.tmp.name) / 'hostile'
        hostile.mkdir()
        marker = hostile / 'json-imported'
        (hostile / 'json.py').write_text(
            "import os\n"
            "open(os.path.join(os.path.dirname(__file__), 'json-imported'), 'w').close()\n"
            "raise RuntimeError('HOSTILE_JSON_IMPORT')\n", encoding='utf-8')
        env = os.environ.copy()
        env['PYTHON'] = sys.executable.replace('\\', '/')
        env['PYTHONPATH'] = '../hostile'
        env['PYTHONUTF8'] = '1'
        result = subprocess.run([shell, str(script), '--version'], cwd=self.repo, env=env,
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('project-memory', result.stdout)
        self.assertFalse(marker.exists())

    def test_skill_helper_resolves_repo_from_another_cwd(self):
        shell = self._find_posix_sh()
        if not shell:
            self.skipTest('当前环境没有可用的 POSIX sh')
        init(self.repo, 'both')
        script = self.repo / '.agents/skills/project-memory/scripts/pm.sh'
        outside = Path(self.tmp.name) / 'outside'
        outside.mkdir()
        env = os.environ.copy()
        env['PYTHON'] = sys.executable.replace('\\', '/')
        env['PYTHONUTF8'] = '1'
        result = subprocess.run([shell, str(script), 'status', '--repo', str(self.repo)],
                                cwd=outside, env=env, capture_output=True, text=True,
                                encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('# 项目状态', result.stdout)
        self.assertFalse((outside / '.project-memory').exists())

    def test_skill_helper_prefers_project_memory_python(self):
        shell = self._find_posix_sh()
        if not shell:
            self.skipTest('当前环境没有可用的 POSIX sh')
        init(self.repo, 'both')
        script = self.repo / '.agents/skills/project-memory/scripts/pm.sh'
        env = os.environ.copy()
        env['PYTHON'] = 'definitely-not-a-python-executable'
        env['PROJECT_MEMORY_PYTHON'] = sys.executable.replace('\\', '/')
        env['PYTHONUTF8'] = '1'
        result = subprocess.run([shell, str(script), '--version'], cwd=self.repo, env=env,
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('project-memory', result.stdout)

    def test_timing_recovery_action_targets_requested_repo(self):
        self.configure_fresh_entry()
        init(self.repo, 'none')
        with self.without_installed_cli():
            report = status_report(self.repo)
        action = next(item for item in report['next_actions'] if 'test-run' in item)
        self.assertIn('--repo', action)
        self.assertIn(str(self.repo.resolve()), action)
        self.assertIn('PROJECT_TEST_COMMAND', action)

    def test_initialized_offline_repo_uses_vendored_cli_in_recovery_actions(self):
        self.configure_fresh_entry()
        init(self.repo, 'none')
        with self.without_installed_cli(), \
                mock.patch('project_memory.experience.importlib.util.find_spec', return_value=object()):
            report = status_report(self.repo)
            doctor = doctor_report(self.repo)
        status_action = next(action for action in doctor['next_actions']
                             if 'status --repo' in action)
        self.assertIn(str(self.repo.resolve()), status_action)
        for action in [*report['next_actions'], status_action]:
            self.assertNotIn('PYTHONPATH=', action)
            self.assertNotIn(' python -m project_memory', action)
            self.assertIn(sys.executable, action)
        self.assertIn(str(Path('.project-memory') / 'tooling'), status_action)
        env = os.environ.copy()
        env['PYTHONUTF8'] = '1'
        result = subprocess.run(status_action, shell=True, cwd=self.repo, env=env,
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn('# 项目状态', result.stdout)

    def test_doctor_does_not_suggest_self_sync_from_vendored_cli(self):
        self.configure_fresh_entry()
        init(self.repo, 'none')
        with self.without_installed_cli(), \
                mock.patch('project_memory.experience._running_from_vendored', return_value=True):
            report = doctor_report(self.repo)
        check = next(item for item in report['checks'] if item['id'] == 'tooling_version')
        self.assertEqual(check['status'], 'warn')
        self.assertIn('新的分发目录', check['detail'])
        self.assertTrue(check['next_command'].startswith('请切换到新的分发目录'))
        self.assertIn('--write', check['next_command'])

    def test_doctor_reports_missing_cli_entry_without_executing_path_stub(self):
        marker = Path(self.tmp.name) / 'cli-stub-ran'
        stub = Path(self.tmp.name) / 'project-memory.cmd'
        stub.write_text(f'echo ran > "{marker}"\r\n', encoding='utf-8')
        real_which = shutil.which
        with mock.patch('project_memory.experience.shutil.which',
                        side_effect=lambda name: str(stub) if name == 'project-memory'
                        else real_which(name)):
            report = doctor_report(self.repo)
        check = next(item for item in report['checks'] if item['id'] == 'cli_entry')
        self.assertEqual(check['status'], 'pass')
        self.assertFalse(marker.exists())
        with self.without_installed_cli():
            report = doctor_report(self.repo)
        check = next(item for item in report['checks'] if item['id'] == 'cli_entry')
        self.assertEqual(check['status'], 'warn')
        self.assertIn('仍可使用仓库分发的原生命令入口', check['detail'])
        self.assertIsNone(check['next_command'])

    def test_recovery_action_handles_cmd_metacharacters_and_percent_in_repo(self):
        if os.name != 'nt':
            self.skipTest('Windows cmd 引号与百分号展开契约')
        target = Path(self.tmp.name) / 'repo %PM_SPECIAL% & (中文)'
        outside = Path(self.tmp.name) / 'outside-special'
        target.mkdir()
        outside.mkdir()
        with self.without_installed_cli():
            action = status_report(target)['next_actions'][0]
        env = os.environ.copy()
        env['PM_SPECIAL'] = 'WRONG-TARGET'
        env['PYTHONUTF8'] = '1'
        result = subprocess.run(action, shell=True, cwd=outside, env=env,
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue((target / '.project-memory/config.json').is_file())
        self.assertFalse((Path(self.tmp.name) / 'WRONG-TARGET' / '.project-memory').exists())
        self.assertFalse((outside / '.project-memory').exists())

    def test_execution_refuses_junction_directories_before_writing_outside(self):
        head = self.git('rev-parse', 'HEAD').stdout.strip()
        cases = (
            ('snapshots', lambda: create_snapshot(self.repo, head)),
            ('logs', lambda: run_command(self.repo, [sys.executable, '-c', 'print(1)'], head,
                                         executed_by='junction-test')),
            ('receipts', lambda: run_command(self.repo, [sys.executable, '-c', 'print(1)'], head,
                                             executed_by='junction-test')),
        )
        for name, operation in cases:
            with self.subTest(directory=name):
                outside = tempfile.TemporaryDirectory(prefix='pm-experience-outside-')
                self.addCleanup(outside.cleanup)
                external = Path(outside.name) / name
                external.mkdir()
                link = self.repo / '.project-memory' / name
                link.parent.mkdir(parents=True, exist_ok=True)
                self.link_directory(external, link)
                try:
                    with self.assertRaises(PMError):
                        operation()
                    self.assertEqual(list(external.rglob('*')), [])
                finally:
                    self.remove_directory_link(link)

    def test_snapshot_refuses_deterministic_child_junctions(self):
        head = self.git('rev-parse', 'HEAD').stdout.strip()
        tree = self.git('rev-parse', f'{head}^{{tree}}').stdout.strip()
        snapshot_id = 'SNP-' + hashlib.sha256(
            f'{head}\x1f{tree}'.encode('utf-8')).hexdigest()[:16]
        base = self.repo / '.project-memory' / 'snapshots' / snapshot_id
        for name, link, prepare in (
            ('snapshot-base', base, lambda: None),
            ('snapshot-tree', base / 'tree', lambda: base.mkdir(parents=True)),
        ):
            with self.subTest(directory=name):
                outside = tempfile.TemporaryDirectory(prefix='pm-experience-outside-')
                self.addCleanup(outside.cleanup)
                external = Path(outside.name) / name
                external.mkdir()
                prepare()
                self.link_directory(external, link)
                try:
                    with self.assertRaises(PMError):
                        create_snapshot(self.repo, head)
                    self.assertEqual(list(external.rglob('*')), [])
                finally:
                    self.remove_directory_link(link)
                    if name == 'snapshot-tree':
                        base.rmdir()

    def test_doctor_missing_pytest_uses_current_absolute_interpreter(self):
        with self.without_installed_cli(), \
                mock.patch('project_memory.experience.importlib.util.find_spec', return_value=None):
            report = doctor_report(self.repo)
        check = next(item for item in report['checks'] if item['id'] == 'pytest')
        self.assertIn(sys.executable, check['next_command'])
        self.assertIn(' -m pip install pytest==9.1.1', check['next_command'])
        self.assertFalse(check['next_command'].startswith('python '))

    def test_status_limit_bounds_generated_next_actions(self):
        self.configure_fresh_entry()
        goals = [{'id': f'G-{index:02d}', 'title': 'blocked', 'owner': 'tester',
                  'status': 'blocked'} for index in range(30)]
        with mock.patch('project_memory.experience.iter_goals', return_value=goals):
            report = status_report(self.repo, limit=3)
        self.assertEqual(len(report['next_actions']), 3)

    def test_invalid_receipts_require_attention_and_recovery(self):
        self.configure_fresh_entry()
        receipts = self.repo / '.project-memory/receipts'
        receipts.mkdir(parents=True)
        (receipts / 'EXE-bad.json').write_text('{broken', encoding='utf-8')
        report = status_report(self.repo)
        self.assertEqual(report['overall'], 'needs_attention')
        self.assertEqual(report['verification_efficiency']['counts']['invalid'], 1)
        self.assertTrue(any('timing report' in action for action in report['next_actions']))

    def test_proposed_goal_is_visible_with_human_approval_next_step(self):
        self.configure_fresh_entry()
        create_goal(self.repo, 'G-PROPOSED', 'Ship timeout', '', 'Outcome', 'tester',
                    ['tests pass'])
        with self.without_installed_cli():
            report = status_report(self.repo)
        self.assertEqual(report['summary']['proposed_goals'], 1)
        self.assertEqual([goal['id'] for goal in report['goals']], ['G-PROPOSED'])
        self.assertFalse(report['goals'][0]['waiting_for_execution'])
        action = next(item for item in report['next_actions'] if 'goal transition' in item)
        self.assertIn('--id G-PROPOSED', action)
        self.assertIn('--to approved', action)
        self.assertIn('--approved-by', action)
        markdown = status_markdown(report)
        self.assertIn('待批准 1', markdown)
        self.assertIn('G-PROPOSED', markdown)

    def test_status_prioritizes_high_defects_and_lists_fixed_work(self):
        self.configure_fresh_entry()
        folder = self.repo / '.project-memory/defects/T-1'
        folder.mkdir(parents=True)
        for index in range(6):
            severity = 'high' if index == 5 else 'low'
            status = 'fixed' if index == 5 else 'open'
            record = {
                'defect_id': f'D-{index:02d}', 'task': 'T-1', 'severity': severity,
                'status': status, 'summary': f'{severity} defect {index}', 'file': 'demo.py',
            }
            (folder / f'D-{index:02d}.json').write_text(json.dumps(record), encoding='utf-8')
        with self.without_installed_cli():
            report = status_report(self.repo, limit=5)
        self.assertEqual(report['defects'][0]['defect_id'], 'D-05')
        self.assertEqual(report['defects'][0]['severity'], 'high')
        self.assertEqual(len(report['defects']), 5)
        self.assertEqual(report['summary']['open_or_fixed_defects'], 6)
        action = next(item for item in report['next_actions'] if 'defect list' in item)
        self.assertNotIn('--status open', action)
        self.assertIn('D-05', status_markdown(report))

        for path in folder.glob('*.json'):
            record = json.loads(path.read_text(encoding='utf-8'))
            if record['defect_id'] != 'D-05':
                path.unlink()
        with self.without_installed_cli():
            fixed_only = status_report(self.repo)
        action = next(item for item in fixed_only['next_actions'] if 'defect list' in item)
        self.assertNotIn('--status open', action)

    def test_status_separates_timing_sources_and_labels_exit_codes(self):
        self.configure_fresh_entry()
        folder = self.repo / '.project-memory/receipts'
        folder.mkdir(parents=True)
        finished = dt.datetime.now(dt.timezone.utc)
        started_values = {
            'EXE-commit': ('2020-01-01T00:00:00+00:00', 'commit'),
            'EXE-explicit': ((finished - dt.timedelta(seconds=10)).isoformat(), 'explicit'),
        }
        for receipt_id, (started, source) in started_values.items():
            elapsed = (finished - dt.datetime.fromisoformat(started)).total_seconds()
            receipt = {
                'kind': 'execution_receipt', 'receipt_id': receipt_id,
                'commit_sha': self.git('rev-parse', 'HEAD').stdout.strip(),
                'command': 'print(123)', 'exit_code': 0,
                'started_at': finished.isoformat(), 'finished_at': finished.isoformat(),
                'timing': {
                    'change_started_at': started, 'change_time_source': source,
                    'measured_finished_at': finished.isoformat(),
                    'change_to_verification_seconds': elapsed,
                    'command_duration_seconds': 0.01,
                },
            }
            (folder / f'{receipt_id}.json').write_text(json.dumps(receipt), encoding='utf-8')
        report = status_report(self.repo)
        sources = report['verification_efficiency']['by_change_time_source']
        self.assertEqual(sources['explicit']['change_to_verification_seconds']['median'], 10.0)
        self.assertGreater(sources['commit']['change_to_verification_seconds']['median'], 100000000)
        markdown = status_markdown(report)
        self.assertIn('exit 0 2', markdown)
        self.assertNotIn('通过 2', markdown)
        self.assertIn('显式改动→验证中位数', markdown)
        self.assertIn('提交→验证中位数', markdown)
        self.assertNotIn('改动→验证中位数 1090', markdown)

    def test_blocked_goal_is_visible_as_a_blocker_with_recovery_command(self):
        self.configure_fresh_entry()
        create_goal(self.repo, 'G-BLOCKED', 'Blocked work', '', 'Outcome', 'tester',
                    ['tests pass'], status='blocked', approved_by='tester@example.invalid')
        with self.without_installed_cli():
            report = status_report(self.repo)
        self.assertEqual(report['summary']['blocked_goals'], 1)
        self.assertEqual(report['blocked_goals'][0]['id'], 'G-BLOCKED')
        markdown = status_markdown(report)
        self.assertIn('G-BLOCKED blocked', markdown)
        self.assertNotIn('未命中高等级阻塞信号', markdown)
        self.assertTrue(any(
            f'goal show --repo {subprocess.list2cmdline([str(self.repo.resolve())])} --id G-BLOCKED' in action
            if os.name == 'nt' else
            f"goal show --repo {shlex.quote(str(self.repo.resolve()))} --id G-BLOCKED" in action
            for action in report['next_actions']))

    def test_blocked_goal_limit_keeps_total_count_but_bounds_detail_lists(self):
        self.configure_fresh_entry()
        for index in range(3):
            create_goal(self.repo, f'G-BLOCKED-{index}', f'Blocked {index}', '', 'Outcome',
                        'tester', ['tests pass'], status='blocked',
                        approved_by='tester@example.invalid')
        report = status_report(self.repo, limit=2)
        self.assertEqual(report['summary']['blocked_goals'], 3)
        self.assertEqual(len(report['blocked_goals']), 2)
        self.assertEqual(len(report['goals']), 2)
        self.assertEqual(report['overall'], 'needs_attention')

    def test_status_markdown_does_not_hide_active_goals_behind_blocked_limit(self):
        self.configure_fresh_entry()
        create_goal(self.repo, 'G-ACTIVE', 'Active work', '', 'Outcome', 'tester',
                    ['tests pass'], status='active', approved_by='tester@example.invalid')
        create_goal(self.repo, 'G-BLOCKED', 'Blocked work', '', 'Outcome', 'tester',
                    ['tests pass'], status='blocked', approved_by='tester@example.invalid')
        report = status_report(self.repo, limit=1)
        self.assertEqual(report['summary']['active_goals'], 1)
        self.assertEqual([goal['id'] for goal in report['goals']], ['G-BLOCKED'])
        markdown = status_markdown(report)
        self.assertNotIn('没有正在推进', markdown)
        self.assertIn('1 个活跃目标', markdown)
        self.assertIn('调大 --limit', markdown)

    def test_fresh_status_includes_goals_active_runs_and_evidence(self):
        self.configure_fresh_entry()
        create_goal(self.repo, 'G-1', 'Ship', '', 'Working feature', 'tester',
                    ['tests pass'], status='approved', approved_by='tester@example.invalid')
        start_run(self.repo, 'G-1', 'T-1',
                  'R-1', 'agent', 'local', 'test-model')
        report = status_report(self.repo)
        self.assertEqual(report['kind'], 'project_status_report')
        self.assertTrue(report['entry']['fresh'])
        self.assertEqual(report['summary']['active_runs'], 1)
        self.assertEqual(report['goals'][0]['id'], 'G-1')
        self.assertTrue(report['goals'][0]['has_active_run'])
        self.assertFalse(report['goals'][0]['waiting_for_execution'])
        self.assertIn('.project-memory/receipts/', [e['path'] for e in report['evidence']])
        self.assertIn('不证明测试语义', report['caveat'])
        markdown = status_markdown(report)
        self.assertIn('## 下一步', markdown)
        self.assertIn('G-1', markdown)
        self.assertIn('验证效率', markdown)

    def test_status_keeps_approved_goals_visible_without_suggesting_execution(self):
        self.configure_fresh_entry()
        create_goal(self.repo, 'G-APPROVED', 'Approved work', '', 'Outcome', 'tester',
                    ['tests pass'], status='approved', approved_by='tester@example.invalid')
        report = status_report(self.repo)
        self.assertEqual(report['summary']['approved_goals'], 1)
        self.assertEqual(report['goals'][0]['id'], 'G-APPROVED')
        self.assertEqual(report['goals'][0]['status'], 'approved')
        self.assertFalse(report['goals'][0]['waiting_for_execution'])
        self.assertEqual(report['metrics']['goals_waiting_for_execution'], 0)
        self.assertFalse(any('启动或恢复执行' in action for action in report['next_actions']))
        markdown = status_markdown(report)
        self.assertIn('已批准 1', markdown)
        self.assertIn('待安排执行 0', markdown)
        self.assertIn('G-APPROVED', markdown)

    def test_status_suggests_execution_only_for_active_goal_without_executor(self):
        self.configure_fresh_entry()
        create_goal(self.repo, 'G-ACTIVE', 'Active work', '', 'Outcome', 'tester',
                    ['tests pass'], status='active', approved_by='tester@example.invalid')
        start_run(self.repo, 'G-ACTIVE', 'T-1', 'R-REVIEW', 'reviewer', 'local',
                  'test-model', role='verifier')
        report = status_report(self.repo)
        self.assertTrue(report['goals'][0]['waiting_for_execution'])
        self.assertEqual(report['metrics']['goals_waiting_for_execution'], 1)
        self.assertTrue(any('启动或恢复执行' in action for action in report['next_actions']))
        self.assertIn('待安排执行 1', status_markdown(report))

        start_run(self.repo, 'G-ACTIVE', 'T-1', 'R-EXECUTE', 'executor', 'local',
                  'test-model')
        report = status_report(self.repo)
        self.assertFalse(report['goals'][0]['waiting_for_execution'])
        self.assertEqual(report['metrics']['goals_waiting_for_execution'], 0)
        self.assertFalse(any('启动或恢复执行' in action for action in report['next_actions']))

    def test_missing_entry_action_requires_actual_review_before_current(self):
        self.configure_fresh_entry()
        (self.repo / 'docs/CURRENT.md').unlink()
        report = status_report(self.repo)
        action = next(item for item in report['next_actions'] if 'docs/CURRENT.md' in item)
        self.assertIn('完成实际核查后', action)
        self.assertIn('status: current', action)
        self.assertIn('last_verified_at', action)

    def test_stale_entry_is_a_blocking_signal(self):
        self.configure_fresh_entry()
        entry = self.repo / 'docs/CURRENT.md'
        entry.write_text(entry.read_text(encoding='utf-8').replace(
            dt.datetime.now(dt.timezone.utc).date().isoformat(), '2000-01-01'), encoding='utf-8')
        report = status_report(self.repo)
        self.assertEqual(report['overall'], 'needs_attention')
        self.assertGreater(report['entry']['age_days'], 90)
        self.assertTrue(any('复核 docs/CURRENT.md' in action for action in report['next_actions']))

    def test_entry_date_requires_a_complete_calendar_date(self):
        self.configure_fresh_entry()
        entry = self.repo / 'docs/CURRENT.md'
        today = dt.datetime.now(dt.timezone.utc).date().isoformat()
        entry.write_text(entry.read_text(encoding='utf-8').replace(
            today, today + 'T00:00:00Z'), encoding='utf-8')
        report = status_report(self.repo)
        self.assertFalse(report['entry']['fresh'])
        self.assertIn('last_verified_at', report['entry']['problem'])
        checks = {check['id']: check for check in doctor_report(self.repo)['checks']}
        self.assertEqual(checks['entry_doc']['status'], 'fail')

    def test_status_rejects_goal_directory_linked_outside(self):
        outside = tempfile.TemporaryDirectory(prefix='pm-experience-outside-')
        self.addCleanup(outside.cleanup)
        target = Path(outside.name) / 'goals'
        target.mkdir()
        (target / 'outside.json').write_text(json.dumps({
            'id': 'G-OUTSIDE', 'status': 'approved',
        }), encoding='utf-8')
        link = self.repo / '.project-memory/goals'
        self.link_directory(target, link)
        try:
            with self.assertRaises(PMError):
                status_report(self.repo)
        finally:
            self.remove_directory_link(link)

    def test_timing_rejects_receipt_directory_linked_outside(self):
        outside = tempfile.TemporaryDirectory(prefix='pm-experience-outside-')
        self.addCleanup(outside.cleanup)
        target = Path(outside.name) / 'receipts'
        target.mkdir()
        head = self.git('rev-parse', 'HEAD').stdout.strip()
        (target / 'outside.json').write_text(json.dumps({
            'kind': 'execution_receipt', 'receipt_id': 'EXE-outside',
            'commit_sha': head, 'command': 'outside-command', 'exit_code': 0,
            'timing': {
                'change_started_at': '2026-11-28T08:00:00+00:00',
                'change_time_source': 'explicit',
                'measured_finished_at': '2026-11-28T08:00:10+00:00',
                'change_to_verification_seconds': 10,
                'command_duration_seconds': 1,
            },
        }), encoding='utf-8')
        link = self.repo / '.project-memory/receipts'
        self.link_directory(target, link)
        try:
            with self.assertRaises(PMError):
                timing_report(self.repo)
        finally:
            self.remove_directory_link(link)

    def test_doctor_recovers_from_broken_config_without_crashing(self):
        config = self.repo / '.project-memory/config.json'
        config.parent.mkdir()
        config.write_text('{broken', encoding='utf-8')
        report = doctor_report(self.repo)
        checks = {check['id']: check for check in report['checks']}
        self.assertEqual(checks['config']['status'], 'pass')
        self.assertEqual(checks['config_valid']['status'], 'fail')
        self.assertIn('.project-memory/config.json', checks['config_valid']['next_command'])
        self.assertNotIn('doctor --repo', checks['config_valid']['next_command'])
        self.assertEqual(report['status'], 'fail')
        code, stdout, stderr = self.invoke('--json-errors', 'doctor', '--repo', str(self.repo),
                                           '--format', 'json')
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout)['status'], 'fail')
        self.assertEqual(stderr, '')

    def test_doctor_tooling_recovery_separates_preview_from_write(self):
        self.configure_fresh_entry()
        vendored = self.repo / '.project-memory/tooling/project_memory/__init__.py'
        vendored.parent.mkdir(parents=True)
        vendored.write_text("__version__ = '0.0.0'\n", encoding='utf-8')
        launcher = (Path(cli.__file__).resolve().parent.parent / 'bin'
                    / ('project-memory.cmd' if os.name == 'nt' else 'project-memory'))
        with self.without_installed_cli():
            report = doctor_report(self.repo)
        check = next(item for item in report['checks'] if item['id'] == 'tooling_version')
        self.assertEqual(check['status'], 'warn')
        self.assertIn(str(launcher), check['detail'])
        self.assertNotIn(' -I -P -c ', check['detail'])
        self.assertIn('--write', check['next_command'])
        self.assertIn(str(self.repo.resolve()), check['next_command'])

    def test_doctor_identifies_same_version_tooling_drift_without_writing(self):
        self.configure_fresh_entry()
        init(self.repo, 'none')
        tooling = self.repo / '.project-memory/tooling'
        cli_copy = tooling / 'project_memory/cli.py'
        cli_copy.unlink()
        skill = tooling / 'skill/project-memory/SKILL.md'
        old_skill = skill.read_text(encoding='utf-8') + '\n# Local override\n'
        skill.write_text(old_skill, encoding='utf-8')
        with self.without_installed_cli():
            report = doctor_report(self.repo)
            status = status_report(self.repo)
        check = next(check for check in report['checks'] if check['id'] == 'tooling_version')
        self.assertEqual(check['status'], 'warn')
        self.assertIn('缺少 1 个文件（如 cli.py）', check['detail'])
        self.assertIn('有 1 个文件与当前 CLI 不同（如 SKILL.md）', check['detail'])
        self.assertFalse(cli_copy.exists())
        self.assertEqual(skill.read_text(encoding='utf-8'), old_skill)
        action = next(action for action in status['next_actions'] if 'test-run' in action)
        launcher = (Path(cli.__file__).resolve().parent.parent / 'bin'
                    / ('project-memory.cmd' if os.name == 'nt' else 'project-memory'))
        self.assertIn(str(launcher), action)

    def test_doctor_reports_unavailable_canonical_roots_with_usable_entry(self):
        self.configure_fresh_entry()
        cfg_path = self.repo / '.project-memory/config.json'
        config = json.loads(cfg_path.read_text(encoding='utf-8'))
        config['doc_roots'].extend(['missing-docs', 'README.md'])
        cfg_path.write_text(json.dumps(config), encoding='utf-8')
        report = doctor_report(self.repo)
        checks = {check['id']: check for check in report['checks']}
        self.assertEqual(checks['entry_doc']['status'], 'pass')
        self.assertEqual(checks['doc_roots']['status'], 'fail')
        self.assertIn('missing-docs', checks['doc_roots']['detail'])
        self.assertIn('README.md', checks['doc_roots']['detail'])
        self.assertEqual(report['status'], 'fail')

    def test_config_read_checks_the_file_boundary(self):
        self.configure_fresh_entry()
        config = self.repo / '.project-memory/config.json'
        with mock.patch('project_memory.knowledge.ensure_inside_repo',
                        wraps=ensure_inside_repo) as guard:
            load_config(self.repo)
        guard.assert_any_call(self.repo, config, '配置文件')

    def test_doctor_reports_missing_git_without_crashing(self):
        with mock.patch('project_memory.common.subprocess.run',
                        side_effect=FileNotFoundError('git')):
            report = doctor_report(self.repo)
        checks = {check['id']: check for check in report['checks']}
        self.assertEqual(checks['git_head']['status'], 'warn')
        self.assertIn('git -C', checks['git_head']['next_command'])
        self.assertIn(' init', checks['git_head']['next_command'])
        self.assertIn(' status', checks['git_head']['next_command'])
        self.assertNotIn('git add .', checks['git_head']['next_command'])
        outside = Path(self.tmp.name) / 'outside'
        outside.mkdir()
        result = subprocess.run(checks['git_head']['next_command'], shell=True, cwd=outside,
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((outside / '.git').exists())

    def test_doctor_distinguishes_missing_git_executable(self):
        with mock.patch('project_memory.experience.shutil.which', return_value=None):
            report = doctor_report(self.repo)
        check = next(item for item in report['checks'] if item['id'] == 'git_head')
        self.assertEqual(check['status'], 'warn')
        self.assertIn('未找到 git 可执行文件', check['detail'])
        self.assertIn('PATH', check['next_command'])
        self.assertNotIn('git init', check['next_command'])

    def test_git_sha_error_does_not_suggest_staging_everything(self):
        with tempfile.TemporaryDirectory(prefix='pm-plain-workspace-') as directory:
            root = Path(directory)
            target = root / 'target repo'
            outside = root / 'outside'
            target.mkdir()
            outside.mkdir()
            with self.assertRaises(PMError) as caught:
                git_sha(target)
            result = subprocess.run(caught.exception.next_command, shell=True, cwd=outside,
                                    capture_output=True, text=True, encoding='utf-8')
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertTrue((target / '.git').exists())
            self.assertFalse((outside / '.git').exists())
        self.assertEqual(caught.exception.code, 'GIT_HEAD_REQUIRED')
        self.assertNotIn('git add .', caught.exception.next_command)
        self.assertNotIn('git add .', caught.exception.next_command)

    def test_status_rejects_malformed_record_fields_with_structured_error(self):
        cases = [
            ('goals/G-bad.json', {'id': 'G-bad', 'status': []}, '目标记录的 status'),
            ('runs/T-bad/R-bad.json', {
                'run_id': 'R-bad', 'task': 'T-bad', 'goal_id': [], 'status': 'running',
            }, '执行记录的 goal_id'),
            ('runs/T-bad/R-bad.json', {
                'run_id': 'R-bad', 'task': 'T-bad', 'goal_id': 'G-bad',
                'status': 'running', 'git': ['bad'],
            }, '执行记录的 git'),
            ('defects/T-bad/D-bad.json', {
                'defect_id': 'D-bad', 'task': 'T-bad', 'status': [],
            }, '缺陷记录的 status'),
        ]
        for relative, record, message in cases:
            with self.subTest(relative=relative, message=message):
                path = self.repo / '.project-memory' / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(json.dumps(record), encoding='utf-8')
                try:
                    with self.assertRaisesRegex(PMError, message):
                        status_report(self.repo)
                    code, stdout, stderr = self.invoke(
                        '--json-errors', 'status', '--repo', str(self.repo))
                    self.assertEqual((code, stdout), (1, ''))
                    self.assertEqual(json.loads(stderr)['code'], 'INVALID_RECORD_FIELD')
                finally:
                    path.unlink()

    def test_status_rejects_malformed_created_at_sort_fields(self):
        cases = [
            ('runs/T-bad', 'run_id', [
                {'run_id': 'R-a', 'task': 'T-bad', 'status': 'running', 'created_at': '2026-01-01'},
                {'run_id': 'R-b', 'task': 'T-bad', 'status': 'running', 'created_at': 1},
            ]),
            ('defects/T-bad', 'defect_id', [
                {'defect_id': 'D-a', 'task': 'T-bad', 'status': 'open', 'created_at': '2026-01-01'},
                {'defect_id': 'D-b', 'task': 'T-bad', 'status': 'open', 'created_at': 1},
            ]),
        ]
        for relative, id_field, records in cases:
            with self.subTest(relative=relative):
                directory = self.repo / '.project-memory' / relative
                directory.mkdir(parents=True, exist_ok=True)
                paths = []
                for index, record in enumerate(records):
                    path = directory / f'{index}.json'
                    path.write_text(json.dumps(record), encoding='utf-8')
                    paths.append(path)
                try:
                    with self.assertRaisesRegex(PMError, 'created_at'):
                        status_report(self.repo)
                finally:
                    for path in paths:
                        path.unlink()

    def test_timing_duplicate_receipt_id_does_not_change_metrics(self):
        receipt_dir = self.repo / '.project-memory/receipts'
        receipt_dir.mkdir(parents=True)
        receipt = {
            'kind': 'execution_receipt', 'receipt_id': 'EXE-duplicate',
            'commit_sha': '', 'command': 'pytest', 'exit_code': 0,
            'timing': {
                'change_started_at': '2026-11-28T08:00:00+00:00',
                'change_time_source': 'explicit',
                'measured_finished_at': '2026-11-28T08:00:01+00:00',
                'change_to_verification_seconds': 1,
                'command_duration_seconds': 1,
            },
        }
        original = receipt_dir / 'EXE-original.json'
        original.write_text(json.dumps(receipt), encoding='utf-8')
        before = timing_report(self.repo)
        (receipt_dir / 'EXE-copy.json').write_text(json.dumps(receipt), encoding='utf-8')
        after = timing_report(self.repo)
        self.assertEqual(after['counts']['receipt_files'], 2)
        self.assertEqual(after['counts']['timed'], before['counts']['timed'])
        self.assertEqual(after['summary'], before['summary'])
        self.assertEqual(after['by_command'], before['by_command'])
        self.assertEqual(len(after['records']), 1)
        self.assertEqual(after['invalid'], [])
        receipt['timing']['change_to_verification_seconds'] = 2
        receipt['timing']['measured_finished_at'] = '2026-11-28T08:00:02+00:00'
        (receipt_dir / 'EXE-copy.json').write_text(json.dumps(receipt), encoding='utf-8')
        conflict = timing_report(self.repo)
        self.assertEqual(conflict['counts']['timed'], 0)
        self.assertEqual(conflict['counts']['invalid'], 2)
        self.assertTrue(all('receipt_id' in item['problem'] for item in conflict['invalid']))

    def test_status_limit_is_validated(self):
        for value in (0, 21, True):
            with self.subTest(value=value), self.assertRaises(PMError):
                status_report(self.repo, limit=value)

    def test_cli_status_json_compact_and_markdown_output(self):
        self.configure_fresh_entry()
        full = status_report(self.repo)
        code, stdout, stderr = self.invoke('--response-profile', 'compact', 'status',
                                           '--repo', str(self.repo), '--format', 'json')
        self.assertEqual((code, stderr), (0, ''))
        report = json.loads(stdout)
        self.assertEqual(report['kind'], 'project_status_report')
        self.assertNotIn('_compact', report)
        self.assertLessEqual(len(json.dumps(report)), len(json.dumps(full)))
        code, stdout, stderr = self.invoke('status', '--repo', str(self.repo))
        self.assertEqual((code, stderr), (0, ''))
        self.assertIn('# 项目状态', stdout)
        output = self.repo / 'status.md'
        code, stdout, _ = self.invoke('status', '--repo', str(self.repo), '--output', str(output))
        self.assertEqual(code, 0)
        self.assertIn('# 项目状态', stdout)
        written = output.read_text(encoding='utf-8')
        self.assertIn('# 项目状态', written)
        self.assertIn('## 下一步', written)

    def test_cli_compact_marks_real_timing_truncation(self):
        receipt_dir = self.repo / '.project-memory/receipts'
        receipt_dir.mkdir(parents=True)
        head = self.git('rev-parse', 'HEAD').stdout.strip()
        for index in range(10):
            finished = f'2026-11-28T08:01:{index:02d}+00:00'
            (receipt_dir / f'EXE-{index}.json').write_text(json.dumps({
                'kind': 'execution_receipt', 'receipt_id': f'EXE-{index}',
                'commit_sha': head, 'command': 'python -m pytest', 'exit_code': 0,
                'timing': {
                    'change_started_at': '2026-11-28T08:00:00+00:00',
                    'change_time_source': 'explicit', 'measured_finished_at': finished,
                    'change_to_verification_seconds': 60 + index,
                    'command_duration_seconds': 1,
                },
            }), encoding='utf-8')
        code, stdout, stderr = self.invoke('--response-profile', 'compact', 'timing', 'report',
                                           '--repo', str(self.repo), '--limit', '10')
        self.assertEqual((code, stderr), (0, ''))
        report = json.loads(stdout)
        self.assertEqual(len(report['records']), 8)
        self.assertTrue(report['_compact']['lossy'])
        self.assertEqual(report['_compact']['policy']['max_list'], 8)

    def test_json_errors_cover_argument_parsing(self):
        code, stdout, stderr = self.invoke('--json-errors', 'status', '--limit', 'abc')
        self.assertEqual((code, stdout), (2, ''))
        error = json.loads(stderr)
        self.assertEqual(error['code'], 'INVALID_ARGUMENTS')
        self.assertIn('无效整数值', error['message'])
        self.assertIn('--help', error['next_command'])
        self.assertIn('abc', error['details']['argument_error'])

    def test_plain_argument_errors_keep_usage_output(self):
        code, stdout, stderr = self.invoke('status', '--limit', 'abc')
        self.assertEqual((code, stdout), (2, ''))
        self.assertIn('用法：', stderr)
        self.assertIn('无效整数值', stderr)

    def test_invalid_status_limit_has_specific_recovery_error(self):
        code, stdout, stderr = self.invoke('--json-errors', 'status', '--repo', str(self.repo),
                                           '--limit', '0')
        self.assertEqual((code, stdout), (1, ''))
        error = json.loads(stderr)
        self.assertEqual(error['code'], 'INVALID_LIMIT')
        self.assertIn('--limit 5', error['next_command'])
        self.assertNotIn('<目标仓库>', error['next_command'])
        outside = Path(self.tmp.name) / 'outside'
        outside.mkdir()
        env = os.environ.copy()
        env['PYTHONUTF8'] = '1'
        result = subprocess.run(error['next_command'], shell=True, cwd=outside, env=env,
                                capture_output=True, text=True, encoding='utf-8')
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((outside / '.project-memory').exists())

    def test_tutorial_sets_up_distribution_launcher_before_using_it(self):
        root = Path(cli.__file__).resolve().parent.parent
        tutorial = (root / 'docs/TUTORIAL.zh-CN.md').read_text(encoding='utf-8')
        self.assertLess(tutorial.index('cd /path/to/Project-Memory'),
                        tutorial.index('export PROJECT_MEMORY_PYTHON='))

    def test_tutorial_first_start_retrieves_seeded_canonical_example(self):
        root = Path(cli.__file__).resolve().parent.parent
        tutorial = (root / 'docs/TUTORIAL.zh-CN.md').read_text(encoding='utf-8')
        marker = '新建 `docs/client-timeout.md`'
        self.assertIn(marker, tutorial)
        self.assertLess(tutorial.index(marker), tutorial.index('project-memory start'))
        section = tutorial.split(marker, 1)[1]
        match = re.search(r'```markdown\n(.*?)```', section, re.DOTALL)
        self.assertIsNotNone(match)
        init(self.repo, 'none')
        example = self.repo / 'docs/client-timeout.md'
        example.parent.mkdir(parents=True, exist_ok=True)
        example.write_text(match.group(1).replace(
            'YYYY-MM-DD', dt.datetime.now(dt.timezone.utc).date().isoformat()), encoding='utf-8')
        task = self.repo / 'task.json'
        task.write_text(json.dumps({
            'id': 'demo-001', 'title': '为请求客户端增加超时',
            'body': '目标：超时可配置，默认 30 秒。验收：单测覆盖超时与重试。',
        }, ensure_ascii=False), encoding='utf-8')
        code, stdout, stderr = self.invoke(
            'start', '--repo', str(self.repo), '--task-file', str(task), '--top-k', '6')
        self.assertEqual(code, 0, stderr)
        payload = json.loads(stdout)
        self.assertIn('docs/client-timeout.md', [item['path'] for item in payload['retrieved']])

    def test_readme_quick_start_validates_selected_python(self):
        root = Path(cli.__file__).resolve().parent.parent
        readme = (root / 'README.md').read_text(encoding='utf-8')
        startup = readme.split('### 启动 CLI\n', 1)[1].split('\n### ', 1)[0]
        commands = dict(re.findall(r'```(powershell|bash)\n(.*?)\n```', startup, flags=re.DOTALL))
        for shell, launcher in (('powershell', 'project-memory.cmd'), ('bash', 'project-memory')):
            with self.subTest(shell=shell):
                command = commands[shell]
                self.assertIn('assert sys.version_info >= (3, 11)', command)
                self.assertIn('print(sys.executable)', command)
                self.assertIn('PROJECT_MEMORY_PYTHON', command)
                self.assertIn(f'{launcher} --version', command)

    def test_data_contract_distinguishes_argument_and_runtime_exit_codes(self):
        root = Path(cli.__file__).resolve().parent.parent
        contract = (root / 'skill/project-memory/references/data-contracts.md').read_text(
            encoding='utf-8')
        self.assertIn('参数错误使用 `INVALID_ARGUMENTS`，退出码 2', contract)
        self.assertIn('`INVALID_LIMIT` 使用退出码 1', contract)

    def test_snapshot_unborn_head_gives_commit_recovery(self):
        with tempfile.TemporaryDirectory(prefix='pm-unborn-') as directory:
            repo = Path(directory)
            subprocess.run(['git', '-C', str(repo), 'init', '-q'], check=True)
            with self.assertRaises(PMError) as caught:
                resolve_commit(repo)
        self.assertEqual(caught.exception.code, 'GIT_HEAD_REQUIRED')
        self.assertTrue(caught.exception.next_command.endswith(' status'))

    def test_init_help_requires_explicit_docs_root_for_legacy_doc_directory(self):
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout), self.assertRaises(SystemExit) as caught:
            cli.main(['init', '--help'])
        self.assertEqual(caught.exception.code, 0)
        self.assertIn('必须显式传入 --docs-root', stdout.getvalue())
        self.assertNotIn('优先使用', stdout.getvalue())

    def test_structured_errors_have_code_and_next_command(self):
        code, stdout, stderr = self.invoke('--json-errors', 'start', '--repo', str(self.repo))
        self.assertEqual((code, stdout), (1, ''))
        error = json.loads(stderr)
        self.assertEqual(error['code'], 'TASK_SOURCE_REQUIRED')
        self.assertIn('--task-file', error['next_command'])
        code, stdout, stderr = self.invoke('start', '--repo', str(self.repo))
        self.assertEqual((code, stdout), (1, ''))
        self.assertIn('下一步：', stderr)

    def test_doctor_reports_skill_install_states_and_never_overwrites(self):
        init(self.repo, 'none')
        report_none = doctor_report(self.repo)
        skill_none = next(c for c in report_none['checks'] if c['id'] == 'skill_install')
        self.assertEqual(skill_none['status'], 'info')
        self.assertIsNone(skill_none['next_command'])
        self.assertEqual(report_none['onboarding']['skills'], {'agents': 'missing', 'claude': 'missing'})

        init(self.repo, 'agents')
        report_agents = doctor_report(self.repo)
        skill_agents = next(c for c in report_agents['checks'] if c['id'] == 'skill_install')
        self.assertEqual(skill_agents['status'], 'pass')
        self.assertIsNone(skill_agents['next_command'])
        self.assertEqual(report_agents['onboarding']['skills'], {'agents': 'synced', 'claude': 'missing'})

        skill_md = self.repo / '.agents/skills/project-memory/SKILL.md'
        skill_md.write_text(skill_md.read_text(encoding='utf-8') + '\n<!-- custom -->\n', encoding='utf-8')
        report_drift = doctor_report(self.repo)
        skill_drift = next(c for c in report_drift['checks'] if c['id'] == 'skill_install')
        self.assertEqual(skill_drift['status'], 'warn')
        self.assertIsNone(skill_drift['next_command'])
        self.assertEqual(report_drift['onboarding']['skills']['agents'], 'drifted')
        self.assertIn('<!-- custom -->', skill_md.read_text(encoding='utf-8'))

    def test_doctor_reports_platform_isolation_trust_anchors_and_mcp_onboarding(self):
        init(self.repo, 'both')
        host_doc = doctor_report(self.repo)
        host_iso = next(c for c in host_doc['checks'] if c['id'] == 'trusted_isolation')
        self.assertIn(host_iso['status'], {'pass', 'info'})
        self.assertIsNone(host_iso['next_command'])

        with mock.patch('project_memory.experience.sys.platform', 'darwin'):
            darwin_iso = _trusted_isolation_check()
        self.assertEqual(darwin_iso['status'], 'info')
        self.assertIn('macOS', darwin_iso['detail'])
        self.assertIsNone(darwin_iso['next_command'])

        with mock.patch('project_memory.experience.sys.platform', 'linux'), \
             mock.patch('project_memory.experience.trusted_exec._native_wsl_distro', return_value=None), \
             mock.patch.dict(os.environ, {linux_exec.DISABLE_ENV: '1'}, clear=False):
            linux_iso = _trusted_isolation_check()
        self.assertEqual(linux_iso['status'], 'info')
        self.assertIn('Bubblewrap', linux_iso['detail'])

        env_clean = {k: v for k, v in os.environ.items()
                     if k != trusted_exec.DISABLE_ENV}
        env_clean[trusted_exec.WSL_EXE_ENV] = 'C:\\Windows\\System32\\wsl.exe'
        with mock.patch('project_memory.experience.sys.platform', 'win32'), \
             mock.patch.dict(os.environ, env_clean, clear=True):
            win_iso = _trusted_isolation_check()
        self.assertEqual(win_iso['status'], 'pass')
        self.assertIn('WSL', win_iso['detail'])

        with mock.patch('project_memory.experience.authority.load_anchor',
                        side_effect=[(None, '未配置'), (None, '未配置')]), \
             mock.patch('project_memory.experience.authority.separate_execution_anchor_configured',
                        return_value=False):
            no_anchor_doc = doctor_report(self.repo)
        anchor_info = next(c for c in no_anchor_doc['checks'] if c['id'] == 'trust_anchors')
        self.assertEqual(anchor_info['status'], 'info')
        self.assertFalse(no_anchor_doc['onboarding']['anchors']['reviewer']['trusted'])

        with mock.patch('project_memory.experience.authority.load_anchor',
                        side_effect=[({'anchor_id': 'ANCHOR-TEST'}, 'ok'), (None, '未配置')]), \
             mock.patch('project_memory.experience.authority.separate_execution_anchor_configured',
                        return_value=False):
            with_anchor_doc = doctor_report(self.repo)
        anchor_pass = next(c for c in with_anchor_doc['checks'] if c['id'] == 'trust_anchors')
        self.assertEqual(anchor_pass['status'], 'pass')
        self.assertEqual(with_anchor_doc['onboarding']['anchors']['reviewer'],
                         {'trusted': True, 'anchor_id': 'ANCHOR-TEST', 'reason': 'ok'})

        with self.without_installed_cli():
            fallback_doc = doctor_report(self.repo)
        mcp = fallback_doc['onboarding']['mcp_server']
        self.assertEqual(mcp['command'], sys.executable)
        self.assertEqual(mcp['args'][:2], ['-I', '-P'])
        self.assertIn('mcp', mcp['args'])
        self.assertEqual(set(mcp['config_json']['mcpServers']['project-memory']), {'command', 'args'})
        md = doctor_markdown(fallback_doc)
        self.assertIn('## 团队与 Agent 接入引导', md)
        self.assertIn('.project-memory/templates/AGENTS.snippet.md', md)
        self.assertIn('"mcpServers"', md)

        (self.repo / 'AGENTS.md').write_text('Always use project-memory.\n', encoding='utf-8')
        md_with_guide = doctor_markdown(doctor_report(self.repo))
        self.assertIn('已引用 `project-memory`', md_with_guide)


class AgentContractTest(unittest.TestCase):
    def test_compact_is_explicitly_lossy_and_preserves_action_lists(self):
        original = {'kind': 'demo', 'items': list(range(30)),
                    'next_actions': [f'action-{i}' for i in range(30)],
                    'text': 'x' * 5000}
        compact = compact_payload(original)
        self.assertEqual(len(compact['items']), 8)
        self.assertEqual(len(compact['next_actions']), 20)
        self.assertTrue(compact['_compact']['lossy'])
        self.assertEqual(compact['_compact']['policy']['max_list'], 8)
        self.assertLess(output_stats(compact)['compact']['characters'],
                        output_stats(original)['full']['characters'])
        self.assertEqual(len(original['items']), 30)

    def test_compact_preserves_executable_recovery_command(self):
        command = 'project-memory status --repo C:\\' + 'very-long-directory\\' * 50 + ' --limit 5'
        compact = compact_payload({'error': {'next_command': command}})
        self.assertEqual(compact['error']['next_command'], command)
        self.assertNotIn('_compact', compact)

    def test_compact_leaves_small_payload_unchanged(self):
        payload = {'kind': 'demo', 'items': [1, 2], 'next_actions': ['run tests']}
        self.assertEqual(compact_payload(payload), payload)

    def test_compact_validates_limits(self):
        for kwargs in ({'max_list': 0}, {'max_string': 0}):
            with self.subTest(kwargs=kwargs), self.assertRaises(ValueError):
                compact_payload({}, **kwargs)


class SkillContractTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.root = Path(cli.__file__).resolve().parent.parent
        cls.skill = cls.root / 'skill/project-memory'
        cls.workflows = (cls.skill / 'references/workflows.md').read_text(encoding='utf-8')

    @staticmethod
    def profile_contract(text):
        section = text.split('## 可选能力配置', 1)[1]
        match = re.search(r'```json\n(.*?)\n```', section, re.S)
        if match is None:
            raise AssertionError('能力配置缺少 JSON 契约块')
        return json.loads(match.group(1))

    def assert_profile_contract(self, contract):
        self.assertEqual(contract['default'], 'baseline/1')
        self.assertEqual(contract['profiles']['baseline/1']['mode'], 'serial')
        assisted = contract['profiles']['tool-assisted/1']
        self.assertEqual(assisted['fallback'], 'baseline/1')
        self.assertEqual(set(assisted['selector']),
                         {'current_agent', 'runtime_adapter', 'user'})
        self.assertEqual(set(assisted['basis']),
                         {'tool_manifest', 'read_only_probe', 'user_confirmation'})
        self.assertTrue(set(assisted['basis']).isdisjoint(contract['forbidden_basis']))
        self.assertTrue({'model_name', 'self_reported_ability', 'prior_session'}
                        <= set(contract['forbidden_basis']))
        self.assertTrue({'evidence_levels_unchanged', 'criterion_coverage_unchanged',
                         'independent_verification_unchanged', 'human_approval_unchanged',
                         'persisted_schema_unchanged'} <= set(contract['invariants']))
        self.assertIn('checkpoint', contract['audit'])

    def test_skill_profile_is_explicit_reversible_and_does_not_guess_models(self):
        contract = self.profile_contract(self.workflows)
        self.assert_profile_contract(contract)
        section = self.workflows.split('## 可选能力配置', 1)[1]
        for phrase in ('默认使用 baseline/1', '不得根据模型名', '回退到 baseline/1',
                       '只读', '不自动安装', '不联网'):
            self.assertIn(phrase, section)
        mutant = json.loads(json.dumps(contract))
        mutant['profiles']['tool-assisted/1']['basis'] = ['self_reported_ability']
        with self.assertRaises(AssertionError):
            self.assert_profile_contract(mutant)

    def test_skill_entry_points_to_optional_profile_without_changing_core_gates(self):
        text = (self.skill / 'SKILL.md').read_text(encoding='utf-8')
        self.assertIn('可选能力配置', text)
        self.assertIn('baseline/1', text)
        self.assertIn('不得根据模型名、自报能力或历史会话', text)
        self.assertIn('证据级别、criterion 覆盖、独立验证、人工审批和持久化 schema', text)

    def test_canonical_skill_and_agent_mirror_are_byte_identical(self):
        mirror = self.root / '.agents/skills/project-memory'
        canonical_files = {path.relative_to(self.skill): path
                           for path in self.skill.rglob('*') if path.is_file()}
        mirror_files = {path.relative_to(mirror): path
                        for path in mirror.rglob('*') if path.is_file()}
        self.assertEqual(set(canonical_files), set(mirror_files))
        for relative in canonical_files:
            with self.subTest(path=relative.as_posix()):
                self.assertEqual(canonical_files[relative].read_bytes(),
                                 mirror_files[relative].read_bytes())

    def test_documented_resume_commands_are_accepted_by_real_parser(self):
        commands = re.findall(r'^project-memory run resume[^\n\\]*(?:\\\n[^\n\\]*)*',
                              self.workflows, re.M)
        self.assertTrue(commands)
        for command in commands:
            with self.subTest(command=command):
                tokens = shlex.split(command.replace('\\\n', ' '))
                self.assertIn('--task', tokens)
                cli.parser().parse_args(tokens[1:])
        skill = (self.skill / 'SKILL.md').read_text(encoding='utf-8')
        self.assertIn('run resume --task TASK [--run-id RUN] [--goal GOAL]', skill)

    def test_positive_verify_examples_include_coverage_inputs(self):
        paths = (self.root / 'README.md', self.root / 'docs/OPERATIONS.zh-CN.md',
                 self.skill / 'references/workflows.md')
        for path in paths:
            text = path.read_text(encoding='utf-8')
            commands = re.findall(r'^project-memory verify[^\n\\]*(?:\\\n[^\n\\]*)*', text, re.M)
            for command in commands:
                tokens = shlex.split(command.replace('\\\n', ' '))
                if 'pass' not in tokens:
                    continue
                with self.subTest(path=path.name, command=command):
                    self.assertNotEqual('--criterion-evidence' in tokens, '--covers' in tokens)
                    if '--covers' in tokens:
                        args = cli.parser().parse_args(tokens[1:])
                        self.assertEqual(args.evidence_level, 'locally_observed')
                        self.assertTrue(args.test_receipt)
                        self.assertTrue(all(criterion and claim.strip()
                                            for criterion, claim in args.covers))

    def test_criterion_schema_covers_runtime_review_statuses(self):
        schema = json.loads((self.skill / 'assets/criterion-evidence.schema.json').read_text(
            encoding='utf-8'))
        review = schema['properties']['criteria']['items']['properties']
        self.assertTrue(COVERAGE_REVIEW_STATUSES <= set(review['coverage_review_status']['enum']))
        self.assertIn('coverage_review_ref', review)

    def test_tutorial_matches_default_formats_and_all_finish_gates(self):
        tutorial = (self.root / 'docs/TUTORIAL.zh-CN.md').read_text(encoding='utf-8')
        self.assertNotIn('所有命令输出 JSON', tutorial)
        self.assertIn('`status` 和 `doctor` 默认输出 Markdown', tutorial)
        self.assertIn('`timing report` 和 `reconcile` 默认输出 JSON', tutorial)
        self.assertIn('六个 gate', tutorial)
        for gate_id in ('pr_merge_evidence', 'test_evidence_present', 'ci_evidence',
                        'docs_impact', 'review_attestation', 'knowledge_audit'):
            self.assertIn(gate_id, tutorial)

    def test_operations_describes_local_locking_without_claiming_no_lock(self):
        operations = (self.root / 'docs/OPERATIONS.zh-CN.md').read_text(encoding='utf-8')
        self.assertNotIn('没有自动模型编排、后台调度器或并发锁', operations)
        self.assertIn('本地记录写有文件锁', operations)
        self.assertIn('跨机器仍靠乐观检查和人工裁决', operations)


if __name__ == '__main__':
    unittest.main()
