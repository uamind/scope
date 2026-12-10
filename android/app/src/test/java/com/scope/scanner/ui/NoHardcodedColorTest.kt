package com.scope.scanner.ui

import java.io.File
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 「无硬编码颜色」门禁（t14 验收项）。
 *
 * 规则：com.scope.scanner.ui 下的手写源码只准出现 MaterialTheme.colorScheme.* /
 * ScopeColors.palette.* 这类令牌引用，不准出现：
 * - Color(0xFF...) 之类的十六进制字面量；
 * - Color.White / Color.Black / Color.Transparent 等具名常量；
 * - android.graphics.Color（绕开 Compose 主题的旁路）。
 *
 * 例外：ui/theme/ 是 scripts/build_android_theme.py 从 design/tokens.json 生成的，
 * 那里本来就该有字面色值 —— 第一个测试还会反过来确认扫描器确实能抓到它们，
 * 避免正则写错导致门禁静默通过。
 */
class NoHardcodedColorTest {

    private val uiSourceDir: File = sequenceOf(
        File("src/main/java/com/scope/scanner/ui"),
        File("app/src/main/java/com/scope/scanner/ui"),
    ).firstOrNull { it.isDirectory }
        ?: error("找不到 ui 源码目录，测试工作目录: " + File(".").absolutePath)

    private val themeSourceDir = File(uiSourceDir, "theme")

    private val forbiddenPatterns = listOf(
        "Color(0x 字面量" to Regex("""Color\(\s*0x"""),
        "具名颜色常量" to Regex(
            """Color\.(White|Black|Red|Green|Blue|Gray|LightGray|DarkGray|""" +
                """Yellow|Cyan|Magenta|Transparent)\b""",
        ),
        "android.graphics.Color 旁路" to Regex("""android\.graphics\.Color"""),
    )

    @Test
    fun handwrittenUiSourcesContainNoLiteralColors() {
        val offenders = uiSourceDir.walkTopDown()
            .onEnter { directory -> !directory.name.startsWith(".") }
            .filter { file -> file.isFile && file.extension == "kt" }
            .filterNot { file -> file.parentFile?.name == themeSourceDir.name }
            .sortedBy { it.path }
            .flatMap { file -> scan(file) }
            .toList()

        assertTrue(
            "以下位置出现硬编码颜色，请改成 MaterialTheme.colorScheme / ScopeColors：\n" +
                offenders.joinToString(separator = "\n"),
            offenders.isEmpty(),
        )
    }

    @Test
    fun generatedThemeIsStillTheOnlyLiteralColorSource() {
        assertTrue("缺少生成的主题目录: " + themeSourceDir, themeSourceDir.isDirectory)
        val themeFiles = themeSourceDir.listFiles { file -> file.extension == "kt" }.orEmpty()
        assertTrue("主题目录里没有 kotlin 文件", themeFiles.isNotEmpty())

        val literalHits = themeFiles.flatMap { file -> scan(file) }
        assertTrue(
            "生成的 Color.kt 里应当有字面色值；没有说明门禁正则失效了",
            literalHits.isNotEmpty(),
        )
    }

    private fun scan(file: File): List<String> =
        file.readLines().withIndex().flatMap { (index, line) ->
            forbiddenPatterns
                .filter { (_, pattern) -> pattern.containsMatchIn(line) }
                .map { (name, _) ->
                    file.path + ":" + (index + 1) + " [" + name + "] " + line.trim()
                }
        }
}
