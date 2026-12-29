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
# 幂等安装标记：P0/P2（rootfs 解压 + husk 链接修复）全部完成后落盘
MARKER=$BRIDGE/husk_install_complete
# P3 网络引导后台化：独立脚本 + 日志 + 完成标记 + PID
NET_SCRIPT=$BRIDGE/net-bootstrap.sh
NET_LOG=$BRIDGE/network-bootstrap.log
NET_DONE=$BRIDGE/network-bootstrap.done
NET_PIDFILE=$BRIDGE/network-bootstrap.pid
# P0：离线 Python 运行时（APK assets 随包携带；首启本地解压，不再依赖联网 apt）
# 注意：aapt2 会把 assets 的 *.tar.gz 展开为未压缩的 *.tar（去掉 .gz 后缀），与
# ubuntu-base-arm64.tar.gz 相同；两种文件名都认，解压参数按扩展名区分。
PY_RUNTIME_BUNDLE=$BRIDGE/runtime/python-runtime-arm64.tar.gz
[ -f "$PY_RUNTIME_BUNDLE" ] || PY_RUNTIME_BUNDLE=$BRIDGE/runtime/python-runtime-arm64.tar
PY_RUNTIME_MARK=$BRIDGE/python_runtime.ok
# P3 超时策略：前台/P4/P5 零等待（UI 不被阻塞），15 秒内未就绪即按 degraded
# 放行；后台网络任务本身有 360 秒有限总预算，到期强制终止，杜绝无限挂起。
# 注意：不能只给后台 15 秒——真机上 apt-get update + 安装 python3 常超过 15 秒，
# 提前杀掉会让 python3 永远装不上、agent 永远起不来。
P3_UI_GRACE=15
P3_HARD_TIMEOUT=360
export P3_HARD_TIMEOUT
# P3 完成后的本地收尾（补跑 bootstrap-agent/start-agent），独立于网络任务
POST_SCRIPT=$BRIDGE/post-net-bootstrap.sh
POST_PIDFILE=$BRIDGE/post-net-bootstrap.pid
# NR 信号处理器一次性 guard（shell 变量 + 持久标记双保险，杜绝 nr-init/处理器重建循环）
NR_HANDLER_GUARD=$BRIDGE/.nr-sighandler-once

mkdir -p "$BRIDGE" "$FILES/linren"
# 日志保留上一轮：失败原因不能被下一次重试覆盖掉
if [ -f "$OUT" ] && [ "$(wc -c < "$OUT" 2>/dev/null || echo 0)" -gt 262144 ]; then
    mv -f "$OUT" "$OUT.prev" 2>/dev/null || true
fi
: >> "$OUT"
log() { echo "$*" >> "$OUT"; echo "[linren] $*"; }
# 只写 logcat、不追加日志文件：失败回放 tail 时不能把回放内容再写回文件
echo_out() { echo "[linren] $*"; }
# 进度条机器可读打点：stdout 输出 @@PROGRESS <0-100> <简短中文阶段标签>。
# 同时原样追加进 first-boot.log，便于事后回放时间线；stdout 行不加 [linren] 前缀。
progress() {
    _pct=$1; _label=$2
    case "$_pct" in
        ''|*[!0-9]*) return 0 ;;
    esac
    [ "$_pct" -ge 0 ] 2>/dev/null || _pct=0
    [ "$_pct" -le 100 ] 2>/dev/null || _pct=100
    printf '@@PROGRESS %s %s\n' "$_pct" "$_label"
    printf '@@PROGRESS %s %s\n' "$_pct" "$_label" >> "$OUT" 2>/dev/null || true
}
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
    storage_report 2>/dev/null || true
    print_summary
    if [ "$1" -eq 0 ]; then
        echo "ready" > "$FILES/linren/state"
    else
        # 后台 P3 可能已经异步补完并写入 ready，不能被后到的 degraded 覆盖
        if [ "$(cat "$FILES/linren/state" 2>/dev/null || true)" != "ready" ]; then
            echo "degraded" > "$FILES/linren/state"
        fi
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
# 进度打点 2：P0 起步（在任何重活之前，保证 UI 立刻收到首个 @@PROGRESS）
# ---------------------------------------------------------------------------
progress 2 "P0起步"

# ---------------------------------------------------------------------------
# 幂等安装标记校验：husk_install_complete 存在 + rootfs 关键文件完好时，
# 本次启动跳过完整 P2 解压/tar/链接修复，只跑 P0 loader 探针与快速校验。
# 实际 rootfs 目标是 $FILES/root（即 $ROOT），guest shell 为 $ROOT/bin/sh，
# husk loader 目标为 $LOADER（默认 $FILES/husk-bundle/libld.so）。
# ---------------------------------------------------------------------------
MARKER_OK=0
marker_is_valid() {
    [ -f "$MARKER" ] || return 1
    # 标记必须是完整安装后写出的 status=complete（半截/手写文件不认）
    grep -q '^status=complete' "$MARKER" 2>/dev/null || return 1
    # rootfs 关键文件：guest /bin/sh（usrmerge 下为指向 usr/bin 的符号链接）
    [ -e "$ROOT/bin/sh" ] || return 1
    # guest 最小程序与 os-release（现有 P0/P2 流程同样以这两个路径为准）
    [ -e "$ROOT/usr/bin/true" ] || return 1
    [ -f "$ROOT/etc/os-release" ] || return 1
    # husk loader 目标必须仍在且可执行（宿主 ARM 二进制）
    [ -x "$LOADER" ] || return 1
    return 0
}
if marker_is_valid; then
    MARKER_OK=1
    log "STAGE=MARKER: 检测到完整安装标记 $MARKER ($(tr '\n' ' ' < "$MARKER" 2>/dev/null | cut -c1-200))"
else
    log "STAGE=MARKER: 无有效 husk_install_complete，本次执行完整安装编排"
fi

# ---------------------------------------------------------------------------
# NR 信号处理器 / nr-init 幂等守卫。
# loader 的 SIGSYS handler 由每个 guest 进程自行安装；shell 侧任何“重建信号
# 处理器 / 重新 nr-init”的恢复动作都必须先过本 guard：同一进程内只执行一次
# （_NR_HANDLER_DONE shell 变量），跨脚本重入用 $NR_HANDLER_GUARD 文件兜底，
# 从根上消除 nr-init|sigaction 无限重建循环。守卫本身不做任何循环重试。
# ---------------------------------------------------------------------------
_NR_HANDLER_DONE=0
ensure_nr_signal_handler() {
    [ "$_NR_HANDLER_DONE" -eq 1 ] && return 0
    if [ -f "$NR_HANDLER_GUARD" ]; then
        _NR_HANDLER_DONE=1
        log "NR signal guard: 已在既往引导安装过一次性处理器守卫，跳过重建"
        return 0
    fi
    mkdir -p "$BRIDGE" 2>/dev/null || true
    {
        echo "status=installed"
        echo "ts=$(date +%s 2>/dev/null || echo 0)"
        echo "version=$VERSION"
        echo "pid=$$"
    } > "$NR_HANDLER_GUARD.tmp" 2>/dev/null && \
        mv -f "$NR_HANDLER_GUARD.tmp" "$NR_HANDLER_GUARD" 2>/dev/null || true
    _NR_HANDLER_DONE=1
    # 一次性选定诊断模式（P0 用 log，P0 结束后统一切 table），不重复安装处理器
    export NR_SIGSYS="${NR_SIGSYS:-log}"
    log "NR signal guard: 信号处理器/nr-init 重建守卫已一次性安装 (guard=$NR_HANDLER_GUARD)"
    return 0
}
ensure_nr_signal_handler

# 进度打点 10：rootfs 校验结论（只做文件级快速校验，不触碰 tar）
if [ "$MARKER_OK" -eq 1 ]; then
    progress 10 "rootfs校验通过"
else
    progress 10 "rootfs待安装"
fi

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
# 已安装完成（MARKER 有效）时跳过探针：避免冷启动重复拉起 loader / nr-init 信号
# 处理器初始化，也缩短已安装机型的启动耗时。
# ---------------------------------------------------------------------------
if [ "$MARKER_OK" -eq 1 ]; then
    log "STAGE=P0 skip: husk_install_complete valid, skip loader probes"
    record_stage PASS P0-loader 0 "install complete; probes skipped"
else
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
fi
log "STAGE=P0 完成; 切换到 NR_SIGSYS=table 继续 P2/P3"
export NR_SIGSYS=table

# ---------------------------------------------------------------------------
# STAGE=P2：安装器（两遍解压 + 符号链接 + libc + guest 工具 + DNS）
# 幂等编排：husk_install_complete 标记 + 关键文件校验通过时，整个解压/tar/
# 链接修复流程跳过，只保留快速文件校验与 libc 比对修复（廉价且幂等）。
# ---------------------------------------------------------------------------
_p2_ok=0
if [ "$MARKER_OK" -eq 1 ]; then
    # 快速路径：不跑 install-husk.sh、不做两遍 tar、不重建绝对/硬链接
    progress 15 "rootfs已安装"
    log "STAGE=P2 -- husk_install_complete 有效，跳过完整 P2 解压/tar/链接修复，仅快速校验 --"
    record_stage PASS P2-install 0 "husk_install_complete fast path"
    _p2_ok=1
    progress 55 "rootfs快速校验"
elif [ ! -f "$ROOT/etc/os-release" ] || [ ! -f "$FILES/linren/rootfs.ok" ]; then
    # 解压前打点 15（tar 无进度回调，只能在前后打点）
    progress 15 "rootfs解压中"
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
    # 解压后打点 55（无论成败，tar 阶段已结束，后续为校验/修复）
    progress 55 "rootfs解压完成"
    if [ "$irc" = 0 ] && [ -f "$ROOT/etc/os-release" ]; then
        date > "$FILES/linren/rootfs.ok"
        log "STAGE=P2 install-husk: OK (rc=0)"
        record_stage PASS P2-install 0 "install-husk.sh"
        _p2_ok=1
    else
        log "ERROR: install-husk.sh failed (rc=$irc); 日志末尾 80 行:"
        tail -n 80 "$OUT" | while IFS= read -r _l; do echo_out "  | $_l"; done
        dump_sigsys "P2-fail"
        record_stage FAIL P2-install "$irc" "install-husk.sh (tail in logcat)"
    fi
else
    progress 15 "rootfs已安装"
    log "STAGE=P2 -- rootfs already installed, skip extraction --"
    record_stage PASS P2-install 0 "rootfs.ok present"
    _p2_ok=1
    progress 55 "rootfs快速校验"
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

# ---------------------------------------------------------------------------
# P0/P2 全部完成（rootfs 解压 + husk 两遍链接修复 + libc 校对）后写持久幂等
# 标记 husk_install_complete。旧版本已装好（有 rootfs.ok）但缺标记的树也在此
# 补写，保证下一次启动直接走快速路径。
# ---------------------------------------------------------------------------
if [ "$_p2_ok" -eq 1 ] && [ -e "$ROOT/bin/sh" ] && [ -f "$ROOT/etc/os-release" ] && [ -x "$LOADER" ]; then
    if [ ! -f "$MARKER" ]; then
        _mk_ts=$(date +%s 2>/dev/null || echo 0)
        {
            echo "status=complete"
            echo "version=$VERSION"
            echo "ts=$_mk_ts"
            echo "date=$(date 2>/dev/null || echo unknown)"
            echo "filesDir=$FILES"
            echo "rootfs=$ROOT"
            echo "loader=$LOADER"
            echo "rootfsOk=$([ -f "$FILES/linren/rootfs.ok" ] && echo present || echo reconciled)"
        } > "$MARKER.tmp" 2>/dev/null && mv -f "$MARKER.tmp" "$MARKER" 2>/dev/null || true
        log "STAGE=MARKER: 写入 husk_install_complete -> $MARKER (version=$VERSION ts=$_mk_ts)"
    else
        log "STAGE=MARKER: $MARKER 已存在，保持幂等不重写"
    fi
fi
progress 65 "husk安装完成"

# ---------------------------------------------------------------------------
# DNS：优先继承宿主系统 DNS（宿主 ConnectivityManager 注入 LINREN_HOST_DNS、
# getprop net.dns1..4、其它 *dns* 属性、/system/etc/resolv.conf）；境外 DNS
# 只作备用；统一 options timeout:1 attempts:2，避免解析挂起拖死网络段。
# ---------------------------------------------------------------------------
host_dns_append() {
    _cand=$1
    _seen=$2
    [ -n "$_cand" ] || { echo "$_seen"; return 0; }
    case "$_cand" in
        0.0.0.0|::|::0|*[!0-9a-fA-F:.]*) echo "$_seen"; return 0 ;;
    esac
    case " $_seen " in
        *" $_cand "*) echo "$_seen"; return 0 ;;
    esac
    echo "${_seen:+$_seen }$_cand"
}
host_dns_list() {
    _seen=""
    if [ -n "${LINREN_HOST_DNS:-}" ]; then
        for _ns in $LINREN_HOST_DNS; do
            _seen=$(host_dns_append "$_ns" "$_seen")
        done
    fi
    for _prop in net.dns1 net.dns2 net.dns3 net.dns4; do
        _ns=$( (getprop "$_prop" 2>/dev/null || /system/bin/getprop "$_prop" 2>/dev/null) | tr -d ' \r\n\t' || true)
        _seen=$(host_dns_append "$_ns" "$_seen")
    done
    if [ -z "$_seen" ]; then
        _props=$( (getprop 2>/dev/null || /system/bin/getprop 2>/dev/null) | sed -n 's/^\[[^]]*dns[0-9]*\]: \[\([^]]*\)\]$/\1/p' || true)
        for _ns in $_props; do
            _ns=$(printf '%s' "$_ns" | tr -d ' \r\n\t')
            _seen=$(host_dns_append "$_ns" "$_seen")
        done
    fi
    if [ -z "$_seen" ] && [ -r /system/etc/resolv.conf ]; then
        _sysns=$(sed -n 's/^[[:space:]]*nameserver[[:space:]][[:space:]]*\([^[:space:]]*\).*/\1/p' /system/etc/resolv.conf 2>/dev/null || true)
        for _ns in $_sysns; do
            _seen=$(host_dns_append "$_ns" "$_seen")
        done
    fi
    echo "$_seen"
}
HOST_DNS=$(host_dns_list || true)
export LINREN_HOST_DNS="$HOST_DNS"
RES_OPTIONS="timeout:1 attempts:2"
export RES_OPTIONS
log "host DNS: ${HOST_DNS:-<none, use fallback>}"
RESOLV=$ROOT/etc/resolv.conf
mkdir -p "$ROOT/etc" 2>/dev/null || true
_hosts="$HOST_DNS"
if [ -z "$_hosts" ] && [ -s "$RESOLV" ]; then
    _hosts=$(sed -n 's/^[[:space:]]*nameserver[[:space:]][[:space:]]*\([^[:space:]]*\).*/\1/p' "$RESOLV" 2>/dev/null | tr '\n' ' ' || true)
fi
_tmp_resolv="$ROOT/etc/.resolv.conf.linren.$$"
_seen=""
{
    if [ -n "$_hosts" ]; then
        for _ns in $_hosts; do
            _seen=$(host_dns_append "$_ns" "$_seen")
        done
    else
        # 未取到宿主 DNS：国内公共 DNS 兜底，境外 DNS 仍排在后面
        for _ns in 223.5.5.5 119.29.29.29; do
            _seen=$(host_dns_append "$_ns" "$_seen")
        done
    fi
    for _ns in $_seen; do echo "nameserver $_ns"; done
    for _ns in 1.1.1.1 8.8.8.8; do
        case " $_seen " in
            *" $_ns "*) ;;
            *) _seen="$_seen $_ns"; echo "nameserver $_ns" ;;
        esac
    done
    echo "options timeout:1 attempts:2"
} > "$_tmp_resolv" && mv -f "$_tmp_resolv" "$RESOLV" || {
    rm -f "$_tmp_resolv" 2>/dev/null || true
    if ! grep -q '^nameserver' "$RESOLV" 2>/dev/null; then
        printf 'nameserver 223.5.5.5\nnameserver 119.29.29.29\nnameserver 1.1.1.1\noptions timeout:1 attempts:2\n' > "$RESOLV"
    fi
}
chmod 644 "$RESOLV" 2>/dev/null || true
log "resolv.conf: $(tr '\n' ' ' < "$RESOLV" 2>/dev/null | cut -c1-240)"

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
        RES_OPTIONS="timeout:1 attempts:2" \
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

# 存储占用只读诊断：finish 时若尚无报告则输出一次 guest 内 du -sm 摘要（单位 MB），
# 写入 first-boot.log 并落盘 storage-report.txt，用于定位「数据 700MB+」的构成。
# 纯只读，不改动任何文件；报告已存在则跳过（不拖慢后续启动）。
storage_report() {
    [ -x "$ROOT/usr/bin/du" ] || return 0
    [ -f "$BRIDGE/storage-report.txt" ] && return 0
    _rep=$(guest_exec 'du -sm /usr/local /usr/lib /usr/share /usr/bin /var/lib/apt /var/cache/apt /var/lib/dpkg /root/.linren /root/.cache /opt /home /tmp 2>/dev/null | sort -rn | head -25' 2>&1) || true
    [ -n "$_rep" ] || return 0
    log "=== 存储占用（guest du -sm，单位 MB；只读诊断）==="
    printf '%s\n' "$_rep" | while IFS= read -r _line; do log "  DU| $_line"; done
    printf '%s\n' "$_rep" > "$BRIDGE/storage-report.txt" 2>/dev/null || true
}
# 进度打点 75：husk 链接/guest 执行通道与账号体系（install-husk 内完成）已就绪
progress 75 "链接账号校验"

# ---------------------------------------------------------------------------
# STAGE=P2-python（P0）：随包离线 Python 运行时。
# 资产由 APK 释放到 $BRIDGE/runtime/python-runtime-arm64.tar.gz（约 7.6MB tar.gz，
# 解压约 28MB：python3.12-minimal + 完整标准库 + libexpat/libreadline/libsqlite3
# 三个缺失依赖库 + CA 根证书；tar 内无符号链接/硬链接，Android toybox tar 可直接解）。
# 全部本地解压，不联网、不跑 apt。成功后 P3 直接跳过 apt 联网段，因而不再生成
# /var/lib/apt/lists 与 /var/cache/apt 等缓存。仅当运行时缺失/校验失败时才回退旧的联网安装。
# ---------------------------------------------------------------------------
_py_ok=0
if [ -x "$ROOT/usr/bin/python3" ] && [ -f "$ROOT/usr/lib/python3.12/json/__init__.py" ] && \
   [ -f "$ROOT/etc/ssl/certs/ca-certificates.crt" ]; then
    log "STAGE=P2-python -- python3 运行时已存在，跳过解压"
    record_stage PASS P2-python 0 "already present"
    _py_ok=1
elif [ -f "$PY_RUNTIME_BUNDLE" ]; then
    progress 72 "解压 Python 运行时"
    _py_size=$(wc -c < "$PY_RUNTIME_BUNDLE" 2>/dev/null || echo '?')
    log "STAGE=P2-python -- 解压离线 Python 运行时 ($_py_size bytes) -> $ROOT"
    _py_rc=0
    case "$PY_RUNTIME_BUNDLE" in
        *.gz) tar xzf "$PY_RUNTIME_BUNDLE" -C "$ROOT" 2>>"$OUT" || _py_rc=$? ;;
        *)    tar xf  "$PY_RUNTIME_BUNDLE" -C "$ROOT" 2>>"$OUT" || _py_rc=$? ;;
    esac
    if [ "$_py_rc" -eq 0 ]; then
        # toybox tar 解压按 umask 落盘，显式修复关键权限（解释器可执行、其余可读）
        chmod 755 "$ROOT/usr/bin/python3" "$ROOT/usr/bin/python3.12" 2>/dev/null || true
        chmod 644 "$ROOT/etc/ssl/certs/ca-certificates.crt" "$ROOT/usr/lib/ssl/cert.pem" 2>/dev/null || true
        chmod -R a+rX "$ROOT/usr/lib/python3.12" "$ROOT/usr/lib/ssl" 2>/dev/null || true
        guest_run_logged "python3 runtime verify" 'python3 -V && python3 -c "import json, http.server, urllib.request, argparse, pathlib, ssl, sqlite3" >/dev/null && echo python3-runtime-ok'
        if [ "$RUN_RC" -eq 0 ]; then
            _py_ok=1
            date > "$PY_RUNTIME_MARK" 2>/dev/null || true
            record_stage PASS P2-python 0 "offline runtime extracted"
        else
            record_stage FAIL P2-python 1 "extracted but python3 verify failed"
        fi
    else
        log "  离线 Python 运行时 tar 解压失败 rc=$_py_rc"
        record_stage FAIL P2-python "$_py_rc" "tar extract failed"
    fi
else
    log "WARN: 离线 Python 运行时缺失：$PY_RUNTIME_BUNDLE（回退联网 apt）"
    record_stage FAIL P2-python 1 "bundle missing (fallback to apt)"
fi

# ---------------------------------------------------------------------------
# STAGE=P3：联网能力整体后台化（apt update/装包、GitHub 可达性、DNS 拉取）。
# 主流程在启动后台任务后立即继续 P4/P5，绝不等待网络；前台在 15s 内未就绪即
# 按 degraded 放行（UI 零阻塞）。后台网络任务有 P3_HARD_TIMEOUT 秒有限总预算：
# 优先 `timeout $P3_HARD_TIMEOUT`（toybox 自带），不存在时由后台脚本的看门狗按
# PID/进程组 kill。网络失败只写日志与 STAGES 并降级，不阻断 agent 启动与脚本退出 0。
# 下列 heredoc 生成独立的 $NET_SCRIPT（运行时产物，非仓库源文件），把原 P3
# 全部步骤连同其 log/record_stage/guest_exec 辅助函数原样搬入后台进程。
# ---------------------------------------------------------------------------
build_net_bootstrap_script() {
    cat > "$NET_SCRIPT" <<'NETBOOT_EOF'
#!/system/bin/sh
# net-bootstrap.sh - 由 first-boot.sh 生成的 P3 后台网络引导（总预算有限，默认 360s）。
# 用法: net-bootstrap.sh <filesDir> [loader] [--watchdog] [--group]
# 与主流程完全解耦：所有输出进 network-bootstrap.log 并追加 first-boot.log。
set -eu
umask 022
trap '' HUP
export PATH=/system/bin:/system/xbin:$PATH
P3_HARD_TIMEOUT=${P3_HARD_TIMEOUT:-360}

FILES=${1:?usage: net-bootstrap.sh <filesDir> [loader] [--watchdog] [--group]}
LOADER=${2:-$FILES/husk-bundle/libld.so}
NET_WD=${3:-}
NET_GROUP_ARG=${4:-}
HUSK=$FILES/husk-bundle
ROOT=$FILES/root
BRIDGE=$FILES/linren
OUT=$BRIDGE/first-boot.log
SIGSYS_LOG=$BRIDGE/sigsys.log
STAGES=$BRIDGE/stages.txt
NET_DONE=$BRIDGE/network-bootstrap.done
mkdir -p "$BRIDGE" 2>/dev/null || true

log() { echo "$*" >> "$OUT" 2>/dev/null || true; echo "[linren-net] $*"; }
record_stage() {
    # 与 first-boot.sh 完全一致的 STAGES 行格式
    printf '%s|%s|%s|%s\n' "$1" "$2" "$3" "$4" >> "$STAGES" 2>/dev/null || true
    log "STAGE-RESULT $1 $2 rc=$3 $4"
}
dump_sigsys() {
    _tag=$1
    if [ -s "$SIGSYS_LOG" ]; then
        tail -n 40 "$SIGSYS_LOG" 2>/dev/null | while IFS= read -r _l; do echo "[linren-net]   S| $_l"; done
    fi
    if [ -s "$ROOT/tmp/nr-sigsys.log" ]; then
        tail -n 20 "$ROOT/tmp/nr-sigsys.log" 2>/dev/null | while IFS= read -r _l; do echo "[linren-net]   G| $_l"; done
    fi
}

LIBS_BASE="$ROOT/lib/aarch64-linux-gnu:$ROOT/usr/lib/aarch64-linux-gnu:$ROOT/lib64:$ROOT/lib:$ROOT/usr/lib"
LIBS=$LIBS_BASE
if [ -s "$ROOT/etc/ld.so.husk-path" ]; then
    LIBS="$LIBS_BASE:$(sed -n 's|^|'"$ROOT"'|p' "$ROOT/etc/ld.so.husk-path" | tr '\n' ':')"
fi

guest_exec() {
    ( cd "$ROOT" && \
      NR_ROOTFS="$ROOT" NR_LD="$LOADER" NR_LIBRARY_PATH="$LIBS" \
      NR_SIGSYS=table NR_SIGSYS_LOG="$SIGSYS_LOG" \
      "$LOADER" --library-path "$LIBS" usr/bin/env -i \
        PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
        HOME=/root TMPDIR=/tmp LANG=C.UTF-8 TERM=xterm-256color \
        GLIBC_TUNABLES=glibc.pthread.rseq=0 \
        RES_OPTIONS="timeout:1 attempts:2" \
        NR_ROOTFS="$ROOT" NR_LD="$LOADER" NR_LIBRARY_PATH="$LIBS" \
        NR_SIGSYS=table NR_SIGSYS_LOG="$SIGSYS_LOG" \
        /bin/sh -c "$1" )
}

RUN_RC=0
guest_run_logged() {
    _label=$1; shift
    _rc=0
    _out=$(guest_exec "$1" 2>&1) || _rc=$?
    if [ -n "$_out" ]; then
        printf '%s\n' "$_out" >> "$OUT" 2>/dev/null || true
    fi
    if [ "$_rc" -eq 0 ]; then
        log "$_label: OK"
    else
        log "$_label: FAILED (rc=$_rc)"
        if [ -n "$_out" ]; then
            printf '%s\n' "$_out" | tail -n 15 | while IFS= read -r _l; do echo "[linren-net]   | $_l"; done
        fi
    fi
    RUN_RC=$_rc
}

# 无 `timeout` 命令时的内置看门狗：达到总预算后按 PID（有 setsid 新进程组时按组）
# 强杀整个网络引导，保证后台任务自身也不会无限重建/挂死。
if [ "$NET_WD" = "--watchdog" ]; then
    _net_self=$$
    _net_group=0
    [ "$NET_GROUP_ARG" = "--group" ] && _net_group=1
    (
        _w=0
        while [ "$_w" -lt "$P3_HARD_TIMEOUT" ]; do
            [ -f "$NET_DONE" ] && exit 0
            kill -0 "$_net_self" 2>/dev/null || exit 0
            sleep 1
            _w=$((_w + 1))
        done
        log "P3 network bootstrap 硬超时 ${P3_HARD_TIMEOUT}s：看门狗终止 pid=$_net_self group=$_net_group"
        if [ "$_net_group" -eq 1 ]; then
            kill -TERM -"$_net_self" 2>/dev/null || true
        else
            kill -TERM "$_net_self" 2>/dev/null || true
            if command -v pgrep >/dev/null 2>&1; then
                for _cp in $(pgrep -P "$_net_self" 2>/dev/null); do kill -TERM "$_cp" 2>/dev/null || true; done
            fi
        fi
        sleep 1
        if [ "$_net_group" -eq 1 ]; then
            kill -KILL -"$_net_self" 2>/dev/null || true
        else
            kill -KILL "$_net_self" 2>/dev/null || true
        fi
    ) &
fi

log "STAGE=P3 -- network bootstrap (background, hard cap ${P3_HARD_TIMEOUT}s) --"
# 快速路径：python3 与标准库已在（已安装机型）时直接成功返回，不碰网络、不碰 apt 锁。
guest_run_logged "python3 fast probe" 'command -v python3 >/dev/null 2>&1 && python3 -c "import json, http.server, urllib.request, argparse, pathlib" >/dev/null 2>&1'
if [ "$RUN_RC" -eq 0 ]; then
    log "network bootstrap: python3 already present; skip apt"
    record_stage PASS P3-py-ready 0 "python3 present (background)"
    printf 'status=ok\nreason=python3-present\n' > "$NET_DONE" 2>/dev/null || true
    log "STAGE=P3 -- network bootstrap background finished $(date) --"
    exit 0
fi

# 限时 + 短超时：apt 锁被另一进程占用时最多等 5 秒（不无限阻塞），
# 单连接超时 8 秒、不重试、强制 IPv4；每步各有秒级上限，整体由外层总预算兜底。
APT_OPTS="-o Acquire::http::Timeout=8 -o Acquire::https::Timeout=8 -o Acquire::Retries=0 -o Acquire::ForceIPv4=true -o Acquire::http::Pipeline-Depth=0 -o DPkg::Lock::Timeout=5"
_apt_ok=0
for _try in 1 2; do
    guest_run_logged "apt-get update (try $_try)" "timeout -k 3 60 apt-get $APT_OPTS update -qq"
    if [ "$RUN_RC" -eq 0 ]; then _apt_ok=1; break; fi
    [ "$_try" -eq 1 ] && sleep 1
done
if [ "$_apt_ok" -eq 0 ]; then
    log "  (apt-get update 失败：检查上面 resolv.conf / 网络权限 / apt 锁；后台降级，不阻断 agent)"
    dump_sigsys "apt-fail"
    record_stage FAIL P3-apt-update 1 "2 tries failed (background)"
    printf 'status=degraded\nreason=apt-update-failed\n' > "$NET_DONE" 2>/dev/null || true
else
    record_stage PASS P3-apt-update 0 "apt-get update (background)"
fi

# 分两段安装：agent 只需要 python3，先装 ca-certificates + python3 并立即落
# NET_DONE，post-P3 就能拉起 agent；curl/git/openssh-client 作为可选增强后装。
_pkg_ok=0
if [ "$_apt_ok" -eq 1 ]; then
    guest_run_logged "python3 install" \
        "timeout -k 5 120 env DEBIAN_FRONTEND=noninteractive apt-get $APT_OPTS install -y -qq --no-install-recommends ca-certificates python3"
    if [ "$RUN_RC" -eq 0 ]; then _pkg_ok=1; fi
fi
if [ "$_pkg_ok" -eq 0 ]; then
    record_stage FAIL P3-apt-install 1 "python3 install failed (background)"
else
    record_stage PASS P3-apt-install 0 "python3 installed (background)"
fi

# 以 python3 真正可用为成功标准；先落 NET_DONE，post-P3 收尾即可开始
guest_run_logged "python3 verify" 'command -v python3 >/dev/null 2>&1 && python3 -c "import json, http.server, urllib.request, argparse, pathlib" >/dev/null 2>&1'
if [ "$RUN_RC" -eq 0 ]; then
    _p3_status=ok; _p3_reason=python3-ready
else
    _p3_status=degraded; _p3_reason=python3-missing
fi
printf 'status=%s\nreason=%s\n' "$_p3_status" "$_p3_reason" > "$NET_DONE" 2>/dev/null || true

# 可选工具：失败不影响 agent 就绪，也不改已落盘状态
if [ "$_p3_status" = "ok" ] && [ "$_apt_ok" -eq 1 ]; then
    guest_run_logged "optional network tools install" \
        "timeout -k 5 90 env DEBIAN_FRONTEND=noninteractive apt-get $APT_OPTS install -y -qq --no-install-recommends curl git openssh-client"
    if [ "$RUN_RC" -eq 0 ]; then
        record_stage PASS P3-apt-extras 0 "curl/git/openssh-client installed (background)"
    else
        record_stage FAIL P3-apt-extras "$RUN_RC" "optional tools install failed (background)"
    fi
fi

guest_run_logged "GitHub HTTPS reachability" 'curl -Is --max-time 4 --connect-timeout 2 https://github.com | head -1'
if [ "$RUN_RC" -eq 0 ]; then
    record_stage PASS P3-github 0 "HTTPS reachable (background)"
else
    record_stage FAIL P3-github "$RUN_RC" "HTTPS unreachable (background)"
fi
dump_sigsys "P3-end"
log "STAGE=P3 -- network bootstrap background finished status=$_p3_status $(date) --"
exit 0
NETBOOT_EOF
    chmod 755 "$NET_SCRIPT" 2>/dev/null || true
}
build_net_bootstrap_script

# 提前把 guest 脚本放好：后台 P3 可能比 P4 先完成，post-P3 补跑时不能因
# bootstrap-agent.sh 尚未由 P4 拷入而失败（首次安装竞态）。
mkdir -p "$ROOT/usr/local/share/linren/guest" 2>/dev/null || true
for _s in bootstrap-agent.sh selfcheck.sh first-boot.sh start-agent.sh linren-xrun; do
    [ -f "$BRIDGE/guest/$_s" ] || continue
    cp "$BRIDGE/guest/$_s" "$ROOT/usr/local/share/linren/guest/" 2>/dev/null || true
    chmod 755 "$ROOT/usr/local/share/linren/guest/$_s" 2>/dev/null || true
done
# 1.1.0：x86_64 轻量运行助手（qemu-x86_64 + 相对 LD_LIBRARY_PATH），装到 PATH 与工具链 bin
if [ -f "$BRIDGE/guest/linren-xrun" ]; then
    mkdir -p "$ROOT/usr/local/bin" "$ROOT/root/.linren/toolchain/bin" 2>/dev/null || true
    cp "$BRIDGE/guest/linren-xrun" "$ROOT/usr/local/bin/linren-xrun" 2>/dev/null || true
    cp "$BRIDGE/guest/linren-xrun" "$ROOT/root/.linren/toolchain/bin/linren-xrun" 2>/dev/null || true
    chmod 755 "$ROOT/usr/local/bin/linren-xrun" "$ROOT/root/.linren/toolchain/bin/linren-xrun" 2>/dev/null || true
fi

# post-net-bootstrap.sh：等后台 P3 结束（含总预算到期被杀的情况）后，在第二个
# 后台进程里补跑 bootstrap-agent.sh + start-agent.sh。网络段失败/超时只降级；
# python3 已就绪则仍可补完并写入 state=ready，BootstrapService 轮询后通知 UI。
build_post_net_script() {
    cat > "$POST_SCRIPT" <<'POSTBOOT_EOF'
#!/system/bin/sh
# post-net-bootstrap.sh - P3 后台收尾（独立进程，不占网络任务的时间预算）。
set -u
umask 022
trap '' HUP
export PATH=/system/bin:/system/xbin:$PATH

FILES=${1:?usage: post-net-bootstrap.sh <filesDir> [loader]}
LOADER=${2:-$FILES/husk-bundle/libld.so}
HUSK=$FILES/husk-bundle
ROOT=$FILES/root
BRIDGE=$FILES/linren
OUT=$BRIDGE/first-boot.log
SIGSYS_LOG=$BRIDGE/sigsys.log
STAGES=$BRIDGE/stages.txt
NET_DONE=$BRIDGE/network-bootstrap.done
POST_PIDFILE=$BRIDGE/post-net-bootstrap.pid
PORT=8765

log() { echo "$*" >> "$OUT" 2>/dev/null || true; }
record_stage() {
    printf '%s|%s|%s|%s\n' "$1" "$2" "$3" "$4" >> "$STAGES" 2>/dev/null || true
    log "STAGE-RESULT $1 $2 rc=$3 $4"
}

# 单实例：多次 first-boot 不重复拉起收尾进程
if [ -f "$POST_PIDFILE" ]; then
    _old=$(cat "$POST_PIDFILE" 2>/dev/null || true)
    case "$_old" in
        ''|*[!0-9]*) ;;
        *) [ "$_old" != "$$" ] && kill -0 "$_old" 2>/dev/null && exit 0 ;;
    esac
fi
echo "$$" > "$POST_PIDFILE" 2>/dev/null || true

# 1. 等 P3 落 status（最多 380 秒：覆盖 P3 360 秒总预算 + 余量）
_w=0
while [ ! -f "$NET_DONE" ] && [ "$_w" -lt 1900 ]; do
    sleep 0.2
    _w=$((_w + 1))
done
_net_status=$(head -1 "$NET_DONE" 2>/dev/null || true)
log "P3 post: network finished ($_net_status, waited $((_w * 200))ms)"

# 2. 已就绪则无事可做
if [ "$(cat "$FILES/linren/state" 2>/dev/null || true)" = "ready" ]; then
    log "P3 post: state already ready"
    rm -f "$POST_PIDFILE" 2>/dev/null || true
    exit 0
fi

# 3. 等 P4 把 agent/guest 文件部署进 rootfs（最多 3 秒）；三期起 H5 前端已移除
_i=0
while [ "$_i" -lt 15 ]; do
    if [ -f "$ROOT/usr/local/share/linren/agent/linren-agent.py" ] && \
       [ -f "$ROOT/usr/local/share/linren/guest/bootstrap-agent.sh" ]; then
        break
    fi
    sleep 0.2
    _i=$((_i + 1))
done

LIBS_BASE="$ROOT/lib/aarch64-linux-gnu:$ROOT/usr/lib/aarch64-linux-gnu:$ROOT/lib64:$ROOT/lib:$ROOT/usr/lib"
LIBS=$LIBS_BASE
if [ -s "$ROOT/etc/ld.so.husk-path" ]; then
    LIBS="$LIBS_BASE:$(sed -n 's|^|'"$ROOT"'|p' "$ROOT/etc/ld.so.husk-path" | tr '\n' ':')"
fi

_boot_rc=0
_boot_out=$( cd "$ROOT" && \
    NR_ROOTFS="$ROOT" NR_LD="$LOADER" NR_LIBRARY_PATH="$LIBS" \
    NR_SIGSYS=table NR_SIGSYS_LOG="$SIGSYS_LOG" \
    "$LOADER" --library-path "$LIBS" usr/bin/env -i \
      PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
      HOME=/root TMPDIR=/tmp LANG=C.UTF-8 TERM=xterm-256color \
      GLIBC_TUNABLES=glibc.pthread.rseq=0 \
      RES_OPTIONS="timeout:1 attempts:2" \
      NR_ROOTFS="$ROOT" NR_LD="$LOADER" NR_LIBRARY_PATH="$LIBS" \
      NR_SIGSYS=table NR_SIGSYS_LOG="$SIGSYS_LOG" \
      /bin/sh -c 'sh /usr/local/share/linren/guest/bootstrap-agent.sh' 2>&1 ) || _boot_rc=$?
if [ -n "$_boot_out" ]; then
    printf '%s\n' "$_boot_out" >> "$OUT"
fi
if [ "$_boot_rc" -eq 0 ]; then
    record_stage PASS P4-bootstrap 0 "bootstrap-agent.sh (post-P3)"
    if /system/bin/sh "$BRIDGE/guest/start-agent.sh" "$FILES" "$LOADER" >> "$OUT" 2>&1; then
        echo "$PORT" > "$FILES/linren/port" 2>/dev/null || true
        echo "ready" > "$FILES/linren/state"
        record_stage PASS P5-agent 0 "listener ready (post-P3)"
        log "=== first-boot async OK $(date) ==="
    else
        record_stage FAIL P5-agent 72 "post-P3 agent not ready"
        log "P3 post: start-agent failed (network $_net_status), degrade"
    fi
else
    record_stage FAIL P4-bootstrap "$_boot_rc" "bootstrap-agent.sh (post-P3)"
    log "P3 post: bootstrap-agent failed rc=$_boot_rc (network $_net_status), degrade"
fi
rm -f "$POST_PIDFILE" 2>/dev/null || true
exit 0
POSTBOOT_EOF
    chmod 755 "$POST_SCRIPT" 2>/dev/null || true
}
build_post_net_script

# ---------------------------------------------------------------------------
# P0：python3 已由离线运行时就绪时，整个 P3 联网 apt 段 + post-P3 补跑收尾都不启动
# （不再出现 2×60s apt-get update 超时，也不再生成 /var/lib/apt/lists、/var/cache/apt
# 缓存，也不访问 ports.ubuntu.com）。只有离线运行时缺失/校验失败时才走旧联网路径。
# ---------------------------------------------------------------------------
if [ "$_py_ok" -eq 1 ]; then
    printf 'status=ok\nreason=python3-bundled\n' > "$NET_DONE" 2>/dev/null || true
    rm -f "$NET_PIDFILE" 2>/dev/null || true
    log "STAGE=P3 -- python3 已由离线运行时提供，跳过联网 apt 引导（不访问 ports.ubuntu.com，不生成 apt 缓存）"
    record_stage PASS P3-apt-update 0 "skipped (offline python runtime)"
    record_stage PASS P3-apt-install 0 "skipped (offline python runtime)"
    record_stage PASS P3-background 0 "skipped (offline python runtime)"
    progress 85 "跳过联网安装"
    progress 88 "使用离线 Python 运行时"
else

# 启动后台网络引导：外层 wrapper 负责在总预算到期终止脚本后补写降级状态，
# 避免 timeout 直接杀掉脚本导致 NET_DONE 永远不出现。有 setsid 时放入独立会话。
# 若上一轮 P3 仍在运行（含已落 NET_DONE 但仍在装可选工具），不重复启动，避免 apt 锁冲突。
_net_prev=$(cat "$NET_PIDFILE" 2>/dev/null || true)
_net_skip=0
case "$_net_prev" in
    ''|*[!0-9]*) ;;
    *) if kill -0 "$_net_prev" 2>/dev/null; then _net_skip=1; fi ;;
esac

_launch_net() {
    _rc=0
    if command -v timeout >/dev/null 2>&1; then
        if command -v setsid >/dev/null 2>&1; then
            setsid timeout "$P3_HARD_TIMEOUT" /system/bin/sh "$NET_SCRIPT" "$FILES" "$LOADER" "" "" \
                </dev/null >>"$NET_LOG" 2>&1 || _rc=$?
        else
            timeout "$P3_HARD_TIMEOUT" /system/bin/sh "$NET_SCRIPT" "$FILES" "$LOADER" "" "" \
                </dev/null >>"$NET_LOG" 2>&1 || _rc=$?
        fi
    else
        if command -v setsid >/dev/null 2>&1; then
            setsid /system/bin/sh "$NET_SCRIPT" "$FILES" "$LOADER" --watchdog --group \
                </dev/null >>"$NET_LOG" 2>&1 || _rc=$?
        else
            /system/bin/sh "$NET_SCRIPT" "$FILES" "$LOADER" --watchdog "" \
                </dev/null >>"$NET_LOG" 2>&1 || _rc=$?
        fi
    fi
    if [ ! -f "$NET_DONE" ]; then
        printf 'status=degraded\nreason=timeout_or_exit rc=%s\n' "$_rc" > "$NET_DONE" 2>/dev/null || true
        log "P3 network bootstrap 硬超时/异常退出 (rc=$_rc)，已写降级状态"
    fi
    rm -f "$NET_PIDFILE" 2>/dev/null || true
}

if [ "$_net_skip" -eq 1 ]; then
    log "STAGE=P3 -- 上一轮 network bootstrap 仍在运行 pid=$_net_prev，跳过重复启动（避免 apt 锁冲突）"
    record_stage PASS P3-background 0 "already running pid=$_net_prev cap=${P3_HARD_TIMEOUT}s"
else
    rm -f "$NET_DONE" "$NET_PIDFILE" 2>/dev/null || true
    : > "$NET_LOG" 2>/dev/null || true
    # 关键：wrapper 必须脱离宿主 BootstrapService 的 stdout/stderr 管道，
    # 否则其中的 log 输出会占住管道，直到 P3 完成才让 runScript 返回，UI 仍被阻塞。
    ( _launch_net ) </dev/null >/dev/null 2>&1 &
    _net_pid=$!
    echo "$_net_pid" > "$NET_PIDFILE" 2>/dev/null || true
    log "STAGE=P3 -- network bootstrap 已后台化 pid=$_net_pid hard-cap=${P3_HARD_TIMEOUT}s ui-grace=${P3_UI_GRACE}s timeout=$(command -v timeout >/dev/null 2>&1 && echo yes || echo no-watchdog) log=$NET_LOG"
    record_stage PASS P3-background 0 "detached pid=$_net_pid cap=${P3_HARD_TIMEOUT}s"
fi

# 启动 post-P3 收尾进程（自带 pid 锁；脱离宿主 stdout/stderr 管道，不阻塞 UI）
if command -v setsid >/dev/null 2>&1; then
    setsid /system/bin/sh "$POST_SCRIPT" "$FILES" "$LOADER" </dev/null >/dev/null 2>&1 &
else
    /system/bin/sh "$POST_SCRIPT" "$FILES" "$LOADER" </dev/null >/dev/null 2>&1 &
fi
log "STAGE=P3 -- post-net-bootstrap 已后台启动（等待 P3 结束后补跑 agent）"
# 进度打点 85：网络段已移交后台；88：后台网络引导进行中（后台阶段最多推进到 88）
progress 85 "网络后台化"
progress 88 "网络引导后台进行中"
fi

# ---------------------------------------------------------------------------
# STAGE=P4：放入前端与 agent，注册服务
# ---------------------------------------------------------------------------
set +e
mkdir -p "$ROOT/usr/local/share/linren"
# 三期：H5 前端已从 APK 移除，清掉旧版本 rootfs 中残留的 web/ 副本
rm -rf "$ROOT/usr/local/share/linren/web"
mkdir -p "$ROOT/usr/local/share/linren/agent" "$ROOT/usr/local/share/linren/guest"
cp "$BRIDGE/agent/linren-agent.py" "$ROOT/usr/local/share/linren/agent/" 2>&1 || true
# v1.0.16 新增：可选扩展模块（新能力默认关闭，缺失时旧逻辑完全不变）
cp "$BRIDGE/agent/linren_extensions.py" "$ROOT/usr/local/share/linren/agent/" 2>&1 || true
cp "$BRIDGE/agent/linren_profile.py" "$ROOT/usr/local/share/linren/agent/" 2>&1 || true
# v1.0.31.1: 补齐 runtime/plugins/workspace 三个后端模块，避免 /api/runtime/*、
# /api/plugins/*、/api/workspace/* 落入主 handler 返回 unknown endpoint
cp "$BRIDGE/agent/linren_runtime_ops.py" "$ROOT/usr/local/share/linren/agent/" 2>&1 || true
cp "$BRIDGE/agent/linren_plugin_manager.py" "$ROOT/usr/local/share/linren/agent/" 2>&1 || true
cp "$BRIDGE/agent/linren_workspace.py" "$ROOT/usr/local/share/linren/agent/" 2>&1 || true
# v1.0.33：AI 主脑（/api/ai/chat SSE 工具循环 + 审批 + 检查点）
cp "$BRIDGE/agent/linren_ai_chat.py" "$ROOT/usr/local/share/linren/agent/" 2>&1 || true
# v1.0.35：工程工具包 12h 冷归档模块（linren_extensions 动态加载）
cp "$BRIDGE/agent/linren_toolkits.py" "$ROOT/usr/local/share/linren/agent/" 2>&1 || true
# R15：统一上下文核心包与 linren CLI（core/ 供 agent 与 CLI 导入）
if [ -d "$BRIDGE/agent/core" ]; then
    mkdir -p "$ROOT/usr/local/share/linren/agent/core"
    cp -r "$BRIDGE/agent/core/." "$ROOT/usr/local/share/linren/agent/core/" 2>&1 || true
fi
if [ -f "$BRIDGE/agent/linren" ]; then
    cp "$BRIDGE/agent/linren" "$ROOT/usr/local/share/linren/agent/linren" 2>&1 || true
    cp "$BRIDGE/agent/linren" "$ROOT/usr/local/bin/linren" 2>&1 || true
    chmod 755 "$ROOT/usr/local/bin/linren" 2>/dev/null || true
fi
# v1.0.32：随包默认携带插件（首次启动由插件管理器自动导入为 green + AI 自动；可卸载）
if [ -d "$BRIDGE/agent/bundled-plugins" ]; then
    mkdir -p "$ROOT/usr/local/share/linren/agent/bundled-plugins"
    cp -r "$BRIDGE/agent/bundled-plugins/." "$ROOT/usr/local/share/linren/agent/bundled-plugins/" 2>&1 || true
fi
# v1.0.31: ForgeLoop 已彻底移除，清除旧版 rootfs 中可能残留的模块
rm -f "$ROOT/usr/local/share/linren/agent/linren_forgeloop.py" \
      "$ROOT/usr/local/bin/linren_forgeloop.py" 2>/dev/null || true
cp "$BRIDGE/guest/bootstrap-agent.sh" "$ROOT/usr/local/share/linren/guest/" 2>&1 || true
cp "$BRIDGE/guest/selfcheck.sh" "$ROOT/usr/local/share/linren/guest/" 2>&1 || true
cp "$BRIDGE/guest/first-boot.sh" "$ROOT/usr/local/share/linren/guest/" 2>&1 || true
cp "$BRIDGE/guest/start-agent.sh" "$ROOT/usr/local/share/linren/guest/" 2>&1 || true
if [ -f "$BRIDGE/guest/linren-xrun" ]; then
    mkdir -p "$ROOT/usr/local/bin" "$ROOT/root/.linren/toolchain/bin" 2>&1 || true
    cp "$BRIDGE/guest/linren-xrun" "$ROOT/usr/local/share/linren/guest/linren-xrun" 2>&1 || true
    cp "$BRIDGE/guest/linren-xrun" "$ROOT/usr/local/bin/linren-xrun" 2>&1 || true
    cp "$BRIDGE/guest/linren-xrun" "$ROOT/root/.linren/toolchain/bin/linren-xrun" 2>&1 || true
    chmod 755 "$ROOT/usr/local/share/linren/guest/linren-xrun" "$ROOT/usr/local/bin/linren-xrun" "$ROOT/root/.linren/toolchain/bin/linren-xrun" 2>/dev/null || true
fi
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
_AGENT_MODULES_MISSING=0
for _m in linren-agent.py linren_extensions.py linren_profile.py \
          linren_runtime_ops.py linren_plugin_manager.py linren_workspace.py linren_ai_chat.py linren_toolkits.py \
          bundled-plugins/linren_apk_builder-1.0.34.zip \
          core/cli.py core/context/context_builder.py core/tools/workspace_adapter.py; do
    [ -f "$ROOT/usr/local/share/linren/agent/$_m" ] || _AGENT_MODULES_MISSING=1
done
log "agent modules in share: $(ls "$ROOT/usr/local/share/linren/agent/" 2>/dev/null | tr '\n' ' ')"
if [ -f "$ROOT/usr/local/share/linren/agent/linren-agent.py" ] && \
   [ "$_AGENT_MODULES_MISSING" -eq 0 ]; then
    record_stage PASS P4-files 0 "agent + 7 modules deployed"
else
    record_stage FAIL P4-files 1 "agent modules missing in rootfs"
fi
# 进度打点 92：agent/7 个后端模块已部署进 rootfs（本地节点，非网络进度）
progress 92 "agent文件部署"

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
# 进度打点 96：进入 agent 多路径引导（start-agent.sh 内部有自己的就绪探测）
progress 96 "agent引导启动"
if "${SH:-/system/bin/sh}" "$BRIDGE/guest/start-agent.sh" "$FILES" "$LOADER" >> "$OUT" 2>&1; then
    [ -f "$FILES/linren/port" ] || echo "$PORT" > "$FILES/linren/port"
    log "agent ready: http://127.0.0.1:$(cat "$FILES/linren/port")/"
    log "=== first-boot OK $(date) ==="
    record_stage PASS P5-agent 0 "listener ready"
    # 进度打点 100：agent 引导完成（后台网络若仍在跑不影响主流程收尾）
    progress 100 "agent引导完成"
    finish 0
fi

log "ERROR: agent did not become ready (所有候选路径均已尝试)"
record_stage FAIL P5-agent 72 "see === AGENT TRY SUMMARY === above"
echo_out "--- agent-tries summary ---"
cat "$FILES/linren/agent-tries.txt" 2>/dev/null | while IFS= read -r _l; do echo_out "  A| $_l"; done
echo_out "--- agent.log (last 40 lines) ---"
tail -n 40 "$FILES/linren/agent.log" 2>/dev/null | while IFS= read -r _l; do echo_out "  | $_l"; done
finish 72
