package com.scope.scanner.profile

import com.scope.scanner.spec.JsonArray
import com.scope.scanner.spec.JsonBoolean
import com.scope.scanner.spec.JsonNumber
import com.scope.scanner.spec.JsonObject
import com.scope.scanner.spec.JsonString
import com.scope.scanner.spec.JsonValue
import java.math.BigDecimal
import java.math.RoundingMode
import java.util.Locale

/**
 * UA 合成的只读 JSON 取值助手与数值格式化。
 *
 * 存在的理由：`libs/ua_builder.py` 里大量依赖 Python 的类型判定（`isinstance(value, str)`、
 * `_is_number`）与文本格式（`f"{v:g}"`、`%.8g`、`round()` 的 banker rounding）。
 * Kotlin 侧必须逐位复现这些格式，否则 200 条对拍会在 `GlobalDensityScale`、`Pixel/` 这类
 * 数字段上出现假差异。这里把「Python 语义」集中在一处，便于审阅与单测。
 *
 * 只读、纯函数：不抛 [UaBuildException]（缺字段的判定留在 [UaComposer]，由它决定错误码）。
 */

internal fun JsonValue?.asObjectOrNull(): JsonObject? = this as? JsonObject

internal fun JsonValue?.asArrayOrNull(): JsonArray? = this as? JsonArray

/** 仅 `JsonString` 取值；其它类型（含 null 字面量）返回 null，与 Python `isinstance(str)` 一致。 */
internal fun JsonValue?.asTextOrNull(): String? = (this as? JsonString)?.value

/** `_is_number`：JSON 数字且可解析成有限 double。 */
internal fun JsonValue?.asNumberOrNull(): Double? {
    val raw = (this as? JsonNumber)?.raw ?: return null
    val value = raw.toDoubleOrNull() ?: return null
    return if (value.isFinite()) value else null
}

internal fun JsonObject.objectAt(key: String): JsonObject? = this[key].asObjectOrNull()

internal fun JsonObject.arrayAt(key: String): JsonArray? = this[key].asArrayOrNull()

internal fun JsonObject.textAt(key: String): String? = this[key].asTextOrNull()

internal fun JsonObject.numberAt(key: String): Double? = this[key].asNumberOrNull()

/**
 * `str(value)` 的近似实现，供 `constants` 比对与联动匹配使用。
 *
 * 只覆盖 JSON 里会出现的取值：字符串原样、数字保留字面量、布尔按 Python 拼写、null → "None"。
 */
internal fun jsonValueAsText(value: JsonValue?): String? = when (value) {
    null -> null
    is JsonString -> value.value
    is JsonNumber -> value.raw
    is JsonBoolean -> if (value.value) "True" else "False"
    else -> "None"
}

/**
 * `_text(value, token)` 的取值部分：字符串（非空）原样、数字按 Python 规则格式化，其余返回 null。
 *
 * 空字符串在 Python 侧也是拒绝（`isinstance(value, str) and value`），所以返回 null。
 */
internal fun uaTokenText(value: JsonValue): String? = when (value) {
    is JsonString -> value.value.takeIf { it.isNotEmpty() }
    is JsonNumber -> pythonNumberText(value.raw)
    else -> null
}

/**
 * `int` / `float` 的 Python 文本化：整数原样、浮点用 `f"{v:g}"`（6 位有效数字）。
 *
 * 用原始字面量优先走整数分支，避免大整数（`9007199254740993`）被 double 截断后改写。
 */
internal fun pythonNumberText(raw: String): String {
    raw.toLongOrNull()?.let { return it.toString() }
    val value = raw.toDoubleOrNull() ?: return raw
    if (!value.isFinite()) return raw
    if (value == Math.floor(value) && Math.abs(value) < 1e18) {
        return BigDecimal(value).toBigInteger().toString()
    }
    return gFormat(value, 6)
}

/** `_float32_text`：先压成 float32；整数值给 `x.0`，否则 `%.8g`（对齐库内 GlobalDensityScale）。 */
internal fun float32Text(value: Double): String {
    val packed = value.toFloat()
    if (packed.isFinite() && Math.floor(packed.toDouble()) == packed.toDouble()) {
        return String.format(Locale.ROOT, "%.1f", packed)
    }
    return gFormat(packed.toDouble(), 8)
}

/** `_plain_decimal_text`：`f"{float(v):g}"`，无小数点也无指数时补 `.0`。 */
internal fun plainDecimalText(value: Double): String {
    val text = gFormat(value, 6)
    val plain = !text.contains('.') && !text.lowercase(Locale.ROOT).contains("e")
    return if (plain) "$text.0" else text
}

/** `_font_scale_text`：与 [plainDecimalText] 同格式（Python 侧两处实现略有差异，行为一致）。 */
internal fun fontScaleText(value: Double): String = plainDecimalText(value)

/**
 * Python `format(value, ".<precision>g")`：precision 位有效数字，指数符号小写、两位指数，
 * 并去掉尾随零（与 C/Java 不同：Java 的 `%g` 会保留尾零）。
 */
private fun gFormat(value: Double, precision: Int): String {
    val formatted = String.format(Locale.ROOT, "%.${precision}g", value)
    val exponentIndex = formatted.indexOfFirst { it == 'e' || it == 'E' }
    if (exponentIndex < 0) {
        return if (formatted.contains('.')) formatted.trimEnd('0').trimEnd('.') else formatted
    }
    val mantissa = formatted.substring(0, exponentIndex)
    val exponent = formatted.substring(exponentIndex)
    val trimmed = if (mantissa.contains('.')) mantissa.trimEnd('0').trimEnd('.') else mantissa
    return trimmed + exponent
}

/** Python `round()`（banker's rounding，按二进制真值四舍六入五取偶）。 */
internal fun roundHalfEven(value: Double): Int =
    BigDecimal(value).setScale(0, RoundingMode.HALF_EVEN).toInt()

private val VERSION_PATTERN = Regex("""^[0-9]+(?:\.[0-9]+)*$""")

/** `_version_key`：只接受 `1`/`13.0.1` 这类数字版本号，其它返回 null。 */
internal fun versionKey(text: String?): List<Int>? {
    val value = text?.trim() ?: return null
    if (!VERSION_PATTERN.matches(value)) return null
    return value.split('.').map { it.toInt() }
}

/** `_compare_versions`：缺位补 0 再比（`13` 与 `13.0.0` 相等）。 */
internal fun compareVersions(left: List<Int>, right: List<Int>): Int {
    val width = maxOf(left.size, right.size)
    for (index in 0 until width) {
        val a = left.getOrElse(index) { 0 }
        val b = right.getOrElse(index) { 0 }
        if (a != b) return if (a > b) 1 else -1
    }
    return 0
}

/** 小写 hex（Python `bytes.hex()`）。 */
internal fun ByteArray.toHex(): String {
    val out = StringBuilder(size * 2)
    for (byte in this) {
        val value = byte.toInt() and 0xFF
        out.append(HEX_DIGITS[value ushr 4]).append(HEX_DIGITS[value and 0x0F])
    }
    return out.toString()
}

private const val HEX_DIGITS: String = "0123456789abcdef"
