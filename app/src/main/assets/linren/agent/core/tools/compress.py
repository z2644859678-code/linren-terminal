# -*- coding: utf-8 -*-
"""工具结果压缩（结果压缩策略）。

核心：不要把命令的原始 stdout/stderr 整段喂回大模型，只挑它做下一步决策真正需要的信息：
  1) 归一化：去 ANSI 转义、丢掉 \\r 进度覆写只留最后状态、去控制字符、压掉连续空行；
  2) 去噪：过滤进度条/纯分隔线等噪声行；
  3) 折叠：连续重复行只保留一行并标注重复次数；
  4) 截断策略：保留「开头几行 + 命中关键词的关键行（error/fail/traceback/未找到…） + 末尾几行」，
     中间标注省略行数，最后附原始→压缩后的行数/字符数统计；
  5) 结构化结果（JSON）：压缩超长字符串字段后紧凑序列化，超预算再走上面规则。

压缩强度：
  smart  —— 默认。适度保留上下文，去掉噪声与重复。
  max    —— 更激进：更少首尾行、更少关键行，适合超长构建/安装日志。
  off    —— 关闭压缩：仅按上限硬截断（保持旧行为）。
"""
from __future__ import annotations

import json
import re
from typing import Any, Dict, List, Tuple

LEVELS = ("smart", "max", "off")
DEFAULT_LEVEL = "smart"

# CSI / OSC / 其他 ANSI 序列
_ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[ -/]*[@-~]|\x1b\][^\x07]*(?:\x07|\x1b\\)|\x1b[@-Z\\-_]")
_CTRL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# 进度条 / 纯装饰行（去掉它们不影响模型决策）
_PROGRESS_RE = re.compile(
    r"^\s*(?:\[[#=.\->_\s]+\]|#{3,}|={3,}|-{4,}|\*{4,})\s*"
    r"(?:\d{1,3}(?:\.\d+)?\s*%)?\s*$"
)
_PERCENT_LINE_RE = re.compile(r"^\s*\d{1,3}(?:\.\d+)?\s*%\s*(?:\|.*)?$")
_DOWNLOAD_LINE_RE = re.compile(r"^\s*(?:Downloading|Fetching|Receiving|Resolving|Building wheel|Collecting)\b.*\b\d{1,3}%", re.I)

# 命中即视为“下一步决策要用的关键行”
_KEY_RE = re.compile(
    r"(error|exception|traceback|fail(?:ed|ure|s)?\b|fatal|panic|denied|permission|not found|no such file|"
    r"cannot|could not|invalid|syntaxerror|assert(?:ion)?|warning|warn\b|timed? ?out|timeout|refused|unreachable|"
    r"segmentation|killed|oom|exit (?:code )?[1-9]|returned non-zero|"
    r"失败|错误|异常|拒绝|未找到|找不到|超时|无法|缺少|不存在|不支持)",
    re.I,
)
_SUMMARY_RE = re.compile(r"(\b\d+ (?:passed|failed|skipped|errors?)\b|tests? (?:passed|failed)|✓|✗|done\b|success)", re.I)


def _clean_lines(text: str) -> List[str]:
    s = str(text or "").replace("\r\n", "\n")
    s = _ANSI_RE.sub("", s)
    raw_lines: List[str] = []
    for raw in s.split("\n"):
        if "\r" in raw:
            segs = [x for x in raw.split("\r") if x.strip()]
            raw = segs[-1] if segs else ""
        raw = _CTRL_RE.sub("", raw).rstrip()
        if "\t" in raw:
            raw = raw.replace("\t", "  ")
        raw_lines.append(raw)

    # 去噪 + 连续重复行折叠（>=3 次折叠为一条 + 次数说明）
    folded: List[str] = []
    i = 0
    n = len(raw_lines)
    while i < n:
        ln = raw_lines[i]
        if _is_noise(ln):
            i += 1
            continue
        j = i
        while j < n and raw_lines[j] == ln:
            j += 1
        rep = j - i
        if rep >= 3 and ln.strip():
            folded.append(ln)
            folded.append("… 同上重复 %d 次" % (rep - 1))
        else:
            folded.extend(raw_lines[i:j])
        i = j
    # 连续空行压成一行
    out: List[str] = []
    for ln in folded:
        if not ln.strip() and out and not out[-1].strip():
            continue
        out.append(ln)
    while out and not out[0].strip():
        out.pop(0)
    while out and not out[-1].strip():
        out.pop()
    return out


def _is_noise(line: str) -> bool:
    if not line.strip():
        return False
    if _PROGRESS_RE.match(line) or _PERCENT_LINE_RE.match(line) or _DOWNLOAD_LINE_RE.match(line):
        return True
    # 纯符号分隔线
    stripped = line.strip()
    if len(stripped) >= 4 and len(set(stripped)) == 1 and stripped[0] in "-=_*#~·.":
        return True
    return False


def _is_key(line: str) -> bool:
    if not line.strip():
        return False
    if _KEY_RE.search(line):
        return True
    return bool(_SUMMARY_RE.search(line))


def _build_view(lines: List[str], head_n: int, tail_n: int, key_n: int) -> str:
    n = len(lines)
    head = lines[:min(head_n, n)]
    tail_start = max(len(head), n - tail_n)
    tail = lines[tail_start:]
    mid_start, mid_end = len(head), tail_start
    keys: List[Tuple[int, str]] = []
    omitted = 0
    if mid_end > mid_start:
        cand = [(i, lines[i]) for i in range(mid_start, mid_end) if _is_key(lines[i])]
        if len(cand) > key_n:
            half = key_n // 2
            cand = cand[:half] + cand[-(key_n - half):]
        keys = cand
        omitted = max(0, (mid_end - mid_start) - len(keys))
    parts: List[str] = []
    parts.extend(head)
    if mid_end > mid_start:
        parts.append("… [省略 %d 行]" % omitted if omitted else "… [中间 %d 行]" % (mid_end - mid_start))
    if keys:
        parts.append("--- 关键行 ---")
        for i, ln in keys:
            parts.append("%d: %s" % (i + 1, ln[:240]))
    if tail:
        parts.append("--- 末尾 ---")
        parts.extend(tail)
    return "\n".join(parts)


def _char_window(s: str, limit: int) -> str:
    """单行超长内容（minified JS / base64 / 单行日志）：保留首尾字符窗口，中间标注省略。"""
    keep = max(20, limit - 90)
    head = max(20, int(keep * 0.62))
    tail = max(0, keep - head)
    omitted = len(s) - head - tail
    note = "\n… [省略 %d 字符] …\n" % omitted
    if tail <= 0:
        body = s[:head]
    else:
        body = s[:head] + note + s[-tail:]
    footer = "\n...[已截断] 原始 %d 字符 → 压缩后 %d 字符" % (len(s), len(body) + 1)
    out = body + footer
    return out[:limit] if len(out) > limit else out


def compress_text(text: str, max_chars: int = 1500, level: str = DEFAULT_LEVEL) -> str:
    """把原始输出压成 ≤ max_chars 的关键信息摘要。"""
    level = level if level in LEVELS else DEFAULT_LEVEL
    original = str(text or "")
    limit = max(200, int(max_chars or 1500))
    if level == "off":
        if len(original) <= limit:
            return original
        cut = max(0, limit - 32)
        return original[:cut] + "\n...[已截断 %d 字符]" % (len(original) - cut)

    lines = _clean_lines(original)
    joined = "\n".join(lines)
    if len(joined) <= limit:
        return joined
    # 极少数行但单行巨长：按字符窗口截，避免整行被硬切或重复
    if len(lines) <= 2 or max((len(x) for x in lines), default=0) > limit * 0.9:
        return _char_window(joined, limit)

    if level == "max":
        plans = [(4, 6, 6), (3, 4, 3), (2, 2, 1)]
    else:
        plans = [(8, 10, 10), (4, 6, 5), (2, 3, 2), (1, 1, 0)]
    body = ""
    for h, t, k in plans:
        body = _build_view(lines, h, t, k)
        if len(body) <= limit - 110:
            break

    footer = "\n...[已截断] 原始 %d 行 / %d 字符 → 压缩后 %d 字符（去噪去重、保留首尾与关键行）" % (
        len(original.split("\n")), len(original), len(body) + 60)
    budget = max(60, limit - len(footer))
    if len(body) > budget:
        body = body[: max(0, budget - 12)].rstrip() + "\n… [截断]"
    out = body + footer
    if len(out) > limit:
        out = out[: max(0, limit - 3)] + "…"
    return out


def _compress_strings(obj: Any, level: str, long_threshold: int = 700, inner_limit: int = 600) -> Any:
    if isinstance(obj, str):
        if len(obj) > long_threshold:
            return compress_text(obj, max_chars=inner_limit, level=level)
        return obj
    if isinstance(obj, dict):
        return {k: _compress_strings(v, level, long_threshold, inner_limit) for k, v in obj.items()}
    if isinstance(obj, list):
        # 长列表只保留前 40 项，其余折叠为一条提示
        keep = obj[:40]
        out = [_compress_strings(v, level, long_threshold, inner_limit) for v in keep]
        if len(obj) > 40:
            out.append({"_省略": "另有 %d 项未列出" % (len(obj) - 40)})
        return out
    return obj


def compress_payload(obj: Any, max_chars: int = 2000, level: str = DEFAULT_LEVEL) -> str:
    """结构化工具结果：紧凑 JSON；超预算时先压长字段，再按文本规则压缩。"""
    level = level if level in LEVELS else DEFAULT_LEVEL
    limit = max(200, int(max_chars or 2000))
    raw = json.dumps(obj, ensure_ascii=False)
    if level == "off":
        if len(raw) <= limit:
            return raw
        return raw[: max(0, limit - 24)] + "...[已截断]"
    compact = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    if len(compact) <= limit:
        return compact
    pruned = _compress_strings(obj, level)
    compact2 = json.dumps(pruned, ensure_ascii=False, separators=(",", ":"))
    if len(compact2) <= limit:
        return compact2
    return compress_text(compact2, max_chars=limit, level=level)


def is_noise_line(line: str) -> bool:
    return _is_noise(line)


def key_line(line: str) -> bool:
    return _is_key(line)
