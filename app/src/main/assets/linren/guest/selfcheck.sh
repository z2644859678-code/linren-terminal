#!/bin/sh
# selfcheck.sh - Husk shell-only + LinRen 桥的真机自检（在 guest 内运行）。
#
#   ./husk -c 'sh /usr/local/share/linren/selfcheck.sh'
#
# 覆盖上一轮风险清单里"最该先验证的 5 件事"：loader/guest 环境、python3、
# loopback TCP、命令执行、agent 接口与 token。全部只读或无害探测。
set -u
umask 022
PASS=0
FAIL=0
PORT=${LINREN_PORT:-8765}

ok()   { PASS=$((PASS+1)); echo "  [PASS] $1"; }
bad()  { FAIL=$((FAIL+1)); echo "  [FAIL] $1"; }
head2(){ echo; echo "== $1 =="; }

head2 "1. guest 环境"
if [ -r /etc/os-release ]; then
    ok "$(head -1 /etc/os-release)"
else
    bad "/etc/os-release 不存在（rootfs 未装好或不在 guest 路径层内）"
fi
[ -n "${NR_ROOTFS:-}" ] && ok "NR_ROOTFS=$NR_ROOTFS" || bad "NR_ROOTFS 未设置：当前不在 Husk loader 环境内"
[ -n "${NR_LD:-}" ] && ok "NR_LD=$NR_LD" || bad "NR_LD 未设置"
[ -f /etc/husk/runtime-identity ] && ok "runtime-identity: $(sed -n 's/^variant=//p' /etc/husk/runtime-identity | head -1)" \
    || echo "  [INFO] 无 runtime-identity（新装树会在安装完成后生成）"

head2 "2. 定制工具链与 libc"
for t in husk-usermgr husk-ldconfig husk-symlinks husk-su; do
    if [ -x "/usr/bin/$t" ] || [ -x "/usr/sbin/$t" ]; then ok "$t 已安装"; else bad "$t 缺失"; fi
done
if [ -L /usr/sbin/useradd ] && [ "$(readlink /usr/sbin/useradd)" = husk-usermgr ]; then
    ok "useradd -> husk-usermgr"
else
    bad "useradd 未指向 husk-usermgr（SELinux link(2) 会导致建号失败）"
fi
STATE=$(dirname "${NR_ROOTFS:-/}")/.husk-install-state
if [ -f "$STATE" ]; then
    want=$(sed -n 's/^libc_sha256=//p' "$STATE" | head -1)
    have=$(sha256sum /usr/lib/aarch64-linux-gnu/libc.so.6 2>/dev/null | cut -d' ' -f1)
    [ -n "$want" ] && [ "$want" = "$have" ] && ok "libc 与安装记录一致" || bad "libc 哈希不符（apt upgrade libc6 覆盖过补丁）"
fi

head2 "3. python3 与 loopback TCP"
if command -v python3 >/dev/null 2>&1; then
    ok "$(python3 --version 2>&1)"
    python3 - <<'PY' && ok "127.0.0.1:$PORT 可绑定（或 agent 已在监听）" || bad "loopback TCP bind 被拒绝"
import os, socket
port = int(os.environ.get("LINREN_PORT", "8765"))
s = socket.socket()
try:
    s.bind(("127.0.0.1", port))
    print("  [INFO] loopback bind ok")
except OSError as e:
    if e.errno in (98, 13):
        print("  [INFO] port busy/denied: %s (agent may already own it)" % e)
    else:
        raise
finally:
    s.close()
PY
else
    bad "python3 缺失（运行 bootstrap-agent.sh 或 apt install python3）"
fi

head2 "4. 命令执行入口"
if command -v bash >/dev/null 2>&1 && [ -x /bin/bash ]; then
    ok "bash -lc 可用：$(/bin/bash -lc 'id -un')"
else
    bad "/bin/bash 不可用"
fi
out=$(/bin/bash -lc 'echo husk-shell-ok' 2>&1)
[ "$out" = "husk-shell-ok" ] && ok "命令输出可回传" || bad "命令执行异常：$out"

head2 "4b. 进程创建与文件描述符（fork/exec 最小诊断）"
out=$(/bin/bash -lc 'true; echo exit=$?' 2>&1)
case "$out" in *exit=0*) ok "内置命令与退出码正常";; *) bad "基础退出码异常：$out";; esac
out=$(/bin/bash -lc "bash -c 'echo child-ok'" 2>&1)
[ "$out" = "child-ok" ] && ok "子 shell fork/exec 正常" || bad "子 shell 失败：$out（排查 fork/seccomp/FD 继承）"
out=$(/bin/bash -lc 'sleep 1 & echo bg=$!; wait' 2>&1)
case "$out" in
    *"Permission denied"*|*"Bad file descriptor"*|*"No child processes"*)
        bad "后台进程创建失败：$out";;
    bg=*) ok "后台进程可创建并 wait：$out";;
    *) bad "后台进程输出异常：$out";;
esac
for f in /usr/bin/dpkg /usr/bin/apt-get /usr/bin/git /usr/bin/python3 /lib/ld-linux-aarch64.so.1; do
    [ -e "$f" ] && ok "$f 存在" || bad "$f 缺失"
done
if command -v dpkg >/dev/null 2>&1; then
    audit=$(dpkg --audit 2>&1 || true)
    if [ -n "$audit" ]; then
        bad "dpkg 存在半配置/待处理项：$(printf '%s' "$audit" | head -3 | tr '\n' ' ')"
        echo "  [提示] fork 正常时可依次执行：dpkg --configure -a / dpkg --triggers-only -a / apt-get -f install；否则直接重建 guest"
    else
        ok "dpkg --audit 无半配置包与待处理触发器"
    fi
fi
python3 -c 'import json,http.server,urllib.request,argparse,pathlib' >/dev/null 2>&1 \
    && ok "python3 标准库齐备" || bad "python3 标准库缺失（需 apt install python3，而非 python3-minimal）"

head2 "5. linren-agent 接口与安全"
if command -v curl >/dev/null 2>&1; then
    st=$(curl -s --max-time 3 "http://127.0.0.1:$PORT/api/status" 2>/dev/null || true)
    case "$st" in *'"ok":true'*|*'"ok": true'*) ok "/api/status 可达";; *) echo "  [INFO] agent 未运行或 curl 不可用（status 为空）";; esac
    case "$st" in *'"devMode":true'*|*'"devMode": true'*) bad "agent 处于无 token 开发模式，必须设 HUSK_LINREN_TOKEN";; esac
    case "$st" in *'"tokenRequired":true'*|*'"tokenRequired": true'*) ok "token 已启用";; esac
else
    echo "  [INFO] 无 curl，跳过 /api/status 探测"
fi
[ -f /etc/husk/linren-token ] && ok "token 文件存在（权限 $(stat -c %a /etc/husk/linren-token 2>/dev/null || echo '?')）" \
    || echo "  [INFO] 未找到 /etc/husk/linren-token"
if [ -f /etc/husk/services.conf ] && grep -q '^linren ' /etc/husk/services.conf; then
    ok "services.conf 已注册 linren 常驻服务"
else
    bad "services.conf 缺少 linren 服务行"
fi

echo
echo "== 汇总：PASS=$PASS FAIL=$FAIL =="
[ "$FAIL" -eq 0 ] || exit 1
