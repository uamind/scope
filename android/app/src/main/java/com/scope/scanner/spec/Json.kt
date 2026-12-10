package com.scope.scanner.spec

/**
 * 极简严格 JSON 读取器（只读），spec 包内部的唯一 JSON 入口。
 *
 * 为什么不用 `org.json`：Android 的 `org.json` 在 JVM 单测里只是空壳（未接 Robolectric 时
 * 构造/取值直接抛 `RuntimeException("Stub!")`），而 manifest 解析恰恰是最需要单测覆盖的一层。
 * kotlinx.serialization 会拉进编译器插件与额外依赖，对 7 KB 的 manifest 不划算。
 * 这里手写约 200 行递归下降：零依赖、纯 JVM 可测，行为比 `org.json` 更收严。
 *
 * 收严点（都有单测）：拒绝注释、单引号键、尾逗号、`NaN`/`Infinity`、数字前导零、
 * 字符串里未转义的控制字符、重复的键、超过 [JsonParser.MAX_DEPTH] 层的嵌套、尾随内容。
 *
 * 只负责「文本 → [JsonValue]」；字段语义校验在 [SpecManifestParser]。
 */
sealed interface JsonValue

/** JSON 对象；[fields] 保留输入顺序，重复键在解析阶段就被拒绝。 */
data class JsonObject(val fields: Map<String, JsonValue>) : JsonValue {
    operator fun get(key: String): JsonValue? = fields[key]

    fun contains(key: String): Boolean = fields.containsKey(key)
}

data class JsonArray(val items: List<JsonValue>) : JsonValue {
    operator fun get(index: Int): JsonValue? = items.getOrNull(index)
}

data class JsonString(val value: String) : JsonValue

/**
 * JSON 数字，保留原始字面量（[raw]）。
 *
 * 整数访问器故意不接受 `1.0` / `1e3` 这类写法：manifest 的条数、字节数、版本号都是整数，
 * 用浮点字面量写就是契约错误，应当报出来而不是静默截断。
 */
data class JsonNumber(val raw: String) : JsonValue {
    val intOrNull: Int? get() = raw.toIntOrNull()

    val longOrNull: Long? get() = raw.toLongOrNull()
}

data class JsonBoolean(val value: Boolean) : JsonValue

data object JsonNull : JsonValue

/** 语法错误，[offset] 是出错位置在输入字符串里的下标（便于定位坏 manifest）。 */
class JsonParseException(message: String, val offset: Int) : Exception("$message（偏移 $offset）")

object JsonParser {
    /** 嵌套上限：manifest 只有 3 层，给到 64 是为了防止恶意输入打爆递归栈。 */
    const val MAX_DEPTH: Int = 64

    fun parse(text: String): JsonValue = JsonCursor(text).parseRoot()
}

private class JsonCursor(text: String) {
    private val source: String = text.removePrefix("\uFEFF")

    private var index: Int = 0

    private val atEnd: Boolean get() = index >= source.length

    fun parseRoot(): JsonValue {
        skipWhitespace()
        val value = parseValue(0)
        skipWhitespace()
        if (!atEnd) fail("JSON 结束后仍有多余内容")
        return value
    }

    private fun skipWhitespace() {
        while (index < source.length) {
            when (source[index]) {
                ' ', '\t', '\n', '\r' -> index++
                else -> return
            }
        }
    }

    private fun peek(): Char? = if (index < source.length) source[index] else null

    private fun expect(expected: Char) {
        val actual = peek() ?: fail("期望 '$expected'，实际输入结束")
        if (actual != expected) fail("期望 '$expected'，实际 '$actual'")
        index++
    }

    private fun fail(message: String): Nothing = throw JsonParseException(message, index)

    private fun expectLiteral(literal: String) {
        if (!source.startsWith(literal, index)) fail("期望字面量 '$literal'")
        index += literal.length
    }

    private fun parseValue(depth: Int): JsonValue {
        if (depth > JsonParser.MAX_DEPTH) fail("嵌套层数超过 ${JsonParser.MAX_DEPTH}")
        val ch = peek() ?: fail("期望一个 JSON 值，实际输入结束")
        return when (ch) {
            '{' -> parseObject(depth)
            '[' -> parseArray(depth)
            '"' -> JsonString(parseString())
            't' -> {
                expectLiteral("true")
                JsonBoolean(true)
            }
            'f' -> {
                expectLiteral("false")
                JsonBoolean(false)
            }
            'n' -> {
                expectLiteral("null")
                JsonNull
            }
            else -> if (ch == '-' || ch in '0'..'9') JsonNumber(parseNumber()) else fail("非法字符 '$ch'")
        }
    }

    private fun parseObject(depth: Int): JsonObject {
        expect('{')
        skipWhitespace()
        val fields = LinkedHashMap<String, JsonValue>()
        if (peek() == '}') {
            index++
            return JsonObject(fields)
        }
        while (true) {
            skipWhitespace()
            if (peek() != '"') fail("对象的键必须是字符串")
            val keyOffset = index
            val key = parseString()
            if (fields.containsKey(key)) throw JsonParseException("重复的键 \"$key\"", keyOffset)
            skipWhitespace()
            expect(':')
            skipWhitespace()
            fields[key] = parseValue(depth + 1)
            skipWhitespace()
            when (peek()) {
                ',' -> index++
                '}' -> {
                    index++
                    return JsonObject(fields.toMap())
                }
                else -> fail("对象属性之间缺少 ','，或对象没有闭合")
            }
        }
    }

    private fun parseArray(depth: Int): JsonArray {
        expect('[')
        skipWhitespace()
        val items = ArrayList<JsonValue>()
        if (peek() == ']') {
            index++
            return JsonArray(items)
        }
        while (true) {
            skipWhitespace()
            items += parseValue(depth + 1)
            skipWhitespace()
            when (peek()) {
                ',' -> index++
                ']' -> {
                    index++
                    return JsonArray(items.toList())
                }
                else -> fail("数组元素之间缺少 ','，或数组没有闭合")
            }
        }
    }

    private fun parseString(): String {
        expect('"')
        val builder = StringBuilder()
        while (true) {
            if (atEnd) fail("字符串没有闭合")
            val ch = source[index++]
            when {
                ch == '"' -> return builder.toString()
                ch == '\\' -> {
                    if (atEnd) fail("转义序列不完整")
                    when (val escaped = source[index++]) {
                        '"' -> builder.append('"')
                        '\\' -> builder.append('\\')
                        '/' -> builder.append('/')
                        'b' -> builder.append('\b')
                        'f' -> builder.append('\u000C')
                        'n' -> builder.append('\n')
                        'r' -> builder.append('\r')
                        't' -> builder.append('\t')
                        'u' -> builder.append(parseUnicodeEscape())
                        else -> fail("非法转义 '\\$escaped'")
                    }
                }
                ch < ' ' -> fail("字符串里出现未转义的控制字符 U+${ch.code.toString(16)}")
                else -> builder.append(ch)
            }
        }
    }

    private fun parseUnicodeEscape(): Char {
        if (index + 4 > source.length) fail("\\u 转义需要 4 位十六进制")
        var code = 0
        repeat(4) {
            val digit = hexDigit(source[index++]) ?: fail("\\u 转义里出现非十六进制字符")
            code = code * 16 + digit
        }
        return code.toChar()
    }

    private fun hexDigit(ch: Char): Int? = when (ch) {
        in '0'..'9' -> ch - '0'
        in 'a'..'f' -> ch - 'a' + 10
        in 'A'..'F' -> ch - 'A' + 10
        else -> null
    }

    private fun parseNumber(): String {
        val start = index
        if (peek() == '-') index++
        val first = peek() ?: fail("数字不完整")
        when {
            first == '0' -> index++
            first in '1'..'9' -> {
                index++
                while (index < source.length && source[index] in '0'..'9') index++
            }
            else -> fail("数字格式非法")
        }
        if (index < source.length && source[index] == '.') {
            index++
            if (index >= source.length || source[index] !in '0'..'9') fail("小数点后缺少数字")
            while (index < source.length && source[index] in '0'..'9') index++
        }
        if (index < source.length && (source[index] == 'e' || source[index] == 'E')) {
            index++
            if (index < source.length && (source[index] == '+' || source[index] == '-')) index++
            if (index >= source.length || source[index] !in '0'..'9') fail("指数部分缺少数字")
            while (index < source.length && source[index] in '0'..'9') index++
        }
        return source.substring(start, index)
    }
}
