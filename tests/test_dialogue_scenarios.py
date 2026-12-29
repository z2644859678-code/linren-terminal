"""v1.0.33 对话全链路场景模拟测试（不依赖真机/网络）。

覆盖用户要求的场景：
  1. 长任务：多轮工具循环 + 文本 + 完成收尾，事件顺序完整、不留错误。
  2. 生成 HTML：workspace.save 触发审批 → allow → 落盘 → preview_html → 产物事件与真实文件。
  3. 封装 APK：plugin.invoke build 走 preflight → build → artifact(kind=apk) 归档到 work。
  4. ZIP 包运行测试：terminal_task 分步执行（progress）+ cmd_log + done。
  5. 用户打断：任务中途 cancel → CANCELLED；随后新 taskId 新命令可正常跑完。
  6. 出决策卡但用户不选、直接输入新指令：ask_user → /api/ai/answer 自由文本 → 继续到 DONE。
  7. 等待审批时用户自由输入：拒绝理由必须进入模型工具消息（不是被丢弃）。
  8. 计划确认（plan_confirm）：plan 事件 → /api/ai/answer 确认 → DONE。
  9. 多题提问「一次一问」：q1 回答后只推 q2，全部答完才回到模型。
 10. 静态协议对齐：后端发出的事件类型都被前端 LinrenChatBackend 覆盖或明确忽略。
"""

import importlib.util
import io
import json
import os
import sys
import tempfile
import time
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


ai_chat = _load("linren_ai_chat_scenarios_test", AGENT_DIR / "linren_ai_chat.py")
ws = _load("linren_workspace_scenarios_test", AGENT_DIR / "linren_workspace.py")
from core.tools import workspace_adapter as adapter  # noqa: E402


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
        self.sse_status = None
        self.sent_headers = []
        self.json_calls = []

    def _authorized(self, body=None):
        return self.authorized

    def _cors(self):
        pass

    def _json(self, obj, code=200):
        self.json_calls.append((obj, code))

    def send_response(self, code):
        self.sse_status = code

    def send_header(self, k, v):
        self.sent_headers.append((k, v))

    def end_headers(self):
        pass


def parse_sse(raw: bytes):
    """解析 `data: {json}` 帧；`:` 开头的心跳注释帧忽略（与 Kotlin 客户端一致）。"""
    out = []
    for frame in raw.decode("utf-8").split("\n\n"):
        for line in frame.split("\n"):
            if line.startswith("data:"):
                out.append(json.loads(line[5:].strip()))
    return out


def sse_events(handler):
    return parse_sse(handler.wfile.getvalue())


def by_type(events, t):
    return [e for e in events if e.get("type") == t]


def tool_call(call_id, name, args):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
    }


class _DummyConfig:
    def __init__(self, home):
        self.home = Path(home)


def _prepared(user_input="hi"):
    return {
        "messages": [{"role": "system", "content": "sys"}, {"role": "user", "content": user_input}],
        "task_id": "default",
        "kind": "main",
        "user_input": user_input,
        "trace_id": "trace-scene",
        "token_estimate": 12,
        "cache": {"static_prefix_hash": "abc", "token_hits": 0},
    }


def _setup_ws(base: Path):
    ws.WORK_BASE = base / "work"
    ws.INBOX_BASE = base / "inbox"
    ws.PREVIEW_BASE = base / "preview"
    ws.WORK, ws.INBOX, ws.PREVIEW = ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE
    for d in (ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE):
        d.mkdir(parents=True, exist_ok=True)
    (ws.WORK_BASE / "page.html").write_text("<h1>PAGE</h1>", encoding="utf-8")
    with zipfile.ZipFile(ws.WORK_BASE / "demo.zip", "w") as zf:
        zf.writestr("src/app.js", "console.log(2)")
        zf.writestr("tests/test_app.py", "def test_ok(): assert True\n")


class _FakePluginManager:
    """模拟 linren_apk_builder：preflight 通过 + build 产出 APK。"""

    def __init__(self, apk_path: Path):
        self.apk_path = apk_path
        self.calls = []

    def get_plugin(self, pid):
        return {"ok": True, "record": {"pluginId": pid, "state": "green", "deleted": False}}

    def ai_invoke(self, plugin_id, tool, params, session_token, timeout):
        self.calls.append((plugin_id, tool, params, timeout))
        if tool.endswith("preflight"):
            return {"ok": True, "exitCode": 0, "stdout": "preflight ok", "stderr": "",
                    "pluginId": plugin_id, "tool": tool,
                    "result": {"toolchain_missing": [], "toolchain_warnings": []}}
        return {"ok": True, "exitCode": 0, "stdout": "built demo.apk", "stderr": "",
                "pluginId": plugin_id, "tool": tool,
                "result": {"apk": str(self.apk_path)}}


class DialogueSceneTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        self.home.mkdir(parents=True)
        _setup_ws(self.base)
        adapter.set_workspace_module(ws)
        adapter.set_plugin_module(None)
        self.cfg = _DummyConfig(self.home)
        self.exec_calls = []
        self.exec_outputs = {}
        self.exec_fn = self._exec
        self.prep_patch = mock.patch.object(ai_chat, "_prepared_for_task", side_effect=self._prep)
        self.cfg_patch = mock.patch("core.config.Config.load", return_value=self.cfg)
        self.prep_patch.start()
        self.cfg_patch.start()

    def tearDown(self):
        self.prep_patch.stop()
        self.cfg_patch.stop()
        adapter.set_workspace_module(None)
        adapter.set_plugin_module(None)
        self.tmp.cleanup()

    def _prep(self, config, task):
        text = task.get("effectiveInput") or task.get("userInput") or "hi"
        return True, _prepared(text), None

    def _exec(self, cmd, timeout, task_id, session_id):
        self.exec_calls.append((cmd, task_id, session_id))
        out = self.exec_outputs.get(cmd, {"ok": True, "exitCode": 0, "stdout": "ok", "stderr": "",
                                          "durationMs": 2})
        return dict(out)

    def _body(self, task_id, user_input="开始任务", **kw):
        body = {
            "model": "test-model", "taskId": task_id, "maxRounds": 12,
            "linren": {"kind": "main", "task_id": "default", "session_id": "default",
                       "user_input": user_input},
        }
        body.update(kw)
        return body

    def _run_chat(self, body, upstream, classify="L0", tool_context=None):
        handler = FakeHandler({"Authorization": "Bearer key", "X-Linren-Session": "default"})
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_chat(
                handler, body, base="http://upstream.invalid/v1",
                exec_fn=self.exec_fn, classify_fn=self._classify(classify),
                tool_context=tool_context or {},
            )
        return handler

    def _approve(self, body, upstream, classify="L0", tool_context=None):
        handler = FakeHandler({"Authorization": "Bearer key", "X-Linren-Session": "default"})
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_approve(
                handler, body, base="http://upstream.invalid/v1",
                exec_fn=self.exec_fn, classify_fn=self._classify(classify),
                tool_context=tool_context or {},
            )
        return handler

    def _answer(self, body, upstream, classify="L0", tool_context=None):
        handler = FakeHandler({"Authorization": "Bearer key", "X-Linren-Session": "default"})
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_answer(
                handler, body, base="http://upstream.invalid/v1",
                exec_fn=self.exec_fn, classify_fn=self._classify(classify),
                tool_context=tool_context or {},
            )
        return handler

    @staticmethod
    def _classify(classify):
        if callable(classify):
            return classify
        if isinstance(classify, dict):
            return lambda cmd: classify.get(str(cmd).strip(), "L0")
        return lambda cmd: str(classify)

    def _task(self, task_id):
        return ai_chat._load_task(self.home, task_id)

    # ------------------------------------------------------------ 1. 长任务多轮工具循环
    def test_long_task_multi_round_events_and_done(self):
        rounds = 6
        seen = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            seen.append(payload)
            n = len(seen)
            if n <= rounds:
                if on_text:
                    on_text("第 %d 步：执行检查\n" % n)
                return {"content": "第 %d 步：执行检查" % n,
                        "tool_calls": [tool_call("c%d" % n, "exec", {"cmd": "echo step-%d" % n})],
                        "usage": {}}
            if on_text:
                on_text("全部步骤完成。")
            return {"content": "全部步骤完成。", "tool_calls": [], "usage": {}}

        handler = self._run_chat(self._body("ai_long"), upstream)
        evs = sse_events(handler)
        self.assertEqual(evs[0]["type"], "meta")
        self.assertEqual(evs[-1]["type"], "done")
        self.assertEqual(evs[-1]["state"], "DONE")
        self.assertEqual(evs[-1].get("reason"), "completed")
        starts = [e for e in by_type(evs, "cmd_log") if e.get("phase") == "start"]
        ends = [e for e in by_type(evs, "cmd_log") if e.get("phase") == "end"]
        self.assertEqual(len(starts), rounds)
        self.assertEqual(len(ends), rounds)
        self.assertTrue(all(e.get("ok") for e in ends))
        joined = "".join(e.get("chunk", "") for e in by_type(evs, "text"))
        self.assertIn("全部步骤完成", joined)
        self.assertEqual(len(seen), rounds + 1)
        task = self._task("ai_long")
        self.assertEqual(task["state"], "DONE")
        self.assertEqual(task["rounds"], rounds + 1)
        self.assertFalse(any(e.get("type") == "error" for e in evs))

    # ------------------------------------------------------------ 2. 生成 HTML（审批 → 落盘 → 预览 → 产物卡）
    def test_html_generation_with_approval_preview_and_artifacts(self):
        html = "<!doctype html><html><body><h1>hello</h1></body></html>"

        def first_upstream(base, api_key, payload, on_text=None, timeout=150):
            return {
                "content": "我来生成 HTML 页面。",
                "tool_calls": [tool_call("s1", "workspace.save",
                                         {"rel": "site/index.html", "content": html, "dest": "work"})],
                "usage": {},
            }

        h1 = self._run_chat(self._body("ai_html", "生成一个 HTML 页面"), first_upstream)
        evs1 = sse_events(h1)
        approvals = by_type(evs1, "approval")
        self.assertEqual(len(approvals), 1)
        ap = approvals[0]
        self.assertEqual(ap["toolName"], "workspace.save")
        self.assertEqual(ap["riskLevel"], "L2")
        self.assertEqual(ap["state"], "WAITING_INPUT")
        self.assertEqual(evs1[-1]["type"], "done")
        self.assertEqual(evs1[-1]["state"], "WAITING_INPUT")
        self.assertFalse((self.base / "work" / "site" / "index.html").exists(), "未审批前不得落盘")

        calls2 = []

        def after_approve(base, api_key, payload, on_text=None, timeout=150):
            calls2.append(payload)
            if len(calls2) == 1:
                return {"content": "", "tool_calls": [tool_call(
                    "p1", "workspace.preview_html", {"rel": "site/index.html", "dest": "work"})],
                    "usage": {}}
            if on_text:
                on_text("已生成并准备好预览。")
            return {"content": "已生成并准备好预览。", "tool_calls": [], "usage": {}}

        h2 = self._approve({"taskId": "ai_html", "approvalId": ap["approvalId"],
                            "argsHash": ap["argsHash"], "decision": "allow"}, after_approve)
        evs2 = sse_events(h2)
        self.assertEqual(evs2[0]["type"], "meta")
        self.assertEqual(evs2[-1]["state"], "DONE")
        saved = self.base / "work" / "site" / "index.html"
        self.assertTrue(saved.is_file())
        self.assertEqual(saved.read_text(encoding="utf-8"), html)

        art_files = []
        for ev in by_type(evs2, "artifacts"):
            art_files.extend(ev["files"])
        rels = {(f["dest"], f["rel"]) for f in art_files}
        self.assertIn(("work", "site/index.html"), rels)
        previews = by_type(evs2, "preview")
        self.assertEqual(len(previews), 1)
        self.assertEqual(previews[0]["entry"], "index.html")
        pdir = previews[0]["previewDir"]
        self.assertTrue((self.base / "preview" / pdir / "index.html").is_file())
        self.assertIn(("preview", "%s/index.html" % pdir), rels)
        self.assertEqual(self._task("ai_html")["state"], "DONE")

    # ------------------------------------------------------------ 3. 封装 APK
    def test_apk_plugin_build_emits_artifact_card(self):
        apk_src = self.base / "plugin_out" / "demo-app.apk"
        apk_src.parent.mkdir(parents=True, exist_ok=True)
        apk_src.write_bytes(b"PK\x03\x04fake-apk-bytes")
        fake_plugin = _FakePluginManager(apk_src)
        adapter.set_plugin_module(fake_plugin)
        rounds = {"n": 0}

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            rounds["n"] += 1
            if rounds["n"] == 1:
                return {
                    "content": "开始封装 APK。",
                    "tool_calls": [tool_call("b1", "plugin.invoke", {
                        "pluginId": "linren_apk_builder", "tool": "build",
                        "params": {"name": "demo-app"}})],
                    "usage": {},
                }
            if on_text:
                on_text("APK 已生成。")
            return {"content": "APK 已生成。", "tool_calls": [], "usage": {}}

        h1 = self._run_chat(self._body("ai_apk", "帮我封装 APK"), upstream)
        evs = sse_events(h1)
        self.assertEqual(evs[-1]["state"], "DONE")
        arts = by_type(evs, "artifact")
        self.assertEqual(len(arts), 1)
        self.assertEqual(arts[0]["kind"], "apk")
        self.assertEqual(arts[0]["dest"], "work")
        self.assertTrue(arts[0]["rel"].endswith(".apk"))
        archived = self.base / "work" / arts[0]["rel"]
        self.assertTrue(archived.is_file())
        self.assertEqual(archived.stat().st_size, apk_src.stat().st_size)
        tools = [c[1] for c in fake_plugin.calls]
        self.assertTrue(any(t.endswith("preflight") for t in tools))
        self.assertIn("build", tools)
        ends = [e for e in by_type(evs, "cmd_log") if e.get("phase") == "end"]
        self.assertTrue(any(e.get("tool") == "plugin.invoke" and e.get("ok") for e in ends))

    # ------------------------------------------------------------ 4. ZIP 包运行测试
    def test_zip_package_run_test_terminal_task_progress(self):
        self.exec_outputs["unzip -o demo.zip -d demo_run"] = {
            "ok": True, "exitCode": 0, "stdout": "Archive: demo.zip\n extracting: demo_run/src/app.js", "stderr": "", "durationMs": 3}
        self.exec_outputs["python3 -m pytest -q demo_run/tests"] = {
            "ok": True, "exitCode": 0, "stdout": "1 passed in 0.01s", "stderr": "", "durationMs": 5}
        rounds = {"n": 0}

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            rounds["n"] += 1
            if rounds["n"] == 1:
                return {
                    "content": "开始解压并运行 ZIP 里的测试。",
                    "tool_calls": [tool_call("z1", "terminal_task", {
                        "script": "unzip -o demo.zip -d demo_run\npython3 -m pytest -q demo_run/tests",
                        "purpose": "解压 demo.zip 并运行测试"})],
                    "usage": {},
                }
            if on_text:
                on_text("ZIP 包测试跑通：1 passed。")
            return {"content": "ZIP 包测试跑通：1 passed。", "tool_calls": [], "usage": {}}

        h1 = self._run_chat(self._body("ai_zip", "测试 demo.zip"), upstream)
        evs = sse_events(h1)
        self.assertEqual(evs[-1]["state"], "DONE")
        progress = by_type(evs, "progress")
        self.assertGreaterEqual(len(progress), 2)
        self.assertEqual(progress[-1]["percent"], 100)
        self.assertEqual(progress[-1]["phase"], "terminal_task")
        self.assertTrue(progress[-1].get("ok"), "terminal_task 两步都成功时汇总必须是 ok")
        cmds = [e.get("cmd") for e in by_type(evs, "cmd_log") if e.get("phase") == "start"]
        self.assertEqual(cmds, ["unzip -o demo.zip -d demo_run", "python3 -m pytest -q demo_run/tests"])
        ends = [e for e in by_type(evs, "cmd_log") if e.get("phase") == "end"]
        self.assertTrue(any("1 passed" in (e.get("output") or "") + (e.get("summary") or "") for e in ends))
        self.assertIn("ZIP 包测试跑通", "".join(e.get("chunk", "") for e in by_type(evs, "text")))
        self.assertEqual(rounds["n"], 2, "两步都应执行完，不应反复重试")

    def test_terminal_task_high_risk_approval_runs_exactly_once(self):
        rounds = {"n": 0}

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            rounds["n"] += 1
            if rounds["n"] == 1:
                return {"content": "", "tool_calls": [tool_call("tt1", "terminal_task", {
                    "script": "rm -rf build\necho cleaned",
                    "purpose": "清理构建目录"})], "usage": {}}
            if on_text:
                on_text("清理完成。")
            return {"content": "清理完成。", "tool_calls": [], "usage": {}}

        classify = {"rm -rf build": "L2", "echo cleaned": "L0"}
        # rm 那行命中 L2 → 必须挂起审批，且审批前不得执行任何一条命令
        h1 = self._run_chat(self._body("ai_tt_l2", "清理构建目录"), upstream, classify=classify)
        evs1 = sse_events(h1)
        self.assertEqual(evs1[-1]["state"], "WAITING_INPUT")
        aps = by_type(evs1, "approval")
        self.assertEqual(len(aps), 1)
        self.assertEqual(aps[0]["toolName"], "exec")
        self.assertIn("rm -rf build", aps[0]["cmd"])
        self.assertIn("echo cleaned", aps[0]["cmd"])
        self.assertEqual(self.exec_calls, [], "审批前不得执行命令")
        self.assertEqual(rounds["n"], 1)

        # 允许：整段 rest 只执行一次（回归：approve 执行一次 + pendingQueue 又执行一次）
        h2 = self._approve({"taskId": "ai_tt_l2", "approvalId": aps[0]["approvalId"],
                            "argsHash": aps[0]["argsHash"], "decision": "allow"},
                           upstream, classify=classify)
        evs2 = sse_events(h2)
        self.assertEqual(evs2[-1]["state"], "DONE")
        self.assertEqual(rounds["n"], 2)
        cmds = [c[0] for c in self.exec_calls]
        self.assertEqual(len(cmds), 1, cmds)
        self.assertIn("rm -rf build", cmds[0])
        self.assertIn("echo cleaned", cmds[0])

        # 拒绝：一条都不执行，模型收到拒绝结果后继续收尾
        self.exec_calls.clear()
        rounds["n"] = 0
        h3 = self._run_chat(self._body("ai_tt_l2_reject", "清理构建目录"), upstream, classify=classify)
        ap2 = by_type(sse_events(h3), "approval")[0]
        captured = []

        def after(base, api_key, payload, on_text=None, timeout=150):
            captured.append(payload)
            if on_text:
                on_text("已取消清理。")
            return {"content": "已取消清理。", "tool_calls": [], "usage": {}}

        h4 = self._approve({"taskId": "ai_tt_l2_reject", "approvalId": ap2["approvalId"],
                            "argsHash": ap2["argsHash"], "decision": "reject",
                            "reason": "先别删，改成列一下目录"}, after, classify=classify)
        evs4 = sse_events(h4)
        self.assertEqual(evs4[-1]["state"], "DONE")
        self.assertEqual(self.exec_calls, [], "拒绝后不得执行任何命令")
        tool_msgs = [m for m in captured[0]["messages"] if m.get("role") == "tool"]
        self.assertTrue(any("先别删" in str(m.get("content")) for m in tool_msgs), tool_msgs)

    # ------------------------------------------------------------ 5. 用户打断后下达新命令
    def test_user_cancel_mid_task_then_new_command_runs(self):
        calls = {"n": 0}

        def exec_cancel_after_first(cmd, timeout, task_id, session_id):
            self.exec_calls.append((cmd, task_id, session_id))
            calls["n"] += 1
            if calls["n"] == 1:
                task = ai_chat._load_task(self.home, task_id)
                task["cancelRequested"] = True
                ai_chat._save_task(self.home, task)
            return {"ok": True, "exitCode": 0, "stdout": "step ok", "stderr": "", "durationMs": 1}

        orig = self.exec_fn
        self.exec_fn = exec_cancel_after_first
        rec_calls = []
        try:
            def upstream_a(base, api_key, payload, on_text=None, timeout=150):
                return {"content": "开始长任务",
                        "tool_calls": [tool_call("c1", "exec", {"cmd": "sleep 100"}),
                                       tool_call("c2", "exec", {"cmd": "echo next"})],
                        "usage": {}}

            with mock.patch("core.context.runtime.record_chat_turn",
                            side_effect=lambda *a, **k: rec_calls.append((a, k))):
                ha = self._run_chat(self._body("ai_cancel", "跑一个长任务"), upstream_a)
        finally:
            self.exec_fn = orig
        eva = sse_events(ha)
        self.assertEqual(eva[-1]["state"], "CANCELLED")
        self.assertEqual((self._task("ai_cancel").get("state")), "CANCELLED")
        self.assertEqual(len(self.exec_calls), 1, "取消后剩余的排队命令不得继续执行")
        # 暂停/取消保留断点（已完成 toolMessages + 可继续），不再往对话快照塞「未完成」占位：
        # 续跑沿用旧任务，不会把同一条指令重复喂给模型再重头跑
        self.assertEqual(rec_calls, [])
        self.assertTrue(self._task("ai_cancel").get("toolMessages"))
        self.assertTrue(ai_chat.task_view(self._task("ai_cancel")).get("canResume"))

        def upstream_b(base, api_key, payload, on_text=None, timeout=150):
            if on_text:
                on_text("新命令已处理完成。")
            return {"content": "新命令已处理完成。", "tool_calls": [], "usage": {}}

        hb = self._run_chat(self._body("ai_after_cancel", "算了，改查磁盘空间"), upstream_b)
        evb = sse_events(hb)
        self.assertEqual(evb[0]["type"], "meta")
        self.assertEqual(evb[-1]["state"], "DONE")
        self.assertIn("新命令已处理完成", "".join(e.get("chunk", "") for e in by_type(evb, "text")))
        self.assertEqual(self._task("ai_after_cancel")["state"], "DONE")

    # ------------------------------------------------------------ 6. 决策卡后不选，自由输入新任务
    def test_question_free_text_new_task_continues(self):
        q = {"id": "q1", "question": "要生成哪个方向的页面？",
             "options": ["产品落地页", "个人主页"], "selection_type": "single"}

        def upstream_q(base, api_key, payload, on_text=None, timeout=150):
            return {"content": "", "tool_calls": [tool_call("a1", "ask_user", {"questions": [q]})],
                    "usage": {}}

        h1 = self._run_chat(self._body("ai_question", "做个页面"), upstream_q)
        evs1 = sse_events(h1)
        qevs = by_type(evs1, "question")
        self.assertEqual(len(qevs), 1)
        self.assertEqual(qevs[0]["question"], q["question"])
        self.assertEqual(qevs[0]["options"], q["options"])
        self.assertEqual(qevs[0]["questions"][0]["id"], "q1")
        self.assertEqual(evs1[-1]["state"], "WAITING_ANSWER")
        self.assertEqual((self._task("ai_question").get("state")), "WAITING_ANSWER")

        captured = []

        def upstream_after(base, api_key, payload, on_text=None, timeout=150):
            captured.append(payload)
            if on_text:
                on_text("好的，先帮你检查磁盘空间。")
            return {"content": "好的，先帮你检查磁盘空间。", "tool_calls": [], "usage": {}}

        h2 = self._answer({"taskId": "ai_question", "answer": "不用选了，先帮我检查磁盘空间",
                           "answers": {}}, upstream_after)
        evs2 = sse_events(h2)
        self.assertTrue(evs2[0].get("resumed"))
        self.assertEqual(evs2[0].get("from"), "answer")
        self.assertEqual(evs2[-1]["state"], "DONE")
        msgs = captured[0]["messages"]
        tool_msgs = [m for m in msgs if m.get("role") == "tool"]
        self.assertTrue(any("先帮我检查磁盘空间" in str(m.get("content")) for m in tool_msgs), tool_msgs)
        task = self._task("ai_question")
        self.assertEqual(task["state"], "DONE")
        self.assertIsNone(task.get("pendingQuestion"))
        self.assertIn("[用户回答]", task.get("effectiveInput") or "")

    # ------------------------------------------------------------ 7. 审批拒绝 + 用户自由指示
    def test_approval_reject_reason_reaches_model(self):
        def upstream(base, api_key, payload, on_text=None, timeout=150):
            return {"content": "我来写入文件。",
                    "tool_calls": [tool_call("s1", "workspace.save",
                                             {"rel": "draft.txt", "content": "x", "dest": "work"})],
                    "usage": {}}

        h1 = self._run_chat(self._body("ai_reject", "写个草稿"), upstream)
        ap = by_type(sse_events(h1), "approval")[0]

        captured = []

        def after(base, api_key, payload, on_text=None, timeout=150):
            captured.append(payload)
            if on_text:
                on_text("明白，改为先写 README。")
            return {"content": "明白，改为先写 README。", "tool_calls": [], "usage": {}}

        h2 = self._approve({"taskId": "ai_reject", "approvalId": ap["approvalId"],
                            "argsHash": ap["argsHash"], "decision": "reject",
                            "reason": "不要写草稿，先改成写 README"}, after)
        evs2 = sse_events(h2)
        self.assertEqual(evs2[-1]["state"], "DONE")
        self.assertFalse((self.base / "work" / "draft.txt").exists(), "拒绝后不得落盘")
        tool_msgs = [m for m in captured[0]["messages"] if m.get("role") == "tool"]
        self.assertTrue(any("先改成写 README" in str(m.get("content")) for m in tool_msgs), tool_msgs)
        self.assertEqual(self._task("ai_reject")["state"], "DONE")

    # ------------------------------------------------------------ 8. 计划确认卡
    def test_plan_confirm_card_and_resume(self):
        plan = {"title": "打包发布流程", "summary": "三步走",
                "steps": ["清理构建", "编译 APK", "归档产物"]}

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            return {"content": "", "tool_calls": [tool_call("p1", "plan_confirm", plan)], "usage": {}}

        h1 = self._run_chat(self._body("ai_plan", "规划打包"), upstream)
        evs1 = sse_events(h1)
        plans = by_type(evs1, "plan")
        self.assertEqual(len(plans), 1)
        self.assertTrue(plans[0]["needsConfirm"])
        self.assertEqual(plans[0]["plan"]["steps"], plan["steps"])
        self.assertEqual(evs1[-1]["state"], "WAITING_INPUT")

        captured = []

        def after(base, api_key, payload, on_text=None, timeout=150):
            captured.append(payload)
            if on_text:
                on_text("计划已确认，开始执行。")
            return {"content": "计划已确认，开始执行。", "tool_calls": [], "usage": {}}

        h2 = self._answer({"taskId": "ai_plan", "answer": "确认执行，请按计划继续",
                           "answers": {}}, after)
        evs2 = sse_events(h2)
        self.assertTrue(evs2[0].get("resumed"))
        self.assertEqual(evs2[-1]["state"], "DONE")
        tool_msgs = [m for m in captured[0]["messages"] if m.get("role") == "tool"]
        self.assertTrue(any("确认计划" in str(m.get("content")) for m in tool_msgs), tool_msgs)
        self.assertIsNone(self._task("ai_plan").get("pendingPlan"))

    # ------------------------------------------------------------ 9. 多题拆轮「一次一问」
    def test_multi_questions_one_at_a_time(self):
        qs = [
            {"id": "q1", "question": "目标平台？", "options": ["Android", "Linux"], "selection_type": "single"},
            {"id": "q2", "question": "是否需要测试？", "options": ["要", "不要"], "selection_type": "single"},
        ]

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            return {"content": "", "tool_calls": [tool_call("m1", "ask_user", {"questions": qs})],
                    "usage": {}}

        h1 = self._run_chat(self._body("ai_multi", "做个小工具"), upstream)
        evs1 = sse_events(h1)
        q1 = by_type(evs1, "question")
        self.assertEqual(len(q1), 1)
        self.assertEqual(q1[0]["question"], "目标平台？")
        self.assertEqual(q1[0]["total"], 2)
        self.assertEqual(q1[0]["index"], 1)

        def no_upstream(base, api_key, payload, on_text=None, timeout=150):
            raise AssertionError("答完第一题不应调用模型")

        h2 = self._answer({"taskId": "ai_multi", "answer": "Android",
                           "answers": {"q1": "Android"}}, no_upstream)
        evs2 = sse_events(h2)
        q2 = by_type(evs2, "question")
        self.assertEqual(len(q2), 1)
        self.assertEqual(q2[0]["question"], "是否需要测试？")
        self.assertEqual(q2[0]["total"], 2)
        self.assertEqual(q2[0]["index"], 2)
        self.assertEqual(evs2[-1]["state"], "WAITING_ANSWER")

        captured = []

        def after(base, api_key, payload, on_text=None, timeout=150):
            captured.append(payload)
            if on_text:
                on_text("明白：Android，需要测试。")
            return {"content": "明白：Android，需要测试。", "tool_calls": [], "usage": {}}

        h3 = self._answer({"taskId": "ai_multi", "answer": "要", "answers": {"q2": "要"}}, after)
        evs3 = sse_events(h3)
        self.assertEqual(evs3[-1]["state"], "DONE")
        tool_msgs = [m for m in captured[0]["messages"] if m.get("role") == "tool"]
        body = str(tool_msgs[-1].get("content") if tool_msgs else "")
        self.assertIn("Android", body)
        self.assertIn("要", body)

    # ------------------------------------------------------------ 10. 并行只读工具卡成对
    def test_l0_parallel_batch_cards_emitted(self):
        rounds = {"n": 0}

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            rounds["n"] += 1
            if rounds["n"] == 1:
                return {"content": "我先并行看一下工作区。",
                        "tool_calls": [
                            tool_call("l1", "workspace.list", {"dest": "work"}),
                            tool_call("l2", "workspace.inspect", {"depth": 1}),
                        ], "usage": {}}
            if on_text:
                on_text("看完了。")
            return {"content": "看完了。", "tool_calls": [], "usage": {}}

        h = self._run_chat(self._body("ai_par", "看看工作区"), upstream)
        evs = sse_events(h)
        self.assertEqual(evs[-1]["state"], "DONE")
        starts = [e for e in by_type(evs, "cmd_log") if e.get("phase") == "start"]
        ends = [e for e in by_type(evs, "cmd_log") if e.get("phase") == "end"]
        self.assertEqual(len(starts), 2, "两个并行只读工具都要有 start，否则前端画不出卡")
        self.assertEqual(len(ends), 2)
        self.assertEqual({e["step"] for e in starts}, {e["step"] for e in ends})
        progs = [e for e in by_type(evs, "progress") if e.get("phase") == "l0_parallel"]
        self.assertTrue(progs)
        self.assertEqual(progs[-1]["percent"], 100)

    # ------------------------------------------------------------ 11. 静态协议对齐
    def test_frontend_covers_backend_event_types(self):
        backend_src = (ROOT / "app/src/main/java/com/linren/terminal/LinrenChatBackend.kt").read_text(encoding="utf-8")
        handled = {"text", "reasoning", "cmd_log", "approval", "question", "plan", "progress",
                   "artifacts", "artifact", "error", "done"}
        ignored = {"meta", "preview"}
        for t in handled:
            self.assertIn('"%s"' % t, backend_src, "前端未处理事件 %s" % t)
        # 后端实际发出的对话事件类型集合必须被「处理」或「明确忽略」，避免出现静默丢卡
        import re
        py_src = (AGENT_DIR / "linren_ai_chat.py").read_text(encoding="utf-8")
        emitted = set(re.findall(r'"type":\s*"([a-z_]+)"', py_src))
        unknown = emitted - handled - ignored - {"array", "boolean", "function", "integer", "object", "string"}
        self.assertFalse(unknown, "后端发出了前端不认识的事件类型：%s" % unknown)
        # 静态：恢复任务（重开 App 后）依赖 task_view 返回的 pendingQuestion / pendingApproval 字段
        waiting = {
            "taskId": "ai_wait", "sessionId": "default", "state": "WAITING_ANSWER",
            "pendingQuestion": {"question": "选哪个？", "options": ["A", "B"], "reply": "", "askedAt": 1},
        }
        view = ai_chat.task_view(waiting)
        self.assertEqual(view["state"], "WAITING_ANSWER")
        self.assertEqual(view["pendingQuestion"]["question"], "选哪个？")
        self.assertEqual(view["pendingQuestion"]["options"], ["A", "B"])


# ---------------------------------------------------------------------------
# 12. v1.0.33 真机回归：插件提问续答 / 命令框实时镜像 / 常驻头像 / 进度收纳
# ---------------------------------------------------------------------------

agent_mod = _load("linren_agent_scenarios_test", AGENT_DIR / "linren-agent.py")


class _AnswerHandlerStub:
    """只实现 /api/ai/answer 用到的 Handler 协作方法，验证路由不会调用不存在的方法。"""

    def __init__(self, authorized=True, base="http://127.0.0.1:9"):
        self.headers = _Headers({})
        self.authorized = authorized
        self.base = base
        self.json_calls = []
        self.proxy_calls = 0

    def _authorized(self, body=None):
        return self.authorized

    def _proxy_base(self):
        self.proxy_calls += 1
        return self.base

    def _json(self, obj, code=200):
        self.json_calls.append((obj, code))


class RealDeviceRegressionTests(unittest.TestCase):
    def test_ai_answer_route_uses_proxy_base_not_missing_method(self):
        """真机症状：提问后输入回答，直接报 unexpected end of stream。

        根因：_ai_answer 调用了不存在的 self._resolve_upstream_base(body)，
        do_POST 抛 AttributeError 后连接被直接关闭，连 HTTP 响应头都没有。
        """
        self.assertFalse(hasattr(agent_mod.Handler, "_resolve_upstream_base"))
        stub = _AnswerHandlerStub()
        called = {}

        def fake_handle_answer(handler, body, **kwargs):
            called.update(kwargs)
            called["body"] = body

        with mock.patch.dict(sys.modules, {"linren_ai_chat": ai_chat}):
            with mock.patch.object(ai_chat, "handle_answer", side_effect=fake_handle_answer):
                agent_mod.Handler._ai_answer(stub, {"taskId": "ai_x", "answer": "用插件"})
        self.assertEqual(stub.proxy_calls, 1, "必须通过 _proxy_base() 解析上游")
        self.assertEqual(called.get("base"), "http://127.0.0.1:9")
        self.assertEqual(called.get("body", {}).get("answer"), "用插件")

    def test_ai_answer_route_checks_auth_and_base_error(self):
        stub = _AnswerHandlerStub(authorized=False)
        with mock.patch.dict(sys.modules, {"linren_ai_chat": ai_chat}), \
                mock.patch.object(ai_chat, "handle_answer") as handle:
            agent_mod.Handler._ai_answer(stub, {"taskId": "ai_x"})
        handle.assert_not_called()
        self.assertEqual(stub.json_calls[-1][1], 401)

        stub2 = _AnswerHandlerStub(base=None)
        with mock.patch.dict(sys.modules, {"linren_ai_chat": ai_chat}), \
                mock.patch.object(ai_chat, "handle_answer") as handle2:
            agent_mod.Handler._ai_answer(stub2, {"taskId": "ai_x"})
        handle2.assert_not_called()
        self.assertEqual(stub2.proxy_calls, 1)

    def test_do_post_approve_branch_returns(self):
        src = (AGENT_DIR / "linren-agent.py").read_text(encoding="utf-8")
        self.assertIn('if path == "/api/ai/approve":\n            self._ai_approve(body)\n            return', src)

    def test_ai_commands_mirror_into_readonly_cmd_panel(self):
        backend = (ROOT / "app/src/main/java/com/linren/terminal/LinrenChatBackend.kt").read_text(encoding="utf-8")
        home = (ROOT / "app/src/main/java/com/linren/terminal/LinrenHome.kt").read_text(encoding="utf-8")
        # 后端在 cmd_log start/end 都写镜像
        self.assertIn("var onCmdLog", backend)
        self.assertIn('mirror?.invoke("cmd", "$ $cmd")', backend)
        self.assertIn('mirror.invoke(if (ok) "out" else "err"', backend)
        # 主页把镜像回调接到 appendCmd（切回主线程），恢复任务流也镜像
        self.assertIn("sess.onCmdLog = { kind, text ->", home)
        self.assertIn("scope.launch { appendCmd(kind, text) }", home)
        self.assertIn('appendCmd("cmd", "$ $cmd")', home)

    def test_avatar_is_persistent_and_redrawn(self):
        rows = (ROOT / "ai-elements-ui/src/main/kotlin/dev/ai/elements/ui/chat/AssistantRows.kt").read_text(encoding="utf-8")
        conv = (ROOT / "ai-elements-ui/src/main/kotlin/dev/ai/elements/ui/chat/Conversation.kt").read_text(encoding="utf-8")
        avatar = (ROOT / "ai-elements-ui/src/main/kotlin/dev/ai/elements/ui/chat/AssistantAvatar.kt").read_text(encoding="utf-8")
        self.assertIn("if (row.first)", rows)
        self.assertIn("AssistantAvatar(", rows)
        self.assertNotIn("LoadingIndicator", conv, "待答态只留 AI 头像，不再叠第二个蓝色转圈")
        self.assertIn("AssistantAvatar(active = true", conv)
        # 新头像用 Canvas 重绘：花瓣 + 四角星 + 小星，不再用 MaterialShapes + AutoAwesome 三颗小星
        self.assertIn("scallopPath", avatar)
        self.assertIn("sparklePath", avatar)
        self.assertNotIn("AutoAwesome", avatar)

    def test_progress_and_tool_cards_collapse_by_default(self):
        wf = (ROOT / "ai-elements-ui/src/main/kotlin/dev/ai/elements/ui/chat/Workflow.kt").read_text(encoding="utf-8")
        dp = (ROOT / "ai-elements-ui/src/main/kotlin/dev/ai/elements/ui/chat/DataParts.kt").read_text(encoding="utf-8")
        tool = (ROOT / "ai-elements-ui/src/main/kotlin/dev/ai/elements/ui/chat/ToolCall.kt").read_text(encoding="utf-8")
        self.assertIn("initiallyOpen: Boolean = false", wf)
        self.assertIn("rememberSaveable(stateKey)", wf)
        self.assertIn("stateKey = part.id", dp)
        self.assertIn("rememberSaveable(part.id, focused) { mutableStateOf(focused) }", tool, "命令卡保持默认收起")


if __name__ == "__main__":
    unittest.main()

