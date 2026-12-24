# LICENSES 目录索引

本目录保存第三方许可证**原文**与随 APK 分发的 Ubuntu base 逐包版权声明。文件均未经编辑（复制或解包所得），用于满足 Apache-2.0 §4(a)(c)(d) 及各 deb 包许可的再分发义务。

| 文件 | 来源 | 用途 |
|---|---|---|
| `Husk-Apache-2.0.txt` | https://raw.githubusercontent.com/xishanp/Husk/main/LICENSE | 上游 Husk LICENSE 原文；与根目录 `LICENSE` 逐字节一致 |
| `Husk-NOTICE.txt` | https://raw.githubusercontent.com/xishanp/Husk/main/NOTICE | 上游 NOTICE 原文；根目录 `NOTICE` 内含其逐字副本 |
| `LGPL-2.1.txt` | Debian `common-licenses/LGPL-2.1` | glibc 相关产物（上游 NOTICE 第 2 项，LGPL-2.1-or-later） |
| `GPL-2.0.txt` | Debian `common-licenses/GPL-2` | LGPL-2.1 引用的 GPL-2.0 主体与 Ubuntu base 内 GPL-2 包 |
| `ubuntu-base-24.04/packages.tsv` | 从 `ubuntu-base-arm64.tar.gz` 内 `var/lib/dpkg/status` 提取 | 91 个包的包名、精确版本、对应版权文件路径 |
| `ubuntu-base-24.04/copyright/*.copyright` | 从同一 tar 内 `usr/share/doc/<pkg>/copyright` 直接提取 | 88 个逐包版权与许可原文 |

根目录 `LICENSE` 为 **Apache-2.0 标准全文**（Debian `common-licenses/Apache-2.0`），适用于本仓库原创代码；本目录的文件构成其例外与补充，逐组件对应关系见 `THIRD_PARTY_NOTICES.md`。

对应源码获取：Husk 上游仓库 `commit=eb7fb73f0d27`；Ubuntu 各包见 `https://archive.ubuntu.com/ubuntu/` 与 `https://launchpad.net/ubuntu/+source/<package>`，按 `packages.tsv` 的版本号精确取包。
