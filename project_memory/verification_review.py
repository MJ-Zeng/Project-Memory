"""Read-only handoff for reviewing verification records and execution evidence."""
from __future__ import annotations

from html import escape
from pathlib import Path

from .authority import verification_authority, verification_subject_digest
from .common import PMError, ensure_inside_repo, git_sha_optional, relpath, validate_identifier
from .coordination import (GIT_SHA, _goal_path, _independence, _is_ancestor, _load, _norm_text,
                           _open_high_defects, _run_path, _verification_current, _verification_path)
from .execution import find_receipt, receipt_binding, verify_execution_provenance, verify_receipt
from .workflows import task_id_of


def _text(value) -> str:
    return value if isinstance(value, str) else ''


def _objects(value) -> list[dict]:
    return [item for item in value if isinstance(item, dict)] if isinstance(value, list) else []


def _checked_receipt(repo: Path, ref: str, target_head: str, cache: dict) -> dict:
    if not ref or not GIT_SHA.fullmatch(target_head):
        return {}
    try:
        path = relpath(repo, find_receipt(repo, ref))
    except PMError as exc:
        return {'valid': False, 'problems': [str(exc)]}
    if path not in cache:
        cache[path] = verify_receipt(repo, path, expected={'commit_sha': target_head})
    return cache[path]


def _defect_covered_by_verification(repo: Path, defect: dict, record: dict, target_head: str) -> bool:
    if record.get('verdict') != 'pass' or not GIT_SHA.fullmatch(target_head):
        return False
    resolved_ids = record.get('resolves_defects')
    if not isinstance(resolved_ids, list) or defect.get('defect_id') not in resolved_ids:
        return False
    if defect.get('task') != record.get('task') or defect.get('status') != 'fixed':
        return False
    fixed_sha = defect.get('fixed_in_sha')
    if not isinstance(fixed_sha, str) or not GIT_SHA.fullmatch(fixed_sha):
        return False
    return _is_ancestor(repo, fixed_sha, target_head) is True


def load_review_record(repo: Path, task: str, verification_id: str) -> tuple[str, Path, dict]:
    task_id = task_id_of({'id': task})
    validate_identifier(verification_id, 'verification id')
    path = ensure_inside_repo(repo, _verification_path(repo, task_id, verification_id), '验证记录')
    record = _load(path)
    if record.get('kind') not in (None, 'verification_record') or record.get('verification_id') != verification_id:
        raise PMError('文件不是指定 ID 的验证记录', code='VERIFICATION_RECORD_MISMATCH')
    if record.get('task') is not None and task_id_of({'id': record.get('task')}) != task_id:
        raise PMError('验证记录属于其他任务', code='VERIFICATION_RECORD_MISMATCH')
    return task_id, path, record


def verification_review(repo: Path, task: str, verification_id: str, *,
                        source_files: dict[str, bytes] | None = None) -> dict:
    task_id, path, record = load_review_record(repo, task, verification_id)

    blockers: list[dict] = []

    def block(code: str, message: str, **details):
        blockers.append({'code': code, 'message': message, **details})

    if record.get('task') is None:
        block('TASK_BINDING_MISSING', '旧验证记录缺少任务绑定')
    goal_id = _text(record.get('goal_id'))
    target_head = _text(record.get('target_head_sha'))
    current_head = git_sha_optional(repo)
    checks = record.get('checks')
    tests = checks.get('tests') if isinstance(checks, dict) else None
    tests = tests if isinstance(tests, dict) else {}
    sha_matches = bool(GIT_SHA.fullmatch(target_head) and target_head == current_head)
    if not sha_matches:
        block('TARGET_COMMIT_NOT_CURRENT', '当前 HEAD 与记录绑定的完整提交不一致')
    goal = {}
    current = False
    try:
        validate_identifier(goal_id, 'goal id')
        goal = _load(ensure_inside_repo(repo, _goal_path(repo, goal_id), '目标记录'))
        runs = tuple(ensure_inside_repo(repo, _run_path(repo, task_id, validate_identifier(
            _text(record.get(field)), field)), '执行记录') for field in ('target_run', 'verifier_run'))
        target, verifier = (_load(run_path) for run_path in runs)
        for field, run in zip(('target_run', 'verifier_run'), (target, verifier)):
            if (run.get('run_id') != record.get(field) or run.get('goal_id') != goal_id
                    or task_id_of({'id': run.get('task')}) != task_id or not isinstance(run.get('git'), dict)):
                raise PMError('执行记录与验证绑定的任务、目标或执行 ID 不一致')
        _independence(target, verifier)
        if any(tests.get(field) is not None and not isinstance(tests[field], str)
               for field in ('log', 'receipt')):
            raise PMError('验证日志和收据引用必须是字符串')
        log = _text(tests.get('log'))
        if log:
            ensure_inside_repo(repo, repo / log, '验证日志')
        if tests and sha_matches:
            current = _verification_current(repo, record, run_paths=runs)
    except PMError as exc:
        block('VERIFICATION_INPUT_UNAVAILABLE', str(exc))
    if sha_matches and not current:
        block('VERIFICATION_INPUTS_STALE', '执行、判据、工作树、日志或收据与记录不再一致')
    if not all(_text(record.get(field)) for field in ('target_run_sha256', 'verifier_run_sha256',
                                                     'goal_criteria_sha256')):
        block('VERIFICATION_DIGESTS_MISSING', '记录缺少执行或判据定义摘要，需重新生成验证记录')
    if record.get('verdict') != 'pass':
        block('VERIFICATION_NOT_PASS', '验证记录的结论为失败或尚无通过结论')

    signature = verification_authority(repo, record)
    signed_verified = (signature['trusted'] and record.get('verified') is True
                       and record.get('status') == 'VERIFIED')
    if not signed_verified:
        block('AUTHORITY_REVIEW_PENDING', '仍需授权复核者确认各标准的覆盖并签署验证记录')
    elif record.get('mapping_status') != 'complete':
        block('SIGNED_MAPPING_INCOMPLETE', '签名记录的成功标准映射尚未完整')

    receipt_cache: dict = {}
    receipt_info = _checked_receipt(repo, _text(tests.get('receipt')), target_head, receipt_cache)
    receipt_valid = bool(receipt_info.get('valid'))
    receipt = receipt_info.get('receipt') if receipt_valid else {}
    if not receipt_valid:
        block('EXECUTION_RECEIPT_UNAVAILABLE', '验证记录缺少可核对的主收据，现有证据验收需要主收据')

    required = [item for item in _objects(goal.get('success_criteria')) if item.get('required', True)]
    mapped = _objects(record.get('criterion_evidence'))
    rows = []
    for criterion in required:
        cid = _text(criterion.get('id'))
        matches = [item for item in mapped if item.get('criterion_id') == cid]
        row = matches[0] if len(matches) == 1 else {}
        coverage_receipt = _checked_receipt(repo, _text(row.get('evidence_receipt')), target_head, receipt_cache)
        binding = receipt_binding(row, coverage_receipt, target_head)
        same_receipt = binding == 'matched'
        if same_receipt:
            provenance = verify_execution_provenance(repo, coverage_receipt['receipt'], target_head,
                                                     goal_id=goal_id, criterion_id=cid, source_files=source_files)
        else:
            reasons = {'missing': '此标准缺少收据或完整绑定字段',
                       'mismatch': '此标准的绑定字段与所引用收据不一致',
                       'invalid_receipt': '此标准引用的收据无法通过完整性或提交校验'}
            provenance = {'authenticated': False, 'kind': None, 'reason': reasons[binding]}
        if not row or not _text(row.get('coverage_claim')).strip():
            block('COVERAGE_CLAIM_MISSING', '该标准需要唯一记录及明确的覆盖说明', criterion_id=cid)
        elif (_norm_text(row.get('criterion_description')) != _norm_text(criterion.get('statement'))
              or row.get('goal_id') != goal_id or str(row.get('task_id')) != task_id
              or row.get('execution_status') != 'passed' or row.get('verification_result') != 'pass'):
            block('CRITERION_NOT_READY', '证据映射的标准描述或结果需复核', criterion_id=cid)
        if signed_verified and row.get('evidence_matched') is not True:
            block('SIGNED_COVERAGE_MISSING', '签名记录未确认此标准的覆盖', criterion_id=cid)
        if not provenance['authenticated']:
            block('EXECUTION_PROVENANCE_REQUIRED', provenance['reason'], criterion_id=cid)
        if receipt_valid and coverage_receipt.get('path') != receipt_info['path']:
            primary_source = verify_execution_provenance(repo, receipt, target_head,
                                                        goal_id=goal_id, criterion_id=cid, source_files=source_files)
            if not primary_source['authenticated']:
                block('PRIMARY_PROVENANCE_REQUIRED', '现有证据验收还要求主收据覆盖此标准的执行来源',
                      criterion_id=cid)
        rows.append({'criterion_id': cid, 'statement': _text(criterion.get('statement')),
                     'coverage_claim': _text(row.get('coverage_claim')),
                     'coverage_review_status': _text(row.get('coverage_review_status')),
                     'evidence_receipt': _text(row.get('evidence_receipt')),
                     'receipt_path': coverage_receipt.get('path'),
                     'receipt_problems': coverage_receipt.get('problems', []),
                     'receipt_id': _text(row.get('receipt_id')), 'receipt_matches': same_receipt,
                     'receipt_binding': binding, 'evidence_command': _text(row.get('evidence_command')),
                     'evidence_log': _text(row.get('evidence_log')), 'evidence_exit_code': row.get('evidence_exit_code'),
                     'execution_provenance': provenance})
    if not required:
        block('REQUIRED_CRITERIA_UNAVAILABLE', '未找到可复核的必达成功标准')
    if goal and (defects := [item for item in _open_high_defects(repo, goal_id)
                             if not _defect_covered_by_verification(repo, item, record, target_head)]):
        block('OPEN_HIGH_DEFECTS', '目标仍有待关闭的高等级缺陷',
              defect_ids=[item.get('defect_id') for item in defects])

    if signature['status'] == 'unconfigured' and current and receipt_valid:
        next_action = '先运行 project-memory verification preflight --role reviewer，检查公钥和签名往返。'
    elif any(item['code'] != 'AUTHORITY_REVIEW_PENDING' for item in blockers):
        next_action = '按阻塞项补齐或重新生成证据，然后重新查看人工复核材料。'
    elif signed_verified:
        next_action = '核对目标判据是否已引用该验证记录，再查看目标评估。'
    else:
        next_action = '由授权复核者逐项核对。使用 verification request 为确认的标准导出待签文件，再用 verification attach 导入签名。'
    return {
        'schema_version': '1.0', 'kind': 'verification_review',
        'verification_id': verification_id, 'task': task_id, 'goal_id': goal_id,
        'record_path': relpath(repo, path), 'subject_sha256': verification_subject_digest(record),
        'record_status': _text(record.get('status')), 'record_verdict': _text(record.get('verdict')),
        'resolves_defects': [item for item in (record.get('resolves_defects') or []) if isinstance(item, str)],
        'target_run': _text(record.get('target_run')), 'verifier_run': _text(record.get('verifier_run')),
        'target_head_sha': target_head, 'current_head_sha': current_head, 'current': current,
        'signature': signature, 'signed_verified': signed_verified,
        'receipt': {'path': receipt_info.get('path'), 'valid': receipt_valid,
                    'receipt_id': receipt.get('receipt_id'), 'sha256': receipt.get('content_sha256'),
                    'command': receipt.get('command'), 'exit_code': receipt.get('exit_code'),
                    'log_path': receipt.get('log_path'), 'provenance': receipt_info.get('provenance'),
                    'problems': receipt_info.get('problems', [])},
        'criteria': rows, 'blockers': blockers, 'next_action': next_action,
    }


def review_markdown(review: dict) -> str:
    def cell(value) -> str:
        return escape(str(value if value not in (None, '') else '—')).replace('|', '&#124;').replace('[', '&#91;').replace('\n', ' ')

    receipt = review['receipt']
    lines = [f'# 验证复核 `{cell(review["verification_id"])}`', '',
             f'- 目标 {cell(review["goal_id"])} · 任务 {cell(review["task"])}',
             f'- 记录状态 `{cell(review["record_status"])}` · 受保护签名 `{cell(review["signature"]["status"])}`',
             f'- 主题 SHA-256 `{review["subject_sha256"]}`',
             f'- 验证提交 `{cell(review["target_head_sha"])}` · 当前 HEAD `{cell(review["current_head_sha"])}`',
             f'- 收据 `{cell(receipt["path"])}` · 日志 `{cell(receipt["log_path"])}`',
             '', '## 成功标准', '']
    for row in review['criteria']:
        lines.extend((f'- **{cell(row["criterion_id"])}** {cell(row["statement"])}',
                      f'  - 覆盖说明 · {cell(row["coverage_claim"])}',
                      f'  - 收据 `{cell(row["receipt_path"] or row["evidence_receipt"])}` · 日志 `{cell(row["evidence_log"])}`',
                      f'  - 执行来源 · {cell(row["execution_provenance"]["reason"])}'))
    if review['blockers']:
        lines.extend(('', '## 阻塞项', ''))
        lines.extend(f'- {cell(item["message"])}' for item in review['blockers'])
    lines.extend(('', '## 下一步', '', review['next_action']))
    return '\n'.join(lines) + '\n'
