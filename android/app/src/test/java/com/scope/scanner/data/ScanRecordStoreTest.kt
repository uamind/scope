package com.scope.scanner.data

import androidx.room.Room
import com.scope.scanner.profile.BrowserMode
import com.scope.scanner.scan.ScanResult
import com.scope.scanner.scan.ScanSource
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * [ScanRecordStore] 的 JVM 集成测试（Robolectric + in-memory Room）。
 *
 * 重点在隐私边界：无痕不落库、关闭「保留原文」只存 sha256 指纹；
 * 以及容量淘汰（[ScanRecordStore.DEFAULT_MAX_RECORDS] 语义）。
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class ScanRecordStoreTest {

    private lateinit var db: AppDatabase
    private lateinit var store: ScanRecordStore

    @Before
    fun setUp() {
        val context = RuntimeEnvironment.getApplication()
        db = Room.inMemoryDatabaseBuilder(context, AppDatabase::class.java)
            .allowMainThreadQueries()
            .build()
        store = ScanRecordStore(db.scanRecordDao(), clock = { 5_000L }, maxRecords = 3)
    }

    @After
    fun tearDown() {
        db.close()
    }

    private fun result(
        raw: String = "https://example.com/?q=1",
        url: String? = "https://example.com/?q=1",
        scannedAt: Long = 1_000L,
        source: ScanSource = ScanSource.CAMERA,
    ): ScanResult = ScanResult(
        raw = raw,
        format = "QR_CODE",
        source = source,
        url = url,
        scannedAt = scannedAt,
        elapsedMs = 18L,
    )

    @Test
    fun recordsAllFields() = runBlocking {
        val id = store.record(
            result = result(),
            profileId = "android:xiaomi:23127pn0cc",
            mode = BrowserMode.SOUL,
        )

        assertTrue(id != null && id > 0L)
        val rows = store.observeRecent(10).first()
        assertEquals(1, rows.size)
        val record = rows.single()
        assertEquals("https://example.com/?q=1", record.raw)
        assertEquals("https://example.com/?q=1", record.url)
        assertEquals("QR_CODE", record.format)
        assertEquals(ScanSource.CAMERA, record.source)
        assertEquals("android:xiaomi:23127pn0cc", record.profileId)
        assertEquals(BrowserMode.SOUL, record.mode)
        assertFalse(record.opened)
        assertEquals(18L, record.elapsedMs)
        assertEquals(1_000L, record.createdAt)
        assertTrue(record.hasRawContent)
        assertEquals("https://example.com/?q=1", record.displayText)
    }

    @Test
    fun redactsRawWhenKeepRawDisabled() = runBlocking {
        store.record(
            result = result(raw = "机密原文-WiFi密码"),
            profileId = "android:test:p",
            mode = BrowserMode.WECHAT,
            keepRaw = false,
        )

        val record = store.observeRecent(10).first().single()
        assertTrue("raw 应是 sha256 指纹：" + record.raw, record.raw.startsWith(ScanRecordStore.REDACTED_PREFIX))
        assertEquals(ScanRecordStore.REDACTED_PREFIX.length + 64, record.raw.length)
        assertFalse("不得保留原文", record.raw.contains("机密原文"))
        assertFalse(record.hasRawContent)
    }

    @Test
    fun redactedFingerprintIsStableForSameContent() = runBlocking {
        val first = store.record(
            result = result(raw = "same"),
            profileId = "p",
            mode = BrowserMode.WECHAT,
            keepRaw = false,
        )
        val second = store.record(
            result = result(raw = "same", scannedAt = 2_000L),
            profileId = "p",
            mode = BrowserMode.WECHAT,
            keepRaw = false,
        )
        assertTrue(first != null && second != null)
        val rows = store.observeRecent(10).first()
        assertEquals(2, rows.size)
        assertEquals(rows[0].raw, rows[1].raw)
    }

    @Test
    fun incognitoWritesNothing() = runBlocking {
        val id = store.record(
            result = result(),
            profileId = "p",
            mode = BrowserMode.WECHAT,
            incognito = true,
        )

        assertNull(id)
        assertEquals(0, store.count())
        assertTrue(store.observeRecent(10).first().isEmpty())
    }

    @Test
    fun trimsToMaxRecords() = runBlocking {
        repeat(5) { index ->
            store.record(
                result = result(raw = "raw-" + index, scannedAt = 1_000L + index),
                profileId = "p",
                mode = BrowserMode.WECHAT,
            )
        }

        assertEquals(3, store.count())
        assertEquals(listOf("raw-4", "raw-3", "raw-2"), store.observeRecent(10).first().map { it.raw })
    }

    @Test
    fun markOpenedAndClear() = runBlocking {
        val id = store.record(result = result(), profileId = "p", mode = BrowserMode.WECHAT)!!

        assertTrue(store.markOpened(id))
        assertTrue(store.observeRecent(10).first().single().opened)

        assertEquals(1, store.clear())
        assertEquals(0, store.count())
    }

    @Test
    fun usesClockWhenScannedAtIsMissing() = runBlocking {
        store.record(
            result = result(scannedAt = 0L, source = ScanSource.GALLERY),
            profileId = "p",
            mode = BrowserMode.WECHAT,
        )

        val record = store.observeRecent(10).first().single()
        assertEquals(5_000L, record.createdAt)
        assertEquals(ScanSource.GALLERY, record.source)
    }

    @Test
    fun unknownStoredWireValuesFallBack() = runBlocking {
        db.scanRecordDao().insert(
            ScanRecordEntity(
                createdAt = 1L,
                raw = "x",
                format = "QR_CODE",
                source = "telepathy",
                profileId = "p",
                mode = "unknown-shell",
            ),
        )

        val record = store.observeRecent(10).first().single()
        assertEquals(ScanSource.MANUAL, record.source)
        assertEquals(BrowserMode.Default, record.mode)
    }
}
