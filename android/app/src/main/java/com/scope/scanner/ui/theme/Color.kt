/*
 * SCOPE 双主题 · Color —— 自动生成，请勿手改。
 * 唯一来源：design/tokens.json（v1.0.0）
 * 生成器：uv run python scripts/build_android_theme.py
 * 覆盖 Material 3 ColorScheme（深/浅）与品牌状态色 ScopePalette；禁用 dynamicColor。
 */

package com.scope.scanner.ui.theme

import androidx.compose.material3.ColorScheme
import androidx.compose.material3.darkColorScheme
import androidx.compose.material3.lightColorScheme
import androidx.compose.runtime.Immutable
import androidx.compose.ui.graphics.Color

/** 深色主题原始令牌（themes.dark）。 */
internal object ScopeDarkTokens {
    // 背景（bg）
    val bgBase = Color(0xFF0B0E14)
    val bgSurface = Color(0xFF0F131B)
    val bgElevated = Color(0xFF141A24)
    val bgInput = Color(0xFF0B1220)
    val bgHover = Color(0xFF151B26)
    val bgActive = Color(0xFF16233C)
    val bgOverlay = Color(0xFF080A0F)

    // 描边（border）
    val borderSubtle = Color(0xFF1C2230)
    val borderStrong = Color(0xFF2A3547)
    val borderFocus = Color(0xFF2F6FE0)

    // 文本（text）
    val textPrimary = Color(0xFFD7DCE6)
    val textMuted = Color(0xFF7F8A9D)
    val textSubtle = Color(0xFF4D5768)
    val textInverse = Color(0xFF0B0E14)

    // 主色（accent）
    val accentBase = Color(0xFF2F6FE0)
    val accentHover = Color(0xFF3B7CF0)
    val accentPressed = Color(0xFF255BC0)
    val accentSoft = Color(0xFF16263F)
    val accentOn = Color(0xFFFFFFFF)

    // 状态色（status）
    val statusSuccess = Color(0xFF38D39F)
    val statusWarning = Color(0xFFF5B23E)
    val statusDanger = Color(0xFFFF6B6B)
    val statusInfo = Color(0xFF5AA2FF)
    val statusNeutral = Color(0xFF6F7A8D)

    // 状态底色（status_soft）
    val statusSoftSuccess = Color(0xFF0F2019)
    val statusSoftWarning = Color(0xFF22190B)
    val statusSoftDanger = Color(0xFF2A1416)
    val statusSoftInfo = Color(0xFF12213A)
    val statusSoftNeutral = Color(0xFF151B26)

    // 状态强调色（status_strong）
    val statusStrongSuccess = Color(0xFF38D39F)
    val statusStrongDanger = Color(0xFFFF6B6B)

    // 表格（table）
    val tableHeader = Color(0xFF0D1119)
    val tableRow = Color(0xFF0F131B)
    val tableRowAlt = Color(0xFF0D1119)
    val tableRowHover = Color(0xFF151B26)
    val tableRowSelected = Color(0xFF16263F)
    val tableGrid = Color(0xFF1C2230)

    // 滚动条（scrollbar）
    val scrollbarTrack = Color(0xFF0B0E14)
    val scrollbarThumb = Color(0xFF2A3547)
    val scrollbarThumbHover = Color(0xFF3A4557)
}

/** 浅色主题原始令牌（themes.light）。 */
internal object ScopeLightTokens {
    // 背景（bg）
    val bgBase = Color(0xFFF7F8FB)
    val bgSurface = Color(0xFFFFFFFF)
    val bgElevated = Color(0xFFFBFCFF)
    val bgInput = Color(0xFFFFFFFF)
    val bgHover = Color(0xFFF1F4F9)
    val bgActive = Color(0xFFE8EEF8)
    val bgOverlay = Color(0xFFEEF1F7)

    // 描边（border）
    val borderSubtle = Color(0xFFE9ECF3)
    val borderStrong = Color(0xFFD8DFEB)
    val borderFocus = Color(0xFF4F46E5)

    // 文本（text）
    val textPrimary = Color(0xFF1E2433)
    val textMuted = Color(0xFF666D7A)
    val textSubtle = Color(0xFFAAB2C0)
    val textInverse = Color(0xFFFFFFFF)

    // 主色（accent）
    val accentBase = Color(0xFF4F46E5)
    val accentHover = Color(0xFF6366F1)
    val accentPressed = Color(0xFF4338CA)
    val accentSoft = Color(0xFFEEF0FF)
    val accentOn = Color(0xFFFFFFFF)

    // 状态色（status）
    val statusSuccess = Color(0xFF1F8F5F)
    val statusWarning = Color(0xFFB7791F)
    val statusDanger = Color(0xFFCF3B3B)
    val statusInfo = Color(0xFF2563EB)
    val statusNeutral = Color(0xFF8A93A6)

    // 状态底色（status_soft）
    val statusSoftSuccess = Color(0xFFE8F7EF)
    val statusSoftWarning = Color(0xFFFDF4E3)
    val statusSoftDanger = Color(0xFFFDECEC)
    val statusSoftInfo = Color(0xFFEAF1FE)
    val statusSoftNeutral = Color(0xFFF1F4F9)

    // 状态强调色（status_strong）
    val statusStrongSuccess = Color(0xFF17694A)
    val statusStrongDanger = Color(0xFFB83232)

    // 表格（table）
    val tableHeader = Color(0xFFF1F4F9)
    val tableRow = Color(0xFFFFFFFF)
    val tableRowAlt = Color(0xFFF8FAFC)
    val tableRowHover = Color(0xFFF1F4F9)
    val tableRowSelected = Color(0xFFE8EEFE)
    val tableGrid = Color(0xFFE9ECF3)

    // 滚动条（scrollbar）
    val scrollbarTrack = Color(0xFFF7F8FB)
    val scrollbarThumb = Color(0xFFD8DFEB)
    val scrollbarThumbHover = Color(0xFFC3CCDB)
}

/** Material ColorScheme 覆盖不到的语义令牌：状态色、表格、滚动条、文本层级。 */
@Immutable
internal data class ScopePalette(
    val success: Color,
    val warning: Color,
    val danger: Color,
    val info: Color,
    val neutral: Color,
    val successSoft: Color,
    val warningSoft: Color,
    val dangerSoft: Color,
    val infoSoft: Color,
    val neutralSoft: Color,
    val successStrong: Color,
    val dangerStrong: Color,
    val appBackground: Color,
    val panelBackground: Color,
    val panelElevated: Color,
    val inputBackground: Color,
    val rowHover: Color,
    val divider: Color,
    val dividerStrong: Color,
    val focusRing: Color,
    val textDefault: Color,
    val textWeak: Color,
    val textFaint: Color,
    val tableRowAlt: Color,
    val tableRowSelected: Color,
    val tableGrid: Color,
    val scrollbarThumb: Color,
)

/** 深色主题 Material 3 ColorScheme（令牌映射见设计计划书 §7.3）。 */
@Suppress("DEPRECATION")
internal val ScopeDarkColorScheme: ColorScheme = darkColorScheme(
    primary = ScopeDarkTokens.accentBase,
    onPrimary = ScopeDarkTokens.accentOn,
    primaryContainer = ScopeDarkTokens.accentSoft,
    onPrimaryContainer = ScopeDarkTokens.textPrimary,
    inversePrimary = ScopeDarkTokens.accentHover,
    secondary = ScopeDarkTokens.accentPressed,
    onSecondary = ScopeDarkTokens.accentOn,
    secondaryContainer = ScopeDarkTokens.statusSoftNeutral,
    onSecondaryContainer = ScopeDarkTokens.textPrimary,
    tertiary = ScopeDarkTokens.statusInfo,
    onTertiary = ScopeDarkTokens.accentOn,
    tertiaryContainer = ScopeDarkTokens.statusSoftInfo,
    onTertiaryContainer = ScopeDarkTokens.statusInfo,
    background = ScopeDarkTokens.bgBase,
    onBackground = ScopeDarkTokens.textPrimary,
    surface = ScopeDarkTokens.bgSurface,
    onSurface = ScopeDarkTokens.textPrimary,
    surfaceVariant = ScopeDarkTokens.bgElevated,
    onSurfaceVariant = ScopeDarkTokens.textMuted,
    surfaceTint = ScopeDarkTokens.accentBase,
    inverseSurface = ScopeDarkTokens.textPrimary,
    inverseOnSurface = ScopeDarkTokens.bgBase,
    error = ScopeDarkTokens.statusDanger,
    onError = ScopeDarkTokens.accentOn,
    errorContainer = ScopeDarkTokens.statusSoftDanger,
    onErrorContainer = ScopeDarkTokens.statusDanger,
    outline = ScopeDarkTokens.borderStrong,
    outlineVariant = ScopeDarkTokens.borderSubtle,
    scrim = ScopeDarkTokens.bgOverlay,
    surfaceBright = ScopeDarkTokens.bgElevated,
    surfaceDim = ScopeDarkTokens.bgBase,
    surfaceContainerLowest = ScopeDarkTokens.bgBase,
    surfaceContainerLow = ScopeDarkTokens.bgSurface,
    surfaceContainer = ScopeDarkTokens.bgElevated,
    surfaceContainerHigh = ScopeDarkTokens.bgInput,
    surfaceContainerHighest = ScopeDarkTokens.bgHover,
)

/** 深色主题品牌令牌（ScopePalette）。 */
internal val ScopeDarkPalette: ScopePalette = ScopePalette(
    success = ScopeDarkTokens.statusSuccess,
    warning = ScopeDarkTokens.statusWarning,
    danger = ScopeDarkTokens.statusDanger,
    info = ScopeDarkTokens.statusInfo,
    neutral = ScopeDarkTokens.statusNeutral,
    successSoft = ScopeDarkTokens.statusSoftSuccess,
    warningSoft = ScopeDarkTokens.statusSoftWarning,
    dangerSoft = ScopeDarkTokens.statusSoftDanger,
    infoSoft = ScopeDarkTokens.statusSoftInfo,
    neutralSoft = ScopeDarkTokens.statusSoftNeutral,
    successStrong = ScopeDarkTokens.statusStrongSuccess,
    dangerStrong = ScopeDarkTokens.statusStrongDanger,
    appBackground = ScopeDarkTokens.bgBase,
    panelBackground = ScopeDarkTokens.bgSurface,
    panelElevated = ScopeDarkTokens.bgElevated,
    inputBackground = ScopeDarkTokens.bgInput,
    rowHover = ScopeDarkTokens.bgHover,
    divider = ScopeDarkTokens.borderSubtle,
    dividerStrong = ScopeDarkTokens.borderStrong,
    focusRing = ScopeDarkTokens.borderFocus,
    textDefault = ScopeDarkTokens.textPrimary,
    textWeak = ScopeDarkTokens.textMuted,
    textFaint = ScopeDarkTokens.textSubtle,
    tableRowAlt = ScopeDarkTokens.tableRowAlt,
    tableRowSelected = ScopeDarkTokens.tableRowSelected,
    tableGrid = ScopeDarkTokens.tableGrid,
    scrollbarThumb = ScopeDarkTokens.scrollbarThumb,
)

/** 浅色主题 Material 3 ColorScheme（令牌映射见设计计划书 §7.3）。 */
@Suppress("DEPRECATION")
internal val ScopeLightColorScheme: ColorScheme = lightColorScheme(
    primary = ScopeLightTokens.accentBase,
    onPrimary = ScopeLightTokens.accentOn,
    primaryContainer = ScopeLightTokens.accentSoft,
    onPrimaryContainer = ScopeLightTokens.textPrimary,
    inversePrimary = ScopeLightTokens.accentHover,
    secondary = ScopeLightTokens.accentPressed,
    onSecondary = ScopeLightTokens.accentOn,
    secondaryContainer = ScopeLightTokens.statusSoftNeutral,
    onSecondaryContainer = ScopeLightTokens.textPrimary,
    tertiary = ScopeLightTokens.statusInfo,
    onTertiary = ScopeLightTokens.accentOn,
    tertiaryContainer = ScopeLightTokens.statusSoftInfo,
    onTertiaryContainer = ScopeLightTokens.statusInfo,
    background = ScopeLightTokens.bgBase,
    onBackground = ScopeLightTokens.textPrimary,
    surface = ScopeLightTokens.bgSurface,
    onSurface = ScopeLightTokens.textPrimary,
    surfaceVariant = ScopeLightTokens.bgElevated,
    onSurfaceVariant = ScopeLightTokens.textMuted,
    surfaceTint = ScopeLightTokens.accentBase,
    inverseSurface = ScopeLightTokens.textPrimary,
    inverseOnSurface = ScopeLightTokens.bgBase,
    error = ScopeLightTokens.statusDanger,
    onError = ScopeLightTokens.accentOn,
    errorContainer = ScopeLightTokens.statusSoftDanger,
    onErrorContainer = ScopeLightTokens.statusDanger,
    outline = ScopeLightTokens.borderStrong,
    outlineVariant = ScopeLightTokens.borderSubtle,
    scrim = ScopeLightTokens.bgOverlay,
    surfaceBright = ScopeLightTokens.bgElevated,
    surfaceDim = ScopeLightTokens.bgBase,
    surfaceContainerLowest = ScopeLightTokens.bgBase,
    surfaceContainerLow = ScopeLightTokens.bgSurface,
    surfaceContainer = ScopeLightTokens.bgElevated,
    surfaceContainerHigh = ScopeLightTokens.bgInput,
    surfaceContainerHighest = ScopeLightTokens.bgHover,
)

/** 浅色主题品牌令牌（ScopePalette）。 */
internal val ScopeLightPalette: ScopePalette = ScopePalette(
    success = ScopeLightTokens.statusSuccess,
    warning = ScopeLightTokens.statusWarning,
    danger = ScopeLightTokens.statusDanger,
    info = ScopeLightTokens.statusInfo,
    neutral = ScopeLightTokens.statusNeutral,
    successSoft = ScopeLightTokens.statusSoftSuccess,
    warningSoft = ScopeLightTokens.statusSoftWarning,
    dangerSoft = ScopeLightTokens.statusSoftDanger,
    infoSoft = ScopeLightTokens.statusSoftInfo,
    neutralSoft = ScopeLightTokens.statusSoftNeutral,
    successStrong = ScopeLightTokens.statusStrongSuccess,
    dangerStrong = ScopeLightTokens.statusStrongDanger,
    appBackground = ScopeLightTokens.bgBase,
    panelBackground = ScopeLightTokens.bgSurface,
    panelElevated = ScopeLightTokens.bgElevated,
    inputBackground = ScopeLightTokens.bgInput,
    rowHover = ScopeLightTokens.bgHover,
    divider = ScopeLightTokens.borderSubtle,
    dividerStrong = ScopeLightTokens.borderStrong,
    focusRing = ScopeLightTokens.borderFocus,
    textDefault = ScopeLightTokens.textPrimary,
    textWeak = ScopeLightTokens.textMuted,
    textFaint = ScopeLightTokens.textSubtle,
    tableRowAlt = ScopeLightTokens.tableRowAlt,
    tableRowSelected = ScopeLightTokens.tableRowSelected,
    tableGrid = ScopeLightTokens.tableGrid,
    scrollbarThumb = ScopeLightTokens.scrollbarThumb,
)
