package com.scope.scanner.spec

import java.io.File
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Rule
import org.junit.Test
import org.junit.rules.TemporaryFolder

/**
 * 种子快照安装（计划书 §3.3 冷启动第 1 步）：
 * 首装从 `assets/spec-seed` 落一份 SEED 快照；已有快照时不覆盖。
 */
class SpecSeedInstallTest {

    @Rule
    @JvmField
    val temp: TemporaryFolder = TemporaryFolder()

    private fun repository(specsRoot: File): SpecRepository = SpecRepository(
        specsRoot = specsRoot,
        source = SpecRemoteSource(
            transport = object : SpecHttpTransport {
                override fun get(url: String, ifNoneMatch: String?): SpecHttpResponse =
                    throw SpecUpdateException(SpecErrorCode.Network, "种子安装不应该联网")
            },
            baseUrl = "http://127.0.0.1:1",
        ),
        trust = SpecTrustStore.Empty,
        signaturePolicy = SpecSignaturePolicy.REQUIRE,
        clientVersionCode = 10000,
    )

    @Test
    fun installsShippedSeedOnFirstRun() {
        val specsRoot = temp.newFolder("specs")
        val repo = repository(specsRoot)
        val seedDir = repoDirectory("android/app/src/main/assets/spec-seed")
        assertTrue("缺少种子目录：" + seedDir.absolutePath, seedDir.isDirectory)

        val outcome = repo.installSeed(seedDir)

        assertTrue("期望 Activated，实际 " + outcome, outcome is SpecUpdateOutcome.Activated)
        val snapshot = (outcome as SpecUpdateOutcome.Activated).snapshot
        assertEquals(SpecSnapshot.Kind.SEED, snapshot.kind)
        assertTrue(snapshot.dataVersion.startsWith("seed-"))
        assertFalse(snapshot.signatureVerified)
        assertFalse("种子不是「未签名远端数据」", snapshot.isUnsignedRemote)
        assertTrue(snapshot.isTrusted)
        assertEquals(1, snapshot.modelShards.size)
        assertEquals(24, snapshot.androidModelCount)
        assertTrue(snapshot.resolve("models/android/seed.jsonl").isFile)
        assertTrue(snapshot.resolve("shells/wechat.json").isFile)
        assertEquals(snapshot.dataVersion, File(specsRoot, "current").readText().trim())
        assertTrue(
            File(specsRoot, snapshot.dataVersion + "/.spec-meta.json").readText().contains("\"kind\": \"seed\""),
        )
        assertEquals(1, repo.retainedSnapshots().size)
        assertTrue(
            "staging 未清理",
            specsRoot.listFiles()!!.none { it.name.startsWith(".staging-") },
        )

        val again = repo.installSeed(seedDir)
        assertTrue(again is SpecUpdateOutcome.UpToDate)
        assertEquals(
            SpecUpdateOutcome.UpToDate.Reason.CURRENT_EXISTS,
            (again as SpecUpdateOutcome.UpToDate).reason,
        )
        assertEquals(1, repo.retainedSnapshots().size)
    }

    @Test
    fun rejectsFullManifestAsSeed() {
        val specsRoot = temp.newFolder("specs")
        val fakeSeed = temp.newFolder("fake-seed")
        val pack = buildPack(PackSpec(dataVersion = "2026.11.30.1"))
        File(fakeSeed, "manifest.seed.json").writeBytes(pack.manifestBytes)
        pack.files.forEach { (path, bytes) ->
            File(fakeSeed, path).apply {
                parentFile?.mkdirs()
                writeBytes(bytes)
            }
        }

        val outcome = repository(specsRoot).installSeed(fakeSeed)

        assertTrue(outcome is SpecUpdateOutcome.Failed)
        assertEquals(
            SpecErrorCode.ManifestInvalid,
            (outcome as SpecUpdateOutcome.Failed).error.code,
        )
        assertFalse(File(specsRoot, "current").exists())
    }
}
