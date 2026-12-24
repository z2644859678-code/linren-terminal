import java.io.File

plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

val keystorePath = System.getenv("LINREN_KEYSTORE")?.takeIf { it.isNotBlank() }
val keystoreFile = keystorePath?.let(::File)
if (keystorePath != null && keystoreFile?.isFile != true) {
    throw GradleException("LINREN_KEYSTORE points to a missing file")
}
val hasKeystore = keystoreFile != null
val releaseStorePassword = System.getenv("LINREN_STORE_PASS")
val releaseKeyPassword = System.getenv("LINREN_KEY_PASS")
val releaseKeyAlias = System.getenv("LINREN_KEY_ALIAS")
if (hasKeystore &&
    listOf(releaseStorePassword, releaseKeyPassword, releaseKeyAlias).any { it.isNullOrBlank() }
) {
    throw GradleException(
        "A release keystore requires LINREN_STORE_PASS, LINREN_KEY_PASS, and LINREN_KEY_ALIAS"
    )
}

android {
    namespace = "com.linren.terminal"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.linren.terminal"
        // 必须是 28：Android 10 起 targetSdk>=29 的应用被禁止执行自己数据目录里的
        // 可执行文件（W^X / SELinux app_data_file 不再允许 exec），Husk loader 就起不来。
        // LinuxHub 官方同样钉死 targetSdk = 28，注释写明这是容器运行时的硬要求。
        minSdk = 26
        targetSdk = 28
        versionCode = 23
        versionName = "1.0.22"
        ndk { abiFilters += listOf("arm64-v8a") }
    }

    signingConfigs {
        if (hasKeystore) {
            create("release") {
                storeFile = requireNotNull(keystoreFile)
                storePassword = requireNotNull(releaseStorePassword)
                keyAlias = requireNotNull(releaseKeyAlias)
                keyPassword = requireNotNull(releaseKeyPassword)
            }
        }
    }

    buildFeatures { buildConfig = true }

    buildTypes {
        release {
            isMinifyEnabled = false
            if (hasKeystore) signingConfig = signingConfigs.getByName("release")
        }
    }

    // 不要把 tar/gz 放进 noCompress：aapt2 会把 tar.gz 展开成未压缩的 .tar，
    // 既让 APK 暴涨到 100MB+，也会让 first-boot.sh 找不到 .tar.gz。
    androidResources { noCompress += listOf("so") }

    // targetSdk 固定在 28 是运行时硬要求（见上），关掉 Play 目标版本的 lint 拦截
    lint {
        checkReleaseBuilds = false
        abortOnError = false
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions { jvmTarget = "17" }
}
