package com.scope.scanner.browser

import com.scope.scanner.spec.JsonNumber
import com.scope.scanner.spec.JsonObject
import com.scope.scanner.spec.JsonString
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * 指纹注入脚本的生成契约（计划书 §6.2）。
 *
 * 重点不是「字符串里有某个值」，而是四条硬约束：只覆写 getter、每块单独 try/catch、
 * 确定性（两次生成逐字节一致）、幂等（带标记，重复注入直接返回）。
 */
class FingerprintScriptTest {

    private val chromeUa =
        "Mozilla/5.0 (Linux; Android 14; 23127PN0CC Build/UKQ1.230804.001; wv) " +
            "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/128.0.6613.127 Mobile Safari/537.36"

    private fun fullFingerprint() = Fingerprint(
        userAgent = chromeUa,
        screenWidth = 393,
        screenHeight = 873,
        availWidth = 393,
        availHeight = 851,
        devicePixelRatio = "2.75",
        webglVendor = "Qualcomm",
        webglRenderer = "Adreno (TM) 750",
        maxTextureSize = 16384,
        connectionType = "wifi",
        effectiveType = "4g",
        canvasNoiseSeed = 12345,
    )

    @Test
    fun `script is a self invoked function with outer try catch`() {
        val script = FingerprintScript.build(fullFingerprint())
        assertTrue("必须是 IIFE：$script", script.startsWith("(function(){try{"))
        assertTrue("必须以 catch 收尾：$script", script.endsWith("}})();"))
        assertEquals("花括号必须配平（生成器拼串不能漏）", script.count { it == '{' }, script.count { it == '}' })
    }

    @Test
    fun `every injected value goes through defineProperty getters`() {
        val script = FingerprintScript.build(fullFingerprint())
        assertTrue("必须用 defineProperty 改写 getter", script.contains("Object.defineProperty"))
        assertTrue("getter 形态固定", script.contains("get:function(){return v;}"))
        assertTrue("UA 注入", script.contains("f(navigator,'userAgent','$chromeUa')"))
        assertTrue("appVersion 必须与 UA 同源", script.contains("f(navigator,'appVersion','${
            FingerprintScript.appVersionOf(chromeUa)
        }')"))
        assertTrue("platform 固定 Linux armv8l", script.contains("f(navigator,'platform','Linux armv8l')"))
        assertTrue("并发/内存/触摸点", script.contains("f(navigator,'hardwareConcurrency',8)"))
        assertTrue(script.contains("f(navigator,'deviceMemory',6)"))
        assertTrue(script.contains("f(navigator,'maxTouchPoints',5)"))
        assertTrue("screen 尺寸", script.contains("f(screen,'width',393)"))
        assertTrue("availHeight 单独给值", script.contains("f(screen,'availHeight',851)"))
        assertTrue("dpr 保留小数", script.contains("f(window,'devicePixelRatio',2.75)"))
    }

    @Test
    fun `time zone and offset are injected together`() {
        val script = FingerprintScript.build(fullFingerprint())
        assertTrue("时区名", script.contains("o.timeZone='Asia/Shanghai'"))
        assertTrue("时区偏移必须配套（东八区 -480）", script.contains("Date.prototype.getTimezoneOffset=function(){return -480;}"))
    }

    @Test
    fun `webgl vendor and renderer are injected through getParameter`() {
        val script = FingerprintScript.build(fullFingerprint())
        assertTrue("UNMASKED_VENDOR_WEBGL", script.contains("if(n===37445)return 'Qualcomm';"))
        assertTrue("UNMASKED_RENDERER_WEBGL", script.contains("if(n===37446)return 'Adreno (TM) 750';"))
        assertTrue("MAX_TEXTURE_SIZE", script.contains("if(n===3379)return 16384;"))
        assertTrue("WebGL2 也要覆盖", script.contains("WebGL2RenderingContext"))
    }

    @Test
    fun `connection fields only injected when profile has them`() {
        val withConn = FingerprintScript.build(fullFingerprint())
        assertTrue(withConn.contains("f(c,'type','wifi')"))
        assertTrue(withConn.contains("f(c,'effectiveType','4g')"))
        val noConn = FingerprintScript.build(fullFingerprint().copy(connectionType = null, effectiveType = null))
        assertFalse("没有网络类型就不要注入（不新增不存在的对象）", noConn.contains("effectiveType"))
    }

    @Test
    fun `missing screen and webgl fields are skipped instead of faked`() {
        val sparse = FingerprintScript.build(
            Fingerprint(userAgent = chromeUa, screenWidth = null, screenHeight = null),
        )
        assertFalse("没有屏参就不要写 screen.width", sparse.contains("'width'"))
        assertFalse("没有 WebGL 数据就不要碰 getParameter", sparse.contains("37445"))
        assertTrue("UA 仍然注入", sparse.contains("f(navigator,'userAgent'"))
    }

    @Test
    fun `script is deterministic for the same fingerprint`() {
        assertEquals(
            "同一指纹两次生成必须逐字节一致（可回归）",
            FingerprintScript.build(fullFingerprint()),
            FingerprintScript.build(fullFingerprint()),
        )
    }

    @Test
    fun `script is idempotent through a non enumerable marker`() {
        val script = FingerprintScript.build(fullFingerprint())
        assertTrue("重复注入要能识别", script.contains("if(window.__scopeFp){return;}"))
        assertTrue("标记不可枚举", script.contains("enumerable:false"))
    }

    @Test
    fun `each block is guarded so a page breaking field cannot blank the page`() {
        val script = FingerprintScript.build(fullFingerprint())
        val guards = Regex("""catch\(e\)\{\}""").findAll(script).count()
        assertTrue("一个注入块一处兜底，实际只有 $guards 处", guards >= 8)
    }

    @Test
    fun `quotes and script closing tags are escaped`() {
        val nasty = "Mozilla/5.0 (x); alert('pwn') </script>\nY"
        val script = FingerprintScript.build(Fingerprint(userAgent = nasty))
        assertTrue("单引号要转义", script.contains("\\'"))
        assertFalse("不能出现裸的 </script>", script.contains("</script>"))
        assertTrue("斜杠要转义", script.contains("<\\/script>"))
        assertEquals(
            "转义后仍是单行字符串",
            script.lines().size,
            script.replace("\\n", "").lines().size,
        )
    }

    @Test
    fun `app version strips the mozilla prefix like chrome does`() {
        assertTrue(FingerprintScript.appVersionOf(chromeUa).startsWith("5.0 (Linux; Android 14"))
        assertEquals("没有前缀就原样返回", "custom/1.0", FingerprintScript.appVersionOf("custom/1.0"))
    }

    // ---- Fingerprint.fromModel：从机型规范推导，缺字段就留 null ----

    @Test
    fun `fromModel derives screen from physical pixels divided by dpr`() {
        val model = JsonObject(
            mapOf(
                "display" to JsonObject(
                    mapOf(
                        "css" to JsonObject(
                            mapOf("pixel_ratio" to JsonNumber("2.75")),
                        ),
                        "physical" to JsonObject(
                            mapOf(
                                "width_px" to JsonNumber("1080"),
                                "height_px" to JsonNumber("2400"),
                                "density_dpi" to JsonNumber("440"),
                            ),
                        ),
                    ),
                ),
            ),
        )
        val fp = Fingerprint.fromModel(model, userAgent = chromeUa, netType = "WIFI", profileId = "android:xiaomi:23127pn0cc")
        assertEquals(393, fp.screenWidth)
        assertEquals(873, fp.screenHeight)
        assertEquals("2.75", fp.devicePixelRatio)
        assertEquals("wifi", fp.connectionType)
        assertEquals("4g", fp.effectiveType)
        assertEquals(5, fp.maxTouchPoints)
        assertNull("规范里没有 WebGL 就不编", fp.webglRenderer)
    }

    @Test
    fun `fromModel keeps css pixels as is and prefers them over physical`() {
        val model = JsonObject(
            mapOf(
                "display" to JsonObject(
                    mapOf(
                        "css" to JsonObject(
                            mapOf("width" to JsonNumber("412"), "height" to JsonNumber("915")),
                        ),
                        "physical" to JsonObject(
                            mapOf("width_px" to JsonNumber("1080"), "height_px" to JsonNumber("2400")),
                        ),
                    ),
                ),
            ),
        )
        val fp = Fingerprint.fromModel(model, chromeUa, "5G", "android:x:y")
        assertEquals(412, fp.screenWidth)
        assertEquals(915, fp.screenHeight)
        assertNull("没有 pixel_ratio / density 时不编 dpr", fp.devicePixelRatio)
        assertEquals("cellular", fp.connectionType)
    }

    @Test
    fun `fromModel marks tablets with ten touch points and reads webgl`() {
        val model = JsonObject(
            mapOf(
                "display" to JsonObject(mapOf("form_factor" to JsonString("tablet"))),
                "webgl" to JsonObject(
                    mapOf(
                        "vendor" to JsonString("ARM"),
                        "renderer" to JsonString("Mali-G715"),
                        "max_texture_size" to JsonNumber("8192"),
                    ),
                ),
            ),
        )
        val fp = Fingerprint.fromModel(model, chromeUa, "4G", "android:x:tablet")
        assertEquals(10, fp.maxTouchPoints)
        assertEquals("ARM", fp.webglVendor)
        assertEquals("Mali-G715", fp.webglRenderer)
        assertEquals(8192, fp.maxTextureSize)
        assertEquals("cellular", fp.connectionType)
    }

    @Test
    fun `stable seed is deterministic per profile and differs across profiles`() {
        assertEquals(Fingerprint.stableSeed("android:xiaomi:23127pn0cc"), Fingerprint.stableSeed("android:xiaomi:23127pn0cc"))
        assertFalse(Fingerprint.stableSeed("android:xiaomi:23127pn0cc") == Fingerprint.stableSeed("android:honor:amg-an00"))
        assertTrue("种子必须非负", Fingerprint.stableSeed("android:a:b") >= 0)
    }

    @Test
    fun `dpr formatting drops the trailing dot zero`() {
        assertEquals("3", Fingerprint.formatDpr(3.0))
        assertEquals("2.75", Fingerprint.formatDpr(2.75))
        assertEquals("1.5", Fingerprint.formatDpr(1.5))
    }
}
