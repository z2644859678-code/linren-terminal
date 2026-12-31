"""v1.0.34 预览入口与权限桥回归测试。

覆盖（本轮真机问题）：
  * AI 给的 /api/workspace/preview-file 链接此前没有路由（404）→ 现在 inline 返回 HTML 并注入
    <base href="/api/preview/<dir>/">，相对资源可加载；
  * /api/preview/<dir>/<path> 静态预览路由 + 预览目录会话隔离查找；
  * combine 返回 previewUrl / permissions（linren.json 声明 + 页面代码自动识别）；
  * ZIP 嵌套入口识别与解压穿越拒绝；
  * 原生：产物卡「预览」按钮、工作区「预览」按钮、预览全屏 WebView、LinRenHost 权限桥、Manifest 权限；
  * 提示词：ZIP 导入先分析再让用户二选一；预览按钮入口说明。
"""
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "app/src/main/assets/linren/agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ws = _load("linren_workspace_preview_test", AGENT_DIR / "linren_workspace.py")
from core.context import prompts  # noqa: E402


class _Headers(dict):
    def get(self, key, default=None):
        for k, v in self.items():
            if k.lower() == str(key).lower():
                return v
        return default


class FakePreviewHandler:
    def __init__(self, authorized=True):
        self.headers = _Headers({})
        self.authorized = authorized
        self.command = "GET"
        self.wfile = io.BytesIO()
        self.status = None
        self.sent_headers = []
        self.json_calls = []

    def _authorized(self, body=None):
        return self.authorized

    def _cors(self):
        pass

    def _json(self, obj, code=200):
        self.json_calls.append((obj, code))

    def send_response(self, code):
        self.status = code

    def send_header(self, k, v):
        self.sent_headers.append((k, v))

    def end_headers(self):
        pass

    def header(self, name):
        for k, v in self.sent_headers:
            if k.lower() == name.lower():
                return v
        return ""


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        ws.WORK_BASE = self.base / "work"
        ws.INBOX_BASE = self.base / "inbox"
        ws.PREVIEW_BASE = self.base / "preview"
        ws.WORK, ws.INBOX, ws.PREVIEW = ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE
        for d in (ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE):
            d.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self.tmp.cleanup()


class PreviewFileRouteTests(_Base):
    def test_preview_file_route_returns_inline_html_with_base(self):
        (ws.WORK / "site.html").write_text(
            "<html><head><title>t</title></head><body><script src='app.js'></script></body></html>",
            encoding="utf-8")
        prepared = ws.prepare_html_preview(rel="site.html", dest="work")
        self.assertTrue(prepared["ok"], prepared)
        dir_name = Path(prepared["previewDir"]).name

        h = FakePreviewHandler()
        handled = ws.dispatch(h, "GET", "/api/workspace/preview-file",
                              {"dir": [dir_name], "file": ["index.html"]}, {})
        self.assertTrue(handled)
        self.assertEqual(h.status, 200)
        self.assertIn("text/html", h.header("Content-Type"))
        self.assertNotIn("attachment", h.header("Content-Disposition"))
        body = h.wfile.getvalue().decode("utf-8")
        self.assertIn('<base href="/api/preview/%s/">' % dir_name, body)
        self.assertIn("app.js", body)

    def test_preview_file_route_rejects_missing_and_traversal(self):
        h = FakePreviewHandler()
        ws.dispatch(h, "GET", "/api/workspace/preview-file",
                    {"dir": ["not-exist"], "file": ["index.html"]}, {})
        self.assertTrue(h.json_calls)
        self.assertEqual(h.json_calls[-1][1], 404)

        prepared = ws.prepare_html_preview(content="<h1>x</h1>", dest="work")
        dir_name = Path(prepared["previewDir"]).name
        h2 = FakePreviewHandler()
        ws.dispatch(h2, "GET", "/api/workspace/preview-file",
                    {"dir": [dir_name], "file": ["../../etc/passwd"]}, {})
        self.assertEqual(h2.json_calls[-1][1], 404)

    def test_preview_static_serves_assets_with_content_type(self):
        (ws.WORK / "page.html").write_text(
            "<!doctype html><html><head><link rel='stylesheet' href='src/app.css'></head>"
            "<body><div id='app'></div><script src='src/app.js'></script></body></html>",
            encoding="utf-8")
        zpath = ws.WORK / "bundle.zip"
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.writestr("src/app.js", "window.__OK=1;")
            zf.writestr("src/app.css", "body{background:#000}")
        res = ws.combine_zip_html("bundle.zip", "page.html", "work")
        self.assertTrue(res["ok"], res)
        self.assertTrue(res["previewUrl"].startswith("/api/workspace/preview-file?dir="))
        dir_name = Path(res["previewDir"]).name

        # 模拟 WebView 直接加载 /api/preview/<dir>/<path>（不经过会话绑定）
        ws.PREVIEW = ws.PREVIEW_BASE
        h = FakePreviewHandler()
        ws.serve_preview_file(h, dir_name, "src/app.js")
        self.assertEqual(h.status, 200)
        self.assertIn("application/javascript", h.header("Content-Type"))
        self.assertEqual(h.wfile.getvalue().decode("utf-8"), "window.__OK=1;")

        h2 = FakePreviewHandler()
        ws.serve_preview_file(h2, dir_name, "../../secret")
        self.assertEqual(h2.json_calls[-1][1], 404)

    def test_preview_dir_resolves_by_partition_prefix_only(self):
        ws.bind_session(type("H", (), {"headers": {"X-Linren-Session": "sessA"}})())
        ws.WORK.mkdir(parents=True, exist_ok=True)
        (ws.WORK / "s.html").write_text("<h1>session</h1>", encoding="utf-8")
        prepared = ws.prepare_html_preview(rel="s.html", dest="work")
        self.assertTrue(prepared["ok"], prepared)
        dir_name = Path(prepared["previewDir"]).name
        self.assertIn("sessions", prepared["previewDir"])
        self.assertTrue(dir_name.startswith("sessA~"), dir_name)

        # WebView 静态路由（不带会话头）：按目录名里的分区前缀精确解析到 sessA 自己的预览目录
        ws.WORK, ws.INBOX, ws.PREVIEW = ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE
        ws._BOUND_SID = "default"
        h = FakePreviewHandler()
        ws.serve_preview_file(h, dir_name, "index.html", allow_any_partition=True)
        self.assertEqual(h.status, 200)
        self.assertIn("session", h.wfile.getvalue().decode("utf-8"))

        # 工作区 API（未授权跨分区）：default 绑定下不允许读 sessA 的预览目录
        h2 = FakePreviewHandler()
        ws.serve_preview_file(h2, dir_name, "index.html")
        self.assertEqual(h2.json_calls[-1][1], 404)


class CombineAndPermissionsTests(_Base):
    def test_combine_detects_declared_and_auto_permissions(self):
        (ws.WORK / "app.html").write_text(
            "<html><body><script>navigator.geolocation.getCurrentPosition(()=>{});</script></body></html>",
            encoding="utf-8")
        with zipfile.ZipFile(ws.WORK / "pkg.zip", "w") as zf:
            zf.writestr("linren.json", json.dumps({"permissions": ["camera", "notifications"]}))
            zf.writestr("main.js", "navigator.mediaDevices.getUserMedia({audio:true});")
        res = ws.combine_zip_html("pkg.zip", "app.html", "work")
        self.assertTrue(res["ok"], res)
        perms = set(res["permissions"])
        self.assertIn("camera", perms)
        self.assertIn("notifications", perms)
        self.assertIn("microphone", perms)
        self.assertIn("location", perms)
        self.assertTrue(res["previewUrl"].endswith("file=index.html"))
        meta = json.loads((Path(res["previewDir"]) / ".linren-permissions.json").read_text(encoding="utf-8"))
        self.assertEqual(set(meta["permissions"]), perms)

    def test_prepare_html_preview_reports_detected_permissions(self):
        res = ws.prepare_html_preview(
            content="<html><body><script>navigator.clipboard.readText()</script></body></html>",
            dest="work")
        self.assertTrue(res["ok"])
        self.assertIn("clipboard", res["permissions"])
        self.assertTrue(res["previewUrl"].startswith("/api/workspace/preview-file?dir="))

    def test_nested_entry_pick_and_zip_slip_blocked(self):
        out = self.base / "nested"
        (out / "site" / "sub").mkdir(parents=True)
        (out / "site" / "index.html").write_text("nested", encoding="utf-8")
        self.assertEqual(ws._pick_entry(out), "site/index.html")

        zpath = self.base / "evil.zip"
        with zipfile.ZipFile(zpath, "w") as zf:
            zf.writestr("../escape.txt", "bad")
            zf.writestr("ok.txt", "good")
        res = ws.combine_zip_html(str(zpath), "app.html", "work")
        # app.html 不存在时返回错误，不崩溃
        self.assertFalse(res["ok"])
        dest_dir = self.base / "unzipped"
        dest_dir.mkdir()
        with zipfile.ZipFile(zpath, "r") as zf:
            ws._extract_zip_safe(zf, dest_dir)
        self.assertFalse((self.base / "escape.txt").exists())
        self.assertEqual((dest_dir / "ok.txt").read_text(encoding="utf-8"), "good")


class PreviewProtocolSourceTests(unittest.TestCase):
    def test_agent_registers_preview_static_route(self):
        src = (AGENT_DIR / "linren-agent.py").read_text(encoding="utf-8")
        self.assertIn('path.startswith("/api/preview/")', src)
        self.assertIn("serve_preview_file", src)

    def test_workspace_registers_preview_file_route(self):
        src = (AGENT_DIR / "linren_workspace.py").read_text(encoding="utf-8")
        self.assertIn('path == "/api/workspace/preview-file" and method == "GET"', src)

    def test_prompts_cover_zip_choice_and_permission_bridge(self):
        sp = prompts.SYSTEM_PROMPT
        self.assertIn("导入 ZIP 的流程", sp)
        self.assertIn("ask_user", sp)
        self.assertIn("封装测试", sp)
        self.assertIn("LinRenHost", sp)
        self.assertIn("linren.json", sp)
        self.assertIn("预览", sp)
        self.assertIn("LinRenHost", prompts.CAPABILITY_TABLE)


class NativePreviewWiringTests(unittest.TestCase):
    def _read(self, rel):
        return (ROOT / rel).read_text(encoding="utf-8")

    def test_artifact_card_has_preview_button_and_opener(self):
        ui = self._read("app/src/main/java/com/linren/terminal/LinrenChatUi.kt")
        self.assertIn("LocalPreviewOpener", ui)
        self.assertIn('Text("预览")', ui)
        self.assertIn("openPreview(rel, dest)", ui)
        self.assertIn('previewable = lower.endsWith(".html")', ui)

    def test_workspace_list_and_file_page_have_preview_entry(self):
        ws_kt = self._read("app/src/main/java/com/linren/terminal/LinrenWorkspace.kt")
        self.assertIn('Text("预览"', ws_kt)
        self.assertIn('MiniButton("预览")', ws_kt)
        self.assertIn("home.openPreview(f.path, \"work\")", ws_kt)
        self.assertIn("fun isHtmlName", ws_kt)

    def test_preview_overlay_uses_webview_and_permission_bridge(self):
        pv = self._read("app/src/main/java/com/linren/terminal/LinrenPreview.kt")
        self.assertIn("addJavascriptInterface(bridge, \"LinRenHost\")", pv)
        self.assertIn("__linrenHostResult", pv)
        self.assertIn("onPermissionRequest", pv)
        self.assertIn("RequestPermission()", pv)
        self.assertIn("PreviewOverlay", pv)
        home = self._read("app/src/main/java/com/linren/terminal/LinrenHome.kt")
        self.assertIn("var preview by mutableStateOf<PreviewTarget?>(null)", home)
        self.assertIn("fun openPreview(rel: String, dest: String = \"work\")", home)
        self.assertIn('"/api/preview/"', home)
        self.assertIn("PreviewOverlay(target = target", home)

    def test_manifest_declares_runtime_permissions_for_preview(self):
        manifest = self._read("app/src/main/AndroidManifest.xml")
        for perm in ("CAMERA", "RECORD_AUDIO", "ACCESS_FINE_LOCATION", "POST_NOTIFICATIONS"):
            self.assertIn("android.permission." + perm, manifest)

    def test_version_bumped(self):
        assets = self._read("app/src/main/java/com/linren/terminal/LinuxAssets.kt")
        self.assertIn("1.1.0-native-rt23", assets)
        gradle = self._read("app/build.gradle.kts")
        self.assertIn("versionCode = 80", gradle)


if __name__ == "__main__":
    unittest.main()
