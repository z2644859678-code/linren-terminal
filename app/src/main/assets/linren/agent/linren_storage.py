#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""LinRen 存储治理：占用报表 + 可解释清理（预览/任务快照/日志/归档配额）。

设计原则：
  * 只自动清理可再生数据（预览副本、旧任务快照、旧日志、临时 .part），绝不删 work/inbox 用户文件；
  * 归档区（工具包/插件/下载包）按配额做最旧优先淘汰，淘汰前先出报表，支持 dryRun；
  * 清理动作返回逐条明细与释放字节数，CLI/HTTP/后台 sweep 共用同一实现。

命令行：
  python3 ~/.linren/agent/linren_storage.py report [--top 15]
  python3 ~/.linren/agent/linren_storage.py cleanup [--dry-run] [--aggressive]
"""
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path
from typing import Any, Dict, List, Optional


def _ok(**kw) -> Dict[str, Any]:
    out = {"ok": True}
    out.update(kw)
    return out


def _env_int(name: str, default: int) -> int:
    try:
        v = int(os.environ.get(name) or default)
        return v if v > 0 else default
    except (TypeError, ValueError):
        return default


def _root(root: Optional[Any] = None) -> Path:
    if root is not None:
        return Path(root)
    return Path(os.environ.get("HUSK_LINREN_HOME") or os.environ.get("LINREN_HOME") or "/root/.linren")


def _dir_usage(path: Path) -> Dict[str, Any]:
    size, files = 0, 0
    try:
        if path.is_file():
            st = path.stat()
            return {"bytes": st.st_size, "files": 1}
        for r, _dirs, names in os.walk(path):
            for n in names:
                fp = Path(r) / n
                try:
                    if fp.is_symlink():
                        continue
                    st = fp.stat()
                    size += st.st_size
                    files += 1
                except OSError:
                    continue
    except OSError:
        pass
    return {"bytes": size, "files": files}


def _top_files(paths: List[Path], limit: int = 15) -> List[Dict[str, Any]]:
    items: List[Dict[str, Any]] = []
    for base in paths:
        if not base.is_dir():
            continue
        for r, _dirs, names in os.walk(base):
            for n in names:
                fp = Path(r) / n
                try:
                    if fp.is_symlink():
                        continue
                    st = fp.stat()
                except OSError:
                    continue
                items.append({"path": str(fp), "bytes": st.st_size})
    items.sort(key=lambda x: x["bytes"], reverse=True)
    return items[: max(1, int(limit))]


def _quotas() -> Dict[str, Any]:
    return {
        "archiveQuotaMb": _env_int("HUSK_LINREN_ARCHIVE_QUOTA_MB", 2048),
        "previewQuotaMb": _env_int("HUSK_LINREN_PREVIEW_QUOTA_MB", 1024),
        "previewMaxAgeHours": _env_int("HUSK_LINREN_PREVIEW_MAX_AGE_HOURS", 72),
        "taskKeepDays": _env_int("HUSK_LINREN_TASK_KEEP_DAYS", 7),
        "logKeepDays": _env_int("HUSK_LINREN_STORAGE_LOG_KEEP_DAYS", 7),
    }


def _sessions_dir(root: Path) -> Path:
    env = os.environ.get("HUSK_LINREN_SESSIONS")
    if env:
        return Path(env)
    return root / "sessions"


def report(root: Optional[Any] = None, top: int = 15) -> Dict[str, Any]:
    base = _root(root)
    q = _quotas()
    dirs = {
        "work": base / "work", "inbox": base / "inbox", "preview": base / "preview",
        "sessions": _sessions_dir(base), "toolkits": base / "toolkits",
        "pluginsStaging": base / "plugins_staging", "plugins": base / "plugins",
        "toolchain": base / "toolchain", "archive": base / "archive",
        "aiTasks": base / "ai_tasks", "tasks": base / "tasks",
        "cache": base / "cache", "logs": base / "logs", "context": base / "context",
    }
    breakdown: Dict[str, Any] = {}
    total = 0
    for name, p in dirs.items():
        u = _dir_usage(p) if p.exists() else {"bytes": 0, "files": 0}
        breakdown[name] = {"path": str(p), **u}
        total += u["bytes"]
    sessions = []
    sroot = _sessions_dir(base)
    if sroot.is_dir():
        for sid in sorted(sroot.iterdir()):
            if sid.is_dir() and not sid.name.startswith("."):
                u = _dir_usage(sid)
                sessions.append({"sessionId": sid.name, **u})
    zones = {}
    for z in ("toolkits", "plugins", "packages"):
        zd = base / "archive" / z
        u = _dir_usage(zd) if zd.exists() else {"bytes": 0, "files": 0}
        zones[z] = {"path": str(zd), **u}
    free = 0
    try:
        free = shutil.disk_usage(str(base if base.exists() else base.parent)).free
    except OSError:
        pass
    return _ok(
        root=str(base), totalBytes=total, breakdown=breakdown, sessions=sessions,
        archiveZones=zones, topFiles=_top_files([base / "work", base / "inbox", _sessions_dir(base),
                                                 base / "archive", base / "preview", base / "toolkits"], top),
        freeDiskBytes=free, quotas=q,
    )


def _remove(path: Path, dry_run: bool) -> int:
    u = _dir_usage(path)
    if dry_run:
        return u["bytes"]
    try:
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path, ignore_errors=True)
        else:
            path.unlink(missing_ok=True)
    except OSError:
        return 0
    return u["bytes"]


def _iter_preview_roots(base: Path) -> List[Path]:
    roots = [base / "preview"]
    sroot = _sessions_dir(base)
    if sroot.is_dir():
        for sid in sorted(sroot.iterdir()):
            pr = sid / "preview"
            if pr.is_dir():
                roots.append(pr)
            lp = sid / "preview"
            if lp.is_dir() and lp != pr:
                roots.append(lp)
    legacy = base / "preview" / "sessions"
    if legacy.is_dir():
        for sid in sorted(legacy.iterdir()):
            pr = sid / "preview"
            if pr.is_dir():
                roots.append(pr)
    return roots


def cleanup(root: Optional[Any] = None, *, dry_run: bool = False,
            aggressive: bool = False, _low_disk: bool = False) -> Dict[str, Any]:
    base = _root(root)
    # 低磁盘保护：剩余空间低于阈值时自动升级为激进清理（仍只清可再生缓存，不删用户文件）
    try:
        free_b = shutil.disk_usage(str(base if base.exists() else base.parent)).free
        low_mb = _env_int("HUSK_LINREN_LOW_DISK_MB", 512)
        if not aggressive and not dry_run and free_b < low_mb * 1024 * 1024:
            return cleanup(base, dry_run=False, aggressive=True, _low_disk=True)
    except OSError:
        pass
    return _cleanup_impl(base, dry_run=dry_run, aggressive=aggressive, low_disk=_low_disk)


def _cleanup_impl(base: Path, *, dry_run: bool, aggressive: bool,
                  low_disk: bool = False) -> Dict[str, Any]:
    q = _quotas()
    now = time.time()
    actions: List[Dict[str, Any]] = []
    freed = 0

    def act(path: Path, reason: str):
        nonlocal freed
        if not path.exists():
            return
        b = _remove(path, dry_run)
        if b > 0 or dry_run:
            freed += b
            actions.append({"path": str(path), "bytes": b, "reason": reason,
                            "applied": not dry_run})

    # 1) 临时文件（.part）残留超过 1 小时
    for scan in (base / "preview", base / "archive", base / "toolkits",
                 base / "plugins_staging", _sessions_dir(base)):
        if not scan.is_dir():
            continue
        for r, _dirs, names in os.walk(scan):
            for n in names:
                if not (n.endswith(".part") or n.endswith(".tmp")):
                    continue
                fp = Path(r) / n
                try:
                    if now - fp.stat().st_mtime >= 3600:
                        act(fp, "stale-temp")
                except OSError:
                    continue

    # 2) 预览目录：超龄清理 + 超配额时最旧优先淘汰（可再生，AI 可重新生成）
    max_age = 0 if aggressive else q["previewMaxAgeHours"] * 3600
    quota_bytes = q["previewQuotaMb"] * 1024 * 1024
    for proot in _iter_preview_roots(base):
        try:
            entries = [d for d in proot.iterdir()
                       if d.is_dir() and not d.name.startswith(".") and d.name not in ("sessions",)]
        except OSError:
            continue
        live: List[Path] = []
        for d in entries:
            try:
                age = now - d.stat().st_mtime
            except OSError:
                continue
            if aggressive or age > max_age:
                act(d, "preview-expired")
            else:
                live.append(d)
        # 配额：按 mtime 新→旧保留，超出的旧目录淘汰
        live.sort(key=lambda x: x.stat().st_mtime if x.exists() else 0, reverse=True)
        used = 0
        for d in live:
            u = _dir_usage(d)["bytes"]
            used += u
            if used > quota_bytes:
                act(d, "preview-quota")

    # 3) 任务记录与对话快照：只清终态且超期的（保留断点续跑所需）
    keep_sec = 0 if aggressive else q["taskKeepDays"] * 86400
    tasks_json = base / "ai_tasks"
    kept_ctx: set = set()
    expired_ctx: set = set()
    if tasks_json.is_dir():
        for f in sorted(tasks_json.glob("*.json")):
            try:
                obj = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(obj, dict):
                continue
            state = str(obj.get("state") or "").upper()
            if state not in ("DONE", "CANCELLED", "FAILED"):
                continue
            try:
                ts = float(obj.get("updatedAt") or obj.get("createdAt") or 0)
            except (TypeError, ValueError):
                ts = 0.0
            if ts <= 0:
                try:
                    ts = f.stat().st_mtime
                except OSError:
                    ts = now
            ctx = str(obj.get("contextTaskId") or "")
            if aggressive or (now - ts) > keep_sec:
                act(f, "task-expired")
                if ctx:
                    expired_ctx.add(ctx)
            elif ctx:
                kept_ctx.add(ctx)
    snap_root = base / "tasks"
    if snap_root.is_dir():
        for d in sorted(snap_root.iterdir()):
            if not d.is_dir():
                continue
            if d.name in kept_ctx:
                continue
            if d.name in expired_ctx:
                act(d, "task-snapshot-expired")
                continue
            try:
                age = now - d.stat().st_mtime
            except OSError:
                continue
            if aggressive or age > keep_sec:
                act(d, "task-snapshot-expired")

    # 4) 旧日志与缓存
    log_keep = 0 if aggressive else q["logKeepDays"] * 86400
    for sub in ("logs", "cache"):
        d = base / sub
        if not d.is_dir():
            continue
        for r, _dirs, names in os.walk(d):
            for n in names:
                fp = Path(r) / n
                try:
                    if now - fp.stat().st_mtime > (log_keep if log_keep > 0 else 30 * 86400):
                        act(fp, "log-or-cache-expired")
                except OSError:
                    continue

    # 5) 归档区配额：超出部分的旧归档（最旧优先）淘汰，并同步更新索引
    quota = q["archiveQuotaMb"] * 1024 * 1024
    for zone, zdir in (("toolkits", base / "archive" / "toolkits"),
                       ("plugins", base / "archive" / "plugins"),
                       ("packages", base / "archive" / "packages")):
        if not zdir.is_dir():
            continue
        idx_path = zdir / "index.json"
        idx: Dict[str, Any] = {}
        try:
            if idx_path.is_file():
                loaded = json.loads(idx_path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    idx = loaded
        except (OSError, ValueError):
            idx = {}
        archives = [a for a in (idx.get("archives") or []) if isinstance(a, dict)]
        if not archives:
            continue
        total = 0
        rows = []
        for a in archives:
            fp = zdir / str(a.get("file") or "")
            if not fp.is_file():
                continue
            try:
                sz = fp.stat().st_size
                mt = fp.stat().st_mtime
            except OSError:
                continue
            total += sz
            rows.append((mt, fp, a, sz))
        if total <= quota:
            continue
        rows.sort(key=lambda x: x[0])  # 最旧先删
        removed_files = set()
        for mt, fp, a, sz in rows:
            if total <= quota:
                break
            b = _remove(fp, dry_run)
            total -= sz
            freed += b
            removed_files.add(str(a.get("file") or ""))
            actions.append({"path": str(fp), "bytes": b, "reason": "archive-quota",
                            "applied": not dry_run})
        if removed_files and not dry_run:
            idx["archives"] = [a for a in archives if str(a.get("file") or "") not in removed_files]
            try:
                tmp = idx_path.with_suffix(".json.tmp")
                tmp.write_text(json.dumps(idx, ensure_ascii=False, indent=2), encoding="utf-8")
                tmp.replace(idx_path)
            except OSError:
                pass

    return _ok(root=str(base), dryRun=bool(dry_run), aggressive=bool(aggressive),
               lowDisk=bool(low_disk), freedBytes=freed, actionCount=len(actions),
               actions=actions[:80], quotas=q)


def _cli(argv=None) -> int:
    import sys as _sys
    args = list(_sys.argv[1:] if argv is None else argv)
    cmd = args[0] if args else "report"

    def opt(name: str, default: str = "") -> str:
        if name in args:
            i = args.index(name)
            if i + 1 < len(args):
                return args[i + 1]
        return default

    if cmd == "cleanup":
        res = cleanup(dry_run=("--dry-run" in args), aggressive=("--aggressive" in args))
    else:
        try:
            top = int(opt("--top", "15"))
        except ValueError:
            top = 15
        res = report(top=top)
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    import sys as _sys
    raise SystemExit(_cli(_sys.argv[1:]))
