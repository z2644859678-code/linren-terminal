# 开源合规自查报告

本文件记录 LinRen Terminal 1.0.22 公开发布前的源文件、许可证、凭据与构建检查。它不是法律意见；第三方版权和图标来源声明依据随包文件及项目方提供的来源信息记录，不能替代权利人授权核验。

## 一、对照开源分发标准的逐条结论

| # | 标准义务 | 落地文件 | 状态 |
|---|---|---|---|
| 1 | 明确的许可证，GitHub 可识别 | `LICENSE`（Apache-2.0 标准全文） | 完成 |
| 2 | 版权人声明 | `NOTICE` 首行 `Copyright 2026 linren` | 声明已记录；身份与授权未独立核验 |
| 3 | 随再分发附许可证副本（Apache §4a） | `LICENSE`、`LICENSES/Husk-Apache-2.0.txt`、`LICENSES/LGPL-2.1.txt`、`LICENSES/GPL-2.0.txt` | 完成 |
| 4 | 保留版权/专利/商标/归属声明（§4c） | `NOTICE`（含上游商标声明） | 完成 |
| 5 | 逐字复制上游 NOTICE（§4d） | `NOTICE` 内嵌 `LICENSES/Husk-NOTICE.txt` 逐字节副本 | 完成，已用程序校验包含关系 |
| 6 | 标注被修改的文件（§4b） | `THIRD_PARTY_NOTICES.md` §2.1 | 完成（实证：上游资产未修改，故无需"已修改"标注） |
| 7 | 逐组件归属清单（名称/版本/作者/许可/来源/修改状态） | `THIRD_PARTY_NOTICES.md` | 完成 |
| 8 | Ubuntu base 逐包版权原文 | `LICENSES/ubuntu-base-24.04/copyright/`（88 个）+ `packages.tsv`（91 包） | 完成，直接解包提取 |
| 9 | LGPL / GPL 对应源码获取方式 | `NOTICE` Addendum、`LICENSES/README.md` | 完成（上游归档 + 精确版本号） |
| 10 | 明确"未分发"边界，避免误承担/误声明义务 | `THIRD_PARTY_NOTICES.md` §2.3、§4；`NOTICE` Addendum | 完成 |
| 11 | 商标与非隶属声明 | `NOTICE` 上游原文 + Addendum、`README.md` | 完成 |
| 12 | 贡献者条款与合规门禁 | `CONTRIBUTING.md`、`.github/PULL_REQUEST_TEMPLATE.md` | 完成 |
| 13 | 行为准则 | `CODE_OF_CONDUCT.md`（原创文本，不引入第三方许可） | 完成 |
| 14 | 安全与凭据政策 | `SECURITY.md` | 完成 |
| 15 | 忽略规则，防止凭据/产物入库 | `.gitignore` | 完成 |
| 16 | 项目说明、构建步骤、已知限制、免责 | `README.md` | 完成 |
| 17 | issue / PR 模板 | `.github/ISSUE_TEMPLATE/`、`.github/PULL_REQUEST_TEMPLATE.md` | 完成 |
| 18 | CI 构建与安全签名 | `.github/workflows/build-apk.yml`、`app/build.gradle.kts` | 无默认签名口令；未配置私钥时只构建未签名验证包 |
| 19 | 应用图标的来源与授权说明 | `NOTICE` "Application icon" 段、`THIRD_PARTY_NOTICES.md` §5.1、`README.md` | 来源声明已记录；生成过程与授权未独立核验 |

## 二、实证依据

- `app/src/main/assets/husk/arm64-v8a/RUNTIME-IDENTITY`：`version=0.0.49`、`commit=eb7fb73f0d27`、`variant=shell-only`，且 `panvk_driver_sha256` / `pipewire_plugin_sha256` / `icd_sha256` 均为 `missing` → 证明 GPU 组件未分发。
- `LICENSE` 与 `LICENSES/Husk-Apache-2.0.txt` 字节一致；`LICENSES/Husk-NOTICE.txt` 与根目录 `NOTICE` 中的 Husk NOTICE 副本应逐字一致。
- `ubuntu-base-arm64.tar.gz`：`var/lib/dpkg/status` 得 91 个包，`usr/share/doc/*/copyright` 得 88 个文件（约 1 MB），全部解包到 `LICENSES/`。
- `app/build.gradle.kts` 无 `dependencies` 块，前端无 CDN / 第三方 JS/CSS 引用 → 无遗漏的运行期依赖义务。
- `LICENSES/Husk-Apache-2.0.txt` 与 `/usr/share/common-licenses/Apache-2.0` 一致，为标准文本，GitHub 可自动识别为 Apache-2.0。

## 三、发布准备改动与验证边界

- 构建链路移除了默认签名口令：未配置 keystore 时产出未签名验证包；配置 keystore 时要求显式提供 keystore、口令和别名。
- agent 静态 HTML 中的运行时 token 仅在请求携带有效 `X-Linren-Token` 时注入；Android 宿主从应用私有目录读取 token 并在加载前端时提供该请求头。匿名静态页面请求不应收到 token。
- `README.md`、`SECURITY.md`、`THIRD_PARTY_NOTICES.md` 和本文件已同步签名行为与发布步骤。
- 其余功能代码及 Husk / Ubuntu 第三方运行时资产未作修改。完整 APK 构建和签名状态应以本次 GitHub Actions 结果为准；当前仅完成源码审查，尚未把任何构建结果标为通过。

Apache-2.0 §4(d) 允许在随衍生作品提供的源码或文档中保存 NOTICE 归属信息；GitHub Release 应同时附带 `LICENSE`、`NOTICE`、`THIRD_PARTY_NOTICES.md` 和 `LICENSES/`。

## 四、上传到 GitHub 的操作清单

1. GitHub 链接占位符已替换为 `z2644859678-code/linren-terminal`。版权与图标来源文字按随包声明保留，公开前仍需权利人确认其准确性。
2. 签名密钥不入库；CI 无私有签名 Secrets 时产出未签名验证包。签名正式发行版需配置独立且受控的 keystore、口令和别名，不使用共享/公开口令。
3. 初始化并推送：
   ```bash
   git init -b main
   git add .
   git status --short          # 确认无 *.jks / *.apk / build/ / .gradle/
   git commit -m "Initial open source release with license compliance files"
   gh repo create <name> --public --source=. --remote=origin --push
   ```
4. 仓库设置：开启私有漏洞报告（Security → Report a vulnerability）、按需开启 Discussions；只有计划签名发布时才配置 `LINREN_KEYSTORE_BASE64`、`LINREN_STORE_PASS`、`LINREN_KEY_PASS` 和 `LINREN_KEY_ALIAS` secrets。
5. 首次 Release：只附经过签名验证的正式 APK + `SHA256SUMS`；同时附 `LICENSE`、`NOTICE`、`THIRD_PARTY_NOTICES.md`、`LICENSES/`，让只下载 APK 的用户也能取得许可文本与源码获取方式。未签名 CI 验证包不得标记为正式发行版。
6. 复核 GitHub 是否把 `LICENSE` 自动识别为 Apache-2.0。

## 五、边界声明

本文件是工程合规整理记录，**不是法律意见**。已履行的是可自上而下核对的许可证文本、归属、逐包版权与源码获取方式义务；图标来源与版权人身份已由所有者确认并落文。仍需注意：生成图若形似第三方角色/商标元素，其权利不因模型生成而当然消灭（本仓库已声明不主张、不授权此类元素）；以及将来若把 GPL/AGPL 组件修改版打包进 APK，需重新评估对应源码与同许可证授权义务。
