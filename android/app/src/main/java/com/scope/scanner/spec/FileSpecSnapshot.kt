package com.scope.scanner.spec

import java.io.File

/**
 * [SpecSnapshot] 的文件系统实现：一个目录 = 一份快照（计划书 §4.1）。
 *
 * 目录内容就是 manifest 里列出的文件原样落盘，外加：
 * - `manifest.json`（远端）或 `manifest.seed.json`（种子）；
 * - `manifest.sig`（远端且签名存在时）；
 * - `.spec-meta.json`（激活时间、是否验签、key_id）——派生信息，不属于数据文件。
 *
 * 快照一旦激活就不再改动：换数据是新建目录 + 原子改 `specs/current` 指针。
 */
class FileSpecSnapshot(
    override val dataVersion: String,
    override val kind: SpecSnapshot.Kind,
    override val rootDir: File,
    override val generatedAt: String?,
    override val manifestFile: File,
    /** 解析后的 manifest；目录损坏时可能为 null（[SpecRepository.currentSnapshot] 会直接过滤掉这种）。 */
    val manifest: SpecManifest?,
    /** 验签用的 key_id；未签名或种子为 null。 */
    val signatureKeyId: String?,
    /** 是否通过 ECDSA 验签；种子与 debug 未签名数据都是 false。 */
    val signatureVerified: Boolean,
) : SpecSnapshot {

    /** 机型分片（manifest 里的 models 条目，按 path 排序）。 */
    override val modelShards: List<File> = filesOf(SpecManifest.FileKind.MODELS)

    /** 壳文法（shells/<app>.json）。 */
    override val shells: List<File> = filesOf(SpecManifest.FileKind.SHELLS)

    /** 版本池（versions/<app>.json）。 */
    override val versionPools: List<File> = filesOf(SpecManifest.FileKind.VERSIONS)

    /**
     * 远端快照但没有验签成功（debug 策略下的降级）：UI **必须**显式标记「未签名数据」，
     * 禁止静默当成可信数据（t8 补充契约第 5 条）。
     */
    val isUnsignedRemote: Boolean get() = kind == SpecSnapshot.Kind.REMOTE && !signatureVerified

    /** 可信 = 种子（随 APK 冻结）或已验签远端。 */
    val isTrusted: Boolean get() = signatureVerified || kind == SpecSnapshot.Kind.SEED

    /** Android 机型条数（分片 records 之和）；manifest 缺失为 null。 */
    val androidModelCount: Int? get() = manifest?.modelFiles()?.sumOf { it.records ?: 0 }

    private fun filesOf(kind: SpecManifest.FileKind): List<File> =
        manifest?.files
            ?.filter { it.kind == kind }
            ?.map { resolve(it.path) }
            ?.sortedBy { it.path }
            ?: emptyList()

    override fun toString(): String =
        "FileSpecSnapshot(" + dataVersion + ", " + kind + ", signed=" + signatureVerified + ", root=" + rootDir + ")"
}
