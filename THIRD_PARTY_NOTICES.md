# 第三方组件与许可清单（THIRD_PARTY_NOTICES）

本文件是仓库的逐组件归属清单，配合根目录 `LICENSE`、`NOTICE` 与 `LICENSES/` 目录使用。
判定原则：**只列本仓库实际分发或依赖的内容**；仅用于说明、构建（不随 APK 分发）的工具在文末列明。

## 1. 自有代码（`LICENSE` 适用）

除下表另有说明者外，本仓库中的原创代码采用 **Apache-2.0**：`Copyright 2026 linren & WorkBuddy`（由 linren 与 WorkBuddy 共同创作）。

| 路径 | 内容 |
|---|---|
| `app/src/main/java/com/linren/terminal/*.kt` | Android 宿主（Compose 主屏、设置、工作区、预览、服务、资产同步） |
| `app/src/main/assets/linren/agent/**` | 本地 agent（Python 标准库），含内置插件 `linren_apk_builder` |
| `app/src/main/assets/linren/guest/**` | 首次启动、引导与自检脚本 |
| `app/src/main/res/**` | 主题、字符串、图标资源 |
| `tests/**`、`tools/**`、`.github/workflows/**` | 回归测试、构建辅助与 CI |

> 界面中的 `api.deepseek.com` / `api.openai.com` / `api.siliconflow.cn` 等是**用户可配置的 API 地址默认值**，不是引用其代码，也不构成商标授权。

## 2. 随 APK 分发的第三方二进制

| 组件 | 版本 / 标识 | 作者与来源 | 许可证 | 仓库位置 | 是否修改 |
|---|---|---|---|---|---|
| Husk runtime（shell-only, arm64） | `0.0.49`，`commit=eb7fb73f0d27` | 戏山 (xishanp)，https://github.com/xishanp/Husk | Apache-2.0 | `app/src/main/assets/husk/arm64-v8a/`（`husk-*`、`install-husk.sh`、`VERSION`、`RUNTIME-IDENTITY` 等） | **未修改**（上游 Release 资产） |
| glibc 动态加载器相关 `libc.so.6` | sha256 `a09bae8a…c2fbf00`（见 `RUNTIME-IDENTITY`） | GNU C Library / Ubuntu 24.04 `libc6` (arm64) | LGPL-2.1-or-later | 同上目录 | **未修改** |
| Ubuntu 24.04 (noble) base rootfs | `ubuntu-base-arm64.tar.gz`，sha256 `015904ec…1e958`，含 91 个 dpkg 包 | Canonical Ltd. / Ubuntu 归档与各 deb 上游 | 逐包混合许可（GPL / LGPL / MIT / BSD / Apache 等） | 同上目录 | **未修改** |
| PRoot（1.0.43 及更早版本分发；1.1.0 起已移除） | Termux PRoot 构建（`libproot.so`、`libproot-loader.so`、`libproot-loader32.so`） | Termux PRoot 项目；arm64 commit `d4d2a19081c3c07f75250e4ce2980b9fa2f5720f`，x86_64 commit `c0b2d098469a64a88c0a7e240b1a1dc252988cdb` | GPL-2.0 | `harness/harness-sandbox-proot/src/main/jniLibs/` → APK `lib/arm64-v8a/` | 未修改源码（构建为库） |
| talloc（1.0.43 及更早版本分发；1.1.0 起已移除） | `2.4.3`（静态链接进 `libproot.so`） | Termux `libtalloc-static`，上游 https://www.samba.org/ftp/talloc/ | LGPL-3.0 | 同上 | 未修改 |

### 2.1 Husk（Apache-2.0）义务履行

- 许可证全文：`LICENSE`（标准 Apache-2.0）与 `LICENSES/Husk-Apache-2.0.txt`。
- 上游 NOTICE 逐字副本：根目录 `NOTICE` 内嵌，另有 `LICENSES/Husk-NOTICE.txt`。
- **未修改上游文件**，因此无需 §4(b) 修改标注；新增脚本为项目原创，列于第 1 节。
- 对应源码：上游仓库 `commit=eb7fb73f0d27`（本仓库只再分发 Release 二进制）。

### 2.2 Ubuntu base rootfs 义务履行

- 逐包 `/usr/share/doc/<pkg>/copyright` 原文 88 份：`LICENSES/ubuntu-base-24.04/copyright/`。
- 包名/版本清单（91 包）：`LICENSES/ubuntu-base-24.04/packages.tsv`。
- 对应源码：`https://archive.ubuntu.com/ubuntu/` 与 `https://launchpad.net/ubuntu/+source/<package>`，按清单版本号精确获取；GPL/LGPL 全文见 `LICENSES/GPL-2.0.txt`、`LICENSES/LGPL-2.1.txt`、`LICENSES/LGPL-3.0.txt`。

### 2.3 PRoot（GPL-2.0）与 talloc（LGPL-3.0）义务履行（历史版本）

- 归属与构建说明：`LICENSES/PRoot-NOTICE.txt`（`harness-sandbox-proot` 自带 NOTICE 的逐字副本）。
- 许可证全文：`LICENSES/GPL-2.0.txt`（PRoot）、`LICENSES/LGPL-3.0.txt`（talloc）、`LICENSES/LGPL-2.1.txt`（引用的 LGPL 文本）。
- **对应源码获取**：上述两个 Termux PRoot commit 的完整源码可从 `https://github.com/termux/proot` 获取；talloc 源码见 `https://www.samba.org/ftp/talloc/`。自二进制分发之日起三年内可依书面请求提供对应源码副本。
- PRoot 以独立进程运行，APK 中只有其编译后的 `.so`；本项目的 Kotlin / Python 代码不与其链接。

### 2.4 未随本仓库/APK 分发的上游组件

`RUNTIME-IDENTITY` 中 `panvk_driver_sha256=missing`、`pipewire_plugin_sha256=missing`、`icd_sha256=missing`，且 `variant=shell-only`：Husk 上游 NOTICE 提到的 PanVK / Mesa / SPIR-V / Wayland 驱动快照与 GPU probe 工具均**未分发**。`NOTICE` 中出现它们仅因 Apache-2.0 §4(d) 要求逐字复制上游 NOTICE。

## 3. 源码内置的第三方库

| 组件 | 模块 | 作者 / 上游 | 许可证 | 说明 |
|---|---|---|---|---|
| ai-elements-kotlin | `ai-elements-chat`、`ai-elements-core`、`ai-elements-ui`（`ai-elements-genui` 自 1.1.0 起移除） | ai-elements-kotlin 项目（裁剪版） | Apache-2.0 | Compose 对话组件与渲染器；随 App 打包 |
| harness 工具运行时（1.0.43 及更早版本；1.1.0 起已移除） | `harness/harness-*`（14 个模块） | harness 项目（裁剪版） | Apache-2.0（`harness-sandbox-proot` 另含 GPL-2.0 PRoot，见 §2.3） | 文件、终端、记忆、规划、调度、浏览器、沙箱等工具运行时 |

以上源码已随本仓库提供，许可证原文见根目录 `LICENSE` 与 `NOTICE`。

## 4. 运行期 Maven 依赖（编译进 APK 的 dex）

| 组件 | 版本 | 许可证 |
|---|---|---|
| Kotlin 标准库 / 协程 / 序列化（JetBrains） | 2.5.0 / 1.11.0 / 1.13.0 | Apache-2.0 |
| AndroidX Compose UI / Foundation / Material3 / Activity / Work / DocumentFile / Browser / Webkit | 见 `gradle/libs.versions.toml` | Apache-2.0 |
| OkHttp（Square） | 5.5.1 | Apache-2.0 |
| Jsoup | 1.24.1 | MIT |
| Apache Commons Compress | 1.28.0 | Apache-2.0 |
| AG-UI Kotlin SDK（kotlin-core） | 0.5.0 | MIT |
| kotlin-json-patch | 1.0.0 | Apache-2.0 |
| multiplatform-markdown-renderer-m3（mikepenz） | 0.46.0 | Apache-2.0 |
| highlights（snipme） | 1.2.0 | Apache-2.0 |
| SnakeYAML | 2.7 | Apache-2.0 |

传递依赖（androidx.annotation、lifecycle、collection、core-ktx 等）同属 Apache-2.0，版本由 Gradle 依赖解析确定。

## 5. 构建期工具（不随 APK 分发）

| 组件 | 版本 | 用途 | 许可证 |
|---|---|---|---|
| Android Gradle Plugin | 9.5.3 | 构建 | Apache-2.0（Google） |
| Kotlin / Kotlin Gradle plugin | 2.5.0 | 编译 Kotlin | Apache-2.0（JetBrains） |
| Gradle | 9.9.4 | 构建系统 | Apache-2.0 |
| Android SDK / build-tools | compileSdk 37.2 / 37.0.0 | 编译与打包 | Android SDK 许可条款 |
| JUnit / AndroidX Test | 4.13.2 / 1.7.0 | 单元测试 | Eclipse Public License 1.0 / Apache-2.0 |

### 5.1 设备内 APK 组装插件安装的组件（由用户/构建时在 guest 内按需下载，不再分发）

`linren_apk_builder` 在首次构建时通过 guest 的 apt 安装 `openjdk-17-jre-headless`、`aapt`、`android-sdk-platform-23`、`zipalign`、`apksigner`，并从 Maven Central / Google Maven 下载 `ecj`、`r8`（d8）、`apksig`。这些文件位于用户设备的 `~/.linren/toolchain`，**未随本 APK 分发**：ecj（EPL-2.0）、r8/apksig（BSD-3-Clause / Apache-2.0）、OpenJDK（GPL-2.0 with Classpath Exception）、Android SDK 组件（Android SDK 许可条款）。

## 6. 图标与商标

- **图标**：`app/src/main/res/mipmap-*/ic_launcher*.png` 由仓库所有者用本地部署、NPU 上运行的 QteaMix 动漫 Q 版生成模型生成后裁切/缩放；生成过程未复制第三方图片，模型权重不随仓库/APK 分发。图标按本项目 Apache-2.0 提供，不对可能形似的第三方角色或商标元素主张权利。
- **商标**："Android"（Google LLC）、"Ubuntu"（Canonical Ltd.）、"DeepSeek"、"OpenAI"、"SiliconFlow" 等为各自权利人商标；本项目与上述上游及服务商无隶属、背书或赞助关系。

## 7. 用户自行安装的组件（本仓库不分发）

| 组件 | 许可证 | 关系 |
|---|---|---|
| SillyTavern | AGPL-3.0 | 由用户在 guest 内自行安装 |
| Google ADK、Node.js/npm、Python 3.12 及 apt/pip 包 | Apache-2.0 / MIT / PSF 等 | 由用户在 guest 内按需安装 |
| 任意 OpenAI 兼容模型服务 | 服务条款 | 用户自行配置 API Key 与 Base URL |

> 若将上述 GPL/AGPL 组件的**修改版**打包进 APK，会触发对应源码与同许可证授权义务，需重新评估。
