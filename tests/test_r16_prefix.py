"""R16-01：上下文静态区前缀稳定化、每请求哈希校验与环境表重建日志。"""

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "app/src/main/assets/linren/agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

from core.config import Config  # noqa: E402
from core.context import events  # noqa: E402
from core.context.context_builder import ContextBuilder  # noqa: E402
from core.context.prompts import (  # noqa: E402
    CAPABILITY_TABLE, ENV_TABLE, SYSTEM_PROMPT,
)
from core.context.resource_index import ResourceIndex  # noqa: E402
from core.context.resource_reader import ResourceReader  # noqa: E402
from core.context.runtime import (  # noqa: E402
    build_core, prepare_chat_request, record_chat_turn,
)
from core.context.token_counter import TokenCounter  # noqa: E402
from core.tasks.task_store import TaskStore  # noqa: E402
from core.tasks.workspace import TaskWorkspace  # noqa: E402


class PrefixStabilityTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        (self.home / "work").mkdir(parents=True)
        (self.home / "inbox").mkdir(parents=True)
        (self.home / "work" / "notes.md").write_text("# 说明\n稳定资源\n", encoding="utf-8")
        self.cfg = Config(home=self.home, env={"LINREN_HOME": str(self.home)})
        self.builder = ContextBuilder(
            TaskStore(self.cfg), TaskWorkspace(self.cfg),
            ResourceReader(self.cfg, ResourceIndex(self.cfg)),
            TokenCounter(), self.cfg,
        )

    def tearDown(self):
        self.tmp.cleanup()

    def test_static_order_and_hash_per_request(self):
        store = self.builder.tasks
        store.create("固定前缀测试", ["不要改配置"], task_id="t1")
        good, built, err = self.builder.build("t1", "第一轮")
        self.assertTrue(good, err)
        sys_text = built["messages"][0]["content"]
        self.assertTrue(sys_text.startswith(SYSTEM_PROMPT))
        pos_prompt = sys_text.index(SYSTEM_PROMPT)
        pos_cap = sys_text.index(CAPABILITY_TABLE)
        pos_env = sys_text.index("【常驻环境表】")
        self.assertLess(pos_prompt, pos_cap)
        self.assertLess(pos_cap, pos_env)
        # 静态区只含常量（Prompt → 能力表 → 常驻环境表常量），不含目录扫描/任务工作集
        expected_static = "\n\n".join([
            SYSTEM_PROMPT, self.builder.capability_table_text, ENV_TABLE,
        ])
        self.assertEqual(sys_text, expected_static)
        # 任务工作集/环境快照/资源放在历史之后、输入之前的尾部状态块
        state_msgs = [m for m in built["messages"]
                      if str(m.get("content") or "").startswith("【任务工作集】")]
        self.assertEqual(len(state_msgs), 1)
        state_text = state_msgs[0]["content"]
        for needle in ("固定前缀测试", "不要改配置", "【运行环境快照】",
                       self.builder.env_table_text):
            self.assertIn(needle, state_text)
        self.assertEqual(built["messages"][-1], {"role": "user", "content": "第一轮"})
        expected_hash = hashlib.sha256(
            expected_static.encode("utf-8")).hexdigest()[:16]
        meta = self.builder.get_build_meta(built["trace_id"])
        self.assertIsNotNone(meta)
        self.assertEqual(meta["static_prefix_hash"], expected_hash)
        self.assertEqual(meta["static_prefix_bytes"], len(expected_static.encode("utf-8")))
        # 静态区不包含任务目标/目录列表/资源正文/trace_id 等易变内容
        for volatile in ("固定前缀测试", "稳定资源", "dirs=", built["trace_id"], "/tmp", str(self.home)):
            self.assertNotIn(volatile, expected_static)

    def test_ten_rounds_same_task_static_prefix_identical(self):
        cfg = self.cfg
        core = build_core(cfg)
        hashes = []
        trace_ids = []
        first_history_prefix = None
        for i in range(10):
            body = {"linren": {
                "kind": "main", "task_id": "stable_t", "session_id": "stable_t",
                "user_input": "第 %d 轮输入" % i,
            }}
            good, prep, err = prepare_chat_request(cfg, body, core)
            self.assertTrue(good, err)
            meta = prep["cache"]
            hashes.append(meta["static_prefix_hash"])
            trace_ids.append(prep["trace_id"])
            msgs = prep["messages"]
            static_len = meta["static_prefix_bytes"]
            self.assertEqual(msgs[0]["content"].encode("utf-8")[:static_len].decode("utf-8"),
                             "\n\n".join([
                                 SYSTEM_PROMPT,
                                 core["builder"].capability_table_text,
                                 ENV_TABLE,
                             ]))
            # 静态区之后是历史对话（只追加）+ 尾部状态块 + 当前输入
            self.assertEqual(msgs[-1]["content"], "第 %d 轮输入" % i)
            if i == 0:
                first_user_msg = {"role": "user", "content": "第 0 轮输入"}
            else:
                self.assertIn(first_user_msg, msgs)
                self.assertIn({"role": "assistant", "content": "第 0 轮回答"}, msgs)
            good, rec, rerr = record_chat_turn(
                cfg, "stable_t", prep["user_input"], "第 %d 轮回答" % i)
            self.assertTrue(good, rerr)
        self.assertEqual(len(set(hashes)), 1, hashes)
        self.assertEqual(len(set(trace_ids)), 10)
        for tid in trace_ids:
            m = core["builder"].get_build_meta(tid)
            self.assertEqual(m["static_prefix_hash"], hashes[0])
        # 任务目标变化属于动态区，不影响静态区哈希
        core["store"].update("stable_t", goal="新的动态目标")
        good, prep2, err = prepare_chat_request(cfg, {"linren": {
            "kind": "main", "task_id": "stable_t", "session_id": "stable_t",
            "user_input": "目标改了"}}, core)
        self.assertTrue(good, err)
        self.assertEqual(prep2["cache"]["static_prefix_hash"], hashes[0])
        # 任务目标变化只进尾部状态块，不动静态前缀
        state2 = [m for m in prep2["messages"]
                  if str(m.get("content") or "").startswith("【任务工作集】")][0]
        self.assertIn("新的动态目标", state2["content"])


class EnvTableRebuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        (self.home / "work").mkdir(parents=True)
        (self.home / "inbox").mkdir(parents=True)
        (self.home / "work" / "a.txt").write_text("a", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def _builder(self, cfg, store=None):
        store = store or TaskStore(cfg)
        return ContextBuilder(store, TaskWorkspace(cfg, store),
                              ResourceReader(cfg, ResourceIndex(cfg)),
                              TokenCounter(), cfg), store

    def test_env_rebuild_only_on_structure_change_and_logged(self):
        cfg = Config(home=self.home, env={"LINREN_HOME": str(self.home)})
        builder, store = self._builder(cfg)
        store.create("环境表测试", task_id="te")
        good, built1, err = builder.build("te", "第一轮")
        self.assertTrue(good, err)
        good, built2, err = builder.build("te", "第二轮")
        self.assertTrue(good, err)
        self.assertEqual(events.read_events(cfg, event="env_table_rebuild"), [])
        self.assertEqual(builder.get_build_meta(built1["trace_id"])["static_prefix_hash"],
                         builder.get_build_meta(built2["trace_id"])["static_prefix_hash"])
        # 计数受限：环境表 + 能力表 ≤ always 预算
        counter = TokenCounter()
        self.assertLessEqual(counter.count_text(builder.env_table_text),
                             cfg.env_table_max_tokens)
        self.assertLessEqual(
            counter.count_text(builder.env_table_text)
            + counter.count_text(builder.capability_table_text),
            cfg.context_budget["always"])
        # 结构变化：新增目录 → 重建并记一条 env_table_rebuild
        (self.home / "work" / "archive").mkdir()
        good, built3, err = builder.build("te", "第三轮")
        self.assertTrue(good, err)
        evs = events.read_events(cfg, event="env_table_rebuild")
        self.assertEqual(len(evs), 1, evs)
        ev = evs[0]
        self.assertIn("dirs_changed", ev["reason"])
        self.assertTrue(ev["old_hash"])
        self.assertTrue(ev["new_hash"])
        self.assertNotEqual(ev["old_hash"], ev["new_hash"])
        # 目录变化只改尾部环境快照，静态前缀保持字节一致（缓存不失效）
        self.assertEqual(builder.get_build_meta(built2["trace_id"])["static_prefix_hash"],
                         builder.get_build_meta(built3["trace_id"])["static_prefix_hash"])
        self.assertIn("work/archive/", builder.env_table_text)
        state3 = [m for m in built3["messages"]
                  if str(m.get("content") or "").startswith("【任务工作集】")][0]
        self.assertIn("work/archive/", state3["content"])
        # 无变化时不重复重建/不重复记日志
        good, _, err = builder.build("te", "第四轮")
        self.assertTrue(good, err)
        self.assertEqual(len(events.read_events(cfg, event="env_table_rebuild")), 1)

    def test_tools_and_plugins_change_rebuild(self):
        (self.home / "config").mkdir(parents=True, exist_ok=True)
        cfg = Config(home=self.home, env={"LINREN_HOME": str(self.home)})
        builder, store = self._builder(cfg)
        store.create("工具变化", task_id="tt")
        good, b1, err = builder.build("tt", "one")
        self.assertTrue(good, err)
        (self.home / "config" / "context.json").write_text(json.dumps({
            "available_tools": ["exec", "workspace", "plugin", "newtool"],
            "enabled_plugins": ["demo_plugin"],
        }, ensure_ascii=False), encoding="utf-8")
        cfg2 = Config.load(home=self.home, env={"LINREN_HOME": str(self.home)})
        builder2, store2 = self._builder(cfg2, store)
        good, b2, err = builder2.build("tt", "two")
        self.assertTrue(good, err)
        evs = events.read_events(cfg2, event="env_table_rebuild")
        self.assertEqual(len(evs), 1, evs)
        self.assertIn("tools_changed", evs[0]["reason"])
        self.assertIn("plugins_changed", evs[0]["reason"])
        self.assertIn("newtool", builder2.env_table_text)
        self.assertIn("demo_plugin", builder2.env_table_text)
        # 工具/插件清单同样进动态环境快照，不影响静态前缀缓存
        self.assertEqual(builder.get_build_meta(b1["trace_id"])["static_prefix_hash"],
                         builder2.get_build_meta(b2["trace_id"])["static_prefix_hash"])


if __name__ == "__main__":
    unittest.main()
