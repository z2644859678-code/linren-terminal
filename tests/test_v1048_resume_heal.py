# -*- coding: utf-8 -*-
"""v1.0.37 断点续跑修复回归。

真机问题：
  1) 点「继续」后 DeepSeek 400：An assistant message with 'tool_calls' must be followed by
     tool messages responding to each 'tool_call_id'（历史里残留孤儿 tool_call，续跑永远卡死）；
  2) 设置页调大上限/预设后点「继续」仍按旧任务上限跑，额度用尽时原地失败（看起来「无法调整」）。
修复：
  - `_heal_tool_call_history` 在任何上游请求前/续跑前统一自愈配对（缺响应就地补占位、孤立丢弃）；
  - `_ensure_resume_headroom` 手动继续时若轮次/步数额度已用尽自动追加一段；
  - 前端「继续」请求体携带设置页刚调整的上限/预算/模式；
  - 轮次/步数硬顶放宽（1000 轮 / 2000 步）。
"""

import importlib.util
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = ROOT / "app/src/main/assets/linren/agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ai_chat = _load("linren_ai_chat_v1048", AGENT_DIR / "linren_ai_chat.py")
from core.session import constants as session_constants  # noqa: E402

JAVA_HOME = ROOT / "app/src/main/java/com/linren/terminal"

SYSTEM = {"role": "system", "content": "sys"}


def _tc(cid, name="exec"):
    return {"id": cid, "type": "function", "function": {"name": name, "arguments": "{}"}}


def _assistant(cids, text=""):
    return {"role": "assistant", "content": text, "tool_calls": [_tc(c) for c in cids]}


def _tool(cid, content="ok"):
    return {"role": "tool", "tool_call_id": cid, "name": "exec", "content": content}


def _pairs_ok(messages):
    """与上游相同的合法性校验：每个 assistant.tool_calls 之后必须紧跟覆盖所有 id 的 tool 消息。"""
    i, n = 0, len(messages)
    while i < n:
        m = messages[i]
        role = m.get("role") if isinstance(m, dict) else ""
        if role == "tool":
            return False, "lone tool at %d" % i
        if role == "assistant" and m.get("tool_calls"):
            ids = [str(c.get("id")) for c in m["tool_calls"]]
            got = []
            j = i + 1
            while j < n and isinstance(messages[j], dict) and messages[j].get("role") == "tool":
                got.append(str(messages[j].get("tool_call_id") or ""))
                j += 1
            if sorted(got) != sorted(ids):
                return False, "mismatch at %d: ids=%s got=%s" % (i, ids, got)
            i = j
            continue
        i += 1
    return True, ""


class HealToolCallHistoryTests(unittest.TestCase):
    def test_missing_response_gets_placeholder_right_after_assistant(self):
        # 复现截图场景：assistant 有 1 个 tool_call，却没有对应 tool 消息
        msgs = [SYSTEM, {"role": "user", "content": "go"}, _assistant(["call_00_az2xHKpbp7d6Ligkr4mA9260_0"])]
        out = ai_chat._heal_tool_call_history(msgs)
        ok, why = _pairs_ok(out)
        self.assertTrue(ok, why)
        self.assertEqual(out[2]["role"], "assistant")
        self.assertEqual(out[3]["role"], "tool")
        self.assertEqual(out[3]["tool_call_id"], "call_00_az2xHKpbp7d6Ligkr4mA9260_0")
        self.assertIn("未执行或未返回结果", out[3]["content"])
        self.assertTrue(out[3].get("is_error"))

    def test_partial_batch_answers_keep_order_and_fill_rest(self):
        msgs = [SYSTEM, {"role": "user", "content": "go"},
                _assistant(["c1", "c2", "c3"]), _tool("c1", "r1"), _tool("c3", "r3")]
        out = ai_chat._heal_tool_call_history(msgs)
        ok, why = _pairs_ok(out)
        self.assertTrue(ok, why)
        tools = [m for m in out if m["role"] == "tool"]
        self.assertEqual([t["tool_call_id"] for t in tools], ["c1", "c2", "c3"])
        self.assertEqual(tools[0]["content"], "r1")
        self.assertEqual(tools[2]["content"], "r3")
        self.assertIn("未执行或未返回结果", tools[1]["content"])

    def test_displaced_and_lone_tools_are_dropped_then_placeholder_inserted(self):
        # 旧断点：占位 tool 被追加到 user 之后（不在 assistant 紧后）+ 一条孤立 tool
        msgs = [SYSTEM, {"role": "user", "content": "go"},
                _assistant(["x1"]), {"role": "user", "content": "补充要求"},
                _tool("x1", "占位"), _tool("ghost", "孤儿"), {"role": "assistant", "content": "ok"}]
        out = ai_chat._heal_tool_call_history(msgs)
        ok, why = _pairs_ok(out)
        self.assertTrue(ok, why)
        # assistant 后紧跟新的占位 tool；中间 user 得以保留；孤儿 tool 被丢弃
        self.assertEqual([m["role"] for m in out],
                         ["system", "user", "assistant", "tool", "user", "assistant"])
        self.assertEqual(out[3]["tool_call_id"], "x1")
        self.assertEqual(out[4]["content"], "补充要求")
        self.assertFalse(any(m.get("tool_call_id") == "ghost" for m in out if m["role"] == "tool"))

    def test_healthy_history_untouched_and_idempotent(self):
        tool_msg = _tool("c1", "r1")
        msgs = [SYSTEM, {"role": "user", "content": "go"}, _assistant(["c1"]),
                tool_msg, {"role": "assistant", "content": "final"}]
        out = ai_chat._heal_tool_call_history(msgs)
        self.assertEqual(len(out), len(msgs))
        for a, b in zip(out, msgs):
            self.assertIs(a, b)
        outs = ai_chat._heal_tool_call_history(out)
        self.assertEqual(len(outs), len(out))
        ok, why = _pairs_ok(outs)
        self.assertTrue(ok, why)

    def test_empty_tool_calls_list_removed_and_ids_kept(self):
        msgs = [{"role": "assistant", "content": "hi", "tool_calls": []},
                {"role": "assistant", "content": "hi2", "tool_calls": [{"type": "function", "function": {"name": "x"}}]}]
        out = ai_chat._heal_tool_call_history(msgs)
        self.assertEqual(len(out), 2)
        self.assertNotIn("tool_calls", out[0])
        self.assertNotIn("tool_calls", out[1])


class RepairResumeStateTests(unittest.TestCase):
    def test_approval_tool_call_popped_from_queue_is_answered(self):
        # 审批触发的 tool_call 已从 pendingQueue 弹出（只留在 pendingApproval），中断后继续必须补占位
        task = {
            "toolMessages": [{"role": "user", "content": "go"}, _assistant(["call_wait_0"])],
            "pendingQueue": [],
            "pendingApproval": {"toolCallId": "call_wait_0", "toolName": "exec"},
        }
        ai_chat._repair_resume_state(task)
        ok, why = _pairs_ok(task["toolMessages"])
        self.assertTrue(ok, why)
        self.assertEqual(task["toolMessages"][2]["tool_call_id"], "call_wait_0")
        self.assertIsNone(task["pendingApproval"])

    def test_pending_queue_steps_and_broken_tail(self):
        task = {
            "toolMessages": [{"role": "user", "content": "go"}, _assistant(["c1", "c2"])],
            "pendingQueue": [_tc("c2")],
        }
        ai_chat._repair_resume_state(task)
        ok, why = _pairs_ok(task["toolMessages"])
        self.assertTrue(ok, why)
        self.assertEqual([m["tool_call_id"] for m in task["toolMessages"] if m["role"] == "tool"], ["c1", "c2"])
        self.assertEqual(task["pendingQueue"], [])

    def test_resumed_message_appended_after_repair_stays_valid(self):
        task = {
            "toolMessages": [{"role": "user", "content": "go"}, _assistant(["c1"])],
            "pendingQueue": [],
        }
        ai_chat._repair_resume_state(task)
        task["toolMessages"].append({"role": "user", "content": "再补一点"})
        msgs = ai_chat._heal_tool_call_history(task["toolMessages"])
        ok, why = _pairs_ok(msgs)
        self.assertTrue(ok, why)
        self.assertEqual(msgs[-1]["content"], "再补一点")


class ResumeHeadroomTests(unittest.TestCase):
    def test_rounds_exhausted_gets_headroom(self):
        task = {"rounds": 40, "maxRounds": 40, "step": 10, "maxToolSteps": 80}
        bumped = ai_chat._ensure_resume_headroom(task)
        self.assertEqual(task["maxRounds"], 60)
        self.assertEqual(bumped, {"maxRounds": 60})
        self.assertEqual(task["maxToolSteps"], 80)

    def test_room_is_enough_no_bump(self):
        task = {"rounds": 15, "maxRounds": 120, "step": 15, "maxToolSteps": 300}
        self.assertEqual(ai_chat._ensure_resume_headroom(task), {})
        self.assertEqual(task["maxRounds"], 120)

    def test_steps_exhausted_gets_headroom_and_respects_cap(self):
        task = {"rounds": 5, "maxRounds": 10, "step": 500, "maxToolSteps": 500}
        bumped = ai_chat._ensure_resume_headroom(task)
        self.assertEqual(task["maxToolSteps"], 540)
        self.assertEqual(bumped.get("maxToolSteps"), 540)
        task2 = {"rounds": 1000, "maxRounds": 1000, "step": 5, "maxToolSteps": 10}
        ai_chat._ensure_resume_headroom(task2)
        self.assertEqual(task2["maxRounds"], 1000)  # 已到硬顶不再越过

    def test_caps_relaxed_for_long_tasks(self):
        self.assertEqual(session_constants.MAX_TOOL_ROUNDS_CAP, 1000)
        self.assertEqual(session_constants.MAX_TOOL_STEPS_CAP, 2000)


class StaticContractTests(unittest.TestCase):
    def test_backend_calls_heal_and_headroom(self):
        src = (AGENT_DIR / "linren_ai_chat.py").read_text(encoding="utf-8")
        self.assertIn("messages = _heal_tool_call_history(messages)", src)
        self.assertIn("_ensure_resume_headroom(task)\n        _repair_resume_state(task)", src)
        self.assertIn("task[\"toolMessages\"] = _heal_tool_call_history(tms)", src)
        self.assertIn("HEAL_TOOL_PLACEHOLDER = ", src)

    def test_frontend_resume_sends_current_limits(self):
        home = (JAVA_HOME / "LinrenHome.kt").read_text(encoding="utf-8")
        self.assertIn("private fun withLimits(body: JSONObject): JSONObject", home)
        self.assertIn("withLimits(JSONObject().put(\"taskId\", t.taskId))", home)
        self.assertIn("put(\"maxRounds\", c.maxRounds)", home)
        self.assertIn("put(\"contextBudgetTokens\", c.contextBudgetTokens)", home)
        self.assertIn("maxRounds = maxRounds.coerceIn(4, 1000)", home)
        self.assertIn("maxToolSteps = maxToolSteps.coerceIn(10, 2000)", home)
        # 输入框发送续跑也带上限
        self.assertIn("runRecoverStream(pt, \"/api/ai/task/${pt.taskId}/resume\", withLimits(", home)

    def test_settings_copy_shows_new_ranges(self):
        st = (JAVA_HOME / "LinrenSettings.kt").read_text(encoding="utf-8")
        self.assertIn("范围 4–1000", st)
        self.assertIn("范围 10–2000", st)


if __name__ == "__main__":
    unittest.main()
