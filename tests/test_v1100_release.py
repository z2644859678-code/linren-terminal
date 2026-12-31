"""v1.1.0 发布回归：体积清理 / 正式版本 / 共同创作说明 / 搜索并行与失败缓存 / linren-xrun。"""

import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
AGENT = ROOT / "app/src/main/assets/linren/agent"
GUEST = ROOT / "app/src/main/assets/linren/guest"
ASSETS = ROOT / "app/src/main/assets"

sys.path.insert(0, str(AGENT))
import linren_workspace as ws  # noqa: E402


class _Resp:
    def __init__(self, data):
        self._data = data

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class VersionAndNamingTest(unittest.TestCase):
    def test_01_version_1_1_0(self):
        gradle = (ROOT / "app/build.gradle.kts").read_text()
        self.assertIn("versionCode = 80", gradle)
        self.assertIn('versionName = "1.2.5"', gradle)
        la = (ROOT / "app/src/main/java/com/linren/terminal/LinuxAssets.kt").read_text()
        self.assertIn('GUEST_SCRIPTS_REVISION = "1.1.0-native-rt23"', la)
        self.assertIn('LINREN_APP_REVISION = "1.1.0-native-rt23"', la)

    def test_02_co_creation_and_storage_notice(self):
        about = (ROOT / "app/src/main/java/com/linren/terminal/LinrenSettings.kt").read_text()
        readme = (ROOT / "README.md").read_text()
        notice = (ROOT / "NOTICE").read_text()
        for txt in (about, readme):
            self.assertIn("linren", txt)
            self.assertIn("WorkBuddy", txt)
        self.assertIn("共同创作", about)
        self.assertIn("120 MB", about)
        self.assertIn("10 GB", about)
        self.assertIn("1 GB", about)
        self.assertIn("使用明细", about)
        self.assertIn("WorkBuddy", notice)
        self.assertIn("Co-created by linren and WorkBuddy", notice)

    def test_04_real_world_performance_notice(self):
        about = (ROOT / "app/src/main/java/com/linren/terminal/LinrenSettings.kt").read_text()
        readme = (ROOT / "README.md").read_text()
        phrases = ["30 分钟", "5 分钟", "800 MB", "10 分钟", "3 分钟", "2 分钟", "2 元", "非 HTML 套壳"]
        for txt in (about, readme):
            for kw in phrases:
                self.assertIn(kw, txt)

    def test_03_apk_slimming_cleanup(self):
        gradle = (ROOT / "app/build.gradle.kts").read_text()
        self.assertIn("isMinifyEnabled = true", gradle)
        self.assertNotIn('project(":harness:', gradle)
        self.assertNotIn('implementation(project(":ai-elements-genui"))', gradle)
        self.assertTrue((ROOT / "app/proguard-rules.pro").is_file())
        self.assertFalse((AGENT / ".pytest_cache").exists())
        self.assertFalse((ASSETS / "linren/plugins-examples").exists())


class ReleaseWorkflowTest(unittest.TestCase):
    def test_signed_release_workflow_has_required_guards(self):
        workflow = (ROOT / ".github/workflows/release.yml").read_text()
        self.assertIn("tags:", workflow)
        self.assertIn("workflow_dispatch:", workflow)
        self.assertNotIn("pull_request:", workflow)
        for secret in (
            "LINREN_KEYSTORE_BASE64",
            "LINREN_KEY_ALIAS",
            "LINREN_STORE_PASS",
            "LINREN_KEY_PASS",
        ):
            self.assertIn(f"secrets.{secret}", workflow)
        self.assertIn("zipalign", workflow)
        self.assertIn("apksigner", workflow)
        self.assertIn("bundleRelease", workflow)
        self.assertIn("shred", workflow)
        self.assertIn("--v1-signing-enabled true", workflow)
        self.assertIn("--v2-signing-enabled true", workflow)
        gradle = (ROOT / "app/build.gradle.kts").read_text()
        build_workflow = (ROOT / ".github/workflows/build-apk.yml").read_text()
        self.assertIn("storeType = releaseStoreType", gradle)
        self.assertIn("LINREN_KEYSTORE_TYPE: ${{ steps.signing.outputs.keystore_type }}", build_workflow)
        self.assertLess(workflow.index("Build unsigned APK and AAB"), workflow.index("Decode and validate keystore"))
        self.assertLess(workflow.index("Decode and validate keystore"), workflow.index("Zipalign APK"))
        self.assertLess(workflow.index("verify --verbose"), workflow.index("Upload signed release artifacts"))
        self.assertLess(workflow.index("Upload signed release artifacts"), workflow.index("Delete temporary keystore"))


class SearchGithubParallelTest(unittest.TestCase):
    def setUp(self):
        ws._clear_network_fail_cache()
        self.cfg = Path(tempfile.mkdtemp(prefix="linren-svc-")) / "ai_services.json"
        self.addCleanup(lambda: (self.cfg.unlink(missing_ok=True), self.cfg.parent.rmdir()))

    def test_10_search_fallbacks_run_parallel(self):
        def slow_urlopen(req, timeout=0):
            time.sleep(0.45)
            url = getattr(req, "full_url", str(req))
            if "duckduckgo" in url:
                return _Resp(json.dumps({"AbstractText": "ddg", "Heading": "H", "AbstractURL": "https://d"}).encode())
            return _Resp(json.dumps({"items": [{"full_name": "a/b", "html_url": "https://g"}]}).encode())

        with mock.patch.object(ws, "CFG", self.cfg), \
                mock.patch.object(ws, "urlopen", side_effect=slow_urlopen):
            ws.save_services({"search": {"enabled": True, "endpoint": "", "apiKey": ""}})
            t0 = time.monotonic()
            got = ws.web_search("parallel query")
            dt = time.monotonic() - t0
        self.assertTrue(got.get("ok"), got)
        self.assertLess(dt, 0.85, "ddg 与 github-search 应并行竞速，而不是串行 0.9s+")

    def test_11_failure_cache_skips_repeat(self):
        calls = []

        def failing(req, timeout=0):
            calls.append(getattr(req, "full_url", str(req)))
            raise OSError("boom")

        with mock.patch.object(ws, "CFG", self.cfg), \
                mock.patch.object(ws, "urlopen", side_effect=failing):
            ws.save_services({"search": {"enabled": True, "endpoint": "https://s.test/?q={query}", "apiKey": "k"}, "github": {"prefer": True}})
            r1 = ws.web_search("cache me")
            self.assertFalse(r1.get("ok"))
            n1 = len(calls)
            self.assertEqual(n1, 3)
            r2 = ws.web_search("cache me")
            self.assertFalse(r2.get("ok"))
            self.assertEqual(len(calls), n1, "失败缓存 60s 内不应重复请求")

        calls.clear()
        with mock.patch.object(ws, "CFG", self.cfg), \
                mock.patch.object(ws, "urlopen", side_effect=failing):
            ws.save_services({"github": {"prefer": True, "token": "tk"}})
            g1 = ws.github_fetch("https://raw.githubusercontent.com/a/b/c.txt")
            self.assertFalse(g1.get("ok"))
            n1 = len(calls)
            self.assertGreaterEqual(n1, 2)
            g2 = ws.github_fetch("https://raw.githubusercontent.com/a/b/c.txt")
            self.assertFalse(g2.get("ok"))
            self.assertEqual(len(calls), n1)

    def test_12_github_parallel_and_priority(self):
        seen = []
        lock = threading.Lock()

        def fake(req, timeout=0):
            url = getattr(req, "full_url", str(req))
            with lock:
                seen.append((url, req.get_header("Authorization") if hasattr(req, "get_header") else ""))
            if "ghproxy" in url:
                time.sleep(0.25)
                raise OSError("mirror down")
            time.sleep(0.2)
            return _Resp(b"ok-origin")

        with mock.patch.object(ws, "CFG", self.cfg), \
                mock.patch.object(ws, "urlopen", side_effect=fake):
            ws.save_services({"github": {"prefer": True, "token": "ghp_x"}})
            t0 = time.monotonic()
            got = ws.github_fetch("https://raw.githubusercontent.com/a/b/c.txt")
            dt = time.monotonic() - t0
        self.assertTrue(got.get("ok"), got)
        self.assertLess(dt, 0.8)
        self.assertIn("githubusercontent.com", seen[0][0])
        self.assertTrue(
            all(not ("ghproxy" in url and auth) for url, auth in seen),
            "GitHub credentials must never be sent to a mirror",
        )
        self.assertTrue(
            any("raw.githubusercontent.com" in url and auth == "Bearer ghp_x" for url, auth in seen),
            "the configured token should still be sent directly to GitHub",
        )

    def test_13_github_fetch_rejects_non_github_url_before_network(self):
        with mock.patch.object(ws, "CFG", self.cfg), \
                mock.patch.object(ws, "urlopen") as open_url:
            ws.save_services({"github": {"token": "ghp_x"}})
            result = ws.github_fetch("https://example.com/private.txt")

        self.assertFalse(result.get("ok"))
        open_url.assert_not_called()

    def test_14_custom_search_rejects_remote_http_before_sending_key(self):
        with mock.patch.object(ws, "urlopen") as open_url:
            with self.assertRaisesRegex(ValueError, "require HTTPS"):
                ws._search_channel_once(
                    "custom", "http://search.example/api?q=x", "x", 5, 1, "test-secret"
                )

        open_url.assert_not_called()


class XrunTest(unittest.TestCase):
    def test_20_installed_everywhere(self):
        script = GUEST / "linren-xrun"
        self.assertTrue(script.is_file())
        self.assertTrue(os.access(script, os.X_OK))
        boot = (GUEST / "first-boot.sh").read_text()
        self.assertIn("linren-xrun", boot)
        self.assertIn("/root/.linren/toolchain/bin/linren-xrun", boot)
        ba = (GUEST / "bootstrap-agent.sh").read_text()
        self.assertIn("linren-xrun", ba)
        la = (ROOT / "app/src/main/java/com/linren/terminal/LinuxAssets.kt").read_text()
        self.assertIn("syncXrunHelper", la)
        agent = (AGENT / "linren-agent.py").read_text()
        self.assertIn('"toolchain", "bin"', agent)

    def test_21_runs_binary_with_relative_lib_and_args(self):
        tmp = Path(tempfile.mkdtemp(prefix="linren-xrun-"))
        self.addCleanup(lambda: __import__("shutil").rmtree(tmp, True))
        src = tmp / "pkg"
        (src / "lib").mkdir(parents=True)
        binary = src / "tool"
        binary.write_bytes(b"\x7fELFfake-x86_64")
        binary.chmod(0o755)
        (src / "libfoo.so").write_text("so")
        (src / "lib" / "libbar.so").write_text("so2")
        work = tmp / "work"
        work.mkdir()
        (work / "rel.txt").write_text("r")
        qemu = tmp / "bin" / "qemu-x86_64"
        qemu.parent.mkdir()
        qemu.write_text('#!/bin/sh\necho "CWD=$(pwd)"\necho "LDP=$LD_LIBRARY_PATH"\nfor a in "$@"; do echo "ARG=$a"; done\nexit 7\n')
        qemu.chmod(0o755)

        scratch = tmp / "scratch"
        env = dict(os.environ, PATH=f"{tmp/'bin'}:{os.environ.get('PATH','')}", LINREN_SCRATCH=str(scratch))
        absf = tmp / "abs.txt"
        absf.write_text("a")
        p = subprocess.run(
            ["bash", str(GUEST / "linren-xrun"), str(binary), str(absf), "--out=" + str(tmp / "out.txt"), "rel.txt"],
            cwd=str(work), env=env, capture_output=True, text=True, timeout=20,
        )
        self.assertEqual(p.returncode, 7, p.stderr + p.stdout)
        out = p.stdout
        self.assertIn("CWD=" + str(scratch / "xrun" / "bin"), out)
        self.assertIn("LDP=../lib", out)
        self.assertIn("ARG=./tool", out)
        rel_abs = os.path.relpath(absf, scratch / "xrun" / "bin")
        self.assertIn("ARG=" + rel_abs, out)
        self.assertIn("ARG=--out=" + os.path.relpath(tmp / "out.txt", scratch / "xrun" / "bin"), out)
        self.assertIn("ARG=" + os.path.relpath(work / "rel.txt", scratch / "xrun" / "bin"), out)
        self.assertTrue((scratch / "xrun" / "bin" / "tool").is_file())
        self.assertTrue((scratch / "xrun" / "lib" / "libfoo.so").is_file())
        self.assertTrue((scratch / "xrun" / "lib" / "libbar.so").is_file())

        p2 = subprocess.run(["bash", str(GUEST / "linren-xrun"), str(binary)],
                            cwd=str(work), env=dict(env, PATH="/usr/bin:/bin"), capture_output=True, text=True)
        self.assertEqual(p2.returncode, 127)


if __name__ == "__main__":
    unittest.main()
