#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""v1.0.33 结构化工具适配层（workspace / plugin / runtime / recover / search / github）。

约定：
  * 只调用既有后端函数，不在参数里拼 shell，不绕过 workspace 函数内部的路径校验；
  * 统一返回 {"ok": bool, "data": ..., "error": {"code": ..., "message": ...} | None}；
  * 返回给模型的数据不暴露宿主绝对路径，不返回堆栈与凭证；
  * workspace.save / system.recover 由上层（linren_ai_chat）先走审批，审批 allow 后
    再调用 dispatch() 真正执行。
"""
from __future__ import annotations

import importlib.util
import json
import os
import re
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlparse

MAX_SAVE_BYTES = 200000
MAX_READ_BYTES = 200000
MAX_LIST_DEPTH = 6
MAX_LIST_ENTRIES = 200
MAX_SEARCH_LIMIT = 10
MAX_SEARCH_QUERY = 500
MAX_GITHUB_URL = 2048
MAX_GITHUB_CHARS = 20000
MAX_PLUGIN_PARAMS_BYTES = 8000
DEFAULT_PLUGIN_TIMEOUT = 60
MAX_PLUGIN_TIMEOUT = 600
APK_BUILD_DEFAULT_TIMEOUT = 600
APK_BUILDER_PLUGIN = "linren_apk_builder"
MAX_PREVIEW_CHARS = 500000

TOOL_NAMES = (
    "workspace.list",
    "workspace.read",
    "workspace.save",
    "workspace.preview_html",
    "workspace.combine",
    "workspace.preview_report",
    "workspace.pack",
    "workspace.restore",
    "plugin.invoke",
    "runtime.status",
    "device.info",
    "system.recover",
    "search",
    "github",
)

APPROVAL_TOOLS = ("workspace.save", "system.recover")

TOOL_RISK = {
    "workspace.list": "L0",
    "workspace.inspect": "L0",
    "workspace.read": "L0",
    "workspace.save": "L2",
    "workspace.preview_html": "L1",
    "workspace.combine": "L1",
    "workspace.preview_report": "L0",
    "workspace.pack": "L1",
    "workspace.restore": "L1",
    "plugin.invoke": "L1",
    "runtime.status": "L0",
    "device.info": "L0",
    "system.recover": "L2",
    "search": "L0",
    "github": "L0",
}

_PLUGIN_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")

# 测试可注入已绑定目录的模块实例；生产环境每次动态加载（与 HTTP 工作区路由一致，避免跨请求全局竞争）
_WS_MODULE: Any = None
_PLUGIN_MODULE: Any = None


def set_workspace_module(mod: Any) -> None:
    """测试辅助：注入 linren_workspace 模块实例（传 None 恢复动态加载）。"""
    global _WS_MODULE
    _WS_MODULE = mod


def set_plugin_module(mod: Any) -> None:
    """测试辅助：注入 linren_plugin_manager 模块实例。"""
    global _PLUGIN_MODULE
    _PLUGIN_MODULE = mod


# ---------------------------------------------------------------------------
# 模块加载与会话工作区绑定
# ---------------------------------------------------------------------------

def _agent_dir() -> Path:
    return Path(__file__).resolve().parent.parent.parent


def _load_agent_module(module_name: str, filename: str) -> Any:
    path = _agent_dir() / filename
    if not path.is_file():
        raise FileNotFoundError("%s not found" % filename)
    spec = importlib.util.spec_from_file_location(module_name, str(path))
    if spec is None or spec.loader is None:
        raise ImportError("cannot load %s" % filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class _SessionShim:
    """给 linren_workspace.bind_session 用的最小 handler（只读 headers）。"""

    def __init__(self, sid: str):
        self.headers = {"X-Linren-Session": str(sid or "default")}


def _bind_session(mod: Any, sid: str) -> None:
    fn = getattr(mod, "bind_session", None)
    if callable(fn):
        try:
            fn(_SessionShim(sid))
        except Exception:  # noqa: BLE001
            pass


def _ws_module() -> Any:
    global _WS_MODULE
    if _WS_MODULE is None:
        _WS_MODULE = _load_agent_module("linren_workspace_adapter", "linren_workspace.py")
    return _WS_MODULE


def _ws_lock() -> Any:
    try:
        return getattr(_ws_module(), "WS_LOCK", None)
    except Exception:  # noqa: BLE001
        return None


def _ws_for(ctx: Dict[str, Any]) -> Any:
    mod = _ws_module()
    _bind_session(mod, ctx.get("session_id") or "default")
    return mod


def _plugin_module() -> Any:
    global _PLUGIN_MODULE
    if _PLUGIN_MODULE is None:
        _PLUGIN_MODULE = _load_agent_module(
            "linren_plugin_manager_adapter", "linren_plugin_manager.py")
    return _PLUGIN_MODULE


# ---------------------------------------------------------------------------
# 统一返回与参数校验
# ---------------------------------------------------------------------------

def _ok(data: Any) -> Dict[str, Any]:
    return {"ok": True, "data": data, "error": None}


def _fail(code: str, message: str, data: Any = None) -> Dict[str, Any]:
    return {
        "ok": False,
        "data": data,
        "error": {"code": str(code or "error")[:64], "message": str(message or "执行失败")[:500]},
    }


def _clean_text(value: Any, limit: int = 400) -> str:
    s = str(value if value is not None else "").strip()
    if len(s) > limit:
        s = s[:limit] + "..."
    return s


def _norm_rel(value: Any, *, allow_empty: bool = False) -> Tuple[Optional[str], str]:
    """相对路径校验：非空、非绝对路径、不含越界 ..。"""
    if value is None:
        return ("", "") if allow_empty else (None, "缺少 rel 参数")
    if not isinstance(value, str):
        return None, "rel 参数必须是字符串"
    s = value.strip().replace("\\", "/")
    if "\x00" in s:
        return None, "rel 含非法字符"
    if s.startswith("/") or re.match(r"^[A-Za-z]:", s):
        return None, "rel 必须是相对路径（不允许绝对路径）"
    parts = [p for p in s.split("/") if p not in ("", ".")]
    if not parts:
        return ("", "") if allow_empty else (None, "rel 不能为空")
    if any(p == ".." for p in parts):
        return None, "路径非法：不允许越界 .."
    return "/".join(parts), ""


def _dest_arg(args: Dict[str, Any], default: Optional[str], allowed: Tuple[str, ...],
              *, required: bool = True) -> Tuple[Optional[str], str]:
    raw = args.get("dest", default)
    if raw is None or (isinstance(raw, str) and not raw.strip()):
        if required:
            return None, "缺少 dest 参数"
        raw = default
    if not isinstance(raw, str):
        return None, "dest 参数必须是字符串"
    d = raw.strip().lower()
    if d not in allowed:
        return None, "dest 只能是 %s" % "/".join(allowed)
    return d, ""


def _int_arg(args: Dict[str, Any], key: str, default: int, lo: int, hi: int,
             *, required: bool = False) -> Tuple[Optional[int], str]:
    raw = args.get(key)
    if raw is None or raw == "":
        if required:
            return None, "缺少 %s 参数" % key
        return default, ""
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None, "%s 参数必须是整数" % key
    if isinstance(raw, float) and int(raw) != raw:
        return None, "%s 参数必须是整数" % key
    v = int(raw)
    if v < lo or v > hi:
        return None, "%s 超出范围（%d..%d）" % (key, lo, hi)
    return v, ""


def _ws_error(res: Dict[str, Any], default_code: str = "backend_error") -> Dict[str, Any]:
    code = str(res.get("errorClass") or default_code)
    msg = res.get("error")
    if not isinstance(msg, str) or not msg:
        try:
            msg = json.dumps(msg, ensure_ascii=False)[:300] if msg else "后端执行失败"
        except (TypeError, ValueError):
            msg = "后端执行失败"
    return _fail(code, msg)


# ---------------------------------------------------------------------------
# 输出脱敏
# ---------------------------------------------------------------------------

def _sanitize_text(value: Any, limit: int = 600) -> str:
    """去除堆栈、凭证与宿主路径后截断。"""
    s = str(value if value is not None else "")
    if "Traceback (most recent call last)" in s:
        lines = [ln.strip() for ln in s.splitlines() if ln.strip()]
        s = lines[-1] if lines else ""
    s = re.sub(r"(?i)(bearer\s+)[A-Za-z0-9._\-]{6,}", r"\1***", s)
    s = re.sub(
        r"(?i)\b(token|api[_-]?key|secret|password|passwd|authorization)\b(\s*[=:]\s*)(\S+)",
        r"\1\2***", s)
    s = re.sub(r"/root/[^\s'\"<>]+", "<path>", s)
    s = s.strip()
    if len(s) > limit:
        s = s[:limit] + "...[截断]"
    return s


def _compact_obj(value: Any, limit: int = 1200) -> Any:
    try:
        raw = json.dumps(value, ensure_ascii=False)
    except (TypeError, ValueError):
        return _sanitize_text(value, limit)
    if len(raw) <= limit:
        return value
    return _sanitize_text(raw, limit)


def _scrub_paths(value: Any, depth: int = 0) -> Any:
    """递归脱敏对象里的宿主绝对路径 /root/...。"""
    if depth > 4:
        return value
    if isinstance(value, str):
        return re.sub(r"/root/[^\s'\"<>]+", "<path>", value)
    if isinstance(value, list):
        return [_scrub_paths(v, depth + 1) for v in value[:32]]
    if isinstance(value, dict):
        return {str(k)[:60]: _scrub_paths(v, depth + 1) for k, v in list(value.items())[:32]}
    return value


def snapshot_args(tool_name: str, args: Any) -> Dict[str, Any]:
    """给事件 / 审计 / 状态展示用的参数快照：大字段只留长度，不复制全文。"""
    a = args if isinstance(args, dict) else {}
    out: Dict[str, Any] = {}
    for key, val in a.items():
        k = str(key)[:60]
        if k == "content" and isinstance(val, str):
            out[k] = "<%d 字节内容>" % len(val.encode("utf-8", "replace"))
        elif isinstance(val, str):
            out[k] = _clean_text(val, 200)
        elif isinstance(val, (int, float, bool)) or val is None:
            out[k] = val
        else:
            out[k] = _compact_obj(val, 300)
    return out


def describe_call(tool_name: str, args: Any) -> str:
    """一行可读摘要（用于审批卡 / 命令日志 / 审计 cmd 字段）。"""
    a = args if isinstance(args, dict) else {}
    name = str(tool_name or "")
    if name == "workspace.list":
        return _clean_text("workspace.list %s/%s" % (a.get("dest") or "work", a.get("rel") or ""), 160)
    if name == "workspace.read":
        return _clean_text("workspace.read %s/%s" % (a.get("dest") or "work", a.get("rel") or ""), 200)
    if name == "workspace.save":
        content = a.get("content")
        size = len(content.encode("utf-8", "replace")) if isinstance(content, str) else 0
        return _clean_text("workspace.save %s/%s（%d 字节）" % (
            a.get("dest") or "work", a.get("rel") or "", size), 200)
    if name == "workspace.preview_html":
        return _clean_text("workspace.preview_html %s" % (a.get("rel") or "(content)"), 200)
    if name == "workspace.combine":
        return _clean_text("workspace.combine %s + %s" % (
            a.get("zipRel") or "", a.get("htmlRel") or ""), 200)
    if name == "workspace.preview_report":
        return _clean_text("workspace.preview_report %s" % (a.get("dir") or "(最新)"), 160)
    if name == "device.info":
        return "device.info（宿主手机屏幕参数）"
    if name == "workspace.pack":
        return _clean_text("workspace.pack %s" % (a.get("name") or "(auto)"), 200)
    if name == "workspace.restore":
        return _clean_text("workspace.restore %s/%s%s" % (
            a.get("dest") or "work", a.get("rel") or "",
            (" @" + str(a.get("version"))) if a.get("version") else ""), 200)
    if name == "plugin.invoke":
        return _clean_text("plugin.invoke %s・%s" % (
            a.get("pluginId") or "", a.get("tool") or ""), 160)
    if name == "runtime.status":
        return "runtime.status"
    if name == "system.recover":
        return "system.recover（apt/dpkg 修复）"
    if name == "search":
        return _clean_text("search %s" % (a.get("query") or ""), 160)
    if name == "github":
        return _clean_text("github %s" % (a.get("url") or ""), 200)
    return _clean_text(name, 80)


# ---------------------------------------------------------------------------
# 各工具实现
# ---------------------------------------------------------------------------

def _tool_workspace_list(args: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    mod = _ws_for(ctx)
    dest, err = _dest_arg(args, "work", ("work", "inbox", "preview"), required=False)
    if err:
        return _fail("invalid_argument", err)
    rel, err = _norm_rel(args.get("rel"), allow_empty=True)
    if err:
        return _fail("path_invalid", err)
    depth, err = _int_arg(args, "depth", 3, 0, MAX_LIST_DEPTH)
    if err:
        return _fail("invalid_argument", err)
    root = {"work": mod.WORK, "inbox": mod.INBOX, "preview": mod.PREVIEW}.get(dest)
    if root is None:
        return _fail("invalid_argument", "未知 dest")
    entries = mod.list_dir(root, rel, depth) or []
    files: List[Dict[str, Any]] = []
    for item in entries[:MAX_LIST_ENTRIES]:
        if not isinstance(item, dict):
            continue
        files.append({
            "name": str(item.get("name") or ""),
            "path": str(item.get("path") or ""),
            "isDir": bool(item.get("isDir")),
            "size": int(item.get("size") or 0),
            "mtime": int(item.get("mtime") or 0),
        })
    return _ok({
        "dest": dest,
        "rel": rel,
        "count": len(files),
        "files": files,
        "truncated": len(entries) > MAX_LIST_ENTRIES,
    })


def _tool_workspace_read(args: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    mod = _ws_for(ctx)
    rel, err = _norm_rel(args.get("rel"))
    if err:
        return _fail("path_invalid", err)
    dest, err = _dest_arg(args, None, ("inbox", "work", "preview"), required=True)
    if err:
        return _fail("invalid_argument", err)
    max_bytes, err = _int_arg(args, "maxBytes", MAX_READ_BYTES, 1, MAX_READ_BYTES)
    if err:
        return _fail("invalid_argument", err)
    if max_bytes > MAX_READ_BYTES:
        max_bytes = MAX_READ_BYTES
    offset, err = _int_arg(args, "offset", 0, 0, 10000000)
    if err:
        return _fail("invalid_argument", err)
    limit, err = _int_arg(args, "limit", 0, 0, 2000)
    if err:
        return _fail("invalid_argument", err)
    try:
        res = mod.read_text(rel, dest, max_bytes, offset=offset, limit=limit)
    except TypeError:
        res = mod.read_text(rel, dest, max_bytes)
    if not isinstance(res, dict):
        return _fail("backend_error", "工作区读取返回异常")
    if not res.get("ok"):
        return _ws_error(res)
    total = int(res.get("size") or 0)
    if res.get("binary"):
        return _ok({
            "binary": True,
            "rel": rel,
            "dest": dest,
            "size": total,
            "contentType": str(res.get("contentType") or "application/octet-stream"),
            "note": "二进制文件仅返回类型与大小，不返回正文",
        })
    content = str(res.get("content") or "")
    out = {
        "binary": False,
        "rel": rel,
        "dest": dest,
        "size": total,
        "contentType": str(res.get("contentType") or "text/plain"),
        "content": content,
        "truncated": bool(res.get("truncated")) if ("startLine" in res) else (
            len(content.encode("utf-8", "replace")) < total),
    }
    for k in ("offset", "limit", "startLine", "endLine", "totalLines", "eof", "nextOffset"):
        if k in res:
            out[k] = res[k]
    return _ok(out)


def _tool_workspace_save(args: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    mod = _ws_for(ctx)
    rel, err = _norm_rel(args.get("rel"))
    if err:
        return _fail("path_invalid", err)
    content = args.get("content")
    if not isinstance(content, str):
        return _fail("invalid_argument", "content 必须是字符串")
    size = len(content.encode("utf-8", "replace"))
    if size > MAX_SAVE_BYTES:
        return _fail("too_large", "content 过长（%d 字节，上限 %d 字节）" % (size, MAX_SAVE_BYTES))
    dest, err = _dest_arg(args, None, ("work", "inbox"), required=True)
    if err:
        return _fail("invalid_argument", err)
    res = mod.save_text(rel, content, dest)
    if not isinstance(res, dict):
        return _fail("backend_error", "工作区保存返回异常")
    if not res.get("ok"):
        return _ws_error(res)
    return _ok({
        "rel": str(res.get("rel") or rel),
        "dest": dest,
        "size": int(res.get("size") or size),
        "message": "已写入工作区",
    })


def _tool_workspace_preview_html(args: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    mod = _ws_for(ctx)
    content = args.get("content")
    rel_raw = args.get("rel")
    if content is not None and not isinstance(content, str):
        return _fail("invalid_argument", "content 必须是字符串")
    if not content and not rel_raw:
        return _fail("invalid_argument", "需要 content 或 rel 参数")
    rel = ""
    if rel_raw:
        rel, err = _norm_rel(rel_raw)
        if err:
            return _fail("path_invalid", err)
    if isinstance(content, str) and len(content.encode("utf-8", "replace")) > MAX_PREVIEW_CHARS:
        return _fail("too_large", "content 过长（上限 %d 字节）" % MAX_PREVIEW_CHARS)
    dest, err = _dest_arg(args, None, ("work", "inbox"), required=True)
    if err:
        return _fail("invalid_argument", err)
    res = mod.prepare_html_preview(content or "", rel, dest)
    if not isinstance(res, dict):
        return _fail("backend_error", "预览生成返回异常")
    if not res.get("ok"):
        return _ws_error(res, "preview_failed")
    perms = [str(x) for x in (res.get("permissions") or []) if isinstance(x, str)][:12]
    missing = [str(x) for x in (res.get("missingAssets") or []) if isinstance(x, str)][:12]
    return _ok({
        "entry": str(res.get("entry") or "index.html"),
        "previewDir": os.path.basename(str(res.get("previewDir") or "").rstrip("/")),
        "previewUrl": str(res.get("previewUrl") or ""),
        "permissions": perms,
        "missingAssets": missing,
        "charset": str(res.get("charset") or ""),
        "size": int(res.get("size") or 0),
        "message": str(res.get("message") or "预览已准备"),
    })


def _tool_workspace_combine(args: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    mod = _ws_for(ctx)
    zip_rel, err = _norm_rel(args.get("zipRel"))
    if err:
        return _fail("path_invalid", "zipRel：" + err)
    html_rel, err = _norm_rel(args.get("htmlRel"))
    if err:
        return _fail("path_invalid", "htmlRel：" + err)
    dest, err = _dest_arg(args, None, ("work", "inbox"), required=True)
    if err:
        return _fail("invalid_argument", err)
    res = mod.combine_zip_html(zip_rel, html_rel, dest)
    if not isinstance(res, dict):
        return _fail("backend_error", "合并返回异常")
    if not res.get("ok"):
        return _ws_error(res, "combine_failed")
    files = [{
        "name": str(f.get("name") or ""),
        "path": str(f.get("path") or ""),
        "isDir": bool(f.get("isDir")),
        "size": int(f.get("size") or 0),
    } for f in (res.get("files") or [])[:40] if isinstance(f, dict)]
    perms = [str(x) for x in (res.get("permissions") or []) if isinstance(x, str)][:12]
    missing = [str(x) for x in (res.get("missingAssets") or []) if isinstance(x, str)][:12]
    return _ok({
        "entry": str(res.get("entry") or "index.html"),
        "previewDir": os.path.basename(str(res.get("previewDir") or "").rstrip("/")),
        "previewUrl": str(res.get("previewUrl") or ""),
        "permissions": perms,
        "missingAssets": missing,
        "files": files,
        "message": str(res.get("message") or "ZIP+HTML 已合并"),
    })


def _tool_workspace_preview_report(args: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    """读取预览页自动回传的权限/运行测试报告（只读）。"""
    mod = _ws_for(ctx)
    dir_name = args.get("dir")
    if dir_name is None:
        dir_name = ""
    if not isinstance(dir_name, str):
        return _fail("invalid_argument", "dir 必须是字符串")
    dir_name = dir_name.strip()[:120]
    res = mod.preview_test_report(dir_name, str(ctx.get("session_id") or ""))
    if not isinstance(res, dict):
        return _fail("backend_error", "测试报告返回异常")
    if not res.get("ok"):
        return _ws_error(res, "preview_report_failed")
    perms = res.get("permissions") if isinstance(res.get("permissions"), dict) else {}
    perm_out = {}
    for k, v in list(perms.items())[:12]:
        if isinstance(v, dict):
            perm_out[str(k)] = {
                "status": str(v.get("status") or ""),
                "source": str(v.get("source") or ""),
                "ts": float(v.get("ts") or 0),
            }
    events = [{
        "ts": float(e.get("ts") or 0),
        "type": str(e.get("type") or ""),
        "name": str(e.get("name") or ""),
        "status": str(e.get("status") or ""),
        "message": str(e.get("message") or "")[:300],
        "source": str(e.get("source") or ""),
    } for e in (res.get("events") or [])[-20:] if isinstance(e, dict)]
    return _ok({
        "exists": bool(res.get("exists")),
        "dir": str(res.get("dir") or ""),
        "entry": str(res.get("entry") or ""),
        "verdict": str(res.get("verdict") or "idle"),
        "updatedAt": float(res.get("updatedAt") or 0),
        "permissions": perm_out,
        "denied": [str(x) for x in (res.get("denied") or []) if isinstance(x, str)][:12],
        "errors": [str(x) for x in (res.get("errors") or []) if isinstance(x, str)][:10],
        "consoleErrors": [str(x) for x in (res.get("consoleErrors") or []) if isinstance(x, str)][:10],
        "layoutIssues": res.get("layoutIssues") if isinstance(res.get("layoutIssues"), list) else [],
        "missingAssets": [str(x) for x in (res.get("missingAssets") or []) if isinstance(x, str)][:12],
        "charset": str(res.get("charset") or ""),
        "device": res.get("device") if isinstance(res.get("device"), dict) else {},
        "counts": res.get("counts") if isinstance(res.get("counts"), dict) else {},
        "events": events,
    })


def latest_preview_summary(session_id: str = "") -> Optional[Dict[str, Any]]:
    """给 AI 对话注入用的预览测试摘要（无报告/已忽略/源文件已删返回 None）。"""
    try:
        lock = _ws_lock()
        if lock is not None:
            with lock:
                return _latest_preview_summary_unlocked(session_id)
        return _latest_preview_summary_unlocked(session_id)
    except Exception:  # noqa: BLE001
        return None


def _latest_preview_summary_unlocked(session_id: str) -> Optional[Dict[str, Any]]:
    mod = _ws_for({"session_id": session_id or "default"})
    fn = getattr(mod, "latest_preview_summary", None)
    if not callable(fn):
        return None
    res = fn(session_id or "default")
    return res if isinstance(res, dict) else None


def deleted_events_for(session_id: str = "") -> List[Dict[str, Any]]:
    """会话内最近从工作区删除的文件事件（供对话注入「已删除」提示）。"""
    try:
        lock = _ws_lock()
        if lock is not None:
            with lock:
                return _deleted_events_unlocked(session_id)
        return _deleted_events_unlocked(session_id)
    except Exception:  # noqa: BLE001
        return []


def _deleted_events_unlocked(session_id: str) -> List[Dict[str, Any]]:
    mod = _ws_for({"session_id": session_id or "default"})
    fn = getattr(mod, "deleted_events_for", None)
    if not callable(fn):
        return []
    res = fn(session_id or "default")
    return [e for e in res if isinstance(e, dict)] if isinstance(res, list) else []


def _tool_workspace_pack(args: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    mod = _ws_for(ctx)
    name = args.get("name")
    if name is None:
        name = ""
    if not isinstance(name, str):
        return _fail("invalid_argument", "name 必须是字符串")
    name = name.strip()
    if len(name) > 120:
        return _fail("invalid_argument", "name 过长（上限 120 字符）")
    if "/" in name or "\\" in name or ".." in name or "\x00" in name:
        return _fail("path_invalid", "name 不能包含路径分隔符或 ..")
    res = mod.pack_work(name)
    if not isinstance(res, dict):
        return _fail("backend_error", "打包返回异常")
    if not res.get("ok"):
        return _ws_error(res, "pack_failed")
    rel = str(res.get("rel") or "")
    return _ok({
        "rel": rel,
        "size": int(res.get("size") or 0),
        "message": "已打包到 work/%s" % rel,
    })


def _tool_workspace_restore(args: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    mod = _ws_for(ctx)
    rel, err = _norm_rel(args.get("rel"))
    if err:
        return _fail("path_invalid", err)
    dest, err = _dest_arg(args, None, ("work", "inbox"), required=True)
    if err:
        return _fail("invalid_argument", err)
    raw_ver = args.get("version")
    version = ""
    if raw_ver is not None:
        if isinstance(raw_ver, bool) or not isinstance(raw_ver, (str, int, float)):
            return _fail("invalid_argument", "version 必须是字符串")
        if isinstance(raw_ver, float) and int(raw_ver) != raw_ver:
            return _fail("invalid_argument", "version 不合法")
        version = str(raw_ver).strip()
        if len(version) > 64 or "/" in version or "\\" in version or ".." in version:
            return _fail("invalid_argument", "version 不合法")
    res = mod.restore_text(rel, version or None, dest)
    if not isinstance(res, dict):
        return _fail("backend_error", "恢复返回异常")
    if not res.get("ok"):
        return _ws_error(res, "restore_failed")
    return _ok({
        "rel": str(res.get("rel") or rel),
        "dest": dest,
        "version": str(res.get("version") or ""),
        "size": int(res.get("size") or 0),
        "message": str(res.get("message") or "已恢复到历史版本"),
    })


def _apk_preflight_info(mod: Any, plugin_id: str, token: str) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """APK 构建前预检：调插件 preflight 拿 toolchain_missing；返回 (预检结果, 失败结果)。"""
    try:
        res = mod.ai_invoke(plugin_id, APK_BUILDER_PLUGIN + ".preflight",
                            {"input_mb": 0}, token, 30)
    except Exception as e:  # noqa: BLE001
        return None, _fail("preflight_failed", "APK 工具链预检异常：%s" % _sanitize_text(e, 120))
    if not isinstance(res, dict):
        return None, _fail("preflight_failed", "APK 工具链预检返回异常")
    if not res.get("ok"):
        ec = str(res.get("errorClass") or "")
        if ec == "not_found":
            # 插件未声明 preflight（旧版/自定义）时不阻断，按普通调用处理
            return None, None
        raw_err = res.get("error")
        msg = raw_err if isinstance(raw_err, str) else json.dumps(raw_err, ensure_ascii=False)
        return None, _fail("preflight_failed", "APK 工具链预检失败：%s" % _sanitize_text(msg, 200))
    result = res.get("result") if isinstance(res.get("result"), dict) else {}
    return result, None


def _archive_apk(ctx: Dict[str, Any], result: Any) -> Optional[Dict[str, Any]]:
    """把插件私有目录里生成的 APK 归档到会话 work，返回 artifact 描述（相对路径 + 大小）。"""
    if not isinstance(result, dict):
        return None
    apk = result.get("apk")
    if not isinstance(apk, str) or not apk.strip():
        return None
    src = Path(apk)
    if not src.is_file():
        return None
    try:
        mod = _ws_for(ctx)
        work = Path(getattr(mod, "WORK"))
    except Exception:  # noqa: BLE001
        return None
    try:
        work.mkdir(parents=True, exist_ok=True)
        base = os.path.basename(str(src.name) or "app.apk")
        base = re.sub(r"[^A-Za-z0-9_.\-\u4e00-\u9fff]+", "_", base).strip("._") or "app.apk"
        if not base.lower().endswith(".apk"):
            base = base + ".apk"
        if len(base) > 120:
            base = base[:116] + ".apk"
        root = work.resolve()
        dest = (root / base).resolve()
        if not str(dest).startswith(str(root) + os.sep):
            return None
        if dest.exists():
            try:
                same_size = dest.stat().st_size == src.stat().st_size
            except OSError:
                same_size = False
            if not same_size:
                stem, ext = os.path.splitext(base)
                for i in range(2, 50):
                    cand = (root / ("%s-%d%s" % (stem, i, ext))).resolve()
                    if not cand.exists():
                        dest = cand
                        break
        shutil.copyfile(str(src), str(dest))
        size = int(dest.stat().st_size)
        return {"kind": "apk", "name": dest.name, "rel": dest.name,
                "dest": "work", "size": size}
    except Exception:  # noqa: BLE001
        return None


def _tool_plugin_invoke(args: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    plugin_id = args.get("pluginId")
    tool = args.get("tool")
    params = args.get("params")
    if not isinstance(plugin_id, str) or not _PLUGIN_ID_RE.match(plugin_id.strip()):
        return _fail("invalid_argument", "pluginId 不合法")
    if not isinstance(tool, str) or not tool.strip():
        return _fail("invalid_argument", "缺少 tool 参数")
    tool = tool.strip()
    if len(tool) > 80:
        return _fail("invalid_argument", "tool 名称过长（上限 80 字符）")
    if params is None:
        params = {}
    if not isinstance(params, dict):
        return _fail("invalid_argument", "params 必须是对象")
    try:
        params_json = json.dumps(params, ensure_ascii=False)
    except (TypeError, ValueError):
        return _fail("invalid_argument", "params 无法序列化为 JSON")
    if len(params_json.encode("utf-8", "replace")) > MAX_PLUGIN_PARAMS_BYTES:
        return _fail("too_large", "params 过大（上限 %d 字节）" % MAX_PLUGIN_PARAMS_BYTES)
    plugin_id = plugin_id.strip()
    is_apk_builder = plugin_id == APK_BUILDER_PLUGIN
    is_apk_build = is_apk_builder and (tool == "build" or tool.endswith(".build"))
    default_timeout = APK_BUILD_DEFAULT_TIMEOUT if is_apk_build else DEFAULT_PLUGIN_TIMEOUT
    timeout, err = _int_arg(args, "timeout", default_timeout, 5, MAX_PLUGIN_TIMEOUT)
    if err:
        return _fail("invalid_argument", err)

    try:
        mod = _plugin_module()
    except Exception as e:  # noqa: BLE001
        return _fail("unavailable", "插件管理器不可用：%s" % _sanitize_text(e, 120))

    # 调用前检查插件状态：仅 green 可调
    try:
        info = mod.get_plugin(plugin_id)
    except Exception as e:  # noqa: BLE001
        return _fail("unavailable", "插件状态查询失败：%s" % _sanitize_text(e, 120))
    if not isinstance(info, dict) or not info.get("ok"):
        return _fail("not_found", "插件不存在：%s" % plugin_id)
    rec = info.get("record") if isinstance(info.get("record"), dict) else {}
    if rec.get("deleted"):
        return _fail("plugin_unavailable", "插件已卸载：%s" % plugin_id)
    state = str(rec.get("state") or "red")
    if state != "green":
        return _fail(
            "plugin_not_green",
            "插件 %s 当前状态为 %s，仅 green 状态可调用；请先启用/修复后再调用" % (plugin_id, state))

    token = str(
        ctx.get("session_token")
        or os.environ.get("HUSK_LINREN_TOKEN")
        or os.environ.get("LINREN_TOKEN")
        or "")

    # C-1：APK 构建前先 preflight，缺工具链直接返回清单，不硬 build
    if is_apk_build:
        pre, pfail = _apk_preflight_info(mod, plugin_id, token)
        if pfail is not None:
            return pfail
        if isinstance(pre, dict):
            raw_missing = pre.get("toolchain_missing")
            missing = [str(x)[:80] for x in raw_missing][:12] if isinstance(raw_missing, list) else []
            raw_warn = pre.get("toolchain_warnings")
            warnings = [str(x)[:200] for x in raw_warn][:8] if isinstance(raw_warn, list) else []
            if missing:
                return _fail(
                    "toolchain_missing",
                    "APK 构建工具链缺少：%s；请先补齐后再构建（不要硬 build）。" % "、".join(missing),
                    data={
                        "pluginId": plugin_id,
                        "tool": tool,
                        "toolchainMissing": missing,
                        "toolchainWarnings": warnings,
                        "setup": {
                            "script": "extensions/apk_builder/toolchain/toolchain_setup.sh",
                            "autoInstalls": "openjdk、ecj.jar 与 d8(r8.jar)",
                            "manualRequired": [
                                "aapt2（arm64 可执行文件，放入 ~/.linren/toolchain/bin/）",
                                "android.jar（放入 ~/.linren/toolchain/）",
                            ],
                            "trigger": "由用户在终端手动执行，或经用户确认后通过 exec 运行该脚本",
                            "note": "脚本不会自动配齐 aapt2 与 android.jar，需手动放置到位后再调用 build。",
                        },
                    })

    try:
        res = mod.ai_invoke(plugin_id, tool, params, token, timeout)
    except Exception as e:  # noqa: BLE001
        return _fail("plugin_failed", "插件调用异常：%s" % _sanitize_text(e, 160))
    if not isinstance(res, dict):
        return _fail("plugin_failed", "插件返回异常")
    if not res.get("ok"):
        ec = str(res.get("errorClass") or "plugin_failed")
        if ec == "timeout":
            return _fail(
                "timeout",
                "插件执行超时（%ss 上限），任务已停止；可重试或缩短构建内容。" % timeout,
                data={"pluginId": plugin_id, "tool": tool, "timeout": timeout})
        raw_err = res.get("error")
        msg = raw_err if isinstance(raw_err, str) else json.dumps(raw_err, ensure_ascii=False)
        data = {"pluginId": plugin_id, "tool": tool}
        if res.get("exitCode") is not None:
            data["exitCode"] = res.get("exitCode")
        if res.get("stderr"):
            data["stderr"] = _sanitize_text(res.get("stderr"), 300)
        return _fail(ec, _sanitize_text(msg, 300), data=data)

    result_val = res.get("result")
    data = {
        "pluginId": plugin_id,
        "tool": tool,
        "exitCode": int(res.get("exitCode") or 0),
        "stdout": _sanitize_text(res.get("stdout"), 1200),
        "stderr": _sanitize_text(res.get("stderr"), 300),
    }
    artifact = _archive_apk(ctx, result_val) if is_apk_build else None
    if result_val is not None:
        clean_result = result_val
        if isinstance(clean_result, dict):
            clean_result = dict(clean_result)
            if "apk" in clean_result:
                # 不向模型暴露插件私有目录绝对路径，只给归档后的相对路径
                clean_result["apk"] = (artifact or {}).get("rel") or os.path.basename(
                    str(clean_result.get("apk") or ""))
        data["result"] = _compact_obj(_scrub_paths(clean_result), 1200)
    if artifact:
        data["artifact"] = artifact
    return _ok(data)


def _tool_device_info(args: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    """按需返回宿主手机/WebView 屏幕参数（AI 需要写移动端布局时自己调用，不再每轮强塞）。"""
    info = ctx.get("host_screen") if isinstance(ctx.get("host_screen"), dict) else {}
    try:
        w = int(info.get("widthDp") or 0)
        h = int(info.get("heightDp") or 0)
        dpi = int(info.get("densityDpi") or 0)
        sdk = int(info.get("androidSdk") or 0)
    except (TypeError, ValueError):
        w = h = dpi = sdk = 0
    if w <= 0 or h <= 0:
        return _fail("unavailable", "未获取到宿主屏幕参数（非原生客户端或未上报）")
    data: Dict[str, Any] = {
        "widthDp": w, "heightDp": h,
        "densityDpi": dpi,
        "scale": round(dpi / 160.0, 2) if dpi else 0,
        "androidSdk": sdk,
        "kind": str(info.get("kind") or "android-webview"),
        "viewportNote": "页面运行在 LinRen 应用内 WebView（顶部工具栏+底部系统导航），可用视口通常小于整屏；按此宽度做响应式布局，控件完整可见、点击区≥40px，禁止桌面固定像素/绝对定位堆叠/100vh 整屏假设。",
    }
    return _ok(data)


def _tool_runtime_status(args: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    fn = ctx.get("status_fn")
    if not callable(fn):
        return _fail("unavailable", "运行时状态接口不可用")
    try:
        res = fn()
    except Exception as e:  # noqa: BLE001
        return _fail("backend_error", "运行时状态获取失败：%s" % _sanitize_text(e, 160))
    if not isinstance(res, dict):
        return _fail("backend_error", "运行时状态返回异常")
    security = res.get("security") if isinstance(res.get("security"), dict) else {}
    data = {
        "ok": True,
        "backend": res.get("backend"),
        "version": res.get("version"),
        "device": res.get("device"),
        "runtime": res.get("runtime"),
        "security": {k: security.get(k) for k in (
            "tokenRequired", "devMode", "originCheck", "confirmOnDanger",
            "maxCommands", "maxOutput")},
        "timeoutPolicy": res.get("timeoutPolicy"),
        "checkpointPolicy": res.get("checkpointPolicy"),
    }
    return _ok(data)


def _tool_system_recover(args: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    fn = ctx.get("recover_fn")
    if not callable(fn):
        return _fail("unavailable", "系统恢复接口不可用")
    try:
        out = fn()
    except Exception as e:  # noqa: BLE001
        return _fail("backend_error", "系统恢复执行失败：%s" % _sanitize_text(e, 160))
    code = 200
    if isinstance(out, tuple) and len(out) == 2:
        obj, code = out[0], out[1]
    else:
        obj = out
    if not isinstance(obj, dict):
        return _fail("backend_error", "系统恢复返回异常")
    steps: List[Dict[str, Any]] = []
    for s in (obj.get("steps") or [])[:12]:
        if not isinstance(s, dict):
            continue
        steps.append({
            "command": str(s.get("command") or "")[:200],
            "exitCode": s.get("exitCode"),
            "stdout": _sanitize_text(s.get("stdout"), 300),
            "stderr": _sanitize_text(s.get("stderr"), 300),
        })
    diag = obj.get("diagnosis") if isinstance(obj.get("diagnosis"), dict) else {}
    data = {
        "steps": steps,
        "diagnosis": {
            "verdict": diag.get("verdict"),
            "dpkgAudit": _sanitize_text(diag.get("dpkgAudit"), 400),
        },
    }
    if obj.get("ok"):
        return _ok(data)
    msg = _sanitize_text(obj.get("error") or "系统恢复未完成", 300)
    return _fail("apt_locked" if int(code or 200) == 409 else "recover_failed", msg, data=data)


def _tool_search(args: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    query = args.get("query")
    if not isinstance(query, str) or not query.strip():
        return _fail("invalid_argument", "缺少 query 参数")
    query = query.strip()
    if len(query) > MAX_SEARCH_QUERY:
        return _fail("invalid_argument", "query 过长（上限 %d 字符）" % MAX_SEARCH_QUERY)
    limit, err = _int_arg(args, "limit", 5, 1, MAX_SEARCH_LIMIT)
    if err:
        return _fail("invalid_argument", err)
    try:
        mod = _ws_for(ctx)
    except Exception as e:  # noqa: BLE001
        return _fail("unavailable", "检索模块不可用：%s" % _sanitize_text(e, 120))
    res = mod.web_search(query, limit)
    if not isinstance(res, dict):
        return _fail("search_failed", "检索返回异常")
    if not res.get("ok"):
        return _fail(res.get("errorClass") or "search_failed",
                     _sanitize_text(res.get("error") or "检索失败", 300),
                     data={"results": []})
    results: List[Dict[str, str]] = []
    for item in (res.get("results") or [])[:limit]:
        if not isinstance(item, dict):
            continue
        results.append({
            "title": _clean_text(item.get("title") or "", 160),
            "snippet": _clean_text(item.get("snippet") or "", 300),
            "url": _clean_text(item.get("url") or "", 400),
        })
    return _ok({
        "query": query,
        "results": results,
        "count": len(results),
        "provider": str(res.get("provider") or ""),
        "dualChannel": bool(res.get("dualChannel")),
    })


def _github_host_allowed(host: str) -> bool:
    h = (host or "").lower().strip(".")
    if h == "github.com" or h.endswith(".github.com"):
        return True
    if h == "githubusercontent.com" or h.endswith(".githubusercontent.com"):
        return True
    if h == "github.io" or h.endswith(".github.io"):
        return True
    if h == "ghproxy.com" or h.endswith(".ghproxy.com"):
        return True
    return False


def _tool_github(args: Dict[str, Any], ctx: Dict[str, Any]) -> Dict[str, Any]:
    url = args.get("url")
    if not isinstance(url, str) or not url.strip():
        return _fail("invalid_argument", "缺少 url 参数")
    url = url.strip()
    if len(url) > MAX_GITHUB_URL:
        return _fail("invalid_argument", "url 过长（上限 %d 字符）" % MAX_GITHUB_URL)
    parsed = urlparse(url)
    if parsed.scheme not in ("http", "https") or not parsed.hostname:
        return _fail("invalid_argument", "url 必须是 http(s) 链接")
    if not _github_host_allowed(parsed.hostname):
        return _fail("invalid_argument", "url 仅支持 GitHub 链接（github.com / raw.githubusercontent.com 等）")
    try:
        mod = _ws_for(ctx)
    except Exception as e:  # noqa: BLE001
        return _fail("unavailable", "GitHub 模块不可用：%s" % _sanitize_text(e, 120))
    res = mod.github_fetch(url)
    if not isinstance(res, dict):
        return _fail("github_failed", "GitHub 返回异常")
    if not res.get("ok"):
        return _fail(res.get("errorClass") or "github_failed",
                     _sanitize_text(res.get("error") or "GitHub 拉取失败", 300))
    content = str(res.get("content") or "")
    truncated = len(content) > MAX_GITHUB_CHARS
    return _ok({
        "url": str(res.get("url") or url),
        "size": int(res.get("size") or len(content)),
        "content": content[:MAX_GITHUB_CHARS],
        "truncated": truncated,
        "dualChannel": bool(res.get("dualChannel")),
    })


def validate(name: str, args: Any = None) -> Optional[Dict[str, str]]:
    """审批前参数预检（不产生副作用）：非法参数直接回结构化错误，不挂审批、不落盘大参数。"""
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return {"code": "invalid_argument", "message": "工具参数必须是 JSON 对象"}
    if name == "workspace.save":
        _rel, err = _norm_rel(args.get("rel"))
        if err:
            return {"code": "path_invalid", "message": err}
        content = args.get("content")
        if not isinstance(content, str):
            return {"code": "invalid_argument", "message": "content 必须是字符串"}
        size = len(content.encode("utf-8", "replace"))
        if size > MAX_SAVE_BYTES:
            return {"code": "too_large",
                    "message": "content 过长（%d 字节，上限 %d 字节）" % (size, MAX_SAVE_BYTES)}
        _dest, err = _dest_arg(args, None, ("work", "inbox"), required=True)
        if err:
            return {"code": "invalid_argument", "message": err}
    elif name == "system.recover":
        return None
    return None


_HANDLERS = {
    "workspace.list": _tool_workspace_list,
    "workspace.read": _tool_workspace_read,
    "workspace.save": _tool_workspace_save,
    "workspace.preview_html": _tool_workspace_preview_html,
    "workspace.combine": _tool_workspace_combine,
    "workspace.preview_report": _tool_workspace_preview_report,
    "workspace.pack": _tool_workspace_pack,
    "workspace.restore": _tool_workspace_restore,
    "plugin.invoke": _tool_plugin_invoke,
    "runtime.status": _tool_runtime_status,
    "device.info": _tool_device_info,
    "system.recover": _tool_system_recover,
    "search": _tool_search,
    "github": _tool_github,
}


def dispatch(name: str, args: Any = None, context: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """按工具名路由；参数/后端错误统一转结构化结果，不抛异常。"""
    tool_name = str(name or "").strip()
    handler = _HANDLERS.get(tool_name)
    if handler is None:
        return _fail("unknown_tool", "未知工具：%s" % tool_name)
    if args is None:
        args = {}
    if not isinstance(args, dict):
        return _fail("invalid_argument", "工具参数必须是 JSON 对象")
    ctx = context if isinstance(context, dict) else {}
    lock = _ws_lock()
    try:
        if lock is not None:
            with lock:
                return handler(args, ctx)
        return handler(args, ctx)
    except Exception as e:  # noqa: BLE001
        return _fail("internal", "工具执行异常：%s" % _sanitize_text(e, 200))
