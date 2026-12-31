"""v1.0.36 真机页面错位根因回归测试。

真机症状：AI 生成的计算器 HTML 在预览里按键错位/被裁切、下方大片空白；
但 preview_report 只有「页面加载完成」，verdict=ok，AI 据此说代码是对的。
根因（两个缺口）：
  1) 给 AI 的环境表只有 guest Linux，没有宿主手机屏幕参数；
  2) 预览测试只抓 JS 异常/权限，不检查视口、溢出、重叠、点击区域。
本轮补齐：宿主屏幕参数随对话下发；预览页回传 device/layout 探测；
verdict=layout_issue 时自动交回 AI 修复；AI 反馈自带视口与布局问题。
"""
import importlib.util
import io
import json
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


ws = _load("linren_workspace_visual_test", AGENT_DIR / "linren_workspace.py")
ai_chat = _load("linren_ai_chat_visual_test", AGENT_DIR / "linren_ai_chat.py")
from core.tools import workspace_adapter as adapter  # noqa: E402
from core.context import prompts  # noqa: E402


class _Headers(dict):
    def get(self, key, default=None):
        for k, v in self.items():
            if k.lower() == str(key).lower():
                return v
        return default


class FakeHandler:
    def __init__(self, authorized=True):
        self.headers = _Headers({})
        self.authorized = authorized
        self.wfile = io.BytesIO()
        self.json_calls = []

    def _authorized(self, body=None):
        return self.authorized

    def _json(self, obj, code=200):
        self.json_calls.append((obj, code))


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


class LayoutVerdictTests(_Base):
    def test_device_and_layout_error_make_layout_issue(self):
        d = self._make_preview()
        r = ws.record_preview_test(d, [
            {"type": "device", "data": {"inner": "412x800", "doc": "980x800",
                                        "dpr": 2.6, "screen": "1080x2400",
                                        "ua": "Mozilla/5.0 (Linux; Android 16)"}},
            {"type": "layout", "name": "viewport-cut", "status": "error",
             "message": "控件超出视口: = @360,900 80x80", "source": "probe"},
            {"type": "layout", "name": "overflow-y", "status": "warn",
             "message": "内容高度 900px 超出视口 800px", "source": "probe"},
        ])
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["verdict"], "layout_issue")
        self.assertEqual(r["device"]["inner"], "412x800")
        names = {i["name"] for i in r["layoutIssues"]}
        self.assertIn("viewport-cut", names)
        self.assertIn("overflow-y", names)
        self.assertEqual(r["counts"]["layoutIssues"], 2)

        rep = ws.preview_test_report(d, "default")
        self.assertEqual(rep["verdict"], "layout_issue")
        self.assertEqual(rep["device"]["dpr"], 2.6)

    def test_warn_only_stays_ok(self):
        d = self._make_preview()
        r = ws.record_preview_test(d, [
            {"type": "layout", "name": "overflow-y", "status": "warn",
             "message": "内容高度 900px 超出视口 800px"},
            {"type": "lifecycle", "message": "页面加载完成"},
        ])
        self.assertEqual(r["verdict"], "ok")
        self.assertEqual(len(r["layoutIssues"]), 1)

    def test_layout_ok_event_not_counted_as_issue(self):
        d = self._make_preview()
        r = ws.record_preview_test(d, [
            {"type": "layout", "status": "ok", "message": "布局探测通过：视口 412x800"},
        ])
        self.assertEqual(r["verdict"], "ok")
        self.assertEqual(r["counts"]["layoutIssues"], 0)

    def test_layout_events_survive_post_route_and_tool(self):
        d = self._make_preview()
        h = FakeHandler()
        ws.dispatch(h, "POST", "/api/workspace/preview-report", {}, {
            "dir": d,
            "events": [
                {"type": "device", "data": {"inner": "392x760", "dpr": 3.0}},
                {"type": "layout", "name": "overlap", "status": "error",
                 "message": "控件重叠: 0 / =", "source": "probe"},
            ],
        })
        self.assertTrue(h.json_calls[-1][0]["ok"], h.json_calls[-1])

        r = adapter.dispatch("workspace.preview_report", {"dir": d}, {"session_id": "default"})
        self.assertTrue(r["ok"], r)
        data = r["data"]
        self.assertEqual(data["verdict"], "layout_issue")
        self.assertEqual(data["device"]["inner"], "392x760")
        self.assertTrue(any(i["name"] == "overlap" for i in data["layoutIssues"]))

    def test_feedback_note_carries_viewport_and_layout_problem(self):
        d = self._make_preview()
        ws.record_preview_test(d, [
            {"type": "device", "data": {"inner": "412x800", "doc": "980x800", "dpr": 2.6,
                                        "screen": "1080x2400", "ua": "Android WebView"}},
            {"type": "layout", "name": "tap-target", "status": "error",
             "message": "点击区域过小: C 24x24px (<40px)"},
        ])
        note = ai_chat._preview_feedback_note("default")
        self.assertIsNotNone(note)
        self.assertIn("tap-target", note)
        self.assertIn("24x24px", note)
        self.assertIn("inner=412x800", note)
        self.assertIn("文档=980x800", note)
        self.assertIn("不等于画对了", note)
        self.assertIn("不能说代码正确", note)


class HostEnvInjectionTests(_Base):
    """v1.0.39：手机信息不再每轮强制塞给 AI，改为 device.info 按需调用。"""

    def test_no_per_round_host_env_injection(self):
        src = (AGENT_DIR / "linren_ai_chat.py").read_text(encoding="utf-8")
        self.assertNotIn("_inject_host_env(messages, task)", src)
        self.assertNotIn("def _inject_host_env", src)

    def test_device_info_tool_returns_screen_params(self):
        res = adapter.dispatch("device.info", {}, {
            "host_screen": {"widthDp": 412, "heightDp": 800, "densityDpi": 420,
                            "androidSdk": 36, "kind": "android-webview"},
        })
        self.assertTrue(res["ok"], res)
        data = res["data"]
        self.assertEqual(data["widthDp"], 412)
        self.assertEqual(data["heightDp"], 800)
        self.assertEqual(data["densityDpi"], 420)
        self.assertEqual(data["androidSdk"], 36)
        self.assertIn("40px", data["viewportNote"])
        self.assertIn("100vh", data["viewportNote"])
        self.assertTrue(data["viewportNote"].startswith("页面运行在 LinRen 应用内 WebView"))

    def test_device_info_missing_returns_unavailable(self):
        res = adapter.dispatch("device.info", {}, {})
        self.assertFalse(res["ok"])
        self.assertEqual(res["error"]["code"], "unavailable")

    def test_device_info_in_catalog_and_tools(self):
        self.assertIn("device.info", adapter.TOOL_NAMES)
        self.assertEqual(adapter.TOOL_RISK["device.info"], "L0")
        from linren_ai_chat import TOOLS  # noqa: E402
        names = {t.get("function", {}).get("name") for t in TOOLS}
        self.assertIn("device.info", names)
        self.assertNotIn("host_env", names)
        self.assertIn("device.info", prompts.SYSTEM_PROMPT)
        self.assertIn("device.info", prompts.CAPABILITY_TABLE)

    def test_chat_request_and_prompt_carry_host_env(self):
        chat = (AGENT_DIR / "linren_ai_chat.py").read_text(encoding="utf-8")
        self.assertIn('task["hostScreen"]', chat)
        self.assertIn('cb["linren"]["host_screen"]', chat)
        self.assertIn('ctx.setdefault("host_screen"', chat)
        sp = prompts.SYSTEM_PROMPT
        self.assertIn("device.info", sp)
        self.assertIn("layoutIssues", sp)
        self.assertIn("40px", sp)


class NativeVisualProbeTests(unittest.TestCase):
    def _read(self, rel):
        return (ROOT / rel).read_text(encoding="utf-8")

    def test_preview_probe_layout_and_device(self):
        src = self._read("app/src/main/java/com/linren/terminal/LinrenPreview.kt")
        for token in ("probeLayout", "setTimeout(probeLayout", "rep('device'", "rep('layout'",
                      "getBoundingClientRect", "overflow-x", "viewport-cut", "tap-target",
                      "overlap", "window.innerWidth", "visualViewport",
                      "settings.useWideViewPort = true", "settings.loadWithOverviewMode = true"):
            self.assertIn(token, src, token)
        self.assertIn('"device", "layout"', src)
        self.assertIn('put("data", data)', src)

    def test_host_screen_sent_from_native(self):
        cfg = self._read("app/src/main/java/com/linren/terminal/LinrenConfig.kt")
        for token in ("screenWidthDp", "screenHeightDp", "densityDpi", "androidSdk"):
            self.assertIn(token, cfg, token)
        backend = self._read("app/src/main/java/com/linren/terminal/LinrenChatBackend.kt")
        self.assertIn('put("host_screen"', backend)
        self.assertIn("cfg.screenWidthDp", backend)
        home = self._read("app/src/main/java/com/linren/terminal/LinrenHome.kt")
        self.assertIn("host.resources.configuration.screenWidthDp", home)
        self.assertIn('verdict != "layout_issue"', home)

    def test_version_bumped(self):
        assets = self._read("app/src/main/java/com/linren/terminal/LinuxAssets.kt")
        self.assertIn("1.1.0-native-rt23", assets)
        gradle = self._read("app/build.gradle.kts")
        self.assertIn("versionCode = 80", gradle)


if __name__ == "__main__":
    unittest.main()
