package com.scope.scanner.ui.nav

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 路由表的契约测试（t14 验收：六屏可达、路由唯一）。
 *
 * 这些断言是导航层的「配置文件锁」：任何人加/删/改名路由都会先在这里失败，
 * 而不是等到 App 里点了白屏才发现。
 */
class ScopeDestinationTest {

    @Test
    fun exactlySixDestinationsAreDeclared() {
        assertEquals(6, ScopeDestination.entries.size)
        assertEquals(
            setOf("home", "scan", "gallery", "result", "preset", "settings"),
            ScopeDestination.entries.map { it.route }.toSet(),
        )
    }

    @Test
    fun routesAreUniqueAndNonBlank() {
        val routes = ScopeDestination.entries.map { it.route }
        assertEquals(routes.size, routes.toSet().size)
        assertTrue(routes.all { it.isNotBlank() })
        assertTrue(ScopeDestination.entries.all { it.label.isNotBlank() })
    }

    @Test
    fun startDestinationIsHome() {
        assertEquals(ScopeDestination.HOME, ScopeDestination.Start)
        assertEquals("home", ScopeDestination.Start.route)
    }

    @Test
    fun bottomBarCoversFiveTopLevelScreens() {
        assertEquals(5, ScopeDestination.BottomBar.size)
        assertEquals(
            listOf(
                ScopeDestination.HOME,
                ScopeDestination.SCAN,
                ScopeDestination.GALLERY,
                ScopeDestination.RESULT,
                ScopeDestination.SETTINGS,
            ),
            ScopeDestination.BottomBar,
        )
    }

    @Test
    fun presetIsASecondLevelScreenReachableOutsideBottomBar() {
        val preset = ScopeDestination.PRESET
        assertTrue(!preset.inBottomBar)
        // 二级页仍然必须是 NavHost 里的独立路由，否则首页预设卡点进去就是死路。
        assertEquals("preset", preset.route)
        assertTrue(ScopeDestination.entries.contains(preset))
    }

    @Test
    fun fromRouteRoundTripsAndRejectsUnknown() {
        ScopeDestination.entries.forEach { destination ->
            assertEquals(destination, ScopeDestination.fromRoute(destination.route))
        }
        assertNull(ScopeDestination.fromRoute("nope"))
        assertNull(ScopeDestination.fromRoute(null))
        assertNotNull(ScopeDestination.fromRoute("home"))
    }

    @Test
    fun everyDestinationHasADistinctGlyph() {
        val glyphs = ScopeDestination.entries.map { it.glyph }
        assertEquals(glyphs.size, glyphs.toSet().size)
    }
}
