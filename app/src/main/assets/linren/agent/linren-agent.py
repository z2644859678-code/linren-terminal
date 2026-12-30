#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
linren-agent.py - LinRen 前端 <-> Husk guest 的命令执行桥（协议 v0.3）。

部署位置：Husk guest rootfs 内 /usr/local/bin/linren-agent。

接口（只监听 127.0.0.1）：
  GET  /                          静态前端（同源，规避 CORS / mixed content）
  GET  /api/status                设备、运行时、协议能力、会话状态
  POST /api/exec                  { commands, token?, timeout?, confirm?, taskId?, sessionId?,
                                    background? }
                                  -> SSE（Accept: text/event-stream 或 ?stream=1）或一次性 JSON
                                  危险命令且未 confirm -> 409 { needsConfirm, commands }
                                  background=true -> 202 { taskId, pid, pgid, logFile }
  POST /api/cancel                { taskId } -> 杀掉该任务整个进程组
  POST /api/probe                 { port } -> 检测 guest 内 127.0.0.1:<port> 是否监听
  GET  /api/tasks                 列出任务（可按 sessionId 过滤）
  GET  /api/tasks/<taskId>        查询任务状态、阶段、PID、退出码
  GET  /api/tasks/<taskId>/log?tail=N   读取任务日志尾部
  GET  /api/tasks/<taskId>/checkpoint     读取任务现场 checkpoint 与心跳
  POST /api/tasks/<taskId>/checkpoint     主动落盘任务现场 checkpoint
  POST /api/tasks/<taskId>/pause          暂停任务（SIGSTOP + 落盘，不杀进程）
  POST /api/tasks/<taskId>/resume         续跑任务（SIGCONT，或按 checkpoint 跳过已完成步骤恢复执行）
  GET  /api/diag/locks            锁占用与 dpkg 状态诊断（只读，不杀进程）
  GET  /api/diag/session          当前会话 cwd / env / 任务
  POST /api/apt/recover           确认无占用后执行 dpkg / apt 恢复序列
  GET/POST /v1/*                  转发 AI 请求到 LINREN_UPSTREAM（同源转发免 CORS）

协议说明：
  * 无 WebSocket；命令提交统一为 POST /api/exec，流式输出为 SSE。
  * 会话绑定通过请求体 sessionId 或 X-Linren-Session 头，缺省 "default"；
    执行器维护每个会话的 cwd / export 环境并在后续命令注入（方案 B + 注入）。
  * token 只从 X-Linren-Token 头或 JSON body 读，不使用 URL 查询串。
"""
import argparse
import hmac
import json
import os
import queue
import re
import shlex
import shutil
import signal
import socket
import subprocess
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

# R15：统一上下文核心包（与 agent 同目录或部署在 /usr/local/share/linren/agent）
_AGENT_DIR = os.path.dirname(os.path.abspath(__file__))
for _core_cand in (
    _AGENT_DIR,
    os.path.normpath(os.path.join(_AGENT_DIR, "..", "share", "linren", "agent")),
):
    if os.path.isdir(os.path.join(_core_cand, "core")) and _core_cand not in sys.path:
        sys.path.insert(0, _core_cand)

IP_RE = re.compile(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])")
URL_RE = re.compile(r"https?://[^\s\"'<>]+", re.I)
LOCAL_URL_RE = re.compile(r"https?://(?:127\.0\.0\.1|localhost|\[::1\]|0\.0\.0\.0)(?::\d+)?", re.I)
LISTEN_EVIDENCE_RE = re.compile(
    r"LISTEN|listening|bound|serving|started|running at|ready on|"
    r"Uvicorn running|Development server|监听|启动成功", re.I)
SOURCE_HOST_RE = re.compile(
    r"(?:ports\.ubuntu\.com|archive\.ubuntu\.com|security\.ubuntu\.com|"
    r"mirrors?\.|ubuntu\.com|debian\.org|github\.com|githubusercontent\.com|"
    r"gitlab\.com|gitee\.com|pypi\.org|pythonhosted\.org|npmjs\.com|nodejs\.org|"
    r"registry\.|cdn\.|fonts\.googleapis\.com|huggingface\.co|"
    r"api\.deepseek\.com|api\.openai\.com|siliconflow\.cn|"
    r"raw\.|download\.|docs\.|wiki\.|\.deb(?:$|[/?#]))", re.I)
SYSTEM_FATAL_RE = re.compile(
    r"fork:\s*(?:Permission denied|Bad file descriptor|No such file or directory|"
    r"No child processes|Cannot allocate memory|Resource temporarily unavailable)|"
    r"No child processes|dpkg:\s*unrecoverable fatal error|"
    r"Sub-process\s+/usr/bin/dpkg returned an error code|"
    r"wait for installed .* post-installation script failed|"
    r"error processing package libc6|error processing package libc-bin|"
    r"E:\s*Sub-process /usr/bin/dpkg", re.I)
# L2 不可逆风险规则（与前端 LinRenAiCore.classifyCommand 对齐）：
# 日常只读 L0 / 可逆写 L1 都不弹确认；只有 L2 才由 /api/exec 返回 409 needsConfirm。
L2_RE = re.compile(
    r"(?:\b(?:rm|rmdir|unlink)\b|\b(?:dd|mkfs(?:\.[A-Za-z0-9]+)?|wipefs|shred|fdisk|sfdisk|parted|blkdiscard|truncate)\b|"
    r"\b(?:chmod|chown|chgrp|setfacl|setcap)\b|"
    r"\bsed\b[^;&|\n]*\s-[A-Za-z]*i|"
    r"\btee\b(?!\s+-a)|"
    r"\b(?:apt|apt-get)\b[^;&|\n]*\s(?:remove|purge|autoremove)\b|"
    r"\bdpkg\b[^;&|\n]*\s(?:-r|--remove|-P|--purge)\b|"
    r"\b(?:shutdown|reboot|halt|poweroff)\b|"
    r"\bgit\b[^;&|\n]*\s(?:reset\s+--hard|clean\s+-[A-Za-z]*f|push\b[^;&|\n]*--force)|"
    r":\(\)\s*\{)",
    re.I,
)
# 兼容旧名：历史测试与调用点仍可能引用 DANGER_RE
DANGER_RE = L2_RE
_QUOTED_RE = re.compile(r"'[^']*'|\"(?:[^\"\\]|\\.)*\"")
_SAFE_REDIR_RE = re.compile(r"\d*>\s*/dev/null\b|\d*>&\d+|\d*>&-")
_L0_CMDS = {
    "ls", "ll", "la", "tree", "cat", "head", "tail", "less", "more", "grep", "egrep", "fgrep",
    "rg", "awk", "gawk", "mawk", "wc", "stat", "file", "pwd", "which", "whereis", "type",
    "whoami", "id", "groups", "date", "uptime", "uname", "arch", "nproc", "lscpu", "free",
    "df", "du", "ps", "pstree", "pgrep", "pidof", "top", "ss", "netstat", "lsblk", "blkid",
    "lsusb", "lspci", "findmnt", "printenv", "env", "readlink", "realpath", "dirname",
    "basename", "md5sum", "sha1sum", "sha256sum", "cksum", "sort", "uniq", "cut", "tr",
    "column", "nl", "od", "hexdump", "xxd", "strings", "base64", "zcat", "zgrep", "man",
    "info", "help", "history", "tty", "sleep", "true", "false", "jq", "echo", "printf",
}


def _strip_quotes(cmd):
    """去掉引号内容，避免 echo "rm -rf" 这类文本被误判为危险命令。"""
    return _QUOTED_RE.sub("''", cmd or "")


def _has_overwrite_redirect(code):
    """单 > 覆盖重定向才算不可逆；>> 追加、2>&1、>/dev/null 不算。"""
    s = _SAFE_REDIR_RE.sub(" ", code)
    s = s.replace(">>", "  ")
    return bool(re.search(r"(^|[^>])>(?!>)", s))


def _segments(code):
    return [seg.strip() for seg in re.split(r"&&|\|\||[;|\n]", code) if seg.strip()]


def _first_cmd(seg):
    s = seg.strip().lstrip("({").strip()
    s = re.sub(r"^(?:\d*>&\d+|\d*>\s*/dev/null|\d*>>?\s*\S+)\s+", "", s)
    for _ in range(6):
        before = s
        s = re.sub(r"^[A-Za-z_][A-Za-z0-9_]*=\S*\s+", "", s)
        s = re.sub(r"^(?:sudo|doas)\s+(?:-[A-Za-z]+\s+)*", "", s)
        s = re.sub(r"^(?:env|time|nohup|nice|ionice|command|builtin|stdbuf)\s+(?:-[A-Za-z0-9]+\s+)*", "", s)
        s = re.sub(r"^timeout\s+(?:-[A-Za-z]+\s+)*\S+\s+", "", s)
        if s == before:
            break
    tok = s.split()[0] if s.split() else ""
    return tok.rsplit("/", 1)[-1].lower()


def is_irreversible(cmd):
    """L2 不可逆命令判定（409 二次确认的唯一入口）。"""
    code = _strip_quotes(cmd)
    return bool(L2_RE.search(code) or _has_overwrite_redirect(code))


def classify_risk_level(cmd):
    """L0 只读 / L1 可逆写 / L2 不可逆（L2 才弹确认）。"""
    code = _strip_quotes(cmd)
    if is_irreversible(cmd):
        return "L2"
    if re.search(r">>", code):
        return "L1"
    segs = _segments(code)
    if not segs:
        return "L0"
    for seg in segs:
        first = _first_cmd(seg)
        if first in _L0_CMDS:
            continue
        # 只读白名单命令的常见只读子命令
        if first == "git" and re.search(r"\bgit\s+(?:status|log|diff|show|branch|remote\s+-v)\b", seg):
            continue
        if first in ("apt", "apt-get") and re.search(r"\b(?:list|show|search|policy|depends)\b", seg):
            continue
        if first == "systemctl" and re.search(r"\b(?:status|is-active|is-enabled|list-units|show)\b", seg):
            continue
        if first in ("python", "python3", "node") and re.search(r"\s(?:--version|-V)(?:\s|$)", seg):
            continue
        if first == "find" and re.search(r"\s-(?:delete|exec|execdir|ok|okdir)\b", seg):
            return "L1"
        return "L1"
    return "L0"
BASH_SYNTAX_RE = re.compile(r"syntax error|unexpected (?:token|end of file)|command not found", re.I)
APT_MUTATING_RE = re.compile(
    r"\b(?:apt|apt-get)\s+(?:-[a-zA-Z0-9]+\s+)*(?:install|upgrade|dist-upgrade|"
    r"full-upgrade|autoremove|remove|purge|check)\b", re.I)
APT_SUBCMD_RE = re.compile(
    r"(\b(?:apt|apt-get)\s+)((?:-[a-zA-Z0-9]+\s+)*)"
    r"(install|upgrade|dist-upgrade|full-upgrade|autoremove|remove|purge|check)\b", re.I)
RECOVERY_APT = [
    "ps aux | grep -E '[a]pt|[d]pkg'",
    "dpkg --audit",
    "DEBIAN_FRONTEND=noninteractive dpkg --configure -a",
    "DEBIAN_FRONTEND=noninteractive dpkg --triggers-only -a",
    "DEBIAN_FRONTEND=noninteractive apt-get -f install -y",
]

MAX_COMMANDS = 200
MAX_CMD_LEN = 1024 * 1024  # 1MB 多行脚本保真上限
MAX_OUTPUT = 2 * 1024 * 1024  # 2MB 输出上限，超长截断标记
DEFAULT_TIMEOUT = 60
BG_DEFAULT_TIMEOUT = 1800
MAX_EXEC_TIMEOUT = 86400         # 前后台统一上限 24h，消除「无限」口径差
# P0-3：心跳落盘间隔默认 30s，运行时可配（POST /api/tasks/checkpoint-policy）
CHECKPOINT_HEARTBEAT_SEC = min(600.0, max(5.0, float(os.environ.get("HUSK_LINREN_CHECKPOINT_HEARTBEAT", "30"))))
CHECKPOINT_POLICY = {"heartbeatSec": CHECKPOINT_HEARTBEAT_SEC, "default": 30.0,
                     "min": 5.0, "max": 600.0, "restartRecover": True}
def checkpoint_heartbeat():
    return float(CHECKPOINT_POLICY.get("heartbeatSec") or 30.0)
TASK_STATES = ("pending", "running", "paused", "resumed", "killed",
               "done", "failed", "cancelled", "timeout")
UPSTREAM = os.environ.get("LINREN_UPSTREAM", "https://api.deepseek.com/v1").rstrip("/")
TOKEN = os.environ.get("HUSK_LINREN_TOKEN", "")
DEV_NO_TOKEN = os.environ.get("HUSK_LINREN_ALLOW_DEV", "") == "1"
ALLOWED_ORIGINS = {
    o.strip() for o in os.environ.get(
        "HUSK_LINREN_ALLOWED_ORIGINS",
        "http://127.0.0.1:8765,http://localhost:8765",
    ).split(",") if o.strip()
}
EXEC_LOCK = threading.Lock()
STATE_LOCK = threading.RLock()
TASKS = {}            # taskId -> pid（兼容旧逻辑）
CANCELLED = set()
TASK_RECORDS = {}     # taskId -> 完整任务记录
TASK_WAKE = {}        # taskId -> threading.Event（pending/paused 唤醒）
PENDING_QUEUE = []    # 并发满时排队挂起的 taskId
SESSIONS = {}         # sessionId -> {"cwd", "env", "tasks": set}
ARGS = None


def config_int(name, default, lo, hi):
    try:
        return max(lo, min(int(os.environ.get(name, default)), hi))
    except ValueError:
        return default


def max_commands():
    return config_int("HUSK_LINREN_MAX_COMMANDS", MAX_COMMANDS, 1, 500)


def max_bg_concurrent():
    return config_int("HUSK_LINREN_MAX_BG_TASKS", 2, 1, 8)


def clamp_timeout(raw, default):
    """前后台统一超时钳制：5s ~ MAX_EXEC_TIMEOUT(24h)，未配置传 None 走后端默认。"""
    if raw is None or raw == "":
        return default
    try:
        return max(5, min(int(raw), MAX_EXEC_TIMEOUT))
    except (TypeError, ValueError):
        return default


def guest_root():
    return ARGS.rootfs if ARGS and ARGS.rootfs else "/"


def read_guest(path):
    root = Path(guest_root())
    target = (root / path.lstrip("/")).resolve()
    try:
        target.relative_to(root.resolve())
    except ValueError:
        return ""
    try:
        return target.read_text(errors="replace")[:8192]
    except OSError:
        return ""


def status_payload():
    osrel = read_guest("/etc/os-release")
    pretty = next((l.split("=", 1)[1].strip().strip('"') for l in osrel.splitlines()
                   if l.startswith("PRETTY_NAME=")), "")
    identity = dict(l.split("=", 1) for l in read_guest("/etc/husk/runtime-identity").splitlines() if "=" in l)
    return {
        "ok": True,
        "backend": "husk-guest",
        "version": identity.get("version", "unknown"),
        "device": {"model": pretty or "Husk Ubuntu guest", "kernel": " ".join(os.uname())},
        "runtime": identity,
        "security": {
            "tokenRequired": bool(TOKEN),
            "devMode": DEV_NO_TOKEN and not TOKEN,
            "originCheck": True,
            "confirmOnDanger": True,
            "stopOnError": True,
            "errorClasses": [
                "success", "no_match", "condition_false", "usage_error",
                "command_failed", "command_not_found", "permission_denied",
                "syntax_error", "runtime_error", "dependency_missing",
                "network_failed", "resource_exhausted", "interrupted",
                "timeout_cancelled", "signal_terminated", "killed_oom",
                "system_fatal", "protocol_error",
            ],
            "maxCommands": max_commands(),
            "maxOutput": MAX_OUTPUT,
        },
        "protocol": {
            "server": "LinRenHuskBridge/0.3",
            "transport": "http+sse",
            "websocket": False,
            "submit": "POST /api/exec",
            "cancel": "POST /api/cancel",
            "tasks": "GET /api/tasks, /api/tasks/<taskId>, /api/tasks/<taskId>/log",
            "locks": "GET /api/diag/locks",
            "aptRecover": "POST /api/apt/recover",
            "sessionHeader": "X-Linren-Session",
            "sessionBody": "sessionId",
            "tokenHeader": "X-Linren-Token",
            "sseEvents": ["task", "cmd", "chunk", "stop", "done"],
            "taskStates": list(TASK_STATES),
            "taskActions": {
                "pause": "POST /api/tasks/<taskId>/pause",
                "resume": "POST /api/tasks/<taskId>/resume",
                "checkpoint": "GET|POST /api/tasks/<taskId>/checkpoint",
            },
        },
        "checkpointPolicy": {
            "heartbeatSec": checkpoint_heartbeat(),
            "default": CHECKPOINT_POLICY["default"],
            "min": CHECKPOINT_POLICY["min"], "max": CHECKPOINT_POLICY["max"],
            "restartRecover": True,
            "actions": ["POST /api/tasks/<taskId>/checkpoint", "POST /api/tasks/<taskId>/pause",
                        "POST /api/tasks/<taskId>/resume", "POST /api/tasks/checkpoint-policy"],
            "fields": ["cwd", "commands", "env", "stdin", "outputOffset", "startedAt"],
        },
        "timeoutPolicy": {
            "default": DEFAULT_TIMEOUT,
            "backgroundDefault": BG_DEFAULT_TIMEOUT,
            "min": 5,
            "max": MAX_EXEC_TIMEOUT,
            "unlimited": MAX_EXEC_TIMEOUT,
            "scope": "foreground+background",
        },
        "session": session_summary("default", create=False),
        "execRoot": str(ARGS.cwd),
    }


def inject_frontend_token(body, supplied_token, rel=""):
    """Only an authenticated host request may receive the runtime token in the page.

    兼容两类前端，且都不要求改动 HTML 源文件：
    - DEPRECATED（P2-3，旧多文件 UI 已从 assets 移除）：含 <script src="js/husk-bridge.js" 标记的兼容分支；
    - 1.0.31 暗黑极简自包含原型（index.html 原封不动、无任何本地脚本标记）：
      token 注入 <head>，并在 </body> 前追加独立对接层 /js/linren-bridge.js，
      由对接层接管文件转移等真实能力。
    """
    supplied = (supplied_token or "").encode("utf-8")
    expected = TOKEN.encode("utf-8")
    if not TOKEN or not hmac.compare_digest(supplied, expected):
        return body
    text = body.decode("utf-8", "replace")
    # 只识别已注入的脚本赋值；页面 JS 中读取该变量名（如 index.html/ops.js 的鉴权头）不算已注入
    if re.search(r"window\.__LINREN_TOKEN__\s*=", text):
        return body
    inject = "<script>window.__LINREN_TOKEN__=" + json.dumps(TOKEN) + "</script>"
    marker = '<script src="js/husk-bridge.js"'
    if marker in text:
        return text.replace(marker, inject + "\n  " + marker, 1).encode("utf-8")

    # 无旧标记的 HTML（新版自包含原型 / settings.html）：通用 token 注入
    head_close = text.lower().find("</head>")
    if head_close != -1:
        text = text[:head_close] + inject + "\n" + text[head_close:]
    else:
        text = inject + text

    norm_rel = str(rel or "").replace("\\", "/").lstrip("/")
    is_index = (not norm_rel) or norm_rel == "index.html" or norm_rel.endswith("/index.html")
    if is_index and "linren-bridge.js" not in text:
        bridge_tag = '<script src="/js/linren-bridge.js"></script>'
        body_close = text.lower().rfind("</body>")
        if body_close != -1:
            text = text[:body_close] + bridge_tag + "\n" + text[body_close:]
        else:
            text += bridge_tag
    return text.encode("utf-8")


# ---------------------------------------------------------------------------
# P0-2：退出码语义分类（区分"命令返回非 0"与"系统执行失败"）
# ---------------------------------------------------------------------------
def signal_of(rc):
    if rc is None:
        return None
    if rc < 0:
        return -rc
    if 128 < rc <= 192:
        return rc - 128
    return None


def classify_error(rc, stderr, timeout=False, cancelled=False):
    """兼容 v0.2 类别名，并补充语义类别；系统级错误标记禁止自动重试。"""
    text = stderr or ""
    if cancelled or timeout or rc == 124:
        return "timeout_cancelled"
    if rc == 0:
        return "success"
    if rc == 130 or rc == -2 or signal_of(rc) == 2:
        return "interrupted"
    if rc == 137 or rc == -9 or signal_of(rc) == 9:
        return "killed_oom"
    if rc == 143 or signal_of(rc) == 15:
        return "interrupted"
    if signal_of(rc) is not None:
        return "signal_terminated"
    if SYSTEM_FATAL_RE.search(text):
        return "system_fatal"
    if rc == 127:
        return "command_not_found"
    if rc == 126:
        return "permission_denied"
    if rc == 2 and BASH_SYNTAX_RE.search(text):
        return "syntax_error"
    if rc == 2:
        return "usage_error"
    if re.search(r"No space left on device|Cannot allocate memory|Out of memory|Disk quota exceeded", text, re.I):
        return "resource_exhausted"
    if re.search(r"Could not resolve host|Connection timed out|Failed to connect|"
                 r"Network is unreachable|Temporary failure in name resolution|"
                 r"SSL certificate problem|curl: \(6\)|curl: \(7\)|curl: \(28\)", text, re.I):
        return "network_failed"
    if re.search(r"ModuleNotFoundError|ImportError:|No module named", text, re.I):
        return "dependency_missing"
    if re.search(r"Permission denied|Read-only file system|Operation not permitted", text, re.I):
        return "permission_denied"
    return "command_failed"


def classify_risk(cmd):
    """保留两类对外取值：L2 不可逆 -> danger，其余（L0/L1）-> normal。"""
    return "danger" if is_irreversible(cmd) else "normal"


def semantic_flags(cmd, rc, stderr, err_class):
    """只看退出码与 stderr，不再按命令前缀推断用途。"""
    clean_err = (stderr or "").strip()
    no_match = rc == 1 and not clean_err
    if no_match:
        err_class = "no_match"
    return {
        "errorClass": err_class,
        "noMatch": no_match,
        "conditionFalse": False,
        "commandNotFound": err_class == "command_not_found",
        "permissionDenied": err_class == "permission_denied",
        "syntaxError": err_class == "syntax_error",
        "runtimeError": err_class not in ("success", "no_match"),
        "signal": signal_of(rc),
    }


def should_continue(cmd, result):
    """单项失败不再中断整批；仅高危命令、系统级致命错误或被信号杀死才停止后续步骤。"""
    if not result or result.get("exitCode") == 0:
        return True
    if result.get("errorClass") == "system_fatal":
        return False
    if result.get("signal") is not None:
        return False
    if result.get("risk") == "danger":
        return False
    return True


def recovery_for(result):
    cls = result["errorClass"]
    if cls == "system_fatal":
        return list(RECOVERY_APT)
    if cls in ("timeout_cancelled", "interrupted"):
        return ["ps aux | grep -E '[a]pt|[d]pkg|linren-agent'", "dpkg --audit"]
    if cls == "command_not_found":
        return ["DEBIAN_FRONTEND=noninteractive apt-get install -y <缺失包名>"]
    if cls == "permission_denied":
        return ["ls -l <目标文件>", "chmod +x <目标文件>"]
    return []


def apt_phase(text):
    """从日志尾部推断 apt 当前阶段；超时不等于失败。"""
    lines = [l for l in (text or "").splitlines() if not l.startswith("[linren-task]")][-60:]
    tail = "\n".join(lines)
    if re.search(r"Do you want to continue|\[Y/n\]|debconf:|dpkg-preconfigure", tail, re.I):
        return "waiting_input"
    if re.search(r"^Err:|E:|error:|failed|Could not|Cannot|cannot", tail, re.I | re.M):
        if re.search(r"Connection timed out|Failed to fetch|Temporary failure|Network is unreachable", tail, re.I):
            return "network_stalled"
        return "error"
    if re.search(r"Setting up |Processing triggers", tail):
        return "configuring"
    if re.search(r"Unpacking |Preparing to unpack", tail):
        return "unpacking"
    if re.search(r"^Get:|^Hit:|Downloading|Fetching|下载", tail, re.I | re.M):
        return "downloading"
    if re.search(r"Reading package lists|Building dependency tree|Solving dependencies", tail, re.I):
        return "resolving"
    return "unknown"


def prepare_command(cmd):
    """apt 安装默认非交互 + -y，避免停在 Do you want to continue? [Y/n]。"""
    if not APT_MUTATING_RE.search(cmd):
        return cmd
    if "DEBIAN_FRONTEND" not in cmd:
        cmd = "export DEBIAN_FRONTEND=noninteractive; " + cmd
    m = APT_SUBCMD_RE.search(cmd)
    if m:
        seg = re.split(r"[|;&\n]", cmd[m.end(3):])[0]
        toks = seg.split()
        if "-y" not in toks and "--yes" not in toks and "-qq" not in toks:
            b = m.end(3)
            cmd = cmd[:b] + " -y" + cmd[b:]
    return cmd


def collect(output):
    """区分已确认监听的本地服务地址与外部软件源/仓库/依赖地址。"""
    def valid(ip):
        return all(0 <= int(p) <= 255 for p in ip.split(".")) and ip != "0.0.0.0"
    ips = list(dict.fromkeys(i for i in IP_RE.findall(output) if valid(i)))
    services, source_urls, external_urls = [], [], []
    for line in (output or "").splitlines():
        for u in URL_RE.findall(line):
            u = u.rstrip(".,;)]}\"'")
            if SOURCE_HOST_RE.search(u):
                source_urls.append(u)
            elif LOCAL_URL_RE.match(u) and LISTEN_EVIDENCE_RE.search(line):
                services.append(u)
            elif not LOCAL_URL_RE.match(u):
                external_urls.append(u)
    return {
        "ips": ips,
        "urls": list(dict.fromkeys(services)),
        "serviceUrls": list(dict.fromkeys(services)),
        "sourceUrls": list(dict.fromkeys(source_urls)),
        "externalUrls": list(dict.fromkeys(external_urls)),
    }


def dangerous(commands):
    return [c for c in commands if is_irreversible(c)]


def finish(results, requested=None, session_id="default"):
    stdout = "\n".join(r.get("stdout", "") for r in results if r.get("stdout"))
    stderr = "\n".join(r.get("stderr", "") for r in results if r.get("stderr"))
    net = collect(stdout + "\n" + stderr)
    first_failed = next((i for i, r in enumerate(results) if r.get("exitCode") != 0), None)
    stop_at = next((i for i, r in enumerate(results) if not should_continue(r["command"], r)), None)
    error_class = classify_error(results[first_failed]["exitCode"], results[first_failed]["stderr"],
                                 results[first_failed].get("timeout"), results[first_failed].get("cancelled")) \
        if first_failed is not None else "success"
    total = requested if requested is not None else len(results)
    return {
        "ok": first_failed is None,
        "exitCode": results[first_failed]["exitCode"] if first_failed is not None else 0,
        "stoppedAt": stop_at,
        "stoppedEarly": bool(stop_at is not None and stop_at + 1 < total),
        "errorClass": error_class if first_failed is not None else "success",
        "blocked": bool(stop_at is not None and (
            results[stop_at].get("risk") == "danger" or
            error_class == "system_fatal" or
            results[stop_at].get("signal") is not None)),
        "blockedBy": None,
        "completedSteps": len([r for r in results if r.get("exitCode") == 0]),
        "sessionId": session_id,
        "session": session_summary(session_id, create=False),
        "durationMs": sum(r.get("durationMs", 0) for r in results),
        "stdout": stdout,
        "stderr": stderr,
        "results": results,
        **net,
    }


# ---------------------------------------------------------------------------
# P1-2：会话状态（方案 B + 执行器注入 cwd / export）
# ---------------------------------------------------------------------------
def session_get(session_id, create=True):
    with STATE_LOCK:
        if session_id not in SESSIONS and create:
            sid = re.sub(r"[^A-Za-z0-9_.-]", "", str(session_id))[:64] or "default"
            work = Path("/root/.linren/sessions") / sid
            try:
                work.mkdir(parents=True, exist_ok=True)
            except OSError:
                work = Path("/tmp/linren-sessions") / sid
                work.mkdir(parents=True, exist_ok=True)
            SESSIONS[session_id] = {
                "cwd": str(work),
                "env": {},
                "tasks": set(),
                "workDir": str(work),
                "locked": False,
            }
        return SESSIONS.get(session_id, {"cwd": str(ARGS.cwd) if ARGS else "/root", "env": {}, "tasks": set(), "workDir": "/root", "locked": False})



def session_summary(session_id, create=False):
    s = session_get(session_id, create=create)
    return {"sessionId": session_id, "cwd": s["cwd"], "env": dict(s["env"]),
            "persistentShell": False, "stateInjection": True}


def session_env_prefix(sess):
    parts = []
    if sess["cwd"]:
        parts.append("cd %s 2>/dev/null || true" % shlex.quote(sess["cwd"]))
    for k, v in sess["env"].items():
        if re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", k):
            parts.append("export %s=%s" % (k, shlex.quote(str(v))))
    return "; ".join(parts)


EXPORT_LINE_RE = re.compile(r'^declare -x ([A-Za-z_][A-Za-z0-9_]*)="(.*)"$')


def parse_exports(text):
    out = {}
    for line in (text or "").splitlines():
        m = EXPORT_LINE_RE.match(line)
        if m:
            out[m.group(1)] = m.group(2).replace('\\"', '"').replace('\\$', '$').replace("\\\\", "\\")
    return out


def session_update_from_state(session_id, before_path, after_path):
    try:
        before = parse_exports(Path(before_path).read_text(errors="replace"))
        after = parse_exports(Path(after_path).read_text(errors="replace"))
        cwd = Path(after_path + ".cwd").read_text(errors="replace").strip()
    except OSError:
        return
    diff = {}
    for k, v in after.items():
        if k in ("PWD", "OLDPWD", "SHLVL", "_"):
            continue
        if before.get(k) != v:
            diff[k] = v
    for k in before:
        if k not in after and k not in ("PWD", "OLDPWD", "SHLVL", "_"):
            diff[k] = None
    with STATE_LOCK:
        s = session_get(session_id, create=True)
        if cwd and os.path.isdir(cwd):
            s["cwd"] = cwd
        for k, v in diff.items():
            if v is None:
                s["env"].pop(k, None)
            else:
                s["env"][k] = v


def wrap_command(cmd, session_id):
    """多行保真：整段写入临时脚本，用 bash 执行；同一 session 保持 cwd/export。"""
    sess = session_get(session_id, create=True)
    tag = uuid.uuid4().hex[:12]
    base = "/tmp/linren-state-%s" % tag
    before, after = base + ".before", base + ".after"
    script = base + ".sh"
    prefix = session_env_prefix(sess)
    cwd0 = sess.get("cwd") or "/root"
    # 用户脚本原样写入，禁止压成单行
    user_script = cmd if cmd.endswith("\n") else (cmd + "\n")
    wrapper = (
        "#!/usr/bin/env bash\n"
        "set +e\n"
        "cd %s 2>/dev/null || cd /root\n"
        "%s\n"
        "export -p > %s 2>/dev/null || true\n"
        "# --- user script ---\n"
        "%s"
        "\n__LR_RC=$?\n"
        "printf '%%s' \"$PWD\" > %s\n"
        "export -p > %s 2>/dev/null || true\n"
        "exit $__LR_RC\n"
    ) % (
        shlex.quote(cwd0),
        prefix.replace("\n", "; "),
        shlex.quote(before),
        user_script,
        shlex.quote(after + ".cwd"),
        shlex.quote(after),
    )
    try:
        with open(script, "w", encoding="utf-8") as f:
            f.write(wrapper)
        os.chmod(script, 0o700)
    except OSError as e:
        # 回退：仍返回可执行串
        body = "cd %s; %s; %s" % (shlex.quote(cwd0), prefix, cmd)
        return body, (before, after)
    # spawn 侧执行 bash script 路径
    body = "bash %s" % shlex.quote(script)
    return body, (before, after, script)



def cleanup_state_files(paths):
    if not paths:
        return
    targets = [paths[0], paths[1], paths[1] + ".cwd"]
    if len(paths) > 2:
        targets.append(paths[2])
    for p in targets:
        try:
            os.unlink(p)
        except OSError:
            pass


# ---------------------------------------------------------------------------
# 进程执行与取消
# ---------------------------------------------------------------------------
def kill_task(pid, graceful=False):
    """按进程组清理，避免 apt/dpkg/子进程残留。"""
    try:
        pgid = os.getpgid(pid)
    except OSError:
        return
    sig = signal.SIGTERM if graceful else signal.SIGKILL
    try:
        os.killpg(pgid, sig)
    except (ProcessLookupError, PermissionError, OSError):
        pass
    if graceful:
        for _ in range(8):
            try:
                os.killpg(pgid, 0)
            except OSError:
                return
            time.sleep(0.1)
        try:
            os.killpg(pgid, signal.SIGKILL)
        except OSError:
            pass


def spawn(cmd, timeout, flags, cwd=None, env=None):
    p = subprocess.Popen(
        ["/bin/bash", "-lc", cmd],
        cwd=str(cwd or ARGS.cwd),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        errors="replace",
        start_new_session=True,
    )
    def on_timeout():
        flags["timeout"] = True
        kill_task(p.pid, graceful=False)
    timer = threading.Timer(timeout, on_timeout)
    timer.daemon = True
    timer.start()
    return p, timer


def read_streams(p, q):
    def pump(fh, name):
        try:
            for line in fh:
                q.put((name, line))
        finally:
            try:
                fh.close()
            except OSError:
                pass
    ts = [threading.Thread(target=pump, args=(f, n), daemon=True)
          for f, n in ((p.stdout, "stdout"), (p.stderr, "stderr"))]
    for t in ts:
        t.start()
    for t in ts:
        t.join()
    q.put(None)


_RUNTIME_ENV_FILES = (
    "/root/.linren/env.perf",
    "/root/.linren/env.conc",
    "/root/.linren/env.ccache",
    "/root/.linren/env.tmpfs",
    "/root/.linren/env.dlcache",
)


def _apply_runtime_env(env=None):
    """把设置页「性能档位 / 并发数 / 缓存加速」写入的 env.* 合并进命令环境，确保开关真实生效。

    特别注意 ccache 的 PATH 写成 `/usr/lib/ccache:$PATH`，这里把 $PATH 展开成当前 PATH。
    """
    out = dict(env) if env is not None else os.environ.copy()
    for fp in _RUNTIME_ENV_FILES:
        try:
            text = Path(fp).read_text(encoding="utf-8")
        except OSError:
            continue
        for raw in text.splitlines():
            line = raw.strip()
            if not line.startswith("export "):
                continue
            body = line[7:].strip()
            if "=" not in body:
                continue
            k, v = body.split("=", 1)
            k = k.strip()
            v = v.strip()
            if len(v) >= 2 and v[0] == v[-1] and v[0] in ("'", '"'):
                v = v[1:-1]
            if not re.match(r"^[A-Za-z_][A-Za-z0-9_]*$", k or ""):
                continue
            if "$PATH" in v:
                v = v.replace("$PATH", out.get("PATH", ""))
            out[k] = v
    return out


def run_one(cmd, timeout, emit=None, task_id=None, session_id="default", cwd=None, env=None):
    env = _apply_runtime_env(env)
    out, err, truncated = [], [], False
    started = time.monotonic()
    if task_id and task_id in CANCELLED:
        # 取消标记是一次性的：消费掉再返回，避免任务「继续」后所有后续命令都直接 cancelled
        CANCELLED.discard(task_id)
        r = {"command": cmd, "exitCode": 124, "stdout": "", "stderr": "cancelled\n",
             "durationMs": 0, "timeout": False, "cancelled": True, "risk": classify_risk(cmd), "riskLevel": classify_risk_level(cmd),
             "phase": "cancelled", "stderrExcerpt": "cancelled"}
        r.update(semantic_flags(cmd, 124, "cancelled", "timeout_cancelled"))
        r["recovery"] = recovery_for(r)
        return r
    state_paths = None
    flags = {"timeout": False}
    try:
        wrapped, state_paths = wrap_command(cmd, session_id)
        p, timer = spawn(wrapped, timeout, flags, cwd=cwd, env=env)
        if task_id:
            TASKS[task_id] = p.pid
            rec = TASK_RECORDS.get(task_id)
            if rec:
                rec["pid"], rec["pgid"] = p.pid, p.pid
        q = queue.Queue()
        reader = threading.Thread(target=read_streams, args=(p, q), daemon=True)
        reader.start()
        while True:
            try:
                item = q.get(timeout=timeout + 5)
            except queue.Empty:
                # 流读取或进程回收出现竞态时给出硬上界，绝不无限占用 HTTP 连接
                flags["timeout"] = True
                kill_task(p.pid, graceful=False)
                break
            if item is None:
                break
            name, line = item
            total = sum(len(x) for x in out) + sum(len(x) for x in err)
            if total + len(line) > MAX_OUTPUT:
                truncated = True
                continue
            (out if name == "stdout" else err).append(line)
            if emit:
                emit(name, line)
        try:
            rc = p.wait(timeout=5)
        except subprocess.TimeoutExpired:
            flags["timeout"] = True
            kill_task(p.pid, graceful=False)
            try:
                rc = p.wait(timeout=2)
            except subprocess.TimeoutExpired:
                rc = 124
        timer.cancel()
        reader.join(timeout=1)
        timed_out = flags["timeout"]
        cancelled = (task_id in CANCELLED) or timed_out
        if rc in (-9, -15, 124):
            err.append("timeout or cancelled after %ss\n" % timeout)
            rc = 124
        duration = int((time.monotonic() - started) * 1000)
        stdout_text, stderr_text = "".join(out), "".join(err)
        # 三通道结构化展示（调用方/指令框统一解析）
        def _blk(label, text):
            text = text if text else "(empty)"
            return "[%s] %s" % (label, text if text.endswith("\n") else text + "\n")
        structured = "[cmd] %s\n" % (cmd if len(cmd) < 500 else cmd[:500] + "…")
        structured += _blk("stdout", stdout_text)
        structured += _blk("stderr", stderr_text)
        if timed_out:
            structured += "[timeout] after %ss\n" % timeout
        structured += "[exit %s] 耗时 %sms\n" % (rc if not timed_out else 124, duration)
        if truncated:
            structured += "[truncated: output exceeded %d bytes]\n" % MAX_OUTPUT

        if truncated:
            stderr_text += "[output truncated at %d bytes]\n" % MAX_OUTPUT
        err_class = classify_error(rc, stderr_text, timeout=timed_out,
                                   cancelled=(cancelled and not timed_out))
        if timed_out:
            err_class = "timeout_cancelled"
        result = {
            "command": cmd, "exitCode": rc,
            "stdout": stdout_text, "stderr": stderr_text, "display": structured, "structured": True,
            "durationMs": duration,
            "timeout": timed_out, "cancelled": cancelled and not timed_out,
            "risk": classify_risk(cmd), "riskLevel": classify_risk_level(cmd),
            "phase": apt_phase(stdout_text + "\n" + stderr_text) if APT_MUTATING_RE.search(cmd) else "n/a",
            "stderrExcerpt": stderr_text.strip()[-600:],
        }
        result.update(semantic_flags(cmd, rc, stderr_text, err_class))
        result["recovery"] = recovery_for(result)
        return result
    except Exception as e:  # noqa: BLE001
        r = {"command": cmd, "exitCode": 1, "stdout": "".join(out), "stderr": str(e),
             "durationMs": int((time.monotonic() - started) * 1000),
             "timeout": False, "cancelled": False, "risk": classify_risk(cmd), "riskLevel": classify_risk_level(cmd),
             "phase": "error", "stderrExcerpt": str(e)[:600]}
        r.update(semantic_flags(cmd, 1, str(e), "runtime_error"))
        r["recovery"] = recovery_for(r)
        return r
    finally:
        if state_paths:
            session_update_from_state(session_id, state_paths[0], state_paths[1])
            cleanup_state_files(state_paths)
        if task_id:
            TASKS.pop(task_id, None)
            CANCELLED.discard(task_id)


# ---------------------------------------------------------------------------
# 任务状态机与 checkpoint 心跳：pending / running / paused / resumed / killed
# ---------------------------------------------------------------------------
def _wake(task_id):
    ev = TASK_WAKE.get(task_id)
    if ev:
        ev.set()


def _wait_signal(task_id, timeout=0.25):
    ev = TASK_WAKE.setdefault(task_id, threading.Event())
    ev.wait(timeout=timeout)
    ev.clear()


def _proc_alive(pid):
    if not pid or pid <= 0:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def _checkpoint_path(task_id, log_file):
    return Path(log_file).parent / "checkpoints" / (task_id + ".json")


def read_task_checkpoint(task_id, log_file=None):
    if not log_file:
        rec = TASK_RECORDS.get(task_id)
        log_file = rec.get("logFile") if rec else None
    if not log_file:
        return None
    try:
        return json.loads(_checkpoint_path(task_id, log_file).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _safe_env(session_id):
    """落盘环境变量：密码/令牌类值一律打码，避免诊断信息泄露。"""
    try:
        sess = session_get(session_id, create=False) or {}
        raw = sess.get("env") or {}
    except Exception:
        raw = {}
    out = {}
    for k, v in dict(raw).items():
        key = str(k)
        out[key] = "***" if re.search(r"(?i)key|token|secret|pass|credential|auth", key) else str(v)
    return out


def write_task_checkpoint(rec, trigger=None):
    """原子落盘任务现场与心跳；心跳沿用同一 checkpointId，避免恢复时误判为新断点。"""
    task_id = rec["taskId"]
    log_file = rec.get("logFile")
    if not log_file:
        return None
    path = _checkpoint_path(task_id, log_file)
    old = read_task_checkpoint(task_id, log_file) or {}
    try:
        log_size = Path(log_file).stat().st_size
    except OSError:
        log_size = old.get("logSize")
    now = round(time.time(), 3)
    cp = {
        "checkpointId": old.get("checkpointId") or ("cp-" + uuid.uuid4().hex[:10]),
        "taskId": task_id,
        "sessionId": rec["sessionId"],
        "command": rec.get("command"),
        "commands": list(rec.get("sourceCommands") or rec.get("commands") or []),
        "completedSteps": int(rec.get("completedSteps") or 0),
        "activeStep": rec.get("activeStep"),
        "status": rec.get("status"),
        "phase": rec.get("phase"),
        "pid": rec.get("pid"), "pgid": rec.get("pgid"),
        # P0-3 完整现场：cwd / 完整命令 / 环境变量 / stdin / 输出 offset / 启动时间
        "cwd": str(ARGS.cwd),
        "env": _safe_env(rec["sessionId"]),
        "stdin": str(rec.get("stdin") or ""),
        "outputOffset": int(log_size or old.get("outputOffset") or 0),
        "startedAt": float(rec.get("startedAt") or (old.get("createdAt") or now)),
        "checkpointVersion": 2,
        "logFile": log_file, "logSize": log_size,
        "heartbeatAt": now, "createdAt": old.get("createdAt") or now,
        "pausedTotal": round(float(rec.get("pausedTotal") or 0.0), 3),
        "pausedSince": rec.get("pausedSince"),
        "pauseReason": rec.get("pauseReason"),
        "resumedFrom": rec.get("resumedFrom"),
        "timeoutLimit": rec.get("timeoutLimit"),
        "processAlive": _proc_alive(rec.get("pid")),
        "source": "linren-agent.TASK_RECORDS + logFile + /proc/<pid>/status",
    }
    if trigger:
        cp["trigger"] = trigger
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(cp, ensure_ascii=False), encoding="utf-8")
        os.replace(str(tmp), str(path))
    except OSError:
        return None
    rec["checkpointId"] = cp["checkpointId"]
    rec["heartbeatAt"] = now
    return cp


def _checkpoint_files():
    out = []
    for d in (Path("/root/.linren/tasks/checkpoints"), Path("/tmp/linren-tasks/checkpoints")):
        try:
            out.extend(sorted(d.glob("*.json")))
        except OSError:
            pass
    return out


def resolve_task_id(token):
    """支持用 checkpointId 恢复：返回真实 taskId。"""
    if TASK_RECORDS.get(token):
        return token
    for f in _checkpoint_files():
        try:
            cp = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if cp.get("checkpointId") == token or f.stem == token:
            return cp.get("taskId") or f.stem
    return None


def restore_records_from_disk():
    """P0-3：进程被杀 / 应用被系统回收后重启，按 checkpoint 重建可续跑记录。"""
    restored = []
    for f in _checkpoint_files():
        try:
            cp = json.loads(f.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        tid = cp.get("taskId") or f.stem
        if tid in TASK_RECORDS:
            continue
        cmds = list(cp.get("commands") or [])
        done = int(cp.get("completedSteps") or 0)
        if cp.get("status") in ("done", "cancelled") or done >= len(cmds):
            continue
        log_file = str(cp.get("logFile") or "")
        if not log_file:
            continue
        rec = {
            "taskId": tid, "sessionId": cp.get("sessionId") or "default",
            "command": cp.get("command") or " && ".join(cmds),
            "commands": cmds, "sourceCommands": list(cmds),
            "background": True, "status": "killed",
            "startedAt": float(cp.get("startedAt") or cp.get("createdAt") or time.time()),
            "logFile": log_file, "phase": "recovered", "pid": None, "pgid": None,
            "exitCode": None, "errorClass": "signal_terminated",
            "cancelled": False, "timeout": False, "stderrExcerpt": "",
            "recovery": [], "timeoutLimit": cp.get("timeoutLimit") or BG_DEFAULT_TIMEOUT,
            "completedSteps": done, "activeStep": done,
            "resumedFrom": cp.get("resumedFrom"), "pausedTotal": 0.0, "pausedSince": None,
            "pausedAt": None, "resumedAt": None, "pauseReason": None,
            "checkpointId": cp.get("checkpointId"), "heartbeatAt": cp.get("heartbeatAt"),
            "killSignal": "app_recycled", "outputOffset": int(cp.get("outputOffset") or 0),
            "stdin": cp.get("stdin") or "", "recovered": True,
        }
        TASK_RECORDS[tid] = rec
        TASK_WAKE[tid] = threading.Event()
        restored.append(tid)
    return restored


def _append_task_log(rec, line):
    try:
        with open(rec["logFile"], "ab", buffering=0) as lf:
            lf.write(line.encode("utf-8"))
    except OSError:
        pass


def _effective_elapsed(rec):
    """扣除挂起时长的有效运行时间，避免暂停期间误触发超时。"""
    now = time.time()
    paused_extra = max(0.0, now - rec["pausedSince"]) if rec.get("pausedSince") else 0.0
    return max(0.0, now - float(rec["startedAt"]) - float(rec.get("pausedTotal") or 0.0) - paused_extra)


def _active_bg_count():
    return sum(1 for r in TASK_RECORDS.values()
               if r.get("background") and r.get("status") in ("running", "resumed", "paused"))


def _dispatch_pending():
    with STATE_LOCK:
        while PENDING_QUEUE and _active_bg_count() < max_bg_concurrent():
            tid = PENDING_QUEUE.pop(0)
            rec = TASK_RECORDS.get(tid)
            if not rec or rec.get("status") != "pending":
                continue
            rec["status"] = "running"
            rec["startedAt"] = time.time()  # 排队时间不计入超时
            _append_task_log(rec, "[linren-task] pending -> running (slot available)\n")
            write_task_checkpoint(rec, {"reason": "pending_dispatch"})
            _wake(tid)


def cancel_task(task_id=None, pid=None, reason="user"):
    if task_id:
        CANCELLED.add(task_id)
    rec = TASK_RECORDS.get(task_id) if task_id else None
    if pid is None and rec:
        pid = rec.get("pid")
    if pid is None and task_id:
        pid = TASKS.get(task_id)
    # SIGSTOP 的进程只能通过 SIGCONT+SIGTERM 或直接 SIGKILL 清理
    if rec and rec.get("status") == "paused" and rec.get("pgid"):
        try:
            os.killpg(rec["pgid"], signal.SIGCONT)
        except OSError:
            pass
    if pid:
        kill_task(pid, graceful=(reason == "user"))
    if rec:
        rec["cancelReason"] = reason
        rec["cancelled"] = (reason == "user")
        if reason == "user":
            rec["status"] = "cancelled"
            rec["finishedAt"] = time.time()
        _wake(task_id)


def _task_err(status, detail):
    return {"ok": False, "status": status, "detail": detail, "error": str(detail)}


def pause_task(task_id, reason="user"):
    """挂起不杀：SIGSTOP 进程组 + 落 checkpoint，停止派发后续步骤。"""
    with STATE_LOCK:
        rec = TASK_RECORDS.get(task_id)
        if not rec:
            return _task_err("not_found", "任务不存在")
        if rec.get("status") not in ("running", "resumed", "pending"):
            return _task_err("invalid_state", "当前状态 %s 不可暂停" % rec.get("status"))
        pgid = rec.get("pgid") or rec.get("pid")
        if rec["status"] != "pending":
            if not pgid or not _proc_alive(pgid):
                return _task_err("unavailable", "进程已不存在，无法挂起")
            try:
                os.killpg(pgid, signal.SIGSTOP)
            except OSError as e:
                return _task_err("unavailable", "SIGSTOP 失败：%s" % e)
        now = time.time()
        rec["pausedAt"] = now
        rec["pausedSince"] = now
        rec["pauseReason"] = reason
        rec["status"] = "paused"
        cp = write_task_checkpoint(rec, {"reason": "pause", "pauseReason": reason})
        _append_task_log(rec, "[linren-task] paused task=%s checkpoint=%s (process kept)\n" %
                         (task_id, cp["checkpointId"] if cp else "none"))
        _wake(task_id)
        return {"ok": True, "status": "paused", "task": task_view(rec), "checkpoint": cp}


def resume_task(task_id):
    """续跑：进程存活则 SIGCONT；已终止则按 checkpoint 跳过已完成步骤恢复执行。"""
    with STATE_LOCK:
        restore_records_from_disk()
        real_id = resolve_task_id(task_id)
        if real_id:
            task_id = real_id
        rec = TASK_RECORDS.get(task_id)
        if not rec:
            return _task_err("not_found", "任务不存在（无 checkpoint 可恢复）")
        if rec.get("status") == "paused":
            pgid = rec.get("pgid") or rec.get("pid")
            if pgid and _proc_alive(pgid):
                try:
                    os.killpg(pgid, signal.SIGCONT)
                except OSError as e:
                    return _task_err("unavailable", "SIGCONT 失败：%s" % e)
            if rec.get("pausedSince"):
                rec["pausedTotal"] = float(rec.get("pausedTotal") or 0.0) + max(0.0, time.time() - rec["pausedSince"])
                rec["pausedSince"] = None
            rec["status"] = "resumed"
            rec["resumedAt"] = time.time()
            cp = write_task_checkpoint(rec, {"reason": "resume", "mode": "continue"})
            _append_task_log(rec, "[linren-task] resumed task=%s (SIGCONT, checkpoint=%s)\n" %
                             (task_id, cp["checkpointId"] if cp else "none"))
            _wake(task_id)
            return {"ok": True, "status": "resumed", "task": task_view(rec),
                    "checkpoint": cp, "replayed": False}
        if rec.get("status") in ("killed", "failed", "cancelled", "timeout"):
            cp = read_task_checkpoint(task_id, rec.get("logFile")) or {}
            done = int(cp.get("completedSteps") or 0)
            remaining = list(cp.get("commands") or [])[done:]
            if not remaining:
                return _task_err("unavailable", "进程已终止且 checkpoint 无剩余步骤，无法恢复执行（未伪造恢复）")
            # 复用原日志文件，从 outputOffset 追加续写，不重复不丢失
            new = start_background_task(
                remaining,
                clamp_timeout(rec.get("timeoutLimit"), BG_DEFAULT_TIMEOUT),
                rec["sessionId"], completed_steps=done, resumed_from=task_id,
                source_commands=cp.get("commands") or rec.get("sourceCommands"),
                log_file=rec.get("logFile"),
                output_offset=int(cp.get("outputOffset") or rec.get("outputOffset") or 0))
            return {"ok": True, "status": "resumed", "replayed": True,
                    "task": task_view(new), "resumedFrom": task_id, "skippedSteps": done,
                    "checkpointId": cp.get("checkpointId"),
                    "outputOffset": cp.get("outputOffset") or 0}
        return _task_err("invalid_state", "当前状态 %s 无需续跑" % rec.get("status"))


def task_view(rec, include_log=False, tail=200):
    if not rec:
        return None
    elapsed = int(((rec.get("finishedAt") or time.time()) - rec["startedAt"]) * 1000)
    view = {
        "taskId": rec["taskId"], "sessionId": rec["sessionId"], "command": rec["command"],
        "background": rec["background"], "status": rec["status"],
        "running": rec["status"] in ("running", "resumed"),
        "pending": rec["status"] == "pending", "paused": rec["status"] == "paused",
        "pausable": rec["status"] in ("running", "resumed", "pending"),
        "resumable": rec["status"] in ("paused", "killed"),
        "pid": rec.get("pid"), "pgid": rec.get("pgid"),
        "logFile": rec["logFile"], "phase": rec.get("phase", "unknown"),
        "startedAt": rec["startedAt"], "elapsedMs": elapsed,
        "timeoutLimit": rec.get("timeoutLimit"),
        "exitCode": rec.get("exitCode"), "errorClass": rec.get("errorClass"),
        "cancelled": rec.get("cancelled", False), "timeout": rec.get("timeout", False),
        "stderrExcerpt": rec.get("stderrExcerpt", ""),
        "recovery": rec.get("recovery", []),
        "commands": list(rec.get("commands") or []),
        "totalSteps": len(rec.get("commands") or []),
        "completedSteps": int(rec.get("completedSteps") or 0),
        "activeStep": rec.get("activeStep"),
        "pausedAt": rec.get("pausedAt"), "resumedAt": rec.get("resumedAt"),
        "pauseReason": rec.get("pauseReason"), "killSignal": rec.get("killSignal"),
        "checkpointId": rec.get("checkpointId"), "heartbeatAt": rec.get("heartbeatAt"),
        "resumedFrom": rec.get("resumedFrom"),
        "outputOffset": int(rec.get("outputOffset") or 0),
        "checkpointAvailable": bool(read_task_checkpoint(rec["taskId"], rec.get("logFile"))),
        "recovered": bool(rec.get("recovered")),
    }
    if include_log:
        try:
            lines = Path(rec["logFile"]).read_text(errors="replace").splitlines()
            view["logTail"] = "\n".join(lines[-max(1, min(tail, 2000)):])
            view["logLines"] = len(lines)
        except OSError:
            view["logTail"], view["logLines"] = "", 0
    return view


def _start_step(rec, idx):
    """启动后台任务的第 idx 条命令（单命令任务与多步骤续跑共用）。"""
    cmd = rec["commands"][idx]
    sess = session_get(rec["sessionId"], create=True)
    prefix = session_env_prefix(sess)
    full = "{ " + prefix + "; }; " + prepare_command(cmd)
    with open(rec["logFile"], "ab", buffering=0) as lf:
        lf.write(("[linren-task] step %d/%d task=%s\n" %
                  (idx + 1, len(rec["commands"]), rec["taskId"])).encode())
        p = subprocess.Popen(
            ["/bin/bash", "-lc", full],
            cwd=str(ARGS.cwd), stdout=lf, stderr=subprocess.STDOUT,
            stdin=subprocess.DEVNULL, start_new_session=True,
        )
    rec["pid"], rec["pgid"] = p.pid, p.pid
    rec["activeStep"] = idx
    TASKS[rec["taskId"]] = p.pid
    return p


def start_background_task(commands, timeout, session_id, completed_steps=0,
                          resumed_from=None, source_commands=None,
                          log_file=None, output_offset=0):
    """启动后台任务并返回任务记录；支持 pending 排队、多步骤 checkpoint 与断点续跑。"""
    if isinstance(commands, str):
        commands = [commands]
    commands = [str(c) for c in (commands or []) if str(c).strip()] or ["true"]
    task_id = uuid.uuid4().hex
    log_dir = Path("/root/.linren/tasks")
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        log_dir = Path("/tmp/linren-tasks")
        log_dir.mkdir(parents=True, exist_ok=True)
    if not log_file:
        log_file = str(log_dir / (task_id + ".log"))
    sess = session_get(session_id, create=True)
    rec = {
        "taskId": task_id, "sessionId": session_id,
        "command": " && ".join(commands), "commands": commands,
        "sourceCommands": list(source_commands or commands),
        "background": True, "status": "pending", "startedAt": time.time(),
        "logFile": log_file, "phase": "starting", "pid": None, "pgid": None,
        "exitCode": None, "errorClass": None, "cancelled": False, "timeout": False,
        "stderrExcerpt": "", "recovery": [], "timeoutLimit": timeout,
        "completedSteps": int(completed_steps), "activeStep": 0,
        "resumedFrom": resumed_from, "pausedTotal": 0.0, "pausedSince": None,
        "pausedAt": None, "resumedAt": None, "pauseReason": None,
        "checkpointId": None, "heartbeatAt": None, "killSignal": None,
        "outputOffset": int(output_offset or 0), "stdin": "", "recovered": False,
    }
    TASK_RECORDS[task_id] = rec
    TASKS[task_id] = -1
    TASK_WAKE[task_id] = threading.Event()
    with STATE_LOCK:
        sess["tasks"].add(task_id)
    _append_task_log(rec, "[linren-task] start task=%s steps=%d resumedFrom=%s\n" %
                     (task_id, len(commands), resumed_from or "-"))
    p = None
    with STATE_LOCK:
        if _active_bg_count() >= max_bg_concurrent():
            PENDING_QUEUE.append(task_id)
            rec["status"] = "pending"
            _append_task_log(rec, "[linren-task] pending task=%s (concurrency limit %d)\n" %
                             (task_id, max_bg_concurrent()))
            write_task_checkpoint(rec, {"reason": "queued_pending"})
        else:
            rec["status"] = "running"
            try:
                p = _start_step(rec, 0)
                write_task_checkpoint(rec, {"reason": "start"})
            except Exception as e:  # noqa: BLE001
                rec["status"] = "failed"
                rec["exitCode"] = 1
                rec["errorClass"] = "runtime_error"
                rec["stderrExcerpt"] = str(e)[:600]
                rec["finishedAt"] = time.time()
                TASKS.pop(task_id, None)
                return rec
    w = threading.Thread(target=_watch_background_task,
                         args=(rec, p, log_file, timeout), daemon=True)
    w.start()
    return rec


def _watch_background_task(rec, p, log_file, timeout):
    task_id = rec["taskId"]
    idx = int(rec.get("activeStep") or 0)
    last_hb = 0.0
    rc = None
    try:
        while True:
            if rec["status"] == "pending":
                _wait_signal(task_id, 0.2)
                if _active_bg_count() < max_bg_concurrent() and PENDING_QUEUE and PENDING_QUEUE[0] == task_id:
                    _dispatch_pending()
                continue
            if rec["status"] == "paused":
                if time.time() - last_hb >= checkpoint_heartbeat():
                    write_task_checkpoint(rec, {"reason": "paused_heartbeat"})
                    last_hb = time.time()
                _wait_signal(task_id, 0.2)
                if rec["status"] not in ("paused", "cancelled") and p is None and idx < len(rec["commands"]):
                    p = _start_step(rec, idx)
                continue
            if task_id in CANCELLED:
                if p:
                    kill_task(p.pid, graceful=False)
                rc = 124
                break
            if p is None:
                if idx >= len(rec["commands"]):
                    rc = 0
                    break
                p = _start_step(rec, idx)
            try:
                rc = p.wait(timeout=0.25)
            except subprocess.TimeoutExpired:
                if time.time() - last_hb >= checkpoint_heartbeat():
                    write_task_checkpoint(rec, {"reason": "heartbeat"})
                    last_hb = time.time()
                if _effective_elapsed(rec) > timeout:
                    rec["timeout"] = True
                    cancel_task(task_id, pid=p.pid, reason="timeout")
                    rc = 124
                    break
                try:
                    tail = Path(log_file).read_text(errors="replace")[-4096:]
                except OSError:
                    tail = ""
                phase = apt_phase(tail)
                rec["phase"] = phase if phase != "unknown" else "running"
                continue
            TASKS.pop(task_id, None)
            rec["pid"], rec["pgid"] = None, None
            step_ok = (rc == 0 and not rec.get("cancelled") and not rec.get("timeout"))
            if step_ok:
                rec["completedSteps"] = int(rec.get("completedSteps") or 0) + 1
            write_task_checkpoint(rec, {"reason": "step_complete" if step_ok else "step_failed",
                                        "step": idx, "exitCode": rc})
            last_hb = time.time()
            if rc != 0 or rec.get("cancelled") or rec.get("timeout"):
                break
            idx += 1
            if idx >= len(rec["commands"]):
                break
            rec["activeStep"] = idx
            if rec.get("pauseRequested"):
                rec["pauseRequested"] = False
                pause_task(task_id, reason=str(rec.get("pauseReason") or "user"))
                continue
            p = None
    except Exception as e:  # noqa: BLE001
        rec["stderrExcerpt"] = str(e)[:600]
        rc = 1
    raw_rc = rc
    if rc in (-9, -15):
        rc = 137 if rc == -9 else 143
    if rc == 124 and raw_rc not in (-9, -15):
        rc = 124
    try:
        tail = Path(log_file).read_text(errors="replace")[-8192:]
    except OSError:
        tail = ""
    end_phase = apt_phase(tail)
    rec["exitCode"] = rc
    rec["errorClass"] = classify_error(rc, tail, timeout=rec["timeout"], cancelled=rec["cancelled"])
    rec["stderrExcerpt"] = "\n".join(l for l in tail.splitlines()
                                     if re.search(r"E:|Err:|error|failed|Permission denied", l, re.I))[-600:]
    rec["recovery"] = recovery_for({"errorClass": rec["errorClass"]})
    killed_externally = raw_rc in (-9, -15, 137, 143) and not rec["cancelled"] and not rec["timeout"]
    if killed_externally:
        rec["status"] = "killed"
        rec["killSignal"] = "SIGKILL" if raw_rc in (-9, 137) else "SIGTERM"
        rec["phase"] = "killed"
    else:
        rec["status"] = "cancelled" if rec["cancelled"] else ("timeout" if rec["timeout"] else
                        ("done" if rc == 0 else "failed"))
        rec["phase"] = end_phase if end_phase != "unknown" else (
            "cancelled" if rec["cancelled"] else ("timeout" if rec["timeout"] else "finished"))
    rec["finishedAt"] = time.time()
    write_task_checkpoint(rec, {"reason": "finished", "status": rec["status"]})
    TASKS.pop(task_id, None)
    CANCELLED.discard(task_id)
    TASK_WAKE.pop(task_id, None)
    _dispatch_pending()


# ---------------------------------------------------------------------------
# P1-1：锁诊断（只读；无进程 + 无 fd 占用 + dpkg 干净 => 未占用）
# ---------------------------------------------------------------------------
LOCK_PATHS = [
    "/var/lib/dpkg/lock-frontend",
    "/var/lib/apt/lists/lock",
    "/var/cache/apt/archives/lock",
]
APT_PROC_RE = re.compile(r"(?:^|/)(?:apt|apt-get|dpkg|unattended-upgrade)(?:\s|$)", re.I)


def proc_cmdline(pid):
    try:
        return Path("/proc/%d/cmdline" % pid).read_bytes().replace(b"\x00", b" ").decode("utf-8", "replace").strip()
    except OSError:
        return ""


def proc_ppid(pid):
    try:
        return int(Path("/proc/%d/stat" % pid).read_text().rsplit(")", 1)[1].split()[1])
    except (OSError, ValueError, IndexError):
        return None


def lock_diagnosis():
    files = []
    for p in LOCK_PATHS:
        try:
            st = os.lstat(p)
            files.append({"path": p, "exists": True, "size": st.st_size,
                          "uid": st.st_uid, "gid": st.st_gid, "mtime": int(st.st_mtime)})
        except OSError:
            files.append({"path": p, "exists": False, "size": 0, "uid": None, "gid": None, "mtime": None})
    procs, holders = [], []
    for entry in os.listdir("/proc"):
        if not entry.isdigit():
            continue
        pid = int(entry)
        cmd = proc_cmdline(pid)
        if APT_PROC_RE.search(cmd):
            ppid = proc_ppid(pid)
            procs.append({"pid": pid, "ppid": ppid, "cmd": cmd})
        fddir = Path("/proc/%d/fd" % pid)
        try:
            for fd in fddir.iterdir():
                try:
                    target = os.readlink(str(fd))
                except OSError:
                    continue
                for lp in LOCK_PATHS:
                    if target == lp or target.startswith(lp + " "):
                        holders.append({"pid": pid, "ppid": proc_ppid(pid), "cmd": cmd,
                                        "fd": fd.name, "lock": lp})
        except OSError:
            continue
    tool_outputs = {}
    for tool in ("lsof", "fuser"):
        try:
            args = [tool] + (["-v"] if tool == "fuser" else []) + LOCK_PATHS
            r = subprocess.run(args, capture_output=True, text=True, timeout=3)
            tool_outputs[tool] = {"rc": r.returncode,
                                  "output": (r.stdout + r.stderr).strip()[-1500:]}
        except FileNotFoundError:
            tool_outputs[tool] = {"rc": 127, "output": "not installed"}
        except Exception as e:  # noqa: BLE001
            tool_outputs[tool] = {"rc": -1, "output": str(e)[:300]}
    try:
        au = subprocess.run(["dpkg", "--audit"], capture_output=True, text=True, timeout=5)
        audit = {"rc": au.returncode, "output": (au.stdout + au.stderr).strip()[-2000:]}
    except Exception as e:  # noqa: BLE001
        audit = {"rc": -1, "output": str(e)[:300]}
    logs = {}
    for name, p in (("apt_term", "/var/log/apt/term.log"), ("dpkg", "/var/log/dpkg.log")):
        try:
            logs[name] = Path(p).read_text(errors="replace").splitlines()[-20:]
        except OSError:
            logs[name] = []
    occupied = bool(holders or procs)
    clean_audit = audit["rc"] == 0 and not audit["output"]
    verdict = "锁被进程占用" if occupied else "锁文件存在但未被占用"
    if not occupied and not clean_audit:
        verdict = "锁文件存在但未被占用；dpkg 存在半配置或异常，需执行修复"
    advice = []
    if occupied:
        for h in (holders or procs):
            advice.append("PID=%s PPID=%s CMD=%s（确认异常且评估影响后才可终止）" %
                          (h["pid"], h.get("ppid"), h.get("cmd", "")[:160]))
    elif not clean_audit:
        advice = list(RECOVERY_APT[1:])
    return {
        "ok": True, "occupied": occupied, "verdict": verdict,
        "lockFiles": files, "aptDpkgProcesses": procs, "fdHolders": holders,
        "tools": tool_outputs, "dpkgAudit": audit, "recentLogs": logs,
        "killAdvice": advice, "locked": occupied,
    }


def apt_recover():
    diag = lock_diagnosis()
    if diag["occupied"]:
        return {"ok": False, "error": "锁仍被进程占用，先确认进程再恢复", "diagnosis": diag}, 409
    steps = []
    cmds = [
        "dpkg --audit",
        "DEBIAN_FRONTEND=noninteractive dpkg --configure -a",
        "DEBIAN_FRONTEND=noninteractive dpkg --triggers-only -a",
        "DEBIAN_FRONTEND=noninteractive apt-get -f install -y",
    ]
    for c in cmds:
        try:
            r = subprocess.run(["/bin/bash", "-lc", c], capture_output=True, text=True,
                               timeout=120, start_new_session=True)
            steps.append({"command": c, "exitCode": r.returncode,
                          "stdout": r.stdout.strip()[-1500:], "stderr": r.stderr.strip()[-1500:]})
            if r.returncode != 0:
                break
        except subprocess.TimeoutExpired:
            steps.append({"command": c, "exitCode": 124, "stdout": "", "stderr": "timeout after 120s"})
            break
    return {"ok": all(s["exitCode"] == 0 for s in steps), "steps": steps,
            "diagnosis": {"verdict": diag["verdict"], "dpkgAudit": diag["dpkgAudit"]}}, 200


# ---------------------------------------------------------------------------
# v1.0.16 新增能力挂载点：仅新增路由分发，不改动任何旧接口 / 旧执行逻辑。
# 扩展模块与 agent 同目录；缺失或异常时旧接口行为完全不变。
# ---------------------------------------------------------------------------
_EXT_MODULE = None


# P0-3：启动时扫描磁盘 checkpoint，重建被系统回收的任务记录（幂等）
try:
    RESTORED_TASKS = restore_records_from_disk()
except Exception:
    RESTORED_TASKS = []


# ---------------------------------------------------------------------------
# v1.0.32：AI 主脑工具执行适配（独立会话状态、工作区 cwd、敏感环境变量过滤）
# ---------------------------------------------------------------------------
_AI_ENV_DROP_RE = re.compile(
    r"(?i)(token|api[_-]?key|secret|pass(?:word|wd)?|credential|authorization|cookie|private[_-]?key)"
)


def _ai_scratch_dir(session_id):
    """当前会话专属临时缓存区（不进入工作区列表，任务结束由后端清空）。"""
    base = Path(os.environ.get("HUSK_LINREN_WORK") or "/root/.linren/work")
    sid = re.sub(r"[^A-Za-z0-9_.-]", "_", str(session_id or "default"))[:64] or "default"
    if sid == "default":
        d = base.parent / "scratch"
    else:
        d = _ai_sessions_base(base) / sid / "scratch"
    try:
        d.mkdir(parents=True, exist_ok=True)
    except OSError:
        pass
    return d


def _ai_safe_env(session_id=None):
    """子进程环境变量过滤：不把令牌/密钥/凭证注入 AI 工具命令。

    同时把 TMPDIR / LINREN_SCRATCH 指到会话专属缓存区：临时脚本、下载缓存、解包中间物
    都落在这里，不在工作区里堆垃圾，指令结束自动清空。
    """
    out = {}
    for k, v in os.environ.items():
        if _AI_ENV_DROP_RE.search(k):
            continue
        out[k] = v
    out.pop("HUSK_LINREN_TOKEN", None)
    # 1.1.0：~/.linren/toolchain/bin 加入 AI 命令 PATH（linren-xrun 等工具即装即用）
    try:
        _lh = os.environ.get("LINREN_HOME") or os.environ.get("HUSK_LINREN_HOME") or "/root/.linren"
        _tb = os.path.join(_lh, "toolchain", "bin")
        _old_path = out.get("PATH") or "/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
        _segs = [x for x in _old_path.split(":") if x]
        if _tb not in _segs:
            out["PATH"] = ":".join([_tb] + _segs)
    except Exception:  # noqa: BLE001
        pass
    if session_id is not None:
        try:
            scratch = str(_ai_scratch_dir(session_id))
            out["TMPDIR"] = scratch
            out["TMP"] = scratch
            out["TEMP"] = scratch
            out["LINREN_SCRATCH"] = scratch
        except Exception:  # noqa: BLE001
            pass
    return out


def _ai_sessions_base(base):
    env = os.environ.get("HUSK_LINREN_SESSIONS")
    if env:
        return Path(env)
    return base.parent / "sessions"


def _ai_workspace_cwd(session_id):
    """AI 工具命令的工作目录固定为当前会话专属工作区（每个窗口独立文件夹，互不可读）。"""
    base = Path(os.environ.get("HUSK_LINREN_WORK") or "/root/.linren/work")
    sid = re.sub(r"[^A-Za-z0-9_.-]", "_", str(session_id or "default"))[:64] or "default"
    if sid == "default":
        root = base
    else:
        root = _ai_sessions_base(base) / sid / "work"
        legacy = base / "sessions" / sid / "work"
        if not root.exists() and legacy.is_dir():
            try:
                root.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(legacy), str(root))
            except Exception:  # noqa: BLE001
                pass
    try:
        root.mkdir(parents=True, exist_ok=True)
    except OSError:
        try:
            base.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        root = base
    return root


_AI_LINREN_PATH_RE = re.compile(
    r"(?:^|[\s'\"=:(,;<>|&/])(?:(?:/root|~|\$HOME|\$\{HOME\})/)?"
    r"(?P<path>\.linren(?:/[^\s'\"`;|&<>()]*)?)")
_AI_SESSIONS_WORD_RE = re.compile(r"(?:^|[\s'\"=(/\.])sessions(?:/(?P<sid>[A-Za-z0-9_.-]+))?(?=$|[\s'\")/;&|<>])")
_AI_ALLOWED_LINREN_SUB = ("toolkits", "toolchain", "agent", "archive", "plugins", "plugins_staging")


def _ai_sid_aliases(session_id):
    """本会话 id 的等价写法（AI 执行会话状态用 ai_ 前缀，工作区目录用原 id）。"""
    cur = re.sub(r"[^A-Za-z0-9_.-]", "_", str(session_id or "default"))[:64] or "default"
    out = {cur}
    if cur.startswith("ai_"):
        out.add(cur[3:] or "default")
    else:
        out.add("ai_" + cur)
    return cur, out


def _ai_cmd_workspace_violation(cmd, session_id):
    """检查 AI 命令是否试图访问其他会话/默认工作区（跨窗口隔离）；返回中文原因或 None。"""
    cur, ok_sids = _ai_sid_aliases(session_id)
    text = str(cmd or "")
    for m in _AI_SESSIONS_WORD_RE.finditer(text):
        sid = (m.group("sid") or "").strip()
        if not sid or sid not in ok_sids:
            return "禁止访问其他会话的工作区目录（sessions/）"
    for m in _AI_LINREN_PATH_RE.finditer(text):
        frag = m.group("path") or ""
        rel = frag.split(".linren", 1)[-1].lstrip("/")
        segs = [s for s in rel.split("/") if s not in ("", ".")]
        if not segs:
            # 直接引用 ~/.linren 目录本身（可列出所有会话目录）
            return "禁止访问其他会话的工作区目录（仅可操作当前会话工作区）"
        if "sessions" in segs:
            i = segs.index("sessions")
            other = segs[i + 1] if i + 1 < len(segs) else ""
            if other not in ok_sids:
                return "禁止访问其他会话的工作区目录（sessions/）"
            continue
        head = segs[0]
        if head in ("work", "inbox", "preview"):
            # 全局根（default 会话）；非 default 会话的文件在自己的 sessions/<sid>/ 下
            if cur != "default":
                return "禁止访问其他会话的工作区目录（仅可操作当前会话工作区）"
            continue
        if head in _AI_ALLOWED_LINREN_SUB:
            continue
        return "禁止访问工作区之外的 LinRen 内部目录"
    return None


def _ai_exec(cmd, timeout, task_id, session_id):
    rid = "ai_" + str(task_id)
    # 残留保险：没有任何在跑的进程却仍带取消标记（旧版本取消后未清理），说明是历史残留，直接清掉
    if rid in CANCELLED and rid not in TASKS:
        CANCELLED.discard(rid)
    sid = "ai_" + (re.sub(r"[^A-Za-z0-9_.-]", "_", str(session_id or "default"))[:56] or "default")
    bad = _ai_cmd_workspace_violation(cmd, session_id)
    if bad:
        return {"ok": False, "exitCode": 126, "errorClass": "policy_blocked", "blocked": True,
                "timeout": False, "cancelled": False, "durationMs": 0, "sessionId": sid,
                "stdout": "", "stderr": bad}
    cwd = _ai_workspace_cwd(session_id)
    # 关键：run_one -> wrap_command 会用会话状态里的 cwd 覆盖传入的 cwd（首次还会新建
    # ~/.linren/sessions/ai_<sid> 空目录并 cd 进去），导致 exec 全部在空目录里跑、看不到
    # 工作区文件（「工作区不可访问」的根因）。这里把执行会话的 cwd 直接钉到工作区；
    # 每条命令开始时都重置，用户脚本里的 cd 不跨命令持久化。
    try:
        with STATE_LOCK:
            sess = SESSIONS.get(sid)
            if not isinstance(sess, dict):
                sess = {"cwd": str(cwd), "env": {}, "tasks": set(),
                        "workDir": str(cwd), "locked": False}
                SESSIONS[sid] = sess
            else:
                sess["cwd"] = str(cwd)
                sess["workDir"] = str(cwd)
    except Exception:  # noqa: BLE001
        pass
    try:
        _ai_scratch_dir(session_id)
    except Exception:  # noqa: BLE001
        pass
    return run_one(cmd, timeout, task_id=rid, session_id=sid, cwd=str(cwd),
                   env=_ai_safe_env(session_id))


def _ai_cancel(task_id):
    rid = "ai_" + str(task_id)
    pid = TASKS.get(rid)
    if not pid:
        # 没有在执行的命令：不写取消标记。否则标记会残留到「继续」后的下一条命令，
        # 导致 exec 一进来就返回 cancelled（表现为 exec 连续被取消）。
        return
    CANCELLED.add(rid)
    try:
        kill_task(pid, graceful=False)
    except Exception:  # noqa: BLE001
        pass


def _persist_ai_exec_outputs(body, data):
    """R15-06：AI 工具调用（source=ai）的输出 >4KB 或失败时落盘，附摘要+指针。

    不改 results 原有 stdout/stderr/exitCode（现有界面与 CLI 输出保持不变），
    仅追加 results[i]["output"] = {summary, output_path, output_id, total_bytes, truncated}。
    """
    try:
        if not isinstance(body, dict) or not isinstance(data, dict):
            return data
        if str(body.get("source") or "") != "ai":
            return data
        results = data.get("results")
        if not isinstance(results, list) or not results:
            return data
        from core.config import Config
        from core.context import guardrails
        from core.tasks.task_store import TaskStore
        from core.tasks.workspace import TaskWorkspace, build_summary
        from core.tools.exec_adapter import format_exec_output

        config = Config.load()
        store = TaskStore(config)
        workspace = TaskWorkspace(config, store)
        raw_tid = (body.get("contextTaskId") or body.get("context_task_id")
                   or body.get("sessionId") or "default")
        tid = re.sub(r"[^A-Za-z0-9_-]", "_", str(raw_tid))[:64] or "default"
        if not re.fullmatch(r"[A-Za-z0-9_-]{1,64}", tid):
            tid = "default"
        good, _task, err = store.get(tid)
        if not good:
            if not err or err.get("code") != "NOT_FOUND":
                return data
            store.create("AI 工具输出", task_id=tid,
                         meta={"kind": "main", "session_id": str(body.get("sessionId") or tid)})
        inline_limit = guardrails.tool_output_limit(config)
        for r in results:
            if not isinstance(r, dict):
                continue
            stdout = "" if r.get("stdout") is None else str(r.get("stdout"))
            stderr = "" if r.get("stderr") is None else str(r.get("stderr"))
            try:
                exit_code = int(r.get("exitCode", 0))
            except (TypeError, ValueError):
                exit_code = 1
            output_bytes = len(stdout.encode("utf-8")) + len(stderr.encode("utf-8"))
            size_exceeded = output_bytes > inline_limit
            if not size_exceeded and exit_code == 0:
                continue
            try:
                guardrails.check_tool_output(
                    config, output_bytes, task_id=tid,
                    trace_id=str(body.get("contextTraceId") or ""),
                    reason="size_exceeded" if size_exceeded else "nonzero_exit")
            except Exception:  # noqa: BLE001
                pass
            combined = format_exec_output(str(r.get("command") or ""), stdout, stderr, exit_code)
            summary_ok = True
            try:
                summary = build_summary(combined, exit_code=exit_code)
            except Exception:  # noqa: BLE001
                summary = ""
                summary_ok = False
            metadata = {"exit_code": exit_code, "truncated": False,
                        "command": str(r.get("command") or "")[:500]}
            if summary_ok:
                metadata["summary"] = summary
            saved, ref, serr = workspace.save_output(
                tid, content=combined, source="exec", metadata=metadata)
            if not saved:
                sys.stderr.write("[linren-agent] R15 save_output failed: %s\n"
                                 % ((serr or {}).get("message")))
                continue
            r["output"] = {
                "persisted": True,
                "summary": ref.get("summary", ""),
                "summary_available": bool(ref.get("summary_available", summary_ok)),
                "output_path": ref.get("path"),
                "output_id": ref.get("output_id"),
                "total_bytes": int(ref.get("total_bytes") or len(combined.encode("utf-8"))),
                "truncated": False,
                "exit_code": exit_code,
            }
        data["contextTaskId"] = tid
        return data
    except Exception as e:  # noqa: BLE001
        sys.stderr.write("[linren-agent] R15 persist exec output error: %s\n" % e)
        return data


def _ext_dispatch(handler, method, path, qs, body=None):
    global _EXT_MODULE
    try:
        if _EXT_MODULE is None:
            import importlib.util
            ext_path = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                                   "linren_extensions.py")
            if not os.path.isfile(ext_path):
                return False
            spec = importlib.util.spec_from_file_location("linren_extensions", ext_path)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            _EXT_MODULE = mod
        return _EXT_MODULE.dispatch(handler, method, path, qs, body)
    except Exception as e:  # noqa: BLE001
        handler._json({"ok": False, "error": "extension dispatch failed: %s" % e,
                       "errorClass": "protocol_error"}, 500)
        return True


class Handler(BaseHTTPRequestHandler):
    server_version = "LinRenHuskBridge/0.3"

    def log_message(self, fmt, *a):
        sys.stderr.write("[linren-agent] %s\n" % (fmt % a))

    def _cors(self):
        origin = self.headers.get("Origin", "")
        if origin in ALLOWED_ORIGINS:
            self.send_header("Access-Control-Allow-Origin", origin)
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Linren-Token, X-Linren-Session, X-Linren-Upstream")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
            self.send_header("Vary", "Origin")

    def _json(self, obj, code=200):
        body = json.dumps(obj, ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def _sse_keepalive_start(self):
        """SSE 心跳：命令/工具长时间无输出时定期发注释帧，防止客户端读超时断开。"""
        try:
            self._sse_lock = threading.Lock()
            self._sse_alive = True

            def beat():
                while getattr(self, "_sse_alive", False):
                    time.sleep(10)
                    if not getattr(self, "_sse_alive", False):
                        break
                    lock = getattr(self, "_sse_lock", None)
                    try:
                        if lock is not None:
                            lock.acquire()
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                    except Exception:  # noqa: BLE001
                        try:
                            self._sse_alive = False
                        except Exception:  # noqa: BLE001
                            pass
                        break
                    finally:
                        if lock is not None:
                            try:
                                lock.release()
                            except Exception:  # noqa: BLE001
                                pass

            threading.Thread(target=beat, daemon=True, name="linren-sse-ping").start()
        except Exception:  # noqa: BLE001
            pass

    def _sse(self, event, data):
        raw = ("event: %s\ndata: %s\n\n" %
               (event, json.dumps(data, ensure_ascii=False))).encode()
        lock = getattr(self, "_sse_lock", None)
        if lock is not None:
            lock.acquire()
        try:
            self.wfile.write(raw)
            self.wfile.flush()
            if event == "done":
                try:
                    self._sse_alive = False
                except Exception:  # noqa: BLE001
                    pass
        finally:
            if lock is not None:
                try:
                    lock.release()
                except Exception:  # noqa: BLE001
                    pass

    def _origin_ok(self):
        origin = self.headers.get("Origin", "")
        if not origin:
            return True
        if origin not in ALLOWED_ORIGINS:
            ref = self.headers.get("Referer", "")
            host = urllib.parse.urlparse(ref).netloc
            if not host or origin != "%s://%s" % (urllib.parse.urlparse(origin).scheme, host):
                return False
        return True

    def _authorized(self, body=None):
        if TOKEN:
            given = self.headers.get("X-Linren-Token", "")
            if not given and isinstance(body, dict):
                given = body.get("token", "")
            return given == TOKEN
        return DEV_NO_TOKEN

    def _session(self, body=None):
        sid = self.headers.get("X-Linren-Session", "")
        if not sid and isinstance(body, dict):
            sid = str(body.get("sessionId") or "")
        sid = re.sub(r"[^A-Za-z0-9_.-]", "", sid)[:64] or "default"
        session_get(sid, create=True)
        return sid

    def _body(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(min(length, 1024 * 1024)) if length else b"{}"
        try:
            return json.loads(raw or b"{}")
        except ValueError:
            return {}

    def do_OPTIONS(self):
        self.send_response(204)
        self._cors()
        self.end_headers()

    def _static(self, path):
        rel = path.split("?", 1)[0].lstrip("/") or "index.html"
        base = Path(ARGS.web).resolve()
        target = (base / rel).resolve()
        if not target.is_file() or not str(target).startswith(str(base)):
            self.send_error(404)
            return
        types = {".html": "text/html", ".js": "application/javascript",
                 ".css": "text/css", ".png": "image/png", ".svg": "image/svg+xml"}
        body = target.read_bytes()
        if target.suffix == ".html":
            body = inject_frontend_token(body, self.headers.get("X-Linren-Token", ""), rel)
        self.send_response(200)
        self.send_header("Content-Type", types.get(target.suffix, "application/octet-stream") + "; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        if not self._origin_ok():
            self._json({"ok": False, "error": "origin not allowed"}, 403)
            return
        path = self.path.split("?", 1)[0]
        qs = urllib.parse.parse_qs(self.path.split("?", 1)[1] if "?" in self.path else "")
        # 预览页内置第三方脚本（Tailwind Play CDN 本地副本）：离线可用，不依赖外网 CDN
        if path == "/api/linren-vendor/tailwindcss.js":
            try:
                import linren_workspace as _ws_vendor
                vp = _ws_vendor.tailwind_vendor_path()
                if vp is not None and vp.is_file():
                    body = vp.read_bytes()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/javascript; charset=utf-8")
                    self.send_header("Content-Length", str(len(body)))
                    self.send_header("Cache-Control", "public, max-age=86400")
                    self._cors()
                    self.end_headers()
                    if getattr(self, "command", "GET") != "HEAD":
                        self.wfile.write(body)
                else:
                    self._json({"ok": False, "error": "vendor missing"}, 404)
            except Exception as e:  # noqa: BLE001
                self._json({"ok": False, "error": str(e)}, 500)
            return
        # 预览静态目录：/api/preview/<预览目录>/<相对路径>，供原生预览 WebView 直接加载
        # 页面及相对资源（css/js/图片）。只读、限制在 preview 根目录下，不走工作区鉴权
        # （WebView 的资源请求不便附带自定义头）。
        if path.startswith("/api/preview/"):
            try:
                # 每次请求独立加载工作区模块：不复用进程全局绑定，避免并发请求串会话；
                # 预览目录名自带分区标识，按单一分区精确解析（allow_any_partition），不遍历其他会话。
                import importlib.util as _ilu
                _wp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "linren_workspace.py")
                _spec = _ilu.spec_from_file_location("linren_workspace_preview", _wp)
                _ws_preview = _ilu.module_from_spec(_spec)
                _spec.loader.exec_module(_ws_preview)
                rest = path[len("/api/preview/"):]
                seg_dir, _, sub = rest.partition("/")
                _ws_preview.serve_preview_file(
                    self, urllib.parse.unquote(seg_dir),
                    urllib.parse.unquote(sub or "index.html"),
                    inject_base=False, allow_any_partition=True)
            except Exception as e:  # noqa: BLE001
                self._json({"ok": False, "error": "preview failed: %s" % e}, 500)
            return
        if _ext_dispatch(self, "GET", path, qs):   # v1.0.16 新增能力（默认关闭）
            return
        m_ai_task = re.fullmatch(r"/api/ai/task/([A-Za-z0-9_.-]{1,64})", path)
        if m_ai_task:
            if not self._authorized():
                self._json({"ok": False, "error": "unauthorized"}, 401)
                return
            try:
                import linren_ai_chat
                linren_ai_chat.handle_task_status(self, m_ai_task.group(1))
            except Exception as e:  # noqa: BLE001
                self._json({"ok": False, "error": str(e)}, 500)
            return
        if path.startswith("/api/status"):
            self._json(status_payload())
            return
        if path.startswith("/api/tasks"):
            if not self._authorized():
                self._json({"ok": False, "error": "unauthorized"}, 401)
                return
            parts = [p for p in path.split("/") if p]
            raw_sid = (self.headers.get("X-Linren-Session") or
                       (qs.get("sessionId") or ["default"])[0])
            sid = re.sub(r"[^A-Za-z0-9_.-]", "", str(raw_sid))[:64] or "default"
            if len(parts) == 2:
                items = [task_view(r) for r in TASK_RECORDS.values()
                         if sid == "default" or r["sessionId"] == sid]
                self._json({"ok": True, "tasks": list(reversed(items))})
                return
            tid = parts[2] if len(parts) > 2 else ""
            rec = TASK_RECORDS.get(tid)
            if not rec:
                self._json({"ok": False, "error": "task not found"}, 404)
                return
            if len(parts) == 3:
                self._json({"ok": True, "task": task_view(rec)})
                return
            if len(parts) == 4 and parts[3] == "log":
                tail = int((qs.get("tail") or ["200"])[0])
                self._json({"ok": True, "task": task_view(rec, include_log=True, tail=tail)})
                return
            if len(parts) == 4 and parts[3] == "checkpoint":
                cp = read_task_checkpoint(tid, rec.get("logFile"))
                self._json({"ok": True, "taskId": tid, "checkpoint": cp,
                            "status": rec["status"], "task": task_view(rec)})
                return
        if path == "/api/diag/locks":
            if not self._authorized():
                self._json({"ok": False, "error": "unauthorized"}, 401)
                return
            self._json(lock_diagnosis())
            return
        if path == "/api/diag/session":
            if not self._authorized():
                self._json({"ok": False, "error": "unauthorized"}, 401)
                return
            sid = (qs.get("sessionId") or ["default"])[0]
            self._json({"ok": True, "session": session_summary(sid, create=True)})
            return
        if self.path.startswith("/v1/models"):
            self._proxy("/models", "GET", None)
            return
        self._static(self.path)

    def do_POST(self):
        if not self._origin_ok():
            self._json({"ok": False, "error": "origin not allowed"}, 403)
            return
        body = self._body()
        path = self.path.split("?", 1)[0]
        if _ext_dispatch(self, "POST", path, {}, body):   # v1.0.16 新增能力（默认关闭）
            return
        if path == "/api/ai/chat":
            self._ai_chat(body)
            return
        if path == "/api/ai/approve":
            self._ai_approve(body)
            return
        if path == "/api/ai/answer":
            self._ai_answer(body)
            return
        m_ai_stream = re.fullmatch(r"/api/ai/task/([A-Za-z0-9_.-]{1,64})/stream", path)
        if m_ai_stream:
            self._ai_task_stream(m_ai_stream.group(1), body)
            return
        m_ai_cancel = re.fullmatch(r"/api/ai/task/([A-Za-z0-9_.-]{1,64})/cancel", path)
        if m_ai_cancel:
            self._ai_task_cancel(m_ai_cancel.group(1), body)
            return
        m_ai_resume = re.fullmatch(r"/api/ai/task/([A-Za-z0-9_.-]{1,64})/resume", path)
        if m_ai_resume:
            self._ai_task_resume(m_ai_resume.group(1), body)
            return
        m_ai_tune = re.fullmatch(r"/api/ai/task/([A-Za-z0-9_.-]{1,64})/tune", path)
        if m_ai_tune:
            self._ai_task_tune(m_ai_tune.group(1), body)
            return
        if path == "/api/exec":
            self._exec(body)
            return
        if path == "/api/cancel":
            self._cancel(body)
            return
        if path == "/api/tasks/checkpoint-policy":
            if not self._authorized(body):
                self._json({"ok": False, "error": "unauthorized"}, 401)
                return
            raw = body.get("heartbeatSec")
            if raw is None:
                self._json({"ok": True, "policy": dict(CHECKPOINT_POLICY),
                            "heartbeatSec": checkpoint_heartbeat()})
                return
            try:
                sec = min(CHECKPOINT_POLICY["max"], max(CHECKPOINT_POLICY["min"], float(raw)))
            except (TypeError, ValueError):
                self._json({"ok": False, "error": "heartbeatSec 需为数字",
                            "errorClass": "protocol_error"}, 400)
                return
            CHECKPOINT_POLICY["heartbeatSec"] = sec
            self._json({"ok": True, "policy": dict(CHECKPOINT_POLICY), "heartbeatSec": sec})
            return
        m = re.fullmatch(r"/api/tasks/([A-Za-z0-9_.-]+)/(pause|resume|checkpoint)", path)
        if m:
            if not self._authorized(body):
                self._json({"ok": False, "error": "unauthorized"}, 401)
                return
            tid, action = m.group(1), m.group(2)
            restore_records_from_disk()
            real = resolve_task_id(tid)
            if real:
                tid = real
            if action == "pause":
                res = pause_task(tid, reason=str(body.get("reason") or "user"))
            elif action == "resume":
                res = resume_task(tid)
            else:
                rec = TASK_RECORDS.get(tid)
                want_id = str(body.get("checkpointId") or "")
                existing = read_task_checkpoint(tid, rec.get("logFile")) if rec else None
                # P0-3：同一任务重复 checkpoint 幂等，沿用同一 checkpointId，不新建恢复点
                if want_id and existing and existing.get("checkpointId") == want_id:
                    cp, idem = existing, True
                else:
                    cp = write_task_checkpoint(rec, {"reason": str(body.get("reason") or "api")}) if rec else None
                    idem = False
                res = {"ok": bool(cp), "status": "ok" if cp else "not_found",
                       "checkpoint": cp, "idempotent": idem,
                       "heartbeatSec": checkpoint_heartbeat(),
                       "task": task_view(rec) if rec else None}
            self._json(res, 200 if res.get("ok") else (404 if res.get("status") == "not_found" else 400))
            return
        if path == "/api/probe":
            self._probe(body)
            return
        if path == "/api/apt/recover":
            if not self._authorized(body):
                self._json({"ok": False, "error": "unauthorized"}, 401)
                return
            obj, code = apt_recover()
            self._json(obj, code)
            return
        if self.path.startswith("/v1/chat/completions"):
            self._chat_completion(body)
            return
        self._json({"ok": False, "error": "unknown endpoint"}, 404)

    def _exec(self, body):
        if not self._authorized(body):
            self._json({"ok": False, "error": "unauthorized: set HUSK_LINREN_TOKEN or enable dev mode"}, 401)
            return
        session_id = self._session(body)
        commands = body.get("commands") or []
        if isinstance(commands, str):
            commands = [commands]
        limit = max_commands()
        if not isinstance(commands, list) or len(commands) > limit:
            self._json({"ok": False, "error": "field 'commands' length %d exceeds backend limit %d" %
                        (len(commands) if isinstance(commands, list) else -1, limit),
                        "field": "commands", "actual": len(commands) if isinstance(commands, list) else -1,
                        "limit": limit, "errorClass": "protocol_error"}, 400)
            return
        commands = [str(c) for c in commands]
        if any(len(c) > MAX_CMD_LEN for c in commands):
            self._json({"ok": False, "error": "field 'commands[]' exceeds max length %d" % MAX_CMD_LEN,
                        "field": "commands[]", "limit": MAX_CMD_LEN, "errorClass": "protocol_error"}, 400)
            return
        risky = dangerous(commands)
        if risky and not body.get("confirm"):
            self._json({"ok": False, "needsConfirm": True, "commands": risky,
                        "allCommands": commands, "riskLevel": "L2",
                        "error": "不可逆命令需要二次确认"}, 409)
            return
        stream = "stream=1" in self.path or "text/event-stream" in self.headers.get("Accept", "")
        if body.get("background"):
            if not commands or len(commands) > limit:
                self._json({"ok": False, "error": "background mode accepts 1..%d commands" % limit,
                            "field": "commands", "errorClass": "protocol_error"}, 400)
                return
            timeout = clamp_timeout(body.get("timeout"), BG_DEFAULT_TIMEOUT)
            with EXEC_LOCK:
                rec = start_background_task(commands, timeout, session_id)
            self._json({"ok": rec["status"] not in ("failed", "cancelled"),
                        "accepted": True,
                        "taskId": rec["taskId"], "pid": rec["pid"], "pgid": rec["pgid"],
                        "logFile": rec["logFile"], "status": rec["status"],
                        "pending": rec["status"] == "pending",
                        "timeoutLimit": timeout, "totalSteps": len(rec["commands"]),
                        "phase": rec["phase"], "sessionId": session_id}, 202)
            return
        timeout = clamp_timeout(body.get("timeout"), DEFAULT_TIMEOUT)  # 前后台统一上限 24h
        task_id = str(body.get("taskId") or uuid.uuid4())
        prompt_prefix = str(body.get("prefix") or "$").strip()[:32] or "$"  # 命令框可编辑前缀，随执行元数据回显

        def emit(name, data):
            try:
                self._sse("chunk", {"stream": name, "data": data})
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

        def execute_all(on_start=None, on_stop=None):
            results = []
            stop_emitted = False
            for idx, cmd in enumerate(commands):
                if task_id in CANCELLED:
                    break
                if on_start:
                    on_start(idx, cmd)
                r = run_one(cmd, timeout, emit=emit if stream else None,
                            task_id=task_id, session_id=session_id)
                r["index"] = idx
                results.append(r)
                if not should_continue(cmd, r):
                    if on_stop and not stop_emitted:
                        on_stop(idx, r, None, r.get("errorClass") == "system_fatal")
                        stop_emitted = True
                    break
            return finish(results, len(commands), session_id)

        if not stream:
            with EXEC_LOCK:
                data = execute_all()
            data = _persist_ai_exec_outputs(body, data)
            self._json(data)
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        self._sse_keepalive_start()
        try:
            self._sse("task", {"taskId": task_id, "sessionId": session_id, "prefix": prompt_prefix})
            with EXEC_LOCK:
                data = execute_all(
                    on_start=lambda i, c: self._sse("cmd", {"index": i, "command": c, "prefix": prompt_prefix}),
                    on_stop=lambda i, r, blk, is_blk: self._sse("stop", {
                        "index": i, "exitCode": r["exitCode"], "errorClass": r["errorClass"],
                        "blocked": r["errorClass"] == "system_fatal" or bool(blk),
                        "risk": r["risk"], "noMatch": r["noMatch"],
                        "conditionFalse": r["conditionFalse"],
                        "recovery": r["recovery"], "blockedBy": blk,
                    }),
                )
            data = _persist_ai_exec_outputs(body, data)
            self._sse("done", data)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pid = TASKS.pop(task_id, None)
            if pid and pid > 0:
                kill_task(pid)

    # ---- v1.0.32 AI 主脑对话（SSE 工具循环 + 审批 + 检查点）----
    def _ai_chat(self, body):
        if not self._authorized(body):
            self._json({"ok": False, "error": "unauthorized"}, 401)
            return
        base = self._proxy_base()
        if base is None:
            return
        try:
            import linren_ai_chat
        except Exception as e:  # noqa: BLE001
            self._json({"ok": False, "error": {"code": "DEPENDENCY_FAILED",
                                               "message": "AI 对话模块不可用: %s" % e}}, 500)
            return
        try:
            linren_ai_chat.handle_chat(
                self, body, base=base, exec_fn=_ai_exec,
                classify_fn=classify_risk_level, is_irreversible_fn=is_irreversible,
                cancel_fn=_ai_cancel,
                tool_context={"status_fn": status_payload, "recover_fn": apt_recover})
        except Exception as e:  # noqa: BLE001
            sys.stderr.write("[linren-agent] /api/ai/chat failed: %s\n" % e)
            try:
                self._json({"ok": False, "error": str(e)}, 500)
            except Exception:  # noqa: BLE001
                pass

    def _ai_approve(self, body):
        if not self._authorized(body):
            self._json({"ok": False, "error": "unauthorized"}, 401)
            return
        base = self._proxy_base()
        if base is None:
            return
        try:
            import linren_ai_chat
        except Exception as e:  # noqa: BLE001
            self._json({"ok": False, "error": {"code": "DEPENDENCY_FAILED",
                                               "message": "AI 对话模块不可用: %s" % e}}, 500)
            return
        try:
            linren_ai_chat.handle_approve(
                self, body, base=base, exec_fn=_ai_exec,
                classify_fn=classify_risk_level, cancel_fn=_ai_cancel,
                tool_context={"status_fn": status_payload, "recover_fn": apt_recover})
        except Exception as e:  # noqa: BLE001
            sys.stderr.write("[linren-agent] /api/ai/approve failed: %s\n" % e)
            try:
                self._json({"ok": False, "error": str(e)}, 500)
            except Exception:  # noqa: BLE001
                pass


    def _ai_answer(self, body):
        if not self._authorized(body):
            self._json({"ok": False, "error": "unauthorized"}, 401)
            return
        base = self._proxy_base()
        if base is None:
            return
        try:
            import linren_ai_chat
            linren_ai_chat.handle_answer(
                self, body, base=base, exec_fn=_ai_exec,
                classify_fn=classify_risk_level, cancel_fn=_ai_cancel,
                tool_context=None,
            )
        except Exception as e:
            sys.stderr.write("[linren-agent] /api/ai/answer failed: %s\n" % e)
            try:
                self._json({"ok": False, "error": {"code": "INTERNAL", "message": str(e)[:300]}}, 500)
            except Exception:
                pass

    def _ai_task_stream(self, task_id, body):
        """POST /api/ai/task/<id>/stream：切后台/断线后挂回任务事件流，从 since 续读。"""
        if not self._authorized(body):
            self._json({"ok": False, "error": "unauthorized"}, 401)
            return
        try:
            import linren_ai_chat
            linren_ai_chat.handle_task_stream(self, task_id, body)
        except Exception as e:  # noqa: BLE001
            sys.stderr.write("[linren-agent] /api/ai/task/stream failed: %s\n" % e)
            try:
                self._json({"ok": False, "error": str(e)}, 500)
            except Exception:  # noqa: BLE001
                pass

    def _ai_task_cancel(self, task_id, body):
        if not self._authorized(body):
            self._json({"ok": False, "error": "unauthorized"}, 401)
            return
        try:
            import linren_ai_chat
            payload = dict(body) if isinstance(body, dict) else {}
            payload["taskId"] = task_id
            linren_ai_chat.handle_task_cancel(self, payload, cancel_fn=_ai_cancel)
        except Exception as e:  # noqa: BLE001
            self._json({"ok": False, "error": str(e)}, 500)

    def _ai_task_resume(self, task_id, body):
        """POST /api/ai/task/<id>/resume：从暂停/失败断点继续任务（SSE）。"""
        if not self._authorized(body):
            self._json({"ok": False, "error": "unauthorized"}, 401)
            return
        base = self._proxy_base()
        if base is None:
            return
        payload = dict(body) if isinstance(body, dict) else {}
        payload["taskId"] = task_id
        try:
            import linren_ai_chat
            linren_ai_chat.handle_task_resume(
                self, task_id, payload, base=base, exec_fn=_ai_exec,
                classify_fn=classify_risk_level, cancel_fn=_ai_cancel,
                tool_context=None,
            )
        except Exception as e:  # noqa: BLE001
            sys.stderr.write("[linren-agent] /api/ai/task/resume failed: %s\n" % e)
            try:
                self._json({"ok": False, "error": {"code": "INTERNAL", "message": str(e)[:300]}}, 500)
            except Exception:  # noqa: BLE001
                pass

    def _ai_task_tune(self, task_id, body):
        """POST /api/ai/task/<id>/tune：热调整运行中任务的上限/预算/策略。"""
        if not self._authorized(body):
            self._json({"ok": False, "error": "unauthorized"}, 401)
            return
        try:
            import linren_ai_chat
            payload = dict(body) if isinstance(body, dict) else {}
            payload["taskId"] = task_id
            linren_ai_chat.handle_task_tune(self, payload)
        except Exception as e:  # noqa: BLE001
            self._json({"ok": False, "error": {"code": "INTERNAL", "message": str(e)[:300]}}, 500)

    def _probe(self, body):
        if not self._authorized(body):
            self._json({"ok": False, "error": "unauthorized"}, 401)
            return
        try:
            port = int(body.get("port", 0))
        except (TypeError, ValueError):
            port = 0
        if not 1 <= port <= 65535:
            self._json({"ok": False, "error": "invalid port"}, 400)
            return
        s = socket.socket()
        s.settimeout(0.6)
        try:
            s.connect(("127.0.0.1", port))
            self._json({"ok": True, "port": port, "listening": True,
                        "url": "http://127.0.0.1:%d/" % port})
        except OSError as e:
            self._json({"ok": True, "port": port, "listening": False, "error": str(e)})
        finally:
            s.close()

    def _cancel(self, body):
        if not self._authorized(body):
            self._json({"ok": False, "error": "unauthorized"}, 401)
            return
        tid = str(body.get("taskId") or "")
        if not tid:
            self._json({"ok": False, "error": "missing taskId"}, 400)
            return
        cancel_task(tid, reason="user")
        self._json({"ok": True, "cancelled": tid})

    def _chat_completion(self, body):
        """R15：所有模型请求的上下文只经 ContextBuilder.build 组装后转发上游。"""
        try:
            from core.config import Config
            from core.context.runtime import (
                prepare_chat_request, record_chat_turn, record_model_response,
            )
        except Exception as e:  # noqa: BLE001
            self._json({"ok": False, "error": {
                "code": "DEPENDENCY_FAILED", "message": "R15 上下文模块不可用: %s" % e,
                "retryable": False, "details": {}}}, 500)
            return
        try:
            config = Config.load()
            good, prepared, err = prepare_chat_request(config, body if isinstance(body, dict) else {})
        except Exception as e:  # noqa: BLE001
            self._json({"ok": False, "error": {
                "code": "IO_FAILED", "message": str(e), "retryable": False, "details": {}}}, 500)
            return
        if not good:
            code = (err or {}).get("code")
            status = {"INVALID_ARGUMENT": 400, "NOT_FOUND": 404,
                      "BUDGET_EXCEEDED": 413, "CONFLICT": 409}.get(code, 500)
            self._json({"ok": False, "error": err, "errorCode": code,
                        "message": (err or {}).get("message", "context build failed")}, status)
            return
        upstream_body = {k: v for k, v in (body or {}).items() if k != "linren"}
        upstream_body["messages"] = prepared["messages"]
        raw = json.dumps(upstream_body, ensure_ascii=False).encode("utf-8")
        base = self._proxy_base()
        if base is None:
            return
        url = base + "/chat/completions"
        headers = {"Content-Type": "application/json"}
        if self.headers.get("Authorization"):
            headers["Authorization"] = self.headers["Authorization"]
        req = urllib.request.Request(url, data=raw, headers=headers, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=120) as res:
                status = res.status
                ctype = res.headers.get("Content-Type", "application/json")
                payload = res.read()
        except urllib.error.HTTPError as e:
            try:
                err_body = e.read()
            except Exception:  # noqa: BLE001
                err_body = b""
            self.send_response(e.code)
            self.send_header("Content-Type", e.headers.get("Content-Type", "application/json")
                             if e.headers else "application/json")
            self.send_header("Cache-Control", "no-store")
            self._cors()
            self.end_headers()
            try:
                self.wfile.write(err_body or json.dumps({"error": "upstream %s" % e.code}).encode("utf-8"))
            except Exception:  # noqa: BLE001
                pass
            return
        except Exception as e:  # noqa: BLE001
            self._json({"ok": False, "error": {
                "code": "DEPENDENCY_FAILED", "message": str(e), "retryable": True,
                "details": {"stage": "upstream"}}}, 502)
            return
        try:
            # R16-02：记录缓存命中统计（usage 缺失时按静态前缀复用估算，不阻塞响应）
            record_model_response(config, prepared, payload)
        except Exception as e:  # noqa: BLE001
            sys.stderr.write("[linren-agent] R16 cache stats record failed: %s\n" % e)
        if prepared.get("kind") == "main":
            try:
                content = ""
                try:
                    obj = json.loads(payload.decode("utf-8"))
                    choice = (obj.get("choices") or [{}])[0] or {}
                    msg = choice.get("message") or {}
                    content = msg.get("content") or ""
                except Exception:  # noqa: BLE001
                    content = ""
                if content:
                    rg, _rp, rerr = record_chat_turn(
                        config, prepared["task_id"], prepared["user_input"],
                        str(content), kind="main")
                    if not rg:
                        sys.stderr.write("[linren-agent] R15 record_chat_turn failed: %s\n"
                                         % (rerr or {}).get("message"))
            except Exception as e:  # noqa: BLE001
                sys.stderr.write("[linren-agent] R15 record_chat_turn exception: %s\n" % e)
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        try:
            self.wfile.write(payload)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass

    def _proxy_base(self):
        """返回本次代理使用的上游 base。

        默认使用环境变量 LINREN_UPSTREAM（DeepSeek）。前端 AI 面板允许用户填写自己的
        Base URL（硅基流动/OpenAI/自定义 OpenAI 兼容端点），通过 X-Linren-Upstream
        请求头逐请求指定。该能力等于把本机 loopback agent 变成带令牌的受控代理，因此：
          * 自定义上游必须通过 X-Linren-Token 鉴权（默认上游维持历史行为，不额外收紧）；
          * 只允许 http/https、必须有主机名、禁止 URL 内嵌凭据（"@"）与空白/控制字符；
          * 丢弃 query/fragment；用户误填完整 /chat/completions、/models 端点时剥掉后缀。
        校验失败时已直接写出错误响应，调用方应返回 None。
        """
        raw_base = (self.headers.get("X-Linren-Upstream") or "").strip()
        is_custom = bool(raw_base)
        if not is_custom:
            raw_base = UPSTREAM
        elif not self._authorized():
            self._json({"ok": False, "error": "unauthorized: custom upstream requires X-Linren-Token"}, 401)
            return None
        if len(raw_base) > 300 or any(ch in raw_base for ch in ("\r", "\n", " ", "\t", "@")):
            self._json({"ok": False, "error": "invalid upstream base url"}, 400)
            return None
        try:
            parts = urllib.parse.urlsplit(raw_base)
        except ValueError:
            self._json({"ok": False, "error": "invalid upstream base url"}, 400)
            return None
        if parts.scheme not in ("http", "https") or not parts.hostname:
            self._json({"ok": False, "error": "upstream base must be an absolute http(s) url"}, 400)
            return None
        if parts.scheme == "http" and parts.hostname.lower() not in ("localhost", "127.0.0.1", "::1"):
            self._json({"ok": False, "error": "remote upstreams require HTTPS"}, 400)
            return None
        path = re.sub(r"/(?:chat/completions|models)/?$", "", parts.path or "")
        return urllib.parse.urlunsplit((parts.scheme, parts.netloc, path.rstrip("/"), "", ""))

    def _proxy(self, suffix, method, raw):
        base = self._proxy_base()
        if base is None:
            return
        url = base + suffix
        headers = {"Content-Type": "application/json"}
        if self.headers.get("Authorization"):
            # 透传用户在面板填写的服务商 Bearer Key（默认上游时为环境/页面注入的 DeepSeek Key）
            headers["Authorization"] = self.headers["Authorization"]
        req = urllib.request.Request(url, data=raw if method == "POST" else None,
                                     headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=120) as res:
                self.send_response(res.status)
                self.send_header("Content-Type", res.headers.get("Content-Type", "application/json"))
                self.send_header("Cache-Control", "no-store")
                self._cors()
                self.end_headers()
                while True:
                    chunk = res.read(4096)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    self.wfile.flush()
        except urllib.error.HTTPError as e:
            # 原样回传服务商错误体，便于面板展示真实失败原因（Key/模型/余额等）
            try:
                err_body = e.read()
            except Exception:  # noqa: BLE001
                err_body = b""
            self.send_response(e.code)
            self.send_header("Content-Type", e.headers.get("Content-Type", "application/json") if e.headers else "application/json")
            self.send_header("Cache-Control", "no-store")
            self._cors()
            self.end_headers()
            try:
                self.wfile.write(err_body or json.dumps({"error": "upstream %s" % e.code}).encode("utf-8"))
            except Exception:  # noqa: BLE001
                pass
        except Exception as e:  # noqa: BLE001
            self._json({"error": str(e)}, 502)


def main():
    global ARGS
    ap = argparse.ArgumentParser()
    ap.add_argument("--web", default="/usr/local/share/linren/web")
    ap.add_argument("--rootfs", default="/", help="guest 视角的根，真机上为 /")
    ap.add_argument("--cwd", default="/root")
    ap.add_argument("--bind", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=8765)
    ARGS = ap.parse_args()
    if ARGS.bind not in ("127.0.0.1", "::1", "localhost"):
        print("[linren-agent] refusing non-loopback bind: %s" % ARGS.bind, file=sys.stderr)
        sys.exit(2)
    # AI 工程工具包后台巡检：超过 12 小时未使用的下载依赖自动打包归档
    try:
        import linren_toolkits
        linren_toolkits.start_background_sweeper()
    except Exception as _e:  # noqa: BLE001
        print("[linren-agent] toolkits sweeper disabled: %s" % _e, file=sys.stderr)
    srv = ThreadingHTTPServer((ARGS.bind, ARGS.port), Handler)
    print("[linren-agent] %s:%s web=%s token=%s upstream=%s allowed_origins=%s maxCommands=%d"
          % (ARGS.bind, ARGS.port, ARGS.web,
             "on" if TOKEN else ("OFF(dev)" if DEV_NO_TOKEN else "REQUIRED -> exec disabled"),
             UPSTREAM, ",".join(sorted(ALLOWED_ORIGINS)), max_commands()), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
