import java.io.File

plugins {
    // AGP 9.x has built-in Kotlin; `org.jetbrains.kotlin.android` must not be applied.
    id("com.android.application")
    // 原生对话页用 ai-elements 的 Compose 组件渲染
    alias(libs.plugins.kotlin.compose)
}

val keystorePath = System.getenv("LINREN_KEYSTORE")?.takeIf { it.isNotBlank() }
val keystoreFile = keystorePath?.let(::File)
if (keystorePath != null && keystoreFile?.isFile != true) {
    throw GradleException("LINREN_KEYSTORE points to a missing file")
}
val hasKeystore = keystoreFile != null
val releaseStoreType = System.getenv("LINREN_KEYSTORE_TYPE")?.takeIf { it.isNotBlank() } ?: "JKS"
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
    // compileSdk (37.2) is set for every Android module in the root build.gradle.kts.

    defaultConfig {
        applicationId = "com.linren.terminal"
        // 必须是 28：Android 10 起 targetSdk>=29 的应用被禁止执行自己数据目录里的
        // 可执行文件（W^X / SELinux app_data_file 不再允许 exec），Husk loader 就起不来。
        // LinuxHub 官方同样钉死 targetSdk = 28，注释写明这是容器运行时的硬要求。
        minSdk = 26
        targetSdk = 28
        versionCode = 80
        versionName = "1.2.5"
        ndk { abiFilters += listOf("arm64-v8a") }
    }

    signingConfigs {
        if (hasKeystore) {
            create("release") {
                storeFile = requireNotNull(keystoreFile)
                storeType = releaseStoreType
                storePassword = requireNotNull(releaseStorePassword)
                keyAlias = requireNotNull(releaseKeyAlias)
                keyPassword = requireNotNull(releaseKeyPassword)
            }
        }
    }

    buildFeatures {
        buildConfig = true
        compose = true
    }

    buildTypes {
        release {
            isMinifyEnabled = true
            isShrinkResources = false
            proguardFiles(getDefaultProguardFile("proguard-android-optimize.txt"), "proguard-rules.pro")
            if (hasKeystore) signingConfig = signingConfigs.getByName("release")
        }
    }

    // 不要把 tar/gz 放进 noCompress：aapt2 会把 tar.gz 展开成未压缩的 .tar，
    // 既让 APK 暴涨到 100MB+，也会让 first-boot.sh 找不到 .tar.gz。
    androidResources { noCompress += listOf("so") }

    // AGP 9 起 manifest 里不再允许显式 android:extractNativeLibs="true"（Husk 需要把 .so 解压到
    // nativeLibraryDir 才能执行），等价配置改由打包 DSL 提供。
    packaging { jniLibs { useLegacyPackaging = true } }

    // targetSdk 固定在 28 是运行时硬要求（见上），关掉 Play 目标版本的 lint 拦截
    lint {
        checkReleaseBuilds = false
        abortOnError = false
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
}

// Vendored ai-elements component library and tool runtime.
// 全部界面为原生 Compose：主屏 LinrenHome + 设置/插件/工作区原生页面，
// 用 ai-elements 的 Compose 聊天组件/渲染器走同一条 /api/ai/* 链路。
dependencies {
    implementation(libs.activity.compose)

    implementation(project(":ai-elements-chat"))
    implementation(project(":ai-elements-core"))
    implementation(project(":ai-elements-ui"))
    // 说明：ai-elements-genui 与 harness/* 当前 app 未引用（历史遗留依赖）。
    // 之前仍以 implementation 打进 APK，平白多出大量未使用类；1.1.0 起不再打包。
}
