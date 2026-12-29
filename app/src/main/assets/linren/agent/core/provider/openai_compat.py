# -*- coding: utf-8 -*-
"""OpenAI-compatible Chat Completions provider (stream + tool_calls)."""
from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from typing import Any, Callable, Dict, List, Optional

# 正在读取中的上游响应：任务被取消时由其它线程直接 close()，
# 阻塞在 readline 上的流会立刻抛异常退出，不再等 150s 超时。
_ACTIVE_LOCK = threading.Lock()
_ACTIVE_RESP: Dict[str, Any] = {}


def abort_stream(key: str) -> bool:
    """立即断开某个任务正在进行的上游流式响应（线程安全，幂等）。"""
    k = str(key or "")
    if not k:
        return False
    with _ACTIVE_LOCK:
        res = _ACTIVE_RESP.pop(k, None)
    if res is None:
        return False
    try:
        res.close()
    except Exception:  # noqa: BLE001
        pass
    try:
        sock = getattr(res, "fp", None)
        raw = getattr(sock, "raw", None)
        fp = getattr(raw, "_sock", None)
        if fp is not None:
            fp.close()
    except Exception:  # noqa: BLE001
        pass
    return True


def _register_resp(key: str, res: Any) -> None:
    k = str(key or "")
    if not k or res is None:
        return
    with _ACTIVE_LOCK:
        _ACTIVE_RESP[k] = res


def _unregister_resp(key: str, res: Any) -> None:
    k = str(key or "")
    if not k:
        return
    with _ACTIVE_LOCK:
        if _ACTIVE_RESP.get(k) is res:
            _ACTIVE_RESP.pop(k, None)


class UpstreamError(Exception):
    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = int(status or 502)
        self.message = str(message or "upstream error")


def _human_error(raw: str) -> str:
    raw = (raw or "").strip()
    if not raw:
        return ""
    try:
        obj = json.loads(raw)
        if isinstance(obj, dict):
            err = obj.get("error")
            if isinstance(err, dict):
                return str(err.get("message") or err.get("code") or raw)[:500]
            if isinstance(err, str):
                return err[:500]
            if obj.get("message"):
                return str(obj["message"])[:500]
    except ValueError:
        pass
    return raw[:500]


def accumulate_tool_call(acc: Dict[int, Dict[str, Any]], tc: Dict[str, Any],
                         fallback_index: int = 0) -> None:
    if not isinstance(tc, dict):
        return
    try:
        idx = int(tc.get("index") if tc.get("index") is not None else fallback_index)
    except (TypeError, ValueError):
        idx = fallback_index
    slot = acc.setdefault(idx, {
        "id": "",
        "type": "function",
        "function": {"name": "", "arguments": ""},
    })
    if tc.get("id"):
        slot["id"] = str(tc["id"])
    fn = tc.get("function") if isinstance(tc.get("function"), dict) else {}
    if fn.get("name"):
        slot["function"]["name"] = str(fn["name"])
    if fn.get("arguments") is not None:
        slot["function"]["arguments"] = str(slot["function"].get("arguments") or "") + str(
            fn.get("arguments") or ""
        )


def _friendly_transport_error(e: Exception) -> str:
    """把底层网络异常翻译成用户能看懂的说明（原始异常名附在括号里方便排查）。"""
    name = type(e).__name__
    msg = str(e) or name
    low = msg.lower()
    if "RemoteDisconnected" in name or "remote end closed" in low:
        return "模型服务连接被远端断开（%s）" % msg[:120]
    if "timed out" in low or isinstance(e, TimeoutError):
        return "模型服务响应超时（%s）" % msg[:120]
    if "reset" in low or "broken pipe" in low or "aborted" in low:
        return "模型服务连接被重置（%s）" % msg[:120]
    return "模型服务连接异常：%s" % msg[:200]


def stream_chat(
    base: str,
    api_key: str,
    payload: Dict[str, Any],
    on_text: Optional[Callable[[str], None]] = None,
    timeout: int = 150,
    should_stop: Optional[Callable[[], bool]] = None,
    cancel_key: str = "",
    on_reasoning: Optional[Callable[[str], None]] = None,
) -> Dict[str, Any]:
    """POST {base}/chat/completions — SSE or JSON; returns content/tool_calls/usage.

    should_stop：流式读取期间每个数据块检查一次，用户暂停任务时尽快中止上游请求。
    传输层异常统一转为 UpstreamError（中文说明），不再把英文底层异常直接抛进对话。
    """
    if should_stop is not None:
        try:
            if should_stop():
                raise UpstreamError(499, "任务已取消")
        except UpstreamError:
            raise
        except Exception:  # noqa: BLE001
            pass
    url = str(base).rstrip("/") + "/chat/completions"
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    # 流式默认请求 usage（DeepSeek/OpenAI 需 stream_options.include_usage 才回传 token 与缓存命中数）；
    # 个别兼容层不认识该字段时 400 自动去掉重试。
    send_payload = payload
    added_usage_opt = False
    if isinstance(payload, dict) and payload.get("stream") and "stream_options" not in payload:
        send_payload = dict(payload)
        send_payload["stream_options"] = {"include_usage": True}
        added_usage_opt = True

    def _open(pl):
        raw_body = json.dumps(pl, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(url, data=raw_body, headers=headers, method="POST")
        return urllib.request.urlopen(req, timeout=timeout)

    def _http_err(e):
        try:
            return e.read().decode("utf-8", "replace")
        except Exception:  # noqa: BLE001
            return ""

    def _open_with_fallback(pl):
        """兼容层不认的可选字段（stream_options / max_tokens）400 时去掉重试一次。"""
        cur = pl
        for _ in range(3):
            try:
                return _open(cur)
            except urllib.error.HTTPError as e:
                raw_err = _http_err(e)
                low = raw_err.lower()
                if int(getattr(e, "code", 0) or 0) not in (400, 422) or not isinstance(cur, dict):
                    raise UpstreamError(e.code, _human_error(raw_err) or ("HTTP %s" % e.code))
                nxt = dict(cur)
                dropped = False
                if "stream_options" in nxt and ("stream_options" in low or "stream option" in low):
                    nxt.pop("stream_options", None)
                    dropped = True
                if any(k in nxt for k in ("max_tokens", "max_completion_tokens")) and (
                        "max_tokens" in low or "max completion" in low or "max_completion" in low
                        or "maximum" in low or "length" in low and "invalid" in low):
                    nxt.pop("max_tokens", None)
                    nxt.pop("max_completion_tokens", None)
                    dropped = True
                if not dropped:
                    raise UpstreamError(e.code, _human_error(raw_err) or ("HTTP %s" % e.code))
                cur = nxt
            except UpstreamError:
                raise
            except Exception as e:  # noqa: BLE001
                raise UpstreamError(502, _friendly_transport_error(e))
        raise UpstreamError(400, "上游拒绝请求参数")

    try:
        res = _open_with_fallback(send_payload)
    except UpstreamError:
        raise
    except Exception as e:  # noqa: BLE001
        raise UpstreamError(502, _friendly_transport_error(e))
    _register_resp(cancel_key, res)

    text_parts: List[str] = []
    reasoning_parts: List[str] = []
    tool_acc: Dict[int, Dict[str, Any]] = {}
    usage: Optional[Dict[str, Any]] = None
    finish_reason: str = ""
    try:
        ctype = (res.headers.get("Content-Type") or "").lower()
        if "text/event-stream" in ctype:
            for raw_line in res:
                if should_stop is not None:
                    try:
                        if should_stop():
                            raise UpstreamError(499, "任务已取消")
                    except UpstreamError:
                        raise
                    except Exception:  # noqa: BLE001
                        pass
                line = raw_line.decode("utf-8", "replace").strip()
                if not line or line.startswith(":") or not line.startswith("data:"):
                    continue
                data_str = line[5:].strip()
                if data_str == "[DONE]":
                    break
                try:
                    obj = json.loads(data_str)
                except ValueError:
                    continue
                if not isinstance(obj, dict):
                    continue
                if obj.get("error") and not obj.get("choices"):
                    raise UpstreamError(502, _human_error(data_str))
                if isinstance(obj.get("usage"), dict):
                    usage = obj["usage"]
                for ch in obj.get("choices") or []:
                    if not isinstance(ch, dict):
                        continue
                    if ch.get("finish_reason"):
                        finish_reason = str(ch.get("finish_reason"))
                    delta = ch.get("delta")
                    if not isinstance(delta, dict):
                        delta = ch.get("message") if isinstance(ch.get("message"), dict) else {}
                    content = delta.get("content")
                    if content:
                        text_parts.append(str(content))
                        if on_text:
                            try:
                                on_text(str(content))
                            except Exception:  # noqa: BLE001
                                pass
                    rc = delta.get("reasoning_content") or delta.get("reasoning")
                    if rc:
                        reasoning_parts.append(str(rc))
                        if on_reasoning:
                            try:
                                on_reasoning(str(rc))
                            except Exception:  # noqa: BLE001
                                pass
                    for i, tc in enumerate(delta.get("tool_calls") or []):
                        accumulate_tool_call(tool_acc, tc, i)
                    if isinstance(delta.get("function_call"), dict):
                        fc = delta["function_call"]
                        accumulate_tool_call(tool_acc, {
                            "index": 0,
                            "id": "call_legacy_0",
                            "function": {
                                "name": fc.get("name") or "exec",
                                "arguments": fc.get("arguments") or "",
                            },
                        }, 0)
        else:
            body_raw = res.read().decode("utf-8", "replace")
            try:
                obj = json.loads(body_raw)
            except ValueError:
                raise UpstreamError(502, "上游返回非 JSON 响应")
            if isinstance(obj, dict) and obj.get("error") and not obj.get("choices"):
                raise UpstreamError(502, _human_error(body_raw))
            if isinstance(obj.get("usage"), dict):
                usage = obj["usage"]
            choices = obj.get("choices") or []
            if choices and isinstance(choices[0], dict) and choices[0].get("finish_reason"):
                finish_reason = str(choices[0].get("finish_reason"))
            msg: Dict[str, Any] = {}
            if choices and isinstance(choices[0], dict) and isinstance(choices[0].get("message"), dict):
                msg = choices[0]["message"]
            content = msg.get("content")
            if content:
                text_parts.append(str(content))
                if on_text:
                    try:
                        on_text(str(content))
                    except Exception:  # noqa: BLE001
                        pass
            rc = msg.get("reasoning_content") or msg.get("reasoning")
            if rc:
                reasoning_parts.append(str(rc))
                if on_reasoning:
                    try:
                        on_reasoning(str(rc))
                    except Exception:  # noqa: BLE001
                        pass
            for i, tc in enumerate(msg.get("tool_calls") or []):
                accumulate_tool_call(tool_acc, tc, i)
    except UpstreamError:
        raise
    except Exception as e:  # noqa: BLE001
        # 用户点「停止」会主动 close() 响应：此时按取消处理，而不是报连接异常
        stopped = False
        if should_stop is not None:
            try:
                stopped = bool(should_stop())
            except Exception:  # noqa: BLE001
                stopped = False
        if stopped:
            raise UpstreamError(499, "任务已取消")
        # 流读到一半连接被远端关闭/重置：之前只会在 urllib 处捕获，导致英文异常直穿到对话
        raise UpstreamError(502, _friendly_transport_error(e))
    finally:
        _unregister_resp(cancel_key, res)
        try:
            res.close()
        except Exception:  # noqa: BLE001
            pass

    tool_calls = []
    for idx in sorted(tool_acc.keys()):
        tc = tool_acc[idx]
        if not tc.get("id"):
            tc["id"] = "call_%d" % idx
        tool_calls.append(tc)
    return {
        "content": "".join(text_parts),
        "reasoning": "".join(reasoning_parts),
        "tool_calls": tool_calls,
        "usage": usage,
        "finish_reason": finish_reason,
    }
