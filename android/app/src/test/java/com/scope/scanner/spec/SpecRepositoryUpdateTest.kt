package com.scope.scanner.spec

import java.io.File
import org.junit.After
import org.junit.Assert.assertArrayEquals
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

/**
 * [SpecRepository] 的更新链路用例：真实本地 HTTP 服务（[LocalSpecServer]）+ 真实 EC P-256 签名。
 *
 * 覆盖计划书 §4.4 的失败语义与 t8 补充契约：正常安装、ETag 304、增量、保留 2 版、
 * 篡改文件、篡改 manifest、坏签名、未知 key_id、无签名（debug/release 两态）、断网、回滚。
 */
class SpecRepositoryUpdateTest {

    @Rule
    @JvmField
    val temp: TemporaryFolder = TemporaryFolder()

    private lateinit var server: LocalSpecServer

    private lateinit var specsRoot: File

    private val key = TestSigningKey.create("specs-test")

    private val trust: SpecTrustStore = SpecTrustStore.fromPem("specs-test", key.publicKeyPem)

    @Before
    fun setUp() {
        server = LocalSpecServer()
        server.start()
        specsRoot = temp.newFolder("specs")
    }

    @After
    fun tearDown() {
        server.close()
    }

    private fun repository(
        policy: SpecSignaturePolicy = SpecSignaturePolicy.REQUIRE,
        clientVersionCode: Int? = 10000,
        trustStore: SpecTrustStore = trust,
        channel: String = "stable",
        baseUrl: String = server.baseUrl,
    ): SpecRepository = SpecRepository(
        specsRoot = specsRoot,
        source = SpecRemoteSource(
            transport = HttpUrlTransport(connectTimeoutMs = 2000, readTimeoutMs = 5000),
            baseUrl = baseUrl,
            channel = channel,
        ),
        trust = trustStore,
        signaturePolicy = policy,
        clientVersionCode = clientVersionCode,
    )

    private fun activated(outcome: SpecUpdateOutcome): SpecUpdateOutcome.Activated {
        assertTrue("期望 Activated，实际 " + outcome, outcome is SpecUpdateOutcome.Activated)
        return outcome as SpecUpdateOutcome.Activated
    }

    private fun upToDate(outcome: SpecUpdateOutcome): SpecUpdateOutcome.UpToDate {
        assertTrue("期望 UpToDate，实际 " + outcome, outcome is SpecUpdateOutcome.UpToDate)
        return outcome as SpecUpdateOutcome.UpToDate
    }

    private fun failed(outcome: SpecUpdateOutcome, code: SpecErrorCode): SpecUpdateError {
        assertTrue("期望 Failed(" + code + ")，实际 " + outcome, outcome is SpecUpdateOutcome.Failed)
        val error = (outcome as SpecUpdateOutcome.Failed).error
        assertEquals("错误码不符，实际信息：" + error.message, code, error.code)
        return error
    }

    private fun assertNoStagingLeft() {
        val leftovers = specsRoot.listFiles()?.filter { it.name.startsWith(".staging-") } ?: emptyList()
        assertTrue("staging 未清理：" + leftovers.map { it.name }, leftovers.isEmpty())
    }

    // ------------------------------------------------------------------ 正常路径

    @Test
    fun installsSignedSnapshot() {
        val pack = buildPack(PackSpec(dataVersion = "2026.11.30.1"), signer = key)
        server.serve(pack, etag = "\"v1\"")

        val repo = repository()
        val outcome = activated(repo.checkForUpdate())
        val snapshot = outcome.snapshot

        assertEquals("2026.11.30.1", snapshot.dataVersion)
        assertEquals(SpecSnapshot.Kind.REMOTE, snapshot.kind)
        assertTrue(snapshot.signatureVerified)
        assertEquals("specs-test", snapshot.signatureKeyId)
        assertFalse(snapshot.isUnsignedRemote)
        assertTrue(snapshot.isTrusted)
        assertEquals(2, snapshot.androidModelCount)
        assertEquals(3, snapshot.manifest!!.files.size)
        assertEquals(3, outcome.downloadedFiles)
        assertEquals(0, outcome.reusedFiles)
        assertNull(outcome.previousDataVersion)

        assertArrayEquals(
            pack.files["models/android/00.jsonl"],
            snapshot.resolve("models/android/00.jsonl").readBytes(),
        )
        assertEquals("2026.11.30.1", File(specsRoot, "current").readText().trim())
        assertEquals("2026.11.30.1", repo.currentSnapshot()!!.dataVersion)
        assertTrue(File(specsRoot, "2026.11.30.1/.spec-meta.json").readText().contains("\"signed\": true"))
        assertNoStagingLeft()
    }

    @Test
    fun etagNotModifiedSkipsWork() {
        val pack = buildPack(PackSpec(dataVersion = "2026.11.30.1"), signer = key)
        server.serve(pack, etag = "\"v1\"")
        val repo = repository()
        activated(repo.checkForUpdate())

        val dataRequestsAfterInstall = server.dataRequests().size

        val second = upToDate(repo.checkForUpdate())

        assertEquals(SpecUpdateOutcome.UpToDate.Reason.NOT_MODIFIED, second.reason)
        assertTrue(
            "第二次 manifest 请求应带 If-None-Match，实际：" + server.requests(),
            server.requests().any { it.contains("/stable/manifest.json") && it.endsWith("|\"v1\"") },
        )
        assertEquals(1, repo.retainedSnapshots().size)
        assertEquals("304 不应重复下载数据文件", dataRequestsAfterInstall, server.dataRequests().size)
    }

    @Test
    fun incrementalUpdateDownloadsOnlyChangedFile() {
        server.serve(buildPack(PackSpec(dataVersion = "2026.11.30.1"), signer = key), etag = "\"v1\"")
        val repo = repository()
        activated(repo.checkForUpdate())

        server.clearRequests()
        val changed = buildPack(PackSpec(dataVersion = "2026.11.30.2", shellRecords = 2), signer = key)
        server.serve(changed, etag = "\"v2\"")

        val outcome = activated(repo.checkForUpdate())

        assertEquals("只应下载变化的 shells/wechat.json", listOf("/stable/shells/wechat.json"), server.dataRequests())
        assertEquals(1, outcome.downloadedFiles)
        assertEquals(2, outcome.reusedFiles)
        assertEquals("2026.11.30.1", outcome.previousDataVersion)
        assertEquals("2026.11.30.2", repo.currentSnapshot()!!.dataVersion)
    }

    @Test
    fun retainsOnlyTwoSnapshots() {
        val repo = repository()
        for (version in listOf("2026.11.30.1", "2026.11.30.2", "2026.11.30.3")) {
            server.serve(buildPack(PackSpec(dataVersion = version), signer = key), etag = "\"" + version + "\"")
            activated(repo.checkForUpdate())
        }

        assertEquals(
            listOf("2026.11.30.3", "2026.11.30.2"),
            repo.retainedSnapshots().map { it.dataVersion },
        )
        assertFalse("最旧快照应被清理", File(specsRoot, "2026.11.30.1").exists())
        assertTrue(File(specsRoot, "2026.11.30.2").isDirectory)
        assertEquals("2026.11.30.3", File(specsRoot, "current").readText().trim())
    }

    // ------------------------------------------------------------------ 篡改 / 签名

    @Test
    fun tamperedFileIsRejectedAndOldSnapshotSurvives() {
        server.serve(buildPack(PackSpec(dataVersion = "2026.11.30.1"), signer = key), etag = "\"v1\"")
        val repo = repository()
        activated(repo.checkForUpdate())
        val pointerBefore = File(specsRoot, "current").readText()
        val bytesBefore = File(specsRoot, "2026.11.30.1/models/android/00.jsonl").readBytes()

        // 只改「manifest 声明变了」的文件：未变化的文件会从旧快照复用，不会重新下载。
        val next = buildPack(PackSpec(dataVersion = "2026.11.30.2", shellRecords = 2), signer = key)
        val tamperedFiles = next.files.toMutableMap()
        tamperedFiles["shells/wechat.json"] = next.files["shells/wechat.json"]!!.copyOf().also { bytes ->
            bytes[0] = (bytes[0].toInt() xor 0x01).toByte()
        }
        server.serve(next.withFiles(tamperedFiles), etag = "\"v2\"")

        val error = failed(repo.checkForUpdate(), SpecErrorCode.ShaMismatch)

        assertTrue("错误信息应指出具体文件：" + error.message, error.message.contains("shells/wechat.json"))
        assertEquals(pointerBefore, File(specsRoot, "current").readText())
        assertArrayEquals(bytesBefore, File(specsRoot, "2026.11.30.1/models/android/00.jsonl").readBytes())
        assertEquals("2026.11.30.1", repo.currentSnapshot()!!.dataVersion)
        assertFalse(File(specsRoot, "2026.11.30.2").exists())
        assertNoStagingLeft()
    }

    @Test
    fun tamperedManifestFailsSignature() {
        server.serve(buildPack(PackSpec(dataVersion = "2026.11.30.1"), signer = key), etag = "\"v1\"")
        val repo = repository()
        activated(repo.checkForUpdate())

        val next = buildPack(PackSpec(dataVersion = "2026.11.30.2"), signer = key)
        val tamperedManifest = next.manifestBytes + " ".toByteArray(Charsets.UTF_8)
        server.serve(Pack(tamperedManifest, next.signatureBytes, next.files), etag = "\"v2\"")

        val error = failed(repo.checkForUpdate(), SpecErrorCode.SignatureInvalid)

        assertEquals(SpecSignatureFailure.MISMATCH, error.signatureFailure)
        assertEquals("2026.11.30.1", repo.currentSnapshot()!!.dataVersion)
        assertNoStagingLeft()
    }

    @Test
    fun badSignatureValueIsRejected() {
        val pack = buildPack(PackSpec(dataVersion = "2026.11.30.1"), signer = key)
        val corrupted = signatureDocument("specs-test", ByteArray(64) { index -> (index * 7 + 1).toByte() })
        server.serve(pack.withSignature(corrupted), etag = "\"v1\"")

        val error = failed(repository().checkForUpdate(), SpecErrorCode.SignatureInvalid)

        assertEquals(SpecSignatureFailure.MISMATCH, error.signatureFailure)
        assertNull(repository().currentSnapshot())
        assertFalse(File(specsRoot, "current").exists())
    }

    @Test
    fun unknownKeyIdIsRejected() {
        val pack = buildPack(
            PackSpec(dataVersion = "2026.11.30.1"),
            signer = key,
            signatureKeyId = "specs-unknown",
        )
        server.serve(pack, etag = "\"v1\"")

        val error = failed(repository().checkForUpdate(), SpecErrorCode.SignatureInvalid)

        assertEquals(SpecSignatureFailure.UNKNOWN_KEY_ID, error.signatureFailure)
        assertNull(repository().currentSnapshot())
    }

    @Test
    fun unsignedManifestIsRejectedInReleaseMode() {
        server.serve(buildPack(PackSpec(dataVersion = "2026.11.30.1")), etag = "\"v1\"")

        val error = failed(repository().checkForUpdate(), SpecErrorCode.SignatureInvalid)

        assertEquals(SpecSignatureFailure.UNSIGNED, error.signatureFailure)
        assertNull(repository().currentSnapshot())
        assertFalse(File(specsRoot, "current").exists())
    }

    @Test
    fun unsignedManifestIsAcceptedInDebugModeButMarked() {
        server.serve(buildPack(PackSpec(dataVersion = "2026.11.30.1")), etag = "\"v1\"")

        val outcome = activated(repository(policy = SpecSignaturePolicy.ALLOW_UNSIGNED).checkForUpdate())

        assertFalse(outcome.snapshot.signatureVerified)
        assertTrue("UI 必须能识别未签名数据", outcome.snapshot.isUnsignedRemote)
        assertFalse(outcome.snapshot.isTrusted)
        assertEquals(SpecSnapshot.Kind.REMOTE, outcome.snapshot.kind)
        assertNull(outcome.snapshot.signatureKeyId)
    }

    // ------------------------------------------------------------------ 网络 / manifest 门槛

    @Test
    fun releasePolicyReinstallsPreviouslyUnsignedSnapshot() {
        server.serve(buildPack(PackSpec(dataVersion = "2026.11.30.1")), etag = "\"v1\"")
        activated(repository(policy = SpecSignaturePolicy.ALLOW_UNSIGNED).checkForUpdate())

        val releaseRepo = repository(policy = SpecSignaturePolicy.REQUIRE)
        // R2：读侧先拒绝未签名快照，更新时等价于「没有当前快照」，走完整下载 + 验签。
        assertNull(releaseRepo.currentSnapshot())

        server.serve(buildPack(PackSpec(dataVersion = "2026.11.30.1"), signer = key), etag = "\"v1-signed\"")
        val outcome = activated(releaseRepo.checkForUpdate())

        assertEquals("2026.11.30.1", outcome.snapshot.dataVersion)
        assertTrue(outcome.snapshot.signatureVerified)
        assertFalse(outcome.snapshot.isUnsignedRemote)
        assertNotNull(releaseRepo.currentSnapshot())
    }

    @Test
    fun releasePolicyDoesNotServeUnsignedRemoteSnapshot() {
        server.serve(buildPack(PackSpec(dataVersion = "2026.11.30.1")), etag = "\"v1\"")
        activated(repository(policy = SpecSignaturePolicy.ALLOW_UNSIGNED).checkForUpdate())

        // R2：release 读侧不供给未签名远端快照（等价于没有当前快照 → 回退种子）
        assertNull(repository(policy = SpecSignaturePolicy.REQUIRE).currentSnapshot())
        // debug 策略仍可读（用于调试旧数据，UI 有「远端·未签名」标记）
        assertEquals(
            "2026.11.30.1",
            repository(policy = SpecSignaturePolicy.ALLOW_UNSIGNED).currentSnapshot()!!.dataVersion,
        )
    }

    @Test
    fun unconfiguredBaseUrlFailsExplicitlyWithoutNetwork() {
        val repo = repository(baseUrl = "")

        val error = failed(repo.checkForUpdate(), SpecErrorCode.NotConfigured)

        assertTrue(
            "应提示注入 SPEC_BASE_URL：" + error.message,
            error.message.contains("scope.specBaseUrl"),
        )
        assertNull(repo.currentSnapshot())
        assertFalse(File(specsRoot, "current").exists())
        assertTrue("未配置时不应发起任何请求", server.requests().isEmpty())
    }

    @Test
    fun networkFailureKeepsOldSnapshot() {
        server.serve(buildPack(PackSpec(dataVersion = "2026.11.30.1"), signer = key), etag = "\"v1\"")
        val repo = repository()
        activated(repo.checkForUpdate())

        server.close()
        failed(repo.checkForUpdate(), SpecErrorCode.Network)

        assertEquals("2026.11.30.1", repo.currentSnapshot()!!.dataVersion)
        assertTrue(File(specsRoot, "2026.11.30.1/models/android/00.jsonl").isFile)
    }

    @Test
    fun missingManifestIsNetworkFailure() {
        val error = failed(repository().checkForUpdate(), SpecErrorCode.Network)

        assertTrue(error.message.contains("404"))
    }

    @Test
    fun invalidManifestJsonIsRejected() {
        server.serveRawManifest("{not json".toByteArray(Charsets.UTF_8), etag = "\"bad\"")

        failed(repository().checkForUpdate(), SpecErrorCode.ManifestInvalid)
    }

    @Test
    fun unsupportedSchemaVersionIsRejected() {
        server.serve(
            buildPack(PackSpec(dataVersion = "2026.11.30.1", schemaVersion = 2), signer = key),
            etag = "\"v2\"",
        )

        failed(repository().checkForUpdate(), SpecErrorCode.VersionUnsupported)
        assertNull(repository().currentSnapshot())
    }

    @Test
    fun clientBelowMinVersionIsRejected() {
        server.serve(
            buildPack(PackSpec(dataVersion = "2026.11.30.1", minClientVersionCode = 20000), signer = key),
            etag = "\"v1\"",
        )

        failed(repository(clientVersionCode = 10000).checkForUpdate(), SpecErrorCode.ClientTooOld)
        assertNull(repository(clientVersionCode = 10000).currentSnapshot())
    }

    @Test
    fun recordsMismatchIsRejected() {
        val pack = buildPack(
            PackSpec(dataVersion = "2026.11.30.1", modelLines = 2, declaredModelRecords = 3),
            signer = key,
        )
        server.serve(pack, etag = "\"v1\"")

        failed(repository().checkForUpdate(), SpecErrorCode.RecordsMismatch)
        assertNull(repository().currentSnapshot())
    }

    // ------------------------------------------------------------------ 回滚

    @Test
    fun olderManifestDoesNotDowngrade() {
        server.serve(buildPack(PackSpec(dataVersion = "2026.11.30.2"), signer = key), etag = "\"v2\"")
        val repo = repository()
        activated(repo.checkForUpdate())

        server.serve(buildPack(PackSpec(dataVersion = "2026.11.30.1"), signer = key), etag = "\"v1\"")
        val outcome = upToDate(repo.checkForUpdate())

        assertEquals(SpecUpdateOutcome.UpToDate.Reason.SAME_OR_OLDER_VERSION, outcome.reason)
        assertEquals("2026.11.30.2", repo.currentSnapshot()!!.dataVersion)
        assertEquals(1, repo.retainedSnapshots().size)
        assertFalse(File(specsRoot, "2026.11.30.1").exists())
    }

    @Test
    fun failedUpdateCanBeRetriedAfterServerFixesData() {
        server.serve(buildPack(PackSpec(dataVersion = "2026.11.30.1"), signer = key), etag = "\"v1\"")
        val repo = repository()
        activated(repo.checkForUpdate())

        val broken = buildPack(PackSpec(dataVersion = "2026.11.30.2", shellRecords = 2), signer = key)
        val tampered = broken.files.toMutableMap()
        tampered["shells/wechat.json"] = "broken".toByteArray(Charsets.UTF_8)
        server.serve(broken.withFiles(tampered), etag = "\"v2bad\"")
        failed(repo.checkForUpdate(), SpecErrorCode.ShaMismatch)
        assertEquals("2026.11.30.1", repo.currentSnapshot()!!.dataVersion)

        server.serve(broken, etag = "\"v2\"")
        val outcome = activated(repo.checkForUpdate())
        assertEquals("2026.11.30.2", outcome.snapshot.dataVersion)
        assertEquals("2026.11.30.1", outcome.previousDataVersion)
    }

    // ------------------------------------------------------------------ 种子共存

    @Test
    fun seedDoesNotReplaceActivatedRemoteSnapshot() {
        server.serve(buildPack(PackSpec(dataVersion = "2026.11.30.1"), signer = key), etag = "\"v1\"")
        val repo = repository()
        activated(repo.checkForUpdate())

        val outcome = upToDate(repo.installSeed(repoDirectory("android/app/src/main/assets/spec-seed")))

        assertEquals(SpecUpdateOutcome.UpToDate.Reason.CURRENT_EXISTS, outcome.reason)
        assertEquals("2026.11.30.1", repo.currentSnapshot()!!.dataVersion)
        assertEquals(SpecSnapshot.Kind.REMOTE, repo.currentSnapshot()!!.kind)
        assertNotNull(repo.currentSnapshot()!!.manifest)
    }
}
