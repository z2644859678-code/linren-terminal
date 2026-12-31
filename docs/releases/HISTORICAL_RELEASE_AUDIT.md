# Historical Release Audit

Audit scope: GitHub Releases and remote tags visible on 2026-12-30. Existing
tags and release assets were inspected read-only; none were moved, replaced, or
deleted. Checksums cited below are the GitHub asset digests or values recorded
by the release-asset manifests.

## Findings by version

| Version | Source/tag vs APK | Release assets and integrity | Issues and recommended action |
|---|---|---|---|
| 1.1.0 | Tag `1.1.0` points to `6cd8948`; source and APK identify as 1.1.0 / code 67. APK package is `com.linren.terminal`; the APK was signed with the historical Release certificate. | `app-release.apk` is 46,784,242 bytes; GitHub SHA-256 `58335997dc944fb097092aabffc32ff375e97ba748ff3e2b6ef37639b505bc6d`. Original assets were retained. Supplemental errata and checksum assets were added without replacing any original asset. | No tag/version conflict observed. Preserve the existing tag and original files. Keep the new errata and checksum links alongside the release. |
| 1.2.2 | Tag `1.2.2` points to `a649520`, whose app source declares 1.1.0 / code 67. The distributed APK is 1.2.2 / code 77, debug-signed. | Release contains `LinRenTerminal-1.2.2-debug.apk.zip` (55,916,612 bytes; SHA-256 `d17e5722c228de7eda7d7fab5ff443369fb9cbae373eb4fc5e5f5eae01d68609`), not a standalone unsigned APK. Notes list debug APK size as 55,916,612 bytes (the ZIP size; the APK is 55,916,402 bytes) and claim a separate unsigned APK that is not a Release asset. | Notes state baseline code 73, but the 1.1.0 APK is code 67; compare URL contains `USER/REPO`; notes describe debug signing but also claim upgrade compatibility. Retain the assets and use the attached errata/addendum; do not claim the tag source matches code 77. |
| 1.2.3 | Tag `1.2.3` points to `a649520` (source 1.1.0 / code 67). The asset bundle APK is 1.2.3 / code 78 and debug-signed; the source ZIP declares 1.2.3 / code 78. A newly attached standalone APK is not that build. | Asset ZIP: 56,327,159 bytes; SHA-256 `5e4aa64ad76e5a5340c20d5426b5801633b5e4b5f36d3d592b75b38aae18a724`. Source ZIP: 38,526,288 bytes; SHA-256 `beb63b02788ebc8f73cfdb482e3262ec109efccd7fb42f4df7beec14d652102c`. Standalone APK: SHA-256 `e422ae1218dc9dcb182f8d854623011940e746092ef9fd985971d8a1518ce7bf`; byte-identical to the 1.2.2 APK (code 77), debug certificate. | The standalone APK's name/label misstates its contents and version; it is not the 1.2.3 build or source. Existing bundle APK is also debug-signed and cannot update the 1.1.0 Release. Tag source does not match the binary or source ZIP. |
| 1.2.4 | Existing tag `1.2.4` points to `a649520` (source 1.1.0 / code 67). Supplied APK parses as `com.linren.terminal`, versionName 1.2.4 / code 79, arm64-v8a; it is debuggable and Android Debug-signed. | Supplied APK is 55,962,690 bytes; SHA-256 `c2219faeb891fefac69a921ccd78112d0d708898d1a40280d4bef2b4f20e8b33`. The supplied ZIP's own listed checksums and CRC integrity passed. The archive has no full matching source ZIP or unsigned Release APK; its patch does not apply to the inspected source. No 1.2.4 GitHub Release exists. | Do not publish this APK as an official release or attach it to the existing mismatched tag. Obtain matching full source, resolve the tag discrepancy without moving the existing tag, use the established Release signing key or get explicit authorization to create a new key, and approve Privacy Policy/EULA/source-offer text first. |
| Earlier than 1.1.0 | No earlier GitHub Release or remote tag was returned by the repository's current GitHub listing. | No corresponding assets were available in that listing to hash or inspect. | Earlier app versions and their assets remain **待确认**; do not infer their version codes, signatures, licenses, or integrity from references to older bundled components. Supply their tag/release URLs or archives for a per-version audit. |

## Cross-version compliance and build notes

- The root `LICENSE` is Apache-2.0; `NOTICE`, `THIRD_PARTY_NOTICES.md`, and
  `LICENSES/` contain third-party attribution and GPL/LGPL texts/source
  references. Rights-holder identity and the ownership statement in `NOTICE`
  still require owner confirmation before an approved distribution.
- `PRIVACY_POLICY.md`, `EULA.md`, and `SOURCE_CODE_OFFER.md` are explicitly
  drafts. Contact, effective date, retention/deletion details, licensor,
  jurisdiction, and the 1.2.4 corresponding-source status remain pending.
- `app/build.gradle.kts` currently declares applicationId
  `com.linren.terminal`, minSdk 26, targetSdk 28, versionName 1.1.0, and
  versionCode 67. The release build enables code minification and keeps
  resource shrinking disabled. Signing is supplied only through the
  `LINREN_*` environment variables. With no keystore, the configured
  `assembleRelease` output is unsigned; the Android Debug certificate belongs
  to the debug build variant and is not the configured production signer.
- No local release keystore or signing environment variables were present in
  the inspected environment. The Git author name/email match the existing
  commit history, but the configured hosted GPG signer returned `403 Author is
  invalid`; no commit or release signature should be claimed for that signer.
- No earlier Release asset was removed or overwritten. The 1.2.2/1.2.3
  errata/checksum files are supplemental corrections, not replacements.

## Remote publication status correction (2026-12-30)

The following newer asset/release checks supersede the 1.2.4 row above. After
verification, the 1.2.4 Release was moved back to draft to pause distribution;
its tag and assets were not changed.

- The 1.2.4 GitHub Release had been public (`isDraft=false`) although its
  title and body said “draft”; it is now draft (`isDraft=true`). Its APK is
  56,005,806 bytes with SHA-256
  `13976383fb4f3a092457d34961de664319ed549a7dd4311e9af740ffe91de397`.
  APK Signature Schemes v2 and v3 verify; its certificate SHA-256 is
  `1c3d97703831c58b24191cc48fc5596f2645c15eedc62de874fba8e88053ac75`.
  It is debuggable, differs from the 1.1.0 signer, and has no matching
  published source archive.
- The standalone APK attached to 1.2.3 is byte-identical to the 1.2.2 debug
  APK (versionCode 77), not the 1.2.3 APK/source (versionCode 78); it verifies
  only with the Android Debug certificate. See the 1.2.3 errata for its hash.

## Release readiness

1.2.4 is **not ready for a formal Release**. The existing tag/source, binary,
and matching-source requirements are inconsistent; a production signing key
is unavailable; privacy/EULA/source-offer documents are unapproved; and the
Android SDK is not installed/configured in this build environment. The
provided APK has not been installed on a device. These are publication
blockers, not claims that the APK is corrupt: package parsing, APK v2 signature
verification, and archive/checksum checks passed.
