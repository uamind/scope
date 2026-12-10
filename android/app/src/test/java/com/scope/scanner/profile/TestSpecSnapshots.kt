package com.scope.scanner.profile

import com.scope.scanner.spec.SpecManifestParser
import com.scope.scanner.spec.SpecSnapshot
import java.io.File

/** 从仓库根往上找相对路径（Gradle 单测的 cwd 是 app/，CI 与本机都成立）。 */
internal fun repoFile(relative: String): File {
    var current: File? = File(".").absoluteFile
    while (current != null) {
        val candidate = File(current, relative)
        if (candidate.exists()) return candidate
        current = current.parentFile
    }
    return File(relative).absoluteFile
}

/** 随包种子快照目录（APK 首装解包的就是它）。 */
internal fun seedSnapshotDir(): File = repoFile("android/app/src/main/assets/spec-seed")

/**
 * 单测用的 [SpecSnapshot]：直接指向磁盘目录，按 manifest 自述解析。
 *
 * 生产里由 SpecRepository（t8）给出快照；这里只是为了在 JVM 单测里复现同一个接口，
 * 让 [UaCatalog] 的消费路径与线上一致（不是另外造一套读法）。
 */
internal class DirectorySpecSnapshot(private val dir: File) : SpecSnapshot {

    private val manifestFileInternal: File =
        listOf("manifest.seed.json", "manifest.json")
            .map { File(dir, it) }
            .firstOrNull { it.isFile }
            ?: error("快照目录缺少 manifest：${dir.absolutePath}")

    private val manifest = SpecManifestParser.parse(manifestFileInternal.readBytes())

    override val dataVersion: String = manifest.dataVersion.value

    override val kind: SpecSnapshot.Kind =
        if (manifest.isSeed) SpecSnapshot.Kind.SEED else SpecSnapshot.Kind.REMOTE

    override val rootDir: File = dir

    override val generatedAt: String? = manifest.generatedAt

    override val manifestFile: File get() = manifestFileInternal

    override val modelShards: List<File> =
        File(dir, "models").walkTopDown()
            .filter { it.isFile && it.extension == "jsonl" }
            .sortedBy { it.path }
            .toList()

    override val shells: List<File> = jsonFiles(File(dir, "shells"))

    override val versionPools: List<File> = jsonFiles(File(dir, "versions"))

    private fun jsonFiles(directory: File): List<File> =
        directory.listFiles()
            ?.filter { it.isFile && it.extension == "json" }
            ?.sortedBy { it.name }
            ?: emptyList()
}

/** 只在 session 齐全时成立：任何随机调用都是移植多出了随机派生。 */
internal object SessionOnlyRandomSource : RandomSource {
    override fun nextBytes(size: Int): ByteArray = fail()
    override fun nextDouble(): Double = fail()
    override fun nextLong(fromInclusive: Long, untilExclusive: Long): Long = fail()

    private fun fail(): Nothing =
        throw AssertionError("session 已钉住随机段，UaComposer 不应调用 RandomSource")
}
