plugins {
    alias(libs.plugins.android.library)
    alias(libs.plugins.kotlin.serialization)
}

android {
    namespace = "dev.ai.elements.core"

    defaultConfig {
        minSdk = 24
        consumerProguardFiles("consumer-rules.pro")
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }

    testOptions.unitTests.all { test ->
        // Opt-in live agent tests (see LiveAgentTest): -PliveOllama=... -PliveAgentServer=...
        listOf(
            "liveOllama" to "live.ollama", "liveModel" to "live.model", "liveAgentServer" to "live.agentServer",
            "liveCodexAuth" to "live.codexAuth", "liveCodexModel" to "live.codexModel",
            "liveOAuth" to "live.oauth", "liveMcp" to "live.mcp", "liveMcpOAuth" to "live.mcpOAuth", "liveMcpLegacy" to "live.mcpLegacy", "liveProxy" to "live.proxy", "liveProxyGemini" to "live.proxyGemini", "liveProxyModel" to "live.proxyModel",
        )
            .forEach { (property, key) -> (findProperty(property) as String?)?.let { test.systemProperty(key, it) } }
        test.testLogging { showStandardStreams = true }
    }
}

dependencies {
    api(project(":ai-elements-chat"))
    api(libs.kotlinx.coroutines.core)
    api(libs.kotlinx.serialization.json)
    api(libs.okhttp)
    implementation(libs.kotlin.json.patch)
    implementation(libs.agui.kotlin.core)

    testImplementation(libs.junit)
    testImplementation(libs.kotlinx.coroutines.test)
}
