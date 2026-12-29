"""R15-07 长期记忆：``$LINREN_HOME/memory/MEMORY.md``（工单 5 / 8.12）。

只存跨任务确认事实 / 稳定偏好 / 复用方案：
* 单条 ≤500 字（含来源与时间），写入前去重，同主题更新；
* 自动写入（auto=True）拒绝临时报错、完整输出、未验证猜测、推理过程；
* 原子整替写文件（临时文件 + fsync + replace）；
* 运行中的临时信息应进入任务工作集，不直接写长期记忆。
"""

from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional

from .. import atomic
from ..errors import Result, fail, ok

MEMORY_SCHEMA_VERSION = 1
MAX_ENTRY_CHARS = 500
MAX_CONTENT_CHARS = 400
MAX_TOPIC_CHARS = 60
MAX_SOURCE_CHARS = 80
KINDS = ("fact", "preference", "recipe")
_HEADER = "# LinRen 长期记忆"
_COMMENT = "<!-- 只存跨任务确认事实 / 稳定偏好 / 复用方案；单条 ≤500 字，含来源与时间 -->"

_ENTRY_RE = re.compile(
    r"^- (?P<content>.*)（来源: (?P<source>.*?)；时间: (?P<time>[^；（）]+)(?:；类型: (?P<kind>[a-z]+))?）$"
)
_EPHEMERAL_PATTERNS = (
    re.compile(r"=== stdout ===|=== stderr ===|=== exit_code"),
    re.compile(r"Traceback \(most recent call last\)"),
    re.compile(r"(?m)^\s*[A-Za-z_][A-Za-z0-9_.]*(?:Error|Exception)\s*:"),
    re.compile(r"思考过程|推理过程|内部推理|chain of thought|reasoning trace", re.IGNORECASE),
    re.compile(r"未验证|待验证|猜测|不太确定|不确定是否|可能是|大概是|也许是"),
)


def _utc_text(ts: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(float(ts)))


def _one_line(text: Any) -> str:
    return " ".join(str(text or "").split())


def looks_ephemeral(text: str) -> Optional[str]:
    """判断是否属于不允许自动写入长期记忆的内容；返回原因或 None。"""
    s = str(text or "")
    for idx, pat in enumerate(_EPHEMERAL_PATTERNS):
        if pat.search(s):
            if idx < 3:
                return "full_output_or_traceback"
            if idx == 3:
                return "reasoning_process"
            return "unverified_guess"
    return None


def _parse_memory(text: str) -> List[Dict[str, Any]]:
    entries: List[Dict[str, Any]] = []
    if not text.strip():
        return entries
    topic: Optional[str] = None
    for raw_line in text.splitlines():
        line = raw_line.rstrip()
        stripped = line.strip()
        if not stripped:
            continue
        if stripped.startswith("# ") and stripped[2:].strip() == _HEADER[2:].strip():
            continue
        if stripped.startswith("<!--") and stripped.endswith("-->"):
            continue
        if stripped.startswith("## "):
            topic = stripped[3:].strip()
            continue
        if stripped.startswith("- "):
            if topic is None:
                raise ValueError("MEMORY.md 条目缺少主题行")
            m = _ENTRY_RE.match(stripped)
            if not m:
                raise ValueError("MEMORY.md 条目格式损坏")
            entries.append({
                "topic": topic,
                "content": m.group("content"),
                "source": m.group("source"),
                "updated_at_text": m.group("time"),
                "kind": m.group("kind") or "fact",
            })
            continue
        # 任意未知内容视为格式损坏，拒绝覆盖以免丢数据
        raise ValueError("MEMORY.md 含无法识别内容")
    return entries


def _render_memory(entries: List[Dict[str, Any]]) -> str:
    lines = [_HEADER, "", _COMMENT, ""]
    for entry in entries:
        line = "- %s（来源: %s；时间: %s；类型: %s）" % (
            entry["content"], entry["source"], entry["updated_at_text"], entry["kind"]
        )
        if len(line) > MAX_ENTRY_CHARS:
            raise ValueError("单条长期记忆超过 %d 字" % MAX_ENTRY_CHARS)
        lines.append("## %s" % entry["topic"])
        lines.append(line)
        lines.append("")
    return "\n".join(lines).rstrip() + "\n"


class MemoryStore:
    """长期记忆 MEMORY.md 读写（同步、原子整替、单文件锁）。"""

    def __init__(self, config) -> None:
        self.config = config

    @property
    def path(self):
        return self.config.memory_file

    def rel_path(self) -> str:
        return self.config.rel("memory", "MEMORY.md")

    def _load(self) -> Result:
        p = self.path
        if not p.is_file():
            return ok({"entries": [], "exists": False})
        try:
            text = p.read_text(encoding="utf-8")
            entries = _parse_memory(text)
        except (OSError, ValueError) as exc:
            return fail(
                "IO_FAILED", "长期记忆文件无法读取（未覆盖原文件）: %s" % exc,
                details={"path": self.rel_path(), "operation": "memory_load"},
            )
        return ok({"entries": entries, "exists": True})

    def _write(self, entries: List[Dict[str, Any]]) -> Result:
        try:
            text = _render_memory(entries)
        except ValueError as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        p = self.path
        try:
            with atomic.locked(p):
                atomic.atomic_write_text(p, text)
        except OSError as exc:
            return fail(
                "IO_FAILED", "长期记忆写入失败: %s" % exc,
                details={"path": self.rel_path(), "operation": "memory_write"},
            )
        return ok({"path": self.rel_path(), "count": len(entries)})

    # ------------------------- 查询 -------------------------
    def list_entries(self) -> Result:
        loaded = self._load()
        if not loaded[0]:
            return loaded
        entries = loaded[1]["entries"]
        public = [
            {
                "topic": e["topic"],
                "content": e["content"],
                "kind": e["kind"],
                "source": e["source"],
                "updated_at": e["updated_at_text"],
            }
            for e in entries
        ]
        return ok({
            "entries": public,
            "count": len(public),
            "path": self.rel_path(),
            "schema_version": MEMORY_SCHEMA_VERSION,
        })

    def get(self, topic: str) -> Result:
        loaded = self._load()
        if not loaded[0]:
            return loaded
        needle = _one_line(topic)
        for e in loaded[1]["entries"]:
            if e["topic"] == needle:
                return ok(dict(e, path=self.rel_path()))
        return fail("NOT_FOUND", "没有该主题的长期记忆: %s" % needle)

    # ------------------------- 写入 -------------------------
    def upsert(self, topic: Any, content: Any, *, kind: str = "fact",
               source: Any = "manual", auto: bool = False,
               now: Optional[float] = None) -> Result:
        topic_text = _one_line(topic)[:MAX_TOPIC_CHARS]
        if not topic_text:
            return fail("INVALID_ARGUMENT", "topic 必须是非空字符串")
        content_text = _one_line(content)
        if not content_text:
            return fail("INVALID_ARGUMENT", "content 必须是非空字符串")
        if len(content_text) > MAX_CONTENT_CHARS:
            return fail(
                "INVALID_ARGUMENT",
                "单条长期记忆内容过长（%d > %d 字）" % (len(content_text), MAX_CONTENT_CHARS),
                details={"max_content_chars": MAX_CONTENT_CHARS},
            )
        if kind not in KINDS:
            return fail("INVALID_ARGUMENT", "kind 仅支持 %s" % "/".join(KINDS))
        source_text = _one_line(source)[:MAX_SOURCE_CHARS] or ("auto" if auto else "manual")
        if auto:
            reason = looks_ephemeral(content_text)
            if reason:
                return fail(
                    "INVALID_ARGUMENT", "该内容不适合写入长期记忆（%s），应留在任务工作集" % reason,
                    retryable=False, details={"reason": reason, "auto": True},
                )
        ts = time.time() if now is None else float(now)
        time_text = _utc_text(ts)
        rendered_len = len("- %s（来源: %s；时间: %s；类型: %s）" % (
            content_text, source_text, time_text, kind))
        if rendered_len > MAX_ENTRY_CHARS:
            return fail(
                "INVALID_ARGUMENT",
                "单条长期记忆超过 %d 字（含来源与时间）" % MAX_ENTRY_CHARS,
                details={"entry_chars": rendered_len, "max_entry_chars": MAX_ENTRY_CHARS},
            )

        loaded = self._load()
        if not loaded[0]:
            return loaded
        entries = list(loaded[1]["entries"])
        new_entry = {
            "topic": topic_text,
            "content": content_text,
            "kind": kind,
            "source": source_text,
            "updated_at_text": time_text,
        }
        norm_content = content_text.casefold()
        updated = False
        # 去重 1：同主题更新
        for idx, e in enumerate(entries):
            if e["topic"] == topic_text:
                entries[idx] = new_entry
                updated = True
                break
        # 去重 2：同内容（不同主题）更新为最新
        if not updated:
            for idx, e in enumerate(entries):
                if _one_line(e["content"]).casefold() == norm_content:
                    entries[idx] = new_entry
                    updated = True
                    break
        if not updated:
            entries.append(new_entry)
        good, saved, err = self._write(entries)
        if not good:
            return False, None, err
        return ok({
            "entry": new_entry,
            "updated": updated,
            "created": not updated,
            "count": len(entries),
            "path": self.rel_path(),
        })

    def add_auto(self, text: Any, *, source: Any = "auto",
                 topic: Optional[str] = None, kind: str = "fact",
                 now: Optional[float] = None) -> Result:
        """自动写入入口：先过滤临时报错/完整输出/猜测/推理过程。"""
        content = _one_line(text)
        if not content:
            return fail("INVALID_ARGUMENT", "content 必须是非空字符串")
        reason = looks_ephemeral(content)
        if reason:
            return fail(
                "INVALID_ARGUMENT", "该内容不适合写入长期记忆（%s），应留在任务工作集" % reason,
                retryable=False, details={"reason": reason, "auto": True},
            )
        topic_text = topic if topic else content[:16]
        return self.upsert(topic_text, content, kind=kind, source=source, auto=True, now=now)

    def remove(self, topic: Any) -> Result:
        needle = _one_line(topic)
        if not needle:
            return fail("INVALID_ARGUMENT", "topic 必须是非空字符串")
        loaded = self._load()
        if not loaded[0]:
            return loaded
        entries = list(loaded[1]["entries"])
        kept = [e for e in entries if e["topic"] != needle and e["content"] != needle]
        if len(kept) == len(entries):
            return fail("NOT_FOUND", "没有该主题的长期记忆: %s" % needle)
        good, saved, err = self._write(kept)
        if not good:
            return False, None, err
        return ok({"removed": len(entries) - len(kept), "count": len(kept),
                   "path": self.rel_path()})

    def clear(self) -> Result:
        good, saved, err = self._write([])
        if not good:
            return False, None, err
        return ok({"cleared": True, "count": 0, "path": self.rel_path()})
