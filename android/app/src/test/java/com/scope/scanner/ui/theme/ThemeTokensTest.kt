package com.scope.scanner.ui.theme

import androidx.compose.material3.ColorScheme
import androidx.compose.ui.graphics.Color
import com.scope.scanner.data.ThemeMode
import org.json.JSONObject
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 生成主题 ↔ design/tokens.json 对拍。
 *
 * tokens.json 由 Gradle test resources 直接挂载仓库 design/ 目录（唯一来源，不复制副本），
 * 因此断言的是「生成物 = 令牌」，而不是「生成物 = 生成器自己」。
 * 令牌里的任何颜色改动都会让这里失败，直到重新运行 scripts/build_android_theme.py。
 */
class ThemeTokensTest {

    private val tokens: JSONObject by lazy { loadTokens() }

    @Test
    fun darkSchemeMatchesTokens() {
        assertScheme(themeName = "dark", scheme = ScopeDarkColorScheme)
    }

    @Test
    fun lightSchemeMatchesTokens() {
        assertScheme(themeName = "light", scheme = ScopeLightColorScheme)
    }

    @Test
    fun palettesMatchTokens() {
        assertPalette(themeName = "dark", palette = ScopeDarkPalette)
        assertPalette(themeName = "light", palette = ScopeLightPalette)
    }

    @Test
    fun themesDifferOnBrandColors() {
        assertNotEquals(ScopeDarkColorScheme.primary, ScopeLightColorScheme.primary)
        assertNotEquals(ScopeDarkColorScheme.background, ScopeLightColorScheme.background)
        assertNotEquals(ScopeDarkPalette.appBackground, ScopeLightPalette.appBackground)
    }

    @Test
    fun themeModeDrivesThemeSelection() {
        // 跟随系统：完全由系统深色状态决定
        assertFalse(resolveDarkTheme(ThemeMode.SYSTEM, systemInDarkTheme = false))
        assertTrue(resolveDarkTheme(ThemeMode.SYSTEM, systemInDarkTheme = true))
        // 强制浅色：忽略系统
        assertFalse(resolveDarkTheme(ThemeMode.LIGHT, systemInDarkTheme = false))
        assertFalse(resolveDarkTheme(ThemeMode.LIGHT, systemInDarkTheme = true))
        // 强制深色：忽略系统
        assertTrue(resolveDarkTheme(ThemeMode.DARK, systemInDarkTheme = false))
        assertTrue(resolveDarkTheme(ThemeMode.DARK, systemInDarkTheme = true))
    }

    private fun assertScheme(themeName: String, scheme: ColorScheme) {
        val theme = theme(themeName)
        SCHEME_TOKENS.forEach { (path, read) ->
            assertEquals("themes.$themeName.$path", color(theme, path), read(scheme))
        }
    }

    private fun assertPalette(themeName: String, palette: ScopePalette) {
        val theme = theme(themeName)
        PALETTE_TOKENS.forEach { (path, read) ->
            assertEquals("themes.$themeName.$path", color(theme, path), read(palette))
        }
    }

    private fun theme(name: String): JSONObject =
        tokens.getJSONObject("themes").getJSONObject(name)

    private fun color(theme: JSONObject, path: String): Color {
        var node: Any = theme
        path.split('.').forEach { key ->
            node = (node as JSONObject).get(key)
        }
        return Color(parseHex(node as String))
    }

    private fun parseHex(value: String): Long {
        val digits = value.removePrefix("#")
        return when (digits.length) {
            6 -> 0xFF000000L or digits.toLong(16)
            8 -> digits.substring(6, 8).toLong(16).shl(24) or digits.take(6).toLong(16)
            else -> error("非法色值：$value")
        }
    }

    private fun loadTokens(): JSONObject {
        val stream = javaClass.getResourceAsStream("/tokens.json")
            ?: error(
                "缺少 /tokens.json：确认 app/build.gradle.kts 的 test resources 指向 ../design"
            )
        return JSONObject(stream.bufferedReader().use { it.readText() })
    }

    private companion object {
        /** ColorScheme 槽位 → 令牌路径（与生成器 SCHEME_MAPPING 对齐）。 */
        val SCHEME_TOKENS: List<Pair<String, (ColorScheme) -> Color>> = listOf(
            "accent.base" to { it.primary },
            "accent.on" to { it.onPrimary },
            "accent.soft" to { it.primaryContainer },
            "text.primary" to { it.onPrimaryContainer },
            "accent.hover" to { it.inversePrimary },
            "accent.pressed" to { it.secondary },
            "accent.on" to { it.onSecondary },
            "status_soft.neutral" to { it.secondaryContainer },
            "text.primary" to { it.onSecondaryContainer },
            "status.info" to { it.tertiary },
            "accent.on" to { it.onTertiary },
            "status_soft.info" to { it.tertiaryContainer },
            "status.info" to { it.onTertiaryContainer },
            "bg.base" to { it.background },
            "text.primary" to { it.onBackground },
            "bg.surface" to { it.surface },
            "text.primary" to { it.onSurface },
            "bg.elevated" to { it.surfaceVariant },
            "text.muted" to { it.onSurfaceVariant },
            "accent.base" to { it.surfaceTint },
            "text.primary" to { it.inverseSurface },
            "bg.base" to { it.inverseOnSurface },
            "status.danger" to { it.error },
            "accent.on" to { it.onError },
            "status_soft.danger" to { it.errorContainer },
            "status.danger" to { it.onErrorContainer },
            "border.strong" to { it.outline },
            "border.subtle" to { it.outlineVariant },
            "bg.overlay" to { it.scrim },
            "bg.elevated" to { it.surfaceBright },
            "bg.base" to { it.surfaceDim },
            "bg.base" to { it.surfaceContainerLowest },
            "bg.surface" to { it.surfaceContainerLow },
            "bg.elevated" to { it.surfaceContainer },
            "bg.input" to { it.surfaceContainerHigh },
            "bg.hover" to { it.surfaceContainerHighest },
        )

        /** ScopePalette 字段 → 令牌路径（与生成器 PALETTE_MAPPING 对齐）。 */
        val PALETTE_TOKENS: List<Pair<String, (ScopePalette) -> Color>> = listOf(
            "status.success" to { it.success },
            "status.warning" to { it.warning },
            "status.danger" to { it.danger },
            "status.info" to { it.info },
            "status.neutral" to { it.neutral },
            "status_soft.success" to { it.successSoft },
            "status_soft.warning" to { it.warningSoft },
            "status_soft.danger" to { it.dangerSoft },
            "status_soft.info" to { it.infoSoft },
            "status_soft.neutral" to { it.neutralSoft },
            "status_strong.success" to { it.successStrong },
            "status_strong.danger" to { it.dangerStrong },
            "bg.base" to { it.appBackground },
            "bg.surface" to { it.panelBackground },
            "bg.elevated" to { it.panelElevated },
            "bg.input" to { it.inputBackground },
            "bg.hover" to { it.rowHover },
            "border.subtle" to { it.divider },
            "border.strong" to { it.dividerStrong },
            "border.focus" to { it.focusRing },
            "text.primary" to { it.textDefault },
            "text.muted" to { it.textWeak },
            "text.subtle" to { it.textFaint },
            "table.row_alt" to { it.tableRowAlt },
            "table.row_selected" to { it.tableRowSelected },
            "table.grid" to { it.tableGrid },
            "scrollbar.thumb" to { it.scrollbarThumb },
        )
    }
}
