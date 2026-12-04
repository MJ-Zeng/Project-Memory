"""Immutable execution snapshots and tamper-evident execution receipts.

A receipt is produced only by this module: it exports the requested commit into
an immutable snapshot, executes the command there, and records the observed
exit code, log hash and snapshot digest. Verification code re-computes all of
those values and refuses agent-supplied "passed" logs that have no matching
receipt.

Receipts also record a path-independent repository identity (canonical network
remote plus root commits), so the same repository in another checkout can verify
them.  Schema 1.0 receipts stored the hash of the absolute checkout path; they
remain readable at their original path but are labelled ``legacy_path_bound``
and are never accepted across paths.

Two execution modes exist, and neither is silently substituted for the other:

``local``
    A plain child process.  It inherits the host (after removing credential-like
    variables) and provides **no OS isolation**.  Receipts are labelled
    ``local_untrusted``.
``trusted``
    Uses the WSL2 launcher or the native Linux Bubblewrap launcher. Both
    require namespaces and an explicit environment allowlist. If preflight
    fails, ``PMError`` is raised and the command stays unexecuted.

Honest boundary: a receipt proves that *something* with this content hash is
present in the working copy.  Because an agent that can write the working copy
can also write receipts and attestations, content integrity is **not** the same
as provenance or authority.  Only the fail-closed signature check in
:mod:`project_memory.authority` can authorize a verification record, and this
build deliberately configures no signer.
"""
from __future__ import annotations

import hashlib
import json
import os
import platform
import re
import secrets
import shlex
import signal
import subprocess
import sys
import tarfile
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath, PureWindowsPath

from . import authority, linux_exec, trusted_exec
from .common import PMError, canonical_realpath, ensure_inside_repo, git_sha, validate_identifier
from .timing import make_timing, normalize_change_start, parse_iso_utc

RECEIPT_SCHEMA = '1.1'
SNAPSHOT_SCHEMA = '1.1'
LEGACY_RECEIPT_SCHEMA = '1.0'
RECEIPT_KIND = 'execution_receipt'
META_ROOT = '.project-memory'
RECEIPT_ID = re.compile(r'EXE-[a-f0-9]{20}')
SNAPSHOT_ID = re.compile(r'SNP-[a-f0-9]{16}')


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec='seconds')


def _commit_change_start(repo: Path, commit: str) -> datetime:
    result = subprocess.run(['git', '-C', str(repo), 'show', '-s', '--format=%cI', commit],
                            capture_output=True, text=True, encoding='utf-8', errors='replace')
    if result.returncode != 0 or not result.stdout.strip():
        raise PMError(f'无法读取提交 {commit} 的 committer timestamp')
    return parse_iso_utc(result.stdout.strip(), '提交时间')


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _sha256_file(path: Path) -> str:
    return _sha256_bytes(path.read_bytes())


def _meta(repo: Path, name: str) -> Path:
    return repo / META_ROOT / name


def _canonical_remote(url: str) -> str | None:
    """Normalise a network remote URL to a path-free ``host/path`` identity.

    Returns ``None`` for empty URLs and for local-path remotes: a local path
    remote is machine-local and must not smuggle an absolute path back into the
    identity.  No equivalence beyond scheme/user/default-port/``.git``/trailing-
    slash removal is guessed, so distinct hosts and paths stay distinct.  An
    explicit ``:22`` is dropped because it is SSH's default and the scp form
    ``git@host:path`` cannot spell it, so both spellings must share an identity.
    """
    raw = str(url or '').strip()
    if not raw:
        return None
    raw = raw.rstrip('/')
    if raw.lower().endswith('.git'):
        raw = raw[:-4]
    if re.match(r'^[A-Za-z]:($|[\\/])', raw):
        return None  # Windows drive path (C:\repo or C:/repo)
    match = re.match(r'^(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*)://(?P<rest>.+)$', raw)
    if match:
        if match.group('scheme').lower() == 'file':
            return None
        host, _, path = match.group('rest').partition('/')
        host = _strip_default_ssh_port(host.rsplit('@', 1)[-1].lower())
        path = path.strip('/')
        if not host or not path:
            return None
        return f'{host}/{path}'
    match = re.match(r'^(?P<hostpart>[^/\\:]+):(?P<path>.+)$', raw)
    if match:
        host = match.group('hostpart').rsplit('@', 1)[-1].lower()
        path = match.group('path').strip('/')
        if host and path:
            return f'{host}/{path}'
    return None  # relative/local path: no network identity


def _strip_default_ssh_port(host: str) -> str:
    """Drop an explicit ``:22`` (SSH default) from a URL host part."""
    if host.startswith('['):
        name, sep, rest = host.partition(']')
        if sep and rest in ('', ':22'):
            return name + ']'
        return host
    name, sep, port = host.rpartition(':')
    if sep and port == '22' and ':' not in name:
        return name
    return host


def repo_identity(repo: Path) -> dict:
    """Return the path-independent identity of the repository at ``repo``.

    ``identity`` is ``sha256`` over the canonical remote URL and the sorted root
    commits.  Checkout location, branch and HEAD are deliberately excluded, so a
    copy/clone of the same repository keeps the same identity, while a different
    history or a different remote yields a different one.  The value is not a
    signature; it only answers "same repository?", never "who ran this?".
    """
    repo = Path(repo)
    names = [name for name in _git(repo, 'remote').splitlines() if name.strip()]
    if 'origin' in names:
        chosen = 'origin'
    elif names:
        chosen = sorted(names)[0]
    else:
        chosen = None
    remote = None
    if chosen:
        try:
            remote = _canonical_remote(_git(repo, 'remote', 'get-url', chosen))
        except PMError:
            remote = None
    roots = sorted(line for line in _git(repo, 'rev-list', '--max-parents=0', 'HEAD')
                   .splitlines() if line.strip())
    payload = json.dumps({'remote': remote, 'roots': roots}, sort_keys=True,
                         ensure_ascii=False, separators=(',', ':'))
    return {
        'schema': RECEIPT_SCHEMA,
        'kind': 'remote+root' if remote else 'root-only',
        'remote': remote,
        'root_commits': roots,
        'id': _sha256_bytes(payload.encode('utf-8')),
    }


def repo_id(repo: Path) -> str:
    """Stable repository identity hash (see :func:`repo_identity`)."""
    return repo_identity(repo)['id']


def _legacy_repo_id(repo: Path) -> str:
    """The pre-1.1 path-bound identity, kept only to classify old receipts."""
    return _sha256_bytes(str(Path(repo).resolve()).casefold().encode('utf-8'))


def _git(repo: Path, *args: str) -> str:
    result = subprocess.run(['git', '-C', str(repo), *args],
                            capture_output=True, text=True, encoding='utf-8')
    if result.returncode != 0:
        raise PMError(f'git {" ".join(args)} 失败：{result.stderr.strip()}')
    return result.stdout.strip()


def resolve_commit(repo: Path, sha: str | None = None) -> tuple[str, str]:
    """Return (commit_sha, tree_sha) and reject unknown or abbreviated input."""
    value = (sha or 'HEAD').strip()
    if value != 'HEAD' and not (len(value) == 40 and all(c in '0123456789abcdef' for c in value)):
        raise PMError('提交必须是完整的 40 位小写 SHA 或 HEAD')
    try:
        commit = _git(repo, 'rev-parse', '--verify', f'{value}^{{commit}}')
        tree = _git(repo, 'rev-parse', '--verify', f'{commit}^{{tree}}')
    except PMError as exc:
        if value == 'HEAD':
            try:
                git_sha(repo)
            except PMError as head_error:
                raise head_error from exc
        raise PMError(f'提交不存在：{value}') from exc
    return commit, tree


def _sanitize_rel(value: str) -> str:
    return value.replace('\\', '/').lstrip('./')


def _snapshot_io_path(path: Path) -> Path:
    """Use Win32 long paths for snapshot I/O, while keeping receipt paths portable."""
    if os.name != 'nt':
        return path
    prefix = '\\\\?\\'
    value = os.path.abspath(path)
    if value.startswith(prefix):
        return Path(value)
    if value.startswith('\\\\'):
        return Path(prefix + 'UNC\\' + value[2:])
    return Path(prefix + value)


def _tree_digest(root: Path, *, expected: str | None = None) -> tuple[str, dict[str, str]]:
    root = _snapshot_io_path(root)
    hashes = {}
    for path in root.rglob('*'):
        if path.is_symlink():
            raise PMError(f'快照目录包含符号链接，拒绝计算摘要：{path}')
        if not path.is_file():
            continue
        hashes[path.relative_to(root).as_posix()] = _sha256_file(path)

    def digest(files):
        payload = '\n'.join(f'{rel}\x1f{file_hash}' for rel, file_hash in files.items())
        return _sha256_bytes(payload.encode('utf-8'))

    files = {name: hashes[name] for name in sorted(hashes, key=PurePosixPath)}
    current = digest(files)
    # Previously the digest used the host Path order and stripped leading dots.
    # Old signed receipts still bind the exact hash generated on their host.
    if expected is not None and current != expected:
        for flavor in (PurePosixPath, PureWindowsPath):
            legacy = {_sanitize_rel(name): hashes[name] for name in sorted(hashes, key=flavor)}
            if len(legacy) == len(hashes) and digest(legacy) == expected:
                return expected, legacy
    return current, files


def _validate_archive(handle: tarfile.TarFile) -> None:
    """Reject archive members that can escape or redirect the snapshot tree.

    ``filter='data'`` already blocks most of these, but the contract must be a
    stable ``PMError`` rather than a version-specific ``tarfile`` exception.
    """
    for member in handle.getmembers():
        name = member.name.replace('\\', '/')
        if member.issym() or member.islnk():
            raise PMError(f'快照归档包含链接成员（{name}）；符号链接/硬链接不能进入可信快照')
        if member.ischr() or member.isblk() or member.isfifo():
            raise PMError(f'快照归档包含设备或管道成员（{name}）；不能进入可信快照')
        parts = Path(name).parts
        if name.startswith('/') or '..' in parts or Path(name).drive:
            raise PMError(f'快照归档成员路径非法（{name}）')


def create_snapshot(repo: Path, commit_sha: str) -> dict:
    """Export a commit into .project-memory/snapshots/<id>/tree (immutable copy)."""
    commit, tree = resolve_commit(repo, commit_sha)
    snapshot_id = 'SNP-' + _sha256_bytes(f'{commit}\x1f{tree}'.encode('utf-8'))[:16]
    snapshot_root = _meta(repo, 'snapshots')
    ensure_inside_repo(repo, snapshot_root, '快照目录')
    base = snapshot_root / snapshot_id
    tree_dir = base / 'tree'
    manifest_path = base / 'manifest.json'
    for path, label in ((base, '快照目录'), (tree_dir, '快照树目录'),
                        (manifest_path, '快照清单')):
        ensure_inside_repo(repo, path, label)
    if (base.parent.is_symlink() or base.is_symlink() or tree_dir.is_symlink()
            or manifest_path.is_symlink()):
        raise PMError(f'快照目录或清单是符号链接，拒绝使用：{snapshot_id}')
    for path in (manifest_path, base / 'commit.tar'):
        if path.exists() and path.stat().st_nlink != 1:
            raise PMError(f'快照输出存在多个硬链接，拒绝覆盖：{path.name}')
    if tree_dir.is_dir() and manifest_path.is_file():
        manifest = json.loads(manifest_path.read_text(encoding='utf-8'))
        try:
            digest, _ = _tree_digest(tree_dir, expected=manifest.get('snapshot_sha256'))
        except PMError:
            digest = None
        if digest == manifest.get('snapshot_sha256') and manifest.get('commit_sha') == commit:
            return manifest
        raise PMError(f'快照内容与清单不一致，拒绝复用：{snapshot_id}')
    base.mkdir(parents=True, exist_ok=True)
    archive = base / 'commit.tar'
    _git(repo, 'archive', '--format=tar', f'--output={archive.as_posix()}', commit)
    staging = Path(tempfile.mkdtemp(prefix=f'{snapshot_id}-', dir=_snapshot_io_path(base)))
    try:
        try:
            with tarfile.open(archive, 'r') as handle:
                _validate_archive(handle)
                try:
                    handle.extractall(staging, filter='data')
                except TypeError:  # Python < 3.12 without extraction filters
                    handle.extractall(staging)
        except PMError:
            raise
        except (tarfile.TarError, OSError) as exc:
            raise PMError(f'快照解包失败：{exc}')
        try:
            digest, files = _tree_digest(staging)
        except PMError:
            raise
        except OSError as exc:
            raise PMError(f'快照摘要计算失败：{exc}')
        target = _snapshot_io_path(tree_dir)
        if target.exists():
            import shutil
            shutil.rmtree(target)
        staging.rename(target)
    finally:
        if staging.exists():
            import shutil
            shutil.rmtree(staging, ignore_errors=True)
        archive.unlink(missing_ok=True)
    manifest = {
        'schema_version': SNAPSHOT_SCHEMA, 'kind': 'execution_snapshot',
        'snapshot_id': snapshot_id, 'commit_sha': commit, 'tree_sha': tree,
        'snapshot_sha256': digest, 'file_count': len(files),
        'files': files, 'created_at': _now(),
    }
    manifest_path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2), encoding='utf-8')
    return manifest


def _canonical_receipt_digest(receipt: dict) -> str:
    payload = {key: value for key, value in receipt.items() if key != 'content_sha256'}
    encoded = json.dumps(payload, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return _sha256_bytes(encoded.encode('utf-8'))


def receipt_binding(row: dict, info: dict, target_head: str) -> str:
    fields = ('evidence_receipt', 'receipt_id', 'receipt_sha256', 'target_commit_sha',
              'evidence_command', 'evidence_log', 'evidence_exit_code')
    if any(row.get(field) in (None, '') for field in fields):
        return 'missing'
    if not info.get('valid'):
        return 'invalid_receipt'
    receipt = info['receipt']
    if (row.get('receipt_id') != receipt['receipt_id']
            or row.get('receipt_sha256') != receipt['content_sha256']
            or row.get('target_commit_sha') != target_head
            or row.get('evidence_command') != receipt['command']
            or row.get('evidence_log') != receipt['log_path']
            or row.get('evidence_exit_code') != receipt['exit_code']):
        return 'mismatch'
    return 'matched'


def _receipt_path(repo: Path, receipt_id: str) -> Path:
    validate_identifier(receipt_id, 'receipt id')
    return _meta(repo, 'receipts') / f'{receipt_id}.json'


def find_receipt(repo: Path, ref: str) -> Path:
    value = str(ref or '').strip()
    if not value:
        raise PMError('缺少执行收据')
    candidate = _receipt_path(repo, value) if RECEIPT_ID.fullmatch(value) else repo / value
    if _snapshot_io_path(candidate).is_symlink():
        raise PMError(f'执行收据不能是符号链接：{value}')
    try:
        candidate = Path(canonical_realpath(_snapshot_io_path(candidate)))
        _relative_evidence_path(repo / META_ROOT, candidate)
    except (ValueError, OSError):
        raise PMError(f'执行收据必须位于仓库 .project-memory 内：{value}')
    if not _snapshot_io_path(candidate).is_file():
        raise PMError(f'执行收据不存在：{value}')
    return candidate


def _relative_evidence_path(root: Path, path: Path) -> Path:
    return Path(canonical_realpath(path)).relative_to(Path(canonical_realpath(root)))


def load_receipt(repo: Path, ref: str) -> tuple[dict, Path]:
    path = find_receipt(repo, ref)
    try:
        receipt = json.loads(_snapshot_io_path(path).read_text(encoding='utf-8'))
    except Exception as exc:
        raise PMError(f'执行收据不是合法 JSON：{exc}')
    if not isinstance(receipt, dict):
        raise PMError('执行收据必须是 JSON 对象')
    return receipt, path


def _provenance(repo: Path, receipt: dict, problems: list[str]) -> dict:
    """Separate content integrity from provenance and trust.

    Nothing in this build can authenticate a receipt against an agent that can
    write the repository, so ``trusted`` is always false.  The label still
    records whether a trusted-mode attestation is present and self-consistent.
    """
    isolation = receipt.get('isolation') if isinstance(receipt.get('isolation'), dict) else {}
    declared = receipt.get('execution_provenance')
    kind = declared.get('kind') if isinstance(declared, dict) else 'unlabelled'
    if kind != 'trusted_launcher':
        return {'kind': 'local_untrusted', 'trusted': False,
                'reason': '本地启动器；没有操作系统隔离，也没有外部签名来源'}
    isolation_mode = isolation.get('mode')
    if isolation_mode not in (trusted_exec.MODE, linux_exec.MODE):
        problems.append('声明可信执行但 isolation.mode 不匹配')
    attestation_path = str(receipt.get('attestation_path') or '')
    if not attestation_path:
        problems.append('声明可信执行但缺少 attestation_path')
        return {'kind': 'trusted_launcher', 'trusted': False,
                'reason': '缺少 attestation，无法确认隔离事实'}
    candidate = Path(attestation_path)
    if not candidate.is_absolute():
        candidate = repo / candidate
    candidate = _snapshot_io_path(candidate)
    if candidate.is_symlink():
        problems.append('attestation 不能是符号链接')
        return {'kind': 'trusted_launcher', 'trusted': False,
                'reason': 'attestation 是符号链接'}
    try:
        resolved = _snapshot_io_path(candidate.resolve())
        _relative_evidence_path(repo / META_ROOT, resolved)
    except (ValueError, OSError):
        problems.append('attestation 不在 .project-memory 内')
        return {'kind': 'trusted_launcher', 'trusted': False,
                'reason': 'attestation 路径逃逸'}
    if not resolved.is_file():
        problems.append('attestation 文件不存在')
        return {'kind': 'trusted_launcher', 'trusted': False,
                'reason': 'attestation 文件不存在'}
    if receipt.get('attestation_sha256') and _sha256_file(resolved) != receipt['attestation_sha256']:
        problems.append('attestation 内容哈希与收据不一致')
    try:
        attestation = json.loads(resolved.read_text(encoding='utf-8'))
    except Exception as exc:
        problems.append(f'attestation 不是合法 JSON：{exc}')
        return {'kind': 'trusted_launcher', 'trusted': False,
                'reason': 'attestation 无法解析'}
    if not isinstance(attestation, dict):
        problems.append('隔离 attestation 必须是 JSON 对象')
        return {'kind': 'trusted_launcher', 'trusted': False, 'reason': 'attestation 无法解析'}
    expected = {
        'ok': True,
        'mode': isolation_mode,
        'receipt_id': receipt.get('receipt_id'),
        'snapshot': isolation.get('snapshot_path' if isolation_mode == linux_exec.MODE else 'snapshot_wsl'),
    }
    for key, want in expected.items():
        if want and attestation.get(key) != want:
            problems.append(f'attestation.{key} 与收据不一致')
    command_sha = _sha256_bytes(str(receipt.get('command') or '').encode('utf-8'))
    if attestation.get('command_sha256') != command_sha:
        problems.append('attestation.command_sha256 与收据命令不一致')
    if isolation_mode == linux_exec.MODE:
        if not isolation.get('snapshot_path') or attestation.get('pid') != 1:
            problems.append('Linux attestation 缺少快照路径或 PID namespace init')
        isolation_problem = _attestation_isolation_problem({'launcher_mode': isolation_mode,
                                                            'isolation': attestation})
        if isolation_problem:
            problems.append(isolation_problem)
    return {'kind': 'trusted_launcher_attested', 'trusted': False,
            'reason': ('attestation 由启动器写出，但位于仓库内且没有外部签名；'
                       '只能证明“曾这样声明”，不能证明来源')}


def receipt_snapshot_tree(storage: Path, receipt: dict) -> Path:
    snapshot_id = receipt.get('snapshot_id')
    if not isinstance(snapshot_id, str) or not SNAPSHOT_ID.fullmatch(snapshot_id):
        raise PMError('执行收据缺少合法的快照 ID')
    receipt_id = receipt.get('receipt_id')
    if isinstance(receipt_id, str) and RECEIPT_ID.fullmatch(receipt_id):
        imported = ensure_inside_repo(storage, _meta(storage, 'receipt-snapshots') / receipt_id, '收据快照目录')
        if imported.exists() or imported.is_symlink():
            return ensure_inside_repo(storage, imported / 'tree', '收据快照树')
    return ensure_inside_repo(storage, _meta(storage, 'snapshots') / snapshot_id / 'tree', '快照树')


def verify_receipt(repo: Path, ref: str, expected: dict | None = None, *, evidence_root: Path | None = None) -> dict:
    """Recompute snapshot/log/digest facts. Structural failures are problems, not raises.

    ``valid`` means the receipt is internally consistent with the snapshot, log
    and commit.  It does **not** mean the receipt is authentic or authoritative;
    see the returned ``provenance`` block.
    """
    repo = Path(repo).resolve()
    storage = _snapshot_io_path(evidence_root.resolve()) if evidence_root is not None else repo
    problems: list[str] = []
    try:
        receipt, path = load_receipt(storage, ref)
    except PMError as exc:
        return {'valid': False, 'problems': [str(exc)], 'receipt': None, 'path': None,
                'provenance': {'kind': 'invalid', 'trusted': False, 'reason': str(exc)}}
    if receipt.get('kind') != RECEIPT_KIND:
        problems.append('kind 不是 execution_receipt')
    legacy = receipt.get('schema_version') == LEGACY_RECEIPT_SCHEMA
    if not legacy and receipt.get('schema_version') != RECEIPT_SCHEMA:
        problems.append('schema_version 不匹配（只接受当前 1.1 与只读兼容的 1.0 旧收据）')
    if receipt.get('content_sha256') != _canonical_receipt_digest(receipt):
        problems.append('收据内容哈希不一致（收据被修改）')
    receipt_id = receipt.get('receipt_id')
    if not isinstance(receipt_id, str) or not receipt_id.strip():
        problems.append('收据缺少 receipt_id')
    else:
        try:
            validate_identifier(receipt_id, 'receipt id')
        except PMError as exc:
            problems.append(str(exc))
        else:
            expected_path = _receipt_path(storage, receipt_id)
            if Path(canonical_realpath(path)) != Path(canonical_realpath(expected_path)):
                problems.append('收据文件路径与 receipt_id 不一致（复制、改名或替换的收据）')
            try:
                _relative_evidence_path(_meta(storage, 'receipts'), path)
            except (ValueError, OSError):
                problems.append('收据不在 .project-memory/receipts 目录内')
    identity: dict | None = None
    legacy_path_bound = legacy
    if legacy:
        # Old receipts bind the absolute checkout path.  They keep working at
        # their original path as historical evidence, but are explicitly marked
        # non-portable so a different checkout cannot pass silently.
        if receipt.get('repo_id') != _legacy_repo_id(repo):
            problems.append('收据属于其他仓库（legacy 路径绑定，不能跨路径使用）')
        identity = {'schema': LEGACY_RECEIPT_SCHEMA, 'kind': 'legacy_path_bound',
                    'portable': False,
                    'reason': '旧收据以仓库绝对路径为身份；只在原路径作为历史证据，不能作为跨路径证据'}
    else:
        try:
            current = repo_identity(repo)
        except PMError as exc:
            problems.append(f'无法确定当前仓库身份：{exc}')
        else:
            if receipt.get('repo_id') != current['id']:
                problems.append('收据属于其他仓库')
            declared = receipt.get('repo_identity')
            if isinstance(declared, dict):
                for key in ('kind', 'remote', 'root_commits'):
                    if key in declared and declared.get(key) != current.get(key):
                        problems.append(f'repo_identity.{key} 与当前仓库不一致（身份字段被改写）')
            identity = {'schema': current['schema'], 'kind': current['kind'],
                        'remote': current['remote'], 'root_commits': current['root_commits'],
                        'portable': True}
    commit, tree = None, None
    try:
        commit, tree = resolve_commit(repo, str(receipt.get('commit_sha') or ''))
    except PMError as exc:
        problems.append(str(exc))
    if commit and receipt.get('tree_sha') != tree:
        problems.append('收据 tree_sha 与提交不一致')
    exit_code = receipt.get('exit_code')
    if isinstance(exit_code, bool) or not isinstance(exit_code, int):
        problems.append('exit_code 必须是整数')
    snapshot_ok = False
    digest = None
    try:
        tree_dir = receipt_snapshot_tree(storage, receipt)
        if tree_dir.is_symlink() or tree_dir.parent.is_symlink():
            problems.append('快照目录是符号链接')
        elif not tree_dir.is_dir():
            problems.append('找不到对应快照目录')
        else:
            digest, _ = _tree_digest(tree_dir, expected=receipt.get('snapshot_sha256'))
            snapshot_ok = digest == receipt.get('snapshot_sha256')
            if not snapshot_ok:
                problems.append('快照内容哈希与收据不一致')
    except (PMError, OSError) as exc:
        problems.append(f'快照内容无法校验：{exc}')
    log_ok = False
    log_path = receipt.get('log_path') or ''
    if log_path:
        raw_log = Path(log_path)
        if not raw_log.is_absolute():
            raw_log = storage / raw_log
        raw_log = _snapshot_io_path(raw_log)
        if raw_log.is_symlink():
            problems.append('日志文件是符号链接')
            full = None
        else:
            full = _snapshot_io_path(raw_log.resolve())
        if full is not None:
            try:
                _relative_evidence_path(storage / META_ROOT, full)
            except ValueError:
                problems.append('日志路径不在 .project-memory 内')
                full = None
        if full is not None and full.is_file():
            log_ok = _sha256_file(full) == receipt.get('log_sha256')
            if not log_ok:
                problems.append('日志内容哈希与收据不一致（日志被修改）')
        elif full is not None:
            problems.append('日志文件不存在')
    else:
        problems.append('收据缺少 log_path')
    if not receipt.get('command'):
        problems.append('收据缺少执行命令')
    if not receipt.get('executed_by'):
        problems.append('收据缺少执行者')
    provenance = _provenance(storage, receipt, problems)
    for key, want in (expected or {}).items():
        if want is None:
            continue
        if receipt.get(key) != want:
            problems.append(f'{key} 与预期不一致：收据 {receipt.get(key)!r} != 预期 {want!r}')
    return {'valid': not problems, 'problems': problems, 'receipt': receipt,
            'path': _relative_evidence_path(storage, path).as_posix(), 'snapshot_ok': snapshot_ok,
            'log_ok': log_ok, 'snapshot_sha256': digest,
            'identity': identity, 'legacy_path_bound': legacy_path_bound,
            'integrity_valid': not problems, 'provenance': provenance}


def _resolve_meta_file(repo: Path, ref: str, label: str, *, must_exist: bool = True) -> Path:
    value = str(ref or '').strip()
    if not value:
        raise PMError(f'缺少{label}')
    candidate = Path(value)
    if not candidate.is_absolute():
        candidate = repo / candidate
    candidate = ensure_inside_repo(repo, candidate, label)
    if candidate.is_symlink():
        raise PMError(f'{label}不能是符号链接')
    try:
        resolved = candidate.resolve()
        resolved.relative_to((repo / META_ROOT).resolve())
    except (ValueError, OSError):
        raise PMError(f'{label}必须位于仓库 .project-memory 内：{value}')
    if must_exist and not resolved.is_file():
        raise PMError(f'{label}不存在：{value}')
    return resolved


def _load_execution_record(repo: Path, ref: str, label: str) -> tuple[dict, Path]:
    path = _resolve_meta_file(repo, ref, label)
    try:
        record = json.loads(path.read_text(encoding='utf-8'))
    except Exception as exc:  # noqa: BLE001 - malformed records are untrusted
        raise PMError(f'{label}不是合法 JSON：{exc}')
    if not isinstance(record, dict):
        raise PMError(f'{label}必须是 JSON 对象')
    return record, path


def _read_signed_source(repo: Path, ref: str, label: str,
                        source_files: dict[str, bytes] | None) -> tuple[dict, str, str]:
    path = _resolve_meta_file(repo, ref, label, must_exist=source_files is None)
    relative = _relative_evidence_path(repo, path).as_posix()
    try:
        raw = _snapshot_io_path(path).read_bytes() if source_files is None else source_files[relative]
        record = json.loads(raw.decode('utf-8'))
    except (KeyError, OSError, ValueError) as exc:
        raise PMError(f'{label}缺失或无法解析：{relative}') from exc
    if not isinstance(record, dict):
        raise PMError(f'{label}必须是 JSON 对象')
    return record, relative, _sha256_bytes(raw)


def _provenance_reject(kind: str, reason: str) -> dict:
    return {'authenticated': False, 'kind': kind, 'reason': reason}


def signed_attestation_path(repo: Path, receipt_id: str) -> Path:
    if not isinstance(receipt_id, str) or not RECEIPT_ID.fullmatch(receipt_id):
        raise PMError('执行收据 ID 格式不合法')
    return ensure_inside_repo(repo, _meta(repo, 'execution-attestations') / f'{receipt_id}.json',
                              '执行签名记录')


def _attestation_isolation_problem(record: dict) -> str | None:
    mode = record.get('launcher_mode')
    if mode not in (trusted_exec.MODE, linux_exec.MODE):
        return 'attestation.launcher_mode 不是支持的隔离启动器'
    isolation = record.get('isolation') if isinstance(record.get('isolation'), dict) else {}
    try:
        uid = int(isolation.get('uid'))
        levels = int(isolation.get('pid_ns_levels') or 0)
        env_count = int(isolation.get('env_count') or 0)
    except (TypeError, ValueError):
        return 'attestation 的隔离事实不是整数'
    if uid != 0:
        return 'attestation 没有证明命名空间内 uid=0'
    if levels < 1:
        return 'attestation 没有证明 PID namespace'
    if mode == linux_exec.MODE and isolation.get('pid') != 1:
        return 'Linux attestation 没有证明 PID namespace init'
    if env_count < 1:
        return 'attestation 没有证明环境 allowlist'
    return None


def _verify_execution_attestation(repo: Path, receipt: dict, target_commit: str,
                                  ref: str, recorded_sha256, source_files: dict[str, bytes] | None) -> dict:
    try:
        record, relative, digest = _read_signed_source(repo, ref, '执行 attestation', source_files)
    except PMError as exc:
        return _provenance_reject('attestation', f'来源不可信：{exc}')
    if record.get('kind') != authority.EXECUTION_ATTESTATION_KIND:
        return _provenance_reject('attestation', '来源不可信：kind 不是 execution_attestation')
    if record.get('schema_version') != authority.EXECUTION_RECORD_SCHEMA:
        return _provenance_reject('attestation', '来源不可信：attestation schema_version 不受支持')
    if recorded_sha256 and digest != recorded_sha256:
        return _provenance_reject('attestation', '来源不可信：attestation 内容哈希与收据不一致')
    status = authority.verify_execution_attestation_authority(repo, record)
    if not status['trusted']:
        return _provenance_reject(
            'attestation', f'来源不可信：attestation 签名未通过（{status["status"]}：{status["reason"]}）')
    problem = _attestation_isolation_problem(record)
    if problem:
        return _provenance_reject('attestation', f'来源不可信：{problem}')
    isolation = receipt.get('isolation')
    receipt_mode = isolation.get('mode') if isinstance(isolation, dict) else None
    launcher_mode = record.get('launcher_mode')
    if linux_exec.MODE in (receipt_mode, launcher_mode) and receipt_mode != launcher_mode:
        return _provenance_reject('attestation', '来源不可信：Linux 隔离启动器与收据模式不一致')
    command_sha = _sha256_bytes(str(receipt.get('command') or '').encode('utf-8'))
    bindings = {
        'receipt_id': receipt.get('receipt_id'),
        'receipt_sha256': _canonical_receipt_digest(receipt),
        'commit_sha': target_commit,
        'tree_sha': receipt.get('tree_sha'),
        'snapshot_id': receipt.get('snapshot_id'),
        'snapshot_sha256': receipt.get('snapshot_sha256'),
        'command_sha256': command_sha,
    }
    for key, want in bindings.items():
        if not want or record.get(key) != want:
            return _provenance_reject(
                'attestation',
                f'来源不可信：attestation.{key} 与实时收据/目标提交不一致')
    return {'authenticated': True, 'kind': 'attestation',
            'reason': '执行 attestation 签名有效且与收据/提交绑定',
            'path': relative,
            'signed_payload_sha256': status.get('signed_payload_sha256')}


def _verify_execution_exception(repo: Path, receipt: dict, target_commit: str,
                                goal_id: str, criterion_id: str, ref: str,
                                recorded_sha256, source_files: dict[str, bytes] | None) -> dict:
    try:
        record, relative, digest = _read_signed_source(repo, ref, '人类例外', source_files)
    except PMError as exc:
        return _provenance_reject('exception', f'人类例外缺失：{exc}')
    if record.get('kind') != authority.EXECUTION_EXCEPTION_KIND:
        return _provenance_reject('exception', '人类例外缺失：kind 不是 execution_exception')
    if record.get('schema_version') != authority.EXECUTION_RECORD_SCHEMA:
        return _provenance_reject('exception', '人类例外缺失：schema_version 不受支持')
    if recorded_sha256 and digest != recorded_sha256:
        return _provenance_reject('exception', '人类例外缺失：例外内容哈希与收据不一致')
    status = authority.verify_execution_exception_authority(repo, record)
    if not status['trusted']:
        return _provenance_reject(
            'exception', f'人类例外缺失：例外签名未通过（{status["status"]}：{status["reason"]}）')
    for field in ('reason', 'scope', 'issued_by'):
        if not str(record.get(field) or '').strip():
            return _provenance_reject('exception', f'人类例外缺失：例外缺少 {field}')
    if record.get('goal_id') != goal_id:
        return _provenance_reject('exception', '人类例外缺失：例外不属于当前 Goal')
    allowed = record.get('criterion_ids')
    if not isinstance(allowed, list) or criterion_id not in allowed:
        return _provenance_reject('exception', '人类例外缺失：例外范围不覆盖当前 criterion')
    bindings = {
        'receipt_id': receipt.get('receipt_id'),
        'receipt_sha256': _canonical_receipt_digest(receipt),
        'commit_sha': target_commit,
    }
    for key, want in bindings.items():
        if not want or record.get(key) != want:
            return _provenance_reject(
                'exception', f'人类例外缺失：exception.{key} 与实时收据/目标提交不一致')
    return {'authenticated': True, 'kind': 'exception',
            'reason': '人类签名的执行例外有效且与收据/提交/范围绑定',
            'path': relative,
            'signed_payload_sha256': status.get('signed_payload_sha256')}


def verify_execution_provenance(repo: Path, receipt: dict, target_commit: str, *,
                                goal_id: str = '', criterion_id: str = '',
                                source_files: dict[str, bytes] | None = None) -> dict:
    """Authorize execution provenance independently of receipt content integrity."""
    repo = Path(repo).resolve()
    receipt = receipt if isinstance(receipt, dict) else {}
    attestation_ref = str(receipt.get('execution_attestation_path') or '').strip()
    exception_ref = str(receipt.get('execution_exception_path') or '').strip()
    if attestation_ref:
        return _verify_execution_attestation(
            repo, receipt, target_commit, attestation_ref,
            receipt.get('execution_attestation_sha256'), source_files)
    if exception_ref:
        return _verify_execution_exception(
            repo, receipt, target_commit, goal_id, criterion_id, exception_ref,
            receipt.get('execution_exception_sha256'), source_files)
    if receipt.get('trust') == 'isolated_local_attestation':
        try:
            path = signed_attestation_path(repo, receipt.get('receipt_id'))
        except PMError as exc:
            return _provenance_reject('attestation', str(exc))
        if source_files is not None or path.exists() or path.is_symlink():
            return _verify_execution_attestation(repo, receipt, target_commit, str(path), None, source_files)
        return _provenance_reject(None, '隔离收据等待受保护签名。授权方可用 execution-attestation request 准备签名载荷。')
    return _provenance_reject(
        None, '人类例外缺失：收据没有可验证的执行 attestation，也没有人类签名例外')


_SENSITIVE_ENV = ('TOKEN', 'SECRET', 'PASSWORD', 'PASSWD', 'API_KEY', 'APIKEY',
                  'CREDENTIAL', 'QODER', 'GITHUB', 'GH_', 'OPENAI', 'ANTHROPIC',
                  'DEEPSEEK', 'HF_', 'AWS_', 'AZURE', 'SSH_AUTH_SOCK', 'KRB5',
                  'PROJECT_MEMORY_TRUST_ANCHOR', 'PROJECT_MEMORY_OPENSSL',
                  'PROJECT_MEMORY_APPROVAL_ANCHOR', 'PROJECT_MEMORY_EXECUTION_ANCHOR')


def _sensitive_env_name(name: str) -> bool:
    upper = str(name).upper()
    return any(token in upper for token in _SENSITIVE_ENV)


_PYTHON_PATH_VARS = ('PYTHONPATH', 'PYTHONHOME', 'PYTHONSTARTUP', 'PYTHONUSERBASE',
                     'PYTHONSAFEPATH', 'PYTHONNOUSERSITE')


def _local_env(tree_dir: Path, extra_env: dict | None) -> dict:
    """Host environment minus credential-like names; extra_env is validated."""
    env = {}
    for key, value in os.environ.items():
        if key in _PYTHON_PATH_VARS or _sensitive_env_name(key):
            continue
        env[key] = value
    env.update({'PYTHONPATH': str(tree_dir), 'PYTHONDONTWRITEBYTECODE': '1',
                'PYTHONSAFEPATH': '1', 'PYTHONNOUSERSITE': '1',
                'PROJECT_MEMORY_EXECUTION_MODE': 'local_untrusted'})
    if extra_env:
        for key, value in extra_env.items():
            name = str(key)
            if name in _PYTHON_PATH_VARS or _sensitive_env_name(name):
                raise PMError(f'本地执行不允许注入敏感或路径劫持变量：{name}')
            env[name] = str(value)
    return env


def trusted_backend_status(backend: str = 'auto', wsl_distro: str | None = None) -> tuple[str, bool, str]:
    if backend not in ('auto', 'linux', 'wsl'):
        raise PMError('可信执行后端必须是 auto、linux 或 wsl')
    if backend == 'linux' and wsl_distro:
        raise PMError('Linux 本机执行后端不能指定 --wsl-distro')
    native_linux = (backend == 'linux' or
                    (backend == 'auto' and sys.platform == 'linux' and not wsl_distro
                     and not trusted_exec._native_wsl_distro()))
    available, reason = linux_exec.available() if native_linux else trusted_exec.wsl_available(wsl_distro)
    return ('linux' if native_linux else 'wsl'), available, reason


def run_command(repo: Path, command, commit_sha: str | None = None, *,
                executed_by: str = 'unknown-agent', timeout: int = 900,
                extra_env: dict | None = None, mode: str = 'local',
                wsl_distro: str | None = None, subject: str | None = None,
                changed_at: str | None = None, trusted_backend: str = 'auto') -> dict:
    """Execute a command inside a fresh commit snapshot and persist a receipt.

    ``mode='trusted'`` requires an available namespace backend. ``mode='local'`` stays available for normal
    development but its receipt is explicitly labelled untrusted.
    """
    executed_by = str(executed_by or '').strip() or 'unknown-agent'
    if mode not in ('local', 'trusted'):
        raise PMError("执行模式必须是 local 或 trusted")
    if isinstance(command, (list, tuple)):
        argv = [str(part) for part in command]
        if not argv:
            raise PMError('执行命令不能为空')
        shell = False
        command_text = shlex.join(argv) if mode == 'trusted' else ' '.join(argv)
    else:
        command_text = str(command or '').strip()
        if not command_text:
            raise PMError('执行命令不能为空')
        argv = command_text
        shell = True
    if not isinstance(timeout, int) or timeout <= 0:
        raise PMError('timeout 必须是正整数秒')
    if mode == 'trusted' and extra_env:
        raise PMError('可信执行不接受 extra_env：环境变量只能来自启动器 allowlist')
    if trusted_backend not in ('auto', 'linux', 'wsl') or (mode != 'trusted' and trusted_backend != 'auto'):
        raise PMError('--trusted-backend 只能用于 --trusted 执行')
    native_linux = False
    if mode == 'trusted':
        # Check the launcher before writing anything: a blocked run must not
        # leave snapshots or logs behind that look like partial evidence.
        selected, available, reason = trusted_backend_status(trusted_backend, wsl_distro)
        native_linux = selected == 'linux'
        if not available:
            raise PMError(f'可信执行不可用（fail-closed，不回退普通子进程）：{reason}')
    for name, label in (('snapshots', '快照目录'), ('logs', '日志目录'), ('receipts', '收据目录')):
        ensure_inside_repo(repo, _meta(repo, name), label)
    commit, tree = resolve_commit(repo, commit_sha)
    now = datetime.now(timezone.utc)
    if changed_at is None:
        change_started = _commit_change_start(repo, commit)
        change_time_source = 'commit'
        if change_started > now:
            raise PMError('提交的 committer timestamp 晚于当前时间；请用 --changed-at 明确改动起点')
    else:
        change_started = normalize_change_start(changed_at, now)
        change_time_source = 'explicit'
    identity = repo_identity(repo)
    snapshot = create_snapshot(repo, commit)
    tree_dir = _meta(repo, 'snapshots') / snapshot['snapshot_id'] / 'tree'
    receipt_id = 'EXE-' + _sha256_bytes(
        f'{commit}\x1f{tree}\x1f{command_text}\x1f{time.time_ns()}\x1f{secrets.token_hex(8)}'
        .encode('utf-8'))[:20]
    log_dir = _meta(repo, 'logs')
    receipt_dir = _meta(repo, 'receipts')
    log_dir.mkdir(parents=True, exist_ok=True)
    receipt_dir.mkdir(parents=True, exist_ok=True)
    started = _now()
    attestation = None
    attestation_path = None
    command_timer = time.perf_counter()
    if mode == 'trusted':
        if native_linux:
            trusted = linux_exec.run_trusted(repo, tree_dir, receipt_id, command_text, timeout=timeout)
        else:
            trusted = trusted_exec.run_trusted(
                repo, tree_dir, receipt_id, command_text, timeout=timeout,
                distro=wsl_distro, extra_env=extra_env)
        stdout, stderr, exit_code = trusted['stdout'], trusted['stderr'], trusted['exit_code']
        attestation = trusted['attestation']
        attestation_path = trusted['attestation_path']
    else:
        env = _local_env(tree_dir, extra_env)
        try:
            popen_options = {}
            if os.name == 'nt':
                popen_options['creationflags'] = subprocess.CREATE_NEW_PROCESS_GROUP
            else:
                popen_options['start_new_session'] = True
            process = subprocess.Popen(argv, cwd=str(tree_dir), env=env, shell=shell,
                                       stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                       text=True, encoding='utf-8', errors='replace',
                                       **popen_options)
            try:
                stdout, stderr = process.communicate(timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                if os.name == 'nt':
                    subprocess.run(['taskkill', '/PID', str(process.pid), '/T', '/F'],
                                   capture_output=True)
                else:
                    os.killpg(process.pid, signal.SIGKILL)
                try:
                    stdout, stderr = process.communicate(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    stdout, stderr = process.communicate()
                stdout = stdout or (exc.output if isinstance(exc.output, str) else '')
                stderr = stderr or (exc.stderr if isinstance(exc.stderr, str) else '')
                stderr += f'\n[timeout after {timeout}s]'
                exit_code = 124
            else:
                stdout, stderr, exit_code = stdout or '', stderr or '', process.returncode
        except OSError as exc:
            raise PMError(f'无法执行命令：{exc}') from exc
    command_duration = time.perf_counter() - command_timer
    finished_clock = datetime.now(timezone.utc)
    finished = finished_clock.isoformat(timespec='seconds')
    log_path = log_dir / f'{receipt_id}.log'
    cwd_label = f'{tree_dir} (local, no isolation)' if mode == 'local' else '/opt/root (wsl2 namespace)'
    if native_linux:
        cwd_label = '/work (Linux namespace)'
    body = (f'$ {command_text}\n[cwd={cwd_label}]\n'
            f'--- stdout ---\n{stdout}\n--- stderr ---\n{stderr}\n'
            f'[exit_code={exit_code}]\n')
    log_path.write_text(body, encoding='utf-8')
    log_rel = log_path.relative_to(repo).as_posix()
    if mode == 'trusted':
        backend = linux_exec if native_linux else trusted_exec
        isolation = {'mode': backend.MODE, 'os_isolation': True, 'sandbox': backend.MODE}
        if native_linux:
            isolation['snapshot_path'] = attestation['snapshot']
        else:
            isolation['distro'] = attestation.get('distro') if attestation else wsl_distro
            isolation['snapshot_wsl'] = attestation.get('snapshot') if attestation else None
        provenance = {
            'kind': 'trusted_launcher', 'launcher': backend.__name__,
            'attested': True, 'trusted': False,
            'reason': ('隔离由启动器 attestation 记录，但 attestation 位于仓库内，'
                       '没有外部签名来源；不能证明收据未被同权限 Agent 改写'),
        }
        trust_label = 'isolated_local_attestation'
    else:
        isolation = {'mode': 'none', 'os_isolation': False,
                     'sandbox': 'plain-child-process', 'workspace': 'immutable-snapshot',
                     'python_env': {'path_source': 'snapshot-only', 'safepath': True,
                                    'nousersite': True,
                                    'stripped': list(_PYTHON_PATH_VARS)}}
        provenance = {
            'kind': 'local_untrusted', 'launcher': 'project_memory.execution',
            'attested': False, 'trusted': False,
            'reason': '普通子进程；宿主文件系统与网络可见，收据只能证明内容未被后续修改',
        }
        trust_label = 'local_untrusted'
    receipt = {
        'schema_version': RECEIPT_SCHEMA, 'kind': RECEIPT_KIND,
        'receipt_id': receipt_id, 'repo_id': identity['id'],
        'repo_identity': {'schema': identity['schema'], 'kind': identity['kind'],
                          'remote': identity['remote'],
                          'root_commits': identity['root_commits']},
        'commit_sha': commit, 'tree_sha': tree,
        'snapshot_id': snapshot['snapshot_id'],
        'snapshot_sha256': snapshot['snapshot_sha256'],
        'command': command_text, 'exit_code': exit_code,
        'log_path': log_rel, 'log_sha256': _sha256_file(log_path),
        'log_bytes': log_path.stat().st_size,
        'started_at': started, 'finished_at': finished,
        'timing': make_timing(change_started, change_time_source, finished_clock, command_duration),
        'executed_by': executed_by, 'subject': str(subject or ''),
        'executor': {'name': 'project-memory', 'mode': mode,
                     'python': platform.python_version(), 'platform': platform.platform()},
        'isolation': isolation,
        'execution_provenance': provenance,
        'trust': trust_label,
        'caveat': ('收据只证明该命令在这个快照内以该退出码执行过；'
                   '不证明测试语义覆盖了任何业务标准，也不证明来源可信。'),
    }
    if mode == 'trusted':
        receipt['attestation_path'] = attestation_path
        if attestation_path:
            receipt['attestation_sha256'] = _sha256_file(repo / attestation_path)
    receipt['content_sha256'] = _canonical_receipt_digest(receipt)
    path = _receipt_path(repo, receipt_id)
    temp = path.with_suffix('.json.tmp')
    temp.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding='utf-8')
    temp.replace(path)
    return {'receipt': receipt, 'path': path.relative_to(repo).as_posix(),
            'log': log_rel, 'snapshot': snapshot,
            'mode': mode, 'isolation': isolation,
            'attestation': attestation}
