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
5. In **Releases → Draft a new release**, choose an unused version tag (for example `v1.1.0` if it is not already present), add the release title and notes, attach the APK and checksum, then publish the release.
6. Optionally attach `README.md`, `LICENSE`, `NOTICE`, `THIRD_PARTY_NOTICES.md`, and the `LICENSES/` directory contents. The source archive is optional.

## Before publishing the source

- Review the exact staged file list and ensure that no local properties, keystore, credentials, APK, or build cache is included.
- Keep third-party runtime assets and their matching license notices together. Reassess `THIRD_PARTY_NOTICES.md` and `LICENSES/` whenever a bundled component changes.
- Do not describe the application as compatible with Android versions or ABIs that have not been tested.

## 1.1.0 GitHub 上架清单

1. **仓库初始化**：`git init` → 确认 `.gitignore` 已排除 `*.jks`、`local.properties`、`*.apk`、`.gradle/`、 `__pycache__/`、 `*.pyc`；提交前用 `git status --short` 逐条核对。
2. ** Secrets 配置**（Settings → Secrets and variables → Actions）：`LINREN_KEYSTORE_BASE64`（本地签名 keystore 的 base64，别名 `linren`）、`LINREN_STORE_PASS`、`LINREN_KEY_PASS`、`LINREN_KEY_ALIAS`。**不要把 keystore 或口令放进仓库。**
3. **签名一致性**：GitHub Release 的 APK 必须与已发布版本使用同一 keystore；1.1.0 正式签名证书 SHA-256 为 `588b8880…64c87`。更换密钥会导致用户无法覆盖升级。
4. **CI 验证**：`python3 -m unittest discover -s tests -q` 与 `./gradlew assembleRelease --no-daemon`；`apksigner verify --verbose` 通过。
5. **Release 资产**：签名 APK、SHA-256 校验值、`README.md`、`LICENSE`、`NOTICE`、`THIRD_PARTY_NOTICES.md`、`LICENSES/`；源码 zip 可选。
6. **Release 文案**：写入 1.1.0 完整功能、使用明细、空间说明（本体约 120 MB；非 HTML 完整封装最多预留约 10 GB；日常一般 1 GB 内）、实测性能（50 MB 软件标准 APK 首次约 30 分钟/二次约 5 分钟、内存约 800 MB；套壳首次约 10 分钟/二次约 3 分钟；HTML 直接封装约 2 分钟；Token 约 2 元）与「由 linren 与 WorkBuddy 共同创作」。
7. **合规复核**：`THIRD_PARTY_NOTICES.md` 与 `LICENSES/` 已标注 1.1.0 移除 `harness/*`、`ai-elements-genui` 与 PRoot/talloc；仍保留 Husk 与 Ubuntu rootfs 的逐包许可与源码获取说明。
