package com.scope.scanner.spec

import java.io.File

/**
 * 一次不可变的数据快照（计划书 §4.1 / §8.1）。
 *
 * 来源有两种：
 * - [Kind.SEED]：APK 内置 `assets/spec-seed/` 解包到应用私有目录后的只读快照（24 机型）；
 * - [Kind.REMOTE]：从规格仓库 `scope-device-specs` 下载并验签后的完整包（671 机型）。
 *
 * 约定：运行时只读当前快照；换数据由 SpecRepository（t8）原子切换 `specs/current` 指针，
 * 不修改旧快照。所有 [File] 都是只读视图，调用方不得写入。
 */
interface SpecSnapshot {

    /** manifest 的 `data_version`，例如 `seed-2026.11.30.1` 或 `2026.12.01.1`。 */
    val dataVersion: String

    /** 快照类别。 */
    val kind: Kind

    /** 快照根目录（只读）。 */
    val rootDir: File

    /** 数据包生成时间，manifest 的 `generated_at` 原样字符串；缺失为 null。 */
    val generatedAt: String?

    /** 该快照的 manifest 文件（种子包通常是 `manifest.seed.json`，远端包是 `manifest.json`）。 */
    val manifestFile: File

    /** 机型分片：`models/<platform>/` 目录下的 jsonl 文件，按文件名排序。 */
    val modelShards: List<File>

    /** 壳文法：`shells/<app>.json`（wechat / qq / browser / webview / soul）。 */
    val shells: List<File>

    /** 版本池：`versions/<app>.json`。 */
    val versionPools: List<File>

    /** 快照内相对路径解析。 */
    fun resolve(relativePath: String): File = File(rootDir, relativePath)

    enum class Kind {
        /** APK 内置种子（assets 解包）。 */
        SEED,

        /** 规格仓库远端快照（已验签）。 */
        REMOTE,
    }
}
