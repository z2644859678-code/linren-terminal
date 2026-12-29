pluginManagement {
    repositories { google(); mavenCentral(); gradlePluginPortal() }
}
dependencyResolutionManagement {
    repositoriesMode.set(RepositoriesMode.FAIL_ON_PROJECT_REPOS)
    repositories { google(); mavenCentral() }
}
rootProject.name = "LinRenTerminal"
include(":app")

// Vendored ai-elements component & tool-runtime modules (same layout as upstream).
include(":ai-elements-chat")
include(":ai-elements-core")
include(":ai-elements-ui")
