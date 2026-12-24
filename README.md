# LinRen Terminal

一款**单 App、独立 APK** 的 Android 竖屏终端：内置精简版 Husk 0.0.49 运行时与 Ubuntu 24.04 (noble) arm64 基础 rootfs，在应用私有目录里跑起一个 Linux 环境，并提供中文 AI 前端与本地 agent。

不依赖 Termux、不依赖 LinuxHub 网页端、不依赖外部网页资源，也不需要 root 权限或 GPU 驱动。

## 功能

- **内置 Linux 环境**：Husk `shell-only` arm64 变体 + Ubuntu base，首次启动在应用私有目录解包；支持联网、`apt`、Python、Node.js，以及按需安装 Google ADK / SillyTavern 等。
- **中文 AI 终端前端**：WebView 加载本地 `assets/linren/web`，深色科技风界面、快捷命令、全屏日志、模型拉取与连通性测试、密钥本地保存。
- **本地 agent**：`linren-agent.py` 提供 `/api/exec`（SSE）、任务、锁诊断、apt 恢复、持久 PTY、状态检查与失败建议等接口。
- **可复现构建**：GitHub Actions 工作流构建 arm64 APK；未配置私钥时仅生成未签名验证包。

## 快速开始

要求：JDK 17、Android SDK 34 + build-tools 35.0.0、Gradle 8.7、arm64 设备（Android 8.0 / API 26 及以上）。

```bash
git clone https://github.com/z2644859678-code/linren-terminal.git
cd linren-terminal
gradle assembleRelease --no-daemon
# 产物：app/build/outputs/apk/release/app-release.apk
```

没有提供签名参数时，`assembleRelease` 会生成**未签名** APK，仅用于构建验证，不能直接安装或作为正式发布包。正式签名必须使用您自己保管的 keystore 和口令：

```bash
export LINREN_KEYSTORE=/path/to/your.jks
export LINREN_KEY_ALIAS=your-key-alias
read -rsp 'Keystore password: ' LINREN_STORE_PASS; printf '\n'; export LINREN_STORE_PASS
read -rsp 'Key password: ' LINREN_KEY_PASS; printf '\n'; export LINREN_KEY_PASS
gradle assembleRelease --no-daemon
```

GitHub Actions 也会在没有签名配置时生成一个**未签名验证 APK**。如需 CI 产出签名包，在仓库 Secrets 中分别配置 `LINREN_KEYSTORE_BASE64`、`LINREN_STORE_PASS`、`LINREN_KEY_PASS` 和 `LINREN_KEY_ALIAS`；密钥和口令不会写入仓库。仅将使用受控私有密钥签名且完成发布复核的 APK 作为正式发行版。

## 为什么钉死 targetSdk = 28

Android 10（API 29）起，targetSdk ≥ 29 的应用被禁止执行自身数据目录里的可执行文件（W^X / SELinux `app_data_file`），Husk loader 将无法启动。因此 `compileSdk = 34` 但 `targetSdk = 28`、`minSdk = 26`，且只保留 `arm64-v8a`。**改动 `targetSdk` 会使运行时失效**，这不是可以"顺手升级"的配置。

## 目录结构

```
app/src/main/
├── java/com/linren/terminal/    Android 宿主：活动、服务、资产同步、开机广播
├── res/                         图标与主题资源
└── assets/
    ├── husk/arm64-v8a/         Husk 0.0.49 shell-only 与 Ubuntu base rootfs（第三方）
    └── linren/
        ├── web/                 中文 AI 前端（HTML/CSS/JS，无外部依赖）
        ├── agent/                本地 agent（Python 标准库）
        └── guest/                首次启动与引导脚本
LICENSES/                        第三方许可证与逐包版权原文
.github/                         CI 与 issue / PR 模板
```

前端资产通过 `LinuxAssets.syncFrontend()` 按 sha256 比对，在覆装升级时把 host 侧资产同步到 guest `/usr/local/share/linren/web`，避免"只改 APK、不更新 rootfs 内旧前端"。

## 已知限制与风险

- 依赖厂商 ROM 的 `untrusted_app` seccomp / SELinux 策略；若额外收紧 `execve` / `clone` / `open*`，Husk 没有绕过余量。
- 首次启动解包 28 MB rootfs 需要时间；`apt` 长任务需由 agent 的后台任务与日志链路承载。
- 内置的是 `shell-only` 变体：**不含** GPU 驱动、壁纸、音频、DING 等组件。
- 应用图标由本地 QteaMix 模型生成，不分发模型权重、不复制第三方图片；不主张对可能形似的第三方角色/商标元素的权利。详见 `THIRD_PARTY_NOTICES.md` 第 5 节与 `NOTICE`。
- 本软件按"现状"提供，不附带任何明示或暗示担保；使用第三方 AI 服务需遵守其服务条款。

## 许可证与归属

本仓库**原创代码**采用 **Apache License 2.0**，详见 [`LICENSE`](LICENSE)，版权行见 [`NOTICE`](NOTICE)。

**第三方组件受各自许可证约束**：Husk（Apache-2.0）、glibc 相关产物（LGPL-2.1-or-later）、Ubuntu base 内 91 个 deb 包（逐包混合许可）。完整清单、逐包版权原文与对应源码获取方式见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) 与 [`LICENSES/`](LICENSES/)。

"Android" 为 Google LLC 商标，"Ubuntu" 为 Canonical Ltd. 商标。本项目与上游项目及各 API 服务商均无隶属、背书或赞助关系。

## 参与贡献 / 报告问题

见 [`CONTRIBUTING.md`](CONTRIBUTING.md)、[`CODE_OF_CONDUCT.md`](CODE_OF_CONDUCT.md)、[`SECURITY.md`](SECURITY.md)。
发布前检查与签名步骤见 [`docs/RELEASING.md`](docs/RELEASING.md)；1.0.22 变更摘要见 [`CHANGELOG.md`](CHANGELOG.md)。
