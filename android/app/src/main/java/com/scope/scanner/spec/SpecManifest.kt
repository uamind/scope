package com.scope.scanner.spec

/**
 * 规格仓库 manifest 的不可变模型（计划书 §4.3「实测字段」）。
 *
 * 这里只有数据与纯函数判定，不做 IO：读取/验签/原子切换归 SpecRepository（t8），
 * 字段语义校验归 [SpecManifestParser]。字段命名与 JSON 一一对应（snake_case → camelCase），
 * 唯一例外是 [dataVersion] 换成了可比较的 [SpecDataVersion]。
 *
 * 远端全量包（`dist/spec-pack/manifest.json`）与随包种子（`assets/spec-seed/manifest.seed.json`）
 * 共用本模型，区别只在 [kind]。
 */
data class SpecManifest(
    /** manifest schema 版本；客户端上限见 [SpecManifestParser.SUPPORTED_SCHEMA_VERSION]。 */
    val schemaVersion: Int,
    /** 数据集标识，固定 [SpecManifestParser.SUPPORTED_DATASET]。 */
    val dataset: String,
    /** `full` = 远端全量；`seed` = 随包种子（可当兜底快照，§4.3）。 */
    val kind: Kind,
    /** `stable` / `beta`；缺省按 [Channel.STABLE]。 */
    val channel: Channel,
    /** 可比较的数据版本；只有严格更新才触发下载（§4.4）。 */
    val dataVersion: SpecDataVersion,
    /** 生成时间原样字符串（生成器写带时区的 ISO-8601）；缺失为 null。 */
    val generatedAt: String? = null,
    /** 生成器标识，例如 `tools/build_spec_pack.py`。 */
    val generator: String? = null,
    /** 上游来源仓库与 commit，便于把一次扫码复现到具体数据版本（§4.5）。 */
    val source: Source? = null,
    /** 数据文件格式声明（models=jsonl / shells=json / versions=json / compression）。 */
    val format: Format? = null,
    /** 生成器写的占位串（`sha256-of-raw-bytes`），真实哈希在 [files] 每条上，不要拿它校验。 */
    val hash: String? = null,
    /** 汇总计数；与 [files] 的 `records` 交叉校验过（见解析器）。 */
    val counts: Counts? = null,
    /** 分片数声明，例如 `models_android=16`；种子包为空 map。 */
    val shards: Map<String, Int> = emptyMap(),
    /** 客户端门槛：低于门槛不加载新数据，保留旧快照并提示升级（§4.3 / §4.4）。 */
    val minClient: MinClient? = null,
    /** 数据文件清单（顺序沿用 manifest，生成器按 path 排序）。 */
    val files: List<FileEntry> = emptyList(),
) {

    /** 是否是随包种子。 */
    val isSeed: Boolean get() = kind == Kind.SEED

    /** path → sha256，增量下载时逐文件比较用（§4.4）。 */
    val sha256ByPath: Map<String, String> get() = files.associate { it.path to it.sha256 }

    /**
     * 相对已有快照还需要下载的条目（§4.4 增量：逐文件比 `sha256`，只下变化的文件）。
     *
     * [knownSha256ByPath] 为空 map 表示首次安装，全部要下；大小写不敏感，
     * 因为解析器统一小写、而旧快照可能来自更早的客户端。
     */
    fun filesNeedingDownload(knownSha256ByPath: Map<String, String>): List<FileEntry> =
        files.filter { entry ->
            val known = knownSha256ByPath[entry.path]
            known == null || !entry.sha256Matches(known)
        }

    /** 按包内相对路径取条目；不存在返回 null。 */
    fun file(path: String): FileEntry? = files.firstOrNull { it.path == path }

    /** 按类型取条目。 */
    fun filesOf(kind: FileKind): List<FileEntry> = files.filter { it.kind == kind }

    /** 机型分片（默认 Android）；种子包是单个 `models/android/seed.jsonl`。 */
    fun modelFiles(platform: Platform = Platform.ANDROID): List<FileEntry> =
        files.filter { it.kind == FileKind.MODELS && it.platform == platform }

    /** `min_client.android_version_code` 门槛判定；未声明门槛视为不拦。 */
    fun requiresNewerClient(clientVersionCode: Int): Boolean =
        minClient?.requiresNewerClient(clientVersionCode) ?: false

    /** 数据来源：`full`（远端全量）/ `seed`（随包种子）。 */
    enum class Kind(val wire: String) {
        FULL("full"),
        SEED("seed"),
        ;

        companion object {
            fun fromWire(value: String): Kind? = entries.firstOrNull { it.wire == value }
        }
    }

    /** 发布渠道：默认 stable（§4.3）。 */
    enum class Channel(val wire: String) {
        STABLE("stable"),
        BETA("beta"),
        ;

        companion object {
            fun fromWire(value: String): Channel? = entries.firstOrNull { it.wire == value }
        }
    }

    /** 数据文件类型；与 `files[].kind` 的 wire 值一致。 */
    enum class FileKind(val wire: String) {
        /** 机型分片 jsonl。 */
        MODELS("models"),

        /** 壳文法 json。 */
        SHELLS("shells"),

        /** 版本池 json。 */
        VERSIONS("versions"),

        /** JSON Schema，供 CI/桌面端自检。 */
        SCHEMA("schema"),
        ;

        companion object {
            fun fromWire(value: String): FileKind? = entries.firstOrNull { it.wire == value }
        }
    }

    /** 机型分片的平台归属。 */
    enum class Platform(val wire: String) {
        ANDROID("android"),
        IOS("ios"),
        ;

        companion object {
            fun fromWire(value: String): Platform? = entries.firstOrNull { it.wire == value }
        }
    }

    /** `source`：上游仓库与 commit。 */
    data class Source(
        val repo: String,
        val commit: String? = null,
    )

    /** `format`：文件格式声明（客户端只支持 jsonl + 不压缩，见 §4.3）。 */
    data class Format(
        val models: String? = null,
        val shells: String? = null,
        val versions: String? = null,
        val compression: String? = null,
    )

    /** `counts`：汇总计数；未知/未来键忽略。 */
    data class Counts(
        val models: Int? = null,
        val variants: Int? = null,
        val modelsAndroid: Int? = null,
        val modelsIos: Int? = null,
        val variantsAndroid: Int? = null,
        val variantsIos: Int? = null,
        val shells: Int? = null,
        val versionPools: Int? = null,
    )

    /** `min_client`：客户端版本门槛。 */
    data class MinClient(
        /** 低于该 `versionCode` 的 APK 不加载新数据。 */
        val androidVersionCode: Int? = null,
        /** 桌面端最低版本（APK 只做展示，不参与判定）。 */
        val desktopVersion: String? = null,
    ) {
        fun requiresNewerClient(clientVersionCode: Int): Boolean =
            androidVersionCode != null && clientVersionCode < androidVersionCode
    }

    /**
     * 一条数据文件条目。
     *
     * [sha256] 是对**原始字节**取的摘要（§4.3）：HTTP gzip 由客户端透明解压后再校验，
     * 不接受压缩流哈希；解析器已把 hex 统一成小写。
     */
    data class FileEntry(
        /** 包内相对 POSIX 路径，例如 `models/android/0a.jsonl`。 */
        val path: String,
        val kind: FileKind,
        /** 原始字节数；下载后必须一致（防截断）。 */
        val bytes: Long,
        /** 64 位小写 hex。 */
        val sha256: String,
        /** 期望条数，落盘后抽查；`schema` 文件没有条数。 */
        val records: Int? = null,
        /** 仅 `kind=models`：分片所属平台。 */
        val platform: Platform? = null,
        /** 仅 `kind=shells|versions`：壳名（wechat / qq / browser / webview / soul）。 */
        val app: String? = null,
    ) {
        /** 大小写不敏感的 sha256 比对：大小写差异不算内容变化。 */
        fun sha256Matches(actualSha256: String): Boolean =
            sha256.equals(actualSha256.trim(), ignoreCase = true)
    }
}
