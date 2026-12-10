package com.scope.scanner.profile

import com.scope.scanner.spec.JsonArray
import com.scope.scanner.spec.JsonNull
import com.scope.scanner.spec.JsonNumber
import com.scope.scanner.spec.JsonObject
import com.scope.scanner.spec.JsonString
import com.scope.scanner.spec.JsonValue
import java.util.Base64
import java.util.Locale

/**
 * UA 动态合成：机型规范 × 壳文法 × 版本池 → 一条 UA 字符串。
 *
 * 这是 `libs/ua_builder.py` 的 Kotlin 移植（计划书 §3.4 / §4.2 / §五），语义逐条对齐：
 *
 * * **纯函数**：不读文件、不联网、不看时钟；随机段只来自 [RandomSource] 或 [UaSession] 覆盖。
 *   同一份输入 + 同一 session，两次调用结果相同。
 * * **缺数据就拒绝**：缺 hex、缺 Pixel 宽度、缺 status_bar_dp、密度比越界等一律抛
 *   [UaBuildException]，错误码与 Python **逐字一致**（见 [UaCodes]），绝不拼一个看起来对的串。
 * * **字段来源固定**：机型/系统/Build 只来自 model 与 variantIndex；微信/QQ/灵魂版本只来自
 *   versionEntry；会话层随机值（REV / MMWEBID / Soul token / Soul time）只来自 session 或
 *   [RandomSource]。
 * * **微信 Android 三元组整组取**：Chrome/XWEB/MMWEBSDK 必须来自同一条 shell variant 记录；
 *   versionEntry 若带 xweb/mmwebsdk，必须与选中记录一致，否则拒绝合成（不允许自由组合）。
 *
 * 数据来源：调用方先从 [SpecSnapshot] 读出机型 / 壳 / 版本池（见 [UaCatalog]），再把单条
 * JSON 对象喂进来。这样合成逻辑与 IO 解耦，测试可以完全不碰磁盘。
 *
 * 壳文档结构见 `specs/schema/shell.schema.json`；模板槽位来源见 `specs/shells` 下壳文件的
 * `tokens[].source`。
 */
class UaComposer(private val random: RandomSource = DefaultRandomSource) {

    /**
     * 合成一条 UA。
     *
     * @param model 机型规范记录（机型分片 JSONL 的一行）。
     * @param variantIndex `model.os.variants[i]` 的下标。
     * @param shell 单壳规范（不能是 `{"shells": [...]}` 集合文档）。
     * @param versionEntry 版本池条目；浏览器/WebView 可传 null（等价于空对象）。
     * @param netType 网络类型输入别名（wifi/4g/5g/3g/2g/lte/wlan/unknown）。
     * @param session 会话层覆盖（壳 variant id 与随机段），默认全空走 [RandomSource]。
     * @throws UaBuildException 缺数据或数据自相矛盾，[UaBuildException.code] 是稳定标识。
     */
    fun buildUa(
        model: JsonObject,
        variantIndex: Int,
        shell: JsonObject,
        versionEntry: JsonObject? = null,
        netType: String,
        session: UaSession = UaSession.Empty,
    ): String {
        if (shell.contains("shells")) {
            throw UaBuildException(
                UaCodes.SHELL_IS_COLLECTION,
                "buildUa() 需要单壳；集合文档请先按 id 取出单壳（见 UaCatalog.shell）",
            )
        }
        return BuildContext(
            model = model,
            variantIndex = variantIndex,
            shell = shell,
            versionEntry = versionEntry ?: EMPTY_OBJECT,
            netType = netType,
            random = random,
            session = session,
        ).build()
    }

    companion object {

        /** 与 `ua_builder.NET_TYPE_ALIASES` 一致：输入别名 → UA 内 token。 */
        private val NET_TYPE_ALIASES: Map<String, String> = linkedMapOf(
            "wifi" to "WIFI",
            "wlan" to "WIFI",
            "4g" to "4G",
            "lte" to "4G",
            "5g" to "5G",
            "3g" to "3G",
            "2g" to "2G",
            "unknown" to "UNKNOWN",
        )

        /**
         * 归一网络类型（`normalize_net_type`）：`wifi`→`WIFI`、`lte`→`4G`…
         *
         * 非法值抛 [UaBuildException]（`ua.invalid_net_type`），不回落默认值。
         */
        fun normalizeNetType(value: String?): String {
            if (value == null || value.isBlank()) {
                throw UaBuildException(
                    UaCodes.INVALID_NET_TYPE,
                    "网络类型必须是非空字符串：${value ?: "null"}",
                )
            }
            val mapped = NET_TYPE_ALIASES[value.trim().lowercase(Locale.ROOT)]
            if (mapped == null) {
                val allowed = NET_TYPE_ALIASES.keys.sorted().joinToString(", ")
                throw UaBuildException(
                    UaCodes.INVALID_NET_TYPE,
                    "未知网络类型 $value（可用 $allowed）",
                )
            }
            return mapped
        }
    }
}

private val EMPTY_OBJECT: JsonObject = JsonObject(emptyMap())

private val PLACEHOLDER: Regex = Regex("""\{([a-z0-9_]+)}""")
private val REV_PATTERN: Regex = Regex("^[0-9a-f]{40}$")
private val MMWEBID_PATTERN: Regex = Regex("^[0-9]{4,12}$")
private val SOUL_TIME_PATTERN: Regex = Regex("^[0-9]{8}$")
private val LINKAGE_KEYS: List<String> = listOf("xweb", "mmwebsdk", "tbs", "browser_name")
private val WECHAT_HEX_PREFIX: Map<String, String> = mapOf("android" to "0x28", "ios" to "0x18")
private val SUPPORTED_WHEN_KEYS: Set<String> =
    setOf("weight", "platform", "manufacturer", "os_major", "min_os", "max_os", "net_type")

/** 一次合成的输入、选中记录与惰性派生值（对齐 Python 的 `_BuildContext`）。 */
private class BuildContext(
    private val model: JsonObject,
    private val variantIndex: Int,
    private val shell: JsonObject,
    private val versionEntry: JsonObject,
    netType: String,
    private val random: RandomSource,
    private val session: UaSession,
) {

    private val platform: String = run {
        val value = model.textAt("platform")
        if (value != "android" && value != "ios") {
            throw UaBuildException(
                UaCodes.MODEL_PLATFORM_INVALID,
                "model.platform 非法：${value ?: "null"}",
            )
        }
        value
    }

    private val shellPlatform: String = run {
        val value = shell.textAt("platform")
        if (value != platform) {
            throw UaBuildException(
                UaCodes.PLATFORM_MISMATCH,
                "壳 platform=${value ?: "null"} 与机型 platform=$platform 不一致",
            )
        }
        value
    }

    private val app: String = run {
        val value = shell.textAt("app")
        if (value.isNullOrEmpty()) {
            throw UaBuildException(UaCodes.SHELL_APP_MISSING, "壳规范缺少 app")
        }
        value
    }

    private val variants: List<JsonValue> =
        model.objectAt("os")?.arrayAt("variants")?.items ?: emptyList()

    private val variant: JsonObject = run {
        if (variants.isEmpty()) {
            throw UaBuildException(
                UaCodes.MODEL_VARIANTS_MISSING,
                "model.os.variants 必须是非空数组",
            )
        }
        if (variantIndex < 0 || variantIndex >= variants.size) {
            throw UaBuildException(
                UaCodes.INVALID_VARIANT_INDEX,
                "variant_index=$variantIndex 超出 0..${variants.size - 1}",
            )
        }
        variants[variantIndex] as? JsonObject
            ?: throw UaBuildException(
                UaCodes.VARIANT_NOT_OBJECT,
                "os.variants[$variantIndex] 不是 JSON 对象",
            )
    }

    private val identity: JsonObject = model.objectAt("identity") ?: EMPTY_OBJECT
    private val display: JsonObject = model.objectAt("display") ?: EMPTY_OBJECT
    private val physical: JsonObject = display.objectAt("physical") ?: EMPTY_OBJECT
    private val css: JsonObject = display.objectAt("css") ?: EMPTY_OBJECT
    private val overrides: JsonObject = display.objectAt("vendor_overrides") ?: EMPTY_OBJECT

    private val netToken: String = UaComposer.normalizeNetType(netType)

    private var selectedVariant: JsonObject = EMPTY_OBJECT
    private var constants: Map<String, JsonValue> = emptyMap()
    private val derivedCache: MutableMap<String, JsonValue> = HashMap()

    // ------------------------------------------------------------------
    // 主流程
    // ------------------------------------------------------------------

    fun build(): String {
        selectVariant()
        checkLinkage()

        val template = selectedVariant.textAt("template")?.takeIf { it.isNotBlank() }
            ?: shell.textAt("template")?.takeIf { it.isNotBlank() }
            ?: throw UaBuildException(UaCodes.TEMPLATE_MISSING, "壳规范缺少 template")
        val tokens = shell.objectAt("tokens")
            ?: throw UaBuildException(UaCodes.TOKENS_MISSING, "壳规范缺少 tokens")

        val values = LinkedHashMap<String, String>()
        val names = PLACEHOLDER.findAll(template).map { it.groupValues[1] }.distinct().toList()
        for (name in names) {
            val spec = tokens[name] as? JsonObject
                ?: throw UaBuildException(
                    UaCodes.TOKEN_UNDECLARED,
                    "模板槽位 {$name} 未在 tokens 声明",
                )
            values[name] = tokenText(resolve(spec["source"], name), name)
        }

        val rendered = PLACEHOLDER.replace(template) { match ->
            values.getValue(match.groupValues[1])
        }
        if (rendered.contains('{') || rendered.contains('}')) {
            throw UaBuildException(
                UaCodes.UNRENDERED_PLACEHOLDER,
                "渲染后仍有未替换槽位：${rendered.take(120)}",
            )
        }
        return rendered
    }

    // ------------------------------------------------------------------
    // 壳 variant 选择（含微信三元组整组取）
    // ------------------------------------------------------------------

    private fun selectVariant() {
        val raw = shell["variants"]
        val candidates: List<JsonObject> = when (raw) {
            null, is JsonNull -> emptyList()
            is JsonArray -> raw.items.filterIsInstance<JsonObject>()
            else -> throw UaBuildException(
                UaCodes.SHELL_VARIANTS_INVALID,
                "壳 variants 必须是数组",
            )
        }

        var selected: JsonObject? = null
        if (candidates.isNotEmpty()) {
            val wanted = session.variantId
            selected = if (wanted != null) {
                candidates.firstOrNull { it.textAt("id") == wanted }
                    ?: throw UaBuildException(
                        UaCodes.UNKNOWN_VARIANT,
                        "session.variantId=$wanted 不在壳 variants 里",
                    )
            } else {
                val filtered = filterCandidates(candidates)
                filtered[chooseWeightedIndex(filtered)]
            }
        }
        selectedVariant = selected ?: EMPTY_OBJECT

        val merged = LinkedHashMap<String, JsonValue>()
        shell.objectAt("constants")?.fields?.let(merged::putAll)
        selectedVariant.objectAt("constants")?.fields?.let(merged::putAll)
        poolChromeVersion(merged)?.let { merged["chrome_version"] = JsonString(it) }
        constants = merged
    }

    private fun filterCandidates(candidates: List<JsonObject>): List<JsonObject> {
        var filtered = candidates
        val linkage = versionLinkage()
        if (linkage.isNotEmpty()) {
            filtered = filtered.filter { candidate ->
                val variantConstants = candidate.objectAt("constants")
                linkage.all { (key, expected) ->
                    jsonValueAsText(variantConstants?.get(key)) == expected
                }
            }
            if (filtered.isEmpty()) {
                throw UaBuildException(
                    UaCodes.LINKAGE_MISMATCH,
                    "版本池提供的 $linkage 在壳 variants 中没有同一条记录（禁止自由组合）",
                )
            }
        }
        filtered = filtered.filter { whenMatches(it.objectAt("when") ?: EMPTY_OBJECT) }
        if (filtered.isEmpty()) {
            throw UaBuildException(
                UaCodes.NO_MATCHING_VARIANT,
                "没有满足 when 条件的壳 variant",
            )
        }
        return filtered
    }

    private fun chooseWeightedIndex(candidates: List<JsonObject>): Int {
        val weights = candidates.map { candidate ->
            val whenObject = candidate.objectAt("when") ?: EMPTY_OBJECT
            val rawWeight = whenObject["weight"] ?: return@map 1.0
            val weight = rawWeight.asNumberOrNull()
            if (weight == null || weight < 0) {
                throw UaBuildException(
                    UaCodes.INVALID_VARIANT_WEIGHT,
                    "variant ${candidate.textAt("id")} 的 weight 非法：$rawWeight",
                )
            }
            weight
        }
        val effective = if (weights.all { it == 0.0 }) weights.map { 1.0 } else weights
        val total = effective.sum()
        val point = random.nextDouble() * total
        var accumulated = 0.0
        for (index in effective.indices) {
            accumulated += effective[index]
            if (point < accumulated) return index
        }
        return effective.lastIndex
    }

    private fun versionLinkage(): Map<String, String> {
        val linkage = LinkedHashMap<String, String>()
        for (key in LINKAGE_KEYS) {
            val value = versionEntry[key] ?: continue
            if (value is JsonNull) continue
            val text = value.asTextOrNull()
            if (text.isNullOrEmpty()) {
                throw UaBuildException(
                    UaCodes.LINKAGE_FIELD_INVALID,
                    "version_entry.$key 必须是非空字符串：$value",
                )
            }
            linkage[key] = text
        }
        return linkage
    }

    private fun whenMatches(whenObject: JsonObject): Boolean {
        for ((key, expected) in whenObject.fields) {
            if (key == "weight") continue
            if (key !in SUPPORTED_WHEN_KEYS) {
                throw UaBuildException(
                    UaCodes.UNKNOWN_WHEN_KEY,
                    "壳 variant 的 when 键 $key 不受支持（可用 ${SUPPORTED_WHEN_KEYS.sorted()}）",
                )
            }
            val matches = when (key) {
                "platform" -> jsonValueAsText(expected) == platform
                "manufacturer" -> {
                    val manufacturer = identity.textAt("manufacturer")?.trim()
                        ?.lowercase(Locale.ROOT)
                    val allowed = expectedTexts(expected)
                        .map { it.trim().lowercase(Locale.ROOT) }
                        .toSet()
                    manufacturer != null && manufacturer in allowed
                }
                "os_major" -> osMajor() in expectedTexts(expected).toSet()
                "min_os" -> {
                    val current = versionKey(osVersion())
                    val bound = versionKey(jsonValueAsText(expected))
                    if (current == null || bound == null) {
                        false
                    } else {
                        compareVersions(current, bound) >= 0
                    }
                }
                "max_os" -> {
                    val current = versionKey(osVersion())
                    val bound = versionKey(jsonValueAsText(expected))
                    if (current == null || bound == null) {
                        false
                    } else {
                        compareVersions(current, bound) <= 0
                    }
                }
                "net_type" -> {
                    val allowed = expectedTexts(expected)
                        .map { UaComposer.normalizeNetType(it) }
                        .toSet()
                    netToken in allowed
                }
                else -> false
            }
            if (!matches) return false
        }
        return true
    }

    private fun expectedTexts(value: JsonValue): List<String> = when (value) {
        is JsonArray -> value.items.mapNotNull { jsonValueAsText(it) }
        else -> listOfNotNull(jsonValueAsText(value))
    }

    /** Chrome 主版本以版本池为准（browser / webview）；壳 variants 只做缺池兜底。 */
    private fun poolChromeVersion(constants: Map<String, JsonValue>): String? {
        if (app != "browser" && app != "webview") return null
        val explicit = versionEntry.textAt("chrome_version")?.trim()
        if (!explicit.isNullOrEmpty()) return explicit
        val ver = versionEntry.textAt("ver")?.trim()
        if (ver.isNullOrEmpty()) return null
        val base = (constants["chrome_version"] as? JsonString)?.value
        return if (!ver.contains('.') && base != null && base.contains('.')) {
            ver + base.substring(base.indexOf('.'))
        } else {
            ver
        }
    }

    // ------------------------------------------------------------------
    // 联动校验（缺样本一律拒绝）
    // ------------------------------------------------------------------

    private fun checkLinkage() {
        when (app) {
            "wechat" -> checkWechatLinkage()
            "qq" -> checkQqLinkage()
            "soul" -> requireVersionField(
                "ver",
                UaCodes.MISSING_VERSION,
                "灵魂版本池条目缺 ver",
            )
            // browser / webview：版本池可空，Build 在模板用到时才检查。
        }
    }

    private fun checkWechatLinkage() {
        val hex = versionEntry.textAt("hex")?.trim()
        if (hex.isNullOrEmpty()) {
            throw UaBuildException(
                UaCodes.MISSING_HEX,
                "版本池条目缺 hex：微信 UA 的 MicroMessenger/…(0x….) 只能取登记值，无样本的版本不参与合成",
            )
        }
        val prefix = WECHAT_HEX_PREFIX.getValue(platform)
        if (!hex.lowercase(Locale.ROOT).startsWith(prefix)) {
            throw UaBuildException(
                UaCodes.HEX_FAMILY_MISMATCH,
                "微信 $platform 的 hex 应以 $prefix 开头：$hex",
            )
        }
        if (platform != "android") return
        val variantConstants = selectedVariant.objectAt("constants")
        for (field in listOf("xweb", "mmwebsdk")) {
            val provided = versionEntry[field] ?: continue
            if (provided is JsonNull) continue
            val expected = jsonValueAsText(variantConstants?.get(field))
            if (jsonValueAsText(provided) != expected) {
                throw UaBuildException(
                    UaCodes.LINKAGE_MISMATCH,
                    "版本池 $field=${jsonValueAsText(provided)} 与壳 variants 记录的 " +
                        "$field=$expected 不一致：Chrome/XWEB/MMWEBSDK 必须来自同一条真实样本",
                )
            }
        }
    }

    private fun checkQqLinkage() {
        requireVersionField("ver", UaCodes.MISSING_VERSION, "QQ 版本池条目缺 ver")
        requireVersionField(
            "appid",
            UaCodes.MISSING_APPID,
            "QQ AppId 随版本变化，必须来自版本池",
        )
        pixelWidth()
        if (platform == "android") {
            requireVersionField(
                "build",
                UaCodes.MISSING_QQ_BUILD,
                "QQ Android 的 V1_AND_SQ_{ver}_{build} 缺 build 序号",
            )
            statusBarPx()
            densityScale()
        } else {
            marketname()
        }
    }

    private fun requireVersionField(field: String, code: String, message: String): String {
        val value = versionEntry.textAt(field)
        if (value.isNullOrBlank()) {
            throw UaBuildException(code, "$message：$versionEntry")
        }
        return value
    }

    // ------------------------------------------------------------------
    // token 取值
    // ------------------------------------------------------------------

    private fun resolve(source: JsonValue?, tokenName: String): JsonValue {
        val text = source.asTextOrNull()
        if (text.isNullOrEmpty()) {
            throw UaBuildException(
                UaCodes.TOKEN_SOURCE_MISSING,
                "token {$tokenName} 缺 source",
            )
        }
        return when {
            text == "constant" -> constants[tokenName]
                ?: throw UaBuildException(
                    UaCodes.CONSTANT_MISSING,
                    "token {$tokenName} 标注 constant，但壳 constants/variant constants 里没有同名值",
                )
            text == "session.net_type" -> JsonString(netToken)
            text.startsWith("session.") -> {
                val key = text.substringAfter("session.")
                val value = sessionValue(key)
                    ?: throw UaBuildException(
                        UaCodes.SESSION_MISSING,
                        "token {$tokenName} 需要 session.$key，但未提供",
                    )
                JsonString(value)
            }
            text.startsWith("model.os.variants.") -> navigate(
                variant,
                text.removePrefix("model.os.variants."),
                UaCodes.VARIANT_FIELD_MISSING,
                tokenName,
            )
            text.startsWith("model.") -> navigate(
                model,
                text.removePrefix("model."),
                UaCodes.MODEL_FIELD_MISSING,
                tokenName,
            )
            text.startsWith("version.") -> navigate(
                versionEntry,
                text.removePrefix("version."),
                UaCodes.VERSION_FIELD_MISSING,
                tokenName,
            )
            text.startsWith("derived.") -> derivedValue(text.removePrefix("derived."), tokenName)
            else -> throw UaBuildException(
                UaCodes.UNSUPPORTED_TOKEN_SOURCE,
                "token {$tokenName} 的来源 $text 不受支持",
            )
        }
    }

    private fun navigate(
        root: JsonObject,
        dotted: String,
        code: String,
        tokenName: String,
    ): JsonValue {
        var node: JsonValue = root
        for (part in dotted.split('.')) {
            val current = node as? JsonObject
                ?: throw UaBuildException(
                    code,
                    "token {$tokenName} 的来源缺字段 '$dotted'",
                )
            val next = current[part]
                ?: throw UaBuildException(
                    code,
                    "token {$tokenName} 的来源缺字段 '$dotted'",
                )
            if (next is JsonNull) {
                throw UaBuildException(
                    code,
                    "token {$tokenName} 的来源 '$dotted' 为 null（未采集）",
                )
            }
            node = next
        }
        return node
    }

    private fun sessionValue(key: String): String? = when (key) {
        "variant_id" -> session.variantId
        "rev" -> session.rev
        "mmwebid" -> session.mmwebid
        "soul_token" -> session.soulToken
        "soul_time" -> session.soulTime
        "soul_abi" -> session.soulAbi
        "soul_abi_suffix" -> session.soulAbiSuffix
        else -> null
    }

    private fun derivedValue(name: String, tokenName: String): JsonValue {
        derivedCache[name]?.let { return it }
        val value: JsonValue = when (name) {
            "os_version" -> JsonString(osVersion())
            "os_us" -> JsonString(osVersion().replace('.', '_'))
            "os_dotted" -> JsonString(osVersion())
            "build_id" -> JsonString(buildId())
            "marketname" -> JsonString(marketname())
            "pixel_width" -> JsonNumber(pixelWidth().toString())
            "status_bar_px" -> JsonNumber(statusBarPx().toString())
            "density_scale" -> JsonString(densityScale())
            "font_scale" -> JsonString(fontScale())
            "sq_ver" -> JsonString(sqVer())
            "rev" -> JsonString(rev())
            "mmwebid" -> JsonString(mmwebid())
            "soul_token" -> JsonString(soulToken())
            "soul_time" -> JsonString(soulTime())
            "soul_abi" -> JsonString(soulAbi())
            "soul_abi_suffix" -> JsonString(soulAbiSuffix())
            else -> throw UaBuildException(
                UaCodes.UNKNOWN_DERIVED,
                "token {$tokenName} 的派生值 derived.$name 不受支持",
            )
        }
        derivedCache[name] = value
        return value
    }

    private fun tokenText(value: JsonValue, tokenName: String): String {
        val text = uaTokenText(value)
        if (text == null) {
            throw UaBuildException(
                UaCodes.TOKEN_VALUE_INVALID,
                "token {$tokenName} 的值不能为空、布尔或 null：$value",
            )
        }
        return text
    }

    // ------------------------------------------------------------------
    // 机型 / 版本基础值
    // ------------------------------------------------------------------

    private fun osVersion(): String {
        val version = variant.textAt("version")?.trim()
        if (version.isNullOrEmpty()) {
            throw UaBuildException(
                UaCodes.MISSING_OS_VERSION,
                "os.variants[$variantIndex].version 为空",
            )
        }
        return version
    }

    private fun osMajor(): String = osVersion().substringBefore('.')

    private fun buildId(): String {
        val build = variant["build"].asObjectOrNull()
        val value = build?.textAt("id")?.trim()
        if (value.isNullOrEmpty()) {
            throw UaBuildException(
                UaCodes.MISSING_BUILD,
                "os.variants[$variantIndex].build.id 为空：该壳需要 Build 串，不参与合成",
            )
        }
        return value
    }

    private fun marketname(): String {
        val value = identity.textAt("marketname")?.trim()
        if (value.isNullOrEmpty()) {
            throw UaBuildException(
                UaCodes.MISSING_MARKETNAME,
                "identity.marketname 为空：Device/Apple(...) 无法核对",
            )
        }
        return value
    }

    private fun pixelWidth(): Int {
        val value = physical.numberAt("width_px")
        if (value == null || value <= 0) {
            throw UaBuildException(
                UaCodes.MISSING_PIXEL_WIDTH,
                "display.physical.width_px 为空：QQ UA 的 Pixel/ 无法生成（计划书 §3.4）",
            )
        }
        return value.toInt()
    }

    private fun optionalPositive(value: JsonValue?): Double? {
        val number = value.asNumberOrNull() ?: return null
        return if (number > 0) number else null
    }

    // ------------------------------------------------------------------
    // QQ 联动：状态栏 / 密度 / 字体缩放
    // ------------------------------------------------------------------

    private fun statusBarPx(): Int {
        val overrideValue = overrides["status_bar_px"]
        if (overrideValue != null && overrideValue !is JsonNull) {
            val value = overrideValue.asNumberOrNull()
            if (value == null || value < 0) {
                throw UaBuildException(
                    UaCodes.INVALID_STATUS_BAR_OVERRIDE,
                    "display.vendor_overrides.status_bar_px 非法：$overrideValue",
                )
            }
            return value.toInt()
        }
        val dpi = optionalPositive(physical["density_dpi"])
        if (dpi == null) {
            throw UaBuildException(
                UaCodes.MISSING_STATUS_BAR,
                "display.vendor_overrides.status_bar_px 与 display.physical.density_dpi 都为空：" +
                    "StatusBarHeight 无法确定（不编默认值）",
            )
        }
        val table = shell.objectAt("tables")?.objectAt("status_bar_dp")
            ?: throw UaBuildException(
                UaCodes.MISSING_STATUS_BAR_DP_TABLE,
                "壳规范缺 tables.status_bar_dp：StatusBarHeight 不能凭空取值",
            )
        val version = osVersion()
        val dpValue = (table[osMajor()] ?: table[version]).asNumberOrNull()
        if (dpValue == null) {
            throw UaBuildException(
                UaCodes.STATUS_BAR_DP_UNREGISTERED,
                "tables.status_bar_dp 未登记 Android $version：该机型不参与 QQ 壳合成",
            )
        }
        return roundHalfEven(dpValue * dpi / 160.0)
    }

    private fun densityScale(): String {
        val overrideValue = overrides["density_scale"]
        if (overrideValue != null && overrideValue !is JsonNull) {
            val value = overrideValue.asNumberOrNull()
            if (value == null || value < 0) {
                throw UaBuildException(
                    UaCodes.INVALID_DENSITY_SCALE_OVERRIDE,
                    "display.vendor_overrides.density_scale 非法：$overrideValue",
                )
            }
            return float32Text(value)
        }
        when (val constant = constants["density_scale"]) {
            is JsonString -> if (constant.value.isNotBlank()) return constant.value.trim()
            is JsonNumber -> return plainDecimalText(requireDoubleConstant(constant))
            else -> Unit
        }
        throw UaBuildException(
            UaCodes.MISSING_DENSITY_SCALE,
            "display.vendor_overrides.density_scale 与壳 constants.density_scale 都为空：" +
                "GlobalDensityScale 无法确定（不编值）",
        )
    }

    private fun fontScale(): String {
        val overrideValue = overrides["font_scale"]
        if (overrideValue != null && overrideValue !is JsonNull) {
            val value = overrideValue.asNumberOrNull()
            if (value == null || value < 0) {
                throw UaBuildException(
                    UaCodes.INVALID_FONT_SCALE_OVERRIDE,
                    "display.vendor_overrides.font_scale 非法：$overrideValue",
                )
            }
            return fontScaleText(value)
        }
        val constant = constants["font_scale"].asTextOrNull()
        if (constant.isNullOrEmpty()) {
            throw UaBuildException(
                UaCodes.MISSING_FONT_SCALE,
                "壳 constants 缺 font_scale，且 vendor_overrides.font_scale 为空：CurrentFontScale 无法确定",
            )
        }
        return constant
    }

    private fun requireDoubleConstant(value: JsonNumber): Double =
        value.raw.toDoubleOrNull()
            ?: throw UaBuildException(
                UaCodes.MISSING_DENSITY_SCALE,
                "壳 constants.density_scale 不是数字：${value.raw}",
            )

    private fun sqVer(): String {
        val explicit = versionEntry.textAt("sq_ver")?.trim()
        if (!explicit.isNullOrEmpty()) return explicit
        val ver = versionEntry.textAt("ver")?.trim()
        if (ver.isNullOrEmpty()) {
            throw UaBuildException(
                UaCodes.MISSING_VERSION,
                "版本池条目缺 ver，无法生成 V1_…_SQ_ 段",
            )
        }
        val parts = ver.split('.')
        if (parts.size < 3) {
            throw UaBuildException(
                UaCodes.MISSING_SQ_VERSION,
                "ver=$ver 不足三段，无法推导 V1_…_SQ_ 版本；请在版本池登记 sq_ver",
            )
        }
        return parts.take(3).joinToString(".")
    }

    // ------------------------------------------------------------------
    // 会话层随机值（可被 UaSession 覆盖）
    // ------------------------------------------------------------------

    private fun rev(): String {
        val override = session.rev
        if (override != null) {
            if (!REV_PATTERN.matches(override)) {
                throw UaBuildException(
                    UaCodes.INVALID_REV,
                    "session.rev 必须是 40 位小写 hex：$override",
                )
            }
            return override
        }
        return random.nextBytes(20).toHex()
    }

    private fun mmwebid(): String {
        val override = session.mmwebid
        if (override != null) {
            if (!MMWEBID_PATTERN.matches(override)) {
                throw UaBuildException(
                    UaCodes.INVALID_MMWEBID,
                    "session.mmwebid 必须是 4~12 位数字：$override",
                )
            }
            return override
        }
        return random.nextLong(100_000_000_000L, 1_000_000_000_000L).toString()
    }

    private fun soulToken(): String {
        val override = session.soulToken
        if (override != null) {
            if (override.isEmpty()) {
                throw UaBuildException(
                    UaCodes.INVALID_SOUL_TOKEN,
                    "session.soulToken 非法：空串",
                )
            }
            return override
        }
        val modelName = identity.textAt("model")?.trim()
        if (modelName.isNullOrEmpty()) {
            throw UaBuildException(
                UaCodes.MISSING_MODEL,
                "identity.model 为空：灵魂 token 无法生成",
            )
        }
        val payload = modelName.toByteArray(Charsets.UTF_8)
        val size = maxOf(16, payload.size)
        val padded = payload + random.nextBytes(size - payload.size)
        val prefix = Base64.getUrlEncoder().withoutPadding().encodeToString(padded)
        return prefix + "__" + random.nextBytes(16).toHex()
    }

    private fun soulTime(): String {
        val override = session.soulTime
        if (override != null) {
            if (!SOUL_TIME_PATTERN.matches(override)) {
                throw UaBuildException(
                    UaCodes.INVALID_SOUL_TIME,
                    "session.soulTime 必须是 8 位 MMDDhhmm：$override",
                )
            }
            return override
        }
        val month = random.nextInt(1, 13)
        val day = random.nextInt(1, 29)
        val hour = random.nextInt(0, 24)
        val minute = random.nextInt(0, 60)
        return String.format(Locale.ROOT, "%02d%02d%02d%02d", month, day, hour, minute)
    }

    private fun soulAbi(): String {
        val override = session.soulAbi
        if (override != null) {
            if (override.isEmpty()) {
                throw UaBuildException(
                    UaCodes.INVALID_SOUL_ABI,
                    "session.soulAbi 非法：空串",
                )
            }
            return override
        }
        val value = constants["soul_abi"].asTextOrNull()
        if (value.isNullOrEmpty()) {
            throw UaBuildException(
                UaCodes.MISSING_SOUL_ABI,
                "壳 constants 缺 soul_abi，无法生成 SoulApp 段",
            )
        }
        return value
    }

    private fun soulAbiSuffix(): String {
        val override = session.soulAbiSuffix
        if (override != null) {
            if (override.isEmpty()) {
                throw UaBuildException(
                    UaCodes.INVALID_SOUL_ABI_SUFFIX,
                    "session.soulAbiSuffix 非法：空串",
                )
            }
            return override
        }
        val value = constants["soul_abi_suffix"].asTextOrNull()
        if (value.isNullOrEmpty()) {
            throw UaBuildException(
                UaCodes.MISSING_SOUL_ABI_SUFFIX,
                "壳 constants 缺 soul_abi_suffix（库内为 a 或 h），无法生成 SoulApp 段",
            )
        }
        return value
    }
}
