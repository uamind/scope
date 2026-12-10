/*
 * SCOPE 双主题 · Theme —— 自动生成，请勿手改。
 * 唯一来源：design/tokens.json（v1.0.0）
 * 生成器：uv run python scripts/build_android_theme.py
 * 主题入口：跟随系统 / 浅色 / 深色；禁用 dynamicColor，切换只重组合不重建 Activity。
 */
package com.scope.scanner.ui.theme

import androidx.compose.foundation.isSystemInDarkTheme
import androidx.compose.material3.MaterialTheme
import androidx.compose.runtime.Composable
import androidx.compose.runtime.CompositionLocalProvider
import androidx.compose.runtime.ReadOnlyComposable
import androidx.compose.runtime.staticCompositionLocalOf
import com.scope.scanner.data.ThemeMode

/** 当前主题的品牌令牌；由 [ScopeTheme] 提供，UI 通过 [ScopeColors] 读取。 */
internal val LocalScopePalette = staticCompositionLocalOf { ScopeLightPalette }

/**
 * 主题模式 + 系统深色状态 → 是否使用深色主题。
 *
 * 单独抽成纯函数，便于 JVM 单测覆盖 ThemeMode 的三个分支（不依赖 Compose 运行时）。
 */
internal fun resolveDarkTheme(themeMode: ThemeMode, systemInDarkTheme: Boolean): Boolean =
    when (themeMode) {
        ThemeMode.SYSTEM -> systemInDarkTheme
        ThemeMode.LIGHT -> false
        ThemeMode.DARK -> true
    }

/**
 * SCOPE 双主题入口。
 *
 * - 颜色 100% 来自 design/tokens.json 生成的 ColorScheme，不使用 dynamicColor；
 * - 切换 [themeMode] 只触发重组合，不重建 Activity、无闪屏；
 * - 品牌状态色通过 [ScopeColors] 读取（Material ColorScheme 之外的令牌）。
 */
@Composable
fun ScopeTheme(
    themeMode: ThemeMode = ThemeMode.Default,
    content: @Composable () -> Unit,
) {
    val darkTheme = resolveDarkTheme(themeMode, isSystemInDarkTheme())
    val colorScheme = if (darkTheme) ScopeDarkColorScheme else ScopeLightColorScheme
    val palette = if (darkTheme) ScopeDarkPalette else ScopeLightPalette
    CompositionLocalProvider(LocalScopePalette provides palette) {
        MaterialTheme(
            colorScheme = colorScheme,
            typography = ScopeTypography,
            shapes = ScopeShapes,
            content = content,
        )
    }
}

/** 在 Composable 中读取品牌令牌：ScopeColors.palette.success。 */
internal object ScopeColors {
    val palette: ScopePalette
        @Composable
        @ReadOnlyComposable
        get() = LocalScopePalette.current
}
