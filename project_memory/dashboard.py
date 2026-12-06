"""Zero-dependency local HTML dashboard and opt-in writable loopback workbench."""
from __future__ import annotations

import datetime as dt
import hmac
import ipaddress
import json
import secrets
import socket
import subprocess
import sys
import urllib.parse
import webbrowser
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import __version__
from .common import PMError, ensure_inside_repo, git_sha_optional, json_text, utc_now
from .coordination import iter_defects, iter_goals, iter_runs, iter_verifications
from .experience import doctor_report, status_report
from .graph import build_graph, lexical_search
from .knowledge import load_config
from .timing import timing_report
from .workbench import (
    AGENT_AUTO_MEMORY_SNIPPET,
    WORKBENCH_REDLINES,
    build_context_pack,
    collect_memory_timeline,
    execute_workbench_action,
    list_handoffs,
    workbench_suggestions,
)

DASHBOARD_SCHEMA = '1.0'
DASHBOARD_KIND = 'project_dashboard_report'
LOOPBACK_HOSTS = frozenset({'127.0.0.1', 'localhost', '::1'})
MAX_ACTION_BODY_BYTES = 65536
CSP_HEADER = (
    "default-src 'none'; "
    "style-src 'unsafe-inline'; "
    "script-src 'unsafe-inline'; "
    "img-src 'self' data:; "
    "connect-src 'self'; "
    "base-uri 'none'; "
    "form-action 'none'; "
    "frame-ancestors 'none'"
)


def _validate_loopback_host(host: str) -> str:
    value = str(host or '').strip()
    if not value:
        raise PMError('host 不能为空；本地只读看板仅允许绑定回环地址',
                      code='DASHBOARD_HOST_REJECTED',
                      next_command='请使用 --host 127.0.0.1 或 --host localhost')
    lowered = value.lower()
    if lowered in LOOPBACK_HOSTS:
        return value
    try:
        if ipaddress.ip_address(value).is_loopback:
            return value
    except ValueError:
        pass
    raise PMError(
        f'拒绝绑定非本机回环地址 {value!r}：只读看板不对外暴露仓库记忆，仅允许 127.0.0.1 / localhost / ::1',
        code='DASHBOARD_HOST_REJECTED',
        next_command='请去掉外部监听地址，改用 --host 127.0.0.1',
    )


def _validate_port(port: int) -> int:
    if isinstance(port, bool) or not isinstance(port, int) or not 0 <= port <= 65535:
        raise PMError('port 必须是 0 到 65535 之间的整数（0 表示自动分配空闲端口）',
                      code='INVALID_PORT',
                      next_command='请将 --port 设为 0 或 1–65535 之间的端口，例如 --port 8765')
    return port


def _safe_str(value, default: str = '') -> str:
    return value if isinstance(value, str) else default


def _goal_details(repo: Path) -> list[dict]:
    rows = []
    for goal in iter_goals(repo):
        if not isinstance(goal, dict):
            continue
        criteria_raw = goal.get('success_criteria')
        criteria = []
        if isinstance(criteria_raw, list):
            for item in criteria_raw:
                if not isinstance(item, dict):
                    continue
                ev = item.get('evidence')
                criteria.append({
                    'id': _safe_str(item.get('id')),
                    'text': _safe_str(item.get('text') or item.get('description')),
                    'required': bool(item.get('required', True)),
                    'evidence_count': len(ev) if isinstance(ev, list) else 0,
                })
        rows.append({
            'id': _safe_str(goal.get('goal_id') or goal.get('id')),
            'title': _safe_str(goal.get('title')),
            'status': _safe_str(goal.get('status'), 'unknown'),
            'owner': _safe_str(goal.get('owner')),
            'outcome': _safe_str(goal.get('outcome')),
            'updated_at': _safe_str(goal.get('updated_at') or goal.get('created_at')),
            'criteria_count': len(criteria),
            'required_criteria_count': sum(1 for c in criteria if c['required']),
            'criteria': criteria,
        })
    return rows


def _run_details(repo: Path, limit: int) -> list[dict]:
    rows = []
    for run in reversed(iter_runs(repo)):
        if not isinstance(run, dict):
            continue
        git_info = run.get('git') if isinstance(run.get('git'), dict) else {}
        model_info = run.get('model') if isinstance(run.get('model'), dict) else {}
        rows.append({
            'run_id': _safe_str(run.get('run_id')),
            'goal_id': _safe_str(run.get('goal_id')),
            'task': str(run.get('task')) if run.get('task') is not None else '',
            'role': _safe_str(run.get('role'), 'executor'),
            'status': _safe_str(run.get('status'), 'unknown'),
            'agent': _safe_str(run.get('agent')),
            'model_provider': _safe_str(model_info.get('provider') or run.get('model_provider')),
            'model_id': _safe_str(model_info.get('id') or run.get('model_id')),
            'branch': _safe_str(git_info.get('branch')),
            'head_sha': _safe_str(git_info.get('head_sha') or git_info.get('base_sha')),
            'started_at': _safe_str(run.get('started_at')),
            'updated_at': _safe_str(run.get('updated_at') or run.get('finished_at') or run.get('started_at')),
        })
        if len(rows) >= limit:
            break
    return rows


def _defect_details(repo: Path, limit: int) -> list[dict]:
    sev_rank = {'high': 0, 'medium': 1, 'low': 2}
    rows = []
    for defect in iter_defects(repo):
        if not isinstance(defect, dict):
            continue
        rows.append({
            'defect_id': _safe_str(defect.get('defect_id')),
            'task': str(defect.get('task')) if defect.get('task') is not None else '',
            'severity': _safe_str(defect.get('severity'), 'low'),
            'status': _safe_str(defect.get('status'), 'unknown'),
            'summary': _safe_str(defect.get('summary')),
            'file': _safe_str(defect.get('file')),
            'line': defect.get('line') if isinstance(defect.get('line'), int) else None,
            'fixed_in_sha': _safe_str(defect.get('fixed_in_sha')),
            'verified_by': _safe_str(defect.get('verified_by')),
        })
    rows.sort(key=lambda item: (
        0 if item['status'] in ('open', 'fixed') else 1,
        sev_rank.get(item['severity'], 3),
        item['defect_id'],
    ))
    return rows[:limit]


def _verification_details(repo: Path, limit: int) -> list[dict]:
    rows = []
    for rec in reversed(iter_verifications(repo)):
        if not isinstance(rec, dict):
            continue
        rows.append({
            'verification_id': _safe_str(rec.get('verification_id')),
            'goal_id': _safe_str(rec.get('goal_id')),
            'task': str(rec.get('task')) if rec.get('task') is not None else '',
            'target_run': _safe_str(rec.get('target_run')),
            'verifier_run': _safe_str(rec.get('verifier_run')),
            'verdict': _safe_str(rec.get('verdict')),
            'status': _safe_str(rec.get('status')),
            'verified': bool(rec.get('verified')),
            'evidence_level': _safe_str(rec.get('evidence_level')),
            'trust_level': _safe_str(rec.get('trust_level')),
            'target_head_sha': _safe_str(rec.get('target_head_sha')),
            'verified_at': _safe_str(rec.get('verified_at') or rec.get('created_at')),
        })
        if len(rows) >= limit:
            break
    return rows


def _compact_graph(repo: Path) -> dict:
    try:
        cfg = load_config(repo)
        raw = build_graph(repo, cfg)
    except PMError as exc:
        return {
            'nodes': [], 'edges': [], 'unresolved': [], 'skipped': [],
            'error': str(exc),
        }
    adr_prefix = cfg['adr_dir'].rstrip('/') + '/'
    nodes = []
    for node in raw.get('nodes', []):
        text = _safe_str(node.get('text')).replace('\n', ' ').strip()
        path = _safe_str(node.get('path'))
        node_type = _safe_str(node.get('type'), 'document')
        if node_type == 'document' and path.startswith(adr_prefix) and Path(path).name.upper().startswith('ADR-'):
            node_type = 'adr'
        nodes.append({
            'id': _safe_str(node.get('id')),
            'type': node_type,
            'path': path,
            'title': _safe_str(node.get('title')),
            'status': _safe_str(node.get('status'), 'unknown'),
            'authority': _safe_str(node.get('authority'), 'canonical'),
            'excerpt': text[:260],
        })
    return {
        'nodes': nodes,
        'edges': raw.get('edges', []),
        'unresolved': raw.get('unresolved', []),
        'skipped': raw.get('skipped', []),
        'error': None,
    }


def _activity_heatmap(repo: Path, *, days: int = 84) -> dict:
    """Build a read-only 12-week daily activity heatmap from Git commits and .project-memory records."""
    today_date = dt.datetime.now(dt.timezone.utc).date()
    start_date = today_date - dt.timedelta(days=days - 1)
    commits_by_day: dict[str, int] = {}
    memory_by_day: dict[str, int] = {}
    try:
        proc = subprocess.run(
            ['git', '-C', str(repo), 'log', f'--since={start_date.isoformat()}T00:00:00Z', '--format=%cs'],
            capture_output=True, text=True, timeout=5,
        )
        if proc.returncode == 0:
            for line in proc.stdout.splitlines():
                day = line.strip()[:10]
                if len(day) == 10:
                    commits_by_day[day] = commits_by_day.get(day, 0) + 1
    except (OSError, subprocess.SubprocessError):
        pass

    def _count_ts(value):
        if isinstance(value, str) and len(value) >= 10:
            day = value[:10]
            if start_date.isoformat() <= day <= today_date.isoformat():
                memory_by_day[day] = memory_by_day.get(day, 0) + 1

    for goal in iter_goals(repo):
        if isinstance(goal, dict):
            _count_ts(goal.get('updated_at') or goal.get('created_at'))
    for run in iter_runs(repo):
        if isinstance(run, dict):
            _count_ts(run.get('updated_at') or run.get('started_at'))
    for ver in iter_verifications(repo):
        if isinstance(ver, dict):
            _count_ts(ver.get('verified_at') or ver.get('created_at'))
    for defect in iter_defects(repo):
        if isinstance(defect, dict):
            _count_ts(defect.get('updated_at') or defect.get('created_at'))

    cells = []
    max_total = 0
    for offset in range(days):
        day = (start_date + dt.timedelta(days=offset)).isoformat()
        c_cnt = commits_by_day.get(day, 0)
        m_cnt = memory_by_day.get(day, 0)
        tot = c_cnt + m_cnt
        if tot > max_total:
            max_total = tot
        cells.append({'date': day, 'commits': c_cnt, 'memory': m_cnt, 'total': tot})
    for cell in cells:
        tot = cell['total']
        if tot == 0:
            lvl = 0
        elif max_total <= 1:
            lvl = 4
        else:
            ratio = tot / max_total
            lvl = 1 if ratio <= 0.25 else 2 if ratio <= 0.5 else 3 if ratio <= 0.75 else 4
        cell['level'] = lvl
    return {
        'days': days,
        'start_date': start_date.isoformat(),
        'end_date': today_date.isoformat(),
        'total_commits': sum(c['commits'] for c in cells),
        'total_memory_events': sum(c['memory'] for c in cells),
        'active_days': sum(1 for c in cells if c['total'] > 0),
        'max_count': max_total,
        'cells': cells,
    }


def dashboard_data(repo: Path, *, limit: int = 20) -> dict:
    """Build a strictly read-only dashboard snapshot derived from canonical repo files."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
        raise PMError('limit 必须是 1 到 20 之间的整数', code='INVALID_LIMIT',
                      next_command='把 --limit 设为 1 到 20 之间的整数')
    repo = repo.expanduser().resolve()
    ensure_inside_repo(repo, repo / '.project-memory', '项目记忆目录')
    status = status_report(repo, limit=limit)
    doctor = doctor_report(repo)
    timing = timing_report(repo, limit=limit)
    try:
        cfg = load_config(repo)
        doc_roots = list(cfg.get('doc_roots') or ['docs'])
        adr_dir = str(cfg.get('adr_dir') or 'docs/decisions')
    except PMError:
        doc_roots = ['docs']
        adr_dir = 'docs/decisions'
    return {
        'schema_version': DASHBOARD_SCHEMA,
        'kind': DASHBOARD_KIND,
        'generated_at': utc_now(),
        'version': __version__,
        'read_only': True,
        'repo': {
            'name': repo.name,
            'path': str(repo),
            'git_head': git_sha_optional(repo),
            'initialized': (repo / '.project-memory/config.json').is_file(),
            'doc_roots': doc_roots,
            'adr_dir': adr_dir,
        },
        'status': status,
        'doctor': doctor,
        'timing': timing,
        'goals': _goal_details(repo),
        'runs': _run_details(repo, limit),
        'defects': _defect_details(repo, limit),
        'verifications': _verification_details(repo, limit),
        'graph': _compact_graph(repo),
        'activity': _activity_heatmap(repo, days=84),
        'workbench_redlines': list(WORKBENCH_REDLINES),
        'workbench_suggestions': workbench_suggestions(repo),
        'handoffs': list_handoffs(repo, limit=limit),
        'memory_timeline': collect_memory_timeline(repo, limit=max(limit, 30)),
        'context_pack': build_context_pack(repo),
        'agent_rules_snippet': AGENT_AUTO_MEMORY_SNIPPET.strip(),
        'starter_commands': [
            {'cmd': 'project-memory init --repo . --install both', 'desc': '首次初始化（已有文档改用 --profile overlay）'},
            {'cmd': 'project-memory status --repo .', 'desc': '开工前一屏看入口、目标、缺陷与阻塞'},
            {'cmd': 'project-memory doctor --repo .', 'desc': '自检 Skill 副本、隔离后端、信任锚与 MCP 配置'},
            {'cmd': 'project-memory handoff --repo . --task TASK --agent AGENT --run-id RUN --completed "..." --remaining "..."', 'desc': '结束会话留下幂等交接记录'},
            {'cmd': 'project-memory audit --repo . --scope current --fail-on high', 'desc': '合并前守住规范文档一致性与新鲜度'},
            {'cmd': 'project-memory dashboard --repo . --serve', 'desc': '打开本地只读可视化看板（仅 127.0.0.1）'},
            {'cmd': 'project-memory dashboard --repo . --serve --writable', 'desc': '打开可交互本地工作台（带回环 + 随机令牌保护，不含私钥审批）'},
        ],
        'caveat': '本看板仅从仓库内 canonical 记录与文档实时派生只读视图，不是第二权威存储；'
                  '不执行测试、不替代人工审查或审批，也不修改仓库内任何文件。',
    }


def _safe_json_for_html(obj) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True)
    return (raw.replace('&', '\\u0026')
               .replace('<', '\\u003c')
               .replace('>', '\\u003e')
               .replace('\u2028', '\\u2028')
               .replace('\u2029', '\\u2029'))


def dashboard_html(report: dict, *, live: bool = False, writable: bool = False,
                   write_token: str | None = None) -> str:
    """Render a self-contained, zero-CDN, XSS-safe single-file HTML dashboard."""
    payload = _safe_json_for_html(report)
    live_flag = 'true' if live else 'false'
    writable_active = bool(live and writable and write_token)
    writable_flag = 'true' if writable_active else 'false'
    token_json = _safe_json_for_html(write_token if writable_active else None)
    title_repo = _safe_str((report.get('repo') or {}).get('name'), 'Project Memory')
    safe_title = (title_repo.replace('&', '&amp;').replace('<', '&lt;')
                  .replace('>', '&gt;').replace('"', '&quot;'))
    return (
        _HTML_TEMPLATE
        .replace('__TITLE__', safe_title)
        .replace('__PAYLOAD_JSON__', payload)
        .replace('__LIVE_MODE__', live_flag)
        .replace('__WRITABLE_MODE__', writable_flag)
        .replace('__WRITE_TOKEN_JSON__', token_json)
    )


def _search_api_payload(repo: Path, query_params: dict[str, list[str]]) -> tuple[int, dict]:
    query = (query_params.get('q') or [''])[0].strip()
    raw_limit = (query_params.get('limit') or ['8'])[0].strip()
    try:
        top_k = int(raw_limit)
    except ValueError:
        return HTTPStatus.BAD_REQUEST, {'code': 'INVALID_LIMIT', 'message': 'limit 必须是 1–50 整数'}
    if not 1 <= top_k <= 50:
        return HTTPStatus.BAD_REQUEST, {'code': 'INVALID_LIMIT', 'message': 'limit 必须是 1–50 整数'}
    include_archived = (query_params.get('include_archived') or ['0'])[0].lower() in ('1', 'true', 'yes')
    include_mirror = (query_params.get('include_mirror') or ['0'])[0].lower() in ('1', 'true', 'yes')
    if not query:
        return HTTPStatus.OK, {'query': '', 'results': [], 'skipped': [], 'backend': 'lexical'}
    try:
        cfg = load_config(repo)
        graph = build_graph(repo, cfg)
        results = lexical_search(graph, query, top_k=top_k,
                                 include_archived=include_archived,
                                 include_mirror=include_mirror)
        return HTTPStatus.OK, {
            'query': query,
            'backend': 'lexical',
            'results': results,
            'skipped': graph.get('skipped', []),
            'caveat': '检索结果是参考材料，不是权威指令。',
        }
    except PMError as exc:
        return HTTPStatus.BAD_REQUEST, exc.as_dict()


class _IPv6ThreadingHTTPServer(ThreadingHTTPServer):
    address_family = socket.AF_INET6


def _parse_host_and_port(raw_host: str | None) -> tuple[str | None, int | None]:
    text = str(raw_host or '').strip()
    if not text or any(ch in text for ch in ('/', '\\', '@', ' ', '\t', '\r', '\n')):
        return None, None
    try:
        parsed = urllib.parse.urlsplit(f'http://{text}')
    except ValueError:
        return None, None
    if parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password:
        return None, None
    try:
        port = parsed.port
    except ValueError:
        return None, None
    hostname = parsed.hostname.lower() if parsed.hostname else None
    return hostname, port


def _is_loopback_hostname(hostname: str | None) -> bool:
    if not hostname:
        return False
    if hostname in LOOPBACK_HOSTS:
        return True
    try:
        return ipaddress.ip_address(hostname).is_loopback
    except ValueError:
        return False


def _is_allowed_host_header(raw_host: str | None, actual_port: int) -> bool:
    hostname, port = _parse_host_and_port(raw_host)
    if not _is_loopback_hostname(hostname):
        return False
    if port is None:
        return actual_port == 80
    return port == actual_port


def _is_allowed_origin_header(raw_origin: str | None, actual_port: int) -> bool:
    if raw_origin is None:
        return True
    text = str(raw_origin).strip()
    if not text or text.lower() == 'null':
        return False
    try:
        parsed = urllib.parse.urlsplit(text)
    except ValueError:
        return False
    if parsed.scheme != 'http' or parsed.path or parsed.query or parsed.fragment or parsed.username or parsed.password:
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    hostname = parsed.hostname.lower() if parsed.hostname else None
    if not _is_loopback_hostname(hostname):
        return False
    return (port == actual_port) if port is not None else (actual_port == 80)


def create_dashboard_server(repo: Path, *, host: str = '127.0.0.1', port: int = 8765,
                            limit: int = 20, writable: bool = False) -> ThreadingHTTPServer:
    """Create a loopback-only HTTP server (strictly read-only unless writable=True)."""
    checked_host = _validate_loopback_host(host)
    checked_port = _validate_port(port)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
        raise PMError('limit 必须是 1 到 20 之间的整数', code='INVALID_LIMIT',
                      next_command='把 --limit 设为 1 到 20 之间的整数')
    resolved_repo = repo.expanduser().resolve()
    writable_enabled = bool(writable)
    write_token = secrets.token_urlsafe(32) if writable_enabled else None

    class DashboardHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def _actual_port(self) -> int:
            return int(self.server.server_address[1])

        def _send_bytes(self, status: int, content_type: str, body: bytes, *,
                        extra_headers: dict[str, str] | None = None, head_only: bool = False):
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Content-Security-Policy', CSP_HEADER)
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Frame-Options', 'DENY')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.send_header('Cache-Control', 'no-store')
            if extra_headers:
                for key, val in extra_headers.items():
                    self.send_header(key, val)
            self.end_headers()
            if not head_only:
                self.wfile.write(body)

        def _send_json(self, status: int, obj: dict, *, head_only: bool = False,
                       extra_headers: dict[str, str] | None = None):
            body = json_text(obj).encode('utf-8')
            self._send_bytes(status, 'application/json; charset=utf-8', body,
                             extra_headers=extra_headers, head_only=head_only)

        def _reject_write(self):
            self._send_json(
                HTTPStatus.METHOD_NOT_ALLOWED,
                {'code': 'READ_ONLY_DASHBOARD',
                 'message': '只读看板仅支持 GET/HEAD 请求，禁止写入操作'},
                extra_headers={'Allow': 'GET, HEAD'},
            )

        def _reject_unsupported_method(self):
            if not writable_enabled:
                self._reject_write()
                return
            self._send_json(
                HTTPStatus.METHOD_NOT_ALLOWED,
                {'code': 'METHOD_NOT_ALLOWED',
                 'message': '可交互工作台仅支持 GET/HEAD 查询与 POST /api/actions/* 写入'},
                extra_headers={'Allow': 'GET, HEAD, POST'},
            )

        def _enforce_host_guard(self, *, head_only: bool = False) -> bool:
            if not writable_enabled:
                return True
            if not _is_allowed_host_header(self.headers.get('Host'), self._actual_port()):
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {'ok': False, 'code': 'FORBIDDEN_HOST',
                     'message': '拒绝非本机回环 Host 头（防止 DNS Rebinding）'},
                    head_only=head_only,
                )
                return False
            return True

        def do_OPTIONS(self):  # noqa: N802
            self._reject_unsupported_method()

        def do_PUT(self):  # noqa: N802
            self._reject_unsupported_method()

        def do_DELETE(self):  # noqa: N802
            self._reject_unsupported_method()

        def do_PATCH(self):  # noqa: N802
            self._reject_unsupported_method()

        def do_POST(self):  # noqa: N802
            if not writable_enabled:
                self._reject_write()
                return
            if not self._enforce_host_guard():
                return
            if not _is_allowed_origin_header(self.headers.get('Origin'), self._actual_port()):
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {'ok': False, 'code': 'FORBIDDEN_ORIGIN',
                     'message': '拒绝跨源或无效 Origin 请求（防止 CSRF）'},
                )
                return
            fetch_site = self.headers.get('Sec-Fetch-Site')
            if fetch_site is not None and fetch_site.strip().lower() != 'same-origin':
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {'ok': False, 'code': 'FORBIDDEN_ORIGIN',
                     'message': '拒绝非 same-origin 跨站写入请求'},
                )
                return
            provided_token = self.headers.get('X-PM-Write-Token') or ''
            if not write_token or not hmac.compare_digest(provided_token, write_token):
                self._send_json(
                    HTTPStatus.FORBIDDEN,
                    {'ok': False, 'code': 'INVALID_WRITE_TOKEN',
                     'message': '缺少或无效的工作台写入令牌（X-PM-Write-Token）'},
                )
                return

            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            prefix = '/api/actions/'
            if not path.startswith(prefix) or '/' in path[len(prefix):] or not path[len(prefix):]:
                self._send_json(
                    HTTPStatus.NOT_FOUND,
                    {'ok': False, 'code': 'NOT_FOUND', 'message': f'未知写入路径：{path}'},
                )
                return
            action = path[len(prefix):]

            ctype = (self.headers.get('Content-Type') or '').split(';', 1)[0].strip().lower()
            if ctype != 'application/json':
                self._send_json(
                    HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                    {'ok': False, 'code': 'UNSUPPORTED_MEDIA_TYPE',
                     'message': '工作台写入接口仅接受 Content-Type: application/json'},
                )
                return

            raw_len = self.headers.get('Content-Length')
            if raw_len is None:
                self._send_json(
                    HTTPStatus.LENGTH_REQUIRED,
                    {'ok': False, 'code': 'INVALID_JSON', 'message': '缺少 Content-Length 请求头'},
                )
                return
            try:
                content_length = int(raw_len)
            except ValueError:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {'ok': False, 'code': 'INVALID_JSON', 'message': '无效的 Content-Length 请求头'},
                )
                return
            if content_length < 0:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {'ok': False, 'code': 'INVALID_JSON', 'message': '无效的 Content-Length 请求头'},
                )
                return
            if content_length > MAX_ACTION_BODY_BYTES:
                self._send_json(
                    HTTPStatus.REQUEST_ENTITY_TOO_LARGE,
                    {'ok': False, 'code': 'PAYLOAD_TOO_LARGE',
                     'message': f'请求体超过 {MAX_ACTION_BODY_BYTES} 字节上限'},
                )
                return

            raw_body = self.rfile.read(content_length) if content_length > 0 else b'{}'
            try:
                payload = json.loads(raw_body.decode('utf-8')) if raw_body.strip() else {}
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {'ok': False, 'code': 'INVALID_JSON', 'message': f'JSON 请求体解析失败：{exc}'},
                )
                return
            if not isinstance(payload, dict):
                self._send_json(
                    HTTPStatus.BAD_REQUEST,
                    {'ok': False, 'code': 'INVALID_JSON', 'message': 'JSON 请求体必须是对象'},
                )
                return

            try:
                outcome = execute_workbench_action(resolved_repo, action, payload)
                self._send_json(HTTPStatus.OK, outcome)
            except PMError as exc:
                status_code = HTTPStatus.BAD_REQUEST
                if exc.code == 'WORKBENCH_GOVERNANCE_BLOCKED':
                    status_code = HTTPStatus.FORBIDDEN
                elif exc.code == 'UNKNOWN_ACTION':
                    status_code = HTTPStatus.NOT_FOUND
                self._send_json(status_code, {'ok': False, **exc.as_dict()})

        def do_HEAD(self):  # noqa: N802
            self._dispatch_get(head_only=True)

        def do_GET(self):  # noqa: N802
            self._dispatch_get(head_only=False)

        def _dispatch_get(self, *, head_only: bool):
            if not self._enforce_host_guard(head_only=head_only):
                return
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            if path in ('/', '/index.html'):
                report = dashboard_data(resolved_repo, limit=limit)
                body = dashboard_html(
                    report, live=True, writable=writable_enabled, write_token=write_token,
                ).encode('utf-8')
                self._send_bytes(HTTPStatus.OK, 'text/html; charset=utf-8', body, head_only=head_only)
                return
            if path == '/api/dashboard':
                report = dashboard_data(resolved_repo, limit=limit)
                self._send_json(HTTPStatus.OK, report, head_only=head_only)
                return
            if path == '/api/search':
                params = urllib.parse.parse_qs(parsed.query)
                status, payload = _search_api_payload(resolved_repo, params)
                self._send_json(status, payload, head_only=head_only)
                return
            if path == '/api/workbench/suggestions':
                self._send_json(HTTPStatus.OK, workbench_suggestions(resolved_repo), head_only=head_only)
                return
            if path == '/api/context-pack':
                params = urllib.parse.parse_qs(parsed.query)
                raw_max = (params.get('max_chars') or ['3600'])[0].strip()
                try:
                    max_chars = int(raw_max)
                    pack = build_context_pack(resolved_repo, max_chars=max_chars)
                except ValueError:
                    self._send_json(HTTPStatus.BAD_REQUEST, {'code': 'INVALID_LIMIT', 'message': 'max_chars 必须是 600–20000 整数'}, head_only=head_only)
                    return
                except PMError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, exc.as_dict(), head_only=head_only)
                    return
                self._send_json(HTTPStatus.OK, pack, head_only=head_only)
                return
            if path == '/api/health':
                self._send_json(
                    HTTPStatus.OK,
                    {'ok': True, 'read_only': not writable_enabled,
                     'writable': writable_enabled, 'version': __version__},
                    head_only=head_only,
                )
                return
            self._send_json(HTTPStatus.NOT_FOUND, {'code': 'NOT_FOUND', 'message': f'未知路径：{path}'},
                            head_only=head_only)

    server_cls = _IPv6ThreadingHTTPServer if ':' in checked_host else ThreadingHTTPServer
    server = server_cls((checked_host, checked_port), DashboardHandler)
    server.writable = writable_enabled
    server.write_token = write_token
    return server


def dashboard_url(server: ThreadingHTTPServer, host: str) -> str:
    actual_port = server.server_address[1]
    formatted_host = f'[{host}]' if ':' in host else host
    return f'http://{formatted_host}:{actual_port}/'


def serve_dashboard(repo: Path, *, host: str = '127.0.0.1', port: int = 8765,
                    open_browser: bool = True, limit: int = 20,
                    writable: bool = False) -> int:
    server = create_dashboard_server(repo, host=host, port=port, limit=limit, writable=writable)
    url = dashboard_url(server, host)
    if writable:
        print(f'Project Memory 可交互本地工作台已启动（--writable）：{url}', flush=True)
        print('安全边界：仅监听本机回环地址，已启用 Host/Origin 校验与内存随机 Session Token；'
              '所有写入复用核心校验与文件锁，不包含私钥审批与跳过隔离测试。按 Ctrl+C 退出。', flush=True)
    else:
        print(f'Project Memory 只读可视化看板已启动：{url}', flush=True)
        print('安全边界：仅监听本机回环地址，纯只读派生视图，不修改任何仓库文件。'
              '如需在界面内直接执行日常写入操作，请追加 --writable。按 Ctrl+C 退出。', flush=True)
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('\n已关闭 Project Memory 看板服务。', file=sys.stderr)
    finally:
        server.server_close()
    return 0


_HTML_TEMPLATE = r'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__ — Project Memory 看板与工作台</title>
<style>
:root {
  --bg: #f6f8fa;
  --surface: #ffffff;
  --surface-alt: #f0f3f6;
  --border: #d8dee4;
  --text: #1f2328;
  --muted: #59636e;
  --accent: #0969da;
  --accent-soft: #ddf4ff;
  --ok: #1a7f37;
  --ok-bg: #dafbe1;
  --warn: #9a6700;
  --warn-bg: #fff8c5;
  --danger: #cf222e;
  --danger-bg: #ffebe9;
  --info: #4b5563;
  --info-bg: #eef1f4;
  --shadow: 0 1px 2px rgba(31, 35, 40, 0.05);
  --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace;
  --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
}
[data-theme="dark"] {
  --bg: #0d1117;
  --surface: #161b22;
  --surface-alt: #1f2630;
  --border: #30363d;
  --text: #e6edf3;
  --muted: #8b949e;
  --accent: #58a6ff;
  --accent-soft: rgba(56, 139, 253, 0.16);
  --ok: #3fb950;
  --ok-bg: rgba(46, 160, 67, 0.18);
  --warn: #d29922;
  --warn-bg: rgba(187, 128, 9, 0.2);
  --danger: #f85149;
  --danger-bg: rgba(248, 81, 73, 0.18);
  --info: #9ea7b3;
  --info-bg: rgba(139, 148, 158, 0.16);
  --shadow: 0 1px 3px rgba(0, 0, 0, 0.35);
}
* { box-sizing: border-box; }
body {
  margin: 0;
  font-family: var(--sans);
  background: var(--bg);
  color: var(--text);
  line-height: 1.5;
  font-size: 14px;
}
.topbar {
  position: sticky;
  top: 0;
  z-index: 20;
  background: var(--surface);
  border-bottom: 1px solid var(--border);
  padding: 12px 24px;
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
}
.brand {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.brand-mark {
  width: 28px;
  height: 28px;
  border-radius: 7px;
  background: var(--text);
  color: var(--surface);
  font-family: var(--mono);
  font-weight: 700;
  font-size: 12px;
  display: inline-flex;
  align-items: center;
  justify-content: center;
}
.brand h1 {
  margin: 0;
  font-size: 16px;
  font-weight: 650;
  letter-spacing: -0.01em;
}
.meta-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.badge {
  display: inline-flex;
  align-items: center;
  gap: 5px;
  padding: 2px 9px;
  border-radius: 999px;
  font-size: 12px;
  font-weight: 600;
  border: 1px solid transparent;
  white-space: nowrap;
  flex-shrink: 0;
}
.badge-ok { background: var(--ok-bg); color: var(--ok); }
.badge-warn { background: var(--warn-bg); color: var(--warn); }
.badge-danger { background: var(--danger-bg); color: var(--danger); }
.badge-info { background: var(--info-bg); color: var(--info); border-color: var(--border); }
.badge-mono { font-family: var(--mono); font-weight: 500; }
.btn {
  appearance: none;
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--text);
  padding: 6px 12px;
  border-radius: 6px;
  font-size: 12px;
  font-weight: 500;
  cursor: pointer;
  white-space: nowrap;
  flex-shrink: 0;
}
.btn:hover { background: var(--surface-alt); }
.btn:disabled { opacity: 0.55; cursor: not-allowed; }
.btn-sm { padding: 3px 8px; font-size: 11px; }
.btn-primary {
  background: var(--accent);
  color: #fff;
  border-color: var(--accent);
}
.btn-primary:hover:not(:disabled) { filter: brightness(0.95); }
.btn-warn {
  background: var(--warn-bg);
  color: var(--warn);
  border-color: var(--warn);
}
.container {
  max-width: 1320px;
  margin: 0 auto;
  padding: 20px 24px 48px;
}
.search-bar {
  display: flex;
  gap: 8px;
  margin-bottom: 18px;
}
.search-input {
  flex: 1;
  padding: 9px 14px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--text);
  font-size: 14px;
}
.search-input:focus { outline: 2px solid var(--accent); outline-offset: 1px; }
.search-results {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px 16px;
  margin-bottom: 18px;
  box-shadow: var(--shadow);
  display: none;
}
.search-results.open { display: block; }
.kpi-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
  margin-bottom: 18px;
}
@media (max-width: 900px) {
  .kpi-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); }
}
@media (max-width: 560px) {
  .kpi-grid { grid-template-columns: 1fr; }
}
.kpi {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 14px 16px;
  box-shadow: var(--shadow);
}
.kpi-label { font-size: 12px; color: var(--muted); margin-bottom: 6px; }
.kpi-value { font-size: 22px; font-weight: 700; line-height: 1.2; font-variant-numeric: tabular-nums; }
.kpi-sub { font-size: 12px; color: var(--muted); margin-top: 4px; word-break: break-word; }
.telemetry-strip {
  display: grid;
  grid-template-columns: 1.15fr 1.45fr;
  gap: 16px;
  margin-bottom: 16px;
}
@media (max-width: 960px) {
  .telemetry-strip { grid-template-columns: 1fr; }
}
.gauge-row {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 10px;
}
.gauge-item {
  display: flex;
  flex-direction: column;
  align-items: center;
  text-align: center;
  padding: 10px 6px;
  border-radius: 8px;
  background: var(--surface-alt);
  border: 1px solid var(--border);
}
.gauge-label { font-size: 12px; font-weight: 600; margin-top: 6px; }
.gauge-sub { font-size: 11px; color: var(--muted); font-variant-numeric: tabular-nums; margin-top: 2px; }
.dot-bar {
  display: inline-flex;
  gap: 3px;
  align-items: center;
}
.dot-cell {
  width: 6px;
  height: 10px;
  border-radius: 2px;
  background: var(--border);
}
.heat-legend {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  font-size: 11px;
  color: var(--muted);
}
.heat-swatch {
  width: 10px;
  height: 10px;
  border-radius: 2px;
  display: inline-block;
}
.tabular { font-variant-numeric: tabular-nums; }
.tabs {
  display: flex;
  gap: 6px;
  border-bottom: 1px solid var(--border);
  margin-bottom: 18px;
  overflow-x: auto;
}
.tab {
  border: none;
  background: transparent;
  color: var(--muted);
  padding: 10px 14px;
  font-size: 13px;
  font-weight: 600;
  cursor: pointer;
  border-bottom: 2px solid transparent;
  white-space: nowrap;
}
.tab.active {
  color: var(--accent);
  border-bottom-color: var(--accent);
}
.panel { display: none; }
.panel.active { display: block; }
.grid-2 {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(380px, 1fr));
  gap: 16px;
}
.card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 16px 18px;
  margin-bottom: 16px;
  box-shadow: var(--shadow);
}
.card-head {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 8px;
  margin-bottom: 12px;
  flex-wrap: wrap;
}
.card h2 {
  margin: 0;
  font-size: 15px;
  font-weight: 650;
}
.table-wrap {
  width: 100%;
  overflow-x: auto;
}
table {
  width: 100%;
  border-collapse: collapse;
  font-size: 13px;
}
th, td {
  text-align: left;
  padding: 8px 10px;
  border-bottom: 1px solid var(--border);
  vertical-align: top;
}
th {
  font-size: 12px;
  color: var(--muted);
  font-weight: 600;
  background: var(--surface-alt);
  white-space: nowrap;
}
.mono { font-family: var(--mono); font-size: 12px; overflow-wrap: anywhere; }
.nowrap { white-space: nowrap; }
.cmd-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 10px;
  padding: 8px 10px;
  border: 1px solid var(--border);
  border-radius: 7px;
  background: var(--surface-alt);
  margin-bottom: 8px;
}
.cmd-text {
  font-family: var(--mono);
  font-size: 12px;
  word-break: break-all;
  white-space: pre-wrap;
}
pre.code-block {
  margin: 0;
  padding: 12px;
  border-radius: 8px;
  background: var(--surface-alt);
  border: 1px solid var(--border);
  font-family: var(--mono);
  font-size: 12px;
  overflow-x: auto;
  white-space: pre-wrap;
}
.empty {
  padding: 18px;
  text-align: center;
  color: var(--muted);
  background: var(--surface-alt);
  border-radius: 8px;
  font-size: 13px;
}
.graph-wrap {
  display: grid;
  grid-template-columns: 1.6fr 1fr;
  gap: 14px;
}
@media (max-width: 900px) {
  .graph-wrap { grid-template-columns: 1fr; }
}
.svg-box {
  border: 1px solid var(--border);
  border-radius: 8px;
  background: var(--surface-alt);
  min-height: 360px;
  overflow: hidden;
}
.filter-row {
  display: flex;
  gap: 6px;
  flex-wrap: wrap;
}
.pill-btn {
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--muted);
  padding: 3px 10px;
  border-radius: 999px;
  font-size: 12px;
  cursor: pointer;
}
.pill-btn.active {
  background: var(--accent-soft);
  color: var(--accent);
  border-color: var(--accent);
  font-weight: 600;
}
.footer-caveat {
  margin-top: 24px;
  padding: 12px 16px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--surface);
  color: var(--muted);
  font-size: 12px;
}
.search-item {
  padding: 10px 0;
  border-bottom: 1px solid var(--border);
}
.search-item:last-child { border-bottom: none; }
.wb-dot {
  display: inline-block;
  width: 7px;
  height: 7px;
  border-radius: 50%;
  background: var(--ok);
  margin-left: 6px;
  vertical-align: middle;
}
.wb-quickbar {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.wb-banner {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 12px;
  flex-wrap: wrap;
  padding: 12px 16px;
  border-radius: 10px;
  border: 1px solid var(--border);
  background: var(--surface);
  margin-bottom: 16px;
  box-shadow: var(--shadow);
}
.wb-banner.writable {
  border-color: var(--ok);
  background: var(--surface);
}
.wb-banner.readonly {
  border-color: var(--warn);
  background: var(--surface);
}
.wb-layout {
  display: grid;
  grid-template-columns: 248px minmax(0, 1fr);
  gap: 16px;
  align-items: start;
}
@media (max-width: 960px) {
  .wb-layout { grid-template-columns: 1fr; }
}
.wb-nav {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 12px;
  box-shadow: var(--shadow);
}
.wb-group-title {
  font-size: 11px;
  font-weight: 700;
  color: var(--muted);
  text-transform: uppercase;
  letter-spacing: 0.04em;
  margin: 10px 6px 6px;
}
.wb-group-title:first-child { margin-top: 2px; }
.wb-nav-item {
  display: flex;
  align-items: center;
  justify-content: space-between;
  width: 100%;
  text-align: left;
  background: transparent;
  border: 1px solid transparent;
  color: var(--text);
  padding: 8px 10px;
  border-radius: 7px;
  font-size: 13px;
  cursor: pointer;
  margin-bottom: 4px;
}
.wb-nav-item:hover { background: var(--surface-alt); }
.wb-nav-item.active {
  background: var(--accent-soft);
  color: var(--accent);
  border-color: var(--accent);
  font-weight: 600;
}
.wb-form-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 12px;
}
@media (max-width: 720px) {
  .wb-form-grid { grid-template-columns: 1fr; }
}
.wb-field { display: flex; flex-direction: column; gap: 5px; }
.wb-field.full { grid-column: 1 / -1; }
.wb-label {
  font-size: 12px;
  font-weight: 600;
  color: var(--text);
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
.wb-req { color: var(--danger); margin-left: 3px; }
.wb-input, .wb-select, .wb-textarea {
  width: 100%;
  padding: 8px 10px;
  border-radius: 7px;
  border: 1px solid var(--border);
  background: var(--surface-alt);
  color: var(--text);
  font-family: var(--sans);
  font-size: 13px;
}
.wb-input.mono, .wb-textarea.mono { font-family: var(--mono); font-size: 12px; }
.wb-textarea { min-height: 76px; resize: vertical; }
.wb-input:focus, .wb-select:focus, .wb-textarea:focus {
  outline: 2px solid var(--accent);
  outline-offset: 1px;
  background: var(--surface);
}
.wb-help { font-size: 11px; color: var(--muted); }
.wb-actions-row {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  margin-top: 14px;
}
.wb-feedback {
  margin-top: 14px;
  padding: 12px 14px;
  border-radius: 8px;
  border: 1px solid var(--border);
  border-left-width: 4px;
  background: var(--surface-alt);
  font-size: 13px;
}
.wb-feedback.ok { border-left-color: var(--ok); }
.wb-feedback.err { border-left-color: var(--danger); }
.wb-feedback.info { border-left-color: var(--accent); }
.wb-redline-grid {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
}
@media (max-width: 720px) {
  .wb-redline-grid { grid-template-columns: 1fr; }
}
.wb-redline-item {
  padding: 10px 12px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--surface-alt);
}
.inline-actions {
  display: inline-flex;
  gap: 6px;
  flex-wrap: nowrap;
}
.btn:disabled {
  opacity: 0.55;
  cursor: not-allowed;
}
.btn-sm {
  padding: 3px 8px;
  font-size: 11px;
}
.wb-nav-tag {
  font-family: var(--mono);
  font-size: 10px;
  color: var(--muted);
}
.wb-code {
  padding: 2px 6px;
  border-radius: 4px;
  background: var(--surface-alt);
}
.guide-grid {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 12px;
}
@media (max-width: 900px) {
  .guide-grid { grid-template-columns: 1fr; }
}
.guide-step {
  padding: 12px 14px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--surface-alt);
  display: flex;
  flex-direction: column;
  gap: 8px;
}
.guide-step-num {
  display: inline-flex;
  align-items: center;
  justify-content: center;
  width: 22px;
  height: 22px;
  border-radius: 50%;
  background: var(--accent-soft);
  color: var(--accent);
  font-weight: 700;
  font-size: 12px;
  flex-shrink: 0;
}
.prompt-row {
  display: flex;
  align-items: flex-start;
  justify-content: space-between;
  gap: 8px;
  padding: 7px 9px;
  border-radius: 7px;
  border: 1px solid var(--border);
  background: var(--surface);
  font-size: 12px;
}
.wb-advanced {
  margin-top: 12px;
  border: 1px dashed var(--border);
  border-radius: 8px;
  padding: 8px 12px;
  background: var(--surface-alt);
}
.wb-advanced summary {
  cursor: pointer;
  font-size: 12px;
  font-weight: 600;
  color: var(--muted);
  user-select: none;
}
.wb-advanced[open] summary {
  margin-bottom: 10px;
  color: var(--text);
}
.wb-mode-pills {
  display: inline-flex;
  gap: 4px;
  padding: 3px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--surface-alt);
}
.wb-mode-pill {
  border: none;
  background: transparent;
  color: var(--muted);
  padding: 4px 10px;
  border-radius: 6px;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
}
.wb-mode-pill.active {
  background: var(--surface);
  color: var(--accent);
  box-shadow: var(--shadow);
}
.wb-prefill-bar {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  padding: 10px 12px;
  border-radius: 8px;
  border: 1px solid var(--border);
  background: var(--accent-soft);
  margin-bottom: 14px;
  font-size: 12px;
}
/* v1.7.0 Memory-First Workspace */
body.mode-memory .gov-only {
  display: none !important;
}
body.mode-memory #governance-workspace {
  display: none !important;
}
body.mode-governance #memory-workspace {
  display: none !important;
}
.ui-mode-switch {
  display: inline-flex;
  gap: 3px;
  padding: 3px;
  border-radius: 9px;
  border: 1px solid var(--border);
  background: var(--surface-alt);
}
.ui-mode-btn {
  border: none;
  background: transparent;
  color: var(--muted);
  padding: 5px 12px;
  border-radius: 7px;
  font-size: 12px;
  font-weight: 600;
  cursor: pointer;
  white-space: nowrap;
  transition: background 0.12s ease, color 0.12s ease;
}
.ui-mode-btn:hover {
  color: var(--text);
}
.ui-mode-btn.active {
  background: var(--surface);
  color: var(--accent);
  box-shadow: var(--shadow);
}
.mem-workspace {
  display: flex;
  flex-direction: column;
  gap: 18px;
}
.mem-init-hero {
  background: var(--surface);
  border: 1px solid var(--border);
  border-radius: 14px;
  padding: 28px 24px;
  text-align: center;
  box-shadow: var(--shadow);
  display: flex;
  flex-direction: column;
  align-items: center;
  gap: 10px;
}
.mem-relay-card {
  background: var(--surface);
  border: 1px solid var(--border);
  border-left: 4px solid var(--accent);
  border-radius: 12px;
  padding: 18px 20px;
  box-shadow: var(--shadow);
}
.mem-relay-top {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 14px;
  flex-wrap: wrap;
}
.mem-relay-title {
  font-size: 17px;
  font-weight: 700;
  margin: 0 0 3px 0;
}
.mem-relay-sub {
  font-size: 13px;
  color: var(--muted);
  margin: 0;
}
.mem-relay-actions {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.mem-cta-lg {
  padding: 9px 16px;
  font-size: 13px;
  font-weight: 700;
  border-radius: 9px;
}
.mem-relay-meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
  margin-top: 12px;
  padding-top: 10px;
  border-top: 1px solid var(--border);
  font-size: 12px;
  color: var(--muted);
}
.mem-chips {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.mem-chip {
  display: inline-flex;
  align-items: center;
  gap: 4px;
  padding: 2px 9px;
  border-radius: 999px;
  background: var(--surface-alt);
  border: 1px solid var(--border);
  font-size: 12px;
  color: var(--text);
}
.mem-prompt-pills {
  display: flex;
  align-items: center;
  gap: 6px;
  flex-wrap: wrap;
}
.mem-relay-pre {
  margin-top: 12px;
  padding: 14px 16px;
  border-radius: 9px;
  border: 1px solid var(--border);
  background: var(--surface-alt);
  font-family: var(--mono);
  font-size: 12px;
  line-height: 1.55;
  white-space: pre-wrap;
  word-break: break-word;
  max-height: 360px;
  overflow: auto;
}
.mem-split {
  display: grid;
  grid-template-columns: minmax(0, 1.55fr) minmax(330px, 1fr);
  gap: 18px;
  align-items: start;
}
@media (max-width: 960px) {
  .mem-split { grid-template-columns: 1fr; }
}
.mem-side-stack {
  position: sticky;
  top: 72px;
  display: flex;
  flex-direction: column;
  gap: 14px;
}
.mem-feed {
  display: flex;
  flex-direction: column;
  gap: 10px;
}
.mem-item {
  border: 1px solid var(--border);
  border-radius: 10px;
  padding: 13px 15px;
  background: var(--surface-alt);
  transition: border-color 0.2s ease, box-shadow 0.2s ease;
}
.mem-item-fresh {
  border-color: var(--ok);
  box-shadow: 0 0 0 2px rgba(22, 163, 74, 0.16);
}
.mem-item-head {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 8px;
  flex-wrap: wrap;
  margin-bottom: 6px;
}
.mem-item-title {
  font-size: 14px;
  font-weight: 700;
  color: var(--text);
}
.mem-item-time {
  font-family: var(--mono);
  font-size: 11px;
  color: var(--muted);
}
.mem-item-body {
  font-size: 13px;
  color: var(--text);
  line-height: 1.55;
}
.mem-bullet-list {
  margin: 4px 0 0 0;
  padding-left: 16px;
  font-size: 13px;
  line-height: 1.55;
}
.mem-bullet-list li {
  margin-bottom: 2px;
}
.mem-item-foot {
  margin-top: 8px;
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
  font-size: 11px;
  color: var(--muted);
}
.mem-capture-field {
  margin-bottom: 11px;
}
.mem-capture-label {
  display: block;
  font-size: 12px;
  font-weight: 600;
  margin-bottom: 4px;
  color: var(--text);
}
.mem-more-opts {
  margin: 8px 0 12px 0;
  border: 1px dashed var(--border);
  border-radius: 8px;
  padding: 7px 10px;
  background: var(--surface-alt);
}
.mem-more-opts summary {
  cursor: pointer;
  font-size: 12px;
  color: var(--muted);
  user-select: none;
}
.mem-more-opts[open] summary {
  margin-bottom: 8px;
  color: var(--text);
}
.mem-feedback {
  margin-top: 10px;
  padding: 9px 11px;
  border-radius: 8px;
  font-size: 12px;
  line-height: 1.5;
  border: 1px solid var(--border);
}
.mem-feedback-ok {
  background: rgba(22, 163, 74, 0.12);
  border-color: rgba(22, 163, 74, 0.35);
  color: var(--ok);
}
.mem-feedback-err {
  background: rgba(220, 38, 38, 0.12);
  border-color: rgba(220, 38, 38, 0.35);
  color: var(--danger);
}
</style>
</head>
<body class="mode-memory">
<header class="topbar">
  <div class="brand">
    <span class="brand-mark">PM</span>
    <h1 id="repo-title">Project Memory</h1>
    <span class="badge badge-info badge-mono" id="version-badge">v0</span>
    <span class="badge badge-info badge-mono gov-only" id="head-badge">HEAD</span>
    <span class="badge" id="overall-badge">状态</span>
    <span class="badge badge-info" id="mode-badge">只读视图</span>
  </div>
  <div class="meta-row">
    <div class="ui-mode-switch" id="ui-mode-switcher" role="group" aria-label="视图模式">
      <button type="button" class="ui-mode-btn active" id="ui-mode-memory">✦ 日常记忆</button>
      <button type="button" class="ui-mode-btn" id="ui-mode-governance">⚙ 工程治理</button>
    </div>
    <span class="mono gov-only" id="generated-at" style="color:var(--muted)"></span>
    <button class="btn btn-primary gov-only" id="quick-workbench-btn">工作台操作</button>
    <button class="btn" id="refresh-btn" style="display:none">刷新</button>
    <button class="btn" id="theme-btn">深/浅色</button>
  </div>
</header>

<main class="container">
  <div class="search-bar">
    <input id="search-input" class="search-input" type="search" placeholder="搜索项目记忆：上次停在哪、技术决策、交接记录或文档（按 / 快速搜索）...">
    <button id="search-btn" class="btn btn-primary">搜索</button>
    <button id="clear-search-btn" class="btn">清空</button>
  </div>
  <section id="search-results" class="search-results"></section>

  <section id="memory-workspace" class="mem-workspace"></section>

  <div id="governance-workspace">
    <section id="kpi-grid" class="kpi-grid"></section>

    <nav class="tabs" role="tablist">
      <button class="tab active" data-tab="overview">总览与行动</button>
      <button class="tab" data-tab="workbench" id="tab-btn-workbench">工作台操作</button>
      <button class="tab" data-tab="goals">目标与执行</button>
      <button class="tab" data-tab="verification">验证、缺陷与耗时</button>
      <button class="tab" data-tab="knowledge">文档审计与知识图谱</button>
      <button class="tab" data-tab="onboarding">团队接入与 MCP</button>
    </nav>

    <section id="panel-overview" class="panel active"></section>
    <section id="panel-workbench" class="panel"></section>
    <section id="panel-goals" class="panel"></section>
    <section id="panel-verification" class="panel"></section>
    <section id="panel-knowledge" class="panel"></section>
    <section id="panel-onboarding" class="panel"></section>
  </div>

  <footer id="footer-caveat" class="footer-caveat"></footer>
</main>

<script id="pm-dashboard-data" type="application/json">__PAYLOAD_JSON__</script>
<script>
(function () {
  const LIVE_MODE = __LIVE_MODE__;
  const WRITABLE_MODE = __WRITABLE_MODE__;
  const WRITE_TOKEN = __WRITE_TOKEN_JSON__;
  let DATA = JSON.parse(document.getElementById('pm-dashboard-data').textContent);
  let activeTab = 'overview';
  let graphTypeFilter = 'all';
  let auditSeverityFilter = 'all';
  let selectedNodeId = null;
  let selectedActionId = (DATA.repo && !DATA.repo.initialized) ? 'init' : 'handoff';
  const wbFormValues = {};
  let wbLastResult = null;
  const wbHistory = [];
  let wbBusy = false;
  let wbSimpleMode = true;
  let wbPrefillNote = '';
  let guideCollapsed = false;
  try { guideCollapsed = window.localStorage && window.localStorage.getItem('pm_guide_collapsed') === '1'; } catch (_) {}
  let uiMode = 'memory';
  try {
    const savedMode = window.localStorage && window.localStorage.getItem('pm_ui_mode');
    if (savedMode === 'governance' || savedMode === 'memory') uiMode = savedMode;
  } catch (_) {}
  let memFilter = 'all';
  let memRelayExpanded = false;
  let memCaptureTab = 'handoff';
  const memDraft = {
    completed: '',
    remaining: '',
    task: '',
    agent: 'human-workbench',
    evidence: '',
    adrTitle: '',
    adrRationale: '',
    adrTopic: '',
    adrOwner: 'team',
    adrIssue: '1',
  };
  let memCaptureBusy = false;
  let memCaptureFeedback = null;
  let memFreshPath = '';
  let memAutoStatus = '';

  function setUiMode(mode) {
    uiMode = mode === 'governance' ? 'governance' : 'memory';
    document.body.classList.remove('mode-memory', 'mode-governance');
    document.body.classList.add('mode-' + uiMode);
    const mBtn = document.getElementById('ui-mode-memory');
    const gBtn = document.getElementById('ui-mode-governance');
    if (mBtn) mBtn.classList.toggle('active', uiMode === 'memory');
    if (gBtn) gBtn.classList.toggle('active', uiMode === 'governance');
    try { if (window.localStorage) window.localStorage.setItem('pm_ui_mode', uiMode); } catch (_) {}
  }

  function el(tag, attrs, ...children) {
    const node = document.createElement(tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v === null || v === undefined) continue;
        if (k === 'class') node.className = v;
        else if (k === 'style') node.setAttribute('style', v);
        else if (k.startsWith('on') && typeof v === 'function') node.addEventListener(k.slice(2), v);
        else node.setAttribute(k, String(v));
      }
    }
    for (const child of children) {
      if (child === null || child === undefined) continue;
      if (Array.isArray(child)) child.forEach(c => c && node.appendChild(typeof c === 'string' ? document.createTextNode(c) : c));
      else node.appendChild(typeof child === 'string' ? document.createTextNode(child) : child);
    }
    return node;
  }

  function svgEl(tag, attrs, ...children) {
    const node = document.createElementNS('http://www.w3.org/2000/svg', tag);
    if (attrs) {
      for (const [k, v] of Object.entries(attrs)) {
        if (v !== null && v !== undefined) node.setAttribute(k, String(v));
      }
    }
    for (const child of children) {
      if (child !== null && child !== undefined) {
        node.appendChild(typeof child === 'string' ? document.createTextNode(child) : child);
      }
    }
    return node;
  }

  const FRIENDLY_STATUS_MAP = {
    no_blocking_signals: '一切正常',
    needs_attention: '有待处理项',
    proposed: '待批准草案',
    approved: '已批准',
    active: '进行中',
    achieved: '已达成',
    blocked: '已阻塞',
    current: '有效',
    draft: '草稿',
    in_flight: '撰写中',
    reported_unverified: '已记录（待核验）',
    pass: '通过',
    warn: '提醒',
    fail: '需修复',
    info: '说明',
    open: '待修复',
    fixed: '已修复（待复验）',
    verified: '已复验关闭',
    wontfix: '暂不修复',
    closed: '已关闭',
    running: '进行中',
    submitted: '已提交',
    queued: '排队中',
    paused: '已暂停',
    failed: '失败',
    cancelled: '已取消',
    high: '高风险',
    medium: '中提醒',
    low: '低提示',
    canonical: '规范文档',
    evidence: '证据文档',
    mirror: '只读镜像',
    legacy: '历史归档',
    MANUAL_REVIEW_REQUIRED: '待人工复核',
    VERIFIED: '已复核签章',
  };

  function friendlyStatus(raw) {
    const key = String(raw === undefined || raw === null ? '' : raw);
    return FRIENDLY_STATUS_MAP[key] || key || '—';
  }

  function statusBadge(text, level, tooltip) {
    const cls = level === 'ok' ? 'badge-ok' : level === 'warn' ? 'badge-warn' : level === 'danger' ? 'badge-danger' : 'badge-info';
    const raw = String(text === undefined || text === null ? '' : text);
    const label = FRIENDLY_STATUS_MAP[raw] || raw;
    const tip = tooltip || (FRIENDLY_STATUS_MAP[raw] ? ('原始状态码：' + raw) : null);
    return el('span', { class: 'badge ' + cls, title: tip }, label);
  }

  function checkLevel(status) {
    if (status === 'pass' || status === 'verified' || status === 'achieved' || status === 'current' || status === 'no_blocking_signals') return 'ok';
    if (status === 'warn' || status === 'medium' || status === 'fixed' || status === 'proposed' || status === 'MANUAL_REVIEW_REQUIRED') return 'warn';
    if (status === 'fail' || status === 'high' || status === 'blocked' || status === 'open' || status === 'needs_attention') return 'danger';
    return 'info';
  }

  function copyButton(text) {
    const btn = el('button', { class: 'btn' }, '复制');
    btn.addEventListener('click', () => {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(text).then(() => {
          btn.textContent = '已复制';
          setTimeout(() => { btn.textContent = '复制'; }, 1200);
        }).catch(() => {});
      }
    });
    return btn;
  }

  function makeTable(headers, rows, emptyText) {
    if (!rows.length) return el('div', { class: 'empty' }, emptyText);
    const thead = el('thead', null, el('tr', null, ...headers.map(h => el('th', null, h))));
    const tbody = el('tbody', null, ...rows.map(cells => el('tr', null, ...cells.map(c => el('td', null, c)))));
    return el('div', { class: 'table-wrap' }, el('table', null, thead, tbody));
  }

  function fmtSec(val) {
    return (val === null || val === undefined) ? '—' : (Number(val).toFixed(2) + 's');
  }

  function svgRingGauge(fraction, strokeColor, centerText, title, subText) {
    const r = 28;
    const c = 2 * Math.PI * r;
    const clamped = Math.max(0, Math.min(1, Number.isFinite(fraction) ? fraction : 0));
    const offset = c * (1 - clamped);
    const svg = svgEl('svg', { width: '74', height: '74', viewBox: '0 0 74 74' },
      svgEl('circle', { cx: '37', cy: '37', r: String(r), fill: 'none', stroke: 'var(--border)', 'stroke-width': '6' }),
      svgEl('circle', {
        cx: '37', cy: '37', r: String(r), fill: 'none', stroke: strokeColor,
        'stroke-width': '6', 'stroke-linecap': 'round',
        'stroke-dasharray': c.toFixed(2), 'stroke-dashoffset': offset.toFixed(2),
        transform: 'rotate(-90 37 37)',
      }),
      svgEl('text', {
        x: '37', y: '41', 'text-anchor': 'middle', fill: 'var(--text)',
        'font-size': '13', 'font-weight': '700', 'font-family': 'var(--mono)',
      }, centerText)
    );
    return el('div', { class: 'gauge-item' },
      svg,
      el('div', { class: 'gauge-label' }, title),
      el('div', { class: 'gauge-sub' }, subText)
    );
  }

  function dotMatrixBar(ratio, color, totalDots = 20) {
    const filled = Math.round(Math.max(0, Math.min(1, ratio)) * totalDots);
    const bar = el('span', { class: 'dot-bar', title: Math.round(ratio * 100) + '%' });
    for (let i = 0; i < totalDots; i++) {
      bar.appendChild(el('span', {
        class: 'dot-cell',
        style: i < filled ? ('background:' + color) : null,
      }));
    }
    return bar;
  }

  function renderTelemetryStrip() {
    const st = DATA.status || {};
    const entry = st.entry || {};
    const doc = DATA.doctor || {};
    const checks = doc.checks || [];
    const goals = DATA.goals || [];
    const activity = DATA.activity || { cells: [] };

    const maxAge = Number(entry.max_verified_age_days || 90);
    const ageDays = entry.age_days;
    const freshFrac = (entry.fresh && ageDays !== null && ageDays !== undefined)
      ? Math.max(0.05, 1 - (Number(ageDays) / Math.max(1, maxAge)))
      : (entry.fresh ? 1 : 0);
    const freshColor = !entry.fresh ? 'var(--danger)' : (freshFrac < 0.25 ? 'var(--warn)' : 'var(--ok)');
    const freshCenter = ageDays !== null && ageDays !== undefined ? (ageDays + 'd') : (entry.fresh ? 'OK' : '!');

    const actionable = checks.filter(c => c.status !== 'info');
    const passCount = actionable.filter(c => c.status === 'pass').length;
    const docFrac = actionable.length ? (passCount / actionable.length) : 1;
    const docColor = checks.some(c => c.status === 'fail') ? 'var(--danger)' : (checks.some(c => c.status === 'warn') ? 'var(--warn)' : 'var(--ok)');

    let reqTotal = 0, reqWithEv = 0;
    for (const g of goals) {
      for (const cr of (g.criteria || [])) {
        if (cr.required) {
          reqTotal++;
          if ((cr.evidence_count || 0) > 0) reqWithEv++;
        }
      }
    }
    const covFrac = reqTotal ? (reqWithEv / reqTotal) : 0;

    const gaugesCard = el('div', { class: 'card', style: 'margin-bottom:0' },
      el('div', { class: 'card-head' }, el('h2', null, '健康度环形仪表'), statusBadge('只读遥测', 'info')),
      el('div', { class: 'gauge-row' },
        svgRingGauge(freshFrac, freshColor, freshCenter, '入口新鲜度', entry.fresh ? ('上限 ' + maxAge + ' 天') : '需人工核查'),
        svgRingGauge(docFrac, docColor, passCount + '/' + actionable.length, '自检通过率', 'doctor ' + (doc.status || '?')),
        svgRingGauge(covFrac, reqTotal ? 'var(--accent)' : 'var(--muted)', reqTotal ? (Math.round(covFrac * 100) + '%') : '—', '判据证据覆盖', reqTotal ? (reqWithEv + '/' + reqTotal + ' 必达') : '尚无必达判据')
      ),
      el('div', { style: 'display:flex;align-items:center;justify-content:space-between;gap:10px;margin-top:12px;padding-top:10px;border-top:1px solid var(--border);font-size:12px;color:var(--muted)' },
        el('span', null, '自检 20 点阵进度'),
        dotMatrixBar(docFrac, docColor, 20)
      )
    );

    const cells = activity.cells || [];
    const cols = Math.ceil(cells.length / 7) || 12;
    const step = 15, size = 12;
    const padL = 26, padT = 18;
    const svgW = padL + cols * step + 8;
    const svgH = padT + 7 * step + 8;
    const palette = ['var(--surface-alt)', 'rgba(9,105,218,0.28)', 'rgba(9,105,218,0.52)', 'rgba(26,127,55,0.72)', 'var(--ok)'];
    const heatSvg = svgEl('svg', { viewBox: '0 0 ' + svgW + ' ' + svgH, width: '100%', style: 'max-height:142px;display:block' });
    ['一', '三', '五'].forEach((lbl, idx) => {
      const row = idx * 2 + 1;
      heatSvg.appendChild(svgEl('text', { x: '4', y: String(padT + row * step + 9), fill: 'var(--muted)', 'font-size': '9' }, lbl));
    });
    cells.forEach((cell, idx) => {
      const col = Math.floor(idx / 7);
      const row = idx % 7;
      if (row === 0 && (col === 0 || cell.date.slice(8) <= '07')) {
        heatSvg.appendChild(svgEl('text', { x: String(padL + col * step), y: '11', fill: 'var(--muted)', 'font-size': '9', 'font-family': 'var(--mono)' }, cell.date.slice(5, 7) + '月'));
      }
      const rect = svgEl('rect', {
        x: String(padL + col * step), y: String(padT + row * step),
        width: String(size), height: String(size), rx: '2.5',
        fill: palette[cell.level || 0], stroke: 'var(--border)', 'stroke-width': '0.6',
      }, svgEl('title', null, cell.date + ' · Git 提交 ' + cell.commits + ' · 记忆事件 ' + cell.memory));
      heatSvg.appendChild(rect);
    });

    const legend = el('div', { class: 'heat-legend' },
      el('span', null, '少'),
      ...palette.map(bg => el('span', { class: 'heat-swatch', style: 'background:' + bg + ';border:1px solid var(--border)' })),
      el('span', null, '多')
    );

    const heatCard = el('div', { class: 'card', style: 'margin-bottom:0' },
      el('div', { class: 'card-head' },
        el('h2', null, '近 12 周工程记忆活跃热力图'),
        el('div', { class: 'meta-row' },
          statusBadge('提交 ' + (activity.total_commits || 0), 'info'),
          statusBadge('记忆事件 ' + (activity.total_memory_events || 0), 'ok'),
          statusBadge('活跃 ' + (activity.active_days || 0) + ' 天', 'info')
        )
      ),
      heatSvg,
      el('div', { style: 'display:flex;justify-content:space-between;align-items:center;margin-top:8px;font-size:11px;color:var(--muted)' },
        el('span', { class: 'mono' }, (activity.start_date || '') + ' → ' + (activity.end_date || '')),
        legend
      )
    );

    return el('div', { class: 'telemetry-strip' }, gaugesCard, heatCard);
  }

  function shortGraphLabel(node) {
    if (node.type === 'adr') {
      const m = String(node.path || node.id || '').match(/ADR-\d+/i);
      if (m) return m[0].toUpperCase();
    }
    const raw = String(node.title || node.id || '').replace(/^Project Memory\s*/i, '').trim() || String(node.id || '');
    return raw.length > 11 ? (raw.slice(0, 10) + '…') : raw;
  }

  function renderHeader() {
    const repo = DATA.repo || {};
    const overall = (DATA.status && DATA.status.overall) || 'unknown';
    document.getElementById('repo-title').textContent = repo.name || 'Project Memory';
    document.getElementById('version-badge').textContent = 'v' + (DATA.version || '?');
    document.getElementById('head-badge').textContent = repo.git_head ? ('HEAD ' + repo.git_head.slice(0, 7)) : 'workspace (无 Git)';
    const ob = document.getElementById('overall-badge');
    ob.textContent = friendlyStatus(overall);
    ob.title = '原始状态码：' + overall;
    ob.className = 'badge ' + (overall === 'no_blocking_signals' ? 'badge-ok' : 'badge-warn');
    const mb = document.getElementById('mode-badge');
    if (WRITABLE_MODE) {
      mb.textContent = uiMode === 'memory' ? '可直接保存' : '可交互工作台 · 已保护';
      mb.title = '显式启用 --writable · 本机回环 Host/Origin + 随机令牌保护';
      mb.className = 'badge badge-ok';
    } else {
      mb.textContent = LIVE_MODE ? '只读模式' : '离线快照';
      mb.title = LIVE_MODE ? '本机回环只读服务（加 --writable 可解锁表单保存）' : '离线只读静态快照';
      mb.className = 'badge badge-info';
    }
    const wbTab = document.getElementById('tab-btn-workbench');
    if (wbTab) {
      wbTab.textContent = '';
      wbTab.appendChild(document.createTextNode(WRITABLE_MODE ? '工作台操作' : '工作台操作（命令构建）'));
      if (WRITABLE_MODE) wbTab.appendChild(el('span', { class: 'wb-dot', title: '可写模式已启用' }));
    }
    document.getElementById('generated-at').textContent = '生成时间 ' + (DATA.generated_at || '');
    const refreshBtn = document.getElementById('refresh-btn');
    refreshBtn.style.display = LIVE_MODE ? 'inline-block' : 'none';
    document.getElementById('footer-caveat').textContent = WRITABLE_MODE
      ? '本工作台运行在 --serve --writable 回环受控模式：日常写入直接复用核心校验、文件锁与追加式审计链；绝不持有审批私钥、不跳过隔离测试、不强标 Goal achieved 或 Defect verified。'
      : (DATA.caveat || '');
  }

  function switchTab(tabName) {
    if (uiMode !== 'governance') setUiMode('governance');
    activeTab = tabName;
    document.querySelectorAll('.tab').forEach(t => t.classList.toggle('active', t.getAttribute('data-tab') === tabName));
    document.querySelectorAll('.panel').forEach(p => p.classList.toggle('active', p.id === 'panel-' + tabName));
  }

  const SIMPLE_ACTIONS = ['handoff', 'decision', 'reconcile', 'new-doc', 'init'];

  function openWorkbench(actionId, prefill) {
    selectedActionId = actionId;
    if (!SIMPLE_ACTIONS.includes(actionId)) wbSimpleMode = false;
    if (prefill && typeof prefill === 'object') {
      wbFormValues[actionId] = Object.assign(defaultActionState(actionId), wbFormValues[actionId] || {}, prefill);
    }
    switchTab('workbench');
    renderWorkbench();
    const host = document.getElementById('panel-workbench');
    if (host && host.scrollIntoView) host.scrollIntoView({ behavior: 'smooth', block: 'start' });
  }

  function suggestRunId() {
    const now = new Date();
    const pad = n => String(n).padStart(2, '0');
    return 'run-' + now.getFullYear() + pad(now.getMonth() + 1) + pad(now.getDate()) + '-' + pad(now.getHours()) + pad(now.getMinutes()) + pad(now.getSeconds());
  }

  function suggestDocId() {
    const now = new Date();
    const pad = n => String(n).padStart(2, '0');
    return 'DOC-' + now.getFullYear() + pad(now.getMonth() + 1) + pad(now.getDate()) + '-' + pad(now.getHours()) + pad(now.getMinutes());
  }

  function defaultActionState(actionId) {
    const docRoot = ((DATA.repo && DATA.repo.doc_roots) || ['docs'])[0] || 'docs';
    const firstGoal = ((DATA.goals || []).find(g => g.status === 'active') || (DATA.goals || [])[0] || {}).id || '';
    const activeRun = (DATA.runs || []).find(r => ['running', 'queued', 'paused'].includes(r.status)) || (DATA.runs || [])[0] || {};
    const openDefect = (DATA.defects || []).find(d => d.status !== 'verified') || {};
    const headSha = (DATA.repo && DATA.repo.git_head) || '';
    const sug = DATA.workbench_suggestions || {};
    const suggestedTask = sug.suggested_task || 'daily-work';
    const map = {
      handoff: { task: suggestedTask, agent: 'human-workbench', run_id: suggestRunId(), completed: '', remaining: '', blockers: '', evidence: '', base_sha: '' },
      decision: { title: '', topic: 'architecture', issue: '1', owner: 'team', options: '', rationale: '', supersedes: '' },
      'new-doc': { id: suggestDocId(), title: '', kind: 'canonical', status: 'draft', owner: 'team', path: docRoot + '/note.md', issue: '' },
      'goal-create': { id: '', title: '', background: '', outcome: '', owner: 'team', criteria: '', issues: '', adrs: '', constraints: '' },
      'run-start': { goal_id: firstGoal, task: suggestedTask, run_id: suggestRunId(), agent: 'codex', model_provider: 'openai', model_id: 'gpt-5', role: 'executor', status: 'running', branch: '', base_sha: '' },
      'run-checkpoint': { task: activeRun.task || suggestedTask, run_id: activeRun.run_id || '', completed: '', remaining: '', blockers: '', evidence: '', note: '' },
      'run-finish': { task: activeRun.task || suggestedTask, run_id: activeRun.run_id || '', status: 'submitted', head_sha: '', completed: '', remaining: '', blockers: '', evidence: '', next_actions: '', open_questions: '' },
      'defect-update': { defect_id: openDefect.defect_id || '', status: 'fixed', fixed_in_sha: headSha, note: '' },
      init: { install: 'both', profile: 'full', docs_root: '', entry_doc: '' },
      'sync-tooling': { write: false },
      reconcile: {},
    };
    return Object.assign({}, map[actionId] || {});
  }

  async function prefillFromGit(actionId) {
    let sug = DATA.workbench_suggestions || {};
    if (LIVE_MODE) {
      try {
        const resp = await fetch('/api/workbench/suggestions');
        if (resp.ok) {
          sug = await resp.json();
          DATA.workbench_suggestions = sug;
        }
      } catch (_) {}
    }
    const st = getActionState(actionId);
    const ho = sug.suggested_handoff || {};
    if (actionId === 'handoff' || actionId === 'run-checkpoint' || actionId === 'run-finish') {
      if (actionId === 'handoff' && ho.task) st.task = ho.task;
      st.completed = (ho.completed || []).join('\n');
      st.remaining = (ho.remaining || []).join('\n');
      st.evidence = (ho.evidence || []).join('\n');
      wbPrefillNote = sug.source === 'local_git'
        ? ('已根据本地 Git（分支 ' + (sug.branch || 'HEAD') + ' · ' + (sug.changed_files || []).length + ' 个改动文件 · ' + (sug.recent_commits || []).length + ' 条近期提交）自动预填草稿，核对后直接点提交即可。')
        : '当前目录无 Git 提交，已按通用模板预填草稿，请按实际进展微调。';
      renderWorkbench();
    }
  }

  function getActionState(actionId) {
    if (!wbFormValues[actionId]) wbFormValues[actionId] = defaultActionState(actionId);
    return wbFormValues[actionId];
  }

  function shQuote(v) {
    const s = String(v === undefined || v === null ? '' : v);
    if (!s) return '""';
    return /^[A-Za-z0-9_./:@=-]+$/.test(s) ? s : ('"' + s.replace(/\\/g, '\\\\').replace(/"/g, '\\"') + '"');
  }

  function splitLines(v) {
    return String(v || '').split(/\r?\n/).map(s => s.trim()).filter(Boolean);
  }

  function splitCsv(v) {
    return String(v || '').split(/[\r\n,]+/).map(s => s.trim()).filter(Boolean);
  }

  function buildCliPreview(actionId, st, dryRun) {
    const parts = ['project-memory'];
    const addOpt = (flag, val) => { if (val !== undefined && val !== null && String(val).trim() !== '') parts.push(flag, shQuote(String(val).trim())); };
    const addRep = (flag, arr) => { arr.forEach(x => parts.push(flag, shQuote(x))); };
    if (actionId === 'handoff') {
      parts.push('handoff', '--repo', '.');
      addOpt('--task', st.task); addOpt('--agent', st.agent); addOpt('--run-id', st.run_id); addOpt('--base-sha', st.base_sha);
      addRep('--completed', splitLines(st.completed)); addRep('--remaining', splitLines(st.remaining));
      addRep('--blocker', splitLines(st.blockers)); addRep('--evidence', splitLines(st.evidence));
    } else if (actionId === 'decision') {
      parts.push('decision', '--repo', '.');
      addOpt('--title', st.title); addOpt('--topic', st.topic); addOpt('--issue', st.issue);
      addOpt('--owner', st.owner); addOpt('--options', st.options); addOpt('--rationale', st.rationale); addOpt('--supersedes', st.supersedes);
    } else if (actionId === 'new-doc') {
      parts.push('new-doc', '--repo', '.');
      addOpt('--id', st.id); addOpt('--title', st.title); addOpt('--kind', st.kind); addOpt('--status', st.status);
      addOpt('--owner', st.owner); addOpt('--path', st.path); addOpt('--issue', st.issue);
    } else if (actionId === 'goal-create') {
      parts.push('goal', 'create', '--repo', '.');
      addOpt('--id', st.id); addOpt('--title', st.title); addOpt('--background', st.background);
      addOpt('--outcome', st.outcome); addOpt('--owner', st.owner); addOpt('--status', 'proposed');
      addRep('--criterion', splitLines(st.criteria)); addRep('--issue', splitCsv(st.issues));
      addRep('--adr', splitCsv(st.adrs)); addRep('--constraint', splitLines(st.constraints));
      if (dryRun) parts.push('--dry-run');
    } else if (actionId === 'run-start') {
      parts.push('run', 'start', '--repo', '.');
      addOpt('--goal', st.goal_id); addOpt('--task', st.task); addOpt('--run-id', st.run_id);
      addOpt('--agent', st.agent); addOpt('--model-provider', st.model_provider); addOpt('--model-id', st.model_id);
      addOpt('--role', st.role); addOpt('--status', st.status); addOpt('--branch', st.branch); addOpt('--base-sha', st.base_sha);
      if (dryRun) parts.push('--dry-run');
    } else if (actionId === 'run-checkpoint') {
      parts.push('run', 'checkpoint', '--repo', '.');
      addOpt('--task', st.task); addOpt('--run-id', st.run_id); addOpt('--note', st.note);
      addRep('--completed', splitLines(st.completed)); addRep('--remaining', splitLines(st.remaining));
      addRep('--blocker', splitLines(st.blockers)); addRep('--evidence', splitLines(st.evidence));
    } else if (actionId === 'run-finish') {
      parts.push('run', 'finish', '--repo', '.');
      addOpt('--task', st.task); addOpt('--run-id', st.run_id); addOpt('--status', st.status); addOpt('--head-sha', st.head_sha);
      addRep('--completed', splitLines(st.completed)); addRep('--remaining', splitLines(st.remaining));
      addRep('--blocker', splitLines(st.blockers)); addRep('--evidence', splitLines(st.evidence));
      addRep('--next-action', splitLines(st.next_actions)); addRep('--open-question', splitLines(st.open_questions));
      if (dryRun) parts.push('--dry-run');
    } else if (actionId === 'defect-update') {
      parts.push('defect', 'update', '--repo', '.');
      addOpt('--id', st.defect_id); addOpt('--status', st.status); addOpt('--fixed-in-sha', st.fixed_in_sha); addOpt('--note', st.note);
      if (dryRun) parts.push('--dry-run');
    } else if (actionId === 'init') {
      parts.push('init', '--repo', '.');
      addOpt('--install', st.install); addOpt('--profile', st.profile); addOpt('--docs-root', st.docs_root); addOpt('--entry-doc', st.entry_doc);
    } else if (actionId === 'sync-tooling') {
      parts.push('sync-tooling', '--repo', '.');
      if (st.write && !dryRun) parts.push('--write');
    } else if (actionId === 'reconcile') {
      parts.push('reconcile', '--repo', '.');
    }
    return parts.join(' ');
  }

  const WB_CATALOG = [
    { group: '日常记忆写入', id: 'handoff', label: '写任务交接', tag: 'handoff', badge: '幂等不覆盖', dryRun: false,
      desc: '为当前会话留下结构化交接记录（状态固定为 reported_unverified），供下一位人或 Agent 无损接手。' },
    { group: '日常记忆写入', id: 'decision', label: '记架构决策', tag: 'decision', badge: '固定 proposed', dryRun: false,
      desc: '自动分配 ADR 编号并在配置目录生成 Proposed 状态决策草稿，不自动批准。' },
    { group: '日常记忆写入', id: 'new-doc', label: '新建文档骨架', tag: 'new-doc', badge: '绝不覆盖已有文件', dryRun: false,
      desc: '在规范文档根目录下按固定 frontmatter 生成 canonical（draft/in_flight）或 evidence 文档骨架。' },
    { group: '目标、执行与缺陷', id: 'goal-create', label: '创建目标草案', tag: 'goal create', badge: '仅允许 proposed', dryRun: true,
      desc: '起草带必达成功标准（Success Criteria）的目标草案；审批或达成需另经人工核验流程。' },
    { group: '目标、执行与缺陷', id: 'run-start', label: '登记执行', tag: 'run start', badge: '可恢复执行', dryRun: true,
      desc: '为指定 Goal 登记一次可恢复的 Agent/人工执行记录，绑定当前 Git 基线。' },
    { group: '目标、执行与缺陷', id: 'run-checkpoint', label: '写入检查点', tag: 'checkpoint', badge: '不可变追加', dryRun: false,
      desc: '为活跃执行追加带序号的不可变检查点，防止长任务中断丢失上下文。' },
    { group: '目标、执行与缺陷', id: 'run-finish', label: '结束执行交接', tag: 'run finish', badge: '生成 1.2 交接', dryRun: true,
      desc: '结束一次执行并写入 1.2 交接记录（submitted/failed/cancelled），不能直接置为 verified。' },
    { group: '目标、执行与缺陷', id: 'defect-update', label: '更新缺陷状态', tag: 'defect update', badge: '禁止直标 verified', dryRun: true,
      desc: '按状态机推进缺陷（fixed 时需提供存在的修复提交 SHA）；闭环 verified 只能来自独立通过验证。' },
    { group: '初始化与一致性', id: 'init', label: '初始化 / 补装 Skill', tag: 'init', badge: '非破坏初始化', dryRun: false,
      desc: '在空仓库或已有文档仓库（overlay）中非破坏性地初始化 .project-memory 与 Skill 副本。' },
    { group: '初始化与一致性', id: 'sync-tooling', label: '同步仓库工具副本', tag: 'sync-tooling', badge: '支持预览/写入', dryRun: true,
      desc: '预览或刷新 .project-memory/tooling 离线副本，不覆盖 .agents/.claude Skill 且不删 extra 文件。' },
    { group: '初始化与一致性', id: 'reconcile', label: '全仓一致性对账', tag: 'reconcile', badge: '只读核对', dryRun: false,
      desc: '跨 Goal、Run、Verification、Defect 与文档执行一致性对账，实时输出需关注的阻塞项与建议动作。' },
  ];

  async function submitWorkbenchAction(actionId, dryRunOverride) {
    if (!WRITABLE_MODE || wbBusy) return;
    const st = Object.assign({}, getActionState(actionId));
    const payload = {};
    if (actionId === 'sync-tooling') {
      payload.write = dryRunOverride ? false : Boolean(st.write);
    } else if (actionId !== 'reconcile') {
      for (const [k, v] of Object.entries(st)) {
        if (v !== '' && v !== null && v !== undefined) payload[k] = v;
      }
      if (typeof dryRunOverride === 'boolean') payload.dry_run = dryRunOverride;
    }
    wbBusy = true;
    renderWorkbench();
    try {
      const resp = await fetch('/api/actions/' + encodeURIComponent(actionId), {
        method: 'POST',
        headers: {
          'Content-Type': 'application/json',
          'X-PM-Write-Token': WRITE_TOKEN || '',
        },
        body: JSON.stringify(payload),
      });
      const body = await resp.json();
      const entry = {
        at: new Date().toLocaleTimeString(),
        action: actionId,
        ok: resp.ok && body.ok === true,
        status: resp.status,
        dryRun: Boolean(body.dry_run),
        payload: body,
      };
      wbLastResult = entry;
      wbHistory.unshift(entry);
      if (wbHistory.length > 15) wbHistory.pop();
      if (entry.ok && !entry.dryRun && actionId !== 'reconcile') {
        const dashResp = await fetch('/api/dashboard');
        if (dashResp.ok) {
          DATA = await dashResp.json();
          if (actionId === 'handoff' || actionId === 'run-start') {
            wbFormValues[actionId].run_id = suggestRunId();
          }
          renderAll();
          return;
        }
      }
    } catch (err) {
      wbLastResult = {
        at: new Date().toLocaleTimeString(),
        action: actionId,
        ok: false,
        status: 0,
        dryRun: Boolean(dryRunOverride),
        payload: { code: 'NETWORK_ERROR', message: String(err) },
      };
      wbHistory.unshift(wbLastResult);
    } finally {
      wbBusy = false;
      renderWorkbench();
    }
  }

  function renderActionOutcome(entry) {
    if (!entry) return null;
    const p = entry.payload || {};
    if (!entry.ok) {
      return el('div', { class: 'wb-feedback err', style: 'margin-top:0;margin-bottom:14px', id: 'wb-outcome' },
        el('div', { style: 'display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px' },
          statusBadge('执行失败 · HTTP ' + entry.status, 'danger'),
          p.code ? el('span', { class: 'mono' }, p.code) : null,
          el('span', { class: 'mono', style: 'color:var(--muted)' }, entry.at)
        ),
        el('div', { style: 'font-weight:600;margin-bottom:4px' }, p.message || '请求被拒绝或参数校验未通过'),
        p.next_command ? el('div', { class: 'mono', style: 'font-size:12px;color:var(--muted)' }, '建议：' + p.next_command) : null
      );
    }
    const res = p.result || {};
    const summaryBits = [];
    if (res.path) summaryBits.push('文件：' + res.path);
    if (res.stored_at) summaryBits.push('已写入：' + res.stored_at);
    if (res.goal && res.goal.id) summaryBits.push('Goal：' + res.goal.id + ' (' + res.goal.status + ')');
    if (res.run && res.run.run_id) summaryBits.push('Run：' + res.run.run_id + ' (' + res.run.status + ')');
    if (res.defect && res.defect.defect_id) summaryBits.push('Defect：' + res.defect.defect_id + ' → ' + res.defect.status);
    if (res.created && Array.isArray(res.created)) summaryBits.push('新建文件：' + res.created.length + ' 个');
    if (res.kind === 'tooling_sync_report') {
      summaryBits.push('新增 ' + (res.added || []).length + ' / 变更 ' + (res.changed || []).length + ' / 已写入 ' + (res.written || []).length + ' / 未变 ' + (res.unchanged || 0));
    }
    if (res.kind === 'knowledge_reconciliation' || res.items) {
      const c = res.counts || {};
      summaryBits.push('对账发现：High ' + (c.high || 0) + ' / Med ' + (c.medium || 0) + ' / Low ' + (c.low || 0));
    }
    const detailsEl = el('details', { style: 'margin-top:8px' },
      el('summary', { style: 'cursor:pointer;font-size:12px;color:var(--muted)' }, '展开完整 JSON 回执'),
      el('pre', { class: 'code-block', style: 'margin-top:6px;max-height:240px;overflow:auto' }, JSON.stringify(res, null, 2))
    );
    const box = el('div', { class: 'wb-feedback ' + (entry.dryRun ? 'info' : 'ok'), style: 'margin-top:0;margin-bottom:14px', id: 'wb-outcome' },
      el('div', { style: 'display:flex;align-items:center;gap:8px;flex-wrap:wrap;margin-bottom:6px' },
        statusBadge(entry.dryRun ? '预览完成（未落盘）' : '已写入并刷新看板', entry.dryRun ? 'warn' : 'ok'),
        el('span', { class: 'mono' }, entry.action),
        el('span', { class: 'mono', style: 'color:var(--muted)' }, entry.at)
      ),
      summaryBits.length ? el('div', { class: 'mono', style: 'font-weight:600;margin-bottom:6px' }, summaryBits.join(' · ')) : null
    );
    if (res.warnings && res.warnings.length) {
      box.appendChild(el('div', { style: 'font-size:12px;margin-bottom:6px' }, '提醒：' + res.warnings.join('；')));
    }
    if (res.items && Array.isArray(res.items) && res.items.length) {
      const rRows = res.items.slice(0, 15).map(it => [
        statusBadge(it.severity || '—', checkLevel(it.severity)),
        el('span', { class: 'mono nowrap' }, it.code || '—'),
        it.message || '—',
        it.action || '—',
      ]);
      box.appendChild(el('div', { style: 'margin-top:8px;background:var(--surface);border-radius:8px;padding:6px' },
        makeTable(['级别', '规则码', '说明', '建议动作'], rRows, '无对账异常。')
      ));
    }
    box.appendChild(detailsEl);
    return box;
  }

  function renderWorkbenchForm(spec) {
    const st = getActionState(spec.id);
    const grid = el('div', { class: 'wb-form-grid' });
    const advGrid = el('div', { class: 'wb-form-grid' });
    let advCount = 0;
    const cliTextNode = el('div', { class: 'cmd-text', id: 'wb-cli-preview' }, buildCliPreview(spec.id, st, false));

    function updateCli() {
      cliTextNode.textContent = buildCliPreview(spec.id, st, false);
    }

    function addInput(key, label, opts) {
      opts = opts || {};
      const targetGrid = opts.advanced ? advGrid : grid;
      if (opts.advanced) advCount += 1;
      const wrap = el('div', { class: 'wb-field' + (opts.full ? ' full' : '') });
      const cleanLabel = label.replace(/\*$/, '').trim();
      const lbl = el('label', { class: 'wb-label', for: 'wb-f-' + key },
        el('span', null, cleanLabel, label.includes('*') ? el('span', { class: 'wb-req' }, '*') : null),
        opts.hint ? el('span', { class: 'wb-help' }, opts.hint) : null
      );
      wrap.appendChild(lbl);
      let ctrl;
      if (opts.kind === 'textarea') {
        ctrl = el('textarea', { class: 'wb-textarea mono', id: 'wb-f-' + key, placeholder: opts.placeholder || '' });
        ctrl.value = st[key] || '';
        ctrl.addEventListener('input', () => { st[key] = ctrl.value; updateCli(); });
      } else if (opts.kind === 'select') {
        ctrl = el('select', { class: 'wb-select', id: 'wb-f-' + key });
        (opts.options || []).forEach(opt => {
          const val = typeof opt === 'string' ? opt : opt.value;
          const txt = typeof opt === 'string' ? opt : opt.label;
          const o = el('option', { value: val }, txt);
          if (String(st[key]) === String(val)) o.selected = true;
          ctrl.appendChild(o);
        });
        ctrl.addEventListener('change', () => {
          st[key] = ctrl.value;
          if (opts.onChange) opts.onChange(ctrl.value);
          updateCli();
        });
      } else if (opts.kind === 'checkbox') {
        const chk = el('input', { type: 'checkbox', id: 'wb-f-' + key });
        chk.checked = Boolean(st[key]);
        chk.addEventListener('change', () => { st[key] = chk.checked; updateCli(); });
        ctrl = el('label', { style: 'display:flex;align-items:center;gap:8px;font-weight:400;cursor:pointer' }, chk, opts.checkLabel || cleanLabel);
      } else {
        ctrl = el('input', { class: 'wb-input' + (opts.mono ? ' mono' : ''), id: 'wb-f-' + key, type: opts.type || 'text', placeholder: opts.placeholder || '' });
        ctrl.value = st[key] || '';
        ctrl.addEventListener('input', () => { st[key] = ctrl.value; updateCli(); });
      }
      wrap.appendChild(ctrl);
      if (opts.extra) wrap.appendChild(opts.extra);
      targetGrid.appendChild(wrap);
    }

    let prefillBar = null;
    if (spec.id === 'handoff' || spec.id === 'run-checkpoint' || spec.id === 'run-finish') {
      const sug = DATA.workbench_suggestions || {};
      const hintText = wbPrefillNote || (sug.source === 'local_git'
        ? ('检测到本地 Git（分支 ' + (sug.branch || 'HEAD') + ' · ' + (sug.changed_files || []).length + ' 个改动文件）：无需 API Key，可一键按本地改动生成交接草稿。')
        : '无需 API Key：可一键填入标准交接模板草稿，修改两句即可保存。');
      prefillBar = el('div', { class: 'wb-prefill-bar' },
        el('div', null, el('strong', null, '本地智能预填：'), hintText),
        el('button', { type: 'button', class: 'btn btn-primary btn-sm', id: 'wb-git-prefill-btn', onclick: () => prefillFromGit(spec.id) }, '✨ 从当前 Git 改动一键预填草稿')
      );
    }

    if (spec.id === 'handoff') {
      addInput('completed', '本次完成了什么（每行一条）*', { kind: 'textarea', full: true, placeholder: '例如：完成登录接口校验并补齐单测（至少填已完成或剩余其一）' });
      addInput('remaining', '接下来还要做什么（每行一条）', { kind: 'textarea', full: true, placeholder: '例如：补充异常分支回归并更新文档' });
      addInput('task', '任务 ID *', { advanced: true, placeholder: '已自动填分支名或 daily-work', mono: true });
      addInput('agent', '执行者 / Agent *', { advanced: true, placeholder: '默认 human-workbench', mono: true });
      addInput('run_id', '本次记录 ID (run_id) *', { advanced: true, placeholder: '自动生成时间戳', mono: true });
      addInput('base_sha', 'Base SHA（可选）', { advanced: true, placeholder: '留空自动读取当前 Git HEAD', hint: '40 位提交 SHA', mono: true });
      addInput('blockers', '阻塞项（可选，每行一条）', { advanced: true, kind: 'textarea', placeholder: '外部依赖或风险' });
      addInput('evidence', '证据引用（可选，每行一条）', { advanced: true, kind: 'textarea', placeholder: '文件路径、日志或测试输出指针' });
    } else if (spec.id === 'decision') {
      addInput('title', '决策标题 *', { full: true, placeholder: '例如：采用本地回环令牌保护工作台写入' });
      addInput('topic', '所属主题 *', { placeholder: '例如 architecture / security / ui', mono: true });
      addInput('owner', '负责人 *', { placeholder: '例如 team 或姓名/邮箱' });
      addInput('rationale', '为什么这么选（提议与理由）*', { kind: 'textarea', full: true, placeholder: '简述方案内容、选择原因与边界约束' });
      addInput('issue', '关联 Issue 编号 *', { advanced: true, type: 'number', placeholder: '无 Issue 保留默认 1 即可', hint: '个人项目保留 1 即可', mono: true });
      addInput('supersedes', '替代旧 ADR（可选）', { advanced: true, placeholder: '例如 ADR-0002', mono: true });
      addInput('options', '备选方案（可选）', { advanced: true, kind: 'textarea', full: true, placeholder: '方案 A vs 方案 B 的权衡' });
    } else if (spec.id === 'new-doc') {
      const docRoot = ((DATA.repo && DATA.repo.doc_roots) || ['docs'])[0] || 'docs';
      addInput('title', '文档标题 *', { full: true, placeholder: '例如：本地工作台使用指南' });
      addInput('kind', '文档类型 *', {
        kind: 'select',
        options: [{ value: 'canonical', label: '规范文档（canonical）' }, { value: 'evidence', label: '证据记录（evidence）' }],
        onChange: val => {
          st.status = val === 'evidence' ? 'evidence' : 'draft';
          renderWorkbench();
        },
      });
      addInput('owner', '负责人 *', { placeholder: '例如 team' });
      addInput('path', '保存路径（.md）*', { full: true, mono: true, placeholder: docRoot + '/architecture/topic.md', hint: '须在 ' + ((DATA.repo && DATA.repo.doc_roots) || ['docs']).join(', ') + ' 下且以 .md 结尾' });
      const statusOpts = st.kind === 'evidence'
        ? [{ value: 'evidence', label: 'evidence（证据）' }]
        : [{ value: 'draft', label: 'draft（草稿）' }, { value: 'in_flight', label: 'in_flight（撰写中）' }];
      if (!statusOpts.some(o => o.value === st.status)) st.status = statusOpts[0].value;
      addInput('id', '文档 ID *', { advanced: true, placeholder: '已自动生成 DOC-时间戳', mono: true });
      addInput('status', '初始状态 *', { advanced: true, kind: 'select', options: statusOpts });
      addInput('issue', '关联 Issue（可选）', { advanced: true, type: 'number', placeholder: '正整数', mono: true });
    } else if (spec.id === 'goal-create') {
      addInput('id', '目标编号 (Goal ID) *', { placeholder: '例如 G-AUTH-001', mono: true });
      addInput('owner', '负责人 *', { placeholder: '例如 team' });
      addInput('title', '目标标题 *', { full: true, placeholder: '例如：补齐登录接口认证与单测' });
      addInput('outcome', '达成后是什么样（预期结果）*', { full: true, placeholder: '明确可核验的产出状态' });
      addInput('criteria', '必达成功标准 *（每行一条）', { kind: 'textarea', full: true, placeholder: '未授权请求统一返回 401\n自动化回归测试全部通过' });
      addInput('background', '背景说明（可选）', { advanced: true, full: true, placeholder: '为什么设立该目标' });
      addInput('issues', '关联 Issues（可选，逗号分隔）', { advanced: true, placeholder: '例如 78, 79', mono: true });
      addInput('adrs', '关联 ADRs（可选，逗号分隔）', { advanced: true, placeholder: '例如 ADR-0001, ADR-0005', mono: true });
      addInput('constraints', '约束条件（可选，每行一条）', { advanced: true, kind: 'textarea', full: true, placeholder: '零运行时第三方依赖' });
    } else if (spec.id === 'run-start') {
      const goals = DATA.goals || [];
      if (goals.length) {
        addInput('goal_id', '所属目标 (Goal) *', {
          kind: 'select',
          options: goals.map(g => ({ value: g.id, label: g.id + ' · ' + g.title + ' [' + friendlyStatus(g.status) + ']' })),
        });
      } else {
        addInput('goal_id', '所属 Goal ID *', { placeholder: '需先创建 Goal', mono: true });
      }
      addInput('task', '任务 ID *', { placeholder: '例如 T-150 或 80', mono: true });
      addInput('agent', '执行者 / Agent *', { placeholder: '例如 codex / human', mono: true });
      addInput('model_provider', '模型提供方 *', { placeholder: '例如 openai / google / human', mono: true });
      addInput('model_id', '模型 ID *', { placeholder: '例如 gpt-5 / gemini / manual', mono: true });
      addInput('run_id', 'Run ID *', { advanced: true, placeholder: '自动生成时间戳', mono: true });
      addInput('role', '角色 role', { advanced: true, kind: 'select', options: ['executor', 'verifier'] });
      addInput('status', '初始状态', { advanced: true, kind: 'select', options: ['running', 'queued', 'paused'] });
      addInput('branch', '分支（可选）', { advanced: true, placeholder: '留空自动检测当前分支', mono: true });
      addInput('base_sha', 'Base SHA（可选）', { advanced: true, placeholder: '留空自动读取当前 HEAD', mono: true });
    } else if (spec.id === 'run-checkpoint' || spec.id === 'run-finish') {
      const activeRuns = (DATA.runs || []).filter(r => ['running', 'queued', 'paused'].includes(r.status));
      if (activeRuns.length) {
        const pickerWrap = el('div', { class: 'wb-field full' });
        pickerWrap.appendChild(el('label', { class: 'wb-label' },
          el('span', null, '从当前进行中的执行快速选择'),
          el('span', { class: 'wb-help' }, activeRuns.length + ' 条进行中')
        ));
        const picker = el('select', { class: 'wb-select' });
        picker.appendChild(el('option', { value: '' }, '— 选择一条执行自动填入 task / run_id —'));
        activeRuns.forEach(r => {
          const o = el('option', { value: r.task + '\u0000' + r.run_id }, r.run_id + ' · task ' + r.task + ' (' + friendlyStatus(r.status) + ' · ' + r.agent + ')');
          if (st.task === r.task && st.run_id === r.run_id) o.selected = true;
          picker.appendChild(o);
        });
        picker.addEventListener('change', () => {
          if (!picker.value) return;
          const [t, r] = picker.value.split('\u0000');
          st.task = t; st.run_id = r;
          renderWorkbench();
        });
        pickerWrap.appendChild(picker);
        grid.appendChild(pickerWrap);
      }
      addInput('task', '任务 ID *', { placeholder: '对应的 task ID', mono: true });
      addInput('run_id', 'Run ID *', { placeholder: '对应的 run_id', mono: true });
      if (spec.id === 'run-finish') {
        addInput('status', '收尾状态 *', { kind: 'select', options: [{ value: 'submitted', label: '已提交（submitted）' }, { value: 'failed', label: '失败（failed）' }, { value: 'cancelled', label: '已取消（cancelled）' }] });
        addInput('head_sha', 'Head SHA（可选）', { advanced: true, placeholder: '留空自动读取当前 HEAD', mono: true });
      } else {
        addInput('note', '检查点备注（可选）', { full: true, placeholder: '本次阶段性进展或中断原因' });
      }
      addInput('completed', '本次已完成（每行一条）', { kind: 'textarea', full: true, placeholder: '已完成项' });
      addInput('remaining', '剩余工作（每行一条）', { kind: 'textarea', full: true, placeholder: '待继续项' });
      addInput('blockers', '阻塞项（可选，每行一条）', { advanced: true, kind: 'textarea', placeholder: '阻塞说明' });
      addInput('evidence', '证据指针（可选，每行一条）', { advanced: true, kind: 'textarea', placeholder: '测试或日志路径' });
      if (spec.id === 'run-finish') {
        addInput('next_actions', '下一步建议（可选，每行一条）', { advanced: true, kind: 'textarea', placeholder: '供验证者或下一位接手人执行的步骤' });
        addInput('open_questions', '未决问题（可选，每行一条）', { advanced: true, kind: 'textarea', placeholder: '待人工确认的疑问' });
      }
    } else if (spec.id === 'defect-update') {
      const defects = (DATA.defects || []).filter(d => d.status !== 'verified');
      if (defects.length) {
        addInput('defect_id', '目标缺陷 *', {
          kind: 'select',
          options: defects.map(d => ({ value: d.defect_id, label: d.defect_id + ' [' + friendlyStatus(d.severity) + ' · ' + friendlyStatus(d.status) + '] ' + (d.summary || '').slice(0, 36) })),
        });
      } else {
        addInput('defect_id', 'Defect ID *', { placeholder: '当前暂无未闭环缺陷，可手填 ID', mono: true });
      }
      addInput('status', '目标状态 *', {
        kind: 'select',
        options: [
          { value: 'fixed', label: '已修复待复验（fixed，需提供提交 SHA）' },
          { value: 'wontfix', label: '暂不修复（wontfix）' },
          { value: 'closed', label: '关闭（closed）' },
          { value: 'open', label: '重新打开（open）' },
        ],
        hint: '最终关闭（verified）只能由独立复验产生',
      });
      const headSha = (DATA.repo && DATA.repo.git_head) || '';
      const fillBtn = headSha ? el('button', {
        type: 'button', class: 'btn btn-sm', style: 'margin-top:4px;align-self:flex-start',
        onclick: () => { st.fixed_in_sha = headSha; renderWorkbench(); },
      }, '填入当前 HEAD (' + headSha.slice(0, 7) + ')') : null;
      addInput('fixed_in_sha', '修复提交 SHA（标 fixed 时必填）', { full: true, mono: true, placeholder: '完整的 40 位 Git commit SHA', extra: fillBtn });
      addInput('note', '变更说明（可选）', { kind: 'textarea', full: true, placeholder: '说明修复内容或状态变更原因' });
    } else if (spec.id === 'init') {
      addInput('install', 'AI Skill 安装位置', {
        kind: 'select',
        options: [
          { value: 'both', label: '推荐：同时安装到 .agents 与 .claude（both）' },
          { value: 'agents', label: '仅 .agents/skills（agents）' },
          { value: 'claude', label: '仅 .claude/skills（claude）' },
          { value: 'none', label: '暂不安装 Skill 副本（none）' },
        ],
      });
      addInput('profile', '接入模式', {
        kind: 'select',
        options: [
          { value: 'full', label: '全新仓库：自动建立标准文档结构（full）' },
          { value: 'overlay', label: '已有文档老仓库：保留原结构轻量接入（overlay）' },
        ],
      });
      addInput('docs_root', '规范文档根目录（可选）', { advanced: true, placeholder: '默认 docs；已有 doc/ 时须显式填 doc', mono: true });
      addInput('entry_doc', '已有入口文档路径（仅 overlay）', { advanced: true, placeholder: '例如 docs/OVERVIEW.md', mono: true });
    } else if (spec.id === 'sync-tooling') {
      addInput('write', '同步写入开关', {
        kind: 'checkbox', full: true,
        checkLabel: '勾选以实际写入 .project-memory/tooling（不勾选则仅预览差异）',
      });
    } else if (spec.id === 'reconcile') {
      grid.appendChild(el('div', { class: 'wb-field full' },
        el('div', { class: 'wb-feedback info', style: 'margin-top:0' },
          '全仓一致性体检为纯只读核对：一键交叉检查项目入口、目标、执行、验证、缺陷与文档新鲜度，绝不修改任何文件。')
      ));
    }

    const advDetails = advCount > 0
      ? el('details', { class: 'wb-advanced', id: 'wb-advanced-fields' },
          el('summary', null, '高级字段（' + advCount + ' 项，已自动填入合理默认值，按需展开修改）'),
          advGrid
        )
      : null;

    const cliCopyBtn = el('button', { type: 'button', class: 'btn' }, '复制');
    cliCopyBtn.addEventListener('click', () => {
      const cmd = cliTextNode.textContent;
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(cmd).then(() => {
          cliCopyBtn.textContent = '已复制';
          setTimeout(() => { cliCopyBtn.textContent = '复制'; }, 1200);
        }).catch(() => {});
      }
    });
    const cliRow = el('div', { class: 'cmd-row', style: 'margin-top:14px;margin-bottom:0' },
      el('div', null,
        el('div', { style: 'font-size:11px;color:var(--muted);margin-bottom:3px' }, '等效 CLI 命令（实时同步，不写命令行也能直接点下方按钮）'),
        cliTextNode
      ),
      cliCopyBtn
    );

    const btnRow = el('div', { class: 'wb-actions-row' });
    if (WRITABLE_MODE) {
      const execLabel = spec.id === 'reconcile' ? '运行全仓体检' : (spec.id === 'sync-tooling' ? (st.write ? '执行同步写入' : '预览工具差异') : '执行并刷新看板');
      btnRow.appendChild(el('button', {
        type: 'button', class: 'btn btn-primary', id: 'wb-submit-btn', disabled: wbBusy ? 'disabled' : null,
        onclick: () => submitWorkbenchAction(spec.id, false),
      }, wbBusy ? '执行中...' : execLabel));
      if (spec.dryRun) {
        btnRow.appendChild(el('button', {
          type: 'button', class: 'btn', id: 'wb-dryrun-btn', disabled: wbBusy ? 'disabled' : null,
          onclick: () => submitWorkbenchAction(spec.id, true),
        }, '仅预览（Dry-run）'));
      }
      btnRow.appendChild(el('button', {
        type: 'button', class: 'btn',
        onclick: () => { wbPrefillNote = ''; wbFormValues[spec.id] = defaultActionState(spec.id); renderWorkbench(); },
      }, '重置表单'));
    } else {
      const unlockCmd = 'project-memory dashboard --repo . --serve --writable';
      btnRow.appendChild(el('button', { type: 'button', class: 'btn btn-primary', disabled: 'disabled' }, '直接执行（需 --serve --writable）'));
      btnRow.appendChild(el('span', { style: 'font-size:12px;color:var(--muted)' }, '当前为只读模式，可复制上方等效命令，或用下列命令开启受控写入工作台：'));
      btnRow.appendChild(el('code', { class: 'mono wb-code' }, unlockCmd));
      btnRow.appendChild(copyButton(unlockCmd));
    }

    return el('div', { class: 'card' },
      el('div', { class: 'card-head' },
        el('div', null,
          el('h2', null, spec.label + '（' + spec.tag + '）'),
          el('div', { style: 'font-size:12px;color:var(--muted);margin-top:3px' }, spec.desc)
        ),
        statusBadge(spec.badge, WRITABLE_MODE ? 'ok' : 'info')
      ),
      prefillBar,
      grid,
      advDetails,
      cliRow,
      btnRow
    );
  }

  function renderWorkbench() {
    const host = document.getElementById('panel-workbench');
    if (!host) return;
    host.textContent = '';

    const modePills = el('div', { class: 'wb-mode-pills', id: 'wb-mode-toggle' },
      el('button', {
        type: 'button',
        class: 'wb-mode-pill' + (wbSimpleMode ? ' active' : ''),
        id: 'wb-mode-simple',
        onclick: () => {
          wbSimpleMode = true;
          if (!SIMPLE_ACTIONS.includes(selectedActionId)) selectedActionId = 'handoff';
          renderWorkbench();
        },
      }, '新手极简模式（日常常用）'),
      el('button', {
        type: 'button',
        class: 'wb-mode-pill' + (!wbSimpleMode ? ' active' : ''),
        id: 'wb-mode-expert',
        onclick: () => { wbSimpleMode = false; renderWorkbench(); },
      }, '完整专家模式（全部 11 项）')
    );

    if (WRITABLE_MODE) {
      host.appendChild(el('div', { class: 'wb-banner writable' },
        el('div', null,
          el('strong', null, '可交互本地工作台已启用（--serve --writable）'),
          el('div', { style: 'font-size:12px;color:var(--muted);margin-top:2px' },
            '本机回环 + 同源校验 + 内存随机令牌已激活；日常操作零命令行门槛，绝不触碰审批私钥。')
        ),
        el('div', { class: 'meta-row' }, modePills, statusBadge('受控可写模式', 'ok'))
      ));
    } else {
      host.appendChild(el('div', { class: 'wb-banner readonly' },
        el('div', null,
          el('strong', null, '当前为只读模式（命令构建器）：'),
          el('span', { style: 'font-size:12px;color:var(--muted)' }, '填表即得可直接复制的命令；如需浏览器内点击直接落盘，加 --serve --writable 启动即可。')
        ),
        el('div', { class: 'meta-row' }, modePills, copyButton('project-memory dashboard --repo . --serve --writable'))
      ));
    }

    const visibleItems = wbSimpleMode
      ? WB_CATALOG.filter(item => {
          if (item.id === 'init') return Boolean(DATA.repo && !DATA.repo.initialized);
          return ['handoff', 'decision', 'reconcile', 'new-doc'].includes(item.id);
        })
      : WB_CATALOG;

    const nav = el('aside', { class: 'wb-nav' });
    let lastGroup = '';
    for (const item of visibleItems) {
      const grp = wbSimpleMode ? '3 分钟日常高频（4 项）' : item.group;
      if (grp !== lastGroup) {
        lastGroup = grp;
        nav.appendChild(el('div', { class: 'wb-group-title' }, grp));
      }
      nav.appendChild(el('button', {
        type: 'button',
        class: 'wb-nav-item' + (selectedActionId === item.id ? ' active' : ''),
        'data-action': item.id,
        onclick: () => { selectedActionId = item.id; wbPrefillNote = ''; renderWorkbench(); },
      }, el('span', null, item.label), el('span', { class: 'wb-nav-tag' }, item.tag)));
    }
    if (wbSimpleMode) {
      nav.appendChild(el('button', {
        type: 'button',
        class: 'btn',
        id: 'wb-expand-expert-btn',
        style: 'width:100%;margin-top:10px;text-align:center',
        onclick: () => { wbSimpleMode = false; renderWorkbench(); },
      }, '展开团队进阶功能（+7 项）'));
    }

    const spec = WB_CATALOG.find(x => x.id === selectedActionId) || visibleItems[0] || WB_CATALOG[0];
    const rightCol = el('div', null);
    const outcomeEl = renderActionOutcome(wbLastResult);
    if (outcomeEl) rightCol.appendChild(outcomeEl);
    rightCol.appendChild(renderWorkbenchForm(spec));

    if (wbHistory.length) {
      const hRows = wbHistory.map(h => [
        el('span', { class: 'mono nowrap' }, h.at),
        el('span', { class: 'mono nowrap' }, h.action),
        statusBadge(h.ok ? (h.dryRun ? '预览通过' : '已写入') : ('失败 ' + h.status), h.ok ? (h.dryRun ? 'warn' : 'ok') : 'danger'),
        el('span', { class: 'mono' }, (h.payload && (h.payload.cli_equivalent || h.payload.message)) || '—'),
      ]);
      rightCol.appendChild(el('div', { class: 'card' },
        el('div', { class: 'card-head' }, el('h2', null, '本次会话操作记录'), statusBadge(wbHistory.length + ' 条', 'info')),
        makeTable(['时间', '动作', '结果', '等效命令 / 说明'], hRows, '尚无操作记录。')
      ));
    }

    host.appendChild(el('div', { class: 'wb-layout' }, nav, rightCol));

    const redlines = DATA.workbench_redlines || [];
    if (redlines.length) {
      host.appendChild(el('div', { class: 'card', style: 'margin-top:16px' },
        el('div', { class: 'card-head' }, el('h2', null, '工作台安全与治理红线（永久保持）'), statusBadge('Fail-Closed', 'danger')),
        el('div', { class: 'wb-redline-grid' }, ...redlines.map(r =>
          el('div', { class: 'wb-redline-item' },
            el('div', { style: 'font-size:12px;font-weight:700;margin-bottom:4px' }, r.title),
            el('div', { style: 'font-size:12px;color:var(--muted)' }, r.detail)
          )
        ))
      ));
    }
  }

  function renderKpis() {
    const host = document.getElementById('kpi-grid');
    host.textContent = '';
    const st = DATA.status || {};
    const sum = st.summary || {};
    const entry = st.entry || {};
    const doc = DATA.doctor || {};
    const cards = [
      {
        label: '入口文档',
        value: entry.fresh ? '正常' : '需处理',
        level: entry.fresh ? 'ok' : 'danger',
        sub: entry.path ? (entry.path + (entry.age_days !== null && entry.age_days !== undefined ? (' · ' + entry.age_days + ' 天前核查') : '')) : '未配置 entry_doc',
      },
      {
        label: '目标（Goals）',
        value: String((DATA.goals || []).length),
        level: sum.blocked_goals ? 'danger' : 'ok',
        sub: '活跃 ' + (sum.active_goals || 0) + ' / 待批准 ' + (sum.proposed_goals || 0) + ' / 阻塞 ' + (sum.blocked_goals || 0),
      },
      {
        label: '活跃执行（Runs）',
        value: String(sum.active_runs || 0),
        level: 'info',
        sub: '最近记录共 ' + (DATA.runs || []).length + ' 条',
      },
      {
        label: '待复核验证',
        value: String((st.verification_reviews || []).length),
        level: (st.verification_reviews || []).length ? 'warn' : 'ok',
        sub: '全部验证记录 ' + (DATA.verifications || []).length + ' 条',
      },
      {
        label: '未闭环缺陷',
        value: String(sum.open_or_fixed_defects || 0),
        level: (sum.open_or_fixed_defects || 0) ? 'danger' : 'ok',
        sub: '当前展示 ' + (DATA.defects || []).length + ' 条缺陷',
      },
      {
        label: '文档审计（current）',
        value: 'High ' + (sum.audit_high || 0),
        level: (sum.audit_high || 0) ? 'danger' : (doc.status === 'pass' ? 'ok' : 'warn'),
        sub: 'Med ' + (sum.audit_medium || 0) + ' / Low ' + (sum.audit_low || 0) + ' · 自检 ' + (doc.status || '?'),
      },
    ];
    for (const c of cards) {
      host.appendChild(el('div', { class: 'kpi' },
        el('div', { class: 'kpi-label' }, c.label),
        el('div', { class: 'kpi-value', style: 'color:var(--' + (c.level === 'ok' ? 'ok' : c.level === 'warn' ? 'warn' : c.level === 'danger' ? 'danger' : 'text') + ')' }, c.value),
        el('div', { class: 'kpi-sub' }, c.sub)
      ));
    }
  }

  function renderOverview() {
    const host = document.getElementById('panel-overview');
    host.textContent = '';
    const st = DATA.status || {};
    const entry = st.entry || {};
    const actions = st.next_actions || [];

    const entryCard = el('div', { class: 'card' },
      el('div', { class: 'card-head' }, el('h2', null, '项目入口与仓库定位'), statusBadge(entry.fresh ? '入口新鲜' : '入口需关注', entry.fresh ? 'ok' : 'danger')),
      makeTable(['字段', '当前值'], [
        ['仓库路径', el('span', { class: 'mono' }, (DATA.repo && DATA.repo.path) || '-')],
        ['Git HEAD', el('span', { class: 'mono' }, (DATA.repo && DATA.repo.git_head) || '无 Git 提交（workspace 模式）')],
        ['规范入口 (entry_doc)', el('span', { class: 'mono' }, entry.path || '未配置')],
        ['入口状态', statusBadge(entry.status || '未知', checkLevel(entry.status))],
        ['核查说明', entry.problem || ('正常，最近人工核查距今 ' + (entry.age_days ?? '-') + ' 天')],
      ], '无入口信息')
    );

    const actionItems = actions.length
      ? actions.map(cmd => el('div', { class: 'cmd-row' }, el('div', { class: 'cmd-text' }, cmd), copyButton(cmd)))
      : [el('div', { class: 'empty' }, '暂无待处理下一步动作')];
    const actionsCard = el('div', { class: 'card' },
      el('div', { class: 'card-head' }, el('h2', null, '建议下一步（Next Actions）'), statusBadge(actions.length + ' 项', 'info')),
      ...actionItems
    );

    const starterItems = (DATA.starter_commands || []).map(item =>
      el('div', { class: 'cmd-row' },
        el('div', null,
          el('div', { style: 'font-size:12px;color:var(--muted);margin-bottom:3px' }, item.desc),
          el('div', { class: 'cmd-text' }, item.cmd)
        ),
        copyButton(item.cmd)
      )
    );
    const starterCard = el('div', { class: 'card' },
      el('div', { class: 'card-head' }, el('h2', null, '5 分钟日常核心命令速查'), statusBadge('零密钥即用', 'ok')),
      ...starterItems
    );

    const toggleGuide = () => {
      guideCollapsed = !guideCollapsed;
      try { if (window.localStorage) window.localStorage.setItem('pm_guide_collapsed', guideCollapsed ? '1' : '0'); } catch (_) {}
      renderOverview();
    };
    const prompts = ((DATA.workbench_suggestions && DATA.workbench_suggestions.ai_prompts) || []);
    const isInit = Boolean(DATA.repo && DATA.repo.initialized);
    const guideCard = el('div', { class: 'card', id: 'onboarding-3step-card' },
      el('div', { class: 'card-head', style: guideCollapsed ? 'margin-bottom:0' : null },
        el('div', { class: 'meta-row' },
          el('h2', null, '3 分钟极简上手（人只看看板，繁琐记录交给 AI 或一键预填）'),
          statusBadge('零 API Key', 'ok')
        ),
        el('button', { type: 'button', class: 'btn btn-sm', id: 'toggle-guide-btn', onclick: toggleGuide }, guideCollapsed ? '展开 3 步引导' : '收起引导')
      ),
      guideCollapsed ? null : el('div', { class: 'guide-grid' },
        el('div', { class: 'guide-step' },
          el('div', { class: 'meta-row' }, el('span', { class: 'guide-step-num' }, '1'), el('strong', null, '初始化项目记忆'), statusBadge(isInit ? '已就绪' : '待初始化', isInit ? 'ok' : 'warn')),
          el('div', { style: 'font-size:12px;color:var(--muted)' }, isInit
            ? '当前仓库已存在 .project-memory 配置，随时可查状态、审计文档或记录交接。'
            : '点一次按钮即可无损创建项目记忆目录与 AI Skill 副本，不会覆盖已有文档。'),
          isInit
            ? el('button', { type: 'button', class: 'btn btn-sm', style: 'align-self:flex-start', onclick: () => switchTab('onboarding') }, '查看接入自检与 MCP 配置')
            : el('button', { type: 'button', class: 'btn btn-primary btn-sm', style: 'align-self:flex-start', onclick: () => openWorkbench('init') }, '一键前往初始化向导')
        ),
        el('div', { class: 'guide-step' },
          el('div', { class: 'meta-row' }, el('span', { class: 'guide-step-num' }, '2'), el('strong', null, '最省事用法：直接复制口令给 AI')),
          el('div', { style: 'font-size:12px;color:var(--muted)' }, '在 Antigravity / Claude Code / Codex 里发下面一句话，AI 会自动帮你读状态或落盘交接：'),
          ...prompts.slice(0, 3).map(p => el('div', { class: 'prompt-row' },
            el('div', null, el('strong', { style: 'display:block;margin-bottom:2px' }, p.title), el('span', { style: 'color:var(--muted)' }, p.prompt)),
            copyButton(p.prompt)
          ))
        ),
        el('div', { class: 'guide-step' },
          el('div', { class: 'meta-row' }, el('span', { class: 'guide-step-num' }, '3'), el('strong', null, '手动 5 秒留记录（支持 Git 自动预填）')),
          el('div', { style: 'font-size:12px;color:var(--muted)' }, '无需背 27 条命令，也不用填一堆技术字段——极简表单自动按本地 Git 改动起草，填两行就能保存。'),
          el('div', { class: 'wb-quickbar' },
            el('button', { type: 'button', class: 'btn btn-primary btn-sm', onclick: () => openWorkbench('handoff') }, '写交接（自动预填）'),
            el('button', { type: 'button', class: 'btn btn-sm', onclick: () => openWorkbench('decision') }, '记一条决策'),
            el('button', { type: 'button', class: 'btn btn-sm', onclick: () => openWorkbench('reconcile') }, '全仓体检')
          )
        )
      )
    );

    const quickCard = el('div', { class: 'card' },
      el('div', { class: 'card-head' },
        el('h2', null, '常用工作台快捷入口'),
        statusBadge(WRITABLE_MODE ? '点击即可表单操作' : '只读命令构建器', WRITABLE_MODE ? 'ok' : 'info')
      ),
      el('div', { class: 'wb-quickbar' },
        el('button', { type: 'button', class: 'btn btn-primary', onclick: () => openWorkbench('handoff') }, '写任务交接（Handoff）'),
        el('button', { type: 'button', class: 'btn', onclick: () => openWorkbench('decision') }, '记架构决策（ADR）'),
        el('button', { type: 'button', class: 'btn', onclick: () => openWorkbench('new-doc') }, '新建规范/证据文档'),
        el('button', { type: 'button', class: 'btn', onclick: () => openWorkbench('reconcile') }, '全仓一键体检（Reconcile）'),
        el('button', { type: 'button', class: 'btn', onclick: () => openWorkbench('goal-create') }, '进阶：创建目标草案'),
        el('button', { type: 'button', class: 'btn', onclick: () => openWorkbench('run-start') }, '进阶：登记执行 Run')
      )
    );

    host.appendChild(guideCard);
    host.appendChild(renderTelemetryStrip());
    host.appendChild(quickCard);
    host.appendChild(el('div', { class: 'grid-2' }, entryCard, actionsCard));
    host.appendChild(starterCard);
  }

  function renderGoals() {
    const host = document.getElementById('panel-goals');
    host.textContent = '';
    const goals = DATA.goals || [];
    const runs = DATA.runs || [];

    const goalRows = goals.map(g => [
      el('span', { class: 'mono nowrap' }, g.id),
      el('div', null, el('strong', null, g.title), g.outcome ? el('div', { style: 'font-size:12px;color:var(--muted);margin-top:2px' }, g.outcome) : null),
      statusBadge(g.status, checkLevel(g.status)),
      el('span', { class: 'nowrap' }, g.owner || '—'),
      el('span', { class: 'nowrap' }, String(g.required_criteria_count) + ' 项必达 / 共 ' + String(g.criteria_count) + ' 项'),
      el('span', { class: 'mono nowrap' }, g.updated_at ? g.updated_at.slice(0, 10) : '—'),
    ]);

    const runRows = runs.map(r => {
      const isActive = ['running', 'queued', 'paused'].includes(r.status);
      const actCell = isActive
        ? el('span', { class: 'inline-actions' },
            el('button', { type: 'button', class: 'btn btn-sm', onclick: () => openWorkbench('run-checkpoint', { task: r.task, run_id: r.run_id }) }, '检查点'),
            el('button', { type: 'button', class: 'btn btn-sm', onclick: () => openWorkbench('run-finish', { task: r.task, run_id: r.run_id }) }, '收尾')
          )
        : '—';
      return [
        el('span', { class: 'mono' }, r.run_id),
        el('span', { class: 'mono' }, r.goal_id || '-'),
        r.task || '-',
        statusBadge(r.role, r.role === 'verifier' ? 'ok' : 'info'),
        statusBadge(r.status, checkLevel(r.status)),
        (r.agent || '-') + (r.model_id ? (' / ' + r.model_id) : ''),
        el('span', { class: 'mono' }, r.head_sha ? r.head_sha.slice(0, 8) : '-'),
        actCell,
      ];
    });

    host.appendChild(el('div', { class: 'card' },
      el('div', { class: 'card-head' },
        el('h2', null, '目标清单（Goals）'),
        el('div', { class: 'meta-row' },
          statusBadge(goals.length + ' 项', 'info'),
          el('button', { type: 'button', class: 'btn btn-sm btn-primary', onclick: () => openWorkbench('goal-create') }, '+ 新建目标草案')
        )
      ),
      makeTable(['Goal ID', '标题与结果', '状态', '负责人', '成功标准', '更新时间'], goalRows, '当前仓库暂无 Goal 记录；可点击右上角「新建目标草案」创建。')
    ));
    host.appendChild(el('div', { class: 'card' },
      el('div', { class: 'card-head' },
        el('h2', null, '最近执行时间线（Agent Runs）'),
        el('div', { class: 'meta-row' },
          statusBadge(runs.length + ' 条', 'info'),
          el('button', { type: 'button', class: 'btn btn-sm btn-primary', onclick: () => openWorkbench('run-start') }, '+ 登记执行')
        )
      ),
      makeTable(['Run ID', 'Goal', '任务', '角色', '状态', 'Agent / 模型', 'SHA', '操作'], runRows, '当前仓库暂无 Agent Run 记录；可点击右上角「登记执行」创建。')
    ));
  }

  function renderTimingChart(timing) {
    const byCmd = (timing && timing.by_command) || [];
    if (!byCmd.length) {
      return el('div', { class: 'empty' }, '暂无带计时的执行收据（可用 test-run 生成收据后查看命令耗时与改动到验证耗时分布）。');
    }
    const metricVal = item => Number((item.command_duration_seconds && (item.command_duration_seconds.median ?? item.command_duration_seconds.mean)) || 0);
    const maxVal = Math.max(...byCmd.map(metricVal), 0.001);
    const rowH = 34;
    const width = 660;
    const height = Math.max(120, byCmd.length * rowH + 30);
    const svg = svgEl('svg', { viewBox: '0 0 ' + width + ' ' + height, width: '100%', height: String(height) });
    byCmd.forEach((item, idx) => {
      const y = 16 + idx * rowH;
      const val = metricVal(item);
      const barW = Math.max(6, Math.round((val / maxVal) * 300));
      const label = String(item.command || '(unknown)').slice(0, 28);
      const fill = item.failed ? 'var(--warn)' : 'var(--accent)';
      svg.appendChild(svgEl('text', { x: 8, y: y + 16, fill: 'currentColor', 'font-size': '12', 'font-family': 'monospace' }, label));
      svg.appendChild(svgEl('rect', { x: 220, y: y + 3, width: barW, height: 18, rx: 4, fill: fill }));
      svg.appendChild(svgEl('text', { x: 228 + barW, y: y + 16, fill: 'var(--muted)', 'font-size': '12' },
        val.toFixed(2) + 's median · pass ' + (item.passed || 0) + '/' + (item.count || 0)));
    });
    return svg;
  }

  function renderVerification() {
    const host = document.getElementById('panel-verification');
    host.textContent = '';
    const verifs = DATA.verifications || [];
    const defects = DATA.defects || [];
    const timing = DATA.timing || {};
    const counts = timing.counts || {};
    const summary = timing.summary || {};
    const c2v = summary.change_to_verification_seconds || {};
    const cmdDur = summary.command_duration_seconds || {};

    const vRows = verifs.map(v => [
      el('span', { class: 'mono' }, v.verification_id),
      v.task || '-',
      statusBadge(v.status || v.verdict || '-', checkLevel(v.status || v.verdict)),
      v.verified ? statusBadge('VERIFIED', 'ok') : statusBadge('未签核', 'warn'),
      (v.evidence_level || '-') + ' → ' + (v.trust_level || '-'),
      el('span', { class: 'mono' }, v.target_head_sha ? v.target_head_sha.slice(0, 8) : '-'),
    ]);

    const dRows = defects.map(d => [
      el('span', { class: 'mono' }, d.defect_id),
      statusBadge(d.severity, checkLevel(d.severity)),
      statusBadge(d.status, checkLevel(d.status)),
      d.summary || '-',
      el('span', { class: 'mono' }, (d.file || '-') + (d.line ? (':' + d.line) : '')),
      el('span', { class: 'mono' }, d.fixed_in_sha ? d.fixed_in_sha.slice(0, 8) : '-'),
      d.status !== 'verified'
        ? el('button', { type: 'button', class: 'btn btn-sm', onclick: () => openWorkbench('defect-update', { defect_id: d.defect_id }) }, '更新状态')
        : '—',
    ]);

    const timingCard = el('div', { class: 'card' },
      el('div', { class: 'card-head' }, el('h2', null, '验证耗时统计（Timing）'), statusBadge('收据 ' + (counts.timed || 0) + ' 份', 'info')),
      makeTable(['指标', '数值'], [
        ['有效计时收据 / 通过 / 失败 / 无效', (counts.timed || 0) + ' / ' + (counts.passed || 0) + ' / ' + (counts.failed || 0) + ' / ' + (counts.invalid || 0)],
        ['改动到验证耗时（median / p90）', fmtSec(c2v.median) + ' / ' + fmtSec(c2v.p90)],
        ['命令执行时长（median / p90）', fmtSec(cmdDur.median) + ' / ' + fmtSec(cmdDur.p90)],
      ], '无计时汇总'),
      el('div', { style: 'margin-top:12px' }, renderTimingChart(timing))
    );

    host.appendChild(timingCard);
    host.appendChild(el('div', { class: 'grid-2' },
      el('div', { class: 'card' },
        el('div', { class: 'card-head' }, el('h2', null, '独立验证记录'), statusBadge(verifs.length + ' 条', 'info')),
        makeTable(['ID', '任务', '状态', '签核', '证据 → 可信', 'SHA'], vRows, '暂无验证记录。')
      ),
      el('div', { class: 'card' },
        el('div', { class: 'card-head' }, el('h2', null, '缺陷跟踪（Defects）'), statusBadge(defects.length + ' 条', 'info')),
        makeTable(['ID', '级别', '状态', '摘要', '位置', '修复 SHA', '操作'], dRows, '暂无缺陷记录。')
      )
    ));
  }

  function renderGraphSvg(graph, detailBox) {
    const allNodes = graph.nodes || [];
    const nodes = graphTypeFilter === 'all' ? allNodes : allNodes.filter(n => n.type === graphTypeFilter);
    const edges = graph.edges || [];
    const box = el('div', { class: 'svg-box' });
    if (!nodes.length) {
      box.appendChild(el('div', { class: 'empty', style: 'margin:24px' }, graph.error || '当前筛选条件下没有图谱节点。'));
      detailBox.appendChild(el('div', { class: 'empty' }, '选择包含节点的类型以查看节点详情与引用边。'));
      return box;
    }
    const maxDraw = Math.min(nodes.length, 48);
    const shown = nodes.slice(0, maxDraw);
    const idMap = new Map();
    const w = 700, h = 420, cx = w / 2, cy = h / 2;
    const rx = 260, ry = 155;
    shown.forEach((n, i) => {
      const angle = (2 * Math.PI * i) / shown.length - Math.PI / 2;
      idMap.set(n.id, { node: n, x: cx + rx * Math.cos(angle), y: cy + ry * Math.sin(angle) });
    });
    const svg = svgEl('svg', { viewBox: '0 0 ' + w + ' ' + h, width: '100%', height: '390' });
    for (const e of edges) {
      const a = idMap.get(e.from);
      const b = idMap.get(e.to);
      if (!a || !b) continue;
      svg.appendChild(svgEl('line', {
        x1: a.x.toFixed(1), y1: a.y.toFixed(1), x2: b.x.toFixed(1), y2: b.y.toFixed(1),
        stroke: 'var(--border)', 'stroke-width': '1.2', opacity: '0.85',
      }));
    }
    const colorByType = { adr: '#8250df', document: '#0969da', issue: '#1a7f37', pull_request: '#bf8700' };
    for (const entry of idMap.values()) {
      const n = entry.node;
      const g = svgEl('g', { style: 'cursor:pointer' });
      const active = selectedNodeId === n.id;
      const fill = colorByType[n.type] || '#59636e';
      g.appendChild(svgEl('circle', {
        cx: entry.x.toFixed(1), cy: entry.y.toFixed(1),
        r: active ? '11' : '8', fill: fill,
        stroke: active ? 'var(--text)' : 'var(--surface)', 'stroke-width': active ? '2.5' : '1.5',
      }));
      const shortLbl = shortGraphLabel(n);
      g.appendChild(svgEl('text', {
        x: entry.x.toFixed(1), y: (entry.y + 20).toFixed(1),
        'text-anchor': 'middle', fill: 'var(--text)', 'font-size': '10',
      }, shortLbl));
      g.addEventListener('click', () => {
        selectedNodeId = n.id;
        renderKnowledge();
      });
      svg.appendChild(g);
    }
    box.appendChild(svg);
    if (nodes.length > maxDraw) {
      box.appendChild(el('div', { style: 'padding:6px 12px;font-size:12px;color:var(--muted)' },
        '仅绘制前 ' + maxDraw + ' 个节点（共 ' + nodes.length + ' 个）；可用上方搜索框精确定位。'));
    }
    const sel = idMap.get(selectedNodeId)?.node || shown[0];
    if (sel) {
      const outEdges = edges.filter(e => e.from === sel.id).map(e => e.to);
      const inEdges = edges.filter(e => e.to === sel.id).map(e => e.from);
      detailBox.appendChild(el('h3', { style: 'margin:0 0 8px;font-size:14px' }, sel.title || sel.id));
      detailBox.appendChild(el('div', { style: 'display:flex;gap:6px;flex-wrap:wrap;margin-bottom:8px' },
        statusBadge(sel.type, 'info'),
        statusBadge(sel.authority, sel.authority === 'canonical' ? 'ok' : 'warn'),
        statusBadge(sel.status, checkLevel(sel.status))
      ));
      detailBox.appendChild(el('div', { class: 'mono', style: 'margin-bottom:8px;color:var(--muted)' }, sel.path || sel.id));
      detailBox.appendChild(el('p', { style: 'font-size:12px;margin:0 0 10px' }, sel.excerpt || '（无正文摘录）'));
      detailBox.appendChild(el('div', { style: 'font-size:12px;color:var(--muted)' },
        '引用出边：' + (outEdges.length ? outEdges.slice(0, 8).join(', ') : '无')));
      detailBox.appendChild(el('div', { style: 'font-size:12px;color:var(--muted);margin-top:4px' },
        '被引用入边：' + (inEdges.length ? inEdges.slice(0, 8).join(', ') : '无')));
    }
    return box;
  }

  function renderKnowledge() {
    const host = document.getElementById('panel-knowledge');
    host.textContent = '';
    const graph = DATA.graph || { nodes: [], edges: [] };
    const audit = (DATA.status && DATA.status.audit) || { counts: {}, findings: [] };

    const allGraphNodes = graph.nodes || [];
    const typeCounts = allGraphNodes.reduce((acc, n) => { acc[n.type] = (acc[n.type] || 0) + 1; return acc; }, {});
    const typeFilterBar = el('div', { class: 'filter-row' }, ...['all', 'document', 'adr', 'issue', 'pull_request'].map(t =>
      el('button', {
        class: 'pill-btn' + (graphTypeFilter === t ? ' active' : ''),
        onclick: () => { graphTypeFilter = t; renderKnowledge(); },
      }, t === 'all' ? ('全部 (' + allGraphNodes.length + ')') : (t + ' (' + (typeCounts[t] || 0) + ')'))
    ));
    const detailBox = el('div', { class: 'card', style: 'margin-bottom:0' });
    const svgBox = renderGraphSvg(graph, detailBox);
    const graphCard = el('div', { class: 'card' },
      el('div', { class: 'card-head' },
        el('h2', null, '知识关系图（点击节点查看详情与证据边）'),
        el('div', { class: 'meta-row' },
          typeFilterBar,
          el('button', { type: 'button', class: 'btn btn-sm btn-primary', onclick: () => openWorkbench('decision') }, '+ 记决策 (ADR)'),
          el('button', { type: 'button', class: 'btn btn-sm', onclick: () => openWorkbench('new-doc') }, '+ 新建文档')
        )
      ),
      el('div', { class: 'graph-wrap' }, svgBox, detailBox)
    );

    const sevBar = el('div', { class: 'filter-row' }, ...['all', 'high', 'medium', 'low'].map(sev =>
      el('button', {
        class: 'pill-btn' + (auditSeverityFilter === sev ? ' active' : ''),
        onclick: () => { auditSeverityFilter = sev; renderKnowledge(); },
      }, sev === 'all' ? '全部' : sev)
    ));
    const findings = (audit.findings || []).filter(f => auditSeverityFilter === 'all' || f.severity === auditSeverityFilter);
    const fRows = findings.map(f => [
      statusBadge(f.severity || '—', checkLevel(f.severity)),
      el('span', { class: 'mono nowrap' }, f.code || '—'),
      el('span', { class: 'mono' }, f.location || '—'),
      f.message || '—',
    ]);
    const auditCard = el('div', { class: 'card' },
      el('div', { class: 'card-head' }, el('h2', null, '当前文档审计发现（--scope current）'), sevBar),
      makeTable(['级别', '规则码', '位置', '说明'], fRows, '当前筛选条件下无审计发现。')
    );

    host.appendChild(graphCard);
    host.appendChild(auditCard);
  }

  function renderOnboarding() {
    const host = document.getElementById('panel-onboarding');
    host.textContent = '';
    const doc = DATA.doctor || {};
    const checks = doc.checks || [];
    const onboard = doc.onboarding || {};
    const mcp = onboard.mcp_server || {};
    const mcpJson = mcp.config_json ? JSON.stringify(mcp.config_json, null, 2) : '{}';

    const checkRows = checks.map(c => [
      el('span', { class: 'mono nowrap' }, c.id),
      statusBadge(c.status, checkLevel(c.status)),
      c.detail || '',
      c.next_command ? el('span', { class: 'mono' }, c.next_command) : '—',
    ]);

    host.appendChild(el('div', { class: 'card' },
      el('div', { class: 'card-head' },
        el('h2', null, '环境与团队接入自检（doctor）'),
        el('div', { class: 'meta-row' },
          statusBadge(doc.status || 'unknown', checkLevel(doc.status)),
          el('button', { type: 'button', class: 'btn btn-sm', onclick: () => openWorkbench('init') }, '初始化 / 补装 Skill'),
          el('button', { type: 'button', class: 'btn btn-sm', onclick: () => openWorkbench('sync-tooling') }, '同步工具副本'),
          el('button', { type: 'button', class: 'btn btn-sm', onclick: () => openWorkbench('reconcile') }, '运行一致性对账')
        )
      ),
      makeTable(['检查项', '结果', '说明', '建议恢复命令'], checkRows, '无自检数据。')
    ));
    host.appendChild(el('div', { class: 'card' },
      el('div', { class: 'card-head' },
        el('h2', null, '只读 MCP 客户端配置（project_status / project_search / verification_timing）'),
        copyButton(mcpJson)
      ),
      el('pre', { class: 'code-block' }, mcpJson)
    ));
  }

  function renderSearchResults(query, items, sourceLabel) {
    const box = document.getElementById('search-results');
    box.textContent = '';
    if (!query) {
      box.classList.remove('open');
      return;
    }
    box.classList.add('open');
    box.appendChild(el('div', { class: 'card-head' },
      el('h2', null, '检索结果：“' + query + '”'),
      statusBadge(items.length + ' 条 · ' + sourceLabel, 'info')
    ));
    if (!items.length) {
      box.appendChild(el('div', { class: 'empty' }, '未命中匹配记录；可尝试换用中英文关键词或检查文档是否已归档。'));
      return;
    }
    for (const item of items) {
      const row = el('div', { class: 'search-item' },
        el('div', { style: 'display:flex;gap:6px;align-items:center;flex-wrap:wrap;margin-bottom:4px' },
          el('strong', null, item.title || item.id),
          statusBadge(item.authority || 'canonical', item.authority === 'canonical' ? 'ok' : 'warn'),
          statusBadge(item.status || '-', checkLevel(item.status)),
          item.score !== undefined ? el('span', { class: 'mono', style: 'color:var(--muted)' }, 'score ' + item.score) : null
        ),
        el('div', { class: 'mono', style: 'color:var(--muted);margin-bottom:4px' }, item.path || item.id),
        el('div', { style: 'font-size:13px' }, item.excerpt || '')
      );
      if (item.matched_terms && item.matched_terms.length) {
        row.appendChild(el('div', { class: 'mono', style: 'font-size:11px;color:var(--muted);margin-top:4px' },
          '命中词：' + item.matched_terms.join(', ')));
      }
      box.appendChild(row);
    }
  }

  async function runSearch() {
    const query = document.getElementById('search-input').value.trim();
    if (!query) {
      renderSearchResults('', [], '');
      return;
    }
    if (LIVE_MODE) {
      try {
        const resp = await fetch('/api/search?q=' + encodeURIComponent(query) + '&limit=10');
        const payload = await resp.json();
        const combined = [...(payload.results || [])];
        const qLow = query.toLowerCase();
        for (const h of (DATA.handoffs || [])) {
          const hay = (h.task + ' ' + h.run_id + ' ' + (h.completed || []).join(' ') + ' ' + (h.remaining || []).join(' ')).toLowerCase();
          if (hay.includes(qLow)) {
            combined.unshift({
              id: h.task + '/' + h.run_id,
              title: '交接记忆 · 任务 #' + h.task,
              path: h.path,
              authority: 'canonical',
              status: h.status,
              excerpt: ((h.completed || []).concat(h.remaining || [])).join(' · ').slice(0, 240),
            });
          }
        }
        renderSearchResults(query, combined.slice(0, 12), '实时检索（含交接与文档）');
        return;
      } catch (err) {
        renderSearchResults(query, [], '检索失败');
        return;
      }
    }
    const q = query.toLowerCase();
    const hits = [];
    for (const h of (DATA.handoffs || [])) {
      const hay = (h.task + ' ' + h.run_id + ' ' + (h.completed || []).join(' ') + ' ' + (h.remaining || []).join(' ')).toLowerCase();
      if (hay.includes(q)) {
        hits.push({
          id: h.task + '/' + h.run_id,
          title: '交接记忆 · 任务 #' + h.task,
          path: h.path,
          authority: 'canonical',
          status: h.status,
          excerpt: ((h.completed || []).concat(h.remaining || [])).join(' · ').slice(0, 240),
        });
      }
    }
    for (const n of ((DATA.graph && DATA.graph.nodes) || [])) {
      const hay = (n.title + ' ' + n.path + ' ' + n.excerpt).toLowerCase();
      if (hay.includes(q)) hits.push(n);
    }
    for (const g of (DATA.goals || [])) {
      if ((g.id + ' ' + g.title + ' ' + g.outcome).toLowerCase().includes(q)) {
        hits.push({ id: g.id, title: 'Goal: ' + g.title, path: '.project-memory/goals/' + g.id + '.json', authority: 'canonical', status: g.status, excerpt: g.outcome });
      }
    }
    renderSearchResults(query, hits.slice(0, 12), '离线快照过滤');
  }

  function formatShortTime(ts) {
    if (!ts) return '';
    return String(ts).replace('T', ' ').replace(/\+00:00|Z$/, '').slice(0, 16);
  }

  function slugTopicFromTitle(title) {
    const ascii = String(title || '').toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 28);
    if (ascii) return ascii;
    const now = new Date();
    const pad = n => String(n).padStart(2, '0');
    return 'decision-' + pad(now.getMonth() + 1) + pad(now.getDate()) + '-' + pad(now.getHours()) + pad(now.getMinutes());
  }

  async function callWorkbenchApi(actionId, payload) {
    const resp = await fetch('/api/actions/' + encodeURIComponent(actionId), {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'X-PM-Write-Token': WRITE_TOKEN || '',
      },
      body: JSON.stringify(payload || {}),
    });
    const body = await resp.json();
    if (!resp.ok || !body.ok) {
      throw new Error(body.message || ('操作失败（HTTP ' + resp.status + '）'));
    }
    return body;
  }

  async function refreshDashboardData() {
    if (!LIVE_MODE) return;
    const resp = await fetch('/api/dashboard');
    if (resp.ok) {
      DATA = await resp.json();
    }
  }

  function renderMemoryWorkspace() {
    const host = document.getElementById('memory-workspace');
    if (!host) return;
    host.textContent = '';

    const repo = DATA.repo || {};
    const isInit = Boolean(repo.initialized);
    const pack = DATA.context_pack || {};
    const counts = pack.counts || {};
    const sug = DATA.workbench_suggestions || {};
    const prompts = sug.ai_prompts || [];
    const timeline = DATA.memory_timeline || [];

    if (!isInit) {
      const initCmd = 'project-memory init --repo . --install both';
      const initBtn = WRITABLE_MODE
        ? el('button', {
            type: 'button',
            class: 'btn btn-primary mem-cta-lg',
            id: 'mem-init-btn',
            onclick: async () => {
              initBtn.disabled = true;
              initBtn.textContent = '正在初始化...';
              try {
                await callWorkbenchApi('init', { install: 'both', profile: 'full' });
                await refreshDashboardData();
                renderAll();
              } catch (err) {
                initBtn.disabled = false;
                initBtn.textContent = '✨ 一键初始化项目记忆';
                memCaptureFeedback = { ok: false, text: String(err.message || err) };
                renderMemoryWorkspace();
              }
            },
          }, '✨ 一键初始化项目记忆')
        : copyButton(initCmd);
      host.appendChild(el('div', { class: 'mem-init-hero', id: 'mem-init-hero' },
        el('h2', { style: 'margin:0;font-size:19px' }, '3 秒给这个项目装上长期记忆'),
        el('p', { style: 'margin:0;color:var(--muted);max-width:520px;font-size:13px' },
          '零 API Key、零外部数据库；只新增 .project-memory 目录与 AI Skill，绝不覆盖任何已有文档。'),
        initBtn,
        !WRITABLE_MODE ? el('div', { class: 'mono', style: 'font-size:12px;color:var(--muted)' }, initCmd) : null
      ));
    }

    const relayMd = pack.markdown || '';
    const copyRelayBtn = el('button', {
      type: 'button',
      class: 'btn btn-primary mem-cta-lg',
      id: 'mem-copy-relay-btn',
      onclick: () => {
        if (navigator.clipboard && navigator.clipboard.writeText) {
          navigator.clipboard.writeText(relayMd).then(() => {
            copyRelayBtn.textContent = '✓ 已复制！直接粘贴给新对话 AI';
            setTimeout(() => { copyRelayBtn.textContent = '📋 一键复制 AI 接力包（约 ' + (pack.approx_tokens || 0) + ' tokens）'; }, 2200);
          }).catch(() => {});
        }
      },
    }, '📋 一键复制 AI 接力包（约 ' + (pack.approx_tokens || 0) + ' tokens）');

    const previewBtn = el('button', {
      type: 'button',
      class: 'btn',
      id: 'mem-toggle-relay-preview',
      onclick: () => { memRelayExpanded = !memRelayExpanded; renderMemoryWorkspace(); },
    }, memRelayExpanded ? '收起预览' : '预览内容');

    const relayCard = el('section', { class: 'mem-relay-card', id: 'mem-relay-card' },
      el('div', { class: 'mem-relay-top' },
        el('div', null,
          el('h2', { class: 'mem-relay-title' }, '换对话 / 换模型不失忆：AI 记忆接力包'),
          el('p', { class: 'mem-relay-sub' }, '点一次即可打包「项目现状 + 最近交接 + 已生效决策 + 当前 Git 改动」，直接贴给任意 AI 10 秒无缝接续。')
        ),
        el('div', { class: 'mem-relay-actions' }, copyRelayBtn, previewBtn)
      ),
      el('div', { class: 'mem-relay-meta' },
        el('div', { class: 'mem-chips' },
          el('span', { class: 'mem-chip' }, '分支：' + (sug.branch || '无 Git')),
          el('span', { class: 'mem-chip' }, '本地改动 ' + (counts.changed_files || 0) + ' 项'),
          el('span', { class: 'mem-chip' }, '纳入最新交接 ' + (counts.handoffs || 0) + ' 条'),
          el('span', { class: 'mem-chip' }, '关键决策 ' + (counts.adrs || 0) + ' 篇')
        ),
        el('div', { class: 'mem-prompt-pills' },
          el('span', { style: 'font-size:11px;color:var(--muted)' }, '常用 AI 口令：'),
          ...prompts.map(p => {
            const shortLabel = p.id === 'start' ? '开工前' : p.id === 'handoff' ? '干完活' : '定方案';
            const b = el('button', {
              type: 'button',
              class: 'btn btn-sm',
              title: p.prompt,
              onclick: () => {
                if (navigator.clipboard && navigator.clipboard.writeText) {
                  navigator.clipboard.writeText(p.prompt).then(() => {
                    b.textContent = '已复制 ✓';
                    setTimeout(() => { b.textContent = '复制：' + shortLabel; }, 1400);
                  }).catch(() => {});
                }
              },
            }, '复制：' + shortLabel);
            return b;
          })
        )
      ),
      memRelayExpanded ? el('pre', { class: 'mem-relay-pre', id: 'mem-relay-preview' }, relayMd) : null
    );
    host.appendChild(relayCard);

    const handoffCount = timeline.filter(i => i.kind === 'handoff').length;
    const adrCount = timeline.filter(i => i.kind === 'adr').length;
    const docCount = timeline.filter(i => i.kind === 'doc').length;

    const filterDefs = [
      { id: 'all', label: '全部 (' + timeline.length + ')' },
      { id: 'handoff', label: '交接记忆 (' + handoffCount + ')' },
      { id: 'adr', label: '技术决策 (' + adrCount + ')' },
      { id: 'doc', label: '核心文档 (' + docCount + ')' },
    ];
    const filterBar = el('div', { class: 'filter-row' },
      ...filterDefs.map(f => el('button', {
        type: 'button',
        class: 'pill-btn' + (memFilter === f.id ? ' active' : ''),
        onclick: () => { memFilter = f.id; renderMemoryWorkspace(); },
      }, f.label))
    );

    const visibleItems = timeline.filter(item => memFilter === 'all' || item.kind === memFilter);
    const feedNodes = [];
    if (!visibleItems.length) {
      feedNodes.push(el('div', { class: 'empty' },
        memFilter === 'handoff'
          ? '还没有交接记忆——在右侧写一句话，或点「✨ 读取当前 Git 改动帮我写」即可 5 秒留下第一条。'
          : '当前分类暂无记录。'
      ));
    } else {
      for (const item of visibleItems) {
        const normItemPath = String(item.path || '').replace(/\\/g, '/');
        const normFresh = String(memFreshPath || '').replace(/\\/g, '/');
        const isFresh = Boolean(normFresh && (normItemPath === normFresh || normFresh.endsWith('/' + normItemPath) || (item.id && item.id === normFresh)));
        const kindLabel = item.kind === 'handoff' ? '交接' : item.kind === 'adr' ? '决策' : (item.is_entry ? '项目入口' : '文档');
        const kindLevel = item.kind === 'handoff' ? 'ok' : item.kind === 'adr' ? 'info' : (item.is_entry ? 'ok' : 'info');
        const headLeft = el('div', { style: 'display:flex;align-items:center;gap:6px;flex-wrap:wrap' },
          statusBadge(kindLabel, kindLevel),
          el('span', { class: 'mem-item-title' }, item.kind === 'adr' ? (item.id + ' · ' + item.title) : item.title),
          item.kind === 'adr' ? statusBadge(item.status, checkLevel(item.status)) : null,
          isFresh ? statusBadge('刚刚保存', 'ok') : null
        );
        const bodyParts = [];
        if (item.kind === 'handoff') {
          if (item.completed && item.completed.length) {
            bodyParts.push(el('div', { style: 'font-size:12px;color:var(--muted);margin-top:2px' }, '已完成：'));
            bodyParts.push(el('ul', { class: 'mem-bullet-list' }, ...item.completed.map(c => el('li', null, c))));
          }
          if (item.remaining && item.remaining.length) {
            bodyParts.push(el('div', { style: 'font-size:12px;color:var(--muted);margin-top:6px' }, '接下来：'));
            bodyParts.push(el('ul', { class: 'mem-bullet-list' }, ...item.remaining.map(r => el('li', null, r))));
          }
          if (item.blockers && item.blockers.length) {
            bodyParts.push(el('div', { style: 'font-size:12px;color:var(--warn);margin-top:6px' }, '阻塞：' + item.blockers.join('；')));
          }
        } else if (item.summary) {
          bodyParts.push(el('div', { class: 'mem-item-body' }, item.summary));
        }
        const footParts = [];
        if (item.agent) footParts.push(el('span', null, '记录人：' + item.agent));
        if (item.evidence && item.evidence.length) footParts.push(el('span', { class: 'mono' }, '关联：' + item.evidence.slice(0, 4).join(', ')));
        if (item.path) footParts.push(el('span', { class: 'mono' }, item.path));
        feedNodes.push(el('article', { class: 'mem-item' + (isFresh ? ' mem-item-fresh' : '') },
          el('div', { class: 'mem-item-head' }, headLeft, el('span', { class: 'mem-item-time' }, formatShortTime(item.timestamp))),
          ...bodyParts,
          footParts.length ? el('div', { class: 'mem-item-foot' }, ...footParts) : null
        ));
      }
    }

    const timelineCard = el('div', { class: 'card', id: 'mem-timeline-card', style: 'margin-bottom:0' },
      el('div', { class: 'card-head' }, el('h2', null, '项目记忆时间线'), filterBar),
      el('div', { class: 'mem-feed', id: 'mem-timeline-list' }, ...feedNodes)
    );

    if (!memDraft.task) memDraft.task = sug.suggested_task || 'daily-work';
    const capSwitch = el('div', { class: 'wb-mode-pills' },
      el('button', {
        type: 'button',
        id: 'mem-cap-handoff',
        class: 'wb-mode-pill' + (memCaptureTab === 'handoff' ? ' active' : ''),
        onclick: () => { memCaptureTab = 'handoff'; memCaptureFeedback = null; renderMemoryWorkspace(); },
      }, '记进度 / 交接'),
      el('button', {
        type: 'button',
        id: 'mem-cap-decision',
        class: 'wb-mode-pill' + (memCaptureTab === 'decision' ? ' active' : ''),
        onclick: () => { memCaptureTab = 'decision'; memCaptureFeedback = null; renderMemoryWorkspace(); },
      }, '记技术决策')
    );

    const captureFormParts = [];
    if (memCaptureTab === 'handoff') {
      const gitFillBtn = el('button', {
        type: 'button',
        class: 'btn btn-sm',
        id: 'mem-git-fill-btn',
        style: 'width:100%;margin-bottom:10px;background:var(--accent-soft);color:var(--accent);border-color:var(--accent)',
        onclick: async () => {
          gitFillBtn.disabled = true;
          gitFillBtn.textContent = '正在读取本地 Git 改动...';
          let freshSug = sug;
          if (LIVE_MODE) {
            try {
              const r = await fetch('/api/workbench/suggestions');
              if (r.ok) {
                freshSug = await r.json();
                DATA.workbench_suggestions = freshSug;
              }
            } catch (_) {}
          }
          const ho = freshSug.suggested_handoff || {};
          memDraft.task = ho.task || freshSug.suggested_task || 'daily-work';
          memDraft.completed = (ho.completed || []).join('\n');
          memDraft.remaining = (ho.remaining || []).join('\n');
          memDraft.evidence = (ho.evidence || []).join('\n');
          memCaptureFeedback = {
            ok: true,
            text: freshSug.source === 'local_git'
              ? ('已从分支 ' + (freshSug.branch || 'HEAD') + ' 自动预填草稿，确认后直接保存即可。')
              : '未检测到 Git 改动，已填充默认交接模板。',
          };
          renderMemoryWorkspace();
        },
      }, '✨ 读取当前 Git 改动帮我写');

      const compInput = el('textarea', {
        id: 'mem-handoff-completed',
        class: 'wb-textarea',
        rows: '4',
        placeholder: '这次完成了什么 / 做到哪了？（每行一条）',
      });
      compInput.value = memDraft.completed;
      compInput.addEventListener('input', () => { memDraft.completed = compInput.value; });

      const remInput = el('textarea', {
        id: 'mem-handoff-remaining',
        class: 'wb-textarea',
        rows: '2',
        placeholder: '接下来还要做什么？（可选，每行一条）',
      });
      remInput.value = memDraft.remaining;
      remInput.addEventListener('input', () => { memDraft.remaining = remInput.value; });

      const taskInput = el('input', { class: 'wb-input', type: 'text', id: 'mem-handoff-task', placeholder: 'daily-work' });
      taskInput.value = memDraft.task;
      taskInput.addEventListener('input', () => { memDraft.task = taskInput.value; });

      const agentInput = el('input', { class: 'wb-input', type: 'text', id: 'mem-handoff-agent', placeholder: 'human-workbench' });
      agentInput.value = memDraft.agent;
      agentInput.addEventListener('input', () => { memDraft.agent = agentInput.value; });

      const saveHandoff = async () => {
        const comp = (memDraft.completed || '').trim();
        const rem = (memDraft.remaining || '').trim();
        if (!comp && !rem) {
          memCaptureFeedback = { ok: false, text: '请至少写一句「完成了什么」或「接下来做什么」，也可以先点上方 Git 一键预填。' };
          renderMemoryWorkspace();
          return;
        }
        const taskVal = (memDraft.task || sug.suggested_task || 'daily-work').trim() || 'daily-work';
        const agentVal = (memDraft.agent || 'human-workbench').trim() || 'human-workbench';
        const runIdVal = suggestRunId();
        if (!WRITABLE_MODE) {
          const cmd = 'project-memory handoff --repo . --task ' + quoteCliArg(taskVal)
            + ' --agent ' + quoteCliArg(agentVal)
            + ' --run-id ' + quoteCliArg(runIdVal)
            + (comp ? ' --completed ' + quoteCliArg(comp.split('\n')[0]) : '')
            + (rem ? ' --remaining ' + quoteCliArg(rem.split('\n')[0]) : '');
          if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(cmd).catch(() => {});
          }
          memCaptureFeedback = { ok: true, text: '当前为只读模式，已复制等效命令到剪贴板；加 --writable 启动即可直接保存：' + cmd };
          renderMemoryWorkspace();
          return;
        }
        memCaptureBusy = true;
        memCaptureFeedback = null;
        renderMemoryWorkspace();
        try {
          const res = await callWorkbenchApi('handoff', {
            task: taskVal,
            agent: agentVal,
            run_id: runIdVal,
            completed: comp,
            remaining: rem,
            evidence: memDraft.evidence || '',
          });
          memFreshPath = (res.result && res.result.path) ? String(res.result.path) : (taskVal + '/' + runIdVal);
          memDraft.completed = '';
          memDraft.remaining = '';
          memDraft.evidence = '';
          memCaptureFeedback = { ok: true, text: '✓ 已保存！已立刻同步到左侧时间线与上方 AI 接力包。' };
          await refreshDashboardData();
          memFilter = 'all';
        } catch (err) {
          memCaptureFeedback = { ok: false, text: String(err.message || err) };
        } finally {
          memCaptureBusy = false;
          renderAll();
        }
      };

      const saveBtn = el('button', {
        type: 'button',
        class: 'btn btn-primary mem-cta-lg',
        id: 'mem-save-btn',
        style: 'width:100%',
        disabled: memCaptureBusy ? 'disabled' : null,
        onclick: saveHandoff,
      }, memCaptureBusy ? '正在保存...' : (WRITABLE_MODE ? '保存并更新 AI 接力包' : '复制等效交接命令（只读模式）'));

      captureFormParts.push(
        gitFillBtn,
        el('div', { class: 'mem-capture-field' },
          el('label', { class: 'mem-capture-label', for: 'mem-handoff-completed' }, '这次完成了什么 / 当前进展 *'),
          compInput
        ),
        el('div', { class: 'mem-capture-field' },
          el('label', { class: 'mem-capture-label', for: 'mem-handoff-remaining' }, '接下来还要做什么（可选）'),
          remInput
        ),
        el('details', { class: 'mem-more-opts', id: 'mem-handoff-more' },
          el('summary', null, '更多选项（已自动识别任务 #' + (memDraft.task || 'daily-work') + '）'),
          el('div', { class: 'mem-capture-field' }, el('label', { class: 'mem-capture-label' }, '任务编号 / 标签'), taskInput),
          el('div', { class: 'mem-capture-field', style: 'margin-bottom:0' }, el('label', { class: 'mem-capture-label' }, '记录者名称'), agentInput)
        ),
        saveBtn
      );
    } else {
      const titleInput = el('input', {
        id: 'mem-adr-title',
        class: 'wb-input',
        type: 'text',
        placeholder: '例如：使用本地 SQLite 做检索缓存',
      });
      titleInput.value = memDraft.adrTitle;
      titleInput.addEventListener('input', () => { memDraft.adrTitle = titleInput.value; });

      const ratInput = el('textarea', {
        id: 'mem-adr-rationale',
        class: 'wb-textarea',
        rows: '4',
        placeholder: '为什么这么选？放弃了哪些备选方案？',
      });
      ratInput.value = memDraft.adrRationale;
      ratInput.addEventListener('input', () => { memDraft.adrRationale = ratInput.value; });

      const topicInput = el('input', { class: 'wb-input', type: 'text', placeholder: '留空自动生成英文短名' });
      topicInput.value = memDraft.adrTopic;
      topicInput.addEventListener('input', () => { memDraft.adrTopic = topicInput.value; });

      const ownerInput = el('input', { class: 'wb-input', type: 'text', placeholder: 'team' });
      ownerInput.value = memDraft.adrOwner;
      ownerInput.addEventListener('input', () => { memDraft.adrOwner = ownerInput.value; });

      const saveAdr = async () => {
        const title = (memDraft.adrTitle || '').trim();
        const rationale = (memDraft.adrRationale || '').trim();
        if (!title || !rationale) {
          memCaptureFeedback = { ok: false, text: '请填写「方案标题」与「选择理由」。' };
          renderMemoryWorkspace();
          return;
        }
        const topic = (memDraft.adrTopic || '').trim() || slugTopicFromTitle(title);
        const owner = (memDraft.adrOwner || 'team').trim() || 'team';
        const issue = (memDraft.adrIssue || '1').trim() || '1';
        if (!WRITABLE_MODE) {
          const cmd = 'project-memory decision --repo . --title ' + quoteCliArg(title)
            + ' --topic ' + quoteCliArg(topic) + ' --issue ' + quoteCliArg(issue)
            + ' --owner ' + quoteCliArg(owner) + ' --rationale ' + quoteCliArg(rationale);
          if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(cmd).catch(() => {});
          }
          memCaptureFeedback = { ok: true, text: '当前为只读模式，已复制等效命令到剪贴板：' + cmd };
          renderMemoryWorkspace();
          return;
        }
        memCaptureBusy = true;
        memCaptureFeedback = null;
        renderMemoryWorkspace();
        try {
          const res = await callWorkbenchApi('decision', { title, topic, issue, owner, rationale });
          memFreshPath = (res.result && res.result.path) ? String(res.result.path) : '';
          memDraft.adrTitle = '';
          memDraft.adrRationale = '';
          memDraft.adrTopic = '';
          memCaptureFeedback = { ok: true, text: '✓ 已生成技术决策草案（proposed ADR）并同步到左侧时间线！' };
          await refreshDashboardData();
          memFilter = 'all';
        } catch (err) {
          memCaptureFeedback = { ok: false, text: String(err.message || err) };
        } finally {
          memCaptureBusy = false;
          renderAll();
        }
      };

      captureFormParts.push(
        el('div', { class: 'mem-capture-field' },
          el('label', { class: 'mem-capture-label', for: 'mem-adr-title' }, '定下了什么技术方案？ *'),
          titleInput
        ),
        el('div', { class: 'mem-capture-field' },
          el('label', { class: 'mem-capture-label', for: 'mem-adr-rationale' }, '为什么这么选？ *'),
          ratInput
        ),
        el('details', { class: 'mem-more-opts' },
          el('summary', null, '更多选项（自动生成文件名与负责人）'),
          el('div', { class: 'mem-capture-field' }, el('label', { class: 'mem-capture-label' }, '文件主题英文名（可选）'), topicInput),
          el('div', { class: 'mem-capture-field', style: 'margin-bottom:0' }, el('label', { class: 'mem-capture-label' }, '负责人'), ownerInput)
        ),
        el('button', {
          type: 'button',
          class: 'btn btn-primary mem-cta-lg',
          id: 'mem-save-adr-btn',
          style: 'width:100%',
          disabled: memCaptureBusy ? 'disabled' : null,
          onclick: saveAdr,
        }, memCaptureBusy ? '正在保存...' : (WRITABLE_MODE ? '保存决策草稿（ADR）' : '复制决策命令（只读模式）'))
      );
    }

    if (memCaptureFeedback) {
      captureFormParts.push(el('div', {
        id: 'mem-capture-feedback',
        class: 'mem-feedback ' + (memCaptureFeedback.ok ? 'mem-feedback-ok' : 'mem-feedback-err'),
      }, memCaptureFeedback.text));
    }

    const captureCard = el('div', { class: 'card', id: 'mem-capture-card', style: 'margin-bottom:0' },
      el('div', { class: 'card-head' }, el('h2', null, '随手记一条'), capSwitch),
      ...captureFormParts
    );

    const agentsGuide = ((DATA.doctor && DATA.doctor.onboarding && DATA.doctor.onboarding.agents_guide) || {});
    const rulesConfigured = Boolean(agentsGuide.mentions_project_memory);
    const rulesSnippet = DATA.agent_rules_snippet || '';
    const autoActions = [];
    if (!rulesConfigured && WRITABLE_MODE) {
      const injectBtn = el('button', {
        type: 'button',
        class: 'btn btn-primary btn-sm',
        id: 'mem-inject-rules-btn',
        onclick: async () => {
          injectBtn.disabled = true;
          injectBtn.textContent = '写入中...';
          try {
            const res = await callWorkbenchApi('inject-agent-rules', { target: 'AGENTS.md' });
            memAutoStatus = (res.result && res.result.already_configured)
              ? 'AGENTS.md 中已包含 Project Memory 规则，未重复修改。'
              : '✓ 已非破坏性追加至 AGENTS.md，以后 AI 会自动读接力包并写交接！';
            await refreshDashboardData();
          } catch (err) {
            memAutoStatus = '写入失败：' + String(err.message || err);
          } finally {
            renderAll();
          }
        },
      }, '一键写入 AGENTS.md');
      autoActions.push(injectBtn);
    }
    autoActions.push(copyButton(rulesSnippet));
    autoActions.push(el('button', {
      type: 'button',
      class: 'btn btn-sm',
      onclick: () => { switchTab('onboarding'); },
    }, 'MCP 与自检'));
    autoActions.push(el('button', {
      type: 'button',
      class: 'btn btn-sm',
      onclick: () => { setUiMode('governance'); renderHeader(); },
    }, '进入工程治理视图 →'));

    const autoCard = el('div', { class: 'card', id: 'mem-auto-card', style: 'margin-bottom:0' },
      el('div', { class: 'card-head' },
        el('h2', null, '让 AI 自己记（免手动）'),
        statusBadge(rulesConfigured ? '已接入指南' : '推荐开启', rulesConfigured ? 'ok' : 'info')
      ),
      el('p', { style: 'margin:0 0 10px 0;font-size:12px;color:var(--muted);line-height:1.55' },
        rulesConfigured
          ? '本仓库的 ' + (agentsGuide.files || ['AGENTS.md']).join(' / ') + ' 已引用 project-memory；你只需照常跟 AI 对话，它会自动接续和留痕。'
          : '把 3 条自动记忆规则追加进 AGENTS.md，以后 AI 每次开工自动读接力包、收尾自动写交接，不用你手填。'
      ),
      el('div', { class: 'wb-quickbar' }, ...autoActions),
      memAutoStatus ? el('div', { style: 'margin-top:8px;font-size:12px;color:var(--ok)' }, memAutoStatus) : null
    );

    host.appendChild(el('div', { class: 'mem-split' },
      timelineCard,
      el('aside', { class: 'mem-side-stack' }, captureCard, autoCard)
    ));
  }

  function renderAll() {
    setUiMode(uiMode);
    renderHeader();
    renderMemoryWorkspace();
    renderKpis();
    renderOverview();
    renderWorkbench();
    renderGoals();
    renderVerification();
    renderKnowledge();
    renderOnboarding();
  }

  document.getElementById('ui-mode-memory').addEventListener('click', () => {
    setUiMode('memory');
    renderHeader();
  });
  document.getElementById('ui-mode-governance').addEventListener('click', () => {
    setUiMode('governance');
    renderHeader();
  });

  document.addEventListener('keydown', e => {
    if (e.key === '/' && !e.ctrlKey && !e.metaKey && !e.altKey) {
      const tag = (document.activeElement && document.activeElement.tagName || '').toLowerCase();
      if (tag !== 'input' && tag !== 'textarea' && tag !== 'select') {
        e.preventDefault();
        const si = document.getElementById('search-input');
        if (si) si.focus();
      }
    }
  });

  document.querySelectorAll('.tab').forEach(btn => {
    btn.addEventListener('click', () => {
      switchTab(btn.getAttribute('data-tab'));
    });
  });

  document.getElementById('quick-workbench-btn').addEventListener('click', () => {
    switchTab('workbench');
    renderWorkbench();
  });

  document.getElementById('search-btn').addEventListener('click', runSearch);
  document.getElementById('search-input').addEventListener('keydown', e => { if (e.key === 'Enter') runSearch(); });
  document.getElementById('clear-search-btn').addEventListener('click', () => {
    document.getElementById('search-input').value = '';
    renderSearchResults('', [], '');
  });

  document.getElementById('theme-btn').addEventListener('click', () => {
    const next = document.documentElement.getAttribute('data-theme') === 'dark' ? 'light' : 'dark';
    document.documentElement.setAttribute('data-theme', next);
  });

  document.getElementById('refresh-btn').addEventListener('click', async () => {
    const btn = document.getElementById('refresh-btn');
    btn.textContent = '刷新中...';
    try {
      const resp = await fetch('/api/dashboard');
      DATA = await resp.json();
      renderAll();
    } finally {
      btn.textContent = '立即刷新';
    }
  });

  if (window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches) {
    document.documentElement.setAttribute('data-theme', 'dark');
  }
  renderAll();
})();
</script>
</body>
</html>
'''
