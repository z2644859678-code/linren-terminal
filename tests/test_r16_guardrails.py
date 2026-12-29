"""R16-03：代码级预算红线（安全默认、固定降级顺序、median 压缩、工具输出强制落盘）。"""

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "app/src/main/assets/linren/agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

from core.config import Config  # noqa: E402
from core.context import cache_stats, events, guardrails  # noqa: E402
from core.context.context_builder import ContextBuilder  # noqa: E402
from core.context.resource_index import ResourceIndex  # noqa: E402
from core.context.resource_reader import ResourceReader  # noqa: E402
from core.context.runtime import build_core, prepare_chat_request  # noqa: E402
from core.context.token_counter import TokenCounter  # noqa: E402
from core.tasks.task_store import TaskStore  # noqa: E402
from core.tasks.workspace import TaskWorkspace  # noqa: E402
from core.tools.exec_adapter import ExecToolAdapter  # noqa: E402


class _StubExecutor:
    def __init__(self, result):
        self.result = result

    def __call__(self, command, cwd=None, timeout=None):
        return self.result


class GuardrailConfigTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.env = {"LINREN_HOME": str(self.home)}

    def tearDown(self):
        self.tmp.cleanup()

    def test_safety_defaults_fallback_for_missing_invalid_zero(self):
        cfg = Config(
            home=self.home, env=self.env,
            context_budget={"always": 0, "task_working_set": -5,
                            "max_request": "bad", "warn_median": 0,
                            "reject_peak": "x"},
            tool_inline_output_bytes=0, cache_stats_window=0)
        self.assertEqual(cfg.context_budget, {
            "always": 800, "task_working_set": 4000, "max_request": 32000})
        self.assertEqual(cfg.warn_median, 60000)
        self.assertEqual(cfg.reject_peak, 100000)
        self.assertEqual(cfg.tool_inline_output_bytes, 4096)
        self.assertEqual(cfg.cache_stats_window, 100)
        # 防御：即使对象属性被改成 0，guardrails 仍用内置安全默认
        cfg.context_budget = {"always": 0, "task_working_set": 0, "max_request": 0}
        cfg.warn_median = 0
        cfg.reject_peak = 0
        cfg.tool_inline_output_bytes = 0
        lim = guardrails.limits(cfg)
        self.assertEqual(lim["always"], 800)
        self.assertEqual(lim["max_request"], 32000)
        self.assertEqual(lim["warn_median"], 60000)
        self.assertEqual(lim["reject_peak"], 100000)
        self.assertEqual(lim["tool_inline_output_bytes"], 4096)

    def test_config_file_and_env_thresholds(self):
        (self.home / "config").mkdir(parents=True, exist_ok=True)
        (self.home / "config" / "context.json").write_text(json.dumps({
            "context_budget": {"max_request": 4000, "warn_median": 3000,
                               "reject_peak": 5000},
            "tool_inline_output_bytes": 0,
            "cache_stats_window": 0,
        }), encoding="utf-8")
        cfg = Config.load(home=self.home, env=self.env)
        self.assertEqual(cfg.context_budget, {
            "always": 800, "task_working_set": 4000, "max_request": 4000})
        self.assertEqual(cfg.warn_median, 3000)
        self.assertEqual(cfg.reject_peak, 5000)
        self.assertEqual(cfg.tool_inline_output_bytes, 4096)
        self.assertEqual(cfg.cache_stats_window, 100)
        env2 = dict(self.env, LINREN_CONTEXT_BUDGET_WARN_MEDIAN="2500",
                    LINREN_CONTEXT_BUDGET_REJECT_PEAK="4500")
        cfg2 = Config.load(home=self.home, env=env2)
        self.assertEqual(cfg2.warn_median, 2500)
        self.assertEqual(cfg2.reject_peak, 4500)
        # warn_median/reject_peak 各自独立解析；非法/0 才回落默认
        cfg3 = Config(home=self.home, env=self.env,
                      context_budget={"warn_median": 6000, "reject_peak": 0})
        self.assertEqual(cfg3.warn_median, 6000)
        self.assertEqual(cfg3.reject_peak, 100000)


class GuardrailAlwaysTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        (self.home / "work").mkdir(parents=True)
        (self.home / "inbox").mkdir(parents=True)
        self.cfg = Config(home=self.home, env={"LINREN_HOME": str(self.home)})
        self.store = TaskStore(self.cfg)
        self.ws = TaskWorkspace(self.cfg, self.store)
        self.builder = ContextBuilder(
            self.store, self.ws, ResourceReader(self.cfg, ResourceIndex(self.cfg)),
            TokenCounter(), self.cfg)
        self.store.create("常驻超限", ["约束A"], task_id="taz")

    def tearDown(self):
        self.tmp.cleanup()

    def test_always_guard_rejects_with_log(self):
        good, _b, err = self.builder.build("taz", "正常")
        self.assertTrue(good, err)
        # 人为构造常驻表超 800
        self.builder.capability_table_text = "超" * 900
        before_ver = self.store.get("taz")[1]["version"]
        good, built, err = self.builder.build("taz", "超限")
        self.assertFalse(good)
        self.assertEqual(err["code"], "BUDGET_EXCEEDED")
        self.assertEqual(err["details"]["stage"], "always")
        self.assertGreater(err["details"]["actual"], 800)
        self.assertIsNone(built)
        evs = [e for e in events.read_events(self.cfg, event="budget_guard")
               if e.get("rule") == "always"]
        self.assertEqual(len(evs), 1, evs)
        ev = evs[0]
        for key in ("ts", "rule", "threshold", "actual", "action", "task_id", "trace_id"):
            self.assertIn(key, ev)
        self.assertEqual(ev["threshold"], 800)
        self.assertEqual(ev["action"], "reject")
        self.assertEqual(ev["task_id"], "taz")
        self.assertTrue(ev["trace_id"])
        self.assertEqual(self.store.get("taz")[1]["version"], before_ver)
        # 直接调用 guardrails 边界
        good, _p, err = guardrails.check_always(self.cfg, 801, task_id="taz")
        self.assertFalse(good)
        self.assertEqual(err["code"], "BUDGET_EXCEEDED")
        good, _p, _e = guardrails.check_always(self.cfg, 800, task_id="taz")
        self.assertTrue(good)


class GuardrailRequestDowngradeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        (self.home / "work").mkdir(parents=True)
        (self.home / "inbox").mkdir(parents=True)
        (self.home / "work" / "task_l1.md").write_text(
            "# 任务摘要大文件\n" + "".join("要点第%d条：请检查日志迁移、权限与备份策略。\n" % i
                                         for i in range(80)), encoding="utf-8")
        (self.home / "work" / "task_l0.txt").write_text("L0概览\n", encoding="utf-8")
        (self.home / "work" / "external_l1.md").write_text(
            "# 外部大文件\n" + "".join("外部要点第%d条：与当前任务无关的参考资料。\n" % i
                                     for i in range(80)), encoding="utf-8")
        self.cfg = Config(home=self.home, env={"LINREN_HOME": str(self.home)})
        self.store = TaskStore(self.cfg)
        self.ws = TaskWorkspace(self.cfg, self.store)
        self.index = ResourceIndex(self.cfg)
        self.index.refresh()
        self.reader = ResourceReader(self.cfg, self.index)
        self.store.create("降级目标", ["不要删文件", "先备份"],
                          task_id="td", meta={"kind": "main", "session_id": "td"})
        self.store.update("td", open_items=["确认备份已生成"])

    def tearDown(self):
        self.tmp.cleanup()

    def _builder(self, cfg):
        return ContextBuilder(self.store, self.ws, self.reader, TokenCounter(), cfg)

    def test_fixed_downgrade_order_keeps_goal_constraints_and_l0(self):
        b0 = self._builder(self.cfg)
        good, base, err = b0.build("td", "开始")
        self.assertTrue(good, err)
        base_tokens = base["token_estimate"]
        cfg2 = Config(home=self.home, env={"LINREN_HOME": str(self.home)},
                      context_budget={"always": 800, "task_working_set": 4000,
                                      "max_request": base_tokens + 120})
        # 任务挂 L1 + L0；初始超限 → 先砍 L1，保留 L0
        self.ws.attach_resource("td", "work/task_l1.md", level=1)
        self.ws.attach_resource("td", "work/task_l0.txt", level=0)
        b2 = self._builder(cfg2)
        good, built, err = b2.build("td", "开始")
        self.assertTrue(good, err)
        meta = b2.get_build_meta(built["trace_id"])
        self.assertTrue(meta["downgraded"])
        self.assertEqual([s["step"] for s in meta["downgrade_steps"]], ["drop_l1"])
        self.assertIn("work/task_l0.txt", built["injected_resources"])
        self.assertNotIn("work/task_l1.md", built["injected_resources"])
        self.assertIn("work/task_l1.md", built["omitted_resources"])
        sys_text = "\n".join(str(m.get("content") or "") for m in built["messages"]
                              if m.get("role") == "system"
                              or str(m.get("content") or "").startswith("【任务工作集】"))
        self.assertIn("降级目标", sys_text)
        self.assertIn("不要删文件", sys_text)
        self.assertIn("确认备份已生成", sys_text)
        self.assertIn("【资源 work/task_l0.txt】", sys_text)
        self.assertNotIn("【资源 work/task_l1.md · L1 摘要】", sys_text)
        evs = [e for e in events.read_events(self.cfg, event="budget_guard")
               if e.get("trace_id") == built["trace_id"]
               and e.get("rule") == "request"]
        self.assertEqual([e["action"] for e in evs], ["downgrade"])
        self.assertEqual(evs[0]["step"], "drop_l1")
        self.assertEqual(evs[0]["threshold"], base_tokens + 120)

    def test_downgrade_second_step_drops_non_task_refs(self):
        b0 = self._builder(self.cfg)
        good, base, err = b0.build("td", "开始")
        self.assertTrue(good, err)
        base_tokens = base["token_estimate"]
        cfg2 = Config(home=self.home, env={"LINREN_HOME": str(self.home)},
                      context_budget={"always": 800, "task_working_set": 4000,
                                      "max_request": base_tokens + 120})
        self.ws.attach_resource("td", "work/task_l1.md", level=1)
        self.ws.attach_resource("td", "work/task_l0.txt", level=0)
        b2 = self._builder(cfg2)
        good, built, err = b2.build(
            "td", "开始", resource_ids=["work/external_l1.md"])
        self.assertTrue(good, err)
        meta = b2.get_build_meta(built["trace_id"])
        steps = [s["step"] for s in meta["downgrade_steps"]]
        self.assertEqual(steps, ["drop_l1", "drop_external_refs"])
        self.assertIn("work/task_l0.txt", built["injected_resources"])
        self.assertNotIn("work/external_l1.md", built["injected_resources"])
        self.assertIn("work/external_l1.md", built["omitted_resources"])
        sys_text = "\n".join(str(m.get("content") or "") for m in built["messages"]
                              if m.get("role") == "system"
                              or str(m.get("content") or "").startswith("【任务工作集】"))
        self.assertNotIn("外部大文件", sys_text)
        self.assertIn("不要删文件", sys_text)
        self.assertIn("确认备份已生成", sys_text)
        evs = [e for e in events.read_events(self.cfg, event="budget_guard")
               if e.get("trace_id") == built["trace_id"]]
        self.assertEqual([(e["rule"], e["action"], e.get("step")) for e in evs],
                         [("request", "downgrade", "drop_l1"),
                          ("request", "downgrade", "drop_external_refs")])

    def test_still_over_after_downgrade_rejects_with_log(self):
        b0 = self._builder(self.cfg)
        good, base, err = b0.build("td", "开始")
        self.assertTrue(good, err)
        base_tokens = base["token_estimate"]
        cfg2 = Config(home=self.home, env={"LINREN_HOME": str(self.home)},
                      context_budget={"always": 800, "task_working_set": 4000,
                                      "max_request": base_tokens + 2})
        self.ws.attach_resource("td", "work/task_l0.txt", level=0)
        b2 = self._builder(cfg2)
        good, built, err = b2.build("td", "开始")
        self.assertFalse(good)
        self.assertEqual(err["code"], "BUDGET_EXCEEDED")
        self.assertEqual(err["details"]["stage"], "max_request")
        self.assertTrue(err["details"]["downgrade_attempted"] is False)
        self.assertIsNone(built)
        evs = [e for e in events.read_events(self.cfg, event="budget_guard")
               if e.get("rule") == "request" and e.get("action") == "reject"]
        self.assertEqual(len(evs), 1, evs)
        self.assertEqual(evs[0]["task_id"], "td")
        self.assertEqual(evs[0]["threshold"], base_tokens + 2)
        self.assertTrue(evs[0]["trace_id"])


class GuardrailMedianTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        (self.home / "work").mkdir(parents=True)
        (self.home / "inbox").mkdir(parents=True)
        self.cfg = Config(home=self.home, env={"LINREN_HOME": str(self.home)})
        self.store = TaskStore(self.cfg)
        self.ws = TaskWorkspace(self.cfg, self.store)
        self.reader = ResourceReader(self.cfg, ResourceIndex(self.cfg))
        self.store.create("水位压缩任务", ["保留目标", "不得丢约束"], task_id="tm",
                          meta={"kind": "main", "session_id": "tm"})
        self.store.update("tm", open_items=["继续验证"])
        self.ws.save_snapshot("tm", {
            "decisions": ["已确认：采用归档方案"],
            "failures": ["上次失败：权限不足"],
            "paths": ["work/logs.tar.gz"],
            "next_steps": ["检查归档完整性"],
            "dialogue": [
                {"role": "user" if i % 2 == 0 else "assistant",
                 "content": "第 %d 轮：" % i + "检查旧日志迁移进度与权限配置，"
                            "记录已确认方案和失败原因，下一步继续验证归档完整性。" * 4}
                for i in range(10)
            ],
        })

    def tearDown(self):
        self.tmp.cleanup()

    def test_median_over_threshold_triggers_auto_compression(self):
        b0 = ContextBuilder(self.store, self.ws, self.reader, TokenCounter(), self.cfg)
        good, base, err = b0.build("tm", "继续")
        self.assertTrue(good, err)
        meta_fields = {
            "decisions": ["已确认：采用归档方案"],
            "failures": ["上次失败：权限不足"],
            "paths": ["work/logs.tar.gz"],
            "next_steps": ["检查归档完整性"],
        }
        # 短历史基线
        self.ws.save_snapshot("tm", dict(meta_fields, dialogue=[]))
        b_short = ContextBuilder(self.store, self.ws, self.reader, TokenCounter(), self.cfg)
        good, short, err = b_short.build("tm", "继续")
        self.assertTrue(good, err)
        short_tokens = short["token_estimate"]
        # 恢复长历史；设置 warn_median 在短历史之上、长历史之下
        long_dialogue = [
            {"role": "user" if i % 2 == 0 else "assistant",
             "content": "第 %d 轮：" % i + "检查旧日志迁移进度与权限配置，"
                        "记录已确认方案和失败原因，下一步继续验证归档完整性。" * 4}
            for i in range(10)
        ]
        self.ws.save_snapshot("tm", dict(meta_fields, dialogue=long_dialogue))
        cfg_med = Config(home=self.home, env={"LINREN_HOME": str(self.home)},
                         context_budget={"always": 800, "task_working_set": 4000,
                                         "max_request": 8000,
                                         "warn_median": 2700})
        core = build_core(cfg_med)
        good, prep, err = prepare_chat_request(cfg_med, {"linren": {
            "kind": "main", "task_id": "tm", "session_id": "tm",
            "user_input": "继续"}}, core)
        self.assertTrue(good, err)
        self.assertGreaterEqual(prep["compressions"], 1)
        # 原始完整对话仍在快照中（未删除），只推进 compressed_upto
        snap = json.loads(self.cfg.snapshot_file("tm").read_text(encoding="utf-8"))
        self.assertEqual(len(snap["dialogue"]), 10)
        self.assertGreater(snap.get("compressed_upto", 0), 0)
        task = self.store.get("tm")[1]
        self.assertEqual(task["goal"], "水位压缩任务")
        self.assertEqual(task["constraints"], ["保留目标", "不得丢约束"])
        self.assertIn("水位压缩任务", task.get("summary") or "")
        self.assertIn("保留目标", task.get("summary") or "")
        self.assertIn("检查归档完整性", snap.get("next_steps") or [])
        self.assertIn("work/logs.tar.gz", snap.get("paths") or [])
        # 日志：median → compress，且预算内未越权
        evs = [e for e in events.read_events(self.cfg, event="budget_guard")
               if e.get("rule") == "median"]
        self.assertTrue(any(e["action"] == "compress" for e in evs), evs)
        self.assertLessEqual(prep["token_estimate"], 8000)
        # 历史仍可供模型使用（压缩后摘要保留目标/约束/决策/路径/下一步）
        dumped = json.dumps(prep["messages"], ensure_ascii=False)
        self.assertIn("保留目标", dumped)
        self.assertIn("已确认", dumped)


class GuardrailToolOutputTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        (self.home / "work").mkdir(parents=True)
        (self.home / "inbox").mkdir(parents=True)
        self.cfg = Config(home=self.home, env={"LINREN_HOME": str(self.home)})
        self.store = TaskStore(self.cfg)
        self.ws = TaskWorkspace(self.cfg, self.store)
        self.store.create("工具输出", task_id="tool_t1")

    def tearDown(self):
        self.tmp.cleanup()

    def test_tool_output_over_4kb_force_persist_and_log(self):
        big = "".join("行 %04d: 关键结果数据\n" % i for i in range(500))
        stub = _StubExecutor({"stdout": big, "stderr": "", "exitCode": 0, "ok": True})
        adapter = ExecToolAdapter(self.cfg, task_id="tool_t1",
                                  workspace=self.ws, executor=stub)
        good, out, err = adapter.execute("cat big.log", trace_id="tr-tool-1")
        self.assertTrue(good, err)
        self.assertTrue(out["persisted"])
        self.assertFalse(out["inline"])
        self.assertTrue(out["summary"])
        self.assertTrue(out["output_path"].startswith("tasks/tool_t1/outputs/"))
        evs = [e for e in events.read_events(self.cfg, event="budget_guard")
               if e.get("rule") == "tool_output"]
        self.assertEqual(len(evs), 1, evs)
        ev = evs[0]
        self.assertEqual(ev["action"], "force_persist")
        self.assertEqual(ev["threshold"], 4096)
        self.assertGreater(ev["actual"], 4096)
        self.assertEqual(ev["task_id"], "tool_t1")
        self.assertEqual(ev["trace_id"], "tr-tool-1")

    def test_zero_config_falls_back_to_4096_for_adapter(self):
        cfg0 = Config(home=self.home, env={"LINREN_HOME": str(self.home)},
                      tool_inline_output_bytes=0)
        self.assertEqual(cfg0.tool_inline_output_bytes, 4096)
        small = "a" * 3000
        stub_small = _StubExecutor({"stdout": small, "stderr": "", "exitCode": 0, "ok": True})
        adapter = ExecToolAdapter(cfg0, task_id="tool_t1",
                                  workspace=self.ws, executor=stub_small)
        good, out, err = adapter.execute("echo small")
        self.assertTrue(good, err)
        self.assertTrue(out["inline"])
        self.assertFalse(out["persisted"])
        large = "b" * 5000
        stub_large = _StubExecutor({"stdout": large, "stderr": "", "exitCode": 0, "ok": True})
        adapter2 = ExecToolAdapter(cfg0, task_id="tool_t1",
                                   workspace=self.ws, executor=stub_large)
        good, out2, err = adapter2.execute("echo large")
        self.assertTrue(good, err)
        self.assertTrue(out2["persisted"])

    def test_agent_persist_path_also_logs_budget_guard(self):
        spec = importlib.util.spec_from_file_location("linren_agent_r16_03", AGENT_DIR / "linren-agent.py")
        agent = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(agent)
        old_env = dict(os.environ)
        try:
            os.environ["LINREN_HOME"] = str(self.home)
            cfg = Config.load(home=self.home, env={"LINREN_HOME": str(self.home)})
            data = {"results": [{"command": "cat big", "stdout": "z" * 9000,
                                 "stderr": "", "exitCode": 0, "display": "cat big"}]}
            out = agent._persist_ai_exec_outputs(
                {"source": "ai", "contextTaskId": "tool_ai", "contextTraceId": "tr-ai"},
                data)
            self.assertIn("output", out["results"][0])
            evs = [e for e in events.read_events(cfg, event="budget_guard")
                   if e.get("rule") == "tool_output"]
            self.assertEqual(len(evs), 1, evs)
            self.assertEqual(evs[0]["task_id"], "tool_ai")
            self.assertEqual(evs[0]["action"], "force_persist")
        finally:
            os.environ.clear()
            os.environ.update(old_env)


if __name__ == "__main__":
    unittest.main()
