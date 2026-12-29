# -*- coding: utf-8 -*-
"""v1.0.36 省 Token 收尾 + 内置 APK 组装插件工具链修复回归。

1) 大工具参数省略时保留关键字段与短预览（模型知道写过哪个文件，不必重跑）；
2) 用量拆分明细：prompt / cached / miss / completion / reasoning 落样本与 roundStats；
3) 输出封顶 max_tokens（默认 8192），finish_reason=length 自动翻倍放宽；
4) 兼容层不认 max_tokens 时 400 自动去掉重试；流式解析 finish_reason；
5) 内置插件 linren_apk_builder 1.0.33：工具链幂等安装、自动补齐、无 javac 用 ecj 签名。
"""
import importlib.util
import io
import json
import sys
import tempfile
import unittest
import urllib.error
import zipfile
from pathlib import Path
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
AGENT_DIR = ROOT / "app/src/main/assets/linren/agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ai_chat = _load("linren_ai_chat_v1047", AGENT_DIR / "linren_ai_chat.py")

from core.config import Config  # noqa: E402
from core.context import cache_stats  # noqa: E402
from core.context import prompts  # noqa: E402
from core.provider import openai_compat  # noqa: E402


class CompactArgTests(unittest.TestCase):
    def test_compact_keeps_small_fields_and_preview(self):
        raw = json.dumps({"rel": "pages/index.html", "dest": "work",
                          "content": "<html>" + "x" * 5000}, ensure_ascii=False)
        out = json.loads(ai_chat._compact_arg_json(raw, max_chars=700))
        self.assertTrue(out["_omitted"])
        self.assertEqual(out["rel"], "pages/index.html")
        self.assertEqual(out["dest"], "work")
        self.assertEqual(out["_size"], len(raw))
        self.assertIn("content", out["_preview"])
        self.assertLessEqual(len(out["_preview"]["content"]), 164)

    def test_small_args_untouched_and_non_json_still_compacted(self):
        self.assertIsNone(ai_chat._compact_arg_json('{"rel":"a"}', max_chars=700))
        out = json.loads(ai_chat._compact_arg_json("not-json-" + "z" * 900, max_chars=700))
        self.assertTrue(out["_omitted"])
        self.assertIn("_raw", out["_preview"])


class UsageAccountingTests(unittest.TestCase):
    def test_extract_usage_reads_completion_and_reasoning(self):
        u = cache_stats.extract_usage({"usage": {
            "prompt_tokens": 1000, "completion_tokens": 40,
            "completion_tokens_details": {"reasoning_tokens": 25},
            "prompt_cache_hit_tokens": 900, "prompt_cache_miss_tokens": 100}})
        self.assertEqual(u["completion_tokens"], 40)
        self.assertEqual(u["reasoning_tokens"], 25)
        self.assertEqual(u["prompt_cache_miss_tokens"], 100)

    def test_cache_stats_records_breakdown_and_totals(self):
        tmp = tempfile.TemporaryDirectory()
        try:
            home = Path(tmp.name) / "home"
            home.mkdir(parents=True)
            cfg = Config(home=home, env={"LINREN_HOME": str(home)})
            sample = cache_stats.record_response(
                cfg, trace_id="t", task_id="tk", kind="main",
                static_prefix_hash="h", static_tokens=1800, token_estimate=5000,
                usage={"prompt_tokens": 5000, "completion_tokens": 30,
                       "completion_tokens_details": {"reasoning_tokens": 12},
                       "prompt_cache_hit_tokens": 4200, "prompt_cache_miss_tokens": 800})
            self.assertEqual(sample["miss_tokens"], 800)
            self.assertEqual(sample["completion_tokens"], 30)
            self.assertEqual(sample["reasoning_tokens"], 12)
            self.assertEqual(sample["estimated_saving_tokens"], int(round(4200 * 0.97)))
            good, stats, err = cache_stats.get_cache_stats(cfg)
            self.assertTrue(good, err)
            self.assertEqual(stats["miss_tokens"], 800)
            self.assertEqual(stats["completion_tokens"], 30)
            self.assertEqual(stats["reasoning_tokens"], 12)
        finally:
            tmp.cleanup()


class FakeHandler:
    def __init__(self, sid="default"):
        self.headers = {"Authorization": "Bearer key", "X-Linren-Session": sid}
        self.wfile = io.BytesIO()
        self.json_calls = []

    def _authorized(self, body=None):
        return True

    def _cors(self):
        pass

    def _json(self, obj, code=200):
        self.json_calls.append((obj, code))

    def send_response(self, code):
        pass

    def send_header(self, k, v):
        pass

    def end_headers(self):
        pass


class OutputCapLoopTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.home = Path(self.tmp.name) / "home"
        self.home.mkdir(parents=True)
        self.cfg = mock.Mock()
        self.cfg.home = self.home
        self.cfg.tasks_dir = self.home / "tasks"
        self._patches = [
            mock.patch("core.config.Config.load", return_value=self.cfg),
            mock.patch.object(ai_chat, "_prepared_for_task", side_effect=self._prep),
        ]
        for p in self._patches:
            p.start()

    def tearDown(self):
        for p in self._patches:
            p.stop()
        self.tmp.cleanup()

    def _prep(self, config, task):
        return True, {
            "messages": [
                {"role": "system", "content": prompts.SYSTEM_PROMPT + "\n\n" + prompts.ENV_TABLE},
                {"role": "user", "content": "跑起来"},
            ],
            "task_id": "default", "kind": "main", "user_input": "跑起来",
            "trace_id": "trace-cap", "token_estimate": 20,
            "cache": {"static_prefix_hash": "abc", "token_hits": 0},
        }, None

    def test_payload_has_max_tokens_and_length_relaxes_and_round_stats_usage(self):
        payloads = []

        def upstream(base, api_key, payload, on_text=None, timeout=150):
            payloads.append(json.loads(json.dumps(payload, ensure_ascii=False)))
            if len(payloads) == 1:
                return {"content": "", "finish_reason": "length",
                        "tool_calls": [{"id": "c1", "type": "function",
                                        "function": {"name": "exec",
                                                     "arguments": json.dumps({"cmd": "echo 1"})}}],
                        "usage": {"prompt_tokens": 1000, "completion_tokens": 50,
                                  "completion_tokens_details": {"reasoning_tokens": 20},
                                  "prompt_cache_hit_tokens": 900, "prompt_cache_miss_tokens": 100}}
            return {"content": "完成", "finish_reason": "stop", "tool_calls": [],
                    "usage": {"prompt_tokens": 1200, "completion_tokens": 8,
                              "prompt_cache_hit_tokens": 1100, "prompt_cache_miss_tokens": 100}}

        def exec_fn(cmd, timeout, task_id, session_id):
            return {"ok": True, "exitCode": 0, "stdout": "out\n", "stderr": "", "durationMs": 1}

        with mock.patch.object(ai_chat, "stream_chat", side_effect=upstream):
            ai_chat.handle_chat(
                FakeHandler(),
                {"model": "deepseek-chat", "taskId": "ai_cap_loop",
                 "linren": {"kind": "main", "task_id": "default",
                            "session_id": "default", "user_input": "跑起来"}},
                base="https://api.deepseek.com/v1", exec_fn=exec_fn,
                classify_fn=lambda c: "L0", tool_context={})

        self.assertEqual(len(payloads), 2)
        self.assertEqual(payloads[0]["max_tokens"], ai_chat.DEFAULT_MAX_OUTPUT_TOKENS)
        # 第一轮 finish_reason=length：下一轮自动翻倍放宽（不反复截断）
        self.assertEqual(payloads[1]["max_tokens"], min(ai_chat.MAX_OUTPUT_TOKENS_CAP,
                                                        ai_chat.DEFAULT_MAX_OUTPUT_TOKENS * 2))
        saved = self.home / "ai_tasks" / "ai_cap_loop.json"
        self.assertTrue(saved.is_file(), "任务存档应落盘")
        task = json.loads(saved.read_text(encoding="utf-8"))
        r0 = task["roundStats"][0]
        self.assertEqual(r0.get("promptTokens"), 1000)
        self.assertEqual(r0.get("cachedTokens"), 900)
        self.assertEqual(r0.get("missTokens"), 100)
        self.assertEqual(r0.get("completionTokens"), 50)
        self.assertEqual(r0.get("reasoningTokens"), 20)
        self.assertEqual(r0.get("finishReason"), "length")
        self.assertEqual(task.get("lengthTruncatedRounds"), 1)


class _SSE:
    def __init__(self, lines):
        self.headers = {"Content-Type": "text/event-stream"}
        self._lines = [x.encode("utf-8") for x in lines]

    def __iter__(self):
        return iter(self._lines)

    def close(self):
        pass


class CompatFinishAndCapTests(unittest.TestCase):
    def test_max_tokens_400_fallback_and_finish_reason_captured(self):
        sent = []

        def fake_urlopen(req, timeout=None):
            body = json.loads(req.data.decode("utf-8"))
            sent.append(body)
            if "max_tokens" in body:
                raise urllib.error.HTTPError(
                    req.get_full_url(), 400, "Bad Request",
                    {"Content-Type": "application/json"},
                    io.BytesIO(json.dumps(
                        {"error": {"message": "Invalid parameter: max_tokens not supported"}}).encode()))
            return _SSE([
                'data: {"choices":[{"delta":{"content":"好"},"finish_reason":null}]}\n\n',
                'data: {"choices":[{"delta":{},"finish_reason":"stop"}]}\n\n',
                'data: [DONE]\n\n',
            ])

        with mock.patch.object(openai_compat.urllib.request, "urlopen", side_effect=fake_urlopen):
            out = openai_compat.stream_chat(
                "http://upstream.invalid/v1", "k",
                {"model": "m", "stream": True, "max_tokens": 8192,
                 "messages": [{"role": "user", "content": "hi"}]})
        self.assertEqual(out["content"], "好")
        self.assertEqual(out["finish_reason"], "stop")
        self.assertEqual(len(sent), 2)
        self.assertIn("max_tokens", sent[0])
        self.assertNotIn("max_tokens", sent[1])


class BundledPluginToolchainTests(unittest.TestCase):
    def _zip(self):
        zips = sorted((AGENT_DIR / "bundled-plugins").glob("linren_apk_builder-*.zip"))
        self.assertEqual(len(zips), 1)
        self.assertTrue(zips[0].name.endswith("1.0.34.zip"), zips[0].name)
        return zips[0]

    def _read(self, name):
        with zipfile.ZipFile(self._zip()) as z:
            return z.read(name).decode("utf-8")

    def test_plugin_archive_is_clean_and_versioned(self):
        with zipfile.ZipFile(self._zip()) as z:
            names = z.namelist()
        self.assertIn("linren-plugin.json", names)
        self.assertIn("extensions/apk_builder/toolchain/toolchain_setup.sh", names)
        self.assertFalse(any("__pycache__" in n or n.endswith(".pyc") for n in names))
        meta = json.loads(self._read("linren-plugin.json"))
        self.assertEqual(meta["version"], "1.0.34")

    def test_toolchain_setup_installs_all_components_once(self):
        sh = self._read("extensions/apk_builder/toolchain/toolchain_setup.sh")
        for pkg in ("openjdk-17-jre-headless", "aapt", "android-sdk-platform-23",
                    "zipalign", "apksigner"):
            self.assertIn(pkg, sh)
        # 幂等：dpkg -s 检测已装则跳过 apt
        self.assertIn("dpkg -s", sh)
        self.assertIn("不重复安装", sh)
        self.assertIn("ln -sfn", sh)
        # 正确仓库地址（旧 Maven Central 的 r8/apksig 地址 404 导致每次重装失败）
        self.assertIn("https://dl.google.com/dl/android/maven2/com/android/tools/r8/", sh)
        self.assertIn("https://dl.google.com/dl/android/maven2/com/android/tools/build/apksig/", sh)
        self.assertNotIn("repo1.maven.org/maven2/com/android/tools", sh)
        self.assertIn("/usr/lib/android-sdk/platforms/android-23/android.jar", sh)
        self.assertIn("apksig.jar", sh)

    def test_builder_auto_ensures_toolchain_and_webview_api23(self):
        builder = self._read("extensions/apk_builder/builder.py")
        self.assertIn("def ensure_toolchain", builder)
        self.assertIn("ensure_toolchain(self.tool_root)", builder)
        tpl = self._read("extensions/apk_builder/templates/WebActivity.java")
        self.assertNotIn("WebResourceRequest", tpl)
        self.assertIn("shouldInterceptRequest(WebView v, String url)", tpl)
        self.assertIn("shouldOverrideUrlLoading(WebView v, String url)", tpl)
        apksig = self._read("extensions/apk_builder/signer/apksig_sign.py")
        self.assertIn("-jar", apksig)
        self.assertIn("ecj", apksig)
        probe_src = self._read("extensions/apk_builder/toolchain_probe.py")
        self.assertIn("/usr/lib/android-sdk/build-tools/debian", probe_src)
        self.assertIn("/usr/lib/android-sdk/platforms/android-23/android.jar", probe_src)


if __name__ == "__main__":
    unittest.main()
