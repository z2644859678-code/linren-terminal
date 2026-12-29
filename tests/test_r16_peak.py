"""R16-04：峰值红线拒绝续聊、交接文件生成/读取与 budget_guard 日志。"""

import http.server
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "app/src/main/assets/linren/agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

from core.config import Config  # noqa: E402
from core.context import events, guardrails  # noqa: E402
from core.context.context_builder import ContextBuilder  # noqa: E402
from core.context.resource_index import ResourceIndex  # noqa: E402
from core.context.resource_reader import ResourceReader  # noqa: E402
from core.context.runtime import build_core, prepare_chat_request  # noqa: E402
from core.context.token_counter import TokenCounter  # noqa: E402
from core.tasks.task_store import TaskStore  # noqa: E402
from core.tasks.workspace import TaskWorkspace  # noqa: E402


class PeakGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        (self.home / "work").mkdir(parents=True)
        (self.home / "inbox").mkdir(parents=True)
        self.cfg = Config(home=self.home, env={"LINREN_HOME": str(self.home)})
        self.store = TaskStore(self.cfg)
        self.ws = TaskWorkspace(self.cfg, self.store)
        self.reader = ResourceReader(self.cfg, ResourceIndex(self.cfg))
        self.store.create("峰值保护任务", ["不要删历史"], task_id="tp",
                          meta={"kind": "main", "session_id": "tp"})
        self.store.update("tp", open_items=["整理交接"])
        self.ws.save_snapshot("tp", {
            "decisions": ["已确认：保留原始日志"],
            "failures": ["上次失败：磁盘已满"],
            "paths": ["work/logs.tar.gz"],
            "next_steps": ["完成归档后写报告"],
            "dialogue": [],
        })
        good, ref, err = self.ws.save_output(
            "tp", content="工具输出原文示例\n", source="exec",
            metadata={"exit_code": 0, "summary": "命令执行成功摘要"})
        self.assertTrue(good, err)
        self.output_path = ref["path"]

    def tearDown(self):
        self.tmp.cleanup()

    def _baseline_tokens(self):
        builder = ContextBuilder(self.store, self.ws, self.reader,
                                 TokenCounter(), self.cfg)
        good, built, err = builder.build("tp", "继续")
        self.assertTrue(good, err)
        return built["token_estimate"]

    def test_peak_exceeded_soft_continues_and_writes_handoff(self):
        baseline = self._baseline_tokens()
        threshold = baseline + 400
        cfg_peak = Config(home=self.home, env={"LINREN_HOME": str(self.home)},
                          context_budget={"always": 800, "task_working_set": 4000,
                                          "max_request": 8000, "warn_median": 60000,
                                          "reject_peak": threshold})
        core = build_core(cfg_peak)
        # 长输入使上下文峰值越过 reject_peak：不再拒绝运行，自动写交接文件并清零水位继续
        good, prep, err = prepare_chat_request(cfg_peak, {"linren": {
            "kind": "main", "task_id": "tp", "session_id": "tp",
            "user_input": "长" * 600}}, core)
        self.assertTrue(good, err)
        self.assertIsNotNone(prep)
        # 交接文件仍会生成备查
        handoff = self.home / "tasks/tp/handoff.md"
        self.assertTrue(handoff.is_file())
        text = handoff.read_text(encoding="utf-8")
        for needle in ("峰值保护任务", "不要删历史", "整理交接",
                       "已确认：保留原始日志", "上次失败：磁盘已满",
                       "work/logs.tar.gz", "完成归档后写报告",
                       "命令执行成功摘要", self.output_path):
            self.assertIn(needle, text)
        # 日志记录了峰值事件，但动作是自动压缩继续而非阻断
        evs = [e for e in events.read_events(cfg_peak, event="budget_guard")
               if e.get("rule") == "peak"]
        self.assertGreaterEqual(len(evs), 1)
        ev = evs[0]
        self.assertEqual(ev["action"], "compress")
        self.assertEqual(ev["task_id"], "tp")
        # 同任务继续也能正常构建，不再被永久锁死
        good2, p2, err2 = prepare_chat_request(cfg_peak, {"linren": {
            "kind": "main", "task_id": "tp", "session_id": "tp",
            "user_input": "继续"}}, core)
        self.assertTrue(good2, err2)
        self.assertIsNotNone(p2)

    def test_peak_check_helper_requires_default_or_configured_limit(self):
        # 默认 reject_peak=100000：小峰值不触发；超阈值触发
        self.assertFalse(guardrails.check_peak(self.cfg, 100000)["exceeded"])
        self.assertTrue(guardrails.check_peak(self.cfg, 100001)["exceeded"])
        cfg_zero = Config(home=self.home, env={"LINREN_HOME": str(self.home)},
                          context_budget={"reject_peak": 0})
        self.assertEqual(cfg_zero.reject_peak, 100000)
        self.assertFalse(guardrails.check_peak(cfg_zero, 5000)["exceeded"])


class FakeUpstream(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        self.rfile.read(length)
        out = json.dumps({
            "choices": [{"message": {"role": "assistant", "content": "收到。"}}],
            "usage": {"prompt_tokens": 100},
        }, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


class AgentPeakIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        (self.home / "work").mkdir(parents=True)
        (self.home / "inbox").mkdir(parents=True)
        (self.home / "config").mkdir(parents=True)
        (self.home / "config" / "context.json").write_text(json.dumps({
            "context_budget": {"max_request": 8000, "warn_median": 60000,
                               "reject_peak": 1700},
        }), encoding="utf-8")
        self.up = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeUpstream)
        self.up_port = self.up.server_address[1]
        threading.Thread(target=self.up.serve_forever, daemon=True).start()
        self._old_env = dict(os.environ)
        os.environ["LINREN_HOME"] = str(self.home)
        os.environ["LINREN_UPSTREAM"] = "http://127.0.0.1:%d" % self.up_port
        os.environ["HUSK_LINREN_TOKEN"] = "r16-peak-token"
        spec = importlib.util.spec_from_file_location("linren_agent_r16_04", AGENT_DIR / "linren-agent.py")
        self.agent = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.agent)
        self.srv = self.agent.ThreadingHTTPServer(("127.0.0.1", 0), self.agent.Handler)
        self.port = self.srv.server_address[1]
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        self.up.shutdown()
        self.up.server_close()
        os.environ.clear()
        os.environ.update(self._old_env)
        self.tmp.cleanup()

    def post(self, body):
        req = urllib.request.Request(
            "http://127.0.0.1:%d/v1/chat/completions" % self.port,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Linren-Token": "r16-peak-token"},
            method="POST")
        try:
            with urllib.request.urlopen(req, timeout=15) as res:
                return res.status, json.loads(res.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_agent_peak_soft_continues_same_task(self):
        status, data = self.post({"model": "m", "linren": {
            "kind": "main", "task_id": "sess_peak", "session_id": "sess_peak",
            "user_input": "长" * 600}})
        self.assertEqual(status, 200, data)
        self.assertEqual(data["choices"][0]["message"]["content"], "收到。")
        self.assertTrue((self.home / "tasks/sess_peak/handoff.md").is_file())
        # 同任务继续 → 同样可以运行（不因峰值被拒）
        status2, data2 = self.post({"model": "m", "linren": {
            "kind": "main", "task_id": "sess_peak", "session_id": "sess_peak",
            "user_input": "继续"}})
        self.assertEqual(status2, 200, data2)
        # 新任务 → 200
        status3, data3 = self.post({"model": "m", "linren": {
            "kind": "main", "task_id": "sess_new", "session_id": "sess_new",
            "user_input": "新任务"}})
        self.assertEqual(status3, 200, data3)
        self.assertEqual(data3["choices"][0]["message"]["content"], "收到。")
        cfg = Config.load(home=self.home, env={"LINREN_HOME": str(self.home)})
        peak_events = [e for e in events.read_events(cfg, event="budget_guard")
                       if e.get("rule") == "peak"]
        self.assertGreaterEqual(len(peak_events), 1)
        self.assertTrue(all(e.get("action") == "compress" for e in peak_events))


if __name__ == "__main__":
    unittest.main()
