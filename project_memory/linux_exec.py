"""Linux local execution through a minimal Bubblewrap namespace."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

from ._linux_worker import ENVIRONMENT
from .common import PMError, ensure_inside_repo, json_text, utc_now, write_new

MODE = 'linux-user-mount-pid-net-namespace'
DISABLE_ENV = 'PROJECT_MEMORY_DISABLE_LINUX'


def _sandbox_command(work: Path | None) -> list[str]:
    if sys.platform != 'linux':
        raise PMError('Linux 隔离执行需要 Linux 主机')
    if os.environ.get(DISABLE_ENV) == '1':
        raise PMError('已通过 PROJECT_MEMORY_DISABLE_LINUX=1 禁用本机隔离执行')
    bwrap = next((path for path in ('/usr/bin/bwrap', '/bin/bwrap') if Path(path).is_file()), None)
    if bwrap is None:
        raise PMError('未找到系统 Bubblewrap（bwrap）。请在 Linux 执行器安装 bubblewrap。')
    worker = Path(__file__).with_name('_linux_worker.py').resolve()
    args = [bwrap, '--unshare-user', '--uid', '0', '--gid', '0', '--unshare-pid', '--as-pid-1',
            '--unshare-net', '--unshare-ipc', '--unshare-uts', '--disable-userns',
            '--new-session', '--die-with-parent', '--cap-drop', 'ALL', '--clearenv',
            '--ro-bind', '/usr', '/usr']
    for name in ('bin', 'sbin', 'lib', 'lib32', 'lib64', 'libx32'):
        path = Path('/') / name
        if path.is_symlink() and path.resolve().is_relative_to('/usr'):
            args.extend(('--symlink', path.resolve().as_posix(), path.as_posix()))
        elif path.is_dir():
            args.extend(('--ro-bind', path.as_posix(), path.as_posix()))
    for path in ('/usr/local', '/usr/src', '/usr/lib/wsl'):
        if Path(path).is_dir():
            args.extend(('--tmpfs', path))
    args.extend(('--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp',
                 '--dir', '/home/project-memory', '--ro-bind', str(worker), '/pm-worker.py'))
    if work is None:
        args.extend(('--dir', '/work'))
    else:
        args.extend(('--bind', str(work), '/work'))
    for name, value in ENVIRONMENT.items():
        args.extend(('--setenv', name, value))
    args.extend(('--chdir', '/work', '--', '/usr/bin/python3', '-I', '-P', '/pm-worker.py'))
    return args


def _sandbox(work: Path | None, arguments: list[str], timeout: int) -> dict:
    args = _sandbox_command(work)
    try:
        result = subprocess.run([*args, *arguments], stdin=subprocess.DEVNULL, capture_output=True,
                                text=True, encoding='utf-8', errors='replace', timeout=timeout,
                                env={'PATH': '/usr/bin:/bin', 'LANG': 'C.UTF-8', 'LC_ALL': 'C.UTF-8'})
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise PMError(f'Linux 隔离执行未完成：{exc}') from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).strip().splitlines()
        reason = detail[-1][:300] if detail else f'退出码 {result.returncode}'
        raise PMError(f'Linux 隔离执行器启动失败：{reason}')
    try:
        report = json.loads(result.stdout)
    except ValueError as exc:
        raise PMError('Linux 隔离执行器返回了无效结果') from exc
    isolation = report.get('isolation') if isinstance(report, dict) else None
    if (not isinstance(isolation, dict) or isolation.get('uid') != 0 or isolation.get('pid') != 1
            or type(isolation.get('pid_ns_levels')) is not int or isolation['pid_ns_levels'] < 1
            or isolation.get('env_count') != len(ENVIRONMENT)):
        raise PMError('Linux 隔离执行器缺少有效隔离记录')
    return report


def available() -> tuple[bool, str]:
    try:
        _sandbox(None, [], 30)
    except PMError as exc:
        return False, str(exc)
    return True, 'ok'


def run_trusted(repo: Path, snapshot_tree: Path, receipt_id: str, command: str, *, timeout: int) -> dict:
    if len(command.encode('utf-8')) > 60000:
        raise PMError('可信执行命令过长。请写入脚本后执行。')
    with tempfile.TemporaryDirectory(prefix='pm-linux-') as directory:
        work = Path(directory) / 'snapshot'
        try:
            shutil.copytree(snapshot_tree, work, symlinks=True)
        except OSError as exc:
            raise PMError(f'无法复制隔离执行快照：{exc}') from exc
        report = _sandbox(work, [str(repo.resolve()), str(timeout), command], timeout + 20)
    if (type(report.get('exit_code')) is not int
            or not all(isinstance(report.get(field), str) for field in ('stdout', 'stderr'))):
        raise PMError('Linux 隔离执行器缺少完整的命令结果')
    attest = {'ok': True, 'mode': MODE, 'receipt_id': receipt_id,
              'snapshot': snapshot_tree.relative_to(repo).as_posix(), **report['isolation'],
              'command_sha256': hashlib.sha256(command.encode('utf-8')).hexdigest(), 'created_at': utc_now()}
    target = ensure_inside_repo(repo, repo / '.project-memory/attest' / receipt_id / 'attest.json', '执行隔离记录')
    if not write_new(target, json_text(attest)):
        raise PMError('隔离记录已存在')
    return {**report, 'attestation': attest, 'attestation_path': target.relative_to(repo).as_posix()}
