# 1.2.4 Release-Asset Errata

**Status: not a published Release. Do not use this document to represent the
supplied debug APK as an official or production-signed build.**

This errata records read-only findings for
`LinRenTerminal-1.2.4-github-release-assets.zip`. It does not replace or
modify any existing tag or Release asset.

## Version and signing

- The APK parses as package `com.linren.terminal`, versionName `1.2.4`,
  versionCode `79`, minSdk `26`, targetSdk `28`, and `debuggable=true`.
- APK size: `55,962,690` bytes. SHA-256:
  `c2219faeb891fefac69a921ccd78112d0d708898d1a40280d4bef2b4f20e8b33`.
- The APK was previously verified as APK Signature Scheme v2 and uses the
  Android Debug certificate with SHA-256 fingerprint
  `ae02b9cb338f0496d95f4f4a2d1fa03188258b2b392765009e9d5e7cbd43a217`.
  This environment lacks `apksigner`, so that signature result was not
  re-verified in this continuation; v3 status is not confirmed.
- The historical 1.1.0 Release certificate fingerprint is
  `580e5e255e0e0d9cb6ca838194a8f813cd60c9a83a64c71d041916bf1901fb1a`.
  The certificates differ; the supplied APK is not suitable for upgrading
  that Release in place. No real-device installation test was performed.

## Tag, source, and missing assets

- Existing remote tag `1.2.4` points to commit `a649520`, whose app source
  declares versionName `1.1.0` / versionCode `67`; it does not identify the
  supplied APK's source.
- The supplied ZIP contains a debug APK and `backend-port.patch`, but no
  complete matching 1.2.4 source archive, standalone unsigned Release APK,
  or Release-signed APK. The patch was previously found not to apply to the
  inspected source.
- The supplied Release Notes list an unsigned APK (41,070,601 bytes) and
  checksum, but that APK is absent from the archive. They also claim a full
  source package and 700 passing tests; those claims have not been verified
  against a matching source tree.
- `LICENSE`, `NOTICE`, `THIRD_PARTY_NOTICES.md`, and license texts are present
  in the supplied archive. A Privacy Policy, EULA, and complete matching
  source offer are not included there. Repository copies of the Privacy
  Policy, EULA, and source offer are drafts with owner/legal details pending.
- Copyright/rights-holder attribution, privacy contact and data-retention
  terms, EULA licensor/jurisdiction, and corresponding-source availability
  remain **待确认**.

## Archive checks

- Supplied ZIP SHA-256:
  `805c9e7f1d3144c3bf238d39a4ce9bca946322219d2047f217aaf9a1b93bf929`.
- ZIP CRC validation passed. All seven hashes in the supplied internal
  `SHA256SUMS.txt` and all 121 entries in the external verification manifest
  passed.
- No APK alignment or signing operation was performed in this continuation.
  `zipalign`, `apksigner`, and Android SDK command-line tools are unavailable;
  no production keystore or signing credentials were supplied to the
  environment.

## Required before publication

Obtain a matching full source archive, resolve the existing tag mismatch
without silently moving the tag, provide the historical Release keystore (or
explicitly authorize a new key and accept that it will not update existing
installations), install and verify the Android signing tools, and approve the
Privacy Policy, EULA, source offer, and rights-holder notices. Replace the
draft Release Notes only after a corresponding APK is built or otherwise fully
verified. Do not publish the supplied debug APK as a production asset.
