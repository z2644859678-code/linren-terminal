#!/bin/sh
# bootstrap-agent.sh - 在已装好的 Husk guest 内安装 LinRen 命令桥。
#
# 用法（在 Android 宿主侧）：
#   ./husk -c 'sh /usr/local/share/linren/bootstrap-agent.sh'
#
# 前置：把 agent/linren-agent.py 放进 guest 的
#       /usr/local/share/linren/ 目录（可用 ./husk -c 'cp ...' 或安装时一并放入）。
# 三期起 H5 前端已移除：不再校验/复制 web/，静态路径仅保留空目录供 --web 参数使用。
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
#
#    v1.0.31.10: 网络安装统一交给 first-boot.sh 的后台 P3（15 秒硬超时）。
#    这里绝不能再同步执行 apt-get：后台 P3 的 apt-get 正持有
#    /var/lib/apt/lists/lock，P4 再 apt 会直接 rc=100 失败，导致 token 未生成、
#    agent 无法启动。python3 缺失时快速失败返回 69，由后台 P3 完成后异步补跑本脚本。
if ! command -v python3 >/dev/null 2>&1 || \
   ! python3 -c 'import json, http.server, urllib.request, argparse, pathlib' >/dev/null 2>&1; then
    echo "bootstrap: python3 or stdlib missing; skip apt here (handled by background P3)" >&2
    exit 69
fi
command -v python3 >/dev/null 2>&1 || { echo "bootstrap: python3 unavailable" >&2; exit 69; }
python3 -c 'import json, http.server, urllib.request, argparse, pathlib' >/dev/null 2>&1 || {
    echo "bootstrap: python3 stdlib still incomplete" >&2; exit 69; }

# 2. 安装桥接服务（三期起无静态前端，仅保留空 web 目录）。
mkdir -p /usr/local/bin /usr/local/share/linren/web /etc/husk
[ -f "$BASE/agent/linren-agent.py" ] || { echo "bootstrap: missing $BASE/agent/linren-agent.py" >&2; exit 66; }
cp "$BASE/agent/linren-agent.py" /usr/local/bin/linren-agent
chmod 755 /usr/local/bin/linren-agent
# 三期：H5 前端已移除，清掉旧版本残留的 web/ 静态文件
rm -rf /usr/local/share/linren/web
mkdir -p /usr/local/share/linren/web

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
echo "  token   : $TOKEN_FILE (600)"
echo "  service : $CONF"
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

if [ -f "$BASE/agent/linren_profile.py" ]; then
    cp "$BASE/agent/linren_profile.py" /usr/local/bin/linren_profile.py
    chmod 644 /usr/local/bin/linren_profile.py
    echo "bootstrap: profile/registry module staged"
fi

# v1.0.31.1: 扩展模块按 __file__ 同目录动态 import，必须与 linren_extensions.py
# 同在 /usr/local/bin/；漏拷会直接导致 /api/runtime/*、/api/plugins/*、
# /api/workspace/* 返回 unknown endpoint。
for _mod in linren_runtime_ops.py linren_plugin_manager.py linren_workspace.py linren_ai_chat.py linren_toolkits.py; do
    if [ -f "$BASE/agent/$_mod" ]; then
        cp "$BASE/agent/$_mod" "/usr/local/bin/$_mod"
        chmod 644 "/usr/local/bin/$_mod"
        echo "bootstrap: $_mod staged"
    else
        echo "bootstrap: missing optional module $BASE/agent/$_mod" >&2
    fi
done
echo "bootstrap: staged modules in /usr/local/bin: $(ls /usr/local/bin/linren*.py 2>/dev/null | tr '\n' ' ')"

# R15：统一上下文核心包（core/，随 agent 目录部署到 share/linren/agent）与 linren CLI
if [ -d "$BASE/agent/core" ]; then
    chmod -R a+rX "$BASE/agent/core" 2>/dev/null || true
    echo "bootstrap: R15 core package present in $BASE/agent/core"
else
    echo "bootstrap: missing R15 core package $BASE/agent/core" >&2
fi
if [ -f "$BASE/agent/linren" ]; then
    cp "$BASE/agent/linren" /usr/local/bin/linren
    chmod 755 /usr/local/bin/linren
    echo "bootstrap: linren CLI staged in /usr/local/bin/linren"
fi

# 1.1.0：x86_64 轻量运行助手（真机需 apt-get install -y qemu-user 提供 qemu-x86_64）
if [ -f /usr/local/share/linren/guest/linren-xrun ]; then
    mkdir -p /usr/local/bin /root/.linren/toolchain/bin 2>/dev/null || true
    cp /usr/local/share/linren/guest/linren-xrun /usr/local/bin/linren-xrun 2>/dev/null || true
    cp /usr/local/share/linren/guest/linren-xrun /root/.linren/toolchain/bin/linren-xrun 2>/dev/null || true
    chmod 755 /usr/local/bin/linren-xrun /root/.linren/toolchain/bin/linren-xrun 2>/dev/null || true
fi

# v1.0.31: ForgeLoop 强制轮次/授权状态机已整体移除，清理旧版本可能残留的副本
rm -f /usr/local/bin/linren_forgeloop.py 2>/dev/null || true
