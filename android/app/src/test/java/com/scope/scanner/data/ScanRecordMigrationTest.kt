package com.scope.scanner.data

import android.database.sqlite.SQLiteDatabase
import androidx.room.Room
import kotlinx.coroutines.runBlocking
import org.junit.After
import org.junit.Assert.assertEquals
import org.junit.Assert.assertFalse
import org.junit.Assert.assertTrue
import org.junit.Test
import org.junit.runner.RunWith
import org.robolectric.RobolectricTestRunner
import org.robolectric.RuntimeEnvironment
import org.robolectric.annotation.Config

/**
 * 数据库迁移测试：手写一份 v1（计划书 §8.1 表结构）真实 SQLite 文件，
 * 再用带 [AppDatabase.MIGRATION_1_2] 的 Room 打开，断言数据保留 + 索引补齐 + 版本升到 2。
 *
 * 不依赖 Room 的 schema 资产与 instrumentation，纯 JVM（Robolectric 提供 SQLite）。
 */
@RunWith(RobolectricTestRunner::class)
@Config(sdk = [34])
class ScanRecordMigrationTest {

    private val context = RuntimeEnvironment.getApplication()
    private val databaseName = "scope-migration-test.db"

    @After
    fun tearDown() {
        context.deleteDatabase(databaseName)
    }

    private fun createV1Database() {
        context.deleteDatabase(databaseName)
        val file = context.getDatabasePath(databaseName)
        file.parentFile?.mkdirs()
        val database = SQLiteDatabase.openOrCreateDatabase(file, null)
        database.execSQL(
            "CREATE TABLE IF NOT EXISTS scan_record (" +
                "id INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL, " +
                "created_at INTEGER NOT NULL, " +
                "raw TEXT NOT NULL, " +
                "url TEXT, " +
                "format TEXT NOT NULL, " +
                "source TEXT NOT NULL, " +
                "profile_id TEXT NOT NULL, " +
                "mode TEXT NOT NULL, " +
                "opened INTEGER NOT NULL DEFAULT 0, " +
                "elapsed_ms INTEGER)",
        )
        database.execSQL(
            "INSERT INTO scan_record " +
                "(created_at, raw, url, format, source, profile_id, mode, opened, elapsed_ms) " +
                "VALUES (1000, 'legacy', 'https://example.com/x', 'QR_CODE', 'camera', " +
                "'android:xiaomi:23127pn0cc', 'wechat', 0, 42)",
        )
        database.execSQL("PRAGMA user_version = 1")
        database.close()
    }

    @Test
    fun migratesV1ToV2KeepingRowsAndAddingIndex() {
        createV1Database()

        val db = Room.databaseBuilder(context, AppDatabase::class.java, databaseName)
            .addMigrations(AppDatabase.MIGRATION_1_2)
            .allowMainThreadQueries()
            .build()
        try {
            val rows = runBlocking { db.scanRecordDao().recent(10) }
            assertEquals(1, rows.size)
            assertEquals("legacy", rows.single().raw)
            assertEquals("https://example.com/x", rows.single().url)
            assertEquals(42L, rows.single().elapsedMs)
            assertFalse(rows.single().opened)

            val names = indexNames(db)
            assertTrue("迁移后缺 created_at 索引：" + names, names.contains("index_scan_record_created_at"))
            assertEquals(AppDatabase.VERSION, db.openHelper.readableDatabase.version)
        } finally {
            db.close()
        }
    }

    @Test
    fun freshInstallMatchesMigratedSchema() {
        context.deleteDatabase(databaseName)
        val db = Room.databaseBuilder(context, AppDatabase::class.java, databaseName)
            .addMigrations(AppDatabase.MIGRATION_1_2)
            .allowMainThreadQueries()
            .build()
        try {
            assertEquals(AppDatabase.VERSION, db.openHelper.readableDatabase.version)
            assertTrue(indexNames(db).contains("index_scan_record_created_at"))
            assertTrue(runBlocking { db.scanRecordDao().recent(10).isEmpty() })
        } finally {
            db.close()
        }
    }

    private fun indexNames(db: AppDatabase): Set<String> {
        val cursor = db.query("PRAGMA index_list('scan_record')", null)
        val names = mutableSetOf<String>()
        cursor.use {
            while (it.moveToNext()) {
                names.add(it.getString(it.getColumnIndexOrThrow("name")))
            }
        }
        return names
    }
}
