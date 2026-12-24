#!/system/bin/sh
# start-agent.sh - fail-soft 多路径启动 linren-agent。
# 用法：start-agent.sh <filesDir> [loader]
# 设计：一次性把所有候选启动方式逐一试完，记录每条的真实错误；
#       任一方式就绪即转常驻并返回 0，全部失败则输出汇总报告后返回 72。
set -eu
umask 022
export PATH=/system/bin:/system/xbin:$PATH

FILES=${1:?usage: start-agent.sh <filesDir> [loader]}
PORT=${LINREN_PORT:-8765}
HUSK=$FILES/husk-bundle
ROOT=$FILES/root
LOADER=${2:-$HUSK/libld.so}
SIGSYS_LOG=$FILES/linren/sigsys.log
PIDFILE=$FILES/linren/agent.pid
GPIDFILE=$ROOT/run/linren-agent.pid
LOGFILE=$FILES/linren/agent.log
SUMMARY=$FILES/linren/agent-tries.txt

[ -x "$LOADER" ] || { echo "loader not executable: $LOADER" >&2; exit 69; }
[ -f "$ROOT/etc/husk/linren-token" ] || { echo "token missing" >&2; exit 70; }
TOKEN=$(cat "$ROOT/etc/husk/linren-token")

: > "$LOGFILE"
: > "$SUMMARY"
echo "=== AGENT DIAG $(date) ===" >> "$LOGFILE"

say() { echo "$*" >> "$SUMMARY"; echo "$*"; }
say_log() { echo "$*" >> "$LOGFILE"; }

LIBS="$ROOT/lib/aarch64-linux-gnu:$ROOT/usr/lib/aarch64-linux-gnu:$ROOT/lib64:$ROOT/lib:$ROOT/usr/lib"
if [ -s "$ROOT/etc/ld.so.husk-path" ]; then
    LIBS="$LIBS:$(sed -n 's|^|'"$ROOT"'|p' "$ROOT/etc/ld.so.husk-path" | tr '\n' ':')"
fi

# 统一 Husk §5 + term.rs 契约；cd 放在子 shell 内，保证后台常驻进程 cwd 正确。
diag_env() {
    ( cd "$ROOT" && NR_ROOTFS="$ROOT" NR_LD="$LOADER" NR_LIBRARY_PATH="$LIBS" \
        NR_SIGSYS=table NR_SIGSYS_LOG="$SIGSYS_LOG" \
        GLIBC_TUNABLES=glibc.pthread.rseq=0 \
        "$LOADER" --library-path "$LIBS" usr/bin/env -i \
        PATH=/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin \
        HOME=/root TMPDIR=/tmp LANG=C.UTF-8 \
        GLIBC_TUNABLES=glibc.pthread.rseq=0 \
        NR_ROOTFS="$ROOT" NR_LD="$LOADER" NR_LIBRARY_PATH="$LIBS" \
        NR_SIGSYS=table NR_SIGSYS_LOG="$SIGSYS_LOG" \
        "$@" )
}

# ---------------------------------------------------------------------------
# 0. 幂等：已有进程且监听行正常则直接返回
# ---------------------------------------------------------------------------
fatal_log() {
    grep -qE "Traceback \(most recent call last\)|Fatal Python error|ModuleNotFoundError|ImportError:" "$LOGFILE" 2>/dev/null
}
probe_ready() {
    if fatal_log; then return 1; fi
    grep -q "\[linren-agent\] 127.0.0.1:$PORT " "$LOGFILE" 2>/dev/null || return 1
    if [ -x /system/bin/curl ]; then
        /system/bin/curl -s --max-time 1 "http://127.0.0.1:$PORT/api/status" >/dev/null 2>&1 || return 1
    fi
    return 0
}
read_pid() {
    if [ -f "$GPIDFILE" ]; then cat "$GPIDFILE" 2>/dev/null; else cat "$PIDFILE" 2>/dev/null || true; fi
}
if [ -f "$GPIDFILE" ] || [ -f "$PIDFILE" ]; then
    old=$(read_pid || true)
    case "$old" in
        ''|*[!0-9]*) ;;
        *) if kill -0 "$old" 2>/dev/null && probe_ready; then
               echo "agent already running (pid=$old)"; exit 0
           fi ;;
    esac
    kill "$old" 2>/dev/null || true
    sleep 0.3
    kill -9 "$old" 2>/dev/null || true
    rm -f "$GPIDFILE" "$PIDFILE"
fi

# ---------------------------------------------------------------------------
# 1. 一次跑完所有探针（不因某个失败而中止）
# ---------------------------------------------------------------------------
diag_cmd='
echo "DIAG python3: $(/usr/bin/python3 -V 2>&1) rc=$?"
/usr/bin/python3 -u -c "import sys,http.server,ssl,sqlite3,urllib.request; print(\"DIAG stdlib OK\", sys.version.split()[0], sys.prefix)" 2>&1
echo "DIAG stdlib rc=$?"
echo "DIAG files:"; ls -l /usr/bin/python3 /usr/bin/python3.12 /usr/local/bin/linren-agent /usr/local/share/linren/agent/linren-agent.py /usr/local/share/linren/web/index.html 2>&1
echo "DIAG shebang: $(head -1 /usr/local/bin/linren-agent 2>&1)"
echo "DIAG token bytes: $(wc -c < /etc/husk/linren-token 2>&1)"
/usr/bin/python3 -u -c "import socket; s=socket.socket(); s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1); s.bind((\"127.0.0.1\",'"$PORT"')); print(\"DIAG bind '"$PORT"': OK\"); s.close()" 2>&1
echo "DIAG bind rc=$?"
'
diag_env /bin/sh -c "$diag_cmd" >> "$LOGFILE" 2>&1 || true
say "--- DIAG ---"
( grep '^DIAG' "$LOGFILE" 2>/dev/null || true ) | tail -n 25 | while IFS= read -r _d; do say "  $_d"; done
( grep -E 'Traceback|ModuleNotFoundError|ImportError|Fatal Python error|Error:' "$LOGFILE" 2>/dev/null || true ) | head -n 12 | while IFS= read -r _d; do say "  E| $_d"; done

# ---------------------------------------------------------------------------
# 2. 逐一尝试候选启动方式；每个独立日志，失败不中断
# ---------------------------------------------------------------------------
try_candidate() {
    _name=$1
    _port=$2
    _cmd=$3
    _log="$FILES/linren/agent-try-$_name.log"
    : > "$_log"
    say_log "=== TRY $_name (port=$_port) ==="
    say_log "\$_cmd: $_cmd"

    _full='echo $$ > '"$GPIDFILE"' 2>/dev/null; echo $$ > '"$PIDFILE"' 2>/dev/null; '"$_cmd"
    diag_env HUSK_LINREN_TOKEN="$TOKEN" HUSK_LINREN_MAX_COMMANDS=200 \
        /bin/sh -c "$_full" >> "$_log" 2>&1 </dev/null &
    _t=$!
    _i=0
    _ok=0
    while [ "$_i" -lt 12 ]; do
        if grep -q "\[linren-agent\] 127.0.0.1:$_port " "$_log" 2>/dev/null; then
            if kill -0 "$_t" 2>/dev/null; then _ok=1; break; fi
        fi
        if ! kill -0 "$_t" 2>/dev/null; then break; fi
        sleep 0.25
        _i=$((_i + 1))
    done

    cat "$_log" >> "$LOGFILE"
    if [ "$_ok" -eq 1 ]; then
        say "TRY $_name port=$_port : PASS"
        echo "$_port" > "$FILES/linren/port"
        echo "agent ready via $_name: http://127.0.0.1:$_port/ (pid=$(read_pid || echo '?'))"
        return 0
    fi
    _err=$( (grep -v '^+ ' "$_log" 2>/dev/null || true) | grep -m3 -E "Traceback|Error|error|Exception|No such file|not found|Permission denied|Bad system|SIGSYS|Usage:" | tr '\n' ' ' | cut -c1-260)
    [ -n "$_err" ] || _err=$( (grep -v '^+ ' "$_log" 2>/dev/null || true) | tail -n 3 | tr '\n' ' ' | cut -c1-260)
    [ -n "$_err" ] || _err="(无输出，进程直接退出)"
    say "TRY $_name port=$_port : FAIL | $_err"
    return 1
}

BASE_ARGS="--web /usr/local/share/linren/web --bind 127.0.0.1 --port"
END_ARGS="--cwd /root"

say "=== AGENT TRY SUMMARY ==="
OK=0
if try_candidate "C1-python3-u" "$PORT" "exec /usr/bin/python3 -u /usr/local/bin/linren-agent $BASE_ARGS $PORT $END_ARGS"; then OK=1; fi
if [ "$OK" -eq 0 ]; then
    if try_candidate "C2-python3-S" "$PORT" "exec /usr/bin/python3 -S -u /usr/local/bin/linren-agent $BASE_ARGS $PORT $END_ARGS"; then OK=1; fi
fi
if [ "$OK" -eq 0 ]; then
    if try_candidate "C3-shebang" "$PORT" "exec /usr/local/bin/linren-agent $BASE_ARGS $PORT $END_ARGS"; then OK=1; fi
fi
if [ "$OK" -eq 0 ]; then
    if try_candidate "C4-source-py" "$PORT" "exec /usr/bin/python3 -u /usr/local/share/linren/agent/linren-agent.py $BASE_ARGS $PORT $END_ARGS"; then OK=1; fi
fi
if [ "$OK" -eq 0 ]; then
    if try_candidate "C5-python312" "$PORT" "exec /usr/bin/python3.12 -u /usr/local/bin/linren-agent $BASE_ARGS $PORT $END_ARGS"; then OK=1; fi
fi
if [ "$OK" -eq 0 ]; then
    if try_candidate "C6-port8766" "8766" "exec /usr/bin/python3 -u /usr/local/bin/linren-agent $BASE_ARGS 8766 $END_ARGS"; then OK=1; fi
fi

if [ "$OK" -eq 1 ]; then
    cp "$SUMMARY" "$LOGFILE"
    exit 0
fi

echo "agent: all candidates failed" >&2
cat "$SUMMARY" >&2
echo "--- agent.log (last 80 lines) ---" >&2
tail -n 80 "$LOGFILE" 2>/dev/null >&2 || true
echo "--- sigsys.log (last 30 lines) ---" >&2
tail -n 30 "$SIGSYS_LOG" 2>/dev/null >&2 || true
exit 72
