"""v1.0.41 回归：缓存加速不再全局锁死设置页（后端异步安装 + 前端按操作标签隔离）。"""
import importlib.util
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "app/src/main/assets/linren/agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))


def _load(name, filename):
    spec = importlib.util.spec_from_file_location(name, AGENT_DIR / filename)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ro = _load("linren_runtime_ops_v1041", "linren_runtime_ops.py")


class CcacheAsyncTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.state = Path(self.tmp.name) / "runtime_ops.json"
        self.state.write_text(json.dumps({"_schema": 2, "ccacheOn": False, "history": []}), encoding="utf-8")
        self.orig_last_err = ro._CCACHE_LAST_ERROR
        ro._CCACHE_LAST_ERROR = ""

    def tearDown(self):
        ro._CCACHE_LAST_ERROR = self.orig_last_err
        self.tmp.cleanup()

    def test_enable_without_binary_returns_immediately_and_installs_in_background(self):
        started = []
        with mock.patch.object(ro, "_STATE_PATH", self.state), \
                mock.patch.object(ro.shutil, "which", return_value=None), \
                mock.patch.object(ro, "_start_ccache_install", side_effect=lambda: started.append(1) or True):
            t0 = time.monotonic()
            res = ro.set_ccache(True)
            elapsed = time.monotonic() - t0
        self.assertTrue(res.get("ok"), res)
        self.assertTrue(res.get("installing"), res)
        self.assertFalse(res.get("ccacheOn"))
        self.assertEqual(started, [1])
        self.assertLess(elapsed, 0.5, "开启 ccache 不应阻塞设置请求等待 apt 安装")

    def test_enable_with_binary_activates_directly(self):
        with mock.patch.object(ro, "_STATE_PATH", self.state), \
                mock.patch.object(ro.shutil, "which", return_value="/usr/bin/ccache"), \
                mock.patch.object(ro, "_activate_ccache", return_value={"ok": True, "ccacheOn": True}) as act:
            res = ro.set_ccache(True)
        self.assertTrue(res.get("ok"))
        act.assert_called_once_with()

    def test_worker_failure_records_error_without_raising(self):
        with mock.patch.object(ro, "_STATE_PATH", self.state), \
                mock.patch.object(ro.shutil, "which", return_value=None), \
                mock.patch.object(ro, "_run_shell", return_value=(124, "timeout")):
            ro._ccache_install_worker()
        self.assertIn("无法安装 ccache", ro._CCACHE_LAST_ERROR)
        st = json.loads(self.state.read_text(encoding="utf-8"))
        self.assertIn("无法安装 ccache", st.get("ccacheError", ""))

    def test_worker_success_activates_and_clears_error(self):
        with mock.patch.object(ro, "_STATE_PATH", self.state), \
                mock.patch.object(ro.shutil, "which", return_value="/usr/bin/ccache"), \
                mock.patch.object(ro, "_run_shell", return_value=(0, "ok")), \
                mock.patch.object(ro, "_activate_ccache", return_value={"ok": True}) as act:
            ro._ccache_install_worker()
        act.assert_called_once_with()
        self.assertEqual(ro._CCACHE_LAST_ERROR, "")

    def test_status_reports_installing_and_error_fields(self):
        with mock.patch.object(ro, "_STATE_PATH", self.state), \
                mock.patch.object(ro, "_ccache_stats", return_value={"enabled": False}), \
                mock.patch.object(ro, "_tmpfs_info", return_value={"mounted": False}), \
                mock.patch.object(ro, "_paths_mb", return_value=0.0), \
                mock.patch.object(ro, "_paths_bytes", return_value=0), \
                mock.patch.object(ro, "_ccache_installing", return_value=True), \
                mock.patch.object(ro, "_mem_info", return_value={}):
            res = ro.get_status()
        self.assertIn("ccacheInstalling", res)
        self.assertTrue(res["ccacheInstalling"])
        self.assertIn("ccacheError", res)


class FrontendScopeTests(unittest.TestCase):
    def test_busy_tags_are_scoped_not_global(self):
        ops = (ROOT / "app/src/main/java/com/linren/terminal/LinrenOps.kt").read_text(encoding="utf-8")
        st = (ROOT / "app/src/main/java/com/linren/terminal/LinrenSettings.kt").read_text(encoding="utf-8")
        self.assertIn("var busyTags by mutableStateOf<Set<String>>(emptySet())", ops)
        self.assertIn("fun isBusy(vararg tags: String): Boolean", ops)
        self.assertIn("busyTags = busyTags + tag", ops)
        self.assertIn("busyTags = busyTags - tag", ops)
        self.assertIn('fun setCcache(on: Boolean) = launchBusy("cache")', ops)
        self.assertIn("pollCcacheInstall()", ops)
        self.assertIn('enabled = !cacheBusy && !r.ccacheInstalling', st)
        self.assertNotIn("ops.busy", st)
        # 插件页只受插件操作影响，缓存操作不会把插件按钮置灰
        self.assertIn('ops.isBusy("plugin-auto", "plugin-enable", "plugin-disable", "plugin-unlock", "plugin-test", "plugin-uninstall")', st)
        self.assertIn('ops.isBusy("services-save")', st)
        self.assertIn('ops.isBusy("heal")', st)
        # 全部缓存操作共用同一标签，彼此串行但不会影响其他页面
        self.assertEqual(ops.count('launchBusy("cache")'), 6)


if __name__ == "__main__":
    unittest.main()
