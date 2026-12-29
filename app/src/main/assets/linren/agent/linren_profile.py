#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
linren_profile.py - LinRen 真实系统画像、后端编号注册表、判定与动作、任务跟踪。

部署位置：Husk guest 内与 linren-agent.py 同目录（/usr/local/bin/linren_profile.py）。
由 linren_extensions.dispatch() 动态加载；不改动 linren-agent.py 任何既有接口。

全部数值来自真实系统接口或主 agent 的真实运行时状态；
读不到时 value=None 且 status="unavailable"，绝不填默认值、估算值或 mock。
"""
import base64
import glob
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
import unicodedata
import urllib.parse
import uuid
from pathlib import Path

LOCK = threading.RLock()
SCHEMA = "linren.profile/1"
PROFILE_DIR = Path(os.environ.get("HUSK_LINREN_PROFILE_DIR", "/root/.linren/profile"))
STATE_FILE = PROFILE_DIR / "state.json"
EVENT_DIR = PROFILE_DIR / "events"
CHECKPOINT_DIR = PROFILE_DIR / "checkpoints"
FILE_DIR = PROFILE_DIR / "files"
FILE_MAX_BYTES = 50 * 1024 * 1024
FILE_MAX_COUNT = 200
# 进场画像里给 AI 的文件内容片段上限（只放文本；超出截断，完整内容仍可用终端读取）
FILE_CONTEXT_MAX_TOTAL = 6000
FILE_CONTEXT_MAX_FILE = 1200
SAMPLE_INTERVAL = float(os.environ.get("HUSK_LINREN_SAMPLE_INTERVAL", "3.0"))  # 采样周期 2-5 秒
SAMPLE_WINDOW = 40             # 40 * 3s = 120s 趋势窗口，只留最近若干点
HIGH_PRESSURE_SECONDS = float(os.environ.get("HUSK_LINREN_PRESSURE_SECONDS", "120.0"))
HIGH_RATIO = float(os.environ.get("HUSK_LINREN_HIGH_RATIO", "0.90"))
EVENT_LOG_LIMIT = 500         # 事件日志轮转上限
PENDING_TTL = float(os.environ.get("HUSK_LINREN_PENDING_TTL", "20.0"))
CPU_LAST = {}          # 真实 CPU 使用率两次采样差
SW_LAST = {}           # 上次自愈动作时间（冷却）
TRACKED = {}           # taskId -> 进度跟踪记录（第 6 步使用）
SAMPLES = {}           # sessionId -> 真实趋势样本窗口
ENTRY_CONTEXT = {}     # sessionId -> 进场序列化画像
TASK_STATES = {}       # (sessionId, taskId) -> running/paused/resumed/failed/killed
PENDING = {}           # sessionId -> 等待用户的临界提示（带继续按钮）

# ---------------------------------------------------------------------------
# 公共工具：所有字段统一经 _field 包装，强制声明来源接口与更新时机
# ---------------------------------------------------------------------------

def _host():
    m = sys.modules.get("__main__")
    return m if m is not None and hasattr(m, "TASK_RECORDS") else None


def _guest_root():
    host = _host()
    if host and getattr(host, "ARGS", None) and host.ARGS.rootfs:
        return str(host.ARGS.rootfs)
    return "/"


def _field(value, source, update_timing, status="ok", reason=None, unit=None, extra=None):
    if value is None and status == "ok":
        status = "unavailable"
    rec = {
        "value": value,
        "status": status,
        "source": source,
        "updateTiming": update_timing,
        "updatedAt": round(time.time(), 3),
    }
    if reason:
        rec["reason"] = reason
    if unit:
        rec["unit"] = unit
    if extra:
        rec.update(extra)
    return rec


def _unavailable(source, update_timing, reason):
    return _field(None, source, update_timing, "unavailable", reason)


def _read(path, limit=262144):
    """读取真实接口文本；不存在/不可读返回 None；存在但空返回 ''。"""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            return fh.read(limit)
    except OSError:
        return None


def _kv(text):
    out = {}
    for line in (text or "").splitlines():
        if ":" not in line:
            continue
        k, v = line.split(":", 1)
        out[k.strip()] = v.strip()
    return out


def _parse_cpu_list(text):
    if not text:
        return None
    ids = []
    for part in text.strip().split(","):
        if "-" in part:
            a, b = part.split("-", 1)
            try:
                ids.extend(range(int(a), int(b) + 1))
            except ValueError:
                return None
        else:
            try:
                ids.append(int(part))
            except ValueError:
                return None
    return ids or None


def _proc_status(pid):
    text = _read("/proc/%d/status" % int(pid))
    return _kv(text) if text is not None else None


def _statvfs(path):
    try:
        st = os.statvfs(path)
    except OSError:
        return None
    return {
        "total": st.f_frsize * st.f_blocks,
        "free": st.f_frsize * st.f_bfree,
        "available": st.f_frsize * st.f_bavail,
        "used": st.f_frsize * (st.f_blocks - st.f_bfree),
    }


def _size_of(path):
    try:
        return os.path.getsize(path)
    except OSError:
        return None


# ---------------------------------------------------------------------------
# 第 1 步：数据源层——真实系统接口采集（HW / App 运行状态 / 任务状态）
# ---------------------------------------------------------------------------

def _collect_hw_cpu():
    timing = "会话建立时 + 每次实时采样"
    src = "/proc/cpuinfo"
    text = _read(src)
    kv = _kv(text) if text is not None else {}
    model = kv.get("model name") or None
    vendor = kv.get("vendor_id") or kv.get("Hardware") or None
    flags = kv.get("flags") or None
    mhz = None
    try:
        mhz = float(kv["cpu MHz"])
    except (KeyError, ValueError, TypeError):
        pass

    online_src = "/sys/devices/system/cpu/online"
    online_text = _read(online_src)
    online_ids = _parse_cpu_list(online_text)
    cores_total = len(re.findall(r"(?m)^processor\s*:", text)) if text is not None else None
    freq_src = "/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq"
    khz_text = _read(freq_src)
    khz = None
    try:
        khz = int(khz_text.strip())
    except (AttributeError, ValueError):
        pass

    # CPU 使用率：必须两次 /proc/stat 采样，首次无历史时标 unavailable
    stat_text = _read("/proc/stat")
    usage = None
    stat_src = "/proc/stat"
    if stat_text is not None:
        first = next((l for l in stat_text.splitlines() if l.startswith("cpu ")), None)
        if first:
            vals = [int(x) for x in first.split()[1:] if x.isdigit()]
            if len(vals) >= 4:
                idle = vals[3] + (vals[4] if len(vals) > 4 else 0)
                total = sum(vals)
                now = time.monotonic()
                prev = CPU_LAST.get("cpu")
                if prev:
                    dt = total - prev["total"]
                    di = idle - prev["idle"]
                    if dt > 0:
                        usage = round((1.0 - di / dt) * 100.0, 2)
                CPU_LAST["cpu"] = {"idle": idle, "total": total, "ts": now}

    return {
        "HW-CPU-ARCH": _field(os.uname().machine, "os.uname().machine", "会话建立时", unit="abi"),
        "HW-CPU-MODEL": _field(model, src, "会话建立时", reason=None if model else "cpuinfo 无 model name"),
        "HW-CPU-VENDOR": _field(vendor, src, "会话建立时"),
        "HW-CPU-CORES": _field(cores_total, src, "会话建立时", unit="cores"),
        "HW-CPU-ONLINE": _field(len(online_ids) if online_ids else None, online_src, "每次实时采样", unit="cores"),
        "HW-CPU-FREQ-MHZ": _field(mhz or (khz / 1000.0 if khz else None),
                                  src + ", " + freq_src, "每次实时采样", unit="MHz"),
        "HW-CPU-USAGE": _field(usage, stat_src, "每次实时采样（需两次 /proc/stat 差值）", unit="%",
                               reason="首次采样无历史差值" if usage is None else None),
        "HW-CPU-FLAGS": _field(flags, src, "会话建立时"),
    }


def _collect_hw_mem():
    timing = "会话建立时 + 每次实时采样"
    src = "/proc/meminfo"
    text = _read(src)
    kv = _kv(text) if text is not None else {}

    def kb(key):
        v = kv.get(key)
        if not v:
            return None
        parts = v.split()
        try:
            num = int(parts[0])
        except ValueError:
            return None
        if len(parts) > 1 and parts[1].lower() == "kb":
            return num * 1024
        return num

    total = kb("MemTotal")
    avail = kb("MemAvailable")
    free = kb("MemFree")
    used = (total - avail) if (total is not None and avail is not None) else None
    swap = kb("SwapTotal")

    cgroup_src = "/sys/fs/cgroup/memory.max"
    cgroup_text = _read(cgroup_src)
    cgroup_limit = None
    if cgroup_text is not None and cgroup_text.strip() != "max":
        try:
            cgroup_limit = int(cgroup_text.strip())
        except ValueError:
            pass
    cgroup_cur_text = _read("/sys/fs/cgroup/memory.current")
    cgroup_cur = None
    try:
        cgroup_cur = int(cgroup_cur_text.strip()) if cgroup_cur_text is not None else None
    except ValueError:
        pass

    st = _proc_status(os.getpid()) or {}
    rss_kb = None
    try:
        rss_kb = int(st["VmRSS"].split()[0])
    except (KeyError, IndexError, ValueError):
        pass
    vmsize_kb = None
    try:
        vmsize_kb = int(st["VmSize"].split()[0])
    except (KeyError, IndexError, ValueError):
        pass

    return {
        "HW-MEM-TOTAL": _field(total, src, "会话建立时", unit="bytes"),
        "HW-MEM-AVAILABLE": _field(avail, src, "每次实时采样", unit="bytes"),
        "HW-MEM-FREE": _field(free, src, "每次实时采样", unit="bytes"),
        "HW-MEM-USED": _field(used, src, "每次实时采样", unit="bytes"),
        "HW-MEM-SWAP-TOTAL": _field(swap, src, "会话建立时", unit="bytes"),
        "HW-MEM-CGROUP-LIMIT": _field(cgroup_limit, cgroup_src, "会话建立时", unit="bytes"),
        "HW-MEM-CGROUP-USAGE": _field(cgroup_cur, "/sys/fs/cgroup/memory.current", "每次实时采样", unit="bytes"),
        "HW-MEM-APP-RSS": _field(rss_kb * 1024 if rss_kb is not None else None,
                                 "/proc/self/status VmRSS", "每次实时采样", unit="bytes"),
        "HW-MEM-APP-VMSIZE": _field(vmsize_kb * 1024 if vmsize_kb is not None else None,
                                    "/proc/self/status VmSize", "每次实时采样", unit="bytes"),
    }


def _collect_hw_load():
    timing = "每次实时采样"
    src = "/proc/loadavg"
    text = _read(src)
    parts = text.split() if text is not None else []
    loads = []
    for p in parts[:3]:
        try:
            loads.append(float(p))
        except ValueError:
            loads.append(None)
    procs = None
    if len(parts) >= 4 and "/" in parts[3]:
        a, b = parts[3].split("/", 1)
        if a.isdigit() and b.isdigit():
            procs = {"running": int(a), "total": int(b)}
    psi_src = "/proc/pressure/memory"
    psi_text = _read(psi_src)
    psi_mem = None
    if psi_text is not None:
        m = re.search(r"some\s+avg10=([\d.]+)", psi_text)
        if m:
            psi_mem = float(m.group(1))
    uptime_text = _read("/proc/uptime")
    uptime = None
    try:
        uptime = float(uptime_text.split()[0])
    except (AttributeError, ValueError, IndexError):
        pass
    return {
        "HW-LOAD-1M": _field(loads[0] if len(loads) > 0 else None, src, timing),
        "HW-LOAD-5M": _field(loads[1] if len(loads) > 1 else None, src, timing),
        "HW-LOAD-15M": _field(loads[2] if len(loads) > 2 else None, src, timing),
        "HW-LOAD-PROCS": _field(procs, src, timing),
        "HW-LOAD-PSI-MEM": _field(psi_mem, psi_src, timing, unit="%",
                                  reason="pressure stall 接口不可读" if psi_mem is None else None),
        "HW-LOAD-UPTIME": _field(uptime, "/proc/uptime", timing, unit="s"),
    }


def _collect_storage():
    timing = "会话建立时 + 每次实时采样"
    root = _guest_root()
    st = _statvfs(root)
    work = _statvfs("/root") if root != "/root" else st
    mounts = _read("/proc/mounts")
    tmpfs = [l.split()[1] for l in (mounts or "").splitlines()
             if len(l.split()) >= 3 and l.split()[2] == "tmpfs"] or None
    disk = _read("/proc/diskstats")
    io = None
    if disk is not None:
        reads = writes = 0
        for line in disk.splitlines():
            p = line.split()
            if len(p) >= 14:
                try:
                    reads += int(p[5])
                    writes += int(p[9])
                except ValueError:
                    pass
        io = {"readSectors": reads, "writeSectors": writes}
    return {
        "HW-STOR-TOTAL": _field(st["total"] if st else None, "statvfs(%s)" % root, "会话建立时", unit="bytes"),
        "HW-STOR-FREE": _field(st["available"] if st else None, "statvfs(%s)" % root, "每次实时采样", unit="bytes"),
        "HW-STOR-USED": _field(st["used"] if st else None, "statvfs(%s)" % root, "每次实时采样", unit="bytes"),
        "HW-STOR-WORK-FREE": _field(work["available"] if work else None, "statvfs(/root)", "每次实时采样", unit="bytes"),
        "HW-STOR-TMPFS": _field(tmpfs, "/proc/mounts", "每次实时采样", unit="mounts"),
        "HW-STOR-IO": _field(io, "/proc/diskstats", "每次实时采样"),
    }


def _collect_app_state():
    timing = "每次实时采样"
    host = _host()
    st = _proc_status(os.getpid()) or {}
    threads = None
    try:
        threads = int(st["Threads"])
    except (KeyError, ValueError):
        pass
    state = st.get("State") or None
    payload = host.status_payload() if host else None
    version = (payload or {}).get("version")
    version = None if version in (None, "unknown") else version
    return {
        "APP-PID": _field(os.getpid(), "os.getpid()", "会话建立时", unit="pid"),
        "APP-STATE": _field(state, "/proc/self/status State", timing),
        "APP-THREADS": _field(threads, "/proc/self/status Threads", timing, unit="threads"),
        "APP-RSS": _field(int(st["VmRSS"].split()[0]) * 1024
                          if st.get("VmRSS") and st["VmRSS"].split()[0].isdigit() else None,
                          "/proc/self/status VmRSS", timing, unit="bytes"),
        "APP-AGENT-VERSION": _field(version, "GET /api/status version", "会话建立时"),
        "APP-SESSION-COUNT": _field(len(host.SESSIONS) if host else None,
                                    "linren_extensions.SESSIONS", timing, unit="sessions"),
        "APP-RUNNING-TASKS": _field(sum(1 for r in (host.TASK_RECORDS or {}).values()
                                        if r.get("status") == "running") if host else None,
                                    "linren-agent.TASK_RECORDS", timing, unit="tasks"),
    }


def _collect_task_state():
    """任务状态直接来自主 agent 的 TASK_RECORDS/TASKS，不另建假任务。"""
    host = _host()
    if not host:
        return {"status": "unavailable", "reason": "host agent 未挂载", "tasks": None}
    tasks = []
    for tid, rec in (host.TASK_RECORDS or {}).items():
        tasks.append({
            "taskId": tid,
            "pid": rec.get("pid"),
            "pgid": rec.get("pgid"),
            "sessionId": rec.get("sessionId"),
            "command": rec.get("command"),
            "status": rec.get("status"),
            "phase": rec.get("phase"),
            "exitCode": rec.get("exitCode"),
            "logFile": rec.get("logFile"),
            "startedAt": rec.get("startedAt"),
            "endedAt": rec.get("endedAt"),
            "source": "linren-agent.TASK_RECORDS",
        })
    return {"status": "ok", "source": "linren-agent.TASK_RECORDS", "updatedAt": round(time.time(), 3),
            "tasks": tasks}


def collect_light():
    """常驻轻量采样：仅内存（含 PSI 低内存标记）、CPU 两次差值、loadavg。

    不读 SWAP 细分 / cgroup / 每核频率 / 电压，不存历史时序。
    读不到的字段为 None，由调用方标 unavailable，禁止填默认值。
    """
    kv = _kv(_read("/proc/meminfo") or "")
    def kb(key):
        parts = (kv.get(key) or "").split()
        try:
            return int(parts[0]) * (1024 if len(parts) > 1 and parts[1].lower() == "kb" else 1)
        except (ValueError, IndexError):
            return None
    total, avail = kb("MemTotal"), kb("MemAvailable")
    used_ratio = (total - avail) / total if total and avail is not None else None

    psi_text = _read("/proc/pressure/memory")
    psi = None
    if psi_text is not None:
        m = re.search(r"some\s+avg10=([\d.]+)", psi_text)
        if m:
            psi = float(m.group(1))
    low_mem_flag = psi is not None and psi > 0

    stat_text = _read("/proc/stat")
    cpu_usage = None
    if stat_text is not None:
        first = next((l for l in stat_text.splitlines() if l.startswith("cpu ")), None)
        if first:
            vals = [int(x) for x in first.split()[1:] if x.isdigit()]
            if len(vals) >= 4:
                idle, tot = vals[3] + (vals[4] if len(vals) > 4 else 0), sum(vals)
                prev = CPU_LAST.get("cpu")
                if prev and tot - prev["total"] > 0:
                    cpu_usage = round((1.0 - (idle - prev["idle"]) / (tot - prev["total"])) * 100.0, 2)
                CPU_LAST["cpu"] = {"idle": idle, "total": tot}

    load_text = _read("/proc/loadavg")
    load1 = None
    try:
        load1 = float(load_text.split()[0])
    except (AttributeError, ValueError, IndexError):
        pass

    return {
        "source": "/proc/meminfo + /proc/pressure/memory + /proc/stat + /proc/loadavg",
        "memTotal": total, "memAvailable": avail, "memUsedRatio": used_ratio,
        "psiMem": psi, "lowMemFlag": low_mem_flag,
        "cpuUsage": cpu_usage, "load1": load1,
        "capturedAt": round(time.time(), 3),
    }


def collect_all():
    """按需完整采集（会话建立/画像刷新时调用一次）；不挂常驻采样。"""
    return {
        "capturedAt": round(time.time(), 3),
        "device": {
            "model": _field(((_host().status_payload() if _host() else None) or {}).get("device", {}).get("model"),
                            "GET /api/status device.model", "会话建立时"),
            "kernel": _field(" ".join(os.uname()), "os.uname()", "会话建立时"),
            "hostname": _field(os.uname().nodename, "os.uname()", "会话建立时"),
        },
        "system": {
            "osRelease": _field(_kv(_read("/etc/os-release") or "").get("PRETTY_NAME"),
                                "/etc/os-release", "会话建立时"),
            "runtimeIdentity": _field(_kv(_read("/etc/husk/runtime-identity") or "") or None,
                                      "/etc/husk/runtime-identity", "会话建立时"),
        },
        "abi": _field(os.uname().machine, "os.uname().machine", "会话建立时", unit="abi"),
        "storage": _collect_storage(),
        "hw": {
            "HW-CPU": _collect_hw_cpu(),
            "HW-MEM": _collect_hw_mem(),
            "HW-LOAD": _collect_hw_load(),
        },
        "runtimePaths": {
            "guestRoot": _field(_guest_root(), "linren-agent.ARGS.rootfs", "会话建立时"),
            "workdir": _field(os.getcwd(), "os.getcwd()", "会话建立时"),
            "profileDir": _field(str(PROFILE_DIR), "HUSK_LINREN_PROFILE_DIR", "会话建立时"),
            "eventDir": _field(str(EVENT_DIR), "HUSK_LINREN_PROFILE_DIR/events", "会话建立时"),
            "webRoot": _field(((_host().ARGS.web if (_host() and _host().ARGS) else None) or None),
                              "linren-agent.ARGS.web", "会话建立时"),
        },
        "app": _collect_app_state(),
        "tasks": _collect_task_state(),
    }


# ---------------------------------------------------------------------------
# 第 3 步：后端编号注册表（SW-* / RO-* / TL-*）
# ---------------------------------------------------------------------------

REGISTRY = {}
HANDLERS = {}
SW_DEFAULTS = {}

# 前端性能控件 key -> 后端 SW-* 编号。控件改值必须落到这个编号对应的 state.json 项。
PERF_KEY_TO_SW = {
    "writeTimeout": "SW-WRITE-TIMEOUT",
    "writeTimeoutUnlimited": "SW-WRITE-UNLIMITED",
    "perfMode": "SW-MODE",
    "concurrency": "SW-CONC",
    "concUnlimited": "SW-CONC-UNLIMITED",
    "cacheCcache": "SW-CACHE-CCACHE",
    "cacheTmpfs": "SW-CACHE-TMPFS",
    "cacheDl": "SW-CACHE-DL",
    "daemonBuild": "SW-DAEMON-BUILD",
    "daemonDl": "SW-DAEMON-DL",
    "daemonBot": "SW-DAEMON-BOT",
    "keepFg": "SW-KEEP-FG",
    "keepWake": "SW-KEEP-WAKE",
    "checkpointEnable": "SW-CHECKPOINT",
}
SW_TO_PERF_KEY = {v: k for k, v in PERF_KEY_TO_SW.items()}

# 每个 SW-* 的真实消费点；没有消费点的必须标 unavailable/未接线，不许假生效。
# consumedBy 是消费该值的函数名，verify / effective_sw 会核对它确实读取注册表。
SW_EFFECT_BINDINGS = {
    "SW-WRITE-TIMEOUT": ("tl_exec_command", "同步命令执行器超时"),
    "SW-WRITE-UNLIMITED": ("tl_exec_command", "无限制时改用上限超时"),
    "SW-MODE": ("evaluate_rules", "自愈策略等级与阈值"),
    "SW-CONC": ("tl_start_background", "后台任务派发并发上限"),
    "SW-CONC-UNLIMITED": ("tl_start_background", "解除派发上限"),
    "SW-CACHE-CCACHE": ("tl_clear_cache", "可再生缓存路径白名单"),
    "SW-CACHE-TMPFS": ("tl_clear_cache", "可再生缓存路径白名单"),
    "SW-CACHE-DL": ("tl_clear_cache", "可再生缓存路径白名单"),
    "SW-CHECKPOINT": ("checkpoint_state", "断点续跑开关"),
    "SW-STALL": ("track_tasks", "任务停滞判定秒数"),
    "SW-COOLDOWN": ("apply_decisions", "自愈动作冷却"),
    "SW-AUTO": ("apply_decisions", "自动调度许可"),
    "SW-ALERT": ("tl_alert", "告警落日志许可"),
    "SW-MEM-FLOOR": ("evaluate_rules", "可用内存下限判定"),
}
# 同步命令执行器真实超时上限；与前端"任意正整数"输入一致，超出部分在核查中如实暴露
MAX_EXEC_TIMEOUT = 86400          # 与 linren-agent.MAX_EXEC_TIMEOUT 统一（前后台均 24h 上限）

# guest 内 Python 无 Android 层接口，明确标注未接线，不伪造生效。
SW_UNWIRED = {
    "SW-DAEMON-BUILD": "编译任务守护由 App 层进程管理，guest Python 无该接口",
    "SW-DAEMON-DL": "下载任务守护由 App 层进程管理，guest Python 无该接口",
    "SW-DAEMON-BOT": "bot 服务守护由 App 层进程管理，guest Python 无该接口",
    "SW-KEEP-FG": "前台服务需 Android Service/通知栏 API，guest Python 无该接口",
    "SW-KEEP-WAKE": "WakeLock 需 Android PowerManager API，guest Python 无该接口",
}


def _register(entry_id, group, value_range, effect, writable, scope, handler,
              source, update_timing, default=None):
    REGISTRY[entry_id] = {
        "id": entry_id,
        "group": group,
        "range": value_range,
        "effect": effect,
        "writable": writable,
        "scope": scope,
        "handler": handler,
        "source": source,
        "updateTiming": update_timing,
        "default": default,
    }
    if default is not None:
        SW_DEFAULTS[entry_id] = default


def _init_registry():
    if REGISTRY:
        return
    # SW-*：会话可写配置；值由 state.json 持久化，缺省项标 unavailable（不填默认值）
    _register("SW-CONC", "SW", {"min": 1, "max": None, "unit": "concurrency"},
              "限制单会话同时进行的后台任务与命令并发", True, "session", "sw_set_concurrency",
              "state.json / POST /api/profile/registry/set", "会话建立时读取 + 写入时更新")
    _register("SW-MODE", "SW", {"values": ["eco", "balanced", "turbo"]},
              "性能档位：影响自愈判定阈值与策略等级", True, "session", "sw_set_perf_mode",
              "state.json / POST /api/profile/registry/set", "会话建立时读取 + 写入时更新")
    _register("SW-STALL", "SW", {"min": 5, "max": 600, "unit": "s"},
              "任务无输出停滞判定秒数", True, "session", "sw_set_stall_timeout",
              "state.json / POST /api/profile/registry/set", "会话建立时读取 + 写入时更新")
    _register("SW-COOLDOWN", "SW", {"min": 5, "max": 600, "unit": "s"},
              "自愈动作冷却秒数，防止反复触发", True, "session", "sw_set_cooldown",
              "state.json / POST /api/profile/registry/set", "会话建立时读取 + 写入时更新")
    _register("SW-AUTO", "SW", {"values": [True, False]},
              "自动调节开关：控制是否允许自动调度 TL-* 动作", True, "session", "sw_set_auto_tune",
              "state.json / POST /api/profile/registry/set", "会话建立时读取 + 写入时更新")
    _register("SW-ALERT", "SW", {"values": [True, False]},
              "告警落日志开关", True, "session", "sw_set_alert_enabled",
              "state.json / POST /api/profile/registry/set", "会话建立时读取 + 写入时更新")
    _register("SW-MEM-FLOOR", "SW", {"min": 0.05, "max": 0.50, "unit": "ratio"},
              "内存可用量下限比例，低于该比例触发自愈判定", True, "session", "sw_set_mem_floor",
              "state.json / POST /api/profile/registry/set", "会话建立时读取 + 写入时更新")

    # 前端性能控件对应的 SW-* 编号：控件改值经 /api/profile/registry/sync 落到同一 state.json
    _register("SW-WRITE-TIMEOUT", "SW", {"min": 1, "max": None, "unit": "s"},
              "写入时长：传给同步命令执行器的真实超时", True, "session", "sw_set_write_timeout",
              "state.json / POST /api/profile/registry/set", "会话建立时读取 + 写入时更新")
    _register("SW-WRITE-UNLIMITED", "SW", {"values": [True, False]},
              "写入时长无限制：执行器改用上限超时", True, "session", "sw_set_write_unlimited",
              "state.json / POST /api/profile/registry/set", "会话建立时读取 + 写入时更新")
    _register("SW-CONC-UNLIMITED", "SW", {"values": [True, False]},
              "无限制并发：解除后台任务派发上限", True, "session", "sw_set_conc_unlimited",
              "state.json / POST /api/profile/registry/set", "会话建立时读取 + 写入时更新")
    _register("SW-CACHE-CCACHE", "SW", {"values": [True, False]},
              "ccache 编译缓存开关：决定 TL-CACHE 可清理的可再生路径", True, "session", "sw_set_cache_ccache",
              "state.json / POST /api/profile/registry/set", "会话建立时读取 + 写入时更新")
    _register("SW-CACHE-TMPFS", "SW", {"values": [True, False]},
              "tmpfs 缓存开关：决定 TL-CACHE 可清理的可再生路径", True, "session", "sw_set_cache_tmpfs",
              "state.json / POST /api/profile/registry/set", "会话建立时读取 + 写入时更新")
    _register("SW-CACHE-DL", "SW", {"values": [True, False]},
              "下载缓存开关：决定 TL-CACHE 可清理的可再生路径", True, "session", "sw_set_cache_dl",
              "state.json / POST /api/profile/registry/set", "会话建立时读取 + 写入时更新")
    _register("SW-DAEMON-BUILD", "SW", {"values": [True, False]},
              "编译任务守护开关", True, "session", "sw_set_daemon_build",
              "state.json / POST /api/profile/registry/set", "会话建立时读取 + 写入时更新")
    _register("SW-DAEMON-DL", "SW", {"values": [True, False]},
              "下载任务守护开关", True, "session", "sw_set_daemon_dl",
              "state.json / POST /api/profile/registry/set", "会话建立时读取 + 写入时更新")
    _register("SW-DAEMON-BOT", "SW", {"values": [True, False]},
              "bot 服务守护开关", True, "session", "sw_set_daemon_bot",
              "state.json / POST /api/profile/registry/set", "会话建立时读取 + 写入时更新")
    _register("SW-KEEP-FG", "SW", {"values": [True, False]},
              "前台服务保活开关", True, "session", "sw_set_keep_fg",
              "state.json / POST /api/profile/registry/set", "会话建立时读取 + 写入时更新")
    _register("SW-KEEP-WAKE", "SW", {"values": [True, False]},
              "WakeLock 唤醒锁开关", True, "session", "sw_set_keep_wake",
              "state.json / POST /api/profile/registry/set", "会话建立时读取 + 写入时更新")
    _register("SW-CHECKPOINT", "SW", {"values": [True, False]},
              "断点续跑 checkpoint 开关", True, "session", "sw_set_checkpoint",
              "state.json / POST /api/profile/registry/set", "会话建立时读取 + 写入时更新")

    # RO-*：只读边界；当前值全部来自真实采集
    _register("RO-CPU-CORES", "RO", {"min": 1, "max": None, "unit": "cores"},
              "在线 CPU 核数边界", False, "global", "ro_cpu_cores",
              "/sys/devices/system/cpu/online", "每次实时采样")
    _register("RO-CPU-ARCH", "RO", {"values": ["aarch64", "x86_64", "other"]},
              "执行架构边界", False, "global", "ro_cpu_arch",
              "os.uname().machine", "会话建立时")
    _register("RO-MEM-TOTAL", "RO", {"min": 0, "max": None, "unit": "bytes"},
              " guest 总物理内存边界", False, "global", "ro_mem_total",
              "/proc/meminfo MemTotal", "会话建立时")
    _register("RO-MEM-CGROUP", "RO", {"min": 0, "max": None, "unit": "bytes"},
              " cgroup 内存上限边界", False, "global", "ro_mem_cgroup",
              "/sys/fs/cgroup/memory.max", "会话建立时")
    _register("RO-LOAD-LIMIT", "RO", {"min": 0, "max": None, "unit": "load"},
              "负载上限（由在线核数派生）；核数不可读则不可用", False, "global", "ro_load_limit",
              "/sys/devices/system/cpu/online", "每次实时采样")
    _register("RO-STOR-FREE", "RO", {"min": 0, "max": None, "unit": "bytes"},
              "当前真实可用存储边界", False, "global", "ro_stor_free",
              "statvfs(guestRoot)", "每次实时采样")
    _register("RO-RUNTIME", "RO", {"values": ["husk-guest"]},
              "运行时身份边界", False, "global", "ro_runtime",
              "/etc/husk/runtime-identity", "会话建立时")

    # TL-*：执行入口；当前值为真实最近一次执行结果，未执行时 unavailable
    _register("TL-EXEC", "TL", {"commands": "array(1..200)"},
              "同步命令执行入口（真实 /api/exec）", True, "session", "tl_exec_command",
              "linren-agent.run_one", "每次调用后更新")
    _register("TL-BACKGROUND", "TL", {"commands": "array(1)"},
              "后台长任务启动入口（真实 /api/exec background）", True, "session", "tl_start_background",
              "linren-agent.start_background_task", "每次调用后更新")
    _register("TL-CANCEL", "TL", {"taskId": "string"},
              "按 taskId 取消任务进程组", True, "session", "tl_cancel_task",
              "linren-agent.cancel_task", "每次调用后更新")
    _register("TL-RESTART", "TL", {"taskId": "string"},
              "重启指定任务或恢复 apt/dpkg 服务", True, "session", "tl_restart_task",
              "linren-agent.kill_task / start_background_task / apt_recover", "每次调用后更新")
    _register("TL-CACHE", "TL", {"path": "safe-cache-path"},
              "清理明确允许的缓存路径并记录释放字节", True, "session", "tl_clear_cache",
              "os.stat + shutil.rmtree(白名单路径)", "每次调用后更新")
    _register("TL-ALERT", "TL", {"level": ["warn", "critical"]},
              "告警写入事件日志", True, "session", "tl_alert",
              "EVENT_DIR/<sessionId>.jsonl", "每次调用后更新")
    _register("TL-PROFILE", "TL", {"reason": "string"},
              "采集并刷新进场画像", True, "session", "tl_refresh_profile",
              "collect_all()", "每次调用后更新")
    _register("TL-SELFHEAL", "TL", {"dryRun": [True, False]},
              "基于实时样本与趋势执行自愈判定与动作调度", True, "session", "tl_self_heal",
              "evaluate_rules() + HANDLERS", "每次调用后更新")
    _register("TL-TASK", "TL", {"taskId": "string"},
              "任务心跳、输出时间与 OOM/超时/退出归类", False, "session", "tl_task_heartbeat",
              "/proc/<pid>/status + logFile + TASK_RECORDS", "每 3 秒采样")
    _register("TL-DEGRADE", "TL", {"reason": "string"},
              "按固定顺序推进一级降级：并发→档位→非必要缓存→checkpoint→挂起",
              True, "session", "tl_degrade",
              "SW-CONC / SW-MODE / TL-CACHE / TL-CHECKPOINT / TL-PAUSE", "资源紧张判定成立时")
    _register("TL-PROMPT", "TL", {"taskId": "string"},
              "临界提示：记录触发指标/时间/任务 id，等待用户点继续", True, "session", "tl_prompt",
              "PENDING + high_pressure_state + TASK_RECORDS", "120 秒持续高位成立时")
    _register("TL-CONTINUE", "TL", {"taskId": "string"},
              "用户点继续：不再打扰并维持运行，不杀不重启", True, "session", "tl_prompt_continue",
              "PENDING + TASK_STATES", "用户点继续")
    _register("TL-CHECKPOINT", "TL", {"taskId": "string"},
              "落 checkpoint：记录已完成步骤、日志进度与现场", True, "session", "tl_checkpoint",
              "checkpoints/<sessionId>.json + TASK_RECORDS", "每步完成 / 挂起前")
    _register("TL-PAUSE", "TL", {"taskId": "string"},
              "挂起不杀：落 checkpoint、停止派发新指令、保留现场", True, "session", "tl_pause_task",
              "TASK_STATES + checkpoints + PENDING", "用户未操作 / 临界提示超时")
    _register("TL-RESUME", "TL", {"taskId": "string"},
              "从 checkpoint 续跑：进程存活则恢复派发，被回收则跳过已完成步骤", True, "session", "tl_resume_task",
              "checkpoints + /proc/<pid>/status + start_background_task", "用户点继续")


def _load_state():
    try:
        return json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.is_file() else {"sessions": {}, "last": {}}
    except (OSError, ValueError):
        return {"sessions": {}, "last": {}}


def _save_state(state):
    PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    tmp = STATE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False), encoding="utf-8")
    os.replace(str(tmp), str(STATE_FILE))


def _sw_value(session_id, entry_id):
    state = _load_state()
    vals = state.get("sessions", {}).get(session_id, {})
    if entry_id in vals:
        return vals[entry_id]
    return None


def _load_limit():
    """负载上限由在线核数派生；核数不可读则 unavailable。"""
    online = _parse_cpu_list(_read("/sys/devices/system/cpu/online"))
    return round(len(online) * 2.0, 2) if online else None


def _ro_value(entry_id, snap=None):
    s = snap or collect_all()
    mapping = {
        "RO-CPU-CORES": s["hw"]["HW-CPU"]["HW-CPU-ONLINE"]["value"],
        "RO-CPU-ARCH": s["abi"]["value"],
        "RO-MEM-TOTAL": s["hw"]["HW-MEM"]["HW-MEM-TOTAL"]["value"],
        "RO-MEM-CGROUP": s["hw"]["HW-MEM"]["HW-MEM-CGROUP-LIMIT"]["value"],
        "RO-STOR-FREE": s["storage"]["HW-STOR-FREE"]["value"],
        "RO-RUNTIME": ((s["system"]["runtimeIdentity"]["value"] or {}).get("version") and "husk-guest") or None,
    }
    if entry_id == "RO-LOAD-LIMIT":
        return _load_limit()
    return mapping.get(entry_id)


def _tl_value(entry_id, session_id):
    state = _load_state()
    rec = state.get("last", {}).get(session_id, {}).get(entry_id)
    if isinstance(rec, dict):
        return rec.get("summary")
    return None


def registry_view(session_id, group=None, snap=None):
    _init_registry()
    out = []
    for eid, spec in REGISTRY.items():
        if group and spec["group"] != group:
            continue
        if spec["group"] == "SW":
            if eid in SW_UNWIRED:
                val = None
                status = "unavailable"
            else:
                val = _sw_value(session_id, eid)
                status = "ok" if val is not None else "unavailable"
            source = spec["source"]
        elif spec["group"] == "RO":
            val = _ro_value(eid, snap)
            status = "ok" if val is not None else "unavailable"
            source = spec["source"]
        else:
            val = _tl_value(eid, session_id)
            status = "ok" if val is not None else "unavailable"
            source = spec["source"]
        binding = SW_EFFECT_BINDINGS.get(eid)
        wired = bool(binding and callable(globals().get(binding[0])))
        out.append({
            "id": eid,
            "group": spec["group"],
            "value": val,
            "status": status,
            "range": spec["range"],
            "effect": spec["effect"],
            "writable": spec["writable"],
            "sessionId": session_id,
            "scope": spec["scope"],
            "handler": spec["handler"],
            "source": source,
            "updateTiming": spec["updateTiming"],
            "updatedAt": round(time.time(), 3),
            "consumedBy": binding[0] if wired else None,
            "effectBinding": binding[1] if binding else None,
            "effectState": "wired" if wired else ("unavailable" if spec["group"] == "SW" else "readonly"),
            "effectReason": (SW_UNWIRED.get(eid) or
                             ("消费点 %s 未实现" % (binding[0] if binding else "无")))
            if not wired and spec["group"] == "SW" else None,
        })
    return out


def set_sw(session_id, entry_id, value, reason="api"):
    _init_registry()
    spec = REGISTRY.get(entry_id)
    if not spec or spec["group"] != "SW":
        return {"ok": False, "error": "unknown writable entry", "id": entry_id}
    if entry_id in SW_UNWIRED:
        return {"ok": False, "error": "unwired_capability", "id": entry_id,
                "reason": SW_UNWIRED[entry_id], "effectState": "unavailable"}
    r = spec["range"]
    if "values" in r:
        if value not in r["values"]:
            return {"ok": False, "error": "value out of range", "id": entry_id, "range": r}
    elif r.get("type") == "string":
        if not isinstance(value, str):
            return {"ok": False, "error": "string value required", "id": entry_id}
        if len(value) > r["max"]:
            return {"ok": False, "error": "value above max", "id": entry_id, "range": r}
    else:
        if not isinstance(value, (int, float)) or isinstance(value, bool):
            return {"ok": False, "error": "numeric value required", "id": entry_id}
        if value < r["min"]:
            return {"ok": False, "error": "value below min", "id": entry_id, "range": r}
        if r["max"] is not None and value > r["max"]:
            return {"ok": False, "error": "value above max", "id": entry_id, "range": r}
    with LOCK:
        state = _load_state()
        sessions = state.setdefault("sessions", {})
        entry = sessions.setdefault(session_id, {})
        old = entry.get(entry_id)
        entry[entry_id] = value
        _save_state(state)
    binding = SW_EFFECT_BINDINGS.get(entry_id)
    res = {"ok": True, "id": entry_id, "sessionId": session_id, "oldValue": old,
           "value": value, "handler": spec["handler"], "reason": reason,
           "consumedBy": binding[0] if binding else None,
           "effectState": "wired" if binding else "unavailable",
           "effectReason": None if binding else SW_UNWIRED.get(entry_id, "无真实消费点")}
    append_event(session_id, "registry_write", {"entry": res})
    return res


def effective_sw(session_id, entry_id):
    """生效值 = 消费点实际读取到的注册表值；无真实消费函数一律标 unavailable。"""
    binding = SW_EFFECT_BINDINGS.get(entry_id)
    if not binding or not callable(globals().get(binding[0])):
        return {"id": entry_id, "effective": None, "status": "unavailable",
                "reason": SW_UNWIRED.get(entry_id, "无真实消费点或消费函数未实现"),
                "consumedBy": binding[0] if binding else None}
    val = _sw_value(session_id, entry_id)
    effective = val
    # 生效值取消费点实际使用值：写入时长会被执行器上限钳制，不能拿注册表值冒充生效值
    if entry_id == "SW-WRITE-TIMEOUT" and val is not None:
        effective = max(1, min(int(val), MAX_EXEC_TIMEOUT))
        if _sw_value(session_id, "SW-WRITE-UNLIMITED") is True:
            effective = MAX_EXEC_TIMEOUT
    return {"id": entry_id, "effective": effective,
            "status": "ok" if effective is not None else "unavailable",
            "reason": None if effective is not None else "注册表未写入，消费点按 unavailable 处理",
            "consumedBy": binding[0]}


def sync_registry(session_id, perf=None, reason="api"):
    """前端控件全量配置 -> SW 注册表；逐项返回写入结果，不静默吞掉失败。"""
    _init_registry()
    written, failed = [], []
    if isinstance(perf, dict):
        for key, eid in PERF_KEY_TO_SW.items():
            if key not in perf or perf[key] is None:
                continue
            if eid in SW_UNWIRED:
                # 未接线能力 guest Python 无真实消费点：不落注册表，核查时明确标 unavailable
                continue
            r = set_sw(session_id, eid, perf[key], reason=reason)
            (written if r["ok"] else failed).append(r)
    return {"ok": True, "sessionId": session_id, "written": written, "failed": failed}


def verify_registry(session_id, display=None):
    """显示值 / 注册表持久化值 / 消费点生效值三方一致性核查。"""
    _init_registry()
    display = display if isinstance(display, dict) else {}
    rows = []
    for key, eid in PERF_KEY_TO_SW.items():
        eff = effective_sw(session_id, eid)
        reg = _sw_value(session_id, eid)
        shown = display.get(key)
        consistent = (eff["status"] == "ok" and reg is not None and
                      shown is not None and reg == eff["effective"] and shown == reg)
        rows.append({"id": eid, "key": key, "display": shown, "persisted": reg,
                     "effective": eff["effective"], "consumedBy": eff["consumedBy"],
                     "status": eff["status"], "reason": eff["reason"],
                     "consistent": consistent})
    wired = [r for r in rows if r["status"] == "ok"]
    return {"ok": True, "sessionId": session_id, "entries": rows,
            "wiredCount": len(wired), "unwiredCount": len(rows) - len(wired),
            "consistent": all(r["consistent"] for r in wired)}


# ---------------------------------------------------------------------------
# 第 2 步：画像组装层（统一进场画像对象 + AI 上下文序列化）
# ---------------------------------------------------------------------------

def build_profile(session_id, reason="session_open"):
    snap = collect_all()
    return {
        "schema": SCHEMA,
        "profileId": "prof-" + uuid.uuid4().hex[:12],
        "sessionId": session_id,
        "capturedAt": snap["capturedAt"],
        "reason": reason,
        "device": snap["device"],
        "system": snap["system"],
        "abi": snap["abi"],
        "storage": snap["storage"],
        "hw": snap["hw"],
        "sw": registry_view(session_id, "SW", snap),
        "ro": registry_view(session_id, "RO", snap),
        "tl": registry_view(session_id, "TL", snap),
        "runtimePaths": snap["runtimePaths"],
        "app": snap["app"],
        "tasks": snap["tasks"],
    }


def _fmt_entry(entry):
    val = entry["value"]
    if val is None:
        return "%s=unavailable (source=%s, reason=%s)" % (
            entry["id"], entry.get("source", "?"), entry.get("reason", "not readable"))
    if isinstance(val, (dict, list)):
        val = json.dumps(val, ensure_ascii=False, separators=(",", ":"))
    return "%s=%s" % (entry["id"], val)


def _fmt_meta(field):
    """设备/系统/ABI/存储等画像字段：unavailable 明确标注来源，不填默认值。"""
    if not isinstance(field, dict):
        return "unavailable (source=unknown)"
    val = field.get("value")
    if val is None:
        return "unavailable (source=%s, reason=%s)" % (
            field.get("source", "?"), field.get("reason", "not readable"))
    if isinstance(val, (dict, list)):
        val = json.dumps(val, ensure_ascii=False, separators=(",", ":"))
    return "%s (source=%s, timing=%s)" % (val, field.get("source", "?"), field.get("updateTiming", "?"))


def _runtime_path_lines(profile):
    """运行空间路径可写/只读：用 os.access 实测，不按路径名臆断。"""
    out = []
    for name, field in (profile.get("runtimePaths") or {}).items():
        val = field.get("value") if isinstance(field, dict) else None
        if val is None or not isinstance(val, str):
            out.append("- %s=unavailable (source=%s)" % (name, field.get("source", "?") if isinstance(field, dict) else "?"))
            continue
        try:
            writable = os.access(val, os.W_OK)
            exists = os.path.exists(val)
        except OSError:
            writable, exists = False, False
        out.append("- %s=%s | access=%s | writable=%s | exists=%s | source=%s | timing=%s" % (
            name, json.dumps(val, ensure_ascii=False),
            "writable" if writable else "read-only", str(writable).lower(),
            str(exists).lower(), field.get("source", "?"), field.get("updateTiming", "?")))
    return out


def serialize_profile_for_ai(profile):
    """把进场画像序列化为 AI 第一条消息，含 HW-*/SW-*/RO-*/TL-* 的 id 与来源。"""
    lines = [
        "[LinRen 进场画像 · %s · session=%s]" % (profile["schema"], profile["sessionId"]),
        "以下 id 均来自 guest 真实接口；unavailable 表示该接口当前不可读，禁止假定数值。",
        "",
        "[设备 / 系统 / ABI / 存储]",
        "- ABI=" + _fmt_meta(profile["abi"]),
    ]
    for group in ("device", "system"):
        for name, field in (profile.get(group) or {}).items():
            lines.append("- %s.%s=%s" % (group, name, _fmt_meta(field)))
    for eid, field in (profile.get("storage") or {}).items():
        lines.append("- " + _fmt_entry(dict(field, id=eid)) +
                     " | source=" + field.get("source", "?") +
                     " | timing=" + field.get("updateTiming", "?"))
    lines += ["", "[HW 实时字段]"]
    for group in ("HW-CPU", "HW-MEM", "HW-LOAD"):
        for eid, f in profile["hw"].get(group, {}).items():
            lines.append("- " + _fmt_entry(dict(f, id=eid)) + " | source=" + f["source"] + " | timing=" + f["updateTiming"])
    lines += ["", "[SW 可写配置 · 按 id 引用]"]
    for e in profile["sw"]:
        lines.append("- " + _fmt_entry(e) + " | range=" + json.dumps(e["range"], ensure_ascii=False) +
                     " | effect=" + e["effect"] + " | handler=" + e["handler"])
    lines += ["", "[RO 只读边界 · 不可写]"]
    for e in profile["ro"]:
        lines.append("- " + _fmt_entry(e) + " | effect=" + e["effect"] + " | source=" + e["source"])
    lines += ["", "[TL 执行入口 · 按 id 调度]"]
    for e in profile["tl"]:
        lines.append("- " + _fmt_entry(e) + " | effect=" + e["effect"] + " | handler=" + e["handler"])
    lines += ["", "[运行空间路径 · 可写 / 只读]"] + _runtime_path_lines(profile)
    fv = files_view(profile["sessionId"])
    lines += ["", "[应用内文件副本 · AI 可读]",
              "- fileDir=%s | writable=%s | count=%d | scope=app-copy-only" % (
                  json.dumps(fv["fileDir"], ensure_ascii=False), str(fv["writable"]).lower(), fv["count"])]
    for f in fv["files"][:30]:
        lines.append("- %s | size=%s | path=%s | updatedAt=%s" % (
            f["name"], f["size"], json.dumps(f["path"], ensure_ascii=False), f["updatedAt"]))
    # 文本副本内容片段：让模型直接看到文件内容（有上限），不用只靠猜文件名
    budget = FILE_CONTEXT_MAX_TOTAL
    snippets = []
    for f in fv["files"]:
        if budget <= 0:
            break
        if f["size"] <= 0 or f["size"] > 32768:
            continue
        try:
            text = Path(f["path"]).read_bytes().decode("utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if not text.strip():
            continue
        take = min(FILE_CONTEXT_MAX_FILE, budget)
        piece = text[:take]
        if len(text) > take:
            piece += "\n…（已截断，完整内容用终端 cat 读取）"
        snippets.append("- 文件 %s（%d B，前 %d 字符）:\n%s" % (f["name"], f["size"], take, piece))
        budget -= take
    if snippets:
        lines += ["", "[应用内文件内容片段 · 供 AI 直接读取]"] + snippets
    lines += ["", "[任务]", "- tasks=" + json.dumps(profile["tasks"].get("tasks"), ensure_ascii=False)]
    lines += ["", "说明：unavailable 表示该项当前不可读，不得当成 0 或默认值使用。"]
    return "\n".join(lines)


def ensure_entry_context(session_id, force=False):
    with LOCK:
        if not force and session_id in ENTRY_CONTEXT:
            return ENTRY_CONTEXT[session_id]
        profile = build_profile(session_id, "session_open")
        ctx = serialize_profile_for_ai(profile)
        ENTRY_CONTEXT[session_id] = {"sessionId": session_id, "profile": profile, "context": ctx,
                                     "createdAt": round(time.time(), 3)}
        return ENTRY_CONTEXT[session_id]


# ---------------------------------------------------------------------------
# 事件日志：所有动作、告警、任务状态变迁真实落盘
# ---------------------------------------------------------------------------

def _safe_sid(sid):
    return re.sub(r"[^A-Za-z0-9_.-]", "_", str(sid))[:64]


def append_event(session_id, event_type, data):
    EVENT_DIR.mkdir(parents=True, exist_ok=True)
    path = EVENT_DIR / (_safe_sid(session_id) + ".jsonl")
    rec = {"eventId": "evt-" + uuid.uuid4().hex[:12], "sessionId": session_id,
           "type": event_type, "ts": round(time.time(), 3), "data": data}
    with open(path, "a", encoding="utf-8") as fh:
        fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    # 日志按上限轮转，只保留最近 EVENT_LOG_LIMIT 条，不累积完整时序
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
        if len(lines) > EVENT_LOG_LIMIT:
            tmp = path.with_suffix(".tmp")
            tmp.write_text("\n".join(lines[-EVENT_LOG_LIMIT:]) + "\n", encoding="utf-8")
            os.replace(str(tmp), str(path))
    except OSError:
        pass
    return rec


def read_events(session_id, limit=100):
    path = EVENT_DIR / (_safe_sid(session_id) + ".jsonl")
    if not path.is_file():
        return []
    out = []
    for line in path.read_text(encoding="utf-8").splitlines()[-limit:]:
        try:
            out.append(json.loads(line))
        except ValueError:
            continue
    return out


def _record_last(session_id, entry_id, result):
    with LOCK:
        state = _load_state()
        last = state.setdefault("last", {}).setdefault(session_id, {})
        last[entry_id] = {
            "summary": result.get("summary"),
            "ok": result.get("ok"),
            "status": result.get("status"),
            "detail": result.get("detail"),
            "ts": round(time.time(), 3),
        }
        _save_state(state)


# ---------------------------------------------------------------------------
# 第 4 步：进场注入链路（会话建立自动拉取画像，序列化为 AI 第一条消息）
# ---------------------------------------------------------------------------

SESSION_CONFIG_TO_SW = dict(PERF_KEY_TO_SW)
SESSION_CONFIG_TO_SW.update({
    "stallTimeout": "SW-STALL",
    "cooldown": "SW-COOLDOWN",
    "autoTune": "SW-AUTO",
    "alertEnabled": "SW-ALERT",
    "memFloor": "SW-MEM-FLOOR",
})


def session_open(session_id, config=None):
    """会话建立：同步真实会话配置到 SW 注册表，拉取画像，生成进场上下文。"""
    written = []
    if isinstance(config, dict):
        for key, eid in SESSION_CONFIG_TO_SW.items():
            if key in config and config[key] is not None:
                r = set_sw(session_id, eid, config[key], reason="session_open")
                if r["ok"]:
                    written.append(r)
    entry = ensure_entry_context(session_id, force=True)
    append_event(session_id, "session_open", {
        "profileId": entry["profile"]["profileId"],
        "contextChars": len(entry["context"]),
        "swWritten": [w["id"] for w in written],
    })
    return {"ok": True, "sessionId": session_id,
            "profileId": entry["profile"]["profileId"],
            "createdAt": entry["createdAt"],
            "context": entry["context"],
            "profile": entry["profile"],
            "swWritten": written}


def resolve_id_refs(text):
    """从文本中提取真实存在的 HW-*/SW-*/RO-*/TL-* id。"""
    if not text:
        return {"found": [], "unknown": []}
    ids = sorted(set(re.findall(r"\b(?:HW|SW|RO|TL)-[A-Z0-9]+(?:-[A-Z0-9]+)*\b", str(text))))
    _init_registry()
    hw_ids = set()
    for group, fields in collect_all()["hw"].items():
        hw_ids.update(fields.keys())
    known = set(REGISTRY.keys()) | hw_ids
    return {"found": [i for i in ids if i in known], "unknown": [i for i in ids if i not in known]}


def ai_decide(session_id, text, auto_execute=False):
    """AI 输出按 id 引用后，校验 id 并（可选）调度对应 TL-* 真实入口。"""
    refs = resolve_id_refs(text)
    tl_ids = [i for i in refs["found"] if i.startswith("TL-")]
    actions = []
    if auto_execute:
        for tl_id in tl_ids:
            actions.append(execute_action(session_id, tl_id, {"sourceText": str(text)[:2000]},
                                          source="ai", reason="AI 按 id 引用"))
    rec = {"sessionId": session_id, "refs": refs, "actions": actions,
           "ts": round(time.time(), 3)}
    append_event(session_id, "ai_decide", rec)
    return {"ok": True, **rec}


# ---------------------------------------------------------------------------
# 第 5 步：判定与动作链路（实时采样 / 趋势 / 自愈判定 / 调度 / 回写）
# ---------------------------------------------------------------------------

def sample_trend(session_id):
    """常驻轻采：内存/PSI、CPU 两次差值、loadavg；固定 120s 窗口，不存完整时序。"""
    light = collect_light()
    limit = _load_limit()
    rec = {
        "ts": time.time(),
        "source": light["source"],
        "memTotal": light["memTotal"], "memAvailable": light["memAvailable"],
        "memUsedRatio": light["memUsedRatio"], "cpuUsage": light["cpuUsage"],
        "load1": light["load1"], "loadLimit": limit,
        "loadRatio": (light["load1"] / limit) if (light["load1"] is not None and limit) else None,
        "psiMem": light["psiMem"], "lowMemFlag": light["lowMemFlag"],
    }
    with LOCK:
        w = SAMPLES.setdefault(session_id, [])
        w.append(rec)
        del w[:-SAMPLE_WINDOW]
        trend = sample_trend_trend_only(w)
        window = len(w)
    return {"sessionId": session_id, "sample": rec, "trend": trend,
            "window": window, "windowSeconds": round(SAMPLE_INTERVAL * SAMPLE_WINDOW, 1)}


def high_pressure_state(session_id):
    """趋势 + 持续时间判定：90% 以下不告警，高位需持续满 120 秒且未回落。"""
    with LOCK:
        w = list(SAMPLES.get(session_id, []))
    if len(w) < 2:
        return {"status": "skipped", "reason": "真实样本不足，无法判定 120 秒持续高位", "duration": 0}
    # 仅要求至少一个主信号（内存占比 / 负载比）可读；PSI/load1 在无 PSI 的 Android 上缺失属正常，不作为硬性前置
    has_mem = any(x.get("memUsedRatio") is not None for x in w)
    has_load = any(x.get("loadRatio") is not None for x in w)
    if not (has_mem or has_load):
        return {"status": "skipped", "reason": "关键输入 unavailable（可用内存占比 / 负载比）",
                "duration": 0}
    tr = sample_trend_trend_only(w)
    now = w[-1]["ts"]
    high = [x for x in w if (x.get("memUsedRatio") is not None and x["memUsedRatio"] >= HIGH_RATIO) or
            (x.get("loadRatio") is not None and x["loadRatio"] >= HIGH_RATIO)]
    if not high:
        return {"status": "ok", "matched": False, "reason": "占用未达 90%", "duration": 0,
                "inputs": {"highRatio": HIGH_RATIO, "latest": w[-1]}, "trend": tr}
    start = high[0]["ts"]
    duration = now - start
    # 必须全程高位（不允许中间回落到 90% 以下），否则按短时尖峰处理
    idx = next((i for i, x in enumerate(w) if x["ts"] >= start), len(w) - 1)
    continuous = all((x.get("memUsedRatio") is not None and x["memUsedRatio"] >= HIGH_RATIO) or
                     (x.get("loadRatio") is not None and x["loadRatio"] >= HIGH_RATIO)
                     for x in w[idx:])
    mem_slope = tr.get("memUsedRatio", {}).get("slope")
    load_slope = tr.get("load1", {}).get("slope")
    not_recovering = (mem_slope is not None and mem_slope >= 0) or (load_slope is not None and load_slope >= 0)
    matched = continuous and duration >= HIGH_PRESSURE_SECONDS and not_recovering
    return {"status": "ok", "matched": matched, "duration": round(duration, 2),
            "requiredSeconds": HIGH_PRESSURE_SECONDS, "continuous": continuous,
            "notRecovering": not_recovering,
            "inputs": {"memUsedRatio": w[-1].get("memUsedRatio"), "load1": w[-1].get("load1"),
                       "loadRatio": w[-1].get("loadRatio"), "lowMemFlag": w[-1].get("lowMemFlag"),
                       "psiMem": w[-1].get("psiMem"), "highRatio": HIGH_RATIO},
            "trend": tr,
            "reason": None if matched else ("短时尖峰/持续不足 120 秒" if continuous else
                                            "高位中途回落，按短时尖峰处理")}


def sample_trend_trend_only(w):
    """只基于窗口内采样点算斜率，不额外读系统接口。"""
    out = {}
    for k in ("memUsedRatio", "memAvailable", "load1", "cpuUsage"):
        pts = [(x["ts"], x[k]) for x in w if x.get(k) is not None]
        if len(pts) >= 2 and pts[-1][0] - pts[0][0] > 0:
            out[k] = {"first": pts[0][1], "last": pts[-1][1],
                      "slope": round((pts[-1][1] - pts[0][1]) / (pts[-1][0] - pts[0][0]), 6),
                      "samples": len(pts)}
        else:
            out[k] = {"status": "unavailable", "reason": "有效样本不足"}
    return out


def evaluate_rules(session_id, sample=None):
    """基于轻采真实输入、趋势与任务状态产生判定；关键输入 unavailable 输出 skipped。"""
    s = sample or sample_trend(session_id)
    light = s["sample"]
    sw = {e["id"]: e["value"] for e in registry_view(session_id, "SW")}
    tr = track_tasks(session_id)
    tasks = tr.get("tasks") or []
    rules = []

    # RULE-MEM-PRESSURE：SW-MODE 真实消费点，档位改变生效下限，影响是否调度动作
    total, avail = light.get("memTotal"), light.get("memAvailable")
    floor = sw.get("SW-MEM-FLOOR")
    mode = sw.get("SW-MODE")
    mode_factor = {"eco": 1.5, "balanced": 1.0, "turbo": 0.7}.get(mode, 1.0)
    effective_floor = max(0.05, min(0.50, (floor if floor is not None else 0.15) * mode_factor))
    slope = s["trend"].get("memAvailable", {})
    if None not in (total, avail, effective_floor) and slope.get("status") != "unavailable":
        matched = avail < total * effective_floor and slope["slope"] < 0
        rules.append({
            "ruleId": "RULE-MEM-PRESSURE",
            "input": {"HW-MEM-TOTAL": total, "HW-MEM-AVAILABLE": avail,
                      "SW-MEM-FLOOR": floor, "SW-MODE": mode,
                      "modeFactor": mode_factor, "effectiveFloor": effective_floor,
                      "trend": slope},
            "matched": matched,
            "actions": ([{"tlId": "TL-DEGRADE", "params": {"reason": "RULE-MEM-PRESSURE"}},
                         {"tlId": "TL-ALERT", "params": {"level": "warn", "message": "内存低于可用下限且持续下降"}}]
                        if matched else []),
        })
    else:
        rules.append({"ruleId": "RULE-MEM-PRESSURE", "matched": False,
                      "skipped": True, "reason": "输入 unavailable（HW-MEM / SW-MEM-FLOOR / 趋势）"})

    # RULE-HIGH-PRESSURE：唯一告警入口，趋势 + 120 秒持续高位，不看单点峰值
    hp = high_pressure_state(session_id)
    if hp["status"] == "skipped":
        rules.append({"ruleId": "RULE-HIGH-PRESSURE", "matched": False,
                      "skipped": True, "reason": hp["reason"], "input": {"trend": s["trend"]}})
    else:
        append_event(session_id, "high_pressure_judgement", {
            "ruleId": "RULE-HIGH-PRESSURE", "matched": hp["matched"],
            "duration": hp["duration"], "inputs": hp.get("inputs"), "reason": hp.get("reason")})
        rules.append({
            "ruleId": "RULE-HIGH-PRESSURE",
            "input": {"highRatio": HIGH_RATIO, "requiredSeconds": HIGH_PRESSURE_SECONDS,
                      "duration": hp["duration"], "continuous": hp.get("continuous"),
                      "notRecovering": hp.get("notRecovering"),
                      "values": hp.get("inputs"), "trend": hp.get("trend")},
            "matched": hp["matched"],
            "actions": ([{"tlId": "TL-PROMPT", "params": {}},
                         {"tlId": "TL-ALERT", "params": {
                             "level": "warn", "message": "内存/负载高位持续 %.0f 秒且趋势未回落" % hp["duration"]}}]
                        if hp["matched"] else []),
        })

    # RULE-TASK-STALL
    stalled = [t for t in tasks if t.get("stalled")]
    if sw.get("SW-STALL") is not None:
        rules.append({
            "ruleId": "RULE-TASK-STALL",
            "input": {"SW-STALL": sw["SW-STALL"], "stalledTasks": [t["taskId"] for t in stalled]},
            "matched": bool(stalled),
            "actions": ([{"tlId": "TL-RESTART", "params": {"taskId": stalled[0]["taskId"]}}]
                        if stalled else []),
        })
    else:
        rules.append({"ruleId": "RULE-TASK-STALL", "matched": False,
                      "skipped": True, "reason": "SW-STALL 未配置"})

    # RULE-TASK-OOM
    oom = [t for t in tasks if t.get("category") == "oom"]
    rules.append({
        "ruleId": "RULE-TASK-OOM",
        "input": {"oomTasks": [t["taskId"] for t in oom]},
        "matched": bool(oom),
        "actions": ([{"tlId": "TL-ALERT", "params": {"level": "critical", "message": "任务被 OOM 终止"}},
                     {"tlId": "TL-RESTART", "params": {"taskId": oom[0]["taskId"]}}]
                    if oom else []),
    })

    return {"sessionId": session_id, "ts": round(time.time(), 3),
            "sample": s["sample"], "trend": s["trend"], "rules": rules}


def _cooldown_ok(session_id, rule_id, cooldown):
    if cooldown is None:
        return True
    last = SW_LAST.get((session_id, rule_id))
    return last is None or (time.time() - last) >= cooldown


def apply_decisions(session_id, evaluation, source="auto"):
    """把判定结果经注册表调度到真实 TL-* handler，并回写动作结果。"""
    cooldown = _sw_value(session_id, "SW-COOLDOWN")
    executed, skipped = [], []
    for rule in evaluation.get("rules", []):
        if not rule.get("matched"):
            continue
        if source == "auto" and _sw_value(session_id, "SW-AUTO") is not True:
            skipped.append({"ruleId": rule["ruleId"], "reason": "SW-AUTO 未开启"})
            continue
        if not _cooldown_ok(session_id, rule["ruleId"], cooldown):
            skipped.append({"ruleId": rule["ruleId"], "reason": "SW-COOLDOWN 冷却中"})
            continue
        for act in rule.get("actions", []):
            params = dict(act.get("params") or {})
            if params.get("taskId") is None:
                params.pop("taskId", None)
            res = execute_action(session_id, act["tlId"], params, source=source,
                                 reason="rule " + rule["ruleId"])
            executed.append({"ruleId": rule["ruleId"], "tlId": act["tlId"], "result": res})
        SW_LAST[(session_id, rule["ruleId"])] = time.time()
    return {"sessionId": session_id, "ts": round(time.time(), 3),
            "executed": executed, "skipped": skipped}


# ---- 固定顺序降级链（并发 -> 档位 -> 非必要缓存 -> checkpoint -> 挂起；最后才由用户终止） ----

DEGRADE_ORDER = ["降并发 SW-CONC", "降性能档位 SW-MODE", "非必要缓存写入", "落 checkpoint", "挂起等待用户"]


def degrade_chain(session_id, reason="resource_pressure"):
    """每次调用真实推进一级；防抖冷却 + 真实注册表写入/执行入口，不伪造降级。"""
    now = time.time()
    cooldown = _sw_value(session_id, "SW-COOLDOWN")
    last = DEGRADE_LAST.get(session_id)
    if cooldown and last and now - last < cooldown:
        return {"ok": False, "status": "cooldown", "summary": None,
                "detail": {"reason": "降级冷却中，避免反复触发", "cooldown": cooldown,
                           "elapsed": round(now - last, 2)}}
    if _paused(session_id):
        return {"ok": False, "status": "paused", "summary": None,
                "detail": {"reason": "已进入挂起等待用户，降级链不再推进（未终止任务）"}}
    sw = {e["id"]: e["value"] for e in registry_view(session_id, "SW")}
    stage = DEGRADE_STAGE.get(session_id, 0) + 1
    step = None
    while stage <= len(DEGRADE_ORDER) and step is None:
        if stage == 1:
            cur = sw.get("SW-CONC")
            if cur is not None and int(cur) > 1:
                target = max(1, int(cur) // 2)
                step = {"stage": 1, "name": DEGRADE_ORDER[0], "id": "SW-CONC",
                        "from": cur, "to": target,
                        "write": set_sw(session_id, "SW-CONC", target, reason="degrade_stage_1")}
        elif stage == 2:
            mode = sw.get("SW-MODE")
            if mode in ("turbo", "balanced"):
                target = "balanced" if mode == "turbo" else "eco"
                step = {"stage": 2, "name": DEGRADE_ORDER[1], "id": "SW-MODE",
                        "from": mode, "to": target,
                        "write": set_sw(session_id, "SW-MODE", target, reason="degrade_stage_2")}
        elif stage == 3:
            writes = [set_sw(session_id, eid, False, reason="degrade_stage_3")
                      for eid in ("SW-CACHE-TMPFS", "SW-CACHE-CCACHE") if sw.get(eid) is True]
            step = {"stage": 3, "name": DEGRADE_ORDER[2], "id": "SW-CACHE-*",
                    "writes": writes,
                    "cacheResult": execute_action(session_id, "TL-CACHE", {}, source="auto",
                                                  reason="degrade_stage_3")}
        elif stage == 4:
            cp = checkpoint_state(session_id, None, {"reason": "degrade_stage_4"})
            if cp["ok"]:
                step = {"stage": 4, "name": DEGRADE_ORDER[3], "id": "TL-CHECKPOINT",
                        "checkpointId": cp["detail"]["checkpointId"]}
        elif stage == 5:
            tid = _active_task_id(session_id)
            step = {"stage": 5, "name": DEGRADE_ORDER[4], "id": "TL-PAUSE",
                    "pauseResult": execute_action(session_id, "TL-PAUSE",
                                                  {"taskId": tid, "reason": "degrade_stage_5"},
                                                  source="auto", reason="degrade_stage_5")}
        if step is None:
            stage += 1
    if step is None:
        return {"ok": False, "status": "exhausted", "summary": None,
                "detail": {"reason": "降级链已走到挂起阶段，不再推进；终止需用户显式操作"}}
    DEGRADE_STAGE[session_id] = stage
    DEGRADE_LAST[session_id] = now
    append_event(session_id, "degrade_step", {"sessionId": session_id, "reason": reason, "step": step})
    return {"ok": True, "status": "ok", "summary": "stage=%d %s" % (step["stage"], step["name"]),
            "detail": step}


def tl_degrade(session_id, params):
    return degrade_chain(session_id, str(params.get("reason") or "rule"))


def rules_view(session_id, evaluation=None):
    """固定规则清单 + 当前真实判定；供前端只读展示，不允许改名称/新增/删除。"""
    ev = evaluation or evaluate_rules(session_id)
    by_id = {r["ruleId"]: r for r in ev["rules"]}
    out = []
    for spec in FIXED_RULES:
        cur = by_id.get(spec["ruleId"], {})
        out.append({"ruleId": spec["ruleId"], "name": spec["name"],
                    "inputs": spec["inputs"], "actions": spec["actions"],
                    "matched": bool(cur.get("matched")), "skipped": bool(cur.get("skipped")),
                    "reason": cur.get("reason"), "input": cur.get("input"),
                    "sessionId": session_id, "deletable": False, "editable": False})
    return {"ok": True, "sessionId": session_id, "fixed": True,
            "degradeOrder": DEGRADE_ORDER, "rules": out}


# ---- SW-* / RO-* / TL-* 真实处理函数 ----

def _sw_handler_factory(entry_id):
    def fn(session_id, params):
        val = params.get("value")
        if val is None:
            return {"ok": False, "status": "unavailable", "summary": "缺少 value", "id": entry_id}
        bound = dict(REGISTRY[entry_id]["range"])
        if entry_id == "SW-CONC":
            cores = _ro_value("RO-CPU-CORES")
            if cores:
                bound["max"] = cores * 4
        r = set_sw(session_id, entry_id, val, reason=str(params.get("reason") or "handler"))
        if not r["ok"]:
            r["status"] = "rejected"
        else:
            r["status"] = "ok"
            r["summary"] = "%s=%s" % (entry_id, val)
        return r
    fn.__name__ = REGISTRY[entry_id]["handler"]
    return fn


def _ro_handler_factory(entry_id):
    def fn(session_id, params):
        val = _ro_value(entry_id)
        return {"ok": val is not None, "status": "ok" if val is not None else "unavailable",
                "summary": "%s=%s" % (entry_id, val) if val is not None else None,
                "value": val, "writable": False, "id": entry_id}
    fn.__name__ = REGISTRY[entry_id]["handler"]
    return fn


def tl_exec_command(session_id, params):
    host = _host()
    cmds = params.get("commands") or []
    if isinstance(cmds, str):
        cmds = [cmds]
    if not host or not cmds:
        return {"ok": False, "status": "unavailable", "summary": None,
                "detail": "host 或 commands 不可用"}
    if _paused(session_id):
        return {"ok": False, "status": "paused", "summary": None,
                "detail": "会话已有挂起任务，停止派发新指令（未杀进程、未清产物）"}
    # SW-WRITE-TIMEOUT / SW-WRITE-UNLIMITED 真实消费点
    configured = _sw_value(session_id, "SW-WRITE-TIMEOUT")
    unlimited = _sw_value(session_id, "SW-WRITE-UNLIMITED") is True
    timeout = MAX_EXEC_TIMEOUT if unlimited else max(1, min(
        int(configured if configured is not None else (params.get("timeout") or 20)),
        MAX_EXEC_TIMEOUT))
    results = []
    step_cp = None
    checkpoint_on = _sw_value(session_id, "SW-CHECKPOINT") is True
    seq_id = "exec-" + uuid.uuid4().hex[:8]
    for c in cmds:
        r = host.run_one(host.prepare_command(str(c)), timeout, session_id=session_id)
        results.append(r)
        # 每步完成写真实状态文件：中断后可按 completedSteps 续跑，已完成部分不重跑
        if checkpoint_on and len(cmds) > 1:
            step_cp = _write_checkpoint(session_id, seq_id, {"reason": "step_complete"},
                                        commands_override=cmds, completed_override=len(results))
    if step_cp:
        append_event(session_id, "checkpoint", {"checkpointId": step_cp["checkpointId"],
                                                "taskId": seq_id, "completedSteps": len(results),
                                                "totalSteps": len(cmds)})
    ok = all(x.get("exitCode") == 0 for x in results)
    summary = "exit=%s errorClass=%s" % (results[-1].get("exitCode"), results[-1].get("errorClass"))
    return {"ok": ok, "status": "ok", "summary": summary,
            "detail": {"results": results, "commandCount": len(results),
                       "timeout": timeout, "timeoutSource": "SW-WRITE-TIMEOUT",
                       "unlimited": unlimited, "unlimitedSource": "SW-WRITE-UNLIMITED",
                       "checkpointId": step_cp["checkpointId"] if step_cp else None,
                       "completedSteps": len(results)}}


def tl_start_background(session_id, params):
    host = _host()
    cmd = params.get("command")
    if not host or not cmd:
        return {"ok": False, "status": "unavailable", "summary": None, "detail": "host 或 command 不可用"}
    if _paused(session_id):
        return {"ok": False, "status": "paused", "summary": None,
                "detail": "会话已有挂起任务，停止派发新指令（未杀进程、未清产物）"}
    # SW-CONC / SW-CONC-UNLIMITED 真实消费点：限制本会话在跑任务派发，不杀已有任务
    limit = _sw_value(session_id, "SW-CONC")
    unlimited = _sw_value(session_id, "SW-CONC-UNLIMITED") is True
    running = [t for t, rec in (host.TASK_RECORDS or {}).items()
               if rec.get("status") == "running" and rec.get("sessionId") in (None, session_id)]
    if not unlimited and limit is not None and len(running) >= int(limit):
        return {"ok": False, "status": "concurrency_limited", "summary": None,
                "detail": {"id": "SW-CONC", "limit": limit, "running": len(running),
                           "runningTaskIds": running, "unlimited": unlimited}}
    timeout = max(5, min(int(params.get("timeout") or 1800), 7200))
    rec = host.start_background_task(host.prepare_command(str(cmd)), timeout, session_id)
    tid = rec["taskId"]
    TASK_STATES[_task_key(session_id, tid)] = {
        "taskId": tid, "sessionId": session_id, "status": "running",
        "pid": rec["pid"], "commands": [str(cmd)], "completedSteps": 0,
        "logFile": rec["logFile"], "startedAt": round(time.time(), 3),
    }
    cp = checkpoint_state(session_id, tid, {"reason": "task_registered"}) if \
        _sw_value(session_id, "SW-CHECKPOINT") is True else {"ok": False}
    append_event(session_id, "task_registered", {"taskId": tid, "pid": rec["pid"],
                                                  "sessionId": session_id, "status": "running"})
    return {"ok": True, "status": "ok", "summary": "taskId=%s pid=%s" % (tid, rec["pid"]),
            "detail": {"taskId": tid, "pid": rec["pid"], "pgid": rec["pgid"],
                       "logFile": rec["logFile"], "status": rec["status"],
                       "taskState": "running", "checkpointId": cp.get("detail", {}).get("checkpointId"),
                       "concurrencySource": "SW-CONC", "runningBefore": len(running)}}


def tl_cancel_task(session_id, params):
    host = _host()
    tid = params.get("taskId")
    if not host or not tid:
        return {"ok": False, "status": "unavailable", "summary": None, "detail": "host 或 taskId 不可用"}
    host.cancel_task(str(tid), reason="profile")
    return {"ok": True, "status": "ok", "summary": "cancelled=%s" % tid,
            "detail": {"taskId": tid}}


def tl_restart_task(session_id, params):
    host = _host()
    if not host:
        return {"ok": False, "status": "unavailable", "summary": None, "detail": "host 不可用"}
    tid = params.get("taskId")
    if tid:
        rec = (host.TASK_RECORDS or {}).get(str(tid))
        if not rec:
            return {"ok": False, "status": "unavailable", "summary": None,
                    "detail": "taskId 不存在于 TASK_RECORDS"}
        if rec.get("status") == "running":
            host.cancel_task(str(tid), reason="profile_restart")
        cmd = rec.get("command")
        if not cmd:
            return {"ok": False, "status": "unavailable", "summary": None,
                    "detail": "原任务无 command 记录，无法重启"}
        new = host.start_background_task(host.prepare_command(cmd),
                                         int(params.get("timeout") or 1800), session_id)
        return {"ok": True, "status": "ok",
                "summary": "restarted %s -> %s pid=%s" % (tid, new["taskId"], new["pid"]),
                "detail": {"oldTaskId": tid, "taskId": new["taskId"], "pid": new["pid"],
                           "logFile": new["logFile"], "command": cmd}}
    obj, code = host.apt_recover()
    return {"ok": code == 200 and bool(obj.get("ok")), "status": "ok",
            "summary": "apt_recover http=%s" % code, "detail": obj}


CACHE_WHITELIST = ("tmp/linren-cache", "root/.cache/linren")
# SW-CACHE-* 真实消费点：明确关闭的开关对应可再生子目录不清理；unavailable 不臆断。
CACHE_SUBDIR_BY_SW = {
    "SW-CACHE-CCACHE": "ccache",
    "SW-CACHE-TMPFS": "tmpfs",
    "SW-CACHE-DL": "dl-cache",
}


def _dir_bytes(path):
    total = 0
    for root, _, files in os.walk(path):
        for name in files:
            try:
                total += os.path.getsize(os.path.join(root, name))
            except OSError:
                pass
    return total


def _clean_dir(path, excluded):
    before = _dir_bytes(path)
    for name in os.listdir(path):
        if name in excluded:
            continue
        p = os.path.join(path, name)
        try:
            if os.path.isdir(p) and not os.path.islink(p):
                shutil.rmtree(p)
            else:
                os.remove(p)
        except OSError as exc:
            append_event("system", "permission_denied",
                         {"path": p, "category": "permission_denied", "errno": exc.errno})
    return before, _dir_bytes(path)


def tl_clear_cache(session_id, params):
    root = _guest_root()
    allowed = [os.path.normpath(os.path.join(root, rel)) for rel in CACHE_WHITELIST]
    target = params.get("path") or allowed[0]
    target = os.path.normpath(str(target))
    if target not in allowed:
        return {"ok": False, "status": "rejected", "summary": None,
                "detail": "仅允许清理白名单缓存路径", "allowed": allowed}
    if not os.path.isdir(target):
        return {"ok": False, "status": "unavailable", "summary": None,
                "detail": "缓存目录不存在，无真实可清理内容", "path": target}
    switches = {eid: _sw_value(session_id, eid) for eid in CACHE_SUBDIR_BY_SW}
    excluded = [sub for eid, sub in CACHE_SUBDIR_BY_SW.items() if switches[eid] is False]
    before, after = _clean_dir(target, excluded)
    return {"ok": True, "status": "ok", "summary": "freed=%d bytes" % (before - after),
            "detail": {"path": target, "beforeBytes": before, "afterBytes": after,
                       "freedBytes": before - after, "cacheSwitches": switches,
                       "excluded": excluded, "allowed": allowed}}


def cache_info(session_id):
    """真实缓存占用：只统计白名单可再生路径下 ccache / tmpfs / dl-cache 子目录。"""
    root = _guest_root()
    subdirs = {sub: 0 for sub in CACHE_SUBDIR_BY_SW.values()}
    paths = []
    for rel in CACHE_WHITELIST:
        p = os.path.normpath(os.path.join(root, rel))
        exists = os.path.isdir(p)
        entry = {"path": p, "exists": exists,
                 "bytes": _dir_bytes(p) if exists else 0, "subdirs": {}}
        if exists:
            for sub in subdirs:
                sp = os.path.join(p, sub)
                sb = _dir_bytes(sp) if os.path.isdir(sp) else 0
                entry["subdirs"][sub] = sb
                subdirs[sub] += sb
        paths.append(entry)
    switches = {eid: _sw_value(session_id, eid) for eid in CACHE_SUBDIR_BY_SW}
    return {"ok": True, "sessionId": session_id, "source": "白名单真实目录",
            "subdirs": subdirs, "totalBytes": sum(subdirs.values()),
            "paths": paths, "switches": switches}


def tl_alert(session_id, params):
    level = params.get("level") or "warn"
    message = str(params.get("message") or "")[:500]
    if level not in ("warn", "critical"):
        return {"ok": False, "status": "rejected", "summary": None, "detail": "invalid level"}
    # SW-ALERT 真实消费点：明确关闭时不落 alert 事件，改落 suppressed 事件
    if _sw_value(session_id, "SW-ALERT") is False:
        ev = append_event(session_id, "alert_suppressed", {"level": level, "message": message,
                                                            "id": "SW-ALERT"})
        return {"ok": False, "status": "suppressed", "summary": None,
                "detail": {"id": "SW-ALERT", "eventId": ev["eventId"]}}
    ev = append_event(session_id, "alert", {"level": level, "message": message,
                                            "source": params.get("source") or "api",
                                            "id": "SW-ALERT"})
    return {"ok": True, "status": "ok", "summary": "eventId=%s level=%s" % (ev["eventId"], level),
            "detail": {"event": ev}}


def tl_refresh_profile(session_id, params):
    entry = ensure_entry_context(session_id, force=True)
    return {"ok": True, "status": "ok", "summary": "profileId=%s" % entry["profile"]["profileId"],
            "detail": {"profileId": entry["profile"]["profileId"], "contextChars": len(entry["context"])}}


def tl_self_heal(session_id, params):
    ev = evaluate_rules(session_id)
    if params.get("dryRun"):
        return {"ok": True, "status": "ok", "summary": "dryRun rules=%d matched=%d" % (
            len(ev["rules"]), sum(1 for r in ev["rules"] if r.get("matched"))),
            "detail": {"evaluation": ev, "dispatch": None}}
    dispatch_res = apply_decisions(session_id, ev, source=str(params.get("source") or "api"))
    return {"ok": True, "status": "ok",
            "summary": "executed=%d skipped=%d" % (len(dispatch_res["executed"]), len(dispatch_res["skipped"])),
            "detail": {"evaluation": ev, "dispatch": dispatch_res}}


def tl_task_heartbeat(session_id, params):
    return {"ok": True, "status": "ok", "summary": "tasks=%d" % len(TRACKED),
            "detail": track_tasks(session_id)}


# ---------------------------------------------------------------------------
# 任务状态机：running / paused(等待用户) / resumed / failed / killed
# 挂起不杀：停止派发新指令、保留现场与产物；恢复优先按 checkpoint 续跑
# ---------------------------------------------------------------------------

NO_DISTURB = {}        # sessionId -> 不再打扰截止时间
DEGRADE_LAST = {}      # sessionId -> 上次降级时间（防抖冷却）
DEGRADE_STAGE = {}     # sessionId -> 已推进到的降级阶段

# 固定名称的自愈规则：禁止删除/新增，处置动作固定为重启服务/清缓存/告警
FIXED_RULES = [
    {"ruleId": "RULE-MEM-PRESSURE", "name": "内存压力降级",
     "inputs": ["HW-MEM-TOTAL", "HW-MEM-AVAILABLE", "SW-MEM-FLOOR", "SW-MODE", "trend"],
     "actions": ["TL-DEGRADE", "TL-ALERT"]},
    {"ruleId": "RULE-HIGH-PRESSURE", "name": "持续高位临界提示",
     "inputs": ["memUsedRatio", "load1", "loadRatio", "lowMemFlag", "trend"],
     "actions": ["TL-PROMPT", "TL-ALERT"]},
    {"ruleId": "RULE-TASK-STALL", "name": "任务停滞重启服务",
     "inputs": ["SW-STALL", "stalledTasks"], "actions": ["TL-RESTART"]},
    {"ruleId": "RULE-TASK-OOM", "name": "任务退出归类与重启",
     "inputs": ["oomTasks"], "actions": ["TL-ALERT", "TL-RESTART"]},
]


def _task_key(session_id, task_id):
    return (session_id, str(task_id))


def _active_task_id(session_id):
    host = _host()
    if host:
        items = list((host.TASK_RECORDS or {}).items())
        for tid, rec in reversed(items):
            if rec.get("sessionId") in (None, session_id) and rec.get("status") == "running":
                return tid
    own = [s for (sid, _), s in TASK_STATES.items() if sid == session_id]
    return own[-1].get("taskId") if own else None


def _paused(session_id):
    return [s for (sid, _), s in TASK_STATES.items()
            if sid == session_id and s.get("status") == "paused"]


def _cp_path(session_id):
    return CHECKPOINT_DIR / (_safe_sid(session_id) + ".json")


def _read_checkpoint(session_id):
    path = _cp_path(session_id)
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_checkpoint(session_id, task_id, extra=None,
                      commands_override=None, completed_override=None):
    host = _host()
    rec = (host.TASK_RECORDS or {}).get(str(task_id)) if host else None
    rec = rec or {}
    st = TASK_STATES.get(_task_key(session_id, task_id), {})
    log = rec.get("logFile")
    try:
        log_mtime = os.path.getmtime(log) if log and os.path.isfile(log) else None
    except OSError:
        log_mtime = None
    commands = commands_override if commands_override is not None else (
        st.get("commands") or ([rec.get("command")] if rec.get("command") else []))
    cp = {
        "checkpointId": "cp-" + uuid.uuid4().hex[:10],
        "sessionId": session_id,
        "taskId": str(task_id),
        "pid": rec.get("pid"), "pgid": rec.get("pgid"),
        "command": rec.get("command"),
        "commands": [c for c in commands if c],
        "completedSteps": int(completed_override if completed_override is not None
                              else st.get("completedSteps", 0)),
        "logFile": log, "logSize": _size_of(log) if log else None,
        "lastOutputAt": round(log_mtime, 3) if log_mtime else (TRACKED.get(str(task_id)) or {}).get("lastOutputAt"),
        "phase": rec.get("phase") or st.get("phase"),
        "processAlive": bool(_proc_status(rec.get("pid"))) if rec.get("pid") else False,
        "status": st.get("status") or rec.get("status"),
        "createdAt": round(time.time(), 3),
        "source": "linren-agent.TASK_RECORDS + logFile + /proc/<pid>/status",
    }
    if extra:
        cp["trigger"] = extra
    CHECKPOINT_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _cp_path(session_id).with_suffix(".tmp")
    tmp.write_text(json.dumps(cp, ensure_ascii=False), encoding="utf-8")
    os.replace(str(tmp), str(_cp_path(session_id)))
    return cp


def checkpoint_state(session_id, task_id=None, extra=None):
    """SW-CHECKPOINT 真实消费点：把已完成步骤、日志进度与现场落盘。"""
    if _sw_value(session_id, "SW-CHECKPOINT") is not True:
        return {"ok": False, "status": "unavailable",
                "reason": "SW-CHECKPOINT 未开启或未配置，不落 checkpoint"}
    tid = task_id or _active_task_id(session_id)
    if not tid:
        return {"ok": False, "status": "unavailable", "reason": "无在跑任务，无可落盘现场"}
    cp = _write_checkpoint(session_id, tid, extra)
    append_event(session_id, "checkpoint", {"checkpointId": cp["checkpointId"],
                                            "taskId": cp["taskId"], "completedSteps": cp["completedSteps"],
                                            "logSize": cp["logSize"], "processAlive": cp["processAlive"]})
    return {"ok": True, "status": "ok", "summary": "checkpoint=%s steps=%d" % (
        cp["checkpointId"], cp["completedSteps"]), "detail": cp}


def tl_checkpoint(session_id, params):
    return checkpoint_state(session_id, params.get("taskId"),
                            {"reason": str(params.get("reason") or "api")})


def tl_prompt(session_id, params):
    """临界提示：记录触发指标、时间、任务 id；不杀任务、不重启、不清产物。"""
    if time.time() < NO_DISTURB.get(session_id, 0):
        return {"ok": False, "status": "suppressed", "summary": None,
                "detail": "用户已选择继续，不再打扰"}
    hp = high_pressure_state(session_id)
    tid = params.get("taskId") or _active_task_id(session_id)
    if hp.get("status") != "ok" or not hp.get("matched") or not tid:
        return {"ok": False, "status": "unavailable", "summary": None,
                "detail": {"reason": "120 秒持续高位判定未成立或无在跑任务",
                           "judgement": hp, "taskId": tid}}
    now = time.time()
    pending = {
        "sessionId": session_id, "taskId": str(tid), "createdAt": round(now, 3),
        "deadline": round(now + PENDING_TTL, 3), "ttl": PENDING_TTL,
        "metrics": hp.get("inputs"), "duration": hp.get("duration"),
        "requiredSeconds": HIGH_PRESSURE_SECONDS, "checkpointRequired": True,
    }
    PENDING[session_id] = pending
    append_event(session_id, "prompt_shown", pending)
    return {"ok": True, "status": "ok", "summary": "prompt task=%s" % tid,
            "detail": pending}


def tl_prompt_continue(session_id, params):
    """用户点继续：尊重选择，不再打扰，维持运行。"""
    p = PENDING.pop(session_id, None)
    tid = str(params.get("taskId") or (p or {}).get("taskId") or _active_task_id(session_id) or "")
    if not tid:
        return {"ok": False, "status": "unavailable", "summary": None,
                "detail": "无在跑任务，无法维持运行"}
    NO_DISTURB[session_id] = time.time() + HIGH_PRESSURE_SECONDS
    st = TASK_STATES.setdefault(_task_key(session_id, tid), {"taskId": tid, "sessionId": session_id,
                                                              "status": "running"})
    st["status"] = "running"
    st["resumedAt"] = round(time.time(), 3)
    ev = append_event(session_id, "user_continue", {"taskId": tid, "noDisturbUntil": NO_DISTURB[session_id]})
    return {"ok": True, "status": "ok", "summary": "continued=%s" % tid,
            "detail": {"taskId": tid, "noDisturbUntil": NO_DISTURB[session_id],
                       "eventId": ev["eventId"], "killed": False, "restarted": False}}


def tl_pause_task(session_id, params):
    """挂起不杀：先落 checkpoint，再停止派发；不终止进程、不删产物、不重启。"""
    tid = str(params.get("taskId") or (PENDING.get(session_id) or {}).get("taskId")
              or _active_task_id(session_id) or "")
    if not tid:
        return {"ok": False, "status": "unavailable", "summary": None, "detail": "无可挂起任务"}
    cp = checkpoint_state(session_id, tid,
                          {"reason": str(params.get("reason") or "user_absent"),
                           "metrics": (PENDING.get(session_id) or {}).get("metrics")})
    # 与真实后台任务状态机同步：SIGSTOP 进程组 + 落 agent checkpoint
    host = _host()
    host_pause = None
    if host and hasattr(host, "pause_task"):
        host_pause = host.pause_task(str(tid), reason=str(params.get("reason") or "user_absent"))
        if host_pause and host_pause.get("ok") and not cp.get("ok"):
            cp = {"ok": True, "status": "ok", "detail": host_pause.get("checkpoint")}
    if not cp["ok"]:
        return {"ok": False, "status": "unavailable", "summary": None,
                "detail": "挂起前 checkpoint 失败：" + cp["reason"]}
    c = cp["detail"]
    st = TASK_STATES.setdefault(_task_key(session_id, tid),
                                {"taskId": tid, "sessionId": session_id, "commands": c["commands"]})
    st.update({"status": "paused", "pausedAt": round(time.time(), 3),
               "checkpointId": c["checkpointId"], "commands": c["commands"],
               "completedSteps": c["completedSteps"], "logFile": c["logFile"],
               "logSize": c["logSize"], "pid": c["pid"], "pauseReason": params.get("reason") or "user_absent"})
    PENDING.pop(session_id, None)
    append_event(session_id, "task_paused", {"taskId": tid, "checkpointId": c["checkpointId"],
                                             "processAlive": c["processAlive"],
                                             "completedSteps": c["completedSteps"]})
    return {"ok": True, "status": "ok",
            "summary": "paused=%s checkpoint=%s" % (tid, c["checkpointId"]),
            "detail": {"taskId": tid, "status": "paused", "checkpoint": c,
                       "hostPause": host_pause,
                       "killed": False, "restarted": False, "dispatchStopped": True}}


def tl_resume_task(session_id, params):
    """恢复：进程存活直接解除派发；被系统回收则按 checkpoint 跳过已完成步骤续跑。"""
    tid = str(params.get("taskId") or "")
    host = _host()
    if host and hasattr(host, "resume_task") and tid:
        hr = host.resume_task(tid)
        if hr.get("ok"):
            append_event(session_id, "task_resumed", {
                "taskId": tid, "status": "resumed", "replayed": bool(hr.get("replayed")),
                "newTaskId": (hr.get("task") or {}).get("taskId")})
            return {"ok": True, "status": "ok",
                    "summary": "resumed=%s" % tid, "detail": hr}
        return {"ok": False, "status": hr.get("status", "unavailable"),
                "summary": None, "detail": hr.get("detail") or hr.get("error")}
    cp = _read_checkpoint(session_id)
    if not cp or (tid and cp.get("taskId") != tid):
        return {"ok": False, "status": "unavailable", "summary": None,
                "detail": "无对应 checkpoint，无法按断点恢复"}
    tid = cp["taskId"]
    PENDING.pop(session_id, None)
    host = _host()
    alive = bool(cp.get("pid") and host and _proc_status(cp["pid"]))
    st = TASK_STATES.setdefault(_task_key(session_id, tid),
                                {"taskId": tid, "sessionId": session_id,
                                 "commands": cp.get("commands") or []})
    st["resumedAt"] = round(time.time(), 3)
    skipped = int(cp.get("completedSteps") or 0)
    remaining = [c for c in (cp.get("commands") or [])[skipped:] if c]
    if alive:
        st["status"] = "resumed"
        append_event(session_id, "task_resumed", {"taskId": tid, "processAlive": True,
                                                  "skippedSteps": skipped, "replayed": False})
        return {"ok": True, "status": "ok", "summary": "resumed=%s alive" % tid,
                "detail": {"taskId": tid, "status": "resumed", "processAlive": True,
                           "skippedSteps": skipped, "replayed": False, "killed": False}}
    if not remaining or not host:
        return {"ok": False, "status": "unavailable", "summary": None,
                "detail": "进程已被回收且 checkpoint 无剩余步骤，无法续跑（未伪造恢复）"}
    cmd = " && ".join(remaining)
    new = host.start_background_task(host.prepare_command(cmd),
                                     MAX_EXEC_TIMEOUT, session_id)
    TASK_STATES[_task_key(session_id, new["taskId"])] = {
        "taskId": new["taskId"], "sessionId": session_id, "status": "resumed",
        "commands": cp.get("commands") or [], "completedSteps": len(cp.get("commands") or []),
        "resumedFrom": tid, "checkpointId": cp["checkpointId"], "resumedAt": round(time.time(), 3),
    }
    st["status"] = "resumed"
    append_event(session_id, "task_resumed", {"taskId": tid, "newTaskId": new["taskId"],
                                              "processAlive": False, "skippedSteps": skipped,
                                              "remainingSteps": len(remaining), "replayed": True})
    return {"ok": True, "status": "ok", "summary": "resumed=%s -> %s" % (tid, new["taskId"]),
            "detail": {"taskId": tid, "newTaskId": new["taskId"], "status": "resumed",
                       "processAlive": False, "skippedSteps": skipped,
                       "remainingCommands": remaining, "replayed": True}}


def pending_view(session_id):
    """等待用户提示；超时按未操作自动挂起（不杀不重启）。"""
    p = PENDING.get(session_id)
    auto = None
    if p and time.time() > p["deadline"]:
        auto = tl_pause_task(session_id, {"taskId": p["taskId"], "reason": "prompt_timeout"})
        p = None
    paused = _paused(session_id)
    return {"ok": True, "sessionId": session_id, "pending": p, "autoPaused": auto,
            "paused": paused, "checkpoint": _read_checkpoint(session_id),
            "states": task_states_view(session_id)}


def task_states_view(session_id):
    return [dict(v) for (sid, _), v in TASK_STATES.items() if sid == session_id]


def _init_handlers():
    if HANDLERS:
        return
    _init_registry()
    for eid, spec in REGISTRY.items():
        if spec["group"] == "SW":
            HANDLERS[eid] = _sw_handler_factory(eid)
        elif spec["group"] == "RO":
            HANDLERS[eid] = _ro_handler_factory(eid)
    HANDLERS.update({
        "tl_exec_command": tl_exec_command,
        "tl_start_background": tl_start_background,
        "tl_cancel_task": tl_cancel_task,
        "tl_restart_task": tl_restart_task,
        "tl_clear_cache": tl_clear_cache,
        "tl_alert": tl_alert,
        "tl_refresh_profile": tl_refresh_profile,
        "tl_self_heal": tl_self_heal,
        "tl_task_heartbeat": tl_task_heartbeat,
        "tl_prompt": tl_prompt,
        "tl_prompt_continue": tl_prompt_continue,
        "tl_checkpoint": tl_checkpoint,
        "tl_pause_task": tl_pause_task,
        "tl_resume_task": tl_resume_task,
        "tl_degrade": tl_degrade,
    })


def execute_action(session_id, tl_id, params=None, source="api", reason=""):
    _init_handlers()
    spec = REGISTRY.get(tl_id)
    if not spec or spec["group"] != "TL":
        return {"ok": False, "status": "rejected", "summary": None,
                "error": "unknown TL entry", "tlId": tl_id}
    handler = HANDLERS.get(spec["handler"])
    if not callable(handler):
        return {"ok": False, "status": "unavailable", "summary": None,
                "error": "handler missing", "handler": spec["handler"]}
    try:
        res = handler(session_id, dict(params or {}))
    except Exception as exc:  # noqa: BLE001
        res = {"ok": False, "status": "error", "summary": None, "detail": str(exc)}
    res["tlId"] = tl_id
    res["handler"] = spec["handler"]
    res["sessionId"] = session_id
    res["source"] = source
    res["reason"] = reason
    res["ts"] = round(time.time(), 3)
    _record_last(session_id, tl_id, res)
    append_event(session_id, "action_result", res)
    if res.get("ok") is not True:
        append_event(session_id, "action_failure", {
            "tlId": tl_id, "category": _classify_action_failure(res),
            "status": res.get("status"), "detail": res.get("detail"),
            "sessionId": session_id, "source": source})
    return res


def _classify_action_failure(res):
    text = json.dumps(res.get("detail"), ensure_ascii=False) if not isinstance(res.get("detail"), str) \
        else str(res.get("detail"))
    if res.get("status") == "error" or "Traceback" in text:
        return "crash"
    if "Permission" in text or "EACCES" in text or "权限" in text:
        return "permission_denied"
    if res.get("status") in ("paused", "concurrency_limited", "cooldown", "suppressed", "blocked"):
        return "task_guard"
    return "failed"


# ---------------------------------------------------------------------------
# 第 6 步：进度跟踪链路（taskId/PID / 心跳 / 输出时间 / 停滞 / 归类 / 日志）
# ---------------------------------------------------------------------------

def _classify_exit(host, rc, stderr):
    if not host or rc is None:
        return {"status": "unavailable", "reason": "classify_error 或 exitCode 不可用"}
    try:
        return {"status": "ok", "errorClass": host.classify_error(rc, stderr or "", timeout=False),
                "signal": host.signal_of(rc)}
    except Exception as exc:  # noqa: BLE001
        return {"status": "unavailable", "reason": str(exc)}


def track_tasks(session_id=None):
    host = _host()
    if not host:
        return {"status": "unavailable", "reason": "host agent 未挂载", "tasks": None}
    now = time.time()
    stall_timeout = _sw_value(session_id, "SW-STALL") if session_id else None
    out = []
    for tid, rec in list((host.TASK_RECORDS or {}).items()):
        if session_id and rec.get("sessionId") not in (None, session_id):
            continue
        pid = rec.get("pid")
        st = _proc_status(pid) if pid else None
        log = rec.get("logFile")
        log_size = _size_of(log) if log else None
        try:
            log_mtime = os.path.getmtime(log) if log and os.path.isfile(log) else None
        except OSError:
            log_mtime = None
        prev = TRACKED.get(tid, {})
        last_output = log_mtime if log_mtime is not None else prev.get("lastOutputAt")
        if (log_size is not None and prev.get("lastLogSize") is not None
                and log_size > prev["lastLogSize"]):
            last_output = now
        heartbeat = now if st else prev.get("lastHeartbeatAt")
        status = rec.get("status")
        if status == "running":
            category = "running"
        else:
            cls = _classify_exit(host, rec.get("exitCode"), "")
            ec = cls.get("errorClass")
            category = {"killed_oom": "oom", "timeout_cancelled": "timeout",
                        "signal_terminated": "signal", "interrupted": "interrupted"}.get(ec, "exited")
        stalled = bool(status == "running" and stall_timeout is not None and
                       last_output is not None and (now - last_output) > stall_timeout)
        item = {
            "taskId": tid, "pid": pid, "pgid": rec.get("pgid"),
            "sessionId": rec.get("sessionId"), "command": rec.get("command"),
            "status": status, "phase": rec.get("phase"), "exitCode": rec.get("exitCode"),
            "logFile": log, "processAlive": bool(st),
            "processState": st.get("State") if st else None,
            "processVmRSS": st.get("VmRSS") if st else None,
            "heartbeatAt": heartbeat, "lastOutputAt": last_output,
            "lastLogSize": log_size, "stallTimeout": stall_timeout,
            "stalled": stalled, "category": category,
            "heartbeatSource": "/proc/%s/status" % pid if st else None,
            "outputSource": "logFile mtime/size" if log else None,
            "stateStatus": (TASK_STATES.get((session_id, tid)) or {}).get("status"),
            "checkpointId": (TASK_STATES.get((session_id, tid)) or {}).get("checkpointId"),
        }
        TRACKED[tid] = item
        sig = (item["status"], item["category"], item["stalled"], item["pid"], item["stateStatus"])
        if prev and (prev.get("status"), prev.get("category"), prev.get("stalled"),
                     prev.get("pid"), prev.get("stateStatus")) != sig and session_id:
            append_event(session_id, "task_transition", {
                "taskId": tid, "from": {k: prev.get(k) for k in ("status", "category", "stalled", "stateStatus")},
                "to": {k: item[k] for k in ("status", "category", "stalled", "stateStatus")},
                "pid": pid, "exitCode": item["exitCode"]})
        out.append(item)
    return {"status": "ok", "source": "linren-agent.TASK_RECORDS + /proc/<pid>/status + logFile",
            "updatedAt": round(now, 3), "tasks": out}


_SAMPLER_STARTED = False


def start_sampler():
    """真实后台采样线程：心跳上报、趋势样本、自动自愈判定。"""
    global _SAMPLER_STARTED
    if _SAMPLER_STARTED:
        return
    _SAMPLER_STARTED = True

    def loop():
        while True:
            try:
                for sid in list(ENTRY_CONTEXT.keys()):
                    sample_trend(sid)
                    track_tasks(sid)
                    # 用户未操作的临界提示到期自动挂起：不杀任务、不重启
                    if sid in PENDING:
                        pending_view(sid)
                    if _sw_value(sid, "SW-AUTO") is True:
                        ev = evaluate_rules(sid)
                        if any(r.get("matched") for r in ev["rules"]):
                            apply_decisions(sid, ev, source="auto")
            except Exception:  # noqa: BLE001
                pass
            time.sleep(SAMPLE_INTERVAL)

    t = threading.Thread(target=loop, name="linren-profile-sampler", daemon=True)
    t.start()


def _json(handler, obj, code=200):
    handler._json(obj, code)


# ---------------------------------------------------------------------------
# 通用文件工作区：手机文件的应用内副本，供 AI 读取；改名/删除只动副本
# ---------------------------------------------------------------------------

def _file_root(session_id):
    d = FILE_DIR / _safe_sid(session_id)
    d.mkdir(parents=True, exist_ok=True)
    return d


_NAME_SAFE_ASCII = set("._- ()[]+@!&'#~,;=%^{}")


def _seg_error(seg):
    """单段文件名校验：允许 Unicode 字母/数字与常见安全符号，拒绝控制字符与路径分隔符。"""
    if not seg:
        return "名称为空"
    if seg in (".", ".."):
        return "包含路径穿越段"
    if len(seg) > 128:
        return "单段名称超过 128 字符"
    for ch in seg:
        if ch.isascii():
            if ch.isalnum() or ch in _NAME_SAFE_ASCII:
                continue
            return "含不支持的字符 %r" % ch
        cat = unicodedata.category(ch)
        if cat[0] in ("L", "M", "N", "P", "S") or ch == " ":
            continue
        return "含控制或不可见字符 U+%04X" % ord(ch)
    return None


def _safe_rel_detail(name):
    """相对路径规范化；返回 (rel, error)。拒绝绝对路径、回溯与控制字符。"""
    raw = str(name or "").strip()
    if not raw:
        return None, "文件名为空"
    if "\x00" in raw:
        return None, "含空字节"
    raw = raw.replace("\\", "/")
    if raw.startswith("/"):
        return None, "不允许绝对路径"
    parts = []
    for p in raw.split("/"):
        if p == "" or p == ".":
            continue
        if p == "..":
            return None, "包含 .. 路径穿越"
        err = _seg_error(p)
        if err:
            return None, "段 %r %s" % (p[:40], err)
        parts.append(p)
    if not parts:
        return None, "文件名为空"
    return "/".join(parts), None


def _safe_rel(name):
    rel, _ = _safe_rel_detail(name)
    return rel


def _resolve_file(session_id, name):
    rel, err = _safe_rel_detail(name)
    if err:
        return None, None, "文件名不合法：" + err
    root = _file_root(session_id)
    path = root / rel
    try:
        if not path.resolve().is_relative_to(root.resolve()):
            return None, None, "路径越界"
    except (OSError, ValueError):
        return None, None, "路径不可解析"
    return path, rel, None


def _unique_rel(session_id, rel):
    """自动命名：同名副本追加 -1 / -2，不覆盖已有文件。"""
    root = _file_root(session_id)
    if not (root / rel).exists():
        return rel
    stem, ext = os.path.splitext(rel)
    for i in range(1, 1000):
        cand = "%s-%d%s" % (stem, i, ext)
        if not (root / cand).exists():
            return cand
    return None


def files_view(session_id):
    root = _file_root(session_id)
    out = []
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        st = path.stat()
        out.append({"name": str(path.relative_to(root)).replace(os.sep, "/"),
                    "size": st.st_size, "updatedAt": round(st.st_mtime, 3),
                    "path": str(path), "source": str(root)})
    return {"ok": True, "sessionId": session_id, "fileDir": str(root),
            "writable": os.access(str(root), os.W_OK), "count": len(out), "files": out}


def _file_event(session_id, kind, data):
    # 应用内副本变化后让进场画像缓存失效，下一次 AI 请求能拿到最新文件列表与内容
    ENTRY_CONTEXT.pop(session_id, None)
    return append_event(session_id, kind, data)


def file_import(session_id, name, content=None, content_b64=None, reason="import", keep_path=False):
    raw_name = str(name or "").strip()
    if not keep_path:
        # 手机导入的是单文件：丢弃路径部分，只校验最后一段；绝对路径与 .. 仍直接拒绝
        norm = raw_name.replace("\\", "/")
        if "\x00" in raw_name or norm.startswith("/") or ".." in norm.split("/"):
            return {"ok": False, "error": "文件名不合法：包含路径穿越或绝对路径",
                    "sessionId": session_id}
        raw_name = norm.rstrip("/").split("/")[-1]
    rel, err = _safe_rel_detail(raw_name)
    if err:
        return {"ok": False, "error": "文件名不合法：" + err, "sessionId": session_id}
    if isinstance(content_b64, str) and content_b64:
        try:
            data = base64.b64decode(content_b64, validate=True)
        except Exception:
            return {"ok": False, "error": "base64 内容不可解析", "sessionId": session_id}
    elif isinstance(content, str):
        data = content.encode("utf-8")
    else:
        return {"ok": False, "error": "无文件内容", "sessionId": session_id}
    if not data:
        return {"ok": False, "error": "空文件不落盘", "sessionId": session_id}
    if len(data) > FILE_MAX_BYTES:
        return {"ok": False, "error": "文件超过 %dMB 上限" % (FILE_MAX_BYTES // (1024 * 1024)),
                "sessionId": session_id}
    view = files_view(session_id)
    if view["count"] >= FILE_MAX_COUNT:
        return {"ok": False, "error": "应用内副本数量已达上限", "sessionId": session_id}
    target = _unique_rel(session_id, rel)
    if not target:
        return {"ok": False, "error": "自动命名失败", "sessionId": session_id}
    path = _file_root(session_id) / target
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    except PermissionError as e:
        _file_event(session_id, "permission_denied", {"category": "file_import", "detail": str(e), "name": target})
        return {"ok": False, "error": "无权限写入应用内副本", "sessionId": session_id}
    except OSError as e:
        _file_event(session_id, "action_failure", {"category": "file_import", "detail": str(e), "name": target})
        return {"ok": False, "error": str(e), "sessionId": session_id}
    _file_event(session_id, "file_import", {"name": target, "bytes": len(data),
                                            "reason": reason, "path": str(path), "scope": "app-copy-only"})
    return {"ok": True, "sessionId": session_id, "name": target,
            "size": len(data), "path": str(path), "autoNamed": target != rel,
            "originalName": rel, "scope": "app-copy-only"}


UPLOAD_DIR = PROFILE_DIR / "uploads"
UPLOAD_CHUNK_MAX = 900 * 1024  # 单片解码后上限，保证单次 HTTP 请求体不越过代理阈值


def _upload_part(session_id, upload_id):
    if not re.match(r"^[A-Za-z0-9_-]{6,64}$", str(upload_id or "")):
        return None
    return UPLOAD_DIR / _safe_sid(session_id) / (upload_id + ".part")


def file_upload_chunk(session_id, upload_id, name, index, total, content_b64, mode="import"):
    """分片上传：每片独立 base64 按序追加；最后一片落成应用内副本或覆盖保存。"""
    try:
        idx, tot = int(index), int(total)
    except Exception:
        return {"ok": False, "error": "分片序号不可解析", "sessionId": session_id}
    if tot < 1 or tot > 4096 or idx < 0 or idx >= tot:
        return {"ok": False, "error": "分片序号越界", "sessionId": session_id}
    if not isinstance(content_b64, str) or not content_b64:
        return {"ok": False, "error": "分片内容缺失", "sessionId": session_id}
    try:
        chunk = base64.b64decode(content_b64, validate=True)
    except Exception:
        return {"ok": False, "error": "base64 分片不可解析", "sessionId": session_id}
    if len(chunk) > UPLOAD_CHUNK_MAX:
        return {"ok": False, "error": "单个分片超过上限", "sessionId": session_id}
    rel, err = _safe_rel_detail(name)
    if err:
        return {"ok": False, "error": "文件名不合法：" + err, "sessionId": session_id}
    part = _upload_part(session_id, upload_id)
    if part is None:
        return {"ok": False, "error": "uploadId 不合法", "sessionId": session_id}
    try:
        part.parent.mkdir(parents=True, exist_ok=True)
        if idx == 0:
            part.write_bytes(chunk)
        elif part.is_file():
            with open(part, "ab") as fh:
                fh.write(chunk)
        else:
            return {"ok": False, "error": "分片顺序错误：缺少前序分片", "sessionId": session_id}
        size = part.stat().st_size
        if size > FILE_MAX_BYTES:
            part.unlink(missing_ok=True)
            return {"ok": False, "error": "文件超过 %dMB 上限" % (FILE_MAX_BYTES // (1024 * 1024)),
                    "sessionId": session_id}
        if idx < tot - 1:
            return {"ok": True, "sessionId": session_id, "pending": True,
                    "uploadId": upload_id, "received": idx + 1, "total": tot, "size": size}
        data = part.read_bytes()
        part.unlink(missing_ok=True)
    except OSError as e:
        return {"ok": False, "error": str(e), "sessionId": session_id}
    if mode == "save":
        path, rel2, rerr = _resolve_file(session_id, rel)
        if rerr:
            return {"ok": False, "error": rerr, "sessionId": session_id}
        if not path.is_file():
            return {"ok": False, "error": "应用内副本不存在", "sessionId": session_id}
        try:
            path.write_bytes(data)
        except PermissionError as e:
            _file_event(session_id, "permission_denied", {"category": "file_save", "detail": str(e), "name": rel2})
            return {"ok": False, "error": "无权限写入应用内副本", "sessionId": session_id}
        except OSError as e:
            _file_event(session_id, "action_failure", {"category": "file_save", "detail": str(e), "name": rel2})
            return {"ok": False, "error": str(e), "sessionId": session_id}
        _file_event(session_id, "file_save", {"name": rel2, "bytes": len(data), "path": str(path)})
        return {"ok": True, "sessionId": session_id, "name": rel2, "size": len(data)}
    if not data:
        return {"ok": False, "error": "空文件不落盘", "sessionId": session_id}
    view = files_view(session_id)
    if view["count"] >= FILE_MAX_COUNT:
        return {"ok": False, "error": "应用内副本数量已达上限", "sessionId": session_id}
    target = _unique_rel(session_id, rel)
    if not target:
        return {"ok": False, "error": "自动命名失败", "sessionId": session_id}
    path = _file_root(session_id) / target
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    except PermissionError as e:
        _file_event(session_id, "permission_denied", {"category": "file_import", "detail": str(e), "name": target})
        return {"ok": False, "error": "无权限写入应用内副本", "sessionId": session_id}
    except OSError as e:
        _file_event(session_id, "action_failure", {"category": "file_import", "detail": str(e), "name": target})
        return {"ok": False, "error": str(e), "sessionId": session_id}
    _file_event(session_id, "file_import", {"name": target, "bytes": len(data),
                                            "reason": "phone_import_chunked", "path": str(path),
                                            "scope": "app-copy-only"})
    return {"ok": True, "sessionId": session_id, "name": target, "size": len(data),
            "path": str(path), "autoNamed": target != rel, "originalName": rel,
            "scope": "app-copy-only"}


def file_content(session_id, name):
    path, rel, err = _resolve_file(session_id, name)
    if err:
        return {"ok": False, "error": err, "sessionId": session_id}
    if not path.is_file():
        return {"ok": False, "error": "应用内副本不存在", "sessionId": session_id}
    try:
        data = path.read_bytes()
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return {"ok": True, "sessionId": session_id, "name": rel, "size": path.stat().st_size,
                "binary": True, "content": None, "reason": "二进制文件，编辑器 unavailable"}
    except PermissionError as e:
        _file_event(session_id, "permission_denied", {"category": "file_content", "detail": str(e), "name": rel})
        return {"ok": False, "error": "无权限读取应用内副本", "sessionId": session_id}
    return {"ok": True, "sessionId": session_id, "name": rel,
            "size": len(data), "binary": False, "content": text, "path": str(path)}


def file_save(session_id, name, content):
    path, rel, err = _resolve_file(session_id, name)
    if err:
        return {"ok": False, "error": err, "sessionId": session_id}
    if not path.is_file() or not isinstance(content, str):
        return {"ok": False, "error": "副本不存在或内容不是文本", "sessionId": session_id}
    data = content.encode("utf-8")
    if len(data) > FILE_MAX_BYTES:
        return {"ok": False, "error": "文件超过 %dMB 上限" % (FILE_MAX_BYTES // (1024 * 1024)),
                "sessionId": session_id}
    try:
        path.write_bytes(data)
    except PermissionError as e:
        _file_event(session_id, "permission_denied", {"category": "file_save", "detail": str(e), "name": rel})
        return {"ok": False, "error": "无权限写入应用内副本", "sessionId": session_id}
    _file_event(session_id, "file_save", {"name": rel, "bytes": len(data), "path": str(path)})
    return {"ok": True, "sessionId": session_id, "name": rel, "size": len(data)}


def file_rename(session_id, name, new_name):
    path, rel, err = _resolve_file(session_id, name)
    if err:
        return {"ok": False, "error": err, "sessionId": session_id}
    target_rel, name_err = _safe_rel_detail(new_name)
    if not path.is_file():
        return {"ok": False, "error": "应用内副本不存在", "sessionId": session_id}
    if not target_rel:
        return {"ok": False, "error": "新名称不合法：" + (name_err or "无法解析"), "sessionId": session_id}
    if target_rel == rel:
        return {"ok": True, "sessionId": session_id, "name": rel, "unchanged": True}
    target_rel = _unique_rel(session_id, target_rel)
    target = _file_root(session_id) / target_rel
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        os.replace(str(path), str(target))
    except OSError as e:
        _file_event(session_id, "action_failure", {"category": "file_rename", "detail": str(e), "name": rel})
        return {"ok": False, "error": str(e), "sessionId": session_id}
    _file_event(session_id, "file_rename", {"from": rel, "to": target_rel, "scope": "app-copy-only"})
    return {"ok": True, "sessionId": session_id, "name": target_rel,
            "from": rel, "autoNamed": target_rel != _safe_rel(new_name)}


def file_delete(session_id, name):
    path, rel, err = _resolve_file(session_id, name)
    if err:
        return {"ok": False, "error": err, "sessionId": session_id}
    if not path.is_file():
        return {"ok": False, "error": "应用内副本不存在", "sessionId": session_id}
    size = path.stat().st_size
    try:
        path.unlink()
        parent = path.parent
        root = _file_root(session_id)
        while parent != root and not any(parent.iterdir()):
            parent.rmdir()
            parent = parent.parent
    except PermissionError as e:
        _file_event(session_id, "permission_denied", {"category": "file_delete", "detail": str(e), "name": rel})
        return {"ok": False, "error": "无权限删除应用内副本", "sessionId": session_id}
    _file_event(session_id, "file_delete", {"name": rel, "bytes": size, "scope": "app-copy-only",
                                            "note": "只删除应用内副本，不触碰手机原文件"})
    return {"ok": True, "sessionId": session_id, "name": rel, "scope": "app-copy-only"}


def _file_tool(rel, kind):
    ext = os.path.splitext(rel)[1].lower()
    py = sys.executable or "python3"
    if kind == "test":
        return {".py": [py, "-c", "import ast,sys; ast.parse(open(sys.argv[1],'rb').read())"], ".json": [py, "-m", "json.tool"],
                ".sh": ["bash", "-n"]}.get(ext)
    return {".py": [py], ".sh": ["bash"], ".js": ["node"]}.get(ext)


def _file_exec(session_id, name, kind):
    path, rel, err = _resolve_file(session_id, name)
    if err:
        return {"ok": False, "status": "unavailable", "error": err, "sessionId": session_id}
    if not path.is_file():
        return {"ok": False, "status": "unavailable", "error": "应用内副本不存在", "sessionId": session_id}
    tool = _file_tool(rel, kind)
    if not tool:
        return {"ok": False, "status": "unavailable", "sessionId": session_id, "name": rel,
                "reason": "该类型无可用 %s 工具，标 unavailable，不伪造输出" % kind}
    if not shutil.which(tool[0]) and not os.path.isabs(tool[0]):
        return {"ok": False, "status": "unavailable", "sessionId": session_id, "name": rel,
                "reason": "%s 工具不可用" % tool[0]}
    root = _file_root(session_id)
    cmd = tool + [str(path)]
    child_env = dict(os.environ)
    child_env["PYTHONDONTWRITEBYTECODE"] = "1"
    try:
        p = subprocess.run(cmd, capture_output=True, text=True, env=child_env,
                           timeout=15 if kind == "test" else 20, cwd=str(root))
        rc, stdout, stderr = p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired:
        rc, stdout, stderr = 124, "", "%s 超时" % kind
    except PermissionError as e:
        _file_event(session_id, "permission_denied", {"category": "file_" + kind, "detail": str(e), "name": rel})
        return {"ok": False, "status": "error", "error": str(e), "sessionId": session_id, "name": rel}
    except OSError as e:
        _file_event(session_id, "action_failure", {"category": "file_" + kind, "detail": str(e), "name": rel})
        return {"ok": False, "status": "error", "error": str(e), "sessionId": session_id, "name": rel}
    out = {"ok": rc == 0, "sessionId": session_id, "name": rel,
           "exitCode": rc, "stdout": stdout, "stderr": stderr,
           "tool": " ".join(cmd[:-1]), "source": "subprocess.run(cwd=%s)" % root,
           "category": "crash" if "Traceback" in (stderr or "") else ("failed" if rc != 0 else "ok")}
    if rc != 0:
        _file_event(session_id, "action_failure", {"category": out["category"],
                                                   "name": rel, "exitCode": rc, "kind": kind,
                                                   "detail": (stderr or "")[:400]})
    _file_event(session_id, "file_" + kind, {"name": rel, "exitCode": rc, "tool": out["tool"]})
    # 运行输出作为成品落回应用内文件区，供 AI 与编辑器继续读取
    if kind == "run" and (stdout or stderr):
        text = "[exit=%s]\n%s%s" % (rc, stdout, ("\n[stderr]\n" + stderr) if stderr else "")
        saved = file_import(session_id, rel + ".out.txt", content=text, reason="run_output")
        out["outputName"] = saved.get("name") if saved.get("ok") else None
    return out


def file_test(session_id, name):
    return _file_exec(session_id, name, "test")


def file_run(session_id, name):
    return _file_exec(session_id, name, "run")


def _request_sid(handler, qs, body):
    """会话标识统一取 X-Linren-Session 头（与 workspace/agent 一致），qs/body 仅作兼容回退。"""
    raw = ""
    try:
        raw = handler.headers.get("X-Linren-Session") or ""
    except Exception:
        raw = ""
    if not raw:
        raw = (qs.get("sessionId") or [None])[0] or (body or {}).get("sessionId") or ""
    return re.sub(r"[^A-Za-z0-9_.-]", "", str(raw))[:64] or "default"


def dispatch_files(handler, method, path, qs, body):
    sid = _request_sid(handler, qs, body)
    name = (qs.get("name") or [None])[0] or (body or {}).get("name")
    if path == "/api/profile/files" and method == "GET":
        view = files_view(sid)
        view["deprecated"] = True
        view["replacement"] = "GET /api/workspace/list?dest=inbox"
        _json(handler, view)
        return True
    if path == "/api/profile/files/content" and method == "GET":
        view = file_content(sid, name)
        view["deprecated"] = True
        view["replacement"] = "POST /api/workspace/read"
        _json(handler, view)
        return True
    # P2-3：旧写入路由全部 DEPRECATED，唯一保留版本为 /api/workspace/*
    _DEPRECATED_FILE_WRITES = {
        "/api/profile/files/import": "POST /api/workspace/import",
        "/api/profile/files/save": "POST /api/workspace/save",
        "/api/profile/files/rename": "POST /api/workspace/save",
        "/api/profile/files/delete": "POST /api/workspace/delete",
        "/api/profile/files/test": "POST /api/workspace/read",
        "/api/profile/files/run": "POST /api/exec",
        "/api/profile/files/import-chunk": "POST /api/workspace/import-chunk",
        "/api/profile/files/save-chunk": "POST /api/workspace/import-chunk",
    }
    if method == "POST" and path in _DEPRECATED_FILE_WRITES:
        _json(handler, {"ok": False, "deprecated": True, "error": "该路径已废弃，禁止旧路径写入",
                        "replacement": _DEPRECATED_FILE_WRITES[path]}, 410)
        return True
    actions = {
        "/api/profile/files/import": file_import,
        "/api/profile/files/save": file_save,
        "/api/profile/files/rename": file_rename,
        "/api/profile/files/delete": file_delete,
        "/api/profile/files/test": file_test,
        "/api/profile/files/run": file_run,
        "/api/profile/files/import-chunk": file_upload_chunk,
        "/api/profile/files/save-chunk": file_upload_chunk,
    }
    fn = actions.get(path)
    if fn and method == "POST":
        if fn is file_upload_chunk:
            res = fn(sid, body.get("uploadId"), name, body.get("index"), body.get("total"),
                     body.get("contentB64"), "save" if path.endswith("/save-chunk") else "import")
        elif fn is file_import:
            res = fn(sid, name, body.get("content"), body.get("contentB64"),
                     str(body.get("reason") or "import"))
        elif fn is file_save:
            res = fn(sid, name, body.get("content"))
        elif fn is file_rename:
            res = fn(sid, name, body.get("newName"))
        else:
            res = fn(sid, name)
        _json(handler, res, 200 if res.get("ok") or res.get("status") == "unavailable" else 400)
        return True
    return False


def dispatch(handler, method, path, qs, body=None):
    """挂载到 linren_extensions.dispatch；返回 True 表示已处理。"""
    if not (path == "/api/profile" or path.startswith("/api/profile/")):
        return False
    if not handler._authorized(body):
        _json(handler, {"ok": False, "error": "unauthorized"}, 401)
        return True
    parts = [p for p in path.split("/") if p]
    sid = _request_sid(handler, qs, body)
    if path.startswith("/api/profile/files") and dispatch_files(handler, method, path, qs, body):
        return True
    if path == "/api/profile" and method == "GET":
        _json(handler, {"ok": True, "profile": build_profile(sid)})
        return True
    if path == "/api/profile/session-open" and method == "POST":
        start_sampler()
        _json(handler, session_open(sid, body.get("config")))
        return True
    if path == "/api/profile/context" and method == "GET":
        force = (qs.get("force") or ["0"])[0] == "1"
        _json(handler, {"ok": True, **ensure_entry_context(sid, force=force)})
        return True
    if path == "/api/profile/registry" and method == "GET":
        group = (qs.get("group") or [None])[0]
        _json(handler, {"ok": True, "sessionId": sid, "entries": registry_view(sid, group)})
        return True
    if path == "/api/profile/registry/set" and method == "POST":
        res = set_sw(sid, str(body.get("id") or ""), body.get("value"),
                     str(body.get("reason") or "api"))
        _json(handler, res, 200 if res["ok"] else 400)
        return True
    if path == "/api/profile/registry/sync" and method == "POST":
        _json(handler, sync_registry(sid, body.get("perf"), str(body.get("reason") or "ui-sync")))
        return True
    if path == "/api/profile/registry/verify" and method == "POST":
        _json(handler, verify_registry(sid, body.get("display")))
        return True
    if path == "/api/profile/sample" and method == "GET":
        _json(handler, {"ok": True, **sample_trend(sid)})
        return True
    if path == "/api/profile/pressure" and method == "GET":
        _json(handler, {"ok": True, "sessionId": sid,
                        "interval": SAMPLE_INTERVAL, "window": SAMPLE_WINDOW,
                        "windowSeconds": SAMPLE_INTERVAL * SAMPLE_WINDOW,
                        "highRatio": HIGH_RATIO, "requiredSeconds": HIGH_PRESSURE_SECONDS,
                        "judgement": high_pressure_state(sid)})
        return True
    if path == "/api/profile/evaluate" and method == "POST":
        ev = evaluate_rules(sid)
        disp = apply_decisions(sid, ev, source=str(body.get("source") or "api")) if body.get("apply") else None
        _json(handler, {"ok": True, "evaluation": ev, "dispatch": disp})
        return True
    if path == "/api/profile/cache" and method == "GET":
        _json(handler, cache_info(sid))
        return True
    if path == "/api/profile/action" and method == "POST":
        res = execute_action(sid, str(body.get("tlId") or ""), body.get("params") or {},
                             source=str(body.get("source") or "api"),
                             reason=str(body.get("reason") or ""))
        _json(handler, res, 200 if res.get("ok") or res.get("status") == "unavailable" else 400)
        return True
    if path == "/api/profile/events" and method == "GET":
        limit = min(max(int((qs.get("limit") or ["100"])[0]), 1), 500)
        _json(handler, {"ok": True, "sessionId": sid,
                        "source": str(EVENT_DIR / (_safe_sid(sid) + ".jsonl")),
                        "events": read_events(sid, limit)})
        return True
    if path == "/api/profile/tasks" and method == "GET":
        _json(handler, {"ok": True, "sessionId": sid, **track_tasks(sid)})
        return True
    if path == "/api/profile/pending" and method == "GET":
        _json(handler, pending_view(sid))
        return True
    if path == "/api/profile/checkpoint" and method == "GET":
        _json(handler, {"ok": True, "sessionId": sid,
                        "source": str(_cp_path(sid)), "checkpoint": _read_checkpoint(sid)})
        return True
    if path == "/api/profile/task-states" and method == "GET":
        _json(handler, {"ok": True, "sessionId": sid, "states": task_states_view(sid)})
        return True
    if path == "/api/profile/rules" and method == "GET":
        _json(handler, rules_view(sid))
        return True
    if path == "/api/profile/degrade" and method == "POST":
        _json(handler, degrade_chain(sid, str(body.get("reason") or "api")))
        return True
    if path == "/api/profile/ai-decide" and method == "POST":
        _json(handler, ai_decide(sid, body.get("text") or "", bool(body.get("autoExecute"))))
        return True
    _json(handler, {"ok": False, "error": "unknown profile endpoint", "path": path}, 404)
    return True
