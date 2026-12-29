"""R15 统一结果类型与错误对象（工单 7.1）。

所有公开接口返回 ``Result = tuple[bool, dict | None, Error | None]``：
* 成功：``(True, payload, None)``
* 失败：``(False, None, {"code", "message", "retryable", "details"})``
失败不抛裸字符串；内部异常统一收敛到 ``fail(...)``。
"""

from __future__ import annotations

from typing import Any, Dict, Optional, Tuple, TypedDict


class Error(TypedDict):
    code: str
    message: str
    retryable: bool
    details: Dict[str, Any]


Result = Tuple[bool, Optional[Dict[str, Any]], Optional[Error]]

ERROR_CODES = (
    "NOT_FOUND",
    "INVALID_ARGUMENT",
    "CONFLICT",
    "IO_FAILED",
    "BUDGET_EXCEEDED",
    "DEPENDENCY_FAILED",
)


def make_error(
    code: str,
    message: str,
    *,
    retryable: bool = False,
    details: Optional[Dict[str, Any]] = None,
) -> Error:
    """构造错误对象；code 必须属于约定集合。"""
    if code not in ERROR_CODES:
        code = "IO_FAILED"
    return {
        "code": code,
        "message": str(message),
        "retryable": bool(retryable),
        "details": dict(details or {}),
    }


def ok(payload: Optional[Dict[str, Any]] = None) -> Result:
    return True, dict(payload or {}), None


def fail(
    code: str,
    message: str,
    *,
    retryable: bool = False,
    details: Optional[Dict[str, Any]] = None,
) -> Result:
    return False, None, make_error(code, message, retryable=retryable, details=details)


def error_from_exception(exc: BaseException, *, code: str = "IO_FAILED",
                         details: Optional[Dict[str, Any]] = None) -> Error:
    """把底层异常收成 Error（不把 traceback 暴露到消息里）。"""
    merged = dict(details or {})
    merged.setdefault("exception", type(exc).__name__)
    return make_error(code, str(exc) or type(exc).__name__, retryable=False, details=merged)


def is_result(value: Any) -> bool:
    """判断是否为合法的 (bool, payload|None, error|None) 三元组。"""
    return (
        isinstance(value, tuple)
        and len(value) == 3
        and isinstance(value[0], bool)
    )
