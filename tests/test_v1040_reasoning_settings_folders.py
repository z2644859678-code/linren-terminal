"""v1.0.40 回归：思考模式回传/400 自愈、步数上限终态、设置项真实落地、会话文件夹与子目录。"""
import base64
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


ai_chat = _load("linren_ai_chat_v1040", "linren_ai_chat.py")
ws = _load("linren_workspace_v1040", "linren_workspace.py")
agent = _load("linren_agent_v1040", "linren-agent.py")
ro = _load("linren_runtime_ops_v1040", "linren_runtime_ops.py")
from core.provider.openai_compat import UpstreamError  # noqa: E402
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
        self.sse_status = code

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


class ReasoningPassbackTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        self.home.mkdir()
        ws.WORK_BASE = self.base / "work"
        ws.INBOX_BASE = self.base / "inbox"
        ws.PREVIEW_BASE = self.base / "preview"
        ws.WORK, ws.INBOX, ws.PREVIEW = ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE
        for d in (ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE):
            d.mkdir(parents=True, exist_ok=True)
        adapter.set_workspace_module(ws)
        adapter.set_plugin_module(None)
        self.cfg = _DummyConfig(self.home)
        self.env_patch = mock.patch.dict(os.environ, {
            "LINREN_HOME": str(self.home),
            "HUSK_LINREN_WORK": str(ws.WORK_BASE),
            "HUSK_LINREN_SESSIONS": str(self.base / "sessions"),
        }, clear=False)
        self.env_patch.start()
        self.prep_messages = [{"role": "system", "content": "sys"},
                              {"role": "user", "content": "hi"}]
        self.prep_patch = mock.patch.object(ai_chat, "_prepared_for_task", side_effect=self._prep)
        self.cfg_patch = mock.patch("core.config.Config.load", return_value=self.cfg)
        self.prep_patch.start()
        self.cfg_patch.start()

    def tearDown(self):
        self.cfg_patch.stop()
        self.prep_patch.stop()
        self.env_patch.stop()
        adapter.set_workspace_module(None)
        adapter.set_plugin_module(None)
        self.tmp.cleanup()

    def _prep(self, config, task):
        return True, {
            "messages": [dict(m) for m in self.prep_messages],
            "task_id": "default", "kind": "main", "user_input": "hi",
            "trace_id": "t1040", "token_estimate": 10,
            "cache": {"static_prefix_hash": "h", "token_hits": 0},
        }, None

    def _run(self, upstream, task_id="ai_r1040"):
        handler = FakeHandler()
        body = {"model": "m", "taskId": task_id, "linren": {
            "kind": "main", "task_id": "default", "session_id": "s1040", "user_input": "hi"}}
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_chat(handler, body, base="http://upstream.invalid/v1",
                                exec_fn=lambda *a, **k: {"ok": True, "exitCode": 0, "stdout": "", "stderr": ""},
                                classify_fn=lambda c: "L0", tool_context={})
        return handler, body

    def test_patch_reasoning_content_adds_empty_only_when_missing(self):
        msgs = [
            {"role": "assistant", "tool_calls": [{"id": "x"}], "content": ""},
            {"role": "assistant", "tool_calls": [{"id": "y"}], "content": "", "reasoning_content": "keep"},
            {"role": "assistant", "content": "final"},
        ]
        self.assertEqual(ai_chat._patch_reasoning_content(msgs), 1)
        self.assertEqual(msgs[0]["reasoning_content"], "")
        self.assertEqual(msgs[1]["reasoning_content"], "keep")

    def test_assistant_reasoning_is_passed_back_on_next_tool_round(self):
        payloads = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            payloads.append(json.loads(json.dumps(payload, ensure_ascii=False)))
            if len(payloads) == 1:
                return {"content": "", "reasoning": "先列目录再回答",
                        "tool_calls": [{"id": "c1", "type": "function",
                                        "function": {"name": "workspace.list",
                                                     "arguments": json.dumps({"dest": "work"})}}],
                        "usage": {}}
            return {"content": "完成", "reasoning": "", "tool_calls": [], "usage": {}}

        handler, _ = self._run(upstream)
        self.assertEqual(len(payloads), 2)
        assistants = [m for m in payloads[1]["messages"]
                      if m.get("role") == "assistant" and m.get("tool_calls")]
        self.assertTrue(assistants, payloads[1]["messages"])
        self.assertEqual(assistants[-1].get("reasoning_content"), "先列目录再回答")
        self.assertEqual(_parse_sse(handler.wfile.getvalue())[-1]["state"], "DONE")

    def test_400_reasoning_content_patches_history_and_retries_immediately(self):
        self.prep_messages = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "hi"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "old1", "type": "function",
                 "function": {"name": "workspace_list", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "old1", "content": "[]"},
        ]
        payloads = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            payloads.append(json.loads(json.dumps(payload, ensure_ascii=False)))
            if len(payloads) == 1:
                raise UpstreamError(400, "The reasoning_content in the thinking mode must be passed back")
            return {"content": "修好了", "tool_calls": [], "usage": {}}

        handler, _ = self._run(upstream)
        self.assertEqual(len(payloads), 2, "应补字段后立刻重试一次")
        old_asst = [m for m in payloads[1]["messages"]
                    if m.get("role") == "assistant" and m.get("tool_calls")]
        self.assertTrue(old_asst)
        self.assertIn("reasoning_content", old_asst[0])
        self.assertEqual(_parse_sse(handler.wfile.getvalue())[-1]["state"], "DONE")


class RuntimeSettingsRealTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_agent_applies_runtime_env_files_and_expands_path(self):
        env_dir = self.base / "env"
        env_dir.mkdir()
        (env_dir / "env.perf").write_text("export MAKEFLAGS=-j6\nexport LINREN_PERF_MODE=max\n", encoding="utf-8")
        (env_dir / "env.ccache").write_text(
            'export PATH="/usr/lib/ccache:$PATH"\nexport CCACHE_DIR=/tmp/cc\n', encoding="utf-8")
        with mock.patch.object(agent, "_RUNTIME_ENV_FILES", (
                str(env_dir / "env.perf"), str(env_dir / "env.ccache"))):
            out = agent._apply_runtime_env({"PATH": "/usr/bin:/bin"})
        self.assertEqual(out.get("MAKEFLAGS"), "-j6")
        self.assertEqual(out.get("LINREN_PERF_MODE"), "max")
        self.assertEqual(out.get("PATH"), "/usr/lib/ccache:/usr/bin:/bin")
        self.assertEqual(out.get("CCACHE_DIR"), "/tmp/cc")

    def test_undo_last_replays_snapshot_and_restores_state(self):
        state_path = self.base / "runtime_ops.json"
        state_path.write_text(json.dumps({
            "_schema": 2, "perfMode": "max", "conc": 16, "concUnlimited": False,
            "ccacheOn": True, "tmpfsOn": True, "dlCacheOn": False, "autoMode": False,
            "history": [{"perfMode": "eco", "conc": 2, "concUnlimited": False,
                         "ccacheOn": False, "tmpfsOn": False, "dlCacheOn": True,
                         "autoMode": True}],
        }), encoding="utf-8")
        with mock.patch.object(ro, "_STATE_PATH", state_path), \
                mock.patch.object(ro, "apply_perf", return_value={"ok": True}) as p_perf, \
                mock.patch.object(ro, "apply_conc", return_value={"ok": True}) as p_conc, \
                mock.patch.object(ro, "set_ccache", return_value={"ok": True}) as p_cc, \
                mock.patch.object(ro, "set_dl_cache", return_value={"ok": True}) as p_dl, \
                mock.patch.object(ro, "set_tmpfs", return_value={"ok": True}) as p_tmp:
            res = ro.undo_last()
        self.assertTrue(res.get("ok"), res)
        p_perf.assert_called_once_with("eco")
        p_conc.assert_called_once_with(2, False)
        p_cc.assert_called_once_with(False)
        p_dl.assert_called_once_with(True)
        p_tmp.assert_called_once_with(False)
        st = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(st.get("history"), [])
        self.assertTrue(st.get("autoMode"), "撤销后应恢复自动调节开关状态")

    def test_undo_without_history_returns_error(self):
        state_path = self.base / "runtime_ops.json"
        state_path.write_text(json.dumps({"_schema": 2, "history": []}), encoding="utf-8")
        with mock.patch.object(ro, "_STATE_PATH", state_path):
            res = ro.undo_last()
        self.assertFalse(res.get("ok"))

    def test_probe_cancel_marks_cancelled(self):
        state_path = self.base / "runtime_ops.json"
        ro._PROBE_CANCEL.clear()
        orig_run_shell = ro._run_shell

        def fake_shell(cmd, timeout=60):
            ro.cancel_probe()
            return 0, ""

        with mock.patch.object(ro, "_STATE_PATH", state_path), \
                mock.patch.object(ro, "_PROBE_LOG", self.base / "probe.log"), \
                mock.patch.object(ro, "_run_shell", side_effect=fake_shell), \
                mock.patch.object(ro, "_mem_info", return_value={"availMb": 1024, "usedPct": 20}):
            try:
                res = ro.run_probe()
            finally:
                ro._PROBE_CANCEL.clear()
        self.assertTrue(res.get("cancelled"), res)
        self.assertEqual(res["probe"]["status"], "已中止")
        st = json.loads(state_path.read_text(encoding="utf-8"))
        self.assertEqual(st["probe"]["result"], "探测已中止")
        self.assertIs(ro._run_shell, orig_run_shell)

    def test_heal_detects_stalled_running_task(self):
        state_path = self.base / "runtime_ops.json"
        home = self.base / "home"
        tasks = home / "ai_tasks"
        tasks.mkdir(parents=True)
        (tasks / "ai_stalled.json").write_text(json.dumps({
            "taskId": "ai_stalled", "state": "RUNNING", "updatedAt": time.time() - 600,
        }), encoding="utf-8")
        (tasks / "ai_fresh.json").write_text(json.dumps({
            "taskId": "ai_fresh", "state": "RUNNING", "updatedAt": time.time(),
        }), encoding="utf-8")
        with mock.patch.object(ro, "_STATE_PATH", state_path), \
                mock.patch.object(ro, "_run_shell", return_value=(0, "")), \
                mock.patch.object(ro, "_mem_info", return_value={"availMb": 2048, "usedPct": 20}), \
                mock.patch.object(ro, "_loadavg", return_value=(0.1, 0.1, 0.1)), \
                mock.patch.dict(os.environ, {"LINREN_HOME": str(home)}, clear=False):
            res = ro.heal_check()
        last = res["heal"]["RULE-TASK-STALL"]["last"]
        self.assertIn("疑似停滞", last)
        self.assertIn("ai_stalled", last)
        self.assertNotIn("ai_fresh", last)

    def test_session_approval_persists_across_tasks(self):
        home = self.base / "home"
        with mock.patch.dict(os.environ, {"LINREN_HOME": str(home)}, clear=False):
            t1 = {"approvalMode": "session", "sessionId": "sessP"}
            self.assertTrue(ai_chat._approval_required(t1, "system.recover"))
            ai_chat._mark_session_allowed(t1, "system.recover")
            self.assertFalse(ai_chat._approval_required(
                {"approvalMode": "session", "sessionId": "sessP"}, "system.recover"))
            self.assertTrue(ai_chat._approval_required(
                {"approvalMode": "session", "sessionId": "sessQ"}, "system.recover"))
            self.assertTrue((home / "sessions" / "sessP" / "approval_allowed.json").is_file())


class WorkspaceFolderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self._saved = {k: os.environ.get(k) for k in
                       ("HUSK_LINREN_SESSIONS", "HUSK_LINREN_WORK", "HUSK_LINREN_AI_SERVICES")}
        for k in self._saved:
            os.environ.pop(k, None)
        ws.WORK_BASE = self.base / "work"
        ws.INBOX_BASE = self.base / "inbox"
        ws.PREVIEW_BASE = self.base / "preview"
        ws.WORK, ws.INBOX, ws.PREVIEW = ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE
        ws.SESSIONS_BASE = self.base / "sessions"
        for d in (ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE):
            d.mkdir(parents=True, exist_ok=True)
        ws.bind_session(FakeHandler("sessA"))

    def tearDown(self):
        for k, v in self._saved.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def test_import_into_session_subfolder_and_reject_traversal(self):
        res = ws.import_b64("pic.png", base64.b64encode(b"PNGDATA").decode(),
                            "work", "", "sessB", "assets/icons")
        self.assertTrue(res.get("ok"), res)
        self.assertEqual(res.get("sessionId"), "sessB")
        self.assertEqual(res.get("subdir"), "assets/icons")
        self.assertEqual(res.get("rel"), "assets/icons/pic.png")
        self.assertTrue((self.base / "sessions" / "sessB" / "work" / "assets" / "icons" / "pic.png").is_file())
        bad = ws.import_b64("x.txt", base64.b64encode(b"x").decode(),
                            "work", "", "sessB", "../escape")
        self.assertFalse(bad.get("ok"))
        self.assertEqual(bad.get("errorClass"), "path")

    def test_move_file_to_target_session_subfolder(self):
        src_root = self.base / "sessions" / "sessA" / "work"
        src_root.mkdir(parents=True, exist_ok=True)
        (src_root / "a.txt").write_text("aaa", encoding="utf-8")
        res = ws.move_workspace_file("a.txt", "work", "sessB", "work", "docs/v1")
        self.assertTrue(res.get("ok"), res)
        self.assertEqual(res.get("rel"), "docs/v1/a.txt")
        self.assertTrue((self.base / "sessions" / "sessB" / "work" / "docs" / "v1" / "a.txt").is_file())
        self.assertFalse((src_root / "a.txt").exists())
        bad = ws.move_workspace_file("docs/v1/a.txt", "work", "sessC", "work", "../evil")
        self.assertFalse(bad.get("ok"))

    def test_search_toggle_endpoint_and_github_prefer_token(self):
        cfg_path = self.base / "ai_services.json"
        captured = []

        class _Resp:
            def __init__(self, data):
                self._data = data

            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def read(self):
                return self._data

        def fake_urlopen(req, timeout=0):
            url = getattr(req, "full_url", str(req))
            auth = ""
            try:
                auth = req.get_header("Authorization") or ""
            except Exception:
                auth = (getattr(req, "headers", {}) or {}).get("Authorization", "")
            captured.append((url, auth))
            if "ghproxy" in url:
                raise OSError("mirror unavailable")
            if "search" in url or "duckduckgo" in url:
                return _Resp(json.dumps({"results": [{"title": "T", "snippet": "S", "url": "U"}]}).encode())
            return _Resp(b"github-content")

        with mock.patch.object(ws, "CFG", cfg_path), mock.patch.object(ws, "urlopen", side_effect=fake_urlopen):
            ws._clear_network_fail_cache()
            ws.save_services({"search": {"enabled": False}})
            off = ws.web_search("abc")
            self.assertFalse(off.get("ok"))
            self.assertEqual(off.get("errorClass"), "search_disabled")
            ws.save_services({"search": {"enabled": True, "endpoint": "https://search.test/api?fmt=1&q={query}",
                                         "apiKey": "key-xyz"},
                              "github": {"prefer": True, "token": "ghp_tok"}})
            captured.clear()
            found = ws.web_search("hello world")
            self.assertTrue(found.get("ok"), found)
            self.assertTrue(captured[0][0].startswith("https://search.test/api?fmt=1&q=hello%20world"))
            self.assertEqual(captured[0][1], "Bearer key-xyz")
            self.assertEqual(found.get("provider"), "custom")
            captured.clear()
            got = ws.github_fetch("https://raw.githubusercontent.com/a/b/c.txt")
            self.assertTrue(got.get("ok"), got)
            self.assertTrue(any(
                url.startswith("https://ghproxy.com/https://raw.githubusercontent.com/") and not auth
                for url, auth in captured
            ))
            self.assertTrue(any(
                url == "https://raw.githubusercontent.com/a/b/c.txt" and auth == "Bearer ghp_tok"
                for url, auth in captured
            ))
            ws.save_services({"github": {"prefer": False, "token": "ghp_tok"}})
            captured.clear()
            got2 = ws.github_fetch("https://raw.githubusercontent.com/a/b/c.txt")
            self.assertTrue(got2.get("ok"), got2)
            self.assertEqual(captured[0][0], "https://raw.githubusercontent.com/a/b/c.txt")
            self.assertEqual(captured[0][1], "Bearer ghp_tok")


class StaticCleanupTests(unittest.TestCase):
    def test_readme_no_personal_declaration_or_fake_settings(self):
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertIn("Android", readme)
        for bad in ("个人自用", "风险自负", "个人使用", "应用功能自检"):
            self.assertNotIn(bad, readme)

    def test_settings_pages_wired_to_real_actions(self):
        st = (ROOT / "app/src/main/java/com/linren/terminal/LinrenSettings.kt").read_text(encoding="utf-8")
        home = (ROOT / "app/src/main/java/com/linren/terminal/LinrenHome.kt").read_text(encoding="utf-8")
        ws_kt = (ROOT / "app/src/main/java/com/linren/terminal/LinrenWorkspace.kt").read_text(encoding="utf-8")
        up = (ROOT / "app/src/main/java/com/linren/terminal/LinrenUpload.kt").read_text(encoding="utf-8")
        ops = (ROOT / "app/src/main/java/com/linren/terminal/LinrenOps.kt").read_text(encoding="utf-8")
        self.assertIn("ops.undoRuntime()", st)
        self.assertIn("ops.cancelProbe()", st)
        self.assertIn("联网与搜索", st)
        self.assertNotIn("MCP", st)
        self.assertNotIn("应用功能自检", st)
        for bad in ("个人自用", "风险自负"):
            self.assertNotIn(bad, st)
        self.assertIn("/api/runtime/undo", ops)
        self.assertIn("/api/runtime/probe/cancel", ops)
        self.assertIn("子文件夹", ws_kt)
        self.assertIn("commitWsPick(pick, s.id, sub)", ws_kt)
        self.assertIn('put("subdir", sub)', up)
        self.assertIn("toSub", home)
        self.assertIn("子文件夹", home)


if __name__ == "__main__":
    unittest.main()
