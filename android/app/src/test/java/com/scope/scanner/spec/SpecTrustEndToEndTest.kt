package com.scope.scanner.spec

import java.io.File
import java.security.KeyFactory
import java.security.KeyPair
import java.security.PrivateKey
import java.security.spec.PKCS8EncodedKeySpec
import java.util.Base64
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * R1 端到端：真实 debug assets 公钥 + 测试私钥 + 本地 HTTP 规格仓库，
 * 走「manifest → 下载 → 验签 → 激活」全链路（REQUIRE 策略）。
 *
 * 测试公钥在 `src/debug/assets/spec-keys/t22-test-key.pem`，配对的私钥在
 * `src/test/resources/spec-keys/t22-test-key-private.pem`；release 不包含任何测试密钥。
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class SpecTrustEndToEndTest {

    private companion object {
        const val TEST_KEY_ID = "t22-test-key"
    }

    @Rule
    @JvmField
    val temp: TemporaryFolder = TemporaryFolder()

    private lateinit var server: LocalSpecServer

    @Before
    fun setUp() {
        server = LocalSpecServer()
        server.start()
    }

    @After
    fun tearDown() {
        server.close()
    }

    @Test
    fun debugAssetsTrustTableVerifiesSignedManifestEndToEnd() {
        val context = RuntimeEnvironment.getApplication()
        val loaded = SpecTrustLoader.load(context.assets)
        assertTrue("debug assets 应内置测试公钥：" + loaded.status.keyIds, loaded.status.keyIds.contains(TEST_KEY_ID))
        assertTrue(loaded.status.failures.isEmpty())

        val signer = testSigner(context)
        val pack = buildPack(PackSpec(dataVersion = "2026.12.02.1"), signer = signer)
        server.serve(pack, etag = "\"e2e-1\"")

        val repo = repository(temp.newFolder("specs-e2e"), loaded.store)
        val outcome = repo.checkForUpdate()

        assertTrue("期望 Activated，实际 " + outcome, outcome is SpecUpdateOutcome.Activated)
        val snapshot = (outcome as SpecUpdateOutcome.Activated).snapshot
        assertEquals("2026.12.02.1", snapshot.dataVersion)
        assertTrue(snapshot.signatureVerified)
        assertEquals(TEST_KEY_ID, snapshot.signatureKeyId)
        assertFalse(snapshot.isUnsignedRemote)
        assertNotNull(repo.currentSnapshot())
        assertEquals("2026.12.02.1", repo.currentSnapshot()!!.dataVersion)
    }

    @Test
    fun unknownKeyIdIsRejectedEndToEnd() {
        val context = RuntimeEnvironment.getApplication()
        val store = SpecTrustLoader.load(context.assets).store
        val stranger = TestSigningKey.create("not-in-assets")
        server.serve(buildPack(PackSpec(dataVersion = "2026.12.02.2"), signer = stranger), etag = "\"e2e-2\"")

        val specsRoot = temp.newFolder("specs-e2e-unknown")
        val outcome = repository(specsRoot, store).checkForUpdate()

        assertTrue("期望 Failed，实际 " + outcome, outcome is SpecUpdateOutcome.Failed)
        val error = (outcome as SpecUpdateOutcome.Failed).error
        assertEquals(SpecErrorCode.SignatureInvalid, error.code)
        assertEquals(SpecSignatureFailure.UNKNOWN_KEY_ID, error.signatureFailure)
        assertNull("验签失败不得激活快照", repository(specsRoot, store).currentSnapshot())
        assertFalse(File(specsRoot, "current").exists())
    }

    private fun repository(specsRoot: File, trust: SpecTrustStore): SpecRepository = SpecRepository(
        specsRoot = specsRoot,
        source = SpecRemoteSource(
            transport = HttpUrlTransport(connectTimeoutMs = 2000, readTimeoutMs = 5000),
            baseUrl = server.baseUrl,
            channel = "stable",
        ),
        trust = trust,
        signaturePolicy = SpecSignaturePolicy.REQUIRE,
        clientVersionCode = 10000,
    )

    /** 公钥从 debug assets 读、私钥从测试资源读，拼成签名用的 [KeyPair]。 */
    private fun testSigner(context: android.content.Context): TestSigningKey {
        val publicPem = context.assets.open("spec-keys/t22-test-key.pem")
            .bufferedReader(Charsets.UTF_8)
            .use { it.readText() }
        val publicKey = SpecPublicKeys.parsePem(publicPem)
        return TestSigningKey(TEST_KEY_ID, KeyPair(publicKey, privateKeyFromResources()))
    }

    private fun privateKeyFromResources(): PrivateKey {
        val stream = checkNotNull(javaClass.getResourceAsStream("/spec-keys/t22-test-key-private.pem")) {
            "缺少测试私钥 /spec-keys/t22-test-key-private.pem"
        }
        val pem = stream.bufferedReader(Charsets.UTF_8).use { it.readText() }
        val base64 = pem.lineSequence().filterNot { it.contains("-----") }.joinToString("\n")
        val der = Base64.getMimeDecoder().decode(base64)
        return KeyFactory.getInstance("EC").generatePrivate(PKCS8EncodedKeySpec(der))
    }
}
