"""v1.0.42 回归：取消标记不残留、长代码块不被扣住、思考过程流式、长命令心跳、续跑实时显示。"""
import importlib.util
import io
import json
import os
import sys
import tempfile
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


ai_chat = _load("linren_ai_chat_v1042", "linren_ai_chat.py")
agent = _load("linren_agent_v1042", "linren-agent.py")


class _Headers(dict):
    def get(self, key, default=None):
        for k, v in self.items():
            if k.lower() == str(key).lower():
                return v
        return default


class FakeHandler:
    def __init__(self):
        self.headers = _Headers({"Authorization": "Bearer key", "X-Linren-Session": "s1042"})
        self.wfile = io.BytesIO()

    def _authorized(self, body=None):
        return True

    def _cors(self):
        pass

    def _json(self, obj, code=200):
        pass

    def send_response(self, code):
        pass

    def send_header(self, k, v):
        pass

    def end_headers(self):
        pass


class _DummyConfig:
    def __init__(self, home):
        self.home = Path(home)


def _parse_sse(raw):
    events = []
    for block in raw.decode("utf-8", errors="replace").split("\n\n"):
        for line in block.splitlines():
            if line.startswith("data:"):
                try:
                    events.append(json.loads(line[5:].strip()))
                except Exception:
                    pass
    return events


class CancelFlagTests(unittest.TestCase):
    def test_cancel_without_running_process_leaves_no_flag(self):
        agent.CANCELLED.clear()
        agent.TASKS.clear()
        agent._ai_cancel("ai_taskX")
        self.assertNotIn("ai_ai_taskX", agent.CANCELLED)

    def test_cancel_with_running_process_marks_and_kills(self):
        agent.CANCELLED.clear()
        agent.TASKS.clear()
        agent.TASKS["ai_ai_taskY"] = 424242
        killed = []
        try:
            with mock.patch.object(agent, "kill_task", side_effect=lambda pid, graceful=True: killed.append(pid)):
                agent._ai_cancel("ai_taskY")
            self.assertIn("ai_ai_taskY", agent.CANCELLED)
            self.assertEqual(killed, [424242])
        finally:
            agent.CANCELLED.clear()
            agent.TASKS.clear()

    def test_run_one_consumes_cancel_flag_once(self):
        agent.CANCELLED.clear()
        rid = "ai_ai_taskZ"
        agent.CANCELLED.add(rid)
        r1 = agent.run_one("echo hi", 5, task_id=rid)
        self.assertTrue(r1.get("cancelled"))
        self.assertNotIn(rid, agent.CANCELLED, "取消标记必须一次性消费")
        # 下一次同一 task_id 不再被当成取消
        r2 = agent.run_one("echo hi", 5, task_id=rid)
        self.assertFalse(r2.get("cancelled"), "第二次执行不应再被判定为取消")

    def test_ai_exec_clears_stale_flag_without_process(self):
        agent.CANCELLED.clear()
        agent.TASKS.clear()
        rid = "ai_ai_stale"
        agent.CANCELLED.add(rid)
        with mock.patch.object(agent, "_ai_cmd_workspace_violation", return_value=""), \
                mock.patch.object(agent, "_ai_workspace_cwd", return_value=str(Path(tempfile.gettempdir()))), \
                mock.patch.object(agent, "_ai_scratch_dir", return_value=None), \
                mock.patch.object(agent, "run_one", return_value={"ok": True, "cancelled": False}) as ro:
            agent._ai_exec("echo hi", 5, "ai_stale", "default")
        self.assertNotIn(rid, agent.CANCELLED)
        ro.assert_called_once()


class LeakFilterTests(unittest.TestCase):
    def test_long_plain_code_fence_streams_instead_of_held(self):
        flt = ai_chat._QuestionLeakFilter()
        first = flt.feed("```python\n" + "print('hello')\n" * 80)
        self.assertIn("```python", first, "普通代码块应随流放行，不能被整块扣住")
        self.assertIn("print('hello')", first)
        rest = flt.feed("```\n结束") + flt.flush()
        self.assertIn("结束", rest)

    def test_question_json_still_captured(self):
        flt = ai_chat._QuestionLeakFilter()
        payload = json.dumps({"questions": [{"question": "选哪个？", "options": ["A", "B"]}]},
                             ensure_ascii=False)
        out = flt.feed("前缀" + payload + "`后缀")
        out += flt.flush()
        self.assertNotIn("选哪个", out)
        self.assertIn("前缀", out)
        self.assertTrue(flt.captured)


class ReasoningStreamTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir()
        self.env = mock.patch.dict(os.environ, {"LINREN_HOME": str(self.home)}, clear=False)
        self.env.start()
        self.prep = mock.patch.object(ai_chat, "_prepared_for_task", side_effect=self._prep)
        self.prep.start()
        self.cfg = mock.patch("core.config.Config.load", return_value=_DummyConfig(self.home))
        self.cfg.start()

    def tearDown(self):
        self.cfg.stop()
        self.prep.stop()
        self.env.stop()
        self.tmp.cleanup()

    def _prep(self, config, task):
        return True, {
            "messages": [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}],
            "task_id": "default", "kind": "main", "user_input": "hi",
            "trace_id": "t1042", "token_estimate": 10, "cache": {},
        }, None

    def test_reasoning_deltas_are_emitted_as_events(self):
        def upstream(base, api_key, payload, on_text=None, timeout=150, should_stop=None,
                     cancel_key="", on_reasoning=None):
            if on_reasoning:
                on_reasoning("先分析")
                on_reasoning("再回答")
            if on_text:
                on_text("答案")
            return {"content": "答案", "reasoning": "先分析再回答", "tool_calls": [], "usage": {}}

        handler = FakeHandler()
        body = {"model": "m", "taskId": "ai_r1042", "linren": {
            "kind": "main", "task_id": "default", "session_id": "s1042", "user_input": "hi"}}
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_chat(handler, body, base="http://upstream.invalid/v1",
                                exec_fn=lambda *a, **k: {"ok": True, "exitCode": 0},
                                classify_fn=lambda c: "L0", tool_context={})
        evs = _parse_sse(handler.wfile.getvalue())
        reasoning = "".join(e.get("chunk", "") for e in evs if e.get("type") == "reasoning")
        self.assertEqual(reasoning, "先分析再回答")
        self.assertEqual(evs[-1]["state"], "DONE")


class ExecHeartbeatTests(unittest.TestCase):
    def test_long_exec_emits_running_heartbeats(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        task = {"taskId": "ai_hb", "sessionId": "sess_hb", "step": 0, "toolMessages": []}
        messages = []
        events = []

        def emit(e):
            events.append(e)
            return True

        def slow_exec(cmd, timeout, tid, sid):
            time.sleep(0.25)
            return {"exitCode": 0, "stdout": "done", "stderr": "", "durationMs": 250}

        tc = {"id": "call_hb", "type": "function",
              "function": {"name": "exec", "arguments": json.dumps({"cmd": "sleep 1"})}}
        with mock.patch.object(ai_chat, "EXEC_HEARTBEAT_SEC", 0.05), \
                mock.patch.object(ai_chat, "_home_of", return_value=Path(tmp.name)):
            status = ai_chat._execute_tool_call(
                FakeHandler(), task, messages, tc, "sleep 1", "测试心跳", "L1",
                _DummyConfig(tmp.name), emit, slow_exec, None)
        self.assertEqual(status, "CONTINUE")
        running = [e for e in events if e.get("type") == "cmd_log" and e.get("phase") == "running"]
        self.assertTrue(running, "长命令执行期间必须有 running 心跳")
        self.assertGreaterEqual(running[0].get("elapsedSec", 0), 0)
        self.assertEqual(running[0].get("step"), 1)


class ExecTimeoutSettingTests(unittest.TestCase):
    def test_clamp_exec_timeout_rules(self):
        self.assertEqual(ai_chat._clamp_exec_timeout(None), 60)
        self.assertEqual(ai_chat._clamp_exec_timeout(0), 60, "0/未设置=后端默认 60s")
        self.assertEqual(ai_chat._clamp_exec_timeout(-5), 60)
        self.assertEqual(ai_chat._clamp_exec_timeout(600), 600)
        self.assertEqual(ai_chat._clamp_exec_timeout(1), 5)
        self.assertEqual(ai_chat._clamp_exec_timeout(999999), 86400)
        self.assertEqual(ai_chat._task_exec_timeout({"execTimeout": 900}), 900)
        self.assertEqual(ai_chat._task_exec_timeout({}), 60)

    def test_long_command_gets_setting_timeout_not_hardcoded_60(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        seen = []
        task = {"taskId": "ai_to", "sessionId": "s_to", "step": 0, "toolMessages": [],
                "execTimeout": 1800}
        tc = {"id": "call_to", "type": "function",
              "function": {"name": "exec", "arguments": json.dumps({"cmd": "make"})}}

        def fake_exec(cmd, timeout, tid, sid):
            seen.append(timeout)
            return {"exitCode": 0, "stdout": "ok", "stderr": "", "durationMs": 1}

        with mock.patch.object(ai_chat, "_home_of", return_value=Path(tmp.name)):
            ai_chat._execute_tool_call(FakeHandler(), task, [], tc, "make", "编译", "L1",
                                       _DummyConfig(tmp.name), lambda e: True, fake_exec, None)
        self.assertEqual(seen, [1800])

    def test_source_and_frontend_wire_exec_timeout(self):
        py = (ROOT / "app/src/main/assets/linren/agent/linren_ai_chat.py").read_text(encoding="utf-8")
        self.assertIn('changed["execTimeout"] = _clamp_exec_timeout', py)
        self.assertIn('task["execTimeout"] = _clamp_exec_timeout(', py)
        backend = (ROOT / "app/src/main/java/com/linren/terminal/LinrenChatBackend.kt").read_text(encoding="utf-8")
        home = (ROOT / "app/src/main/java/com/linren/terminal/LinrenHome.kt").read_text(encoding="utf-8")
        self.assertIn("execTimeoutProvider", backend)
        self.assertIn('put("execTimeout"', backend)
        self.assertIn("sess.execTimeoutProvider = { effectiveExecTimeoutSec() }", home)
        self.assertIn('body.put("execTimeout", effectiveExecTimeoutSec())', home)


class FrontendWiringTests(unittest.TestCase):
    def test_stream_resume_and_reasoning_wired(self):
        backend = (ROOT / "app/src/main/java/com/linren/terminal/LinrenChatBackend.kt").read_text(encoding="utf-8")
        home = (ROOT / "app/src/main/java/com/linren/terminal/LinrenHome.kt").read_text(encoding="utf-8")
        ctrl = (ROOT / "ai-elements-chat/src/main/kotlin/dev/ai/elements/core/chat/ChatController.kt").read_text(encoding="utf-8")
        self.assertIn('"reasoning" ->', backend)
        self.assertIn("ChatEvent.ReasoningDelta", backend)
        self.assertIn("appendReasoning", backend)
        self.assertIn('phase == "running"', backend)
        self.assertIn("preliminary = true", backend)
        self.assertIn("fun updateExternal(messages: List<Message>)", ctrl)
        self.assertIn("controller.updateExternal(baseMessages + msg)", home)
        self.assertIn("fun recoverAttach()", home)
        self.assertIn('"/api/ai/task/${t.taskId}/stream"', home)
        self.assertIn("后台任务仍在运行", home)
        self.assertIn("renderLive", home)


if __name__ == "__main__":
    unittest.main()
