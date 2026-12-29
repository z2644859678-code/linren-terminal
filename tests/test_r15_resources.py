"""R15-04：ResourceIndex / ResourceReader 三级读取、缓存与增量刷新测试。"""

import json
import sys
import tempfile
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "app/src/main/assets/linren/agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

from core.config import Config  # noqa: E402
from core.context.resource_index import ResourceIndex  # noqa: E402
from core.context.resource_reader import ResourceReader, clear_context_cache  # noqa: E402


class ResourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.work = self.home / "work"
        self.inbox = self.home / "inbox"
        self.work.mkdir(parents=True)
        self.inbox.mkdir(parents=True)
        self.cfg = Config(
            home=self.home,
            env={"LINREN_HOME": str(self.home)},
            index_max_file_bytes=20000,
        )
        self.index = ResourceIndex(self.cfg)
        self.reader = ResourceReader(self.cfg, self.index)
        (self.work / "notes.md").write_text(
            "# 项目说明\n\n目标: 清理磁盘\n- owner: 运维\n\n## 步骤\n1. 备份\n2. 删除临时文件\n",
            encoding="utf-8",
        )
        (self.work / "data.json").write_text(
            json.dumps({"name": "demo", "items": [1, 2, 3], "owner": "linren"}, ensure_ascii=False),
            encoding="utf-8",
        )
        (self.work / "table.csv").write_text("id,name,size\n1,a,10\n2,b,20\n", encoding="utf-8")
        (self.work / "sub").mkdir()
        (self.work / "sub" / "deep.txt").write_text("深层文件内容", encoding="utf-8")
        (self.work / "big.txt").write_text("x" * 25000, encoding="utf-8")
        (self.work / "pic.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 100)
        (self.work / "blob.dat").write_bytes(b"abc\x00def" * 50)
        (self.work / ".hidden.txt").write_text("hidden", encoding="utf-8")
        (self.work / ".git").mkdir()
        (self.work / ".git" / "config").write_text("[core]\n", encoding="utf-8")
        (self.work / "tmp").mkdir()
        (self.work / "tmp" / "scratch.txt").write_text("scratch", encoding="utf-8")
        (self.work / ".tmp-abc").write_text("tmp", encoding="utf-8")
        (self.inbox / "in.txt").write_text("收件箱文件\n", encoding="utf-8")

    def tearDown(self):
        self.tmp.cleanup()

    def test_refresh_excludes_binary_media_oversize_cache_and_temp(self):
        good, res, err = self.index.refresh()
        self.assertTrue(good, err)
        self.assertEqual(res["total"], 5)
        self.assertGreaterEqual(res["indexed"], 5)
        good, listed, _ = self.index.list()
        ids_ = {r["resource_id"] for r in listed["resources"]}
        self.assertEqual(ids_, {
            "work/notes.md", "work/data.json", "work/table.csv",
            "work/sub/deep.txt", "inbox/in.txt",
        })
        index_text = self.cfg.context_index_file.read_text("utf-8")
        self.assertNotIn("深层文件内容", index_text)  # 索引不存正文
        self.assertNotIn("清理磁盘", index_text)
        for r in listed["resources"]:
            self.assertEqual(set(r.keys()) & {"content", "summary"}, set())
            self.assertTrue(r["version"])
            self.assertTrue(r["purpose"])
        good, one, _ = self.index.get("work/notes.md")
        self.assertTrue(good)
        self.assertEqual(one["name"], "notes.md")
        good, _, err = self.index.get("../secret")
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        good, _, err = self.index.get("work/missing.txt")
        self.assertEqual(err["code"], "NOT_FOUND")

    def test_incremental_refresh_versions_and_unchanged(self):
        self.index.refresh()
        good, res, _ = self.index.refresh()
        self.assertEqual(res["indexed"], 0)
        self.assertEqual(res["unchanged"], 5)
        good, old, _ = self.index.get("work/notes.md")
        (self.work / "notes.md").write_text("# 项目说明\n\n目标: 清理磁盘和日志\n", encoding="utf-8")
        good, res, _ = self.index.refresh(["work/notes.md"])
        self.assertEqual(res["indexed"], 1)
        self.assertEqual(res["total"], 5)
        good, new, _ = self.index.get("work/notes.md")
        self.assertNotEqual(new["version"], old["version"])
        (self.work / "sub" / "deep.txt").unlink()
        good, res, _ = self.index.refresh()
        self.assertEqual(res["removed"], 1)
        good, listed, _ = self.index.list()
        self.assertNotIn("work/sub/deep.txt", {r["resource_id"] for r in listed["resources"]})
        good, _, err = self.index.refresh(["../etc/passwd"])
        self.assertEqual(err["code"], "INVALID_ARGUMENT")
        good, _, err = self.index.refresh(["notes.md"])  # 不在允许根内
        self.assertEqual(err["code"], "INVALID_ARGUMENT")

    def test_index_corrupt_rebuilds_without_touching_originals(self):
        self.index.refresh()
        self.cfg.context_index_file.write_text("{broken", encoding="utf-8")
        good, listed, _ = self.index.list()
        self.assertTrue(good)
        self.assertTrue(listed["rebuilt_from_corrupt"])
        self.assertEqual(listed["count"], 0)
        good, res, _ = self.index.refresh()
        self.assertTrue(good)
        self.assertTrue(res["rebuilt_from_corrupt"])
        self.assertEqual(res["total"], 5)
        self.assertTrue((self.work / "notes.md").is_file())

    def test_levels_l0_l1_l2_and_cache(self):
        self.index.refresh()
        good, l0, err = self.reader.read("work/notes.md", level=0)
        self.assertTrue(good, err)
        self.assertEqual(l0["level"], 0)
        self.assertIn("work/notes.md", l0["l0_text"])
        self.assertIn("更新", l0["l0_text"])
        good, l1, err = self.reader.read("work/notes.md", level=1)
        self.assertTrue(good, err)
        self.assertFalse(l1["cached"])
        self.assertIn("项目说明", l1["summary"])
        self.assertIn("目标", l1["summary"])
        self.assertLessEqual(l1["tokens"], self.cfg.l1_summary_max_tokens)
        self.assertTrue(l1["summary_available"])
        good, l1b, _ = self.reader.read("work/notes.md", level=1)
        self.assertTrue(l1b["cached"])
        self.assertEqual(l1b["summary"], l1["summary"])
        self.assertEqual(len(list(self.cfg.context_cache_dir.glob("*.json"))), 1)
        # 内容变化 -> version 变，缓存失效重建
        (self.work / "notes.md").write_text("# 新标题\n\n目标: 已变更\n", encoding="utf-8")
        good, l1c, _ = self.reader.read("work/notes.md", level=1)
        self.assertTrue(l1c["stale"])
        self.assertNotEqual(l1c["version"], l1["version"])
        self.assertFalse(l1c["cached"])
        self.assertIn("新标题", l1c["summary"])
        # L2 全文与偏移
        body = (self.work / "notes.md").read_text("utf-8").encode("utf-8")
        good, l2, _ = self.reader.read("work/notes.md", level=2)
        self.assertTrue(good)
        self.assertEqual(l2["content"], body.decode("utf-8"))
        self.assertTrue(l2["eof"])
        good, part, _ = self.reader.read("work/notes.md", level=2, offset=2, limit=6)
        self.assertEqual(part["content"], body[2:8].decode("utf-8", "replace"))
        self.assertEqual(part["next_offset"], 8)
        self.assertTrue(part["truncated"])
        # JSON/CSV L1 结构
        good, j1, _ = self.reader.read("work/data.json", level=1)
        self.assertIn("JSON 对象键", j1["summary"])
        self.assertIn("items", j1["summary"])
        good, c1, _ = self.reader.read("work/table.csv", level=1)
        self.assertIn("表格列", c1["summary"])
        self.assertIn("id, name, size", c1["summary"])

    def test_cache_corrupt_rebuilds_and_config_version_invalidates(self):
        self.index.refresh()
        self.reader.read("work/notes.md", level=1)
        cache_files = list(self.cfg.context_cache_dir.glob("*.json"))
        self.assertEqual(len(cache_files), 1)
        cache_files[0].write_text("{broken", encoding="utf-8")
        good, l1, _ = self.reader.read("work/notes.md", level=1)
        self.assertTrue(good)
        self.assertFalse(l1["cached"])
        self.assertTrue(l1["summary"])
        # config_version 变化 -> 缓存键变化
        cfg2 = Config(home=self.home, env={"LINREN_HOME": str(self.home)},
                      l1_summary_max_tokens=100)
        reader2 = ResourceReader(cfg2, self.index)
        good, l1b, _ = reader2.read("work/notes.md", level=1)
        self.assertFalse(l1b["cached"])

    def test_l1_token_cap(self):
        cfg = Config(home=self.home, env={"LINREN_HOME": str(self.home)}, l1_summary_max_tokens=25)
        reader = ResourceReader(cfg, ResourceIndex(cfg))
        reader.index.refresh()
        long_text = "# 标题\n" + "\n".join("key%d: value%d" % (i, i) for i in range(200))
        (self.work / "long.md").write_text(long_text, encoding="utf-8")
        reader.index.refresh(["work/long.md"])
        good, l1, _ = reader.read("work/long.md", level=1)
        self.assertTrue(good)
        self.assertLessEqual(l1["tokens"], 25)

    def test_binary_not_injected_as_text(self):
        self.index.refresh()
        (self.work / "notes.md").write_bytes(b"\x00\x01\x02binary now")
        good, l1, err = self.reader.read("work/notes.md", level=1)
        self.assertTrue(good, err)
        self.assertFalse(l1["injectable"])
        self.assertEqual(l1["kind"], "binary")
        self.assertEqual(l1["summary"], "")
        good, l2, _ = self.reader.read("work/notes.md", level=2)
        self.assertTrue(good)
        self.assertFalse(l2["injectable"])
        self.assertEqual(l2["content"], "")

    def test_clear_cache_keeps_outputs_and_rebuilds(self):
        self.index.refresh()
        self.reader.read("work/notes.md", level=1)
        self.assertTrue(list(self.cfg.context_cache_dir.glob("*.json")))
        self.cfg.outputs_dir("t1").mkdir(parents=True)
        (self.cfg.outputs_dir("t1") / "o1.txt").write_text("output", encoding="utf-8")
        res = clear_context_cache(self.cfg)
        self.assertGreaterEqual(res["removed"], 1)
        self.assertEqual(list(self.cfg.context_cache_dir.glob("*.json")), [])
        self.assertTrue((self.cfg.outputs_dir("t1") / "o1.txt").is_file())
        good, l1, _ = self.reader.read("work/notes.md", level=1)
        self.assertFalse(l1["cached"])
        self.assertTrue(l1["summary"])

    def test_invalid_level_and_args(self):
        self.index.refresh()
        for bad in (-1, 3, "1", True, None):
            good, _, err = self.reader.read("work/notes.md", level=bad)
            self.assertFalse(good)
            self.assertEqual(err["code"], "INVALID_ARGUMENT", repr(bad))
        good, _, err = self.reader.read("work/missing.md", level=0)
        self.assertEqual(err["code"], "NOT_FOUND")
        good, _, err = self.reader.read("work/notes.md", level=2, offset=-1)
        self.assertEqual(err["code"], "INVALID_ARGUMENT")


if __name__ == "__main__":
    unittest.main()
