# 工作流与 CLI 操作

CLI 运行在 Python 3.11 及以上，不需要运行时依赖。下文统一用原生启动器 `project-memory CMD`。安装 wheel 后直接可用；只克隆了分发目录时，把它的 `bin/` 加入 `PATH`，并设置 `PROJECT_MEMORY_PYTHON` 为可用的 Python 路径。初始化复制的 `.project-memory/tooling/` 是离线恢复副本，日常不要用裸 `python -m` 或 `PYTHONPATH` 加载它。

## 可选能力配置

默认使用 baseline/1，不自动特化。只有当前 agent、工具或用户显式选择时才可使用 tool-assisted/1；不得根据模型名、自报能力或历史会话猜测能力。选择依据限于工具 manifest、只读探测或用户明确确认。探测失败、工具失败、证据截断或写冲突时，一律回退到 baseline/1，并按 audit 要求说明。只读并行和 compact 输出不得丢失证据，失败时关闭对应能力。

唯一 JSON 契约如下；profile 只做向后兼容的加法演进：

```json
{
  "default": "baseline/1",
  "profiles": {
    "baseline/1": {
      "mode": "serial",
      "response": "full",
      "fallback": null
    },
    "tool-assisted/1": {
      "selector": ["current_agent", "runtime_adapter", "user"],
      "basis": ["tool_manifest", "read_only_probe", "user_confirmation"],
      "enabled": ["parallel_read_only", "compact_json", "mcp_read_only"],
      "fallback": "baseline/1"
    }
  },
  "forbidden_basis": ["model_name", "self_reported_ability", "prior_session"],
  "invariants": [
    "evidence_levels_unchanged",
    "criterion_coverage_unchanged",
    "independent_verification_unchanged",
    "human_approval_unchanged",
    "persisted_schema_unchanged"
  ],
  "audit": "启用或降级时在会话输出说明，并在首个 run checkpoint --note 记录同一行"
}
```

能力特化不改变证据级别、criterion 覆盖、独立验证、人工审批和持久化 schema；不自动安装工具，不联网，不新增运行配置，也不改变 `.project-memory` schema。compact 发生截断时必须标明有损，不能把截断结果当完整证据。

## 默认没有破坏性操作

所有命令要么只读并输出报告，要么创建新文件。`graph --output` 和报告类命令的 `--output` 会覆盖指定的本地报告位置；这些报告是生成产物，不是事实来源。

没有命令会合并、提交、推送、更新 GitHub Issue、批准 ADR、自动把 Goal 标为 achieved 或修改 Ruleset。`run finish`、`verify` 和 `reconcile` 只写 `.project-memory/` 下的本地记录。

## 初始化与工具同步

```bash
project-memory init --repo /path/to/repo --install both
```

已有多种文档根的工作区，用 overlay，不要新建 `docs/`：

```bash
project-memory init --repo /path/to/workspace --install none --profile overlay \
  --docs-root doc/new_doc \
  --entry-doc doc/new_doc/CURRENT_STATE.md \
  --mirror-root pro2-mixed-training/docs/project-docs \
  --legacy-root doc/_legacy_2026-10-23
```

检查 `.project-memory/config.json`、模板、复制进去的 Skill 和 CLI。

`full` 还会写 GitHub 模板、INDEX、CURRENT_STATE、架构占位和 `.github/workflows/project-memory-check.yml`，并把 `entry_doc` 指向生成的 CURRENT_STATE。这个模板不带 `last_verified_at`，填写的人核对之后自己补。

overlay 可用 `--entry-doc` 在首次接入时配置规范根内的 Markdown 入口。已有文件保留原样，缺失时生成 `draft`。核对内容的人在审查通过后设置 `current` 和 `last_verified_at`。省略此参数时入口留空，待团队选定后配置。重复执行 `init` 时，`--entry-doc` 若与配置相同，可以补回缺失的草稿。

`init` 不覆盖已有文件，也不配置 GitHub Ruleset。检查 `.github/CODEOWNERS.example`，真正的 CODEOWNERS 通过 PR 单独配置。

分发目录里的 CLI 和 Skill 更新后，先看差异再同步：

```bash
project-memory sync-tooling --repo .
project-memory sync-tooling --repo . --write
```

第一行只报告 `added`、`changed`、`extra` 和 `unchanged`。`--write` 只更新已跟踪的工具文件，不删除 `extra`，也不覆盖已安装到 `.agents` 或 `.claude` 的 Skill 副本。Skill 和 CLI 变更需要人工审查。若当前 CLI 来自目标仓库的 `.project-memory/tooling`，同步会以 `TOOLING_SOURCE_EQUALS_TARGET` 拒绝自我对比；请改从新的分发目录或已安装的新 CLI 执行。

## 状态、自检与 Agent 接口

```bash
project-memory status --repo . --format markdown
project-memory doctor --repo . --format json
project-memory dashboard --repo . --serve --host 127.0.0.1 --port 8765
project-memory dashboard --repo . --serve --writable --host 127.0.0.1 --port 8765
project-memory guide --repo . --tier starter
project-memory --response-profile compact status --repo . --format json
project-memory --json-errors status --repo /missing
project-memory mcp --repo .
```

`status` 从 canonical 记录派生一屏阻塞与下一步；blocked Goal 同时进入 `blocked_goals`、Markdown「阻塞与风险」和可执行的 `goal show` 恢复动作。`doctor` 检查 Git、配置、工具副本、pytest、入口、current 审计、Skill 副本一致性（`.agents` / `.claude` 只读检测、不覆盖定制）、平台隔离后端（WSL2 / Bubblewrap / macOS）与三角色信任锚状态，并在无根目录 `AGENTS.md` / `CLAUDE.md` 时引导参考 `.project-memory/templates/AGENTS.snippet.md` 及可直接复制的只读 MCP 客户端配置。两者都不写记录。`status` 的退出码 0 只表示报告生成成功，不表示无阻塞；门禁仍使用 `audit --fail-on high` 等明确命令。`doctor` 同理，失败项要看 JSON 的 `status` 与 `checks`。恢复命令会按已安装启动器、仓库内离线副本或分发目录入口生成；没有启动器时使用当前解释器的绝对路径与 `-I -P` 隔离加载，不依赖裸 `python` 或 `PYTHONPATH`。工具修复明确区分预览与 `--write`；从 vendored CLI 自我同步会改为提示切换新分发目录，而不是给出一条必然失败的命令。

根选项 `--response-profile compact` 只影响 JSON，截断时增加 `_compact`；`--json-errors` 把 `PMError`、参数错误和 `test-run` 模式拒绝（`TEST_RUN_MODE_REQUIRED` / `TEST_RUN_MODE_CONFLICT`，退出码仍为 3）的 `code`、`message`、`next_command`、`details` 写到 stderr，stdout 不混入错误。参数错误使用 `INVALID_ARGUMENTS`，退出码仍为 2；不加该选项时保留中文用法提示。非法状态 `limit` 使用 `INVALID_LIMIT`，临时缓存目录登记为 Goal 测试证据使用 `EPHEMERAL_EVIDENCE_PATH`，恢复命令会给出允许的范围或持久化路径示例。

`mcp` 是 stdio JSON-RPC 服务，只开放三个只读工具：状态、词法检索、验证耗时。它不监听端口，不提供写入、执行、审批或合并能力。工具错误返回 JSON 文本，保留 `PMError` 的 `code`、`message`、`next_command`、`details`；未预期异常统一为 `INTERNAL_ERROR`，不暴露原始异常。`limit` 对目标列表生效且不会被 compact 默认值二次压小；检索 `limit` 只限制结果条数，不截掉条内证据。词法结果带 `matched_terms`，分散命中时附 `excerpts`。耗时 `limit` 只限制 `records`，`by_command`、`invalid` 与汇总仍覆盖全部有效收据。状态 `limit` 可能让阻塞目标占满详情列表；Markdown 会明确提示活跃目标被挤出，而不是误报没有进展。

## Goal

创建目标。至少一个必达成功标准；默认 `proposed`：

```bash
project-memory goal create --repo . \
  --id G-AUTH --title '修复认证绕过' \
  --background '审查发现缺少令牌时仍可通过' \
  --outcome '未授权请求被拒绝，且凭据不落代码' \
  --owner backend-team \
  --criterion '所有无令牌请求返回 401' \
  --criterion '仓库中不存在硬编码令牌' \
  --issue 325 --adr ADR-0001 --dry-run
```

`--dry-run` 只返回将要写入的记录，不落盘；`goal create`、`goal transition` 和 `defect update` 都支持。`--status approved` 或 `--status active` 必须同时提供 `--approved-by`；HTTP/CLI 参数不是人工批准，批准人必须真实存在。`--approved-by` 必须是邮箱格式（如 `owner@example.com`），只作追溯标识，不是认证：它记录谁声明了批准，不校验邮箱归属。

查看、列出和评估：

```bash
project-memory goal show --repo . --id G-AUTH
project-memory goal list --repo .
project-memory goal evaluate --repo . --id G-AUTH
```

`evaluate` 只看证据，不看 Issue 是否关闭。未满足时退出码为 2，满足时为 0。例外：必达标准集合为空（例如所有判据被改成可选或删除）时退出 0，但 `satisfied=false`、`evaluation_status=insufficient_evidence`、`status_problems` 含 `no_required_criteria`；自动化要读 `satisfied`/`effective_status`/`status_trusted`/`status_problems`，不要只看退出码。评估结论有 caveat：它检查证据是否存在并绑定当前提交，不判断证据在语义上是否支持标准。

添加证据：

```bash
project-memory goal evidence --repo . --id G-AUTH \
  --criterion C1 --kind verification --ref VER-f17891e6cdd3

project-memory goal evidence --repo . --id G-AUTH \
  --criterion C2 --kind test --ref artifacts/tests-auth.log --exit-code 0

project-memory goal evidence --repo . --id G-AUTH \
  --criterion C2 --kind manual \
  --ref 'https://github.com/example/repo/pull/12#pullrequestreview-1' \
  --approved-by 'owner@example.com'
```

证据类型：

- `verification`：必须是已通过、未过期、且 `target_head_sha` 与被验证执行当前 head 一致的验证记录。
- `commit`：完整 40 位 SHA，且在当前 HEAD 历史中。
- `test`：仓库内持久化本地日志存在，`exit_code` 为 0（拒绝 `.pytest_cache/`、`.project-memory/cache/` 等临时缓存目录）。它仍属于自报证据，除非另有独立验证。
- `manual`：必须有 `approved_by`。

受控状态转换：

```bash
project-memory goal transition --repo . --id G-AUTH \
  --to approved --approved-by 'owner@example.com' --reason 'Grooming 通过'
project-memory goal transition --repo . --id G-AUTH --to active
project-memory goal transition --repo . --id G-AUTH --to evaluating
project-memory goal transition --repo . --id G-AUTH \
  --to achieved --approved-by 'owner@example.com' --reason 'C1-C3 均有独立验证'
```

`blocked` 和 `cancelled` 必须提供 `--reason`。`achieved` 会先评估标准，未满足时拒绝。`evaluate` 给出 `achieved` 建议不等于批准，转换仍需要授权人。

已批准目标和成功标准只能由授权人通过可审查的变更修改。CLI 没有编辑标准的命令；不要直接改 JSON 绕过审批。

## Agent 执行记录

开始一次执行：

```bash
project-memory run start --repo . \
  --goal G-AUTH --task 325 --run-id run-dev-1 \
  --agent qoder --model-provider qoder-cn --model-id dfmodel \
  --tool qoder-desktop --session-id <session-id> \
  --role executor --branch fix/auth \
  --base-sha <40位SHA> \
  --authorization 'Issue #325 范围内修改认证代码，不合并、不部署'
```

`--model-id` 填实际使用的模型标识，不要填猜测值；记录只保存 provider 和 id，不保存任何模型密钥。`--role executor` 是默认值；独立验证者用 `--role verifier`。`--status` 可选 `queued`、`running`、`paused`，默认 `running`。`--dry-run` 只返回记录，并如实报告已有记录是否会被新建。

同一任务有多个活跃执行时，命令会警告，但不会强行阻止，因为 CLI 没有分布式锁。GitHub 上的任务认领只是约定。

写检查点：

```bash
project-memory run checkpoint --repo . \
  --task 325 --run-id run-dev-1 \
  --completed '定位绕过路径' --remaining '补测试并运行' \
  --evidence 'src/auth.py' --head-sha <40位SHA>
```

检查点是不可变的编号文件。与上一个检查点完全相同会幂等返回原记录；执行已结束时拒绝写入。

结束执行：

```bash
project-memory run finish --repo . \
  --task 325 --run-id run-dev-1 \
  --completed '拒绝无令牌请求' --remaining '检查硬编码凭据' \
  --commit <40位SHA> --changed-file src/auth.py \
  --test-command 'python -m unittest tests.test_auth' --test-exit 0 \
  --test-log artifacts/tests-auth.log \
  --open-question '生产令牌轮换流程未确认' \
  --next-action '独立审查凭据处理'
```

`run finish` 生成 schema 1.2 的 handoff 和恢复元数据，把执行置为 `submitted`、`failed` 或 `cancelled`。它不验证工作，也不关闭 Issue。`--tests-file` 可以一次传入多个 `{command, exit_code, log}`。如果同一 run 已有 1.1 handoff，`run finish` 拒绝原地升级，要求使用新的 run ID。

恢复：

```bash
project-memory run resume --repo . --task 325
project-memory run resume --repo . --task 325 --run-id run-dev-1
project-memory run resume --repo . --task 325 --goal G-AUTH
```

返回状态：

| 状态 | 含义 | 退出码 |
|---|---|---|
| `resume_ready` | 交接和基准检查可继续 | 0 |
| `verified` | 已有通过的验证记录 | 0 |
| `no_run` | 没有执行记录 | 0 |
| `needs_handoff` | 缺 handoff，只能从代码和提交恢复 | 2 |
| `needs_human` | 多个活跃执行或需要人工裁决 | 2 |
| `stale_base` | 基准提交不在当前 HEAD 历史中 | 2 |

`resume_ready` 表示可读到工作进度。继续前核对 `checks`、提交、测试和未关闭的缺陷。默认优先选择活跃的 executor。进度依次读取当前 run 的 handoff、当前 run 的最新检查点、同一 Goal 和任务下已结束 executor 的 handoff。`progress_head_sha` 是所选进度记录的提交，`head_sha` 来自 run。上一份交接同时保留在 `inherited_handoff`。1.1 旧 handoff 缺失的字段会附带提示。已验证的执行遇到 HEAD 变化时返回 `needs_human`。

换模型或换会话时创建新的 run ID，新 run 的 `base-sha` 指向前一个 head。不要覆盖旧 run。

查看和列出：

```bash
project-memory run show --repo . --task 325 --run-id run-dev-1
project-memory run list --repo . --goal G-AUTH
```

## 独立验证

被验证执行必须已 `run finish`。验证者必须是另一个 run，且必须使用 `--role verifier`。验证者还必须在 agent、model 或 session 上与被验证执行不同；三项都相同会拒绝。只有记录层面的独立性，不代表结论正确。

先跑快照执行，拿到收据：

```bash
project-memory test-run --repo . --agent qoder \
  --command 'python -m unittest tests.test_auth' --trusted
# 输出 .project-memory/receipts/EXE-<id>.json
```

```bash
project-memory verify --repo . \
  --target-run run-dev-1 --verifier-run run-verify-1 \
  --standard '认证绕过与凭据处理审查' \
  --verdict pass --evidence-level locally_observed \
  --test-receipt EXE-ID \
  --covers C1 '无令牌请求的断言检查了 HTTP 401' \
  --expected-sha TARGET_SHA --dry-run
```

用实际收据 ID 和完整提交 SHA 替换示例值。每条 `--covers ID '说明'` 对应一项必达标准。验证器读取 Goal、执行和收据，填入命令、日志和退出码等绑定字段，并保留覆盖说明待人工复核。移除 `--dry-run` 可保存待审记录。一个收据用于多项标准时逐项传入。不同收据、外部证据或已有结构化映射使用 `--criterion-evidence`。

维护者可以从 `status` 找到当次验证，再用 `project-memory verification review --repo . --task TASK --id VER` 查看记录摘要、提交、覆盖说明和待补的执行来源。加 `--format json` 可读取结构化阻塞项。报告生成成功时退出 0，签名验收由受保护流程判定。

用 `test-run --trusted` 生成隔离收据。Windows 和 WSL2 默认使用 WSL 后端，Linux 主机默认使用系统 Bubblewrap。Linux 要求执行器允许无特权 user namespace。需要指定时使用 `--trusted-backend linux` 或 `--trusted-backend wsl`。预检失败时记录 `BLOCKED` 和原因。

试点前在执行者工作区运行 `verification preflight --role executor`，使用与实际验证相同的隔离后端。复核者用 `verification preflight --role reviewer` 检查受保护公钥，使用 `verification probe-request --output PROBE` 生成探测文件。授权签名方签署原始字节后，用 `verification preflight --role reviewer --probe PROBE --signature SIG` 核验往返。`ready` 退出 0，其余预检状态退出 2。探测结论只用于本次环境的准备检查。

团队启用受保护的 `PROJECT_MEMORY_EXECUTION_ANCHOR` 或受保护 CI 中的 `PROJECT_MEMORY_EXECUTION_ANCHOR_JSON` 后，独立执行签名按 `--role execution-signer` 完成探测，覆盖签名仍用 `--role reviewer`。接收验证包、回传包和评估 Goal 的环境要配置对应公钥。执行变量已设置但验签配置不可用时，先处理执行公钥。独立模式下的人类执行例外由独立审批锚核验。

换工作区时，执行方用 `verification export --task TASK --id VER --output DIRECTORY` 打包待复核草稿、Goal 定义、两份执行记录及所引用的收据。接手者在同一 Git 仓库的对应提交运行 `verification import --bundle DIRECTORY`，再用原任务和验证 ID 继续复核。导入会核对摘要、拒绝覆盖冲突，并以 `proposed` 登记缺失的 Goal。只移交收据时使用 `receipt export --receipt RECEIPT_ID --output DIRECTORY` 与 `receipt import --bundle DIRECTORY`。接收方的受保护信任锚负责核验分离签名。

证据级别：

| 级别 | 通过条件 | 能否 pass |
|---|---|---|
| `agent_claimed` | 只有声明 | 不能 |
| `locally_observed` | `test-run` 执行收据（命令、整数退出码、日志哈希和快照摘要可重算）；手写日志不算 | 可以，退出码必须为 0 |
| `externally_verified` | `--pr` 从 GitHub API 读取该提交的 check runs，全绿且 head 匹配；只给 `--ci-status passed` 未抓取时记为 `declared_unfetched` | 可以，但仅限抓取到该提交全绿且 head 匹配；即使通过仍最多 `MANUAL_REVIEW_REQUIRED` |
| `human_approved` | review URL 和 `--review-state approved`；CLI 不认证审批人，也不能通过 `--evidence-level` 声明 | 不能，CLI 拒绝该 evidence level |

CLI 的 `verify --evidence-level` 接受 `agent_claimed` 与 `locally_observed`；`externally_verified` 必须同时给 `--pr` 且 `verdict=pass`，由 CLI 实际抓取；`human_approved` 仍不能通过 CLI 提交。

CLI 不再完全离线：`verify --pr` 会通过 GitHub REST 读取 CI，失败、pending、空或截断、head 不匹配或缺配置都降级为 `agent_claimed`；review 仍不被抓取或认证，`human_approved` 仍是调用方声明。验证拒绝的情况：自己验证自己、验证者不是 `role=verifier`、agent/model/session 三项都相同、目标执行还没结束、当前 HEAD 已变化、`--expected-sha` 与目标 head 不一致、有 high 级发现时要求 pass。验证记录绑定 `target_head_sha`；事后改代码不会自动让旧验证继续有效。验证记录只能用于同一 Goal 的证据，不能跨 Goal 复用。

`verify` 写出的通过记录停在 `MANUAL_REVIEW_REQUIRED`。执行来源已认证后，由授权复核者先核对 `verification review`，随后用 `verification request --task TASK --id VER --confirm C1 --output REQUEST` 导出待签文件。每个必达标准各确认一次。授权复核者在仓库外签署原始请求文件，通过 `verification attach --task TASK --id VER --request REQUEST --signature SIGNATURE` 导入。导入使用受保护的验证信任锚，提交、收据、执行或判据变化时需重新核对。

异地复核完成后，复核者用 `verification export-result --task TASK --id VER --output RESULT.json` 回传签名。维护者在保留原草稿和收据的对应提交运行 `verification import-result --bundle RESULT.json`，由本地信任锚验签。随后用 `goal evidence --id GOAL --all-confirmed --kind verification --ref VER` 一次登记签名确认的判据。批量登记在任一判据无法核验时保留原 Goal。Goal 状态转换仍由授权人处理。

发现写入 JSON 文件：

```json
[
  {"severity": "high", "file": "src/auth.py", "line": 12,
   "summary": "凭据硬编码在源码中", "repro": "读取 src/auth.py 第 12 行"}
]
```

```bash
project-memory verify --repo . \
  --target-run run-dev-1 --verifier-run run-verify-1 \
  --standard '凭据处理审查' --verdict fail --evidence-level locally_observed \
  --test-receipt .project-memory/receipts/EXE-<id>.json --findings-file findings.json
```

本地 pass 记录最多是 `MANUAL_REVIEW_REQUIRED`、`verified=false`，不会把目标执行置为 `verified`，也不能满足 Goal；fail 置为 `failed` 并创建缺陷。只有仓库外受保护信任锚对记录做分离签名并验证通过，才可能成为 `VERIFIED`。验证命令在未通过时退出码为 2。

## 签名审批

人工批准不靠 Agent 填邮箱或 `--approved-by`，而是一条由仓库外审批私钥签名的独立记录；它证明谁在何时批准了哪个提交：

```bash
project-memory approval request --repo . --commit <head SHA> \
  --approver lead@example.com --output C:/Temp/approval-request.json
# 由持有审批私钥的人在仓库外签名
openssl dgst -sha256 -sign <审批私钥> -out C:/Temp/approval.sig C:/Temp/approval-request.json
project-memory approval attach --repo . \
  --request C:/Temp/approval-request.json --signature C:/Temp/approval.sig \
  --anchor /path/outside/repo/approval-anchor.json
export PROJECT_MEMORY_APPROVAL_ANCHOR=/path/outside/repo/approval-anchor.json
project-memory approval verify --repo . \
  --record .project-memory/approvals/<approval-id>.json --commit <head SHA>
```

- `request` 只写出未签名载荷，并打印 `payload_sha256` 与可复制的 openssl 签名命令；CLI 不签名、不持有私钥。
- `attach` 只做格式、仓库身份和“给定公钥能验通”的本地检查，不构成信任决定；默认写入 `.project-memory/approvals/<approval_id>.json`，同名同内容幂等，不同则拒绝覆盖。
- 信任决定在 `verify`、`goal evaluate` 和门禁读取时由 `PROJECT_MEMORY_APPROVAL_ANCHOR` 重新做出。审批人身份取锚的 `issuer`，与记录里的 `approver` 不一致即不信任。
- `scope=commit` 只批准提交，供 CI 合并门禁使用，不参与 Goal 判据；`scope=criterion` 还要绑定该 Goal 标准的一条已验证记录（摘要、`evidence_id`、提交）。
- 评估时审批绑定的提交必须等于当前 HEAD；验证记录被重写、摘要变化或提交前进，原审批失效。未配置审批锚时审批仍可登记，但只是 `UNVERIFIED_APPROVAL`，不 satisfy。

批准之后用普通 Goal 证据挂载：

```bash
project-memory goal evidence --repo . --id G-AUTH --criterion C1 \
  --kind approval --ref .project-memory/approvals/<approval-id>.json
```

审批不改变 `verified=false`，也不替代独立验证或人类审查权限。

## 缺陷

```bash
project-memory defect list --repo . --task 325
project-memory defect show --repo . --id DEF-1b77a3e93a52
project-memory defect update --repo . --id DEF-1b77a3e93a52 \
  --status fixed --fixed-in-sha <40位SHA> --note '改为环境变量并常量时间比较'
project-memory defect update --repo . --id DEF-1b77a3e93a52 \
  --status wontfix --note '该路径已删除'
```

`fixed` 必须绑定存在且完整的提交 SHA。`verified` 不能手工设置，`defect update --status verified` 会被拒绝；只能由 pass 验证的 `--resolves-defect` 产生。缺陷必须已经 `fixed` 或 `verified`，且属于同一任务：

```bash
project-memory verify --repo . \
  --target-run run-fix-1 --verifier-run run-verify-2 \
  --standard '重新验证凭据处理' --verdict pass --evidence-level locally_observed \
  --test-receipt .project-memory/receipts/EXE-<id>.json \
  --criterion-evidence criterion-evidence.json \
  --resolves-defect DEF-1b77a3e93a52
```

## 知识对账

```bash
project-memory reconcile --repo .
project-memory reconcile --repo . --format markdown
project-memory reconcile --repo . --fail-on high
```

对账检查：已达成的 Goal 是否仍有未满足标准、有 Goal 但没有执行、高等级缺陷、pass 没有验证记录、孤立执行、未验证提交、验证记录缺失、handoff 缺失、基准不是祖先、多个活跃 executor、旧提交验证、Agent 自报 pass、缺陷标为 verified 但没有有效验证记录、修复提交不在历史中、文档审计发现、accepted ADR 未关联。verifier run 不参与未验证提交和多个活跃执行的判断。

`--fail-on high|medium|low|none` 控制退出码，默认 `none`。对账只报告，不自动改文档、不合并、不关闭任务。报告可以重建，不是第二份权威存储。

## 接手项目

先读 `entry_doc`，再用 `audit --scope current` 确认当前有效文档集合：

```bash
project-memory audit --repo . --scope current --fail-on high
project-memory search --repo . '要核对的具体说法'
```

不要从 `legacy_roots`、档案、证据快照或计划里推导当前状态。`entry_doc` 必须声明 `status: "current"`；缺少 `last_verified_at` 报 low，超过 `max_verified_age_days` 报 medium。入口缺失或不是 current 报 high。五个接手问题和阅读顺序见 `onboarding.md`。

人接手只读仓库里提交的 Markdown，不应该依赖运行这个 CLI。

## 开始任务

```bash
# 实时 Issue
project-memory start --repo . --issue 325 --slug ORG/REPO --output context.json

# 离线快照
project-memory start --repo . --issue-file issue.json --output context.json

# 没有 GitHub 的本地任务
project-memory start --repo . --task-file task.json --output context.json
```

返回 `task_id`、来源（`github_api`、`local_task_file` 或 `provided_snapshot_unverified`）、可为空的 `base_sha`、`vcs`、证据指针、抽取出的引用和词法匹配到的文档候选。

检索只是启发式，相关决策和文档仍要核对。显式提供的快照没有经过独立确认。

## 通用交接

```bash
project-memory handoff --repo . --task 325 --agent codex \
  --run-id codex-325-attempt-01 --completed '实现认证中间件' \
  --remaining '检查管理员绕过路径' --evidence 'PR #342'
```

把记录写到被审计仓库之外：

```bash
project-memory handoff --repo /audited/repo --task local-task-id \
  --agent codex --run-id run-01 --completed '读完文档' --remaining '核对结论' \
  --store /tmp/handoffs
```

run ID 不可复用。相同内容重试是幂等的；状态发生变化就换新的 run ID。记录状态始终是未验证，直到有人核对。

`run finish` 会自动写带模型、head SHA、提交、测试和下一步的 1.2 handoff。单独的 `handoff` 用于没有 Agent Run 的通用交接，schema 为 1.1。

## 完成检查

已导入签名复核结果并登记 Goal 证据时，可以直接使用验证 ID。

```bash
project-memory finish --repo . --task TASK --verification VER --scope local \
  --docs-impact not-applicable --docs-justification '本次在已确认提交上验收现有规范文档' \
  --format markdown --require-ready
```

本地报告核对当前提交及其执行收据、覆盖签名、各必达标准引用、文档影响和高严重度知识审计。通过时给出 `ready_for_local_review`。PR 报告用 `--scope pull-request` 或默认范围，再提供 `--pr NUMBER --slug OWNER/REPO --approval-record PATH`，额外核对同仓库同提交的合并记录、实时 CI 检查及签名的提交审批。默认输出 JSON，`--require-ready` 在存在待处理项时退出 2。

旧任务仍可生成证据清单。

```bash
project-memory finish --repo . --issue-file issue.json \
  --pr-file pr.json \
  --test-command 'python -m unittest' --test-exit 0 --test-log tests.log \
  --ci-url 'https://ci.example/run/1' --ci-status passed \
  --docs-impact updated \
  --review-url 'https://github.com/ORG/REPO/pull/342#pullrequestreview-1' \
  --review-state approved
```

支持 `--docs-impact not-applicable --docs-justification '...至少 12 个字符...'`。

旧版清单根据已提供的材料生成。Issue 的关闭仍由授权人决定。有实时访问时优先用 `--issue 325 --pr 342 --slug ORG/REPO`。

只有同时有测试命令、整数退出码 0 和存在的本地日志，测试门禁才 pass。单独的 `--test-evidence` 文本只是 `agent_claimed`。PR 合并门禁只有在实时 GitHub API 确认时才 pass，离线快照报 unknown。文档影响使用实时 API 文件列表，快照报 unknown。审查只有 review URL 加 `approved` 才 pass，单独的 `--reviewed-by` 报 unknown。`ci_evidence` 缺失或失败会阻断 ready。即使建议是 ready，也仍然从属于 GitHub 审查和分支保护。

## 决策

```bash
project-memory decision --repo . --title 'Redis 缓存策略' \
  --topic caching --issue 325 --owner backend-team \
  --options '本地缓存; Redis; 不用缓存' --rationale '多节点需要共享失效'
```

在 `docs/decisions/ADR-NNNN-*.md` 创建 `status=proposed` 的 ADR。改成 `accepted` 和填写 `approved_by` 需要经过人工批准的变更。不要改写已经接受的旧 ADR。

## 写文档

```bash
project-memory new-doc --repo . \
  --id DOC-CACHE-001 --title '缓存口径' \
  --kind canonical --status draft \
  --owner backend-team --path docs/topics/cache.md --issue 325

project-memory new-doc --repo . \
  --id EVID-CACHE-2026-10 --title '缓存基准原始记录' \
  --kind evidence --status evidence \
  --owner backend-team --path docs/evidence/cache-2026-10.md
```

命令写入固定 frontmatter 和章节骨架，使用 no-clobber 语义。canonical 只能从 `draft` 或 `in_flight` 开始，evidence 只能用 `evidence`。它会拒绝 `current`、重复 ID、已存在路径、ADR 目录、mirror/legacy 根，以及配置文档根之外的路径。它不填结论，不验证证据，也不提升状态。

写之前先读 `document-authoring.md` 里的写入门禁、目标与状态对照表和审查清单。

## 审计、图谱与检索

```bash
project-memory audit --repo . --scope current --fail-on high
project-memory audit --repo .
project-memory graph --repo .
project-memory search --repo . '角色权限兼容'
project-memory search --repo . --backend semantic \
  --model /models/local-sentence-transformer 'role authorization'
```

`semantic` 模式需要可选依赖 `sentence-transformers` 和预先准备好的模型目录，不会自动下载模型。词法模式使用中文字符双字加拉丁词 TF-IDF，不要把词法模式说成语义嵌入。

`audit --scope current --fail-on high` 在 current canonical 文档和全部 ADR 中出现 high 时返回非零。范围内的 canonical 文档为零本身也是 high，除非显式传 `--allow-empty`。配置了 `entry_doc` 时，两种范围都要求它存在、属于 canonical、声明 `status: "current"`；年龄与 `max_verified_age_days`（默认 90）比较。

默认全量审计还会扫 mirror、legacy 和 evidence，用于复核，不作为 CI 门禁。

`search` 默认排除 legacy、mirror 和已归档状态；`evidence` 文档仍可能出现。要查看历史或镜像副本，加 `--include-archived` 或 `--include-mirror`，并看返回的 `authority` 和 `status`。

## 团队日常流程

1. 创建 Issue，写清负责人、验收标准和相关 ADR；必要时创建 Goal 和可核验的成功标准。
2. 用 `start` 取当前 SHA 和可追溯的上下文。
3. Agent 在独立分支或工作树上开发，`run start` 登记模型、会话和授权范围，PR 关联 Issue。
4. 换工具或换人之前写 `run checkpoint` 或 `run finish`。
5. 另一个会话或人用 `run resume` 接手；用 `verify` 独立检查提交和证据，发现转成缺陷。
6. 走 PR 的 CI 和人工审查。重要 ADR 变更单独提一个受审查的 PR。
7. 用 `finish` 检查证据，不自动关闭；用 `goal evaluate` 检查标准，不自动标为 achieved。
8. 合并后和每周复核时用 `reconcile` 和 `audit` 检查知识漂移。
9. 任何发现都转成 Issue，不要未经审查直接重写 canonical 文档。
