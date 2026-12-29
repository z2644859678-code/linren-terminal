"""R15 TaskWorkspace：任务目录、输出落盘与恢复点（工单 7.4 / 8.6 / 8.7）。

职责边界：只管任务目录内 outputs 与 snapshot；任务元数据一律经 TaskStore 修改。
"""

from __future__ import annotations

import json
import os
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .. import atomic, ids, paths
from ..errors import Result, fail, ok
from .models import (
    SNAPSHOT_SCHEMA_VERSION,
    now_ts,
    normalize_output_ref,
    normalize_refs_item,
)
from .task_store import TaskStore

_ERR_LINE_RE = re.compile(
    r"(error|exception|traceback|failed|failure|fatal|denied|not found|no such file|"
    r"invalid|错误|失败|异常|不存在|拒绝|超时)",
    re.I,
)
_SUMMARY_HEAD = 360
_SUMMARY_TAIL = 360
_SUMMARY_MAX_LINES = 12


def build_summary(content: str, *, exit_code: Optional[int] = None,
                  max_chars: int = 1400) -> str:
    """生成输出摘要：保留退出码、错误关键行、开头与结尾（而非只取前几行）。"""
    text = content if isinstance(content, str) else bytes(content).decode("utf-8", "replace")
    total_chars = len(text)
    lines = text.splitlines()
    header = "exit_code=%s chars=%d lines=%d" % (
        "null" if exit_code is None else exit_code, total_chars, len(lines)
    )
    if total_chars <= max_chars:
        return (header + "\n" + text).strip()
    key_lines: List[str] = []
    seen = set()
    for line in lines:
        if _ERR_LINE_RE.search(line):
            clipped = line.strip()[:220]
            if clipped and clipped not in seen:
                seen.add(clipped)
                key_lines.append(clipped)
                if len(key_lines) >= _SUMMARY_MAX_LINES:
                    break
    if lines:
        last = lines[-1].strip()[:220]
        if last and last not in seen:
            key_lines.append(last)
    parts = [header]
    if key_lines:
        parts.append("关键行:\n" + "\n".join("- " + x for x in key_lines))
    parts.append("开头:\n" + text[:_SUMMARY_HEAD])
    parts.append("…（中间省略 %d 字符）…" % max(0, total_chars - _SUMMARY_HEAD - _SUMMARY_TAIL))
    parts.append("结尾:\n" + text[-_SUMMARY_TAIL:])
    out = "\n".join(parts)
    if len(out) > max_chars + 200:
        out = out[: max_chars + 200]
    return out


class TaskWorkspace:
    """任务工作区：引用、快照、工具输出。"""

    def __init__(self, config, task_store: Optional[TaskStore] = None) -> None:
        self.config = config
        self.tasks = task_store or TaskStore(config)

    # ------------------------- 引用 -------------------------
    def _mutate_refs(self, task_id: str, mutator) -> Result:
        for _ in range(6):
            good, task, err = self.tasks.get(task_id)
            if not good:
                return False, None, err
            refs = [dict(x) for x in task.get("refs", [])]
            new_refs, changed = mutator(refs)
            if not changed:
                return ok({"task_id": task_id, "resources": refs, "changed": False})
            good, updated, err = self.tasks.update(
                task_id, refs=new_refs, expected_version=task["version"]
            )
            if good:
                return ok({
                    "task_id": task_id,
                    "resources": updated.get("refs", []),
                    "changed": True,
                })
            if err and err.get("code") == "CONFLICT":
                continue
            return False, None, err
        return fail("CONFLICT", "引用更新并发冲突，请重试", retryable=True,
                    details={"task_id": task_id})

    def attach_resource(self, task_id: Any, resource_id: Any, *, level: Any = 0,
                        note: Any = "") -> Result:
        try:
            tid = ids.validate_id(task_id, "task_id")
            rid = paths.validate_relative_path(resource_id, field="resource_id")
        except (ids.InvalidId, paths.PathEscaped) as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        if level not in (0, 1, 2) or isinstance(level, bool):
            return fail("INVALID_ARGUMENT", "level 仅允许 0/1/2")
        if not isinstance(note, str):
            return fail("INVALID_ARGUMENT", "note 必须是字符串")

        def mutate(refs: List[Dict[str, Any]]):
            for i, ref in enumerate(refs):
                if ref.get("resource_id") == rid:
                    if ref.get("level") == int(level) and ref.get("note", "") == note:
                        return refs, False
                    refs[i] = dict(ref, level=int(level), note=note)
                    return refs, True
            refs.append(normalize_refs_item({
                "resource_id": rid, "level": int(level), "note": note,
                "attached_at": now_ts(),
            }))
            return refs, True

        return self._mutate_refs(tid, mutate)

    def detach_resource(self, task_id: Any, resource_id: Any) -> Result:
        try:
            tid = ids.validate_id(task_id, "task_id")
            rid = paths.validate_relative_path(resource_id, field="resource_id")
        except (ids.InvalidId, paths.PathEscaped) as exc:
            return fail("INVALID_ARGUMENT", str(exc))

        def mutate(refs: List[Dict[str, Any]]):
            kept = [r for r in refs if r.get("resource_id") != rid]
            return kept, len(kept) != len(refs)

        return self._mutate_refs(tid, mutate)

    def list_resources(self, task_id: Any) -> Result:
        good, task, err = self.tasks.get(task_id)
        if not good:
            return False, None, err
        return ok({"task_id": task["task_id"], "resources": task.get("refs", [])})

    # ------------------------- 恢复点 -------------------------
    def save_snapshot(self, task_id: Any, payload: Any) -> Result:
        try:
            tid = ids.validate_id(task_id, "task_id")
        except ids.InvalidId as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        if not isinstance(payload, dict):
            return fail("INVALID_ARGUMENT", "snapshot payload 必须是对象")
        good, _task, err = self.tasks.get(tid)
        if not good:
            return False, None, err
        if "schema_version" in payload and payload.get("schema_version") != SNAPSHOT_SCHEMA_VERSION:
            return fail("INVALID_ARGUMENT", "schema_version 仅支持 1")
        if "task_id" in payload and payload.get("task_id") != tid:
            return fail("INVALID_ARGUMENT", "snapshot.task_id 与目标任务不一致")
        data = dict(payload)
        data["schema_version"] = SNAPSHOT_SCHEMA_VERSION
        data["task_id"] = tid
        data.setdefault("saved_at", now_ts())
        try:
            json.dumps(data, ensure_ascii=False)
            snap_path = paths.safe_task_path(self.config, tid, "snapshot.json")
            prev_path = paths.safe_task_path(self.config, tid, "snapshot.prev.json")
        except (TypeError, ValueError, paths.PathEscaped) as exc:
            return fail("INVALID_ARGUMENT", "snapshot 无法序列化或路径非法: %s" % exc)
        try:
            with atomic.locked(snap_path):
                backed_up = atomic.atomic_write_json_with_backup(snap_path, prev_path, data)
        except OSError as exc:
            return fail("IO_FAILED", "恢复点写入失败: %s" % exc,
                        details={"operation": "save_snapshot", "task_id": tid})
        return ok({
            "task_id": tid,
            "snapshot_path": self.config.snapshot_rel(tid),
            "prev_path": self.config.rel("tasks", tid, "snapshot.prev.json"),
            "backed_up": bool(backed_up),
            "schema_version": SNAPSHOT_SCHEMA_VERSION,
        })

    def _read_snapshot_file(self, path: Path) -> Dict[str, Any]:
        if not path.is_file():
            raise FileNotFoundError(str(path))
        raw = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(raw, dict):
            raise ValueError("snapshot 顶层必须是对象")
        if raw.get("schema_version") != SNAPSHOT_SCHEMA_VERSION:
            raise ValueError("snapshot schema_version 不支持")
        return raw

    def load_snapshot(self, task_id: Any) -> Result:
        try:
            tid = ids.validate_id(task_id, "task_id")
            snap_path = paths.safe_task_path(self.config, tid, "snapshot.json")
            prev_path = paths.safe_task_path(self.config, tid, "snapshot.prev.json")
        except (ids.InvalidId, paths.PathEscaped) as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        main_err = None
        if snap_path.is_file():
            try:
                data = self._read_snapshot_file(snap_path)
                return ok({"task_id": tid, "snapshot": data, "recovered_from": "main",
                           "warnings": []})
            except Exception as exc:  # noqa: BLE001
                main_err = str(exc)[:200]
        if prev_path.is_file():
            try:
                data = self._read_snapshot_file(prev_path)
                warnings = ["主 snapshot 不可用，已回退到 snapshot.prev.json"]
                if main_err:
                    warnings.append("主文件错误: %s" % main_err)
                return ok({"task_id": tid, "snapshot": data, "recovered_from": "prev",
                           "warnings": warnings})
            except Exception as exc:  # noqa: BLE001
                prev_err = str(exc)[:200]
                return fail(
                    "IO_FAILED",
                    "恢复点主文件与备份均损坏，拒绝静默清空: %s" % prev_err,
                    details={
                        "task_id": tid, "recoverable": True,
                        "snapshot_path": self.config.snapshot_rel(tid),
                        "prev_path": self.config.rel("tasks", tid, "snapshot.prev.json"),
                        "main_error": main_err, "prev_error": prev_err,
                    },
                )
        if main_err:
            return fail(
                "IO_FAILED", "恢复点损坏且没有可用备份: %s" % main_err,
                details={"task_id": tid, "recoverable": True, "prev_present": False},
            )
        return fail("NOT_FOUND", "任务没有恢复点: %s" % tid)

    # ------------------------- 工具输出 -------------------------
    def save_output(self, task_id: Any, *, content: Any, source: Any,
                    metadata: Optional[Dict[str, Any]] = None) -> Result:
        try:
            tid = ids.validate_id(task_id, "task_id")
        except ids.InvalidId as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        if isinstance(content, str):
            data = content.encode("utf-8")
        elif isinstance(content, (bytes, bytearray)):
            data = bytes(content)
        else:
            return fail("INVALID_ARGUMENT", "content 必须是字符串或字节")
        if not isinstance(source, str) or not source.strip():
            return fail("INVALID_ARGUMENT", "source 必须是非空字符串")
        if metadata is not None and not isinstance(metadata, dict):
            return fail("INVALID_ARGUMENT", "metadata 必须是对象")
        meta = dict(metadata or {})
        good, _task, err = self.tasks.get(tid)
        if not good:
            return False, None, err
        oid = ids.new_id("out")
        try:
            raw_path = paths.safe_task_path(self.config, tid, "outputs", oid + ".txt")
            meta_path = paths.safe_task_path(self.config, tid, "outputs", oid + ".meta.json")
        except paths.PathEscaped as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        exit_code = meta.get("exit_code")
        if exit_code is not None and not isinstance(exit_code, int):
            exit_code = None
        truncated = bool(meta.get("truncated", False))
        total_bytes = len(data)
        summary_available = True
        provided_summary = meta.get("summary")
        try:
            if isinstance(provided_summary, str) and provided_summary:
                summary = provided_summary
            else:
                text = data.decode("utf-8", "replace")
                summary = build_summary(text, exit_code=exit_code)
        except Exception:  # noqa: BLE001 - 摘要失败标记不可用，不伪造
            summary = ""
            summary_available = False
        try:
            with atomic.locked(raw_path):
                atomic.atomic_write_bytes(raw_path, data)
                size_now = os.stat(raw_path).st_size
                if size_now != total_bytes:
                    return fail(
                        "IO_FAILED", "输出落盘大小校验失败: %d != %d" % (size_now, total_bytes),
                        details={"task_id": tid, "output_id": oid},
                    )
                ref = {
                    "output_id": oid,
                    "path": self.config.output_rel(tid, oid),
                    "summary": summary,
                    "source": source.strip(),
                    "total_bytes": total_bytes,
                    "truncated": truncated,
                    "exit_code": exit_code,
                    "created_at": now_ts(),
                    "summary_available": summary_available,
                }
                extra = {}
                for k, v in meta.items():
                    if k not in ref and k not in ("summary", "truncated", "exit_code", "output_id"):
                        try:
                            json.dumps({k: v}, ensure_ascii=False)
                            extra[k] = v
                        except (TypeError, ValueError):
                            pass
                if extra:
                    ref["metadata"] = extra
                atomic.atomic_write_json(meta_path, ref)
        except OSError as exc:
            return fail("IO_FAILED", "输出落盘失败: %s" % exc,
                        details={"task_id": tid, "operation": "save_output"})
        self._record_tool_output(tid, ref)
        return ok(ref)

    def _record_tool_output(self, task_id: str, ref: Dict[str, Any]) -> None:
        """把输出摘要+指针登记进任务工作集（失败不影响输出已落盘的事实）。"""
        entry = {
            "output_id": ref.get("output_id"),
            "path": ref.get("path"),
            "summary": str(ref.get("summary") or "")[:500],
            "source": ref.get("source"),
            "total_bytes": ref.get("total_bytes"),
            "truncated": ref.get("truncated"),
            "exit_code": ref.get("exit_code"),
            "created_at": ref.get("created_at"),
        }
        for _ in range(5):
            good, task, _err = self.tasks.get(task_id)
            if not good:
                return
            items = list(task.get("tool_outputs") or [])
            if any(isinstance(x, dict) and x.get("output_id") == entry["output_id"] for x in items):
                return
            items.append(entry)
            items = items[-30:]
            good, _updated, uerr = self.tasks.update(
                task_id, tool_outputs=items, expected_version=task["version"]
            )
            if good:
                return
            if uerr and uerr.get("code") == "CONFLICT":
                continue
            return

    def read_output(self, task_id: Any, output_id: Any, *, offset: Any = 0,
                    limit: Any = None) -> Result:
        try:
            tid = ids.validate_id(task_id, "task_id")
            oid = ids.validate_id(output_id, "output_id")
        except ids.InvalidId as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        if not isinstance(offset, int) or isinstance(offset, bool) or offset < 0:
            return fail("INVALID_ARGUMENT", "offset 必须是非负整数")
        if limit is not None and (
            not isinstance(limit, int) or isinstance(limit, bool) or limit < 0
        ):
            return fail("INVALID_ARGUMENT", "limit 必须是非负整数或 null")
        try:
            raw_path = paths.safe_task_path(self.config, tid, "outputs", oid + ".txt")
        except paths.PathEscaped as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        if not raw_path.is_file():
            return fail("NOT_FOUND", "输出不存在: %s" % oid)
        try:
            total = os.stat(raw_path).st_size
            if offset >= total:
                return ok({
                    "output_id": oid, "content": "", "offset": offset,
                    "next_offset": offset, "total_bytes": total, "bytes_read": 0,
                    "eof": True, "truncated": False,
                })
            want = None if limit is None else min(limit, total - offset)
            with open(raw_path, "rb") as fh:
                fh.seek(offset)
                chunk = fh.read(want) if want is not None else fh.read()
        except OSError as exc:
            return fail("IO_FAILED", "读取输出失败: %s" % exc,
                        details={"task_id": tid, "output_id": oid})
        content = chunk.decode("utf-8", "replace")
        next_offset = offset + len(chunk)
        return ok({
            "output_id": oid, "content": content, "offset": offset,
            "next_offset": next_offset, "total_bytes": total,
            "bytes_read": len(chunk), "eof": next_offset >= total,
            "truncated": next_offset < total,
        })

    def get_output_meta(self, task_id: Any, output_id: Any) -> Result:
        try:
            tid = ids.validate_id(task_id, "task_id")
            oid = ids.validate_id(output_id, "output_id")
            meta_path = paths.safe_task_path(self.config, tid, "outputs", oid + ".meta.json")
        except (ids.InvalidId, paths.PathEscaped) as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        if not meta_path.is_file():
            return fail("NOT_FOUND", "输出元数据不存在: %s" % oid)
        try:
            raw = json.loads(meta_path.read_text(encoding="utf-8"))
            return ok(normalize_output_ref(raw))
        except (ValueError, OSError) as exc:
            return fail("IO_FAILED", "输出元数据损坏: %s" % exc,
                        details={"task_id": tid, "output_id": oid})

    def list_outputs(self, task_id: Any) -> Result:
        try:
            tid = ids.validate_id(task_id, "task_id")
            good, _task, err = self.tasks.get(tid)
            if not good:
                return False, None, err
            out_dir = paths.safe_task_path(self.config, tid, "outputs")
        except (ids.InvalidId, paths.PathEscaped) as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        items: List[Dict[str, Any]] = []
        if out_dir.is_dir():
            for meta_path in sorted(out_dir.glob("*.meta.json")):
                try:
                    raw = json.loads(meta_path.read_text(encoding="utf-8"))
                    items.append(normalize_output_ref(raw))
                except Exception:  # noqa: BLE001 - 损坏项跳过不拖垮列表
                    continue
        items.sort(key=lambda x: int(x.get("created_at", 0)), reverse=True)
        return ok({"task_id": tid, "outputs": items, "count": len(items)})

    def read_output_by_path(self, task_id: Any, output_path: Any, *,
                            offset: Any = 0, limit: Any = None) -> Result:
        """按相对 LINREN_HOME 的 output_path 读取完整输出。"""
        try:
            tid = ids.validate_id(task_id, "task_id")
            rel = paths.validate_relative_path(output_path, field="output_path")
        except (ids.InvalidId, paths.PathEscaped) as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        out_dir_rel = self.config.rel("tasks", tid, "outputs")
        if not rel.startswith(out_dir_rel + "/") or not rel.endswith(".txt"):
            return fail("INVALID_ARGUMENT", "output_path 不在该任务 outputs 目录内")
        oid = rel[len(out_dir_rel) + 1:-4]
        try:
            ids.validate_id(oid, "output_id")
        except ids.InvalidId:
            return fail("INVALID_ARGUMENT", "output_path 非法")
        return self.read_output(tid, oid, offset=offset, limit=limit)
