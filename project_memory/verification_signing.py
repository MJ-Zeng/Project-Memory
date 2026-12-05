"""Prepare a coverage review for an external signer and import its signature."""
from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path

from . import authority
from .common import PMError, atomic_replace, json_text, record_lock, safe_json, write_new
from .coordination import _git, resolve_verified_defects
from .verification_review import load_review_record, verification_review


def _coverage_report(repo: Path, task: str, verification_id: str, record: dict, *, signed: bool = False,
                     source_files: dict[str, bytes] | None = None) -> dict:
    review = verification_review(repo, task, verification_id, source_files=source_files)
    if review['subject_sha256'] != authority.verification_subject_digest(record):
        raise PMError('复核记录读取期间发生变化，请重试')
    pending = () if signed else ('AUTHORITY_REVIEW_PENDING',)
    blockers = [item for item in review['blockers'] if item['code'] not in pending]
    if blockers:
        codes = list(dict.fromkeys(item['code'] for item in blockers))
        raise PMError('覆盖复核材料未就绪：' + '、'.join(codes), code='VERIFICATION_REVIEW_NOT_READY',
                      details={'blockers': blockers})
    if not review['current'] or type(review['receipt']['exit_code']) is not int or review['receipt']['exit_code'] != 0:
        raise PMError('覆盖复核需要当前提交上退出码为 0 的主收据')
    return review


def _signing_record(repo: Path, task: str, verification_id: str, draft: dict, confirmed: list[str], *,
                    source_files: dict[str, bytes] | None = None) -> dict:
    if (draft.get('schema_version') != '1.2' or draft.get('kind') != 'verification_record'
            or draft.get('status') != 'MANUAL_REVIEW_REQUIRED' or draft.get('verified') is not False
            or draft.get('mapping_status') not in ('review_required', 'complete')):
        raise PMError('需要完整、待人工复核的当前版本验证记录')
    review = _coverage_report(repo, task, verification_id, draft, source_files=source_files)
    tests = draft['checks']['tests']
    receipt = review['receipt']
    if (tests.get('receipt_integrity_valid') is not True or tests.get('receipt_id') != receipt['receipt_id']
            or tests.get('receipt_sha256') != receipt['sha256']
            or not isinstance(tests.get('tracked_changes_at_verification'), str)
            or not re.fullmatch(r'[a-f0-9]{64}', str(tests.get('tracked_diff_sha256') or ''))):
        raise PMError('待签验证缺少主收据或工作区摘要。请重新生成验证记录。')
    code, _ = _git(repo, 'ls-files', '--error-unmatch', '--', review['record_path'])
    if code != 1:
        raise PMError('验证记录必须位于当前提交的工作区内并且尚未被 Git 跟踪。签名后再审查如何归档。')
    required = [row['criterion_id'] for row in review['criteria']]
    if len(confirmed) != len(required) or set(confirmed) != set(required):
        raise PMError('请用 --confirm 各确认一次所有必达成功标准',
                      code='VERIFICATION_CONFIRMATION_REQUIRED', details={'required_criteria': required})
    entries = draft['criterion_evidence']
    if (len(entries) != len(required) or not all(
            isinstance(entry, dict) and entry.get('criterion_id') in required
            and entry.get('coverage_review_status') != 'rejected'
            and entry.get('receipt_integrity_valid') is True
            and type(entry.get('evidence_exit_code')) is int and entry['evidence_exit_code'] == 0
            for entry in entries)):
        raise PMError('每项必达标准都需要一条未被拒绝、退出码为 0 的收据证据')
    revision = draft.get('revision', 1)
    if type(revision) is not int or revision < 1:
        raise PMError('验证记录 revision 无效')
    record = {key: value for key, value in draft.items() if key not in ('authority', 'authority_evaluation')}
    record.update(
        status='VERIFIED', verified=True, mapping_status='complete', covered_criteria=required,
        missing_criteria=[], revision=revision + 1,
        coverage_review={'draft_subject_sha256': review['subject_sha256'], 'confirmed_criteria': required},
        criterion_evidence=[
            {**entry, 'coverage_review_status': 'human_confirmed', 'coverage_confirmed': True,
             'evidence_matched': True, 'semantic_coverage_verified': True, 'execution_verified': True,
             'evidence_state': 'VERIFIED', 'problems': []} for entry in entries
        ],
    )
    return record


def verification_signing_request(repo: Path, task: str, verification_id: str, confirmed: list[str], output: Path) -> dict:
    task, _, draft = load_review_record(repo, task, verification_id)
    record = _signing_record(repo, task, verification_id, draft, confirmed)
    payload = authority.verification_payload(record)
    created = write_new(output, payload.decode('utf-8'))
    if not created and (not output.is_file() or output.read_bytes() != payload):
        raise PMError(f'请求文件已存在且内容不同，拒绝覆盖：{output}')
    return {'schema_version': '1.0', 'kind': 'verification_signing_request_result',
            'task': task, 'verification_id': verification_id, 'path': str(output),
            'goal_id': record['goal_id'], 'target_head_sha': record['target_head_sha'],
            'created': created, 'payload_sha256': hashlib.sha256(payload).hexdigest(),
            **record['coverage_review'],
            'requires': '由授权复核者核对最终载荷并在仓库外签署文件的原始字节。'}


def verification_signing_attach(repo: Path, task: str, verification_id: str, request: Path, signature: Path) -> dict:
    request_record = safe_json(request)
    review = request_record.get('coverage_review') if isinstance(request_record, dict) else None
    confirmed = review.get('confirmed_criteria') if isinstance(review, dict) else None
    if not isinstance(confirmed, list) or not all(isinstance(cid, str) for cid in confirmed):
        raise PMError('签名请求缺少覆盖确认，请用 verification request 重新生成')
    anchor, reason = authority.load_anchor(repo, json_env=authority.TRUST_ANCHOR_JSON_ENV)
    if anchor is None:
        raise PMError(f'需要受保护的验证信任锚：{reason}', code='VERIFICATION_ANCHOR_REQUIRED',
                      next_command='project-memory verification preflight --role reviewer')
    if not signature.is_file():
        raise PMError(f'签名文件不存在：{signature}')
    with signature.open('rb') as file:
        raw_signature = file.read(authority.MAX_SIGNATURE_BYTES + 1)
    if not 0 < len(raw_signature) <= authority.MAX_SIGNATURE_BYTES:
        raise PMError('分离签名的大小不合法')
    _, path, _ = load_review_record(repo, task, verification_id)
    with record_lock(path, label='验证签名'):
        task, _, current = load_review_record(repo, task, verification_id)
        changed = current.get('status') != 'VERIFIED'
        if changed:
            record = _signing_record(repo, task, verification_id, current, confirmed)
        else:
            _coverage_report(repo, task, verification_id, current, signed=True)
            record = current
        payload = authority.verification_payload(record)
        if request.read_bytes() != payload:
            raise PMError('签名请求与当前验证记录或规范字节不一致', code='VERIFICATION_REQUEST_MISMATCH')
        signed_record = {**record, 'authority': {
            'status': 'signed', 'anchor_id': anchor['anchor_id'], 'issuer': anchor['issuer'],
            'algorithm': anchor['algorithm'], 'signed_payload_sha256': hashlib.sha256(payload).hexdigest(),
            'signature_b64': base64.b64encode(raw_signature).decode('ascii'),
        }}
        result = authority.verification_authority(repo, signed_record)
        if not result['trusted']:
            raise PMError(f'覆盖复核签名未通过：{result["reason"]}', code='VERIFICATION_SIGNATURE_INVALID')
        if changed:
            atomic_replace(path, json_text(signed_record))
        resolved_defects = resolve_verified_defects(repo, signed_record)
    return {'schema_version': '1.0', 'kind': 'verification_signing_attach_result',
            'task': task, 'verification_id': verification_id, 'status': 'VERIFIED',
            'goal_id': record['goal_id'], 'target_head_sha': record['target_head_sha'],
            'changed': changed, 'resolved_defects': resolved_defects, 'authority': result,
            **record['coverage_review']}
