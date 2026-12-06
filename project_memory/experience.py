"""Human-oriented status and setup diagnostics derived from canonical records."""
from __future__ import annotations

import base64
import datetime as dt
import importlib.util
import os
import re
import shlex
import shutil
import subprocess
import sys
import time
from pathlib import Path

from . import __version__, authority, linux_exec, trusted_exec
from .agent_contract import output_stats
from .bootstrap import SKILL_SOURCE, TOOL_ROOT, _tooling_is_git_ignored, sync_tooling
from .common import PMError, ensure_inside_repo, frontmatter, git_sha_optional, json_text, utc_now
from .coordination import (ACTIVE_RUN_STATUSES, _record_verified, _verification_current,
                           iter_defects, iter_goals, iter_runs, iter_verifications)
from .knowledge import audit, load_config
from .timing import timing_report

STATUS_SCHEMA = '1.0'
STATUS_KIND = 'project_status_report'
DOCTOR_SCHEMA = '1.0'
DOCTOR_KIND = 'setup_doctor_report'
GUIDE_SCHEMA = '1.0'
GUIDE_KIND = 'command_guide_report'
CLI_ENTRY_FILES = ('__init__.py', '__main__.py', 'cli.py', 'experience.py')


def _shell_quote(value: str) -> str:
    return subprocess.list2cmdline([value]) if os.name == 'nt' else shlex.quote(value)


def _powershell_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def _windows_needs_encoding(argv: list[str], *, python_env: bool = False,
                           opaque_indexes: tuple[int, ...] = ()) -> bool:
    command_values = [*argv, sys.executable] if python_env else argv
    visible_values = [value for index, value in enumerate(command_values)
                      if index not in opaque_indexes]
    return any(re.search(r'''[%!^&|<>()"'$`\r\n]''', arg) for arg in visible_values)


def _command(argv: list[str], *, python_env: bool = False,
             opaque_indexes: tuple[int, ...] = ()) -> str:
    if os.name != 'nt':
        assignment = f'PROJECT_MEMORY_PYTHON={shlex.quote(sys.executable)} ' if python_env else ''
        return assignment + ' '.join(shlex.quote(arg) for arg in argv)
    encoded_required = _windows_needs_encoding(argv, python_env=python_env,
                                               opaque_indexes=opaque_indexes)
    if not encoded_required and not python_env and _shell_quote(argv[0]) == argv[0]:
        return ' '.join(_shell_quote(arg) for arg in argv)
    prefix = 'powershell.exe -NoLogo -NoProfile -NonInteractive'
    lines = []
    if python_env:
        interpreter = _powershell_literal(sys.executable)
        lines.append(f"[System.Environment]::SetEnvironmentVariable('PROJECT_MEMORY_PYTHON', {interpreter})")
    args = [value if re.fullmatch(r'[A-Za-z0-9_./:=\\-]+', value) else _powershell_literal(value)
            for value in argv]
    lines.append('& ' + ' '.join(args))
    lines.append('exit (Get-Variable LASTEXITCODE -ValueOnly)')
    if not encoded_required:
        script = '; '.join(lines)
        return f'{prefix} -Command "{script}"'
    encoded = base64.b64encode('\n'.join(lines).encode('utf-16le')).decode('ascii')
    return f'{prefix} -EncodedCommand {encoded}'


def _isolated_cli(root: Path, *args: str) -> str:
    code = ('import sys;sys.path.insert(0,sys.argv[1]);from project_memory.cli import main;'
            'raise SystemExit(main(sys.argv[2:]))')
    return _command([sys.executable, '-I', '-P', '-c', code, str(root.resolve()), *args],
                    python_env=True, opaque_indexes=(4,))


def _native_launcher(root: Path) -> Path | None:
    names = ('project-memory.cmd', 'project-memory') if os.name == 'nt' else ('project-memory',)
    if not (root / '_project_memory_launcher.py').is_file():
        return None
    return next((root / 'bin' / name for name in names if (root / 'bin' / name).is_file()), None)


def _distribution_cli(root: Path, *args: str) -> str:
    launcher = _native_launcher(root)
    if launcher is not None:
        if os.name == 'nt' and _windows_needs_encoding(
                [str(launcher.resolve()), *args], python_env=True):
            return _isolated_cli(root, *args)
        return _command([str(launcher.resolve()), *args], python_env=True)
    return _isolated_cli(root, *args)


def _runtime_root_for_cli(repo: Path) -> Path | None:
    """Return an offline Python root when native `project-memory` is unavailable."""
    if shutil.which('project-memory'):
        return None
    vendored = repo / '.project-memory/tooling'
    try:
        # A published release and a development checkout can share the same version.
        # Check the entry files before suggesting the target repository's copy.
        for name in CLI_ENTRY_FILES:
            relative = Path('project_memory') / name
            copy = ensure_inside_repo(repo, vendored / relative, '仓库内工具副本')
            if copy.read_text(encoding='utf-8') != (TOOL_ROOT / relative).read_text(encoding='utf-8'):
                return TOOL_ROOT
    except (OSError, UnicodeError, PMError):
        return TOOL_ROOT
    return vendored


def _cli_command(repo: Path, *args: str) -> str:
    root = _runtime_root_for_cli(repo)
    if root is None:
        return _command(['project-memory', *args])
    if root == TOOL_ROOT:
        return _distribution_cli(TOOL_ROOT, *args)
    return _isolated_cli(root, *args)


def _mcp_server_entry(repo: Path) -> dict:
    target = str(repo.resolve())
    root = _runtime_root_for_cli(repo)
    if root is None:
        command = 'project-memory'
        args = ['mcp', '--repo', target]
    else:
        code = ('import sys;sys.path.insert(0,sys.argv[1]);from project_memory.cli import main;'
                'raise SystemExit(main(sys.argv[2:]))')
        command = sys.executable
        args = ['-I', '-P', '-c', code, str(root.resolve()), 'mcp', '--repo', target]
    return {
        'command': command,
        'args': args,
        'tools': ['project_status', 'project_search', 'verification_timing'],
        'config_json': {'mcpServers': {'project-memory': {'command': command, 'args': args}}},
    }


def _skill_install_check(repo: Path) -> tuple[dict, dict]:
    targets = (('agents', '.agents/skills/project-memory'),
               ('claude', '.claude/skills/project-memory'))
    installed: list[str] = []
    synced: list[str] = []
    drifted: list[dict] = []
    summary = {label: 'missing' for label, _ in targets}
    if not SKILL_SOURCE.is_dir():
        return ({'id': 'skill_install', 'status': 'info',
                 'detail': f'当前运行源缺少内置 Skill 资源目录（{SKILL_SOURCE}），跳过已安装副本比对',
                 'next_command': None}, summary)
    canonical = {
        p.relative_to(SKILL_SOURCE).as_posix(): p.read_bytes()
        for p in sorted(SKILL_SOURCE.rglob('*'))
        if p.is_file() and '__pycache__' not in p.parts and p.suffix != '.pyc'
    }
    for label, rel in targets:
        try:
            target = ensure_inside_repo(repo, repo / rel, 'Skill 安装目录')
        except PMError as exc:
            summary[label] = 'invalid'
            drifted.append({'label': label, 'rel': rel, 'sample': str(exc)})
            installed.append(label)
            continue
        if not target.is_dir():
            continue
        installed.append(label)
        missing = []
        changed = []
        for sub, content in canonical.items():
            candidate = target / sub
            if not candidate.is_file():
                missing.append(sub)
            elif candidate.read_bytes() != content:
                changed.append(sub)
        if missing or changed:
            summary[label] = 'drifted'
            sample = (changed or missing)[0]
            drifted.append({'label': label, 'rel': rel,
                            'missing': len(missing), 'changed': len(changed), 'sample': sample})
        else:
            summary[label] = 'synced'
            synced.append(label)
    if not installed:
        return ({'id': 'skill_install', 'status': 'info',
                 'detail': '未安装仓库级 Skill（.agents / .claude）；Codex/Cursor/Antigravity 用 agents，Claude Code 用 claude，按需运行 init --install both',
                 'next_command': None}, summary)
    if drifted:
        parts = [f'{item["rel"]}（差异如 {item["sample"]}）' for item in drifted]
        return ({'id': 'skill_install', 'status': 'warn',
                 'detail': f'已安装 Skill 与当前 CLI（{__version__}）存在差异：{"、".join(parts)}；'
                           'init / sync-tooling 不会自动覆盖用户定制的 Skill，请人工对比更新',
                 'next_command': None}, summary)
    hint = '' if len(installed) == 2 else '；如需同时兼容另一种客户端可补 init --install both'
    return ({'id': 'skill_install', 'status': 'pass',
             'detail': f'已安装 Skill（{"、".join(synced)}）并与当前 CLI（{__version__}）一致{hint}',
             'next_command': None}, summary)


def _trusted_isolation_check() -> dict:
    if sys.platform == 'darwin':
        return {'id': 'trusted_isolation', 'status': 'info',
                'detail': 'macOS 无原生隔离后端；test-run --trusted 会 fail closed，请使用 --allow-local-untrusted 或在 Linux/WSL2 运行',
                'next_command': None}
    if sys.platform == 'linux' and not trusted_exec._native_wsl_distro():
        if os.environ.get(linux_exec.DISABLE_ENV, '').strip() == '1':
            return {'id': 'trusted_isolation', 'status': 'info',
                    'detail': f'已通过 {linux_exec.DISABLE_ENV}=1 禁用 Linux Bubblewrap 隔离；日常无隔离运行用 --allow-local-untrusted',
                    'next_command': None}
        if any(Path(path).is_file() for path in ('/usr/bin/bwrap', '/bin/bwrap')):
            return {'id': 'trusted_isolation', 'status': 'pass',
                    'detail': '检测到 Linux Bubblewrap（bwrap）；可执行 verification preflight --role executor 验证 namespace 权限',
                    'next_command': None}
        return {'id': 'trusted_isolation', 'status': 'info',
                'detail': '未检测到 /usr/bin/bwrap；安装 bubblewrap 后可用 test-run --trusted，日常开发可用 --allow-local-untrusted',
                'next_command': None}
    if os.environ.get(trusted_exec.DISABLE_ENV, '').strip() == '1':
        return {'id': 'trusted_isolation', 'status': 'info',
                'detail': f'已通过 {trusted_exec.DISABLE_ENV}=1 禁用 WSL2 隔离；日常无隔离运行用 --allow-local-untrusted',
                'next_command': None}
    wsl_cfg = os.environ.get(trusted_exec.WSL_EXE_ENV, '').strip()
    wsl_bin = wsl_cfg or shutil.which('wsl.exe')
    if wsl_bin:
        return {'id': 'trusted_isolation', 'status': 'pass',
                'detail': f'检测到 WSL 入口（{wsl_bin}）；可执行 verification preflight --role executor 验证 WSL2 namespace 权限',
                'next_command': None}
    return {'id': 'trusted_isolation', 'status': 'info',
            'detail': '未检测到 wsl.exe；启用 WSL2 后可用 test-run --trusted，日常开发可用 --allow-local-untrusted',
            'next_command': None}


def _trust_anchors_check(repo: Path) -> tuple[dict, dict]:
    reviewer, reviewer_reason = authority.load_anchor(repo, json_env=authority.TRUST_ANCHOR_JSON_ENV)
    approval, approval_reason = authority.load_anchor(
        repo, authority.APPROVAL_ANCHOR_ENV, json_env=authority.APPROVAL_ANCHOR_JSON_ENV)
    separate_exec = authority.separate_execution_anchor_configured()
    if separate_exec:
        exec_anchor, exec_reason = authority.load_execution_anchor(repo)
    else:
        exec_anchor, exec_reason = (None, '未单独配置（默认复用复核锚）')
    roles = {
        'reviewer': {'trusted': reviewer is not None,
                     'anchor_id': reviewer['anchor_id'] if reviewer else None,
                     'reason': reviewer_reason},
        'execution_signer': {'trusted': exec_anchor is not None,
                             'anchor_id': exec_anchor['anchor_id'] if exec_anchor else None,
                             'reason': exec_reason},
        'approval': {'trusted': approval is not None,
                     'anchor_id': approval['anchor_id'] if approval else None,
                     'reason': approval_reason},
    }
    trusted_names = [name for name, info in roles.items() if info['trusted']]
    if trusted_names:
        summary = '；'.join(
            f'{name}={"就绪(" + info["anchor_id"] + ")" if info["trusted"] else info["reason"]}'
            for name, info in roles.items()
        )
        return ({'id': 'trust_anchors', 'status': 'pass', 'detail': summary, 'next_command': None},
                roles)
    summary = '；'.join(f'{name}={info["reason"]}' for name, info in roles.items())
    return ({'id': 'trust_anchors', 'status': 'info',
             'detail': f'{summary}（日常上下文/交接/审计无需信任锚；启用三角色签名复核或审批门禁时在仓库外配置）',
             'next_command': None}, roles)


def _agents_guide_state(repo: Path) -> dict:
    files = []
    mentions_tool = False
    for name in ('AGENTS.md', 'CLAUDE.md'):
        candidate = repo / name
        if not candidate.is_file():
            continue
        files.append(name)
        try:
            if 'project-memory' in candidate.read_text(encoding='utf-8', errors='replace'):
                mentions_tool = True
        except OSError:
            pass
    return {
        'files': files,
        'mentions_project_memory': mentions_tool,
        'snippet_template': '.project-memory/templates/AGENTS.snippet.md'
        if (repo / '.project-memory/templates/AGENTS.snippet.md').is_file() else None,
        'mcp_template': '.project-memory/templates/mcp-config.json'
        if (repo / '.project-memory/templates/mcp-config.json').is_file() else None,
    }


def _init_command(repo: Path) -> str:
    args = ['init', '--repo', str(repo.resolve()), '--install', 'both']
    roots = [name for name in ('docs', 'doc') if (repo / name).is_dir()]
    if len(roots) > 1:
        return '仓库同时有 docs/ 和 doc/。先确认规范文档根，再以 overlay 模式显式传入 --docs-root 和 --entry-doc。'
    if roots:
        root = roots[0]
        args.extend(('--profile', 'overlay', '--docs-root', root,
                     '--entry-doc', f'{root}/CURRENT_STATE.md'))
    return _cli_command(repo, *args)


def _sync_command(repo: Path, *, write: bool) -> str:
    target = str(repo.resolve())
    args = ['sync-tooling', '--repo', target, *(['--write'] if write else [])]
    if shutil.which('project-memory'):
        return _command(['project-memory', *args])
    if (repo / '.project-memory/tooling/project_memory/__init__.py').is_file() \
            and _running_from_vendored(repo):
        return ('请切换到新的分发目录或已安装的新 CLI 后运行 '
                + _command(['project-memory', *args]))
    return _distribution_cli(TOOL_ROOT, *args)


def _entry_action(entry: dict) -> str:
    if not entry['configured']:
        return '在 .project-memory/config.json 中设置 entry_doc，指向 current 状态文档'
    if not entry['exists']:
        return (f'创建入口文档 {entry["path"]}；完成实际核查后再补 status: current '
                '与 last_verified_at')
    if entry['status'] != 'current':
        return f'核对 {entry["path"]} 中的基线和证据。通过审查后设为 current 并填写 last_verified_at。'
    return f'复核 {entry["path"]}；只有重新核对结论后才更新 last_verified_at'


def _running_from_vendored(repo: Path) -> bool:
    return TOOL_ROOT == (repo / '.project-memory/tooling').resolve()


def _date_or_none(value):
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r'(\d{4}-\d{2}-\d{2})', value.strip())
    if not match:
        return None
    try:
        return dt.date.fromisoformat(match.group(1))
    except ValueError:
        return None


def _entry_state(repo: Path, config: dict) -> dict:
    entry = config.get('entry_doc')
    max_age = config.get('max_verified_age_days', 90)
    state = {'configured': bool(entry), 'path': entry, 'exists': False,
             'status': None, 'last_verified_at': None, 'age_days': None,
             'fresh': False, 'problem': None}
    if not entry:
        state['problem'] = '未配置 entry_doc'
        return state
    try:
        path = ensure_inside_repo(repo, repo / entry, '入口文档路径')
    except PMError as exc:
        state['problem'] = str(exc)
        return state
    if not path.is_file():
        state['problem'] = '入口文档不存在'
        return state
    state['exists'] = True
    try:
        metadata, _ = frontmatter(path.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, PMError) as exc:
        state['problem'] = f'入口文档无法解析：{exc}'
        return state
    state['status'] = metadata.get('status')
    state['last_verified_at'] = metadata.get('last_verified_at')
    verified = _date_or_none(state['last_verified_at'])
    age_days = (dt.datetime.now(dt.timezone.utc).date() - verified).days if verified is not None else None
    state['age_days'] = age_days
    if state['status'] != 'current':
        state['problem'] = f'入口文档状态是 {state["status"]!r}，不是 current'
    elif age_days is None:
        state['problem'] = '入口文档缺少合法的 last_verified_at'
    elif age_days < 0:
        state['problem'] = '入口文档核查日期晚于当前日期'
    elif age_days > max_age:
        state['problem'] = f'入口文档已 {age_days} 天未核查，超过 {max_age} 天上限'
    else:
        state['fresh'] = True
    return state


def _optional_string(record: dict, field: str, label: str) -> str | None:
    value = record.get(field)
    if value is not None and not isinstance(value, str):
        raise PMError(f'{label}记录的 {field} 必须是字符串', code='INVALID_RECORD_FIELD',
                      next_command='修复对应 JSON 记录的字段类型后重试')
    return value


def _active_executor_runs(runs: list[dict]) -> list[dict]:
    active = []
    for run in runs:
        status = _optional_string(run, 'status', '执行')
        role = _optional_string(run, 'role', '执行') or 'executor'
        _optional_string(run, 'goal_id', '执行')
        if role != 'verifier' and status in ACTIVE_RUN_STATUSES:
            active.append(run)
    return active


def _goal_rows(repo: Path, runs: list[dict]) -> list[dict]:
    active_goal_ids = {r.get('goal_id') for r in _active_executor_runs(runs)}
    rows = []
    for goal in iter_goals(repo):
        status = _optional_string(goal, 'status', '目标')
        if status not in {'proposed', 'approved', 'active', 'evaluating', 'blocked'}:
            continue
        goal_id = _optional_string(goal, 'id', '目标')
        rows.append({
            'id': goal_id, 'title': goal.get('title'), 'status': status,
            'owner': goal.get('owner'), 'has_active_run': goal_id in active_goal_ids,
            'waiting_for_execution': status == 'active' and goal_id not in active_goal_ids,
        })
    rank = {'blocked': 0, 'active': 1, 'evaluating': 2, 'approved': 3, 'proposed': 4}
    return sorted(rows, key=lambda g: (rank.get(g['status'], 9), str(g['id'])))


def _pending_verification_reviews(repo: Path) -> list[dict]:
    head = git_sha_optional(repo)
    if not head:
        return []
    fields = ('verification_id', 'goal_id', 'task', 'target_run', 'target_head_sha')
    return [
        {key: record[key] for key in fields}
        for record in reversed(iter_verifications(repo))
        if (record.get('status') == 'MANUAL_REVIEW_REQUIRED'
            and record.get('target_head_sha') == head
            and all(record.get(key) is not None for key in fields)
            and _verification_current(repo, record)
            and not _record_verified(repo, record))
    ]


def _next_actions(repo: Path, entry: dict, audit_report: dict, goals: list[dict],
                  defects: list[dict], reviews: list[dict], timing: dict, config_exists: bool,
                  limit: int) -> list[str]:
    actions = []
    target = str(repo.resolve())
    if not config_exists:
        actions.append(_init_command(repo))
    elif not entry['fresh']:
        actions.append(_entry_action(entry))
    if audit_report['counts']['high']:
        actions.append(_cli_command(repo, 'audit', '--repo', target, '--scope', 'current',
                                    '--fail-on', 'high'))
    if defects:
        actions.append(_cli_command(repo, 'defect', 'list', '--repo', target))
    if timing['counts']['invalid']:
        actions.append(_cli_command(repo, 'timing', 'report', '--repo', target))
    if reviews:
        review = reviews[0]
        actions.append(_cli_command(repo, 'verification', 'review', '--repo', target,
                                    '--task', str(review['task']),
                                    '--id', str(review['verification_id'])))
    proposed = [g for g in goals if g['status'] == 'proposed']
    for goal in proposed[:max(0, limit - len(actions))]:
        actions.append(
            'proposed 目标需由有权限的人审核批准；批准后执行：'
            + _cli_command(repo, 'goal', 'transition', '--repo', target,
                           '--id', str(goal['id']), '--to', 'approved',
                           '--approved-by', 'APPROVER_EMAIL'))
    blocked = [g for g in goals if g['status'] == 'blocked']
    for goal in blocked[:max(0, limit - len(actions))]:
        actions.append(_cli_command(repo, 'goal', 'show', '--repo', target, '--id', str(goal['id'])))
    waiting = [g for g in goals if g['waiting_for_execution']]
    if waiting and len(actions) < limit:
        actions.append('为活跃且没有执行者的目标明确任务，再启动或恢复执行')
    if not timing['counts']['timed'] and len(actions) < limit:
        actions.append(
            '尚无计时收据：把 PROJECT_TEST_COMMAND 替换为项目测试命令，完成一次验证并生成收据：'
            + _cli_command(repo, 'test-run', '--repo', target, '--command',
                           'PROJECT_TEST_COMMAND', '--trusted')
            + '；无隔离后端（WSL2/Linux Bubblewrap）时显式改用 --allow-local-untrusted')
    if not actions:
        actions.append(_cli_command(repo, 'doctor', '--repo', target))
    return actions[:limit]


def status_report(repo: Path, config: dict | None = None, limit: int = 5) -> dict:
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
        raise PMError('limit 必须是 1 到 20 之间的整数', code='INVALID_LIMIT',
                      next_command=_cli_command(repo, 'status', '--repo', str(repo.resolve()),
                                                '--limit', '5'))
    ensure_inside_repo(repo, repo / '.project-memory', '项目记忆目录')
    config_exists = (repo / '.project-memory/config.json').is_file()
    cfg = config or load_config(repo)
    entry = _entry_state(repo, cfg)
    audit_report = audit(repo, cfg, allow_empty=True, scope='current')
    runs = iter_runs(repo)
    goals = _goal_rows(repo, runs)
    defects = []
    for defect in iter_defects(repo):
        if _optional_string(defect, 'status', '缺陷') in {'open', 'fixed'}:
            defects.append(defect)
    severity_rank = {'high': 0, 'medium': 1, 'low': 2}
    defects.sort(key=lambda item: (
        severity_rank.get(item.get('severity') if isinstance(item.get('severity'), str) else '', 3),
        str(item.get('defect_id'))))
    active_runs = _active_executor_runs(runs)
    run_rows = []
    for run in active_runs:
        git = run.get('git')
        if git is not None and not isinstance(git, dict):
            raise PMError('执行记录的 git 必须是对象', code='INVALID_RECORD_FIELD',
                          next_command='修复对应 JSON 记录的 git 字段类型后重试')
        run_rows.append({
            'run_id': run.get('run_id'), 'task': run.get('task'), 'goal_id': run.get('goal_id'),
            'status': run.get('status'), 'agent': run.get('agent'),
            'head_sha': (git or {}).get('head_sha'),
        })
    timing = timing_report(repo, limit=limit)
    severe_defects = [d for d in defects if d.get('severity') == 'high']
    other_defects = [d for d in defects if d.get('severity') != 'high']
    shown_defects = severe_defects + other_defects[:max(0, limit - len(severe_defects))]
    blocked_goals = [g for g in goals if g['status'] == 'blocked']
    reviews = _pending_verification_reviews(repo)
    needs_attention = (not entry['fresh'] or audit_report['counts']['high'] > 0
                       or severe_defects or blocked_goals or reviews
                       or timing['counts']['invalid'] > 0)
    report = {
        'schema_version': STATUS_SCHEMA,
        'kind': STATUS_KIND,
        'generated_at': utc_now(),
        'overall': 'needs_attention' if needs_attention else 'no_blocking_signals',
        'summary': {
            'entry_fresh': entry['fresh'],
            'active_goals': sum(g['status'] in {'active', 'evaluating'} for g in goals),
            'proposed_goals': sum(g['status'] == 'proposed' for g in goals),
            'approved_goals': sum(g['status'] == 'approved' for g in goals),
            'blocked_goals': len(blocked_goals),
            'active_runs': len(active_runs),
            'open_or_fixed_defects': len(defects),
            'pending_verification_reviews': len(reviews),
            'audit_high': audit_report['counts']['high'],
            'audit_medium': audit_report['counts']['medium'],
            'audit_low': audit_report['counts']['low'],
        },
        'entry': entry,
        'goals': goals[:limit],
        'blocked_goals': blocked_goals[:limit],
        'active_runs': run_rows[-limit:],
        'verification_reviews': reviews[:limit],
        'defects': [{
            'defect_id': d.get('defect_id'), 'task': d.get('task'),
            'severity': d.get('severity'), 'status': d.get('status'),
            'summary': d.get('summary'), 'file': d.get('file'),
        } for d in shown_defects],
        'audit': {
            'counts': audit_report['counts'],
            'docs_scanned': audit_report['docs_scanned'],
            'findings': audit_report['findings'][:limit],
        },
        'verification_efficiency': {
            'counts': timing['counts'],
            'change_to_verification_seconds': timing['summary']['change_to_verification_seconds'],
            'command_duration_seconds': timing['summary']['command_duration_seconds'],
            'by_change_time_source': timing['by_change_time_source'],
            'latest': timing['records'][0] if timing['records'] else None,
        },
        'next_actions': _next_actions(repo, entry, audit_report, goals, defects, reviews, timing,
                                     config_exists, limit),
        'evidence': [
            {'path': '.project-memory/config.json', 'role': 'canonical 配置'},
            {'path': entry['path'], 'role': '人类入口文档'} if entry['path'] else
            {'path': '.project-memory/config.json', 'role': 'entry_doc 配置来源'},
            {'path': '.project-memory/goals/', 'role': '目标记录'},
            {'path': '.project-memory/runs/', 'role': '执行记录'},
            {'path': '.project-memory/defects/', 'role': '缺陷记录'},
            {'path': '.project-memory/verifications/', 'role': '验证记录'},
            {'path': '.project-memory/receipts/', 'role': '执行收据与耗时'},
        ],
        'caveat': '这是只读汇总，不创建第二份事实，不证明测试语义、审批权威或目标达成；'
                  'no_blocking_signals 只表示没有命中当前检查的阻塞信号。',
    }
    report['metrics'] = {
        'entry_age_days': entry['age_days'],
        'goals_waiting_for_execution': sum(g['waiting_for_execution'] for g in goals),
        'failed_receipt_ratio': (timing['counts']['failed'] / timing['counts']['timed']
                                 if timing['counts']['timed'] else None),
        'context_budget': output_stats(report),
    }
    return report


def _cell(value) -> str:
    return str(value if value is not None else '-').replace('|', '\\|').replace('\n', ' ')


def _seconds(value) -> str:
    return '-' if value is None else f'{value:.3f}s'


def status_markdown(report: dict) -> str:
    summary = report['summary']
    entry = report['entry']
    timing = report['verification_efficiency']
    lines = [
        '# 项目状态', '',
        f'> {report["generated_at"]}；总体信号：`{report["overall"]}`',
        f'- 入口：`{entry["path"] or "未配置"}`；状态 `{entry["status"] or "未知"}`；'
        f'新鲜度 {"正常" if entry["fresh"] else "需处理"}'
        + (f'（{entry["age_days"]} 天未核查）' if entry['age_days'] is not None else ''),
        f'- 目标：活跃 {summary["active_goals"]} / 待批准 {summary["proposed_goals"]} / '
        f'已批准 {summary["approved_goals"]}；'
        f'待安排执行 {report["metrics"]["goals_waiting_for_execution"]}；'
        f'阻塞 {summary["blocked_goals"]}；执行：活跃 {summary["active_runs"]}；'
        f'缺陷：{summary["open_or_fixed_defects"]}；'
        f'审计：high {summary["audit_high"]} / medium {summary["audit_medium"]} / low {summary["audit_low"]}',
        '', '## 目标与推进',
    ]
    progressing = [goal for goal in report['goals'] if goal['status'] != 'blocked']
    total_progressing = (summary['active_goals'] + summary['proposed_goals']
                         + summary['approved_goals'])
    if progressing:
        for goal in progressing:
            run = '有活跃执行' if goal['has_active_run'] else '无活跃执行'
            lines.append(f'- `{goal["id"]}` {goal["title"]} — {goal["status"]}，{goal["owner"]}，{run}')
        omitted = total_progressing - len(progressing)
        if omitted > 0:
            lines.append(
                f'- 另有 {omitted} 个目标未展开（当前 --limit 仅展示前 {len(report["goals"])} 项；'
                '调大 --limit 查看全部）。')
    elif total_progressing:
        lines.append(
            f'- 有 {summary["active_goals"]} 个活跃目标、{summary["proposed_goals"]} 个待批准目标、'
            f'{summary["approved_goals"]} 个已批准目标，'
            '但当前 --limit 列表被阻塞目标占满；调大 --limit 查看详情。')
    else:
        lines.append('- 没有 proposed/approved/active/evaluating 目标。')
    lines.extend(['', '## 阻塞与风险'])
    risks = []
    if entry['problem']:
        risks.append(entry['problem'])
    risks.extend(
        f'{goal["id"]} blocked：{goal["title"]}（负责人 {goal["owner"] or "未指定"}）'
        for goal in report['blocked_goals'])
    risks.extend(f'{d["defect_id"]}：{d["summary"]}' for d in report['defects'])
    risks.extend(f'{f["severity"]} {f["code"]}：{f["message"]}' for f in report['audit']['findings']
                 if f['severity'] == 'high')
    lines.extend([f'- {_cell(item)}' for item in risks[:5]] or ['- 未命中高等级阻塞信号。'])
    if reviews := report.get('verification_reviews'):
        lines.extend(['', f'## 待复核验证（{summary["pending_verification_reviews"]} 项）'])
        lines.extend(f'- `{_cell(review["verification_id"])}`　'
                     f'目标 {_cell(review["goal_id"])}，任务 {_cell(review["task"])}，'
                     f'执行 {_cell(review["target_run"])}'
                     for review in reviews)
    lines.extend(['', '## 下一步'])
    lines.extend(f'{index}. {_cell(action)}' for index, action in enumerate(report['next_actions'], 1))
    duration = timing['command_duration_seconds']
    lines.extend([
        '', '## 验证效率',
        f'- 有效收据 {timing["counts"]["timed"]}；exit 0 {timing["counts"]["passed"]}；'
        f'非 0 {timing["counts"]["failed"]}',
    ])
    source_labels = {'explicit': '显式改动→验证', 'commit': '提交→验证'}
    for source, label in source_labels.items():
        item = timing['by_change_time_source'].get(source)
        if item is not None:
            summary = item['change_to_verification_seconds']
            lines.append(f'- {label}中位数 {_seconds(summary["median"] if summary else None)}')
    lines.extend([
        f'- 命令执行中位数 {_seconds(duration["median"] if duration else None)}',
        '- exit 0 只表示命令返回 0，不单独证明测试语义或目标达成。',
        '', report['caveat'], '',
    ])
    return '\n'.join(lines)


def _tooling_problem(repo: Path) -> str | None:
    if _running_from_vendored(repo):
        return '当前 CLI 来自仓库内工具副本，需要从独立分发比对'
    try:
        comparison = sync_tooling(repo, write=False)
    except (OSError, UnicodeError, PMError) as exc:
        return f'无法比对仓库内工具副本（{exc}）'
    missing = comparison['added']
    changed = comparison['changed']
    if not missing and not changed:
        return None
    details = []
    if missing:
        details.append(f'缺少 {len(missing)} 个文件（如 {Path(missing[0]).name}）')
    if changed:
        details.append(f'有 {len(changed)} 个文件与当前 CLI 不同（如 {Path(changed[0]).name}）')
    return '仓库内工具副本' + '，'.join(details)


def _doc_roots_problem(repo: Path, roots: list[str]) -> str | None:
    problems = []
    for root in roots:
        try:
            path = ensure_inside_repo(repo, repo / root, '规范文档目录')
            if not path.is_dir():
                problems.append(f'{root} 不是现有目录')
        except PMError as exc:
            problems.append(str(exc))
    return '、'.join(problems) if problems else None


def doctor_report(repo: Path) -> dict:
    ensure_inside_repo(repo, repo / '.project-memory', '项目记忆目录')
    started = time.perf_counter()
    checks = []

    def add(check_id, status, detail, next_command=None):
        checks.append({'id': check_id, 'status': status, 'detail': detail,
                       'next_command': next_command})

    git_available = shutil.which('git') is not None
    head = git_sha_optional(repo) if git_available else None
    if not git_available:
        add('git_head', 'warn', '未找到 git 可执行文件；Git 相关检查无法运行',
            '安装 Git，并确保 git 在 PATH 中后重跑 doctor')
    else:
        add('git_head', 'pass' if head else 'warn',
            f'HEAD {head}' if head else
            '当前目录不是带 HEAD 提交的 Git 仓库；请检查 git status，只暂存明确允许的文件并提交基线',
            None if head else ' && '.join(
                _command(['git', '-C', str(repo.resolve()), command])
                for command in ('init', 'status')))
    cli_entry = shutil.which('project-memory')
    add('cli_entry', 'pass' if cli_entry else 'warn',
        f'PATH 中的 project-memory：{cli_entry}' if cli_entry else
        'PATH 中没有 project-memory；仍可使用仓库分发的原生命令入口',
        None)
    target = str(repo.resolve())
    config_path = repo / '.project-memory/config.json'
    config_exists = config_path.is_file()
    add('config', 'pass' if config_exists else 'fail',
        '.project-memory/config.json 存在' if config_exists else '缺少 .project-memory/config.json',
        None if config_exists else _init_command(repo))
    cfg = None
    if config_exists:
        try:
            cfg = load_config(repo)
            add('config_valid', 'pass', '配置字段与路径边界校验通过')
        except PMError as exc:
            add('config_valid', 'fail', str(exc),
                '修复 .project-memory/config.json 的 JSON 语法、字段类型或路径边界后重试')
    needs_tooling_init = not config_exists and not (repo / '.project-memory/tooling').exists()
    tooling_problem = None if needs_tooling_init else _tooling_problem(repo)
    tooling_ignored = (_tooling_is_git_ignored(repo)
                       if git_available and config_exists and not needs_tooling_init else False)
    if needs_tooling_init:
        add('tooling_version', 'warn', '运行接入命令时会安装仓库内工具副本')
    elif tooling_ignored:
        suffix = f'；同时{tooling_problem}' if tooling_problem else ''
        add('tooling_version', 'warn',
            f'.project-memory/tooling 被 Git 忽略，不会随 PR 提交{suffix}。'
            '若本仓库由源码或已安装 CLI 运行 CI，无需写入被忽略的副本；'
            '若 CI 依赖离线副本，请先取消忽略并提交 tooling。',
            None)
    elif tooling_problem is None:
        add('tooling_version', 'pass', f'仓库内工具副本与当前 CLI（{__version__}）的分发文件一致')
    else:
        preview = _sync_command(repo, write=False)
        add('tooling_version', 'warn', f'{tooling_problem}。用 `{preview}` 预览。审查差异后执行下一步写入命令。'
            '若当前 CLI 来自仓库内 vendored 副本，请改从新的分发目录或已安装的新 CLI 执行。',
            _sync_command(repo, write=True))
    pytest_available = importlib.util.find_spec('pytest') is not None
    add('pytest', 'pass' if pytest_available else 'warn',
        '当前解释器可以导入 pytest' if pytest_available else '当前解释器没有 pytest；只影响测试，不影响默认 CLI',
        None if pytest_available else _command(
            [sys.executable, '-m', 'pip', 'install', 'pytest==9.1.1']))
    if cfg is not None:
        roots_problem = _doc_roots_problem(repo, cfg['doc_roots'])
        if roots_problem:
            add('doc_roots', 'fail', roots_problem,
                '检查 .project-memory/config.json 的 doc_roots，指向实际的仓库内文档目录')
        else:
            add('doc_roots', 'pass', '规范文档目录为 ' + '、'.join(cfg['doc_roots']))
        entry = _entry_state(repo, cfg)
        add('entry_doc', 'pass' if entry['fresh'] else 'fail',
            entry['problem'] or f'{entry["path"]} 是 current，{entry["age_days"]} 天前核查',
            None if entry['fresh'] else _entry_action(entry))
        try:
            audit_report = audit(repo, cfg, allow_empty=True, scope='current')
            high = audit_report['counts']['high']
            add('knowledge_audit', 'pass' if high == 0 else 'fail',
                f'current 范围 high {high} / medium {audit_report["counts"]["medium"]} / low {audit_report["counts"]["low"]}',
                None if high == 0 else _cli_command(repo, 'audit', '--repo', target, '--scope',
                                                    'current', '--fail-on', 'high'))
        except PMError as exc:
            add('knowledge_audit', 'fail', str(exc),
                _cli_command(repo, 'audit', '--repo', target, '--scope', 'current'))
    skill_check, skill_summary = _skill_install_check(repo)
    checks.append(skill_check)
    checks.append(_trusted_isolation_check())
    anchor_check, anchor_roles = _trust_anchors_check(repo)
    checks.append(anchor_check)
    status = 'fail' if any(c['status'] == 'fail' for c in checks) else (
        'warn' if any(c['status'] == 'warn' for c in checks) else 'pass')
    next_actions = []
    for check in checks:
        if check['status'] != 'pass' and check['next_command'] and check['next_command'] not in next_actions:
            next_actions.append(check['next_command'])
    mcp_entry = _mcp_server_entry(repo)
    agents_guide = _agents_guide_state(repo)
    return {
        'schema_version': DOCTOR_SCHEMA, 'kind': DOCTOR_KIND,
        'generated_at': utc_now(), 'status': status, 'checks': checks,
        'next_actions': next_actions or [_cli_command(repo, 'status', '--repo', target)],
        'onboarding': {
            'skills': skill_summary,
            'anchors': anchor_roles,
            'agents_guide': agents_guide,
            'mcp_server': mcp_entry,
            'quick_commands': {
                'status': _cli_command(repo, 'status', '--repo', target),
                'audit': _cli_command(repo, 'audit', '--repo', target, '--scope', 'current', '--fail-on', 'high'),
                'preflight_executor': _cli_command(repo, 'verification', 'preflight', '--repo', target, '--role', 'executor'),
            },
        },
        'duration_seconds': round(time.perf_counter() - started, 6),
        'caveat': 'doctor 只检查本机配置、入口和工具副本，不执行测试，不证明项目正确或审批有效。',
    }


def doctor_markdown(report: dict) -> str:
    lines = ['# 安装与接入自检', '', f'> 结果：`{report["status"]}`；耗时 {report["duration_seconds"]:.3f}s', '',
             '| 检查 | 结果 | 说明 |', '|---|---|---|']
    for check in report['checks']:
        lines.append(f'| {_cell(check["id"])} | {check["status"]} | {_cell(check["detail"])} |')
    lines.extend(['', '## 下一步'])
    lines.extend(f'{index}. {_cell(action)}' for index, action in enumerate(report['next_actions'], 1))
    onboarding = report.get('onboarding') if isinstance(report.get('onboarding'), dict) else None
    if onboarding:
        guide = onboarding.get('agents_guide') or {}
        mcp = onboarding.get('mcp_server') or {}
        lines.extend(['', '## 团队与 Agent 接入引导'])
        if guide.get('files'):
            note = '已引用 `project-memory`' if guide.get('mentions_project_memory') else '尚未引用 `project-memory`'
            lines.append(f'- Agent 指南：{", ".join(guide["files"])}（{note}）')
        elif guide.get('snippet_template'):
            lines.append(f'- Agent 指南：未检测到根目录 `AGENTS.md` / `CLAUDE.md`，可参考 `{guide["snippet_template"]}` 并入项目')
        else:
            lines.append('- Agent 指南：未检测到根目录 `AGENTS.md` / `CLAUDE.md`；运行 `init` 后会生成协作片段模板')
        if mcp.get('config_json'):
            lines.extend(['- 只读 MCP 客户端配置（仅 `project_status`、`project_search`、`verification_timing`）：',
                          '```json', json_text(mcp['config_json']).rstrip(), '```'])
    lines.extend(['', report['caveat'], ''])
    return '\n'.join(lines)


def guide_report(repo: Path, tier: str = 'all') -> dict:
    if tier not in ('all', 'starter', 'team', 'governance'):
        raise PMError('tier 必须是 all、starter、team 或 governance', code='INVALID_TIER',
                      next_command='使用 --tier starter 查看 5 分钟轻量上手命令')
    target = str(repo.resolve())
    initialized = (repo / '.project-memory/config.json').is_file()
    entry_doc = None
    if initialized:
        try:
            entry_doc = load_config(repo).get('entry_doc')
        except PMError:
            entry_doc = None
    tiers = [
        {
            'id': 'starter',
            'title': '第 1 层：5 分钟轻量日常（零密钥、个人/小团队推荐起点）',
            'summary': '只需记住 5–6 条只读/低摩擦命令即可解决多 Agent 失忆、文档过期与交接断层，无需配置信任锚或隔离环境。',
            'commands': [
                {'name': 'init', 'example': _cli_command(repo, 'init', '--repo', target, '--install', 'both'), 'purpose': '首次安全初始化（已有文档目录加 --profile overlay --docs-root DIR）'},
                {'name': 'relay', 'example': _cli_command(repo, 'relay', '--repo', target), 'purpose': '一键生成换对话/换模型直接喂给下一个 AI 的项目记忆接力包（只读、零 API Key）'},
                {'name': 'dashboard', 'example': _cli_command(repo, 'dashboard', '--repo', target, '--serve', '--writable'), 'purpose': '启动极简日常记忆工作区（记忆时间线 + 一键 AI 接力包 + 随手记；右上角可切工程治理视图）'},
                {'name': 'status', 'example': _cli_command(repo, 'status', '--repo', target), 'purpose': '开工前一屏查看入口新鲜度、阻塞目标与下一步'},
                {'name': 'doctor', 'example': _cli_command(repo, 'doctor', '--repo', target), 'purpose': '排查环境、Skill 漂移、隔离后端、信任锚与即贴即用只读 MCP 配置'},
                {'name': 'handoff', 'example': _cli_command(repo, 'handoff', '--repo', target, '--task', 'TASK', '--agent', 'codex', '--run-id', 'run-1', '--completed', '完成项', '--remaining', '剩余项'), 'purpose': '会话结束留下不可变、幂等交接记录'},
                {'name': 'audit', 'example': _cli_command(repo, 'audit', '--repo', target, '--scope', 'current', '--fail-on', 'high'), 'purpose': '合并前检查当前规范文档一致性与过期状态'},
                {'name': 'search', 'example': _cli_command(repo, 'search', '--repo', target, '状态'), 'purpose': '零依赖词法检索（支持中英工程词扩展与标识符子词匹配）'},
                {'name': 'mcp', 'example': _cli_command(repo, 'mcp', '--repo', target), 'purpose': '接入支持只读 stdio MCP 的 Agent 客户端（3 个只读工具）'},
            ],
        },
        {
            'id': 'team',
            'title': '第 2 层：多人多 Agent 接力协作',
            'summary': '适合跨会话、多任务并行推进，用 Goal 判据、Run 断点与 ADR 管理长期上下文。',
            'commands': [
                {'name': 'start', 'example': _cli_command(repo, 'start', '--repo', target, '--task-file', 'task.json'), 'purpose': '为任务打包上下文与相关文档/ADR'},
                {'name': 'goal', 'example': _cli_command(repo, 'goal', 'list', '--repo', target), 'purpose': '管理目标、必达标准、证据登记与受控状态转换'},
                {'name': 'run', 'example': _cli_command(repo, 'run', 'list', '--repo', target), 'purpose': '登记执行、写检查点（checkpoint）与生成跨会话接手包（resume）'},
                {'name': 'decision', 'example': _cli_command(repo, 'decision', '--repo', target, '--title', '主题', '--topic', 'topic', '--issue', '1', '--owner', 'team', '--rationale', '理由'), 'purpose': '起草 proposed 状态 ADR（需人工审查接受）'},
                {'name': 'new-doc', 'example': _cli_command(repo, 'new-doc', '--repo', target, '--id', 'DOC-001', '--title', '标题', '--kind', 'canonical', '--status', 'draft', '--owner', 'team', '--path', 'docs/topic.md'), 'purpose': '生成固定 frontmatter 的规范/证据草稿'},
                {'name': 'graph', 'example': _cli_command(repo, 'graph', '--repo', target), 'purpose': '重建文档与 Issue/PR 证据关系图'},
                {'name': 'reconcile', 'example': _cli_command(repo, 'reconcile', '--repo', target, '--format', 'markdown', '--fail-on', 'high'), 'purpose': '跨目标/执行/验证/缺陷/ADR 做只读一致性对账'},
                {'name': 'timing', 'example': _cli_command(repo, 'timing', 'report', '--repo', target, '--format', 'markdown'), 'purpose': '汇总验证耗时（改动到验证与命令时长 median/p90）'},
                {'name': 'finish', 'example': _cli_command(repo, 'finish', '--repo', target, '--task', 'TASK'), 'purpose': '生成只读收尾门禁报告（不自动关闭任务）'},
            ],
        },
        {
            'id': 'governance',
            'title': '第 3 层：高规范独立验证与密码学门禁（按需启用）',
            'summary': '需要带 HEAD 的 Git 仓库；隔离执行支持 Windows/WSL2 与 Linux Bubblewrap（macOS 需 --allow-local-untrusted），签名门禁需仓库外不可写公钥锚。',
            'commands': [
                {'name': 'test-run', 'example': _cli_command(repo, 'test-run', '--repo', target, '--agent', 'verifier', '--command', 'pytest -q', '--trusted'), 'purpose': '在不可变 Git 快照与隔离环境中运行命令并产出收据'},
                {'name': 'verify', 'example': _cli_command(repo, 'verify', '--help'), 'purpose': '独立验证者按收据与必达标准覆盖生成待审验证草稿'},
                {'name': 'verification', 'example': _cli_command(repo, 'verification', 'preflight', '--repo', target, '--role', 'executor'), 'purpose': '三角色预检、审阅摘要、跨工作区移交与覆盖复核签名回传'},
                {'name': 'receipt', 'example': _cli_command(repo, 'receipt', '--help'), 'purpose': '跨检出工作区导出与导入执行收据包'},
                {'name': 'execution-attestation', 'example': _cli_command(repo, 'execution-attestation', '--help'), 'purpose': '为隔离执行收据附加仓库外来源签名'},
                {'name': 'defect', 'example': _cli_command(repo, 'defect', 'list', '--repo', target), 'purpose': '缺陷跟踪（fixed 绑定 SHA，verified 仅由受信任复验升级）'},
                {'name': 'approval', 'example': _cli_command(repo, 'approval', 'list', '--repo', target), 'purpose': '仓外签名审批请求、附加与验签（配合 CI approval-gate）'},
                {'name': 'evidence', 'example': _cli_command(repo, 'evidence', '--help'), 'purpose': '为构建产物或证据目录生成与校验签名证据清单'},
                {'name': 'sync-tooling', 'example': _cli_command(repo, 'sync-tooling', '--repo', target), 'purpose': '预览或同步仓库内离线 tooling 副本（不覆盖 Skill）'},
            ],
        },
    ]
    selected = tiers if tier == 'all' else [item for item in tiers if item['id'] == tier]
    return {
        'schema_version': GUIDE_SCHEMA,
        'kind': GUIDE_KIND,
        'version': __version__,
        'tier': tier,
        'repo': {'path': target, 'initialized': initialized, 'entry_doc': entry_doc},
        'tiers': selected,
        'caveat': 'guide 仅输出只读分层速查，不修改仓库配置或任何文件。',
    }


def guide_markdown(report: dict) -> str:
    repo_info = report.get('repo') or {}
    init_state = f'已初始化（entry_doc: `{repo_info.get("entry_doc") or "未配置"}`）' if repo_info.get('initialized') else '尚未初始化（先运行第 1 层的 `init`）'
    lines = [
        f'# Project Memory 命令分层指南（v{report.get("version", __version__)}）',
        '',
        f'> 当前目标仓库：`{repo_info.get("path", ".")}` · 状态：{init_state}',
        '',
    ]
    for section in report.get('tiers', []):
        lines.extend([f'## {section["title"]}', '', section['summary'], '', '| 命令 | 用途 | 常用示例 |', '|---|---|---|'])
        for cmd in section['commands']:
            lines.append(f'| `{cmd["name"]}` | {_cell(cmd["purpose"])} | `{_cell(cmd["example"])}` |')
        lines.append('')
    lines.extend([report.get('caveat', ''), ''])
    return '\n'.join(lines)
