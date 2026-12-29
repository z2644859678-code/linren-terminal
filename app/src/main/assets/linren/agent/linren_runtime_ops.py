#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LinRen 运行时运维：性能档位 / 并发 / ccache / tmpfs / 探测 / 自愈 / 真实清理
全部在 guest 内可执行路径上落地，结果可查询。不改主页 UI。
"""
from __future__ import annotations

import json
import glob
import os
import re
import shutil
import signal
import subprocess
import threading
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_LOCK = threading.RLock()
_STATE_PATH = Path(os.environ.get("HUSK_LINREN_RUNTIME_STATE", "/root/.linren/runtime_ops.json"))
_CCACHE_DIR = Path(os.environ.get("HUSK_LINREN_CCACHE_DIR", "/root/.cache/linren/ccache"))
_DL_CACHE = Path(os.environ.get("HUSK_LINREN_DL_CACHE", "/root/.cache/linren/dl-cache"))
_TMPFS_PATH = Path(os.environ.get("HUSK_LINREN_TMPFS", "/root/.cache/linren/tmpfs"))
_PROBE_CANCEL = threading.Event()
_RECORD_UNDO = True
_PROBE_LOG = Path("/root/.linren/logs/probe.log")
_CCACHE_LOCK = threading.Lock()
_CCACHE_THREAD: Optional[threading.Thread] = None
_CCACHE_LAST_ERROR = ""

# 可清理目标：真实路径（重置策略：只动临时/缓存，不动 plugins/work/rootfs）
CLEAN_TARGETS = {
    "tmp": {"name": "临时文件", "paths": ["/tmp", "/var/tmp", "/root/.linren/tmp", "/root/.linren/runtime"]},
    "cache": {"name": "缓存目录", "paths": [str(_CCACHE_DIR), str(_DL_CACHE), "/root/.cache", "/var/cache"]},
    "build": {"name": "构建产物", "paths": ["/root/.linren/build", "/tmp/linren-dist"]},
    "orphan": {"name": "孤立依赖缓存", "paths": ["/root/.npm/_cacache", "/root/.cache/pip", "/var/tmp/pip-*"]},
}


def _ok(data=None, **kw):
    o = {"ok": True}
    if data:
        o.update(data)
    o.update(kw)
    return o


def _err(msg, code="error", **kw):
    return {"ok": False, "error": msg, "errorClass": code, **kw}


def _run(cmd: List[str], timeout: int = 60, env: Optional[dict] = None) -> Tuple[int, str, str]:
    try:
        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
            env=env or os.environ.copy(), start_new_session=True,
        )
    except Exception as e:
        return -1, "", str(e)
    try:
        out, err = proc.communicate(timeout=timeout)
        return proc.returncode, out or "", err or ""
    except subprocess.TimeoutExpired:
        # 连同子进程一起结束，避免 apt-get 等子进程占住管道让请求线程继续卡住
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass
        try:
            out, err = proc.communicate(timeout=2)
        except Exception:
            out, err = "", ""
        return 124, out or "", "timeout"


def _run_shell(script: str, timeout: int = 60) -> Tuple[int, str]:
    rc, out, err = _run(["bash", "-lc", script], timeout=timeout)
    return rc, (out + ("\n" + err if err else "")).strip()


def _load_state() -> dict:
    _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    if _STATE_PATH.is_file():
        try:
            st = json.loads(_STATE_PATH.read_text(encoding="utf-8"))
            if isinstance(st, dict) and int(st.get("_schema") or 1) < 2:
                # 旧状态文件里「任务停滞」被固定为 disabled，升级后启用真实检查
                st.setdefault("heal", {}).setdefault("RULE-TASK-STALL", {})["enabled"] = True
                st["_schema"] = 2
            return st
        except Exception:
            pass
    return {
        "perfMode": "balanced",  # eco | balanced | max
        "conc": 8,
        "concUnlimited": False,
        "ccacheOn": False,
        "tmpfsOn": False,
        "dlCacheOn": True,
        "autoMode": False,
        "probe": {"result": "未探测", "status": "待机", "ts": ""},
        "heal": {
            "RULE-MEM-PRESSURE": {"enabled": True, "last": "idle"},
            "RULE-HIGH-PRESSURE": {"enabled": True, "last": "idle"},
            "RULE-TASK-STALL": {"enabled": True, "last": "idle"},
            "RULE-TASK-OOM": {"enabled": True, "last": "idle"},
        },
        "applied": {},
        "_schema": 2,
    }


def _save_state(st: dict):
    _STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = _STATE_PATH.with_suffix(".tmp")
    tmp.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(_STATE_PATH)


def get_status() -> dict:
    st = _load_state()
    sizes = {}
    for k, meta in CLEAN_TARGETS.items():
        # P1-3：统计与清理共用同一份 CLEAN_TARGETS，并把完整路径回传给 UI
        sizes[k] = {"name": meta["name"], "mb": _paths_mb(meta["paths"]),
                    "paths": list(meta["paths"]), "bytes": _paths_bytes(meta["paths"])}
    ccache_stats = _ccache_stats() if st.get("ccacheOn") else {"enabled": False}
    tmpfs_info = _tmpfs_info()
    return _ok({
        "state": st,
        "cleanup": sizes,
        "ccache": ccache_stats,
        "tmpfs": tmpfs_info,
        "ccacheInstalling": _ccache_installing(),
        "ccacheError": _CCACHE_LAST_ERROR or str(st.get("ccacheError") or ""),
        "nproc": os.cpu_count() or 1,
        "loadavg": _loadavg(),
        "mem": _mem_info(),
    })


def _loadavg():
    try:
        return os.getloadavg()
    except Exception:
        return (0, 0, 0)


def _mem_info():
    try:
        txt = Path("/proc/meminfo").read_text()
        def grab(k):
            m = re.search(rf"{k}:\s+(\d+)", txt)
            return int(m.group(1)) if m else 0
        total = grab("MemTotal")
        avail = grab("MemAvailable") or grab("MemFree")
        return {"totalMb": total // 1024, "availMb": avail // 1024, "usedPct": round(100 * (1 - avail / max(total, 1)), 1)}
    except Exception:
        return {"totalMb": 0, "availMb": 0, "usedPct": 0}


def _paths_bytes(paths: List[str]) -> int:
    """统计与清理共用的真实字节数口径（含 glob 路径展开）。"""
    total = 0
    for p in paths:
        matches = glob.glob(p) if "*" in p else [p]
        for one in matches:
            try:
                q = Path(one)
                if q.is_file():
                    total += q.stat().st_size
                elif q.is_dir():
                    for f in q.rglob("*"):
                        try:
                            if f.is_file(): total += f.stat().st_size
                        except OSError:
                            pass
            except OSError:
                pass
    return total


def _paths_mb(paths: List[str]) -> float:
    total = 0.0
    for p in paths:
        if "*" in p:
            # 简单跳过 glob 膨胀，用 du 父目录
            parent = p.split("*")[0].rstrip("/")
            if not parent:
                continue
            rc, out, _ = _run(["du", "-sm", parent], timeout=30)
        else:
            if not os.path.exists(p):
                continue
            rc, out, _ = _run(["du", "-sm", p], timeout=30)
        if rc == 0 and out:
            try:
                total += float(out.split()[0])
            except Exception:
                pass
    return round(total, 1)


# ---------- 撤销/回滚（保存最近 10 次运行时配置快照） ----------
def _snapshot(st: dict) -> dict:
    return {
        "perfMode": st.get("perfMode") or "balanced",
        "conc": int(st.get("conc") or 8),
        "concUnlimited": bool(st.get("concUnlimited")),
        "ccacheOn": bool(st.get("ccacheOn")),
        "tmpfsOn": bool(st.get("tmpfsOn")),
        "dlCacheOn": bool(st.get("dlCacheOn")),
        "autoMode": bool(st.get("autoMode")),
    }


def _push_history(st: dict) -> None:
    if not _RECORD_UNDO:
        return
    hist = st.get("history") if isinstance(st.get("history"), list) else []
    hist.append(_snapshot(st))
    st["history"] = hist[-10:]


def undo_last() -> dict:
    """撤销/回滚上次性能、并发、缓存开关变更，并重新落盘生效。"""
    global _RECORD_UNDO
    st = _load_state()
    hist = st.get("history") if isinstance(st.get("history"), list) else []
    if not hist:
        return _err("没有可撤销的上次配置", "nothing_to_undo")
    snap = hist[-1]
    st["history"] = hist[:-1]
    auto = bool(st.get("autoMode"))
    st["autoMode"] = False
    _save_state(st)
    _RECORD_UNDO = False
    try:
        apply_perf(str(snap.get("perfMode") or "balanced"))
        apply_conc(int(snap.get("conc") or 8), bool(snap.get("concUnlimited")))
        set_ccache(bool(snap.get("ccacheOn")))
        set_dl_cache(bool(snap.get("dlCacheOn")))
        set_tmpfs(bool(snap.get("tmpfsOn")))
        st2 = _load_state()
        st2["autoMode"] = bool(snap.get("autoMode", auto))
        _save_state(st2)
    finally:
        _RECORD_UNDO = True
    return _ok({"restored": _snapshot(snap), "remaining": len(hist) - 1})


# ---------- 性能档位 ----------
def apply_perf(mode: str) -> dict:
    mode = mode if mode in ("eco", "balanced", "max") else "balanced"
    st = _load_state()
    if st.get("autoMode") and _RECORD_UNDO:
        return _err("自动调节开启时不可手动改档位", "auto_locked")
    _push_history(st)

    # 对当前 shell 环境文件写入，后续任务 source
    env_file = Path("/root/.linren/env.perf")
    env_file.parent.mkdir(parents=True, exist_ok=True)
    nproc = os.cpu_count() or 4
    if mode == "eco":
        nice, ionice, jobs = 10, "3", max(1, nproc // 4)
        gov_hint = "powersave"
    elif mode == "max":
        nice, ionice, jobs = -10, "0", nproc
        gov_hint = "performance"
    else:
        nice, ionice, jobs = 0, "2", max(1, nproc // 2)
        gov_hint = "schedutil"

    # renice 本进程组（agent）；子任务由 env 继承
    try:
        os.nice(0)  # 探测权限
        # 无法随意 nice -20 无 cap；在允许范围内调整当前进程
        target = nice
        try:
            os.nice(target - (os.nice(0) if hasattr(os, "nice") else 0))
        except Exception:
            _run(["renice", "-n", str(nice), "-p", str(os.getpid())], timeout=5)
    except Exception:
        pass

    _run(["ionice", "-c", ionice, "-p", str(os.getpid())], timeout=5)

    env_file.write_text(
        f"export LINREN_PERF_MODE={mode}\n"
        f"export LINREN_NICE={nice}\n"
        f"export MAKEFLAGS=-j{jobs}\n"
        f"export CMAKE_BUILD_PARALLEL_LEVEL={jobs}\n"
        f"export npm_config_jobs={jobs}\n"
        f"# governor hint: {gov_hint}\n",
        encoding="utf-8",
    )
    # 尝试 cpufreq（多数容器无权限，失败可忽略）
    for cpu in Path("/sys/devices/system/cpu").glob("cpu[0-9]*"):
        gov = cpu / "cpufreq" / "scaling_governor"
        if gov.is_file():
            try:
                gov.write_text(gov_hint)
            except Exception:
                break

    st["perfMode"] = mode
    st["applied"]["perf"] = {"nice": nice, "jobs": jobs, "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}
    if not st.get("concUnlimited"):
        # 与档位对齐建议并发
        st["conc"] = jobs
    _save_state(st)
    return _ok({"perfMode": mode, "nice": nice, "jobs": jobs, "envFile": str(env_file)})


# ---------- 并发 ----------
def apply_conc(conc: int, unlimited: bool = False) -> dict:
    st = _load_state()
    if st.get("autoMode") and _RECORD_UNDO:
        return _err("自动调节开启时不可手动改并发", "auto_locked")
    _push_history(st)
    nproc = os.cpu_count() or 4
    if unlimited:
        jobs = max(nproc * 2, 32)
        st["concUnlimited"] = True
        st["conc"] = jobs
    else:
        jobs = max(1, min(32, int(conc)))
        st["concUnlimited"] = False
        st["conc"] = jobs
    env_file = Path("/root/.linren/env.conc")
    env_file.parent.mkdir(parents=True, exist_ok=True)
    env_file.write_text(
        f"export LINREN_CONC={jobs}\n"
        f"export MAKEFLAGS=-j{jobs}\n"
        f"export CMAKE_BUILD_PARALLEL_LEVEL={jobs}\n"
        f"export GOMAXPROCS={min(jobs, nproc)}\n",
        encoding="utf-8",
    )
    st["applied"]["conc"] = {"jobs": jobs, "ts": time.strftime("%Y-%m-%dT%H:%M:%S")}
    _save_state(st)
    return _ok({"conc": jobs, "unlimited": unlimited, "envFile": str(env_file)})


# ---------- ccache ----------
def _ccache_stats() -> dict:
    rc, out, err = _run(["ccache", "-s"], timeout=10)
    if rc != 0:
        return {"enabled": False, "installed": False, "detail": (err or out)[:200]}
    return {"enabled": True, "installed": True, "detail": out[:800]}


def _ccache_installing() -> bool:
    t = _CCACHE_THREAD
    return bool(t is not None and t.is_alive())


def _activate_ccache() -> dict:
    """ccache 已可用时写入运行环境并打开状态（会记录撤销快照）。"""
    st = _load_state()
    _push_history(st)
    _CCACHE_DIR.mkdir(parents=True, exist_ok=True)
    env = Path("/root/.linren/env.ccache")
    env.parent.mkdir(parents=True, exist_ok=True)
    env.write_text(
        f"export CCACHE_DIR={_CCACHE_DIR}\n"
        f"export PATH=\"/usr/lib/ccache:$PATH\"\n"
        f"export CC=\"ccache gcc\"\n"
        f"export CXX=\"ccache g++\"\n",
        encoding="utf-8",
    )
    _run(["ccache", "-M", "2G"], timeout=10)
    st["ccacheOn"] = True
    st["ccacheError"] = ""
    _save_state(st)
    return _ok({"ccacheOn": True, "dir": str(_CCACHE_DIR), "stats": _ccache_stats()})


def _ccache_install_worker() -> None:
    global _CCACHE_THREAD, _CCACHE_LAST_ERROR
    err_msg = ""
    try:
        # 后台线程里安装，不占用设置请求；限制 180 秒并杀进程组，离线时尽快失败
        _run_shell(
            "apt-get update -qq && DEBIAN_FRONTEND=noninteractive apt-get install -y -qq ccache",
            timeout=180,
        )
        if shutil.which("ccache"):
            _activate_ccache()
            _CCACHE_LAST_ERROR = ""
        else:
            err_msg = "无法安装 ccache（可能当前离线或软件源不可用）；联网后重试即可"
    except Exception as e:  # noqa: BLE001
        err_msg = "安装 ccache 失败：" + str(e)[:160]
    if err_msg:
        _CCACHE_LAST_ERROR = err_msg
        try:
            st = _load_state()
            st["ccacheError"] = err_msg
            _save_state(st)
        except Exception:
            pass
    with _CCACHE_LOCK:
        _CCACHE_THREAD = None


def _start_ccache_install() -> bool:
    global _CCACHE_THREAD
    with _CCACHE_LOCK:
        if _CCACHE_THREAD is not None and _CCACHE_THREAD.is_alive():
            return False
        t = threading.Thread(target=_ccache_install_worker, name="linren-ccache-install", daemon=True)
        _CCACHE_THREAD = t
        t.start()
        return True


def set_ccache(on: bool) -> dict:
    global _CCACHE_LAST_ERROR
    if on:
        if shutil.which("ccache"):
            return _activate_ccache()
        if _ccache_installing():
            return _ok({"ccacheOn": False, "installing": True,
                        "message": "ccache 正在后台安装，可继续操作其他设置"})
        st = _load_state()
        st["ccacheError"] = ""
        _save_state(st)
        _CCACHE_LAST_ERROR = ""
        _start_ccache_install()
        # 立即返回，不阻塞设置页；安装完成后由状态轮询更新开关
        return _ok({"ccacheOn": False, "installing": True,
                    "message": "正在后台安装 ccache，可继续操作其他设置"})
    if _ccache_installing():
        return _err("ccache 正在后台安装，请稍候", "busy")
    st = _load_state()
    _push_history(st)
    env = Path("/root/.linren/env.ccache")
    if env.exists():
        env.write_text("# ccache off\n", encoding="utf-8")
    st["ccacheOn"] = False
    _save_state(st)
    return _ok({"ccacheOn": False})


def clear_ccache() -> dict:
    if _ccache_installing():
        return _err("ccache 正在后台安装，请稍候", "busy")
    before = _paths_mb([str(_CCACHE_DIR)])
    _run(["ccache", "-C"], timeout=60)
    shutil.rmtree(_CCACHE_DIR, ignore_errors=True)
    _CCACHE_DIR.mkdir(parents=True, exist_ok=True)
    return _ok({"freedMb": before, "path": str(_CCACHE_DIR)})


# ---------- tmpfs ----------
def _tmpfs_info() -> dict:
    rc, out, _ = _run(["df", "-m", str(_TMPFS_PATH)], timeout=5)
    mounted = False
    size = 0
    if _TMPFS_PATH.is_dir():
        with open("/proc/mounts") as f:
            for line in f:
                if str(_TMPFS_PATH) in line and "tmpfs" in line:
                    mounted = True
                    break
    if out and "tmpfs" in out or mounted:
        try:
            size = float(out.strip().split("\n")[-1].split()[1])
        except Exception:
            size = 0
    return {"mounted": mounted, "path": str(_TMPFS_PATH), "sizeMb": size}


def set_tmpfs(on: bool, size_mb: int = 256) -> dict:
    st = _load_state()
    _push_history(st)
    _TMPFS_PATH.mkdir(parents=True, exist_ok=True)
    if on:
        info = _tmpfs_info()
        if not info["mounted"]:
            rc, out = _run_shell(
                f"mount -t tmpfs -o size={int(size_mb)}m tmpfs '{_TMPFS_PATH}' 2>&1",
                timeout=10,
            )
            if rc != 0:
                # 无权限时退化为目录 + 提示
                st["tmpfsOn"] = False
                _save_state(st)
                return _err(
                    "tmpfs 挂载失败（多半无 CAP_SYS_ADMIN）。已保留目录作为高速工作区占位: " + out[-200:],
                    "mount_denied",
                    path=str(_TMPFS_PATH),
                )
        st["tmpfsOn"] = True
        Path("/root/.linren/env.tmpfs").write_text(
            f"export LINREN_TMPFS={_TMPFS_PATH}\n",
            encoding="utf-8",
        )
        _save_state(st)
        return _ok({"tmpfsOn": True, "info": _tmpfs_info()})
    else:
        info = _tmpfs_info()
        if info["mounted"]:
            _run_shell(f"umount '{_TMPFS_PATH}' 2>&1 || true", timeout=10)
        st["tmpfsOn"] = False
        _save_state(st)
        return _ok({"tmpfsOn": False})


def set_dl_cache(on: bool) -> dict:
    st = _load_state()
    _push_history(st)
    if on:
        _DL_CACHE.mkdir(parents=True, exist_ok=True)
        Path("/root/.linren/env.dlcache").write_text(
            f"export LINREN_DL_CACHE={_DL_CACHE}\n"
            f"export PIP_CACHE_DIR={_DL_CACHE}/pip\n"
            f"export npm_config_cache={_DL_CACHE}/npm\n",
            encoding="utf-8",
        )
        st["dlCacheOn"] = True
    else:
        st["dlCacheOn"] = False
        p = Path("/root/.linren/env.dlcache")
        if p.exists():
            p.write_text("# dl cache off\n", encoding="utf-8")
    _save_state(st)
    return _ok({"dlCacheOn": st["dlCacheOn"], "path": str(_DL_CACHE)})


def clear_dl_cache() -> dict:
    before = _paths_mb([str(_DL_CACHE)])
    shutil.rmtree(_DL_CACHE, ignore_errors=True)
    _DL_CACHE.mkdir(parents=True, exist_ok=True)
    return _ok({"freedMb": before})


# ---------- 真实清理 ----------
def cleanup(target: str = "all") -> dict:
    """P1-3：统计与清理共用 CLEAN_TARGETS；释放量按清理前后实际字节差回传。"""
    freed = 0.0
    freed_bytes = 0
    details = []
    keys = list(CLEAN_TARGETS.keys()) if target == "all" else [target]
    for k in keys:
        meta = CLEAN_TARGETS.get(k)
        if not meta:
            continue
        before_bytes = _paths_bytes(meta["paths"])
        before = _paths_mb(meta["paths"])
        for path in meta["paths"]:
            if "*" in path:
                continue
            p = Path(path)
            if not p.exists():
                continue
            # 安全：禁止删到 rootfs 关键路径
            rp = str(p.resolve())
            if rp in ("/", "/root", "/usr", "/etc", "/home"):
                continue
            if p.is_dir():
                for child in list(p.iterdir()) if p.exists() else []:
                    try:
                        if child.is_dir():
                            shutil.rmtree(child, ignore_errors=True)
                        else:
                            child.unlink(missing_ok=True)
                    except Exception:
                        pass
            elif p.is_file():
                try:
                    p.unlink()
                except Exception:
                    pass
        after_bytes = _paths_bytes(meta["paths"])
        after = _paths_mb(meta["paths"])
        delta = max(0.0, before - after)
        delta_bytes = max(0, before_bytes - after_bytes)
        freed += delta
        freed_bytes += delta_bytes
        details.append({"id": k, "name": meta["name"], "freedMb": round(delta_bytes / 1048576.0, 2),
                        "freedBytes": delta_bytes, "beforeBytes": before_bytes,
                        "afterBytes": after_bytes, "paths": list(meta["paths"])})
    after_all = {
        k: {"name": CLEAN_TARGETS[k]["name"], "mb": _paths_mb(CLEAN_TARGETS[k]["paths"]),
            "bytes": _paths_bytes(CLEAN_TARGETS[k]["paths"]), "paths": list(CLEAN_TARGETS[k]["paths"])}
        for k in CLEAN_TARGETS
    }
    return _ok({"freedMb": round(freed_bytes / 1048576.0, 2), "freedBytes": freed_bytes,
                "target": target, "details": details, "cleanup": after_all})


# ---------- 临界点探测 ----------
def cancel_probe() -> dict:
    _PROBE_CANCEL.set()
    return _ok({"cancelled": True})


def run_probe() -> dict:
    st = _load_state()
    _PROBE_CANCEL.clear()
    st["probe"]["status"] = "探测中"
    _save_state(st)
    _PROBE_LOG.parent.mkdir(parents=True, exist_ok=True)

    nproc = os.cpu_count() or 4
    mem = _mem_info()
    results = []

    # 1) 写盘速度（临时区）
    t0 = time.time()
    rc, out = _run_shell(
        "dd if=/dev/zero of=/tmp/linren_probe.bin bs=1M count=32 conv=fsync 2>&1; rm -f /tmp/linren_probe.bin",
        timeout=60,
    )
    disk_s = time.time() - t0
    results.append({"name": "disk32m", "sec": round(disk_s, 2), "rc": rc})
    if _PROBE_CANCEL.is_set():
        st["probe"] = {"result": "探测已中止", "status": "已中止",
                       "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "suggest": None, "safe": None,
                       "details": results}
        _save_state(st)
        return _ok({"probe": st["probe"], "cancelled": True})

    # 2) CPU：短压缩
    t0 = time.time()
    _run_shell("dd if=/dev/zero bs=1M count=16 2>/dev/null | gzip -1 >/dev/null", timeout=30)
    cpu_s = time.time() - t0
    results.append({"name": "cpu_gzip", "sec": round(cpu_s, 2)})
    if _PROBE_CANCEL.is_set():
        st["probe"] = {"result": "探测已中止", "status": "已中止",
                       "ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "suggest": None, "safe": None,
                       "details": results}
        _save_state(st)
        return _ok({"probe": st["probe"], "cancelled": True})

    # 建议并发：可用内存与 CPU
    avail = mem.get("availMb") or 512
    # 每任务约 256MB 经验值
    safe_by_mem = max(1, int(avail // 256))
    safe_by_cpu = max(1, nproc)
    safe = max(1, min(32, safe_by_mem, safe_by_cpu))
    suggest = max(1, min(32, int(safe * 1.15)))

    summary = f"建议并发 {suggest} / 安全 {safe}【实测】CPU {cpu_s:.1f}s 写盘 {disk_s:.1f}s 可用内存 {avail}MB"
    st["probe"] = {
        "result": summary,
        "status": "待机",
        "ts": time.strftime("%Y-%m-%dT%H:%M:%S"),
        "suggest": suggest,
        "safe": safe,
        "details": results,
    }
    if st.get("autoMode"):
        st["conc"] = safe
        st["concUnlimited"] = False
        apply_conc(safe, False)
        # 再读回
        st = _load_state()
        st["probe"] = st.get("probe") or {}
        st["probe"].update({"result": summary, "status": "待机", "suggest": suggest, "safe": safe})
    _save_state(st)
    try:
        _PROBE_LOG.write_text(json.dumps(st["probe"], ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception:
        pass
    return _ok({"probe": st["probe"]})


def set_auto(on: bool) -> dict:
    st = _load_state()
    st["autoMode"] = bool(on)
    _save_state(st)
    if on:
        # 立即探测并套用
        return run_probe()
    return _ok({"autoMode": False})


# ---------- 自愈规则（一次检查） ----------
def heal_check() -> dict:
    st = _load_state()
    mem = _mem_info()
    load = _loadavg()
    actions = []
    heal = st.get("heal") or {}

    # RULE-MEM-PRESSURE：可用内存 < 15% → 降并发
    if heal.get("RULE-MEM-PRESSURE", {}).get("enabled", True):
        if mem.get("usedPct", 0) >= 85:
            new_c = max(1, (st.get("conc") or 8) // 2)
            st["conc"] = new_c
            st["autoMode"] = st.get("autoMode", False)
            apply_conc(new_c, False)
            heal["RULE-MEM-PRESSURE"]["last"] = f"降并发→{new_c} @ used={mem.get('usedPct')}%"
            actions.append(heal["RULE-MEM-PRESSURE"]["last"])
        else:
            heal["RULE-MEM-PRESSURE"]["last"] = "ok"

    # RULE-HIGH-PRESSURE：loadavg > nproc*1.5
    nproc = os.cpu_count() or 1
    if heal.get("RULE-HIGH-PRESSURE", {}).get("enabled", True):
        if load[0] > nproc * 1.5:
            apply_perf("eco")
            heal["RULE-HIGH-PRESSURE"]["last"] = f"切省电 load={load[0]:.2f}"
            actions.append(heal["RULE-HIGH-PRESSURE"]["last"])
        else:
            heal["RULE-HIGH-PRESSURE"]["last"] = "ok"

    # RULE-TASK-OOM：看 dmesg/oom（可能无权限）
    if heal.get("RULE-TASK-OOM", {}).get("enabled", True):
        rc, out = _run_shell("dmesg 2>/dev/null | tail -30 | grep -i oom || true", timeout=5)
        if out.strip():
            heal["RULE-TASK-OOM"]["last"] = "detected OOM keyword"
            actions.append("OOM 痕迹")
        else:
            heal["RULE-TASK-OOM"]["last"] = "正常"

    if heal.get("RULE-TASK-STALL", {}).get("enabled", True):
        base = Path(os.environ.get("LINREN_HOME") or "/root/.linren") / "ai_tasks"
        stale = []
        now_ts = time.time()
        if base.is_dir():
            for fp in sorted(base.glob("*.json")):
                try:
                    t = json.loads(fp.read_text(encoding="utf-8"))
                except Exception:
                    continue
                if str(t.get("state") or "").upper() == "RUNNING":
                    upd = float(t.get("updatedAt") or 0)
                    if upd > 0 and now_ts - upd > 180:
                        stale.append(str(t.get("taskId") or fp.stem))
        if stale:
            heal["RULE-TASK-STALL"]["last"] = "疑似停滞: " + ",".join(stale[:3])
            actions.append("任务停滞: " + ",".join(stale[:3]))
        else:
            heal["RULE-TASK-STALL"]["last"] = "正常"
    else:
        heal["RULE-TASK-STALL"]["last"] = "未启用"

    st["heal"] = heal
    _save_state(st)
    return _ok({"heal": heal, "actions": actions, "mem": mem, "loadavg": load})


# ---------- HTTP ----------
def dispatch(handler, method: str, path: str, qs: dict, body: dict) -> bool:
    if not path.startswith("/api/runtime"):
        return False
    body = body if isinstance(body, dict) else {}
    if hasattr(handler, "_authorized"):
        try:
            if not handler._authorized(body):
                handler._json(_err("unauthorized", "unauthorized"), 401)
                return True
        except Exception:
            pass

    def reply(obj, code=200):
        handler._json(obj, code)

    try:
        if path in ("/api/runtime/status", "/api/runtime") and method == "GET":
            reply(get_status())
            return True
        if path == "/api/runtime/perf" and method == "POST":
            reply(apply_perf(str(body.get("mode") or "balanced")))
            return True
        if path == "/api/runtime/conc" and method == "POST":
            reply(apply_conc(int(body.get("conc") or 8), bool(body.get("unlimited"))))
            return True
        if path == "/api/runtime/ccache" and method == "POST":
            if body.get("clear"):
                reply(clear_ccache())
            else:
                reply(set_ccache(bool(body.get("on", True))))
            return True
        if path == "/api/runtime/tmpfs" and method == "POST":
            reply(set_tmpfs(bool(body.get("on", True)), int(body.get("sizeMb") or 256)))
            return True
        if path == "/api/runtime/dlcache" and method == "POST":
            if body.get("clear"):
                reply(clear_dl_cache())
            else:
                reply(set_dl_cache(bool(body.get("on", True))))
            return True
        if path == "/api/runtime/cleanup" and method == "POST":
            reply(cleanup(str(body.get("target") or "all")))
            return True
        if path == "/api/runtime/probe" and method == "POST":
            reply(run_probe())
            return True
        if path == "/api/runtime/auto" and method == "POST":
            reply(set_auto(bool(body.get("on"))))
            return True
        if path == "/api/runtime/undo" and method == "POST":
            reply(undo_last())
            return True
        if path == "/api/runtime/probe/cancel" and method == "POST":
            reply(cancel_probe())
            return True
        if path == "/api/runtime/heal" and method in ("GET", "POST"):
            reply(heal_check())
            return True
        reply(_err("unknown runtime path"), 404)
        return True
    except Exception as e:
        reply(_err(str(e), "internal"), 500)
        return True
