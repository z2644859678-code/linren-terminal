"""R15-03：任务工作集 TaskStore / TaskWorkspace / CLI 单测。"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "app/src/main/assets/linren/agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

from core.config import Config  # noqa: E402
from core.tasks.task_store import TaskStore  # noqa: E402
from core.tasks.workspace import TaskWorkspace, build_summary  # noqa: E402


class TaskBase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.cfg = Config(home=self.home, env={"LINREN_HOME": str(self.home)})
        self.store = TaskStore(self.cfg)
        self.ws = TaskWorkspace(self.cfg, self.store)

    def tearDown(self):
        self.tmp.cleanup()

    def mk_task(self, goal="整理磁盘", constraints=None, task_id=None, **kw):
        good, task, err = self.store.create(goal, constraints, task_id=task_id, **kw)
        self.assertTrue(good, err)
        return task


class TaskStoreTests(TaskBase):
    def test_create_get_and_file_format(self):
        t = self.mk_task(task_id="t_alpha")
        self.assertEqual(t["task_id"], "t_alpha")
        self.assertEqual(t["version"], 0)
        self.assertEqual(t["status"], "active")
        self.assertEqual(t["constraints"], [])
        self.assertEqual(t["refs"], [])
        self.assertEqual(t["open_items"], [])
        self.assertIsInstance(t["created_at"], int)
        raw = self.cfg.task_file("t_alpha").read_bytes()
        self.assertFalse(raw.startswith(b"\xef\xbb\xbf"))
        text = raw.decode("utf-8")
        self.assertIn('\n  "task_id"', text)
        self.assertTrue(text.endswith("\n"))
        good, got, err = self.store.get("t_alpha")
        self.assertTrue(good)
        self.assertEqual(got["goal"], "整理磁盘")
        self.assertNotIn("/root", json.dumps(got, ensure_ascii=False))

    def test_create_idempotent_and_conflict(self):
        t1 = self.mk_task(goal="g1", task_id="same")
        good, t2, err = self.store.create("g1", task_id="same")
        self.assertTrue(good, err)
        self.assertEqual(t2["version"], t1["version"])
        self.assertEqual(t2["created_at"], t1["created_at"])
        good, _, err = self.store.create("g2", task_id="same")
        self.assertFalse(good)
        self.assertEqual(err["code"], "CONFLICT")

    def test_invalid_ids_and_args(self):
        for bad in ("../evil", "a/b", "", "x" * 65, "中文"):
            good, _, err = self.store.create("g", task_id=bad)
            self.assertFalse(good)
            self.assertEqual(err["code"], "INVALID_ARGUMENT", bad)
        good, _, err = self.store.get("../x")
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        good, _, err = self.store.create("   ")
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        good, _, err = self.store.create("g", constraints="not-list")
        self.assertEqual(err["code"], "INVALID_ARGUMENT")

    def test_update_version_and_constraints_none_vs_empty(self):
        t = self.mk_task(constraints=["不要删 /etc", "先备份"])
        self.assertEqual(t["constraints"], ["不要删 /etc", "先备份"])
        good, same, err = self.store.update(t["task_id"], constraints=None)
        self.assertTrue(good)
        self.assertEqual(same["constraints"], ["不要删 /etc", "先备份"])
        self.assertEqual(same["version"], 0)  # 无变化不涨版本（幂等）
        good, cleared, err = self.store.update(t["task_id"], constraints=[], expected_version=0)
        self.assertTrue(good, err)
        self.assertEqual(cleared["constraints"], [])
        self.assertEqual(cleared["version"], 1)
        good, _, err = self.store.update(t["task_id"], goal="新目标", expected_version=0)
        self.assertFalse(good)
        self.assertEqual(err["code"], "CONFLICT")
        self.assertEqual(err["details"]["actual_version"], 1)
        good, updated, err = self.store.update(
            t["task_id"], goal="新目标", open_items=["搞定 x"], expected_version=1
        )
        self.assertTrue(good, err)
        self.assertEqual(updated["version"], 2)
        self.assertEqual(updated["goal"], "新目标")
        self.assertEqual(updated["open_items"], ["搞定 x"])

    def test_update_missing_and_corrupt(self):
        good, _, err = self.store.update("missing", goal="x")
        self.assertFalse(good)
        self.assertEqual(err["code"], "NOT_FOUND")
        path = self.cfg.task_file("bad")
        path.parent.mkdir(parents=True)
        path.write_text("{not json", encoding="utf-8")
        good, _, err = self.store.get("bad")
        self.assertFalse(good)
        self.assertEqual(err["code"], "IO_FAILED")
        good, payload, err = self.store.list()
        self.assertTrue(good)
        self.assertTrue(any(x["task_id"] == "bad" for x in payload["skipped"]))

    def test_unknown_fields_preserved(self):
        t = self.mk_task(task_id="keep")
        path = self.cfg.task_file("keep")
        raw = json.loads(path.read_text("utf-8"))
        raw["custom_field"] = {"a": 1}
        path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
        good, updated, err = self.store.update("keep", goal="改一下", expected_version=0)
        self.assertTrue(good, err)
        raw2 = json.loads(path.read_text("utf-8"))
        self.assertEqual(raw2["custom_field"], {"a": 1})

    def test_list_status_filter_and_delete_isolation(self):
        self.mk_task("a", task_id="a")
        self.mk_task("b", task_id="b", status="paused")
        good, payload, _ = self.store.list()
        self.assertEqual(payload["count"], 2)
        good, payload, _ = self.store.list(status="paused")
        self.assertEqual([x["task_id"] for x in payload["tasks"]], ["b"])
        # 相邻任务目录不能被误删
        self.assertEqual(self.cfg.task_file("a").exists(), True)
        good, res, err = self.store.delete("b")
        self.assertTrue(good, err)
        self.assertTrue(res["deleted"])
        self.assertFalse(self.cfg.task_dir("b").exists())
        self.assertTrue(self.cfg.task_file("a").exists())
        good, res, err = self.store.delete("b")
        self.assertTrue(good)
        self.assertFalse(res["deleted"])  # 幂等
        good, _, err = self.store.delete("../a")
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        self.assertTrue(self.cfg.task_file("a").exists())

    def test_concurrent_update_version_conflict(self):
        t = self.mk_task(task_id="race", goal="v0")
        barrier = threading.Barrier(2)
        results = []

        def worker(name):
            barrier.wait()
            results.append(self.store.update("race", goal=name, expected_version=0))

        threads = [threading.Thread(target=worker, args=(n,)) for n in ("A", "B")]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        oks = [r for r in results if r[0]]
        conflicts = [r for r in results if not r[0] and r[2]["code"] == "CONFLICT"]
        self.assertEqual(len(oks), 1)
        self.assertEqual(len(conflicts), 1)

    def test_cross_task_parallel_no_overwrite(self):
        n = 6
        for i in range(n):
            self.mk_task("g%d" % i, task_id="p%d" % i)
        errors = []

        def worker(i):
            try:
                for j in range(10):
                    good, _, err = self.store.update("p%d" % i, goal="g%d-%d" % (i, j), expected_version=None)
                    if not good:
                        errors.append(err)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=worker, args=(i,)) for i in range(n)]
        for th in threads:
            th.start()
        for th in threads:
            th.join()
        self.assertEqual(errors, [])
        for i in range(n):
            good, task, _ = self.store.get("p%d" % i)
            self.assertTrue(good)
            self.assertEqual(task["goal"], "g%d-9" % i)


class TaskWorkspaceTests(TaskBase):
    def test_attach_detach_list_resources(self):
        self.mk_task(task_id="t1")
        good, res, err = self.ws.attach_resource("t1", "work/a.txt", level=1, note="账单")
        self.assertTrue(good, err)
        self.assertEqual(len(res["resources"]), 1)
        good, res2, _ = self.ws.attach_resource("t1", "work/a.txt", level=1, note="账单")
        self.assertFalse(res2["changed"])  # 幂等
        good, res3, _ = self.ws.attach_resource("t1", "work/b.txt", level=2)
        self.assertEqual(len(res3["resources"]), 2)
        good, listed, _ = self.ws.list_resources("t1")
        self.assertEqual({r["resource_id"] for r in listed["resources"]}, {"work/a.txt", "work/b.txt"})
        good, det, _ = self.ws.detach_resource("t1", "work/a.txt")
        self.assertTrue(det["changed"])
        self.assertEqual(len(det["resources"]), 1)
        good, det2, _ = self.ws.detach_resource("t1", "work/a.txt")
        self.assertFalse(det2["changed"])
        good, _, err = self.ws.attach_resource("t1", "work/a.txt", level=9)
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        good, _, err = self.ws.attach_resource("t1", "../etc/passwd", level=1)
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        good, _, err = self.ws.attach_resource("nope", "work/a.txt", level=1)
        self.assertEqual(err["code"], "NOT_FOUND")

    def test_snapshot_backup_and_corruption_recovery(self):
        self.mk_task(task_id="snap")
        good, res, err = self.ws.save_snapshot("snap", {"dialogue": [{"role": "user", "content": "hi"}],
                                                        "next_steps": ["step1"]})
        self.assertTrue(good, err)
        self.assertEqual(res["schema_version"], 1)
        self.assertFalse(res["backed_up"])
        good, res2, err = self.ws.save_snapshot("snap", {"dialogue": [{"role": "user", "content": "v2"}]})
        self.assertTrue(good, err)
        self.assertTrue(res2["backed_up"])
        self.assertEqual(json.loads(self.cfg.snapshot_prev_file("snap").read_text("utf-8"))["dialogue"][0]["content"], "hi")
        good, loaded, _ = self.ws.load_snapshot("snap")
        self.assertTrue(good)
        self.assertEqual(loaded["recovered_from"], "main")
        self.assertEqual(loaded["snapshot"]["dialogue"][0]["content"], "v2")
        # 主文件损坏 -> 自动回退 prev
        self.cfg.snapshot_file("snap").write_text("{broken", encoding="utf-8")
        good, loaded, _ = self.ws.load_snapshot("snap")
        self.assertTrue(good)
        self.assertEqual(loaded["recovered_from"], "prev")
        self.assertEqual(loaded["snapshot"]["dialogue"][0]["content"], "hi")
        # 两份都坏 -> 返回可恢复错误，不静默清空
        self.cfg.snapshot_prev_file("snap").write_text("{broken", encoding="utf-8")
        good, _, err = self.ws.load_snapshot("snap")
        self.assertFalse(good)
        self.assertEqual(err["code"], "IO_FAILED")
        self.assertTrue(err["details"]["recoverable"])
        self.assertTrue(self.cfg.snapshot_file("snap").exists())
        self.assertTrue(self.cfg.snapshot_prev_file("snap").exists())

    def test_save_and_read_output_large_and_offsets(self):
        self.mk_task(task_id="out")
        big = ("开头行\n" + "普通内容" * 2000 + "\nERROR: 磁盘已满 /dev/sda1\n" + "x" * 6000 + "\n最后一行 END")
        good, ref, err = self.ws.save_output("out", content=big, source="exec",
                                             metadata={"exit_code": 1, "command": "df -h"})
        self.assertTrue(good, err)
        self.assertEqual(ref["total_bytes"], len(big.encode("utf-8")))
        self.assertTrue(ref["path"].startswith("tasks/out/outputs/"))
        self.assertNotIn("/tmp", ref["path"])
        self.assertEqual(ref["exit_code"], 1)
        self.assertIn("ERROR: 磁盘已满", ref["summary"])
        self.assertIn("END", ref["summary"])
        self.assertIn("exit_code=1", ref["summary"])
        self.assertNotIn("/root", json.dumps(ref, ensure_ascii=False))
        # 偏移读取
        raw = big.encode("utf-8")
        good, part, _ = self.ws.read_output("out", ref["output_id"], offset=10, limit=50)
        self.assertTrue(good)
        self.assertEqual(part["content"], raw[10:60].decode("utf-8", "replace"))
        self.assertEqual(part["next_offset"], 60)
        self.assertFalse(part["eof"])
        self.assertTrue(part["truncated"])
        # 越界返回空内容 + 总大小
        good, over, _ = self.ws.read_output("out", ref["output_id"], offset=len(raw) + 100, limit=10)
        self.assertTrue(good)
        self.assertEqual(over["content"], "")
        self.assertEqual(over["total_bytes"], len(raw))
        self.assertEqual(over["bytes_read"], 0)
        good, meta, _ = self.ws.get_output_meta("out", ref["output_id"])
        self.assertEqual(meta["output_id"], ref["output_id"])
        good, listed, _ = self.ws.list_outputs("out")
        self.assertEqual(listed["count"], 1)
        # 按 output_path 读取
        good, by_path, _ = self.ws.read_output_by_path("out", ref["path"], offset=0, limit=12)
        self.assertTrue(good)
        self.assertEqual(by_path["content"], raw[:12].decode("utf-8", "replace"))
        good, _, err = self.ws.read_output_by_path("out", "../evil.txt")
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        good, _, err = self.ws.read_output("out", "nope")
        self.assertEqual(err["code"], "NOT_FOUND")

    def test_save_output_summary_failure_marks_unavailable(self):
        self.mk_task(task_id="sf")
        with mock.patch("core.tasks.workspace.build_summary", side_effect=RuntimeError("boom")):
            good, ref, err = self.ws.save_output("sf", content="abc", source="exec")
        self.assertTrue(good, err)
        self.assertFalse(ref["summary_available"])
        self.assertEqual(ref["summary"], "")
        self.assertEqual(self.ws.read_output("sf", ref["output_id"])[1]["content"], "abc")

    def test_delete_task_removes_outputs_and_cache_only(self):
        self.mk_task(task_id="del")
        self.mk_task(task_id="keep")
        _, ref, _ = self.ws.save_output("del", content="hello", source="exec")
        _, ref2, _ = self.ws.save_output("keep", content="world", source="exec")
        self.cfg.context_cache_dir.mkdir(parents=True, exist_ok=True)
        (self.cfg.context_cache_dir / "a.json").write_text(json.dumps({"meta": {"task_id": "del"}}), encoding="utf-8")
        (self.cfg.context_cache_dir / "b.json").write_text(json.dumps({"meta": {"task_id": "keep"}}), encoding="utf-8")
        good, res, _ = self.store.delete("del")
        self.assertTrue(good)
        self.assertFalse(self.cfg.task_dir("del").exists())
        self.assertFalse((self.cfg.context_cache_dir / "a.json").exists())
        self.assertTrue((self.cfg.context_cache_dir / "b.json").exists())
        self.assertTrue(self.cfg.output_file("keep", ref2["output_id"]).exists())
        good, got, _ = self.ws.read_output("keep", ref2["output_id"])
        self.assertEqual(got["content"], "world")


class CliTests(TaskBase):
    def run_cli(self, *args):
        env = dict(os.environ)
        env["LINREN_HOME"] = str(self.home)
        proc = subprocess.run(
            [sys.executable, str(AGENT_DIR / "linren"), *args],
            capture_output=True, text=True, env=env, timeout=30,
        )
        return proc

    def test_task_list_show_resume_and_no_history_dump(self):
        self.mk_task(task_id="clitask", goal="排查网络", constraints=["不动防火墙"])
        self.ws.save_snapshot("clitask", {
            "dialogue": [{"role": "user", "content": "SECRET_DIALOGUE_MARKER"}],
            "next_steps": ["检查 DNS", "验证 apt"],
        })
        self.store.update("clitask", status="paused", open_items=["DNS 未确认"])
        p = self.run_cli("task", "list", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(p.stdout)
        self.assertTrue(data["ok"])
        self.assertEqual(data["data"]["count"], 1)
        self.assertEqual(data["data"]["tasks"][0]["task_id"], "clitask")
        p = self.run_cli("task", "show", "clitask", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        show = json.loads(p.stdout)["data"]
        self.assertEqual(show["task"]["constraints"], ["不动防火墙"])
        self.assertEqual(show["next_steps"], ["检查 DNS", "验证 apt"])
        self.assertEqual(show["task_path"], "tasks/clitask/task.json")
        self.assertNotIn("SECRET_DIALOGUE_MARKER", p.stdout)
        p_text = self.run_cli("task", "show", "clitask")
        self.assertEqual(p_text.returncode, 0)
        self.assertNotIn("SECRET_DIALOGUE_MARKER", p_text.stdout)
        p = self.run_cli("task", "resume", "clitask", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        res = json.loads(p.stdout)["data"]
        self.assertEqual(res["task"]["status"], "active")
        self.assertEqual(res["next_steps"], ["检查 DNS", "验证 apt"])
        self.assertEqual(res["task"]["open_items"], ["DNS 未确认"])
        # 不存在的任务返回结构化错误
        p = self.run_cli("task", "show", "nope", "--json")
        self.assertEqual(p.returncode, 1)
        err = json.loads(p.stderr)
        self.assertFalse(err["ok"])
        self.assertEqual(err["error"]["code"], "NOT_FOUND")

    def test_task_output_cli(self):
        self.mk_task(task_id="o1")
        _, ref, _ = self.ws.save_output("o1", content="0123456789" * 10, source="exec")
        p = self.run_cli("task", "output", "o1", ref["output_id"], "--offset", "5", "--limit", "5")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(p.stdout, "56789")
        p = self.run_cli("task", "output", "o1", "--path", ref["path"], "--offset", "0", "--limit", "3", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        self.assertEqual(json.loads(p.stdout)["data"]["content"], "012")


if __name__ == "__main__":
    unittest.main()
