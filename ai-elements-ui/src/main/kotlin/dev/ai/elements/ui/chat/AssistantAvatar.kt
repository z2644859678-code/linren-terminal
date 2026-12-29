package dev.ai.elements.ui.chat

import androidx.compose.animation.core.LinearEasing
import androidx.compose.animation.core.animateFloat
import androidx.compose.animation.core.infiniteRepeatable
import androidx.compose.animation.core.rememberInfiniteTransition
import androidx.compose.animation.core.tween
import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.size
import androidx.compose.runtime.Composable
import androidx.compose.runtime.getValue
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.graphics.Brush
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.unit.Dp
import androidx.compose.ui.unit.dp
import kotlin.math.PI
import kotlin.math.cos

/**
 * LinRen 的 AI 头像：蓝紫渐变的瓣状花环 + 中央四角星（参考品牌图重绘）。
 *
 * 不在 Material 图标字体里找形状，纯 Canvas 画出来：任何尺寸都清晰，
 * 低密度屏也不会糊；正在回复时只有外圈花环缓慢旋转，中央星保持挺拔。
 * 作为每条 AI 回复的常驻头像使用（思考中/输出中/完成后都在），不再转两圈就消失。
 */
private val AvatarCyan = Color(0xFF67D8FF)
private val AvatarSky = Color(0xFF3FA9FF)
private val AvatarBlue = Color(0xFF4F7DFF)
private val AvatarViolet = Color(0xFF9B5BFF)
private val AvatarDeep = Color(0xFF141B4D)

@Composable
fun AssistantAvatar(
    active: Boolean,
    modifier: Modifier = Modifier,
    size: Dp = 28.dp,
) {
    val spin = if (active) {
        val transition = rememberInfiniteTransition(label = "assistant-avatar")
        val angle by transition.animateFloat(
            initialValue = 0f,
            targetValue = 360f,
            animationSpec = infiniteRepeatable(tween(7000, easing = LinearEasing)),
            label = "assistant-avatar-spin",
        )
        angle
    } else {
        0f
    }
    Canvas(modifier.size(size)) {
        drawLinrenMark(spin)
    }
}

private fun DrawScope.drawLinrenMark(rotationDeg: Float) {
    val c = center
    val r = size.minDimension / 2f

    // 外发光
    drawCircle(
        brush = Brush.radialGradient(
            colors = listOf(
                AvatarSky.copy(alpha = 0.30f),
                AvatarBlue.copy(alpha = 0.12f),
                Color.Transparent,
            ),
            center = c,
            radius = r,
        ),
        radius = r,
        center = c,
    )

    // 外层花瓣（10 瓣），蓝→紫→蓝的扫描渐变
    val outer = scallopPath(c, r * 0.94f, lobes = 10, depth = 0.14f, rotationDeg = rotationDeg)
    drawPath(
        path = outer,
        brush = Brush.sweepGradient(
            colors = listOf(AvatarCyan, AvatarSky, AvatarBlue, AvatarViolet, AvatarBlue, AvatarSky, AvatarCyan),
            center = c,
        ),
    )
    drawPath(
        path = outer,
        color = AvatarCyan.copy(alpha = 0.35f),
        style = Stroke(width = r * 0.035f),
    )

    // 中层花瓣（8 瓣，反向慢转）
    val mid = scallopPath(c, r * 0.72f, lobes = 8, depth = 0.11f, rotationDeg = -rotationDeg * 1.3f + 12f)
    drawPath(
        path = mid,
        brush = Brush.sweepGradient(
            colors = listOf(
                AvatarSky.copy(alpha = 0.92f),
                AvatarBlue.copy(alpha = 0.96f),
                AvatarViolet.copy(alpha = 0.92f),
                AvatarBlue.copy(alpha = 0.96f),
                AvatarSky.copy(alpha = 0.92f),
            ),
            center = c,
        ),
    )
    drawPath(
        path = mid,
        color = AvatarCyan.copy(alpha = 0.40f),
        style = Stroke(width = r * 0.028f),
    )

    // 内核圆盘
    drawCircle(
        brush = Brush.radialGradient(
            colors = listOf(Color(0xFF3648A8), AvatarDeep),
            center = c,
            radius = r * 0.56f,
        ),
        radius = r * 0.56f,
        center = c,
    )
    drawCircle(
        color = AvatarCyan.copy(alpha = 0.45f),
        radius = r * 0.56f,
        center = c,
        style = Stroke(width = r * 0.03f),
    )

    // 中央四角星
    val starRadius = r * 0.42f
    val star = sparklePath(c, starRadius, waist = 0.17f)
    drawPath(
        path = star,
        brush = Brush.radialGradient(
            colors = listOf(Color.White, Color(0xFFCFF3FF), AvatarCyan, AvatarBlue),
            center = c,
            radius = starRadius,
        ),
    )

    // 两颗小星（右上 / 左下）
    drawSparkle(Offset(c.x + r * 0.42f, c.y - r * 0.34f), r * 0.15f)
    drawSparkle(Offset(c.x - r * 0.40f, c.y + r * 0.36f), r * 0.11f)
}

private fun DrawScope.drawSparkle(center: Offset, radius: Float) {
    drawCircle(
        brush = Brush.radialGradient(
            colors = listOf(Color.White.copy(alpha = 0.55f), Color.Transparent),
            center = center,
            radius = radius * 1.8f,
        ),
        radius = radius * 1.8f,
        center = center,
    )
    drawPath(
        path = sparklePath(center, radius, waist = 0.18f),
        color = Color.White.copy(alpha = 0.96f),
    )
}

/** 瓣状花环轮廓：r(θ) = radius * (1 - depth * (0.5 - 0.5*cos(lobes*θ)))。 */
private fun scallopPath(
    center: Offset,
    radius: Float,
    lobes: Int,
    depth: Float,
    rotationDeg: Float,
): Path {
    val path = Path()
    val steps = 120
    val rot = rotationDeg * (PI / 180.0)
    for (i in 0..steps) {
        val theta = 2.0 * PI * i / steps
        val wave = 0.5 - 0.5 * cos(lobes * theta)
        val rr = radius * (1.0 - depth * wave)
        val x = center.x + (rr * cos(theta + rot)).toFloat()
        val y = center.y + (rr * kotlin.math.sin(theta + rot)).toFloat()
        if (i == 0) path.moveTo(x, y) else path.lineTo(x, y)
    }
    path.close()
    return path
}

/** 四角星：四边向内凹，中心饱满。 */
private fun sparklePath(center: Offset, radius: Float, waist: Float): Path {
    val w = radius * waist
    val path = Path()
    path.moveTo(center.x, center.y - radius)
    path.quadraticBezierTo(center.x + w, center.y - w, center.x + radius, center.y)
    path.quadraticBezierTo(center.x + w, center.y + w, center.x, center.y + radius)
    path.quadraticBezierTo(center.x - w, center.y + w, center.x - radius, center.y)
    path.quadraticBezierTo(center.x - w, center.y - w, center.x, center.y - radius)
    path.close()
    return path
}
