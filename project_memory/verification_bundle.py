"""Move a pending verification and its evidence to an independent checkout."""
from __future__ import annotations

import re
import tempfile
from contextlib import ExitStack
from pathlib import Path

from .authority import canonical_digest, verification_subject_digest
from .common import (PMError, _rename_with_retry, git_sha_optional, json_text, link_kind,
                     record_lock, validate_identifier, write_new)
from .coordination import (GIT_SHA, _criteria_definition, _criteria_definition_digest, _find_run_by_id,
                           _git, _goal_path, _independence, _load, _norm_text, _run_path,
                           _verification_path, _verification_worktree_current, create_goal)
from .execution import RECEIPT_ID, _snapshot_io_path, receipt_binding, repo_identity
from .receipt_bundle import _import_receipt, _physical_path, _read_receipt_bundle, _write_receipt_bundle
from .verification_review import load_review_record, verification_review
from .workflows import task_id_of

BUNDLE_FILE = 'verification-bundle.json'
GOAL_FIELDS = ('title', 'background', 'outcome', 'owner')
RUN_FIELDS = ('target_run', 'verifier_run')
PENDING_BLOCKERS = {'AUTHORITY_REVIEW_PENDING', 'EXECUTION_PROVENANCE_REQUIRED', 'PRIMARY_PROVENANCE_REQUIRED'}


def _invalid(message: str) -> PMError:
    return PMError(message, code='VERIFICATION_BUNDLE_INVALID')


def _objects(record: dict, *fields: str) -> tuple[dict, ...]:
    values = tuple(record.get(field) for field in fields)
    if any(not isinstance(value, dict) for value in values):
        raise _invalid('验证包缺少记录：' + '、'.join(fields))
    return values


def _id(record: dict, field: str) -> str:
    value = record.get(field)
    if not isinstance(value, str):
        raise _invalid(f'验证包缺少 ID：{field}')
    return validate_identifier(value, field)


def _paths(repo: Path, task: str, record: dict) -> dict[str, Path]:
    paths = {'goal': _goal_path(repo, _id(record, 'goal_id'))}
    paths.update({field: _run_path(repo, task, _id(record, field)) for field in RUN_FIELDS})
    paths['verification'] = _verification_path(repo, task, _id(record, 'verification_id'))
    return {field: _physical_path(repo, path.relative_to(repo).as_posix()) for field, path in paths.items()}


def _goal_criteria(goal: dict) -> list[dict]:
    criteria = goal.get('success_criteria')
    if (not isinstance(criteria, list) or not criteria or not all(
            isinstance(row, dict) and isinstance(row.get('id'), str)
            and isinstance(row.get('statement'), str) and type(row.get('required', True)) is bool
            for row in criteria)):
        raise _invalid('验证包的 Goal 成功标准无效')
    return _criteria_definition(criteria)


def _receipt_id(record: dict, ref_field: str) -> str:
    receipt_id = record.get('receipt_id')
    if not isinstance(receipt_id, str) or not RECEIPT_ID.fullmatch(receipt_id):
        raise _invalid('验证包需要完整的收据 ID')
    if record.get(ref_field) not in (receipt_id, f'.project-memory/receipts/{receipt_id}.json'):
        raise _invalid('移交草稿须使用收据 ID 或规范的仓库相对收据路径')
    return receipt_id


def _receipt_ids(tests: dict, rows: list[dict]) -> list[str]:
    return sorted({_receipt_id(tests, 'receipt'), *(_receipt_id(row, 'evidence_receipt') for row in rows)})


def _check_records(repo: Path, body: dict) -> tuple[dict[str, Path], dict, list[dict]]:
    draft, goal, target, verifier = _objects(body, 'verification', 'goal', *RUN_FIELDS)
    tests, = _objects(_objects(draft, 'checks')[0], 'tests')
    envelope, = _objects(draft, 'authority')
    task = task_id_of({'id': draft.get('task')})
    paths = _paths(repo, task, draft)
    head = body.get('commit_sha')
    if (body.get('task') != task or body.get('verification_id') != draft.get('verification_id')
            or body.get('goal_id') != draft.get('goal_id') or goal.get('id') != draft.get('goal_id')
            or body.get('subject_sha256') != verification_subject_digest(draft)
            or draft.get('schema_version') != '1.2' or draft.get('kind') != 'verification_record'
            or draft.get('status') != 'MANUAL_REVIEW_REQUIRED' or draft.get('verified') is not False
            or draft.get('verdict') != 'pass' or draft.get('stale') is not False
            or draft.get('mapping_status') not in ('review_required', 'complete')
            or envelope.get('status') != 'untrusted' or envelope.get('signature_b64') is not None
            or not isinstance(head, str) or not GIT_SHA.fullmatch(head)
            or draft.get('target_head_sha') != head or draft.get('current_head_sha') != head):
        raise _invalid('验证包需要与仓库提交绑定的待人工复核草稿')
    if (body.get('repo_id') != repo_identity(repo)['id'] or git_sha_optional(repo) != head
            or not isinstance(tests.get('tracked_changes_at_verification'), str)
            or not re.fullmatch(r'[a-f0-9]{64}', str(tests.get('tracked_diff_sha256') or ''))
            or not _verification_worktree_current(repo, tests, draft.get('goal_id'))):
        raise PMError('仓库身份、当前 HEAD 或受跟踪工作区与待复核草稿不一致。请检出草稿对应的提交。',
                      code='VERIFICATION_BUNDLE_STALE')

    for field, run in zip(RUN_FIELDS, (target, verifier)):
        _objects(run, 'git', 'model')
        if (run.get('kind') != 'agent_run' or run.get('run_id') != draft[field]
                or run.get('goal_id') != goal['id'] or task_id_of({'id': run.get('task')}) != task
                or canonical_digest(run) != draft.get(f'{field}_sha256')):
            raise _invalid('执行记录与草稿中的执行 ID、任务、目标或摘要不一致')
    if (target['git'].get('head_sha') != head or target['run_id'] == verifier['run_id']
            or target.get('status') not in ('submitted', 'verified', 'failed')):
        raise _invalid('被验证的执行未提交，或提交与草稿不一致')
    _independence(target, verifier)

    criteria = _goal_criteria(goal)
    if (any(not isinstance(goal.get(field), str) for field in GOAL_FIELDS)
            or len({item['id'] for item in criteria}) != len(criteria)
            or _criteria_definition_digest(criteria) != draft.get('goal_criteria_sha256')):
        raise _invalid('Goal 成功标准与草稿摘要不一致')
    rows = draft.get('criterion_evidence')
    required = {item['id']: item['statement'] for item in criteria if item['required']}
    if (not required or not isinstance(rows, list) or len(rows) != len(required) or not all(
            isinstance(row, dict) and isinstance(row.get('criterion_id'), str) for row in rows)
            or {row['criterion_id'] for row in rows} != required.keys()):
        raise _invalid('草稿需要为每项必达标准提供一条证据')
    for row in rows:
        if (not isinstance(row.get('coverage_claim'), str) or not row['coverage_claim'].strip()
                or _norm_text(row.get('criterion_description')) != _norm_text(required[row['criterion_id']])
                or row.get('goal_id') != goal['id'] or str(row.get('task_id')) != task
                or row.get('execution_status') != 'passed' or row.get('verification_result') != 'pass'
                or row.get('receipt_integrity_valid') is not True or row.get('coverage_review_status') == 'rejected'
                or type(row.get('evidence_exit_code')) is not int or row['evidence_exit_code'] != 0):
            raise _invalid(f'成功标准 {row["criterion_id"]} 缺少完整、通过的覆盖证据')
    if body.get('receipt_ids') != _receipt_ids(tests, rows):
        raise _invalid('验证包收据列表与草稿引用不一致')
    return paths, tests, rows


def _check_receipts(bundle: Path, repo: Path, body: dict, tests: dict, rows: list[dict]) -> dict:
    receipts = {}
    for receipt_id in body['receipt_ids']:
        folder = _physical_path(bundle, f'receipts/{receipt_id}')
        checked = _read_receipt_bundle(repo, folder)
        receipt = checked[0]
        if (receipt.get('receipt_id') != receipt_id or receipt.get('commit_sha') != body['commit_sha']
                or type(receipt.get('exit_code')) is not int or receipt['exit_code'] != 0):
            raise _invalid(f'收据 {receipt_id} 的身份、提交或执行结果与草稿不一致')
        receipts[receipt_id] = checked
    primary = receipts[tests['receipt_id']][0]
    bindings = {'receipt_sha256': 'content_sha256', 'snapshot_id': 'snapshot_id',
                'snapshot_sha256': 'snapshot_sha256', 'command': 'command', 'log': 'log_path',
                'log_content_sha256': 'log_sha256', 'exit_code': 'exit_code'}
    if tests.get('receipt_integrity_valid') is not True or any(
            tests.get(field) != primary.get(key) for field, key in bindings.items()):
        raise _invalid('主收据、日志或快照与草稿的绑定不一致')
    for row in rows:
        receipt = receipts[row['receipt_id']][0]
        if receipt_binding(row, {'valid': True, 'receipt': receipt}, body['commit_sha']) != 'matched':
            raise _invalid(f'成功标准 {row["criterion_id"]} 的收据与草稿绑定不一致')
    return receipts


def _check_destinations(repo: Path, paths: dict[str, Path], body: dict) -> dict:
    new = {}
    for field, path in paths.items():
        if field in RUN_FIELDS:
            existing = _find_run_by_id(repo, body['verification'][field])
            if existing is not None and existing != path:
                raise PMError(f'接收方已有其他任务使用该执行 ID：{body["verification"][field]}',
                              code='VERIFICATION_BUNDLE_CONFLICT')
        if path.exists():
            local = _load(path)
            if field == 'goal':
                matches = (local.get('id') == body['goal_id'] and local.get('kind') == 'goal'
                           and _goal_criteria(local) == _goal_criteria(body[field]))
            else:
                matches = canonical_digest(local) == canonical_digest(body[field])
            if not matches:
                raise PMError(f'接收方已有不同记录：{path.relative_to(repo).as_posix()}',
                              code='VERIFICATION_BUNDLE_CONFLICT')
        elif field == 'goal':
            goal = body['goal']
            new[field] = create_goal(repo, goal['id'], *(goal[key] for key in GOAL_FIELDS),
                                     _goal_criteria(goal), constraints=goal.get('constraints'), dry_run=True)['goal']
        else:
            new[field] = body[field]
    return new


def verification_export(repo: Path, task: str, verification_id: str, output: Path) -> dict:
    repo, output = repo.resolve(), output.absolute()
    destination = _snapshot_io_path(output)
    if destination.exists() or link_kind(destination):
        raise PMError(f'验证包目录已存在，拒绝覆盖：{output}')
    task, _, draft = load_review_record(repo, task, verification_id)
    review = verification_review(repo, task, verification_id)
    blockers = [item for item in review['blockers'] if item['code'] not in PENDING_BLOCKERS]
    if blockers:
        raise PMError('待复核草稿暂不能移交', code='VERIFICATION_REVIEW_NOT_READY', details={'blockers': blockers})
    paths = _paths(repo, task, draft)
    goal = _load(paths['goal'])
    projected_goal = {field: goal.get(field) for field in (*GOAL_FIELDS, 'id', 'constraints')}
    projected_goal['success_criteria'] = _goal_criteria(goal)
    tests, = _objects(_objects(draft, 'checks')[0], 'tests')
    rows = draft.get('criterion_evidence')
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise _invalid('草稿缺少成功标准证据')
    body = {'kind': 'verification_review_bundle', 'schema_version': '1.0',
            'repo_id': repo_identity(repo)['id'], 'commit_sha': draft.get('target_head_sha'),
            'task': task, 'goal_id': draft.get('goal_id'), 'verification_id': verification_id,
            'subject_sha256': review['subject_sha256'], 'receipt_ids': _receipt_ids(tests, rows),
            'goal': projected_goal, 'verification': draft,
            **{field: _load(paths[field]) for field in RUN_FIELDS}}
    _, tests, rows = _check_records(repo, body)
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.pm-review-', dir=destination.parent) as temporary:
        staging = Path(temporary) / 'bundle'
        for receipt_id in body['receipt_ids']:
            _write_receipt_bundle(repo, receipt_id, staging / 'receipts' / receipt_id)
        _check_receipts(staging, repo, body, tests, rows)
        write_new(staging / BUNDLE_FILE, json_text({**body, 'manifest_sha256': canonical_digest(body)}))
        if destination.exists() or link_kind(destination):
            raise PMError(f'验证包目录已存在，拒绝覆盖：{output}')
        try:
            _rename_with_retry(staging, destination)
        except OSError as exc:
            raise PMError(f'无法发布验证包：{exc}') from exc
    return _result(body, 'verification_export_result', path=str(output))


def _result(body: dict, kind: str, **details) -> dict:
    fields = ('verification_id', 'task', 'goal_id', 'commit_sha', 'subject_sha256', 'receipt_ids')
    return {'kind': kind, 'schema_version': '1.0', **{field: body[field] for field in fields}, **details}


def verification_import(repo: Path, bundle: Path) -> dict:
    repo, bundle = repo.resolve(), _snapshot_io_path(bundle.resolve())
    body = _load(_physical_path(bundle, BUNDLE_FILE))
    digest = body.pop('manifest_sha256', None)
    if (body.get('kind') != 'verification_review_bundle' or body.get('schema_version') != '1.0'
            or digest != canonical_digest(body)):
        raise _invalid('验证包清单版本或内容摘要不一致')
    paths, tests, rows = _check_records(repo, body)
    record_path = paths['verification'].relative_to(repo).as_posix()
    code, _ = _git(repo, 'ls-files', '--error-unmatch', '--', record_path)
    if code != 1:
        raise _invalid('待复核草稿必须位于未被 Git 跟踪的验证记录路径')
    receipts = _check_receipts(bundle, repo, body, tests, rows)
    with ExitStack() as stack:
        for path in sorted(paths.values()):
            stack.enter_context(record_lock(path, label='验证包导入'))
        new = _check_destinations(repo, paths, body)
        if git_sha_optional(repo) != body['commit_sha'] or not _verification_worktree_current(repo, tests, body['goal_id']):
            raise PMError('检出状态在导入期间发生变化，请重试', code='VERIFICATION_BUNDLE_STALE')
        for checked in receipts.values():
            _import_receipt(repo, checked)
        created = []
        # The draft becomes visible only after its Goal, runs and evidence are present.
        for field, record in new.items():
            path = paths[field]
            if not write_new(path, json_text(record)):
                raise PMError(f'导入期间出现同名记录：{path.relative_to(repo).as_posix()}',
                              code='VERIFICATION_BUNDLE_CONFLICT')
            created.append(path.relative_to(repo).as_posix())
    return _result(body, 'verification_import_result', path=record_path, created=created,
                   status='MANUAL_REVIEW_REQUIRED', verified=False)
