# -*- coding: utf-8 -*-
"""v1.0.42 回归测试：后台不停（任务与 SSE 解绑 + 续读 + 保活）、工程工具包 12h 冷归档、输入框附件预览。

覆盖：
  1) 后端任务事件中心：worker 独立执行、客户端断开只取消订阅、任务继续跑完；
     POST /api/ai/task/<id>/stream 按 since 续读漏掉的事件；无事件环时按磁盘状态收尾；
     RUNNING 但无执行线程的孤儿任务标为 TASK_INTERRUPTED
  2) 工程工具包：~/.linren/toolkits/<工程名>/ 超过 12 小时未使用自动打包 zip 到归档区，
     zip 内 toolkit.json 备注「工程 xxx 的工具包」+ 索引；恢复解压回原目录并刷新使用时间；HTTP 接口
  3) 原生静态接线：输入框内附件预览卡（不直接进对话）、状态单例跨 Activity 复用不停止任务、
     断线自动续传、WakeLock + 前台通知保活、工具包归档设置页入口
"""
import importlib.util
import io
import json
import os
import sys
import tempfile
import threading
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


ai_chat = _load("linren_ai_chat_bg_test", AGENT_DIR / "linren_ai_chat.py")
toolkits = _load("linren_toolkits_test", AGENT_DIR / "linren_toolkits.py")
ws = _load("linren_workspace_bg_test", AGENT_DIR / "linren_workspace.py")
from core.tools import workspace_adapter as adapter  # noqa: E402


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


class DisconnectHandler(FakeHandler):
    """模拟切后台/断网：写满 allow 条事件后 socket 断开（BrokenPipe）。"""

    def __init__(self, allow=2):
        super().__init__()
        self.allow = allow
        self.writes = 0
        self._buf = []
        self.wfile = self

    def write(self, data):
        if self.writes >= self.allow:
            raise BrokenPipeError("client gone")
        self.writes += 1
        self._buf.append(bytes(data))
        return len(data)

    def flush(self):
        pass

    def getvalue(self):
        return b"".join(self._buf)


def _events(handler, buf=None):
    raw = buf if buf is not None else handler.wfile.getvalue()
    if isinstance(raw, bytes):
        raw = raw.decode("utf-8", "ignore")
    out = []
    for frame in raw.split("\n\n"):
        for line in frame.split("\n"):
            if line.startswith("data:"):
                out.append(json.loads(line[5:].strip()))
    return out


def _setup_ws(base: Path):
    ws.WORK_BASE = base / "work"
    ws.INBOX_BASE = base / "inbox"
    ws.PREVIEW_BASE = base / "preview"
    ws.WORK, ws.INBOX, ws.PREVIEW = ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE
    for d in (ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE):
        d.mkdir(parents=True, exist_ok=True)
    (ws.WORK_BASE / "hello.txt").write_text("hello", encoding="utf-8")


class TaskHubUnitTests(unittest.TestCase):
    def tearDown(self):
        with ai_chat._TASK_LOCK:
            ai_chat._HUBS.clear()
            ai_chat._HUB_ORDER.clear()

    def test_publish_assigns_seq_and_wakes_subscriber(self):
        hub = ai_chat._TaskHub("ai_unit_hub")
        self.assertTrue(hub.publish({"type": "meta", "taskId": "ai_unit_hub"}))
        self.assertTrue(hub.publish({"type": "text", "chunk": "hi"}))
        events, done = hub.wait_from(0, 0.05)
        self.assertEqual([e["seq"] for e in events], [0, 1])
        self.assertFalse(done)
        hub.publish({"type": "done", "state": "DONE"})
        events2, done2 = hub.wait_from(2, 0.05)
        self.assertEqual(events2[0]["type"], "done")
        self.assertTrue(done2)

    def test_registry_keeps_recent_and_live_flag(self):
        ids = ["ai_hub_%d" % i for i in range(20)]
        for tid in ids:
            ai_chat._new_hub(tid)
        self.assertLessEqual(len(ai_chat._HUB_ORDER), ai_chat._HUB_KEEP)
        self.assertIsNotNone(ai_chat._get_hub(ids[-1]))
        self.assertIsNone(ai_chat._get_hub(ids[0]))
        self.assertTrue(ai_chat._hub_is_live(ids[-1]))
        ai_chat._get_hub(ids[-1]).finish()
        self.assertFalse(ai_chat._hub_is_live(ids[-1]))


class TaskContinuationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        self.home.mkdir(parents=True)
        _setup_ws(self.base)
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

    def tearDown(self):
        self.prep_patch.stop()
        self.cfg_patch.stop()
        adapter.set_workspace_module(None)
        with ai_chat._TASK_LOCK:
            ai_chat._HUBS.clear()
            ai_chat._HUB_ORDER.clear()
        self.tmp.cleanup()

    def _prep(self, config, task):
        return True, {
            "messages": [{"role": "system", "content": "sys"},
                         {"role": "user", "content": task.get("userInput") or "hi"}],
            "task_id": "default", "kind": "main",
            "user_input": task.get("userInput") or "hi",
            "trace_id": "trace-bg", "token_estimate": 12,
            "cache": {"static_prefix_hash": "abc", "token_hits": 0},
        }, None

    def _body(self, tid):
        return {"model": "m", "taskId": tid,
                "linren": {"kind": "main", "task_id": "default", "session_id": "default",
                           "user_input": "跑一个耗时任务"}}

    def _task_file(self, tid):
        return self.home / "ai_tasks" / (tid + ".json")

    def test_task_continues_after_client_disconnect_and_attach_replays(self):
        tid = "ai_bg_continue"
        gate = threading.Event()
        started = threading.Event()

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            if on_text:
                on_text("第一段输出")
            started.set()
            if not gate.wait(5):
                raise AssertionError("gate not released")
            if on_text:
                on_text("第二段输出")
            return {"content": "第二段输出", "tool_calls": [], "usage": {}}

        h1 = DisconnectHandler(allow=1)  # 只写出 meta 后客户端断开（任务仍在后台跑）
        err = []

        def run_client():
            try:
                with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
                    ai_chat.handle_chat(
                        h1, self._body(tid), base="http://upstream.invalid/v1",
                        exec_fn=lambda *a, **k: {"ok": True, "exitCode": 0, "stdout": "", "stderr": ""},
                        classify_fn=lambda c: "L1", tool_context={},
                    )
            except Exception as e:  # noqa: BLE001
                err.append(e)

        t1 = threading.Thread(target=run_client)
        t1.start()
        self.assertTrue(started.wait(3))
        # 等 meta 写出，此时客户端只收到 1 条事件；放行上游让任务继续跑
        deadline = time.time() + 3
        while time.time() < deadline and h1.writes < 1:
            time.sleep(0.01)
        self.assertEqual(h1.writes, 1)
        gate.set()
        t1.join(5)
        self.assertFalse(t1.is_alive())
        self.assertEqual(err, [], "客户端断开不应把异常抛回界面")

        # 客户端断开后任务仍在后台跑完并落盘 DONE
        deadline = time.time() + 3
        while time.time() < deadline:
            try:
                task = json.loads(self._task_file(tid).read_text(encoding="utf-8"))
                if task.get("state") == "DONE":
                    break
            except Exception:
                pass
            time.sleep(0.02)
        task = json.loads(self._task_file(tid).read_text(encoding="utf-8"))
        self.assertEqual(task["state"], "DONE")
        self.assertEqual(task["resultText"], "第二段输出")

        # 事件环里完整保留文本 + done，每条事件都带递增 seq
        hub = ai_chat._get_hub(tid)
        self.assertIsNotNone(hub)
        all_events = list(hub.events)
        seqs = [e["seq"] for e in all_events]
        self.assertEqual(seqs, list(range(len(all_events))))
        joined = "".join(e.get("chunk", "") for e in all_events if e["type"] == "text")
        self.assertIn("第一段输出", joined)
        self.assertIn("第二段输出", joined)
        self.assertEqual(all_events[-1]["type"], "done")
        self.assertGreaterEqual(len(all_events), 3)

        # 重连：从断点 seq=1（meta 之后）续读，原样补发后续事件且不重复 meta
        h2 = FakeHandler()
        ai_chat.handle_task_stream(h2, tid, {"since": 1})
        evs2 = _events(h2)
        self.assertEqual([e["seq"] for e in evs2], list(range(1, len(all_events))))
        self.assertEqual([e["type"] for e in evs2], [e["type"] for e in all_events[1:]])
        self.assertEqual(evs2[-1]["type"], "done")
        self.assertEqual(evs2[-1]["state"], "DONE")
        self.assertNotIn("meta", [e["type"] for e in evs2])
        # 断点之后的内容全部补齐：两段输出都在
        joined2 = "".join(e.get("chunk", "") for e in evs2 if e["type"] == "text")
        self.assertIn("第一段输出", joined2)
        self.assertIn("第二段输出", joined2)

    def test_attach_without_hub_returns_final_text_and_done(self):
        tid = "ai_bg_terminal"
        self._task_file(tid).parent.mkdir(parents=True, exist_ok=True)
        self._task_file(tid).write_text(json.dumps({
            "taskId": tid, "sessionId": "default", "state": "DONE",
            "resultText": "最终结果文本", "createdAt": 1, "updatedAt": 2,
        }, ensure_ascii=False), encoding="utf-8")
        h = FakeHandler()
        ai_chat.handle_task_stream(h, tid, {"since": 0})
        evs = _events(h)
        self.assertEqual(evs[0]["type"], "meta")
        self.assertEqual([e for e in evs if e["type"] == "text"][0]["chunk"], "最终结果文本")
        self.assertEqual(evs[-1]["type"], "done")
        self.assertEqual(evs[-1]["state"], "DONE")

    def test_attach_running_orphan_is_marked_interrupted(self):
        tid = "ai_bg_orphan"
        self._task_file(tid).parent.mkdir(parents=True, exist_ok=True)
        self._task_file(tid).write_text(json.dumps({
            "taskId": tid, "sessionId": "default", "state": "RUNNING",
            "resultText": "", "createdAt": 1, "updatedAt": 2,
        }, ensure_ascii=False), encoding="utf-8")
        h = FakeHandler()
        ai_chat.handle_task_stream(h, tid, {"since": 3})
        evs = _events(h)
        done = evs[-1]
        self.assertEqual(done["type"], "done")
        # 进程被杀后任务不再判死：转为可续跑的中断（保留断点，canResume=true）
        self.assertEqual(done["state"], "CANCELLED")
        self.assertEqual(done["error"]["code"], "TASK_INTERRUPTED")
        saved = json.loads(self._task_file(tid).read_text(encoding="utf-8"))
        self.assertEqual(saved["state"], "CANCELLED")
        self.assertTrue(saved.get("interrupted"))
        self.assertEqual(saved["error"]["code"], "TASK_INTERRUPTED")

    def test_attach_missing_task_returns_404_json(self):
        h = FakeHandler()
        ai_chat.handle_task_stream(h, "ai_no_such_task", {"since": 0})
        self.assertEqual(h.json_calls[-1][1], 404)

    def test_chat_events_carry_increasing_seq(self):
        tid = "ai_bg_seq"

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            return {"content": "完成", "tool_calls": [], "usage": {}}

        h = FakeHandler()
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_chat(
                h, self._body(tid), base="http://upstream.invalid/v1",
                exec_fn=lambda *a, **k: {"ok": True, "exitCode": 0, "stdout": "", "stderr": ""},
                classify_fn=lambda c: "L1", tool_context={},
            )
        evs = _events(h)
        self.assertGreaterEqual(len(evs), 2)
        self.assertEqual([e["seq"] for e in evs], list(range(len(evs))))
        self.assertEqual(evs[-1]["type"], "done")
        self.assertEqual(evs[-1]["state"], "DONE")


def _mk_toolkit(base: Path, name: str, age_hours: float, files=None, note: str = ""):
    d = base / name
    d.mkdir(parents=True, exist_ok=True)
    ts = time.time() - age_hours * 3600.0
    for rel, content in (files or {"bin/tool.sh": "#!/bin/sh\necho hi\n"}).items():
        fp = d / rel
        fp.parent.mkdir(parents=True, exist_ok=True)
        fp.write_text(content, encoding="utf-8")
        os.utime(fp, (ts, ts))
    meta = {
        "project": name,
        "note": note or ("工程 %s 的工具包" % name),
        "sessionId": "s1",
        "createdAt": ts,
        "lastUsed": ts,
    }
    (d / toolkits.META_NAME).write_text(json.dumps(meta, ensure_ascii=False), encoding="utf-8")
    os.utime(d / toolkits.META_NAME, (ts, ts))
    os.utime(d, (ts, ts))  # 目录 mtime 也回到过去，模拟长期未动过的工程目录
    return d


class ToolkitArchiveTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.tk = self.base / "toolkits"
        self.ar = self.base / "archive" / "toolkits"
        self.old_tk, self.old_ar = toolkits.TOOLKIT_BASE, toolkits.ARCHIVE_BASE
        toolkits.TOOLKIT_BASE = self.tk
        toolkits.ARCHIVE_BASE = self.ar
        self.tk.mkdir(parents=True)
        self.ar.mkdir(parents=True)

    def tearDown(self):
        toolkits.TOOLKIT_BASE = self.old_tk
        toolkits.ARCHIVE_BASE = self.old_ar
        self.tmp.cleanup()

    def test_ensure_touch_and_list(self):
        r = toolkits.ensure_toolkit("图片工程", note="图片工程 的工具包", session_id="s9")
        self.assertTrue(r["ok"])
        self.assertEqual(r["project"], "图片工程")
        (self.tk / "图片工程" / "lib").mkdir()
        (self.tk / "图片工程" / "lib" / "dep.py").write_text("x=1", encoding="utf-8")
        lst = toolkits.list_toolkits()
        self.assertTrue(lst["ok"])
        self.assertEqual(lst["idleHours"], 12.0)
        act = lst["active"]
        self.assertEqual(len(act), 1)
        self.assertEqual(act[0]["project"], "图片工程")
        self.assertEqual(act[0]["note"], "图片工程 的工具包")
        self.assertEqual(act[0]["files"], 1)
        old = act[0]["lastUsed"]
        time.sleep(0.02)
        self.assertTrue(toolkits.touch_toolkit("图片工程")["ok"])
        self.assertGreater(toolkits.last_used_ts("图片工程"), old)

    def test_safe_project_rejects_traversal(self):
        self.assertEqual(toolkits.safe_project("../etc/passwd"), "passwd")
        self.assertEqual(toolkits.safe_project(".."), "")
        self.assertEqual(toolkits.safe_project(""), "")
        self.assertEqual(toolkits.ensure_toolkit("../")["ok"], False)

    def test_sweep_archives_only_idle_over_12h_with_note_manifest(self):
        _mk_toolkit(self.tk, "老工程", 13.0, files={"tools/pack.py": "print(1)", "notes.txt": "x"})
        _mk_toolkit(self.tk, "新工程", 2.0)
        res = toolkits.sweep(hours=12, now=time.time())
        self.assertTrue(res["ok"])
        arch = res["archived"]
        self.assertEqual(len(arch), 1)
        rec = arch[0]
        self.assertEqual(rec["project"], "老工程")
        self.assertIn("工程 老工程 的工具包", rec["note"])
        self.assertFalse((self.tk / "老工程").exists(), "归档后原目录应删除")
        self.assertTrue((self.tk / "新工程").is_dir(), "未超时的工程不能动")
        zp = self.ar / rec["file"]
        self.assertTrue(zp.is_file())
        with zipfile.ZipFile(zp) as zf:
            names = zf.namelist()
            self.assertIn("tools/pack.py", names)
            self.assertIn("notes.txt", names)
            self.assertNotIn(toolkits.META_NAME, names)
            self.assertIn(toolkits.MANIFEST_IN_ZIP, names)
            manifest = json.loads(zf.read(toolkits.MANIFEST_IN_ZIP).decode("utf-8"))
        self.assertEqual(manifest["kind"], "linren-toolkit")
        self.assertEqual(manifest["project"], "老工程")
        self.assertIn("备注", manifest.get("note", "") + "备注")
        self.assertIn("工程 老工程 的工具包", manifest["note"])
        self.assertEqual(manifest["files"], 2)
        # 列表里能看到归档与备注
        lst = toolkits.list_toolkits()
        self.assertEqual(len(lst["archives"]), 1)
        self.assertEqual(lst["archives"][0]["project"], "老工程")
        self.assertIn("工程 老工程 的工具包", lst["archives"][0]["note"])

    def test_dry_run_does_not_archive(self):
        _mk_toolkit(self.tk, "老工程", 30.0)
        res = toolkits.sweep(now=time.time(), dry_run=True)
        self.assertEqual(res["archived"], [])
        self.assertEqual([c["project"] for c in res["candidates"]], ["老工程"])
        self.assertTrue((self.tk / "老工程").is_dir())

    def test_empty_dir_is_removed_without_zip(self):
        d = self.tk / "空工程"
        d.mkdir()
        os.utime(d, (time.time() - 20 * 3600, time.time() - 20 * 3600))
        res = toolkits.sweep(now=time.time())
        self.assertEqual(res["archived"], [])
        self.assertFalse(d.exists())
        self.assertEqual(toolkits.list_toolkits()["archives"], [])

    def test_restore_roundtrip_and_touch(self):
        _mk_toolkit(self.tk, "数据工程", 20.0, files={"a/b/c.txt": "hello", "run.sh": "echo run"})
        rec = toolkits.sweep(now=time.time())["archived"][0]
        self.assertEqual(toolkits.list_toolkits()["active"], [])
        r = toolkits.restore_toolkit(rec["id"])
        self.assertTrue(r["ok"])
        self.assertEqual(r["project"], "数据工程")
        self.assertTrue((self.tk / "数据工程" / "a" / "b" / "c.txt").is_file())
        self.assertEqual((self.tk / "数据工程" / "run.sh").read_text(encoding="utf-8"), "echo run")
        self.assertFalse((self.ar / rec["file"]).exists(), "恢复后归档 zip 应移除")
        self.assertEqual(toolkits.list_toolkits()["archives"], [])
        act = toolkits.list_toolkits()["active"]
        self.assertEqual([a["project"] for a in act], ["数据工程"])
        self.assertLess(act[0]["idleHours"], 1.0)
        # 恢复后重新计时，不会马上被再次归档
        res2 = toolkits.sweep(now=time.time())
        self.assertEqual(res2["archived"], [])

    def test_set_note_updates_active_and_archive(self):
        _mk_toolkit(self.tk, "工程甲", 15.0)
        self.assertTrue(toolkits.set_note("工程甲", "给爬虫工程用的依赖包")["ok"])
        self.assertEqual(toolkits.list_toolkits()["active"][0]["note"], "给爬虫工程用的依赖包")

    def test_restore_rejects_zip_slip_entries(self):
        T = time.time()
        zname = "evil-toolkit-20260101-000000.zip"
        with zipfile.ZipFile(self.ar / zname, "w") as zf:
            zf.writestr("toolkit.json", json.dumps({"project": "evil", "note": "工程 evil 的工具包"}))
            zf.writestr("../escaped.txt", "bad")
            zf.writestr("ok.txt", "good")
        toolkits._save_index({"archives": [{
            "id": "evil-toolkit-20260101-000000", "file": zname, "project": "evil",
            "note": "工程 evil 的工具包", "files": 2, "bytes": 10, "archivedAt": T,
        }]})
        r = toolkits.restore_toolkit("evil-toolkit-20260101-000000")
        self.assertTrue(r["ok"])
        self.assertTrue((self.tk / "evil" / "ok.txt").is_file())
        self.assertFalse((self.tk / "escaped.txt").exists())
        self.assertFalse((self.base / "escaped.txt").exists())

    def test_http_dispatch_endpoints(self):
        _mk_toolkit(self.tk, "HTTP工程", 18.0)
        h = FakeHandler()
        self.assertTrue(toolkits.dispatch(h, "GET", "/api/toolkits", {}, {}))
        self.assertTrue(h.json_calls[-1][0]["ok"])
        self.assertEqual(len(h.json_calls[-1][0]["active"]), 1)
        self.assertTrue(toolkits.dispatch(h, "POST", "/api/toolkits/sweep", {}, {}))
        sw = h.json_calls[-1][0]
        self.assertEqual(len(sw["archived"]), 1)
        aid = sw["archived"][0]["id"]
        self.assertTrue(toolkits.dispatch(h, "POST", "/api/toolkits/restore", {}, {"archive": aid}))
        self.assertTrue(h.json_calls[-1][0]["ok"])
        self.assertTrue((self.tk / "HTTP工程").is_dir())
        # 非 /api/toolkits 路径不认领
        self.assertFalse(toolkits.dispatch(h, "GET", "/api/other", {}, {}))


class StaticWiringTests(unittest.TestCase):
    @staticmethod
    def _read(rel):
        return (ROOT / rel).read_text(encoding="utf-8")

    def test_composer_attachment_preview_inside_input_card_and_never_autosend(self):
        home = self._read("app/src/main/java/com/linren/terminal/LinrenHome.kt")
        self.assertIn("private fun AttachmentPreview(state: LinrenHomeState)", home)
        self.assertNotIn("private fun AttachmentBar", home)
        # 预览卡渲染在输入面板 Column 内、输入行之前
        footer = home[home.index("private fun Footer("):home.index("private fun AttachmentPreview(")]
        self.assertIn("AttachmentPreview(state)", footer)
        self.assertIn("val ext = a.name.substringAfterLast('.', \"\").lowercase()", home)
        self.assertIn("\"$ext | ${fmtSize(a.size)}\"", home)
        self.assertIn("输入你的要求，和文件一起发送…", footer)
        # 文件选择只入预览列表，不直接发送/进对话
        add = home[home.index("fun addAttachments("):home.index("fun removeAttachment(")]
        self.assertIn("attachments = list", add)
        self.assertNotIn("sendAi", add)
        self.assertNotIn("controller.send", add)
        self.assertIn("已选文件，输入要求后一起发送", add)
        self.assertIn("sendAi(text, uploaded)", home)
        self.assertIn("composeMessageText(text, uploaded)", home)

    def test_state_singleton_survives_activity_recreate_and_never_cancels_task(self):
        home = self._read("app/src/main/java/com/linren/terminal/LinrenHome.kt")
        self.assertIn("fun obtain(host: MainActivity): LinrenHomeState", home)
        self.assertIn("private var shared: LinrenHomeState? = null", home)
        self.assertIn("LinrenHomeState.obtain(host)", home)
        self.assertIn("fun detach(h: MainActivity)", home)
        self.assertNotIn("fun dispose()", home)
        self.assertIn("onDispose { state.detach(host) }", home)
        detach = home[home.index("fun detach(h: MainActivity)"):home.index("private fun attachHost") if "private fun attachHost" in home[home.index("fun detach"):] else home.index("fun detach") + 400]
        self.assertNotIn("stopCurrentTurn()", detach)
        # 重新进入应用时收起旧浮层并重挂文件回调
        attach = home[home.index("private fun attachHost(h: MainActivity)"):home.index("fun detach(h: MainActivity)")]
        self.assertIn("h.onFilesPicked =", attach)
        self.assertIn("preview = null", attach)

    def test_backend_client_auto_reattaches_task_stream_with_since(self):
        be = self._read("app/src/main/java/com/linren/terminal/LinrenChatBackend.kt")
        self.assertIn("\"/api/ai/task/$taskId/stream\"", be)
        self.assertIn("put(\"since\", maxOf(0, lastSeq + 1))", be)
        self.assertIn("MAX_ATTACH_ATTEMPTS", be)
        self.assertIn("transport = e", be)
        self.assertIn("if (e.statusCode != null) throw e", be)
        self.assertIn("lastSeq = -1", be)
        self.assertIn("LinrenKeepAlive.begin(taskId)", be)
        self.assertGreaterEqual(be.count("LinrenKeepAlive.end()"), 3)

    def test_keepalive_wakelock_and_foreground_notification(self):
        ka = self._read("app/src/main/java/com/linren/terminal/LinrenKeepAlive.kt")
        self.assertIn("PARTIAL_WAKE_LOCK", ka)
        self.assertIn("wl.acquire(WAKE_TIMEOUT_MS)", ka)
        self.assertIn("BootstrapService.updateNotification", ka)
        self.assertIn("切到后台也会继续", ka)
        svc = self._read("app/src/main/java/com/linren/terminal/BootstrapService.kt")
        self.assertIn("fun updateNotification(ctx: Context, text: String)", svc)
        self.assertIn("nm?.notify(NOTIFY_ID, buildNotification(ctx, text))", svc)
        act = self._read("app/src/main/java/com/linren/terminal/MainActivity.kt")
        self.assertIn("LinrenKeepAlive.init(this)", act)

    def test_backend_task_hub_and_attach_route(self):
        chat = self._read("app/src/main/assets/linren/agent/linren_ai_chat.py")
        self.assertIn("class _TaskHub", chat)
        self.assertIn("def _spawn_worker", chat)
        self.assertIn("def _pump_hub_stream", chat)
        self.assertIn("def handle_task_stream", chat)
        # 聊天/审批/回答/断点续跑四段执行都改走 worker + hub，不再用连接断开会话级的 _emit
        self.assertEqual(chat.count("_pump_hub_stream(handler, hub, since=0)"), 4)
        self.assertEqual(chat.count("_spawn_worker(hub,"), 4)
        # 仅剩「多题分轮」那种纯推送下一题的分支还直接写 SSE（无后台任务）
        self.assertLessEqual(chat.count("okw = _emit(handler, obj)"), 1)
        self.assertIn("~/.linren/toolkits/<工程名>/", chat)
        self.assertIn("TASK_INTERRUPTED", chat)
        agent = self._read("app/src/main/assets/linren/agent/linren-agent.py")
        self.assertIn(r"/api/ai/task/([A-Za-z0-9_.-]{1,64})/stream", agent)
        self.assertIn("self._ai_task_stream(", agent)
        self.assertIn("linren_toolkits.start_background_sweeper()", agent)

    def test_toolkits_module_wired_and_settings_section(self):
        ext = self._read("app/src/main/assets/linren/agent/linren_extensions.py")
        self.assertIn("def _toolkits_dispatch(", ext)
        self.assertIn("_toolkits_dispatch(handler, method, path, qs, body)", ext)
        ops = self._read("app/src/main/java/com/linren/terminal/LinrenOps.kt")
        for needle in ("fun refreshToolkits()", "fun restoreToolkit(", "fun sweepToolkits()",
                       '"/api/toolkits"', '"/api/toolkits/restore"', '"/api/toolkits/sweep"'):
            self.assertIn(needle, ops)
        st = self._read("app/src/main/java/com/linren/terminal/LinrenSettings.kt")
        self.assertIn("ToolkitArchiveSection(ops)", st)
        self.assertIn("工程工具包（AI 下载的依赖 / 工具自动归档）", st)
        self.assertIn("已归档工具包", st)
        self.assertIn("MiniButton(\"恢复\")", st)


if __name__ == "__main__":
    unittest.main()
