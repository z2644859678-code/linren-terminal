"""R15 ContextBuilder：AI 请求上下文唯一入口（工单 7.2 / 7.8）。

* 只组装上下文：不执行命令、不写任务状态、不调模型；
* ``max_request`` 超限返回 ``BUDGET_EXCEEDED``，不静默截断；
* 每次只注入当前任务工作集（目标/约束/未完成事项/引用摘要/当前任务历史），
  另一任务的对话与工具输出不会混入。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any, Dict, List, Optional, Tuple

from .. import ids, paths
from ..errors import Result, fail, ok
from . import cache_stats, env_table, guardrails
from .prompts import (
    CAPABILITY_TABLE,
    ENV_TABLE,
    SYSTEM_PROMPT,
)
from .token_counter import TokenCounter

BUILT_CONTEXT_KEYS = (
    "task_id", "messages", "injected_resources", "omitted_resources",
    "token_estimate", "budget", "trace_id",
)


def _item_text(item: Any) -> str:
    if isinstance(item, str):
        return item
    try:
        return json.dumps(item, ensure_ascii=False)
    except (TypeError, ValueError):
        return str(item)


class ContextBuilder:
    """唯一上下文组装入口。"""

    def __init__(self, task_store, workspace, resources, tokenizer, config) -> None:
        self.tasks = task_store
        self.workspace = workspace
        self.resources = resources
        self.tokenizer = tokenizer if tokenizer is not None else TokenCounter()
        self.config = config
        # 常驻表：分别受 env_table/capability 预算约束，与任务/会话无关，不随会话增长
        self.capability_table_text = self.tokenizer.truncate(
            CAPABILITY_TABLE, self.config.capability_table_max_tokens
        )
        # R16-01：环境表按结构签名重建（目录树/工具清单/插件启停），稳定时字节级复用
        env_info = env_table.current_env_table(self.config, self.tokenizer)
        self.env_table_text = env_info.get("text", "")
        self.env_signature = env_info.get("signature", "")
        self._pending_env_reason = env_info.get("reason") if env_info.get("rebuilt") else None
        self._build_metas: Dict[str, Dict[str, Any]] = {}

    # ------------------------- 内部 -------------------------
    def _fail_budget(self, stage: str, token_estimate: int, effective_max: int,
                     extra: Optional[Dict[str, Any]] = None) -> Result:
        details: Dict[str, Any] = {
            "stage": stage,
            "token_estimate": int(token_estimate),
            "max_request": int(effective_max),
            "budget": dict(self.config.context_budget),
        }
        if extra:
            details.update(extra)
        return fail("BUDGET_EXCEEDED", "上下文超出 Token 预算（%s）" % stage,
                    retryable=True, details=details)

    def _kind_of(self, task: Dict[str, Any]) -> str:
        meta = task.get("meta")
        if isinstance(meta, dict):
            kind = meta.get("kind")
            if isinstance(kind, str) and kind == "main":
                return kind
        return "main"

    @staticmethod
    def _static_hash(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]

    def _remember_meta(self, trace_id: str, meta: Dict[str, Any]) -> None:
        self._build_metas[trace_id] = dict(meta)
        if len(self._build_metas) > 128:
            for key in list(self._build_metas.keys())[:-128]:
                self._build_metas.pop(key, None)

    def get_build_meta(self, trace_id: Any) -> Optional[Dict[str, Any]]:
        if not isinstance(trace_id, str):
            return None
        meta = self._build_metas.get(trace_id)
        return dict(meta) if isinstance(meta, dict) else None

    def _refresh_env_table(self, task_id: Optional[str],
                           trace_id: Optional[str]) -> Dict[str, Any]:
        """每次构建检查环境结构签名；仅结构变化时重建并记 env_table_rebuild。"""
        info = env_table.current_env_table(
            self.config, self.tokenizer, task_id=task_id, trace_id=trace_id
        )
        new_text = info.get("text", "")
        new_sig = info.get("signature", "")
        if info.get("rebuilt"):
            self.env_table_text = new_text
            if new_sig:
                self.env_signature = new_sig
            if not self._pending_env_reason:
                self._pending_env_reason = info.get("reason")
        elif new_sig and new_sig != self.env_signature:
            # 其他实例已按新结构重建环境表：本实例同步并视为预期变化
            self.env_table_text = new_text
            self.env_signature = new_sig
            if not self._pending_env_reason:
                self._pending_env_reason = "env_table_updated"
        elif new_text != self.env_table_text:
            self.env_table_text = new_text
        return info

    def _take_env_reason(self) -> Optional[str]:
        reason = self._pending_env_reason
        self._pending_env_reason = None
        return reason

    def _compose_static(self, kind: str = "main") -> str:
        # 静态区（前缀缓存区）：System Prompt → 能力表 → 常驻环境表常量 → 固定约定。
        # 这一段必须只含常量：不含会话号、任务目标、目录扫描结果、模式开关等任何易变内容，
        # 这样同一会话/跨任务/跨窗口前缀保持字节级一致，DeepSeek 前缀缓存才能命中。
        # 动态内容（任务工作集/环境快照/资源/运行状态）放到消息尾部独立状态块。
        parts = [SYSTEM_PROMPT]
        if self.capability_table_text:
            parts.append(self.capability_table_text)
        parts.append(ENV_TABLE)
        return "\n\n".join(p for p in parts if p)

    def _read_candidates(self, task: Dict[str, Any],
                         resource_ids: Optional[List[str]]) -> Tuple[List[Dict[str, Any]], Optional[str]]:
        """读取资源候选摘要（L0/L1）；单个资源失败不使整个构建失败。"""
        task_ref_ids = set()
        for ref in task.get("refs") or []:
            if not isinstance(ref, dict):
                continue
            raw_rid = ref.get("resource_id")
            if not isinstance(raw_rid, str):
                continue
            try:
                task_ref_ids.add(paths.validate_relative_path(
                    raw_rid, field="refs.resource_id"))
            except paths.PathEscaped:
                continue
        ordered: List[Tuple[str, int, bool]] = []
        seen = set()
        if resource_ids is not None:
            if not isinstance(resource_ids, list):
                return [], "resource_ids 必须是字符串数组"
            for raw in resource_ids:
                try:
                    rid = paths.validate_relative_path(raw, field="resource_ids")
                except paths.PathEscaped as exc:
                    return [], str(exc)
                if rid not in seen:
                    seen.add(rid)
                    ordered.append((rid, 1, True))
        for ref in task.get("refs") or []:
            if not isinstance(ref, dict):
                continue
            rid = ref.get("resource_id")
            if not isinstance(rid, str) or rid in seen:
                continue
            try:
                rid = paths.validate_relative_path(rid, field="refs.resource_id")
            except paths.PathEscaped:
                continue
            level = ref.get("level", 1)
            if level not in (0, 1, 2):
                level = 1
            seen.add(rid)
            ordered.append((rid, int(level), False))
        results: List[Dict[str, Any]] = []
        for rid, level, explicit in ordered:
            entry: Dict[str, Any] = {
                "resource_id": rid, "injectable": False, "text": "",
                "root": None, "explicit": bool(explicit),
                "is_task_ref": rid in task_ref_ids,
            }
            if level == 0:
                good, data, _err = self.resources.read(rid, level=0)
                if good and data and data.get("kind") == "text":
                    entry.update({
                        "injectable": True,
                        "text": "【资源 %s】\n%s" % (rid, data.get("l0_text", "")),
                        "root": "L0",
                    })
            else:
                good, data, _err = self.resources.read(rid, level=1)
                if (
                    good and data and data.get("injectable")
                    and isinstance(data.get("summary"), str) and data["summary"].strip()
                ):
                    suffix = "（L2 全文可按需读取）" if level == 2 else ""
                    entry.update({
                        "injectable": True,
                        "text": "【资源 %s · L1 摘要】%s\n%s" % (
                            rid, suffix, data["summary"]),
                        "root": "L1",
                    })
            results.append(entry)
        return results, None

    def _select_resources(self, candidates: List[Dict[str, Any]],
                          ws_tokens: int, ws_cap: int, *,
                          allow_l1: bool = True,
                          allow_external: bool = True) -> Tuple[
            List[str], List[str], List[str], int, List[str], List[str]]:
        """按固定降级顺序选择资源：L1 摘要可在降级时砍掉，L0 优先保留。"""
        injected: List[str] = []
        omitted: List[str] = []
        blocks: List[str] = []
        dropped_l1: List[str] = []
        dropped_external: List[str] = []
        used_ws = ws_tokens
        for cand in candidates:
            rid = cand["resource_id"]
            if (not allow_l1 and cand.get("root") == "L1"
                    and cand.get("is_task_ref")):
                omitted.append(rid)
                dropped_l1.append(rid)
                continue
            if not allow_external and not cand.get("is_task_ref"):
                omitted.append(rid)
                dropped_external.append(rid)
                continue
            if not cand.get("injectable"):
                omitted.append(rid)
                continue
            text = cand.get("text") or ""
            cost = self.tokenizer.count_text(text)
            if used_ws + cost <= ws_cap:
                used_ws += cost
                injected.append(rid)
                blocks.append(text)
            else:
                omitted.append(rid)
        return injected, omitted, blocks, used_ws, dropped_l1, dropped_external

    # ------------------------- 公开接口 -------------------------
    def build(self, task_id: Any, user_input: Any, *,
              resource_ids: Optional[List[str]] = None,
              max_tokens: Optional[int] = None) -> Result:
        try:
            tid = ids.validate_id(task_id, "task_id")
        except ids.InvalidId as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        if not isinstance(user_input, str):
            return fail("INVALID_ARGUMENT", "user_input 必须是字符串")
        if max_tokens is not None and (
            not isinstance(max_tokens, int) or isinstance(max_tokens, bool) or max_tokens <= 0
        ):
            return fail("INVALID_ARGUMENT", "max_tokens 必须是正整数或 null")
        good, task, err = self.tasks.get(tid)
        if not good:
            return False, None, err
        budget = {
            "always": int(self.config.context_budget["always"]),
            "task_working_set": int(self.config.context_budget["task_working_set"]),
            "max_request": int(self.config.context_budget["max_request"]),
        }
        effective_max = guardrails.effective_request_limit(self.config, max_tokens)
        trace_id = ids.new_id("ctx")
        kind = self._kind_of(task)

        env_info = self._refresh_env_table(tid, trace_id)
        static_system = self._compose_static("main")
        static_hash = self._static_hash(static_system)
        static_tokens = self.tokenizer.count_text(static_system)
        env_reason = self._take_env_reason()
        static_tables_tokens = (
            self.tokenizer.count_text(self.env_table_text)
            + self.tokenizer.count_text(self.capability_table_text)
        )
        good_always, _gpay, gerr = guardrails.check_always(
            self.config, static_tables_tokens, task_id=tid, trace_id=trace_id)
        if not good_always:
            return False, None, gerr
        cache_stats.note_static_prefix(
            self.config, static_hash, static_tokens, kind="main",
            task_id=tid, trace_id=trace_id,
            expected_change_reason=env_reason,
        )
        static_meta = {
            "trace_id": trace_id,
            "task_id": tid,
            "kind": kind,
            "static_prefix_hash": static_hash,
            "static_prefix_tokens": static_tokens,
            "static_prefix_bytes": len(static_system.encode("utf-8")),
            "static_tables_tokens": static_tables_tokens,
            "env_rebuild_reason": env_reason,
            "env_signature": self.env_signature,
            "env_signature_changed": bool(env_info.get("rebuilt")),
        }

        # ---- 任务工作集（强制部分） ----
        ws_lines: List[str] = ["【任务工作集】", "任务ID: %s" % tid,
                               "目标: %s" % str(task.get("goal") or "")]
        constraints = [c for c in (task.get("constraints") or []) if isinstance(c, str)]
        if constraints:
            ws_lines.append("约束:\n" + "\n".join("- " + c for c in constraints))
        open_items = task.get("open_items") or []
        if open_items:
            ws_lines.append("未完成事项:\n" + "\n".join("- " + _item_text(x) for x in open_items))
        summary = task.get("summary")
        if isinstance(summary, str) and summary.strip():
            ws_lines.append("历史压缩摘要:\n" + summary.strip())
        tool_outputs = [x for x in (task.get("tool_outputs") or []) if isinstance(x, dict)]
        if tool_outputs:
            out_lines = []
            for item in tool_outputs[-5:]:
                summary_text = str(item.get("summary") or "").strip().replace("\n", " ")[:260]
                out_lines.append("- %s [%s] %s（指针: %s）" % (
                    item.get("output_id") or "output",
                    item.get("source") or "tool",
                    summary_text or "(无摘要)",
                    item.get("path") or "unavailable",
                ))
            ws_lines.append("工具输出摘要（按指针读取全文）:\n" + "\n".join(out_lines))
        ws_block = "\n".join(ws_lines)
        ws_tokens = self.tokenizer.count_text(ws_block)
        ws_cap = guardrails.limits(self.config)["task_working_set"]
        if ws_tokens > ws_cap:
            guardrails.log_request_reject(
                self.config, ws_tokens, ws_cap, task_id=tid, trace_id=trace_id,
                step="task_working_set")
            return self._fail_budget(
                "task_working_set", ws_tokens, effective_max,
                {"working_set_tokens": ws_tokens, "task_working_set": ws_cap},
            )

        # ---- 资源摘要（根据剩余工作集预算注入/省略） ----
        candidates, arg_err = self._read_candidates(task, resource_ids)
        if arg_err:
            return fail("INVALID_ARGUMENT", arg_err)
        (injected, omitted, resource_blocks, used_ws,
         _drop_l1_init, _drop_ext_init) = self._select_resources(
            candidates, ws_tokens, ws_cap)

        # ---- 当前任务的历史对话（整条保留；超预算明确报错，由运行时压缩后重试） ----
        history_messages: List[Dict[str, str]] = []
        history_start = 0
        history_total = 0
        good_snap, snap_data, snap_err = self.workspace.load_snapshot(tid)
        if good_snap and snap_data:
            snap = snap_data.get("snapshot") or {}
            dialogue = snap.get("dialogue") if isinstance(snap.get("dialogue"), list) else []
            try:
                start = int(snap.get("compressed_upto") or 0)
            except (TypeError, ValueError):
                start = 0
            start = max(0, min(start, len(dialogue)))
            history_start = start
            history_total = len(dialogue)
            recent = dialogue[start:]
            available: List[Dict[str, str]] = []
            for item in recent:
                if not isinstance(item, dict):
                    continue
                role = item.get("role")
                content = item.get("content")
                if role not in ("user", "assistant") or not isinstance(content, str):
                    continue
                available.append({"role": role, "content": content})
            remaining = ws_cap - used_ws
            fit_count = 0
            used_history = 0
            for msg in reversed(available):
                cost = self.tokenizer.count_message_list([msg])
                if used_history + cost > remaining:
                    break
                used_history += cost
                fit_count += 1
            if fit_count < len(available):
                # 不用截断/丢弃旧消息冒充压缩：返回 BUDGET_EXCEEDED，由运行时压缩当前任务历史
                hypothetic = [{"role": "system", "content": static_system}]
                hypothetic.extend(available)
                hypothetic.append({"role": "user", "content": ws_block})
                hypothetic.append({"role": "user", "content": user_input})
                est = self.tokenizer.count_message_list(hypothetic)
                return self._fail_budget(
                    "history", est, effective_max,
                    {"history_total": len(available),
                     "history_fit": fit_count,
                     "history_pending": len(available) - fit_count,
                     "history_start": start,
                     "history_end": len(dialogue),
                     "remaining_working_set": max(0, remaining),
                     "can_compress": True},
                )
            history_messages = available
        elif not good_snap and snap_err and snap_err.get("code") != "NOT_FOUND":
            # 恢复点损坏且无备份：不静默当作空历史
            return False, None, snap_err

        def _compose(blocks: List[str]) -> Tuple[List[Dict[str, str]], int]:
            # 消息顺序（DeepSeek 前缀缓存友好，只追加不改写）：
            #   [0] system：静态常量区（跨请求/跨任务字节一致）
            #   [1..k] history：历史对话（只追加）
            #   state 块：任务工作集 + 环境快照 + 资源摘要（动态，放在历史之后、输入之前）
            #   [last] user：本轮用户输入（保持最后一条，协议与续跑逻辑依赖）
            state_content = ws_block
            if self.env_table_text:
                state_content += "\n\n【运行环境快照】\n" + self.env_table_text
            if blocks:
                state_content += "\n\n" + "\n\n".join(blocks)
            msgs: List[Dict[str, str]] = [{"role": "system", "content": static_system}]
            msgs.extend(history_messages)
            if state_content:
                msgs.append({"role": "user", "content": state_content})
            msgs.append({"role": "user", "content": user_input})
            return msgs, self.tokenizer.count_message_list(msgs)

        messages, token_estimate = _compose(resource_blocks)
        downgrade_steps: List[Dict[str, Any]] = []

        # R16-03：单请求超 max_request → 固定降级顺序：先砍 L1 摘要 → 再砍非当前任务引用
        # （不砍目标/约束/未完成事项）；仍超才报错。
        if guardrails.request_exceeded(self.config, token_estimate, effective_max):
            if any(c.get("root") == "L1" and c.get("is_task_ref")
                   for c in candidates):
                guardrails.log_request_downgrade(
                    self.config, token_estimate, effective_max,
                    task_id=tid, trace_id=trace_id, step="drop_l1")
                (inj2, om2, blocks2, used2,
                 dropped_l1, _de) = self._select_resources(
                    candidates, ws_tokens, ws_cap, allow_l1=False, allow_external=True)
                msg2, est2 = _compose(blocks2)
                downgrade_steps.append({
                    "step": "drop_l1", "dropped": dropped_l1,
                    "before": token_estimate, "after": est2,
                })
                injected, omitted, resource_blocks, used_ws = inj2, om2, blocks2, used2
                messages, token_estimate = msg2, est2
            if guardrails.request_exceeded(self.config, token_estimate, effective_max):
                if any(not c.get("is_task_ref") for c in candidates):
                    guardrails.log_request_downgrade(
                        self.config, token_estimate, effective_max,
                        task_id=tid, trace_id=trace_id, step="drop_external_refs")
                    (inj3, om3, blocks3, used3,
                     _dl3, dropped_ext) = self._select_resources(
                        candidates, ws_tokens, ws_cap, allow_l1=False,
                        allow_external=False)
                    msg3, est3 = _compose(blocks3)
                    downgrade_steps.append({
                        "step": "drop_external_refs", "dropped": dropped_ext,
                        "before": token_estimate, "after": est3,
                    })
                    injected, omitted, resource_blocks, used_ws = inj3, om3, blocks3, used3
                    messages, token_estimate = msg3, est3
            if guardrails.request_exceeded(self.config, token_estimate, effective_max):
                guardrails.log_request_reject(
                    self.config, token_estimate, effective_max,
                    task_id=tid, trace_id=trace_id, step="still_over")
                return self._fail_budget(
                    "max_request", token_estimate, effective_max,
                    {"history_messages": len(history_messages),
                     "injected_resources": len(injected),
                     "downgrade_attempted": bool(downgrade_steps),
                     "downgrade_steps": downgrade_steps},
                )

        # R16-03：上下文中位超 warn_median → 自动触发压缩（保留目标/约束/决策/路径）
        recent_metrics = cache_stats.get_task_context_metrics(self.config, tid)
        median_info = guardrails.check_median(
            self.config, recent_metrics.get("recent") or [], token_estimate,
            task_id=tid, trace_id=trace_id)
        if median_info["exceeded"]:
            can_compress = history_total > history_start
            return fail(
                "BUDGET_EXCEEDED", "上下文水位超过压缩红线（median）",
                retryable=True,
                details={
                    "stage": "median", "rule": "median",
                    "threshold": median_info["threshold"],
                    "actual": median_info["actual"],
                    "median": median_info["actual"],
                    "token_estimate": token_estimate,
                    "max_request": effective_max,
                    "history_start": history_start,
                    "history_end": history_total,
                    "can_compress": can_compress,
                    "budget": budget,
                },
            )

        meta = dict(static_meta)
        meta.update({
            "token_estimate": token_estimate,
            "injected_resources": list(injected),
            "omitted_resources": list(omitted),
            "downgraded": bool(downgrade_steps),
            "downgrade_steps": downgrade_steps,
        })
        self._remember_meta(trace_id, meta)
        return ok({
            "task_id": tid,
            "messages": messages,
            "injected_resources": injected,
            "omitted_resources": omitted,
            "token_estimate": token_estimate,
            "budget": budget,
            "trace_id": trace_id,
        })
