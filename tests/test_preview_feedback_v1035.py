"""v1.0.35 预览测试结果回传闭环回归测试。

链路：
  预览页（HTML / ZIP+HTML）里权限桥的结果、WebView 媒体授权结果、JS 报错、console.error
  → 原生 LinrenHostBridge 批量 POST /api/workspace/preview-report
  → 后端 record_preview_test 落盘 .linren-test.jsonl + .linren-test.json + latest 指针
  → AI：workspace.preview_report 工具 / 对话轮次自动注入测试反馈
  → 关闭预览时若有 denied/error，主页自动把结果交回 AI 修复
覆盖：
  * 事件规范化、摘要判定（ok / denied / error）、多次上报累积；
  * POST / GET /api/workspace/preview-report 路由 + 鉴权 + 未知目录；
  * workspace.preview_report 工具适配层与 TOOLS 对齐；
  * linren_ai_chat 的预览测试反馈注入（只保留一条，跨轮不重复）；
  * 提示词包含测试报告流程；
  * 原生静态接线（桥上报、注入监听、自动修复触发）。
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


ws = _load("linren_workspace_feedback_test", AGENT_DIR / "linren_workspace.py")
ai_chat = _load("linren_ai_chat_feedback_test", AGENT_DIR / "linren_ai_chat.py")
from core.tools import workspace_adapter as adapter  # noqa: E402
from core.context import prompts  # noqa: E402


class _Headers(dict):
    def get(self, key, default=None):
        for k, v in self.items():
            if k.lower() == str(key).lower():
                return v
        return default


class FakeHandler:
    def __init__(self, headers=None, authorized=True):
        self.headers = _Headers(headers or {})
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

    def _make_preview(self, content="<html><body><script>getUserMedia()</script></body></html>"):
        res = ws.prepare_html_preview(content=content, dest="work")
        self.assertTrue(res["ok"], res)
        return Path(res["previewDir"]).name


class ReportStoreTests(_Base):
    def test_permission_denied_and_error_make_verdict_error(self):
        d = self._make_preview()
        r = ws.record_preview_test(
            d,
            [
                {"type": "check", "name": "camera", "status": "prompt", "source": "bridge"},
                {"type": "permission", "name": "camera", "status": "denied", "source": "bridge"},
                {"type": "error", "message": "TypeError: x is undefined", "source": "page"},
            ],
            file_name="index.html",
            session="default",
        )
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["verdict"], "error")
        self.assertIn("camera", r["denied"])
        self.assertEqual(r["permissions"]["camera"]["status"], "denied")
        self.assertIn("TypeError: x is undefined", r["errors"])

    def test_granted_only_is_ok_and_events_accumulate(self):
        d = self._make_preview()
        r1 = ws.record_preview_test(
            d, [{"type": "permission", "name": "microphone", "status": "denied", "source": "bridge"}])
        self.assertEqual(r1["verdict"], "denied")
        self.assertEqual(r1["denied"], ["microphone"])

        r2 = ws.record_preview_test(
            d, [{"type": "permission", "name": "microphone", "status": "granted", "source": "bridge"}])
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(r2["verdict"], "ok")
        self.assertEqual(r2["denied"], [])
        self.assertEqual(r2["permissions"]["microphone"]["status"], "granted")
        self.assertEqual(r2["counts"]["permissions"], 2)

        rep = ws.preview_test_report(d, "default")
        self.assertTrue(rep["exists"])
        self.assertEqual(rep["verdict"], "ok")
        self.assertEqual(len(rep["events"]), 2)

    def test_media_error_and_console_errors_reported(self):
        d = self._make_preview()
        r = ws.record_preview_test(
            d,
            [
                {"type": "media", "name": "camera+microphone", "status": "error",
                 "message": "NotFoundError: device", "source": "page"},
                {"type": "console", "message": "boom", "source": "page"},
            ],
        )
        self.assertEqual(r["verdict"], "error")
        self.assertTrue(any("NotFoundError" in e for e in r["errors"]))
        self.assertIn("boom", r["consoleErrors"])

    def test_unknown_dir_and_empty_events_rejected(self):
        r = ws.record_preview_test("no-such-dir", [{"type": "error", "message": "x"}])
        self.assertFalse(r["ok"])
        d = self._make_preview()
        r2 = ws.record_preview_test(d, [])
        self.assertFalse(r2["ok"])

    def test_event_fields_normalized_and_truncated(self):
        d = self._make_preview()
        r = ws.record_preview_test(
            d,
            [{"type": "weird", "name": "CAMERA", "status": "DENIED",
              "message": "x" * 900, "source": "s" * 80, "ts": "bad"}],
        )
        self.assertTrue(r["ok"], r)
        ev = r["events"][-1]
        self.assertEqual(ev["type"], "event")
        self.assertEqual(ev["name"], "camera")
        self.assertEqual(ev["status"], "denied")
        self.assertEqual(len(ev["message"]), 400)
        self.assertLessEqual(len(ev["source"]), 20)
        self.assertGreater(ev["ts"], 0)

    def test_latest_summary_for_chat(self):
        d = self._make_preview()
        ws.record_preview_test(d, [{"type": "error", "message": "ReferenceError: a is not defined"}])
        info = ws.latest_preview_summary("default")
        self.assertIsNotNone(info)
        self.assertEqual(info["dir"], d)
        self.assertEqual(info["verdict"], "error")
        self.assertTrue(info["recent"])
        # 第二次读取仍是同一份摘要
        self.assertEqual(ws.latest_preview_summary("default")["dir"], d)


class ReportRouteTests(_Base):
    def test_post_and_get_route_roundtrip(self):
        d = self._make_preview()
        h = FakeHandler()
        handled = ws.dispatch(h, "POST", "/api/workspace/preview-report", {}, {
            "dir": d,
            "file": "index.html",
            "events": [{"type": "permission", "name": "location", "status": "denied",
                        "source": "bridge"}],
        })
        self.assertTrue(handled)
        body, code = h.json_calls[-1]
        self.assertEqual(code, 200)
        self.assertTrue(body["ok"], body)
        self.assertEqual(body["verdict"], "denied")
        self.assertEqual(body["denied"], ["location"])

        h2 = FakeHandler()
        ws.dispatch(h2, "GET", "/api/workspace/preview-report", {"dir": [d]}, {})
        body2, code2 = h2.json_calls[-1]
        self.assertEqual(code2, 200)
        self.assertTrue(body2["exists"])
        self.assertEqual(body2["dir"], d)
        self.assertEqual(body2["verdict"], "denied")

    def test_get_route_without_dir_falls_back_to_latest(self):
        d = self._make_preview()
        ws.record_preview_test(d, [{"type": "error", "message": "boom"}], session="default")
        h = FakeHandler()
        ws.dispatch(h, "GET", "/api/workspace/preview-report", {}, {})
        body, code = h.json_calls[-1]
        self.assertEqual(code, 200)
        self.assertTrue(body["exists"])
        self.assertEqual(body["dir"], d)

    def test_post_route_rejects_unknown_dir_and_unauthorized(self):
        h = FakeHandler()
        ws.dispatch(h, "POST", "/api/workspace/preview-report", {}, {
            "dir": "nope", "events": [{"type": "error", "message": "x"}]})
        self.assertEqual(h.json_calls[-1][1], 404)

        d = self._make_preview()
        h2 = FakeHandler(authorized=False)
        ws.dispatch(h2, "POST", "/api/workspace/preview-report", {}, {
            "dir": d, "events": [{"type": "error", "message": "x"}]})
        self.assertEqual(h2.json_calls[-1][1], 401)

    def test_session_scoped_report_lookup(self):
        h = FakeHandler(headers={"X-Linren-Session": "sessA"})
        ws.bind_session(h)
        prepared = ws.prepare_html_preview(content="<h1>session a</h1>", dest="work")
        self.assertTrue(prepared["ok"], prepared)
        d = Path(prepared["previewDir"]).name
        self.assertIn("sessions", prepared["previewDir"])
        ws.bind_session(FakeHandler())

        res = ws.dispatch(h, "POST", "/api/workspace/preview-report", {}, {
            "dir": d, "events": [{"type": "permission", "name": "camera", "status": "denied"}]})
        self.assertTrue(res)
        self.assertEqual(h.json_calls[-1][1], 200)
        self.assertTrue(h.json_calls[-1][0]["ok"])

        # 无目录查询：默认会话看不到 A 的报告，A 会话能查到
        h2 = FakeHandler()
        ws.dispatch(h2, "GET", "/api/workspace/preview-report", {}, {})
        self.assertFalse(h2.json_calls[-1][0].get("exists"))
        h3 = FakeHandler(headers={"X-Linren-Session": "sessA"})
        ws.dispatch(h3, "GET", "/api/workspace/preview-report", {}, {})
        body, code = h3.json_calls[-1]
        self.assertEqual(code, 200)
        self.assertTrue(body.get("exists"), body)
        self.assertEqual(body.get("dir"), d)
        self.assertEqual(body.get("verdict"), "denied")


class ReportToolTests(_Base):
    def test_tool_registered_and_returns_report(self):
        self.assertIn("workspace.preview_report", adapter.TOOL_NAMES)
        self.assertEqual(adapter.TOOL_RISK.get("workspace.preview_report"), "L0")
        d = self._make_preview()
        ws.record_preview_test(d, [
            {"type": "permission", "name": "camera", "status": "denied", "source": "bridge"},
            {"type": "error", "message": "NotAllowedError: Permission denied"},
        ])
        r = adapter.dispatch("workspace.preview_report", {"dir": d}, {"session_id": "default"})
        self.assertTrue(r["ok"], r)
        data = r["data"]
        self.assertTrue(data["exists"])
        self.assertEqual(data["verdict"], "error")
        self.assertEqual(data["denied"], ["camera"])
        self.assertEqual(data["permissions"]["camera"]["status"], "denied")
        self.assertTrue(any("NotAllowedError" in e for e in data["errors"]))
        self.assertTrue(data["events"])

        r_empty = adapter.dispatch("workspace.preview_report", {"dir": ""}, {"session_id": "default"})
        self.assertTrue(r_empty["ok"], r_empty)
        self.assertEqual(r_empty["data"]["dir"], d)

    def test_tool_schema_and_prompt_alignment(self):
        names = {t["function"]["name"] for t in ai_chat.TOOLS}
        self.assertIn("workspace.preview_report", names)
        self.assertIn("workspace.preview_report", prompts.SYSTEM_PROMPT)
        self.assertIn("workspace.preview_report", prompts.CAPABILITY_TABLE)
        catalog = ws.ai_tool_catalog()
        ids = {t["id"] for t in catalog["tools"]}
        self.assertIn("workspace.preview_report", ids)


class ChatFeedbackInjectionTests(_Base):
    def test_feedback_note_contains_actionable_details(self):
        d = self._make_preview()
        ws.record_preview_test(d, [
            {"type": "permission", "name": "camera", "status": "denied", "source": "bridge"},
            {"type": "error", "message": "TypeError: video is null"},
            {"type": "console", "message": "warn-detail"},
        ])
        note = ai_chat._preview_feedback_note("default")
        self.assertIsNotNone(note)
        self.assertIn(d, note)
        self.assertIn("camera=denied(bridge)", note)
        self.assertIn("TypeError: video is null", note)
        self.assertIn("workspace.preview_report", note)
        self.assertIn("denied", note)

    def test_inject_keeps_single_message_and_updates(self):
        d = self._make_preview()
        ws.record_preview_test(d, [{"type": "permission", "name": "camera", "status": "denied"}])
        msgs = [{"role": "user", "content": "原任务"}]
        ai_chat._inject_preview_feedback(msgs, "default")
        self.assertEqual(len(msgs), 2)
        self.assertTrue(msgs[-1]["content"].startswith("【预览页自动回传的测试反馈"))

        # 权限改为 granted 后再注入：仍是一条，内容更新
        ws.record_preview_test(d, [{"type": "permission", "name": "camera", "status": "granted"}])
        ai_chat._inject_preview_feedback(msgs, "default")
        self.assertEqual(len(msgs), 2)
        self.assertIn("camera=granted", msgs[-1]["content"])

    def test_feedback_note_none_without_report(self):
        self.assertIsNone(ai_chat._preview_feedback_note("default"))


class NativeWiringTests(unittest.TestCase):
    def _read(self, rel):
        return (ROOT / rel).read_text(encoding="utf-8")

    def test_bridge_posts_events_to_agent(self):
        src = self._read("app/src/main/java/com/linren/terminal/LinrenPreview.kt")
        self.assertIn('"/api/workspace/preview-report"', src)
        self.assertIn("fun report(", src)
        self.assertIn("reportEvent(", src)
        self.assertIn("PREVIEW_HOOK_JS", src)
        self.assertIn("LinRenHost.report", src)
        self.assertIn("X-Linren-Session", src)
        self.assertIn("getUserMedia", src)
        self.assertIn("__linrenTestHook", src)
        self.assertIn('put("events", JSONArray(batch))', src)

    def test_home_preview_problem_asks_user_before_fixing(self):
        """预览检测到问题后不再自动发给 AI：先弹确认条，确认才修复，取消就停。"""
        src = self._read("app/src/main/java/com/linren/terminal/LinrenHome.kt")
        self.assertIn("fun onPreviewClosed(target: PreviewTarget)", src)
        self.assertIn("/api/workspace/preview-report?dir=", src)
        self.assertNotIn("已把预览测试结果交给 AI 修复", src)
        self.assertIn("previewFixPrompt", src)
        self.assertIn("fun confirmPreviewFix()", src)
        self.assertIn("fun dismissPreviewFix()", src)
        self.assertIn("PreviewFixBanner", src)
        self.assertIn("确认修复", src)
        self.assertIn('state.onPreviewClosed(target)', src)
        self.assertIn("lastPreviewAutoFix", src)
        self.assertIn("cfg = cfg", src)
        # 确认修复必须带 previewFix 标记（后端据此才下发强修复指令）
        self.assertIn("nextPreviewFix = true", src)
        self.assertIn('put("previewFix", true)', self._read("app/src/main/java/com/linren/terminal/LinrenChatBackend.kt"))
        self.assertIn("sess.pendingPreviewFix = nextPreviewFix", src)


if __name__ == "__main__":
    unittest.main()
