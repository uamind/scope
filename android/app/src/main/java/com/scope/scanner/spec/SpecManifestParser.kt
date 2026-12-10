package com.scope.scanner.spec

import java.io.File

/**
 * 解析结果（不抛异常的入口）：更新器可以直接按 [Failure.code] 决定提示与退避，
 * 不必在热路径上写 try/catch。
 */
sealed interface SpecManifestResult {

    data class Success(val manifest: SpecManifest) : SpecManifestResult

    data class Failure(val code: SpecManifestError, val issues: List<String>) : SpecManifestResult {
        /** 例如 `spec.manifest_invalid: files[1].path ...`，可直接写日志。 */
        val message: String get() = code.wire + ": " + issues.joinToString("；")
    }
}

/**
 * manifest 的解析与校验（计划书 §4.3 语义表逐条落地；失败码对齐 §4.4）。
 *
 * 校验分层（都收严，宁可拒绝也不带病加载）：
 * 1. **schema_version 守卫**：缺失/非整数/小于 1 → `spec.manifest_invalid`；
 *    高于 [SUPPORTED_SCHEMA_VERSION] → `spec.version_unsupported`（提示升级，不降级解析）。
 * 2. **必填字段**：`dataset` / `kind` / `data_version` / `files`；`channel` 缺省 stable。
 * 3. **data_version**：必须是 `YYYY.MM.DD.N`（种子包可带 `seed-` 前缀），并校验 kind 与前缀一致。
 * 4. **files 每条**：path 必须是包内相对 POSIX 路径（拒绝 `..`、绝对路径、反斜杠、空段）、
 *    不重复；sha256 必须 64 位 hex；bytes 非负；models 必带 platform+records，
 *    shells/versions 必带 app+records，schema 三者都不带。
 * 5. **交叉校验**：`counts` 与 files 的 records 之和一致；`shards.models_android` 与
 *    Android 分片条目数一致。防的是「manifest 与文件清单不同步」这类静默事故。
 *
 * 不在这里做的事：验签、sha256 实算、下载、原子切换——全是 SpecRepository（t8）的职责。
 */
object SpecManifestParser {

    /** 客户端认识的 manifest schema 上限；更高的包只提示升级，不降级解析（§4.3）。 */
    const val SUPPORTED_SCHEMA_VERSION: Int = 1

    /** 唯一认的数据集名（§4.3）。 */
    const val SUPPORTED_DATASET: String = "scope-device-specs"

    /** 读文件字节（UTF-8，允许开头 BOM）；调用方负责确认文件存在。 */
    fun parse(bytes: ByteArray): SpecManifest = parse(String(bytes, Charsets.UTF_8))

    fun parse(file: File): SpecManifest = parse(file.readBytes())

    /**
     * 解析 manifest 文本。
     *
     * @throws SpecManifestException 语法错误、字段非法（`spec.manifest_invalid`）
     *   或 schema 版本过高（`spec.version_unsupported`）。
     */
    fun parse(text: String): SpecManifest {
        val root = try {
            JsonParser.parse(text)
        } catch (error: JsonParseException) {
            throw SpecManifestException.invalid("manifest 不是合法 JSON：${error.message}")
        }
        val obj = root as? JsonObject
            ?: throw SpecManifestException.invalid("manifest 根节点必须是 JSON 对象")
        return ManifestMapper().map(obj)
    }

    /** 不抛异常的包装，供更新器按错误码分支。 */
    fun parseResult(text: String): SpecManifestResult = try {
        SpecManifestResult.Success(parse(text))
    } catch (error: SpecManifestException) {
        SpecManifestResult.Failure(error.code, error.issues)
    }
}

/** sha256 字段：64 位 hex。解析时统一转小写，比较时大小写不敏感。 */
private val SHA256_HEX = Regex("^[0-9a-fA-F]{64}\$")

/** `files[].app` 的合法写法：小写字母开头，允许数字、下划线、连字符（wechat / qq / webview…）。 */
private val APP_TOKEN = Regex("^[a-z][a-z0-9_-]*\$")

private class ManifestMapper {

    private val issues = mutableListOf<String>()

    fun map(root: JsonObject): SpecManifest {
        // 1. schema_version 守卫：不认识就立刻停，不猜字段语义。
        val schemaVersion = requireSchemaVersion(root)

        val dataset = stringField(root, "dataset", required = true)
        val kind = readKind(root)
        val channel = readChannel(root)
        val dataVersion = readDataVersion(root)

        if (dataset != null && dataset != SpecManifestParser.SUPPORTED_DATASET) {
            fail("dataset=\"$dataset\" 与客户端契约 \"${SpecManifestParser.SUPPORTED_DATASET}\" 不一致")
        }
        if (kind == SpecManifest.Kind.SEED && dataVersion != null && !dataVersion.isSeed) {
            fail("kind=seed 的 data_version 应带 ${SpecDataVersion.SEED_PREFIX} 前缀（实际 \"${dataVersion.value}\"）")
        }
        if (kind == SpecManifest.Kind.FULL && dataVersion != null && dataVersion.isSeed) {
            fail("kind=full 的 data_version 不应带 ${SpecDataVersion.SEED_PREFIX} 前缀（实际 \"${dataVersion.value}\"）")
        }

        val generatedAt = stringField(root, "generated_at")
        val generator = stringField(root, "generator")
        val hash = stringField(root, "hash")
        val source = readSource(root)
        val format = readFormat(root)
        val counts = readCounts(root)
        val shards = readShards(root)
        val minClient = readMinClient(root)
        val files = readFiles(root)

        checkCounts(files, counts)
        checkShards(shards, files)

        if (issues.isNotEmpty()) {
            throw SpecManifestException(SpecManifestError.Invalid, issues.toList())
        }
        // 走到这里说明必填字段全部通过，非空断言安全。
        return SpecManifest(
            schemaVersion = schemaVersion,
            dataset = dataset!!,
            kind = kind!!,
            channel = channel ?: SpecManifest.Channel.STABLE,
            dataVersion = dataVersion!!,
            generatedAt = generatedAt,
            generator = generator,
            source = source,
            format = format,
            hash = hash,
            counts = counts,
            shards = shards,
            minClient = minClient,
            files = files,
        )
    }

    private fun requireSchemaVersion(root: JsonObject): Int {
        val node = root["schema_version"]
            ?: throw SpecManifestException.invalid("缺少必填字段 schema_version")
        val number = node as? JsonNumber
            ?: throw SpecManifestException.invalid("schema_version 必须是整数")
        val version = number.intOrNull
            ?: throw SpecManifestException.invalid("schema_version 必须是 32 位整数（实际 ${number.raw}）")
        if (version < 1) {
            throw SpecManifestException.invalid("schema_version=$version 不合法（必须 ≥ 1）")
        }
        if (version > SpecManifestParser.SUPPORTED_SCHEMA_VERSION) {
            throw SpecManifestException(
                SpecManifestError.VersionUnsupported,
                listOf(
                    "schema_version=$version 高于客户端支持的上限 ${SpecManifestParser.SUPPORTED_SCHEMA_VERSION}：" +
                        "请升级客户端后再读取，不降级解析",
                ),
            )
        }
        return version
    }

    private fun readKind(root: JsonObject): SpecManifest.Kind? {
        val wire = stringField(root, "kind", required = true) ?: return null
        val kind = SpecManifest.Kind.fromWire(wire)
        if (kind == null) fail("kind=\"$wire\" 不是 full/seed")
        return kind
    }

    private fun readChannel(root: JsonObject): SpecManifest.Channel? {
        val wire = stringField(root, "channel") ?: return SpecManifest.Channel.STABLE
        val channel = SpecManifest.Channel.fromWire(wire)
        if (channel == null) fail("channel=\"$wire\" 不是 stable/beta")
        return channel
    }

    private fun readDataVersion(root: JsonObject): SpecDataVersion? {
        val raw = stringField(root, "data_version", required = true) ?: return null
        val version = SpecDataVersion.parseOrNull(raw)
        if (version == null) {
            fail("data_version=\"$raw\" 不是 YYYY.MM.DD.N（种子包可带 seed- 前缀）")
        }
        return version
    }

    private fun readSource(root: JsonObject): SpecManifest.Source? {
        val node = root["source"] ?: return null
        val obj = node as? JsonObject ?: run {
            fail("source 必须是 JSON 对象")
            return null
        }
        val repo = stringField(obj, "repo", required = true, path = "source.repo")
        val commit = stringField(obj, "commit", path = "source.commit")
        if (repo == null) return null
        return SpecManifest.Source(repo = repo, commit = commit)
    }

    private fun readFormat(root: JsonObject): SpecManifest.Format? {
        val node = root["format"] ?: return null
        val obj = node as? JsonObject ?: run {
            fail("format 必须是 JSON 对象")
            return null
        }
        return SpecManifest.Format(
            models = stringField(obj, "models", path = "format.models"),
            shells = stringField(obj, "shells", path = "format.shells"),
            versions = stringField(obj, "versions", path = "format.versions"),
            compression = stringField(obj, "compression", path = "format.compression"),
        )
    }

    private fun readCounts(root: JsonObject): SpecManifest.Counts? {
        val node = root["counts"] ?: return null
        val obj = node as? JsonObject ?: run {
            fail("counts 必须是 JSON 对象")
            return null
        }
        fun count(key: String): Int? {
            val value = intField(obj, key, path = "counts.$key") ?: return null
            if (value < 0) fail("counts.$key 不能为负")
            return value
        }
        return SpecManifest.Counts(
            models = count("models"),
            variants = count("variants"),
            modelsAndroid = count("models_android"),
            modelsIos = count("models_ios"),
            variantsAndroid = count("variants_android"),
            variantsIos = count("variants_ios"),
            shells = count("shells"),
            versionPools = count("version_pools"),
        )
    }

    private fun readShards(root: JsonObject): Map<String, Int> {
        val node = root["shards"] ?: return emptyMap()
        val obj = node as? JsonObject ?: run {
            fail("shards 必须是 JSON 对象")
            return emptyMap()
        }
        val result = LinkedHashMap<String, Int>()
        obj.fields.forEach { (key, value) ->
            val count = (value as? JsonNumber)?.intOrNull
            if (count == null || count < 0) {
                fail("shards.$key 必须是非负整数")
            } else {
                result[key] = count
            }
        }
        return result
    }

    private fun readMinClient(root: JsonObject): SpecManifest.MinClient? {
        val node = root["min_client"] ?: return null
        val obj = node as? JsonObject ?: run {
            fail("min_client 必须是 JSON 对象")
            return null
        }
        val versionCode = intField(obj, "android_version_code", path = "min_client.android_version_code")
        if (versionCode != null && versionCode < 0) {
            fail("min_client.android_version_code 不能为负")
        }
        val desktopVersion = stringField(obj, "desktop_version", path = "min_client.desktop_version")
        return SpecManifest.MinClient(androidVersionCode = versionCode, desktopVersion = desktopVersion)
    }

    private fun readFiles(root: JsonObject): List<SpecManifest.FileEntry> {
        val node = root["files"] ?: run {
            fail("缺少必填字段 files")
            return emptyList()
        }
        val array = node as? JsonArray ?: run {
            fail("files 必须是 JSON 数组")
            return emptyList()
        }
        if (array.items.isEmpty()) {
            fail("files 不能是空数组")
            return emptyList()
        }
        val entries = ArrayList<SpecManifest.FileEntry>(array.items.size)
        val seenPaths = HashSet<String>(array.items.size)
        array.items.forEachIndexed { index, item ->
            val prefix = "files[$index]"
            val obj = item as? JsonObject ?: run {
                fail("$prefix 必须是 JSON 对象")
                return@forEachIndexed
            }
            val entry = readFileEntry(obj, prefix, seenPaths)
            if (entry != null) entries += entry
        }
        return entries
    }

    private fun readFileEntry(
        obj: JsonObject,
        prefix: String,
        seenPaths: MutableSet<String>,
    ): SpecManifest.FileEntry? {
        val issuesBefore = issues.size

        val rawPath = stringField(obj, "path", required = true, path = "$prefix.path")
        val kindWire = stringField(obj, "kind", required = true, path = "$prefix.kind")
        val fileKind = kindWire?.let { wire ->
            SpecManifest.FileKind.fromWire(wire) ?: run {
                fail("$prefix.kind=\"$wire\" 不是 models/shells/versions/schema")
                null
            }
        }
        val bytes = longField(obj, "bytes", required = true, path = "$prefix.bytes")
        val sha256 = stringField(obj, "sha256", required = true, path = "$prefix.sha256")
        val records = intField(obj, "records", path = "$prefix.records")
        val platformWire = stringField(obj, "platform", path = "$prefix.platform")
        val platform = platformWire?.let { wire ->
            SpecManifest.Platform.fromWire(wire) ?: run {
                fail("$prefix.platform=\"$wire\" 不是 android/ios")
                null
            }
        }
        val app = stringField(obj, "app", path = "$prefix.app")

        val path = rawPath?.trim()
        if (path != null) {
            when {
                path.isEmpty() -> fail("$prefix.path 不能为空")
                !isSafeRelativePath(path) ->
                    fail("$prefix.path=\"$path\" 必须是包内相对 POSIX 路径（不能以 / 开头，不能含 ..、反斜杠、冒号或空段）")
                !seenPaths.add(path) -> fail("$prefix.path=\"$path\" 与前面的条目重复")
            }
        }
        if (bytes != null && bytes < 0) fail("$prefix.bytes 不能为负")
        if (records != null && records < 0) fail("$prefix.records 不能为负")
        if (sha256 != null && !SHA256_HEX.matches(sha256.trim())) {
            fail("$prefix.sha256 必须是 64 位 hex（实际 \"$sha256\"）")
        }

        // 字段组合规则：对齐 §4.3 与生成器 tools/build_spec_pack.py 的实际产出。
        when (fileKind) {
            SpecManifest.FileKind.MODELS -> {
                if (platformWire == null) fail("$prefix.platform 是 models 条目的必填字段")
                if (records == null) fail("$prefix.records 是 models 条目的必填字段")
                if (app != null) fail("$prefix.app 只属于 shells/versions 条目")
            }
            SpecManifest.FileKind.SHELLS, SpecManifest.FileKind.VERSIONS -> {
                if (app == null) {
                    fail("$prefix.app 是 shells/versions 条目的必填字段")
                } else if (!APP_TOKEN.matches(app)) {
                    fail("$prefix.app=\"$app\" 不是合法壳名（小写字母开头）")
                }
                if (platformWire != null) fail("$prefix.platform 只属于 models 条目")
                if (records == null) fail("$prefix.records 是 shells/versions 条目的必填字段")
            }
            SpecManifest.FileKind.SCHEMA -> {
                if (records != null) fail("$prefix.records 不适用于 schema 文件")
                if (platformWire != null) fail("$prefix.platform 只属于 models 条目")
                if (app != null) fail("$prefix.app 只属于 shells/versions 条目")
            }
            null -> Unit
        }

        if (issues.size != issuesBefore) return null
        return SpecManifest.FileEntry(
            path = path!!,
            kind = fileKind!!,
            bytes = bytes!!,
            sha256 = sha256!!.trim().lowercase(),
            records = records,
            platform = platform,
            app = app,
        )
    }

    /** counts 与 files 的 records 对齐（§4.3：records 是落盘取数/防截断的依据）。 */
    private fun checkCounts(files: List<SpecManifest.FileEntry>, counts: SpecManifest.Counts?) {
        if (counts == null) return
        val models = files.filter { it.kind == SpecManifest.FileKind.MODELS }
        if (models.isNotEmpty() && models.all { it.records != null }) {
            counts.models?.let { expected ->
                val actual = models.sumOf { it.records ?: 0 }
                if (actual != expected) {
                    fail("counts.models=$expected 与 files 里 models 条目的 records 之和 $actual 不一致")
                }
            }
            counts.modelsAndroid?.let { expected ->
                val actual = models.filter { it.platform == SpecManifest.Platform.ANDROID }
                    .sumOf { it.records ?: 0 }
                if (actual != expected) {
                    fail("counts.models_android=$expected 与 android 分片 records 之和 $actual 不一致")
                }
            }
            counts.modelsIos?.let { expected ->
                val actual = models.filter { it.platform == SpecManifest.Platform.IOS }
                    .sumOf { it.records ?: 0 }
                if (actual != expected) {
                    fail("counts.models_ios=$expected 与 ios 分片 records 之和 $actual 不一致")
                }
            }
        }
        val shells = files.filter { it.kind == SpecManifest.FileKind.SHELLS }
        if (shells.isNotEmpty() && shells.all { it.records != null }) {
            counts.shells?.let { expected ->
                val actual = shells.sumOf { it.records ?: 0 }
                if (actual != expected) {
                    fail("counts.shells=$expected 与 shells 条目 records 之和 $actual 不一致")
                }
            }
        }
        val versionPools = files.count { it.kind == SpecManifest.FileKind.VERSIONS }
        counts.versionPools?.let { expected ->
            if (expected != versionPools) {
                fail("counts.version_pools=$expected 与 versions 条目数 $versionPools 不一致")
            }
        }
    }

    /** 声明的分片数必须与实际条目数一致；种子包不分片（shards 为空），跳过。 */
    private fun checkShards(shards: Map<String, Int>, files: List<SpecManifest.FileEntry>) {
        val declared = shards["models_android"] ?: return
        val actual = files.count {
            it.kind == SpecManifest.FileKind.MODELS && it.platform == SpecManifest.Platform.ANDROID
        }
        if (declared != actual) {
            fail("shards.models_android=$declared 与 android 分片条目数 $actual 不一致")
        }
    }

    private fun fail(message: String) {
        issues += message
    }

    private fun stringField(
        obj: JsonObject,
        key: String,
        required: Boolean = false,
        path: String = key,
    ): String? {
        val node = obj[key]
        if (node == null) {
            if (required) fail("缺少必填字段 $path")
            return null
        }
        val value = (node as? JsonString)?.value
        if (value == null) {
            fail("$path 必须是字符串")
            return null
        }
        if (required && value.isBlank()) {
            fail("$path 不能为空")
            return null
        }
        return value
    }

    private fun intField(
        obj: JsonObject,
        key: String,
        required: Boolean = false,
        path: String = key,
    ): Int? {
        val node = obj[key]
        if (node == null) {
            if (required) fail("缺少必填字段 $path")
            return null
        }
        val number = node as? JsonNumber
        if (number == null) {
            fail("$path 必须是整数")
            return null
        }
        val value = number.intOrNull
        if (value == null) {
            fail("$path 必须是 32 位整数（实际 ${number.raw}）")
            return null
        }
        return value
    }

    private fun longField(
        obj: JsonObject,
        key: String,
        required: Boolean = false,
        path: String = key,
    ): Long? {
        val node = obj[key]
        if (node == null) {
            if (required) fail("缺少必填字段 $path")
            return null
        }
        val number = node as? JsonNumber
        if (number == null) {
            fail("$path 必须是整数")
            return null
        }
        val value = number.longOrNull
        if (value == null) {
            fail("$path 必须是 64 位整数（实际 ${number.raw}）")
            return null
        }
        return value
    }

    /** 包内相对 POSIX 路径：不以 / 开头、无反斜杠/冒号、无空段与 . / .. 段。 */
    private fun isSafeRelativePath(path: String): Boolean {
        if (path.startsWith("/") || path.contains('\\') || path.contains(':')) return false
        val segments = path.split('/')
        return segments.none { it.isEmpty() || it == "." || it == ".." }
    }
}
