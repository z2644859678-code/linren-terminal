"""v1.0.31.12 → v1.0.32 (A-I) 回归测试：env 参数引号、apt 锁冲突、post-P3 异步收尾、DNS、冷启动与版本一致性。

不依赖 Android 设备：fake loader 模拟 Husk libld.so（并模拟 guest usr/bin/env 的
NAME=value 参数解析，未加引号的多词值会像真机一样以 rc=127 失败）；mock getprop 模拟
宿主属性；first-boot.sh 中的 /system/bin/sh 重写为 /bin/sh；超时类用例把
`P3_HARD_TIMEOUT=360` 改为 2 秒，原始脚本仍断言总预算常量。
"""

import os
import shutil
import subprocess
import tarfile
import tempfile
import time
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parents[1]
GUEST_DIR = REPO / "app/src/main/assets/linren/guest"
HUSK_DIR = REPO / "app/src/main/assets/husk/arm64-v8a"
FIRST_BOOT = GUEST_DIR / "first-boot.sh"
NETLESS = None
BOOTSTRAP_AGENT = GUEST_DIR / "bootstrap-agent.sh"
START_AGENT = GUEST_DIR / "start-agent.sh"
INSTALL_HUSK = HUSK_DIR / "install-husk.sh"
BOOTSTRAP_SERVICE = REPO / "app/src/main/java/com/linren/terminal/BootstrapService.kt"
LINUX_ASSETS = REPO / "app/src/main/java/com/linren/terminal/LinuxAssets.kt"

FAKE_LOADER = """#!/bin/sh
# 模拟 Husk loader：跳过 --library-path，直接执行最后一个参数（guest shell 命令）
while [ $# -gt 0 ]; do
    case "$1" in
        --library-path) shift 2 ;;
        *) break ;;
    esac
done
if [ $# -eq 0 ]; then
    echo "missing program name" >&2
    exit 2
fi
# 模拟 guest usr/bin/env：-i 之后每个 NAME=value 必须是单个词，首个不含 '=' 的
# 参数是命令。若脚本里漏引号导致多词值被 shell 拆开（例如
# RES_OPTIONS=timeout:1 attempts:2），attempts:2 会被 env 当成命令名报错并退出 127。
if [ "$1" = "usr/bin/env" ]; then
    shift
    [ $# -gt 0 ] && [ "$1" = "-i" ] && shift
    while [ $# -gt 0 ]; do
        case "$1" in
            *=*) shift ;;
            /*|usr/*) break ;;
            *)
                echo "usr/bin/env: '$1': No such file or directory" >&2
                exit 127
                ;;
        esac
    done
fi
cmd=""
for arg in "$@"; do cmd=$arg; done
[ -n "${FAKE_LOADER_LOG:-}" ] && printf '%s\\n' "$cmd" >> "$FAKE_LOADER_LOG"
root=${FAKE_GUEST_ROOT:?}
case "$cmd" in
    "usr/bin/true") exit 0 ;;
esac
# guest python3 探针：以 rootfs 内是否存在 /usr/bin/python3 为准（宿主有 python3 不能算）
case "$cmd" in
    *"python3 -c"*"import json"*|*"command -v python3"*)
        [ -x "$root/usr/bin/python3" ] && exit 0 || exit 1 ;;
esac
case "$cmd" in
    *apt-get*)
        mode=${FAKE_APT_MODE:-ok}
        delay=${FAKE_APT_DELAY:-}
        [ -n "$delay" ] && sleep "$delay"
        case "$mode" in
            ok)
                case "$cmd" in
                    *install*)
                        mkdir -p "$root/usr/bin"
                        : > "$root/usr/bin/python3"
                        chmod 755 "$root/usr/bin/python3"
                        ;;
                esac
                echo "fake apt ok"
                exit 0
                ;;
            fail)
                echo "fake apt fail" >&2
                exit 100
                ;;
            hang)
                trap 'kill $sp 2>/dev/null; exit 143' TERM INT
                sleep 60 &
                sp=$!
                wait $sp
                exit 0
                ;;
        esac
        ;;
esac
case "$cmd" in
    *curl*github*) exit 0 ;;
esac
rewritten=$(printf '%s\\n' "$cmd" | sed "s|/usr/local/share/linren|$root/usr/local/share/linren|g")
exec /bin/sh -c "$rewritten"
"""

FAKE_BOOTSTRAP = """#!/bin/sh
root=${FAKE_GUEST_ROOT:?}
calls="$root/tmp/bootstrap-agent.calls"
n=0
[ -f "$calls" ] && n=$(cat "$calls" 2>/dev/null || echo 0)
n=$((n + 1))
echo "$n" > "$calls"
if [ "${FAKE_BOOTSTRAP_MODE:-ok}" = "fail-first" ] && [ "$n" -eq 1 ]; then
    echo "fake bootstrap: python3 missing"
    exit 69
fi
[ -x "$root/usr/bin/python3" ] || { echo "fake bootstrap: python3 missing"; exit 69; }
echo "fake bootstrap-agent ok"
exit 0
"""

FAKE_START_AGENT = """#!/bin/sh
files=${1:?}
mode=${FAKE_START_MODE:-ok}
calls="$files/linren/start-agent.calls"
n=0
[ -f "$calls" ] && n=$(cat "$calls" 2>/dev/null || echo 0)
n=$((n + 1))
echo "$n" > "$calls"
case "$mode" in
    ok)
        echo 8765 > "$files/linren/port"
        echo "fake agent ready"
        exit 0
        ;;
    fail-once)
        if [ "$n" -eq 1 ]; then
            echo "fake agent not ready"
            exit 72
        fi
        echo 8765 > "$files/linren/port"
        echo "fake agent ready (retry)"
        exit 0
        ;;
    *)
        echo "fake agent failed"
        exit 72
        ;;
esac
"""

FAKE_INSTALL_HUSK = """#!/bin/sh
dest=""
while [ $# -gt 0 ]; do
    case "$1" in
        --dest) dest=$2; shift 2 ;;
        *) shift ;;
    esac
done
[ -n "$dest" ] || exit 90
mkdir -p "$dest/bin" "$dest/etc/husk" "$dest/usr/bin" "$dest/usr/lib/aarch64-linux-gnu" \\
         "$dest/usr/local/share/linren/guest" "$dest/tmp"
ln -sf /bin/sh "$dest/bin/sh"
echo 'PRETTY_NAME="Fake Ubuntu"' > "$dest/etc/os-release"
: > "$dest/usr/bin/true"
chmod 755 "$dest/usr/bin/true"
cp "$(dirname "$0")/libc.so.6" "$dest/usr/lib/aarch64-linux-gnu/libc.so.6"
echo "fake install-husk done: $dest"
exit 0
"""

MOCK_GETPROP = """#!/bin/sh
if [ "$#" -eq 0 ]; then
    printf '%s\\n' "${MOCK_ALL_PROPS:-}"
    exit 0
fi
case "$1" in
    net.dns1) printf '%s' "${MOCK_DNS1:-}" ;;
    net.dns2) printf '%s' "${MOCK_DNS2:-}" ;;
    *) printf '%s' "${MOCK_PROP_OTHER:-}" ;;
esac
"""


def read_resolv(text):
    nameservers = []
    options = []
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("nameserver "):
            nameservers.append(line.split()[1])
        elif line.startswith("options "):
            options.append(line[len("options "):])
    return nameservers, options


class FirstBootHarness:
    def __init__(
        self,
        *,
        installed=True,
        apt_mode="ok",
        apt_delay="",
        bootstrap_mode="ok",
        start_mode="ok",
        host_dns="10.1.2.3 10.1.2.4",
        p3_timeout=360,
    ):
        self.tmp = Path(tempfile.mkdtemp(prefix="linren-ai-fbtest-"))
        self.files = self.tmp / "files"
        self.bridge = self.files / "linren"
        self.guest = self.bridge / "guest"
        self.husk = self.files / "husk-bundle"
        self.root = self.files / "root"
        self.bin = self.tmp / "bin"
        self.loader_log = self.bridge / "loader.log"
        for d in (self.guest, self.bin, self.husk, self.root / "tmp",
                  self.bridge / "web", self.bridge / "agent"):
            d.mkdir(parents=True, exist_ok=True)

        script = FIRST_BOOT.read_text()
        script = script.replace("/system/bin/sh", "/bin/sh")
        if p3_timeout != 360:
            script = script.replace("P3_HARD_TIMEOUT=360", f"P3_HARD_TIMEOUT={p3_timeout}")
        self.first_boot = self.guest / "first-boot.sh"
        self.first_boot.write_text(script)
        self.first_boot.chmod(0o755)

        for name, body in (
            ("bootstrap-agent.sh", FAKE_BOOTSTRAP),
            ("start-agent.sh", FAKE_START_AGENT),
            ("selfcheck.sh", "#!/bin/sh\nexit 0\n"),
        ):
            p = self.guest / name
            p.write_text(body)
            p.chmod(0o755)

        (self.bridge / "web/index.html").write_text("<html>fake</html>")
        for mod in (
            "linren-agent.py",
            "linren_ai_chat.py",
            "linren_extensions.py",
            "linren_profile.py",
            "linren_runtime_ops.py",
            "linren_plugin_manager.py",
            "linren_workspace.py",
        ):
            (self.bridge / "agent" / mod).write_text("# fake\n")

        self.loader = self.husk / "libld.so"
        self.loader.write_text(FAKE_LOADER)
        self.loader.chmod(0o755)
        (self.husk / "libc.so.6").write_bytes(b"FAKE-PATCHED-LIBC")

        self.rootfs_tar = self.husk / "ubuntu-base-arm64.tar.gz"
        with tarfile.open(self.rootfs_tar, "w:gz"):
            pass

        install_husk = self.husk / "install-husk.sh"
        install_husk.write_text(FAKE_INSTALL_HUSK)
        install_husk.chmod(0o755)

        if installed:
            self._populate_rootfs()

        getprop = self.bin / "getprop"
        getprop.write_text(MOCK_GETPROP)
        getprop.chmod(0o755)

        self.env = os.environ.copy()
        for key in ("LINREN_HOST_DNS", "RES_OPTIONS", "MOCK_ALL_PROPS", "MOCK_PROP_OTHER",
                    "MOCK_DNS1", "MOCK_DNS2"):
            self.env.pop(key, None)
        self.env["PATH"] = f"{self.bin}:{self.env.get('PATH', '/usr/bin:/bin')}"
        self.env["FAKE_GUEST_ROOT"] = str(self.root)
        self.env["FAKE_LOADER_LOG"] = str(self.loader_log)
        self.env["FAKE_APT_MODE"] = apt_mode
        if apt_delay:
            self.env["FAKE_APT_DELAY"] = apt_delay
        self.env["FAKE_BOOTSTRAP_MODE"] = bootstrap_mode
        self.env["FAKE_START_MODE"] = start_mode
        if host_dns:
            self.env["LINREN_HOST_DNS"] = host_dns

    def _populate_rootfs(self):
        for d in (
            self.root / "bin",
            self.root / "etc/husk",
            self.root / "usr/bin",
            self.root / "usr/lib/aarch64-linux-gnu",
            self.root / "usr/local/share/linren/guest",
            self.root / "tmp",
        ):
            d.mkdir(parents=True, exist_ok=True)
        sh_path = self.root / "bin/sh"
        if not sh_path.exists():
            os.symlink("/bin/sh", sh_path)
        (self.root / "etc/os-release").write_text('PRETTY_NAME="Fake Ubuntu"\n')
        true_bin = self.root / "usr/bin/true"
        true_bin.write_text("#!/bin/sh\nexit 0\n")
        true_bin.chmod(0o755)
        shutil.copy(self.husk / "libc.so.6", self.root / "usr/lib/aarch64-linux-gnu/libc.so.6")
        (self.root / "etc/husk/linren-token").write_text("test-token\n")
        marker = self.bridge / "husk_install_complete"
        marker.write_text("status=complete\nversion=1.0.31.11\nts=1\n")

    def run(self, timeout=30):
        started = time.monotonic()
        proc = subprocess.run(
            ["/bin/sh", str(self.first_boot), str(self.files), "1.0.31.11", str(self.loader)],
            cwd=str(self.tmp),
            env=self.env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=timeout,
        )
        proc.elapsed = time.monotonic() - started
        return proc

    def state(self):
        p = self.bridge / "state"
        return p.read_text().strip() if p.exists() else ""

    def net_done(self):
        p = self.bridge / "network-bootstrap.done"
        return p.read_text().strip() if p.exists() else ""

    def stages(self):
        p = self.bridge / "stages.txt"
        return p.read_text() if p.exists() else ""

    def log(self):
        p = self.bridge / "first-boot.log"
        return p.read_text() if p.exists() else ""

    def loader_calls(self):
        return self.loader_log.read_text() if self.loader_log.exists() else ""

    def count(self, name):
        for p in (self.bridge / f"{name}.calls", self.root / "tmp" / f"{name}.calls"):
            if p.exists():
                return int(p.read_text().strip())
        return 0

    def wait_for(self, predicate, timeout=10.0):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return True
            time.sleep(0.1)
        return predicate()

    def close(self):
        self.wait_for(lambda: self.net_done() != "", timeout=8.0)
        time.sleep(0.4)
        subprocess.run(
            ["pkill", "-f", str(self.tmp)],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
        )
        shutil.rmtree(self.tmp, ignore_errors=True)


class FirstBootBehaviourTests(unittest.TestCase):
    def make(self, **kwargs):
        h = FirstBootHarness(**kwargs)
        self.addCleanup(h.close)
        return h

    def test_a_i_original_contract_keeps_15s_and_post_hook(self):
        src = FIRST_BOOT.read_text()
        # 15 秒是 UI/前台降级窗口；后台网络任务用有限总预算 360 秒，避免杀掉未装完的 apt
        self.assertIn("P3_UI_GRACE=15", src)
        self.assertIn("P3_HARD_TIMEOUT=360", src)
        self.assertIn('timeout "$P3_HARD_TIMEOUT" /system/bin/sh', src)
        self.assertIn("build_post_net_script", src)
        self.assertIn("post-net-bootstrap.sh", src)
        self.assertIn('POST_SCRIPT=$BRIDGE/post-net-bootstrap.sh', src)

    def test_installed_fast_start_skips_p0_probes_and_p2(self):
        h = self.make(installed=True, host_dns="10.1.2.3 10.1.2.4")
        proc = h.run()
        self.assertEqual(proc.returncode, 0, proc.stderr + h.log())
        self.assertLess(proc.elapsed, 5.0, "已安装机型冷启动耗时过长")
        self.assertEqual(h.state(), "ready")
        stages = h.stages()
        self.assertIn("PASS|P0-loader|0|install complete; probes skipped", stages)
        self.assertIn("PASS|P2-install|0|husk_install_complete fast path", stages)
        calls = h.loader_calls()
        self.assertNotIn("P0-shell-ok", calls, "已安装机型不应再跑 P0 loader 探针")
        self.assertNotIn("install-husk", calls)

        nameservers, options = read_resolv((h.root / "etc/resolv.conf").read_text())
        self.assertEqual(nameservers[:2], ["10.1.2.3", "10.1.2.4"])
        self.assertIn("1.1.1.1", nameservers)
        self.assertIn("8.8.8.8", nameservers)
        self.assertLess(nameservers.index("10.1.2.4"), nameservers.index("1.1.1.1"))
        self.assertIn("timeout:1 attempts:2", " ".join(options))
        self.assertIn("host DNS: 10.1.2.3 10.1.2.4", h.log())

    def test_dns_fallback_without_host_dns(self):
        h = self.make(installed=True, host_dns="")
        proc = h.run()
        self.assertEqual(proc.returncode, 0, proc.stderr + h.log())
        nameservers, options = read_resolv((h.root / "etc/resolv.conf").read_text())
        self.assertEqual(nameservers[:2], ["223.5.5.5", "119.29.29.29"])
        self.assertIn("1.1.1.1", nameservers)
        self.assertIn("timeout:1 attempts:2", " ".join(options))
        self.assertIn("host DNS: <none, use fallback>", h.log())

    def test_p4_never_runs_apt_and_background_p3_lock_conflict_is_gone(self):
        """首次安装：P4/P5 快速失败，不执行 apt；P3 安装完 python3 后 post 补完 ready。"""
        h = self.make(
            installed=True,
            apt_delay="0.6",
            bootstrap_mode="fail-first",
            start_mode="fail-once",
        )
        # 模拟首次安装：rootfs 已解压但还没有 python3
        (h.root / "usr/bin/python3").unlink(missing_ok=True)
        proc = h.run()
        self.assertEqual(proc.returncode, 72)
        self.assertLess(proc.elapsed, 5.0)
        self.assertTrue(
            h.wait_for(lambda: h.state() == "ready", timeout=8.0),
            f"post-P3 未补完 ready state={h.state()!r}\n{h.log()}",
        )
        self.assertTrue(h.wait_for(lambda: "status=ok" in h.net_done(), timeout=3.0))
        self.assertEqual((h.bridge / "port").read_text().strip(), "8765")
        self.assertEqual(h.count("bootstrap-agent"), 2)
        self.assertGreaterEqual(h.count("start-agent"), 2)
        stages = h.stages()
        self.assertIn("PASS|P3-apt-install|0|python3 installed (background)", stages)
        # 可选工具在 python3 就绪、post-P3 拉起 agent 之后继续安装，不阻塞就绪
        self.assertTrue(
            h.wait_for(lambda: "PASS|P3-apt-extras|0|curl/git/openssh-client installed (background)" in h.stages(), timeout=8.0),
            h.stages(),
        )
        stages = h.stages()
        self.assertIn("PASS|P4-bootstrap|0|bootstrap-agent.sh (post-P3)", stages)
        self.assertIn("PASS|P5-agent|0|listener ready (post-P3)", stages)
        self.assertIn("=== first-boot async OK", h.log())

    def test_hung_p3_does_not_block_and_writes_degraded(self):
        h = self.make(
            installed=True,
            apt_mode="hang",
            bootstrap_mode="ok",
            start_mode="fail",
            p3_timeout=2,
        )
        (h.root / "usr/bin/python3").unlink(missing_ok=True)
        proc = h.run()
        self.assertLess(proc.elapsed, 5.0, "P3 挂起阻塞了 first-boot 前台")
        self.assertEqual(proc.returncode, 72)
        self.assertEqual(h.state(), "degraded")
        self.assertTrue(
            h.wait_for(lambda: "status=degraded" in h.net_done(), timeout=8.0),
            f"P3 超时后未写 degraded: {h.net_done()!r}\n{h.log()}",
        )
        self.assertIn("PASS|P3-background|0|detached", h.stages())

    def test_first_install_writes_marker_even_if_p3_hangs(self):
        h = self.make(
            installed=False,
            apt_mode="hang",
            start_mode="fail",
            p3_timeout=2,
        )
        proc = h.run()
        self.assertLess(proc.elapsed, 6.0)
        self.assertEqual(proc.returncode, 72)
        marker = h.bridge / "husk_install_complete"
        self.assertTrue(marker.exists())
        self.assertIn("status=complete", marker.read_text())
        self.assertIn("PASS|P2-install|0|install-husk.sh", h.stages())
        self.assertEqual(h.state(), "degraded")
        self.assertTrue(h.wait_for(lambda: "status=degraded" in h.net_done(), timeout=8.0))


    def test_guest_env_accepts_quoted_multivalue_assignment(self):
        """fake loader 模拟 guest usr/bin/env：若 RES_OPTIONS 未加引号会 rc=127。"""
        h = self.make(installed=True)
        proc = h.run()
        self.assertEqual(proc.returncode, 0, proc.stderr + h.log())
        out = proc.stdout + proc.stderr
        self.assertNotIn("'attempts:2'", out)
        self.assertNotIn("execvpe|attempts:2", out)
        self.assertIn("guest preflight (echo): OK", h.log())


class StaticContractTests(unittest.TestCase):
    def test_bootstrap_agent_has_no_apt_and_exits_69(self):
        src = BOOTSTRAP_AGENT.read_text()
        for line in src.splitlines():
            if line.lstrip().startswith("#"):
                continue
            self.assertNotIn("apt-get", line, "bootstrap-agent.sh 不应再同步调用 apt-get")
        self.assertIn("skip apt here (handled by background P3)", src)
        self.assertIn("exit 69", src)

    def test_start_agent_exits_fast_without_python3(self):
        src = START_AGENT.read_text()
        self.assertIn("python3 missing in guest; skip agent start", src)
        self.assertIn('exit 72', src)

    def test_env_res_options_is_single_quoted_word(self):
        """v1.0.31.10 真机回归：未加引号的 RES_OPTIONS 被 shell 拆成两个参数，
        guest usr/bin/env 把 attempts:2 当命令，所有 guest 命令 rc=127。"""
        src = FIRST_BOOT.read_text()
        self.assertEqual(src.count('RES_OPTIONS="timeout:1 attempts:2"'), 4)  # 1 处 export + 3 处 env 参数
        self.assertNotIn("RES_OPTIONS=timeout:1 attempts:2 \\", src)


    def test_first_boot_bounded_apt_and_dns(self):
        src = FIRST_BOOT.read_text()
        for needle in (
            "Acquire::http::Timeout=8",
            "Acquire::https::Timeout=8",
            "Acquire::Retries=0",
            "DPkg::Lock::Timeout=5",
            "timeout -k 3 60 apt-get",
            "timeout -k 5 120",
            "timeout -k 5 90",
            "options timeout:1 attempts:2",
            'RES_OPTIONS="timeout:1 attempts:2"',
            "python3 already present; skip apt",
            "上一轮 network bootstrap 仍在运行",
        ):
            self.assertIn(needle, src)

    def test_post_watcher_waits_for_done_and_sets_ready(self):
        src = FIRST_BOOT.read_text()
        self.assertIn("等 P3 落 status", src)
        self.assertIn('echo "ready" > "$FILES/linren/state"', src)
        self.assertIn("first-boot async OK", src)

    def test_install_husk_dns_host_first(self):
        src = INSTALL_HUSK.read_text()
        self.assertLess(src.find("for ns in ${LINREN_HOST_DNS:-}"), src.find("for ns in 1.1.1.1 8.8.8.8"))
        self.assertIn('echo "options timeout:1 attempts:2"', src)

    def test_bootstrap_service_async_ready_and_backoff(self):
        src = BOOTSTRAP_SERVICE.read_text()
        for needle in (
            "private const val MAX_RESTART_FAILURES = 5",
            "restartFailures >= MAX_RESTART_FAILURES",
            "now - lastRestartAt < 5_000L",
            'broadcast(false, "本地服务多次重启失败，请点击重新连接")',
            "val quickPoll = !initialized",
            "quickPoll -> 2_000L",
            "now - watchStartedAt < 400_000L",
            'broadcast(true, "本地终端已就绪")',
            "ConnectivityManager",
            'pb.environment()["LINREN_HOST_DNS"] = dns',
        ):
            self.assertIn(needle, src)

    def test_version_consistency(self):
        gradle = (REPO / "app/build.gradle.kts").read_text()
        self.assertIn("versionCode = 67", gradle)
        self.assertIn('versionName = "1.1.0"', gradle)
        assets = LINUX_ASSETS.read_text()
        self.assertIn('GUEST_SCRIPTS_REVISION = "1.1.0-native-rt23"', assets)
        self.assertIn('LINREN_APP_REVISION = "1.1.0-native-rt23"', assets)
        self.assertIn("syncHuskInstaller", assets)
        # 三期已移除 H5 前端（assets/linren/web），不再有 html 版本断言
        # 发布仓库不保留迭代过程文档：只校验 README 与开源归属声明存在
        readme = (REPO / "README.md").read_text()
        self.assertIn("Android", readme)
        self.assertNotIn("个人使用", readme)
        self.assertTrue((REPO / "THIRD_PARTY_NOTICES.md").is_file())
        self.assertTrue((REPO / "LICENSES" / "PRoot-NOTICE.txt").is_file())


class ScriptUnitTests(unittest.TestCase):
    def test_start_agent_script_returns_fast_when_python3_missing(self):
        tmp = Path(tempfile.mkdtemp(prefix="linren-ai-start-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        files = tmp / "files"
        (files / "linren").mkdir(parents=True)
        (files / "husk-bundle").mkdir(parents=True)
        (files / "root/etc/husk").mkdir(parents=True)
        loader = files / "husk-bundle/libld.so"
        loader.write_text("#!/bin/sh\nexit 0\n")
        loader.chmod(0o755)
        (files / "root/etc/husk/linren-token").write_text("token\n")
        script = tmp / "start-agent.sh"
        script.write_text(START_AGENT.read_text().replace("/system/bin/sh", "/bin/sh"))
        script.chmod(0o755)
        started = time.monotonic()
        proc = subprocess.run(
            ["/bin/sh", str(script), str(files), str(loader)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            timeout=15,
        )
        self.assertLess(time.monotonic() - started, 3.0)
        self.assertEqual(proc.returncode, 72)
        self.assertIn("python3 missing in guest", proc.stderr)
        self.assertFalse((files / "linren/agent-tries.txt").exists(),
                         "缺 python3 时不应进入 6 组候选循环")

    def test_bootstrap_agent_script_exits_69_without_python3(self):
        tmp = Path(tempfile.mkdtemp(prefix="linren-ai-bootstrap-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        script = tmp / "bootstrap-agent.sh"
        shutil.copy(BOOTSTRAP_AGENT, script)
        env = os.environ.copy()
        env["PATH"] = "/usr/bin:/bin"
        # 用一个不含 python3 的空 PATH 目录确保 command -v python3 失败
        empty = tmp / "emptybin"
        empty.mkdir()
        env["PATH"] = str(empty)
        proc = subprocess.run(["/bin/sh", str(script)], env=env,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                              text=True, timeout=10)
        self.assertEqual(proc.returncode, 69)
        self.assertIn("skip apt here", proc.stderr)


if __name__ == "__main__":
    unittest.main()
