package com.scope.scanner.spec

import org.junit.Assert.assertEquals
import org.junit.Assert.assertNull
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * [JsonParser] 的收严行为契约：manifest 的坏数据靠这层兜住。
 * （Kotlin 原始字符串不处理转义，所以 JSON 里的 \n / \" 会原样传给解析器。）
 */
class JsonParserTest {

    @Test
    fun parsesNestedDocument() {
        val json = """
            {"a": [1, 2.5, true, null], "b": {"c": "文本", "d": "line\nbreak"}}
        """.trimIndent()
        val root = JsonParser.parse(json) as JsonObject
        val array = root["a"] as JsonArray
        assertEquals(4, array.items.size)
        assertEquals(1, (array[0] as JsonNumber).intOrNull)
        assertEquals("2.5", (array[1] as JsonNumber).raw)
        assertEquals(true, (array[2] as JsonBoolean).value)
        assertEquals(JsonNull, array[3])
        val nested = root["b"] as JsonObject
        assertEquals("文本", (nested["c"] as JsonString).value)
        assertEquals("line\nbreak", (nested["d"] as JsonString).value)
    }

    @Test
    fun decodesEscapesAndUnicode() {
        val json = """{"s": "\u4e2d\u6587 \/ \"q\" \\ \n"}"""
        val root = JsonParser.parse(json) as JsonObject
        assertEquals("中文 / \"q\" \\ \n", (root["s"] as JsonString).value)
    }

    @Test
    fun rejectsTrailingComma() {
        assertThrows(JsonParseException::class.java) { JsonParser.parse("""{"a": 1,}""") }
    }

    @Test
    fun rejectsDuplicateKeys() {
        val error = assertThrows(JsonParseException::class.java) {
            JsonParser.parse("""{"a": 1, "a": 2}""")
        }
        assertTrue(error.message!!.contains("重复"))
    }

    @Test
    fun rejectsUnquotedKeysAndSingleQuotes() {
        assertThrows(JsonParseException::class.java) { JsonParser.parse("""{a: 1}""") }
        assertThrows(JsonParseException::class.java) { JsonParser.parse("""{'a': 1}""") }
    }

    @Test
    fun rejectsInvalidNumbers() {
        listOf(
            """{"a": 01}""",
            """{"a": 1.}""",
            """{"a": NaN}""",
            """{"a": -}""",
            """{"a": 1e}""",
        ).forEach { json ->
            assertThrows("应拒绝 $json", JsonParseException::class.java) { JsonParser.parse(json) }
        }
    }

    @Test
    fun rejectsUnescapedControlCharacterInString() {
        val json = "{\"a\": \"\u0001\"}"
        assertThrows(JsonParseException::class.java) { JsonParser.parse(json) }
    }

    @Test
    fun rejectsTrailingContentAndUnterminatedString() {
        assertThrows(JsonParseException::class.java) { JsonParser.parse("""{"a": 1} x""") }
        assertThrows(JsonParseException::class.java) { JsonParser.parse("""{"a": "oops}""") }
    }

    @Test
    fun rejectsTooDeepNesting() {
        val depth = JsonParser.MAX_DEPTH + 2
        val json = "[".repeat(depth) + "]".repeat(depth)
        assertThrows(JsonParseException::class.java) { JsonParser.parse(json) }
    }

    @Test
    fun acceptsBom() {
        val json = "\uFEFF" + """{"a": 1}"""
        assertEquals(1, ((JsonParser.parse(json) as JsonObject)["a"] as JsonNumber).intOrNull)
    }

    @Test
    fun numberAccessorsRejectNonIntegerLiterals() {
        val root = JsonParser.parse("""{"a": 1.0, "b": 1e3, "c": 42}""") as JsonObject
        assertNull((root["a"] as JsonNumber).intOrNull)
        assertNull((root["b"] as JsonNumber).intOrNull)
        assertEquals(42, (root["c"] as JsonNumber).intOrNull)
    }

    @Test
    fun emptyContainersParse() {
        val root = JsonParser.parse("""{"a": {}, "b": []}""") as JsonObject
        assertTrue((root["a"] as JsonObject).fields.isEmpty())
        assertTrue((root["b"] as JsonArray).items.isEmpty())
    }
}
