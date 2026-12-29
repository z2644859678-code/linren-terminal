import importlib.util
import unittest
from pathlib import Path


AGENT_PATH = (
    Path(__file__).resolve().parents[1]
    / "app/src/main/assets/linren/agent/linren-agent.py"
)
SPEC = importlib.util.spec_from_file_location("linren_agent_risk", AGENT_PATH)
AGENT = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(AGENT)

EXT_PATH = (
    Path(__file__).resolve().parents[1]
    / "app/src/main/assets/linren/agent/linren_extensions.py"
)
EXT_SPEC = importlib.util.spec_from_file_location("linren_ext_risk", EXT_PATH)
EXT = importlib.util.module_from_spec(EXT_SPEC)
EXT_SPEC.loader.exec_module(EXT)

PROBE_COMMANDS = [
    'echo "== [HW-CPU-ARCH / HW-CPU-CORES / HW-CPU-ONLINE] =="; uname -a; nproc; '
    "cat /sys/devices/system/cpu/online 2>&1; "
    "cat /sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq 2>&1",
    'echo "== [HW-CPU-USAGE] /proc/stat 两次采样 =="; '
    """awk '/^cpu /{print "t0",$0}' /proc/stat; sleep 1; awk '/^cpu /{print "t1",$0}' /proc/stat""",
    'echo "== [HW-CPU-MODEL / HW-CPU-VENDOR / HW-CPU-FLAGS] /proc/cpuinfo =="; '
    "ls -l /proc/cpuinfo 2>&1; head -30 /proc/cpuinfo 2>&1",
    "echo \"== [HW-MEM-TOTAL / HW-MEM-AVAILABLE / HW-MEM-FREE / HW-MEM-USED / HW-MEM-SWAP-TOTAL] ==\"; "
    "grep -E '^(MemTotal|MemFree|MemAvailable|SwapTotal|SwapFree):' /proc/meminfo",
    "echo \"== [HW-MEM-APP-RSS / HW-MEM-APP-VMSIZE] ==\"; awk '/^(VmRSS|VmSize):/' /proc/$$/status",
    'echo "== [HW-MEM-CGROUP-LIMIT / HW-MEM-CGROUP-USAGE / HW-LOAD-PSI-MEM] cgroup 与 pressure =="; '
    "ls -l /sys/fs/cgroup/memory.max /sys/fs/cgroup/memory.current /proc/pressure/memory 2>&1; "
    "cat /sys/fs/cgroup/memory.max /sys/fs/cgroup/memory.current /proc/pressure/memory 2>&1",
]


class RiskModelTests(unittest.TestCase):
    def test_probe_commands_are_normal(self):
        for cmd in PROBE_COMMANDS:
            self.assertEqual(AGENT.classify_risk(cmd), "normal", cmd)
            self.assertFalse(AGENT.dangerous([cmd]), cmd)

    def test_risk_levels_and_legacy_classification(self):
        # 1.0.31.12：classify_risk 兼容旧两态（L2 不可逆才叫 danger）；新增 L0/L1/L2 三级
        self.assertEqual(AGENT.classify_risk_level("ls -la /tmp"), "L0")
        self.assertEqual(AGENT.classify_risk_level("systemctl status nginx"), "L0")
        self.assertEqual(AGENT.classify_risk_level("cp a.txt b.txt"), "L1")
        self.assertEqual(AGENT.classify_risk_level("apt install nginx"), "L1")
        self.assertEqual(AGENT.classify_risk_level("echo hi >> /tmp/x"), "L1")
        self.assertEqual(AGENT.classify_risk_level("echo hi > /tmp/x"), "L2")
        self.assertEqual(AGENT.classify_risk_level("sed -i s/a/b/ f"), "L2")
        self.assertEqual(AGENT.classify_risk_level("rm -rf /tmp/foo"), "L2")
        self.assertEqual(AGENT.classify_risk_level("chmod -R 777 /tmp/a"), "L2")
        self.assertEqual(AGENT.classify_risk_level("rm -rf /"), "L2")
        self.assertEqual(AGENT.classify_risk_level("mkfs.ext4 /dev/sda1"), "L2")
        self.assertEqual(AGENT.classify_risk("cp missing.txt out.txt"), "normal")
        self.assertEqual(AGENT.classify_risk("echo hi > /tmp/x"), "danger")
        self.assertEqual(AGENT.classify_risk("sed -i s/a/b/ f"), "danger")
        self.assertEqual(AGENT.classify_risk("rm -rf /"), "danger")
        self.assertEqual(AGENT.classify_risk("mkfs.ext4 /dev/sda1"), "danger")

    def test_l2_irreversible_requires_confirmation_everywhere(self):
        for cmd in ("rm -rf /", "rm -rf /*", "rm -rf ~", "chmod -R 777 /",
                    "rm -rf /tmp/foo", "chmod -R 777 /tmp/a", "rm -f /tmp/a.txt",
                    "dd if=/dev/zero of=/tmp/disk.img bs=1M count=1",
                    "chown root:root /tmp/f", "truncate -s 0 /tmp/f",
                    "apt remove nginx", "git reset --hard", "shutdown -h now",
                    ":(){ :|:& };:"):
            self.assertTrue(AGENT.dangerous([cmd]), cmd)
            self.assertEqual(AGENT.classify_risk(cmd), "danger", cmd)
        # L0/L1 不弹确认
        for cmd in ("ls -la /tmp", "ps aux", "df -h", "cp a b", "echo hi >> /tmp/x",
                    "mkdir -p /tmp/a/b", "apt install nginx", 'echo "rm -rf /"'):
            self.assertFalse(AGENT.dangerous([cmd]), cmd)
            self.assertEqual(AGENT.classify_risk(cmd), "normal", cmd)

    def test_removed_probe_and_chain_helpers_are_gone(self):
        for name in ("is_readonly_probe", "split_shell_segments", "READONLY_TOKENS",
                     "DIAG_PREFIX_RE", "GREP_CMD_RE", "CHAIN_DEPS", "blocker_for",
                     "extract_artifacts", "failure_kind"):
            self.assertFalse(hasattr(AGENT, name), name)


class ContinuePolicyTests(unittest.TestCase):
    def test_normal_failure_does_not_stop(self):
        for result in (
            {"exitCode": 1, "risk": "normal", "errorClass": "command_failed", "signal": None},
            {"exitCode": 1, "risk": "normal", "errorClass": "no_match", "signal": None},
            {"exitCode": 2, "risk": "normal", "errorClass": "permission_denied", "signal": None},
            {"exitCode": 127, "risk": "normal", "errorClass": "command_not_found", "signal": None},
        ):
            self.assertTrue(AGENT.should_continue("ls /proc/pressure/memory", result), result)

    def test_only_danger_fatal_or_signal_stops(self):
        self.assertFalse(AGENT.should_continue(
            "rm -rf /", {"exitCode": 1, "risk": "danger", "errorClass": "command_failed", "signal": None}))
        self.assertFalse(AGENT.should_continue(
            "apt install x", {"exitCode": 100, "risk": "normal", "errorClass": "system_fatal", "signal": None}))
        self.assertFalse(AGENT.should_continue(
            "sleep 99", {"exitCode": 137, "risk": "normal", "errorClass": "signal", "signal": 9}))

    def test_success_always_continues(self):
        self.assertTrue(AGENT.should_continue(
            "echo ok", {"exitCode": 0, "risk": "normal", "errorClass": "success", "signal": None}))
        self.assertTrue(AGENT.should_continue(
            "rm -rf /tmp/x", {"exitCode": 0, "risk": "danger", "errorClass": "success", "signal": None}))

    def test_semantic_flags_only_read_exit_and_stderr(self):
        flags = AGENT.semantic_flags("grep foo bar.txt", 1, "", "command_failed")
        self.assertTrue(flags["noMatch"])
        self.assertEqual(flags["errorClass"], "no_match")
        flags = AGENT.semantic_flags("grep foo bar.txt", 1, "grep: bar.txt: No such file", "permission_denied")
        self.assertFalse(flags["noMatch"])
        self.assertTrue(flags["runtimeError"])
        self.assertTrue(flags["permissionDenied"])
        self.assertFalse(flags["conditionFalse"])


class FinishSummaryTests(unittest.TestCase):
    def _result(self, cmd, rc, stderr="", err="command_failed", risk="normal", signal=None):
        return {"command": cmd, "stdout": "", "stderr": stderr, "exitCode": rc,
                "errorClass": err, "risk": risk, "signal": signal,
                "durationMs": 1, "timeout": False, "cancelled": False}

    def test_middle_failure_does_not_mark_stopped_early(self):
        results = [
            self._result("echo 1", 0, err="success"),
            self._result("cat /proc/pressure/memory", 1, "Permission denied", "permission_denied"),
            self._result("echo 3", 0, err="success"),
        ]
        data = AGENT.finish(results, requested=3)
        self.assertFalse(data["ok"])
        self.assertEqual(data["exitCode"], 1)
        self.assertIsNone(data["stoppedAt"])
        self.assertFalse(data["stoppedEarly"])
        self.assertEqual(len(data["results"]), 3)
        self.assertEqual(data["completedSteps"], 2)

    def test_danger_failure_marks_stopped(self):
        results = [
            self._result("rm -rf /", 1, "denied", "command_failed", risk="danger"),
            self._result("echo after", 0, err="success"),
        ]
        data = AGENT.finish(results, requested=2)
        self.assertTrue(data["stoppedEarly"])
        self.assertTrue(data["blocked"])
        self.assertEqual(data["stoppedAt"], 0)

    def test_system_fatal_marks_blocked(self):
        results = [
            self._result("apt install x", 100, "E: Sub-process /usr/bin/dpkg returned an error code", "system_fatal"),
            self._result("echo after", 0, err="success"),
        ]
        data = AGENT.finish(results, requested=2)
        self.assertTrue(data["stoppedEarly"])
        self.assertTrue(data["blocked"])
        self.assertEqual(data["stoppedAt"], 0)


class ExtensionExitCodeTests(unittest.TestCase):
    def test_exit_code_does_not_infer_from_command_text(self):
        self.assertEqual(EXT.translate_exit_code(1, "grep foo x", ""), "no_match")
        self.assertEqual(EXT.translate_exit_code(1, "test -f x", ""), "no_match")
        self.assertEqual(
            EXT.translate_exit_code(1, "ls /nope", "ls: cannot access '/nope': No such file or directory"),
            "command_failed")
        self.assertEqual(
            EXT.translate_exit_code(1, "grep foo x", "grep: x: Permission denied"),
            "command_failed")


if __name__ == "__main__":
    unittest.main()