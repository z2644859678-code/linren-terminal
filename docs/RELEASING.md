# Release checklist

## Build and verify

1. Use JDK 17, Gradle 8.7, Android SDK platform 34, and build-tools 35.0.0.
2. Run `gradle assembleRelease --no-daemon`.
3. Without `LINREN_KEYSTORE`, confirm that the result is an unsigned verification APK. Do not publish it as an installable release.
4. For a signed release, use a privately controlled keystore and provide `LINREN_KEYSTORE`, `LINREN_STORE_PASS`, `LINREN_KEY_PASS`, and `LINREN_KEY_ALIAS` through the local environment or GitHub Actions Secrets. Never put the keystore or passwords in Git.
5. Verify the APK signature with Android `apksigner`, confirm the package version and arm64 ABI, and calculate a SHA-256 checksum before publishing.
6. Attach the APK, checksum, `LICENSE`, `NOTICE`, `THIRD_PARTY_NOTICES.md`, and `LICENSES/` contents to the GitHub Release.

The `Build LinRen Terminal APK` workflow runs on pushes to `main` and can be started manually. When no signing Secrets are configured, it uploads an artifact named `linren-terminal-arm64-unsigned-build`; with a complete private signing configuration, it uploads `linren-terminal-arm64-signed`. Workflow artifacts are build outputs, not GitHub Releases.

## Before publishing the source

- Review the exact staged file list and ensure that no local properties, keystore, credentials, APK, or build cache is included.
- Keep third-party runtime assets and their matching license notices together. Reassess `THIRD_PARTY_NOTICES.md` and `LICENSES/` whenever a bundled component changes.
- Do not describe the application as compatible with Android versions or ABIs that have not been tested.
