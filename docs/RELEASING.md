# Release checklist

## Build and verify

1. Use JDK 17, Gradle 9.9.4 (via `./gradlew`), Android SDK platform 37.2, and build-tools 37.0.0.
2. Run `./gradlew assembleRelease --no-daemon`.
3. Without `LINREN_KEYSTORE`, confirm that the result is an unsigned verification APK. Do not publish it as an installable release.
4. For a signed release, use a privately controlled keystore and provide `LINREN_KEYSTORE`, `LINREN_STORE_PASS`, `LINREN_KEY_PASS`, and `LINREN_KEY_ALIAS` through the local environment or GitHub Actions Secrets. Never put the keystore or passwords in Git.
5. Verify the APK signature with Android `apksigner`, confirm the package version and arm64 ABI, and calculate a SHA-256 checksum before publishing.
6. Attach the APK, checksum, `LICENSE`, `NOTICE`, `THIRD_PARTY_NOTICES.md`, and `LICENSES/` contents to the GitHub Release.

The `Build linren-workbuddy APK` workflow runs on pushes to `main` and can be started manually from **Actions → Build linren-workbuddy APK → Run workflow**. With no signing secrets it uploads `linren-arm64-unsigned-build` (verification only); with all four signing secrets configured it uploads `linren-arm64-signed`. Workflow artifacts are build outputs, not GitHub Releases.

## Publish a GitHub Release

1. For a signed APK, add `LINREN_KEYSTORE_BASE64`, `LINREN_STORE_PASS`, `LINREN_KEY_PASS`, and `LINREN_KEY_ALIAS` under **Settings → Secrets and variables → Actions**. The keystore and passwords must never be committed.
2. Push the release source to `main`, or manually run the APK workflow on `main`; wait for every job step to pass.
3. Open the successful workflow run, download `linren-arm64-signed` from **Artifacts**, and unzip it. Do not publish the unsigned artifact as an installable release.
4. Calculate the APK SHA-256 checksum and verify the signature with `apksigner`.
5. In **Releases → Draft a new release**, choose a new tag only after checking `git ls-remote --tags origin` and verifying that the tag's source contains the same `versionName` and `versionCode` as the APK. Never move an existing tag as a routine release step.
6. Optionally attach `README.md`, `LICENSE`, `NOTICE`, `THIRD_PARTY_NOTICES.md`, and the `LICENSES/` directory contents. The source archive is optional.

## Before publishing the source

- Review the exact staged file list and ensure that no local properties, keystore, credentials, APK, or build cache is included.
- Keep third-party runtime assets and their matching license notices together. Reassess `THIRD_PARTY_NOTICES.md` and `LICENSES/` whenever a bundled component changes.
- Do not describe the application as compatible with Android versions or ABIs that have not been tested.

## 1.1.0 GitHub 上架清单

1. **仓库初始化**：`git init` → 确认 `.gitignore` 已排除 `*.jks`、`local.properties`、`*.apk`、`.gradle/`、 `__pycache__/`、 `*.pyc`；提交前用 `git status --short` 逐条核对。
2. ** Secrets 配置**（Settings → Secrets and variables → Actions）：`LINREN_KEYSTORE_BASE64`（本地签名 keystore 的 base64，别名 `linren`）、`LINREN_STORE_PASS`、`LINREN_KEY_PASS`、`LINREN_KEY_ALIAS`。**不要把 keystore 或口令放进仓库。**
3. **签名一致性**：1.1.0 Release APK 的实测证书 SHA-256 为 `580e5e255e0e0d9cb6ca838194a8f813cd60c9a83a64c71d041916bf1901fb1a`。1.2.2、1.2.3 与随附的 1.2.4 debug APK 使用 Android Debug 证书（SHA-256 `ae02b9cb338f0496d95f4f4a2d1fa03188258b2b392765009e9d5e7cbd43a217`），与 1.1.0 正式包不同，不能覆盖安装；签名证书变更前必须明确告知用户卸载会丢失本地数据。
4. **CI 验证**：`python3 -m unittest discover -s tests -q` 与 `./gradlew assembleRelease --no-daemon`；`apksigner verify --verbose` 通过。
5. **Release 资产**：签名 APK、SHA-256 校验值、`README.md`、`LICENSE`、`NOTICE`、`THIRD_PARTY_NOTICES.md`、`LICENSES/`；源码 zip 可选。
6. **Release 文案**：写入 1.1.0 完整功能、使用明细、空间说明（本体约 120 MB；非 HTML 完整封装最多预留约 10 GB；日常一般 1 GB 内）、实测性能（50 MB 软件标准 APK 首次约 30 分钟/二次约 5 分钟、内存约 800 MB；套壳首次约 10 分钟/二次约 3 分钟；HTML 直接封装约 2 分钟；Token 约 2 元）与「由 linren 与 WorkBuddy 共同创作」。
7. **合规复核**：`THIRD_PARTY_NOTICES.md` 与 `LICENSES/` 已标注 1.1.0 移除 `harness/*`、`ai-elements-genui` 与 PRoot/talloc；仍保留 Husk 与 Ubuntu rootfs 的逐包许可与源码获取说明。

## 1.2.4 发布阻断项

- **线上更正（2026-12-30）**：GitHub 上的 `1.2.4` Release 曾公开，现已转回 draft 暂停分发；tag 和资产未改。APK SHA-256 为 `13976383fb4f3a092457d34961de664319ed549a7dd4311e9af740ffe91de397`，v2/v3 验签通过但 `debuggable=true`；证书 SHA-256 为 `1c3d97703831c58b24191cc48fc5596f2645c15eedc62de874fba8e88053ac75`，不是 1.1.0 的发布证书。参见 [1.2.4 errata](./releases/1.2.4/ERRATA.md)。
- 远端 `1.2.4` tag 已存在，但其源码仍声明 `versionName = "1.1.0"` / `versionCode = 67`；不得把 1.2.4 APK 发布到该 tag，除非先解决源代码与 tag 对应关系。不要强制改写 tag。
- 本地提供的 1.2.4 资产 ZIP 中的 APK 是 debuggable 且由 Android Debug 证书签名；它与当前线上 APK 是不同文件，不能与线上 APK 的签名结论混为一谈。
- 资产 ZIP 不含完整 1.2.4 源码 ZIP或 unsigned APK；其 `backend-port.patch` 对当前源码及已发布的 1.2.3 源码 ZIP 均无法应用。
- 隐私政策、EULA 与 1.2.4 对应完整源码待确认前，不得把草稿描述为正式政策或声称构建可复现。

## 1.2.5 发布状态

- 源码已声明 `versionName = "1.2.5"` / `versionCode = 80`。
- 随附的 `LinRenTerminal-1.2.5-debug.apk.zip` 中 APK 已核验为 1.2.5 / 80，但其 `debuggable=true`，不得作为正式发布包。
- `.github/workflows/release.yml` 从 `LINREN_KEYSTORE_BASE64`、`LINREN_KEY_ALIAS`、`LINREN_STORE_PASS`、`LINREN_KEY_PASS` 读取 Secrets，自动识别 JKS/PKCS12；手动触发后生成 draft，验签成功后再人工发布。
- `.github/workflows/build-apk.yml` 用相同 Secrets 验证 Gradle 签名配置；keystore 仅写入 runner 临时目录，并在 job 结束前删除。
