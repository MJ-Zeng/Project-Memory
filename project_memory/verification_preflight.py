"""Check executor and reviewer prerequisites without creating project records."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import time
from html import escape
from pathlib import Path

from . import authority
from .common import PMError, link_kind, write_new
from .execution import repo_identity, resolve_commit, trusted_backend_status

PROBE_KIND = 'project_memory_verification_signing_probe'
EXECUTION_PROBE_KIND = 'project_memory_execution_signing_probe'
SIGNING_ROLES = ('reviewer', 'execution-signer')
ANCHOR_CHECKS = {'reviewer': 'verification_anchor', 'execution-signer': 'execution_anchor'}
PROBE_VALID_SECONDS = 24 * 60 * 60
PROBE_MAX_BYTES = 4096
SHA256 = re.compile(r'[0-9a-f]{64}')


def _repository(repo: Path) -> dict:
    try:
        head, _ = resolve_commit(repo)
        if not re.fullmatch(r'[0-9a-f]{40}', head):
            raise PMError('当前 HEAD 不是支持的 40 位提交 SHA')
        return {'repository_id': repo_identity(repo)['id'], 'head_sha': head}
    except (PMError, OSError) as exc:
        raise PMError(f'无法读取仓库身份或当前提交：{exc}', code='VERIFICATION_REPOSITORY_UNAVAILABLE',
                      next_command='确认 --repo 指向已检出完整提交的 Git 仓库') from exc


def _signing_anchor(repo: Path, role: str) -> tuple[dict, dict]:
    execution = role == 'execution-signer'
    if execution:
        anchor, reason = authority.load_execution_anchor(repo)
    else:
        anchor, reason = authority.load_anchor(repo, json_env=authority.TRUST_ANCHOR_JSON_ENV)
    if anchor is None:
        raise PMError(reason, code='EXECUTION_ANCHOR_UNAVAILABLE' if execution else 'VERIFICATION_ANCHOR_UNAVAILABLE',
                      next_command='核对受保护的执行公钥配置与覆盖复核公钥的隔离后，重跑预检' if execution else
                      '由管理员配置仓库外受保护的验证公钥，或在实际受保护的 CI 步骤注入验证公钥后重试')
    try:
        fingerprint = authority.verification_key_fingerprint(anchor)
    except ValueError as exc:
        raise PMError(str(exc), code='EXECUTION_ANCHOR_KEY_INVALID' if execution else 'VERIFICATION_ANCHOR_KEY_INVALID',
                      next_command='核对公钥文档的算法、PEM 和公钥指纹') from exc
    return anchor, {'anchor_id': anchor['anchor_id'], 'algorithm': anchor['algorithm'],
                    'fingerprint_sha256': fingerprint, 'source': 'ci_json' if anchor.get('protection') == 'ci-secret'
                    else 'protected_file', 'not_after': anchor.get('not_after'),
                    'execution_anchor_mode': 'separate' if authority.separate_execution_anchor_configured() else 'shared'}


def _probe_subject(binding: dict, anchor: dict, role: str) -> dict:
    kind = EXECUTION_PROBE_KIND if role == 'execution-signer' else PROBE_KIND
    return {'schema_version': '1.0', 'kind': kind, **binding,
            'anchor_fingerprint_sha256': anchor['fingerprint_sha256'], 'algorithm': anchor['algorithm']}


def verification_probe_request(repo: Path, output: Path, *, role: str = 'reviewer') -> dict:
    if role not in SIGNING_ROLES:
        raise PMError('签名探测请选择 reviewer 或 execution-signer', code='INVALID_PREFLIGHT_OPTIONS')
    binding = _repository(repo)
    _, anchor = _signing_anchor(repo, role)
    now = int(time.time())
    probe = {**_probe_subject(binding, anchor, role), 'nonce': secrets.token_hex(32),
             'issued_at_unix': now, 'expires_at_unix': now + PROBE_VALID_SECONDS}
    payload = authority.canonical_bytes(probe)
    if link_kind(output) or not write_new(output, payload):
        raise PMError(f'签名探测文件已存在，请使用新路径：{output}', code='VERIFICATION_PROBE_OUTPUT_EXISTS')
    return {'schema_version': '1.0', 'kind': 'verification_probe_request_result', 'role': role, **binding,
            'path': str(output), 'fingerprint_sha256': anchor['fingerprint_sha256'],
            'payload_sha256': hashlib.sha256(payload).hexdigest(), 'expires_at_unix': probe['expires_at_unix'],
            'next_action': '请授权签名方签署原始字节，再用相同角色运行 verification preflight。'}


def _read_probe_file(path: Path, size_limit: int) -> bytes:
    try:
        if not path.is_file():
            raise OSError('路径不是文件')
        with path.open('rb') as file:
            raw = file.read(size_limit + 1)
    except OSError as exc:
        raise PMError(f'无法读取探测文件：{path}（{exc}）', code='VERIFICATION_PROBE_READ_FAILED') from exc
    if not 0 < len(raw) <= size_limit:
        raise PMError(f'探测文件大小不合法：{path}', code='VERIFICATION_PROBE_READ_FAILED')
    return raw


def _check_probe(probe: Path, signature: Path, binding: dict, anchor: dict, public: dict, role: str) -> dict:
    raw = _read_probe_file(probe, PROBE_MAX_BYTES)
    try:
        record = json.loads(raw.decode('utf-8'))
        canonical = authority.canonical_bytes(record)
    except (ValueError, RecursionError) as exc:
        raise PMError('签名探测请求不是 UTF-8 JSON', code='VERIFICATION_PROBE_INVALID') from exc
    if not isinstance(record, dict) or raw != canonical:
        raise PMError('签名探测请求的规范字节已变化', code='VERIFICATION_PROBE_INVALID')
    nonce, issued, expires = (record.get(field) for field in ('nonce', 'issued_at_unix', 'expires_at_unix'))
    expected = {**_probe_subject(binding, public, role), 'nonce': nonce, 'issued_at_unix': issued,
                'expires_at_unix': expires}
    if (record != expected or not isinstance(nonce, str) or not SHA256.fullmatch(nonce)
            or type(issued) is not int or type(expires) is not int or expires - issued != PROBE_VALID_SECONDS):
        raise PMError('签名探测与当前仓库提交、公钥、签名角色或探测格式不一致', code='VERIFICATION_PROBE_MISMATCH')
    now = int(time.time())
    if not issued - 60 <= now <= expires:
        raise PMError('签名探测已过期或时钟不一致，请重新生成请求', code='VERIFICATION_PROBE_OUTSIDE_WINDOW')
    sig = _read_probe_file(signature, authority.MAX_SIGNATURE_BYTES)
    ok, reason = authority.verify_detached_signature(anchor, raw, base64.b64encode(sig).decode('ascii'),
                                                     public['algorithm'])
    if not ok:
        raise PMError(f'探测签名未通过：{reason}', code='VERIFICATION_PROBE_SIGNATURE_INVALID')
    return {'status': 'pass', 'message': '已用当前受保护公钥验过探测签名',
            'payload_sha256': hashlib.sha256(raw).hexdigest(), 'expires_at_unix': expires}


def verification_preflight(repo: Path, role: str, *, backend: str | None = None, wsl_distro: str | None = None,
                           probe: Path | None = None, signature: Path | None = None) -> dict:
    if role not in ('executor', *SIGNING_ROLES):
        raise PMError('请选择 executor、reviewer 或 execution-signer 作为预检角色', code='INVALID_PREFLIGHT_OPTIONS')
    if ((probe is None) != (signature is None) or (role == 'executor' and probe is not None)
            or (role != 'executor' and (backend is not None or wsl_distro is not None))
            or (backend == 'linux' and wsl_distro is not None)):
        raise PMError('执行环境选项用于 executor。签名角色需同时提供 --probe 和 --signature。',
                      code='INVALID_PREFLIGHT_OPTIONS')
    checks = {}
    report = {'schema_version': '1.0', 'kind': 'verification_preflight', 'role': role,
              'status': 'blocked', 'checks': checks}

    def blocked(check: str, error: PMError, action: str) -> dict:
        checks[check] = {'status': 'fail', 'code': error.code, 'message': str(error)}
        return {**report, 'next_action': error.next_command or action}

    try:
        binding = _repository(repo)
        report.update(binding)
        checks['repository'] = {'status': 'pass', 'message': '已读取仓库身份和完整 HEAD'}
    except PMError as exc:
        return blocked('repository', exc, '')
    if role == 'executor':
        selected, available, reason = trusted_backend_status(backend or 'auto', wsl_distro)
        checks['execution_backend'] = {'status': 'pass' if available else 'fail', 'backend': selected,
                                       'message': f'{selected} 隔离探测通过' if available else reason}
        if not available:
            checks['execution_backend']['code'] = 'VERIFICATION_BACKEND_UNAVAILABLE'
            return {**report, 'next_action': '恢复所选隔离执行后端后重跑预检。'}
        return {**report, 'status': 'ready', 'next_action': '可在此执行器用 test-run --trusted 运行实际验证。'}
    anchor_check = ANCHOR_CHECKS[role]
    try:
        anchor, public = _signing_anchor(repo, role)
        checks[anchor_check] = {'status': 'pass', 'message': '已验证受保护公钥的格式和有效期', **public}
    except PMError as exc:
        return blocked(anchor_check, exc, '')
    if role == 'reviewer' and authority.separate_execution_anchor_configured():
        try:
            _, execution_public = _signing_anchor(repo, 'execution-signer')
            checks['execution_anchor'] = {'status': 'pass', 'message': '已核对独立执行公钥', **execution_public}
        except PMError as exc:
            return blocked('execution_anchor', exc, '')
    if probe is None:
        checks['signing_probe'] = {'status': 'pending', 'message': '签名方尚未完成往返探测'}
        return {**report, 'status': 'configured',
                'next_action': f'运行 verification probe-request --role {role} 生成探测文件，请授权签名方签署。'}
    try:
        checks['signing_probe'] = _check_probe(probe, signature, binding, anchor, public, role)
    except PMError as exc:
        return blocked('signing_probe', exc, '在对应提交用当前公钥重新生成探测请求，并核对签名文件。')
    return {**report, 'status': 'ready', 'next_action': '本工作区已验过此角色的探测签名。'}


def verification_preflight_markdown(report: dict) -> str:
    def cell(value: str) -> str:
        return escape(value.replace('\n', ' ').replace('\r', ' ')).replace('|', '&#124;')

    lines = [f'# 验证预检 · {report["role"]}', '', f'结果 `{report["status"]}`', '']
    if head := report.get('head_sha'):
        lines.extend([f'当前提交 `{head}`', ''])
    lines.extend(['| 检查 | 结果 | 说明 |', '|---|---|---|'])
    for name, check in report['checks'].items():
        lines.append(f'| {name} | {check["status"]} | {cell(check["message"])} |')
    for check, label in (('verification_anchor', '复核公钥'), ('execution_anchor', '执行公钥')):
        if public := report['checks'].get(check, {}).get('fingerprint_sha256'):
            lines.extend(['', f'{label}指纹 `{public}`'])
    lines.extend(['', cell(report['next_action']), ''])
    return '\n'.join(lines)
