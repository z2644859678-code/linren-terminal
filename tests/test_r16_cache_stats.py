"""R16-02：缓存命中统计、滑动窗口、精确/估算 usage 与日志事件测试。"""

import http.server
import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "app/src/main/assets/linren/agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

from core.config import Config  # noqa: E402
from core.context import cache_stats, events  # noqa: E402
from core.context.context_builder import ContextBuilder  # noqa: E402
from core.context.resource_index import ResourceIndex  # noqa: E402
from core.context.resource_reader import ResourceReader  # noqa: E402
from core.context.runtime import (  # noqa: E402
    build_core, prepare_chat_request, record_chat_turn, record_model_response,
)
from core.context.token_counter import TokenCounter  # noqa: E402
from core.tasks.task_store import TaskStore  # noqa: E402
from core.tasks.workspace import TaskWorkspace  # noqa: E402


class CacheStatsTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        (self.home / "work").mkdir(parents=True)
        (self.home / "inbox").mkdir(parents=True)
        (self.home / "work" / "notes.md").write_text("缓存统计测试资源\n", encoding="utf-8")
        self.cfg = Config(home=self.home, env={"LINREN_HOME": str(self.home)})

    def tearDown(self):
        self.tmp.cleanup()

    def _prep(self, core, task_id, text):
        body = {"linren": {
            "kind": "main", "task_id": task_id, "session_id": task_id,
            "user_input": text,
        }}
        good, prep, err = prepare_chat_request(self.cfg, body, core)
        self.assertTrue(good, err)
        good, _rec, rerr = record_chat_turn(
            self.cfg, task_id, prep["user_input"], "回答：" + text)
        self.assertTrue(good, rerr)
        return prep

    def test_ten_rounds_same_task_and_three_task_switches(self):
        core = build_core(self.cfg)
        prep0 = self._prep(core, "stable_t", "第 0 轮")
        record_model_response(self.cfg, prep0, response=None)
        hashes = [prep0["cache"]["static_prefix_hash"]]
        static_tokens = prep0["cache"]["static_prefix_tokens"]
        self.assertGreater(static_tokens, 0)
        for i in range(1, 10):
            prep = self._prep(core, "stable_t", "第 %d 轮" % i)
            hashes.append(prep["cache"]["static_prefix_hash"])
            record_model_response(self.cfg, prep, response=None)
        self.assertEqual(len(set(hashes)), 1)
        good, stats, err = cache_stats.get_cache_stats(self.cfg)
        self.assertTrue(good, err)
        self.assertEqual(stats["total_requests"], 10)
        self.assertEqual(stats["cache_hit_requests"], 9)
        self.assertEqual(stats["cache_miss_requests"], 1)
        self.assertEqual(stats["hit_rate"], 0.9)
        self.assertEqual(stats["cache_read_tokens"], 9 * static_tokens)
        self.assertEqual(stats["cache_write_tokens"], static_tokens)
        self.assertGreater(stats["estimated_saving_tokens"], 0)
        self.assertEqual(stats["static_prefix_hash"], hashes[0])
        # 3 次任务切换：静态区不变 → 继续命中
        for tid in ("switch_a", "switch_b", "switch_c"):
            prep = self._prep(core, tid, "切换后的任务")
            self.assertEqual(prep["cache"]["static_prefix_hash"], hashes[0])
            record_model_response(self.cfg, prep, response=None)
        good, stats2, _ = cache_stats.get_cache_stats(self.cfg)
        self.assertTrue(good)
        self.assertEqual(stats2["total_requests"], 13)
        self.assertEqual(stats2["cache_hit_requests"], 12)
        self.assertEqual(stats2["cache_miss_requests"], 1)
        self.assertAlmostEqual(stats2["hit_rate"], round(12 / 13, 4))
        # 日志：1 次 cache_miss + 12 次 cache_hit
        self.assertEqual(len(events.read_events(self.cfg, event="cache_miss")), 1)
        self.assertEqual(len(events.read_events(self.cfg, event="cache_hit")), 12)
        ev = events.read_events(self.cfg, event="cache_hit")[-1]
        for key in ("ts", "task_id", "trace_id", "static_prefix_hash",
                    "prompt_tokens", "cached_tokens", "cache_write_tokens", "hit"):
            self.assertIn(key, ev)
        # CLI 接口 context/cache_stats
        env = dict(os.environ)
        env["LINREN_HOME"] = str(self.home)
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        proc = subprocess.run(
            [sys.executable, str(AGENT_DIR / "linren"), "context", "cache_stats", "--json"],
            capture_output=True, text=True, env=env, timeout=20)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        out = json.loads(proc.stdout)
        self.assertTrue(out["ok"])
        self.assertEqual(out["data"]["hit_rate"], stats2["hit_rate"])
        self.assertEqual(out["data"]["total_requests"], 13)

    def test_exact_usage_json_and_sse(self):
        deepseek = {
            "choices": [{"message": {"content": "ok"}}],
            "usage": {"prompt_tokens": 1000, "completion_tokens": 20,
                      "prompt_cache_hit_tokens": 800, "prompt_cache_miss_tokens": 200},
        }
        usage = cache_stats.extract_usage(deepseek)
        self.assertTrue(usage["exact_cache"])
        self.assertEqual(usage["cached_tokens"], 800)
        self.assertEqual(usage["cache_write_tokens"], 200)
        self.assertEqual(usage["prompt_tokens"], 1000)
        sample = cache_stats.record_response(
            self.cfg, trace_id="tr1", task_id="tu", kind="main",
            static_prefix_hash="h1", static_tokens=300, token_estimate=1200,
            response=deepseek)
        self.assertTrue(sample["hit"])
        self.assertTrue(sample["exact"])
        self.assertEqual(sample["cached_tokens"], 800)
        # 命中价约为未命中输入 3%（SAVING_RATIO=0.97），不再是旧的 0.9
        self.assertEqual(sample["estimated_saving_tokens"], int(round(800 * 0.97)))
        # OpenAI prompt_tokens_details 格式
        openai = {"usage": {"prompt_tokens": 500,
                            "prompt_tokens_details": {"cached_tokens": 350}}}
        u2 = cache_stats.extract_usage(openai)
        self.assertEqual(u2["cached_tokens"], 350)
        self.assertTrue(u2["exact_cache"])
        # SSE 最后一个 data 事件带 usage
        sse = (
            'data: {"choices":[{"delta":{"content":"a"}}],"usage":null}\n\n'
            'data: {"choices":[],"usage":{"prompt_tokens":200,'
            '"prompt_cache_hit_tokens":150,"prompt_cache_miss_tokens":50}}\n\n'
            'data: [DONE]\n\n'
        )
        u3 = cache_stats.extract_usage(sse)
        self.assertEqual(u3["cached_tokens"], 150)
        self.assertEqual(u3["cache_write_tokens"], 50)
        self.assertTrue(u3["exact_cache"])
        # 无 usage 时回退到静态前缀估算
        sample2 = cache_stats.record_response(
            self.cfg, trace_id="tr2", task_id="tu", kind="main",
            static_prefix_hash="h1", static_tokens=300, token_estimate=500,
            response={"choices": []})
        self.assertFalse(sample2["exact"])
        self.assertTrue(sample2["hit"])
        self.assertEqual(sample2["cached_tokens"], 300)
        good, stats, _ = cache_stats.get_cache_stats(self.cfg)
        self.assertTrue(good)
        self.assertEqual(stats["total_requests"], 2)
        self.assertFalse(stats["exact"])

    def test_corrupt_state_rebuilds_and_window_limits(self):
        path = self.cfg.context_cache_stats_file
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{broken json", encoding="utf-8")
        good, stats, _ = cache_stats.get_cache_stats(self.cfg)
        self.assertTrue(good)
        self.assertTrue(stats["rebuilt_from_corrupt"])
        self.assertEqual(stats["total_requests"], 0)
        cfg_small = Config(home=self.home, env={"LINREN_HOME": str(self.home)},
                           cache_stats_window=3)
        for i in range(5):
            cache_stats.record_response(
                cfg_small, trace_id="w%d" % i, task_id="tw", kind="main",
                static_prefix_hash="same", static_tokens=100,
                token_estimate=100 + i, response=None)
        good, stats2, _ = cache_stats.get_cache_stats(cfg_small)
        self.assertTrue(good)
        self.assertEqual(stats2["total_requests"], 3)
        self.assertEqual(stats2["window"], 3)
        # 配置为 0/非法时回落安全默认 100
        self.assertEqual(Config(home=self.home, cache_stats_window=0).cache_stats_window, 100)
        self.assertEqual(Config(home=self.home, cache_stats_window="bad").cache_stats_window, 100)

    def test_static_prefix_changed_alert_and_expected_env_rebuild(self):
        core = build_core(self.cfg)
        prep1 = self._prep(core, "td", "第一问")
        self.assertTrue(events.read_events(self.cfg, event="static_prefix_changed") == [])
        # 意外变化：静态区内容被改动且无环境表重建原因 → 告警
        core["builder"].capability_table_text += "\n意外追加内容"
        prep2 = self._prep(core, "td", "第二问")
        self.assertNotEqual(prep1["cache"]["static_prefix_hash"],
                            prep2["cache"]["static_prefix_hash"])
        alerts = [e for e in events.read_events(self.cfg, event="static_prefix_changed")
                  if e.get("alert") is True]
        self.assertEqual(len(alerts), 1, alerts)
        self.assertEqual(alerts[0]["reason"], "unexpected")
        # 目录变化只进尾部环境快照：static_prefix_hash 保持不变（不产生 static_prefix_changed）
        core2 = build_core(self.cfg)
        prep3 = self._prep(core2, "td", "第三问")
        changed_before = len(events.read_events(self.cfg, event="static_prefix_changed"))
        (self.home / "work" / "newdir").mkdir()
        prep4 = self._prep(core2, "td", "第四问")
        self.assertEqual(prep3["cache"]["static_prefix_hash"],
                         prep4["cache"]["static_prefix_hash"])
        self.assertEqual(len(events.read_events(self.cfg, event="env_table_rebuild")), 1)
        self.assertEqual(len(events.read_events(self.cfg, event="static_prefix_changed")),
                         changed_before)
        state4 = [m for m in prep4["messages"]
                  if str(m.get("content") or "").startswith("【任务工作集】")][0]
        self.assertIn("newdir", state4["content"])


class FakeUpstream(http.server.BaseHTTPRequestHandler):
    requests = []

    def log_message(self, *args):
        pass

    def do_POST(self):
        length = int(self.headers.get("Content-Length", "0") or 0)
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw.decode("utf-8"))
        except Exception:  # noqa: BLE001
            body = {}
        FakeUpstream.requests.append(body)
        out = json.dumps({
            "choices": [{"message": {"role": "assistant", "content": "收到。"}}],
            "usage": {"prompt_tokens": 900, "completion_tokens": 5,
                      "prompt_cache_hit_tokens": 700, "prompt_cache_miss_tokens": 200},
        }, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


class AgentCacheStatsIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        (self.home / "work").mkdir(parents=True)
        (self.home / "inbox").mkdir(parents=True)
        FakeUpstream.requests = []
        self.up = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeUpstream)
        self.up_port = self.up.server_address[1]
        threading.Thread(target=self.up.serve_forever, daemon=True).start()
        self._old_env = dict(os.environ)
        os.environ["LINREN_HOME"] = str(self.home)
        os.environ["LINREN_UPSTREAM"] = "http://127.0.0.1:%d" % self.up_port
        os.environ["HUSK_LINREN_TOKEN"] = "r16-test-token"
        spec = importlib.util.spec_from_file_location("linren_agent_r16", AGENT_DIR / "linren-agent.py")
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
            headers={"Content-Type": "application/json", "X-Linren-Token": "r16-test-token"},
            method="POST")
        with urllib.request.urlopen(req, timeout=15) as res:
            return res.status, json.loads(res.read().decode("utf-8"))

    def test_agent_records_usage_into_cache_stats_and_events(self):
        for i in range(2):
            status, data = self.post({"model": "m", "linren": {
                "kind": "main", "task_id": "sess_r16", "session_id": "sess_r16",
                "user_input": "第 %d 问" % i}})
            self.assertEqual(status, 200, data)
        cfg = Config.load(home=self.home, env={"LINREN_HOME": str(self.home)})
        good, stats, err = cache_stats.get_cache_stats(cfg)
        self.assertTrue(good, err)
        self.assertEqual(stats["total_requests"], 2)
        self.assertEqual(stats["cache_read_tokens"], 1400)
        self.assertEqual(stats["cache_write_tokens"], 400)
        self.assertTrue(stats["exact"])
        self.assertEqual(stats["hit_rate"], 1.0)
        self.assertEqual(len(events.read_events(cfg, event="cache_hit")), 2)
        self.assertEqual(len(events.read_events(cfg, event="env_table_rebuild")), 0)


if __name__ == "__main__":
    unittest.main()
