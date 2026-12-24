# 安全政策与凭据说明

## 报告漏洞

请勿在公开 issue 中报告可复现的安全问题。请通过 GitHub 私有漏洞报告（Repository → Security → Report a vulnerability）或维护者提供的私下渠道提交，并附：影响版本、复现步骤、日志或 PoC、影响范围。我们会确认收到、评估影响，并在修复发布后协调披露时间。

## 本仓库不包含的敏感信息

- **release keystore**（`*.jks` / `*.keystore`）不在仓库中，已由 `.gitignore` 排除。CI 通过 `LINREN_KEYSTORE_BASE64` secret 注入。
- 用户的 **AI API 密钥、Base URL、会话 token** 只存在于设备本地配置与运行时内存/请求头中，不随源码或 APK 分发。agent 的命令 token 不会通过匿名静态页面响应发送；宿主 WebView 只在首次加载前端时提供该请求头。
- 前端默认值中出现的 API 域名是服务地址示例，不是凭据。

## APK 签名

构建脚本没有内置签名口令或默认签名密钥。未提供 `LINREN_KEYSTORE` 时只生成未签名验证 APK；配置 keystore 时必须同时显式提供 `LINREN_STORE_PASS`、`LINREN_KEY_PASS` 和 `LINREN_KEY_ALIAS`。CI 通过 GitHub Actions Secrets 获取签名材料；正式发布不得使用共享或公开可知的口令。

## 使用侧提示

- 应用内保存的 AI 密钥留在设备本地，请勿把含密钥的截图、日志或 `web` 配置上传到公开 issue。
- 通过 `apt` / `pip` / `npm` 安装的第三方包由用户自行获取，其安全性与许可由相应上游负责。
