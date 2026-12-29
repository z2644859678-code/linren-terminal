"""v1.0.33 结构化工具改造回归测试（《LinRen-1.0.33-结构化工具改造执行指令》验收 1-9）。

覆盖：
  * 适配层 workspace_adapter.dispatch：workspace.list / read / save / preview_html / combine / pack
  * plugin.invoke 仅 green 可调、结果脱敏；runtime.status / system.recover；search / github
  * 参数与安全校验：越界路径拒绝、超长内容拒绝、二进制只回类型与大小、结果 4000 字符截断
  * AI 对话链路：TOOLS 下发、结构化工具分发、workspace.save / system.recover 审批挂起 +
    按 toolName 回放 + 幂等 + edit 拒绝 + reject 不落盘不执行、步数上限、审计日志
  * 提示词 / 工具目录 / 上下文工具清单对齐；部署清单包含 workspace_adapter.py
"""

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "app/src/main/assets/linren/agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ai_chat = _load("linren_ai_chat_struct_test", AGENT_DIR / "linren_ai_chat.py")
ws = _load("linren_workspace_struct_test", AGENT_DIR / "linren_workspace.py")
from core.tools import workspace_adapter as adapter  # noqa: E402
from core import config as core_config  # noqa: E402
from core.context import prompts  # noqa: E402


class _Headers(dict):
    def get(self, key, default=None):
        for k, v in self.items():
            if k.lower() == str(key).lower():
                return v
        return default


class FakeHandler:
    def __init__(self, headers=None, authorized=True):
        self.headers = _Headers(headers or {})
        self.authorized = authorized
        self.wfile = io.BytesIO()
        self.sse_status = None
        self.sent_headers = []
        self.json_calls = []

    def _authorized(self, body=None):
        return self.authorized

    def _cors(self):
        pass

    def _json(self, obj, code=200):
        self.json_calls.append((obj, code))

    def send_response(self, code):
        self.sse_status = code

    def send_header(self, k, v):
        self.sent_headers.append((k, v))

    def end_headers(self):
        pass


def parse_sse(raw: bytes):
    out = []
    for frame in raw.decode("utf-8").split("\n\n"):
        for line in frame.split("\n"):
            if line.startswith("data:"):
                out.append(json.loads(line[5:].strip()))
    return out


def sse_events(handler):
    return parse_sse(handler.wfile.getvalue())


def tool_call(call_id, name, args):
    return {
        "id": call_id,
        "type": "function",
        "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)},
    }


class _DummyConfig:
    def __init__(self, home):
        self.home = Path(home)


def _prepared(user_input="hi"):
    return {
        "messages": [{"role": "system", "content": "sys"}, {"role": "user", "content": user_input}],
        "task_id": "default",
        "kind": "main",
        "user_input": user_input,
        "trace_id": "trace-struct",
        "token_estimate": 12,
        "cache": {"static_prefix_hash": "abc", "token_hits": 0},
    }


class _FakePluginManager:
    def __init__(self, state="green", result=None):
        self.state = state
        self.result = result if result is not None else {
            "ok": True, "exitCode": 0, "stdout": "plugin out", "stderr": "",
            "pluginId": "demo", "tool": "build", "result": {"built": True},
        }
        self.get_calls = []
        self.invoke_calls = []

    def get_plugin(self, pid):
        self.get_calls.append(pid)
        if pid == "missing":
            return {"ok": False, "error": "not found", "errorClass": "not_found"}
        return {"ok": True, "record": {"pluginId": pid, "state": self.state, "deleted": False}}

    def ai_invoke(self, plugin_id, tool, params, session_token, timeout):
        self.invoke_calls.append((plugin_id, tool, params, session_token, timeout))
        return dict(self.result)


def _setup_ws(base: Path):
    ws.WORK_BASE = base / "work"
    ws.INBOX_BASE = base / "inbox"
    ws.PREVIEW_BASE = base / "preview"
    ws.WORK, ws.INBOX, ws.PREVIEW = ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE
    for d in (ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE):
        d.mkdir(parents=True, exist_ok=True)
    (ws.WORK_BASE / "hello.txt").write_text("hello world", encoding="utf-8")
    (ws.WORK_BASE / "big.txt").write_text("0123456789" * 2000, encoding="utf-8")
    (ws.WORK_BASE / "img.bin").write_bytes(b"\x00\x01\x02PNGDATA")
    (ws.WORK_BASE / "page.html").write_text("<h1>PAGE</h1>", encoding="utf-8")
    (ws.WORK_BASE / "sub").mkdir()
    (ws.WORK_BASE / "sub" / "a.js").write_text("console.log(1)", encoding="utf-8")
    with zipfile.ZipFile(ws.WORK_BASE / "demo.zip", "w") as zf:
        zf.writestr("src/app.js", "console.log(2)")
    (ws.INBOX_BASE / "in.txt").write_text("inbox content", encoding="utf-8")
    (base / "outside.txt").write_text("OUTSIDE", encoding="utf-8")


class AdapterTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.base = Path(cls.tmp.name)
        _setup_ws(cls.base)
        adapter.set_workspace_module(ws)

    @classmethod
    def tearDownClass(cls):
        adapter.set_workspace_module(None)
        adapter.set_plugin_module(None)
        cls.tmp.cleanup()

    def setUp(self):
        adapter.set_plugin_module(None)

    def tearDown(self):
        adapter.set_plugin_module(None)

    # 1. workspace.list / workspace.read
    def test_workspace_list_and_read_text_and_binary(self):
        r = adapter.dispatch("workspace.list", {"dest": "work"}, {"session_id": "default"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["data"]["dest"], "work")
        names = {f["name"] for f in r["data"]["files"]}
        self.assertIn("hello.txt", names)
        self.assertIn("sub", names)
        # 嵌套目录文件出现
        paths = {f["path"] for f in r["data"]["files"]}
        self.assertIn("sub/a.js", paths)

        r2 = adapter.dispatch("workspace.list", {"dest": "inbox"}, {"session_id": "default"})
        self.assertTrue(r2["ok"])
        self.assertIn("in.txt", {f["name"] for f in r2["data"]["files"]})

        # depth=0 不递归子目录
        r3 = adapter.dispatch("workspace.list", {"dest": "work", "depth": 0})
        self.assertTrue(r3["ok"])
        self.assertNotIn("sub/a.js", {f["path"] for f in r3["data"]["files"]})

        # 读文本
        r4 = adapter.dispatch("workspace.read", {"rel": "hello.txt", "dest": "work"})
        self.assertTrue(r4["ok"], r4)
        self.assertFalse(r4["data"]["binary"])
        self.assertEqual(r4["data"]["content"], "hello world")
        self.assertEqual(r4["data"]["size"], 11)
        self.assertNotIn("path", r4["data"])
        self.assertNotIn(str(self.base), json.dumps(r4, ensure_ascii=False))

        # 读二进制：只回类型与大小，不回正文
        r5 = adapter.dispatch("workspace.read", {"rel": "img.bin", "dest": "work"})
        self.assertTrue(r5["ok"], r5)
        self.assertTrue(r5["data"]["binary"])
        self.assertEqual(r5["data"]["size"], 10)
        self.assertEqual(r5["data"]["contentType"], "application/octet-stream")
        self.assertNotIn("content", r5["data"])
        self.assertIn("note", r5["data"])

        # 读 inbox / 缺失
        r6 = adapter.dispatch("workspace.read", {"rel": "in.txt", "dest": "inbox"})
        self.assertTrue(r6["ok"])
        self.assertEqual(r6["data"]["content"], "inbox content")
        r7 = adapter.dispatch("workspace.read", {"rel": "nope.txt", "dest": "work"})
        self.assertFalse(r7["ok"])
        self.assertEqual(r7["error"]["code"], "missing")

        # maxBytes 生效
        r8 = adapter.dispatch("workspace.read", {"rel": "big.txt", "dest": "work", "maxBytes": 100})
        self.assertTrue(r8["ok"])
        self.assertEqual(len(r8["data"]["content"]), 100)
        self.assertTrue(r8["data"]["truncated"])

    def test_workspace_path_and_arg_validation(self):
        for bad in ({"rel": "../outside.txt", "dest": "work"},
                    {"rel": "/etc/passwd", "dest": "work"},
                    {"rel": "a/../../outside.txt", "dest": "work"},
                    {"rel": "", "dest": "work"}):
            r = adapter.dispatch("workspace.read", bad)
            self.assertFalse(r["ok"], bad)
            self.assertIn(r["error"]["code"], ("path_invalid", "missing"), (bad, r))
            # 越界必须明确是 path_invalid
            if bad["rel"]:
                self.assertEqual(r["error"]["code"], "path_invalid", bad)

        r = adapter.dispatch("workspace.read", {"rel": "hello.txt", "dest": "work", "maxBytes": "x"})
        self.assertEqual(r["error"]["code"], "invalid_argument")
        r = adapter.dispatch("workspace.read", {"rel": "hello.txt", "dest": "work", "maxBytes": 999999})
        self.assertEqual(r["error"]["code"], "invalid_argument")
        r = adapter.dispatch("workspace.read", {"rel": "hello.txt", "dest": "elsewhere"})
        self.assertEqual(r["error"]["code"], "invalid_argument")
        # list 越界 rel / 非法 depth
        r = adapter.dispatch("workspace.list", {"dest": "work", "rel": "../../"})
        self.assertEqual(r["error"]["code"], "path_invalid")
        r = adapter.dispatch("workspace.list", {"dest": "work", "depth": 99})
        self.assertEqual(r["error"]["code"], "invalid_argument")
        r = adapter.dispatch("workspace.list", {"dest": "nope"})
        self.assertEqual(r["error"]["code"], "invalid_argument")

    # 2. workspace.save
    def test_workspace_save_writes_and_limits(self):
        r = adapter.dispatch("workspace.save",
                             {"rel": "notes/new.txt", "content": "你好 save", "dest": "work"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["data"]["rel"], "notes/new.txt")
        self.assertEqual(r["data"]["size"], len("你好 save".encode("utf-8")))
        self.assertNotIn("path", r["data"])
        self.assertNotIn(str(self.base), json.dumps(r, ensure_ascii=False))
        p = ws.WORK_BASE / "notes" / "new.txt"
        self.assertTrue(p.is_file())
        self.assertEqual(p.read_text(encoding="utf-8"), "你好 save")
        # 再次 read 可读
        rr = adapter.dispatch("workspace.read", {"rel": "notes/new.txt", "dest": "work"})
        self.assertTrue(rr["ok"])
        self.assertEqual(rr["data"]["content"], "你好 save")

        # 超长内容拒绝（200000 字节上限）
        too_long = "a" * (adapter.MAX_SAVE_BYTES + 1)
        r2 = adapter.dispatch("workspace.save", {"rel": "too.txt", "content": too_long, "dest": "work"})
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["error"]["code"], "too_large")
        self.assertFalse((ws.WORK_BASE / "too.txt").exists())

        # 类型错误 / 越界路径 / 非法 dest
        r3 = adapter.dispatch("workspace.save", {"rel": "x.txt", "content": 123, "dest": "work"})
        self.assertEqual(r3["error"]["code"], "invalid_argument")
        r4 = adapter.dispatch("workspace.save", {"rel": "../evil.txt", "content": "x", "dest": "work"})
        self.assertEqual(r4["error"]["code"], "path_invalid")
        self.assertFalse((self.base / "evil.txt").exists())
        r5 = adapter.dispatch("workspace.save", {"rel": "x.txt", "content": "x", "dest": "preview"})
        self.assertEqual(r5["error"]["code"], "invalid_argument")

        # 审批前预检 validate
        v = adapter.validate("workspace.save", {"rel": "ok.txt", "content": "hi", "dest": "work"})
        self.assertIsNone(v)
        v2 = adapter.validate("workspace.save", {"rel": "ok.txt", "content": too_long, "dest": "work"})
        self.assertEqual(v2["code"], "too_large")
        v3 = adapter.validate("workspace.save", {"rel": "../x", "content": "hi", "dest": "work"})
        self.assertEqual(v3["code"], "path_invalid")
        self.assertIsNone(adapter.validate("system.recover", {}))

    # 3. preview_html / combine / pack
    def test_preview_combine_pack(self):
        r = adapter.dispatch("workspace.preview_html",
                             {"content": "<h1>hi</h1>", "dest": "work"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["data"]["entry"], "index.html")
        self.assertNotIn("/", r["data"]["previewDir"])
        self.assertTrue((ws.PREVIEW / r["data"]["previewDir"] / "index.html").is_file())
        self.assertNotIn(str(self.base), json.dumps(r, ensure_ascii=False))

        r2 = adapter.dispatch("workspace.preview_html", {"rel": "page.html", "dest": "work"})
        self.assertTrue(r2["ok"], r2)
        self.assertEqual((ws.PREVIEW / r2["data"]["previewDir"] / "index.html").read_text(encoding="utf-8"),
                         "<h1>PAGE</h1>")

        r3 = adapter.dispatch("workspace.preview_html", {"dest": "work"})
        self.assertEqual(r3["error"]["code"], "invalid_argument")
        r4 = adapter.dispatch("workspace.preview_html", {"rel": "../x.html", "dest": "work"})
        self.assertEqual(r4["error"]["code"], "path_invalid")

        r5 = adapter.dispatch("workspace.combine",
                              {"zipRel": "demo.zip", "htmlRel": "page.html", "dest": "work"})
        self.assertTrue(r5["ok"], r5)
        out_dir = ws.PREVIEW / r5["data"]["previewDir"]
        self.assertTrue((out_dir / "index.html").is_file())
        self.assertTrue((out_dir / "src" / "app.js").is_file())
        self.assertEqual((out_dir / "index.html").read_text(encoding="utf-8"), "<h1>PAGE</h1>")
        self.assertNotIn(str(self.base), json.dumps(r5, ensure_ascii=False))

        r6 = adapter.dispatch("workspace.combine",
                              {"zipRel": "../outside.zip", "htmlRel": "page.html", "dest": "work"})
        self.assertEqual(r6["error"]["code"], "path_invalid")
        r7 = adapter.dispatch("workspace.combine",
                              {"zipRel": "demo.zip", "htmlRel": "../page.html", "dest": "work"})
        self.assertEqual(r7["error"]["code"], "path_invalid")

        r8 = adapter.dispatch("workspace.pack", {"name": "out"})
        self.assertTrue(r8["ok"], r8)
        self.assertEqual(r8["data"]["rel"], "out.zip")
        self.assertNotIn("path", r8["data"])
        z = ws.WORK_BASE / "out.zip"
        self.assertTrue(z.is_file())
        with zipfile.ZipFile(z) as zf:
            self.assertIn("hello.txt", zf.namelist())

        r9 = adapter.dispatch("workspace.pack", {"name": "../evil"})
        self.assertEqual(r9["error"]["code"], "path_invalid")

    # 4. plugin.invoke
    def test_plugin_invoke_only_green(self):
        red = _FakePluginManager(state="red")
        adapter.set_plugin_module(red)
        r = adapter.dispatch("plugin.invoke", {"pluginId": "demo", "tool": "build", "params": {}})
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"]["code"], "plugin_not_green")
        self.assertIn("green", r["error"]["message"])
        self.assertEqual(red.get_calls, ["demo"])
        self.assertEqual(red.invoke_calls, [])

        green = _FakePluginManager(state="green", result={
            "ok": True, "exitCode": 0, "stdout": "built ok token=abc123 secret=xyz",
            "stderr": "Traceback (most recent call last):\n  File \"/root/x.py\", line 1\nValueError: bad /root/secret",
            "result": {"out": "ok"}, "pluginId": "demo", "tool": "build",
        })
        adapter.set_plugin_module(green)
        with mock.patch.dict(os.environ, {"HUSK_LINREN_TOKEN": "tok-99"}, clear=False):
            r2 = adapter.dispatch("plugin.invoke",
                                  {"pluginId": "demo", "tool": "build", "params": {"a": 1}})
        self.assertTrue(r2["ok"], r2)
        self.assertEqual(green.invoke_calls[0][0], "demo")
        self.assertEqual(green.invoke_calls[0][1], "build")
        self.assertEqual(green.invoke_calls[0][2], {"a": 1})
        self.assertEqual(green.invoke_calls[0][3], "tok-99")
        self.assertEqual(green.invoke_calls[0][4], adapter.DEFAULT_PLUGIN_TIMEOUT)
        d = r2["data"]
        self.assertEqual(d["exitCode"], 0)
        self.assertIn("built ok", d["stdout"])
        self.assertNotIn("abc123", d["stdout"])
        self.assertIn("token=***", d["stdout"])
        # 不回堆栈、脱敏
        self.assertNotIn("Traceback", d["stderr"])
        self.assertNotIn("/root/", d["stderr"])
        self.assertEqual(d["result"], {"out": "ok"})

        # 非 green 覆盖调用即使插件带 auto 也不放行
        auto_red = _FakePluginManager(state="red")
        adapter.set_plugin_module(auto_red)
        r3 = adapter.dispatch("plugin.invoke", {"pluginId": "demo", "tool": "t", "params": {}})
        self.assertEqual(r3["error"]["code"], "plugin_not_green")

        # 插件不存在
        adapter.set_plugin_module(green)
        r4 = adapter.dispatch("plugin.invoke", {"pluginId": "missing", "tool": "t", "params": {}})
        self.assertEqual(r4["error"]["code"], "not_found")

        # 参数校验
        r5 = adapter.dispatch("plugin.invoke", {"pluginId": "demo", "tool": "t", "params": "x"})
        self.assertEqual(r5["error"]["code"], "invalid_argument")
        r6 = adapter.dispatch("plugin.invoke", {"pluginId": "demo", "tool": "t",
                                                "params": {"big": "x" * 9000}})
        self.assertEqual(r6["error"]["code"], "too_large")
        r7 = adapter.dispatch("plugin.invoke", {"pluginId": "demo", "tool": "t", "params": {},
                                                "timeout": 999})
        self.assertEqual(r7["error"]["code"], "invalid_argument")
        r8 = adapter.dispatch("plugin.invoke", {"pluginId": "../evil", "tool": "t", "params": {}})
        self.assertEqual(r8["error"]["code"], "invalid_argument")

        # 插件自身失败返回精简错误
        failing = _FakePluginManager(state="green", result={
            "ok": False, "error": "tool failed", "errorClass": "tool_failed", "exitCode": 2,
            "stderr": "Traceback (most recent call last):\n  line\nRuntimeError: boom",
        })
        adapter.set_plugin_module(failing)
        r9 = adapter.dispatch("plugin.invoke", {"pluginId": "demo", "tool": "t", "params": {}})
        self.assertFalse(r9["ok"])
        self.assertEqual(r9["error"]["code"], "tool_failed")
        self.assertEqual(r9["data"]["exitCode"], 2)
        self.assertNotIn("Traceback", r9["data"].get("stderr", ""))
        self.assertNotIn("Traceback", r9["error"]["message"])

    # 5. runtime.status / system.recover
    def test_runtime_status(self):
        payload = {
            "ok": True, "backend": "husk-guest", "version": "1.0.33",
            "device": {"model": "Husk", "kernel": "Linux"}, "runtime": {"version": "1.0.33"},
            "security": {"tokenRequired": True, "devMode": False, "originCheck": True,
                         "confirmOnDanger": True, "maxCommands": 200, "maxOutput": 65536,
                         "errorClasses": ["success", "x"] * 20},
            "protocol": {"server": "x" * 500},
            "timeoutPolicy": {"default": 120, "min": 5, "max": 86400},
            "checkpointPolicy": {"default": 30},
            "execRoot": "/root",
        }
        r = adapter.dispatch("runtime.status", {}, {"status_fn": lambda: payload})
        self.assertTrue(r["ok"], r)
        d = r["data"]
        self.assertEqual(d["backend"], "husk-guest")
        self.assertEqual(d["version"], "1.0.33")
        self.assertTrue(d["security"]["tokenRequired"])
        self.assertNotIn("errorClasses", d["security"])
        self.assertNotIn("protocol", d)
        self.assertNotIn("execRoot", d)

        r2 = adapter.dispatch("runtime.status", {})
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["error"]["code"], "unavailable")

    def test_system_recover(self):
        ok_out = ({"ok": True, "steps": [
            {"command": "dpkg --audit", "exitCode": 0, "stdout": "clean", "stderr": ""},
        ], "diagnosis": {"verdict": "ok", "dpkgAudit": ""}}, 200)
        calls = []

        def recover():
            calls.append(1)
            return ok_out

        r = adapter.dispatch("system.recover", {}, {"recover_fn": recover})
        self.assertTrue(r["ok"], r)
        self.assertEqual(len(calls), 1)
        self.assertEqual(r["data"]["steps"][0]["command"], "dpkg --audit")

        locked = ({"ok": False, "error": "锁仍被进程占用，先确认进程再恢复", "diagnosis": {
            "verdict": "locked", "dpkgAudit": "x"}}, 409)
        r2 = adapter.dispatch("system.recover", {}, {"recover_fn": lambda: locked})
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["error"]["code"], "apt_locked")
        self.assertIn("锁", r2["error"]["message"])

        r3 = adapter.dispatch("system.recover", {})
        self.assertEqual(r3["error"]["code"], "unavailable")

    # 6. search / github
    def test_search_dual_channel(self):
        captured = {}

        def fake_search(query, limit):
            captured["args"] = (query, limit)
            return {"ok": True, "provider": "duckduckgo", "dualChannel": True, "results": [
                {"title": "T1", "snippet": "S" * 1000, "url": "https://a.example/1", "extra": "full"},
                {"title": "T2", "snippet": "short", "url": "https://a.example/2"},
                {"title": "T3", "snippet": "s", "url": "https://a.example/3"},
            ]}

        with mock.patch.object(ws, "web_search", side_effect=fake_search):
            r = adapter.dispatch("search", {"query": "  hello  ", "limit": 2})
        self.assertTrue(r["ok"], r)
        self.assertEqual(captured["args"], ("hello", 2))
        d = r["data"]
        self.assertEqual(d["provider"], "duckduckgo")
        self.assertTrue(d["dualChannel"])
        self.assertEqual(len(d["results"]), 2)
        # 只留标题+摘要+链接，摘要截断
        self.assertEqual(set(d["results"][0].keys()), {"title", "snippet", "url"})
        self.assertLessEqual(len(d["results"][0]["snippet"]), 303)
        self.assertNotIn("extra", d["results"][0])

        with mock.patch.object(ws, "web_search",
                               return_value={"ok": False, "error": "双通道均失败: x", "errorClass": "search_fail"}):
            r2 = adapter.dispatch("search", {"query": "x"})
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["error"]["code"], "search_fail")

        self.assertEqual(adapter.dispatch("search", {"query": ""})["error"]["code"], "invalid_argument")
        self.assertEqual(adapter.dispatch("search", {"query": "x", "limit": 99})["error"]["code"],
                         "invalid_argument")

    def test_github_fetch(self):
        seen = {}

        def fake_fetch(url):
            seen["url"] = url
            return {"ok": True, "url": url, "size": 30000, "content": "A" * 30000, "dualChannel": True}

        with mock.patch.object(ws, "github_fetch", side_effect=fake_fetch):
            r = adapter.dispatch("github", {"url": "https://raw.githubusercontent.com/u/r/main/a.py"})
        self.assertTrue(r["ok"], r)
        self.assertEqual(seen["url"], "https://raw.githubusercontent.com/u/r/main/a.py")
        self.assertEqual(len(r["data"]["content"]), adapter.MAX_GITHUB_CHARS)
        self.assertTrue(r["data"]["truncated"])
        self.assertTrue(r["data"]["dualChannel"])

        for bad in ("https://evil.example/x", "file:///etc/passwd", "ftp://github.com/a", "", "x" * 3000):
            rr = adapter.dispatch("github", {"url": bad})
            self.assertFalse(rr["ok"], bad)
            self.assertEqual(rr["error"]["code"], "invalid_argument", bad)

        with mock.patch.object(ws, "github_fetch",
                               return_value={"ok": False, "error": "GitHub 双通道失败: x",
                                             "errorClass": "github_fail"}):
            r2 = adapter.dispatch("github", {"url": "https://github.com/u/r/blob/main/a.py"})
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["error"]["code"], "github_fail")

    def test_unknown_tool_and_bad_args(self):
        r = adapter.dispatch("nope.tool", {})
        self.assertFalse(r["ok"])
        self.assertEqual(r["error"]["code"], "unknown_tool")
        r2 = adapter.dispatch("workspace.read", "not-json")
        self.assertFalse(r2["ok"])
        self.assertEqual(r2["error"]["code"], "invalid_argument")
        r3 = adapter.dispatch("workspace.list", None)
        self.assertTrue(r3["ok"])


class AiChatStructuredLoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        self.home = self.base / "home"
        self.home.mkdir(parents=True)
        _setup_ws(self.base)
        adapter.set_workspace_module(ws)
        adapter.set_plugin_module(None)
        (self.base / "work" / "notes.txt").unlink(missing_ok=True)
        self.cfg = _DummyConfig(self.home)
        self.exec_calls = []
        self.exec_fn = self._exec
        self.recover_calls = []
        self.prep_patch = mock.patch.object(ai_chat, "_prepared_for_task", side_effect=self._prep)
        self.cfg_patch = mock.patch("core.config.Config.load", return_value=self.cfg)
        self.prep_patch.start()
        self.cfg_patch.start()

    def tearDown(self):
        self.prep_patch.stop()
        self.cfg_patch.stop()
        adapter.set_workspace_module(None)
        adapter.set_plugin_module(None)
        self.tmp.cleanup()

    def _prep(self, config, task):
        return True, _prepared(task.get("userInput") or "hi"), None

    def _exec(self, cmd, timeout, task_id, session_id):
        self.exec_calls.append((cmd, timeout, task_id, session_id))
        return {"ok": True, "exitCode": 0, "stdout": "", "stderr": "", "durationMs": 1}

    def _recover(self):
        self.recover_calls.append(1)
        return ({"ok": True, "steps": [
            {"command": "dpkg --audit", "exitCode": 0, "stdout": "ok", "stderr": ""}],
            "diagnosis": {"verdict": "ok", "dpkgAudit": ""}}, 200)

    def _body(self, task_id="ai_struct"):
        return {
            "model": "test-model", "taskId": task_id,
            "linren": {"kind": "main", "task_id": "default", "session_id": "default", "user_input": "处理工作区"},
        }

    def _run_chat(self, body, upstream, handler=None, tool_context=None, classify="L0"):
        handler = handler or FakeHandler({"Authorization": "Bearer key", "X-Linren-Session": "default"})
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_chat(
                handler, body, base="http://upstream.invalid/v1",
                exec_fn=self.exec_fn, classify_fn=lambda c: classify,
                tool_context=tool_context or {"recover_fn": self._recover},
            )
        return handler

    def _approve(self, body, upstream, tool_context=None):
        handler = FakeHandler({"Authorization": "Bearer key", "X-Linren-Session": "default"})
        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_approve(
                handler, body, base="http://upstream.invalid/v1",
                exec_fn=self.exec_fn, classify_fn=lambda c: "L0",
                tool_context=tool_context or {"recover_fn": self._recover},
            )
        return handler

    @staticmethod
    def _final_upstream(text="完成了。"):
        def upstream(base, api_key, payload, on_text=None, timeout=150):
            if on_text:
                on_text(text)
            return {"content": text, "tool_calls": [], "usage": {}}
        return upstream

    # ---------- 工具声明 ----------
    def test_tools_declared_and_no_shell_in_structured_args(self):
        payloads = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            payloads.append(payload)
            return {"content": "好", "tool_calls": [], "usage": {}}

        self._run_chat(self._body("ai_tools"), upstream)
        tools = payloads[0]["tools"]
        names = [t["function"]["name"] for t in tools]
        self.assertIn("exec", names)
        # DeepSeek 官方 API 要求 tools[].function.name 匹配 ^[a-zA-Z0-9_-]+$：
        # 下发上游的工具名必须是下划线线名，内部带点号的规范名在响应里还原。
        for n in names:
            self.assertRegex(n, r"^[A-Za-z0-9_-]+$")
        wire = ai_chat._sanitize_tool_name
        expected = ({"exec", "ask_user", "plan_confirm", "terminal_task", "workspace.inspect"}
                    | set(adapter.TOOL_NAMES))
        self.assertTrue({wire(n) for n in expected}.issubset(set(names)), set(names))
        self.assertIn("workspace_save", names)
        self.assertNotIn("workspace.save", names)
        self.assertEqual(set(names), {wire(t["function"]["name"]) for t in ai_chat.TOOLS})
        for t in tools:
            fn = t["function"]
            self.assertEqual(t["type"], "function")
            self.assertEqual(fn["parameters"]["type"], "object")
            self.assertTrue(fn["description"])
            if fn["name"] == "exec":
                props = set((fn["parameters"].get("properties") or {}).keys())
                self.assertTrue({"cmd", "script"}.issubset(props), props)
            elif fn["name"] == "terminal_task":
                props = set((fn["parameters"].get("properties") or {}).keys())
                self.assertIn("commands", props)
            else:
                props = set((fn["parameters"].get("properties") or {}).keys())
                for shell_key in ("cmd", "command", "shell", "script"):
                    self.assertNotIn(shell_key, props, fn["name"])
        by_name = {t["function"]["name"]: t["function"]["parameters"] for t in tools}
        self.assertEqual(set(by_name["workspace_save"]["required"]), {"rel", "content", "dest"})
        self.assertEqual(set(by_name["workspace_read"]["required"]), {"rel", "dest"})
        self.assertEqual(set(by_name["plugin_invoke"]["required"]), {"pluginId", "tool", "params"})
        self.assertEqual(by_name["search"]["required"], ["query"])
        self.assertEqual(by_name["github"]["required"], ["url"])
        self.assertEqual(by_name["system_recover"]["required"], [])
        self.assertIn("workspace.save", prompts.SYSTEM_PROMPT)

    # ---------- workspace.list / read 工具循环 ----------
    def test_workspace_list_and_read_loop(self):
        payloads = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            payloads.append(payload)
            n = len(payloads)
            if n == 1:
                return {"content": "", "tool_calls": [tool_call("c1", "workspace.list", {"dest": "work"})],
                        "usage": {}}
            if n == 2:
                return {"content": "", "tool_calls": [
                    tool_call("c2", "workspace.read", {"rel": "hello.txt", "dest": "work"})], "usage": {}}
            if n == 3:
                return {"content": "", "tool_calls": [
                    tool_call("c3", "workspace.read", {"rel": "big.txt", "dest": "work"})], "usage": {}}
            if on_text:
                on_text("读完了。")
            return {"content": "读完了。", "tool_calls": [], "usage": {}}

        handler = self._run_chat(self._body("ai_ws"), upstream)
        evs = sse_events(handler)
        self.assertEqual(evs[-1]["type"], "done")
        self.assertEqual(evs[-1]["state"], "DONE")
        self.assertEqual(self.exec_calls, [])
        starts = [e for e in evs if e["type"] == "cmd_log" and e.get("phase") == "start"]
        self.assertEqual([e["tool"] for e in starts],
                         ["workspace.list", "workspace.read", "workspace.read"])
        self.assertTrue(all(e["risk"] == "L0" for e in starts))

        tool_msgs = [m for m in payloads[2]["messages"] if m.get("role") == "tool"]
        list_result = json.loads(tool_msgs[0]["content"])
        self.assertTrue(list_result["ok"])
        self.assertIn("hello.txt", {f["name"] for f in list_result["data"]["files"]})
        read_result = json.loads(tool_msgs[1]["content"])
        self.assertEqual(read_result["data"]["content"], "hello world")

        # 大结果回灌截断到 MAX_TOOL_RESULT_CHARS
        tool_msgs4 = [m for m in payloads[3]["messages"] if m.get("role") == "tool"]
        big_msg = tool_msgs4[-1]["content"]
        self.assertLessEqual(len(big_msg), ai_chat.MAX_TOOL_RESULT_CHARS + 20)
        self.assertIn("[已截断]", big_msg)

        task = json.loads((self.home / "ai_tasks" / "ai_ws.json").read_text(encoding="utf-8"))
        self.assertEqual(task["step"], 3)
        self.assertEqual(task["logs"][0]["tool"], "workspace.list")
        audit_lines = (self.home / "logs" / "ai_exec_audit.jsonl").read_text(encoding="utf-8").strip().splitlines()
        audit = [json.loads(x) for x in audit_lines]
        self.assertEqual(audit[0]["tool"], "workspace.list")
        self.assertEqual(audit[0]["risk"], "L0")
        self.assertEqual(audit[0]["source"], "ai")
        self.assertTrue(audit[0]["ok"])

    # ---------- workspace.save 审批 ----------
    def _start_save_waiting(self, task_id="ai_save_wait", content="hello save", rel="notes.txt"):
        def upstream(base, api_key, payload, on_text=None, timeout=150):
            return {"content": "", "tool_calls": [
                tool_call("tc_save", "workspace.save",
                          {"rel": rel, "content": content, "dest": "work"})], "usage": {}}

        handler = self._run_chat(self._body(task_id), upstream)
        evs = sse_events(handler)
        return handler, evs

    def test_workspace_save_approval_allow_writes_once_idempotent(self):
        handler, evs = self._start_save_waiting("ai_save_a")
        ap = [e for e in evs if e["type"] == "approval"][0]
        self.assertEqual(ap["toolName"], "workspace.save")
        self.assertFalse(ap["allowEdit"])
        self.assertEqual(ap["state"], "WAITING_INPUT")
        self.assertIn("workspace.save", ap["cmd"])
        self.assertTrue(ap["argsHash"])
        # 事件里不携带 content 全文
        self.assertNotIn("hello save", json.dumps(ap, ensure_ascii=False))
        self.assertIn("<10 字节内容>", json.dumps(ap, ensure_ascii=False))
        self.assertEqual(evs[-1]["type"], "done")
        self.assertEqual(evs[-1]["state"], "WAITING_INPUT")
        self.assertEqual(self.exec_calls, [])
        target = self.base / "work" / "notes.txt"
        self.assertFalse(target.exists(), "挂起审批时不能落盘")

        task = json.loads((self.home / "ai_tasks" / "ai_save_a.json").read_text(encoding="utf-8"))
        self.assertEqual(task["state"], "WAITING_INPUT")
        rec = task["pendingApproval"]
        self.assertEqual(rec["toolName"], "workspace.save")
        self.assertEqual(rec["args"]["content"], "hello save")
        self.assertEqual(rec["args"]["rel"], "notes.txt")
        self.assertEqual(task["approvals"][ap["approvalId"]]["status"], "pending")

        # 对外任务视图不返回 content 全文
        hv = FakeHandler()
        ai_chat.handle_task_status(hv, "ai_save_a")
        view = hv.json_calls[-1][0]["task"]
        self.assertEqual(view["pendingApproval"]["toolName"], "workspace.save")
        self.assertEqual(view["pendingApproval"]["args"]["content"], "<10 字节内容>")
        self.assertFalse(view["pendingApproval"]["allowEdit"])
        self.assertEqual(view["approvals"][0]["toolName"], "workspace.save")
        self.assertNotIn("hello save", json.dumps(view, ensure_ascii=False))

        # 结构化工具拒绝 edit（带 cmd 也 400）
        h_edit = FakeHandler({"Authorization": "Bearer key"})
        ai_chat.handle_approve(h_edit, {"taskId": "ai_save_a", "approvalId": ap["approvalId"],
                                        "decision": "edit", "cmd": "rm -rf /",
                                        "argsHash": ap["argsHash"]}, base="http://x",
                               exec_fn=self.exec_fn, classify_fn=lambda c: "L0")
        self.assertEqual(h_edit.json_calls[-1][1], 400)
        self.assertFalse(target.exists())

        # allow → 落盘；不经过 exec 通道
        seen = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            seen.append(payload)
            if on_text:
                on_text("已写入 notes.txt。")
            return {"content": "已写入 notes.txt。", "tool_calls": [], "usage": {}}

        body = {"taskId": "ai_save_a", "approvalId": ap["approvalId"],
                "decision": "allow", "argsHash": ap["argsHash"]}
        h_allow = self._approve(body, upstream)
        evs2 = sse_events(h_allow)
        self.assertEqual(evs2[-1]["type"], "done")
        self.assertEqual(evs2[-1]["state"], "DONE")
        self.assertEqual(evs2[-1]["text"], "已写入 notes.txt。")
        ends = [e for e in evs2 if e["type"] == "cmd_log" and e.get("phase") == "end"]
        self.assertTrue(ends and ends[0]["ok"])
        self.assertEqual(self.exec_calls, [], "结构化工具审批回放不得走 exec")
        self.assertTrue(target.is_file())
        self.assertEqual(target.read_text(encoding="utf-8"), "hello save")

        # 回灌给模型的 tool 消息是统一结构 ok=true
        tool_msgs = [m for m in seen[0]["messages"] if m.get("role") == "tool"]
        last = json.loads(tool_msgs[-1]["content"])
        self.assertTrue(last["ok"])
        self.assertEqual(last["data"]["rel"], "notes.txt")

        task2 = json.loads((self.home / "ai_tasks" / "ai_save_a.json").read_text(encoding="utf-8"))
        rec2 = task2["approvals"][ap["approvalId"]]
        self.assertEqual(rec2["status"], "executed")
        self.assertEqual(rec2["decision"], "allow")
        self.assertTrue(rec2["ok"])
        self.assertIsNone(task2["pendingApproval"])

        # 审计不把 content 全文写进 args
        audit_lines = (self.home / "logs" / "ai_exec_audit.jsonl").read_text(encoding="utf-8").strip().splitlines()
        save_audit = [json.loads(x) for x in audit_lines if '"workspace.save"' in x]
        self.assertTrue(save_audit)
        self.assertEqual(save_audit[-1]["tool"], "workspace.save")
        self.assertEqual(save_audit[-1]["args"]["content"], "<10 字节内容>")
        self.assertNotIn("hello save", json.dumps(save_audit[-1], ensure_ascii=False))

        # 幂等：重复 allow 不再写（改掉文件内容后确认没有被覆盖）
        target.write_text("changed by user", encoding="utf-8")
        h_again = self._approve(body, self._final_upstream("ok"))
        evs3 = sse_events(h_again)
        self.assertTrue(any(e.get("idempotent") for e in evs3))
        self.assertEqual(target.read_text(encoding="utf-8"), "changed by user")

    def test_workspace_save_reject_does_not_write(self):
        _, evs = self._start_save_waiting("ai_save_r", content="should not write", rel="reject.txt")
        ap = [e for e in evs if e["type"] == "approval"][0]
        seen = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            seen.append(payload)
            if on_text:
                on_text("已取消写入。")
            return {"content": "已取消写入。", "tool_calls": [], "usage": {}}

        h = self._approve({"taskId": "ai_save_r", "approvalId": ap["approvalId"],
                           "decision": "reject", "argsHash": ap["argsHash"]}, upstream)
        evs2 = sse_events(h)
        self.assertEqual(evs2[-1]["state"], "DONE")
        self.assertFalse((self.base / "work" / "reject.txt").exists(), "reject 不得落盘")
        tool_msgs = [m for m in seen[0]["messages"] if m.get("role") == "tool"]
        self.assertTrue(any("用户拒绝" in m["content"] for m in tool_msgs))
        task = json.loads((self.home / "ai_tasks" / "ai_save_r.json").read_text(encoding="utf-8"))
        self.assertEqual(task["approvals"][ap["approvalId"]]["status"], "rejected")
        self.assertIsNone(task["pendingApproval"])

    def test_workspace_save_invalid_args_do_not_create_approval(self):
        # 超长 content：参数预检直接回结构化错误，不弹审批
        too_long = "b" * (adapter.MAX_SAVE_BYTES + 1)
        payloads = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            payloads.append(payload)
            if len(payloads) == 1:
                return {"content": "", "tool_calls": [
                    tool_call("tc_big", "workspace.save",
                              {"rel": "bigsave.txt", "content": too_long, "dest": "work"})], "usage": {}}
            return {"content": "内容太长了。", "tool_calls": [], "usage": {}}

        handler = self._run_chat(self._body("ai_save_big"), upstream)
        evs = sse_events(handler)
        self.assertEqual([e for e in evs if e["type"] == "approval"], [])
        self.assertEqual(evs[-1]["state"], "DONE")
        self.assertFalse((self.base / "work" / "bigsave.txt").exists())
        tool_msgs = [m for m in payloads[1]["messages"] if m.get("role") == "tool"]
        self.assertTrue(tool_msgs[-1].get("is_error"))
        self.assertIn("too_large", tool_msgs[-1]["content"])
        task = json.loads((self.home / "ai_tasks" / "ai_save_big.json").read_text(encoding="utf-8"))
        self.assertIsNone(task["pendingApproval"])

        # 越界路径：不弹审批
        payloads2 = []

        def upstream2(base, api_key, payload, on_text=None, timeout=150):
            payloads2.append(payload)
            if len(payloads2) == 1:
                return {"content": "", "tool_calls": [
                    tool_call("tc_esc", "workspace.save",
                              {"rel": "../escape.txt", "content": "x", "dest": "work"})], "usage": {}}
            return {"content": "路径不合法。", "tool_calls": [], "usage": {}}

        h2 = self._run_chat(self._body("ai_save_esc"), upstream2)
        evs2 = sse_events(h2)
        self.assertEqual([e for e in evs2 if e["type"] == "approval"], [])
        self.assertFalse((self.base / "escape.txt").exists())
        tool_msgs2 = [m for m in payloads2[1]["messages"] if m.get("role") == "tool"]
        self.assertIn("path_invalid", tool_msgs2[-1]["content"])

    # ---------- system.recover 审批 ----------
    def test_system_recover_requires_approval(self):
        def upstream(base, api_key, payload, on_text=None, timeout=150):
            return {"content": "", "tool_calls": [tool_call("tc_rec", "system.recover", {})],
                    "usage": {}}

        handler = self._run_chat(self._body("ai_rec"), upstream)
        evs = sse_events(handler)
        ap = [e for e in evs if e["type"] == "approval"][0]
        self.assertEqual(ap["toolName"], "system.recover")
        self.assertFalse(ap["allowEdit"])
        self.assertEqual(evs[-1]["state"], "WAITING_INPUT")
        self.assertEqual(self.recover_calls, [], "挂起审批时不能执行恢复序列")

        # allow → 执行恢复序列并回灌结果
        seen = []

        def up2(base, api_key, payload, on_text=None, timeout=150):
            seen.append(payload)
            return {"content": "修复完成。", "tool_calls": [], "usage": {}}

        h2 = self._approve({"taskId": "ai_rec", "approvalId": ap["approvalId"],
                            "decision": "allow", "argsHash": ap["argsHash"]}, up2)
        evs2 = sse_events(h2)
        self.assertEqual(evs2[-1]["state"], "DONE")
        self.assertEqual(len(self.recover_calls), 1)
        tool_msgs = [m for m in seen[0]["messages"] if m.get("role") == "tool"]
        parsed = json.loads(tool_msgs[-1]["content"])
        self.assertTrue(parsed["ok"])
        self.assertEqual(parsed["data"]["steps"][0]["command"], "dpkg --audit")

        # 另起任务走 reject：不执行
        handler3 = self._run_chat(self._body("ai_rec_r"), upstream)
        ap3 = [e for e in sse_events(handler3) if e["type"] == "approval"][0]
        h3 = self._approve({"taskId": "ai_rec_r", "approvalId": ap3["approvalId"],
                            "decision": "reject", "argsHash": ap3["argsHash"]},
                           self._final_upstream("好的不修了。"))
        self.assertEqual(sse_events(h3)[-1]["state"], "DONE")
        self.assertEqual(len(self.recover_calls), 1, "reject 不得执行恢复序列")

    # ---------- plugin.invoke 非 green ----------
    def test_plugin_invoke_non_green_returns_structured_error(self):
        mgr = _FakePluginManager(state="red")
        adapter.set_plugin_module(mgr)
        payloads = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            payloads.append(payload)
            if len(payloads) == 1:
                return {"content": "", "tool_calls": [
                    tool_call("tc_plug", "plugin.invoke",
                              {"pluginId": "demo", "tool": "build", "params": {"x": 1}})], "usage": {}}
            return {"content": "插件还没启用。", "tool_calls": [], "usage": {}}

        handler = self._run_chat(self._body("ai_plug"), upstream)
        evs = sse_events(handler)
        self.assertEqual([e for e in evs if e["type"] == "approval"], [])
        self.assertEqual(evs[-1]["state"], "DONE")
        self.assertEqual(mgr.invoke_calls, [])
        tool_msgs = [m for m in payloads[1]["messages"] if m.get("role") == "tool"]
        parsed = json.loads(tool_msgs[-1]["content"])
        self.assertFalse(parsed["ok"])
        self.assertEqual(parsed["error"]["code"], "plugin_not_green")
        self.assertTrue(tool_msgs[-1].get("is_error"))

    # ---------- 步数上限 / 未知工具 / 非法 JSON ----------
    def test_structured_step_limit_and_bad_args(self):
        payloads = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            payloads.append(payload)
            return {"content": "", "tool_calls": [
                tool_call("c%d" % len(payloads), "workspace.list", {"dest": "work"})], "usage": {}}

        with mock.patch.object(ai_chat, "MAX_TOOL_STEPS", 2):
            handler = self._run_chat(self._body("ai_steps"), upstream)
        # 达到步数上限后继续返回 tool_call 也不会再执行；轮次上限内由 _finish 非 DONE 状态收束
        evs = sse_events(handler)
        self.assertIn(evs[-1]["state"], ("FAILED", "DONE"))
        task = json.loads((self.home / "ai_tasks" / "ai_steps.json").read_text(encoding="utf-8"))
        self.assertEqual(task["step"], 2)
        tool_msgs = [m for m in payloads[-1]["messages"] if m.get("role") == "tool"]
        saved_msgs = task.get("toolMessages") or []
        self.assertTrue(any("步数超过上限" in m.get("content", "") for m in tool_msgs + saved_msgs))

        # 未知工具 + 非法 JSON 参数：回结构化错误，不中断
        payloads2 = []

        def upstream2(base, api_key, payload, on_text=None, timeout=150):
            payloads2.append(payload)
            if len(payloads2) == 1:
                return {"content": "", "tool_calls": [
                    tool_call("u1", "workspace.remove", {"rel": "x"}),
                    {"id": "u2", "type": "function",
                     "function": {"name": "workspace.read", "arguments": "{bad json"}},
                ], "usage": {}}
            return {"content": "好的。", "tool_calls": [], "usage": {}}

        h2 = self._run_chat(self._body("ai_unknown"), upstream2)
        evs2 = sse_events(h2)
        self.assertEqual(evs2[-1]["state"], "DONE")
        tmsgs = [m for m in payloads2[1]["messages"] if m.get("role") == "tool"]
        self.assertTrue(any("未知工具" in m["content"] for m in tmsgs))
        self.assertTrue(any("JSON" in m["content"] for m in tmsgs))
        task2 = json.loads((self.home / "ai_tasks" / "ai_unknown.json").read_text(encoding="utf-8"))
        self.assertEqual(task2["step"], 0)


class PromptAndCatalogTests(unittest.TestCase):
    def test_prompts_aligned_with_tools(self):
        sp = prompts.SYSTEM_PROMPT
        for name in ("exec",) + adapter.TOOL_NAMES:
            self.assertIn(name, sp, name)
        self.assertNotIn("subTask", sp)
        self.assertNotIn("副模型", sp)
        self.assertNotIn("不可：直接连 GitHub 或联网搜索", sp)
        self.assertIn("search", sp)
        self.assertIn("github", sp)
        self.assertIn("workspace.save", sp)
        self.assertIn("审批", sp)
        cap = prompts.CAPABILITY_TABLE
        for name in ("exec",) + adapter.TOOL_NAMES:
            self.assertIn(name, cap, name)
        self.assertNotIn("主模型不联网搜索", cap)
        self.assertNotIn("副模型", cap)

    def test_ai_tool_catalog_contains_new_tools(self):
        catalog = ws.ai_tool_catalog()
        self.assertTrue(catalog["ok"])
        ids = {t["id"] for t in catalog["tools"]}
        self.assertEqual(ids, {"exec"} | set(adapter.TOOL_NAMES))
        self.assertNotIn("workspace.import", ids)
        self.assertNotIn("mcp", ids)
        for t in catalog["tools"]:
            self.assertIn("desc", t)
        joined = json.dumps(catalog, ensure_ascii=False)
        self.assertIn("exec", joined)
        self.assertIn("workspace.save", joined)
        self.assertIn("system.recover", joined)
        self.assertIn("search", joined)
        self.assertIn("github", joined)
        ctx = ws.context_snapshot()
        self.assertTrue(ctx["ok"])
        self.assertEqual({t["id"] for t in ctx["catalog"]["tools"]}, ids)

    def test_default_available_tools_and_context_builder(self):
        self.assertEqual(set(core_config.DEFAULT_AVAILABLE_TOOLS),
                         {"exec"} | set(adapter.TOOL_NAMES))
        # 环境表 tools 行包含新增工具名
        tmp = tempfile.TemporaryDirectory()
        try:
            from core.context.context_builder import ContextBuilder
            from core.tasks.task_store import TaskStore
            from core.tasks.workspace import TaskWorkspace
            from core.context.resource_index import ResourceIndex
            from core.context.resource_reader import ResourceReader
            from core.context.token_counter import TokenCounter
            from core.config import Config

            home = Path(tmp.name) / "home"
            home.mkdir(parents=True)
            cfg = Config(home=home, env={"LINREN_HOME": str(home)})
            builder = ContextBuilder(
                TaskStore(cfg), TaskWorkspace(cfg), ResourceReader(cfg, ResourceIndex(cfg)),
                TokenCounter(), cfg)
            store = TaskStore(cfg)
            store.create("工具测试", task_id="tt")
            good, built, err = builder.build("tt", "看看")
            self.assertTrue(good, err)
            sys_text = built["messages"][0]["content"]
            self.assertTrue(sys_text.startswith(prompts.SYSTEM_PROMPT))
            self.assertIn(prompts.CAPABILITY_TABLE, sys_text)
            self.assertIn("workspace.save", sys_text)
            self.assertIn("search", sys_text)
            self.assertIn("github", sys_text)
            self.assertNotIn("subTask", sys_text)
        finally:
            tmp.cleanup()

    def test_deploy_manifest_and_adapter_purity(self):
        assets = (ROOT / "app/src/main/java/com/linren/terminal/LinuxAssets.kt").read_text(encoding="utf-8")
        self.assertIn('"core/tools/workspace_adapter.py"', assets)
        first_boot = (ROOT / "app/src/main/assets/linren/guest/first-boot.sh").read_text(encoding="utf-8")
        self.assertIn("core/tools/workspace_adapter.py", first_boot)
        src = (AGENT_DIR / "core/tools/workspace_adapter.py").read_text(encoding="utf-8")
        for banned in ("subprocess", "os.system", "shell=True", "eval(", "exec("):
            self.assertNotIn(banned, src, banned)
        agent = (AGENT_DIR / "linren-agent.py").read_text(encoding="utf-8")
        self.assertIn('"status_fn": status_payload, "recover_fn": apt_recover', agent)
        chat_src = (AGENT_DIR / "linren_ai_chat.py").read_text(encoding="utf-8")
        self.assertIn("from core.tools import workspace_adapter", chat_src)
        self.assertIn('"tools": WIRE_TOOLS', chat_src)
        self.assertNotIn('"tools": [EXEC_TOOL]', chat_src)


if __name__ == "__main__":
    unittest.main()
