#!/system/bin/sh
# manual-reset.sh — 终端侧「手动重置」唯一实现
#
# 铁律：
#   1. 不自动调用。只由宿主 MainActivity 在用户确认后 exec 本脚本。
#   2. AI / agent / 插件 / 桥接层均不可达本脚本；不注册任何 HTTP API。
#   3. 只清临时区，保留区原样不动。
#
# 参数：$1 = App filesDir 绝对路径
# 退出码：0 成功；非 0 失败（日志已写）
#
# 日志：固定写到 $FILES/linren/reset/reset.log（追加）与 reset.last（覆盖本次摘要）

set -eu
umask 022
export PATH=/system/bin:/system/xbin:$PATH

FILES=${1:?usage: manual-reset.sh <filesDir>}
LINREN="$FILES/linren"
RESET_DIR="$LINREN/reset"
LOG="$RESET_DIR/reset.log"
LAST="$RESET_DIR/reset.last"
STAMP=$(date '+%Y-%m-%d %H:%M:%S %z' 2>/dev/null || date)

mkdir -p "$RESET_DIR"

log() {
  echo "[$STAMP] $*" >> "$LOG"
  echo "[manual-reset] $*"
}

# ---------------------------------------------------------------------------
# 分区定义（与交付说明一致）
#
# 保留区（不动）：
#   $FILES/root/                    原生 rootfs / 系统镜像
#   $FILES/husk-bundle/             Husk 运行时与 rootfs 压缩包
#   $FILES/linren/plugins/          已导入插件本体
#   $FILES/linren/work/             用户工作目录（若存在）
#   $FILES/linren/rootfs.ok         首次装包标记（避免每次启动重装）
#   $FILES/linren/assets.version    资产版本标记
#   $FILES/linren/scripts.version
#   $FILES/linren/app.version
#   $FILES/linren/web.version
#   $FILES/linren/guest/            启动脚本本体
#   $FILES/linren/agent/            agent 脚本本体（若以文件形式存在）
#   $FILES/linren/web/              前端静态资源（资产，非运行态）
#   $RESET_DIR/                     重置日志自身
#
# 临时区（整体删除后重建空目录）：
#   $FILES/linren/tmp/
#   $FILES/linren/cache/
#   $FILES/linren/runtime/
#   $FILES/linren/webview-cache/    （若宿主侧映射）
#   $FILES/cache/                   应用 cache（若传入的是 files 的兄弟，由宿主另清）
#   $ROOT/tmp/                      guest 内 /tmp
#   $ROOT/var/tmp/
#   $ROOT/var/cache/
#   $ROOT/root/.cache/
#   $ROOT/root/.linren/pty/         运行期 PTY 日志（可重建）
#   $ROOT/root/.linren/tmp/
#   agent 运行期锁/状态（非编号表）：$LINREN/agent.pid、$LINREN/state 可重建
#
# 说明：使用记录/编号表若在 profile 会话目录且丢失会断审计，则保留；
#       本实现将会话可重建状态放临时区，将 plugins 与 work 放保留区。
# ---------------------------------------------------------------------------

RETAIN_OK=1
CLEARED=""
FAILED=""

wipe_dir() {
  # 整体删除重建，不扫描、不判断、不依赖名单内容
  _d=$1
  _label=$2
  if [ ! -e "$_d" ]; then
    mkdir -p "$_d" 2>/dev/null || true
    CLEARED="$CLEARED $_label(absent→mkdir)"
    return 0
  fi
  if rm -rf "$_d" 2>/dev/null; then
    mkdir -p "$_d" 2>/dev/null || true
    CLEARED="$CLEARED $_label"
    log "WIPED $_label path=$_d"
  else
    FAILED="$FAILED $_label"
    log "FAIL wipe $_label path=$_d"
    RETAIN_OK=0
  fi
}

# 安全：绝不触碰这些路径（双保险，即使误写也不会删）
assert_not_retain() {
  _p=$1
  case "$_p" in
    *"/root") log "REFUSE wipe retain path: $_p"; return 1 ;;
    *"/husk-bundle") log "REFUSE wipe retain path: $_p"; return 1 ;;
    *"/linren/plugins") log "REFUSE wipe retain path: $_p"; return 1 ;;
    *"/linren/work") log "REFUSE wipe retain path: $_p"; return 1 ;;
    *"/linren/reset") log "REFUSE wipe retain path: $_p"; return 1 ;;
    *"/linren/guest") log "REFUSE wipe retain path: $_p"; return 1 ;;
    *"/linren/web") log "REFUSE wipe retain path: $_p"; return 1 ;;
  esac
  return 0
}

log "=== MANUAL RESET START ==="
log "FILES=$FILES"

# 1) 清空临时区
ROOT="$FILES/root"

for pair in \
  "$LINREN/tmp:linren/tmp" \
  "$LINREN/cache:linren/cache" \
  "$LINREN/runtime:linren/runtime" \
  "$LINREN/webview-cache:linren/webview-cache"
do
  path=${pair%%:*}
  label=${pair##*:}
  if assert_not_retain "$path"; then
    wipe_dir "$path" "$label"
  fi
done

# guest 内临时路径（rootfs 已装时）
if [ -d "$ROOT" ]; then
  for pair in \
    "$ROOT/tmp:guest/tmp" \
    "$ROOT/var/tmp:guest/var/tmp" \
    "$ROOT/var/cache:guest/var/cache" \
    "$ROOT/root/.cache:guest/root/.cache" \
    "$ROOT/root/.linren/pty:guest/root/.linren/pty" \
    "$ROOT/root/.linren/tmp:guest/root/.linren/tmp"
  do
    path=${pair%%:*}
    label=${pair##*:}
    if assert_not_retain "$path"; then
      wipe_dir "$path" "$label"
    fi
  done
fi

# 可重建的运行态标记（非装包标记）
for f in "$LINREN/state" "$LINREN/agent.pid" "$LINREN/agent.port"; do
  if [ -f "$f" ]; then
    rm -f "$f" 2>/dev/null || true
    log "REMOVED runtime marker $(basename "$f")"
    CLEARED="$CLEARED $(basename "$f")"
  fi
done

# 2) 保留区校验（只读检查，不修改）
check_retain() {
  _p=$1
  _n=$2
  if [ -e "$_p" ]; then
    log "RETAIN ok: $_n exists"
  else
    log "RETAIN note: $_n absent (may be first boot)"
  fi
}
check_retain "$FILES/root" "rootfs"
check_retain "$FILES/husk-bundle" "husk-bundle"
check_retain "$LINREN/plugins" "plugins"
check_retain "$LINREN/work" "work"
check_retain "$LINREN/rootfs.ok" "rootfs.ok"
check_retain "$LINREN/guest" "guest scripts"
check_retain "$LINREN/web" "web assets"

# 3) 写本次摘要（宿主读此文件展示「上次重置时间」）
{
  echo "time=$STAMP"
  echo "result=$([ "$RETAIN_OK" -eq 1 ] && echo ok || echo partial)"
  echo "cleared=$CLEARED"
  echo "failed=$FAILED"
  echo "files=$FILES"
} > "$LAST"

log "cleared:$CLEARED"
log "failed:$FAILED"
log "=== MANUAL RESET END result=$([ "$RETAIN_OK" -eq 1 ] && echo ok || echo partial) ==="

# 注意：重启由宿主 MainActivity 执行，本脚本不重启、不调 AI、不调 agent。
if [ "$RETAIN_OK" -eq 1 ]; then
  exit 0
fi
exit 1
