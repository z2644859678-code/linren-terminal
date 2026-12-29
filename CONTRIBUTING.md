# 贡献指南

欢迎提交 issue 与 PR。本项目的核心约束是**不改变已验证的运行时契约**，因此贡献前请先读这一节。

## 不可随意改动的边界

| 约束 | 原因 |
|---|---|
| `targetSdk = 28`、`minSdk = 26`、仅 `arm64-v8a` | Android 10 起 targetSdk ≥ 29 禁止执行应用数据目录里的可执行文件，Husk loader 起不来 |
| `androidResources.noCompress` 不含 `tar.gz` | aapt2 会把 `.tar.gz` 展开成未压缩 `.tar`，导致 `first-boot.sh` 找不到文件并使 APK 暴涨 |
| `app/src/main/assets/husk/arm64-v8a/` 内文件 | 上游 Husk Release 资产，逐字节保持未修改；如需升级请同时更新 `THIRD_PARTY_NOTICES.md` 与 `LICENSES/` |
| 现有 HTTP 接口（`/api/exec` 等）的字段语义 | 前端与 agent 依赖既有契约；新能力应为**新增**接口并默认关闭 |

## 开发流程

1. Fork 并创建分支，先开 issue 描述问题或方案（涉及运行时/签名的改动尤其需要先讨论）。
2. 提交可复现证据：日志、HTTP 请求/响应、复现步骤；**不接受只改版本号或凭猜测改路径的修复**。
3. 本地 `gradle assembleRelease --no-daemon` 通过，并说明验证方式与设备/ROM 环境。
4. 提交 PR，填写 `.github/PULL_REQUEST_TEMPLATE.md` 中的检查项。

## 提交信息

简要中文或英文均可，建议 `类型: 简述`，例如 `fix: 模型来源状态机未随 /models 校正`。请在 PR 里说明是否涉及 `assets/linren/agent`、`assets/linren/guest` 或 `assets/husk`（第三方资产）——前两者需注意覆装同步，后者需同步合规文件。

## 许可证

除非另有说明，你提交的贡献按仓库 `LICENSE`（Apache-2.0）授权，并视为同意 Apache-2.0 第 5 节的贡献条款。请勿提交你无权以该许可证再授权的代码、图片或二进制。若引入了新的第三方组件，必须同时更新 `THIRD_PARTY_NOTICES.md`、`NOTICE` 与 `LICENSES/`。
