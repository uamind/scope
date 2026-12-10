package com.scope.scanner.proxy

import com.scope.scanner.data.ProxyMode as DataProxyMode
import com.scope.scanner.data.ProxySettings

/**
 * 两套代理模型的桥（t26 与 t28 的边界）：
 *
 * - [ProxySettings]（data 包）：设置页/DataStore 的持久化模型，端口可空、凭据用空串表示未填；
 * - [ProxyConfig]（proxy 包）：规格更新/WebView 运行时模型，端口必填、凭据可空、带校验。
 *
 * 只在边界转换一次，避免两边各自解析 host/port 规则。
 */
fun ProxySettings.toProxyConfig(): ProxyConfig = ProxyConfig(
    mode = ProxyMode.fromWire(mode.wire),
    host = host.trim(),
    port = port ?: 0,
    username = username.trim().takeIf { it.isNotEmpty() },
    password = password.takeIf { it.isNotEmpty() },
    wifiOnly = wifiOnly,
)

/** 运行时模型转持久化模型（UI 保存/回显用）。 */
fun ProxyConfig.toProxySettings(): ProxySettings = ProxySettings(
    mode = DataProxyMode.fromWire(mode.wire),
    host = host,
    port = port.takeIf { it in 1..65535 },
    username = username.orEmpty(),
    password = password.orEmpty(),
    wifiOnly = wifiOnly,
)
