"""R15 运行时桥接：把 OpenAI 兼容请求交给 ContextBuilder，并记录任务历史。

供 ``linren-agent.py`` 的 ``/v1/chat/completions`` 代理与测试使用；
不新增 HTTP 路由、不调模型、不执行命令。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from .. import ids
from ..errors import Result, fail, ok
from ..tasks.compression import TaskCompressor
from ..tasks.legacy_migration import LegacySessionMigrator
from ..tasks.models import now_ts
from ..tasks.task_store import TaskStore
from ..tasks.workspace import TaskWorkspace
from . import cache_stats, guardrails
from .context_builder import ContextBuilder
from .resource_index import ResourceIndex
from .resource_reader import ResourceReader
from .token_counter import TokenCounter

AGENT_KINDS = ("main",)
_MAX_SESSION_LEN = 40


def sanitize_session_id(raw: Any) -> str:
    text = re.sub(r"[^A-Za-z0-9_-]", "_", str(raw or ""))[: _MAX_SESSION_LEN]
    text = text.strip("_")
    return text or "default"


def build_core(config) -> Dict[str, Any]:
    """组装一套共享同一配置/计数器的核心对象。"""
    store = TaskStore(config)
    workspace = TaskWorkspace(config, store)
    index = ResourceIndex(config)
    reader = ResourceReader(config, index)
    counter = TokenCounter()
    builder = ContextBuilder(store, workspace, reader, counter, config)
    compressor = TaskCompressor(config, store, workspace, counter)
    return {
        "store": store,
        "workspace": workspace,
        "index": index,
        "reader": reader,
        "counter": counter,
        "builder": builder,
        "compressor": compressor,
    }


def _content_to_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for item in content:
            if isinstance(item, dict):
                parts.append(str(item.get("text", "")))
            elif isinstance(item, str):
                parts.append(item)
        return "\n".join(parts)
    return "" if content is None else str(content)


def _legacy_user_input(body: Dict[str, Any]) -> Optional[str]:
    messages = body.get("messages")
    if not isinstance(messages, list):
        return None
    for msg in reversed(messages):
        if isinstance(msg, dict) and msg.get("role") == "user":
            return _content_to_text(msg.get("content"))
    return None


def ensure_task(config, body: Dict[str, Any], core: Optional[Dict[str, Any]] = None
                ) -> Tuple[Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """解析请求并确保任务存在；返回 (prepared, error)。"""
    core = core or build_core(config)
    store: TaskStore = core["store"]
    if not isinstance(body, dict):
        return None, fail("INVALID_ARGUMENT", "请求体必须是对象")[2]
    linren = body.get("linren")
    if linren is None:
        linren = {}
    if not isinstance(linren, dict):
        return None, fail("INVALID_ARGUMENT", "linren 必须是对象")[2]
    kind = linren.get("kind") or "main"
    if kind not in AGENT_KINDS:
        return None, fail("INVALID_ARGUMENT", "linren.kind 非法: %r" % (kind,))[2]

    # 兼容旧客户端：没有 linren 时从 messages 取最后一条 user 输入，仍经 ContextBuilder
    session_id = sanitize_session_id(linren.get("session_id") or linren.get("sessionId") or "")
    raw_task_id = linren.get("task_id") or linren.get("taskId")
    if raw_task_id in (None, ""):
        raw_task_id = session_id or "default"
    try:
        task_id = ids.validate_id(str(raw_task_id), "task_id")
    except ids.InvalidId as exc:
        return None, fail("INVALID_ARGUMENT", str(exc))[2]

    user_input = linren.get("user_input")
    if user_input is None:
        user_input = _legacy_user_input(body)
        if user_input is None:
            return None, fail("INVALID_ARGUMENT", "缺少 linren.user_input 或 messages")[2]
    if not isinstance(user_input, str):
        return None, fail("INVALID_ARGUMENT", "user_input 必须是字符串")[2]
    intent_suffix = linren.get("intent_suffix")
    if intent_suffix is not None and not isinstance(intent_suffix, str):
        return None, fail("INVALID_ARGUMENT", "intent_suffix 必须是字符串")[2]
    task_prompt = linren.get("task_prompt")
    if task_prompt is not None and not isinstance(task_prompt, str):
        return None, fail("INVALID_ARGUMENT", "task_prompt 必须是字符串")[2]
    effective_input = user_input
    if intent_suffix:
        effective_input += intent_suffix
    if task_prompt and task_prompt.strip():
        effective_input += "\n【附加要求】" + task_prompt
    resource_ids = linren.get("resource_ids")
    if resource_ids is not None and not isinstance(resource_ids, list):
        return None, fail("INVALID_ARGUMENT", "resource_ids 必须是数组")[2]

    good, task, err = store.get(task_id)
    if not good and err and err.get("code") == "NOT_FOUND":
        # 旧会话首次读取：只读迁移生成任务索引（不改原文件；失败不阻塞当前请求）
        try:
            migrator = LegacySessionMigrator(config, store)
            if migrator.has_legacy(session_id or task_id):
                sid = session_id or task_id
                migrator.ensure_indexed(sid)
                good2, task2, err2 = store.get(task_id)
                if good2:
                    good, task, err = True, task2, None
        except Exception:  # noqa: BLE001
            pass
    if good:
        pass
    elif err and err.get("code") == "NOT_FOUND":
        goal_hint = linren.get("goal")
        if isinstance(goal_hint, str) and goal_hint.strip():
            goal = goal_hint.strip()[:200]
        else:
            first_line = next(
                (ln.strip() for ln in user_input.splitlines() if ln.strip()), ""
            )
            goal = (first_line or "默认任务")[:200]
        constraints_in = linren.get("constraints")
        constraints = (
            [str(x) for x in constraints_in] if isinstance(constraints_in, list) else None
        )
        meta = {"kind": kind, "session_id": session_id}
        status = "active"
        good, created, err2 = store.create(
            goal, constraints, task_id=task_id, status=status, meta=meta
        )
        if good:
            task = created
        elif err2 and err2.get("code") == "CONFLICT":
            good, task, err2 = store.get(task_id)
            if not good:
                return None, err2
        else:
            return None, err2
    else:
        return None, err

    return {
        "core": core,
        "task_id": task_id,
        "kind": kind,
        "task": task,
        "user_input": effective_input,
        "raw_user_input": user_input,
        "session_id": session_id,
        "linren": linren,
        "resource_ids": resource_ids,
        "max_tokens": linren.get("max_tokens"),
    }, None


def _peak_soft_handle(config, core: Dict[str, Any], tid: str,
                      info: Dict[str, int], trace_id: str) -> None:
    """超峰值不拒绝：写交接文件备查 + 记日志 + 清水位，让请求照常继续压缩构建。"""
    handoff_path = None
    try:
        hand = guardrails.write_handoff(config, core["store"], core["workspace"], tid)
        if hand[0] and isinstance(hand[1], dict):
            handoff_path = hand[1].get("handoff_path")
    except Exception:  # noqa: BLE001
        handoff_path = None
    try:
        guardrails.log_budget_guard(
            config, guardrails.RULE_PEAK, int(info.get("threshold") or 0),
            int(info.get("actual") or 0), guardrails.ACTION_COMPRESS,
            task_id=tid, trace_id=trace_id, handoff_path=handoff_path)
    except Exception:  # noqa: BLE001
        pass


def prepare_chat_request(config, body: Dict[str, Any],
                         core: Optional[Dict[str, Any]] = None) -> Result:
    """构建本次模型请求的 messages（唯一入口 ContextBuilder.build）。

    R16-03/04：构建前检查会话峰值红线；构建失败超预算时压缩当前任务历史；
    构建成功后更新会话峰值/水位并在超峰值红线时拒绝续聊、生成交接文件。
    """
    core = core or build_core(config)
    prepared, err = ensure_task(config, body, core)
    if err:
        return False, None, err
    builder: ContextBuilder = core["builder"]
    compressor: Optional[TaskCompressor] = core.get("compressor")
    tid = prepared["task_id"]
    request_trace = ids.new_id("ctx")

    # R16-04 峰值保护（省 token 不再阻断运行）：历史峰值超红线时只记录/刷新交接文件并清零水位，
    # 继续走后面的按预算压缩构建，绝不因为省 token 把会话锁死或弹「请开新任务」。
    metrics = cache_stats.get_task_context_metrics(config, tid)
    peak_pre = guardrails.check_peak(
        config, int(metrics.get("peak") or 0), task_id=tid, trace_id=request_trace)
    if peak_pre["exceeded"]:
        _peak_soft_handle(config, core, tid, peak_pre, request_trace)
        cache_stats.reset_task_peak(config, tid)

    compressions = 0
    built = None
    berr = None
    for attempt in range(4):
        good, built, berr = builder.build(
            tid, prepared["user_input"],
            resource_ids=prepared["resource_ids"],
            max_tokens=prepared["max_tokens"],
        )
        if good:
            break
        details = (berr or {}).get("details") or {}
        stage = details.get("stage")
        can_compress = (
            berr and berr.get("code") == "BUDGET_EXCEEDED"
            and stage in ("history", "median")
            and details.get("can_compress", True)
            and getattr(config, "compress_history", True)
            and compressor is not None
        )
        if not can_compress:
            return False, None, berr
        start = int(details.get("history_start") or 0)
        end = int(details.get("history_end") or 0)
        if end <= start:
            return False, None, berr
        if stage == "history":
            if attempt == 0 and end - start > 2:
                cut = start + max(1, (end - start) // 2)
            else:
                cut = end
        else:
            # median 水位：先压缩一半，仍超再压到当前指针
            if compressions == 0 and end - start > 2:
                cut = start + max(1, (end - start) // 2)
            else:
                cut = end
        good_c, comp, cerr = compressor.compress(
            tid,
            reason=("history_budget_exceeded" if stage == "history"
                    else "median_watermark_exceeded"),
            cut_index=cut,
        )
        if not good_c:
            return False, None, cerr
        if not comp or not comp.get("compressed"):
            return False, None, berr
        compressions += 1
        if stage == "history":
            guardrails.log_budget_guard(
                config, guardrails.RULE_REQUEST,
                int(details.get("max_request") or guardrails.limits(config)["max_request"]),
                int(details.get("token_estimate") or 0),
                guardrails.ACTION_COMPRESS,
                task_id=tid, trace_id=request_trace, sub_rule="history")
        else:
            # 压缩后清空该任务近期水位样本，避免旧高水位继续触发 median
            cache_stats.mark_task_compressed(config, tid)
    else:
        return False, None, berr
    if not good or built is None:
        return False, None, berr

    meta = builder.get_build_meta(built.get("trace_id")) or {}
    est = int(built.get("token_estimate") or 0)
    metrics2 = cache_stats.note_context_metrics(config, tid, est)
    peak_now = max(int(metrics2.get("peak") or 0), est)
    peak_info = guardrails.check_peak(
        config, peak_now, task_id=tid, trace_id=request_trace)
    if peak_info["exceeded"]:
        _peak_soft_handle(config, core, tid, peak_info, request_trace)
        cache_stats.reset_task_peak(config, tid)

    return ok({
        "messages": built["messages"],
        "task_id": tid,
        "kind": prepared["kind"],
        "user_input": prepared["user_input"],
        "trace_id": built["trace_id"],
        "token_estimate": built["token_estimate"],
        "built": built,
        "compressions": compressions,
        "cache": meta,
    })


def record_model_response(config, prepared: Dict[str, Any],
                          response: Any = None, usage: Optional[Dict[str, Any]] = None
                          ) -> Result:
    """R16-02：把模型响应 usage/静态前缀写入缓存命中统计与日志。"""
    from . import cache_stats
    meta = {}
    if isinstance(prepared, dict):
        meta = prepared.get("cache") if isinstance(prepared.get("cache"), dict) else {}
    return ok({"sample": cache_stats.record_response(
        config,
        trace_id=(prepared or {}).get("trace_id") if isinstance(prepared, dict) else None,
        task_id=(prepared or {}).get("task_id") if isinstance(prepared, dict) else None,
        kind=(prepared or {}).get("kind", "main") if isinstance(prepared, dict) else "main",
        static_prefix_hash=meta.get("static_prefix_hash"),
        static_tokens=int(meta.get("static_prefix_tokens") or 0),
        token_estimate=(prepared or {}).get("token_estimate") if isinstance(prepared, dict) else None,
        response=response,
        usage=usage,
    )})


def record_chat_turn(config, task_id: str, user_input: str,
                     assistant_content: str, *, kind: str = "main",
                     workspace: Optional[TaskWorkspace] = None) -> Result:
    """把一轮主任务对话追加到任务快照（仅主任务；副模型/验收不落历史）。"""
    if kind != "main":
        return ok({"recorded": False, "reason": "non_main_kind", "task_id": task_id})
    try:
        tid = ids.validate_id(task_id, "task_id")
    except ids.InvalidId as exc:
        return fail("INVALID_ARGUMENT", str(exc))
    ws = workspace or TaskWorkspace(config)
    good, loaded, err = ws.load_snapshot(tid)
    if good and loaded:
        snap = dict(loaded["snapshot"])
    elif err and err.get("code") == "NOT_FOUND":
        snap = {
            "schema_version": 1,
            "task_id": tid,
            "dialogue": [],
            "decisions": [],
            "failures": [],
            "paths": [],
            "next_steps": [],
        }
    else:
        return False, None, err
    dialogue = snap.get("dialogue")
    if not isinstance(dialogue, list):
        dialogue = []
    ts = now_ts()
    dialogue.append({"role": "user", "content": str(user_input), "ts": ts})
    dialogue.append({"role": "assistant", "content": str(assistant_content), "ts": ts})
    snap["dialogue"] = dialogue
    snap.pop("saved_at", None)
    good, saved, serr = ws.save_snapshot(tid, snap)
    if not good:
        return False, None, serr
    return ok({
        "recorded": True,
        "task_id": tid,
        "dialogue_len": len(dialogue),
        "snapshot_path": saved.get("snapshot_path"),
    })
