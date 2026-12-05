---
id: "EVID-RELEASE-REHEARSAL-2026-12"
kind: "evidence"
title: "1.3.0 四项外部发布步骤隔离全链路演练记录"
status: "evidence"
owner: "PM-01"
updated_at: "2026-12-05"
---

# 1.3.0 四项外部发布步骤隔离全链路演练记录

## 诚实边界声明

本记录是一次在**完全隔离的临时沙箱**内使用**一次性临时 RSA-2048 测试密钥（跑完即销毁）**执行的端到端发布演练（`SIMULATED_REHEARSAL_NOT_PRODUCTION_AND_NOT_REAL_TEAM`）：
- **不代表**已在 GitHub hosted runner 上取得公开 CI 日志或 OIDC SLSA attestation；
- **不代表**生产私钥/信任锚已配置，未向 `origin/approvals` 写入任何演练审批；
- **不代表**真实外部团队已完成试点，真实仓库中的 `G-PM-1.3-RELEASE-READINESS` 与 `G-PM-1.3-PRODUCT-MATURITY` 保持 `active`，**未**因本次演练标为 `achieved`。

## 四项演练结果汇总（基线提交 `11be810`）

| 外部步骤 | 演练内容（正向 + 负向对照） | 结果 |
| --- | --- | --- |
| **步骤 1：CI / Release 工作流** | 执行 `project-memory-check.yml` 审计、`python -m build` + `git archive`、`test.yml` 打包权限/LF 校验、`release.yml` 版本对 tag 校验（正向 `refs/tags/v1.3.0` exit 0；负向 `refs/tags/v9.9.9` exit 1）、生成 `BUILD-INFO.json` 与 `sha256sums.txt` 并完成 4 件制品摘要自检。 | `SIMULATED_PASS`（OIDC SLSA attestation 明确标注仅限 hosted runner） |
| **步骤 2：审批锚 `scope=commit` + 门禁 + 合并树校验** | 在隔离克隆中用临时审批锚签发 `APR-06fc4c88107b`，运行 `approval-gate.yml` 同款 `approval verify --records-dir ... --commit <head> --require-approve`：正向 exit 0；缺锚 / 错提交 / 篡改记录 3 组负向全为 exit 2；模拟合并后 `merged_tree == approved_tree`（`6096135f...`）逐字节一致。 | `SIMULATED_PASS` |
| **步骤 3：三角色信任锚预检与探测往返** | 生成 3 套指纹互异的 ADR-0008 临时锚（执行者/复核者/审批者，带 `fingerprint_sha256`、`not_before`/`not_after`、`revoked_anchor_ids`）：`executor` 预检 exit 0（`ready`）；`execution-signer` 与 `reviewer` 的 `probe-request` 签名往返正向均 exit 0（`ready`），错密钥/缺锚/自吊销锚全部 exit 2 拦截。 | `SIMULATED_PASS` |
| **步骤 4：全链路试点 + 高危缺陷修复复验 + 审计 Checkpoint → 沙箱 `achieved`** | 在独立沙箱仓库完整走通：发现高危缺陷 `DEF-fbba56e57a56` → `goal evaluate` 报 `blocked_by_defect` → 提交代码修复并标记 `fixed` → WSL2 `test-run --trusted` + 执行来源签名 → 独立验证 `--resolves-defect` + `--covers C1/C2/C3` → 独立检出复核签名回传 → **缺陷自动升级为 `verified` 且 `reconcile high=0`** → `finish --verification` 拦截纯代码改动的虚假 `--docs-impact updated`（exit 2）并在提供合法 `--docs-impact not-applicable` 说明后返回 `ready_for_local_review`（exit 0，`.project-memory` 摘要未变）→ 沙箱 Goal 转 `achieved` 后未签 checkpoint 前 fail-closed 为 `achieved_unverified`（`status_trusted=false`）→ 错密钥签 checkpoint 被拒（exit 1）→ 复核信任锚签发后 `audit verify` 为 `valid=true, authoritative=true`，沙箱 Goal 达到 `effective_status=achieved, status_trusted=true, status_authority=anchor_signed_checkpoint`。 | `SIMULATED_PASS`（同时在首轮演练中实锤暴露并修复高危缺陷复验死锁 F-130-12） |

## 证据位置

- 结构化演练输出：`.project-memory/evidence/G-PM-1.3-EXTERNAL-STEPS-SIMULATION.json`
- 本轮发现并关闭的死锁缺陷记录：`docs/evidence/pilot-feedback-2026-12.md`（条目 `F-130-12`）

## 变更记录

- 2026-12-05：记录四项外部发布步骤的隔离端到端演练结果及演练捕获的 F-130-12 修复验证。
