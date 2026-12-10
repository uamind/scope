package com.scope.scanner

import android.os.Bundle
import androidx.activity.ComponentActivity
import androidx.activity.compose.setContent
import androidx.activity.enableEdgeToEdge
import com.scope.scanner.ui.ScopeRoot

/**
 * 单 Activity 宿主（计划书 §3.1）：所有页面都是 Compose，不新建 Activity。
 *
 * 六屏导航在 [ScopeRoot] 内接 NavHost（t14），主题由 tokens 生成的 ScopeTheme 注入（t6）。
 * [enableEdgeToEdge] 只做系统栏透明；内容内边距由 Scaffold 的 contentWindowInsets 处理。
 */
class MainActivity : ComponentActivity() {
    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        enableEdgeToEdge()
        setContent {
            ScopeRoot()
        }
    }
}
