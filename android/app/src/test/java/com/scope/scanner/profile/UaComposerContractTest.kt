package com.scope.scanner.profile

import com.scope.scanner.spec.JsonArray
import com.scope.scanner.spec.JsonBoolean
import com.scope.scanner.spec.JsonNull
import com.scope.scanner.spec.JsonNumber
import com.scope.scanner.spec.JsonObject
import com.scope.scanner.spec.JsonString
import com.scope.scanner.spec.JsonValue
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * [UaComposer] 的契约用例：缺字段拒绝、联动校验、随机源注入、网络归一。
 *
 * 每个期望错误码都来自 [UaCodes]，与 `libs/ua_builder.py` 的 `UABuildError.code` 逐字相同；
 * 「缺字段 code 与 Python 一致」的验收由两部分成立：码表共用同一批字符串，且同一输入在两端
 * 都抛同一个码（本文件覆盖触发条件，Python 侧的等价运行见任务报告）。
 */
class UaComposerContractTest {

    private val catalog = UaCatalog.fromSnapshot(DirectorySpecSnapshot(seedSnapshotDir()))
    private val composer = UaComposer(SeededRandomSource(20261130L))

    private val wechatShell = catalog.shell("wechat.android")
    private val qqShell = catalog.shell("qq.android")
    private val soulShell = catalog.shell("soul.android")
    private val browserShell = catalog.shell("browser.android")

    /** 模板里额外塞槽位时用 webview 壳：它的 variants 不带 template，改动不会被 variant 模板盖掉。 */
    private val tokenShell = catalog.shell("webview.android")

    // ---------------------------------------------------------------- 微信三元组

    @Test
    fun rejectsWechatVersionWithoutHex() {
        val (model, index) = firstModelVariant { true }
        val entry = jsonObject("ver" to JsonString("8.0.70.3060"))
        assertCode(UaCodes.MISSING_HEX) {
            composer.buildUa(model, index, wechatShell, entry, "wifi")
        }
    }

    @Test
    fun rejectsWechatHexFromIosFamily() {
        val (model, index) = firstModelVariant { true }
        val entry = jsonObject(
            "ver" to JsonString("8.0.70.3060"),
            "hex" to JsonString("0x18004730"),
            "xweb" to JsonString("1460149"),
            "mmwebsdk" to JsonString("20260502"),
        )
        assertCode(UaCodes.HEX_FAMILY_MISMATCH) {
            composer.buildUa(model, index, wechatShell, entry, "wifi")
        }
    }

    @Test
    fun rejectsWechatTripleThatMatchesNoVariantRecord() {
        val (model, index) = firstModelVariant { true }
        val entry = jsonObject(
            "ver" to JsonString("8.0.70.3060"),
            "hex" to JsonString("0x28004652"),
            "xweb" to JsonString("0000000"),
            "mmwebsdk" to JsonString("20260502"),
        )
        assertCode(UaCodes.LINKAGE_MISMATCH) {
            composer.buildUa(model, index, wechatShell, entry, "wifi")
        }
    }

    // ---------------------------------------------------------------- QQ 联动

    @Test
    fun rejectsQqModelWithoutPixelWidth() {
        val model = catalog.models.first { model ->
            model.objectAt("display")?.objectAt("physical")?.numberAt("width_px") == null
        }
        assertCode(UaCodes.MISSING_PIXEL_WIDTH) {
            composer.buildUa(model, 0, qqShell, qqEntry(), "wifi")
        }
    }

    @Test
    fun rejectsQqVersionWithoutAppId() {
        val model = modelWithWidth()
        val entry = jsonObject(
            "ver" to JsonString("9.2.90"),
            "build" to JsonString("14030"),
        )
        assertCode(UaCodes.MISSING_APPID) {
            composer.buildUa(model, 0, qqShell, entry, "wifi")
        }
    }

    @Test
    fun rejectsQqShellWithoutStatusBarTable() {
        val model = modelWithDensity()
        val shell = withoutField(qqShell, "tables")
        assertCode(UaCodes.MISSING_STATUS_BAR_DP_TABLE) {
            composer.buildUa(model, 0, shell, qqEntry(), "wifi")
        }
    }

    @Test
    fun rejectsQqModelWithoutStatusBarSource() {
        // JsonNull 表示「把这条观测删掉」，模拟既没有 status_bar_px 也没有 density_dpi 的机型。
        val model = modelWithOverrides(modelWithWidth(), mapOf("status_bar_px" to JsonNull))
        val stripped = JsonObject(
            model.fields + (
                "display" to JsonObject(
                    requireNotNull(model.objectAt("display")).fields + (
                        "physical" to JsonObject(
                            requireNotNull(model.objectAt("display")?.objectAt("physical"))
                                .fields - "density_dpi",
                        )
                        ),
                )
                ),
        )
        assertCode(UaCodes.MISSING_STATUS_BAR) {
            composer.buildUa(stripped, 0, qqShell, qqEntry(), "wifi")
        }
    }

    @Test
    fun rejectsQqShellWithoutDensityScaleConstant() {
        val model = modelWithOverrides(modelWithDensity(), mapOf("status_bar_px" to JsonNumber("102")))
        val shell = withoutConstant(qqShell, "density_scale")
        assertCode(UaCodes.MISSING_DENSITY_SCALE) {
            composer.buildUa(model, 0, shell, qqEntry(), "wifi")
        }
    }

    @Test
    fun rejectsQqShellWithoutFontScaleConstant() {
        val model = modelWithOverrides(
            modelWithDensity(),
            mapOf("status_bar_px" to JsonNumber("102"), "density_scale" to JsonNumber("0.9")),
        )
        val shell = withoutConstant(qqShell, "font_scale")
        assertCode(UaCodes.MISSING_FONT_SCALE) {
            composer.buildUa(model, 0, shell, qqEntry(), "wifi")
        }
    }

    // ---------------------------------------------------------------- 机型字段

    @Test
    fun rejectsModelVariantWithoutBuildId() {
        val (model, index) = firstModelVariant { variant ->
            variant.objectAt("build")?.textAt("id") == null
        }
        assertCode(UaCodes.MISSING_BUILD) {
            composer.buildUa(model, index, browserShell, null, "wifi")
        }
    }

    @Test
    fun rejectsVariantWithoutOsVersionInTemplate() {
        val (model, index) = firstModelVariant { true }
        val stripped = mapVariant(model, index) { variant -> withoutField(variant, "version") }
        // 浏览器/WebView 模板的 {os_version} 来源是 model.os.variants.version：
        // 在这一层取不到值时，Python 抛的是 variant_field_missing（不是 derived.os_version 那条）。
        assertCode(UaCodes.VARIANT_FIELD_MISSING) {
            composer.buildUa(stripped, index, browserShell, null, "wifi")
        }
    }

    @Test
    fun rejectsQqModelWithoutOsVersionWhenDerivingStatusBar() {
        val base = modelWithDensity()
        val stripped = mapVariant(base, 0) { variant -> withoutField(variant, "version") }
        assertCode(UaCodes.MISSING_OS_VERSION) {
            composer.buildUa(stripped, 0, qqShell, qqEntry(), "wifi")
        }
    }

    @Test
    fun rejectsInvalidVariantIndex() {
        val (model, _) = firstModelVariant { true }
        assertCode(UaCodes.INVALID_VARIANT_INDEX) {
            composer.buildUa(model, 99, browserShell, null, "wifi")
        }
    }

    @Test
    fun rejectsPlatformMismatch() {
        val (model, index) = firstModelVariant { true }
        val iosShell = catalog.shell("safari.ios")
        assertCode(UaCodes.PLATFORM_MISMATCH) {
            composer.buildUa(model, index, iosShell, null, "wifi")
        }
    }

    @Test
    fun rejectsNonStringTokenValue() {
        val (model, index) = firstModelVariant { true }
        val identity = requireNotNull(model.objectAt("identity"))
        val mutated = JsonObject(
            model.fields + ("identity" to JsonObject(identity.fields + ("model" to JsonBoolean(true)))),
        )
        assertCode(UaCodes.TOKEN_VALUE_INVALID) {
            composer.buildUa(mutated, index, browserShell, null, "wifi")
        }
    }

    // ---------------------------------------------------------------- 模板 / token

    @Test
    fun rejectsUndeclaredTemplateSlot() {
        val (model, index) = modelWithBuild()
        val shell = shellWithExtraToken(tokenShell, "probe", "constant", declared = false)
        assertCode(UaCodes.TOKEN_UNDECLARED) {
            composer.buildUa(model, index, shell, null, "wifi")
        }
    }

    @Test
    fun rejectsTokenWhoseConstantIsMissing() {
        val (model, index) = modelWithBuild()
        val shell = shellWithExtraToken(tokenShell, "probe", "constant", declared = true)
        assertCode(UaCodes.CONSTANT_MISSING) {
            composer.buildUa(model, index, shell, null, "wifi")
        }
    }

    @Test
    fun rejectsUnknownDerivedValue() {
        val (model, index) = modelWithBuild()
        val shell = shellWithExtraToken(tokenShell, "probe", "derived.nope", declared = true)
        assertCode(UaCodes.UNKNOWN_DERIVED) {
            composer.buildUa(model, index, shell, null, "wifi")
        }
    }

    @Test
    fun rejectsUnsupportedTokenSource() {
        val (model, index) = modelWithBuild()
        val shell = shellWithExtraToken(tokenShell, "probe", "mystery.source", declared = true)
        assertCode(UaCodes.UNSUPPORTED_TOKEN_SOURCE) {
            composer.buildUa(model, index, shell, null, "wifi")
        }
    }

    @Test
    fun rejectsSessionValueThatWasNotProvided() {
        val (model, index) = modelWithBuild()
        val shell = shellWithExtraToken(tokenShell, "probe", "session.rev", declared = true)
        assertCode(UaCodes.SESSION_MISSING) {
            composer.buildUa(model, index, shell, null, "wifi")
        }
    }

    @Test
    fun rejectsUnknownShellVariantId() {
        val (model, index) = firstModelVariant { true }
        assertCode(UaCodes.UNKNOWN_VARIANT) {
            composer.buildUa(
                model,
                index,
                browserShell,
                null,
                "wifi",
                UaSession(variantId = "no-such-variant"),
            )
        }
    }

    @Test
    fun rejectsInvalidNetType() {
        val (model, index) = firstModelVariant { true }
        assertCode(UaCodes.INVALID_NET_TYPE) {
            composer.buildUa(model, index, browserShell, null, "5gx")
        }
    }

    // ---------------------------------------------------------------- 灵魂 / 会话段

    @Test
    fun rejectsSoulShellWithoutAbiConstant() {
        val (model, index) = firstModelVariant { true }
        val shell = withoutConstant(soulShell, "soul_abi")
        val session = UaSession(soulToken = "dG9rZW4__0123456789abcdef0123456789abcdef", soulTime = "04201157")
        assertCode(UaCodes.MISSING_SOUL_ABI) {
            composer.buildUa(model, index, shell, soulEntry(), "wifi", session)
        }
    }

    @Test
    fun rejectsMalformedRevOverride() {
        val (model, index) = modelWithBuild()
        assertCode(UaCodes.INVALID_REV) {
            composer.buildUa(
                model,
                index,
                wechatShell,
                wechatEntry(),
                "wifi",
                UaSession(rev = "zzz"),
            )
        }
    }

    @Test
    fun rejectsMalformedMmwebidOverride() {
        val (model, index) = modelWithBuild()
        assertCode(UaCodes.INVALID_MMWEBID) {
            composer.buildUa(
                model,
                index,
                wechatShell,
                wechatEntry(),
                "wifi",
                UaSession(mmwebid = "12"),
            )
        }
    }

    // ---------------------------------------------------------------- 随机源与归一

    @Test
    fun usesInjectedRandomSourceWhenSessionDoesNotPin() {
        val (model, index) = modelWithBuild()
        val fixed = FixedRandomSource(byteValue = 0xAB, longValue = 123456789012L)
        val ua = UaComposer(fixed).buildUa(model, index, wechatShell, wechatEntry(), "wifi")
        assertTrue("REV 段必须来自注入的随机源：$ua", ua.contains("REV/" + "ab".repeat(20)))
        // nextLong(10^11, 10^12) = 10^11 + 123456789012 % (9 * 10^11)
        assertTrue("MMWEBID 段必须来自注入的随机源：$ua", ua.contains("MMWEBID/223456789012"))
    }

    @Test
    fun sessionVariantIdMakesSamplingIrrelevant() {
        val (model, index) = modelWithBuild()
        val variantId = catalog.versionEntries("wechat")
            .let { wechatShell.arrayAt("variants") }
            ?.items
            ?.first()
            ?.let { it as JsonObject }
            ?.textAt("id")
            ?: error("wechat 壳没有 variants")
        val session = UaSession(
            variantId = variantId,
            rev = "0".repeat(40),
            mmwebid = "123456789012",
        )
        val first = UaComposer(SeededRandomSource(1L))
            .buildUa(model, index, wechatShell, wechatEntry(), "wifi", session)
        val second = UaComposer(SeededRandomSource(2L))
            .buildUa(model, index, wechatShell, wechatEntry(), "wifi", session)
        assertEquals("session 钉死 variant 后，随机源不应影响结果", first, second)
        assertTrue(first.contains("REV/" + "0".repeat(40)))
    }

    @Test
    fun normalizesNetTypeAliases() {
        val (model, index) = modelWithBuild()
        val variantId = wechatShell.arrayAt("variants")?.items
            ?.first()
            ?.let { it as JsonObject }
            ?.textAt("id")
            ?: error("wechat 壳没有 variants")
        val base = UaSession(
            variantId = variantId,
            rev = "1".repeat(40),
            mmwebid = "123456789012",
        )
        val ua4g = composer.buildUa(model, index, wechatShell, wechatEntry(), "lte", base)
        val uaWifi = composer.buildUa(model, index, wechatShell, wechatEntry(), "wlan", base)
        val uaUnknown = composer.buildUa(model, index, wechatShell, wechatEntry(), "unknown", base)
        assertTrue(ua4g.contains("NetType/4G"))
        assertTrue(uaWifi.contains("NetType/WIFI"))
        assertTrue(uaUnknown.contains("NetType/UNKNOWN"))
        assertEquals("4G", UaComposer.normalizeNetType("LTE"))
        assertEquals("WIFI", UaComposer.normalizeNetType(" wifi "))
    }

    // ---------------------------------------------------------------- 版本池 / when 条件

    @Test
    fun rejectsQqVersionWithoutVer() {
        val model = modelWithWidth()
        assertCode(UaCodes.MISSING_VERSION) {
            composer.buildUa(model, 0, qqShell, jsonObject(), "wifi")
        }
    }

    @Test
    fun rejectsQqVersionWithoutBuildSeed() {
        val model = modelWithWidth()
        val entry = jsonObject(
            "ver" to JsonString("9.2.90"),
            "appid" to JsonString("537112567"),
        )
        assertCode(UaCodes.MISSING_QQ_BUILD) {
            composer.buildUa(model, 0, qqShell, entry, "wifi")
        }
    }

    @Test
    fun rejectsQqVersionWhoseVerCannotYieldSqVersion() {
        val model = modelWithWidth()
        val entry = jsonObject(
            "ver" to JsonString("9.2"),
            "appid" to JsonString("537112567"),
            "build" to JsonString("14030"),
        )
        assertCode(UaCodes.MISSING_SQ_VERSION) {
            composer.buildUa(model, 0, qqShell, entry, "wifi")
        }
    }

    @Test
    fun rejectsInvalidStatusBarOverride() {
        val model = modelWithOverrides(
            modelWithWidth(),
            mapOf("status_bar_px" to JsonString("abc")),
        )
        assertCode(UaCodes.INVALID_STATUS_BAR_OVERRIDE) {
            composer.buildUa(model, 0, qqShell, qqEntry(), "wifi")
        }
    }

    @Test
    fun rejectsInvalidDensityScaleOverride() {
        val model = modelWithOverrides(
            modelWithWidth(),
            mapOf("status_bar_px" to JsonNumber("102"), "density_scale" to JsonNumber("-1")),
        )
        assertCode(UaCodes.INVALID_DENSITY_SCALE_OVERRIDE) {
            composer.buildUa(model, 0, qqShell, qqEntry(), "wifi")
        }
    }

    @Test
    fun rejectsShellWithoutAnyMatchingVariant() {
        val (model, index) = firstModelVariant { true }
        val shell = shellWithVariants(browserShell) { variant ->
            JsonObject(variant.fields + ("when" to jsonObject("platform" to JsonString("ios"))))
        }
        assertCode(UaCodes.NO_MATCHING_VARIANT) {
            composer.buildUa(model, index, shell, null, "wifi")
        }
    }

    @Test
    fun rejectsUnknownWhenKey() {
        val (model, index) = firstModelVariant { true }
        val shell = shellWithVariants(browserShell) { variant ->
            JsonObject(variant.fields + ("when" to jsonObject("mystery" to JsonNumber("1"))))
        }
        assertCode(UaCodes.UNKNOWN_WHEN_KEY) {
            composer.buildUa(model, index, shell, null, "wifi")
        }
    }

    @Test
    fun rejectsShellVariantsThatAreNotAnArray() {
        val (model, index) = firstModelVariant { true }
        val shell = JsonObject(browserShell.fields + ("variants" to JsonString("x")))
        assertCode(UaCodes.SHELL_VARIANTS_INVALID) {
            composer.buildUa(model, index, shell, null, "wifi")
        }
    }

    @Test
    fun rejectsShellCollectionDocument() {
        val (model, index) = firstModelVariant { true }
        val document = JsonObject(mapOf("shells" to JsonArray(listOf(browserShell))))
        assertCode(UaCodes.SHELL_IS_COLLECTION) {
            composer.buildUa(model, index, document, null, "wifi")
        }
    }

    @Test
    fun rejectsTokenWithoutSource() {
        val (model, index) = modelWithBuild()
        val template = requireNotNull(tokenShell.textAt("template")) + " {probe}"
        val tokens = requireNotNull(tokenShell.objectAt("tokens"))
        val shell = JsonObject(
            tokenShell.fields + ("template" to JsonString(template)) + (
                "tokens" to JsonObject(tokens.fields + ("probe" to jsonObject()))
                ),
        )
        assertCode(UaCodes.TOKEN_SOURCE_MISSING) {
            composer.buildUa(model, index, shell, null, "wifi")
        }
    }

    // ---------------------------------------------------------------- 灵魂会话段（续）

    @Test
    fun rejectsSoulShellWithoutAbiSuffixConstant() {
        val (model, index) = firstModelVariant { true }
        val shell = withoutConstant(soulShell, "soul_abi_suffix")
        val session = UaSession(
            soulToken = "dG9rZW4__0123456789abcdef0123456789abcdef",
            soulTime = "04201157",
            soulAbi = "arm64-v8a",
        )
        assertCode(UaCodes.MISSING_SOUL_ABI_SUFFIX) {
            composer.buildUa(model, index, shell, soulEntry(), "wifi", session)
        }
    }

    @Test
    fun rejectsMalformedSoulTimeOverride() {
        val (model, index) = firstModelVariant { true }
        val session = UaSession(
            soulToken = "dG9rZW4__0123456789abcdef0123456789abcdef",
            soulTime = "99",
        )
        assertCode(UaCodes.INVALID_SOUL_TIME) {
            composer.buildUa(model, index, soulShell, soulEntry(), "wifi", session)
        }
    }

    @Test
    fun rejectsEmptySoulTokenOverride() {
        val (model, index) = firstModelVariant { true }
        val session = UaSession(soulToken = "", soulTime = "04201157")
        assertCode(UaCodes.INVALID_SOUL_TOKEN) {
            composer.buildUa(model, index, soulShell, soulEntry(), "wifi", session)
        }
    }

    // ---------------------------------------------------------------- when 条件与目录

    @Test
    fun acceptsVariantWhoseWhenMatchesManufacturerAndOsMajor() {
        val (model, index) = firstModelVariant { true }
        val manufacturer = requireNotNull(
            model.objectAt("identity")?.textAt("manufacturer"),
        ) { "机型缺 identity.manufacturer" }
        val variant = requireNotNull(model.objectAt("os")?.arrayAt("variants")?.items?.get(index))
        val major = requireNotNull((variant as JsonObject).textAt("version")).substringBefore('.')
        val shell = shellWithVariants(browserShell) { candidate ->
            JsonObject(
                candidate.fields + (
                    "when" to jsonObject(
                        "manufacturer" to JsonString(manufacturer),
                        "os_major" to JsonString(major),
                    )
                    ),
            )
        }
        val ua = composer.buildUa(model, index, shell, null, "wifi")
        assertTrue("when 命中时应当正常渲染：$ua", ua.startsWith("Mozilla/5.0 "))
    }

    @Test
    fun acceptsVariantWhoseWhenMaxOsAllowsCurrentVersion() {
        val (model, index) = firstModelVariant { true }
        val shell = shellWithVariants(browserShell) { candidate ->
            JsonObject(candidate.fields + ("when" to jsonObject("max_os" to JsonString("99"))))
        }
        assertTrue(composer.buildUa(model, index, shell, null, "wifi").startsWith("Mozilla/5.0 "))
    }

    @Test
    fun rejectsVariantWhoseWhenExcludesManufacturer() {
        val (model, index) = firstModelVariant { true }
        val shell = shellWithVariants(browserShell) { candidate ->
            JsonObject(candidate.fields + ("when" to jsonObject("manufacturer" to JsonString("apple"))))
        }
        assertCode(UaCodes.NO_MATCHING_VARIANT) {
            composer.buildUa(model, index, shell, null, "wifi")
        }
    }

    @Test
    fun catalogIndexesShippedSnapshot() {
        assertEquals(24, catalog.modelIds().size)
        val androidShells = catalog.shellIds().filter { it.endsWith(".android") }.toSet()
        assertEquals(
            setOf("browser.android", "webview.android", "wechat.android", "qq.android", "soul.android"),
            androidShells,
        )
        assertEquals("wechat.android", UaCatalog.shellIdFor(BrowserMode.WECHAT))
        assertEquals("qq.android", UaCatalog.shellIdFor(BrowserMode.QQ))
        assertEquals("browser.android", UaCatalog.shellIdFor(BrowserMode.BROWSER))
        assertEquals("webview.android", UaCatalog.shellIdFor(BrowserMode.WEBVIEW))
        assertEquals("soul.android", UaCatalog.shellIdFor(BrowserMode.SOUL))
        for (app in listOf("browser", "webview", "wechat", "qq", "soul")) {
            val keys = catalog.versionKeys(app)
            assertTrue("$app 的 Android 版本池不能为空", keys.isNotEmpty())
            for (key in keys) {
                assertEquals(key, catalog.versionEntry(app, key)?.textAt("ver"))
            }
        }
        assertEquals(catalog.dataVersion, DirectorySpecSnapshot(seedSnapshotDir()).dataVersion)
    }

    @Test
    fun rejectsUnknownSnapshotLookups() {
        val versionError = assertThrows(UaBuildException::class.java) {
            catalog.build(composer, "wechat.android", catalog.modelIds().first(), 0, "0.0.0-nope", "wifi")
        }
        assertEquals(UaCodes.UNKNOWN_VERSION, versionError.code)
        assertEquals(
            UaCodes.UNKNOWN_SHELL,
            assertThrows(UaBuildException::class.java) { catalog.shell("wechat.ios.nope") }.code,
        )
        assertEquals(
            UaCodes.UNKNOWN_MODEL,
            assertThrows(UaBuildException::class.java) { catalog.model("android:none:0") }.code,
        )
    }

    @Test
    fun rendersIosShellsWithOsUnderscoreAndDotted() {
        val model = iosModel()
        assertEquals("ios", model.textAt("platform"))
        val safari = catalog.shell("safari.ios")
        assertEquals(
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_6 like Mac OS X) AppleWebKit/605.1.15 " +
                "(KHTML, like Gecko) Version/17.6 Mobile/15E148 Safari/604.1",
            composer.buildUa(model, 0, safari, null, "wifi"),
        )
        val wechatIos = catalog.shell("wechat.ios")
        val entry = jsonObject("ver" to JsonString("8.0.71"), "hex" to JsonString("0x18004730"))
        assertEquals(
            "Mozilla/5.0 (iPhone; CPU iPhone OS 17_6 like Mac OS X) AppleWebKit/605.1.15 " +
                "(KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.71(0x18004730) " +
                "NetType/4G Language/zh_CN",
            composer.buildUa(model, 0, wechatIos, entry, "4g"),
        )
        assertCode(UaCodes.HEX_FAMILY_MISMATCH) {
            val androidHex = jsonObject(
                "ver" to JsonString("8.0.71"),
                "hex" to JsonString("0x28004652"),
            )
            composer.buildUa(model, 0, wechatIos, androidHex, "4g")
        }
    }

    /** 合成 iOS 机型：种子快照只有 Android 机型，iOS 分支用最小合法记录覆盖（数值取自 specs/models/ios.jsonl）。 */
    private fun iosModel(): JsonObject = jsonObject(
        "id" to JsonString("ios:apple:test-iphone-11"),
        "platform" to JsonString("ios"),
        "identity" to jsonObject(
            "manufacturer" to JsonString("Apple"),
            "brand" to JsonString("Apple"),
            "model" to JsonString("A2223"),
            "marketname" to JsonString("iPhone 11"),
            "device" to JsonString("iPhone12,1"),
            "product" to JsonString("iPhone12,1"),
        ),
        "os" to jsonObject(
            "variants" to JsonArray(
                listOf(
                    jsonObject(
                        "version" to JsonString("17.6"),
                        "sdk_int" to JsonNull,
                        "build" to jsonObject("id" to JsonNull),
                    ),
                ),
            ),
        ),
        "display" to jsonObject(
            "physical" to jsonObject(
                "width_px" to JsonNumber("828"),
                "density_dpi" to JsonNull,
            ),
            "css" to jsonObject(
                "width" to JsonNumber("414"),
                "height" to JsonNumber("896"),
                "pixel_ratio" to JsonNumber("2.0"),
            ),
            "vendor_overrides" to jsonObject(),
        ),
    )

    // ---------------------------------------------------------------- helpers

    private fun assertCode(expected: String, block: () -> Unit) {
        val error = assertThrows(UaBuildException::class.java) { block() }
        assertEquals("错误码必须与 Python 一致（${error.detail}）", expected, error.code)
    }

    private fun wechatEntry(): JsonObject = catalog.versionEntries("wechat").first()

    private fun soulEntry(): JsonObject = catalog.versionEntries("soul").first()

    /**
     * QQ 版本条目：必须**没有 tbs**——带 tbs 时壳 variants 会先按三元组联动过滤，
     * 缺字段用例会提前变成 ua.linkage_mismatch（Python 侧实测同此行为）。
     */
    private fun qqEntry(): JsonObject = catalog.versionEntries("qq").first { entry ->
        !entry.textAt("ver").isNullOrEmpty() &&
            !entry.textAt("appid").isNullOrEmpty() &&
            !entry.textAt("build").isNullOrEmpty() &&
            entry.textAt("tbs").isNullOrEmpty()
    }

    private fun firstModelVariant(predicate: (JsonObject) -> Boolean): Pair<JsonObject, Int> {
        for (model in catalog.models) {
            if (model.textAt("platform") != "android") continue
            val variants = model.objectAt("os")?.arrayAt("variants")?.items ?: continue
            for ((index, value) in variants.withIndex()) {
                if (value is JsonObject && predicate(value)) return model to index
            }
        }
        error("种子数据里找不到满足条件的 (机型, 系统变体)")
    }

    private fun modelWithBuild(): Pair<JsonObject, Int> = firstModelVariant { variant ->
        variant.objectAt("build")?.textAt("id") != null
    }

    private fun modelWithWidth(): JsonObject = catalog.models.first { model ->
        model.textAt("platform") == "android" &&
            model.objectAt("display")?.objectAt("physical")?.numberAt("width_px") != null
    }

    /** 带 density_dpi、且没有 status_bar_px 观测值的机型（QQ 状态栏推导走查表分支）。 */
    private fun modelWithDensity(): JsonObject {
        val base = modelWithWidth()
        val display = requireNotNull(base.objectAt("display"))
        val physical = requireNotNull(display.objectAt("physical"))
        val overrides = display.objectAt("vendor_overrides") ?: jsonObject()
        val patchedPhysical = JsonObject(physical.fields + ("density_dpi" to JsonNumber("440")))
        val patchedOverrides = JsonObject(overrides.fields - "status_bar_px" - "density_scale" - "font_scale")
        val patchedDisplay = JsonObject(
            display.fields + (
                "physical" to patchedPhysical
                ) + (
                "vendor_overrides" to patchedOverrides
                ),
        )
        return JsonObject(base.fields + ("display" to patchedDisplay))
    }

    private fun modelWithOverrides(model: JsonObject, overrides: Map<String, JsonValue>): JsonObject {
        val display = requireNotNull(model.objectAt("display"))
        val merged = LinkedHashMap<String, JsonValue>()
        display.objectAt("vendor_overrides")?.fields?.let(merged::putAll)
        overrides.forEach { (key, value) ->
            if (value is JsonNull) merged.remove(key) else merged[key] = value
        }
        val patchedDisplay = JsonObject(display.fields + ("vendor_overrides" to JsonObject(merged)))
        return JsonObject(model.fields + ("display" to patchedDisplay))
    }

    private fun shellWithVariants(
        shell: JsonObject,
        transform: (JsonObject) -> JsonObject,
    ): JsonObject {
        val variants = requireNotNull(shell.arrayAt("variants"))
        val items = variants.items.map { transform(it as JsonObject) }
        return JsonObject(shell.fields + ("variants" to JsonArray(items)))
    }

    private fun withoutConstant(shell: JsonObject, key: String): JsonObject {
        val constants = shell.objectAt("constants") ?: return shell
        return JsonObject(shell.fields + ("constants" to JsonObject(constants.fields - key)))
    }

    private fun withoutField(shell: JsonObject, key: String): JsonObject = JsonObject(shell.fields - key)

    private fun mapVariant(
        model: JsonObject,
        index: Int,
        transform: (JsonObject) -> JsonObject,
    ): JsonObject {
        val os = requireNotNull(model.objectAt("os"))
        val items = requireNotNull(os.arrayAt("variants")).items.toMutableList()
        items[index] = transform(items[index] as JsonObject)
        return JsonObject(model.fields + ("os" to JsonObject(os.fields + ("variants" to JsonArray(items)))))
    }

    /** 在模板末尾加一个槽位；[declared] 为 false 时不登记 token，用来验证 `ua.token_undeclared`。 */
    private fun shellWithExtraToken(
        shell: JsonObject,
        tokenName: String,
        source: String,
        declared: Boolean,
    ): JsonObject {
        val template = shell.textAt("template") + " {$tokenName}"
        val tokens = requireNotNull(shell.objectAt("tokens"))
        val patchedTokens = if (declared) {
            JsonObject(
                tokens.fields + (
                    tokenName to JsonObject(mapOf("source" to JsonString(source)))
                    ),
            )
        } else {
            tokens
        }
        return JsonObject(
            shell.fields + ("template" to JsonString(template)) + ("tokens" to patchedTokens),
        )
    }

    private fun jsonObject(vararg pairs: Pair<String, JsonValue>): JsonObject =
        JsonObject(linkedMapOf(*pairs))

    /** 固定值随机源：用于断言随机段确实走注入。 */
    private class FixedRandomSource(
        private val byteValue: Int,
        private val longValue: Long,
    ) : RandomSource {
        override fun nextBytes(size: Int): ByteArray = ByteArray(size) { byteValue.toByte() }
        override fun nextDouble(): Double = 0.5
        override fun nextLong(fromInclusive: Long, untilExclusive: Long): Long {
            require(untilExclusive > fromInclusive)
            return fromInclusive + longValue % (untilExclusive - fromInclusive)
        }
    }
}
