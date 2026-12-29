"""R15 ExecToolAdapter：AI 工具输出落盘（工单 4 / 7.7 / 8.7）。

* 内部复用现有执行器（默认惰性加载同目录 linren-agent.py 的 run_one，或注入 executor）；
* 不改退出码 / 工作目录 / 权限；
* 输出 > ``config.tool_inline_output_bytes``（默认 4KB）时保存文件，
  返回 ``{summary, output_path, total_bytes, truncated}``；
* 失败输出也落盘并保留 stdout/stderr/exit_code；
* 只返回相对 LINREN_HOME 的路径，不向模型暴露宿主绝对路径。
"""

from __future__ import annotations

import importlib.util
import os
from typing import Any, Callable, Dict, Optional

from .. import ids
from ..context import guardrails
from ..errors import Result, fail, ok
from ..tasks.models import now_ts
from ..tasks.workspace import TaskWorkspace, build_summary

_DEFAULT_AGENT_MOD = None
_DEFAULT_AGENT_MOD_ERROR = None


def _normalize_result(result: Any) -> Dict[str, Any]:
    if not isinstance(result, dict):
        return {
            "stdout": str(result if result is not None else ""),
            "stderr": "",
            "exit_code": 0,
            "ok": True,
        }
    stdout = result.get("stdout")
    stderr = result.get("stderr")
    stdout = "" if stdout is None else str(stdout)
    stderr = "" if stderr is None else str(stderr)
    exit_code = result.get("exitCode", result.get("exit_code"))
    if exit_code is None:
        exit_code = 0 if result.get("ok", True) else 1
    try:
        exit_code = int(exit_code)
    except (TypeError, ValueError):
        exit_code = 1
    ok_flag = result.get("ok")
    if not isinstance(ok_flag, bool):
        ok_flag = exit_code == 0
    return {
        "stdout": stdout,
        "stderr": stderr,
        "exit_code": exit_code,
        "ok": ok_flag,
        "error_class": result.get("errorClass") or result.get("error_class") or "",
        "duration_ms": result.get("durationMs", result.get("duration_ms")),
        "timeout": bool(result.get("timeout", False)),
        "cancelled": bool(result.get("cancelled", False)),
    }


def format_exec_output(command: str, stdout: str, stderr: str, exit_code: int) -> str:
    """原始输出 UTF-8，stdout/stderr 用明确分界保存（工单 8.7）。"""
    def _block(label: str, text: str) -> str:
        body = text if text.endswith("\n") or not text else text + "\n"
        return "=== %s ===\n%s" % (label, body)

    parts = ["# command: %s\n" % (command or "")]
    parts.append(_block("stdout", stdout))
    parts.append(_block("stderr", stderr))
    parts.append("=== exit_code: %d ===\n" % exit_code)
    return "".join(parts)


def _load_default_agent():
    global _DEFAULT_AGENT_MOD, _DEFAULT_AGENT_MOD_ERROR
    if _DEFAULT_AGENT_MOD is not None:
        return _DEFAULT_AGENT_MOD
    if _DEFAULT_AGENT_MOD_ERROR is not None:
        raise _DEFAULT_AGENT_MOD_ERROR
    try:
        here = os.path.dirname(os.path.abspath(__file__))
        agent_path = os.path.normpath(os.path.join(here, "..", "..", "linren-agent.py"))
        spec = importlib.util.spec_from_file_location("linren_agent_exec_adapter", agent_path)
        if spec is None or spec.loader is None:
            raise RuntimeError("无法定位 linren-agent.py: %s" % agent_path)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        _DEFAULT_AGENT_MOD = mod
        return mod
    except Exception as exc:  # noqa: BLE001
        _DEFAULT_AGENT_MOD_ERROR = exc
        raise


def default_executor(command: str, cwd: Optional[str] = None,
                     timeout: Optional[int] = None) -> Dict[str, Any]:
    """默认复用现有 linren-agent.run_one 执行器（不另起后端）。"""
    mod = _load_default_agent()
    return mod.run_one(command, timeout or 120, session_id="default")


class ExecToolAdapter:
    """AI 工具执行的输出适配层。"""

    def __init__(self, config, *, task_id: Optional[str] = None,
                 workspace: Optional[TaskWorkspace] = None,
                 executor: Optional[Callable[..., Dict[str, Any]]] = None) -> None:
        self.config = config
        self.task_id = task_id
        self.workspace = workspace or TaskWorkspace(config)
        self.executor = executor or default_executor

    # ------------------------- 内部 -------------------------
    def _call_executor(self, command: str, cwd: Optional[str],
                       timeout: Optional[float]) -> Dict[str, Any]:
        try:
            return self.executor(command, cwd=cwd, timeout=timeout)
        except TypeError:
            # 兼容只接受 (command, timeout) 的旧执行器
            return self.executor(command, timeout)

    # ------------------------- 公开接口 -------------------------
    def execute(self, command: Any, *, cwd: Optional[str] = None,
                timeout: Any = None, task_id: Optional[str] = None,
                source: str = "exec", trace_id: Optional[str] = None) -> Result:
        if not isinstance(command, str) or not command.strip():
            return fail("INVALID_ARGUMENT", "command 必须是非空字符串")
        if cwd is not None and (not isinstance(cwd, str) or not cwd.strip() or "\x00" in cwd):
            return fail("INVALID_ARGUMENT", "cwd 必须是非空字符串")
        if timeout is not None:
            if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or timeout <= 0:
                return fail("INVALID_ARGUMENT", "timeout 必须是正数或 null")
        tid_raw = task_id if task_id is not None else self.task_id
        if tid_raw is None:
            return fail("INVALID_ARGUMENT", "执行输出需要 task_id（构造或调用时传入）")
        try:
            tid = ids.validate_id(tid_raw, "task_id")
        except ids.InvalidId as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        good, _task, err = self.workspace.tasks.get(tid)
        if not good:
            return False, None, err
        try:
            raw = self._call_executor(command, cwd, timeout)
        except Exception as exc:  # noqa: BLE001
            return fail("DEPENDENCY_FAILED", "执行器失败: %s" % exc,
                        details={"command": command[:200]})
        res = _normalize_result(raw)
        stdout = res["stdout"]
        stderr = res["stderr"]
        exit_code = res["exit_code"]
        ok_flag = bool(res["ok"])
        output_bytes = len(stdout.encode("utf-8")) + len(stderr.encode("utf-8"))
        # R16-03：代码级安全阈值（配置为 0/非法时回落 4096，不静默放行）
        inline_limit = guardrails.tool_output_limit(self.config)
        base: Dict[str, Any] = {
            "ok": ok_flag,
            "exit_code": exit_code,
            "total_bytes": output_bytes,
            "truncated": False,
            "inline": True,
            "persisted": False,
        }
        if res.get("error_class"):
            base["error_class"] = res["error_class"]
        if res.get("duration_ms") is not None:
            base["duration_ms"] = res["duration_ms"]
        size_exceeded = output_bytes > inline_limit
        must_persist = size_exceeded or (not ok_flag)
        if not must_persist:
            base.update({"stdout": stdout, "stderr": stderr})
            return ok(base)
        # 强制落盘前记录 budget_guard（rule=tool_output / action=force_persist）
        try:
            guardrails.check_tool_output(
                self.config, output_bytes, task_id=tid, trace_id=trace_id,
                reason="size_exceeded" if size_exceeded else "nonzero_exit")
        except Exception:  # noqa: BLE001 - 日志失败不阻断落盘
            pass
        combined = format_exec_output(command, stdout, stderr, exit_code)
        summary_ok = True
        try:
            summary = build_summary(combined, exit_code=exit_code)
        except Exception:  # noqa: BLE001 - 摘要失败标记不可用，不伪造
            summary = ""
            summary_ok = False
        metadata: Dict[str, Any] = {
            "exit_code": exit_code,
            "command": command[:500],
            "truncated": False,
            "stdout_bytes": len(stdout.encode("utf-8")),
            "stderr_bytes": len(stderr.encode("utf-8")),
        }
        if summary_ok:
            metadata["summary"] = summary
        good, ref, serr = self.workspace.save_output(
            tid, content=combined, source=source, metadata=metadata
        )
        if not good:
            return False, None, serr
        base.update({
            "inline": False,
            "persisted": True,
            "summary": ref.get("summary", ""),
            "summary_available": bool(ref.get("summary_available", summary_ok)),
            "output_path": ref.get("path"),
            "output_id": ref.get("output_id"),
            # total_bytes 指落盘文件字节数（含 stdout/stderr/exit_code 分界）
            "total_bytes": int(ref.get("total_bytes") or len(combined.encode("utf-8"))),
        })
        if output_bytes > inline_limit:
            # 大输出只返回摘要 + 指针，不回传完整 stdout/stderr
            pass
        else:
            # 失败的小输出也落盘，同时保留内联字段便于现有界面兼容展示
            base.update({"stdout": stdout, "stderr": stderr})
        return ok(base)

    def read_output(self, task_id: Any, output_id: Any, *, offset: Any = 0,
                    limit: Any = None) -> Result:
        return self.workspace.read_output(task_id, output_id, offset=offset, limit=limit)
