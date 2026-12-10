package com.scope.scanner.spec

import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Test

/**
 * R1：assets/spec-keys 信任表加载器。
 *
 * 关键约定：每个 PEM 独立解析，失败进 [SpecTrustStatus.failures] 并打日志，
 * 不允许「静默变成空表」——否则 release 会表现为「检查更新永远失败」且用户看不到原因。
 */
class SpecTrustLoaderTest {

    @Test
    fun loadsEveryPemAsKeyId() {
        val first = TestSigningKey.create("key-a")
        val second = TestSigningKey.create("key-b")
        val logs = mutableListOf<String>()

        val loaded = SpecTrustLoader.loadEntries(
            listOf(
                "key-a.pem" to first.publicKeyPem.toByteArray(Charsets.UTF_8),
                "key-b.pem" to second.publicKeyPem.toByteArray(Charsets.UTF_8),
            ),
            logger = { logs += it },
        )

        assertEquals(listOf("key-a", "key-b"), loaded.status.keyIds)
        assertTrue(loaded.status.failures.isEmpty())
        assertFalse(loaded.store.isEmpty)
        assertNotNull(loaded.store.publicKey("key-a"))
        assertNotNull(loaded.store.publicKey("key-b"))
        assertTrue(logs.any { it.contains("已加载公钥 key_id=key-a") })
        assertTrue(logs.any { it.contains("已加载公钥 key_id=key-b") })
    }

    @Test
    fun malformedPemIsReportedInsteadOfSilentlyDropped() {
        val logs = mutableListOf<String>()
        val loaded = SpecTrustLoader.loadEntries(
            listOf("broken.pem" to "not a PEM at all".toByteArray(Charsets.UTF_8)),
            logger = { logs += it },
        )

        assertTrue(loaded.store.isEmpty)
        assertEquals(1, loaded.status.failures.size)
        val failure = loaded.status.failures.single()
        assertEquals("broken.pem", failure.assetPath)
        assertEquals("broken", failure.keyId)
        assertTrue(failure.reason.isNotBlank())
        assertTrue(logs.any { it.contains("解析公钥失败") && it.contains("broken") })
    }

    @Test
    fun oneBadKeyDoesNotDropOtherKeys() {
        val good = TestSigningKey.create("good-key")
        val loaded = SpecTrustLoader.loadEntries(
            listOf(
                "good-key.pem" to good.publicKeyPem.toByteArray(Charsets.UTF_8),
                "bad.pem" to ByteArray(0),
            ),
        )

        assertEquals(listOf("good-key"), loaded.status.keyIds)
        assertEquals(1, loaded.status.failures.size)
        assertNotNull(loaded.store.publicKey("good-key"))
    }

    @Test
    fun emptyDirectoryLogsExplicitWarning() {
        val logs = mutableListOf<String>()
        val loaded = SpecTrustLoader.loadEntries(emptyList(), logger = { logs += it })

        assertTrue(loaded.store.isEmpty)
        assertTrue(loaded.status.isEmpty)
        assertTrue(loaded.status.failures.isEmpty())
        assertTrue(logs.any { it.contains("没有可用的公钥") })
    }
}
