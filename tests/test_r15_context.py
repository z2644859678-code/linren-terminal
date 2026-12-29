"""R15-05：ContextBuilder 唯一入口、预算、任务隔离与 agent 代理集成测试。"""

import http.server
import importlib.util
import json
import os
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
from core.context.context_builder import BUILT_CONTEXT_KEYS, ContextBuilder  # noqa: E402
from core.context.prompts import SYSTEM_PROMPT  # noqa: E402
from core.context.resource_index import ResourceIndex  # noqa: E402
from core.context.resource_reader import ResourceReader  # noqa: E402
from core.context.runtime import (  # noqa: E402
    build_core, prepare_chat_request, record_chat_turn,
)
from core.context.token_counter import TokenCounter  # noqa: E402
from core.tasks.task_store import TaskStore  # noqa: E402
from core.tasks.workspace import TaskWorkspace  # noqa: E402


class ContextBuilderTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        (self.home / "work").mkdir(parents=True)
        (self.home / "inbox").mkdir(parents=True)
        self.cfg = Config(home=self.home, env={"LINREN_HOME": str(self.home)})
        self.store = TaskStore(self.cfg)
        self.ws = TaskWorkspace(self.cfg, self.store)
        self.index = ResourceIndex(self.cfg)
        self.reader = ResourceReader(self.cfg, self.index)
        self.counter = TokenCounter()
        self.builder = ContextBuilder(self.store, self.ws, self.reader, self.counter, self.cfg)
        (self.home / "work" / "notes.md").write_text(
            "# 账单说明\n\n金额: 100\n注意: 保留备份\n", encoding="utf-8")
        (self.home / "work" / "b.txt").write_text("第二个资源的内容\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_build_structure_working_set_and_resources(self):
        good, task, err = self.store.create("清理旧日志", ["不要删 /etc", "先备份"], task_id="t1")
        self.assertTrue(good, err)
        self.ws.attach_resource("t1", "work/notes.md", level=1, note="账单")
        self.store.update("t1", open_items=["确认日志目录"], summary="之前已确认保留 7 天")
        self.ws.save_snapshot("t1", {"dialogue": [
            {"role": "user", "content": "旧问题"},
            {"role": "assistant", "content": "旧回答"},
        ]})
        self.index.refresh()
        good, task_before, _ = self.store.get("t1")
        good, built, err = self.builder.build("t1", "现在开始吧")
        self.assertTrue(good, err)
        self.assertEqual(tuple(built.keys()), BUILT_CONTEXT_KEYS)
        self.assertEqual(built["task_id"], "t1")
        self.assertEqual(built["budget"], {"always": 800, "task_working_set": 4000, "max_request": 32000})
        self.assertTrue(built["trace_id"])
        self.assertIn("work/notes.md", built["injected_resources"])
        msgs = built["messages"]
        self.assertEqual(msgs[0]["role"], "system")
        self.assertEqual(msgs[-1], {"role": "user", "content": "现在开始吧"})
        # 静态区在 msg[0]，任务工作集/资源/环境快照在尾部状态块（user 消息）
        sys_text = "\n".join(str(m.get("content") or "") for m in msgs
                             if m.get("role") == "system"
                             or str(m.get("content") or "").startswith("【任务工作集】"))
        for needle in ("先说人话", "清理旧日志", "不要删 /etc", "确认日志目录", "之前已确认保留 7 天",
                       "账单说明", "【资源 work/notes.md · L1 摘要】", "【任务工作集】"):
            self.assertIn(needle, sys_text)
        self.assertNotIn("第二个资源的内容", sys_text)
        # 历史对话整条保留
        self.assertEqual(msgs[1], {"role": "user", "content": "旧问题"})
        self.assertEqual(msgs[2], {"role": "assistant", "content": "旧回答"})
        # token 估算与统一计数器一致
        good, counted, _ = self.counter.count_messages(msgs)
        self.assertEqual(built["token_estimate"], counted["tokens"])
        # build 不写任务状态、不写 snapshot
        good, task_after, _ = self.store.get("t1")
        self.assertEqual(task_after["version"], task_before["version"])
        snap_before = self.cfg.snapshot_file("t1").read_bytes()
        self.builder.build("t1", "再来一次")
        self.assertEqual(self.cfg.snapshot_file("t1").read_bytes(), snap_before)

    def test_task_isolation_between_sessions(self):
        self.store.create("任务A", task_id="ta")
        self.store.create("任务B", task_id="tb")
        self.ws.save_snapshot("ta", {"dialogue": [{"role": "user", "content": "A_SECRET_MARKER"}]})
        self.ws.save_snapshot("tb", {"dialogue": [{"role": "user", "content": "B_SECRET_MARKER"}]})
        good, a, _ = self.builder.build("ta", "继续A")
        good, b, _ = self.builder.build("tb", "继续B")
        dumped_a = json.dumps(a, ensure_ascii=False)
        dumped_b = json.dumps(b, ensure_ascii=False)
        self.assertIn("A_SECRET_MARKER", dumped_a)
        self.assertNotIn("B_SECRET_MARKER", dumped_a)
        self.assertNotIn("任务B", dumped_a)
        self.assertIn("B_SECRET_MARKER", dumped_b)
        self.assertNotIn("A_SECRET_MARKER", dumped_b)
        self.assertNotIn("任务A", dumped_b)

    def test_compressed_upto_only_injects_recent_dialogue(self):
        self.store.create("压缩任务", task_id="tc")
        self.store.update("tc", summary="旧对话压缩摘要：已完成第一步")
        self.ws.save_snapshot("tc", {
            "dialogue": [
                {"role": "user", "content": "OLD_MIDDLE_ONE"},
                {"role": "assistant", "content": "OLD_MIDDLE_TWO"},
                {"role": "user", "content": "RECENT_USER"},
                {"role": "assistant", "content": "RECENT_ASSISTANT"},
            ],
            "compressed_upto": 2,
        })
        good, built, _ = self.builder.build("tc", "下一步")
        dumped = json.dumps(built["messages"], ensure_ascii=False)
        self.assertIn("旧对话压缩摘要", dumped)
        self.assertIn("RECENT_USER", dumped)
        self.assertIn("RECENT_ASSISTANT", dumped)
        self.assertNotIn("OLD_MIDDLE_ONE", dumped)
        self.assertNotIn("OLD_MIDDLE_TWO", dumped)

    def test_static_tables_bounded_and_constant(self):
        env_tokens = self.counter.count_text(self.builder.env_table_text)
        cap_tokens = self.counter.count_text(self.builder.capability_table_text)
        self.assertLessEqual(env_tokens, 400)
        self.assertLessEqual(cap_tokens, 400)
        self.assertLessEqual(env_tokens + cap_tokens, 800)
        self.store.create("任务1", task_id="x1")
        self.store.create("任务2", task_id="x2")
        first = self.builder.build("x1", "hi")[1]
        second = self.builder.build("x2", "hello")
        env_before = self.builder.env_table_text
        self.builder.build("x2", "a" * 3000)
        self.assertEqual(self.builder.env_table_text, env_before)
        self.assertTrue(any(self.builder.env_table_text in str(m.get("content") or "")
                            for m in first["messages"]),
                        "环境表随任务工作集放在尾部状态块，不进静态前缀")

    def test_budget_exceeded_not_silently_truncated(self):
        self.store.create("预算任务", task_id="tb")
        good, _, err = self.builder.build("tb", "x" * 2000, max_tokens=50)
        self.assertFalse(good)
        self.assertEqual(err["code"], "BUDGET_EXCEEDED")
        self.assertEqual(err["details"]["stage"], "max_request")
        self.assertTrue(err["retryable"])
        # 小工作集预算下资源摘要被省略并记录 omitted_resources
        cfg_small = Config(home=self.home, env={"LINREN_HOME": str(self.home)},
                           context_budget={"always": 800, "task_working_set": 80, "max_request": 32000})
        builder = ContextBuilder(self.store, self.ws, self.reader, self.counter, cfg_small)
        self.store.create("小预算任务", ["约束一"], task_id="ts")
        self.ws.attach_resource("ts", "work/notes.md", level=1)
        self.index.refresh()
        good, built, err = builder.build("ts", "开始")
        self.assertTrue(good, err)
        self.assertEqual(built["injected_resources"], [])
        self.assertEqual(built["omitted_resources"], ["work/notes.md"])

    def test_l0_ref_missing_and_binary_refs(self):
        self.store.create("资源任务", task_id="tr")
        self.ws.attach_resource("tr", "work/b.txt", level=0)
        self.ws.attach_resource("tr", "work/missing.txt", level=1)
        (self.home / "work" / "bin.txt").write_text("临时文本", encoding="utf-8")
        self.index.refresh()
        self.ws.attach_resource("tr", "work/bin.txt", level=1)
        (self.home / "work" / "bin.txt").write_bytes(b"\x00\x01binary")
        good, built, err = self.builder.build("tr", "看看")
        self.assertTrue(good, err)
        self.assertIn("work/b.txt", built["injected_resources"])
        self.assertIn("work/missing.txt", built["omitted_resources"])
        self.assertIn("work/bin.txt", built["omitted_resources"])
        sys_text = "\n".join(str(m.get("content") or "") for m in built["messages"])
        self.assertIn("work/b.txt", sys_text)
        self.assertNotIn("第二个资源", sys_text)  # 仅 L0 概览
        # 显式 resource_ids 也走同一入口
        self.ws.attach_resource("tr", "work/notes.md", level=1)
        good, built2, _ = self.builder.build("tr", "看看", resource_ids=["work/notes.md"])
        self.assertIn("work/notes.md", built2["injected_resources"])
        good, _, err = self.builder.build("tr", "看看", resource_ids=["../evil"])
        self.assertEqual(err["code"], "INVALID_ARGUMENT")

    def test_only_main_kind_is_supported(self):
        self.store.create("主任务", task_id="tm")
        self.ws.save_snapshot("tm", {"dialogue": [{"role": "user", "content": "MAIN_ONLY_MARKER"}]})
        # 副模型/验收类型已清退，仅保留 main 上下文拼装
        good, built, err = self.builder.build("tm", "看看")
        self.assertTrue(good, err)
        self.assertEqual(built["messages"][0]["content"].split("\n\n")[0], SYSTEM_PROMPT)
        self.assertIn("MAIN_ONLY_MARKER", json.dumps(built, ensure_ascii=False))

    def test_bad_args_and_missing_task(self):
        good, _, err = self.builder.build("../x", "hi")
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        good, _, err = self.builder.build("missing", "hi")
        self.assertEqual(err["code"], "NOT_FOUND")
        self.store.create("t", task_id="tt")
        good, _, err = self.builder.build("tt", 123)
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        good, _, err = self.builder.build("tt", "hi", max_tokens=0)
        self.assertEqual(err["code"], "INVALID_ARGUMENT")

    def test_corrupt_snapshot_errors_instead_of_silently_empty(self):
        self.store.create("坏快照", task_id="tbad")
        self.cfg.snapshot_file("tbad").parent.mkdir(parents=True, exist_ok=True)
        self.cfg.snapshot_file("tbad").write_text("{broken", encoding="utf-8")
        good, _, err = self.builder.build("tbad", "hi")
        self.assertFalse(good)
        self.assertEqual(err["code"], "IO_FAILED")


class RuntimeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        (self.home / "work").mkdir(parents=True)
        self.cfg = Config(home=self.home, env={"LINREN_HOME": str(self.home)})
        self.core = build_core(self.cfg)

    def tearDown(self):
        self.tmp.cleanup()

    def test_prepare_creates_task_and_records_history(self):
        body = {"model": "m", "linren": {
            "kind": "main", "task_id": "sA", "session_id": "sA",
            "user_input": "帮我看看磁盘", "intent_suffix": "\n【本轮意图：查信息】",
            "task_prompt": "简短一点"}}
        good, prep, err = prepare_chat_request(self.cfg, body, self.core)
        self.assertTrue(good, err)
        self.assertEqual(prep["task_id"], "sA")
        self.assertEqual(prep["messages"][-1]["content"],
                         "帮我看看磁盘\n【本轮意图：查信息】\n【附加要求】简短一点")
        good, task, _ = self.core["store"].get("sA")
        self.assertEqual(task["goal"], "帮我看看磁盘")
        self.assertEqual(task["meta"]["kind"], "main")
        # 记录回答后下一轮带历史
        good, rec, err = record_chat_turn(self.cfg, "sA", prep["user_input"], "磁盘只剩 2G。")
        self.assertTrue(good, err)
        self.assertTrue(rec["recorded"])
        self.assertEqual(rec["dialogue_len"], 2)
        good, prep2, _ = prepare_chat_request(
            self.cfg, {"linren": {"kind": "main", "task_id": "sA", "session_id": "sA",
                                  "user_input": "那怎么清理？"}}, self.core)
        self.assertTrue(good)
        roles = [(m["role"], m["content"]) for m in prep2["messages"][1:]]
        self.assertIn(("user", "帮我看看磁盘\n【本轮意图：查信息】\n【附加要求】简短一点"), roles)
        self.assertIn(("assistant", "磁盘只剩 2G。"), roles)
        self.assertEqual(roles[-1], ("user", "那怎么清理？"))
        # 另一任务不混入
        good, prep3, _ = prepare_chat_request(
            self.cfg, {"linren": {"kind": "main", "task_id": "sB", "session_id": "sB",
                                  "user_input": "另一个任务"}}, self.core)
        self.assertNotIn("磁盘只剩 2G。", json.dumps(prep3["messages"], ensure_ascii=False))

    def test_legacy_messages_still_go_through_context_builder(self):
        body = {"model": "m", "messages": [
            {"role": "system", "content": "OLD_CLIENT_SYSTEM"},
            {"role": "user", "content": "旧客户端提问"},
        ]}
        good, prep, err = prepare_chat_request(self.cfg, body, self.core)
        self.assertTrue(good, err)
        self.assertNotIn("OLD_CLIENT_SYSTEM", json.dumps(prep["messages"], ensure_ascii=False))
        self.assertIn("旧客户端提问", prep["messages"][-1]["content"])
        self.assertIn("【任务工作集】", "\n".join(
            str(m.get("content") or "") for m in prep["messages"]))

    def test_invalid_inputs_and_budget(self):
        good, _, err = prepare_chat_request(self.cfg, {"linren": {"task_id": "../evil", "user_input": "x"}}, self.core)
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        good, _, err = prepare_chat_request(self.cfg, {"linren": {"user_input": 1}}, self.core)
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        good, _, err = prepare_chat_request(self.cfg, {"linren": {"kind": "bogus", "user_input": "x"}}, self.core)
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        good, _, err = prepare_chat_request(
            self.cfg, {"linren": {"task_id": "tb", "user_input": "x" * 5000, "max_tokens": 20}}, self.core)
        self.assertEqual(err["code"], "BUDGET_EXCEEDED")
        # 非主任务不记录历史
        good, rec, _ = record_chat_turn(self.cfg, "sub_x", "u", "a", kind="sub")
        self.assertTrue(good)
        self.assertFalse(rec["recorded"])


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
            "choices": [{"message": {"role": "assistant", "content": "收到，我来看看。"}}]
        }, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(out)))
        self.end_headers()
        self.wfile.write(out)


class AgentProxyIntegrationTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        (self.home / "work").mkdir(parents=True)
        FakeUpstream.requests = []
        self.up = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeUpstream)
        self.up_port = self.up.server_address[1]
        threading.Thread(target=self.up.serve_forever, daemon=True).start()
        self._old_env = dict(os.environ)
        os.environ["LINREN_HOME"] = str(self.home)
        os.environ["LINREN_UPSTREAM"] = "http://127.0.0.1:%d" % self.up_port
        os.environ["HUSK_LINREN_TOKEN"] = "r15-test-token"
        spec = importlib.util.spec_from_file_location("linren_agent_r15", AGENT_DIR / "linren-agent.py")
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

    def post(self, body, timeout=15):
        req = urllib.request.Request(
            "http://127.0.0.1:%d/v1/chat/completions" % self.port,
            data=json.dumps(body, ensure_ascii=False).encode("utf-8"),
            headers={"Content-Type": "application/json", "X-Linren-Token": "r15-test-token"},
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=timeout) as res:
                return res.status, json.loads(res.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read().decode("utf-8"))

    def test_agent_builds_context_via_builder_and_records_history(self):
        status, data = self.post({
            "model": "m",
            "messages": [{"role": "system", "content": "CLIENT_SYSTEM_LEAK"},
                         {"role": "user", "content": "CLIENT_USER_LEAK"}],
            "linren": {"kind": "main", "task_id": "sessA", "session_id": "sessA",
                       "user_input": "帮我看看磁盘"},
        })
        self.assertEqual(status, 200, data)
        self.assertEqual(data["choices"][0]["message"]["content"], "收到，我来看看。")
        sent = FakeUpstream.requests[-1]
        self.assertNotIn("linren", sent)
        sys_text = "\n".join(str(m.get("content") or "") for m in sent["messages"]
                              if m.get("role") in ("system", "user"))
        self.assertIn("【任务工作集】", sys_text)
        self.assertIn("帮我看看磁盘", sys_text)
        self.assertNotIn("CLIENT_SYSTEM_LEAK", json.dumps(sent, ensure_ascii=False))
        self.assertNotIn("CLIENT_USER_LEAK", json.dumps(sent, ensure_ascii=False))
        self.assertEqual(sent["messages"][-1]["content"], "帮我看看磁盘")
        # 任务与历史已落盘
        task_file = self.home / "tasks" / "sessA" / "task.json"
        self.assertTrue(task_file.is_file())
        snap = json.loads((self.home / "tasks" / "sessA" / "snapshot.json").read_text("utf-8"))
        self.assertEqual(len(snap["dialogue"]), 2)
        self.assertEqual(snap["dialogue"][1]["content"], "收到，我来看看。")
        # 第二轮同会话带历史
        status, _ = self.post({"model": "m", "linren": {
            "kind": "main", "task_id": "sessA", "session_id": "sessA",
            "user_input": "下一步呢"}})
        self.assertEqual(status, 200)
        msgs2 = FakeUpstream.requests[-1]["messages"]
        self.assertIn("收到，我来看看。", json.dumps(msgs2, ensure_ascii=False))
        self.assertEqual(msgs2[-1]["content"], "下一步呢")
        # 另一会话不带 sessA 的历史
        status, _ = self.post({"model": "m", "linren": {
            "kind": "main", "task_id": "sessB", "session_id": "sessB",
            "user_input": "独立任务"}})
        self.assertEqual(status, 200)
        msgs3 = FakeUpstream.requests[-1]["messages"]
        self.assertNotIn("收到，我来看看。", json.dumps(msgs3, ensure_ascii=False))
        self.assertNotIn("帮我看看磁盘", json.dumps(msgs3, ensure_ascii=False))

    def test_agent_budget_error_and_kind_restriction(self):
        status, data = self.post({"model": "m", "linren": {
            "kind": "main", "task_id": "sessC", "session_id": "sessC",
            "user_input": "x" * 3000, "max_tokens": 30}})
        self.assertEqual(status, 413, data)
        self.assertEqual(data["error"]["code"], "BUDGET_EXCEEDED")
        # sub/verify 类型不再被接受
        for bad_kind in ("sub", "verify"):
            status, data2 = self.post({"model": "m", "linren": {
                "kind": bad_kind, "task_id": "bad_" + bad_kind, "session_id": "sessC",
                "user_input": "写一个脚本"}})
            self.assertEqual(status, 400, data2)
            self.assertEqual(data2["error"]["code"], "INVALID_ARGUMENT")


if __name__ == "__main__":
    unittest.main()
