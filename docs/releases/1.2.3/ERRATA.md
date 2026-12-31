# 1.2.3 Release verification addendum

The existing Release assets and tag have not been changed. Both uploaded ZIP
assets passed archive-integrity checks and their SHA-256 values match GitHub's
uploaded asset digests; see `SHA256SUMS.txt`.

The asset bundle contains `LinRenTerminal-1.2.3-debug.apk` (55,920,346 bytes),
the Release Notes, license texts, notices, and its own checksum manifest. The
APK parses as `com.linren.terminal`, versionName `1.2.3`, versionCode `78`,
minSdk 26, targetSdk 28, arm64-v8a, and is marked debuggable. APK Signature
Scheme v2 verification passed. It uses the same Android Debug certificate as
the 1.2.2 debug APK.

The separate source archive identifies versionName `1.2.3` / versionCode `78`.
However, the remote `1.2.3` tag currently points to source declaring
versionName `1.1.0` / versionCode `67`. The Release page body links to an
external Notes attachment; a copy of the Release Notes is also included inside
the asset bundle. The Release now also has a standalone asset named
`LinRenTerminal-1.2.3-github-source.apk` (55,916,402 bytes; SHA-256
`e422ae1218dc9dcb182f8d854623011940e746092ef9fd985971d8a1518ce7bf`).
Byte-for-byte comparison confirms it is identical to the APK inside the
1.2.2 debug APK ZIP, not the 1.2.3 APK in this asset bundle. Its APK Signature
Scheme v2 verifies with the Android Debug certificate
`ae02b9cb338f0496d95f4f4a2d1fa03188258b2b392765009e9d5e7cbd43a217`;
it is not a production-signed 1.2.3 APK. The asset name and
“github-source” label are misleading. The Release still has no standalone APK
matching the 1.2.3 source archive.
