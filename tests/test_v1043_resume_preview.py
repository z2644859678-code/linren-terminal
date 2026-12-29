# -*- coding: utf-8 -*-
"""v1.0.43 回归测试：HTML+ZIP 导入即测、预览外链不阻塞、断点续跑、上限/预算热调整、冷启动提速。

覆盖：
  1) HTML + ZIP：壳目录自动展平、ZIP 自带 index.html 直接预览、纯资源目录不误展平；
     预览服务端改写外链（Tailwind CDN 换本地内置、外链脚本 async、外链样式非阻塞）
  2) 暂停/失败后的断点续跑：/api/ai/task/<id>/resume 沿用已完成 toolMessages，不重跑已完成步骤；
     残留 pendingQueue / 缺失 tool 结果自动补占位，保证上游消息链合法
  3) 上限与预算热调整：/api/ai/task/<id>/tune 写入磁盘并同步运行中任务，轮次上限每轮实时重读
  4) 上游连接异常中文化 + 自动重试；取消信号中止上游流
  5) 原生静态接线：导入自动预览、preview 事件自动打开、暂停/继续按钮、热调整推送、
     start-agent.sh 幂等/诊断时机、BootstrapService 就绪即通知、LinuxAssets 快速路径、本地 Tailwind 资产
"""
import http.client
import importlib.util
import io
import json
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


ai_chat = _load("linren_ai_chat_v1043", AGENT_DIR / "linren_ai_chat.py")
ws = _load("linren_workspace_v1043", AGENT_DIR / "linren_workspace.py")
openai_compat = _load("openai_compat_v1043", AGENT_DIR / "core/provider/openai_compat.py")


class FakeHandler:
    def __init__(self):
        class H(dict):
            pass
        self.headers = H({"Authorization": "Bearer key", "X-Linren-Session": "default"})
        self.wfile = io.BytesIO()
        self.json_calls = []
        self.status = 0
        self.headers_sent = []

    def _authorized(self, body=None):
        return True

    def _cors(self):
        pass

    def _json(self, obj, code=200):
        self.json_calls.append((obj, code))

    def send_response(self, code):
        self.status = code

    def send_header(self, key, value):
        self.headers_sent.append((key, value))

    def end_headers(self):
        pass


def _events(handler):
    raw = handler.wfile.getvalue().decode("utf-8", "ignore")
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


class ZipHtmlPreviewTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        _setup_ws(self.base)

    def tearDown(self):
        self.tmp.cleanup()

    def _mkzip(self, name, files):
        z = ws.WORK / name
        with zipfile.ZipFile(z, "w") as zf:
            for rel, content in files.items():
                zf.writestr(rel, content)
        return z

    def test_wrapper_dir_flattened_so_external_html_links_assets(self):
        self._mkzip("site.zip", {
            "mysite/index.html": "<html><body><link rel='stylesheet' href='assets/app.css'>site</body></html>",
            "mysite/assets/app.css": "body{color:red}",
        })
        (ws.WORK / "page.html").write_text(
            "<html><head><link rel='stylesheet' href='assets/app.css'></head><body>page</body></html>",
            encoding="utf-8")
        r = ws.combine_zip_html("site.zip", "page.html", "work")
        self.assertTrue(r["ok"], r)
        out = Path(r["previewDir"])
        self.assertTrue((out / "assets" / "app.css").is_file(), list(out.rglob("*")))
        self.assertEqual(r["missingAssets"], [])
        self.assertIn("page", (out / "index.html").read_text(encoding="utf-8"))

    def test_zip_with_root_index_previews_without_external_html(self):
        self._mkzip("app.zip", {
            "index.html": "<html><body><img src='static/logo.png'>ok</body></html>",
            "static/logo.png": b"\x89PNG fake",
        })
        r = ws.combine_zip_html("app.zip", "", "work")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["entry"], "index.html")
        self.assertEqual(r["missingAssets"], [])
        self.assertTrue((Path(r["previewDir"]) / "static" / "logo.png").is_file())

    def test_resource_only_top_dir_is_not_flattened(self):
        # ZIP 只有 src/app.js（资源目录，不含 HTML）：不能展平，否则 HTML 里的 src/app.js 断链
        self._mkzip("res.zip", {"src/app.js": "console.log(1)"})
        (ws.WORK / "page.html").write_text(
            "<html><body><script src='src/app.js'></script></body></html>", encoding="utf-8")
        r = ws.combine_zip_html("res.zip", "page.html", "work")
        self.assertTrue(r["ok"], r)
        out = Path(r["previewDir"])
        self.assertTrue((out / "src" / "app.js").is_file(), list(out.rglob("*")))
        self.assertEqual(r["missingAssets"], [])

    def test_zip_without_any_html_is_rejected(self):
        self._mkzip("onlyres.zip", {"src/a.js": "1"})
        r = ws.combine_zip_html("onlyres.zip", "", "work")
        self.assertFalse(r["ok"])
        self.assertIn("HTML", r["error"])

    def test_preview_html_rewrites_blocking_external_resources(self):
        html = (
            "<html><head>"
            "<script src='https://cdn.tailwindcss.com'></script>"
            "<link href='https://fonts.googleapis.com/css2?family=Inter' rel='stylesheet'>"
            "<style>@import url('https://fonts.googleapis.com/css2?family=Inter'); h1{color:red}</style>"
            "<script src='https://example.com/big.js'></script>"
            "<link rel='stylesheet' href='https://example.com/a.css'>"
            "<script src='local.js'></script>"
            "</head><body class='text-lg'>hi</body></html>"
        )
        out = ws._rewrite_preview_html(html)
        self.assertNotIn("cdn.tailwindcss.com", out)
        self.assertIn("/api/linren-vendor/tailwindcss.js", out)
        self.assertNotIn("fonts.googleapis.com/css2?family=Inter');", out, "阻塞的 @import 应被去掉")
        # 外链脚本加 async；外链样式改 media=print 非阻塞
        import re
        ext_script = re.search(r"<script[^>]*src='https://example\.com/big\.js'[^>]*>", out)
        self.assertIsNotNone(ext_script)
        self.assertIn("async", ext_script.group(0))
        local_script = re.search(r"<script[^>]*src='local\.js'[^>]*>", out)
        self.assertNotIn("async", local_script.group(0))
        ext_css = re.search(r"<link[^>]*https://example\.com/a\.css[^>]*>", out)
        self.assertIsNotNone(ext_css)
        self.assertIn('media="print"', ext_css.group(0))
        self.assertIn("onload=", ext_css.group(0))

    def test_serve_preview_file_applies_rewrite_and_base(self):
        d = ws.PREVIEW / "html-test-1"
        d.mkdir(parents=True)
        (d / "index.html").write_text(
            "<html><head><script src='https://cdn.tailwindcss.com'></script></head><body>ok</body></html>",
            encoding="utf-8")
        h = FakeHandler()
        ws.serve_preview_file(h, "html-test-1", "index.html", inject_base=True)
        self.assertEqual(h.status, 200)
        text = h.wfile.getvalue().decode("utf-8")
        self.assertIn("/api/linren-vendor/tailwindcss.js", text)
        self.assertIn('<base href="/api/preview/html-test-1/">', text)

    def test_tailwind_vendor_asset_present(self):
        p = AGENT_DIR / "core/vendor/tailwindcss.js"
        self.assertTrue(p.is_file())
        self.assertGreater(p.stat().st_size, 50_000)


class ResumeTuneTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        self.home.mkdir(parents=True)
        _setup_ws(self.base)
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
            "trace_id": "trace-1043", "token_estimate": 12,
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

    def test_resume_after_cancel_keeps_completed_tool_results_and_skips_rerun(self):
        tid = "ai_resume_1"
        task = self._new_task(tid, rounds=1, step=1, state=ai_chat.STATE_CANCELLED,
                              cancelRequested=True)
        tc = {"id": "call_1", "type": "function",
              "function": {"name": "exec", "arguments": json.dumps({"cmd": "echo hi"})}}
        task["toolMessages"] = [
            {"role": "assistant", "content": "", "tool_calls": [tc]},
            ai_chat._tool_message(tc, "已完成步骤的结果"),
        ]
        ai_chat._save_task(self.home, task)

        seen = {}

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            seen["messages"] = payload["messages"]
            if on_text:
                on_text("接着完成")
            return {"content": "接着完成", "tool_calls": [], "usage": {}}

        exec_calls = []
        h = FakeHandler()
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_task_resume(
                h, tid, {"taskId": tid}, base="http://upstream.invalid/v1",
                exec_fn=lambda *a, **k: exec_calls.append(a) or self._exec_ok(),
                classify_fn=lambda c: "L0", tool_context={})
        evs = _events(h)
        self.assertEqual(evs[-1]["type"], "done")
        self.assertEqual(evs[-1]["state"], "DONE")
        self.assertEqual(exec_calls, [], "继续执行不能重跑已完成的工具步骤")
        contents = [str(m.get("content") or "") for m in seen["messages"]]
        self.assertIn("已完成步骤的结果", contents)
        saved = json.loads(self._task_file(tid).read_text(encoding="utf-8"))
        self.assertEqual(saved["state"], "DONE")
        self.assertFalse(saved["cancelRequested"])
        self.assertEqual(saved["resultText"], "接着完成")

    def test_resume_repairs_pending_queue_and_missing_tool_results(self):
        tid = "ai_resume_2"
        task = self._new_task(tid, rounds=1, step=1, state=ai_chat.STATE_CANCELLED,
                              cancelRequested=True)
        tc1 = {"id": "call_a", "type": "function",
               "function": {"name": "exec", "arguments": json.dumps({"cmd": "echo a"})}}
        tc2 = {"id": "call_b", "type": "function",
               "function": {"name": "exec", "arguments": json.dumps({"cmd": "echo b"})}}
        task["toolMessages"] = [
            {"role": "assistant", "content": "", "tool_calls": [tc1, tc2]},
            ai_chat._tool_message(tc1, "a ok"),
        ]
        task["pendingQueue"] = [tc2]
        ai_chat._save_task(self.home, task)

        seen = {}

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            seen["messages"] = payload["messages"]
            return {"content": "继续好了", "tool_calls": [], "usage": {}}

        h = FakeHandler()
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_task_resume(
                h, tid, {"taskId": tid}, base="http://upstream.invalid/v1",
                exec_fn=self._exec_ok, classify_fn=lambda c: "L0", tool_context={})
        evs = _events(h)
        self.assertEqual(evs[-1]["state"], "DONE")
        msgs = seen["messages"]
        tool_ids = {str(m.get("tool_call_id")) for m in msgs if m.get("role") == "tool"}
        self.assertIn("call_a", tool_ids)
        self.assertIn("call_b", tool_ids)
        saved = json.loads(self._task_file(tid).read_text(encoding="utf-8"))
        self.assertEqual(saved["pendingQueue"], [])
        self.assertEqual(saved["state"], "DONE")

    def test_resume_rejects_done_and_waiting_tasks(self):
        tid = "ai_resume_done"
        task = self._new_task(tid, state=ai_chat.STATE_DONE, rounds=2, step=2)
        ai_chat._save_task(self.home, task)
        h = FakeHandler()
        ai_chat.handle_task_resume(h, tid, {"taskId": tid}, base="http://x",
                                   exec_fn=self._exec_ok, classify_fn=lambda c: "L0")
        self.assertEqual(h.json_calls[-1][1], 409)

    def test_can_resume_flag_in_task_view(self):
        t = self._new_task("ai_view_1", state=ai_chat.STATE_CANCELLED, rounds=1, step=1)
        self.assertTrue(ai_chat.task_view(t)["canResume"])
        fresh = self._new_task("ai_view_2", state=ai_chat.STATE_CANCELLED, rounds=0, step=0)
        # 任何 CANCELLED/FAILED 都保留断点可续（即使首轮就被打断，续跑也等价于重来但沿用任务上下文）
        self.assertTrue(ai_chat.task_view(fresh)["canResume"])
        done = self._new_task("ai_view_3", state=ai_chat.STATE_DONE, rounds=2, step=3)
        self.assertFalse(ai_chat.task_view(done)["canResume"])

    def test_tune_updates_disk_and_live_task_with_clamping(self):
        tid = "ai_tune_1"
        task = self._new_task(tid, state=ai_chat.STATE_RUNNING)
        ai_chat._save_task(self.home, task)
        live = dict(task)
        with ai_chat._TASK_LOCK:
            ai_chat._LIVE_TASKS[tid] = live
        h = FakeHandler()
        ai_chat.handle_task_tune(h, {
            "taskId": tid, "maxRounds": 9999, "maxToolSteps": 1,
            "contextBudgetTokens": 1, "execMode": "batch", "resultCompress": "max",
            "approvalMode": "full",
        })
        obj, code = h.json_calls[-1]
        self.assertTrue(obj["ok"])
        self.assertEqual(code, 200)
        self.assertEqual(live["maxRounds"], ai_chat.MAX_TOOL_ROUNDS_CAP)
        # 后端 _clamp_max_steps 下限是 1（防越界即可；设置界面自己收在 10~2000）
        self.assertEqual(live["maxToolSteps"], 1)
        self.assertEqual(live["contextBudgetTokens"], 8000)
        self.assertEqual(live["execMode"], "batch")
        self.assertEqual(live["resultCompress"], "max")
        self.assertEqual(live["approvalMode"], "full")
        saved = json.loads(self._task_file(tid).read_text(encoding="utf-8"))
        self.assertEqual(saved["maxRounds"], ai_chat.MAX_TOOL_ROUNDS_CAP)
        self.assertEqual(saved["execMode"], "batch")

    def test_loop_rereads_max_rounds_when_tuned_mid_task(self):
        tid = "ai_tune_live_loop"
        calls = {"n": 0}
        tune_seen = {}

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            calls["n"] += 1
            if calls["n"] == 1:
                # 任务跑到一半把轮次上限从 2 调到 5
                th = FakeHandler()
                ai_chat.handle_task_tune(th, {"taskId": tid, "maxRounds": 5})
                tune_seen["resp"] = th.json_calls[-1][0]
            if calls["n"] <= 4:
                return {"content": "", "tool_calls": [{
                    "id": "call_%d" % calls["n"], "type": "function",
                    "function": {"name": "exec",
                                 "arguments": json.dumps({"cmd": "echo %d" % calls["n"]})},
                }], "usage": {}}
            return {"content": "调大后跑完", "tool_calls": [], "usage": {}}

        base_body = {"model": "m", "taskId": tid, "maxRounds": 2,
                     "linren": {"kind": "main", "task_id": "default",
                                "session_id": "default", "user_input": "跑多步"}}
        h = FakeHandler()
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_chat(
                h, base_body, base="http://upstream.invalid/v1",
                exec_fn=self._exec_ok, classify_fn=lambda c: "L0", tool_context={})
        evs = _events(h)
        self.assertEqual(evs[-1]["state"], "DONE", evs[-3:])
        self.assertTrue(tune_seen["resp"]["ok"])
        self.assertTrue(tune_seen["resp"]["live"])
        saved = json.loads(self._task_file(tid).read_text(encoding="utf-8"))
        self.assertEqual(saved["rounds"], 5)
        self.assertEqual(saved["resultText"], "调大后跑完")

    def test_upstream_transport_error_is_translated(self):
        class BrokenResp:
            headers = {"Content-Type": "text/event-stream"}

            def __iter__(self):
                raise http.client.RemoteDisconnected("Remote end closed connection without response")

            def close(self):
                pass

        with mock.patch.object(openai_compat.urllib.request, "urlopen", return_value=BrokenResp()):
            with self.assertRaises(openai_compat.UpstreamError) as ctx:
                openai_compat.stream_chat("http://x/v1", "k", {"model": "m", "messages": []})
        err = ctx.exception
        self.assertEqual(err.status, 502)
        self.assertIn("模型服务连接被远端断开", str(err))

    def test_upstream_retry_recovers_before_any_text(self):
        tid = "ai_retry_1"
        attempts = {"n": 0}

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            attempts["n"] += 1
            if attempts["n"] <= 2:
                raise ai_chat.UpstreamError(502, "模型服务连接被远端断开")
            return {"content": "重试成功", "tool_calls": [], "usage": {}}

        body = {"model": "m", "taskId": tid,
                "linren": {"kind": "main", "task_id": "default",
                           "session_id": "default", "user_input": "hi"}}
        h = FakeHandler()
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream), \
                mock.patch.object(ai_chat.time, "sleep", lambda *_: None):
            ai_chat.handle_chat(
                h, body, base="http://upstream.invalid/v1",
                exec_fn=self._exec_ok, classify_fn=lambda c: "L0", tool_context={})
        evs = _events(h)
        self.assertEqual(attempts["n"], 3)
        self.assertEqual(evs[-1]["state"], "DONE")
        self.assertEqual(evs[-1]["text"], "重试成功")

    def test_upstream_error_not_raw_english_in_events(self):
        tid = "ai_retry_fail"

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            raise ai_chat.UpstreamError(502, "模型服务连接被远端断开（Remote end closed connection）")

        body = {"model": "m", "taskId": tid,
                "linren": {"kind": "main", "task_id": "default",
                           "session_id": "default", "user_input": "hi"}}
        h = FakeHandler()
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream), \
                mock.patch.object(ai_chat.time, "sleep", lambda *_: None):
            ai_chat.handle_chat(
                h, body, base="http://upstream.invalid/v1",
                exec_fn=self._exec_ok, classify_fn=lambda c: "L0", tool_context={})
        evs = _events(h)
        errs = [e for e in evs if e["type"] == "error"]
        self.assertTrue(errs)
        self.assertIn("模型服务连接被远端断开", errs[0]["message"])
        self.assertEqual(evs[-1]["state"], "FAILED")
        self.assertEqual(evs[-1]["error"]["code"], "UPSTREAM_ERROR")
        saved = json.loads(self._task_file(tid).read_text(encoding="utf-8"))
        self.assertTrue(ai_chat.task_view(saved)["canResume"])

    def test_cancel_status_499_finishes_cancelled(self):
        tid = "ai_cancel_499"

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            raise ai_chat.UpstreamError(499, "任务已取消")

        body = {"model": "m", "taskId": tid,
                "linren": {"kind": "main", "task_id": "default",
                           "session_id": "default", "user_input": "hi"}}
        h = FakeHandler()
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_chat(
                h, body, base="http://upstream.invalid/v1",
                exec_fn=self._exec_ok, classify_fn=lambda c: "L0", tool_context={})
        evs = _events(h)
        self.assertEqual(evs[-1]["state"], "CANCELLED")


class StartupAndWiringStaticTests(unittest.TestCase):
    def _read(self, rel):
        return (ROOT / rel).read_text(encoding="utf-8")

    def test_start_agent_fast_path_and_idempotency(self):
        sh = self._read("app/src/main/assets/linren/guest/start-agent.sh")
        # 幂等判断必须在清空 LOGFILE 之前（否则旧日志被清空，永远探不到活着的 agent）
        self.assertLess(sh.index('if proc_is_agent "$old"'), sh.index(': > "$LOGFILE"'))
        self.assertIn("proc_is_agent", sh)
        # 成功路径不再前置跑 DIAG；首个候选给足 10 秒
        self.assertIn("run_diag()", sh)
        self.assertLess(sh.index('try_candidate "C1-python3-u"'), sh.index("run_diag\n"))
        self.assertIn("_wait=${4:-40}", sh)
        self.assertIn("kill_candidate", sh)

    def test_bootstrap_notifies_on_first_ready_probe(self):
        svc = self._read("app/src/main/java/com/linren/terminal/BootstrapService.kt")
        self.assertIn("fun startAgentWithFastNotify", svc)
        self.assertIn("startAgentWithFastNotify(loader, 25_000)", svc)
        self.assertIn("Thread.sleep(300)", svc)
        self.assertIn("if (agentAlive(currentPort())) return true", svc)
        self.assertNotIn('awaitAgent(currentPort(), 12_000)', svc)

    def test_assets_fast_dirty_check_and_tailwind_vendor(self):
        la = self._read("app/src/main/java/com/linren/terminal/LinuxAssets.kt")
        self.assertIn('"core/vendor/tailwindcss.js"', la)
        self.assertIn('File(files, "linren/agent.version").writeText(LINREN_APP_REVISION)', la)
        self.assertIn("fastOk", la)
        self.assertIn("agent.version", la)

    def test_agent_routes_for_resume_tune_and_vendor(self):
        agent = self._read("app/src/main/assets/linren/agent/linren-agent.py")
        self.assertIn("/api/ai/task/([A-Za-z0-9_.-]{1,64})/resume", agent)
        self.assertIn("/api/ai/task/([A-Za-z0-9_.-]{1,64})/tune", agent)
        self.assertIn("_ai_task_resume(", agent)
        self.assertIn("_ai_task_tune(", agent)
        self.assertIn("/api/linren-vendor/tailwindcss.js", agent)
        self.assertIn("tailwind_vendor_path", agent)

    def test_client_preview_auto_open_pause_resume_and_tune(self):
        backend = self._read("app/src/main/java/com/linren/terminal/LinrenChatBackend.kt")
        self.assertIn("var onPreview", backend)
        self.assertIn('"preview" ->', backend)
        self.assertEqual(backend.count("session.onTaskId?.invoke(null)"), 1,
                         "暂停/失败不再清掉 pendingTaskId，界面才能给出「继续」")
        home = self._read("app/src/main/java/com/linren/terminal/LinrenHome.kt")
        self.assertIn("fun recoverResume()", home)
        self.assertIn('/api/ai/task/${t.taskId}/resume', home)
        self.assertIn("/api/ai/task/$tid/tune", home)
        self.assertIn("fun maybeAutoPreview", home)
        self.assertIn("fun showPreviewFromResult", home)
        self.assertIn("maybeAutoPreview(uploaded)", home)
        self.assertIn("maybeAutoPreview(okList)", home)
        self.assertIn('state == "CANCELLED" -> "paused"', home)
        self.assertIn('state == "FAILED" -> "failed"', home)
        ui = self._read("app/src/main/java/com/linren/terminal/LinrenChatUi.kt")
        self.assertIn('Text("暂停"', ui)
        prev = self._read("app/src/main/java/com/linren/terminal/LinrenPreview.kt")
        self.assertIn("delay(8000)", prev)
        self.assertIn("slowLoad", prev)
        wsp = self._read("app/src/main/java/com/linren/terminal/LinrenWorkspace.kt")
        self.assertIn("fun previewZip(", wsp)
        self.assertIn("isZipName", wsp)
        self.assertIn("解压预览", wsp)

    def test_gbk_and_preview_static_expectations_unchanged(self):
        # 预览静态目录路由仍然存在且预览改写不依赖外网
        ws_src = self._read("app/src/main/assets/linren/agent/linren_workspace.py")
        self.assertIn("def _rewrite_preview_html", ws_src)
        self.assertIn("_TAILWIND_VENDOR_URL", ws_src)


if __name__ == "__main__":
    unittest.main()
