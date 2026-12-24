# Changelog

## 1.0.22

- 发布独立 arm64 Android APK，内置 Husk shell-only runtime 与 Ubuntu 24.04 base rootfs。
- 提供中文 WebView 终端、OpenAI 兼容 AI 配置、本地 agent 命令接口及初始化状态页。
- 保留随运行时分发的第三方许可证和 Ubuntu 逐包版权声明，详见 `THIRD_PARTY_NOTICES.md`。
- CI 可验证构建 APK；未配置私有签名材料时产物为未签名验证包，不是正式发行包。

## Public-source preparation

- 移除所有默认签名口令；CI 无私有 keystore 时只构建未签名 APK。
- 将 agent 返回前端的运行时 token 限定为带有效 token 的宿主 WebView 请求，避免未授权静态页面请求泄漏该 token。
