"""v1.0.39 回归：取消能真正打断上游/卡死状态、续跑提示与缓存区/预算绑定。"""

import http.server
import importlib.util
import json
import os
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

from core.provider import openai_compat  # noqa: E402
from core.provider.openai_compat import UpstreamError  # noqa: E402


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, AGENT_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class StreamCancelTests(unittest.TestCase):
    def setUp(self):
        class SlowStream(http.server.BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", "0") or 0)
                self.rfile.read(n)
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.end_headers()
                try:
                    self.wfile.write(b'data: {"choices":[{"delta":{"content":"hi"}}]}\n\n')
                    self.wfile.flush()
                    time.sleep(6)
                except Exception:
                    pass

        self.srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), SlowStream)
        self.srv.daemon_threads = True
        self.srv.block_on_close = False
        self.base = "http://127.0.0.1:%d/v1" % self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        try:
            self.srv.shutdown()
            self.srv.server_close()
        except Exception:
            pass

    def test_abort_stream_unblocks_read_and_maps_to_cancel(self):
        aborted = [False]
        result = {}

        def run():
            try:
                openai_compat.stream_chat(
                    self.base, "k", {"model": "m", "messages": []},
                    should_stop=lambda: aborted[0], cancel_key="tk1")
            except Exception as e:  # noqa: BLE001
                result["err"] = e

        t = threading.Thread(target=run, daemon=True)
        t.start()
        time.sleep(0.8)
        aborted[0] = True
        self.assertTrue(openai_compat.abort_stream("tk1"))
        t.join(5)
        self.assertFalse(t.is_alive(), "abort_stream 未能及时打断阻塞读取")
        err = result.get("err")
        self.assertIsInstance(err, UpstreamError)
        self.assertEqual(err.status, 499)
        # 幂等：重复 abort 返回 False
        self.assertFalse(openai_compat.abort_stream("tk1"))


class TaskStateTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "linren"
        self.home.mkdir(parents=True)
        self._old = dict(os.environ)
        os.environ["LINREN_HOME"] = str(self.home)
        os.environ["HUSK_LINREN_WORK"] = str(self.home / "work")
        os.environ["HUSK_LINREN_SESSIONS"] = str(self.home / "sessions")
        self.ai = _load("linren_ai_chat_v1050", "linren_ai_chat.py")

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._old)
        self.tmp.cleanup()

    def test_hub_dead_worker_is_not_live(self):
        hub = self.ai._new_hub("task_dead")
        dead = threading.Thread(target=lambda: None)
        dead.start()
        dead.join()
        hub.worker = dead
        self.assertFalse(self.ai._hub_is_live("task_dead"))
        self.assertTrue(hub.done)

    def test_cancel_running_without_live_worker_marks_cancelled(self):
        tid = "task_cancel1"
        task = {"taskId": tid, "sessionId": "s1", "state": self.ai.STATE_RUNNING,
                "cancelRequested": False}
        self.ai._save_task(self.home, task)
        captured = {}

        class H:
            headers = {"X-Linren-Session": "s1"}

            def _authorized(self, body=None):
                return True

            def _json(self, obj, status=200):
                captured["code"] = status
                captured["obj"] = obj

        self.ai.handle_task_cancel(H(), {"taskId": tid, "sessionId": "s1"})
        self.assertEqual(captured["code"], 200)
        saved = self.ai._load_task(self.home, tid)
        self.assertEqual(saved["state"], self.ai.STATE_CANCELLED)
        self.assertTrue(saved.get("interrupted"))
        self.assertTrue(saved.get("cancelRequested"))

    def test_prepared_for_task_binds_context_budget_as_max_tokens(self):
        seen = {}

        def fake_prepare(config, cb):
            seen.update(cb.get("linren") or {})
            return True, {"messages": []}, None

        with mock.patch("core.context.runtime.prepare_chat_request", fake_prepare):
            ok, prep, err = self.ai._prepared_for_task(object(), {
                "model": "m", "sessionId": "s1", "contextTaskId": "s1",
                "effectiveInput": "hi", "contextBudgetTokens": 64000,
            })
        self.assertTrue(ok, err)
        self.assertEqual(seen.get("max_tokens"), 64000)

    def test_finish_done_clears_session_scratch_not_work(self):
        sid = "s1"
        scratch = Path(os.environ["HUSK_LINREN_SESSIONS"]) / sid / "scratch"
        scratch.mkdir(parents=True)
        (scratch / "tmp.sh").write_text("echo 1", encoding="utf-8")
        work = Path(os.environ["HUSK_LINREN_WORK"]) / "keep.txt"
        work.parent.mkdir(parents=True, exist_ok=True)
        work.write_text("deliver", encoding="utf-8")
        task = {"taskId": "task_done1", "sessionId": sid, "state": "RUNNING"}
        self.ai._finish(None, self.home, task, self.ai.STATE_DONE, lambda e: True)
        self.assertFalse((scratch / "tmp.sh").exists())
        self.assertTrue(scratch.is_dir())
        self.assertTrue(work.exists())
        self.assertEqual(self.ai._load_task(self.home, "task_done1")["state"], "DONE")

    def test_exec_uses_session_scratch_env_and_cleans_it(self):
        agent = _load("linren_agent_v1050", "linren-agent.py")
        captured = {}

        def fake_run_one(cmd, timeout, **kw):
            captured.update(kw)
            return {"ok": True, "exitCode": 0, "stdout": "", "stderr": "",
                    "errorClass": "", "blocked": False}

        agent.run_one = fake_run_one
        agent._ai_exec("echo hi", 5, "task_env1", "s9")
        env = captured.get("env") or {}
        scratch = Path(os.environ["HUSK_LINREN_SESSIONS"]) / "s9" / "scratch"
        self.assertEqual(env.get("TMPDIR"), str(scratch))
        self.assertEqual(env.get("LINREN_SCRATCH"), str(scratch))
        self.assertTrue(scratch.is_dir())
        self.assertEqual(Path(captured.get("cwd")), Path(os.environ["HUSK_LINREN_SESSIONS"]) / "s9" / "work")

    def test_workspace_has_lock_and_scratch_helpers(self):
        text = (AGENT_DIR / "linren_workspace.py").read_text(encoding="utf-8")
        for needle in ("WS_LOCK = threading.RLock()", "with WS_LOCK:",
                       "def scratch_root(", "def clear_scratch("):
            self.assertIn(needle, text)
        adapter = (AGENT_DIR / "core/tools/workspace_adapter.py").read_text(encoding="utf-8")
        self.assertIn("with lock:", adapter)
        self.assertIn("_WS_MODULE = _load_agent_module", adapter)

    def test_prompts_route_temp_cache_to_scratch(self):
        prompts = (AGENT_DIR / "core/context/prompts.py").read_text(encoding="utf-8")
        self.assertIn("$LINREN_SCRATCH", prompts)
        self.assertIn("不要用 workspace.save 往工作区写这类缓存", prompts)


class ClientRecoverWiringTests(unittest.TestCase):
    def test_overlay_close_not_blocked_and_stream_resets_recovering(self):
        kt = (ROOT / "app/src/main/java/com/linren/terminal/LinrenHome.kt").read_text(encoding="utf-8")
        self.assertIn(".clickable { state.recoverOpen = false }", kt)
        self.assertIn('MiniButton("×") { state.recoverOpen = false }', kt)
        self.assertNotIn("if (!state.recovering) state.recoverOpen = false", kt)
        self.assertIn("withTimeoutOrNull(8000)", kt)
        self.assertIn("probeJob?.cancel()", kt)
        self.assertIn("if (my == recoverSeq) {", kt)
        self.assertIn("recovering = false", kt)
        self.assertIn("LinrenSse.abortActive()", kt)
        self.assertIn("正在从断点继续…", kt)
        self.assertIn("if (recovering) {", kt)
        # 取消按钮不再被 recovering 禁用
        self.assertNotIn("""onClick = { state.recoverCancel() },
                    enabled = !state.recovering,""", kt)

    def test_budget_and_cancel_backend_wiring(self):
        ai = (AGENT_DIR / "linren_ai_chat.py").read_text(encoding="utf-8")
        self.assertIn('"max_tokens": _task_context_budget(task)', ai)
        self.assertIn("_abort_upstream(task_id)", ai)
        self.assertIn("abort_stream(str(task_id or \"\"))", ai)
        self.assertIn("not worker.is_alive()", ai)
        self.assertIn("_clear_scratch(task.get(\"sessionId\")", ai)
        runtime = (AGENT_DIR / "core/context/runtime.py").read_text(encoding="utf-8")
        self.assertIn("_peak_soft_handle", runtime)
        self.assertNotIn("return guardrails.reject_peak(", runtime)
        ws_kt = (ROOT / "app/src/main/java/com/linren/terminal/LinrenWorkspace.kt").read_text(encoding="utf-8")
        self.assertIn("会话文件夹：", ws_kt)
        self.assertNotIn("sessions/${state.activeSid} · work", ws_kt)
        settings = (ROOT / "app/src/main/java/com/linren/terminal/LinrenSettings.kt").read_text(encoding="utf-8")
        self.assertNotIn("旧版固定 16 轮", settings)
        constants = (AGENT_DIR / "core/session/constants.py").read_text(encoding="utf-8")
        self.assertNotIn("旧版固定 16 轮", constants)


if __name__ == "__main__":
    unittest.main()
