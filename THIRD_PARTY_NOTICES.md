# 第三方组件与许可清单（THIRD_PARTY_NOTICES）

本文件是仓库的逐组件归属清单，配合根目录 `LICENSE`、`NOTICE` 与 `LICENSES/` 目录使用。
判定原则：**只列本仓库实际分发的内容**；仅用于调研、构建或运行时由用户自行安装的组件单独在文末列明，不计入分发义务。

## 1. 自有代码（`LICENSE` 适用）

除下表另有说明者外，本仓库中的原创代码采用 **Apache-2.0**：`Copyright 2026 linren`。

| 路径 | 内容 |
|---|---|
| `app/src/main/java/com/linren/terminal/*.kt` | Android 宿主（MainActivity、BootstrapService、LinuxAssets、BootReceiver） |
| `app/src/main/assets/linren/web/**` | 中文 AI 前端：HTML / CSS / 原生 JS（无第三方 JS/CSS 库、无 CDN 依赖） |
| `app/src/main/assets/linren/agent/**` | `linren-agent.py`、`linren_extensions.py`（仅用 Python 标准库） |
| `app/src/main/assets/linren/guest/**` | `first-boot.sh`、`bootstrap-agent.sh`、`start-agent.sh`、`selfcheck.sh` |
| `app/src/main/res/**` | 布局、主题、字符串、图标资源 |
| `.github/workflows/**` | CI 构建流程 |

> 前端 `ai-client.js` 中出现的 `api.deepseek.com` / `api.openai.com` / `api.siliconflow.cn` 是**用户可配置的 API 地址默认值**，不是引用其代码，也不构成商标授权。

## 2. 随 APK 分发的第三方二进制

| 组件 | 版本 / 标识 | 原作者与来源 | 许可证 | 本仓库位置 | 是否修改 |
|---|---|---|---|---|---|
| Husk runtime（shell-only, arm64） | `0.0.49`，`commit=eb7fb73f0d27`，`built=2026-12-22T15:20:51Z` | 戏山 (xishanp)，https://github.com/xishanp/Husk | Apache-2.0 | `app/src/main/assets/husk/arm64-v8a/`（`husk-init`、`husk-su`、`husk-ldconfig`、`husk-logd`、`husk-usermgr`、`husk-session.sh`、`husk-session-init.sh`、`install-husk.sh`、`VERSION`、`RUNTIME-IDENTITY`） | **未修改**（上游 Release 资产） |
| glibc 动态加载器相关 `libc.so.6` | `libc_sha256=a09bae8aee81834d74c229ce8419b3ebac0b62094661730179cc13ea6c2fbf00`（见 `RUNTIME-IDENTITY`） | GNU C Library / Ubuntu 24.04 `libc6` (arm64) | **LGPL-2.1-or-later**（上游 NOTICE 第 2 项） | 同上目录 | **未修改** |
| Ubuntu 24.04 (noble) base rootfs | `ubuntu-base-arm64.tar.gz`，sha256 `015904ec9c46020dbff4d063cb48259b8b9c35228fa93d279057de6a4a81e958`；含 91 个 dpkg 包 | Canonical Ltd. / Ubuntu 归档与各 deb 包上游 | 逐包混合许可（GPL / LGPL / MIT / BSD / Apache 等） | 同上目录 | **未修改** |

### 2.1 Husk（Apache-2.0）已履行的义务

- 许可证全文：`LICENSE`（标准 Apache-2.0 全文，与上游 `LICENSE` 逐字节一致）及 `LICENSES/Husk-Apache-2.0.txt`。
- NOTICE 归属声明：`NOTICE` 内含上游 NOTICE 逐字副本，`LICENSES/Husk-NOTICE.txt` 为逐字节相同副本。
- **修改文件标注（§4b）**：本项目**未修改**任何上游 Husk 文件，因此无需「已修改」标注；`install-husk.sh` 等文件保持上游原样，新增脚本均属本项目的独立新作，列于第 1 节。
- 版权、专利、商标与归属声明（§4c/§4d）：由 `NOTICE` 完整承担。
- 对应源码获取方式：上游仓库 + `commit=eb7fb73f0d27`；本仓库不提供 Husk 源码副本，因为本仓库只再分发其 Release 二进制。

### 2.2 Ubuntu base rootfs 已履行的义务

- 逐包 `/usr/share/doc/<pkg>/copyright` 原文：88 个，位于 `LICENSES/ubuntu-base-24.04/copyright/<pkg>.copyright`（从该 tar 包内直接提取，未编辑）。
- 包名/版本清单：`LICENSES/ubuntu-base-24.04/packages.tsv`（91 个包；3 个包在 base 镜像中无独立 copyright 文件时以 `NOT-IN-BASE-IMAGE` 标注）。
- 对应源码获取方式：`https://archive.ubuntu.com/ubuntu/` 与 `https://launchpad.net/ubuntu/+source/<package>`，可按 `packages.tsv` 的版本号取到精确源码包；GPL/LGPL 全文见 `LICENSES/GPL-2.0.txt`、`LICENSES/LGPL-2.1.txt`。
- 逐包许可文本随 APK 分发的落地方式：在应用「设置 → 关于 / 开源许可」或随 Release 附带的合规包中指向本仓库上述目录；APK 本体不重复内嵌 1 MB 版权文本。

### 2.3 明确**未**分发的上游组件（避免误列义务）

`RUNTIME-IDENTITY` 中 `panvk_driver_sha256=missing`、`pipewire_plugin_sha256=missing`、`icd_sha256=missing`，且 `variant=shell-only`，因此上游 NOTICE 第 5、6 项的 PanVK / Mesa / SPIRV-Tools / Wayland 驱动快照，以及第 1 项的 Rust crate、第 7 项的 GPU probe 工具，**均未随本仓库或 APK 分发**。它们在 `NOTICE` 中出现，仅因 Apache-2.0 §4(d) 要求逐字复制上游 NOTICE。

## 3. 构建期工具（不随 APK 分发）

| 组件 | 版本 | 用途 | 许可证 |
|---|---|---|---|
| Android Gradle Plugin | 8.6.1 | 构建 Android 应用 | Apache-2.0（Google） |
| Kotlin Android plugin | 1.9.24 | 编译 Kotlin | Apache-2.0（JetBrains） |
| Gradle | 8.7 | 构建系统 | Apache-2.0 |
| Android SDK / build-tools | 34 / 35.0.0 | 编译与打包 | Android SDK 许可条款 |

`app/build.gradle.kts` **没有 `dependencies` 块**：项目不使用 AndroidX 或其它 Maven 依赖，也不含 JNI `.so`；Kotlin 代码只调用 Android 平台 API（WebView 等）。故无额外运行期依赖许可义务。

## 4. 未在本仓库分发的组件（调研或用户自行安装）

| 组件 | 许可证 | 关系 |
|---|---|---|
| LinuxHub、Termux App、proot、proot-distro、Linux Deploy | GPL-3.0 / GPL-2.0 | 仅前期兼容性与许可证调研（`01-开源项目调查报告.md`），**未复制任何代码或二进制** |
| SillyTavern | AGPL-3.0 | 目标能力之一，由用户在 guest 内自行 `git clone` / 安装，本仓库不分发 |
| Google ADK (Python)、Node.js / npm、Python 3.12 及 apt 包 | Apache-2.0 / MIT / PSF 等 | 由用户在 guest 内按需 `apt` / `pip` / `npm` 安装，本仓库不分发 |

> 若将来把上述组件的**修改版**打包进 APK，会触发 GPL/AGPL 的对应源码与同许可证授权义务，需重新评估。

## 5. 归属事项的结论与剩余决策

1. **图标（已确认，无第三方版权义务）**：`app/src/main/res/mipmap-*/ic_launcher*.png` 由仓库所有者用**本地部署、NPU 上运行的 QteaMix 动漫 Q 版生成模型**生成后，裁切/缩放为 Android 自适应图标。生成参数由生成器记录：步数 20、CFG 7.0、种子 2280274804、尺寸 2048×2048。生成过程**未复制任何第三方图片文件**，模型权重也不随本仓库或 APK 分发，因此不产生上游图片或模型权重的再分发义务。图标随本项目原创作品按 `LICENSE`（Apache-2.0）提供；不就可能形似的第三方角色或商标元素主张独占权利，也不授权这些元素。详见 `NOTICE` 的 "Application icon" 段。
2. **版权人名称（已确认）**：`Copyright 2026 linren`，用于 `NOTICE` 及本文件。
3. **签名凭据**：本仓库不包含 release keystore、签名口令或默认签名密钥。未配置私有密钥时构建未签名验证包；CI 正式签名需通过 GitHub Actions Secrets 注入 keystore 和全部口令/别名，见 `docs/RELEASING.md`。
