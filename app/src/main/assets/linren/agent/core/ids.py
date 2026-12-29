"""R15 标识规范（工单 8.2）：task_id / output_id 仅 [A-Za-z0-9_-]，长度 1–64。"""

from __future__ import annotations

import hashlib
import re
import secrets
from typing import Union

ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
PREFIX_RE = re.compile(r"^[A-Za-z0-9_-]{0,48}$")


class InvalidId(ValueError):
    """非法标识（可能包含路径穿越或注入字符）。"""


def is_valid_id(value: object) -> bool:
    return isinstance(value, str) and bool(ID_RE.fullmatch(value))


def validate_id(value: object, name: str = "id") -> str:
    """校验并返回合法 ID；不合法抛 InvalidId（调用方转 INVALID_ARGUMENT）。"""
    if not isinstance(value, str) or not ID_RE.fullmatch(value):
        raise InvalidId(
            "%s 非法：仅允许 [A-Za-z0-9_-]，长度 1–64" % name
        )
    return value


def new_id(prefix: str = "", *, nbytes: int = 8) -> str:
    """生成随机合法 ID（可选短前缀）。"""
    if not isinstance(prefix, str) or not PREFIX_RE.fullmatch(prefix):
        raise InvalidId("prefix 非法：仅允许 [A-Za-z0-9_-]，长度 0–48")
    token = secrets.token_hex(max(1, int(nbytes)))
    return ("%s_%s" % (prefix, token)) if prefix else token


def content_hash(data: Union[str, bytes], *, length: int = 32) -> str:
    """内容哈希（sha256 十六进制前缀）；用于资源版本与缓存键。"""
    if isinstance(data, str):
        data = data.encode("utf-8", "surrogatepass")
    return hashlib.sha256(bytes(data)).hexdigest()[: max(8, int(length))]
