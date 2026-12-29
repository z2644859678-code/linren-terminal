# -*- coding: utf-8 -*-
"""v1.0.44 回归测试：会话工作区隔离 + 删除彻底清理、预览忽略持久化、任意中断断点续跑、多区闲置归档。

覆盖：
  1) 会话隔离：每个窗口独立 sessions/<sid>/{work,inbox,preview,ai-memory.json}；
     default 看不到/读不到/写不进 sessions/；会话之间文件互不可见；
     旧布局自动迁移；新窗口 session-init 建目录；预览报告不跨会话回退
  2) 删除彻底清理：删文件同时清 .history 备份、预览副本、会话记忆提及项，写删除事件；
     AI 对话每轮注入「工作区变更（系统事实）」且不累积、可移除
  3) 预览忽略：dismiss 后 latest_preview_summary 返回 None、反馈消息被移除；
     新报告重置 dismissed；源文件被删后旧报告不再注入
  4) 任意中断断点续跑：CANCELLED/FAILED 保留 pendingQueue 与 toolMessages；
     续跑可带 message 追加要求；去掉重复 user、插【续跑】提示且不破坏尾部 tool 结果
  5) 多区归档：插件区（plugins_staging→archive/plugins，目录包与单文件包）、
     下载包区（各会话 work/inbox 闲置 zip/apk → archive/packages/<会话>/）；
     按 zone restore / fetch、三区 list、sweep 子结果、HTTP 路由与 CLI
  6) AI 命令跨会话访问策略 _ai_cmd_workspace_violation
  7) 原生客户端静态接线（onTaskSettled / session-init / preview-dismiss / zones / 续跑带 message）
"""
import contextlib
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


ai_chat = _load("linren_ai_chat_v1044", AGENT_DIR / "linren_ai_chat.py")
toolkits = _load("linren_toolkits_v1044", AGENT_DIR / "linren_toolkits.py")
ws = _load("linren_workspace_v1044", AGENT_DIR / "linren_workspace.py")
from core.tools import workspace_adapter as adapter  # noqa: E402


class _Headers(dict):
    def get(self, key, default=None):
        for k, v in self.items():
            if k.lower() == str(key).lower():
                return v
        return default


class FakeHandler:
    def __init__(self, sid="default", headers=None, authorized=True):
        h = {"Authorization": "Bearer key", "X-Linren-Session": sid}
        if headers:
            h.update(headers)
        self.headers = _Headers(h)
        self.authorized = authorized
        self.wfile = io.BytesIO()
        self.json_calls = []

    def _authorized(self, body=None):
        return self.authorized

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


class _WsBase(unittest.TestCase):
    ENV_KEYS = ("HUSK_LINREN_SESSIONS", "HUSK_LINREN_PLUGIN_STAGING", "HUSK_LINREN_WORK")

    def setUp(self):
        self._saved_env = {k: os.environ.get(k) for k in self.ENV_KEYS}
        for k in self.ENV_KEYS:
            os.environ.pop(k, None)
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        ws.WORK_BASE = self.base / "work"
        ws.INBOX_BASE = self.base / "inbox"
        ws.PREVIEW_BASE = self.base / "preview"
        ws.WORK, ws.INBOX, ws.PREVIEW = ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE
        for d in (ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE):
            d.mkdir(parents=True, exist_ok=True)
        ws._BOUND_SID = "default"
        adapter.set_workspace_module(ws)

    def tearDown(self):
        adapter.set_workspace_module(None)
        ws.bind_session(FakeHandler())
        self.tmp.cleanup()
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def _sessions(self):
        return self.base / "sessions"

    def _make_preview(self, sid="default", content="<html><body><h1>hello</h1></body></html>"):
        ws.bind_session(FakeHandler(sid))
        r = ws.prepare_html_preview(content=content, dest="work")
        self.assertTrue(r["ok"], r)
        return Path(r["previewDir"]).name


class SessionIsolationTests(_WsBase):
    def test_non_default_session_workspace_and_preview_live_in_own_folder(self):
        h = FakeHandler("sessA")
        ws.bind_session(h)
        r = ws.save_text("a.txt", "secret-a", "work")
        self.assertTrue(r["ok"], r)
        self.assertTrue((self._sessions() / "sessA" / "work" / "a.txt").is_file())
        prev = ws.prepare_html_preview(content="<p>A</p>", dest="work")
        self.assertTrue(prev["ok"], prev)
        self.assertEqual(Path(prev["previewDir"]).parent, self._sessions() / "sessA" / "preview")

        # 另一个会话看不到 A 的文件，也读不到
        ws.bind_session(FakeHandler("sessB"))
        self.assertEqual(ws.list_dir(ws.WORK), [])
        rd = ws.read_text("a.txt", "work")
        self.assertFalse(rd["ok"], rd)
        # B 自己写同名文件互不覆盖
        self.assertTrue(ws.save_text("a.txt", "secret-b", "work")["ok"])
        ws.bind_session(FakeHandler("sessA"))
        self.assertEqual(ws.read_text("a.txt", "work")["content"], "secret-a")

    def test_default_cannot_list_read_or_write_sessions_dir(self):
        ws.bind_session(FakeHandler("sessA"))
        ws.save_text("a.txt", "secret-a", "work")
        # 即使旧布局在 default 根下留有 sessions/，也必须从清单隐藏
        legacy = ws.WORK_BASE / "sessions" / "legacy"
        legacy.mkdir(parents=True, exist_ok=True)
        (legacy / "x.txt").write_text("old", encoding="utf-8")

        ws.bind_session(FakeHandler("default"))
        names = [e["name"] for e in ws.list_dir(ws.WORK)]
        self.assertNotIn("sessions", names)
        self.assertIsNone(ws._resolve_entry(ws.WORK, "sessions/sessA/work/a.txt"))
        saved = ws.save_text("sessions/sessA/work/evil.txt", "x", "work")
        self.assertFalse(saved["ok"])
        self.assertIn("禁止访问其他会话的工作区", saved["error"])
        rd = ws.read_text("sessions/sessA/work/a.txt", "work")
        self.assertFalse(rd["ok"])
        self.assertIn("禁止访问其他会话的工作区", rd["error"])

    def test_default_session_http_list_hides_other_sessions(self):
        ws.bind_session(FakeHandler("sessA"))
        ws.save_text("only-a.txt", "x", "work")
        h = FakeHandler("default")
        ws.dispatch(h, "GET", "/api/workspace", {}, {"dest": ["work"]})
        obj, code = h.json_calls[-1]
        self.assertEqual(code, 200)
        self.assertEqual(obj["files"], [])

    def test_session_init_creates_session_folder(self):
        h = FakeHandler("sessNew")
        ok = ws.dispatch(h, "POST", "/api/workspace/session-init", {}, {})
        self.assertTrue(ok)
        obj, code = h.json_calls[-1]
        self.assertEqual(code, 200)
        self.assertTrue(obj["ok"])
        root = self._sessions() / "sessNew"
        self.assertTrue(root.is_dir())
        for sub in ("work", "inbox", "preview"):
            self.assertTrue((root / sub).is_dir(), sub)
        self.assertEqual(Path(obj["sessionDir"]), root)

    def test_legacy_session_layout_is_migrated_on_bind(self):
        old_work = ws.WORK_BASE / "sessions" / "oldsess" / "work"
        old_work.mkdir(parents=True)
        (old_work / "old.txt").write_text("legacy", encoding="utf-8")
        ws.bind_session(FakeHandler("oldsess"))
        new_file = self._sessions() / "oldsess" / "work" / "old.txt"
        self.assertTrue(new_file.is_file())
        self.assertEqual(new_file.read_text(encoding="utf-8"), "legacy")
        self.assertFalse(old_work.exists())

    def test_preview_report_never_falls_back_across_sessions(self):
        d = self._make_preview("sessA", "<html><body>a</body></html>")
        rec = ws.record_preview_test(d, [{"type": "error", "message": "boom"}], session="sessA")
        self.assertTrue(rec["ok"], rec)
        rep_a = ws.preview_test_report("", "sessA")
        self.assertTrue(rep_a["exists"], rep_a)
        self.assertEqual(rep_a["dir"], d)
        # default 与其他会话都不能看到 A 的报告
        self.assertFalse(ws.preview_test_report("", "default").get("exists"))
        self.assertFalse(ws.preview_test_report("", "sessB").get("exists"))

    def test_session_memory_isolated_from_default(self):
        ws.bind_session(FakeHandler("sessA"))
        ws.memory_update({"op": "add", "text": "A 会话的私有事实"})
        self.assertTrue((self._sessions() / "sessA" / "ai-memory.json").is_file())
        ws.bind_session(FakeHandler("default"))
        self.assertEqual(ws.memory_load()["facts"], [])
        self.assertFalse((ws.WORK_BASE / "ai-memory.json").exists())


class DeletePurgeTests(_WsBase):
    def test_delete_purges_history_preview_memory_and_records_event(self):
        self.assertTrue(ws.save_text("old.html", "<p>v1</p>", "work")["ok"])
        self.assertTrue(ws.save_text("old.html", "<p>v2</p>", "work")["ok"])
        hist = ws.WORK / ".history" / "old.html"
        self.assertTrue(hist.exists(), "覆盖写入应产生历史版本")
        prev = ws.prepare_html_preview(rel="old.html", dest="work")
        self.assertTrue(prev["ok"], prev)
        pdir = Path(prev["previewDir"])
        self.assertTrue(pdir.is_dir())
        ws.memory_update({"op": "add", "text": "用户上传了 old.html 需要修样式"})
        ws.memory_update({"op": "add", "text": "项目主题色是蓝色"})

        res = ws.delete_entries("work", ["old.html"])
        self.assertTrue(res["ok"], res)
        self.assertEqual(res["deleted"], ["old.html"])
        self.assertFalse((ws.WORK / "old.html").exists())
        self.assertFalse(hist.exists(), "历史版本应一并清理")
        self.assertFalse(pdir.exists(), "由该文件生成的预览副本应一并清理")
        facts = ws.memory_load()["facts"]
        self.assertEqual(facts, ["项目主题色是蓝色"])
        evs = ws.deleted_events_for("default")
        self.assertEqual(len(evs), 1)
        self.assertEqual(evs[0]["rel"], "old.html")
        self.assertEqual(evs[0]["dest"], "work")

    def test_delete_directory_purges_nested_preview(self):
        self.assertTrue(ws.save_text("site/index.html", "<a>1</a>", "work")["ok"])
        prev = ws.prepare_html_preview(rel="site/index.html", dest="work")
        self.assertTrue(prev["ok"], prev)
        pdir = Path(prev["previewDir"])
        res = ws.delete_entries("work", ["site"])
        self.assertTrue(res["ok"], res)
        self.assertFalse((ws.WORK / "site").exists())
        self.assertFalse(pdir.exists(), "目录内文件生成的预览也应清理")

    def test_workspace_events_injected_once_and_removed_when_absent(self):
        ws.bind_session(FakeHandler("default"))
        ws.save_text("gone.txt", "x", "work")
        ws.delete_entries("work", ["gone.txt"])
        msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}]
        ai_chat._inject_workspace_events(msgs, "default")
        note = [m for m in msgs if str(m.get("content") or "").startswith(ai_chat._WORKSPACE_EVENT_PREFIX)]
        self.assertEqual(len(note), 1)
        self.assertIn("work/gone.txt", note[0]["content"])
        self.assertIn("已从本会话工作区删除", note[0]["content"])
        # 再注入一次仍是 1 条（替换而非累积）
        ai_chat._inject_workspace_events(msgs, "default")
        note2 = [m for m in msgs if str(m.get("content") or "").startswith(ai_chat._WORKSPACE_EVENT_PREFIX)]
        self.assertEqual(len(note2), 1)
        # 没有任何删除事件的其它会话：旧提示被移除
        ai_chat._inject_workspace_events(msgs, "sessEmpty")
        note3 = [m for m in msgs if str(m.get("content") or "").startswith(ai_chat._WORKSPACE_EVENT_PREFIX)]
        self.assertEqual(note3, [])

    def test_delete_in_session_isolated_from_default_events(self):
        ws.bind_session(FakeHandler("sessA"))
        ws.save_text("s.txt", "a", "work")
        ws.delete_entries("work", ["s.txt"])
        self.assertEqual(len(ws.deleted_events_for("sessA")), 1)
        self.assertEqual(ws.deleted_events_for("default"), [])


class PreviewDismissTests(_WsBase):
    def test_dismiss_hides_summary_and_new_report_resets(self):
        d = self._make_preview("default", "<html><body><script>getUserMedia()</script></body></html>")
        ws.bind_session(FakeHandler("default"))
        rec = ws.record_preview_test(d, [{"type": "error", "message": "TypeError: x"}], session="default")
        self.assertTrue(rec["ok"], rec)
        self.assertIsNotNone(ws.latest_preview_summary("default"))
        dis = ws.dismiss_preview_report(d, "default")
        self.assertTrue(dis["ok"], dis)
        self.assertIsNone(ws.latest_preview_summary("default"))
        rep = ws.preview_test_report(d, "default")
        self.assertTrue(rep["dismissed"])
        # 新报告重置 ignored
        rec2 = ws.record_preview_test(d, [{"type": "error", "message": "TypeError: y"}], session="default")
        self.assertTrue(rec2["ok"], rec2)
        self.assertFalse(ws.preview_test_report(d, "default")["dismissed"])
        self.assertIsNotNone(ws.latest_preview_summary("default"))

    def test_inject_preview_feedback_removed_after_dismiss(self):
        d = self._make_preview("default", "<html><body><script>alert(1)</script></body></html>")
        ws.bind_session(FakeHandler("default"))
        ws.record_preview_test(d, [{"type": "error", "message": "boom"}], session="default")
        msgs = [{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}]
        ai_chat._inject_preview_feedback(msgs, "default")
        self.assertTrue(any(str(m.get("content") or "").startswith("【预览页自动回传的测试反馈")
                            for m in msgs))
        ws.dismiss_preview_report(d, "default")
        ai_chat._inject_preview_feedback(msgs, "default")
        self.assertFalse(any(str(m.get("content") or "").startswith("【预览页自动回传的测试反馈")
                             for m in msgs), "忽略后旧反馈消息应被移除")

    def test_dismiss_http_route(self):
        d = self._make_preview("default")
        h = FakeHandler("default")
        ws.record_preview_test(d, [{"type": "error", "message": "boom"}], session="default")
        ok = ws.dispatch(h, "POST", "/api/workspace/preview-dismiss", {}, {"dir": d})
        self.assertTrue(ok)
        obj, code = h.json_calls[-1]
        self.assertEqual(code, 200)
        self.assertTrue(obj["ok"])
        self.assertTrue(obj["dismissed"])
        self.assertIsNone(ws.latest_preview_summary("default"))

    def test_source_deleted_stops_old_report_from_being_injected(self):
        self.assertTrue(ws.save_text("page.html", "<p>hi</p>", "work")["ok"])
        prev = ws.prepare_html_preview(rel="page.html", dest="work")
        self.assertTrue(prev["ok"], prev)
        d = Path(prev["previewDir"]).name
        ws.record_preview_test(d, [{"type": "error", "message": "boom"}], session="default")
        self.assertIsNotNone(ws.latest_preview_summary("default"))
        # 绕过 delete_entries 直接删源文件：预览目录还在，但摘要不应再注入
        (ws.WORK / "page.html").unlink()
        self.assertIsNone(ws.latest_preview_summary("default"))


class ResumeBreakpointTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        self.home.mkdir(parents=True)
        self.old_wb = (ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE, ws.WORK, ws.INBOX, ws.PREVIEW,
                       ws._BOUND_SID)
        ws.WORK_BASE = self.base / "work"
        ws.INBOX_BASE = self.base / "inbox"
        ws.PREVIEW_BASE = self.base / "preview"
        ws.WORK, ws.INBOX, ws.PREVIEW = ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE
        for d in (ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE):
            d.mkdir(parents=True, exist_ok=True)
        ws._BOUND_SID = "default"
        adapter.set_workspace_module(ws)
        self.cfg = mock.Mock()
        self.cfg.home = self.home
        self.prep_patch = mock.patch.object(ai_chat, "_prepared_for_task", side_effect=self._prep)
        self.cfg_patch = mock.patch("core.config.Config.load", return_value=self.cfg)
        self.prep_patch.start()
        self.cfg_patch.start()
        with ai_chat._TASK_LOCK:
            ai_chat._HUBS.clear()
            ai_chat._HUB_ORDER.clear()
            ai_chat._LIVE_TASKS.clear()

    def tearDown(self):
        self.prep_patch.stop()
        self.cfg_patch.stop()
        adapter.set_workspace_module(None)
        (ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE, ws.WORK, ws.INBOX, ws.PREVIEW,
         ws._BOUND_SID) = self.old_wb
        with ai_chat._TASK_LOCK:
            ai_chat._HUBS.clear()
            ai_chat._HUB_ORDER.clear()
            ai_chat._LIVE_TASKS.clear()
        self.tmp.cleanup()

    def _prep(self, config, task):
        return True, {
            "messages": [{"role": "system", "content": "sys"},
                         {"role": "user", "content": task.get("userInput") or "hi"}],
            "task_id": "default", "kind": "main",
            "user_input": task.get("userInput") or "hi",
            "trace_id": "trace-1044", "token_estimate": 12,
            "cache": {"static_prefix_hash": "abc", "token_hits": 0},
        }, None

    def _task_file(self, tid):
        return self.home / "ai_tasks" / (tid + ".json")

    def _new_task(self, tid, **extra):
        t = ai_chat._new_task(
            tid, model="m", session_id="default", context_task_id="default",
            message="做点事", effective_input="做点事", attachments=[],
            intent_suffix="", task_prompt="")
        t.update({"maxRounds": 40, "maxToolSteps": 80, "maxInternalSteps": 50,
                  "maxToolResultChars": 4000, "contextBudgetTokens": 32000,
                  "approvalMode": "always", "execMode": "single", "resultCompress": "smart"})
        t.update(extra)
        return t

    @staticmethod
    def _exec_ok(*a, **k):
        return {"ok": True, "exitCode": 0, "stdout": "hi", "stderr": "", "durationMs": 1}

    def _tool_msg(self, cid, text):
        tc = {"id": cid, "type": "function",
              "function": {"name": "exec", "arguments": json.dumps({"cmd": "echo " + cid})}}
        return tc, ai_chat._tool_message(tc, text)

    def test_finish_cancelled_and_failed_keep_breakpoint_done_clears(self):
        tc, tm = self._tool_msg("call_keep", "已完成步骤")
        for st in (ai_chat.STATE_CANCELLED, ai_chat.STATE_FAILED):
            tid = "ai_break_%s" % st
            task = self._new_task(tid, state=ai_chat.STATE_RUNNING, rounds=1, step=1)
            task["toolMessages"] = [{"role": "assistant", "content": "", "tool_calls": [tc]}, tm]
            task["pendingQueue"] = [tc]
            evs = []
            ai_chat._finish(FakeHandler(), self.home, task, st, evs.append)
            saved = json.loads(self._task_file(tid).read_text(encoding="utf-8"))
            self.assertEqual(saved["state"], st)
            self.assertEqual(len(saved["pendingQueue"]), 1, "中断必须保留未执行队列（断点）")
            self.assertEqual(len(saved["toolMessages"]), 2, "中断必须保留已完成工具结果")
            self.assertTrue(ai_chat.task_view(saved)["canResume"])
            self.assertEqual(evs[-1]["state"], st)

        tid = "ai_break_done"
        task = self._new_task(tid, state=ai_chat.STATE_RUNNING, rounds=1, step=1)
        task["pendingQueue"] = [tc]
        task["resultText"] = "完成了"
        ai_chat._finish(FakeHandler(), self.home, task, ai_chat.STATE_DONE, lambda e: None)
        saved = json.loads(self._task_file(tid).read_text(encoding="utf-8"))
        self.assertEqual(saved["pendingQueue"], [])
        self.assertFalse(ai_chat.task_view(saved)["canResume"])

    def test_resume_with_message_continues_from_breakpoint_and_appends_requirement(self):
        tid = "ai_resume_msg"
        tc, tm = self._tool_msg("call_done", "已完成步骤的结果")
        task = self._new_task(tid, rounds=1, step=1, state=ai_chat.STATE_CANCELLED,
                              cancelRequested=True)
        task["toolMessages"] = [{"role": "assistant", "content": "", "tool_calls": [tc]}, tm]
        ai_chat._save_task(self.home, task)

        seen = {}
        exec_calls = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            seen["messages"] = list(payload["messages"])
            return {"content": "接着做完并改红", "tool_calls": [], "usage": {}}

        h = FakeHandler()
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_task_resume(
                h, tid, {"taskId": tid, "message": "顺便把标题改红"}, base="http://upstream.invalid/v1",
                exec_fn=lambda *a, **k: exec_calls.append(a) or self._exec_ok(),
                classify_fn=lambda c: "L0", tool_context={})
        evs = []
        raw = h.wfile.getvalue().decode("utf-8", "ignore")
        for frame in raw.split("\n\n"):
            for line in frame.split("\n"):
                if line.startswith("data:"):
                    evs.append(json.loads(line[5:].strip()))
        self.assertEqual(evs[-1]["state"], "DONE", evs[-3:])
        self.assertEqual(exec_calls, [], "续跑不得重跑已完成步骤")

        msgs = seen["messages"]
        self.assertEqual(msgs[0]["role"], "system")
        first_non_system = next(i for i, m in enumerate(msgs) if m.get("role") != "system")
        self.assertTrue(str(msgs[first_non_system].get("content") or "").startswith("【续跑】"),
                        msgs[first_non_system])
        self.assertTrue(all(m.get("role") == "system" for m in msgs[:first_non_system]))
        self.assertEqual(str(msgs[-1].get("content")), "顺便把标题改红",
                         "追加要求应作为新的 user 指令接在断点后")
        contents = [str(m.get("content") or "") for m in msgs]
        self.assertIn("已完成步骤的结果", contents)
        # 原 user 指令续跑时只保留一份（不会因为续跑再追加一遍）
        self.assertEqual(len([c for c in contents if c == "做点事"]), 1)
        self.assertEqual(msgs[-2]["role"], "tool")

        saved = json.loads(self._task_file(tid).read_text(encoding="utf-8"))
        self.assertTrue(saved.get("resumedWithMessage"))
        self.assertEqual(saved["state"], "DONE")

    def test_compose_loop_messages_dedup_rules(self):
        prep = [{"role": "system", "content": "sys"}, {"role": "user", "content": "做点事"}]
        extra = [{"role": "assistant", "content": ""}, {"role": "tool", "content": "r"}]
        out = ai_chat._compose_loop_messages(prep, extra, "做点事")
        self.assertEqual(out[0], prep[0], "只剩 system 时保留原 user，消息链以 system+user 开头")
        self.assertEqual(len(out), 4)

        prep2 = [{"role": "system", "content": "sys"}, {"role": "user", "content": "旧"},
                 {"role": "assistant", "content": "ok"}, {"role": "user", "content": "做点事"}]
        out2 = ai_chat._compose_loop_messages(prep2, extra, "做点事")
        self.assertEqual(out2[-1]["content"], "r")
        self.assertEqual(len(out2), 5)
        self.assertEqual(out2[-2]["role"], "assistant")

        # 无断点（首次执行）原样返回
        out3 = ai_chat._compose_loop_messages(prep, [], "做点事")
        self.assertEqual(out3, prep)


class MultiZoneArchiveTests(unittest.TestCase):
    ENV_KEYS = ("HUSK_LINREN_TOOLKITS", "HUSK_LINREN_TOOLKIT_ARCHIVE",
                "HUSK_LINREN_PLUGIN_STAGING", "HUSK_LINREN_SESSIONS")

    def setUp(self):
        self._saved_env = {k: os.environ.get(k) for k in self.ENV_KEYS}
        for k in self.ENV_KEYS:
            os.environ.pop(k, None)
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.old_tk, self.old_ar = toolkits.TOOLKIT_BASE, toolkits.ARCHIVE_BASE
        toolkits.TOOLKIT_BASE = self.base / "toolkits"
        toolkits.ARCHIVE_BASE = self.base / "archive" / "toolkits"
        toolkits.TOOLKIT_BASE.mkdir(parents=True)
        toolkits.ARCHIVE_BASE.mkdir(parents=True)
        for d in (self.base / "work", self.base / "inbox", self.base / "plugins_staging"):
            d.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        toolkits.TOOLKIT_BASE, toolkits.ARCHIVE_BASE = self.old_tk, self.old_ar
        self.tmp.cleanup()
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v

    def test_plugin_dir_and_single_file_archive_restore(self):
        staging = self.base / "plugins_staging"
        pdir = staging / "demo-plugin"
        (pdir / "lib").mkdir(parents=True)
        (pdir / "manifest.json").write_text('{"id":"demo-plugin"}', encoding="utf-8")
        (pdir / "lib" / "run.py").write_text("print(1)", encoding="utf-8")
        (staging / "single.lrplug").write_bytes(b"PLUGIN-BYTES")

        res = toolkits.sweep_plugins(now=time.time() + 13 * 3600, hours=12)
        self.assertTrue(res["ok"], res)
        self.assertEqual(len(res["archived"]), 2)
        by_name = {a["name"]: a for a in res["archived"]}
        self.assertIn("demo-plugin", by_name)
        self.assertIn("single.lrplug", by_name)
        # 原件已删，zip 在 archive/plugins
        self.assertFalse(pdir.exists())
        self.assertFalse((staging / "single.lrplug").exists())
        ap = self.base / "archive" / "plugins"
        for a in res["archived"]:
            self.assertTrue((ap / a["file"]).is_file())
            with zipfile.ZipFile(ap / a["file"]) as zf:
                self.assertIn(toolkits.MANIFEST_IN_ARCHIVE, zf.namelist())
                man = json.loads(zf.read(toolkits.MANIFEST_IN_ARCHIVE).decode("utf-8"))
                self.assertEqual(man["kind"], "linren-plugin")
                self.assertEqual(man["zone"], "plugins")

        # 目录包恢复回同名目录
        rec_dir = by_name["demo-plugin"]
        r1 = toolkits.restore_archive("plugins", rec_dir["id"])
        self.assertTrue(r1["ok"], r1)
        self.assertTrue((pdir / "manifest.json").is_file())
        self.assertTrue((pdir / "lib" / "run.py").is_file())
        self.assertFalse((ap / rec_dir["file"]).exists())
        # 单文件包恢复回插件区根
        rec_file = by_name["single.lrplug"]
        r2 = toolkits.restore_archive("plugins", rec_file["id"])
        self.assertTrue(r2["ok"], r2)
        self.assertEqual((staging / "single.lrplug").read_bytes(), b"PLUGIN-BYTES")

        # 三区汇总
        zones = {z["zone"]: z for z in toolkits.list_toolkits()["zones"]}
        self.assertEqual(set(zones), {"toolkits", "plugins", "packages"})
        self.assertEqual(zones["plugins"]["label"], "插件区")
        self.assertEqual(zones["plugins"]["count"], 0, "恢复后插件区归档清空")

    def test_package_sweep_per_session_and_restore_fetch(self):
        wa = self.base / "sessions" / "sessA" / "work"
        wa.mkdir(parents=True)
        big = wa / "app.zip"
        big.write_bytes(b"ZIPDATA-A" * 100)
        keep = wa / "notes.txt"
        keep.write_text("keep", encoding="utf-8")
        wd = self.base / "work"
        apk = wd / "tool.apk"
        apk.write_bytes(b"APKDATA")

        res = toolkits.sweep_packages(now=time.time() + 13 * 3600, hours=12)
        self.assertTrue(res["ok"], res)
        names = sorted((a["sessionId"], a["dest"], a["rel"]) for a in res["archived"])
        self.assertEqual(names, [("default", "work", "tool.apk"), ("sessA", "work", "app.zip")])
        self.assertFalse(big.exists())
        self.assertFalse(apk.exists())
        self.assertTrue(keep.is_file(), "非包文件不能动")

        pa = self.base / "archive" / "packages"
        rec_a = [a for a in res["archived"] if a["sessionId"] == "sessA"][0]
        rec_d = [a for a in res["archived"] if a["sessionId"] == "default"][0]
        self.assertEqual(rec_a["file"], "sessA/" + Path(rec_a["file"]).name, "下载包按会话分区记录")
        self.assertTrue((pa / rec_a["file"]).is_file(), "下载包按会话分区")
        self.assertTrue((pa / rec_d["file"]).is_file())
        with zipfile.ZipFile(pa / rec_a["file"]) as zf:
            man = json.loads(zf.read(toolkits.MANIFEST_IN_ARCHIVE).decode("utf-8"))
            self.assertEqual(man["kind"], "linren-package")
            self.assertEqual(man["rel"], "app.zip")

        # fetch 只解到指定目录，不动归档与工作区
        out = self.base / "fetched"
        fr = toolkits.fetch_archive("packages", rec_a["id"], out)
        self.assertTrue(fr["ok"], fr)
        self.assertEqual((out / "app.zip").read_bytes(), b"ZIPDATA-A" * 100)
        self.assertTrue((pa / rec_a["file"]).is_file())
        self.assertFalse(big.exists())

        zones = {z["zone"]: z for z in toolkits.list_toolkits()["zones"]}
        self.assertEqual(zones["packages"]["count"], 2, "下载包区汇总应统计按会话子目录里的归档")
        self.assertEqual(zones["packages"]["label"], "下载包区")

        # restore 回原会话工作区原位
        rr = toolkits.restore_archive("packages", rec_a["id"])
        self.assertTrue(rr["ok"], rr)
        self.assertEqual(rr["sessionId"], "sessA")
        self.assertTrue(big.is_file())
        self.assertEqual(big.read_bytes(), b"ZIPDATA-A" * 100)
        rd = toolkits.restore_archive("packages", rec_d["id"])
        self.assertTrue(rd["ok"], rd)
        self.assertTrue((wd / "tool.apk").is_file())

    def test_sweep_returns_multi_zone_sections(self):
        (self.base / "plugins_staging" / "p.lrplug").write_bytes(b"x")
        res = toolkits.sweep(now=time.time() + 13 * 3600, hours=12)
        self.assertTrue(res["ok"], res)
        self.assertIn("plugins", res)
        self.assertIn("packages", res)
        self.assertTrue(res["plugins"]["ok"])
        self.assertTrue(res["packages"]["ok"])
        self.assertEqual(len(res["plugins"]["archived"]), 1)

    def test_http_zone_routes_and_cli(self):
        (self.base / "plugins_staging" / "route.lrplug").write_bytes(b"route-plugin")
        h = FakeHandler()
        toolkits.dispatch(h, "GET", "/api/toolkits/zones", {}, {})
        obj, code = h.json_calls[-1]
        self.assertEqual(code, 200)
        self.assertEqual({z["zone"] for z in obj["zones"]}, {"toolkits", "plugins", "packages"})

        toolkits.dispatch(h, "POST", "/api/toolkits/archive-zone", {}, {"zone": "plugins", "name": "route.lrplug"})
        arch, code = h.json_calls[-1]
        self.assertEqual(code, 200)
        self.assertTrue(arch["ok"], arch)
        aid = arch["archived"]["id"]

        out = self.base / "out-cli"
        toolkits.dispatch(h, "POST", "/api/toolkits/fetch", {},
                          {"zone": "plugins", "archive": aid, "out": str(out)})
        fobj, code = h.json_calls[-1]
        self.assertEqual(code, 200)
        self.assertTrue(fobj["ok"], fobj)
        self.assertEqual((out / "route.lrplug").read_bytes(), b"route-plugin")

        buf = io.StringIO()
        with contextlib.redirect_stdout(buf):
            rc = toolkits._cli(["list"])
        self.assertEqual(rc, 0)
        listed = json.loads(buf.getvalue())
        self.assertIn("zones", listed)

        buf2 = io.StringIO()
        out2 = self.base / "out-cli2"
        with contextlib.redirect_stdout(buf2):
            rc2 = toolkits._cli(["fetch", "plugins", aid, "--out", str(out2)])
        self.assertEqual(rc2, 0)
        self.assertEqual((out2 / "route.lrplug").read_bytes(), b"route-plugin")


class AiCmdIsolationPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.agent = _load("linren_agent_v1044", AGENT_DIR / "linren-agent.py")

    def _violation(self, cmd, sid):
        return self.agent._ai_cmd_workspace_violation(cmd, sid)

    def test_blocks_other_sessions_and_default_roots_for_non_default(self):
        v = self._violation
        self.assertIsNotNone(v("cat ~/.linren/sessions/sessB/work/a.txt", "sessA"))
        self.assertIsNotNone(v("cat /root/.linren/sessions/sessB/work/a.txt", "sessA"))
        self.assertIsNotNone(v("ls ~/.linren", "sessA"))
        self.assertIsNotNone(v("cat ~/.linren/work/a.txt", "sessA"), "非 default 不能读全局工作区")
        self.assertIsNotNone(v("cat ~/.linren/inbox/a.txt", "sessA"))
        self.assertIsNotNone(v("cat sessions/sessA/work/a.txt", "sessB"), "命令行里直接拼其他会话目录")
        self.assertIsNotNone(v("cat ~/.linren/agent/../sessions/sessB/work/a.txt", "sessA"))

    def test_allows_own_session_and_archive_tool_dirs(self):
        v = self._violation
        self.assertIsNone(v("cat ~/.linren/sessions/sessA/work/a.txt", "sessA"))
        self.assertIsNone(v("cat sessions/sessA/work/a.txt", "sessA"))
        self.assertIsNone(v("python3 ~/.linren/agent/linren_toolkits.py list", "sessA"))
        self.assertIsNone(v("python3 ~/.linren/agent/linren_toolkits.py fetch packages x --out .", "sessA"))
        self.assertIsNone(v("unzip -l ~/.linren/archive/packages/sessA/x.zip", "sessA"))
        self.assertIsNone(v("ls ~/.linren/toolkits/demo", "sessA"))
        self.assertIsNone(v("ls ~/.linren/plugins_staging", "sessA"))
        self.assertIsNone(v("cat ~/.linren/work/a.txt", "default"))
        self.assertIsNotNone(v("ls sessions/sessA/work", "default"), "default 也不能读会话目录")


class ClientStaticWiringTests(unittest.TestCase):
    def _read(self, rel):
        return (ROOT / rel).read_text(encoding="utf-8")

    def test_chat_backend_keeps_pending_on_abort(self):
        src = self._read("app/src/main/java/com/linren/terminal/LinrenChatBackend.kt")
        self.assertIn("var onTaskSettled: ((String) -> Unit)? = null", src)
        self.assertIn("session.onTaskSettled?.invoke(taskId)", src)
        # 正常完成才清 pendingTaskId
        self.assertIn('if (finalState == "CANCELLED" || finalState == "FAILED")', src)

    def test_home_session_init_resume_with_message_and_dismiss(self):
        src = self._read("app/src/main/java/com/linren/terminal/LinrenHome.kt")
        self.assertIn("initSessionWorkspace(s.id)", src)
        self.assertIn('"/api/workspace/session-init"', src)
        self.assertIn('"/api/workspace/preview-dismiss"', src)
        self.assertIn('put("message", msg)', src)
        self.assertIn("appendUserMessage(", src)
        self.assertIn('"/api/ai/task/${pt.taskId}/resume"', src)
        self.assertIn("sess.onTaskSettled", src)

    def test_ops_and_settings_multi_zone(self):
        ops = self._read("app/src/main/java/com/linren/terminal/LinrenOps.kt")
        self.assertIn("zone: String", ops)
        self.assertIn('"zones"', ops)
        self.assertIn("fun restoreToolkit(id: String, zone: String", ops)
        self.assertIn('optJSONObject("plugins")', ops)
        self.assertIn('optJSONObject("packages")', ops)
        self.assertIn("toolkitsArchived", ops)
        st = self._read("app/src/main/java/com/linren/terminal/LinrenSettings.kt")
        self.assertIn("a.zone", st)
        self.assertIn("zoneLabel", st)

    def test_guest_agent_routes_and_cli_present(self):
        src = self._read("app/src/main/assets/linren/agent/linren_toolkits.py")
        for token in ("def _cli", "MANIFEST_IN_ARCHIVE", "ZONE_LABELS", "def fetch_archive",
                      "def archive_plugin", "def sweep_packages", "def restore_archive"):
            self.assertIn(token, src)
        agent = self._read("app/src/main/assets/linren/agent/linren-agent.py")
        self.assertIn("def _ai_cmd_workspace_violation", agent)
        self.assertIn("policy_blocked", agent)
        ws_src = self._read("app/src/main/assets/linren/agent/linren_workspace.py")
        self.assertIn('"/api/workspace/session-init"', ws_src)
        self.assertIn('"/api/workspace/preview-dismiss"', ws_src)
        self.assertIn("def deleted_events_for", ws_src)
        self.assertIn("def dismiss_preview_report", ws_src)


if __name__ == "__main__":
    unittest.main()
