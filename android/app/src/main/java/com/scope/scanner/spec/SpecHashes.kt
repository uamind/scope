package com.scope.scanner.spec

import java.io.File
import java.io.FileInputStream
import java.security.MessageDigest
import java.util.Locale

/** 内部摘要工具：sha256 对原始字节（§4.3），模型分片额外按行数抽查 records（防截断）。 */
internal object SpecHashes {

    fun sha256(bytes: ByteArray): String =
        MessageDigest.getInstance("SHA-256").digest(bytes).toHex()

    fun sha256(file: File): String {
        val digest = MessageDigest.getInstance("SHA-256")
        FileInputStream(file).use { input ->
            val buffer = ByteArray(64 * 1024)
            while (true) {
                val read = input.read(buffer)
                if (read < 0) break
                digest.update(buffer, 0, read)
            }
        }
        return digest.digest().toHex()
    }

    /** jsonl 的非空行数；用于 `files[].records` 抽查。 */
    fun nonBlankLines(bytes: ByteArray): Int {
        var count = 0
        var hasContent = false
        for (byte in bytes) {
            val char = (byte.toInt() and 0xFF).toChar()
            if (char == '\n') {
                if (hasContent) count++
                hasContent = false
            } else if (!char.isWhitespace()) {
                hasContent = true
            }
        }
        if (hasContent) count++
        return count
    }

    private fun ByteArray.toHex(): String = joinToString("") { byte -> String.format(Locale.ROOT, "%02x", byte.toInt() and 0xFF) }
}
