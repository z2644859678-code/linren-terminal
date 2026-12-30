# linren-workbuddy（LinRen 终端）

**一台装在手机里的「AI 指挥终端」。** 你用自然语言描述目标，AI 在手机本地的 Linux 环境里写命令、读写文件、安装依赖、编译打包、打开真机预览并自测，最后把可安装的 APK 或可用成果交给你。不依赖电脑、Termux、外部网页服务或 root 权限；应用侧文件与产物统一采用 `linren` 命名，底层第三方组件（Husk、Ubuntu 等）保留原名。

> [!IMPORTANT]
> **先说清楚速度**：它不是「秒出结果」的生成器。约 50 MB 的软件由 AI 辅助在手机本地编译出**标准 APK（非 HTML 套壳）**，首次含安装各类依赖**约 30 分钟**，复用工具链后第二次**约 5 分钟**，构建内存占用约 **800 MB**；HTML/WebView 套壳 APK 首次约 10 分钟、第二次约 3 分钟；纯 HTML 直接封装约 2 分钟。慢主要慢在首次环境准备与下载，缓存命中后快 3～6 倍。换来的是**可控的 Token 消耗**（一次完整 AI 辅助流程约 2 元）与真正做完一件工程的能力。

## 目录

- [它能做什么](#它能做什么)
- [AI 与终端如何结合](#ai-与终端如何结合)
- [AI 指挥的 18 个工具](#ai-指挥的-18-个工具)
- [Token 消耗为什么可控](#token-消耗为什么可控)
- [执行与上限：全部在设置里可调](#执行与上限全部在设置里可调)
- [APK 封装：三种路径](#apk-封装三种路径)
- [动态测试与预览自测](#动态测试与预览自测)
- [文件工作区与存储治理](#文件工作区与存储治理)
- [联网检索与 GitHub 拉取](#联网检索与-github-拉取)
- [实测性能与空间说明](#实测性能与空间说明)
- [使用明细（快速上手）](#使用明细快速上手)
- [适用边界与已知限制](#适用边界与已知限制)
- [构建、签名与 CI](#构建签名与-ci)
- [目录结构](#目录结构)
- [许可证与署名](#许可证与署名)

---

## 它能做什么

| 能力 | 具体效果 |
|---|---|
| **AI 指挥终端** | 自然语言 → 工具循环 → 在 guest Linux 里真实执行，而非只输出代码片段 |
| **本地 AI 对话** | OpenAI 兼容接口（DeepSeek、硅基流动等），流式思考/正文、一次一问、上下文压缩、用量明细 |
| **APK 封装** | 纯 HTML 直接封装、HTML/WebView 套壳、AI 辅助真实编译签名的标准 APK（非套壳） |
| **动态测试** | 真机视口 WebView 预览 + JS 报错/权限拒绝/布局溢出自动回传 + 确认后修复 |
| **内置 Linux** | Husk shell-only arm64 + Ubuntu 24.04 rootfs + 离线 Python 3.12，联网可用 apt / Node.js |
| **x86_64 兼容** | `linren-xrun` 经 `qemu-x86_64` 运行 x86_64 二进制（需自行安装 `qemu-user`） |
| **工作区治理** | 会话级隔离目录、ZIP/HTML 导入、历史版本恢复、跨会话归属、按会话归档与缓存清理 |
| **联网与检索** | 自定义 endpoint 优先、Bearer Token、双通道并行竞速、总截止 9 秒、失败短缓存 60 秒 |

---

## AI 与终端如何结合

### 执行底座

```text
你（自然语言目标）
   │
   ▼
AI 对话引擎（OpenAI 兼容 / 工具循环 / 上下文与预算管理）
   │  tool_calls: exec / workspace.* / preview / plugin.invoke / search / github ...
   ▼
LinRen agent（Python 标准库，本地 HTTP /api/*）
   │
   ├─► guest Linux：Husk shell-only arm64 + Ubuntu 24.04 rootfs
   │      ├─ 离线 Python 3.12、apt、Node.js（按需）
   │      ├─ ~/.linren/toolchain：java / aapt2 / android.jar / zipalign / apksigner / ecj / d8(r8) / apksig
   │      └─ ~/.linren/toolchain/bin：linren-xrun（PATH 已注入）
   │
   ├─► 会话工作区：work / inbox / preview（每会话独立）
   ├─► 临时缓存区：$LINREN_SCRATCH（指令结束自动清空）
   └─► 应用内 WebView 预览 + LinRenHost 权限桥 + 动态测试报告回传
```

- **审批与放权**：不可逆命令与工作区写入按「每次确认 / 会话免确认 / 权限给满」三档控制，由用户决定放权程度。
- **实时反馈**：思考与正文边生成边显示；长命令执行期间工具卡持续计时，前台不会看起来「卡死」。
- **停止与续跑**：停止键只在任务小格上，按下立即断开上游流与当前命令；达到轮数/步数上限时保留断点，调大上限后点「继续」接着跑。
- **不污染工作区**：每个会话有独立临时缓存区 `$LINREN_SCRATCH`，测试与构建中间产物在指令结束后自动清空。

### 为什么是「指挥终端」而不是「一键魔法」

判断高危命令、规划多步脚本、读构建日志、分页查看大文件、根据真机预览报告修代码——这些动作都由 AI 通过真实工具完成，过程可见、可审计、可打断、可续跑。应用提供的是**完整的执行环境、工具契约和边界控制**，能力上限由你的设置决定。

---

## AI 指挥的 18 个工具

| 工具 | 用途 | 关键参数 / 行为 |
|---|---|---|
| `exec` | 执行单行 `cmd` 或多行 `script` | `purpose` 中文说明用于审批与进度；`stop_on_error` 默认 true；脚本超命令数上限整段拒绝不执行 |
| `terminal_task` | 长任务终端执行 | 配合命令超时与检查点策略，适合安装/构建/测试长流程 |
| `workspace.list` | 列出 `work / inbox / preview` | 只读，返回文件名、相对路径、类型与大小，默认递归深度 3 |
| `workspace.read` | 原样保真读取文件 | `offset`（1-based）与 `limit` 分页，返回 `startLine/endLine/totalLines/eof/nextOffset`，按完整行截断 |
| `workspace.save` | 写入文件到 `work` 或 `inbox` | 覆盖写入前自动备份历史版本，可按审批档位先询问 |
| `workspace.preview_html` | 准备 HTML 预览目录 | 传 `content` 或已有文件 `rel`，可逆、直接执行 |
| `workspace.combine` | 合并 ZIP 工程与 HTML 到预览目录 | 便于联测 |
| `workspace.preview_report` | 读取预览页回传报告 | 只读，返回 `verdict`、`denied`、`errors`、`layoutIssues`、`device` |
| `workspace.pack` | 把 `work` 打包为 zip | 返回压缩包文件名与大小 |
| `workspace.restore` | 恢复文件到历史版本 | `version` 可选，默认最近一版 |
| `workspace.inspect` | 检查工作区结构与大小 | 只读 |
| `plugin.invoke` | 调用插件工具（含 APK 构建） | `pluginId` / `tool` / `params` / `timeout`；APK 构建类默认 600 秒 |
| `device.info` | 查看设备信息 | 只读 |
| `runtime.status` | 查看运行时与资源状态 | 后端、版本、设备、安全策略、超时/检查点策略，只读 |
| `system.recover` | 系统恢复与自愈入口 | 按审批档位执行 |
| `search` | 联网检索 | 自定义 endpoint 优先 + 备用双通道并行 |
| `github` | 拉取 GitHub 文件 | 源站与镜像并行竞速，保留优先顺序 |
| `plan_confirm` / `ask_user` | 计划确认 / 一次一问 | 需要用户决策时停下来，单选、多选或自由输入 |

---

## Token 消耗为什么可控

设计原则是：**在设置边界内让 AI 放开手脚，不为了省 Token 把任务拖得更复杂、更慢，反而更费 Token。**

1. **前缀缓存友好**：固定前缀与历史只追加，适配 DeepSeek 等 OpenAI 兼容接口的前缀缓存。
2. **超预算才一次性压缩**：不每轮反复裁剪历史，避免上下文被搅乱导致 AI 重复试错。
3. **工具结果分级压缩**：成功命令仅在 stdout/stderr 全空时回 `cmd ✓`，有输出走压缩管线；智能压缩去 ANSI 进度条、折叠重复行，保留首尾与错误/关键行。
4. **大文件分页保真**：`workspace.read` 成功结果原样回传，超上限按完整行截断并给 `nextOffset`，AI 可分页续读，不必猜内容或把输出重定向到临时文件再读。
5. **并行只读工具**：一轮内多个互不依赖的只读工具并行执行（默认 8，最高 16），减少串行等待轮次，间接减少 Token。
6. **上限由用户决定 + 真实用量明细**：回灌上限、单次脚本字符、并行工具数、单轮输出与命令超时都是可见设置项，不再用隐藏红线直接拒绝任务；设置页显示真实生效值与用量。

> [!NOTE]
> 实测一次完整 AI 辅助流程 Token 消耗约 **2 元**（人民币，随模型单价浮动）；实际花费取决于任务复杂度、选择的上限与模型。

---

## 执行与上限：全部在设置里可调

### 执行方式（三档）

| 模式 | 行为 | 适用 |
|---|---|---|
| `single`（默认） | 一轮一问，每次只推进一条动作，看结果再决定下一步 | 最稳、最好控 |
| `batch` | 动态规划批量：一轮最多一次规划 N 条工具调用（N = 并行只读工具数）；只读工具并行，exec 按序执行并统一回灌 | 重任务、减少往返 |
| `script` | 前置完整脚本：先把完整 `.sh` 写进工作区（`set -e`、关键结果单行 echo），再一次 `bash` 执行 | 长流程安装/构建/测试，脚本可见可复跑 |

### 结果压缩（三档）

| 模式 | 行为 |
|---|---|
| `smart`（默认） | 去 ANSI 进度条、折叠重复行，保留首尾 + 错误/关键行 + 省略统计；单条回灌上限严格遵循「工具结果回灌上限」（默认 8000 字符），`workspace.read` 原样保真 |
| `max` | 极限压缩，单条回灌上限压到 900 字符，适合超长构建/安装日志（细节用 `workspace.read` 分段读） |
| `off` | 仅按「工具结果回灌上限」硬截断（Token 消耗更大） |

### 运行上限（默认值与范围）

| 设置项 | 默认 | 范围 | 说明 |
|---|---|---|---|
| 最大工具轮次 | 40 | 4–1000 | 每轮 = 一次模型往返；手动「继续」时额度用尽会自动再放宽 20 轮 |
| 单任务工具步数 | 80 | 10–2000 | 任务内所有工具/命令调用总次数；继续时用尽自动再放宽 40 次 |
| 单次脚本内部步数 | 50 | 5–200 | `exec`/`terminal_task` 一次最多执行的顶层命令数（注释、heredoc 正文、续行不计）；超限整段拒绝不执行 |
| 单次脚本字符上限 | 16000 | 8000–32000 | 单条 exec 脚本/命令的字符数上限，长脚本放得下 |
| 工具结果回灌上限 | 8000 | 500–30000 | 单条工具结果回灌给 AI 的字符数；快捷档 4000 / 8000 / 12k / 16k |
| 上下文累计预算 | 32000 | 8000–128000 | 历史+工具消息 token 上限；快捷档 32k / 64k / 96k / 128k |
| 并行只读工具数 | 8 | 1–16 | 同轮并行只读工具上限；exec 命令仍按序执行 |
| 单轮最大输出 tokens | 8192 | 512–16384 | `max_tokens` 上限；被长度截断时自动翻倍放宽一次 |

> 上下文保留工具全文的最近条数随预算提升：32k 保留 6 条，64k 保留 8 条，96k 及以上保留 12 条。设置还提供**「重任务高强度一键给满」**预设：权限全开 + 200 轮 / 600 步 + 16000 字符脚本 + 并行 16 + 回灌 16000 + 96k 上下文 + 单轮 16384 + `batch` + `smart` + 1800s 超时。

---

## APK 封装：三种路径

最容易混淆的是「套壳」和「真正编译」，这里分清三件事：

### 1. 纯 HTML 直接封装（约 2 分钟）
把 HTML/JS 资源直接封装为可安装 APK，适合单页应用、演示页、小工具。

### 2. HTML / WebView 套壳 APK（首次约 10 分钟，第二次约 3 分钟）
内置 `linren_apk_builder` 插件完成预检、构建、签名与校验：
- 仅加载内置本地资源，外链默认拦截；
- 预览页可通过 `window.LinRenHost` 申请相机 / 麦克风 / 定位 / 通知 / 剪贴板等 Android 权限；
- 工具链首次准备，之后长期复用。

### 3. AI 辅助本地生成标准 APK（非 HTML 套壳）
**这是「正经地做非 HTML 的 APK」**：AI 在终端里编写/修改真实工程源码、安装构建依赖、调用 Java / aapt2 / d8(r8) / zipalign / apksigner 等工具链完成**真实编译与签名**，产出标准 Android 安装包，而不是把网页塞进 WebView。

- 实测约 50 MB 的软件：**首次约 30 分钟**（含安装各种依赖），**第二次约 5 分钟**；构建内存占用约 **800 MB**。
- 工具链按需安装并长期复用到 `~/.linren/toolchain`，不下载整套 Android SDK/NDK。
- AI 可通过 `plugin.invoke` 与 `exec` 直接调用预检、构建、签名校验全流程。

### 空间说明

> [!WARNING]
> **应用本体约 120 MB**。认真做**非 HTML 的 APK 封装**（安装完整构建环境、各类功能代码与插件）建议**最多预留约 10 GB**；并不是必然占用 10 GB，按实际安装内容而定。应用本身具备压缩与清理能力，**一般日常工作顶多 1 GB 左右就够用**。发布包本身经过依赖清理与 R8 收缩后约 46.8 MB（约 45 MiB，arm64）。

---

## 动态测试与预览自测

「边做边测」是 AI 与终端结合后最有价值的一环：AI 不只是写完代码就交差，而是要在真机视口里把结果跑通。

### 1. 真机视口预览
- 应用内 WebView 全屏运行，按真机视口自适应，不是桌面缩略图。
- `window.LinRenHost` 提供 Android 权限桥：相机、麦克风、定位、通知、剪贴板等可真实申请与验证。

### 2. 自动回传问题报告
预览页运行期间实时采集并结构化回传：

| 报告字段 | 内容 |
|---|---|
| `verdict` | 总体判定（`ok` 或异常） |
| `errors` | JS 报错、`console.error` |
| `denied` | 权限拒绝事件 |
| `layoutIssues` | 布局溢出：元素重叠、超视口、点击区过小 |
| `device` | 真机视口与设备信息 |

AI 通过 `workspace.preview_report` 读取完整报告；**先按「一次一问」询问用户是否修复，确认后再改**，避免自作主张把页面改坏。若 `verdict` 不为 `ok` 或仍有 `layoutIssues`，不允许宣称「代码正确 / 已通过」，必须继续修并重新预览验证。

### 3. 终端侧动态测试
- 文件浏览器里 `.html` 直接预览，`.py / .sh / .js / .json` 走终端命令执行。
- 命令成功输出按预算保真回传并支持分页续读；脚本超过命令数上限整段拒绝，不半途执行造成脏状态。
- 长任务执行期间工具卡持续计时；取消立即中断当前命令与上游流。
- 测试产物落在会话临时区 `$LINREN_SCRATCH`，指令结束自动清空，不污染工作区。

### 4. 完整闭环

```text
描述需求 → AI 在终端写源码与资源 → 应用内真机预览
   → 报错 / 布局 / 权限报告回传 → 一次一问确认 → AI 修复
   → 再次预览验证 → 封装 APK → 安装并继续用真机反馈迭代
```

---

## 文件工作区与存储治理

### 工作区
- 每个会话独立目录：`work / inbox / preview`；删除会话时同步清理文件、预览、任务、缓存与预览存储。
- 原生文件浏览器：目录导航、文本编辑、运行测试；导入文件可选目标会话与子文件夹；单文件或批量可「归属会话…」。
- 支持导出 ZIP / 打包 ZIP、历史版本恢复（覆盖写入前自动备份）。

### 存储治理
- **工程工具包归档区**：AI 为工程下载的依赖/工具超过 12 小时未使用自动打包成 zip，备注工程名，可一键恢复（`~/.linren/toolkits/<工程名>/` → `~/.linren/archive/toolkits/`）。
- **插件区**：`~/.linren/archive/plugins/`（来源 `~/.linren/plugins_staging/`）。
- **下载包区**：`~/.linren/archive/packages/<会话>/`（来源各会话工作区的 zip / apk / whl 等大文件）。
- 超出配额自动淘汰最旧项；一键清理可再生缓存（过期预览、旧任务、日志、ZIP 残留）；低磁盘时按「降并发 → 降性能档位 → 清理非必要缓存」自动收紧；设置页显示占用与释放量。

---

## 联网检索与 GitHub 拉取

- `search` 与 `github` 保持**自定义 endpoint 优先**、GitHub 镜像/源站优先顺序与 Bearer Token。
- 备用通道**并行竞速**，共享总截止时间 **9 秒**，不再串行叠加超时。
- 失败结果按「提供方 + 查询/URL」缓存 **60 秒**，短时间重试直接跳过，避免反复卡超时。
- 自定义搜索 endpoint 支持 `{query}` / `{limit}` 模板占位符；响应兼容 `results` / `items` / `data` 与 DuckDuckGo Instant Answer 格式。

---

## 实测性能与空间说明

以下为 1.1.0 真机实测参考，实际耗时与费用随网络、依赖数量、机型与所选模型变化：

| 场景 | 首次 | 复用工具链 / 依赖后 | 备注 |
|---|---|---|---|
| AI 辅助本地生成**标准 APK**（非 HTML 套壳，约 50 MB 软件） | 封装并安装各类依赖 **约 30 分钟** | **约 5 分钟** | 构建内存占用约 **800 MB** |
| HTML / WebView **套壳 APK** | 总装 **约 10 分钟** | **约 3 分钟** | 工具链缓存复用 |
| 纯 **HTML 直接封装** | **约 2 分钟** | — | 最轻量出包路径 |
| 一次完整 AI 辅助流程 Token 消耗 | **约 2 元** | — | 按实际模型单价浮动 |

| 空间项 | 数值 |
|---|---|
| 应用本体（安装并展开环境后） | 约 120 MB |
| 发布 APK 体积（arm64，R8 收缩后） | 约 46.8 MB（约 45 MiB） |
| 非 HTML 完整封装建议预留上限 | 最多约 10 GB（按需，不必然占满） |
| 一般日常工作所需 | 通常 1 GB 以内 |

---

## 使用明细（快速上手）

1. **配置模型**：设置 → AI 与模型配置，填写 Base URL、API Key、模型（可拉取模型、测试连接）；密钥只保存在设备本地。
2. **新建会话**：描述需求；可附加文件，或导入 ZIP/HTML 到当前会话工作区。
3. **对话与执行**：AI 调用终端、读写文件、预览与联网工具；不可逆命令先询问确认，可按习惯选择免确认档位。
4. **预览自测**：页面在应用内预览，报错 / 布局 / 权限问题自动回传；确认后修复，循环验证。
5. **封装 APK**：纯 HTML 直接封装、HTML 套壳，或让 AI 在终端编译标准 APK；完成后签名校验并产出安装包。
6. **调整上限**：设置 → 上限与预算可调整轮数、步数、上下文、回灌上限、脚本字符、并行工具数、单轮输出与命令超时；重任务可一键套用预设。
7. **停止 / 继续**：任务小格上的停止键随时停当前步骤；达到上限保留断点，调大上限后继续。
8. **存储清理**：设置 → 存储治理查看占用并清理可再生缓存；工作区文件按需导出或归档。

---

## 适用边界与已知限制

**适合**
- 想在手机上让 AI 完整做完一个工程：写代码、装依赖、编译、预览自测、出 APK。
- 愿意接受「首次慢、后续快」，用可控 Token 成本换取少来回、少操心。
- 需要真机视口与权限验证，而不是只看代码生成结果。

**不适合 / 限制**
- 追求秒级响应、即时预览的轻量编辑场景（首次环境准备与编译本身需要时间）。
- 仅支持 **arm64-v8a / Android 8.0（API 26）+**；`targetSdk` 固定为 **28**，请勿升级：Android 10 起 `targetSdk >= 29` 禁止执行应用数据目录里的可执行文件，内置 Linux 运行时将无法启动。
- `linren-xrun` 依赖 guest 内额外安装 `qemu-user`（提供 `qemu-x86_64`），未预装，按需 `apt-get install -y qemu-user`。
- 需自备 OpenAI 兼容 API 的 Base URL 与 API Key（如 DeepSeek、硅基流动等）；应用不内置任何模型服务或密钥。
- 运行时通过 apt / pip / npm 安装的第三方包由用户自行获取，其安全性与许可由上游负责。

---

## 构建、签名与 CI

要求：JDK 17、Android SDK 37（platform + build-tools 37.0.0）、Gradle 9.9.4（通过 `./gradlew`）。

```bash
git clone https://github.com/z2644859678-code/linren-terminal.git
cd linren-terminal
./gradlew assembleRelease --no-daemon
```

未配置签名时输出 unsigned APK（仅用于验证）。正式签名通过环境变量注入，不进入仓库：

```bash
export LINREN_KEYSTORE=/path/to/your.jks
export LINREN_KEY_ALIAS=your-key-alias
read -rsp 'Keystore password: ' LINREN_STORE_PASS; printf '\n'; export LINREN_STORE_PASS
read -rsp 'Key password: ' LINREN_KEY_PASS; printf '\n'; export LINREN_KEY_PASS
./gradlew assembleRelease --no-daemon
```

回归测试与 CI：

```bash
python3 -m unittest discover -s tests   # 标准库即可运行，CI 同此命令
```

GitHub Actions 工作流 `.github/workflows/build-apk.yml` 会在 push 到 `main` 或手动触发时运行测试、构建签名 APK 并上传 artifact；签名材料通过 Secrets `LINREN_KEYSTORE_BASE64`、`LINREN_STORE_PASS`、`LINREN_KEY_PASS`、`LINREN_KEY_ALIAS` 注入，未配置齐全会直接失败而非产出未签名包。发布步骤、签名校验与上架清单见 [`docs/RELEASING.md`](docs/RELEASING.md)。

---

## 目录结构

```text
app/src/main/
├── java/com/linren/terminal/    Android 宿主（Compose 主屏、设置、工作区、预览、服务）
├── res/                         图标与主题资源
└── assets/
    ├── husk/arm64-v8a/          Husk 运行时与 Ubuntu base rootfs（第三方，底层保留原名）
    └── linren/
        ├── agent/               本地 agent（Python 标准库）+ 内置插件包 linren_apk_builder
        ├── guest/               首次启动与引导脚本（含 linren-xrun）
        └── runtime/             离线 Python 3.12 运行时
ai-elements-*/                   内置 Compose 对话组件库（源码内置）
tests/                           guest 侧 Python 回归测试
docs/                            发布与维护说明
LICENSES/                        第三方许可证原文与 Ubuntu 逐包版权声明
```

---

## 许可证与署名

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

"Android" 为 Google LLC 商标，"Ubuntu" 为 Canonical Ltd. 商标；本项目与上述上游及任何 API 服务商均无隶属、背书或赞助关系。

> [!NOTE]
> 文中耗时、内存与 Token 数据来自真机实测，供参考；实际表现随网络、依赖数量、机型与所选模型变化。

> 由 **linren** 与 **WorkBuddy** 共同创作 · Android 单包应用（arm64，Android 8.0 / API 26 及以上）
