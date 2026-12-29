"""R15 基座配置（工单 9）。

* ``LINREN_HOME`` 可经环境变量 / 构造参数注入；唯一默认值只出现在本文件。
* 配置键统一英文；预算为初始值，可用配置文件或环境变量校准。
* 所有磁盘路径都由本模块从 home 派生，业务模块禁止自行硬编码绝对路径。
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

# 仅作为未配置 LINREN_HOME 时的兜底默认值（工单 8.2）；其它模块一律经 Config 取路径。
DEFAULT_LINREN_HOME = "/root/.linren"

DEFAULT_CONTEXT_BUDGET = {
    "always": 800,
    "task_working_set": 4000,
    "max_request": 32000,
}
DEFAULT_TOOL_INLINE_OUTPUT_BYTES = 4096
DEFAULT_L1_SUMMARY_MAX_TOKENS = 2000
DEFAULT_INDEX_MAX_FILE_BYTES = 1024 * 1024
DEFAULT_CONFIG_REL = "config/context.json"
DEFAULT_LEGACY_SESSIONS_REL = "work/sessions"
DEFAULT_CACHE_STATS_WINDOW = 100
DEFAULT_WARN_MEDIAN = 60000
DEFAULT_REJECT_PEAK = 100000
DEFAULT_AVAILABLE_TOOLS = (
    "exec",
    "workspace.list", "workspace.read", "workspace.save",
    "workspace.preview_html", "workspace.combine", "workspace.preview_report",
    "workspace.pack", "workspace.restore",
    "plugin.invoke", "runtime.status", "device.info", "system.recover", "search", "github",
)
DEFAULT_ENABLED_PLUGINS = ()


class ConfigError(ValueError):
    """配置值非法。"""


def _as_int(value: Any, name: str, *, minimum: int = 1) -> int:
    try:
        out = int(value)
    except (TypeError, ValueError):
        raise ConfigError("%s 必须为整数" % name)
    if out < minimum:
        raise ConfigError("%s 必须 >= %d" % (name, minimum))
    return out


def _as_bool(value: Any, name: str) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        low = value.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
    raise ConfigError("%s 必须为布尔值" % name)


def _clean_tool_list(value: Any, default: Iterable[str], name: str) -> List[str]:
    if value is None:
        return list(default)
    if isinstance(value, str):
        items = [x.strip() for x in value.replace(";", ",").split(",")]
    elif isinstance(value, (list, tuple, set)):
        items = [str(x).strip() for x in value]
    else:
        return list(default)
    cleaned: List[str] = []
    for item in items:
        if item and item not in cleaned:
            cleaned.append(item)
    return cleaned


def _safe_positive_int(value: Any, default: int, name: str) -> int:
    """R16 安全默认：缺失、非法、为 0/负数时回落代码内置默认值，不静默放行。"""
    if value is None:
        return default
    try:
        out = int(value)
    except (TypeError, ValueError):
        return default
    if out <= 0:
        return default
    return out


class Config:
    """上下文/任务核心的运行时配置。"""

    def __init__(
        self,
        *,
        home: Optional[str | Path] = None,
        context_budget: Optional[Dict[str, Any]] = None,
        tool_inline_output_bytes: int = DEFAULT_TOOL_INLINE_OUTPUT_BYTES,
        l1_summary_max_tokens: int = DEFAULT_L1_SUMMARY_MAX_TOKENS,
        compress_history: bool = True,
        compress_scope: str = "current_task",
        index_max_file_bytes: int = DEFAULT_INDEX_MAX_FILE_BYTES,
        resource_roots: Optional[Iterable[str]] = None,
        legacy_sessions_rel: str = DEFAULT_LEGACY_SESSIONS_REL,
        cache_stats_window: int = DEFAULT_CACHE_STATS_WINDOW,
        warn_median: Optional[int] = None,
        reject_peak: Optional[int] = None,
        available_tools: Optional[Iterable[str]] = None,
        enabled_plugins: Optional[Iterable[str]] = None,
        env: Optional[Dict[str, str]] = None,
    ) -> None:
        env = env if env is not None else os.environ
        if home is None:
            home = env.get("LINREN_HOME") or env.get("HUSK_LINREN_HOME") or DEFAULT_LINREN_HOME
        self.home: Path = Path(home).expanduser().resolve()

        raw_budget = dict(context_budget or {})
        # R16-03：warn_median / reject_peak 属上下文预算配置，但为保持 R15 的
        # context_budget 三键契约，单独解析为属性，不塞进公开 budget 字典。
        raw_warn_median = raw_budget.pop("warn_median", warn_median)
        raw_reject_peak = raw_budget.pop("reject_peak", reject_peak)
        budget: Dict[str, Any] = dict(DEFAULT_CONTEXT_BUDGET)
        if raw_budget:
            budget.update(raw_budget)
        # R16 安全默认：缺失/非法/为 0 一律回落代码内置默认值，不静默放行
        for key in ("always", "task_working_set", "max_request"):
            budget[key] = _safe_positive_int(
                budget.get(key), DEFAULT_CONTEXT_BUDGET[key], "context_budget.%s" % key)
        if budget["always"] > budget["max_request"]:
            raise ConfigError("context_budget.always 不能大于 max_request")
        self.context_budget: Dict[str, int] = {
            "always": int(budget["always"]),
            "task_working_set": int(budget["task_working_set"]),
            "max_request": int(budget["max_request"]),
        }
        self.warn_median = _safe_positive_int(
            raw_warn_median, DEFAULT_WARN_MEDIAN, "context_budget.warn_median")
        self.reject_peak = _safe_positive_int(
            raw_reject_peak, DEFAULT_REJECT_PEAK, "context_budget.reject_peak")
        self.tool_inline_output_bytes = _safe_positive_int(
            tool_inline_output_bytes, DEFAULT_TOOL_INLINE_OUTPUT_BYTES,
            "tool_inline_output_bytes")
        self.l1_summary_max_tokens = _as_int(
            l1_summary_max_tokens, "l1_summary_max_tokens", minimum=1
        )
        self.compress_history = bool(compress_history)
        if compress_scope != "current_task":
            raise ConfigError("compress_scope 仅支持 current_task（不得把多任务混成一份摘要）")
        self.compress_scope = compress_scope
        self.index_max_file_bytes = _as_int(
            index_max_file_bytes, "index_max_file_bytes", minimum=1
        )
        roots = list(resource_roots) if resource_roots is not None else ["work", "inbox"]
        cleaned: List[str] = []
        for rel in roots:
            rel_norm = str(rel).strip().replace("\\", "/").strip("/")
            if not rel_norm or rel_norm.startswith("/") or ".." in rel_norm.split("/"):
                raise ConfigError("resource_roots 必须是相对 LINREN_HOME 的安全相对路径: %r" % rel)
            if rel_norm not in cleaned:
                cleaned.append(rel_norm)
        self.resource_roots: List[str] = cleaned
        legacy = str(legacy_sessions_rel).strip().replace("\\", "/").strip("/")
        if not legacy or legacy.startswith("/") or ".." in legacy.split("/"):
            raise ConfigError("legacy_sessions_rel 必须是相对 LINREN_HOME 的安全相对路径")
        self.legacy_sessions_rel = legacy
        self.cache_stats_window = _safe_positive_int(
            cache_stats_window, DEFAULT_CACHE_STATS_WINDOW, "cache_stats_window")
        self.available_tools: List[str] = _clean_tool_list(
            available_tools, DEFAULT_AVAILABLE_TOOLS, "available_tools")
        self.enabled_plugins: List[str] = _clean_tool_list(
            enabled_plugins, DEFAULT_ENABLED_PLUGINS, "enabled_plugins")

        self.source: str = "defaults"
        self.config_version: str = self._derive_version()

    # ------------------------- 加载 -------------------------
    @classmethod
    def load(
        cls,
        home: Optional[str | Path] = None,
        *,
        env: Optional[Dict[str, str]] = None,
        config_file: Optional[str | Path] = None,
    ) -> "Config":
        """按 defaults < 配置文件 < 环境变量 合并加载。"""
        env = env if env is not None else os.environ
        cfg = cls(home=home, env=env)
        data: Dict[str, Any] = {}
        path = Path(config_file) if config_file else (cfg.home / DEFAULT_CONFIG_REL)
        if path.is_file():
            try:
                loaded = json.loads(path.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    data = loaded
            except Exception as exc:  # noqa: BLE001
                raise ConfigError("配置文件无法解析 %s: %s" % (path, exc))
        kwargs: Dict[str, Any] = {}
        budget = dict(DEFAULT_CONTEXT_BUDGET)
        if isinstance(data.get("context_budget"), dict):
            budget.update(data["context_budget"])
        env_budget = {
            "always": env.get("LINREN_CONTEXT_BUDGET_ALWAYS"),
            "task_working_set": env.get("LINREN_CONTEXT_BUDGET_TASK_WORKING_SET"),
            "max_request": env.get("LINREN_CONTEXT_BUDGET_MAX_REQUEST"),
            "warn_median": env.get("LINREN_CONTEXT_BUDGET_WARN_MEDIAN"),
            "reject_peak": env.get("LINREN_CONTEXT_BUDGET_REJECT_PEAK"),
        }
        for k, v in env_budget.items():
            if v not in (None, ""):
                budget[k] = v
        kwargs["context_budget"] = budget
        if "tool_inline_output_bytes" in data:
            kwargs["tool_inline_output_bytes"] = data["tool_inline_output_bytes"]
        if env.get("LINREN_TOOL_INLINE_OUTPUT_BYTES") not in (None, ""):
            kwargs["tool_inline_output_bytes"] = env["LINREN_TOOL_INLINE_OUTPUT_BYTES"]
        if "l1_summary_max_tokens" in data:
            kwargs["l1_summary_max_tokens"] = data["l1_summary_max_tokens"]
        if env.get("LINREN_L1_SUMMARY_MAX_TOKENS") not in (None, ""):
            kwargs["l1_summary_max_tokens"] = env["LINREN_L1_SUMMARY_MAX_TOKENS"]
        if "compress_history" in data:
            kwargs["compress_history"] = _as_bool(data["compress_history"], "compress_history")
        if "compress_scope" in data:
            kwargs["compress_scope"] = data["compress_scope"]
        if "index_max_file_bytes" in data:
            kwargs["index_max_file_bytes"] = data["index_max_file_bytes"]
        if "resource_roots" in data:
            kwargs["resource_roots"] = data["resource_roots"]
        if "legacy_sessions_rel" in data:
            kwargs["legacy_sessions_rel"] = data["legacy_sessions_rel"]
        if "available_tools" in data:
            kwargs["available_tools"] = data["available_tools"]
        if env.get("LINREN_AVAILABLE_TOOLS") not in (None, ""):
            kwargs["available_tools"] = env["LINREN_AVAILABLE_TOOLS"]
        if "enabled_plugins" in data:
            kwargs["enabled_plugins"] = data["enabled_plugins"]
        if env.get("LINREN_ENABLED_PLUGINS") not in (None, ""):
            kwargs["enabled_plugins"] = env["LINREN_ENABLED_PLUGINS"]
        if "cache_stats_window" in data:
            kwargs["cache_stats_window"] = data["cache_stats_window"]
        if env.get("LINREN_CACHE_STATS_WINDOW") not in (None, ""):
            kwargs["cache_stats_window"] = env["LINREN_CACHE_STATS_WINDOW"]
        out = cls(home=cfg.home, env=env, **kwargs)
        out.source = str(path) if path.is_file() else "defaults+env"
        return out

    def _derive_version(self) -> str:
        payload = json.dumps(
            {
                "context_budget": self.context_budget,
                "l1_summary_max_tokens": self.l1_summary_max_tokens,
                "compress_scope": self.compress_scope,
                "resource_roots": self.resource_roots,
            },
            sort_keys=True,
            ensure_ascii=False,
        )
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:12]

    # ------------------------- 派生预算 -------------------------
    @property
    def env_table_max_tokens(self) -> int:
        """常驻环境表上限：always 预算的一半（默认 400）。"""
        return self.context_budget["always"] // 2

    @property
    def capability_table_max_tokens(self) -> int:
        """常驻能力表上限：always 预算的一半（默认 400）。"""
        return self.context_budget["always"] - self.env_table_max_tokens

    # ------------------------- 路径 -------------------------
    def rel(self, *parts: str) -> str:
        """返回相对 LINREN_HOME 的 POSIX 路径（对外/给模型只暴露这种路径）。"""
        usable = [str(p).strip("/") for p in parts if str(p) not in ("", ".")]
        return "/".join(usable)

    @property
    def tasks_dir(self) -> Path:
        return self.home / "tasks"

    @property
    def cache_dir(self) -> Path:
        return self.home / "cache"

    @property
    def context_cache_dir(self) -> Path:
        return self.cache_dir / "context"

    @property
    def context_dir(self) -> Path:
        return self.home / "context"

    @property
    def context_index_file(self) -> Path:
        return self.context_dir / "index.json"

    @property
    def memory_file(self) -> Path:
        return self.home / "memory" / "MEMORY.md"

    @property
    def logs_dir(self) -> Path:
        return self.home / "logs"

    @property
    def events_log_file(self) -> Path:
        return self.logs_dir / "context_events.jsonl"

    @property
    def events_log_rel(self) -> str:
        return self.rel("logs", "context_events.jsonl")

    @property
    def context_env_state_file(self) -> Path:
        return self.context_dir / "env_state.json"

    @property
    def context_cache_stats_file(self) -> Path:
        return self.context_dir / "cache_stats.json"

    @property
    def work_dir(self) -> Path:
        return self.home / "work"

    @property
    def inbox_dir(self) -> Path:
        return self.home / "inbox"

    @property
    def legacy_sessions_dir(self) -> Path:
        return self.home / self.legacy_sessions_rel

    def resource_root_dirs(self) -> List[Path]:
        return [self.home / rel for rel in self.resource_roots]

    def task_dir(self, task_id: str) -> Path:
        return self.tasks_dir / task_id

    def task_file(self, task_id: str) -> Path:
        return self.task_dir(task_id) / "task.json"

    def snapshot_file(self, task_id: str) -> Path:
        return self.task_dir(task_id) / "snapshot.json"

    def snapshot_prev_file(self, task_id: str) -> Path:
        return self.task_dir(task_id) / "snapshot.prev.json"

    def outputs_dir(self, task_id: str) -> Path:
        return self.task_dir(task_id) / "outputs"

    def output_file(self, task_id: str, output_id: str) -> Path:
        return self.outputs_dir(task_id) / ("%s.txt" % output_id)

    def output_meta_file(self, task_id: str, output_id: str) -> Path:
        return self.outputs_dir(task_id) / ("%s.meta.json" % output_id)

    def output_rel(self, task_id: str, output_id: str) -> str:
        return self.rel("tasks", task_id, "outputs", "%s.txt" % output_id)

    def snapshot_rel(self, task_id: str) -> str:
        return self.rel("tasks", task_id, "snapshot.json")

    def task_rel(self, task_id: str) -> str:
        return self.rel("tasks", task_id, "task.json")

    def handoff_file(self, task_id: str) -> Path:
        return self.task_dir(task_id) / "handoff.md"

    def handoff_rel(self, task_id: str) -> str:
        return self.rel("tasks", task_id, "handoff.md")

    def cache_context_file(self, key: str) -> Path:
        return self.context_cache_dir / ("%s.json" % key)
