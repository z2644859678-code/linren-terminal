#!/usr/bin/env bash
# 构建离线 Python 运行时（P0）：把 Ubuntu 24.04 (noble) arm64 的 python3.12
# 最小运行时 + 缺失的依赖库 + CA 根证书，打成一个可直接解压进 rootfs 的 tar.gz，
# 供 APK 随包携带（app/src/main/assets/linren/runtime/python-runtime-arm64.tar.gz）。
#
# 为什么要离线自带：ubuntu-base rootfs 本身不含 python3，旧流程首次启动需要在
# guest 内 apt-get update（ports.ubuntu.com，海外源，60s 超时）再安装 python3。
# 真机上 apt-get update 两次都 timeout（rc=124），python3 永远装不上，agent 无法启动，
# 启动阶段永远 degraded。改为随包携带后，首启只做本地解压（秒级），不再联网。
#
# 用法：bash tools/build-python-runtime.sh
# 依赖：curl、dpkg-deb（可在任意架构的主机上解包 arm64 deb，不执行其中程序）。
set -euo pipefail

MIRROR=${MIRROR:-https://mirrors.aliyun.com/ubuntu-ports}
ROOT_DIR=$(cd "$(dirname "$0")/.." && pwd)
OUT_TAR="$ROOT_DIR/app/src/main/assets/linren/runtime/python-runtime-arm64.tar.gz"

WORK=$(mktemp -d "${TMPDIR:-/tmp}/linren-pyrt.XXXXXX")
trap 'rm -rf "$WORK"' EXIT
DEBS_DIR="$WORK/debs"
STAGE="$WORK/stage"
mkdir -p "$DEBS_DIR" "$STAGE"

# Ubuntu 24.04 noble / noble-security / noble-updates 当前版本（2026-12-29 取自
# dists/{noble,noble-updates,noble-security}/main/binary-arm64/Packages.gz）。
# python3.12 与 libpython3.12-* 同版本；python3-defaults 只提供元包与 /usr/bin/python3。
DEBS=(
  "pool/main/p/python3.12/python3.12-minimal_3.12.3-1ubuntu0.19_arm64.deb"
  "pool/main/p/python3.12/libpython3.12-minimal_3.12.3-1ubuntu0.19_arm64.deb"
  "pool/main/p/python3.12/python3.12_3.12.3-1ubuntu0.19_arm64.deb"
  "pool/main/p/python3.12/libpython3.12-stdlib_3.12.3-1ubuntu0.19_arm64.deb"
  "pool/main/p/python3-defaults/python3-minimal_3.12.3-0ubuntu2.2_arm64.deb"
  "pool/main/p/python3-defaults/python3_3.12.3-0ubuntu2.2_arm64.deb"
  "pool/main/p/python3-defaults/libpython3-stdlib_3.12.3-0ubuntu2.2_arm64.deb"
  "pool/main/e/expat/libexpat1_2.6.1-2ubuntu0.10_arm64.deb"
  "pool/main/r/readline/libreadline8t64_8.2-4build1_arm64.deb"
  "pool/main/s/sqlite3/libsqlite3-0_3.45.1-1ubuntu2.12_arm64.deb"
  "pool/main/c/ca-certificates/ca-certificates_20261130ubuntu0.24.04.1_all.deb"
)

for rel in "${DEBS[@]}"; do
  f="$DEBS_DIR/$(basename "$rel")"
  echo "==> fetch $rel"
  curl -fsSL --retry 3 --max-time 120 -o "$f" "$MIRROR/$rel"
  dpkg-deb -x "$f" "$STAGE"
done

# 去掉体积大且运行时用不到的文档/手册（运行必须的文件全部保留）
rm -rf "$STAGE/usr/share/doc" "$STAGE/usr/share/man" \
       "$STAGE/usr/share/lintian" "$STAGE/usr/share/pixmaps" "$STAGE/usr/share/bug" \
       "$STAGE/usr/share/binfmts" \
       "$STAGE/usr/lib/python3.12/pydoc_data" \
       "$STAGE/usr/lib/python3.12/lib-dynload/_testcapi"*.so \
       "$STAGE/usr/lib/python3.12/lib-dynload/_testinternalcapi"*.so \
       "$STAGE/usr/lib/python3.12/lib-dynload/_xx"*.so

# /usr/bin/python3 → python3.12：用 ELF 实体副本而不是 shell 包装脚本。
# Husk guest 里经 loader 执行的脚本 shebang 由内核/宿主处理，包装脚本有被宿主 /bin/sh
# 解析的风险；直接放同一 ELF 副本最接近 Ubuntu 原本的 symlink 行为（多约 1.3MB 压缩）。
rm -f "$STAGE/usr/bin/python3"
cp -L "$STAGE/usr/bin/python3.12" "$STAGE/usr/bin/python3"
chmod 755 "$STAGE/usr/bin/python3"

# soname 库去重：libsqlite3.so.0 -> libsqlite3.so.0.8.6 这类链接只保留 DT_NEEDED 引用的
# soname 文件名本身（实体化），删除带版本号的另一份，避免同一库在包里出现两次。
for so in libexpat.so.1 libexpatw.so.1 libreadline.so.8 libhistory.so.8 libsqlite3.so.0; do
  f="$STAGE/usr/lib/aarch64-linux-gnu/$so"
  [ -e "$f" ] || continue
  cp -L "$f" "$f.linren-tmp"
  rm -f "$f"
  mv "$f.linren-tmp" "$f"
done
rm -f "$STAGE/usr/lib/aarch64-linux-gnu/libexpat.so.1.9.1" \
      "$STAGE/usr/lib/aarch64-linux-gnu/libexpatw.so.1.9.1" \
      "$STAGE/usr/lib/aarch64-linux-gnu/libreadline.so.8.2" \
      "$STAGE/usr/lib/aarch64-linux-gnu/libhistory.so.8.2" \
      "$STAGE/usr/lib/aarch64-linux-gnu/libsqlite3.so.0.8.6"

# ca-certificates 的 deb 只含证书源，/etc/ssl/certs 下的 bundle 由 postinst 生成。
# 这里直接拼出 ca-certificates.crt，并按 OpenSSL 默认编译路径（/usr/lib/ssl/cert.pem）
# 放置一份副本——Husk rootfs 里没有 openssl 包，无法跑 update-ca-certificates。
mkdir -p "$STAGE/etc/ssl/certs" "$STAGE/usr/lib/ssl/certs"
cat "$STAGE"/usr/share/ca-certificates/mozilla/*.crt > "$STAGE/etc/ssl/certs/ca-certificates.crt"
cp "$STAGE/etc/ssl/certs/ca-certificates.crt" "$STAGE/usr/lib/ssl/cert.pem"
cp "$STAGE/etc/ssl/certs/ca-certificates.crt" "$STAGE/usr/lib/ssl/certs/ca-certificates.crt"
chmod 644 "$STAGE/etc/ssl/certs/ca-certificates.crt" "$STAGE/usr/lib/ssl/cert.pem"
# 证书源目录已用于拼接 bundle，不再随包携带
rm -rf "$STAGE/usr/share/ca-certificates"

# 把硬链接拆成独立文件：dpkg-deb 有时会把 /usr/bin/python3 解成指向 python3.12 的
# hardlink，tar -h 只展开 symlink，hardlink 条目在 Android toybox tar 下会失败。
while IFS= read -r -d '' f; do
  cp -p "$f" "$f.linren-unlink"
  mv -f "$f.linren-unlink" "$f"
done < <(find "$STAGE" -type f -links +1 -print0)

# tar -h：把 /usr/bin/python3 → python3.12 等符号链接展开为实体文件，避免 Android
# 侧 toybox tar 在应用私有目录里创建 symlink 的限制（install-husk 的第二遍解压同理）。
# --hard-dereference: 把 hardlink（如 pydoc3 ↔ pydoc3.12）也全部展开成独立文件。
mkdir -p "$(dirname "$OUT_TAR")"
tar -C "$STAGE" -chzf "$OUT_TAR" --hard-dereference usr etc

# 硬校验：无符号链接/硬链接、关键文件齐全、架构为 AArch64
# 注意先落文件再 grep：pipefail 下 grep -q 提前退出会给 tar 发 SIGPIPE，误判为失败。
LIST="$WORK/tar-list.txt"
DETAIL="$WORK/tar-detail.txt"
tar tzf "$OUT_TAR" > "$LIST"
tar tzvf "$OUT_TAR" > "$DETAIL"
if grep -qE '^[lh]' "$DETAIL"; then
  echo "ERROR: tar 仍含符号链接/硬链接" >&2
  exit 1
fi
for must in usr/bin/python3 usr/bin/python3.12 \
            usr/lib/python3.12/_sysconfigdata__linux_aarch64-linux-gnu.py \
            usr/lib/aarch64-linux-gnu/libexpat.so.1 \
            usr/lib/aarch64-linux-gnu/libsqlite3.so.0 \
            usr/lib/aarch64-linux-gnu/libreadline.so.8 \
            etc/ssl/certs/ca-certificates.crt usr/lib/ssl/cert.pem; do
  grep -qx "$must" "$LIST" || { echo "ERROR: 缺少 $must" >&2; exit 1; }
done
if command -v readelf >/dev/null 2>&1; then
  readelf -h "$STAGE/usr/bin/python3.12" | grep -q 'AArch64' || { echo "ERROR: python3.12 不是 AArch64" >&2; exit 1; }
fi
echo "==> OK: $OUT_TAR ($(stat -c%s "$OUT_TAR") bytes)"
