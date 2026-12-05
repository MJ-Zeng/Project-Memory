---
id: "EVID-PILOT-FEEDBACK-2026-12"
kind: "evidence"
title: "1.3.0 试点与产品演进缺陷及改进记录"
status: "evidence"
owner: "PM-01"
updated_at: "2026-12-05"
---

# 1.3.0 试点与产品演进缺陷及改进记录

## 记录

本记录汇总 `1.3.0` 候选版（基线 `dev/v1.0` @ `6df07e4`）在跨工作树核查、Windows PowerShell 实测与隔离模拟试点中发现的问题、本轮已落地的工程修复，以及仍需真实团队试点与人工裁决的未决项。本记录属于模拟试点与工程自审阶段的反馈沉淀，**不替代 C5 所需的真实团队试点反馈与人工结论**。

| 编号 | 严重度 | 发现场景与根因 | 处理状态与修复证据 |
| --- | --- | --- | --- |
| F-130-01 | high | `goal evidence --kind test` 允许登记 `.pytest_cache/`、`.project-memory/cache/` 等临时缓存路径，导致 `G-PM-1.3-RELEASE-READINESS` 的 C3/C4 证据在其他工作树或干净检出中全部失效（`ok=false, state=invalid`），且 `reconcile` 未单列报告失效证据。 | **已修复（本轮）**：`project_memory/coordination.py` 新增 `_ephemeral_evidence_problem`（拒绝临时缓存路径，错误码 `EPHEMERAL_EVIDENCE_PATH` 并记入审计账本）；`reconcile` 新增 `goal_invalid_evidence`（medium）显式暴露历史失效证据而不删改历史；为 C3/C4 追加 `.project-memory/evidence/` 下的持久化阶段证据；见 `tests/test_evidence_portability_and_contracts.py`。 |
| F-130-02 | high | Windows 原生 PowerShell 跑全量 `pytest` 时，`test_skill_helper_*` 3 项用例因找不到 `sh` 失败；进一步用 Git 自带 `sh.exe` 实测发现 `skill/project-memory/scripts/pm.sh` 依赖外部 `dirname`/`basename` 且 `.gitattributes` 未固定 LF 行尾，导致 Windows PowerShell 调起 `pm.sh` 及跨平台 CRLF 检出在 Linux `/bin/sh`（dash）下直接语法报错。 | **已修复（本轮）**：`skill/project-memory/scripts/pm.sh`（及逐字节镜像 `.agents/skills/project-memory/scripts/pm.sh`）改用纯 POSIX 内建 `pm_dirname`/`pm_basename`，`.gitattributes` 固定两份 `pm.sh` 为 `text eol=lf`；`tests/test_product_experience.py` 跨平台定位 POSIX `sh`；WSL `/bin/sh -n` 语法直通（exit 0）与 Windows PowerShell 实测均通过。 |
| F-130-03 | medium | `test-run` 在缺少模式参数或同时传入 `--trusted` 与 `--allow-local-untrusted` 时忽略 `--json-errors`，向 stderr 输出纯文本而非结构化恢复 JSON，破坏 Agent 自动化恢复契约。 | **已修复（本轮）**：`project_memory/cli.py` 在 `--json-errors` 开启时输出 `TEST_RUN_MODE_REQUIRED` / `TEST_RUN_MODE_CONFLICT`（保持 exit 3），未开启时保留原人类可读文本。 |
| F-130-04 | medium | `knowledge.py:_iso_date()` 在 Python 3.11+ 下接受紧凑日期 `20261108` 与周日期 `2026-W45-1`，而 `experience.py:_date_or_none()` 要求严格 `YYYY-MM-DD`，导致 `audit` 与 `status`/`doctor` 对同一份入口文档给出矛盾判断。 | **已修复（本轮）**：`project_memory/knowledge.py:_iso_date()` 统一为严格 `^\d{4}-\d{2}-\d{2}$` 校验，并补跨命令一致性回归测试。 |
| F-130-05 | medium | `execution.py` 持久化执行收据使用固定后缀 `.json.tmp` 直接 `write_text` + `replace`，缺少 `fsync` 与 Windows 共享冲突重试；`experience.py` 的 `test-run` 提示仅提 WSL2 未覆盖 Linux Bubblewrap；`gh.py` `User-Agent` 仍硬编码 `project-memory-mvp/0.1`。 | **已修复（本轮）**：收据写入统一复用 `common.atomic_replace`；提示更新为 `WSL2/Linux Bubblewrap`；`gh.py` 改用 `project-memory/{__version__}`。 |
| F-130-06 | medium | `docs/ARCHITECTURE.zh-CN.md` 与 `docs/OPERATIONS.zh-CN.md` 多处滞后于 `1.3.0` 实际实现（例如架构文档仍称用 OpenSSL 验证 detached signature、仅支持 WSL2、无本地记录锁、目录树缺少 20 个模块）。 | **已修复（本轮）**：同步更新架构、操作手册、Skill 工作流参考与 `CHANGELOG.md`，并保持 `last_verified_at` 人工核查口径不变、`audit --scope current` 无新增发现。 |
| F-130-08 | high | Windows 上 `bootstrap.py` 的 `init` 与 `sync-tooling` 以文本模式写文件，将已修正的 LF `pm.sh` 再次改写为 CRLF（破坏目标仓库在 Linux/WSL `/bin/sh` 下的执行）；`setup.py` 未为 wheel/sdist 中的 `pm.sh` 固定 `0o755` 可执行位；且 `setuptools.build_meta` 会改写 `setup.py` 源码中的字面量 `\r\n`。 | **已修复（第二轮）**：`common.atomic_replace` 支持 `bytes`（`write_new` 补 `O_BINARY`），`copy_new_tree` 与 `sync_tooling` 改用原始字节复制/比对并保留 `.sh` 可执行位；`setup.py`（改用 `b'\x0d\x0a'`）与 `.github/workflows/test.yml` 在 wheel/sdist 阶段强制校验 `pm.sh` LF + `0o755`；Windows 离线安装 `init` 产出的 3 份 `pm.sh` 均已通过 WSL `/bin/sh -n` 直通验证（见 `.project-memory/evidence/G-PM-1.3-MATURITY-C1-C3-packaging-crossos.log`）。 |
| F-130-09 | medium | `add_goal_evidence` 未传入 `skip_unchanged=True` 且未返回 `added` 标志，重复登记相同证据会无意义递增 `revision` 并改写 `updated_at`；`execution.py` 的快照清单与执行日志仍使用原始 `write_text`。 | **已修复（第二轮）**：`add_goal_evidence` 启用 `skip_unchanged=True` 并返回 `added`，实测重复登记磁盘字节完全不变；`execution.py` 全部持久化写入统一改为 `atomic_replace`（3/3 原子落盘）。 |
| F-130-10 | medium | `doctor` 与 `sync-tooling` 未检测 `.project-memory/tooling` 是否被 `.gitignore` 忽略，在忽略场景下误报健康或推荐向被忽略目录执行 `sync-tooling --write`。 | **已修复（第二轮）**：`sync_tooling` 返回 `tooling_git_ignored` 并在 `manual_actions` 告警；`doctor` 显式标出被忽略原因且不再输出误导性 `--write` 下一步动作。 |
| F-130-11 | low | `status` Markdown 在目标总数超过 `--limit` 时静默省略多余目标；零依赖 Python 环境（未装 `pytest`）运行 `unittest` 时 `test_initialized_offline_repo_uses_vendored_cli_in_recovery_actions` 因 `doctor` 输出 `pip install pytest` 提示而失败。 | **已修复（第三轮）**：`experience.py:status_markdown` 显式追加未展开目标数量提示；修复该测试对宿主是否安装 `pytest` 的隐式耦合；同步完成 WSL Ubuntu（Python 3.14.4 + OpenSSL 3.5.5 + Bubblewrap 0.11.1）端到端安装、`./pm.sh` 直跑、Bubblewrap 隔离收据与 286 项 POSIX/OpenSSL 测试全绿验证（`.project-memory/evidence/G-PM-1.3-MATURITY-LINUX-WSL-verification.log`）。 |
| F-130-12 | high | **高危缺陷复验 Catch-22 死锁**：在 4 步发布全链路演练中实测发现，执行者将高危缺陷标为 `fixed` 并由验证者带 `--resolves-defect` 生成 `MANUAL_REVIEW_REQUIRED` 草稿后，`verification_review()` 仍无条件按 `_open_high_defects` 报 `OPEN_HIGH_DEFECTS`，导致 `verification export` 与 `verification request` 全部被拒，而未签名草稿又禁止提前把缺陷标为 `verified`，形成死锁。 | **已修复（第四轮）**：`coordination.py` 将 `resolves_defects` 写入验证记录纳入签名载荷并新增 fail-closed 的 `resolve_verified_defects`；`verification_review.py` 仅放行本条 pass 复验声明的同任务 `fixed` 缺陷（且 `fixed_in_sha` 在目标历史中，`open` 或未覆盖缺陷仍严格阻断）；`verification_signing.py` 与 `verification_result.py` 在签名验真后自动升级缺陷为 `verified`；已在全链路演练与回归测试中验证通过（`.project-memory/evidence/G-PM-1.3-EXTERNAL-STEPS-SIMULATION.json`）。 |
| F-130-07 | external | 真实团队试点尚未执行（需真实参与者、生产信任锚与 hosted CI），本轮尚未采集真实团队反馈或形成人工裁决结论。 | **未关闭（外部阻塞）**：待外部完成 C1/C2/C4 真实试点后，按真实反馈登记缺陷与人工结论并完成 C5 闭环。 |

## 来源与采集方式

- 基线全量测试实测：`dev/v1.0` @ `6df07e4`，Windows PowerShell 下 `PROJECT_MEMORY_REQUIRE_OPENSSL=1 pytest -q` 复现 3 failed / 589 passed / 5 skipped（exit 1）。
- 跨工作树对账与评估实测：`bin/project-memory.cmd goal evaluate --repo . --id G-PM-1.3-RELEASE-READINESS` 复现 C3/C4 证据缺失。
- 修复后验证证据：
  - 打包、离线安装与解压 sdist 回归：`.project-memory/evidence/G-PM-1.3-C3-packaging-install.log`
  - 自包含隔离模拟试点：`.project-memory/evidence/G-PM-1.3-C4-simulated-pilot.json`
  - 修复后全量 Windows + OpenSSL 回归日志：`.project-memory/evidence/G-PM-1.3-C1-windows-full-pytest.log`

## 变更记录

- 2026-12-05：记录 `1.3.0` 产品演进与模拟试点阶段发现的 6 项工程/文档缺陷修复与 1 项外部真实试点未决项。
- 2026-12-05（第二轮，成熟度 Goal `G-PM-1.3-PRODUCT-MATURITY`）：补充并闭环 3 项工程缺陷（F-130-08/09/10），新增打包与跨平台验证日志 `.project-memory/evidence/G-PM-1.3-MATURITY-C1-C3-packaging-crossos.log` 及全量回归日志 `.project-memory/evidence/G-PM-1.3-MATURITY-C4-windows-full-pytest.log`（603 passed, 5 skipped, 118 subtests passed, exit 0）。
- 2026-12-05（第三轮，所有者授权激活 `G-PM-1.3-PRODUCT-MATURITY` + 真 Linux 验证）：补齐 `status` 多目标省略提示与零依赖 `unittest` 兼容（F-130-11），在 WSL Ubuntu 6.18（Python 3.14.4 + OpenSSL 3.5.5 + Bubblewrap 0.11.1）完成 Windows 构建 wheel 解包安装、直接 `./pm.sh` 执行、Linux Bubblewrap 隔离执行收据及 286 项 POSIX/OpenSSL 回归全绿（`.project-memory/evidence/G-PM-1.3-MATURITY-LINUX-WSL-verification.log`）。
- 2026-12-05（第四轮，4 项外部发布步骤全链路隔离演练）：在隔离沙箱用临时测试密钥演练全部 4 项外部发布步骤（CI/Release 脚本、审批锚门禁与合并树校验、三角色信任锚预检与吊销拦截、高危缺陷修复复验与审计 checkpoint 达标），期间捕获并修复高危缺陷复验 Catch-22 死锁（F-130-12），结果落盘于 `.project-memory/evidence/G-PM-1.3-EXTERNAL-STEPS-SIMULATION.json` 与 `docs/evidence/release-rehearsal-2026-12.md`。本轮演练明确标注为隔离模拟，不替代生产信任锚、hosted CI 与真实团队试点。
