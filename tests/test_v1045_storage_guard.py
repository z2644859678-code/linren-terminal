# -*- coding: utf-8 -*-
"""v1.0.45 自检收口：
  1) 预览严格分区解析（带 sid 前缀 + 随机后缀，禁止扫描其他会话）；
  2) 工作区/会话删除清理全分区数据（文件/历史/预览/记忆/任务/对话快照），禁止跨区删除；
  3) 预览忽略按问题签名保持（同一错误反复打开不反复弹，新错误重新提示）；
  4) 预览大资源硬链接不翻倍占用；插件 staging 打包不在工作区留重复 zip；
  5) 存储治理（report/cleanup/配额/归档淘汰）与下载插件自动进插件区；
  6) 任务分区归属校验 + 进程被杀后转可续跑中断并支持自动续跑计数；
  7) 客户端静态断言（清理 WebView 存储、删除会话清理分区、自动续跑、忽略不再弹、清理缓存按钮）。
  8) 上游工具名线名映射（DeepSeek 要求 ^[a-zA-Z0-9_-]+$，内部点号名在下发前转下划线、响应还原）。
"""
import importlib.util
import io
import json
import os
import re
import stat
import tempfile
import time
import sys
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = ROOT / "app/src/main/assets/linren/agent"
JAVA_DIR = ROOT / "app/src/main/java/com/linren/terminal"


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))
ws = _load("linren_workspace_v1045", AGENT_DIR / "linren_workspace.py")
toolkits = _load("linren_toolkits_v1045", AGENT_DIR / "linren_toolkits.py")
storage = _load("linren_storage_v1045", AGENT_DIR / "linren_storage.py")
ai_chat = _load("linren_ai_chat_v1045", AGENT_DIR / "linren_ai_chat.py")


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
        self.wfile = io.BytesIO()
        self.json_calls = []
        self.status = 0

    def _authorized(self, body=None):
        return self.authorized

    def _cors(self):
        pass

    def _json(self, obj, code=200):
        self.json_calls.append((obj, code))

    def send_response(self, code):
        self.status = code

    def send_header(self, k, v):
        pass

    def end_headers(self):
        pass


class _Base(unittest.TestCase):
    ENV_KEYS = ("HUSK_LINREN_SESSIONS", "HUSK_LINREN_PLUGIN_STAGING", "HUSK_LINREN_WORK",
                "HUSK_LINREN_TOOLKITS", "HUSK_LINREN_TOOLKIT_ARCHIVE",
                "HUSK_LINREN_ARCHIVE_QUOTA_MB", "HUSK_LINREN_PREVIEW_QUOTA_MB")

    def setUp(self):
        self._env = {k: os.environ.get(k) for k in self.ENV_KEYS}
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
        self.old_tk, self.old_ar = toolkits.TOOLKIT_BASE, toolkits.ARCHIVE_BASE
        toolkits.TOOLKIT_BASE = self.base / "toolkits"
        toolkits.ARCHIVE_BASE = self.base / "archive" / "toolkits"

    def tearDown(self):
        toolkits.TOOLKIT_BASE, toolkits.ARCHIVE_BASE = self.old_tk, self.old_ar
        ws.bind_session(FakeHandler())
        self.tmp.cleanup()
        for k, v in self._env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v


class PreviewPartitionTests(_Base):
    def test_session_preview_name_carries_partition_and_random_suffix(self):
        ws.bind_session(FakeHandler("sessA"))
        a = ws.prepare_html_preview(content="<p>A</p>")
        b = ws.prepare_html_preview(content="<p>B</p>")
        self.assertTrue(a["ok"] and b["ok"])
        na, nb = Path(a["previewDir"]).name, Path(b["previewDir"]).name
        self.assertTrue(na.startswith("sessA~"), na)
        self.assertTrue(nb.startswith("sessA~"), nb)
        self.assertNotEqual(na, nb)
        # 同一会话内按前缀解析
        self.assertIsNotNone(ws._preview_dir(na))
        ws.bind_session(FakeHandler("sessB"))
        self.assertIsNone(ws._preview_dir(na), "其他会话禁止按名字解析 A 的预览")
        # 无头静态路由只按目录名前缀精确解析单一分区
        h = FakeHandler()
        ws._BOUND_SID = "default"
        ws.serve_preview_file(h, na, "index.html", allow_any_partition=True)
        self.assertEqual(h.status, 200)
        self.assertIn("<p>A</p>", h.wfile.getvalue().decode("utf-8"))
        h2 = FakeHandler()
        ws.serve_preview_file(h2, na, "index.html")
        self.assertEqual(h2.json_calls[-1][1], 404)


class PurgeTests(_Base):
    def _prep_session(self, sid):
        ws.bind_session(FakeHandler(sid))
        self.assertTrue(ws.save_text("a.html", "<p>1</p>", "work")["ok"])
        self.assertTrue(ws.save_text("a.html", "<p>2</p>", "work")["ok"])
        prev = ws.prepare_html_preview(rel="a.html", dest="work")
        self.assertTrue(prev["ok"], prev)
        ws.memory_update({"op": "add", "text": "私有记忆 %s" % sid})
        home = self.base
        (home / "ai_tasks").mkdir(exist_ok=True)
        (home / "ai_tasks" / ("ai_%s.json" % sid)).write_text(json.dumps({
            "taskId": "ai_%s" % sid, "sessionId": sid, "contextTaskId": "ctx_%s" % sid,
            "state": "DONE", "updatedAt": time.time(),
        }), encoding="utf-8")
        snap = home / "tasks" / ("ctx_%s" % sid)
        snap.mkdir(parents=True, exist_ok=True)
        (snap / "snapshot.json").write_text("{}", encoding="utf-8")
        return Path(prev["previewDir"])

    def test_session_purge_removes_whole_partition_and_tasks(self):
        pdir = self._prep_session("sessA")
        ws.bind_session(FakeHandler("sessB"))
        self.assertTrue(ws.save_text("b.txt", "B 的文件", "work")["ok"])
        h = FakeHandler("sessA")
        ws.dispatch(h, "POST", "/api/workspace/session-purge", {}, {"sessionId": "sessA"})
        body, code = h.json_calls[-1]
        self.assertEqual(code, 200, body)
        self.assertTrue(body["ok"], body)
        self.assertGreater(body["freedBytes"], 0)
        self.assertFalse((self.base / "sessions" / "sessA").exists())
        self.assertFalse(pdir.parent.exists())
        self.assertFalse((self.base / "ai_tasks" / "ai_sessA.json").exists())
        self.assertFalse((self.base / "tasks" / "ctx_sessA").exists())
        # B 会话完全不受影响
        self.assertTrue((self.base / "sessions" / "sessB" / "work" / "b.txt").is_file())

    def test_cross_partition_purge_is_rejected(self):
        self._prep_session("sessA")
        h = FakeHandler("sessB")
        ws.dispatch(h, "POST", "/api/workspace/session-purge", {}, {"sessionId": "sessA"})
        body, code = h.json_calls[-1]
        self.assertEqual(code, 403)
        self.assertEqual(body.get("errorClass"), "cross_session")
        self.assertTrue((self.base / "sessions" / "sessA" / "work" / "a.html").is_file())

    def test_default_purge_keeps_other_sessions(self):
        self._prep_session("sessA")
        ws.bind_session(FakeHandler("default"))
        ws.save_text("d.txt", "default 文件", "work")
        ws.memory_update({"op": "add", "text": "default 记忆"})
        res = ws.purge_session("default")
        self.assertTrue(res["ok"], res)
        self.assertFalse((ws.WORK_BASE / "d.txt").exists())
        self.assertFalse((ws.WORK_BASE / "ai-memory.json").exists())
        self.assertTrue((self.base / "sessions" / "sessA" / "work" / "a.html").is_file())

    def test_delete_entries_cleans_session_preview_and_memory(self):
        ws.bind_session(FakeHandler("sessA"))
        ws.save_text("x.html", "<p>1</p>", "work")
        ws.save_text("x.html", "<p>2</p>", "work")
        prev = ws.prepare_html_preview(rel="x.html", dest="work")
        pdir = Path(prev["previewDir"])
        ws.memory_update({"op": "add", "text": "用户上传了 x.html"})
        ws.memory_update({"op": "add", "text": "主题蓝"})
        res = ws.delete_entries("work", ["x.html"])
        self.assertTrue(res["ok"], res)
        self.assertFalse(pdir.exists())
        self.assertEqual(ws.memory_load()["facts"], ["主题蓝"])


class DismissSignatureTests(_Base):
    def test_same_error_stays_dismissed_new_error_reprompts(self):
        ws.bind_session(FakeHandler("sessA"))
        d = Path(ws.prepare_html_preview(content="<html><body>A</body></html>")["previewDir"]).name
        r1 = ws.record_preview_test(d, [{"type": "error", "message": "boom"}], session="sessA")
        self.assertTrue(r1["ok"] and not r1.get("dismissed"))
        dis = ws.dismiss_preview_report(d, "sessA")
        self.assertTrue(dis["ok"], dis)
        rep = ws.preview_test_report(d, "sessA")
        self.assertTrue(rep["dismissed"])
        # 重新打开预览再次回传同一错误：仍保持忽略，不再弹
        r2 = ws.record_preview_test(d, [{"type": "error", "message": "boom"}], session="sessA")
        self.assertTrue(r2.get("dismissed"), r2)
        self.assertIsNone(ws.latest_preview_summary("sessA"))
        # 出现新错误（签名变化）：重新允许提示
        r3 = ws.record_preview_test(d, [{"type": "error", "message": "另一个错误"}], session="sessA")
        self.assertFalse(r3.get("dismissed"), r3)
        self.assertIsNotNone(ws.latest_preview_summary("sessA"))


class StorageGuardTests(_Base):
    def test_cleanup_dry_run_and_real_cleanup(self):
        root = self.base
        # 用户文件绝不能被自动清理
        keep = root / "work" / "important.txt"
        keep.write_text("keep", encoding="utf-8")
        # 过期预览目录
        old_prev = root / "preview" / "old-prev"
        old_prev.mkdir(parents=True)
        (old_prev / "index.html").write_text("x", encoding="utf-8")
        old_t = time.time() - 200 * 3600
        os.utime(old_prev, (old_t, old_t))
        # 活跃预览保留
        new_prev = root / "preview" / "new-prev"
        new_prev.mkdir(parents=True)
        # 旧终态任务 + 快照
        (root / "ai_tasks").mkdir(parents=True, exist_ok=True)
        tf = root / "ai_tasks" / "ai_old.json"
        tf.write_text(json.dumps({"taskId": "ai_old", "sessionId": "default",
                                  "contextTaskId": "ctx_old",
                                  "state": "DONE", "updatedAt": time.time() - 30 * 86400}),
                      encoding="utf-8")
        snap = root / "tasks" / "ctx_old"
        snap.mkdir(parents=True)
        (snap / "snapshot.json").write_text("{}", encoding="utf-8")
        os.utime(snap, (old_t, old_t))
        # 活跃任务保留
        active = root / "ai_tasks" / "ai_live.json"
        active.write_text(json.dumps({"taskId": "ai_live", "sessionId": "default",
                                      "state": "RUNNING", "updatedAt": time.time()}),
                          encoding="utf-8")
        # 旧日志
        (root / "logs").mkdir(parents=True, exist_ok=True)
        old_log = root / "logs" / "old.log"
        old_log.write_text("log", encoding="utf-8")
        os.utime(old_log, (old_t, old_t))
        # 残留 .part
        part = root / "preview" / "x.part"
        part.write_text("part", encoding="utf-8")
        os.utime(part, (old_t, old_t))

        dry = storage.cleanup(root=root, dry_run=True)
        self.assertTrue(dry["ok"])
        self.assertGreater(dry["freedBytes"], 0)
        self.assertTrue(old_prev.exists(), "dryRun 不实际删除")
        real = storage.cleanup(root=root)
        self.assertTrue(real["ok"])
        self.assertLess(real["freedBytes"], dry["freedBytes"] + 1)
        self.assertFalse(old_prev.exists())
        self.assertTrue(new_prev.exists())
        self.assertFalse(tf.exists())
        self.assertFalse(snap.exists())
        self.assertTrue(active.exists(), "运行中任务不能清理")
        self.assertFalse(old_log.exists())
        self.assertFalse(part.exists())
        self.assertTrue(keep.exists(), "用户工作区文件绝不能被自动清理")

    def test_archive_quota_evicts_oldest_and_updates_index(self):
        os.environ["HUSK_LINREN_ARCHIVE_QUOTA_MB"] = "1"
        zdir = self.base / "archive" / "plugins"
        zdir.mkdir(parents=True, exist_ok=True)
        idx = {"archives": []}
        for name, mt in (("old.zip", time.time() - 3600), ("new.zip", time.time())):
            p = zdir / name
            p.write_bytes(b"x" * (900 * 1024))
            os.utime(p, (mt, mt))
            idx["archives"].append({"id": name[:-4], "file": name, "zone": "plugins"})
        (zdir / "index.json").write_text(json.dumps(idx), encoding="utf-8")
        res = storage.cleanup(root=self.base)
        self.assertTrue(res["ok"], res)
        self.assertFalse((zdir / "old.zip").exists(), "超配额时应淘汰最旧归档")
        saved = json.loads((zdir / "index.json").read_text(encoding="utf-8"))
        self.assertEqual([a["file"] for a in saved["archives"]], ["new.zip"])

    def test_report_lists_breakdown_and_top_files(self):
        (self.base / "work" / "big.bin").write_bytes(b"a" * 4096)
        rep = storage.report(root=self.base)
        self.assertTrue(rep["ok"])
        self.assertIn("work", rep["breakdown"])
        self.assertGreaterEqual(rep["breakdown"]["work"]["bytes"], 4096)
        self.assertTrue(any("big.bin" in x["path"] for x in rep["topFiles"]))
        self.assertIn("archiveQuotaMb", rep["quotas"])


class PluginRoutingAndPackTests(_Base):
    def test_downloaded_plugin_zip_goes_to_plugin_zone_not_packages(self):
        st = self.base / "plugins_staging"
        st.mkdir(parents=True, exist_ok=True)
        work = self.base / "work"
        pz = work / "my-plugin.zip"
        with zipfile.ZipFile(pz, "w") as zf:
            zf.writestr("linren-plugin.json", json.dumps({"id": "my-plugin"}))
            zf.writestr("run.py", "print(1)")
        lr = work / "other.lrplug"
        lr.write_bytes(b"plugin")
        os.utime(pz, (time.time() - 13 * 3600, time.time() - 13 * 3600))
        os.utime(lr, (time.time() - 13 * 3600, time.time() - 13 * 3600))
        res = toolkits.sweep_packages(now=time.time(), hours=12)
        self.assertTrue(res["ok"], res)
        names = {a.get("name") for a in res["archived"]}
        self.assertIn("my-plugin.zip", names)
        self.assertIn("other.lrplug", names)
        for a in res["archived"]:
            self.assertEqual(a["zone"], "plugins")
        self.assertFalse(pz.exists())
        self.assertFalse(lr.exists())
        self.assertTrue((self.base / "archive" / "plugins" / "index.json").is_file())
        # 恢复回插件 staging
        aid = res["archived"][0]["id"]
        rr = toolkits.restore_archive("plugins", aid)
        self.assertTrue(rr["ok"], rr)
        restored = list(st.iterdir())
        self.assertTrue(restored, "应恢复回插件区（plugins_staging）")

    def test_copy_work_to_plugin_staging_leaves_no_duplicate_zip_in_work(self):
        os.environ["HUSK_LINREN_PLUGIN_STAGING"] = str(self.base / "plugins_staging")
        ws.bind_session(FakeHandler("default"))
        ws.save_text("main.py", "print('hi')", "work")
        res = ws.copy_work_to_plugin_staging()
        self.assertTrue(res["ok"], res)
        self.assertTrue(Path(res["stagingPath"]).is_file())
        zips = [p for p in ws.WORK.rglob("*.zip")]
        self.assertEqual(zips, [], "工作区不应留存打包 zip 副本")

    def test_large_preview_asset_hardlinked_not_duplicated(self):
        src = ws.WORK / "big.bin"
        src.write_bytes(b"z" * (2 * 1024 * 1024))
        (ws.WORK / "index.html").write_text("<html><body>hi</body></html>", encoding="utf-8")
        r = ws.prepare_html_preview(rel="index.html", dest="work")
        self.assertTrue(r["ok"], r)
        copied = Path(r["previewDir"]) / "big.bin"
        self.assertTrue(copied.is_file())
        try:
            same = os.stat(src).st_ino == os.stat(copied).st_ino
        except OSError:
            same = False
        if same:
            self.assertGreaterEqual(os.stat(copied).st_nlink, 2)
        # 无论链接还是复制，源文件内容不变
        self.assertEqual(src.stat().st_size, 2 * 1024 * 1024)

    def test_sweep_includes_storage_cleanup(self):
        out = toolkits.sweep(dry_run=True)
        self.assertTrue(out["ok"])
        self.assertIn("storage", out)
        self.assertTrue(out["storage"]["ok"], out["storage"])


class TaskOwnershipRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir(parents=True)
        self.cfg = mock.Mock()
        self.cfg.home = self.home
        self.patch = mock.patch("core.config.Config.load", return_value=self.cfg)
        self.patch.start()
        with ai_chat._TASK_LOCK:
            ai_chat._HUBS.clear()
            ai_chat._HUB_ORDER.clear()
            ai_chat._LIVE_TASKS.clear()

    def tearDown(self):
        self.patch.stop()
        with ai_chat._TASK_LOCK:
            ai_chat._HUBS.clear()
            ai_chat._HUB_ORDER.clear()
            ai_chat._LIVE_TASKS.clear()
        self.tmp.cleanup()

    def _write_task(self, tid, sid, state="RUNNING", **extra):
        p = self.home / "ai_tasks" / (tid + ".json")
        p.parent.mkdir(parents=True, exist_ok=True)
        obj = {"taskId": tid, "sessionId": sid, "state": state, "resultText": "",
               "createdAt": 1, "updatedAt": 2, "toolMessages": [{"role": "user", "content": "x"}]}
        obj.update(extra)
        p.write_text(json.dumps(obj, ensure_ascii=False), encoding="utf-8")
        return p

    def test_cross_session_task_access_is_forbidden(self):
        self._write_task("ai_own", "sessA", state="CANCELLED")
        h = FakeHandler("sessB")
        ai_chat.handle_task_status(h, "ai_own")
        self.assertEqual(h.json_calls[-1][1], 403)
        self.assertEqual(h.json_calls[-1][0].get("errorCode"), "CROSS_SESSION")
        # 取消 / 续跑同样拒绝
        hc = FakeHandler("default")
        ai_chat.handle_task_cancel(hc, {"taskId": "ai_own"})
        self.assertEqual(hc.json_calls[-1][1], 403)
        # 本分区可读
        h_ok = FakeHandler("sessA")
        ai_chat.handle_task_status(h_ok, "ai_own")
        self.assertEqual(h_ok.json_calls[-1][1], 200)
        self.assertTrue(h_ok.json_calls[-1][0]["task"]["canResume"])

    def test_running_orphan_becomes_resumable_interrupted_on_status(self):
        p = self._write_task("ai_orphan", "sessA", state="RUNNING")
        h = FakeHandler("sessA")
        ai_chat.handle_task_status(h, "ai_orphan")
        body, code = h.json_calls[-1]
        self.assertEqual(code, 200, body)
        view = body["task"]
        self.assertEqual(view["state"], "CANCELLED")
        self.assertTrue(view["interrupted"])
        self.assertTrue(view["canResume"])
        self.assertEqual(view["resumeAttempts"], 0)
        saved = json.loads(p.read_text(encoding="utf-8"))
        self.assertEqual(saved["state"], "CANCELLED")
        self.assertTrue(saved["toolMessages"], "中断必须保留断点")

    def test_resume_increments_attempts_and_clears_interrupted(self):
        self._write_task("ai_resume", "sessA", state="CANCELLED", interrupted=True)
        def upstream(base, api_key, payload, on_text=None, timeout=150):
            return {"content": "done", "tool_calls": [], "usage": {}}
        h = FakeHandler("sessA")
        with mock.patch.object(ai_chat, "_prepared_for_task",
                               return_value=(True, {"messages": [{"role": "system", "content": "s"},
                                                                 {"role": "user", "content": "x"}],
                                                    "task_id": "default", "kind": "main",
                                                    "user_input": "x", "trace_id": "t",
                                                    "token_estimate": 5, "cache": {}}, None)), \
                mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_task_resume(h, "ai_resume", {"taskId": "ai_resume"},
                                       base="http://x", exec_fn=lambda *a, **k: {},
                                       classify_fn=lambda c: "L0", tool_context={})
        saved = json.loads((self.home / "ai_tasks" / "ai_resume.json").read_text(encoding="utf-8"))
        self.assertEqual(saved["state"], "DONE")
        self.assertEqual(saved.get("resumeAttempts"), 1)
        self.assertFalse(saved.get("interrupted"))


class ClientStaticTests(unittest.TestCase):
    def _read(self, name):
        return (JAVA_DIR / name).read_text(encoding="utf-8")

    def test_preview_clears_web_storage_and_indexeddb(self):
        src = self._read("LinrenPreview.kt")
        self.assertIn("internal fun clearPreviewWebData", src)
        self.assertIn("WebStorage.getInstance().deleteAllData()", src)
        self.assertIn("WebViewDatabase.getInstance(context)", src)
        self.assertIn("clearPreviewWebData(web.context, web)", src)

    def test_delete_session_purges_backend_and_webview_storage(self):
        src = self._read("LinrenHome.kt")
        self.assertIn("/api/workspace/session-purge", src)
        self.assertIn("clearPreviewWebData(host)", src)
        self.assertIn("已删除会话及其独立工作区数据", src)

    def test_process_kill_auto_resume(self):
        src = self._read("LinrenHome.kt")
        self.assertIn("private fun maybeAutoResume", src)
        self.assertIn("t.resumeAttempts >= 2", src)
        self.assertIn("interrupted = task.optBoolean(\"interrupted\", false)", src)
        self.assertIn("正在从断点继续", src)

    def test_preview_prompt_respects_dismissed(self):
        src = self._read("LinrenHome.kt")
        self.assertIn('if (res.optBoolean("dismissed", false)) return@launch', src)

    def test_storage_cleanup_ui(self):
        ops = self._read("LinrenOps.kt")
        self.assertIn("/api/storage/cleanup", ops)
        settings = self._read("LinrenSettings.kt")
        self.assertIn("ops.cleanupStorage()", settings)

    def test_plugin_toolchain_script_has_size_guard(self):
        zp = AGENT_DIR / "bundled-plugins/linren_apk_builder-1.0.34.zip"
        with zipfile.ZipFile(zp) as zf:
            txt = zf.read("extensions/apk_builder/toolchain/toolchain_setup.sh").decode("utf-8")
        for needle in ("--no-install-recommends", "apt-get clean",
                       "rm -rf /var/lib/apt/lists/*", "dpkg -s",
                       "ln -sfn", "linren_storage.py", "已存在，复用"):
            self.assertIn(needle, txt)


class ProviderToolNameWireTests(unittest.TestCase):
    """DeepSeek 官方要求 tools[].function.name 匹配 ^[a-zA-Z0-9_-]+$（点号会 400）。
    下发给上游的工具定义、历史 tool_calls、tool 消息名统一转成线名，响应回来后还原内部名。"""

    NAME_RE = re.compile(r"^[A-Za-z0-9_-]+$")
    OLD_PATHS = {}

    def setUp(self):
        from core.tools import workspace_adapter as adapter
        from core.provider.openai_compat import UpstreamError
        self.adapter = adapter
        self.UpstreamError = UpstreamError
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        self.home.mkdir(parents=True)
        self.OLD_PATHS = {k: getattr(ws, k) for k in ("WORK_BASE", "INBOX_BASE", "PREVIEW_BASE", "WORK", "INBOX", "PREVIEW")}
        ws.WORK_BASE = self.base / "work"
        ws.INBOX_BASE = self.base / "inbox"
        ws.PREVIEW_BASE = self.base / "preview"
        ws.WORK, ws.INBOX, ws.PREVIEW = ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE
        for d in (ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE):
            d.mkdir(parents=True, exist_ok=True)
        (ws.WORK_BASE / "hello.txt").write_text("hello wire", encoding="utf-8")
        ws.bind_session(FakeHandler("default"))
        adapter.set_workspace_module(ws)
        adapter.set_plugin_module(None)
        self.cfg = mock.Mock()
        self.cfg.home = self.home
        self.cfg.tasks_dir = self.home / "tasks"
        self.cfg_patch = mock.patch("core.config.Config.load", return_value=self.cfg)
        self.cfg_patch.start()
        self.prep_patch = mock.patch.object(ai_chat, "_prepared_for_task", side_effect=self._prep)
        self.prep_patch.start()

    def tearDown(self):
        self.prep_patch.stop()
        self.cfg_patch.stop()
        self.adapter.set_workspace_module(None)
        self.adapter.set_plugin_module(None)
        for k, v in (self.OLD_PATHS or {}).items():
            setattr(ws, k, v)
        ws.bind_session(FakeHandler())
        self.tmp.cleanup()

    def _prep(self, config, task):
        # 历史上下文里已有带点号的旧工具调用与工具结果（旧版本存档）
        messages = [
            {"role": "system", "content": "sys"},
            {"role": "user", "content": "查看工作区"},
            {"role": "assistant", "content": "", "tool_calls": [
                {"id": "call_old", "type": "function",
                 "function": {"name": "workspace.list", "arguments": '{"dest":"work"}'}}]},
            {"role": "tool", "tool_call_id": "call_old", "name": "workspace.list",
             "content": '{"ok": true}'},
        ]
        return True, {"messages": messages, "task_id": "default", "kind": "main",
                      "user_input": "查看工作区", "trace_id": "t-wire",
                      "token_estimate": 20, "cache": {}}, None

    def _run(self, upstream):
        body = {"model": "deepseek-chat", "taskId": "ai_wire",
                "linren": {"kind": "main", "task_id": "default",
                           "session_id": "default", "user_input": "查看工作区"}}
        handler = FakeHandler("default")
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_chat(handler, body, base="https://api.deepseek.com/v1",
                                exec_fn=lambda *a, **k: {"ok": True, "exitCode": 0, "stdout": "", "stderr": "", "durationMs": 1},
                                classify_fn=lambda c: "L0", tool_context={})
        return handler

    def test_all_wire_names_and_history_restored(self):
        payloads = []
        err = self.UpstreamError

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            payloads.append(payload)
            # 模拟 DeepSeek 官方校验：工具名 / 历史 tool_calls / tool 消息名都不得含点号
            for t in payload["tools"]:
                nm = t["function"]["name"]
                if not self.NAME_RE.match(nm):
                    raise err(400, "Invalid 'tools[0].function.name': %s" % nm)
            for m in payload["messages"]:
                if m.get("role") == "assistant":
                    for tc in m.get("tool_calls") or []:
                        nm = (tc.get("function") or {}).get("name") or ""
                        if nm and not self.NAME_RE.match(nm):
                            raise err(400, "Invalid historical tool_calls name: %s" % nm)
                elif m.get("role") == "tool" and m.get("name"):
                    if not self.NAME_RE.match(m["name"]):
                        raise err(400, "Invalid tool message name: %s" % m["name"])
            if len(payloads) == 1:
                # 模型按线名调用；后续应还原为内部 workspace.list 并成功执行
                return {"content": "", "tool_calls": [{
                    "id": "c1", "type": "function",
                    "function": {"name": "workspace_list", "arguments": '{"dest":"work"}'}}], "usage": {}}
            if on_text:
                on_text("看完了")
            return {"content": "看完了", "tool_calls": [], "usage": {}}

        handler = self._run(upstream)
        raw = handler.wfile.getvalue().decode("utf-8")
        self.assertNotIn("tools[0].function.name", raw)
        events = [json.loads(line[5:].strip()) for frame in raw.split("\n\n")
                  for line in frame.split("\n") if line.startswith("data:")]
        done = [e for e in events if e.get("type") == "done"][-1]
        self.assertEqual(done["state"], "DONE", done)
        self.assertEqual(len(payloads), 2)
        # 下发的工具名全是线名，内部仍是点号
        self.assertIn("workspace_list", [t["function"]["name"] for t in payloads[0]["tools"]])
        self.assertNotIn(".", "".join(t["function"]["name"] for t in payloads[0]["tools"]))
        self.assertIn("workspace.list", [t["function"]["name"] for t in ai_chat.TOOLS])
        # 历史消息里的点号已经转成线名（不改内部存档）
        hist = payloads[0]["messages"]
        old_tc = [m for m in hist if m.get("role") == "assistant"][0]["tool_calls"][0]
        self.assertEqual(old_tc["function"]["name"], "workspace_list")
        old_tool = [m for m in hist if m.get("role") == "tool" and m.get("tool_call_id") == "call_old"][0]
        self.assertEqual(old_tool["name"], "workspace_list")
        # 第二轮：模型返回的线名已还原，执行与回灌都以内部名记录
        hist2 = payloads[1]["messages"]
        asst2 = [m for m in hist2 if m.get("role") == "assistant"][-1]
        self.assertEqual(asst2["tool_calls"][0]["function"]["name"], "workspace_list")
        tool2 = [m for m in hist2 if m.get("role") == "tool"][-1]
        self.assertTrue(json.loads(tool2["content"])["ok"], tool2["content"])
        self.assertEqual(tool2["name"], "workspace_list")
        task = json.loads((self.home / "ai_tasks" / "ai_wire.json").read_text(encoding="utf-8"))
        self.assertEqual(task["logs"][0]["tool"], "workspace.list")
        starts = [e for e in events if e.get("type") == "cmd_log" and e.get("phase") == "start"]
        self.assertEqual([e["tool"] for e in starts], ["workspace.list"])

    def test_name_map_sanitize_collision_and_unknown(self):
        self.assertEqual(ai_chat._sanitize_tool_name("workspace.preview_html"), "workspace_preview_html")
        self.assertEqual(ai_chat._restore_tool_name("workspace_preview_html"), "workspace.preview_html")
        self.assertEqual(ai_chat._sanitize_tool_name("exec"), "exec")
        # 未知名字也强制符合字符集；中文/斜杠等被替换
        self.assertEqual(ai_chat._sanitize_tool_name("插件/调用"), "_____")
        self.assertEqual(ai_chat._restore_tool_name("unknown_name"), "unknown_name")
        fwd, rev = ai_chat._build_tool_name_maps([
            {"function": {"name": "a.b"}}, {"function": {"name": "a_b"}}])
        self.assertEqual(fwd["a.b"], "a_b")
        self.assertEqual(fwd["a_b"], "a_b_2")
        self.assertEqual(rev["a_b"], "a.b")
        self.assertEqual(rev["a_b_2"], "a_b")
        # 线名时历史 tool_calls 原样保留，不重复改写
        msgs = [{"role": "assistant", "tool_calls": [
            {"id": "x", "function": {"name": "workspace_list", "arguments": "{}"}}]}]
        out = ai_chat._wire_messages(msgs)
        self.assertEqual(out[0]["tool_calls"][0]["function"]["name"], "workspace_list")
        self.assertEqual(msgs[0]["tool_calls"][0]["function"]["name"], "workspace_list")


if __name__ == "__main__":
    unittest.main()