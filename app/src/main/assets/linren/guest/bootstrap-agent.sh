#!/bin/sh
# bootstrap-agent.sh - 在已装好的 Husk guest 内安装 LinRen 命令桥。
#
# 用法（在 Android 宿主侧）：
#   ./husk -c 'sh /usr/local/share/linren/bootstrap-agent.sh'
#
# 前置：把 web/ 与 agent/linren-agent.py 放进 guest 的
#       /usr/local/share/linren/ 目录（可用 ./husk -c 'cp ...' 或安装时一并放入）。
# 本脚本必须在 guest 环境里运行（通过 husk launcher / husk-session.sh），
# 否则装出来的服务不属于 guest 路径层。
set -eu
umask 022

BASE=/usr/local/share/linren
CONF=/etc/husk/services.conf
TOKEN_FILE=/etc/husk/linren-token
PORT=${LINREN_PORT:-8765}

# 1. python3 与完整标准库是否齐备。
#    注意 python3-minimal 不含 json/http.server/urllib 等标准库，必须用 python3 包
#    （它会带上 libpython3.12-stdlib），否则 agent 启动时报 ModuleNotFoundError: json。
if ! command -v python3 >/dev/null 2>&1 || \
   ! python3 -c 'import json, http.server, urllib.request, argparse, pathlib' >/dev/null 2>&1; then
    echo "bootstrap: python3 or stdlib missing, installing python3 ..."
    apt-get update -qq
    DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3
fi
command -v python3 >/dev/null 2>&1 || { echo "bootstrap: python3 unavailable" >&2; exit 69; }
python3 -c 'import json, http.server, urllib.request, argparse, pathlib' >/dev/null 2>&1 || {
    echo "bootstrap: python3 stdlib still incomplete" >&2; exit 69; }

# 2. 安装桥接服务与静态前端。
mkdir -p /usr/local/bin /usr/local/share/linren/web /etc/husk
[ -f "$BASE/agent/linren-agent.py" ] || { echo "bootstrap: missing $BASE/agent/linren-agent.py" >&2; exit 66; }
[ -f "$BASE/web/index.html" ] || { echo "bootstrap: missing $BASE/web/index.html" >&2; exit 66; }
cp "$BASE/agent/linren-agent.py" /usr/local/bin/linren-agent
chmod 755 /usr/local/bin/linren-agent
# 宿主首启已把 web/ 直接放到 /usr/local/share/linren/web；
# 只有当脚本被放在别处时才需要复制，否则 cp 会因源=目标而失败。
if [ "$BASE/web" != "/usr/local/share/linren/web" ]; then
    cp -r "$BASE/web/." /usr/local/share/linren/web/
fi

# 3. 生成 token（文件权限 600），并由启动脚本注入环境变量。
if [ ! -s "$TOKEN_FILE" ]; then
    (tr -d '-' < /proc/sys/kernel/random/uuid 2>/dev/null || echo "linren$$RANDOM") > "$TOKEN_FILE"
fi
chmod 600 "$TOKEN_FILE"

cat > /usr/local/bin/linren-agent-launch <<LAUNCH
#!/bin/sh
# services.conf 不支持引号，复杂命令必须走脚本（husk-init 约定）。
HUSK_LINREN_TOKEN=\$(cat $TOKEN_FILE 2>/dev/null || true)
export HUSK_LINREN_TOKEN
HUSK_LINREN_MAX_COMMANDS=200
export HUSK_LINREN_MAX_COMMANDS
exec /usr/local/bin/linren-agent --web /usr/local/share/linren/web --bind 127.0.0.1 --port $PORT --cwd /root
LAUNCH
chmod 755 /usr/local/bin/linren-agent-launch

# 4. 幂等追加服务行。
[ -f "$CONF" ] || : > "$CONF"
if ! grep -q '^linren ' "$CONF"; then
    printf 'linren always log_max=1048576 /usr/local/bin/linren-agent-launch\n' >> "$CONF"
    echo "bootstrap: added linren service to $CONF"
else
    echo "bootstrap: linren service already present"
fi

echo "== bootstrap done =="
echo "  agent   : /usr/local/bin/linren-agent"
echo "  web     : /usr/local/share/linren/web"
echo "  token   : $TOKEN_FILE (600)"
echo "  service : $CONF"
echo "  启动会话后直接用浏览器访问 http://127.0.0.1:$PORT/ 即可："
echo "  agent 会在同源页面注入 token，URL 里不出现密钥。"
echo "  若使用独立 WebView 壳，也可由宿主调用 HuskBridge.setBase('', '<token>') 注入。"

# ---------------------------------------------------------------------------
# v1.0.16 新增（追加段，不改动上方任何旧逻辑）：
# 可选扩展模块与 agent 同目录，agent 新增挂载点会动态加载它。
# 新能力默认关闭（HUSK_LINREN_CAPABILITIES=off），开启需显式确认风险。
# ---------------------------------------------------------------------------
if [ -f "$BASE/agent/linren_extensions.py" ]; then
    cp "$BASE/agent/linren_extensions.py" /usr/local/bin/linren_extensions.py
    chmod 644 /usr/local/bin/linren_extensions.py
    echo "bootstrap: extension module staged; new capabilities DEFAULT OFF (opt-in only)"
else
    echo "bootstrap: extension module missing (optional); old logic unchanged"
fi
