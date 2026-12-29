"""v1.0.33 收尾回归测试（《LinRen-1.0.33-structured 收尾执行指令》A/B/C/D）。

覆盖：
  A 预览：workspace.preview_html / combine 成功发 preview 事件（含 files），失败不发；
          预览目录越界被后端拒；前端 overlay 迁移与 preview 事件分支。
  B 反问：模型 question JSON → WAITING_ANSWER 独立状态 + question 事件 + 同任务续聊；
          纯文本不误挂起；取消与审批状态不串；task_view pendingQuestion。
  C APK：plugin.invoke build 先 preflight，缺工具链回 toolchain_missing 清单不硬构建；
          build 成功 APK 归档到会话 work 并返回 artifact，脱敏绝对路径；超时放宽到 600；
          AI 循环发 artifact 事件；前端 artifact 消息与下载入口。
  D 清理：prompts 无 actions 残留；index 无旧 runChatAction / combine_hint / 旧 overlay 副本；
          flow/ops 改走新预览入口；部署清单仍包含 workspace_adapter.py。
"""

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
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


ai_chat = _load("linren_ai_chat_closeout_test", AGENT_DIR / "linren_ai_chat.py")
ws = _load("linren_workspace_closeout_test", AGENT_DIR / "linren_workspace.py")
from core.tools import workspace_adapter as adapter  # noqa: E402
from core.context import prompts  # noqa: E402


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


def tool_call(call_id, name, args):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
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
        "trace_id": "trace-close",
        "token_estimate": 12,
        "cache": {"static_prefix_hash": "abc", "token_hits": 0},
    }


def _setup_ws(base: Path):
    ws.WORK_BASE = base / "work"
    ws.INBOX_BASE = base / "inbox"
    ws.PREVIEW_BASE = base / "preview"
    ws.WORK, ws.INBOX, ws.PREVIEW = ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE
    for d in (ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE):
        d.mkdir(parents=True, exist_ok=True)
    (ws.WORK_BASE / "page.html").write_text("<h1>PAGE</h1>", encoding="utf-8")
    with zipfile.ZipFile(ws.WORK_BASE / "demo.zip", "w") as zf:
        zf.writestr("src/app.js", "console.log(2)")


class PreviewEventTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        self.home.mkdir(parents=True)
        _setup_ws(self.base)
        adapter.set_workspace_module(ws)
        adapter.set_plugin_module(None)
        self.cfg = _DummyConfig(self.home)
        self.prep_patch = mock.patch.object(ai_chat, "_prepared_for_task",
                                            side_effect=self._prep)
        self.cfg_patch = mock.patch("core.config.Config.load", return_value=self.cfg)
        self.prep_patch.start()
        self.cfg_patch.start()

    def tearDown(self):
        self.prep_patch.stop()
        self.cfg_patch.stop()
        adapter.set_workspace_module(None)
        self.tmp.cleanup()

    def _prep(self, config, task):
        return True, _prepared(task.get("userInput") or "hi"), None

    def _body(self, task_id, text="预览一下"):
        return {"model": "test-model", "taskId": task_id,
                "linren": {"kind": "main", "task_id": "default", "session_id": "default",
                           "user_input": text}}

    def _run(self, body, upstream):
        handler = FakeHandler({"Authorization": "Bearer key", "X-Linren-Session": "default"})
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_chat(
                handler, body, base="http://upstream.invalid/v1",
                exec_fn=lambda *a, **k: {"ok": True, "exitCode": 0, "stdout": "", "stderr": ""},
                classify_fn=lambda c: "L0", tool_context={})
        return handler

    def test_preview_html_and_combine_emit_preview_event(self):
        calls = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            calls.append(payload)
            n = len(calls)
            if n == 1:
                return {"content": "", "tool_calls": [
                    tool_call("p1", "workspace.preview_html",
                              {"content": "<h1>HI</h1>", "dest": "work"})], "usage": {}}
            if n == 2:
                return {"content": "", "tool_calls": [
                    tool_call("p2", "workspace.combine",
                              {"zipRel": "demo.zip", "htmlRel": "page.html", "dest": "work"})],
                        "usage": {}}
            return {"content": "预览好了。", "tool_calls": [], "usage": {}}

        handler = self._run(self._body("ai_prev"), upstream)
        evs = sse_events(handler)
        previews = [e for e in evs if e["type"] == "preview"]
        self.assertEqual(len(previews), 2)
        p1, p2 = previews
        self.assertEqual(p1["tool"], "workspace.preview_html")
        self.assertEqual(p1["taskId"], "ai_prev")
        self.assertEqual(p1["entry"], "index.html")
        self.assertNotIn("/", p1["previewDir"])
        self.assertTrue((ws.PREVIEW / p1["previewDir"] / "index.html").is_file())
        self.assertIn("/api/workspace/preview-file", p1["previewUrl"])
        self.assertEqual(p1["message"], "预览已准备")
        self.assertEqual(p2["tool"], "workspace.combine")
        self.assertEqual(p2["entry"], "index.html")
        self.assertNotIn("/", p2["previewDir"])
        self.assertTrue((ws.PREVIEW / p2["previewDir"] / "index.html").is_file())
        self.assertIsInstance(p2["files"], list)
        self.assertTrue(any(f.get("path") == "src/app.js" for f in p2["files"]), p2["files"])
        # preview 事件独立于 cmd_log（两者都在）
        self.assertTrue(any(e["type"] == "cmd_log" and e.get("phase") == "end" for e in evs))
        self.assertEqual(evs[-1]["state"], "DONE")

    def test_preview_failure_emits_no_preview_event(self):
        calls = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            calls.append(payload)
            if len(calls) == 1:
                return {"content": "", "tool_calls": [
                    tool_call("p1", "workspace.preview_html",
                              {"rel": "missing.html", "dest": "work"})], "usage": {}}
            return {"content": "预览失败。", "tool_calls": [], "usage": {}}

        handler = self._run(self._body("ai_prev_fail"), upstream)
        evs = sse_events(handler)
        self.assertEqual([e for e in evs if e["type"] == "preview"], [])
        self.assertTrue(any(e["type"] == "cmd_log" and e.get("phase") == "end"
                            and e.get("ok") is False for e in evs))
        self.assertEqual(evs[-1]["state"], "DONE")

    def test_preview_dir_traversal_rejected_by_backend(self):
        ok_dir = ws.serve_preview_meta("html-123", "index.html")
        self.assertFalse(ok_dir.get("ok"))
        for bad_dir in ("..", "../evil", "/etc", "a/b", ""):
            r = ws.serve_preview_meta(bad_dir, "index.html")
            self.assertFalse(r.get("ok"), bad_dir)
        for bad_file in ("../../etc/passwd", "../secret", "/etc/passwd"):
            r = ws.serve_preview_meta("html-1", bad_file)
            self.assertFalse(r.get("ok"), bad_file)


class QuestionFlowTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        self.home.mkdir(parents=True)
        _setup_ws(self.base)
        adapter.set_workspace_module(ws)
        adapter.set_plugin_module(None)
        self.cfg = _DummyConfig(self.home)
        self.prep_patch = mock.patch.object(ai_chat, "_prepared_for_task",
                                            side_effect=self._prep)
        self.cfg_patch = mock.patch("core.config.Config.load", return_value=self.cfg)
        self.prep_patch.start()
        self.cfg_patch.start()

    def tearDown(self):
        self.prep_patch.stop()
        self.cfg_patch.stop()
        adapter.set_workspace_module(None)
        self.tmp.cleanup()

    def _prep(self, config, task):
        return True, _prepared(task.get("userInput") or "hi"), None

    def _body(self, task_id, text="帮我发布 APK", extra=None):
        body = {"model": "test-model", "taskId": task_id,
                "linren": {"kind": "main", "task_id": "default", "session_id": "default",
                           "user_input": text}}
        if extra:
            body.update(extra)
        return body

    def _run(self, body, upstream):
        handler = FakeHandler({"Authorization": "Bearer key", "X-Linren-Session": "default"})
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_chat(
                handler, body, base="http://upstream.invalid/v1",
                exec_fn=lambda *a, **k: {"ok": True, "exitCode": 0, "stdout": "", "stderr": ""},
                classify_fn=lambda c: "L0", tool_context={})
        return handler

    def test_question_suspends_and_resume_continues_same_task(self):
        qblock = ("需要确认包名。\n```json\n" + json.dumps(
            {"question": "要发布到哪个包名？", "options": ["com.example.demo", "com.example.app"]},
            ensure_ascii=False) + "\n```")
        payloads = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            payloads.append(payload)
            if len(payloads) == 1:
                if on_text:
                    on_text(qblock)
                return {"content": qblock, "tool_calls": [], "usage": {}}
            if on_text:
                on_text("好，按 com.example.demo 继续。")
            return {"content": "好，按 com.example.demo 继续。", "tool_calls": [], "usage": {}}

        h1 = self._run(self._body("ai_q1"), upstream)
        evs1 = sse_events(h1)
        qs = [e for e in evs1 if e["type"] == "question"]
        self.assertEqual(len(qs), 1)
        self.assertEqual(qs[0]["question"], "要发布到哪个包名？")
        self.assertEqual(qs[0]["state"], "WAITING_ANSWER")
        self.assertEqual(qs[0]["options"], ["com.example.demo", "com.example.app"])
        self.assertEqual(evs1[-1]["type"], "done")
        self.assertEqual(evs1[-1]["state"], "WAITING_ANSWER")
        self.assertEqual(evs1[-1]["question"], "要发布到哪个包名？")
        self.assertNotIn("approval", [e["type"] for e in evs1])
        task = json.loads((self.home / "ai_tasks" / "ai_q1.json").read_text(encoding="utf-8"))
        self.assertEqual(task["state"], "WAITING_ANSWER")
        self.assertEqual(task["pendingQuestion"]["question"], "要发布到哪个包名？")
        self.assertIsNone(task["pendingApproval"])
        # 对外视图包含 pendingQuestion
        hv = FakeHandler()
        ai_chat.handle_task_status(hv, "ai_q1")
        view = hv.json_calls[-1][0]["task"]
        self.assertEqual(view["state"], "WAITING_ANSWER")
        self.assertEqual(view["pendingQuestion"]["question"], "要发布到哪个包名？")
        self.assertIsNone(view["pendingApproval"])

        # 用户补充 → 同一 taskId 续跑（走 /api/ai/answer 端点）
        h2 = FakeHandler({"Authorization": "Bearer key", "X-Linren-Session": "default"})
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_answer(
                h2, {"model": "test-model", "taskId": "ai_q1", "answer": "com.example.demo"},
                base="http://upstream.invalid/v1",
                exec_fn=lambda *a, **k: {"ok": True, "exitCode": 0, "stdout": "", "stderr": ""},
                classify_fn=lambda c: "L0", tool_context={})
        evs2 = sse_events(h2)
        self.assertEqual(evs2[0]["type"], "meta")
        self.assertTrue(evs2[0].get("resumed"))
        self.assertEqual(evs2[-1]["type"], "done")
        self.assertEqual(evs2[-1]["state"], "DONE")
        self.assertEqual(len(payloads), 2)
        msgs = payloads[1]["messages"]
        asst = [m for m in msgs if m.get("role") == "assistant" and any(
            "要发布到哪个包名" in str(tc.get("function", {}).get("arguments", ""))
            for tc in (m.get("tool_calls") or []))]
        self.assertTrue(asst, msgs)
        last = msgs[-1]
        self.assertIn(last["role"], ("tool", "user"))
        self.assertIn("com.example.demo", str(last["content"]))
        task2 = json.loads((self.home / "ai_tasks" / "ai_q1.json").read_text(encoding="utf-8"))
        self.assertEqual(task2["state"], "DONE")
        self.assertIsNone(task2["pendingQuestion"])
        self.assertIn("[用户回答]", task2["effectiveInput"])

    def test_plain_text_done_not_suspended(self):
        def upstream(base, api_key, payload, on_text=None, timeout=150):
            if on_text:
                on_text("你好，我在。")
            return {"content": "你好，我在。", "tool_calls": [], "usage": {}}

        h = self._run(self._body("ai_plain", "你好"), upstream)
        evs = sse_events(h)
        self.assertEqual([e for e in evs if e["type"] == "question"], [])
        self.assertEqual(evs[-1]["state"], "DONE")
        task = json.loads((self.home / "ai_tasks" / "ai_plain.json").read_text(encoding="utf-8"))
        self.assertIsNone(task["pendingQuestion"])

    def test_plan_with_commands_is_not_treated_as_question(self):
        plan = {"plan": {"title": "清理", "summary": "先看", "commands": ["ls /tmp"]}}
        text = "```json\n" + json.dumps(plan, ensure_ascii=False) + "\n```"

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            return {"content": text, "tool_calls": [], "usage": {}}

        h = self._run(self._body("ai_plan_q", "清理临时文件"), upstream)
        evs = sse_events(h)
        self.assertEqual([e for e in evs if e["type"] == "question"], [])
        self.assertEqual(len([e for e in evs if e["type"] == "plan"]), 1)
        self.assertEqual(evs[-1]["state"], "DONE")

    def test_question_cancel_and_approval_state_do_not_mix(self):
        qtext = '```json\n{"question":"继续吗？"}\n```'

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            return {"content": qtext, "tool_calls": [], "usage": {}}

        h = self._run(self._body("ai_qcancel", "改配置"), upstream)
        self.assertEqual(sse_events(h)[-1]["state"], "WAITING_ANSWER")
        hc = FakeHandler()
        ai_chat.handle_task_cancel(hc, {"taskId": "ai_qcancel"})
        out = hc.json_calls[-1][0]
        self.assertTrue(out["ok"])
        self.assertEqual(out["state"], "CANCELLED")
        task = json.loads((self.home / "ai_tasks" / "ai_qcancel.json").read_text(encoding="utf-8"))
        self.assertEqual(task["state"], "CANCELLED")
        self.assertIsNone(task["pendingQuestion"])

        # 审批挂起任务：pendingApproval 存在，pendingQuestion 为空
        calls = []

        def up_approval(base, api_key, payload, on_text=None, timeout=150):
            calls.append(payload)
            return {"content": "", "tool_calls": [
                tool_call("a1", "workspace.save",
                          {"rel": "x.txt", "content": "x", "dest": "work"})], "usage": {}}

        ha = self._run(self._body("ai_apq", "写文件"), up_approval)
        evs = sse_events(ha)
        self.assertEqual(evs[-1]["state"], "WAITING_INPUT")
        self.assertEqual([e for e in evs if e["type"] == "question"], [])
        ta = json.loads((self.home / "ai_tasks" / "ai_apq.json").read_text(encoding="utf-8"))
        self.assertIsNone(ta["pendingQuestion"])
        self.assertIsNotNone(ta["pendingApproval"])
        hv = FakeHandler()
        ai_chat.handle_task_status(hv, "ai_apq")
        view = hv.json_calls[-1][0]["task"]
        self.assertIsNone(view["pendingQuestion"])
        self.assertEqual(view["pendingApproval"]["toolName"], "workspace.save")

    def test_extract_questions_payload_variants(self):
        extract = ai_chat._extract_questions_payload

        qs, cleaned = extract("普通回答，没有提问。")
        self.assertIsNone(qs)
        self.assertEqual(cleaned, "普通回答，没有提问。")

        qs, _ = extract('{"commands":["ls"],"question":"x"}')
        self.assertIsNone(qs)

        qs, cleaned = extract(
            '前面说明\n```json\n{"question":"选哪个？","options":["A","B"],"reply":"请确认"}\n```'
        )
        self.assertEqual(len(qs), 1)
        self.assertEqual(qs[0]["question"], "选哪个？")
        self.assertEqual(qs[0]["options"], ["A", "B"])
        self.assertEqual(qs[0]["reply"], "请确认")
        self.assertEqual(cleaned, "前面说明")

        qs, _ = extract('{"questions":[{"question":"要继续吗？"}]}')
        self.assertEqual(len(qs), 1)
        self.assertEqual(qs[0]["question"], "要继续吗？")

        qs, _ = extract('{"question":"' + "问" * 2000 + '"}')
        self.assertEqual(len(qs[0]["question"]), 2000)  # 长度限制在 ask_user 下发时执行


class _ApkPluginManager:
    def __init__(self, tmp: Path, missing=None, warnings=None, apk_name="Demo.apk",
                 timeout_result=None):
        self.tmp = tmp
        self.missing = list(missing or [])
        self.warnings = list(warnings or [])
        self.apk_name = apk_name
        self.timeout_result = timeout_result
        self.calls = []

    def get_plugin(self, pid):
        if pid != "linren_apk_builder":
            return {"ok": False, "error": "not found", "errorClass": "not_found"}
        return {"ok": True, "record": {"pluginId": pid, "state": "green", "deleted": False}}

    def ai_invoke(self, plugin_id, tool, params, session_token, timeout):
        self.calls.append((plugin_id, tool, params, session_token, timeout))
        if tool.endswith(".preflight"):
            return {"ok": True, "exitCode": 0, "stdout": "", "stderr": "",
                    "result": {"ok": not self.missing, "tag": "linren_apk_builder",
                               "toolchain_missing": self.missing,
                               "toolchain_warnings": self.warnings}}
        if tool.endswith(".build"):
            if self.timeout_result is not None:
                return dict(self.timeout_result)
            apk = self.tmp / "private_work" / "pkg" / self.apk_name
            apk.parent.mkdir(parents=True, exist_ok=True)
            apk.write_bytes(b"PK\x03\x04FAKEAPK" + b"x" * 64)
            return {"ok": True, "exitCode": 0, "stdout": "{}", "stderr": "",
                    "result": {"status": "done", "tag": "linren_apk_builder",
                               "apk": str(apk), "package": "com.example.demo",
                               "size": apk.stat().st_size, "elapsed_s": 1.5,
                               "tier": "light", "reused": [], "rebuilt": ["assets"]}}
        return {"ok": True, "exitCode": 0, "stdout": "", "stderr": "",
                "result": {"ok": True}}


class ApkPluginLinkTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        self.home.mkdir(parents=True)
        _setup_ws(self.base)
        adapter.set_workspace_module(ws)
        adapter.set_plugin_module(None)
        self.cfg = _DummyConfig(self.home)
        self.prep_patch = mock.patch.object(ai_chat, "_prepared_for_task",
                                            side_effect=self._prep)
        self.cfg_patch = mock.patch("core.config.Config.load", return_value=self.cfg)
        self.prep_patch.start()
        self.cfg_patch.start()

    def tearDown(self):
        self.prep_patch.stop()
        self.cfg_patch.stop()
        adapter.set_plugin_module(None)
        adapter.set_workspace_module(None)
        self.tmp.cleanup()

    def _prep(self, config, task):
        return True, _prepared(task.get("userInput") or "hi"), None

    def _dispatch_build(self, mgr, args=None):
        adapter.set_plugin_module(mgr)
        body = {"pluginId": "linren_apk_builder", "tool": "linren_apk_builder.build",
                "params": {"package": "com.example.demo", "html_dir": "work",
                           "name": "Demo"}}
        if args:
            body.update(args)
        return adapter.dispatch("plugin.invoke", body, {"session_id": "default"})

    def test_preflight_missing_blocks_build_and_returns_checklist(self):
        mgr = _ApkPluginManager(self.base, missing=["aapt2", "android.jar"],
                                warnings=["apksigner 缺失：将尝试 apksig(Java) 兜底签名"])
        r = self._dispatch_build(mgr)
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"]["code"], "toolchain_missing")
        self.assertIn("aapt2", r["error"]["message"])
        d = r["data"]
        self.assertEqual(d["toolchainMissing"], ["aapt2", "android.jar"])
        self.assertEqual(d["toolchainWarnings"], ["apksigner 缺失：将尝试 apksig(Java) 兜底签名"])
        self.assertIn("aapt2", " ".join(d["setup"]["manualRequired"]))
        self.assertIn("android.jar", " ".join(d["setup"]["manualRequired"]))
        self.assertIn("toolchain_setup.sh", d["setup"]["script"])
        self.assertIn("不会自动配齐", d["setup"]["note"])
        # 只调了 preflight，没有调 build
        self.assertEqual([c[1] for c in mgr.calls], ["linren_apk_builder.preflight"])
        self.assertEqual(mgr.calls[0][4], 30)

    def test_build_archives_apk_to_session_work_and_scrubs_abs_path(self):
        mgr = _ApkPluginManager(self.base, missing=[], warnings=["zipalign 缺失"])
        r = self._dispatch_build(mgr)
        self.assertTrue(r["ok"], r)
        self.assertEqual([c[1] for c in mgr.calls],
                         ["linren_apk_builder.preflight", "linren_apk_builder.build"])
        # 未显式传 timeout：APK build 默认 600
        self.assertEqual(mgr.calls[1][4], 600)
        d = r["data"]
        art = d["artifact"]
        self.assertEqual(art["kind"], "apk")
        self.assertEqual(art["rel"], "Demo.apk")
        self.assertEqual(art["dest"], "work")
        self.assertEqual(art["name"], "Demo.apk")
        self.assertEqual(art["size"], 11 + 64)
        target = self.base / "work" / "Demo.apk"
        self.assertTrue(target.is_file())
        self.assertEqual(target.read_bytes()[:4], b"PK\x03\x04")
        # result 里的 apk 绝对路径被归档相对路径替换，且不泄露宿主路径
        self.assertEqual(d["result"]["apk"], "Demo.apk")
        raw = json.dumps(r, ensure_ascii=False)
        self.assertNotIn(str(self.base), raw)
        self.assertNotIn("private_work", raw)

        # 同名不同大小再次构建 → 加后缀，不覆盖
        mgr.apk_name = "Demo.apk"
        orig = _ApkPluginManager.ai_invoke

        def bigger(self_, plugin_id, tool, params, session_token, timeout):
            if tool.endswith(".build"):
                apk = self_.tmp / "private_work" / "pkg" / self_.apk_name
                apk.parent.mkdir(parents=True, exist_ok=True)
                apk.write_bytes(b"NEWAPK" * 30)
                return {"ok": True, "exitCode": 0, "stdout": "{}", "stderr": "",
                        "result": {"status": "done", "apk": str(apk), "size": apk.stat().st_size}}
            return orig(self_, plugin_id, tool, params, session_token, timeout)

        mgr2 = _ApkPluginManager(self.base, missing=[])
        mgr2.ai_invoke = bigger.__get__(mgr2, _ApkPluginManager)
        r2 = self._dispatch_build(mgr2)
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(r2["data"]["artifact"]["rel"], "Demo-2.apk")
        self.assertTrue((self.base / "work" / "Demo-2.apk").is_file())

    def test_build_timeout_returns_structured_error(self):
        mgr = _ApkPluginManager(self.base, missing=[], timeout_result={
            "ok": False, "error": "timeout", "errorClass": "timeout"})
        r = self._dispatch_build(mgr)
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"]["code"], "timeout")
        self.assertIn("600", r["error"]["message"])
        self.assertEqual(r["data"]["timeout"], 600)

    def test_build_artifact_emits_event_in_ai_loop(self):
        mgr = _ApkPluginManager(self.base, missing=[])
        adapter.set_plugin_module(mgr)
        calls = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            calls.append(payload)
            if len(calls) == 1:
                return {"content": "", "tool_calls": [
                    tool_call("b1", "plugin.invoke",
                              {"pluginId": "linren_apk_builder",
                               "tool": "linren_apk_builder.build",
                               "params": {"package": "com.example.demo",
                                          "html_dir": "work", "name": "Demo"}})], "usage": {}}
            return {"content": "APK 已生成，可以下载。", "tool_calls": [], "usage": {}}

        handler = FakeHandler({"Authorization": "Bearer key", "X-Linren-Session": "default"})
        body = {"model": "test-model", "taskId": "ai_apk",
                "linren": {"kind": "main", "task_id": "default", "session_id": "default",
                           "user_input": "把 work 打包成 APK"}}
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_chat(handler, body, base="http://upstream.invalid/v1",
                                exec_fn=lambda *a, **k: {"ok": True, "exitCode": 0, "stdout": "", "stderr": ""},
                                classify_fn=lambda c: "L0", tool_context={})
        evs = sse_events(handler)
        arts = [e for e in evs if e["type"] == "artifact"]
        self.assertEqual(len(arts), 1)
        self.assertEqual(arts[0]["kind"], "apk")
        self.assertEqual(arts[0]["rel"], "Demo.apk")
        self.assertEqual(arts[0]["dest"], "work")
        self.assertEqual(arts[0]["name"], "Demo.apk")
        self.assertEqual(arts[0]["size"], 11 + 64)
        self.assertEqual(arts[0]["taskId"], "ai_apk")
        self.assertTrue((self.base / "work" / "Demo.apk").is_file())
        # 回灌模型的工具消息含 artifact 且无宿主绝对路径
        tool_msgs = [m for m in calls[1]["messages"] if m.get("role") == "tool"]
        self.assertEqual(len(tool_msgs), 1)
        self.assertIn('"artifact"', tool_msgs[0]["content"])
        self.assertNotIn(str(self.base), tool_msgs[0]["content"])
        self.assertEqual(evs[-1]["state"], "DONE")


if __name__ == "__main__":
    unittest.main()
