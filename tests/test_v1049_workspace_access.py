# -*- coding: utf-8 -*-
"""v1.0.38 回归测试：工作区可访问（exec cwd / 隔离守卫）+ 工作区归属选择（导入绑定 / 跨会话移动）。

覆盖：
  1) 守卫 _ai_cmd_workspace_violation：本会话路径（sessions/<sid>、sessions/ai_<sid>、
     work/sessions/<sid>）放行；其他会话仍拦截；default 根仍按旧规则
  2) _ai_workspace_cwd：与 workspace 新布局一致（sessions/<sid>/work），旧布局自动迁移
  3) _ai_exec：把执行会话状态的 cwd 钉到工作区，不再落进 ~/.linren/sessions/ai_<sid> 空目录；
     每条命令都重置（脚本里 cd 不持久化）
  4) workspace 导入：body sessionId 指定目标会话时落进该会话工作区，缺省落当前会话
  5) workspace 移动 /api/workspace/move：跨会话移动文件/目录、重名自动加后缀、
     拒绝 .. 越界与同会话空操作
  6) 提示词与前端接线静态断言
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


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


agent = _load("linren_agent_v1049", AGENT_DIR / "linren-agent.py")
ws = _load("linren_workspace_v1049", AGENT_DIR / "linren_workspace.py")


class _Headers(dict):
    def get(self, key, default=None):
        for k, v in self.items():
            if k.lower() == str(key).lower():
                return v
        return default


class FakeHandler:
    def __init__(self, sid="default", authorized=True):
        self.headers = _Headers({"Authorization": "Bearer key", "X-Linren-Session": sid})
        self.authorized = authorized
        self.json_calls = []

    def _authorized(self, body=None):
        return self.authorized

    def _json(self, obj, code=200):
        self.json_calls.append((obj, code))


class GuardTests(unittest.TestCase):
    def _v(self, cmd, sid):
        return agent._ai_cmd_workspace_violation(cmd, sid)

    def test_own_paths_allowed_including_ai_prefix_and_work_sessions(self):
        for sid in ("sessA", "ai_smy8hi2xm626"):
            own = sid if sid.startswith("ai_") else "ai_" + sid
            self.assertIsNone(self._v("cat ~/.linren/sessions/%s/work/a.txt" % sid, sid))
            self.assertIsNone(self._v("ls /root/.linren/sessions/%s/work" % sid, sid))
            self.assertIsNone(self._v("cat ~/.linren/work/sessions/%s/work/a.txt" % sid, sid))
            self.assertIsNone(self._v("ls /root/.linren/work/sessions/%s" % sid, sid))
            self.assertIsNone(self._v("cat ~/.linren/sessions/%s/work/a.txt" % own, sid))
            self.assertIsNone(self._v("ls ~/.linren/sessions/%s" % own, sid))

    def test_other_sessions_still_blocked(self):
        self.assertIsNotNone(self._v("cat ~/.linren/sessions/sessB/work/a.txt", "sessA"))
        self.assertIsNotNone(self._v("cat ~/.linren/work/sessions/sessB/work/a.txt", "sessA"))
        self.assertIsNotNone(self._v("ls ~/.linren", "sessA"))
        self.assertIsNotNone(self._v("cat ~/.linren/work/a.txt", "sessA"))
        self.assertIsNotNone(self._v("cat sessions/sessB/work/a.txt", "sessA"))
        self.assertIsNotNone(self._v("cat ~/.linren/sessions/ai_other/work/a.txt", "sessA"))

    def test_default_rules_unchanged(self):
        self.assertIsNone(self._v("cat ~/.linren/work/a.txt", "default"))
        self.assertIsNone(self._v("ls ~/.linren/work", "default"))
        self.assertIsNotNone(self._v("ls sessions/sessA/work", "default"))


class ExecCwdTests(unittest.TestCase):
    def test_workspace_cwd_and_legacy_migration(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            env = {"HUSK_LINREN_WORK": str(base / "work"),
                   "HUSK_LINREN_SESSIONS": str(base / "sessions")}
            legacy = base / "work" / "sessions" / "sessA" / "work"
            legacy.mkdir(parents=True)
            (legacy / "old.txt").write_text("old", encoding="utf-8")
            with mock.patch.dict(os.environ, env, clear=False):
                got = agent._ai_workspace_cwd("sessA")
                self.assertEqual(got, base / "sessions" / "sessA" / "work")
                self.assertTrue(got.is_dir())
                self.assertTrue((got / "old.txt").is_file(), "旧布局文件应迁到新会话工作区")

    def test_ai_exec_pins_session_cwd_to_workspace_each_call(self):
        with tempfile.TemporaryDirectory() as td:
            base = Path(td)
            env = {"HUSK_LINREN_WORK": str(base / "work"),
                   "HUSK_LINREN_SESSIONS": str(base / "sessions")}
            sid = "ai_smy8hi2xm626"
            key = "ai_" + sid
            seen = {}

            def fake_run_one(cmd, timeout, task_id=None, session_id=None, cwd=None, env=None):
                seen["session_id"] = session_id
                seen["cwd"] = str(cwd)
                seen["state_cwd"] = agent.SESSIONS.get(session_id, {}).get("cwd")
                return {"ok": True}

            with mock.patch.dict(os.environ, env, clear=False):
                # 模拟上一轮脚本 cd 出去把会话状态 cwd 带偏
                agent.SESSIONS[key] = {"cwd": "/root/.linren/sessions/" + key, "env": {},
                                       "tasks": set(), "workDir": "/", "locked": False}
                with mock.patch.object(agent, "run_one", side_effect=fake_run_one):
                    agent._ai_exec("pwd", 5, "t1", sid)
                want = str(base / "sessions" / sid / "work")
                self.assertEqual(seen["session_id"], key)
                self.assertEqual(seen["cwd"], want)
                self.assertEqual(seen["state_cwd"], want, "会话状态 cwd 必须被重置到工作区")
                self.assertFalse((base / "sessions" / key).exists(),
                                 "不应再创建 ~/.linren/sessions/ai_<sid> 空壳目录")


class WorkspaceBindingTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self._saved_env = {k: os.environ.get(k) for k in ("HUSK_LINREN_SESSIONS", "HUSK_LINREN_WORK")}
        for k in self._saved_env:
            os.environ.pop(k, None)
        ws.WORK_BASE = self.base / "work"
        ws.INBOX_BASE = self.base / "inbox"
        ws.PREVIEW_BASE = self.base / "preview"
        ws.WORK, ws.INBOX, ws.PREVIEW = ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE
        ws.SESSIONS_BASE = self.base / "sessions"
        for d in (ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE):
            d.mkdir(parents=True, exist_ok=True)
        ws._BOUND_SID = "default"

    def tearDown(self):
        for k, v in self._saved_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def _bind(self, sid):
        ws.bind_session(FakeHandler(sid))

    def test_import_into_target_session(self):
        self._bind("sessA")
        raw = b"hello"
        import base64
        res = ws.import_b64("a.txt", base64.b64encode(raw).decode(), "work", "", "sessB")
        self.assertTrue(res.get("ok"), res)
        self.assertEqual(res.get("sessionId"), "sessB")
        self.assertTrue((self.base / "sessions" / "sessB" / "work" / "a.txt").is_file())
        self.assertFalse((self.base / "sessions" / "sessA" / "work" / "a.txt").exists())
        # 缺省仍落当前绑定会话
        res2 = ws.import_b64("b.txt", base64.b64encode(b"bb").decode(), "work")
        self.assertTrue(res2.get("ok"), res2)
        self.assertTrue((self.base / "sessions" / "sessA" / "work" / "b.txt").is_file())
        # 错误的 sessionId 不会逃出 sessions 根
        bad = ws.import_b64("c.txt", base64.b64encode(b"cc").decode(), "work", "", "../evil")
        self.assertTrue(bad.get("ok"), bad)
        self.assertEqual(bad.get("sessionId"), "_evil")
        self.assertTrue((self.base / "sessions" / "_evil" / "work" / "c.txt").is_file())

    def test_move_between_sessions_and_conflict(self):
        self._bind("sessA")
        (self.base / "sessions" / "sessA" / "work").mkdir(parents=True, exist_ok=True)
        src = self.base / "sessions" / "sessA" / "work" / "proj"
        src.mkdir()
        (src / "x.txt").write_text("x", encoding="utf-8")
        target = self.base / "sessions" / "sessB" / "work"
        target.mkdir(parents=True, exist_ok=True)
        (target / "proj").mkdir()
        (target / "proj" / "x.txt").write_text("other", encoding="utf-8")

        res = ws.move_workspace_file("proj", "work", "sessB", "work")
        self.assertTrue(res.get("ok"), res)
        self.assertEqual(res.get("renamed"), "proj_2")
        self.assertEqual(res.get("rel"), "proj_2")
        self.assertFalse(src.exists())
        self.assertTrue((target / "proj_2" / "x.txt").is_file())

        # 同会话 / 同位置：拒绝
        same = ws.move_workspace_file("proj_2", "work", "sessB", "work")
        self.assertFalse(same.get("ok"))
        # 越界与不存在
        self.assertFalse(ws.move_workspace_file("../x", "work", "sessB")["ok"])
        self.assertFalse(ws.move_workspace_file("nope.txt", "work", "sessB")["ok"])

    def test_dispatch_move_and_import_routes(self):
        self._bind("sessA")
        h = FakeHandler("sessA")
        ok = ws.dispatch(h, "POST", "/api/workspace/move", {},
                         {"rel": "a.txt", "sessionId": "sessB"})
        self.assertTrue(ok)
        self.assertTrue(h.json_calls and h.json_calls[-1][0].get("errorClass") == "not_found")
        import base64
        (self.base / "sessions" / "sessA" / "work").mkdir(parents=True, exist_ok=True)
        ok = ws.dispatch(h, "POST", "/api/workspace/import", {},
                         {"name": "z.txt", "contentB64": base64.b64encode(b"z").decode(),
                          "dest": "work", "sessionId": "sessB"})
        self.assertTrue(ok)
        self.assertTrue(h.json_calls[-1][0].get("ok"))
        self.assertTrue((self.base / "sessions" / "sessB" / "work" / "z.txt").is_file())


class StaticWiringTests(unittest.TestCase):
    def test_prompts_and_workspace_text_fixed_storage_path(self):
        prompts = (AGENT_DIR / "core/context/prompts.py").read_text(encoding="utf-8")
        self.assertNotIn("~/.linren/agent/linren_storage.py", prompts)
        self.assertIn("/usr/local/share/linren/agent/linren_storage.py", prompts)
        self.assertIn("exec 的工作目录就是当前会话工作区根", prompts)
        wsrc = (AGENT_DIR / "linren_workspace.py").read_text(encoding="utf-8")
        self.assertIn("/usr/local/share/linren/agent/linren_storage.py", wsrc)
        self.assertIn('"/api/workspace/move"', wsrc)
        self.assertIn("def move_workspace_file", wsrc)
        self.assertIn("def _dest_root_for", wsrc)

    def test_agent_src_has_cwd_pin_and_alias_guard(self):
        src = (AGENT_DIR / "linren-agent.py").read_text(encoding="utf-8")
        self.assertIn("def _ai_sid_aliases", src)
        self.assertIn('sess["cwd"] = str(cwd)', src)

    def test_bundled_plugin_1_0_34_optional_fastapi_route(self):
        import json as _json
        import zipfile
        zp = AGENT_DIR / "bundled-plugins/linren_apk_builder-1.0.34.zip"
        self.assertTrue(zp.is_file())
        with zipfile.ZipFile(str(zp)) as zf:
            man = _json.loads(zf.read("linren-plugin.json").decode("utf-8"))
            self.assertEqual(man.get("version"), "1.0.34")
            init = zf.read("extensions/apk_builder/__init__.py").decode("utf-8")
        self.assertIn("try:", init)
        self.assertIn("from .routes import make_router", init)
        self.assertIn("def make_router(*_a, **_kw):", init)
        pm = (AGENT_DIR / "linren_plugin_manager.py").read_text(encoding="utf-8")
        self.assertIn("def _zip_plugin_version", pm)
        self.assertIn("bundled.upgrade", pm)
        self.assertIn('out["upgraded"]', pm)

    def test_client_wiring_for_workspace_binding(self):
        home = (ROOT / "app/src/main/java/com/linren/terminal/LinrenHome.kt").read_text(encoding="utf-8")
        ws_kt = (ROOT / "app/src/main/java/com/linren/terminal/LinrenWorkspace.kt").read_text(encoding="utf-8")
        up = (ROOT / "app/src/main/java/com/linren/terminal/LinrenUpload.kt").read_text(encoding="utf-8")
        self.assertIn("var wsPick by mutableStateOf<WsPick?>(null)", home)
        self.assertIn("fun cancelWsPick()", home)
        self.assertIn("fun askMoveToWorkspace(path: String)", home)
        self.assertIn("state.wsPick?.let { WorkspaceTargetPickOverlay(state, it) }", home)
        self.assertIn('"/api/workspace/move"', home)
        self.assertIn('targetSid: String? = null', up)
        self.assertIn('if (tgt.isNotEmpty()) put("sessionId", tgt)', up)
        self.assertIn('if (targetSid.isNotEmpty()) put("sessionId", targetSid)', up)
        self.assertIn("internal data class WsPick", ws_kt)
        self.assertIn("internal fun WorkspaceTargetPickOverlay", ws_kt)
        self.assertIn("MiniButton(\"归属会话…\") { state.askMoveToWorkspace(f.path) }", ws_kt)
        self.assertIn("LinrenUpload.importFile(cfg, a.file, a.name, \"work\", targetSid, subdir)", home)


if __name__ == "__main__":
    unittest.main()
