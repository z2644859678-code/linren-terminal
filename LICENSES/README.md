# LICENSES 目录索引

本目录保存第三方许可证**原文**、归属 NOTICE 与随 APK 分发的 Ubuntu base 逐包版权声明，全部为复制或解包所得（未编辑）。

| 文件 | 来源 | 用途 |
|---|---|---|
| `Husk-Apache-2.0.txt` | https://raw.githubusercontent.com/xishanp/Husk/main/LICENSE | Husk 上游 LICENSE；与根目录 `LICENSE` 逐字节一致 |
| `Husk-NOTICE.txt` | https://raw.githubusercontent.com/xishanp/Husk/main/NOTICE | Husk 上游 NOTICE；根目录 `NOTICE` 内含逐字副本 |
| `PRoot-NOTICE.txt` | `harness/harness-sandbox-proot/NOTICE` | PRoot / talloc 归属、构建来源与源码获取说明 |
| `GPL-2.0.txt` | Debian common-licenses | PRoot（GPL-2.0）与 Ubuntu base 内 GPL-2 包 |
| `LGPL-2.1.txt` | Debian common-licenses | glibc 相关产物（LGPL-2.1-or-later） |
| `LGPL-3.0.txt` | Debian common-licenses | talloc（LGPL-3.0） |
| `ubuntu-base-24.04/packages.tsv` | 从 `ubuntu-base-arm64.tar.gz` 的 dpkg status 提取 | 91 个包名与精确版本 |
| `ubuntu-base-24.04/copyright/*.copyright` | 同一 tar 内 `/usr/share/doc/<pkg>/copyright` | 88 份逐包版权与许可原文 |

根目录 `LICENSE` 为 Apache-2.0 标准全文，适用于本项目原创代码；第三方组件归属见根目录 `THIRD_PARTY_NOTICES.md` 与 `NOTICE`。

对应源码获取：Husk 上游仓库 `commit=eb7fb73f0d27`；PRoot 见 `termux/proot` 对应 commit（`PRoot-NOTICE.txt`）；talloc 见 `https://www.samba.org/ftp/talloc/`；Ubuntu 包见 `https://archive.ubuntu.com/ubuntu/` 与 `https://launchpad.net/ubuntu/+source/<package>`。
