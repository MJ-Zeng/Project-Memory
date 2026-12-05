from __future__ import annotations

import contextlib
import datetime as dt
import io
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from project_memory import cli
from project_memory.common import PMError
from project_memory.execution import run_command, verify_receipt
from project_memory.timing import timing_markdown, timing_report


class VerificationTimingTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.repo = Path(self.tmp.name)
        self.git('init', '-q')
        self.git('config', 'user.email', 'test@example.invalid')
        self.git('config', 'user.name', 'Test')
        (self.repo / 'README.md').write_text('hello\n', encoding='utf-8')
        self.git('add', 'README.md')
        self.git('commit', '-qm', 'baseline')
        self.base = self.git('rev-parse', 'HEAD').stdout.strip()

    def tearDown(self):
        self.tmp.cleanup()

    def git(self, *args, env=None):
        return subprocess.run(['git', '-C', str(self.repo), *args], check=True,
                              capture_output=True, text=True, encoding='utf-8', env=env)

    def run_quiet(self, code=0):
        return run_command(self.repo, [sys.executable, '-c', f'import sys; sys.exit({code})'],
                           self.base, executed_by='timing-test', mode='local')

    def test_receipt_records_commit_timing_by_default(self):
        out = self.run_quiet()
        timing = out['receipt']['timing']
        commit_time = self.git('show', '-s', '--format=%cI', self.base).stdout.strip()
        self.assertEqual(timing['change_time_source'], 'commit')
        self.assertEqual(timing['change_started_at'],
                         dt.datetime.fromisoformat(commit_time).astimezone(dt.timezone.utc)
                         .isoformat(timespec='microseconds'))
        self.assertGreaterEqual(timing['command_duration_seconds'], 0)
        self.assertGreaterEqual(timing['change_to_verification_seconds'], 0)
        self.assertTrue(verify_receipt(self.repo, out['path'])['valid'])

    def test_explicit_change_start_records_failed_verification(self):
        changed = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=60)
        out = run_command(self.repo, [sys.executable, '-c', 'import sys; sys.exit(7)'],
                          self.base, executed_by='timing-test', mode='local',
                          changed_at=changed.isoformat())
        timing = out['receipt']['timing']
        self.assertEqual(out['receipt']['exit_code'], 7)
        self.assertEqual(timing['change_time_source'], 'explicit')
        self.assertGreaterEqual(timing['change_to_verification_seconds'], 60)
        report = timing_report(self.repo)
        self.assertEqual(report['counts']['timed'], 1)
        self.assertEqual(report['counts']['failed'], 1)
        self.assertEqual(report['records'][0]['exit_code'], 7)

    def test_invalid_change_start_is_rejected_before_writing(self):
        before = sorted((self.repo / '.project-memory' / 'receipts').glob('*.json')) \
            if (self.repo / '.project-memory' / 'receipts').is_dir() else []
        future = dt.datetime.now(dt.timezone.utc) + dt.timedelta(hours=1)
        for value in ('not-a-time', '2026-11-28T08:00:00', future.isoformat()):
            with self.subTest(value=value), self.assertRaises(PMError):
                run_command(self.repo, [sys.executable, '-c', 'pass'], self.base,
                            executed_by='timing-test', mode='local', changed_at=value)
        after = sorted((self.repo / '.project-memory' / 'receipts').glob('*.json')) \
            if (self.repo / '.project-memory' / 'receipts').is_dir() else []
        self.assertEqual(before, after)
        self.assertFalse((self.repo / '.project-memory' / 'snapshots').exists())

    def test_report_summarizes_and_separates_legacy_and_invalid(self):
        receipt_dir = self.repo / '.project-memory' / 'receipts'
        receipt_dir.mkdir(parents=True)
        start = '2026-11-28T08:00:00+00:00'
        fixtures = [
            ('EXE-a.json', 0, 'python -m pytest', 10.0, 2.0, '2026-11-28T08:00:10+00:00'),
            ('EXE-b.json', 1, 'python -m pytest', 30.0, 4.0, '2026-11-28T08:00:30+00:00'),
        ]
        for name, exit_code, command, change_seconds, duration, finished in fixtures:
            receipt = {
                'kind': 'execution_receipt', 'receipt_id': name[:-5], 'commit_sha': self.base,
                'command': command, 'exit_code': exit_code,
                'started_at': finished, 'finished_at': finished,
                'timing': {
                    'change_started_at': start, 'change_time_source': 'explicit',
                    'measured_finished_at': finished,
                    'change_to_verification_seconds': change_seconds,
                    'command_duration_seconds': duration,
                },
            }
            (receipt_dir / name).write_text(json.dumps(receipt), encoding='utf-8')
        (receipt_dir / 'EXE-legacy.json').write_text(
            json.dumps({'kind': 'execution_receipt', 'receipt_id': 'EXE-legacy'}), encoding='utf-8')
        (receipt_dir / 'EXE-invalid.json').write_text(json.dumps({
            'kind': 'execution_receipt', 'receipt_id': 'EXE-invalid', 'commit_sha': self.base,
            'command': 'bad', 'exit_code': 0,
            'timing': {
                'change_started_at': start, 'change_time_source': 'explicit',
                'measured_finished_at': '2026-11-28T08:00:10+00:00',
                'change_to_verification_seconds': -1,
                'command_duration_seconds': 1,
            },
        }), encoding='utf-8')
        (receipt_dir / 'EXE-malformed-timing.json').write_text(json.dumps({
            'kind': 'execution_receipt', 'receipt_id': 'EXE-malformed-timing',
            'command': 'bad', 'exit_code': 0, 'timing': [],
        }), encoding='utf-8')

        report = timing_report(self.repo, limit=1)
        self.assertEqual(report['counts'], {
            'receipt_files': 5, 'timed': 2, 'legacy_without_timing': 1,
            'invalid': 2, 'passed': 1, 'failed': 1,
        })
        summary = report['summary']['change_to_verification_seconds']
        self.assertEqual(summary['median'], 20.0)
        self.assertEqual(summary['p90'], 30.0)
        self.assertEqual(len(report['records']), 1)
        self.assertEqual(report['by_command'][0]['count'], 2)
        markdown = timing_markdown(report)
        self.assertIn('| 改动→验证 | 2 | 10.000 | 20.000 | 20.000 | 30.000 | 30.000 |', markdown)
        self.assertIn('EXE-invalid.json', markdown)
        self.assertIn('EXE-malformed-timing.json', markdown)

    def test_report_groups_change_timing_by_source(self):
        receipt_dir = self.repo / '.project-memory/receipts'
        receipt_dir.mkdir(parents=True)
        finished = '2026-11-28T08:00:10+00:00'
        fixtures = [
            ('EXE-commit', '2020-01-01T00:00:00+00:00', 'commit'),
            ('EXE-explicit', '2026-11-28T08:00:00+00:00', 'explicit'),
        ]
        for receipt_id, started, source in fixtures:
            elapsed = (dt.datetime.fromisoformat(finished) -
                       dt.datetime.fromisoformat(started)).total_seconds()
            (receipt_dir / f'{receipt_id}.json').write_text(json.dumps({
                'kind': 'execution_receipt', 'receipt_id': receipt_id,
                'commit_sha': self.base, 'command': 'print(123)', 'exit_code': 0,
                'timing': {
                    'change_started_at': started, 'change_time_source': source,
                    'measured_finished_at': finished,
                    'change_to_verification_seconds': elapsed,
                    'command_duration_seconds': 0.01,
                },
            }), encoding='utf-8')
        report = timing_report(self.repo)
        by_source = report['by_change_time_source']
        self.assertEqual(by_source['explicit']['count'], 1)
        self.assertEqual(by_source['explicit']['change_to_verification_seconds']['median'], 10.0)
        self.assertEqual(by_source['commit']['count'], 1)
        self.assertGreater(by_source['commit']['change_to_verification_seconds']['median'], 100000000)
        markdown = timing_markdown(report)
        self.assertIn('| 显式改动时间 |', markdown)
        self.assertIn('| 提交时间 |', markdown)
        self.assertIn('exit 0', markdown)

    def test_report_sorts_recent_records_by_utc_instant(self):
        receipt_dir = self.repo / '.project-memory' / 'receipts'
        receipt_dir.mkdir(parents=True)
        fixtures = [
            ('EXE-a.json', 'EXE-a', '2026-11-28T01:59:50+00:00',
             '2026-11-28T02:00:00+00:00', 10),
            ('EXE-z.json', 'EXE-z', '2026-11-28T00:59:50+00:00',
             '2026-11-28T09:00:00+08:00', 10),
        ]
        for name, receipt_id, started, finished, seconds in fixtures:
            (receipt_dir / name).write_text(json.dumps({
                'kind': 'execution_receipt', 'receipt_id': receipt_id,
                'commit_sha': self.base, 'command': 'python -m pytest', 'exit_code': 0,
                'timing': {
                    'change_started_at': started,
                    'change_time_source': 'explicit', 'measured_finished_at': finished,
                    'change_to_verification_seconds': seconds,
                    'command_duration_seconds': 1,
                },
            }), encoding='utf-8')
        report = timing_report(self.repo)
        self.assertEqual([item['receipt_id'] for item in report['records']], ['EXE-a', 'EXE-z'])

    def test_report_rejects_inconsistent_timestamps(self):
        receipt_dir = self.repo / '.project-memory' / 'receipts'
        receipt_dir.mkdir(parents=True)
        (receipt_dir / 'EXE-bad.json').write_text(json.dumps({
            'kind': 'execution_receipt', 'receipt_id': 'EXE-bad', 'commit_sha': self.base,
            'command': 'bad', 'exit_code': 0,
            'timing': {
                'change_started_at': '2026-11-28T08:00:00+00:00',
                'change_time_source': 'commit',
                'measured_finished_at': '2026-11-28T08:00:10+00:00',
                'change_to_verification_seconds': 99,
                'command_duration_seconds': 1,
            },
        }), encoding='utf-8')
        report = timing_report(self.repo)
        self.assertEqual(report['counts']['invalid'], 1)
        self.assertIn('与起止时间不一致', report['invalid'][0]['problem'])

    def test_report_treats_overflowing_integer_duration_as_invalid(self):
        receipt_dir = self.repo / '.project-memory/receipts'
        receipt_dir.mkdir(parents=True)
        (receipt_dir / 'EXE-overflow.json').write_text(json.dumps({
            'kind': 'execution_receipt', 'receipt_id': 'EXE-overflow', 'commit_sha': self.base,
            'command': 'bad', 'exit_code': 0,
            'timing': {
                'change_started_at': '2026-11-28T08:00:00+00:00',
                'change_time_source': 'explicit',
                'measured_finished_at': '2026-11-28T08:00:10+00:00',
                'change_to_verification_seconds': 10 ** 400,
                'command_duration_seconds': 1,
            },
        }), encoding='utf-8')
        report = timing_report(self.repo)
        self.assertEqual(report['counts']['invalid'], 1)
        self.assertEqual(report['counts']['timed'], 0)

    def test_report_summary_handles_large_finite_durations(self):
        receipt_dir = self.repo / '.project-memory/receipts'
        receipt_dir.mkdir(parents=True)
        for index in range(3):
            (receipt_dir / f'EXE-large-{index}.json').write_text(json.dumps({
                'kind': 'execution_receipt', 'receipt_id': f'EXE-large-{index}',
                'commit_sha': self.base, 'command': 'large', 'exit_code': 0,
                'timing': {
                    'change_started_at': '2026-11-28T08:00:00+00:00',
                    'change_time_source': 'explicit',
                    'measured_finished_at': '2026-11-28T08:00:10+00:00',
                    'change_to_verification_seconds': 10,
                    'command_duration_seconds': sys.float_info.max,
                },
            }), encoding='utf-8')
        summary = timing_report(self.repo)['summary']['command_duration_seconds']
        self.assertEqual(summary['median'], sys.float_info.max)
        self.assertEqual(summary['mean'], sys.float_info.max)

    def test_cli_test_run_passes_explicit_change_start_to_receipt(self):
        changed = dt.datetime.now(dt.timezone.utc) - dt.timedelta(seconds=5)
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = cli.main([
                'test-run', '--repo', str(self.repo),
                '--command', f'"{sys.executable}" -c "print(1)"',
                '--agent', 'timing-test', '--allow-local-untrusted',
                '--changed-at', changed.isoformat(),
            ])
        self.assertEqual(code, 0)
        result = json.loads(stdout.getvalue())
        self.assertEqual(result['receipt']['timing']['change_time_source'], 'explicit')
        self.assertGreaterEqual(result['receipt']['timing']['change_to_verification_seconds'], 5)
        self.assertIn('local_untrusted', stderr.getvalue())

    def test_cli_parser_and_json_report(self):
        args = cli.parser().parse_args([
            'test-run', '--repo', str(self.repo), '--command', 'python -m pytest',
            '--allow-local-untrusted', '--changed-at', '2026-11-28T08:00:00Z',
        ])
        self.assertEqual(args.changed_at, '2026-11-28T08:00:00Z')
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = cli.main(['timing', 'report', '--repo', str(self.repo)])
        self.assertEqual(code, 0)
        report = json.loads(stdout.getvalue())
        self.assertEqual(report['kind'], 'verification_timing_report')
        self.assertEqual(report['counts']['timed'], 0)


if __name__ == '__main__':
    unittest.main()
