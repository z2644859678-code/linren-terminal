"""R15-07 旧会话只读迁移：首次读取时生成任务索引，不改写原会话文件。

旧会话位于 ``$LINREN_HOME/work/sessions/<sid>/ai-memory.json``（可配置
``legacy_sessions_rel``）。迁移只读原文件，把它映射成任务工作集与
``tasks/legacy_index.json`` 索引；原文件字段语义、原聊天记录均保持不动。
迁移失败（JSON 损坏/权限不足）时记录错误并保留兼容只读读取入口，不清空原文。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .. import atomic, ids, paths
from ..errors import Result, fail, ok
from .models import now_ts
from .task_store import TaskStore

LEGACY_INDEX_SCHEMA_VERSION = 1
_MAX_SUMMARY_CHARS = 1600
_MAX_FACTS = 30


def _one_line(text: Any, limit: int = 200) -> str:
    s = " ".join(str(text or "").split())
    if len(s) > limit:
        s = s[: limit - 1].rstrip() + "…"
    return s


def _goal_from_memory(facts: List[str], summary: str, sid: str) -> str:
    if summary:
        for line in summary.splitlines():
            line = line.strip().lstrip("#").strip()
            if line:
                return _one_line(line, 200)
    if facts:
        return _one_line(facts[0], 200)
    return "旧会话 %s" % sid


class LegacySessionMigrator:
    """旧会话 -> 任务工作集（只读迁移，幂等）。"""

    def __init__(self, config, task_store: Optional[TaskStore] = None) -> None:
        self.config = config
        self.tasks = task_store or TaskStore(config)

    # ------------------------- 路径 -------------------------
    @property
    def sessions_dir(self) -> Path:
        try:
            rel = paths.validate_relative_path(
                str(self.config.legacy_sessions_rel or "work/sessions"),
                field="legacy_sessions_rel",
            )
            return paths.safe_join(self.config.home, rel, field="legacy_sessions_rel")
        except paths.PathEscaped:
            return self.config.home / "work" / "sessions"

    def index_file(self) -> Path:
        return paths.safe_join(self.config.home, "tasks", "legacy_index.json",
                               field="legacy_index")

    def _session_dir(self, sid: str) -> Optional[Path]:
        if not isinstance(sid, str) or not sid or "/" in sid or "\\" in sid or ".." in sid:
            return None
        try:
            base = self.sessions_dir
            if not base.is_dir():
                return None
            candidate = base / sid
            if candidate.is_symlink() or not candidate.is_dir():
                return None
            base_real = base.resolve()
            if base_real not in candidate.resolve().parents:
                return None
            return candidate
        except OSError:
            return None

    def legacy_sessions(self) -> List[str]:
        base = self.sessions_dir
        found: List[str] = []
        if not base.is_dir():
            return found
        try:
            entries = sorted(base.iterdir(), key=lambda p: p.name)
        except OSError:
            return found
        for entry in entries:
            try:
                if entry.is_symlink() or not entry.is_dir():
                    continue
            except OSError:
                continue
            sid = entry.name
            if sid and "/" not in sid and "\\" not in sid and sid not in (".", ".."):
                found.append(sid)
        return found

    def has_legacy(self, sid: str) -> bool:
        d = self._session_dir(sid)
        if d is None:
            return False
        try:
            return d.is_dir()
        except OSError:
            return False

    # ------------------------- 兼容只读读取 -------------------------
    def _memory_file(self, sid: str) -> Optional[Path]:
        d = self._session_dir(sid)
        if d is None:
            return None
        p = d / "ai-memory.json"
        if p.is_symlink() or not p.is_file():
            return None
        return p

    def read_legacy_memory(self, sid: str) -> Result:
        """兼容读取旧会话 ai-memory.json（只读，不修改任何文件）。"""
        if not isinstance(sid, str) or not sid:
            return fail("INVALID_ARGUMENT", "session_id 必须是非空字符串")
        p = self._memory_file(sid)
        rel = self.config.rel(self.config.legacy_sessions_rel, sid, "ai-memory.json")
        if p is None:
            return fail("NOT_FOUND", "旧会话记忆不存在: %s" % sid)
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(raw, dict):
                raise ValueError("ai-memory.json 顶层必须是对象")
        except (OSError, ValueError) as exc:
            return fail(
                "IO_FAILED", "旧会话记忆读取失败（保留原文件可回退）: %s" % exc,
                details={"session_id": sid, "source": rel, "fallback": "compat_read"},
            )
        facts = raw.get("facts")
        facts_list = [str(x) for x in facts if str(x or "").strip()] if isinstance(facts, list) else []
        summary = raw.get("summary")
        summary_text = summary if isinstance(summary, str) else ""
        updated = raw.get("updatedAt")
        return ok({
            "session_id": sid,
            "source": rel,
            "facts": facts_list[:120],
            "summary": summary_text[:12000],
            "updated_at": updated if isinstance(updated, (int, float)) else 0,
            "legacy": True,
        })

    # ------------------------- 索引 -------------------------
    def _load_index(self) -> Dict[str, Any]:
        p = self.index_file()
        empty = {"schema_version": LEGACY_INDEX_SCHEMA_VERSION, "updated_at": 0, "sessions": {}}
        if not p.is_file():
            return empty
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or not isinstance(raw.get("sessions"), dict):
                return empty
        except (OSError, ValueError):
            # 索引损坏不影响旧会话读取，重建即可
            return empty
        return raw

    def _save_index(self, index: Dict[str, Any]) -> None:
        index["schema_version"] = LEGACY_INDEX_SCHEMA_VERSION
        index["updated_at"] = now_ts()
        p = self.index_file()
        with atomic.locked(p):
            atomic.atomic_write_json(p, index)

    def _task_id_for(self, sid: str) -> str:
        if ids.is_valid_id(sid):
            return sid
        return "legacy_" + ids.content_hash(sid, length=16)

    def _migrate_one(self, sid: str, existing: Optional[Dict[str, Any]] = None) -> Result:
        """迁移单个旧会话；只读原文件，写任务工作集。"""
        p = self._memory_file(sid)
        source_rel = self.config.rel(self.config.legacy_sessions_rel, sid, "ai-memory.json")
        task_id = self._task_id_for(sid)
        entry: Dict[str, Any] = {
            "task_id": task_id,
            "source": source_rel,
            "indexed_at": now_ts(),
        }
        # 已有索引成功记录且任务还在：幂等跳过
        if existing and existing.get("status") == "indexed" and existing.get("task_id") == task_id:
            good, _task, _err = self.tasks.get(task_id)
            if good:
                return ok(dict(existing, unchanged=True))

        facts: List[str] = []
        summary_text = ""
        read_error: Optional[str] = None
        if p is not None:
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    raise ValueError("ai-memory.json 顶层必须是对象")
                f = raw.get("facts")
                facts = [str(x) for x in f if str(x or "").strip()][:120] if isinstance(f, list) else []
                s = raw.get("summary")
                summary_text = s if isinstance(s, str) else ""
            except (OSError, ValueError) as exc:
                read_error = str(exc)[:200]
        else:
            entry["source"] = self.config.rel(self.config.legacy_sessions_rel, sid)

        goal = _goal_from_memory(facts, summary_text, sid)
        parts: List[str] = []
        if facts:
            parts.append("【旧会话确认信息】\n" + "\n".join("- " + _one_line(x, 180)
                                                       for x in facts[:_MAX_FACTS]))
        if summary_text.strip():
            parts.append("【旧会话摘要】\n" + summary_text.strip()[:900])
        if read_error:
            parts.append("【旧会话迁移提示】\n原记忆文件无法解析，已保留原文件，可按来源路径回退读取。")
        migrated_summary = "\n\n".join(parts)[:_MAX_SUMMARY_CHARS]
        meta = {
            "kind": "main",
            "session_id": sid,
            "legacy": True,
            "legacy_source": source_rel,
            "legacy_facts": facts[:_MAX_FACTS],
            "legacy_summary": summary_text[:2000],
            "migrated_at": now_ts(),
        }
        if read_error:
            meta["legacy_read_error"] = read_error

        good, task, err = self.tasks.get(task_id)
        created = False
        if not good:
            if not err or err.get("code") != "NOT_FOUND":
                return False, None, err
            good_c, created_task, cerr = self.tasks.create(
                goal, [], task_id=task_id, status="paused", meta=meta
            )
            if not good_c:
                return False, None, cerr
            created = True
            task = created_task
            if migrated_summary:
                good_u, task, uerr = self.tasks.update(
                    task_id, summary=migrated_summary, expected_version=task["version"]
                )
                if not good_u:
                    return False, None, uerr
        entry.update({
            "status": "indexed" if not read_error else "fallback",
            "migrated": bool(created),
            "task_created": bool(created),
            "has_memory": p is not None,
            "goal": task.get("goal"),
            "updated_at": task.get("updated_at"),
        })
        if read_error:
            entry["error"] = read_error
        else:
            entry.pop("error", None)
        return ok(entry)

    def ensure_indexed(self, session_id: Optional[str] = None) -> Result:
        """为旧会话生成/刷新任务索引（幂等；单会话失败不拖垮全部）。"""
        try:
            index = self._load_index()
        except Exception:  # noqa: BLE001
            index = {"schema_version": LEGACY_INDEX_SCHEMA_VERSION, "sessions": {}}
        sessions = index.setdefault("sessions", {})
        if session_id is not None:
            if not isinstance(session_id, str) or not session_id:
                return fail("INVALID_ARGUMENT", "session_id 必须是非空字符串")
            sids = [session_id] if self.has_legacy(session_id) else []
        else:
            sids = self.legacy_sessions()
        indexed: List[Dict[str, Any]] = []
        errors: List[Dict[str, Any]] = []
        unchanged = 0
        for sid in sids:
            existing = sessions.get(sid) if isinstance(sessions.get(sid), dict) else None
            try:
                good_m, res, merr = self._migrate_one(sid, existing)
            except Exception as exc:  # noqa: BLE001 - 单个会话失败不影响其它
                good_m, res, merr = False, None, {
                    "code": "IO_FAILED", "message": str(exc)[:200]}
            if not good_m:
                errors.append({"session_id": sid, "error": merr})
                # 保留已有索引，不删除；记录失败便于下次重试
                if existing is None:
                    sessions[sid] = {
                        "task_id": self._task_id_for(sid),
                        "status": "failed",
                        "source": self.config.rel(self.config.legacy_sessions_rel, sid),
                        "error": str((merr or {}).get("message") or ""),
                        "indexed_at": now_ts(),
                    }
                continue
            if res and res.get("unchanged"):
                unchanged += 1
                indexed.append(res)
                continue
            if res:
                sessions[sid] = res
                indexed.append(res)
        try:
            self._save_index(index)
            index_rel = self.config.rel("tasks", "legacy_index.json")
            save_warning = None
        except Exception as exc:  # noqa: BLE001 - 索引写失败不阻塞兼容读
            index_rel = self.config.rel("tasks", "legacy_index.json")
            save_warning = str(exc)[:200]
        return ok({
            "session_id": session_id,
            "indexed": indexed,
            "errors": errors,
            "unchanged": unchanged,
            "total": len(sids),
            "index_path": index_rel,
            "index_save_warning": save_warning,
            "readonly_legacy": True,
        })

    ensure_session = ensure_indexed
