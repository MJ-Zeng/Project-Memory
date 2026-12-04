"""Prepare and attach an externally signed observation of an isolated receipt."""
from __future__ import annotations

import base64
import hashlib
import re
from pathlib import Path

from . import authority, linux_exec, trusted_exec
from .common import PMError, json_text, safe_json, write_new
from .execution import (RECEIPT_ID, RECEIPT_SCHEMA, _attestation_isolation_problem,
                        _load_execution_record, signed_attestation_path, verify_receipt)


def _request_record(repo: Path, receipt_id: str) -> tuple[dict, Path]:
    if not isinstance(receipt_id, str) or not RECEIPT_ID.fullmatch(receipt_id):
        raise PMError('--receipt 必须是完整的执行收据 ID')
    checked = verify_receipt(repo, receipt_id, expected={'receipt_id': receipt_id})
    if not checked['valid']:
        raise PMError('执行收据校验失败：' + '、'.join(checked['problems']))
    receipt = checked['receipt']
    attestation_digest = receipt.get('attestation_sha256')
    if (receipt.get('schema_version') != RECEIPT_SCHEMA
            or receipt.get('trust') != 'isolated_local_attestation'
            or checked['provenance']['kind'] != 'trusted_launcher_attested'
            or not isinstance(attestation_digest, str)
            or not re.fullmatch(r'[a-f0-9]{64}', attestation_digest)):
        raise PMError('执行来源签名请求需要含完整隔离记录的当前版 test-run --trusted 收据')
    if not all(isinstance(receipt.get(field), str) and receipt[field].strip()
               for field in ('command', 'finished_at')):
        raise PMError('收据缺少合法的命令或结束时间')
    if receipt.get('execution_attestation_path') or receipt.get('execution_exception_path'):
        raise PMError('收据已显式指定执行来源。请沿用该收据引用的来源记录。')
    local, _ = _load_execution_record(repo, receipt['attestation_path'], '隔离记录')
    if local.get('pid') != 1:
        raise PMError('隔离记录缺少 PID namespace init')
    record = {
        'schema_version': authority.EXECUTION_RECORD_SCHEMA,
        'kind': authority.EXECUTION_ATTESTATION_KIND,
        'attestation_id': 'ATT-' + receipt_id.removeprefix('EXE-'),
        'receipt_id': receipt_id,
        'receipt_sha256': receipt['content_sha256'],
        'commit_sha': receipt['commit_sha'],
        'tree_sha': receipt['tree_sha'],
        'snapshot_id': receipt['snapshot_id'],
        'snapshot_sha256': receipt['snapshot_sha256'],
        'command_sha256': hashlib.sha256(receipt['command'].encode('utf-8')).hexdigest(),
        'launcher': linux_exec.__name__ if local.get('mode') == linux_exec.MODE else trusted_exec.__name__,
        'launcher_mode': local.get('mode'),
        'isolation': {field: local.get(field) for field in ('uid', 'pid', 'pid_ns_levels', 'env_count')},
        'created_at': receipt['finished_at'],
    }
    problem = _attestation_isolation_problem(record)
    if problem:
        raise PMError(problem)
    return record, signed_attestation_path(repo, receipt_id)


def execution_attestation_request(repo: Path, receipt_id: str, output: Path) -> dict:
    record, destination = _request_record(repo, receipt_id)
    if output.resolve() == destination.resolve():
        raise PMError('请把未签名请求保存到单独的位置')
    payload = authority.execution_record_payload(record)
    created = write_new(output, payload.decode('utf-8'))
    if not created and (not output.is_file() or output.read_bytes() != payload):
        raise PMError(f'请求文件已存在且内容不同，拒绝覆盖：{output}')
    return {'schema_version': '1.0', 'kind': 'execution_attestation_request_result',
            'receipt_id': receipt_id, 'path': str(output), 'created': created,
            'payload_sha256': hashlib.sha256(payload).hexdigest(),
            'requires': '由仓库外的授权签名人在受保护的执行环境中核对这些事实，再对请求文件的原始字节签名。'}


def execution_attestation_attach(repo: Path, request_path: Path, signature_path: Path, anchor_path: Path) -> dict:
    request = safe_json(request_path)
    if not isinstance(request, dict):
        raise PMError('执行签名请求必须是 JSON 对象')
    record, destination = _request_record(repo, request.get('receipt_id'))
    payload = authority.execution_record_payload(record)
    if request_path.read_bytes() != payload:
        raise PMError('签名请求与当前收据或规范字节不一致')
    anchor, reason = authority.load_anchor_document(anchor_path)
    if anchor is None:
        raise PMError(f'无法读取签名公钥：{reason}')
    if not signature_path.is_file():
        raise PMError(f'签名文件不存在：{signature_path}')
    with signature_path.open('rb') as signature_file:
        signature = signature_file.read(authority.MAX_SIGNATURE_BYTES + 1)
    if not 0 < len(signature) <= authority.MAX_SIGNATURE_BYTES:
        raise PMError('分离签名的大小不合法')
    envelope = {
        'status': 'signed', 'anchor_id': anchor['anchor_id'], 'issuer': anchor['issuer'],
        'algorithm': anchor['algorithm'], 'signed_payload_sha256': hashlib.sha256(payload).hexdigest(),
        'signature_b64': base64.b64encode(signature).decode('ascii'),
    }
    valid, detail = authority.verify_detached_signature(anchor, payload, envelope['signature_b64'],
                                                        anchor['algorithm'])
    if not valid:
        raise PMError(f'执行记录签名无效：{detail}')
    if destination.is_symlink():
        raise PMError('执行签名记录不能是符号链接')
    signed = {**record, 'authority': envelope}
    trusted = authority.verify_execution_attestation_authority(repo, signed)
    if authority.separate_execution_anchor_configured() and not trusted['trusted']:
        raise PMError(f'独立执行公钥未通过来源签名：{trusted["reason"]}',
                      code='EXECUTION_ATTESTATION_UNTRUSTED',
                      next_command='project-memory verification preflight --role execution-signer')
    created = write_new(destination, json_text(signed))
    if not created:
        existing = safe_json(destination)
        prior = existing.get('authority') if isinstance(existing, dict) else None
        if (not isinstance(prior, dict) or authority.execution_record_payload(existing) != payload
                or any(prior.get(key) != envelope[key] for key in
                       ('anchor_id', 'issuer', 'algorithm', 'signed_payload_sha256'))):
            raise PMError('该收据的签名记录已存在且内容不同，拒绝覆盖')
        valid, detail = authority.verify_detached_signature(
            anchor, payload, prior.get('signature_b64'), anchor['algorithm'])
        if not valid:
            raise PMError(f'已保存的执行记录签名无效：{detail}')
        trusted = authority.verify_execution_attestation_authority(repo, existing)
    return {'schema_version': '1.0', 'kind': 'execution_attestation_attach_result',
            'receipt_id': record['receipt_id'], 'path': destination.relative_to(repo).as_posix(),
            'created': created, 'signature_valid': True,
            'authority': trusted}
