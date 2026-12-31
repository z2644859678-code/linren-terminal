# 1.2.4 Release-Asset Errata

**Status: the Release is now a draft (`isDraft=true`). It was publicly
published despite its title saying “draft” and its body stating “Draft only —
do not publish,” then returned to draft during this audit. Do not treat the
supplied APK as a production-ready build.**

This errata records findings for the `1.2.4` Release and
`LinRenTerminal-1.2.4-github-release-assets.zip`. The Release is no longer
public; its tag and assets were not changed.

## Version and signing

- The APK parses as package `com.linren.terminal`, versionName `1.2.4`,
  versionCode `79`, minSdk `26`, targetSdk `28`, and `debuggable=true`.
- The APK attached to the draft Release is 56,005,806 bytes; SHA-256:
  `13976383fb4f3a092457d34961de664319ed549a7dd4311e9af740ffe91de397`.
- The attached APK passed APK Signature Scheme v2 and v3 verification; its
  certificate SHA-256 is
  `1c3d97703831c58b24191cc48fc5596f2645c15eedc62de874fba8e88053ac75`.
- The historical 1.1.0 Release certificate fingerprint is
  `580e5e255e0e0d9cb6ca838194a8f813cd60c9a83a64c71d041916bf1901fb1a`.
  The certificates differ; the published APK is not suitable for upgrading
  that Release in place. No real-device installation test was performed.

## Tag, source, and missing assets

- Existing remote tag `1.2.4` points to commit `a649520`, whose app source
  declares versionName `1.1.0` / versionCode `67`; it does not identify the
  supplied APK's source.
- The draft Release includes the APK, a checksum file, signing notes, and
  `LinRenTerminal-1.2.4-legal-notices.zip`. It does not include a complete
  matching source archive or an APK signed by the historical production
  signer.
- The supplied source ZIP contains a debug APK and `backend-port.patch`, but
  no complete matching 1.2.4 source archive or standalone unsigned Release
  APK. The patch was previously found not to apply to the inspected source.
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
  no signing credentials were configured in the build environment.

## Required before publication

Before publishing again, obtain a matching full source archive, resolve the
existing tag mismatch
without silently moving the tag, use the historical Release signing identity
or explicitly authorize a new key and disclose that it will not update
existing installations, and approve the Privacy Policy, EULA, source offer, and
rights-holder notices. Do not present this APK as a production asset.
