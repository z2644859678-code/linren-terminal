"""R16-03/04 代码级预算红线（不依赖 AI 自觉）。

阈值默认为代码内置安全默认，配置缺失/非法/为 0 时回落默认、不静默放行：

| rule        | 阈值                         | 动作                           | 执行层         |
|-------------|------------------------------|--------------------------------|----------------|
| always      | context_budget.always=800    | reject → BUDGET_EXCEEDED       | ContextBuilder |
| request     | max_request=32000            | downgrade（砍 L1→砍外部引用）  | ContextBuilder |
| tool_output | tool_inline_output_bytes=4KB | force_persist（落盘+摘要指针） | ExecToolAdapter|
| median      | warn_median=60000            | compress 当前任务历史          | ContextBuilder |
| peak        | reject_peak=100000           | new_task_required + 交接文件   | 会话层(runtime)|

每次拦截写 ``budget_guard`` 日志：{ts, rule, threshold, actual, action, task_id, trace_id}。
"""

from __future__ import annotations

import json
import statistics
from typing import Any, Dict, List, Optional, Tuple

from .. import atomic, ids
from ..errors import Result, fail, ok
from . import events

RULE_ALWAYS = "always"
RULE_REQUEST = "request"
RULE_TOOL_OUTPUT = "tool_output"
RULE_MEDIAN = "median"
RULE_PEAK = "peak"

ACTION_REJECT = "reject"
ACTION_DOWNGRADE = "downgrade"
ACTION_COMPRESS = "compress"
ACTION_FORCE_PERSIST = "force_persist"
ACTION_NEW_TASK_REQUIRED = "new_task_required"

SAFETY_DEFAULTS = {
    "always": 800,
    "task_working_set": 4000,
    "max_request": 32000,
    "tool_inline_output_bytes": 4096,
    "warn_median": 60000,
    "reject_peak": 100000,
}


def _positive(value: Any, default: int) -> int:
    if isinstance(value, bool) or value is None:
        return default
    try:
        out = int(value)
    except (TypeError, ValueError):
        return default
    return out if out > 0 else default


def limits(config) -> Dict[str, int]:
    """读取有效阈值（防御性：对象被改成 0/非法也回落代码默认）。"""
    budget = getattr(config, "context_budget", None)
    if not isinstance(budget, dict):
        budget = {}
    return {
        "always": _positive(budget.get("always"), SAFETY_DEFAULTS["always"]),
        "task_working_set": _positive(
            budget.get("task_working_set"), SAFETY_DEFAULTS["task_working_set"]),
        "max_request": _positive(
            budget.get("max_request"), SAFETY_DEFAULTS["max_request"]),
        "tool_inline_output_bytes": _positive(
            getattr(config, "tool_inline_output_bytes", None),
            SAFETY_DEFAULTS["tool_inline_output_bytes"]),
        "warn_median": _positive(
            getattr(config, "warn_median", None), SAFETY_DEFAULTS["warn_median"]),
        "reject_peak": _positive(
            getattr(config, "reject_peak", None), SAFETY_DEFAULTS["reject_peak"]),
    }


def effective_request_limit(config, max_tokens: Any = None) -> int:
    base = limits(config)["max_request"]
    if max_tokens is None:
        return base
    try:
        value = int(max_tokens)
    except (TypeError, ValueError):
        return base
    return value if value > 0 else base


def log_budget_guard(config, rule: str, threshold: int, actual: int, action: str,
                     *, task_id: Optional[str] = None,
                     trace_id: Optional[str] = None, **extra: Any) -> Dict[str, Any]:
    fields = {
        "rule": rule,
        "threshold": int(threshold),
        "actual": int(actual),
        "action": action,
        "task_id": task_id,
        "trace_id": trace_id,
    }
    fields.update(extra)
    return events.log_event(config, events.EVENT_BUDGET_GUARD, **fields)


# ------------------------- always -------------------------

def check_always(config, actual_tokens: int, *, task_id: Optional[str] = None,
                 trace_id: Optional[str] = None) -> Result:
    """常驻上下文（能力表+环境表）超 always → 拒绝构建。"""
    limit = limits(config)["always"]
    actual = int(actual_tokens or 0)
    if actual > limit:
        log_budget_guard(config, RULE_ALWAYS, limit, actual, ACTION_REJECT,
                         task_id=task_id, trace_id=trace_id)
        return fail(
            "BUDGET_EXCEEDED", "常驻上下文超出预算（always）",
            retryable=True,
            details={
                "stage": "always", "rule": RULE_ALWAYS,
                "threshold": limit, "actual": actual,
                "token_estimate": actual, "max_request": limits(config)["max_request"],
                "budget": {
                    "always": limit,
                    "task_working_set": limits(config)["task_working_set"],
                    "max_request": limits(config)["max_request"],
                },
            },
        )
    return ok({"tokens": actual, "limit": limit})


# ------------------------- request -------------------------

def request_exceeded(config, actual_tokens: int, effective_max: int) -> bool:
    return int(actual_tokens or 0) > int(effective_max or 0)


def log_request_downgrade(config, actual: int, threshold: int, *,
                          task_id: Optional[str], trace_id: Optional[str],
                          step: str) -> None:
    log_budget_guard(config, RULE_REQUEST, threshold, actual, ACTION_DOWNGRADE,
                     task_id=task_id, trace_id=trace_id, step=step)


def log_request_reject(config, actual: int, threshold: int, *,
                       task_id: Optional[str], trace_id: Optional[str],
                       step: str = "still_over") -> None:
    log_budget_guard(config, RULE_REQUEST, threshold, actual, ACTION_REJECT,
                     task_id=task_id, trace_id=trace_id, step=step)


# ------------------------- tool_output -------------------------

def tool_output_limit(config) -> int:
    return limits(config)["tool_inline_output_bytes"]


def check_tool_output(config, output_bytes: int, *, task_id: Optional[str] = None,
                      trace_id: Optional[str] = None,
                      reason: str = "size_exceeded") -> Dict[str, Any]:
    """工具输出 > 4KB（或失败强制落盘）时记录 budget_guard 并返回决策。"""
    limit = tool_output_limit(config)
    actual = int(output_bytes or 0)
    exceeded = actual > limit
    if exceeded or reason != "size_exceeded":
        log_budget_guard(config, RULE_TOOL_OUTPUT, limit, actual,
                         ACTION_FORCE_PERSIST, task_id=task_id,
                         trace_id=trace_id, reason=reason)
    return {"threshold": limit, "actual": actual, "exceeded": exceeded,
            "must_persist": exceeded}


# ------------------------- median -------------------------

def context_median(recent_tokens: List[int], current_tokens: int) -> int:
    vals: List[int] = []
    for item in recent_tokens or []:
        if isinstance(item, bool):
            continue
        if isinstance(item, (int, float)):
            vals.append(int(item))
    vals.append(int(current_tokens or 0))
    if not vals:
        return 0
    return int(round(statistics.median(vals)))


def check_median(config, recent_tokens: List[int], current_tokens: int, *,
                 task_id: Optional[str] = None,
                 trace_id: Optional[str] = None) -> Dict[str, int]:
    """上下文中位（近期水位 + 当前请求）超 warn_median → 触发压缩。"""
    limit = limits(config)["warn_median"]
    median = context_median(recent_tokens, current_tokens)
    exceeded = median > limit
    if exceeded:
        log_budget_guard(config, RULE_MEDIAN, limit, median, ACTION_COMPRESS,
                         task_id=task_id, trace_id=trace_id,
                         current_tokens=int(current_tokens or 0))
    return {"threshold": limit, "actual": median, "exceeded": exceeded}


# ------------------------- peak -------------------------

def check_peak(config, peak_tokens: int, *, task_id: Optional[str] = None,
               trace_id: Optional[str] = None) -> Dict[str, int]:
    limit = limits(config)["reject_peak"]
    actual = int(peak_tokens or 0)
    return {"threshold": limit, "actual": actual, "exceeded": actual > limit}


def reject_peak(config, actual: int, *, task_id: Optional[str] = None,
                trace_id: Optional[str] = None,
                handoff_path: Optional[str] = None) -> Result:
    """上下文峰值超限：拒绝续聊，引导开新任务 + 读交接文件。"""
    limit = limits(config)["reject_peak"]
    actual = int(actual or 0)
    log_budget_guard(config, RULE_PEAK, limit, actual, ACTION_NEW_TASK_REQUIRED,
                     task_id=task_id, trace_id=trace_id,
                     handoff_path=handoff_path)
    where = handoff_path or "（交接文件生成失败）"
    handoff_cmd = ("linren task handoff %s" % task_id) if task_id else None
    instructions = (
        "上下文峰值超过 %d Token 红线：请开一个新任务，并先读取交接文件 %s"
        "%s 继续，不要在本任务继续续聊。"
        % (limit, where, ("（命令：%s）" % handoff_cmd) if handoff_cmd else "")
    )
    return fail(
        "BUDGET_EXCEEDED", "上下文峰值超出红线，请开新任务并读取交接文件继续",
        retryable=False,
        details={
            "stage": "peak", "rule": RULE_PEAK, "action": ACTION_NEW_TASK_REQUIRED,
            "threshold": limit, "actual": actual,
            "new_task_required": True, "handoff_required": True,
            "handoff_path": handoff_path,
            "handoff_command": handoff_cmd,
            "instructions": instructions,
            "token_estimate": actual,
        },
    )


# ------------------------- 交接文件 -------------------------

def _fmt_items(items: Any) -> str:
    if not isinstance(items, list) or not items:
        return "（无）"
    lines: List[str] = []
    for item in items:
        if isinstance(item, dict):
            try:
                text = json.dumps(item, ensure_ascii=False)
            except (TypeError, ValueError):
                text = str(item)
        else:
            text = str(item)
        text = " ".join(text.splitlines()).strip()
        if text:
            lines.append("- " + text[:1000])
    return "\n".join(lines) if lines else "（无）"


def write_handoff(config, store, workspace, task_id: Any) -> Result:
    """把当前任务目标/约束/决策/失败/路径/下一步写成 tasks/<tid>/handoff.md。"""
    try:
        tid = ids.validate_id(str(task_id), "task_id")
    except ids.InvalidId as exc:
        return fail("INVALID_ARGUMENT", str(exc))
    good, task, err = store.get(tid)
    if not good:
        return False, None, err
    snap: Dict[str, Any] = {}
    if workspace is not None:
        try:
            good_s, snap_data, _serr = workspace.load_snapshot(tid)
            if good_s and isinstance(snap_data, dict):
                snap = snap_data.get("snapshot") if isinstance(snap_data.get("snapshot"), dict) else {}
        except Exception:  # noqa: BLE001 - 交接文件尽量生成，不因快照失败中断
            snap = {}
    constraints = task.get("constraints") or []
    open_items = task.get("open_items") or []
    tool_outputs = [x for x in (task.get("tool_outputs") or []) if isinstance(x, dict)]
    out_lines: List[str] = []
    for item in tool_outputs[-10:]:
        out_lines.append("- %s [%s] %s bytes=%s %s（摘要: %s）" % (
            item.get("output_id") or "output",
            item.get("source") or "tool",
            item.get("path") or "unavailable",
            item.get("total_bytes"),
            "exit=%s" % item.get("exit_code") if item.get("exit_code") is not None else "",
            " ".join(str(item.get("summary") or "").splitlines())[:300] or "(无摘要)",
        ))
    generated_at = events.now_ts()
    lines = [
        "# 任务交接文件",
        "",
        "- task_id: %s" % tid,
        "- task_path: %s" % config.task_rel(tid),
        "- snapshot_path: %s" % config.snapshot_rel(tid),
        "- generated_at: %s" % generated_at,
        "",
        "## 目标",
        str(task.get("goal") or ""),
        "",
        "## 约束",
        _fmt_items(constraints),
        "",
        "## 未完成事项",
        _fmt_items(open_items),
        "",
        "## 已确认决策",
        _fmt_items(snap.get("decisions")),
        "",
        "## 失败原因",
        _fmt_items(snap.get("failures")),
        "",
        "## 涉及文件路径",
        _fmt_items(snap.get("paths")),
        "",
        "## 下一步",
        _fmt_items(snap.get("next_steps")),
    ]
    summary = task.get("summary")
    if isinstance(summary, str) and summary.strip():
        lines.extend(["", "## 历史压缩摘要", summary.strip()])
    if out_lines:
        lines.extend(["", "## 工具输出指针（按指针读取全文）", "\n".join(out_lines)])
    content = "\n".join(lines).rstrip() + "\n"
    path = config.handoff_file(tid)
    try:
        with atomic.locked(path):
            atomic.atomic_write_text(path, content)
    except OSError as exc:
        return fail("IO_FAILED", "写入交接文件失败: %s" % type(exc).__name__,
                    details={"path": config.handoff_rel(tid)})
    return ok({
        "task_id": tid,
        "handoff_path": config.handoff_rel(tid),
        "bytes": len(content.encode("utf-8")),
    })
