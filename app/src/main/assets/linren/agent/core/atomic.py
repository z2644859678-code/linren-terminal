"""R15 原子写入与文件锁（工单 8.4）。

写入流程：临时文件 ``.tmp-<uuid>`` → write → flush → fsync → ``os.replace`` → fsync 目录。
同一目标文件加锁（进程内线程锁 + Linux flock），不同目标互不阻塞。
中断时临时文件被清理，原文件保持完整。
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os
import threading
import uuid
from pathlib import Path
from typing import Any, Dict, Iterator, Optional, Union

_GUARD = threading.Lock()
_LOCKS: Dict[str, threading.RLock] = {}
_HELD = threading.local()


def _thread_lock_for(path: Path) -> threading.RLock:
    key = os.path.realpath(str(path))
    with _GUARD:
        lock = _LOCKS.get(key)
        if lock is None:
            lock = threading.RLock()
            _LOCKS[key] = lock
        return lock


def _lock_file_for(path: Path) -> Path:
    return path.parent / (".lock-" + path.name + ".lck")


@contextlib.contextmanager
def locked(path: Union[str, Path], *, create_parent: bool = True) -> Iterator[None]:
    """对目标文件加线程锁 + 跨进程 flock（同线程重入安全）。"""
    target = Path(path)
    if create_parent:
        target.parent.mkdir(parents=True, exist_ok=True)
    lock_path = _lock_file_for(target)
    held = getattr(_HELD, "keys", None)
    if held is None:
        held = set()
        _HELD.keys = held
    held_key = os.path.realpath(str(lock_path))
    if held_key in held:
        yield
        return
    tlock = _thread_lock_for(target)
    with tlock:
        fd = None
        try:
            fd = os.open(str(lock_path), os.O_RDWR | os.O_CREAT, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX)
            held.add(held_key)
            yield
        finally:
            held.discard(held_key)
            if fd is not None:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                finally:
                    os.close(fd)


def _fsync_dir(directory: Path) -> None:
    try:
        fd = os.open(str(directory), os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(fd)
    except OSError:
        pass
    finally:
        os.close(fd)


def atomic_write_bytes(
    path: Union[str, Path],
    data: bytes,
    *,
    mode: Optional[int] = None,
) -> None:
    """原子写入字节内容；失败时原文件不被破坏。"""
    target = Path(path)
    if isinstance(data, str):
        data = data.encode("utf-8")
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError("atomic_write_bytes 仅接受 bytes")
    with locked(target):
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.parent / (".tmp-" + uuid.uuid4().hex)
        try:
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                view = memoryview(data)
                while view:
                    written = os.write(fd, view)
                    if written <= 0:
                        raise OSError("short write")
                    view = view[written:]
                os.fsync(fd)
            finally:
                os.close(fd)
            if mode is not None:
                try:
                    os.chmod(str(tmp), mode)
                except OSError:
                    pass
            os.replace(str(tmp), str(target))
            _fsync_dir(target.parent)
        except BaseException:
            try:
                if tmp.exists():
                    tmp.unlink()
            except OSError:
                pass
            raise


def atomic_write_text(path: Union[str, Path], text: str) -> None:
    """UTF-8 无 BOM 原子写文本。"""
    atomic_write_bytes(path, str(text).encode("utf-8"))


def dumps_json(obj: Any) -> str:
    """统一 JSON 文本格式：UTF-8、缩进 2、保留中文。"""
    return json.dumps(obj, ensure_ascii=False, indent=2) + "\n"


def atomic_write_json(path: Union[str, Path], obj: Any) -> None:
    atomic_write_text(path, dumps_json(obj))


def atomic_write_json_with_backup(
    path: Union[str, Path], backup_path: Union[str, Path], obj: Any
) -> bool:
    """写新内容前把上一份原样滚到 backup_path；返回是否生成了备份。"""
    target = Path(path)
    backup = Path(backup_path)
    with locked(target):
        had_prev = False
        if target.is_file():
            prev_bytes = target.read_bytes()
            atomic_write_bytes(backup, prev_bytes)
            had_prev = True
        atomic_write_text(target, dumps_json(obj))
        return had_prev


def read_json(path: Union[str, Path]) -> Any:
    """读取 JSON；空文件/损坏抛 ValueError，缺失抛 FileNotFoundError。"""
    text = Path(path).read_text(encoding="utf-8")
    if not text.strip():
        raise ValueError("empty json file")
    return json.loads(text)


def read_bytes_utf8_safe(path: Union[str, Path], *, limit: Optional[int] = None,
                         offset: int = 0) -> bytes:
    """按字节偏移读取；UTF-8 容错由调用方 decode(errors='replace') 处理。"""
    offset = max(0, int(offset))
    with open(path, "rb") as fh:
        if offset:
            fh.seek(offset)
        if limit is None:
            return fh.read()
        return fh.read(max(0, int(limit)))
