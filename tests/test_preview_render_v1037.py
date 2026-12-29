"""v1.0.37 预览整页空白（DOM 正常但没画出来）回归测试。

真机症状：计算器预览页整块只有背景色，看不到任何按钮/文字；
但 device/layout 探测都报 ok（inner=360x655、doc=360x655、按键均在视口内），
AI 于是认为代码正确。两类缺口：
  1) 预览 WebView 的画面与 DOM 是两回事：首帧未绘制 / 多次进入残留实例时，
     DOM 布局正常但屏幕像素只有背景色，纯 JS 探测发现不了；
  2) 探针只检查几何（溢出/重叠/点击区），不检查"页面是否真的有空内容"。

本轮：
  * 原生侧 PixelCopy 抓 WebView 真实像素，整块只有背景色 → 先强制重排重绘、
    再整页 reload 一次自愈，仍空白才上报 layout/blank-screen（verdict=layout_issue）；
  * Page loadUrl 推迟到视图尺寸就绪；退出预览销毁 WebView（onRelease）；
  * 探针补内容可见性（text/visible/offscreen）与 blank-page / all-offscreen 判定。
"""
import importlib.util
import sys
import tempfile
import unittest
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


ws = _load("linren_workspace_render_test", AGENT_DIR / "linren_workspace.py")
ai_chat = _load("linren_ai_chat_render_test", AGENT_DIR / "linren_ai_chat.py")
from core.tools import workspace_adapter as adapter  # noqa: E402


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
        ws._BOUND_SID = "default"
        adapter.set_workspace_module(ws)

    def tearDown(self):
        adapter.set_workspace_module(None)
        self.tmp.cleanup()

    def _make_preview(self):
        r = ws.prepare_html_preview(content="<html><body><button>0</button></body></html>", dest="work")
        self.assertTrue(r["ok"], r)
        return Path(r["previewDir"]).name


class BlankScreenVerdictTests(_Base):
    def test_blank_screen_layout_error_is_layout_issue(self):
        d = self._make_preview()
        r = ws.record_preview_test(d, [
            {"type": "lifecycle", "message": "页面加载完成"},
            {"type": "device", "data": {"inner": "360x655", "doc": "360x655", "dpr": 3.5,
                                        "screen": "361x801", "ua": "Android WebView",
                                        "text": 128, "visible": 22, "offscreen": 0}},
            {"type": "layout", "status": "ok", "message": "布局探测通过：视口 360x655"},
            {"type": "layout", "name": "blank-screen", "status": "error", "source": "pixel",
             "message": "WebView 实际画面为空白：页面 DOM 有 128 字，但屏幕像素只有背景色（未绘制）"},
        ])
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["verdict"], "layout_issue")
        issues = {i["name"]: i for i in r["layoutIssues"]}
        self.assertIn("blank-screen", issues)
        self.assertEqual(issues["blank-screen"]["status"], "error")
        # 新增的可见性计数要保留在 device 里，供 AI 判断"页面本该有内容"
        self.assertEqual(r["device"]["text"], 128)
        self.assertEqual(r["device"]["visible"], 22)
        self.assertEqual(r["counts"]["layoutIssues"], 1)

    def test_blank_page_and_all_offscreen_are_errors(self):
        d = self._make_preview()
        r = ws.record_preview_test(d, [
            {"type": "layout", "name": "blank-page", "status": "error",
             "message": "页面没有任何可见内容（DOM 为空或全部不可见）", "source": "probe"},
            {"type": "layout", "name": "all-offscreen", "status": "error",
             "message": "所有可见元素都在视口之外: 5/5", "source": "probe"},
        ])
        self.assertEqual(r["verdict"], "layout_issue")
        names = {i["name"] for i in r["layoutIssues"]}
        self.assertEqual(names, {"blank-page", "all-offscreen"})

    def test_blank_screen_reaches_preview_report_tool_and_feedback(self):
        d = self._make_preview()
        ws.record_preview_test(d, [
            {"type": "device", "data": {"inner": "360x655", "doc": "360x655", "dpr": 3.5}},
            {"type": "layout", "name": "blank-screen", "status": "error", "source": "pixel",
             "message": "WebView 实际画面为空白：页面 DOM 有 128 字，但屏幕像素只有背景色（未绘制）"},
        ])
        r = adapter.dispatch("workspace.preview_report", {"dir": d}, {"session_id": "default"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["data"]["verdict"], "layout_issue")
        self.assertTrue(any(i["name"] == "blank-screen" for i in r["data"]["layoutIssues"]))

        note = ai_chat._preview_feedback_note("default")
        self.assertIsNotNone(note)
        self.assertIn("blank-screen", note)
        self.assertIn("只有背景色", note)


class NativeRenderGuardTests(unittest.TestCase):
    def _read(self, rel):
        return (ROOT / rel).read_text(encoding="utf-8")

    def test_pixel_audit_and_self_heal(self):
        src = self._read("app/src/main/java/com/linren/terminal/LinrenPreview.kt")
        for token in ("PixelCopy.request", "contentPixelRatio", "auditRendered",
                      "blank-screen", '"pixel"', "web.requestLayout()", "web.invalidate()",
                      "web.reload()", "auditState", "View.LAYER_TYPE_SOFTWARE"):
            self.assertIn(token, src, token)
        # 整块只有背景色才判空白：量化取主色 + 占比阈值
        self.assertIn("1f - maxCount.toFloat() / total", src)
        self.assertIn("< 0.004f", src)
        # DOM 字数确认，避免给本来就是空页的误报 blank-screen
        self.assertIn("innerText", src)
        self.assertIn("len >= 4", src)

    def test_load_after_size_ready_and_destroy_on_release(self):
        src = self._read("app/src/main/java/com/linren/terminal/LinrenPreview.kt")
        for token in ("addOnLayoutChangeListener", "fun startLoad()", "post { startLoad() }",
                      "web.destroy()", "onRelease = { web ->", "web.parent as? ViewGroup"):
            self.assertIn(token, src, token)
        # 不能在 0x0 尺寸上直接 loadUrl
        self.assertNotIn("bridge.webRef = this\n                                loadUrl(target.url)", src)

    def test_probe_reports_visible_content(self):
        src = self._read("app/src/main/java/com/linren/terminal/LinrenPreview.kt")
        for token in ("bodyText", "visibleNodes", "offscreenNodes", "blank-page",
                      "all-offscreen", "data.text = bodyText.length",
                      "data.visible = visibleNodes", "data.offscreen = offscreenNodes"):
            self.assertIn(token, src, token)
        self.assertIn("body *", src)

    def test_version_bumped_to_53(self):
        assets = self._read("app/src/main/java/com/linren/terminal/LinuxAssets.kt")
        self.assertIn("1.1.0-native-rt23", assets)
        gradle = self._read("app/build.gradle.kts")
        self.assertIn("versionCode = 67", gradle)


if __name__ == "__main__":
    unittest.main()
