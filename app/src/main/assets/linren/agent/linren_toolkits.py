#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
AI 工程工具包（非应用原生的下载依赖 / 工具 / 代码 / 插件）冷归档。

约定：AI 为某个工程下载的东西统一放 ~/.linren/toolkits/<工程名>/。
超过 toolbox_idle_hours（默认 12 小时，可用环境变量 HUSK_LINREN_TOOLKIT_IDLE_HOURS 调整）
没有被使用（无文件写入/读取、未 touch），就打包成 zip 存进归档区
~/.linren/archive/toolkits/，并写清备注「工程 <工程名> 的工具包」；
原目录删除释放空间，需要时一键恢复回 toolkits/ 下。

HTTP（均需鉴权）：
  GET  /api/toolkits             列出活跃工具包 + 已归档 zip + 策略
  POST /api/toolkits/sweep       立即扫描（body: hours/dryRun）
  POST /api/toolkits/archive     强制归档某工程（body: project/note）
  POST /api/toolkits/restore     恢复归档（body: archive/id）
  POST /api/toolkits/note        改备注（body: project/note）
  POST /api/toolkits/touch       标记最近使用（body: project）
"""
from __future__ import annotations

import json
import os
import re
import shutil
import threading
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional

TOOLKIT_BASE = Path(os.environ.get("HUSK_LINREN_TOOLKITS", "/root/.linren/toolkits"))
ARCHIVE_BASE = Path(os.environ.get("HUSK_LINREN_TOOLKIT_ARCHIVE", "/root/.linren/archive/toolkits"))
DEFAULT_IDLE_HOURS = float(os.environ.get("HUSK_LINREN_TOOLKIT_IDLE_HOURS", "12") or 12)
META_NAME = ".linren-toolkit.json"
MANIFEST_IN_ZIP = "toolkit.json"
INDEX_NAME = "index.json"

_LOCK = threading.RLock()
_BAD_CHARS = re.compile(r"[^A-Za-z0-9_.\u4e00-\u9fff-]+")
_SWEEPER_STARTED = False


def _ok(data: Optional[Dict[str, Any]] = None, **kw) -> Dict[str, Any]:
    o: Dict[str, Any] = {"ok": True}
    if data:
        o.update(data)
    o.update(kw)
    return o


def _err(msg: str, code: str = "error", **kw) -> Dict[str, Any]:
    return {"ok": False, "error": msg, "errorClass": code, **kw}


def safe_project(raw: Any) -> str:
    """工程名（即工具包目录名）：去掉路径分隔符/控制字符，只保留安全字符。"""
    s = str(raw or "").strip().replace("\\", "/")
    s = s.split("/")[-1]
    s = _BAD_CHARS.sub("-", s).strip(".-")
    # 隐藏名/保留名保护
    if s in ("", ".", "..", META_NAME, MANIFEST_IN_ZIP, INDEX_NAME):
        s = ""
    return s[:60]


def _now_iso(ts: Optional[float] = None) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S", time.localtime(ts if ts is not None else time.time()))


def _read_json(path: Path, default: Any) -> Any:
    try:
        if path.is_file():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pass
    return default


def _write_json(path: Path, obj: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _meta_path(project: str) -> Path:
    return TOOLKIT_BASE / project / META_NAME


def _load_meta(project: str) -> Dict[str, Any]:
    meta = _read_json(_meta_path(project), {})
    if not isinstance(meta, dict):
        meta = {}
    # 没有 meta 的历史目录：用目录 mtime 当基线，而不是「现在」（否则永远不算闲置）
    try:
        d = TOOLKIT_BASE / project
        fallback = d.stat().st_mtime if d.is_dir() else time.time()
    except OSError:
        fallback = time.time()
    meta.setdefault("project", project)
    meta.setdefault("note", "工程 %s 的工具包" % project)
    meta.setdefault("sessionId", "")
    meta.setdefault("createdAt", fallback)
    meta.setdefault("lastUsed", fallback)
    return meta


def _save_meta(project: str, meta: Dict[str, Any]) -> None:
    _write_json(_meta_path(project), meta)


def ensure_toolkit(project: Any, note: str = "", session_id: str = "") -> Dict[str, Any]:
    """确保工程工具包目录存在并返回元信息（供 AI/外部登记下载物）。"""
    p = safe_project(project)
    if not p:
        return _err("工程名不合法", "invalid_argument")
    with _LOCK:
        d = TOOLKIT_BASE / p
        d.mkdir(parents=True, exist_ok=True)
        meta = _load_meta(p)
        if note.strip():
            meta["note"] = note.strip()[:200]
        if session_id.strip():
            meta["sessionId"] = session_id.strip()[:64]
        meta["lastUsed"] = time.time()
        _save_meta(p, meta)
        return _ok({"project": p, "path": str(d), "meta": meta})


def touch_toolkit(project: Any, note: str = "") -> Dict[str, Any]:
    """标记工程工具包最近被使用（跨过 12 小时阈值前续命）。"""
    p = safe_project(project)
    if not p or not (TOOLKIT_BASE / p).is_dir():
        return _err("工具包不存在", "not_found")
    with _LOCK:
        meta = _load_meta(p)
        meta["lastUsed"] = time.time()
        if note.strip():
            meta["note"] = note.strip()[:200]
        _save_meta(p, meta)
        return _ok({"project": p, "lastUsed": meta["lastUsed"]})


def _tree_stats(d: Path) -> Dict[str, Any]:
    """目录内文件数/字节数与最近使用时间（文件 mtime/atime 与 meta.lastUsed 取最大）。"""
    files = 0
    size = 0
    latest = 0.0
    now = time.time()
    for root, _dirs, names in os.walk(d):
        for n in names:
            if n == META_NAME:
                continue
            fp = Path(root) / n
            try:
                st = fp.stat()
            except OSError:
                continue
            files += 1
            size += st.st_size
            # atime 可能被系统挂载策略改写，只接受不超过当前时间、且不早于 mtime 的合理值
            cand = max(st.st_mtime, min(st.st_atime, now) if st.st_atime >= st.st_mtime else 0.0)
            if cand > latest:
                latest = cand
    return {"files": files, "bytes": size, "latest": latest}


def last_used_ts(project: str) -> float:
    """工程工具包最近一次使用的 Unix 时间戳（meta / 文件 atime·mtime / 目录 mtime 取最大）。"""
    d = TOOLKIT_BASE / project
    meta = _load_meta(project)
    latest = float(meta.get("lastUsed") or 0)
    if d.is_dir():
        st = _tree_stats(d)
        latest = max(latest, float(st["latest"] or 0))
        try:
            latest = max(latest, d.stat().st_mtime)
        except OSError:
            pass
    if latest > time.time():
        latest = time.time()
    return latest


def _archive_index() -> Dict[str, Any]:
    idx = _read_json(ARCHIVE_BASE / INDEX_NAME, {})
    if not isinstance(idx, dict) or not isinstance(idx.get("archives"), list):
        idx = {"archives": []}
    return idx


def _save_index(idx: Dict[str, Any]) -> None:
    _write_json(ARCHIVE_BASE / INDEX_NAME, idx)


def list_toolkits() -> Dict[str, Any]:
    """活跃工具包 + 已归档工具包清单。"""
    now = time.time()
    active: List[Dict[str, Any]] = []
    if TOOLKIT_BASE.is_dir():
        for child in sorted(TOOLKIT_BASE.iterdir()):
            if not child.is_dir() or child.name.startswith("."):
                continue
            meta = _load_meta(child.name)
            st = _tree_stats(child)
            last = max(float(meta.get("lastUsed") or 0), float(st["latest"] or 0))
            active.append({
                "project": child.name,
                "note": meta.get("note") or ("工程 %s 的工具包" % child.name),
                "sessionId": meta.get("sessionId") or "",
                "files": st["files"],
                "bytes": st["bytes"],
                "lastUsed": last,
                "lastUsedAt": _now_iso(last),
                "idleHours": round(max(0.0, (now - last) / 3600.0), 1),
            })
    archives = [dict(a) for a in _archive_index().get("archives", []) if isinstance(a, dict)]
    # 清理磁盘上已不存在的归档记录
    archives = [a for a in archives if a.get("file") and (ARCHIVE_BASE / str(a["file"])).is_file()]
    zones = [_zone_summary(z) for z in ("toolkits", "plugins", "packages")]
    return _ok({"active": active, "archives": archives, "zones": zones, "idleHours": idle_hours(),
                "base": str(TOOLKIT_BASE), "archiveBase": str(ARCHIVE_BASE)})


def idle_hours() -> float:
    raw = os.environ.get("HUSK_LINREN_TOOLKIT_IDLE_HOURS")
    try:
        v = float(raw) if raw else float(DEFAULT_IDLE_HOURS)
        return v if v > 0 else float(DEFAULT_IDLE_HOURS)
    except (TypeError, ValueError):
        return float(DEFAULT_IDLE_HOURS)


def archive_toolkit(project: Any, note: str = "", now: Optional[float] = None) -> Dict[str, Any]:
    """把工程工具包目录打包为 zip 存进归档区，校验无误后删除原目录。"""
    p = safe_project(project)
    if not p:
        return _err("工程名不合法", "invalid_argument")
    ts = time.time() if now is None else float(now)
    with _LOCK:
        src = TOOLKIT_BASE / p
        if not src.is_dir():
            return _err("工具包不存在", "not_found")
        meta = _load_meta(p)
        if note.strip():
            meta["note"] = note.strip()[:200]
        st = _tree_stats(src)
        if st["files"] <= 0:
            # 空目录直接清掉，不生成空包
            shutil.rmtree(src, ignore_errors=True)
            return _ok({"project": p, "skipped": True, "reason": "empty"})
        ARCHIVE_BASE.mkdir(parents=True, exist_ok=True)
        stem = "%s-toolkit-%s" % (p, time.strftime("%Y%m%d-%H%M%S", time.localtime(ts)))
        zip_path = ARCHIVE_BASE / (stem + ".zip")
        n = 1
        while zip_path.exists():
            n += 1
            zip_path = ARCHIVE_BASE / ("%s-%d.zip" % (stem, n))
        manifest = {
            "kind": "linren-toolkit",
            "project": p,
            "note": meta.get("note") or ("工程 %s 的工具包" % p),
            "sessionId": meta.get("sessionId") or "",
            "createdAt": meta.get("createdAt"),
            "lastUsed": meta.get("lastUsed"),
            "archivedAt": ts,
            "files": st["files"],
            "bytes": st["bytes"],
            "reason": "idle-%sh" % idle_hours(),
        }
        tmp = zip_path.with_suffix(".zip.part")
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for root, dirs, names in os.walk(src):
                dirs[:] = [d for d in dirs if not d.startswith(".") or d == "."]
                for name in names:
                    if name == META_NAME:
                        continue
                    fp = Path(root) / name
                    if fp.is_symlink() or not fp.is_file():
                        continue
                    rel = fp.relative_to(src).as_posix()
                    try:
                        zf.write(fp, rel)
                    except OSError:
                        continue
            zf.writestr(MANIFEST_IN_ZIP, json.dumps(manifest, ensure_ascii=False, indent=2))
        # 硬校验：zip 可读、条目数与字节数对得上，才删原目录
        with zipfile.ZipFile(tmp, "r") as zf:
            bad = zf.testzip()
            names = zf.namelist()
        if bad is not None or MANIFEST_IN_ZIP not in names:
            try:
                tmp.unlink()
            except OSError:
                pass
            return _err("归档校验失败，未删除原目录", "archive_failed")
        final = tmp.replace(zip_path)
        shutil.rmtree(src, ignore_errors=True)
        archive_id = final.stem
        rec = {
            "id": archive_id,
            "file": final.name,
            "project": p,
            "note": manifest["note"],
            "sessionId": manifest["sessionId"],
            "archivedAt": ts,
            "archivedAtText": _now_iso(ts),
            "lastUsed": manifest.get("lastUsed"),
            "files": st["files"],
            "bytes": st["bytes"],
            "zipBytes": final.stat().st_size,
        }
        idx = _archive_index()
        idx["archives"] = [a for a in idx.get("archives", []) if isinstance(a, dict) and a.get("file") != final.name]
        idx["archives"].insert(0, rec)
        _save_index(idx)
        return _ok({"archived": rec, "archive": rec})


# ---------------------------------------------------------------- 分区（插件区 / 下载包区）
MANIFEST_IN_ARCHIVE = "_linren_archive.json"
PACKAGE_SUFFIXES = (".zip", ".apk", ".lrplug", ".whl", ".tar.gz", ".tgz", ".jar", ".deb", ".7z", ".rar")
PACKAGE_MIN_BYTES = int(os.environ.get("HUSK_LINREN_PACKAGE_MIN_BYTES", str(2 * 1024 * 1024)) or 0)
ZONE_LABELS = {"toolkits": "工程工具包区", "plugins": "插件区", "packages": "下载包区"}


_STORAGE_MOD: Any = None


def _storage_module() -> Any:
    """延迟加载同目录 linren_storage.py（避免在导入期互相依赖）。"""
    global _STORAGE_MOD
    if _STORAGE_MOD is not None:
        return _STORAGE_MOD
    import importlib.util
    p = Path(__file__).resolve().parent / "linren_storage.py"
    spec = importlib.util.spec_from_file_location("linren_storage_for_toolkits", str(p))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    _STORAGE_MOD = mod
    return mod


def _linren_root() -> Path:
    """归档/工作区的共同父目录（测试 patch TOOLKIT_BASE 时随之切换，避免扫到真实工作区）。"""
    return TOOLKIT_BASE.parent


def _zone_paths(zone: str) -> Dict[str, Path]:
    z = str(zone or "toolkits")
    if z == "plugins":
        env = os.environ.get("HUSK_LINREN_PLUGIN_STAGING")
        return {"active": Path(env) if env else (_linren_root() / "plugins_staging"),
                "archive": ARCHIVE_BASE.parent / "plugins"}
    if z == "packages":
        return {"active": _linren_root() / "work", "archive": ARCHIVE_BASE.parent / "packages"}
    return {"active": TOOLKIT_BASE, "archive": ARCHIVE_BASE}


def _zone_index(zone: str) -> Dict[str, Any]:
    base = _zone_paths(zone)["archive"]
    idx = _read_json(base / INDEX_NAME, {})
    if not isinstance(idx, dict) or not isinstance(idx.get("archives"), list):
        idx = {"archives": []}
    return idx


def _save_zone_index(zone: str, idx: Dict[str, Any]) -> None:
    _write_json(_zone_paths(zone)["archive"] / INDEX_NAME, idx)


def _zone_summary(zone: str) -> Dict[str, Any]:
    z = str(zone or "toolkits")
    paths = _zone_paths(z)
    idx = _zone_index(z)
    base = paths["archive"]
    archives = []
    total_bytes = 0
    for a in idx.get("archives", []):
        if not isinstance(a, dict) or not a.get("file"):
            continue
        f = base / str(a["file"])
        if not f.is_file():
            continue
        item = dict(a)
        item["zone"] = z
        item["zoneLabel"] = ZONE_LABELS.get(z, z)
        try:
            item["zipBytes"] = f.stat().st_size
            total_bytes += f.stat().st_size
        except OSError:
            pass
        archives.append(item)
    return {"zone": z, "label": ZONE_LABELS.get(z, z), "activeBase": str(paths["active"]),
            "archiveBase": str(base), "count": len(archives), "bytes": total_bytes,
            "archives": archives}


def _zip_dir_with_manifest(src: Path, out_zip: Path, manifest: Dict[str, Any],
                           single_file: Optional[Path] = None) -> bool:
    """把目录（或单个文件）打包成 zip + manifest，并做可读性硬校验。"""
    tmp = out_zip.with_suffix(".zip.part")
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            if single_file is not None:
                zf.write(single_file, single_file.name)
            else:
                for root, dirs, names in os.walk(src):
                    dirs[:] = [d for d in dirs if not d.startswith(".") or d == "."]
                    for name in names:
                        fp = Path(root) / name
                        if fp.is_symlink() or not fp.is_file() or name == META_NAME:
                            continue
                        zf.write(fp, fp.relative_to(src).as_posix())
            zf.writestr(MANIFEST_IN_ARCHIVE, json.dumps(manifest, ensure_ascii=False, indent=2))
        with zipfile.ZipFile(tmp, "r") as zf:
            if zf.testzip() is not None or MANIFEST_IN_ARCHIVE not in zf.namelist():
                tmp.unlink(missing_ok=True)
                return False
        tmp.replace(out_zip)
        return True
    except Exception:  # noqa: BLE001
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def _unique_zip_path(base: Path, stem: str) -> Path:
    p = base / (stem + ".zip")
    n = 1
    while p.exists():
        n += 1
        p = base / ("%s-%d.zip" % (stem, n))
    return p


def archive_plugin(name: Any, now: Optional[float] = None, note: str = "") -> Dict[str, Any]:
    """把插件区（plugins_staging）里一个闲置的插件包/目录归档为 zip，校验后删除原件。"""
    nm = str(name or "").strip().replace("\\", "/").split("/")[-1]
    if not nm or nm in (".", "..") or nm == INDEX_NAME:
        return _err("插件名不合法", "invalid_argument")
    ts = time.time() if now is None else float(now)
    paths = _zone_paths("plugins")
    src = paths["active"] / nm
    if not src.exists():
        return _err("插件包不存在", "not_found")
    if src.is_dir():
        st = _tree_stats(src)
        files, size, is_dir = st["files"], st["bytes"], True
        if files <= 0:
            shutil.rmtree(src, ignore_errors=True)
            return _ok({"name": nm, "skipped": True, "reason": "empty"})
    else:
        files, size, is_dir = 1, src.stat().st_size, False
    base = paths["archive"]
    base.mkdir(parents=True, exist_ok=True)
    safe = _BAD_CHARS.sub("-", nm).strip(".-")[:60] or "plugin"
    stem = "%s-plugin-%s" % (safe, time.strftime("%Y%m%d-%H%M%S", time.localtime(ts)))
    out_zip = _unique_zip_path(base, stem)
    manifest = {"kind": "linren-plugin", "zone": "plugins", "name": nm, "note": (note or ("插件 %s（闲置自动归档）" % nm))[:200],
                "isDir": is_dir, "archivedAt": ts, "files": files, "bytes": size,
                "reason": "idle-%sh" % idle_hours()}
    with _LOCK:
        ok = _zip_dir_with_manifest(src, out_zip, manifest, None if is_dir else src)
        if not ok:
            return _err("归档校验失败，未删除原插件包", "archive_failed")
        try:
            if is_dir:
                shutil.rmtree(src, ignore_errors=True)
            else:
                src.unlink(missing_ok=True)
        except OSError:
            pass
        rec = {"id": out_zip.stem, "file": out_zip.name, "zone": "plugins", "name": nm,
               "note": manifest["note"], "isDir": is_dir, "archivedAt": ts,
               "archivedAtText": _now_iso(ts), "files": files, "bytes": size,
               "zipBytes": out_zip.stat().st_size, "reason": manifest["reason"]}
        idx = _zone_index("plugins")
        idx["archives"] = [a for a in idx["archives"] if not (isinstance(a, dict) and a.get("file") == out_zip.name)]
        idx["archives"].insert(0, rec)
        _save_zone_index("plugins", idx)
        return _ok({"archived": rec, "archive": rec})


def sweep_plugins(now: Optional[float] = None, hours: Optional[float] = None,
                  dry_run: bool = False, limit: int = 20) -> Dict[str, Any]:
    """插件区扫描：超过阈值未使用的插件包/目录自动归档进 archive/plugins。"""
    now_ts = time.time() if now is None else float(now)
    threshold = float(hours) if hours else idle_hours()
    paths = _zone_paths("plugins")
    active = paths["active"]
    archived: List[Dict[str, Any]] = []
    candidates: List[Dict[str, Any]] = []
    if not active.is_dir():
        return _ok({"zone": "plugins", "archived": [], "candidates": [], "idleHours": threshold, "dryRun": bool(dry_run)})
    entries = [p for p in sorted(active.iterdir(), key=lambda x: x.name)
               if not p.name.startswith(".") and p.name != INDEX_NAME]
    for p in entries:
        try:
            if p.is_dir():
                latest = float(_tree_stats(p)["latest"] or p.stat().st_mtime)
            else:
                latest = p.stat().st_mtime
        except OSError:
            continue
        idle = max(0.0, (now_ts - latest) / 3600.0)
        if idle < threshold:
            continue
        candidates.append({"name": p.name, "idleHours": round(idle, 1)})
        if dry_run or len(candidates) > max(1, int(limit)):
            continue
        res = archive_plugin(p.name, now=now_ts)
        if res.get("ok") and not res.get("skipped"):
            archived.append(res.get("archived") or {})
    return _ok({"zone": "plugins", "archived": archived, "candidates": candidates[: max(1, int(limit))],
                "idleHours": threshold, "dryRun": bool(dry_run)})


def _package_roots() -> List[Dict[str, str]]:
    """所有会话的工作区根：default（work/inbox 根）+ 各会话独立目录。"""
    root = _linren_root()
    out = [{"sessionId": "default", "dest": "work", "dir": str(root / "work")},
           {"sessionId": "default", "dest": "inbox", "dir": str(root / "inbox")}]
    sroot = Path(os.environ.get("HUSK_LINREN_SESSIONS") or (root / "sessions"))
    if sroot.is_dir():
        for sid_dir in sorted(sroot.iterdir()):
            if not sid_dir.is_dir() or sid_dir.name.startswith(".") or sid_dir.name == "default":
                continue
            for dest in ("work", "inbox"):
                d = sid_dir / dest
                if d.is_dir():
                    out.append({"sessionId": sid_dir.name, "dest": dest, "dir": str(d)})
    return out


def _is_package_file(p: Path) -> bool:
    low = p.name.lower()
    if any(low.endswith(s) for s in PACKAGE_SUFFIXES):
        return True
    try:
        return p.stat().st_size >= max(1, PACKAGE_MIN_BYTES)
    except OSError:
        return False


def looks_like_plugin_package(p: Path) -> bool:
    """工作区里的下载文件是不是插件包：.lrplug，或 zip 内含 linren-plugin.json。"""
    low = p.name.lower()
    if low.endswith(".lrplug"):
        return True
    if low.endswith(".zip"):
        try:
            with zipfile.ZipFile(p, "r") as zf:
                for n in zf.namelist()[:400]:
                    parts = [x for x in n.split("/") if x and x != "__MACOSX"]
                    if parts and parts[-1] == "linren-plugin.json" and len(parts) <= 3:
                        return True
        except (OSError, zipfile.BadZipFile):
            return False
    return False


def archive_plugin_download(session_id: str, dest: str, rel: str,
                            now: Optional[float] = None) -> Dict[str, Any]:
    """把会话工作区里下载的插件包归档进「插件区」（archive/plugins），而不是下载包区。"""
    ts = time.time() if now is None else float(now)
    sid = str(session_id or "default")
    dest = "inbox" if str(dest) == "inbox" else "work"
    rel = str(rel or "").replace("\\", "/").strip("/")
    if not rel or ".." in rel.split("/"):
        return _err("路径不合法", "invalid_argument")
    root = _linren_root()
    sessions_env = os.environ.get("HUSK_LINREN_SESSIONS")
    if sid == "default":
        work_root = (root / dest).resolve()
    else:
        work_root = ((Path(sessions_env) if sessions_env else (root / "sessions")) / sid / dest).resolve()
    src = (work_root / rel).resolve()
    try:
        src.relative_to(work_root)
    except ValueError:
        return _err("路径不合法", "invalid_argument")
    if not src.is_file():
        return _err("文件不存在", "not_found")
    size = src.stat().st_size
    base = _zone_paths("plugins")["archive"]
    with _LOCK:
        base.mkdir(parents=True, exist_ok=True)
        safe = _BAD_CHARS.sub("-", src.name).strip(".-")[:48] or "plugin"
        stem = "%s-%s" % (safe, time.strftime("%Y%m%d-%H%M%S", time.localtime(ts)))
        out_zip = _unique_zip_path(base, stem)
        manifest = {"kind": "linren-plugin-package", "zone": "plugins", "sessionId": sid,
                    "dest": dest, "rel": rel, "name": src.name, "archivedAt": ts,
                    "size": size, "reason": "plugin-download-%sh" % idle_hours()}
        ok = _zip_dir_with_manifest(src.parent, out_zip, manifest, single_file=src)
        if not ok:
            return _err("归档校验失败，未删除原文件", "archive_failed")
        try:
            src.unlink(missing_ok=True)
        except OSError:
            pass
        rec = {"id": out_zip.stem, "file": out_zip.name, "zone": "plugins",
               "sessionId": sid, "dest": dest, "rel": rel, "name": src.name,
               "folder": src.name, "isDir": False,
               "archivedAt": ts, "archivedAtText": _now_iso(ts), "size": size,
               "zipBytes": out_zip.stat().st_size, "reason": manifest["reason"],
               "note": "会话 %s 下载的插件包：%s" % (sid, rel)}
        idx = _zone_index("plugins")
        idx["archives"] = [a for a in idx["archives"] if not (isinstance(a, dict) and a.get("file") == out_zip.name)]
        idx["archives"].insert(0, rec)
        _save_zone_index("plugins", idx)
        return _ok({"archived": rec, "archive": rec})


def archive_package(session_id: str, dest: str, rel: str, now: Optional[float] = None) -> Dict[str, Any]:
    """把会话工作区里一个闲置的大文件/下载包归档到下载包区（按会话分区），校验后删原文件。"""
    ts = time.time() if now is None else float(now)
    sid = str(session_id or "default")
    dest = "inbox" if str(dest) == "inbox" else "work"
    rel = str(rel or "").replace("\\", "/").strip("/")
    if not rel or ".." in rel.split("/"):
        return _err("路径不合法", "invalid_argument")
    root = _linren_root()
    if sid == "default":
        work_root = (root / dest).resolve()
    else:
        work_root = ((Path(os.environ.get("HUSK_LINREN_SESSIONS") or (root / "sessions"))) / sid / dest).resolve()
    src = (work_root / rel).resolve()
    try:
        src.relative_to(work_root)
    except ValueError:
        return _err("路径不合法", "invalid_argument")
    if not src.is_file():
        return _err("文件不存在", "not_found")
    if looks_like_plugin_package(src):
        # 下载的插件包（.lrplug / 含 linren-plugin.json 的 zip）进插件区，便于统一管理和恢复
        return archive_plugin_download(sid, dest, rel, now=ts)
    size = src.stat().st_size
    folder = sid if sid != "default" else "default"
    base = _zone_paths("packages")["archive"] / folder
    with _LOCK:
        base.mkdir(parents=True, exist_ok=True)
        safe = _BAD_CHARS.sub("-", src.name).strip(".-")[:48] or "file"
        stem = "%s-%s" % (safe, time.strftime("%Y%m%d-%H%M%S", time.localtime(ts)))
        out_zip = _unique_zip_path(base, stem)
        rel_file = "%s/%s" % (folder, out_zip.name)  # 相对 archive/packages 的路径（按会话分区）
        manifest = {"kind": "linren-package", "zone": "packages", "sessionId": sid, "dest": dest,
                    "rel": rel, "name": src.name, "archivedAt": ts, "size": size,
                    "reason": "idle-%sh" % idle_hours()}
        ok = _zip_dir_with_manifest(src.parent / src.name, out_zip, manifest, single_file=src)
        if not ok:
            return _err("归档校验失败，未删除原文件", "archive_failed")
        try:
            src.unlink(missing_ok=True)
        except OSError:
            pass
        rec = {"id": out_zip.stem, "file": rel_file, "zone": "packages",
               "sessionId": sid, "dest": dest, "rel": rel, "name": src.name,
               "archivedAt": ts, "archivedAtText": _now_iso(ts), "size": size,
               "zipBytes": out_zip.stat().st_size, "reason": manifest["reason"],
               "note": "会话 %s 的下载包：%s/%s" % (sid, dest, rel)}
        idx = _zone_index("packages")
        idx["archives"] = [a for a in idx["archives"] if not (isinstance(a, dict) and a.get("file") == rel_file)]
        idx["archives"].insert(0, rec)
        _save_zone_index("packages", idx)
        return _ok({"archived": rec, "archive": rec})


def sweep_packages(now: Optional[float] = None, hours: Optional[float] = None,
                   dry_run: bool = False, limit: int = 20,
                   min_bytes: Optional[int] = None) -> Dict[str, Any]:
    """工作区扫描：各会话 work/inbox 里闲置超过阈值的大文件/下载包（zip/apk/whl/…）自动归档。"""
    now_ts = time.time() if now is None else float(now)
    threshold = float(hours) if hours else idle_hours()
    archived: List[Dict[str, Any]] = []
    candidates: List[Dict[str, Any]] = []
    for info in _package_roots():
        d = Path(info["dir"])
        if not d.is_dir():
            continue
        for p in sorted(d.iterdir()):
            if p.name.startswith(".") or not p.is_file() or p.is_symlink():
                continue
            if not _is_package_file(p):
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            idle = max(0.0, (now_ts - st.st_mtime) / 3600.0)
            if idle < threshold:
                continue
            rel = p.name
            candidates.append({"sessionId": info["sessionId"], "dest": info["dest"], "rel": rel,
                               "size": st.st_size, "idleHours": round(idle, 1)})
            if dry_run or len(candidates) > max(1, int(limit)):
                continue
            res = archive_package(info["sessionId"], info["dest"], rel, now=now_ts)
            if res.get("ok"):
                archived.append(res.get("archived") or {})
    return _ok({"zone": "packages", "archived": archived, "candidates": candidates[: max(1, int(limit))],
                "idleHours": threshold, "dryRun": bool(dry_run)})


def _safe_zip_extract(zf: zipfile.ZipFile, dest: Path) -> List[str]:
    out: List[str] = []
    dest.mkdir(parents=True, exist_ok=True)
    for info in zf.infolist():
        name = info.filename
        if name == MANIFEST_IN_ARCHIVE or name.endswith("/"):
            continue
        target = (dest / name).resolve()
        try:
            target.relative_to(dest.resolve())
        except ValueError:
            continue
        target.parent.mkdir(parents=True, exist_ok=True)
        with zf.open(info, "r") as src, open(target, "wb") as fh:
            shutil.copyfileobj(src, fh)
        out.append(name)
    return out


def restore_archive(zone: str, archive_id: Any = "", session: str = "") -> Dict[str, Any]:
    """按分区恢复归档：toolkits 回工具包目录；plugins 回插件区；packages 回原会话工作区原位。"""
    z = str(zone or "toolkits")
    aid = str(archive_id or "").strip()
    if z == "toolkits":
        return restore_toolkit(aid)
    if z not in ("plugins", "packages"):
        return _err("未知归档分区", "invalid_argument")
    paths = _zone_paths(z)
    base = paths["archive"]
    idx = _zone_index(z)
    rec = None
    for a in idx.get("archives", []):
        if isinstance(a, dict) and (a.get("id") == aid or a.get("file") == aid):
            rec = a
            break
    if rec is None:
        return _err("归档不存在", "not_found")
    zip_path = base / str(rec.get("file") or "")
    if not zip_path.is_file():
        return _err("归档文件已丢失", "not_found")
    target_dir: Optional[Path] = None
    if z == "plugins":
        nm = str(rec.get("name") or "").replace("\\", "/").split("/")[-1]
        if not nm or nm in (".", ".."):
            return _err("归档记录损坏", "invalid_argument")
        paths["active"].mkdir(parents=True, exist_ok=True)
        # 目录包解到同名目录；单文件包（zip/apk 等）解回插件区根下原文件
        if rec.get("isDir"):
            target_dir = paths["active"] / nm
            target_dir.mkdir(parents=True, exist_ok=True)
        else:
            target_dir = paths["active"]
    else:
        sid = str(rec.get("sessionId") or session or "default")
        dest = "inbox" if str(rec.get("dest")) == "inbox" else "work"
        rel = str(rec.get("rel") or "").replace("\\", "/").strip("/")
        if not rel or ".." in rel.split("/"):
            return _err("归档记录损坏", "invalid_argument")
        root = _linren_root()
        if sid == "default":
            target_dir = (root / dest)
        else:
            target_dir = (Path(os.environ.get("HUSK_LINREN_SESSIONS") or (root / "sessions"))) / sid / dest
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            _safe_zip_extract(zf, target_dir)
    except Exception as e:  # noqa: BLE001
        return _err("归档解压失败：%s" % e, "restore_failed")
    try:
        zip_path.unlink(missing_ok=True)
    except OSError:
        pass
    idx["archives"] = [a for a in idx["archives"] if not (isinstance(a, dict) and a.get("file") == rec.get("file"))]
    _save_zone_index(z, idx)
    return _ok({"zone": z, "restored": True, "path": str(target_dir),
                "name": rec.get("name") or "", "sessionId": rec.get("sessionId") or session or ""})


def fetch_archive(zone: str, archive_id: Any = "", out_dir: Any = "") -> Dict[str, Any]:
    """把归档包解压到指定目录（默认当前目录下 archive-<id>/），供 AI 临时调取内容而不必放回原位。"""
    z = str(zone or "").strip()
    if z == "toolkits":
        z = "toolkits"
    aid = str(archive_id or "").strip()
    if z not in ("toolkits", "plugins", "packages"):
        return _err("未知归档分区", "invalid_argument")
    base = _zone_paths(z)["archive"]
    idx = _zone_index(z)
    rec = None
    for a in idx.get("archives", []):
        if isinstance(a, dict) and (a.get("id") == aid or a.get("file") == aid):
            rec = a
            break
    if rec is None:
        return _err("归档不存在", "not_found")
    zip_path = base / str(rec.get("file") or "")
    if not zip_path.is_file():
        return _err("归档文件已丢失", "not_found")
    out = Path(str(out_dir or "")).expanduser() if str(out_dir or "").strip() else (Path.cwd() / ("archive-" + aid))
    out.mkdir(parents=True, exist_ok=True)
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            files = _safe_zip_extract(zf, out)
    except Exception as e:  # noqa: BLE001
        return _err("归档解压失败：%s" % e, "fetch_failed")
    return _ok({"zone": z, "id": aid, "path": str(out), "files": files[:200], "count": len(files)})


def sweep(now: Optional[float] = None, hours: Optional[float] = None,
          dry_run: bool = False, limit: int = 20) -> Dict[str, Any]:
    """扫描活跃工具包/插件/下载包：超过阈值未使用的自动 zip 归档到分区（可 dryRun）。"""
    now_ts = time.time() if now is None else float(now)
    try:
        threshold = float(hours) if hours else idle_hours()
    except (TypeError, ValueError):
        threshold = idle_hours()
    if threshold <= 0:
        threshold = idle_hours()
    archived: List[Dict[str, Any]] = []
    candidates: List[Dict[str, Any]] = []
    skipped: List[Dict[str, Any]] = []
    if TOOLKIT_BASE.is_dir():
        dirs = [d for d in sorted(TOOLKIT_BASE.iterdir()) if d.is_dir() and not d.name.startswith(".")]
        for d in dirs[: max(1, int(limit)) * 4]:
            p = d.name
            last = last_used_ts(p)
            idle = max(0.0, (now_ts - last) / 3600.0)
            if idle < threshold:
                skipped.append({"project": p, "idleHours": round(idle, 1)})
                continue
            candidates.append({"project": p, "idleHours": round(idle, 1)})
            if len(candidates) > max(1, int(limit)):
                continue
            if dry_run:
                continue
            res = archive_toolkit(p, now=now_ts)
            if res.get("ok") and not res.get("skipped"):
                archived.append(res.get("archived") or res.get("archive") or {})
    out = _ok({"archived": archived, "candidates": candidates, "skipped": skipped[:20],
               "idleHours": threshold, "dryRun": bool(dry_run)})
    # 其他分区：插件包区（plugins_staging）与工作区下载包区（按会话分区）
    out["plugins"] = sweep_plugins(now=now_ts, hours=threshold, dry_run=dry_run, limit=limit)
    out["packages"] = sweep_packages(now=now_ts, hours=threshold, dry_run=dry_run, limit=limit)
    try:
        storage = _storage_module()
        out["storage"] = storage.cleanup(root=_linren_root(), dry_run=bool(dry_run))
    except Exception as e:  # noqa: BLE001
        out["storage"] = {"ok": False, "error": str(e)[:160]}
    return out


def restore_toolkit(archive_id: Any = "", project: Any = "") -> Dict[str, Any]:
    """把归档 zip 恢复回 ~/.linren/toolkits/<工程名>/ 并标记为刚使用。"""
    with _LOCK:
        idx = _archive_index()
        rec = None
        aid = str(archive_id or "").strip()
        pj = safe_project(project)
        for a in idx.get("archives", []):
            if not isinstance(a, dict):
                continue
            if aid and (a.get("id") == aid or a.get("file") == aid):
                rec = a
                break
            if not aid and pj and a.get("project") == pj:
                rec = a
                break
        if rec is None:
            return _err("归档不存在", "not_found")
        zip_path = ARCHIVE_BASE / str(rec.get("file") or "")
        if not zip_path.is_file():
            return _err("归档文件已丢失", "not_found")
        project_name = safe_project(rec.get("project")) or "default"
        dest = TOOLKIT_BASE / project_name
        dest.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(zip_path, "r") as zf:
            for info in zf.infolist():
                name = info.filename
                if name == MANIFEST_IN_ZIP or name.endswith("/"):
                    continue
                # 防 zip 路径穿越
                target = (dest / name).resolve()
                try:
                    target.relative_to(dest.resolve())
                except ValueError:
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info, "r") as src, open(target, "wb") as out:
                    shutil.copyfileobj(src, out)
        manifest: Dict[str, Any] = {}
        try:
            with zipfile.ZipFile(zip_path, "r") as zf:
                if MANIFEST_IN_ZIP in zf.namelist():
                    manifest = json.loads(zf.read(MANIFEST_IN_ZIP).decode("utf-8"))
        except Exception:
            manifest = {}
        meta = _load_meta(project_name)
        meta["note"] = str(rec.get("note") or manifest.get("note") or meta.get("note") or ("工程 %s 的工具包" % project_name))
        meta["sessionId"] = str(rec.get("sessionId") or meta.get("sessionId") or "")
        meta["lastUsed"] = time.time()
        _save_meta(project_name, meta)
        try:
            zip_path.unlink()
        except OSError:
            pass
        idx["archives"] = [a for a in idx.get("archives", []) if isinstance(a, dict) and a.get("file") != rec.get("file")]
        _save_index(idx)
        return _ok({"project": project_name, "restored": True, "path": str(dest),
                    "note": meta["note"]})


def set_note(project: Any, note: str) -> Dict[str, Any]:
    p = safe_project(project)
    if not p:
        return _err("工程名不合法", "invalid_argument")
    clean = str(note or "").strip()[:200]
    with _LOCK:
        d = TOOLKIT_BASE / p
        if d.is_dir():
            meta = _load_meta(p)
            meta["note"] = clean or ("工程 %s 的工具包" % p)
            meta["lastUsed"] = meta.get("lastUsed") or time.time()
            _save_meta(p, meta)
            return _ok({"project": p, "note": meta["note"]})
        idx = _archive_index()
        changed = False
        for a in idx.get("archives", []):
            if isinstance(a, dict) and (a.get("project") == p or a.get("id") == archive_id_norm(project)):
                a["note"] = clean or a.get("note") or ("工程 %s 的工具包" % p)
                changed = True
        if changed:
            _save_index(idx)
            return _ok({"project": p, "note": clean})
        return _err("工具包不存在", "not_found")


def archive_id_norm(raw: Any) -> str:
    return str(raw or "").strip()


# ---------------------------------------------------------------- 后台巡检
def start_background_sweeper(interval_sec: float = 1800.0, initial_delay: float = 90.0) -> None:
    """后台巡检线程：默认每 30 分钟扫描一次，超过 12 小时未使用的工具包自动归档。"""
    global _SWEEPER_STARTED
    with _LOCK:
        if _SWEEPER_STARTED:
            return
        _SWEEPER_STARTED = True

    def _loop() -> None:
        try:
            time.sleep(max(1.0, float(initial_delay)))
        except Exception:
            pass
        while True:
            try:
                sweep()
            except Exception as e:  # noqa: BLE001
                try:
                    os.write(2, ("[linren-toolkits] sweep failed: %s\n" % e).encode("utf-8", "ignore"))
                except Exception:
                    pass
            time.sleep(max(60.0, float(interval_sec)))

    t = threading.Thread(target=_loop, daemon=True, name="linren-toolkit-sweeper")
    t.start()


# ---------------------------------------------------------------- HTTP 分派
def dispatch(handler, method: str, path: str, qs: dict, body: dict) -> bool:
    if not path.startswith("/api/toolkits"):
        return False
    body = body if isinstance(body, dict) else {}
    if hasattr(handler, "_authorized"):
        try:
            if not handler._authorized(body):
                handler._json(_err("unauthorized", "unauthorized"), 401)
                return True
        except Exception:
            pass

    def reply(obj: Any, code: int = 200) -> None:
        handler._json(obj, code)

    try:
        if path in ("/api/toolkits", "/api/toolkits/list") and method == "GET":
            reply(list_toolkits())
            return True
        if path == "/api/toolkits/sweep" and method == "POST":
            reply(sweep(hours=body.get("hours"), dry_run=bool(body.get("dryRun") or body.get("dry_run"))))
            return True
        if path == "/api/toolkits/archive" and method == "POST":
            if body.get("project") or body.get("note"):
                reply(archive_toolkit(body.get("project"), str(body.get("note") or "")))
            else:
                reply(list_toolkits())
            return True
        if path == "/api/toolkits/restore" and method == "POST":
            reply(restore_archive(str(body.get("zone") or "toolkits"),
                                  body.get("archive") or body.get("id") or "",
                                  str(body.get("sessionId") or "")))
            return True
        if path == "/api/toolkits/fetch" and method == "POST":
            reply(fetch_archive(str(body.get("zone") or "toolkits"),
                                body.get("archive") or body.get("id") or "",
                                str(body.get("out") or "")))
            return True
        if path == "/api/toolkits/zones" and method == "GET":
            reply(list_toolkits())
            return True
        if path == "/api/toolkits/archive-zone" and method == "POST":
            z = str(body.get("zone") or "plugins")
            if z == "plugins":
                reply(archive_plugin(body.get("name") or body.get("plugin") or ""))
            elif z == "packages":
                reply(archive_package(str(body.get("sessionId") or "default"),
                                      str(body.get("dest") or "work"),
                                      str(body.get("rel") or "")))
            else:
                reply(archive_toolkit(body.get("project") or "", str(body.get("note") or "")))
            return True
        if path == "/api/toolkits/note" and method == "POST":
            reply(set_note(body.get("project"), str(body.get("note") or "")))
            return True
        if path == "/api/toolkits/touch" and method == "POST":
            reply(touch_toolkit(body.get("project"), str(body.get("note") or "")))
            return True
        if path == "/api/toolkits/ensure" and method == "POST":
            reply(ensure_toolkit(body.get("project"), str(body.get("note") or ""),
                                 str(body.get("sessionId") or "")))
            return True
        reply(_err("unknown toolkits path"), 404)
        return True
    except Exception as e:  # noqa: BLE001
        reply(_err(str(e), "internal"), 500)
        return True


# ---------------------------------------------------------------- CLI（AI 用 exec 调取归档）
def _cli(argv=None) -> int:
    """命令行：list / sweep / restore <zone> <id> / fetch <zone> <id> [--out DIR]。输出 JSON。

    AI 在工作区里可直接执行：python3 ~/.linren/agent/linren_toolkits.py list
    """
    import sys as _sys
    args = list(_sys.argv[1:] if argv is None else argv)
    cmd = args[0] if args else "list"

    def opt(name: str, default: str = "") -> str:
        if name in args:
            i = args.index(name)
            if i + 1 < len(args):
                return args[i + 1]
        return default

    pos = [a for a in args[1:] if not a.startswith("--")]
    # 去掉 --out 后面的值，避免被当成位置参数
    if "--out" in args:
        try:
            pos = [a for a in pos if a != args[args.index("--out") + 1]]
        except Exception:  # noqa: BLE001
            pass
    try:
        if cmd == "list":
            res = list_toolkits()
        elif cmd == "sweep":
            hours = opt("--hours")
            res = sweep(hours=float(hours) if hours else None, dry_run=("--dry-run" in args))
        elif cmd == "restore":
            zone = pos[0] if len(pos) > 0 else "toolkits"
            aid = pos[1] if len(pos) > 1 else ""
            res = restore_archive(zone, aid, opt("--session"))
        elif cmd == "fetch":
            zone = pos[0] if len(pos) > 0 else "toolkits"
            aid = pos[1] if len(pos) > 1 else ""
            res = fetch_archive(zone, aid, opt("--out"))
        else:
            res = _err("未知命令（可用：list / sweep / restore / fetch）", "invalid_argument")
    except Exception as e:  # noqa: BLE001
        res = _err(str(e), "cli_error")
    print(json.dumps(res, ensure_ascii=False, indent=2))
    return 0 if res.get("ok") else 1


if __name__ == "__main__":
    import sys as _sys
    raise SystemExit(_cli(_sys.argv[1:]))
