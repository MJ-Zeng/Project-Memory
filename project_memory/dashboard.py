"""Zero-dependency, read-only local HTML and loopback web dashboard."""
from __future__ import annotations

import datetime as dt
import ipaddress
import json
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

DASHBOARD_SCHEMA = '1.0'
DASHBOARD_KIND = 'project_dashboard_report'
LOOPBACK_HOSTS = frozenset({'127.0.0.1', 'localhost', '::1'})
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
        'starter_commands': [
            {'cmd': 'project-memory init --repo . --install both', 'desc': '首次初始化（已有文档改用 --profile overlay）'},
            {'cmd': 'project-memory status --repo .', 'desc': '开工前一屏看入口、目标、缺陷与阻塞'},
            {'cmd': 'project-memory doctor --repo .', 'desc': '自检 Skill 副本、隔离后端、信任锚与 MCP 配置'},
            {'cmd': 'project-memory handoff --repo . --task TASK --agent AGENT --run-id RUN --completed "..." --remaining "..."', 'desc': '结束会话留下幂等交接记录'},
            {'cmd': 'project-memory audit --repo . --scope current --fail-on high', 'desc': '合并前守住规范文档一致性与新鲜度'},
            {'cmd': 'project-memory dashboard --repo . --serve', 'desc': '打开本地只读可视化看板（仅 127.0.0.1）'},
        ],
        'caveat': '本看板仅从仓库内 canonical 记录与文档实时派生只读视图，不是第二权威存储；'
                  '不执行测试、不替代人工审查或审批，也不修改仓库内任何文件。',
    }


def _safe_json_for_html(obj: dict) -> str:
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True)
    return (raw.replace('&', '\\u0026')
               .replace('<', '\\u003c')
               .replace('>', '\\u003e')
               .replace('\u2028', '\\u2028')
               .replace('\u2029', '\\u2029'))


def dashboard_html(report: dict, *, live: bool = False) -> str:
    """Render a self-contained, zero-CDN, XSS-safe single-file HTML dashboard."""
    payload = _safe_json_for_html(report)
    live_flag = 'true' if live else 'false'
    title_repo = _safe_str((report.get('repo') or {}).get('name'), 'Project Memory')
    safe_title = (title_repo.replace('&', '&amp;').replace('<', '&lt;')
                  .replace('>', '&gt;').replace('"', '&quot;'))
    return _HTML_TEMPLATE.replace('__TITLE__', safe_title).replace(
        '__PAYLOAD_JSON__', payload).replace('__LIVE_MODE__', live_flag)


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


def create_dashboard_server(repo: Path, *, host: str = '127.0.0.1', port: int = 8765,
                            limit: int = 20) -> ThreadingHTTPServer:
    """Create a loopback-only, strictly read-only HTTP server for the dashboard."""
    checked_host = _validate_loopback_host(host)
    checked_port = _validate_port(port)
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 20:
        raise PMError('limit 必须是 1 到 20 之间的整数', code='INVALID_LIMIT',
                      next_command='把 --limit 设为 1 到 20 之间的整数')
    resolved_repo = repo.expanduser().resolve()

    class DashboardHandler(BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002
            return

        def _send_bytes(self, status: int, content_type: str, body: bytes, *,
                        extra_headers: dict[str, str] | None = None, head_only: bool = False):
            self.send_response(status)
            self.send_header('Content-Type', content_type)
            self.send_header('Content-Length', str(len(body)))
            self.send_header('Content-Security-Policy', CSP_HEADER)
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('X-Frame-Options', 'DENY')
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

        def do_POST(self):  # noqa: N802
            self._reject_write()

        def do_PUT(self):  # noqa: N802
            self._reject_write()

        def do_DELETE(self):  # noqa: N802
            self._reject_write()

        def do_PATCH(self):  # noqa: N802
            self._reject_write()

        def do_HEAD(self):  # noqa: N802
            self._dispatch_get(head_only=True)

        def do_GET(self):  # noqa: N802
            self._dispatch_get(head_only=False)

        def _dispatch_get(self, *, head_only: bool):
            parsed = urllib.parse.urlsplit(self.path)
            path = parsed.path
            if path in ('/', '/index.html'):
                report = dashboard_data(resolved_repo, limit=limit)
                body = dashboard_html(report, live=True).encode('utf-8')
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
            if path == '/api/health':
                self._send_json(HTTPStatus.OK, {'ok': True, 'read_only': True, 'version': __version__},
                                head_only=head_only)
                return
            self._send_json(HTTPStatus.NOT_FOUND, {'code': 'NOT_FOUND', 'message': f'未知路径：{path}'},
                            head_only=head_only)

    server_cls = _IPv6ThreadingHTTPServer if ':' in checked_host else ThreadingHTTPServer
    server = server_cls((checked_host, checked_port), DashboardHandler)
    return server


def dashboard_url(server: ThreadingHTTPServer, host: str) -> str:
    actual_port = server.server_address[1]
    formatted_host = f'[{host}]' if ':' in host else host
    return f'http://{formatted_host}:{actual_port}/'


def serve_dashboard(repo: Path, *, host: str = '127.0.0.1', port: int = 8765,
                    open_browser: bool = True, limit: int = 20) -> int:
    server = create_dashboard_server(repo, host=host, port=port, limit=limit)
    url = dashboard_url(server, host)
    print(f'Project Memory 只读可视化看板已启动：{url}', flush=True)
    print('安全边界：仅监听本机回环地址，纯只读派生视图，不修改任何仓库文件。按 Ctrl+C 退出。', flush=True)
    if open_browser:
        try:
            webbrowser.open(url)
        except Exception:
            pass
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print('\n已关闭 Project Memory 只读看板。', file=sys.stderr)
    finally:
        server.server_close()
    return 0


_HTML_TEMPLATE = r'''<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__ — Project Memory 只读看板</title>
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
.btn-primary {
  background: var(--accent);
  color: #fff;
  border-color: var(--accent);
}
.btn-primary:hover { filter: brightness(0.95); }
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
</style>
</head>
<body>
<header class="topbar">
  <div class="brand">
    <span class="brand-mark">PM</span>
    <h1 id="repo-title">Project Memory</h1>
    <span class="badge badge-info badge-mono" id="version-badge">v0</span>
    <span class="badge badge-info badge-mono" id="head-badge">HEAD</span>
    <span class="badge" id="overall-badge">状态</span>
    <span class="badge badge-info" id="mode-badge">只读视图</span>
  </div>
  <div class="meta-row">
    <span class="mono" id="generated-at" style="color:var(--muted)"></span>
    <button class="btn" id="refresh-btn" style="display:none">立即刷新</button>
    <button class="btn" id="theme-btn">深/浅色</button>
  </div>
</header>

<main class="container">
  <div class="search-bar">
    <input id="search-input" class="search-input" type="search" placeholder="搜索文档、ADR、目标、缺陷或概念（支持中英关键词，如 权限 / sandbox / trust_anchors）...">
    <button id="search-btn" class="btn btn-primary">检索</button>
    <button id="clear-search-btn" class="btn">清空</button>
  </div>
  <section id="search-results" class="search-results"></section>

  <section id="kpi-grid" class="kpi-grid"></section>

  <nav class="tabs" role="tablist">
    <button class="tab active" data-tab="overview">总览与行动</button>
    <button class="tab" data-tab="goals">目标与执行</button>
    <button class="tab" data-tab="verification">验证、缺陷与耗时</button>
    <button class="tab" data-tab="knowledge">文档审计与知识图谱</button>
    <button class="tab" data-tab="onboarding">团队接入与 MCP</button>
  </nav>

  <section id="panel-overview" class="panel active"></section>
  <section id="panel-goals" class="panel"></section>
  <section id="panel-verification" class="panel"></section>
  <section id="panel-knowledge" class="panel"></section>
  <section id="panel-onboarding" class="panel"></section>

  <footer id="footer-caveat" class="footer-caveat"></footer>
</main>

<script id="pm-dashboard-data" type="application/json">__PAYLOAD_JSON__</script>
<script>
(function () {
  const LIVE_MODE = __LIVE_MODE__;
  let DATA = JSON.parse(document.getElementById('pm-dashboard-data').textContent);
  let activeTab = 'overview';
  let graphTypeFilter = 'all';
  let auditSeverityFilter = 'all';
  let selectedNodeId = null;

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

  function statusBadge(text, level) {
    const cls = level === 'ok' ? 'badge-ok' : level === 'warn' ? 'badge-warn' : level === 'danger' ? 'badge-danger' : 'badge-info';
    return el('span', { class: 'badge ' + cls }, text);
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
    ob.textContent = overall === 'no_blocking_signals' ? '无阻塞信号' : '需关注 (' + overall + ')';
    ob.className = 'badge ' + (overall === 'no_blocking_signals' ? 'badge-ok' : 'badge-warn');
    document.getElementById('mode-badge').textContent = LIVE_MODE ? '本机只读实时服务' : '离线只读静态快照';
    document.getElementById('generated-at').textContent = '生成时间 ' + (DATA.generated_at || '');
    const refreshBtn = document.getElementById('refresh-btn');
    refreshBtn.style.display = LIVE_MODE ? 'inline-block' : 'none';
    document.getElementById('footer-caveat').textContent = DATA.caveat || '';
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

    host.appendChild(renderTelemetryStrip());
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

    const runRows = runs.map(r => [
      el('span', { class: 'mono' }, r.run_id),
      el('span', { class: 'mono' }, r.goal_id || '-'),
      r.task || '-',
      statusBadge(r.role, r.role === 'verifier' ? 'ok' : 'info'),
      statusBadge(r.status, checkLevel(r.status)),
      (r.agent || '-') + (r.model_id ? (' / ' + r.model_id) : ''),
      el('span', { class: 'mono' }, r.head_sha ? r.head_sha.slice(0, 8) : '-'),
    ]);

    host.appendChild(el('div', { class: 'card' },
      el('div', { class: 'card-head' }, el('h2', null, '目标清单（Goals）'), statusBadge(goals.length + ' 项', 'info')),
      makeTable(['Goal ID', '标题与结果', '状态', '负责人', '成功标准', '更新时间'], goalRows, '当前仓库暂无 Goal 记录；可用 project-memory goal create 创建。')
    ));
    host.appendChild(el('div', { class: 'card' },
      el('div', { class: 'card-head' }, el('h2', null, '最近执行时间线（Agent Runs）'), statusBadge(runs.length + ' 条', 'info')),
      makeTable(['Run ID', 'Goal', '任务', '角色', '状态', 'Agent / 模型', 'SHA'], runRows, '当前仓库暂无 Agent Run 记录；可用 project-memory run start 登记执行。')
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
        makeTable(['ID', '级别', '状态', '摘要', '位置', '修复 SHA'], dRows, '暂无缺陷记录。')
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
      el('div', { class: 'card-head' }, el('h2', null, '知识关系图（点击节点查看详情与证据边）'), typeFilterBar),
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
      el('div', { class: 'card-head' }, el('h2', null, '环境与团队接入自检（doctor）'), statusBadge(doc.status || 'unknown', checkLevel(doc.status))),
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
        renderSearchResults(query, payload.results || [], '实时后端词法检索');
        return;
      } catch (err) {
        renderSearchResults(query, [], '检索失败');
        return;
      }
    }
    const q = query.toLowerCase();
    const hits = [];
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

  function renderAll() {
    renderHeader();
    renderKpis();
    renderOverview();
    renderGoals();
    renderVerification();
    renderKnowledge();
    renderOnboarding();
  }

  document.querySelectorAll('.tab').forEach(btn => {
    btn.addEventListener('click', () => {
      activeTab = btn.getAttribute('data-tab');
      document.querySelectorAll('.tab').forEach(t => t.classList.toggle('active', t === btn));
      document.querySelectorAll('.panel').forEach(p => p.classList.toggle('active', p.id === 'panel-' + activeTab));
    });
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
