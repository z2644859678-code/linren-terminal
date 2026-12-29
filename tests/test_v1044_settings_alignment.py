# -*- coding: utf-8 -*-
"""v1.0.44 设置面板与预设真实对齐回归。

覆盖：
  1) 新默认值：回灌上限 8000、脚本字符上限 16000、并行只读 8、单轮输出 8192
  2) 新设置字段入任务与热调整：maxCommandChars / maxParallelTools / maxOutputTokens（含钳制）
  3) 脚本字符上限按任务设置生效（>8000 且 <=16000 的脚本可用；超限明确拒绝）
  4) 并行只读工具线程数遵循 maxParallelTools
  5) 上下文预算越大保留工具全文条数越多（32k→6 / 64k→8 / 96k→12）
  6) 原生设置页字段、说明文案、重任务预设与「当前生效」摘要真实对齐
"""
import importlib.util
import io
import json
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "app/src/main/assets/linren/agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, AGENT_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ai_chat = _load("linren_ai_chat_v1044", "linren_ai_chat.py")
from core.tools import workspace_adapter  # noqa: E402


class _Headers(dict):
    def get(self, key, default=None):
        for k, v in self.items():
            if k.lower() == str(key).lower():
                return v
        return default


class FakeHandler:
    def __init__(self, sid="default"):
        self.headers = _Headers({"Authorization": "Bearer key", "X-Linren-Session": sid})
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


class _DummyConfig:
    def __init__(self, home):
        self.home = Path(home)


def _prepared(user_input="hi"):
    return {
        "messages": [{"role": "system", "content": "sys"}, {"role": "user", "content": user_input}],
        "task_id": "default",
        "kind": "main",
        "user_input": user_input,
        "trace_id": "trace-test",
        "token_estimate": 12,
        "cache": {"static_prefix_hash": "abc", "token_hits": 0},
    }


class DefaultsAndClampsTests(unittest.TestCase):
    def test_python_defaults(self):
        self.assertEqual(ai_chat.MAX_TOOL_RESULT_CHARS, 8000)
        self.assertEqual(ai_chat.MAX_CMD_CHARS, 16000)
        self.assertEqual(ai_chat.MAX_PARALLEL_TOOLS, 8)
        self.assertEqual(ai_chat.DEFAULT_MAX_OUTPUT_TOKENS, 8192)

    def test_clamps(self):
        self.assertEqual(ai_chat._clamp_tool_result_chars(None), 8000)
        self.assertEqual(ai_chat._clamp_cmd_chars(1), 8000)
        self.assertEqual(ai_chat._clamp_cmd_chars(999999), 32000)
        self.assertEqual(ai_chat._clamp_cmd_chars("20000"), 20000)
        self.assertEqual(ai_chat._clamp_parallel_tools(0), 1)
        self.assertEqual(ai_chat._clamp_parallel_tools(99), 16)
        self.assertEqual(ai_chat._clamp_max_output_tokens(999999), 16384)

    def test_keep_recent_tools_scales_with_budget(self):
        self.assertEqual(ai_chat._keep_recent_tools_for(8000), 6)
        self.assertEqual(ai_chat._keep_recent_tools_for(32000), 6)
        self.assertEqual(ai_chat._keep_recent_tools_for(48000), 6)
        self.assertEqual(ai_chat._keep_recent_tools_for(64000), 8)
        self.assertEqual(ai_chat._keep_recent_tools_for(80000), 10)
        self.assertEqual(ai_chat._keep_recent_tools_for(96000), 12)
        self.assertEqual(ai_chat._keep_recent_tools_for(128000), 12)

    def test_exec_mode_note_uses_configured_parallel(self):
        note = ai_chat._exec_mode_note("batch", 12)
        self.assertIn("最多 12 条", note)
        self.assertIn("只读工具并行执行", note)


class OverridesTests(unittest.TestCase):
    def test_apply_limit_overrides_new_fields(self):
        task = {}
        changed = ai_chat._apply_limit_overrides(task, {
            "maxCommandChars": 25000,
            "maxParallelTools": 14,
            "maxOutputTokens": 4096,
        })
        self.assertEqual(changed["maxCommandChars"], 25000)
        self.assertEqual(changed["maxParallelTools"], 14)
        self.assertEqual(changed["maxOutputTokens"], 4096)
        self.assertEqual(task["maxCommandChars"], 25000)

        task2 = {}
        changed2 = ai_chat._apply_limit_overrides(task2, {
            "maxCommandChars": 999999,
            "maxParallelTools": 99,
            "maxOutputTokens": 999999,
        })
        self.assertEqual(changed2["maxCommandChars"], 32000)
        self.assertEqual(changed2["maxParallelTools"], 16)
        self.assertEqual(changed2["maxOutputTokens"], 16384)

    def test_task_tune_endpoint_persists_new_fields(self):
        tmp = tempfile.TemporaryDirectory()
        home = Path(tmp.name)
        cfg = _DummyConfig(home)
        tasks_dir = home / "ai_tasks"
        tasks_dir.mkdir(parents=True, exist_ok=True)
        (tasks_dir / "ai_tune.json").write_text(json.dumps({
            "taskId": "ai_tune", "sessionId": "default", "state": "RUNNING",
            "maxRounds": 40, "maxToolSteps": 80,
        }, ensure_ascii=False), encoding="utf-8")
        h = FakeHandler()
        with mock.patch("core.config.Config.load", return_value=cfg):
            ai_chat.handle_task_tune(h, {
                "taskId": "ai_tune", "maxCommandChars": 24000,
                "maxParallelTools": 10, "maxOutputTokens": 6000,
            })
        self.assertTrue(h.json_calls)
        obj, code = h.json_calls[-1]
        self.assertEqual(code, 200, obj)
        self.assertTrue(obj["ok"], obj)
        saved = json.loads((tasks_dir / "ai_tune.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["maxCommandChars"], 24000)
        self.assertEqual(saved["maxParallelTools"], 10)
        self.assertEqual(saved["maxOutputTokens"], 6000)
        tmp.cleanup()


class _LoopBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir(parents=True)
        self.cfg = _DummyConfig(self.home)
        self.exec_calls = []
        self._patches = [
            mock.patch("core.config.Config.load", return_value=self.cfg),
            mock.patch.object(ai_chat, "_prepared_for_task",
                              side_effect=lambda c, t: (True, _prepared(t.get("userInput") or "hi"), None)),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self.tmp.cleanup()

    def _exec(self, cmd, timeout, task_id, session_id):
        self.exec_calls.append(cmd)
        return {"ok": True, "exitCode": 0, "stdout": "done\n", "stderr": "", "durationMs": 3}

    def _run_tool_loop(self, body, tool_call):
        payloads = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            payloads.append(payload)
            if len(payloads) == 1:
                return {"content": "", "tool_calls": [tool_call], "usage": {}}
            return {"content": "完成", "tool_calls": [], "usage": {}}

        h = FakeHandler()
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_chat(h, body, base="http://upstream.invalid/v1",
                                exec_fn=self._exec, classify_fn=lambda c: "L1")
        return payloads

    def _body(self, task_id, extra=None):
        linren = {"kind": "main", "task_id": "default", "session_id": "default", "user_input": "跑任务"}
        body = {"model": "test-model", "taskId": task_id, "linren": linren}
        if extra:
            body.update(extra)
        return body


class TaskFieldWiringTests(_LoopBase):
    def test_chat_body_writes_new_limits_to_task(self):
        tc = {"id": "c1", "type": "function",
              "function": {"name": "exec", "arguments": json.dumps({"cmd": "echo hi"})}}
        self._run_tool_loop(self._body("ai_fields", {
            "maxCommandChars": 20000, "maxParallelTools": 12, "maxOutputTokens": 6144,
        }), tc)
        saved = json.loads((self.home / "ai_tasks" / "ai_fields.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["maxCommandChars"], 20000)
        self.assertEqual(saved["maxParallelTools"], 12)
        self.assertEqual(saved["maxOutputTokens"], 6144)

    def test_script_char_limit_uses_task_setting(self):
        script = "echo " + ("a" * 9000)  # 9005 字符：超过旧硬编码 8000，低于新默认 16000
        tc = {"id": "c1", "type": "function",
              "function": {"name": "exec", "arguments": json.dumps({"script": script})}}
        self._run_tool_loop(self._body("ai_long_cmd"), tc)
        self.assertEqual(len(self.exec_calls), 1)
        self.assertEqual(self.exec_calls[0], script)

    def test_script_over_char_limit_rejected(self):
        script = "echo " + ("b" * 18000)  # 18005 字符：超过默认 16000
        tc = {"id": "c1", "type": "function",
              "function": {"name": "exec", "arguments": json.dumps({"script": script})}}
        payloads = self._run_tool_loop(self._body("ai_too_long_cmd"), tc)
        self.assertEqual(self.exec_calls, [])
        tool_msgs = [m for m in payloads[1]["messages"] if m.get("role") == "tool"]
        self.assertIn("命令过长（上限 16000 字符", tool_msgs[-1]["content"])


class ParallelToolsTests(unittest.TestCase):
    def test_worker_pool_follows_max_parallel_tools(self):
        tmp = tempfile.TemporaryDirectory()
        home = Path(tmp.name)
        lock = threading.Lock()
        state = {"active": 0, "peak": 0}

        def fake_dispatch(name, args, ctx):
            with lock:
                state["active"] += 1
                state["peak"] = max(state["peak"], state["active"])
            time.sleep(0.08)
            with lock:
                state["active"] -= 1
            return {"ok": True, "data": {"files": []}}

        batch = [
            ({"id": "c%d" % i, "type": "function",
              "function": {"name": "workspace.list", "arguments": "{}"}}, "workspace.list", {}, "")
            for i in range(4)
        ]
        task = {"taskId": "ai_par", "sessionId": "default", "maxParallelTools": 2, "step": 0}
        messages = []
        events = []
        with mock.patch.object(workspace_adapter, "dispatch", side_effect=fake_dispatch):
            status = ai_chat._run_l0_batch_parallel(
                None, task, messages, home, _DummyConfig(home), events.append, None, None, batch)
        self.assertEqual(status, "CONTINUE")
        self.assertEqual(len(messages), 4)
        self.assertLessEqual(state["peak"], 2)
        self.assertGreaterEqual(state["peak"], 1)
        self.assertEqual(task["step"], 4)
        tmp.cleanup()


class NativeSettingsStaticTests(unittest.TestCase):
    def _read(self, rel):
        return (ROOT / rel).read_text(encoding="utf-8")

    def test_store_and_config_fields(self):
        store = self._read("app/src/main/java/com/linren/terminal/LinrenStore.kt")
        for token in ("maxToolResultChars: Int = 8000", "maxCommandChars: Int = 16000",
                      "maxParallelTools: Int = 8", "maxOutputTokens: Int = 8192",
                      'put("maxCommandChars", cfg.maxCommandChars)',
                      'put("maxParallelTools", cfg.maxParallelTools)',
                      'put("maxOutputTokens", cfg.maxOutputTokens)',
                      "limits_v1044_migrated", "legacyLimits && it <= 4000"):
            self.assertIn(token, store, token)
        cfg = self._read("app/src/main/java/com/linren/terminal/LinrenConfig.kt")
        for token in ("maxCommandChars: Int = 16000", "maxParallelTools: Int = 8",
                      "maxOutputTokens: Int = 8192", 'put("maxCommandChars", maxCommandChars)',
                      'o.optInt("maxCommandChars", 16000)'):
            self.assertIn(token, cfg, token)
        backend = self._read("app/src/main/java/com/linren/terminal/LinrenChatBackend.kt")
        for token in ('put("maxCommandChars", cfg.maxCommandChars)',
                      'put("maxParallelTools", cfg.maxParallelTools)',
                      'put("maxOutputTokens", cfg.maxOutputTokens)'):
            self.assertIn(token, backend, token)
        home = self._read("app/src/main/java/com/linren/terminal/LinrenHome.kt")
        for token in ("maxCommandChars: Int = config.maxCommandChars",
                      "maxParallelTools: Int = config.maxParallelTools",
                      "maxOutputTokens: Int = config.maxOutputTokens",
                      "maxCommandChars = maxCommandChars.coerceIn(8000, 32000)",
                      "maxParallelTools = maxParallelTools.coerceIn(1, 16)",
                      "maxOutputTokens = maxOutputTokens.coerceIn(512, 16384)",
                      'put("maxCommandChars", c.maxCommandChars)',
                      'put("maxOutputTokens", c.maxOutputTokens)'):
            self.assertIn(token, home, token)

    def test_limits_page_copy_and_preset(self):
        settings = self._read("app/src/main/java/com/linren/terminal/LinrenSettings.kt")
        for token in ("单次脚本字符上限", "并行只读工具数", "单轮最大输出 tokens",
                      "默认 8000", "默认 16000", "范围 8000–32000",
                      "顶层命令数", "96k 及以上保留 12 条",
                      'rounds = "200"', 'steps = "600"', 'inner = "200"',
                      'toolRes = "16000"', 'ctxBudget = "96000"', 'parallel = "16"',
                      'maxOut = "16384"', "state.setExecTimeout(1800, false)",
                      "1800s", "当前生效：", "cfg.maxCommandChars", "cfg.maxParallelTools",
                      "cfg.maxOutputTokens"):
            self.assertIn(token, settings, token)
        # 旧的不符文案必须清除
        for stale in ("压到 1600 字符", "最多 8 条", "最多执行的行数", "默认 4000"):
            self.assertNotIn(stale, settings, stale)


if __name__ == "__main__":
    unittest.main()
