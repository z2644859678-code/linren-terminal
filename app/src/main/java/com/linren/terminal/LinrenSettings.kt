package com.linren.terminal

import androidx.compose.foundation.background
import androidx.compose.foundation.clickable
import androidx.compose.foundation.horizontalScroll
import androidx.compose.foundation.layout.Arrangement
import androidx.compose.foundation.layout.Box
import androidx.compose.foundation.layout.Column
import androidx.compose.foundation.layout.ColumnScope
import androidx.compose.foundation.layout.Row
import androidx.compose.foundation.layout.Spacer
import androidx.compose.foundation.layout.fillMaxSize
import androidx.compose.foundation.layout.fillMaxWidth
import androidx.compose.foundation.layout.height
import androidx.compose.foundation.layout.padding
import androidx.compose.foundation.layout.size
import androidx.compose.foundation.layout.width
import androidx.compose.foundation.rememberScrollState
import androidx.compose.foundation.shape.CircleShape
import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.foundation.text.BasicTextField
import androidx.compose.foundation.text.KeyboardOptions
import androidx.compose.foundation.verticalScroll
import androidx.compose.material3.Button
import androidx.compose.material3.ButtonDefaults
import androidx.compose.material3.Slider
import androidx.compose.material3.SliderDefaults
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
import androidx.compose.ui.focus.onFocusChanged
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.SolidColor
import androidx.compose.ui.text.SpanStyle
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.buildAnnotatedString
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.text.input.KeyboardType
import androidx.compose.ui.text.input.PasswordVisualTransformation
import androidx.compose.ui.text.input.VisualTransformation
import androidx.compose.ui.text.style.TextAlign
import androidx.compose.ui.text.style.TextOverflow
import androidx.compose.ui.text.withStyle
import androidx.compose.ui.unit.dp
import androidx.compose.ui.unit.sp
import kotlinx.coroutines.delay
import kotlin.math.roundToInt

// ---------------------------------------------------------------------------- 通用控件

@Composable
internal fun LrSwitch(checked: Boolean, enabled: Boolean = true, onChange: (Boolean) -> Unit) {
    Box(
        Modifier.width(42.dp).height(24.dp).clip(RoundedCornerShape(999.dp))
            .background(if (checked && enabled) PgAccent else Color(0xFF3F4248))
            .clickable(enabled = enabled) { onChange(!checked) }
            .padding(2.dp),
    ) {
        Box(
            Modifier.size(20.dp).clip(CircleShape)
                .background(if (enabled) Color.White else Color(0xFF9CA3AF))
                .align(if (checked) Alignment.CenterEnd else Alignment.CenterStart)
        )
    }
}

@Composable
private fun SettingCard(content: @Composable ColumnScope.() -> Unit) {
    Column(
        Modifier.fillMaxWidth().clip(RoundedCornerShape(22.dp)).background(Color(0xFF212124)),
        content = content,
    )
}

@Composable
private fun CardDivider() {
    Box(Modifier.fillMaxWidth().height(1.dp).background(Color(0xFF2B2C2F)))
}

@Composable
private fun DetailScaffold(
    title: String,
    onBack: () -> Unit,
    trailing: (@Composable () -> Unit)? = null,
    content: @Composable ColumnScope.() -> Unit,
) {
    Column(Modifier.fillMaxSize().background(PgBg)) {
        Row(
            modifier = Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 10.dp),
            verticalAlignment = Alignment.CenterVertically,
        ) {
            Box(
                Modifier.size(40.dp).clip(CircleShape).background(PgCard2).clickable { onBack() },
                contentAlignment = Alignment.Center,
            ) { Text("←", color = PgText, fontSize = 17.sp) }
            Text(
                title,
                color = PgText,
                fontSize = 17.sp,
                fontWeight = FontWeight.SemiBold,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
                textAlign = TextAlign.Center,
                modifier = Modifier.weight(1f).padding(horizontal = 8.dp),
            )
            Box(Modifier.width(56.dp), contentAlignment = Alignment.CenterEnd) { trailing?.invoke() }
        }
        Column(
            Modifier.weight(1f).verticalScroll(rememberScrollState())
                .padding(horizontal = 16.dp, vertical = 8.dp),
            verticalArrangement = Arrangement.spacedBy(12.dp),
            content = content,
        )
    }
}

@Composable
private fun LrTextField(
    value: String,
    onValueChange: (String) -> Unit,
    placeholder: String,
    mono: Boolean = true,
    password: Boolean = false,
    modifier: Modifier = Modifier,
) {
    Box(
        modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(Color(0xFF2C2D32))
            .padding(horizontal = 12.dp, vertical = 11.dp),
    ) {
        BasicTextField(
            value = value,
            onValueChange = onValueChange,
            singleLine = true,
            textStyle = TextStyle(
                color = PgText,
                fontSize = 13.sp,
                fontFamily = if (mono) FontFamily.Monospace else FontFamily.Default,
            ),
            cursorBrush = SolidColor(PgAccent),
            visualTransformation = if (password) PasswordVisualTransformation() else VisualTransformation.None,
            modifier = Modifier.fillMaxWidth(),
            decorationBox = { inner ->
                Box(contentAlignment = Alignment.CenterStart) {
                    if (value.isEmpty()) Text(placeholder, color = PgMute, fontSize = 12.5.sp)
                    inner()
                }
            },
        )
    }
}

@Composable
private fun ActionChip(
    text: String,
    modifier: Modifier = Modifier,
    enabled: Boolean = true,
    bg: Color = PgCard3,
    fg: Color = PgText,
    onClick: () -> Unit,
) {
    Box(
        modifier.height(36.dp).clip(RoundedCornerShape(10.dp))
            .background(if (enabled) bg else Color(0xFF242529))
            .clickable(enabled = enabled) { onClick() },
        contentAlignment = Alignment.Center,
    ) {
        Text(text, color = if (enabled) fg else PgMute, fontSize = 11.5.sp, fontWeight = FontWeight.Medium, maxLines = 1)
    }
}

@Composable
private fun AutoButton(text: String, modifier: Modifier, enabled: Boolean, bg: Color, onClick: () -> Unit) {
    Box(
        modifier.clip(RoundedCornerShape(12.dp))
            .background(if (enabled) bg else Color(0xFF2B2C2F))
            .clickable(enabled = enabled) { onClick() }
            .padding(vertical = 9.dp),
        contentAlignment = Alignment.Center,
    ) {
        Text(text, color = if (enabled) Color.White else PgMute, fontSize = 11.5.sp, fontWeight = FontWeight.Medium, maxLines = 1)
    }
}

// ---------------------------------------------------------------------------- 设置主页

private data class SettingRowSpec(
    val title: String,
    val subtitle: String,
    val keywords: String,
    val right: String = "",
    val dot: Color? = null,
    val disabled: Boolean = false,
    val onClick: (() -> Unit)? = null,
)

private data class SettingGroupSpec(val title: String, val rows: List<SettingRowSpec>)

@Composable
internal fun SettingsOverlay(state: LinrenHomeState) {
    val detail = state.settingsDetail
    if (detail != null) {
        when (detail) {
            "timeout" -> TimeoutPage(state)
            "limits" -> LimitsPage(state)
            "plugins" -> PluginsPage(state)
            "services" -> ServicesPage(state)
            "cleanup" -> CleanupPage(state)
            "perf" -> PerfPage(state)
            "conc" -> ConcPage(state)
            "cache" -> CachePage(state)
            "auto" -> AutoPage(state)
            "heal" -> HealPage(state)
            "about" -> AboutPage(state)
            else -> SettingsHome(state)
        }
    } else {
        SettingsHome(state)
    }
}

@Composable
private fun SettingsHome(state: LinrenHomeState) {
    val ops = state.ops
    LaunchedEffect(Unit) {
        ops.refreshRuntime()
        ops.refreshPlugins()
        ops.refreshCache()
        ops.refreshCheckpointStatus()
        state.refreshStatus()
    }
    val q = state.settingsQuery.trim().lowercase()
    val enabledPlugins = ops.plugins.count { it.enabled }
    val timeoutRight = when {
        state.timeoutUnlimited -> "24h上限"
        state.timeoutSec != null -> "${state.timeoutSec}s"
        else -> "默认 ${state.timeoutDefaultSec}s"
    }
    val timeoutOn = state.timeoutUnlimited || state.timeoutSec != null

    val groups = listOf(
        SettingGroupSpec("AI 配置", listOf(
            SettingRowSpec(
                title = "AI 与模型配置",
                subtitle = if (state.config.configured) "${state.config.model} · ${state.config.baseUrl}"
                else "未配置（点击填写 Base URL / API Key / 模型）",
                keywords = "ai 模型 配置 硅基流动 siliconflow key base url",
                dot = if (state.config.configured) PgGreen else PgGray,
                onClick = { state.openConfig() },
            ),
            SettingRowSpec(
                title = "写入时长 Timeout",
                subtitle = "",
                keywords = "写入时长 timeout 200s 秒 无限制",
                right = timeoutRight,
                dot = if (timeoutOn) PgGreen else PgGray,
                onClick = { state.settingsDetail = "timeout" },
            ),
            SettingRowSpec(
                title = "上限与预算",
                subtitle = "轮次 / 执行方式 / 结果压缩 / 上下文截断 / 权限给满",
                keywords = "上限 预算 轮次 截断 上下文 token 权限 审批 full 重任务 高强度 批量 脚本 压缩",
                right = "${state.config.maxRounds}轮 · " + when (state.config.execMode) {
                    "batch" -> "批量"; "script" -> "脚本"; else -> "一问一答"
                } + if (state.config.approvalMode == "full") " · 权限给满" else "",
                dot = if (state.config.approvalMode == "full") PgGreen else PgGray,
                onClick = { state.settingsDetail = "limits" },
            ),
        )),
        SettingGroupSpec("插件与环境", listOf(
            SettingRowSpec(
                title = "插件导入与管理",
                subtitle = "默认携带 / AI 自生成 / 用户导入",
                keywords = "插件 导入 ai自生成 用户导入 使用次数 绿灯 红灯",
                right = if (ops.pluginsLoaded) "$enabledPlugins/${ops.plugins.size}" else "未知",
                dot = if (ops.pluginsLoaded) (if (enabledPlugins > 0) PgGreen else PgBlue) else PgGray,
                onClick = { state.settingsDetail = "plugins" },
            ),
            SettingRowSpec(
                title = "联网与搜索",
                subtitle = "搜索开关 / 自定义 endpoint / GitHub Token / 镜像优先",
                keywords = "联网 搜索 endpoint github token 镜像 联网配置",
                onClick = { state.settingsDetail = "services" },
            ),
            SettingRowSpec(
                title = "清理环境",
                subtitle = "临时文件 / 缓存 / 构建产物",
                keywords = "清理环境 临时文件 缓存目录 构建产物 孤立依赖 释放空间",
                right = fmtMbShort(ops.runtime.cleanupTotalMb),
                dot = if (ops.runtime.loaded) PgGreen else PgGray,
                onClick = { state.settingsDetail = "cleanup" },
            ),
        )),
        SettingGroupSpec("性能与加速", listOf(
            SettingRowSpec(
                title = "性能档位",
                subtitle = "可应用到 guest",
                keywords = "性能档位 省电 均衡 满血 nice 可应用",
                right = if (ops.runtime.loaded) ops.runtime.perfLabel else "未知",
                dot = if (ops.runtime.loaded) PgGreen else PgGray,
                onClick = { state.settingsDetail = "perf" },
            ),
            SettingRowSpec(
                title = "并发数",
                subtitle = "编译 / 下载连接 / AI 请求并发",
                keywords = "并发数 滑块 估算 无限制",
                right = if (!ops.runtime.loaded) "未知" else if (ops.runtime.concUnlimited) "无限制" else "${ops.runtime.conc}",
                dot = if (ops.runtime.loaded) PgGreen else PgGray,
                onClick = { state.settingsDetail = "conc" },
            ),
            SettingRowSpec(
                title = "缓存加速",
                subtitle = "真实路径统计",
                keywords = "缓存加速 ccache tmpfs 下载 清理 真实路径",
                right = fmtBytesShort(ops.cache.total),
                dot = if (ops.cache.total != null) PgBlue else PgGray,
                onClick = { state.settingsDetail = "cache" },
            ),
            SettingRowSpec(
                title = "自动调节与临界点探测",
                subtitle = "自动调节 · 探测 · 建议并发",
                keywords = "自动调节 临界点 探测 手动 回滚 撤销",
                right = if (!ops.runtime.loaded) "未知" else if (ops.runtime.autoMode) "已开启" else "已关闭",
                dot = if (ops.runtime.autoMode) PgGreen else PgGray,
                onClick = { state.settingsDetail = "auto" },
            ),
        )),
        SettingGroupSpec("无休止工作", listOf(
            SettingRowSpec(
                title = "断点续跑 checkpoint",
                subtitle = "心跳落盘 · 暂停/续跑 · 被杀后按断点跳过已完成步骤",
                keywords = "断点续跑 checkpoint 状态文件 心跳 恢复执行",
                right = ops.checkpointText,
                dot = when {
                    ops.checkpointImplemented == false -> PgGray
                    ops.checkpointImplemented == true -> PgGreen
                    else -> PgGray
                },
                onClick = { ops.toggleCheckpointQuick() },
            ),
            SettingRowSpec(
                title = "自愈规则",
                subtitle = "内存压力 / 高位负载 / 任务停滞 / OOM 痕迹",
                keywords = "自愈规则 skipped oom rule",
                dot = if (ops.runtime.heal.isNotEmpty()) PgGreen else PgGray,
                onClick = { state.settingsDetail = "heal" },
            ),
        )),
        SettingGroupSpec("工具与文件", listOf(
            SettingRowSpec(
                title = "文件工作区",
                subtitle = "浏览 / 编辑 / 运行 / 导入 / 导出",
                keywords = "文件工作区 中文 括号 ArrayBuffer",
                onClick = { state.openWorkspaceFromSettings() },
            ),
        )),
        SettingGroupSpec("关于", listOf(
            SettingRowSpec(
                title = "关于 LinRen 终端",
                subtitle = "v${BuildConfig.VERSION_NAME} · 版本与能力说明",
                keywords = "关于 linren 终端 版本 能力说明",
                onClick = { state.settingsDetail = "about" },
            ),
        )),
    )

    val filtered = groups.map { g ->
        g.title to g.rows.filter { row ->
            q.isEmpty() ||
                row.title.lowercase().contains(q) ||
                row.subtitle.lowercase().contains(q) ||
                row.keywords.contains(q) ||
                row.right.lowercase().contains(q)
        }
    }.filter { it.second.isNotEmpty() }

    Surface(Modifier.fillMaxSize(), color = PgBg) {
        Column(Modifier.fillMaxSize().background(PgBg)) {
            Row(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 10.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Box(
                    Modifier.size(40.dp).clip(CircleShape).background(PgCard2)
                        .clickable { state.settingsOpen = false },
                    contentAlignment = Alignment.Center,
                ) { Text("←", color = PgText, fontSize = 17.sp) }
                Spacer(Modifier.weight(1f))
                Text("设置", color = PgText, fontSize = 17.sp, fontWeight = FontWeight.SemiBold)
                Spacer(Modifier.weight(1f))
                Spacer(Modifier.size(40.dp))
            }
            Row(
                modifier = Modifier.fillMaxWidth().padding(horizontal = 16.dp)
                    .clip(RoundedCornerShape(999.dp)).background(PgCard)
                    .padding(horizontal = 14.dp, vertical = 8.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("🔍", fontSize = 12.sp)
                Spacer(Modifier.width(8.dp))
                SearchField(
                    value = state.settingsQuery,
                    onValueChange = { state.settingsQuery = it },
                    placeholder = "搜索设置",
                    modifier = Modifier.weight(1f),
                )
                if (state.settingsQuery.isNotEmpty()) {
                    Spacer(Modifier.width(8.dp))
                    Text(
                        "✕",
                        color = PgDim,
                        fontSize = 13.sp,
                        modifier = Modifier.clickable { state.settingsQuery = "" }.padding(4.dp),
                    )
                }
            }
            Column(
                Modifier.weight(1f).verticalScroll(rememberScrollState())
                    .padding(horizontal = 16.dp, vertical = 10.dp),
                verticalArrangement = Arrangement.spacedBy(14.dp),
            ) {
                if (filtered.isEmpty()) {
                    Text(
                        "未找到匹配的设置项",
                        color = PgMute,
                        fontSize = 13.sp,
                        textAlign = TextAlign.Center,
                        modifier = Modifier.fillMaxWidth().padding(vertical = 40.dp),
                    )
                }
                filtered.forEach { (groupTitle, rows) ->
                    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                        Text(
                            groupTitle,
                            color = PgMute,
                            fontSize = 12.sp,
                            fontWeight = FontWeight.Medium,
                            modifier = Modifier.padding(start = 4.dp),
                        )
                        SettingCard {
                            rows.forEachIndexed { idx, row ->
                                if (idx > 0) CardDivider()
                                SettingRow(row)
                            }
                        }
                    }
                }
                Box(
                    Modifier.fillMaxWidth().clip(RoundedCornerShape(999.dp)).background(PgCard2)
                        .clickable { ops.exportDiagnostics() }
                        .padding(vertical = 11.dp),
                    contentAlignment = Alignment.Center,
                ) {
                    Text("导出诊断日志", color = PgText, fontSize = 13.sp, fontWeight = FontWeight.Medium)
                }
                Text(
                    "LinRen 终端 v${BuildConfig.VERSION_NAME} · 原生设置（无 WebView）",
                    color = PgMute,
                    fontSize = 10.5.sp,
                    modifier = Modifier.padding(start = 4.dp, bottom = 16.dp),
                )
            }
        }
    }
}

@Composable
private fun SettingRow(row: SettingRowSpec) {
    Row(
        modifier = Modifier.fillMaxWidth()
            .then(if (row.onClick != null && !row.disabled) Modifier.clickable { row.onClick.invoke() } else Modifier)
            .padding(horizontal = 16.dp, vertical = 12.dp),
        verticalAlignment = Alignment.CenterVertically,
    ) {
        Column(Modifier.weight(1f)) {
            Text(
                row.title,
                color = if (row.disabled) PgMute else PgText,
                fontSize = 14.5.sp,
                fontWeight = FontWeight.Medium,
                maxLines = 1,
                overflow = TextOverflow.Ellipsis,
            )
            if (row.subtitle.isNotBlank()) {
                Spacer(Modifier.height(2.dp))
                Text(
                    row.subtitle,
                    color = if (row.disabled) PgMute else PgDim,
                    fontSize = 11.5.sp,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
            }
        }
        if (row.right.isNotBlank()) {
            Spacer(Modifier.width(8.dp))
            Text(
                row.right,
                color = if (row.disabled) PgMute else PgDim,
                fontSize = 12.sp,
                fontFamily = FontFamily.Monospace,
                maxLines = 1,
            )
        }
        row.dot?.let {
            Spacer(Modifier.width(8.dp))
            Dot(it, 8)
        }
        if (!row.disabled && row.onClick != null) {
            Spacer(Modifier.width(6.dp))
            Text("›", color = PgMute, fontSize = 16.sp)
        }
    }
}

// ---------------------------------------------------------------------------- 写入时长 Timeout

@Composable
private fun TimeoutPage(state: LinrenHomeState) {
    var input by remember { mutableStateOf(state.timeoutSec?.toString().orEmpty()) }
    DetailScaffold("写入时长 Timeout", onBack = { state.settingsDetail = null }) {
        SettingCard {
            Row(
                Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 13.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(Modifier.weight(1f)) {
                    Text("无限制", color = PgText, fontSize = 15.sp, fontWeight = FontWeight.Medium)
                    Spacer(Modifier.height(2.dp))
                    Text(
                        "对前台与后台 /api/exec 统一生效，上限 24h；后台支持 checkpoint 心跳、暂停/续跑与恢复执行",
                        color = PgDim,
                        fontSize = 12.sp,
                        lineHeight = 17.sp,
                    )
                }
                Spacer(Modifier.width(10.dp))
                LrSwitch(checked = state.timeoutUnlimited) { on ->
                    state.setExecTimeout(state.timeoutSec, on)
                    state.toast(
                        if (on) "写入时长：无限制（24h 上限）"
                        else "写入时长：" + (state.timeoutSec?.let { "${it}s" } ?: "后端默认 ${state.timeoutDefaultSec}s")
                    )
                }
            }
            CardDivider()
            Column(
                Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp),
                verticalArrangement = Arrangement.spacedBy(10.dp),
            ) {
                Row(
                    Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(Color(0xFF2C2D32))
                        .padding(horizontal = 12.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    BasicTextField(
                        value = input,
                        onValueChange = { v ->
                            val digits = v.filter { it.isDigit() }.take(5)
                            input = digits
                            val n = digits.toIntOrNull()
                            when {
                                digits.isEmpty() -> state.setExecTimeout(null, false)
                                // 1~4 秒是输入中间态（后续可能继续输入成 15/60），不落盘；
                                // 有效值（>=5）即时生效并在失焦时回填显示。
                                n != null && n >= 5 -> state.setExecTimeout(n, false)
                            }
                        },
                        singleLine = true,
                        enabled = !state.timeoutUnlimited,
                        textStyle = TextStyle(
                            color = if (state.timeoutUnlimited) PgMute else PgText,
                            fontSize = 15.sp,
                            fontFamily = FontFamily.Monospace,
                        ),
                        cursorBrush = SolidColor(PgAccent),
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                        modifier = Modifier.weight(1f).padding(vertical = 11.dp)
                            .onFocusChanged { st ->
                                // 输入停在 1~4 或超过 86400 时，失焦把显示回填为实际生效值
                                if (!st.isFocused) input = state.timeoutSec?.toString().orEmpty()
                            },
                        decorationBox = { inner ->
                            Box(contentAlignment = Alignment.CenterStart) {
                                if (input.isEmpty()) {
                                    Text("未配置（后端默认 ${state.timeoutDefaultSec}s）", color = PgMute, fontSize = 13.sp)
                                }
                                inner()
                            }
                        },
                    )
                    Text("秒", color = PgDim, fontSize = 13.sp)
                }
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(8.dp)) {
                    listOf(60, 200, 600, 3600).forEach { p ->
                        val selected = state.timeoutSec == p && !state.timeoutUnlimited
                        Box(
                            Modifier.weight(1f).clip(RoundedCornerShape(12.dp))
                                .background(if (selected) PgAccent else Color(0xFF303134))
                                .clickable {
                                    input = p.toString()
                                    state.setExecTimeout(p, false)
                                }
                                .padding(vertical = 9.dp),
                            contentAlignment = Alignment.Center,
                        ) {
                            Text(
                                "${p}s",
                                color = if (selected) Color.White else Color(0xFFD4D4D8),
                                fontSize = 12.sp,
                                fontFamily = FontFamily.Monospace,
                            )
                        }
                    }
                }
            }
        }
        Text(
            "当前生效：" + when {
                state.timeoutUnlimited -> "无限制（24h 上限，86400s）"
                state.timeoutSec != null -> "${state.timeoutSec}s"
                else -> "后端默认 ${state.timeoutDefaultSec}s"
            } + " · HTTP " + (if (state.statusHttp) "在线" else "离线"),
            color = PgDim,
            fontSize = 12.sp,
        )
        MiniButton("恢复后端默认（不指定 timeout）") {
            input = ""
            state.setExecTimeout(null, false)
            state.toast("写入时长已恢复后端默认 ${state.timeoutDefaultSec}s")
        }
        Text(
            "说明：该值随 /api/exec 请求的 timeout 字段下发，范围 5s ~ 86400s；「无限制」= 24h 上限。",
            color = PgMute,
            fontSize = 11.sp,
            lineHeight = 17.sp,
        )
    }
}

// ---------------------------------------------------------------------------- 上限与预算

@Composable
private fun LimitStepButton(label: String, onTap: () -> Unit) {
    Box(
        Modifier.size(30.dp).clip(RoundedCornerShape(10.dp)).background(Color(0xFF3A3B41))
            .clickable { onTap() },
        contentAlignment = Alignment.Center,
    ) { Text(label, color = PgText, fontSize = 16.sp, fontWeight = FontWeight.Medium) }
}

@Composable
private fun LimitInputRow(label: String, hint: String, value: String, unit: String,
                         step: Int = 0, minValue: Int = 0, onChange: (String) -> Unit) {
    Column(
        Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 10.dp),
        verticalArrangement = Arrangement.spacedBy(4.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Column(Modifier.weight(1f)) {
                Text(label, color = PgText, fontSize = 14.5.sp, fontWeight = FontWeight.Medium)
                Text(hint, color = PgDim, fontSize = 11.5.sp, lineHeight = 16.sp)
            }
            Spacer(Modifier.width(8.dp))
            Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(5.dp)) {
                if (step > 0) {
                    // 步进按钮：不依赖数字键盘也能调整（部分机型/输入法下输入框不好打字）
                    LimitStepButton("−") {
                        val n = value.toIntOrNull() ?: minValue
                        onChange(maxOf(minValue, n - step).toString())
                    }
                }
                Row(
                    Modifier.clip(RoundedCornerShape(12.dp)).background(Color(0xFF2C2D32))
                        .padding(horizontal = 10.dp, vertical = 7.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    BasicTextField(
                        value = value,
                        onValueChange = { v -> onChange(v.filter { it.isDigit() }.take(7)) },
                        singleLine = true,
                        textStyle = TextStyle(color = PgText, fontSize = 14.sp, fontFamily = FontFamily.Monospace),
                        cursorBrush = SolidColor(PgAccent),
                        keyboardOptions = KeyboardOptions(keyboardType = KeyboardType.Number),
                        modifier = Modifier.width(56.dp),
                    )
                    if (unit.isNotEmpty()) {
                        Spacer(Modifier.width(4.dp))
                        Text(unit, color = PgDim, fontSize = 11.5.sp)
                    }
                }
                if (step > 0) {
                    LimitStepButton("+") {
                        val n = value.toIntOrNull() ?: minValue
                        onChange((n + step).toString())
                    }
                }
            }
        }
    }
}

@Composable
private fun LimitsPage(state: LinrenHomeState) {
    val cfg = state.config
    var mode by remember { mutableStateOf(cfg.approvalMode) }
    var rounds by remember { mutableStateOf(cfg.maxRounds.toString()) }
    var steps by remember { mutableStateOf(cfg.maxToolSteps.toString()) }
    var inner by remember { mutableStateOf(cfg.maxInternalSteps.toString()) }
    var cmdChars by remember { mutableStateOf(cfg.maxCommandChars.toString()) }
    var toolRes by remember { mutableStateOf(cfg.maxToolResultChars.toString()) }
    var ctxBudget by remember { mutableStateOf(cfg.contextBudgetTokens.toString()) }
    var parallel by remember { mutableStateOf(cfg.maxParallelTools.toString()) }
    var maxOut by remember { mutableStateOf(cfg.maxOutputTokens.toString()) }
    var execMode by remember { mutableStateOf(cfg.execMode) }
    var compress by remember { mutableStateOf(cfg.resultCompress) }
    LaunchedEffect(cfg.approvalMode, cfg.maxRounds, cfg.maxToolSteps, cfg.maxInternalSteps,
        cfg.maxCommandChars, cfg.maxToolResultChars, cfg.contextBudgetTokens,
        cfg.maxParallelTools, cfg.maxOutputTokens, cfg.execMode, cfg.resultCompress) {
        mode = cfg.approvalMode
        rounds = cfg.maxRounds.toString()
        steps = cfg.maxToolSteps.toString()
        inner = cfg.maxInternalSteps.toString()
        cmdChars = cfg.maxCommandChars.toString()
        toolRes = cfg.maxToolResultChars.toString()
        ctxBudget = cfg.contextBudgetTokens.toString()
        parallel = cfg.maxParallelTools.toString()
        maxOut = cfg.maxOutputTokens.toString()
        execMode = cfg.execMode
        compress = cfg.resultCompress
    }
    val modes = listOf(
        "always" to "每次确认",
        "session" to "会话免确认",
        "full" to "权限给满",
    )
    val execModes = listOf(
        "single" to "一轮一问",
        "batch" to "批量执行",
        "script" to "完整脚本",
    )
    val compressModes = listOf(
        "smart" to "智能（默认）",
        "max" to "极限",
        "off" to "关闭",
    )
    DetailScaffold("上限与预算", onBack = { state.settingsDetail = null }) {
        Text("AI 执行方式", color = PgMute, fontSize = 12.sp, modifier = Modifier.padding(start = 4.dp))
        SettingCard {
            Row(
                Modifier.fillMaxWidth().padding(12.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                execModes.forEach { (key, label) ->
                    val on = execMode == key
                    Box(
                        Modifier.weight(1f).clip(RoundedCornerShape(12.dp))
                            .background(if (on) PgAccent else Color(0xFF2E2F34))
                            .clickable { execMode = key }
                            .padding(vertical = 10.dp),
                        contentAlignment = Alignment.Center,
                    ) {
                        Text(label, color = if (on) Color.White else Color(0xFFD4D4D8), fontSize = 11.5.sp, maxLines = 1)
                    }
                }
            }
            CardDivider()
            Text(
                when (execMode) {
                    "batch" -> "动态规划批量：模型在一轮里一次规划多条工具调用（最多 $parallel 条，可在下方「并行只读工具数」调整）同时提交；只读工具并行执行，exec 命令按序执行并统一回灌。"
                    "script" -> "前置完整脚本：多步任务先把完整 .sh 脚本写进工作区（set -e、关键结果 echo 成一行），再一次 bash 执行；脚本可见可复跑，适合长流程安装/构建/测试。"
                    else -> "一轮一问（默认，保持现状）：每次只推进一条动作，看结果再决定下一步；最稳、最好控。"
                },
                color = if (execMode == "single") PgDim else Color(0xFF93C5FD),
                fontSize = 11.5.sp, lineHeight = 17.sp,
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 12.dp),
            )
        }
        Text("结果压缩策略（不把原始 stdout/stderr 整段喂给模型）", color = PgMute, fontSize = 12.sp, modifier = Modifier.padding(start = 4.dp))
        SettingCard {
            Row(
                Modifier.fillMaxWidth().padding(12.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                compressModes.forEach { (key, label) ->
                    val on = compress == key
                    Box(
                        Modifier.weight(1f).clip(RoundedCornerShape(12.dp))
                            .background(if (on) PgAccent else Color(0xFF2E2F34))
                            .clickable { compress = key }
                            .padding(vertical = 10.dp),
                        contentAlignment = Alignment.Center,
                    ) {
                        Text(label, color = if (on) Color.White else Color(0xFFD4D4D8), fontSize = 11.5.sp, maxLines = 1)
                    }
                }
            }
            CardDivider()
            Text(
                when (compress) {
                    "max" -> "极限压缩：更少首尾行与关键行，单条回灌上限压到 900 字符，适合超长构建/安装日志（细节用 workspace.read 分段读）。"
                    "off" -> "关闭：保持旧行为，仅按「工具结果回灌上限」硬截断（token 消耗更大）。"
                    else -> "智能压缩（默认）：去 ANSI 进度条、折叠重复行，保留首尾 + 错误/关键行 + 省略统计；单条回灌上限严格遵循「工具结果回灌上限」（默认 8000 字符），不再偷偷压到 1600，workspace.read 原样保真。"
                },
                color = PgDim, fontSize = 11.5.sp, lineHeight = 17.sp,
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 12.dp),
            )
        }
        Text("审批权限", color = PgMute, fontSize = 12.sp, modifier = Modifier.padding(start = 4.dp))
        SettingCard {
            Row(
                Modifier.fillMaxWidth().padding(12.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                modes.forEach { (key, label) ->
                    val on = mode == key
                    Box(
                        Modifier.weight(1f).clip(RoundedCornerShape(12.dp))
                            .background(if (on) PgAccent else Color(0xFF2E2F34))
                            .clickable { mode = key }
                            .padding(vertical = 10.dp),
                        contentAlignment = Alignment.Center,
                    ) {
                        Text(label, color = if (on) Color.White else Color(0xFFD4D4D8), fontSize = 12.5.sp)
                    }
                }
            }
            CardDivider()
            Text(
                when (mode) {
                    "full" -> "权限给满：L2 高危命令与 workspace.save 都自动执行，不再弹审批；适合重任务连续执行。"
                    "session" -> "会话免确认：首次确认后，同一会话内同类工具/命令不再重复询问。"
                    else -> "每次确认：写入工作区、高危命令与系统修复每次都先询问。"
                },
                color = if (mode == "full") Color(0xFFF59E0B) else PgDim,
                fontSize = 11.5.sp,
                lineHeight = 17.sp,
                modifier = Modifier.padding(horizontal = 16.dp, vertical = 12.dp),
            )
        }
        Text("运行上限（可自调节）", color = PgMute, fontSize = 12.sp, modifier = Modifier.padding(start = 4.dp))
        SettingCard {
            LimitInputRow("最大工具轮次", "每轮 = 一次模型往返；默认 40，范围 4–1000（手动点「继续」时额度用尽会自动再放宽 20 轮）", rounds, "轮", 20, 4) { rounds = it }
            CardDivider()
            LimitInputRow("单任务工具步数", "一次任务里所有工具/命令调用总次数，默认 80，范围 10–2000（继续时用尽自动再放宽 40 次）", steps, "次", 40, 10) { steps = it }
            CardDivider()
            LimitInputRow("单次脚本内部步数", "exec 的 script/terminal_task 一次最多执行的顶层命令数（注释、heredoc 正文、续行不计）；默认 50，范围 5–200，超限整段拒绝不执行", inner, "条", 10, 5) { inner = it }
            CardDivider()
            LimitInputRow("单次脚本字符上限", "单条 exec 脚本/命令的字符数上限，长脚本放得下；默认 16000，范围 8000–32000", cmdChars, "字符", 4000, 8000) { cmdChars = it }
            CardDivider()
            LimitInputRow("工具结果回灌上限", "单条工具结果塞回给 AI 的字符数，默认 8000，范围 500–30000（仅「极限压缩」会主动压到 900）", toolRes, "字符", 1000, 500) { toolRes = it }
            Row(
                Modifier.fillMaxWidth().padding(start = 16.dp, end = 16.dp, bottom = 10.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                listOf(4000 to "4000", 8000 to "8000", 12000 to "12k", 16000 to "16k").forEach { (v, label) ->
                    val on = toolRes == v.toString()
                    Box(
                        Modifier.weight(1f).clip(RoundedCornerShape(10.dp))
                            .background(if (on) PgAccent else Color(0xFF2E2F34))
                            .clickable { toolRes = v.toString() }.padding(vertical = 6.dp),
                        contentAlignment = Alignment.Center,
                    ) { Text(label, color = if (on) Color.White else Color(0xFFD4D4D8), fontSize = 11.sp) }
                }
            }
            CardDivider()
            LimitInputRow("上下文累计预算", "每轮发给模型的历史+工具消息 token 上限，超出自动截断旧内容；默认 32000，范围 8000–128000", ctxBudget, "tokens", 8000, 8000) { ctxBudget = it }
            Row(
                Modifier.fillMaxWidth().padding(start = 16.dp, end = 16.dp, bottom = 10.dp),
                horizontalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                listOf(32000 to "32k", 64000 to "64k", 96000 to "96k", 128000 to "128k").forEach { (v, label) ->
                    val on = ctxBudget == v.toString()
                    Box(
                        Modifier.weight(1f).clip(RoundedCornerShape(10.dp))
                            .background(if (on) PgAccent else Color(0xFF2E2F34))
                            .clickable { ctxBudget = v.toString() }.padding(vertical = 6.dp),
                        contentAlignment = Alignment.Center,
                    ) { Text(label, color = if (on) Color.White else Color(0xFFD4D4D8), fontSize = 11.sp) }
                }
            }
            CardDivider()
            LimitInputRow("并行只读工具数", "同一轮里并行执行的只读工具（workspace.* 等）上限，默认 8，范围 1–16；exec 命令仍按序执行", parallel, "个", 2, 1) { parallel = it }
            CardDivider()
            LimitInputRow("单轮最大输出 tokens", "单次模型回复的 max_tokens 上限，默认 8192，范围 512–16384；被长度截断时会自动翻倍放宽一次", maxOut, "tokens", 1024, 512) { maxOut = it }
        }
        Text(
            "说明：每轮请求前按上下文预算压缩最早的累积内容（旧工具输出、旧文件写入参数）；保留工具全文的最近条数随预算提升（32k 保留 6 条，64k 保留 8 条，96k 及以上保留 12 条）。" +
                "轮次或步数达到上限时任务停下并保留断点，调大上限后点「继续」即可接着跑。",
            color = PgMute, fontSize = 11.5.sp, lineHeight = 17.sp,
        )
        Button(
            onClick = {
                val r = rounds.toIntOrNull() ?: cfg.maxRounds
                val s = steps.toIntOrNull() ?: cfg.maxToolSteps
                val inn = inner.toIntOrNull() ?: cfg.maxInternalSteps
                val tr = toolRes.toIntOrNull() ?: cfg.maxToolResultChars
                val cb = ctxBudget.toIntOrNull() ?: cfg.contextBudgetTokens
                val cc = cmdChars.toIntOrNull() ?: cfg.maxCommandChars
                val pl = parallel.toIntOrNull() ?: cfg.maxParallelTools
                val mo = maxOut.toIntOrNull() ?: cfg.maxOutputTokens
                state.updateLimits(
                    approvalMode = mode, maxRounds = r, maxToolSteps = s, maxInternalSteps = inn,
                    maxToolResultChars = tr, contextBudgetTokens = cb, execMode = execMode,
                    resultCompress = compress, maxCommandChars = cc, maxParallelTools = pl,
                    maxOutputTokens = mo,
                )
                state.toast("上限、执行方式与压缩策略已保存")
            },
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(999.dp),
            colors = ButtonDefaults.buttonColors(containerColor = PgAccent, contentColor = Color.White),
        ) { Text("保存设置", fontSize = 13.5.sp, fontWeight = FontWeight.SemiBold) }
        Button(
            onClick = {
                mode = "full"; rounds = "200"; steps = "600"; inner = "200"
                cmdChars = "16000"; parallel = "16"; toolRes = "16000"; ctxBudget = "96000"; maxOut = "16384"
                execMode = "batch"; compress = "smart"
                state.updateLimits(
                    approvalMode = "full", maxRounds = 200, maxToolSteps = 600, maxInternalSteps = 200,
                    maxToolResultChars = 16000, contextBudgetTokens = 96000, execMode = "batch",
                    resultCompress = "smart", maxCommandChars = 16000, maxParallelTools = 16,
                    maxOutputTokens = 16384,
                )
                state.setExecTimeout(1800, false)
                state.toast("重任务高强度预设已应用：权限全开 + 200 轮 / 600 步 + 1800s 超时")
            },
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(999.dp),
            colors = ButtonDefaults.buttonColors(containerColor = PgCard2, contentColor = Color.White),
        ) { Text("重任务高强度一键给满（全开 + 200 轮 / 600 步 + 96k 上下文 + 1800s 超时）", fontSize = 12.5.sp) }
        val timeoutLabel = when {
            state.timeoutUnlimited -> "不限制(24h上限)"
            state.timeoutSec != null -> "${state.timeoutSec}s"
            else -> "默认 ${state.timeoutDefaultSec}s"
        }
        Text(
            "当前生效：审批=${when (cfg.approvalMode) { "full" -> "权限给满"; "session" -> "会话免确认"; else -> "每次确认" }} · " +
                "执行=${when (cfg.execMode) { "batch" -> "动态规划批量"; "script" -> "前置完整脚本"; else -> "一轮一问" }} · " +
                "压缩=${when (cfg.resultCompress) { "max" -> "极限"; "off" -> "关闭"; else -> "智能" }} · " +
                "${cfg.maxRounds} 轮 · ${cfg.maxToolSteps} 步 · 脚本 ${cfg.maxInternalSteps} 条 / ${cfg.maxCommandChars} 字符 · " +
                "并行 ${cfg.maxParallelTools} · 回灌 ${cfg.maxToolResultChars} 字符 · 上下文 ${cfg.contextBudgetTokens} tokens · " +
                "单轮输出 ${cfg.maxOutputTokens} tokens · 命令超时 $timeoutLabel",
            color = PgDim, fontSize = 11.5.sp,
        )
    }
}

// ---------------------------------------------------------------------------- 插件导入与管理

@Composable
private fun PluginsPage(state: LinrenHomeState) {
    val ops = state.ops
    LaunchedEffect(Unit) { ops.refreshPlugins() }
    DetailScaffold(
        "插件导入与管理",
        onBack = { state.settingsDetail = null },
        trailing = { MiniButton("刷新") { ops.refreshPlugins() } },
    ) {
        Button(
            onClick = { state.host.pickFiles("plugin") },
            enabled = !ops.importingPlugin,
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(999.dp),
            colors = ButtonDefaults.buttonColors(containerColor = PgAccent, contentColor = Color.White),
        ) {
            Text(
                if (ops.importingPlugin) "正在导入插件…" else "＋ 导入插件文件 (.js / .json / .zip)",
                fontSize = 13.5.sp,
                fontWeight = FontWeight.SemiBold,
            )
        }
        if (ops.pluginsLoading && !ops.pluginsLoaded) {
            Text("正在加载插件列表…", color = PgMute, fontSize = 12.sp)
        }
        if (ops.pluginsLoaded.not() && ops.pluginsError.isNotBlank()) {
            Text("插件列表：${ops.pluginsError}", color = PgRed, fontSize = 12.sp)
        }
        listOf("builtin" to "默认携带", "ai" to "AI 自生成", "user" to "用户导入").forEach { (group, label) ->
            val list = ops.plugins.filter { it.group == group }
            Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
                Text(
                    "$label（${list.size}）",
                    color = PgMute,
                    fontSize = 12.sp,
                    fontWeight = FontWeight.Medium,
                    modifier = Modifier.padding(start = 4.dp),
                )
                SettingCard {
                    if (list.isEmpty()) {
                        Text(
                            "暂无插件",
                            color = PgMute,
                            fontSize = 12.5.sp,
                            textAlign = TextAlign.Center,
                            modifier = Modifier.fillMaxWidth().padding(vertical = 14.dp),
                        )
                    } else {
                        list.forEachIndexed { idx, p ->
                            if (idx > 0) CardDivider()
                            PluginItemCard(state, p)
                        }
                    }
                }
            }
        }
        Text(
            "点击插件徽章可展开 ID / 版本 / 类型 / 能力；「AI 自动」与启用、锁定相互独立；点击「测试」会在未启用时先启用并校验链路。默认携带插件可卸载，卸载后不会自动恢复。",
            color = PgMute,
            fontSize = 11.sp,
            lineHeight = 17.sp,
        )
        ToolkitArchiveSection(ops)
    }
}

/** 工程工具包归档区：AI 为工程下载的依赖/工具超过 12 小时未使用自动打包成 zip，备注工程名，可一键恢复。 */
@Composable
private fun ToolkitArchiveSection(ops: LinrenOpsState) {
    LaunchedEffect(Unit) { ops.refreshToolkits() }
    Column(verticalArrangement = Arrangement.spacedBy(6.dp)) {
        Row(verticalAlignment = Alignment.CenterVertically) {
            Text(
                "工程工具包（AI 下载的依赖 / 工具自动归档）",
                color = PgMute,
                fontSize = 12.sp,
                fontWeight = FontWeight.Medium,
                modifier = Modifier.weight(1f),
            )
            MiniButton("清理缓存") { ops.cleanupStorage() }
            Spacer(Modifier.width(6.dp))
            MiniButton("立即扫描") { ops.sweepToolkits() }
        }
        SettingCard {
            val active = ops.toolkitsActive
            val archived = ops.toolkitsArchived
            if (!ops.toolkitsLoaded) {
                Text(
                    "正在加载工具包列表…",
                    color = PgMute,
                    fontSize = 12.5.sp,
                    modifier = Modifier.fillMaxWidth().padding(vertical = 14.dp),
                    textAlign = TextAlign.Center,
                )
            } else if (active.isEmpty() && archived.isEmpty()) {
                Text(
                    "暂无工程工具包。AI 为工程下载的工具 / 依赖 / 插件放在 ~/.linren/toolkits/<工程名>/，" +
                        "超过 ${ops.toolkitsIdleHours.toInt().coerceAtLeast(1)} 小时未使用会自动打包成 zip 归档并备注所属工程。",
                    color = PgMute,
                    fontSize = 11.5.sp,
                    lineHeight = 17.sp,
                    modifier = Modifier.fillMaxWidth().padding(12.dp),
                )
            } else {
                active.forEachIndexed { idx, t ->
                    if (idx > 0) CardDivider()
                    Column(
                        Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 10.dp),
                        verticalArrangement = Arrangement.spacedBy(2.dp),
                    ) {
                        Text("${t.project} · 活跃", color = PgText, fontSize = 13.sp, fontWeight = FontWeight.Medium)
                        Text(t.note, color = PgDim, fontSize = 11.5.sp)
                        Text(
                            "${t.files} 个文件 · ${fmtSize(t.bytes)} · 最近使用 ${t.lastUsedAt.ifBlank { "—" }}（已闲置 ${t.idleHours} 小时）",
                            color = PgMute,
                            fontSize = 10.5.sp,
                        )
                    }
                }
                archived.forEachIndexed { idx, a ->
                    if (idx > 0 || active.isNotEmpty()) CardDivider()
                    Row(
                        Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 10.dp),
                        verticalAlignment = Alignment.CenterVertically,
                        horizontalArrangement = Arrangement.spacedBy(8.dp),
                    ) {
                        Column(Modifier.weight(1f), verticalArrangement = Arrangement.spacedBy(2.dp)) {
                            val title = if (a.zone == "toolkits" || a.zone.isBlank()) {
                                "${a.project} · 已归档工具包"
                            } else {
                                "${a.name.ifBlank { a.project }} · ${a.zoneLabel.ifBlank { "已归档" }}"
                            }
                            Text(title, color = PgText, fontSize = 13.sp, fontWeight = FontWeight.Medium)
                            Text(a.note.ifBlank { "工程 ${a.project} 的工具包" }, color = PgDim, fontSize = 11.5.sp)
                            Text(
                                "${a.files} 个文件 · 原 ${fmtSize(a.bytes)} → zip ${fmtSize(a.zipBytes)} · 归档于 ${a.archivedAtText.ifBlank { "—" }}",
                                color = PgMute,
                                fontSize = 10.5.sp,
                            )
                        }
                        MiniButton("恢复") { ops.restoreToolkit(a.id, a.zone.ifBlank { "toolkits" }) }
                    }
                }
            }
        }
        Text(
            "闲置超时（默认 ${ops.toolkitsIdleHours.toInt().coerceAtLeast(1)} 小时）的东西会自动压缩归档到三个分区：" +
                "工具包区（~/.linren/archive/toolkits/）、插件区（archive/plugins/，来源 ~/.linren/plugins_staging/）、" +
                "下载包区（archive/packages/<会话>/，来源各会话工作区的 zip/apk/whl 等大文件）。" +
                "点「恢复」会解压回原位置；AI 需要时可用 linren_toolkits.py list / fetch 直接调取。",
            color = PgMute,
            fontSize = 11.sp,
            lineHeight = 17.sp,
        )
    }
}

@Composable
private fun PluginItemCard(state: LinrenHomeState, p: PluginInfo) {
    val ops = state.ops
    val busy = ops.isBusy("plugin-auto", "plugin-enable", "plugin-disable", "plugin-unlock", "plugin-test", "plugin-uninstall")
    var expanded by remember(p.id) { mutableStateOf(false) }
    var delArmed by remember(p.id) { mutableStateOf(false) }
    LaunchedEffect(delArmed) {
        if (delArmed) {
            delay(3000)
            delArmed = false
        }
    }
    Column(
        Modifier.fillMaxWidth().padding(horizontal = 14.dp, vertical = 12.dp),
        verticalArrangement = Arrangement.spacedBy(8.dp),
    ) {
        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(10.dp)) {
            Column(
                Modifier.size(46.dp).clip(RoundedCornerShape(12.dp)).background(PgCard3)
                    .clickable { expanded = !expanded },
                verticalArrangement = Arrangement.Center,
                horizontalAlignment = Alignment.CenterHorizontally,
            ) {
                Text(p.badge, color = PgText, fontSize = 11.sp, fontWeight = FontWeight.Bold, maxLines = 1)
                Text(p.tag, color = PgDim, fontSize = 8.5.sp, maxLines = 1)
            }
            Column(Modifier.weight(1f)) {
                Text(
                    p.title,
                    color = PgText,
                    fontSize = 14.5.sp,
                    fontWeight = FontWeight.Medium,
                    maxLines = 1,
                    overflow = TextOverflow.Ellipsis,
                )
                Spacer(Modifier.height(2.dp))
                Text(p.desc, color = PgDim, fontSize = 11.5.sp, lineHeight = 16.sp)
            }
        }
        if (expanded) {
            Box(
                Modifier.fillMaxWidth().clip(RoundedCornerShape(10.dp)).background(Color(0xFF18181B)).padding(10.dp),
            ) {
                Text(
                    buildString {
                        appendLine("ID：${p.id}")
                        appendLine("版本：${p.version.ifBlank { "—" }} ｜ 类型：${p.type.ifBlank { "—" }}")
                        appendLine("能力：${if (p.capabilities.isEmpty()) "—" else p.capabilities.joinToString("、")}")
                        append("来源：" + when (p.group) { "builtin" -> "默认携带"; "ai" -> "AI 自生成"; else -> "用户导入" })
                    },
                    color = PgDim,
                    fontSize = 11.sp,
                    fontFamily = FontFamily.Monospace,
                    lineHeight = 17.sp,
                )
            }
        }
        Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
            Text(
                "AI 自动" + if (p.autoInvoking) " · 调用中" else "",
                color = PgMute,
                fontSize = 11.sp,
                modifier = Modifier.weight(1f),
            )
            Box(
                Modifier.clip(RoundedCornerShape(999.dp))
                    .background(if (p.auto) PgAccent else Color(0xFF303134))
                    .clickable(enabled = !busy) { ops.togglePluginAuto(p.id) }
                    .padding(horizontal = 10.dp, vertical = 5.dp),
            ) { Text(if (p.auto) "已开启" else "已关闭", color = Color.White, fontSize = 11.sp) }
        }
        Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
            val toggleLabel = when {
                p.locked -> "解锁"
                p.enabled -> "停用"
                else -> "启用"
            }
            val toggleBg = when {
                p.locked -> PgCard3
                p.enabled -> Color(0xFF3A1D22)
                else -> Color(0xFF1E3A2A)
            }
            val toggleFg = when {
                p.locked -> Color.White
                p.enabled -> Color(0xFFFDA4AF)
                else -> Color(0xFF86EFAC)
            }
            ActionChip(toggleLabel, Modifier.weight(1f), enabled = !busy, bg = toggleBg, fg = toggleFg) {
                when {
                    p.locked -> ops.unlockPlugin(p.id)
                    p.enabled -> ops.disablePlugin(p.id)
                    else -> ops.enablePlugin(p.id)
                }
            }
            ActionChip(
                "测试", Modifier.weight(1f), enabled = !busy,
                bg = Color(0xFF1B2A4A), fg = Color(0xFF93C5FD),
            ) { ops.testPlugin(p.id) }
            ActionChip("复制", Modifier.weight(1f), enabled = true) {
                state.copyText(p.copySnippet, "已复制插件：${p.title}")
            }
            ActionChip(
                if (delArmed) "确认？" else if (p.bundled) "卸载" else "删除",
                Modifier.weight(1f),
                enabled = !busy,
                bg = if (delArmed) Color(0xFF7F1D1D) else Color(0xFF3A1D22),
                fg = Color(0xFFFDA4AF),
            ) {
                if (!delArmed) delArmed = true else {
                    delArmed = false
                    ops.uninstallPlugin(p.id)
                }
            }
        }
    }
}

// ---------------------------------------------------------------------------- 清理环境

@Composable
private fun CleanupPage(state: LinrenHomeState) {
    val ops = state.ops
    val busy = ops.isBusy("cleanup")
    LaunchedEffect(Unit) { ops.refreshRuntime() }
    var allArmed by remember { mutableStateOf(false) }
    var itemArmed by remember { mutableStateOf<String?>(null) }
    var resetArmed by remember { mutableStateOf(false) }
    LaunchedEffect(allArmed) {
        if (allArmed) {
            delay(3000)
            allArmed = false
        }
    }
    LaunchedEffect(itemArmed) {
        val k = itemArmed
        if (k != null) {
            delay(3000)
            if (itemArmed == k) itemArmed = null
        }
    }
    LaunchedEffect(resetArmed) {
        if (resetArmed) {
            delay(3000)
            resetArmed = false
        }
    }
    val last = remember { ManualResetHelper.readLastReset(state.host) }
    DetailScaffold(
        "清理环境",
        onBack = { state.settingsDetail = null },
        trailing = { MiniButton("刷新") { ops.refreshRuntime() } },
    ) {
        SettingCard {
            Row(
                Modifier.fillMaxWidth().padding(16.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(Modifier.weight(1f)) {
                    Text("可释放空间（实测）", color = PgDim, fontSize = 12.sp)
                    Text(
                        fmtMbShort(ops.runtime.cleanupTotalMb),
                        color = PgText,
                        fontSize = 22.sp,
                        fontWeight = FontWeight.SemiBold,
                        fontFamily = FontFamily.Monospace,
                    )
                }
                Button(
                    onClick = {
                        if (busy) return@Button
                        if (!allArmed) allArmed = true else {
                            allArmed = false
                            ops.cleanup("all")
                        }
                    },
                    enabled = !busy,
                    shape = RoundedCornerShape(999.dp),
                    colors = ButtonDefaults.buttonColors(containerColor = PgAccent, contentColor = Color.White),
                ) { Text(if (allArmed) "确认全部清理？" else "一键全部清理", fontSize = 13.sp, fontWeight = FontWeight.SemiBold) }
            }
            if (ops.runtime.cleanup.isNotEmpty()) {
                CardDivider()
                ops.runtime.cleanup.forEachIndexed { idx, item ->
                    if (idx > 0) CardDivider()
                    Row(
                        Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 11.dp),
                        verticalAlignment = Alignment.CenterVertically,
                    ) {
                        Column(Modifier.weight(1f)) {
                            Text(item.name, color = PgText, fontSize = 14.sp, fontWeight = FontWeight.Medium)
                            if (item.paths.isNotBlank()) {
                                Spacer(Modifier.height(2.dp))
                                Text(
                                    item.paths,
                                    color = PgMute,
                                    fontSize = 10.5.sp,
                                    fontFamily = FontFamily.Monospace,
                                    lineHeight = 15.sp,
                                )
                            }
                        }
                        Spacer(Modifier.width(8.dp))
                        Text(
                            fmtMbShort(item.mb),
                            color = when {
                                item.mb == null -> PgMute
                                item.mb > 0.0 -> Color(0xFFD4D4D8)
                                else -> Color(0xFF4ADE80)
                            },
                            fontSize = 12.sp,
                            fontFamily = FontFamily.Monospace,
                        )
                        Spacer(Modifier.width(8.dp))
                        val armed = itemArmed == item.id
                        Box(
                            Modifier.clip(RoundedCornerShape(999.dp))
                                .background(if (armed) Color(0xFF7F1D1D) else Color(0xFF303134))
                                .clickable(enabled = !busy) {
                                    if (!armed) itemArmed = item.id else {
                                        itemArmed = null
                                        ops.cleanup(item.id)
                                    }
                                }
                                .padding(horizontal = 10.dp, vertical = 5.dp),
                        ) { Text(if (armed) "确认？" else "清理", color = Color.White, fontSize = 11.5.sp) }
                    }
                }
            }
        }
        if (!last.time.isNullOrBlank()) {
            Text("上次重置：${last.time} · ${last.result ?: "—"}", color = PgMute, fontSize = 11.sp)
        }
        Button(
            onClick = {
                if (!resetArmed) resetArmed = true else {
                    resetArmed = false
                    state.toast("正在重置环境…")
                    state.host.requestManualReset()
                }
            },
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(999.dp),
            colors = ButtonDefaults.buttonColors(containerColor = PgCard3, contentColor = Color.White),
        ) {
            Text(
                if (resetArmed) "确认重置环境？（将清空临时区并重启应用）" else "重置环境（原生，清空临时区并重启应用）",
                fontSize = 13.sp,
            )
        }
        Text(
            "清理只动临时文件、缓存目录、构建产物与孤立依赖缓存；重置环境将清空临时区并重启应用，工作内容、插件与系统镜像保留。",
            color = PgMute,
            fontSize = 11.sp,
            lineHeight = 17.sp,
        )
    }
}

// ---------------------------------------------------------------------------- 性能档位

@Composable
private fun PerfPage(state: LinrenHomeState) {
    val ops = state.ops
    val perfBusy = ops.isBusy("perf")
    LaunchedEffect(Unit) { ops.refreshRuntime() }
    val r = ops.runtime
    DetailScaffold("性能档位", onBack = { state.settingsDetail = null }) {
        if (r.loaded && r.autoMode) {
            Text(
                "自动调节已开启，当前只读置灰；请先切换为手动模式后编辑。",
                color = Color(0xFFF59E0B),
                fontSize = 12.sp,
            )
        }
        SettingCard {
            val opts = listOf(
                Triple("eco", "省电", "低频限流"),
                Triple("balanced", "均衡", "推荐默认"),
                Triple("max", "满血", "nice -20"),
            )
            opts.forEachIndexed { idx, (key, name, desc) ->
                if (idx > 0) CardDivider()
                Row(
                    Modifier.fillMaxWidth().clickable(enabled = !perfBusy) {
                        if (r.autoMode) state.toast("自动调节已开启，请先在「自动调节与临界点探测」关闭")
                        else ops.applyPerf(key)
                    }.padding(horizontal = 16.dp, vertical = 12.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(Modifier.weight(1f)) {
                        Text(
                            name,
                            color = if (r.autoMode) PgMute else PgText,
                            fontSize = 15.sp,
                            fontWeight = FontWeight.Medium,
                        )
                        Text(desc, color = PgDim, fontSize = 12.sp)
                    }
                    Dot(if (r.perfMode == key) Color(0xFFEF4444) else PgGray, 8)
                }
            }
        }
        Text(
            "将写入 ~/.linren/env.perf（nice/MAKEFLAGS）；容器内 nice 受权限限制时自动降级。当前：${if (r.loaded) r.perfLabel else "未知"}",
            color = PgMute,
            fontSize = 11.5.sp,
            lineHeight = 17.sp,
        )
        Button(
            onClick = {
                if (r.autoMode) state.toast("自动调节已开启，请先关闭") else ops.applyPerf("balanced")
            },
            enabled = !perfBusy,
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(999.dp),
            colors = ButtonDefaults.buttonColors(containerColor = PgCard2, contentColor = Color.White),
        ) { Text("恢复默认（均衡）", fontSize = 13.5.sp) }
    }
}

// ---------------------------------------------------------------------------- 并发数

@Composable
private fun ConcPage(state: LinrenHomeState) {
    val ops = state.ops
    val concBusy = ops.isBusy("conc")
    LaunchedEffect(Unit) { ops.refreshRuntime() }
    val r = ops.runtime
    var draft by remember { mutableStateOf(r.conc) }
    var unlimited by remember { mutableStateOf(r.concUnlimited) }
    LaunchedEffect(r.conc, r.concUnlimited) {
        draft = r.conc
        unlimited = r.concUnlimited
    }
    val locked = r.autoMode
    DetailScaffold("并发数", onBack = { state.settingsDetail = null }) {
        SettingCard {
            Column(
                Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Row(Modifier.fillMaxWidth(), verticalAlignment = Alignment.CenterVertically) {
                    Text(
                        "并发数（1~32）",
                        color = if (locked) PgMute else PgText,
                        fontSize = 15.sp,
                        fontWeight = FontWeight.Medium,
                        modifier = Modifier.weight(1f),
                    )
                    Text(
                        draft.toString(),
                        color = if (locked) PgMute else PgText,
                        fontSize = 15.sp,
                        fontFamily = FontFamily.Monospace,
                    )
                }
                Slider(
                    value = draft.toFloat(),
                    onValueChange = { if (!locked) draft = it.roundToInt().coerceIn(1, 32) },
                    valueRange = 1f..32f,
                    steps = 30,
                    enabled = !locked,
                    colors = SliderDefaults.colors(
                        thumbColor = PgAccent,
                        activeTrackColor = PgAccent,
                        inactiveTrackColor = PgCard3,
                    ),
                )
                Text(
                    if (r.probeSafe != null) "探测结果：建议并发 ${r.probeSuggest ?: "—"} / 安全 ${r.probeSafe}"
                    else "当前最优建议：未探测（可在「自动调节与临界点探测」运行真实探测）",
                    color = PgDim,
                    fontSize = 12.sp,
                )
            }
            CardDivider()
            Row(
                Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text(
                    "无限制并发",
                    color = if (locked) PgMute else PgText,
                    fontSize = 15.sp,
                    modifier = Modifier.weight(1f),
                )
                LrSwitch(checked = unlimited, enabled = !locked) { unlimited = it }
            }
        }
        Text(
            (if (locked) "自动调节已开启，当前只读置灰。" else "编译 -j / 下载连接 / AI 请求并发通用。") +
                if (r.nproc > 0) " 当前 CPU 核数：${r.nproc}" else "",
            color = PgMute,
            fontSize = 11.5.sp,
            lineHeight = 17.sp,
        )
        Button(
            onClick = { ops.applyConc(draft, unlimited) },
            enabled = !locked && !concBusy,
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(999.dp),
            colors = ButtonDefaults.buttonColors(containerColor = PgAccent, contentColor = Color.White),
        ) { Text("应用并发", fontSize = 13.5.sp, fontWeight = FontWeight.SemiBold) }
        Button(
            onClick = {
                draft = 8
                unlimited = false
                ops.applyConc(8, false)
            },
            enabled = !locked && !concBusy,
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(999.dp),
            colors = ButtonDefaults.buttonColors(containerColor = PgCard2, contentColor = Color.White),
        ) { Text("恢复默认并应用（8）", fontSize = 13.5.sp) }
    }
}

// ---------------------------------------------------------------------------- 缓存加速

private data class CacheRow(
    val name: String,
    val bytes: Long?,
    val on: Boolean,
    val enabled: Boolean = true,
    val onToggle: (Boolean) -> Unit,
    val onClear: () -> Unit,
)

@Composable
private fun CachePage(state: LinrenHomeState) {
    val ops = state.ops
    LaunchedEffect(Unit) {
        ops.refreshRuntime()
        ops.refreshCache()
    }
    val r = ops.runtime
    val c = ops.cache
    val cacheBusy = ops.isBusy("cache")
    DetailScaffold(
        "缓存加速",
        onBack = { state.settingsDetail = null },
        trailing = { MiniButton("刷新") { ops.refreshCache(); ops.refreshRuntime() } },
    ) {
        val rows = listOf(
            CacheRow(
                name = "ccache 编译缓存", bytes = c.ccache, on = r.ccacheOn,
                enabled = !cacheBusy && !r.ccacheInstalling,
                onToggle = { ops.setCcache(it) }, onClear = { ops.clearCcache() },
            ),
            CacheRow(
                name = "tmpfs 内存盘", bytes = c.tmpfs, on = r.tmpfsOn,
                enabled = !cacheBusy,
                onToggle = { ops.setTmpfs(it) }, onClear = { ops.clearTmpCache() },
            ),
            CacheRow(
                name = "下载缓存", bytes = c.dlCache, on = r.dlCacheOn,
                enabled = !cacheBusy,
                onToggle = { ops.setDlCache(it) }, onClear = { ops.clearDlCache() },
            ),
        )
        SettingCard {
            rows.forEachIndexed { idx, item ->
                if (idx > 0) CardDivider()
                Row(
                    Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(Modifier.weight(1f)) {
                        Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                            Text(item.name, color = PgText, fontSize = 15.sp, fontWeight = FontWeight.Medium)
                            Dot(if (item.bytes != null) PgBlue else PgGray, 7)
                        }
                        Spacer(Modifier.height(2.dp))
                        Text(
                            "已占用：${fmtBytesShort(item.bytes)}",
                            color = PgDim,
                            fontSize = 12.sp,
                            fontFamily = FontFamily.Monospace,
                        )
                    }
                    Box(
                        Modifier.clip(RoundedCornerShape(999.dp)).background(PgCard3)
                            .clickable(enabled = item.enabled) { item.onClear() }
                            .padding(horizontal = 10.dp, vertical = 5.dp),
                    ) { Text("清理", color = Color.White, fontSize = 11.5.sp) }
                    Spacer(Modifier.width(8.dp))
                    LrSwitch(checked = item.on, enabled = item.enabled) { v -> item.onToggle(v) }
                }
            }
        }
        if (r.ccacheInstalling) {
            Text(
                "ccache 正在后台安装，完成后会自动开启；期间可以继续操作其他设置。",
                color = Color(0xFFF59E0B),
                fontSize = 12.sp,
                lineHeight = 18.sp,
            )
        } else if (r.ccacheError.isNotBlank()) {
            Text("ccache 未开启：${r.ccacheError}", color = Color(0xFFFDA4AF), fontSize = 12.sp, lineHeight = 18.sp)
        }
        Text(
            "开关会写入运行环境并应用到后续命令；占用统计来自真实缓存目录。",
            color = PgMute,
            fontSize = 11.5.sp,
            lineHeight = 17.sp,
        )
    }
}

// ---------------------------------------------------------------------------- 自动调节与临界点探测

@Composable
private fun AutoPage(state: LinrenHomeState) {
    val ops = state.ops
    LaunchedEffect(Unit) { ops.refreshRuntime() }
    val r = ops.runtime
    DetailScaffold("自动调节与临界点探测", onBack = { state.settingsDetail = null }) {
        SettingCard {
            Row(
                Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(Modifier.weight(1f)) {
                    Text("自动调节", color = PgText, fontSize = 15.sp, fontWeight = FontWeight.Medium)
                    Text("开启时性能档位与并发数只读置灰", color = PgDim, fontSize = 12.sp)
                }
                LrSwitch(checked = r.autoMode, enabled = !ops.isBusy("auto", "probe")) { ops.setAuto(it) }
            }
            CardDivider()
            Row(
                Modifier.fillMaxWidth()
                    .clickable(enabled = !ops.isBusy("undo")) { ops.undoRuntime() }
                    .padding(horizontal = 16.dp, vertical = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Text("撤销上次配置", color = PgText, fontSize = 15.sp, modifier = Modifier.weight(1f))
                Dot(PgBlue, 8)
            }
        }
        SettingCard {
            Column(
                Modifier.fillMaxWidth().padding(16.dp),
                verticalArrangement = Arrangement.spacedBy(8.dp),
            ) {
                Text("上次结果：${r.probeResult}", color = Color(0xFFD4D4D8), fontSize = 13.sp, lineHeight = 18.sp)
                Box(
                    Modifier.fillMaxWidth().clip(RoundedCornerShape(12.dp)).background(Color(0xFF18181B))
                        .padding(horizontal = 12.dp, vertical = 9.dp),
                ) {
                    Text(
                        "状态：${r.probeStatus}" + if (r.probeTs.isNotBlank()) " · ${r.probeTs}" else "",
                        color = PgDim,
                        fontSize = 12.sp,
                        fontFamily = FontFamily.Monospace,
                    )
                }
                if (r.probeSuggest != null || r.probeSafe != null) {
                    Text(
                        "建议并发 ${r.probeSuggest ?: "—"} / 安全 ${r.probeSafe ?: "—"}",
                        color = PgDim,
                        fontSize = 12.sp,
                        fontFamily = FontFamily.Monospace,
                    )
                }
                Row(Modifier.fillMaxWidth(), horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                    AutoButton("开始探测", Modifier.weight(1f), enabled = !ops.isBusy("auto", "probe"), bg = PgBlue) { ops.runProbe() }
                    AutoButton("中止", Modifier.weight(1f), enabled = true, bg = Color(0xFFEF4444)) { ops.cancelProbe() }
                    AutoButton("回滚", Modifier.weight(1f), enabled = !ops.isBusy("undo"), bg = PgCard3) { ops.undoRuntime() }
                    AutoButton("刷新状态", Modifier.weight(1f), enabled = true, bg = Color(0xFF2C2D32)) { ops.refreshRuntime() }
                }
                if (ops.isBusy("probe", "auto")) {
                    Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(6.dp)) {
                        Dot(PgBlue, 6)
                        Text("正在执行，可能耗时数十秒…", color = PgDim, fontSize = 11.sp)
                    }
                }
            }
        }
        Text(
            "探测在 guest 内执行真实压测（32MB 写盘 / CPU 压缩 / 内存可用量估算）；「回滚」与「撤销上次配置」会恢复上一次运行配置。",
            color = PgMute,
            fontSize = 11.5.sp,
            lineHeight = 17.sp,
        )
    }
}

// ---------------------------------------------------------------------------- 自愈规则

@Composable
private fun HealPage(state: LinrenHomeState) {
    val ops = state.ops
    LaunchedEffect(Unit) { ops.refreshRuntime() }
    val r = ops.runtime
    val rules = listOf(
        Triple("RULE-MEM-PRESSURE", "内存压力降级", "待检查"),
        Triple("RULE-HIGH-PRESSURE", "持续高位临界提示", "待检查"),
        Triple("RULE-TASK-STALL", "任务停滞（AI 任务心跳）", "待检查"),
        Triple("RULE-TASK-OOM", "OOM 痕迹检测", "待检查"),
    )
    DetailScaffold("自愈规则", onBack = { state.settingsDetail = null }) {
        SettingCard {
            rules.forEachIndexed { idx, (id, name, fallback) ->
                if (idx > 0) CardDivider()
                val status = r.heal[id] ?: fallback
                val enabled = r.healEnabled[id] ?: (id != "RULE-TASK-STALL")
                Row(
                    Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 11.dp),
                    verticalAlignment = Alignment.CenterVertically,
                ) {
                    Column(Modifier.weight(1f)) {
                        Text(name, color = PgText, fontSize = 14.sp, fontWeight = FontWeight.Medium)
                        Spacer(Modifier.height(2.dp))
                        Text(
                            "$id · $status",
                            color = PgDim,
                            fontSize = 11.5.sp,
                            fontFamily = FontFamily.Monospace,
                            lineHeight = 16.sp,
                        )
                    }
                    Dot(if (enabled) PgGreen else PgGray, 8)
                }
            }
        }
        Button(
            onClick = { ops.healCheck() },
            enabled = !ops.isBusy("heal"),
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(999.dp),
            colors = ButtonDefaults.buttonColors(containerColor = PgBlue, contentColor = Color.White),
        ) { Text(if (ops.isBusy("heal")) "正在检查…" else "立即自愈检查", fontSize = 13.5.sp, fontWeight = FontWeight.SemiBold) }
        Box(
            Modifier.fillMaxWidth().clip(RoundedCornerShape(16.dp)).background(PgCard).padding(14.dp),
        ) {
            Text(
                "降级顺序：降并发 → 降性能档位 → 清理非必要缓存。检查结果来自 guest 内 /api/runtime/heal。",
                color = Color(0xFFD4D4D8),
                fontSize = 12.5.sp,
                lineHeight = 19.sp,
            )
        }
    }
}

// ---------------------------------------------------------------------------- 联网与搜索

@Composable
private fun ServicesPage(state: LinrenHomeState) {
    val ops = state.ops
    LaunchedEffect(Unit) { ops.loadServices() }
    var searchOn by remember { mutableStateOf(true) }
    var endpoint by remember { mutableStateOf("") }
    var ghToken by remember { mutableStateOf("") }
    var ghPrefer by remember { mutableStateOf(true) }
    var loadedOnce by remember { mutableStateOf(false) }
    LaunchedEffect(ops.services.loaded) {
        if (ops.services.loaded) {
            val s = ops.services
            searchOn = s.searchOn
            endpoint = s.searchEndpoint
            ghToken = s.githubToken
            ghPrefer = s.githubPrefer
            loadedOnce = true
        }
    }
    DetailScaffold("联网与搜索", onBack = { state.settingsDetail = null }) {
        if (!loadedOnce) Text("正在读取联网配置…", color = PgMute, fontSize = 12.sp)
        Text(
            "搜索开关与自定义 endpoint 直接作用于 AI 的搜索工具；GitHub Token 用于提高配额，镜像优先决定拉取顺序。",
            color = PgDim,
            fontSize = 12.5.sp,
            lineHeight = 18.sp,
        )
        SettingCard {
            Row(
                Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(Modifier.weight(1f)) {
                    Text("联网搜索", color = Color(0xFFD4D4D8), fontSize = 13.sp)
                    Text("关闭后 AI 搜索工具会提示已关闭", color = PgMute, fontSize = 11.sp)
                }
                LrSwitch(checked = searchOn, enabled = loadedOnce) { searchOn = it }
            }
            CardDivider()
            Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp)) {
                Text("搜索 endpoint（可选，支持 {query} 占位符）", color = PgDim, fontSize = 12.sp)
                Spacer(Modifier.height(6.dp))
                LrTextField(endpoint, { endpoint = it }, placeholder = "留空使用内置双通道", mono = true)
            }
            CardDivider()
            Column(Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp)) {
                Text("GitHub Token（可选，提高 API 配额）", color = PgDim, fontSize = 12.sp)
                Spacer(Modifier.height(6.dp))
                LrTextField(ghToken, { ghToken = it }, placeholder = "ghp_...", mono = true, password = true)
            }
            CardDivider()
            Row(
                Modifier.fillMaxWidth().padding(horizontal = 16.dp, vertical = 12.dp),
                verticalAlignment = Alignment.CenterVertically,
            ) {
                Column(Modifier.weight(1f)) {
                    Text("优先使用 GitHub 镜像", color = Color(0xFFD4D4D8), fontSize = 13.sp)
                    Text("开启时先走镜像再回源站", color = PgMute, fontSize = 11.sp)
                }
                LrSwitch(checked = ghPrefer, enabled = loadedOnce) { ghPrefer = it }
            }
        }
        Button(
            onClick = { ops.saveServices(searchOn, endpoint, ghToken, ghPrefer) },
            enabled = loadedOnce && !ops.isBusy("services-save"),
            modifier = Modifier.fillMaxWidth(),
            shape = RoundedCornerShape(999.dp),
            colors = ButtonDefaults.buttonColors(containerColor = PgAccent, contentColor = Color.White),
        ) { Text("保存联网配置", fontSize = 13.5.sp, fontWeight = FontWeight.SemiBold) }
    }
}

// ---------------------------------------------------------------------------- 关于

@Composable
private fun AboutPage(state: LinrenHomeState) {
    DetailScaffold("关于 LinRen 终端", onBack = { state.settingsDetail = null }) {
        SettingCard {
            Column(
                Modifier.fillMaxWidth().padding(18.dp),
                verticalArrangement = Arrangement.spacedBy(12.dp),
            ) {
                Row(verticalAlignment = Alignment.CenterVertically, horizontalArrangement = Arrangement.spacedBy(12.dp)) {
                    Box(
                        Modifier.size(44.dp).clip(RoundedCornerShape(12.dp)).background(Color(0xFF1E3A5F)),
                        contentAlignment = Alignment.Center,
                    ) {
                        Text("LR", color = Color(0xFF60A5FA), fontSize = 14.sp, fontWeight = FontWeight.Bold, fontFamily = FontFamily.Monospace)
                    }
                    Column {
                        Text("LinRen 终端", color = PgText, fontSize = 16.sp, fontWeight = FontWeight.SemiBold)
                        Text("v${BuildConfig.VERSION_NAME} · 由 linren 与 WorkBuddy 共同创作", color = PgDim, fontSize = 12.sp)
                    }
                }
                AboutLine(
                    "它是什么：",
                    "Android 手机本地 AI 终端（arm64，Android 8.0+）。把对话、终端命令、Linux 环境、文件工作区、网页预览与 APK 封装全部装在手机里，不依赖电脑、Termux、外部网页服务或 root。",
                )
                AboutLine(
                    "完整功能：",
                    "① 本地 AI 对话与工具循环：OpenAI 兼容接口（DeepSeek、硅基流动等），支持流式思考/正文、一次一问、不可逆命令审批、停止/继续与断点续跑、上下文压缩、工具结果分级与用量明细。\n" +
                    "② 设备内 APK 封装：内置 linren_apk_builder，HTML/JS 项目可直接签名生成可安装 APK；工具链按需安装并长期复用。\n" +
                    "③ 网页/项目预览与自测：WebView 按真机视口渲染，JS 报错、权限拒绝、布局溢出自动回传并修复。\n" +
                    "④ 内置 Linux 环境：Husk 运行时 + Ubuntu 24.04 rootfs + 离线 Python 3.12，联网后可用 apt/Python/Node.js；x86_64 程序可用 linren-xrun 经 qemu-x86_64 运行。\n" +
                    "⑤ 文件工作区：每个会话独立目录与临时缓存，支持 ZIP/HTML 导入、压缩打包、导出、历史版本恢复、跨会话归属。\n" +
                    "⑥ 联网能力：web_search 与 GitHub 拉取双通道并行、总截止 9 秒、失败 60 秒短缓存。\n" +
                    "⑦ 能力边界可调：轮数/步数/上下文/回灌上限/单轮输出/并行工具数/命令超时/联网配置/存储治理与缓存清理均可在设置中调节并即时生效。",
                )
                AboutLine(
                    "使用明细：",
                    "1) 设置 → AI 与模型配置：填写 Base URL、API Key、模型（可拉取模型/测试连接）。\n" +
                    "2) 新建会话并描述需求；可附加文件或导入 ZIP/HTML 到当前会话工作区。\n" +
                    "3) AI 调用终端、读写文件、预览与联网工具；遇到不可逆命令先询问确认。\n" +
                    "4) 预览页出现问题会回传报告，确认后由 AI 修复；满意后在对话中要求封装 APK。\n" +
                    "5) 任务过长可在设置 → 上限与预算调大并继续；工具卡上可随时停止当前步骤。",
                )
                AboutLine(
                    "实测性能与成本（参考）：",
                    "真机实测：AI 辅助在手机本地生成标准 APK（非 HTML 套壳，真实编译源码与依赖）——约 50 MB 的软件首次封装并自动安装各类依赖约 30 分钟，工具链与依赖复用后第二次约 5 分钟；构建过程内存占用约 800 MB。\n" +
                    "HTML/WebView 套壳 APK：首次总装约 10 分钟，第二次约 3 分钟；纯 HTML 直接封装约 2 分钟。上述一次完整 AI 辅助流程 Token 消耗约 2 元。\n" +
                    "以上为实测参考值，实际耗时与费用随网络、依赖体积、机型及所选模型变化。",
                )
                AboutLine(
                    "空间说明：",
                    "应用本体约 120 MB。认真做非 HTML 的 APK 封装（安装完整构建环境、各类功能代码与插件）建议最多预留约 10 GB；并非必然占用 10 GB，按实际安装内容而定。应用自带压缩与清理能力，一般日常使用与工作通常 1 GB 以内即可。",
                )
                AboutLine(
                    "命名与署名：",
                    "除底层第三方组件（Husk、Ubuntu、AndroidX/Compose 等）保留原名外，应用侧产物与文档统一采用 linren 命名；本版本正式命名为 1.1.0，由 linren 与 WorkBuddy 共同创作。",
                )
            }
        }
    }
}

@Composable
private fun AboutLine(title: String, body: String) {
    Text(
        buildAnnotatedString {
            withStyle(SpanStyle(color = PgText, fontWeight = FontWeight.SemiBold)) { append(title) }
            withStyle(SpanStyle(color = Color(0xFFD4D4D8))) { append(body) }
        },
        fontSize = 13.sp,
        lineHeight = 19.sp,
    )
}
