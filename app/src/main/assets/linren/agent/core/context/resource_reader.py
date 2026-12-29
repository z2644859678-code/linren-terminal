"""R15 ResourceReader：L0 / L1 / L2 三级读取与摘要缓存（工单 3 / 7.5 / 8.8）。

* L0：资源名、用途、更新时间（~百 Token）
* L1：结构摘要 / 关键字段（默认上限 2000 Token，缓存）
* L2：完整内容（支持按字节偏移读取）
* 只读原文；缓存只存可重建摘要，损坏/失效自动删除并重建。
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from pathlib import Path
from typing import Any, Dict, Optional, Tuple

from .. import atomic, paths
from ..errors import Result, fail, ok
from .resource_index import EXCLUDED_EXTS, ResourceIndex
from .token_counter import TokenCounter

CACHE_SCHEMA = 1
_HEADING_RE = re.compile(r"^\s{0,3}#{1,6}\s+(.+?)\s*$")
_KV_RE = re.compile(r"^\s*(?:[-*]\s*)?([\w\u4e00-\u9fff][\w\u4e00-\u9fff .\-]{0,29})\s*[:：]\s*(.*)$")
_DEF_RE = re.compile(r"^\s*(?:def|class|function|async def)\s+\w+")
_BINARY_EXT = EXCLUDED_EXTS


def _is_binary(name: str, data: bytes) -> bool:
    if Path(name).suffix.lower() in _BINARY_EXT:
        return True
    return b"\x00" in data[:4096]


def summarize_text_for_l1(name: str, text: str, *, max_tokens: int,
                         counter: Optional[TokenCounter] = None) -> str:
    """生成 L1 结构摘要（标题/关键字段/结构/摘录），受 max_tokens 约束。"""
    counter = counter or TokenCounter()
    lines = text.splitlines()
    total_lines = len(lines)
    total_chars = len(text)
    parts = ["资源摘要: %s（%d 行 / %d 字符）" % (name, total_lines, total_chars)]

    # JSON 结构化摘要
    stripped = text.lstrip()
    if stripped.startswith("{") or stripped.startswith("["):
        try:
            obj = json.loads(text)
            if isinstance(obj, dict):
                keys = list(obj.keys())[:20]
                parts.append("JSON 对象键(%d): %s" % (len(obj), ", ".join(map(str, keys))))
            elif isinstance(obj, list):
                parts.append("JSON 数组长度=%d" % len(obj))
                if obj and isinstance(obj[0], dict):
                    parts.append("首项键: %s" % ", ".join(map(str, list(obj[0].keys())[:12])))
            # 已得到结构，再补一段摘录
            parts.append("摘录:\n" + text[:260])
            out = "\n".join(parts)
            return counter.truncate(out, max_tokens)
        except Exception:  # noqa: BLE001
            pass

    # CSV / TSV
    if name.lower().endswith((".csv", ".tsv")):
        sep = "\t" if name.lower().endswith(".tsv") else ","
        if lines:
            cols = [c.strip() for c in lines[0].split(sep)][:20]
            parts.append("表格列(%d): %s" % (len(cols), ", ".join(cols)))
            parts.append("数据行: %d" % max(0, total_lines - 1))

    headings = []
    keys = []
    defs = []
    for line in lines[:400]:
        m = _HEADING_RE.match(line)
        if m and len(headings) < 10:
            headings.append("- " + m.group(1)[:80])
            continue
        if len(defs) < 10 and _DEF_RE.match(line):
            defs.append("- " + line.strip()[:100])
            continue
        if len(keys) < 12:
            m2 = _KV_RE.match(line)
            if m2 and len(line) <= 160:
                keys.append("- %s: %s" % (m2.group(1).strip(), m2.group(2).strip()[:80]))
    if headings:
        parts.append("标题结构:\n" + "\n".join(headings))
    if defs:
        parts.append("定义结构:\n" + "\n".join(defs))
    if keys:
        parts.append("关键字段:\n" + "\n".join(keys))
    parts.append("摘录:\n" + text[:300])
    out = "\n".join(parts)
    return counter.truncate(out, max_tokens)


def clear_context_cache(config) -> Dict[str, Any]:
    """只清 ``cache/context/``；不删原始输出与索引。"""
    cache_dir = config.context_cache_dir
    removed = 0
    failed = 0
    if cache_dir.is_dir():
        for p in cache_dir.iterdir():
            if p.is_file() and p.name.endswith(".json"):
                try:
                    p.unlink()
                    removed += 1
                except OSError:
                    failed += 1
    return {"removed": removed, "failed": failed, "cache_dir": config.rel("cache", "context")}


class ResourceReader:
    """三级读取入口；不改任务状态，不改索引，只在 cache/context 写摘要缓存。"""

    def __init__(self, config, index: Optional[ResourceIndex] = None,
                 counter: Optional[TokenCounter] = None) -> None:
        self.config = config
        self.index = index or ResourceIndex(config)
        self.counter = counter or TokenCounter()

    # ------------------------- 缓存 -------------------------
    def _cache_key(self, resource_id: str, version: str, level: int) -> str:
        raw = "|".join([
            resource_id, version, "L%d" % level, "cfg=" + self.config.config_version,
            "schema=%d" % CACHE_SCHEMA,
        ])
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:24]

    def _cache_read(self, key: str, resource_id: str, version: str) -> Optional[Dict[str, Any]]:
        path = self.config.cache_context_file(key)
        if not path.is_file():
            return None
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            valid = (
                isinstance(raw, dict)
                and raw.get("key") == key
                and raw.get("resource_id") == resource_id
                and raw.get("version") == version
                and raw.get("level") == 1
                and raw.get("config_version") == self.config.config_version
                and isinstance(raw.get("summary"), str)
            )
            if not valid:
                raise ValueError("cache schema/version mismatch")
            return raw
        except Exception:  # noqa: BLE001 - 损坏缓存自动删项重建
            try:
                path.unlink()
            except OSError:
                pass
            return None

    def _cache_write(self, key: str, resource_id: str, version: str,
                     summary: str, tokens: int) -> None:
        path = self.config.cache_context_file(key)
        payload = {
            "schema_version": CACHE_SCHEMA,
            "key": key,
            "resource_id": resource_id,
            "version": version,
            "level": 1,
            "config_version": self.config.config_version,
            "created_at": int(time.time()),
            "summary": summary,
            "tokens": int(tokens),
            "meta": {"kind": "resource_summary"},
        }
        try:
            atomic.atomic_write_json(path, payload)
        except OSError:
            pass  # 缓存写入失败不影响读取

    # ------------------------- 读取 -------------------------
    def _resolve(self, resource_id: str) -> Optional[Path]:
        try:
            candidate = paths.safe_join(self.config.home, resource_id, field="resource_id")
        except paths.PathEscaped:
            return None
        for root in self.config.resource_root_dirs():
            root_real = Path(os.path.realpath(str(root)))
            if paths.is_within(root_real, candidate):
                return candidate
        return None

    def read(self, resource_id: Any, *, level: Any, offset: Any = 0,
             limit: Any = None) -> Result:
        try:
            rid = paths.validate_relative_path(resource_id, field="resource_id")
        except paths.PathEscaped as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        if level not in (0, 1, 2) or isinstance(level, bool):
            return fail("INVALID_ARGUMENT", "level 仅允许 0/1/2")
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            return fail("INVALID_ARGUMENT", "offset 必须是非负整数")
        if limit is not None and (
            not isinstance(limit, int) or isinstance(limit, bool) or limit < 0
        ):
            return fail("INVALID_ARGUMENT", "limit 必须是非负整数或 null")
        good, entry, err = self.index.get(rid)
        if not good:
            return False, None, err
        full = self._resolve(rid)
        if full is None:
            return fail("INVALID_ARGUMENT", "资源不在允许范围内: %s" % rid)
        if not full.is_file():
            return fail("NOT_FOUND", "资源文件不存在: %s" % rid)
        try:
            data = full.read_bytes()
            st = full.stat()
        except OSError as exc:
            return fail("IO_FAILED", "资源读取失败: %s" % exc,
                        details={"resource_id": rid})
        version = hashlib.sha256(data).hexdigest()[:16]
        binary = _is_binary(rid, data)
        base = {
            "resource_id": rid,
            "name": Path(rid).name,
            "level": int(level),
            "version": version,
            "indexed_version": entry.get("version"),
            "stale": version != entry.get("version"),
            "size": len(data),
            "updated_at": int(st.st_mtime),
            "purpose": entry.get("purpose") or "",
        }
        if level == 0:
            base["kind"] = "binary" if binary else "text"
            base["l0_text"] = "%s | 用途: %s | 更新: %d | 大小: %dB" % (
                rid, base["purpose"] or Path(rid).name, base["updated_at"], base["size"])
            return ok(base)
        if binary:
            base.update({
                "kind": "binary", "injectable": False,
                "note": "非文本资源，不按文本注入",
            })
            if level == 1:
                base.update({"summary": "", "summary_available": False, "tokens": 0,
                             "cached": False})
            else:
                base.update({"content": "", "total_bytes": len(data), "bytes_read": 0,
                             "next_offset": offset, "eof": True, "truncated": False})
            return ok(base)
        text = data.decode("utf-8", "replace")
        if level == 1:
            key = self._cache_key(rid, version, 1)
            cached = self._cache_read(key, rid, version)
            if cached is not None:
                base.update({
                    "kind": "text", "injectable": True,
                    "summary": cached.get("summary", ""),
                    "tokens": int(cached.get("tokens", 0)),
                    "summary_available": True, "cached": True,
                })
                return ok(base)
            summary = summarize_text_for_l1(
                base["name"], text, max_tokens=self.config.l1_summary_max_tokens,
                counter=self.counter,
            )
            tokens = self.counter.count_text(summary)
            self._cache_write(key, rid, version, summary, tokens)
            base.update({
                "kind": "text", "injectable": True,
                "summary": summary, "tokens": tokens,
                "summary_available": True, "cached": False,
            })
            return ok(base)
        # level == 2
        total = len(data)
        if offset >= total:
            chunk = b""
        else:
            end = total if limit is None else min(total, offset + limit)
            chunk = data[offset:end]
        content = chunk.decode("utf-8", "replace")
        next_offset = offset + len(chunk)
        base.update({
            "kind": "text", "injectable": True,
            "content": content, "total_bytes": total,
            "bytes_read": len(chunk), "next_offset": next_offset,
            "eof": next_offset >= total, "truncated": next_offset < total,
            "offset": offset,
        })
        return ok(base)
