package com.scope.scanner.app

import android.content.Context
import com.scope.scanner.data.SettingsState
import com.scope.scanner.profile.BrowserMode
import com.scope.scanner.spec.HttpUrlTransport
import com.scope.scanner.spec.SpecRemoteSource
import com.scope.scanner.spec.SpecRepository
import com.scope.scanner.spec.SpecSignaturePolicy
import com.scope.scanner.ui.state.SpecLoadResult
import com.scope.scanner.ui.state.SpecSource
import com.scope.scanner.ui.state.UaPreviewResult
import java.io.File
import kotlinx.coroutines.runBlocking
import org.junit.Assert.assertEquals
import org.junit.Assert.assertNotEquals
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * 真实规格数据接线（t15 验收：切机型后 UA 摘要变化）。
 *
 * 这里不用 mock：Robolectric 提供真实 AssetManager，
 * - 从 APK 的 assets/spec-seed 解包 → SpecRepository.installSeed → currentSnapshot 全套走一遍；
 * - UaCatalog 解析 24 机型 / 5 壳 / 5 版本池；
 * - UaComposer 真合成 UA（不是拼字符串的假实现）。
 *
 * 地址用 example.invalid，测试不触网（种子安装是纯本地复制）。
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class AndroidSpecPortTest {

    private lateinit var context: Context
    private lateinit var port: AndroidSpecPort

    @Before
    fun setUp() {
        context = RuntimeEnvironment.getApplication()
        val specsRoot = File(context.filesDir, "specs-" + System.nanoTime())
        val repository = SpecRepository(
            specsRoot = specsRoot,
            source = SpecRemoteSource(
                transport = HttpUrlTransport(),
                baseUrl = "https://example.invalid",
                channel = "stable",
            ),
            signaturePolicy = SpecSignaturePolicy.ALLOW_UNSIGNED,
            clientVersionCode = 10_000,
        )
        port = AndroidSpecPort(context, repository)
    }

    @Test
    fun seedIsUnpackedFromAssetsAndBecomesCurrentSnapshot() = runBlocking {
        val loaded = port.load()
        assertTrue("种子加载必须成功：" + loaded, loaded is SpecLoadResult.Loaded)
        val info = (loaded as SpecLoadResult.Loaded).info

        assertEquals("seed-2026.11.30.1", info.dataVersion)
        assertEquals(SpecSource.SEED, info.source)
        assertEquals(24, info.modelCount)
        assertEquals(24, info.devices.size)
        assertTrue("种子是随包冻结的，不算未签名远端数据", !info.signed || info.source == SpecSource.SEED)

        val xiaomi = info.devices.firstOrNull { it.profileId == SettingsState.DEFAULT_PROFILE_ID }
            ?: info.devices.first()
        assertTrue("机型展示名不能为空", xiaomi.displayName.isNotBlank())
        assertTrue("副标题要带 Android 版本", xiaomi.subtitle.contains("Android"))
        assertEquals(xiaomi.profileId, port.deviceProfile(xiaomi.profileId)?.profileId)
    }

    @Test
    fun uaPreviewChangesWithModelAndMode() = runBlocking {
        val info = (port.load() as SpecLoadResult.Loaded).info
        val xiaomi = info.devices.firstOrNull { it.profileId == SettingsState.DEFAULT_PROFILE_ID }
            ?: info.devices.first()
        val other = info.devices.first { it.profileId != xiaomi.profileId }

        val xiaomiWechat = port.uaPreview(xiaomi.profileId, BrowserMode.WECHAT, "WIFI")
        assertTrue("微信壳必须合成成功：" + xiaomiWechat, xiaomiWechat is UaPreviewResult.Ok)
        val ua = (xiaomiWechat as UaPreviewResult.Ok).ua
        assertTrue("微信 UA 必须带 MicroMessenger", ua.contains("MicroMessenger"))
        assertTrue("UA 必须是单行可打印", ua.none { it == '\n' } && ua.startsWith("Mozilla/5.0 (Linux; Android"))

        // 换机型：UA 必须不同
        val otherWechat = port.uaPreview(other.profileId, BrowserMode.WECHAT, "WIFI")
        assertTrue(otherWechat is UaPreviewResult.Ok)
        assertNotEquals(ua, (otherWechat as UaPreviewResult.Ok).ua)

        // 换壳：UA 必须不同
        val xiaomiBrowser = port.uaPreview(xiaomi.profileId, BrowserMode.BROWSER, "WIFI")
        assertTrue(xiaomiBrowser is UaPreviewResult.Ok)
        assertNotEquals(ua, (xiaomiBrowser as UaPreviewResult.Ok).ua)

        // 换网络：UA 里的 NetType 段要跟着变
        val xiaomiFourG = port.uaPreview(xiaomi.profileId, BrowserMode.WECHAT, "4G")
        assertTrue(xiaomiFourG is UaPreviewResult.Ok)
        assertTrue((xiaomiFourG as UaPreviewResult.Ok).ua.contains("NetType/4G"))
    }

    @Test
    fun unknownModelIsReportedNotFaked() = runBlocking {
        port.load()
        val missing = port.uaPreview("android:none:missing", BrowserMode.WECHAT, "WIFI")
        assertTrue(missing is UaPreviewResult.Unavailable)
        assertEquals(null, port.deviceProfile("android:none:missing"))
    }

    @Test
    fun seedInstallIsIdempotent() = runBlocking {
        port.load()
        val again = port.load()
        assertTrue(again is SpecLoadResult.Loaded)
        assertEquals(24, (again as SpecLoadResult.Loaded).info.devices.size)
    }
}
