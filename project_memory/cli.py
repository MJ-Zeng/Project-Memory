"""Project Memory CLI: non-destructive by default; GitHub adapter is read-only."""
from __future__ import annotations
import argparse
import sys
from pathlib import Path
from . import __version__
from .common import PMError, atomic_replace, ensure_utf8_stdio, json_text, require_repo, safe_json
from .bootstrap import init, sync_tooling
from .knowledge import create_adr, create_document, audit, load_config, load_reference_manifest
from .graph import build_graph, lexical_search, semantic_search
from .workflows import context, handoff, finish
from .completion import completion_markdown, finish_verified
from .execution import run_command
from .timing import timing_markdown, timing_report
from .agent_contract import compact_payload
from .experience import (doctor_markdown, doctor_report, guide_markdown, guide_report,
                         status_markdown, status_report)
from .dashboard import dashboard_data, dashboard_html, serve_dashboard
from .workbench import build_context_pack
from .mcp_server import serve as serve_mcp
from .coordination import (create_goal, goal_list, goal_show, evaluate_goal, add_goal_evidence,
                           add_confirmed_goal_evidence,
                           transition_goal, start_run, checkpoint_run, resume_run, finish_run,
                           run_show, iter_runs, verify_run, defect_list, defect_show,
                           update_defect, reconcile, audit_verify, audit_head, audit_migrate,
                           write_audit_checkpoint_request, attach_audit_checkpoint,
                           write_approval_request, attach_approval, verify_approval,
                           verify_approval_records, approval_list)
from .evidence import evidence_request, evidence_attach, evidence_verify
from .execution_attestation import execution_attestation_attach, execution_attestation_request
from .receipt_bundle import receipt_export, receipt_import
from .verification_bundle import verification_export, verification_import
from .verification_preflight import (SIGNING_ROLES, verification_preflight,
                                     verification_preflight_markdown, verification_probe_request)
from .verification_result import verification_export_result, verification_import_result
from .verification_review import review_markdown, verification_review
from .verification_signing import verification_signing_attach, verification_signing_request
from .gh import GitHubReader


def repo_path(repo: Path, value: Path | None) -> Path | None:
    if value is None or value.is_absolute():
        return value
    return repo / value


class _ParserError(Exception):
    def __init__(self, message: str, parser):
        super().__init__(message)
        self.parser = parser


class _Parser(argparse.ArgumentParser):
    def __init__(self, *args, **kwargs):
        kwargs['add_help'] = False
        super().__init__(*args, **kwargs)
        self._positionals.title = '位置参数'
        self._optionals.title = '选项'
        self.add_argument('-h', '--help', action='help', default=argparse.SUPPRESS, help='显示帮助并退出')

    def format_help(self):
        return super().format_help().replace('usage: ', '用法：', 1)

    def format_usage(self):
        return super().format_usage().replace('usage: ', '用法：', 1)

    def error(self, message):
        for english, chinese in (
            ('unrecognized arguments: ', '无法识别的参数：'),
            ('the following arguments are required: ', '缺少必需参数：'),
            ('invalid choice: ', '无效选项：'),
            ('invalid int value: ', '无效整数值：'),
            ('expected one argument', '需要一个参数'),
            ('expected 0 arguments', '不接受参数'),
            ('not allowed with argument', '不能与以下参数同时使用：'),
            ('ambiguous option: ', '参数有歧义：'),
        ):
            message = message.replace(english, chinese)
        raise _ParserError(message, self)


def _add_roots(s):
    s.add_argument('--docs-root', action='append', help='规范文档根目录，相对仓库路径（可重复）')
    s.add_argument('--mirror-root', action='append', help='只读镜像根目录，用于检查与规范文档的分歧')
    s.add_argument('--legacy-root', action='append', help='标记为历史材料的根目录')
    s.add_argument('--frozen-root', action='append', help='冻结快照根目录；其中的候选不得当作当前知识')
    s.add_argument('--evidence-root', action='append', help='证据材料根目录；只作为证据，不作为当前知识')


def _leaf(sub, name, desc):
    """Nested command; --repo is only present when supplied after the leaf name."""
    s = sub.add_parser(name, help=desc)
    s.add_argument('--repo', default=argparse.SUPPRESS, type=Path, help='本地仓库或工作区路径')
    return s


_HELP_EPILOG = '''命令分层速查（首次使用可运行 `project-memory guide --tier starter`）：
  第 1 层 · 5 分钟轻量日常（零密钥）: init, relay, dashboard, status, handoff, decision, search, doctor, audit, mcp, guide
  第 2 层 · 多人多 Agent 接力协作   : start, goal, run, new-doc, graph, reconcile, timing, finish
  第 3 层 · 高规范独立验证与门禁    : test-run, verify, verification, receipt, execution-attestation, defect, approval, evidence, sync-tooling'''


def parser():
    p = _Parser(prog='project-memory', description='面向仓库、多 Agent 共用的项目记忆工具',
                epilog=_HELP_EPILOG, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument('--version', action='version', version=f'project-memory {__version__}',
                   help='显示版本并退出；版本只有一个来源 project_memory.__version__')
    p.add_argument('--response-profile', choices=['full', 'compact'], default='full',
                   help='Agent JSON 输出档位；compact 会有损截断长列表和长字符串')
    p.add_argument('--json-errors', action='store_true', help='把参数错误和 PMError 以 JSON 写到 stderr，便于自动化恢复')
    sub = p.add_subparsers(dest='command', required=True)

    def base(name, desc):
        s = sub.add_parser(name, help=desc)
        s.add_argument('--repo', default='.', type=Path, help='本地仓库或工作区路径')
        return s

    s = base('init', '初始化，不覆盖已有文件')
    s.add_argument('--install', choices=['agents', 'claude', 'both', 'none'], default='agents', help='安装 Skill 的位置：agents、claude、both 或 none')
    s.add_argument('--docs-root', help='首次接入的规范文档根目录（默认 docs）；已有 doc/ 时必须显式传入 --docs-root')
    s.add_argument('--mirror-root', action='append', help='写入配置的只读镜像根目录')
    s.add_argument('--legacy-root', action='append', help='写入配置的历史材料根目录')
    s.add_argument('--profile', choices=['full', 'overlay'], help='首次接入方式（默认 full）；overlay 仅增加项目记忆文件及 ADR 目录说明')
    s.add_argument('--entry-doc', help='overlay 首次接入的仓库内 Markdown 入口；文件缺失时生成待核查草稿')
    s = base('sync-tooling', '刷新仓库内 vendored 工具；默认只预览')
    s.add_argument('--write', action='store_true', help='实际写入；不删除 extra 文件，也不覆盖已安装的 Skill 副本')
    s = base('status', '一屏汇总当前状态、阻塞、下一步与验证耗时')
    s.add_argument('--format', choices=['markdown', 'json'], default='markdown', help='输出格式；默认 Markdown，适合人类阅读')
    s.add_argument('--limit', type=int, default=5, help='每类风险、目标和记录的最大条数')
    s.add_argument('--output', type=Path, help='同时写入指定文件；不影响 stdout 输出')
    s = base('doctor', '检查安装、配置、入口文档和仓库内工具副本')
    s.add_argument('--format', choices=['markdown', 'json'], default='markdown', help='输出格式；默认 Markdown，适合人类阅读')
    s.add_argument('--output', type=Path, help='同时写入指定文件；不影响 stdout 输出')
    s = base('relay', '一键生成换对话/换模型直接喂给下一个 AI 的项目记忆接力包（只读、零 API Key）')
    s.add_argument('--format', choices=['markdown', 'json'], default='markdown', help='输出格式；默认可直接粘贴给 AI 的 Markdown')
    s.add_argument('--max-chars', type=int, default=3600, help='接力包最大字符预算（600–20000，默认 3600）')
    s.add_argument('--output', type=Path, help='同时写入指定文件；不影响 stdout 输出')
    s = base('dashboard', '生成单文件只读看板 HTML，或启动本机可视化工作台（默认只读，--writable 可交互）')
    s.add_argument('--format', choices=['html', 'json'], default='html', help='导出格式；默认 html 单文件看板')
    s.add_argument('--limit', type=int, default=20, help='时间线、收据与状态列表的最大条数（1–20）')
    s.add_argument('--output', type=Path, help='将离线看板写入指定路径（不与 --serve 同用）')
    s.add_argument('--serve', action='store_true', help='启动本机 Web 看板服务（仅允许回环地址，默认只读）')
    s.add_argument('--writable', action='store_true',
                   help='仅配合 --serve：启用本机可交互工作台写入接口（强制回环、Host/Origin 校验与随机令牌保护，不含私钥审批）')
    s.add_argument('--host', default='127.0.0.1', help='--serve 监听地址；仅允许 127.0.0.1 / localhost / ::1')
    s.add_argument('--port', type=int, default=8765, help='--serve 监听端口（0 表示自动分配空闲端口）')
    s.add_argument('--no-open', action='store_true', help='--serve 启动时不自动打开系统浏览器')
    s = base('guide', '按 5 分钟日常 / 团队接力 / 高规范治理三层输出只读命令速查')
    s.add_argument('--tier', choices=['all', 'starter', 'team', 'governance'], default='all', help='筛选展示层级（默认 all）')
    s.add_argument('--format', choices=['markdown', 'json'], default='markdown', help='输出格式；默认 Markdown')
    s.add_argument('--output', type=Path, help='同时写入指定文件；不影响 stdout 输出')
    s = base('mcp', '启动只读 MCP stdio 服务：状态、词法检索、验证耗时')
    s = base('start', '生成任务上下文包')
    s.add_argument('--issue', type=int)
    s.add_argument('--issue-file', type=Path)
    s.add_argument('--task-file', type=Path, help='本地任务 JSON（含 id/title/body），不要求 GitHub Issue')
    s.add_argument('--slug', help='GitHub 仓库，格式 owner/repo')
    s.add_argument('--top-k', type=int, default=6)
    s.add_argument('--output', type=Path)
    _add_roots(s)
    s = base('handoff', '生成可重试、不覆盖的 Agent 交接记录')
    s.add_argument('--task', required=True, help='数字 Issue 编号或稳定的本地任务 ID')
    s.add_argument('--agent', required=True)
    s.add_argument('--run-id', required=True)
    s.add_argument('--base-sha')
    s.add_argument('--completed', action='append', default=[])
    s.add_argument('--remaining', action='append', default=[])
    s.add_argument('--blocker', action='append', default=[])
    s.add_argument('--evidence', action='append', default=[])
    s.add_argument('--store', type=Path, help='覆盖交接记录目录；用于保持被审计仓库只读')
    s = base('finish', '生成只读的完成门禁')
    s.add_argument('--task', help='直接使用稳定的任务 ID')
    s.add_argument('--issue', type=int)
    s.add_argument('--issue-file', type=Path)
    s.add_argument('--task-file', type=Path)
    s.add_argument('--slug')
    s.add_argument('--pr', type=int)
    s.add_argument('--pr-file', type=Path)
    s.add_argument('--verification', help='绑定当前提交的签名验证 ID')
    s.add_argument('--scope', choices=['pull-request', 'local'], default='pull-request')
    s.add_argument('--approval-record', type=Path, help='对当前验证提交签署的审批记录')
    s.add_argument('--test-evidence', help='自由文本证据指针；单独出现不会让门禁通过')
    s.add_argument('--test-command')
    s.add_argument('--test-exit', type=int)
    s.add_argument('--test-log')
    s.add_argument('--ci-url')
    s.add_argument('--ci-status')
    s.add_argument('--docs-impact', choices=['updated', 'not-applicable', 'unknown'], default='unknown')
    s.add_argument('--docs-justification', default='')
    s.add_argument('--reviewed-by', help='人工审查声明；单独出现不会让门禁通过')
    s.add_argument('--review-url')
    s.add_argument('--review-state')
    s.add_argument('--format', choices=['json', 'markdown'], default='json')
    s.add_argument('--require-ready', action='store_true', help='有待处理项时退出码为 2')
    s.add_argument('--output', type=Path)
    _add_roots(s)
    s = base('decision', '生成 Proposed 状态的 ADR，不会批准')
    s.add_argument('--title', required=True)
    s.add_argument('--topic', required=True)
    s.add_argument('--issue', type=int, required=True)
    s.add_argument('--owner', required=True)
    s.add_argument('--options', default='')
    s.add_argument('--rationale', required=True)
    s.add_argument('--supersedes', default='')
    s = base('new-doc', '按固定格式生成文档骨架，不覆盖已有文件')
    s.add_argument('--id', required=True, help='稳定的文档 ID，例如 DOC-CACHE-001')
    s.add_argument('--title', required=True)
    s.add_argument('--kind', choices=['canonical', 'evidence'], required=True)
    s.add_argument('--status', choices=['draft', 'in_flight', 'evidence'], required=True)
    s.add_argument('--owner', required=True)
    s.add_argument('--path', required=True, help='位于配置的文档根目录之下的 .md 相对路径')
    s.add_argument('--issue', type=int)
    _add_roots(s)
    s = base('audit', '审计本地文档的元数据与一致性')
    s.add_argument('--fail-on', choices=['high', 'medium', 'low', 'none'], default='none')
    s.add_argument('--scope', choices=['all', 'current'], default='all', help='current 只审规范根目录中 current/draft/in-flight/未分类的文档和所有 ADR，不包含 mirror、legacy、evidence 和历史文档')
    s.add_argument('--allow-empty', action='store_true', help='没有规范文档时不报错')
    s.add_argument('--repo-manifest', type=Path, help='只读仓库清单 JSON；只含路径元数据，不读取文件内容')
    s.add_argument('--path-source', choices=['manifest', 'filesystem', 'shadow'], help='显式声明路径证据来源')
    s.add_argument('--output', type=Path)
    _add_roots(s)
    g = s.add_subparsers(dest='audit_command')
    c = _leaf(g, 'verify', '从 genesis 重算执行审计链并校验签名 checkpoint')
    c.add_argument('--output', type=Path)
    c = _leaf(g, 'head', '显示审计链头、长度与 checkpoint 状态')
    c.add_argument('--output', type=Path)
    c = _leaf(g, 'migrate', '为旧版无链审计行补建哈希链；迁移本身不产生信任')
    c.add_argument('--output', type=Path)
    c = _leaf(g, 'checkpoint-request', '为 achieved 生成未签名 checkpoint 请求，供 anchor 签名')
    c.add_argument('--goal', required=True)
    c.add_argument('--approved-by')
    c.add_argument('--output', type=Path)
    c = _leaf(g, 'checkpoint-attach', '附加仓库外 anchor 已签名的 checkpoint')
    c.add_argument('--signature', required=True, type=Path)
    c.add_argument('--output', type=Path)
    s = base('graph', '用本地文档和快照构建证据图')
    s.add_argument('--output', type=Path)
    _add_roots(s)
    s = base('search', '在知识图中检索，并标注来源与权威级别')
    s.add_argument('query')
    s.add_argument('--backend', choices=['lexical', 'semantic'], default='lexical')
    s.add_argument('--model', help='语义模式使用的本地 sentence-transformers 模型目录')
    s.add_argument('--top-k', type=int, default=6)
    s.add_argument('--include-archived', action='store_true', help='包含 legacy、历史和被替代的文档')
    s.add_argument('--include-mirror', action='store_true', help='包含镜像副本')
    _add_roots(s)

    s = base('goal', '目标记忆：成功标准、证据与状态转换')
    g = s.add_subparsers(dest='goal_command', required=True)
    c = _leaf(g, 'create', '创建 Goal；默认 proposed，不自动批准')
    c.add_argument('--id', required=True)
    c.add_argument('--title', required=True)
    c.add_argument('--background', default='')
    c.add_argument('--outcome', required=True)
    c.add_argument('--owner', required=True)
    c.add_argument('--criterion', action='append', default=[], help='必达成功标准，可重复')
    c.add_argument('--issue', action='append', type=int, default=[])
    c.add_argument('--adr', action='append', default=[])
    c.add_argument('--pr', action='append', type=int, default=[])
    c.add_argument('--constraint', action='append', default=[])
    c.add_argument('--status', choices=['proposed', 'approved', 'active'], default='proposed')
    c.add_argument('--approved-by')
    c.add_argument('--dry-run', action='store_true')
    c = _leaf(g, 'show', '查看 Goal、执行、验证和缺陷汇总')
    c.add_argument('--id', required=True)
    _leaf(g, 'list', '列出 Goal')
    c = _leaf(g, 'evaluate', '按成功标准检查证据，不依赖 Issue 是否关闭')
    c.add_argument('--id', required=True)
    c = _leaf(g, 'evidence', '为成功标准添加可核验证据')
    c.add_argument('--id', required=True)
    scope = c.add_mutually_exclusive_group(required=True)
    scope.add_argument('--criterion', help='单个成功标准 ID')
    scope.add_argument('--all-confirmed', action='store_true', help='登记验证签名已确认的全部必达标准')
    c.add_argument('--kind', required=True,
                   choices=['verification', 'commit', 'test', 'manual', 'approval'])
    c.add_argument('--ref', required=True)
    c.add_argument('--note', default='')
    c.add_argument('--approved-by')
    c.add_argument('--exit-code', type=int)
    c = _leaf(g, 'transition', '执行受控的 Goal 状态转换')
    c.add_argument('--id', required=True)
    c.add_argument('--to', required=True)
    c.add_argument('--approved-by')
    c.add_argument('--reason', default='')
    c.add_argument('--dry-run', action='store_true')

    s = base('approval', '签名审批事件：请求、外部签名、附加与验签')
    g = s.add_subparsers(dest='approval_command', required=True)
    c = _leaf(g, 'request', '生成未签名审批请求，交由仓库外私钥签名')
    c.add_argument('--commit', required=True)
    c.add_argument('--goal')
    c.add_argument('--criterion')
    c.add_argument('--verification')
    c.add_argument('--approver', required=True)
    c.add_argument('--decision', choices=['approve', 'reject'], default='approve')
    c.add_argument('--statement', default='')
    c.add_argument('--output', required=True, type=Path)
    c = _leaf(g, 'attach', '本地校验签名并附加审批记录')
    c.add_argument('--request', required=True, type=Path)
    c.add_argument('--signature', required=True, type=Path)
    c.add_argument('--anchor', required=True, type=Path)
    c.add_argument('--output', type=Path)
    c = _leaf(g, 'verify', '用受保护审批锚验证记录、决定与提交')
    source = c.add_mutually_exclusive_group(required=True)
    source.add_argument('--record', type=Path)
    source.add_argument('--records-dir', type=Path,
                        help='批量验证目录下 *.json；扫描结果如实输出，'
                             '--require-approve 决定退出码是否为门禁')
    c.add_argument('--commit', required=True)
    c.add_argument('--require-approve', action='store_true',
                   help='仅配合 --records-dir：带此标志时，只有存在一条 '
                        'trusted+approve+提交匹配的审批才 exit 0，否则 exit 2；'
                        '不带此标志时扫描完成即 exit 0，只报告结果')
    c.add_argument('--json', action='store_true')
    c = _leaf(g, 'list', '列出审批记录')
    c.add_argument('--commit')
    c.add_argument('--goal')
    c.add_argument('--json', action='store_true')

    s = base('receipt', '跨检出目录移交执行收据和证据')
    g = s.add_subparsers(dest='receipt_command', required=True)
    c = _leaf(g, 'export', '将收据和证据导出到新目录')
    c.add_argument('--receipt', required=True, help='完整的执行收据 ID')
    c.add_argument('--output', type=Path, required=True)
    c = _leaf(g, 'import', '校验并导入收据包目录')
    c.add_argument('--bundle', type=Path, required=True)

    s = base('execution-attestation', '提交隔离执行的外部签名记录')
    g = s.add_subparsers(dest='attestation_command', required=True)
    c = _leaf(g, 'request', '导出既有隔离收据的规范签名载荷')
    c.add_argument('--receipt', required=True, help='完整的执行收据 ID')
    c.add_argument('--output', required=True, type=Path)
    c = _leaf(g, 'attach', '导入授权方返回的分离签名')
    c.add_argument('--request', required=True, type=Path)
    c.add_argument('--signature', required=True, type=Path)
    c.add_argument('--anchor', required=True, type=Path, help='用于本次验签的公钥文档')

    s = base('evidence', '签名证据清单：请求、外部签名、附加与验签')
    g = s.add_subparsers(dest='evidence_command', required=True)
    c = _leaf(g, 'request', '生成未签名证据清单请求，计算文件哈希与提交树')
    c.add_argument('--commit', required=True)
    c.add_argument('--path', action='append', required=True,
                   help='仓库内的文件或目录（可重复；目录递归展开为普通文件）')
    c.add_argument('--statement', default='')
    c.add_argument('--output', required=True, type=Path)
    c = _leaf(g, 'attach', '本地校验签名并附加证据清单记录')
    c.add_argument('--request', required=True, type=Path)
    c.add_argument('--signature', required=True, type=Path)
    c.add_argument('--anchor', required=True, type=Path)
    c.add_argument('--output', required=True, type=Path)
    c = _leaf(g, 'verify', '用受保护审批锚验证清单、提交、树与文件内容')
    c.add_argument('--manifest', required=True, type=Path)
    c.add_argument('--commit', required=True)
    c.add_argument('--json', action='store_true')

    s = base('run', 'Agent 执行记忆：启动、检查点、恢复、结束')
    g = s.add_subparsers(dest='run_command', required=True)
    c = _leaf(g, 'start', '登记一次可恢复的执行')
    c.add_argument('--goal', required=True)
    c.add_argument('--task', required=True)
    c.add_argument('--run-id', required=True)
    c.add_argument('--agent', required=True)
    c.add_argument('--model-provider', required=True)
    c.add_argument('--model-id', required=True)
    c.add_argument('--tool')
    c.add_argument('--session-id')
    c.add_argument('--branch')
    c.add_argument('--base-sha')
    c.add_argument('--authorization')
    c.add_argument('--role', choices=['executor', 'verifier'], default='executor')
    c.add_argument('--status', choices=['queued', 'running', 'paused'], default='running')
    c.add_argument('--dry-run', action='store_true')
    c = _leaf(g, 'checkpoint', '写入不可变检查点，便于中断恢复')
    c.add_argument('--task', required=True)
    c.add_argument('--run-id', required=True)
    c.add_argument('--completed', action='append', default=[])
    c.add_argument('--remaining', action='append', default=[])
    c.add_argument('--blocker', action='append', default=[])
    c.add_argument('--evidence', action='append', default=[])
    c.add_argument('--head-sha')
    c.add_argument('--note', default='')
    c = _leaf(g, 'finish', '结束执行并生成 1.2 交接记录')
    c.add_argument('--task', required=True)
    c.add_argument('--run-id', required=True)
    c.add_argument('--completed', action='append', default=[])
    c.add_argument('--remaining', action='append', default=[])
    c.add_argument('--blocker', action='append', default=[])
    c.add_argument('--evidence', action='append', default=[])
    c.add_argument('--head-sha')
    c.add_argument('--commit', action='append', default=[])
    c.add_argument('--changed-file', action='append', default=[])
    c.add_argument('--test-command')
    c.add_argument('--test-exit', type=int)
    c.add_argument('--test-log')
    c.add_argument('--tests-file', type=Path, help='JSON 数组，包含 command/exit_code/log')
    c.add_argument('--open-question', action='append', default=[])
    c.add_argument('--next-action', action='append', default=[])
    c.add_argument('--status', choices=['submitted', 'failed', 'cancelled'], default='submitted')
    c.add_argument('--dry-run', action='store_true')
    c = _leaf(g, 'resume', '生成接手包并检查基准、交接和冲突')
    c.add_argument('--task', required=True)
    c.add_argument('--run-id')
    c.add_argument('--goal')
    c = _leaf(g, 'show', '查看单次执行、检查点、交接和验证')
    c.add_argument('--task', required=True)
    c.add_argument('--run-id', required=True)
    c = _leaf(g, 'list', '列出执行记录')
    c.add_argument('--task')
    c.add_argument('--goal')

    s = base('verify', '独立验证记录；验证者不能是被验证的执行')
    s.add_argument('--target-run', required=True)
    s.add_argument('--verifier-run', required=True)
    s.add_argument('--standard', required=True)
    s.add_argument('--verdict', required=True, choices=['pass', 'fail', 'inconclusive'])
    s.add_argument('--evidence-level', required=True,
                   # B-9: externally_verified is accepted only together with
                   # --pr, which fetches the real CI outcome; human_approved
                   # stays blocked because the CLI cannot authenticate a reviewer.
                   choices=['agent_claimed', 'locally_observed', 'externally_verified'])
    s.add_argument('--pr', dest='pr_number', type=int,
                   help='PR 编号；设置 GITHUB_REPOSITORY 后从 GitHub API 读取 CI 状态（外部取证）')
    s.add_argument('--test-command')
    s.add_argument('--test-exit', type=int)
    s.add_argument('--test-log')
    s.add_argument('--ci-url')
    s.add_argument('--ci-status')
    s.add_argument('--review-url')
    s.add_argument('--review-state')
    s.add_argument('--findings-file', type=Path)
    s.add_argument('--verification-id')
    s.add_argument('--resolves-defect', action='append', default=[])
    s.add_argument('--expected-sha')
    coverage = s.add_mutually_exclusive_group()
    coverage.add_argument('--criterion-evidence', type=Path,
                          help='JSON：每个必达标准到证据的映射（criterion evidence mapping）')
    coverage.add_argument('--covers', action='append', nargs=2, metavar=('ID', '说明'),
                          help='用同一份通过的本地收据为该标准记录覆盖说明（可重复，待复核）')
    s.add_argument('--test-receipt',
                   help='test-run 生成的执行收据 ID 或路径；locally_observed 必须提供')
    s.add_argument('--dry-run', action='store_true')

    s = base('verification', '查看、签署和导入验证复核材料')
    v = s.add_subparsers(dest='verification_command', required=True)
    c = _leaf(v, 'preflight', '试点前检查隔离执行器或所选角色的签名往返')
    c.add_argument('--role', choices=('executor', *SIGNING_ROLES), default='reviewer')
    c.add_argument('--trusted-backend', choices=['auto', 'wsl', 'linux'], help='执行者使用的可信执行后端')
    c.add_argument('--wsl-distro', help='执行者使用的 WSL2 发行版')
    c.add_argument('--probe', type=Path, help='签名探测请求的原始文件')
    c.add_argument('--signature', type=Path, help='探测的外部分离签名')
    c.add_argument('--format', choices=['markdown', 'json'], default='markdown')
    c = _leaf(v, 'probe-request', '生成一份供授权签名方验证连通性的请求')
    c.add_argument('--role', choices=SIGNING_ROLES, default='reviewer')
    c.add_argument('--output', type=Path, required=True, help='新的探测请求文件')
    c = _leaf(v, 'review', '只读展示验证记录、成功标准与执行来源')
    c.add_argument('--task', required=True)
    c.add_argument('--id', required=True, help='验证记录 ID')
    c.add_argument('--format', choices=['markdown', 'json'], default='markdown')
    c = _leaf(v, 'export', '移交待复核草稿、执行记录和收据证据')
    c.add_argument('--task', required=True)
    c.add_argument('--id', required=True, help='验证记录 ID')
    c.add_argument('--output', type=Path, required=True, help='新的验证包目录')
    c = _leaf(v, 'import', '在同一仓库的检出中导入待复核草稿')
    c.add_argument('--bundle', type=Path, required=True, help='完整的验证包目录')
    c = _leaf(v, 'request', '为已逐项确认的成功标准导出待签文件')
    c.add_argument('--task', required=True)
    c.add_argument('--id', required=True, help='验证记录 ID')
    c.add_argument('--confirm', action='append', required=True, help='已核对覆盖的标准 ID，可重复')
    c.add_argument('--output', type=Path, required=True)
    c = _leaf(v, 'attach', '用受保护信任锚验证并导入覆盖复核签名')
    c.add_argument('--task', required=True)
    c.add_argument('--id', required=True, help='验证记录 ID')
    c.add_argument('--request', type=Path, required=True)
    c.add_argument('--signature', type=Path, required=True)
    c = _leaf(v, 'export-result', '打包已签名的复核结果和执行来源')
    c.add_argument('--task', required=True)
    c.add_argument('--id', required=True, help='验证记录 ID')
    c.add_argument('--output', type=Path, required=True, help='回传 JSON 文件')
    c = _leaf(v, 'import-result', '将已签结果导入持有原草稿和收据的工作区')
    c.add_argument('--bundle', type=Path, required=True, help='回传 JSON 文件')

    s = base('test-run', '在不可变提交快照中执行命令并生成执行收据')
    s.add_argument('--command', dest='exec_command', required=True,
                   help='在快照内执行的命令')
    s.add_argument('--commit', help='要快照的完整 SHA；默认 HEAD')
    s.add_argument('--agent', default='unknown-agent', help='执行者标识')
    s.add_argument('--timeout', type=int, default=900, help='超时秒数')
    s.add_argument('--trusted', action='store_true',
                   help='在 WSL2 或 Linux 本机 namespace 中隔离执行，预检失败即停止')
    s.add_argument('--trusted-backend', choices=['auto', 'wsl', 'linux'], default='auto',
                   help='指定隔离执行后端，默认按宿主选择')
    s.add_argument('--allow-local-untrusted', action='store_true',
                   help='显式允许在宿主上以普通子进程执行（无 OS 隔离）；收据标记 local_untrusted')
    s.add_argument('--wsl-distro', help='指定 WSL2 发行版；默认使用系统默认发行版')
    s.add_argument('--subject', help='可选：被验证对象标识（写入收据）')
    s.add_argument('--changed-at', help='可选：显式改动开始时间（ISO 8601，带时区）；默认用提交 committer timestamp')
    s.add_argument('--output', type=Path)

    s = base('timing', '统计执行收据中的改动到验证耗时')
    g = s.add_subparsers(dest='timing_command', required=True)
    c = _leaf(g, 'report', '汇总改动到验证耗时与命令执行时长')
    c.add_argument('--format', choices=['json', 'markdown'], default='json')
    c.add_argument('--limit', type=int, default=100, help='JSON records / Markdown 最近记录的最大条数')
    c.add_argument('--output', type=Path)

    s = base('defect', '缺陷记录与修复状态')
    g = s.add_subparsers(dest='defect_command', required=True)
    c = _leaf(g, 'list', '列出缺陷')
    c.add_argument('--task')
    c.add_argument('--status', choices=['open', 'fixed', 'verified', 'wontfix', 'closed'])
    c = _leaf(g, 'show', '查看缺陷')
    c.add_argument('--id', required=True)
    c = _leaf(g, 'update', '更新缺陷状态；fixed 必须绑定提交 SHA，verified 只能由复验产生')
    c.add_argument('--id', required=True)
    c.add_argument('--status', required=True, choices=['open', 'fixed', 'wontfix', 'closed'])
    c.add_argument('--fixed-in-sha')
    c.add_argument('--note', default='')
    c.add_argument('--dry-run', action='store_true')

    s = base('reconcile', '对账 Goal、执行、验证、缺陷、ADR 与当前文档')
    s.add_argument('--format', choices=['json', 'markdown'], default='json')
    s.add_argument('--output', type=Path)
    s.add_argument('--fail-on', choices=['high', 'medium', 'low', 'none'], default='none')
    _add_roots(s)
    return p


def _config(args, repo):
    cfg = load_config(repo)
    if getattr(args, 'docs_root', None):
        cfg['doc_roots'] = args.docs_root
    if getattr(args, 'mirror_root', None):
        cfg['mirror_roots'] = args.mirror_root
    if getattr(args, 'legacy_root', None):
        cfg['legacy_roots'] = args.legacy_root
    if getattr(args, 'frozen_root', None):
        cfg['frozen_roots'] = args.frozen_root
    if getattr(args, 'evidence_root', None):
        cfg['evidence_roots'] = args.evidence_root
    return cfg


def load_task(args):
    if getattr(args, 'task_file', None):
        obj = safe_json(args.task_file)
        if not isinstance(obj, dict):
            raise PMError('任务文件必须是 JSON 对象')
        if getattr(args, 'issue', None) and obj.get('number') != args.issue:
            raise PMError('Issue 编号与 --task-file 中的 number 不一致')
        obj['_provenance'] = 'local_task_file'
        return obj
    if getattr(args, 'issue_file', None):
        obj = safe_json(args.issue_file)
        if not isinstance(obj, dict):
            raise PMError('Issue 文件必须是 JSON 对象')
        if getattr(args, 'issue', None) and obj.get('number') != args.issue:
            raise PMError('Issue 编号与 --issue-file 中的 number 不一致')
        obj['_provenance'] = 'local_issue_file'
        return obj
    if not getattr(args, 'issue', None) or not args.slug:
        raise PMError('请提供 --task-file、--issue-file，或同时提供 --issue 与 --slug',
                      code='TASK_SOURCE_REQUIRED',
                      next_command='离线使用 --task-file；在线查询同时提供 --issue 与 --slug')
    return GitHubReader(args.slug).issue(args.issue)


def load_pr(args):
    if args.pr_file:
        obj = safe_json(args.pr_file)
        if not isinstance(obj, dict):
            raise PMError('PR 文件必须是 JSON 对象')
        if args.pr is not None and obj.get('number') != args.pr:
            raise PMError('PR 编号与 --pr-file 中的 number 不一致')
        obj['_provenance'] = 'local_pr_file'
        return obj
    if args.pr:
        if not args.slug:
            raise PMError('使用 --pr 时必须同时提供 --slug 才能查询 GitHub')
        return GitHubReader(args.slug).pull(args.pr)
    return None


def completion_report(repo, args):
    if args.task is not None and any(value is not None for value in (args.task_file, args.issue_file, args.issue)):
        raise PMError('--task 与任务或 Issue 来源只能选一个')
    if args.scope == 'local' and any(value is not None for value in (args.pr, args.pr_file, args.approval_record)):
        raise PMError('PR 和提交审批参数用于 --scope pull-request')
    task = {'id': args.task} if args.task is not None else load_task(args)
    config = _config(args, repo)
    if args.verification is None:
        if args.scope == 'local' or args.approval_record is not None:
            raise PMError('本地收尾或提交审批需要 --verification')
        return finish(repo, task, load_pr(args), args.test_evidence, args.docs_impact,
                      args.docs_justification, args.reviewed_by, config,
                      test_command=args.test_command, test_exit=args.test_exit, test_log=args.test_log,
                      ci_url=args.ci_url, ci_status=args.ci_status,
                      review_url=args.review_url, review_state=args.review_state)
    if any(value is not None for value in (
            args.test_evidence, args.test_command, args.test_exit, args.test_log,
            args.ci_url, args.ci_status, args.reviewed_by, args.review_url, args.review_state)):
        raise PMError('签名验证模式从验证记录和实时 PR 读取证据，请移除旧版声明参数')
    pr = load_pr(args)
    ci = None
    if args.pr and args.pr_file is None:
        try:
            ci = GitHubReader(args.slug).pull_request_ci_status(args.pr)
        except PMError:
            pass  # The report retains an explicit, blocking CI gate.
    return finish_verified(repo, task, args.verification, scope=args.scope, pr=pr, ci=ci,
                           approval_record=repo_path(repo, args.approval_record),
                           docs_impact=args.docs_impact, docs_justification=args.docs_justification, config=config)


_RESPONSE_PROFILE = 'full'


def emit(obj, output: Path | None = None):
    if _RESPONSE_PROFILE == 'compact':
        obj = compact_payload(obj)
    s = json_text(obj)
    if output:
        atomic_replace(output, s)
    print(s, end='')


def run(args):
    global _RESPONSE_PROFILE
    _RESPONSE_PROFILE = getattr(args, 'response_profile', 'full')
    repo = require_repo(args.repo)
    if args.command == 'init':
        emit(init(repo, args.install, args.docs_root, args.profile, args.mirror_root, args.legacy_root,
                  entry_doc=args.entry_doc))
    elif args.command == 'sync-tooling':
        emit(sync_tooling(repo, args.write))
    elif args.command == 'status':
        report = status_report(repo, limit=args.limit)
        if args.format == 'markdown':
            text = status_markdown(report)
            if args.output:
                atomic_replace(args.output, text)
            print(text, end='' if text.endswith('\n') else '\n')
        else:
            emit(report, args.output)
    elif args.command == 'doctor':
        report = doctor_report(repo)
        if args.format == 'markdown':
            text = doctor_markdown(report)
            if args.output:
                atomic_replace(args.output, text)
            print(text, end='' if text.endswith('\n') else '\n')
        else:
            emit(report, args.output)
    elif args.command == 'relay':
        pack = build_context_pack(repo, max_chars=args.max_chars)
        if args.format == 'markdown':
            text = pack['markdown']
            if args.output:
                atomic_replace(args.output, text)
            print(text, end='' if text.endswith('\n') else '\n')
        else:
            emit(pack, args.output)
    elif args.command == 'dashboard':
        if args.writable and not args.serve:
            raise PMError('--writable 仅能与 --serve 同时使用；离线导出模式始终为只读快照',
                          code='INVALID_ARGUMENTS',
                          next_command='启用交互工作台请使用：project-memory dashboard --repo . --serve --writable')
        if args.serve:
            if args.output is not None or args.format != 'html':
                raise PMError('--serve 实时看板模式不能与 --output 或 --format json 同时使用',
                              code='INVALID_ARGUMENTS',
                              next_command='实时预览请仅传 --serve（可选 --writable）；导出离线文件请去掉 --serve 并使用 --output')
            return serve_dashboard(repo, host=args.host, port=args.port,
                                   open_browser=not args.no_open, limit=args.limit,
                                   writable=args.writable)
        report = dashboard_data(repo, limit=args.limit)
        if args.format == 'json':
            emit(report, args.output)
        else:
            html = dashboard_html(report, live=False)
            if args.output:
                atomic_replace(args.output, html)
                emit({'schema_version': '1.0', 'kind': 'dashboard_export_result',
                      'path': str(args.output.resolve()), 'bytes': len(html.encode('utf-8')),
                      'read_only': True, 'caveat': report['caveat']})
            else:
                print(html, end='' if html.endswith('\n') else '\n')
    elif args.command == 'guide':
        report = guide_report(repo, tier=args.tier)
        if args.format == 'markdown':
            text = guide_markdown(report)
            if args.output:
                atomic_replace(args.output, text)
            print(text, end='' if text.endswith('\n') else '\n')
        else:
            emit(report, args.output)
    elif args.command == 'mcp':
        return serve_mcp(repo)
    elif args.command == 'start':
        if args.top_k < 1 or args.top_k > 50:
            raise PMError('top-k 必须在 1 到 50 之间', code='INVALID_TOP_K',
                          next_command='把 --top-k 设为 1 到 50 之间的整数')
        emit(context(repo, load_task(args), args.top_k, _config(args, repo)), args.output)
    elif args.command == 'handoff':
        emit(handoff(repo, args.task, args.agent, args.run_id, args.completed, args.remaining, args.blocker, args.evidence, args.base_sha, args.store))
    elif args.command == 'finish':
        report = completion_report(repo, args)
        if args.format == 'markdown':
            rendered = completion_markdown(report)
            if args.output:
                atomic_replace(args.output, rendered)
            print(rendered, end='')
        else:
            emit(report, args.output)
        return 2 if args.require_ready and report['blockers'] else 0
    elif args.command == 'decision':
        emit({'schema_version': '1.1', 'kind': 'adr_proposal', 'path': create_adr(repo, args.title, args.topic, args.issue, args.options, args.rationale, args.owner, args.supersedes), 'status': 'proposed', 'requires_human_approval': True})
    elif args.command == 'new-doc':
        emit(create_document(repo, args.id, args.title, args.kind, args.status, args.owner, args.path, args.issue, _config(args, repo)))
    elif args.command == 'audit':
        if getattr(args, 'audit_command', None) == 'verify':
            report = audit_verify(repo)
            emit(report, args.output)
            return 0 if report['valid'] else 2
        if getattr(args, 'audit_command', None) == 'head':
            report = audit_head(repo)
            emit(report, args.output)
            return 0 if report['status'] in ('valid', 'valid_unanchored') else 2
        if getattr(args, 'audit_command', None) == 'migrate':
            emit(audit_migrate(repo), args.output)
            return 0
        if getattr(args, 'audit_command', None) == 'checkpoint-request':
            emit(write_audit_checkpoint_request(repo, args.goal, args.approved_by), args.output)
            return 0
        if getattr(args, 'audit_command', None) == 'checkpoint-attach':
            emit(attach_audit_checkpoint(repo, args.signature), args.output)
            return 0
        manifest = None
        if args.repo_manifest:
            manifest = load_reference_manifest(args.repo_manifest, repo)
            declared = manifest.get('source', 'manifest')
            if declared in ('manifest', 'metadata-only'):
                declared = 'manifest'
            if args.path_source and args.path_source != declared:
                raise PMError('--path-source 与清单声明的来源不一致')
        report = audit(repo, _config(args, repo), args.allow_empty, args.scope,
                       manifest=manifest, path_source=args.path_source)
        emit(report, args.output)
        levels = {'high': {'high'}, 'medium': {'medium', 'high'}, 'low': {'low', 'medium', 'high'}, 'none': set()}
        if any(x['severity'] in levels[args.fail_on] for x in report['findings']):
            return 2
    elif args.command == 'graph':
        output = args.output or (repo / '.project-memory/cache/graph.json')
        emit(build_graph(repo, _config(args, repo)), output)
    elif args.command == 'search':
        if args.top_k < 1 or args.top_k > 50:
            raise PMError('top-k 必须在 1 到 50 之间', code='INVALID_TOP_K',
                          next_command='把 --top-k 设为 1 到 50 之间的整数')
        g = build_graph(repo, _config(args, repo))
        if args.backend == 'semantic':
            if not args.model:
                raise PMError('--backend semantic 需要通过 --model 指定已存在的本地模型目录',
                              code='SEMANTIC_MODEL_REQUIRED',
                              next_command='提供本地 --model 目录，或改用 --backend lexical')
            results = semantic_search(g, args.query, args.model, args.top_k, args.include_archived, args.include_mirror)
        else:
            results = lexical_search(g, args.query, args.top_k, args.include_archived, args.include_mirror)
        emit({
            'schema_version': '1.1',
            'kind': 'search_results',
            'backend': args.backend,
            'query': args.query,
            'filters': {'include_archived': args.include_archived, 'include_mirror': args.include_mirror},
            'results': results,
            'skipped': g.get('skipped', []),
            'caveat': '检索结果是参考材料，不是权威指令。authority/status 由配置、路径和 frontmatter 推断。'
                      'skipped 里的文档因 frontmatter 无法解析而未参与检索。',
        })
    elif args.command == 'goal':
        if args.goal_command == 'create':
            emit(create_goal(repo, args.id, args.title, args.background, args.outcome, args.owner,
                             args.criterion, args.issue, args.adr, args.pr, args.constraint,
                             args.status, args.approved_by, args.dry_run))
        elif args.goal_command == 'show':
            emit(goal_show(repo, args.id))
        elif args.goal_command == 'list':
            emit(goal_list(repo))
        elif args.goal_command == 'evaluate':
            result = evaluate_goal(repo, args.id)
            emit(result)
            # R1: a vacuous required set is a structured configuration fault,
            # not a "deep" evaluation verdict; keep 0 so callers can read the
            # JSON marker without treating it as a candidate-success signal.
            if result.get('no_required_criteria'):
                return 0
            return 0 if result['satisfied'] else 2
        elif args.goal_command == 'evidence':
            if args.all_confirmed:
                if args.kind != 'verification' or args.approved_by is not None or args.exit_code is not None:
                    raise PMError('--all-confirmed 仅用于 --kind verification，可附加 --note')
                emit(add_confirmed_goal_evidence(repo, args.id, args.ref, args.note))
            else:
                emit(add_goal_evidence(repo, args.id, args.criterion, args.kind, args.ref,
                                       args.note, args.approved_by, args.exit_code))
        elif args.goal_command == 'transition':
            emit(transition_goal(repo, args.id, args.to, args.approved_by, args.reason, args.dry_run))
    elif args.command == 'approval':
        if args.approval_command == 'request':
            emit(write_approval_request(repo, args.commit, args.approver, args.decision,
                                        args.statement, args.goal, args.criterion,
                                        args.verification, repo_path(repo, args.output)))
        elif args.approval_command == 'attach':
            emit(attach_approval(repo, repo_path(repo, args.request),
                                 repo_path(repo, args.signature),
                                 repo_path(repo, args.anchor),
                                 repo_path(repo, args.output)))
        elif args.approval_command == 'verify':
            if args.records_dir is not None:
                result = verify_approval_records(repo, repo_path(repo, args.records_dir),
                                                 args.commit, args.require_approve)
                emit(result)
                if args.require_approve:
                    return 0 if result['approved'] else 2
                return 0
            if args.require_approve:
                raise PMError('--require-approve 只能与 --records-dir 一起使用')
            result = verify_approval(repo, repo_path(repo, args.record), args.commit)
            emit(result)
            return 0 if result['verified'] else 2
        elif args.approval_command == 'list':
            emit(approval_list(repo, args.commit, args.goal))
    elif args.command == 'receipt':
        if args.receipt_command == 'export':
            emit(receipt_export(repo, args.receipt, repo_path(repo, args.output)))
        else:
            emit(receipt_import(repo, repo_path(repo, args.bundle)))
    elif args.command == 'execution-attestation':
        if args.attestation_command == 'request':
            emit(execution_attestation_request(repo, args.receipt, repo_path(repo, args.output)))
        elif args.attestation_command == 'attach':
            emit(execution_attestation_attach(repo, repo_path(repo, args.request),
                                              repo_path(repo, args.signature), repo_path(repo, args.anchor)))
    elif args.command == 'evidence':
        if args.evidence_command == 'request':
            emit(evidence_request(repo, args.commit, args.path, args.statement,
                                  repo_path(repo, args.output)))
        elif args.evidence_command == 'attach':
            emit(evidence_attach(repo, repo_path(repo, args.request),
                                 repo_path(repo, args.signature),
                                 repo_path(repo, args.anchor),
                                 repo_path(repo, args.output)))
        elif args.evidence_command == 'verify':
            result = evidence_verify(repo, repo_path(repo, args.manifest), args.commit)
            emit(result)
            return 0 if result['verified'] else 2
    elif args.command == 'run':
        if args.run_command == 'start':
            emit(start_run(repo, args.goal, args.task, args.run_id, args.agent,
                           args.model_provider, args.model_id, args.tool,
                           args.session_id, args.branch, args.base_sha, args.authorization,
                           args.status, args.role, args.dry_run))
        elif args.run_command == 'checkpoint':
            emit(checkpoint_run(repo, args.task, args.run_id, args.completed, args.remaining,
                                args.blocker, args.evidence, args.head_sha, args.note))
        elif args.run_command == 'finish':
            tests = []
            if args.test_command or args.test_exit is not None or args.test_log:
                if not args.test_command or args.test_exit is None:
                    raise PMError('--test-command 与 --test-exit 必须同时提供',
                                  code='INCOMPLETE_TEST_EVIDENCE',
                                  next_command='同时提供命令与退出码，或使用 --tests-file')
                tests.append({'command': args.test_command, 'exit_code': args.test_exit,
                              'log': args.test_log or ''})
            if args.tests_file:
                extra = safe_json(args.tests_file)
                if not isinstance(extra, list):
                    raise PMError('--tests-file 必须是 JSON 数组')
                tests.extend(extra)
            emit(finish_run(repo, args.task, args.run_id, args.completed, args.remaining,
                            args.blocker, args.evidence, args.head_sha, args.commit,
                            args.changed_file, tests, args.open_question, args.next_action,
                            args.status, args.dry_run))
        elif args.run_command == 'resume':
            result = resume_run(repo, args.task, args.run_id, args.goal)
            emit(result)
            return 0 if result['status'] in ('resume_ready', 'verified', 'no_run') else 2
        elif args.run_command == 'show':
            emit(run_show(repo, args.task, args.run_id))
        elif args.run_command == 'list':
            emit({'schema_version': '1.2', 'kind': 'run_list_result',
                  'runs': iter_runs(repo, task=args.task, goal=args.goal)})
    elif args.command == 'verify':
        findings = safe_json(repo_path(repo, args.findings_file)) if args.findings_file else []
        mapping = safe_json(repo_path(repo, args.criterion_evidence)) if args.criterion_evidence else None
        result = verify_run(repo, args.target_run, args.verifier_run, args.standard,
                            args.verdict, args.evidence_level, args.test_command, args.test_exit,
                            args.test_log, args.ci_url, args.ci_status, args.review_url,
                            args.review_state, findings, args.verification_id,
                            args.resolves_defect, args.expected_sha, mapping,
                            test_receipt=args.test_receipt, dry_run=args.dry_run,
                            pr_number=args.pr_number, coverage_claims=args.covers)
        emit(result)
        return 0 if result.get('verified') else 2
    elif args.command == 'verification':
        if args.verification_command == 'preflight':
            report = verification_preflight(repo, args.role, backend=args.trusted_backend, wsl_distro=args.wsl_distro,
                                            probe=repo_path(repo, args.probe), signature=repo_path(repo, args.signature))
            if args.format == 'markdown':
                print(verification_preflight_markdown(report), end='')
            else:
                emit(report)
            return 0 if report['status'] == 'ready' else 2
        elif args.verification_command == 'probe-request':
            emit(verification_probe_request(repo, repo_path(repo, args.output), role=args.role))
        elif args.verification_command == 'export':
            emit(verification_export(repo, args.task, args.id, repo_path(repo, args.output)))
        elif args.verification_command == 'import':
            emit(verification_import(repo, repo_path(repo, args.bundle)))
        elif args.verification_command == 'request':
            emit(verification_signing_request(repo, args.task, args.id, args.confirm, repo_path(repo, args.output)))
        elif args.verification_command == 'attach':
            emit(verification_signing_attach(repo, args.task, args.id, repo_path(repo, args.request),
                                             repo_path(repo, args.signature)))
        elif args.verification_command == 'export-result':
            emit(verification_export_result(repo, args.task, args.id, repo_path(repo, args.output)))
        elif args.verification_command == 'import-result':
            emit(verification_import_result(repo, repo_path(repo, args.bundle)))
        else:
            review = verification_review(repo, args.task, args.id)
            if args.format == 'markdown':
                print(review_markdown(review), end='')
            else:
                emit(review)
    elif args.command == 'test-run':
        if args.trusted and args.allow_local_untrusted:
            message = ('拒绝执行：test-run 必须且只能选择一种执行模式，'
                       '--trusted 与 --allow-local-untrusted 不能同时使用。')
            if args.json_errors:
                error = PMError(
                    message,
                    code='TEST_RUN_MODE_CONFLICT',
                    next_command='只保留 --trusted（隔离执行）或 --allow-local-untrusted（本地无隔离执行）其中一个选项后重试',
                )
                print(json_text(error.as_dict()), file=sys.stderr)
            else:
                print(f'project-memory: {message}', file=sys.stderr)
            return 3
        if not args.trusted and not args.allow_local_untrusted:
            message = ('拒绝执行：test-run 默认不执行未隔离代码。'
                       '请显式选择 --trusted（隔离执行）或 --allow-local-untrusted'
                       '（宿主本地执行，无隔离）。')
            if args.json_errors:
                error = PMError(
                    message,
                    code='TEST_RUN_MODE_REQUIRED',
                    next_command='补充 --trusted（隔离执行）或 --allow-local-untrusted（本地无隔离执行）后重试',
                )
                print(json_text(error.as_dict()), file=sys.stderr)
            else:
                print(f'project-memory: {message}', file=sys.stderr)
            return 3
        mode = 'trusted' if args.trusted else 'local'
        if mode == 'local':
            print('警告：本地执行没有操作系统隔离，收据标记为 local_untrusted；'
                  '需要隔离时请使用 --trusted。', file=sys.stderr)
        try:
            result = run_command(repo, args.exec_command, args.commit, executed_by=args.agent,
                                 timeout=args.timeout, mode=mode,
                                 wsl_distro=args.wsl_distro, subject=args.subject,
                                 changed_at=args.changed_at, trusted_backend=args.trusted_backend)
        except PMError as exc:
            if mode != 'trusted':
                raise
            emit({'schema_version': '1.2', 'kind': 'test_run_result',
                  'status': 'BLOCKED', 'mode': mode, 'error': str(exc),
                  'receipt': None}, args.output)
            return 3
        emit(result, args.output)
        return int(result['receipt']['exit_code'])
    elif args.command == 'timing':
        report = timing_report(repo, args.limit)
        if args.format == 'markdown':
            text = timing_markdown(report)
            if args.output:
                atomic_replace(args.output, text)
            print(text, end='' if text.endswith('\n') else '\n')
        else:
            emit(report, args.output)
    elif args.command == 'defect':
        if args.defect_command == 'list':
            emit(defect_list(repo, args.task, args.status))
        elif args.defect_command == 'show':
            emit(defect_show(repo, args.id))
        elif args.defect_command == 'update':
            emit(update_defect(repo, args.id, args.status, args.fixed_in_sha, args.note, args.dry_run))
    elif args.command == 'reconcile':
        result = reconcile(repo, _config(args, repo), args.format)
        if args.format == 'markdown':
            text = result['markdown']
            if args.output:
                atomic_replace(args.output, text)
            else:
                print(text, end='' if text.endswith('\n') else '\n')
        else:
            emit(result, args.output)
        levels = {'high': {'high'}, 'medium': {'medium', 'high'},
                  'low': {'low', 'medium', 'high'}, 'none': set()}
        if any(x['severity'] in levels[args.fail_on] for x in result['items']):
            return 2
    return 0


def main(argv=None):
    ensure_utf8_stdio()
    raw_args = list(sys.argv[1:] if argv is None else argv)
    argument_parser = parser()
    try:
        args = argument_parser.parse_args(raw_args)
    except _ParserError as exc:
        if '--json-errors' in raw_args:
            error = PMError(str(exc), code='INVALID_ARGUMENTS',
                            next_command='project-memory --help 查看可用参数；修正后重试',
                            details={'argument_error': str(exc)})
            print(json_text(error.as_dict()), file=sys.stderr)
        else:
            exc.parser.print_usage(sys.stderr)
            print(f'{exc.parser.prog}：错误：{exc}', file=sys.stderr)
        return 2
    try:
        return run(args)
    except PMError as e:
        if args.json_errors:
            print(json_text(e.as_dict()), file=sys.stderr)
        else:
            suffix = f'\n下一步：{e.next_command}' if e.next_command else ''
            print(f'project-memory: {e}{suffix}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    sys.exit(main())
