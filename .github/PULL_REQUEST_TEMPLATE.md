## 改动说明


## 证据与验证
- [ ] 附复现/验证证据（日志、HTTP、截图或脚本输出）
- [ ] `gradle assembleRelease --no-daemon` 通过
- [ ] 已说明验证设备 / ROM / 版本

## 边界检查
- [ ] 未改动 `targetSdk` / `minSdk` / ABI 过滤
- [ ] 未把 `tar.gz` 加入 `noCompress`
- [ ] 未改动 `assets/husk/` 内第三方资产
- [ ] 现有 `/api/*` 接口字段语义未变；新能力为新增路径且默认关闭

## 合规检查
- [ ] 若新增/升级第三方组件，已同步更新 `NOTICE`、`THIRD_PARTY_NOTICES.md` 与 `LICENSES/`
- [ ] 若修改上游文件，已按 Apache-2.0 §4(b) 标注修改，并在 `THIRD_PARTY_NOTICES.md` 记录改动摘要
- [ ] 未提交 keystore、口令、token 或其它凭据
- [ ] 提交内容有权以 `LICENSE`（Apache-2.0）再授权

## 风险与回退方式

