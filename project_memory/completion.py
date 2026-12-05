"""Completion reports backed by signed verification and current goal evidence."""
from __future__ import annotations

import subprocess
from html import escape
from pathlib import Path

from .authority import canonical_digest, verification_subject_digest
from .common import PMError, git_sha_optional, utc_now
from .coordination import GIT_SHA, _is_ancestor, evaluate_goal, load_run, verify_approval
from .execution import repo_identity
from .knowledge import audit, load_config
from .verification_review import load_review_record, verification_review
from .workflows import task_id_of


def _verification(repo: Path, task: str, verification_id: str) -> tuple[dict, dict]:
    try:
        review = verification_review(repo, task, verification_id)
        _, _, record = load_review_record(repo, task, verification_id)
    except PMError as exc:
        return {'id': verification_id, 'blockers': [
            {'code': exc.code or 'VERIFICATION_UNAVAILABLE', 'message': str(exc)}]}, {}

    blockers = list(review['blockers'])
    receipt = review['receipt']
    if receipt['valid'] and (type(receipt['exit_code']) is not int or receipt['exit_code'] != 0):
        blockers.append({'code': 'TEST_EXECUTION_FAILED', 'message': '主收据的执行退出码必须为 0'})

    coverage = record.get('coverage_review')
    confirmed = coverage.get('confirmed_criteria') if isinstance(coverage, dict) else None
    required = [row['criterion_id'] for row in review['criteria']]
    if verification_subject_digest(record) != review['subject_sha256']:
        blockers.append({'code': 'VERIFICATION_CHANGED', 'message': '验证记录在检查期间发生变化，请重试'})
    if review['signed_verified'] and (not isinstance(confirmed, list)
            or not all(isinstance(cid, str) for cid in confirmed)
            or sorted(confirmed) != sorted(required)):
        blockers.append({'code': 'SIGNED_CRITERIA_MISMATCH', 'message': '签名确认的范围与必达标准不一致'})

    return {
        'id': verification_id, 'goal_id': review['goal_id'], 'target_head_sha': review['target_head_sha'],
        'authority_status': review['signature']['status'], 'anchor_id': review['signature']['anchor_id'],
        'authority_reason': review['signature']['reason'],
        'receipt_id': receipt['receipt_id'], 'confirmed_criteria': required if not blockers else [],
        'blockers': blockers,
    }, record


def _changed_docs(repo: Path, completion: dict, record: dict) -> list[str]:
    try:
        run = load_run(repo, completion['task'], record['target_run'])
    except PMError:
        return []
    git = run.get('git')
    base = git.get('base_sha') if isinstance(git, dict) else None
    head = completion['verification']['target_head_sha']
    if (canonical_digest(run) != record.get('target_run_sha256')
            or not isinstance(base, str) or not GIT_SHA.fullmatch(base)
            or not GIT_SHA.fullmatch(head) or head != completion['base_sha']
            or not _is_ancestor(repo, base, head)):
        return []
    result = subprocess.run(
        ['git', '-C', str(repo), 'diff', '--name-only', '--diff-filter=ACMR', '-z', base, head, '--'],
        capture_output=True,
    )
    return result.stdout.decode('utf-8', 'replace').split('\0') if result.returncode == 0 else []


def finish_verified(repo: Path, task: dict, verification_id: str, *,
                    scope: str, pr: dict | None = None, ci: dict | None = None,
                    approval_record: Path | None = None, docs_impact: str = 'unknown',
                    docs_justification: str = '', config: dict | None = None) -> dict:
    if scope not in ('local', 'pull-request'):
        raise PMError('完成检查范围必须为 local 或 pull-request')
    task_id = task_id_of(task)
    cfg = config or load_config(repo)
    proof, record = _verification(repo, task_id, verification_id)
    head = git_sha_optional(repo)
    if proof.get('target_head_sha') and proof['target_head_sha'] != head:
        if not any(item['code'] == 'TARGET_COMMIT_NOT_CURRENT' for item in proof['blockers']):
            proof['blockers'].append({'code': 'TARGET_COMMIT_NOT_CURRENT', 'message': '当前提交已变更，请重新验证'})
            proof['confirmed_criteria'] = []
    report = {
        'schema_version': '1.1', 'kind': 'completion_report', 'task': task_id, 'scope': scope,
        'base_sha': head, 'generated_at': utc_now(), 'pr_number': pr.get('number') if pr else None,
        'gates': [], 'next_actions': [], 'verification': proof, 'close_issue_automatically': False,
        'evidence_levels': {'pr_merge': 'none', 'tests': 'none', 'review': 'none',
                            'ci': 'none', 'knowledge_audit': 'locally_observed'},
    }

    def add(gate, status, detail, action=None):
        report['gates'].append({'id': gate, 'status': status, 'detail': detail})
        if status != 'pass' and action and action not in report['next_actions']:
            report['next_actions'].append(action)

    def check(gate, passed, detail, action=None):
        add(gate, 'pass' if passed else 'unknown', detail, action)

    head = proof.get('target_head_sha')
    verified = not proof['blockers']
    if scope == 'pull-request':
        pr = pr or {}
        base_repo = ((pr.get('base') or {}).get('repo') or {}).get('full_name')
        same_pr = (bool(head) and pr.get('_provenance') == 'github_api'
                   and (pr.get('head') or {}).get('sha') == head and isinstance(base_repo, str)
                   and (repo_identity(repo)['remote'] or '').lower() == ('github.com/' + base_repo).lower())
        merged = same_pr and bool(pr.get('merged_at'))
        check('pr_merge_evidence', merged, '已查询到验证提交所属 PR 的合并记录' if merged else
              '需要同仓库、同一验证提交的实时 PR 合并记录', '通过 --pr 和 --slug 查询对应 PR')
        ci = ci or {}
        ci_current = (same_pr and ci.get('_provenance') == 'github_api' and ci.get('head_sha') == head
                      and not ci.get('truncated'))
        ci_state = ci.get('status') if ci_current else None
        ci_pass = ci_state == 'success'
        add('ci_evidence', 'pass' if ci_pass else 'fail' if ci_state == 'failure' else 'unknown',
            '实时 CI 状态为 ' + ci_state if ci_state else '需要验证提交的完整实时 CI 结果',
            '核对 PR 验证提交的 CI 检查并重试')
        if merged:
            report['evidence_levels']['pr_merge'] = 'locally_observed'
        if ci_current:
            report['evidence_levels']['ci'] = 'locally_observed'
        approval = {}
        approval_problem = '需要对该提交签署的授权审批记录'
        if approval_record is not None and head:
            try:
                approval = verify_approval(repo, approval_record, head)
                approval_problem = '、'.join(approval['problems']) or approval_problem
            except PMError as exc:
                approval_problem = str(exc)
        approved = approval.get('verified') and approval.get('scope_kind') == 'commit'
        check('review_attestation', approved, '已核验提交审批 ' + approval['approval_id'] if approved else
              approval_problem, '使用 --approval-record 提供受保护审批方签署的提交审批')
        if approved:
            report['evidence_levels']['review'] = 'human_approved'

    test_blockers = [item for item in proof['blockers'] if item['code'] not in
                     ('AUTHORITY_REVIEW_PENDING', 'SIGNED_MAPPING_INCOMPLETE', 'SIGNED_COVERAGE_MISSING',
                      'SIGNED_CRITERIA_MISMATCH', 'OPEN_HIGH_DEFECTS')]
    tests_ok = not test_blockers
    tests_failed = any(item['code'] == 'TEST_EXECUTION_FAILED' for item in test_blockers)
    add('test_evidence_present', 'pass' if tests_ok else 'fail' if tests_failed else 'unknown',
        f'已核验执行来源和收据 {proof["receipt_id"]}' if tests_ok else
        '执行证据或提交绑定待处理，请查看验证阻塞项')
    if tests_ok:
        report['evidence_levels']['tests'] = 'externally_verified'
    next_review = f'运行 project-memory verification review --task {task_id} --id {verification_id}'
    if proof.get('authority_status') == 'unconfigured':
        next_review = '运行 project-memory verification preflight --role reviewer 检查复核公钥'
    check('independent_verification', verified, f'已核验签名验证 {verification_id}' if verified else
          '需要当前提交的独立验证及完整覆盖签名',
          next_review)

    if verified:
        goal_id = proof['goal_id']
        goal = evaluate_goal(repo, goal_id)
        refs_missing = [item['id'] for item in goal['criteria'] if item['required'] and not any(
            ref.get('kind') == 'verification' and ref.get('ref') == verification_id and ref.get('satisfies')
            for ref in item['evidence'])]
        goal_ready = goal['satisfied'] and not refs_missing
        report['goal'] = {
            'id': goal_id, 'status': goal['evaluation_status'], 'blocking_criteria': goal['blocking'],
            'criteria_without_this_verification': refs_missing, 'open_high_defects': goal['open_high_defects'],
        }
        check('goal_criteria', goal_ready, '目标必达标准已登记本次验证' if goal_ready else
              '目标状态为 ' + goal['evaluation_status'] +
              (f'，待登记或核对 {", ".join(refs_missing)}' if refs_missing else ''),
              (f'运行 project-memory goal evidence --id {goal_id} --all-confirmed --kind verification '
               f'--ref {verification_id}') if refs_missing else f'运行 project-memory goal evaluate --id {goal_id}')
    else:
        check('goal_criteria', False, '先核对当前签名验证，再评估对应目标')

    if docs_impact == 'not-applicable':
        explained = len(docs_justification.strip()) >= 12
        add('docs_impact', 'pass' if explained else 'fail',
            '文档影响理由待人工确认。' + docs_justification if explained else '需要说明文档为何无需调整',
            '补充 --docs-justification 或选择 --docs-impact updated')
    elif docs_impact == 'updated':
        files = []
        if scope == 'local' and proof.get('authority_status') == 'trusted':
            files = _changed_docs(repo, report, record)
        elif scope == 'pull-request' and same_pr and not pr.get('files_partial'):
            files = pr.get('changed_files_list', [])
        prefixes = tuple(root.rstrip('/') + '/' for root in cfg['doc_roots'])
        updated = any(path.startswith(prefixes) and path.endswith('.md') for path in files)
        check('docs_impact', updated, '已观察到规范文档更新，内容待人工审查' if updated else
              '验证范围内未观察到规范文档更新', '核对文档范围，或选择 --docs-impact not-applicable 并说明理由')
    else:
        check('docs_impact', False, '尚未评估文档影响', '使用 --docs-impact 说明文档影响')

    drift = audit(repo, cfg, scope='current')
    high = drift['counts']['high']
    add('knowledge_audit', 'fail' if high else 'pass', f'当前文档审计有 {high} 项高严重度问题',
        '运行 project-memory audit --scope current --fail-on high 查看问题')
    report['blockers'] = [gate['id'] for gate in report['gates'] if gate['status'] != 'pass']
    report['recommendation'] = ('do_not_close' if report['blockers'] else
                                'ready_for_local_review' if scope == 'local' else 'ready_for_human_verification')
    return report


def completion_markdown(report: dict) -> str:
    def safe(value):
        return escape(str(value)).replace('[', '&#91;').replace(']', '&#93;').replace('`', '&#96;').replace('\n', ' ')

    recommendation = {'do_not_close': '还有待处理项', 'ready_for_local_review': '可以提交本地人工复核',
                      'ready_for_human_verification': '可以提交人工完成复核'}
    lines = [f'# 任务 {safe(report["task"])} · 完成检查', '', recommendation[report['recommendation']], '']
    for gate in report['gates']:
        lines.append(f'- `{gate["id"]}` · {gate["status"]} · {safe(gate["detail"])}')
    proof = report.get('verification', {})
    if proof.get('blockers'):
        lines.extend(['', '## 验证阻塞项', ''])
        lines.extend(f'- `{safe(item["code"])}` · {safe(item["message"])}' for item in proof['blockers'])
    if report.get('next_actions'):
        lines.extend(['', '## 下一步', ''])
        lines.extend(f'- {safe(action)}' for action in report['next_actions'])
    return '\n'.join(lines) + '\n'
