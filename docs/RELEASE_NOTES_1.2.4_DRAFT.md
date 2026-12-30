# LinRen Terminal 1.2.4 — Release Notes Draft

> **DO NOT PUBLISH.** The 1.2.4 tag points to 1.1.0 source, the supplied APK is
> debuggable and cannot upgrade the 1.1.0 signed release, and the complete 1.2.4
> source is not available in the supplied archive.

## Version comparison

| Item | 1.2.3 | Supplied 1.2.4 APK |
|---|---:|---:|
| `versionName` / `versionCode` | 1.2.3 / 78 | 1.2.4 / 79 |
| Package | `com.linren.terminal` | `com.linren.terminal` |
| ABI | arm64-v8a | arm64-v8a |
| APK size | 55,920,346 bytes | 55,962,690 bytes |

The supplied APK parses as an Android package and passes APK Signature Scheme
v2 verification. It is an Android Debug-signed, `debuggable` build, not a
production Release build. Its signing certificate SHA-256 is
`ae02b9cb338f0496d95f4f4a2d1fa03188258b2b392765009e9d5e7cbd43a217`.

## Changes claimed by the supplied notes

The supplied notes describe a lightweight direct AI response path for simple
text-only tasks, expanded regression coverage, and version `1.2.4-native-rt38`.
These claims have not been independently checked against a complete 1.2.4 source
tree because no such source archive was included.

The repository changes prepared in this audit also reject remote custom AI and
search endpoints using cleartext HTTP and avoid forwarding GitHub credentials
to proxy mirrors. These changes are **not verified in the supplied APK** and
must not be claimed as binary fixes unless a matching source build is produced.

## Build and reproducibility

The repository's documented Release build command is
`./gradlew assembleRelease --no-daemon` with JDK 17, Gradle 9.9.4, Android SDK
platform 37.2, and build-tools 37.0.0. This exact 1.2.4 source build was **not**
performed: the supplied archive contains a patch rather than the full source,
and the patch fails to apply to both the current checkout and the published
1.2.3 source archive. The APK in the archive was inspected, not rebuilt.

## Assets and checksums

| File | Size (bytes) | SHA-256 |
|---|---:|---|
| `LinRenTerminal-1.2.4-debug.apk` | 55,962,690 | `c2219faeb891fefac69a921ccd78112d0d708898d1a40280d4bef2b4f20e8b33` |

The archive's `SHA256SUMS.txt` was checked against all seven listed files; all
checks passed. The archive itself has SHA-256
`805c9e7f1d3144c3bf238d39a4ce9bca946322219d2047f217aaf9a1b93bf929`.

The supplied archive does **not** contain the separately named debug APK ZIP,
the unsigned Release APK, or the claimed full source ZIP. Do not publish those
asset names or hashes as downloadable files unless the files are actually
provided and verified.

## Known limitations and upgrade notes

- No real-device installation test was available; package parsing and
  cryptographic signature verification are not a substitute for that test.
- Because this APK's Android Debug certificate differs from the 1.1.0 Release
  certificate, it cannot update an installed 1.1.0 Release APK. Uninstalling
  may delete local data.
- The current repository's `1.2.4` tag identifies source version 1.1.0 / code
  67, not this APK's version 1.2.4 / code 79. Do not publish this APK against
  that tag.
- The supplied notes list preview limitations including external CDN
  dependency, WebView viewport/load failures, and no static fallback for some
  older WebView CSS features. Those product claims remain source-unverified.
- Privacy Policy, EULA approval, matching 1.2.4 source, and the production
  signing key are pending; this draft is not a release approval.
