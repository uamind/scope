package com.scope.scanner.profile

import com.scope.scanner.spec.JsonArray
import com.scope.scanner.spec.JsonObject
import com.scope.scanner.spec.JsonParser
import com.scope.scanner.spec.JsonString
import com.scope.scanner.spec.SpecSnapshot
import java.io.File

/**
 * 规格快照 → UA 合成输入的数据目录（计划书 §4.1 / §8.1）。
 *
 * 只做三件事：把快照里的机型分片（JSONL）、壳规范与版本池（JSON）解析成
 * [JsonObject]，按 id / app 建索引，然后把「一条向量」需要的那几个对象交给 [UaComposer]。
 * 合成语义、错误码全部留在 [UaComposer]，这里不复制任何模板逻辑。
 *
 * 线程模型：构造后只读，可跨线程共享（lazy 索引由 Kotlin 的 `by lazy` 保证只算一次）。
 */
class UaCatalog private constructor(
    /** 快照的 `data_version`，与 `ua-golden.json` 的 `data_version` 对齐。 */
    val dataVersion: String,
    /** 快照里的全部单壳（含 iOS 壳；Android 端只会用到 android 的那 5 个）。 */
    val shells: List<JsonObject>,
    /** 快照里的全部机型记录（种子包 24 条 / 全量包 671 条）。 */
    val models: List<JsonObject>,
    private val poolDocuments: Map<String, JsonObject>,
) {

    private val shellsById: Map<String, JsonObject> by lazy {
        shells.associateBy { it.textOrEmpty("id") }
    }

    private val modelsById: Map<String, JsonObject> by lazy {
        models.associateBy { it.textOrEmpty("id") }
    }

    /** 机型 id 列表（排序，供机型选择器使用）。 */
    fun modelIds(): List<String> = modelsById.keys.sorted()

    /** 壳 id 列表（排序）。 */
    fun shellIds(): List<String> = shellsById.keys.sorted()

    /** 按 id 取单壳；不存在抛 [UaBuildException]（`ua.unknown_shell`）。 */
    fun shell(shellId: String): JsonObject =
        shellsById[shellId]
            ?: throw UaBuildException(UaCodes.UNKNOWN_SHELL, "壳 $shellId 不在快照里")

    /** 按 id 取机型；不存在抛 [UaBuildException]（`ua.unknown_model`）。 */
    fun model(modelId: String): JsonObject =
        modelsById[modelId]
            ?: throw UaBuildException(UaCodes.UNKNOWN_MODEL, "机型 $modelId 不在快照里")

    /** 某 app 在某平台的版本池条目（顺序沿用规范文件）。 */
    fun versionEntries(app: String, platform: String = ANDROID): List<JsonObject> {
        val document = poolDocuments[app] ?: return emptyList()
        val platformKey = if (platform == IOS) "iphone" else "android"
        val pool = (document[platformKey] as? JsonObject)?.get("pool") as? JsonArray
            ?: return emptyList()
        return pool.items.filterIsInstance<JsonObject>()
    }

    /** 版本池里登记过的 `ver` 列表（唯一、保持文件顺序）。 */
    fun versionKeys(app: String, platform: String = ANDROID): List<String> =
        versionEntries(app, platform).mapNotNull { entry ->
            entry.textOrEmpty("ver").takeIf(String::isNotEmpty)
        }

    /** 按 `ver` 取版本池条目；不存在返回 null。 */
    fun versionEntry(app: String, versionKey: String, platform: String = ANDROID): JsonObject? =
        versionEntries(app, platform).firstOrNull { it.textOrEmpty("ver") == versionKey }

    /**
     * 从快照合成一条 UA：解析 shell/model/version 之后转给 [composer]。
     *
     * [versionKey] 为空表示不带版本池条目（浏览器/WebView 允许）；给了但池里没有时抛
     * `ua.unknown_version`（Kotlin 侧新增的查找错误，属于数据问题而不是合成语义）。
     */
    fun build(
        composer: UaComposer,
        shellId: String,
        modelId: String,
        variantIndex: Int,
        versionKey: String?,
        netType: String,
        session: UaSession = UaSession.Empty,
    ): String {
        val shell = shell(shellId)
        val model = model(modelId)
        val platform = model.textOrEmpty("platform").ifEmpty { ANDROID }
        val app = shell.textOrEmpty("app")
        if (app.isEmpty()) {
            throw UaBuildException(UaCodes.SHELL_APP_MISSING, "壳 $shellId 缺少 app")
        }
        val entry = if (versionKey.isNullOrBlank()) {
            null
        } else {
            versionEntry(app, versionKey, platform)
                ?: throw UaBuildException(
                    UaCodes.UNKNOWN_VERSION,
                    "版本 $versionKey 不在 $app/$platform 版本池里",
                )
        }
        return composer.buildUa(model, variantIndex, shell, entry, netType, session)
    }

    companion object {

        const val ANDROID: String = "android"
        const val IOS: String = "ios"

        /**
         * 五套壳在 Android 平台的壳 id（`<app>.android`）。
         *
         * [BrowserMode.wire] 与 `specs/shells/<app>.json` 的 `app` 一致，拼上平台后缀就是壳 id，
         * UI 选壳（t15）与 WebView（t16）都靠它定位快照里的单壳。
         */
        fun shellIdFor(mode: BrowserMode): String = "${mode.wire}.$ANDROID"

        /** 从 [SpecSnapshot] 读数据（种子包 / 远端全量包同构）。 */
        fun fromSnapshot(snapshot: SpecSnapshot): UaCatalog {
            val shells = snapshot.shells.flatMap { file -> readShells(parseObject(file)) }
            require(shells.isNotEmpty()) {
                "快照里没有壳规范：${snapshot.rootDir}"
            }
            val models = snapshot.modelShards.flatMap { file -> readModels(file) }
            require(models.isNotEmpty()) {
                "快照里没有机型分片：${snapshot.rootDir}"
            }
            val poolDocuments = snapshot.versionPools.associate { file ->
                file.nameWithoutExtension to parseObject(file)
            }
            return UaCatalog(
                dataVersion = snapshot.dataVersion,
                shells = shells,
                models = models,
                poolDocuments = poolDocuments,
            )
        }

        private fun parseObject(file: File): JsonObject {
            val value = JsonParser.parse(file.readText(Charsets.UTF_8))
            return value as? JsonObject
                ?: throw IllegalArgumentException("JSON 根必须是对象：${file.path}")
        }

        /** 兼容「集合文档 `{shells: [...]}`」与「单壳文档」两种写法（对齐 `iter_shells`）。 */
        private fun readShells(document: JsonObject): List<JsonObject> {
            val collection = document["shells"] as? JsonArray
            if (collection != null) {
                return collection.items.filterIsInstance<JsonObject>()
            }
            return if (document.contains("template")) listOf(document) else emptyList()
        }

        /** JSONL：一行一条机型记录；解析失败带文件名与行号。 */
        private fun readModels(file: File): List<JsonObject> {
            val records = ArrayList<JsonObject>()
            file.readLines(Charsets.UTF_8).forEachIndexed { index, line ->
                if (line.isBlank()) return@forEachIndexed
                val value = JsonParser.parse(line)
                val record = value as? JsonObject
                    ?: throw IllegalArgumentException(
                        "机型 JSONL 行必须是对象：${file.path}:${index + 1}",
                    )
                records.add(record)
            }
            return records
        }
    }
}

private fun JsonObject.textOrEmpty(key: String): String = (this[key] as? JsonString)?.value ?: ""
