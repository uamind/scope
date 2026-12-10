# 本地存储：DataStore 设置 + Room 扫码记录

> 计划书 [§8 数据与隐私](../../docs/plans/2026-11-30-scope-android-scanner-plan.md) 的落地（t9）。
> 代码：`android/app/src/main/java/com/scope/scanner/data/`；用例：`android/app/src/test/java/com/scope/scanner/data/`。

## 1. 两块存储，职责不混

| 存储 | 内容 | 实现 | 入口 |
|---|---|---|---|
| 设置 | 12 个用户偏好 | DataStore Preferences（`files/datastore/settings.preferences_pb`） | [`SettingsStore`](../../android/app/src/main/java/com/scope/scanner/data/SettingsStore.kt) |
| 扫码记录 | `scan_record` 表 | Room（`scope.db`，v2） | [`ScanRecordStore`](../../android/app/src/main/java/com/scope/scanner/data/ScanRecordStore.kt) / [`ScanRecordDao`](../../android/app/src/main/java/com/scope/scanner/data/ScanRecordDao.kt) |

设置与记录**不互相引用**：记录里的 `profile_id` / `mode` 是落库那一刻的快照，之后改设置不回溯历史。

## 2. 设置键契约（DataStore）

键名 = [`SettingsState`](../../android/app/src/main/java/com/scope/scanner/data/SettingsState.kt) 字段名，**改名会丢用户设置**。

| key | 类型 | 默认值 | 备注 |
|---|---|---|---|
| `profileId` | String | `android:xiaomi:23127pn0cc` | 机型主键；null 时按默认写回 |
| `osVariant` | String? | null | 机型系统变体；null = 默认变体 |
| `mode` | String | `wechat` | [`BrowserMode`](../../android/app/src/main/java/com/scope/scanner/profile/BrowserMode.kt) 的 wire 值 |
| `netType` | String | `WIFI` | `WIFI` / `5G` / `4G` |
| `theme` | String | `system` | `system` / `light` / `dark` |
| `autoScan` | Boolean | false | 进扫码页即开相机 |
| `sound` | Boolean | true | 命中提示音 |
| `vibrate` | Boolean | true | 命中震动 |
| `incognito` | Boolean | false | 无痕：不落 Room |
| `keepRaw` | Boolean | true | 关闭后 raw 只存 sha256 指纹 |
| `specChannel` | String | `stable` | `stable` / `beta` |
| `lastSpecCheckAt` | Long? | null | 上次检查规格更新的 epoch millis |

- 缺键一律回落 `SettingsState.Default`；**未知枚举 wire 值**（旧版本/手改）按枚举 `fromWire` 兜底，不崩。
- `SettingsStore.update { }` 的读-改-写在 DataStore `edit` 事务内完成，并发调用串行化、不丢更新（100 并发自增用例）。
- 读失败（文件损坏/IO）退回空 Preferences（默认值），冷启动不崩。

## 3. Room 表 `scan_record`

v2 表结构（v1 与其相同，v2 只多索引）：

```sql
CREATE TABLE IF NOT EXISTS scan_record (
  id          INTEGER PRIMARY KEY AUTOINCREMENT NOT NULL,
  created_at  INTEGER NOT NULL,
  raw         TEXT    NOT NULL,   -- 保留原文关闭时是 sha256:<hex>
  url         TEXT,
  format      TEXT    NOT NULL,
  source      TEXT    NOT NULL,   -- camera / gallery / manual
  profile_id  TEXT    NOT NULL,
  mode        TEXT    NOT NULL,   -- wechat / qq / browser / webview / soul
  opened      INTEGER NOT NULL DEFAULT 0,
  elapsed_ms  INTEGER
);
CREATE INDEX IF NOT EXISTS index_scan_record_created_at ON scan_record(created_at);
```

- **迁移策略**：`AppDatabase.VERSION = 2` + 显式 `MIGRATION_1_2`（补 `created_at` 索引），**不销毁数据、不用 destructive fallback**。
- schema 导出在 `android/app/schemas/com.scope.scanner.data.AppDatabase/2.json`（Room 编译期生成），迁移/评审都以它为准。
- 排序统一 `created_at DESC, id DESC`：同一毫秒内按插入顺序倒序，列表稳定。
- 容量：`ScanRecordStore` 每次写入后 `trim(1000)`，只保留最近 1000 条。

## 4. DAO 接口

| 方法 | 说明 |
|---|---|
| `insert(record): Long` | 自增 id |
| `observeRecent(limit): Flow<List<ScanRecordEntity>>` | 历史页热流（写库自动重发） |
| `recent(limit)` / `findById(id)` | 一次读 |
| `markOpened(id)` | 幂等置 1，返回命中行数 |
| `deleteById(id)` / `clear()` | 删除单条 / 清空 |
| `count()` | 条数 |
| `trim(keep)` | 只留最近 N 条 |

领域对象 [`ScanRecord`](../../android/app/src/main/java/com/scope/scanner/data/ScanRecord.kt) 负责 wire → 枚举（未知值兜底 `MANUAL` / `BrowserMode.Default`）与 `displayText`。

## 5. 隐私边界（§8.2，硬约束）

- `ScanRecordStore.record(...)` 只接受 **`ScanResult`（文本 + 元数据）**，没有位图 / 文件 / 剪贴板参数。
- `incognito=true` → 直接返回 null，**完全不写库**。
- `keepRaw=false` → `raw` 列存 `sha256:<64 位 hex>`，仍可去重、不含原文；`ScanRecord.hasRawContent` 据此判断。
- DataStore 只存设置；图像、相机帧、相册原图、剪贴板、位置、设备标识均不落盘。
- `DataPrivacyTest` 会扫描 `data/` 源码与 `AndroidManifest.xml`，出现被禁 API/权限即红。

## 6. 测试

```bash
source android/toolchain.env.sh && cd android && ./gradlew :app:testDebugUnitTest
```

| 用例类 | 数量 | 覆盖 |
|---|---|---|
| `SettingsStoreTest` | 9 | 默认值、12 键读写、持久化（换实例重读）、未知 wire 回落、可空字段清空、100 并发不丢更新、键名契约 |
| `ScanRecordDaoTest` | 8 | 插入/查询、倒序与同毫秒 id 兜底、LIMIT、Flow、markOpened 幂等、trim、clear、索引存在 |
| `ScanRecordStoreTest` | 8 | 全字段落库、keepRaw=false 只存指纹且稳定、无痕不写、容量淘汰、markOpened/clear、时钟兜底、未知 wire 兜底 |
| `ScanRecordMigrationTest` | 2 | 手写 v1 真实 SQLite → Room v2：数据保留、索引补齐、版本=2；全新安装 schema 与迁移一致 |
| `DataPrivacyTest` | 2 | data 层不引用图像/剪贴板/位置/设备标识；Manifest 只声明 CAMERA + INTERNET |

Room/DataStore 在 JVM 上跑：Room 用 Robolectric 提供的 Android SQLite（in-memory / 临时 db 文件），DataStore 用真实临时文件，均不 mock 存储层。

> 已知无关警告：kapt 在 unitTest variant 会打一条 `room.schemaLocation / kapt.kotlin.generated 未被处理器识别`（测试 variant 没有 Room 处理器），不影响构建与测试结果。

## 7. 接入（t15 / t17）

```kotlin
// Application 或依赖容器里各建一份
val settings = SettingsStore.create(context)              // 或注入自建 DataStore（测试）
val database = AppDatabase.create(context)                // scope.db + MIGRATION_1_2
val records = ScanRecordStore(database.scanRecordDao())

// 读设置
settings.settings.collect { state -> /* 更新 UI / UA 合成 */ }

// 落一条扫码记录（无痕/保留原文策略来自 SettingsState）
records.record(
    result = scanResult,
    profileId = state.profileId ?: SettingsState.DEFAULT_PROFILE_ID,
    mode = state.mode,
    incognito = state.incognito,
    keepRaw = state.keepRaw,
)
```

- 主线程不要直接调 suspend 方法；ViewModel 用 `viewModelScope`，Flow 用 `stateIn`。
- 设置页「清空记录」→ `records.clear()`；历史页 → `records.observeRecent()`。
