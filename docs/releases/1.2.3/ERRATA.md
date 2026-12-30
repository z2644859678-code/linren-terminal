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
the asset bundle. The Release has no standalone APK asset; the APK is inside
the ZIP.
