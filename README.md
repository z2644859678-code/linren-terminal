# LinRen 终端（1.1.0）

> 由 **linren** 与 **WorkBuddy** 共同创作 · Android 单包应用（arm64，Android 8.0 / API 26 及以上）

把 AI 对话、终端命令、Linux 环境、文件工作区、网页预览与真正的 APK 封装全部装进手机：不依赖 Termux、电脑、外部网页服务或 root 权限。应用侧文件与产物统一使用 `linren` 命名（`linren-*`，底层第三方组件保留原名）。

## 完整功能（它实现了什么）

### 1. 本地 AI 对话与工具循环
- OpenAI 兼容接口：可配置 Base URL / API Key / 模型，支持 DeepSeek、硅基流动等；支持「拉取模型」与连接测试。
- 工具调用：终端命令、工作区读写（支持 offset/limit 分页，原样保真回传）、HTML 预览、ZIP+HTML 合并、打包/回退、插件调用、联网检索、GitHub 拉取、设备信息等。
- 交互可控：一次一问的 `ask_user`；不可逆命令先审批（每次确认 / 会话内免确认 / 全自动三档）；任务可暂停、取消、断点续跑。
- 省 Token（不牺牲效率）：固定前缀与历史只追加（适配 DeepSeek 前缀缓存）；超预算一次性压缩；大参数省略但保留关键字段；工具结果分级压缩；回灌上限由用户设置决定，不再用峰值红线拦截任务；单轮输出封顶并记录真实用量明细。
- 能力上限全部可调且真实生效：工具轮数、步数、上下文预算、工具结果回灌上限、单次脚本字符上限、并行只读工具数、单轮最大输出 tokens、命令超时；运行中热更新，达到上限保留断点。
- 实时反馈与续跑：思考过程与正文边生成边显示；长命令执行期间工具卡持续计时；续跑/后台任务实时写回对话；取消立刻断开上游流与当前命令；恢复面板可关闭/取消。

### 2. 设备内 APK 封装（非 HTML 也要能正经封装）
- 内置 `linren_apk_builder` 插件：在手机里把 HTML/JS 项目封装成可安装的签名 APK（WebView 壳，仅加载内置本地资源，外链默认拦截）。
- 工具链自动安装并长期复用：首次构建自动准备 `java / aapt2 / android.jar / zipalign / apksigner / ecj / d8(r8) / apksig`（缓存在 `~/.linren/toolchain`），之后不再重复下载；不下载整套 Android SDK/NDK。
- 支持预检、构建、签名校验，AI 可通过插件系统直接调用。

### 3. 网页 / 项目预览与自测
- 应用内直接预览：WebView 全屏运行，按真机视口自适应；预览页可通过 `window.LinRenHost` 申请相机 / 麦克风 / 定位 / 通知 / 剪贴板等 Android 权限。
- 自动回传测试结果：JS 报错、console.error、权限拒绝、布局溢出（重叠/超视口/点击区过小）实时回传给 AI；先询问是否修复，确认后再改。
- 不用先打包 APK 就能反复修改、反复实机验证，满意后再封装。

### 4. 内置 Linux 环境
- Husk `shell-only` arm64 运行时 + Ubuntu 24.04 (noble) 基础 rootfs，首次启动在应用私有目录解包。
- 随包携带离线 Python 3.12 运行时；联网可用 `apt`、Python、Node.js（按需安装）。
- `linren-xrun` 轻量助手：把 x86_64 二进制及其 `.so` 复制到 `$LINREN_SCRATCH/xrun/{bin,lib}`，切入后以 `LD_LIBRARY_PATH=../lib qemu-x86_64 ./binary` 运行，并把绝对路径参数改写为相对路径；`~/.linren/toolchain/bin` 已加入 AI PATH。
- 每个会话独立工作区（`work/inbox/preview`）与独立临时缓存区（`$LINREN_SCRATCH`），指令结束自动清空临时区，不污染工作区。

### 5. 文件工作区与预览
- 原生文件浏览器：目录导航、文本编辑、运行测试（`.html` 直接预览，`.py/.sh/.js/.json` 走命令执行）。
- 导入文件可选择目标会话文件夹与子文件夹；单文件或批量可「归属会话…」；支持导出 ZIP / 打包 ZIP。
- 预览目录按会话分区；删除会话时同步清理该会话的文件、预览、任务、缓存与预览存储。

### 6. 联网检索与 GitHub 拉取
- `web_search` 与 `github` 工具保持自定义 endpoint 优先、GitHub 镜像/源站优先顺序与 Bearer Token。
- 多通道并行 + 总截止时间 9 秒；失败按「提供方 + 查询/URL」缓存 60 秒，短时间重试不再反复卡超时。

### 7. 存储治理与体积控制
- 插件包、依赖与下载包按会话归档到「工程工具包 / 插件区 / 下载包区」，超出配额自动淘汰最旧项。
- 一键清理可再生缓存（过期预览、旧任务、日志、ZIP 残留）；低磁盘时自动收紧；设置页显示占用与释放量。
- 1.1.0 清理旧版本残留：移除未使用的 `ai-elements-genui` / `harness` 打包依赖与示例缓存，启用 R8 收缩未使用代码，APK 体积明显下降。

## 应用使用明细

1. **配置模型**：设置 → AI 与模型配置，填写 Base URL、API Key 与模型（可拉取模型、测试连接）。
2. **新建会话**：点击新建会话并描述需求；可附加文件，或导入 ZIP/HTML 到当前会话工作区。
3. **对话与执行**：AI 会调用终端、文件读写、预览、联网等工具；遇到不可逆命令先询问确认，可按需选择免确认档位。
4. **预览自测**：页面在应用内预览，报错/布局/权限问题自动回传；确认后修复，循环验证。
5. **封装 APK**：满意后在对话中要求封装；AI 调用内置插件完成预检、构建、签名校验并产出 APK。
6. **调整上限**：设置 → 上限与预算可调整轮数、步数、上下文、回灌上限、单次脚本字符、并行工具数、单轮输出与命令超时；重任务可一键套用预设。
7. **停止/继续**：任务小格上的停止键可随时停止当前步骤；达到上限会保留断点，调大上限后继续。
8. **存储清理**：设置 → 存储治理可查看占用并清理可再生缓存；工作区文件可按需导出或归档。

## 实测性能与成本（真机参考）

以下为 1.1.0 真机实测数据，供评估手机端本地开发的可行性；实际耗时与费用会随网络、依赖数量、机型与所选模型变化。

| 场景 | 首次 | 复用工具链/依赖后 | 说明 |
|---|---|---|---|
| AI 辅助本地生成**标准 APK**（非 HTML 套壳，真实编译源码与依赖） | 约 50 MB 软件封装并安装各类依赖 **约 30 分钟** | **约 5 分钟** | 构建过程内存占用约 **800 MB** |
| HTML / WebView **套壳 APK** | 总装 **约 10 分钟** | **约 3 分钟** | 工具链缓存复用 |
| 纯 **HTML 直接封装** | **约 2 分钟** | — | 最轻量的出包路径 |

- 上述一次完整 AI 辅助流程的 **Token 消耗约 2 元**（人民币，按实际模型单价浮动）。
- 工具链与依赖缓存在 `~/.linren/toolchain`，长期复用，因此第二次之后速度显著提升。

## 空间与体积说明

- **应用本体约 120 MB**。
- 认真做**非 HTML 的 APK 封装**（安装完整构建环境、各类功能代码与插件）建议**最多预留约 10 GB**；并不是必然占用 10 GB，按实际安装的工具、依赖与插件而定。
- 应用本身具备压缩与清理能力：**一般日常工作顶多 1 GB 左右就够用**。
- 当前发布包（1.1.0）经过 R8 收缩与残留清理后，APK 约 46 MB（arm64）。

## 快速开始（构建）

要求：JDK 17、Android SDK 37.2（platform + build-tools 37.0.0）、arm64 设备（Android 8.0 / API 26 及以上）。

```bash
git clone https://github.com/z2644859678-code/linren-terminal.git
cd linren-terminal
./gradlew assembleRelease --no-daemon
```

未配置签名时输出 unsigned APK（仅验证用）。正式签名通过环境变量注入，不进入仓库：

```bash
export LINREN_KEYSTORE=/path/to/your.jks
export LINREN_KEY_ALIAS=your-key-alias
read -rsp 'Keystore password: ' LINREN_STORE_PASS; printf '\n'; export LINREN_STORE_PASS
read -rsp 'Key password: ' LINREN_KEY_PASS; printf '\n'; export LINREN_KEY_PASS
./gradlew assembleRelease --no-daemon
```

### GitHub Actions 构建与下载 APK

- 推送到 `main` 会自动构建；也可在 GitHub 仓库的 **Actions → Build linren-workbuddy APK → Run workflow** 中选择 `main` 并启动。
- 未配置签名密钥时会生成 `linren-arm64-unsigned-build` 工件，仅供验证。要生成可发布的签名 APK，先在 **Settings → Secrets and variables → Actions** 添加 `LINREN_KEYSTORE_BASE64`、`LINREN_STORE_PASS`、`LINREN_KEY_PASS`、`LINREN_KEY_ALIAS`，然后重新触发构建；工件名为 `linren-arm64-signed`。
- 构建成功后打开该次 workflow run，在页面底部 **Artifacts** 区域下载工件 ZIP，再解压取得 APK。工件不是 GitHub Release，且会按仓库的 Actions 工件保留策略过期。
- 发布 APK 不必创建 Release；若要面向用户正式发布，应使用签名工件，在 **Releases → Draft a new release** 创建版本并上传 APK 与 SHA-256 校验值。详细步骤见 [`docs/RELEASING.md`](docs/RELEASING.md)。

> `targetSdk` 固定为 28：Android 10 起 `targetSdk >= 29` 的应用不能执行自身数据目录里的可执行文件，内置 Linux 运行时将无法启动。请勿“顺手升级”。

## 目录结构

```
app/src/main/
├── java/com/linren/terminal/    Android 宿主（Compose 主屏、设置、工作区、预览、服务）
├── res/                         图标与主题资源
└── assets/
    ├── husk/arm64-v8a/          Husk 运行时与 Ubuntu base rootfs（第三方，底层保留原名）
    └── linren/
        ├── agent/               本地 agent（Python 标准库）+ 内置插件包
        ├── guest/               首次启动与引导脚本（含 linren-xrun）
        └── runtime/             离线 Python 运行时
ai-elements-*/                   内置 Compose 对话组件库（源码内置）
tests/                           guest 侧 Python 回归测试
LICENSES/                        第三方许可证原文与 Ubuntu 逐包版权声明
```

## 许可证与开源归属

本项目原创代码采用 **Apache License 2.0**（见 [`LICENSE`](LICENSE)），版权行见 [`NOTICE`](NOTICE)。

**LinRen 终端由 linren 与 WorkBuddy 共同创作。**

随应用分发或依赖的第三方组件如下，完整归属、版本、许可证原文与源码获取方式见 [`THIRD_PARTY_NOTICES.md`](THIRD_PARTY_NOTICES.md) 与 [`LICENSES/`](LICENSES/)：

| 组件 | 说明 | 许可证 |
|---|---|---|
| Husk runtime 0.0.49（shell-only, arm64） | 内置 Linux 运行时 | Apache-2.0 |
| Ubuntu 24.04 base rootfs（91 个 deb 包） | 内置 Linux 根文件系统 | 逐包混合许可（GPL/LGPL/MIT/BSD/Apache 等） |
| glibc `libc.so.6` | Ubuntu 24.04 `libc6` 产物 | LGPL-2.1-or-later |
| ai-elements-kotlin（3 个模块） | 对话渲染与状态组件 | Apache-2.0 |
| Kotlin、AndroidX、Jetpack Compose、OkHttp、kotlinx 等 | 构建与运行期 Maven 依赖 | Apache-2.0 / MIT 等（详见清单） |

“Android” 为 Google LLC 商标，“Ubuntu” 为 Canonical Ltd. 商标；本项目与上述上游及任何 API 服务商均无隶属、背书或赞助关系。

## 构建与发布

发布步骤、签名与校验清单见 [`docs/RELEASING.md`](docs/RELEASING.md)。
