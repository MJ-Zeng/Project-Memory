# Project Memory：让多个 Agent 共用一套仓库记忆

这是一个本地优先的 Agent Skill 和 Python CLI，用来解决多人、多模型、多会话在同一个 Git 仓库里协作时的“失忆”与文档漂移问题。它把当前现状、进度交接、设计决策、目标、执行记录、独立验证与审计结果写成仓库里的轻量文件，跟着代码一起提交和评审。

**零第三方运行时依赖、零 API Key、无需数据库或云端服务**。它不替人审批、合并、关闭 Issue，也不裁决自然语言结论的对错；目标达成、ADR 接受与生产变更仍由人和 GitHub 规则决定。

> 项目只处理真实缺陷、安全与兼容性问题。当前发布版本、annotated tag、GitHub Release、公开制品与构建来源证明的逐条事实，以及预期行为与已知限制，只维护在唯一一篇现状文档 [`docs/CURRENT_STATE.md`](docs/CURRENT_STATE.md) 里，本文不复述第二份版本号。

## 快速开始

只需 **Git** 和 **Python 3.11+**，3 分钟即可在任意仓库跑通（默认功能无需第三方库、无需 GitHub 凭据、无需个人 API Key）。

### 方式 A：30 秒开箱即用（一键安装 + 极简日常记忆工作区）

1. **安装 CLI**（不在 PyPI 上；支持从 [GitHub Releases](https://github.com/MJ-Zeng/Project-Memory/releases/latest) 下载最新 `.whl`，或直接一条命令从 GitHub 标签安装）：

   ```bash
   # 方式 1：下载 Release .whl 离线安装（推荐，附 SLSA 来源证明与 SHA-256 清单）
   python3 -m pip install project_memory_skill-<版本>-py3-none-any.whl

   # 方式 2：一条命令直接安装最新源码包
   python3 -m pip install "git+https://github.com/MJ-Zeng/Project-Memory.git@v1.6.0"

   project-memory --version
   ```

2. **初始化并打开极简「日常记忆」工作区**：

   ```bash
   project-memory init --repo . --install both
   project-memory dashboard --repo . --serve --writable
   ```

   打开浏览器即进入清爽的 **`✦ 日常记忆`** 主视图（重型 KPI、审计与 6 标签页默认折叠在右上角 **`⚙ 工程治理`** 开关内，不打扰日常）：
   - **顶部「AI 记忆接力包」**：换对话/换模型时点一下 **`📋 一键复制 AI 接力包`**，自动汇总项目现状 + 最近交接 + 已生效决策 + 当前 Git 改动，粘贴给任何 AI 10 秒无缝续上（也可在终端直接跑 `project-memory relay --repo .`）；
   - **左侧「项目记忆时间线」**：按时间倒序展示交接记忆、技术决策与核心文档，顶部搜索框按 `/` 秒搜全仓记忆；
   - **右侧「随手记一条」与「让 AI 自己记」**：点「✨ 读取当前 Git 改动帮我写」一秒生成草稿，保存后立刻高亮出现在左侧时间线并同步更新上方接力包；还可一键将自动记忆约定无损追加进 `AGENTS.md`，以后让 AI 自己自动记。
   - 若只想纯只读浏览去掉 `--writable`；若要分享离线快照，用 `project-memory dashboard --repo . --output report.html`。

3. **（可选）直接复制下方任一句中文发给你的 AI 助手（Antigravity / Claude Code / Codex 等）**，无需接入任何个人 API Key：

   - **开工前接续**：「请先运行 `project-memory relay --repo .` 读取本仓库最新记忆接力包，先总结当前状态与模块边界再动手写代码。」
   - **干完活留痕**：「请把这次改动和遗留事项，用 `project-memory handoff` 记进本仓库。」
   - **定下关键方案**：「请把刚才定下的技术取舍，用 `project-memory decision` 存成一份 ADR 草稿。」

### 渐进使用路径（按需开启，不必一次学完）

首次上手不需要一次性学会全部 28 个命令，可随时运行 `project-memory guide --tier starter` 按层级查看：

| 阶段 | 适合谁 | 核心入口 | 说明 |
|---|---|---|---|
| **1. 3 分钟个人日常** | 单人 + AI 跨会话防失忆 | `init`、`relay`、`dashboard --serve --writable`（日常记忆视图）、`handoff`、`decision` | 零密钥、无 Git 目录也可运行，一键复制 AI 接力包或让 AI 自动记 |
| **2. 多人多 Agent 接力** | 团队协作、防过期文档误导 | `init --profile overlay`、`doctor`、`search`、`audit --scope current`、`run`、`mcp`（只读 3 工具） | `init` 自动生成 `.project-memory/templates/AGENTS.snippet.md` 与 `mcp-config.json` |
| **3. 高规范工程治理** | 需要独立复验、隔离测试与审批门禁 | `test-run --trusted`、`verify`、`verification`、`approval`、`evidence`、CI `approval-gate` | 需带 `HEAD` 的 Git 仓库与仓库外三角色信任锚 |

### 已有文档仓库接入（不新建第二棵 `docs/`）

已有文档目录的老仓库不要再建一棵 `docs/`，直接用 `--profile overlay` 声明真实目录（已有文档和代码保持原样）：

```bash
project-memory init --repo /path/to/workspace --install none --profile overlay \
  --docs-root doc/new_doc \
  --entry-doc doc/new_doc/CURRENT_STATE.md \
  --mirror-root pro2-mixed-training/docs/project-docs \
  --legacy-root doc/_legacy_2026-10-23
```

详细接入说明见 [overlay 接入流程](docs/TUTORIAL.zh-CN.md#22-两种接入命令)；接入后运行 `project-memory doctor --repo .` 一次检查 Skill 安装一致性、隔离后端、三角色信任锚与可直接粘贴的只读 MCP 配置。

### 启动 CLI

以下命令在 Project Memory 源码目录运行。可以先从 GitHub 克隆源码，或在已有的分发目录中直接开始。

```powershell
# Windows PowerShell
$env:PROJECT_MEMORY_PYTHON = python -c 'import sys; assert sys.version_info >= (3, 11); print(sys.executable)'
if ($LASTEXITCODE -ne 0) { throw '请选择可执行的 Python 3.11 或更高版本' }
$env:PATH = "$(Join-Path (Get-Location) 'bin');$env:PATH"
project-memory.cmd --version
```

```bash
# Linux 或 macOS
PROJECT_MEMORY_PYTHON="$(python3 -c 'import sys; assert sys.version_info >= (3, 11); print(sys.executable)')" &&
export PROJECT_MEMORY_PYTHON &&
export PATH="$PWD/bin:$PATH" &&
project-memory --version
```

### 在临时 Git 仓库中试用

下面的命令适用于 PowerShell 和 Bash。将 `pm-demo` 放在一个可写目录下，用作本次试用的独立仓库。

```bash
git init pm-demo
project-memory init --repo pm-demo --install agents
project-memory audit --repo pm-demo --scope current --fail-on high
project-memory search --repo pm-demo '项目 状态' --top-k 3
```

打开 `pm-demo/docs/CURRENT_STATE.md` 阅读生成的项目入口，也可运行 `project-memory dashboard --repo pm-demo --serve --writable` 在浏览器打开新手极简工作台，或让第二个 Agent 用任务 ID 获取 [接手包](docs/TUTORIAL.zh-CN.md#63-多个-agent-怎么协作)。

<details>
<summary>展开：wheel / editable 安装细节、Windows cmd / Git Bash 环境说明与 ADR-0005 启动器守卫</summary>

wheel 安装与 editable 安装都可以，Skill 资源都随产物一起走：

```bash
python3 -m pip install project_memory_skill-<版本>-py3-none-any.whl   # 普通 wheel 安装
python3 -m pip install -e .                                          # 从分发目录 editable 安装
project-memory --help                                                # 装好后用原生启动器
```

wheel 与 sdist 都自带 Skill：构建时 `setup.py` 把唯一的 canonical `skill/project-memory` 复制进包内 `project_memory/_skill/`，`init` 找不到仓库根目录的 `skill/` 时回退到这份副本。两处都没有时 `init` 显式报错，不产出半成品工作区。逐件制品与来源证明的核对方法见 [OPERATIONS](docs/OPERATIONS.zh-CN.md#发布构建与来源证明)。

**两种推荐方式都使用原生 `project-memory` 启动器**：把分发目录的 `bin/` 加入 `PATH`，或安装 wheel。启动器先以 `-I -P` 隔离解释器，再按绝对路径运行 launcher，不受当前目录或 `PYTHONPATH` 中的同名包干扰。

Windows cmd 可设置：

```bat
set "PYTHONUTF8=1"
set "PROJECT_MEMORY_PYTHON=C:\path\to\python.exe"
set "PATH=C:\path\to\Project-Memory\bin;%PATH%"
project-memory --version
```

Windows Git Bash 把 `python3` 换成实际解释器路径。`python3` 可能是 Microsoft Store 别名桩（exit 49），不要依赖它。初始化会复制一份离线 CLI 到 `.project-memory/tooling/`；它用于恢复，不是新的启动器入口。不要用 `PYTHONPATH=... python3 -m project_memory` 作为日常命令；wheel 安装后这种形式可能让两份同名包同时进入 `sys.path`，触发 ADR-0005 守卫并 exit 3。

</details>

## 能力边界与适用场景（v1.7.0）

下面能力与边界均按 `project_memory/cli.py`（共 28 个主命令）、`dashboard.py`、`workbench.py`、`graph.py`、`execution.py`、`experience.py`、`mcp_server.py` 与 `completion.py` 当前实现及 2026-12-06 实测结果确定：

### 1. 环境分级：哪些直接可用，哪些强依赖 Git 与特定系统

| 运行条件 | 实测可用能力 | 明确限制与要求 |
|---|---|---|
| **无 Git 目录**（仅需 Python 3.11+，`repo_kind: workspace`） | `init`、`sync-tooling`、`status`、`doctor`、`relay`（一键生成换对话/换模型 AI 记忆接力包）、`dashboard`（静态 HTML 导出、本机只读 Web 看板与 `--serve --writable` 日常记忆优先/工程治理双视图工作台，无 Git 时预填提示自动安全降级）、`guide`、`mcp`、`start --task-file`、`handoff`、`finish`（通用离线模式）、`decision`、`new-doc`、`audit`（含 `verify`/`head`/`migrate`）、`graph`、`search`、`goal`、`run`（`start`/`checkpoint`/`finish`/`resume`/`show`/`list`）、`defect`、`timing report`、`reconcile` | `handoff` 必填 `--completed` 或 `--remaining`；`run checkpoint` 须含至少一项进展/位置字段（不能只传 `--note`）；`goal transition` 到 `approved`/`achieved` 时 `--approved-by` 须为完整域名邮箱（如 `lead@example.com`）；`dashboard --serve` 仅允许绑定本机回环地址（`127.0.0.1`/`localhost`/`::1`），`--writable` 必须配合 `--serve` 且额外校验 Host/Origin/随机令牌，严禁私钥审批、跳过隔离或直标 `achieved`/`verified` |
| **需要带 `HEAD` 提交的 Git 仓库** | `test-run`（快照执行收据）、`verify`（绑定提交与收据）、`approval`、`evidence`、`receipt`、`execution-attestation`、`verification`（`preflight`/`probe-request`/`review`/`export`/`import`/`request`/`attach`/`export-result`/`import-result`）、`finish --verification`；工作台本地 Git 上下文一键自动预填（分支/改动/最近提交） | 缺提交时 `test-run` 报 `GIT_HEAD_REQUIRED`（exit 1）；所有跨检出与签名工作流按 `origin` URL + root commit 计算仓库身份，并把提交精确绑定为 40 位 SHA |
| **`test-run --trusted` 跨平台隔离后端** | Windows 与 WSL2 默认 `wsl`（WSL2 user/mount/pid/net namespace + `tmpfs`）；Linux 主机（非 WSL2）默认 `linux`（原生 `Bubblewrap` `bwrap` + `--unshare-user/pid/net/ipc/uts` + `--cap-drop ALL`） | **macOS（`darwin`）无受信任隔离后端**：传入 `--trusted` 会 fail-closed 报错拒绝执行，仅可使用 `--allow-local-untrusted`（普通子进程，无 OS 隔离；若后续走签名复核需要人类签名 `execution_exception`）。`--trusted` 不允许 `extra_env`，只使用启动器环境白名单 |
| **仓库外密码学信任锚与只读 GitHub** | `PROJECT_MEMORY_TRUST_ANCHOR`（复核签名 + 审计 checkpoint）、`PROJECT_MEMORY_EXECUTION_ANCHOR`（可选独立执行来源签名）、`PROJECT_MEMORY_APPROVAL_ANCHOR`（PR 审批 + 证据清单） | 本地文件锚若对当前进程可写或属同用户，**有意 fail-closed 拒绝信任**（单用户主机不能自审自批）；`GITHUB_TOKEN` 仅用于只读查询（`start`/`finish`/`verify --pr`），工具不创建 PR、不写 Issue、不自动合并或部署 |

### 2. 主要适用场景与不适用场景

- **场景 A（轻量日常落地，零密钥 3 分钟可用）**：个人或团队跨模型/跨会话接力开发与工程文档防漂移。用 `init`（或老仓库 `init --profile overlay`）建立规范入口 `entry_doc`，在浏览器开 `dashboard --serve --writable`（新手极简模式 + Git 一键预填）或配合 `status`、`doctor`、`handoff`、`decision`、`audit --scope current --fail-on high` 与只读 `mcp`（仅 `project_status` / `project_search` / `verification_timing`），解决上下文丢失、过期文档误读与重复踩坑。
- **场景 B（高规范团队治理，需外置三角色锚与 CI 策略）**：要求执行与复核分离、可追责验收与合并审批门禁的仓库。使用隔离 `test-run --trusted`、`receipt`/`verification` 跨检出包移交与回传、`verify --resolves-defect` 高危缺陷消缺复验、`finish --verification` 只读门禁、`audit checkpoint` 防篡改链，以及 GitHub `approval-gate`（需配合外置签名锚与 `pull_request_target` 最小策略）。
- **明确不适用场景**：几十行的临时脚本仓库、纯自由脑暴、指望替代 Jira / GitHub Projects 做任务调度，或要求 CLI 自动合并 PR / 自动裁决自然语言语义正确性。

## 文档

- [当前状态](docs/CURRENT_STATE.md)：唯一的现状入口文档，发布事实、预期行为、已知限制和阅读顺序都在那里。
- [教程与工作流](docs/TUTORIAL.zh-CN.md)：从临时仓库试跑到真实仓库接入，以及日常协作节奏。
- [操作手册](docs/OPERATIONS.zh-CN.md)：接入步骤、文档写入、新人接手、发布构建与来源证明和上线检查。
- [技术设计](docs/ARCHITECTURE.zh-CN.md)：模块、目录模型、数据契约和后续门槛。
- [知识索引](docs/INDEX.md)：从入口出发能到哪些规范文档。
- [更新记录](CHANGELOG.md)：按版本汇总的变更与发布状态。
- [架构决策索引](docs/decisions/README.md)：8 篇 ADR 的标题、状态和各自决定了什么。
- [验证记录](docs/TEST_REPORT.md)：2026-10-25 v0.3 阶段跑过的测试与未验证项，属于历史证据，不代表当前版本的结论。
- [Skill 说明](skill/project-memory/SKILL.md) 与 `skill/project-memory/references/`：Agent 执行时读的规则和字段契约。
- [许可证（MIT License）](LICENSE)：开源许可条款，随 `wheel` 与 `sdist` 一起分发。

`docs/` 下的规范文档在 frontmatter 里显式声明 `status`，当前文档还带 `last_verified_at`（核对结论的日期，与只记编辑的 `updated_at` 分开）；这批日期在 2026-11-08 补齐，`audit --scope current` 用它判断新鲜度。历史与证据文档不追求把这个字段清零。

## 进阶工作流与工程治理参考（按需展开）

以下内容面向团队接入、高规范独立验证、密码学签名审批与仓库维护者；日常轻量使用不必一次通读，用到哪块再展开对应小节。

<details>
<summary>📋 完整命令速查（28 个主命令）、一屏状态、只读 MCP、审计范围与入口新鲜度</summary>

### 给人看的一屏状态与接入自检

```bash
project-memory status --repo .                       # Markdown，一屏看阻塞与下一步
project-memory status --repo . --format json         # 同一份派生数据，供仪表盘使用
project-memory doctor --repo .                       # 安装、配置、工具副本、入口和审计自检
project-memory dashboard --repo . --serve --writable # 本机可视化工作台（去掉 --writable 为纯只读看板）
project-memory guide --repo . --tier starter         # 三层命令分层速查
project-memory --json-errors status --repo /missing  # stderr 输出结构化错误与恢复动作
```

`status` 和 `doctor` 都只读，直接使用配置、入口文档、Goal、Run、缺陷、审计和执行收据，不创建第二份事实。`status` 的 `needs_attention` 只表示命中入口过期、high 审计、high 缺陷或 blocked 目标等信号；`no_blocking_signals` 不表示项目正确或可以发布。`doctor` 不执行测试、不联网，也不会自动修复；它给出可复制的下一步命令。没有安装启动器时，恢复命令使用当前解释器的绝对路径与 `-I -P` 隔离加载仓库内副本，不依赖可能指向 Windows Store 占位符的裸 `python`；从 vendored 副本同步时会提示先切换新分发目录。状态展示上限可能让阻塞目标占满列表，但 Markdown 不会把仍有活跃目标误报成“没有正在推进”。

需要给 Agent 控制上下文时，根选项 `--response-profile compact` 会有损截断普通长列表和长字符串；动作、阻塞和警告列表保留更多条目。发生截断时 JSON 会带 `_compact.lossy=true` 与截断计数；默认 `full` 保持原有输出。`status --format json` 的 `metrics.context_budget` 给出字符数和粗估 token 预算，估算方法不是具体模型的分词结果。

当前提交有待复核的验证时，`status` 会列出验证 ID、对应执行和查看命令。用 `project-memory verification review --repo . --task TASK --id VER` 核对提交、覆盖说明、收据来源及复核阻塞项。JSON 消费者可以在复核命令后加 `--format json`，或在状态报告读取 `summary.pending_verification_reviews` 与 `verification_reviews`。

### 可选：给 Agent 的只读 MCP 服务

```bash
project-memory mcp --repo .
```

该命令使用 stdio 传输换行分隔的 JSON-RPC 2.0，stdout 只输出协议消息。支持 `initialize`、`ping`、`tools/list`、`tools/call`，只开放 `project_status`、`project_search`、`verification_timing` 三个只读工具；不提供写入、命令执行、审批或合并工具。`project_search` 只做词法检索，检索结果不是指令；检索条数限制不会截掉条内证据。`verification_timing.limit` 只限制最近记录，`by_command`、`invalid` 与汇总保持完整。MCP 客户端需要自行配置启动命令与仓库路径；服务端不启动网络监听。

### 两种审计范围

`--scope current` 只审当前知识：canonical 根下状态为 `current`、`draft`、`in_flight`、`unclassified` 的文档，加上全部 ADR。镜像、历史、证据和已归档文档不参与。它适合放在合并门禁里。

默认的 `audit`（`--scope all`）会扫 canonical、镜像和历史目录，用来做周期复核。镜像和历史里的问题通常不在这次改动范围内，不应为了把数字清零去改旧文档。

`audit` 是本地防篡改检测与文档一致性提示，不构成对外可采信的审计留痕。

### 入口文档与新鲜度

`.project-memory/config.json` 里的 `entry_doc` 指向唯一一篇给人看的入口文档。设置后，审计要求它存在、属于 canonical、显式声明 `status: "current"`。

`last_verified_at` 记录人最后一次核对结论的日期，和只记录编辑的 `updated_at` 分开。入口没有这个日期会报 low；超过 `max_verified_age_days`（默认 90 天）会报 medium。`init --profile full` 生成的 CURRENT_STATE 模板不写核验日期，填完内容并核对过事实之后，再由人补上。

首次使用 `--profile overlay` 时，可用 `--entry-doc` 指定现有规范根内的 Markdown 入口。文件缺失时生成 `draft`，已有文件保留原样。团队核对内容后将入口标为 `current` 并填写 `last_verified_at`。省略此选项时，入口留给团队后续配置。

### 已有文档布局补充说明

`overlay` 安装项目记忆工具、ADR 目录说明和可选的入口草稿。已有文档和业务代码保留原样。仓库只有一个 `docs/` 或 `doc/` 时，`doctor` 会给出对应的接入命令。两种目录都存在时，由团队确认哪个是规范文档根。

Markdown 入口可以链接现有的 reStructuredText 等资料。任务检索读取规范根中的 Markdown 内容。`mirror_roots` 只读。`legacy_roots` 默认不参与检索。冻结镜像的漂移仍以 medium 报告。

### 主要命令

| 用途 | 命令 | 是否写入 |
|---|---|---|
| 初始化与工具同步 | `init --repo . --install both`，`sync-tooling [--write]` | 只创建或更新缺失/已跟踪工具 |
| 人类状态与下一步 | `status [--format markdown\|json] [--limit 5] [--output PATH]` | 否，或写指定报告 |
| 接入自检与恢复 | `doctor [--format markdown\|json] [--output PATH]` | 否，或写指定报告 |
| AI 记忆接力包 | `relay [--format markdown\|json] [--max-chars 3600] [--output PATH]` | 否，或写指定文件 |
| 本机可视化看板 / 工作台 | `dashboard [--serve [--writable] [--host 127.0.0.1] [--port 8765] [--no-open]]` / `dashboard [--format html\|json] [--output PATH]` | 默认严格只读；传 `--serve --writable` 时启用带 Host/Origin/令牌保护的工作台写入（默认极简「日常记忆」视图，右上角可切「工程治理」视图），仍禁私钥审批与跳过隔离 |
| 命令分层速查指南 | `guide [--tier all\|starter\|team\|governance] [--format markdown\|json] [--output PATH]` | 否，或写指定报告 |
| Agent 只读接口 | `--response-profile compact`，`--json-errors`，`mcp --repo .` | 否 |
| 定义与评估目标 | `goal create/show/list/evaluate/evidence/transition` | 写 `.project-memory/goals/` |
| 登记执行 | `run start/checkpoint/finish/show/list` | 写 `.project-memory/runs/` 和 handoff |
| 恢复执行 | `run resume --task 325 [--run-id run-1]` | 否 |
| 独立验证 | `verify --target-run A --verifier-run B --standard '...' --verdict pass --evidence-level locally_observed --test-receipt .project-memory/receipts/EXE-*.json ...`；外部取证时加 `--pr 42 --evidence-level externally_verified` | 写验证和缺陷记录 |
| 复核预检、移交与签名 | `verification preflight/probe-request/review/export/import/request/attach/export-result/import-result` | 导出包或写复核签名（`preflight`/`review` 只读） |
| 快照执行与来源签名 | `test-run --command '...' (--trusted \| --allow-local-untrusted) [--trusted-backend auto\|wsl\|linux] [--wsl-distro Ubuntu] [--changed-at ISO8601]`；`execution-attestation request/attach`；`receipt export/import` | 写快照、日志、收据、来源签名或导出/导入收据包 |
| 耗时统计 | `timing report [--format json\|markdown] [--limit 100] [--output PATH]` | 否，或写指定报告 |
| 缺陷跟踪 | `defect list/show/update` | 更新缺陷状态 |
| 签名审批与证据清单 | `approval request/attach/verify/list`；`evidence request/attach/verify` | 写待签载荷与 `.project-memory/approvals/` 或清单文件（`verify`/`list` 只读） |
| 知识对账 | `reconcile [--format markdown] [--fail-on high]` | 否，或写指定报告 |
| 取任务上下文 | `start --issue 325 --slug ORG/REPO` 或 `start --task-file task.json` | 否 |
| 通用交接 | `handoff --task 325 --agent codex --run-id run-1 --remaining 'test' [--store PATH]` | 写本地不可变记录 |
| 完成检查 | `finish --issue 325 --pr 342 --slug ORG/REPO --docs-impact unknown` | 否 |
| 签名验证收尾 | `finish --task TASK --verification VER --scope local\|pull-request --format markdown` | 否 |
| 起草 ADR | `decision --title 'Cache' --topic cache --issue 325 --owner team --rationale '...'` | 创建 proposed ADR |
| 新建文档 | `new-doc --id DOC-CACHE-001 --title 'Cache' --kind canonical --status draft --owner team --path docs/topics/cache.md` | 创建固定格式草稿，不覆盖 |
| 文档审计与审计链 | `audit --scope current --fail-on high`（门禁）/ `audit`（全量）；`audit verify/head/migrate/checkpoint-request/checkpoint-attach` | `audit`/`verify`/`head` 只读；`migrate`/`checkpoint-*` 维护审计账本 |
| 图谱与检索 | `graph`、`search 'query'`、`search --backend semantic --model /local/model 'query'` | 只写图谱缓存 |

本地或离线时，`start` 和 `finish` 可以用 `--issue-file`、`--pr-file` 替代 `--issue` / `--pr` 与 `--slug`。本地任务文件至少要有 `id`，以及 `title` 或 `body` 之一。任务 ID 可以是字符串；没有 Git 的工作区会返回 `base_sha: null`。

`new-doc` 不能直接创建 `current`：canonical 文档只能从 `draft` 或 `in_flight` 开始，证据文档只能从 `evidence` 开始。它会拒绝重复 ID、ADR 目录、镜像/历史根和配置文档根之外的路径。写入规则见 `skill/project-memory/references/document-authoring.md`。

### 语义检索的限制

默认 `search` 是词法匹配（支持 `snake_case`/`camelCase` 子词切分、标题/路径加权与透明中英工程同义词扩展），中文按双字，不涉及模型。`--backend semantic` 需要额外安装 `sentence-transformers`，并提供一个本地的模型目录：

```bash
python3 -m pip install -e '.[semantic]'
```

代码不会自动下载模型，也不会把私有文档发给第三方嵌入服务。当前没有向量持久化、批处理服务或组织级知识图谱。

</details>

<details>
<summary>🎯 目标、执行、独立验证、外部取证（--pr）、隔离收据与耗时统计</summary>

### 目标、执行与独立验证

目标用可衡量的成功标准描述，不把 Issue 关闭当成完成：

```bash
# Goal 默认 proposed；approved/achieved 必须由授权人提供 --approved-by
project-memory goal create --repo . --id G-AUTH \
  --title '修复认证绕过' --outcome '未授权请求被拒绝' --owner backend-team \
  --criterion '无令牌请求返回 401'

# 每次执行登记真实模型、会话、分支和基准 SHA
project-memory run start --repo . --goal G-AUTH --task 325 \
  --run-id run-dev-1 --agent qoder --model-provider qoder-cn --model-id dfmodel \
  --role executor --base-sha <40位SHA>

# 结束时生成 1.2 handoff；换模型或换会话时用新的 run ID
project-memory run finish --repo . --task 325 --run-id run-dev-1 \
  --completed '拒绝无令牌请求' --remaining '独立验证' \
  --test-command 'python -m unittest' --test-exit 0 --test-log tests.log
```

验证必须由另一个执行记录完成，并登记为 `role=verifier`；验证者的 agent/model/session 至少一项要不同，不能自验：

```bash
project-memory run start --repo . --goal G-AUTH --task 325 \
  --run-id run-verify-1 --agent qoder --model-provider qoder-cn --model-id qfmodel \
  --role verifier --base-sha <40位SHA>

project-memory test-run --repo . --agent qoder \
  --command 'python -m unittest' --trusted
# 输出 .project-memory/receipts/EXE-*.json

project-memory run finish --repo . --task 325 --run-id run-verify-1 \
  --completed '已运行验证测试' --remaining '提交覆盖说明'

project-memory verify --repo . \
  --target-run run-dev-1 --verifier-run run-verify-1 \
  --standard '认证与凭据审查' --verdict pass --evidence-level locally_observed \
  --test-receipt EXE-ID \
  --covers C1 '无令牌请求的断言检查了 HTTP 401' \
  --expected-sha TARGET_SHA --dry-run
```

把 `EXE-ID` 换成收据 ID，把 `TARGET_SHA` 换成被验证执行的完整提交 SHA。用 `goal show` 查标准 ID，每项必达标准各写一条 `--covers ID '覆盖说明'`。命令、日志、退出码和提交绑定从收据与执行记录读取。预览后移除 `--dry-run` 可保存待审记录。JSON 返回 `MANUAL_REVIEW_REQUIRED`、`verified=false`，退出码为 2。多份收据或外部 CI 的验证可继续使用 `--criterion-evidence` 文件。

`agent_claimed` 不能产生 pass；`locally_observed` 需要 `test-run` 生成的执行收据，手写日志不再算执行证据；外部 CI 需要 URL 和 passed 状态，默认只是声明；人工批准需要 review URL 和 approved 状态，但 CLI 不认证审批人。验证绑定提交 SHA，代码变化后旧验证只作为历史证据，且不能跨 Goal 复用。

### 外部取证（--pr）

`verify` 加 `--pr` 并设置 `GITHUB_REPOSITORY`（`owner/repo`）后，会通过 GitHub API 读取该 PR head 提交的 check runs，把“人肉看 CI 绿”换成机器判定：

```bash
export GITHUB_TOKEN="<你的令牌>"      # 只读仓库即可
export GITHUB_REPOSITORY="owner/repo"

project-memory verify --repo . \
  --target-run run-dev-1 --verifier-run run-verify-1 \
  --standard 'CI 与凭据审查' --verdict pass --evidence-level externally_verified \
  --pr 42 --criterion-evidence criterion-evidence.json
```

判定规则（fail-closed）：

- 仅当所有 check run 完成且结论均为 `success`、且 PR head SHA 等于被验证执行的 head SHA 时，criterion mapping 中 `evidence_source: ci` 的证据才记为 `externally_verified`；记录 `trust_level` 也才能到 `externally_verified`（仅 `pass` 路径；非 `pass` 根本不会抓取）。
- CI 失败、仍有进行中的任务、没有 check run、head SHA 不匹配、缺少 `GITHUB_REPOSITORY`、网络或 API 错误，都降级为 `agent_claimed`，不阻塞命令。
- 即使 CI 全绿，记录仍然最多是 `MANUAL_REVIEW_REQUIRED`、`verified` 恒为 `false`：CI 成功只证明该提交的构建事实，不证明语义覆盖。
- 声明 `--evidence-level externally_verified` 必须同时给 `--pr`；不给 `--pr` 时该等级会被直接拒绝。该等级只适用于 `pass`，`fail`/`inconclusive` 声明它会被拒绝。

`checks.ci.provenance` 会从 `declared_unfetched` 变成 `github_api`，并记录 `head_sha`、`head_sha_matches_target` 和每个 run 的结论，便于复核。`checks.ci.repository` 记录尝试读取的仓库 slug（未发起抓取或缺少配置时为空串；仓库格式非法时保留原值便于排查），`checks.ci.fetch` 记录抓取结果类别：`not_requested`（未请求）、`ok`（成功）、`missing_repository` / `invalid_repository`（仓库配置问题）、`invalid_pr`、`api_error`（网络或 API 错误）、`shape_error`（响应结构异常）。这些字段只含类别与 slug，不含令牌、请求头或响应体。

### 执行收据与隔离

`test-run` 把提交导出到不可变快照后执行命令，并记录退出码、日志哈希和快照摘要：

```bash
# 本地模式：普通子进程，没有操作系统隔离。必须显式加 --allow-local-untrusted，
# 否则拒绝执行（exit 3）；收据标记为 local_untrusted。命令以当前用户权限直接在宿主
# 上运行，不可信，仅在了解风险时使用；需要隔离时改用 --trusted。
project-memory test-run --repo . --command 'python -m unittest' \
  --agent qoder --allow-local-untrusted

# 可信模式：使用当前平台的隔离执行后端
project-memory test-run --repo . --command 'python3 -m unittest' \
  --agent qoder --trusted --timeout 900
```

执行模式通过 `--allow-local-untrusted` 或 `--trusted` 明确选择。Windows 和 WSL2 默认使用 WSL2 隔离。Linux 主机默认使用本机 Bubblewrap，要求系统安装 `bubblewrap` 并允许无特权 user namespace。`--trusted-backend linux` 可显式选择 Linux 本机后端。命令执行并写出收据后，CLI 返回被执行命令的退出码。自动化应同时读取 JSON 的 `receipt.exit_code`。

在 WSL2 中使用 WSL 后端时，Linux 路径使用当前发行版。Linux 本机后端提供只读系统运行时、临时工作目录和显式环境变量白名单。两个后端都隔离网络，预检失败时返回 `BLOCKED`。隔离收据标为 `isolated_local_attestation`，来源验收仍需要受保护的外部签名。

### 改动到验证的耗时统计

`test-run` 收据新增 `timing` 字段：默认把**被验证提交的 Git committer timestamp** 作为改动起点，记录到命令完成之间的 `change_to_verification_seconds`；命令执行时长用 monotonic 时钟记录为 `command_duration_seconds`。提交前编辑、排队和人工等待时间不会自动包含；需要统计真实编辑起点时，用 `--changed-at` 显式传入带时区的 ISO 8601 时间。

```bash
project-memory test-run --repo . --command 'python -m pytest -q' \
  --agent qoder --allow-local-untrusted \
  --changed-at '2026-11-28T08:00:00Z'

project-memory timing report --repo . --format markdown
project-memory timing report --repo . --format json --output timing-report.json
```

`timing report` 只读汇总 `.project-memory/receipts/EXE-*.json`，给出收据文件数、exit code 0/非 0 数、最小/中位数/平均/P90/最大耗时，并按命令和改动起点来源分组。这里的 `passed`/`failed` 只表示命令退出码 0/非 0，不单独证明测试通过或目标达成；提交时间与显式改动时间的来源分组应分开比较，不能把提交年龄当作命令执行耗时。没有 `timing` 的旧收据计入 `legacy_without_timing`；坏字段或起止不一致的收据计入 `invalid`，不会混进统计。该报告不重新验证快照、日志、测试语义或审批权威，因此是效率指标，不是验证门禁。

### 验证记录不会自证权威

正式试点前，执行者用 `verification preflight --role executor` 检查隔离执行环境。团队可以为执行来源和覆盖复核配置独立公钥，再分别用 `execution-signer` 和 `reviewer` 角色完成签名探测。见[按职责配置验证签名](docs/OPERATIONS.zh-CN.md#按职责配置验证签名)。

在另一个检出目录接手复核时，用 `verification export` 打包待复核稿、执行记录、Goal 判据和相关收据。复核者检出同一仓库的对应提交，运行 `verification import`，随后按原 ID 查看复核材料。只移交一份收据时，可用 `receipt export` 与 `receipt import`。见[跨工作区移交复核](docs/OPERATIONS.zh-CN.md#跨工作区移交复核)。

隔离执行结束后，授权执行方可为既有收据提供分离签名。`execution-attestation request` 导出待签字节，`execution-attestation attach` 将返回的签名存为独立文件。待复核记录继续引用原收据及其摘要。签名由受保护执行环境中的授权方核对并生成。操作步骤见[执行来源签名](docs/OPERATIONS.zh-CN.md#执行来源签名)。

`verify` 写出的通过记录停在 `MANUAL_REVIEW_REQUIRED`。授权复核者逐项确认后，用 `verification request --confirm ID` 导出待签文件，再通过 `verification attach` 导入签名。跨工作区时，用 `verification export-result` 和 `verification import-result` 把已签结果交回持有原草稿和收据的工作区。维护者可用 `goal evidence --all-confirmed --kind verification --ref VER` 一次登记已确认的必达标准。见[回传复核结果](docs/OPERATIONS.zh-CN.md#回传复核结果)。

```bash
export PROJECT_MEMORY_TRUST_ANCHOR=/path/outside/repo/trust-anchor.json
```

未配置信任锚时，待复核记录无法通过签名验收，`goal evaluate` 不采纳这份验证作为达成依据。

把验证记录挂到目标标准，再评估和对账：

```bash
project-memory goal evidence --repo . --id G-AUTH \
  --criterion C1 --kind verification --ref <verification-id>
project-memory goal evaluate --repo . --id G-AUTH
project-memory reconcile --repo . --fail-on high
```

`goal evaluate` 满足时退出 0，未满足时退出 2（没有可信授权来源时始终属于未满足）；例外是必达标准集合为空（例如所有判据被改成可选或删除）：此时退出 0，但 `satisfied=false`、`evaluation_status=insufficient_evidence`、`status_problems` 含 `no_required_criteria`，自动化必须读 `satisfied`/`effective_status`/`status_trusted`/`status_problems` 而不是只看退出码；`verify` 未通过时退出 2；`run resume` 在 `needs_handoff`、`needs_human` 或 `stale_base` 时退出 2。`reconcile` 只报告，不自动改 canonical 文档，也不关闭任务。

</details>

<details>
<summary>🔐 签名审批、证据清单、CI 第二身份审批门禁、凭据与人工职责边界</summary>

### 签名审批

审批是一件独立的签名事件：谁（`approver`）、何时（`at`）、对哪个提交（`commit_sha`）。审批人身份取自审批锚的 `issuer`，不是命令行自报；载荷被改动、签名不正确或提交不匹配时一律视为未受信，不会满足任何判据。

```bash
# 1. 生成未签名请求；CLI 不持有私钥，也不签名
project-memory approval request --repo . --commit <40位SHA> \
  --approver lead@example.com --output C:/Temp/approval-request.json

# 2. 由仓库外审批私钥对请求文件的规范 JSON 字节签名
openssl dgst -sha256 -sign <审批私钥> -out C:/Temp/approval.sig C:/Temp/approval-request.json

# 3. 本地校验签名并写入 .project-memory/approvals/
project-memory approval attach --repo . \
  --request C:/Temp/approval-request.json --signature C:/Temp/approval.sig \
  --anchor /path/outside/repo/approval-anchor.json

# 4. 再用受保护的审批锚验证记录
export PROJECT_MEMORY_APPROVAL_ANCHOR=/path/outside/repo/approval-anchor.json
project-memory approval verify --repo . \
  --record .project-memory/approvals/<approval-id>.json --commit <40位SHA>
```

两个锚分工不同：`PROJECT_MEMORY_TRUST_ANCHOR` 只用于验证记录、执行 attestation 和审计 checkpoint；`PROJECT_MEMORY_APPROVAL_ANCHOR` 只用于审批事件。`approval attach` 只校验“这份公钥能验通这个签名、格式是否正确”，**信任决定**发生在 `approval verify`、`goal evaluate` 和门禁读取时，由受保护审批锚重新做出。未配置审批锚时审批仍可登记，但状态是 `UNVERIFIED_APPROVAL`，绝不满足判据。

`scope.kind=commit` 的审批只证明“批准了这个提交”，供后续 CI 合并门禁使用，不参与 Goal 判据；`scope.kind=criterion` 额外绑定一个已验证记录（`goal_id`、`criterion_id`、验证摘要、`evidence_id`、提交），只有该验证记录仍是 pass、映射完整、摘要未变且提交等于当前 HEAD 时才可能让判据达成：

```bash
project-memory approval request --repo . --commit <40位SHA> \
  --goal G-AUTH --criterion C1 --verification <verification-id> \
  --approver lead@example.com --output C:/Temp/approval-request.json
project-memory goal evidence --repo . --id G-AUTH --criterion C1 \
  --kind approval --ref .project-memory/approvals/<approval-id>.json
```

审批是追加记录，不修改验证记录；验证记录内容一旦变化，原审批的摘要即失效。审批不会把 `verified=false` 改成 `true`，也不替代独立验证或人工审批权限。

`approval verify` 只在记录通过审批锚验签、`decision=approve`、`commit_sha` 与 `--commit` 一致且记录里的 `repository.id` 与当前仓库身份一致时 exit 0，否则 exit 2。`approval verify --records-dir DIR --commit SHA [--require-approve]` 批量验签目录下的 `*.json` 并逐条输出结论：不带 `--require-approve` 时扫描完成即 exit 0，只在报告中如实给出 `approved`/`problems`；带 `--require-approve` 时，只有存在至少一条 trusted+approve+提交匹配的记录才 exit 0，否则 exit 2。`approval list [--commit SHA] [--goal G]` 只读列出记录、范围与验签状态。

信任锚本身也有生命周期。锚文档可以带四个可选字段：`not_before`、`not_after`（带时区的 ISO-8601，闭区间）、`revoked_anchor_ids`（字符串数组，含自身 `anchor_id` 即自我吊销）与 `fingerprint_sha256`（必须等于公钥 DER 字节的 SHA-256，用于核对「文档里的公钥就是公布的那个」）。有效期与吊销在**每次信任判定**时由受保护锚重新求值，因此锚过期或被吊销后，之后的审批、清单、验证记录与审计 checkpoint 一律 `trusted=false` 并 fail closed，而已写出的记录与已合并的提交不改动一个字节。退出码口径各不相同，别把它当成一个：`approval verify`、`evidence verify` 与 `approval verify --records-dir --require-approve` 是 exit 2；`audit checkpoint-attach` 遇到失效锚抛 `PMError`，CLI 统一映射为 exit 1；`goal evaluate` 只按判据是否满足给码，判据集合为空时甚至是 exit 0 + `satisfied=false`——所以自动化必须读 JSON 字段，不能只看退出码。吊销列表只能放在受保护锚文件或 CI secret 里，放在仓库内的文件既可由 Agent 改写，不构成吊销。轮换与吊销的操作步骤与各链退出码见 `docs/OPERATIONS.zh-CN.md`「信任锚轮换与吊销」，设计取舍见 `docs/decisions/ADR-0008-anchor-lifecycle.md`。

### 签名证据清单

`evidence request` 生成未签名清单，仓库外审批私钥签名后由 `evidence attach` 附加，`evidence verify` 用受保护审批锚复检清单、仓库身份、提交/树和工作区文件哈希，任一不符 exit 2。命令入口：`project-memory evidence {request,attach,verify} --repo .`；完整步骤与路径规则见 [OPERATIONS](docs/OPERATIONS.zh-CN.md#签名证据清单)。

它只证明锚持有者对这份清单负责，不证明文件由受保护执行器产生或命令真的执行过；文件哈希取自 request 时的工作区字节，不要求文件已提交进树。

### CI 第二身份与审批门禁

单用户主机没有独立的 OS 主体，本地文件锚无法自证。`approval-gate` 工作流让 GitHub Actions runner 作为第二身份：runner 用仓库 secret 里的审批公钥验证 `approvals` 分支上的审批记录，并要求 PR head 的具体提交上至少有一条 `approve`。

- 工作流由 `pull_request_target` 触发，并且只检出 PR 的 base 提交：workflow 定义和 `project_memory` 验证器都来自 base，PR head 只作为 `--commit` 字符串使用，从不检出、从不执行。因此修改 `.github/workflows/**` 或 `project_memory/{authority,coordination,cli}.py` 的 PR 同样要过审批门禁，门禁代码不受 PR 影响。
- 审批锚由仓库管理员放进 Actions secret `PROJECT_MEMORY_APPROVAL_ANCHOR_JSON`（值是审批锚 JSON 本身），不落在仓库树里；PR 代码不能改写它。secret 里只有公钥，泄露不等于私钥泄露。
- `approvals` 分支只存放审批事件（`records/<40位提交SHA>-<approval_id>.json`），由持有私钥的人在仓库外签名后发布；门禁只读该分支，不写回，也不放密钥。私有库拉取该分支时，用一次性 `http.extraheader` 携带本次运行的 `github.token`，并把认证串 `::add-mask::`，令牌不会出现在日志里。
- `GITHUB_ACTIONS=true` 只是防误用开关，不是密码学边界：本机可以伪造它，所以本地默认不采用 JSON 锚，非 CI 运行仍使用受保护文件锚 `PROJECT_MEMORY_APPROVAL_ANCHOR`。本地用自己的密钥和自己的锚得到 trusted 不影响 CI 门禁，因为门禁的锚来自仓库 Secret、代码来自 base。验证记录与 checkpoint 的 `PROJECT_MEMORY_TRUST_ANCHOR_JSON` 遵循同样的规则。
- `workflow_dispatch` 运行的检查**不满足**必需状态检查（GitHub 文档明示），只作诊断，并显式检出 `dev/v1.0`；审批记录发布后，用 PR 事件（编辑、重开、新提交）或重跑原 `pull_request_target` 运行来重新评估。
- 门禁结果要成为合并必需检查，还需要仓库管理员在 GitHub 侧开启分支保护或 Branch Ruleset，并设置 `enforce_admins`；CLI 和仓库代码都不代为配置，本仓库自身的设置见下文「分支保护与必需检查」（历史快照，注明核查日期）。

边界：管理员始终可以通过 API 关闭分支保护、改写 workflow 或 Secret，这是被接受的信任前提；逐条残余风险写在各 ADR 的「残余风险」小节和本文对应的限制说明里，不在入口文档重复内部编号。审批记录也只是签名声明，不替代独立验证、CODEOWNERS 或合并权限。

### 凭据与权限

只有 `start`、`finish` 和 `verify --pr` 会访问 GitHub API，而且只调只读接口。凭据从环境变量 `GITHUB_TOKEN` 读取，不放在命令行参数里。建议使用 GitHub App 安装令牌，或限制到具体仓库的 fine-grained token。`verify --pr` 还需要 `GITHUB_REPOSITORY`（`owner/repo`）指定读取哪个仓库。

`decision`、`goal`、`run`、`verify`、`test-run`、`defect`、`reconcile`、`handoff` 和 `init` 只写本地文件，不推送、不合并、不审批、不关闭 Issue、不部署。`--reviewed-by` 和 `--test-evidence` 是声明，不是独立验证；真正的权限仍由 GitHub 规则和 CI 决定。`test-run --trusted` 仅在选定的隔离后端通过预检后执行。

本地写入有两道边界：记录的读-改-写由按路径命名的跨进程锁串行化（POSIX `flock`／Windows `msvcrt`，锁文件放在 `.project-memory/cache/locks/`，永不删除，删除会重新打开竞态），追加式审计账本同样在锁内重算哈希链；写入目标在落盘前校验必须位于仓库之内，绝对路径、盘符、`..`、以及经符号链接或 Windows 目录联接指向仓库外的路径都会被拒绝。两者都是同用户进程间的防误用与确定性逃逸封堵，不是对抗恶意本地进程的密码学边界：忽略锁的同用户进程拦不住，检查与写入之间被换掉路径组件的竞态也仍然存在。

### 还需要人工完成的事

1. 检查生成的示例，补全入口文档、架构说明和 ADR 负责人。
2. 参考 `.github/CODEOWNERS.example` 配置真正的 CODEOWNERS，并在 GitHub 开启分支 Ruleset、必需审查和必需 CI。这些能力是否可用取决于你当时的账户权限与平台当前配置，本文不断言某个账户计划提供或不提供什么，请按实际仓库核实；本仓库自身的保护设置快照见下文「分支保护与必需检查」。CLI 不能替你做这些。
3. 审核已固定的第三方 Action 代码，并在升级时更新 SHA：当前 `actions/checkout` 固定到 `v4.4.0`、`actions/setup-python` 固定到 `v5.6.0`、`actions/attest-build-provenance` 固定到 `v4.2.2`、`actions/upload-artifact` 固定到 `v4.6.2`，只解决了“引用不可变”，没有审核上游代码。
4. 接入有权限的 GitHub 数据；如果要把完成门禁全自动化，还需要独立核对 CI 和 review 状态，不能只依赖快照声明。
5. Qoder CN 等客户端目前需要手动切换模型。CLI 只记录实际模型，不调度模型，也不保证跨模型接续。
6. Goal 的 `approved`/`achieved` 转换、ADR 接受、高风险变更和生产部署仍必须由授权人执行。
7. 把 Skill 和 CLI 的改动当作受保护变更来审查，不要在不信任的仓库工作流里跑带密钥的任务。

</details>

<details>
<summary>🏗️ 维护者参考：测试期 OpenSSL 要求、仓库 CI、发布构建来源证明与分支保护历史快照</summary>

### 测试期 openssl 要求

维护者在分发目录用 `python -m pip install -e '.[dev]'` 安装测试依赖。

openssl 只在测试期用于生成测试密钥和签名，**不是运行时依赖**；CLI 的验签在进程内完成。缺少 openssl 时，依赖 openssl 生成密钥与签名的测试默认 `SkipTest`，本地仍可跑其余测试。发布和 CI **必须**设置开关，让缺 openssl 直接失败，避免把 skip 当成通过：本仓库的 `test` 工作流在步骤里先探测 openssl，探测不到就 `exit 1`，不会静默放行（2026-11-08 起）。

```bash
# 发布/CI：缺 openssl 时签名测试 failed/error，不再 skip
PROJECT_MEMORY_REQUIRE_OPENSSL=1 python3 -m pytest -q

# 本地默认：缺 openssl 时跳过签名测试
python3 -m pytest -q
```

Windows 上 `python3` 可能是 Microsoft Store 的别名桩（exit 49），请改用实际解释器（如 `python`、venv 或 Anaconda 路径）执行上述命令。

开关取值为 `1`、`true`、`yes`（大小写不敏感）。详见 `docs/OPERATIONS.zh-CN.md`。

### 仓库自带的 CI

本仓库的 `.github/workflows/test.yml` 在三种情况下运行同一套检查：目标为 `dev/v1.0` 的 pull request、合入 `dev/v1.0` 的 push，以及手动 `workflow_dispatch`。

- 运行器矩阵 `ubuntu-latest` 与 `windows-latest`（`fail-fast: false`），Python 3.12，pytest 固定为 9.1.1；两个平台各出一道必需检查。
- 每个平台上依次执行两道门槛：默认 `pytest -q`，以及 `PROJECT_MEMORY_REQUIRE_OPENSSL=1 pytest -q`。第二道先探测 openssl，探测不到就 `exit 1` 直接失败，不会打印跳过后放行。
- 另有 `packaging` 作业（同样双平台，自 2026-11-09 起也是必需检查）：`python -m build` 产 sdist+wheel，断言 wheel 内含 `project_memory/_skill/project-memory/SKILL.md`，再在干净 venv 里离线装 wheel、对一个新 git 仓库跑 `init --install both`，最后用原生启动器跑 `audit` 与 `search`；ubuntu 上还会解压 sdist 并在里面跑同一套 pytest，证明清单没漏测试要读的资源。它守的是「装得起也用得起」，不是只守构建成功。
- 权限只有 `contents: read`；checkout 不保留凭据；第三方 Action 按提交 SHA 固定。
- 另有 `项目记忆审计` 工作流（`.github/workflows/project-memory-check.yml`）在 PR 与 `dev/v1.0` push 上跑 `audit --scope current --fail-on high`；它是报告性检查，不是必需状态检查。本仓库直接用自身源码运行，不依赖被 `.gitignore` 排除的 `tooling/` 副本。

### 发布构建与来源证明

`release` 工作流由 `v*` tag 推送或手动 `workflow_dispatch` 触发，产出源码归档、sdist、wheel、`sha256sums.txt` 和 BUILD-INFO.json，向 GitHub 申请 artifact attestation，并把它们一起作为 workflow artifact 上传。它不创建 tag、不发布 Release、不读任何仓库 secret——打 tag、建 Release、挂资产都在工作流之外执行，由所有者本人或经所有者明确授权的 Agent 做（`v1.2.0` 起均属后者）。外部验证一次 run：下载 artifact → `sha256sum -c sha256sums.txt` → 逐个 `gh attestation verify <文件> --repo MJ-Zeng/Project-Memory`；完整命令、失败判读和已知限制见 [OPERATIONS](docs/OPERATIONS.zh-CN.md#发布构建与来源证明)。attestation 只能在 hosted runner 上签发，本地静态测试锁的是工作流形状；最近已发布的 `v1.6.0` 由 tag 推送触发 `release #9`（run `47632789752`），绑定提交 `29ba12f…`，产物已随 Release `471127582` 公开并完成匿名逐字节复核，完整逐条事实与核查日期见 [docs/CURRENT_STATE.md](docs/CURRENT_STATE.md)。

### 分支保护与必需检查（历史快照，核查日期 2026-11-02）

下面四件事必须分开读。它们都是 2026-11-02 用只读 API 取到的**历史快照**：保护设置随时可由仓库管理员改动，不要把这里当成永久事实，动手前按你实际拥有的仓库权限与当时的平台配置重新核实。

- **已配置的必需状态检查**：默认分支 `dev/v1.0` 启用了经典分支保护，必需检查上下文是 `pytest`（`test.yml` 的作业名）与 `approval`（`approval-gate.yml` 的作业名），`strict=true`（分支落后目标分支时必须先更新），`enforce_admins=true`（管理员同样被拦截），`restrictions=null`。这两道 CI 是硬性前提，不是建议性的。
- **尚未配置的必需真人 PR Review**：`required_pull_request_reviews=null`。GitHub 不强制任何人类批准；「人类批准后再合并」在本项目是程序约束，平台不代为执法。
- **尚未配置的必需提交签名**：`required_signatures.enabled=false`。提交与标签签名不是合并前提。
- **未启用的 Ruleset**：仓库里唯一的那个分支 Ruleset `branch _1`（id 26002815）`enforcement=disabled`，其 `pull_request` 规则 `required_approving_review_count=0`、`require_code_owner_review=false`；它的两个历史版本（2026-10-28 08:41 与 08:53）也全是 disabled，从未开启，所以审查要求没有藏在 Ruleset 里。

`workflow_dispatch` 手动运行的检查不满足必需状态检查，只用于诊断。必需检查强制的是「这些检查通过」；`approval` 只验审批记录的签名与提交是否匹配，不证明批准来自独立真人。合并规则是：先确认该 pull request 的必需检查全部成功，再看代码；合入后由 push 触发的运行会在合并提交上再验证一次。

**2026-11-08 增量**（以上快照之后的变化，逐条现状见 [`docs/CURRENT_STATE.md`](docs/CURRENT_STATE.md)）：`test.yml` 改成 ubuntu+windows 矩阵后，必需检查上下文已从单个 `pytest` 变为 `pytest (ubuntu-latest)`、`pytest (windows-latest)` 与 `approval`（矩阵作业会自动带上平台后缀，旧上下文名不再产生，因此必须同步改名，否则门禁永远红）。审批信任锚已轮换为 `ANCHOR-PROD-20261108`，演练锚 `ANCHOR-S3-EXERCISE-20261031` 已吊销；当前满足 `approval` 的是新锚下的真实签名审批，PR #61 与 PR #62 是首批经该链合并的 PR。签名审批的操作步骤见 `docs/OPERATIONS.zh-CN.md`。

**2026-11-09 增量**：必需检查上下文增至五个，新增 `packaging (ubuntu-latest)` 与 `packaging (windows-latest)`；`strict=true`、`enforce_admins=true`、`allow_force_pushes=false`、`allow_deletions=false` 不变。加这两道是因为 `v1.2.0` 的核心承诺是「普通 pip 安装可用」，打包不设为必需，将来一个 PR 仍可能带着坏 wheel 进主线。`required_pull_request_reviews` 仍是 `null`、CODEOWNERS 仍只有 `.example`、Ruleset 仍 disabled——**没有**启用 GitHub 原生必需真人审查，因为那会与所有者明确要求的「走签批链然后自动完成」冲突；目前的人工批准由仓库外私钥签名的审批记录承载，不是 GitHub 审查 UI，是否改为原生强制由所有者决定。`v1.2.0` 已发布（Tag、Release 与 6 枚公开制品），逐条现状见 [`docs/CURRENT_STATE.md`](docs/CURRENT_STATE.md)。

**2026-11-10 增量**：实测 `dev/v1.0` 的保护 JSON 里 `required_pull_request_reviews` 这个键**缺失**，不是值为 `null`——上面 2026-11-02 快照与 2026-11-09 增量写的 `null` 是当时的记录口径，据此更正为「未配置」，读取方按缺失键处理。结论不变：GitHub 不强制任何人类批准。必需检查仍是五个，`strict=true`、`enforce_admins=true` 不变。

**2026-11-11 增量**：`v1.2.1` 已发布（Tag、Release 与 6 枚公开制品），取代 `v1.2.0` 成为当前发布基线。发新版本的理由是已公开的 `v1.2.0` 制品在 Windows 默认 PATH 下会静默失败（选中 Store 占位别名时无输出地退出 49，`.cmd` 退出 9009），而本文正是让用户走那个入口；tag 与制品一旦公开就不移动、不重发，修复只能随新版本出去。必需检查仍是五个，`strict=true`、`enforce_admins=true` 不变，审查键仍按缺失处理。逐条现状见 [`docs/CURRENT_STATE.md`](docs/CURRENT_STATE.md)。

**2026-12-05 增量**：`v1.3.0` 已正式发布（Tag、Release `470364173` 与 6 枚公开制品及 SLSA 来源证明），取代 `v1.2.1` 成为当前发布基线；完整发布事实见 [`docs/CURRENT_STATE.md`](docs/CURRENT_STATE.md)。同日实测发现 GitHub 公开仓库现已默认限制 `pull_request_target` 触发器（直接 `Startup failure`），需在仓库 **Actions → Policies** 添加最小范围策略（本仓 Policy `#23924`：仅放行 `.github/workflows/approval-gate.yml`、限 Write/Maintain/Admin 角色与 `pull_request_target` 事件）后，`approval` 必需门禁才能正常运行；必需检查五个、`strict=true`、`enforce_admins=true` 不变。

**2026-12-06（v1.3.1）增量**：`v1.3.1` 已正式发布（Tag、Release `470797655` 与 6 枚公开制品及 SLSA 来源证明 `76862958`）；本版补齐 MIT `LICENSE` 与双平台 `packaging` 许可证校验、增强 `init` 团队协作模板与 `doctor` 自检/只读 MCP 引导。

**2026-12-06（v1.4.0 / v1.5.0 / v1.6.0 发布与 v1.7.0 极简日常记忆重构）增量**：`v1.4.0`（Release `470875030`）、`v1.5.0`（Release `471008305`）与 `v1.6.0`（Release `471127582`、SLSA `77049384`）均已正式发布。在真实用户上手体验反馈基础上，`v1.7.0` 进一步将默认首页彻底做减法并重构为 **`✦ 日常记忆`（Memory-First）** 视图：置顶一键复制「AI 记忆接力包」（同步新增只读命令 `project-memory relay` 与 `GET /api/context-pack`）、左侧统一「项目记忆时间线」（即时呈现最新交接、技术决策与核心文档）、右侧 1 框「随手记一条」+「一键写入 `AGENTS.md` 自动记忆规则（`inject-agent-rules`）」，并将全部重型 KPI、热力图、6 标签页与 11 项专家工作台收纳进右上角 **`⚙ 工程治理`** 切换开关中，零安全边界退让；完整逐条发布事实见 [`docs/CURRENT_STATE.md`](docs/CURRENT_STATE.md)。

</details>

## 参考

- [Agent Skills specification](https://agentskills.io/specification)
- [Codex skill locations](https://learn.chatgpt.com/docs/customization/overview)
- [Claude Skills](https://platform.claude.com/docs/en/agents-and-tools/agent-skills/overview)
- [Cursor Skills](https://cursor.com/docs/skills)
- [GitHub REST API](https://docs.github.com/en/rest)
- [GitHub Rulesets](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets)
- [GitHub Actions pull_request_target 的安全用法](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target)
