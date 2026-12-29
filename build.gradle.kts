// Root build file for LinRen Terminal, with the vendored ai-elements modules.
// Toolchain: AGP 9.x (built-in Kotlin), Kotlin 2.5, Gradle 9.9.4, compileSdk 37 — see gradle/libs.versions.toml.
plugins {
    alias(libs.plugins.android.application) apply false
    alias(libs.plugins.android.library) apply false
    alias(libs.plugins.kotlin.serialization) apply false
    alias(libs.plugins.kotlin.compose) apply false
}

// One compile SDK for every Android module: the app and the ai-elements libraries alike.
// `compileSdk` / `compileSdkMinor` live in the version catalog.
val sdk = rootProject.libs.versions.compileSdk.get().toInt()
val minor = rootProject.libs.versions.compileSdkMinor.get().toInt()
subprojects {
    listOf("com.android.application", "com.android.library").forEach { id ->
        pluginManager.withPlugin(id) {
            extensions.configure<com.android.build.api.dsl.CommonExtension>("android") {
                compileSdk { version = release(sdk) { minorApiLevel = minor } }
            }
        }
    }
}
