# 1.2.2 Release verification addendum

The existing Release asset and tag have not been changed. The uploaded file is
a ZIP containing one APK. The ZIP is 55,916,612 bytes; its APK is 55,916,402
bytes. The APK parses as `com.linren.terminal`, versionName `1.2.2`,
versionCode `77`, minSdk 26, targetSdk 28, arm64-v8a, and is marked debuggable.
APK Signature Scheme v2 verification passed. It is signed by the Android Debug
certificate with SHA-256
`ae02b9cb338f0496d95f4f4a2d1fa03188258b2b392765009e9d5e7cbd43a217`.

The Release currently contains only the ZIP. The `release-unsigned.apk`
described in the Release Notes is not an uploaded Release asset. The notes'
55,916,612-byte debug APK figure is the ZIP size, not the APK size.

The remote `1.2.2` tag currently points to source declaring versionName `1.1.0`
and versionCode `67`; it does not identify source matching this APK. The debug
certificate also differs from the 1.1.0 Release certificate, so this APK
cannot update an installed 1.1.0 Release build.
