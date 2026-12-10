package com.scope.scanner.ui.nav

import com.scope.scanner.ui.components.ScopeGlyph

/**
 * 单 Activity 的六个路由（计划书 §7.1 导航图 / §7.2 六个页面）。
 *
 * 约定：
 * - [route] 是 NavHost 的唯一 key，改名等于改深链，必须同步 [ScopeNavHost] 与测试；
 * - [inBottomBar] 决定是否出现在底部导航；「机型与模式」是从首页预设卡推入的二级页，因此不进 tab；
 * - 图标是 [ScopeGlyph] 的 Canvas 字形，不引入 material-icons-extended，避免额外依赖与体积。
 */
enum class ScopeDestination(
    val route: String,
    val label: String,
    val glyph: ScopeGlyph,
    val inBottomBar: Boolean,
) {
    HOME("home", "首页", ScopeGlyph.HOME, true),
    SCAN("scan", "扫码", ScopeGlyph.SCAN, true),
    GALLERY("gallery", "相册", ScopeGlyph.GALLERY, true),
    RESULT("result", "结果", ScopeGlyph.RESULT, true),
    PRESET("preset", "机型与模式", ScopeGlyph.DEVICE, false),
    SETTINGS("settings", "设置", ScopeGlyph.SETTINGS, true),
    ;

    /** 屏幕根节点的语义标签（Compose UI 测试按它定位，不依赖文案）。 */
    val screenTag: String get() = "screen_" + route

    /** 底部导航条目的语义标签。 */
    val tabTag: String get() = "tab_" + route

    companion object {
        /** 冷启动落地页（计划书 §7.1「首页（就绪）」）。 */
        val Start: ScopeDestination get() = HOME

        /** 底部导航条目，顺序即展示顺序。 */
        val BottomBar: List<ScopeDestination> get() = entries.filter { it.inBottomBar }

        /** 路由字符串 → 目的地；未知路由返回 null（不抛错，避免深链把进程打崩）。 */
        fun fromRoute(route: String?): ScopeDestination? = entries.firstOrNull { it.route == route }
    }
}
