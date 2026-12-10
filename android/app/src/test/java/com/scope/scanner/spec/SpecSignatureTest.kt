package com.scope.scanner.spec

import java.security.Signature
import org.junit.Assert.assertEquals
import org.junit.Assert.assertThrows
import org.junit.Assert.assertTrue
import org.junit.Test

/** [SpecSignatures] 的纯单测：raw(r||s) ↔ DER 转换、key_id 选择、轮换与各种坏输入。 */
class SpecSignatureTest {

    private val key = TestSigningKey.create("specs-test")

    private val trust: SpecTrustStore = SpecTrustStore.fromPem("specs-test", key.publicKeyPem)

    private fun document(keyId: String, payload: ByteArray, signer: TestSigningKey = key): SpecSignatureDocument =
        SpecSignatures.parse(signatureDocument(keyId, signRaw(signer.keyPair, payload)))

    @Test
    fun verifiesSignatureOverRawBytes() {
        val payload = "manifest 的原始字节，不能被重新序列化".toByteArray(Charsets.UTF_8)

        val verdict = SpecSignatures.verify(payload, document("specs-test", payload), trust)

        assertEquals(SpecSignatureVerdict.Verified("specs-test"), verdict)
    }

    @Test
    fun rejectsTamperedPayload() {
        val payload = "payload".toByteArray(Charsets.UTF_8)
        val tampered = "payload!".toByteArray(Charsets.UTF_8)

        val verdict = SpecSignatures.verify(tampered, document("specs-test", payload), trust)

        assertTrue(verdict is SpecSignatureVerdict.Rejected)
        assertEquals(
            SpecSignatureFailure.MISMATCH,
            (verdict as SpecSignatureVerdict.Rejected).failure,
        )
    }

    @Test
    fun rejectsUnknownKeyId() {
        val payload = "payload".toByteArray(Charsets.UTF_8)

        val verdict = SpecSignatures.verify(payload, document("specs-unknown", payload), trust)

        assertTrue(verdict is SpecSignatureVerdict.Rejected)
        assertEquals(
            SpecSignatureFailure.UNKNOWN_KEY_ID,
            (verdict as SpecSignatureVerdict.Rejected).failure,
        )
        assertTrue(verdict.detail.contains("specs-unknown"))
    }

    @Test
    fun rejectsUnsupportedAlgorithm() {
        val payload = "payload".toByteArray(Charsets.UTF_8)
        val document = SpecSignatures.parse(
            signatureDocument("specs-test", signRaw(key.keyPair, payload), alg = "ecdsa-p384-sha256"),
        )

        val verdict = SpecSignatures.verify(payload, document, trust)

        assertTrue(verdict is SpecSignatureVerdict.Rejected)
        assertEquals(
            SpecSignatureFailure.ALGORITHM_UNSUPPORTED,
            (verdict as SpecSignatureVerdict.Rejected).failure,
        )
    }

    @Test
    fun rejectsMalformedSignatureDocuments() {
        assertThrows(SpecUpdateException::class.java) {
            SpecSignatures.parse("not json".toByteArray(Charsets.UTF_8))
        }
        assertThrows(SpecUpdateException::class.java) {
            SpecSignatures.parse(
                jsonObject(
                    "alg" to quote(SpecSignatures.ALGORITHM),
                    "key_id" to quote("specs-test"),
                    "value" to quote("AAAA"),
                ).toByteArray(Charsets.UTF_8),
            )
        }
        assertThrows(SpecUpdateException::class.java) {
            SpecSignatures.parse(
                jsonObject("alg" to quote(SpecSignatures.ALGORITHM), "value" to quote("x")).toByteArray(Charsets.UTF_8),
            )
        }
    }

    @Test
    fun acceptsOldAndNewKeysDuringRotation() {
        val old = TestSigningKey.create("specs-2026")
        val new = TestSigningKey.create("specs-2027")
        val rotation: SpecTrustStore = SpecTrustStore(
            mapOf(
                "specs-2026" to SpecPublicKeys.parsePem(old.publicKeyPem),
                "specs-2027" to SpecPublicKeys.parsePem(new.publicKeyPem),
            ),
        )
        val payload = "rotation".toByteArray(Charsets.UTF_8)

        assertTrue(
            SpecSignatures.verify(payload, document("specs-2026", payload, old), rotation) is SpecSignatureVerdict.Verified,
        )
        assertTrue(
            SpecSignatures.verify(payload, document("specs-2027", payload, new), rotation) is SpecSignatureVerdict.Verified,
        )
        // 还没认识新 key 的旧客户端必须拒绝新签名，而不是「验不了就放行」。
        assertTrue(
            SpecSignatures.verify(payload, document("specs-2027", payload, new), trust) is SpecSignatureVerdict.Rejected,
        )
    }

    @Test
    fun convertsDerSignaturesToRawForManyVectors() {
        repeat(24) { index ->
            val payload = ("vector-" + index).toByteArray(Charsets.UTF_8)
            val der = Signature.getInstance("SHA256withECDSA").run {
                initSign(key.keyPair.private)
                update(payload)
                sign()
            }
            val raw = derToRaw(der)
            assertEquals(64, raw.size)

            val verdict = SpecSignatures.verify(payload, SpecSignatures.parse(signatureDocument("specs-test", raw)), trust)

            assertEquals("第 " + index + " 条 DER→raw 验签失败", SpecSignatureVerdict.Verified("specs-test"), verdict)
        }
    }

    @Test
    fun pemRoundTrips() {
        val pem = SpecPublicKeys.toPem(key.keyPair.public)
        val parsed = SpecPublicKeys.parsePem(pem)

        assertTrue(parsed is java.security.interfaces.ECPublicKey)
        assertEquals(key.keyPair.public.encoded.toList(), parsed.encoded.toList())
    }
}
