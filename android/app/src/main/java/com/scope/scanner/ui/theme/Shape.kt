/*
 * SCOPE 双主题 · Shape —— 自动生成，请勿手改。
 * 唯一来源：design/tokens.json（v1.0.0）
 * 生成器：uv run python scripts/build_android_theme.py
 * 圆角全部来自令牌 radius 组：sm/md/lg。
 */

package com.scope.scanner.ui.theme

import androidx.compose.foundation.shape.RoundedCornerShape
import androidx.compose.material3.Shapes
import androidx.compose.ui.unit.dp

/** Material 3 Shapes 映射：extraSmall/small=radius.sm，medium=radius.md，large/extraLarge=radius.lg。 */
internal val ScopeShapes = Shapes(
    extraSmall = RoundedCornerShape(7.dp),
    small = RoundedCornerShape(7.dp),
    medium = RoundedCornerShape(10.dp),
    large = RoundedCornerShape(16.dp),
    extraLarge = RoundedCornerShape(16.dp),
)
