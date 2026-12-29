"""R15 ResourceIndex：允许范围内的资源元数据索引（工单 7.5 / 8.9）。

* 只索引 ``config.resource_roots`` 下的文件，不递归扫全盘；
* 排除 .git/、缓存/临时、二进制/压缩包/媒体、超大文件；
* ``index.json`` 只存元数据与内容版本，不存正文；
* ``refresh`` 增量更新，单个文件异常记录后继续；索引损坏可重建，不删范围外原文件。
"""

from __future__ import annotations

import json
import os
import time
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Set, Tuple

from .. import atomic, ids
from .. import paths as path_utils
from ..errors import Result, fail, ok
from .token_counter import TokenCounter

INDEX_SCHEMA_VERSION = 1

EXCLUDED_DIRS = {
    ".git", ".hg", ".svn", "node_modules", "__pycache__", ".cache", "cache",
    "tmp", "temp", ".tmp", "context", "outputs",
}
EXCLUDED_EXTS = {
    ".png", ".jpg", ".jpeg", ".gif", ".webp", ".bmp", ".ico", ".tif", ".tiff",
    ".pdf", ".zip", ".tar", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".apk",
    ".jar", ".so", ".dll", ".exe", ".bin", ".o", ".a", ".class", ".pyc", ".pyo",
    ".mp3", ".mp4", ".mov", ".avi", ".mkv", ".wav", ".ogg", ".flac", ".webm",
    ".woff", ".woff2", ".ttf", ".otf", ".db", ".sqlite", ".sqlite3", ".img", ".iso",
}


def _is_excluded_name(name: str) -> bool:
    return (
        not name
        or name.startswith(".")
        or name.startswith(".tmp-")
        or name.startswith(".lock-")
        or name.endswith("~")
    )


def _purpose_for(name: str) -> str:
    """用途仅由文件名/类型派生，绝不在 index.json 中存正文。"""
    ext = Path(name).suffix.lower()
    kind = {
        ".md": "Markdown 文档", ".txt": "文本", ".json": "JSON 数据",
        ".csv": "CSV 表格", ".tsv": "TSV 表格", ".py": "Python 源码",
        ".js": "JavaScript 源码", ".sh": "Shell 脚本", ".log": "日志",
        ".html": "HTML 页面", ".css": "样式表", ".yaml": "YAML 配置",
        ".yml": "YAML 配置", ".xml": "XML 文档",
    }.get(ext, "文本资源")
    return "%s %s" % (kind, name)


class ResourceIndex:
    """资源索引的刷新 / 列表 / 单条读取。"""

    def __init__(self, config) -> None:
        self.config = config
        self.counter = TokenCounter()

    # ------------------------- 索引读写 -------------------------
    def _empty(self) -> Dict[str, Any]:
        return {
            "schema_version": INDEX_SCHEMA_VERSION,
            "updated_at": 0,
            "roots": list(self.config.resource_roots),
            "resources": {},
        }

    def _load(self) -> Tuple[Dict[str, Any], bool]:
        """返回 (index, corrupt)。损坏时返回空索引等待重建，不触碰任何原文件。"""
        path = self.config.context_index_file
        if not path.is_file():
            return self._empty(), False
        try:
            raw = json.loads(path.read_text(encoding="utf-8"))
            if not isinstance(raw, dict) or raw.get("schema_version") != INDEX_SCHEMA_VERSION:
                return self._empty(), True
            resources = raw.get("resources")
            if not isinstance(resources, dict):
                return self._empty(), True
            return raw, False
        except Exception:  # noqa: BLE001
            return self._empty(), True

    def _save(self, index: Dict[str, Any]) -> None:
        index["schema_version"] = INDEX_SCHEMA_VERSION
        index["roots"] = list(self.config.resource_roots)
        index["updated_at"] = int(time.time())
        atomic.atomic_write_json(self.config.context_index_file, index)

    # ------------------------- 扫描 -------------------------
    def _root_for(self, rel: str) -> Optional[Tuple[Path, Path]]:
        """把 home 相对路径解析到允许根内的绝对路径；不在允许范围返回 None。"""
        rel_norm = rel.replace("\\", "/").strip("/")
        try:
            candidate = path_utils.safe_join(self.config.home, rel_norm)
        except path_utils.PathEscaped:
            return None
        for root in self.config.resource_root_dirs():
            root_real = Path(os.path.realpath(str(root)))
            if path_utils.is_within(root_real, candidate):
                return root_real, candidate
        return None

    def _entry_for(self, rel: str, file_path: Path) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
        try:
            st = file_path.stat()
        except OSError as exc:
            return None, str(exc)
        if st.st_size > self.config.index_max_file_bytes:
            return None, None
        name = file_path.name
        if _is_excluded_name(name):
            return None, None
        if file_path.suffix.lower() in EXCLUDED_EXTS:
            return None, None
        try:
            data = file_path.read_bytes()
        except OSError as exc:
            return None, str(exc)
        if b"\x00" in data[:4096]:
            return None, None  # 二进制不索引
        version = ids.content_hash(data, length=16)
        purpose = _purpose_for(name)
        return {
            "resource_id": rel,
            "path": rel,
            "kind": "text",
            "name": name,
            "size": int(len(data)),
            "mtime": int(st.st_mtime),
            "updated_at": int(st.st_mtime),
            "version": version,
            "purpose": purpose,
        }, None

    def _scan_dir(self, root_real: Path, base_rel: str, scan_root: Path,
                  errors: List[Dict[str, str]]) -> List[str]:
        """扫描目录下允许文件，返回 home 相对的 resource_id 列表。"""
        found: List[str] = []
        try:
            walker = os.walk(scan_root, followlinks=False)
        except OSError as exc:
            errors.append({"path": base_rel, "error": str(exc)})
            return found
        for dirpath, dirnames, filenames in walker:
            dirnames[:] = sorted(
                d for d in dirnames
                if d not in EXCLUDED_DIRS and not d.startswith(".") and not (Path(dirpath) / d).is_symlink()
            )
            for fn in sorted(filenames):
                if _is_excluded_name(fn):
                    continue
                full = Path(dirpath) / fn
                if full.is_symlink():
                    continue
                try:
                    rel_home = path_utils.relative_to(self.config.home, full)
                except path_utils.PathEscaped:
                    continue
                found.append(rel_home)
        return found

    # ------------------------- 公开接口 -------------------------
    def refresh(self, paths: Optional[Iterable[str]] = None) -> Result:
        """增量刷新：``paths=None`` 扫描所有允许根；否则只处理指定相对路径。"""
        try:
            with atomic.locked(self.config.context_index_file):
                index, corrupt = self._load()
                resources: Dict[str, Dict[str, Any]] = dict(index.get("resources") or {})
                errors: List[Dict[str, str]] = []
                seen: Set[str] = set()
                changed = 0
                unchanged = 0
                removed = 0
                scanned = False
                if paths is None:
                    scanned = True
                    for root in self.config.resource_root_dirs():
                        root_real = Path(os.path.realpath(str(root)))
                        if not root_real.is_dir() or root_real.is_symlink():
                            continue
                        rels = self._scan_dir(root_real, self.config.rel(root_real.name), root_real, errors)
                        for rel in rels:
                            seen.add(rel)
                else:
                    if isinstance(paths, (str, bytes)):
                        paths = [paths]
                    for raw in list(paths):
                        try:
                            rel = path_utils.validate_relative_path(str(raw), field="path")
                        except path_utils.PathEscaped as exc:
                            return fail("INVALID_ARGUMENT", str(exc))
                        resolved = self._root_for(rel)
                        if resolved is None:
                            return fail("INVALID_ARGUMENT", "路径不在允许范围内: %s" % rel)
                        _root_real, full = resolved
                        if not full.exists():
                            continue
                        if full.is_file() and not full.is_symlink():
                            seen.add(rel)
                        elif full.is_dir() and not full.is_symlink():
                            scanned = True
                            rels = self._scan_dir(_root_real, rel, full, errors)
                            for item in rels:
                                seen.add(item)
                # 处理 seen 中的每个资源
                for rel in sorted(seen):
                    resolved = self._root_for(rel)
                    if resolved is None:
                        continue
                    _root, full = resolved
                    if not full.is_file() or full.is_symlink():
                        continue
                    entry, err = self._entry_for(rel, full)
                    if err:
                        errors.append({"path": rel, "error": err[:160]})
                        continue
                    if entry is None:
                        # 被排除（超大/二进制/临时）→ 若旧索引里有则移除
                        if rel in resources:
                            resources.pop(rel, None)
                            removed += 1
                        continue
                    old = resources.get(rel)
                    if old and old.get("version") == entry["version"] and old.get("size") == entry["size"]:
                        unchanged += 1
                        continue
                    entry["indexed_at"] = int(time.time())
                    resources[rel] = entry
                    changed += 1
                # 清理不存在的条目
                if scanned:
                    for rel in list(resources.keys()):
                        if rel not in seen:
                            resources.pop(rel, None)
                            removed += 1
                # 路径限定刷新：显式路径已不存在则移除精确条目
                if not scanned and paths is not None:
                    for raw in list(paths):
                        try:
                            rel = path_utils.validate_relative_path(str(raw), field="path")
                        except path_utils.PathEscaped:
                            continue
                        resolved = self._root_for(rel)
                        if resolved is not None and not resolved[1].exists() and rel in resources:
                            resources.pop(rel, None)
                            removed += 1
                index["resources"] = {k: resources[k] for k in sorted(resources)}
                self._save(index)
                return ok({
                    "indexed": changed,
                    "unchanged": unchanged,
                    "removed": removed,
                    "total": len(resources),
                    "errors": errors,
                    "rebuilt_from_corrupt": bool(corrupt),
                    "index_path": self.config.rel("context", "index.json"),
                })
        except OSError as exc:
            return fail("IO_FAILED", "索引刷新失败: %s" % exc,
                        details={"index_path": self.config.rel("context", "index.json")})

    def list(self, *, prefix: Optional[str] = None) -> Result:
        if prefix is not None and not isinstance(prefix, str):
            return fail("INVALID_ARGUMENT", "prefix 必须是字符串")
        index, corrupt = self._load()
        items = []
        for rid in sorted((index.get("resources") or {}).keys()):
            if prefix and not rid.startswith(prefix):
                continue
            items.append(index["resources"][rid])
        return ok({
            "resources": items,
            "count": len(items),
            "rebuilt_from_corrupt": bool(corrupt),
        })

    def get(self, resource_id: Any) -> Result:
        try:
            rid = path_utils.validate_relative_path(resource_id, field="resource_id")
        except path_utils.PathEscaped as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        index, _corrupt = self._load()
        entry = (index.get("resources") or {}).get(rid)
        if not entry:
            return fail("NOT_FOUND", "资源不在索引中: %s" % rid)
        return ok(dict(entry))

    def remove(self, resource_id: Any) -> Result:
        try:
            rid = path_utils.validate_relative_path(resource_id, field="resource_id")
        except path_utils.PathEscaped as exc:
            return fail("INVALID_ARGUMENT", str(exc))
        with atomic.locked(self.config.context_index_file):
            index, _ = self._load()
            resources = dict(index.get("resources") or {})
            existed = resources.pop(rid, None) is not None
            index["resources"] = resources
            self._save(index)
        return ok({"resource_id": rid, "removed": existed})
