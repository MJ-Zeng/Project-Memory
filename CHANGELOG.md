# Changelog

本项目遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/) 的结构；版本号从 1.0.0 起表示本试点的首个发布门槛。历史以 Git 提交为准。

## [1.7.0] — 2026-12-06

### 新增与产品级重构

- **默认极简「✦ 日常记忆」工作区与「⚙ 工程治理」双视图物理分离（`project_memory/dashboard.py`）**：
  - 彻底响应“首页信息过载、找不到工作台、写完交接没反馈”的真实使用反馈：默认首屏做大减法，将重型 6 KPI、环形仪表、热力图、6 标签页与 11 项专家工作台整体收进右上角 **`⚙ 工程治理`** 视图开关（偏好持久保存在 `localStorage`），日常默认展示清爽的 **`✦ 日常记忆`** 主界面。
  - **10 秒核心爽点——「AI 记忆接力包」**：顶部置顶一键复制卡片，点击即可打包「项目入口现状摘要 + 当前 Git 分支/改动/近期提交 + 最近 3 条交接记忆 + 已生效技术决策 + 真实阻塞项 + 3 条 AI 协作约定」（带字符/token 预算估算与展开预览），直接粘贴给任意新会话/新模型即可 10 秒无缝接续；同时附带 3 枚紧凑 AI 口令复制胶囊。
  - **「项目记忆时间线」与即时正反馈**：左侧按时间倒序汇总所有交接记忆（扫描 `.project-memory/handoffs/**/*.json`）、技术决策（ADR）与核心文档，支持一键按分类筛选；右侧「随手记一条」只需填 1–2 行（支持「✨ 读取当前 Git 改动帮我写」，次要字段自动推导并隐藏），点击保存后新记录立刻高亮出现在左侧时间线顶部并实时刷新上方 AI 接力包。
  - **「让 AI 自己记（免手动）」**：新增安全、幂等、非破坏性动作 `inject-agent-rules`（仅允许白名单根目录 `AGENTS.md` / `CLAUDE.md`，经 `ensure_inside_repo` + `record_lock` + `atomic_replace` 追加 3 条自动记忆约定，已配置时严格零修改）。
  - **全局快捷检索增强**：顶部搜索框支持按 `/` 键聚焦，并在文档/ADR 检索之外一并命中本地交接记忆。
- **新增只读 CLI 命令 `project-memory relay` 与服务端点 `GET /api/context-pack`**：
  - `project-memory relay --repo . [--format markdown|json] [--max-chars 3600] [--output PATH]` 零 API Key 实时派生可粘贴 Markdown/JSON 接力包；`dashboard_data()` 新增 `handoffs`、`memory_timeline`、`context_pack`、`agent_rules_snippet` 四个只读派生字段。
- **安全边界不变**：所有 `v1.5.0` 回环/Host/Origin/`Sec-Fetch-Site`/随机 `X-PM-Write-Token` 防护及三大不可逾越治理红线（严禁私钥审批、严禁跳过隔离测试、严禁直标 Goal `achieved` 或 Defect `verified`）100% 保留。

## [1.6.0] — 2026-12-06（2026-12-06 已发布：Tag `v1.6.0`、GitHub Release 与 6 枚公开制品）

本版于 2026-12-06 通过 PR #80（head `9a3479ebe0c226b953d934cf71e80732a4c553e8`，merge `29ba12fcca8ce4eabd587a3e5debee8e2a8ff5cd`，树 `f6cfef2568ca5316062bf02db11c30c97bfe320a`，审批 `APR-27925de27cf6`，`approval-gate` run `47632530423`）在 hosted 6/6 检查全绿后并入 `dev/v1.0`；annotated tag `v1.6.0`（对象 `def1c147e4554b20f8f1d312f86347390eac3842`）指向 `29ba12fcca8ce4eabd587a3e5debee8e2a8ff5cd`，触发 `release #9`（run `47632789752`），GitHub Release id `471127582`（`published_at 2026-12-06T11:27:25Z`）公开并挂 6 枚资产及 SLSA provenance（attestation `77049384`）；制品哈希、来源证明复核与匿名下载端到端实测见 `docs/CURRENT_STATE.md`。

### 新增与体验升级

- **3 分钟零门槛新手上手体验（无需个人 API Key）**：
  - 新增只读本地 Git 上下文推导 `workbench_suggestions()`（`project_memory/workbench.py`）与实时端点 `GET /api/workbench/suggestions`：自动读取当前分支名（提取任务 ID 或回退 `daily-work`）、未提交修改文件和最近提交，拼装可直接落盘的交接草稿并提供 3 条可一键复制的中文 AI 协作提示词（开工前接续 / 干完活留痕 / 定方案起草 ADR）；在无 Git 目录中安全降级为 `workspace_default`，全程不联网、不调用外部模型或 API Key。
  - **看板与工作台大幅减负（`project_memory/dashboard.py`）**：
    - 「总览与行动」页顶部新增可折叠「🚀 3 分钟快速上手」3 步引导卡片（状态持久保存在 `localStorage`），内置一键复制 AI 提示词与一键跳至交接/决策/团队接入按钮。
    - 「工作台操作」页默认启用**新手极简模式**（只露出高频 4 项：交接、记决策、一致对账、新建文档；未初始化时自动带初始化），随时可一键切换「完整专家模式（全部 11 项）」，点击其他页面的专家快捷入口会自动展开专家模式。
    - 表单顶部只保留白话核心必填项，次要元数据（默认任务 ID、负责人、编号、Run ID 等）自动预填并折叠进 `<details class="wb-advanced">`；新增「✨ 从当前 Git 改动一键预填草稿」按钮，2 次点击即可完成日常交接。
    - 引入中文白话状态微文案映射（`FRIENDLY_STATUS_MAP` / `friendlyStatus`），列表与卡片状态徽标优先显示可读中文并把原始英文状态码保留在悬停 `title` 中供专业排查。
- **README 首页瘦身重排（零信息丢失）**：
  - 将 `README.md` 首屏重构为「一句话定位 → 3 分钟安装包+可视化工作台+3 句 AI 提示词 → 3 阶段渐进使用路径 → 老仓库 `overlay` 接入 → 能力边界与文档导航」；将 27 个主命令完整速查、高规范独立验证、密码学签名审批与分支保护历史快照有序收纳入 4 组 `<details>` 按需展开区块，保留全部既有测试锚点与文档链接。
- **文档与测试同步**：更新 `project_memory/experience.py`（`guide`  starter 推荐工作台）、`tests/test_dashboard_and_search.py`（覆盖本地 Git/非 Git 建议推导、只读/可写服务端 `/api/workbench/suggestions` 与新手界面标记）、`docs/CURRENT_STATE.md`、`docs/OPERATIONS.zh-CN.md` 与 Skill 文档/镜像。

## [1.5.0] — 2026-12-06（2026-12-06 已发布：Tag `v1.5.0`、GitHub Release 与 6 枚公开制品）

本版于 2026-12-06 通过 PR #79（head `821a8e6e63763f2e3ca563f952d9a431130b7d85`，merge `acdb60c7a158c84adcbf49b464b8849c4f1f0043`，树 `145a73c46b57c8896f6981d1e87e51b5c7095f54`，审批 `APR-6560d5334157`，`approval-gate` run `47611476147`）在 hosted 6/6 检查全绿后并入 `dev/v1.0`；annotated tag `v1.5.0`（对象 `2f9e3c0c52fc0396faf95163f7902c1498a917fe`）指向 `acdb60c7a158c84adcbf49b464b8849c4f1f0043`，触发 `release #8`（run `47611774557`），GitHub Release id `471008305` 公开并挂 6 枚资产及 SLSA provenance（attestation `77007268`）；制品哈希、来源证明复核与匿名下载端到端实测见 `docs/CURRENT_STATE.md`。

### 新增

- **可交互本地工作台（`project-memory dashboard --serve --writable`）**：
  - 在 `v1.4.0` 纯标准库本机只读看板基础上，新增 opt-in 的受控可写模式 `--writable`（需配合 `--serve`，单独使用或搭配 `--output`/`--format json` 报 `INVALID_ARGUMENTS`）；默认不传 `--writable` 时行为保持 100% 只读不变（非 `GET`/`HEAD` 仍返回 `HTTP 405 READ_ONLY_DASHBOARD`）。
  - 新增 `project_memory/workbench.py`：提供 11 项日常/初始化/对账动作的统一表单分发（`handoff`、`decision`、`new-doc`、`goal-create`、`run-start`、`run-checkpoint`、`run-finish`、`defect-update`、`init`、`sync-tooling`、`reconcile`），全部直接复用核心 CLI/API 逻辑（同一套文件锁、路径边界、schema 校验与追加式审计链）。
  - 看板界面新增「工作台操作」标签页与快捷入口：左侧分组导航、动态校验表单、实时同步生成的等效 CLI 命令（支持一键复制）、Dry-run 预览、结构化回执/错误渲染、本次会话操作记录，以及提交后自动刷新全盘 KPI 与列表；静态/只读模式下工作台自动切换为「命令构建器」。
  - **多层纵深安全防护与永久治理由红线**：
    - 写入服务端强制仅监听回环地址，并对所有请求检查 `Host` 与 `Origin` 必须匹配本机回环同端口（防 DNS Rebinding 与跨站请求，拒止 `FORBIDDEN_HOST` / `FORBIDDEN_ORIGIN`）、校验 `Sec-Fetch-Site: same-origin`（存在时）、校验内存随机 32 字节 `X-PM-Write-Token`（`INVALID_WRITE_TOKEN`）、强制 `Content-Type: application/json`（`415`）与 `64 KB` 请求体上限（`413`）；离线导出的静态 HTML 永不包含写入令牌。
    - 永久禁止高权限动作进入 Web 工作台（`approval`、`goal-transition`、`verify`、`test-run`、`goal-create` 非 `proposed` 状态及 `defect-update` 直标 `verified` 均强制返回 `HTTP 403 WORKBENCH_GOVERNANCE_BLOCKED`）：严禁私钥审批、严禁强标 `achieved`/`verified`、严禁任意 shell 执行或跳过隔离后端。
- **文档与测试同步**：在 `tests/test_dashboard_and_search.py` 新增涵盖所有请求头/令牌/边界防护与完整写入工作流的端到端自动化测试，并同步更新 `README.md`、`docs/CURRENT_STATE.md`、`docs/OPERATIONS.zh-CN.md`、`project_memory/experience.py`（`guide` 提示）及 Skill 文档。

## [1.4.0] — 2026-12-06（2026-12-06 已发布：Tag `v1.4.0`、GitHub Release 与 6 枚公开制品）

本版于 2026-12-06 通过 PR #78（head `79357ca60eb70eb50c06ce155b592cb8cede7950`，merge `22fa3f12be6a4fc33bd8b990712f30da48db32a2`，树 `d27444fa19c95eab13f29107e74ccdc5674c3304`，审批 `APR-d7dcb30f40ee`，`approval-gate` run `47602905483`）在 hosted 6/6 检查全绿后并入 `dev/v1.0`；annotated tag `v1.4.0`（对象 `91c4f1d6b8c3287769c0508b5d76edfcfa0fc965`）指向 `22fa3f12be6a4fc33bd8b990712f30da48db32a2`，触发 `release #7`（run `47603218808`），GitHub Release id `470875030` 公开并挂 6 枚资产及 SLSA provenance（attestation `76989598`）；制品哈希、来源证明复核与匿名下载端到端实测见 `docs/CURRENT_STATE.md`。

### 新增

- **零依赖只读可视化看板（`project-memory dashboard`）**：
  - 支持离线单文件 HTML 导出（`dashboard --repo . --output report.html`）与本机只读实时 Web 看板（`dashboard --repo . --serve [--host 127.0.0.1] [--port 8765] [--no-open]`）及 `--format json` 导出。
  - 看板零外部 CDN / 字体 / JS 依赖，强制仅允许回环地址（拒绝 `0.0.0.0` 等外部监听，返回 `DASHBOARD_HOST_REJECTED`），所有非 `GET`/`HEAD` 请求返回 `405 READ_ONLY_DASHBOARD`，严格 CSP 响应头与 `<script>` JSON / DOM 防 XSS 转义。
  - 提供 3×2 KPI 总览卡片、参考工程遥测风格的健康度环形仪表（入口新鲜度、自检通过率、必达判据证据覆盖率）与 20 点阵进度条、近 12 周 Git 提交与记忆事件活跃热力图、5 分区 Tab（总览与行动、目标与执行、验证/缺陷与耗时 SVG 柱状图、可交互 SVG 知识关系图与 ADR/文档筛选及 current 审计表、团队接入与一键复制只读 MCP 配置）、实时全局检索框以及深/浅色主题切换。
- **降低新人心智负担的命令分层引导（`project-memory guide` 与 `--help` 分层速查）**：
  - 新增只读 `guide [--tier all|starter|team|governance] [--format markdown|json]`，把 27 个主命令划分为「第 1 层：5 分钟轻量日常（零密钥）」「第 2 层：多人多 Agent 接力协作」「第 3 层：高规范独立验证与密码学门禁」三层并结合当前仓库状态给出可执行命令示例。
  - 优化 `project-memory --help` 顶层分层速查尾注，降低首次接触时的认知门槛。

### 改进

- **零依赖词法检索质量升级（`project_memory/graph.py`）**：
  - `terms()` 支持 `snake_case` 与 `camelCase` 标识符子词切分（同时保留原完整 token，纯小写词保持 100% 兼容）。
  - `lexical_search()` 新增标题（`2.5x`）、路径/ID（`1.6x`）字段加权与精确短语加权，并内置 12 组透明的双语工程词表扩展（如搜 `sandbox` 可召回含“隔离”/`Bubblewrap` 的文档、搜“权限”可召回含 `authentication` 的文档；扩展词权重更低且通过 `expanded_terms` 透明披露，绝不压过精确命中）。
- **文档收口**：在历史快照 `PROJECT_MEMORY_V03_EVALUATION.md` 顶部补充不改写原正文的归档横幅；在 `README.md`、`docs/CURRENT_STATE.md`、`docs/OPERATIONS.zh-CN.md` 与 Skill 参考/镜像中同步 `dashboard`、`guide`、词法检索升级及 `archive/v0.3-goal-memory` 分支归档事实。

## [1.3.1] — 2026-12-05（2026-12-06 已发布：Tag `v1.3.1`、GitHub Release 与 6 枚公开制品）

本版于 2026-12-05（UTC）通过 PR #76（head `beeacf7b4b4586e698e064eb59bf5177bd4eaad0`，merge `e3c77441f273bab07ae9539a469f54820d9f49ce`，审批 `APR-d9b3e79bc959`，`approval-gate` run `47541243792`）在 hosted 双平台 CI 矩阵、跨平台打包与审计全绿后并入 `dev/v1.0`；annotated tag `v1.3.1`（对象 `b94f40329139633494cb88e2900a763db8b18bfb`）指向 `e3c77441f273bab07ae9539a469f54820d9f49ce`，触发 release run `47541575702`，GitHub Release id `470797655`（`Latest`）于 `2026-12-06T01:21:15Z` 公开并挂 6 枚资产及 SLSA provenance（attestation `76862958`）；制品哈希、来源证明复核与无凭据匿名下载/端到端实测逐条记在 `docs/CURRENT_STATE.md`。

### 新增

- 为仓库与分发产物补充 MIT 许可证：新增根目录 [`LICENSE`](LICENSE)，同步更新 `MANIFEST.in` 与 `pyproject.toml`（`license = { file = "LICENSE" }`），并在 `tests/test_packaging.py` 及 `.github/workflows/test.yml` 的 `packaging` 双平台作业中校验 `wheel` 与 `sdist` 均打包包含 `LICENSE`。
- 优化团队首次接入与自检体验：
  - `init` 在 `.project-memory/templates/` 自动生成不覆盖的 `AGENTS.snippet.md`（可并入项目根目录 `AGENTS.md` / `CLAUDE.md` 的协作规则片段）与只读 `mcp-config.json`（标准 `mcpServers` 客户端配置模板），在 `init_report` 返回 `onboarding` 结构化信息，并在 `overlay` 模式与未配置根目录 Agent 指南时给出对应人工接入提示。
  - `doctor` 新增 `skill_install`（只读检测 `.agents` / `.claude` Skill 副本是否缺失、同步或发生本地漂移，从不覆盖用户定制）、`trusted_isolation`（按主机环境快速提示 WSL2 / Linux Bubblewrap / macOS fail-closed 边界）与 `trust_anchors`（汇总三角色外部信任锚就绪情况）三项诊断，在 `onboarding` 与 Markdown「## 团队与 Agent 接入引导」小节直接输出适配当前环境（原生启动器或 `-I -P` 隔离回退）的只读 MCP 客户端配置 JSON 与团队接入建议。

### 文档与发布准备

- 发布后按当前源码（25 个 CLI 主命令、只读 MCP、WSL2/Bubblewrap/无 Git/macOS 边界）对齐 `README.md`、`docs/CURRENT_STATE.md`、`docs/OPERATIONS.zh-CN.md`、`docs/ARCHITECTURE.zh-CN.md`、`docs/TUTORIAL.zh-CN.md` 与 `CHANGELOG.md`，并补齐 `v1.3.0` 公开 Release 事实与托管 CI 证据。
- 更新 `docs/TUTORIAL.zh-CN.md`、Skill 参考文档与回归测试，勾除「尚无 LICENSE」待办并补充 `init` / `doctor` 团队接入引导契约。

## [1.3.0] — 2026-12-05（已发布：Tag `v1.3.0`、GitHub Release 与 6 枚公开制品）

本版把自 `v1.2.1` 以来进入 `dev/v1.0` 的 `1.3.0` 验证与收尾体系、只读产品入口、跨平台打包/初始化字节级一致性、磁盘严格幂等与全链路原子持久化，以及高危缺陷复验闭环（`F-130-12`）打包发布。主线功能合并提交（`cc39b986af6ecc9972cd9a6f598ad69ce13f0821`，PR #73）与发版前 `CHANGELOG` 落版提交（`1f0994f7643f164641f9d2a8db77e542731e6681`，PR #74）均在 GitHub hosted 双平台 CI 矩阵、跨平台打包与签名审批门禁（Policy `#23924`）全量通过后并入主线；annotated tag `v1.3.0`（对象 `adf6a5f6bee375219e2daf35af6890c723154696`）指向 `1f0994f7643f164641f9d2a8db77e542731e6681`，触发 release run `47518185603`，GitHub Release id `470364173` 于 `2026-12-05T13:54:54Z` 公开并挂 6 枚资产及 SLSA provenance（attestation `76812667`）；制品哈希、来源证明复核与无凭据匿名下载/端到端实测逐条记在 `docs/CURRENT_STATE.md`。

### 新增

- `verify --covers` 支持使用单份收据逐项填写覆盖说明。待复核验证会出现在 `status`，方便维护者按提交和任务查看。
- `verification review` 为维护者汇总指定验证的提交、摘要、判据覆盖、收据来源和复核阻塞项。
- `execution-attestation request` 和 `attach` 为已生成的隔离收据接入仓库外签名。签名独立保存，已有收据及验证摘要保持一致。
- `verification request` 与 `attach` 支持对必达标准逐项确认，导入受保护的覆盖复核签名后可用于目标评估。
- `verification export` 与 `import` 将待复核草稿、Goal 判据、两份执行记录和关联收据交给同一提交的新检出，支持重复导入和冲突检查。
- `verification export-result` 与 `import-result` 把覆盖复核和执行来源签名回传给持有原草稿的工作区。`goal evidence --all-confirmed` 一次登记签名确认的全部必达标准。
- `verification preflight` 检查执行者的隔离后端或复核者的公钥与签名往返。`verification probe-request` 生成绑定当前提交和公钥的限时探测请求。
- 可为执行来源配置独立受保护公钥。角色预检分别校验执行与复核签名，独立模式下由审批公钥校验人类执行例外。
- `receipt export` 与 `import` 支持跨检出目录移交收据、日志、快照和已有的来源签名，并核对仓库身份和证据摘要。
- `test-run --trusted` 支持通过 Bubblewrap 在 Linux 本机生成可移交、可签名的隔离收据。Windows 和 WSL2 保留原有后端。
- 新快照在不同操作系统使用相同的路径顺序和摘要算法。旧版 Windows 与 POSIX 收据仍可按原摘要校验。
- `doctor` 为已有 `docs/` 或 `doc/` 的仓库提供 overlay 接入命令。首次接入可通过 `--entry-doc` 绑定入口 Markdown，缺失时生成待核查草稿。
- `test-run` 收据记录改动到验证耗时与 monotonic 命令执行时长；默认以被验证提交的 committer timestamp 为起点，也可用 `--changed-at` 显式指定。新增只读 `timing report`，汇总 JSON/Markdown 耗时指标并分流旧格式与无效收据。
- 新增只读 `status` 与 `doctor`：从 canonical 记录派生一屏阻塞、下一步、入口新鲜度、验证效率和接入自检，不建立第二份事实，也不自动修复或执行测试。
- 新增可选 `--response-profile compact` 与 `--json-errors`，为 Agent 提供明确标注的有损输出预算和结构化错误恢复信息；默认 `full` 与既有人类错误格式保持不变。
- 新增可选 stdio MCP 适配器 `mcp`，只开放状态、词法检索和验证耗时三个只读工具，不提供写入、命令执行、审批或合并能力。
- `finish --verification` 支持读取签名验证、执行收据和 Goal 证据生成收尾报告。维护者可以使用 `--scope local` 检查本地试点，PR 收尾还会核对同一仓库、同一提交的实时合并记录、CI 和提交审批。

### 修复

- 重复运行 `init` 沿用现有文档布局，补装工具与 Skill 时保留配置和入口。Windows PowerShell 快速开始和 `doctor` 恢复命令支持原生启动器。
- 跨会话接续优先读取本次执行的最新检查点，并按实际恢复资料核对 Git 提交。
- Windows 构建的 wheel 与 sdist 保留 POSIX 启动器的执行权限。Windows 深目录中的提交快照支持长路径，WSL 内隔离执行使用当前发行版的本地路径。
- `status` 将历史批准目标和实际待安排执行的目标分别显示。发布构建在生成来源证明前核对 wheel、sdist 与版本 tag。
- 仓库跟踪验证审计账本时，新验证仍会进入待复核队列。验证写入账本产生的变化不再导致该验证立即过期；其他受 Git 跟踪的改动仍会触发过期检查。
- 状态、耗时与 MCP 读取在 Windows GBK stdin、目录联接或配置文件链接越界、畸形记录、极端数值、Git 缺失和时区排序场景下失败关闭或保持服务可用；MCP 单个请求异常不再终止服务；入口核查日期只接受完整 `YYYY-MM-DD`，避免把带时间的非法值误判为新鲜。
- 产品与 Agent 契约收口：MCP 工具错误保留结构化 `PMError`，检索条数限制不再截掉条内证据，耗时 `limit` 只限制最近记录而不截断 `by_command`、`invalid` 与汇总；blocked Goal 的恢复动作、详情上限和总数保持一致，展示上限挤出活跃目标时 Markdown 明确提示；离线恢复命令改用当前解释器绝对路径与隔离式 vendored 启动，不再依赖裸 `python` 或 `PYTHONPATH`，vendored 自我同步改为切换新分发目录的提示；`sync-tooling` 拒绝源目录与目标目录相同。
- 首次使用与恢复路径：恢复动作固定指向请求的绝对仓库路径并优先复用原生启动器，含空格路径与从其他目录执行已实测；不再建议 `git add .`，区分 Git 缺失和无 HEAD；`--json-errors` 同时覆盖参数错误（`INVALID_ARGUMENTS`），状态非法 `limit` 给出 `INVALID_LIMIT`；批准目标和入口核查提示消除歧义，文档与初始化生成的 CI 统一使用受信启动器或隔离加载；Git 恢复命令固定目标仓库，Skill 的 `pm.sh` 忽略宿主 `PYTHONPATH`，错误退出码与教程目录顺序已和真实行为对齐。
- `test-run` 在收据写出后返回被验证命令的真实退出码；sdist 补齐 `.agents` Skill 镜像，解包后的镜像一致性与安装冒烟不再因漏打包失败。
- 目标证据与跨平台收口：`goal evidence --kind test` 拒绝 `.pytest_cache/`、`.project-memory/cache/`、`__pycache__` 等临时缓存路径（`EPHEMERAL_EVIDENCE_PATH`），避免跨工作树或干净检出无法复核；`reconcile` 新增 `goal_invalid_evidence`（medium）显式暴露缺失或失效的 Goal 证据而不删除历史；Skill 辅助脚本 `pm.sh` 改用纯 POSIX 内建路径解析并在 `.gitattributes` 固定 LF 行尾，修复 Windows PowerShell 调起 Git `sh.exe` 时缺少 `dirname`/`basename` 及 CRLF 破坏 POSIX 解释器的问题；`audit` 日期解析与 `status`/`doctor` 对齐为严格 `YYYY-MM-DD`；`test-run` 模式拒绝接入 `--json-errors`（`TEST_RUN_MODE_REQUIRED` / `TEST_RUN_MODE_CONFLICT`，保持 exit 3）；执行收据持久化改用 `atomic_replace`；`status` 隔离提示同步覆盖 WSL2 与 Linux Bubblewrap；`GitHubReader` `User-Agent` 对齐当前包版本；同步更新架构与操作手册中滞后于 `1.3.0` 的描述。
- 跨平台字节级交付与严格幂等：`init` 与 `sync-tooling` 改用原始字节复制/比对并支持 `atomic_replace` 字节写入，彻底修复 Windows `init` 把 `pm.sh` 改写为 CRLF 破坏目标仓库 POSIX 执行的问题；`setup.py` 与 `test.yml` 打包检查为 wheel/sdist 中的 `pm.sh` 固定 LF 校验与 `0o755` 可执行位；`goal evidence` 重复登记相同证据开启 `skip_unchanged=True` 并返回 `added` 布尔值，确保磁盘字节严格幂等；`execution.py` 快照清单与执行日志补齐 `atomic_replace` 原子写入；`doctor` 与 `sync-tooling` 显式检测并提示 `.project-memory/tooling` 被 `.gitignore` 忽略，避免向被忽略目录误推同步写入；`status` Markdown 在目标数超过 `--limit` 时显式提示未展开目标数量。
- 高危缺陷修复复验闭环：`verify --resolves-defect` 将待消缺 ID 写入验证记录并纳入待签载荷；`verification review`/`export`/`request` 对本条 pass 复验已覆盖的 `fixed` 高危缺陷（且 `fixed_in_sha` 在目标提交历史中）不再死锁报 `OPEN_HIGH_DEFECTS`（`open` 或未覆盖缺陷仍严格阻断）；复核签名经受保护信任锚校验通过后，`verification attach` 与 `verification import-result` 自动将对应 `fixed` 缺陷升级为 `verified` 并绑定 `verified_by`（未签名草稿仍严格保持 `fixed`）。

## [1.2.1] — 2026-11-10（已发布：Tag `v1.2.1`、GitHub Release 与 6 枚公开制品）

本版把 `v1.2.0` 之后进入 `dev/v1.0` 的治理收口、发布后文档对齐与受信启动器修复打包发布。核心是**已公开的 `v1.2.0` 制品在 Windows 默认 PATH 下会静默失败**：`bin/project-memory` 选中 Microsoft Store 占位别名时无任何输出地退出 49，而 README 正是让用户走这个入口。`v1.2.0` 的 tag 与 6 枚制品不移动、不重发，修复随本版发布。发布事实：annotated tag `v1.2.1`（对象 `4ab9b13f9c89cf9c565940ba7382f8f02cfa4cc1`）指向合并提交 `42d1ac9d7265a91fd0f1c68ccf0677ae0481fb48`，触发 release run `42938393414`，GitHub Release id 441130082 于 2026-11-11T01:27:42Z 公开，挂 6 枚资产；制品哈希、来源证明复核与端到端实测逐条记在 `docs/CURRENT_STATE.md`。抬头日期 `2026-11-10` 是发布内容合入主线之日，打 tag 与公开 Release 在 2026-11-11。

### 变更

- 治理收口（所有者 2026-11-09 会话授权 Agent 代为执行 M5/M6）：8 篇 ADR 由 `proposed` 改为 `accepted`，补 `approved_by`（所有者邮箱）与 `approved_at`；7 个 Goal 由 `proposed` 改为 `approved`，工具在记录里标注 `approval_authority: claimed_unverified`——批准是声明，不是经独立核验的人工审查。`docs/decisions/README.md` 补一条规则：所有者可以用明确指令授权 Agent 代为落盘，此时 ADR 正文与变更 PR 必须写明授权来源、批准人和证据位置。
- Goal 与 ADR 建立关联：G-B0→ADR-0001、G-B1→ADR-0002、G-B2→ADR-0003、G-B3→ADR-0004、G-B4→ADR-0007、G-B5A→ADR-0005、G-B5B→ADR-0006。ADR-0008（信任锚生命周期）没有对应 Goal，对账保留 1 条 `accepted_adr_unlinked`（low），不为清零而硬关联。
- 执行与验证记录未回填：`.project-memory/handoffs/` 的 1.1 记录只覆盖 B0/B1/B2、状态均为 `reported_unverified`，改写成 1.2 执行记录会凭空产生时间戳与来源；对账因此有 7 条 `goal_without_runs`（medium），这是准确反映当前状态。
- `.project-memory/audit/verification_attempts.jsonl` 随本次状态转换首次入库：7 条带 `prev_hash` 链的 applied 转换记录，可离线复核顺序与内容。
- `docs/CURRENT_STATE.md` 的平台事实改为逐条自带核查日期，不再用一句「下列远端事实的核查日期是 …」统一刷新——发布事实锚在 tag 上、不随主线合并移动，而保护配置随时可改，两者新鲜度不同。
- 版本号推进到 `1.2.1`，唯一来源仍是 `project_memory/__init__.py` 的 `__version__`，`pyproject.toml` 保持 `dynamic`。
- 残留裁决（所有者 2026-11-10 会话把三项待决交 Agent 判断并执行）：① accepted ADR 正文里的引用提示**豁免不改**——12 处同名歧义、ADR-0005 的仓外运行时定位、ADR-0002/0007 的证据文件名都是启发式按裸文件名匹配的产物，不是内容错误，而改 accepted 正文需要人工批准，为清零改写历史违反门禁原则；裁决与理由记进 `docs/CURRENT_STATE.md` 的已知限制，计数保持非零。② 7 个 Goal **停在 `approved`，不转 `active`、不标 `achieved`**：它们描述的安全性质已随 PR #61–#65 交付，转 `active` 会谎称工作刚开始，达成又需要 criterion 证据映射＋独立验证＋人工批准，三者都不存在；补记历史执行等于凭空产生时间戳与来源，因此 7 条 `goal_without_runs` 保留为准确反映。③ ADR-0008 继续不硬关联 Goal，保留 1 条 `accepted_adr_unlinked`（low）。
- `README.md` 追加 2026-11-10 增量：保护 JSON 里 `required_pull_request_reviews` 这个键**缺失**，不是值为 `null`。2026-11-02 快照与 2026-11-09 增量按追加式历史原样保留，由新增量更正口径，结论（GitHub 不强制人类批准）不变。
- `docs/CURRENT_STATE.md` 的 `last_verified_at` 退回 `2026-11-08`：上一轮把它跟着 Agent 的实测日推到 2026-11-10，与本文变更记录里「所有测量均为 Agent 执行，`last_verified_at` 保留人工核查日期、不由 Agent 自行推进」自相矛盾。`updated_at` 照常前进，两个字段语义不同。

### 修复

- 受信启动器在候选解释器跑不起来时不再静默失败。`bin/project-memory` 原来用 `exec`、`bin/project-memory.cmd` 原来直接透传 `%ERRORLEVEL%`，选中 Windows 的 Microsoft Store 占位别名（`WindowsApps/python3`、`WindowsApps/python.exe`）时会**无任何输出**地退出 49 或 9009，看起来像命令不存在，而 README 正是让用户走这个入口。现在两个包装器都先运行候选、仅在其失败时再探测它能否启动，不可启动则 exit 3 并在 stderr 指明候选路径与 `PROJECT_MEMORY_PYTHON`；CLI 自身的非零退出码原样透传，不触发这条诊断。解释器选择顺序与 `-I -P` + 绝对路径启动脚本的信任模型不变（ADR-0005），成功路径不增加额外进程。
- Windows 批处理改用 `call` 调用候选解释器：不加 `call` 时调用 `.bat`/`.cmd` 形式的 shim（如 pyenv-win）会一去不返，包装器后面的诊断与退出码处理根本不执行。回归测试用一个 exit 49 且无输出的桩解释器覆盖两种包装器，并断言 CLI 合法失败（exit 2）不会被误报成解释器问题；在基线包装器上做过负对照——基线返回 49 且 stdout/stderr 全空，修复版返回 3 并给出诊断。
- `docs/CURRENT_STATE.md` 的三处事实漂移：PR #59 仍写着「仍开着、由另一会话负责，是否关闭由所有者决定」，实际已于 2026-11-09T07:17:44Z 经所有者授权关闭并附逐文件取代证明（head 仍 `64ce582`、分支保留）；分支保护写着 `required_pull_request_reviews` 仍是 `null`，2026-11-10 实测该键在保护 JSON 中**缺失**；补记 PR #66（head `dc73812`、merge `84ba949`）与 PR #67（head `d124b1b`、merge `7ff489b`、审批 `APR-b57557f6a987`，合并树与被批准 head 树逐字节相同）。
- 文档引用写全：`docs/ARCHITECTURE.zh-CN.md` 的 `graph.json` 改为 `.project-memory/cache/graph.json` 并注明由 `graph` 生成、被 `.gitignore` 排除；`docs/OPERATIONS.zh-CN.md` 的 `authority.py` 改为 `project_memory/authority.py`，并补包装器对不可运行解释器的新行为。其余审计发现逐条分诊后**保留**：Release 资产名（`attestation.json`、`BUILD-INFO.json`）不是仓库路径，教程里的 `task.json` 是「新建」指令、`.project-memory/handoffs/demo-001/run-01.json` 是命令输出，`.project-memory/audit/head.json` 与 `migration.json` 是运行时产物；accepted ADR 正文一律不改，其中的同名歧义与坏链作为已知残留交所有者决定。

## [1.2.0] — 2026-11-09（已发布：Tag `v1.2.0`、GitHub Release 与 6 枚公开制品）

本版汇总自 `v1.1.0` 以来进入 `dev/v1.0` 的全部改动，核心是把「装得起但用不了」关掉：普通 `pip install` 之后 `init` 可用，跨进程记录锁与写入前仓库边界进入主线。发布提交 `7d4ae59d7dd92bd89ed766acf8a734e8c162dd2a`（tree `ae74fac640f82ffd56cc3959ad73d6e80a176a11`），Release id 438757506，构建 run `42563896275`。制品只在该 Release，**不在 PyPI 上**。发布事实与制品 SHA-256 见 `docs/CURRENT_STATE.md`。

### 修复

- `build_graph` 遇到 frontmatter 损坏的文档不再整体崩溃，改为跳过并在结果的 `skipped` 中报告路径与原因（合并 `34618ba`，PR #61）。
- `init` 在 Skill 资源目录缺失时显式报错并指引用 editable 安装，不再静默产出半成品工作区（合并 `34618ba`，PR #61）。
- 版本号只有一个来源：`project_memory/__init__.py` 的 `__version__` 修正为 `1.1.0`，`pyproject.toml` 改用 `dynamic = ["version"]` + `[tool.setuptools.dynamic] attr = "project_memory.__version__"`。这是影响已发行制品的真实缺陷——`v1.1.0` 那一份里包元数据写 `1.1.0`、`__version__` 仍是 `1.0.0`，而 `evidence.py` 把 `__version__` 写进签名证据清单的 `generator.version`，清单因此自报错误版本（PR #64）。
- `search` 的输出补上 `skipped` 字段并写进 caveat：frontmatter 解析失败的文档没建节点、也不参与检索，调用方必须看得见。`knowledge-graph` 与 `search-results` 两个 schema 和字段契约同步声明该字段（PR #64）。
- CI 的 openssl 门禁不再静默放行：runner 上探测不到 openssl 时步骤 `exit 1`。原写法只打印一行 “SKIPPED (not passed)” 后成功退出，与 README「发布和 CI 必须让缺 openssl 直接失败」的口径矛盾。2026-11-08 从两个 hosted runner 的 job 日志核实当前都有 openssl（ubuntu 3.5.5、windows 3.5.9），所以该分支在现有镜像上不会触发；将来镜像去掉 openssl 时门禁会变红，而不是假装通过（PR #64）。
- `test-run` 的子进程环境把 `PROJECT_MEMORY_APPROVAL_ANCHOR` 及其 `_JSON` 变体也当作凭据类变量剥离并拒绝注入；此前名单只覆盖 `PROJECT_MEMORY_TRUST_ANCHOR`（PR #64）。
- 跨进程记录丢更新：`coordination._mutate` 的乐观 revision 循环、审计账本追加与迁移此前都是「读全部 → 改 → 写全部」，两个进程同时写同一记录会丢掉一方的更新。现在统一走 `common.record_lock`：锁文件按 `sha256(normcase(realpath))[:16]` 命名放在 `.project-memory/cache/locks/`，POSIX 用 `fcntl.flock`、Windows 用 `msvcrt.locking`，线程内可重入，10 秒超时后失败而不是无限等待；锁文件永不删除，避免「删锁即解锁」的竞态（PR #65，cherry-pick `fa3bb38`、`8a44914`）。
- 移植过来的锁在 POSIX `fork` 下互斥失效：子进程继承父进程的 `_lock_holds` 线程局部可重入计数，于是直接走可重入分支、根本不抢锁（CI ubuntu 实测探针报 `acquired=True`，本该超时）；同时继承的锁描述符会让 `flock` 在父进程被杀且没解锁之后继续存活，因为 flock 挂在 open file description 上，只有引用它的描述符全部关闭才消失。新增 `_after_fork_child` 并用 `os.register_at_fork(after_in_child=...)` 注册：在子进程里关掉继承的描述符、清空登记与可重入计数，父进程自己的持有不受影响。这是 Windows 单平台测试看不到的缺陷——Windows 的 `multiprocessing` 用 spawn，线程局部状态天然是新的（PR #65）。
- 写入前的仓库边界：`normalize_repo_relative` / `ensure_inside_repo` 在任何写入之前做词法拼接、逐级已存在父目录与 realpath 三重检查，Windows junction/reparse point（tag `0xA0000003`）按链接处理，不再允许绝对路径、盘符、`..` 或链接把写入目标带出 `--repo`（PR #65，cherry-pick `47ef9d8`）。
- 普通 `pip install` 之后 `init` 必然失败：wheel 里没有 `skill/`，而 bootstrap 只查仓库根的 `skill/project-memory`，所以此前 README 只能写「只支持 editable 安装」。新增 `setup.py` 的 `build_py` 钩子把同一棵 canonical `skill/` 复制进 `project_memory/_skill/`，`resolve_skill_source` 优先仓库树、回退包内副本；构建时源树缺失则 `SystemExit`，不产出装得起却 `init` 不了的 wheel（PR #65）。
- sdist 清单漏目录：`python -m build` 先产 sdist 再从 sdist 构建 wheel，而第一版 `MANIFEST.in` 没有 `examples/`，`ProjectMemoryTest.setUp` 要读 `examples/issue-325.json`，从解压的 sdist 跑测试实测 75 failed / 367 passed。补齐后同一套测试在 sdist 里 442 passed / 3 skipped；CI 的 `packaging` 作业现在真的解压 sdist 跑全量 pytest，用行为而不是清单字符串证明完整性（PR #65）。
- `init` 生成的 `.project-memory/.gitignore` 补 `approvals/`：`approval attach` 写出的本地记录是发布到 `approvals` 分支前的暂存，不该弄脏工作区（PR #65）。

### 变更

- CI 测试矩阵从单一 `windows-latest` 扩展为 `ubuntu-latest` + `windows-latest`（`fail-fast: false`），关闭 Linux/`fcntl` 路径从未被门禁覆盖的空白；必需状态检查上下文随之改为 `pytest (ubuntu-latest)`、`pytest (windows-latest)`、`approval`（合并 `34618ba`，PR #61）。
- 审批信任锚轮换为 `ANCHOR-PROD-20261108`，`ANCHOR-S3-EXERCISE-20261031` 进入 `revoked_anchor_ids`；CI secret 已同步。PR #61、#62 是首批经真实签名审批合并的 PR。
- CLI 新增 `--version`，打印 `project-memory <__version__>`，用于确认装的是哪一份（PR #64）。
- `init --profile full` 生成的架构总览占位稿改为 `status: "draft"`：未核实内容的骨架不能自称 current 知识，提升为 `current` 仍由人做。init 报告在 `.project-memory/tooling` 被仓库忽略规则排除时新增一条 manual action，说明生成的审计工作流取不到这份副本；生成的工作流模板把 `actions/checkout` 固定到 `v4.4.0`（与本仓 CI 同一提交）并加上 `persist-credentials: false`（PR #64）。
- 文档口径：`docs/ARCHITECTURE.zh-CN.md`、`docs/OPERATIONS.zh-CN.md`、`docs/TUTORIAL.zh-CN.md` 补齐 frontmatter（显式 `status: current` 与 `last_verified_at`），`docs/TEST_REPORT.md` 按正文自述标成 `kind: evidence` + `status: historical`，因此不再计入 `--scope current`；`docs/decisions/README.md` 补全 8 篇 ADR 的索引表；README 修正「tag 触发路径要等第一个 `v*` tag 才算实测」的旧口径，并补 `--version`、知识索引与 ADR 索引导航。补齐后 `audit --scope current` 实测 high 0 / medium 17 / low 19（14 篇当前文档；此前为 0 / 18 / 25，15 篇）（PR #64）。
- Skill：`SKILL.md` 的 CLI 自检步骤补 `--version` 与 Windows 解释器说明（Git Bash 要先设 `PYTHONUTF8=1`，`python3` 可能是 Store 占位别名）；仓库内已安装的 `.agents/skills/project-memory/` 同步为逐字节一致（PR #64）。
- 版本号推进到 `1.2.0`，唯一来源仍是 `project_memory/__init__.py` 的 `__version__`，`pyproject.toml` 保持 `dynamic`（PR #65）。
- 启动口径改为启动器优先：pip 安装后用原生 `project-memory`；`PYTHONPATH=.project-memory/tooling python3 -m project_memory` 只适用于没有 pip 安装本项目的解释器（CI、离线）。两者混用会让 `sys.path` 上出现两份同名包，触发 ADR-0005 的防篡改守卫并 exit 3——那是设计行为，不是故障。README 与 `SKILL.md` 同步，`.agents` 副本逐字节一致（PR #65）。
- README 修掉与 PR #64 矛盾的 openssl 口径：第二道门槛先探测 openssl，探测不到就 `exit 1` 直接失败，不再写「打印跳过」（PR #65）。
- `docs/OPERATIONS.zh-CN.md` 的发布构建节补构建输入说明：`MANIFEST.in` 为什么是承重墙、必须覆盖哪些目录、`setup.py` 钩子与 `resolve_skill_source` 的分工，以及漏料会在 `packaging` 作业变红而不是等用户安装后才报错（PR #65）。
- `.gitignore` 补 `build/`、`dist/`、`*.egg-info/`，构建产物不再弄脏工作区（PR #65）。
- 分支保护必需状态检查由三个增至五个，新增 `packaging (ubuntu-latest)` 与 `packaging (windows-latest)`；`strict=true`、`enforce_admins=true` 不变。理由是 v1.2.0 的核心承诺就是「普通 pip 安装可用」，打包不设为必需，将来一个 PR 仍可能带着坏 wheel 进主线。这是所有者把治理配置交 Agent 判断后做的决定（2026-11-09；属平台侧配置，不在 tag 的树里）。**未**启用 GitHub 原生 `required_pull_request_reviews`，也未建真实 CODEOWNERS：那会让所有者每个 PR 都必须点一次批准，与明确要求的「走签批链然后自动完成」冲突；目前人工批准由仓库外私钥签名的审批记录承载，是否改为 GitHub 原生强制由所有者决定。

### 新增

- 仓库自接入：`init` 补齐 `.agents/skills` 安装、`docs/INDEX.md`、PR/Issue 模板、CODEOWNERS 示例，以及 `项目记忆审计` 工作流（跑本仓自身源码，`--fail-on high`，非必需检查）；`docs/CURRENT_STATE.md` 刷新到实测事实（合并 `b2c9e79`，PR #62）。
- CI 新增 `packaging` 作业（ubuntu + windows，`fail-fast: false`；引入时为非必需检查，2026-11-09 起升为必需，见「变更」节）：`python -m build` → 断言 wheel 内含 `project_memory/_skill/project-memory/SKILL.md` → 干净 venv `--no-index` 装 wheel → 对新 git 仓库跑 `init --install both` → 用原生启动器跑 `audit --scope current --fail-on high` 与 `search`；ubuntu 上再解压 sdist 跑全量 pytest。venv 步骤先离开检出目录，否则 cwd 里的源码包会与 site-packages 副本同名并触发 B5A 守卫（PR #65）。
- 新增 `setup.py` 与 `MANIFEST.in` 两个构建输入，wheel 与 sdist 都自带 Skill 资源（PR #65）。

### 测试

- 新增回归固定：含冒号的任务 ID 走 `path_component` 净化、净化后同名冲突失败关闭（该行为自 `v1.1.0` 即存在，`common.py` 的 `path_component`，本轮只补测试，不是修复）；图谱坏 frontmatter 与 init 缺 Skill 资源两项均先在基线上做过负对照（合并 `34618ba`，PR #61）。
- PR #64 新增并全部做过基线负对照（改动前失败、改动后通过）：版本单一来源三项结构断言与 `--version` 输出、`search` 暴露 `skipped`、审批锚环境变量被过滤、init 生成的架构稿为 draft、生成工作流的 checkout 固定与 `persist-credentials`、tooling 被忽略时的 manual action、CI openssl 步骤 `exit 1`。
- PR #65 移植 `tests/test_record_lock_race.py` 与 `tests/test_repo_boundary.py`（632 行，与 PR #59 head 逐字节一致），用真实 `multiprocessing.Process` 竞争、Barrier 放在临界区内。负对照：保留新的 `common.py`（helper 存在）、只回退三个调用点文件，19 项行为断言在基线失败。第一版负对照只产生 ImportError，不构成行为证明，已废弃重做。
- fork 继承缺陷的负对照在 Linux 上真跑过，不靠推断：WSL Ubuntu（Python 3.14.4、git 2.53.0）里两份副本只差注册那两行——诱饵把 `os.register_at_fork` 的注册删掉，其余逐字节相同。把启动方式强制成 `fork` 后，修复版 10 项全通过，诱饵版 2 项失败，其中一项正是 CI ubuntu 上那条 `assertFalse(outcome['acquired'])` → `AssertionError: True is not false`。新增的 `test_forked_child_inherits_neither_the_hold_nor_the_descriptor` 直接用 `os.fork()`，因此不受 `multiprocessing` 默认启动方式影响：Python 3.14 的 Linux 默认已改成 `forkserver`（实测），同一条诱饵在默认方式下只失败 1 项，强制 `fork` 后失败 2 项；CI 用的是 Python 3.12，默认仍是 `fork`。该用例在没有 `fork` 的平台上 skip。
- PR #65 新增 `tests/test_packaging.py` 6 项：Skill 源解析三态（仓库树优先、包内回退、两处都缺时仍报出查找路径）、构建钩子的复制目标与 bootstrap 回退目录一致、缺源树 fail-closed、清单覆盖构建与测试所需目录；另加一项断言 `init` 生成的 gitignore 含 `approvals/`。诱饵负对照：把生成的 gitignore 模板换成不含 `approvals/` 的非空诱饵，4 failed / 142 passed，恢复后 6 项通过。诱饵脚本第一版因转义层（JSON→bash→Python）在写入前就抛错、根本没跑起来，已用 `chr(92)` 构造字面量修正。
- PR #65 端到端实测：`python -m build` exit 0（wheel 191344 B、sdist 386855 B、sdist 124 个文件）；干净 venv `--no-index` 装 wheel 后 `--version` 报 `project-memory 1.2.0`、对新 git 仓库 `init --install both` exit 0、原生启动器 `audit --scope current --fail-on high` 与 `search` 均 exit 0；仓库与解压 sdist 两处各跑全量 pytest，均 442 passed / 3 skipped / 20 subtests、exit 0（这两次在补 fork 回归之前，所以没有第 4 个 skip）。补 fork 回归后在合并提交 `7d4ae59` 上复跑两道门禁，均 442 passed / 4 skipped / 20 subtests、exit 0。
- `v1.2.0` 发布制品独立复核：从 release run `42563896275` 的 artifact 下载 6 个文件，`sha256sum -c sha256sums.txt` 四条全 OK、exit 0；`attestation.json` 的 5 个 subject sha256 摘要与下载件逐一相符；再从公开 Release 地址匿名取回 wheel 与清单，`cmp` 与 CI artifact 逐字节相同。用**这枚发布 wheel**（不是本地构建）重跑端到端：干净 venv `--no-index` 安装 → `project-memory 1.2.0` → 新 git 仓库 `init --install both` 四项产物齐全 → 启动器 `audit`（high 0 / medium 0 / low 5）与 `search`，全部 exit 0。

同期在 v0.3 线 `feat/v0.3-goal-memory` 上合并的 PR #60（merge `19a6ce6`：仓库边界、记录锁、图谱容错、init 显式失败）不在 `dev/v1.0` 历史内，其图谱与 init 两项已由 PR #61 移植，仓库边界与记录锁两项已由 PR #65 从 PR #59 cherry-pick 移植，四项至此全部进入主线并随 `v1.2.0` 发布。PR #59（分支 `fix/concurrency-and-path-boundaries`）仍然开着、由另一会话负责，本批改动不触碰它；它与主线现在构成被取代关系，是否关闭由所有者决定。**需要所有者与该会话知道：PR #59 那份锁实现仍带 POSIX `fork` 继承缺陷**，修复只落在主线（`0bbeb13`），没有回写它的分支。

## [1.1.0] — 2026-11-04（已发布：Tag `v1.1.0`、GitHub Release 与 6 枚公开制品）

本版汇总自 `v1.0.0` 以来进入 `dev/v1.0` 的全部能力：签名审批质量门禁（S3）与发布制品来源证明（S4）。功能面为新增与加固，CLI 既有入口与数据格式向后兼容。

### 新增 — 审批与 CI 质量门禁（S3）

- B-7：CI 审批门禁加固，拒绝由 PR 自身控制的验证器（合并 `77052bf`，PR #50）。
- B-8：签名审批事件，审批身份绑定仓库外信任锚（合并 `c3dea2a`，PR #49）。
- B-9：从 GitHub API 复核 PR 的 CI 结果，作为外部证据而非本地自述（合并 `999713b`，PR #47；行为文档同步 `187f49d`，PR #48）。
- B-10：默认分支启用必需状态检查 `pytest` 与 `approval`，`strict=true`、`enforce_admins=true`；`approvals` 孤儿分支承载审批记录。

### 新增 — 发布制品与来源证明（S4）

- S4-1：绑定 commit 与 tree 的签名证据清单（合并 `40d3f1d`）。
- S4-2：信任锚生命周期（ADR-0008）与 `verify` 时的仓库身份复检（合并 `9aa6af4`，PR #54）。
- S4-3：`release` 工作流构建源码归档、sdist、wheel、`sha256sums.txt`、`BUILD-INFO.json` 与 build provenance attestation；不创建 tag、不发布 Release、不读取仓库 secret（合并 `cfdd848`，PR #55）。已在 GitHub-hosted runner 上真实干跑一次（run `41324143240`）。

### 变更 — CI、可移植性与测试

- 第三方 Action 固定到不可变提交 SHA（合并 `617cdd9`，PR #44）；合入 `dev/v1.0` 的 push 同样触发门禁（合并 `87600d7`，PR #45）。
- `verify` 的输入路径按 `--repo` 解析，不再依赖当前工作目录（合并 `8510919`）。
- 负对照强化：非空诱饵目录与 `findings-file` 覆盖（合并 `165fa55`、`9075012`）。
- 7 个 ADR 补齐元数据（合并 `1eaa3f4`）；文档与实现对齐并新增试点章程（合并 `81c5531`）。

### 已知边界与发布状态（核查日期 2026-11-04）

- 发布状态：`v1.1.0` 的 annotated tag、GitHub Release（id 433549523，`published_at 2026-11-04T05:37:01Z`）与 6 枚制品已发布并公开可下载；`v1.1.0` 与 `v1.0.0` 两个 tag 都未签名，`v1.0.0` 的 Release 仍没有资产。
- `v*` tag 推送触发的发布构建已实测一次：run `41763116854` 绑定 `4918b86`，产物与 attestation 随 Release 公开、可逐件匿名复算；来源证明不等于外部采信，也不证明那个提交被独立真人复核过。
- 跨主机制品字节不可复现：`git archive` 在 `core.autocrlf=true` 的 Windows 检出与 Linux CI 上逐文件行尾不同，以 CI 构建为权威。
- `release` 工作流仍引用一个 node20 时代的 `actions/upload-artifact` 固定 SHA。GitHub 已于 2026-09-23 移除 Node20，旧 pin 被强制跑在 Node24 上并每次留一条 warning annotation；实测没有兼容性故障，本项目据此决定不再重固定、也不再扩大 Actions 维护范围。
- `audit` 是本地防篡改检测与文档一致性提示，不构成对外可采信的审计留痕；`approved_by` 仍是 `claimed_unverified`。

## [1.0.0] — 2026-10-29

### 发布门槛（R1）

- Goal 的必达判据集合为空时 fail closed：`evaluate` 返回 `satisfied=false`、`evaluation_status=insufficient_evidence`、`no_required_criteria=true`；`goal show` 仍可读并给出同一问题标记；`transition --to achieved` 被拒绝并写入 `goal_achieved_unsatisfied` 审计。
- 测试期 openssl 开关：缺失 openssl 时默认仍可 skip；设置 `PROJECT_MEMORY_REQUIRE_OPENSSL=1`（`true`/`yes` 亦可）后签名测试直接失败，发布/CI 必须开启。
- 契约同步：`docs/ARCHITECTURE.zh-CN.md` §5 的 schema 计数与说明、`verification-record.schema.json` 的 `goal_criteria_sha256` 描述、新增 `audit-ledger.schema.json`。
- 新增 `fixtures/b5b/README.md` 与 `evidence/B5B/README.md`（混合行尾、NUL 日志、校验方法；不重写历史证据）。
- 版本号改为 `1.0.0`。`v1.0.0` tag 与 GitHub Release 由发布者在人类 GO 后创建。

### B0 — 可移植仓库身份（ADR-0001，合并 `a70ad19`）

- 执行收据/快照绑定仓库身份（规范化远端 + 根提交）而不是绝对路径；同一仓库的不同 clone 可互认。

### B1 — 进程内验签（ADR-0002，合并 `15f4b3c`）

- 签名验证不再通过 PATH 查找外部 openssl；验签在进程内完成，缺失信任锚时 fail closed。

### B2 — 执行来源与内容完整性分离（ADR-0003，合并 `5a5abdd`）

- 有效签名不能包装手写收据；收据需要受保护启动器生成的执行 attestation 或已签名人工例外；仅 `locally_observed` 保持不可升级为独立验证通过。

### B3 — 判据定义摘要（ADR-0004，合并 `1930fa5`）

- `goal_criteria_sha256` 绑定判据定义（`id`/`statement`/`required`），追加证据不再使已签名验证失效；旧摘要格式在判据不变时继续接受。

### B4 — 审计链与 Goal 状态可信度（ADR-0007，合并 `85bf6a0`）

- 执行审计改为 1.3 哈希链（`seq`/`prev_hash`/`entry_hash`），`audit verify` 从 genesis 重算。
- `achieved` 需要仓库外 anchor 签名的 checkpoint（`audit/head.json`）；Agent 无签名路径。
- `goal show`/`evaluate` 输出 `effective_status`/`status_trusted`/`status_problems`，raw `status` 只作声明。

### B5A / B5A.1 — CLI 启动隔离（ADR-0005，合并 `4ad3a3b`）

- 新增原生 OS 包装器（`bin/project-memory`、`bin/project-memory.cmd`）与绝对路径启动脚本，先以 `-I -P` 隔离解释器再导入受信包；移除 pip `module:function` console script。

### B5B — `test-run` 默认拒绝未隔离执行（ADR-0006，合并 `c49a436`）

- `test-run` 必须显式选择 `--allow-local-untrusted` 或 `--trusted`；无 flag 或双 flag 均 exit 3，不产生快照/收据、不执行命令。
- `--trusted` 失败（如 WSL2 不可用）返回 `BLOCKED`，不静默回退 local。

### H1 — pytest 收集范围（合并 `3ee7afe`）

- `pyproject.toml` 的 `testpaths=["tests"]`，避免把 `evidence/` 下历史探针当作测试收集。

### 已知边界

- **B5A 裸 `-m` 入口**：`python -m project_memory` 在 `sys.path` 已被同名包占据时不提供保护；受支持入口是原生包装器或 `python -I -P -m project_memory`。
- **B5B 库层默认**：默认拒绝在 CLI `test-run` 层；库函数 `execution.run_command` 仍默认本地执行并标记 `local_untrusted`，调用方需自行选择隔离。
- **openssl 开关**：只影响测试；默认关闭时缺 openssl 会 skip，skip 不等于通过；发布/CI 必须设 `PROJECT_MEMORY_REQUIRE_OPENSSL=1`。
- **B5B 清单行尾**：`evidence/B5B/run-20261029T015035Z/sha256sums.txt` 记录的是生成时字节，含混合行尾与两个 NUL 日志；不同检出下的 `sha256sum -c` 可能失败，需逐文件按字节核对（见 `evidence/B5B/README.md`），不得重写历史证据。
- **生产 anchor**：`anchor-a` 的端到端 checkpoint 签名尚未在本仓库内验证；测试使用测试密钥并 patch `authority.load_anchor`。
- **B4 威胁边界**：本地 hash 链不能防御能重算整条链的攻击者；权威性依赖仓库外 anchor 签名。anchor 私钥被攻破后签名保证失效。

### 安装

```bash
python3 -m pip install -e .
# 或在目标仓库内安装 Skill 与工具：
python3 -m project_memory init --repo /path/to/repo --install both
```

运行时不需要 openssl 或第三方库；语义检索是可选依赖（`pip install -e '.[semantic]'`）。

### 回滚

回滚单个里程碑优先用 `git revert -m 1 <merge-commit>` 生成新的回滚提交，不要改写共享历史：

| 里程碑 | 合并提交 | 回滚后果 |
|---|---|---|
| R1 | 本分支合并提交（发布时补） | 恢复空必达可被判 satisfied、openssl 缺失可静默 skip、版本回到 0.1.0/无 CHANGELOG |
| B4 | `85bf6a0` | 失去审计链/签名 checkpoint；`achieved` 退回仅本地声明，旧代码仍能读链式 JSONL |
| B5B | `c49a436` | `test-run` 无 flag 时重新默认为本地执行（不安全），只打印警告 |
| B5A | `4ad3a3b` | 恢复按 `sys.path` 解析的入口，同名包顶替风险回归 |
| B3 | `1930fa5` | 恢复整份判据（含证据）摘要，追加证据会使旧签名失效 |
| B2 | `5a5abdd` | 恢复仅凭收据完整性放行，手写收据可被签名包装 |
| B1 | `15f4b3c` | 恢复外部 openssl 查找，PATH 可影响验签器 |
| B0 | `a70ad19` | 收据重新绑定绝对路径，跨 clone 不可用 |

回滚审计文件时：恢复到迁移前副本会使链变为 `valid_unanchored`（或验证失败），不会静默恢复信任；删除 `audit/head.json` 会立即把 `achieved` 降级为 `achieved_unverified`。
