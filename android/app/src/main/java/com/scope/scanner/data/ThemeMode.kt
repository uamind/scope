package com.scope.scanner.data

/**
 * 主题模式（计划书决策摘要 #8）：跟随系统 / 浅色 / 深色。
 *
 * [wire] 是 DataStore 落盘值；UI 层（t6）用它选择由 tokens 生成的两套 ColorScheme。
 */
enum class ThemeMode(val wire: String) {
    SYSTEM("system"),
    LIGHT("light"),
    DARK("dark"),
    ;

    companion object {
        val Default: ThemeMode = SYSTEM

        fun fromWire(value: String?): ThemeMode =
            entries.firstOrNull { it.wire == value } ?: Default
    }
}
