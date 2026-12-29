"""R15 Token 计数统一入口（工单 7.6 / 9）。

* 无精确 tokenizer 时使用确定性估算，并始终标记 ``exact=False``；
* 可在构造时注入 tokenizer（返回 int 的可调用对象），此时 ``exact=True``；
* 同一次请求的所有预算判断共用同一计数器实例。
"""

from __future__ import annotations

import re
from typing import Any, Callable, Dict, Iterable, List, Optional

from ..errors import Result, fail, ok

_CJK_RE = re.compile(
    r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\u3000-\u303f\uff00-\uffef]"
)
_MSG_OVERHEAD = 4
_MSG_REPLY_OVERHEAD = 3


class TokenCounter:
    """Token 估算/计数统一入口。"""

    def __init__(self, tokenizer: Optional[Callable[[str], int]] = None) -> None:
        self._tokenizer = tokenizer

    @property
    def exact_capable(self) -> bool:
        return self._tokenizer is not None

    def _estimate(self, text: str) -> int:
        if not text:
            return 0
        cjk = len(_CJK_RE.findall(text))
        rest = _CJK_RE.sub("", text)
        # 非 CJK 文本按 ~4 字符 / token 估算，向上取整
        other = (len(rest) + 3) // 4
        return cjk + other

    def count(self, text: Any) -> Result:
        """返回 ``{"tokens": int, "exact": bool}``。"""
        if text is None:
            text = ""
        if not isinstance(text, str):
            if isinstance(text, (bytes, bytearray)):
                text = bytes(text).decode("utf-8", "replace")
            else:
                return fail("INVALID_ARGUMENT", "count 仅接受字符串")
        if self._tokenizer is not None:
            try:
                tokens = int(self._tokenizer(text))
            except Exception as exc:  # noqa: BLE001
                return fail("DEPENDENCY_FAILED", "tokenizer 失败: %s" % exc)
            return ok({"tokens": max(0, tokens), "exact": True})
        return ok({"tokens": self._estimate(text), "exact": False})

    def count_messages(self, messages: Any) -> Result:
        """统计消息列表 token（每条额外加消息封装开销）。"""
        if not isinstance(messages, list):
            return fail("INVALID_ARGUMENT", "messages 必须是数组")
        if self._tokenizer is not None:
            try:
                total = _MSG_REPLY_OVERHEAD
                for m in messages:
                    if not isinstance(m, dict):
                        return fail("INVALID_ARGUMENT", "message 必须是对象")
                    total += _MSG_OVERHEAD
                    total += int(self._tokenizer(_message_text(m)))
                return ok({"tokens": max(0, total), "exact": True})
            except Exception as exc:  # noqa: BLE001
                return fail("DEPENDENCY_FAILED", "tokenizer 失败: %s" % exc)
        total = _MSG_REPLY_OVERHEAD
        for m in messages:
            if not isinstance(m, dict):
                return fail("INVALID_ARGUMENT", "message 必须是对象")
            total += _MSG_OVERHEAD
            total += self._estimate(_message_text(m))
        return ok({"tokens": total, "exact": False})

    # 便捷同步方法（内部使用；异常已由公开接口收敛）
    def count_text(self, text: str) -> int:
        good, payload, _ = self.count(text)
        return int(payload["tokens"]) if good and payload else 0

    def count_message_list(self, messages: Iterable[Dict[str, Any]]) -> int:
        good, payload, _ = self.count_messages(list(messages))
        return int(payload["tokens"]) if good and payload else 0

    def truncate(self, text: str, max_tokens: int) -> str:
        """把文本裁剪到不超过 max_tokens（仅用于常驻表等允许省略的区域）。"""
        if max_tokens <= 0 or not text:
            return ""
        if self.count_text(text) <= max_tokens:
            return text
        lo, hi = 0, len(text)
        # 二分找最大前缀；估算单调
        while lo < hi:
            mid = (lo + hi + 1) // 2
            if self.count_text(text[:mid]) <= max_tokens:
                lo = mid
            else:
                hi = mid - 1
        prefix = text[:lo]
        # 留出省略标记空间
        suffix = "\n…（省略）"
        while prefix and self.count_text(prefix + suffix) > max_tokens:
            prefix = prefix[:- max(1, max(1, len(prefix) // 10))]
        return (prefix + suffix) if prefix else ""


def _message_text(message: Dict[str, Any]) -> str:
    content = message.get("content", "")
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):
        parts: List[str] = []
        for item in content:
            if isinstance(item, dict):
                parts.append(str(item.get("text", "")))
            else:
                parts.append(str(item))
        text = "\n".join(parts)
    else:
        text = str(content or "")
    role = str(message.get("role", ""))
    return (role + "\n" + text) if role else text
