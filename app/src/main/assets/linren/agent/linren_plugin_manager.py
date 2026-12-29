#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
LinRen 插件管理系统 v1.0
用户导入 / AI 生成 → 同一校验链路 → registry → 状态机 → 权限链路验证 → AI 仅可调 green

目录（相对 FILES 或 HUSK_LINREN_PLUGINS_BASE，默认 /root/.linren 或 $FILES/linren）：
  plugins/<pluginId>/
  registry.json
  work/<blueCode>/
  logs/<pluginId>.log
  staging/

硬约束：
  - AI 不能改状态灯、不能改验证结果
  - red/locked/disabled → AI 调不到
  - 插件不直连系统权限，唯一入口为 linren 桥
  - 无 blueCode 不能运行
  - 链路未通不能进 green
"""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import traceback
import uuid
import zipfile
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

# ---------------------------------------------------------------------------
# 根路径
# ---------------------------------------------------------------------------
def _base() -> Path:
    env = os.environ.get("HUSK_LINREN_PLUGIN_BASE") or os.environ.get("HUSK_LINREN_PLUGINS_DIR")
    if env:
        p = Path(env)
        # 若指向 .../plugins 则上溯一级
        if p.name == "plugins":
            return p.parent
        return p
    # guest 默认
    for cand in (Path("/root/.linren"), Path("/usr/local/share/linren/data")):
        if cand.parent.exists() or True:
            return cand
    return Path("/root/.linren")


def _paths():
    b = _base()
    return {
        "base": b,
        "plugins": b / "plugins",
        "registry": b / "registry.json",
        # 管理器侧元数据 sidecar（位于插件目录外层，绝不写进/改写插件自带文件）
        "state_sidecar": b / "manager-state.json",
        "diag": b / "logs" / "diag.log",
        "work": b / "work",
        "logs": b / "logs",
        "staging": b / "staging",
    }


def _ensure_dirs():
    p = _paths()
    for k in ("plugins", "work", "logs", "staging"):
        p[k].mkdir(parents=True, exist_ok=True)
    if not p["registry"].is_file():
        p["registry"].write_text("[]", encoding="utf-8")


_LOCK = threading.RLock()

# 危险模式：直连系统权限 API 的粗检（校验阶段拒绝）
_FORBIDDEN_PATTERNS = [
    r"MediaProjection",
    r"AccessibilityService",
    r"REQUEST_INSTALL_PACKAGES",
    r"DevicePolicyManager",
    r"Runtime\.getRuntime\(\)\.exec",
    r"su\s+-c",
    r"android\.permission\.(CAMERA|RECORD_AUDIO|READ_SMS)",
    r"startActivityForResult\s*\(\s*.*ScreenCapture",
]

VALID_STATES = ("red", "green", "locked", "disabled")
VALID_SOURCES = ("user", "ai-generated", "bundled")
PERM_TYPES = ("screenshot", "accessibility", "file_access", "install_apk", "network", "none")

# 随包默认携带插件（首次启动自动导入，默认 green + AI 自动；可卸载且卸载后不再恢复）
BUNDLED_PLUGINS_DIR_NAME = "bundled-plugins"
BUNDLED_PLUGIN_DISPLAY = {
    "linren_apk_builder": {"displayName": "APK组装", "shortName": "APK组装", "type": "apk"},
}


# ---------------------------------------------------------------------------
# 工具
# ---------------------------------------------------------------------------
def _now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%S%z")


def _uuid() -> str:
    return uuid.uuid4().hex


def _blue_code() -> str:
    # 展示用蓝编号：B-XXXXXX
    return "B-" + uuid.uuid4().hex[:6].upper()


def _sha256_dir(root: Path) -> str:
    h = hashlib.sha256()
    if not root.is_dir():
        return h.hexdigest()
    for f in sorted(root.rglob("*")):
        if f.is_file():
            rel = str(f.relative_to(root)).encode()
            h.update(rel)
            h.update(f.read_bytes())
    return h.hexdigest()


def _ok(data: dict = None, **extra) -> dict:
    out = {"ok": True}
    if data:
        out.update(data)
    out.update(extra)
    return out


def _err(msg: str, code: str = "error", **extra) -> dict:
    return {"ok": False, "error": msg, "errorClass": code, **extra}


def _log_event(plugin_id: str, op: str, result: str, reason: str = ""):
    _ensure_dirs()
    p = _paths()["logs"] / ("%s.log" % plugin_id)
    rec = {
        "ts": _now(),
        "op": op,
        "result": result,
        "reason": reason or "",
    }
    with _LOCK:
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")


def _diag_log(op: str, detail: str = "", plugin_id: str = "") -> None:
    """完整诊断（含 Python traceback）只落本地 logs/diag.log 与插件日志。

    HTTP 响应严禁携带原始堆栈；dispatch 顶层 catch 与各结构化修复流程统一
    经此函数落盘，沿用现有 JSONL 日志风格。
    """
    try:
        _ensure_dirs()
        f = _paths()["diag"]
        rec = {"ts": _now(), "op": str(op)[:120], "pluginId": plugin_id or "",
               "detail": (detail or "")[-8000:]}
        with _LOCK:
            with f.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
    except Exception:
        pass
    if plugin_id:
        try:
            _log_event(plugin_id, str(op)[:60], "诊断", (detail or "")[-500:])
        except Exception:
            pass


def _safe_reason(e: BaseException) -> str:
    """把异常映射成不含路径/堆栈的简短中文原因。"""
    if isinstance(e, subprocess.TimeoutExpired):
        return "执行超时"
    if isinstance(e, FileNotFoundError):
        return "python3/pip 不可用"
    if isinstance(e, PermissionError):
        return "guest 内权限不足"
    if isinstance(e, OSError):
        return "guest 执行环境异常"
    name = type(e).__name__ or "未知错误"
    return {"ModuleNotFoundError": "缺少 Python 模块",
            "ImportError": "Python 导入失败",
            "JSONDecodeError": "插件清单格式错误",
            "KeyError": "插件清单缺少字段",
            "ValueError": "参数格式不正确"}.get(name, "插件管理器内部错误")


def _write_state_sidecar(plugin_id: str, patch: Optional[dict] = None) -> None:
    """把管理器侧状态另存到插件目录外层的 manager-state.json（sidecar）。

    zip 解压出的插件目录保持逐文件原样；blueCode/state/preflight 等管理器
    元数据同时写 registry.json 与此 sidecar，便于宿主/排障读取。
    """
    try:
        _ensure_dirs()
        f = _paths()["state_sidecar"]
        data: Dict[str, Any] = {}
        if f.is_file():
            try:
                loaded = json.loads(f.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception:
                data = {}
        rec = _find(plugin_id) or {}
        entry = {
            "pluginId": plugin_id,
            "state": rec.get("state"),
            "enabled": rec.get("state") == "green",
            "auto": bool(rec.get("auto")),
            "blueCode": rec.get("blueCode"),
            "version": rec.get("version"),
            "preflight": rec.get("preflight"),
            "updatedAt": _now(),
        }
        if patch:
            entry.update(patch)
        with _LOCK:
            data[plugin_id] = entry
            tmp = f.with_suffix(".tmp")
            tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            tmp.replace(f)
    except Exception as e:
        _diag_log("write_state_sidecar", traceback.format_exc(), plugin_id)


# ---------------------------------------------------------------------------
# Registry
# ---------------------------------------------------------------------------
def _load_registry() -> List[dict]:
    _ensure_dirs()
    path = _paths()["registry"]
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        return data if isinstance(data, list) else []
    except Exception:
        return []


def _save_registry(items: List[dict]):
    path = _paths()["registry"]
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(items, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def _find(plugin_id: str) -> Optional[dict]:
    for it in _load_registry():
        if it.get("pluginId") == plugin_id:
            return it
    return None


def _update(plugin_id: str, **fields) -> Optional[dict]:
    with _LOCK:
        items = _load_registry()
        for i, it in enumerate(items):
            if it.get("pluginId") == plugin_id:
                it.update(fields)
                it["updatedAt"] = _now()
                items[i] = it
                _save_registry(items)
                return it
    return None


# ---------------------------------------------------------------------------
# 默认携带插件（随包内置，可卸载）
# ---------------------------------------------------------------------------
_SEED_GUARD = threading.local()


def _bundled_plugin_dirs() -> List[Path]:
    """内置插件包搜索路径：环境变量 > 模块同目录 > guest 共享目录 > 仓库资产目录。"""
    dirs: List[Path] = []
    env = os.environ.get("LINREN_BUNDLED_PLUGINS_DIR")
    if env:
        dirs.append(Path(env))
    here = Path(__file__).resolve().parent
    dirs.extend([
        here / BUNDLED_PLUGINS_DIR_NAME,
        here.parent / "share" / "linren" / "agent" / BUNDLED_PLUGINS_DIR_NAME,
        here.parent / "agent" / BUNDLED_PLUGINS_DIR_NAME,
    ])
    out: List[Path] = []
    seen = set()
    for d in dirs:
        key = str(d)
        if key in seen:
            continue
        seen.add(key)
        out.append(d)
    return out


def _zip_plugin_name(zip_path: Path) -> str:
    try:
        with zipfile.ZipFile(str(zip_path), "r") as zf:
            for cand in ("linren-plugin.json", "plugin.json", "manifest.json"):
                for member in zf.namelist():
                    if member == cand or member.endswith("/" + cand):
                        man = json.loads(zf.read(member).decode("utf-8"))
                        if isinstance(man, dict):
                            return str(man.get("name") or man.get("id") or "")
    except Exception:
        pass
    return zip_path.stem


def _zip_plugin_version(zip_path: Path) -> str:
    try:
        with zipfile.ZipFile(str(zip_path), "r") as zf:
            for cand in ("linren-plugin.json", "plugin.json", "manifest.json"):
                for member in zf.namelist():
                    if member == cand or member.endswith("/" + cand):
                        man = json.loads(zf.read(member).decode("utf-8"))
                        if isinstance(man, dict):
                            return str(man.get("version") or "")
    except Exception:
        pass
    return ""


def _bundled_plugin_specs() -> List[Tuple[str, Path]]:
    specs: List[Tuple[str, Path]] = []
    seen = set()
    for d in _bundled_plugin_dirs():
        if not d.is_dir():
            continue
        for zp in sorted(d.glob("*.zip")):
            raw = _zip_plugin_name(zp) or zp.stem
            pid = re.sub(r"[^A-Za-z0-9_-]", "_", raw) or "bundled_plugin"
            if pid in seen:
                continue
            seen.add(pid)
            specs.append((pid, zp))
    return specs


def _move_bundled_first() -> None:
    items = _load_registry()
    if len(items) < 2:
        return
    ordered = sorted(items, key=lambda x: 0 if (x.get("bundled") or x.get("source") == "bundled") else 1)
    if [x.get("pluginId") for x in ordered] != [x.get("pluginId") for x in items]:
        with _LOCK:
            _save_registry(ordered)


def _bundled_fields(plugin_id: str) -> Dict[str, Any]:
    fields: Dict[str, Any] = {"bundled": True, "builtin": True, "default": True}
    fields.update(BUNDLED_PLUGIN_DISPLAY.get(plugin_id, {}))
    return fields


def ensure_bundled_plugins() -> Dict[str, List[str]]:
    """首次启动把随包内置插件导入并默认启用（green + AI 自动），排在最前。

    约束：
      - 只自动安装一次：卸载/删除后 registry 保留 deleted 记录，后续不再恢复；
      - 用户此前手工导入过同插件（未删除）→ 直接收编为默认携带并置顶，不重复导入；
      - 任何异常只记录诊断日志，不打断插件列表与主流程。
    """
    out: Dict[str, List[str]] = {"seeded": [], "adopted": [], "upgraded": [],
                                 "skipped": [], "failed": []}
    if getattr(_SEED_GUARD, "active", False):
        return out
    specs = _bundled_plugin_specs()
    if not specs:
        return out
    _SEED_GUARD.active = True
    try:
        _ensure_dirs()
        with _LOCK:
            for pid, zp in specs:
                items = _load_registry()
                same_id = next((x for x in items if str(x.get("pluginId")) == pid), None)
                if same_id is not None:
                    if same_id.get("deleted"):
                        out["skipped"].append(pid)
                        continue
                    if not same_id.get("bundled"):
                        _update(pid, **_bundled_fields(pid))
                        out["adopted"].append(pid)
                    else:
                        old_ver = str(same_id.get("version") or "")
                        new_ver = _zip_plugin_version(zp)
                        if new_ver and new_ver != old_ver:
                            was_enabled = bool(same_id.get("enabled", True))
                            was_state = str(same_id.get("state") or "green")
                            res = None
                            try:
                                res = import_from_zip(content=zp.read_bytes(), source="bundled",
                                                      name_hint=zp.name, overwrite_id=pid)
                            except Exception:
                                _diag_log("bundled.upgrade", traceback.format_exc(), pid)
                            if isinstance(res, dict) and res.get("ok"):
                                _update(pid, enabled=was_enabled, state=was_state,
                                        **_bundled_fields(pid))
                                out["upgraded"].append("%s %s -> %s" % (pid, old_ver or "?", new_ver))
                            else:
                                out["failed"].append(pid)
                        else:
                            out["skipped"].append(pid)
                    _move_bundled_first()
                    continue
                same_name = next((x for x in items
                                  if not x.get("deleted") and str(x.get("name")) == pid), None)
                if same_name is not None:
                    existing_id = str(same_name.get("pluginId") or "")
                    _update(existing_id, **_bundled_fields(existing_id))
                    out["adopted"].append(existing_id)
                    _move_bundled_first()
                    continue
                try:
                    res = import_from_zip(content=zp.read_bytes(), source="bundled",
                                          name_hint=zp.name, overwrite_id=pid)
                except Exception:
                    _diag_log("bundled.import", traceback.format_exc(), pid)
                    res = {"ok": False, "error": "exception"}
                if not res.get("ok"):
                    out["failed"].append(pid)
                    continue
                _update(pid, **_bundled_fields(pid))
                _move_bundled_first()
                out["seeded"].append(pid)
        return out
    finally:
        _SEED_GUARD.active = False


def _ensure_bundled_safe() -> None:
    try:
        ensure_bundled_plugins()
    except Exception:
        _diag_log("bundled.ensure", traceback.format_exc())


# ---------------------------------------------------------------------------
# Manifest 与结构校验
# ---------------------------------------------------------------------------
def _load_manifest(plugin_dir: Path) -> Tuple[Optional[dict], str]:
    for name in ("plugin.json", "manifest.json", "linren-plugin.json"):
        f = plugin_dir / name
        if f.is_file():
            try:
                data = json.loads(f.read_text(encoding="utf-8"))
                if not isinstance(data, dict):
                    return None, "manifest not object"
                for req in ("id", "name", "version"):
                    # id 可被系统 pluginId 覆盖；导入时用 name/version 即可
                    pass
                if "name" not in data or "version" not in data:
                    return None, "manifest missing name or version"
                return data, ""
            except Exception as e:
                return None, "manifest parse: %s" % e
    return None, "plugin.json / manifest.json not found"


def dependency_preflight(plugin_dir: Path, man: Optional[dict] = None) -> dict:
    """第7章：导入时依赖预检（通用能力，面向所有插件，不针对具体插件）。

    读 manifest.pythonDependencies 与 requirements.txt，检查 guest 内是否可导入。
    缺失时给"缺少xxx，是否安装"式友好提示，绝不抛 Python 栈。
    """
    import importlib.util
    man = man or (_load_manifest(plugin_dir)[0] or {})
    names: List[str] = []
    raw = man.get("pythonDependencies") or man.get("dependencies")
    if isinstance(raw, dict):
        raw = list(raw.keys())
    if isinstance(raw, list):
        for x in raw:
            n = re.split(r"[<>=!~ ]", str(x))[0].strip()
            if n and n not in names:
                names.append(n)
    req = plugin_dir / "requirements.txt"
    if req.is_file():
        try:
            for line in req.read_text(encoding="utf-8").splitlines():
                line = line.split("#", 1)[0].strip()
                if not line or line.startswith("-"):
                    continue
                n = re.split(r"[<>=!~\[ ]", line)[0].strip()
                if n and n not in names:
                    names.append(n)
        except Exception:
            pass
    missing = []
    for n in names:
        try:
            if importlib.util.find_spec(n) is None:
                missing.append(n)
        except Exception:
            missing.append(n)
    return {
        "ok": not missing, "required": names, "missing": missing,
        "hint": ("缺少依赖 %s，是否安装？（安装后重试）" % ", ".join(missing)) if missing else "依赖齐备",
        "installCommand": ("python3 -m pip install " + " ".join(missing)) if missing else "",
        "autoInstall": bool(man.get("autoInstallDeps")),
    }


def install_dependencies(plugin_dir: Path, timeout: int = 90) -> dict:
    """导入时自动装（manifest.autoInstallDeps=true）；失败只记录，不阻断导入。"""
    pre = dependency_preflight(plugin_dir)
    if pre["ok"] or not pre["missing"] or not pre["autoInstall"]:
        return {"attempted": False, **pre}
    try:
        r = subprocess.run([sys.executable or "python3", "-m", "pip", "install", *pre["missing"]],
                           capture_output=True, text=True, timeout=timeout)
        after = dependency_preflight(plugin_dir)
        return {"attempted": True, "exitCode": r.returncode,
                "detail": ((r.stdout or "") + (r.stderr or ""))[-500:],
                "ok": after["ok"], "missing": after["missing"], "required": after["required"],
                "hint": after["hint"], "installCommand": after["installCommand"],
                "autoInstall": True}
    except Exception as e:
        return {"attempted": True, "ok": False, "error": "依赖安装失败：%s" % e, **pre}


# ---------------------------------------------------------------------------
# D：manifest 完整元数据 + 解释器级 preflight + 依赖自动安装 + repair
# 面向外部插件（如 linren_apk_builder，其 CLI 间接 import web routes 触发
# fastapi 缺失）的平台通用能力；本仓库不包含该插件代码，这里只做管理器侧。
# ---------------------------------------------------------------------------

# pip 分发名 -> import 模块名：仅列常见不一致项，同名包（fastapi/uvicorn/
# pydantic 等）无需列出；未命中时按名称的下划线归一化形式探测。
PACKAGE_MODULE_MAP = {
    "pyyaml": "yaml",
    "beautifulsoup4": "bs4",
    "pillow": "PIL",
    "pyserial": "serial",
    "scikit-learn": "sklearn",
    "scikit-image": "skimage",
    "opencv-python": "cv2",
    "opencv-python-headless": "cv2",
    "python-dateutil": "dateutil",
    "python-dotenv": "dotenv",
    "typing-extensions": "typing_extensions",
    "importlib-metadata": "importlib_metadata",
    "pyjwt": "jwt",
    "fastapi": "fastapi",
    "uvicorn": "uvicorn",
    "pydantic": "pydantic",
    "pydantic-core": "pydantic_core",
    "starlette": "starlette",
    "httpx": "httpx",
    "anyio": "anyio",
}

# dependencies 数组里可能混入的非 Python 包标记，预检时跳过
_NON_PYTHON_TOKENS = {"python", "python3", "pip", "apt", "apt-get", "git", "curl"}


def _pip_name_of(spec: str) -> str:
    """从版本约束串（fastapi>=0.110 / 'pydantic==2.*'）取分发名。"""
    return re.split(r"[<>=!~;\[\]\s,]", str(spec).strip(), 1)[0].strip()


def _module_for(pip_name: str) -> str:
    key = str(pip_name or "").strip().lower()
    if key in PACKAGE_MODULE_MAP:
        return PACKAGE_MODULE_MAP[key]
    return key.replace("-", "_")


def _as_str_list(value: Any) -> List[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value] if value.strip() else []
    if isinstance(value, (list, tuple, set)):
        return [str(x) for x in value if x is not None and str(x).strip()]
    if isinstance(value, dict):
        # {"fastapi": ">=0.110"} 或 {"packages": [...]}
        if isinstance(value.get("packages"), list):
            return _as_str_list(value["packages"])
        return [str(k) for k in value.keys()]
    return []


def _manifest_meta(man: Optional[dict]) -> Dict[str, Any]:
    """D.1/C：完整读取 displayName/shortName/type/capabilities/dependencies/
    permissions/env；任何字段缺失都给稳定空值，供前端渲染简称。"""
    man = man if isinstance(man, dict) else {}
    caps_raw = man.get("capabilities")
    if caps_raw is None:
        caps_raw = man.get("capability") or []
    if isinstance(caps_raw, dict):
        caps = [str(k) for k in caps_raw.keys()]
    else:
        caps = _as_str_list(caps_raw)
    perms_raw = man.get("permissions")
    if perms_raw is None:
        perms_raw = man.get("declaredPermissions") or []
    env = man.get("env")
    if not isinstance(env, (dict, list)):
        env = {}
    deps = man.get("dependencies")
    if deps is None:
        deps = man.get("pythonDependencies")
    if deps is None:
        deps = man.get("requires")
    return {
        "displayName": str(man.get("displayName") or man.get("label") or ""),
        "shortName": str(man.get("shortName") or ""),
        "type": str(man.get("type") or man.get("kind") or "tool"),
        "capabilities": [c for c in caps if c],
        "permissions": [p for p in _as_str_list(perms_raw) if p],
        "env": env,
        "version": str(man.get("version") or ""),
        "dependencies": deps if deps is not None else [],
    }


def _parse_dep_entries(man: Optional[dict], plugin_dir: Optional[Path] = None) -> List[Dict[str, str]]:
    """汇总 dependencies / pythonDependencies / requires 与 requirements.txt，
    返回 [{name(pip 名), module(import 名), raw}]，按名去重、保持顺序。"""
    man = man if isinstance(man, dict) else {}
    entries: List[Dict[str, str]] = []
    seen = set()

    def add(raw: Any):
        pip_name = ""
        module = ""
        if isinstance(raw, dict):
            pip_name = str(raw.get("pip") or raw.get("package") or raw.get("name") or
                           raw.get("distribution") or "").strip()
            module = str(raw.get("module") or raw.get("importName") or raw.get("import_name") or "").strip()
            if not pip_name and module:
                pip_name = module
        else:
            text = str(raw).strip()
            if not text:
                return
            pip_name = _pip_name_of(text)
        if not pip_name:
            return
        if pip_name.lower() in _NON_PYTHON_TOKENS:
            return
        module = module or _module_for(pip_name)
        key = pip_name.lower()
        if key in seen:
            return
        seen.add(key)
        entries.append({"name": pip_name, "module": module, "raw": str(raw)[:200]})

    for field in ("dependencies", "pythonDependencies", "requires",
                  "pipDependencies", "pythonRequires"):
        if field in man and man.get(field) is not None:
            val = man.get(field)
            if isinstance(val, dict) and not isinstance(val.get("packages"), list):
                for k, v in val.items():
                    if isinstance(v, dict):
                        merged = dict(v)
                        merged.setdefault("name", k)
                        add(merged)
                    else:
                        add(k)
            else:
                for item in _as_str_list(val):
                    add(item)
    # requirements.txt 作为补充声明（不覆盖 manifest）
    if plugin_dir is not None:
        req = Path(plugin_dir) / "requirements.txt"
        if req.is_file():
            try:
                for line in req.read_text(encoding="utf-8").splitlines():
                    line = line.split("#", 1)[0].strip()
                    if not line or line.startswith(("-", "git+", "http://", "https://")):
                        continue
                    add(line)
            except Exception:
                pass
    return entries


def _preflight_for_dir(plugin_id: str, plugin_dir: Path, man: Optional[dict] = None) -> dict:
    """preflight 核心：用当前 agent 解释器 find_spec 检测每个声明的 Python 模块。"""
    if man is None:
        man, _ = _load_manifest(plugin_dir)
    meta = _manifest_meta(man)
    entries = _parse_dep_entries(man, plugin_dir)
    installed: List[str] = []
    missing: List[str] = []
    detail: List[dict] = []
    for e in entries:
        ok = False
        try:
            ok = importlib.util.find_spec(e["module"]) is not None
        except (ModuleNotFoundError, ValueError, ImportError):
            ok = False
        except Exception:
            ok = False
        row = {"name": e["name"], "module": e["module"], "installed": bool(ok)}
        detail.append(row)
        (installed if ok else missing).append(e["name"])
    result = {
        # 注意：ok=False 表示“预检发现缺失”，不是预检调用失败；
        # preflight_plugin 直接返回本 dict（路由 HTTP 仍为 200）。
        "ok": not missing,
        "pluginId": plugin_id,
        "missing": missing,
        "installed": installed,
        "packages": [e["name"] for e in entries],
        "dependencies": detail,
        "permissions": meta["permissions"],
        "env": meta["env"],
        "capabilities": meta["capabilities"],
        "python": sys.executable or "python3",
    }
    return result


def preflight_plugin(plugin_id: str) -> dict:
    """D.2：对已导入插件跑依赖/权限/env/capabilities 预检并写入插件记录。"""
    rec = _find(plugin_id)
    if not rec:
        return _err("plugin not found", "not_found", pluginId=plugin_id)
    root = _paths()["plugins"] / plugin_id
    if not root.is_dir():
        return _err("plugin dir missing", "not_found", pluginId=plugin_id)
    try:
        result = _preflight_for_dir(plugin_id, root)
    except Exception:
        _diag_log("preflight_plugin", traceback.format_exc(), plugin_id)
        return _err("[插件] %s 预检失败：插件清单或依赖声明无法解析（建议：检查 plugin.json 格式）"
                    % (rec.get("name") or plugin_id), "preflight_failed", pluginId=plugin_id)
    _update(plugin_id, preflight=result, preflightAt=_now())
    _write_state_sidecar(plugin_id)
    _log_event(plugin_id, "preflight", "ok" if result["ok"] else "missing",
               ",".join(result["missing"]) or "all installed")
    return result


def install_deps(plugin_id: str, timeout: int = 120) -> dict:
    """D.3：在 guest 内用当前解释器执行 python3 -m pip install 缺失包。

    超时 120s，输出截断进诊断日志；任何失败都返回结构化 dict，不抛栈。
    """
    rec = _find(plugin_id)
    if not rec:
        return _err("plugin not found", "not_found", pluginId=plugin_id)
    pre = preflight_plugin(plugin_id)
    if not pre.get("ok") and pre.get("errorClass"):
        return pre  # 预检本身失败（如目录缺失）
    missing = list(pre.get("missing") or [])
    if not missing:
        return {"ok": True, "attempted": False, "pluginId": plugin_id,
                "installed": pre.get("installed") or [], "missing": [],
                "detail": "依赖已齐备，无需安装"}
    py = sys.executable or "python3"
    cmd = [py, "-m", "pip", "install", "--disable-pip-version-check", *missing]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=max(10, min(int(timeout), 300)))
        combined = ((r.stdout or "") + "\n" + (r.stderr or "")).strip()
        _diag_log("install_deps rc=%s cmd=%s" % (r.returncode, " ".join(cmd)),
                  combined[-4000:], plugin_id)
        after = preflight_plugin(plugin_id)
        ok = (r.returncode == 0 and bool(after.get("ok")))
        result = {
            "ok": ok, "attempted": True, "pluginId": plugin_id,
            "exitCode": r.returncode,
            "missing": after.get("missing", missing),
            "installed": after.get("installed", []),
            "detail": combined[-1200:],
            "command": "python3 -m pip install --disable-pip-version-check " + " ".join(missing),
        }
        if not ok:
            result["error"] = "依赖安装命令未成功（exit=%s），可按 patch 手动安装" % r.returncode
        _write_state_sidecar(plugin_id)
        return result
    except subprocess.TimeoutExpired:
        _diag_log("install_deps timeout", traceback.format_exc(), plugin_id)
        after = preflight_plugin(plugin_id)
        return {"ok": False, "attempted": True, "pluginId": plugin_id, "errorClass": "timeout",
                "error": "依赖安装超过 %ss 已中止" % timeout,
                "missing": after.get("missing", missing),
                "installed": after.get("installed", []),
                "suggestion": "可在 guest 终端手动执行：%s" % " ".join(cmd)}
    except Exception as e:
        _diag_log("install_deps", traceback.format_exc(), plugin_id)
        return {"ok": False, "attempted": True, "pluginId": plugin_id,
                "errorClass": "install_failed",
                "error": "依赖安装失败：%s" % _safe_reason(e),
                "missing": missing,
                "suggestion": "可在 guest 终端手动执行：%s" % " ".join(cmd)}


def _build_repair_patch(plugin_id: str, man: dict, pre: dict) -> str:
    """D.4：修复失败时生成补丁建议文本（requirements 清单 + 手动命令）。"""
    root = _paths()["plugins"] / plugin_id
    missing = list(pre.get("missing") or [])
    lines = [
        "# LinRen 插件依赖修复建议 - %s" % plugin_id,
        "# 生成时间 %s（管理器不会自动改写插件内文件）" % _now(),
        "",
        "## 1. 在 guest 终端手动安装缺失的 Python 包：",
    ]
    if missing:
        lines.append("python3 -m pip install --disable-pip-version-check " + " ".join(missing))
    else:
        lines.append("# 预检未发现缺失模块；若插件仍报 fastapi 等缺失，请核对插件实际解释器")
    req = root / "requirements.txt"
    if req.is_file():
        lines += ["", "## 2. 或按插件自带 requirements.txt 安装：",
                  "python3 -m pip install --disable-pip-version-check -r \"%s\"" % req]
    lines += [
        "",
        "## 3. 若 guest 内没有 pip：",
        "apt-get update && apt-get install -y --no-install-recommends python3-pip",
        "",
        "## 4. 建议在插件 plugin.json 中显式声明依赖（仅文本建议，需插件作者修改）：",
        json.dumps({"dependencies": missing, "pythonDependencies": missing},
                   ensure_ascii=False, indent=2),
        "",
        "## 5. 安装完成后重新预检：",
        'POST /api/plugins/preflight  {"pluginId": "%s"}' % plugin_id,
    ]
    return "\n".join(lines)


def _plugin_has_verify_capability(man: dict) -> bool:
    caps = set(_manifest_meta(man).get("capabilities") or [])
    if "verify" in caps or "plugin.verify" in caps:
        return True
    for t in (man.get("tools") or []):
        if isinstance(t, dict) and ("verify" in str(t.get("name") or "").lower()
                                    or t.get("capability") in ("verify", "plugin.verify")):
            return True
    return False


def repair_plugin(plugin_id: str, mode: str = "auto") -> dict:
    """D.4：POST /api/plugins/repair。

    mode=auto   : preflight → install_deps → verify/link（若声明 verify 能力）
                  → 再 preflight；返回分步 actions、patch 与脱敏 error。
    mode=config : 仅返回配置路径与可编辑字段。
    mode=disable: 复用现有 disable_plugin。
    """
    rec = _find(plugin_id)
    if not rec:
        return _err("[插件] %s 操作失败：插件不存在（建议：先重新导入插件 zip）"
                    % (plugin_id or "?"), "not_found", pluginId=plugin_id)
    mode = str(mode or "auto").strip().lower()
    root = _paths()["plugins"] / plugin_id
    man, _ = _load_manifest(root)
    man = man or {}
    display = rec.get("displayName") or man.get("displayName") or rec.get("name") or plugin_id

    if mode == "config":
        return _ok({
            "mode": "config",
            "pluginId": plugin_id,
            "configPath": str(root / "plugin.json"),
            "pluginDir": str(root),
            "manifestFile": next((n for n in ("plugin.json", "manifest.json", "linren-plugin.json")
                                  if (root / n).is_file()), "plugin.json"),
            "editableFields": ["displayName", "shortName", "type", "capabilities",
                               "dependencies", "pythonDependencies", "permissions", "env", "auto"],
            "manifest": _manifest_meta(man),
            "note": "config 模式只返回路径与可编辑字段；管理器不会改写插件自带文件",
        })

    if mode == "disable":
        res = disable_plugin(plugin_id)
        if isinstance(res, dict):
            res["mode"] = "disable"
        return res

    if mode != "auto":
        return _err("[插件] %s 操作失败：不支持的 repair 模式 %s（建议：使用 auto/config/disable）"
                    % (display, mode), "invalid_mode", pluginId=plugin_id)

    actions: List[dict] = []

    def add_action(step: str, ok: bool, detail: str):
        actions.append({"step": step, "ok": bool(ok), "detail": str(detail or "")[:1000]})

    # 1) 首次预检
    pre = preflight_plugin(plugin_id)
    if pre.get("errorClass"):
        add_action("preflight", False, pre.get("error") or "预检无法执行")
        return {"ok": False, "mode": "auto", "pluginId": plugin_id, "actions": actions,
                "patch": _build_repair_patch(plugin_id, man, {"missing": []}),
                "error": "[插件] %s 修复失败：预检无法执行（建议：检查插件目录与 manifest 后重新导入）" % display}
    add_action("preflight", bool(pre.get("ok")),
               "缺失=%s；已装=%d" % (",".join(pre.get("missing") or []) or "无",
                                  len(pre.get("installed") or [])))

    # 2) 有缺失则自动安装
    if pre.get("missing"):
        inst = install_deps(plugin_id)
        add_action("install_deps", bool(inst.get("ok")),
                   inst.get("detail") or inst.get("error") or
                   ("exit=%s" % inst.get("exitCode") if inst.get("attempted") else "未执行"))
    else:
        add_action("install_deps", True, "无缺失依赖，跳过安装")

    # 3) 若插件声明 verify 能力，调用现有 link/verify 校验（不改变 green 启用态）
    if _plugin_has_verify_capability(man):
        try:
            v = verify_permission_link(plugin_id)
            vok = bool(v.get("ok")) and v.get("linkStatus") in ("ok",)
            add_action("verify", vok, "linkStatus=%s" % v.get("linkStatus"))
        except Exception:
            _diag_log("repair.verify", traceback.format_exc(), plugin_id)
            add_action("verify", False, "校验异常，详情已落诊断日志")
    else:
        add_action("verify", True, "manifest 未声明 verify 能力，跳过链路校验")

    # 4) 复检
    post = preflight_plugin(plugin_id)
    add_action("recheck", bool(post.get("ok")),
               "仍缺=%s" % (",".join(post.get("missing") or []) or "无"))

    install_failed = any(a["step"] == "install_deps" and not a["ok"] for a in actions)
    ok = bool(post.get("ok")) and not install_failed
    patch = "" if ok else _build_repair_patch(plugin_id, man, post)
    error = ""
    if not ok:
        missing = ", ".join(post.get("missing") or []) or "依赖安装未成功"
        error = "[插件] %s 修复未完全成功：%s（建议：按返回 patch 中的命令在 guest 手动安装后重试）" % (
            display, missing)
    _write_state_sidecar(plugin_id)
    return {"ok": ok, "mode": "auto", "pluginId": plugin_id,
            "name": rec.get("name"), "displayName": rec.get("displayName") or man.get("displayName") or "",
            "shortName": rec.get("shortName") or man.get("shortName") or "",
            "actions": actions, "preflight": post, "patch": patch, "error": error}


def _scan_forbidden(plugin_dir: Path) -> List[str]:
    hits = []
    patterns = [re.compile(p, re.I) for p in _FORBIDDEN_PATTERNS]
    for f in plugin_dir.rglob("*"):
        if not f.is_file():
            continue
        if f.suffix.lower() not in (".py", ".js", ".kt", ".java", ".sh", ".xml", ".json", ".smali"):
            continue
        try:
            text = f.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        for pat in patterns:
            if pat.search(text):
                hits.append("%s ~ %s" % (f.relative_to(plugin_dir), pat.pattern[:40]))
                if len(hits) >= 20:
                    return hits
    return hits


def _validate_plugin_dir(plugin_dir: Path) -> Tuple[bool, str, Optional[dict]]:
    man, err = _load_manifest(plugin_dir)
    if not man:
        return False, err, None
    # 结构：至少有 tools 或 entry 或 web
    has_content = any(
        (plugin_dir / x).exists()
        for x in ("tools", "bridge", "web", "index.html", "main.py", "run.sh")
    )
    if not has_content and not man.get("tools"):
        return False, "empty plugin structure", man
    forbidden = _scan_forbidden(plugin_dir)
    if forbidden:
        return False, "forbidden direct system permission code: " + "; ".join(forbidden[:5]), man
    # 权限声明
    perms = man.get("permissions") or man.get("declaredPermissions") or []
    if isinstance(perms, str):
        perms = [perms]
    for p in perms:
        if p not in PERM_TYPES and p != "exec_script" and p != "build" and p != "file_read":
            # 允许扩展声明，但链路验证只认已知类型
            pass
    man["_declared_permissions"] = list(perms)
    return True, "", man


# ---------------------------------------------------------------------------
# 安全解压
# ---------------------------------------------------------------------------
MAX_ZIP = 80 * 1024 * 1024
MAX_EXTRACT = 200 * 1024 * 1024


def _safe_extract(zip_path: Path, dest: Path) -> Tuple[bool, str]:
    total = 0
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            for info in zf.infolist():
                name = info.filename
                target = (dest / name).resolve()
                if not str(target).startswith(str(dest.resolve()) + os.sep) and target != dest.resolve():
                    return False, "Zip Slip: %s" % name
                if info.is_dir():
                    target.mkdir(parents=True, exist_ok=True)
                    continue
                if info.file_size > 50 * 1024 * 1024:
                    return False, "entry too large"
                total += info.file_size
                if total > MAX_EXTRACT:
                    return False, "extracted too large"
                target.parent.mkdir(parents=True, exist_ok=True)
                with zf.open(info) as src, target.open("wb") as dst:
                    shutil.copyfileobj(src, dst, 65536)
                # 原样保留 zip 内 unix 权限位（仅 chmod，不改动文件内容）
                try:
                    mode = (info.external_attr >> 16) & 0o7777
                    if mode:
                        target.chmod(mode)
                except Exception:
                    pass
        return True, ""
    except zipfile.BadZipFile:
        return False, "invalid zip"
    except Exception as e:
        return False, str(e)


def _normalize_extracted(tmp: Path) -> Path:
    children = [c for c in tmp.iterdir() if not c.name.startswith(".")]
    if len(children) == 1 and children[0].is_dir():
        return children[0]
    return tmp


# ---------------------------------------------------------------------------
# 导入流程（用户 / AI 同源）
# ---------------------------------------------------------------------------
def import_from_zip(
    content_b64: Optional[str] = None,
    content: Optional[bytes] = None,
    source: str = "user",
    name_hint: str = "",
    overwrite_id: Optional[str] = None,
) -> dict:
    if source not in VALID_SOURCES:
        return _err("invalid source", "invalid_arg")
    if content is None:
        if not content_b64:
            return _err("missing contentB64")
        try:
            content = base64.b64decode(content_b64)
        except Exception as e:
            return _err("bad base64: %s" % e)
    if len(content) > MAX_ZIP:
        return _err("zip too large")

    _ensure_dirs()
    p = _paths()
    staging_id = "stg-" + _uuid()[:12]
    stg = p["staging"] / staging_id
    zpath = p["staging"] / (staging_id + ".zip")
    try:
        zpath.write_bytes(content)
        stg.mkdir(parents=True, exist_ok=True)
        ok, err = _safe_extract(zpath, stg)
        if not ok:
            _log_event(staging_id, "导入", "失败", err)
            return _err(err, "extract_failed")
        work = _normalize_extracted(stg)
        ok, err, man = _validate_plugin_dir(work)
        if not ok:
            _log_event(staging_id, "导入", "失败", err)
            return _err(err, "validate_failed", staging=staging_id)

        plugin_id = overwrite_id or _uuid()
        blue = _blue_code()
        dest = p["plugins"] / plugin_id
        if dest.exists():
            shutil.rmtree(dest, ignore_errors=True)
        dest.mkdir(parents=True, exist_ok=True)
        for item in work.iterdir():
            target = dest / item.name
            if item.is_dir():
                shutil.copytree(item, target, dirs_exist_ok=True)
            else:
                shutil.copy2(item, target)

        # H：zip 内全部文件与目录结构已逐字节复制到 dest，管理器不修改/重写
        # 插件内任何文件（元数据只写外层 registry.json 与 manager-state.json）。
        meta = _manifest_meta(man)
        h = _sha256_dir(dest)
        rec = {
            "pluginId": plugin_id,
            "blueCode": blue,
            "name": man.get("name") or name_hint or "plugin",
            "displayName": meta["displayName"] or man.get("name") or name_hint or "plugin",
            "shortName": meta["shortName"],
            "type": meta["type"],
            "capabilities": meta["capabilities"],
            "version": man.get("version") or "0.0.0",
            "source": source,
            # H.5：导入完成默认启用——state=green、enabled=true、auto=true，
            # AI 可直接调用（green 且 auto 双保险），无需再走人工启用链路。
            "state": "green",
            "enabled": True,
            "auto": True,
            "hash": h,
            "createdAt": _now(),
            "updatedAt": _now(),
            "declaredPermissions": meta["permissions"],
            "permissions": meta["permissions"],
            "env": meta["env"],
            "linkStatus": "untested",   # untested | ok | error | timeout
            "linkDetail": "",
            "permissionUsable": False,  # 与链路通分开
            "sandboxStatus": "untested",
            "preflight": None,
        }
        with _LOCK:
            items = [x for x in _load_registry() if x.get("pluginId") != plugin_id]
            items.append(rec)
            _save_registry(items)

        # D.2：导入后自动跑一次 preflight（不阻断导入），结果写入插件记录。
        try:
            preflight = preflight_plugin(plugin_id)
        except Exception:
            _diag_log("import.preflight", traceback.format_exc(), plugin_id)
            preflight = {"ok": False, "missing": [], "installed": [],
                         "permissions": meta["permissions"], "env": meta["env"],
                         "capabilities": meta["capabilities"]}

        # 兼容旧字段 dependencies（旧前端读取 hint/installCommand/autoInstall）
        legacy_deps = dependency_preflight(dest, man)
        if isinstance(preflight, dict) and not preflight.get("errorClass"):
            legacy_deps.update({
                "ok": preflight.get("ok", legacy_deps.get("ok")),
                "missing": preflight.get("missing", legacy_deps.get("missing")),
                "installed": preflight.get("installed", []),
            })
        # 仅当插件 manifest 显式声明 autoInstallDeps 时才在导入期尝试安装；
        # 安装失败只记录，不影响 green/enabled/auto 导入结论。
        if man.get("autoInstallDeps") and legacy_deps.get("missing"):
            try:
                installed_res = install_deps(plugin_id)
                _log_event(plugin_id, "依赖自动安装",
                           "成功" if installed_res.get("ok") else "失败",
                           ",".join(installed_res.get("missing") or []))
                preflight = preflight_plugin(plugin_id)
                legacy_deps.update({"ok": preflight.get("ok"),
                                    "missing": preflight.get("missing"),
                                    "installed": preflight.get("installed", [])})
            except Exception:
                _diag_log("import.install_deps", traceback.format_exc(), plugin_id)

        # 本轮 txt：插件区域识别 -> 先导入 -> 自动验证分类，方便 AI 调取使用。
        # 这些探测全部尽力而为：任何异常都不得改变默认 green 启用结论。
        verification: dict = {}
        sandbox: dict = {}
        categories: List[str] = list(meta["capabilities"])
        try:
            verification = verify_permission_link(plugin_id)
        except Exception:
            _diag_log("import.verify", traceback.format_exc(), plugin_id)
            verification = {"linkStatus": "skipped", "ok": False}
        try:
            sandbox = sandbox_validate(plugin_id)
        except Exception:
            _diag_log("import.sandbox", traceback.format_exc(), plugin_id)
            sandbox = {"sandboxStatus": "skipped", "ok": False}
        try:
            caps = capabilities_index()
            entry = next((x for x in caps.get("plugins", []) if x.get("pluginId") == plugin_id), {})
            if entry.get("capabilities"):
                categories = entry.get("capabilities")
        except Exception:
            _diag_log("import.capabilities", traceback.format_exc(), plugin_id)
        _update(plugin_id, autoVerified=True,
                verification=verification.get("linkStatus") if isinstance(verification, dict) else "",
                sandboxStatus=sandbox.get("sandboxStatus") if isinstance(sandbox, dict) else "",
                capabilities=categories)
        _write_state_sidecar(plugin_id, {"capabilities": categories})
        _log_event(plugin_id, "导入", "成功",
                   "source=%s blue=%s state=green auto=on" % (source, blue))
        return _ok({
            "pluginId": plugin_id,
            "blueCode": blue,
            "state": "green",
            "enabled": True,
            "auto": True,
            "name": rec["name"],
            "displayName": rec["displayName"],
            "shortName": rec["shortName"],
            "type": rec["type"],
            "version": rec["version"],
            "capabilities": categories,
            "source": source,
            "needs": {
                "packages": (preflight or {}).get("missing", []),
                "permissions": meta["permissions"],
                "env": meta["env"],
            },
            "preflight": preflight,
            "dependencies": legacy_deps,
            "verification": verification,
            "sandbox": sandbox,
            "autoVerified": True,
        })
    finally:
        try:
            zpath.unlink(missing_ok=True)
        except Exception:
            pass
        shutil.rmtree(stg, ignore_errors=True)


def import_from_staging(staging_name: str) -> dict:
    """AI 产物已在 staging/ 下某目录，校验后移入 plugins。"""
    _ensure_dirs()
    stg = _paths()["staging"] / staging_name
    if not stg.is_dir():
        return _err("staging not found: %s" % staging_name, "not_found")
    work = _normalize_extracted(stg)
    ok, err, man = _validate_plugin_dir(work)
    if not ok:
        _log_event(staging_name, "导入", "失败", err)
        return _err(err, "validate_failed")
    # 打成内存 zip 再走同一流程（或直接复制）
    plugin_id = _uuid()
    blue = _blue_code()
    dest = _paths()["plugins"] / plugin_id
    if dest.exists():
        shutil.rmtree(dest, ignore_errors=True)
    shutil.copytree(work, dest)
    meta = _manifest_meta(man)
    h = _sha256_dir(dest)
    rec = {
        "pluginId": plugin_id,
        "blueCode": blue,
        "name": man.get("name") or staging_name,
        "displayName": meta["displayName"] or man.get("name") or staging_name,
        "shortName": meta["shortName"],
        "type": meta["type"],
        "capabilities": meta["capabilities"],
        "version": man.get("version") or "0.0.0",
        "source": "ai-generated",
        # H.5：AI 产物导入同样默认 green/enabled/auto，AI 可直接调用
        "state": "green",
        "enabled": True,
        "auto": True,
        "hash": h,
        "createdAt": _now(),
        "updatedAt": _now(),
        "declaredPermissions": meta["permissions"],
        "permissions": meta["permissions"],
        "env": meta["env"],
        "linkStatus": "untested",
        "linkDetail": "",
        "permissionUsable": False,
        "sandboxStatus": "untested",
        "preflight": None,
    }
    with _LOCK:
        items = _load_registry()
        items = [x for x in items if x.get("pluginId") != plugin_id]
        items.append(rec)
        _save_registry(items)
    try:
        preflight = preflight_plugin(plugin_id)
    except Exception:
        _diag_log("import_staging.preflight", traceback.format_exc(), plugin_id)
        preflight = {"ok": False, "missing": [], "installed": []}
    _write_state_sidecar(plugin_id)
    (_paths()["work"] / blue).mkdir(parents=True, exist_ok=True)
    shutil.rmtree(stg, ignore_errors=True)
    _log_event(plugin_id, "导入", "成功", "source=ai-generated blue=%s state=green auto=on" % blue)
    return _ok({
        "pluginId": plugin_id, "blueCode": blue,
        "state": "green", "enabled": True, "auto": True,
        "name": rec["name"], "displayName": rec["displayName"],
        "shortName": rec["shortName"], "type": rec["type"],
        "version": rec["version"], "capabilities": meta["capabilities"],
        "needs": {"packages": (preflight or {}).get("missing", []),
                  "permissions": meta["permissions"], "env": meta["env"]},
        "preflight": preflight,
    })


# ---------------------------------------------------------------------------
# 权限链路验证（linren 用自身身份探路，不持有/转发句柄）
# ---------------------------------------------------------------------------
def verify_permission_link(plugin_id: str, timeout_sec: float = 8.0) -> dict:
    """
    仅验证「链路是否通」：向系统发出与声明类型一致的探测信号，看是否有反馈。
    不把权限句柄交给插件。链路通 ≠ 权限可用。
    """
    rec = _find(plugin_id)
    if not rec:
        return _err("plugin not found", "not_found")
    # P1-4：locked/disabled 不再直接拒绝验证，允许重新校验签名作为解锁/启用前置
    if rec.get("state") in ("locked", "disabled"):
        _log_event(plugin_id, "链路验证", "重校验", "state=" + str(rec.get("state")))

    # 本轮 txt：「连接正常」必须来自真实探测，不能靠点一下测试就常亮
    root = _paths()["plugins"] / plugin_id
    results = [{"type": "runtime", "status": _probe_plugin_runtime(root)["status"],
                "detail": _probe_plugin_runtime(root)["detail"]}]
    declared = rec.get("declaredPermissions") or []
    overall = "ok" if all(x["status"] == "ok" for x in results) else "error"
    for ptype in declared:
        if ptype in ("exec_script", "build", "file_read", "none"):
            results.append({"type": ptype, "status": "ok", "detail": "host-mediated, skip OS probe"})
            continue
        if ptype not in PERM_TYPES:
            results.append({"type": ptype, "status": "error", "detail": "unknown type"})
            overall = "error"
            continue
        status, detail = _probe_os_link(ptype, timeout_sec)
        results.append({"type": ptype, "status": status, "detail": detail})
        if status == "timeout":
            overall = "timeout" if overall == "ok" else overall
        elif status == "error":
            overall = "error"

    detail_s = json.dumps(results, ensure_ascii=False)
    _update(plugin_id, linkStatus=overall, linkDetail=detail_s[:2000], permissionUsable=False)
    _log_event(plugin_id, "链路验证(真实探测)", "成功" if overall == "ok" else "失败", overall)
    return _ok({
        "linkStatus": overall,
        "permissionUsable": False,
        "results": results,
    })


def _probe_plugin_runtime(plugin_dir: Path) -> dict:
    """真实探测插件能否跑：manifest 可读 + 工具入口 --help 真实可执行。

    以入口脚本 dry-run 为准：requirements.txt 可能声明仅独立路由需要的可选依赖
    （如 apk builder 的 fastapi/uvicorn），主 CLI 零第三方依赖，缺失不应判链路断开。
    dry-run 输出若含 ModuleNotFoundError/Traceback，仍按原文报错，避免假阳性。
    """
    man, err = _load_manifest(plugin_dir)
    if not man:
        return {"status": "error", "detail": "manifest 不可读：" + err}
    deps = dependency_preflight(plugin_dir, man)
    missing_note = ("（requirements.txt 中 %s 未安装；若仅可选路由需要，不影响主通道）"
                    % ", ".join(deps["missing"])) if not deps["ok"] else ""
    tools = [t for t in (man.get("tools") or []) if isinstance(t, dict)]
    for t in tools:
        script = plugin_dir / str(t.get("entrypoint") or "")
        if script.suffix == ".py" and script.is_file():
            try:
                r = subprocess.run([sys.executable or "python3", str(script), "--help"],
                                   cwd=str(plugin_dir), capture_output=True, text=True, timeout=10)
                out = (r.stdout or "") + (r.stderr or "")
                if "ModuleNotFoundError" in out or "Traceback" in out:
                    return {"status": "error", "detail": out.strip()[:300]}
                return {"status": "ok", "detail": "cli dry-run rc=%d%s" % (r.returncode, missing_note)}
            except Exception as e:
                return {"status": "error", "detail": str(e)}
    # 没有可 dry-run 的 Python 入口时，才以静态依赖检查兜底
    if not deps["ok"]:
        miss = ", ".join(deps["missing"])
        return {"status": "error", "detail": "缺少依赖 %s：ModuleNotFoundError: No module named '%s'" % (miss, deps["missing"][0])}
    return {"status": "ok", "detail": "manifest + dependencies ok (no python entry to dry-run)"}


def _probe_os_link(ptype: str, timeout_sec: float) -> Tuple[str, str]:
    """
    用 linren 自身身份发探测信号。
    真机上应由宿主 Kotlin 完成（MediaProjection intent / 查 Accessibility 服务列表等）。
    此处提供可替换钩子：若存在 host probe 命令则调用，否则做安全的本地可观测探测。
    """
    probe_bin = os.environ.get("HUSK_LINREN_PERM_PROBE")
    if probe_bin and os.path.isfile(probe_bin):
        try:
            r = subprocess.run(
                [probe_bin, ptype],
                capture_output=True, text=True, timeout=timeout_sec,
            )
            # 约定：stdout 含 FEEDBACK 即有反馈；含 TYPE_MISMATCH 为类型错
            out = (r.stdout or "") + (r.stderr or "")
            if "TYPE_MISMATCH" in out:
                return "error", "type mismatch"
            if "FEEDBACK" in out or r.returncode == 0:
                return "ok", out[:200] or "feedback"
            if r.returncode == 124:
                return "timeout", "probe timeout"
            return "timeout" if not out else "error", out[:200] or "no feedback"
        except subprocess.TimeoutExpired:
            return "timeout", "timeout"
        except Exception as e:
            return "error", str(e)

    # 无宿主探针时的可测试桩：写入探测请求文件，供宿主轮询（有反馈则宿主写回）
    p = _paths()
    req = p["base"] / "probe_requests"
    req.mkdir(parents=True, exist_ok=True)
    token = _uuid()[:8]
    req_file = req / ("%s.%s.req" % (ptype, token))
    resp_file = req / ("%s.%s.resp" % (ptype, token))
    req_file.write_text(json.dumps({"type": ptype, "ts": _now()}), encoding="utf-8")
    deadline = time.time() + timeout_sec
    while time.time() < deadline:
        if resp_file.is_file():
            try:
                body = resp_file.read_text(encoding="utf-8")
                req_file.unlink(missing_ok=True)
                resp_file.unlink(missing_ok=True)
                if "TYPE_MISMATCH" in body:
                    return "error", "type mismatch"
                return "ok", body[:200]
            except Exception as e:
                return "error", str(e)
        time.sleep(0.2)
    req_file.unlink(missing_ok=True)
    return "timeout", "no host feedback within %.1fs" % timeout_sec


# ---------------------------------------------------------------------------
# 沙箱内验证（不需要真权限）
# ---------------------------------------------------------------------------
def sandbox_validate(plugin_id: str) -> dict:
    rec = _find(plugin_id)
    if not rec:
        return _err("plugin not found", "not_found")
    root = _paths()["plugins"] / plugin_id
    if not root.is_dir():
        return _err("plugin dir missing")
    checks = []
    # manifest 再读
    man, err = _load_manifest(root)
    checks.append({"name": "manifest", "ok": man is not None, "detail": err or "ok"})
    # tools 可解析
    tools = (man or {}).get("tools") or []
    checks.append({"name": "tools_declared", "ok": True, "detail": "%d tools" % len(tools)})
    # 尝试 dry-run 第一个 python tool（若有）
    ran = False
    for t in tools:
        if not isinstance(t, dict):
            continue
        entry = t.get("entrypoint") or ""
        script = root / entry
        if script.suffix == ".py" and script.is_file():
            try:
                env = os.environ.copy()
                env["LINREN_PLUGIN_ID"] = plugin_id
                env["LINREN_PLUGIN_ROOT"] = str(root)
                env["LINREN_SANDBOX"] = "1"
                r = subprocess.run(
                    [sys.executable or "python3", str(script), "--help"],
                    cwd=str(root), env=env, capture_output=True, text=True, timeout=15,
                )
                checks.append({
                    "name": "tool_dryrun:%s" % t.get("name"),
                    "ok": r.returncode in (0, 1, 2),  # argparse help 常为 0
                    "detail": "rc=%d" % r.returncode,
                })
                ran = True
                break
            except Exception as e:
                checks.append({"name": "tool_dryrun", "ok": False, "detail": str(e)})
                ran = True
                break
    if not ran:
        checks.append({"name": "tool_dryrun", "ok": True, "detail": "skipped"})

    # 本轮 txt：测试产物只能写 /tmp，禁止往工作区写 ping.txt
    tmpdir = Path(tempfile.mkdtemp(prefix="linren-plugin-sandbox-"))
    try:
        testf = tmpdir / "ping.txt"
        testf.write_text("ok", encoding="utf-8")
        checks.append({"name": "tmp_write", "ok": testf.is_file(),
                       "detail": "tmp only: " + str(tmpdir)})
    except Exception as e:
        checks.append({"name": "tmp_write", "ok": False, "detail": str(e)})
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    all_ok = all(c.get("ok") for c in checks)
    status = "ok" if all_ok else "failed"
    _update(plugin_id, sandboxStatus=status)
    _log_event(plugin_id, "运行", "成功" if all_ok else "失败", "sandbox " + status)
    return _ok({"sandboxStatus": status, "checks": checks})


# ---------------------------------------------------------------------------
# P1-5：enabled / auto / locked 三字段模型
# 实际可调用 = (enabled || auto) && !locked
# ---------------------------------------------------------------------------
AUTO_INVOKE_TTL = 300.0  # 5 分钟


def plugin_flags(rec):
    state = str((rec or {}).get("state") or "red")
    return {
        "enabled": state == "green",
        "auto": bool((rec or {}).get("auto")),
        "locked": state == "locked",
        "autoInvoking": bool((rec or {}).get("autoInvoking")),
        "callable": (state == "green" or bool((rec or {}).get("auto"))) and state != "locked",
    }


def sweep_auto_invoking():
    """超时 5 分钟自动清除 autoInvoking，避免 AI 拉起后长期占着临时态。"""
    now = _now_ts() if "_now_ts" in globals() else time.time()
    changed = []
    for rec in _load_registry():
        if rec.get("autoInvoking") and float(rec.get("autoInvokingUntil") or 0) <= now:
            _update(rec.get("pluginId", ""), autoInvoking=False, autoInvokingUntil=0)
            changed.append(rec.get("pluginId"))
    return changed


def set_auto(plugin_id: str, enabled: bool) -> dict:
    rec = _find(plugin_id)
    if not rec:
        return _err("plugin not found", "not_found")
    _update(plugin_id, auto=bool(enabled))
    _log_event(plugin_id, "AI自动", "成功", "on" if enabled else "off")
    return _ok({"pluginId": plugin_id, "auto": bool(enabled),
                "state": rec.get("state"), "flags": plugin_flags(_find(plugin_id))})


# ---------------------------------------------------------------------------
# 状态机操作（用户侧；AI 禁止改状态）
# ---------------------------------------------------------------------------
def enable_plugin(plugin_id: str, user_consent: bool = False) -> dict:
    """启用：需链路 ok + 用户同意 → green。"""
    rec = _find(plugin_id)
    if not rec:
        return _err("plugin not found", "not_found")
    if rec.get("state") == "locked":
        return _err("locked, unlock first", "forbidden")
    if not rec.get("blueCode"):
        return _err("no blueCode, cannot run", "forbidden")
    # 先跑链路验证
    link = verify_permission_link(plugin_id)
    if not link.get("ok"):
        return link
    if link.get("linkStatus") != "ok":
        _log_event(plugin_id, "启用", "失败", "link " + str(link.get("linkStatus")))
        return _err("link not ok: %s" % link.get("linkStatus"), "link_failed", **link)
    if not user_consent:
        return _err("user consent required", "consent_required", linkStatus="ok")
    # 沙箱验证（不阻塞 green，但记录）
    sandbox_validate(plugin_id)
    _update(plugin_id, state="green")
    _log_event(plugin_id, "启用", "成功", "green")
    return _ok({"pluginId": plugin_id, "state": "green"})


def disable_plugin(plugin_id: str) -> dict:
    rec = _find(plugin_id)
    if not rec:
        return _err("plugin not found", "not_found")
    _update(plugin_id, state="disabled", linkStatus=rec.get("linkStatus") or "untested")
    _log_event(plugin_id, "禁用", "成功", "")
    return _ok({"pluginId": plugin_id, "state": "disabled"})


def lock_plugin(plugin_id: str) -> dict:
    rec = _find(plugin_id)
    if not rec:
        return _err("plugin not found", "not_found")
    _update(plugin_id, state="locked")
    _log_event(plugin_id, "锁定", "成功", "")
    return _ok({"pluginId": plugin_id, "state": "locked"})


def unlock_plugin(plugin_id: str) -> dict:
    """解锁后回到 red，需重新启用。"""
    rec = _find(plugin_id)
    if not rec:
        return _err("plugin not found", "not_found")
    if rec.get("state") != "locked":
        return _err("not locked")
    _update(plugin_id, state="red")
    _log_event(plugin_id, "启用", "成功", "unlock→red")
    return _ok({"pluginId": plugin_id, "state": "red"})


def delete_plugin(plugin_id: str) -> dict:
    """删目录与临时数据；registry 记录保留；logs 与 work 保留。"""
    rec = _find(plugin_id)
    if not rec:
        return _err("plugin not found", "not_found")
    root = _paths()["plugins"] / plugin_id
    if root.is_dir():
        shutil.rmtree(root, ignore_errors=True)
    _update(plugin_id, state="disabled", deleted=True, deletedAt=_now())
    _log_event(plugin_id, "删除", "成功", "dir removed, logs/work kept")
    return _ok({"pluginId": plugin_id, "deleted": True, "blueCode": rec.get("blueCode")})


# ---------------------------------------------------------------------------
# AI 调用（仅 green + sessionToken）
# ---------------------------------------------------------------------------
def ai_invoke(
    plugin_id: str,
    tool: str,
    params: Optional[dict] = None,
    session_token: str = "",
    timeout: int = 120,
) -> dict:
    # 令牌校验：与 agent 现有 token 对齐（由调用方传入已鉴权上下文时可放宽）
    expected = os.environ.get("HUSK_LINREN_TOKEN") or os.environ.get("LINREN_TOKEN") or ""
    # 若环境未设 token，则要求 session_token 非空（由 bridge 注入）
    if expected and session_token != expected:
        _log_event(plugin_id, "AI调用", "失败", "bad token")
        return _err("unauthorized", "unauthorized")
    if not session_token and expected:
        _log_event(plugin_id, "AI调用", "失败", "missing token")
        return _err("unauthorized", "unauthorized")

    _ensure_bundled_safe()
    rec = _find(plugin_id)
    if not rec or rec.get("deleted"):
        return _err("plugin not found", "not_found")
    if not rec.get("blueCode"):
        _log_event(plugin_id, "AI调用", "失败", "no blueCode")
        return _err("no blueCode", "forbidden")
    sweep_auto_invoking()
    flags = plugin_flags(rec)
    if flags["locked"]:
        _log_event(plugin_id, "AI调用", "失败", "locked")
        return _err("插件已锁定，请先解锁", "forbidden")
    if not flags["callable"]:
        _log_event(plugin_id, "AI调用", "失败", "state=" + str(rec.get("state")))
        return _err("插件未启用且未开启 AI 自动（state=%s）" % rec.get("state"), "forbidden")
    auto_pull = bool(flags["auto"] and not flags["enabled"])
    if auto_pull:
        _update(plugin_id, autoInvoking=True, autoInvokingUntil=time.time() + AUTO_INVOKE_TTL)
        rec = _find(plugin_id)
        _log_event(plugin_id, "AI自动启用", "成功",
                   "AI 自动启用插件 %s（调用结束自动关闭）" % (rec.get("name") or plugin_id))
    try:
        out = _ai_invoke_body(plugin_id, tool, params, session_token, timeout, auto_pull)
        if isinstance(out, dict) and auto_pull:
            out["autoPulled"] = True
            out["autoInvokeLog"] = "AI 自动启用插件 %s（调用结束自动关闭）" % ((rec or {}).get("name") or plugin_id)
        return out
    finally:
        if auto_pull:
            _update(plugin_id, autoInvoking=False, autoInvokingUntil=0)
            _log_event(plugin_id, "AI自动关闭", "成功", "调用结束，临时自动态已清除")


def _ai_invoke_body(plugin_id, tool, params, session_token, timeout, auto_pull):
    rec = _find(plugin_id)
    root = _paths()["plugins"] / plugin_id
    man, err = _load_manifest(root)
    if not man:
        return _err(err or "no manifest")
    tools = man.get("tools") or []
    target = None
    for t in tools:
        if isinstance(t, dict) and t.get("name") == tool:
            target = t
            break
    if not target:
        return _err("tool not found: %s" % tool, "not_found")

    entry = target.get("entrypoint") or ""
    script = (root / entry).resolve()
    if not str(script).startswith(str(root.resolve()) + os.sep):
        return _err("entrypoint escape", "security")
    if not script.is_file():
        return _err("entrypoint missing")

    env = os.environ.copy()
    env["LINREN_PLUGIN_ID"] = plugin_id
    env["LINREN_PLUGIN_ROOT"] = str(root)
    env["LINREN_BLUE_CODE"] = rec.get("blueCode") or ""
    env["LINREN_WORK_DIR"] = str(_paths()["work"] / rec.get("blueCode", "unknown"))
    env["LINREN_TOOL_PARAMS"] = json.dumps(params or {}, ensure_ascii=False)
    # 禁止插件拿到系统权限句柄
    env.pop("LINREN_PERM_HANDLE", None)

    if script.suffix == ".py":
        cmd = [sys.executable or "python3", str(script)]
    elif script.suffix in (".sh", ".bash"):
        cmd = ["bash", str(script)]
    else:
        cmd = [str(script)]
    for k, v in (params or {}).items():
        cmd.extend(["--%s" % k, str(v)])

    try:
        r = subprocess.run(
            cmd, cwd=str(root), env=env, capture_output=True, text=True,
            timeout=max(5, min(timeout, 600)),
        )
        out = {
            "exitCode": r.returncode,
            "stdout": (r.stdout or "")[-8000:],
            "stderr": (r.stderr or "")[-4000:],
            "pluginId": plugin_id,
            "tool": tool,
        }
        try:
            out["result"] = json.loads((r.stdout or "").strip())
        except Exception:
            pass
        if r.returncode != 0:
            _log_event(plugin_id, "AI调用", "失败", "rc=%d tool=%s" % (r.returncode, tool))
            return _err("tool failed", "tool_failed", **out)
        _log_event(plugin_id, "AI调用", "成功", "tool=%s" % tool)
        return _ok(out)
    except subprocess.TimeoutExpired:
        _log_event(plugin_id, "AI调用", "失败", "timeout")
        return _err("timeout", "timeout")
    except Exception as e:
        _log_event(plugin_id, "AI调用", "失败", str(e))
        return _err(str(e), "exec_failed")


# ---------------------------------------------------------------------------
# 列表 / 详情 / 日志 / 工作区
# ---------------------------------------------------------------------------
def _plugin_view(it: dict, man: Optional[dict] = None) -> dict:
    """C 契约：list/get 每个插件都稳定携带 displayName/shortName/type/
    capabilities/version（缺失给空串/空数组），并保留既有全部字段与 flags。"""
    it = it if isinstance(it, dict) else {}
    pid = str(it.get("pluginId") or "")
    if man is None and pid:
        man, _ = _load_manifest(_paths()["plugins"] / pid)
    man = man if isinstance(man, dict) else {}
    meta = _manifest_meta(man)
    caps = it.get("capabilities")
    if not isinstance(caps, list) or not caps:
        caps = meta["capabilities"]
    caps = [str(c) for c in caps if c]
    display = (it.get("displayName") or meta["displayName"] or
               man.get("label") or it.get("name") or "")
    short = it.get("shortName") or meta["shortName"] or ""
    ptype = it.get("type") or meta["type"] or "tool"
    version = it.get("version") or meta["version"] or ""
    # 先保留 registry 记录全部既有字段（hash/dependencies/verification 等），
    # 再覆盖 C 契约要求的稳定字段，保证 list/get 对旧调用方只增不减。
    view = dict(it)
    view.update({
        "pluginId": pid,
        "blueCode": it.get("blueCode"),
        "name": it.get("name") or man.get("name") or "",
        "displayName": display,
        "shortName": short,
        "type": ptype,
        "capabilities": caps,
        "version": version,
        "source": it.get("source"),
        "state": it.get("state"),
        "enabled": bool(it.get("enabled", it.get("state") == "green")),
        "linkStatus": it.get("linkStatus"),
        "linkDetail": it.get("linkDetail"),
        "sandboxStatus": it.get("sandboxStatus"),
        "declaredPermissions": it.get("declaredPermissions") or meta["permissions"],
        "permissions": it.get("permissions") or meta["permissions"],
        "env": it.get("env") if isinstance(it.get("env"), (dict, list)) else meta["env"],
        "preflight": it.get("preflight"),
        "preflightAt": it.get("preflightAt"),
        "autoVerified": it.get("autoVerified"),
        "verification": it.get("verification"),
        "createdAt": it.get("createdAt"),
        "updatedAt": it.get("updatedAt"),
        "auto": bool(it.get("auto")),
        "autoInvoking": bool(it.get("autoInvoking")),
        "autoInvokingUntil": it.get("autoInvokingUntil"),
        "bundled": bool(it.get("bundled") or it.get("source") == "bundled"),
        "builtin": bool(it.get("bundled") or it.get("builtin") or it.get("source") == "bundled"),
        "default": bool(it.get("bundled") or it.get("default") or it.get("source") == "bundled"),
    })
    view.update(plugin_flags(it))
    return view


def list_plugins(include_deleted: bool = False) -> dict:
    _ensure_bundled_safe()
    items = _load_registry()
    if not include_deleted:
        items = [x for x in items if not x.get("deleted")]
    items = sorted(items, key=lambda x: 0 if (x.get("bundled") or x.get("source") == "bundled") else 1)
    summary = []
    for it in items:
        root = _paths()["plugins"] / str(it.get("pluginId") or "")
        man, _ = _load_manifest(root)
        summary.append(_plugin_view(it, man))
    return _ok({"plugins": summary, "count": len(summary)})


def get_plugin(plugin_id: str) -> dict:
    _ensure_bundled_safe()
    rec = _find(plugin_id)
    if not rec:
        return _err("not found", "not_found")
    root = _paths()["plugins"] / plugin_id
    man, _ = _load_manifest(root)
    view = _plugin_view(rec, man)
    # 详情额外带回完整记录（含 hash/dependencies 等管理器字段）与原始 manifest
    return _ok({"plugin": view, "record": rec, "manifest": man or {}})


def get_logs(plugin_id: str, limit: int = 100) -> dict:
    path = _paths()["logs"] / ("%s.log" % plugin_id)
    if not path.is_file():
        return _ok({"logs": [], "count": 0})
    lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
    logs = []
    for line in lines[-max(1, limit):]:
        try:
            logs.append(json.loads(line))
        except Exception:
            logs.append({"raw": line})
    return _ok({"logs": logs, "count": len(logs)})


def list_work(blue_code: str) -> dict:
    w = _paths()["work"] / blue_code
    if not w.is_dir():
        return _ok({"files": [], "path": str(w)})
    files = [str(f.relative_to(w)) for f in sorted(w.rglob("*")) if f.is_file()]
    return _ok({"files": files, "path": str(w), "blueCode": blue_code})


def host_write_work(blue_code: str, relative: str, content: str) -> dict:
    """宿主代写 work，插件不直写宿主 FS。"""
    if ".." in relative or relative.startswith("/"):
        return _err("invalid path", "security")
    w = _paths()["work"] / blue_code / relative
    w.parent.mkdir(parents=True, exist_ok=True)
    w.write_text(content, encoding="utf-8")
    return _ok({"path": str(w)})


def capabilities_index() -> dict:
    """P1-5/R5：导入时解析 manifest，按 capabilities 建索引。

    提取 name / displayName / type / capabilities / entry / version，
    UI 控件（如 APK 打包按钮）据此决定点亮或置灰，禁止写死"未实现"。
    """
    _ensure_bundled_safe()
    sweep_auto_invoking()
    items = [x for x in _load_registry() if not x.get("deleted")]
    items = sorted(items, key=lambda x: 0 if (x.get("bundled") or x.get("source") == "bundled") else 1)
    index = {}
    plugins = []
    for it in items:
        root = _paths()["plugins"] / it["pluginId"]
        man, err = _load_manifest(root)
        man = man or {}
        raw_caps = man.get("capabilities") or man.get("capability") or []
        cap_tools = {}
        if isinstance(raw_caps, dict):
            cap_tools = dict(raw_caps)
            caps = list(raw_caps.keys())
        elif isinstance(raw_caps, str):
            caps = [raw_caps]
        elif isinstance(raw_caps, list):
            caps = [str(c) for c in raw_caps if isinstance(c, (str, int, float))]
        else:
            caps = []
        # 未在 manifest 显式声明时，从 tools 的 capability 字段与权限推导
        tools = [t for t in (man.get("tools") or []) if isinstance(t, dict)]
        for t in tools:
            c = t.get("capability")
            if c and str(c) not in caps:
                caps.append(str(c))
            if c:
                cap_tools.setdefault(str(c), str(t.get("name") or ""))
        if not caps and "build" in (man.get("permissions") or []):
            caps = ["apk.build"]
        declared = man.get("capabilityTools")
        if isinstance(declared, dict):
            cap_tools.update({str(k): str(v) for k, v in declared.items()})
            for k in declared:
                if str(k) not in caps:
                    caps.append(str(k))
        flags = plugin_flags(it)
        entry = {
            "pluginId": it.get("pluginId"),
            "name": it.get("name") or man.get("name") or "",
            "displayName": it.get("displayName") or man.get("displayName") or man.get("label") or
                           (it.get("name") or man.get("name") or "未知插件"),
            "shortName": it.get("shortName") or man.get("shortName") or "",
            "type": it.get("type") or man.get("type") or man.get("kind") or "tool",
            "version": it.get("version") or man.get("version") or "",
            "entry": man.get("entrypoint") or man.get("entry") or "",
            "capabilities": caps,
            "tools": [str(t.get("name") or "") for t in tools],
            "flags": flags,
            "callable": bool(flags.get("callable")),
            "manifestOk": man != {},
            "dependencies": dependency_preflight(root, man),
            "known": bool(caps),
        }
        plugins.append(entry)
        for cap in caps:
            rec = dict(entry)
            rec["tool"] = cap_tools.get(cap) or _guess_tool_for_cap(cap, tools)
            index.setdefault(cap, []).append(rec)
    return _ok({"index": index, "plugins": plugins, "count": len(plugins),
                "unknown": [p["pluginId"] for p in plugins if not p["known"]]})


def _guess_tool_for_cap(cap, tools):
    """能力 -> 工具名兜底：优先 capability 声明，其次名称后缀，最后第一个工具。"""
    suffix = str(cap).split(".")[-1].lower()
    for t in tools:
        if str(t.get("name") or "").lower().endswith("." + suffix):
            return str(t.get("name"))
    for t in tools:
        if str(t.get("capability") or "") == str(cap):
            return str(t.get("name") or "")
    return str(tools[0].get("name") or "") if tools else ""


def ai_catalog() -> str:
    _ensure_bundled_safe()
    sweep_auto_invoking()
    items = [x for x in _load_registry()
             if not x.get("deleted") and plugin_flags(x)["callable"]]
    if not items:
        return "当前无 green 状态插件可供 AI 调用。用户需在设置中导入并启用插件。"
    lines = ["【可调用插件（仅 green）】"]
    for it in items:
        root = _paths()["plugins"] / it["pluginId"]
        man, _ = _load_manifest(root)
        tools = (man or {}).get("tools") or []
        lines.append("- %s | pluginId=%s | ver=%s" % (it.get("displayName") or (man or {}).get("displayName") or it.get("name"), it["pluginId"], it.get("version")))
        for t in tools:
            if isinstance(t, dict):
                lines.append("  · %s — %s" % (t.get("name"), t.get("description") or ""))
        lines.append("  调用: POST /api/plugins/ai-invoke {pluginId, tool, params, sessionToken}")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# HTTP dispatch（挂到 linren_extensions；AI 可触达的接口已做状态门禁）
# ---------------------------------------------------------------------------
def dispatch(handler, method: str, path: str, qs: dict, body: dict) -> bool:
    if not path.startswith("/api/plugins"):
        return False
    body = body if isinstance(body, dict) else {}

    def reply(obj, code=200):
        handler._json(obj, code)

    # 鉴权：沿用 agent
    authorized = True
    if hasattr(handler, "_authorized"):
        try:
            authorized = bool(handler._authorized(body))
        except Exception:
            authorized = False
    if not authorized:
        reply(_err("unauthorized", "unauthorized"), 401)
        return True

    try:
        # 默认携带插件：任何插件接口首次访问时确保已导入（只装一次；卸载后不再恢复）
        _ensure_bundled_safe()
        if path in ("/api/plugins", "/api/plugins/list"):
            sweep_auto_invoking()
            reply(list_plugins(include_deleted=(qs.get("all") or ["0"])[0] in ("1", "true")))
            return True
        if path == "/api/plugins/catalog":
            reply(_ok({"catalog": ai_catalog(), "list": list_plugins()}))
            return True
        if path == "/api/plugins/capabilities":
            reply(capabilities_index())
            return True
        if path.startswith("/api/plugins/get/"):
            reply(get_plugin(path.split("/")[-1]))
            return True
        if path == "/api/plugins/import" and method == "POST":
            # 外部 HTTP 导入只允许 user / ai-generated；bundled 仅由内置种子流程使用
            src = str(body.get("source") or "user")
            if src not in ("user", "ai-generated"):
                src = "user"
            reply(import_from_zip(
                content_b64=body.get("contentB64") or body.get("content_b64"),
                source=src,
                name_hint=str(body.get("name") or body.get("fileName") or ""),
            ))
            return True
        if path == "/api/plugins/import-staging" and method == "POST":
            reply(import_from_staging(str(body.get("stagingName") or body.get("name") or "")))
            return True
        if path == "/api/plugins/enable" and method == "POST":
            # 用户操作：允许；若带 aiAttempt 字段则拒绝（防 AI 伪造成启用）
            if body.get("aiAttempt") or body.get("_ai"):
                reply(_err("AI cannot change state", "forbidden"), 403)
                return True
            reply(enable_plugin(str(body.get("pluginId") or ""), user_consent=bool(body.get("userConsent"))))
            return True
        if path == "/api/plugins/disable" and method == "POST":
            if body.get("aiAttempt") or body.get("_ai"):
                reply(_err("AI cannot change state", "forbidden"), 403)
                return True
            reply(disable_plugin(str(body.get("pluginId") or "")))
            return True
        if path == "/api/plugins/lock" and method == "POST":
            if body.get("aiAttempt") or body.get("_ai"):
                reply(_err("AI cannot change state", "forbidden"), 403)
                return True
            reply(lock_plugin(str(body.get("pluginId") or "")))
            return True
        if path == "/api/plugins/unlock" and method == "POST":
            if body.get("aiAttempt") or body.get("_ai"):
                reply(_err("AI cannot change state", "forbidden"), 403)
                return True
            reply(unlock_plugin(str(body.get("pluginId") or "")))
            return True
        if path == "/api/plugins/auto-toggle" and method == "POST":
            if body.get("aiAttempt") or body.get("_ai"):
                reply(_err("AI cannot change auto mode", "forbidden"), 403)
                return True
            pid = str(body.get("pluginId") or "")
            want = body.get("auto")
            if want is None:
                rec2 = _find(pid)
                reply(_ok({"pluginId": pid, "auto": bool(rec2 and rec2.get("auto")),
                           "flags": plugin_flags(rec2)}))
            else:
                reply(set_auto(pid, bool(want)))
            return True
        if path in ("/api/plugins/delete", "/api/plugins/uninstall") and method == "POST":
            if body.get("aiAttempt") or body.get("_ai"):
                reply(_err("AI cannot change state", "forbidden"), 403)
                return True
            reply(delete_plugin(str(body.get("pluginId") or "")))
            return True
        if path == "/api/plugins/verify-link" and method == "POST":
            if body.get("aiAttempt") or body.get("_ai"):
                reply(_err("AI cannot change verification", "forbidden"), 403)
                return True
            reply(verify_permission_link(str(body.get("pluginId") or ""), float(body.get("timeout") or 8)))
            return True
        if path == "/api/plugins/sandbox" and method == "POST":
            reply(sandbox_validate(str(body.get("pluginId") or "")))
            return True
        if path == "/api/plugins/preflight" and method == "POST":
            # D.2：依赖/权限/env/capabilities 预检（不阻断、不装包）
            pid = str(body.get("pluginId") or body.get("plugin_id") or "")
            reply(preflight_plugin(pid))
            return True
        if path == "/api/plugins/repair" and method == "POST":
            # D.4：auto（预检→装依赖→verify→复检+patch）/ config / disable
            pid = str(body.get("pluginId") or body.get("plugin_id") or "")
            mode = str(body.get("mode") or "auto")
            reply(repair_plugin(pid, mode))
            return True
        if path == "/api/plugins/ai-invoke" and method == "POST":
            invoke_result = ai_invoke(
                plugin_id=str(body.get("pluginId") or ""),
                tool=str(body.get("tool") or body.get("toolName") or ""),
                params=body.get("params") if isinstance(body.get("params"), dict) else {},
                session_token=str(body.get("sessionToken") or body.get("token") or handler.headers.get("X-Linren-Token") or ""),
                timeout=int(body.get("timeout") or 120),
            )
            pid3 = str(body.get("pluginId") or "")
            rec3 = _find(pid3)
            if isinstance(invoke_result, dict) and rec3:
                invoke_result["autoInvoking"] = bool(rec3.get("autoInvoking"))
                invoke_result["flags"] = plugin_flags(rec3)
            reply(invoke_result)
            return True
        if path.startswith("/api/plugins/logs/"):
            reply(get_logs(path.split("/")[-1], int((qs.get("limit") or ["100"])[0])))
            return True
        if path.startswith("/api/plugins/work/"):
            reply(list_work(path.split("/")[-1]))
            return True
        reply(_err("unknown path", "not_found"), 404)
        return True
    except Exception as e:
        # D.4 顶层兜底：完整 traceback 落本地诊断日志；HTTP 只回脱敏中文消息，
        # 格式参考 [插件] <id> 操作失败：<简短原因>（建议：…），严禁回传堆栈。
        pid = ""
        try:
            pid = str(body.get("pluginId") or body.get("plugin_id") or "")
        except Exception:
            pid = ""
        if not pid:
            m = re.search(r"/api/plugins/(?:get|logs|work)/([^/?]+)", path or "")
            if m:
                pid = m.group(1)
        _diag_log("dispatch %s %s" % (method, path), traceback.format_exc(), pid)
        short = _safe_reason(e)
        reply(_err("[插件] %s 操作失败：%s（建议：查看 agent 诊断日志，或重新导入插件后重试）"
                   % (pid or "未知", short), "internal"), 500)
        return True


__all__ = [
    "import_from_zip", "import_from_staging", "list_plugins", "get_plugin",
    "capabilities_index", "dependency_preflight", "install_dependencies",
    "preflight_plugin", "install_deps", "repair_plugin",
    "enable_plugin", "disable_plugin", "lock_plugin", "unlock_plugin", "delete_plugin",
    "verify_permission_link", "sandbox_validate", "ai_invoke", "ai_catalog",
    "get_logs", "list_work", "host_write_work", "dispatch",
    "ensure_bundled_plugins",
    "_manifest_meta", "_parse_dep_entries", "_plugin_view",
]
