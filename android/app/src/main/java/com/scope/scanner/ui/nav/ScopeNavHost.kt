package com.scope.scanner.ui.nav

import androidx.compose.runtime.Composable
import androidx.compose.ui.Modifier
import androidx.compose.ui.platform.testTag
import androidx.navigation.NavHostController
import androidx.navigation.compose.NavHost
import androidx.navigation.compose.composable
import com.scope.scanner.ui.screens.GalleryScreen
import com.scope.scanner.ui.screens.HomeScreen
import com.scope.scanner.ui.screens.PresetScreen
import com.scope.scanner.ui.screens.ResultScreen
import com.scope.scanner.ui.screens.ScanScreen
import com.scope.scanner.ui.screens.SettingsScreen
import com.scope.scanner.ui.state.ScopeActions
import com.scope.scanner.ui.state.ScopeUiState

/**
 * 六屏 NavHost（单 Activity）。
 *
 * 路由字符串只在 [ScopeDestination] 里定义一次；这里每个 target 都是薄接线，
 * 屏幕本身只收 [ScopeUiState] + [ScopeActions]，所以可以独立预览/测试。
 *
 * 拆成独立 composable 是为了测试能传入 TestNavHostController 或自建 navController，
 * 不必启动 Activity。
 */
@Composable
fun ScopeNavHost(
    navController: NavHostController,
    uiState: ScopeUiState,
    actions: ScopeActions,
    modifier: Modifier = Modifier,
) {
    NavHost(
        navController = navController,
        startDestination = ScopeDestination.Start.route,
        modifier = modifier,
    ) {
        composable(route = ScopeDestination.HOME.route) {
            HomeScreen(
                uiState = uiState,
                actions = actions,
                modifier = Modifier.testTag(ScopeDestination.HOME.screenTag),
            )
        }
        composable(route = ScopeDestination.SCAN.route) {
            ScanScreen(
                uiState = uiState,
                actions = actions,
                modifier = Modifier.testTag(ScopeDestination.SCAN.screenTag),
            )
        }
        composable(route = ScopeDestination.GALLERY.route) {
            GalleryScreen(
                uiState = uiState,
                actions = actions,
                modifier = Modifier.testTag(ScopeDestination.GALLERY.screenTag),
            )
        }
        composable(route = ScopeDestination.RESULT.route) {
            ResultScreen(
                uiState = uiState,
                actions = actions,
                modifier = Modifier.testTag(ScopeDestination.RESULT.screenTag),
            )
        }
        composable(route = ScopeDestination.PRESET.route) {
            PresetScreen(
                uiState = uiState,
                actions = actions,
                modifier = Modifier.testTag(ScopeDestination.PRESET.screenTag),
            )
        }
        composable(route = ScopeDestination.SETTINGS.route) {
            SettingsScreen(
                uiState = uiState,
                actions = actions,
                modifier = Modifier.testTag(ScopeDestination.SETTINGS.screenTag),
            )
        }
    }
}
