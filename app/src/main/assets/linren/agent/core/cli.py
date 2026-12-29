"""R15 命令行入口（``linren``）：任务工作集查询/恢复与（兼容）exec 透传。

* ``linren task list`` / ``show`` / ``resume`` / ``output`` 只返回状态与指针，不默认打印全部历史；
* ``linren exec`` 透传本机 agent 的 ``/api/exec``，参数与返回保持现有行为；
* 任何子命令失败返回错误对象并非零退出码，不抛裸字符串。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import urllib.error
import urllib.request
from typing import Any, Dict, List, Optional

from .config import Config
from .memory.store import MemoryStore
from .tasks.legacy_migration import LegacySessionMigrator
from .tasks.task_store import TaskStore
from .tasks.workspace import TaskWorkspace


def _envelope(payload: Dict[str, Any]) -> str:
    return json.dumps({"ok": True, "data": payload}, ensure_ascii=False, indent=2)


def _error_envelope(err: Dict[str, Any]) -> str:
    return json.dumps({"ok": False, "error": err}, ensure_ascii=False, indent=2)


def _fmt_ts(ts: int) -> str:
    try:
        import datetime
        return datetime.datetime.utcfromtimestamp(int(ts)).strftime("%Y-%m-%d %H:%M:%SZ")
    except Exception:  # noqa: BLE001
        return str(ts)


def _task_brief(task: Dict[str, Any]) -> Dict[str, Any]:
    return {
        "task_id": task.get("task_id"),
        "status": task.get("status"),
        "version": task.get("version"),
        "goal": task.get("goal"),
        "open_items": len(task.get("open_items") or []),
        "refs": len(task.get("refs") or []),
        "updated_at": task.get("updated_at"),
        "summary": (task.get("summary") or "")[:200],
    }


def _load_snapshot_pointers(workspace: TaskWorkspace, task_id: str) -> Dict[str, Any]:
    good, data, _err = workspace.load_snapshot(task_id)
    if not good or not data:
        return {"has_snapshot": False, "next_steps": [], "decisions": [], "failures": [], "paths": []}
    snap = data.get("snapshot") or {}
    return {
        "has_snapshot": True,
        "recovered_from": data.get("recovered_from"),
        "next_steps": snap.get("next_steps") or [],
        "decisions": snap.get("decisions") or [],
        "failures": snap.get("failures") or [],
        "paths": snap.get("paths") or [],
    }


def _cmd_task_list(args, config: Config) -> int:
    store = TaskStore(config)
    legacy_note = None
    try:
        # 首次读取时只读生成旧会话任务索引（不改原会话文件）
        migrator = LegacySessionMigrator(config, store)
        if migrator.legacy_sessions():
            good_m, mig, merr = migrator.ensure_indexed()
            legacy_note = {"indexed": len(mig.get("indexed") or []) if good_m and mig else 0,
                           "errors": (mig.get("errors") if good_m and mig else []) or [],
                           "index_path": config.rel("tasks", "legacy_index.json")}
    except Exception as exc:  # noqa: BLE001
        legacy_note = {"indexed": 0, "errors": [{"error": str(exc)[:200]}],
                       "index_path": config.rel("tasks", "legacy_index.json")}
    good, payload, err = store.list(status=args.status)
    if not good:
        print(_error_envelope(err), file=sys.stderr)
        return 1
    tasks = payload.get("tasks") or []
    if args.json:
        out = {
            "count": len(tasks),
            "tasks": [_task_brief(t) for t in tasks],
            "skipped": payload.get("skipped") or [],
        }
        if legacy_note is not None:
            out["legacy"] = legacy_note
        print(_envelope(out))
        return 0
    if not tasks:
        print("(no tasks)")
        return 0
    for t in tasks:
        b = _task_brief(t)
        print("%s\t%s\tv%s\topen=%d\trefs=%d\t%s\t%s" % (
            b["task_id"], b["status"], b["version"], b["open_items"], b["refs"],
            _fmt_ts(b["updated_at"]), (b["goal"] or "").replace("\n", " ")[:60],
        ))
    return 0


def _task_detail(workspace: TaskWorkspace, task: Dict[str, Any]) -> Dict[str, Any]:
    tid = task["task_id"]
    good_out, outs, _ = workspace.list_outputs(tid)
    snap = _load_snapshot_pointers(workspace, tid)
    return {
        "task": task,
        "task_path": workspace.config.task_rel(tid),
        "snapshot_path": workspace.config.snapshot_rel(tid),
        "has_snapshot": snap.get("has_snapshot", False),
        "next_steps": snap.get("next_steps", []),
        "decisions": snap.get("decisions", []),
        "failures": snap.get("failures", []),
        "paths": snap.get("paths", []),
        "outputs": (outs.get("outputs") if good_out and outs else []) or [],
        "history_injected": False,
    }


def _cmd_task_show(args, config: Config) -> int:
    store = TaskStore(config)
    workspace = TaskWorkspace(config, store)
    good, task, err = store.get(args.task_id)
    if not good and err and err.get("code") == "NOT_FOUND":
        # 旧会话首次读取：只读生成任务索引后再取一次
        try:
            migrator = LegacySessionMigrator(config, store)
            if migrator.has_legacy(args.task_id):
                migrator.ensure_indexed(args.task_id)
                good, task, err = store.get(args.task_id)
        except Exception:  # noqa: BLE001 - 迁移失败回退兼容读
            pass
    if not good:
        print(_error_envelope(err), file=sys.stderr)
        return 1
    detail = _task_detail(workspace, task)
    if args.json:
        print(_envelope(detail))
        return 0
    t = detail["task"]
    print("task_id   : %s" % t["task_id"])
    print("status    : %s (v%s)" % (t["status"], t["version"]))
    print("goal      : %s" % t["goal"])
    print("constraints: %s" % json.dumps(t.get("constraints") or [], ensure_ascii=False))
    print("open_items: %s" % json.dumps(t.get("open_items") or [], ensure_ascii=False))
    print("refs      : %s" % json.dumps(t.get("refs") or [], ensure_ascii=False))
    print("summary   : %s" % (t.get("summary") or ""))
    print("task_path : %s" % detail["task_path"])
    print("snapshot  : %s (has=%s)" % (detail["snapshot_path"], detail["has_snapshot"]))
    if detail["outputs"]:
        print("outputs   :")
        for o in detail["outputs"]:
            print("  - %s  %s  bytes=%s  %s" % (
                o.get("output_id"), o.get("path"), o.get("total_bytes"), o.get("source")))
    return 0


def _cmd_task_resume(args, config: Config) -> int:
    store = TaskStore(config)
    workspace = TaskWorkspace(config, store)
    for _ in range(5):
        good, task, err = store.get(args.task_id)
        if not good:
            print(_error_envelope(err), file=sys.stderr)
            return 1
        if task.get("status") == "active":
            break
        good, updated, err = store.update(
            task["task_id"], status="active", expected_version=task["version"]
        )
        if good:
            task = updated
            break
        if err and err.get("code") == "CONFLICT":
            continue
        print(_error_envelope(err), file=sys.stderr)
        return 1
    detail = _task_detail(workspace, task)
    detail["resumed"] = True
    if args.json:
        print(_envelope(detail))
        return 0
    print("resumed task %s (status=%s)" % (task["task_id"], task["status"]))
    print("goal: %s" % task["goal"])
    if detail["next_steps"]:
        print("next_steps: %s" % json.dumps(detail["next_steps"], ensure_ascii=False))
    if task.get("open_items"):
        print("open_items: %s" % json.dumps(task["open_items"], ensure_ascii=False))
    print("task_path: %s" % detail["task_path"])
    print("snapshot_path: %s" % detail["snapshot_path"])
    return 0


def _cmd_task_handoff(args, config: Config) -> int:
    from .context import guardrails

    store = TaskStore(config)
    workspace = TaskWorkspace(config, store)
    good, task, err = store.get(args.task_id)
    if not good:
        print(_error_envelope(err), file=sys.stderr)
        return 1
    path = config.handoff_file(task["task_id"])
    if not path.is_file():
        good_h, payload_h, err_h = guardrails.write_handoff(
            config, store, workspace, task["task_id"])
        if not good_h:
            print(_error_envelope(err_h), file=sys.stderr)
            return 1
    try:
        content = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        print(_error_envelope({"code": "IO_FAILED",
                               "message": "读取交接文件失败: %s" % type(exc).__name__,
                               "retryable": False,
                               "details": {"path": config.handoff_rel(task["task_id"])}}),
              file=sys.stderr)
        return 1
    payload = {
        "task_id": task["task_id"],
        "handoff_path": config.handoff_rel(task["task_id"]),
        "bytes": len(content.encode("utf-8")),
        "content": content,
    }
    if args.json:
        print(_envelope(payload))
    else:
        sys.stdout.write(content)
        sys.stdout.flush()
    return 0


def _cmd_task_output(args, config: Config) -> int:
    workspace = TaskWorkspace(config)
    if args.path:
        good, payload, err = workspace.read_output_by_path(
            args.task_id, args.path, offset=args.offset, limit=args.limit
        )
    else:
        good, payload, err = workspace.read_output(
            args.task_id, args.output_id, offset=args.offset, limit=args.limit
        )
    if not good:
        print(_error_envelope(err), file=sys.stderr)
        return 1
    if args.json:
        print(_envelope(payload))
    else:
        sys.stdout.write(payload.get("content") or "")
        sys.stdout.flush()
    return 0


def _cmd_exec(args, config: Config) -> int:
    base = args.url or os.environ.get("LINREN_URL") or (
        "http://127.0.0.1:%s" % (os.environ.get("LINREN_PORT") or "8765")
    )
    token = os.environ.get("HUSK_LINREN_TOKEN") or ""
    if not token:
        token_file = os.environ.get("LINREN_TOKEN_FILE") or "/etc/husk/linren-token"
        try:
            token = open(token_file, "r", encoding="utf-8").read().strip()
        except OSError:
            token = ""
    body: Dict[str, Any] = {
        "commands": list(args.commands),
        "source": "cli",
        "confirm": bool(args.confirm),
    }
    if args.session:
        body["sessionId"] = args.session
    if args.timeout:
        body["timeout"] = args.timeout
    raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
    headers = {"Content-Type": "application/json"}
    if token:
        headers["X-Linren-Token"] = token
    req = urllib.request.Request(base.rstrip("/") + "/api/exec", data=raw, headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=float(args.http_timeout or 300)) as res:
            data = res.read().decode("utf-8", "replace")
            sys.stdout.write(data)
            try:
                obj = json.loads(data)
                return 0 if obj.get("ok") else 1
            except Exception:  # noqa: BLE001
                return 0
    except urllib.error.HTTPError as exc:
        data = exc.read().decode("utf-8", "replace")
        sys.stdout.write(data)
        return 1
    except Exception as exc:  # noqa: BLE001
        print(_error_envelope({"code": "DEPENDENCY_FAILED", "message": "无法连接本地 agent: %s" % exc,
                               "retryable": True, "details": {}}), file=sys.stderr)
        return 1


def _cmd_memory_list(args, config: Config) -> int:
    store = MemoryStore(config)
    good, payload, err = store.list_entries()
    if not good:
        print(_error_envelope(err), file=sys.stderr)
        return 1
    if args.json:
        print(_envelope(payload))
        return 0
    if not payload.get("count"):
        print("(no long-term memory)")
        return 0
    for e in payload["entries"]:
        print("[%s] %s: %s（来源: %s；时间: %s）" % (
            e["kind"], e["topic"], e["content"], e["source"], e["updated_at"]))
    return 0


def _cmd_memory_add(args, config: Config) -> int:
    store = MemoryStore(config)
    if args.auto:
        good, payload, err = store.add_auto(
            args.content, source=args.source or "auto", topic=args.topic, kind=args.kind)
    else:
        topic = args.topic or args.content[:16]
        good, payload, err = store.upsert(
            topic, args.content, kind=args.kind, source=args.source or "cli")
    if not good:
        print(_error_envelope(err), file=sys.stderr)
        return 1
    print(_envelope(payload))
    return 0


def _cmd_memory_remove(args, config: Config) -> int:
    store = MemoryStore(config)
    good, payload, err = store.remove(args.topic)
    if not good:
        print(_error_envelope(err), file=sys.stderr)
        return 1
    print(_envelope(payload))
    return 0


def _cmd_memory_clear(args, config: Config) -> int:
    store = MemoryStore(config)
    good, payload, err = store.clear()
    if not good:
        print(_error_envelope(err), file=sys.stderr)
        return 1
    print(_envelope(payload))
    return 0


def _cmd_context_cache_stats(args, config: Config) -> int:
    from .context.cache_stats import get_cache_stats

    good, payload, err = get_cache_stats(config, window=args.window)
    if not good:
        print(_error_envelope(err), file=sys.stderr)
        return 1
    if args.json:
        print(_envelope(payload))
        return 0
    print("hit_rate              : %.4f" % payload["hit_rate"])
    print("total_requests        : %d" % payload["total_requests"])
    print("cache_read_tokens     : %d" % payload["cache_read_tokens"])
    print("cache_write_tokens    : %d" % payload["cache_write_tokens"])
    print("estimated_saving_tokens: %d" % payload["estimated_saving_tokens"])
    print("static_prefix_hash    : %s" % (payload.get("static_prefix_hash") or "-"))
    print("window                : %d" % payload["window"])
    return 0


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="linren", description="LinRen R15 任务与上下文工具")
    sub = ap.add_subparsers(dest="group")

    task = sub.add_parser("task", help="任务工作集")
    tsub = task.add_subparsers(dest="action")

    p_list = tsub.add_parser("list", help="列出任务（状态与指针）")
    p_list.add_argument("--status", default=None)
    p_list.add_argument("--json", action="store_true")
    p_list.set_defaults(func=_cmd_task_list)

    p_show = tsub.add_parser("show", help="查看任务状态与指针")
    p_show.add_argument("task_id")
    p_show.add_argument("--json", action="store_true")
    p_show.set_defaults(func=_cmd_task_show)

    p_resume = tsub.add_parser("resume", help="恢复任务（返回未完成事项与指针，不打印全部历史）")
    p_resume.add_argument("task_id")
    p_resume.add_argument("--json", action="store_true")
    p_resume.set_defaults(func=_cmd_task_resume)

    p_handoff = tsub.add_parser("handoff", help="生成/读取任务交接文件（峰值超限后开新任务用）")
    p_handoff.add_argument("task_id")
    p_handoff.add_argument("--json", action="store_true")
    p_handoff.set_defaults(func=_cmd_task_handoff)

    p_out = tsub.add_parser("output", help="按偏移读取任务输出原文")
    p_out.add_argument("task_id")
    p_out.add_argument("output_id", nargs="?")
    p_out.add_argument("--path", default=None, help="相对 LINREN_HOME 的 output_path")
    p_out.add_argument("--offset", type=int, default=0)
    p_out.add_argument("--limit", type=int, default=None)
    p_out.add_argument("--json", action="store_true")
    p_out.set_defaults(func=_cmd_task_output)

    mem = sub.add_parser("memory", help="跨任务长期记忆 memory/MEMORY.md")
    msub = mem.add_subparsers(dest="action")
    p_mlist = msub.add_parser("list", help="列出长期记忆")
    p_mlist.add_argument("--json", action="store_true")
    p_mlist.set_defaults(func=_cmd_memory_list)
    p_madd = msub.add_parser("add", help="写入/更新长期记忆（同主题去重）")
    p_madd.add_argument("content")
    p_madd.add_argument("--topic", default=None)
    p_madd.add_argument("--kind", default="fact", choices=["fact", "preference", "recipe"])
    p_madd.add_argument("--source", default=None)
    p_madd.add_argument("--auto", action="store_true", help="自动写入规则（拒绝临时报错/输出/猜测）")
    p_madd.add_argument("--json", action="store_true")
    p_madd.set_defaults(func=_cmd_memory_add)
    p_mrem = msub.add_parser("remove", help="删除一条长期记忆")
    p_mrem.add_argument("topic")
    p_mrem.set_defaults(func=_cmd_memory_remove)
    p_mclr = msub.add_parser("clear", help="清空长期记忆")
    p_mclr.set_defaults(func=_cmd_memory_clear)

    ctx = sub.add_parser("context", help="上下文缓存统计（只读接口）")
    csub = ctx.add_subparsers(dest="action")
    p_stats = csub.add_parser(
        "cache_stats", aliases=["cache-stats"], help="缓存命中率与节省量（context/cache_stats）")
    p_stats.add_argument("--window", type=int, default=None)
    p_stats.add_argument("--json", action="store_true")
    p_stats.set_defaults(func=_cmd_context_cache_stats)

    p_exec = sub.add_parser("exec", help="透传本机 agent /api/exec（保持既有参数与输出）")
    p_exec.add_argument("--session", default=None)
    p_exec.add_argument("--timeout", type=int, default=None)
    p_exec.add_argument("--confirm", action="store_true")
    p_exec.add_argument("--url", default=None)
    p_exec.add_argument("--http-timeout", type=float, default=300)
    p_exec.add_argument("commands", nargs=argparse.REMAINDER)
    p_exec.set_defaults(func=_cmd_exec)
    return ap


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "func", None):
        parser.print_help()
        return 2
    if args.group == "exec" and args.commands and args.commands[0] == "--":
        args.commands = args.commands[1:]
    try:
        config = Config.load()
    except Exception as exc:  # noqa: BLE001
        print(_error_envelope({"code": "INVALID_ARGUMENT", "message": str(exc),
                               "retryable": False, "details": {}}), file=sys.stderr)
        return 1
    try:
        return int(args.func(args, config))
    except Exception as exc:  # noqa: BLE001
        print(_error_envelope({"code": "IO_FAILED", "message": str(exc),
                               "retryable": False, "details": {"exception": type(exc).__name__}}),
              file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
