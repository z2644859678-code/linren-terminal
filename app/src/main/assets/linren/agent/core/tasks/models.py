"""R15 任务模型（Task / OutputRef / Snapshot 结构）。"""

from __future__ import annotations

import time
from typing import Any, Dict, List, Optional

TASK_STATUSES = ("active", "paused", "completed", "archived")
SNAPSHOT_SCHEMA_VERSION = 1
SNAPSHOT_MAX_BYTES = 512 * 1024  # 快照仅存结构化记录，不是完整输出副本

_REQUIRED_FIELDS = (
    "task_id",
    "version",
    "status",
    "goal",
    "constraints",
    "refs",
    "open_items",
    "summary",
    "token_estimate",
    "created_at",
    "updated_at",
)


def now_ts() -> int:
    """统一 Unix 秒（UTC）。"""
    return int(time.time())


def new_task(
    task_id: str,
    goal: str,
    constraints: Optional[List[str]] = None,
    *,
    status: str = "active",
    created_at: Optional[int] = None,
    meta: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    ts = now_ts() if created_at is None else int(created_at)
    task: Dict[str, Any] = {
        "task_id": task_id,
        "version": 0,
        "status": status,
        "goal": goal,
        "constraints": list(constraints) if constraints is not None else [],
        "refs": [],
        "open_items": [],
        "tool_outputs": [],
        "summary": "",
        "token_estimate": 0,
        "created_at": ts,
        "updated_at": ts,
    }
    if meta:
        task["meta"] = dict(meta)
    return task


def normalize_task(raw: Any) -> Dict[str, Any]:
    """校验并补齐 Task；未知字段原样保留（工单 8.5）。"""
    if not isinstance(raw, dict):
        raise ValueError("task.json 顶层必须是对象")
    out: Dict[str, Any] = dict(raw)  # 保留未知字段
    for field in _REQUIRED_FIELDS:
        if field not in out:
            raise ValueError("task.json 缺少字段: %s" % field)
    if not isinstance(out["goal"], str):
        raise ValueError("goal 必须是字符串")
    if not isinstance(out["constraints"], list) or not all(
        isinstance(x, str) for x in out["constraints"]
    ):
        raise ValueError("constraints 必须是字符串数组")
    if not isinstance(out["refs"], list):
        raise ValueError("refs 必须是数组")
    if not isinstance(out["open_items"], list):
        raise ValueError("open_items 必须是数组")
    if "tool_outputs" not in out:
        out["tool_outputs"] = []
    if not isinstance(out["tool_outputs"], list):
        raise ValueError("tool_outputs 必须是数组")
    if not isinstance(out["summary"], str):
        raise ValueError("summary 必须是字符串")
    if not isinstance(out["status"], str):
        raise ValueError("status 必须是字符串")
    for num in ("version", "token_estimate", "created_at", "updated_at"):
        if not isinstance(out[num], int) or isinstance(out[num], bool):
            raise ValueError("%s 必须是整数" % num)
    return out


def normalize_refs_item(item: Any) -> Dict[str, Any]:
    if not isinstance(item, dict):
        raise ValueError("ref 必须是对象")
    rid = item.get("resource_id")
    if not isinstance(rid, str) or not rid.strip():
        raise ValueError("ref.resource_id 必须是非空字符串")
    level = item.get("level", 0)
    if level not in (0, 1, 2) or isinstance(level, bool):
        raise ValueError("ref.level 仅允许 0/1/2")
    note = item.get("note", "")
    if not isinstance(note, str):
        raise ValueError("ref.note 必须是字符串")
    out: Dict[str, Any] = dict(item)
    out["resource_id"] = rid
    out["level"] = int(level)
    out["note"] = note
    out.setdefault("attached_at", now_ts())
    return out


def normalize_output_ref(raw: Any) -> Dict[str, Any]:
    if not isinstance(raw, dict):
        raise ValueError("output meta 必须是对象")
    out: Dict[str, Any] = dict(raw)
    for field in ("output_id", "path", "source"):
        if not isinstance(out.get(field), str):
            raise ValueError("OutputRef.%s 必须是字符串" % field)
    for num in ("total_bytes", "created_at"):
        if not isinstance(out.get(num), int) or isinstance(out.get(num), bool):
            raise ValueError("OutputRef.%s 必须是整数" % num)
    if not isinstance(out.get("truncated"), bool):
        raise ValueError("OutputRef.truncated 必须是布尔值")
    if out.get("exit_code") is not None and not isinstance(out.get("exit_code"), int):
        raise ValueError("OutputRef.exit_code 必须是整数或 null")
    if not isinstance(out.get("summary"), str):
        raise ValueError("OutputRef.summary 必须是字符串")
    return out
