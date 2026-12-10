package com.scope.scanner

import android.app.Application
import com.scope.scanner.app.ScopeGraph

/**
 * 应用入口。
 *
 * 冷启动顺序（计划书 §3.3）：Application.onCreate 只做占位，不阻塞主线程。
 * 依赖容器 [graph] 是懒加载的：真正的重活（解包 assets/spec-seed、读 specs/current、
 * 解析 671 机型、检查 manifest 更新）都由端口在 Dispatchers.IO 上完成，
 * 首帧 UI 只渲染加载态（ScopeUiState 的 spec.isLoading）。
 */
class ScopeApp : Application() {

    /** 应用级依赖（设置 / 记录 / 规格数据 + UA）。 */
    val graph: ScopeGraph by lazy { ScopeGraph.of(this) }

    override fun onCreate() {
        super.onCreate()
    }
}
