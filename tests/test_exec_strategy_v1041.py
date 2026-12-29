# -*- coding: utf-8 -*-
"""v1.0.41 执行策略（批量/脚本）+ 结果压缩 + 预览确认后才修复 回归测试。

覆盖：
  1) 结果压缩模块：去 ANSI/进度覆写/进度条、重复行折叠、首尾+关键行、超长单行、off/max 档位
  2) 设置区新增 execMode（single 默认 / batch / script）与 resultCompress（smart 默认 / max / off），
     原生侧 Store/Config/Backend/Home/Settings 全链路透传，默认保持一轮一问
  3) 循环集成：默认不注入执行策略；batch/script 注入对应策略；exec 回灌被压缩且含关键错误行
  4) 预览检测到问题后不自动去查错/修复：未确认只允许先问用户；前端确认条点确认才带 previewFix 发送，取消就停
"""

import importlib.util
import io
import json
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


ai_chat = _load("linren_ai_chat_strategy_test", AGENT_DIR / "linren_ai_chat.py")
ws = _load("linren_workspace_strategy_test", AGENT_DIR / "linren_workspace.py")
from core.tools import compress  # noqa: E402
from core.tools import workspace_adapter as adapter  # noqa: E402


class _Headers(dict):
    def get(self, key, default=None):
        for k, v in self.items():
            if k.lower() == str(key).lower():
                return v
        return default


class FakeHandler:
    def __init__(self):
        self.headers = _Headers({"Authorization": "Bearer key", "X-Linren-Session": "default"})
        self.wfile = io.BytesIO()
        self.json_calls = []

    def _authorized(self, body=None):
        return True

    def _cors(self):
        pass

    def _json(self, obj, code=200):
        self.json_calls.append((obj, code))

    def send_response(self, code):
        pass

    def send_header(self, k, v):
        pass

    def end_headers(self):
        pass


def _events(handler):
    out = []
    for frame in handler.wfile.getvalue().decode("utf-8").split("\n\n"):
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
    (ws.WORK_BASE / "hello.txt").write_text("hello", encoding="utf-8")


class CompressUnitTests(unittest.TestCase):
    def test_strips_noise_ansi_and_folds_repeats(self):
        raw = (
            "\x1b[32mstart\x1b[0m\n"
            "[####      ] 10%\r[#######   ] 80%\n"
            "[######### ] 90%\n"
            + "same line\n" * 8
            + "error: undefined reference to foo\n"
            + "\n".join("compiling unit%d.c" % i for i in range(120))
            + "\nfinal: 3 tests failed\n"
        )
        out = compress.compress_text(raw, max_chars=700, level="smart")
        self.assertLessEqual(len(out), 700)
        self.assertNotIn("\x1b[", out)
        self.assertNotIn("####", out)
        self.assertIn("… 同上重复", out)
        self.assertIn("error: undefined reference to foo", out)
        self.assertIn("final: 3 tests failed", out)
        self.assertIn("[已截断]", out)
        # 中间大段编译日志被省略并给出统计
        self.assertIn("省略", out)

    def test_key_lines_survive_in_omitted_middle(self):
        lines = ["begin build"]
        for i in range(400):
            if i == 120:
                lines.append("Traceback (most recent call last):")
            elif i == 260:
                lines.append("FAILED tests/test_app.py::test_home - AssertionError")
            else:
                lines.append("noise line %d" % i)
        lines.append("end build")
        out = compress.compress_text("\n".join(lines), max_chars=1400, level="smart")
        self.assertLessEqual(len(out), 1400)
        self.assertIn("Traceback (most recent call last)", out)
        self.assertIn("AssertionError", out)
        self.assertIn("begin build", out)
        self.assertIn("end build", out)

    def test_single_huge_line_window(self):
        out = compress.compress_text("x" * 4000 + "ERROR_HERE" + "y" * 4000, max_chars=600, level="smart")
        self.assertLessEqual(len(out), 600)
        self.assertIn("省略", out)
        self.assertIn("[已截断]", out)
        self.assertTrue(out.startswith("xxxx"))

    def test_short_text_unchanged(self):
        self.assertEqual(compress.compress_text("ok done", 400, "smart"), "ok done")

    def test_off_and_max_levels(self):
        raw = "\n".join("line%d" % i for i in range(300)) + "\nerror: boom"
        off = compress.compress_text(raw, 500, "off")
        self.assertLessEqual(len(off), 520)
        self.assertIn("[已截断", off)
        smart = compress.compress_text(raw, 1600, "smart")
        amax = compress.compress_text(raw, 900, "max")
        self.assertLessEqual(len(smart), 1600)
        self.assertLessEqual(len(amax), 900)
        self.assertLess(len(amax), len(smart))
        self.assertIn("error: boom", smart)

    def test_payload_compact_and_prune(self):
        small = {"ok": True, "data": {"files": [{"name": "a"}, {"name": "b"}]}}
        text = compress.compress_payload(small, max_chars=800, level="smart")
        self.assertEqual(json.loads(text), small)
        self.assertNotIn(": ", text[:12].replace('{"ok":true', ""))

        big = {"ok": True, "data": {"rel": "big.txt", "size": 99999,
                                    "content": "abc" * 3000, "truncated": True}}
        out = compress.compress_payload(big, max_chars=600, level="smart")
        self.assertLessEqual(len(out), 600)
        self.assertIn("[已截断]", out)
        for needle in ("big.txt", "truncated", "ok"):
            self.assertIn(needle, out)


class ModeClampTests(unittest.TestCase):
    def test_defaults_and_clamps(self):
        self.assertEqual(ai_chat.DEFAULT_EXEC_MODE, "single")
        self.assertEqual(ai_chat.DEFAULT_RESULT_COMPRESS, "smart")
        self.assertEqual(ai_chat._clamp_exec_mode(None), "single")
        self.assertEqual(ai_chat._clamp_exec_mode("weird"), "single")
        self.assertEqual(ai_chat._clamp_exec_mode("batch"), "batch")
        self.assertEqual(ai_chat._clamp_exec_mode("SCRIPT"), "script")
        self.assertEqual(ai_chat._clamp_result_compress(None), "smart")
        self.assertEqual(ai_chat._clamp_result_compress("xx"), "smart")
        self.assertEqual(ai_chat._clamp_result_compress("max"), "max")
        self.assertEqual(ai_chat._clamp_result_compress("off"), "off")

    def test_result_budget_by_level(self):
        # 1.0.43：回灌上限即用户设置；只有主动选 max 才收紧到 900
        self.assertEqual(ai_chat._result_budget({"resultCompress": "smart", "maxToolResultChars": 4000}), 4000)
        self.assertEqual(ai_chat._result_budget({"resultCompress": "smart", "maxToolResultChars": 8000}), 8000)
        self.assertEqual(ai_chat._result_budget({"resultCompress": "max", "maxToolResultChars": 4000}), 900)
        self.assertEqual(ai_chat._result_budget({"resultCompress": "off", "maxToolResultChars": 4000}), 4000)
        self.assertEqual(ai_chat._result_budget({"resultCompress": "smart", "maxToolResultChars": 500}), 500)

    def test_exec_mode_note_three_states(self):
        self.assertEqual(ai_chat._exec_mode_note("single"), "")
        self.assertIn("动态规划批量", ai_chat._exec_mode_note("batch"))
        self.assertIn("多条 tool_calls", ai_chat._exec_mode_note("batch"))
        self.assertIn("前置完整脚本", ai_chat._exec_mode_note("script"))
        self.assertIn("bash", ai_chat._exec_mode_note("script"))


class StrategyLoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        self.home.mkdir(parents=True)
        _setup_ws(self.base)
        adapter.set_workspace_module(ws)
        self.cfg = mock.Mock()
        self.cfg.home = self.home
        self.prep_patch = mock.patch.object(ai_chat, "_prepared_for_task", side_effect=self._prep)
        self.cfg_patch = mock.patch("core.config.Config.load", return_value=self.cfg)
        self.prep_patch.start()
        self.cfg_patch.start()

    def tearDown(self):
        self.prep_patch.stop()
        self.cfg_patch.stop()
        adapter.set_workspace_module(None)
        self.tmp.cleanup()

    def _prep(self, config, task):
        return True, {
            "messages": [{"role": "system", "content": "sys"},
                         {"role": "user", "content": task.get("userInput") or "hi"}],
            "task_id": "default", "kind": "main",
            "user_input": task.get("userInput") or "hi",
            "trace_id": "trace-strategy", "token_estimate": 12,
            "cache": {"static_prefix_hash": "abc", "token_hits": 0},
        }, None

    def _run(self, body, upstream, exec_fn=None, classify=None):
        handler = FakeHandler()
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_chat(
                handler, body, base="http://upstream.invalid/v1",
                exec_fn=exec_fn or (lambda *a, **k: {"ok": True, "exitCode": 0, "stdout": "", "stderr": ""}),
                classify_fn=classify or (lambda c: "L1"),
                tool_context={},
            )
        return handler

    def _body(self, tid, extra=None):
        body = {"model": "m", "taskId": tid,
                "linren": {"kind": "main", "task_id": "default", "session_id": "default",
                           "user_input": "跑一下"}}
        if extra:
            body.update(extra)
        return body

    @staticmethod
    def _tc(cid, name, args):
        return {"id": cid, "type": "function",
                "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}

    def _sys_snap(self, payload):
        return "\n".join(str(m.get("content") or "") for m in payload["messages"]
                         if m.get("role") == "system" and "【环境与终端约定】" in str(m.get("content") or ""))

    def test_default_mode_is_single_and_no_strategy_prompt(self):
        payloads = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            payloads.append(payload)
            return {"content": "好", "tool_calls": [], "usage": {}}

        self._run(self._body("ai_default_mode"), upstream)
        task = json.loads((self.home / "ai_tasks" / "ai_default_mode.json").read_text(encoding="utf-8"))
        self.assertEqual(task["execMode"], "single")
        self.assertEqual(task["resultCompress"], "smart")
        snap = self._sys_snap(payloads[0])
        self.assertNotIn("执行策略=", snap)
        self.assertIn("工具输出按「工具结果回灌上限」截断", snap)

    def test_batch_and_script_modes_inject_policy(self):
        for mode, needle in (("batch", "执行策略=动态规划批量"), ("script", "执行策略=前置完整脚本")):
            payloads = []

            def upstream(base, api_key, payload, on_text=None, timeout=150):
                payloads.append(payload)
                return {"content": "收到", "tool_calls": [], "usage": {}}

            tid = "ai_mode_" + mode
            self._run(self._body(tid, {"execMode": mode, "resultCompress": "max"}), upstream)
            task = json.loads((self.home / "ai_tasks" / (tid + ".json")).read_text(encoding="utf-8"))
            self.assertEqual(task["execMode"], mode)
            self.assertEqual(task["resultCompress"], "max")
            self.assertIn(needle, self._sys_snap(payloads[0]))

    def test_exec_output_is_compressed_not_raw(self):
        payloads = []
        raw_out = (
            "[##        ] 20%\r[######    ] 60%\n"
            + "\n".join("building artifact %d" % i for i in range(200))
            + "\nERROR: linker failed: undefined symbol module_init\n"
            + "\n".join("trailing comment %d" % i for i in range(40))
            + "\n"
        )

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            payloads.append(payload)
            if len(payloads) == 1:
                return {"content": "", "tool_calls": [self._tc("c1", "exec", {"cmd": "make all"})], "usage": {}}
            return {"content": "构建失败，缺少 module_init。", "tool_calls": [], "usage": {}}

        # 显式把回灌上限设成 1600：验证 smart 压缩严格按用户配置的上限截断
        self._run(self._body("ai_compress_exec", {"maxToolResultChars": 1600}), upstream,
                  exec_fn=lambda *a, **k: {"ok": True, "exitCode": 0, "stdout": raw_out, "stderr": "", "durationMs": 5})
        tool_msgs = [m for m in payloads[1]["messages"] if m.get("role") == "tool"]
        self.assertEqual(len(tool_msgs), 1)
        content = tool_msgs[0]["content"]
        self.assertLessEqual(len(content), 1650, "smart 压缩后应不超过设置的回灌上限 1600")
        self.assertLess(len(content), len(raw_out) // 3)
        self.assertIn("ERROR: linker failed", content)
        self.assertNotIn("##", content)
        self.assertIn("[已截断]", content)

    def test_compress_max_and_off_levels(self):
        raw_out = "\n".join("row %d: some log detail text here" % i for i in range(300)) + "\nerror: final fail\n"

        def run_level(level, tid):
            payloads = []

            def upstream(base, api_key, payload, on_text=None, timeout=150):
                payloads.append(payload)
                if len(payloads) == 1:
                    return {"content": "", "tool_calls": [self._tc("c1", "exec", {"cmd": "run logs"})], "usage": {}}
                return {"content": "done", "tool_calls": [], "usage": {}}

            self._run(self._body(tid, {"resultCompress": level}), upstream,
                      exec_fn=lambda *a, **k: {"ok": True, "exitCode": 0, "stdout": raw_out, "stderr": ""})
            return [m for m in payloads[1]["messages"] if m.get("role") == "tool"][0]["content"]

        max_c = run_level("max", "ai_lvl_max")
        off_c = run_level("off", "ai_lvl_off")
        self.assertLessEqual(len(max_c), 950)
        self.assertIn("error: final fail", max_c)
        # 关闭压缩：按 4000 上限硬截断，保留大量原始行
        self.assertGreater(len(off_c), 3000)
        self.assertIn("row 0: some log detail", off_c)

    def test_structured_result_uses_compress_payload(self):
        payloads = []
        raw_text = "\n".join("记录 %d" % i for i in range(400))
        (ws.WORK_BASE / "notes.txt").write_text(raw_text, encoding="utf-8")

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            payloads.append(payload)
            if len(payloads) == 1:
                return {"content": "", "tool_calls": [
                    self._tc("c1", "workspace.read", {"rel": "notes.txt", "dest": "work"})], "usage": {}}
            return {"content": "看完了", "tool_calls": [], "usage": {}}

        self._run(self._body("ai_ws_compress"), upstream)
        tool_msgs = [m for m in payloads[1]["messages"] if m.get("role") == "tool"]
        content = tool_msgs[-1]["content"]
        # 1.0.43：workspace.read 原样保真（不省略中间行），且不超过配置的回灌上限
        self.assertLessEqual(len(content), 4000)
        obj = json.loads(content)
        self.assertEqual(obj["data"]["content"], raw_text)
        self.assertIn("记录 200", content)


class PreviewConfirmTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        self.home.mkdir(parents=True)
        _setup_ws(self.base)
        adapter.set_workspace_module(ws)

    def tearDown(self):
        adapter.set_workspace_module(None)
        self.tmp.cleanup()

    def _make_preview(self):
        res = ws.prepare_html_preview(content="<html><body>hi</body></html>", dest="work")
        self.assertTrue(res["ok"], res)
        d = Path(res["previewDir"]).name
        ws.record_preview_test(d, [{"type": "error", "message": "TypeError: x is null"}])
        return d

    def test_note_unconfirmed_requires_asking_user(self):
        d = self._make_preview()
        note = ai_chat._preview_feedback_note("default")
        self.assertIsNotNone(note)
        self.assertIn(d, note)
        self.assertIn("TypeError: x is null", note)
        self.assertIn("用户尚未确认", note)
        self.assertIn("禁止直接调用 workspace.preview_report", note)
        self.assertIn("ask_user", note)
        self.assertIn("不能说代码正确", note)

    def test_note_confirmed_is_actionable(self):
        d = self._make_preview()
        note = ai_chat._preview_feedback_note("default", confirmed=True)
        self.assertIsNotNone(note)
        self.assertIn("用户已确认修复", note)
        self.assertIn("先调用 workspace.preview_report", note)
        self.assertIn(d, note)

    def test_inject_updates_single_message_between_states(self):
        self._make_preview()
        msgs = [{"role": "user", "content": "原任务"}]
        ai_chat._inject_preview_feedback(msgs, "default")
        self.assertEqual(len(msgs), 2)
        self.assertIn("用户尚未确认", msgs[-1]["content"])
        ai_chat._inject_preview_feedback(msgs, "default", confirmed=True)
        self.assertEqual(len(msgs), 2)
        self.assertIn("用户已确认修复", msgs[-1]["content"])

    def test_handle_chat_preview_fix_flag(self):
        d = self._make_preview()
        prep = mock.patch.object(ai_chat, "_prepared_for_task", side_effect=lambda config, task: (
            True, {
                "messages": [{"role": "system", "content": "sys"},
                             {"role": "user", "content": "确认修复"}],
                "task_id": "default", "kind": "main", "user_input": "确认修复",
                "trace_id": "t", "token_estimate": 1,
                "cache": {"static_prefix_hash": "a", "token_hits": 0},
            }, None))
        cfg = mock.Mock()
        cfg.home = self.home
        payloads = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            payloads.append(payload)
            return {"content": "开始修复", "tool_calls": [], "usage": {}}

        with prep, mock.patch("core.config.Config.load", return_value=cfg), \
                mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            h = FakeHandler()
            ai_chat.handle_chat(
                h, {"model": "m", "taskId": "ai_preview_fix", "previewFix": True,
                    "linren": {"kind": "main", "task_id": "default", "session_id": "default",
                               "user_input": "已确认修复预览"}},
                base="http://upstream.invalid/v1",
                exec_fn=lambda *a, **k: {"ok": True, "exitCode": 0, "stdout": "", "stderr": ""},
                classify_fn=lambda c: "L0", tool_context={},
            )
        task = json.loads((self.home / "ai_tasks" / "ai_preview_fix.json").read_text(encoding="utf-8"))
        self.assertTrue(task["previewFixConfirmed"])
        users = [str(m.get("content") or "") for m in payloads[0]["messages"] if m.get("role") == "user"]
        self.assertTrue(any("用户已确认修复" in u and d in u for u in users), users)


class NativeWiringTests(unittest.TestCase):
    def _read(self, rel):
        return (ROOT / rel).read_text(encoding="utf-8")

    def test_store_and_config_carry_new_fields_with_single_default(self):
        store = self._read("app/src/main/java/com/linren/terminal/LinrenStore.kt")
        self.assertIn('val execMode: String = "single"', store)
        self.assertIn('val resultCompress: String = "smart"', store)
        self.assertIn('put("execMode", cfg.execMode)', store)
        self.assertIn('put("resultCompress", cfg.resultCompress)', store)
        self.assertIn('o.optString("execMode")', store)
        self.assertIn('o.optString("resultCompress")', store)

        cfg = self._read("app/src/main/java/com/linren/terminal/LinrenConfig.kt")
        self.assertIn('val execMode: String = "single"', cfg)
        self.assertIn('val resultCompress: String = "smart"', cfg)
        self.assertIn('put("execMode", execMode)', cfg)
        self.assertIn('put("resultCompress", resultCompress)', cfg)

    def test_backend_and_home_pass_through(self):
        be = self._read("app/src/main/java/com/linren/terminal/LinrenChatBackend.kt")
        self.assertIn('put("execMode", cfg.execMode)', be)
        self.assertIn('put("resultCompress", cfg.resultCompress)', be)
        self.assertIn("if (previewFix) put(", be)

        home = self._read("app/src/main/java/com/linren/terminal/LinrenHome.kt")
        self.assertIn("execMode = c.execMode", home)
        self.assertIn("resultCompress = c.resultCompress", home)
        self.assertIn("execMode: String = config.execMode", home)
        self.assertIn("resultCompress: String = config.resultCompress", home)

    def test_settings_page_exposes_exec_mode_and_compress(self):
        st = self._read("app/src/main/java/com/linren/terminal/LinrenSettings.kt")
        self.assertIn('"single" to "一轮一问"', st)
        self.assertIn('"batch" to "批量执行"', st)
        self.assertIn('"script" to "完整脚本"', st)
        self.assertIn('"smart" to "智能（默认）"', st)
        self.assertIn('"max" to "极限"', st)
        self.assertIn('"off" to "关闭"', st)
        self.assertIn("AI 执行方式", st)
        self.assertIn("结果压缩策略", st)
        self.assertIn("state.updateLimits(", st)
        for token in ("approvalMode = mode", "maxRounds = r", "maxToolResultChars = tr",
                      "maxCommandChars = cc", "maxParallelTools = pl", "maxOutputTokens = mo"):
            self.assertIn(token, st, token)

    def test_preview_confirm_is_manual_not_auto(self):
        home = self._read("app/src/main/java/com/linren/terminal/LinrenHome.kt")
        start = home.index("fun onPreviewClosed(target: PreviewTarget) {")
        end = home.index("fun confirmPreviewFix()", start)
        body = home[start:end]
        # 预览关闭后只弹确认条，绝不直接发消息给 AI
        self.assertNotIn("sendAi(", body)
        self.assertIn("previewFixPrompt = PreviewFixPrompt(", body)
        confirm = home[end:home.index("fun dismissPreviewFix()", end)]
        self.assertIn("nextPreviewFix = true", confirm)
        self.assertIn("sendAi(", confirm)
        self.assertIn("workspace.preview_report", confirm)
        dismiss = home[home.index("fun dismissPreviewFix()"):]
        self.assertIn("previewFixPrompt = null", dismiss[:400])
        self.assertNotIn("sendAi(", dismiss[:400])

    def test_prompts_preview_asks_user_first(self):
        prompts = self._read("app/src/main/assets/linren/agent/core/context/prompts.py")
        self.assertIn("先问用户是否修复，确认后再改并重预览", prompts)


if __name__ == "__main__":
    unittest.main()
