---
id: "EVID-RELEASE-READINESS-1.3"
kind: "evidence"
title: "1.3.0 发布前门禁清单"
status: "evidence"
owner: "PM-01"
updated_at: "2026-12-05"
---

# 1.3.0 发布前门禁清单

## 记录

本清单把 `G-PM-1.3-RELEASE-READINESS` 的剩余门禁转换成可执行的接力步骤。当前本地分支已经完成代码合并、wheel/sdist 构建和离线安装验证。生产信任锚、GitHub hosted CI 和真实团队试点仍由对应的外部责任人完成。

| 门禁 | 当前状态 | 责任方 | 必须留下的证据 |
| --- | --- | --- | --- |
| 干净 Windows/Ubuntu CI | 待 hosted runner | CI 维护者 | `pytest`、OpenSSL gate、两个 packaging job 的 run URL 和日志 |
| 生产信任锚 | 待配置 | 信任锚持有人 | 锚 JSON 指纹、三角色 preflight JSON、签名回传结果 |
| 正式分支和制品 | 本地完成，远程待同步 | 仓库维护者 | `dev/v1.0` 合并提交、1.3.0 wheel/sdist SHA-256、发布 attestation |
| 真实团队试点 | 模拟试点已完成 | 试点负责人 | 真实参与者、执行/复核签名、`finish --verification` 报告 |
| 反馈与缺陷处理 | 模拟反馈已记录 | 维护者和试点负责人 | feedback evidence、缺陷 ID、关闭或人工裁决记录 |

## 来源与采集方式

- 本轮基线提交：`6df07e4`（`dev/v1.0` 与 `feat/verification-completion` 同点；本轮改进与证据将随当前提交落盘到 `dev/v1.0`）。
- CI 定义：`.github/workflows/test.yml` 和 `.github/workflows/release.yml`。
- 本地打包与离线安装证据：`.project-memory/evidence/G-PM-1.3-C3-packaging-install.log`。
- 模拟试点：`.project-memory/evidence/G-PM-1.3-C4-simulated-pilot.json` 与 `docs/evidence/pilot-2026-12.md`。
- 模拟反馈与缺陷闭环记录：`docs/evidence/pilot-feedback-2026-12.md`。
- Goal：`.project-memory/goals/G-PM-1.3-RELEASE-READINESS.json`。

## 可复现性

CI 维护者在合并后的 `dev/v1.0` 上运行工作流。发布前必须在 GitHub Actions 中确认两个操作系统的 `pytest` 和 `packaging` 均成功，且 OpenSSL gate 没有被跳过。

信任锚持有人在仓库外生成并保管私钥，只把公钥锚 JSON 配置到受保护文件或 Actions secret。执行者、复核者和审批者分别运行 `verification preflight`，再完成探测签名回传。私钥、签名文件和令牌不进入仓库。

维护者收到真实试点回传包后，在对应提交的工作区运行：

```powershell
project-memory verification import-result --repo . --bundle verification-result.json
project-memory goal evidence --repo . --id G-PM-1.3-RELEASE-READINESS `
  --all-confirmed --kind verification --ref VER-...
project-memory finish --repo . --task TASK --verification VER-... --scope local `
  --docs-impact updated --require-ready
```

## 变更记录

- 2026-12-05：把 C1 到 C5 的剩余门禁、责任方和证据形式集中记录，供真实试点接力使用。
- 2026-12-05（产品演进加固轮）：修正过期的提交引用；把本地打包安装、自包含模拟试点及反馈缺陷记录沉淀为跨检出可复核的持久化证据路径（`.project-memory/evidence/` 与 `docs/evidence/pilot-feedback-2026-12.md`），同时保留外部 hosted CI、生产信任锚与真实团队试点的未达成门禁口径。
