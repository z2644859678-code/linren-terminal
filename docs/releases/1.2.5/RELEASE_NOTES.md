# LinRen Terminal 1.2.5

## Package

- Package: `com.linren.terminal`
- Version: `1.2.5`
- Version code: `80`
- ABI: `arm64-v8a`
- Build type: unsigned verification Release (`debuggable=false`)

## Corrections

- Updated the Android package version from 1.1.0 / code 67 to 1.2.5 / code 80.
- Replaced the debug-only service configuration path behavior that could fail
  in writable-directory tests or restricted environments.
- Updated release regression assertions to match version 1.2.5.

## Verification

- 571 Python tests pass.
- `./gradlew assembleRelease --no-daemon` succeeds.
- The unsigned verification APK declares versionName `1.2.5`, versionCode
  `80`, package `com.linren.terminal`, and `debuggable=false`.
