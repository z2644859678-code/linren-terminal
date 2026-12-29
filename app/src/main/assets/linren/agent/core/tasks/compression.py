"""R15-07 任务历史压缩：仅在 Token 超预算时压缩当前任务的历史对话。

工单 5 / 8.3 约束：
* 只压缩当前任务（不跨任务、不混任务摘要）；
* 压缩前先完整记录落盘（任务 + 快照 + 被压缩消息），再更新摘要与压缩指针；
* 摘要必须保留：目标、约束、已确认决策、失败原因、文件路径、下一步；
* 用结构化摘要代替旧段对话，不用截断中间内容冒充压缩；
* 快照里的完整 ``dialogue`` 永不删除，只用 ``compressed_upto`` 指针控制注入范围。
"""

from __future__ import annotations

import re
from typing import Any, Dict, List, Optional, Tuple

from .. import atomic, ids, paths
from ..errors import Result, fail, ok
from .models import SNAPSHOT_SCHEMA_VERSION, now_ts
from .workspace import TaskWorkspace

COMPRESSION_SCHEMA_VERSION = 1
_MAX_SUMMARY_CHARS = 1800
_MAX_LIST_ITEMS = 12
_SECTION_ITEM_CHARS = 180
_CATEGORY_PATTERNS = {
    "decision": re.compile(
        r"已确认|确认了|决定|确定采用|采用|定为|敲定|方案是|就这样|同意|结论[:：]"
    ),
    "failure": re.compile(
        r"失败|报错|错误|异常|被拒绝|拒绝访问|超时|不行|不通过|"
        r"traceback|error:|failed|exception",
        re.IGNORECASE,
    ),
    "next": re.compile(r"下一步|接下来|待办|TODO|还需要|然后要|后续|remaining", re.IGNORECASE),
}
_PATH_RE = re.compile(
    r"(?<![\w:/])(?:~/|\.{0,2}/)?(?:[A-Za-z0-9_.-]+/)+[A-Za-z0-9_.-]+"
)
_URL_RE = re.compile(r"^[a-zA-Z][a-zA-Z0-9+.-]*://")
_FULL_OUTPUT_MARKERS = ("=== stdout ===", "=== stderr ===", "=== exit_code")


def _clean_line(text: Any, limit: int = _SECTION_ITEM_CHARS) -> str:
    s = " ".join(str(text or "").split())
    if len(s) > limit:
        s = s[: limit - 1].rstrip() + "…"
    return s


def _add_unique(items: List[str], value: str, limit: int = _MAX_LIST_ITEMS) -> None:
    v = _clean_line(value)
    if not v:
        return
    if v in items:
        return
    items.append(v)
    if len(items) > limit:
        del items[: len(items) - limit]


def extract_from_messages(messages: List[Dict[str, Any]]) -> Dict[str, Any]:
    """从被压缩的消息里抽取决策/失败/路径/下一步（确定性规则，不调模型）。"""
    decisions: List[str] = []
    failures: List[str] = []
    next_steps: List[str] = []
    paths_found: List[str] = []
    points: List[str] = []
    for msg in messages:
        if not isinstance(msg, dict):
            continue
        role = msg.get("role")
        content = msg.get("content")
        if role not in ("user", "assistant", "tool") or not isinstance(content, str):
            continue
        text = content.strip()
        if not text:
            continue
        if role in ("user", "assistant"):
            prefix = "用户" if role == "user" else "助手"
            if len(points) < 6:
                # 每段只取一条要点，避免把压缩写成原文照搬
                first = next((ln.strip() for ln in text.splitlines() if ln.strip()), "")
                if first and not first.startswith(_FULL_OUTPUT_MARKERS):
                    _add_unique(points, "%s: %s" % (prefix, first[:140]), limit=6)
        for raw_line in text.splitlines():
            line = raw_line.strip()
            if not line or line.startswith(_FULL_OUTPUT_MARKERS):
                continue
            if len(line) > 400:
                line = line[:400]
            lowered = line.lower()
            if _CATEGORY_PATTERNS["decision"].search(lowered):
                _add_unique(decisions, line)
            if _CATEGORY_PATTERNS["failure"].search(lowered):
                _add_unique(failures, line)
            if _CATEGORY_PATTERNS["next"].search(lowered):
                _add_unique(next_steps, line)
            for m in _PATH_RE.finditer(line):
                token = m.group(0).rstrip(".,;:，。；：)")
                if not token or _URL_RE.match(token) or len(token) < 3 or len(token) > 160:
                    continue
                if "://" in token:
                    continue
                _add_unique(paths_found, token, limit=10)
    return {
        "decisions": decisions,
        "failures": failures,
        "next_steps": next_steps,
        "paths": paths_found,
        "points": points,
    }


def build_compressed_summary(task: Dict[str, Any], compressed_messages: List[Dict[str, Any]],
                             extracted: Dict[str, Any]) -> str:
    """生成结构化压缩摘要，确保六类关键信息都在。"""
    goal = _clean_line(task.get("goal") or "（无）", 240)
    constraints = [str(x).strip() for x in (task.get("constraints") or []) if str(x).strip()]

    def bullets(items: List[str]) -> str:
        if not items:
            return "（无）"
        return "\n".join("- " + _clean_line(x) for x in items)

    open_items = [str(x) if isinstance(x, str) else str(x)
                  for x in (task.get("open_items") or []) if str(x).strip()]
    next_steps: List[str] = []
    for item in open_items + list(extracted.get("next_steps") or []):
        _add_unique(next_steps, item, limit=_MAX_LIST_ITEMS)

    prev_summary = str(task.get("summary") or "").strip()
    if len(prev_summary) > 700:
        prev_summary = prev_summary[:700].rstrip() + "…"

    lines = [
        "【目标】" + goal,
        "【约束】\n" + bullets(constraints[:8]),
        "【已确认决策】\n" + bullets(extracted.get("decisions") or []),
        "【失败原因】\n" + bullets(extracted.get("failures") or []),
        "【文件路径】\n" + bullets(extracted.get("paths") or []),
        "【下一步】\n" + bullets(next_steps),
    ]
    if extracted.get("points"):
        lines.append("【对话要点】\n" + bullets(extracted["points"]))
    if prev_summary:
        lines.append("【此前摘要】\n" + prev_summary)
    text = "\n".join(lines)
    if len(text) > _MAX_SUMMARY_CHARS:
        # 保留六类头部字段优先级更高：截掉尾部要点/此前摘要/低优先列表尾部
        text = text[:_MAX_SUMMARY_CHARS].rstrip() + "…"
    return text


class TaskCompressor:
    """当前任务历史压缩器（同步、可并发锁保护、幂等指针推进）。"""

    def __init__(self, config, task_store, workspace: Optional[TaskWorkspace] = None,
                 tokenizer=None) -> None:
        self.config = config
        self.tasks = task_store
        self.workspace = workspace or TaskWorkspace(config, task_store)
        self.tokenizer = tokenizer

    def _archive(self, tid: str, task: Dict[str, Any], snapshot: Dict[str, Any],
                 compressed_messages: List[Dict[str, Any]], meta: Dict[str, Any]) -> Result:
        ts = now_ts()
        name = "archive-%d-%s.json" % (ts, ids.new_id("", nbytes=4))
        try:
            path = paths.safe_task_path(self.config, tid, "history", name)
        except paths.PathEscaped as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        archive_rel = self.config.rel("tasks", tid, "history", name)
        payload = {
            "schema_version": COMPRESSION_SCHEMA_VERSION,
            "task_id": tid,
            "created_at": ts,
            "reason": meta.get("reason") or "history_budget_exceeded",
            "compressed_range": {"from": meta.get("from"), "to": meta.get("to")},
            "full_task": task,
            "full_snapshot": snapshot,
            "compressed_messages": compressed_messages,
            "summary_before_compress": str(task.get("summary") or ""),
        }
        try:
            with atomic.locked(path):
                atomic.atomic_write_json(path, payload)
        except OSError as exc:
            return fail(
                "IO_FAILED", "压缩前完整记录落盘失败，已中止压缩: %s" % exc,
                details={"task_id": tid, "operation": "archive_history"},
            )
        return ok({"archive_path": archive_rel})

    def compress(self, task_id: Any, *, reason: str = "history_budget_exceeded",
                 cut_index: Optional[int] = None, keep_recent: int = 2) -> Result:
        """压缩当前任务 [compressed_upto, cut_index) 的消息并推进指针。"""
        try:
            tid = ids.validate_id(task_id, "task_id")
        except ids.InvalidId as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        if cut_index is not None and (
            not isinstance(cut_index, int) or isinstance(cut_index, bool) or cut_index < 0
        ):
            return fail("INVALID_ARGUMENT", "cut_index 必须是非负整数或 null")
        good, task, err = self.tasks.get(tid)
        if not good:
            return False, None, err
        good, loaded, serr = self.workspace.load_snapshot(tid)
        if not good:
            if serr and serr.get("code") == "NOT_FOUND":
                return ok({"compressed": False, "task_id": tid, "reason": "no_history"})
            return False, None, serr
        snapshot = loaded.get("snapshot") if isinstance(loaded, dict) else None
        if not isinstance(snapshot, dict):
            return fail("IO_FAILED", "快照结构损坏，无法压缩", details={"task_id": tid})
        dialogue = snapshot.get("dialogue")
        if not isinstance(dialogue, list):
            dialogue = []
        try:
            start = int(snapshot.get("compressed_upto") or 0)
        except (TypeError, ValueError):
            start = 0
        start = max(0, min(start, len(dialogue)))
        if start >= len(dialogue):
            return ok({"compressed": False, "task_id": tid, "reason": "nothing_to_compress",
                       "compressed_upto": start})
        if cut_index is None:
            keep = max(0, int(keep_recent))
            if len(dialogue) - start <= keep:
                return ok({"compressed": False, "task_id": tid,
                           "reason": "nothing_to_compress", "compressed_upto": start})
            cut = max(start + 1, len(dialogue) - keep)
        else:
            cut = int(cut_index)
        cut = max(start + 1, min(cut, len(dialogue)))
        prefix = dialogue[start:cut]
        valid_prefix = [m for m in prefix if isinstance(m, dict)]

        # 1) 压缩前完整记录先落盘（失败即中止，不改任务/快照）
        good, archived, aerr = self._archive(
            tid, task, snapshot, valid_prefix,
            {"reason": reason, "from": start, "to": cut},
        )
        if not good:
            return False, None, aerr
        archive_path = archived["archive_path"]

        # 2) 结构化摘要（保留目标/约束/决策/失败/路径/下一步）
        extracted = extract_from_messages(valid_prefix)
        new_summary = build_compressed_summary(task, valid_prefix, extracted)
        if self.tokenizer is not None:
            try:
                new_summary = self.tokenizer.truncate(new_summary,
                                                     max(200, _MAX_SUMMARY_CHARS // 2))
            except Exception:  # noqa: BLE001 - 计数失败不阻塞压缩
                pass

        # 3) 先更新任务摘要（乐观锁重试），再推进快照指针
        updated_task = None
        for _ in range(5):
            good, cur, gerr = self.tasks.get(tid)
            if not good:
                return False, None, gerr
            if str(cur.get("summary") or "") == new_summary:
                updated_task = cur
                break
            good, updated_task, uerr = self.tasks.update(
                tid, summary=new_summary, expected_version=cur["version"]
            )
            if good:
                break
            if uerr and uerr.get("code") == "CONFLICT":
                continue
            return False, None, uerr

        new_snap = dict(snapshot)
        new_snap["schema_version"] = SNAPSHOT_SCHEMA_VERSION
        new_snap["task_id"] = tid
        new_snap["dialogue"] = dialogue  # 完整对话保留，不删除、不截断
        new_snap["compressed_upto"] = cut
        compressions = new_snap.get("compressions")
        if not isinstance(compressions, list):
            compressions = []
        compressions.append({
            "at": now_ts(),
            "from": start,
            "to": cut,
            "messages": len(valid_prefix),
            "archive_path": archive_path,
            "reason": reason,
        })
        new_snap["compressions"] = compressions[-50:]
        # 把抽取到的决策/失败/路径/下一步合并进快照指针字段（去重）
        for key in ("decisions", "failures", "paths", "next_steps"):
            old_items = snapshot.get(key) if isinstance(snapshot.get(key), list) else []
            merged: List[str] = []
            for item in list(old_items) + list(extracted.get(key) or []):
                if isinstance(item, str) and item.strip() and item not in merged:
                    merged.append(item)
            new_snap[key] = merged[-40:]
        good, saved, saverr = self.workspace.save_snapshot(tid, new_snap)
        if not good:
            # 快照保存失败：尽力回滚任务摘要，原快照仍在（save_snapshot 原子写）
            try:
                self.tasks.update(tid, summary=str(task.get("summary") or ""))
            except Exception:  # noqa: BLE001
                pass
            return False, None, saverr

        good_s, task_after, _ = self.tasks.get(tid)
        return ok({
            "compressed": True,
            "task_id": tid,
            "from": start,
            "to": cut,
            "compressed_messages": len(valid_prefix),
            "kept_messages": len(dialogue) - cut,
            "archive_path": archive_path,
            "snapshot_path": saved.get("snapshot_path"),
            "summary": new_summary,
            "task_version": (task_after or updated_task or {}).get("version"),
            "reason": reason,
        })
