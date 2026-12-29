"""R16-02 上下文缓存命中统计（滑动窗口）与静态前缀变化自检。

* 统计状态落在 ``context/cache_stats.json``（路径由 Config 派生，可损坏重建）；
* 首次请求按静态前缀是否复用估算命中，上游返回 usage（DeepSeek hit/miss 或
  OpenAI ``prompt_tokens_details.cached_tokens``）时使用真实数值并标 ``exact=True``；
* 每次请求写一条 ``cache_hit`` / ``cache_miss`` 日志；
* 同类型请求静态区哈希意外变化写 ``static_prefix_changed``（``alert=True``）。
"""

from __future__ import annotations

import json
import sys
from typing import Any, Dict, List, Optional, Tuple

from .. import atomic
from . import events

CACHE_STATS_SCHEMA_VERSION = 1
SAVING_RATIO = 0.97  # 缓存命中价约为未命中输入 3%（DeepSeek 官方口径），命中部分视为节省 97%


def _empty_state() -> Dict[str, Any]:
    return {
        "schema_version": CACHE_STATS_SCHEMA_VERSION,
        "static_prefix_hash": None,
        "static_prefix_tokens": 0,
        "prefix_hashes": {},
        "prefix_tokens": {},
        "last_answered_hashes": {},
        "samples": [],
        "task_peaks": {},
        "task_recent": {},
        "updated_at": None,
    }


def _read_state_raw(path) -> Tuple[Dict[str, Any], bool]:
    """返回 (state, corrupt)。文件不存在不算损坏。"""
    if not path.is_file():
        return _empty_state(), False
    try:
        obj = atomic.read_json(path)
    except (OSError, ValueError):
        return _empty_state(), True
    if not isinstance(obj, dict):
        return _empty_state(), True
    state = _empty_state()
    for key in ("static_prefix_hash",):
        if isinstance(obj.get(key), str):
            state[key] = obj[key]
    for key in ("prefix_hashes", "prefix_tokens", "last_answered_hashes",
                "task_peaks", "task_recent"):
        if isinstance(obj.get(key), dict):
            state[key] = obj[key]
    if isinstance(obj.get("samples"), list):
        state["samples"] = [s for s in obj["samples"] if isinstance(s, dict)]
    for key in ("static_prefix_tokens", "updated_at"):
        if isinstance(obj.get(key), (int, float)) and not isinstance(obj.get(key), bool):
            state[key] = int(obj[key])
    return state, False


def _safe_window(config, window: Optional[Any] = None) -> int:
    try:
        value = int(window if window is not None else getattr(config, "cache_stats_window", 100))
    except (TypeError, ValueError):
        value = 100
    return value if value > 0 else 100


def _mutate(config, fn):
    path = config.context_cache_stats_file
    with atomic.locked(path):
        state, corrupt = _read_state_raw(path)
        result = fn(state)
        state["schema_version"] = CACHE_STATS_SCHEMA_VERSION
        state["updated_at"] = events.now_ts()
        try:
            atomic.atomic_write_json(path, state)
        except OSError as exc:
            sys.stderr.write("[linren-agent] cache stats write failed: %s\n"
                             % type(exc).__name__)
        return result, corrupt


def _parse_json_or_sse(response: Any) -> Optional[Dict[str, Any]]:
    if response is None:
        return None
    if isinstance(response, dict):
        return response
    if isinstance(response, (bytes, bytearray)):
        text = bytes(response).decode("utf-8", "replace")
    elif isinstance(response, str):
        text = response
    else:
        return None
    stripped = text.strip()
    if not stripped:
        return None
    try:
        obj = json.loads(stripped)
        return obj if isinstance(obj, dict) else None
    except ValueError:
        pass
    # 兼容 SSE：取最后一个含 usage 的 data 事件
    last_usage = None
    for line in text.splitlines():
        line = line.strip()
        if not line.startswith("data:"):
            continue
        payload = line[5:].strip()
        if not payload or payload == "[DONE]":
            continue
        try:
            obj = json.loads(payload)
        except ValueError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("usage"), dict):
            last_usage = obj["usage"]
    return {"usage": last_usage} if last_usage is not None else None


def _as_int(value: Any) -> Optional[int]:
    if isinstance(value, bool) or value is None:
        return None
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def extract_usage(response: Any) -> Optional[Dict[str, Any]]:
    """从上游响应提取 token / 缓存用量；无 usage 返回 None。"""
    obj = _parse_json_or_sse(response)
    if not obj:
        return None
    usage = obj.get("usage")
    if not isinstance(usage, dict):
        return None
    prompt = _as_int(usage.get("prompt_tokens"))
    if prompt is None:
        prompt = _as_int(usage.get("input_tokens"))
    completion = _as_int(usage.get("completion_tokens"))
    if completion is None:
        completion = _as_int(usage.get("output_tokens"))
    reasoning = _as_int(usage.get("reasoning_tokens"))
    comp_details = usage.get("completion_tokens_details")
    if not isinstance(comp_details, dict):
        comp_details = usage.get("output_tokens_details")
    if isinstance(comp_details, dict) and comp_details.get("reasoning_tokens") is not None:
        reasoning = _as_int(comp_details.get("reasoning_tokens"))
    if reasoning is None:
        reasoning = _as_int(usage.get("reasoning_tokens")) or 0

    details = usage.get("prompt_tokens_details")
    if not isinstance(details, dict):
        details = usage.get("input_tokens_details")
    details = details if isinstance(details, dict) else {}

    hit_tokens = _as_int(usage.get("prompt_cache_hit_tokens"))
    miss_tokens = _as_int(usage.get("prompt_cache_miss_tokens"))
    cached = _as_int(details.get("cached_tokens"))
    if cached is None:
        cached = hit_tokens
    write = _as_int(details.get("cache_write_tokens"))
    if write is None:
        write = _as_int(details.get("cache_creation_tokens"))
    if write is None:
        write = _as_int(usage.get("cache_write_tokens"))
    if write is None:
        write = _as_int(usage.get("cache_creation_input_tokens"))
    cache_present = (cached is not None) or (hit_tokens is not None) or (write is not None)
    if cached is None:
        cached = 0
    if write is None:
        write = miss_tokens if (miss_tokens is not None and hit_tokens is not None) else 0
    if prompt is None and cached == 0 and write == 0 and completion is None:
        return None
    return {
        "has_usage": True,
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "reasoning_tokens": int(reasoning or 0),
        "prompt_cache_miss_tokens": (int(miss_tokens) if miss_tokens is not None else
                                     max(0, int(prompt or 0) - int(cached or 0))),
        "cached_tokens": int(cached),
        "cache_write_tokens": int(write),
        "exact_cache": bool(cache_present),
    }


def note_static_prefix(config, static_prefix_hash: str, static_tokens: int, *,
                       kind: str = "main", task_id: Optional[str] = None,
                       trace_id: Optional[str] = None,
                       expected_change_reason: Optional[str] = None) -> Dict[str, Any]:
    """记录本次请求静态区哈希；同类型前后不一致时写 static_prefix_changed。"""
    info_box: Dict[str, Any] = {}

    def apply(state: Dict[str, Any]) -> None:
        hashes = state.setdefault("prefix_hashes", {})
        tokens = state.setdefault("prefix_tokens", {})
        old = hashes.get(kind)
        changed = bool(old and old != static_prefix_hash)
        info_box.update({
            "changed": changed,
            "old_hash": old,
            "new_hash": static_prefix_hash,
            "expected_change_reason": expected_change_reason,
        })
        hashes[kind] = static_prefix_hash
        tokens[kind] = int(static_tokens or 0)
        if kind == "main" or not state.get("static_prefix_hash"):
            state["static_prefix_hash"] = static_prefix_hash
            state["static_prefix_tokens"] = int(static_tokens or 0)

    _mutate(config, apply)
    if info_box.get("changed"):
        reason = expected_change_reason
        alert = reason is None
        events.log_event(
            config,
            events.EVENT_STATIC_PREFIX_CHANGED,
            kind=kind,
            task_id=task_id,
            trace_id=trace_id,
            old_hash=info_box.get("old_hash"),
            new_hash=static_prefix_hash,
            alert=alert,
            reason=reason or "unexpected",
        )
    return info_box


def record_response(config, *, trace_id: Optional[str] = None,
                    task_id: Optional[str] = None, kind: str = "main",
                    static_prefix_hash: Optional[str] = None,
                    static_tokens: int = 0,
                    token_estimate: Optional[int] = None,
                    response: Any = None,
                    usage: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """记录一次模型请求结果，写 cache_hit/cache_miss，返回样本与聚合统计。"""
    parsed: Optional[Dict[str, Any]]
    if isinstance(usage, dict):
        # 统一换算上游 usage 字段（DeepSeek: prompt_cache_hit_tokens/prompt_cache_miss_tokens，
        # OpenAI: prompt_tokens_details.cached_tokens），避免命中数被当 0。
        norm = extract_usage({"usage": usage})
        if norm is not None:
            parsed = dict(norm)
        else:
            parsed = dict(usage)
        parsed.setdefault("has_usage", True)
        parsed.setdefault("exact_cache", True)
        parsed.setdefault("cached_tokens", 0)
        parsed.setdefault("cache_write_tokens", 0)
        parsed.setdefault("prompt_tokens", None)
    else:
        parsed = extract_usage(response)
    window = _safe_window(config)
    sample_box: Dict[str, Any] = {}

    def apply(state: Dict[str, Any]) -> None:
        hashes = state.get("prefix_hashes") if isinstance(state.get("prefix_hashes"), dict) else {}
        if not static_prefix_hash:
            static_prefix_hash_eff = hashes.get(kind) or state.get("static_prefix_hash")
        else:
            static_prefix_hash_eff = static_prefix_hash
        prefix_tokens = int(static_tokens or 0)
        if not prefix_tokens:
            pt = state.get("prefix_tokens") if isinstance(state.get("prefix_tokens"), dict) else {}
            prefix_tokens = int(pt.get(kind) or state.get("static_prefix_tokens") or 0)
        answered = state.setdefault("last_answered_hashes", {})
        prev_answered = answered.get(kind)

        if parsed and parsed.get("has_usage"):
            prompt_tokens = parsed.get("prompt_tokens")
            if prompt_tokens is None:
                prompt_tokens = int(token_estimate or 0)
            prompt_tokens = int(prompt_tokens or 0)
            if parsed.get("exact_cache"):
                cached = int(parsed.get("cached_tokens") or 0)
                write = int(parsed.get("cache_write_tokens") or 0)
                exact = True
            else:
                same_prefix = bool(prev_answered and static_prefix_hash_eff
                                   and prev_answered == static_prefix_hash_eff)
                cached = prefix_tokens if same_prefix else 0
                write = 0 if same_prefix else prefix_tokens
                exact = False
        else:
            prompt_tokens = int(token_estimate or 0)
            same_prefix = bool(prev_answered and static_prefix_hash_eff
                               and prev_answered == static_prefix_hash_eff)
            cached = prefix_tokens if same_prefix else 0
            write = 0 if same_prefix else prefix_tokens
            exact = False
        cached = max(0, cached)
        write = max(0, write)
        hit = cached > 0
        saving = int(round(cached * SAVING_RATIO))
        context_tokens = int(token_estimate or prompt_tokens or 0)
        ts = events.now_ts()
        sample = {
            "ts": ts,
            "trace_id": trace_id,
            "task_id": task_id,
            "kind": kind,
            "static_prefix_hash": static_prefix_hash_eff,
            "static_tokens": prefix_tokens,
            "prompt_tokens": prompt_tokens,
            "cached_tokens": cached,
            "cache_write_tokens": write,
            "miss_tokens": max(0, prompt_tokens - cached),
            "completion_tokens": int(parsed.get("completion_tokens") or 0) if (parsed and parsed.get("has_usage")) else 0,
            "reasoning_tokens": int(parsed.get("reasoning_tokens") or 0) if (parsed and parsed.get("has_usage")) else 0,
            "hit": hit,
            "estimated_saving_tokens": saving,
            "exact": bool(exact),
            "context_tokens": context_tokens,
        }
        samples = state.setdefault("samples", [])
        samples.append(sample)
        if len(samples) > window:
            del samples[:-window]
        if static_prefix_hash_eff:
            answered[kind] = static_prefix_hash_eff
        peaks = state.setdefault("task_peaks", {})
        if task_id:
            peaks[task_id] = max(int(peaks.get(task_id) or 0),
                                 context_tokens, prompt_tokens)
        sample_box["sample"] = dict(sample)

    _mutate(config, apply)
    sample = sample_box.get("sample") or {}
    hit = bool(sample.get("hit"))
    events.log_event(
        config,
        events.EVENT_CACHE_HIT if hit else events.EVENT_CACHE_MISS,
        task_id=task_id,
        trace_id=trace_id,
        kind=kind,
        static_prefix_hash=sample.get("static_prefix_hash"),
        prompt_tokens=sample.get("prompt_tokens"),
        cached_tokens=sample.get("cached_tokens"),
        cache_write_tokens=sample.get("cache_write_tokens"),
        exact=sample.get("exact"),
        hit=hit,
        estimated_saving_tokens=sample.get("estimated_saving_tokens"),
        completion_tokens=sample.get("completion_tokens"),
        reasoning_tokens=sample.get("reasoning_tokens"),
    )
    return sample


def get_cache_stats(config, *, window: Optional[Any] = None) -> Tuple[bool, Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    """返回滑动窗口缓存统计（接口 context/cache_stats 的数据源）。"""
    from ..errors import fail, ok
    path = config.context_cache_stats_file
    try:
        with atomic.locked(path):
            state, corrupt = _read_state_raw(path)
    except OSError as exc:
        return fail("IO_FAILED", "读取缓存统计失败: %s" % type(exc).__name__,
                    details={"path": config.rel("context", "cache_stats.json")})
    w = _safe_window(config, window)
    samples = list(state.get("samples") or [])[-w:]
    total = len(samples)
    read = sum(int(s.get("cached_tokens") or 0) for s in samples)
    write = sum(int(s.get("cache_write_tokens") or 0) for s in samples)
    saving = sum(int(s.get("estimated_saving_tokens") or 0) for s in samples)
    prompt_total = sum(int(s.get("prompt_tokens") or 0) for s in samples)
    miss_total = sum(int(s.get("miss_tokens") or 0) for s in samples)
    completion_total = sum(int(s.get("completion_tokens") or 0) for s in samples)
    reasoning_total = sum(int(s.get("reasoning_tokens") or 0) for s in samples)
    hits = sum(1 for s in samples if s.get("hit"))
    hit_rate = round((hits / total), 4) if total else 0.0
    token_hit_rate = round((read / prompt_total), 4) if prompt_total else 0.0
    return ok({
        "hit_rate": hit_rate,
        "total_requests": total,
        "cache_read_tokens": read,
        "cache_write_tokens": write,
        "miss_tokens": miss_total,
        "completion_tokens": completion_total,
        "reasoning_tokens": reasoning_total,
        "estimated_saving_tokens": saving,
        "static_prefix_hash": state.get("static_prefix_hash"),
        "window": w,
        "cache_hit_requests": hits,
        "cache_miss_requests": total - hits,
        "token_hit_rate": token_hit_rate,
        "exact": bool(samples) and all(bool(s.get("exact")) for s in samples),
        "rebuilt_from_corrupt": corrupt,
    })


# ------------------------- R16-03/04 预留的会话级上下文指标 -------------------------

def get_task_context_metrics(config, task_id: Any) -> Dict[str, Any]:
    path = config.context_cache_stats_file
    if not task_id:
        return {"peak": 0, "recent": []}
    try:
        with atomic.locked(path):
            state, _corrupt = _read_state_raw(path)
    except OSError:
        return {"peak": 0, "recent": []}
    peaks = state.get("task_peaks") if isinstance(state.get("task_peaks"), dict) else {}
    recent = state.get("task_recent") if isinstance(state.get("task_recent"), dict) else {}
    peak = 0
    try:
        peak = int(peaks.get(str(task_id)) or 0)
    except (TypeError, ValueError):
        peak = 0
    items = recent.get(str(task_id))
    items = [int(x) for x in items if isinstance(x, (int, float)) and not isinstance(x, bool)] \
        if isinstance(items, list) else []
    return {"peak": peak, "recent": items}


def note_context_metrics(config, task_id: Any, tokens: int, *,
                         recent_window: int = 10) -> Dict[str, Any]:
    """记录会话上下文峰值与最近 token 水位（供 median / peak 红线使用）。"""
    if not task_id:
        return {"peak": 0, "recent": []}
    tid = str(task_id)
    tokens = max(0, int(tokens or 0))
    box: Dict[str, Any] = {}

    def apply(state: Dict[str, Any]) -> None:
        peaks = state.setdefault("task_peaks", {})
        recent = state.setdefault("task_recent", {})
        peak = max(int(peaks.get(tid) or 0), tokens)
        peaks[tid] = peak
        items = recent.get(tid)
        if not isinstance(items, list):
            items = []
        items.append(tokens)
        recent[tid] = items[-recent_window:]
        box["peak"] = peak
        box["recent"] = list(recent[tid])

    _mutate(config, apply)
    return {"peak": int(box.get("peak") or 0), "recent": list(box.get("recent") or [])}


def mark_task_compressed(config, task_id: Any) -> None:
    """压缩后清空该任务近期水位样本，避免旧的高水位持续触发 median 压缩。"""
    if not task_id:
        return
    tid = str(task_id)

    def apply(state: Dict[str, Any]) -> None:
        recent = state.get("task_recent")
        if isinstance(recent, dict):
            recent[tid] = []

    _mutate(config, apply)


def reset_task_peak(config, task_id: Any) -> None:
    """清掉某会话的峰值/近期水位（超峰值后自动压缩并继续，不永久拒绝该会话）。"""
    if not task_id:
        return
    tid = str(task_id)

    def apply(state: Dict[str, Any]) -> None:
        peaks = state.get("task_peaks")
        if isinstance(peaks, dict):
            peaks[tid] = 0
        recent = state.get("task_recent")
        if isinstance(recent, dict):
            recent[tid] = []

    _mutate(config, apply)


def reset_cache_stats(config) -> None:
    """删除统计状态（可重建数据，安全）。"""
    path = config.context_cache_stats_file
    try:
        with atomic.locked(path):
            if path.is_file():
                path.unlink()
    except OSError:
        pass
