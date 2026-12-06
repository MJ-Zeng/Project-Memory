"""Controlled local workbench write-action dispatcher for `--serve --writable`.

All write operations reuse the canonical CLI/core functions (keeping the same
file locks, repository boundary checks, schema validations, and audit chain)
while strictly blocking high-privilege governance operations (private-key
approvals, bypassing isolated execution, forcing goals achieved or defects
verified).
"""
from __future__ import annotations

import datetime as dt
import json
import re
import shlex
import subprocess
from pathlib import Path

from .bootstrap import init, sync_tooling
from .common import (
    PMError,
    atomic_replace,
    ensure_inside_repo,
    frontmatter,
    git_sha_optional,
    record_lock,
    utc_now,
)
from .coordination import (
    checkpoint_run,
    create_goal,
    finish_run,
    iter_defects,
    iter_goals,
    reconcile,
    start_run,
    update_defect,
)
from .knowledge import create_adr, create_document, load_config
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
    'inject-agent-rules',
)

AGENT_AUTO_MEMORY_SNIPPET = """<!-- project-memory-rules -->
## Project Memory 自动记忆约定

本仓库使用 `project-memory` 保持多会话、多模型上下文不丢失：

1. **开工前接续记忆**：动手改代码前，先运行 `project-memory relay --repo .`（或阅读入口文档与最近交接），核对当前现状与已生效决策后再修改。
2. **定下方案留痕**：做出重要架构或技术取舍时，运行 `project-memory decision --repo . ...` 起草 `proposed` 状态 ADR（保留人工审查决定权）。
3. **收尾自动交接**：阶段性改动完成后，运行 `project-memory handoff --repo . --task <任务ID> --agent <模型> --run-id <唯一ID> --completed "..." --remaining "..."` 写下交接记录，并执行 `project-memory audit --repo . --scope current --fail-on high` 防止文档漂移。
"""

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
        'prompt': '请先运行 project-memory relay --repo . 读取本仓库最新记忆接力包，先总结当前状态、最近交接和我要改的模块边界，再开始写代码。',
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


def _iso_from_mtime(path: Path) -> str:
    try:
        ts = path.stat().st_mtime
        return dt.datetime.fromtimestamp(ts, tz=dt.timezone.utc).replace(microsecond=0).isoformat()
    except OSError:
        return ''


def _clean_list(raw) -> list[str]:
    if not isinstance(raw, list):
        return []
    return [str(x).strip() for x in raw if isinstance(x, str) and x.strip()]


def list_handoffs(repo: Path, *, limit: int = 20) -> list[dict]:
    """Read standalone and run-finish handoff JSON records newest-first (strictly read-only)."""
    repo = repo.expanduser().resolve()
    handoff_dir = repo / '.project-memory' / 'handoffs'
    if not handoff_dir.is_dir():
        return []
    items: list[dict] = []
    try:
        ensure_inside_repo(repo, handoff_dir, '交接记录目录')
    except PMError:
        return []
    for path in sorted(handoff_dir.rglob('*.json')):
        try:
            resolved = ensure_inside_repo(repo, path, '交接记录')
            if not resolved.is_file():
                continue
            data = json.loads(resolved.read_text(encoding='utf-8'))
        except (OSError, UnicodeError, json.JSONDecodeError, PMError):
            continue
        if not isinstance(data, dict):
            continue
        completed = _clean_list(data.get('completed'))
        remaining = _clean_list(data.get('remaining'))
        blockers = _clean_list(data.get('blockers'))
        evidence = _clean_list(data.get('evidence'))
        next_actions = _clean_list(data.get('next_actions'))
        ts = str(data.get('generated_at') or data.get('updated_at') or _iso_from_mtime(resolved)).strip()
        task = str(data.get('task') or resolved.parent.name or 'daily-work').strip()
        run_id = str(data.get('run_id') or resolved.stem).strip()
        items.append({
            'task': task,
            'run_id': run_id,
            'agent': str(data.get('agent') or '').strip(),
            'status': str(data.get('status') or 'reported_unverified').strip(),
            'generated_at': ts,
            'base_sha': str(data.get('base_sha') or '').strip() or None,
            'head_sha': str(data.get('head_sha') or '').strip() or None,
            'completed': completed,
            'remaining': remaining,
            'blockers': blockers,
            'evidence': evidence,
            'next_actions': next_actions,
            'path': resolved.relative_to(repo).as_posix(),
        })
    items.sort(key=lambda r: (r['generated_at'], r['path']), reverse=True)
    return items[:max(1, limit)]


def _extract_doc_summary(body: str, *, max_len: int = 420) -> str:
    """Extract a clean human-readable summary paragraph from Markdown body."""
    if not body:
        return ''
    # Prefer "## 一句话结论" section if present
    m = re.search(r'^##\s+一句话结论\s*\n+(.+?)(?:\n\s*\n|\n##\s|\Z)', body, flags=re.M | re.S)
    chunk = m.group(1) if m else ''
    if not chunk:
        paras: list[str] = []
        buf: list[str] = []
        in_code = False
        for line in body.splitlines():
            s = line.strip()
            if s.startswith('```'):
                in_code = not in_code
                continue
            if in_code:
                continue
            if not s:
                if buf:
                    paras.append(' '.join(buf))
                    buf = []
                continue
            if s.startswith('#') or s.startswith('|') or s.startswith('---') or s.startswith('<!--'):
                if buf:
                    paras.append(' '.join(buf))
                    buf = []
                continue
            buf.append(s.lstrip('> ').strip())
        if buf:
            paras.append(' '.join(buf))
        chunk = next((p for p in paras if len(p) >= 12), paras[0] if paras else '')
    cleaned = re.sub(r'\s+', ' ', chunk).strip()
    if len(cleaned) > max_len:
        return cleaned[: max_len - 1].rstrip() + '…'
    return cleaned


def _iter_markdown_docs(repo: Path) -> tuple[dict | None, list[dict], list[dict]]:
    """Return (entry_doc_info, adrs, canonical_docs) safely (strictly read-only)."""
    try:
        cfg = load_config(repo)
    except PMError:
        return None, [], []
    entry_rel = str(cfg.get('entry_doc') or '').strip().replace('\\', '/')
    adr_prefix = str(cfg.get('adr_dir') or 'docs/decisions').strip().replace('\\', '/').rstrip('/') + '/'
    doc_roots = [str(r).strip().replace('\\', '/') for r in (cfg.get('doc_roots') or ['docs']) if str(r).strip()]
    adrs: list[dict] = []
    docs: list[dict] = []
    entry_info: dict | None = None
    seen: set[str] = set()

    for root_rel in doc_roots:
        try:
            root_path = ensure_inside_repo(repo, repo / root_rel, '规范文档根目录')
        except PMError:
            continue
        if not root_path.is_dir():
            continue
        for md in sorted(root_path.rglob('*.md')):
            try:
                resolved = ensure_inside_repo(repo, md, '规范文档')
                if not resolved.is_file():
                    continue
                rel = resolved.relative_to(repo).as_posix()
                if rel in seen:
                    continue
                seen.add(rel)
                text = resolved.read_text(encoding='utf-8')
            except (OSError, UnicodeError, PMError):
                continue
            meta, body = frontmatter(text)
            if not isinstance(meta, dict):
                meta = {}
            status = str(meta.get('status') or 'unclassified').strip()
            title = str(meta.get('title') or '').strip()
            if not title:
                hm = re.search(r'^#\s+(.+)$', body, flags=re.M)
                title = hm.group(1).strip() if hm else resolved.stem
            doc_id = str(meta.get('id') or resolved.stem).strip()
            updated = str(meta.get('updated_at') or meta.get('approved_at') or '').strip()
            verified_at = str(meta.get('last_verified_at') or '').strip()
            ts = updated if len(updated) >= 10 else _iso_from_mtime(resolved)
            if len(ts) == 10:
                ts = ts + 'T00:00:00+00:00'
            summary = _extract_doc_summary(body, max_len=360)
            rec = {
                'id': doc_id,
                'title': title,
                'status': status,
                'updated_at': updated or ts[:10],
                'last_verified_at': verified_at or None,
                'timestamp': ts,
                'summary': summary,
                'path': rel,
                'is_entry': bool(entry_rel and rel == entry_rel),
            }
            if rec['is_entry']:
                entry_info = rec
            if rel.startswith(adr_prefix) and resolved.name.upper().startswith('ADR-'):
                adrs.append(rec)
            elif status not in ('historical', 'archived', 'superseded'):
                docs.append(rec)

    adrs.sort(key=lambda d: (0 if d['status'] == 'accepted' else 1, d['id']))
    docs.sort(key=lambda d: (0 if d['is_entry'] else 1, d['timestamp']), reverse=False)
    docs.sort(key=lambda d: (1 if d['is_entry'] else 0, d['timestamp']), reverse=True)
    return entry_info, adrs, docs


def collect_memory_timeline(repo: Path, *, limit: int = 30) -> list[dict]:
    """Merge handoffs, ADRs, and active canonical docs into one reverse-chronological memory feed."""
    repo = repo.expanduser().resolve()
    handoffs = list_handoffs(repo, limit=limit)
    _entry, adrs, docs = _iter_markdown_docs(repo)

    events: list[dict] = []
    for h in handoffs:
        summary_bits = h['completed'][:2] or h['remaining'][:2] or ['已记录交接快照']
        events.append({
            'kind': 'handoff',
            'id': f'{h["task"]}/{h["run_id"]}',
            'task': h['task'],
            'run_id': h['run_id'],
            'title': f'任务 #{h["task"]} 交接记忆',
            'status': h['status'],
            'agent': h['agent'] or 'unknown',
            'timestamp': h['generated_at'],
            'summary': ' · '.join(summary_bits)[:280],
            'completed': h['completed'],
            'remaining': h['remaining'],
            'blockers': h['blockers'],
            'evidence': h['evidence'],
            'path': h['path'],
        })
    for a in adrs:
        events.append({
            'kind': 'adr',
            'id': a['id'],
            'title': a['title'],
            'status': a['status'],
            'timestamp': a['timestamp'],
            'summary': a['summary'],
            'path': a['path'],
        })
    for d in docs[:12]:
        events.append({
            'kind': 'doc',
            'id': d['id'],
            'title': d['title'],
            'status': d['status'],
            'is_entry': d['is_entry'],
            'timestamp': d['timestamp'],
            'summary': d['summary'],
            'path': d['path'],
        })

    events.sort(key=lambda item: (item.get('timestamp') or '', 1 if item['kind'] == 'handoff' else 0), reverse=True)
    return events[:max(1, limit)]


def build_context_pack(repo: Path, *, max_chars: int = 3600) -> dict:
    """Compile a paste-ready, zero-API-key Markdown context relay pack for a new AI session."""
    if isinstance(max_chars, bool) or not isinstance(max_chars, int) or not 600 <= max_chars <= 20000:
        raise PMError('max_chars 必须是 600 到 20000 之间的整数', code='INVALID_LIMIT',
                      next_command='把 --max-chars 设为 600 到 20000 之间的整数')
    repo = repo.expanduser().resolve()
    initialized = (repo / '.project-memory' / 'config.json').is_file()
    sug = workbench_suggestions(repo)
    recent_handoffs = list_handoffs(repo, limit=3)
    entry_info, adrs, _docs = _iter_markdown_docs(repo)

    accepted_adrs = [a for a in adrs if a['status'] == 'accepted'][:8]
    if not accepted_adrs:
        accepted_adrs = adrs[:5]

    blockers: list[str] = []
    for d in iter_defects(repo):
        if isinstance(d, dict) and d.get('status') == 'open' and d.get('severity') == 'high':
            blockers.append(f'高危缺陷 {d.get("defect_id")}：{d.get("summary") or "未说明"}')
    for g in iter_goals(repo):
        if isinstance(g, dict) and g.get('status') == 'blocked':
            blockers.append(f'受阻目标 {g.get("id")}：{g.get("title") or ""}')

    lines: list[str] = [
        f'# 项目记忆接力包：{repo.name}',
        '',
        '> 把本段直接粘贴给新的 AI 对话或模型，即可 10 秒接续项目记忆（零 API Key · 本地仓库事实派生）。',
        '',
    ]

    if entry_info:
        verified_note = f' · 人工核对 {entry_info["last_verified_at"]}' if entry_info.get('last_verified_at') else ''
        lines.extend([
            '## 1. 当前项目现状',
            f'- 入口文档：`{entry_info["path"]}`（更新于 `{entry_info["updated_at"]}`{verified_note}）',
        ])
        if entry_info.get('summary'):
            lines.append(f'- 核心摘要：{entry_info["summary"]}')
        lines.append('')
    elif not initialized:
        lines.extend([
            '## 1. 当前项目现状',
            '- 当前仓库尚未初始化 Project Memory；可运行 `project-memory init --repo . --install both` 启用。',
            '',
        ])

    lines.append('## 2. 当前工作现场（Git）')
    if sug.get('source') == 'local_git':
        head_short = (sug.get('head_sha') or '')[:7] or '无提交'
        lines.append(f'- 分支：`{sug.get("branch") or "(detached)"}` · 当前提交：`{head_short}`')
        changed = sug.get('changed_files') or []
        if changed:
            preview = '、'.join(f'`{f}`' for f in changed[:10])
            lines.append(f'- 本地未提交改动（{len(changed)} 个）：{preview}')
        else:
            lines.append('- 本地工作树干净（无未提交改动）')
        commits = sug.get('recent_commits') or []
        if commits:
            lines.append('- 最近提交：')
            for c in commits[:3]:
                lines.append(f'  - `{c["sha"]}` {c["subject"]}')
    else:
        lines.append('- 非 Git 工作区或尚无提交，已自动降级为纯文件模式。')
    lines.append('')

    lines.append('## 3. 最近交接记忆（最新在前）')
    if recent_handoffs:
        for h in recent_handoffs:
            ts_short = h['generated_at'][:16].replace('T', ' ') if h['generated_at'] else '时间未知'
            agent_note = f' · `{h["agent"]}`' if h['agent'] else ''
            lines.append(f'- **[任务 #{h["task"]} · {ts_short}{agent_note}]**')
            if h['completed']:
                lines.append(f'  - 已完成：{"；".join(h["completed"][:3])}')
            if h['remaining']:
                lines.append(f'  - 接下来：{"；".join(h["remaining"][:3])}')
            if h['blockers']:
                lines.append(f'  - 阻塞项：{"；".join(h["blockers"][:2])}')
    else:
        lines.append('- 暂无交接记录；本次任务告一段落后可用 `project-memory handoff` 留痕。')
    lines.append('')

    if accepted_adrs:
        lines.append('## 4. 已生效/关键技术决策（修改前请勿违背）')
        for a in accepted_adrs:
            lines.append(f'- `{a["id"]}` {a["title"]}（`{a["status"]}`）')
        lines.append('')

    if blockers:
        lines.append('## 5. 当前阻塞与风险提醒')
        for b in blockers[:5]:
            lines.append(f'- {b}')
        lines.append('')

    lines.extend([
        '## 给接手 AI 的 3 条协作约定',
        '1. 先对照上述现状与仓库真实代码再动手，不要凭空猜测或覆盖既有方案。',
        '2. 涉及架构取舍请遵守已生效决策；如有新决策，用 `project-memory decision` 起草 ADR 供人确认。',
        '3. 本次工作结束前，请运行 `project-memory handoff --repo . ...` 留下交接记录，方便下一次对话无缝续上。',
    ])

    markdown = '\n'.join(lines).strip() + '\n'
    truncated = False
    if len(markdown) > max_chars:
        suffix = '\n\n> （已按字数上限裁剪；完整内容请运行 `project-memory relay --repo . --max-chars 8000` 或查看仓库原文件）\n'
        markdown = markdown[: max(200, max_chars - len(suffix))].rstrip() + suffix
        truncated = True

    return {
        'schema_version': WORKBENCH_SCHEMA,
        'kind': 'context_relay_pack',
        'generated_at': utc_now(),
        'repo': {
            'name': repo.name,
            'path': str(repo),
            'initialized': initialized,
            'branch': sug.get('branch'),
            'head_sha': sug.get('head_sha'),
        },
        'counts': {
            'handoffs': len(recent_handoffs),
            'adrs': len(accepted_adrs),
            'changed_files': len(sug.get('changed_files') or []),
            'commits': len(sug.get('recent_commits') or []),
            'blockers': len(blockers),
        },
        'char_count': len(markdown),
        'approx_tokens': (len(markdown) + 3) // 4,
        'truncated': truncated,
        'markdown': markdown,
        'caveat': '接力包由本仓库真实文档、交接记录、决策与 Git 状态派生，供新会话快速接续上下文；不构成审批或验证结论。',
    }


def inject_agent_rules(repo: Path, *, target: str = 'AGENTS.md', dry_run: bool = False) -> dict:
    """Safely append Project Memory auto-memory rules into AGENTS.md or CLAUDE.md (non-destructive, idempotent)."""
    allowed_targets = ('AGENTS.md', 'CLAUDE.md')
    chosen = str(target or 'AGENTS.md').strip()
    if chosen not in allowed_targets:
        raise PMError('target 仅允许 AGENTS.md 或 CLAUDE.md', code='INVALID_INPUT',
                      next_command='请选择 AGENTS.md 或 CLAUDE.md')
    repo = repo.expanduser().resolve()
    dest = ensure_inside_repo(repo, repo / chosen, 'Agent 协作规则文件')
    with record_lock(dest, label='Agent 协作规则文件'):
        existing = dest.read_text(encoding='utf-8') if dest.is_file() else ''
        already = ('project-memory-rules' in existing) or ('project-memory' in existing.lower())
        if already:
            return {
                'path': chosen,
                'written': False,
                'already_configured': True,
                'dry_run': bool(dry_run),
                'snippet': AGENT_AUTO_MEMORY_SNIPPET.strip(),
            }
        if existing.strip():
            new_text = existing.rstrip() + '\n\n' + AGENT_AUTO_MEMORY_SNIPPET.lstrip()
        else:
            new_text = AGENT_AUTO_MEMORY_SNIPPET.lstrip()
        if not dry_run:
            atomic_replace(dest, new_text)
        return {
            'path': chosen,
            'written': not dry_run,
            'already_configured': False,
            'dry_run': bool(dry_run),
            'snippet': AGENT_AUTO_MEMORY_SNIPPET.strip(),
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

    elif action == 'inject-agent-rules':
        target = _opt_str(payload, 'target') or 'AGENTS.md'
        dry_run = _opt_bool(payload, 'dry_run', False)
        result = inject_agent_rules(repo, target=target, dry_run=dry_run)
        cli_equiv = f'# 非破坏性追加 Project Memory 自动记忆约定至 {target}'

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
