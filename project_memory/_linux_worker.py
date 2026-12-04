"""Small, standard-library-only command runner inside the Linux sandbox."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import sys

ENVIRONMENT = {
    'PATH': '/usr/bin:/bin',
    'HOME': '/home/project-memory',
    'TMPDIR': '/tmp',
    'LANG': 'C.UTF-8',
    'LC_ALL': 'C.UTF-8',
    'PYTHONPATH': '/work',
    'PYTHONDONTWRITEBYTECODE': '1',
    'PWD': '/work',
}


def isolation_facts(canary: str) -> dict:
    fields = dict(line.split(':', 1) for line in Path('/proc/self/status').read_text().splitlines() if ':' in line)
    levels = len(fields.get('NSpid', '').split())
    interfaces = [line.split(':', 1)[0].strip() for line in Path('/proc/net/dev').read_text().splitlines()[2:]]
    routes = [line.split() for line in Path('/proc/net/route').read_text().splitlines()[1:]]
    if os.getuid() != 0 or os.getpid() != 1 or not levels:
        raise RuntimeError('缺少 user 或 PID namespace')
    if int(fields.get('CapEff', '1').strip(), 16) != 0:
        raise RuntimeError('执行进程仍有有效能力')
    if any(name != 'lo' for name in interfaces) or any(
            len(route) > 1 and route[1] == '00000000' for route in routes):
        raise RuntimeError('网络 namespace 仍有外部接口或默认路由')
    if (dict(os.environ) != ENVIRONMENT or Path.cwd() != Path('/work')
            or any(Path(path).exists() for path in ('/run', '/mnt', '/var', '/root', '/sys'))
            or (canary and Path(canary).exists())):
        raise RuntimeError('执行环境仍可见宿主路径或额外环境变量')
    return {'uid': os.getuid(), 'pid': os.getpid(), 'pid_ns_levels': levels, 'env_count': len(os.environ)}


def main(argv: list[str]) -> None:
    canary = argv[0] if argv else ''
    result = {'isolation': isolation_facts(canary)}
    if argv:
        timeout, command = argv[1:]
        child = subprocess.run(['/usr/bin/timeout', '--kill-after=2s', timeout, '/bin/sh', '-c', command],
                               env=ENVIRONMENT, stdin=subprocess.DEVNULL, capture_output=True,
                               text=True, encoding='utf-8', errors='replace')
        exit_code = child.returncode if child.returncode >= 0 else 128 - child.returncode
        result.update(exit_code=exit_code, stdout=child.stdout, stderr=child.stderr)
    print(json.dumps(result, ensure_ascii=False))


if __name__ == '__main__':
    main(sys.argv[1:])
