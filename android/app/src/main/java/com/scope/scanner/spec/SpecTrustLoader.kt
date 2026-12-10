package com.scope.scanner.spec

import android.content.res.AssetManager
import java.io.IOException

/** 一个公钥资产加载失败；[keyId] 为 null 表示文件名本身不能作为 key_id。 */
data class SpecTrustFailure(
    val assetPath: String,
    val keyId: String?,
    val reason: String,
) {
    /** UI 单行文案：「test-key-1：PEM 不是合法 base64」。 */
    val summary: String get() = (keyId ?: assetPath) + "：" + reason
}

/**
 * 信任表加载结果。
 *
 * [failures] 必须被 UI 显示（R1）：解析失败不能被静默吞成「空表」，
 * 否则 release 会表现为「检查更新永远失败」而用户看不到原因。
 */
data class SpecTrustStatus(
    val keyIds: List<String> = emptyList(),
    val failures: List<SpecTrustFailure> = emptyList(),
) {
    val isEmpty: Boolean get() = keyIds.isEmpty()

    val hasFailures: Boolean get() = failures.isNotEmpty()

    companion object {
        val Empty: SpecTrustStatus = SpecTrustStatus()
    }
}

/** 信任表 + 加载状态。 */
data class SpecTrustLoad(
    val store: SpecTrustStore,
    val status: SpecTrustStatus,
)

/**
 * 从 APK assets 的 `spec-keys/<key_id>.pem` 构建 [SpecTrustStore]（R1 / spec-repository.md §4）。
 *
 * - key_id = 文件名去掉 `.pem`；同名只会有一个（文件系统约束）；
 * - 每个 PEM 独立解析，失败逐条进 [SpecTrustStatus.failures] 并打日志，不影响其他公钥；
 * - 目录不存在 / 为空时返回空表并打显式日志（release 下等于「远端更新不可用」）。
 *
 * 生产公钥放 `android/app/src/main/assets/spec-keys/`；测试公钥只放
 * `android/app/src/debug/assets/spec-keys/`（release 不内置任何测试密钥）。
 */
object SpecTrustLoader {

    /** assets 下的公钥目录。 */
    const val ASSET_DIR: String = "spec-keys"

    private const val PEM_SUFFIX: String = ".pem"

    /** Android 入口：扫 assets/spec-keys 目录。 */
    fun load(assets: AssetManager, logger: (String) -> Unit = {}): SpecTrustLoad {
        val names = try {
            assets.list(ASSET_DIR)?.sorted().orEmpty()
        } catch (error: IOException) {
            logger("spec trust: 读取 assets/" + ASSET_DIR + " 失败：" + error.message)
            return SpecTrustLoad(SpecTrustStore.Empty, SpecTrustStatus.Empty)
        }
        val pemNames = names.filter { it.endsWith(PEM_SUFFIX, ignoreCase = true) }
        if (pemNames.isEmpty()) {
            logger("spec trust: assets/" + ASSET_DIR + " 下没有 .pem 公钥（REQUIRE 策略下远端更新不可用）")
            return SpecTrustLoad(SpecTrustStore.Empty, SpecTrustStatus.Empty)
        }
        val entries = mutableListOf<Pair<String, ByteArray>>()
        val failures = mutableListOf<SpecTrustFailure>()
        for (name in pemNames) {
            val path = ASSET_DIR + "/" + name
            try {
                entries += name to assets.open(path).use { it.readBytes() }
            } catch (error: IOException) {
                val failure = SpecTrustFailure(path, name.removeSuffix(PEM_SUFFIX), "读取失败：" + error.message)
                failures += failure
                logger("spec trust: 读取公钥失败 " + path + "：" + error.message)
            }
        }
        val parsed = loadEntries(entries, logger)
        return SpecTrustLoad(
            store = parsed.store,
            status = SpecTrustStatus(
                keyIds = parsed.status.keyIds,
                failures = failures + parsed.status.failures,
            ),
        )
    }

    /**
     * 纯 JVM 入口（测试 / 工具用）：[entries] 为「文件名（含 .pem）→ PEM 字节」。
     *
     * 解析失败不抛异常，返回 [SpecTrustStatus.failures]；调用方负责显示/记录。
     */
    fun loadEntries(
        entries: List<Pair<String, ByteArray>>,
        logger: (String) -> Unit = {},
    ): SpecTrustLoad {
        val keys = linkedMapOf<String, java.security.PublicKey>()
        val failures = mutableListOf<SpecTrustFailure>()
        for ((fileName, bytes) in entries) {
            val keyId = fileName.removeSuffix(PEM_SUFFIX).trim()
            if (keyId.isEmpty()) {
                failures += SpecTrustFailure(fileName, null, "文件名无法作为 key_id")
                logger("spec trust: 忽略公钥 " + fileName + "：文件名无法作为 key_id")
                continue
            }
            val publicKey = try {
                SpecPublicKeys.parsePem(String(bytes, Charsets.UTF_8))
            } catch (error: Exception) {
                val reason = error.message ?: error.javaClass.simpleName
                failures += SpecTrustFailure(fileName, keyId, reason)
                logger("spec trust: 解析公钥失败 " + fileName + "（key_id=" + keyId + "）：" + reason)
                continue
            }
            keys[keyId] = publicKey
            logger("spec trust: 已加载公钥 key_id=" + keyId + "（" + fileName + "）")
        }
        if (keys.isEmpty() && failures.isEmpty()) {
            logger("spec trust: 没有可用的公钥（REQUIRE 策略下远端更新不可用）")
        }
        return SpecTrustLoad(
            store = SpecTrustStore(keys),
            status = SpecTrustStatus(keyIds = keys.keys.sorted(), failures = failures),
        )
    }
}
