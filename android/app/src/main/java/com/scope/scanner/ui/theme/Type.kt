/*
 * SCOPE 双主题 · Type —— 自动生成，请勿手改。
 * 唯一来源：design/tokens.json（v1.0.0）
 * 生成器：uv run python scripts/build_android_theme.py
 * 字号 / 行高 / 字重全部来自令牌 font 组；Android 交回系统 sans 字体。
 */

package com.scope.scanner.ui.theme

import androidx.compose.material3.Typography
import androidx.compose.ui.text.TextStyle
import androidx.compose.ui.text.font.FontFamily
import androidx.compose.ui.text.font.FontWeight
import androidx.compose.ui.unit.sp

/** 令牌 font.numeric_variant = tabular-nums 对应的字体特性（数字等宽）。 */
private const val TABULAR_NUMS = "tnum"

/** 令牌字体栈是桌面字体列表；Android 交给系统 sans，跟随系统 CJK 字体。 */
internal val ScopeSansFontFamily = FontFamily.SansSerif

/** 等宽字体：UA 摘要、数据版本号等技术信息。 */
internal val ScopeMonoFontFamily = FontFamily.Monospace

/**
 * Material 3 字体映射（令牌 → 槽位）：
 * - caption 11/16 → labelSmall（weight 400）
 * - body 13/20 → bodyMedium（weight 400）
 * - title 17/26 → titleMedium（weight 600）
 * - display 26/34 → displaySmall（weight 700）
 */
internal val ScopeTypography = Typography(
    labelSmall = TextStyle(
        fontFamily = ScopeSansFontFamily,
        fontWeight = FontWeight(400),
        fontSize = 11.sp,
        lineHeight = 16.sp,
        fontFeatureSettings = TABULAR_NUMS,
    ),
    bodyMedium = TextStyle(
        fontFamily = ScopeSansFontFamily,
        fontWeight = FontWeight(400),
        fontSize = 13.sp,
        lineHeight = 20.sp,
        fontFeatureSettings = TABULAR_NUMS,
    ),
    titleMedium = TextStyle(
        fontFamily = ScopeSansFontFamily,
        fontWeight = FontWeight(600),
        fontSize = 17.sp,
        lineHeight = 26.sp,
        fontFeatureSettings = TABULAR_NUMS,
    ),
    displaySmall = TextStyle(
        fontFamily = ScopeSansFontFamily,
        fontWeight = FontWeight(700),
        fontSize = 26.sp,
        lineHeight = 34.sp,
        fontFeatureSettings = TABULAR_NUMS,
    ),
)
