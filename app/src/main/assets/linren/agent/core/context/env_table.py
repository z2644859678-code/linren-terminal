"""R16 常驻环境表：仅在目录结构 / 工具清单 / 插件启停变化时重建。

* 文本进入静态区（静态区顺序：System Prompt → 能力表 → 环境表），
  结构不变时跨请求、跨实例复用同一份字节内容；
* 状态文件 ``context/env_state.json`` 只存可重建元数据与文本，路径由 Config 派生；
* 结构变化时写一条 ``env_table_rebuild`` 日志（原因、旧哈希、新哈希）。
"""

from __future__ import annotations

import hashlib
import json
import sys
from typing import Any, Dict, List, Optional, Tuple

from .. import atomic
from . import events
from .prompts import ENV_TABLE

ENV_STATE_SCHEMA_VERSION = 1
_MAX_SCAN_ENTRIES = 120


def text_hash(text: str) -> str:
    return hashlib.sha256(str(text).encode("utf-8")).hexdigest()[:16]


def _skip_name(name: str) -> bool:
    return (
        not name
        or name.startswith(".")
        or name.startswith("~")
        or name.startswith("node_modules")
        or name in ("__pycache__", "Thumbs.db")
        or name.endswith(".pyc")
    )


def scan_resource_dirs(config) -> List[str]:
    """扫描允许资源根的目录树（两层，按名字排序），不读取文件正文。"""
    entries: List[str] = []
    for root_rel in config.resource_roots:
        root = config.home / root_rel
        try:
            if not root.is_dir():
                continue
            root_real = root.resolve()
        except OSError:
            continue
        queue: List[Tuple[Any, str, int]] = [(root, root_rel, 0)]
        while queue:
            cur, rel, depth = queue.pop(0)
            try:
                children = sorted(cur.iterdir(), key=lambda p: p.name)
            except OSError:
                continue
            for child in children:
                name = child.name
                if _skip_name(name):
                    continue
                child_rel = rel + "/" + name
                try:
                    if child.is_symlink():
                        # 符号链接只记录名字，不跟随、不扫描目录内容
                        entries.append(child_rel + "@")
                    elif child.is_dir():
                        entries.append(child_rel + "/")
                        if depth < 1:
                            queue.append((child, child_rel, depth + 1))
                    else:
                        entries.append(child_rel)
                except OSError:
                    continue
                if len(entries) >= _MAX_SCAN_ENTRIES:
                    return sorted(entries)
        # 防 symlink/异常导致根目录逃逸的额外保护
        try:
            if not str(root.resolve()).startswith(str(root_real)):
                continue
        except OSError:
            pass
    return sorted(entries)


def env_parts(config) -> Dict[str, Any]:
    dirs = scan_resource_dirs(config)
    tools = sorted(str(t) for t in (getattr(config, "available_tools", None) or []))
    plugins = sorted(str(p) for p in (getattr(config, "enabled_plugins", None) or []))
    return {"dirs": dirs, "tools": tools, "plugins": plugins}


def env_signature(parts: Dict[str, Any]) -> str:
    raw = json.dumps(parts, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


def render_env_table(config, tokenizer, parts: Dict[str, Any]) -> str:
    max_tokens = int(config.env_table_max_tokens)
    dirs: List[str] = list(parts.get("dirs") or [])
    tools: List[str] = list(parts.get("tools") or [])
    plugins: List[str] = list(parts.get("plugins") or [])
    tail: List[str] = []
    tail.append("tools=" + (",".join(tools) if tools else "(none)"))
    if plugins:
        tail.append("plugins=" + ",".join(plugins))

    def compose(n_dirs: int) -> str:
        lines = [ENV_TABLE]
        if dirs:
            shown = dirs[:n_dirs]
            dtext = ",".join(shown)
            if n_dirs < len(dirs) and shown:
                dtext += ",…"
            elif n_dirs == 0 and dirs:
                dtext = "…"
            lines.append("dirs=" + dtext)
        else:
            lines.append("dirs=(none)")
        lines.extend(tail)
        return "\n".join(lines)

    for count in (24, 16, 10, 6, 4, 2, 1, 0):
        text = compose(count)
        if tokenizer.count_text(text) <= max_tokens:
            return text
    # 极端小预算兜底：仍保证不超限
    return tokenizer.truncate("\n".join([ENV_TABLE] + tail), max_tokens)


def _read_state(path) -> Tuple[Optional[Dict[str, Any]], bool]:
    """返回 (state, was_corrupt)。文件不存在返回 (None, False)。"""
    if not path.is_file():
        return None, False
    try:
        obj = atomic.read_json(path)
        if not isinstance(obj, dict) or not isinstance(obj.get("text"), str):
            return None, True
        return obj, False
    except (OSError, ValueError):
        return None, True


def _write_state(config, state: Dict[str, Any]) -> None:
    try:
        path = config.context_env_state_file
        with atomic.locked(path):
            atomic.atomic_write_json(path, state)
    except OSError as exc:
        sys.stderr.write("[linren-agent] env state write failed: %s\n" % type(exc).__name__)


def _change_reason(old_parts: Optional[Dict[str, Any]],
                   new_parts: Dict[str, Any]) -> str:
    if not isinstance(old_parts, dict):
        return "signature_changed"
    reasons: List[str] = []
    for key in ("dirs", "tools", "plugins"):
        if (old_parts.get(key) or []) != (new_parts.get(key) or []):
            reasons.append("%s_changed" % key)
    return "+".join(reasons) if reasons else "signature_changed"


def current_env_table(config, tokenizer, *, task_id: Optional[str] = None,
                      trace_id: Optional[str] = None) -> Dict[str, Any]:
    """返回当前环境表文本；仅结构变化时重建并记录 ``env_table_rebuild``。"""
    parts = env_parts(config)
    signature = env_signature(parts)
    path = config.context_env_state_file
    state, corrupt = _read_state(path)
    text: Optional[str] = None
    rebuilt = False
    reason: Optional[str] = None
    old_hash: Optional[str] = None

    if state is not None:
        old_parts = state.get("parts") if isinstance(state.get("parts"), dict) else {}
        stored_text = state.get("text")
        stored_hash = state.get("env_hash")
        if state.get("signature") == signature and isinstance(stored_text, str):
            if stored_hash is None or text_hash(stored_text) == stored_hash:
                text = stored_text
            else:
                reason = "text_drift"
                old_hash = str(stored_hash)
        else:
            reason = _change_reason(old_parts, parts)
            old_hash = str(state.get("env_hash")) if state.get("env_hash") is not None else None
    elif corrupt:
        reason = "state_corrupt"

    if text is None:
        text = render_env_table(config, tokenizer, parts)
        rebuilt = reason is not None  # initial 生成不算重建日志
        new_hash = text_hash(text)
        new_state = {
            "schema_version": ENV_STATE_SCHEMA_VERSION,
            "signature": signature,
            "parts": parts,
            "env_hash": new_hash,
            "text": text,
            "updated_at": events.now_ts(),
        }
        _write_state(config, new_state)
        if rebuilt:
            events.log_event(
                config,
                events.EVENT_ENV_TABLE_REBUILD,
                reason=reason,
                old_hash=old_hash,
                new_hash=new_hash,
                signature=signature,
                task_id=task_id,
                trace_id=trace_id,
            )
        return {
            "text": text,
            "signature": signature,
            "env_hash": new_hash,
            "parts": parts,
            "rebuilt": rebuilt,
            "reason": reason,
            "old_hash": old_hash,
        }

    # 复用已存文本（跨实例字节级一致）
    env_hash = state.get("env_hash") or text_hash(text)
    return {
        "text": text,
        "signature": signature,
        "env_hash": str(env_hash),
        "parts": parts,
        "rebuilt": False,
        "reason": None,
        "old_hash": None,
    }
