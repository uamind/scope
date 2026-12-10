package com.scope.scanner.data

import java.security.MessageDigest
import java.util.Locale

/**
 * 本地摘要工具（只用于「不保留原文」时生成可去重的指纹，§8.1）。
 *
 * 注意：这是**单向哈希**，不用于校验完整性；算法与桌面端导出脚本保持一致（sha256 hex）。
 */
internal object Hashing {

    fun sha256Hex(value: String): String =
        MessageDigest.getInstance("SHA-256")
            .digest(value.toByteArray(Charsets.UTF_8))
            .joinToString("") { byte -> String.format(Locale.ROOT, "%02x", byte.toInt() and 0xFF) }
}
