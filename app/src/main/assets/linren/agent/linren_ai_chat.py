#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
linren_ai_chat.py —— v1.0.33 AI 主脑对话链路（SSE 工具循环 + 高风险审批 + 检查点）。

设计（对应《LinRen 终端 v1.0.32 完整修复工作方案》v2 附录）：
  * POST /api/ai/chat    前端 AI 模式唯一入口：SSE 推送 text / cmd_log / approval / plan / done / error；
                         后端负责调用上游（OpenAI 兼容 /chat/completions）并执行模型发起的 exec 工具调用。
  * POST /api/ai/approve 高风险命令（L2）审批：allow / edit / reject；approvalId 幂等，同一条命令只执行一次。
  * POST /api/ai/answer  回复 ask_user 工具提问（结构化 answers），续跑同一任务。
  * GET  /api/ai/task/<id>          任务状态 / 检查点 / 本地命令日志（刷新或重启后可恢复展示）。
  * POST /api/ai/task/<id>/cancel   取消任务（杀掉当前命令并停止后续工具轮次）。

中途提问：优先走 ask_user 工具；若模型把 questions JSON 写进正文，后端会摘出并转成同一套 question 事件
（正文与流式输出都不保留 JSON 残片）。一次只挂起一题，多题自动拆成多轮续问。
完成事件 done.reason：completed | step_limit | cancelled | awaiting_approval | awaiting_answer | failed。

铁律（与方案 v2.1 / v2.9 对齐）：
  1. 命令输出只进取拓坞本地日志，不回灌 LLM 上下文；回灌模型的是 summarize_for_ai() 摘要（省 token）。
  2. 高风险（L2）命令必须先审批；审批挂起后落盘检查点，approve 才能续跑。
  3. 服务端按 taskId 落盘检查点，approvalId + argsHash 幂等去重。
  4. 所有执行写审计日志（LINREN_HOME/logs/ai_exec_audit.jsonl），敏感环境变量与执行 cwd 由调用方注入。
  5. 主上下文仍走 R15 ContextBuilder（prepare_chat_request），缓存统计仍走 R16 record_model_response。

本模块不依赖 HTTP 框架：handler 仅需具备 _json / _authorized / _cors / send_response / send_header /
end_headers / wfile 等 BaseHTTPRequestHandler 属性，便于直接单测。
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import threading
import time
import urllib.error
import urllib.request
import uuid
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.tools import workspace_adapter

from core.session.constants import (
    MAX_INTERNAL_SHELL_STEPS,
    MAX_INTERNAL_SHELL_STEPS_CAP,
    MIN_INTERNAL_SHELL_STEPS,  # noqa: E402
    STATE_RUNNING,
    STATE_WAITING,
    STATE_QUESTION,
    STATE_DONE,
    STATE_FAILED,
    STATE_CANCELLED,
    TERMINAL_STATES,
    MAX_TOOL_ROUNDS,
    MAX_TOOL_ROUNDS_CAP,
    MAX_TOOL_STEPS,
    MAX_TOOL_STEPS_CAP,
    ASK_USER_TOOL_NAME,
    FINISH_REASON_COMPLETED,
    FINISH_REASON_STEP_LIMIT,
    FINISH_REASON_CANCELLED,
    FINISH_REASON_AWAITING_APPROVAL,
    FINISH_REASON_AWAITING_ANSWER,
    FINISH_REASON_FAILED,
)

TOOL_TIMEOUT = 60            # 单条 AI 命令默认超时（秒）
AI_EXEC_TIMEOUT_MAX = 86400  # 设置页可调上限（0/未设置=默认 60s；不限制=86400s）
EXEC_HEARTBEAT_SEC = 8.0     # 长命令执行期间的心跳间隔：界面持续显示「运行中·已 Ns」，不误判卡死


def _clamp_exec_timeout(raw: Any) -> int:
    """设置页传下来的单条命令超时（秒）：0/空=默认 60，其余夹到 5..86400。"""
    if raw is None or raw == "":
        return TOOL_TIMEOUT
    try:
        v = int(raw)
    except (TypeError, ValueError):
        return TOOL_TIMEOUT
    if v <= 0:
        return TOOL_TIMEOUT
    return max(5, min(AI_EXEC_TIMEOUT_MAX, v))


def _task_exec_timeout(task: Dict[str, Any]) -> int:
    return _clamp_exec_timeout(task.get("execTimeout"))
MAX_LOG_CHARS = 12000        # 本地日志单条最多保留字符
MAX_LOG_LINES = 400          # 本地日志单条最多保留行数
MAX_TOOL_RESULT_CHARS = 8000 # 回灌模型的工具摘要上限（设置区可调 500~30000）
MAX_TOOL_RESULT_CHARS_CAP = 30000
MAX_CONTEXT_BUDGET_TOKENS = 32000  # 每轮累计上下文预算（设置区可调 8000~128000）
MIN_CONTEXT_BUDGET_TOKENS = 8000
MAX_CONTEXT_BUDGET_TOKENS_CAP = 128000
CONTEXT_KEEP_RECENT_TOOLS = 6       # 最近 N 条工具输出保持全文（下限；预算越大保留越多）
CONTEXT_KEEP_RECENT_TOOLS_MAX = 12
MAX_CMD_CHARS = 16000               # 单条 exec 脚本/命令的字符上限（设置区可调 8000~32000）
MIN_CMD_CHARS = 8000
MAX_CMD_CHARS_CAP = 32000
MAX_PARALLEL_TOOLS = 8              # 同一轮并行执行的只读工具数（设置区可调 1~16）
MIN_PARALLEL_TOOLS = 1
MAX_PARALLEL_TOOLS_CAP = 16
MAX_ATTACHMENTS = 12
MAX_APPROVAL_ROUNDS = 12     # 审批往返上限（防死循环）

# 执行策略（设置区可调；默认 single = 一轮一问，保持原行为）
#   single 一轮一问：每轮只推进一条动作
#   batch  动态规划批量：模型一次规划多条工具调用/命令，后端按序批量执行并统一回灌
#   script 前置完整脚本：多步任务先生成完整脚本（workspace.save 写 .sh / exec 一次 script），再一次执行
EXEC_MODES = ("single", "batch", "script")
DEFAULT_EXEC_MODE = "single"
# 结果压缩策略（默认 smart；off 退回硬截断）
RESULT_COMPRESS_LEVELS = ("smart", "max", "off")
DEFAULT_RESULT_COMPRESS = "smart"
# 单轮输出封顶（防模型罗嗦把最贵的输出段放大；工具轮/写大文件默认宽裕，触发 length 自动翻倍放宽）
DEFAULT_MAX_OUTPUT_TOKENS = 8192
MIN_MAX_OUTPUT_TOKENS = 512
MAX_OUTPUT_TOKENS_CAP = 16384

TASK_ID_RE = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")

def _clamp_internal_steps(raw, default: int = MAX_INTERNAL_SHELL_STEPS) -> int:
    try:
        n = int(raw)
    except (TypeError, ValueError):
        n = int(default)
    return max(MIN_INTERNAL_SHELL_STEPS, min(int(MAX_INTERNAL_SHELL_STEPS_CAP), n))



def _session_allowed_file(session_id: Any) -> Path:
    env = os.environ.get("LINREN_HOME") or os.environ.get("HUSK_LINREN_HOME") or "/root/.linren"
    sid = re.sub(r"[^A-Za-z0-9_.-]", "_", str(session_id or "default"))[:64].strip(".") or "default"
    return Path(env) / "sessions" / sid / "approval_allowed.json"


def _load_session_allowed(session_id: Any) -> List[str]:
    try:
        raw = json.loads(_session_allowed_file(session_id).read_text(encoding="utf-8"))
        if isinstance(raw, dict):
            raw = raw.get("allowed") or []
        if isinstance(raw, list):
            return [str(x) for x in raw if str(x).strip()][-40:]
    except Exception:  # noqa: BLE001
        pass
    return []


def _session_allows_tool(task: Dict[str, Any], tool_name: str) -> bool:
    """本会话同类免重复确认：approvalMode=session 且该工具在本会话已允许过（跨任务持久）。"""
    mode = str(task.get("approvalMode") or "always")
    if mode != "session":
        return False
    name = str(tool_name or "")
    allowed = task.get("sessionAllowedTools")
    if isinstance(allowed, list) and name in allowed:
        return True
    return name in _load_session_allowed(task.get("sessionId") or "default")


def _mark_session_allowed(task: Dict[str, Any], tool_name: str) -> None:
    if not tool_name:
        return
    name = str(tool_name)
    lst = task.get("sessionAllowedTools")
    if not isinstance(lst, list):
        lst = []
    if name not in lst:
        lst.append(name)
    task["sessionAllowedTools"] = lst[-40:]
    # 落盘到会话分区：新任务/重启后仍保持「本会话免确认」
    sid = task.get("sessionId") or "default"
    merged = _load_session_allowed(sid)
    if name not in merged:
        merged.append(name)
    try:
        fp = _session_allowed_file(sid)
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(json.dumps({"allowed": merged[-40:]}, ensure_ascii=False), encoding="utf-8")
    except Exception:  # noqa: BLE001
        pass

def _clamp_max_rounds(raw, default: int = MAX_TOOL_ROUNDS) -> int:
    try:
        n = int(raw)
    except (TypeError, ValueError):
        n = int(default)
    return max(1, min(int(MAX_TOOL_ROUNDS_CAP), n))


def _clamp_max_steps(raw, default: int = MAX_TOOL_STEPS) -> int:
    try:
        n = int(raw)
    except (TypeError, ValueError):
        n = int(default)
    return max(1, min(int(MAX_TOOL_STEPS_CAP), n))


def _clamp_tool_result_chars(raw, default: int = MAX_TOOL_RESULT_CHARS) -> int:
    try:
        n = int(raw)
    except (TypeError, ValueError):
        n = int(default)
    return max(500, min(int(MAX_TOOL_RESULT_CHARS_CAP), n))


def _clamp_context_budget(raw, default: int = MAX_CONTEXT_BUDGET_TOKENS) -> int:
    try:
        n = int(raw)
    except (TypeError, ValueError):
        n = int(default)
    return max(int(MIN_CONTEXT_BUDGET_TOKENS), min(int(MAX_CONTEXT_BUDGET_TOKENS_CAP), n))


def _clamp_cmd_chars(raw, default: int = MAX_CMD_CHARS) -> int:
    try:
        n = int(raw)
    except (TypeError, ValueError):
        n = int(default)
    return max(int(MIN_CMD_CHARS), min(int(MAX_CMD_CHARS_CAP), n))


def _clamp_parallel_tools(raw, default: int = MAX_PARALLEL_TOOLS) -> int:
    try:
        n = int(raw)
    except (TypeError, ValueError):
        n = int(default)
    return max(int(MIN_PARALLEL_TOOLS), min(int(MAX_PARALLEL_TOOLS_CAP), n))


def _keep_recent_tools_for(budget: int) -> int:
    """上下文预算越大，保留工具全文的最近条数越多：32k→6，64k→8，96k 及以上→12。"""
    try:
        b = int(budget)
    except (TypeError, ValueError):
        b = MAX_CONTEXT_BUDGET_TOKENS
    return max(int(CONTEXT_KEEP_RECENT_TOOLS),
               min(int(CONTEXT_KEEP_RECENT_TOOLS_MAX), b // 8000))


def _clamp_max_output_tokens(raw, default: int = DEFAULT_MAX_OUTPUT_TOKENS) -> int:
    try:
        n = int(raw)
    except (TypeError, ValueError):
        n = int(default)
    if n <= 0:
        n = int(default)
    return max(int(MIN_MAX_OUTPUT_TOKENS), min(int(MAX_OUTPUT_TOKENS_CAP), n))


def _clamp_exec_mode(raw, default: str = DEFAULT_EXEC_MODE) -> str:
    m = str(raw or "").strip().lower()
    return m if m in EXEC_MODES else default


def _clamp_result_compress(raw, default: str = DEFAULT_RESULT_COMPRESS) -> str:
    v = str(raw or "").strip().lower()
    return v if v in RESULT_COMPRESS_LEVELS else default


def _task_exec_mode(task: Dict[str, Any]) -> str:
    return _clamp_exec_mode((task or {}).get("execMode"), DEFAULT_EXEC_MODE)


def _task_result_compress(task: Dict[str, Any]) -> str:
    return _clamp_result_compress((task or {}).get("resultCompress"), DEFAULT_RESULT_COMPRESS)


def _task_max_steps(task: Dict[str, Any]) -> int:
    return _clamp_max_steps(task.get("maxToolSteps"), MAX_TOOL_STEPS)


def _task_tool_result_chars(task: Dict[str, Any]) -> int:
    return _clamp_tool_result_chars(task.get("maxToolResultChars"), MAX_TOOL_RESULT_CHARS)


def _task_context_budget(task: Dict[str, Any]) -> int:
    return _clamp_context_budget(task.get("contextBudgetTokens"), MAX_CONTEXT_BUDGET_TOKENS)


def _task_cmd_chars(task: Dict[str, Any]) -> int:
    return _clamp_cmd_chars((task or {}).get("maxCommandChars"), MAX_CMD_CHARS)


def _task_parallel_tools(task: Dict[str, Any]) -> int:
    return _clamp_parallel_tools((task or {}).get("maxParallelTools"), MAX_PARALLEL_TOOLS)


def _task_max_output(task: Dict[str, Any]) -> int:
    return _clamp_max_output_tokens((task or {}).get("maxOutputTokens"), DEFAULT_MAX_OUTPUT_TOKENS)


def _approval_required(task: Dict[str, Any], tool_name: str) -> bool:
    """审批模式：always=每次确认；session=本会话同类免确认；full=给满权限（全自动）。"""
    mode = str(task.get("approvalMode") or "always")
    if mode == "full":
        return False
    if mode == "session":
        return not _session_allows_tool(task, tool_name)
    return True


_TASK_LOCK = threading.RLock()
_AUDIT_LOCK = threading.Lock()


# ---------------------------------------------------------------------------
# 后台任务事件中心（客户端断开不停止任务，可随时挂回续读）
#
# 任务循环跑在独立 worker 线程里，emit 不再直接写 HTTP socket，而是写入
# _TaskHub 的事件环（每条事件带递增 seq）。发起请求的 SSE 客户端只是订阅者：
# 切后台/断网导致连接断开时只取消订阅，worker 继续执行；重新打开界面后可用
# POST /api/ai/task/<id>/stream {"since": 上次收到的 seq + 1} 从断点续读，
# 任务完成后事件仍保留一段时间（最近 _HUB_KEEP 个任务），补发漏掉的文本/结果。
# ---------------------------------------------------------------------------
_HUB_KEEP = 16
_MAX_SSE_CLIENT_DISCONNECT_GRACE = 0


class _TaskHub:
    def __init__(self, task_id: str):
        self.task_id = task_id
        self.cond = threading.Condition()
        self.events: List[Dict[str, Any]] = []
        self.done = False
        self.createdAt = time.time()
        self.worker: Optional[threading.Thread] = None

    def publish(self, obj: Dict[str, Any]) -> bool:
        """写入一条事件并唤醒所有订阅者。永远返回 True：没有客户端时任务照常继续。"""
        if not isinstance(obj, dict):
            return True
        with self.cond:
            e = dict(obj)
            e["seq"] = len(self.events)
            self.events.append(e)
            if e.get("type") == "done":
                self.done = True
            self.cond.notify_all()
        return True

    def finish(self) -> None:
        with self.cond:
            self.done = True
            self.cond.notify_all()

    def size(self) -> int:
        with self.cond:
            return len(self.events)

    def wait_from(self, idx: int, timeout: float):
        """等新事件：返回 (idx 起的新事件列表, 是否已结束)。"""
        with self.cond:
            if idx >= len(self.events) and not self.done:
                self.cond.wait(timeout)
            if idx >= len(self.events):
                return [], self.done
            return list(self.events[idx:]), self.done


_HUBS: Dict[str, _TaskHub] = {}
_HUB_ORDER: List[str] = []
# 正在执行中的任务内存对象（taskId → task）：热调整上限/预算时同步到运行中的 worker
_LIVE_TASKS: Dict[str, Dict[str, Any]] = {}


def _new_hub(task_id: str) -> _TaskHub:
    hub = _TaskHub(task_id)
    with _TASK_LOCK:
        _HUBS[task_id] = hub
        if task_id in _HUB_ORDER:
            _HUB_ORDER.remove(task_id)
        _HUB_ORDER.append(task_id)
        while len(_HUB_ORDER) > _HUB_KEEP:
            old = _HUB_ORDER.pop(0)
            if old != task_id:
                _HUBS.pop(old, None)
    return hub


def _get_hub(task_id: str) -> Optional[_TaskHub]:
    with _TASK_LOCK:
        return _HUBS.get(task_id)


def _hub_is_live(task_id: str) -> bool:
    hub = _get_hub(task_id)
    if hub is None or hub.done:
        return False
    worker = hub.worker
    if worker is not None and not worker.is_alive():
        # 执行线程已经退出但 done 标志没写上（异常/被杀）：视为不在运行，允许续跑
        hub.finish()
        return False
    return True


def _abort_upstream(task_id: str) -> None:
    """立刻掐断该任务进行中的上游模型请求，避免停止/取消后还卡在读取里。"""
    try:
        abort_stream(str(task_id or ""))
    except Exception:  # noqa: BLE001
        pass


def _spawn_worker(hub: _TaskHub, task_id: str, fn: Callable[[], None],
                  task: Optional[Dict[str, Any]] = None) -> None:
    """在后台线程执行任务主体；异常兜底发 error+done，保证订阅者不会永远等。"""
    def _run() -> None:
        if isinstance(task, dict):
            with _TASK_LOCK:
                _LIVE_TASKS[task_id] = task
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            sys.stderr.write("[linren-ai-chat] task worker error: %s\n" % e)
            msg = _friendly_loop_error(e)
            hub.publish({"type": "error", "taskId": task_id,
                         "code": "AI_LOOP_ERROR", "message": msg[:300]})
            hub.publish({"type": "done", "taskId": task_id, "state": STATE_FAILED})
        finally:
            if isinstance(task, dict):
                with _TASK_LOCK:
                    if _LIVE_TASKS.get(task_id) is task:
                        _LIVE_TASKS.pop(task_id, None)
            hub.finish()

    t = threading.Thread(target=_run, daemon=True, name="linren-ai-task")
    hub.worker = t
    t.start()


def _friendly_loop_error(e: BaseException) -> str:
    """后台线程兜底错误转成中文说明（避免把 RemoteDisconnected 等英文直接抛给用户）。"""
    msg = str(e) or type(e).__name__
    low = msg.lower()
    name = type(e).__name__
    if "RemoteDisconnected" in name or "remote end closed" in low:
        return "模型服务连接被远端断开（%s）" % msg[:160]
    if "timed out" in low or "timeout" in name.lower():
        return "模型服务响应超时（%s）" % msg[:160]
    if "reset" in low or "broken pipe" in low or "aborted" in low:
        return "模型服务连接被重置（%s）" % msg[:160]
    return msg[:300]


def _call_stream_chat(base: str, api_key: str, payload: Dict[str, Any], on_text, should_stop,
                      cancel_key: str = "", on_reasoning=None):
    """兼容旧签名/测试替身：不支持 on_reasoning / should_stop / cancel_key 的 stream_chat 逐级降级。"""
    kwargs: Dict[str, Any] = {"on_text": on_text, "should_stop": should_stop}
    if cancel_key:
        kwargs["cancel_key"] = cancel_key
    if on_reasoning is not None:
        kwargs["on_reasoning"] = on_reasoning
    last: Optional[TypeError] = None
    for _ in range(5):
        try:
            return stream_chat(base, api_key, payload, **kwargs)
        except TypeError as te:
            msg = str(te)
            last = te
            if "on_reasoning" in msg and "on_reasoning" in kwargs:
                kwargs.pop("on_reasoning", None)
                continue
            if "cancel_key" in msg and "cancel_key" in kwargs:
                kwargs.pop("cancel_key", None)
                continue
            if "should_stop" in msg and "should_stop" in kwargs:
                kwargs.pop("should_stop", None)
                continue
            if "unexpected keyword" in msg and set(kwargs) - {"on_text"}:
                kwargs = {"on_text": on_text}
                continue
            raise
    raise last or TypeError("stream_chat 调用签名不兼容")


def _upstream_retryable(ue: BaseException) -> bool:
    st = int(getattr(ue, "status", 0) or 0)
    if st in (408, 409, 425, 429, 500, 502, 503, 504, 520, 522, 524):
        return True
    msg = str(ue)
    return any(k in msg for k in ("连接", "timeout", "Timeout", "reset", "Remote", "EOF"))


def _sse_send_event(handler, event: Dict[str, Any]) -> bool:
    raw = ("data: %s\n\n" % json.dumps(event, ensure_ascii=False)).encode("utf-8")
    return _sse_write(handler, raw)


def _pump_hub_stream(handler, hub: _TaskHub, since: int = 0) -> bool:
    """把 hub 事件流式写给当前 HTTP 客户端；连接断开只取消订阅，不停止 worker。"""
    _start_sse(handler)
    try:
        idx = max(0, int(since))
    except (TypeError, ValueError):
        idx = 0
    while True:
        if not getattr(handler, "_sse_alive", True):
            return False
        events, done = hub.wait_from(idx, SSE_HEARTBEAT_SEC)
        for e in events:
            if not _sse_send_event(handler, e):
                # 客户端断开：取消本次订阅即可，后台任务继续；重连后从 seq 续读
                return False
            idx += 1
            if e.get("type") == "done":
                try:
                    handler._sse_alive = False
                    stop = getattr(handler, "_sse_stop", None)
                    if stop is not None:
                        stop.set()
                except Exception:  # noqa: BLE001
                    pass
        if done and idx >= hub.size():
            return True

EXEC_TOOL = {
    "type": "function",
    "function": {
        "name": "exec",
        "description": (
            "在 LinRen 终端执行 shell。工作目录为会话 work 根；临时脚本/缓存写 $LINREN_SCRATCH（即 $TMPDIR，自动清空）。"
            "重型任务请用 script 一次传入多行命令（可含换行），在同一次调用内连续执行，不要每条命令单独调用本工具。"
            "禁止只为 cd/pwd/ls 探路而多次调用。"
            "也可使用 cmd 传单行。L2 高危命令需用户审批。"
            "为某个工程下载的工具/依赖/代码/插件统一放 ~/.linren/toolkits/<工程名>/（12 小时未用会自动打包归档成该工程的工具包，可恢复）。"
            "返回截断摘要；完整输出在本地日志。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "cmd": {"type": "string", "description": "单行命令；与 script 二选一，script 优先"},
                "script": {"type": "string", "description": "多行 shell 脚本，一次执行完毕（推荐重任务）"},
                "purpose": {"type": "string", "description": "中文说明目的，用于审批与进度"},
                "stop_on_error": {"type": "boolean", "description": "遇非零退出是否停止，默认 true"},
            },
            "required": [],
        },
    },
}

WORKSPACE_LIST_TOOL = {
    "type": "function",
    "function": {
        "name": "workspace.list",
        "description": "列出会话工作区目录内容（work / inbox / preview），返回文件名、相对路径、类型与大小；只读。",
        "parameters": {
            "type": "object",
            "properties": {
                "dest": {"type": "string", "enum": ["work", "inbox", "preview"],
                         "description": "要列出的区域，默认 work"},
                "rel": {"type": "string", "description": "相对工作区根目录的子目录，默认根目录"},
                "depth": {"type": "integer", "minimum": 0, "maximum": 6,
                          "description": "递归深度，默认 3"},
            },
            "required": [],
        },
    },
}

WORKSPACE_READ_TOOL = {
    "type": "function",
    "function": {
        "name": "workspace.read",
        "description": (
            "读取工作区文本文件；返回原样内容（不做有损压缩）。支持 offset/limit 按行分页，"
            "返回 startLine/endLine/totalLines/eof/nextOffset；二进制只回类型与大小。只读。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "rel": {"type": "string", "description": "相对工作区根目录的文件路径"},
                "dest": {"type": "string", "enum": ["inbox", "work", "preview"],
                         "description": "文件所在区域"},
                "offset": {"type": "integer", "minimum": 1,
                           "description": "起始行号（1-based，默认 1）；大文件分页读取用"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 2000,
                          "description": "读取行数（默认 0=读到文件尾；建议大文件用 200 左右并配合 offset）"},
                "maxBytes": {"type": "integer", "minimum": 1, "maximum": 200000,
                             "description": "本次返回的最大字节数，默认 200000"},
            },
            "required": ["rel", "dest"],
        },
    },
}

WORKSPACE_SAVE_TOOL = {
    "type": "function",
    "function": {
        "name": "workspace.save",
        "description": (
            "把最终交付文本写入工作区文件（落盘前需用户审批，上限 200000 字节）。"
            "临时脚本/缓存不要用本工具，直接通过 exec heredoc 执行或写 $LINREN_SCRATCH。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "rel": {"type": "string", "description": "相对工作区根目录的目标文件路径"},
                "content": {"type": "string", "description": "要写入的完整文本内容"},
                "dest": {"type": "string", "enum": ["work", "inbox"],
                         "description": "写入区域（work 或 inbox）"},
            },
            "required": ["rel", "content", "dest"],
        },
    },
}

WORKSPACE_PREVIEW_HTML_TOOL = {
    "type": "function",
    "function": {
        "name": "workspace.preview_html",
        "description": "准备 HTML 预览：传入 content 或已有文件 rel，生成可预览目录。可逆、直接执行。",
        "parameters": {
            "type": "object",
            "properties": {
                "content": {"type": "string", "description": "HTML 文本（与 rel 二选一）"},
                "rel": {"type": "string", "description": "已存在的 HTML 文件相对路径（与 content 二选一）"},
                "dest": {"type": "string", "enum": ["work", "inbox"],
                         "description": "rel 所在区域"},
            },
            "required": ["dest"],
        },
    },
}

WORKSPACE_COMBINE_TOOL = {
    "type": "function",
    "function": {
        "name": "workspace.combine",
        "description": "把 ZIP 工程与 HTML 合并到预览目录，便于联测。可逆、直接执行。",
        "parameters": {
            "type": "object",
            "properties": {
                "zipRel": {"type": "string", "description": "ZIP 文件的相对路径"},
                "htmlRel": {"type": "string", "description": "HTML 文件的相对路径"},
                "dest": {"type": "string", "enum": ["work", "inbox"],
                         "description": "ZIP 所在区域"},
            },
            "required": ["zipRel", "htmlRel", "dest"],
        },
    },
}

WORKSPACE_PREVIEW_REPORT_TOOL = {
    "type": "function",
    "function": {
        "name": "workspace.preview_report",
        "description": "读取预览页回传的权限/运行/布局报告（verdict、denied、errors、layoutIssues、device）。只读。",
        "parameters": {
            "type": "object",
            "properties": {
                "dir": {"type": "string",
                        "description": "预览目录名，留空取最近一次"},
            },
            "required": [],
        },
    },
}

WORKSPACE_PACK_TOOL = {
    "type": "function",
    "function": {
        "name": "workspace.pack",
        "description": "把 work 工作区打包为 zip 放到 work 目录，返回压缩包文件名与大小。可逆、直接执行。",
        "parameters": {
            "type": "object",
            "properties": {
                "name": {"type": "string", "description": "压缩包文件名（可选，自动补 .zip）"},
            },
            "required": [],
        },
    },
}

WORKSPACE_RESTORE_TOOL = {
    "type": "function",
    "function": {
        "name": "workspace.restore",
        "description": "把工作区文件恢复到历史版本（覆盖写入前会自动备份当前内容）。可逆、直接执行。",
        "parameters": {
            "type": "object",
            "properties": {
                "rel": {"type": "string", "description": "相对工作区根目录的文件路径"},
                "version": {"type": "string", "description": "历史版本号（可选，默认最近一版）"},
                "dest": {"type": "string", "enum": ["work", "inbox"],
                         "description": "文件所在区域"},
            },
            "required": ["rel", "dest"],
        },
    },
}

PLUGIN_INVOKE_TOOL = {
    "type": "function",
    "function": {
        "name": "plugin.invoke",
        "description": (
            "调用插件提供的工具。仅当插件当前状态为 green 时可调用；非 green 会被拒绝，"
            "需先让用户启用/修复插件。参数通过 params 对象传入，不要拼 shell。"
            "linren_apk_builder 的 build 属于同步长任务（先自动 preflight 检查工具链，缺件直接返回清单不硬构建；"
            "成功后 APK 会归档到会话 work 并返回 artifact）。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "pluginId": {"type": "string", "description": "插件 ID"},
                "tool": {"type": "string", "description": "插件 manifest 内声明的工具名"},
                "params": {"type": "object", "description": "传给插件工具的结构化参数对象"},
                "timeout": {"type": "integer", "minimum": 5, "maximum": 600,
                            "description": "超时秒数，默认 60（APK 构建类长任务默认 600，最高 600）"},
            },
            "required": ["pluginId", "tool", "params"],
        },
    },
}

DEVICE_INFO_TOOL = {
    "type": "function",
    "function": {
        "name": "device.info",
        "description": (
            "按需获取宿主手机/WebView 屏幕参数（宽高 dp、密度、Android SDK）与布局视口要求；"
            "写 HTML/CSS 或做移动端布局前需要时调用，不必每轮携带。"
        ),
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
}

RUNTIME_STATUS_TOOL = {
    "type": "function",
    "function": {
        "name": "runtime.status",
        "description": "查看 LinRen 终端运行时与资源状态（后端、版本、设备、安全策略、超时/检查点策略）。只读。",
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
}

SYSTEM_RECOVER_TOOL = {
    "type": "function",
    "function": {
        "name": "system.recover",
        "description": (
            "修复 apt/dpkg 锁被占用或半安装状态（依次执行 dpkg --audit、dpkg --configure -a 等）。"
            "会修改系统包状态，属于不可逆操作：先请用户审批，允许后才执行。"
        ),
        "parameters": {"type": "object", "properties": {}, "required": []},
    },
}

SEARCH_TOOL = {
    "type": "function",
    "function": {
        "name": "search",
        "description": (
            "联网检索（双通道：优先源站，失败自动切换备用），返回标题、摘要与链接，不返回全文。"
            "可直接调用，用于查找现成实现/文档。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "query": {"type": "string", "description": "检索关键词"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 10,
                          "description": "返回条数，默认 5"},
            },
            "required": ["query"],
        },
    },
}

GITHUB_TOOL = {
    "type": "function",
    "function": {
        "name": "github",
        "description": (
            "拉取 GitHub 上的文件/代码文本（支持 github.com 页面链接或 raw.githubusercontent.com 直链，"
            "双通道：源站失败自动走镜像）。可直接调用；token 可选。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "url": {"type": "string", "description": "GitHub 文件链接"},
            },
            "required": ["url"],
        },
    },
}


ASK_USER_TOOL = {
    "type": "function",
    "function": {
        "name": ASK_USER_TOOL_NAME,
        "description": (
            "向用户提出一个或多个澄清问题。需要额外信息、确认或选择时必须调用本工具，"
            "禁止只在纯文本里提问，禁止在正文里输出 JSON。"
            "options 必须是给人看的中文说明（例如「要 APK，先补工具链」），禁止英文代码、禁止 JSON 片段。"
            "selection_type：text 自由输入；single 单选；multi 多选。调用后暂停，等用户回答后继续。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "questions": {
                    "type": "array",
                    "description": "问题列表",
                    "items": {
                        "type": "object",
                        "properties": {
                            "id": {"type": "string", "description": "问题唯一 id"},
                            "question": {"type": "string", "description": "问题正文"},
                            "options": {
                                "type": "array",
                                "items": {"type": "string"},
                                "description": "可选建议选项",
                            },
                            "selection_type": {
                                "type": "string",
                                "enum": ["text", "single", "multi"],
                                "description": "text 自由输入；single 单选或自定义；multi 多选可加自定义",
                            },
                        },
                        "required": ["id", "question"],
                    },
                },
            },
            "required": ["questions"],
        },
    },
}


INSPECT_TOOL = {
    "type": "function",
    "function": {
        "name": "workspace.inspect",
        "description": (
            "一次返回工作区概况：真实 cwd、文件列表、磁盘与关键二进制是否存在。"
            "探路请优先用本工具，不要多次 exec ls/pwd/which。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "depth": {"type": "integer", "minimum": 0, "maximum": 4, "description": "目录深度，默认 2"},
            },
            "required": [],
        },
    },
}

TERMINAL_TASK_TOOL = {
    "type": "function",
    "function": {
        "name": "terminal_task",
        "description": (
            "在工作区 work 根下连续执行多条 shell（会话内保持同一 cwd），"
            "全部跑完或遇错/达上限后一次性返回。适合几十到上百步重任务。"
            "不要把每条命令拆成多次模型回合。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "commands": {
                    "type": "array",
                    "items": {"type": "string"},
                    "description": "命令列表，按顺序执行",
                },
                "script": {"type": "string", "description": "多行脚本（与 commands 二选一，script 优先）"},
                "stop_on_error": {"type": "boolean", "description": "非零退出是否停止，默认 true"},
                "purpose": {"type": "string", "description": "中文说明本任务目的"},
            },
            "required": [],
        },
    },
}

PLAN_CONFIRM_TOOL = {
    "type": "function",
    "function": {
        "name": "plan_confirm",
        "description": (
            "重任务先给出中文计划供用户确认，确认前不执行。用户同意后继续。"
            "title/summary/steps 必须中文说明，禁止 JSON 堆在正文。"
        ),
        "parameters": {
            "type": "object",
            "properties": {
                "title": {"type": "string"},
                "summary": {"type": "string"},
                "steps": {"type": "array", "items": {"type": "string"}, "description": "中文步骤列表"},
            },
            "required": ["title", "steps"],
        },
    },
}

TOOLS = [
    INSPECT_TOOL,
    TERMINAL_TASK_TOOL,
    PLAN_CONFIRM_TOOL,
    
    EXEC_TOOL,
    ASK_USER_TOOL,
    WORKSPACE_LIST_TOOL,
    WORKSPACE_READ_TOOL,
    WORKSPACE_SAVE_TOOL,
    WORKSPACE_PREVIEW_HTML_TOOL,
    WORKSPACE_COMBINE_TOOL,
    WORKSPACE_PREVIEW_REPORT_TOOL,
    WORKSPACE_PACK_TOOL,
    WORKSPACE_RESTORE_TOOL,
    PLUGIN_INVOKE_TOOL,
    RUNTIME_STATUS_TOOL,
    DEVICE_INFO_TOOL,
    SYSTEM_RECOVER_TOOL,
    SEARCH_TOOL,
    GITHUB_TOOL,
]

STRUCTURED_TOOLS = set(workspace_adapter.TOOL_NAMES)
APPROVAL_TOOLS = set(workspace_adapter.APPROVAL_TOOLS)
# 可并行的只读工具（同 Episode 内一批并发）
L0_PARALLEL_TOOLS = set(
    n for n, r in (workspace_adapter.TOOL_RISK or {}).items() if str(r).upper() == "L0"
) | {"workspace.inspect", "runtime.status"}



from core.provider.openai_compat import UpstreamError, abort_stream, stream_chat


# ---------------------------------------------------------------------------
# 上游工具名线名映射（DeepSeek 官方要求 ^[a-zA-Z0-9_-]+$，内部名带点号如 workspace.list）
# ---------------------------------------------------------------------------

_TOOL_NAME_BAD = re.compile(r"[^A-Za-z0-9_-]")


def _build_tool_name_maps(tools: List[Dict[str, Any]]) -> Tuple[Dict[str, str], Dict[str, str]]:
    fwd: Dict[str, str] = {}
    rev: Dict[str, str] = {}
    used = set()
    for t in tools or []:
        fn = (t or {}).get("function") if isinstance(t, dict) else None
        raw = str((fn or {}).get("name") or "")
        if not raw:
            continue
        w = _TOOL_NAME_BAD.sub("_", raw)[:64] or "tool"
        base = w
        n = 2
        while w in used:
            w = "%s_%d" % (base[:60], n)
            n += 1
        used.add(w)
        fwd[raw] = w
        rev[w] = raw
    return fwd, rev


_TOOL_WIRE, _TOOL_UNWIRE = _build_tool_name_maps(TOOLS)


def _sanitize_tool_name(name: Any) -> str:
    """内部工具名 -> 上游可接受的名字（点号转下划线；未知名字也强制符合字符集）。"""
    s = str(name or "")
    if s in _TOOL_WIRE:
        return _TOOL_WIRE[s]
    return _TOOL_NAME_BAD.sub("_", s)[:64] or "tool"


def _restore_tool_name(name: Any) -> str:
    """上游返回的工具名 -> 内部工具名（未知名字原样返回，交由后续未知工具处理）。"""
    s = str(name or "")
    return _TOOL_UNWIRE.get(s, s)


def _wire_tools(tools: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    for t in tools or []:
        if not isinstance(t, dict):
            continue
        nt = dict(t)
        fn = dict(t.get("function") or {})
        fn["name"] = _sanitize_tool_name(fn.get("name"))
        nt["function"] = fn
        out.append(nt)
    return out


def _patch_reasoning_content(messages: List[Dict[str, Any]]) -> int:
    """思考模式要求回传 reasoning_content：给历史里缺失的 assistant.tool_calls 补空串。

    旧版本保存的任务/断点里没有这个字段，首次续跑会被上游 400 拒绝；补空串后能继续跑。
    """
    n = 0
    for m in messages or []:
        if (isinstance(m, dict) and m.get("role") == "assistant"
                and isinstance(m.get("tool_calls"), list) and m.get("tool_calls")
                and "reasoning_content" not in m):
            m["reasoning_content"] = ""
            n += 1
    return n


def _wire_messages(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """发给上游前把历史 assistant.tool_calls / tool 消息里的工具名换成线名（不改内部 messages）。

    原因：DeepSeek 官方 API 校验 tools[].function.name 与历史 tool_calls 的名字必须匹配
    ^[a-zA-Z0-9_-]+$，带点号的 workspace.xxx 会被 400 拒绝；硅基流动等兼容层不校验。
    """
    out: List[Dict[str, Any]] = []
    for m in messages or []:
        if not isinstance(m, dict):
            out.append(m)
            continue
        role = m.get("role")
        tcs = m.get("tool_calls")
        if role == "assistant" and isinstance(tcs, list) and tcs:
            nm = dict(m)
            new_tcs: List[Dict[str, Any]] = []
            for tc in tcs:
                if not isinstance(tc, dict):
                    continue
                ntc = dict(tc)
                fn = dict(tc.get("function") or {})
                fn["name"] = _sanitize_tool_name(fn.get("name"))
                ntc["function"] = fn
                new_tcs.append(ntc)
            nm["tool_calls"] = new_tcs
            out.append(nm)
        elif role == "tool" and m.get("name"):
            nm = dict(m)
            nm["name"] = _sanitize_tool_name(m.get("name"))
            out.append(nm)
        else:
            out.append(m)
    return out


WIRE_TOOLS = _wire_tools(TOOLS)


def _restore_resp_tool_names(resp: Optional[Dict[str, Any]]) -> None:
    """上游返回的 tool_calls 名字（线名）还原成内部名，后续执行/存档/审批全部用内部名。"""
    if not isinstance(resp, dict):
        return
    for tc in resp.get("tool_calls") or []:
        if not isinstance(tc, dict):
            continue
        fn = tc.get("function")
        if isinstance(fn, dict) and fn.get("name"):
            fn["name"] = _restore_tool_name(fn["name"])


# ---------------------------------------------------------------------------
# 基础存储

# ---------------------------------------------------------------------------
# 基础存储与工具
# ---------------------------------------------------------------------------

def _now() -> float:
    return time.time()


def _home_of(config: Any) -> Path:
    try:
        return Path(getattr(config, "home"))
    except Exception:  # noqa: BLE001
        env = os.environ.get("LINREN_HOME") or os.environ.get("HUSK_LINREN_HOME") or "/root/.linren"
        return Path(env)


def _tasks_dir(home: Path) -> Path:
    d = home / "ai_tasks"
    d.mkdir(parents=True, exist_ok=True)
    return d


def _task_path(home: Path, task_id: str) -> Path:
    return _tasks_dir(home) / (task_id + ".json")


def _write_json_atomic(path: Path, obj: Dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp." + uuid.uuid4().hex[:8])
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2), encoding="utf-8")
    os.replace(tmp, path)


def _load_task(home: Path, task_id: str) -> Optional[Dict[str, Any]]:
    if not TASK_ID_RE.match(str(task_id or "")):
        return None
    p = _task_path(home, task_id)
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(obj, dict):
            return obj
    except (OSError, ValueError):
        return None
    return None


def _save_task(home: Path, task: Dict[str, Any], clear_cancel: bool = False) -> None:
    task["updatedAt"] = _now()
    try:
        with _TASK_LOCK:
            # 取消标记由 /api/ai/task/<id>/cancel 在另一个线程写入磁盘；
            # 执行线程手里的内存快照可能是旧的，落盘时不能把它抹掉，
            # 否则用户点了「终止」任务还会继续跑到下一轮。
            # clear_cancel=True 只给「从断点继续」用：此时已确认没有执行线程，旧标记必须真正清掉，
            # 否则 _cancel_requested() 每轮重读磁盘会立刻把续跑任务判成已取消。
            try:
                cur = _load_task(home, str(task.get("taskId") or ""))
            except Exception:  # noqa: BLE001
                cur = None
            if (not clear_cancel) and isinstance(cur, dict) and cur.get("cancelRequested") \
                    and not task.get("cancelRequested"):
                task["cancelRequested"] = True
            _write_json_atomic(_task_path(home, task["taskId"]), task)
    except OSError as e:
        sys.stderr.write("[linren-ai-chat] save task failed: %s\n" % e)


def _cancel_requested(home: Path, task_id: str) -> bool:
    """取消标记可能由另一个请求写入磁盘，这里每次重读文件，保证跨线程可见。"""
    cur = _load_task(home, task_id)
    return bool(cur and cur.get("cancelRequested"))


def _audit(home: Path, rec: Dict[str, Any]) -> None:
    try:
        p = home / "logs" / "ai_exec_audit.jsonl"
        p.parent.mkdir(parents=True, exist_ok=True)
        line = json.dumps(rec, ensure_ascii=False) + "\n"
        with _AUDIT_LOCK:
            with p.open("a", encoding="utf-8") as fh:
                fh.write(line)
    except Exception as e:  # noqa: BLE001
        sys.stderr.write("[linren-ai-chat] audit write failed: %s\n" % e)


def _norm_attachments(raw: Any) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    if not isinstance(raw, list):
        return out
    for item in raw[:MAX_ATTACHMENTS]:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()[:160]
        rel = str(item.get("rel") or item.get("path") or "").strip()[:240]
        if not name and not rel:
            continue
        try:
            size = int(item.get("size") or 0)
        except (TypeError, ValueError):
            size = 0
        out.append({
            "name": name or os.path.basename(rel) or "file",
            "rel": rel,
            "dest": str(item.get("dest") or "work")[:16],
            "size": max(0, size),
        })
    return out


def _fmt_size(n: int) -> str:
    n = int(n or 0)
    if n >= 1024 * 1024:
        return "%.1fMB" % (n / 1048576.0)
    if n >= 1024:
        return "%.1fKB" % (n / 1024.0)
    return "%dB" % max(0, n)


def _effective_input(message: str, attachments: List[Dict[str, Any]]) -> str:
    """附件只以路径引用进入本轮输入（不内联 base64，避免每轮重复烧 token）。"""
    if not attachments:
        return message
    lines = ["", "[本轮附件]（已由界面导入会话工作区，当前工作目录即工作区根目录）"]
    has_zip = False
    for a in attachments:
        rel = a.get("rel") or a.get("name") or ""
        name = a.get("name") or rel
        lines.append("- %s（相对路径：%s，大小 %s）" % (name, rel, _fmt_size(a.get("size") or 0)))
        if str(name).lower().endswith(".zip") or str(rel).lower().endswith(".zip"):
            has_zip = True
    if has_zip:
        lines.append("检测到 ZIP 包：先 unzip -l（或 workspace.list/read）分析包内结构；"
                     "若包内含 HTML 页面，先向用户二选一——①用导入的 HTML 封装测试（workspace.combine 合并 ZIP+HTML → 预览 → 可选 plugin.invoke 封装 APK）"
                     "②由 AI 重新生成页面，等用户选完再动手。")
    lines.append("如需查看内容请用 workspace.list / workspace.read 工具，或用 exec 执行只读命令（如 cat/head/ls）。")
    return (message or "").rstrip() + "\n" + "\n".join(lines)


# ---------------------------------------------------------------------------
# SSE / 响应辅助
# ---------------------------------------------------------------------------

# SSE 心跳间隔：AI 工具执行/模型思考期间可能长时间没有事件，定期发注释帧
# (`: ping`) 让客户端长连接保持活跃，避免读超时把任务误判为断线。
SSE_HEARTBEAT_SEC = 10.0


def _sse_write(handler, raw: bytes) -> bool:
    lock = getattr(handler, "_sse_lock", None)
    try:
        if lock is not None:
            lock.acquire()
        handler.wfile.write(raw)
        handler.wfile.flush()
        return True
    except (BrokenPipeError, ConnectionResetError, OSError):
        try:
            handler._sse_alive = False
            stop = getattr(handler, "_sse_stop", None)
            if stop is not None:
                stop.set()
        except Exception:  # noqa: BLE001
            pass
        return False
    finally:
        if lock is not None:
            try:
                lock.release()
            except Exception:  # noqa: BLE001
                pass


def _sse_heartbeat_loop(handler) -> None:
    stop = getattr(handler, "_sse_stop", None)
    while getattr(handler, "_sse_alive", False):
        if stop is not None:
            if stop.wait(SSE_HEARTBEAT_SEC):
                break
        else:
            time.sleep(SSE_HEARTBEAT_SEC)
        if not getattr(handler, "_sse_alive", False):
            break
        if not _sse_write(handler, b": ping\n\n"):
            break


def _start_sse(handler) -> None:
    handler.send_response(200)
    handler.send_header("Content-Type", "text/event-stream; charset=utf-8")
    handler.send_header("Cache-Control", "no-store")
    handler.send_header("X-Accel-Buffering", "no")
    handler._cors()
    handler.end_headers()
    try:
        handler._sse_lock = threading.Lock()
        handler._sse_stop = threading.Event()
        handler._sse_alive = True
        threading.Thread(target=_sse_heartbeat_loop, args=(handler,),
                         daemon=True, name="linren-sse-heartbeat").start()
    except Exception:  # noqa: BLE001
        pass


def _emit(handler, obj: Dict[str, Any]) -> bool:
    raw = ("data: %s\n\n" % json.dumps(obj, ensure_ascii=False)).encode("utf-8")
    ok = _sse_write(handler, raw)
    if ok and obj.get("type") == "done":
        try:
            handler._sse_alive = False
            stop = getattr(handler, "_sse_stop", None)
            if stop is not None:
                stop.set()
        except Exception:  # noqa: BLE001
            pass
    return ok


def _json_err(handler, message: str, status: int = 400, code: str = "") -> None:
    body = {"ok": False, "error": message}
    if code:
        body["errorCode"] = code
        body["errorClass"] = code
    handler._json(body, status)


def _api_key_from(handler) -> str:
    raw = ""
    try:
        raw = str(handler.headers.get("Authorization") or "")
    except Exception:  # noqa: BLE001
        raw = ""
    raw = raw.strip()
    if not raw.lower().startswith("bearer "):
        return ""
    val = raw[7:].strip()
    if not val or len(val) > 4096 or any(ch in val for ch in "\r\n\t "):
        return ""
    return val


def _session_id_from(handler, body: Dict[str, Any], linren: Dict[str, Any]) -> str:
    sid = ""
    try:
        sid = str(handler.headers.get("X-Linren-Session") or "")
    except Exception:  # noqa: BLE001
        sid = ""
    if not sid:
        sid = str(body.get("sessionId") or linren.get("session_id") or "default")
    sid = re.sub(r"[^A-Za-z0-9_.-]", "_", sid)[:64]
    return sid or "default"


# ---------------------------------------------------------------------------
# 上游调用（OpenAI 兼容：SSE 流式或 JSON 均可）
# ---------------------------------------------------------------------------


def _truncate_output(text: str, max_chars: int = MAX_LOG_CHARS,
                     max_lines: int = MAX_LOG_LINES) -> str:
    s = str(text or "").replace("\r\n", "\n")
    arr = s.split("\n")
    if len(arr) > max_lines:
        s = "\n".join(arr[:max_lines]) + "\n...[后略 %d 行]" % (len(arr) - max_lines)
    if len(s) > max_chars:
        s = s[:max_chars] + "\n...[已截断 %d 字符]" % (len(s) - max_chars)
    return s


def summarize_for_ai(cmd: str, risk: str, exit_code: Optional[int],
                     stdout: str = "", stderr: str = "", ok: bool = True,
                     *, timeout: bool = False, cancelled: bool = False,
                     max_chars: int = MAX_TOOL_RESULT_CHARS) -> str:
    """成功且无输出的只读命令只回 1 行；有输出时保留 stdout；失败命令带 stderr 与 stdout。"""
    if ok and (risk or "").upper() == "L0" and not (str(stdout or "").strip() or str(stderr or "").strip()):
        return "%s ✓" % cmd

    def _head(text: str, n: int) -> str:
        lines = str(text or "").replace("\r\n", "\n").split("\n")
        return "\n".join(lines[:n]).strip()

    def _tail(text: str, n: int) -> str:
        lines = str(text or "").replace("\r\n", "\n").split("\n")
        return "\n".join(lines[-n:]).strip()

    if ok:
        tail = _tail(stdout, 30)
        out = "cmd: %s\nexit: %s\nstdout(tail):\n%s" % (
            cmd, exit_code if exit_code is not None else 0, tail or "(empty)")
    else:
        flag = " (timeout)" if timeout else (" (cancelled)" if cancelled else "")
        out = "cmd: %s\nexit: %s%s\nstderr(head):\n%s\nstdout(tail):\n%s" % (
            cmd, exit_code if exit_code is not None else 1, flag,
            _head(stderr, 20) or "(empty)", _tail(stdout, 30) or "(empty)")
    if len(out) > max_chars:
        out = out[:max_chars] + "\n...[摘要已截断]"
    return out


_PLAN_RE = re.compile(r"^\s*```(?:json)?\s*([\s\S]*?)```\s*$", re.I)


# ---------------------------------------------------------------------------
# 结果压缩：只回灌决策需要的关键信息（设为 off 时退回旧行为）
# ---------------------------------------------------------------------------

def _result_budget(task: Dict[str, Any]) -> int:
    """回灌上限即用户配置的 maxToolResultChars；仅 max 极限省流模式主动收紧到 900。"""
    cap = _task_tool_result_chars(task)
    level = _task_result_compress(task)
    if level == "max":
        return max(500, min(cap, 900))
    return cap


def _compress_command_summary(summary: str, task: Dict[str, Any]) -> str:
    """命令类回灌文本：去噪、折叠重复行、保留首尾与关键行。"""
    try:
        from core.tools import compress as _compress
        return _compress.compress_text(summary, max_chars=_result_budget(task),
                                       level=_task_result_compress(task))
    except Exception:  # noqa: BLE001
        return str(summary or "")[: _task_tool_result_chars(task)]


def _exact_read_result(res: Dict[str, Any], task: Dict[str, Any]) -> str:
    """workspace.read 结果原样回传（不做有损压缩）；超过回灌上限时截断 content 并提示续读方式。"""
    cap = max(200, _task_tool_result_chars(task))
    raw = json.dumps(res, ensure_ascii=False, separators=(",", ":"))
    if len(raw) <= cap:
        return raw
    data = res.get("data") if isinstance(res.get("data"), dict) else {}
    content = str(data.get("content") or "")
    start = int(data.get("startLine") or data.get("offset") or 1)
    data2 = dict(data)
    data2["truncated"] = True
    data2["note"] = "单条回灌超出上限，内容[已截断]；多行文件用 nextOffset 续读，单行超长请调大上限或用 exec head -c"

    def _build(cut: str, advance: bool) -> str:
        data2["content"] = cut
        if advance:
            used = cut.count("\n")
            data2["endLine"] = start + max(0, used - 1)
            data2["nextOffset"] = start + used
        else:
            data2["endLine"] = start
            data2["nextOffset"] = start
        data2["eof"] = False
        return json.dumps({**res, "data": data2}, ensure_ascii=False, separators=(",", ":"))

    keep = max(1, cap - len(_build("", True)) - 16)
    while keep > 0:
        cut = content[:keep]
        if cut.endswith("\n") or len(cut) == len(content):
            body, advance = cut, True
        else:
            nl = cut.rfind("\n")
            if nl >= 0:
                body, advance = cut[:nl + 1], True
            else:
                body, advance = cut, False
        out = _build(body, advance)
        if len(out) <= cap:
            return out
        keep -= max(1, len(out) - cap + 8)
    fallback = {
        "ok": True,
        "data": {
            "content": "", "truncated": True, "startLine": start,
            "endLine": start, "nextOffset": start, "eof": False,
            "note": "回灌上限过小，请调大「工具结果回灌上限」或用更小 limit 读取",
        },
        "error": None,
    }
    out = json.dumps(fallback, ensure_ascii=False, separators=(",", ":"))
    if len(out) <= cap:
        return out
    return json.dumps({"ok": True, "data": {"content": "", "truncated": True, "nextOffset": start}},
                      ensure_ascii=False, separators=(",", ":"))


def _compress_structured_result(tool_name: str, res: Dict[str, Any], task: Dict[str, Any]) -> str:
    """结构化工具结果 JSON：workspace.read 原样保真；其余紧凑化并按预算压缩。"""
    if tool_name == "workspace.read" and isinstance(res, dict) and res.get("ok"):
        return _exact_read_result(res, task)
    try:
        from core.tools import compress as _compress
        return _compress.compress_payload(res, max_chars=_result_budget(task),
                                          level=_task_result_compress(task))
    except Exception:  # noqa: BLE001
        text = json.dumps(res, ensure_ascii=False)
        cap = _task_tool_result_chars(task)
        return text if len(text) <= cap else text[:cap] + "\n...[已截断]"


def _exec_mode_note(mode: str, parallel_tools: int = MAX_PARALLEL_TOOLS) -> str:
    """执行策略段落：single 不追加任何 token；batch/script 明确模型该怎么批量/出脚本。"""
    if mode == "batch":
        try:
            cap = _clamp_parallel_tools(parallel_tools, MAX_PARALLEL_TOOLS)
        except Exception:  # noqa: BLE001
            cap = MAX_PARALLEL_TOOLS
        return (" 执行策略=动态规划批量：把互不依赖的探查/命令/工具调用在同一轮里一次规划成多条 tool_calls"
                "（最多 %d 条）同时提交；只读工具并行执行，exec 命令按序执行并统一回灌；"
                "不要在批内放入依赖上一步结果才能决定的命令；高危命令仍走审批。" % cap)
    if mode == "script":
        return (" 执行策略=前置完整脚本：多步终端任务先把完整脚本写到 $LINREN_SCRATCH（如 task.sh，不占工作区、指令结束自动清理；"
                "脚本内 set -e、把关键结论 echo 成一行、错误收在末尾），再用一次 exec 运行 bash $LINREN_SCRATCH/task.sh；"
                "不要拆成多条零散命令逐条回调；最终交付文件再用 workspace.save。")
    return ""


def _extract_plan(text: str) -> Optional[Dict[str, Any]]:
    """抽取文本 plan 供前端只读展示（title/summary/commands）。

    命令执行一律由 tool_call 工具循环经审批发起，plan.commands 不进入执行链路。
    """
    t = str(text or "").strip()
    if not t:
        return None
    cand = t
    m = _PLAN_RE.match(t)
    if m:
        cand = m.group(1).strip()
    elif not t.startswith("{"):
        return None
    try:
        obj = json.loads(cand)
    except ValueError:
        return None
    if not isinstance(obj, dict):
        return None
    plan = obj.get("plan") if isinstance(obj.get("plan"), dict) else obj
    if not isinstance(plan, dict):
        return None
    cmds = plan.get("commands")
    if not isinstance(cmds, list):
        return None
    cmds = [str(c).strip() for c in cmds if str(c or "").strip()][:12]
    if not cmds:
        return None
    title = str(plan.get("title") or plan.get("name") or "AI 方案")[:80]
    summary = str(plan.get("summary") or plan.get("description") or "")[:600]
    return {"title": title, "summary": summary, "commands": cmds}


_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.I)


def _json_objects_in(text: str) -> List[Dict[str, Any]]:
    """从整段文本中提取可解析的 JSON 对象（整段 JSON / fenced 代码块）。"""
    t = str(text or "").strip()
    if not t:
        return []
    cands: List[str] = []
    m = _PLAN_RE.match(t)
    if m:
        cands.append(m.group(1).strip())
    elif t.startswith("{"):
        cands.append(t)
    for m2 in _FENCE_RE.finditer(t):
        body = (m2.group(1) or "").strip()
        if body:
            cands.append(body)
    out: List[Dict[str, Any]] = []
    for c in cands:
        try:
            obj = json.loads(c)
        except ValueError:
            continue
        if isinstance(obj, dict):
            out.append(obj)
    return out


def _new_task(task_id: str, *, model: str, session_id: str, context_task_id: str,
              message: str, effective_input: str, attachments: List[Dict[str, Any]],
              intent_suffix: str, task_prompt: str) -> Dict[str, Any]:
    now = _now()
    return {
        "schema_version": 1,
        "taskId": task_id,
        "sessionId": session_id,
        "contextTaskId": context_task_id,
        "model": model,
        "state": STATE_RUNNING,
        "step": 0,
        "rounds": 0,
        "createdAt": now,
        "updatedAt": now,
        "userInput": message,
        "effectiveInput": effective_input,
        "attachments": attachments,
        "intentSuffix": intent_suffix,
        "taskPrompt": task_prompt,
        "toolMessages": [],
        "pendingQueue": [],
        "logs": [],
        "approvals": {},
        "pendingApproval": None,
        "pendingQuestion": None,
        "resultText": "",
        "error": None,
        "cancelRequested": False,
        "currentCmd": "",
    }


def _prepared_for_task(config: Any, task: Dict[str, Any]) -> Tuple[bool, Optional[Dict[str, Any]], Optional[Dict[str, Any]]]:
    from core.context.runtime import prepare_chat_request

    cb: Dict[str, Any] = {
        "model": task.get("model") or "",
        "linren": {
            "kind": "main",
            "task_id": task.get("contextTaskId") or task.get("sessionId") or "default",
            "session_id": task.get("sessionId") or "default",
            "user_input": task.get("effectiveInput") or task.get("userInput") or "",
            # 设置页的「上下文累计预算」直接作为本次构建的单请求上限，不再固定吃配置默认值
            "max_tokens": _task_context_budget(task),
        },
    }
    if isinstance(task.get("hostScreen"), dict):
        cb["linren"]["host_screen"] = task["hostScreen"]
    if task.get("intentSuffix"):
        cb["linren"]["intent_suffix"] = task["intentSuffix"]
    if task.get("taskPrompt"):
        cb["linren"]["task_prompt"] = task["taskPrompt"]
    good, prepared, err = prepare_chat_request(config, cb)
    return bool(good), prepared, err


def _cache_meta(prepared: Optional[Dict[str, Any]]) -> Dict[str, Any]:
    if not isinstance(prepared, dict):
        return {}
    meta = prepared.get("cache") if isinstance(prepared.get("cache"), dict) else {}
    return {
        "static_prefix_hash": meta.get("static_prefix_hash"),
        "token_estimate": prepared.get("token_estimate"),
        "token_hits": meta.get("token_hits"),
    }


def _tool_message(tc: Dict[str, Any], content: str, *, is_error: bool = False) -> Dict[str, Any]:
    msg = {
        "role": "tool",
        "tool_call_id": str(tc.get("id") or ""),
        "name": str((tc.get("function") or {}).get("name") or "exec"),
        "content": str(content),
    }
    if is_error:
        msg["is_error"] = True
    return msg


def _create_approval(task: Dict[str, Any], tc: Dict[str, Any], cmd: str, purpose: str,
                     *, tool_name: Optional[str] = None,
                     args: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """创建审批记录：保存工具名与完整参数快照（供 allow 回放），argsHash 基于工具名+参数快照。"""
    approval_id = "ap_" + uuid.uuid4().hex[:12]
    tool = str(tool_name or (tc.get("function") or {}).get("name") or "exec")
    if isinstance(args, dict) and args:
        try:
            snapshot = json.loads(json.dumps(args, ensure_ascii=False))
        except (TypeError, ValueError):
            snapshot = {"_raw": str(args)[:2000]}
    elif isinstance(args, dict):
        snapshot = dict(args)
    else:
        snapshot = {"cmd": cmd}
    args_canon = json.dumps(snapshot, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    args_hash = hashlib.sha256(
        ("%s|%s|%s|%s" % (task["taskId"], approval_id, tool, args_canon)).encode("utf-8")).hexdigest()[:16]
    rec = {
        "approvalId": approval_id,
        "taskId": task["taskId"],
        "toolCallId": str(tc.get("id") or ""),
        "toolName": tool,
        "cmd": cmd,
        "args": snapshot,
        "purpose": purpose,
        "risk": "high",
        "riskLevel": "L2",
        "argsHash": args_hash,
        "status": "pending",
        "decision": "",
        "createdAt": _now(),
        "updatedAt": _now(),
    }
    task.setdefault("approvals", {})[approval_id] = rec
    task["pendingApproval"] = rec
    return rec


def _approval_event(task: Dict[str, Any], rec: Dict[str, Any]) -> Dict[str, Any]:
    tool = str(rec.get("toolName") or "exec")
    if tool == "exec":
        ev_args: Dict[str, Any] = {"cmd": rec.get("cmd") or ""}
    else:
        ev_args = workspace_adapter.snapshot_args(tool, rec.get("args"))
    return {
        "type": "approval",
        "taskId": task["taskId"],
        "approvalId": rec["approvalId"],
        "toolName": tool,
        "cmd": rec["cmd"],
        "args": ev_args,
        "allowEdit": tool == "exec",
        "purpose": rec.get("purpose") or "",
        "desc": rec.get("purpose") or (
            "将执行不可逆命令，需要你的确认" if tool == "exec" else "将执行不可逆操作，需要你的确认"),
        "risk": "high",
        "riskLevel": "L2",
        "argsHash": rec.get("argsHash") or "",
        "step": task.get("step") or 0,
        "state": STATE_WAITING,
    }


def _execute_tool_call(handler, task: Dict[str, Any], messages: List[Dict[str, Any]],
                       tc: Dict[str, Any], cmd: str, purpose: str, risk: str,
                       config: Any, emit: Callable[[Dict[str, Any]], bool],
                       exec_fn: Callable[..., Dict[str, Any]],
                       cancel_fn: Optional[Callable[[str], None]]) -> str:
    """执行一条 L0/L1 命令并追加 tool 消息；返回 CONTINUE / CANCELLED / DEAD。"""
    home = _home_of(config)
    ai_tid = task["taskId"]
    session_id = task.get("sessionId") or "default"
    task["step"] = int(task.get("step") or 0) + 1
    step = task["step"]
    task["currentCmd"] = cmd[:300]
    if not emit({"type": "cmd_log", "phase": "start", "taskId": ai_tid, "step": step,
                 "cmd": cmd, "risk": risk, "desc": purpose}):
        return "DEAD"
    started = time.monotonic()
    res: Dict[str, Any] = {}
    try:
        # 命令同步跑在独立线程里，主线程定期发心跳事件：长编译/长脚本执行期间界面有实时反馈，
        # 也能区分「命令在跑」与「任务卡死」。
        box: Dict[str, Any] = {}

        def _run_cmd() -> None:
            try:
                box["res"] = exec_fn(cmd, _task_exec_timeout(task), ai_tid, session_id) or {}
            except Exception as e:  # noqa: BLE001
                box["err"] = e

        _th = threading.Thread(target=_run_cmd, daemon=True, name="linren-exec-call")
        _th.start()
        while _th.is_alive():
            _th.join(timeout=max(0.05, float(EXEC_HEARTBEAT_SEC)))
            if _th.is_alive():
                emit({"type": "cmd_log", "phase": "running", "taskId": ai_tid, "step": step,
                      "cmd": cmd, "elapsedSec": int(time.monotonic() - started)})
        if "err" in box:
            raise box["err"]
        res = box.get("res") or {}
    except Exception as e:  # noqa: BLE001
        res = {"exitCode": 1, "stdout": "", "stderr": "执行器异常：%s" % e, "errorClass": "runtime_error"}
    duration_ms = int(res.get("durationMs") or (time.monotonic() - started) * 1000)
    try:
        exit_code = int(res.get("exitCode")) if res.get("exitCode") is not None else (0 if res.get("ok") else 1)
    except (TypeError, ValueError):
        exit_code = 1
    timed_out = bool(res.get("timeout"))
    cancelled = bool(res.get("cancelled"))
    ok = exit_code == 0 and not timed_out and not cancelled and res.get("ok", True) is not False
    stdout = str(res.get("stdout") or "")
    stderr = str(res.get("stderr") or "")
    combined = stdout + (("" if (not stdout or stdout.endswith("\n") or not stderr) else "\n") + stderr if stderr else "")
    local_output = _truncate_output(combined, MAX_LOG_CHARS, MAX_LOG_LINES)
    try:
        from core.tools.observation import observation, observation_text, work_root_for
        cwd = work_root_for(session_id)
        obs = observation(tool="exec", ok=ok, cwd=cwd, exit_code=exit_code,
                          stdout=stdout, stderr=stderr, cmd=cmd,
                          max_out=400000)
        if timed_out:
            obs["hint"] = (obs.get("hint") or "") + " 执行超时。"
        if cancelled:
            obs["hint"] = (obs.get("hint") or "") + " 已取消。"
        summary = observation_text(obs)
        if ok and (risk or "").upper() == "L0" and not (stdout.strip() or stderr.strip()):
            # 只读成功且确实无输出时只回一行；有输出必须回传（受回灌上限约束），
            # 否则模型只能重定向到临时文件再读，徒增往返与工作区垃圾。
            summary = summarize_for_ai(cmd, risk, exit_code, stdout, stderr, ok,
                                       timeout=timed_out, cancelled=cancelled,
                                       max_chars=_task_tool_result_chars(task))
        else:
            # 结果压缩：去噪/折叠重复/保留首尾与关键行，上限为用户配置的回灌上限
            summary = _compress_command_summary(summary, task)
    except Exception:
        summary = summarize_for_ai(cmd, risk, exit_code, stdout, stderr, ok,
                                   timeout=timed_out, cancelled=cancelled,
                                   max_chars=_task_tool_result_chars(task))
        cwd = ""
    log_entry = {
        "step": step,
        "cmd": cmd,
        "risk": risk,
        "ok": ok,
        "exitCode": exit_code,
        "durationMs": duration_ms,
        "truncated": len(combined) > len(local_output),
        "summary": summary[:500],
        "output": local_output,
        "cwd": cwd if "cwd" in dir() else "",
    }
    logs = task.get("logs") if isinstance(task.get("logs"), list) else []
    logs.append(log_entry)
    task["logs"] = logs[-60:]
    task["currentCmd"] = ""
    emit({"type": "cmd_log", "phase": "end", "taskId": ai_tid, "step": step, "cmd": cmd,
          "ok": ok, "exitCode": exit_code, "durationMs": duration_ms,
          "truncated": bool(log_entry["truncated"]), "summary": summary[:1200],
          "output": local_output[:8000]})
    messages.append(_tool_message(tc, summary))
    task.setdefault("toolMessages", []).append(messages[-1])
    try:
        from core.config import Config
        from core.context import guardrails
        cfg2 = Config.load()
        out_bytes = len(stdout.encode("utf-8")) + len(stderr.encode("utf-8"))
        guardrails.check_tool_output(
            cfg2, out_bytes, task_id=ai_tid, trace_id=str(task.get("traceId") or ""),
            reason="size_exceeded" if out_bytes > guardrails.tool_output_limit(cfg2) else "nonzero_exit")
    except Exception:  # noqa: BLE001
        pass
    _audit(home, {
        "ts": _now(),
        "command_id": "cmd_" + uuid.uuid4().hex[:12],
        "task_id": ai_tid,
        "session_id": session_id,
        "cmd": cmd[:500],
        "risk": risk,
        "ok": ok,
        "exit_code": exit_code,
        "duration_ms": duration_ms,
        "output_bytes": len(stdout.encode("utf-8")) + len(stderr.encode("utf-8")),
        "truncated": bool(log_entry["truncated"]),
        "source": "ai",
    })
    _save_task(home, task)
    if _cancel_requested(home, ai_tid) or cancelled:
        if cancel_fn:
            try:
                cancel_fn(ai_tid)
            except Exception:  # noqa: BLE001
                pass
        return "CANCELLED"
    return "CONTINUE"


def _build_tool_ctx(handler, task: Dict[str, Any], config: Any,
                    extra: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    """构造适配层上下文：会话工作区、鉴权 token、运行时状态/恢复函数（由 agent 注入）。"""
    ctx: Dict[str, Any] = dict(extra or {})
    ctx.setdefault("session_id", task.get("sessionId") or "default")
    ctx.setdefault("task_id", task.get("taskId") or "")
    ctx.setdefault("config", config)
    ctx.setdefault("handler", handler)
    ctx.setdefault("host_screen", task.get("hostScreen") if isinstance(task.get("hostScreen"), dict) else {})
    return ctx


def _approval_purpose(tool_name: str, args: Dict[str, Any], label: str) -> str:
    if tool_name == "workspace.save":
        return "写入工作区文件：%s，需要你的确认后才会落盘" % label
    if tool_name == "system.recover":
        return "执行 apt/dpkg 环境修复（会修改系统包状态），需要你的确认"
    return "该操作需要你的确认"


def _artifact_item(rel: Any, name: Any, dest: Any, size: Any) -> Optional[Dict[str, Any]]:
    rel_s = str(rel or "").strip().lstrip("/")
    if not rel_s or ".." in rel_s.split("/"):
        return None
    d = str(dest or "work")
    if d not in ("work", "inbox", "preview"):
        d = "work"
    nm = str(name or "").strip() or rel_s.split("/")[-1]
    try:
        sz = int(size) if isinstance(size, (int, float)) and not isinstance(size, bool) else 0
    except (TypeError, ValueError):
        sz = 0
    return {"rel": rel_s, "name": nm, "dest": d, "size": max(0, sz)}


def _extract_artifacts(tool_name: str, data: Any) -> List[Dict[str, Any]]:
    """F：从结构化工具结果提取产物清单 [{rel, name, dest, size}]，无路径则空列表。"""
    if not isinstance(data, dict):
        return []
    out: List[Dict[str, Any]] = []

    def add(item: Optional[Dict[str, Any]]) -> None:
        if not item:
            return
        if item not in out:
            out.append(item)

    if tool_name == "workspace.save":
        add(_artifact_item(data.get("rel"), None, data.get("dest") or "work",
                           data.get("size")))
    elif tool_name == "workspace.pack":
        add(_artifact_item(data.get("rel"), None, "work", data.get("size")))
    elif tool_name == "workspace.combine":
        pdir = str(data.get("previewDir") or "").strip("/")
        for f in (data.get("files") or [])[:40]:
            if not isinstance(f, dict) or f.get("isDir"):
                continue
            path = str(f.get("path") or "").strip().lstrip("/")
            if not path:
                continue
            rel = (pdir + "/" + path) if pdir else path
            add(_artifact_item(rel, f.get("name") or path.split("/")[-1], "preview",
                               f.get("size")))
    elif tool_name == "workspace.preview_html":
        pdir = str(data.get("previewDir") or "").strip("/")
        entry = str(data.get("entry") or "").strip().lstrip("/")
        if entry:
            rel = (pdir + "/" + entry) if pdir else entry
            add(_artifact_item(rel, entry.split("/")[-1], "preview", data.get("size")))
    return out[:40]


def _append_tool_error(task: Dict[str, Any], messages: List[Dict[str, Any]],
                       home: Path, tc: Dict[str, Any], text: str) -> None:
    messages.append(_tool_message(tc, text, is_error=True))
    task.setdefault("toolMessages", []).append(messages[-1])
    _save_task(home, task)


def _execute_structured_tool(task: Dict[str, Any], messages: List[Dict[str, Any]],
                             tc: Dict[str, Any], tool_name: str, args: Dict[str, Any],
                             config: Any, emit: Callable[[Dict[str, Any]], bool],
                             cancel_fn: Optional[Callable[[str], None]],
                             tool_ctx: Optional[Dict[str, Any]]) -> str:
    """执行一条结构化工具（非 exec），把统一结果回灌 tool 消息并记日志/审计。"""
    home = _home_of(config)
    ai_tid = task["taskId"]
    session_id = task.get("sessionId") or "default"
    task["step"] = int(task.get("step") or 0) + 1
    step = task["step"]
    label = workspace_adapter.describe_call(tool_name, args)
    risk = str(workspace_adapter.TOOL_RISK.get(tool_name) or "L1")
    task["currentCmd"] = label[:300]
    if not emit({"type": "cmd_log", "phase": "start", "taskId": ai_tid, "step": step,
                 "cmd": label, "tool": tool_name, "risk": risk, "desc": label}):
        return "DEAD"
    started = time.monotonic()
    ctx = _build_tool_ctx(None, task, config, tool_ctx)
    try:
        res = workspace_adapter.dispatch(tool_name, args, ctx)
    except Exception as e:  # noqa: BLE001
        res = {"ok": False, "data": None,
               "error": {"code": "internal", "message": "工具执行异常：%s" % str(e)[:200]}}
    if not isinstance(res, dict) or "ok" not in res:
        res = {"ok": False, "data": None,
               "error": {"code": "internal", "message": "工具返回异常"}}
    ok_flag = bool(res.get("ok"))
    exit_code = 0 if ok_flag else 1
    duration_ms = int((time.monotonic() - started) * 1000)
    full_text = json.dumps(res, ensure_ascii=False)
    # 回灌内容走结果压缩（本地日志/审计仍保留完整文本）；off 时退回硬截断
    tool_content = _compress_structured_result(tool_name, res, task)
    if _task_result_compress(task) == "off":
        _res_cap = _task_tool_result_chars(task)
        if len(tool_content) > _res_cap:
            tool_content = tool_content[:_res_cap] + "\n...[已截断]"
    local_output = _truncate_output(full_text, MAX_LOG_CHARS, MAX_LOG_LINES)
    log_entry = {
        "step": step,
        "cmd": label,
        "tool": tool_name,
        "risk": risk,
        "ok": ok_flag,
        "exitCode": exit_code,
        "durationMs": duration_ms,
        "truncated": len(full_text) > len(local_output),
        "summary": tool_content[:500],
        "output": local_output,
    }
    logs = task.get("logs") if isinstance(task.get("logs"), list) else []
    logs.append(log_entry)
    task["logs"] = logs[-60:]
    task["currentCmd"] = ""
    emit({"type": "cmd_log", "phase": "end", "taskId": ai_tid, "step": step, "cmd": label,
          "tool": tool_name, "ok": ok_flag, "exitCode": exit_code, "durationMs": duration_ms,
          "truncated": bool(log_entry["truncated"]), "summary": tool_content[:1200],
          "output": local_output[:8000]})
    # A：预览类工具成功后追加独立 preview 事件（前端据此复用 overlay，不在 cmd_log 文本里识别）
    if ok_flag and tool_name in ("workspace.preview_html", "workspace.combine") \
            and isinstance(res.get("data"), dict):
        pdata = res["data"]
        preview_ev: Dict[str, Any] = {
            "type": "preview",
            "taskId": ai_tid,
            "step": step,
            "tool": tool_name,
            "previewDir": str(pdata.get("previewDir") or ""),
            "previewUrl": str(pdata.get("previewUrl") or ""),
            "entry": str(pdata.get("entry") or "index.html"),
            "permissions": [str(x) for x in (pdata.get("permissions") or []) if isinstance(x, str)][:12],
            "missingAssets": [str(x) for x in (pdata.get("missingAssets") or []) if isinstance(x, str)][:20],
            "message": str(pdata.get("message") or ""),
        }
        if tool_name == "workspace.combine":
            preview_ev["files"] = pdata.get("files") if isinstance(pdata.get("files"), list) else []
        emit(preview_ev)
    # F：save / pack / combine / preview 成功后追加独立 artifacts 事件（前端挂产物文件卡）
    if ok_flag and isinstance(res.get("data"), dict):
        art_files = _extract_artifacts(tool_name, res.get("data"))
        if art_files:
            emit({
                "type": "artifacts",
                "taskId": ai_tid,
                "step": step,
                "tool": tool_name,
                "files": art_files,
            })
    # C-4：插件产物（如 APK 归档到 work）追加独立 artifact 事件，前端给下载/保存入口
    if ok_flag and isinstance(res.get("data"), dict):
        art = res["data"].get("artifact")
        if isinstance(art, dict) and art.get("rel"):
            emit({
                "type": "artifact",
                "taskId": ai_tid,
                "step": step,
                "kind": str(art.get("kind") or "file"),
                "rel": str(art.get("rel") or ""),
                "dest": str(art.get("dest") or "work"),
                "name": str(art.get("name") or art.get("rel") or ""),
                "size": int(art.get("size") or 0),
            })
    msg = _tool_message(tc, tool_content, is_error=not ok_flag)
    messages.append(msg)
    task.setdefault("toolMessages", []).append(msg)
    try:
        from core.config import Config
        from core.context import guardrails
        cfg2 = Config.load()
        out_bytes = len(full_text.encode("utf-8"))
        guardrails.check_tool_output(
            cfg2, out_bytes, task_id=ai_tid, trace_id=str(task.get("traceId") or ""),
            reason="size_exceeded" if out_bytes > guardrails.tool_output_limit(cfg2) else "nonzero_exit")
    except Exception:  # noqa: BLE001
        pass
    _audit(home, {
        "ts": _now(),
        "command_id": "cmd_" + uuid.uuid4().hex[:12],
        "task_id": ai_tid,
        "session_id": session_id,
        "cmd": label[:500],
        "tool": tool_name,
        "args": workspace_adapter.snapshot_args(tool_name, args),
        "risk": risk,
        "ok": ok_flag,
        "exit_code": exit_code,
        "duration_ms": duration_ms,
        "output_bytes": len(full_text.encode("utf-8")),
        "truncated": bool(log_entry["truncated"]),
        "source": "ai",
    })
    _save_task(home, task)
    if _cancel_requested(home, ai_tid):
        if cancel_fn:
            try:
                cancel_fn(ai_tid)
            except Exception:  # noqa: BLE001
                pass
        return "CANCELLED"
    return "CONTINUE"



def _is_l0_tool_name(name: str) -> bool:
    if name in L0_PARALLEL_TOOLS:
        return True
    try:
        return str(workspace_adapter.TOOL_RISK.get(name) or "").upper() == "L0"
    except Exception:
        return False


def _parse_tc_name_args(tc: Dict[str, Any]):
    function = tc.get("function") if isinstance(tc.get("function"), dict) else {}
    name = str(function.get("name") or "")
    raw_args = function.get("arguments")
    parse_err = ""
    if isinstance(raw_args, str) and raw_args.strip():
        try:
            args = json.loads(raw_args)
        except ValueError:
            args = {}
            parse_err = "工具参数不是合法 JSON"
    elif isinstance(raw_args, dict):
        args = raw_args
    else:
        args = {}
    if not isinstance(args, dict):
        args = {}
        parse_err = "工具参数必须是 JSON 对象"
    return name, args, parse_err


def _run_l0_batch_parallel(handler, task, messages, home, config, emit, cancel_fn, tool_ctx, batch):
    """并发执行一批 L0 只读工具；不并行改写 task，仅并行取结果后按序回灌。"""
    import concurrent.futures

    ai_tid = task["taskId"]
    session_id = task.get("sessionId") or "default"
    n = len(batch)
    emit({
        "type": "progress", "taskId": ai_tid, "phase": "l0_parallel",
        "current": 0, "total": n, "percent": 0, "label": "并行只读",
    })

    def _run_idx(i):
        tc, name, args, parse_err = batch[i]
        if parse_err:
            return i, tc, name, False, parse_err
        try:
            if name == "workspace.inspect":
                from core.tools.observation import inspect_workspace, observation_text
                depth = max(0, min(4, int(args.get("depth") or 2)))
                obs = inspect_workspace(session_id, depth=depth)
                return i, tc, name, bool(obs.get("ok")), observation_text(obs)
            ctx = _build_tool_ctx(None, task, config, tool_ctx)
            res = workspace_adapter.dispatch(name, args, ctx)
            if not isinstance(res, dict):
                return i, tc, name, False, "工具返回异常"
            ok = bool(res.get("ok"))
            if ok:
                data = res.get("data")
                if data is None:
                    text = "ok"
                else:
                    text = _compress_structured_result(name, {"ok": True, "data": data}, task)
            else:
                err = res.get("error") or {}
                text = str(err.get("message") if isinstance(err, dict) else err or "failed")
            return i, tc, name, ok, text
        except Exception as e:
            return i, tc, name, False, str(e)

    results = [None] * n
    max_workers = min(_task_parallel_tools(task), max(1, n))
    with concurrent.futures.ThreadPoolExecutor(max_workers=max_workers) as pool:
        futs = [pool.submit(_run_idx, i) for i in range(n)]
        done_count = 0
        for fut in concurrent.futures.as_completed(futs):
            i, tc, name, ok, text = fut.result()
            results[i] = (tc, name, ok, text)
            done_count += 1
            emit({
                "type": "progress", "taskId": ai_tid, "phase": "l0_parallel",
                "current": done_count, "total": n,
                "percent": int(round(100.0 * done_count / n)),
                "label": "并行只读 · " + str(name),
            })

    for item in results:
        if not item:
            continue
        tc, name, ok, text = item
        messages.append(_tool_message(tc, text, is_error=not ok))
        task.setdefault("toolMessages", []).append(messages[-1])
        task["step"] = int(task.get("step") or 0) + 1
        step = task["step"]
        # 每张工具卡都要有配对的 start/end，否则前端只有 end 画不出卡片（agent 卡丢失）
        emit({
            "type": "cmd_log", "phase": "start", "taskId": ai_tid,
            "step": step, "cmd": name, "tool": name, "risk": "L0",
            "desc": "并行只读",
        })
        emit({
            "type": "cmd_log", "phase": "end", "taskId": ai_tid,
            "step": step, "cmd": name, "tool": name, "ok": ok,
            "summary": str(text)[:400],
        })
    emit({
        "type": "progress", "taskId": ai_tid, "phase": "l0_parallel",
        "current": n, "total": n, "percent": 100, "label": "并行只读",
    })
    _save_task(home, task)
    return "CONTINUE"




# ---------------------------------------------------------------------------
# 提问文本兜底：模型偶尔把 ask_user 的 questions JSON 写进正文（而不是调用工具）。
# 这里负责从正文/流式文本里摘出它，转成真实的 question 事件；同时把残片从显示流里清掉。
# ---------------------------------------------------------------------------

def _json_object_end(s: str, start: int) -> int:
    """从 s[start]（'{'）起做括号配对，返回配对的 '}' 下标；未闭合返回 -1。"""
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(s)):
        c = s[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
            continue
        if c == '"':
            in_str = True
        elif c == "{":
            depth += 1
        elif c == "}":
            depth -= 1
            if depth == 0:
                return i
    return -1


def _parse_questions_payload(body: str) -> Optional[List[Dict[str, Any]]]:
    """解析 questions JSON：{"questions":[...]}、单题对象、或问题数组。"""
    txt = str(body or "").strip()
    if not txt:
        return None
    try:
        obj = json.loads(txt)
    except Exception:
        return None
    if isinstance(obj, dict):
        qs = obj.get("questions")
        if isinstance(qs, list):
            items = [q for q in qs if isinstance(q, dict)]
            return items or None
        if "question" in obj:
            return [obj]
        return None
    if isinstance(obj, list):
        items = [q for q in obj if isinstance(q, dict) and ("question" in q or "options" in q)]
        return items or None
    return None


_QUESTION_JSON_RE = re.compile(r'\{\s*"(?:questions|question)"\s*:')
_CODE_FENCE_RE = re.compile(r"```[a-zA-Z0-9_-]*\s*\n?([\s\S]*?)```")


def _find_questions_spans(text: str) -> List[Tuple[int, int, List[Dict[str, Any]]]]:
    """找出正文里的 questions JSON 负载（含 ``` 代码块包裹），返回 (start, end, questions)。"""
    s = str(text or "")
    spans: List[Tuple[int, int, List[Dict[str, Any]]]] = []
    for m in _CODE_FENCE_RE.finditer(s):
        qs = _parse_questions_payload(m.group(1))
        if qs:
            spans.append((m.start(), m.end(), qs))
    for m in _QUESTION_JSON_RE.finditer(s):
        if any(a <= m.start() < b for a, b, _ in spans):
            continue
        end = _json_object_end(s, m.start())
        if end < 0:
            continue
        qs = _parse_questions_payload(s[m.start():end + 1])
        if qs:
            spans.append((m.start(), end + 1, qs))
    spans.sort(key=lambda item: (item[0], item[1]))
    merged: List[Tuple[int, int, List[Dict[str, Any]]]] = []
    for a, b, qs in spans:
        if merged and a < merged[-1][1]:
            continue
        merged.append((a, b, qs))
    return merged


def _extract_questions_payload(text: str) -> Tuple[Optional[List[Dict[str, Any]]], str]:
    """从模型正文里摘出 questions JSON；命中时同时返回清理后的正文。"""
    s = str(text or "")
    spans = _find_questions_spans(s)
    if not spans:
        return None, s
    qs: List[Dict[str, Any]] = []
    for _, _, part in spans:
        qs.extend(part)
    cleaned = s
    for a, b, _ in reversed(spans):
        cleaned = cleaned[:a] + cleaned[b:]
    cleaned = re.sub(r"\n{3,}", "\n\n", cleaned).strip()
    return qs or None, cleaned


def _strip_questions_payload(text: str) -> str:
    qs, cleaned = _extract_questions_payload(text)
    return cleaned if qs else str(text or "")


class _QuestionLeakFilter:
    """流式文本过滤器：模型误把 questions/options JSON 写进正文时，从下发流里摘掉。

    命中可疑起点（``` 或 {"questions":）后暂存整块：确认是问题负载就丢弃，
    否则原样放行，避免误伤正常回答与普通代码块。
    """

    HOLD = 40  # 末尾保留窗口，防止跨 chunk 的模式前缀被提前发出

    def __init__(self) -> None:
        self.buf = ""
        self.captured: List[str] = []
        # 0=正常；2=已放行的普通代码块（等待结束 ```）。代码块不该被长期扣住，
        # 否则模型一写 ``` 正文就停住，界面直到整段结束/停止才一次性冒出来。
        self.fence_state = 0

    def feed(self, chunk: str) -> str:
        self.buf += str(chunk or "")
        return self._drain(final=False)

    def flush(self) -> str:
        return self._drain(final=True)

    def _drain(self, final: bool) -> str:
        out: List[str] = []
        while True:
            if self.fence_state == 2:
                close = self.buf.find("```")
                if close < 0:
                    if final:
                        out.append(self.buf)
                        self.buf = ""
                        self.fence_state = 0
                    else:
                        cut = max(0, len(self.buf) - 3)
                        if cut:
                            out.append(self.buf[:cut])
                            self.buf = self.buf[cut:]
                    break
                if close > 0:
                    out.append(self.buf[:close])
                out.append("```")
                self.buf = self.buf[close + 3:]
                self.fence_state = 0
                continue
            fence_at = self.buf.find("```")
            qm = _QUESTION_JSON_RE.search(self.buf)
            q_at = qm.start() if qm else -1
            starts = [x for x in (fence_at, q_at) if x >= 0]
            if not starts:
                if final:
                    out.append(self.buf)
                    self.buf = ""
                else:
                    cut = max(0, len(self.buf) - self.HOLD)
                    if cut:
                        out.append(self.buf[:cut])
                        self.buf = self.buf[cut:]
                break
            at = min(starts)
            if at > 0:
                out.append(self.buf[:at])
                self.buf = self.buf[at:]
            if fence_at != 0 and q_at == 0:
                end = _json_object_end(self.buf, 0)
                if end < 0:
                    if final:
                        # 未闭合但已明确是问题 JSON：整段丢弃，避免残片漏到界面
                        if _QUESTION_JSON_RE.search(self.buf):
                            self.captured.append(self.buf)
                        else:
                            out.append(self.buf)
                        self.buf = ""
                    break
                block = self.buf[:end + 1]
                self.buf = self.buf[end + 1:]
                if _parse_questions_payload(block):
                    self.captured.append(block)
                else:
                    out.append(block)
                continue
            close = self.buf.find("```", 3)
            if close < 0:
                if final:
                    block = self.buf
                    body = block[3:]
                    if "\n" in body:
                        body = body.split("\n", 1)[1]
                    if _parse_questions_payload(body) or _QUESTION_JSON_RE.search(body):
                        self.captured.append(block)
                    else:
                        out.append(block)
                    self.buf = ""
                    break
                head = self.buf[:600].lower()
                if len(self.buf) > 600 and "question" not in head:
                    # 已确认是普通代码块：立即放行，改为等待结束 fence
                    self.fence_state = 2
                    out.append(self.buf)
                    self.buf = ""
                    continue
                break
            end = close + 3
            block = self.buf[:end]
            self.buf = self.buf[end:]
            body = block[3:end - 3]
            if "\n" in body:
                body = body.split("\n", 1)[1]
            if _parse_questions_payload(body):
                self.captured.append(block)
            else:
                out.append(block)
        return "".join(out)


_HEREDOC_OPEN_RE = re.compile(r"<<-?\s*(['\"]?)([A-Za-z_][A-Za-z0-9_]*)\1")


def _count_shell_commands(script: str) -> int:
    """统计脚本顶层命令数：忽略空行、注释、heredoc 正文与续行，避免按物理行误伤长脚本。"""
    text = str(script or "").replace("\r\n", "\n")
    count = 0
    heredocs: List[str] = []
    cont = False
    for raw in text.split("\n"):
        line = raw.strip()
        if heredocs:
            if line in (heredocs[0], heredocs[0] + ";"):
                heredocs.pop(0)
            continue
        if not line or line.startswith("#"):
            continue
        if cont:
            cont = line.endswith("\\")
            continue
        count += 1
        for m in _HEREDOC_OPEN_RE.finditer(line):
            heredocs.append(m.group(2))
        cont = line.endswith("\\")
    return count


def _process_queue(handler, task: Dict[str, Any], messages: List[Dict[str, Any]],
                   config: Any, emit: Callable[[Dict[str, Any]], bool],
                   exec_fn: Callable[..., Dict[str, Any]],
                   classify_fn: Callable[[str], str],
                   cancel_fn: Optional[Callable[[str], None]],
                   tool_ctx: Optional[Dict[str, Any]] = None) -> str:
    """处理当前 assistant 消息里的 tool_calls 队列。

    exec 走 shell 通道；其余工具走 workspace_adapter；workspace.save / system.recover 先挂审批。
    返回 CONTINUE / WAITING / WAITING_ANSWER / CANCELLED / DEAD。
    """
    home = _home_of(config)
    ai_tid = task["taskId"]
    while isinstance(task.get("pendingQueue"), list) and task["pendingQueue"]:
        if _cancel_requested(home, ai_tid):
            return "CANCELLED"
        # ---- 连续 L0 只读工具并行批次 ----
        try:
            peek = task["pendingQueue"][0]
            pname, pargs, perr = _parse_tc_name_args(peek if isinstance(peek, dict) else {})
            if _is_l0_tool_name(pname) and pname != "exec":
                batch = []
                while task["pendingQueue"]:
                    p2 = task["pendingQueue"][0]
                    n2, a2, e2 = _parse_tc_name_args(p2 if isinstance(p2, dict) else {})
                    if not _is_l0_tool_name(n2) or n2 == "exec":
                        break
                    task["pendingQueue"] = task["pendingQueue"][1:]
                    batch.append((p2, n2, a2, e2))
                    if len(batch) >= _task_parallel_tools(task):
                        break
                if len(batch) >= 2:
                    _run_l0_batch_parallel(handler, task, messages, home, config, emit, cancel_fn, tool_ctx, batch)
                    continue
                if len(batch) == 1:
                    # 单个也走原路径：放回队列头
                    task["pendingQueue"] = [batch[0][0]] + list(task["pendingQueue"])
        except Exception:
            pass
        tc = task["pendingQueue"][0]
        task["pendingQueue"] = task["pendingQueue"][1:]
        function = tc.get("function") if isinstance(tc.get("function"), dict) else {}
        name = str(function.get("name") or "")
        raw_args = function.get("arguments")
        parse_err = ""
        if isinstance(raw_args, str) and raw_args.strip():
            try:
                args = json.loads(raw_args)
            except ValueError:
                args = {}
                parse_err = "工具参数不是合法 JSON"
        elif isinstance(raw_args, dict):
            args = raw_args
        else:
            args = {}
        if not isinstance(args, dict):
            args = {}
            parse_err = "工具参数必须是 JSON 对象"

        if name == "exec":
            cmd = str(args.get("cmd") or "").strip()
            script = str(args.get("script") or "").strip()
            if script:
                # 多行脚本整段保留：按顶层命令数校验上限，超限时明确拒绝，绝不剪脚本/破坏 heredoc。
                cmd = script.strip()
                cap = _clamp_internal_steps(
                    (task.get("maxInternalSteps") if isinstance(task, dict) else None) or MAX_INTERNAL_SHELL_STEPS
                )
                if _count_shell_commands(cmd) > cap:
                    messages.append(_tool_message(
                        tc, "单次脚本命令数超过上限（%d，可在设置→上限与预算调大），未执行。"
                            % cap, is_error=True))
                    task.setdefault("toolMessages", []).append(messages[-1])
                    _save_task(home, task)
                    continue
            purpose = str(args.get("purpose") or "").strip()[:300]
            if not cmd:
                messages.append(_tool_message(tc, "缺少 cmd 参数", is_error=True))
                task.setdefault("toolMessages", []).append(messages[-1])
                _save_task(home, task)
                continue
            cmd_cap = _task_cmd_chars(task)
            if len(cmd) > cmd_cap:
                messages.append(_tool_message(
                    tc, "命令过长（上限 %d 字符，可在设置→上限与预算调大）" % cmd_cap, is_error=True))
                task.setdefault("toolMessages", []).append(messages[-1])
                _save_task(home, task)
                continue
            if int(task.get("step") or 0) >= _task_max_steps(task):
                messages.append(_tool_message(tc, "单任务工具步数超过上限（%d），已停止执行。" % _task_max_steps(task), is_error=True))
                task.setdefault("toolMessages", []).append(messages[-1])
                _save_task(home, task)
                return "STEP_LIMIT"
            try:
                risk = str(classify_fn(cmd) or "L1").upper()
            except Exception:  # noqa: BLE001
                risk = "L2"
            if risk not in ("L0", "L1", "L2"):
                risk = "L2"
            if risk == "L2" and _approval_required(task, "exec"):
                rec = _create_approval(task, tc, cmd, purpose, tool_name="exec", args={"cmd": cmd})
                task["state"] = STATE_WAITING
                _save_task(home, task)
                alive = emit(_approval_event(task, rec))
                return "WAITING" if alive else "DEAD"
            status = _execute_tool_call(handler, task, messages, tc, cmd, purpose, risk,
                                        config, emit, exec_fn, cancel_fn)
            if status != "CONTINUE":
                return status
            continue

        if name == ASK_USER_TOOL_NAME:
            if parse_err:
                _append_tool_error(task, messages, home, tc, parse_err)
                continue
            questions = args.get("questions")
            if not isinstance(questions, list) or not questions:
                _append_tool_error(task, messages, home, tc, "ask_user 需要非空 questions 数组")
                continue
            norm_qs = []
            for i, q in enumerate(questions[:12]):
                if not isinstance(q, dict):
                    continue
                qid = str(q.get("id") or ("q%d" % (i + 1))).strip()[:64] or ("q%d" % (i + 1))
                qtext = str(q.get("question") or "").strip()[:1000]
                if not qtext:
                    continue
                raw_opts = q.get("options") if isinstance(q.get("options"), list) else []
                opts = []
                for _op in raw_opts:
                    if isinstance(_op, dict):
                        s = str(_op.get("label") or _op.get("text") or _op.get("value") or "").strip()
                    else:
                        s = str(_op or "").strip()
                    # 去掉代码/JSON 残片，保留中文说明
                    if not s or s.startswith("{") or s.startswith("["):
                        continue
                    s = s.replace("\n", " ").strip()
                    if len(s) > 80:
                        s = s[:80]
                    if s:
                        opts.append(s)
                opts = [str(o)[:200] for o in opts if str(o).strip()][:20]
                st = str(q.get("selection_type") or "text").strip().lower()
                if st not in ("text", "single", "multi"):
                    st = "text"
                norm_qs.append({"id": qid, "question": qtext, "options": opts, "selection_type": st})
            if not norm_qs:
                _append_tool_error(task, messages, home, tc, "ask_user 问题列表无效")
                continue
            # 多题拆成多轮：一次只挂起一个最关键的问题，回答后再自动问下一个
            first_q = norm_qs[0]
            task["pendingQuestion"] = {
                "question": first_q["question"],
                "options": first_q.get("options") or [],
                "questions": [first_q],
                "selection_type": first_q.get("selection_type") or "text",
                "toolCall": {
                    "id": tc.get("id"),
                    "type": "function",
                    "function": {"name": ASK_USER_TOOL_NAME,
                                 "arguments": json.dumps({"questions": norm_qs}, ensure_ascii=False)},
                },
                "collectedAnswers": {},
                "remaining": norm_qs[1:],
                "index": 1,
                "total": len(norm_qs),
                "askedAt": _now(),
            }
            # 其余未处理的 tool calls 退回队列，答完再继续
            rest = list(task.get("pendingQueue") or [])
            task["pendingQueue"] = rest
            task["state"] = STATE_QUESTION
            _save_task(home, task)
            emit({
                "type": "question",
                "taskId": ai_tid,
                "step": task.get("step") or 0,
                "question": first_q["question"],
                "options": first_q.get("options") or [],
                "questions": [first_q],
                "selection_type": first_q.get("selection_type") or "text",
                "index": 1,
                "total": len(norm_qs),
                "state": STATE_QUESTION,
            })
            return "WAITING_ANSWER"

        if name in STRUCTURED_TOOLS:
            if parse_err:
                _append_tool_error(task, messages, home, tc, parse_err)
                continue
            if int(task.get("step") or 0) >= _task_max_steps(task):
                _append_tool_error(task, messages, home, tc,
                                   "单任务工具步数超过上限（%d），已停止执行。" % _task_max_steps(task))
                return "STEP_LIMIT"
            if name in APPROVAL_TOOLS and _approval_required(task, name):
                verr = workspace_adapter.validate(name, args)
                if verr:
                    _append_tool_error(task, messages, home, tc,
                                       "参数校验失败：%s（%s）" % (verr.get("message"), verr.get("code")))
                    continue
                label = workspace_adapter.describe_call(name, args)
                purpose = _approval_purpose(name, args, label)
                rec = _create_approval(task, tc, label, purpose, tool_name=name, args=args)
                task["state"] = STATE_WAITING
                _save_task(home, task)
                alive = emit(_approval_event(task, rec))
                return "WAITING" if alive else "DEAD"
            status = _execute_structured_tool(task, messages, tc, name, args, config,
                                              emit, cancel_fn, tool_ctx)
            if status != "CONTINUE":
                return status
            continue


        if name == "workspace.inspect":
            try:
                from core.tools.observation import inspect_workspace, observation_text
                depth = int(args.get("depth") or 2)
                depth = max(0, min(4, depth))
                obs = inspect_workspace(task.get("sessionId") or "default", depth=depth)
                text = observation_text(obs)
                messages.append(_tool_message(tc, text))
                task.setdefault("toolMessages", []).append(messages[-1])
                task["step"] = int(task.get("step") or 0) + 1
                emit({"type": "cmd_log", "phase": "start", "taskId": ai_tid, "step": task["step"],
                      "cmd": "workspace.inspect", "tool": "workspace.inspect", "risk": "L0",
                      "desc": "查看工作区"})
                emit({"type": "cmd_log", "phase": "end", "taskId": ai_tid, "step": task["step"],
                      "cmd": "workspace.inspect", "ok": bool(obs.get("ok")), "summary": text[:800]})
                _save_task(home, task)
            except Exception as e:
                _append_tool_error(task, messages, home, tc, "inspect 失败: %s" % e)
            continue

        if name == "terminal_task":
            script = str(args.get("script") or "").strip()
            cmds = args.get("commands") if isinstance(args.get("commands"), list) else []
            lines = []
            if script:
                lines = [ln for ln in script.replace("\r\n", "\n").split("\n") if ln.strip() != ""]
            else:
                lines = [str(c).strip() for c in cmds if str(c).strip()]
            cap = _clamp_internal_steps(task.get("maxInternalSteps") or MAX_INTERNAL_SHELL_STEPS)
            if len(lines) > cap:
                _append_tool_error(task, messages, home, tc,
                                   "单次脚本命令数超过上限（%d，可在设置→上限与预算调大），未执行。" % cap)
                continue
            if not lines:
                _append_tool_error(task, messages, home, tc, "terminal_task 需要 script 或 commands")
                continue
            stop_on_error = args.get("stop_on_error")
            if stop_on_error is None:
                stop_on_error = True
            purpose = str(args.get("purpose") or "批量终端任务")[:200]
            # 整包当一条 script 交给 exec 通道（可再审批 L2）
            joined = "\n".join(lines)
            # 粗分为逐条执行以便流式 cmd_log
            try:
                from core.tools.observation import work_root_for, observation, observation_text
                cwd = work_root_for(task.get("sessionId") or "default")
            except Exception:
                cwd = ""
            results = []
            overall_ok = True
            total_n = max(1, len(lines))
            emit({
                "type": "progress",
                "taskId": ai_tid,
                "phase": "terminal_task",
                "current": 0,
                "total": total_n,
                "percent": 0,
                "label": purpose,
            })
            for i, line in enumerate(lines):
                if _cancel_requested(home, ai_tid) or task.get("cancelRequested"):
                    overall_ok = False
                    results.append({"cmd": line, "ok": False, "stderr": "cancelled"})
                    break
                pct = int(round(100.0 * i / total_n))
                emit({
                    "type": "progress",
                    "taskId": ai_tid,
                    "phase": "terminal_task",
                    "current": i,
                    "total": total_n,
                    "percent": pct,
                    "cmd": line[:200],
                    "label": purpose,
                })
                try:
                    risk = str(classify_fn(line) or "L1").upper()
                except Exception:
                    risk = "L2"
                if risk not in ("L0", "L1", "L2"):
                    risk = "L2"
                if risk == "L2" and _approval_required(task, "exec"):
                    # 高危：整段挂起审批。审批通过后由 /api/ai/approve 直接执行这条 rest 命令，
                    # 这里不能再把 rest 塞回 pendingQueue，否则审批后会被重复执行一次。
                    rest = lines[i:]
                    rec = _create_approval(task, tc, "\n".join(rest)[:500], purpose, tool_name="exec", args={"cmd": "\n".join(rest)})
                    task["state"] = STATE_WAITING
                    _save_task(home, task)
                    alive = emit(_approval_event(task, rec))
                    return "WAITING" if alive else "DEAD"
                status = _execute_tool_call(handler, task, messages, {
                    "id": (tc.get("id") or "tt") + "_%d" % i,
                    "type": "function",
                    "function": {"name": "exec", "arguments": "{}"},
                }, line, purpose, risk, config, emit, exec_fn, cancel_fn)
                if status != "CONTINUE":
                    return status
                # 逐步结果的成功与否以执行日志里的 ok 为准；
                # 旧版用输出文本里有没有 "ok=True"/"exit=0" 猜，L0 摘要不含这些字样，
                # 会把成功命令误判成失败并中止后续步骤。
                logs = task.get("logs") if isinstance(task.get("logs"), list) else []
                last_log = logs[-1] if logs and isinstance(logs[-1], dict) else {}
                if "ok" in last_log:
                    ok_line = bool(last_log.get("ok"))
                else:
                    last = messages[-1] if messages else {}
                    content = str(last.get("content") or "")
                    ok_line = "ok=True" in content or "exit=0" in content
                if not ok_line:
                    overall_ok = False
                    if stop_on_error:
                        break
            # 汇总
            emit({
                "type": "progress",
                "taskId": ai_tid,
                "phase": "terminal_task",
                "current": total_n,
                "total": total_n,
                "percent": 100,
                "label": purpose,
                "ok": overall_ok,
            })
            summary = "terminal_task done steps=%d ok=%s cwd=%s" % (len(results) or len(lines), overall_ok, cwd)
            # 已有逐条 tool messages；再补一条总览可选
            messages.append(_tool_message(tc, summary + "（详见逐步结果）"))
            task.setdefault("toolMessages", []).append(messages[-1])
            _save_task(home, task)
            continue

        if name == "plan_confirm":
            title = str(args.get("title") or "执行计划").strip()[:120]
            summary = str(args.get("summary") or "").strip()[:800]
            steps = args.get("steps") if isinstance(args.get("steps"), list) else []
            steps = [str(s).strip()[:200] for s in steps if str(s).strip()][:40]
            if not steps:
                _append_tool_error(task, messages, home, tc, "plan_confirm 需要中文 steps")
                continue
            task["pendingPlan"] = {
                "title": title,
                "summary": summary,
                "steps": steps,
                "toolCall": tc,
            }
            task["state"] = STATE_WAITING  # reuse wait; frontend uses plan card
            _save_task(home, task)
            emit({
                "type": "plan",
                "taskId": ai_tid,
                "plan": {"title": title, "summary": summary, "steps": steps, "commands": steps},
                "needsConfirm": True,
                "state": "AWAITING_PLAN",
            })
            # 挂起：用 pendingApproval 风格的等待，实际用 /api/ai/approve 或 continue
            # 简化：写入 pendingQuestion 类字段
            task["pendingPlan"]["awaiting"] = True
            _save_task(home, task)
            return "WAITING"

        messages.append(_tool_message(
            tc, "未知工具：%s（可用：exec / %s）" % (name, " / ".join(workspace_adapter.TOOL_NAMES)),
            is_error=True))
        task.setdefault("toolMessages", []).append(messages[-1])
        _save_task(home, task)
    return "CONTINUE"


def _finish(handler, home: Path, task: Dict[str, Any], state: str,
            emit: Callable[[Dict[str, Any]], bool], *,
            error: Optional[Dict[str, Any]] = None,
            extra: Optional[Dict[str, Any]] = None) -> None:
    task["state"] = state
    if error:
        task["error"] = error
    elif state in (STATE_DONE, STATE_CANCELLED):
        task["error"] = None
    if state == STATE_DONE:
        task["pendingApproval"] = None
        task["pendingQueue"] = []
        task["currentCmd"] = ""
        try:
            _clear_scratch(task.get("sessionId") or "default")
        except Exception:  # noqa: BLE001
            pass
    elif state in (STATE_CANCELLED, STATE_FAILED):
        # 暂停/失败：保留未执行队列与已完成 toolMessages（断点），续跑时 _repair_resume_state 补占位
        task["pendingApproval"] = None
        task["currentCmd"] = ""
    _save_task(home, task)
    # 注意：CANCELLED/FAILED 不再往对话快照写「(未完成)」记录——
    # 任务保留断点可续跑（toolMessages 才是真相），写进去会让续跑时上下文多出一条
    # 重复的 user 指令 + 中止记录，模型容易重头再跑一遍。
    if error:
        emit({"type": "error", "taskId": task["taskId"],
              "code": error.get("code") or "AI_ERROR",
              "message": error.get("message") or "AI 请求失败",
              "state": state})
    done: Dict[str, Any] = {"type": "done", "taskId": task["taskId"], "state": state}
    if state == STATE_DONE:
        done["text"] = task.get("resultText") or ""
    if state == STATE_WAITING and isinstance(task.get("pendingApproval"), dict):
        done["approvalId"] = task["pendingApproval"].get("approvalId")
    if error:
        done["error"] = error
    if extra:
        done.update(extra)
    _rhist = task.get("roundStats") if isinstance(task.get("roundStats"), list) else []
    if _rhist:
        done["contextStats"] = _rhist[-1]
    emit(done)


def _context_token_parts(messages: List[Dict[str, Any]], tools_tokens: int) -> Dict[str, Any]:
    """统计本轮发给模型的上下文构成（token 估算，确定性 TokenCounter）。"""
    from core.context.token_counter import TokenCounter
    tc = TokenCounter()
    parts = {
        "systemPrompt": 0, "snapshot": 0, "hostEnv": 0, "previewFeedback": 0,
        "history": 0, "toolMessages": 0, "toolsSchema": int(tools_tokens),
    }
    for m in messages:
        if not isinstance(m, dict):
            continue
        text = str(m.get("content") or "")
        role = str(m.get("role") or "")
        if m.get("tool_calls"):
            text += "\n" + json.dumps(m.get("tool_calls"), ensure_ascii=False)
        n = tc.count_text(text)
        if role == "tool":
            parts["toolMessages"] += n
        elif role == "system" and text.startswith("【环境与终端约定】"):
            parts["snapshot"] += n
        elif role == "system":
            parts["systemPrompt"] += n
        elif text.startswith("【预览页自动回传的测试反馈"):
            parts["previewFeedback"] += n
        elif text.startswith("【宿主手机"):
            parts["hostEnv"] += n
        else:
            parts["history"] += n
    total = sum(parts.values()) + 4 * sum(1 for m in messages if isinstance(m, dict)) + 3
    out = dict(parts)
    out["totalTokens"] = total
    return out


def _trim_round_context(messages: List[Dict[str, Any]], task: Dict[str, Any], *,
                        keep_recent_tools: Optional[int] = None) -> Dict[str, Any]:
    """每轮请求前做「累计内容截断」：只压老工具输出/老 assistant 参数/老文本，不靠固定轮次。

    为 DeepSeek 前缀缓存改成「滞回式一次性压缩」：
    - 未超预算：完全不改任何消息（只追加，前缀 100% 稳定）；
    - 超预算：一次压到 ~60% 低水位（预算 32k → 约 19k），之后十几轮只追加不改写；
      避免旧实现「每超一点就再改一条老消息」导致每轮前缀都变、缓存全部失效。
    只改本轮副本，不动 task.toolMessages 原档。
    """
    from core.context.token_counter import TokenCounter
    tc = TokenCounter()
    budget = _task_context_budget(task)
    if keep_recent_tools is None:
        keep_recent_tools = _keep_recent_tools_for(budget)
    tools_tokens = tc.count_text(json.dumps(TOOLS, ensure_ascii=False))
    stats = _context_token_parts(messages, tools_tokens)
    before = int(stats.get("totalTokens") or 0)
    stats.update({"budgetTokens": budget, "beforeTokens": before,
                  "trimmed": 0, "compacted": False, "afterTokens": before})
    if before <= budget:
        return stats

    # 触发压缩后的目标低水位（滞回：压得更狠，换取后续多轮零改写）
    low = max(1200, min(max(1200, budget - 1000), int(budget * 0.60)))
    stats["compacted"] = True
    stats["compactTargetTokens"] = low

    def _count_one(m: Any) -> int:
        if not isinstance(m, dict):
            return 0
        text = str(m.get("content") or "")
        if m.get("tool_calls"):
            text += "\n" + json.dumps(m.get("tool_calls"), ensure_ascii=False)
        return tc.count_text(text) + 4

    toks = [_count_one(m) for m in messages]
    cur = int(tools_tokens) + 3 + sum(toks)

    def _replace(idx: int, new_msg: Dict[str, Any]) -> None:
        nonlocal cur
        nt = _count_one(new_msg)
        cur += nt - toks[idx]
        toks[idx] = nt
        messages[idx] = new_msg
        stats["trimmed"] += 1

    def _stub_tool(idx: int, limit: int) -> bool:
        m = messages[idx]
        content = str(m.get("content") or "")
        if len(content) <= limit:
            return False
        stub = ("[早期工具输出已截断压缩（原 %d 字符）：该步骤已完成，结论已保留在后续步骤里；"
                "不要因此重新读取文件或重跑已完成命令，只有确需精确细节时才针对性读取]" % len(content))
        nm = {k: v for k, v in m.items() if k != "content"}
        nm["content"] = stub
        _replace(idx, nm)
        return True

    def _stub_assistant_calls(idx: int, limit: int) -> bool:
        m = messages[idx]
        calls = m.get("tool_calls")
        if not isinstance(calls, list) or not calls:
            return False
        changed = False
        out_calls = []
        for call in calls:
            if not isinstance(call, dict):
                continue
            fn = call.get("function") if isinstance(call.get("function"), dict) else {}
            compacted = _compact_arg_json(fn.get("arguments"), max_chars=limit)
            if compacted is not None:
                out_calls.append({
                    "id": call.get("id"), "type": call.get("type") or "function",
                    "function": {"name": fn.get("name") or "", "arguments": compacted},
                })
                changed = True
            else:
                out_calls.append(call)
        if not changed:
            return False
        nm = dict(m)
        nm["tool_calls"] = out_calls
        _replace(idx, nm)
        return True

    tool_idx = [i for i, m in enumerate(messages) if isinstance(m, dict) and m.get("role") == "tool"]
    recent_tools = set(tool_idx[-keep_recent_tools:]) if keep_recent_tools > 0 else set()
    asst_idx = [i for i, m in enumerate(messages)
                if isinstance(m, dict) and m.get("role") == "assistant" and m.get("tool_calls")]
    keep_asst = set(asst_idx[-2:])

    # 1) 老的 tool 结果压到 240 字符以内（先压最老的）
    for i in tool_idx:
        if cur <= low:
            break
        if i in recent_tools:
            continue
        _stub_tool(i, 240)
    # 2) 老的 assistant tool_calls 参数（可能含整份 HTML/脚本）置为省略
    for i in asst_idx:
        if cur <= low:
            break
        if i in keep_asst:
            continue
        _stub_assistant_calls(i, 260)
    # 3) 仍超：把最近 tool 输出也压到 1500，再压到 400
    for limit in (1500, 400):
        if cur <= low:
            break
        for i in tool_idx:
            if cur <= low:
                break
            _stub_tool(i, limit)
    # 3.5) 仍超：连最近 2 条 assistant 的 tool_calls 参数也省略（避免单个超长 HTML 撑爆）
    if cur > low:
        for i in asst_idx:
            if cur <= low:
                break
            _stub_assistant_calls(i, 200)
    # 4) 仍超：老 user / assistant 文本压到 1500 字符（保留最近一条 user）
    if cur > low:
        last_user = -1
        for i, m in enumerate(messages):
            if isinstance(m, dict) and m.get("role") == "user":
                last_user = i
        for i, m in enumerate(messages):
            if cur <= low:
                break
            if not isinstance(m, dict) or i == last_user or m.get("role") not in ("user", "assistant"):
                continue
            content = str(m.get("content") or "")
            if len(content) > 1500:
                nm = dict(m)
                nm["content"] = content[:1500] + "\n…（历史内容已截断）"
                _replace(i, nm)

    after_parts = _context_token_parts(messages, tools_tokens)
    stats.update(after_parts)
    stats["budgetTokens"] = budget
    stats["beforeTokens"] = before
    stats["afterTokens"] = int(after_parts.get("totalTokens") or 0)
    stats["trimmed"] = stats.get("trimmed") or 0
    return stats


FRESH_TOOL_ARGS_MAX_CHARS = 700


def _compact_arg_json(args: Any, max_chars: int = FRESH_TOOL_ARGS_MAX_CHARS) -> Optional[str]:
    """把超长工具参数压成带关键字段与短预览的摘要 JSON；未超阈值返回 None。

    保留：小标量字段（rel/dest/pluginId/tool 等）与最长字符串值的前 160 字符预览，
    让模型知道「之前写过哪个文件、大致内容开头」，避免因丢参重做一整轮。
    """
    raw = str(args or "")
    if len(raw) <= max_chars:
        return None
    summary: Dict[str, Any] = {"_omitted": True, "_size": len(raw)}
    try:
        obj = json.loads(raw)
    except (TypeError, ValueError):
        obj = None
    if isinstance(obj, dict):
        preview_done = False
        longest_key, longest_val = "", ""
        for k, v in obj.items():
            ks = str(k)
            if isinstance(v, (int, float, bool)) or v is None:
                summary[ks] = v
            elif isinstance(v, str) and len(v) <= 160:
                summary[ks] = v
            elif isinstance(v, str) and len(v) > len(longest_val):
                longest_key, longest_val = ks, v
        if longest_val:
            summary["_preview"] = {longest_key: longest_val[:160] + "…"}
        elif not preview_done:
            summary["_preview"] = {k: str(v)[:120] for k, v in list(obj.items())[:2]}
    else:
        summary["_preview"] = {"_raw": raw[:160] + "…"}
    return json.dumps(summary, ensure_ascii=False)


def _compact_fresh_tool_args(messages: List[Dict[str, Any]],
                             max_chars: int = FRESH_TOOL_ARGS_MAX_CHARS) -> int:
    """把刚执行完的最新一条 assistant tool_calls 里超长参数（整份 HTML/脚本）压成占位。

    只对「最新一条、本轮还没发给上游过」的 assistant 消息生效：
    不改动已经发送过的历史前缀（不破坏 DeepSeek 前缀缓存），
    同时避免 workspace.save 的整份 HTML / 长脚本在后续每一轮都被重复携带。
    原地修改 dict：messages 与 task.toolMessages 共享同一对象，检查点/续跑同步生效。
    """
    idx = -1
    for i in range(len(messages) - 1, -1, -1):
        m = messages[i]
        if isinstance(m, dict) and m.get("role") == "assistant" and m.get("tool_calls"):
            idx = i
            break
    if idx < 0:
        return 0
    m = messages[idx]
    calls = m.get("tool_calls")
    if not isinstance(calls, list):
        return 0
    changed = False
    out_calls: List[Any] = []
    for call in calls:
        if not isinstance(call, dict):
            continue
        fn = call.get("function") if isinstance(call.get("function"), dict) else {}
        compacted = _compact_arg_json(fn.get("arguments"), max_chars=max_chars)
        if compacted is not None:
            out_calls.append({
                "id": call.get("id"), "type": call.get("type") or "function",
                "function": {"name": fn.get("name") or "", "arguments": compacted},
            })
            changed = True
        else:
            out_calls.append(call)
    if not changed:
        return 0
    m["tool_calls"] = out_calls
    return idx


def _preview_feedback_note(session_id: str, confirmed: bool = False) -> Optional[str]:
    """预览页自动回传的测试报告 → 给模型的一小段系统反馈（有报告才返回）。

    预览检测到问题后不自动去查错误/修复/重跑：未确认时只让模型先问用户；
    用户点「确认修复」后前端会带 previewFix 标记，这时才下发强修复指令。
    """
    try:
        info = workspace_adapter.latest_preview_summary(session_id)
    except Exception:  # noqa: BLE001
        info = None
    if not isinstance(info, dict):
        return None
    verdict = str(info.get("verdict") or "idle")
    perms = info.get("permissions") if isinstance(info.get("permissions"), dict) else {}
    if verdict == "idle" and not perms:
        return None
    dir_name = str(info.get("dir") or "")
    lines = ["【预览页自动回传的测试反馈（非用户输入，由 LinRen 权限桥与 WebView 实时上报）】"
             "预览目录：%s；判定：%s" % (dir_name, verdict)]
    perm_parts = []
    for k, v in list(perms.items())[:8]:
        if isinstance(v, dict):
            perm_parts.append("%s=%s%s" % (k, v.get("status") or "unknown",
                                            ("(" + str(v.get("source")) + ")") if v.get("source") else ""))
    if perm_parts:
        lines.append("权限状态：" + "、".join(perm_parts))
    denied = [str(x) for x in (info.get("denied") or []) if str(x)][:8]
    if denied:
        lines.append("被拒绝的权限：" + "、".join(denied))
    errs = [str(x) for x in (info.get("errors") or []) if str(x)][:4]
    if errs:
        lines.append("页面运行错误：" + "；".join(e[:160] for e in errs))
    cons = [str(x) for x in (info.get("consoleErrors") or []) if str(x)][:3]
    if cons:
        lines.append("console.error：" + "；".join(c[:120] for c in cons))
    issues = info.get("layoutIssues") if isinstance(info.get("layoutIssues"), list) else []
    layout_parts = []
    for item in issues[:6]:
        if isinstance(item, dict):
            layout_parts.append("%s:%s" % (item.get("name") or "layout", str(item.get("message") or "")[:110]))
    if layout_parts:
        lines.append("布局探测问题（页面“加载完成”不等于画对了）：" + "；".join(layout_parts))
    dev = info.get("device") if isinstance(info.get("device"), dict) else {}
    if dev:
        lines.append("实测视口：inner=%s，文档=%s，dpr=%s，screen=%s" % (
            dev.get("inner") or "?", dev.get("doc") or "?", dev.get("dpr") or "?", dev.get("screen") or "?"))
    if confirmed:
        lines.append(
            "处理要求：用户已确认修复——先调用 workspace.preview_report（dir=\"%s\"）查看完整事件与 device/layoutIssues，"
            "按真实视口和被拒权限/报错/布局问题修改源码并重新生成预览（preview_html / combine），"
            "修完请用户重新点「预览」验证；verdict 不为 ok 或仍有 layoutIssues 时，"
            "不能说代码正确、不能说已通过。" % dir_name)
    else:
        lines.append(
            "处理要求：用户尚未确认修不修——未经用户同意禁止直接调用 workspace.preview_report、"
            "禁止修改源码或自动重新预览/重跑；若要处理该预览问题，必须先调用 ask_user 只问一题"
            "（是否修复预览问题，选项：修复 / 暂不修复），用户确认后再调用 workspace.preview_report"
            "（dir=\"%s\"）并按报告修复重预览；"
            "verdict 不为 ok 或仍有 layoutIssues 时，不能说代码正确、不能说已通过。" % dir_name)
    return "\n".join(lines)


def _inject_preview_feedback(messages: List[Dict[str, Any]], session_id: str,
                             confirmed: bool = False) -> None:
    """把最新预览测试反馈放到消息尾部；同一份报告只保留一条。

    报告已被用户忽略（dismissed）或源文件已删时 note 为空：此时把消息里已有的旧反馈一并移除，
    避免模型每轮都拿旧报告追问「要不要修复」。
    """
    text = _preview_feedback_note(session_id, confirmed=confirmed)
    idxs = [
        i for i, m in enumerate(messages)
        if isinstance(m, dict) and str(m.get("content") or "").startswith("【预览页自动回传的测试反馈")
    ]
    if not text:
        for i in reversed(idxs):
            messages.pop(i)
        return
    if idxs:
        messages[idxs[0]]["content"] = text
        messages[idxs[0]]["role"] = "user"
        for i in reversed(idxs[1:]):
            messages.pop(i)
        return
    messages.append({"role": "user", "content": text})


_WORKSPACE_EVENT_PREFIX = "【工作区变更（系统事实，不是用户输入）】"


def _inject_workspace_events(messages: List[Dict[str, Any]], session_id: str) -> None:
    """把会话内「工作区文件已删除」告知模型：已删文件不存在，不得再引用或假设其内容。"""
    try:
        events = workspace_adapter.deleted_events_for(session_id)
    except Exception:  # noqa: BLE001
        events = []
    idxs = [
        i for i, m in enumerate(messages)
        if isinstance(m, dict) and str(m.get("content") or "").startswith(_WORKSPACE_EVENT_PREFIX)
    ]
    if not events:
        for i in reversed(idxs):
            messages.pop(i)
        return
    names = []
    for ev in events[-6:]:
        dest = str(ev.get("dest") or "work")
        rel = str(ev.get("rel") or "")
        if rel:
            names.append("%s/%s" % (dest, rel))
    if not names:
        for i in reversed(idxs):
            messages.pop(i)
        return
    text = (
        _WORKSPACE_EVENT_PREFIX
        + "以下文件已从本会话工作区删除，现在不存在：" + "、".join(names) + "。"
        + "不要再读取、引用、修改或基于这些旧文件的内容作答；旧对话/旧工具结果里若出现过它们一律视为过时。"
        + "任务还需要该文件时，请让用户重新导入或重新创建，不要声称文件仍在。"
    )
    if idxs:
        messages[idxs[0]]["content"] = text
        messages[idxs[0]]["role"] = "user"
        for i in reversed(idxs[1:]):
            messages.pop(i)
        return
    messages.append({"role": "user", "content": text})


def _compose_loop_messages(prepared_messages: List[Dict[str, Any]],
                           tool_messages: List[Dict[str, Any]],
                           effective_input: str) -> List[Dict[str, Any]]:
    """组合本轮初始 messages：续跑（toolMessages 非空）时去掉 prepared 末尾重复的原 user 指令。

    ContextBuilder 每次都会以 user_input 结尾重新拼一份；续跑时 toolMessages 已承接该指令的后续，
    再塞一条相同 user 会让模型以为用户又发了一遍、从第一步重做。
    """
    msgs = list(prepared_messages or [])
    extra = list(tool_messages or [])
    if extra and msgs:
        last = msgs[-1]
        if (isinstance(last, dict) and last.get("role") == "user"
                and str(last.get("content") or "") == str(effective_input or "")):
            msgs = msgs[:-1]
            if not msgs or str(msgs[-1].get("role") or "") == "system":
                # 只有 system 时保留原 user，保证消息链以 user 开头（部分上游要求）
                msgs = list(prepared_messages or [])
    return msgs + extra


def _usage_breakdown_fields(usage: Any, *, finish_reason: str = "", max_output: int = 0) -> Dict[str, Any]:
    """把本轮真实 usage 拆成可观测字段（区分 miss 输入贵还是输出/reasoning 贵）。"""
    out: Dict[str, Any] = {
        "finishReason": str(finish_reason or ""),
        "maxOutputTokens": int(max_output or 0),
    }
    if isinstance(usage, dict) and usage:
        try:
            from core.context.cache_stats import extract_usage
            norm = extract_usage({"usage": usage}) or {}
        except Exception:  # noqa: BLE001
            norm = {}
        if norm.get("prompt_tokens") is not None:
            out["promptTokens"] = int(norm.get("prompt_tokens") or 0)
        out["cachedTokens"] = int(norm.get("cached_tokens") or 0)
        out["missTokens"] = int(norm.get("prompt_cache_miss_tokens") or 0)
        out["completionTokens"] = int(norm.get("completion_tokens") or 0)
        out["reasoningTokens"] = int(norm.get("reasoning_tokens") or 0)
    return out


def _run_loop(handler, task: Dict[str, Any], config: Any, prepared: Dict[str, Any],
              base: str, api_key: str, emit: Callable[[Dict[str, Any]], bool],
              exec_fn: Callable[..., Dict[str, Any]],
              classify_fn: Callable[[str], str],
              cancel_fn: Optional[Callable[[str], None]],
              *, rounds_left: Optional[int] = None,
              on_text: Optional[Callable[[str], None]] = None,
              tool_ctx: Optional[Dict[str, Any]] = None) -> None:
    """上游往返循环：模型纯文本 → 结束；模型 tool_calls → 执行/审批后继续。"""
    home = _home_of(config)
    ai_tid = task["taskId"]
    model = task.get("model") or ""
    session_id = task.get("sessionId") or "default"
    ctx_tid = task.get("contextTaskId") or session_id or "default"
    effective_input = task.get("effectiveInput") or task.get("userInput") or ""
    messages: List[Dict[str, Any]] = _compose_loop_messages(
        prepared.get("messages") or [], task.get("toolMessages") or [], effective_input)
    if task.get("toolMessages"):
        # 续跑（暂停/失败/审批/回答恢复）：明确告知模型继续而非重做。
        # 插在 system 之后、历史/工具消息之前，不改变尾部 tool 结果（工具输出仍是消息链最后一环）
        _resume_note = ("【续跑】本任务从断点继续：上面已完成的工具调用与结果仍然有效，"
                        "不要重复已完成的步骤、不要重新读取已读过的文件/脚本、不要重新解包已处理过的文件，"
                        "只接着做剩余步骤；早期工具输出若被压缩为占位，视为已处理完成，"
                        "仅在缺少关键细节时针对性读取；如已满足任务目标直接给出最终答复。")
        if not any(isinstance(m, dict) and str(m.get("content") or "").startswith("【续跑】") for m in messages):
            _ins = 0
            for _i, _m in enumerate(messages):
                if isinstance(_m, dict) and _m.get("role") == "system":
                    _ins = _i + 1
                else:
                    break
            messages.insert(_ins, {"role": "user", "content": _resume_note})
    rounds = int(task.get("rounds") or 0)

    def _emit_text(chunk: str) -> None:
        if not chunk:
            return
        if on_text:
            try:
                on_text(chunk)
            except Exception:  # noqa: BLE001
                pass
        emit({"type": "text", "taskId": ai_tid, "chunk": chunk})

    def _emit_reasoning(chunk: str) -> None:
        # 思考模式（DeepSeek 等）在正文之前会长时间只输出 reasoning：实时下发，界面才有反馈
        if not chunk:
            return
        emit({"type": "reasoning", "taskId": ai_tid, "chunk": chunk})

    try:
        _extras = ""
        if str(task.get("approvalMode") or "") == "full":
            _extras += " 审批模式=full：工具与命令已全权授权，直接连续执行，无需等用户确认。"
        _mode = _task_exec_mode(task)
        if _mode != "single":
            _extras += _exec_mode_note(_mode, _task_parallel_tools(task))
        if _task_result_compress(task) != "off":
            _extras += (" 工具输出按「工具结果回灌上限」截断；workspace.read 支持 offset/limit 按行分页原样读取，"
                        "大文件分段读；只读命令已直接返回 stdout，不要为了看输出重定向到临时文件。")
        try:
            from core.context.prompts import SNAP_RULES as _SNAP_RULES
        except Exception:  # noqa: BLE001
            _SNAP_RULES = "【环境与终端约定】"
        _snap = _SNAP_RULES + " 会话=%s。%s" % (session_id, _extras)
        # 追加到首条 system 末尾（不新插消息、不占消息 0）：静态区 SYSTEM_PROMPT 保持在字节 0，
        # 同窗口跨任务/同设置下整条 system 字节一致，DeepSeek 前缀缓存可命中。
        _sys_msg = None
        for _m in messages:
            if isinstance(_m, dict) and _m.get("role") == "system":
                _sys_msg = _m
                break
        if _sys_msg is None:
            messages.insert(0, {"role": "system", "content": _snap})
        elif "【环境与终端约定】" not in str(_sys_msg.get("content") or ""):
            _sys_msg["content"] = str(_sys_msg.get("content") or "") + "\n\n" + _snap
    except Exception:
        pass

    while True:
        # 每轮独立的泄漏过滤器：模型把 questions JSON 写进正文时，显示流里不出现残片
        leak = _QuestionLeakFilter()

        def _stream_text(chunk: str) -> None:
            text = leak.feed(chunk)
            if text:
                _emit_text(text)

        if _cancel_requested(home, ai_tid) or task.get("cancelRequested"):
            _finish(handler, home, task, STATE_CANCELLED, emit,
                    extra={"reason": FINISH_REASON_CANCELLED})
            return
        # 上限每轮实时重读：设置页热调整后可立即生效（调大后当前任务能继续跑）
        task_cap = _clamp_max_rounds(task.get("maxRounds"), MAX_TOOL_ROUNDS)
        if rounds >= task_cap:
            _finish(handler, home, task, STATE_FAILED, emit,
                    error={"code": "MAX_ROUNDS",
                           "message": "工具调用轮次超过上限（%d 轮，可在设置「上限与预算」调大后点「继续」）" % task_cap},
                    extra={"reason": FINISH_REASON_STEP_LIMIT})
            return
        rounds += 1
        task["rounds"] = rounds
        try:
            _inject_preview_feedback(messages, session_id,
                                     confirmed=bool(task.get("previewFixConfirmed")))
        except Exception:  # noqa: BLE001
            pass
        try:
            _inject_workspace_events(messages, session_id)
        except Exception:  # noqa: BLE001
            pass
        # 上游硬校验：assistant.tool_calls 后必须紧跟每个 id 的 tool 响应；发请求前统一自愈，
        # 旧版本留下的断点（孤儿 tool_calls）也能直接续跑，不再 400 卡死。
        messages = _heal_tool_call_history(messages)
        try:
            _rstat = _trim_round_context(messages, task)
            _rstat["round"] = rounds
            _rstat["at"] = _now()
            _hist = task.get("roundStats") if isinstance(task.get("roundStats"), list) else []
            _hist.append(_rstat)
            task["roundStats"] = _hist[-120:]
        except Exception as _e:  # noqa: BLE001
            task["roundStats"] = list(task.get("roundStats") or [])[-120:]
        payload: Dict[str, Any] = {
            "model": model,
            "messages": _wire_messages(messages),
            "stream": True,
            "tools": WIRE_TOOLS,
            "tool_choice": "auto",
        }
        _max_out = _task_max_output(task)
        if _max_out > 0:
            payload["max_tokens"] = _max_out
        effort = str(task.get("reasoningEffort") or "").strip()[:20]
        if effort:
            payload["reasoning_effort"] = effort
        resp = None
        stream_err: Optional[UpstreamError] = None
        _reasoning_patched = False
        for attempt in range(4):
            emitted_this_attempt = [False]

            def _attempt_text(chunk: str, _flag=emitted_this_attempt) -> None:
                if not chunk:
                    return
                _flag[0] = True
                _stream_text(chunk)

            try:
                resp = _call_stream_chat(
                    base, api_key, payload, _attempt_text,
                    lambda: _cancel_requested(home, ai_tid) or bool(task.get("cancelRequested")),
                    ai_tid,
                    on_reasoning=_emit_reasoning,
                )
                stream_err = None
                break
            except UpstreamError as ue:
                stream_err = ue
                if int(getattr(ue, "status", 0) or 0) == 499 or _cancel_requested(home, ai_tid) or task.get("cancelRequested"):
                    _finish(handler, home, task, STATE_CANCELLED, emit,
                            extra={"reason": FINISH_REASON_CANCELLED})
                    return
                # 思考模式历史缺 reasoning_content：补字段后立即重试一次（不消耗退避）
                _low_msg = str(ue).lower()
                if (int(getattr(ue, "status", 0) or 0) in (400, 422)
                        and "reasoning_content" in _low_msg and not _reasoning_patched):
                    _reasoning_patched = True
                    if _patch_reasoning_content(messages) > 0:
                        payload["messages"] = _wire_messages(messages)
                        continue
                if emitted_this_attempt[0] or not _upstream_retryable(ue) or attempt >= 2:
                    break
                # 连接类失败自动重试（未输出任何文本时），退避 1s/2s
                time.sleep(min(3.0, 1.0 + attempt))
                if _cancel_requested(home, ai_tid) or task.get("cancelRequested"):
                    _finish(handler, home, task, STATE_CANCELLED, emit,
                            extra={"reason": FINISH_REASON_CANCELLED})
                    return
        if resp is None:
            ue = stream_err
            msg = str(ue) if ue is not None else "模型请求失败"
            if "请重试" not in msg:
                msg = msg + "（点「继续」可从当前进度接着跑）"
            _finish(handler, home, task, STATE_FAILED, emit,
                    error={"code": "UPSTREAM_ERROR", "message": msg,
                           "status": int(getattr(ue, "status", 502) or 502),
                           "retryable": True},
                    extra={"reason": FINISH_REASON_FAILED})
            return
        _restore_resp_tool_names(resp)
        try:
            from core.context.runtime import record_model_response
            record_model_response(config, prepared, usage=resp.get("usage"))
        except Exception:  # noqa: BLE001
            pass
        _finish_reason = str(resp.get("finish_reason") or "")
        _cap_used = _task_max_output(task)
        try:
            _hist_r = task.get("roundStats") if isinstance(task.get("roundStats"), list) else []
            if _hist_r and isinstance(_hist_r[-1], dict):
                _hist_r[-1].update(_usage_breakdown_fields(
                    resp.get("usage"), finish_reason=_finish_reason, max_output=_cap_used))
            if _finish_reason == "length":
                task["lengthTruncatedRounds"] = int(task.get("lengthTruncatedRounds") or 0) + 1
                if _cap_used < MAX_OUTPUT_TOKENS_CAP:
                    # 输出触顶：下一轮放宽一档，避免工具调用 JSON 或长答案被反复截断
                    task["maxOutputTokens"] = min(MAX_OUTPUT_TOKENS_CAP, _cap_used * 2)
        except Exception:  # noqa: BLE001
            pass
        tool_calls = list(resp.get("tool_calls") or [])
        content = str(resp.get("content") or "")
        # 模型没走 ask_user 工具、却把问题 JSON 写进了正文：摘出来转成一次真实提问
        qs_leak, cleaned_content = _extract_questions_payload(content)
        tail = leak.flush()
        if qs_leak:
            content = cleaned_content
            if tail:
                tail = _strip_questions_payload(tail)
            if not tool_calls:
                tool_calls = [{
                    "id": "call_ask_auto_%d" % rounds,
                    "type": "function",
                    "function": {
                        "name": ASK_USER_TOOL_NAME,
                        "arguments": json.dumps({"questions": qs_leak}, ensure_ascii=False),
                    },
                }]
        if tail:
            _emit_text(tail)
        if not tool_calls:
            final = content.strip()
            plan = _extract_plan(final)
            task["pendingQuestion"] = None
            task["resultText"] = final
            if plan:
                emit({"type": "plan", "taskId": ai_tid, "plan": plan})
            try:
                from core.context.runtime import record_chat_turn
                record_chat_turn(config, ctx_tid, effective_input, final or "(空)", kind="main")
            except Exception as e:  # noqa: BLE001
                sys.stderr.write("[linren-ai-chat] record_chat_turn failed: %s\n" % e)
            _finish(handler, home, task, STATE_DONE, emit,
                    extra={"text": final, "cache": _cache_meta(prepared),
                           "reason": FINISH_REASON_COMPLETED})
            return
        assistant_msg = {
            "role": "assistant",
            "content": content,
            "tool_calls": [
                {"id": tc["id"], "type": "function",
                 "function": {"name": tc["function"]["name"],
                              "arguments": tc["function"]["arguments"]}}
                for tc in tool_calls
            ],
        }
        # 思考模式（DeepSeek 等）在下一次工具往返时必须带回上一轮 reasoning_content，
        # 否则上游直接 400「The reasoning_content in the thinking mode must be passed back」。
        _reasoning = str(resp.get("reasoning") or "")
        if _reasoning:
            assistant_msg["reasoning_content"] = _reasoning[:20000]
        messages.append(assistant_msg)
        task.setdefault("toolMessages", []).append(assistant_msg)
        task["pendingQueue"] = [dict(tc) for tc in tool_calls]
        _save_task(home, task)
        status = _process_queue(handler, task, messages, config, emit, exec_fn,
                                classify_fn, cancel_fn, tool_ctx=tool_ctx)
        if status == "CONTINUE":
            try:
                _compact_fresh_tool_args(messages)
            except Exception:  # noqa: BLE001
                pass
        if status == "STEP_LIMIT":
            _finish(handler, home, task, STATE_FAILED, emit,
                    error={"code": "MAX_STEPS",
                           "message": "单任务工具步数已达上限（%d 步，可在设置「上限与预算」调大后点「继续」）"
                                      % _task_max_steps(task)},
                    extra={"reason": FINISH_REASON_STEP_LIMIT})
            return
        if status == "WAITING":
            _finish(handler, home, task, STATE_WAITING, emit,
                    extra={"reason": FINISH_REASON_AWAITING_APPROVAL})
            return
        if status == "WAITING_ANSWER":
            _finish(handler, home, task, STATE_QUESTION, emit,
                    extra={"reason": FINISH_REASON_AWAITING_ANSWER,
                           "question": (task.get("pendingQuestion") or {}).get("question") or "",
                           "options": (task.get("pendingQuestion") or {}).get("options") or [],
                           "questions": (task.get("pendingQuestion") or {}).get("questions") or []})
            return
        if status == "CANCELLED":
            _finish(handler, home, task, STATE_CANCELLED, emit,
                    extra={"reason": FINISH_REASON_CANCELLED})
            return
        if status == "DEAD":
            task["cancelRequested"] = True
            _finish(handler, home, task, STATE_FAILED, emit,
                    error={"code": "CLIENT_CLOSED", "message": "客户端连接已断开，任务停止"},
                    extra={"reason": FINISH_REASON_FAILED})
            return
        if _cancel_requested(home, ai_tid) or task.get("cancelRequested"):
            _finish(handler, home, task, STATE_CANCELLED, emit,
                    extra={"reason": FINISH_REASON_CANCELLED})
            return


# ---------------------------------------------------------------------------
# HTTP 入口
# ---------------------------------------------------------------------------

def handle_chat(handler, body: Dict[str, Any], *, base: str,
                exec_fn: Callable[..., Dict[str, Any]],
                classify_fn: Callable[[str], str],
                is_irreversible_fn: Optional[Callable[[str], bool]] = None,
                cancel_fn: Optional[Callable[[str], None]] = None,
                tool_context: Optional[Dict[str, Any]] = None) -> None:
    """POST /api/ai/chat：SSE 流式 AI 对话（工具循环）。"""
    if not handler._authorized(body):
        _json_err(handler, "unauthorized", 401)
        return
    body = body if isinstance(body, dict) else {}
    linren = body.get("linren") if isinstance(body.get("linren"), dict) else {}
    model = str(body.get("model") or linren.get("model") or "").strip()[:200]
    if not model:
        _json_err(handler, "缺少 model（请先在 AI 配置中选择模型）", 400, "INVALID_ARGUMENT")
        return
    message = str(linren.get("user_input") if linren.get("user_input") is not None
                  else body.get("message") or "").strip()
    attachments = _norm_attachments(body.get("attachments"))
    if not message and not attachments:
        _json_err(handler, "消息为空", 400, "INVALID_ARGUMENT")
        return
    if len(message) > 20000:
        _json_err(handler, "消息过长（上限 20000 字符）", 400, "INVALID_ARGUMENT")
        return
    max_rounds_cfg = _clamp_max_rounds(
        body.get("maxRounds") if body.get("maxRounds") is not None
        else linren.get("max_rounds") if linren.get("max_rounds") is not None
        else linren.get("maxRounds"),
        MAX_TOOL_ROUNDS,
    )
    max_internal_cfg = _clamp_internal_steps(
        body.get("maxInternalSteps") if body.get("maxInternalSteps") is not None
        else linren.get("max_internal_steps") if linren.get("max_internal_steps") is not None
        else linren.get("maxInternalSteps"),
        MAX_INTERNAL_SHELL_STEPS,
    )
    max_steps_cfg = _clamp_max_steps(
        body.get("maxToolSteps") if body.get("maxToolSteps") is not None
        else linren.get("max_tool_steps") if linren.get("max_tool_steps") is not None
        else linren.get("maxToolSteps"),
        MAX_TOOL_STEPS,
    )
    max_result_cfg = _clamp_tool_result_chars(
        body.get("maxToolResultChars") if body.get("maxToolResultChars") is not None
        else linren.get("max_tool_result_chars") if linren.get("max_tool_result_chars") is not None
        else linren.get("maxToolResultChars"),
        MAX_TOOL_RESULT_CHARS,
    )
    context_budget_cfg = _clamp_context_budget(
        body.get("contextBudgetTokens") if body.get("contextBudgetTokens") is not None
        else linren.get("context_budget_tokens") if linren.get("context_budget_tokens") is not None
        else linren.get("contextBudgetTokens"),
        MAX_CONTEXT_BUDGET_TOKENS,
    )
    max_output_cfg = _clamp_max_output_tokens(
        body.get("maxOutputTokens") if body.get("maxOutputTokens") is not None
        else linren.get("max_output_tokens") if linren.get("max_output_tokens") is not None
        else linren.get("maxOutputTokens"),
        DEFAULT_MAX_OUTPUT_TOKENS,
    )
    max_cmd_chars_cfg = _clamp_cmd_chars(
        body.get("maxCommandChars") if body.get("maxCommandChars") is not None
        else linren.get("max_command_chars") if linren.get("max_command_chars") is not None
        else linren.get("maxCommandChars"),
        MAX_CMD_CHARS,
    )
    max_parallel_cfg = _clamp_parallel_tools(
        body.get("maxParallelTools") if body.get("maxParallelTools") is not None
        else linren.get("max_parallel_tools") if linren.get("max_parallel_tools") is not None
        else linren.get("maxParallelTools"),
        MAX_PARALLEL_TOOLS,
    )
    ai_task_id = str(body.get("taskId") or body.get("aiTaskId") or ("ai_" + uuid.uuid4().hex[:12])).strip()
    if not TASK_ID_RE.match(ai_task_id):
        _json_err(handler, "taskId 不合法", 400, "INVALID_ARGUMENT")
        return
    session_id = _session_id_from(handler, body, linren)
    ctx_task_id = str(linren.get("task_id") or linren.get("session_id") or session_id or "default")
    ctx_task_id = re.sub(r"[^A-Za-z0-9_.-]", "_", ctx_task_id)[:64] or "default"
    intent_suffix = str(linren.get("intent_suffix") or "")
    task_prompt = str(linren.get("task_prompt") or "")
    effective = _effective_input(message, attachments)

    try:
        from core.config import Config
        config = Config.load()
    except Exception as e:  # noqa: BLE001
        handler._json({"ok": False, "error": {"code": "DEPENDENCY_FAILED",
                                             "message": "配置加载失败: %s" % e}}, 500)
        return
    home = _home_of(config)
    # 同一 taskId：等待回答必须走 /api/ai/answer；运行中/等待审批不允许覆盖
    with _TASK_LOCK:
        old = _load_task(home, ai_task_id)
        if old:
            old_state = old.get("state")
            if old_state == STATE_QUESTION and not old.get("cancelRequested"):
                _json_err(handler,
                          "任务正在等待 ask_user 回答，请使用 POST /api/ai/answer",
                          409, "CONFLICT")
                return
            if old_state in (STATE_RUNNING, STATE_WAITING) and not old.get("cancelRequested"):
                _json_err(handler, "该任务仍在进行中，请先停止或等待完成", 409, "CONFLICT")
                return

    try:
        good, prepared, err = _prepared_for_task(config, {
            "model": model, "sessionId": session_id, "contextTaskId": ctx_task_id,
            "effectiveInput": effective, "intentSuffix": intent_suffix, "taskPrompt": task_prompt,
            "contextBudgetTokens": context_budget_cfg,
        })
    except Exception as e:  # noqa: BLE001
        handler._json({"ok": False, "error": {"code": "IO_FAILED", "message": str(e)}}, 500)
        return
    if not good or prepared is None:
        code = (err or {}).get("code") or "INVALID_ARGUMENT"
        status = {"INVALID_ARGUMENT": 400, "NOT_FOUND": 404,
                  "BUDGET_EXCEEDED": 413, "CONFLICT": 409}.get(code, 500)
        handler._json({"ok": False, "error": err, "errorCode": code,
                       "message": (err or {}).get("message", "context build failed")}, status)
        return

    # 新指令：清掉该会话上一轮的临时缓存（暂停/续跑走 /resume，不会走到这里）
    try:
        _clear_scratch(session_id)
    except Exception:  # noqa: BLE001
        pass
    task = _new_task(ai_task_id, model=model, session_id=session_id,
                     context_task_id=ctx_task_id, message=message,
                     effective_input=effective, attachments=attachments,
                     intent_suffix=intent_suffix, task_prompt=task_prompt)
    host_screen = linren.get("host_screen") if isinstance(linren.get("host_screen"), dict) else {}
    if host_screen:
        task["hostScreen"] = {
            "widthDp": host_screen.get("widthDp"),
            "heightDp": host_screen.get("heightDp"),
            "densityDpi": host_screen.get("densityDpi"),
            "androidSdk": host_screen.get("androidSdk"),
            "kind": str(host_screen.get("kind") or "android-webview"),
        }
    task["traceId"] = str(prepared.get("trace_id") or "")
    task["maxRounds"] = max_rounds_cfg
    task["maxInternalSteps"] = max_internal_cfg
    task["maxToolSteps"] = max_steps_cfg
    task["execTimeout"] = _clamp_exec_timeout(
        body.get("execTimeout") if body.get("execTimeout") is not None
        else linren.get("execTimeout") if linren.get("execTimeout") is not None
        else linren.get("exec_timeout")
    )
    task["maxToolResultChars"] = max_result_cfg
    task["contextBudgetTokens"] = context_budget_cfg
    task["maxCommandChars"] = max_cmd_chars_cfg
    task["maxParallelTools"] = max_parallel_cfg
    task["maxOutputTokens"] = max_output_cfg
    am = str(body.get("approvalMode") or linren.get("approvalMode") or linren.get("approval_mode") or "always")
    task["approvalMode"] = am if am in ("session", "full") else "always"
    # 执行策略与结果压缩（设置区可调；默认 single 一轮一问 + smart 压缩）
    task["execMode"] = _clamp_exec_mode(
        body.get("execMode") or linren.get("execMode") or linren.get("exec_mode"),
        DEFAULT_EXEC_MODE,
    )
    task["resultCompress"] = _clamp_result_compress(
        body.get("resultCompress") or linren.get("resultCompress") or linren.get("result_compress"),
        DEFAULT_RESULT_COMPRESS,
    )
    # 用户在预览确认条点了「确认修复」才置真：未确认时模型只能先问用户，不能自动查错改码
    task["previewFixConfirmed"] = bool(
        body.get("previewFix") is True
        or str(body.get("previewFix") or "").lower() in ("1", "true", "yes")
        or linren.get("previewFix") is True
    )
    # 深度思考：客户端对 o1/o3/o4 模型在 body 顶层注入 reasoning_effort，存入任务供每轮请求透传
    effort = str(body.get("reasoning_effort") or linren.get("reasoning_effort") or "").strip()[:20]
    if effort:
        task["reasoningEffort"] = effort
    _save_task(home, task)

    # 任务在后台线程独立执行，本请求只是第一段 SSE 订阅；断开不影响任务继续
    api_key = _api_key_from(handler)
    hub = _new_hub(ai_task_id)
    emit = hub.publish

    def _work() -> None:
        try:
            _run_loop(handler, task, config, prepared, base, api_key,
                      emit, exec_fn, classify_fn, cancel_fn, tool_ctx=tool_context)
        except Exception as e:  # noqa: BLE001
            sys.stderr.write("[linren-ai-chat] loop error: %s\n" % e)
            try:
                _finish(handler, home, task, STATE_FAILED, emit,
                        error={"code": "AI_LOOP_ERROR", "message": str(e)[:300]})
            except Exception:  # noqa: BLE001
                pass

    emit({"type": "meta", "taskId": ai_task_id, "sessionId": session_id,
          "state": STATE_RUNNING, "cache": _cache_meta(prepared)})
    _spawn_worker(hub, ai_task_id, _work, task)
    _pump_hub_stream(handler, hub, since=0)


def _normalize_decision(raw: Any) -> str:
    d = str(raw or "").strip().lower()
    if d in ("allow", "approve", "approved", "yes", "ok", "允许", "批准"):
        return "allow"
    if d in ("edit", "edit_and_allow", "edited", "修改", "编辑"):
        return "edit"
    if d in ("reject", "deny", "denied", "no", "拒绝", "取消"):
        return "reject"
    return ""


def handle_approve(handler, body: Dict[str, Any], *, base: str,
                   exec_fn: Callable[..., Dict[str, Any]],
                   classify_fn: Callable[[str], str],
                   cancel_fn: Optional[Callable[[str], None]] = None,
                   tool_context: Optional[Dict[str, Any]] = None) -> None:
    """POST /api/ai/approve：高风险操作审批（allow/edit/reject），同一 approvalId 幂等。

    allow 回放按审批记录的 toolName 分发：exec 走 shell 通道，其余工具走适配层 dispatch；
    edit 仅对 exec 开放，结构化工具只能 allow / reject。
    """
    if not handler._authorized(body):
        _json_err(handler, "unauthorized", 401)
        return
    body = body if isinstance(body, dict) else {}
    task_id = str(body.get("taskId") or "").strip()
    approval_id = str(body.get("approvalId") or "").strip()
    decision = _normalize_decision(body.get("decision") or body.get("action"))
    if not TASK_ID_RE.match(task_id) or not approval_id or not decision:
        _json_err(handler, "taskId / approvalId / decision 不合法", 400, "INVALID_ARGUMENT")
        return
    try:
        from core.config import Config
        config = Config.load()
    except Exception as e:  # noqa: BLE001
        handler._json({"ok": False, "error": {"code": "DEPENDENCY_FAILED", "message": str(e)}}, 500)
        return
    home = _home_of(config)

    with _TASK_LOCK:
        task = _load_task(home, task_id)
        if not task:
            _json_err(handler, "任务不存在", 404, "NOT_FOUND")
            return
        if _deny_cross_session(handler, task, body):
            return
        approvals = task.get("approvals") if isinstance(task.get("approvals"), dict) else {}
        approval = approvals.get(approval_id)
        if not isinstance(approval, dict):
            _json_err(handler, "审批记录不存在", 404, "NOT_FOUND")
            return
        given_hash = str(body.get("argsHash") or "")
        if given_hash and approval.get("argsHash") and given_hash != approval["argsHash"]:
            _json_err(handler, "审批参数与挂起记录不一致（argsHash 不匹配）", 409, "CONFLICT")
            return
        if approval.get("status") != "pending":
            # 幂等：已决策/执行中/已执行 → 不重复执行，返回现有状态
            _start_sse(handler)
            _emit(handler, {"type": "meta", "taskId": task_id, "approvalId": approval_id,
                            "decision": approval.get("decision") or decision,
                            "idempotent": True, "state": task.get("state")})
            _emit(handler, {"type": "done", "taskId": task_id, "idempotent": True,
                            "state": task.get("state") or STATE_DONE,
                            "approvalId": approval_id,
                            "text": task.get("resultText") or "",
                            "message": "该审批已处理，未重复执行"})
            return
        approval_tool = str(approval.get("toolName") or "exec")
        if decision == "edit" and approval_tool != "exec":
            _json_err(handler, "结构化工具不支持改参数，只能 allow / reject", 400, "INVALID_ARGUMENT")
            return
        new_cmd = str(body.get("cmd") or "").strip() if decision == "edit" else ""
        if decision == "edit":
            if not new_cmd:
                _json_err(handler, "编辑模式需要提供 cmd", 400, "INVALID_ARGUMENT")
                return
            edit_cap = _task_cmd_chars(task)
            if len(new_cmd) > edit_cap:
                _json_err(handler, "命令过长（上限 %d 字符）" % edit_cap, 400, "INVALID_ARGUMENT")
                return
        elif decision == "allow":
            new_cmd = str(approval.get("cmd") or "") if approval_tool == "exec" else ""
        approval["decision"] = decision
        approval["updatedAt"] = _now()
        task["state"] = STATE_RUNNING
        if decision == "reject":
            approval["status"] = "rejected"
            approval["executedCmd"] = ""
        else:
            approval["status"] = "executing"
            approval["executedCmd"] = new_cmd
        task["updatedAt"] = _now()
        _save_task(home, task)

    # 审批后的执行与续跑放到后台 worker：客户端断开后任务继续，重连可续读事件
    hub = _new_hub(task_id)
    emit = hub.publish

    def _work() -> None:
        try:
            _approve_execute(
                handler, home=home, config=config, task=task, approval=approval,
                approval_id=approval_id, approval_tool=approval_tool, decision=decision,
                new_cmd=new_cmd, task_id=task_id, base=base, exec_fn=exec_fn,
                classify_fn=classify_fn, cancel_fn=cancel_fn, tool_context=tool_context,
                emit=emit, body=body)
        except Exception as e:  # noqa: BLE001
            sys.stderr.write("[linren-ai-chat] approve worker error: %s\n" % e)
            try:
                _finish(handler, home, task, STATE_FAILED, emit,
                        error={"code": "AI_LOOP_ERROR", "message": str(e)[:300]})
            except Exception:  # noqa: BLE001
                pass

    _spawn_worker(hub, task_id, _work, task)
    _pump_hub_stream(handler, hub, since=0)


def _approve_execute(handler, *, home, config, task, approval, approval_id, approval_tool,
                     decision, new_cmd, task_id, base, exec_fn, classify_fn, cancel_fn,
                     tool_context, emit, body) -> None:
    """审批决策落盘后的实际执行（跑在后台 worker 线程里；emit 写入任务事件中心）。"""
    if decision == "reject":
        approval["status"] = "rejected"
        task["pendingApproval"] = None
        task["state"] = STATE_RUNNING
        _save_task(home, task)
        emit({"type": "meta", "taskId": task_id, "approvalId": approval_id,
              "decision": "reject", "state": STATE_RUNNING})
        emit({"type": "cmd_log", "phase": "end", "taskId": task_id,
              "step": task.get("step") or 0, "cmd": approval.get("cmd") or "",
              "ok": False, "exitCode": None, "cancelled": True,
              "summary": "用户拒绝执行该命令", "output": "[已拒绝] 用户拒绝执行该命令，未执行。\n"})
        tc = {"id": approval.get("toolCallId") or "",
              "function": {"name": approval.get("toolName") or "exec", "arguments": "{}"}}
        if approval_tool == "exec":
            reject_msg = "用户拒绝执行该命令（未执行）；请向用户说明并给出替代方案。"
        else:
            reject_msg = "用户拒绝执行该操作（%s，未执行）；请向用户说明并给出替代方案。" % approval_tool
        # 审批气泡里用户直接输入的说明：不能丢，必须原样交给模型按新指示继续
        user_note = str(body.get("reason") or body.get("message") or body.get("comment") or "").strip()[:2000]
        if user_note:
            reject_msg = reject_msg + " 用户补充指示：" + user_note
        task.setdefault("toolMessages", []).append(_tool_message(tc, reject_msg))
        approval["completedAt"] = _now()
        _save_task(home, task)
        _continue_after_approval(handler, task, config, base, emit, exec_fn, classify_fn,
                                 cancel_fn, tool_context)
        return

    # allow / edit：先重建基础上下文（失败直接以 SSE 错误结束），再执行被审批命令
    try:
        good, prepared, err = _prepared_for_task(config, task)
    except Exception as e:  # noqa: BLE001
        _finish(handler, home, task, STATE_FAILED, emit,
                error={"code": "IO_FAILED", "message": str(e)})
        return
    if not good or prepared is None:
        code = (err or {}).get("code") or "INVALID_ARGUMENT"
        _finish(handler, home, task, STATE_FAILED, emit,
                error={"code": code, "message": (err or {}).get("message", "context build failed")})
        return

    emit({"type": "meta", "taskId": task_id, "approvalId": approval_id,
          "decision": decision, "state": STATE_RUNNING, "cache": _cache_meta(prepared)})
    messages: List[Dict[str, Any]] = list(prepared.get("messages") or []) + list(task.get("toolMessages") or [])
    tc = {"id": approval.get("toolCallId") or "",
          "function": {"name": approval.get("toolName") or "exec", "arguments": "{}"}}
    if approval_tool == "exec":
        cmd = approval.get("executedCmd") or approval.get("cmd") or ""
        purpose = str(approval.get("purpose") or "")
        try:
            risk = str(classify_fn(cmd) or "L2").upper()
        except Exception:  # noqa: BLE001
            risk = "L2"
        if risk not in ("L0", "L1", "L2"):
            risk = "L2"
        status = _execute_tool_call(handler, task, messages, tc, cmd, purpose, risk,
                                    config, emit, exec_fn, cancel_fn)
    else:
        args_snap = approval.get("args") if isinstance(approval.get("args"), dict) else {}
        status = _execute_structured_tool(task, messages, tc, approval_tool, args_snap,
                                          config, emit, cancel_fn, tool_context)
    last_log = (task.get("logs") or [None])[-1] if isinstance(task.get("logs"), list) and task.get("logs") else {}
    approval["status"] = "executed"
    try:
        _mark_session_allowed(task, str(approval.get("toolName") or "exec"))
    except Exception:
        pass

    approval["ok"] = bool(last_log.get("ok")) if isinstance(last_log, dict) else None
    approval["exitCode"] = last_log.get("exitCode") if isinstance(last_log, dict) else None
    approval["summary"] = (last_log.get("summary") or "")[:500] if isinstance(last_log, dict) else ""
    approval["completedAt"] = _now()
    task["pendingApproval"] = None
    task["state"] = STATE_RUNNING
    _save_task(home, task)
    if status == "CANCELLED":
        _finish(handler, home, task, STATE_CANCELLED, emit)
        return
    if status == "DEAD":
        return
    _continue_after_approval(handler, task, config, base, emit, exec_fn, classify_fn,
                             cancel_fn, tool_context)


def _continue_after_approval(handler, task: Dict[str, Any], config: Any, base: str,
                             emit: Callable[[Dict[str, Any]], bool],
                             exec_fn: Callable[..., Dict[str, Any]],
                             classify_fn: Callable[[str], str],
                             cancel_fn: Optional[Callable[[str], None]],
                             tool_context: Optional[Dict[str, Any]] = None) -> None:
    """审批完成后：处理同一 assistant 消息内剩余 tool_calls，再继续上游循环。"""
    home = _home_of(config)
    task_id = task["taskId"]
    try:
        good, prepared, err = _prepared_for_task(config, task)
    except Exception as e:  # noqa: BLE001
        _finish(handler, home, task, STATE_FAILED, emit,
                error={"code": "IO_FAILED", "message": str(e)})
        return
    if not good or prepared is None:
        code = (err or {}).get("code") or "INVALID_ARGUMENT"
        _finish(handler, home, task, STATE_FAILED, emit,
                error={"code": code, "message": (err or {}).get("message", "context build failed")})
        return
    messages: List[Dict[str, Any]] = list(prepared.get("messages") or []) + list(task.get("toolMessages") or [])
    status = _process_queue(handler, task, messages, config, emit, exec_fn, classify_fn,
                            cancel_fn, tool_ctx=tool_context)
    if status == "STEP_LIMIT":
        _finish(handler, home, task, STATE_FAILED, emit,
                error={"code": "MAX_STEPS",
                       "message": "单任务工具步数已达上限（%d 步，可在设置「上限与预算」调大后点「继续」）"
                                  % _task_max_steps(task)},
                extra={"reason": FINISH_REASON_STEP_LIMIT})
        return
    if status == "WAITING":
        _finish(handler, home, task, STATE_WAITING, emit)
        return
    if status == "WAITING_ANSWER":
        _finish(handler, home, task, STATE_QUESTION, emit,
                extra={"reason": FINISH_REASON_AWAITING_ANSWER,
                       "question": (task.get("pendingQuestion") or {}).get("question") or "",
                       "options": (task.get("pendingQuestion") or {}).get("options") or [],
                       "questions": (task.get("pendingQuestion") or {}).get("questions") or []})
        return
    if status == "CANCELLED":
        _finish(handler, home, task, STATE_CANCELLED, emit)
        return
    if status == "DEAD":
        return
    if _cancel_requested(home, task_id):
        _finish(handler, home, task, STATE_CANCELLED, emit)
        return
    rounds_done = int(task.get("rounds") or 0)
    remaining = max(0, _clamp_max_rounds(task.get("maxRounds"), MAX_TOOL_ROUNDS) - rounds_done)
    if remaining <= 0:
        _finish(handler, home, task, STATE_FAILED, emit,
                error={"code": "MAX_ROUNDS",
                       "message": "工具调用轮次已用尽（%d 轮，可在设置「上限与预算」调大）"
                                  % _clamp_max_rounds(task.get("maxRounds"), MAX_TOOL_ROUNDS)})
        return
    _run_loop(handler, task, config, prepared, base, _api_key_from(handler),
              emit, exec_fn, classify_fn, cancel_fn, rounds_left=remaining,
              tool_ctx=tool_context)


def task_view(task: Dict[str, Any]) -> Dict[str, Any]:
    logs = []
    for item in (task.get("logs") or [])[-50:]:
        if not isinstance(item, dict):
            continue
        logs.append({
            "step": item.get("step"),
            "cmd": item.get("cmd"),
            "risk": item.get("risk"),
            "ok": item.get("ok"),
            "exitCode": item.get("exitCode"),
            "durationMs": item.get("durationMs"),
            "truncated": item.get("truncated"),
            "summary": str(item.get("summary") or "")[:500],
            "output": str(item.get("output") or "")[:4000],
        })
    pending = task.get("pendingApproval")
    if isinstance(pending, dict) and pending.get("status") != "pending":
        pending = None
    if isinstance(pending, dict):
        # 对外视图不返回结构化工具的大段参数（如 workspace.save 的 content 全文）
        pending = dict(pending)
        ptool = str(pending.get("toolName") or "exec")
        pending["args"] = workspace_adapter.snapshot_args(ptool, pending.get("args"))
        pending["allowEdit"] = ptool == "exec"
    pending_question = None
    pq = task.get("pendingQuestion")
    if isinstance(pq, dict) and task.get("state") == STATE_QUESTION:
        pending_question = {
            "question": str(pq.get("question") or ""),
            "options": list(pq.get("options") or []) if isinstance(pq.get("options"), list) else [],
            "reply": str(pq.get("reply") or ""),
            "askedAt": pq.get("askedAt"),
        }
    approvals = []
    for aid, rec in (task.get("approvals") or {}).items():
        if not isinstance(rec, dict):
            continue
        approvals.append({
            "approvalId": aid,
            "toolName": rec.get("toolName") or "exec",
            "cmd": rec.get("cmd"),
            "status": rec.get("status"),
            "decision": rec.get("decision"),
            "executedCmd": rec.get("executedCmd"),
            "risk": rec.get("risk"),
            "ok": rec.get("ok"),
            "createdAt": rec.get("createdAt"),
            "completedAt": rec.get("completedAt"),
        })
    return {
        "taskId": task.get("taskId"),
        "sessionId": task.get("sessionId"),
        "state": task.get("state"),
        "execTimeout": _task_exec_timeout(task),
        "step": task.get("step") or 0,
        "rounds": task.get("rounds") or 0,
        "createdAt": task.get("createdAt"),
        "updatedAt": task.get("updatedAt"),
        "pendingApproval": pending,
        "pendingQuestion": pending_question,
        "approvals": approvals,
        "logs": logs,
        "resultText": task.get("resultText") or "",
        "error": task.get("error"),
        "attachments": task.get("attachments") or [],
        "cancelRequested": bool(task.get("cancelRequested")),
        "interrupted": bool(task.get("interrupted")),
        "interruptReason": str(task.get("interruptReason") or ""),
        "interruptedAt": task.get("interruptedAt"),
        "resumeAttempts": int(task.get("resumeAttempts") or 0),
        "resumedWithMessage": bool(task.get("resumedWithMessage")),
        "canResume": bool(
            str(task.get("state") or "") in (STATE_CANCELLED, STATE_FAILED)
            or (str(task.get("state") or "") in (STATE_RUNNING, STATE_WAITING)
                and (int(task.get("rounds") or 0) > 0 or int(task.get("step") or 0) > 0
                     or bool(task.get("toolMessages"))))
        ),
        "roundStats": (task.get("roundStats") or [])[-20:] if isinstance(task.get("roundStats"), list) else [],
        "execMode": _task_exec_mode(task),
        "resultCompress": _task_result_compress(task),
        "limits": {
            "maxRounds": task.get("maxRounds"),
            "maxToolSteps": task.get("maxToolSteps"),
            "maxInternalSteps": task.get("maxInternalSteps"),
            "maxToolResultChars": task.get("maxToolResultChars"),
            "contextBudgetTokens": task.get("contextBudgetTokens"),
            "maxCommandChars": task.get("maxCommandChars"),
            "maxParallelTools": task.get("maxParallelTools"),
            "maxOutputTokens": task.get("maxOutputTokens"),
            "approvalMode": task.get("approvalMode"),
            "execMode": _task_exec_mode(task),
            "resultCompress": _task_result_compress(task),
        },
    }


def _req_session_id(handler, body: Any = None) -> str:
    """请求所在分区（X-Linren-Session 头或 body.sessionId，缺省 default）。"""
    raw = ""
    try:
        raw = str(handler.headers.get("X-Linren-Session") or "")
    except Exception:  # noqa: BLE001
        raw = ""
    if not raw and isinstance(body, dict):
        raw = str(body.get("sessionId") or "")
    raw = re.sub(r"[^A-Za-z0-9_.-]", "_", raw.strip())[:64].strip(".")
    return raw or "default"


def _task_owner(task: Dict[str, Any]) -> str:
    raw = str(task.get("sessionId") or "default")
    raw = re.sub(r"[^A-Za-z0-9_.-]", "_", raw)[:64].strip(".")
    return raw or "default"


def _deny_cross_session(handler, task: Dict[str, Any], body: Any = None) -> bool:
    """任务属于某个会话分区：其他分区禁止查看/续跑/取消/审批（强制带分区标识）。"""
    if _req_session_id(handler, body) == _task_owner(task):
        return False
    _json_err(handler, "禁止跨会话访问任务（分区不匹配）", 403, "CROSS_SESSION")
    return True


def _reconcile_interrupted_task(home: Path, task: Dict[str, Any]) -> bool:
    """进程被杀/重启后磁盘上仍是 RUNNING 但没有执行线程：标为可续跑的中断，不清断点。"""
    if str(task.get("state") or "") != STATE_RUNNING:
        return False
    task["state"] = STATE_CANCELLED
    task["interrupted"] = True
    task["interruptReason"] = "process_killed"
    task["interruptedAt"] = _now()
    task["error"] = {"code": "TASK_INTERRUPTED",
                     "message": "应用进程被系统中断，已完成步骤与断点已保留，可从断点继续"}
    # 保留 pendingQueue / toolMessages，canResume 对 CANCELLED 恒为真
    _save_task(home, task, clear_cancel=True)
    return True


def _home_from_config() -> Path:
    try:
        from core.config import Config
        return _home_of(Config.load())
    except Exception:  # noqa: BLE001
        env = os.environ.get("LINREN_HOME") or os.environ.get("HUSK_LINREN_HOME") or "/root/.linren"
        return Path(env)


def _scratch_dir(session_id: Any) -> Path:
    """会话专属临时缓存区（与 exec 的 $LINREN_SCRATCH / $TMPDIR 同一目录，不进入工作区列表）。"""
    base = Path(os.environ.get("HUSK_LINREN_WORK") or "/root/.linren/work")
    sid = re.sub(r"[^A-Za-z0-9_.-]", "_", str(session_id or "default"))[:64] or "default"
    if sid == "default":
        return base.parent / "scratch"
    env = os.environ.get("HUSK_LINREN_SESSIONS")
    sess_base = Path(env) if env else base.parent / "sessions"
    return sess_base / sid / "scratch"


def _clear_scratch(session_id: Any) -> None:
    """指令结束/开始新指令时清空该会话临时缓存；工作区文件不动。"""
    d = _scratch_dir(session_id)
    try:
        if not d.is_dir():
            return
        for ch in d.iterdir():
            try:
                if ch.is_dir() and not ch.is_symlink():
                    shutil.rmtree(ch, ignore_errors=True)
                else:
                    ch.unlink()
            except OSError:
                pass
    except OSError:
        pass


def _apply_limit_overrides(task: Dict[str, Any], body: Dict[str, Any]) -> Dict[str, Any]:
    """把热调整请求里的上限/预算/策略字段按同样钳制规则写入任务，返回实际改动的字段。"""
    changed: Dict[str, Any] = {}
    if body.get("maxRounds") is not None:
        changed["maxRounds"] = _clamp_max_rounds(body.get("maxRounds"), MAX_TOOL_ROUNDS)
    if body.get("maxToolSteps") is not None:
        changed["maxToolSteps"] = _clamp_max_steps(body.get("maxToolSteps"), MAX_TOOL_STEPS)
    if body.get("execTimeout") is not None:
        changed["execTimeout"] = _clamp_exec_timeout(body.get("execTimeout"))
    if body.get("maxInternalSteps") is not None:
        changed["maxInternalSteps"] = _clamp_internal_steps(body.get("maxInternalSteps"), MAX_INTERNAL_SHELL_STEPS)
    if body.get("maxToolResultChars") is not None:
        changed["maxToolResultChars"] = _clamp_tool_result_chars(body.get("maxToolResultChars"), MAX_TOOL_RESULT_CHARS)
    if body.get("contextBudgetTokens") is not None:
        changed["contextBudgetTokens"] = _clamp_context_budget(body.get("contextBudgetTokens"), MAX_CONTEXT_BUDGET_TOKENS)
    if body.get("maxCommandChars") is not None:
        changed["maxCommandChars"] = _clamp_cmd_chars(body.get("maxCommandChars"), MAX_CMD_CHARS)
    if body.get("maxParallelTools") is not None:
        changed["maxParallelTools"] = _clamp_parallel_tools(body.get("maxParallelTools"), MAX_PARALLEL_TOOLS)
    if body.get("maxOutputTokens") is not None:
        changed["maxOutputTokens"] = _clamp_max_output_tokens(body.get("maxOutputTokens"), DEFAULT_MAX_OUTPUT_TOKENS)
    if body.get("execMode"):
        changed["execMode"] = _clamp_exec_mode(body.get("execMode"), DEFAULT_EXEC_MODE)
    if body.get("resultCompress"):
        changed["resultCompress"] = _clamp_result_compress(body.get("resultCompress"), DEFAULT_RESULT_COMPRESS)
    if body.get("approvalMode"):
        am = str(body.get("approvalMode"))
        if am in ("always", "session", "full"):
            changed["approvalMode"] = am
    if changed:
        task.update(changed)
        try:
            task["limitsUpdatedAt"] = _now()
        except Exception:  # noqa: BLE001
            pass
    return changed


def handle_task_tune(handler, body: Dict[str, Any]) -> None:
    """POST /api/ai/task/<id>/tune：运行中任务热调整上限/预算/策略（同时写盘，下一轮立即生效）。"""
    if not handler._authorized(body):
        _json_err(handler, "unauthorized", 401)
        return
    body = body if isinstance(body, dict) else {}
    task_id = str(body.get("taskId") or "").strip()
    if not TASK_ID_RE.match(task_id):
        _json_err(handler, "taskId 不合法", 400, "INVALID_ARGUMENT")
        return
    home = _home_from_config()
    with _TASK_LOCK:
        task = _load_task(home, task_id)
        if not task:
            _json_err(handler, "任务不存在", 404, "NOT_FOUND")
            return
        if _deny_cross_session(handler, task, body):
            return
        live = _LIVE_TASKS.get(task_id)
        changed = _apply_limit_overrides(task, body)
        if isinstance(live, dict) and live is not task:
            _apply_limit_overrides(live, body)
        _save_task(home, task)
        live_now = bool(live is not None and _hub_is_live(task_id))
    handler._json({"ok": True, "taskId": task_id, "applied": changed,
                   "live": live_now, "limits": task_view(task).get("limits")})


HEAL_TOOL_PLACEHOLDER = "（该工具调用在上次中断前未执行或未返回结果；续跑时若要使用请重新调用，勿假设已成功）"


def _heal_tool_call_history(messages: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """自愈工具调用配对：assistant.tool_calls 后必须紧跟每个 tool_call_id 的 tool 响应。

    上游（DeepSeek 等）对此是硬校验，缺一条就整轮 400，任务再也「继续」不了。
    这里只修不合法的部分：
    - 缺响应的 tool_call 在该 assistant 的响应段末尾就地补一条占位 tool 消息；
    - 紧跟段里不属于本批 / 重复的 tool 消息，以及没有前置 assistant 的孤立 tool 消息丢弃；
    - 正常历史原样返回（消息对象不变，前缀缓存不失效；幂等，重复调用结果一致）。
    """
    out: List[Dict[str, Any]] = []
    msgs = messages if isinstance(messages, list) else []
    i, n = 0, len(msgs)
    while i < n:
        m = msgs[i]
        if not isinstance(m, dict):
            i += 1
            continue
        role = str(m.get("role") or "")
        if role == "tool":
            # 走到这里说明它前面没有等待响应的 assistant.tool_calls：孤立消息，丢弃
            i += 1
            continue
        if role == "assistant" and isinstance(m.get("tool_calls"), list):
            raw_calls = [c for c in m["tool_calls"] if isinstance(c, dict)]
            calls = [c for c in raw_calls if str(c.get("id") or "")]
            if not raw_calls:
                # 空 tool_calls 列表：部分上游不接受，去掉该字段
                nm = {k: v for k, v in m.items() if k != "tool_calls"}
                out.append(nm)
                i += 1
                continue
            if not calls:
                # 全是没有 id 的坏 call：保留正文，去掉 tool_calls 避免非法
                nm = {k: v for k, v in m.items() if k != "tool_calls"}
                out.append(nm)
                i += 1
                continue
            if len(calls) != len(raw_calls):
                m = dict(m)
                m["tool_calls"] = calls
            out.append(m)
            i += 1
            want = [str(c.get("id")) for c in calls]
            got: Dict[str, Dict[str, Any]] = {}
            # 紧随其后的连续 tool 消息：属于本批的保留，其它丢弃（错位/重复）
            while i < n and isinstance(msgs[i], dict) and str(msgs[i].get("role") or "") == "tool":
                tid = str(msgs[i].get("tool_call_id") or "")
                if tid in want and tid not in got:
                    got[tid] = msgs[i]
                i += 1
            for c, cid in zip(calls, want):
                if cid in got:
                    out.append(got[cid])
                else:
                    out.append(_tool_message(c, HEAL_TOOL_PLACEHOLDER, is_error=True))
            continue
        out.append(m)
        i += 1
    return out


def _ensure_resume_headroom(task: Dict[str, Any]) -> Dict[str, int]:
    """续跑前确认额度：轮次/步数已用尽时自动追加一段，避免「点继续立刻又因上限失败」。

    用户手动点「继续」的意图就是接着跑；此时若 hard cap 已经打满，什么都不补就只会原地失败。
    """
    bumped: Dict[str, int] = {}
    cap = _clamp_max_rounds(task.get("maxRounds"), MAX_TOOL_ROUNDS)
    used = int(task.get("rounds") or 0)
    if used >= cap:
        new_cap = min(int(MAX_TOOL_ROUNDS_CAP), max(cap, used) + 20)
        if new_cap > cap:
            task["maxRounds"] = new_cap
            bumped["maxRounds"] = new_cap
    step_cap = _clamp_max_steps(task.get("maxToolSteps"), MAX_TOOL_STEPS)
    step_used = int(task.get("step") or 0)
    if step_used >= step_cap:
        new_steps = min(int(MAX_TOOL_STEPS_CAP), max(step_cap, step_used) + 40)
        if new_steps > step_cap:
            task["maxToolSteps"] = new_steps
            bumped["maxToolSteps"] = new_steps
    if bumped:
        prev = task.get("autoRaisedLimits") if isinstance(task.get("autoRaisedLimits"), dict) else {}
        prev.update(bumped)
        task["autoRaisedLimits"] = prev
    return bumped


def _repair_resume_state(task: Dict[str, Any]) -> None:
    """暂停/失败后继续前修复消息链：给未执行的 tool_calls 补占位结果，保证上游 API 合法。"""
    tms = task.get("toolMessages") if isinstance(task.get("toolMessages"), list) else []
    pending = task.get("pendingQueue") if isinstance(task.get("pendingQueue"), list) else []
    for tc in pending:
        if isinstance(tc, dict):
            tms.append(_tool_message(tc, "（用户暂停时此步骤尚未执行；继续任务时请按需重新调用）", is_error=True))
    task["pendingQueue"] = []
    task["toolMessages"] = _heal_tool_call_history(tms)
    task["cancelRequested"] = False
    task["pendingApproval"] = None
    task["pendingQuestion"] = None
    task["error"] = None
    task["currentCmd"] = ""


def handle_task_resume(handler, task_id: str, body: Dict[str, Any], *, base: str,
                       exec_fn: Callable[..., Dict[str, Any]],
                       classify_fn: Callable[[str], str],
                       cancel_fn: Optional[Callable[[str], None]] = None,
                       tool_context: Optional[Dict[str, Any]] = None) -> None:
    """POST /api/ai/task/<id>/resume：从暂停/失败的断点继续（不重跑已完成步骤）。"""
    body = body if isinstance(body, dict) else {}
    if not handler._authorized(body):
        _json_err(handler, "unauthorized", 401)
        return
    if not TASK_ID_RE.match(task_id or ""):
        _json_err(handler, "taskId 不合法", 400, "INVALID_ARGUMENT")
        return
    if _hub_is_live(task_id):
        _json_err(handler, "任务仍在运行中，无需继续", 409, "CONFLICT")
        return
    try:
        from core.config import Config
        config = Config.load()
    except Exception as e:  # noqa: BLE001
        handler._json({"ok": False, "error": {"code": "DEPENDENCY_FAILED", "message": str(e)}}, 500)
        return
    home = _home_of(config)
    with _TASK_LOCK:
        task = _load_task(home, task_id)
        if not task:
            _json_err(handler, "任务不存在", 404, "NOT_FOUND")
            return
        if _deny_cross_session(handler, task, body):
            return
        state = str(task.get("state") or "")
        if state == STATE_DONE:
            _json_err(handler, "任务已完成，无需继续", 409, "CONFLICT")
            return
        if state == STATE_QUESTION:
            _json_err(handler, "任务正在等待回答，请直接回答", 409, "CONFLICT")
            return
        if state == STATE_WAITING:
            _json_err(handler, "任务正在等待审批，请先处理审批", 409, "CONFLICT")
            return
        _apply_limit_overrides(task, body)
        _ensure_resume_headroom(task)
        _repair_resume_state(task)
        # 续跑时用户可以在同一窗口追加新要求（body.message）：作为一条 user 指令接在断点后面
        extra_msg = str(body.get("message") or body.get("userInput") or "").strip()[:20000]
        if extra_msg:
            tms = task.get("toolMessages") if isinstance(task.get("toolMessages"), list) else []
            tms.append({"role": "user", "content": extra_msg})
            task["toolMessages"] = tms
            task["resumedWithMessage"] = True
        task["state"] = STATE_RUNNING
        task["resumedAt"] = _now()
        task["resumeAttempts"] = int(task.get("resumeAttempts") or 0) + 1
        task["interrupted"] = False
        task.pop("interruptReason", None)
        _save_task(home, task, clear_cancel=True)
    try:
        good, prepared, err = _prepared_for_task(config, task)
    except Exception as e:  # noqa: BLE001
        _finish_safe_json(handler, home, task, "IO_FAILED", str(e), 500)
        return
    if not good or prepared is None:
        code = (err or {}).get("code") or "INVALID_ARGUMENT"
        status = {"INVALID_ARGUMENT": 400, "NOT_FOUND": 404,
                  "BUDGET_EXCEEDED": 413, "CONFLICT": 409}.get(code, 500)
        _finish_safe_json(handler, home, task, code,
                          (err or {}).get("message", "context build failed"), status)
        return
    api_key = _api_key_from(handler)
    hub = _new_hub(task_id)
    emit = hub.publish

    def _work() -> None:
        try:
            _run_loop(handler, task, config, prepared, base, api_key,
                      emit, exec_fn, classify_fn, cancel_fn, tool_ctx=tool_context)
        except Exception as e:  # noqa: BLE001
            sys.stderr.write("[linren-ai-chat] resume loop error: %s\n" % e)
            try:
                _finish(handler, home, task, STATE_FAILED, emit,
                        error={"code": "AI_LOOP_ERROR", "message": _friendly_loop_error(e)[:300]})
            except Exception:  # noqa: BLE001
                pass

    emit({"type": "meta", "taskId": task_id, "sessionId": task.get("sessionId"),
          "state": STATE_RUNNING, "resumed": True, "step": task.get("step") or 0,
          "rounds": task.get("rounds") or 0})
    _spawn_worker(hub, task_id, _work, task)
    _pump_hub_stream(handler, hub, since=0)


def _finish_safe_json(handler, home, task, code: str, message: str, status: int) -> None:
    msg = str(message or "任务无法继续")
    try:
        task["state"] = STATE_FAILED
        task["error"] = {"code": code, "message": msg}
        _save_task(home, task)
    except Exception:  # noqa: BLE001
        pass
    handler._json({"ok": False, "error": {"code": code, "message": msg},
                   "errorCode": code, "message": msg}, status)


def handle_task_status(handler, task_id: str) -> None:
    """GET /api/ai/task/<id>：任务状态 / 检查点 / 本地日志。"""
    if not handler._authorized():
        _json_err(handler, "unauthorized", 401)
        return
    home = _home_from_config()
    task = _load_task(home, task_id)
    if not task:
        _json_err(handler, "任务不存在", 404, "NOT_FOUND")
        return
    if _deny_cross_session(handler, task):
        return
    live = _hub_is_live(task_id)
    if not live and str(task.get("state") or "") == STATE_RUNNING:
        with _TASK_LOCK:
            task = _load_task(home, task_id) or task
            _reconcile_interrupted_task(home, task)
    handler._json({"ok": True, "task": task_view(task), "live": live})


def handle_task_stream(handler, task_id: str, body: Optional[Dict[str, Any]] = None) -> None:
    """POST /api/ai/task/<id>/stream：挂回任务事件流（切后台/断线重连续读）。

    body.since = 上次收到的最后一个事件 seq + 1（0 表示从头补发）。
    进程内还有该任务的 hub 时从 since 补发并继续推送到 done；
    没有 hub（agent 重启过或事件环已被淘汰）时按磁盘状态补一帧 done 收尾。
    """
    body = body if isinstance(body, dict) else {}
    if not handler._authorized(body):
        _json_err(handler, "unauthorized", 401)
        return
    if not TASK_ID_RE.match(task_id or ""):
        _json_err(handler, "taskId 不合法", 400, "INVALID_ARGUMENT")
        return
    try:
        since = max(0, int(body.get("since") or 0))
    except (TypeError, ValueError):
        since = 0
    hub = _get_hub(task_id)
    if hub is not None:
        _pump_hub_stream(handler, hub, since)
        return
    home = _home_from_config()
    task = _load_task(home, task_id)
    if not task:
        _json_err(handler, "任务不存在", 404, "NOT_FOUND")
        return
    if _deny_cross_session(handler, task, body):
        return
    state = str(task.get("state") or "")
    if state == STATE_RUNNING:
        # 内存里没有执行线程、磁盘却写着 RUNNING：上一轮进程已中断；保留断点、标记可续跑
        with _TASK_LOCK:
            task = _load_task(home, task_id) or task
            _reconcile_interrupted_task(home, task)
        state = str(task.get("state") or "")
    _start_sse(handler)
    _sse_send_event(handler, {"type": "meta", "taskId": task_id,
                             "sessionId": task.get("sessionId"), "state": state,
                             "resumed": True, "from": "attach"})
    if state == STATE_DONE and since <= 0:
        # 没有事件环可补发（进程重启过）：把最终文本补成一帧 text，避免界面空白
        result_text = str(task.get("resultText") or "")
        if result_text:
            _sse_send_event(handler, {"type": "text", "taskId": task_id, "chunk": result_text})
    done: Dict[str, Any] = {"type": "done", "taskId": task_id, "state": state, "resumed": True}
    if state == STATE_DONE:
        done["text"] = task.get("resultText") or ""
    if task.get("error"):
        done["error"] = task.get("error")
    _sse_send_event(handler, done)
    try:
        handler._sse_alive = False
        stop = getattr(handler, "_sse_stop", None)
        if stop is not None:
            stop.set()
    except Exception:  # noqa: BLE001
        pass


def handle_task_cancel(handler, body: Dict[str, Any], *,
                       cancel_fn: Optional[Callable[[str], None]] = None) -> None:
    """POST /api/ai/task/<id>/cancel：取消任务（幂等）。"""
    if not handler._authorized(body):
        _json_err(handler, "unauthorized", 401)
        return
    body = body if isinstance(body, dict) else {}
    task_id = str(body.get("taskId") or "").strip()
    if not TASK_ID_RE.match(task_id):
        _json_err(handler, "taskId 不合法", 400, "INVALID_ARGUMENT")
        return
    home = _home_from_config()
    with _TASK_LOCK:
        task = _load_task(home, task_id)
        if not task:
            _json_err(handler, "任务不存在", 404, "NOT_FOUND")
            return
        if _deny_cross_session(handler, task, body):
            return
        task["cancelRequested"] = True
        st_now = task.get("state")
        if st_now in (STATE_WAITING, STATE_QUESTION):
            task["state"] = STATE_CANCELLED
            pending = task.get("pendingApproval")
            if isinstance(pending, dict):
                pending["status"] = "cancelled"
                pending["decision"] = "cancel"
                aid = pending.get("approvalId")
                if aid and isinstance(task.get("approvals"), dict) and aid in task["approvals"]:
                    task["approvals"][aid]["status"] = "cancelled"
            task["pendingApproval"] = None
            task["pendingQuestion"] = None
        elif st_now == STATE_RUNNING and not _hub_is_live(task_id):
            # 磁盘写着 RUNNING 但执行线程早已不在：直接落成可续跑的暂停，不再显示「仍在运行」
            task["state"] = STATE_CANCELLED
            task["interrupted"] = True
            task["interruptReason"] = "cancelled"
            task["error"] = None
            task["currentCmd"] = ""
            task["pendingApproval"] = None
            task["pendingQuestion"] = None
        _save_task(home, task)
    # 取消要立刻见效：先掐断上游模型流（否则阻塞 read 可能拖到超时），再停当前命令
    _abort_upstream(task_id)
    if cancel_fn:
        try:
            cancel_fn(task_id)
        except Exception:  # noqa: BLE001
            pass
    handler._json({"ok": True, "taskId": task_id, "cancelled": True,
                   "state": task.get("state"), "task": task_view(task)})


def handle_answer(handler, body: Dict[str, Any], *, base: str,
                  exec_fn: Callable[..., Dict[str, Any]],
                  classify_fn: Callable[[str], str],
                  cancel_fn: Optional[Callable[[str], None]] = None,
                  tool_context: Optional[Dict[str, Any]] = None) -> None:
    """POST /api/ai/answer：回复 ask_user 工具提问，写入 tool result 后继续 agent loop。"""
    if not handler._authorized(body):
        _json_err(handler, "unauthorized", 401)
        return
    body = body if isinstance(body, dict) else {}
    task_id = str(body.get("taskId") or body.get("aiTaskId") or "").strip()
    if not TASK_ID_RE.match(task_id):
        _json_err(handler, "taskId 不合法", 400, "INVALID_ARGUMENT")
        return
    answers = body.get("answers")
    # 兼容：纯文本 answer / message
    free = str(body.get("answer") or body.get("message") or body.get("text") or "").strip()

    try:
        from core.config import Config
        config = Config.load()
    except Exception as e:  # noqa: BLE001
        handler._json({"ok": False, "error": {"code": "DEPENDENCY_FAILED",
                                             "message": "配置加载失败: %s" % e}}, 500)
        return
    home = _home_of(config)
    next_question: Optional[Dict[str, Any]] = None
    with _TASK_LOCK:
        task = _load_task(home, task_id)
        if not task:
            _json_err(handler, "任务不存在", 404, "NOT_FOUND")
            return
        if _deny_cross_session(handler, task, body):
            return
        st0 = task.get("state")
        pp0 = task.get("pendingPlan") if isinstance(task.get("pendingPlan"), dict) else None
        if st0 != STATE_QUESTION and not (st0 == STATE_WAITING and pp0 and pp0.get("awaiting")):
            _json_err(handler, "任务不在等待回答或计划确认状态", 409, "CONFLICT")
            return
        if task.get("cancelRequested"):
            _json_err(handler, "任务已取消", 409, "CONFLICT")
            return
        pp = task.get("pendingPlan") if isinstance(task.get("pendingPlan"), dict) else None
        if pp and pp.get("awaiting") and task.get("state") == STATE_WAITING:
            accepted = free not in ("取消", "取消计划", "拒绝", "reject", "cancel", "no")
            tc = pp.get("toolCall") if isinstance(pp.get("toolCall"), dict) else {
                "id": "plan_confirm_1", "type": "function",
                "function": {"name": "plan_confirm", "arguments": "{}"},
            }
            result = "用户确认计划，请按 steps 逐步执行。" if accepted else "用户取消了计划。"
            msgs = list(task.get("toolMessages") or [])
            msgs.append(_tool_message(tc, result))
            task["toolMessages"] = msgs
            task["pendingPlan"] = None
            task["state"] = STATE_RUNNING
            task["cancelRequested"] = False if accepted else True
            _save_task(home, task)
        else:
            pq = task.get("pendingQuestion") if isinstance(task.get("pendingQuestion"), dict) else {}
            tool_call = pq.get("toolCall") if isinstance(pq.get("toolCall"), dict) else None
            questions = pq.get("questions") if isinstance(pq.get("questions"), list) else []

            if not isinstance(answers, dict):
                answers = {}
            cur_id = str((questions[0] if questions else {}).get("id") or "q1")
            remaining_qs = pq.get("remaining") if isinstance(pq.get("remaining"), list) else []
            collected = pq.get("collectedAnswers") if isinstance(pq.get("collectedAnswers"), dict) else {}
            if free and questions and len(questions) == 1:
                answers.setdefault(cur_id, free)
            elif free and not answers:
                answers = {"_": free}

            if remaining_qs:
                # 多题分轮：记下当前题答案，挂起下一题；全部答完才把合并结果交回模型
                merged_collected = dict(collected)
                merged_collected.update({str(k): v for k, v in answers.items()})
                nxt = remaining_qs[0] if isinstance(remaining_qs[0], dict) else {"id": "q", "question": str(remaining_qs[0])}
                idx = int(pq.get("index") or 1) + 1
                total = int(pq.get("total") or (len(remaining_qs) + 1))
                nxt_opts = nxt.get("options") if isinstance(nxt.get("options"), list) else []
                task["pendingQuestion"] = dict(pq)
                task["pendingQuestion"].update({
                    "question": str(nxt.get("question") or ""),
                    "options": nxt_opts,
                    "questions": [nxt],
                    "selection_type": str(nxt.get("selection_type") or "text"),
                    "collectedAnswers": merged_collected,
                    "remaining": remaining_qs[1:],
                    "index": idx,
                    "total": total,
                    "askedAt": _now(),
                })
                task["state"] = STATE_QUESTION
                _save_task(home, task)
                next_question = {
                    "question": task["pendingQuestion"]["question"],
                    "options": nxt_opts,
                    "questions": [nxt],
                    "selection_type": task["pendingQuestion"]["selection_type"],
                    "index": idx,
                    "total": total,
                }
            else:
                if collected:
                    merged_answers = dict(collected)
                    merged_answers.update({str(k): v for k, v in answers.items()})
                    answers = merged_answers
                payload = {"answers": answers}
                answer_text = json.dumps(payload, ensure_ascii=False)

                msgs = list(task.get("toolMessages") or [])
                if tool_call and tool_call.get("id"):
                    msgs.append(_tool_message(tool_call, answer_text))
                else:
                    msgs.append({"role": "user", "content": "[用户回答] " + answer_text})
                task["toolMessages"] = msgs
                task["pendingQuestion"] = None
                task["state"] = STATE_RUNNING
                task["cancelRequested"] = False
                prev = str(task.get("effectiveInput") or task.get("userInput") or "")
                task["effectiveInput"] = (prev + "\n[用户回答] " + answer_text).strip()[-20000:]
                _save_task(home, task)

    if next_question is not None:
        # 还有下一题：本轮只把新问题推给前端，不打扰模型
        _start_sse(handler)
        alive_q = True

        def emit_q(obj: Dict[str, Any]) -> bool:
            nonlocal alive_q
            okw = _emit(handler, obj)
            if not okw:
                alive_q = False
            return okw

        emit_q({"type": "meta", "taskId": task_id, "sessionId": task.get("sessionId"),
                "state": STATE_QUESTION, "resumed": True, "from": "answer"})
        emit_q({"type": "question", "taskId": task_id, "step": task.get("step") or 0,
                "question": next_question["question"],
                "options": next_question.get("options") or [],
                "questions": next_question.get("questions") or [],
                "selection_type": next_question.get("selection_type") or "text",
                "index": next_question.get("index") or 1,
                "total": next_question.get("total") or 1,
                "state": STATE_QUESTION})
        _finish(handler, home, task, STATE_QUESTION, emit_q,
                extra={"reason": FINISH_REASON_AWAITING_ANSWER,
                       "question": next_question["question"],
                       "options": next_question.get("options") or [],
                       "questions": next_question.get("questions") or [],
                       "questionIndex": next_question.get("index") or 1,
                       "questionTotal": next_question.get("total") or 1})
        return

    good, prepared, err = _prepared_for_task(config, task)
    if not good or prepared is None:
        code = (err or {}).get("code") or "INVALID_ARGUMENT"
        status = {"INVALID_ARGUMENT": 400, "NOT_FOUND": 404,
                  "BUDGET_EXCEEDED": 413, "CONFLICT": 409}.get(code, 500)
        handler._json({"ok": False, "error": err, "errorCode": code,
                       "message": (err or {}).get("message", "context build failed")}, status)
        return

    # 回答后的续跑同样放后台 worker：断开连接不停止任务，重连可续读
    api_key = _api_key_from(handler)
    hub = _new_hub(task_id)
    emit = hub.publish
    emit({"type": "meta", "taskId": task_id, "sessionId": task.get("sessionId"),
          "state": STATE_RUNNING, "resumed": True, "from": "answer",
          "cache": _cache_meta(prepared)})
    cap = _clamp_max_rounds(task.get("maxRounds"), MAX_TOOL_ROUNDS)
    remaining = max(0, cap - int(task.get("rounds") or 0))
    tool_ctx = _build_tool_ctx(handler, task, config, tool_context)

    def _work() -> None:
        if remaining <= 0:
            _finish(handler, home, task, STATE_FAILED, emit,
                    error={"code": "MAX_ROUNDS", "message": "工具调用轮次已用尽（%d）" % cap},
                    extra={"reason": FINISH_REASON_STEP_LIMIT})
            return
        try:
            _run_loop(handler, task, config, prepared, base, api_key,
                      emit, exec_fn, classify_fn, cancel_fn,
                      rounds_left=remaining, tool_ctx=tool_ctx)
        except Exception as e:  # noqa: BLE001
            _finish(handler, home, task, STATE_FAILED, emit,
                    error={"code": "AI_ERROR", "message": str(e)[:500]},
                    extra={"reason": FINISH_REASON_FAILED})

    _spawn_worker(hub, task_id, _work, task)
    _pump_hub_stream(handler, hub, since=0)

