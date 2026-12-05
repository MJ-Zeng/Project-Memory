"""Return an authorized review to a checkout that already has its draft and receipts."""
from __future__ import annotations

import base64
import json
import re
from contextlib import ExitStack
from pathlib import Path

from . import authority
from .common import PMError, atomic_replace, git_sha_optional, json_text, link_kind, record_lock, safe_json, validate_identifier, write_new
from .coordination import GIT_SHA, resolve_verified_defects
from .execution import repo_identity, verify_receipt
from .receipt_bundle import _physical_path, _portable_source_path
from .verification_review import load_review_record
from .verification_signing import _coverage_report, _signing_record
from .workflows import task_id_of

RESULT_KIND = 'verification_signed_result'


def _invalid(message: str) -> PMError:
    return PMError(message, code='VERIFICATION_RESULT_INVALID')


def _conflict(message: str) -> PMError:
    return PMError(message, code='VERIFICATION_RESULT_CONFLICT')


def _confirmed(record: dict) -> list[str]:
    review = record.get('coverage_review')
    if (record.get('kind') != 'verification_record' or record.get('schema_version') != '1.2'
            or record.get('status') != 'VERIFIED' or record.get('verified') is not True
            or record.get('verdict') != 'pass' or not isinstance(review, dict)
            or not re.fullmatch(r'[a-f0-9]{64}', str(review.get('draft_subject_sha256') or ''))):
        raise _invalid('回传文件需要通过逐项覆盖签名生成的验证结果')
    ids = review.get('confirmed_criteria')
    if (not isinstance(ids, list) or not ids or any(not isinstance(cid, str) or not cid for cid in ids)
            or len(ids) != len(set(ids))):
        raise _invalid('回传文件缺少已签名的成功标准')
    return ids


def _source_paths(repo: Path, record: dict) -> dict[str, Path]:
    checks = record.get('checks')
    tests = checks.get('tests') if isinstance(checks, dict) else None
    rows = record.get('criterion_evidence')
    if not isinstance(tests, dict) or not isinstance(rows, list) or any(not isinstance(row, dict) for row in rows):
        raise _invalid('验证记录缺少收据绑定')
    refs = [tests.get('receipt'), *(row.get('evidence_receipt') for row in rows)]
    if any(not isinstance(ref, str) or not ref for ref in refs):
        raise _invalid('验证记录缺少收据绑定')
    paths = {}
    for ref in dict.fromkeys(refs):
        checked = verify_receipt(repo, ref, expected={'commit_sha': record.get('target_head_sha')})
        if not checked['valid']:
            raise _invalid('接收方需要原收据及其快照和日志：' + '、'.join(checked['problems']))
        relative = _portable_source_path(repo, checked['receipt'])
        paths[relative] = _physical_path(repo, relative)
    return paths


def _source_bytes(encoded: dict, paths: dict[str, Path]) -> dict[str, bytes]:
    if not isinstance(encoded, dict) or encoded.keys() != paths.keys():
        raise _invalid('回传文件中的执行来源与本地收据引用不一致')
    source_files = {}
    for relative, signature in encoded.items():
        try:
            content = base64.b64decode(signature, validate=True)
            source = json.loads(content.decode('utf-8'))
        except (TypeError, ValueError) as exc:
            raise _invalid(f'无法读取执行来源：{relative}') from exc
        if not isinstance(source, dict):
            raise _invalid(f'执行来源必须是 JSON 对象：{relative}')
        destination = paths[relative]
        if destination.exists():
            if not destination.is_file():
                raise _conflict(f'接收方的执行来源路径不是文件：{relative}')
            # Existing equivalent signatures can have different line endings across platforms.
            installed = destination.read_bytes()
            if installed != content:
                if authority.canonical_digest(safe_json(destination)) != authority.canonical_digest(source):
                    raise _conflict(f'接收方已有不同的执行来源：{relative}')
                content = installed
        source_files[relative] = content
    return source_files


def _result(record: dict, kind: str, **details) -> dict:
    return {'schema_version': '1.0', 'kind': kind, 'task': str(record['task']),
            'verification_id': record['verification_id'], 'goal_id': record['goal_id'],
            'commit_sha': record['target_head_sha'], 'confirmed_criteria': record['coverage_review']['confirmed_criteria'],
            'status': record['status'], **details}


def verification_export_result(repo: Path, task: str, verification_id: str, output: Path) -> dict:
    repo = repo.resolve()
    task, _, record = load_review_record(repo, task, verification_id)
    _confirmed(record)
    paths = _source_paths(repo, record)
    source_files = {}
    for relative, path in paths.items():
        if not path.is_file():
            raise _invalid(f'缺少可回传的执行来源：{relative}')
        source_files[relative] = path.read_bytes()
    _coverage_report(repo, task, verification_id, record, signed=True, source_files=source_files)
    body = {'schema_version': '1.0', 'kind': RESULT_KIND, 'repo_id': repo_identity(repo)['id'],
            'verification': record,
            'execution_sources': {path: base64.b64encode(content).decode('ascii') for path, content in source_files.items()}}
    if link_kind(output) or not write_new(output, json_text(body)):
        if link_kind(output) or not output.is_file() or safe_json(output) != body:
            raise _conflict(f'回传文件已存在且内容不同：{output}')
        created = False
    else:
        created = True
    return _result(record, 'verification_export_result_file', path=str(output), created=created)


def verification_import_result(repo: Path, bundle: Path) -> dict:
    repo = repo.resolve()
    body = safe_json(bundle)
    if (not isinstance(body, dict) or body.get('kind') != RESULT_KIND or body.get('schema_version') != '1.0'
            or not isinstance(body.get('verification'), dict)):
        raise _invalid('回传文件版本或记录类型无效')
    signed = body['verification']
    confirmed = _confirmed(signed)
    task = task_id_of({'id': signed.get('task')})
    verification_id = signed.get('verification_id')
    if not isinstance(verification_id, str):
        raise _invalid('回传文件缺少验证 ID')
    validate_identifier(verification_id, 'verification id')
    head = signed.get('target_head_sha')
    if (not isinstance(head, str) or not GIT_SHA.fullmatch(head) or git_sha_optional(repo) != head
            or body.get('repo_id') != repo_identity(repo)['id']):
        raise PMError('回传文件属于另一仓库或提交。请在原待复核工作区导入。',
                      code='VERIFICATION_RESULT_STALE')
    trust = authority.verification_authority(repo, signed)
    if not trust['trusted']:
        raise PMError(f'覆盖复核签名未通过：{trust["reason"]}', code='VERIFICATION_SIGNATURE_INVALID')
    _, path, _ = load_review_record(repo, task, verification_id)
    record_path = path.relative_to(repo).as_posix()
    _physical_path(repo, record_path)
    with record_lock(path, label='复核回传'), ExitStack() as stack:
        _, _, current = load_review_record(repo, task, verification_id)
        changed = current.get('status') == 'MANUAL_REVIEW_REQUIRED'
        if changed:
            if authority.verification_subject_digest(current) != signed['coverage_review']['draft_subject_sha256']:
                raise _conflict('已签结果与此处待复核草稿的摘要不同')
        elif authority.canonical_digest(current) != authority.canonical_digest(signed):
            raise _conflict('接收方已有不同的验证记录')
        paths = _source_paths(repo, current)
        for destination in sorted(paths.values()):
            stack.enter_context(record_lock(destination, label='执行来源回传'))
        sources = _source_bytes(body.get('execution_sources'), paths)
        if changed:
            expected = _signing_record(repo, task, verification_id, current, confirmed, source_files=sources)
            if authority.verification_payload(expected) != authority.verification_payload(signed):
                raise _conflict('已签载荷与按本地草稿重建的载荷不同')
        else:
            _coverage_report(repo, task, verification_id, current, signed=True, source_files=sources)
        created_sources = []
        for relative, destination in paths.items():
            if write_new(destination, sources[relative]):
                created_sources.append(relative)
            elif destination.read_bytes() != sources[relative]:
                raise _conflict(f'导入期间出现不同的执行来源：{relative}')
        if changed:
            atomic_replace(path, json_text(signed))
        resolved_defects = resolve_verified_defects(repo, signed)
    return _result(signed, 'verification_import_result_file', changed=changed, path=record_path,
                   created_sources=created_sources, resolved_defects=resolved_defects, authority=trust)
