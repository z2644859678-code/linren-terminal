"""R15 路径解析与逃逸防护（工单 8.2）。

* 所有落盘路径都由 ``Config`` 提供的 base 目录 + 已校验 ID / 相对路径拼出。
* 拒绝绝对路径注入、``..``、NUL，以及经符号链接逃逸出 base 的情况。
"""

from __future__ import annotations

import os
from pathlib import Path, PurePosixPath
from typing import Iterable, Optional

from .ids import InvalidId, validate_id


class PathEscaped(ValueError):
    """路径越界（绝对路径 / 穿越 / 符号链接逃逸）。"""


def validate_relative_path(value: object, *, field: str = "path") -> str:
    """校验并归一化相对路径（POSIX 风格，无前导 /、无 ..、无 NUL）。"""
    if not isinstance(value, str):
        raise PathEscaped("%s 必须是字符串路径" % field)
    raw = value.replace("\\", "/")
    if "\x00" in raw:
        raise PathEscaped("%s 含非法 NUL 字符" % field)
    if not raw.strip():
        raise PathEscaped("%s 不能为空" % field)
    if raw.startswith("/") or (len(raw) > 1 and raw[1] == ":"):
        raise PathEscaped("%s 不得为绝对路径" % field)
    parts = [p for p in raw.split("/") if p not in ("", ".")]
    if not parts:
        raise PathEscaped("%s 不能为空" % field)
    if any(p == ".." for p in parts):
        raise PathEscaped("%s 不得包含 .." % field)
    return "/".join(parts)


def _real(path: Path) -> Path:
    return Path(os.path.realpath(str(path)))


def safe_join(base: Path, *parts: object, field: str = "path") -> Path:
    """在 base 内安全拼接路径；实时检查符号链接逃逸（即使目标尚不存在）。"""
    base_real = _real(Path(base))
    current = base_real
    for raw in parts:
        if raw is None:
            continue
        rel = validate_relative_path(str(raw), field=field)
        for piece in rel.split("/"):
            candidate = current / piece
            resolved = _real(candidate)
            try:
                resolved.relative_to(base_real)
            except ValueError:
                raise PathEscaped(
                    "%s 逃逸出允许目录（可能是符号链接）: %s" % (field, piece)
                )
            current = candidate if candidate.exists() else resolved
    # 最终再做一次 realpath 检查
    final_real = _real(current)
    try:
        final_real.relative_to(base_real)
    except ValueError:
        raise PathEscaped("%s 逃逸出允许目录" % field)
    return final_real if current.exists() else (base_real / Path(*[
        p for raw in parts if raw is not None for p in validate_relative_path(str(raw)).split("/")
    ]))


def safe_join_rel(base: Path, rel: object, *, field: str = "path") -> Path:
    return safe_join(base, rel, field=field)


def safe_task_path(config, task_id: str, *parts: object) -> Path:
    """校验 task_id 后返回 tasks/<task_id>/... 的安全路径。"""
    try:
        tid = validate_id(task_id, "task_id")
    except InvalidId as exc:
        raise PathEscaped(str(exc))
    return safe_join(config.tasks_dir, tid, *parts, field="task_path")


def relative_to(base: Path, path: Path) -> str:
    """返回 path 相对 base 的 POSIX 路径；越界抛 PathEscaped。"""
    base_real = _real(Path(base))
    path_real = _real(Path(path))
    try:
        rel = path_real.relative_to(base_real)
    except ValueError:
        raise PathEscaped("路径不在允许目录内: %s" % path)
    return rel.as_posix()


def is_within(base: Path, path: Path) -> bool:
    try:
        relative_to(base, path)
        return True
    except PathEscaped:
        return False


def find_under_roots(roots: Iterable[Path], rel: object, *, field: str = "path") -> Optional[Path]:
    """在多个允许根中解析相对路径；找不到或越界返回 None。"""
    for root in roots:
        try:
            root_real = _real(Path(root))
            if not root_real.is_dir():
                continue
            candidate = safe_join(root_real, rel, field=field)
            return candidate
        except PathEscaped:
            continue
    return None


def common_rel_prefix(path: str) -> PurePosixPath:
    return PurePosixPath(validate_relative_path(path))
