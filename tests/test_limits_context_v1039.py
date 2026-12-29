"""v1.0.39 上限/上下文截断/权限给满/输入框多行/按需设备信息回归测试。

覆盖：
  1) 预览与导入上限 100MB（Python 常量 + Android 端导入上限）
  2) 轮次默认 40（不再 16 截断）、可调 4~200；工具步数 80、可调 500
  3) 每轮上下文累计截断：旧工具输出 / 旧 tool_calls 参数按 token 预算压缩，最近保留
  4) 审批模式 full 给满权限：workspace.save 与 L2 exec 自动执行不再挂审批
  5) 手机屏幕参数改为 device.info 工具按需调用，不再每轮注入
  6) 每轮注入统计 contextStats / roundStats 上报
  7) 原生设置「上限与预算」页与输入框多行换行静态检查
"""

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "app/src/main/assets/linren/agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ai_chat = _load("linren_ai_chat_limits_test", AGENT_DIR / "linren_ai_chat.py")
ws = _load("linren_workspace_limits_test", AGENT_DIR / "linren_workspace.py")
from core.tools import workspace_adapter as adapter  # noqa: E402
from core.context.token_counter import TokenCounter  # noqa: E402


class _Headers(dict):
    def get(self, key, default=None):
        for k, v in self.items():
            if k.lower() == str(key).lower():
                return v
        return default


class FakeHandler:
    def __init__(self):
        self.headers = _Headers({"Authorization": "Bearer key", "X-Linren-Session": "default"})
        self.wfile = io.BytesIO()
        self.json_calls = []

    def _authorized(self, body=None):
        return True

    def _cors(self):
        pass

    def _json(self, obj, code=200):
        self.json_calls.append((obj, code))

    def send_response(self, code):
        pass

    def send_header(self, k, v):
        pass

    def end_headers(self):
        pass


def _events(handler):
    out = []
    for frame in handler.wfile.getvalue().decode("utf-8").split("\n\n"):
        for line in frame.split("\n"):
            if line.startswith("data:"):
                out.append(json.loads(line[5:].strip()))
    return out


class _DummyConfig:
    def __init__(self, home):
        self.home = Path(home)


class _FakeWorkspace:
    def __init__(self, base: Path):
        self.WORK = base / "work"
        self.INBOX = base / "inbox"
        self.PREVIEW = base / "preview"
        for d in (self.WORK, self.INBOX, self.PREVIEW):
            d.mkdir(parents=True, exist_ok=True)


def _setup_ws(base: Path):
    ws.WORK_BASE = base / "work"
    ws.INBOX_BASE = base / "inbox"
    ws.PREVIEW_BASE = base / "preview"
    ws.WORK, ws.INBOX, ws.PREVIEW = ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE
    for d in (ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE):
        d.mkdir(parents=True, exist_ok=True)
    (ws.WORK_BASE / "hello.txt").write_text("hello", encoding="utf-8")


class SizeLimitTests(unittest.TestCase):
    def test_python_limits_100mb(self):
        self.assertEqual(ws.MAX_IMPORT, 100 * 1024 * 1024)
        self.assertEqual(ws.PREVIEW_MAX_HTML_BYTES, 100 * 1024 * 1024)
        self.assertGreaterEqual(ws.PREVIEW_COPY_MAX_BYTES, 100 * 1024 * 1024)

    def test_native_import_limit_100mb(self):
        upload = (ROOT / "app/src/main/java/com/linren/terminal/LinrenUpload.kt").read_text(encoding="utf-8")
        self.assertIn("100L * 1024 * 1024", upload)
        self.assertIn("100MB 上限", upload)
        main = (ROOT / "app/src/main/java/com/linren/terminal/MainActivity.kt").read_text(encoding="utf-8")
        self.assertIn("PLUGIN_MAX_BYTES = 100L * 1024 * 1024", main)


class LimitClampTests(unittest.TestCase):
    def test_rounds_and_steps_defaults_and_caps(self):
        self.assertEqual(ai_chat.MAX_TOOL_ROUNDS, 40)
        self.assertEqual(ai_chat._clamp_max_rounds(None), 40)
        self.assertEqual(ai_chat._clamp_max_rounds(120), 120)
        self.assertEqual(ai_chat._clamp_max_rounds(9999), ai_chat.MAX_TOOL_ROUNDS_CAP)
        self.assertEqual(ai_chat._clamp_max_rounds(0), 1)
        self.assertEqual(ai_chat.MAX_TOOL_STEPS, 80)
        self.assertEqual(ai_chat._clamp_max_steps(None), 80)
        self.assertEqual(ai_chat._clamp_max_steps(9999), ai_chat.MAX_TOOL_STEPS_CAP)
        self.assertEqual(ai_chat._clamp_tool_result_chars(10), 500)
        self.assertEqual(ai_chat._clamp_tool_result_chars(999999), ai_chat.MAX_TOOL_RESULT_CHARS_CAP)
        self.assertEqual(ai_chat._clamp_context_budget(1), 8000)
        self.assertEqual(ai_chat._clamp_context_budget(999999), 128000)


class ContextTrimTests(unittest.TestCase):
    def test_trim_old_tool_outputs_and_old_tool_call_args(self):
        messages = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "做一个页面"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "c1", "type": "function",
                 "function": {"name": "workspace.save",
                              "arguments": json.dumps({"rel": "a.html", "content": "x" * 30000})}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "ok " + "y" * 5000},
            {"role": "assistant", "content": "第一步完成"},
        ]
        task = {"contextBudgetTokens": 8000}
        tools_tokens = TokenCounter().count_text(json.dumps(ai_chat.TOOLS, ensure_ascii=False))
        before = ai_chat._context_token_parts(messages, tools_tokens)["totalTokens"]
        stats = ai_chat._trim_round_context(messages, task, keep_recent_tools=1)
        after = ai_chat._context_token_parts(messages, tools_tokens)["totalTokens"]
        self.assertLess(after, before)
        self.assertTrue(stats["trimmed"] >= 1)
        self.assertLessEqual(stats["totalTokens"], 8000)
        self.assertIn("截断", messages[3]["content"])
        # 旧 assistant tool_calls 参数被压成合法小 JSON，仍保留 rel 等关键字段
        args = messages[2]["tool_calls"][0]["function"]["arguments"]
        compacted = json.loads(args)
        self.assertTrue(compacted.get("_omitted"))
        self.assertEqual(compacted.get("rel"), "a.html")
        # 最近一条工具结果保持原文
        self.assertTrue(messages[3]["content"].startswith("[早期工具输出已压缩省略") or len(messages[3]["content"]) < 5100)

    def test_keep_recent_tool_full_when_within_budget(self):
        messages = [
            {"role": "user", "content": "hi"},
            {"role": "tool", "content": "recent tool result " + "z" * 300},
        ]
        stats = ai_chat._trim_round_context(messages, {"contextBudgetTokens": 32000})
        self.assertEqual(stats["trimmed"], 0)
        self.assertIn("recent tool result", messages[1]["content"])

    def test_context_stats_breakdown(self):
        messages = [
            {"role": "system", "content": "sys prompt"},
            {"role": "system", "content": "【环境与终端约定】会话=default。"},
            {"role": "user", "content": "你好"},
            {"role": "tool", "content": "result"},
            {"role": "assistant", "content": "hi"},
        ]
        parts = ai_chat._context_token_parts(messages, 123)
        for key in ("systemPrompt", "snapshot", "hostEnv", "previewFeedback",
                    "history", "toolMessages", "toolsSchema", "totalTokens"):
            self.assertIn(key, parts)
        self.assertEqual(parts["hostEnv"], 0)
        self.assertEqual(parts["toolsSchema"], 123)
        self.assertGreater(parts["totalTokens"], parts["toolsSchema"])


class ApprovalModeTests(unittest.TestCase):
    def test_full_mode_allows_everything(self):
        task = {"approvalMode": "full"}
        self.assertFalse(ai_chat._approval_required(task, "workspace.save"))
        self.assertFalse(ai_chat._approval_required(task, "exec"))
        self.assertFalse(ai_chat._approval_required(task, "system.recover"))

    def test_session_mode_and_always(self):
        with tempfile.TemporaryDirectory() as tmp:
            old_home = os.environ.get("LINREN_HOME")
            os.environ["LINREN_HOME"] = tmp
            try:
                task = {"approvalMode": "session", "sessionAllowedTools": ["workspace.save"]}
                self.assertFalse(ai_chat._approval_required(task, "workspace.save"))
                self.assertTrue(ai_chat._approval_required(task, "system.recover"))
                self.assertTrue(ai_chat._approval_required({"approvalMode": "always"}, "workspace.save"))
            finally:
                if old_home is None:
                    os.environ.pop("LINREN_HOME", None)
                else:
                    os.environ["LINREN_HOME"] = old_home


class DeviceInfoToolTests(unittest.TestCase):
    def test_device_info_on_demand(self):
        res = adapter.dispatch("device.info", {}, {
            "host_screen": {"widthDp": 360, "heightDp": 655, "densityDpi": 420, "androidSdk": 36},
        })
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["data"]["widthDp"], 360)
        self.assertEqual(res["data"]["heightDp"], 655)
        self.assertIn("40px", res["data"]["viewportNote"])

    def test_device_info_unavailable_without_context(self):
        res = adapter.dispatch("device.info", {}, {})
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"]["code"], "unavailable")

    def test_no_per_round_host_injection_in_source(self):
        src = (AGENT_DIR / "linren_ai_chat.py").read_text(encoding="utf-8")
        self.assertNotIn("def _inject_host_env", src)
        self.assertNotIn("_inject_host_env(messages", src)
        self.assertIn('"device.info"', src)


class LoopIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        self.home.mkdir(parents=True)
        _setup_ws(self.base)
        adapter.set_workspace_module(ws)
        self.cfg = _DummyConfig(self.home)
        self.prep_patch = mock.patch.object(ai_chat, "_prepared_for_task", side_effect=self._prep)
        self.cfg_patch = mock.patch("core.config.Config.load", return_value=self.cfg)
        self.prep_patch.start()
        self.cfg_patch.start()

    def tearDown(self):
        self.prep_patch.stop()
        self.cfg_patch.stop()
        adapter.set_workspace_module(None)
        self.tmp.cleanup()

    def _prep(self, config, task):
        return True, {
            "messages": [{"role": "system", "content": "sys"},
                         {"role": "user", "content": task.get("userInput") or "hi"}],
            "task_id": "default", "kind": "main",
            "user_input": task.get("userInput") or "hi",
            "trace_id": "trace-limits", "token_estimate": 12,
            "cache": {"static_prefix_hash": "abc", "token_hits": 0},
        }, None

    def _run(self, body, upstream):
        handler = FakeHandler()
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_chat(
                handler, body, base="http://upstream.invalid/v1",
                exec_fn=lambda *a, **k: {"ok": True, "exitCode": 0, "stdout": "", "stderr": ""},
                classify_fn=lambda c: "L0",
                tool_context={},
            )
        return handler

    def test_default_allows_more_than_16_rounds(self):
        payloads = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            payloads.append(payload)
            n = len(payloads)
            if n <= 18:
                return {"content": "", "tool_calls": [{
                    "id": "c%d" % n, "type": "function",
                    "function": {"name": "workspace.list",
                                 "arguments": json.dumps({"dest": "work"})}}], "usage": {}}
            return {"content": "完成。", "tool_calls": [], "usage": {}}

        handler = self._run({"model": "m", "taskId": "ai_many_rounds", "linren": {
            "kind": "main", "task_id": "default", "session_id": "default",
            "user_input": "生成一个简单 HTML"}}, upstream)
        evs = _events(handler)
        self.assertEqual(evs[-1]["state"], "DONE", evs[-1])
        self.assertGreaterEqual(len(payloads), 19)
        task = json.loads((self.home / "ai_tasks" / "ai_many_rounds.json").read_text(encoding="utf-8"))
        self.assertGreaterEqual(task["rounds"], 18)
        self.assertEqual(task["maxRounds"], 40)
        # 每轮 token 统计已记录，且 done 事件带 contextStats
        self.assertTrue(task.get("roundStats"))
        self.assertIn("totalTokens", evs[-1].get("contextStats") or {})

    def test_full_mode_skips_save_approval_and_limits_persisted(self):
        payloads = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            payloads.append(payload)
            if len(payloads) == 1:
                return {"content": "", "tool_calls": [{
                    "id": "s1", "type": "function",
                    "function": {"name": "workspace.save",
                                 "arguments": json.dumps({"rel": "a.html", "content": "<h1>Hi</h1>", "dest": "work"})}}],
                        "usage": {}}
            return {"content": "已写入。", "tool_calls": [], "usage": {}}

        handler = self._run({
            "model": "m", "taskId": "ai_full", "approvalMode": "full",
            "maxToolSteps": 120, "maxToolResultChars": 8000, "contextBudgetTokens": 64000,
            "linren": {"kind": "main", "task_id": "default", "session_id": "default",
                       "user_input": "写页面"},
        }, upstream)
        evs = _events(handler)
        self.assertEqual([e for e in evs if e["type"] == "approval"], [])
        self.assertEqual(evs[-1]["state"], "DONE", evs[-1])
        self.assertTrue((ws.WORK_BASE / "a.html").is_file())
        task = json.loads((self.home / "ai_tasks" / "ai_full.json").read_text(encoding="utf-8"))
        self.assertEqual(task["approvalMode"], "full")
        self.assertEqual(task["maxToolSteps"], 120)
        self.assertEqual(task["maxToolResultChars"], 8000)
        self.assertEqual(task["contextBudgetTokens"], 64000)


class NativeUiStaticTests(unittest.TestCase):
    def _read(self, rel):
        return (ROOT / rel).read_text(encoding="utf-8")

    def test_chat_input_multiline_wrap(self):
        home = self._read("app/src/main/java/com/linren/terminal/LinrenHome.kt")
        seg = home[home.index("private fun Footer("):]
        seg = seg[:seg.index("private fun PlusMenu(")]
        self.assertIn("singleLine = false", seg)
        self.assertIn("maxLines = 6", seg)
        self.assertIn("heightIn(min = 36.dp, max = 132.dp)", seg)
        self.assertNotIn("ImeAction.Send", seg)

    def test_settings_limits_page_and_wiring(self):
        settings = self._read("app/src/main/java/com/linren/terminal/LinrenSettings.kt")
        for token in ("上限与预算", '"limits" -> LimitsPage(state)', "private fun LimitsPage",
                      "最大工具轮次", "上下文累计预算", "权限给满", "重任务高强度一键给满",
                      "state.updateLimits("):
            self.assertIn(token, settings, token)
        home = self._read("app/src/main/java/com/linren/terminal/LinrenHome.kt")
        self.assertIn("fun updateLimits(", home)
        self.assertIn("maxToolSteps = c.maxToolSteps", home)
        self.assertIn("contextBudgetTokens = c.contextBudgetTokens", home)
        store = self._read("app/src/main/java/com/linren/terminal/LinrenStore.kt")
        for token in ("maxToolSteps: Int = 80", "maxToolResultChars: Int = 8000",
                      "contextBudgetTokens: Int = 32000", "maxCommandChars: Int = 16000",
                      "maxParallelTools: Int = 8", "maxOutputTokens: Int = 8192"):
            self.assertIn(token, store, token)
        backend = self._read("app/src/main/java/com/linren/terminal/LinrenChatBackend.kt")
        self.assertIn('put("maxToolSteps", cfg.maxToolSteps)', backend)
        self.assertIn('put("contextBudgetTokens", cfg.contextBudgetTokens)', backend)


if __name__ == "__main__":
    unittest.main()
