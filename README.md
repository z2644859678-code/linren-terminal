# LinRen-Terminal-v1.2.5-github-release

# linren-workbuddy（LinRen 终端）v1.2.5

**一台装在手机里的「AI 指挥终端」。** 你用自然语言描述目标，AI 在手机本地的 Linux 环境里写命令、读写文件、安装依赖、编译打包、打开真机预览并自测，最后在**你明确授权且测试通过**后把可安装的 APK 或可用成果交给你。不依赖电脑、Termux、外部网页服务或 root 权限；应用侧文件与产物统一采用 `linren` 命名，底层第三方组件（Husk、Ubuntu 等）保留原名。

> 版本：**v1.2.5**（versionName `1.2.5` / versionCode `80` / guest 脚本 revision `1.2.5-native-rt39`）· 发布日期：2026-12-31 · 上一版：v1.2.4（code 79）
> 回归测试 **713 项全通过**，自检门禁 **4/4**。

> [!IMPORTANT]
> **先说清楚速度**：它不是「秒出结果」的生成器。约 **20 MB** 的原生 Kotlin/Java 工程由 AI 辅助在手机本地编译出**标准 APK（非 HTML 套壳）**：首次含安装各类依赖**约 30 分钟**，复用工具链后**约 5 分钟**；整个封装过程应用内存占用约 **800 MB**，较早期方案大幅缩减，当前口径为不到 **1.5 GB**，建议设备最高预留 **5 GB 内存**更稳。HTML/WebView 套壳 APK 首次约 10 分钟、复用后约 3 分钟；纯 HTML 直接封装约 2 分钟。慢主要慢在首次环境准备与下载，缓存命中后快数倍。换来的是在手机本地真正做完一件工程的能力。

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
   - 关于页统一开发者、仓库与致谢；实测耗时与内存口径全文档对齐（约 20 MB、首次约 30 分钟 / 复用约 5 分钟、峰值约 800 MB、当前口径不到 1.5 GB、建议预留 5 GB、不写费用）。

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
| **x86_64 兼容** | `linren-xrun` 经 `qemu-x86_64` 运行 x86_64 二进制（需自行安装 `qemu-user`） |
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
