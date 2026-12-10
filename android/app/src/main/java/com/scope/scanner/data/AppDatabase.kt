package com.scope.scanner.data

import android.content.Context
import androidx.room.Database
import androidx.room.Room
import androidx.room.RoomDatabase
import androidx.room.migration.Migration
import androidx.sqlite.db.SupportSQLiteDatabase

/**
 * 应用本地数据库（计划书 §8.1）。只放扫码记录，设置走 DataStore。
 *
 * 版本历史：
 * - v1：计划书 §8.1 的表结构。
 * - v2：加 `created_at` 索引——历史页按时间倒序取最近 N 条、清理旧记录都靠它；
 *   记录上千后没有索引就是全表扫描。
 *
 * 迁移策略：显式 [MIGRATION_1_2]（不销毁数据）；任何新版本都必须带迁移并补一条
 * `ScanRecordMigrationTest` 用例。
 */
@Database(
    entities = [ScanRecordEntity::class],
    version = AppDatabase.VERSION,
    exportSchema = true,
)
abstract class AppDatabase : RoomDatabase() {

    abstract fun scanRecordDao(): ScanRecordDao

    companion object {
        const val NAME: String = "scope.db"
        const val VERSION: Int = 2

        /** v1 → v2：补 created_at 索引。 */
        val MIGRATION_1_2: Migration = object : Migration(1, 2) {
            override fun migrate(db: SupportSQLiteDatabase) {
                db.execSQL(
                    "CREATE INDEX IF NOT EXISTS index_scan_record_created_at " +
                        "ON scan_record(created_at)",
                )
            }
        }

        /** Android 入口；单测用 in-memory builder 或迁移用例自行构造。 */
        fun create(context: Context): AppDatabase =
            Room.databaseBuilder(context, AppDatabase::class.java, NAME)
                .addMigrations(MIGRATION_1_2)
                .build()
    }
}
