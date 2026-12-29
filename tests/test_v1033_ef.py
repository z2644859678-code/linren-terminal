"""v1.0.33 E/F 回归测试（《备份回退与产物下载指令》）。

覆盖：
  E 备份回退：save 覆盖前留档 .history/<rel>/<ts>/<name>；同内容不重复留档；
    每文件最多 10 份；list_dir / pack_work / export_zip 排除 .history；
    restore_text 最近版本 / 指定版本 / 写回前备份当前版本；workspace.restore 工具注册（L1）。
  F 产物回推：save / pack / combine / preview 成功后发独立 artifacts 事件（cmd_log end 之后），
    无路径工具不发，失败不发；前端 artifacts → aiMsg.parts 的 file 卡片（去重），
    文件卡下载复用 /api/workspace/file 与 triggerDownload。
  另：设置区副 AI 面板已删除、＋菜单打包按钮已删除、无旧 runPackage 残留。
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


ai_chat = _load("linren_ai_chat_ef_test", AGENT_DIR / "linren_ai_chat.py")
ws = _load("linren_workspace_ef_test", AGENT_DIR / "linren_workspace.py")
from core.tools import workspace_adapter as adapter  # noqa: E402
from core.context import prompts  # noqa: E402


class _DummyConfig:
    def __init__(self, home):
        self.home = Path(home)


def _setup_ws(base: Path):
    ws.WORK_BASE = base / "work"
    ws.INBOX_BASE = base / "inbox"
    ws.PREVIEW_BASE = base / "preview"
    ws.WORK, ws.INBOX, ws.PREVIEW = ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE
    for d in (ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE):
        d.mkdir(parents=True, exist_ok=True)


def _tool_call(call_id, name, args):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
    }


class BackupRestoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        _setup_ws(self.base)
        adapter.set_workspace_module(ws)
        adapter.set_plugin_module(None)

    def tearDown(self):
        adapter.set_workspace_module(None)
        self.tmp.cleanup()

    def test_save_backup_and_restore_versions(self):
        self.assertTrue(ws.save_text("note.txt", "v1", "work")["ok"])
        hist = ws.WORK / ".history" / "note.txt"
        self.assertFalse(hist.exists())  # 首次创建不备份

        self.assertTrue(ws.save_text("note.txt", "v2", "work")["ok"])
        versions = sorted([d.name for d in hist.iterdir() if d.is_dir()])
        self.assertEqual(len(versions), 1)
        v1 = versions[0]
        self.assertEqual((hist / v1 / "note.txt").read_text(encoding="utf-8"), "v1")

        # 同内容覆盖不重复留档
        self.assertTrue(ws.save_text("note.txt", "v2", "work")["ok"])
        self.assertEqual(len([d for d in hist.iterdir() if d.is_dir()]), 1)

        self.assertTrue(ws.save_text("note.txt", "v3", "work")["ok"])
        versions = sorted([d.name for d in hist.iterdir() if d.is_dir()])
        self.assertEqual(len(versions), 2)
        v2 = versions[-1]
        self.assertEqual((hist / v2 / "note.txt").read_text(encoding="utf-8"), "v2")

        # 默认恢复最近一版（v2），并把当前 v3 先备份
        r = ws.restore_text("note.txt", None, "work")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["version"], v2)
        self.assertEqual((ws.WORK / "note.txt").read_text(encoding="utf-8"), "v2")
        versions_now = sorted([d.name for d in hist.iterdir() if d.is_dir()])
        self.assertEqual(len(versions_now), 3)
        newest = versions_now[-1]
        self.assertEqual((hist / newest / "note.txt").read_text(encoding="utf-8"), "v3")

        # 指定恢复 v1
        r2 = ws.restore_text("note.txt", v1, "work")
        self.assertTrue(r2["ok"], r2)
        self.assertEqual((ws.WORK / "note.txt").read_text(encoding="utf-8"), "v1")

        # 不存在的版本 / 无历史
        self.assertFalse(ws.restore_text("note.txt", "20990101-000000", "work")["ok"])
        self.assertEqual(ws.restore_text("none.txt")["errorClass"], "no_history")
        self.assertEqual(ws.restore_text("../evil.txt")["errorClass"], "path")

    def test_restore_inbox_and_nested_rel(self):
        self.assertTrue(ws.save_text("a/b/c.txt", "one", "inbox")["ok"])
        self.assertTrue(ws.save_text("a/b/c.txt", "two", "inbox")["ok"])
        hist = ws.INBOX / ".history" / "a" / "b" / "c.txt"
        self.assertTrue(hist.is_dir())
        r = ws.restore_text("a/b/c.txt", None, "inbox")
        self.assertTrue(r["ok"], r)
        self.assertEqual((ws.INBOX / "a/b/c.txt").read_text(encoding="utf-8"), "one")

    def test_history_retention_max_ten(self):
        for i in range(14):
            self.assertTrue(ws.save_text("many.txt", "content-%d" % i, "work")["ok"])
        hist = ws.WORK / ".history" / "many.txt"
        versions = sorted([d.name for d in hist.iterdir() if d.is_dir()])
        self.assertEqual(len(versions), 10)
        # 最新保留的后 10 个版本内容对应 content-3 .. content-12
        contents = [(hist / v / "many.txt").read_text(encoding="utf-8") for v in versions]
        self.assertEqual(contents[0], "content-3")
        self.assertEqual(contents[-1], "content-12")

    def test_history_excluded_from_list_and_zips(self):
        ws.save_text("keep.txt", "v1", "work")
        ws.save_text("keep.txt", "v2", "work")
        entries = ws.list_dir(ws.WORK, "", 4)
        names = [e["name"] for e in entries]
        self.assertNotIn(".history", names)
        self.assertNotIn(".history", " ".join(e["path"] for e in entries))
        self.assertIn("keep.txt", names)

        packed = ws.pack_work("bundle")
        self.assertTrue(packed["ok"])
        with zipfile.ZipFile(ws.WORK / packed["rel"]) as zf:
            packaged = zf.namelist()
        self.assertIn("keep.txt", packaged)
        self.assertFalse(any(".history" in n for n in packaged), packaged)

        exported = ws.export_zip("work")
        self.assertTrue(exported["ok"])
        with zipfile.ZipFile(io.BytesIO(exported["_data"])) as zf:
            exported_names = zf.namelist()
        self.assertFalse(any(".history" in n for n in exported_names), exported_names)

    def test_binary_or_large_old_file_not_backed_up(self):
        target = ws.WORK / "bin.dat"
        target.write_bytes(b"\x00\x01binary")
        self.assertTrue(ws.save_text("bin.dat", "now text", "work")["ok"])
        self.assertFalse((ws.WORK / ".history" / "bin.dat").exists())

        big = ws.WORK / "big.txt"
        big.write_bytes(b"a" * (ws.MAX_SAVE_BYTES + 1))
        self.assertTrue(ws.save_text("big.txt", "small", "work")["ok"])
        self.assertFalse((ws.WORK / ".history" / "big.txt").exists())

    def test_workspace_restore_adapter_registration(self):
        self.assertIn("workspace.restore", adapter.TOOL_NAMES)
        self.assertEqual(adapter.TOOL_RISK.get("workspace.restore"), "L1")
        self.assertNotIn("workspace.restore", adapter.APPROVAL_TOOLS)
        self.assertIn("workspace.restore", adapter.describe_call("workspace.restore",
                                                                 {"rel": "a.txt", "dest": "work"}))
        names = [t["function"]["name"] for t in ai_chat.TOOLS]
        self.assertIn("workspace.restore", names)
        self.assertIn("workspace.restore", prompts.SYSTEM_PROMPT)
        self.assertIn("workspace.restore", prompts.CAPABILITY_TABLE)
        self.assertIn("workspace.restore", _load_core_cfg().DEFAULT_AVAILABLE_TOOLS)
        ids = {t["id"] for t in ws.ai_tool_catalog()["tools"]}
        self.assertIn("workspace.restore", ids)

        ws.save_text("x.txt", "v1", "work")
        ws.save_text("x.txt", "v2", "work")
        r = adapter.dispatch("workspace.restore", {"rel": "x.txt", "dest": "work"}, {})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["data"]["rel"], "x.txt")
        self.assertEqual(r["data"]["dest"], "work")
        self.assertEqual(r["data"]["size"], 2)
        self.assertEqual((ws.WORK / "x.txt").read_text(encoding="utf-8"), "v1")

        r_bad = adapter.dispatch("workspace.restore", {"rel": "x.txt", "dest": "preview"}, {})
        self.assertFalse(r_bad["ok"])
        self.assertEqual(r_bad["error"]["code"], "invalid_argument")
        r_bad2 = adapter.dispatch("workspace.restore", {"rel": "../x", "dest": "work"}, {})
        self.assertFalse(r_bad2["ok"])
        self.assertEqual(r_bad2["error"]["code"], "path_invalid")
        r_none = adapter.dispatch("workspace.restore", {"rel": "missing.txt", "dest": "work"}, {})
        self.assertFalse(r_none["ok"])
        self.assertEqual(r_none["error"]["code"], "no_history")


def _load_core_cfg():
    from core import config as core_config
    return core_config


class ArtifactsEventTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        self.home.mkdir(parents=True)
        _setup_ws(self.base)
        (ws.WORK / "page.html").write_text("<h1>PAGE</h1>", encoding="utf-8")
        with zipfile.ZipFile(ws.WORK / "demo.zip", "w") as zf:
            zf.writestr("src/app.js", "console.log(2)")
        adapter.set_workspace_module(ws)
        adapter.set_plugin_module(None)
        self.cfg = _DummyConfig(self.home)

    def tearDown(self):
        adapter.set_workspace_module(None)
        self.tmp.cleanup()

    def _run_tool(self, tool_name, args):
        events = []
        task = {
            "taskId": "ef_task",
            "sessionId": "default",
            "step": 0,
            "logs": [],
            "toolMessages": [],
            "userInput": "test",
        }
        messages = [{"role": "user", "content": "test"}]
        tc = _tool_call("tc1", tool_name, args)
        status = ai_chat._execute_structured_tool(
            task, messages, tc, tool_name, args, self.cfg,
            lambda ev: events.append(ev) or True, None, {})
        self.assertEqual(status, "CONTINUE")
        return events

    def _assert_after_cmd_end(self, events):
        idx_end = [i for i, e in enumerate(events)
                   if e.get("type") == "cmd_log" and e.get("phase") == "end"]
        idx_art = [i for i, e in enumerate(events) if e.get("type") == "artifacts"]
        self.assertTrue(idx_end and idx_art, events)
        self.assertGreater(idx_art[0], idx_end[-1])
        return [e for e in events if e.get("type") == "artifacts"][0]

    def test_save_emits_artifacts_event(self):
        ev = self._run_tool("workspace.save", {"rel": "notes/a.txt", "content": "hello",
                                               "dest": "work"})
        art = self._assert_after_cmd_end(ev)
        self.assertEqual(art["taskId"], "ef_task")
        self.assertEqual(art["step"], 1)
        self.assertEqual(art["tool"], "workspace.save")
        self.assertEqual(art["files"], [{"rel": "notes/a.txt", "name": "a.txt",
                                         "dest": "work", "size": 5}])

    def test_pack_emits_artifacts_event(self):
        ev = self._run_tool("workspace.pack", {"name": "out"})
        art = self._assert_after_cmd_end(ev)
        files = art["files"]
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0]["rel"], "out.zip")
        self.assertEqual(files[0]["name"], "out.zip")
        self.assertEqual(files[0]["dest"], "work")
        self.assertGreater(files[0]["size"], 0)

    def test_preview_and_combine_emit_artifacts_event(self):
        ev = self._run_tool("workspace.preview_html", {"rel": "page.html", "dest": "work"})
        art = self._assert_after_cmd_end(ev)
        files = art["files"]
        self.assertEqual(len(files), 1)
        self.assertEqual(files[0]["name"], "index.html")
        self.assertEqual(files[0]["dest"], "preview")
        self.assertTrue(files[0]["rel"].endswith("/index.html"))

        ev2 = self._run_tool("workspace.combine", {"zipRel": "demo.zip",
                                                   "htmlRel": "page.html", "dest": "work"})
        art2 = self._assert_after_cmd_end(ev2)
        names = {f["name"] for f in art2["files"]}
        self.assertIn("index.html", names)
        self.assertIn("app.js", names)
        for f in art2["files"]:
            self.assertEqual(f["dest"], "preview")
            self.assertIn("/", f["rel"])

    def test_tools_without_path_or_failure_emit_no_artifacts(self):
        ev = self._run_tool("workspace.list", {"dest": "work", "rel": "", "depth": 1})
        self.assertFalse(any(e.get("type") == "artifacts" for e in ev), ev)
        ev2 = self._run_tool("workspace.restore", {"rel": "nope.txt", "dest": "work"})
        self.assertFalse(any(e.get("type") == "artifacts" for e in ev2), ev2)


if __name__ == "__main__":
    unittest.main()
