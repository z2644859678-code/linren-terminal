#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
工作区 / 导入 / ZIP+HTML 联测 / AI 工具目录 / 搜索与 GitHub 配置
路径：/root/.linren/work  （工作归档）
     /root/.linren/inbox （对话框可见导入）
"""
from __future__ import annotations

import base64
import hashlib
import io
import json
import mimetypes
import os
import re
import shutil
import threading
import time
import uuid
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional
from urllib.parse import quote, urlparse
from urllib.request import Request, urlopen

WORK_BASE = Path(os.environ.get("HUSK_LINREN_WORK", "/root/.linren/work"))
INBOX_BASE = Path(os.environ.get("HUSK_LINREN_INBOX", "/root/.linren/inbox"))
PREVIEW_BASE = Path(os.environ.get("HUSK_LINREN_PREVIEW", "/root/.linren/preview"))
_WORK_BASE_INIT = WORK_BASE
SESSIONS_BASE = Path(os.environ.get("HUSK_LINREN_SESSIONS", str(_WORK_BASE_INIT.parent / "sessions")))
WORK, INBOX, PREVIEW = WORK_BASE, INBOX_BASE, PREVIEW_BASE
CFG = Path(os.environ.get("HUSK_LINREN_AI_SERVICES", "/root/.linren/ai_services.json"))
MAX_IMPORT = 100 * 1024 * 1024  # 100MB
HISTORY_DIRNAME = ".history"
MAX_HISTORY_VERSIONS = 10
MAX_SAVE_BYTES = 200000  # 与适配层保存上限一致：备份只留文本/小文件
DELETED_LOG_NAME = ".linren-deleted.jsonl"
MAX_DELETED_EVENTS = 40


_BOUND_SID = "default"
# 工作区根（WORK/INBOX/PREVIEW/_BOUND_SID）是模块级状态：并发请求/多会话后台任务必须串行绑定与操作
WS_LOCK = threading.RLock()


def _safe_sid(raw: Any) -> str:
    s = re.sub(r"[^A-Za-z0-9_.-]", "_", str(raw or ""))[:64].strip(".")
    return s or "default"


def sessions_base() -> Path:
    """会话隔离根目录（每个窗口一个专属文件夹，独立于 default 根，避免 default 看见 sessions/）。

    测试会把 WORK_BASE 指到临时目录，这里动态跟随 WORK_BASE 的父目录；可用 HUSK_LINREN_SESSIONS 显式覆盖。
    """
    env = os.environ.get("HUSK_LINREN_SESSIONS")
    if env:
        return Path(env)
    # 测试只改 WORK_BASE 时同步跟随（初始 /root/.linren/work 的父目录为 /root/.linren）
    if WORK_BASE != _WORK_BASE_INIT:
        return WORK_BASE.parent / "sessions"
    return SESSIONS_BASE


def session_root(sid: str) -> Path:
    """某会话的专属文件夹：{sessions}/<sid>/{work,inbox,preview,ai-memory.json}。"""
    s = _safe_sid(sid)
    if s == "default":
        return WORK_BASE.parent / "sessions" / "default"  # 仅用于目录展示，default 实际仍用全局根
    return sessions_base() / s


def scratch_root(sid: str) -> Path:
    """会话专属临时缓存目录（不在 work/inbox/preview 分区内，不出现在文件列表）。"""
    s = _safe_sid(sid)
    if s == "default":
        return WORK_BASE.parent / "scratch"
    return session_root(s) / "scratch"


def clear_scratch(sid: str) -> int:
    """清空会话临时缓存（保留目录本身），返回删除条目数；失败不抛异常。"""
    d = scratch_root(sid)
    n = 0
    try:
        if not d.is_dir():
            return 0
        for ch in d.iterdir():
            try:
                if ch.is_dir() and not ch.is_symlink():
                    shutil.rmtree(ch, ignore_errors=True)
                else:
                    ch.unlink()
                n += 1
            except OSError:
                pass
    except OSError:
        pass
    return n


def _migrate_legacy_session(sid: str) -> None:
    """把旧布局（work/sessions/<sid>、inbox/sessions/<sid>、preview/sessions/<sid>）迁到新会话根。"""
    s = _safe_sid(sid)
    if s == "default":
        return
    try:
        dst_root = session_root(s)
        pairs = (
            (WORK_BASE / "sessions" / s / "work", dst_root / "work"),
            (INBOX_BASE / "sessions" / s / "inbox", dst_root / "inbox"),
            (PREVIEW_BASE / "sessions" / s / "preview", dst_root / "preview"),
            (WORK_BASE / "sessions" / s / "ai-memory.json", dst_root / "ai-memory.json"),
        )
        for src, dst in pairs:
            if src.exists() and not dst.exists():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.move(str(src), str(dst))
    except Exception:  # noqa: BLE001
        pass


def bind_session(handler) -> str:
    """按 X-Linren-Session 把工作区根目录隔离到独立会话文件夹，避免跨会话文件污染。

    新布局：{sessions}/<sid>/{work,inbox,preview}（sessions 独立于 work 根，
    default 会话看不到其他会话目录）；旧布局的会话目录在首次绑定时自动迁移。
    """
    global WORK, INBOX, PREVIEW, _BOUND_SID
    raw = ""
    try:
        raw = str((handler.headers.get("X-Linren-Session") or "")).strip()
    except Exception:
        pass
    sid = _safe_sid(raw)
    if sid == "default":
        WORK, INBOX, PREVIEW = WORK_BASE, INBOX_BASE, PREVIEW_BASE
    else:
        _migrate_legacy_session(sid)
        root = session_root(sid)
        WORK = root / "work"
        INBOX = root / "inbox"
        PREVIEW = root / "preview"
    _BOUND_SID = sid
    return sid


TEXT_EXT = {
    ".html", ".htm", ".css", ".js", ".mjs", ".ts", ".tsx", ".jsx",
    ".json", ".md", ".txt", ".py", ".sh", ".xml", ".yml", ".yaml",
    ".gradle", ".kt", ".java", ".c", ".cpp", ".h", ".rs", ".go",
    ".toml", ".ini", ".cfg", ".vue", ".svelte", ".sql", ".csv",
}


def _ok(**kw):
    o = {"ok": True}
    o.update(kw)
    return o


def _err(msg, code="error", **kw):
    return {"ok": False, "error": msg, "errorClass": code, **kw}


def _ensure():
    WORK.mkdir(parents=True, exist_ok=True)
    INBOX.mkdir(parents=True, exist_ok=True)
    PREVIEW.mkdir(parents=True, exist_ok=True)


def _safe_name(name: str) -> str:
    """保留中文、括号与常见符号，仅剔除路径分隔符与控制字符。"""
    s = os.path.basename(str(name or "file")).strip()
    s = "".join(ch for ch in s if ch >= " " and ch not in "/\\\0" and ord(ch) != 127)
    if s in ("", ".", ".."):
        return "file"
    return s[:120]


def _is_legacy_sessions_dir(p: Path) -> bool:
    """旧布局里 default 根下残留的 sessions/（装着其他会话工作区）；任何清单不得暴露。"""
    try:
        if not p.is_dir() or p.name != "sessions":
            return False
        parent = str(p.parent.resolve())
        return parent in (str(WORK_BASE.resolve()), str(INBOX_BASE.resolve()), str(PREVIEW_BASE.resolve()))
    except OSError:
        return False


def list_dir(root: Path, rel: str = "", depth: int = 3) -> List[dict]:
    base = (root / rel).resolve()
    if not str(base).startswith(str(root.resolve())):
        return []
    out = []
    if not base.exists():
        return out

    def walk(p: Path, d: int, prefix: str):
        if d < 0:
            return
        try:
            items = sorted(p.iterdir(), key=lambda x: (not x.is_dir(), x.name.lower()))
        except Exception:
            return
        # 以 . 开头的文件/目录（含 .history 备份目录）不进清单；旧 sessions/ 目录也不进清单
        items = [c for c in items if not c.name.startswith(".") and not _is_legacy_sessions_dir(c)]
        for c in items[:200]:
            try:
                st = c.stat()
                entry = {
                    "name": c.name,
                    "path": str(c.relative_to(root)),
                    "isDir": c.is_dir(),
                    "size": st.st_size if c.is_file() else 0,
                    "mtime": int(st.st_mtime),
                }
                out.append(entry)
                if c.is_dir() and d > 0:
                    walk(c, d - 1, entry["path"])
            except Exception:
                pass

    walk(base, depth, rel)
    return out


def _unique_file(root: Path, name: str, data: bytes):
    """P1-1 同名策略：同内容覆盖；不同内容加 _N 后缀；绝不生成时间戳前缀/目录。"""
    stem, ext = Path(name).stem, Path(name).suffix
    candidate, n = name, 0
    while n <= 200:
        p = root / candidate
        if not p.exists():
            return p, "created", n > 0
        try:
            if p.is_file() and p.read_bytes() == data:
                return p, "overwrite_same", n > 0
        except OSError:
            pass
        n += 1
        candidate = "%s_%d%s" % (stem, n, ext)
    return root / ("%s_%s%s" % (stem, uuid.uuid4().hex[:8], ext)), "created", True


def _unique_dir(root: Path, stem: str, name: str, data: bytes):
    """ZIP 目录同名策略：同名同内容复用覆盖，不同内容加 _N 后缀。"""
    candidate, n = stem, 0
    while n <= 200:
        folder = root / candidate
        old = folder / name
        if not folder.exists():
            return folder, "created", n > 0
        try:
            if old.is_file() and old.read_bytes() == data:
                return folder, "overwrite_same", n > 0
        except OSError:
            pass
        n += 1
        candidate = "%s_%d" % (stem, n)
    return root / ("%s_%s" % (stem, uuid.uuid4().hex[:8])), "created", True


def _dest_root_for(sid: str, dest: str) -> Path:
    """某会话的 work/inbox 根（default 用全局根，其余用 sessions/<sid>/{work,inbox}）。"""
    s = _safe_sid(sid)
    is_work = str(dest or "work") == "work"
    if s == "default":
        return WORK_BASE if is_work else INBOX_BASE
    return session_root(s) / ("work" if is_work else "inbox")


def _unique_target(dst: Path) -> Path:
    """目标已存在时找不冲突的新名字（文件保留扩展名 _2/_3…；目录加 _2 后缀）。"""
    if not dst.exists():
        return dst
    if dst.is_file() or (dst.suffix and not dst.is_dir()):
        stem, suffix = dst.stem, dst.suffix
        n = 2
        while True:
            cand = dst.with_name("%s_%d%s" % (stem, n, suffix))
            if not cand.exists():
                return cand
            n += 1
    n = 2
    while True:
        cand = dst.with_name("%s_%d" % (dst.name, n))
        if not cand.exists():
            return cand
        n += 1


def move_workspace_file(rel: str, from_dest: str = "work", to_session: str = "",
                        to_dest: str = "work", to_sub: str = "") -> dict:
    """把当前会话工作区里的文件/目录移到指定会话的 work/inbox（工作区归属可改）。

    to_sub 可选：目标会话工作区下的子文件夹（相对路径），不传则直接放目标工作区根。
    """
    _ensure()
    from_dest = str(from_dest or "work")
    to_dest = str(to_dest or "work")
    if from_dest not in ("work", "inbox") or to_dest not in ("work", "inbox"):
        return _err("dest 只能是 work/inbox", "invalid")
    parts = _rel_parts(rel)
    if not parts or any(p == ".." for p in parts):
        return _err("路径非法", "path")
    rel_s = "/".join(parts)
    src_root = WORK if from_dest == "work" else INBOX
    if _blocked_rel(src_root, rel_s):
        return _err("禁止访问其他会话的工作区（sessions/）", "path")
    src_root_r = src_root.resolve()
    src = (src_root_r / Path(*parts)).resolve()
    if src != src_root_r and not str(src).startswith(str(src_root_r) + os.sep):
        return _err("路径非法", "path")
    if not src.exists():
        return _err("文件不存在", "not_found")
    tsid = _safe_sid(to_session)
    sub_parts = _rel_parts(to_sub) if str(to_sub or "").strip() else []
    if any(p == ".." for p in sub_parts):
        return _err("目标子文件夹路径非法", "path")
    if tsid == _BOUND_SID and to_dest == from_dest and not sub_parts:
        return _err("已经在当前工作区", "same")
    dst_root = _dest_root_for(tsid, to_dest)
    if sub_parts:
        dst_root = dst_root.joinpath(*sub_parts)
    try:
        dst_root.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return _err("无法创建目标工作区：%s" % e, "io")
    dst_root_r = dst_root.resolve()
    dst = dst_root_r / Path(*parts)
    if dst == src:
        return _err("已经在当前工作区", "same")
    try:
        dst.parent.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return _err("无法创建目标目录：%s" % e, "io")
    is_dir = src.is_dir()
    renamed = ""
    if dst.exists():
        dst2 = _unique_target(dst)
        if dst2 != dst:
            renamed = dst2.name
        dst = dst2
    try:
        shutil.move(str(src), str(dst))
    except OSError as e:
        return _err("移动失败：%s" % e, "io")
    try:
        new_rel = str(dst.relative_to(dst_root_r))
    except ValueError:
        new_rel = dst.name
    if sub_parts:
        new_rel = "/".join(sub_parts + ([new_rel] if new_rel and new_rel != "." else []))
    return _ok(rel=new_rel, fromRel=rel_s, dest=to_dest, fromDest=from_dest,
               sessionId=tsid, name=dst.name, isDir=is_dir, renamed=renamed,
               message="已移到目标工作区")


def import_bytes(name: str, data: bytes, dest: str = "inbox",
                 expected_sha256: str = "", target_sid: str = "",
                 subdir: str = "") -> dict:
    """图1：导入不解压、原样存放；导入前后 sha256 一致才算成功。

    ZIP 与其它文件一视同仁：只写一个最终文件到目标根，绝不 extractall，
    不生成目录/时间戳前缀；同内容覆盖，不同内容加 _N 后缀。
    """
    _ensure()
    if len(data) > MAX_IMPORT:
        return _err("文件过大（>%dMB）" % (MAX_IMPORT // 1024 // 1024), "too_large")
    digest = hashlib.sha256(data).hexdigest()
    if expected_sha256 and str(expected_sha256).strip().lower() != digest:
        return _err("导入前后 sha256 不一致，已判定失败", "sha_mismatch", sha256=digest)
    name = _safe_name(name)
    sub_parts = _rel_parts(subdir) if str(subdir or "").strip() else []
    if any(p == ".." for p in sub_parts):
        return _err("目标子文件夹路径非法", "path")
    tgt = _safe_sid(target_sid) if str(target_sid or "").strip() else ""
    if tgt:
        base_root = _dest_root_for(tgt, dest)
    else:
        base_root = INBOX if dest != "work" else WORK
    target_root = base_root.joinpath(*sub_parts) if sub_parts else base_root
    try:
        target_root.mkdir(parents=True, exist_ok=True)
    except OSError as e:
        return _err("无法创建目标工作区：%s" % e, "io")
    fpath, action, renamed = _unique_file(target_root, name, data)
    fpath.write_bytes(data)
    # 落盘后再核一次，确保"文件夹里什么样这里就什么样"
    try:
        if hashlib.sha256(fpath.read_bytes()).hexdigest() != digest:
            return _err("落盘后 sha256 校验失败", "sha_mismatch", sha256=digest)
    except OSError as e:
        return _err("落盘校验不可读：" + str(e), "sha_mismatch")
    lower = name.lower()
    kind = "zip" if lower.endswith((".zip", ".lrplug")) else \
        ("html" if lower.endswith((".html", ".htm")) else "file")
    return _ok(
        path=str(fpath), rel=str(fpath.relative_to(base_root)),
        sessionId=tgt or _BOUND_SID, subdir="/".join(sub_parts),
        kind=kind, dest=dest, action=action, autoNamed=renamed,
        name=fpath.name, size=len(data), sha256=digest, mtime=int(time.time()),
        htmlFiles=[fpath.name] if kind == "html" else [],
        message="文件已原样保存（不解压）" + ("（同名不同内容，已加后缀）" if renamed else
                    "（同名同内容，已覆盖）" if action == "overwrite_same" else ""),
    )


def import_b64(name: str, content_b64: str, dest: str = "inbox",
                sha256: str = "", target_sid: str = "", subdir: str = "") -> dict:
    try:
        raw = base64.b64decode(content_b64)
    except Exception:
        return _err("base64 无效", "bad_b64")
    return import_bytes(name, raw, dest, sha256, target_sid, subdir)


def import_chunk(name: str, content_b64: str, upload_id: str,
                 index: int, total: int, dest: str = "inbox",
                 sha256: str = "", target_sid: str = "", subdir: str = "") -> dict:
    """分片导入：规避本机 agent 单次 HTTP 请求体 1MB 上限，最后一片才落盘。"""
    _ensure()
    uid = str(upload_id or "")
    if not re.fullmatch(r"[A-Za-z0-9_-]{4,48}", uid):
        return _err("上传标识不合法")
    try:
        idx, tot = int(index), int(total)
    except (TypeError, ValueError):
        return _err("分片序号不合法")
    if tot < 1 or tot > 200 or idx < 0 or idx >= tot:
        return _err("分片序号越界")
    try:
        raw = base64.b64decode(content_b64 or "")
    except Exception:
        return _err("base64 无效", "bad_b64")
    if not raw or len(raw) > 512 * 1024:
        return _err("分片为空或超过 512KB")
    tmp = PREVIEW / ".uploads" / uid
    tmp.mkdir(parents=True, exist_ok=True)
    (tmp / ("%05d.part" % idx)).write_bytes(raw)
    if idx < tot - 1:
        return _ok(pending=True, index=idx, total=tot, size=len(raw))
    parts = sorted(tmp.glob("*.part"))
    if len(parts) != tot:
        return _err("分片缺失，需重新上传")
    data = b"".join(p.read_bytes() for p in parts)
    try:
        shutil.rmtree(tmp)
    except Exception:
        pass
    return import_bytes(name, data, dest, sha256, target_sid, subdir)


def _history_eligible(data: bytes) -> bool:
    """只备份文本/小文件（沿用保存上限），超大二进制不备份。"""
    if len(data) > MAX_SAVE_BYTES:
        return False
    sample = data[:2048]
    if b"\x00" in sample:
        return False
    try:
        sample.decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


def _rel_parts(rel: str) -> List[str]:
    return [p for p in str(rel or "").replace("\\", "/").split("/") if p not in ("", ".")]


def _backup_before_write(root: Path, rel: str, data: bytes) -> Optional[str]:
    """覆盖写入前把旧内容留档到 <root>/.history/<rel>/<时间戳版本>/<文件名>。

    目标不存在、内容相同、非文本/超大旧文件均不留档；同一原文件最多保留 10 份，
    超出删除时间戳最旧的版本目录。返回新版本号或 None。
    """
    parts = _rel_parts(rel)
    if not parts or any(p == ".." for p in parts):
        return None
    root_resolved = root.resolve()
    p = (root_resolved / Path(*parts)).resolve()
    if not str(p).startswith(str(root_resolved) + os.sep):
        return None
    if not p.is_file():
        return None
    try:
        old = p.read_bytes()
    except OSError:
        return None
    if old == data or not _history_eligible(old):
        return None
    hroot = root_resolved / HISTORY_DIRNAME / Path(*parts)
    try:
        hroot.mkdir(parents=True, exist_ok=True)
        base = time.strftime("%Y%m%d-%H%M%S")
        maxn = 0
        for name in [d.name for d in hroot.iterdir()
                     if d.is_dir() and re.fullmatch(r"\d{8}-\d{6}(-\d+)?", d.name)]:
            if name == base:
                maxn = max(maxn, 1)
            elif name.startswith(base + "-"):
                try:
                    maxn = max(maxn, int(name.rsplit("-", 1)[1]))
                except ValueError:
                    pass
        version = base if maxn == 0 else "%s-%03d" % (base, maxn + 1)
        vdir = hroot / version
        vdir.mkdir(parents=True, exist_ok=False)
        (vdir / p.name).write_bytes(old)
        versions = sorted([d for d in hroot.iterdir()
                           if d.is_dir() and re.fullmatch(r"\d{8}-\d{6}(-\d+)?", d.name)])
        while len(versions) > MAX_HISTORY_VERSIONS:
            victim = versions.pop(0)
            shutil.rmtree(victim, ignore_errors=True)
        return version
    except OSError:
        return None


def save_text(rel_path: str, content: str, dest: str = "work") -> dict:
    _ensure()
    root = WORK if dest == "work" else INBOX
    rel_path = rel_path.lstrip("/").replace("..", "")
    if _blocked_rel(root, rel_path):
        return _err("禁止访问其他会话的工作区（sessions/）", "path")
    p = (root / rel_path).resolve()
    if not str(p).startswith(str(root.resolve())):
        return _err("路径非法", "path")
    p.parent.mkdir(parents=True, exist_ok=True)
    data = content.encode("utf-8")
    _backup_before_write(root, rel_path, data)
    p.write_bytes(data)
    return _ok(path=str(p), rel=rel_path, dest=dest, size=p.stat().st_size)


def restore_text(rel_path: str, version: Optional[str] = None, dest: str = "work") -> dict:
    """把工作区文件恢复到 .history 中的历史版本；写回前先备份当前内容。"""
    _ensure()
    if dest not in ("work", "inbox"):
        return _err("dest 只能是 work/inbox", "invalid")
    root = WORK if dest == "work" else INBOX
    parts = _rel_parts(rel_path)
    if not parts or any(p == ".." for p in parts):
        return _err("路径非法", "path")
    rel = "/".join(parts)
    root_resolved = root.resolve()
    p = (root_resolved / Path(*parts)).resolve()
    if not str(p).startswith(str(root_resolved) + os.sep):
        return _err("路径非法", "path")
    hroot = root_resolved / HISTORY_DIRNAME / Path(*parts)
    if not hroot.is_dir():
        return _err("没有可恢复的历史版本", "no_history")
    versions = sorted([d.name for d in hroot.iterdir()
                       if d.is_dir() and re.fullmatch(r"\d{8}-\d{6}(-\d+)?", d.name)])
    if not versions:
        return _err("没有可恢复的历史版本", "no_history")
    if version is None or str(version).strip() == "":
        chosen = versions[-1]
    else:
        v = str(version).strip()
        if "/" in v or "\\" in v or ".." in v or len(v) > 64:
            return _err("版本号非法", "invalid_version")
        if v not in versions:
            return _err("指定的历史版本不存在", "not_found")
        chosen = v
    hist_file = hroot / chosen / p.name
    if not hist_file.is_file():
        return _err("历史版本文件缺失", "not_found")
    try:
        data = hist_file.read_bytes()
    except OSError as e:
        return _err("读取历史版本失败：%s" % e, "internal")
    p.parent.mkdir(parents=True, exist_ok=True)
    _backup_before_write(root, rel, data)
    p.write_bytes(data)
    return _ok(
        rel=rel, dest=dest, version=chosen, size=len(data),
        message="已恢复到版本 %s" % chosen,
    )


def probe_content_kind(path: Path, data: bytes) -> tuple:
    """无扩展名文件（LICENSE/NOTICE 等）按内容探测，是文本就按文本打开。"""
    ext = path.suffix.lower()
    if ext in TEXT_EXT:
        return "text", "extension"
    if not data:
        return "text", "content"
    sample = data[:2048]
    if b"\x00" in sample:
        return "binary", "content"
    try:
        t = sample.decode("utf-8")
    except UnicodeDecodeError:
        return "binary", "content"
    ok = sum(1 for ch in t if ch.isprintable() or ch in "\r\n\t")
    return ("text" if ok / max(1, len(t)) > 0.85 else "binary"), "content"


def read_text(rel_path: str, dest: str = "inbox", max_bytes: int = 200000,
              offset: int = 0, limit: int = 0) -> dict:
    """读取文本文件。offset/limit 任一给出时按行分页（offset 1-based），原样保真返回。"""
    _ensure()
    root = {"inbox": INBOX, "work": WORK, "preview": PREVIEW}.get(dest, INBOX)
    if _blocked_rel(root, rel_path):
        return _err("禁止访问其他会话的工作区（sessions/）", "path")
    p = (root / rel_path.lstrip("/")).resolve()
    if not str(p).startswith(str(root.resolve())):
        return _err("路径非法", "path")
    if not p.is_file():
        return _err("文件不存在", "missing")
    line_mode = bool(offset or limit)
    try:
        total = p.stat().st_size
        with p.open("rb") as fh:
            if line_mode:
                if total > 16 * 1024 * 1024:
                    return _err("文件过大，无法按行分页读取", "too_large")
                data = fh.read()
            else:
                data = fh.read(max_bytes)
    except OSError as e:
        return _err(str(e), "internal")
    ext = p.suffix.lower()
    kind, detected_by = probe_content_kind(p, data)
    if line_mode:
        if kind == "binary":
            return _ok(binary=True, size=total, rel=rel_path, preview=None,
                       contentType="application/octet-stream", detectedBy=detected_by, ext=ext,
                       truncated=False, maxBytes=max_bytes, totalSize=total,
                       offset=max(1, int(offset or 1)), limit=int(limit or 0), totalLines=0, eof=True)
        text_all = data.decode("utf-8", errors="replace")
        lines = text_all.splitlines(keepends=True)
        total_lines = len(lines)
        start_line = max(1, int(offset or 1))
        lim = max(0, int(limit or 0))
        idx = max(0, min(total_lines, start_line - 1))
        sel = lines[idx: idx + lim] if lim > 0 else lines[idx:]
        content = "".join(sel)
        byte_cut = False
        enc = content.encode("utf-8")
        if len(enc) > max_bytes:
            cut = enc[:max_bytes]
            while cut:
                try:
                    content = cut.decode("utf-8")
                    break
                except UnicodeDecodeError:
                    cut = cut[:-1]
            else:
                content = ""
            byte_cut = True
            if content and not content.endswith("\n"):
                nl = content.rfind("\n")
                content = content[:nl + 1] if nl >= 0 else ""
        got_lines = content.count("\n") + (1 if content and not content.endswith("\n") else 0)
        end_line = start_line + max(0, got_lines - 1)
        consumed = idx + got_lines
        eof = (not byte_cut) and (consumed >= total_lines)
        next_offset = 0 if eof else end_line + 1
        return _ok(binary=False, size=total, rel=rel_path, content=content, ext=ext,
                   contentType="text/plain", detectedBy=detected_by,
                   truncated=not eof, maxBytes=max_bytes, totalSize=total,
                   offset=start_line, limit=lim, startLine=start_line, endLine=end_line,
                   totalLines=total_lines, eof=eof, nextOffset=next_offset)

    truncated = total > len(data)
    if kind == "binary":
        return _ok(binary=True, size=total, rel=rel_path, preview=None,
                   contentType="application/octet-stream", detectedBy=detected_by, ext=ext,
                   truncated=truncated, maxBytes=max_bytes, totalSize=total)
    if truncated:
        # 截断点可能落在多字节 UTF-8 字符中间：回退到完整字符边界，避免末尾生成 U+FFFD
        text = None
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            for back in range(1, min(4, len(data)) + 1):
                try:
                    text = data[:len(data) - back].decode("utf-8")
                    break
                except UnicodeDecodeError:
                    continue
        if text is None:
            text = data.decode("utf-8", errors="replace")
    else:
        try:
            text = data.decode("utf-8")
        except Exception:
            text = data.decode("utf-8", errors="replace")
    return _ok(binary=False, size=total, rel=rel_path, content=text, ext=ext,
               contentType="text/plain", detectedBy=detected_by,
               truncated=truncated, maxBytes=max_bytes, totalSize=total)


def pack_work(name: str = "") -> dict:
    _ensure()
    name = _safe_name(name or ("work-" + time.strftime("%Y%m%d-%H%M%S") + ".zip"))
    if not name.endswith(".zip"):
        name += ".zip"
    out = WORK / name
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in WORK.rglob("*"):
            if not f.is_file() or f == out:
                continue
            rel = f.relative_to(WORK)
            # 与 export_zip 一致：以 . 开头的文件/目录（含 .history）不进 zip；旧 sessions/ 也不进
            if any(part.startswith(".") for part in rel.parts):
                continue
            if rel.parts and rel.parts[0] == "sessions" and _is_global_root(WORK):
                continue
            zf.write(f, rel)
    return _ok(path=str(out), rel=name, size=out.stat().st_size)


MAX_EXPORT_FILES = 500
MAX_EXPORT_BYTES = 200 * 1024 * 1024


def export_zip(dest: str = "work") -> dict:
    """v1.0.32：工作区打包为 zip（返回内存字节由调用方直接流式下载，不额外写盘）。"""
    _ensure()
    key = str(dest or "work")
    root = {"work": WORK, "inbox": INBOX}.get(key, WORK).resolve()
    buf = io.BytesIO()
    count = 0
    total = 0
    try:
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
            if root.is_dir():
                for f in sorted(root.rglob("*")):
                    if not f.is_file() or f.is_symlink():
                        continue
                    try:
                        rel = f.relative_to(root)
                    except ValueError:
                        continue
                    if any(part.startswith(".") for part in rel.parts):
                        continue
                    try:
                        size = f.stat().st_size
                    except OSError:
                        continue
                    if count >= MAX_EXPORT_FILES or total + size > MAX_EXPORT_BYTES:
                        break
                    zf.write(f, rel.as_posix())
                    count += 1
                    total += size
    except Exception as e:  # noqa: BLE001
        return _err("打包失败: %s" % e, "internal")
    data = buf.getvalue()
    name = {"work": "workspace.zip", "inbox": "inbox.zip"}.get(key, "files.zip")
    return _ok(filename=name, count=count, size=len(data), destination=key, _data=data)


def download_file(rel: str, dest: str = "work") -> dict:
    """v1.0.32：读取工作区单个文件用于下载/保存到本地（严格路径校验）。"""
    _ensure()
    key = str(dest or "work")
    root = {"work": WORK, "inbox": INBOX, "preview": PREVIEW}.get(key, WORK).resolve()
    rel_s = str(rel or "").strip().lstrip("/")
    if not rel_s:
        return _err("缺少 rel", "path")
    target = (root / rel_s).resolve()
    if not (str(target) == str(root) or str(target).startswith(str(root) + os.sep)):
        return _err("路径非法", "path")
    if not target.is_file():
        return _err("文件不存在", "not_found")
    try:
        if target.stat().st_size > MAX_IMPORT:
            return _err("文件过大（上限 80MB）", "too_large")
        data = target.read_bytes()
    except OSError as e:
        return _err(str(e), "internal")
    return _ok(filename=target.name, size=len(data), rel=rel_s, destination=key, _data=data)


def _send_download(handler, data: bytes, filename: str, content_type: str = "") -> bool:
    safe = os.path.basename(str(filename or "download.bin")).strip() or "download.bin"
    ctype = content_type or mimetypes.guess_type(safe)[0] or "application/octet-stream"
    ascii_name = safe if safe.isascii() and re.fullmatch(r"[A-Za-z0-9_.-]+", safe) else "download.bin"
    try:
        handler.send_response(200)
        handler.send_header("Content-Type", ctype)
        handler.send_header("Content-Length", str(len(data)))
        handler.send_header(
            "Content-Disposition",
            "attachment; filename=\"%s\"; filename*=UTF-8''%s" % (ascii_name, quote(safe)))
        handler.send_header("Cache-Control", "no-store")
        handler._cors()
        handler.end_headers()
        handler.wfile.write(data)
        return True
    except (BrokenPipeError, ConnectionResetError, OSError):
        return False


def _flatten_single_root(out_dir: Path) -> None:
    """ZIP 带单一顶层目录（如 site/index.html + site/assets/...）时展平到根，避免资源链接不上。"""
    try:
        entries = [p for p in out_dir.iterdir()
                   if not p.name.startswith(".") and p.name != "__MACOSX"]
    except OSError:
        return
    if len(entries) != 1 or not entries[0].is_dir():
        return
    top = entries[0]
    if (out_dir / "index.html").exists() or (out_dir / "index.htm").exists():
        return
    try:
        children = list(top.iterdir())
    except OSError:
        return
    # 只有顶层目录里确实含 HTML 页面（整站被打包进一层壳目录）才展平；
    # 只是资源目录（如 src/app.js）时展平反而会破坏 HTML 里的 src/... 相对引用
    has_html = any(
        (not p.is_dir()) and p.suffix.lower() in (".html", ".htm") for p in children
    ) or any(
        p.is_dir() and any(x.suffix.lower() in (".html", ".htm") for x in p.rglob("*") if x.is_file())
        for p in children
    )
    if not has_html:
        return
    for p in children:
        target = out_dir / p.name
        try:
            if target.exists():
                continue
            shutil.move(str(p), str(target))
        except OSError:
            pass
    try:
        top.rmdir()
    except OSError:
        pass


def combine_zip_html(zip_rel: str, html_rel: str = "", dest: str = "inbox") -> dict:
    """将 HTML 并入 ZIP 工程（或直接预览 ZIP 自带 index.html）并生成可预览目录。

    - ZIP 若带单一顶层目录，自动展平，保证 HTML 里的 assets/... 等相对资源能对上；
    - html_rel 留空时直接使用 ZIP 内的入口 HTML（index.html 优先，其次任意 HTML）。
    """
    _ensure()
    root = INBOX if dest == "inbox" else WORK
    zpath = (root / zip_rel).resolve()
    if not str(zpath).startswith(str(root.resolve())):
        return _err("zip 路径非法")
    hpath = None
    if str(html_rel or "").strip():
        for r in (INBOX, WORK):
            hp = (r / html_rel).resolve()
            if str(hp).startswith(str(r.resolve())) and hp.is_file():
                hpath = hp
                break
        if hpath is None:
            return _err("HTML 不存在")

    out_dir = _unique_preview_dir("combo")
    if zpath.is_file() and zipfile.is_zipfile(zpath):
        try:
            with zipfile.ZipFile(zpath, "r") as zf:
                _extract_zip_safe(zf, out_dir)
        except (OSError, zipfile.BadZipFile) as e:
            return _err("ZIP 无法解压：%s" % e)
        _flatten_single_root(out_dir)
    elif zpath.is_dir():
        shutil.copytree(zpath, out_dir, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".DS_Store", "__MACOSX"))
        _flatten_single_root(out_dir)
    else:
        alt = zpath.parent / "extracted" if zpath.suffix == ".zip" else zpath
        if alt.is_dir():
            shutil.copytree(alt, out_dir, dirs_exist_ok=True, ignore=shutil.ignore_patterns(".DS_Store", "__MACOSX"))
            _flatten_single_root(out_dir)
        else:
            return _err("无法定位 ZIP 内容")

    if hpath is not None:
        html_name = hpath.name
        target_html = out_dir / html_name
        if not target_html.exists() or target_html.resolve() != hpath.resolve():
            try:
                shutil.copy2(hpath, target_html)
            except (OSError, shutil.SameFileError):
                pass
        # 用户传入的 HTML 就是入口：始终以它为准写 index.html（ZIP 内若也带 index.html，以用户 HTML 为准）
        index = out_dir / "index.html"
        try:
            if index.resolve() != hpath.resolve():
                shutil.copy2(hpath, index)
        except (OSError, shutil.SameFileError):
            pass
        entry_html_path = hpath
    else:
        entry_html_path = None

    entry = _pick_entry(out_dir)
    if not entry or not (out_dir / entry).is_file():
        return _err("ZIP 内没有可预览的 HTML 页面")
    if entry_html_path is None:
        entry_html_path = out_dir / entry
        # ZIP 自带入口就是嵌套 index.html 时也补一份根 index（便于 /api/preview/<dir>/ 默认访问）
        if entry not in ("index.html", "index.htm"):
            try:
                shutil.copy2(out_dir / entry, out_dir / "index.html")
            except (OSError, shutil.SameFileError):
                pass
            entry = "index.html"
    permissions = _collect_preview_permissions(out_dir, entry_html_path)
    missing: List[str] = []
    try:
        entry_file = out_dir / entry
        if entry_file.is_file():
            missing = _scan_missing_assets(_decode_html_bytes(entry_file.read_bytes()), entry_file.parent)
    except OSError:
        missing = []
    try:
        (out_dir / ".linren-permissions.json").write_text(
            json.dumps({"permissions": permissions, "entry": entry,
                        "source": "zip+html" if hpath is not None else "zip",
                        "zipRel": str(zip_rel or ""), "htmlRel": str(html_rel or ""),
                        "missingAssets": missing,
                        "sessionId": _BOUND_SID, "workspaceId": _BOUND_SID},
                       ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass

    msg = "ZIP+HTML 已合并，可预览测试" if hpath is not None else "ZIP 已解压为预览，可预览测试"
    if missing:
        msg += "（缺少 %d 个页面资源，页面可能空白或样式丢失）" % len(missing)
    return _ok(
        previewDir=str(out_dir),
        previewRel=str(out_dir),
        entry=entry,
        previewUrl="/api/workspace/preview-file?dir=%s&file=%s" % (out_dir.name, quote(entry)),
        permissions=permissions,
        missingAssets=missing,
        files=list_dir(out_dir, depth=2)[:40],
        message=msg,
    )


PREVIEW_MAX_HTML_BYTES = 100 * 1024 * 1024
PREVIEW_COPY_MAX_FILES = 1200
PREVIEW_COPY_MAX_BYTES = 300 * 1024 * 1024
PREVIEW_COPY_SKIP_EXT = {".zip", ".lrplug", ".apk", ".apks", ".aab", ".dex", ".jar", ".class", ".so"}

_CHARSET_RE = re.compile(r"""charset\s*=\s*["']?\s*([a-zA-Z0-9_\-]+)""", re.I)


def _norm_charset(name: str) -> str:
    """把页面声明的字符集归一成 Python codec 名；不认识的返回空串。"""
    n = str(name or "").strip().lower()
    if not n:
        return ""
    alias = {
        "gb2312": "gb18030", "gbk": "gb18030", "gb_2312": "gb18030", "x-gbk": "gb18030",
        "utf8": "utf-8", "unicode-1-1-utf-8": "utf-8", "latin1": "latin-1", "iso-8859-1": "latin-1",
    }
    n = alias.get(n, n)
    try:
        import codecs
        codecs.lookup(n)
        return n
    except (LookupError, ValueError):
        return ""


def _sniff_html_charset(data: bytes) -> str:
    """按 BOM → <meta charset> 嗅探 HTML 编码（只信页面自己的声明，不靠猜）。"""
    if data.startswith(b"\xef\xbb\xbf"):
        return "utf-8"
    if data.startswith(b"\xff\xfe"):
        return "utf-16-le"
    if data.startswith(b"\xfe\xff"):
        return "utf-16-be"
    head = data[:4096].decode("ascii", errors="ignore")
    m = _CHARSET_RE.search(head)
    if m:
        cs = _norm_charset(m.group(1))
        if cs:
            return cs
    return "utf-8"


def _decode_html_bytes(data: bytes) -> str:
    cs = _sniff_html_charset(data)
    try:
        return data.decode(cs)
    except (UnicodeDecodeError, LookupError):
        return data.decode(cs if cs else "utf-8", errors="replace")


def _copy_preview_tree(src_dir: Path, out_dir: Path, skip_paths: Optional[set] = None) -> dict:
    """把入口 HTML 所在目录的资源树原样带进预览目录（相对结构不变）。

    预览页面里的 ./css/app.css、./js/app.js、images/... 都在同目录/子目录里，
    之前只复制了入口那一份 HTML，引用了同目录资源的页面必然 404 → 白屏。
    跳过隐藏项、压缩包与安装包，并设文件数/总字节上限，避免把整个工作区搬进预览。
    """
    skip = {str(p) for p in (skip_paths or set())}
    root = src_dir.resolve()
    copied, skipped = 0, []
    total = 0
    try:
        items = sorted(root.rglob("*"))
    except OSError:
        return {"files": 0, "bytes": 0, "skipped": []}
    for p in items:
        try:
            rel_parts = p.relative_to(root).parts
        except ValueError:
            continue
        if any(part.startswith(".") for part in rel_parts):
            continue
        try:
            if p.is_dir() or p.is_symlink():
                continue
        except OSError:
            continue
        rel_s = "/".join(rel_parts)
        if str(p.resolve()) in skip:
            continue
        # 目标 index.html 是入口本身（已按原字节写入），不能再被同目录旧 index.html 覆盖
        if rel_s == "index.html":
            skipped.append(rel_s)
            continue
        if p.suffix.lower() in PREVIEW_COPY_SKIP_EXT:
            skipped.append(rel_s)
            continue
        try:
            size = p.stat().st_size
        except OSError:
            continue
        if size > PREVIEW_MAX_HTML_BYTES or copied >= PREVIEW_COPY_MAX_FILES or total + size > PREVIEW_COPY_MAX_BYTES:
            skipped.append(rel_s)
            continue
        target = out_dir / rel_s
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            # 大资源优先硬链接（同分区零额外占用），失败/跨分区再退回复制；
            # 预览目录只读使用，删除任一方不影响另一方引用计数。
            linked = False
            if size >= 1024 * 1024:
                try:
                    os.link(str(p), str(target))
                    linked = True
                except OSError:
                    linked = False
            if not linked:
                shutil.copy2(p, target)
            copied += 1
            total += size
        except (OSError, shutil.FileExistsError, shutil.SameFileError):
            try:
                if target.exists():
                    target.unlink()
                shutil.copy2(p, target)
                copied += 1
                total += size
                continue
            except OSError:
                pass
            skipped.append(rel_s)
    return {"files": copied, "bytes": total, "skipped": skipped[:40]}


def _scan_missing_assets(html_text: str, out_dir: Path) -> List[str]:
    """扫描页面里的相对资源引用，列出预览目录里不存在的文件（能让白屏直接说出原因）。

    只检查会立即加载的资源（script/img/link/iframe/source/video/audio/embed/object），
    不检查 <a href> 这类导航链接。
    """
    missing: List[str] = []
    refs: List[str] = []
    try:
        for m in re.finditer(r"<([a-zA-Z][a-zA-Z0-9]*)\b([^>]*)>", html_text or "", flags=re.S):
            tag = m.group(1).lower()
            attrs = m.group(2) or ""
            if tag == "link":
                for am in re.finditer(r"""href\s*=\s*["']([^"']+)["']""", attrs, flags=re.I):
                    refs.append(am.group(1))
            elif tag in ("script", "img", "source", "iframe", "embed", "video", "audio", "track", "input"):
                for am in re.finditer(r"""(?:src|poster)\s*=\s*["']([^"']+)["']""", attrs, flags=re.I):
                    refs.append(am.group(1))
            elif tag == "object":
                for am in re.finditer(r"""data\s*=\s*["']([^"']+)["']""", attrs, flags=re.I):
                    refs.append(am.group(1))
    except Exception:  # noqa: BLE001
        return missing
    root = out_dir.resolve()
    seen = set()
    for raw in refs:
        ref = str(raw or "").strip()
        if not ref or ref.startswith("#") or ref.startswith("data:") or ref.startswith("blob:"):
            continue
        low = ref.lower()
        if low.startswith(("javascript:", "mailto:", "tel:", "about:")):
            continue
        if low.startswith(("http://", "https://")) or low.startswith("//"):
            continue
        clean = ref.split("#", 1)[0].split("?", 1)[0]
        if not clean:
            continue
        try:
            from urllib.parse import unquote as _unq
            clean = _unq(clean)
        except Exception:  # noqa: BLE001
            pass
        absolute = clean.startswith("/")
        rel = clean.lstrip("/")
        try:
            target = (root / rel).resolve()
        except OSError:
            continue
        inside = str(target) == str(root) or str(target).startswith(str(root) + os.sep)
        if not inside or not target.is_file():
            key = ref if len(ref) <= 120 else ref[:117] + "..."
            label = ("根路径 " if absolute else "缺少 ") + key
            if label not in seen and len(missing) < 20:
                seen.add(label)
                missing.append(label)
    return missing


def _unique_preview_dir(prefix: str) -> Path:
    """预览目录唯一化：同一秒内多次预览/合并不能落到同一个目录（旧资源会残留、报告会串）。

    分区标识写进目录名：非 default 会话为 `<sid>~<prefix>-<时间>-<随机>`，
    这样无会话头的 WebView 静态请求也能精确解析到唯一分区，不再靠扫描所有会话目录兜底。
    """
    base = "%s-%s-%s" % (prefix, time.strftime("%Y%m%d-%H%M%S"), uuid.uuid4().hex[:6])
    if _BOUND_SID != "default":
        base = "%s~%s" % (_BOUND_SID, base)
    for n in range(0, 50):
        name = base if n == 0 else "%s-%d" % (base, n + 1)
        cand = PREVIEW / name
        try:
            cand.mkdir(parents=True, exist_ok=False)
            return cand
        except FileExistsError:
            continue
        except OSError:
            break
    d = PREVIEW / ("%s-%s" % (base, uuid.uuid4().hex[:4]))
    d.mkdir(parents=True, exist_ok=True)
    return d


def prepare_html_preview(content: str = "", rel: str = "", dest: str = "work") -> dict:
    """生成 HTML 预览目录。

    修复（v1.0.38）：
      1) 入口 HTML 按原始字节读写，不再走 read_text 的 200KB 上限截断
         （大页面被截在 <style>/<script> 中间时，后面整段被解析器吞掉 → 白屏）；
      2) 从工作区文件预览时，把入口所在目录的资源树（css/js/图片/子目录）一并复制进预览目录，
         相对资源不再 404；
      3) 记录缺失资源清单 missingAssets 与字符集，供原生预览页与 AI 定位白屏原因。
    """
    _ensure()
    out = _unique_preview_dir("html")
    copied_info = {"files": 0, "bytes": 0, "skipped": []}
    source_rel = ""
    if content:
        raw = str(content).encode("utf-8")
        (out / "index.html").write_bytes(raw)
    elif rel:
        root = {"inbox": INBOX, "work": WORK, "preview": PREVIEW}.get(dest, INBOX)
        src = _resolve_entry(root, rel)
        if src is None or not src.is_file():
            return _err("无法读取 HTML：文件不存在", "missing")
        try:
            raw = src.read_bytes()
        except OSError as e:
            return _err("无法读取 HTML：%s" % e)
        if len(raw) > PREVIEW_MAX_HTML_BYTES:
            return _err("HTML 过大（>%dMB），无法直接预览" % (PREVIEW_MAX_HTML_BYTES // 1024 // 1024), "too_large")
        (out / "index.html").write_bytes(raw)
        source_rel = rel
        # 入口所在目录就是页面根：整棵树带资源（跳过入口自身，已在上面按原字节写入）。
        # dest=preview 且文件就在预览根时不能再整树复制（会把所有历史预览目录搬进新目录）。
        try:
            src_parent = src.parent.resolve()
        except OSError:
            src_parent = src.parent
        if src_parent != PREVIEW.resolve():
            copied_info = _copy_preview_tree(src_parent, out, {str(src.resolve())})
    else:
        return _err("需要 content 或 rel")
    html_bytes = (out / "index.html").read_bytes()
    html_text = _decode_html_bytes(html_bytes)
    missing = _scan_missing_assets(html_text, out)
    charset = _sniff_html_charset(html_bytes)
    permissions = _detect_permissions_from_text(html_text)
    try:
        (out / ".linren-permissions.json").write_text(
            json.dumps({"permissions": permissions, "entry": "index.html", "source": "html",
                        "charset": charset, "missingAssets": missing,
                        "assetsCopied": copied_info.get("files", 0),
                        "sourceRel": source_rel,
                        "sessionId": _BOUND_SID, "workspaceId": _BOUND_SID},
                       ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
    msg = "预览已准备"
    if missing:
        msg += "（缺少 %d 个页面资源，页面可能空白或样式丢失）" % len(missing)
    return _ok(
        previewDir=str(out),
        entry="index.html",
        previewUrl="/api/workspace/preview-file?dir=%s&file=index.html" % out.name,
        permissions=permissions,
        size=len(html_bytes),
        truncated=False,
        charset=charset,
        assetsCopied=copied_info.get("files", 0),
        missingAssets=missing,
        message=msg,
    )


def _preview_dir(dir_name: str, *, allow_any_partition: bool = False) -> Optional[Path]:
    """按分区标识定位预览目录，禁止跨会话扫描。

    目录名带 `<sid>~` 前缀时只解析该 sid 自己的 preview 根；
    不带前缀时只解析当前绑定会话（default 为全局 preview 根）。
    `allow_any_partition=True` 仅供 WebView 无会话头的静态资源请求使用：
    仍按目录名里的 sid 精确解析单一分区（不遍历其他会话），非 default 分区需要前缀匹配。
    """
    name = str(dir_name or "").strip()
    if not name or "/" in name or "\\" in name or name in (".", "..") or ".." in name:
        return None
    sid_part, rest = "", name
    if "~" in name:
        sid_part, rest = name.split("~", 1)
        if (not sid_part or not rest or sid_part == "default"
                or sid_part != _safe_sid(sid_part) or "/" in rest or "\\" in rest):
            return None
    cands: List[Path] = []
    if sid_part:
        if not allow_any_partition and sid_part != _BOUND_SID:
            return None
        # 分区目录里的实际目录名保留完整前缀（sessA~html-...），不是去掉前缀后的 rest
        cands.append(session_root(sid_part) / "preview" / name)
        cands.append(PREVIEW_BASE / "sessions" / sid_part / "preview" / name)
    elif allow_any_partition:
        cands.append(PREVIEW_BASE / rest)
    elif _BOUND_SID != "default":
        cands.append(PREVIEW / rest)
    else:
        cands.append(PREVIEW_BASE / rest)
    allowed_roots = [str(PREVIEW_BASE.resolve())]
    try:
        allowed_roots.append(str(sessions_base().resolve()))
    except OSError:
        pass
    for c in cands:
        try:
            rc = c.resolve()
        except OSError:
            continue
        rcs = str(rc)
        if not any(rcs == a or rcs.startswith(a + os.sep) for a in allowed_roots):
            continue
        if rc.is_dir():
            return rc
    return None


def _preview_file_path(dir_name: str, rel: str, *, allow_any_partition: bool = False) -> Optional[Path]:
    d = _preview_dir(dir_name, allow_any_partition=allow_any_partition)
    if d is None:
        return None
    rel_s = str(rel or "").strip().replace("\\", "/")
    if not rel_s or rel_s.startswith("/") or ".." in rel_s.split("/"):
        return None
    try:
        f = (d / rel_s).resolve()
    except OSError:
        return None
    if not (str(f) == str(d) or str(f).startswith(str(d) + os.sep)):
        return None
    return f if f.is_file() else None


def serve_preview_meta(dir_name: str, file_name: str = "index.html") -> dict:
    _ensure()
    f = _preview_file_path(dir_name, file_name or "index.html")
    if f is None:
        return _err("非法目录或文件不存在")
    return _ok(path=str(f), contentType=_ctype(f.suffix), size=f.stat().st_size)


_TAILWIND_CDN_RE = re.compile(r"""https?://cdn\.tailwindcss\.com(?::\d+)?(?:/[^"'\s>]*)?""", re.I)
_GOOGLE_FONT_IMPORT_RE = re.compile(
    r"""@import\s+(?:url\()?\s*["']?https?://fonts\.googleapis\.com/[^;]*;?""", re.I)
_TAILWIND_VENDOR_URL = "/api/linren-vendor/tailwindcss.js"


def tailwind_vendor_path() -> Optional[Path]:
    """内置 Tailwind Play 脚本位置（随 agent/core/vendor 同步进 guest）。"""
    here = Path(__file__).resolve().parent
    cands = [
        here / "core" / "vendor" / "tailwindcss.js",
        here.parent / "share" / "linren" / "agent" / "core" / "vendor" / "tailwindcss.js",
        Path("/usr/local/share/linren/agent/core/vendor/tailwindcss.js"),
    ]
    for c in cands:
        try:
            if c.is_file():
                return c
        except OSError:
            continue
    return None


def _rewrite_preview_html(text: str) -> str:
    """预览服务端改写：外链不阻塞首屏渲染，Tailwind CDN 换成本地内置脚本。

    - cdn.tailwindcss.com → /api/linren-vendor/tailwindcss.js（离线可用，同步执行保证生成样式）；
    - 其它外链 <script> 补 async；外链 <link rel=stylesheet> 改 media=print 异步加载；
    - 去掉会阻塞首屏的 Google Fonts @import（国内网络常挂起）。
    """
    if not text:
        return text
    out = text
    low = out.lower()
    if "cdn.tailwindcss.com" in low:
        out = _TAILWIND_CDN_RE.sub(_TAILWIND_VENDOR_URL, out)
    if "fonts.googleapis.com" in low:
        out = _GOOGLE_FONT_IMPORT_RE.sub("", out)

    def _script_tag(m: "re.Match[str]") -> str:
        tag = m.group(0)
        src = re.search(r"""src\s*=\s*["']([^"']+)["']""", tag, re.I)
        if not src:
            return tag
        url = src.group(1).strip()
        is_ext = bool(re.match(r"https?://|//", url, re.I))
        if _TAILWIND_VENDOR_URL in url:
            return re.sub(r"\s+(?:async|defer)(?=[\s>])", "", tag, flags=re.I)
        if not is_ext:
            return tag
        if re.search(r"\s(?:async|defer)\b", tag, re.I):
            return tag
        return tag[:-1].rstrip() + " async>"

    out = re.sub(r"<script\b[^>]*>", _script_tag, out, flags=re.I)

    def _link_tag(m: "re.Match[str]") -> str:
        tag = m.group(0)
        if not re.search(r"""rel\s*=\s*["']?[^"'>]*stylesheet""", tag, re.I):
            return tag
        href = re.search(r"""href\s*=\s*["']([^"']+)["']""", tag, re.I)
        if not href:
            return tag
        url = href.group(1).strip()
        if not re.match(r"https?://|//", url, re.I):
            return tag
        if re.search(r"""\smedia\s*=""", tag, re.I) or "onload=" in tag.lower():
            return tag
        return tag[:-1].rstrip() + """ media="print" onload="this.media='all'">"""

    out = re.sub(r"<link\b[^>]*>", _link_tag, out, flags=re.I)
    return out


def serve_preview_file(handler, dir_name: str, file_name: str = "index.html",
                       *, inject_base: bool = False, allow_any_partition: bool = False) -> bool:
    """按 inline 方式输出预览文件（/api/preview/<dir>/<path> 与 preview-file 共用）。

    inject_base=True 时给 HTML 注入 <base href="/api/preview/<dir>/">，
    这样即使通过 /api/workspace/preview-file?... 打开，页面里的相对资源也能正确加载。
    """
    if not allow_any_partition:
        _ensure()
    f = _preview_file_path(dir_name, file_name or "index.html",
                           allow_any_partition=allow_any_partition)
    if f is None:
        handler._json(_err("预览文件不存在", "not_found"), 404)
        return True
    try:
        data = f.read_bytes()
    except OSError as e:
        handler._json(_err(str(e), "internal"), 500)
        return True
    ext = f.suffix.lower()
    is_html = ext in (".html", ".htm")
    charset = _sniff_html_charset(data) if is_html else ""
    if is_html:
        ctype = "text/html; charset=%s" % charset
    else:
        ctype = _ctype(ext) or (mimetypes.guess_type(f.name)[0] or "application/octet-stream")
    if is_html:
        # 按页面自身编码解码/编码；改写外链资源避免阻塞渲染，必要时注入 <base>
        try:
            text = data.decode(charset)
        except (UnicodeDecodeError, LookupError):
            text = None
        if text is not None:
            text = _rewrite_preview_html(text)
            if inject_base and not re.search(r"<base\b", text[:8192], re.I):
                tag = '<base href="/api/preview/%s/">' % quote(_safe_name(dir_name))
                if re.search(r"<head[^>]*>", text, re.I):
                    text = re.sub(r"(<head[^>]*>)", lambda m: m.group(1) + tag, text, count=1, flags=re.I)
                else:
                    text = tag + text
            try:
                data = text.encode(charset)
            except (UnicodeEncodeError, LookupError):
                try:
                    data = text.encode("utf-8")
                    ctype = "text/html; charset=utf-8"
                except Exception:
                    pass
    try:
        handler.send_response(200)
        handler.send_header("Content-Type", ctype)
        handler.send_header("Content-Length", str(len(data)))
        handler.send_header("Cache-Control", "no-store")
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler._cors()
        handler.end_headers()
        if getattr(handler, "command", "GET") != "HEAD":
            handler.wfile.write(data)
        return True
    except (BrokenPipeError, ConnectionResetError, OSError):
        return True


TEST_LOG_NAME = ".linren-test.jsonl"
TEST_SUMMARY_NAME = ".linren-test.json"
TEST_LATEST_NAME = "preview-test-latest.json"
MAX_TEST_EVENTS = 400
_MAX_TEST_TEXT = 400


def _clean_test_text(v: Any, limit: int = _MAX_TEST_TEXT) -> str:
    s = str(v if v is not None else "").replace("\r", " ").replace("\n", " ").strip()
    return s[:limit]


def _norm_test_event(ev: Any, file_name: str = "") -> Optional[dict]:
    """把预览页上报的一条事件规范化（只保留必要字段，限制长度防止撑大报告）。"""
    if not isinstance(ev, dict):
        return None
    typ = _clean_test_text(ev.get("type") or "event", 24).lower()
    if typ not in ("permission", "check", "media", "console", "error", "lifecycle", "device", "layout"):
        typ = "event"
    status = _clean_test_text(ev.get("status") or "", 20).lower()
    if status not in ("granted", "denied", "prompt", "unsupported", "error", "warn", "ok", ""):
        status = ""
    try:
        ts = float(ev.get("ts") or 0)
    except (TypeError, ValueError):
        ts = 0.0
    data = ev.get("data")
    clean_data: Dict[str, Any] = {}
    if isinstance(data, dict):
        for k, v in list(data.items())[:24]:
            key = _clean_test_text(k, 48)
            if isinstance(v, (str, int, float, bool)) or v is None:
                clean_data[key] = _clean_test_text(v, 200) if isinstance(v, str) else v
    return {
        "ts": round(ts or time.time(), 3),
        "type": typ,
        "name": _clean_test_text(ev.get("name") or "", 40).lower(),
        "status": status,
        "message": _clean_test_text(ev.get("message") or ev.get("msg") or "", _MAX_TEST_TEXT),
        "source": _clean_test_text(ev.get("source") or "", 20),
        "file": _clean_test_text(ev.get("file") or file_name or "", 120),
        "data": clean_data,
    }


def _summarize_test_events(events: List[dict], dir_name: str, entry: str,
                           file_name: str, session: str) -> dict:
    perms: Dict[str, dict] = {}
    errors: List[str] = []
    consoles: List[str] = []
    layout_issues: List[dict] = []
    device: Dict[str, Any] = {}
    counts = {"events": 0, "permissions": 0, "errors": 0, "checks": 0,
              "consoleErrors": 0, "layoutIssues": 0}
    for ev in events:
        counts["events"] += 1
        t = ev.get("type")
        if t == "device" and isinstance(ev.get("data"), dict):
            device = dict(ev["data"])
        if t == "layout" and str(ev.get("status") or "") in ("error", "warn"):
            counts["layoutIssues"] += 1
            item = {"name": str(ev.get("name") or "layout"),
                    "status": str(ev.get("status")), "message": str(ev.get("message") or "")[:300]}
            if item not in layout_issues:
                layout_issues.append(item)
        if t == "error":
            counts["errors"] += 1
            m = ev.get("message") or "页面运行错误"
            if m not in errors:
                errors.append(m)
        elif t == "console":
            counts["consoleErrors"] += 1
            m = ev.get("message") or ""
            if m and m not in consoles:
                consoles.append(m)
        if t in ("permission", "media") and ev.get("status") == "error":
            counts["errors"] += 1
            m = "%s: %s" % (ev.get("name") or t, ev.get("message") or "运行时错误")
            if m not in errors:
                errors.append(m)
        if t in ("permission", "media") and ev.get("name"):
            counts["permissions"] += 1
            perms[ev["name"]] = {
                "name": ev["name"], "status": ev.get("status") or "unknown",
                "source": ev.get("source") or "", "ts": ev.get("ts"),
            }
        elif t == "check" and ev.get("name"):
            counts["checks"] += 1
            if ev["name"] not in perms:
                perms[ev["name"]] = {
                    "name": ev["name"], "status": ev.get("status") or "prompt",
                    "source": ev.get("source") or "", "ts": ev.get("ts"),
                }
    denied = sorted([n for n, p in perms.items() if p.get("status") == "denied"])
    layout_errors = [x for x in layout_issues if x.get("status") == "error"]
    if errors:
        verdict = "error"
    elif denied:
        verdict = "denied"
    elif layout_errors:
        verdict = "layout_issue"
    elif counts["events"]:
        verdict = "ok"
    else:
        verdict = "idle"
    return {
        "dir": dir_name, "entry": entry, "file": file_name, "session": session or "",
        "updatedAt": round(time.time(), 3), "verdict": verdict,
        "permissions": perms, "denied": denied,
        "errors": errors[-10:], "consoleErrors": consoles[-10:],
        "layoutIssues": layout_issues[-10:], "device": device,
        "counts": counts,
    }


def _preview_sig(summary: dict) -> str:
    """当前预览问题的指纹：同一组错误/拒绝/布局问题视为同一问题，忽略后不再反复提示。"""
    core = {
        "verdict": str(summary.get("verdict") or ""),
        "denied": list(summary.get("denied") or [])[:20],
        "errors": list(summary.get("errors") or [])[:20],
        "layoutIssues": [
            (x.get("message") if isinstance(x, dict) else str(x))
            for x in (summary.get("layoutIssues") or [])[:20]
        ],
    }
    raw = json.dumps(core, sort_keys=True, ensure_ascii=False)
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()[:16]


def record_preview_test(dir_name: str, events: Any = None, file_name: str = "",
                        session: str = "") -> dict:
    """记录预览页（HTML / ZIP+HTML）回传的运行测试事件，并刷新摘要供 AI 读取。"""
    d = _preview_dir(dir_name)
    if d is None:
        return _err("预览目录不存在", "not_found")
    if not isinstance(events, list):
        events = []
    norm: List[dict] = []
    for ev in events[:80]:
        ne = _norm_test_event(ev, file_name)
        if ne is not None:
            norm.append(ne)
    if not norm:
        return _err("缺少测试事件", "invalid_argument")
    log_path = d / TEST_LOG_NAME
    existing: List[dict] = []
    if log_path.is_file():
        try:
            for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    existing.append(obj)
        except OSError:
            pass
    all_events = (existing + norm)[-MAX_TEST_EVENTS:]
    try:
        log_path.write_text(
            "".join(json.dumps(e, ensure_ascii=False) + "\n" for e in all_events),
            encoding="utf-8")
    except OSError as e:
        return _err(str(e), "internal")
    entry = _pick_entry(d)
    summary = _summarize_test_events(all_events, d.name, entry, file_name, session)
    summary["events"] = all_events[-30:]
    summary["sig"] = _preview_sig(summary)
    # 同一组问题（签名一致）用户已点「不管了」→ 继续忽略，不因重新打开预览又弹；
    # 出现新问题（签名变化）才重置 dismissed，允许重新提示。
    prev_summary: dict = {}
    sum_path = d / TEST_SUMMARY_NAME
    if sum_path.is_file():
        try:
            loaded_prev = json.loads(sum_path.read_text(encoding="utf-8"))
            if isinstance(loaded_prev, dict):
                prev_summary = loaded_prev
        except (OSError, ValueError):
            prev_summary = {}
    same_dismissed = bool(prev_summary.get("dismissed")) and (
        str(prev_summary.get("dismissedSig") or prev_summary.get("sig") or "") == summary["sig"])
    summary["dismissed"] = same_dismissed
    if same_dismissed:
        summary["dismissedSig"] = summary["sig"]
        summary["dismissedAt"] = float(prev_summary.get("dismissedAt") or time.time())
    else:
        summary.pop("dismissedAt", None)
        summary.pop("dismissedSig", None)
    try:
        (d / TEST_SUMMARY_NAME).write_text(json.dumps(summary, ensure_ascii=False, indent=2),
                                           encoding="utf-8")
    except OSError:
        pass
    latest = dict(summary)
    latest.pop("events", None)
    try:
        if session and session != "default":
            latest_path = session_root(session) / "preview" / TEST_LATEST_NAME
        else:
            latest_path = PREVIEW_BASE / TEST_LATEST_NAME
        latest_path.parent.mkdir(parents=True, exist_ok=True)
        latest_path.write_text(json.dumps(latest, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
    return _ok(**summary)


def dismiss_preview_report(dir_name: str = "", session: str = "") -> dict:
    """用户对预览问题点了「不管了」：把该报告记为已忽略，AI 不再每轮追问是否修复。

    新报告（record_preview_test）会重置 dismissed=False；忽略只影响当前这一份报告。
    """
    if not str(dir_name or "").strip():
        rep = preview_test_report("", session)
        dir_name = str(rep.get("dir") or "") if rep.get("ok") else ""
    d = _preview_dir(dir_name)
    if d is None:
        return _err("预览目录不存在", "not_found")
    summary_path = d / TEST_SUMMARY_NAME
    summary: dict = {}
    if summary_path.is_file():
        try:
            loaded = json.loads(summary_path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                summary = loaded
        except (OSError, ValueError):
            summary = {}
    now = time.time()
    summary["dismissed"] = True
    summary["dismissedAt"] = now
    summary["updatedAt"] = float(summary.get("updatedAt") or now)
    summary["sig"] = str(summary.get("sig") or _preview_sig(summary))
    summary["dismissedSig"] = summary["sig"]
    try:
        summary_path.write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError as e:
        return _err(str(e), "internal")
    try:
        if session and session != "default":
            latest_path = session_root(session) / "preview" / TEST_LATEST_NAME
        else:
            latest_path = PREVIEW_BASE / TEST_LATEST_NAME
        if latest_path.is_file():
            try:
                cur = json.loads(latest_path.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                cur = None
            if isinstance(cur, dict) and str(cur.get("dir") or d.name) == str(summary.get("dir") or d.name):
                cur["dismissed"] = True
                cur["dismissedAt"] = now
                latest_path.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
    except OSError:
        pass
    return _ok(dir=d.name, dismissed=True, dismissedAt=now)


def _newest_test_file(base: Path) -> Optional[Path]:
    best: Optional[Path] = None
    best_t = 0.0
    try:
        if base.is_dir():
            for p in base.glob("*/.linren-test.json"):
                try:
                    t = p.stat().st_mtime
                except OSError:
                    continue
                if t > best_t:
                    best, best_t = p, t
    except OSError:
        pass
    return best


def preview_test_report(dir_name: str = "", session: str = "") -> dict:
    """读取某预览目录（或最近一次）的运行测试报告：权限状态 / 页面错误 / 判定结论。"""
    _ensure()
    d = None
    if str(dir_name or "").strip():
        d = _preview_dir(dir_name)
        if d is None:
            return _err("预览目录不存在", "not_found")
    else:
        bases: List[Path] = []
        # 严格按会话隔离：非 default 会话只查自己的预览目录，绝不回退到全局/其他会话
        if session and session != "default":
            bases.append(session_root(session) / "preview")
        else:
            bases.append(PREVIEW_BASE)
        for base in bases:
            f = _newest_test_file(base)
            if f is not None:
                d = f.parent
                break
        if d is None:
            # 兜底：对应会话（或 default）的 latest 指针
            latest = (session_root(session) / "preview" / TEST_LATEST_NAME
                      if session and session != "default"
                      else PREVIEW_BASE / TEST_LATEST_NAME)
            if latest.is_file():
                try:
                    obj = json.loads(latest.read_text(encoding="utf-8"))
                    if isinstance(obj, dict) and obj.get("dir"):
                        d = _preview_dir(str(obj.get("dir")))
                except (OSError, ValueError):
                    d = None
        if d is None:
            return _ok(exists=False, verdict="idle", dir="", permissions={}, denied=[],
                       errors=[], consoleErrors=[], counts={}, events=[], dismissed=False)
    summary_path = d / TEST_SUMMARY_NAME
    if not summary_path.is_file():
        return _ok(exists=False, verdict="idle", dir=d.name, permissions={}, denied=[],
                   errors=[], consoleErrors=[], counts={}, events=[])
    try:
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        if not isinstance(summary, dict):
            summary = {}
    except (OSError, ValueError):
        summary = {}
    events: List[dict] = []
    log_path = d / TEST_LOG_NAME
    if log_path.is_file():
        try:
            for line in log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-30:]:
                line = line.strip()
                if not line:
                    continue
                try:
                    obj = json.loads(line)
                except ValueError:
                    continue
                if isinstance(obj, dict):
                    events.append(obj)
        except OSError:
            pass
    meta: dict = {}
    meta_path = d / ".linren-permissions.json"
    if meta_path.is_file():
        try:
            mo = json.loads(meta_path.read_text(encoding="utf-8"))
            if isinstance(mo, dict):
                meta = mo
        except (OSError, ValueError):
            meta = {}
    out = {
        "exists": True,
        "dir": str(summary.get("dir") or d.name),
        "entry": str(summary.get("entry") or _pick_entry(d)),
        "file": str(summary.get("file") or ""),
        "session": str(summary.get("session") or ""),
        "updatedAt": float(summary.get("updatedAt") or 0),
        "verdict": str(summary.get("verdict") or "idle"),
        "sig": str(summary.get("sig") or _preview_sig(summary)),
        "dismissed": bool(summary.get("dismissed")),
        "dismissedAt": float(summary.get("dismissedAt") or 0),
        "permissions": summary.get("permissions") if isinstance(summary.get("permissions"), dict) else {},
        "denied": summary.get("denied") if isinstance(summary.get("denied"), list) else [],
        "errors": summary.get("errors") if isinstance(summary.get("errors"), list) else [],
        "consoleErrors": summary.get("consoleErrors") if isinstance(summary.get("consoleErrors"), list) else [],
        "layoutIssues": summary.get("layoutIssues") if isinstance(summary.get("layoutIssues"), list) else [],
        "missingAssets": meta.get("missingAssets") if isinstance(meta.get("missingAssets"), list) else [],
        "charset": str(meta.get("charset") or ""),
        "device": summary.get("device") if isinstance(summary.get("device"), dict) else {},
        "counts": summary.get("counts") if isinstance(summary.get("counts"), dict) else {},
        "events": events,
    }
    return _ok(**out)


def latest_preview_summary(session_id: str = "") -> Optional[dict]:
    """给 AI 对话注入用的精简摘要（无报告/已忽略/源文件已删 返回 None）。"""
    res = preview_test_report("", session_id or "")
    if not res.get("ok") or not res.get("exists"):
        return None
    # 用户点了「不管了」：不再把这轮预览问题挂进每轮上下文，避免反复追问修不修
    if res.get("dismissed"):
        return None
    # 只把最近 3 小时内的测试结果带进对话上下文，避免旧报告长期影响新任务
    if time.time() - float(res.get("updatedAt") or 0) > 3 * 3600:
        return None
    # 源 HTML 已从工作区删除：这份报告不再有效，避免 AI 还引用已删文件的画面
    d = _preview_dir(str(res.get("dir") or ""))
    if d is not None:
        try:
            mo = json.loads((d / ".linren-permissions.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            mo = {}
        src_rel = str(mo.get("sourceRel") or "") if isinstance(mo, dict) else ""
        if src_rel:
            # 源文件在 work/inbox 都找不到 → 视为已删除，不再把旧预览问题喂给 AI
            found_src = False
            for root_dir in (WORK, INBOX):
                p = _resolve_entry(root_dir, src_rel)
                if p is not None and p.is_file():
                    found_src = True
                    break
            if not found_src:
                return None
    out = {k: res.get(k) for k in (
        "dir", "entry", "updatedAt", "verdict", "permissions", "denied",
        "errors", "consoleErrors", "layoutIssues", "device", "counts")}
    out["recent"] = (res.get("events") or [])[-8:]
    return out


def _ctype(ext: str) -> str:
    return {
        ".html": "text/html; charset=utf-8",
        ".htm": "text/html; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".js": "application/javascript; charset=utf-8",
        ".mjs": "application/javascript; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".map": "application/json",
        ".txt": "text/plain; charset=utf-8",
        ".xml": "application/xml",
        ".png": "image/png",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
        ".gif": "image/gif",
        ".webp": "image/webp",
        ".svg": "image/svg+xml",
        ".ico": "image/x-icon",
        ".wasm": "application/wasm",
        ".woff": "font/woff",
        ".woff2": "font/woff2",
        ".ttf": "font/ttf",
        ".mp3": "audio/mpeg",
        ".mp4": "video/mp4",
    }.get(ext.lower(), "application/octet-stream")


def _zip_entry_name(info: zipfile.ZipInfo) -> str:
    """还原 ZIP 条目名：Windows 打的包不带 UTF-8 标记时，文件名实际是 GBK（zipfile 按 cp437 解出乱码）。

    中文文件名（如 images/背景.png）乱码会让 HTML 里的引用对不上 → 资源 404。
    """
    name = info.filename or ""
    if not (info.flag_bits & 0x800):
        try:
            name = name.encode("cp437").decode("gbk")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return name.replace("\\", "/").lstrip("/")


def _extract_zip_safe(zf: zipfile.ZipFile, out_dir: Path) -> None:
    """解压 ZIP 到预览目录，拒绝绝对路径与 ../ 穿越条目。"""
    root = out_dir.resolve()
    for info in zf.infolist():
        name = _zip_entry_name(info)
        if not name or name.endswith("/") or ".." in name.split("/"):
            continue
        target = (out_dir / name).resolve()
        if not str(target).startswith(str(root) + os.sep):
            continue
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            with zf.open(info) as src, open(target, "wb") as dst:
                shutil.copyfileobj(src, dst)
        except (OSError, zipfile.BadZipFile):
            continue


def _pick_entry(base: Path) -> str:
    """选预览入口：根 index.html 优先，其次嵌套 index.html，最后第一个 HTML。"""
    for rel in ("index.html", "index.htm"):
        if (base / rel).is_file():
            return rel
    best = ""
    try:
        for p in sorted(base.rglob("*.html"), key=lambda x: (len(x.relative_to(base).parts), str(x))):
            try:
                rel = p.relative_to(base).as_posix()
            except ValueError:
                continue
            if any(part.startswith(".") for part in rel.split("/")):
                continue
            if p.name.lower() in ("index.html", "index.htm"):
                return rel
            if not best:
                best = rel
    except OSError:
        pass
    return best or "index.html"


def _detect_permissions_from_text(text: str) -> List[str]:
    """从 HTML/JS 文本粗略识别浏览器会申请的能力（用于预览页权限提示与桥接）。"""
    t = str(text or "")
    found: List[str] = []

    def add(name: str) -> None:
        if name not in found:
            found.append(name)

    if "getUserMedia" in t or "mediaDevices" in t:
        if re.search(r"video\s*[:=]", t) or "camera" in t.lower():
            add("camera")
        if re.search(r"audio\s*[:=]", t) or "microphone" in t.lower():
            add("microphone")
    if "geolocation" in t:
        add("location")
    if "Notification" in t:
        add("notifications")
    if "navigator.clipboard" in t:
        add("clipboard")
    return found[:12]


def _collect_preview_permissions(out_dir: Path, html_path: Optional[Path]) -> List[str]:
    """合并「ZIP 内清单声明」与「页面代码自动识别」得到的权限列表。"""
    found: List[str] = []
    for fname in ("linren.json", "permissions.json", "manifest.json"):
        fp = out_dir / fname
        if not fp.is_file():
            continue
        try:
            obj = json.loads(fp.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        raw = obj.get("permissions") if isinstance(obj, dict) else None
        if isinstance(raw, list):
            for item in raw[:12]:
                name = str(item or "").strip().lower()
                if name in ("camera", "microphone", "location", "notifications", "clipboard") and name not in found:
                    found.append(name)
    texts: List[str] = []
    if html_path is not None and html_path.is_file():
        try:
            texts.append(html_path.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            pass
    try:
        scanned = 0
        for p in sorted(out_dir.rglob("*")):
            if not p.is_file() or p.suffix.lower() not in (".html", ".htm", ".js", ".mjs"):
                continue
            if p == html_path or scanned >= 30:
                continue
            try:
                if p.stat().st_size > 512 * 1024:
                    continue
                texts.append(p.read_text(encoding="utf-8", errors="replace"))
                scanned += 1
            except OSError:
                continue
    except OSError:
        pass
    for t in texts:
        for name in _detect_permissions_from_text(t):
            if name not in found:
                found.append(name)
    return found[:12]


def load_services() -> dict:
    _ensure()
    if CFG.is_file():
        try:
            return json.loads(CFG.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {
        "search": {"enabled": True, "provider": "duckduckgo", "endpoint": "", "apiKey": ""},
        "github": {"enabled": True, "token": "", "prefer": True, "defaultOrg": ""},
    }


def save_services(body: dict) -> dict:
    cur = load_services()
    for k in ("search", "github", "mcp"):
        if k in body and isinstance(body[k], dict):
            cur[k] = {**cur.get(k, {}), **body[k]}
    CFG.parent.mkdir(parents=True, exist_ok=True)
    CFG.write_text(json.dumps(cur, ensure_ascii=False, indent=2), encoding="utf-8")
    return _ok(services=cur)


# ---------------------------------------------------------------------------
# 联网检索 / GitHub 拉取（1.1.0）：通道并行 + 总截止时间 + 失败短缓存
#   - 自定义 endpoint 仍最优先（配置了就先用它，Bearer apiKey 保留）
#   - 备用通道并行竞速，总预算 9s，不再串行叠加超时
#   - 失败按「提供方 + 查询/URL」缓存 60s，短时间重试直接跳过，避免反复卡超时
# ---------------------------------------------------------------------------
import concurrent.futures as _cf

SEARCH_TOTAL_DEADLINE = 9.0
GITHUB_TOTAL_DEADLINE = 9.0
FAIL_CACHE_TTL = 60.0
_SEARCH_FAIL_CACHE: Dict[tuple, tuple] = {}
_SEARCH_FAIL_LOCK = threading.Lock()


def _failure_cached(provider: str, key: str) -> Optional[str]:
    now = time.monotonic()
    with _SEARCH_FAIL_LOCK:
        item = _SEARCH_FAIL_CACHE.get((provider, key))
        if not item:
            return None
        ts, msg = item
        if now - ts < FAIL_CACHE_TTL:
            return msg
        _SEARCH_FAIL_CACHE.pop((provider, key), None)
        return None


def _remember_failure(provider: str, key: str, msg: str) -> None:
    with _SEARCH_FAIL_LOCK:
        _SEARCH_FAIL_CACHE[(provider, key)] = (time.monotonic(), str(msg)[:200])
        if len(_SEARCH_FAIL_CACHE) > 256:
            cutoff = time.monotonic() - FAIL_CACHE_TTL
            for k in [k for k, v in _SEARCH_FAIL_CACHE.items() if v[0] < cutoff]:
                _SEARCH_FAIL_CACHE.pop(k, None)


def _clear_network_fail_cache() -> None:
    with _SEARCH_FAIL_LOCK:
        _SEARCH_FAIL_CACHE.clear()


def _search_channel_once(name: str, url: str, q: str, limit: int, timeout: float,
                         api_key: str = "") -> List[dict]:
    if name == "custom":
        endpoint = urlparse(url)
        if endpoint.scheme != "https" and not (
            endpoint.scheme == "http" and endpoint.hostname
            and endpoint.hostname.lower() in ("localhost", "127.0.0.1", "::1")
        ):
            raise ValueError("remote custom search endpoints require HTTPS")
    headers = {"User-Agent": "LinRenTerminal/1.1", "Accept": "application/json"}
    if api_key and name == "custom":
        headers["Authorization"] = "Bearer " + str(api_key)
    req = Request(url, headers=headers)
    with urlopen(req, timeout=max(0.5, timeout)) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    data = json.loads(raw)
    results: List[dict] = []
    if name == "custom":
        items = data.get("results") if isinstance(data, dict) else data
        if isinstance(items, dict):
            items = items.get("results") or items.get("items") or items.get("data") or []
        if isinstance(items, list):
            for item in items[:limit]:
                if not isinstance(item, dict):
                    continue
                results.append({
                    "title": str(item.get("title") or item.get("name") or "")[:160],
                    "snippet": str(item.get("snippet") or item.get("content") or item.get("description") or "")[:400],
                    "url": str(item.get("url") or item.get("link") or item.get("href") or ""),
                })
        elif isinstance(data, dict) and data.get("AbstractText"):
            results.append({"title": str(data.get("Heading") or q),
                            "snippet": str(data["AbstractText"]), "url": str(data.get("AbstractURL") or "")})
    elif name == "duckduckgo":
        if data.get("AbstractText"):
            results.append({"title": data.get("Heading") or q, "snippet": data["AbstractText"],
                            "url": data.get("AbstractURL") or ""})
        for item in (data.get("RelatedTopics") or [])[:limit]:
            if isinstance(item, dict) and item.get("Text"):
                results.append({"title": item.get("Text", "")[:80], "snippet": item.get("Text", ""),
                                "url": item.get("FirstURL") or ""})
    elif name == "github-search":
        for item in (data.get("items") or [])[:limit]:
            results.append({
                "title": item.get("full_name") or item.get("name") or "",
                "snippet": (item.get("description") or "")[:200],
                "url": item.get("html_url") or "",
            })
    return results[:limit]


def web_search(query: str, limit: int = 5) -> dict:
    """联网搜索：自定义 endpoint 优先；备用通道并行竞速；总截止 9s；失败短缓存 60s。"""
    q = (query or "").strip()
    if not q:
        return _err("空查询")
    svc = load_services().get("search") or {}
    if svc.get("enabled") is False:
        return _err("联网搜索已在设置→联网与搜索中关闭", "search_disabled")
    ep = str(svc.get("endpoint") or "").strip()
    api_key = str(svc.get("apiKey") or "")
    deadline = time.monotonic() + SEARCH_TOTAL_DEADLINE
    errors: List[str] = []

    def _run_channel(name: str, url: str, timeout: float) -> Optional[dict]:
        cached = _failure_cached(name, q)
        if cached is not None:
            errors.append("%s: 近期失败已缓存（%s）" % (name, cached))
            return None
        try:
            results = _search_channel_once(name, url, q, limit, timeout, api_key)
        except Exception as e:  # noqa: BLE001
            msg = str(e)[:160]
            _remember_failure(name, q, msg)
            errors.append("%s: %s" % (name, msg))
            return None
        if results:
            return _ok(results=results, provider=name, dualChannel=True)
        msg = "无结果"
        _remember_failure(name, q, msg)
        errors.append("%s: %s" % (name, msg))
        return None

    # 1) 自定义 endpoint 优先：单独先跑，预算的一半为上限，避免慢接口拖死整个查询。
    if ep:
        if "{query}" in ep:
            custom_url = ep.replace("{query}", quote(q)).replace("{limit}", str(min(limit, 10)))
        else:
            sep = "&" if "?" in ep else "?"
            custom_url = "%s%sq=%s&limit=%d" % (ep, sep, quote(q), min(limit, 10))
        custom_timeout = max(1.0, min(4.5, SEARCH_TOTAL_DEADLINE * 0.5))
        got = _run_channel("custom", custom_url, custom_timeout)
        if got is not None:
            return got

    # 2) 备用双通道并行竞速，共享剩余总预算（至少留 1s，已缓存失败的直接跳过）。
    fallbacks = [
        ("duckduckgo", "https://api.duckduckgo.com/?q=%s&format=json&no_html=1&skip_disambig=1" % quote(q)),
        ("github-search", "https://api.github.com/search/repositories?q=%s&per_page=%d" % (quote(q), min(limit, 5))),
    ]
    plan = [(n, u) for n, u in fallbacks if _failure_cached(n, q) is None]
    if plan:
        remaining = deadline - time.monotonic()
        if remaining > 0.2:
            with _cf.ThreadPoolExecutor(max_workers=min(len(plan), 3)) as pool:
                futs = {pool.submit(_run_channel, n, u, remaining): n for n, u in plan}
                try:
                    for fut in _cf.as_completed(futs, timeout=remaining):
                        got = fut.result()
                        if got is not None:
                            for f in futs:
                                f.cancel()
                            return got
                except _cf.TimeoutError:
                    errors.append("超过总截止时间 %.0fs" % SEARCH_TOTAL_DEADLINE)
        else:
            errors.append("超过总截止时间 %.0fs" % SEARCH_TOTAL_DEADLINE)
    else:
        for n, _u in fallbacks:
            cached = _failure_cached(n, q)
            if cached is not None:
                errors.append("%s: 近期失败已缓存（%s）" % (n, cached))
    return _err("双通道均失败: " + "; ".join(errors)[-300:], "search_fail")


def github_fetch(url: str) -> dict:
    """GitHub 双通道（源站 + 镜像）：并行竞速、保留优先顺序、总截止 9s、失败短缓存 60s。"""
    u = (url or "").strip()
    if not u:
        return _err("空 URL")
    try:
        parsed = urlparse(u)
        host = (parsed.hostname or "").lower()
        port = parsed.port
    except ValueError:
        return _err("无效的 GitHub URL")
    if (
        parsed.scheme != "https"
        or host not in ("github.com", "www.github.com", "raw.githubusercontent.com", "api.github.com")
        or parsed.username is not None
        or parsed.password is not None
        or port not in (None, 443)
    ):
        return _err("仅支持无内嵌凭据的 HTTPS GitHub URL")
    if host in ("github.com", "www.github.com") and "/blob/" in parsed.path:
        parsed = parsed._replace(
            netloc="raw.githubusercontent.com",
            path=parsed.path.replace("/blob/", "/", 1),
        )
        u = parsed.geturl()
        host = "raw.githubusercontent.com"
    cfg = load_services().get("github") or {}
    prefer_mirror = bool(cfg.get("prefer", True))
    if host == "raw.githubusercontent.com":
        mirrors = ["https://ghproxy.com/" + u, "https://mirror.ghproxy.com/" + u]
    elif host in ("github.com", "www.github.com"):
        mirrors = ["https://ghproxy.com/" + u]
    else:
        mirrors = []
    order = (mirrors + [u]) if prefer_mirror else ([u] + mirrors)
    candidates: List[str] = []
    for cand in order:
        if cand not in candidates:
            candidates.append(cand)
    token = str(cfg.get("token") or "")
    deadline = time.monotonic() + GITHUB_TOTAL_DEADLINE
    errors: List[str] = []

    def _fetch_candidate(cand: str, timeout: float) -> Optional[dict]:
        cached = _failure_cached("github", cand)
        if cached is not None:
            errors.append("%s: 近期失败已缓存（%s）" % (cand[:60], cached))
            return None
        headers = {"User-Agent": "LinRenTerminal/1.1", "Accept": "application/vnd.github+json"}
        candidate_host = (urlparse(cand).hostname or "").lower()
        if token and candidate_host in (
            "github.com", "www.github.com", "raw.githubusercontent.com", "api.github.com"
        ):
            headers["Authorization"] = "Bearer " + token
        try:
            req = Request(cand, headers=headers)
            with urlopen(req, timeout=max(0.5, timeout)) as resp:
                raw = resp.read()
            text = raw[:300000].decode("utf-8", errors="replace")
            return _ok(url=cand, content=text, size=len(raw), dualChannel=True)
        except Exception as e:  # noqa: BLE001
            msg = str(e)[:120]
            _remember_failure("github", cand, msg)
            errors.append(msg)
            return None

    todo = [c for c in candidates if _failure_cached("github", c) is None]
    for c in candidates:
        if c not in todo:
            cached = _failure_cached("github", c)
            if cached is not None:
                errors.append("%s: 近期失败已缓存（%s）" % (c[:60], cached))
    if not todo:
        return _err("GitHub 双通道失败: " + "; ".join(errors)[-300:], "github_fail")

    # 首选通道先发，其余在首选慢/失败时立即并行补位（首选成功优先返回）。
    preferred = todo[0]
    rest = todo[1:]
    remaining = max(0.5, deadline - time.monotonic())
    with _cf.ThreadPoolExecutor(max_workers=min(len(todo), 4)) as pool:
        futs: Dict[Any, str] = {}

        def _submit(cand: str) -> None:
            timeout = max(0.5, deadline - time.monotonic())
            futs[pool.submit(_fetch_candidate, cand, timeout)] = cand

        _submit(preferred)
        grace = min(1.0, max(0.3, remaining * 0.3))
        first = list(futs)[0]
        done, _ = _cf.wait([first], timeout=grace, return_when=_cf.FIRST_COMPLETED)
        for fut in done:
            got = fut.result()
            if got is not None:
                for f in futs:
                    f.cancel()
                return got
        for c in rest:
            if deadline - time.monotonic() > 0.2:
                _submit(c)
        pending = set(futs)
        while pending:
            rem = deadline - time.monotonic()
            if rem <= 0.05:
                errors.append("超过总截止时间 %.0fs" % GITHUB_TOTAL_DEADLINE)
                break
            done, pending = _cf.wait(pending, timeout=rem, return_when=_cf.FIRST_COMPLETED)
            if not done:
                errors.append("超过总截止时间 %.0fs" % GITHUB_TOTAL_DEADLINE)
                break
            for fut in done:
                got = fut.result()
                if got is not None:
                    for f in futs:
                        f.cancel()
                    return got
    return _err("GitHub 双通道失败: " + "; ".join(errors)[-300:], "github_fail")


def ai_tool_catalog() -> dict:
    """给 AI 的固定工具边界说明（与 linren_ai_chat.TOOLS 对齐）。"""
    svc = load_services()
    plugins_hint = "仅 state=green 的插件可调用；非 green 会被拒，需先启用/修复后再调用。"
    return _ok(
        environment={
            "runtime": "Husk guest Ubuntu aarch64",
            "workDir": str(WORK),
            "inboxDir": str(INBOX),
            "previewDir": str(PREVIEW),
            "note": "无完整手机热/电 API；可用 runtime.status（/api/runtime/status）查看 guest 资源",
            "x86_64": "运行 x86_64 二进制用 linren-xrun <binary> [参数]（qemu-x86_64；缺失时 apt-get install -y qemu-user）",
        },
        tools=[
            {"id": "exec", "desc": "执行 shell 命令（只读/可逆直接执行；不可逆需审批）", "level": "L0/L1/L2"},
            {"id": "workspace.list", "desc": "列出 work/inbox 文件与目录", "level": "L0",
             "api": "GET /api/workspace/list"},
            {"id": "workspace.read", "desc": "读取文本文件；二进制只回类型与大小", "level": "L0",
             "api": "POST /api/workspace/read"},
            {"id": "workspace.save", "desc": "保存最终交付文本到工作区（落盘前需用户审批；临时脚本用 exec 写 $LINREN_SCRATCH）", "level": "L2",
             "api": "POST /api/workspace/save"},
            {"id": "workspace.preview_html", "desc": "准备 HTML 预览", "level": "L1",
             "api": "POST /api/workspace/preview-html"},
            {"id": "workspace.combine", "desc": "ZIP+HTML 合并联测", "level": "L1",
             "api": "POST /api/workspace/combine"},
            {"id": "workspace.preview_report", "desc": "读取预览页回传的权限/运行测试报告（verdict/denied/errors）", "level": "L0",
             "api": "GET /api/workspace/preview-report"},
            {"id": "workspace.pack", "desc": "打包 work 为 zip", "level": "L1",
             "api": "POST /api/workspace/pack"},
            {"id": "workspace.restore", "desc": "恢复工作区文件到历史版本（写回前先备份当前内容）", "level": "L1"},
            {"id": "plugin.invoke", "desc": "调用 green 状态插件工具", "level": "plugin",
             "api": "POST /api/plugins/<id>/ai-invoke", "note": plugins_hint},
            {"id": "runtime.status", "desc": "查看运行时与资源状态", "level": "L0",
             "api": "GET /api/runtime/status"},
            {"id": "device.info", "desc": "按需获取宿主手机/WebView 屏幕参数（dp/dpi/SDK）", "level": "L0",
             "api": "linren.host_screen"},
            {"id": "system.recover", "desc": "apt/dpkg 修复序列（需用户审批）", "level": "L2",
             "api": "POST /api/apt/recover"},
            {"id": "search", "desc": "双通道联网检索（结果只含标题+摘要+链接）", "level": "L0",
             "api": "POST /api/workspace/search", "enabled": True},
            {"id": "github", "desc": "双通道拉取 GitHub 代码文本", "level": "L0",
             "api": "POST /api/workspace/github", "enabled": True},
        ],
        workflow=[
            "工作区按会话隔离（每个窗口独立）；只读写当前会话工作区，禁止访问其他会话或 sessions 目录",
            "先用 workspace.list / workspace.read 看 inbox 与 work，再动手；已读/已解压过的文件不要每轮重复全量扫描",
            "有 zip 先解压查看；有 html 则 preview_html；zip+html 用 combine 合并后再预览测试",
            "仅有 zip 时先问清任务再执行",
            "最终交付文件用 workspace.save（会弹审批，allow 后才落盘）；临时脚本/缓存写 $LINREN_SCRATCH（自动清空）",
            "文件被删除后即不存在：旧结果里的内容视为过时，不要再引用",
            "完成后 workspace.pack 或提示用户到工作区下载；打包后删掉中间产物，避免工作区留存多份副本",
            "封装 APK 复用 ~/.linren/toolchain 的 ecj/d8/aapt2/android.jar，不下载完整 SDK/NDK/Gradle；大下载放 ~/.linren/toolkits/<工程>/",
            "磁盘紧张时用 exec 执行 python3 /usr/local/share/linren/agent/linren_storage.py report / cleanup",
            "exec 的工作目录就是当前会话工作区根，用相对路径读写文件；不要访问 ~/.linren/sessions 或全局 ~/.linren/work（会被隔离策略拦截）",
            "缺实现可用 search / github 检索现成方案，不要臆造未提供的工具",
        ],
        services=svc,
    )


def _html_paths(entries):
    return [str(e.get("path") or "") for e in entries
            if not e.get("isDir") and str(e.get("path") or "").lower().endswith((".html", ".htm"))][:20]


def context_snapshot() -> dict:
    _ensure()
    # depth=4 才能看到 ZIP 导入后 <ts>_<name>/extracted/** 里的 HTML 与源码
    inbox = list_dir(INBOX, depth=4)[:80]
    work = list_dir(WORK, depth=4)[:80]
    return _ok(
        sessionId=_BOUND_SID,
        workDir=str(WORK), inboxDir=str(INBOX), previewDir=str(PREVIEW),
        inbox=inbox, work=work,
        htmlFiles={"inbox": _html_paths(inbox), "work": _html_paths(work)},
        preview=list_dir(PREVIEW, depth=1)[:20],
        catalog=ai_tool_catalog(),
    )


def copy_work_to_plugin_staging(plugin_hint: str = "") -> dict:
    """工作区打包到插件 staging（再走插件校验）。

    直接写入 staging 临时文件后原子改名，不再在工作区留一份同名 zip：
    大工作区（GB 级）打包时不会再出现「原文件 + 工作区 zip + staging 副本」三份占用。
    """
    _ensure()
    name = _safe_name("to-plugin-" + time.strftime("%Y%m%d-%H%M%S") + ".zip")
    staging = Path(os.environ.get("HUSK_LINREN_PLUGIN_STAGING", "/root/.linren/plugins_staging"))
    staging.mkdir(parents=True, exist_ok=True)
    tmp = staging / (name + ".part")
    final = staging / name
    try:
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            for f in WORK.rglob("*"):
                if not f.is_file() or f.is_symlink():
                    continue
                try:
                    rel = f.relative_to(WORK)
                except ValueError:
                    continue
                if any(part.startswith(".") for part in rel.parts):
                    continue
                if rel.parts and rel.parts[0] == "sessions" and _is_global_root(WORK):
                    continue
                try:
                    zf.write(f, rel.as_posix())
                except OSError:
                    continue
        tmp.replace(final)
    except Exception as e:  # noqa: BLE001
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return _err("打包到插件 staging 失败: %s" % e, "internal")
    return _ok(stagingPath=str(final), zip=name, size=final.stat().st_size,
               message="已放入插件 staging，需经插件校验才能启用")


def _is_global_root(root: Path) -> bool:
    try:
        r = str(root.resolve())
        return r in (str(WORK_BASE.resolve()), str(INBOX_BASE.resolve()), str(PREVIEW_BASE.resolve()))
    except OSError:
        return False


def _blocked_rel(root: Path, rel: str) -> bool:
    """全局根（default 会话）下禁止经 sessions/ 访问任何其他会话工作区（含遗留旧目录）。"""
    if not _is_global_root(root):
        return False
    parts = [p for p in str(rel or "").replace("\\", "/").strip().lstrip("/").split("/") if p not in ("", ".")]
    return bool(parts) and parts[0] == "sessions"


def _resolve_entry(root: Path, rel: str):
    """把相对路径收口在 root 内；拒绝越界、绝对路径、根目录自身与跨会话 sessions/ 访问。"""
    rel = str(rel or "").replace("\\", "/").strip()
    if not rel or rel.startswith("/") or "\x00" in rel:
        return None
    parts = [p for p in rel.split("/") if p not in ("", ".")]
    if not parts or any(p == ".." for p in parts):
        return None
    if parts[0] == "sessions" and _is_global_root(root):
        return None
    base = root.resolve()
    p = (base.joinpath(*parts)).resolve()
    if p == base or base not in p.parents:
        return None
    return p


def _deleted_log_path() -> Path:
    """当前会话的「已删除文件」事件日志（供 AI 下一轮知道文件已不存在，不再引用）。"""
    sid = _BOUND_SID
    if sid == "default":
        return WORK_BASE / ".linren-deleted.jsonl"
    return session_root(sid) / "deleted.jsonl"


def _record_deleted(dest: str, rel: str) -> None:
    try:
        path = _deleted_log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        rec = {"ts": time.time(), "dest": dest, "rel": rel, "name": os.path.basename(rel.rstrip("/"))}
        lines: List[str] = []
        if path.is_file():
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        lines.append(json.dumps(rec, ensure_ascii=False))
        path.write_text("\n".join(lines[-MAX_DELETED_EVENTS:]) + "\n", encoding="utf-8")
    except OSError:
        pass


def deleted_events_for(session_id: str) -> List[dict]:
    """读取某会话最近的删除事件（倒序，最多 8 条），给 AI 对话注入「文件已删除」提示。"""
    sid = _safe_sid(session_id)
    path = (WORK_BASE / ".linren-deleted.jsonl") if sid == "default" else (session_root(sid) / "deleted.jsonl")
    out: List[dict] = []
    if not path.is_file():
        return out
    try:
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines()[-8:]:
            line = line.strip()
            if not line:
                continue
            try:
                obj = json.loads(line)
            except ValueError:
                continue
            if isinstance(obj, dict) and obj.get("rel"):
                out.append(obj)
    except OSError:
        return []
    return out


def _purge_after_delete(root: Path, dest: str, rel: str, is_dir: bool) -> None:
    """删除文件后把「历史/预览副本/会话记忆」里同一文件的痕迹一并清掉，避免 AI 还能看到旧内容。"""
    rel = str(rel or "").replace("\\", "/").strip("/")
    if not rel:
        return
    base_name = os.path.basename(rel)
    # 1) 历史版本备份（.history/<rel>）
    try:
        hist = root / HISTORY_DIRNAME / rel
        if hist.is_dir():
            shutil.rmtree(hist, ignore_errors=True)
        elif hist.is_file():
            hist.unlink()
    except OSError:
        pass
    # 2) 由该文件生成的预览目录（按 .linren-permissions.json 的 sourceRel/zipRel/htmlRel 匹配）
    def _match(v: Any) -> bool:
        s = str(v or "").replace("\\", "/").strip("/")
        if not s:
            return False
        return s == rel or (is_dir and s.startswith(rel + "/")) or s == base_name
    try:
        if PREVIEW.is_dir():
            for d in list(PREVIEW.iterdir()):
                if not d.is_dir():
                    continue
                meta_path = d / ".linren-permissions.json"
                if not meta_path.is_file():
                    continue
                try:
                    meta = json.loads(meta_path.read_text(encoding="utf-8"))
                except (OSError, ValueError):
                    continue
                if not isinstance(meta, dict):
                    continue
                src = str(meta.get("sourceRel") or "").replace("\\", "/").strip("/")
                if _match(src) or _match(meta.get("zipRel")) or _match(meta.get("htmlRel")):
                    shutil.rmtree(d, ignore_errors=True)
    except OSError:
        pass
    # 3) 会话记忆（ai-memory.json）里提到该文件名/路径的条目
    try:
        mp = _memory_path()
        if mp.is_file():
            mem = json.loads(mp.read_text(encoding="utf-8"))
            if isinstance(mem, dict):
                changed = False
                facts = mem.get("facts") if isinstance(mem.get("facts"), list) else []
                kept = [f for f in facts if not (rel in str(f) or (base_name and base_name in str(f)))]
                if len(kept) != len(facts):
                    mem["facts"] = kept
                    changed = True
                summary = str(mem.get("summary") or "")
                if summary and (rel in summary or (base_name and base_name in summary)):
                    lines = [ln for ln in summary.splitlines()
                             if rel not in ln and not (base_name and base_name in ln)]
                    mem["summary"] = "\n".join(lines)[:12000]
                    changed = True
                if changed:
                    mp.write_text(json.dumps(mem, ensure_ascii=False, indent=2), encoding="utf-8")
    except (OSError, ValueError):
        pass
    # 4) 记录删除事件：下一轮 AI 上下文明确告知这些文件已不存在
    _record_deleted(dest, rel)


def delete_entries(dest: str, rels: List[str]) -> dict:
    """单删/批量删工作区文件与目录，路径越界一律拒绝（参照 save_text 收口）。

    删除是「彻底删除」：同时清掉 .history 备份、由该文件生成的预览副本、
    会话记忆里提到该文件的条目，并记录删除事件让 AI 下一轮知道它已被删。
    """
    _ensure()
    root = {"inbox": INBOX, "work": WORK, "preview": PREVIEW}.get(dest, INBOX)
    items = [str(r) for r in (rels or []) if str(r or "").strip()][:100]
    if not items:
        return _err("缺少要删除的路径", "path")
    deleted, failed = [], []
    for rel in items:
        p = _resolve_entry(root, rel)
        if p is None:
            failed.append({"rel": rel, "error": "路径非法"})
            continue
        try:
            is_dir = p.is_dir() and not p.is_symlink()
            if p.is_symlink():
                p.unlink()
            elif is_dir:
                shutil.rmtree(p)
            elif p.is_file():
                p.unlink()
            else:
                failed.append({"rel": rel, "error": "目标不存在"})
                continue
            deleted.append(rel)
            _purge_after_delete(root, dest, rel, is_dir)
        except Exception as e:  # noqa: BLE001
            failed.append({"rel": rel, "error": str(e)[:160]})
    if not deleted and failed:
        return _err(failed[0]["error"], "delete", failed=failed, deleted=[])
    return _ok(dest=dest, deleted=deleted, failed=failed, count=len(deleted))


def _bytes_under(path: Path) -> int:
    total = 0
    try:
        if path.is_file() or path.is_symlink():
            return path.stat().st_size if path.is_file() and not path.is_symlink() else 0
        for root, _dirs, names in os.walk(path):
            for n in names:
                try:
                    fp = Path(root) / n
                    if fp.is_file() and not fp.is_symlink():
                        total += fp.stat().st_size
                except OSError:
                    continue
    except OSError:
        pass
    return total


def purge_session(sid: str = "") -> dict:
    """删除一个对话分区的全部落盘数据（工作区文件/历史/预览/记忆/删除日志/任务/对话快照）。

    仅允许删除调用方绑定的分区（或显式传入的同一个 sid）；default 分区只清空其根目录内容，
    不触碰其他 sessions/<sid> 分区。返回删除项与释放字节数，供客户端确认与存储报表使用。
    """
    s = _safe_sid(sid or _BOUND_SID)
    home = WORK_BASE.parent
    removed: List[str] = []
    freed = 0

    def _rm_child(path: Path, keep_root: bool = False) -> None:
        nonlocal freed
        try:
            if path.is_symlink() or path.is_file():
                freed += path.stat().st_size if path.is_file() and not path.is_symlink() else 0
                path.unlink()
                removed.append(str(path))
                return
            if path.is_dir():
                if keep_root:
                    for ch in list(path.iterdir()):
                        _rm_child(ch, keep_root=False)
                else:
                    freed += _bytes_under(path)
                    shutil.rmtree(path, ignore_errors=True)
                    removed.append(str(path))
        except OSError:
            pass

    if s == "default":
        for root in (WORK_BASE, INBOX_BASE, PREVIEW_BASE):
            if root.is_dir():
                _rm_child(root, keep_root=True)
        for extra in (home / "tasks" / "default",):
            if extra.exists():
                _rm_child(extra)
    else:
        _rm_child(session_root(s), keep_root=False)
        for p in (WORK_BASE / "sessions" / s, INBOX_BASE / "sessions" / s,
                  PREVIEW_BASE / "sessions" / s):
            if p.exists():
                _rm_child(p)
        if _preview_dir is not None:
            # 旧布局里可能还有以该 sid 为名前缀/归属的预览残留（仅按精确目录名清理）
            for base in (PREVIEW_BASE, session_root(s) / "preview"):
                try:
                    if base.is_dir():
                        for d in list(base.iterdir()):
                            if d.is_dir() and d.name.startswith(s + "~"):
                                _rm_child(d)
                except OSError:
                    pass

    # 任务记录（ai_tasks）与对话快照（tasks/<ctxTaskId>）
    task_ids: List[str] = []
    tasks_dir = home / "ai_tasks"
    if tasks_dir.is_dir():
        for f in sorted(tasks_dir.glob("*.json")):
            try:
                obj = json.loads(f.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            if not isinstance(obj, dict):
                continue
            if _safe_sid(obj.get("sessionId") or "default") != s:
                continue
            tid = str(obj.get("taskId") or f.stem)
            ctx = str(obj.get("contextTaskId") or "")
            if tid:
                task_ids.append(tid)
            if ctx and re.match(r"^[A-Za-z0-9_.-]{1,64}$", ctx):
                task_ids.append(ctx)
            _rm_child(f)
    for tid in set(task_ids + ([s] if s != "default" else [])):
        if not re.match(r"^[A-Za-z0-9_.-]{1,64}$", tid):
            continue
        for cand in (home / "tasks" / tid, home / "cache" / "context" / tid):
            if cand.exists():
                _rm_child(cand)

    return _ok(sessionId=s, workspaceId=s, deleted=True, removed=len(removed),
               freedBytes=freed, tasksRemoved=sorted(set(task_ids)))


def _memory_path() -> Path:
    """单会话长记忆落盘路径：会话之间互不读取、互不污染。"""
    sid = _BOUND_SID
    if sid == "default":
        return WORK_BASE / "ai-memory.json"
    return session_root(sid) / "ai-memory.json"


def memory_load() -> dict:
    p = _memory_path()
    data = {"facts": [], "summary": "", "updatedAt": 0, "sessionId": _BOUND_SID}
    if p.is_file():
        try:
            loaded = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                facts = loaded.get("facts")
                data["facts"] = [str(x) for x in facts if str(x or "").strip()][:120] if isinstance(facts, list) else []
                data["summary"] = str(loaded.get("summary") or "")[:12000]
                data["updatedAt"] = float(loaded.get("updatedAt") or 0)
        except Exception:  # noqa: BLE001
            pass
    return _ok(**data)


def memory_update(body: dict) -> dict:
    op = str(body.get("op") or "add")
    cur = memory_load()
    facts = list(cur["facts"])
    summary = cur["summary"]
    if op == "add":
        text = str(body.get("text") or "").strip()[:400]
        if text and text not in facts:
            facts.append(text)
    elif op == "remove":
        text = str(body.get("text") or "")
        facts = [f for f in facts if f != text]
    elif op == "set":
        incoming = body.get("facts")
        if isinstance(incoming, list):
            facts = [str(x).strip()[:400] for x in incoming if str(x or "").strip()][:120]
    elif op == "summary":
        summary = str(body.get("summary") or "").strip()[:12000]
    elif op == "clear":
        facts, summary = [], ""
    else:
        return _err("unsupported memory op", "path")
    p = _memory_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        out = {"facts": facts, "summary": summary, "updatedAt": time.time(), "sessionId": _BOUND_SID}
        p.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    except Exception as e:  # noqa: BLE001
        return _err(str(e), "internal")
    return _ok(**out)


def dispatch(handler, method: str, path: str, qs: dict, body: dict) -> bool:
    if not (path == "/api/workspace" or path.startswith("/api/workspace/") or path.startswith("/api/ai-services")):
        return False
    # 串行化：bind_session 改的是模块级 WORK/INBOX，多请求并发时不能互相踩
    with WS_LOCK:
        return _dispatch_locked(handler, method, path, qs, body)


def _dispatch_locked(handler, method: str, path: str, qs: dict, body: dict) -> bool:
    body = body if isinstance(body, dict) else {}
    sid = bind_session(handler)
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
        if path in ("/api/workspace", "/api/workspace/list") and method == "GET":
            dest = (qs.get("dest") or ["work"])[0]
            root = {"inbox": INBOX, "work": WORK, "preview": PREVIEW}.get(dest, WORK)
            _ensure()
            reply(_ok(dest=dest, sessionId=sid, files=list_dir(root, depth=3)[:100]))
            return True
        if path == "/api/workspace/context" and method == "GET":
            reply(context_snapshot())
            return True
        if path == "/api/workspace/session-purge" and method == "POST":
            # 删除当前分区（仅限绑定的会话，禁止跨区）：清空文件/缓存/记忆/任务/对话快照
            req_sid = str(body.get("sessionId") or "").strip()
            if req_sid and _safe_sid(req_sid) != sid:
                reply(_err("禁止删除其他会话分区（跨区操作被拒绝）", "cross_session"), 403)
                return True
            reply(purge_session(sid))
            return True
        if path == "/api/workspace/session-init" and method == "POST":
            # 新会话窗口创建即建专属工作区目录（每个窗口独立，互不可见）
            _ensure()
            try:
                if sid != "default":
                    session_root(sid).mkdir(parents=True, exist_ok=True)
            except OSError:
                pass
            reply(_ok(sessionId=sid, workspaceId=sid, workDir=str(WORK),
                      inboxDir=str(INBOX), previewDir=str(PREVIEW),
                      sessionDir=str(session_root(sid) if sid != "default" else WORK),
                      created=True))
            return True
        if path == "/api/workspace/catalog" and method == "GET":
            reply(ai_tool_catalog())
            return True
        if path == "/api/workspace/import" and method == "POST":
            reply(import_b64(body.get("name") or "file", body.get("contentB64") or "",
                              body.get("dest") or "work", body.get("sha256") or "",
                              body.get("sessionId") or body.get("targetSession") or "",
                              body.get("subdir") or body.get("sub") or ""))
            return True
        if path == "/api/workspace/import-chunk" and method == "POST":
            reply(import_chunk(body.get("name") or "file", body.get("contentB64") or "",
                               body.get("uploadId") or "", body.get("index"),
                               body.get("total"), body.get("dest") or "work",
                               body.get("sha256") or "",
                               body.get("sessionId") or body.get("targetSession") or "",
                               body.get("subdir") or body.get("sub") or ""))
            return True
        if path == "/api/workspace/move" and method == "POST":
            reply(move_workspace_file(body.get("rel") or body.get("path") or "",
                                      body.get("from") or body.get("fromDest") or "work",
                                      body.get("sessionId") or body.get("toSession") or "",
                                      body.get("to") or body.get("toDest") or "work",
                                      body.get("toSub") or body.get("toSubdir") or body.get("sub") or ""))
            return True
        if path == "/api/workspace/save" and method == "POST":
            reply(save_text(body.get("rel") or body.get("path") or "untitled.txt", body.get("content") or "", body.get("dest") or "work"))
            return True
        if path == "/api/workspace/read" and method == "POST":
            reply(read_text(body.get("rel") or "", body.get("dest") or "work",
                            int(body.get("maxBytes") or 200000),
                            int(body.get("offset") or 0), int(body.get("limit") or 0)))
            return True
        if path == "/api/workspace/pack" and method == "POST":
            reply(pack_work(body.get("name") or ""))
            return True
        if path == "/api/workspace/export" and method == "GET":
            dest = (qs.get("dest") or ["work"])[0]
            res = export_zip(dest)
            if not res.get("ok"):
                reply(res, 400)
                return True
            data = res.pop("_data", b"")
            fname = res.pop("filename", "workspace.zip")
            _send_download(handler, data, fname, "application/zip")
            return True
        if path == "/api/workspace/file" and method == "GET":
            rel = (qs.get("rel") or [""])[0]
            dest = (qs.get("dest") or ["work"])[0]
            res = download_file(rel, dest)
            if not res.get("ok"):
                code = 404 if res.get("errorClass") == "not_found" else (
                    400 if res.get("errorClass") in ("path", "too_large") else 500)
                reply(res, code)
                return True
            data = res.pop("_data", b"")
            fname = res.pop("filename", "file.bin")
            _send_download(handler, data, fname, "")
            return True
        if path == "/api/workspace/combine" and method == "POST":
            reply(combine_zip_html(body.get("zipRel") or "", body.get("htmlRel") or "", body.get("dest") or "work"))
            return True
        if path == "/api/workspace/preview-html" and method == "POST":
            reply(prepare_html_preview(body.get("content") or "", body.get("rel") or "", body.get("dest") or "work"))
            return True
        if path == "/api/workspace/preview-file" and method == "GET":
            serve_preview_file(handler, (qs.get("dir") or [""])[0],
                               (qs.get("file") or ["index.html"])[0], inject_base=True)
            return True
        if path == "/api/workspace/preview-report" and method == "POST":
            rep = record_preview_test(body.get("dir") or "", body.get("events") or [],
                                      body.get("file") or "", sid)
            if rep.get("ok"):
                reply(rep)
            else:
                reply(rep, 404 if rep.get("errorClass") == "not_found" else 400)
            return True
        if path == "/api/workspace/preview-report" and method == "GET":
            reply(preview_test_report((qs.get("dir") or [""])[0], sid))
            return True
        if path == "/api/workspace/preview-dismiss" and method == "POST":
            # 用户点「不管了」：记住这份预览报告已忽略，AI 不再每轮追问修复
            reply(dismiss_preview_report(str(body.get("dir") or ""), sid))
            return True
        if path == "/api/workspace/to-plugin" and method == "POST":
            reply(copy_work_to_plugin_staging(body.get("hint") or ""))
            return True
        if path == "/api/workspace/delete" and method == "POST":
            rels = body.get("paths") or body.get("entries")
            if rels is None and body.get("rel"):
                rels = [body.get("rel")]
            reply(delete_entries(body.get("dest") or "work", rels if isinstance(rels, list) else []))
            return True
        if path == "/api/workspace/memory" and method == "GET":
            reply(memory_load())
            return True
        if path == "/api/workspace/memory" and method == "POST":
            reply(memory_update(body))
            return True
        if path == "/api/workspace/search" and method == "POST":
            reply(web_search(body.get("query") or "", int(body.get("limit") or 5)))
            return True
        if path == "/api/workspace/github" and method == "POST":
            reply(github_fetch(body.get("url") or ""))
            return True
        if path == "/api/ai-services" and method == "GET":
            reply(_ok(services=load_services()))
            return True
        if path == "/api/ai-services" and method == "POST":
            reply(save_services(body))
            return True
        # 预览文件内容（JSON 返回，前端用 srcdoc）
        if path == "/api/workspace/preview-content" and method == "GET":
            dir_name = (qs.get("dir") or [""])[0]
            file_name = (qs.get("file") or ["index.html"])[0]
            meta = serve_preview_meta(dir_name, file_name)
            if not meta.get("ok"):
                reply(meta, 404)
                return True
            p = Path(meta["path"])
            raw = p.read_bytes()[:500000]
            if "html" in meta.get("contentType", ""):
                reply(_ok(html=raw.decode("utf-8", errors="replace"), dir=dir_name, file=file_name))
            else:
                reply(_ok(b64=base64.b64encode(raw).decode("ascii"), contentType=meta["contentType"]))
            return True
        reply(_err("unknown workspace path"), 404)
        return True
    except Exception as e:
        reply(_err(str(e), "internal"), 500)
        return True
