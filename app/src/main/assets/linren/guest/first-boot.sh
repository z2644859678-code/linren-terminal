#!/system/bin/sh
# first-boot.sh (fail-soft 全链路模式) - 由 BootstrapService 在 Android 宿主侧调用。
#
# 参数：$1 = App files 目录绝对路径
#       $2 = APK 版本号（仅写日志，用于确认设备上跑的是哪一版）
#       $3 = Husk loader 绝对路径（applicationInfo.nativeLibraryDir/libld.so）
#
# 设计原则：每一步都记录 PASS/FAIL 并继续往下跑，不因单点失败提前中断；
#           结尾输出 === STAGE SUMMARY === 一次列全所有问题，再一次性修复。
# 启动契约严格对齐 Husk 官方 app-rs/src/term.rs + docs/RUNNING.md。
set -eu
umask 022
export PATH=/system/bin:/system/xbin:$PATH

FILES=${1:?usage: first-boot.sh <filesDir> [version] [loader]}
VERSION=${2:-unknown}
HUSK=$FILES/husk-bundle
ROOT=$FILES/root
BRIDGE=$FILES/linren
LOADER=${3:-$HUSK/libld.so}
ROOTFS_TAR=$HUSK/ubuntu-base-arm64.tar.gz
[ -f "$ROOTFS_TAR" ] || ROOTFS_TAR=$HUSK/ubuntu-base-arm64.tar
OUT=$FILES/linren/first-boot.log
SIGSYS_LOG=$FILES/linren/sigsys.log
STAGES=$FILES/linren/stages.txt
PORT=8765

mkdir -p "$BRIDGE" "$FILES/linren"
# 日志保留上一轮：失败原因不能被下一次重试覆盖掉
if [ -f "$OUT" ] && [ "$(wc -c < "$OUT" 2>/dev/null || echo 0)" -gt 262144 ]; then
    mv -f "$OUT" "$OUT.prev" 2>/dev/null || true
fi
: >> "$OUT"
log() { echo "$*" >> "$OUT"; echo "[linren] $*"; }
# 只写 logcat、不追加日志文件：失败回放 tail 时不能把回放内容再写回文件
echo_out() { echo "[linren] $*"; }
: > "$STAGES"
record_stage() {
    # $1=PASS|FAIL  $2=stage  $3=rc  $4=detail
    printf '%s|%s|%s|%s\n' "$1" "$2" "$3" "$4" >> "$STAGES"
    log "STAGE-RESULT $1 $2 rc=$3 $4"
}
print_summary() {
    log "=== STAGE SUMMARY ($(grep -c '^FAIL|' "$STAGES" 2>/dev/null || echo 0) failed) ==="
    echo_out "=== STAGE SUMMARY ==="
    while IFS= read -r _line; do
        echo_out "  $_line"
    done < "$STAGES"
}
finish() {
    # $1=0 ready / 72 degraded
    print_summary
    if [ "$1" -eq 0 ]; then
        echo "ready" > "$FILES/linren/state"
    else
        echo "degraded" > "$FILES/linren/state"
        dump_sigsys "final"
    fi
    exit "$1"
}

# 每轮诊断从干净的 sigsys.log 开始（上一轮另存）
if [ -s "$SIGSYS_LOG" ]; then
    mv -f "$SIGSYS_LOG" "$SIGSYS_LOG.prev" 2>/dev/null || true
fi
: > "$SIGSYS_LOG"

dump_sigsys() {
    _tag=$1
    echo_out "--- sigsys.log ($_tag) ---"
    if [ -s "$SIGSYS_LOG" ]; then
        tail -n 60 "$SIGSYS_LOG" | while IFS= read -r _l; do echo_out "  S| $_l"; done
    else
        echo_out "  S| (空：loader 未安装 SIGSYS handler，或进程在 handler 之前就被杀)"
    fi
    if [ -s "$ROOT/tmp/nr-sigsys.log" ]; then
        echo_out "--- guest fallback nr-sigsys.log ($_tag) ---"
        tail -n 30 "$ROOT/tmp/nr-sigsys.log" | while IFS= read -r _l; do echo_out "  G| $_l"; done
    fi
}

sha_of() { _h=$( (sha256sum "$1" 2>/dev/null || true) | cut -d' ' -f1); echo "${_h:-?}"; }

log "=== first-boot start $(date) version=$VERSION ==="
log "filesDir=$FILES"
log "loader=$LOADER sha256=$(sha_of "$LOADER")"
log "runtime=$(cat "$HUSK/VERSION" 2>/dev/null || echo '?') libc_sha256=$(sha_of "$HUSK/libc.so.6")"
log "rootfs tarball=$ROOTFS_TAR (含 patched libc)"
log "props: sdk=$(getprop ro.build.version.sdk 2>/dev/null || echo '?') " \
    "model=$(getprop ro.product.model 2>/dev/null || echo '?') " \
    "dns=$(getprop net.dns1 2>/dev/null || echo '?')/$(getprop net.dns2 2>/dev/null || echo '?')"

LIBS_BASE="$ROOT/lib/aarch64-linux-gnu:$ROOT/usr/lib/aarch64-linux-gnu:$ROOT/lib64:$ROOT/lib:$ROOT/usr/lib"
LIBS=$LIBS_BASE

# 环境变量由 install-husk.sh 内部的 loader 进程继承（.init_array 在 env -i 之前读取）
export NR_ROOTFS="$ROOT"
export NR_LD="$LOADER"
export NR_LIBRARY_PATH="$LIBS_BASE"
export NR_SIGSYS=log
export NR_SIGSYS_LOG="$SIGSYS_LOG"
export NR_DEBUG=1
export NR_BOOT_DEBUG=1
export GLIBC_TUNABLES=glibc.pthread.rseq=0

# ---------------------------------------------------------------------------
# STAGE=P0-prep：宿主 tar 首遍解压，给 P0 最小程序提供 rootfs
# ---------------------------------------------------------------------------
if [ ! -x "$ROOT/usr/bin/true" ]; then
    log "STAGE=P0-prep: 宿主 tar 首遍解压（供 P0 探测；hardlink/绝对链接报错预期）"
    rm -rf "$ROOT"
    mkdir -p "$ROOT"
    _rc=0
    tar xf "$ROOTFS_TAR" -C "$ROOT" > "$FILES/linren/.p0-tar.log" 2>&1 || _rc=$?
    _bad=0
    if grep -Eiv 'not under|link|had errors' "$FILES/linren/.p0-tar.log" \
        | grep -qiE 'error|cannot|denied|corrupt|unexpected'; then
        _bad=1
        log "ERROR: P0-prep tar 解压有异常，日志末尾:"
        tail -n 20 "$FILES/linren/.p0-tar.log" | while IFS= read -r _l; do echo_out "  | $_l"; done
    fi
    rm -f "$FILES/linren/.p0-tar.log"
    log "STAGE=P0-prep tar rc=$_rc bad=$_bad"
    if [ "$_bad" -eq 0 ]; then
        record_stage PASS P0-prep "$_rc" "host tar extract"
    else
        record_stage FAIL P0-prep "$_rc" "host tar extract had errors"
    fi
else
    record_stage PASS P0-prep 0 "rootfs already present"
fi

# ---------------------------------------------------------------------------
# STAGE=P0：loader 自身 + 最小程序（log 模式，捕获真实被拦 syscall）
# ---------------------------------------------------------------------------
log "STAGE=P0 loader probe: $LOADER"
_probe=$("$LOADER" 2>&1 || true)
log "  | loader probe output: $(printf '%s' "$_probe" | head -1)"
case "$_probe" in
    *"missing program name"*)
        log "STAGE=P0 loader exec: OK"
        record_stage PASS P0-loader 0 "nativeLibraryDir exec"
        ;;
    *)
        log "ERROR: loader cannot be executed from nativeLibraryDir"
        record_stage FAIL P0-loader 126 "$_probe"
        ;;
esac

p0_exec() {
    _p0rc=0
    ( cd "$ROOT" && \
      NR_ROOTFS="$ROOT" NR_LD="$LOADER" NR_LIBRARY_PATH="$LIBS_BASE" \
      NR_SIGSYS=log NR_SIGSYS_LOG="$SIGSYS_LOG" NR_DEBUG=1 \
      GLIBC_TUNABLES=glibc.pthread.rseq=0 \
      "$LOADER" --library-path "$LIBS_BASE" "$@" ) 2>&1 || _p0rc=$?
    return $_p0rc
}

_p0=0
_out=$(p0_exec usr/bin/true 2>&1) || _p0=$?
log "STAGE=P0 CMD=usr/bin/true rc=$_p0"
[ -n "$_out" ] && printf '%s\n' "$_out" | head -n 10 | while IFS= read -r _l; do log "  | $_l"; done
if [ "$_p0" -ne 0 ]; then
    log "ERROR: P0 usr/bin/true failed (rc=$_p0) under NR_SIGSYS=log"
    dump_sigsys "P0-true"
    record_stage FAIL P0-true "$_p0" "loader minimal program"
else
    record_stage PASS P0-true 0 "loader minimal program"
fi

_p0=0
_out=$(p0_exec usr/bin/env -i \
    PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
    HOME=/root TMPDIR=/tmp LANG=C.UTF-8 TERM=xterm-256color \
    GLIBC_TUNABLES=glibc.pthread.rseq=0 \
    NR_ROOTFS="$ROOT" NR_LD="$LOADER" NR_LIBRARY_PATH="$LIBS_BASE" \
    NR_SIGSYS=log NR_SIGSYS_LOG="$SIGSYS_LOG" \
    /bin/sh -c 'echo P0-shell-ok' 2>&1) || _p0=$?
log "STAGE=P0 CMD=/bin/sh -c echo rc=$_p0 out=$(printf '%s' "$_out" | head -1)"
if [ "$_p0" -ne 0 ]; then
    log "ERROR: P0 /bin/sh failed (rc=$_p0) under NR_SIGSYS=log"
    dump_sigsys "P0-shell"
    record_stage FAIL P0-shell "$_p0" "loader minimal shell"
else
    record_stage PASS P0-shell 0 "loader minimal shell"
fi

dump_sigsys "P0-pass"
log "STAGE=P0 完成; 切换到 NR_SIGSYS=table 继续 P2/P3"
export NR_SIGSYS=table

# ---------------------------------------------------------------------------
# STAGE=P2：安装器（两遍解压 + 符号链接 + libc + guest 工具 + DNS）
# ---------------------------------------------------------------------------
if [ ! -f "$ROOT/etc/os-release" ] || [ ! -f "$FILES/linren/rootfs.ok" ]; then
    log "STAGE=P2 -- install-husk.sh (解压 rootfs，约 1-3 分钟) --"
    rm -rf "$ROOT"
    RCFILE=$FILES/linren/.install.rc
    rm -f "$RCFILE"
    set +e
    ( /system/bin/sh "$HUSK/install-husk.sh" \
          --rootfs "$ROOTFS_TAR" --dest "$ROOT" --loader "$LOADER" --fresh; \
      echo $? > "$RCFILE" ) 2>&1 | while IFS= read -r line; do
        printf '%s\n' "$line" >> "$OUT"
        case "$line" in
            *"not under"*|*"Cannot hard link"*) ;;
            *) printf '%s\n' "$line" ;;
        esac
    done
    set -e
    irc=$(cat "$RCFILE" 2>/dev/null || echo 99)
    if [ "$irc" = 0 ] && [ -f "$ROOT/etc/os-release" ]; then
        date > "$FILES/linren/rootfs.ok"
        log "STAGE=P2 install-husk: OK (rc=0)"
        record_stage PASS P2-install 0 "install-husk.sh"
    else
        log "ERROR: install-husk.sh failed (rc=$irc); 日志末尾 80 行:"
        tail -n 80 "$OUT" | while IFS= read -r _l; do echo_out "  | $_l"; done
        dump_sigsys "P2-fail"
        record_stage FAIL P2-install "$irc" "install-husk.sh (tail in logcat)"
    fi
else
    log "STAGE=P2 -- rootfs already installed, skip extraction --"
    record_stage PASS P2-install 0 "rootfs.ok present"
fi

# 1b. 补丁 libc 是否真的落到树里
GUEST_LIBC=$ROOT/usr/lib/aarch64-linux-gnu/libc.so.6
[ -f "$GUEST_LIBC" ] || GUEST_LIBC=$ROOT/lib/aarch64-linux-gnu/libc.so.6
if [ -f "$HUSK/libc.so.6" ] && [ -f "$GUEST_LIBC" ]; then
    if cmp -s "$HUSK/libc.so.6" "$GUEST_LIBC"; then
        log "guest libc matches bundle's patched libc"
        record_stage PASS P2-libc 0 "patched libc present"
    else
        log "guest libc differs from bundle: restoring patched libc"
        cp "$HUSK/libc.so.6" "$GUEST_LIBC"
        chmod 755 "$GUEST_LIBC"
        if cmp -s "$HUSK/libc.so.6" "$GUEST_LIBC"; then
            log "guest libc restored"
            record_stage PASS P2-libc 0 "patched libc restored"
        else
            log "ERROR: guest libc restore failed"
            record_stage FAIL P2-libc 1 "libc cmp mismatch after restore"
        fi
    fi
else
    log "WARN: libc check skipped"
    record_stage FAIL P2-libc 1 "libc file missing"
fi

# DNS 兜底
RESOLV=$ROOT/etc/resolv.conf
if ! grep -q '^nameserver' "$RESOLV" 2>/dev/null; then
    mkdir -p "$ROOT/etc"
    printf 'nameserver 223.5.5.5\nnameserver 119.29.29.29\n' > "$RESOLV"
    log "resolv.conf had no nameserver; wrote public DNS fallback"
fi
chmod 644 "$RESOLV" 2>/dev/null || true
log "resolv.conf: $(tr '\n' ' ' < "$RESOLV" 2>/dev/null | cut -c1-200)"

LIBS=$LIBS_BASE
if [ -s "$ROOT/etc/ld.so.husk-path" ]; then
    LIBS="$LIBS_BASE:$(sed -n 's|^|'"$ROOT"'|p' "$ROOT/etc/ld.so.husk-path" | tr '\n' ':')"
fi
export NR_LIBRARY_PATH="$LIBS"

guest_exec() {
    ( cd "$ROOT" && \
      NR_ROOTFS="$ROOT" NR_LD="$LOADER" NR_LIBRARY_PATH="$LIBS" \
      NR_SIGSYS=table NR_SIGSYS_LOG="$SIGSYS_LOG" \
      "$LOADER" --library-path "$LIBS" usr/bin/env -i \
        PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
        HOME=/root TMPDIR=/tmp LANG=C.UTF-8 TERM=xterm-256color \
        GLIBC_TUNABLES=glibc.pthread.rseq=0 \
        NR_ROOTFS="$ROOT" NR_LD="$LOADER" NR_LIBRARY_PATH="$LIBS" \
        NR_SIGSYS=table NR_SIGSYS_LOG="$SIGSYS_LOG" \
        /bin/sh -c "$1" )
}

guest_run_logged() {
    _label=$1; shift
    _rc=0
    _out=$(guest_exec "$1" 2>&1) || _rc=$?
    if [ -n "$_out" ]; then
        printf '%s\n' "$_out" >> "$OUT"
    fi
    if [ "$_rc" -eq 0 ]; then
        log "$_label: OK"
    else
        log "$_label: FAILED (rc=$_rc)"
        if [ -n "$_out" ]; then
            printf '%s\n' "$_out" | tail -n 15 | while IFS= read -r _l; do echo_out "  | $_l"; done
        else
            log "  | (无输出：loader 没能启动 guest 进程，或命令立即退出)"
        fi
    fi
    RUN_RC=$_rc
}

guest_run_logged "guest preflight (echo)" 'echo guest-ok'
if [ "$RUN_RC" -eq 0 ]; then
    record_stage PASS P2-preflight 0 "guest echo"
else
    log "ERROR: guest 执行通道不可用"
    dump_sigsys "preflight-fail"
    record_stage FAIL P2-preflight "$RUN_RC" "guest echo"
fi

# ---------------------------------------------------------------------------
# STAGE=P3：联网能力（不因失败中断，后续阶段继续跑以暴露全部问题）
# ---------------------------------------------------------------------------
log "STAGE=P3 -- network bootstrap --"
_apt_ok=0
_i=0
while [ "$_i" -lt 3 ]; do
    guest_run_logged "apt-get update (try $((_i + 1)))" 'apt-get update -qq'
    if [ "$RUN_RC" -eq 0 ]; then _apt_ok=1; break; fi
    _i=$((_i + 1))
    [ "$_i" -lt 3 ] && sleep 4
done
if [ "$_apt_ok" -eq 0 ]; then
    log "  (apt-get update 3 次都失败，检查上面 resolv.conf / 网络权限)"
    dump_sigsys "apt-fail"
    record_stage FAIL P3-apt-update 1 "3 tries failed"
else
    record_stage PASS P3-apt-update 0 "apt-get update"
fi

_i=0
_pkg_ok=0
while [ "$_i" -lt 2 ]; do
    guest_run_logged "network tools install (try $((_i + 1)))" \
        'DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends ca-certificates python3 curl git openssh-client'
    if [ "$RUN_RC" -eq 0 ]; then _pkg_ok=1; break; fi
    _i=$((_i + 1))
    [ "$_i" -lt 2 ] && sleep 3
done
if [ "$_pkg_ok" -eq 0 ]; then
    record_stage FAIL P3-apt-install 1 "python3/curl/git install failed"
else
    record_stage PASS P3-apt-install 0 "python3/curl/git installed"
fi

guest_run_logged "GitHub HTTPS reachability" 'getent hosts github.com && curl -Is --max-time 10 https://github.com | head -1'
if [ "$RUN_RC" -eq 0 ]; then
    record_stage PASS P3-github 0 "HTTPS reachable"
else
    record_stage FAIL P3-github "$RUN_RC" "HTTPS unreachable"
fi
dump_sigsys "P3-end"

# ---------------------------------------------------------------------------
# STAGE=P4：放入前端与 agent，注册服务
# ---------------------------------------------------------------------------
set +e
mkdir -p "$ROOT/usr/local/share/linren"
rm -rf "$ROOT/usr/local/share/linren/web"
cp -r "$BRIDGE/web" "$ROOT/usr/local/share/linren/" 2>&1 || true
mkdir -p "$ROOT/usr/local/share/linren/agent" "$ROOT/usr/local/share/linren/guest"
cp "$BRIDGE/agent/linren-agent.py" "$ROOT/usr/local/share/linren/agent/" 2>&1 || true
# v1.0.16 新增：可选扩展模块（新能力默认关闭，缺失时旧逻辑完全不变）
cp "$BRIDGE/agent/linren_extensions.py" "$ROOT/usr/local/share/linren/agent/" 2>&1 || true
cp "$BRIDGE/guest/bootstrap-agent.sh" "$ROOT/usr/local/share/linren/guest/" 2>&1 || true
cp "$BRIDGE/guest/selfcheck.sh" "$ROOT/usr/local/share/linren/guest/" 2>&1 || true
cp "$BRIDGE/guest/first-boot.sh" "$ROOT/usr/local/share/linren/guest/" 2>&1 || true
cp "$BRIDGE/guest/start-agent.sh" "$ROOT/usr/local/share/linren/guest/" 2>&1 || true
OLD_AGENT_VER=$(cat "$ROOT/usr/local/share/linren/agent.version" 2>/dev/null || echo "")
echo "$VERSION" > "$ROOT/usr/local/share/linren/agent.version" 2>/dev/null || true
set -e
# 前端/agent 代码升级后必须停掉旧进程，否则 start-agent.sh 会误判"已在运行"而加载旧代码
if [ "$OLD_AGENT_VER" != "$VERSION" ]; then
    log "agent 代码升级 $OLD_AGENT_VER -> $VERSION，停止旧进程"
    _old=$(cat "$FILES/linren/agent.pid" 2>/dev/null || cat "$ROOT/run/linren-agent.pid" 2>/dev/null || true)
    case "$_old" in
        ''|*[!0-9]*) ;;
        *) kill "$_old" 2>/dev/null || true; sleep 0.3; kill -9 "$_old" 2>/dev/null || true ;;
    esac
    rm -f "$ROOT/run/linren-agent.pid" "$FILES/linren/agent.pid"
fi
if [ -f "$ROOT/usr/local/share/linren/web/index.html" ] && \
   [ -f "$ROOT/usr/local/share/linren/agent/linren-agent.py" ]; then
    record_stage PASS P4-files 0 "web + agent deployed"
else
    record_stage FAIL P4-files 1 "web or agent missing in rootfs"
fi

log "-- bootstrap agent --"
guest_run_logged "bootstrap-agent.sh" 'sh /usr/local/share/linren/guest/bootstrap-agent.sh'
if [ "$RUN_RC" -eq 0 ]; then
    record_stage PASS P4-bootstrap 0 "bootstrap-agent.sh"
else
    log "ERROR: bootstrap-agent.sh failed"
    record_stage FAIL P4-bootstrap "$RUN_RC" "bootstrap-agent.sh"
fi

# ---------------------------------------------------------------------------
# STAGE=P5：多路径启动常驻 agent
# ---------------------------------------------------------------------------
if "${SH:-/system/bin/sh}" "$BRIDGE/guest/start-agent.sh" "$FILES" "$LOADER" >> "$OUT" 2>&1; then
    [ -f "$FILES/linren/port" ] || echo "$PORT" > "$FILES/linren/port"
    log "agent ready: http://127.0.0.1:$(cat "$FILES/linren/port")/"
    log "=== first-boot OK $(date) ==="
    record_stage PASS P5-agent 0 "listener ready"
    finish 0
fi

log "ERROR: agent did not become ready (所有候选路径均已尝试)"
record_stage FAIL P5-agent 72 "see === AGENT TRY SUMMARY === above"
echo_out "--- agent-tries summary ---"
cat "$FILES/linren/agent-tries.txt" 2>/dev/null | while IFS= read -r _l; do echo_out "  A| $_l"; done
echo_out "--- agent.log (last 40 lines) ---"
tail -n 40 "$FILES/linren/agent.log" 2>/dev/null | while IFS= read -r _l; do echo_out "  | $_l"; done
finish 72
