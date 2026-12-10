package com.scope.scanner.data

import androidx.room.Dao
import androidx.room.Insert
import androidx.room.Query
import kotlinx.coroutines.flow.Flow

/**
 * `scan_record` 的 DAO。
 *
 * 约定：
 * - 排序统一 `created_at DESC, id DESC`（同一毫秒内按插入顺序倒序，保证稳定）；
 * - 只暴露参数化查询，不做字符串拼接；
 * - 读接口给 Flow（历史页随写自动刷新），一次性读给 suspend 版本。
 */
@Dao
interface ScanRecordDao {

    @Insert
    suspend fun insert(record: ScanRecordEntity): Long

    /** 最近 [limit] 条，写库后自动重发。 */
    @Query("SELECT * FROM scan_record ORDER BY created_at DESC, id DESC LIMIT :limit")
    fun observeRecent(limit: Int): Flow<List<ScanRecordEntity>>

    /** 最近 [limit] 条（一次读）。 */
    @Query("SELECT * FROM scan_record ORDER BY created_at DESC, id DESC LIMIT :limit")
    suspend fun recent(limit: Int): List<ScanRecordEntity>

    @Query("SELECT * FROM scan_record WHERE id = :id")
    suspend fun findById(id: Long): ScanRecordEntity?

    /** 标记已打开；返回受影响行数。 */
    @Query("UPDATE scan_record SET opened = 1 WHERE id = :id")
    suspend fun markOpened(id: Long): Int

    @Query("DELETE FROM scan_record WHERE id = :id")
    suspend fun deleteById(id: Long): Int

    /** 清空全部记录（设置页「清空记录」）。 */
    @Query("DELETE FROM scan_record")
    suspend fun clear(): Int

    @Query("SELECT COUNT(*) FROM scan_record")
    suspend fun count(): Int

    /** 只保留最近 [keep] 条，防无限增长。 */
    @Query(
        "DELETE FROM scan_record WHERE id NOT IN " +
            "(SELECT id FROM scan_record ORDER BY created_at DESC, id DESC LIMIT :keep)",
    )
    suspend fun trim(keep: Int): Int
}
