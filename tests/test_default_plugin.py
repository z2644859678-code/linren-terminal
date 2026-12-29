"""v1.0.32：APK 组装插件作为默认携带插件随包内置（首位 / 默认启动并链接 AI / 可卸载）。"""

import importlib.util
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "app/src/main/assets/linren/agent"
BUNDLED_ZIP = AGENT_DIR / "bundled-plugins/linren_apk_builder-1.0.34.zip"
LINUX_ASSETS = ROOT / "app/src/main/java/com/linren/terminal/LinuxAssets.kt"
FIRST_BOOT = ROOT / "app/src/main/assets/linren/guest/first-boot.sh"

if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))


class _FakeHandler:
    def __init__(self):
        self.calls = []
        self.headers = {}

    def _json(self, obj, code=200):
        self.calls.append((obj, code))

    def _authorized(self, body):
        return True


class BundledDefaultPluginTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "pluginbase"
        self._old_env = {k: os.environ.get(k) for k in (
            "HUSK_LINREN_PLUGIN_BASE", "HUSK_LINREN_PLUGINS_DIR",
            "LINREN_BUNDLED_PLUGINS_DIR", "HUSK_LINREN_TOKEN", "LINREN_TOKEN")}
        os.environ["HUSK_LINREN_PLUGIN_BASE"] = str(self.home)
        os.environ.pop("LINREN_BUNDLED_PLUGINS_DIR", None)
        spec = importlib.util.spec_from_file_location(
            "linren_plugin_manager_test", AGENT_DIR / "linren_plugin_manager.py")
        self.m = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(self.m)

    def tearDown(self):
        for k, v in self._old_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        self.tmp.cleanup()

    def _registry(self):
        return json.loads((self.home / "registry.json").read_text(encoding="utf-8"))

    def test_asset_bundle_present_and_valid_zip(self):
        self.assertTrue(BUNDLED_ZIP.is_file(), "缺少随包内置插件 zip")
        import zipfile
        with zipfile.ZipFile(str(BUNDLED_ZIP)) as zf:
            names = zf.namelist()
            self.assertIn("linren-plugin.json", names)
            man = json.loads(zf.read("linren-plugin.json").decode("utf-8"))
            self.assertEqual(man.get("name"), "linren_apk_builder")
            self.assertEqual(man.get("version"), "1.0.34")
            self.assertIn("tools/linren_apk_builder_cli.py", names)

    def test_first_list_auto_seeds_first_enabled_and_ai_linked(self):
        # 空 registry 首次打开插件页 → 自动导入并排第一
        res = self.m.list_plugins()
        self.assertTrue(res.get("ok"))
        items = res.get("plugins") or []
        self.assertEqual(len(items), 1, items)
        p = items[0]
        self.assertEqual(p["pluginId"], "linren_apk_builder")
        self.assertTrue(p["bundled"])
        self.assertTrue(p["builtin"])
        self.assertTrue(p["default"])
        self.assertEqual(p["source"], "bundled")
        # 默认启动（green + enabled）并链接 AI（auto/callable；AI 自动开启）
        self.assertEqual(p["state"], "green")
        self.assertTrue(p["enabled"])
        self.assertTrue(p["auto"])
        self.assertTrue(p["callable"])
        self.assertEqual(p["displayName"], "APK组装")
        self.assertEqual(p["version"], "1.0.34")
        # 文件原样落盘，链路真实探测
        root = self.home / "plugins" / "linren_apk_builder"
        self.assertTrue((root / "linren-plugin.json").is_file())
        self.assertTrue((root / "tools" / "linren_apk_builder_cli.py").is_file())
        self.assertEqual(p["linkStatus"], "ok")
        # 再次打开不重复安装
        res2 = self.m.list_plugins()
        self.assertEqual(len(res2["plugins"]), 1)
        self.assertEqual(len(self._registry()), 1)

    def test_capabilities_index_puts_default_first_and_lights_apk_button(self):
        caps = self.m.capabilities_index()
        entry = caps["index"].get("apk.build", [])
        self.assertEqual(len(entry), 1, entry)
        c = entry[0]
        self.assertEqual(c["pluginId"], "linren_apk_builder")
        self.assertEqual(c["tool"], "linren_apk_builder.build")
        self.assertTrue(c["callable"])
        self.assertEqual(c["displayName"], "APK组装")
        self.assertEqual(c["shortName"], "APK组装")
        self.assertEqual(caps["plugins"][0]["pluginId"], "linren_apk_builder")

    def test_ai_invoke_works_by_default(self):
        os.environ["HUSK_LINREN_TOKEN"] = "tok-default"
        self.m.list_plugins()
        res = self.m.ai_invoke("linren_apk_builder", "linren_apk_builder.catalog",
                               {}, session_token="tok-default", timeout=30)
        self.assertTrue(res.get("ok"), res)
        payload = json.loads(res.get("stdout") or "{}")
        self.assertTrue(payload.get("ok"))
        self.assertEqual(payload.get("tag"), "linren_apk_builder")

    def test_uninstall_removes_plugin_and_never_resurrects(self):
        self.m.list_plugins()
        # 通过 /api/plugins/uninstall 别名卸载（先经 dispatch 校验路由）
        handler = _FakeHandler()
        self.assertTrue(self.m.dispatch(handler, "POST", "/api/plugins/uninstall", {},
                                        {"pluginId": "linren_apk_builder"}))
        body, code = handler.calls[-1]
        self.assertEqual(code, 200)
        self.assertTrue(body.get("ok"))
        self.assertTrue(body.get("deleted"))
        self.assertFalse((self.home / "plugins" / "linren_apk_builder").exists())
        # 列表为空；再次访问/重启进程（重新加载模块）仍不自动恢复
        self.assertEqual(self.m.list_plugins()["plugins"], [])
        rec = [x for x in self._registry() if x.get("pluginId") == "linren_apk_builder"]
        self.assertEqual(len(rec), 1)
        self.assertTrue(rec[0].get("deleted"))
        spec = importlib.util.spec_from_file_location(
            "linren_plugin_manager_test_restart", AGENT_DIR / "linren_plugin_manager.py")
        m2 = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(m2)
        self.assertEqual(m2.list_plugins()["plugins"], [])
        self.assertEqual(m2.capabilities_index()["index"].get("apk.build", []), [])

    def test_existing_manual_import_is_adopted_not_duplicated(self):
        # 升级前用户已手工导入同名插件 → 收编为默认携带并置顶，不产生第二份
        res = self.m.import_from_zip(content=BUNDLED_ZIP.read_bytes(), source="user",
                                     name_hint="linren_apk_builder-1.0.34.zip")
        self.assertTrue(res.get("ok"), res)
        pid = res["pluginId"]
        items = self.m.list_plugins()["plugins"]
        self.assertEqual(len(items), 1, items)
        self.assertEqual(items[0]["pluginId"], pid)
        self.assertTrue(items[0]["bundled"])
        self.assertEqual(items[0]["source"], "user")
        self.assertEqual(len(self._registry()), 1)

    def test_bundled_upgrade_replaces_old_version_and_keeps_enabled_state(self):
        # 覆盖安装新 APK 后：registry 里旧版本内置插件应被新 zip 覆盖重装（不再永远 skipped）
        self.m.list_plugins()
        recs = self._registry()
        pid = recs[0]["pluginId"]
        recs[0]["version"] = "1.0.32"
        recs[0]["enabled"] = False
        (self.home / "registry.json").write_text(json.dumps(recs, ensure_ascii=False), encoding="utf-8")
        old = self.home / "plugins" / pid / "linren-plugin.json"
        old.write_text('{"name":"linren_apk_builder","version":"1.0.32"}', encoding="utf-8")

        out = self.m.ensure_bundled_plugins()
        self.assertTrue(out.get("upgraded"), out)
        again = self._registry()
        self.assertEqual(again[0]["version"], "1.0.34")
        self.assertTrue(again[0].get("bundled"))
        self.assertFalse(again[0].get("enabled"), "用户之前禁用过，升级后应保持禁用")
        self.assertEqual((self.home / "plugins" / pid / "linren-plugin.json").read_text(encoding="utf-8").count("1.0.34"), 1)
        # 已是新版：再跑一次不再重复升级
        out2 = self.m.ensure_bundled_plugins()
        self.assertEqual(out2.get("upgraded"), [])

    def test_http_import_cannot_spoof_bundled_source(self):
        # 外部 HTTP 导入传 source=bundled 会被降级为 user，不能冒充默认携带
        handler = _FakeHandler()
        import base64
        b64 = base64.b64encode(BUNDLED_ZIP.read_bytes()).decode("ascii")
        self.assertTrue(self.m.dispatch(handler, "POST", "/api/plugins/import", {},
                                        {"contentB64": b64, "name": "x.zip",
                                         "source": "bundled"}))
        body, _code = handler.calls[-1]
        self.assertTrue(body.get("ok"), body)
        rec = [x for x in self._registry() if x.get("pluginId") == body.get("pluginId")]
        self.assertEqual(len(rec), 1)
        self.assertEqual(rec[0].get("source"), "user")
        self.assertFalse(rec[0].get("bundled"))

    def test_link_probe_ok_when_optional_route_deps_missing(self):
        # 真机最小 rootfs 没有 fastapi/uvicorn；apk builder 主 CLI 零第三方依赖，
        # 这两项仅独立 FastAPI 路由需要。探测必须以入口 dry-run 为准，不能误判 link=error。
        self.m.list_plugins()
        root = self.home / "plugins" / "linren_apk_builder"
        with mock.patch.object(self.m, "dependency_preflight", return_value={
                "ok": False, "required": ["fastapi", "uvicorn"],
                "missing": ["fastapi", "uvicorn"],
                "hint": "缺少依赖", "installCommand": "", "autoInstall": False}):
            res = self.m._probe_plugin_runtime(root)
        self.assertEqual(res["status"], "ok", res)
        self.assertIn("cli dry-run rc=0", res["detail"])

    def test_deployment_syncs_bundled_plugins_to_guest(self):
        assets = LINUX_ASSETS.read_text(encoding="utf-8")
        self.assertIn("BUNDLED_PLUGIN_FILES", assets)
        self.assertIn("bundled-plugins/linren_apk_builder-1.0.34.zip", assets)
        self.assertIn("for (rel in BUNDLED_PLUGIN_FILES)", assets)
        boot = FIRST_BOOT.read_text(encoding="utf-8")
        self.assertIn('"$BRIDGE/agent/bundled-plugins"', boot)
        self.assertIn("usr/local/share/linren/agent/bundled-plugins", boot)


if __name__ == "__main__":
    unittest.main()
