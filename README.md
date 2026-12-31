# LinRen-Terminal-v1.2.5-github-release

# linren-workbuddy（LinRen 终端）v1.2.5

**一台装在手机里的「AI 指挥终端」。** 你用自然语言描述目标，AI 在手机本地的 Linux 环境里写命令、读写文件、安装依赖、编译打包、打开真机预览并自测，最后在**你明确授权且测试通过**后把可安装的 APK 或可用成果交给你。不依赖电脑、Termux、外部网页服务或 root 权限；应用侧文件与产物统一采用 `linren` 命名，底层第三方组件（Husk、Ubuntu 等）保留原名。

> 版本：**v1.2.5**（versionName `1.2.5` / versionCode `80` / guest 脚本 revision `1.2.5-native-rt39`）· 发布日期：2026-12-31 · 上一版：v1.2.4（code 79）
> 回归测试 **713 项全通过**，自检门禁 **4/4**。

> \[!IMPORTANT\]
> **先说清楚速度**：它不是「秒出结果」的生成器。约 **20 MB** 的原生 Kotlin/Java 工程由 AI 辅助在手机本地编译出**标准 APK（非 HTML 套壳）**：首次含安装各类依赖**约 30 分钟**，复用工具链后**约 5 分钟**；整个封装过程**应用内存占用不到 1.5 GB**（较早期方案大幅缩减，建议设备**最高预留 5 GB 内存**更稳）。HTML/WebView 套壳 APK 首次约 10 分钟、复用后约 3 分钟；纯 HTML 直接封装约 2 分钟。慢主要慢在首次环境准备与下载，缓存命中后快数倍。换来的是在手机本地真正做完一件工程的能力。

## 目录

- [v1.2.5 修复了什么](#v125-修复了什么)
- [它能做什么](#它能做什么)
- [Agent 模式：AI 与终端如何结合](#agent-模式ai-与终端如何结合)
- [AI 指挥的 89 个工具](#ai-指挥的-89-个工具)
- [Token 消耗为什么可控](#token-消耗为什么可控)
- [执行与上限：全部在设置里可调](#执行与上限全部在设置里可调)
- [APK 封装：方式与多样性](#apk-封装方式与多样性)
- [Windows exe 封装：能产出，但不能手机运行验证](#windows-exe-封装能产出但不能手机运行验证)
- [动态测试与 ZIP 导入联测](#动态测试与-zip-导入联测)
- [文件工作区与存储治理](#文件工作区与存储治理)
- [联网检索与 GitHub 拉取](#联网检索与-github-拉取)
- [实测性能与空间说明](#实测性能与空间说明)
- [使用明细（快速上手）](#使用明细快速上手)
- [适用边界与已知限制](#适用边界与已知限制)
- [构建、签名与 CI](#构建签名与-ci)
- [目录结构](#目录结构)
- [许可证与署名](#许可证与署名)

---

## v1.2.5 修复了什么

本版针对真机实测中暴露的四个问题做定向修复，核心是「**不能替用户拍板封装、不能用假联测冒充真测试、不能让失败页面被判成一切正常**」：

1. **AI 不再无视指令自行封装 APK**
   - 在结构化工具分发前新增 `packaging_gate`，拦截 `build_apk`、`install_apk` 与封装插件构建调用；只认**本轮最后一条真实用户消息**中的明确封装授权，系统注入的预览反馈不算授权。
   - 即使有授权，只要会话已有预览联测报告且未通过，同样拒绝封装并返回 `user_authorization_required`。
   - 提示词写明「仅用户明确要求封装 APK / 安装包时才调用封装工具」；ZIP 导入的 `ask_user` 选项去掉「封装测试」，改为「生成 / 修复界面」与「重新生成界面」。
2. **ZIP 导入真正联测，并连上手机权限**
   - 旧版导入 ZIP 后 AI 另起独立 HTML 预览（目录 `~html-`），ZIP 资源根本没进预览；现在强制走 `workspace.combine` 把 ZIP 与 HTML 合并到 `~combo-` 目录联测，禁止用独立 `preview_html` 冒充。
   - 补齐 `window.LinRenHost` 权限桥：应用预览侧增加 `requestPermission` 别名与兼容脚本（`permissions()` 返回数组，消除「形态=string」「备用入口未发现」两类警告）；按 `linren.json` 的 `permissions` 声明在打开预览时预申请首个未授予权限。
   - **封装出的 WebView APK 也内置同一套权限桥**（`permissions/status/request/requestPermission/report/metrics` + 系统权限弹窗 + `__linrenHostResult` 回调），不再出现「5/5 权限 Method not found」。
3. **预览判定不再放水，页面自报失败会被抓住**
   - `verdict` 收紧：`console.error`、权限桥 `unsupported` / `Method not found`、页面自己渲染的「发现 N 个问题」「5/5 项失败」等自检失败全部计为问题，输出 `bridgeWarnings` 与可见交互控件统计 `interactive`。
   - 预览反馈文案不再输出「判定 ok：没有需要修复的问题，继续完成当前任务即可」，改为「只有用户明确允许时才可封装」；AI 必须读报告、改 `work/` 权威源码并重新预览复测。
4. **补全简单 Windows exe 封装链路**
   - 新增内置 `linren_exe_builder` 插件：HTML/网页 → Electron Windows 预编译包，C/C++ → mingw-w64 交叉编译（可选 NSIS 生成 `Setup.exe`），统一做 PE 文件头静态校验；**明确不支持在手机内运行或预览 exe**（详见下文）。
5. **体验与一致性**
   - 保留 v1.2.4 的轻量直连备选通道（简单问答分流、首轮 ≤20 字会话标题、`+` 菜单摘要/润色/翻译、一键解释报错）。
   - 关于页统一开发者、仓库与致谢；实测耗时与内存口径全文档对齐（约 20 MB、首次约 30 分钟 / 复用约 5 分钟、内存不到 1.5 GB、建议预留 5 GB、不写费用）。

---

## 它能做什么

| 能力 | 具体效果 |
| --- | --- |
| **AI 指挥终端** | 自然语言 → 工具循环 → 在 guest Linux 里真实执行，而非只输出代码片段 |
| **本地 AI 对话** | OpenAI 兼容接口（DeepSeek、硅基流动等），流式思考/正文、上下文压缩、用量明细、轻量直连备选通道 |
| **APK 封装** | 纯 HTML 直接封装、HTML/WebView 套壳（含权限桥）、AI 辅助真实编译签名的标准 APK（非套壳）；Kotlin / AndroidX / Compose / NDK 可手工拼装 |
| **Windows exe 封装** | 手机内跨平台产出 `.exe` / `Setup.exe` 并做 PE 静态校验；**不能在手机内运行或预览** |
| **动态测试** | ZIP+HTML 合并联测 + 真机视口 WebView 预览 + JS 报错/权限桥/布局/页面自报失败自动回传 + AI 自动修复复测 |
| **内置 Linux** | Husk shell-only arm64 + Ubuntu 24.04 rootfs + 离线 Python 3.12，联网可用 apt / Node.js |
| **x86\_****64 兼容** | `linren-xrun` 经 `qemu-x86_64` 运行 x86\_64 二进制（需自行安装 `qemu-user`） |
| **工作区治理** | 会话级隔离目录、ZIP/HTML 导入、历史版本恢复、跨会话归属、按会话归档与缓存清理 |
| **实时工作台** | 顶栏侧栏：文件、活动流水、预览；迷你状态条实时显示上下文占用、缓存命中与停止原因 |
| **联网与检索** | 自定义 endpoint 优先、Bearer Token、双通道并行竞速、总截止 9 秒、失败短缓存 60 秒 |

---

## Agent 模式：AI 与终端如何结合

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

- **审批与放权**：不可逆命令与工作区写入按「每次确认 / 会话免确认 / 权限给满」三档控制；封装 APK / exe 另有独立授权门槛，必须本轮真实用户明确要求且预览联测通过。
- **实时反馈**：思考与正文边生成边显示；长命令执行期间工具卡持续计时；顶栏迷你状态条随时显示上下文占用、缓存命中与停止原因（未上报缓存时显示「缓存 不可用」，不当成 0）。
- **回合门禁（替代旧续跑）**：模型收尾前过钩子链——明确提问/受阻直接收尾；空回复、只有过程话（「我先…」「接下来…」）、声称完成但工作区无文件、有交付意图但未产出文件时自动催一轮继续动手（预算 3 次）；预算用尽仍命中则判为**可见失败**（`stop_reason=turn_incomplete`，附本轮输出 token 数），不再沉默收尾。
- **停止与续跑**：停止键只在任务小格上，按下立即断开上游流与当前命令；达到轮数/步数上限时保留断点，调大上限后点「继续」接着跑。
- **不污染工作区**：每个会话有独立临时缓存区 `$LINREN_SCRATCH`，测试与构建中间产物在指令结束后自动清空。
- **长任务护栏**：同一工具与参数连续 6 轮重复 → `LOOP_DETECTED`；连续 3 轮工作区文件、读取集合、计划与动作签名都不变 → `NO_PROGRESS`。中止都发 `run_stopped` 事件（原因、消息、轮次、已花 token、改动文件、可继续），不是无声消失。
- **真源与发送视图分离**：会话真源是只追加的 `.linren/sessions/<id>.jsonl`（user/assistant/tool/plan/changes/checkpoint/compaction/usage 等事件），压缩只改发给模型的那份副本，真源字节永不回写；`changes` 事件在每轮工具执行后对比工作区快照，告知「这一轮实际改了哪些文件」。
- **轻量直连（备选 API 通道）**：除完整 agent 外，另有一条不经 Husk/Python 的 Kotlin 直连通道，复用已有的 OpenAI 兼容配置，**不挂工具、不读写文件、不执行命令**，只处理短文本简单问答、首轮会话标题、摘要 / 润色 / 翻译、报错解释；失败、超时或未配置时静默回落完整模式，回复标注「轻量直连」。

### 为什么是「指挥终端」而不是「一键魔法」

判断高危命令、规划多步脚本、读构建日志、分页查看大文件、根据真机预览报告修代码——这些动作都由 AI 通过真实工具完成，过程可见、可审计、可打断、可续跑。应用提供的是**完整的执行环境、工具契约和边界控制**，能力上限由你的设置决定。

---

## AI 指挥的 89 个工具

| 工具 | 用途 | 关键参数 / 行为 |
| --- | --- | --- |
| `exec` | 执行单行 `cmd` 或多行 `script` | `purpose` 中文说明用于审批与进度；`stop_on_error` 默认 true；脚本超命令数上限整段拒绝不执行 |
| `terminal_task` | 长任务终端执行 | 配合命令超时与检查点策略，适合安装/构建/测试长流程 |
| `workspace.list` | 列出 `work / inbox / preview` | 只读，返回文件名、相对路径、类型与大小，默认递归深度 3 |
| `workspace.read` | 原样保真读取文件 | `offset`（1-based）与 `limit` 分页，返回 `startLine/endLine/totalLines/eof/nextOffset`，按完整行截断 |
| `workspace.save` | 写入文件到 `work` 或 `inbox` | 覆盖写入前自动备份历史版本，可按审批档位先询问 |
| `workspace.save_html` | 免审批覆盖写最终 HTML | 落盘前结构自检：重复 id、重复容器、关键标签未闭合直接拒写 |
| `workspace.preview_html` | 准备 HTML 预览目录 | 传 `content` 或已有文件 `rel`，可逆、直接执行；权威源码落 `work/` 并返回 `workRel` |
| `workspace.combine` | 合并 ZIP 工程与 HTML 到 `~combo-` 预览目录 | **ZIP 导入必须走此路径联测**，不得用独立 `preview_html` 替代 |
| `workspace.preview_report` | 读取预览页回传报告 | 只读，返回 `verdict`、`denied`、`errors`、`layoutIssues`、`bridgeWarnings`、`interactive`、`device`、`viewport` |
| `workspace.pack` | 把 `work` 打包为 zip | 返回压缩包文件名与大小 |
| `workspace.restore` | 恢复文件到历史版本 | `version` 可选，默认最近一版 |
| `workspace.inspect` | 检查工作区结构与大小 | 只读 |
| `plugin.invoke` | 调用插件工具（APK / exe 构建） | `pluginId` / `tool` / `params` / `timeout`；APK 构建类默认 600 秒；**受封装授权门槛约束** |
| `device.info` | 查看设备信息 | 只读，含物理屏与该会话最近一次预览的实测视口 |
| `runtime.status` | 查看运行时与资源状态 | 后端、版本、设备、安全策略、超时/检查点策略，只读 |
| `system.recover` | 系统恢复与自愈入口 | 按审批档位执行 |
| `search` | 联网检索 | 自定义 endpoint 优先 + 备用双通道并行 |
| `github` | 拉取 GitHub 文件 | 源站与镜像并行竞速，保留优先顺序 |
| `plan_confirm` / `ask_user` | 计划确认 / 一次一问 | 需要用户决策时停下来，单选、多选或自由输入 |

表内为 **19 个 Linren 原生工具**；另有 **70 个 Heracles 兼容能力工具与技能工具**（文件读写/搜索、`edit`/`apply_patch`、`run_shell_command`、文档/表格/图表、git 系列、`activate_skills`/`deactivate_skills`/`install_skill`、记忆与导出等），统一登记在同一工具表并受同一审批门禁与工作区边界约束。清单与风险分级见 `app/src/main/assets/linren/agent/heracles_runtime.py`。

---

## Token 消耗为什么可控

设计原则是：**在设置边界内让 AI 放开手脚，不为了省 Token 把任务拖得更复杂、更慢，反而更费 Token。**

1. **前缀缓存友好**：system 只放跨任务字节稳定的静态提示词；会话 id、审批模式、环境约定等易变内容独立为 system 之后的 `【运行时环境】` 消息；三层长期记忆（global → workspace → session）排在它后面，越稳定越靠前。缓存命中按 `cached / promptTokens` 统计，兼容 DeepSeek / OpenAI / Anthropic 三种上报字段，未上报时明确显示「不可用」。
2. **单阈值一次性压缩**：占用达到窗口 85% 才触发，一次流水线压到低水位（60%）：清白名单读类工具的老输出 → 压老 tool\_calls 超长参数 → 确定性会话记忆摘要（本地规则、零 API）→ 确定性重置保留最近 3 轮；每一步都核验「token 真的变小」，否则回滚该步；压完仍 ≥90% 则中止本轮并报 `CONTEXT_COMPRESS_FAILED`。低于阈值时一个字节都不改。
3. **工具契约统一**：`dispatch` 入口先校验参数（未知键/缺必填直接拒绝），返回统一 `{ok, isError, data, error, meta{tool,durationMs}}`；工具表另有预算门禁（总量 ≤30000 字符、单工具描述 ≤900 字符）。
4. **工具结果默认不压缩**：成功命令仅在 stdout/stderr 全空时回 `cmd ✓`，有输出按「工具结果回灌上限」保真回传；需要再省 Token 可在设置里开启智能压缩。
5. **大文件分页保真**：`workspace.read` 成功结果原样回传，超上限按完整行截断并给 `nextOffset`，AI 可分页续读。
6. **并行只读工具**：一轮内多个互不依赖的只读工具并行执行（默认 8，最高 16），减少串行等待轮次。
7. **上限由用户决定 + 真实用量明细**：回灌上限、单次脚本字符、并行工具数、单轮输出与命令超时都是可见设置项；设置页显示真实生效值与用量。

> \[!NOTE\]
> 一次完整 AI 辅助流程的 Token 消耗取决于任务复杂度、所选模型与设置的上限；具体花费以你的模型服务商计费为准。

---

## 执行与上限：全部在设置里可调

### 执行方式（三档）

| 模式 | 行为 | 适用 |
| --- | --- | --- |
| `single` | 一轮一问，每次只推进一条动作，看结果再决定下一步 | 保守档，需逐步把控时开启 |
| `batch`（默认） | 动态规划批量：一轮最多一次规划 N 条工具调用（N = 并行只读工具数）；只读工具并行，exec 按序执行并统一回灌 | 默认档，减少往返与绕路 |
| `script` | 前置完整脚本：先把完整 `.sh` 写进工作区（`set -e`、关键结果单行 echo），再一次 `bash` 执行 | 长流程安装/构建/测试，脚本可见可复跑 |

### 结果压缩（三档）

| 模式 | 行为 |
| --- | --- |
| `smart` | 去 ANSI 进度条、折叠重复行，保留首尾 + 错误/关键行 + 省略统计；单条回灌上限严格遵循「工具结果回灌上限」（默认 16000 字符），`workspace.read` 原样保真 |
| `max` | 极限压缩，单条回灌上限压到 900 字符，适合超长构建/安装日志（细节用 `workspace.read` 分段读） |
| `off`（默认） | 不折叠工具输出，让 AI 看全上下文；仅按「工具结果回灌上限」保真截断，`workspace.read` 原样保真 |

### 运行上限（默认值与范围）

| 设置项 | 默认 | 范围 | 说明 |
| --- | --- | --- | --- |
| 最大工具轮次 | 80 | 4–1000 | 每轮 = 一次模型往返；手动「继续」时额度用尽会自动再放宽 20 轮 |
| 单任务工具步数 | 200 | 10–2000 | 任务内所有工具/命令调用总次数；继续时用尽自动再放宽 40 次 |
| 单次脚本内部步数 | 100 | 5–200 | `exec`/`terminal_task` 一次最多执行的顶层命令数（注释、heredoc 正文、续行不计）；超限整段拒绝不执行 |
| 单次脚本字符上限 | 16000 | 8000–32000 | 单条 exec 脚本/命令的字符数上限，长脚本放得下 |
| 工具结果回灌上限 | 16000 | 500–30000 | 单条工具结果回灌给 AI 的字符数；快捷档 4000 / 8000 / 12k / 16k |
| 上下文累计预算 | 32000 | 8000–128000 | 历史+工具消息 token 上限；快捷档 32k / 64k / 96k / 128k |
| 并行只读工具数 | 8 | 1–16 | 同轮并行只读工具上限；exec 命令仍按序执行 |
| 单轮最大输出 tokens | 8192 | 512–16384 | `max_tokens` 上限；被长度截断时自动翻倍放宽一次 |

> 上下文保留工具全文的最近条数随预算提升：32k 保留 6 条，64k 保留 8 条，96k 及以上保留 12 条。设置还提供\*\*「重任务高强度一键给满」\*\*预设：权限全开 + 200 轮 / 600 步 + 16000 字符脚本 + 并行 16 + 回灌 16000 + 96k 上下文 + 单轮 16384 + `batch` + 关闭压缩 + 1800s 超时。另提供「压缩最新工具参数」开关（默认关闭）：开启后才把刚写入的整份 HTML/脚本压成占位以省 Token；关闭时 AI 能看见自己写过的完整源码。

---

## APK 封装：方式与多样性

最容易混淆的是「套壳」和「真正编译」，这里分清三条标准路径以及重型依赖的扩展方式。**所有封装都要求用户本轮明确授权，且预览联测通过。**

### 1. 纯 HTML 直接封装（约 2 分钟）

把 HTML/JS 资源直接封装为可安装 APK，适合单页应用、演示页、小工具。

### 2. HTML / WebView 套壳 APK（首次约 10 分钟，复用后约 3 分钟）

内置 `linren_apk_builder` 插件完成预检、构建、签名与校验：

- 仅加载内置本地资源，外链默认拦截；
- 页面可通过 `window.LinRenHost` 申请相机 / 麦克风 / 定位 / 通知 / 剪贴板等 Android 权限，`linren.json` 的 `permissions` 同时进 AndroidManifest 与运行时桥；
- v1.2.5 起封装产物内置完整权限桥，预览与安装后行为一致；工具链首次准备，之后长期复用。

### 3. AI 辅助本地生成标准 APK（非 HTML 套壳）

**这是「正经地做非 HTML 的 APK」**：AI 在终端里编写/修改真实工程源码、安装构建依赖、调用 Java / aapt2 / d8(r8) / zipalign / apksigner 等工具链完成**真实编译与签名**，产出标准 Android 安装包，而不是把网页塞进 WebView。

- 实测约 **20 MB** 的原生 Kotlin/Java 工程：**首次约 30 分钟**（含安装各类依赖），复用工具链后**约 5 分钟**；整个封装过程**应用内存占用不到 1.5 GB**（建议设备最高预留 5 GB 内存）。
- 工具链按需安装并长期复用到 `~/.linren/toolchain`，**不下载整套 Android SDK / NDK / Gradle**。
- AI 可通过 `plugin.invoke` 与 `exec` 直接调用预检、构建、签名校验全流程。

### 4. 重型 Android 依赖怎么落地（手工拼装，不是绝对做不到）

策略红线只有一条：**不整套下载 Android SDK / NDK / Gradle 发行包**，改用按需组件手工拼流水线：

| 依赖 | 可行做法 |
| --- | --- |
| Kotlin | `kotlinc` / kotlin-compiler jar 编译，再由 `d8` 收尾 |
| AndroidX / Maven | 解析 POM、从 AAR 抽 `classes.jar`、`aapt2` 合并 res、手写 R 类 |
| Jetpack Compose | Compose 编译器插件 jar，minSdk 抬到 24 |
| NDK / JNI | `clang` 交叉编译 aarch64/arm 的 `.so` 放 `lib/` |

### 空间说明

> \[!WARNING\]
> **应用本体约 120 MB**。认真做**非 HTML 的 APK 封装**（安装完整构建环境、各类功能代码与依赖）建议**最多预留约 10 GB**；并不是必然占用 10 GB，按实际安装内容而定。应用本身具备压缩与清理能力，**一般日常工作顶多 1 GB 左右就够用**。v1.2.5 发布 APK 经依赖清理与 R8 收缩后为 41,083,451 bytes（arm64，unsigned），调试包 55,976,896 bytes（含离线运行时）。

---

## Windows exe 封装：能产出，但不能手机运行验证

v1.2.5 新增内置插件 `linren_exe_builder-1.0.0.zip`，可在手机 guest Linux 里跨平台产出 Windows 可执行文件：

| 输入 | 路线 | 产物 |
| --- | --- | --- |
| HTML / 网页 | Electron Windows 预编译包（v28.3.3 win32-x64） | 可运行的桌面目录 / exe（约 10–20 分钟，体积较大，最稳） |
| C / C++ 源码 | `mingw-w64` 交叉编译，可选 `nsis` | `.exe`，可选 `Setup.exe` 安装包（轻量、快） |

- 统一做 **PE 文件头静态校验**（MZ / PE 签名 / Machine / PE32+ / Subsystem），确保产物结构完整；`installer=true` 时额外生成 NSIS 安装脚本与 Setup.exe。
- **必须明确：不能在 LinRen 内运行或预览 exe。** 当前 guest 没有 wine、X11 或 Windows PE 加载器，平台也不提供系统截图与无障碍句柄；`LinrenWorkspace.kt` 对二进制文件直接提示无法文本预览。因此手机侧只负责**产出 + 静态校验**，实际可用性、界面与兼容性**必须拷到 Windows 设备上实测**。
- Electron 预编译包、mingw-w64 与 NSIS 需在真机 guest 联网按需安装；Rust/Tauri 可试但容易卡，Python/Java 打包 Windows exe 基本走不通。

---

## 动态测试与 ZIP 导入联测

「边做边测」是 AI 与终端结合后最有价值的一环：AI 不只是写完代码就交差，而是要在真机视口里把结果跑通。

### 1. 真机视口预览

- 预览资源由 WebView `shouldInterceptRequest` 直接从应用私有目录读取（虚拟 https 源 `preview.linren.local`），**不经过网络或本机 HTTP 服务**；本机 agent 地址只作为本地文件缺失时的单次回退。
- 设备尺寸分三层：物理屏像素 / 物理屏 CSS dp、Linren 应用窗口 dp、预览 WebView 实测视口（`innerWidth×innerHeight`、dpr、安全区）。`device.info` 同时返回物理屏参数与该会话最近一次预览的实测视口。
- 应用内 WebView 全屏运行，按真机视口自适应，不是桌面缩略图。
- `window.LinRenHost` 提供 Android 权限桥：相机、麦克风、定位、通知、剪贴板等可真实申请与验证；按 `linren.json` 声明预申请首个未授予权限，封装出的 WebView APK 也内置同一套桥。

### 2. ZIP 导入 → 合并联测（v1.2.5 重点修复）

导入 ZIP 后不再另起独立 HTML 预览冒充联测，而是：

1. 先看包内结构（`unzip -l` / `workspace.list`），找到可用 HTML；
2. 由 `workspace.combine` 把 ZIP 资源与 HTML 合并到 `~combo-` 预览目录，**在同一目录内加载 ZIP 原始相对资源**；
3. 在应用内真机 WebView 打开该合并目录，触发 `LinRenHost` 权限桥与 DOM 交互探针；
4. 读取 `workspace.preview_report`，有 `verdict` 异常、`bridgeWarnings`、`layoutIssues` 或页面自报失败就改 `work/` 权威源码并重新预览复测；
5. **只有用户明确要求封装、且联测已通过时**，才放行 APK 封装。

### 3. 自动回传问题报告

预览页运行期间实时采集并结构化回传：

| 报告字段 | 内容 |
| --- | --- |
| `verdict` | 总体判定（`ok` 或异常） |
| `errors` | JS 报错、`console.error`、权限桥未实现（`unsupported` / `Method not found`）、页面自报失败 |
| `denied` | 权限拒绝事件 |
| `layoutIssues` | 布局溢出、页面自检失败文本（如「发现 N 个问题」）、可见交互控件统计 |
| `bridgeWarnings` | 权限桥兼容警告（v1.2.5 新增，计入问题判定） |
| `interactive` | 可见可交互控件统计（v1.2.5 新增 DOM 探针） |
| `device` / `viewport` | 真机视口与设备信息（含 `innerWidth/innerHeight`、dpr、安全区、原生 WebView 壳尺寸） |

AI 通过 `workspace.preview_report` 读取完整报告；预览问题属于本地可逆修整，关闭预览后自动把报告交给 AI 读报告、改 `work/` 权威源码并重新预览（可随时停止），不再用「要不要修复」的确认条打断。若 `verdict` 不为 `ok` 或仍有 `layoutIssues` / `bridgeWarnings`，不允许宣称「代码正确 / 已通过」，必须继续修并重新预览验证。

### 4. 终端侧动态测试

- 文件浏览器里 `.html` 直接预览，`.py / .sh / .js / .json` 走终端命令执行。
- 命令成功输出按预算保真回传并支持分页续读；脚本超过命令数上限整段拒绝，不半途执行造成脏状态。
- 长任务执行期间工具卡持续计时；取消立即中断当前命令与上游流。
- 测试产物落在会话临时区 `$LINREN_SCRATCH`，指令结束自动清空，不污染工作区。

### 5. 完整闭环

```text
描述需求 / 导入 ZIP → AI 在终端写源码与资源 → ZIP+HTML 合并后在应用内真机预览
   → 报错 / 布局 / 权限报告回传 → AI 修复并重新预览验证
   → 用户明确要求封装 → 封装 APK / Windows exe → 安装并继续用真机反馈迭代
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

以下为 1.2.5 口径的真机实测参考，实际耗时随网络、依赖数量、机型与所选模型变化：

| 场景 | 首次 | 复用工具链 / 依赖后 | 备注 |
| --- | --- | --- | --- |
| AI 辅助本地生成**标准 APK**（非 HTML 套壳，约 20 MB 原生 Kotlin/Java 工程） | 封装并安装各类依赖 **约 30 分钟** | **约 5 分钟** | 整个封装过程应用内存占用**不到 1.5 GB**，建议设备最高预留 **5 GB** |
| HTML / WebView **套壳 APK** | 总装 **约 10 分钟** | **约 3 分钟** | 工具链缓存复用 |
| 纯 **HTML 直接封装** | **约 2 分钟** | — | 最轻量出包路径 |

| 空间项 | 数值 |
| --- | --- |
| 应用本体（安装并展开环境后） | 约 120 MB |
| v1.2.5 发布 APK（arm64，R8 收缩后，unsigned） | 41,083,451 bytes |
| v1.2.5 debug APK（含离线运行时） | 55,976,896 bytes |
| 非 HTML 完整封装建议预留上限 | 最多约 10 GB（按需，不必然占满） |
| 一般日常工作所需 | 通常 1 GB 以内 |

> 实机已完整跑通两条封装链路并签名验签：HTML → WebView 套壳 APK、AI 现场写 Java 工程 → 原生 APK。两者均为最小功能验证样本，证明工具链与流程闭环成立，不代表能力上限——真实工程引入 AndroidX / Compose 等依赖后产出的是二十 MB 级安装包。

---

## 使用明细（快速上手）

1. **配置模型**：设置 → AI 与模型配置，填写 Base URL、API Key、模型（可拉取模型、测试连接）；密钥只保存在设备本地。
2. **新建会话**：描述需求；可附加文件，或导入 ZIP/HTML 到当前会话工作区。
3. **对话与执行**：AI 调用终端、读写文件、预览与联网工具；不可逆命令先询问确认，可按习惯选择免确认档位。
4. **预览自测**：ZIP+HTML 合并后在应用内本地预览，报错 / 布局 / 权限问题自动回传并交给 AI 修复，循环验证。
5. **封装 APK**：确认预览联测通过后，明确告诉 AI「封装成 APK」；可选纯 HTML 直接封装、HTML 套壳，或让 AI 在终端编译标准 APK；完成后签名校验并产出安装包。
6. **封装 Windows exe**（实验）：明确要求生成 `.exe` 后，由内置 `linren_exe_builder` 走 Electron 或 mingw-w64 路线产出并做 PE 静态校验；**请到 Windows 设备上实测可用性**。
7. **调整上限**：设置 → 上限与预算可调整轮数、步数、上下文、回灌上限、脚本字符、并行工具数、单轮输出与命令超时；重任务可一键套用预设。
8. **停止 / 继续**：任务小格上的停止键随时停当前步骤；达到上限保留断点，调大上限后继续。
9. **存储清理**：设置 → 存储治理查看占用并清理可再生缓存；工作区文件按需导出或归档。

---

## 适用边界与已知限制

**适合**

- 想在手机上让 AI 完整做完一个工程：写代码、装依赖、编译、预览自测、出 APK。
- 愿意接受「首次慢、后续快」，用可控 Token 成本换取少来回、少操心。
- 需要真机视口与权限验证，而不是只看代码生成结果。

**不适合 / 限制**

- 追求秒级响应、即时预览的轻量编辑场景（首次环境准备与编译本身需要时间）。
- **Windows exe 只能在手机内产出并做 PE 静态校验，无法在手机内运行或预览**；Electron 预编译包、mingw-w64 与 NSIS 需在真机 guest 联网安装。
- 仅支持 **arm64-v8a / Android 8.0（API 26）+**；`targetSdk` 固定为 **28**，请勿升级：Android 10 起 `targetSdk >= 29` 禁止执行应用数据目录里的可执行文件，内置 Linux 运行时将无法启动。
- `linren-xrun` 依赖 guest 内额外安装 `qemu-user`（提供 `qemu-x86_64`），未预装，按需 `apt-get install -y qemu-user`。
- 需自备 OpenAI 兼容 API 的 Base URL 与 API Key（如 DeepSeek、硅基流动等）；应用不内置任何模型服务或密钥。
- Android 侧 Kotlin / AndroidX / Compose / NDK 需手工拼装流水线（不整套下载 SDK/NDK/Gradle），耗时与出错率高于标准两路径；平台不提供系统截图与无障碍句柄。
- 运行时通过 apt / pip / npm 安装的第三方包由用户自行获取，其安全性与许可由上游负责。

---

## 构建、签名与 CI

要求：JDK 17+、Android SDK platform 37.2（compileSdk 37，minor 2）+ build-tools 37.0.0、Gradle 9.9.4（通过 `./gradlew`）。

```bash
git clone https://github.com/z2644859678-code/linren-terminal.git
cd linren-terminal
python3 -m unittest discover -s tests -t .   # 713 项，标准库即可运行，CI 同此命令
python3 tools/selfcheck/run_checks.py       # 4/4 门禁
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

GitHub Actions 工作流 `.github/workflows/build-apk.yml` 会在 push 到 `main` 或手动触发时运行测试、构建签名 APK 并上传 artifact；签名材料通过 Secrets `LINREN_KEYSTORE_BASE64`、`LINREN_STORE_PASS`、`LINREN_KEY_PASS`、`LINREN_KEY_ALIAS` 注入，未配置齐全会直接输出 debug 包。发布步骤与上架清单见 [docs/RELEASING.md](docs/RELEASING.md)。

---

## 目录结构

```text
app/src/main/
├── java/com/linren/terminal/    Android 宿主（Compose 主屏、设置、工作区、预览、服务）
├── res/                         图标与主题资源
└── assets/
    ├── husk/arm64-v8a/          Husk 运行时与 Ubuntu base rootfs（第三方，底层保留原名）
    └── linren/
        ├── agent/               本地 agent（Python 标准库）+ Heracles 兼容能力层
        │   └── bundled-plugins/ 内置 linren_apk_builder 与 linren_exe_builder
        ├── guest/               首次启动与引导脚本（含 linren-xrun）
        └── runtime/             离线 Python 3.12 运行时
ai-elements-*/                   内置 Compose 对话组件库（源码内置）
tests/                           guest 侧 Python 回归测试（713 项）
docs/                            发布与维护说明
LICENSES/                        第三方许可证原文与 Ubuntu 逐包版权声明
```

---

## 许可证与署名

本项目原创代码采用 **Apache License 2.0**（`Copyright 2026 linren & WorkBuddy`，见仓库 [LICENSE](LICENSE) 与 [NOTICE](NOTICE)）；**LinRen 终端由 linren 与 WorkBuddy 共同创作**。内置的两个插件包 `linren_apk_builder-1.0.35.zip`、`linren_exe_builder-1.0.0.zip` 亦为本项目原创，按同一许可证提供。

下面按「是否修改、改了什么」如实列出随 APK 分发或编译进 APK 的第三方内容；逐包版权原文、许可证全文与对应源码获取方式见随 1.2.5 提供的 [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md)、[NOTICE](NOTICE) 与 [LICENSES/](LICENSES/)。

### 随 APK 分发的第三方组件

| 组件（版本 / 来源） | 许可证 | 是否修改及具体改动 |
| --- | --- | --- |
| **Husk runtime 0.0.49**（shell-only, arm64，commit `eb7fb73f0d27`，戏山 xishanp，https://github.com/xishanp/Husk） | Apache-2.0 | **已修改**（按 §4(b) 标注）：只取上游 shell-only 子集（未含 PanVK/Turnip GPU、音频、相机、桌面、locale 等组件）；`husk-init`、`husk-ldconfig`、`husk-logd`、`husk-su`、`husk-symlinks`、`husk-usermgr` 经 `strip` 去符号；`install-husk.sh` 按 LinRen 适配（宿主机 DNS 发现写入 `/etc/resolv.conf`、跳过可选组件检查）；`RUNTIME-IDENTITY` 按实际分发内容重写。上游 NOTICE 逐字副本见 `NOTICE`；修改后文件仍按 Apache-2.0 发布 |
| **Husk loader **`libld.so` 与 **glibc **`libc.so.6`（Husk 0.0.49 / Ubuntu 24.04 `libc6` arm64） | LGPL-2.1-or-later（`libld.so` 中 Husk 自有 path-shim 部分为 Apache-2.0） | **未修改**，与上游资产字节一致；对应源码来自 GNU C Library、Ubuntu 归档与 Husk 上游 commit `eb7fb73f0d27` |
| **Ubuntu 24.04 (noble) base rootfs**（`ubuntu-base-arm64.tgz`，91 个 dpkg 包，Canonical / Ubuntu 归档） | 逐包混合许可（GPL / LGPL / MIT / BSD / Apache 等） | **未修改**；88 份逐包 `/usr/share/doc/<pkg>/copyright` 原文与 91 包版本清单见 `LICENSES/ubuntu-base-24.04/` |
| **离线 Python 运行时**（CPython 3.12.3，Ubuntu 24.04 的 11 个 deb 包） | Python-2.0（PSF）/ MIT / GPL-3.0-or-later / public domain / MPL-2.0 等 | **运行文件未修改**：解包后仅删除文档、测试、venv 等非运行必需文件；逐包版权原文与版本清单见 `LICENSES/python-runtime-3.12.3/` |
| **Tailwind CSS v3.4.17**（Play CDN 构建，Tailwind Labs） | MIT | **未修改**，保留上游版权与 MIT 标记；预览时把 `cdn.tailwindcss.com` 替换为本地 `/api/linren-vendor/tailwindcss.js`，离线可用，原文见 `LICENSES/Tailwind-MIT.txt` |
| **Material Symbols Rounded**（weight 400，Google，`google/material-design-icons`） | Apache-2.0 | 由本项目 `tools/generate-icons.py` 从上游提取并生成 `AiIcons.kt` 中的 Kotlin 矢量路径；**未分发上游字体文件**，文件头保留来源标注 |
| **ai-elements-kotlin**（`ai-elements-chat`、`ai-elements-core`、`ai-elements-ui`，JuneLeGency，https://github.com/JuneLeGency/ai-elements-kotlin） | Apache-2.0 | **裁剪内嵌**：移除 `ai-elements-genui` 与 `harness-*`，保留 `dev.ai.elements.*` 包名与所保留文件的上游版权头；自 1.2.4 起 `ai-elements-core` 的 `ProviderProfile` / `OpenAiChatBackend` 被 `LinrenLite` 轻量直连复用（工具列表恒为空），SubAgents / AgentLoop / MCP / OAuth 未引用。其中 `AssistantAvatar.kt`（Canvas 绘制的 LinRen 头像）为本项目**原创新增**，不属于上游源码 |
| **Kotlin / AndroidX / Jetpack Compose / OkHttp / Jsoup / Commons Compress / AG-UI Kotlin / markdown renderer / highlights / SnakeYAML 等** | Apache-2.0 / MIT（详见清单 §4） | **未修改**，通过 Gradle 依赖编译进 APK，版本见 `gradle/libs.versions.toml` |

### 图标与商标

- **桌面图标**：`app/src/main/res/mipmap-*/ic_launcher*.webp` 由仓库所有者用本地部署、NPU 上运行的 QteaMix 动漫 Q 版生成模型生成（steps 20 / CFG 7.0 / seed 2280274804 / 2048×2048），再裁切/缩放为 Android 自适应图标；未复制第三方图片，模型权重不随仓库或 APK 分发。图标按本项目 Apache-2.0 提供，不对可能形似的第三方角色或商标元素主张权利。
- **界面矢量小图标**：仅指上述 Material Symbols Rounded，与桌面图标来源完全不同。
- **商标**："Android"（Google LLC）、"Ubuntu"（Canonical Ltd.）以及界面中出现的 "DeepSeek"、"OpenAI"、"SiliconFlow" 等为各自权利人商标；本项目与上述上游和 API 服务商无隶属、背书或赞助关系，`api.deepseek.com` 等只是用户可配置的 API 地址默认值，不构成商标授权。

### 不随 APK 分发、由设备内按需获取的工具链

本节内容**不在本 APK 或插件包内**，由用户在设备内组装 APK / exe 时自行下载或经 apt 安装，对应许可由上游负责：

| 用途 | 按需获取的组件 | 许可证 |
| --- | --- | --- |
| 设备内组装 APK（`linren_apk_builder`） | `openjdk-17-jre-headless`、`aapt`、`android-sdk-platform-23`、`zipalign`、`apksigner`、`ecj`、`r8`（d8）、`apksig` | OpenJDK：GPL-2.0 with Classpath Exception；ecj：EPL-2.0；r8/apksig：BSD-3-Clause / Apache-2.0；Android SDK 组件：Android SDK 许可条款 |
| 设备内组装 Windows exe（`linren_exe_builder`） | Electron `v28.3.3` win32-x64 预编译包；`gcc-mingw-w64-x86-64` / `g++-mingw-w64-x86-64`；`nsis` | Electron：MIT（其内含 Chromium 为 BSD-3-Clause 等、Node.js 为 MIT，详见 Electron 包内 `LICENSE` 与 `LICENSES.chromium.html`）；mingw-w64/GCC：GPL-3.0 with Runtime Library Exception 及 MinGW-w64 头文件/运行库各自上游许可（BSD-3-Clause / MIT / LGPL 等）；NSIS：主体 zlib/libpng，bzip2 模块 bzip2 许可，LZMA 模块 CPL-1.0 |

> 若把生成的 Windows 便携目录或 `Setup.exe` 再对外分发，需随成品保留 Electron 预编译包自带的 `LICENSE` 与 `LICENSES.chromium.html` 等许可与署名文件；本项目提供生成与 PE 静态校验能力，不替用户履行再分发义务。

### 历史移除与未复制声明

- **PRoot / talloc**：仅 1.0.43 及更早版本分发（Termux PRoot，GPL-2.0；talloc 2.4.3，LGPL-3.0）；**自 1.1.0 起已移除**，1.2.5 APK 不含相关 `.so`，仅保留历史归属与源码获取说明于 `LICENSES/PRoot-NOTICE.txt`。
- **Husk GPU/图形驱动快照**：上游 NOTICE 中的 PanVK / Mesa / SPIR-V / Wayland 驱动与 GPU probe 工具**未分发**（`RUNTIME-IDENTITY` 记为 `missing`）；`NOTICE` 中出现它们仅因 Apache-2.0 §4(d) 要求逐字复制上游 NOTICE。
- **Heracles 兼容层**：`heracles_*.py` 为本项目独立实现的命名/能力对齐层，**未复制** Heracles（GPL-3.0）源码，因此不含 GPL-3.0 代码。

**致谢**：Husk 运行时（戏山 xishanp）、Ubuntu / Canonical、CPython（Python Software Foundation）、ai-elements-kotlin（JuneLeGency）、Tailwind CSS（Tailwind Labs）等开源组件与依赖库。

> \[!NOTE\]
> 文中耗时与内存数据来自真机实测，供参考；实际表现随网络、依赖数量、机型与所选模型变化。若仓库中仍保留旧版本的历史清单，请以随 1.2.5 提供的 `THIRD_PARTY_NOTICES.md`、`NOTICE`、`LICENSES/` 为准同步更新。

> 开发者：linren（GitHub `z2644859678-code`） · 与 WorkBuddy 共同创作 · 开源仓库：[https://github.com/z2644859678-code/linren-terminal](https://github.com/z2644859678-code/linren-terminal)
