# -*- coding: utf-8 -*-
"""v1.0.43 能力边界回归：信息链保真。

覆盖：
  1) L0 成功只读命令有输出时回传 stdout（无输出才回 cmd ✓）
  2) workspace.read 支持 offset/limit 按行分页、逐字保真；结果不再被有损压缩
  3) exec 多行 script 不再按 50 行截断（heredoc 完整执行）；命令数超限时整段拒绝
  4) 会话工作区路径解析统一到 sessions/<sid>/work（含旧布局迁移）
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


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, AGENT_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ai_chat = _load("linren_ai_chat_v1043b", "linren_ai_chat.py")
ws = _load("linren_workspace_v1043b", "linren_workspace.py")
from core.tools import observation  # noqa: E402
from core.tools import workspace_adapter as adapter  # noqa: E402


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


class _ScriptLoopBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir(parents=True)
        self.tmp_ws = Path(self.tmp.name) / "ws"
        self.tmp_ws.mkdir(parents=True)
        self.cfg = _DummyConfig(self.home)
        self.exec_calls = []
        self.exec_result = {"ok": True, "exitCode": 0, "stdout": "done\n", "stderr": "", "durationMs": 5}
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
        return dict(self.exec_result)

    def _run_tool_loop(self, body, tool_call):
        payloads = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            payloads.append(payload)
            if len(payloads) == 1:
                return {"content": "", "tool_calls": [tool_call], "usage": {}}
            if on_text:
                on_text("完成")
            return {"content": "完成", "tool_calls": [], "usage": {}}

        h = FakeHandler()
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_chat(h, body, base="http://upstream.invalid/v1",
                                exec_fn=self._exec, classify_fn=lambda c: "L1")
        return payloads

    def _body(self, task_id, extra=None):
        linren = {"kind": "main", "task_id": "default", "session_id": "default", "user_input": "跑脚本"}
        if extra:
            linren.update(extra)
        return {"model": "test-model", "taskId": task_id, "linren": linren}


class L0OutputTests(unittest.TestCase):
    def test_l0_empty_only_returns_check(self):
        self.assertEqual(ai_chat.summarize_for_ai("ls", "L0", 0, "", "", True), "ls ✓")
        self.assertEqual(ai_chat.summarize_for_ai("ls", "L0", 0, "  \n", "", True), "ls ✓")

    def test_l0_with_output_keeps_stdout(self):
        s = ai_chat.summarize_for_ai("ls -la", "L0", 0, "total 0\nfoo.txt\n", "", True)
        self.assertIn("foo.txt", s)
        self.assertNotEqual(s.strip(), "ls -la ✓")

    def test_result_budget_uses_configured_cap(self):
        self.assertEqual(ai_chat._result_budget({"resultCompress": "smart", "maxToolResultChars": 4000}), 4000)
        self.assertEqual(ai_chat._result_budget({"resultCompress": "off", "maxToolResultChars": 8000}), 8000)
        self.assertEqual(ai_chat._result_budget({"resultCompress": "max", "maxToolResultChars": 8000}), 900)


class L0LoopTests(_ScriptLoopBase):
    def test_l0_loop_returns_output(self):
        self.exec_result = {"ok": True, "exitCode": 0, "stdout": "alpha.txt\nbeta.txt\n", "stderr": "", "durationMs": 3}
        tc = {"id": "c1", "type": "function",
              "function": {"name": "exec", "arguments": json.dumps({"cmd": "ls"})}}
        payloads = self._run_tool_loop(self._body("ai_l0_out"), tc)
        tool_msgs = [m for m in payloads[1]["messages"] if m.get("role") == "tool"]
        self.assertIn("alpha.txt", tool_msgs[-1]["content"])


class ReadPaginationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        ws.WORK_BASE = base / "work"
        ws.INBOX_BASE = base / "inbox"
        ws.PREVIEW_BASE = base / "preview"
        ws.WORK, ws.INBOX, ws.PREVIEW = ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE
        for d in (ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE):
            d.mkdir(parents=True, exist_ok=True)
        self.lines = ["第 %04d 行 content" % i for i in range(1, 1001)]
        (ws.WORK_BASE / "big.txt").write_text("\n".join(self.lines) + "\n", encoding="utf-8")
        adapter.set_workspace_module(ws)

    def tearDown(self):
        adapter.set_workspace_module(None)
        self.tmp.cleanup()

    def test_read_text_offset_limit_exact(self):
        res = ws.read_text("big.txt", "work", 200000, offset=201, limit=50)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["content"], "\n".join(self.lines[200:250]) + "\n")
        self.assertEqual(res["startLine"], 201)
        self.assertEqual(res["endLine"], 250)
        self.assertEqual(res["totalLines"], 1000)
        self.assertFalse(res["eof"])
        self.assertEqual(res["nextOffset"], 251)

    def test_read_text_tail_eof(self):
        res = ws.read_text("big.txt", "work", 200000, offset=981, limit=50)
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["content"], "\n".join(self.lines[980:]) + "\n")
        self.assertTrue(res["eof"])
        self.assertEqual(res["nextOffset"], 0)

    def test_adapter_pagination_fields(self):
        res = adapter.dispatch("workspace.read", {"rel": "big.txt", "dest": "work", "offset": 1, "limit": 10})
        self.assertTrue(res["ok"], res)
        d = res["data"]
        self.assertEqual(d["startLine"], 1)
        self.assertEqual(d["endLine"], 10)
        self.assertEqual(d["totalLines"], 1000)
        self.assertEqual(d["nextOffset"], 11)
        self.assertIn("第 0001 行", d["content"])
        self.assertNotIn("第 0011 行", d["content"])

    def test_read_result_not_lossily_compressed(self):
        res = adapter.dispatch("workspace.read", {"rel": "big.txt", "dest": "work", "offset": 1, "limit": 10})
        out = ai_chat._compress_structured_result("workspace.read", res,
                                                  {"resultCompress": "smart", "maxToolResultChars": 4000})
        obj = json.loads(out)
        self.assertIn("第 0005 行", obj["data"]["content"])
        self.assertNotIn("省略", out)

    def test_read_result_over_cap_truncates_with_next_offset(self):
        res = adapter.dispatch("workspace.read", {"rel": "big.txt", "dest": "work", "offset": 1, "limit": 500})
        task = {"resultCompress": "smart", "maxToolResultChars": 1200}
        out = ai_chat._compress_structured_result("workspace.read", res, task)
        self.assertLessEqual(len(out), 1200)
        obj = json.loads(out)
        self.assertTrue(obj["data"]["truncated"])
        self.assertGreater(obj["data"]["nextOffset"], 1)
        # 截断后内容必须完整行，下一段从 nextOffset 接着读能拼回原文
        first = obj["data"]["content"]
        self.assertTrue(first.endswith("\n"))
        self.assertEqual(first, "\n".join(self.lines[:obj["data"]["nextOffset"] - 1]) + "\n")


class ScriptPreservationTests(_ScriptLoopBase):
    def test_count_shell_commands_ignores_heredoc_comments_and_continuations(self):
        script = "\n".join([
            "# comment",
            "cat <<'EOF' > out.txt",
            "line1",
            "line2",
            "echo fake command inside heredoc",
            "EOF",
            "echo a \\",
            "  b",
            "wc -l out.txt",
        ])
        self.assertEqual(ai_chat._count_shell_commands(script), 3)

    def test_long_heredoc_script_not_truncated(self):
        body_lines = ["row %d" % i for i in range(80)]
        script = "cat <<'EOF' > out.txt\n" + "\n".join(body_lines) + "\nEOF\nwc -l out.txt"
        self.assertGreater(len(script.splitlines()), 50)
        tc = {"id": "c1", "type": "function",
              "function": {"name": "exec", "arguments": json.dumps({"script": script}, ensure_ascii=False)}}
        payloads = self._run_tool_loop(self._body("ai_long_script"), tc)
        self.assertEqual(len(self.exec_calls), 1)
        self.assertEqual(self.exec_calls[0], script)
        self.assertNotIn("truncated", self.exec_calls[0])
        tool_msgs = [m for m in payloads[1]["messages"] if m.get("role") == "tool"]
        self.assertIn("done", tool_msgs[-1]["content"])

    def test_over_limit_script_rejected_not_truncated(self):
        script = "\n".join("echo step%d" % i for i in range(12))
        tc = {"id": "c1", "type": "function",
              "function": {"name": "exec", "arguments": json.dumps({"script": script})}}
        payloads = self._run_tool_loop(self._body("ai_over_script", {"maxInternalSteps": 10}), tc)
        self.assertEqual(self.exec_calls, [])
        tool_msgs = [m for m in payloads[1]["messages"] if m.get("role") == "tool"]
        self.assertIn("命令数超过上限", tool_msgs[-1]["content"])


class WorkRootConsistencyTests(unittest.TestCase):
    def test_work_root_for_uses_sessions_layout_and_migrates_legacy(self):
        tmp = tempfile.TemporaryDirectory()
        base = Path(tmp.name)
        env_keep = {k: os.environ.get(k) for k in ("HUSK_LINREN_WORK", "HUSK_LINREN_SESSIONS")}
        try:
            os.environ["HUSK_LINREN_WORK"] = str(base / "work")
            os.environ.pop("HUSK_LINREN_SESSIONS", None)
            root = Path(observation.work_root_for("s1"))
            self.assertEqual(root, (base / "sessions" / "s1" / "work").resolve())
            self.assertTrue(root.is_dir())
            self.assertFalse((base / "work" / "sessions" / "s1" / "work").exists())

            legacy = base / "work" / "sessions" / "s2" / "work"
            legacy.mkdir(parents=True)
            (legacy / "old.txt").write_text("legacy", encoding="utf-8")
            root2 = Path(observation.work_root_for("s2"))
            self.assertTrue((root2 / "old.txt").is_file())
            self.assertEqual((root2 / "old.txt").read_text(encoding="utf-8"), "legacy")
        finally:
            for k, v in env_keep.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            tmp.cleanup()

    def test_work_root_for_honors_sessions_override(self):
        tmp = tempfile.TemporaryDirectory()
        base = Path(tmp.name)
        env_keep = {k: os.environ.get(k) for k in ("HUSK_LINREN_WORK", "HUSK_LINREN_SESSIONS")}
        try:
            os.environ["HUSK_LINREN_WORK"] = str(base / "work")
            os.environ["HUSK_LINREN_SESSIONS"] = str(base / "custom_sessions")
            root = Path(observation.work_root_for("s3"))
            self.assertEqual(root, (base / "custom_sessions" / "s3" / "work").resolve())
        finally:
            for k, v in env_keep.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
            tmp.cleanup()


if __name__ == "__main__":
    unittest.main()
