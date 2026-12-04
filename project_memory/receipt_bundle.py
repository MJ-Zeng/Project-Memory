"""Move an execution receipt and its exact evidence between repository checkouts."""
from __future__ import annotations

import hashlib
import json
import re
import shutil
import subprocess
import tempfile
from pathlib import Path

from .common import PMError, _rename_with_retry, ensure_inside_repo, json_text, link_kind, record_lock, safe_json, write_new
from .execution import (RECEIPT_ID, RECEIPT_SCHEMA, _sanitize_rel, _snapshot_io_path, _tree_digest,
                        load_receipt, receipt_snapshot_tree, signed_attestation_path, verify_receipt)

BUNDLE_FILE = 'receipt-bundle.json'
WINDOWS_DEVICE = re.compile(r'(?:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\..*)?', re.I)


def _physical_path(root: Path, relative: str) -> Path:
    path = ensure_inside_repo(root, root / relative, '收据证据路径')
    current = root
    for part in Path(relative).parts:
        if WINDOWS_DEVICE.fullmatch(part) or part.endswith(('.', ' ')):
            raise PMError(f'收据包包含不可移交的文件名：{relative}')
        current = current / part
        if link_kind(current):
            raise PMError(f'收据证据路径包含链接：{relative}')
    return path


def _portable_source_path(storage: Path, receipt: dict) -> str:
    source = receipt.get('execution_attestation_path')
    directory = 'attestations'
    if not source:
        source = receipt.get('execution_exception_path')
        directory = 'exceptions'
    if source:
        pattern = rf'\.project-memory/{directory}/[A-Za-z0-9][A-Za-z0-9_.-]{{0,100}}\.json'
        if not isinstance(source, str) or not re.fullmatch(pattern, source):
            raise PMError('分离签名记录不在可移交的签名目录')
    else:
        source = signed_attestation_path(storage, receipt.get('receipt_id')).relative_to(storage).as_posix()
    return source


def _portable_files(storage: Path, receipt: dict) -> list[str]:
    receipt_id = receipt.get('receipt_id')
    if (not isinstance(receipt_id, str) or not RECEIPT_ID.fullmatch(receipt_id)
            or receipt.get('schema_version') != RECEIPT_SCHEMA):
        raise PMError('收据包需要当前版本的执行收据和完整收据 ID')
    log = f'.project-memory/logs/{receipt_id}.log'
    if receipt.get('log_path') != log:
        raise PMError('收据日志不在本收据的可移交路径')
    paths = [f'.project-memory/receipts/{receipt_id}.json', log]
    isolation = receipt.get('attestation_path')
    if isolation:
        if isolation != f'.project-memory/attest/{receipt_id}/attest.json':
            raise PMError('隔离记录不在本收据的可移交路径')
        paths.append(isolation)
    source = _portable_source_path(storage, receipt)
    if _physical_path(storage, source).exists():
        paths.append(source)
    return paths


def _snapshot_files(tree: Path) -> list[Path]:
    tree = _snapshot_io_path(tree)
    if link_kind(tree) or not tree.is_dir():
        raise PMError('收据快照目录缺失或包含链接')
    paths = []
    pending = [tree]
    while pending:
        for path in pending.pop().iterdir():
            if (link_kind(path) or re.search(r'[<>:"\\|?*\x00-\x1f]', path.name)
                    or WINDOWS_DEVICE.fullmatch(path.name) or path.name.endswith(('.', ' '))):
                raise PMError(f'收据快照内有链接或不可移交的文件名：{path.relative_to(tree)}')
            if path.is_dir():
                pending.append(path)
            elif path.is_file():
                paths.append(path.relative_to(tree))
            else:
                raise PMError(f'收据快照内有非常规文件：{path.relative_to(tree)}')
    return paths


def _copy_snapshot(source: Path, destination: Path, paths: list[Path]) -> None:
    source, destination = _snapshot_io_path(source), _snapshot_io_path(destination)
    destination.mkdir(parents=True)
    for relative in paths:
        out = destination / relative
        out.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / relative, out)


def _checked_bundle(repo: Path, storage: Path, receipt_id: str) -> tuple[dict, list[str], Path, list[Path]]:
    reference = f'.project-memory/receipts/{receipt_id}.json'
    _physical_path(storage, reference)
    receipt, _ = load_receipt(storage, receipt_id)
    if receipt.get('receipt_id') != receipt_id:
        raise PMError('收据内容与收据包 ID 不一致')
    files = _portable_files(storage, receipt)
    for relative in files:
        if not _physical_path(storage, relative).is_file():
            raise PMError(f'收据证据文件缺失：{relative}')
    tree = receipt_snapshot_tree(storage, receipt)
    tree = _physical_path(storage, tree.relative_to(storage).as_posix())
    paths = _snapshot_files(tree)
    checked = verify_receipt(repo, receipt_id, expected={'receipt_id': receipt_id}, evidence_root=storage)
    if not checked['valid']:
        raise PMError('执行收据不能移交：' + '、'.join(checked['problems']))
    # Restrict transfer to the commit's filenames. Older digests normalized
    # leading dots, so names that would be ambiguous must not authorize a move.
    git = subprocess.run(['git', '-C', str(repo), 'ls-tree', '-r', '-z', '--name-only', receipt['commit_sha']],
                         capture_output=True, check=False)
    if git.returncode != 0:
        raise PMError('无法核对收据快照在 Git 提交中的文件名')
    tracked = {name for name in git.stdout.decode('utf-8', errors='surrogateescape').split('\0') if name}
    if not {path.as_posix() for path in paths}.issubset(tracked):
        raise PMError('收据快照包含提交之外的路径')
    if len({_sanitize_rel(name) for name in tracked}) != len(tracked) and _tree_digest(tree)[0] != receipt['snapshot_sha256']:
        raise PMError('旧版快照摘要对应的 Git 文件名存在歧义，请重新执行生成新收据')
    return receipt, files, tree, paths


def receipt_export(repo: Path, receipt_id: str, output: Path) -> dict:
    if not RECEIPT_ID.fullmatch(receipt_id):
        raise PMError('--receipt 必须是完整的执行收据 ID')
    repo, output = repo.resolve(), output.absolute()
    destination = _snapshot_io_path(output)
    if destination.exists() or link_kind(destination):
        raise PMError(f'收据包目录已存在，拒绝覆盖：{output}')
    destination.parent.mkdir(parents=True, exist_ok=True)
    # Validate in a sibling staging directory before publishing the whole bundle.
    with tempfile.TemporaryDirectory(prefix='.pm-receipt-', dir=destination.parent) as temporary:
        staging = Path(temporary) / 'bundle'
        marker, commit = _write_receipt_bundle(repo, receipt_id, staging)
        if destination.exists() or link_kind(destination):
            raise PMError(f'收据包目录已存在，拒绝覆盖：{output}')
        try:
            _rename_with_retry(staging, destination)
        except OSError as exc:
            raise PMError(f'无法发布收据包：{exc}') from exc
    return {**marker, 'path': str(output), 'commit_sha': commit}


def _write_receipt_bundle(repo: Path, receipt_id: str, staging: Path) -> tuple[dict, str]:
    receipt, files, tree, paths = _checked_bundle(repo, repo, receipt_id)
    bundle_tree = staging / '.project-memory/receipt-snapshots' / receipt_id / 'tree'
    _copy_snapshot(tree, bundle_tree, paths)
    for relative in files:
        destination = staging / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(_physical_path(repo, relative), destination)
    copied, _, _, _ = _checked_bundle(repo, staging, receipt_id)
    if copied['content_sha256'] != receipt['content_sha256']:
        raise PMError('收据在导出期间发生变化，请重试')
    marker = {'kind': 'execution_receipt_bundle', 'schema_version': '1.0',
              'receipt_id': receipt_id, 'receipt_sha256': receipt['content_sha256'],
              'files': {relative: hashlib.sha256((staging / relative).read_bytes()).hexdigest()
                        for relative in files}}
    write_new(staging / BUNDLE_FILE, json_text(marker))
    return marker, receipt['commit_sha']


def _read_receipt_bundle(repo: Path, bundle: Path) -> tuple[dict, dict[str, bytes], Path, list[Path]]:
    marker_path = _physical_path(bundle, BUNDLE_FILE)
    if not marker_path.is_file():
        raise PMError('缺少收据包清单')
    marker = safe_json(marker_path)
    if (not isinstance(marker, dict) or marker.get('kind') != 'execution_receipt_bundle'
            or marker.get('schema_version') != '1.0' or not isinstance(marker.get('receipt_id'), str)
            or not RECEIPT_ID.fullmatch(marker['receipt_id'])):
        raise PMError('收据包清单无效')
    receipt_id = marker['receipt_id']
    receipt, files, tree, paths = _checked_bundle(repo, bundle, receipt_id)
    digest = receipt['content_sha256']
    if marker.get('receipt_sha256') != digest:
        raise PMError('收据包清单摘要与收据不一致')
    metadata = {relative: _physical_path(bundle, relative).read_bytes() for relative in files}
    try:
        captured_receipt = json.loads(metadata[files[0]])
    except (UnicodeError, ValueError) as exc:
        raise PMError('收据包内容在导入期间发生变化，请重试') from exc
    if (marker.get('files') != {relative: hashlib.sha256(content).hexdigest()
                               for relative, content in metadata.items()}
            or hashlib.sha256(metadata[files[1]]).hexdigest() != receipt.get('log_sha256')
            or captured_receipt != receipt
            or (receipt.get('attestation_path') and hashlib.sha256(metadata[receipt['attestation_path']]).hexdigest()
                != receipt.get('attestation_sha256'))):
        raise PMError('收据包文件不完整或内容不一致')
    return receipt, metadata, tree, paths


def receipt_import(repo: Path, bundle: Path) -> dict:
    repo, bundle = repo.resolve(), _snapshot_io_path(bundle.resolve())
    return _import_receipt(repo, _read_receipt_bundle(repo, bundle))


def _import_receipt(repo: Path, checked: tuple[dict, dict[str, bytes], Path, list[Path]]) -> dict:
    receipt, metadata, tree, paths = checked
    receipt_id = receipt['receipt_id']
    digest = receipt['content_sha256']
    receipt_file = f'.project-memory/receipts/{receipt_id}.json'
    # Keep imported snapshots out of test-run's executable Git snapshot cache.
    imported = _physical_path(repo, f'.project-memory/receipt-snapshots/{receipt_id}')
    destination_receipt = _physical_path(repo, receipt_file)
    with record_lock(destination_receipt, label='收据导入'):
        destinations = []
        for relative, content in metadata.items():
            destination = _physical_path(repo, relative)
            if destination.exists() and (not destination.is_file() or destination.read_bytes() != content):
                raise PMError(f'目标已有不同内容的证据文件，拒绝覆盖：{relative}')
            destinations.append((destination, content))
        imported_tree = imported / 'tree'
        snapshot_created = not imported.exists()
        if not snapshot_created:
            existing = _physical_path(repo, imported_tree.relative_to(repo).as_posix())
            _snapshot_files(existing)
            if _tree_digest(existing, expected=receipt['snapshot_sha256'])[0] != receipt['snapshot_sha256']:
                raise PMError('目标已有不同内容的收据快照')
        else:
            imported.parent.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(prefix='.pm-proof-', dir=imported.parent) as temporary:
                staged = Path(temporary) / 'snapshot'
                _copy_snapshot(tree, staged / 'tree', paths)
                if _tree_digest(staged / 'tree', expected=receipt['snapshot_sha256'])[0] != receipt['snapshot_sha256']:
                    raise PMError('收据快照在导入期间发生变化，请重试')
                try:
                    _rename_with_retry(_snapshot_io_path(staged), _snapshot_io_path(imported))
                except OSError as exc:
                    raise PMError(f'无法发布导入的收据快照：{exc}', code='RECEIPT_SNAPSHOT_PUBLISH_FAILED',
                                  next_command='关闭正在使用收据目录的程序后，重试导入') from exc
        # Publish the receipt only after all other required evidence is available.
        created = []
        for destination, content in [*destinations[1:], destinations[0]]:
            if write_new(destination, content):
                created.append(destination.relative_to(repo).as_posix())
            elif not destination.is_file() or destination.read_bytes() != content:
                raise PMError(f'目标证据文件在导入期间发生冲突：{destination.relative_to(repo)}')
    return {'kind': 'execution_receipt_import_result', 'schema_version': '1.0',
            'receipt_id': receipt_id, 'receipt_sha256': digest,
            'commit_sha': receipt['commit_sha'], 'path': receipt_file, 'created': created,
            'snapshot_created': snapshot_created}
