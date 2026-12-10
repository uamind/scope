package com.scope.scanner.data

import androidx.room.Room
import kotlinx.coroutines.flow.first
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertNotNull
import org.junit.Assert.assertTrue
import org.junit.Before
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * [ScanRecordDao] 的 JVM 集成测试：Robolectric 提供真实 Android SQLite，Room 用 in-memory 库。
 *
 * 不 mock DAO、不 mock Room；断言的是真实 SQL 行为（排序、LIMIT、UPDATE、DELETE、索引）。
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class ScanRecordDaoTest {

    private lateinit var db: AppDatabase
    private lateinit var dao: ScanRecordDao

    @Before
    fun setUp() {
        val context = RuntimeEnvironment.getApplication()
        db = Room.inMemoryDatabaseBuilder(context, AppDatabase::class.java)
            .allowMainThreadQueries()
            .build()
        dao = db.scanRecordDao()
    }

    @After
    fun tearDown() {
        db.close()
    }

    private fun row(
        createdAt: Long,
        raw: String = "raw-" + createdAt,
        opened: Boolean = false,
        elapsedMs: Long? = 1L,
    ): ScanRecordEntity = ScanRecordEntity(
        createdAt = createdAt,
        raw = raw,
        url = null,
        format = "QR_CODE",
        source = "camera",
        profileId = "android:xiaomi:23127pn0cc",
        mode = "wechat",
        opened = opened,
        elapsedMs = elapsedMs,
    )

    @Test
    fun insertsAndReadsById() = runBlocking {
        val id = dao.insert(row(createdAt = 1000L, raw = "hello"))

        assertTrue(id > 0L)
        val found = dao.findById(id)
        assertNotNull(found)
        assertEquals("hello", found!!.raw)
        assertEquals(1, dao.count())
    }

    @Test
    fun recentOrdersByCreatedAtDescThenIdDesc() = runBlocking {
        val first = dao.insert(row(createdAt = 2000L, raw = "older"))
        val second = dao.insert(row(createdAt = 3000L, raw = "newest"))
        // 同一毫秒内按 id 倒序，保证列表稳定。
        val third = dao.insert(row(createdAt = 3000L, raw = "same-ms"))

        val rows = dao.recent(10)

        assertEquals(listOf(third, second, first), rows.map { it.id })
        assertEquals(listOf("same-ms", "newest", "older"), rows.map { it.raw })
    }

    @Test
    fun recentRespectsLimit() = runBlocking {
        repeat(5) { index -> dao.insert(row(createdAt = 1000L + index)) }

        assertEquals(2, dao.recent(2).size)
        assertEquals("raw-1004", dao.recent(2).first().raw)
    }

    @Test
    fun observeRecentEmitsCurrentRows() = runBlocking {
        assertTrue(dao.observeRecent(10).first().isEmpty())

        dao.insert(row(createdAt = 1000L, raw = "flow"))

        val rows = dao.observeRecent(10).first()
        assertEquals(1, rows.size)
        assertEquals("flow", rows.single().raw)
    }

    @Test
    fun markOpenedSetsFlag() = runBlocking {
        val id = dao.insert(row(createdAt = 1000L))

        assertEquals(1, dao.markOpened(id))
        assertTrue(dao.findById(id)!!.opened)

        // 幂等：重复标记仍然命中一行，不报错。
        assertEquals(1, dao.markOpened(id))
    }

    @Test
    fun trimKeepsNewestRows() = runBlocking {
        repeat(5) { index -> dao.insert(row(createdAt = 1000L + index)) }

        val deleted = dao.trim(2)

        assertEquals(3, deleted)
        assertEquals(2, dao.count())
        assertEquals(listOf("raw-1004", "raw-1003"), dao.recent(10).map { it.raw })
    }

    @Test
    fun clearRemovesEverything() = runBlocking {
        dao.insert(row(createdAt = 1000L))
        dao.insert(row(createdAt = 2000L))

        assertEquals(2, dao.clear())

        assertEquals(0, dao.count())
        assertTrue(dao.recent(10).isEmpty())
    }

    @Test
    fun freshDatabaseHasCreatedAtIndex() {
        val cursor = db.query("PRAGMA index_list('scan_record')", null)
        val names = mutableSetOf<String>()
        cursor.use {
            while (it.moveToNext()) {
                names.add(it.getString(it.getColumnIndexOrThrow("name")))
            }
        }

        assertTrue("缺 created_at 索引：" + names, names.contains("index_scan_record_created_at"))
        assertFalse(names.contains("index_scan_record_raw"))
    }
}
