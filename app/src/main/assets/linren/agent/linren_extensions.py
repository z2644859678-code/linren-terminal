#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LinRenTerminal v1.0.16/1.0.17 新增能力（独立模块，PTY/编排默认关闭）。

设计约束（对应「给开发人员改造建议」）：
  * 全部为新增代码 / 新增 API；不修改 /api/exec、/api/tasks 与旧执行逻辑。
  * 旧逻辑保留，用于压测复现同步 20s 超时 124 的原始 bug。
  * 新能力默认关闭，需显式开启并确认风险；由使用者决策。
  * 无法解决的问题清单随每次能力响应返回，故障时必须展示。

模块：
  PersistentPTYManager / StepOrchestrator / StateInspector / FailureAdvisor
  v1.0.17: SessionResourceManager（引用计数）/ StopController（停止确认），独立于能力开关。
"""
import collections
import errno
import json
import os
import pty
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import uuid

# ---------------------------------------------------------------------------
# 开关与风险（明示给使用者）
# ---------------------------------------------------------------------------
CAPABILITIES_ENABLED = os.environ.get("HUSK_LINREN_CAPABILITIES", "off") == "on"
ALLOW_RUNTIME_SWITCH = os.environ.get("HUSK_LINREN_ALLOW_RUNTIME_SWITCH", "1") == "1"
PTY_IDLE_TIMEOUT = int(os.environ.get("HUSK_LINREN_PTY_IDLE_TIMEOUT", "1800"))
PTY_LOG_MAX_SIZE = int(os.environ.get("HUSK_LINREN_PTY_LOG_MAX_SIZE", str(2 * 1024 * 1024)))
LOG_DIR = os.environ.get("HUSK_LINREN_EXT_LOG_DIR", "/root/.linren/pty")
CAP_LOCK = threading.RLock()
EXT_LOCK = threading.RLock()

UNSOLVED = [
    {"id": "android_killer",
     "title": "不能阻止 Android 系统 OOM、phantom-process-killer 杀掉后台 PTY 进程",
     "detail": "进程生命周期独立于 HTTP，但系统仍可回收；本方案只能标记会话丢失（lost），无法 100% 保证任务不死。"},
    {"id": "network",
     "title": "不能自动修复网络问题",
     "detail": "apt/pip 下载失败、源不可达只做识别标记（network_failed），不会修复网络，交由 AI/用户处理。"},
    {"id": "resource_leak",
     "title": "PTY 常驻存在内存、文件句柄泄漏风险",
     "detail": "依赖 idle_timeout 空闲自动回收（默认 30 分钟）与 log_max_size 日志轮转，大量会话仍可能累积。"},
    {"id": "shell_risk",
     "title": "编排外壳不能消除高危 shell 命令本身风险",
     "detail": "仅靠 requireUserConfirm 人工确认与单条短命令约束做防护，无法替代命令本身的安全审查。"},
]

RISKS = [
    {"module": "PersistentPTYManager",
     "risk": "常驻 PTY 占用内存与文件句柄；大量会话会造成资源泄漏，依赖 idle_timeout 回收。"},
    {"module": "PersistentPTYManager",
     "risk": "Android 系统仍可能杀死 PTY，只能标记 lost，无法阻止。"},
    {"module": "StepOrchestrator",
     "risk": "编排仅负责调度；网络下载失败、源失效等外部问题无法修复，仅做标记。"},
    {"module": "StepOrchestrator",
     "risk": "开启后长任务不再受同步 HTTP 超时截断，错误的中止判断可能造成 dpkg 半配置，需看 stateFlags 决策。"},
]


def capabilities_payload():
    with CAP_LOCK:
        enabled = CAPABILITIES_ENABLED
    return {
        "ok": True,
        "enabled": enabled,
        "defaultEnabled": False,
        "runtimeSwitchAllowed": ALLOW_RUNTIME_SWITCH,
        "envOverride": "HUSK_LINREN_CAPABILITIES=on（默认 off，重启 agent 后仍默认关闭）",
        "modules": ["PersistentPTYManager", "StepOrchestrator", "StateInspector", "FailureAdvisor"],
        "endpoints": [
            "POST /api/pty/create", "POST /api/pty/{sid}/inject", "GET /api/pty/{sid}/attach",
            "POST /api/pty/{sid}/detach", "POST /api/pty/{sid}/destroy",
            "POST /api/orchestrator/create", "POST /api/orchestrator/{oid}/start",
            "POST /api/orchestrator/{oid}/confirm-step", "GET /api/orchestrator/{oid}/status",
            "POST /api/orchestrator/{oid}/stop", "GET /api/state/inspect",
            "GET|POST /api/capabilities",
        ],
        "config": {"idleTimeout": PTY_IDLE_TIMEOUT, "logMaxSize": PTY_LOG_MAX_SIZE, "logDir": LOG_DIR},
        "risks": RISKS,
        "unsolved": UNSOLVED,
        "adviseText": ("新能力当前%s。开启后仍存在上述 4 项无法解决的问题；"
                       "是否继续由使用者决定。" % ("已开启" if enabled else "关闭，完全使用原有逻辑")),
        "decision": "user",
    }


def set_capabilities(enabled, ack_risks):
    global CAPABILITIES_ENABLED
    if not ALLOW_RUNTIME_SWITCH:
        return False, "runtime switch disabled (HUSK_LINREN_ALLOW_RUNTIME_SWITCH=0)"
    if enabled and not ack_risks:
        return False, "开启前必须确认风险清单（ackRisks=true）"
    with CAP_LOCK:
        CAPABILITIES_ENABLED = bool(enabled)
    return True, None


def _with_unsolved(obj):
    """故障 / 状态响应统一附带无法解决的问题清单。"""
    if isinstance(obj, dict):
        obj.setdefault("unsolved", UNSOLVED)
        obj.setdefault("decision", "user")
    return obj


# ---------------------------------------------------------------------------
# 模块 3：StateInspector 只读状态自检
# ---------------------------------------------------------------------------
LOCK_PATHS = [
    "/var/lib/dpkg/lock-frontend",
    "/var/lib/apt/lists/lock",
    "/var/cache/apt/archives/lock",
]
APT_PROC_RE = re.compile(r"(?:^|/)(?:apt|apt-get|dpkg|unattended-upgrade)(?:\s|$)", re.I)
BENIGN_CLASSES = {"success", "no_match"}


def _short_cmd(args, timeout=6):
    try:
        p = subprocess.run(args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                           stdin=subprocess.DEVNULL, timeout=timeout, check=False)
        return p.returncode, p.stdout.decode("utf-8", "replace"), p.stderr.decode("utf-8", "replace")
    except (OSError, subprocess.TimeoutExpired) as e:
        return 124, "", str(e)


def translate_exit_code(rc, command=None, stderr=None):
    """退出码语义翻译：124 -> timeout_cancelled 等；不再按命令内容/前缀推断用途。"""
    if rc is None:
        return None
    try:
        rc = int(rc)
    except (TypeError, ValueError):
        return "unknown"
    if rc == 0:
        return "success"
    if rc == 124:
        return "timeout_cancelled"
    if rc == 126:
        return "permission_denied"
    if rc == 127:
        return "command_not_found"
    if rc == 130:
        return "interrupted"
    if rc == 137:
        return "killed_oom"
    if rc == 143:
        return "signal_terminated"
    if rc == 2:
        return "usage_error"
    if rc > 128:
        return "signal_terminated"
    if rc == 1:
        return "no_match" if not (stderr or "").strip() else "command_failed"
    return "runtime_error"


def _proc_list():
    rc, out, _ = _short_cmd(["ps", "-eo", "pid=,ppid=,comm=,args="], timeout=5)
    rows = []
    if rc != 0:
        return rows
    for line in out.splitlines():
        parts = line.strip().split(None, 3)
        if len(parts) >= 4 and APT_PROC_RE.search(parts[3]):
            rows.append({"pid": int(parts[0]) if parts[0].isdigit() else parts[0],
                         "ppid": int(parts[1]) if parts[1].isdigit() else parts[1],
                         "comm": parts[2], "cmd": parts[3][:300]})
    return rows


def _fd_holders():
    """扫描 /proc/<pid>/fd，判断锁文件是否真被进程打开。"""
    holders, scanned = [], 0
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return holders, 0
    for pid in pids:
        fd_dir = "/proc/%s/fd" % pid
        try:
            fds = os.listdir(fd_dir)
        except OSError:
            continue
        scanned += 1
        for fd in fds:
            try:
                target = os.readlink(os.path.join(fd_dir, fd))
            except OSError:
                continue
            if target in LOCK_PATHS:
                try:
                    cmd = open("/proc/%s/cmdline" % pid, "rb").read().replace(b"\0", b" ").decode(
                        "utf-8", "replace").strip()
                except OSError:
                    cmd = ""
                holders.append({"pid": int(pid), "fd": fd, "lock": target, "cmd": cmd[:300]})
    return holders, scanned


def inspect(exit_code=None, command=None, stderr=None):
    """只读自检：输出 stateFlags 标记，AI 直接读标记，不解析原始 shell 输出。"""
    flags = []
    details = {}

    rc_audit, audit_out, audit_err = _short_cmd(["dpkg", "--audit"], timeout=8)
    audit = (audit_out or "").strip()
    details["dpkgAudit"] = {"exitCode": rc_audit, "output": audit[:2000], "stderr": audit_err[:500]}
    if audit:
        flags.append("dpkg_interrupted")
        if re.search(r"half-configured|iU|iF|未配置|半配置", audit, re.I):
            flags.append("dpkg_half_configured")

    procs = _proc_list()
    details["processes"] = procs
    if any(p["comm"] in ("dpkg", "dpkg-deb") for p in procs):
        flags.append("dpkg_running")
    if any(p["comm"].startswith("apt") for p in procs):
        flags.append("apt_running")

    present = [p for p in LOCK_PATHS if os.path.exists(p)]
    holders, scanned = _fd_holders()
    details["locks"] = {"present": present, "holders": holders, "procFdsScanned": scanned,
                        "lockFilesPresent": bool(present)}
    if present:
        flags.append("lock_files_present")
    if holders:
        flags.append("dpkg_lock_held")
    elif present:
        flags.append("lock_unheld")

    py = shutil.which("python3")
    details["python"] = {"python3": py}
    if py:
        flags.append("python_available")
        rc_pip, pip_out, _ = _short_cmd([py, "-m", "pip", "--version"], timeout=6)
        details["python"]["pip"] = (pip_out or "").strip()[:200]
        if rc_pip == 0:
            flags.append("pip_available")
        rc_venv, _, _ = _short_cmd([py, "-c", "import venv, ensurepip"], timeout=6)
        if rc_venv == 0:
            flags.append("venv_available")

    err_class = translate_exit_code(exit_code, command, stderr)
    if err_class and err_class != "success":
        flags.append(err_class)
    details["exitCode"] = exit_code
    details["errorClass"] = err_class
    if err_class == "timeout_cancelled":
        flags.append("task_interrupted")

    logs = {}
    for name, path in (("aptHistory", "/var/log/apt/history.log"), ("dpkgLog", "/var/log/dpkg.log")):
        try:
            with open(path, "r", errors="replace") as f:
                logs[name] = f.readlines()[-10:]
        except OSError:
            logs[name] = []
    details["recentLogs"] = {k: [l.rstrip()[:300] for l in v] for k, v in logs.items()}

    if "dpkg_interrupted" in flags:
        summary = "dpkg 数据库存在半配置/未配置项，包管理状态异常"
    elif "lock_unheld" in flags and not holders and not procs:
        summary = "锁文件存在但未被占用，无 apt/dpkg 进程，包数据库正常"
    elif "apt_running" in flags or "dpkg_running" in flags:
        summary = "检测到 apt/dpkg 正在运行，暂不建议并发修复或安装"
    elif err_class and err_class != "success":
        summary = "命令结束状态：%s（退出码 %s）" % (err_class, exit_code)
    else:
        summary = "系统状态正常，无 apt/dpkg 占用，锁未被持有"

    advice = advise(flags, exit_code=exit_code, command=command)
    return _with_unsolved({
        "ok": True,
        "stateFlags": flags,
        "flags": details,
        "shortSummary": summary,
        "adviseText": advice["adviseText"],
        "severity": advice["severity"],
        "recovery": advice["recovery"],
        "readOnly": True,
        "limits": ["本模块仅只读检测与标记，不修改 dpkg 数据库、不修复网络、不杀进程。"],
    })


# ---------------------------------------------------------------------------
# 模块 4：FailureAdvisor 失败建议
# ---------------------------------------------------------------------------
def advise(state_flags, exit_code=None, command=None):
    f = set(state_flags or [])
    recovery, severity, text = [], "info", ""

    if "timeout_cancelled" in f and "dpkg_interrupted" in f:
        severity = "fatal"
        text = ("检测到任务超时打断 dpkg，包数据库半配置，优先执行 dpkg --configure -a 修复，"
                "不建议继续安装")
        recovery = ["dpkg --audit", "dpkg --configure -a", "dpkg --triggers-only -a",
                    "DEBIAN_FRONTEND=noninteractive apt-get -f install -y"]
    elif "dpkg_interrupted" in f:
        severity = "fatal"
        text = "检测到 dpkg 数据库半配置，先修复包状态，不要继续安装或编译"
        recovery = ["dpkg --audit", "dpkg --configure -a", "dpkg --triggers-only -a",
                    "DEBIAN_FRONTEND=noninteractive apt-get -f install -y"]
    elif "dpkg_lock_held" in f and ("apt_running" in f or "dpkg_running" in f):
        severity = "warn"
        text = "锁文件确有进程持有，且 apt/dpkg 在运行；等待其结束，不建议并发修复或强制杀进程"
    elif "network_failed" in f:
        severity = "warn"
        text = "识别到网络/源不可达，编排仅做标记；本方案不能自动修复网络，需由使用者决定更换源或重试"
    elif "timeout_cancelled" in f or "task_interrupted" in f:
        severity = "warn"
        text = "任务超时被打断，但未检测到 dpkg 半配置；建议先 GET /api/state/inspect 复核状态再决定是否继续"
        recovery = ["dpkg --audit"]
    elif "killed_oom" in f or "system_fatal" in f:
        severity = "fatal"
        text = "进程被系统杀死或出现系统级致命错误，停止后续安装/编译，先复核系统状态"
        recovery = ["dpkg --audit", "ps aux | grep -E '[a]pt|[d]pkg'"]
    elif "command_not_found" in f:
        severity = "warn"
        text = "命令不存在或不在 PATH（127），先确认依赖是否安装，不要在缺失依赖后继续后续步骤"
    elif "permission_denied" in f:
        severity = "warn"
        text = "权限不足或不可执行（126），检查执行权限与运行用户"
    elif "no_match" in f:
        severity = "info"
        text = "无匹配，退出码 1；属于正常空结果，不视为失败"
    elif "condition_false" in f:
        severity = "info"
        text = "条件为假，退出码 1；属于正常判定结果，不视为失败"
    elif "signal_terminated" in f or "interrupted" in f:
        severity = "warn"
        text = "命令被信号中断，复核进程组是否已清理再继续"
    elif "lock_unheld" in f:
        severity = "info"
        text = "锁文件存在但未被占用，不属于 apt 锁冲突"
    else:
        text = "未检测到异常状态标记，可按编排结果继续"

    return {
        "adviseText": text,
        "severity": severity,
        "recovery": recovery,
        "unsolved": UNSOLVED,
        "decision": "由使用者决定是否继续/终止（本方案不自动决策）",
    }


# ---------------------------------------------------------------------------
# 模块 1：PersistentPTYManager
# ---------------------------------------------------------------------------
SENTINEL_RE = re.compile(r"^__LR_PTY_([a-z0-9]+)_RC_(-?\d+)\s*$")
FORBIDDEN_INJECT = re.compile(r"<<|\\\s*$|^\s*python[0-9.]*\s+-\s*$|\bheredoc\b", re.I)


def _group_alive(pgid):
    """扫描 /proc 判断进程组是否仍有非僵尸进程（用于孤儿检查）。"""
    alive = []
    try:
        pids = [p for p in os.listdir("/proc") if p.isdigit()]
    except OSError:
        return alive
    for pid in pids:
        try:
            stat = open("/proc/%s/stat" % pid).read()
            # comm 可能含空格/括号，取最后一个 ')' 之后
            rest = stat[stat.rfind(")") + 2:].split()
            state, pgrp = rest[0], int(rest[2])
            if pgrp == pgid and state != "Z":
                alive.append({"pid": int(pid), "state": state})
        except (OSError, ValueError, IndexError):
            continue
    return alive


class PersistentPTYSession:
    def __init__(self, sid, idle_timeout=PTY_IDLE_TIMEOUT, log_max_size=PTY_LOG_MAX_SIZE, cwd="/root"):
        self.sid = sid
        self.idle_timeout = max(60, int(idle_timeout))
        self.log_max_size = max(4096, int(log_max_size))
        self.log_file = os.path.join(LOG_DIR, sid + ".log")
        self.lock = threading.RLock()
        self.lines = collections.deque(maxlen=20000)
        self.log_size = 0
        self.pending = {}
        self.created_at = time.time()
        self.last_activity = time.time()
        self.detached_at = None
        self.destroyed = False
        self.destroy_reason = None
        self.lost = False
        self.ready = threading.Event()
        self._partial = ""
        self._lf = None
        os.makedirs(LOG_DIR, exist_ok=True)
        master, slave = pty.openpty()
        self.master = master
        env = dict(os.environ)
        env.update({"PS1": "", "TERM": "dumb", "HISTFILE": "/dev/null",
                    "DEBIAN_FRONTEND": "noninteractive"})
        self.proc = subprocess.Popen(
            ["/bin/bash", "--norc", "--noprofile", "-i"],
            stdin=slave, stdout=slave, stderr=slave, cwd=cwd, env=env,
            start_new_session=True, close_fds=True,
        )
        os.close(slave)
        self.pid = self.proc.pid
        self.pgid = self.proc.pid
        self._lf = open(self.log_file, "ab", buffering=0)
        self.reader = threading.Thread(target=self._read_loop, daemon=True,
                                       name="pty-reader-" + sid[:8])
        self.reader.start()
        tag = uuid.uuid4().hex[:10]
        self._write("stty -echo -onlcr 2>/dev/null; set +o history; "
                    "export PS1=''; printf '\\n__LR_PTY_%s_RC_0\\n'\n" % tag)
        self.ready.wait(timeout=5)

    def _write(self, text):
        try:
            os.write(self.master, text.encode())
            return True
        except OSError:
            return False

    def _append(self, text):
        raw = text.encode("utf-8", "replace")
        with self.lock:
            if self.log_size + len(raw) > self.log_max_size and self._lf:
                try:
                    self._lf.close()
                    shutil.move(self.log_file, self.log_file + ".1")
                except OSError:
                    pass
                self._lf = open(self.log_file, "ab", buffering=0)
                self.log_size = 0
                self.lines.append("[log rotated, older content in <log>.1]\n")
            if self._lf:
                try:
                    self._lf.write(raw)
                    self.log_size += len(raw)
                except OSError:
                    pass
            self.lines.append(text)
            self.last_activity = time.time()

    @staticmethod
    def _noise(line):
        """握手命令回显与 sentinel 属于协议内部信息，不进入用户可见日志。"""
        return ("__LR_PTY_" in line or "stty -echo" in line or "PS1=" in line
                or "set +o history" in line)

    def _feed_line(self, line):
        line = line.strip()
        m = SENTINEL_RE.match(line)
        if m:
            tag, rc = m.group(1), int(m.group(2))
            with self.lock:
                rec = self.pending.get(tag)
            if rec:
                rec["exitCode"] = rc
                rec["finishedAt"] = time.time()
                rec["event"].set()
            self.ready.set()

    def _read_loop(self):
        while True:
            try:
                data = os.read(self.master, 4096)
            except OSError:
                break
            if not data:
                break
            text = data.decode("utf-8", "replace").replace("\r\n", "\n").replace("\r", "")
            self._partial += text
            clean = []
            while "\n" in self._partial:
                line, self._partial = self._partial.split("\n", 1)
                self._feed_line(line)
                if not self._noise(line):
                    clean.append(line + "\n")
            if clean:
                self._append("".join(clean))
        with self.lock:
            if not self.destroyed:
                self.lost = True
            for rec in self.pending.values():
                rec["event"].set()
        try:
            if self._lf:
                self._lf.close()
        except OSError:
            pass

    def check_lost(self):
        if self.destroyed:
            return False
        if self.proc.poll() is not None:
            self.lost = True
        return self.lost

    def inject(self, cmd, timeout=30, wait=False):
        """只接受单条短 shell 命令；禁止 heredoc / 大块脚本 / 续行。"""
        if not isinstance(cmd, str) or not cmd.strip():
            return None, "field 'shell' must be a non-empty single-line string"
        if "\n" in cmd or "\r" in cmd or len(cmd) > 1024 or FORBIDDEN_INJECT.search(cmd):
            return None, ("inject 仅允许单条短命令（<=1024 字符、无换行、无 heredoc/续行）；"
                          "文件读写请走 agent 内置文件接口")
        tag = uuid.uuid4().hex[:10]
        rec = {"injectId": tag, "shell": cmd, "exitCode": None,
               "startedAt": time.time(), "finishedAt": None,
               "event": threading.Event(), "timeout": timeout}
        with self.lock:
            self.pending[tag] = rec
            self.last_activity = time.time()
        line = cmd + "\nprintf '\\n__LR_PTY_%s_RC_%%s\\n' \"$?\"\n" % tag
        if not self._write(line):
            return None, "PTY 写入失败，会话可能已被系统回收"
        if wait:
            rec["event"].wait(timeout=max(1, float(timeout)))
        return rec, None

    def view(self, tail=200, include_log=True):
        self.check_lost()
        with self.lock:
            content = "".join(list(self.lines)[-max(1, int(tail)):]) if include_log else ""
        a = advise(["session_lost"] if self.lost else [], None)
        return {
            "ok": True, "sessionId": self.sid, "pid": self.pid, "pgid": self.pgid,
            "running": not self.destroyed and not self.lost,
            "lost": self.lost, "destroyed": self.destroyed,
            "destroyReason": self.destroy_reason,
            "detachedAt": self.detached_at,
            "createdAt": self.created_at,
            "idleSeconds": int(time.time() - self.last_activity),
            "idleTimeout": self.idle_timeout,
            "logFile": self.log_file, "logSize": self.log_size, "logMaxSize": self.log_max_size,
            "logTail": content,
            "groupAlive": _group_alive(self.pgid),
            "adviseText": ("会话进程已被系统回收（可能是 Android OOM / phantom-process-killer），"
                           "本方案只能标记会话丢失，无法阻止；请重新 create 并复核任务状态"
                           if self.lost else a["adviseText"]),
            "unsolved": UNSOLVED, "decision": "user",
        }

    def destroy(self, reason="user"):
        if self.destroyed:
            return self.view(include_log=False)
        self.destroyed = True
        self.destroy_reason = reason
        try:
            os.killpg(self.pgid, signal.SIGTERM)
        except OSError as e:
            if e.errno != errno.ESRCH:
                pass
        deadline = time.time() + 2
        while time.time() < deadline and _group_alive(self.pgid):
            time.sleep(0.1)
        if _group_alive(self.pgid):
            try:
                os.killpg(self.pgid, signal.SIGKILL)
            except OSError:
                pass
        try:
            self.proc.wait(timeout=2)
        except Exception:  # noqa: BLE001
            pass
        try:
            os.close(self.master)
        except OSError:
            pass
        return self.view(include_log=False)


class PersistentPTYManager:
    def __init__(self):
        self.sessions = {}
        self.lock = threading.RLock()
        self.reaper = threading.Thread(target=self._reap_loop, daemon=True, name="pty-reaper")
        self.reaper.start()

    def _reap_loop(self):
        while True:
            time.sleep(5)
            with self.lock:
                items = list(self.sessions.items())
            for sid, s in items:
                if s.destroyed:
                    continue
                s.check_lost()
                if time.time() - s.last_activity > s.idle_timeout:
                    s.destroy("idle_timeout")

    def create(self, sid=None, idle_timeout=PTY_IDLE_TIMEOUT,
               log_max_size=PTY_LOG_MAX_SIZE, cwd="/root"):
        sid = sid or ("pty-" + uuid.uuid4().hex[:12])
        if not re.match(r"^[A-Za-z0-9_.-]{1,64}$", sid):
            return None, "invalid sessionId"
        with self.lock:
            old = self.sessions.get(sid)
            if old and not old.destroyed and not old.lost:
                return old, None
        s = PersistentPTYSession(sid, idle_timeout, log_max_size, cwd)
        with self.lock:
            self.sessions[sid] = s
        return s, None

    def get(self, sid):
        with self.lock:
            return self.sessions.get(sid)

    def list(self):
        with self.lock:
            return [s.view(include_log=False) for s in self.sessions.values()]


PTY = PersistentPTYManager()


# ---------------------------------------------------------------------------
# 模块 2：StepOrchestrator 分步任务编排器
# ---------------------------------------------------------------------------
class Orchestration:
    def __init__(self, oid, session_id, steps, mode="task"):
        self.oid = oid
        self.session_id = session_id
        self.mode = mode if mode in ("pty", "task") else "task"
        self.steps = steps
        self.results = []
        self.status = "created"
        self.current_step = None
        self.next_step = 1
        self.stopped_at = None
        self.stop_reason = None
        self.created_at = time.time()
        self.started_at = None
        self.finished_at = None
        self.state_flags = []
        self.short_summary = ""
        self.advise_text = ""
        self.stop_event = threading.Event()
        self.confirm_event = threading.Event()
        self.lock = threading.RLock()
        self.thread = None
        self.owns_session = False

    def _shell_step(self, step, timeout):
        """编排器自建执行器：不复用、不修改 /api/exec 旧执行逻辑。"""
        cmd = step["shell"]
        started = time.time()
        p = subprocess.Popen(["/bin/bash", "-lc", cmd], stdout=subprocess.PIPE,
                             stderr=subprocess.PIPE, stdin=subprocess.DEVNULL,
                             start_new_session=True)
        timed_out = False
        try:
            out, err = p.communicate(timeout=timeout)
            rc = p.returncode
        except subprocess.TimeoutExpired:
            timed_out = True
            try:
                os.killpg(p.pid, signal.SIGTERM)
            except OSError:
                pass
            try:
                out, err = p.communicate(timeout=1)
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(p.pid, signal.SIGKILL)
                except OSError:
                    pass
                out, err = p.communicate()
            rc = 124
        err_text = err.decode("utf-8", "replace") if isinstance(err, bytes) else str(err or "")
        return {
            "exitCode": rc,
            "stdout": out.decode("utf-8", "replace")[-65536:],
            "stderr": err_text[-65536:],
            "durationMs": int((time.time() - started) * 1000),
            "timeout": timed_out,
            "errorClass": "timeout_cancelled" if timed_out else translate_exit_code(rc, cmd, err_text),
        }

    def _pty_step(self, step, timeout):
        s = PTY.get(self.session_id)
        if not s or s.destroyed or s.lost:
            return {"exitCode": 1, "stdout": "", "stderr": "PTY 会话不存在或已丢失\n",
                    "durationMs": 0, "timeout": False, "errorClass": "session_lost"}
        rec, err = s.inject(step["shell"], timeout=timeout, wait=True)
        if err:
            return {"exitCode": 2, "stdout": "", "stderr": err + "\n",
                    "durationMs": 0, "timeout": False, "errorClass": "protocol_error"}
        if rec["exitCode"] is None:
            return {"exitCode": 124, "stdout": "", "stderr": "未在限定时间内收到命令完成标记\n",
                    "durationMs": int(timeout * 1000), "timeout": True,
                    "errorClass": "timeout_cancelled",
                    "note": "PTY 进程生命周期独立于 HTTP；命令可能仍在后台运行，请勿盲目重跑"}
        return {"exitCode": rec["exitCode"],
                "stdout": s.view(tail=80)["logTail"][-65536:], "stderr": "",
                "durationMs": int(((rec["finishedAt"] or time.time()) - rec["startedAt"]) * 1000),
                "timeout": False, "errorClass": translate_exit_code(rec["exitCode"], step["shell"], "")}

    def _run(self):
        with self.lock:
            self.status = "running"
            self.started_at = time.time()
        for idx, step in enumerate(self.steps, 1):
            if self.stop_event.is_set():
                break
            with self.lock:
                self.current_step = idx
            if step.get("requireUserConfirm"):
                with self.lock:
                    self.status = "awaiting_confirm"
                self.confirm_event.clear()
                while not self.confirm_event.wait(0.2):
                    if self.stop_event.is_set():
                        break
                if self.stop_event.is_set():
                    break
                with self.lock:
                    self.status = "running"
            r = (self._pty_step(step, step.get("timeout", 30)) if self.mode == "pty"
                 else self._shell_step(step, step.get("timeout", 30)))
            if step.get("type") == "inspect":
                r = {"exitCode": 0, "stdout": "", "stderr": "", "durationMs": 0,
                     "timeout": False, "errorClass": "success"}
            ins = inspect(exit_code=r["exitCode"], command=step.get("shell"),
                          stderr=r.get("stderr") or "")
            flags = list(ins["stateFlags"])
            if r["errorClass"] not in flags and r["errorClass"]:
                flags.append(r["errorClass"])
            ad = advise(flags, r["exitCode"], step.get("shell"))
            with self.lock:
                self.state_flags = flags
                self.short_summary = ins["shortSummary"]
                self.advise_text = ad["adviseText"]
                self.results.append({
                    "stepNo": idx, "title": step["title"], "description": step.get("description", ""),
                    "type": step["type"], "shell": step.get("shell", ""),
                    "requireUserConfirm": bool(step.get("requireUserConfirm")),
                    "exitCode": r["exitCode"], "errorClass": r["errorClass"],
                    "durationMs": r["durationMs"], "timeout": r["timeout"],
                    "shortSummary": ins["shortSummary"], "stateFlags": flags,
                    "adviseText": ad["adviseText"], "severity": ad["severity"],
                    "recovery": ad["recovery"],
                    "nextStep": idx + 1 if idx < len(self.steps) else None,
                    "stdout": r["stdout"], "stderr": r["stderr"],
                })
                self.next_step = idx + 1
            fatal = (r["errorClass"] not in BENIGN_CLASSES and r["exitCode"] != 0) or \
                    "dpkg_interrupted" in flags or "dpkg_half_configured" in flags
            if fatal:
                with self.lock:
                    self.status = "stopped"
                    self.stopped_at = idx
                    self.stop_reason = ("第 %d 步失败（%s，退出码 %s）；或检测到 dpkg 半配置，"
                                        "编排立即停止，不继续安装/编译" %
                                        (idx, r["errorClass"], r["exitCode"]))
                    self.advise_text = ad["adviseText"]
                    self.finished_at = time.time()
                return
        with self.lock:
            self.status = "stopped" if self.stop_event.is_set() else "completed"
            self.stop_reason = self.stop_reason or ("用户停止" if self.stop_event.is_set() else None)
            self.finished_at = time.time()
            self.current_step = None
            self.next_step = len(self.results) + 1

    def start(self):
        with self.lock:
            if self.status != "created":
                return False
            self.status = "starting"
        self.thread = threading.Thread(target=self._run, daemon=True, name="orch-" + self.oid[:8])
        self.thread.start()
        return True

    def confirm(self, step_no):
        with self.lock:
            if self.status != "awaiting_confirm" or self.current_step != step_no:
                return False
        self.confirm_event.set()
        return True

    def stop(self, destroy_session=True):
        self.stop_event.set()
        self.confirm_event.set()
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=3)
        s = PTY.get(self.session_id) if self.session_id else None
        destroyed = None
        if destroy_session and s and self.owns_session:
            destroyed = s.destroy("orchestrator-stop")
        with self.lock:
            if self.status not in ("completed", "stopped"):
                self.status = "stopped"
                self.stop_reason = "用户停止编排"
            self.finished_at = time.time()
        return destroyed

    def view(self):
        with self.lock:
            return _with_unsolved({
                "ok": True, "orchestratorId": self.oid, "sessionId": self.session_id,
                "mode": self.mode, "status": self.status,
                "currentStep": self.current_step, "nextStep": self.next_step,
                "totalSteps": len(self.steps), "stoppedAt": self.stopped_at,
                "stopReason": self.stop_reason,
                "startedAt": self.started_at, "finishedAt": self.finished_at,
                "stateFlags": self.state_flags,
                "shortSummary": self.short_summary,
                "adviseText": self.advise_text,
                "results": list(self.results),
                "risks": RISKS,
            })


ORCH = {}


def _validate_steps(raw):
    if not isinstance(raw, list) or not raw or len(raw) > 50:
        return None, "field 'steps' must be a non-empty array (<=50)"
    out = []
    for i, s in enumerate(raw, 1):
        if not isinstance(s, dict):
            return None, "steps[%d] must be object" % i
        typ = s.get("type") or "exec"
        if typ not in ("check", "exec", "inspect"):
            return None, "steps[%d].type must be check/exec/inspect" % i
        shell = s.get("shell", "")
        if typ != "inspect":
            if not isinstance(shell, str) or not shell.strip():
                return None, "steps[%d].shell required" % i
            if "\n" in shell or "\r" in shell or len(shell) > 1024 or FORBIDDEN_INJECT.search(shell):
                return None, ("steps[%d].shell 仅允许单条短命令（<=1024、无换行、无 heredoc）" % i)
        out.append({
            "stepNo": int(s.get("stepNo") or i),
            "title": str(s.get("title") or ("步骤 %d" % i))[:120],
            "description": str(s.get("description") or "")[:500],
            "type": typ, "shell": shell,
            "requireUserConfirm": bool(s.get("requireUserConfirm")),
            "timeout": max(1, min(int(s.get("timeout") or 30), 3600)),
        })
    return out, None


# ---------------------------------------------------------------------------
# 路由分发（供 agent 的两处新增挂载点调用）
# ---------------------------------------------------------------------------
def _json(handler, obj, code=200):
    handler._json(obj, code)


def _disabled(handler):
    _json(handler, _with_unsolved({
        "ok": False, "error": "capability_disabled",
        "errorClass": "capability_disabled",
        "adviseText": "新能力默认关闭，完全使用原有逻辑。开启前请阅读风险与无法解决的问题清单，由使用者决策。",
        "capabilities": capabilities_payload(),
    }), 503)


_PROFILE_MODULE = None


def _profile_module():
    """动态加载同目录的 linren_profile.py；缺失时旧接口行为完全不变。"""
    global _PROFILE_MODULE
    if _PROFILE_MODULE is None:
        import importlib.util
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "linren_profile.py")
        if not os.path.isfile(p):
            return None
        spec = importlib.util.spec_from_file_location("linren_profile", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _PROFILE_MODULE = mod
    return _PROFILE_MODULE


def _profile_dispatch(handler, method, path, qs, body=None):
    if not (path == "/api/profile" or path.startswith("/api/profile/")):
        return False
    mod = _profile_module()
    if mod is None:
        _json(handler, {"ok": False, "error": "profile module missing"}, 503)
        return True
    return mod.dispatch(handler, method, path, qs, body)





def _workspace_dispatch(handler, method, path, qs, body=None):
    if not (path == "/api/workspace" or path.startswith("/api/workspace/") or path == "/api/ai-services" or path.startswith("/api/ai-services")):
        return False
    try:
        import importlib.util, os
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "linren_workspace.py")
        if not os.path.isfile(p):
            return False
        spec = importlib.util.spec_from_file_location("linren_workspace", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.dispatch(handler, method, path, qs, body)
    except Exception as e:
        try:
            _json(handler, {"ok": False, "error": "workspace: %s" % e}, 500)
            return True
        except Exception:
            return False

def _runtime_ops_dispatch(handler, method, path, qs, body=None):
    if not (path == "/api/runtime" or path.startswith("/api/runtime/")):
        return False
    try:
        import importlib.util, os
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "linren_runtime_ops.py")
        if not os.path.isfile(p):
            return False
        spec = importlib.util.spec_from_file_location("linren_runtime_ops", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.dispatch(handler, method, path, qs, body)
    except Exception as e:
        try:
            _json(handler, {"ok": False, "error": "runtime ops: %s" % e}, 500)
            return True
        except Exception:
            return False

def _toolkits_dispatch(handler, method, path, qs, body=None):
    """AI 工程工具包冷归档（/api/toolkits*）：超过 12 小时未使用自动打包成 zip 并备注工程名。"""
    if not (path == "/api/toolkits" or path.startswith("/api/toolkits/")):
        return False
    try:
        import importlib.util, os
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "linren_toolkits.py")
        if not os.path.isfile(p):
            return False
        spec = importlib.util.spec_from_file_location("linren_toolkits", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.dispatch(handler, method, path, qs, body)
    except Exception as e:  # noqa: BLE001
        try:
            _json(handler, {"ok": False, "error": "toolkits: %s" % e}, 500)
            return True
        except Exception:
            return False


def _plugin_mgr_dispatch(handler, method, path, qs, body=None):
    """插件管理系统（可选模块，缺失时静默跳过）。"""
    if not (path == "/api/plugins" or path.startswith("/api/plugins/")):
        return False
    try:
        import importlib.util, os
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "linren_plugin_manager.py")
        if not os.path.isfile(p):
            return False
        spec = importlib.util.spec_from_file_location("linren_plugin_manager", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod.dispatch(handler, method, path, qs, body)
    except Exception as e:
        try:
            _json(handler, {"ok": False, "error": "plugin manager: %s" % e}, 500)
            return True
        except Exception:
            return False



def _storage_dispatch(handler, method, path, qs, body=None):
    """存储治理（/api/storage/*）：占用报表与可解释清理，供设置页与 AI 调用。"""
    if not (path == "/api/storage" or path.startswith("/api/storage/")):
        return False
    try:
        import importlib.util, os
        p = os.path.join(os.path.dirname(os.path.abspath(__file__)), "linren_storage.py")
        if not os.path.isfile(p):
            _json(handler, {"ok": False, "error": "storage module missing"}, 503)
            return True
        spec = importlib.util.spec_from_file_location("linren_storage", p)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        if not handler._authorized(body if isinstance(body, dict) else None):
            _json(handler, {"ok": False, "error": "unauthorized"}, 401)
            return True
        if path == "/api/storage/report" and method == "GET":
            _json(handler, mod.report())
            return True
        if path == "/api/storage/cleanup" and method == "POST":
            b = body if isinstance(body, dict) else {}
            _json(handler, mod.cleanup(dry_run=bool(b.get("dryRun")), aggressive=bool(b.get("aggressive"))))
            return True
        _json(handler, {"ok": False, "error": "unknown storage path"}, 404)
        return True
    except Exception as e:  # noqa: BLE001
        try:
            _json(handler, {"ok": False, "error": "storage: %s" % e}, 500)
            return True
        except Exception:
            return False


def dispatch(handler, method, path, qs, body=None):
    """返回 True 表示该请求已由新增模块处理；False 表示交回原有分发逻辑。"""
    body = body if isinstance(body, dict) else {}
    if _profile_dispatch(handler, method, path, qs, body):
        return True
    if _plugin_mgr_dispatch(handler, method, path, qs, body):
        return True
    if _runtime_ops_dispatch(handler, method, path, qs, body):
        return True
    if _toolkits_dispatch(handler, method, path, qs, body):
        return True
    if _storage_dispatch(handler, method, path, qs, body):
        return True
    if _workspace_dispatch(handler, method, path, qs, body):
        return True
    # R15：/v1/chat/completions 的上下文统一交给 linren-agent.py → ContextBuilder；
    # 旧「进场画像整段注入第一条 system」已删除，不再在扩展层拦截拼装。
    if path == "/api/capabilities":
        if method == "GET":
            _json(handler, capabilities_payload())
            return True
        if not handler._authorized(body):
            _json(handler, {"ok": False, "error": "unauthorized"}, 401)
            return True
        ok, err = set_capabilities(bool(body.get("enabled")), bool(body.get("ackRisks")))
        if not ok:
            _json(handler, _with_unsolved({"ok": False, "error": err,
                                           "capabilities": capabilities_payload()}), 409)
        else:
            _json(handler, capabilities_payload())
        return True

    if dispatch_session_stop(handler, method, path, qs, body):  # v1.0.17 新增（独立于能力开关）
        return True

    is_new = (path.startswith("/api/pty/") or path.startswith("/api/orchestrator/") or
              path == "/api/state/inspect")
    if not is_new:
        return False
    with CAP_LOCK:
        enabled = CAPABILITIES_ENABLED
    if not enabled:
        _disabled(handler)
        return True
    if not handler._authorized(body):
        _json(handler, {"ok": False, "error": "unauthorized"}, 401)
        return True

    # ---- StateInspector / FailureAdvisor ----
    if path == "/api/state/inspect":
        ec = (qs.get("exitCode") or [None])[0]
        cmd = (qs.get("command") or [None])[0]
        err = (qs.get("stderr") or [None])[0]
        _json(handler, inspect(exit_code=ec, command=cmd, stderr=err))
        return True

    parts = [p for p in path.split("/") if p]

    # ---- PersistentPTYManager ----
    if len(parts) >= 2 and parts[1] == "pty":
        if len(parts) == 3 and parts[2] == "create" and method == "POST":
            sid = str(body.get("sessionId") or "")
            s, err = PTY.create(sid or None, body.get("idleTimeout", PTY_IDLE_TIMEOUT),
                                body.get("logMaxSize", PTY_LOG_MAX_SIZE),
                                str(body.get("cwd") or "/root"))
            if err:
                _json(handler, {"ok": False, "error": err, "errorClass": "protocol_error"}, 400)
            else:
                _json(handler, _with_unsolved({"ok": True, "created": True, **s.view(include_log=False),
                                               "adviseText": "持久 PTY 已创建；进程生命周期独立于 HTTP，"
                                                             "但 Android 系统仍可能杀死它（只能标记 lost）。"}), 201)
            return True
        if len(parts) == 4:
            sid, action = parts[2], parts[3]
            s = PTY.get(sid)
            if not s:
                _json(handler, {"ok": False, "error": "session not found"}, 404)
                return True
            if action == "attach" and method == "GET":
                tail = int((qs.get("tail") or ["200"])[0])
                _json(handler, s.view(tail=min(max(1, tail), 5000)))
                return True
            if action == "detach" and method == "POST":
                s.detached_at = time.time()
                _json(handler, _with_unsolved({"ok": True, "detached": sid,
                                               "adviseText": "仅断开客户端连接，PTY 进程继续运行；"
                                                             "退出 UI 页面不会终止后台任务。"}))
                return True
            if action == "destroy" and method == "POST":
                v = s.destroy("user")
                _json(handler, _with_unsolved({"ok": True, "destroyed": sid, "session": v,
                                               "groupCleanup": not bool(v["groupAlive"]),
                                               "adviseText": "已按进程组 TERM→KILL 清理，"
                                                             "groupAlive 为空表示无孤儿进程。"}))
                return True
            if action == "inject" and method == "POST":
                rec, err = s.inject(str(body.get("shell") or ""),
                                    timeout=max(1, min(int(body.get("timeout") or 30), 3600)),
                                    wait=bool(body.get("wait")))
                if err:
                    _json(handler, {"ok": False, "error": err, "errorClass": "protocol_error"}, 400)
                else:
                    _json(handler, _with_unsolved({
                        "ok": True, "sessionId": sid, "injectId": rec["injectId"],
                        "shell": rec["shell"], "exitCode": rec["exitCode"],
                        "completed": rec["exitCode"] is not None,
                        "adviseText": ("命令已注入并在后台运行；可断开页面后用 attach 读取完整日志。"
                                       if rec["exitCode"] is None else "命令已返回完成标记。"),
                    }), 202 if rec["exitCode"] is None else 200)
                return True
        _json(handler, {"ok": False, "error": "unknown pty endpoint"}, 404)
        return True

    # ---- StepOrchestrator ----
    if len(parts) >= 2 and parts[1] == "orchestrator":
        if len(parts) == 3 and parts[2] == "create" and method == "POST":
            steps, err = _validate_steps(body.get("steps"))
            if err:
                _json(handler, {"ok": False, "error": err, "errorClass": "protocol_error"}, 400)
                return True
            oid = str(body.get("orchestratorId") or ("orch-" + uuid.uuid4().hex[:10]))
            if not re.match(r"^[A-Za-z0-9_.-]{1,64}$", oid) or oid in ORCH:
                _json(handler, {"ok": False, "error": "invalid or duplicate orchestratorId"}, 409)
                return True
            sid = str(body.get("sessionId") or "")
            mode = str(body.get("mode") or "task")
            if mode == "pty" and (not sid or not PTY.get(sid)):
                _json(handler, {"ok": False, "error": "mode=pty 需先创建并传入有效 sessionId"}, 409)
                return True
            o = Orchestration(oid, sid, steps, mode)
            ORCH[oid] = o
            _json(handler, _with_unsolved({"ok": True, "created": True, "orchestration": o.view()}), 201)
            return True
        if len(parts) >= 4:
            oid, action = parts[2], parts[3]
            o = ORCH.get(oid)
            if not o:
                _json(handler, {"ok": False, "error": "orchestration not found"}, 404)
                return True
            if action == "start" and method == "POST":
                ok = o.start()
                _json(handler, {"ok": ok, "orchestration": o.view()} if ok else
                      {"ok": False, "error": "already started", "orchestration": o.view()},
                      200 if ok else 409)
                return True
            if action == "confirm-step" and method == "POST":
                try:
                    no = int(body.get("stepNo") or o.current_step)
                except (TypeError, ValueError):
                    no = -1
                ok = o.confirm(no)
                _json(handler, {"ok": ok, "confirmedStep": no if ok else None,
                                "orchestration": o.view()} if ok else
                      {"ok": False, "error": "not awaiting confirm for this step",
                       "orchestration": o.view()}, 200 if ok else 409)
                return True
            if action == "status" and method == "GET":
                _json(handler, o.view())
                return True
            if action == "stop" and method == "POST":
                destroyed = o.stop(destroy_session=body.get("destroySession", True))
                _json(handler, _with_unsolved({"ok": True, "stopped": oid,
                                               "sessionDestroyed": bool(destroyed),
                                               "orchestration": o.view()}))
                return True
        _json(handler, {"ok": False, "error": "unknown orchestrator endpoint"}, 404)
        return True
    return False


# ---------------------------------------------------------------------------
# v1.0.17 新增：会话资源治理（引用计数）与停止状态确认
# 独立于实验能力开关；不修改 /api/exec、/api/cancel、/api/tasks 任何旧逻辑。
# ---------------------------------------------------------------------------
SESSIONS = {}
SHARED_REFS = {
    "sharedPlugins": 0,
    "mcpServices": 0,
    "huskGuest": 0,
    "apiKeyConfig": 0,
}
SESSION_LOCK = threading.RLock()


def _host():
    """取回主 agent 模块（以脚本方式启动时为 __main__）。"""
    m = sys.modules.get("__main__")
    return m if m is not None and hasattr(m, "TASK_RECORDS") else None


def _session_view(sid, rec):
    return {
        "sessionId": sid,
        "createdAt": rec["createdAt"],
        "ptyId": rec.get("ptyId"),
        "privatePlugins": list(rec.get("privatePlugins", [])),
        "queuedCommands": len(rec.get("queuedCommands", [])),
        "aiTasks": len(rec.get("aiTasks", [])),
        "privateLogBytes": rec.get("privateLogBytes", 0),
    }


def register_session(sid):
    sid = str(sid or "")
    if not re.match(r"^[A-Za-z0-9_.-]{1,64}$", sid):
        return None, "invalid sessionId"
    with SESSION_LOCK:
        if sid in SESSIONS:
            return _session_view(sid, SESSIONS[sid]), None
        SESSIONS[sid] = {
            "createdAt": time.time(), "ptyId": None,
            "privatePlugins": [], "queuedCommands": [], "aiTasks": [],
            "privateLogBytes": 0,
        }
        for k in SHARED_REFS:
            SHARED_REFS[k] += 1
        mod = _profile_module()
        if mod:
            try:
                mod.ensure_entry_context(sid)
            except Exception:  # noqa: BLE001
                pass
        return _session_view(sid, SESSIONS[sid]), None


def sessions_payload():
    with SESSION_LOCK:
        return {
            "ok": True,
            "sessions": [_session_view(s, r) for s, r in SESSIONS.items()],
            "sharedRefs": dict(SHARED_REFS),
            "sharedPluginRefs": SHARED_REFS["sharedPlugins"],
            "adviseText": "共享插件/MCP/Husk-guest/API 密钥配置使用引用计数；计数不为 0 时不销毁共享组件。",
        }


def delete_session(sid):
    sid = str(sid or "")
    destroyed = {
        "ptyProcess": False, "queuedCommands": 0, "aiTasks": 0,
        "privateLogs": False, "privatePlugins": 0, "tasks": [],
    }
    with SESSION_LOCK:
        rec = SESSIONS.pop(sid, None)
        registered = rec is not None
        if registered:
            for k in SHARED_REFS:
                SHARED_REFS[k] = max(0, SHARED_REFS[k] - 1)
        refs = dict(SHARED_REFS)
    # 1) 私有 PTY 进程（含完整进程组）
    s = PTY.get(sid)
    if s and not s.destroyed:
        try:
            s.destroy("session_delete")
            destroyed["ptyProcess"] = True
        except Exception:  # noqa: BLE001
            pass
    # 2) 排队命令 / AI 任务 / 私有插件实例 / 私有日志（内存态，agent 重启不恢复）
    if rec:
        destroyed["queuedCommands"] = len(rec.get("queuedCommands", []))
        destroyed["aiTasks"] = len(rec.get("aiTasks", []))
        destroyed["privatePlugins"] = len(rec.get("privatePlugins", []))
        destroyed["privateLogs"] = True
    # 3) 该会话绑定的后台/前台任务：走主 agent 既有 cancel_task（进程组 TERM→KILL）
    host = _host()
    if host:
        try:
            for tid, t in list(host.TASK_RECORDS.items()):
                if t.get("sessionId") == sid and t.get("status") == "running":
                    host.cancel_task(tid, reason="user")
                    destroyed["tasks"].append(tid)
        except Exception:  # noqa: BLE001
            pass
    released = registered and all(v == 0 for v in refs.values())
    return {
        "ok": True, "deleted": sid, "registered": registered,
        "destroyedPrivate": destroyed,
        "sharedPluginRefs": refs["sharedPlugins"],
        "sharedRefs": refs,
        "sharedReleased": released,
        "adviseText": ("所有会话已关闭，共享组件引用计数归零，可释放共享组件（不自动终止 Husk-guest）。"
                       if released else
                       "仅销毁本会话私有资源；共享插件/MCP/Husk-guest/API 密钥配置引用计数 -1，"
                       "计数不为 0，共享组件不会被销毁，其他会话不受影响。"),
    }


def _group_alive_for(rec):
    pgid = (rec or {}).get("pgid")
    return _group_alive(pgid) if pgid else []


def stop_status(task_id=None):
    host = _host()
    rec = None
    if host:
        rec = host.TASK_RECORDS.get(task_id) if task_id else None
        if rec is None and task_id is None:
            rec = next((r for r in list(host.TASK_RECORDS.values())
                        if r.get("status") == "running"), None)
    in_tasks = bool(host and task_id and task_id in host.TASKS)
    running = bool(rec and rec.get("status") == "running")
    pgid = (rec or {}).get("pgid")
    if pgid is None and host and task_id:
        pgid = host.TASKS.get(task_id)   # 前台 SSE 任务只有 pid/pgid，没有 TASK_RECORDS
    alive = _group_alive(pgid) if pgid else []
    confirmed = not running and not in_tasks and not alive
    return {
        "ok": True, "taskId": task_id, "confirmedStopped": confirmed,
        "taskStatus": (rec or {}).get("status"),
        "cancelState": "stopping" if (running or in_tasks or alive) else "idle",
        "groupAlive": alive, "inTaskTable": in_tasks,
        "adviseText": ("后端确认已停止：任务表无记录、进程组无存活进程。"
                       if confirmed else "停止中：仍存在运行任务或存活进程组，需等待后端确认。"),
    }


def force_stop(task_id=None):
    host = _host()
    if host:
        try:
            host.cancel_task(task_id, reason="user")
        except Exception:  # noqa: BLE001
            pass
    deadline = time.time() + 2.0
    st = stop_status(task_id)
    while time.time() < deadline and not st["confirmedStopped"]:
        time.sleep(0.2)
        st = stop_status(task_id)
    return {
        "ok": True, "taskId": task_id,
        "confirmedStopped": st["confirmedStopped"],
        "forceFailed": not st["confirmedStopped"],
        "groupAlive": st["groupAlive"],
        "sharedPluginRefs": SHARED_REFS["sharedPlugins"],
        "adviseText": ("后端确认已停止。" if st["confirmedStopped"]
                       else "强制终止失败：仍有存活进程组，请稍后重试或检查 guest 状态。"),
    }


def dispatch_session_stop(handler, method, path, qs, body):
    """v1.0.17 新增路由；返回 False 表示交给 1.0.16 的扩展路由继续判断。"""
    is_sessions = path == "/api/sessions" or path.startswith("/api/sessions/")
    is_stop = path == "/api/stop/status" or path == "/api/stop/force"
    if not (is_sessions or is_stop):
        return False
    if not handler._authorized(body):
        _json(handler, {"ok": False, "error": "unauthorized"}, 401)
        return True
    parts = [p for p in path.split("/") if p]

    if path == "/api/sessions" and method == "GET":
        _json(handler, sessions_payload())
        return True
    if path == "/api/sessions/create" and method == "POST":
        view, err = register_session(body.get("sessionId"))
        if err:
            _json(handler, {"ok": False, "error": err, "errorClass": "protocol_error"}, 400)
        else:
            _json(handler, {"ok": True, "created": True, "session": view,
                            "sharedPluginRefs": SHARED_REFS["sharedPlugins"],
                            "sharedRefs": dict(SHARED_REFS)}, 201)
        return True
    if len(parts) == 4 and parts[1] == "sessions" and parts[3] == "delete" and method == "POST":
        res = delete_session(parts[2])
        # 同步清理该会话的工作区分区（文件/历史/预览/记忆/删除日志/任务快照）
        try:
            import importlib.util, os
            wp = os.path.join(os.path.dirname(os.path.abspath(__file__)), "linren_workspace.py")
            if os.path.isfile(wp):
                spec = importlib.util.spec_from_file_location("linren_workspace_purge", wp)
                wmod = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(wmod)
                purged = wmod.purge_session(str(parts[2] or ""))
                res["workspacePurged"] = bool(purged.get("ok"))
                res["freedBytes"] = int(purged.get("freedBytes") or 0)
        except Exception as exc:  # noqa: BLE001
            res["workspacePurgeError"] = str(exc)[:160]
        _json(handler, res)
        return True
    if path == "/api/stop/status" and method == "GET":
        _json(handler, stop_status((qs.get("taskId") or [None])[0]))
        return True
    if path == "/api/stop/force" and method == "POST":
        _json(handler, force_stop(body.get("taskId")))
        return True
    _json(handler, {"ok": False, "error": "unknown session/stop endpoint",
                    "errorClass": "protocol_error"}, 404)
    return True
