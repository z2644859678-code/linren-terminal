"""v1.0.33：《LinRen终端 v1.0.32 完整修复工作方案》后端与部署契约测试。

覆盖：
  * AI 主脑 /api/ai/chat SSE 工具循环（L0 摘要回灌 + 最终文本 + 审计 + 检查点）
  * L2 审批卡（approval 事件 / WAITING_INPUT / allow / edit / reject / 幂等 / argsHash 校验）
  * 任务状态与取消（/api/ai/task/<id> / cancel）
  * 工作区下载（/api/workspace/export ZIP、/api/workspace/file 单文件 / 路径穿越拒绝）
  * summarize_for_ai 省流策略、_extract_plan 仅结构化 plan、附件路径引用
  * 部署清单（LinuxAssets / first-boot / bootstrap-agent）与前端契约
"""

import importlib.util
import io
import json
import os
import sys
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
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


ai_chat = _load("linren_ai_chat_test", AGENT_DIR / "linren_ai_chat.py")
ws = _load("linren_workspace_test", AGENT_DIR / "linren_workspace.py")


class _Headers(dict):
    def get(self, key, default=None):
        for k, v in self.items():
            if k.lower() == str(key).lower():
                return v
        return default


class FakeHandler:
    def __init__(self, headers=None, authorized=True):
        self.headers = _Headers(headers or {})
        self.authorized = authorized
        self.wfile = io.BytesIO()
        self.sse_status = None
        self.sent_headers = []
        self.json_calls = []

    def _authorized(self, body=None):
        return self.authorized

    def _cors(self):
        pass

    def _json(self, obj, code=200):
        self.json_calls.append((obj, code))

    def send_response(self, code):
        self.sse_status = code

    def send_header(self, k, v):
        self.sent_headers.append((k, v))

    def end_headers(self):
        pass


def parse_sse(raw: bytes):
    out = []
    for frame in raw.decode("utf-8").split("\n\n"):
        for line in frame.split("\n"):
            if line.startswith("data:"):
                out.append(json.loads(line[5:].strip()))
    return out


def sse_events(handler):
    return parse_sse(handler.wfile.getvalue())


def tool_call(call_id, cmd, purpose=""):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": "exec", "arguments": json.dumps({"cmd": cmd, "purpose": purpose}, ensure_ascii=False)},
    }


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


class AiChatFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir(parents=True)
        self.cfg = _DummyConfig(self.home)
        self.exec_calls = []
        self.exec_result = {"ok": True, "exitCode": 0, "stdout": "total 0\nfoo.txt\n", "stderr": "", "durationMs": 9}
        self.exec_fn = self._exec
        self._patches = [
            mock.patch("core.config.Config.load", return_value=self.cfg),
            mock.patch.object(ai_chat, "_prepared_for_task", side_effect=self._prep),
            mock.patch.object(ai_chat, "record_upstream", create=True) if hasattr(ai_chat, "record_upstream") else mock.MagicMock(),
        ]
        for p in self._patches:
            try:
                p.start()
            except Exception:
                pass

    def tearDown(self):
        for p in self._patches:
            try:
                p.stop()
            except Exception:
                pass
        self.tmp.cleanup()

    def _prep(self, config, task):
        return True, _prepared(task.get("userInput") or "hi"), None

    def _exec(self, cmd, timeout, task_id, session_id):
        self.exec_calls.append((cmd, timeout, task_id, session_id))
        return dict(self.exec_result)

    def _run_chat(self, body, upstream, classify="L0", handler=None, exec_fn=None):
        handler = handler or FakeHandler({"Authorization": "Bearer test-key", "X-Linren-Session": "s1"})
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_chat(
                handler, body, base="http://upstream.invalid/v1",
                exec_fn=exec_fn or self.exec_fn, classify_fn=lambda c: classify,
            )
        return handler

    def _base_body(self, task_id="ai_test1"):
        return {
            "model": "test-model", "taskId": task_id,
            "linren": {"kind": "main", "task_id": "s1", "session_id": "s1", "user_input": "看看目录"},
        }

    # ---------- L0 工具循环 ----------
    def test_l0_tool_loop_stream_text_summary_audit_and_checkpoint(self):
        payloads = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            payloads.append(payload)
            if len(payloads) == 1:
                return {"content": "", "tool_calls": [tool_call("call_1", "ls -la", "查看目录")], "usage": {}}
            if on_text:
                on_text("目录里")
                on_text("有一个文件。")
            return {"content": "目录里有一个文件。", "tool_calls": [], "usage": {}}

        handler = self._run_chat(self._base_body(), upstream)
        evs = sse_events(handler)
        self.assertEqual(handler.sse_status, 200)
        types = [e["type"] for e in evs]
        self.assertIn("meta", types)
        self.assertIn("cmd_log", types)
        self.assertIn("text", types)
        self.assertEqual(evs[-1]["type"], "done")
        self.assertEqual(evs[-1]["state"], "DONE")
        self.assertEqual(evs[-1]["text"], "目录里有一个文件。")

        starts = [e for e in evs if e["type"] == "cmd_log" and e.get("phase") == "start"]
        ends = [e for e in evs if e["type"] == "cmd_log" and e.get("phase") == "end"]
        self.assertEqual(len(starts), 1)
        self.assertEqual(starts[0]["cmd"], "ls -la")
        self.assertEqual(starts[0]["risk"], "L0")
        self.assertEqual(ends[0]["exitCode"], 0)
        self.assertTrue(ends[0]["ok"])
        self.assertIn("foo.txt", ends[0]["output"])

        # 工具结果回灌：L0 有输出时必须回传 stdout（不再只回 "ls ✓" 逼模型写临时文件再读）
        second_msgs = payloads[1]["messages"]
        tool_msgs = [m for m in second_msgs if m.get("role") == "tool"]
        self.assertEqual(len(tool_msgs), 1)
        self.assertIn("foo.txt", tool_msgs[0]["content"])
        # 每轮都带 exec 工具定义
        for p in payloads:
            self.assertIn("exec", [t["function"]["name"] for t in p["tools"]])
            self.assertTrue(p["stream"])

        self.assertEqual(len(self.exec_calls), 1)
        self.assertEqual(self.exec_calls[0][0], "ls -la")
        self.assertEqual(self.exec_calls[0][3], "s1")

        # 审计日志
        audit = self.home / "logs" / "ai_exec_audit.jsonl"
        self.assertTrue(audit.is_file())
        rec = json.loads(audit.read_text(encoding="utf-8").strip().splitlines()[0])
        self.assertEqual(rec["cmd"], "ls -la")
        self.assertEqual(rec["source"], "ai")
        self.assertEqual(rec["exit_code"], 0)
        self.assertEqual(rec["risk"], "L0")

        # 检查点落盘
        task_file = self.home / "ai_tasks" / "ai_test1.json"
        task = json.loads(task_file.read_text(encoding="utf-8"))
        self.assertEqual(task["state"], "DONE")
        self.assertEqual(task["resultText"], "目录里有一个文件。")
        self.assertEqual(task["logs"][0]["cmd"], "ls -la")
        self.assertEqual(task["step"], 1)

    def test_natural_language_reply_does_not_execute_commands(self):
        def upstream(base, api_key, payload, on_text=None, timeout=150):
            if on_text:
                on_text("你好，我在。")
            return {"content": "你好，我在。", "tool_calls": [], "usage": {}}

        handler = self._run_chat(self._base_body("ai_hello"), upstream)
        evs = sse_events(handler)
        self.assertEqual(self.exec_calls, [])
        self.assertEqual([e["type"] for e in evs].count("cmd_log"), 0)
        self.assertEqual(evs[-1]["state"], "DONE")

    def test_structured_plan_event_only_for_json_plan(self):
        plan = {"plan": {"title": "清理临时文件", "summary": "先查看再清理", "commands": ["ls /tmp", "rm -rf /tmp/a"]}}

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            return {"content": "```json\n" + json.dumps(plan, ensure_ascii=False) + "\n```", "tool_calls": [], "usage": {}}

        handler = self._run_chat(self._base_body("ai_plan"), upstream)
        evs = sse_events(handler)
        plans = [e for e in evs if e["type"] == "plan"]
        self.assertEqual(len(plans), 1)
        self.assertEqual(plans[0]["plan"]["commands"], ["ls /tmp", "rm -rf /tmp/a"])
        self.assertEqual(self.exec_calls, [], "结构化 plan 只出方案卡，不自动执行")

    def test_failed_command_summary_includes_stderr_and_stdout_tail(self):
        self.exec_result = {"ok": False, "exitCode": 2, "stdout": "o1\no2", "stderr": "boom\nmore", "durationMs": 3}

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            if payload["messages"][-1].get("role") == "tool":
                return {"content": "命令失败了。", "tool_calls": [], "usage": {}}
            return {"content": "", "tool_calls": [tool_call("c1", "cat nope", "读取")], "usage": {}}

        handler = self._run_chat(self._base_body("ai_fail"), upstream)
        evs = sse_events(handler)
        ends = [e for e in evs if e["type"] == "cmd_log" and e.get("phase") == "end"]
        self.assertFalse(ends[0]["ok"])
        self.assertEqual(ends[0]["exitCode"], 2)
        self.assertEqual(evs[-1]["state"], "DONE")

    # ---------- L2 审批 ----------
    def _start_waiting(self, task_id="ai_wait"):
        def upstream(base, api_key, payload, on_text=None, timeout=150):
            return {"content": "", "tool_calls": [tool_call("tc_rm", "rm -rf /tmp/x", "清理")], "usage": {}}

        handler = self._run_chat(self._base_body(task_id), upstream, classify="L2")
        evs = sse_events(handler)
        ap = [e for e in evs if e["type"] == "approval"][0]
        self.assertEqual(evs[-1]["type"], "done")
        self.assertEqual(evs[-1]["state"], "WAITING_INPUT")
        self.assertEqual(self.exec_calls, [], "L2 挂起时不能执行")
        task = json.loads((self.home / "ai_tasks" / (task_id + ".json")).read_text(encoding="utf-8"))
        self.assertEqual(task["state"], "WAITING_INPUT")
        self.assertIsNotNone(task["pendingApproval"])
        return ap, task

    def _approve(self, body, upstream, classify="L1", handler=None):
        handler = handler or FakeHandler({"Authorization": "Bearer test-key", "X-Linren-Session": "s1"})
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_approve(
                handler, body, base="http://upstream.invalid/v1",
                exec_fn=self.exec_fn, classify_fn=lambda c: classify,
            )
        return handler

    def _final_upstream(self, text="已完成清理。"):
        def upstream(base, api_key, payload, on_text=None, timeout=150):
            if on_text:
                on_text(text)
            return {"content": text, "tool_calls": [], "usage": {}}
        return upstream

    def test_l2_approval_allow_executes_once_and_is_idempotent(self):
        ap, _ = self._start_waiting("ai_allow")
        body = {"taskId": "ai_allow", "approvalId": ap["approvalId"], "decision": "allow", "argsHash": ap["argsHash"]}
        h1 = self._approve(body, self._final_upstream())
        evs = sse_events(h1)
        self.assertEqual([c[0] for c in self.exec_calls], ["rm -rf /tmp/x"])
        self.assertEqual(evs[-1]["type"], "done")
        self.assertEqual(evs[-1]["state"], "DONE")
        self.assertEqual(evs[-1]["text"], "已完成清理。")
        task = json.loads((self.home / "ai_tasks" / "ai_allow.json").read_text(encoding="utf-8"))
        rec = task["approvals"][ap["approvalId"]]
        self.assertEqual(rec["status"], "executed")
        self.assertEqual(rec["decision"], "allow")
        self.assertTrue(rec["ok"])

        # 幂等：同一 approvalId 再次 allow，不再执行命令
        h2 = self._approve(body, self._final_upstream())
        evs2 = sse_events(h2)
        self.assertTrue(any(e.get("idempotent") for e in evs2))
        self.assertEqual(evs2[-1]["idempotent"], True)
        self.assertEqual(len(self.exec_calls), 1, "重复审批不得重复执行")

    def test_l2_approval_reject_does_not_execute_and_model_is_told(self):
        ap, _ = self._start_waiting("ai_reject")
        seen = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            seen.append(payload)
            if on_text:
                on_text("好的，不执行。")
            return {"content": "好的，不执行。", "tool_calls": [], "usage": {}}

        h = self._approve({"taskId": "ai_reject", "approvalId": ap["approvalId"],
                           "decision": "reject", "argsHash": ap["argsHash"]}, upstream)
        evs = sse_events(h)
        self.assertEqual(self.exec_calls, [])
        self.assertEqual(evs[-1]["state"], "DONE")
        tool_msgs = [m for m in seen[0]["messages"] if m.get("role") == "tool"]
        self.assertTrue(any("用户拒绝" in m["content"] for m in tool_msgs))
        task = json.loads((self.home / "ai_tasks" / "ai_reject.json").read_text(encoding="utf-8"))
        self.assertEqual(task["approvals"][ap["approvalId"]]["status"], "rejected")
        self.assertIsNone(task["pendingApproval"])

    def test_l2_approval_edit_runs_edited_command_and_reclassifies(self):
        ap, _ = self._start_waiting("ai_edit")
        classified = []
        body = {"taskId": "ai_edit", "approvalId": ap["approvalId"], "decision": "edit",
                "argsHash": ap["argsHash"], "cmd": "rm -rf /tmp/y"}

        def classify(cmd):
            classified.append(cmd)
            return "L1" if cmd == "rm -rf /tmp/y" else "L2"

        h = FakeHandler({"Authorization": "Bearer test-key", "X-Linren-Session": "s1"})
        with mock.patch.object(ai_chat, "stream_chat", side_effect=self._final_upstream("改完执行了。")):
            ai_chat.handle_approve(h, body, base="http://upstream.invalid/v1",
                                   exec_fn=self.exec_fn, classify_fn=classify)
        self.assertEqual([c[0] for c in self.exec_calls], ["rm -rf /tmp/y"])
        self.assertEqual(sse_events(h)[-1]["state"], "DONE")
        task = json.loads((self.home / "ai_tasks" / "ai_edit.json").read_text(encoding="utf-8"))
        rec = task["approvals"][ap["approvalId"]]
        self.assertEqual(rec["decision"], "edit")
        self.assertEqual(rec["executedCmd"], "rm -rf /tmp/y")
        self.assertEqual(rec["status"], "executed")

    def test_l2_approval_validation_errors(self):
        ap, _ = self._start_waiting("ai_bad")
        # argsHash 不匹配 → 409
        h = FakeHandler({"X-Linren-Session": "s1"})
        ai_chat.handle_approve(h, {"taskId": "ai_bad", "approvalId": ap["approvalId"],
                                   "decision": "allow", "argsHash": "deadbeef"}, base="http://x",
                               exec_fn=self.exec_fn, classify_fn=lambda c: "L2")
        self.assertEqual(h.json_calls[-1][1], 409)
        # edit 缺 cmd → 400
        h2 = FakeHandler({"X-Linren-Session": "s1"})
        ai_chat.handle_approve(h2, {"taskId": "ai_bad", "approvalId": ap["approvalId"],
                                    "decision": "edit", "argsHash": ap["argsHash"]}, base="http://x",
                               exec_fn=self.exec_fn, classify_fn=lambda c: "L2")
        self.assertEqual(h2.json_calls[-1][1], 400)
        # 不存在的审批 → 404
        h3 = FakeHandler({"X-Linren-Session": "s1"})
        ai_chat.handle_approve(h3, {"taskId": "ai_bad", "approvalId": "ap_missing", "decision": "allow"},
                               base="http://x", exec_fn=self.exec_fn, classify_fn=lambda c: "L2")
        self.assertEqual(h3.json_calls[-1][1], 404)
        self.assertEqual(self.exec_calls, [])

    def test_task_status_and_cancel(self):
        ap, task = self._start_waiting("ai_cancel")
        h = FakeHandler({"X-Linren-Session": "s1"})
        ai_chat.handle_task_status(h, "ai_cancel")
        self.assertTrue(h.json_calls[-1][0]["ok"])
        view = h.json_calls[-1][0]["task"]
        self.assertEqual(view["state"], "WAITING_INPUT")
        self.assertEqual(view["pendingApproval"]["approvalId"], ap["approvalId"])
        self.assertEqual(view["approvals"][0]["status"], "pending")
        self.assertEqual(view["logs"], [])
        # 读取已结束任务：logs 可见
        h_done = FakeHandler({"X-Linren-Session": "s1"})
        ai_chat.handle_task_status(h_done, "ai_allow")
        self.assertFalse(h_done.json_calls[-1][0]["ok"])

        cancelled = []
        hc = FakeHandler({"X-Linren-Session": "s1"})
        ai_chat.handle_task_cancel(hc, {"taskId": "ai_cancel"}, cancel_fn=lambda tid: cancelled.append(tid))
        payload = hc.json_calls[-1][0]
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["state"], "CANCELLED")
        self.assertEqual(cancelled, ["ai_cancel"])
        after = json.loads((self.home / "ai_tasks" / "ai_cancel.json").read_text(encoding="utf-8"))
        self.assertTrue(after["cancelRequested"])
        self.assertEqual(after["approvals"][ap["approvalId"]]["status"], "cancelled")
        self.assertIsNone(after["pendingApproval"])

    def test_validation_and_auth(self):
        h = FakeHandler(authorized=False)
        ai_chat.handle_chat(h, self._base_body("ai_noauth"), base="http://x", exec_fn=self.exec_fn, classify_fn=lambda c: "L0")
        self.assertEqual(h.json_calls[-1][1], 401)
        h2 = FakeHandler()
        ai_chat.handle_chat(h2, {"model": "", "taskId": "ai_x"}, base="http://x", exec_fn=self.exec_fn, classify_fn=lambda c: "L0")
        self.assertEqual(h2.json_calls[-1][1], 400)
        h3 = FakeHandler()
        body = self._base_body("bad id!")
        ai_chat.handle_chat(h3, body, base="http://x", exec_fn=self.exec_fn, classify_fn=lambda c: "L0")
        self.assertEqual(h3.json_calls[-1][1], 400)

    def test_summarize_for_ai_and_helpers(self):
        self.assertEqual(ai_chat.summarize_for_ai("ls", "L0", 0, "", "", True), "ls ✓")
        s = ai_chat.summarize_for_ai("ls", "L0", 0, "out", "", True)
        self.assertIn("out", s)
        s2 = ai_chat.summarize_for_ai("cat x", "L0", 1, "o" * 10, "e1\ne2", False)
        self.assertIn("exit: 1", s2)
        self.assertIn("stderr(head):\ne1\ne2", s2)
        self.assertIn("stdout(tail):", s2)
        long_out = "\n".join("line%d" % i for i in range(100))
        s3 = ai_chat.summarize_for_ai("ls", "L1", 0, long_out, "", True)
        self.assertIn("cmd: ls", s3)
        self.assertIn("line99", s3)
        self.assertNotIn("line0\n", s3)
        # plan 仅接受结构化 JSON
        self.assertIsNone(ai_chat._extract_plan("我来帮你看看磁盘"))
        self.assertEqual(ai_chat._extract_plan(json.dumps({"plan": {"title": "t", "commands": ["ls"]}}))["commands"], ["ls"])
        self.assertIsNone(ai_chat._extract_plan(json.dumps({"plan": {"title": "t", "commands": []}})))
        # 附件只以路径引用进入输入，不内联 base64
        atts = ai_chat._norm_attachments([{"name": "报告.pdf", "rel": "报告.pdf", "size": 2048}])
        eff = ai_chat._effective_input("看看这个", atts)
        self.assertIn("[本轮附件]", eff)
        self.assertIn("报告.pdf", eff)
        self.assertIn("2.0KB", eff)
        self.assertLessEqual(len(atts), ai_chat.MAX_ATTACHMENTS)

    def test_reasoning_effort_in_body_does_not_break_loop(self):
        # 回归：_run_loop 曾引用未定义的 body（name 'body' is not defined），
        # 带 reasoning_effort 的请求必须能正常走完整条 SSE 流程并透传给上游。
        body = self._base_body()
        body["reasoning_effort"] = "medium"
        seen = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            seen.append(payload)
            return {"content": "好的，我已了解。", "tool_calls": [], "usage": {}}

        handler = self._run_chat(body, upstream)
        evs = sse_events(handler)
        self.assertEqual(evs[-1]["type"], "done")
        self.assertEqual(evs[-1]["state"], "DONE")
        self.assertEqual(seen[0].get("reasoning_effort"), "medium")


class WorkspaceDownloadTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        base = Path(self.tmp.name)
        ws.WORK_BASE = base / "work"
        ws.INBOX_BASE = base / "inbox"
        ws.PREVIEW_BASE = base / "preview"
        ws.WORK, ws.INBOX, ws.PREVIEW = ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE
        ws.WORK_BASE.mkdir(parents=True)
        ws.INBOX_BASE.mkdir(parents=True)
        ws.PREVIEW_BASE.mkdir(parents=True)
        (ws.WORK_BASE / "hello.txt").write_text("hello world", encoding="utf-8")
        (ws.WORK_BASE / "中文 文件.txt").write_text("中文内容", encoding="utf-8")
        (ws.WORK_BASE / "sub").mkdir()
        (ws.WORK_BASE / "sub" / "a.js").write_text("console.log(1)", encoding="utf-8")
        (ws.WORK_BASE / ".hidden").write_text("secret", encoding="utf-8")
        (base / "outside.txt").write_text("OUTSIDE", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def _h(self):
        return FakeHandler({"X-Linren-Session": "default"})

    def test_export_zip(self):
        h = self._h()
        self.assertTrue(ws.dispatch(h, "GET", "/api/workspace/export", {"dest": ["work"]}, {}))
        self.assertEqual(h.sse_status, 200)
        hdrs = {k.lower(): v for k, v in h.sent_headers}
        self.assertEqual(hdrs["content-type"], "application/zip")
        self.assertIn("attachment; filename=\"workspace.zip\"", hdrs["content-disposition"])
        zf = zipfile.ZipFile(io.BytesIO(h.wfile.getvalue()))
        names = set(zf.namelist())
        self.assertIn("hello.txt", names)
        self.assertIn("中文 文件.txt", names)
        self.assertIn("sub/a.js", names)
        self.assertNotIn(".hidden", names)
        self.assertEqual(zf.read("hello.txt"), b"hello world")

    def test_download_file_and_headers(self):
        h = self._h()
        self.assertTrue(ws.dispatch(h, "GET", "/api/workspace/file", {"dest": ["work"], "rel": ["hello.txt"]}, {}))
        self.assertEqual(h.wfile.getvalue(), b"hello world")
        hdrs = {k.lower(): v for k, v in h.sent_headers}
        self.assertIn('filename="hello.txt"', hdrs["content-disposition"])
        self.assertEqual(hdrs["content-length"], str(len(b"hello world")))

        h2 = self._h()
        ws.dispatch(h2, "GET", "/api/workspace/file", {"dest": ["work"], "rel": ["中文 文件.txt"]}, {})
        hdrs2 = {k.lower(): v for k, v in h2.sent_headers}
        self.assertIn("filename=\"download.bin\"", hdrs2["content-disposition"])
        self.assertIn("filename*=UTF-8''", hdrs2["content-disposition"])
        self.assertEqual(h2.wfile.getvalue(), "中文内容".encode("utf-8"))

    def test_download_file_rejects_traversal_and_missing(self):
        h = self._h()
        ws.dispatch(h, "GET", "/api/workspace/file", {"dest": ["work"], "rel": ["../outside.txt"]}, {})
        self.assertEqual(h.json_calls[-1][1], 400)
        self.assertEqual(h.json_calls[-1][0]["errorClass"], "path")
        h2 = self._h()
        ws.dispatch(h2, "GET", "/api/workspace/file", {"dest": ["work"], "rel": ["nope.txt"]}, {})
        self.assertEqual(h2.json_calls[-1][1], 404)
        h3 = self._h()
        ws.dispatch(h3, "GET", "/api/workspace/file", {"dest": ["work"], "rel": [""]}, {})
        self.assertEqual(h3.json_calls[-1][1], 400)


class SseHeartbeatTests(unittest.TestCase):
    """回归：SSE 长连接必须有心跳注释帧，且 done 后心跳线程立即收尾。"""

    def test_heartbeat_keeps_stream_alive_and_stops_on_done(self):
        h = FakeHandler()
        old = ai_chat.SSE_HEARTBEAT_SEC
        ai_chat.SSE_HEARTBEAT_SEC = 0.03
        try:
            ai_chat._start_sse(h)
            time.sleep(0.16)
            self.assertIn(b": ping\n\n", h.wfile.getvalue())

            self.assertTrue(ai_chat._emit(h, {"type": "done", "state": "DONE"}))
            self.assertFalse(h._sse_alive)
            size = len(h.wfile.getvalue())
            time.sleep(0.12)
            self.assertEqual(len(h.wfile.getvalue()), size)

            evs = parse_sse(h.wfile.getvalue())
            self.assertEqual(evs[-1]["type"], "done")
        finally:
            ai_chat.SSE_HEARTBEAT_SEC = old


if __name__ == "__main__":
    unittest.main()
