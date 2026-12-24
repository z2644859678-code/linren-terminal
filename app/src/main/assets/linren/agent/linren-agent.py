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
DANGER_RE = re.compile(
    r"(?:rm\s+-[rf]{1,2}\s+(?:/|\*|~|\$HOME)|mkfs\.?|dd\s+if=.*of=/dev/|"
    r":\(\)\s*\{|chmod\s+-R\s+[0-7]{3,4}\s+/|>\s*/dev/(?:sd|mmc|block)|"
    r"wipefs|shred\s+/dev/|apt\s+(?:remove|purge)\s+-y\s+.*ubuntu-minimal)",
    re.I,
)
# ---- P0-2 退出码语义 / P0-3 风险分级 ----
GREP_CMD_RE = re.compile(r"(?:^|\|\s*)(?:sudo\s+)?(?:grep|egrep|fgrep|rg)\b", re.I)
CONDITION_RE = re.compile(r"^\s*(?:test\s|\[\s|\[\[\s)", re.I)
DIFF_RE = re.compile(r"^\s*(?:sudo\s+)?(?:diff|cmp)\b", re.I)
FIND_RE = re.compile(r"^\s*(?:sudo\s+)?find\b", re.I)
DIAG_PREFIX_RE = re.compile(
    r"^\s*(?:sudo\s+)?(?:ps\b|grep\b|egrep\b|fgrep\b|rg\b|dpkg\s+(?:--audit|-C)\b|"
    r"lsof\b|fuser\b|ss\b|netstat\b|test\b|\[\s|\[\[\s|command\s+-v\b|which\b|type\b|"
    r"ls\b|cat\b|head\b|tail\b|uptime\b|df\b|du\b|free\b|uname\b|hostname\b|id\b|"
    r"env\b|printenv\b|pwd\b|apt\s+list\b|apt-cache\b|git\s+(?:status|log|rev-parse|branch)\b|"
    r"curl\s+-I\b)", re.I)
OPTIONAL_RE = re.compile(r"^\s*(?:command\s+-v|which|type)\b|\|\|\s*true\s*$", re.I)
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
MAX_CMD_LEN = 4096
MAX_OUTPUT = 512 * 1024
DEFAULT_TIMEOUT = 20
BG_DEFAULT_TIMEOUT = 1800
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
SESSIONS = {}         # sessionId -> {"cwd", "env", "tasks": set}
ARGS = None


def config_int(name, default, lo, hi):
    try:
        return max(lo, min(int(os.environ.get(name, default)), hi))
    except ValueError:
        return default


def max_commands():
    return config_int("HUSK_LINREN_MAX_COMMANDS", MAX_COMMANDS, 1, 500)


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
        },
        "session": session_summary("default", create=False),
        "execRoot": str(ARGS.cwd),
    }


def inject_frontend_token(body, supplied_token):
    """Only an authenticated host request may receive the runtime token in the page."""
    supplied = (supplied_token or "").encode("utf-8")
    expected = TOKEN.encode("utf-8")
    if not TOKEN or not hmac.compare_digest(supplied, expected):
        return body
    text = body.decode("utf-8", "replace")
    marker = '<script src="js/husk-bridge.js"'
    if marker not in text:
        return body
    inject = "<script>window.__LINREN_TOKEN__=" + json.dumps(TOKEN) + "</script>"
    return text.replace(marker, inject + "\n  " + marker, 1).encode("utf-8")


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
    """critical：后续缺少就无法成立；diagnostic：查询状态；optional：缺失可降级。"""
    if OPTIONAL_RE.search(cmd):
        return "optional"
    # 管道中的 grep、test/find/diff/cmp、dpkg --audit 都属于"检查状态"，不是产物步骤
    if (GREP_CMD_RE.search(cmd) or CONDITION_RE.search(cmd) or FIND_RE.search(cmd) or
            DIFF_RE.search(cmd) or re.search(r"\bdpkg\s+(?:--audit|-C)\b", cmd, re.I) or
            DIAG_PREFIX_RE.search(cmd)):
        return "diagnostic"
    return "critical"


def semantic_flags(cmd, rc, stderr, err_class):
    """结合命令用途识别'无匹配'/'条件为假'，而不是只看退出码。"""
    clean_err = (stderr or "").strip()
    no_match = False
    condition_false = False
    syntax_error = err_class == "syntax_error"
    command_not_found = err_class == "command_not_found"
    permission_denied = err_class == "permission_denied"
    if rc == 1 and not clean_err:
        if GREP_CMD_RE.search(cmd) or FIND_RE.search(cmd):
            no_match = True
        elif CONDITION_RE.search(cmd) or DIFF_RE.search(cmd):
            condition_false = True
    if no_match:
        err_class = "no_match"
    elif condition_false:
        err_class = "condition_false"
    return {
        "errorClass": err_class,
        "noMatch": no_match,
        "conditionFalse": condition_false,
        "commandNotFound": command_not_found,
        "permissionDenied": permission_denied,
        "syntaxError": syntax_error,
        "runtimeError": err_class not in ("success", "no_match", "condition_false"),
        "signal": signal_of(rc),
    }


def should_continue(cmd, result):
    """失败即停边界：诊断/可选命令的无匹配或条件为假不构成致命错误。"""
    if result["exitCode"] == 0:
        return True
    if result["risk"] in ("diagnostic", "optional") and result["errorClass"] in (
            "success", "no_match", "condition_false"):
        return True
    if result["errorClass"] in ("no_match", "condition_false"):
        return True
    return False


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
    return [c for c in commands if DANGER_RE.search(c)]


# ---------------------------------------------------------------------------
# P0-3：产物依赖追踪（在执行器层强制拦截，不依赖 AI 自觉）
# ---------------------------------------------------------------------------
def extract_artifacts(cmd):
    arts = set()
    m = re.search(r"\bgit\s+clone\b[^\n]*?(?:https?://\S+|git@\S+)\s+([A-Za-z0-9_./-]+)", cmd)
    if m:
        arts.add(m.group(1).rstrip("/"))
    for m in re.finditer(r"\b(?:mkdir|touch|install\s+-d)\s+(?:-[a-zA-Z]+\s+)*([^\s;|&]+)", cmd):
        arts.add(m.group(1).rstrip("/"))
    for m in re.finditer(r"\b(?:curl|wget)\b[^\n]*?-\s*o\s+([^\s;|&]+)", cmd):
        arts.add(m.group(1).rstrip("/"))
    m = re.search(r"\bwget\s+([^\s;|&]+)", cmd)
    if m and "://" in m.group(1):
        arts.add(Path(urllib.parse.urlparse(m.group(1)).path).name)
    m = re.search(r"\b(?:tar|unzip)\s+[^\n]*?-C\s+([^\s;|&]+)", cmd)
    if m:
        arts.add(m.group(1).rstrip("/"))
    return {a for a in arts if a and a not in (".", "/", "~")}


def failure_kind(cmd, result):
    if result["errorClass"] == "system_fatal":
        return "system"
    if re.search(r"\bgit\s+clone\b", cmd, re.I):
        return "clone"
    if APT_MUTATING_RE.search(cmd) or re.search(r"\b(?:pip|pip3|npm)\s+install\b", cmd, re.I):
        return "install"
    if re.search(r"\b(?:curl|wget)\b", cmd, re.I):
        return "download"
    if re.search(r"\b(?:mkdir|touch)\b", cmd, re.I):
        return "mkdir"
    if re.search(r"\b(?:cmake|make|go\s+build|cargo\s+build)\b", cmd, re.I):
        return "build"
    return "other"


CHAIN_DEPS = {
    "clone": r"^\s*(?:cd\s|make\b|cmake\b|pip3?\s+install|npm\s+install|git\s+-C\s)",
    "download": r"^\s*(?:tar\b|unzip\b|dpkg\s+-i\b|bash\s+\S+\.sh|sh\s+\S+\.sh|cat\s+\S+\s*\|\s*sh)",
    "mkdir": r"^\s*cd\s",
    "install": r"^\s*(?:cd\s|make\b|cmake\b|python3?\s+-m\s+pip|pip3?\s+install|npm\s+install)",
    "build": r"^\s*(?:make\s+install|cmake\s+--install|cp\s+)",
}


def blocker_for(cmd, failed_steps):
    """返回被拦截原因或 None。"""
    for step in failed_steps:
        arts = step["artifacts"]
        for a in arts:
            if re.search(r"(?<![\w.-])" + re.escape(a) + r"(?![\w.-])", cmd):
                return {
                    "reason": "前置命令 #%d 未生成依赖产物 %s" % (step["index"] + 1, a),
                    "blockedBy": step["index"],
                    "blockedCommand": step["command"],
                    "exitCode": step["exitCode"],
                    "recovery": step["recovery"],
                }
        kind = step["kind"]
        pat = CHAIN_DEPS.get(kind)
        if pat and re.search(pat, cmd, re.I) and step["index"] + 1 < len(failed_steps) + 2:
            # 只拦截紧邻失败步骤的链式动作，避免误伤完全无关命令
            if step["index"] >= failed_steps[-1]["index"] - 1:
                return {
                    "reason": "前置 %s 失败，阻止依赖该产物的后续步骤" % kind,
                    "blockedBy": step["index"],
                    "blockedCommand": step["command"],
                    "exitCode": step["exitCode"],
                    "recovery": step["recovery"],
                }
    return None


def finish(results, requested=None, blocked_by=None, session_id="default"):
    stdout = "\n".join(r.get("stdout", "") for r in results if r.get("stdout"))
    stderr = "\n".join(r.get("stderr", "") for r in results if r.get("stderr"))
    net = collect(stdout + "\n" + stderr)
    failed = next((i for i, r in enumerate(results) if not should_continue(r["command"], r)), None)
    error_class = classify_error(results[failed]["exitCode"], results[failed]["stderr"],
                                 results[failed].get("timeout"), results[failed].get("cancelled")) \
        if failed is not None else (blocked_by["errorClass"] if blocked_by else "success")
    total = requested if requested is not None else len(results)
    return {
        "ok": failed is None and blocked_by is None,
        "exitCode": results[failed]["exitCode"] if failed is not None else (blocked_by["exitCode"] if blocked_by else 0),
        "stoppedAt": failed if failed is not None else (blocked_by["index"] if blocked_by else None),
        "stoppedEarly": (failed is not None and failed + 1 < total) or blocked_by is not None,
        "errorClass": error_class,
        "blocked": error_class == "system_fatal" or bool(blocked_by),
        "blockedBy": blocked_by,
        "completedSteps": len([r for r in results if r["exitCode"] == 0]),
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
            SESSIONS[session_id] = {
                "cwd": str(ARGS.cwd) if ARGS else "/root",
                "env": {},
                "tasks": set(),
            }
        return SESSIONS.get(session_id, {"cwd": str(ARGS.cwd) if ARGS else "/root", "env": {}, "tasks": set()})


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
    """把会话状态注入到每条命令，并在命令结束后回传 cwd/export 变化。"""
    sess = session_get(session_id, create=True)
    tag = uuid.uuid4().hex[:12]
    base = "/tmp/linren-state-%s" % tag
    before, after = base + ".before", base + ".after"
    prefix = session_env_prefix(sess)
    body = (
        "{ " + prefix + "; }; "
        "export -p > " + shlex.quote(before) + "; "
        + cmd + "\n"
        "__LR_RC=$?; "
        "printf '%s' \"$PWD\" > " + shlex.quote(after + ".cwd") + "; "
        "export -p > " + shlex.quote(after) + "; "
        "exit $__LR_RC"
    )
    return body, (before, after)


def cleanup_state_files(paths):
    for p in (paths[0], paths[1], paths[1] + ".cwd"):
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


def spawn(cmd, timeout, flags):
    p = subprocess.Popen(
        ["/bin/bash", "-lc", cmd],
        cwd=str(ARGS.cwd),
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


def run_one(cmd, timeout, emit=None, task_id=None, session_id="default"):
    out, err, truncated = [], [], False
    started = time.monotonic()
    if task_id and task_id in CANCELLED:
        r = {"command": cmd, "exitCode": 124, "stdout": "", "stderr": "cancelled\n",
             "durationMs": 0, "timeout": False, "cancelled": True, "risk": classify_risk(cmd),
             "phase": "cancelled", "stderrExcerpt": "cancelled"}
        r.update(semantic_flags(cmd, 124, "cancelled", "timeout_cancelled"))
        r["recovery"] = recovery_for(r)
        return r
    state_paths = None
    flags = {"timeout": False}
    try:
        wrapped, state_paths = wrap_command(cmd, session_id)
        p, timer = spawn(wrapped, timeout, flags)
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
        if truncated:
            stderr_text += "[output truncated at %d bytes]\n" % MAX_OUTPUT
        err_class = classify_error(rc, stderr_text, timeout=timed_out,
                                   cancelled=(cancelled and not timed_out))
        if timed_out:
            err_class = "timeout_cancelled"
        result = {
            "command": cmd, "exitCode": rc,
            "stdout": stdout_text, "stderr": stderr_text,
            "durationMs": duration,
            "timeout": timed_out, "cancelled": cancelled and not timed_out,
            "risk": classify_risk(cmd),
            "phase": apt_phase(stdout_text + "\n" + stderr_text) if APT_MUTATING_RE.search(cmd) else "n/a",
            "stderrExcerpt": stderr_text.strip()[-600:],
        }
        result.update(semantic_flags(cmd, rc, stderr_text, err_class))
        result["recovery"] = recovery_for(result)
        arts = sorted(extract_artifacts(cmd)) if (result["exitCode"] != 0 and result["risk"] == "critical") else []
        result["artifacts"] = arts
        return result
    except Exception as e:  # noqa: BLE001
        r = {"command": cmd, "exitCode": 1, "stdout": "".join(out), "stderr": str(e),
             "durationMs": int((time.monotonic() - started) * 1000),
             "timeout": False, "cancelled": False, "risk": classify_risk(cmd),
             "phase": "error", "stderrExcerpt": str(e)[:600], "artifacts": []}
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


def cancel_task(task_id=None, pid=None, reason="user"):
    if task_id:
        CANCELLED.add(task_id)
    rec = TASK_RECORDS.get(task_id) if task_id else None
    if pid is None and rec:
        pid = rec.get("pid")
    if pid is None and task_id:
        pid = TASKS.get(task_id)
    if pid:
        kill_task(pid, graceful=(reason == "user"))
    if rec:
        rec["cancelReason"] = reason
        rec["status"] = "cancelled"
        rec["cancelled"] = True
        rec["finishedAt"] = time.time()


def task_view(rec, include_log=False, tail=200):
    if not rec:
        return None
    elapsed = int(((rec.get("finishedAt") or time.time()) - rec["startedAt"]) * 1000)
    view = {
        "taskId": rec["taskId"], "sessionId": rec["sessionId"], "command": rec["command"],
        "background": rec["background"], "status": rec["status"],
        "running": rec["status"] == "running", "pid": rec.get("pid"), "pgid": rec.get("pgid"),
        "logFile": rec["logFile"], "phase": rec.get("phase", "unknown"),
        "startedAt": rec["startedAt"], "elapsedMs": elapsed,
        "exitCode": rec.get("exitCode"), "errorClass": rec.get("errorClass"),
        "cancelled": rec.get("cancelled", False), "timeout": rec.get("timeout", False),
        "stderrExcerpt": rec.get("stderrExcerpt", ""),
        "recovery": rec.get("recovery", []),
    }
    if include_log:
        try:
            lines = Path(rec["logFile"]).read_text(errors="replace").splitlines()
            view["logTail"] = "\n".join(lines[-max(1, min(tail, 2000)):])
            view["logLines"] = len(lines)
        except OSError:
            view["logTail"], view["logLines"] = "", 0
    return view


def start_background_task(cmd, timeout, session_id):
    """立即启动后台进程并返回任务记录；等待与阶段轮询在独立线程执行。"""
    task_id = uuid.uuid4().hex
    log_dir = Path("/root/.linren/tasks")
    try:
        log_dir.mkdir(parents=True, exist_ok=True)
    except OSError:
        log_dir = Path("/tmp/linren-tasks")
        log_dir.mkdir(parents=True, exist_ok=True)
    log_file = str(log_dir / (task_id + ".log"))
    sess = session_get(session_id, create=True)
    prefix = session_env_prefix(sess)
    full = "{ " + prefix + "; }; " + prepare_command(cmd)
    rec = {
        "taskId": task_id, "sessionId": session_id, "command": cmd,
        "background": True, "status": "running", "startedAt": time.time(),
        "logFile": log_file, "phase": "starting", "pid": None, "pgid": None,
        "exitCode": None, "errorClass": None, "cancelled": False, "timeout": False,
        "stderrExcerpt": "", "recovery": [], "timeoutLimit": timeout,
    }
    TASK_RECORDS[task_id] = rec
    TASKS[task_id] = -1
    with STATE_LOCK:
        sess["tasks"].add(task_id)
    try:
        with open(log_file, "ab", buffering=0) as lf:
            lf.write(("[linren-task] start task=%s\n" % task_id).encode())
            p = subprocess.Popen(
                ["/bin/bash", "-lc", full],
                cwd=str(ARGS.cwd), stdout=lf, stderr=subprocess.STDOUT,
                stdin=subprocess.DEVNULL, start_new_session=True,
            )
            rec["pid"], rec["pgid"] = p.pid, p.pid
            TASKS[task_id] = p.pid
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
    cmd = rec["command"]
    rc = None
    try:
        while True:
            try:
                rc = p.wait(timeout=0.25)
                break
            except subprocess.TimeoutExpired:
                elapsed = time.time() - rec["startedAt"]
                if task_id in CANCELLED:
                    rc = 124
                    rec["cancelled"] = True
                    break
                if elapsed > timeout:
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
    except Exception as e:  # noqa: BLE001
        rec["stderrExcerpt"] = str(e)[:600]
        rc = 1
    if rc in (-9, -15, 124):
        rc = 124
    try:
        tail = Path(log_file).read_text(errors="replace")[-8192:]
    except OSError:
        tail = ""
    end_phase = apt_phase(tail)
    rec["phase"] = end_phase if end_phase != "unknown" else (
        "cancelled" if rec["cancelled"] else ("timeout" if rec["timeout"] else "finished"))
    rec["exitCode"] = rc
    rec["errorClass"] = classify_error(rc, tail, timeout=rec["timeout"], cancelled=rec["cancelled"])
    rec["stderrExcerpt"] = "\n".join(l for l in tail.splitlines()
                                     if re.search(r"E:|Err:|error|failed|Permission denied", l, re.I))[-600:]
    rec["recovery"] = recovery_for({"errorClass": rec["errorClass"]})
    rec["status"] = "cancelled" if rec["cancelled"] else ("timeout" if rec["timeout"] else
                    ("done" if rc == 0 else "failed"))
    rec["finishedAt"] = time.time()
    TASKS.pop(task_id, None)
    CANCELLED.discard(task_id)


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
            self.send_header("Access-Control-Allow-Headers", "Content-Type, Authorization, X-Linren-Token, X-Linren-Session")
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

    def _sse(self, event, data):
        self.wfile.write(("event: %s\ndata: %s\n\n" %
                          (event, json.dumps(data, ensure_ascii=False))).encode())
        self.wfile.flush()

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
            body = inject_frontend_token(body, self.headers.get("X-Linren-Token", ""))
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
        if _ext_dispatch(self, "GET", path, qs):   # v1.0.16 新增能力（默认关闭）
            return
        if path.startswith("/api/status"):
            self._json(status_payload())
            return
        if path.startswith("/api/tasks"):
            if not self._authorized():
                self._json({"ok": False, "error": "unauthorized"}, 401)
                return
            parts = [p for p in path.split("/") if p]
            sid = (qs.get("sessionId") or ["default"])[0]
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
        if path == "/api/exec":
            self._exec(body)
            return
        if path == "/api/cancel":
            self._cancel(body)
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
            raw = json.dumps(body).encode() if body else b"{}"
            self._proxy("/chat/completions", "POST", raw)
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
                        "error": "危险命令需要二次确认"}, 409)
            return
        stream = "stream=1" in self.path or "text/event-stream" in self.headers.get("Accept", "")
        if body.get("background"):
            if len(commands) != 1:
                self._json({"ok": False, "error": "background mode accepts exactly 1 command",
                            "field": "commands", "errorClass": "protocol_error"}, 400)
                return
            timeout = max(5, min(int(body.get("timeout", BG_DEFAULT_TIMEOUT)), 7200))
            with EXEC_LOCK:
                rec = start_background_task(prepare_command(commands[0]), timeout, session_id)
            self._json({"ok": rec["status"] == "done", "accepted": True,
                        "taskId": rec["taskId"], "pid": rec["pid"], "pgid": rec["pgid"],
                        "logFile": rec["logFile"], "status": rec["status"],
                        "phase": rec["phase"], "sessionId": session_id}, 202)
            return
        timeout = max(1, min(int(body.get("timeout", DEFAULT_TIMEOUT)), 120))
        task_id = str(body.get("taskId") or uuid.uuid4())

        def emit(name, data):
            try:
                self._sse("chunk", {"stream": name, "data": data})
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass

        def blocked_result(cmd, blocker):
            return {"command": cmd, "exitCode": blocker["exitCode"] or 1, "stdout": "",
                    "stderr": "[依赖拦截] " + blocker["reason"] + "\n",
                    "durationMs": 0, "timeout": False, "cancelled": False,
                    "risk": "critical", "phase": "blocked",
                    "stderrExcerpt": blocker["reason"], "errorClass": "dependency_blocked",
                    "noMatch": False, "conditionFalse": False, "commandNotFound": False,
                    "permissionDenied": False, "syntaxError": False, "runtimeError": True,
                    "signal": None, "recovery": blocker["recovery"], "artifacts": []}

        def execute_all(on_start=None, on_stop=None):
            results, blocked_by, fatal, stop_emitted = [], None, None, False
            for idx, cmd in enumerate(commands):
                if task_id in CANCELLED:
                    break
                if fatal is not None:
                    blocker = blocker_for(cmd, [fatal]) or {
                        "reason": "前置关键步骤 #%d 未通过，阻止执行依赖后续步骤" % (fatal["index"] + 1),
                        "blockedBy": fatal["index"], "blockedCommand": fatal["command"],
                        "exitCode": fatal["exitCode"], "recovery": fatal["recovery"],
                    }
                    blk = dict(blocker, index=idx, command=cmd, errorClass="dependency_blocked")
                    results.append(blocked_result(cmd, blk))
                    if blocked_by is None:
                        blocked_by = blk
                    if on_stop and not stop_emitted:
                        on_stop(fatal["index"], results[fatal["index"]], blk, True)
                        stop_emitted = True
                    continue
                if on_start:
                    on_start(idx, cmd)
                r = run_one(cmd, timeout, emit=emit if stream else None,
                            task_id=task_id, session_id=session_id)
                r["index"] = idx
                results.append(r)
                if not should_continue(cmd, r):
                    fatal = {
                        "index": idx, "command": cmd, "exitCode": r["exitCode"],
                        "kind": failure_kind(cmd, r), "artifacts": r["artifacts"],
                        "recovery": r["recovery"], "errorClass": r["errorClass"],
                    }
                    if on_stop:
                        on_stop(idx, r, None, False)
            return finish(results, len(commands), blocked_by, session_id)

        if not stream:
            with EXEC_LOCK:
                data = execute_all()
            self._json(data)
            return

        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-store")
        self._cors()
        self.end_headers()
        try:
            self._sse("task", {"taskId": task_id, "sessionId": session_id})
            with EXEC_LOCK:
                data = execute_all(
                    on_start=lambda i, c: self._sse("cmd", {"index": i, "command": c}),
                    on_stop=lambda i, r, blk, is_blk: self._sse("stop", {
                        "index": i, "exitCode": r["exitCode"], "errorClass": r["errorClass"],
                        "blocked": r["errorClass"] == "system_fatal" or bool(blk),
                        "risk": r["risk"], "noMatch": r["noMatch"],
                        "conditionFalse": r["conditionFalse"],
                        "recovery": r["recovery"], "blockedBy": blk,
                    }),
                )
            self._sse("done", data)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pid = TASKS.pop(task_id, None)
            if pid and pid > 0:
                kill_task(pid)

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

    def _proxy(self, suffix, method, raw):
        url = UPSTREAM + suffix
        headers = {"Content-Type": "application/json"}
        if self.headers.get("Authorization"):
            headers["Authorization"] = self.headers["Authorization"]
        req = urllib.request.Request(url, data=raw if method == "POST" else None,
                                     headers=headers, method=method)
        try:
            with urllib.request.urlopen(req, timeout=60) as res:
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
            self._json({"error": "upstream %s" % e.code}, e.code)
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
    srv = ThreadingHTTPServer((ARGS.bind, ARGS.port), Handler)
    print("[linren-agent] %s:%s web=%s token=%s upstream=%s allowed_origins=%s maxCommands=%d"
          % (ARGS.bind, ARGS.port, ARGS.web,
             "on" if TOKEN else ("OFF(dev)" if DEV_NO_TOKEN else "REQUIRED -> exec disabled"),
             UPSTREAM, ",".join(sorted(ALLOWED_ORIGINS)), max_commands()), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
