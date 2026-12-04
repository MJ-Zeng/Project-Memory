"""Exercise the reviewer handoff through the native CLI parser and proof checks."""
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

import pytest

from project_memory.authority import verification_subject_digest
from project_memory.common import git_sha
from project_memory.coordination import create_goal, evaluate_goal, finish_run, start_run, verify_run
from project_memory.execution import run_command

ROOT = Path(__file__).resolve().parents[1]


def git(repo: Path, *args):
    result = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True, encoding='utf-8')
    assert result.returncode == 0, result.stderr


@pytest.fixture
def repo():
    with tempfile.TemporaryDirectory() as directory:
        yield Path(directory)


@pytest.fixture
def pending(repo):
    git(repo, 'init', '-q')
    git(repo, 'config', 'user.email', 'test@example.invalid')
    git(repo, 'config', 'user.name', 'Test')
    paging = repo / 'paging.py'
    paging.write_text('def page_size():\n    return 20\n', encoding='utf-8')
    git(repo, 'add', 'paging.py')
    git(repo, 'commit', '-qm', 'baseline')
    head = git_sha(repo)
    create_goal(repo, 'G-PAGING', '分页', '', '分页约定', 'platform', ['缺省页大小为 20'])
    start_run(repo, 'G-PAGING', 'page-size', 'page-dev', 'dev', 'provider', 'model')
    finish_run(repo, 'page-size', 'page-dev', ['done'], [])
    start_run(repo, 'G-PAGING', 'page-size', 'page-review', 'reviewer', 'provider', 'model', role='verifier')
    receipt = run_command(repo, [sys.executable, '-c',
                                   'from paging import page_size; assert page_size() == 20; print(20)'],
                          head, executed_by='reviewer', mode='local')
    result = verify_run(repo, 'page-dev', 'page-review', '分页测试', 'pass', 'locally_observed',
                        test_receipt=receipt['path'], coverage_claims=[['C1', '断言缺省返回 20']])
    return result


def cli(repo, verification_id, *args):
    return verification_cli(repo, 'review', '--task', 'page-size', '--id', verification_id, *args)


def verification_cli(repo, *args):
    env = {**os.environ, 'PYTHONPATH': str(ROOT), 'PYTHONUTF8': '1'}
    return subprocess.run([sys.executable, '-m', 'project_memory', '--json-errors',
                           'verification', *args, '--repo', str(repo)],
                          cwd=repo, env=env, capture_output=True, text=True, encoding='utf-8')


def test_review_shows_current_draft_and_untrusted_execution_without_writing(repo, pending):
    record = pending['verification']
    memory = repo / '.project-memory'
    before = {file: file.read_bytes() for file in memory.rglob('*') if file.is_file()}
    raw = cli(repo, record['verification_id'], '--format', 'json')
    assert raw.returncode == 0, raw.stderr
    review = json.loads(raw.stdout)
    assert review['current']
    assert review['record_status'] == 'MANUAL_REVIEW_REQUIRED'
    assert review['subject_sha256'] == verification_subject_digest(record)
    assert review['current_head_sha'] == review['target_head_sha'] == git_sha(repo)
    assert review['receipt']['valid']
    assert review['receipt']['provenance']['kind'] == 'local_untrusted'
    assert review['criteria'][0]['statement'] == '缺省页大小为 20'
    assert review['criteria'][0]['coverage_claim'] == '断言缺省返回 20'
    assert review['criteria'][0]['receipt_matches']
    assert not review['criteria'][0]['execution_provenance']['authenticated']
    assert {item['code'] for item in review['blockers']} == {'EXECUTION_PROVENANCE_REQUIRED', 'AUTHORITY_REVIEW_PENDING'}
    md = cli(repo, record['verification_id'])
    assert md.returncode == 0, md.stderr
    assert '## 成功标准' in md.stdout and '断言缺省返回 20' in md.stdout
    assert {file: file.read_bytes() for file in memory.rglob('*') if file.is_file()} == before


def test_review_identifies_stale_criteria_at_same_head(repo, pending):
    record = pending['verification']
    goal_path = repo / '.project-memory/goals/G-PAGING.json'
    goal = json.loads(goal_path.read_text(encoding='utf-8'))
    goal['success_criteria'][0]['statement'] = '缺省页大小为 30'
    goal_path.write_text(json.dumps(goal), encoding='utf-8')
    raw = cli(repo, record['verification_id'], '--format', 'json')
    assert raw.returncode == 0, raw.stderr
    review = json.loads(raw.stdout)
    assert review['current_head_sha'] == review['target_head_sha']
    assert not review['current']
    assert 'VERIFICATION_INPUTS_STALE' in {item['code'] for item in review['blockers']}


def test_review_legacy_record_and_rejects_path_as_id(repo):
    directory = repo / '.project-memory/verifications/page-size'
    directory.mkdir(parents=True)
    (directory / 'VER-OLD.json').write_text(json.dumps({'verification_id': 'VER-OLD'}), encoding='utf-8')
    raw = cli(repo, 'VER-OLD', '--format', 'json')
    assert raw.returncode == 0, raw.stderr
    review = json.loads(raw.stdout)
    assert not review['current']
    assert 'TASK_BINDING_MISSING' in {item['code'] for item in review['blockers']}
    assert cli(repo, '../../foreign').returncode == 1


GOAL_PATH = '.project-memory/goals/G-PAGING.json'


def fresh_checkout(source, receiver):
    git(source, 'clone', '-q', '--local', '--no-hardlinks', str(source), str(receiver))
    git(receiver, 'remote', 'remove', 'origin')
    assert not (receiver / '.project-memory').exists()


def export_review(repo, result, bundle):
    record = result['verification']
    process = verification_cli(repo, 'export', '--task', record['task'], '--id', record['verification_id'],
                               '--output', str(bundle))
    assert process.returncode == 0, process.stderr
    return json.loads(process.stdout)


def test_transfer_new_reviewer_and_preserve_existing_goal(repo, pending, tmp_path):
    bundle = tmp_path / 'bundle'
    exported = export_review(repo, pending, bundle)
    verification_id = exported['verification_id']
    receiver = tmp_path / 'receiver'
    fresh_checkout(repo, receiver)

    result = verification_cli(receiver, 'import', '--bundle', str(bundle))
    assert result.returncode == 0, result.stderr
    imported = json.loads(result.stdout)
    assert imported['subject_sha256'] == exported['subject_sha256']
    assert len(imported['created']) == 4 and not imported['verified']
    local_goal = receiver / GOAL_PATH
    goal = json.loads(local_goal.read_text(encoding='utf-8'))
    assert goal['status'] == 'proposed' and goal['approved_by'] is None
    assert goal['success_criteria'][0]['evidence'] == []
    assert not (receiver / '.project-memory/snapshots').exists()

    result = cli(receiver, verification_id, '--format', 'json')
    assert result.returncode == 0, result.stderr
    review = json.loads(result.stdout)
    assert review['current'] and review['receipt']['valid']
    assert review['criteria'][0]['receipt_matches'] and not review['signed_verified']
    assert not evaluate_goal(receiver, 'G-PAGING')['satisfied']

    goal['title'] = '复核者的标题'
    updated = json.dumps(goal, ensure_ascii=False).encode()
    local_goal.write_bytes(updated)
    repeated = verification_cli(receiver, 'import', '--bundle', str(bundle))
    assert repeated.returncode == 0, repeated.stderr
    assert json.loads(repeated.stdout)['created'] == []
    assert local_goal.read_bytes() == updated


def test_transfer_refuses_dirty_checkout_and_conflicting_criteria(repo, pending, tmp_path):
    bundle = tmp_path / 'bundle'
    export_review(repo, pending, bundle)
    receiver = tmp_path / 'receiver'
    fresh_checkout(repo, receiver)
    checkout_file = receiver / 'paging.py'
    original = checkout_file.read_bytes()
    checkout_file.write_text('print("changed")\n', encoding='utf-8')
    result = verification_cli(receiver, 'import', '--bundle', str(bundle))
    assert result.returncode == 1 and 'VERIFICATION_BUNDLE_STALE' in result.stderr
    assert not (receiver / '.project-memory').exists()
    checkout_file.write_bytes(original)
    create_goal(receiver, 'G-PAGING', '分页', '', '分页约定', 'platform', ['缺省页大小为 30'])
    local_goal = receiver / GOAL_PATH
    original = local_goal.read_bytes()
    result = verification_cli(receiver, 'import', '--bundle', str(bundle))
    assert result.returncode == 1 and 'VERIFICATION_BUNDLE_CONFLICT' in result.stderr
    assert local_goal.read_bytes() == original
    assert not (receiver / '.project-memory/receipts').exists()
    assert not (receiver / pending['path']).exists()


def test_transfer_checks_each_receipt_before_publishing(repo, pending, tmp_path):
    previous = pending['verification']
    primary = previous['checks']['tests']
    second = run_command(repo, [sys.executable, '-c', 'from paging import page_size; assert page_size() > 0'],
                         git_sha(repo), executed_by='reviewer', mode='local')
    goal_path = repo / GOAL_PATH
    goal = json.loads(goal_path.read_text(encoding='utf-8'))
    goal['success_criteria'].append({'id': 'C2', 'statement': '页大小为正数', 'required': True, 'evidence': []})
    goal_path.write_text(json.dumps(goal), encoding='utf-8')
    first_row = previous['criterion_evidence'][0]
    proof = second['receipt']
    other_row = {**first_row, 'evidence_id': 'EV-SECOND', 'criterion_id': 'C2', 'criterion_description': '页大小为正数',
                 'coverage_claim': '返回值大于零', 'evidence_receipt': proof['receipt_id'],
                 'evidence_command': proof['command'], 'evidence_log': proof['log_path'],
                 'receipt_id': proof['receipt_id'], 'receipt_sha256': proof['content_sha256']}
    draft = verify_run(repo, 'page-dev', 'page-review', '两项分页测试', 'pass', 'locally_observed',
                       test_receipt=primary['receipt'], criterion_evidence={'criteria': [first_row, other_row]})
    bundle = tmp_path / 'bundle'
    exported = export_review(repo, draft, bundle)
    assert exported['receipt_ids'] == sorted([primary['receipt_id'], proof['receipt_id']])
    receiver = tmp_path / 'receiver'
    fresh_checkout(repo, receiver)
    last_id = exported['receipt_ids'][-1]
    bundled_log = bundle / 'receipts' / last_id / '.project-memory/logs' / (last_id + '.log')
    contents = bundled_log.read_bytes()
    bundled_log.write_bytes(contents + b'corrupt')
    failed = verification_cli(receiver, 'import', '--bundle', str(bundle))
    assert failed.returncode == 1, failed.stderr
    assert not (receiver / '.project-memory').exists()
    bundled_log.write_bytes(contents)

    imported = verification_cli(receiver, 'import', '--bundle', str(bundle))
    assert imported.returncode == 0, imported.stderr
    readback = cli(receiver, exported['verification_id'], '--format', 'json')
    assert readback.returncode == 0, readback.stderr
    review = json.loads(readback.stdout)
    assert review['current'] and all(row['receipt_matches'] for row in review['criteria'])
    assert [row['receipt_id'] for row in review['criteria']] == [primary['receipt_id'], proof['receipt_id']]
