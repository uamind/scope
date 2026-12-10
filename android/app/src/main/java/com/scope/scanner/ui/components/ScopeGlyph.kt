package com.scope.scanner.ui.components

import androidx.compose.foundation.Canvas
import androidx.compose.foundation.layout.size
import androidx.compose.material3.LocalContentColor
import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.geometry.CornerRadius
import androidx.compose.ui.geometry.Offset
import androidx.compose.ui.geometry.Size
import androidx.compose.ui.graphics.Color
import androidx.compose.ui.graphics.Path
import androidx.compose.ui.graphics.StrokeCap
import androidx.compose.ui.graphics.StrokeJoin
import androidx.compose.ui.graphics.drawscope.DrawScope
import androidx.compose.ui.graphics.drawscope.Stroke
import androidx.compose.ui.unit.dp
import kotlin.math.PI
import kotlin.math.cos
import kotlin.math.min
import kotlin.math.sin

/**
 * 六屏用到的极简线性图标。
 *
 * 为什么自己画：material-icons-extended 会带上千个矢量图（体积门禁 12 MB，计划书 §9.2），
 * 而这里只需要十来个 24 dp 字形。全部字形都是描边，颜色取 [LocalContentColor]，
 * 因此图标颜色永远来自 MaterialTheme / NavigationBarItem 的 contentColor，不存在写死色值。
 */
enum class ScopeGlyph {
    HOME,
    SCAN,
    GALLERY,
    RESULT,
    DEVICE,
    SETTINGS,
    GLOBE,
    CHECK,
    LOCK,
    SEARCH,
    BACK,
    CHEVRON,
}

/** 画布逻辑坐标系边长（与 Material 图标一致的 24 单位网格）。 */
private const val VIEWPORT: Float = 24f

/** 描边宽度（逻辑单位）。 */
private const val STROKE_UNITS: Float = 2f

/**
 * 画一个字形。
 *
 * @param glyph 字形
 * @param modifier 建议至少给 24.dp 的尺寸；不足时按短边等比缩小
 * @param tint 颜色，默认跟随 [LocalContentColor]（Material3 组件会按选中/禁用态自动提供）
 */
@Composable
fun ScopeGlyphIcon(
    glyph: ScopeGlyph,
    modifier: Modifier = Modifier.size(24.dp),
    tint: Color = LocalContentColor.current,
) {
    Canvas(modifier) {
        val unit = min(size.width, size.height) / VIEWPORT
        if (unit <= 0f) return@Canvas
        val stroke = Stroke(
            width = STROKE_UNITS * unit,
            cap = StrokeCap.Round,
            join = StrokeJoin.Round,
        )
        drawGlyph(glyph, unit, tint, stroke)
    }
}

@Suppress("LongMethod") // 12 个字形集中在一处比拆 12 个文件更好找
private fun DrawScope.drawGlyph(glyph: ScopeGlyph, u: Float, tint: Color, stroke: Stroke) {
    fun point(x: Float, y: Float): Offset = Offset(x * u, y * u)

    fun line(x1: Float, y1: Float, x2: Float, y2: Float) {
        drawLine(
            color = tint,
            start = point(x1, y1),
            end = point(x2, y2),
            strokeWidth = stroke.width,
            cap = StrokeCap.Round,
        )
    }

    fun polyline(vararg points: Pair<Float, Float>) {
        if (points.isEmpty()) return
        val path = Path().apply {
            moveTo(points[0].first * u, points[0].second * u)
            points.drop(1).forEach { (x, y) -> lineTo(x * u, y * u) }
        }
        drawPath(path, tint, style = stroke)
    }

    when (glyph) {
        ScopeGlyph.HOME -> {
            polyline(3.5f to 11f, 12f to 4f, 20.5f to 11f)
            polyline(6f to 10.2f, 6f to 20f, 18f to 20f, 18f to 10.2f)
        }

        ScopeGlyph.SCAN -> {
            polyline(3f to 8f, 3f to 3f, 8f to 3f)
            polyline(16f to 3f, 21f to 3f, 21f to 8f)
            polyline(21f to 16f, 21f to 21f, 16f to 21f)
            polyline(8f to 21f, 3f to 21f, 3f to 16f)
        }

        ScopeGlyph.GALLERY -> {
            drawRoundRect(
                color = tint,
                topLeft = point(3f, 4f),
                size = Size(18f * u, 16f * u),
                cornerRadius = CornerRadius(2.5f * u),
                style = stroke,
            )
            polyline(6.5f to 16.5f, 10f to 11.5f, 13f to 15f, 15.5f to 12.5f, 17.5f to 16.5f)
            drawCircle(
                color = tint,
                radius = 1.3f * u,
                center = point(15.5f, 7.8f),
                style = stroke,
            )
        }

        ScopeGlyph.RESULT -> {
            drawRoundRect(
                color = tint,
                topLeft = point(5f, 3f),
                size = Size(14f * u, 18f * u),
                cornerRadius = CornerRadius(2f * u),
                style = stroke,
            )
            line(8.5f, 9f, 15.5f, 9f)
            line(8.5f, 13f, 15.5f, 13f)
            line(8.5f, 17f, 13f, 17f)
        }

        ScopeGlyph.DEVICE -> {
            drawRoundRect(
                color = tint,
                topLeft = point(7f, 2.5f),
                size = Size(10f * u, 19f * u),
                cornerRadius = CornerRadius(2.5f * u),
                style = stroke,
            )
            line(10.5f, 18.5f, 13.5f, 18.5f)
        }

        ScopeGlyph.SETTINGS -> {
            drawCircle(
                color = tint,
                radius = 3.4f * u,
                center = point(12f, 12f),
                style = stroke,
            )
            repeat(8) { index ->
                val radians = index * 45.0 * PI / 180.0
                val inner = 5.2f
                val outer = 8.6f
                line(
                    12f + (inner * cos(radians)).toFloat(),
                    12f + (inner * sin(radians)).toFloat(),
                    12f + (outer * cos(radians)).toFloat(),
                    12f + (outer * sin(radians)).toFloat(),
                )
            }
        }

        ScopeGlyph.GLOBE -> {
            drawCircle(
                color = tint,
                radius = 8f * u,
                center = point(12f, 12f),
                style = stroke,
            )
            line(4f, 12f, 20f, 12f)
            drawOval(
                color = tint,
                topLeft = point(8.5f, 4f),
                size = Size(7f * u, 16f * u),
                style = stroke,
            )
        }

        ScopeGlyph.CHECK -> polyline(5f to 12.5f, 10f to 17.5f, 19f to 7f)

        ScopeGlyph.LOCK -> {
            drawRoundRect(
                color = tint,
                topLeft = point(4.5f, 10.5f),
                size = Size(15f * u, 10f * u),
                cornerRadius = CornerRadius(2f * u),
                style = stroke,
            )
            drawArc(
                color = tint,
                startAngle = 180f,
                sweepAngle = 180f,
                useCenter = false,
                topLeft = point(8f, 4f),
                size = Size(8f * u, 9f * u),
                style = stroke,
            )
        }

        ScopeGlyph.SEARCH -> {
            drawCircle(
                color = tint,
                radius = 6f * u,
                center = point(10.5f, 10.5f),
                style = stroke,
            )
            line(15f, 15f, 20f, 20f)
        }

        ScopeGlyph.BACK -> polyline(14.5f to 5f, 8f to 12f, 14.5f to 19f)

        ScopeGlyph.CHEVRON -> polyline(9.5f to 6f, 15f to 12f, 9.5f to 18f)
    }
}
