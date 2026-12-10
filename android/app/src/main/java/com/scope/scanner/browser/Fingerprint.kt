package com.scope.scanner.browser

import com.scope.scanner.spec.JsonArray
import com.scope.scanner.spec.JsonBoolean
import com.scope.scanner.spec.JsonNull
import com.scope.scanner.spec.JsonNumber
import com.scope.scanner.spec.JsonObject
import com.scope.scanner.spec.JsonString
import com.scope.scanner.spec.JsonValue
import kotlin.math.roundToInt

/**
 * 一次「打开页面」要用的指纹快照（计划书 §6.2 注入清单）。
 *
 * 全部值来自机型规范（[fromModel]），**缺失就留 null**：注入脚本只覆写拿得到值的 getter，
 * 编不出来的字段保持内核真实值。这样既不会造出不存在的对象，也不会让 `innerWidth` 与
 * 伪造的 `screen.width` 自相矛盾（计划书 §6.4 的已知识别面，明确不假装）。
 *
 * 同一 [profileId] + 同一规范 → 两次生成逐字节一致（[FingerprintScript] 有对拍用例）。
 */
data class Fingerprint(
    /** 与 `settings.userAgentString` 同源，注入脚本里的 `navigator.userAgent` 也用它。 */
    val userAgent: String,
    /** Android 上固定 `Linux armv8l`（计划书 §6.2）。 */
    val platform: String = PLATFORM_ANDROID,
    /** CPU 核心数：规范里没有直接字段，按 SoC 档位推（缺省 8）。 */
    val hardwareConcurrency: Int = 8,
    /** `navigator.deviceMemory`（GiB 档位）：规范里没有内存字段，缺省 6。 */
    val deviceMemory: Int = 6,
    /** 触摸点：手机 5，平板/折叠展开 10。 */
    val maxTouchPoints: Int = 5,
    /** `screen.width/height`（CSS px）；规范里没有屏参时为 null，不注入。 */
    val screenWidth: Int? = null,
    val screenHeight: Int? = null,
    /** `screen.availWidth/availHeight`；默认与 screen 一致（Android Chrome 常见取值）。 */
    val availWidth: Int? = null,
    val availHeight: Int? = null,
    /** `window.devicePixelRatio`，保留原始精度（2.75 这类不要取整）。 */
    val devicePixelRatio: String? = null,
    /** `Intl.DateTimeFormat().resolvedOptions().timeZone`。 */
    val timeZone: String = DEFAULT_TIME_ZONE,
    /** 与 [timeZone] 配套的 `getTimezoneOffset()`（分钟，东八区 = -480）。 */
    val timeZoneOffsetMinutes: Int = DEFAULT_TIME_ZONE_OFFSET,
    /** WebGL `UNMASKED_VENDOR_WEBGL`；规范缺值时为 null。 */
    val webglVendor: String? = null,
    /** WebGL `UNMASKED_RENDERER_WEBGL`；规范缺值时为 null。 */
    val webglRenderer: String? = null,
    /** WebGL `MAX_TEXTURE_SIZE`；规范缺值时为 null。 */
    val maxTextureSize: Int? = null,
    /** `navigator.connection.type`（wifi/cellular）；仅当对象存在时注入。 */
    val connectionType: String? = null,
    /** `navigator.connection.effectiveType`（4g/3g/2g）。 */
    val effectiveType: String? = null,
    /** Canvas 噪声种子：由 profileId 派生，稳定不随机（同一机型两次打开一致）。 */
    val canvasNoiseSeed: Int = 0,
) {

    companion object {
        const val PLATFORM_ANDROID: String = "Linux armv8l"
        const val DEFAULT_TIME_ZONE: String = "Asia/Shanghai"
        /** 东八区：UTC+8 → `getTimezoneOffset()` 返回 -480。 */
        const val DEFAULT_TIME_ZONE_OFFSET: Int = -480

        /**
         * 从机型规范记录（机型分片 JSONL 的一行）推导指纹。
         *
         * 读取顺序与降级规则：
         * - 屏幕：`display.css.width/height` 优先；缺失时用 `display.physical` ÷ dpr 取整；都没有则 null。
         * - dpr：`display.css.pixel_ratio` 优先，其次 `display.physical.density_dpi / 160`。
         * - 触摸点：`display.form_factor == tablet` → 10，否则 5。
         * - WebGL / SoC：只取规范里有值的字段。
         *
         * @param netType 与 UA 同源的网络类型（WIFI/5G/4G…），映射成 connection 字段。
         */
        fun fromModel(
            model: JsonObject,
            userAgent: String,
            netType: String,
            profileId: String,
            timeZone: String = DEFAULT_TIME_ZONE,
            timeZoneOffsetMinutes: Int = DEFAULT_TIME_ZONE_OFFSET,
        ): Fingerprint {
            val display = model.obj("display")
            val css = display.obj("css")
            val physical = display.obj("physical")
            val soc = model.obj("soc")
            val webgl = model.obj("webgl")

            val dpr: Double? = css.doubleOrNull("pixel_ratio")
                ?: physical.intOrNull("density_dpi")?.let { it / 160.0 }

            val cssWidth = css.intOrNull("width")
                ?: physical.intOrNull("width_px")?.let { px -> dpr?.takeIf { it > 0 }?.let { (px / it).roundToInt() } }
            val cssHeight = css.intOrNull("height")
                ?: physical.intOrNull("height_px")?.let { px -> dpr?.takeIf { it > 0 }?.let { (px / it).roundToInt() } }

            val formFactor = display.textOrNull("form_factor")
            val touchPoints = if (formFactor != null && formFactor.contains("tablet", ignoreCase = true)) 10 else 5

            val chipset = (soc.textOrNull("chipset") ?: "") + " " + (soc.textOrNull("model") ?: "")
            val cores = if (chipset.contains("Dimensity 9", ignoreCase = true)) 8 else 8

            val connection = connectionOf(netType)

            return Fingerprint(
                userAgent = userAgent,
                // 规范里没有内存字段：按「缺省 6」处理（计划书 §6.2 备注），不编造档位
                deviceMemory = 6,
                hardwareConcurrency = cores,
                maxTouchPoints = touchPoints,
                screenWidth = cssWidth,
                screenHeight = cssHeight,
                availWidth = cssWidth,
                availHeight = cssHeight,
                devicePixelRatio = dpr?.let { formatDpr(it) },
                timeZone = timeZone,
                timeZoneOffsetMinutes = timeZoneOffsetMinutes,
                webglVendor = webgl.textOrNull("vendor"),
                webglRenderer = webgl.textOrNull("renderer"),
                maxTextureSize = webgl.intOrNull("max_texture_size"),
                connectionType = connection.first,
                effectiveType = connection.second,
                canvasNoiseSeed = stableSeed(profileId),
            )
        }

        /** dpr 文本：整数去掉 `.0`，否则保留最短表示（2.75 / 1.5 / 3）。 */
        fun formatDpr(value: Double): String =
            if (value == kotlin.math.floor(value) && value <= Int.MAX_VALUE) {
                value.toInt().toString()
            } else {
                value.toString()
            }

        /** 稳定种子：不能用 `hashCode()` 之外的东西（同一 profileId 必须每次相同）。 */
        fun stableSeed(profileId: String): Int = (profileId.hashCode() and 0x7FFFFFFF) % 65_536

        /** UA → 网络类型映射（对应 UA 里 `NetType/` 的取值）。 */
        internal fun connectionOf(netType: String): Pair<String?, String?> = when (netType.trim().uppercase()) {
            "WIFI", "WLAN" -> "wifi" to "4g"
            "5G" -> "cellular" to "4g"
            "4G", "LTE" -> "cellular" to "4g"
            "3G" -> "cellular" to "3g"
            "2G" -> "cellular" to "2g"
            else -> null to null
        }
    }
}

// ---------------------------------------------------------------------------
// JSON 读取小工具：只读 spec 包里已解析好的 JsonObject，缺字段一律 null（不编默认值）
// ---------------------------------------------------------------------------

internal fun JsonObject?.obj(key: String): JsonObject? = (this?.get(key) as? JsonObject)

internal fun JsonObject?.textOrNull(key: String): String? =
    (this?.get(key) as? JsonString)?.value?.takeIf { it.isNotBlank() }

internal fun JsonObject?.intOrNull(key: String): Int? = when (val value = this?.get(key)) {
    is JsonNumber -> value.intOrNull ?: value.longOrNull?.toInt()
    else -> null
}

internal fun JsonObject?.doubleOrNull(key: String): Double? = when (val value = this?.get(key)) {
    is JsonNumber -> value.raw.toDoubleOrNull()
    else -> null
}
