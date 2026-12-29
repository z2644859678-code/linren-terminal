"""R16 上下文事件日志（JSONL）。

事件名固定：``env_table_rebuild`` / ``cache_hit`` / ``cache_miss`` /
``static_prefix_changed`` / ``budget_guard``。

* 路径由 ``Config`` 派生（默认 ``LINREN_HOME/logs/context_events.jsonl``）；
* 只记元数据（路径/大小/哈希/阈值/动作），不记密钥、正文与完整输出；
* 追加写入加锁，单条失败不影响请求主流程。
"""

from __future__ import annotations

import json
import sys
import time
from pathlib import Path
from typing import Any, Dict, List, Optional

from .. import atomic

EVENT_ENV_TABLE_REBUILD = "env_table_rebuild"
EVENT_CACHE_HIT = "cache_hit"
EVENT_CACHE_MISS = "cache_miss"
EVENT_STATIC_PREFIX_CHANGED = "static_prefix_changed"
EVENT_BUDGET_GUARD = "budget_guard"

ALL_EVENTS = (
    EVENT_ENV_TABLE_REBUILD,
    EVENT_CACHE_HIT,
    EVENT_CACHE_MISS,
    EVENT_STATIC_PREFIX_CHANGED,
    EVENT_BUDGET_GUARD,
)


def now_ts() -> int:
    return int(time.time())


def log_event(config, event: str, **fields: Any) -> Dict[str, Any]:
    """追加一条事件日志，返回写入的事件对象。

    写入失败只在 stderr 提示，不抛异常打断请求；事件对象始终包含 ts/event。
    """
    record: Dict[str, Any] = {"ts": now_ts(), "event": str(event)}
    for key, value in fields.items():
        if key in ("ts", "event"):
            continue
        if isinstance(value, (str, int, float, bool)) or value is None:
            record[key] = value
        else:
            try:
                record[key] = json.loads(json.dumps(value, ensure_ascii=False,
                                                    default=str))
            except (TypeError, ValueError):
                record[key] = str(value)
    path = Path(config.events_log_file)
    line = json.dumps(record, ensure_ascii=False) + "\n"
    try:
        with atomic.locked(path):
            path.parent.mkdir(parents=True, exist_ok=True)
            with open(path, "a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
    except OSError as exc:
        sys.stderr.write("[linren-agent] event log failed (%s): %s\n"
                         % (event, type(exc).__name__))
    return record


def read_events(config, *, event: Optional[str] = None,
                limit: Optional[int] = None) -> List[Dict[str, Any]]:
    """读取事件日志；损坏行跳过，不抛异常。"""
    path = Path(config.events_log_file)
    if not path.is_file():
        return []
    out: List[Dict[str, Any]] = []
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                raw = raw.strip()
                if not raw:
                    continue
                try:
                    obj = json.loads(raw)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                if event is not None and obj.get("event") != event:
                    continue
                out.append(obj)
    except OSError:
        return []
    if limit is not None and limit >= 0:
        out = out[-limit:]
    return out
