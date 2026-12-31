# 1.2.5 Release Errata

The supplied `LinRenTerminal-1.2.5-debug.apk.zip` contains a 1.2.5 / versionCode
80 APK, but it is debuggable and is not a production release build.

The 1.2.5 source was corrected to declare versionName `1.2.5` and versionCode
`80`. A fresh unsigned Release APK was built from this source with
`debuggable=false`. It is suitable for verification and source/build
validation, but it is not an installable production release until signing,
signature verification, and a real-device install test are complete.
