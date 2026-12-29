"""R15-06：ExecToolAdapter 工具输出落盘、摘要+指针、偏移读取与前端契约测试。"""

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
from core.tasks.task_store import TaskStore  # noqa: E402
from core.tasks.workspace import TaskWorkspace  # noqa: E402
from core.tools.exec_adapter import (  # noqa: E402
    ExecToolAdapter, format_exec_output,
)

ADAPTER_SRC = AGENT_DIR / "core/tools/exec_adapter.py"
AGENT_SRC = AGENT_DIR / "linren-agent.py"


class _StubExecutor:
    def __init__(self, result):
        self.result = result
        self.calls = []

    def __call__(self, command, cwd=None, timeout=None):
        self.calls.append({"command": command, "cwd": cwd, "timeout": timeout})
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class ExecAdapterTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        (self.home / "work").mkdir(parents=True)
        (self.home / "inbox").mkdir(parents=True)
        self.cfg = Config(home=self.home, env={"LINREN_HOME": str(self.home)})
        self.store = TaskStore(self.cfg)
        self.ws = TaskWorkspace(self.cfg, self.store)
        good, _task, err = self.store.create("跑命令", task_id="t1")
        self.assertTrue(good, err)

    def tearDown(self):
        self.tmp.cleanup()

    def test_large_output_persisted_summary_and_pointer(self):
        big = "".join("行 %04d: 关键结果 ABCDEFG\n" % i for i in range(600))
        self.assertGreater(len(big.encode("utf-8")), 10 * 1024)
        stub = _StubExecutor({"stdout": big, "stderr": "", "exitCode": 0, "ok": True})
        adapter = ExecToolAdapter(self.cfg, task_id="t1", workspace=self.ws, executor=stub)
        good, out, err = adapter.execute("cat big.log")
        self.assertTrue(good, err)
        self.assertTrue(out["persisted"])
        self.assertFalse(out["inline"])
        self.assertEqual(out["exit_code"], 0)
        expected_text0 = format_exec_output("cat big.log", big, "", 0)
        self.assertEqual(out["total_bytes"], len(expected_text0.encode("utf-8")))
        self.assertFalse(out["truncated"])
        # 大输出不回传完整 stdout/stderr
        self.assertNotIn("stdout", out)
        self.assertNotIn("stderr", out)
        self.assertTrue(out["summary"])
        self.assertIn("exit_code=0", out["summary"])
        # 指针为相对 LINREN_HOME 的路径，不暴露宿主绝对路径
        ptr = out["output_path"]
        self.assertTrue(ptr.startswith("tasks/t1/outputs/"), ptr)
        self.assertTrue(ptr.endswith(".txt"))
        self.assertNotIn(str(self.home), ptr)
        self.assertNotIn("/tmp", ptr)
        oid = out["output_id"]
        self.assertRegex(oid, r"^[A-Za-z0-9_-]{1,64}$")
        # 可按指针读回全文（偏移读取）
        p1 = adapter.read_output("t1", oid, offset=0, limit=100)
        self.assertTrue(p1[0], p1[2])
        self.assertEqual(p1[1]["total_bytes"], len(format_exec_output(
            "cat big.log", big, "", 0).encode("utf-8")))
        full = []
        offset = 0
        bytes_read = 0
        guard = 0
        while True:
            good_r, part, rerr = adapter.read_output("t1", oid, offset=offset, limit=1024)
            self.assertTrue(good_r, rerr)
            self.assertEqual(part["offset"], offset)
            self.assertGreater(part["bytes_read"], 0)
            full.append(part["content"])
            bytes_read += part["bytes_read"]
            if part["eof"]:
                break
            offset = part["next_offset"]
            guard += 1
            self.assertLess(guard, 100)
        expected_text = format_exec_output("cat big.log", big, "", 0)
        expected_raw = expected_text.encode("utf-8")
        self.assertEqual(bytes_read, len(expected_raw))
        self.assertIn("=== stdout ===", "".join(full))
        self.assertIn(big.strip().splitlines()[-1], "".join(full))
        # 一次读全：内容与落盘原文一致
        whole = adapter.read_output("t1", oid, offset=0)
        self.assertTrue(whole[0], whole[2])
        self.assertEqual(whole[1]["content"], expected_text)
        self.assertTrue(whole[1]["eof"])
        self.assertEqual(whole[1]["total_bytes"], len(expected_raw))
        self.assertEqual((self.home / ptr).stat().st_size, len(expected_raw))
        # 按 output_path 读取
        byp = self.ws.read_output_by_path("t1", ptr, offset=0, limit=50)
        self.assertTrue(byp[0], byp[2])
        self.assertEqual(byp[1]["content"],
                         expected_raw[:50].decode("utf-8", "replace"))
        self.assertEqual(byp[1]["total_bytes"], len(expected_raw))
        # 越界偏移返回空 + 总大小
        eof = adapter.read_output("t1", oid, offset=10 ** 9, limit=10)
        self.assertTrue(eof[0], eof[2])
        self.assertEqual(eof[1]["content"], "")
        self.assertTrue(eof[1]["eof"])
        self.assertEqual(eof[1]["total_bytes"], len(expected_raw))
        # 任务工作集登记摘要与指针（不存完整输出）
        good_t, task, _ = self.store.get("t1")
        self.assertTrue(good_t)
        recs = task.get("tool_outputs") or []
        self.assertEqual(len(recs), 1)
        self.assertEqual(recs[0]["output_id"], oid)
        self.assertEqual(recs[0]["path"], ptr)
        self.assertLessEqual(len(recs[0]["summary"]), 500)
        self.assertEqual(recs[0]["total_bytes"], out["total_bytes"])
        task_json = (self.home / "tasks/t1/task.json").read_text(encoding="utf-8")
        self.assertNotIn(big[:200], task_json)

    def test_failed_small_output_persisted_with_streams_and_exit_code(self):
        res = {"stdout": "部分输出\n", "stderr": "fatal: 权限被拒绝\n",
               "exitCode": 3, "ok": False, "errorClass": "nonzero_exit"}
        stub = _StubExecutor(res)
        adapter = ExecToolAdapter(self.cfg, task_id="t1", workspace=self.ws, executor=stub)
        good, out, err = adapter.execute("rm /etc/passwd")
        self.assertTrue(good, err)
        self.assertTrue(out["persisted"])
        self.assertFalse(out["inline"])
        self.assertEqual(out["exit_code"], 3)
        # 失败的小输出落盘同时保留内联字段（界面兼容）
        self.assertEqual(out["stdout"], "部分输出\n")
        self.assertEqual(out["stderr"], "fatal: 权限被拒绝\n")
        self.assertTrue(out["summary"])
        self.assertIn("fatal", out["summary"])
        self.assertIn("exit_code=3", out["summary"])
        # 文件里保留 stdout/stderr/exit_code 明确分界
        good_r, part, rerr = adapter.read_output("t1", out["output_id"], offset=0)
        self.assertTrue(good_r, rerr)
        self.assertIn("=== stdout ===", part["content"])
        self.assertIn("=== stderr ===", part["content"])
        self.assertIn("fatal: 权限被拒绝", part["content"])
        self.assertIn("=== exit_code: 3 ===", part["content"])
        meta = self.ws.get_output_meta("t1", out["output_id"])
        self.assertTrue(meta[0], meta[2])
        self.assertEqual(meta[1]["exit_code"], 3)
        self.assertEqual(meta[1]["summary"], out["summary"])
        self.assertEqual(meta[1]["source"], "exec")

    def test_small_success_output_inline_no_file(self):
        res = {"stdout": "ok\n", "stderr": "", "exitCode": 0, "ok": True}
        stub = _StubExecutor(res)
        adapter = ExecToolAdapter(self.cfg, task_id="t1", workspace=self.ws, executor=stub)
        good, out, err = adapter.execute("echo ok")
        self.assertTrue(good, err)
        self.assertTrue(out["inline"])
        self.assertFalse(out["persisted"])
        self.assertEqual(out["stdout"], "ok\n")
        self.assertEqual(out["exit_code"], 0)
        listing = self.ws.list_outputs("t1")
        self.assertTrue(listing[0], listing[2])
        self.assertEqual(listing[1]["count"], 0)
        task = self.store.get("t1")[1]
        self.assertEqual(task.get("tool_outputs"), [])

    def test_invalid_arguments_and_dependency_failure(self):
        adapter = ExecToolAdapter(self.cfg, task_id="t1", workspace=self.ws,
                                  executor=_StubExecutor({"stdout": "x"}))
        good, _p, err = adapter.execute("   ")
        self.assertFalse(good)
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        good, _p, err = adapter.execute("ls", cwd="")
        self.assertFalse(good)
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        good, _p, err = adapter.execute("ls", timeout=0)
        self.assertFalse(good)
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        good, _p, err = adapter.execute("ls", task_id="bad id!")
        self.assertFalse(good)
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        good, _p, err = adapter.execute("ls", task_id="missing")
        self.assertFalse(good)
        self.assertEqual(err["code"], "NOT_FOUND")
        boom = ExecToolAdapter(self.cfg, task_id="t1", workspace=self.ws,
                               executor=_StubExecutor(RuntimeError("execer down")))
        good, _p, err = boom.execute("ls")
        self.assertFalse(good)
        self.assertEqual(err["code"], "DEPENDENCY_FAILED")
        self.assertIn("execer down", err["message"])

    def test_respects_configured_inline_limit(self):
        cfg = Config(home=self.home, env={"LINREN_HOME": str(self.home)},
                     tool_inline_output_bytes=8)
        big = "0123456789"
        stub = _StubExecutor({"stdout": big, "stderr": "", "exitCode": 0, "ok": True})
        adapter = ExecToolAdapter(cfg, task_id="t1", workspace=self.ws, executor=stub)
        good, out, err = adapter.execute("echo 0123456789")
        self.assertTrue(good, err)
        self.assertTrue(out["persisted"])
        self.assertEqual(out["total_bytes"], len(
            format_exec_output("echo 0123456789", big, "", 0).encode("utf-8")))
        self.assertEqual(out["output_path"].split("/")[0], "tasks")


class PersistAiOutputsTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location("linren_agent_r15_06", AGENT_DIR / "linren-agent.py")
        cls.agent = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.agent)

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        (self.home / "work").mkdir(parents=True)
        (self.home / "inbox").mkdir(parents=True)
        self._old_env = dict(os.environ)
        os.environ["LINREN_HOME"] = str(self.home)
        self.cfg = Config.load()
        self.store = TaskStore(self.cfg)
        self.ws = TaskWorkspace(self.cfg, self.store)

    def tearDown(self):
        os.environ.clear()
        os.environ.update(self._old_env)
        self.tmp.cleanup()

    def test_ai_tool_results_large_and_failed_persisted_without_changing_originals(self):
        big = ("stdout-line-" + ("x" * 80) + "\n") * 100
        body = {"source": "ai", "sessionId": "sess_1", "contextTaskId": "sess_1"}
        data = {"results": [
            {"command": "cat big", "stdout": big, "stderr": "", "exitCode": 0, "display": "cat big"},
            {"command": "false", "stdout": "", "stderr": "boom\n", "exitCode": 1, "display": "false"},
            {"command": "echo hi", "stdout": "hi\n", "stderr": "", "exitCode": 0, "display": "echo hi"},
        ]}
        out = self.agent._persist_ai_exec_outputs(body, data)
        self.assertEqual(out["contextTaskId"], "sess_1")
        r0, r1, r2 = out["results"]
        # 原有字段保持不变（前端与 CLI 兼容）
        self.assertEqual(r0["stdout"], big)
        self.assertEqual(r0["exitCode"], 0)
        self.assertEqual(r0["display"], "cat big")
        self.assertEqual(r1["stderr"], "boom\n")
        self.assertEqual(r1["exitCode"], 1)
        # 大输出：只附摘要+指针
        o0 = r0["output"]
        self.assertTrue(o0["persisted"])
        self.assertTrue(o0["summary"])
        self.assertTrue(o0["summary_available"])
        self.assertEqual(o0["output_path"].split("/")[0:1], ["tasks"])
        self.assertNotIn(str(self.home), json.dumps(o0, ensure_ascii=False))
        self.assertEqual(o0["total_bytes"], len(
            format_exec_output("cat big", big, "", 0).encode("utf-8")))
        self.assertFalse(o0["truncated"])
        # 失败的小输出也落盘
        o1 = r1["output"]
        self.assertTrue(o1["persisted"])
        self.assertEqual(o1["exit_code"], 1)
        self.assertIn("boom", o1["summary"])
        # 小的成功输出不落盘、不附 output
        self.assertNotIn("output", r2)
        # 任务自动创建并登记工作集输出指针
        good, task, _ = self.store.get("sess_1")
        self.assertTrue(good)
        self.assertEqual(len(task["tool_outputs"]), 2)
        # 可按指针读回完整内容
        good_r, part, rerr = self.ws.read_output("sess_1", o1["output_id"], offset=0)
        self.assertTrue(good_r, rerr)
        self.assertIn("=== stderr ===\nboom", part["content"])
        self.assertIn("=== exit_code: 1 ===", part["content"])
        good_big, part_big, berr = self.ws.read_output("sess_1", o0["output_id"], offset=0)
        self.assertTrue(good_big, berr)
        self.assertIn("=== stdout ===", part_big["content"])
        self.assertIn("stdout-line-", part_big["content"])

    def test_non_ai_source_and_bad_tid_untouched(self):
        big = "y" * 9000
        data = {"results": [{"command": "cat", "stdout": big, "stderr": "", "exitCode": 0}]}
        out = self.agent._persist_ai_exec_outputs(
            {"source": "user", "contextTaskId": "x"}, data)
        self.assertNotIn("output", out["results"][0])
        self.assertFalse((self.home / "tasks").exists())
        # 非法 task id 会被清洗成合法 id
        agent = self.agent
        data2 = {"results": [{"command": "cat", "stdout": big, "stderr": "", "exitCode": 0}]}
        out2 = agent._persist_ai_exec_outputs(
            {"source": "ai", "contextTaskId": "../evil id"}, data2)
        tid = out2["contextTaskId"]
        self.assertRegex(tid, r"^[A-Za-z0-9_-]{1,64}$")
        self.assertTrue((self.home / "tasks" / tid / "task.json").is_file())

    def test_no_second_exec_pipeline_and_wiring(self):
        src = ADAPTER_SRC.read_text(encoding="utf-8")
        # 内部复用现有执行器，不新起 subprocess / 不重写执行内核
        self.assertIn("mod.run_one", src)
        self.assertNotIn("subprocess", src)
        self.assertNotIn("os.system", src)
        self.assertNotIn("Popen", src)
        # 非流式与 SSE 两条路径都只经过同一落盘函数
        agent_src = AGENT_SRC.read_text(encoding="utf-8")
        self.assertGreaterEqual(agent_src.count("data = _persist_ai_exec_outputs(body, data)"), 2)
        self.assertIn("self._json(data)", agent_src)
        self.assertIn('self._sse("done", data)', agent_src)
        idx_json = agent_src.index("data = _persist_ai_exec_outputs(body, data)\n            self._json(data)")
        idx_sse = agent_src.index('data = _persist_ai_exec_outputs(body, data)\n            self._sse("done", data)')
        self.assertTrue(idx_json < idx_sse)

if __name__ == "__main__":
    unittest.main()
