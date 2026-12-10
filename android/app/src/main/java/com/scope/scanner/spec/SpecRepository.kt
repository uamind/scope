package com.scope.scanner.spec

import java.io.File
import java.io.FileInputStream
import java.io.FileOutputStream
import java.io.IOException
import java.nio.channels.FileChannel
import java.nio.file.AtomicMoveNotSupportedException
import java.nio.file.Files
import java.nio.file.StandardCopyOption
import java.nio.file.StandardOpenOption
import java.util.Locale
import java.util.UUID

/** 验签策略：release 必须验签；debug 允许无签名，但快照要显式标记「未签名数据」。 */
enum class SpecSignaturePolicy {
    /** release：manifest.sig 必须存在且验签通过；坏签名/未知 key_id 一律拒绝。 */
    REQUIRE,

    /**
     * debug：只有「manifest.sig 不存在」时放行，激活后的快照 `signatureVerified=false`；
     * 签名存在但不合法仍然拒绝——**禁止静默降级**（t8 补充契约第 5 条）。
     */
    ALLOW_UNSIGNED,
}

/**
 * 规格数据仓库：拉 manifest → 增量下载 → 验签/校验 → staging → 原子切换（计划书 §4.4）。
 *
 * 目录布局（应用私有目录下）：
 *
 * ```text
 * specs/
 *   current                      # 指针：当前快照目录名（= data_version），原子写
 *   .etag-<channel>              # manifest ETag，304 协商用
 *   .staging-<ver>-<uuid>/       # 构建中的快照（失败即整目录删除）
 *   2026.11.30.1/                # 已激活快照（保留 2 份）
 *     manifest.json  manifest.sig  .spec-meta.json  models/…  shells/…  versions/…
 *   seed-2026.11.30.1/           # 种子快照（首装兜底，不参与 2 份淘汰）
 * ```
 *
 * 线程模型：所有公开方法都在 [lock] 上串行；调用方负责放到 IO 线程（计划书 §3.4）。
 * 任何失败都返回 [SpecUpdateOutcome.Failed]，且**不动 current 指针与旧快照**。
 *
 * @param specsRoot 应用私有目录下的 `specs/`（不存在会自动创建）
 * @param source 远端地址（base + channel）
 * @param trust 内置公钥信任表（按 key_id 选；轮换期同时放旧+新）
 * @param signaturePolicy release 用 [SpecSignaturePolicy.REQUIRE]，debug 可用 ALLOW_UNSIGNED
 * @param clientVersionCode 当前 APK 的 versionCode，用于 `min_client` 门槛；null = 不检查
 * @param maxRetainedSnapshots 远端快照保留份数（计划书 §4.4：保留 2 版）
 */
class SpecRepository(
    private val specsRoot: File,
    private val source: SpecRemoteSource,
    private val trust: SpecTrustStore = SpecTrustStore.Empty,
    private val signaturePolicy: SpecSignaturePolicy = SpecSignaturePolicy.REQUIRE,
    private val clientVersionCode: Int? = null,
    private val maxRetainedSnapshots: Int = 2,
    private val clock: () -> Long = { System.currentTimeMillis() },
    private val logger: (String) -> Unit = {},
) {

    private val lock = Any()

    private val pointerFile = File(specsRoot, CURRENT_POINTER)

    private val etagFile = File(specsRoot, ETAG_PREFIX + source.channel.sanitizedForFileName())

    /**
     * 当前快照；`specs/current` 缺失/损坏/指向不可解析目录时返回 null。
     *
     * R2：`REQUIRE` 策略下**不供给**未签名远端快照（历史 debug 数据或降级残留），
     * 等价于「没有当前快照」——调用方自然回退随包种子。
     */
    fun currentSnapshot(): FileSpecSnapshot? = synchronized(lock) { readCurrentSnapshot() }

    /** 磁盘上现存的快照（新的在前），供设置页「数据版本」与排障用。 */
    fun retainedSnapshots(): List<FileSpecSnapshot> = synchronized(lock) { listSnapshots() }

    /**
     * 检查并安装更新。成功返回 [SpecUpdateOutcome.Activated]，失败返回 Failed 且旧快照不变。
     *
     * 顺序（任何一步失败都不激活）：ETag 协商 → 解析 manifest → 版本/门槛 → 验签
     * → staging 落盘（sha256/长度/records 校验）→ rename → 指针 → 清理旧版。
     */
    fun checkForUpdate(): SpecUpdateOutcome = synchronized(lock) { runUpdate() }

    /**
     * 首次启动安装随包种子（§3.3 第 1 步）：只在**没有当前快照**时生效。
     *
     * 种子由 APK 构建冻结，不走远端验签；快照 kind=[SpecSnapshot.Kind.SEED]，不算「未签名数据」。
     *
     * @param seedDir 已从 assets 解出的种子目录（含 `manifest.seed.json`）
     */
    fun installSeed(seedDir: File): SpecUpdateOutcome = synchronized(lock) { runSeedInstall(seedDir) }

    // ------------------------------------------------------------------ 更新

    private fun runUpdate(): SpecUpdateOutcome {
        // R1：未配置数据源时显式失败，不发请求、不写 lastSpecCheckAt（UI 也禁用按钮）。
        if (!source.isConfigured) {
            return failed(
                SpecErrorCode.NotConfigured,
                "数据源未配置：当前构建没有注入 scope.specBaseUrl（BuildConfig.SPEC_BASE_URL 为空）",
            )
        }
        val loaded = readCurrentSnapshot()
        // release 策略不接受历史遗留的未签名快照（例如 debug 版升级上来）：当成没有快照，重新下载并验签。
        val current = if (signaturePolicy == SpecSignaturePolicy.REQUIRE && loaded != null && loaded.isUnsignedRemote) {
            logger("当前快照未验签，" + signaturePolicy + " 策略下重新安装")
            null
        } else {
            loaded
        }
        cleanStaleStaging()

        // 没有当前快照时不能用 ETag：否则可能 304 回来却没有任何本地数据。
        val response = try {
            source.fetchManifest(if (current == null) null else readEtag())
        } catch (error: SpecUpdateException) {
            return failed(error.code, error.message ?: "拉取 manifest 失败", error)
        }
        if (response.isNotModified) {
            return SpecUpdateOutcome.UpToDate(current, SpecUpdateOutcome.UpToDate.Reason.NOT_MODIFIED)
        }
        if (!response.isOk) {
            return failed(SpecErrorCode.Network, "GET " + source.manifestUrl + " 返回 HTTP " + response.status)
        }
        val manifestBytes = response.body
        if (manifestBytes.isEmpty()) {
            return failed(SpecErrorCode.ManifestInvalid, "manifest 是空响应")
        }

        val manifest = try {
            SpecManifestParser.parse(manifestBytes)
        } catch (error: SpecManifestException) {
            return SpecUpdateOutcome.Failed(mapManifestError(error))
        }
        if (manifest.kind != SpecManifest.Kind.FULL) {
            return failed(
                SpecErrorCode.ManifestInvalid,
                "远端 manifest 的 kind 必须是 full，实际 " + manifest.kind.wire,
            )
        }
        if (clientVersionCode != null && manifest.requiresNewerClient(clientVersionCode)) {
            return failed(
                SpecErrorCode.ClientTooOld,
                "manifest 要求 android versionCode≥" + manifest.minClient?.androidVersionCode +
                    "，当前 " + clientVersionCode + "：请升级客户端，保留旧快照",
            )
        }
        val currentVersion = current?.let { SpecDataVersion.parseOrNull(it.dataVersion) }
        if (currentVersion != null && !manifest.dataVersion.isNewerThan(currentVersion)) {
            return SpecUpdateOutcome.UpToDate(current, SpecUpdateOutcome.UpToDate.Reason.SAME_OR_OLDER_VERSION)
        }

        // 验签：对原始字节；缺失签名是否放行只看策略，坏签名永远拒绝。
        val signatureBytes = try {
            source.fetchSignature()
        } catch (error: SpecUpdateException) {
            return failed(error.code, error.message ?: "拉取 manifest.sig 失败", error)
        }
        var signatureVerified = false
        var signatureKeyId: String? = null
        if (signatureBytes == null) {
            if (signaturePolicy == SpecSignaturePolicy.REQUIRE) {
                return SpecUpdateOutcome.Failed(
                    SpecUpdateError(
                        code = SpecErrorCode.SignatureInvalid,
                        message = "manifest.sig 缺失：release 构建要求验签通过（禁止静默降级）",
                        signatureFailure = SpecSignatureFailure.UNSIGNED,
                    ),
                )
            }
            logger("manifest.sig 缺失：按 " + signaturePolicy + " 接受未签名数据（UI 必须标记）")
        } else {
            val document = try {
                SpecSignatures.parse(signatureBytes)
            } catch (error: SpecUpdateException) {
                return failed(error.code, error.message ?: "manifest.sig 解析失败", error)
            }
            when (val verdict = SpecSignatures.verify(manifestBytes, document, trust)) {
                is SpecSignatureVerdict.Verified -> {
                    signatureVerified = true
                    signatureKeyId = verdict.keyId
                }
                is SpecSignatureVerdict.Rejected -> {
                    return SpecUpdateOutcome.Failed(
                        SpecUpdateError(
                            code = SpecErrorCode.SignatureInvalid,
                            message = "验签失败：" + verdict.detail,
                            signatureFailure = verdict.failure,
                        ),
                    )
                }
            }
        }

        val staging = File(specsRoot, STAGING_PREFIX + manifest.dataVersion.value + "-" + UUID.randomUUID())
        var downloaded = 0
        var reused = 0
        try {
            if (!staging.isDirectory && !staging.mkdirs()) {
                throw SpecUpdateException(SpecErrorCode.StorageInvalid, "建 staging 目录失败：" + staging)
            }
            val currentSha = current?.manifest?.sha256ByPath ?: emptyMap()
            for (entry in manifest.files) {
                if (stageFile(entry, current, currentSha, staging)) downloaded++ else reused++
            }
            writeBytesFsync(File(staging, MANIFEST_FILE), manifestBytes)
            signatureBytes?.let { writeBytesFsync(File(staging, SIGNATURE_FILE), it) }
            writeMeta(
                directory = staging,
                dataVersion = manifest.dataVersion.value,
                kind = KIND_REMOTE,
                signed = signatureVerified,
                keyId = signatureKeyId,
            )
            fsyncDirectory(staging)

            val target = activateDirectory(staging, manifest.dataVersion.value)
            writePointer(manifest.dataVersion.value)
            writeEtag(response.etag)
            pruneSnapshots(manifest.dataVersion.value)
            val snapshot = readSnapshot(target)
            if (snapshot == null) {
                if (current != null) writePointer(current.dataVersion) else pointerFile.delete()
                target.deleteRecursively()
                return failed(SpecErrorCode.StorageInvalid, "激活后读不到快照：" + target)
            }
            logger("激活 spec " + manifest.dataVersion.value + "：下载 " + downloaded + "，复用 " + reused)
            return SpecUpdateOutcome.Activated(
                snapshot = snapshot,
                previousDataVersion = current?.dataVersion,
                downloadedFiles = downloaded,
                reusedFiles = reused,
            )
        } catch (error: SpecUpdateException) {
            staging.deleteRecursively()
            return failed(error.code, error.message ?: "更新失败", error)
        } catch (error: IOException) {
            staging.deleteRecursively()
            return SpecUpdateOutcome.Failed(mapIoError(error))
        }
    }

    /**
     * 落一个数据文件到 staging。
     *
     * @return true = 真下载了；false = 从当前快照复用（硬链接或复制，已是可信字节）
     */
    private fun stageFile(
        entry: SpecManifest.FileEntry,
        current: FileSpecSnapshot?,
        currentSha: Map<String, String>,
        staging: File,
    ): Boolean {
        val target = File(staging, entry.path)
        val parent = target.parentFile
        if (parent != null && !parent.isDirectory && !parent.mkdirs()) {
            throw SpecUpdateException(SpecErrorCode.StorageInvalid, "建目录失败：" + parent)
        }
        val existing = current?.resolve(entry.path)
        if (existing != null && existing.isFile && entry.sha256Matches(currentSha[entry.path] ?: "")) {
            if (entry.sha256Matches(SpecHashes.sha256(existing))) {
                linkOrCopy(existing, target)
                return false
            }
            logger("复用文件摘要不符，改为重新下载：" + entry.path)
        }

        val bytes = source.fetchFile(entry.path)
        if (bytes.size.toLong() != entry.bytes) {
            throw SpecUpdateException(
                SpecErrorCode.ShaMismatch,
                entry.path + " 长度不符：manifest=" + entry.bytes + " 实际=" + bytes.size,
            )
        }
        val actual = SpecHashes.sha256(bytes)
        if (!entry.sha256Matches(actual)) {
            throw SpecUpdateException(
                SpecErrorCode.ShaMismatch,
                entry.path + " sha256 不符：manifest=" + entry.sha256 + " 实际=" + actual,
            )
        }
        if (entry.kind == SpecManifest.FileKind.MODELS && entry.records != null) {
            val lines = SpecHashes.nonBlankLines(bytes)
            if (lines != entry.records) {
                throw SpecUpdateException(
                    SpecErrorCode.RecordsMismatch,
                    entry.path + " records 不符：manifest=" + entry.records + " 实际=" + lines,
                )
            }
        }
        writeBytesFsync(target, bytes)
        return true
    }

    // ------------------------------------------------------------------ 种子

    private fun runSeedInstall(seedDir: File): SpecUpdateOutcome {
        val current = readCurrentSnapshot()
        if (current != null) {
            return SpecUpdateOutcome.UpToDate(current, SpecUpdateOutcome.UpToDate.Reason.CURRENT_EXISTS)
        }
        cleanStaleStaging()
        val seedManifestFile = listOf(File(seedDir, SEED_MANIFEST_FILE), File(seedDir, MANIFEST_FILE))
            .firstOrNull { it.isFile }
            ?: return failed(SpecErrorCode.ManifestInvalid, "种子目录缺 manifest：" + seedDir)
        val seedManifest = try {
            SpecManifestParser.parse(seedManifestFile)
        } catch (error: SpecManifestException) {
            return SpecUpdateOutcome.Failed(mapManifestError(error))
        }
        if (seedManifest.kind != SpecManifest.Kind.SEED) {
            return failed(
                SpecErrorCode.ManifestInvalid,
                "种子 manifest 的 kind 必须是 seed，实际 " + seedManifest.kind.wire,
            )
        }

        val staging = File(specsRoot, STAGING_PREFIX + "seed-" + UUID.randomUUID())
        try {
            if (!staging.isDirectory && !staging.mkdirs()) {
                throw SpecUpdateException(SpecErrorCode.StorageInvalid, "建 staging 目录失败：" + staging)
            }
            seedDir.walkTopDown().filter { it.isFile }.forEach { file ->
                val relative = file.relativeTo(seedDir).invariantSeparatorsPath
                if (relative.startsWith(".") || relative == SEED_MANIFEST_FILE || relative == MANIFEST_FILE) {
                    return@forEach
                }
                val target = File(staging, relative)
                target.parentFile?.let { parent ->
                    if (!parent.isDirectory && !parent.mkdirs()) {
                        throw SpecUpdateException(SpecErrorCode.StorageInvalid, "建目录失败：" + parent)
                    }
                }
                copyFileWithFsync(file, target)
            }
            copyFileWithFsync(seedManifestFile, File(staging, SEED_MANIFEST_FILE))
            writeMeta(
                directory = staging,
                dataVersion = seedManifest.dataVersion.value,
                kind = KIND_SEED,
                signed = false,
                keyId = null,
            )
            fsyncDirectory(staging)

            val target = activateDirectory(staging, seedManifest.dataVersion.value)
            writePointer(seedManifest.dataVersion.value)
            val snapshot = readSnapshot(target)
                ?: return failed(SpecErrorCode.StorageInvalid, "种子快照读取失败：" + target)
            logger("安装种子快照 " + seedManifest.dataVersion.value)
            return SpecUpdateOutcome.Activated(
                snapshot = snapshot,
                previousDataVersion = null,
                downloadedFiles = 0,
                reusedFiles = seedManifest.files.size,
            )
        } catch (error: SpecUpdateException) {
            staging.deleteRecursively()
            return failed(error.code, error.message ?: "种子安装失败", error)
        } catch (error: IOException) {
            staging.deleteRecursively()
            return SpecUpdateOutcome.Failed(mapIoError(error))
        }
    }

    // ------------------------------------------------------------------ 快照读取

    private fun readCurrentSnapshot(): FileSpecSnapshot? {
        if (!pointerFile.isFile) return null
        val name = try {
            pointerFile.readText(Charsets.UTF_8).trim()
        } catch (error: IOException) {
            logger("读 current 指针失败：" + error.message)
            return null
        }
        if (name.isEmpty() || name == "." || name == ".." || name.contains('/') || name.contains('\\')) {
            logger("specs/current 指针非法：" + name)
            return null
        }
        val directory = File(specsRoot, name)
        if (!directory.isDirectory) {
            logger("specs/current 指向不存在的目录：" + name)
            return null
        }
        val snapshot = readSnapshot(directory) ?: return null
        // R2：REQUIRE 策略下未签名远端快照视为「没有当前快照」——
        // 否则历史 debug 数据会继续被机型库/指纹读取，直到用户手动检查更新。
        if (signaturePolicy == SpecSignaturePolicy.REQUIRE && snapshot.isUnsignedRemote) {
            logger(
                "REQUIRE 策略拒绝未签名远端快照：" + snapshot.dataVersion +
                    "（按无当前快照处理，回退种子）",
            )
            return null
        }
        return snapshot
    }

    private fun readSnapshot(directory: File): FileSpecSnapshot? {
        val manifestFile = listOf(File(directory, MANIFEST_FILE), File(directory, SEED_MANIFEST_FILE))
            .firstOrNull { it.isFile }
            ?: return null
        val manifest = try {
            SpecManifestParser.parse(manifestFile)
        } catch (error: SpecManifestException) {
            logger("快照 manifest 不可解析：" + directory.name + "：" + error.message)
            return null
        }
        val meta = readMeta(directory)
        val kind = when (meta?.kind) {
            KIND_REMOTE -> SpecSnapshot.Kind.REMOTE
            KIND_SEED -> SpecSnapshot.Kind.SEED
            else -> if (manifest.kind == SpecManifest.Kind.SEED) {
                SpecSnapshot.Kind.SEED
            } else {
                SpecSnapshot.Kind.REMOTE
            }
        }
        return FileSpecSnapshot(
            dataVersion = manifest.dataVersion.value,
            kind = kind,
            rootDir = directory,
            generatedAt = manifest.generatedAt,
            manifestFile = manifestFile,
            manifest = manifest,
            signatureKeyId = meta?.keyId,
            signatureVerified = meta?.signed == true,
        )
    }

    private fun listSnapshots(): List<FileSpecSnapshot> =
        listSnapshotDirectories()
            .mapNotNull { readSnapshot(it) }
            .sortedWith(
                compareByDescending<FileSpecSnapshot>(
                    { SpecDataVersion.parseOrNull(it.dataVersion) ?: SpecDataVersion.parse(FALLBACK_VERSION) },
                ),
            )

    private fun listSnapshotDirectories(): List<File> {
        val children = specsRoot.listFiles() ?: return emptyList()
        return children.filter { directory ->
            directory.isDirectory &&
                !directory.name.startsWith(".") &&
                (File(directory, MANIFEST_FILE).isFile || File(directory, SEED_MANIFEST_FILE).isFile)
        }
    }

    // ------------------------------------------------------------------ 元信息

    private fun readMeta(directory: File): SnapshotMeta? {
        val file = File(directory, META_FILE)
        if (!file.isFile) return null
        return try {
            val root = JsonParser.parse(file.readText(Charsets.UTF_8))
            val objectNode = root as? JsonObject ?: return null
            SnapshotMeta(
                signed = (objectNode["signed"] as? JsonBoolean)?.value ?: false,
                keyId = (objectNode["keyId"] as? JsonString)?.value,
                kind = (objectNode["kind"] as? JsonString)?.value,
            )
        } catch (error: Exception) {
            logger("读 " + META_FILE + " 失败：" + (error.message ?: error.javaClass.simpleName))
            null
        }
    }

    private fun writeMeta(
        directory: File,
        dataVersion: String,
        kind: String,
        signed: Boolean,
        keyId: String?,
    ) {
        val json = buildString {
            append("{\n")
            append("  \"dataVersion\": ").append(jsonString(dataVersion)).append(",\n")
            append("  \"kind\": ").append(jsonString(kind)).append(",\n")
            append("  \"signed\": ").append(signed).append(",\n")
            append("  \"keyId\": ").append(keyId?.let(::jsonString) ?: "null").append(",\n")
            append("  \"activatedAt\": ").append(clock()).append("\n")
            append("}\n")
        }
        writeBytesFsync(File(directory, META_FILE), json.toByteArray(Charsets.UTF_8))
    }

    private fun jsonString(value: String): String {
        val builder = StringBuilder(value.length + 2)
        builder.append('"')
        for (char in value) {
            when (char) {
                '\\' -> builder.append("\\\\")
                '"' -> builder.append("\\\"")
                '\n' -> builder.append("\\n")
                '\r' -> builder.append("\\r")
                '\t' -> builder.append("\\t")
                else -> if (char < ' ') builder.append(String.format(Locale.ROOT, "\\u%04x", char.code)) else builder.append(char)
            }
        }
        builder.append('"')
        return builder.toString()
    }

    // ------------------------------------------------------------------ 磁盘原子性

    private fun activateDirectory(staging: File, dataVersion: String): File {
        val target = File(specsRoot, dataVersion)
        if (target.exists() && !target.deleteRecursively()) {
            throw SpecUpdateException(SpecErrorCode.StorageInvalid, "无法清理残留快照目录：" + target)
        }
        try {
            Files.move(staging.toPath(), target.toPath(), StandardCopyOption.ATOMIC_MOVE)
        } catch (error: AtomicMoveNotSupportedException) {
            Files.move(staging.toPath(), target.toPath())
        }
        return target
    }

    private fun writePointer(dataVersion: String) {
        writeAtomically(pointerFile, (dataVersion + "\n").toByteArray(Charsets.UTF_8))
    }

    private fun writeAtomically(target: File, bytes: ByteArray) {
        val parent = target.parentFile ?: throw IOException("目标没有父目录：" + target)
        if (!parent.isDirectory && !parent.mkdirs()) {
            throw IOException("建目录失败：" + parent)
        }
        val temp = File(parent, target.name + ".tmp-" + UUID.randomUUID())
        try {
            writeBytesFsync(temp, bytes)
            try {
                Files.move(
                    temp.toPath(),
                    target.toPath(),
                    StandardCopyOption.REPLACE_EXISTING,
                    StandardCopyOption.ATOMIC_MOVE,
                )
            } catch (error: AtomicMoveNotSupportedException) {
                Files.move(temp.toPath(), target.toPath(), StandardCopyOption.REPLACE_EXISTING)
            }
        } finally {
            if (temp.exists()) temp.delete()
        }
    }

    private fun writeBytesFsync(target: File, bytes: ByteArray) {
        val parent = target.parentFile
        if (parent != null && !parent.isDirectory && !parent.mkdirs()) {
            throw IOException("建目录失败：" + parent)
        }
        FileOutputStream(target).use { output ->
            output.write(bytes)
            output.flush()
            output.fd.sync()
        }
    }

    private fun copyFileWithFsync(source: File, target: File) {
        FileInputStream(source).use { input ->
            FileOutputStream(target).use { output ->
                input.copyTo(output)
                output.flush()
                output.fd.sync()
            }
        }
    }

    /** 同盘硬链接（省一次全量复制），失败退回复制。 */
    private fun linkOrCopy(source: File, target: File) {
        try {
            Files.createLink(target.toPath(), source.toPath())
        } catch (error: Exception) {
            copyFileWithFsync(source, target)
        }
    }

    /** 目录 fsync（尽力而为）：Android/Linux 支持，部分文件系统不支持就跳过。 */
    private fun fsyncDirectory(directory: File) {
        try {
            FileChannel.open(directory.toPath(), StandardOpenOption.READ).use { it.force(true) }
        } catch (error: IOException) {
            logger("目录 fsync 不支持，跳过：" + directory.name)
        }
    }

    // ------------------------------------------------------------------ 清理与错误

    private fun cleanStaleStaging() {
        specsRoot.listFiles()?.forEach { child ->
            if (child.name.startsWith(STAGING_PREFIX)) {
                logger("清理残留 staging：" + child.name)
                child.deleteRecursively()
            }
        }
    }

    private fun pruneSnapshots(currentVersion: String?) {
        val remotes = listSnapshotDirectories()
            .filter { File(it, MANIFEST_FILE).isFile }
            .sortedWith(
                compareByDescending<File>(
                    { SpecDataVersion.parseOrNull(it.name) ?: SpecDataVersion.parse(FALLBACK_VERSION) },
                ),
            )
        remotes.drop(maxRetainedSnapshots.coerceAtLeast(1)).forEach { directory ->
            if (directory.name != currentVersion) {
                logger("清理旧快照：" + directory.name)
                directory.deleteRecursively()
            }
        }
    }

    private fun readEtag(): String? {
        if (!etagFile.isFile) return null
        return try {
            etagFile.readText(Charsets.UTF_8).trim().takeIf { it.isNotEmpty() }
        } catch (error: IOException) {
            logger("读 ETag 失败：" + error.message)
            null
        }
    }

    private fun writeEtag(etag: String?) {
        if (etag.isNullOrBlank()) {
            etagFile.delete()
            return
        }
        try {
            writeAtomically(etagFile, (etag + "\n").toByteArray(Charsets.UTF_8))
        } catch (error: IOException) {
            logger("写 ETag 失败：" + error.message)
        }
    }

    private fun mapManifestError(error: SpecManifestException): SpecUpdateError = when (error.code) {
        SpecManifestError.VersionUnsupported -> SpecUpdateError(
            SpecErrorCode.VersionUnsupported,
            error.message ?: "manifest schema 版本过高",
        )
        SpecManifestError.Invalid -> SpecUpdateError(
            SpecErrorCode.ManifestInvalid,
            error.message ?: "manifest 不合法",
        )
    }

    private fun mapIoError(error: IOException): SpecUpdateError {
        val message = error.message ?: error.javaClass.simpleName
        val noSpace = message.contains("No space left", ignoreCase = true) ||
            message.contains("ENOSPC", ignoreCase = true)
        return SpecUpdateError(
            code = if (noSpace) SpecErrorCode.DiskFull else SpecErrorCode.StorageInvalid,
            message = message,
        )
    }

    private fun failed(code: SpecErrorCode, message: String, cause: Throwable? = null): SpecUpdateOutcome.Failed =
        SpecUpdateOutcome.Failed(SpecUpdateError(code, message + (cause?.message?.let { "（" + it + "）" } ?: "")))

    private data class SnapshotMeta(
        val signed: Boolean,
        val keyId: String?,
        val kind: String?,
    )

    private fun String.sanitizedForFileName(): String =
        map { char -> if (char.isLetterOrDigit() || char == '.' || char == '-' || char == '_') char else '_' }
            .joinToString("")

    companion object {
        const val MANIFEST_FILE: String = "manifest.json"
        const val SEED_MANIFEST_FILE: String = "manifest.seed.json"
        const val SIGNATURE_FILE: String = "manifest.sig"
        const val META_FILE: String = ".spec-meta.json"
        const val CURRENT_POINTER: String = "current"

        private const val STAGING_PREFIX = ".staging-"
        private const val ETAG_PREFIX = ".etag-"
        private const val KIND_REMOTE = "remote"
        private const val KIND_SEED = "seed"
        private const val FALLBACK_VERSION = "2000.1.1.0"
    }
}
