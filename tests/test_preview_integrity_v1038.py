"""v1.0.38 导入 HTML 预览白屏根因回归测试。

真机症状：用户从工作区导入一个「完整可用」的 HTML，点预览/运行 → 整页白屏。

根因（三条，同一条链路上）：
  1) 预览准备 prepare_html_preview 调 read_text(rel) 没传 maxBytes，默认 200000 字节上限，
     把 >200KB 的完整页面截断后再写成 index.html。截断点若落在 <style>/<script> 内，
     解析器会把后面整段当样式/脚本文本吞掉，<body> 根本不会解析 → 白屏；
  2) 只复制了入口那一份 HTML，入口所在目录的 css/js/图片/子目录资源没有带进预览目录，
     页面引用的相对资源全部 404 → 白屏；
  3) 工作区文件页「预览/运行」先无条件把编辑器里读到的 200KB 截断文本 save 回原文件，
     直接把用户导入的 HTML 覆盖成残片（且截断在半截 UTF-8 字符时还带 U+FFFD）。

本轮修复并锁定：
  * prepare_html_preview 按原始字节读写入口（不截断、不重编码），并整树复制入口所在目录资源；
  * GBK/GB2312 页面按 <meta charset> 嗅探并输出对应 Content-Type；缺失资源进 missingAssets
    （写入报告、工具结果与原生预览页顶部提示），不再静默白屏；
  * 工作区文件页截断只读、绝不写回原文件，预览/运行不再无条件保存；
  * 原生预览补 onReceivedHttpError 提示、白屏检测修掉 evaluate 表达式语法错误并收敛自愈次数。
"""
import importlib.util
import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AGENT_DIR = ROOT / "app/src/main/assets/linren/agent"
if str(AGENT_DIR) not in sys.path:
    sys.path.insert(0, str(AGENT_DIR))


def _load(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


ws = _load("linren_workspace_integrity_test", AGENT_DIR / "linren_workspace.py")
from core.tools import workspace_adapter as adapter  # noqa: E402


class _FakeHandler:
    def __init__(self, command="GET"):
        self.status = 0
        self.headers = {}
        self.wfile = io.BytesIO()
        self.command = command
        self.json_calls = []

    def send_response(self, code):
        self.status = code

    def send_header(self, k, v):
        self.headers[k] = v

    def end_headers(self):
        pass

    def _json(self, obj, code=200):
        self.json_calls.append((obj, code))
        self.status = code

    def _cors(self):
        pass


class _Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.base = Path(self.tmp.name)
        ws.WORK_BASE = self.base / "work"
        ws.INBOX_BASE = self.base / "inbox"
        ws.PREVIEW_BASE = self.base / "preview"
        ws.WORK, ws.INBOX, ws.PREVIEW = ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE
        for d in (ws.WORK_BASE, ws.INBOX_BASE, ws.PREVIEW_BASE):
            d.mkdir(parents=True, exist_ok=True)
        ws._BOUND_SID = "default"
        adapter.set_workspace_module(ws)

    def tearDown(self):
        adapter.set_workspace_module(None)
        self.tmp.cleanup()


def _big_html(pad_blocks=130):
    pad = "/* " + ("x" * 1800) + " */\n"
    return (
        "<!DOCTYPE html><html><head><meta charset='utf-8'><style>\n"
        + "\n".join(pad for _ in range(pad_blocks))
        + "\n</style></head><body><h1>完整页面</h1>"
          "<script>document.body && document.body.setAttribute('data-ok','1')</script></body></html>"
    )


class BigHtmlIntegrityTests(_Base):
    def test_large_html_is_not_truncated_at_200kb(self):
        html = _big_html()
        raw = html.encode("utf-8")
        self.assertGreater(len(raw), 200000)
        (ws.WORK / "full.html").write_bytes(raw)
        r = ws.prepare_html_preview("", "full.html", "work")
        self.assertTrue(r["ok"], r)
        out = Path(r["previewDir"]) / "index.html"
        data = out.read_bytes()
        self.assertEqual(len(data), len(raw), "预览入口被截断")
        self.assertEqual(data, raw)
        self.assertIn(b"</body></html>", data)
        self.assertFalse(r.get("truncated"))

    def test_large_html_through_preview_route_serves_whole_document(self):
        raw = _big_html().encode("utf-8")
        (ws.WORK / "big.html").write_bytes(raw)
        r = ws.prepare_html_preview("", "big.html", "work")
        h = _FakeHandler()
        dir_name = Path(r["previewDir"]).name
        ws.PREVIEW_BASE = ws.PREVIEW  # 模拟 WebView 请求不带会话
        ws.serve_preview_file(h, dir_name, "index.html")
        self.assertEqual(h.status, 200)
        self.assertEqual(h.wfile.getvalue(), raw)

    def test_sibling_assets_are_copied_into_preview_dir(self):
        proj = ws.WORK / "site"
        (proj / "assets" / "js").mkdir(parents=True)
        (proj / "assets" / "css").mkdir(parents=True)
        (proj / "assets" / "js" / "app.js").write_text("window.__APP=1", encoding="utf-8")
        (proj / "assets" / "css" / "main.css").write_text("body{color:#111}", encoding="utf-8")
        (proj / "img").mkdir()
        (proj / "img" / "logo.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"0" * 32)
        (proj / "index.html").write_text(
            "<!doctype html><html><head><link rel='stylesheet' href='assets/css/main.css'></head>"
            "<body><img src='img/logo.png'><script src='assets/js/app.js'></script></body></html>",
            encoding="utf-8")
        (ws.WORK / "unrelated.zip").write_bytes(b"PK\x03\x04" + b"0" * 100)

        r = ws.prepare_html_preview("", "site/index.html", "work")
        self.assertTrue(r["ok"], r)
        out = Path(r["previewDir"])
        self.assertTrue((out / "assets/js/app.js").is_file())
        self.assertTrue((out / "assets/css/main.css").is_file())
        self.assertTrue((out / "img/logo.png").is_file())
        self.assertEqual(r["missingAssets"], [])
        self.assertGreaterEqual(r["assetsCopied"], 3)

    def test_entry_renamed_from_other_name(self):
        proj = ws.WORK / "demo"
        proj.mkdir()
        (proj / "main.html").write_text("<html><body>MAIN-SCREEN</body></html>", encoding="utf-8")
        # 同目录另有一个旧 index.html：不能被它覆盖成入口
        (proj / "index.html").write_text("<html><body>OLD-INDEX</body></html>", encoding="utf-8")
        r = ws.prepare_html_preview("", "demo/main.html", "work")
        self.assertTrue(r["ok"], r)
        body = (Path(r["previewDir"]) / "index.html").read_text(encoding="utf-8")
        self.assertIn("MAIN-SCREEN", body)
        self.assertNotIn("OLD-INDEX", body)

    def test_missing_assets_reported_not_silent(self):
        (ws.WORK / "broken.html").write_text(
            "<html><head><link rel='stylesheet' href='css/app.css'></head>"
            "<body><script src='js/app.js'></script></body></html>", encoding="utf-8")
        r = ws.prepare_html_preview("", "broken.html", "work")
        self.assertTrue(r["ok"])
        missing = r["missingAssets"]
        self.assertTrue(any("css/app.css" in m for m in missing), missing)
        self.assertTrue(any("js/app.js" in m for m in missing), missing)
        self.assertIn("缺少", r["message"])
        # 工具结果同样透出，AI 能据此修复
        tool = adapter.dispatch("workspace.preview_html", {"rel": "broken.html", "dest": "work"},
                                {"session_id": "default"})
        self.assertTrue(tool["ok"], tool)
        self.assertTrue(tool["data"]["missingAssets"])

    def test_navigation_links_are_not_treated_as_missing_assets(self):
        (ws.WORK / "nav.html").write_text(
            "<html><body><a href='other.html'>other</a><a href='#top'>top</a>"
            "<a href='https://example.com/x.js'>ext</a></body></html>", encoding="utf-8")
        r = ws.prepare_html_preview("", "nav.html", "work")
        self.assertEqual(r["missingAssets"], [])


class EncodingAndReportTests(_Base):
    def test_gbk_page_kept_and_served_with_gb_charset(self):
        html = "<!doctype html><html><head><meta charset='gbk'></head><body><h1>你好，世界</h1></body></html>"
        raw = html.encode("gbk")
        (ws.WORK / "gbk.html").write_bytes(raw)
        r = ws.prepare_html_preview("", "gbk.html", "work")
        self.assertTrue(r["ok"], r)
        self.assertEqual(r["charset"], "gb18030")
        out = Path(r["previewDir"])
        self.assertEqual((out / "index.html").read_bytes(), raw)

        h = _FakeHandler()
        ws.PREVIEW_BASE = ws.PREVIEW
        ws.serve_preview_file(h, out.name, "index.html")
        self.assertEqual(h.status, 200)
        self.assertIn("charset=gb18030", h.headers["Content-Type"])
        # 直接输出原字节，不重新编码、不乱码
        self.assertEqual(h.wfile.getvalue(), raw)

        # preview-file 直链会注入 <base>，必须按 gb18030 往返，中文仍完好
        h2 = _FakeHandler()
        ws.serve_preview_file(h2, out.name, "index.html", inject_base=True)
        body = h2.wfile.getvalue().decode("gb18030")
        self.assertIn("你好，世界", body)
        self.assertIn("<base href=", body)

    def test_report_and_tool_expose_missing_assets(self):
        (ws.WORK / "m.html").write_text("<html><body><script src='gone.js'></script></body></html>",
                                         encoding="utf-8")
        r = ws.prepare_html_preview("", "m.html", "work")
        d = Path(r["previewDir"]).name
        ws.record_preview_test(d, [{"type": "lifecycle", "message": "页面加载完成"}])
        rep = ws.preview_test_report(d, "default")
        self.assertTrue(rep["ok"])
        self.assertTrue(any("gone.js" in x for x in rep["missingAssets"]), rep.get("missingAssets"))
        tool = adapter.dispatch("workspace.preview_report", {"dir": d}, {"session_id": "default"})
        self.assertTrue(tool["ok"])
        self.assertTrue(any("gone.js" in x for x in tool["data"]["missingAssets"]))

    def test_unique_preview_dirs_within_same_second(self):
        (ws.WORK / "a.html").write_text("<html><body>a</body></html>", encoding="utf-8")
        r1 = ws.prepare_html_preview("", "a.html", "work")
        r2 = ws.prepare_html_preview("", "a.html", "work")
        self.assertNotEqual(r1["previewDir"], r2["previewDir"])

    def test_zip_gbk_entry_names_restored(self):
        import struct
        zpath = ws.WORK / "gbk.zip"
        # 手工构造一个不带 UTF-8 flag、文件名为 GBK 的 zip 条目（Windows 压缩包典型形态）
        name = ("images/背景.png").encode("gbk")
        data = b"\x89PNG\r\n\x1a\nDATA"
        local = struct.pack("<IHHHHHIIIHH", 0x04034b50, 20, 0, 0, 0, 0, 0,
                            len(data), len(data), len(name), 0) + name + data
        central = struct.pack("<IHHHHHHIIIHHHHHII", 0x02014b50, 20, 20, 0, 0, 0, 0, 0,
                              len(data), len(data), len(name), 0, 0, 0, 0, 0, 0) + name
        eocd = struct.pack("<IHHHHIIH", 0x06054b50, 0, 0, 1, 1, len(central), len(local), 0)
        zpath.write_bytes(local + central + eocd)
        (ws.WORK / "page.html").write_text(
            "<html><body><img src='images/背景.png'></body></html>", encoding="utf-8")
        res = ws.combine_zip_html("gbk.zip", "page.html", "work")
        self.assertTrue(res["ok"], res)
        out = Path(res["previewDir"])
        self.assertTrue((out / "images" / "背景.png").is_file(), list(out.rglob("*")))
        self.assertEqual(res["missingAssets"], [])


class WorkspaceReadTests(_Base):
    def test_read_reports_truncated_and_keeps_utf8_boundary(self):
        # 200000 字节处正好切在一个 3 字节中文字符中间
        prefix = "<html><body>" + ("a" * 199980) + "中文结尾"
        raw = prefix.encode("utf-8")
        self.assertGreater(len(raw), 200000)
        (ws.WORK / "cut.html").write_bytes(raw)
        r = ws.read_text("cut.html", "work", 200000)
        self.assertTrue(r["ok"])
        self.assertTrue(r["truncated"])
        self.assertEqual(r["totalSize"], len(raw))
        self.assertFalse(r["content"].endswith("\ufffd"))

    def test_small_file_not_truncated(self):
        (ws.WORK / "s.html").write_text("<html><body>hi</body></html>", encoding="utf-8")
        r = ws.read_text("s.html", "work", 200000)
        self.assertFalse(r["truncated"])
        self.assertIn("hi", r["content"])


class NativeIntegrityStaticTests(unittest.TestCase):
    def _read(self, rel):
        return (ROOT / rel).read_text(encoding="utf-8")

    def test_workspace_editor_never_writes_truncated_content(self):
        src = self._read("app/src/main/java/com/linren/terminal/LinrenWorkspace.kt")
        self.assertIn("fileTruncated", src)
        self.assertIn("fileDirty", src)
        self.assertIn("private suspend fun saveIfDirty()", src)
        self.assertIn("if (!saveIfDirty()) return@launch", src)
        self.assertIn("enabled = !truncated", src)
        # 截断只读时保存被拒绝
        self.assertIn("文件超过读取上限", src)
        # runFile 的 HTML 分支不得再无条件 POST save 截断内容
        start = src.index("fun runFile()")
        seg = src[start:start + 2600]
        self.assertNotIn('put("content", fileContent)', seg)

    def test_preview_handles_missing_assets_warning(self):
        home = self._read("app/src/main/java/com/linren/terminal/LinrenHome.kt")
        self.assertIn('optJSONArray("missingAssets")', home)
        self.assertIn("warnings = warns", home)
        prev = self._read("app/src/main/java/com/linren/terminal/LinrenPreview.kt")
        self.assertIn("val warnings: List<String> = emptyList()", prev)
        self.assertIn("target.warnings.isNotEmpty()", prev)

    def test_preview_reports_http_errors_and_fixes_audit_js(self):
        import re
        src = self._read("app/src/main/java/com/linren/terminal/LinrenPreview.kt")
        self.assertIn("override fun onReceivedHttpError(", src)
        self.assertIn("MIXED_CONTENT_ALWAYS_ALLOW", src)
        self.assertIn("if (auditState[0] >= 2) return", src)
        # 空白检测里的 evaluateJavascript 表达式必须括号配平
        # （旧版多一个右括号 → JS 语法错误，回调永不执行，blank-screen 永远报不上来）
        start = src.index("fun auditRendered(")
        seg = src[start:start + 4200]
        m = re.search(r'web\.evaluateJavascript\(\s*"((?:[^"\\]|\\.)*)"', seg, re.S)
        self.assertIsNotNone(m, "未找到 DOM 文本探测表达式")
        lit = m.group(1).replace("\\\\", "\\").replace('\\"', '"')
        depth, low, in_s, esc = 0, 0, False, False
        opens = closes = 0
        for ch in lit:
            if esc:
                esc = False
                continue
            if ch == "\\":
                esc = True
                continue
            if ch == "'":
                in_s = not in_s
                continue
            if in_s:
                continue
            if ch == "(":
                opens += 1
            elif ch == ")":
                closes += 1
        self.assertEqual(opens, closes, "DOM 探测 JS 括号不配平: %s" % lit)
        self.assertEqual(len(lit) - len(lit.rstrip()), 0)
        self.assertTrue(lit.startswith("(function()"))


if __name__ == "__main__":
    unittest.main()
