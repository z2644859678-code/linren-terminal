"""R15-01 / R15-02：基座（config/ids/paths/atomic）与 TokenCounter 单测。"""

import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

AGENT_DIR = (
    Path(__file__).resolve().parents[1]
    / "app/src/main/assets/linren/agent"
)
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))

from core import atomic, ids, paths  # noqa: E402
from core.config import Config, ConfigError  # noqa: E402
from core.errors import ERROR_CODES, is_result, make_error  # noqa: E402


class BaseTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.home = self.root / "home"
        self.env = {"LINREN_HOME": str(self.home)}

    def tearDown(self):
        self.tmp.cleanup()

    # ---------- R15-01 config ----------
    def test_config_defaults_and_env(self):
        cfg = Config.load(env=self.env)
        self.assertEqual(cfg.home, self.home.resolve())
        self.assertEqual(cfg.context_budget, {"always": 800, "task_working_set": 4000, "max_request": 32000})
        self.assertEqual(cfg.tool_inline_output_bytes, 4096)
        self.assertEqual(cfg.env_table_max_tokens, 400)
        self.assertEqual(cfg.capability_table_max_tokens, 400)
        self.assertEqual(cfg.l1_summary_max_tokens, 2000)
        self.assertTrue(cfg.compress_history)
        self.assertEqual(cfg.compress_scope, "current_task")
        self.assertEqual(cfg.task_file("t1"), self.home.resolve() / "tasks" / "t1" / "task.json")
        self.assertEqual(cfg.output_rel("t1", "o1"), "tasks/t1/outputs/o1.txt")
        self.assertEqual(cfg.context_index_file, self.home.resolve() / "context" / "index.json")
        self.assertEqual(cfg.memory_file, self.home.resolve() / "memory" / "MEMORY.md")

    def test_config_env_override_and_rejects_bad_budget(self):
        env = dict(self.env)
        env["LINREN_CONTEXT_BUDGET_MAX_REQUEST"] = "16000"
        env["LINREN_TOOL_INLINE_OUTPUT_BYTES"] = "2048"
        cfg = Config.load(env=env)
        self.assertEqual(cfg.context_budget["max_request"], 16000)
        self.assertEqual(cfg.tool_inline_output_bytes, 2048)
        self.assertNotEqual(cfg.context_budget, {"always": 800, "task_working_set": 4000, "max_request": 32000})
        env["LINREN_CONTEXT_BUDGET_ALWAYS"] = "999999"
        with self.assertRaises(ConfigError):
            Config.load(env=env)

    def test_config_file_and_version(self):
        (self.home / "config").mkdir(parents=True, exist_ok=True)
        (self.home / "config" / "context.json").write_text(
            json.dumps({"context_budget": {"max_request": 12000}, "compress_history": False}), encoding="utf-8"
        )
        cfg = Config.load(env=self.env)
        self.assertEqual(cfg.context_budget["max_request"], 12000)
        self.assertFalse(cfg.compress_history)
        cfg2 = Config.load(env=self.env)
        self.assertEqual(cfg.config_version, cfg2.config_version)
        default_cfg = Config(env=self.env)
        self.assertNotEqual(cfg.config_version, default_cfg.config_version)

    def test_config_version_changes_with_budget(self):
        a = Config.load(env=self.env)
        b = Config(env=self.env, context_budget={"max_request": 20000})
        self.assertNotEqual(a.config_version, b.config_version)

    # ---------- R15-01 ids ----------
    def test_ids_validation(self):
        for good in ("abc", "A-Z_09", "x" * 64, "task-1"):
            self.assertTrue(ids.is_valid_id(good), good)
            self.assertEqual(ids.validate_id(good), good)
        for bad in ("", "a" * 65, "../x", "a/b", "a b", "a\\b", "中文", None, 1, ".", "a\n"):
            self.assertFalse(ids.is_valid_id(bad), repr(bad))
            with self.assertRaises(ids.InvalidId):
                ids.validate_id(bad)
        self.assertTrue(ids.is_valid_id(ids.new_id("task")))
        self.assertTrue(ids.is_valid_id(ids.new_id()))
        self.assertEqual(len(ids.content_hash("abc")), 32)

    # ---------- R15-01 paths ----------
    def test_paths_reject_escape(self):
        base = self.root / "base"
        base.mkdir()
        for bad in ("/etc/passwd", "../x", "a/../../x", "a\x00b", "C:\\x", ""):
            with self.assertRaises(paths.PathEscaped, msg=repr(bad)):
                paths.safe_join(base, bad)
        ok_path = paths.safe_join(base, "a", "b.txt")
        self.assertEqual(paths.relative_to(base, ok_path), "a/b.txt")

    def test_paths_reject_symlink_escape(self):
        base = self.root / "base"
        outside = self.root / "outside"
        base.mkdir()
        outside.mkdir()
        (outside / "secret.txt").write_text("secret", encoding="utf-8")
        (base / "link").symlink_to(outside, target_is_directory=True)
        with self.assertRaises(paths.PathEscaped):
            paths.safe_join(base, "link", "secret.txt")
        with self.assertRaises(paths.PathEscaped):
            paths.safe_join(base, "link")
        (base / "oklink").symlink_to(base, target_is_directory=True)
        self.assertEqual(paths.relative_to(base, paths.safe_join(base, "oklink", "x.txt")), "x.txt")

    def test_safe_task_path_validates_id(self):
        cfg = Config.load(env=self.env)
        with self.assertRaises(paths.PathEscaped):
            paths.safe_task_path(cfg, "../evil", "task.json")
        self.assertEqual(paths.safe_task_path(cfg, "t1", "task.json"), cfg.task_file("t1"))

    # ---------- R15-01 atomic ----------
    def test_atomic_write_and_interrupt_keeps_original(self):
        target = self.root / "data" / "file.json"
        atomic.atomic_write_text(target, "v1")
        self.assertEqual(target.read_text(encoding="utf-8"), "v1")
        with mock.patch("core.atomic.os.replace", side_effect=OSError("boom")):
            with self.assertRaises(OSError):
                atomic.atomic_write_text(target, "v2")
        self.assertEqual(target.read_text(encoding="utf-8"), "v1")
        leftovers = [p.name for p in target.parent.iterdir() if p.name.startswith(".tmp-")]
        self.assertEqual(leftovers, [])

    def test_atomic_write_json_and_backup(self):
        target = self.root / "s.json"
        backup = self.root / "s.prev.json"
        self.assertFalse(atomic.atomic_write_json_with_backup(target, backup, {"v": 1}))
        self.assertTrue(atomic.atomic_write_json_with_backup(target, backup, {"v": 2}))
        self.assertEqual(json.loads(target.read_text("utf-8")), {"v": 2})
        self.assertEqual(json.loads(backup.read_text("utf-8")), {"v": 1})
        self.assertTrue(target.read_text("utf-8").endswith("\n"))
        self.assertNotIn("\ufeff", target.read_text("utf-8"))

    def test_atomic_write_concurrent_no_corruption(self):
        target = self.root / "race.txt"
        errors = []

        def writer(i):
            try:
                for j in range(20):
                    atomic.atomic_write_text(target, ("%d-%d" % (i, j)) * 200)
            except Exception as exc:  # noqa: BLE001
                errors.append(exc)

        threads = [threading.Thread(target=writer, args=(i,)) for i in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(errors, [])
        text = target.read_text("utf-8")
        self.assertRegex(text, r"^(\d+)-(\d+)\1")

    def test_locked_is_reentrant(self):
        target = self.root / "x.json"
        with atomic.locked(target):
            with atomic.locked(target):
                atomic.atomic_write_text(target, "ok")
        self.assertEqual(target.read_text("utf-8"), "ok")

    # ---------- errors helpers ----------
    def test_error_shape(self):
        e = make_error("NOT_FOUND", "missing")
        self.assertEqual(set(e.keys()), {"code", "message", "retryable", "details"})
        self.assertIn(e["code"], ERROR_CODES)
        self.assertTrue(is_result((False, None, e)))


if __name__ == "__main__":
    unittest.main()
