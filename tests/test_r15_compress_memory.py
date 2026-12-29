"""R15-07：任务历史压缩、旧会话只读迁移与长期记忆 MEMORY.md 测试。"""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "app/src/main/assets/linren/agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

from core.config import Config  # noqa: E402
from core.context.runtime import build_core, prepare_chat_request  # noqa: E402
from core.memory.store import MemoryStore  # noqa: E402
from core.tasks.compression import TaskCompressor  # noqa: E402
from core.tasks.legacy_migration import LegacySessionMigrator  # noqa: E402
from core.tasks.task_store import TaskStore  # noqa: E402
from core.tasks.workspace import TaskWorkspace  # noqa: E402


class CompressBase(unittest.TestCase):
    budget = {"always": 800, "task_working_set": 1500, "max_request": 6000}

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        (self.home / "work").mkdir(parents=True)
        (self.home / "inbox").mkdir(parents=True)
        self.cfg = Config(home=self.home, env={"LINREN_HOME": str(self.home)},
                          context_budget=dict(self.budget))
        self.store = TaskStore(self.cfg)
        self.ws = TaskWorkspace(self.cfg, self.store)
        self.comp = TaskCompressor(self.cfg, self.store, self.ws)

    def tearDown(self):
        self.tmp.cleanup()

    def _huge_dialogue(self):
        out = []
        for i in range(20):
            out.append({"role": "user",
                        "content": "第 %d 轮：继续检查旧日志迁移进度，目标仍是把 7 天前的日志打包到 work/archive/logs.tar.gz。" % i,
                        "ts": i * 2 + 1})
            out.append({"role": "assistant",
                        "content": "第 %d 轮已确认：采用分片归档策略，失败原因记录为权限不足，下一步还要验证 md5 并检查 /root/.linren/work 目录。" % i,
                        "ts": i * 2 + 2})
        return out

    def _long_dialogue(self):
        return [
            {"role": "user", "content": "我们要迁移旧日志，先确认范围。目标是把 /root/.linren/work 下 7 天前的日志打包。", "ts": 1},
            {"role": "assistant", "content": "已确认方案：采用 tar.gz 归档，输出到 work/archive/logs.tar.gz，不删除原始日志。", "ts": 2},
            {"role": "user", "content": "上次脚本报错 failed: 权限被拒绝，因为目标目录只读。", "ts": 3},
            {"role": "assistant", "content": "失败原因已经定位，接下来需要改写到 /tmp 再移动，下一步还要验证 md5。", "ts": 4},
            {"role": "user", "content": "决定保留备份路径 work/backup/logs.bak 作为兜底。", "ts": 5},
            {"role": "assistant", "content": "确认，后续步骤是检查磁盘空间并更新说明文档 docs/ops.md。", "ts": 6},
            {"role": "user", "content": "再确认一下权限问题是否解决，不要让脚本超时。", "ts": 7},
            {"role": "assistant", "content": "已确认权限问题修复，下一步只剩下最终验收和写报告 report.md。", "ts": 8},
        ]


class CompressionTests(CompressBase):
    def test_compress_preserves_full_record_and_required_fields(self):
        good, task, err = self.store.create("迁移旧日志", ["不要删原日志", "先备份"], task_id="c1")
        self.assertTrue(good, err)
        self.store.update("c1", open_items=["确认 7 天范围", "验证归档"])
        dialogue = self._long_dialogue()
        self.ws.save_snapshot("c1", {"dialogue": dialogue})
        before_task = self.store.get("c1")[1]

        good, res, err = self.comp.compress("c1", cut_index=6)
        self.assertTrue(good, err)
        self.assertTrue(res["compressed"])
        self.assertEqual((res["from"], res["to"]), (0, 6))
        self.assertEqual(res["compressed_messages"], 6)
        self.assertEqual(res["kept_messages"], 2)

        # 完整记录先落盘：archive 含完整任务、完整快照与被压缩消息
        archive_rel = res["archive_path"]
        self.assertTrue(archive_rel.startswith("tasks/c1/history/"))
        self.assertNotIn(str(self.home), archive_rel)
        archive = json.loads((self.home / archive_rel).read_text(encoding="utf-8"))
        self.assertEqual(archive["schema_version"], 1)
        self.assertEqual(archive["task_id"], "c1")
        self.assertEqual(len(archive["full_snapshot"]["dialogue"]), len(dialogue))
        self.assertEqual(len(archive["compressed_messages"]), 6)
        self.assertEqual(archive["full_task"]["goal"], "迁移旧日志")

        # 快照保留完整对话、只推进压缩指针
        good_s, snap_data, _ = self.ws.load_snapshot("c1")
        self.assertTrue(good_s)
        snap = snap_data["snapshot"]
        self.assertEqual(len(snap["dialogue"]), len(dialogue))
        self.assertEqual(snap["compressed_upto"], 6)
        self.assertEqual(snap["compressions"][-1]["archive_path"], archive_rel)

        # 任务摘要保留六类关键信息 + 原始约束/未完成事项
        after = self.store.get("c1")[1]
        self.assertGreater(after["version"], before_task["version"])
        self.assertEqual(after["constraints"], ["不要删原日志", "先备份"])
        self.assertEqual(after["open_items"], ["确认 7 天范围", "验证归档"])
        summary = after["summary"]
        for heading in ("【目标】", "【约束】", "【已确认决策】", "【失败原因】",
                        "【文件路径】", "【下一步】"):
            self.assertIn(heading, summary)
        self.assertIn("迁移旧日志", summary)
        self.assertIn("不要删原日志", summary)
        self.assertIn("tar.gz", summary)          # 已确认决策
        self.assertIn("权限被拒绝", summary)      # 失败原因
        self.assertIn("work/archive/logs.tar.gz", summary)  # 文件路径
        self.assertIn("确认 7 天范围", summary)   # 下一步含未完成事项

        # 再次压缩：没有未压缩消息时幂等不动作
        good2, res2, err2 = self.comp.compress("c1")
        self.assertTrue(good2, err2)
        self.assertFalse(res2["compressed"])
        self.assertEqual(res2["reason"], "nothing_to_compress")
        archives = list((self.home / "tasks/c1/history").glob("*.json"))
        self.assertEqual(len(archives), 1)

    def test_only_current_task_is_compressed(self):
        self.store.create("任务 A", task_id="ta")
        self.store.create("任务 B", task_id="tb")
        self.ws.save_snapshot("ta", {"dialogue": [
            {"role": "user", "content": "A_SECRET_ONLY 决定采用方案 A"},
            {"role": "assistant", "content": "A 的失败原因：超时"},
        ]})
        self.ws.save_snapshot("tb", {"dialogue": [
            {"role": "user", "content": "B_SECRET_ONLY 决定采用方案 B"},
        ]})
        good, res, err = self.comp.compress("ta", cut_index=2)
        self.assertTrue(good, err)
        tb_task = self.store.get("tb")[1]
        tb_snap = self.ws.load_snapshot("tb")[1]["snapshot"]
        self.assertEqual(tb_task["summary"], "")
        self.assertEqual(tb_snap.get("compressed_upto", 0), 0)
        self.assertNotIn("A_SECRET_ONLY", json.dumps(tb_task, ensure_ascii=False))
        self.assertNotIn("B_SECRET_ONLY", self.store.get("ta")[1]["summary"])

    def test_archive_write_failure_aborts_without_changing_state(self):
        self.store.create("任务", task_id="cf")
        self.ws.save_snapshot("cf", {"dialogue": [
            {"role": "user", "content": "第一轮"},
            {"role": "assistant", "content": "第二轮"},
        ]})
        before_task = self.store.get("cf")[1]
        before_snap = self.ws.load_snapshot("cf")[1]["snapshot"]
        with mock.patch("core.tasks.compression.atomic.atomic_write_json",
                        side_effect=OSError("disk full")):
            good, res, err = self.comp.compress("cf", cut_index=2)
        self.assertFalse(good)
        self.assertEqual(err["code"], "IO_FAILED")
        self.assertEqual(self.store.get("cf")[1], before_task)
        self.assertEqual(self.ws.load_snapshot("cf")[1]["snapshot"], before_snap)
        self.assertFalse(list((self.home / "tasks/cf").glob("history/*.json")))

    def test_runtime_auto_compression_only_on_budget_overflow(self):
        core = build_core(self.cfg)
        body = {"linren": {"kind": "main", "task_id": "rt", "session_id": "rt",
                           "user_input": "第一问"}}
        # 初始空历史：不触发压缩
        good, data, err = prepare_chat_request(self.cfg, body, core)
        self.assertTrue(good, err)
        self.assertEqual(data.get("compressions", 0), 0)
        self.assertFalse((self.home / "tasks/rt/history").exists())

        # 写入超长历史：超工作集预算 → 自动压缩当前任务历史后成功构建
        dialogue = self._huge_dialogue()
        self.ws.save_snapshot("rt", {"dialogue": dialogue})
        body2 = {"linren": {"kind": "main", "task_id": "rt", "session_id": "rt",
                            "user_input": "继续执行下一步"}}
        good, data2, err2 = prepare_chat_request(self.cfg, body2, core)
        self.assertTrue(good, err2)
        self.assertGreaterEqual(data2.get("compressions", 0), 1)
        # 摘要进入 system 工作集，最近对话保留
        sys_text = "\n".join(str(m.get("content") or "") for m in data2["messages"])
        self.assertIn("【任务工作集】", sys_text)
        self.assertIn("【已确认决策】", sys_text)
        self.assertIn("下一步", sys_text)
        self.assertEqual(data2["messages"][-1]["content"], "继续执行下一步")
        # 完整历史仍在快照里，只推进 compressed_upto
        snap = self.ws.load_snapshot("rt")[1]["snapshot"]
        self.assertEqual(len(snap["dialogue"]), len(dialogue))
        self.assertGreater(snap["compressed_upto"], 0)
        self.assertTrue(list((self.home / "tasks/rt/history").glob("*.json")))
        # 下一轮不再重复压缩（历史已够小）
        good3, data3, err3 = prepare_chat_request(
            self.cfg, {"linren": {"kind": "main", "task_id": "rt", "session_id": "rt",
                                  "user_input": "再下一步"}}, core)
        self.assertTrue(good3, err3)

    def test_runtime_respects_compress_history_switch(self):
        cfg = Config(home=self.home, env={"LINREN_HOME": str(self.home)},
                     context_budget=dict(self.budget), compress_history=False)
        core = build_core(cfg)
        self.store.create("关闭压缩", task_id="noz")
        self.ws.save_snapshot("noz", {"dialogue": self._huge_dialogue()})
        good, data, err = prepare_chat_request(
            cfg, {"linren": {"kind": "main", "task_id": "noz", "session_id": "noz",
                             "user_input": "继续"}}, core)
        self.assertFalse(good)
        self.assertEqual(err["code"], "BUDGET_EXCEEDED")
        self.assertEqual(err["details"]["stage"], "history")
        self.assertEqual(self.store.get("noz")[1]["summary"], "")
        self.assertFalse((self.home / "tasks/noz/history").exists())


class LegacyMigrationTests(CompressBase):
    def _make_legacy(self, sid, facts, summary, raw=None):
        d = self.home / "work/sessions" / sid
        d.mkdir(parents=True)
        p = d / "ai-memory.json"
        if raw is not None:
            p.write_text(raw, encoding="utf-8")
        else:
            p.write_text(json.dumps({"facts": facts, "summary": summary,
                                     "updatedAt": 123}, ensure_ascii=False), encoding="utf-8")
        return p

    def test_indexes_legacy_session_readonly_and_idempotent(self):
        p = self._make_legacy("old_sess", ["偏好中文回答", "项目在 /root/work"],
                              "我们之前在排查磁盘占用问题，下一步检查日志。")
        before = p.read_bytes()
        before_stat = p.stat()
        m = LegacySessionMigrator(self.cfg, self.store)
        good, res, err = m.ensure_indexed()
        self.assertTrue(good, err)
        self.assertEqual(res["total"], 1)
        self.assertEqual(res["errors"], [])
        self.assertEqual(res["index_path"], "tasks/legacy_index.json")
        self.assertTrue(res["readonly_legacy"])
        # 原会话文件未被改动
        self.assertEqual(p.read_bytes(), before)
        self.assertEqual(p.stat().st_mtime_ns, before_stat.st_mtime_ns)
        # 生成任务索引与工作集
        idx = json.loads((self.home / "tasks/legacy_index.json").read_text(encoding="utf-8"))
        self.assertEqual(idx["sessions"]["old_sess"]["status"], "indexed")
        self.assertEqual(idx["sessions"]["old_sess"]["task_id"], "old_sess")
        good_t, task, err_t = self.store.get("old_sess")
        self.assertTrue(good_t, err_t)
        self.assertEqual(task["status"], "paused")
        self.assertTrue(task["meta"]["legacy"])
        self.assertIn("偏好中文回答", task["summary"])
        self.assertIn("磁盘占用", task["summary"])
        self.assertEqual(task["meta"]["legacy_facts"], ["偏好中文回答", "项目在 /root/work"])
        version = task["version"]
        # 幂等：再次扫描不重建、不涨版本
        good2, res2, _ = m.ensure_indexed()
        self.assertTrue(good2)
        self.assertEqual(res2["unchanged"], 1)
        self.assertEqual(self.store.get("old_sess")[1]["version"], version)
        # 兼容只读读取
        good_r, mem, err_r = m.read_legacy_memory("old_sess")
        self.assertTrue(good_r, err_r)
        self.assertEqual(mem["facts"], ["偏好中文回答", "项目在 /root/work"])
        self.assertIn("磁盘占用", mem["summary"])

    def test_corrupt_legacy_keeps_file_and_fallback_read(self):
        p = self._make_legacy("bad_sess", [], "", raw="{not json")
        before = p.read_bytes()
        m = LegacySessionMigrator(self.cfg, self.store)
        good, res, err = m.ensure_indexed()
        self.assertTrue(good, err)
        self.assertEqual(res["total"], 1)
        # 原文件保留不动
        self.assertEqual(p.read_bytes(), before)
        good_r, mem, err_r = m.read_legacy_memory("bad_sess")
        self.assertFalse(good_r)
        self.assertEqual(err_r["code"], "IO_FAILED")
        self.assertEqual(err_r["details"]["fallback"], "compat_read")
        # 仍生成带迁移提示的任务，不让旧会话消失
        entry = json.loads((self.home / "tasks/legacy_index.json").read_text(encoding="utf-8"))["sessions"]["bad_sess"]
        self.assertEqual(entry["status"], "fallback")
        self.assertTrue(entry.get("error"))
        good_t, task, _ = self.store.get("bad_sess")
        self.assertTrue(good_t)
        self.assertIn("无法解析", task["summary"])

    def test_symlink_session_excluded(self):
        outside = Path(self.tmp.name) / "outside"
        outside.mkdir()
        (outside / "ai-memory.json").write_text('{"facts":["x"],"summary":""}', encoding="utf-8")
        sessions = self.home / "work/sessions"
        sessions.mkdir(parents=True, exist_ok=True)
        (sessions / "evil").symlink_to(outside, target_is_directory=True)
        m = LegacySessionMigrator(self.cfg, self.store)
        self.assertNotIn("evil", m.legacy_sessions())
        self.assertFalse(m.has_legacy("evil"))
        good, res, err = m.ensure_indexed()
        self.assertTrue(good, err)
        self.assertEqual(res["total"], 0)

    def test_runtime_first_read_migrates_legacy_session(self):
        p = self._make_legacy("old2", ["用户叫小林"], "旧会话正在配置网络代理。")
        before = p.read_bytes()
        core = build_core(self.cfg)
        body = {"linren": {"kind": "main", "task_id": "old2", "session_id": "old2",
                           "user_input": "我们上次做到哪了？"}}
        good, data, err = prepare_chat_request(self.cfg, body, core)
        self.assertTrue(good, err)
        sys_text = "\n".join(str(m.get("content") or "") for m in data["messages"])
        self.assertIn("旧会话正在配置网络代理", sys_text)
        self.assertIn("用户叫小林", sys_text)
        self.assertEqual(p.read_bytes(), before)
        task = self.store.get("old2")[1]
        self.assertTrue(task["meta"].get("legacy"))

    def test_cli_show_triggers_legacy_migration(self):
        self._make_legacy("cli_old", ["偏好简洁"], "旧会话 CLI 迁移")
        env = dict(os.environ)
        env["LINREN_HOME"] = str(self.home)
        proc = subprocess.run(
            [sys.executable, str(AGENT_DIR / "linren"), "task", "show", "cli_old", "--json"],
            capture_output=True, text=True, env=env, timeout=30)
        self.assertEqual(proc.returncode, 0, proc.stderr)
        data = json.loads(proc.stdout)["data"]
        self.assertEqual(data["task"]["task_id"], "cli_old")
        self.assertIn("旧会话 CLI 迁移", data["task"]["summary"])
        self.assertFalse(data["history_injected"])


class MemoryStoreTests(CompressBase):
    def setUp(self):
        super().setUp()
        self.mem = MemoryStore(self.cfg)
        self.path = self.home / "memory/MEMORY.md"

    def test_upsert_dedupe_format_and_limits(self):
        self.assertFalse(self.path.exists())
        good, res, err = self.mem.upsert(
            "回答语言", "以后都用简体中文回答", kind="preference", source="user-chat")
        self.assertTrue(good, err)
        self.assertTrue(res["created"])
        self.assertTrue(self.path.is_file())
        text = self.path.read_text(encoding="utf-8")
        self.assertIn("# LinRen 长期记忆", text)
        self.assertIn("## 回答语言", text)
        self.assertIn("- 以后都用简体中文回答（来源: user-chat；时间: ", text)
        self.assertIn("；类型: preference）", text)
        self.assertRegex(text, r"时间: \d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z")
        # 单条 ≤500 字（含来源与时间）
        entry_line = next(ln for ln in text.splitlines() if ln.startswith("- 以后都用简体中文回答"))
        self.assertLessEqual(len(entry_line), 500)
        good_l, listing, _ = self.mem.list_entries()
        self.assertEqual(listing["count"], 1)
        self.assertEqual(listing["entries"][0]["topic"], "回答语言")

        # 同主题更新（不新增条目）
        good, res2, _ = self.mem.upsert(
            "回答语言", "用简体中文，代码注释用英文", kind="preference", source="chat-2")
        self.assertTrue(good)
        self.assertTrue(res2["updated"])
        self.assertEqual(res2["count"], 1)
        # 同内容不同主题去重
        good, res3, _ = self.mem.upsert("其他主题", "用简体中文，代码注释用英文", source="chat-3")
        self.assertTrue(good, res3)
        # count still 1? topic updated to new topic same entry
        self.assertEqual(res3["count"], 1)
        good_l, listing, _ = self.mem.list_entries()
        self.assertEqual(listing["count"], 1)
        self.assertEqual(listing["entries"][0]["topic"], "其他主题")
        self.assertEqual(listing["entries"][0]["source"], "chat-3")

        # 超长内容拒绝
        good, _r, err = self.mem.upsert("长内容", "长" * 401)
        self.assertFalse(good)
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        # 渲染后（含来源与时间）超 500 拒绝
        good, _r, err = self.mem.upsert("长内容2", "长" * 390, source="s" * 80)
        self.assertFalse(good)
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        self.assertIn("500", err["message"])
        # 清理临时文件
        leftovers = [p.name for p in self.path.parent.iterdir() if not p.name.endswith(".lck")]
        self.assertEqual(leftovers, ["MEMORY.md"])

    def test_auto_filter_rejects_ephemeral_outputs_and_reasoning(self):
        bad_cases = [
            "=== stdout ===\n大量日志",
            "Traceback (most recent call last):\n  File x",
            "ValueError: bad input",
            "我的思考过程是先检查目录",
            "猜测可能是权限问题",
            "未验证的说法先记一下",
        ]
        for text in bad_cases:
            good, _r, err = self.mem.add_auto(text, source="auto")
            self.assertFalse(good, text)
            self.assertEqual(err["code"], "INVALID_ARGUMENT")
            self.assertTrue(err["details"]["auto"])
        self.assertFalse(self.path.exists())
        # 稳定偏好/可复用方案可以写入
        good, res, err = self.mem.add_auto(
            "打包前先 kill 相关进程", source="tool", topic="发布前清理")
        self.assertTrue(good, err)
        good2, res2, err2 = self.mem.add_auto(
            "以后先备份再改系统配置", source="auto", topic="改配置习惯")
        self.assertTrue(good2, err2)
        good3, res3, err3 = self.mem.add_auto(
            "发布报表用 tar czf 打包 work/ 目录",
            source="tool", topic="报表发布", kind="recipe")
        self.assertTrue(good3, err3)
        self.assertEqual(self.mem.list_entries()[1]["count"], 3)

    def test_remove_clear_and_corrupt_file_not_overwritten(self):
        self.mem.upsert("t1", "内容一", source="s1")
        self.mem.upsert("t2", "内容二", source="s2")
        good, res, _ = self.mem.remove("t1")
        self.assertTrue(good)
        self.assertEqual(res["count"], 1)
        good, res, err = self.mem.remove("不存在")
        self.assertFalse(good)
        self.assertEqual(err["code"], "NOT_FOUND")
        # 损坏文件：报错且不覆盖原文
        raw = "这不是合法格式的乱码\n## 缺条目"
        self.path.write_text(raw, encoding="utf-8")
        good, _r, err = self.mem.list_entries()
        self.assertFalse(good)
        self.assertEqual(err["code"], "IO_FAILED")
        good, _r, err = self.mem.upsert("新主题", "新内容")
        self.assertFalse(good)
        self.assertEqual(err["code"], "IO_FAILED")
        self.assertEqual(self.path.read_text(encoding="utf-8"), raw)
        # clear 仍可显式清空
        good, res, err = self.mem.clear()
        self.assertTrue(good, err)
        self.assertEqual(self.mem.list_entries()[1]["count"], 0)

    def test_cli_memory_commands(self):
        env = dict(os.environ)
        env["LINREN_HOME"] = str(self.home)

        def run(*args):
            return subprocess.run(
                [sys.executable, str(AGENT_DIR / "linren"), *args],
                capture_output=True, text=True, env=env, timeout=30)

        p = run("memory", "add", "所有命令先备份再执行", "--topic", "安全习惯",
                "--kind", "preference", "--source", "cli-test")
        self.assertEqual(p.returncode, 0, p.stderr)
        p = run("memory", "list", "--json")
        self.assertEqual(p.returncode, 0, p.stderr)
        data = json.loads(p.stdout)["data"]
        self.assertEqual(data["count"], 1)
        self.assertEqual(data["entries"][0]["topic"], "安全习惯")
        p = run("memory", "add", "Traceback (most recent call last): x", "--auto", "--json")
        self.assertEqual(p.returncode, 1)
        err = json.loads(p.stderr)
        self.assertEqual(err["error"]["code"], "INVALID_ARGUMENT")
        p = run("memory", "remove", "安全习惯")
        self.assertEqual(p.returncode, 0, p.stderr)
        p = run("memory", "list", "--json")
        self.assertEqual(json.loads(p.stdout)["data"]["count"], 0)


if __name__ == "__main__":
    unittest.main()
