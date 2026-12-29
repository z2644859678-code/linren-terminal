package com.linren.terminal

import android.os.Build
import androidx.compose.foundation.BorderStroke
import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.PaddingValues
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.heightIn
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.lazy.LazyColumn
import androidx.compose.foundation.lazy.items
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.material3.Surface
import androidx.compose.material3.Text
import androidx.compose.runtime.Composable
import androidx.compose.runtime.LaunchedEffect
import androidx.compose.runtime.getValue
import androidx.compose.runtime.mutableStateOf
import androidx.compose.runtime.remember
import androidx.compose.runtime.setValue
import androidx.compose.ui.Alignment
import androidx.compose.ui.Modifier
import androidx.compose.ui.draw.clip
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.CancellationException
import kotlinx.coroutines.delay
import kotlinx.coroutines.launch
import org.json.JSONArray
import org.json.JSONObject

/** 工作区归属选择请求：kind=import 把选中的文件导入目标会话；kind=move 把 path 移到目标会话。 */
internal data class WsPick(
    val kind: String,
    val files: List<PendingAttachment> = emptyList(),
    val path: String = "",
    val paths: List<String> = emptyList(),
)

/** 工作区浏览器状态（全屏页，替代原 H5 工作区浮层与「设置 → 文件工作区」）。 */
internal class LinrenWorkspaceState(private val home: LinrenHomeState) {

    var open by mutableStateOf(false)
    var fromSettings by mutableStateOf(false)
    var dir by mutableStateOf("")
    var multi by mutableStateOf(false)
    var selected by mutableStateOf<Set<String>>(emptySet())

    var file by mutableStateOf<WorkspaceFile?>(null)
    var fileContent by mutableStateOf("")
    var fileSavedContent by mutableStateOf("")
    var fileTruncated by mutableStateOf(false)
    var fileDirty by mutableStateOf(false)
    var fileBinary by mutableStateOf(false)
    var fileSize by mutableStateOf(0L)
    var fileLoading by mutableStateOf(false)
    var fileError by mutableStateOf("")
    var busy by mutableStateOf("")

    fun open(fromSettings: Boolean = false) {
        this.fromSettings = fromSettings
        open = true
        dir = ""
        multi = false
        selected = emptySet()
        file = null
        fileError = ""
        home.refreshWorkspace()
    }

    fun close() {
        open = false
        file = null
        dir = ""
        multi = false
        selected = emptySet()
        if (fromSettings) {
            fromSettings = false
            home.reopenSettings()
        }
    }

    /** 系统返回键：从文件页回到目录浏览（不退出工作区）。 */
    fun backToBrowser() {
        file = null
        fileError = ""
    }

    /** 与 H5 文件工作区一致：当前目录的直接子项，目录优先。 */
    fun currentEntries(): List<WorkspaceFile> {
        val prefix = if (dir.isEmpty()) "" else "$dir/"
        return home.workspaceFiles.filter { f ->
            if (!f.path.startsWith(prefix)) return@filter false
            val rest = f.path.substring(prefix.length)
            rest.isNotEmpty() && !rest.contains('/')
        }.sortedWith(compareByDescending<WorkspaceFile> { it.isDir }.thenBy { it.path.lowercase() })
    }

    fun childCount(f: WorkspaceFile): Int {
        val prefix = f.path + "/"
        return home.workspaceFiles.count { x ->
            x.path.startsWith(prefix) && !x.path.substring(prefix.length).contains('/')
        }
    }

    fun enter(f: WorkspaceFile) {
        if (!f.isDir) return
        dir = f.path
        multi = false
        selected = emptySet()
    }

    fun up() {
        if (dir.isEmpty()) return
        dir = if (dir.contains('/')) dir.substringBeforeLast('/') else ""
        multi = false
        selected = emptySet()
    }

    fun openFile(f: WorkspaceFile) {
        if (f.isDir) return
        file = f
        fileContent = ""
        fileSavedContent = ""
        fileTruncated = false
        fileDirty = false
        fileBinary = false
        fileError = ""
        fileSize = f.size
        fileLoading = true
        home.scope.launch {
            try {
                val r = LinrenHttp.postJson(
                    home.buildCfg(), "/api/workspace/read",
                    JSONObject().apply {
                        put("rel", f.path)
                        put("dest", "work")
                        put("maxBytes", 200000)
                    }, 20_000
                )
                if (r.optBoolean("ok")) {
                    fileBinary = r.optBoolean("binary")
                    fileContent = r.optString("content")
                    fileSavedContent = fileContent
                    fileTruncated = r.optBoolean("truncated", false)
                    fileDirty = false
                    fileSize = r.optLong("size", f.size)
                    fileError = ""
                } else {
                    fileError = r.optString("error").ifBlank { "读取失败" }
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                fileError = e.message ?: "读取失败"
            } finally {
                fileLoading = false
            }
        }
    }

    /** 仅当编辑器里有改动时写回；截断只读的大文件绝不写回（否则会把原文件覆盖成 200KB 残片）。 */
    private suspend fun saveIfDirty(): Boolean {
        val f = file ?: return false
        if (fileTruncated) {
            if (fileDirty) home.toast("文件超过读取上限，当前为只读，未写入原文件")
            return false
        }
        if (!fileDirty) return true
        return try {
            val r = LinrenHttp.postJson(
                home.buildCfg(), "/api/workspace/save",
                JSONObject().apply {
                    put("rel", f.path)
                    put("content", fileContent)
                    put("dest", "work")
                }, 30_000
            )
            if (r.optBoolean("ok")) {
                fileSavedContent = fileContent
                fileDirty = false
                home.refreshWorkspace()
                true
            } else {
                home.toast("保存失败：" + r.optString("error").ifBlank { "未知" })
                false
            }
        } catch (e: CancellationException) {
            throw e
        } catch (e: Exception) {
            home.toast("保存失败：${e.message ?: "未知"}")
            false
        }
    }

    fun saveFile(onDone: (() -> Unit)? = null) {
        val f = file ?: return
        if (busy.isNotEmpty()) return
        if (fileTruncated) {
            home.toast("文件超过读取上限，仅支持查看与预览，不能整篇保存")
            return
        }
        if (!fileDirty) {
            home.toast("没有改动")
            return
        }
        busy = "save"
        home.scope.launch {
            try {
                if (saveIfDirty()) {
                    home.toast("已保存到工作区：${f.path}")
                    onDone?.invoke()
                }
            } finally {
                busy = ""
            }
        }
    }

    /** 保存当前内容后按扩展名选择运行器，并在命令输出面板展示结果。 */
    fun runFile() {
        val f = file ?: return
        if (busy.isNotEmpty()) return
        if (fileBinary) {
            home.toast("二进制文件不可运行")
            return
        }
        val name = f.path.substringAfterLast('/').lowercase()
        val isHtml = name.endsWith(".html") || name.endsWith(".htm") ||
            fileContent.contains("<html", ignoreCase = true)

        if (isHtml) {
            busy = "run"
            home.scope.launch {
                try {
                    // 只有编辑器里真的改了内容才写回；截断只读的大文件不写回，
                    // 直接让后端按原文件完整字节生成预览（runFile 曾无条件保存截断文本，覆盖坏原 HTML）
                    if (!saveIfDirty()) return@launch
                    home.openPreview(f.path, "work")
                } catch (e: CancellationException) {
                    throw e
                } catch (e: Exception) {
                    home.toast("预览失败：${e.message ?: "未知"}")
                } finally {
                    busy = ""
                }
            }
            return
        }

        val runner = when {
            name.endsWith(".py") -> "python3"
            name.endsWith(".sh") -> "bash"
            name.endsWith(".mjs") || name.endsWith(".js") -> "node"
            name.endsWith(".json") -> "json"
            else -> null
        }
        if (runner == null) {
            home.toast("该类型文件无可用运行器（支持 .py/.sh/.js/.json/.html）")
            return
        }
        busy = "run"
        home.scope.launch {
            try {
                if (!saveIfDirty()) return@launch
                val ctx = runCatching { LinrenHttp.getJson(home.buildCfg(), "/api/workspace/context") }.getOrNull()
                val fallbackDir = if (home.activeSid == "default") "/root/.linren/work"
                    else "/root/.linren/sessions/${home.activeSid}/work"
                val workDir = ctx?.optString("workDir")?.takeIf { it.isNotBlank() }?.trimEnd('/') ?: fallbackDir
                val abs = "$workDir/${f.path.trimStart('/')}"
                val cmd = if (runner == "json") "python3 -m json.tool ${shellQuote(abs)}" else "$runner ${shellQuote(abs)}"
                home.refreshWorkspace()
                open = false
                file = null
                home.goHomeForExec()
                home.cmdOpen = true
                home.execCommand(cmd)
                home.toast("已在命令输出中运行：${f.path}")
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                home.toast("运行失败：${e.message ?: "未知"}")
            } finally {
                busy = ""
            }
        }
    }

    fun delete(paths: List<String>, onDone: (() -> Unit)? = null) {
        val list = paths.filter { it.isNotBlank() }
        if (list.isEmpty() || busy.isNotEmpty()) return
        busy = "delete"
        home.scope.launch {
            try {
                val r = LinrenHttp.postJson(
                    home.buildCfg(), "/api/workspace/delete",
                    JSONObject().apply {
                        put("dest", "work")
                        put("paths", JSONArray(list))
                    }, 25_000
                )
                if (r.optBoolean("ok")) {
                    val cnt = r.optInt("count", list.size)
                    val failed = r.optJSONArray("failed")?.length() ?: 0
                    home.toast("已删除 $cnt 项" + if (failed > 0) "，$failed 项失败" else "")
                    selected = selected - list.toSet()
                    home.refreshWorkspace()
                    if (file != null && file?.path in list) file = null
                    onDone?.invoke()
                } else {
                    home.toast("删除失败：" + r.optString("error").ifBlank { "未知" })
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                home.toast("删除请求失败：${e.message ?: e}")
            } finally {
                busy = ""
            }
        }
    }

    fun packZip() {
        if (busy.isNotEmpty()) return
        busy = "pack"
        home.scope.launch {
            try {
                val r = LinrenHttp.postJson(home.buildCfg(), "/api/workspace/pack", JSONObject(), 60_000)
                if (r.optBoolean("ok")) {
                    home.toast("已打包：${r.optString("rel")}")
                    home.refreshWorkspace()
                } else {
                    home.toast(r.optString("error").ifBlank { "打包失败" })
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                home.toast("打包失败：${e.message ?: "未知"}")
            } finally {
                busy = ""
            }
        }
    }

    fun exportZip() {
        if (busy.isNotEmpty()) return
        busy = "export"
        home.host.exportWorkspaceZip(home.activeSid) { _, msg ->
            busy = ""
            home.toast(msg)
        }
    }

    fun exportFile(rel: String) {
        if (busy.isNotEmpty()) return
        busy = "export"
        home.host.exportFileToPhone(rel, home.activeSid) { _, msg ->
            busy = ""
            home.toast(msg)
        }
    }

    /** ZIP 预览：后端解压（自动展平单一顶层目录）并取 index.html/任一 HTML 生成预览页。 */
    fun previewZip(path: String) {
        if (busy.isNotEmpty()) return
        busy = "run"
        home.scope.launch {
            try {
                val cfg = home.buildCfg()
                val r = LinrenHttp.postJson(
                    cfg, "/api/workspace/combine",
                    JSONObject().apply {
                        put("zipRel", path)
                        put("htmlRel", "")
                        put("dest", "work")
                    }, 90_000,
                )
                if (r.optBoolean("ok")) {
                    open = false
                    file = null
                    home.showPreviewFromResult(cfg, r, path.substringAfterLast('/'))
                } else {
                    home.toast("预览失败：" + r.optString("error").ifBlank { "ZIP 内没有可预览的 HTML" })
                }
            } catch (e: CancellationException) {
                throw e
            } catch (e: Exception) {
                home.toast("预览失败：${e.message ?: "未知"}")
            } finally {
                busy = ""
            }
        }
    }

    fun insertIntoChat(path: String) {
        home.input = (if (home.input.isBlank()) "" else home.input + " ") + path
        fromSettings = false
        close()
        home.toast("已插入聊天输入框：$path")
    }
}

private fun shellQuote(s: String): String = "'" + s.replace("'", "'\\''") + "'"

internal fun isHtmlName(path: String): Boolean {
    val n = path.lowercase()
    return n.endsWith(".html") || n.endsWith(".htm")
}

internal fun isZipName(path: String): Boolean = path.lowercase().endsWith(".zip")

@Composable
internal fun WorkspacePage(state: LinrenHomeState) {
    val ws = state.ws
    Surface(Modifier.fillMaxSize(), color = PgBg) {
        val f = ws.file
        if (f != null) {
            WorkspaceFilePage(state, f)
        } else {
            WorkspaceBrowserPage(state)
        }
    }
}

@Composable
private fun WorkspaceBrowserPage(state: LinrenHomeState) {
    val ws = state.ws
    var delAllArmed by remember { mutableStateOf(false) }
    var rowArmed by remember { mutableStateOf<String?>(null) }
    LaunchedEffect(delAllArmed) {
        if (delAllArmed) {
            delay(3000)
            delAllArmed = false
        }
    }
    LaunchedEffect(rowArmed) {
        val k = rowArmed
        if (k != null) {
            delay(3000)
            if (rowArmed == k) rowArmed = null
        }
    }
    val entries = ws.currentEntries()

    Column(Modifier.fillMaxSize().background(PgBg)) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Box(
                Modifier.size(40.dp).clip(CircleShape).background(PgCard2)
                    .clickable { ws.close() },
                contentAlignment = Alignment.Center,
            ) { Text("←", color = PgText, fontSize = 17.sp) }
            Spacer(Modifier.weight(1f))
            Text("工作区", color = PgText, fontSize = 17.sp, fontWeight = FontWeight.SemiBold)
            Spacer(Modifier.weight(1f))
            Box(
                Modifier.size(40.dp).clip(CircleShape).background(PgCard2)
                    .clickable { state.refreshWorkspace() },
                contentAlignment = Alignment.Center,
            ) { Text("↻", color = PgText, fontSize = 17.sp) }
        }

        Row(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            val folderName = state.workspaceTitle(state.activeSid)
            Text(
                "会话文件夹：$folderName" + if (ws.dir.isNotBlank()) " / ${ws.dir}" else "",
                color = PgMute,
                fontSize = 10.5.sp,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(1f),
            )
            if (ws.dir.isNotBlank()) {
                MiniButton("↑ 上级") { ws.up() }
                Spacer(Modifier.width(6.dp))
            }
            if (ws.multi) {
                MiniButton("取消全选") { ws.selected = emptySet() }
            }
        }

        Row(
            modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState())
                .padding(horizontal = 16.dp, vertical = 8.dp),
            verticalAlignment = Alignment.CenterVertically,
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            MiniButton("导入文件") { state.host.pickFiles("workspace") }
            MiniButton("导出 ZIP") { ws.exportZip() }
            MiniButton("打包 ZIP") { ws.packZip() }
            MiniButton(if (ws.multi) "退出多选" else "多选") {
                ws.multi = !ws.multi
                if (!ws.multi) ws.selected = emptySet()
            }
            if (ws.multi) {
                val n = ws.selected.size
                MiniButton(
                    text = "移到会话 ($n)",
                ) {
                    if (n == 0) state.toast("请先勾选要移动的文件")
                    else state.askMoveToWorkspaceMany(ws.selected.toList())
                }
                MiniButton(
                    text = if (delAllArmed) "确认删除 $n 项？" else "删除所选 ($n)",
                ) {
                    if (n == 0) {
                        state.toast("请先勾选要删除的文件")
                    } else if (!delAllArmed) {
                        delAllArmed = true
                    } else {
                        delAllArmed = false
                        ws.delete(ws.selected.toList())
                    }
                }
            }
        }
        Box(Modifier.fillMaxWidth().height(1.dp).background(PgLine))

        if (ws.busy.isNotBlank()) {
            Row(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 6.dp),
                verticalAlignment = Alignment.CenterVertically,
                horizontalArrangement = Arrangement.spacedBy(6.dp),
            ) {
                Dot(PgBlue, 6)
                Text(
                    when (ws.busy) {
                        "save" -> "正在保存…"
                        "run" -> "正在准备运行…"
                        "delete" -> "正在删除…"
                        "pack" -> "正在打包…"
                        else -> "处理中…"
                    },
                    color = PgDim,
                    fontSize = 11.sp,
                )
            }
        }

        if (entries.isEmpty()) {
            Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text(
                    if (ws.dir.isBlank()) "（工作区暂无文件，可从「导入文件」或 + 菜单「导入到工作区」添加）" else "（空目录）",
                    color = PgMute,
                    fontSize = 11.5.sp,
                    modifier = Modifier.padding(horizontal = 24.dp),
                )
            }
        } else {
            LazyColumn(
                modifier = Modifier.fillMaxSize(),
                contentPadding = PaddingValues(horizontal = 14.dp, vertical = 8.dp),
                verticalArrangement = Arrangement.spacedBy(2.dp),
            ) {
                items(entries, key = { it.path }) { f ->
                    val checked = ws.selected.contains(f.path)
                    val name = f.path.substringAfterLast('/')
                    val sub = if (f.isDir) {
                        "目录 · ${ws.childCount(f)} 项"
                    } else {
                        "${fmtSize(f.size)} · ${fmtTime(f.mtime * 1000)}"
                    }
                    Row(
                        modifier = Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp))
                            .background(if (checked) Color(0xFF152033) else Color.Transparent)
                            .clickable {
                                when {
                                    ws.multi && f.isDir -> ws.selected = if (checked) ws.selected - f.path else ws.selected + f.path
                                    ws.multi -> ws.selected = if (checked) ws.selected - f.path else ws.selected + f.path
                                    f.isDir -> ws.enter(f)
                                    else -> ws.openFile(f)
                                }
                            }
                            .padding(start = 8.dp, end = 6.dp, top = 7.dp, bottom = 7.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        if (ws.multi) {
                            Box(
                                Modifier.size(18.dp).clip(RoundedCornerShape(5.dp))
                                    .background(if (checked) PgAccent else PgCard)
                                    .then(if (checked) Modifier else Modifier),
                                contentAlignment = Alignment.Center,
                            ) {
                                if (checked) Text("✓", color = Color.White, fontSize = 11.sp, fontWeight = FontWeight.Bold)
                            }
                        }
                        Text(if (f.isDir) "📁" else "📄", fontSize = 13.sp)
                        Column(Modifier.weight(1f)) {
                            Text(name, color = PgText, fontSize = 13.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                            Text(sub, color = PgMute, fontSize = 10.5.sp, maxLines = 1, overflow = TextOverflow.Ellipsis)
                        }
                        if (!ws.multi) {
                            Row(horizontalArrangement = Arrangement.spacedBy(4.dp)) {
                                if (!f.isDir) {
                                    if (isHtmlName(f.path)) {
                                        Box(
                                            Modifier.clip(RoundedCornerShape(999.dp)).background(PgAccent)
                                                .clickable { state.openPreview(f.path, "work") }
                                                .padding(horizontal = 8.dp, vertical = 4.dp),
                                        ) { Text("预览", color = Color.White, fontSize = 10.5.sp) }
                                    } else if (isZipName(f.path)) {
                                        Box(
                                            Modifier.clip(RoundedCornerShape(999.dp)).background(PgAccent)
                                                .clickable { ws.previewZip(f.path) }
                                                .padding(horizontal = 8.dp, vertical = 4.dp),
                                        ) { Text("解压预览", color = Color.White, fontSize = 10.5.sp) }
                                    }
                                    Box(
                                        Modifier.clip(RoundedCornerShape(999.dp)).background(PgCard2)
                                            .clickable { ws.insertIntoChat(f.path) }
                                            .padding(horizontal = 8.dp, vertical = 4.dp),
                                    ) { Text("插入", color = PgDim, fontSize = 10.5.sp) }
                                }
                                Box(
                                    Modifier.clip(RoundedCornerShape(999.dp)).background(PgCard2)
                                        .clickable { state.askMoveToWorkspace(f.path) }
                                        .padding(horizontal = 8.dp, vertical = 4.dp),
                                ) { Text("归属", color = PgDim, fontSize = 10.5.sp) }
                                val armed = rowArmed == f.path
                                Box(
                                    Modifier.clip(RoundedCornerShape(999.dp))
                                        .background(if (armed) Color(0xFF3F1D1D) else PgCard2)
                                        .clickable {
                                            if (!armed) {
                                                rowArmed = f.path
                                            } else {
                                                rowArmed = null
                                                ws.delete(listOf(f.path))
                                            }
                                        }
                                        .padding(horizontal = 8.dp, vertical = 4.dp),
                                ) {
                                    Text(
                                        if (armed) "确认？" else "删除",
                                        color = if (armed) Color(0xFFFCA5A5) else PgDim,
                                        fontSize = 10.5.sp,
                                    )
                                }
                            }
                        }
                    }
                }
            }
        }
    }
}

@Composable
private fun WorkspaceFilePage(state: LinrenHomeState, f: WorkspaceFile) {
    val ws = state.ws
    var delArmed by remember(f.path) { mutableStateOf(false) }
    LaunchedEffect(delArmed) {
        if (delArmed) {
            delay(3000)
            delArmed = false
        }
    }
    val truncated = ws.fileTruncated
    Column(Modifier.fillMaxSize().background(PgBg)) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Box(
                Modifier.size(40.dp).clip(CircleShape).background(PgCard2)
                    .clickable { ws.file = null },
                contentAlignment = Alignment.Center,
            ) { Text("←", color = PgText, fontSize = 17.sp) }
            Spacer(Modifier.weight(1f))
            Text(
                f.path.substringAfterLast('/'),
                color = PgText,
                fontSize = 16.sp,
                fontWeight = FontWeight.SemiBold,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                modifier = Modifier.weight(2f),
            )
            Spacer(Modifier.weight(1f))
            if (!ws.fileBinary && !ws.fileTruncated) {
                MiniButton("保存") { ws.saveFile() }
            } else {
                Spacer(Modifier.width(40.dp))
            }
        }
        Text(
            "${f.path} · ${fmtSize(ws.fileSize)}",
            color = PgMute,
            fontSize = 10.5.sp,
            maxLines = 1,
            overflow = TextOverflow.Ellipsis,
            modifier = Modifier.padding(horizontal = 16.dp),
        )
        Row(
            modifier = Modifier.fillMaxWidth().horizontalScroll(rememberScrollState())
                .padding(horizontal = 16.dp, vertical = 8.dp),
            horizontalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            if (isHtmlName(f.path)) {
                MiniButton("预览") { ws.runFile() }
            } else if (isZipName(f.path)) {
                MiniButton("解压预览") { ws.previewZip(f.path) }
                MiniButton("测试运行") { ws.runFile() }
            } else {
                MiniButton("测试运行") { ws.runFile() }
            }
            MiniButton("复制路径") { state.copyText(f.path, "已复制工作区路径") }
            MiniButton("保存到手机") { ws.exportFile(f.path) }
            MiniButton("归属会话…") { state.askMoveToWorkspace(f.path) }
            MiniButton("重新读取") { ws.openFile(f) }
            MiniButton(if (delArmed) "确认删除？" else "删除") {
                if (!delArmed) delArmed = true else {
                    delArmed = false
                    ws.delete(listOf(f.path))
                }
            }
        }

        when {
            ws.fileLoading -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text("正在读取文件…", color = PgMute, fontSize = 12.sp)
            }
            ws.fileError.isNotBlank() -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Column(horizontalAlignment = Alignment.CenterHorizontally) {
                    Text(ws.fileError, color = PgRed, fontSize = 12.5.sp)
                    Spacer(Modifier.height(8.dp))
                    MiniButton("重试") { ws.openFile(f) }
                }
            }
            ws.fileBinary -> Box(Modifier.fillMaxSize(), contentAlignment = Alignment.Center) {
                Text(
                    "二进制文件（${fmtSize(ws.fileSize)}），无法文本预览；可保存到手机或删除。",
                    color = PgDim,
                    fontSize = 12.sp,
                    modifier = Modifier.padding(horizontal = 24.dp),
                )
            }
            else -> {
                if (truncated) {
                    Text(
                        "文件较大（${fmtSize(ws.fileSize)}），仅读取前 200KB 供查看，已设为只读不可保存；" +
                            "「预览」会按完整原文件渲染，不会改动原文件。",
                        color = Color(0xFFF59E0B),
                        fontSize = 11.sp,
                        modifier = Modifier.padding(horizontal = 16.dp, vertical = 2.dp),
                    )
                }
                Box(
                    Modifier.weight(1f).fillMaxWidth().padding(horizontal = 14.dp, vertical = 8.dp)
                        .clip(RoundedCornerShape(14.dp)).background(PgCard).padding(10.dp),
                ) {
                    BasicTextField(
                        value = ws.fileContent,
                        onValueChange = {
                            if (!truncated) {
                                ws.fileContent = it
                                ws.fileDirty = it != ws.fileSavedContent
                            }
                        },
                        enabled = !truncated,
                        textStyle = TextStyle(
                            color = PgText,
                            fontSize = 12.5.sp,
                            lineHeight = 18.sp,
                            fontFamily = FontFamily.Monospace,
                        ),
                        cursorBrush = SolidColor(PgAccent),
                        modifier = Modifier.fillMaxSize(),
                    )
                }
            }
        }
    }
}


/** 会话文件夹选择弹层：每个会话对应工作区里的专属文件夹，可选子文件夹后导入/移动。 */
@Composable
internal fun WorkspaceTargetPickOverlay(state: LinrenHomeState, pick: WsPick) {
    val activeSid = state.activeSid
    val sessions = remember(state.sessions, activeSid) {
        state.sessions.sortedByDescending { it.id == activeSid }
    }
    var sub by remember(pick) { mutableStateOf("") }
    val count = if (pick.kind == "move") pick.paths.ifEmpty { listOf(pick.path) }.size else pick.files.size
    val headline = if (pick.kind == "move") "移到哪个会话文件夹？" else "导入到哪个会话文件夹？"
    val detail = if (pick.kind == "move") {
        pick.paths.ifEmpty { listOf(pick.path) }.joinToString("、").take(90)
    } else {
        pick.files.joinToString("、") { it.name }.take(90)
    }
    Box(
        Modifier.fillMaxSize().background(Color(0xB3000000)).clickable { state.cancelWsPick() },
        contentAlignment = Alignment.BottomCenter,
    ) {
        Column(
            Modifier.fillMaxWidth().padding(12.dp).clip(RoundedCornerShape(18.dp))
                .background(PgCard).clickable { }.padding(14.dp),
            verticalArrangement = Arrangement.spacedBy(6.dp),
        ) {
            Text(headline, color = PgText, fontSize = 15.sp, fontWeight = FontWeight.SemiBold)
            if (detail.isNotBlank()) {
                Text(
                    (if (count > 1) "$count 项 · " else "") + detail,
                    color = PgMute, fontSize = 11.sp, maxLines = 1, overflow = TextOverflow.Ellipsis,
                )
            }
            Text("每个会话都有独立的工作区文件夹；导入文件默认放到所选会话文件夹", color = PgDim, fontSize = 10.5.sp)
            Row(
                Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(PgCard2)
                    .padding(horizontal = 10.dp, vertical = 3.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("子文件夹", color = PgDim, fontSize = 11.sp)
                Spacer(Modifier.width(8.dp))
                BasicTextField(
                    value = sub,
                    onValueChange = { sub = it.filter { ch -> ch != '\\' }.take(80) },
                    singleLine = true,
                    textStyle = TextStyle(color = PgText, fontSize = 12.sp, fontFamily = FontFamily.Monospace),
                    cursorBrush = SolidColor(PgAccent),
                    modifier = Modifier.weight(1f).padding(vertical = 8.dp),
                    decorationBox = { inner ->
                        Box(contentAlignment = Alignment.CenterStart) {
                            if (sub.isEmpty()) {
                                Text("可留空；如 assets 或 release/v1（自动创建）", color = PgMute, fontSize = 10.5.sp)
                            }
                            inner()
                        }
                    },
                )
            }
            LazyColumn(
                modifier = Modifier.fillMaxWidth().heightIn(max = 300.dp),
                verticalArrangement = Arrangement.spacedBy(4.dp),
            ) {
                items(sessions, key = { it.id }) { s ->
                    val cur = s.id == activeSid
                    val noop = pick.kind == "move" && cur && sub.trim().trim('/').isEmpty()
                    Row(
                        Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp))
                            .background(if (cur) PgCard2 else Color.Transparent)
                            .clickable(enabled = !noop) {
                                state.wsPick = null
                                state.commitWsPick(pick, s.id, sub)
                            }
                            .padding(horizontal = 10.dp, vertical = 10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(Modifier.weight(1f)) {
                            Text(
                                s.title.ifBlank { "未命名会话" } + if (cur) "（当前）" else "",
                                color = if (noop) PgMute else PgText,
                                fontSize = 13.sp, maxLines = 1, overflow = TextOverflow.Ellipsis,
                            )
                            Text(
                                "工作区文件夹 · ${s.id}",
                                color = PgMute, fontSize = 10.sp, maxLines = 1, overflow = TextOverflow.Ellipsis,
                            )
                        }
                        Text(
                            when {
                                pick.kind != "move" -> "导入到这"
                                noop -> "已在此"
                                else -> "移到这"
                            },
                            color = if (noop) PgMute else PgAccent, fontSize = 11.sp,
                        )
                    }
                }
            }
            MiniButton("取消") { state.cancelWsPick() }
        }
    }
}
