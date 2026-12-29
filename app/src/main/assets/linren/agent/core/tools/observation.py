# -*- coding: utf-8 -*-
"""Normalized tool Observation + hints for agent loop."""
from __future__ import annotations

import os
import re
import shutil
from typing import Any, Dict, List, Optional


def work_root_for(session_id: str) -> str:
    """会话工作区根：与 linren_workspace.session_root / linren-agent._ai_workspace_cwd 保持同一布局。

    default 用全局 work；其余会话在 sessions_base()/<sid>/work（sessions_base 默认是 work 父目录下的
    sessions，可用 HUSK_LINREN_SESSIONS 覆盖）。旧布局 work/sessions/<sid>/work 首次访问时迁移。
    """
    base = os.environ.get("HUSK_LINREN_WORK") or "/root/.linren/work"
    sid = re.sub(r"[^A-Za-z0-9_.-]", "_", str(session_id or "default"))[:64] or "default"
    if sid == "default":
        root = base
    else:
        sess_base = os.environ.get("HUSK_LINREN_SESSIONS")
        if sess_base:
            root = os.path.join(sess_base, sid, "work")
        else:
            root = os.path.join(os.path.dirname(os.path.abspath(base)), "sessions", sid, "work")
        legacy = os.path.join(base, "sessions", sid, "work")
        if not os.path.isdir(root) and os.path.isdir(legacy):
            try:
                os.makedirs(os.path.dirname(root), exist_ok=True)
                shutil.move(legacy, root)
            except OSError:
                pass
    try:
        os.makedirs(root, exist_ok=True)
    except OSError:
        root = base
    return root


def which_bins(names: Optional[List[str]] = None) -> Dict[str, bool]:
    names = names or ["python3", "java", "unzip", "aapt2", "zipalign", "apksigner", "curl", "git"]
    out = {}
    for n in names:
        out[n] = bool(shutil.which(n))
    return out


def hint_for(cmd: str, exit_code: int, stderr: str, stdout: str = "") -> str:
    err = (stderr or "") + "\n" + (stdout or "")
    low = err.lower()
    if exit_code == 127 or "command not found" in low:
        m = re.search(r"([A-Za-z0-9._+-]+):\s*command not found", err, re.I)
        bin_name = m.group(1) if m else "该命令"
        return "环境中未找到 %s。请改用已有工具（如 python3 -c zipfile）或先安装后再试。" % bin_name
    if "no such file or directory" in low or "不是文件或目录" in err:
        return "路径不存在。请确认相对路径位于工作区 work 根下，勿依赖已失效的 cd。"
    if "permission denied" in low:
        return "权限不足。可检查路径是否在工作区内，或换用不需提权的方式。"
    if exit_code != 0 and err.strip():
        return "命令非零退出。请根据 stderr 修正参数，或把多步合并进一次 script 再跑。"
    return ""


def observation(
    *,
    tool: str,
    ok: bool,
    cwd: str,
    exit_code: int = 0,
    stdout: str = "",
    stderr: str = "",
    cmd: str = "",
    artifacts: Optional[List[Any]] = None,
    extra: Optional[Dict[str, Any]] = None,
    max_out: int = 2500,
) -> Dict[str, Any]:
    def trunc(s: str) -> str:
        s = s or ""
        if len(s) > max_out:
            return s[:max_out] + "\n...[truncated]"
        return s

    h = hint_for(cmd, exit_code, stderr, stdout)
    o: Dict[str, Any] = {
        "ok": bool(ok),
        "tool": tool,
        "cwd": cwd,
        "exitCode": int(exit_code),
        "stdout": trunc(stdout),
        "stderr": trunc(stderr),
        "hint": h,
        "artifacts": list(artifacts or []),
    }
    if cmd:
        o["cmd"] = cmd[:500]
    if extra:
        o.update(extra)
    return o


def observation_text(obs: Dict[str, Any]) -> str:
    """Compact text for tool role message back to the model."""
    parts = [
        "ok=%s" % obs.get("ok"),
        "cwd=%s" % obs.get("cwd"),
        "exit=%s" % obs.get("exitCode"),
    ]
    if obs.get("cmd"):
        parts.append("cmd=%s" % obs.get("cmd"))
    if obs.get("hint"):
        parts.append("hint=%s" % obs.get("hint"))
    so = obs.get("stdout") or ""
    se = obs.get("stderr") or ""
    if so:
        parts.append("stdout:\n%s" % so)
    if se:
        parts.append("stderr:\n%s" % se)
    for k, v in (obs or {}).items():
        if k in ("ok", "cwd", "exitCode", "cmd", "hint", "stdout", "stderr", "tool", "artifacts"):
            continue
        if v is None or v == "" or v == []:
            continue
        parts.append("%s=%s" % (k, v if not isinstance(v, (dict, list)) else str(v)[:800]))
    return "\n".join(parts)


def inspect_workspace(session_id: str, depth: int = 2) -> Dict[str, Any]:
    root = work_root_for(session_id)
    files: List[Dict[str, Any]] = []
    try:
        for dirpath, dirnames, filenames in os.walk(root):
            rel_dir = os.path.relpath(dirpath, root)
            level = 0 if rel_dir == "." else rel_dir.count(os.sep) + 1
            if level > depth:
                dirnames[:] = []
                continue
            # skip hidden heavy dirs
            dirnames[:] = [d for d in dirnames if not d.startswith(".")]
            for fn in filenames[:80]:
                if fn.startswith("."):
                    continue
                fp = os.path.join(dirpath, fn)
                rel = fn if rel_dir == "." else os.path.join(rel_dir, fn)
                try:
                    st = os.stat(fp)
                    files.append({"name": fn, "path": rel.replace("\\", "/"), "size": st.st_size, "isDir": False})
                except OSError:
                    pass
            if len(files) >= 120:
                break
    except OSError as e:
        return observation(tool="workspace.inspect", ok=False, cwd=root, exit_code=1, stderr=str(e))

    bins = which_bins()
    disk = {}
    try:
        usage = shutil.disk_usage(root)
        disk = {"total": usage.total, "used": usage.used, "free": usage.free}
    except OSError:
        pass
    return observation(
        tool="workspace.inspect",
        ok=True,
        cwd=root,
        exit_code=0,
        extra={
            "fileCount": len(files),
            "files": files[:100],
            "bins": bins,
            "disk": disk,
        },
    )
