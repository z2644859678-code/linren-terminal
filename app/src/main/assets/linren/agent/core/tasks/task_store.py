"""R15 TaskStore：任务工作集元数据（task.json）唯一读写入口（工单 7.3 / 8.5）。

职责边界：只写 ``tasks/<task_id>/task.json``；不存完整对话、完整输出、密钥或推理链。
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any, Dict, List, Optional

from .. import atomic, ids, paths
from ..errors import Result, fail, ok
from .models import TASK_STATUSES, new_task, normalize_refs_item, normalize_task, now_ts


def _rel_task(config, task_id: str) -> str:
    return config.task_rel(task_id)


class TaskStore:
    """任务元数据的持久化与版本控制。"""

    def __init__(self, config) -> None:
        self.config = config

    # ------------------------- 内部 -------------------------
    def _resolve_file(self, task_id: Any) -> Path:
        tid = ids.validate_id(task_id, "task_id")
        return paths.safe_task_path(self.config, tid, "task.json")

    def _read(self, task_id: str) -> Dict[str, Any]:
        path = self._resolve_file(task_id)
        if not path.is_file():
            raise FileNotFoundError(str(task_id))
        raw = json.loads(path.read_text(encoding="utf-8"))
        task = normalize_task(raw)
        if task.get("task_id") != task_id:
            raise ValueError("task.json 的 task_id 与目录不一致")
        return task

    def _write(self, task_id: str, task: Dict[str, Any]) -> None:
        path = self._resolve_file(task_id)
        atomic.atomic_write_json(path, task)

    # ------------------------- 公开接口 -------------------------
    def create(
        self,
        goal: Any,
        constraints: Any = None,
        *,
        task_id: Optional[str] = None,
        status: str = "active",
        meta: Optional[Dict[str, Any]] = None,
    ) -> Result:
        """创建任务；显式相同 task_id 的重复创建幂等返回既有任务。"""
        if not isinstance(goal, str) or not goal.strip():
            return fail("INVALID_ARGUMENT", "goal 必须是非空字符串")
        goal = goal.strip()
        if constraints is None:
            constraint_list: List[str] = []
        elif isinstance(constraints, list) and all(isinstance(x, str) for x in constraints):
            constraint_list = [x for x in constraints]
        else:
            return fail("INVALID_ARGUMENT", "constraints 必须是字符串数组或 null")
        if status not in TASK_STATUSES:
            return fail("INVALID_ARGUMENT", "status 非法: %r" % (status,))
        if meta is not None and not isinstance(meta, dict):
            return fail("INVALID_ARGUMENT", "meta 必须是对象")
        if task_id is None:
            tid = ids.new_id("task")
        else:
            try:
                tid = ids.validate_id(task_id, "task_id")
            except ids.InvalidId as exc:
                return fail("INVALID_ARGUMENT", str(exc))
        try:
            path = self._resolve_file(tid)
        except (ids.InvalidId, paths.PathEscaped) as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        try:
            with atomic.locked(path):
                if path.exists():
                    existing = self._read(tid)
                    same = (
                        existing["goal"] == goal
                        and existing["constraints"] == constraint_list
                        and existing["status"] == status
                    )
                    if same:
                        return ok(existing)
                    return fail(
                        "CONFLICT",
                        "task_id 已存在且内容不同: %s" % tid,
                        details={"task_id": tid, "reason": "already_exists"},
                    )
                task = new_task(
                    tid, goal, constraint_list, status=status, meta=meta
                )
                self._write(tid, task)
                return ok(task)
        except OSError as exc:
            return fail(
                "IO_FAILED",
                "任务创建失败（磁盘/权限）: %s" % exc,
                details={"operation": "create", "task_id": tid},
            )

    def get(self, task_id: Any) -> Result:
        try:
            tid = ids.validate_id(task_id, "task_id")
            task = self._read(tid)
            return ok(task)
        except ids.InvalidId as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        except paths.PathEscaped as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        except FileNotFoundError:
            return fail("NOT_FOUND", "任务不存在: %s" % task_id)
        except (ValueError, OSError) as exc:
            return fail(
                "IO_FAILED",
                "任务文件损坏或不可读: %s" % exc,
                details={"task_id": str(task_id), "recoverable": False},
            )

    def list(self, status: Optional[str] = None) -> Result:
        if status is not None and status not in TASK_STATUSES:
            return fail("INVALID_ARGUMENT", "status 非法: %r" % (status,))
        tasks_dir = self.config.tasks_dir
        tasks: List[Dict[str, Any]] = []
        skipped: List[Dict[str, str]] = []
        if tasks_dir.is_dir():
            try:
                names = sorted(os.listdir(tasks_dir))
            except OSError as exc:
                return fail("IO_FAILED", "无法读取任务目录: %s" % exc)
            for name in names:
                if not ids.is_valid_id(name):
                    continue
                p = tasks_dir / name
                if not p.is_dir() or p.is_symlink():
                    continue
                try:
                    task = self._read(name)
                except Exception as exc:  # noqa: BLE001 - 单文件损坏不拖垮全部
                    skipped.append({"task_id": name, "error": str(exc)[:160]})
                    continue
                if status is not None and task.get("status") != status:
                    continue
                tasks.append(task)
        tasks.sort(key=lambda t: (int(t.get("updated_at", 0)), str(t.get("task_id", ""))), reverse=True)
        return ok({"tasks": tasks, "count": len(tasks), "skipped": skipped})

    def update(
        self,
        task_id: Any,
        *,
        goal: Any = None,
        constraints: Any = None,
        open_items: Any = None,
        expected_version: Optional[int] = None,
        refs: Any = None,
        tool_outputs: Any = None,
        summary: Any = None,
        status: Any = None,
        token_estimate: Any = None,
        meta: Any = None,
    ) -> Result:
        """更新任务；``None`` 表示该字段不修改，空列表表示清空。"""
        try:
            tid = ids.validate_id(task_id, "task_id")
        except ids.InvalidId as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        if expected_version is not None and (
            not isinstance(expected_version, int) or isinstance(expected_version, bool)
            or expected_version < 0
        ):
            return fail("INVALID_ARGUMENT", "expected_version 必须是非负整数")
        if goal is not None and (not isinstance(goal, str) or not goal.strip()):
            return fail("INVALID_ARGUMENT", "goal 必须是非空字符串")
        if constraints is not None and (
            not isinstance(constraints, list) or not all(isinstance(x, str) for x in constraints)
        ):
            return fail("INVALID_ARGUMENT", "constraints 必须是字符串数组")
        if open_items is not None and not isinstance(open_items, list):
            return fail("INVALID_ARGUMENT", "open_items 必须是数组")
        if refs is not None:
            if not isinstance(refs, list):
                return fail("INVALID_ARGUMENT", "refs 必须是数组")
            try:
                refs = [normalize_refs_item(x) for x in refs]
            except ValueError as exc:
                return fail("INVALID_ARGUMENT", str(exc))
        if tool_outputs is not None and not isinstance(tool_outputs, list):
            return fail("INVALID_ARGUMENT", "tool_outputs 必须是数组")
        if summary is not None and not isinstance(summary, str):
            return fail("INVALID_ARGUMENT", "summary 必须是字符串")
        if status is not None and status not in TASK_STATUSES:
            return fail("INVALID_ARGUMENT", "status 非法: %r" % (status,))
        if token_estimate is not None and (
            not isinstance(token_estimate, int) or isinstance(token_estimate, bool)
            or token_estimate < 0
        ):
            return fail("INVALID_ARGUMENT", "token_estimate 必须是非负整数")
        if meta is not None and not isinstance(meta, dict):
            return fail("INVALID_ARGUMENT", "meta 必须是对象")
        try:
            path = self._resolve_file(tid)
        except (ids.InvalidId, paths.PathEscaped) as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        try:
            with atomic.locked(path):
                try:
                    current = self._read(tid)
                except FileNotFoundError:
                    return fail("NOT_FOUND", "任务不存在: %s" % tid)
                except (ValueError, json.JSONDecodeError) as exc:
                    return fail("IO_FAILED", "任务文件损坏: %s" % exc,
                                details={"task_id": tid})
                if expected_version is not None and current["version"] != expected_version:
                    return fail(
                        "CONFLICT",
                        "版本冲突：期望 %s，实际 %s" % (expected_version, current["version"]),
                        retryable=True,
                        details={
                            "task_id": tid,
                            "expected_version": expected_version,
                            "actual_version": current["version"],
                        },
                    )
                updated = dict(current)  # 保留未知字段
                changed = False
                if goal is not None:
                    if updated["goal"] != goal.strip():
                        updated["goal"] = goal.strip()
                        changed = True
                if constraints is not None:
                    if updated["constraints"] != list(constraints):
                        updated["constraints"] = list(constraints)
                        changed = True
                if open_items is not None:
                    if updated["open_items"] != list(open_items):
                        updated["open_items"] = list(open_items)
                        changed = True
                if refs is not None:
                    if updated.get("refs") != refs:
                        updated["refs"] = refs
                        changed = True
                if tool_outputs is not None:
                    if updated.get("tool_outputs") != tool_outputs:
                        updated["tool_outputs"] = tool_outputs
                        changed = True
                if summary is not None:
                    if updated.get("summary") != summary:
                        updated["summary"] = summary
                        changed = True
                if status is not None and updated.get("status") != status:
                    updated["status"] = status
                    changed = True
                if token_estimate is not None and updated.get("token_estimate") != token_estimate:
                    updated["token_estimate"] = token_estimate
                    changed = True
                if meta is not None and updated.get("meta") != meta:
                    updated["meta"] = dict(meta)
                    changed = True
                if not changed:
                    return ok(current)  # 幂等：无变化不涨版本
                updated["version"] = int(current["version"]) + 1
                updated["updated_at"] = max(now_ts(), int(current.get("updated_at", 0)))
                self._write(tid, updated)
                return ok(updated)
        except OSError as exc:
            return fail(
                "IO_FAILED",
                "任务更新失败: %s" % exc,
                details={"operation": "update", "task_id": tid},
            )

    def delete(self, task_id: Any) -> Result:
        """删除任务目录与输出；幂等；同时清理引用该任务的上下文缓存。"""
        try:
            tid = ids.validate_id(task_id, "task_id")
        except ids.InvalidId as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        tasks_dir = self.config.tasks_dir
        try:
            tasks_real = Path(os.path.realpath(str(tasks_dir)))
            dir_path = paths.safe_join(tasks_real, tid, field="task_id")
        except paths.PathEscaped as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        # 只允许删 tasks/<id> 这一层，防止越界
        if dir_path.parent != tasks_real or dir_path.name != tid:
            return fail("INVALID_ARGUMENT", "拒绝越界删除")
        if dir_path.is_symlink():
            return fail("INVALID_ARGUMENT", "拒绝通过符号链接删除")
        if not dir_path.exists():
            return ok({"task_id": tid, "deleted": False})
        try:
            with atomic.locked(self._resolve_file(tid)):
                shutil.rmtree(dir_path)
        except OSError as exc:
            return fail("IO_FAILED", "删除任务失败: %s" % exc,
                        details={"task_id": tid, "operation": "delete"})
        self._purge_task_cache(tid)
        return ok({"task_id": tid, "deleted": True})

    def _purge_task_cache(self, task_id: str) -> None:
        cache_dir = self.config.context_cache_dir
        if not cache_dir.is_dir():
            return
        for p in cache_dir.glob("*.json"):
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
            except Exception:  # noqa: BLE001 - 损坏缓存可安全跳过/删除
                try:
                    p.unlink()
                except OSError:
                    pass
                continue
            meta = raw.get("meta") if isinstance(raw, dict) else None
            owner = (meta or {}).get("task_id") if isinstance(meta, dict) else None
            if not owner and isinstance(raw, dict):
                owner = raw.get("task_id")
            if owner == task_id:
                try:
                    p.unlink()
                except OSError:
                    pass
