package com.scope.scanner.spec

import java.security.KeyFactory
import java.security.PublicKey
import java.security.Signature
import java.security.interfaces.ECPublicKey
import java.security.spec.X509EncodedKeySpec
import java.util.Base64

/**
 * `manifest.sig` 的验签（t2 定的格式，客户端只读公钥）：
 *
 * ```json
 * {"alg":"ecdsa-p256-sha256","key_id":"specs-2026","value":"<base64(r||s，各 32 字节)>"}
 * ```
 *
 * 必须对**下载到的 manifest.json 原始字节**验签：不解析再序列化、不去空白、不重排字段
 * （改一个字节即失败）。JCA 的 `SHA256withECDSA` 只认 DER 编码，所以这里把 64 字节
 * r||s 转成 DER ECDSA-Sig-Value 再验；不用 `SHA256withECDSAinP1363Format`，
 * 因为它在 Android 8（minSdk 26）上不一定可用，而手写 DER 只有 20 行且可单测。
 */
object SpecSignatures {

    /** 与 t2 `tools/sign_manifest.py` 的 ALG 完全一致。 */
    const val ALGORITHM: String = "ecdsa-p256-sha256"

    /** r||s 定长：P-256 两个 32 字节整数。 */
    const val RAW_SIGNATURE_BYTES: Int = 64

    private const val JCA_ALGORITHM = "SHA256withECDSA"

    /**
     * 解析 manifest.sig。
     *
     * @throws SpecUpdateException `spec.signature_invalid`：不是 JSON 对象、缺字段、
     *   value 不是 64 字节 base64。
     */
    fun parse(documentBytes: ByteArray): SpecSignatureDocument {
        val root = try {
            JsonParser.parse(documentBytes.toString(Charsets.UTF_8))
        } catch (error: JsonParseException) {
            throw SpecUpdateException(
                SpecErrorCode.SignatureInvalid,
                "manifest.sig 不是合法 JSON：" + error.message,
                error,
            )
        }
        val document = root as? JsonObject
            ?: throw SpecUpdateException(SpecErrorCode.SignatureInvalid, "manifest.sig 根节点必须是 JSON 对象")
        val alg = (document["alg"] as? JsonString)?.value
            ?: throw SpecUpdateException(SpecErrorCode.SignatureInvalid, "manifest.sig 缺 alg")
        val keyId = (document["key_id"] as? JsonString)?.value
            ?: throw SpecUpdateException(SpecErrorCode.SignatureInvalid, "manifest.sig 缺 key_id")
        val value = (document["value"] as? JsonString)?.value
            ?: throw SpecUpdateException(SpecErrorCode.SignatureInvalid, "manifest.sig 缺 value")
        val raw = try {
            Base64.getDecoder().decode(value)
        } catch (error: IllegalArgumentException) {
            throw SpecUpdateException(SpecErrorCode.SignatureInvalid, "manifest.sig 的 value 不是合法 base64", error)
        }
        if (raw.size != RAW_SIGNATURE_BYTES) {
            throw SpecUpdateException(
                SpecErrorCode.SignatureInvalid,
                "manifest.sig 的 value 应为 " + RAW_SIGNATURE_BYTES + " 字节（r||s），实际 " + raw.size,
            )
        }
        if (keyId.isBlank()) {
            throw SpecUpdateException(SpecErrorCode.SignatureInvalid, "manifest.sig 的 key_id 不能为空")
        }
        return SpecSignatureDocument(alg = alg, keyId = keyId, raw = raw)
    }

    /**
     * 用 [trust] 里与 `key_id` 配对的公钥验证 [manifestBytes]。
     *
     * 轮换期信任表同时放旧 + 新公钥，按签名里的 key_id 选，互不影响。
     */
    fun verify(
        manifestBytes: ByteArray,
        document: SpecSignatureDocument,
        trust: SpecTrustStore,
    ): SpecSignatureVerdict {
        if (document.alg != ALGORITHM) {
            return SpecSignatureVerdict.Rejected(
                SpecSignatureFailure.ALGORITHM_UNSUPPORTED,
                "alg=\"" + document.alg + "\" 不是 " + ALGORITHM,
            )
        }
        val publicKey = trust.publicKey(document.keyId)
            ?: return SpecSignatureVerdict.Rejected(
                SpecSignatureFailure.UNKNOWN_KEY_ID,
                "key_id=" + document.keyId + " 不在信任列表（已知：" + trust.keyIds.joinToString(",") + "）",
            )
        val ecKey = publicKey as? ECPublicKey
            ?: return SpecSignatureVerdict.Rejected(SpecSignatureFailure.KEY_UNUSABLE, "公钥不是 EC 公钥")
        val fieldSize = ecKey.params?.curve?.field?.fieldSize ?: 0
        if (fieldSize != 256) {
            return SpecSignatureVerdict.Rejected(
                SpecSignatureFailure.KEY_UNUSABLE,
                "公钥曲线不是 P-256（fieldSize=" + fieldSize + "）",
            )
        }
        return try {
            val verifier = Signature.getInstance(JCA_ALGORITHM)
            verifier.initVerify(publicKey)
            verifier.update(manifestBytes)
            if (verifier.verify(rawToDer(document.raw))) {
                SpecSignatureVerdict.Verified(document.keyId)
            } else {
                SpecSignatureVerdict.Rejected(
                    SpecSignatureFailure.MISMATCH,
                    "签名与 manifest.json 原始字节不匹配（内容被改过或公钥不对）",
                )
            }
        } catch (error: Exception) {
            SpecSignatureVerdict.Rejected(
                SpecSignatureFailure.KEY_UNUSABLE,
                "验签执行失败：" + (error.message ?: error.javaClass.simpleName),
            )
        }
    }

    /** 64 字节 r||s → DER ECDSA-Sig-Value（JCA 只吃 DER）。 */
    internal fun rawToDer(raw: ByteArray): ByteArray {
        require(raw.size == RAW_SIGNATURE_BYTES) { "ECDSA 签名必须是 " + RAW_SIGNATURE_BYTES + " 字节" }
        val body = derInteger(raw.copyOfRange(0, 32)) + derInteger(raw.copyOfRange(32, 64))
        return byteArrayOf(0x30) + derLength(body.size) + body
    }

    private fun derInteger(value: ByteArray): ByteArray {
        var start = 0
        while (start < value.size - 1 && value[start] == 0.toByte()) start++
        var trimmed = value.copyOfRange(start, value.size)
        if ((trimmed[0].toInt() and 0x80) != 0) {
            trimmed = byteArrayOf(0) + trimmed
        }
        return byteArrayOf(0x02) + derLength(trimmed.size) + trimmed
    }

    private fun derLength(length: Int): ByteArray = when {
        length < 0x80 -> byteArrayOf(length.toByte())
        length < 0x100 -> byteArrayOf(0x81.toByte(), length.toByte())
        else -> byteArrayOf(0x82.toByte(), (length shr 8).toByte(), (length and 0xFF).toByte())
    }
}

/** manifest.sig 的解析结果。 */
class SpecSignatureDocument(
    val alg: String,
    val keyId: String,
    val raw: ByteArray,
)

/** 验签结论；[SpecSignatureVerdict.Rejected] 的 failure 会原样进 [SpecUpdateError]。 */
sealed interface SpecSignatureVerdict {
    data class Verified(val keyId: String) : SpecSignatureVerdict

    data class Rejected(val failure: SpecSignatureFailure, val detail: String) : SpecSignatureVerdict
}

/** 验签失败的具体原因（决定 UI 文案与是否重试）。 */
enum class SpecSignatureFailure(val wire: String) {
    /** 没有 manifest.sig（release 必须拒绝；debug 由策略决定是否接受并标记未签名）。 */
    UNSIGNED("unsigned"),

    /** 文件不是合法签名文档 / value 长度不对。 */
    MALFORMED("malformed"),

    /** alg 不是 ecdsa-p256-sha256。 */
    ALGORITHM_UNSUPPORTED("algorithm_unsupported"),

    /** key_id 不在信任表里（旧客户端遇到轮换后的新 key，或攻击者伪造）。 */
    UNKNOWN_KEY_ID("unknown_key_id"),

    /** 公钥不是 P-256 / 验签执行失败（环境问题）。 */
    KEY_UNUSABLE("key_unusable"),

    /** 签名与原始字节不匹配。 */
    MISMATCH("mismatch"),
    ;

    override fun toString(): String = wire
}

/**
 * 内置公钥信任表：`key_id → 公钥`。
 *
 * 轮换期同时放旧 + 新（keys/README.md 的流程），客户端按签名里的 key_id 选；
 * 公钥从 APK assets 的 `spec-keys/<key_id>.pem` 来，生产公钥未入库时这里是空的（见 t2）。
 */
class SpecTrustStore(keys: Map<String, PublicKey>) {

    private val byKeyId: Map<String, PublicKey> = keys.toMap()

    val keyIds: Set<String> get() = byKeyId.keys

    val isEmpty: Boolean get() = byKeyId.isEmpty()

    fun publicKey(keyId: String): PublicKey? = byKeyId[keyId]

    companion object {
        /** 没有任何公钥：release 策略下所有远端更新都会因验签失败被拒。 */
        val Empty: SpecTrustStore = SpecTrustStore(emptyMap())

        fun fromPem(keyId: String, pem: String): SpecTrustStore =
            SpecTrustStore(mapOf(keyId to SpecPublicKeys.parsePem(pem)))

        fun fromPemMap(pems: Map<String, String>): SpecTrustStore =
            SpecTrustStore(pems.mapValues { (_, pem) -> SpecPublicKeys.parsePem(pem) })
    }
}

/** EC 公钥 PEM（`-----BEGIN PUBLIC KEY-----`，SubjectPublicKeyInfo）解析。 */
object SpecPublicKeys {

    fun parsePem(pem: String): PublicKey {
        val base64 = pem.lineSequence()
            .filterNot { it.trim().startsWith("-----") }
            .joinToString("\n")
        if (base64.isBlank()) throw IllegalArgumentException("PEM 里没有公钥内容")
        val der = try {
            Base64.getMimeDecoder().decode(base64)
        } catch (error: IllegalArgumentException) {
            throw IllegalArgumentException("PEM 不是合法 base64：" + error.message, error)
        }
        return KeyFactory.getInstance("EC").generatePublic(X509EncodedKeySpec(der))
    }

    /** 生成 PEM（测试与工具用；生产公钥由 keys/README.md 的 openssl 流程产出）。 */
    fun toPem(publicKey: PublicKey): String {
        val base64 = Base64.getMimeEncoder(64, byteArrayOf('\n'.code.toByte())).encodeToString(publicKey.encoded)
        return "-----BEGIN PUBLIC KEY-----\n" + base64 + "\n-----END PUBLIC KEY-----\n"
    }
}
