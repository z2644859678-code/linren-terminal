"""P0 离线 Python 运行时回归测试（versionCode=55 / native-rt12）。

覆盖：
  1) APK assets 随包携带 python-runtime-arm64.tar.gz（体积、无符号链接/硬链接、AArch64）
  2) 运行时完整性：解释器、标准库关键模块、libexpat/libsqlite3/libreadline、CA 证书
  3) first-boot.sh 的 P2-python 解压与校验、P3 跳过联网 apt、du 存储占用只读诊断
  4) LinuxAssets 覆盖安装补拷 runtime；start-agent 注入 SSL_CERT_FILE
  5) 可复现构建脚本与版本号
"""

import subprocess
import tarfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
ASSETS = ROOT / "app/src/main/assets"
RUNTIME = ASSETS / "linren/runtime/python-runtime-arm64.tar.gz"
FIRST_BOOT = ASSETS / "linren/guest/first-boot.sh"
START_AGENT = ASSETS / "linren/guest/start-agent.sh"
LINUX_ASSETS = ROOT / "app/src/main/java/com/linren/terminal/LinuxAssets.kt"
BUILD_SCRIPT = ROOT / "tools/build-python-runtime.sh"


class OfflinePythonBundleTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tar = tarfile.open(RUNTIME, "r:gz")
        cls.members = {m.name: m for m in cls.tar.getmembers()}

    @classmethod
    def tearDownClass(cls):
        cls.tar.close()

    def test_01_bundle_exists_and_size_reasonable(self):
        self.assertTrue(RUNTIME.is_file())
        size = RUNTIME.stat().st_size
        # 7~12 MB：太小说明缺包，太大说明文档/重复副本没清理
        self.assertGreater(size, 6 * 1024 * 1024)
        self.assertLess(size, 12 * 1024 * 1024)

    def test_02_no_symlink_or_hardlink_entries(self):
        links = [m.name for m in self.members.values() if m.issym() or m.islnk()]
        self.assertEqual(links, [], "Android toybox tar 在应用私有目录不支持链接条目")

    def test_03_python3_and_python312_are_elf(self):
        self.assertIn("usr/bin/python3", self.members)
        self.assertIn("usr/bin/python3.12", self.members)
        for rel in ("usr/bin/python3", "usr/bin/python3.12"):
            head = self.tar.extractfile(rel).read(64)
            self.assertEqual(head[:4], b"\x7fELF", f"{rel} should be a real ELF binary")
            # e_machine（偏移 18）小端：0xB7 = AArch64
            self.assertEqual(int.from_bytes(head[18:20], "little"), 0xB7)

    def test_04_stdlib_modules_for_agent(self):
        for rel in (
            "usr/lib/python3.12/os.py",
            "usr/lib/python3.12/json/__init__.py",
            "usr/lib/python3.12/http/server.py",
            "usr/lib/python3.12/urllib/request.py",
            "usr/lib/python3.12/argparse.py",
            "usr/lib/python3.12/pathlib.py",
            "usr/lib/python3.12/sqlite3/__init__.py",
            "usr/lib/python3.12/ssl.py",
            "usr/lib/python3.12/_sysconfigdata__linux_aarch64-linux-gnu.py",
            "usr/bin/python3.12",
        ):
            self.assertIn(rel, self.members, f"missing {rel}")

    def test_05_dynload_extensions(self):
        names = [n for n in self.members if n.startswith("usr/lib/python3.12/lib-dynload/")]
        # pyexpat 在 Ubuntu 3.12-minimal 里是内建进解释器（NEEDED libexpat.so.1），不在 lib-dynload
        for key in ("_ssl", "_sqlite3", "_decimal", "_ctypes", "_lzma"):
            self.assertTrue(any(key in n for n in names), f"missing lib-dynload {key}")

    def test_06_required_shared_libs_present(self):
        for rel in (
            "usr/lib/aarch64-linux-gnu/libexpat.so.1",
            "usr/lib/aarch64-linux-gnu/libsqlite3.so.0",
            "usr/lib/aarch64-linux-gnu/libreadline.so.8",
        ):
            self.assertIn(rel, self.members)

    def test_07_ca_certificates(self):
        for rel in ("etc/ssl/certs/ca-certificates.crt", "usr/lib/ssl/cert.pem"):
            self.assertIn(rel, self.members)
        pem = self.tar.extractfile("etc/ssl/certs/ca-certificates.crt").read()
        self.assertGreater(pem.count(b"BEGIN CERTIFICATE"), 50)

    def test_08_no_docs_man(self):
        bad = [n for n in self.members if n.startswith("usr/share/doc/") or n.startswith("usr/share/man/")]
        self.assertEqual(bad, [])


class FirstBootOfflinePythonTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sh = FIRST_BOOT.read_text()

    def test_10_p2_python_stage(self):
        self.assertIn("STAGE=P2-python", self.sh)
        self.assertIn('PY_RUNTIME_BUNDLE=$BRIDGE/runtime/python-runtime-arm64.tar.gz', self.sh)
        # 兼容 aapt2 把 .tar.gz 展开为 .tar（去 .gz 后缀）的现实
        self.assertIn('PY_RUNTIME_BUNDLE=$BRIDGE/runtime/python-runtime-arm64.tar', self.sh)
        self.assertIn('tar xzf "$PY_RUNTIME_BUNDLE" -C "$ROOT"', self.sh)
        self.assertIn('tar xf  "$PY_RUNTIME_BUNDLE" -C "$ROOT"', self.sh)
        self.assertIn("record_stage PASS P2-python 0", self.sh)
        self.assertIn("record_stage FAIL P2-python", self.sh)

    def test_11_runtime_verify_checks_stdlib(self):
        self.assertIn("python3 runtime verify", self.sh)
        self.assertIn("import json, http.server, urllib.request, argparse, pathlib, ssl, sqlite3", self.sh)

    def test_12_p3_skipped_when_bundled(self):
        self.assertIn('if [ "$_py_ok" -eq 1 ]; then', self.sh)
        self.assertIn("跳过联网 apt 引导", self.sh)
        self.assertIn("skipped (offline python runtime)", self.sh)
        # 原来旧联网路径仍在 else 分支里（bundle 缺失时兜底）
        self.assertIn("_launch_net", self.sh)

    def test_13_python_perm_fix_after_extract(self):
        self.assertIn('chmod 755 "$ROOT/usr/bin/python3" "$ROOT/usr/bin/python3.12"', self.sh)
        self.assertIn("chmod -R a+rX", self.sh)

    def test_14_storage_report_readonly_du(self):
        self.assertIn("storage_report()", self.sh)
        self.assertIn("du -sm /usr/local /usr/lib /usr/share", self.sh)
        self.assertIn("storage-report.txt", self.sh)
        self.assertIn("=== 存储占用（guest du -sm", self.sh)
        # finish 无论成功失败都会调用（只读诊断）
        finish_block = self.sh[self.sh.index("finish() {"):self.sh.index("finish() {") + 260]
        self.assertIn("storage_report", finish_block)

    def test_15_first_boot_sh_syntax(self):
        r = subprocess.run(["sh", "-n", str(FIRST_BOOT)], capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_16_start_agent_fake_ssl_env(self):
        s = START_AGENT.read_text()
        self.assertIn("SSL_CERT_FILE=/etc/ssl/certs/ca-certificates.crt", s)
        self.assertIn("SSL_CERT_DIR=/etc/ssl/certs", s)


class AssetsAndVersionTest(unittest.TestCase):
    def test_20_linux_assets_copies_runtime(self):
        s = LINUX_ASSETS.read_text()
        self.assertIn('PY_RUNTIME_ASSET = "linren/runtime/python-runtime-arm64.tar.gz"', s)
        self.assertIn('PY_RUNTIME_ASSET_TAR = "linren/runtime/python-runtime-arm64.tar"', s)
        self.assertIn("ensurePythonRuntime(ctx, files, onProgress)", s)
        self.assertIn("python-runtime.version", s)
        self.assertIn('GUEST_SCRIPTS_REVISION = "1.1.0-native-rt23"', s)
        self.assertIn('LINREN_APP_REVISION = "1.1.0-native-rt23"', s)

    def test_21_build_script_reproducible(self):
        self.assertTrue(BUILD_SCRIPT.is_file())
        s = BUILD_SCRIPT.read_text()
        self.assertIn("--hard-dereference", s)
        self.assertEqual(s.count("_arm64.deb") + s.count("_all.deb"), 11)
        self.assertIn("python3.12-minimal", s)
        self.assertIn("ca-certificates", s)

    def test_22_gradle_version_bumped(self):
        s = (ROOT / "app/build.gradle.kts").read_text()
        self.assertIn("versionCode = 80", s)
        self.assertIn('versionName = "1.2.5"', s)

    def test_23_readme_and_notices(self):
        rd = (ROOT / "README.md").read_text()
        self.assertIn("离线 Python", rd)
        self.assertIn("Android", rd)
        self.assertNotIn("个人使用", rd)
        self.assertTrue((ROOT / "THIRD_PARTY_NOTICES.md").is_file())


if __name__ == "__main__":
    unittest.main()
