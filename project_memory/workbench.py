"""Controlled local workbench write-action dispatcher for `--serve --writable`.

All write operations reuse the canonical CLI/core functions (keeping the same
file locks, repository boundary checks, schema validations, and audit chain)
while strictly blocking high-privilege governance operations (private-key
approvals, bypassing isolated execution, forcing goals achieved or defects
verified).
"""
from __future__ import annotations

import re
import shlex
import subprocess
from pathlib import Path

from .bootstrap import init, sync_tooling
from .common import PMError, git_sha_optional, utc_now
from .coordination import (
    checkpoint_run,
    create_goal,
    finish_run,
    reconcile,
    start_run,
    update_defect,
)
from .knowledge import create_adr, create_document
from .workflows import handoff

WORKBENCH_SCHEMA = '1.0'

BLOCKED_GOVERNANCE_ACTIONS: dict[str, str] = {
    'approval': '审批私钥签名必须由仓库外受保护主体离线完成，Web 工作台严禁接触私钥或代签审批。',
    'goal-transition': 'Goal 状态晋升（尤其是 approved / active / achieved）需经独立核验与人工审批，Web 工作台仅允许起草 proposed 目标。',
    'verify': '独立验证记录必须由独立验证者与可信隔离收据产生，Web 工作台不提供快捷代填。',
    'test-run': '受信任命令执行需走跨平台隔离后端（Linux bwrap / Windows WSL2），Web 工作台不直接执行任意 shell 命令。',
}

SUPPORTED_ACTIONS: tuple[str, ...] = (
    'init',
    'handoff',
    'decision',
    'new-doc',
    'goal-create',
    'run-start',
    'run-checkpoint',
    'run-finish',
    'defect-update',
    'sync-tooling',
    'reconcile',
)

WORKBENCH_REDLINES: tuple[dict[str, str], ...] = (
    {
        'id': 'no-private-key-approval',
        'title': '严禁私钥审批签名',
        'detail': 'Web 工作台不读取私钥、不生成审批签名，也不提供绕过 approval-gate 的按钮。',
    },
    {
        'id': 'no-forced-achieved-or-verified',
        'title': '禁止强标 achieved / verified',
        'detail': '通过工作台新建的目标固定为 proposed 草案；缺陷更新拒绝直接置为 verified。',
    },
    {
        'id': 'no-arbitrary-shell',
        'title': '不执行任意命令或绕过隔离',
        'detail': '工作台仅调用内置白名单核心函数，不提供 shell 执行入口，受信任测试仍需通过 test-run 隔离后端运行。',
    },
    {
        'id': 'loopback-and-token-guard',
        'title': '默认只读 · 回环 + Host/Origin + 随机令牌保护',
        'detail': '未传 --writable 时所有写请求返回 HTTP 405；启用后仅允许本机回环 Host/Origin 并校验内存随机 X-PM-Write-Token。',
    },
)

AI_COLLAB_PROMPTS: tuple[dict[str, str], ...] = (
    {
        'id': 'start',
        'title': '开工前：让 AI 自动接手上下文',
        'prompt': '请先运行 project-memory status --repo . 并阅读入口文档和最近交接记录，先总结当前状态、阻塞项和我将要修改的模块边界，再开始写代码。',
    },
    {
        'id': 'handoff',
        'title': '干完活：让 AI 自动写交接与文档体检',
        'prompt': '请结合当前 git status 与本次改动，运行 project-memory handoff 写一份结构化交接记录，并运行 project-memory audit --repo . --scope current --fail-on high 检查文档是否漂移。',
    },
    {
        'id': 'decision',
        'title': '定方案：让 AI 起草架构决策（ADR）',
        'prompt': '刚才讨论的设计方案请用 project-memory decision 起草一份 proposed 状态的 ADR 文档，写明备选方案与取舍理由，留待我审查。',
    },
)


def _git_output(repo: Path, args: list[str]) -> str | None:
    try:
        proc = subprocess.run(
            ['git', '-C', str(repo), '-c', 'core.quotepath=false', *args],
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return proc.stdout


def _suggest_task_from_branch(branch: str | None) -> str:
    if not branch:
        return 'daily-work'
    lower = branch.strip().lower()
    if lower in ('main', 'master', 'dev', 'develop', 'dev/v1.0', 'head'):
        return 'daily-work'
    num = re.search(r'(?:^|[/_#-])(\d{1,6})(?:$|[/_-])', branch)
    if num:
        return num.group(1)
    slug = re.sub(r'[^A-Za-z0-9._-]+', '-', branch.strip()).strip('.-')[:32]
    return slug or 'daily-work'


def workbench_suggestions(repo: Path) -> dict:
    """Derive zero-API-key draft prefills from local Git status and recent commits (read-only)."""
    repo = repo.expanduser().resolve()
    head_sha = git_sha_optional(repo)
    raw_branch = _git_output(repo, ['rev-parse', '--abbrev-ref', 'HEAD'])
    branch = raw_branch.strip() if raw_branch and raw_branch.strip() not in ('', 'HEAD') else None

    recent_commits: list[dict[str, str]] = []
    if head_sha:
        log_out = _git_output(repo, ['log', '-n', '5', '--pretty=format:%h%x09%s'])
        if log_out:
            for line in log_out.splitlines():
                if '\t' not in line:
                    continue
                short_sha, subject = line.split('\t', 1)
                if subject.strip():
                    recent_commits.append({'sha': short_sha.strip(), 'subject': subject.strip()[:120]})

    changed_files: list[str] = []
    status_out = _git_output(repo, ['status', '--porcelain'])
    if status_out:
        for line in status_out.splitlines():
            if len(line) < 4:
                continue
            path_part = line[3:].strip()
            if ' -> ' in path_part:
                path_part = path_part.split(' -> ', 1)[1].strip()
            path_part = path_part.strip('"')
            if not path_part or path_part.startswith('.project-memory/'):
                continue
            if path_part not in changed_files:
                changed_files.append(path_part)
            if len(changed_files) >= 15:
                break

    completed: list[str] = []
    if changed_files:
        preview = '、'.join(changed_files[:4]) + (' 等' if len(changed_files) > 4 else '')
        completed.append(f'本地已修改 {len(changed_files)} 个文件：{preview}')
    for c in recent_commits[:2]:
        completed.append(f'最近提交 {c["sha"]}：{c["subject"]}')
    if not completed:
        completed.append('完成当前阶段开发与自查（请替换为实际进展）')

    remaining: list[str] = []
    if changed_files:
        remaining.append('复核未提交改动、运行相关测试并确认文档同步')
    else:
        remaining.append('确认下一步待办并验证关键功能')

    return {
        'schema_version': WORKBENCH_SCHEMA,
        'kind': 'workbench_suggestions',
        'source': 'local_git' if (head_sha or branch or changed_files) else 'workspace_default',
        'branch': branch,
        'head_sha': head_sha,
        'recent_commits': recent_commits,
        'changed_files': changed_files,
        'suggested_task': _suggest_task_from_branch(branch),
        'suggested_handoff': {
            'task': _suggest_task_from_branch(branch),
            'completed': completed,
            'remaining': remaining,
            'evidence': changed_files[:5],
        },
        'ai_prompts': [dict(item) for item in AI_COLLAB_PROMPTS],
        'caveat': '草稿由本地 Git 状态与最近提交自动推导，不调用外部模型或 API Key；落盘前请由人核对内容。',
    }


def _req_str(payload: dict, key: str, label: str) -> str:
    raw = payload.get(key)
    if not isinstance(raw, str) or not raw.strip():
        raise PMError(f'{label}不能为空', code='INVALID_INPUT',
                      next_command=f'请填写必填字段：{label}（{key}）')
    return raw.strip()


def _opt_str(payload: dict, key: str) -> str | None:
    raw = payload.get(key)
    if raw is None:
        return None
    if not isinstance(raw, str):
        raise PMError(f'{key} 必须是字符串', code='INVALID_INPUT')
    val = raw.strip()
    return val if val else None


def _opt_bool(payload: dict, key: str, default: bool = False) -> bool:
    if key not in payload or payload[key] is None:
        return default
    raw = payload[key]
    if not isinstance(raw, bool):
        raise PMError(f'{key} 必须是布尔值（true/false）', code='INVALID_INPUT')
    return raw


def _req_int(payload: dict, key: str, label: str) -> int:
    raw = payload.get(key)
    if isinstance(raw, bool) or raw is None or (isinstance(raw, str) and not raw.strip()):
        raise PMError(f'{label}必须是正整数', code='INVALID_INPUT')
    try:
        val = int(raw)
    except (TypeError, ValueError) as exc:
        raise PMError(f'{label}必须是整数：{raw!r}', code='INVALID_INPUT') from exc
    return val


def _opt_int(payload: dict, key: str, label: str) -> int | None:
    raw = payload.get(key)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        return None
    if isinstance(raw, bool):
        raise PMError(f'{label}必须是整数', code='INVALID_INPUT')
    try:
        return int(raw)
    except (TypeError, ValueError) as exc:
        raise PMError(f'{label}必须是整数：{raw!r}', code='INVALID_INPUT') from exc


def _str_list(payload: dict, key: str) -> list[str]:
    raw = payload.get(key)
    if raw is None:
        return []
    if isinstance(raw, str):
        return [line.strip() for line in raw.splitlines() if line.strip()]
    if isinstance(raw, list):
        out: list[str] = []
        for item in raw:
            if not isinstance(item, str):
                raise PMError(f'{key} 中的每一项都必须是字符串', code='INVALID_INPUT')
            val = item.strip()
            if val:
                out.append(val)
        return out
    raise PMError(f'{key} 必须是字符串数组或按行分隔的文本', code='INVALID_INPUT')


def _csv_or_list_str(payload: dict, key: str) -> list[str]:
    raw = payload.get(key)
    if raw is None:
        return []
    if isinstance(raw, str):
        parts = [p.strip() for chunk in raw.splitlines() for p in chunk.split(',')]
        return [p for p in parts if p]
    return _str_list(payload, key)


def _int_list(payload: dict, key: str, label: str) -> list[int]:
    raw = payload.get(key)
    if raw is None:
        return []
    if isinstance(raw, str):
        items = [p.strip() for chunk in raw.splitlines() for p in chunk.split(',') if p.strip()]
    elif isinstance(raw, list):
        items = raw
    else:
        raise PMError(f'{label}必须是整数列表或逗号分隔数字', code='INVALID_INPUT')
    out: list[int] = []
    for item in items:
        if isinstance(item, bool):
            raise PMError(f'{label}包含无效数字：{item!r}', code='INVALID_INPUT')
        try:
            out.append(int(item))
        except (TypeError, ValueError) as exc:
            raise PMError(f'{label}包含无效数字：{item!r}', code='INVALID_INPUT') from exc
    return out


def _q(val: str | int) -> str:
    text = str(val)
    if not text:
        return '""'
    return shlex.quote(text)


def _cmd(sub: list[str], flags: list[tuple[str, str | int | None]],
         repeated: list[tuple[str, list]] | None = None,
         booleans: list[tuple[str, bool]] | None = None) -> str:
    parts = ['project-memory', *sub, '--repo', '.']
    for flag, val in flags:
        if val is not None and str(val) != '':
            parts.extend([flag, _q(val)])
    for flag, values in (repeated or []):
        for item in values:
            parts.extend([flag, _q(item)])
    for flag, enabled in (booleans or []):
        if enabled:
            parts.append(flag)
    return ' '.join(parts)


def execute_workbench_action(repo: Path, action: str, payload: dict) -> dict:
    """Execute one whitelisted workbench action against ``repo`` via canonical core APIs."""
    if not isinstance(payload, dict):
        raise PMError('请求体必须是 JSON 对象', code='INVALID_JSON')

    action = str(action or '').strip()
    if action in BLOCKED_GOVERNANCE_ACTIONS:
        raise PMError(
            BLOCKED_GOVERNANCE_ACTIONS[action],
            code='WORKBENCH_GOVERNANCE_BLOCKED',
            next_command='请按文档指引通过 CLI 与仓库外受保护流程完成高权限治理操作',
        )
    if action not in SUPPORTED_ACTIONS:
        raise PMError(
            f'未知工作台动作：{action}',
            code='UNKNOWN_ACTION',
            next_command='支持的动作：' + '、'.join(SUPPORTED_ACTIONS),
        )

    dry_run = False

    if action == 'init':
        install = _opt_str(payload, 'install') or 'agents'
        profile = _opt_str(payload, 'profile') or 'full'
        docs_root = _opt_str(payload, 'docs_root')
        entry_doc = _opt_str(payload, 'entry_doc')
        mirror_roots = _csv_or_list_str(payload, 'mirror_roots') or None
        legacy_roots = _csv_or_list_str(payload, 'legacy_roots') or None
        result = init(
            repo,
            install=install,
            docs_root=docs_root,
            profile=profile,
            mirror_roots=mirror_roots,
            legacy_roots=legacy_roots,
            entry_doc=entry_doc,
        )
        cli_equiv = _cmd(
            ['init'],
            [('--install', install), ('--profile', profile),
             ('--docs-root', docs_root), ('--entry-doc', entry_doc)],
            [('--mirror-root', mirror_roots or []), ('--legacy-root', legacy_roots or [])],
        )

    elif action == 'handoff':
        task = _req_str(payload, 'task', '任务 ID')
        agent = _req_str(payload, 'agent', 'Agent 名称')
        run_id = _req_str(payload, 'run_id', 'Run ID')
        completed = _str_list(payload, 'completed')
        remaining = _str_list(payload, 'remaining')
        blockers = _str_list(payload, 'blockers')
        evidence = _str_list(payload, 'evidence')
        base_sha = _opt_str(payload, 'base_sha')
        result = handoff(repo, task, agent, run_id, completed, remaining, blockers, evidence, base_sha=base_sha)
        cli_equiv = _cmd(
            ['handoff'],
            [('--task', task), ('--agent', agent), ('--run-id', run_id), ('--base-sha', base_sha)],
            [('--completed', completed), ('--remaining', remaining),
             ('--blocker', blockers), ('--evidence', evidence)],
        )

    elif action == 'decision':
        title = _req_str(payload, 'title', '决策标题')
        topic = _req_str(payload, 'topic', '主题（topic）')
        issue = _req_int(payload, 'issue', '关联 Issue 编号')
        owner = _req_str(payload, 'owner', '负责人（owner）')
        options = _opt_str(payload, 'options') or ''
        rationale = _req_str(payload, 'rationale', '提议与理由')
        supersedes = _opt_str(payload, 'supersedes') or ''
        adr_path = create_adr(repo, title, topic, issue, options, rationale, owner, supersedes=supersedes)
        result = {'schema_version': '1.1', 'kind': 'adr_draft', 'path': adr_path, 'status': 'proposed'}
        cli_equiv = _cmd(
            ['decision'],
            [('--title', title), ('--topic', topic), ('--issue', issue),
             ('--owner', owner), ('--options', options or None),
             ('--rationale', rationale), ('--supersedes', supersedes or None)],
        )

    elif action == 'new-doc':
        ident = _req_str(payload, 'id', '文档 ID')
        title = _req_str(payload, 'title', '文档标题')
        kind = _req_str(payload, 'kind', '文档类型（kind）')
        status = _req_str(payload, 'status', '文档状态（status）')
        owner = _req_str(payload, 'owner', '负责人（owner）')
        rel_path = _req_str(payload, 'path', '相对文档路径')
        issue = _opt_int(payload, 'issue', '关联 Issue 编号')
        result = create_document(repo, ident, title, kind, status, owner, rel_path, issue=issue)
        cli_equiv = _cmd(
            ['new-doc'],
            [('--id', ident), ('--title', title), ('--kind', kind), ('--status', status),
             ('--owner', owner), ('--path', rel_path), ('--issue', issue)],
        )

    elif action == 'goal-create':
        requested_status = _opt_str(payload, 'status') or 'proposed'
        if requested_status != 'proposed':
            raise PMError(
                f'Web 工作台仅允许创建 proposed 状态的目标草案，禁止直接设为 {requested_status!r}；'
                '目标批准或达成需经人工审查并通过 CLI 推进',
                code='WORKBENCH_GOVERNANCE_BLOCKED',
                next_command='请先以 proposed 草案创建目标，再按团队流程审查批准',
            )
        goal_id = _req_str(payload, 'id', 'Goal ID')
        title = _req_str(payload, 'title', '目标标题')
        background = _opt_str(payload, 'background') or ''
        outcome = _req_str(payload, 'outcome', '预期结果（outcome）')
        owner = _req_str(payload, 'owner', '负责人（owner）')
        criteria = _str_list(payload, 'criteria')
        issues = _int_list(payload, 'issues', '关联 Issues')
        adrs = _csv_or_list_str(payload, 'adrs')
        prs = _int_list(payload, 'prs', '关联 PRs')
        constraints = _str_list(payload, 'constraints')
        dry_run = _opt_bool(payload, 'dry_run', False)
        result = create_goal(
            repo, goal_id, title, background, outcome, owner, criteria,
            issues=issues, adrs=adrs, prs=prs, constraints=constraints,
            status='proposed', approved_by=None, dry_run=dry_run,
        )
        cli_equiv = _cmd(
            ['goal', 'create'],
            [('--id', goal_id), ('--title', title), ('--background', background or None),
             ('--outcome', outcome), ('--owner', owner), ('--status', 'proposed')],
            [('--criterion', criteria), ('--issue', issues), ('--adr', adrs),
             ('--pr', prs), ('--constraint', constraints)],
            [('--dry-run', dry_run)],
        )

    elif action == 'run-start':
        goal_id = _req_str(payload, 'goal_id', 'Goal ID')
        task = _req_str(payload, 'task', '任务 ID')
        run_id = _req_str(payload, 'run_id', 'Run ID')
        agent = _req_str(payload, 'agent', 'Agent 名称')
        model_provider = _req_str(payload, 'model_provider', '模型提供方')
        model_id = _req_str(payload, 'model_id', '模型 ID')
        role = _opt_str(payload, 'role') or 'executor'
        status = _opt_str(payload, 'status') or 'running'
        tool = _opt_str(payload, 'tool')
        session_id = _opt_str(payload, 'session_id')
        branch = _opt_str(payload, 'branch')
        base_sha = _opt_str(payload, 'base_sha')
        authorization = _opt_str(payload, 'authorization')
        dry_run = _opt_bool(payload, 'dry_run', False)
        result = start_run(
            repo, goal_id, task, run_id, agent, model_provider, model_id,
            tool=tool, session_id=session_id, branch=branch, base_sha=base_sha,
            authorization=authorization, status=status, role=role, dry_run=dry_run,
        )
        cli_equiv = _cmd(
            ['run', 'start'],
            [('--goal', goal_id), ('--task', task), ('--run-id', run_id),
             ('--agent', agent), ('--model-provider', model_provider), ('--model-id', model_id),
             ('--role', role), ('--status', status), ('--tool', tool),
             ('--session-id', session_id), ('--branch', branch), ('--base-sha', base_sha),
             ('--authorization', authorization)],
            booleans=[('--dry-run', dry_run)],
        )

    elif action == 'run-checkpoint':
        task = _req_str(payload, 'task', '任务 ID')
        run_id = _req_str(payload, 'run_id', 'Run ID')
        completed = _str_list(payload, 'completed')
        remaining = _str_list(payload, 'remaining')
        blockers = _str_list(payload, 'blockers')
        evidence = _str_list(payload, 'evidence')
        head_sha = _opt_str(payload, 'head_sha')
        note = _opt_str(payload, 'note') or ''
        result = checkpoint_run(
            repo, task, run_id, completed, remaining,
            blockers=blockers, evidence=evidence, head_sha=head_sha, note=note,
        )
        cli_equiv = _cmd(
            ['run', 'checkpoint'],
            [('--task', task), ('--run-id', run_id), ('--head-sha', head_sha), ('--note', note or None)],
            [('--completed', completed), ('--remaining', remaining),
             ('--blocker', blockers), ('--evidence', evidence)],
        )

    elif action == 'run-finish':
        task = _req_str(payload, 'task', '任务 ID')
        run_id = _req_str(payload, 'run_id', 'Run ID')
        completed = _str_list(payload, 'completed')
        remaining = _str_list(payload, 'remaining')
        blockers = _str_list(payload, 'blockers')
        evidence = _str_list(payload, 'evidence')
        head_sha = _opt_str(payload, 'head_sha')
        commits = _csv_or_list_str(payload, 'commits')
        changed_files = _str_list(payload, 'changed_files')
        open_questions = _str_list(payload, 'open_questions')
        next_actions = _str_list(payload, 'next_actions')
        status = _opt_str(payload, 'status') or 'submitted'
        dry_run = _opt_bool(payload, 'dry_run', False)
        result = finish_run(
            repo, task, run_id, completed, remaining,
            blockers=blockers, evidence=evidence, head_sha=head_sha,
            commits=commits, changed_files=changed_files,
            open_questions=open_questions, next_actions=next_actions,
            status=status, dry_run=dry_run,
        )
        cli_equiv = _cmd(
            ['run', 'finish'],
            [('--task', task), ('--run-id', run_id), ('--status', status), ('--head-sha', head_sha)],
            [('--completed', completed), ('--remaining', remaining), ('--blocker', blockers),
             ('--evidence', evidence), ('--commit', commits), ('--changed-file', changed_files),
             ('--open-question', open_questions), ('--next-action', next_actions)],
            [('--dry-run', dry_run)],
        )

    elif action == 'defect-update':
        defect_id = _req_str(payload, 'defect_id', 'Defect ID')
        status = _req_str(payload, 'status', '目标状态')
        if status == 'verified':
            raise PMError(
                'Web 工作台禁止直接将缺陷标为 verified；缺陷只能由独立 pass 验证的 --resolves-defect 闭环',
                code='WORKBENCH_GOVERNANCE_BLOCKED',
                next_command='请先标记为 fixed 并提供 fixed_in_sha，再由独立验证者复验关闭',
            )
        fixed_in_sha = _opt_str(payload, 'fixed_in_sha')
        note = _opt_str(payload, 'note') or ''
        dry_run = _opt_bool(payload, 'dry_run', False)
        result = update_defect(repo, defect_id, status, fixed_in_sha=fixed_in_sha, note=note, dry_run=dry_run)
        cli_equiv = _cmd(
            ['defect', 'update'],
            [('--id', defect_id), ('--status', status),
             ('--fixed-in-sha', fixed_in_sha), ('--note', note or None)],
            booleans=[('--dry-run', dry_run)],
        )

    elif action == 'sync-tooling':
        write = _opt_bool(payload, 'write', False)
        dry_run = not write
        result = sync_tooling(repo, write=write)
        cli_equiv = _cmd(['sync-tooling'], [], booleans=[('--write', write)])

    else:  # reconcile (read-only cross-check)
        dry_run = True
        result = reconcile(repo, format='json')
        cli_equiv = _cmd(['reconcile'], [])

    return {
        'schema_version': WORKBENCH_SCHEMA,
        'kind': 'workbench_action_result',
        'ok': True,
        'action': action,
        'dry_run': dry_run,
        'executed_at': utc_now(),
        'cli_equivalent': cli_equiv,
        'result': result,
    }
