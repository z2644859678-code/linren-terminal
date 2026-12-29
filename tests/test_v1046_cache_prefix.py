# -*- coding: utf-8 -*-
"""v1.0.46 DeepSeek 前缀缓存定向优化 + 省 token 回归：

  1) 静态前缀（SYSTEM_PROMPT + 能力表 + 常驻环境表常量 + 固定约定）放在消息最开头，
     跨任务/跨轮字节一致且 ≥1000 token；任务工作集/环境快照/资源移到历史之后的尾部状态块；
  2) 消息历史只追加不改写（上下文未超预算时，始终是上一轮 payload 的严格前缀）；
  3) _trim_round_context 滞回式一次性压缩：超预算一次压到 ~60% 低水位，之后多轮不再改写前缀；
  4) 刚执行完的超长工具参数（整份 HTML/脚本）立即省略，不改已发送过的历史、不重复携带；
  5) stream_options.include_usage 上报真实缓存命中用量，兼容层不支持时自动去掉重试。
"""
import importlib.util
import io
import json
import sys
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = ROOT / "app/src/main/assets/linren/agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ai_chat = _load("linren_ai_chat_v1046", AGENT_DIR / "linren_ai_chat.py")
ws = _load("linren_workspace_v1046", AGENT_DIR / "linren_workspace.py")

from core.config import Config  # noqa: E402
from core.context import prompts  # noqa: E402
from core.context.context_builder import ContextBuilder  # noqa: E402
from core.context.resource_index import ResourceIndex  # noqa: E402
from core.context.resource_reader import ResourceReader  # noqa: E402
from core.context.runtime import build_core, prepare_chat_request, record_chat_turn  # noqa: E402
from core.context.token_counter import TokenCounter  # noqa: E402
from core.provider import openai_compat  # noqa: E402
from core.tasks.task_store import TaskStore  # noqa: E402
from core.tasks.workspace import TaskWorkspace  # noqa: E402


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
        self.sent_headers = []

    def _authorized(self, body=None):
        return self.authorized

    def _cors(self):
        pass

    def _json(self, obj, code=200):
        self.json_calls.append((obj, code))

    def send_response(self, code):
        pass

    def send_header(self, k, v):
        self.sent_headers.append((k, v))

    def end_headers(self):
        pass


class StaticPrefixLayoutTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        (self.home / "work").mkdir(parents=True)
        (self.home / "inbox").mkdir(parents=True)
        (self.home / "work" / "notes.md").write_text("稳定资源正文", encoding="utf-8")
        self.cfg = Config(home=self.home, env={"LINREN_HOME": str(self.home)})
        self.core = build_core(self.cfg)
        self.builder = self.core["builder"]

    def tearDown(self):
        self.tmp.cleanup()

    def test_static_prefix_is_constant_and_over_1000_tokens(self):
        static = self.builder._compose_static("main")
        self.assertTrue(static.startswith(prompts.SYSTEM_PROMPT))
        self.assertIn(prompts.ENV_TABLE, static)
        # DeepSeek 前缀缓存门槛：固定前缀需超过 1000 token（实际含工具定义约 4k+）
        self.assertGreaterEqual(TokenCounter().count_text(static), 1000)
        # 静态区不得混入易变内容
        for volatile in ("【任务工作集】", "dirs=", "notes.md", "会话=", "执行策略="):
            self.assertNotIn(volatile, static)

    def test_working_set_and_env_snapshot_move_to_tail_state_block(self):
        self.builder.tasks.create("前缀布局任务", ["不要删文件"], task_id="tlay")
        self.ws_attach = TaskWorkspace(self.cfg, self.builder.tasks)
        self.ws_attach.save_snapshot("tlay", {"dialogue": [
            {"role": "user", "content": "旧提问"},
            {"role": "assistant", "content": "旧回答"},
        ]})
        good, built, err = self.builder.build("tlay", "本轮问题")
        self.assertTrue(good, err)
        msgs = built["messages"]
        static = self.builder._compose_static("main")
        self.assertEqual(msgs[0], {"role": "system", "content": static})
        # 历史在静态区之后原样保留
        self.assertEqual(msgs[1], {"role": "user", "content": "旧提问"})
        self.assertEqual(msgs[2], {"role": "assistant", "content": "旧回答"})
        # 尾部状态块：任务工作集 + 环境快照 + 资源摘要
        state = msgs[3]["content"]
        self.assertTrue(state.startswith("【任务工作集】"))
        for needle in ("前缀布局任务", "不要删文件", "【运行环境快照】", "【常驻环境表】", "dirs="):
            self.assertIn(needle, state)
        # 本轮输入保持最后一条
        self.assertEqual(msgs[-1], {"role": "user", "content": "本轮问题"})
        self.assertEqual(len(msgs), 5)

    def test_cross_turn_static_and_old_history_stay_byte_identical(self):
        def ask(uid, text):
            good, prep, err = prepare_chat_request(self.cfg, {"linren": {
                "kind": "main", "task_id": "tconv", "session_id": "tconv",
                "user_input": text}}, self.core)
            self.assertTrue(good, err)
            return prep

        p1 = ask("u1", "第一问")
        record_chat_turn(self.cfg, "tconv", "第一问", "第一答")
        p2 = ask("u2", "第二问")
        record_chat_turn(self.cfg, "tconv", "第二问", "第二答")
        p3 = ask("u3", "第三问")
        # 静态前缀跨轮字节一致（缓存可复用）
        self.assertEqual(p1["messages"][0], p2["messages"][0])
        self.assertEqual(p2["messages"][0], p3["messages"][0])
        self.assertEqual(p1["cache"]["static_prefix_hash"], p3["cache"]["static_prefix_hash"])
        # 旧历史保持为前缀：p2 的系统+第一问+第一答 = p3 的第 1..3 条
        self.assertEqual(p2["messages"][1:3], p3["messages"][1:3])
        self.assertEqual(p3["messages"][3], {"role": "user", "content": "第二问"})
        self.assertEqual(p3["messages"][4], {"role": "assistant", "content": "第二答"})
        # 目录/目标变化只出现在尾部状态块
        (self.home / "work" / "new_file.txt").write_text("x", encoding="utf-8")
        p4 = ask("u4", "第四问")
        self.assertEqual(p4["messages"][0], p3["messages"][0])
        self.assertIn("new_file.txt", p4["messages"][-2]["content"])
        self.assertNotIn("new_file.txt", p4["messages"][0]["content"])


class TrimHysteresisTests(unittest.TestCase):
    def _messages_with_rounds(self, n_rounds=12, tool_chars=4000):
        msgs = [{"role": "system", "content": "S" * 2000},
                {"role": "user", "content": "做一个大任务"}]
        for i in range(n_rounds):
            msgs.append({"role": "assistant", "content": "",
                         "tool_calls": [{"id": "c%d" % i, "type": "function",
                                         "function": {"name": "exec",
                                                      "arguments": json.dumps({"cmd": "echo %d" % i})}}]})
            msgs.append({"role": "tool", "tool_call_id": "c%d" % i, "name": "exec",
                         "content": ("out%d-" % i) + "x" * tool_chars})
        return msgs

    def test_compaction_runs_once_and_targets_low_watermark(self):
        task = {"contextBudgetTokens": 12000}
        msgs = self._messages_with_rounds(12, 3000)
        before = [dict(m) for m in msgs]
        stats = ai_chat._trim_round_context(msgs, task)
        self.assertTrue(stats["compacted"])
        self.assertGreater(stats["trimmed"], 0)
        self.assertLessEqual(stats["afterTokens"], 12000)
        self.assertLessEqual(stats["afterTokens"], int(12000 * 0.60) + 500)
        # 第一次压缩确实改写了老消息
        self.assertNotEqual(before, msgs)
        # 压完后再来一小轮（仍在预算内）：不再改写任何历史
        msgs.append({"role": "assistant", "content": "", "tool_calls": [
            {"id": "n1", "type": "function",
             "function": {"name": "exec", "arguments": '{"cmd":"echo new"}'}}]})
        msgs.append({"role": "tool", "tool_call_id": "n1", "name": "exec",
                     "content": "small output"})
        snapshot = json.dumps(msgs, ensure_ascii=False, sort_keys=True)
        stats2 = ai_chat._trim_round_context(msgs, task)
        self.assertFalse(stats2["compacted"])
        self.assertEqual(stats2["trimmed"], 0)
        self.assertEqual(json.dumps(msgs, ensure_ascii=False, sort_keys=True), snapshot)

    def test_under_budget_never_touches_messages(self):
        task = {"contextBudgetTokens": 32000}
        msgs = self._messages_with_rounds(2, 100)
        snapshot = json.dumps(msgs, ensure_ascii=False, sort_keys=True)
        stats = ai_chat._trim_round_context(msgs, task)
        self.assertFalse(stats["compacted"])
        self.assertEqual(stats["trimmed"], 0)
        self.assertEqual(stats["beforeTokens"], stats["afterTokens"])
        self.assertEqual(json.dumps(msgs, ensure_ascii=False, sort_keys=True), snapshot)


class FreshToolArgsTests(unittest.TestCase):
    def test_large_fresh_args_omitted_without_touching_old_history(self):
        old_call = {"role": "assistant", "content": "", "tool_calls": [
            {"id": "old", "type": "function",
             "function": {"name": "workspace.save",
                          "arguments": json.dumps({"rel": "a.html", "content": "o" * 5000},
                                                  ensure_ascii=False)}}]}
        fresh_call = {"role": "assistant", "content": "", "tool_calls": [
            {"id": "new", "type": "function",
             "function": {"name": "workspace.save",
                          "arguments": json.dumps({"rel": "b.html", "content": "n" * 3000},
                                                  ensure_ascii=False)}}]}
        msgs = [{"role": "user", "content": "写页面"}, old_call,
                {"role": "tool", "tool_call_id": "old", "content": "ok"}, fresh_call,
                {"role": "tool", "tool_call_id": "new", "content": "ok"}]
        old_before = json.dumps(old_call, ensure_ascii=False, sort_keys=True)
        idx = ai_chat._compact_fresh_tool_args(msgs)
        self.assertEqual(idx, 3)
        compacted = json.loads(msgs[3]["tool_calls"][0]["function"]["arguments"])
        self.assertTrue(compacted.get("_omitted"))
        # 保留关键参数与短预览：模型知道写过哪个文件，不必重做
        self.assertEqual(compacted.get("rel"), "b.html")
        self.assertEqual(compacted.get("_size"), len(json.dumps({"rel": "b.html", "content": "n" * 3000}, ensure_ascii=False)))
        self.assertEqual(list(compacted.get("_preview", {}).keys()), ["content"])
        self.assertNotIn("n" * 300, msgs[3]["tool_calls"][0]["function"]["arguments"])
        # 已发送过的旧历史前缀一个字节都不改（否则前缀缓存失效）
        self.assertEqual(json.dumps(msgs[1], ensure_ascii=False, sort_keys=True), old_before)
        # 幂等：再次调用不计数
        self.assertEqual(ai_chat._compact_fresh_tool_args(msgs), 0)

    def test_small_args_kept(self):
        call = {"role": "assistant", "content": "", "tool_calls": [
            {"id": "s1", "type": "function",
             "function": {"name": "exec", "arguments": '{"cmd":"ls"}'}}]}
        msgs = [call, {"role": "tool", "tool_call_id": "s1", "content": "ok"}]
        self.assertEqual(ai_chat._compact_fresh_tool_args(msgs), 0)
        self.assertEqual(msgs[0]["tool_calls"][0]["function"]["arguments"], '{"cmd":"ls"}')


class _FakeResp:
    def __init__(self, body):
        self._body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        self.headers = {"Content-Type": "application/json"}

    def read(self):
        return self._body

    def close(self):
        pass


class _FakeRequest:
    def __init__(self, data):
        self.data = data

    def get_full_url(self):
        return "http://upstream.invalid/v1/chat/completions"

    def get_header(self, key, default=None):
        return default


class StreamOptionsTests(unittest.TestCase):
    def test_payload_requests_usage_in_stream_and_falls_back_when_unsupported(self):
        sent = []

        def fake_urlopen(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            sent.append(body)
            if "stream_options" in body:
                raise urllib.error.HTTPError(
                    req.get_full_url(), 400, "Bad Request",
                    {"Content-Type": "application/json"}, io.BytesIO(
                        json.dumps({"error": {"message": "Unrecognized request argument: stream_options"}}).encode()))
            return _FakeResp({"choices": [{"message": {"content": "好"}}],
                              "usage": {"prompt_tokens": 10, "completion_tokens": 1}})

        with mock.patch.object(openai_compat.urllib.request, "urlopen", side_effect=fake_urlopen):
            out = openai_compat.stream_chat(
                "http://upstream.invalid/v1", "k",
                {"model": "m", "stream": True, "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(out["content"], "好")
        self.assertEqual(len(sent), 2)
        self.assertEqual(sent[0]["stream_options"], {"include_usage": True})
        self.assertNotIn("stream_options", sent[1])

    def test_stream_usage_cached_tokens_parsed_from_sse(self):
        """include_usage 后 DeepSeek SSE 尾部 usage 带 prompt_cache_hit_tokens，能落缓存统计。"""
        sse = (
            'data: {"choices":[{"delta":{"content":"好"}}]}\n\n'
            'data: {"choices":[],"usage":{"prompt_tokens":1000,"completion_tokens":5,'
            '"prompt_cache_hit_tokens":900,"prompt_cache_miss_tokens":100}}\n\n'
            'data: [DONE]\n\n'
        ).encode("utf-8")

        class res:
            pass

        class SSE(res):
            def __init__(self):
                self.headers = {"Content-Type": "text/event-stream"}
                self._lines = sse.splitlines(keepends=True)

            def __iter__(self):
                return iter(self._lines)

            def close(self):
                pass

        with mock.patch.object(openai_compat.urllib.request, "urlopen",
                               return_value=SSE()):
            out = openai_compat.stream_chat(
                "http://upstream.invalid/v1", "k",
                {"model": "m", "stream": True, "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(out["content"], "好")
        self.assertEqual(out["usage"]["prompt_cache_hit_tokens"], 900)
        self.assertEqual(out["usage"]["prompt_cache_miss_tokens"], 100)

    def test_deepseek_usage_dict_maps_hit_and_miss_into_cache_stats(self):
        from core.context import cache_stats
        tmp = tempfile.TemporaryDirectory()
        try:
            home = Path(tmp.name) / "home"
            home.mkdir(parents=True)
            cfg = Config(home=home, env={"LINREN_HOME": str(home)})
            sample = cache_stats.record_response(
                cfg, trace_id="t1", task_id="tk", kind="main",
                static_prefix_hash="h1", static_tokens=1800, token_estimate=5000,
                usage={"prompt_tokens": 5000, "completion_tokens": 20,
                       "prompt_cache_hit_tokens": 4200, "prompt_cache_miss_tokens": 800})
            self.assertTrue(sample["hit"])
            self.assertTrue(sample["exact"])
            self.assertEqual(sample["cached_tokens"], 4200)
            self.assertEqual(sample["cache_write_tokens"], 800)
            self.assertEqual(sample["prompt_tokens"], 5000)
        finally:
            tmp.cleanup()


class LoopPayloadPrefixTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir(parents=True)
        self.cfg = mock.Mock()
        self.cfg.home = self.home
        self.cfg.tasks_dir = self.home / "tasks"
        self.exec_calls = []
        p1 = mock.patch("core.config.Config.load", return_value=self.cfg)
        p2 = mock.patch.object(ai_chat, "_prepared_for_task", side_effect=self._prep)
        p1.start(); p2.start()
        self._patches = [p1, p2]

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self.tmp.cleanup()

    def _prep(self, config, task):
        # 模拟 ContextBuilder 新布局：静态 system + 尾部状态块 + 用户输入
        uin = task.get("effectiveInput") or task.get("userInput") or "hi"
        return True, {
            "messages": [
                {"role": "system", "content": prompts.SYSTEM_PROMPT + "\n\n" + prompts.ENV_TABLE},
                {"role": "user", "content": "【任务工作集】\n任务ID: default\n目标: 测试"},
                {"role": "user", "content": uin},
            ],
            "task_id": "default", "kind": "main",
            "user_input": uin,
            "trace_id": "trace-cache", "token_estimate": 20,
            "cache": {"static_prefix_hash": "abc", "token_hits": 0},
        }, None

    def test_system_stays_first_and_round_payloads_are_strict_prefix(self):
        payloads = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            payloads.append(json.loads(json.dumps(payload, ensure_ascii=False)))
            n = len(payloads)
            if n <= 3:
                return {"content": "", "tool_calls": [{
                    "id": "c%d" % n, "type": "function",
                    "function": {"name": "exec", "arguments": json.dumps({"cmd": "echo %d" % n})}}],
                    "usage": {}}
            return {"content": "完成", "tool_calls": [], "usage": {}}

        def exec_fn(cmd, timeout, task_id, session_id):
            self.exec_calls.append(cmd)
            return {"ok": True, "exitCode": 0, "stdout": "out\n", "stderr": "", "durationMs": 1}

        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_chat(
                FakeHandler(), {"model": "deepseek-chat", "taskId": "ai_cache_prefix",
                                "linren": {"kind": "main", "task_id": "default",
                                           "session_id": "default", "user_input": "跑起来"}},
                base="https://api.deepseek.com/v1", exec_fn=exec_fn,
                classify_fn=lambda c: "L0", tool_context={})

        self.assertEqual(len(payloads), 4)
        m0 = payloads[0]["messages"]
        # 静态区在消息最开头，运行约定追加到同一条 system 末尾（不新建消息挤占消息 0）
        self.assertEqual(m0[0]["role"], "system")
        self.assertTrue(m0[0]["content"].startswith(prompts.SYSTEM_PROMPT))
        self.assertIn("【环境与终端约定】", m0[0]["content"])
        self.assertEqual(m0[1]["content"], "【任务工作集】\n任务ID: default\n目标: 测试")
        self.assertEqual(m0[2], {"role": "user", "content": "跑起来"})
        # 之后每轮只追加 assistant/tool，前面一字不改 → DeepSeek 前缀缓存可命中
        for k in range(1, len(payloads)):
            prev, cur = payloads[k - 1]["messages"], payloads[k]["messages"]
            self.assertGreater(len(cur), len(prev))
            self.assertEqual(cur[:len(prev)], prev, "round %d 改动了已发送前缀" % k)
        # 工具执行结果照常回灌
        self.assertEqual(self.exec_calls, ["echo 1", "echo 2", "echo 3"])


if __name__ == "__main__":
    unittest.main()
