package com.scope.scanner.spec

import java.io.File
import java.io.IOException
import java.io.OutputStream
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.security.KeyPair
import java.security.KeyPairGenerator
import java.security.MessageDigest
import java.security.Signature
import java.security.spec.ECGenParameterSpec
import java.util.Base64
import java.util.Collections
import java.util.concurrent.ConcurrentHashMap

/** 测试用 EC P-256 密钥对；公钥按 keys/README.md 的 PEM 形式喂给 [SpecTrustStore]。 */
class TestSigningKey(val keyId: String, val keyPair: KeyPair) {

    val publicKeyPem: String = SpecPublicKeys.toPem(keyPair.public)

    companion object {
        fun create(keyId: String = "specs-test"): TestSigningKey {
            val generator = KeyPairGenerator.getInstance("EC")
            generator.initialize(ECGenParameterSpec("secp256r1"))
            return TestSigningKey(keyId, generator.generateKeyPair())
        }
    }
}

/** 生成 manifest.sig 的 JSON（t2 格式：alg / key_id / value=base64(r||s)）。 */
fun signatureDocument(
    keyId: String,
    raw: ByteArray,
    alg: String = SpecSignatures.ALGORITHM,
): ByteArray = jsonObject(
    "alg" to quote(alg),
    "key_id" to quote(keyId),
    "value" to quote(Base64.getEncoder().encodeToString(raw)),
).toByteArray(Charsets.UTF_8)

/** P-256 原始签名（r||s 64B）；JVM 没有 P1363 实现时退回 DER 再转换。 */
fun signRaw(keyPair: KeyPair, data: ByteArray): ByteArray {
    val p1363 = try {
        Signature.getInstance("SHA256withECDSAinP1363Format")
    } catch (error: Exception) {
        null
    }
    if (p1363 != null) {
        p1363.initSign(keyPair.private)
        p1363.update(data)
        return p1363.sign()
    }
    val der = Signature.getInstance("SHA256withECDSA")
    der.initSign(keyPair.private)
    der.update(data)
    return derToRaw(der.sign())
}

/** DER ECDSA-Sig-Value → 64 字节 r||s（测试侧实现，用来反向核对客户端 raw→DER）。 */
fun derToRaw(der: ByteArray): ByteArray {
    var index = 0

    fun readLength(): Int {
        var length = der[index++].toInt() and 0xFF
        if ((length and 0x80) != 0) {
            val byteCount = length and 0x7F
            length = 0
            repeat(byteCount) {
                length = (length shl 8) or (der[index++].toInt() and 0xFF)
            }
        }
        return length
    }

    check(der[index++] == 0x30.toByte()) { "不是 DER SEQUENCE" }
    readLength()
    check(der[index++] == 0x02.toByte()) { "缺 r 的 INTEGER" }
    val rLength = readLength()
    val r = der.copyOfRange(index, index + rLength)
    index += rLength
    check(der[index++] == 0x02.toByte()) { "缺 s 的 INTEGER" }
    val sLength = readLength()
    val s = der.copyOfRange(index, index + sLength)

    fun normalize(value: ByteArray): ByteArray {
        var start = 0
        while (start < value.size - 1 && value[start] == 0.toByte()) start++
        val trimmed = value.copyOfRange(start, value.size)
        val result = ByteArray(32)
        trimmed.copyInto(result, 32 - trimmed.size)
        return result
    }

    return normalize(r) + normalize(s)
}

/** 合成一份 manifest 的参数；默认值构成「最小合法全量包」。 */
data class PackSpec(
    val dataVersion: String,
    val schemaVersion: Int = 1,
    val kind: String = "full",
    val channel: String = "stable",
    val minClientVersionCode: Int = 10000,
    val modelLines: Int = 2,
    val declaredModelRecords: Int? = null,
    val shellRecords: Int = 1,
    val versionRecords: Int = 1,
)

/** 一份可分发的包：manifest 原始字节 + 签名（可无）+ 数据文件。 */
class Pack(
    val manifestBytes: ByteArray,
    val signatureBytes: ByteArray?,
    val files: Map<String, ByteArray>,
) {
    fun withFiles(replacement: Map<String, ByteArray>): Pack = Pack(manifestBytes, signatureBytes, replacement)

    fun withSignature(signature: ByteArray?): Pack = Pack(manifestBytes, signature, files)
}

fun modelJsonl(lines: Int): ByteArray {
    val builder = StringBuilder()
    for (index in 1..lines) {
        builder.append(jsonObject("id" to quote("android:test:model-" + index))).append('\n')
    }
    return builder.toString().toByteArray(Charsets.UTF_8)
}

fun shellJson(records: Int): ByteArray {
    val shells = (1..records).joinToString(",") { index ->
        jsonObject("id" to quote("shell-" + index), "app" to quote("wechat"))
    }
    return jsonObject(
        "app" to quote("wechat"),
        "shells" to ("[" + shells + "]"),
    ).toByteArray(Charsets.UTF_8)
}

fun versionJson(records: Int): ByteArray {
    val pool = (1..records).joinToString(",") { index ->
        jsonObject("version" to quote("8.0." + index))
    }
    return jsonObject(
        "app" to quote("wechat"),
        "android" to jsonObject("pool" to ("[" + pool + "]")),
    ).toByteArray(Charsets.UTF_8)
}

fun buildManifest(spec: PackSpec, files: Map<String, ByteArray>): ByteArray {
    val declaredModels = spec.declaredModelRecords ?: spec.modelLines
    val entries = files.map { (path, bytes) ->
        val kind = path.substringBefore('/')
        val app = path.substringAfterLast('/').removeSuffix(".json")
        val platform = if (kind == "models") path.split('/')[1] else null
        val fields = mutableListOf<Pair<String, String>>()
        fields += "path" to quote(path)
        fields += "kind" to quote(kind)
        when (kind) {
            "models" -> {
                fields += "platform" to quote(platform!!)
                fields += "records" to declaredModels.toString()
            }
            "shells" -> {
                fields += "app" to quote(app)
                fields += "records" to spec.shellRecords.toString()
            }
            "versions" -> {
                fields += "app" to quote(app)
                fields += "records" to spec.versionRecords.toString()
            }
        }
        fields += "bytes" to bytes.size.toString()
        fields += "sha256" to quote(sha256Hex(bytes))
        jsonObject(fields)
    }
    return jsonObject(
        "schema_version" to spec.schemaVersion.toString(),
        "dataset" to quote("scope-device-specs"),
        "kind" to quote(spec.kind),
        "channel" to quote(spec.channel),
        "data_version" to quote(spec.dataVersion),
        "generated_at" to quote("2026-11-30T10:00:00+08:00"),
        "counts" to jsonObject(
            "models" to declaredModels.toString(),
            "variants" to declaredModels.toString(),
            "models_android" to declaredModels.toString(),
            "models_ios" to "0",
            "shells" to spec.shellRecords.toString(),
            "version_pools" to "1",
        ),
        "shards" to jsonObject("models_android" to "1"),
        "min_client" to jsonObject("android_version_code" to spec.minClientVersionCode.toString()),
        "files" to ("[" + entries.joinToString(",") + "]"),
    ).toByteArray(Charsets.UTF_8)
}

fun buildPack(
    spec: PackSpec,
    signer: TestSigningKey? = null,
    signatureKeyId: String? = null,
): Pack {
    val files = linkedMapOf(
        "models/android/00.jsonl" to modelJsonl(spec.modelLines),
        "shells/wechat.json" to shellJson(spec.shellRecords),
        "versions/wechat.json" to versionJson(spec.versionRecords),
    )
    val manifest = buildManifest(spec, files)
    val signature = signer?.let { key ->
        signatureDocument(signatureKeyId ?: key.keyId, signRaw(key.keyPair, manifest))
    }
    return Pack(manifest, signature, files)
}

/** 极简 JSON 写出器：值必须已经是 JSON 字面量（用 [quote] 包字符串）。 */
fun jsonObject(vararg pairs: Pair<String, String>): String = jsonObject(pairs.toList())

fun jsonObject(pairs: List<Pair<String, String>>): String =
    pairs.joinToString(separator = ",", prefix = "{", postfix = "}") { (key, value) ->
        quote(key) + ":" + value
    }

fun quote(value: String): String = "\"" + value + "\""

fun sha256Hex(bytes: ByteArray): String =
    MessageDigest.getInstance("SHA-256").digest(bytes).joinToString("") { byte ->
        "%02x".format(byte.toInt() and 0xFF)
    }

/**
 * 本地 HTTP 规格仓库：手写的最小 HTTP/1.1 服务（[ServerSocket]），真实走 TCP，不用 mock。
 *
 * 不用 JDK 的 com.sun.net.httpserver：jdk.httpserver 模块不在 kotlinc 的默认可见模块集合里，
 * 会让整包单测编译失败；ServerSocket 只依赖 java.base，零构建配置。
 */
class LocalSpecServer : AutoCloseable {

    private class Route(val status: Int, val body: ByteArray, val etag: String?)

    private val routes = ConcurrentHashMap<String, Route>()

    private val requestLog: MutableList<String> = Collections.synchronizedList(mutableListOf())

    private val serverSocket = ServerSocket(0, 64, InetAddress.getByName("127.0.0.1"))

    private val worker = Thread({ acceptLoop() }, "spec-test-http").apply { isDaemon = true }

    val baseUrl: String get() = "http://127.0.0.1:" + serverSocket.localPort

    fun start() {
        worker.start()
    }

    private fun acceptLoop() {
        while (!serverSocket.isClosed) {
            val socket = try {
                serverSocket.accept()
            } catch (error: IOException) {
                return
            }
            try {
                socket.use { connection -> handle(connection) }
            } catch (error: IOException) {
                // 客户端提前断开就忽略这一条
            }
        }
    }

    private fun handle(socket: Socket) {
        val reader = socket.getInputStream().bufferedReader(Charsets.ISO_8859_1)
        val requestLine = reader.readLine() ?: return
        val parts = requestLine.split(' ')
        if (parts.size < 2 || parts[0] != "GET") {
            writeResponse(socket.getOutputStream(), 405, "Method Not Allowed", null, ByteArray(0))
            return
        }
        val path = parts[1]
        var ifNoneMatch: String? = null
        while (true) {
            val line = reader.readLine() ?: break
            if (line.isEmpty()) break
            val colon = line.indexOf(':')
            if (colon > 0) {
                val name = line.substring(0, colon).trim()
                if (name.equals("If-None-Match", ignoreCase = true)) {
                    ifNoneMatch = line.substring(colon + 1).trim()
                }
            }
        }
        requestLog.add(path + "|" + (ifNoneMatch ?: "-"))
        val route = routes[path]
        val output = socket.getOutputStream()
        when {
            route == null -> writeResponse(output, 404, "Not Found", null, ByteArray(0))
            route.etag != null && route.etag == ifNoneMatch ->
                writeResponse(output, 304, "Not Modified", route.etag, ByteArray(0))
            else -> writeResponse(output, route.status, "OK", route.etag, route.body)
        }
        output.flush()
    }

    private fun writeResponse(
        output: OutputStream,
        status: Int,
        reason: String,
        etag: String?,
        body: ByteArray,
    ) {
        val header = StringBuilder()
        header.append("HTTP/1.1 ").append(status).append(' ').append(reason).append("\r\n")
        header.append("Content-Type: application/octet-stream\r\n")
        if (etag != null) header.append("ETag: ").append(etag).append("\r\n")
        header.append("Content-Length: ").append(body.size).append("\r\n")
        header.append("Connection: close\r\n\r\n")
        output.write(header.toString().toByteArray(Charsets.ISO_8859_1))
        if (body.isNotEmpty()) output.write(body)
    }

    /** 发布一个完整包：manifest + 可选签名 + 全部数据文件。 */
    fun serve(pack: Pack, channel: String = "stable", etag: String? = null) {
        routes.clear()
        routes["/" + channel + "/manifest.json"] = Route(200, pack.manifestBytes, etag)
        pack.signatureBytes?.let { routes["/" + channel + "/manifest.sig"] = Route(200, it, null) }
        pack.files.forEach { (path, bytes) -> routes["/" + channel + "/" + path] = Route(200, bytes, null) }
    }

    /** 只发布 manifest（坏 JSON、schema 过高这类用例）。 */
    fun serveRawManifest(bytes: ByteArray, channel: String = "stable", etag: String? = null) {
        routes.clear()
        routes["/" + channel + "/manifest.json"] = Route(200, bytes, etag)
    }

    fun serveFile(path: String, bytes: ByteArray, channel: String = "stable") {
        routes["/" + channel + "/" + path] = Route(200, bytes, null)
    }

    fun remove(path: String, channel: String = "stable") {
        routes.remove("/" + channel + "/" + path)
    }

    /** 形如 /stable/manifest.json|if-none-match="-。 */
    fun requests(): List<String> = synchronized(requestLog) { requestLog.toList() }

    fun clearRequests() {
        requestLog.clear()
    }

    /** 只看数据文件请求（排除 manifest / manifest.sig），用于增量断言。 */
    fun dataRequests(): List<String> = requests()
        .map { it.substringBefore("|") }
        .filterNot { it.endsWith("/manifest.json") || it.endsWith("/manifest.sig") }

    override fun close() {
        try {
            serverSocket.close()
        } catch (ignored: IOException) {
            // 已经关了
        }
        routes.clear()
        try {
            worker.join(1000)
        } catch (ignored: InterruptedException) {
            Thread.currentThread().interrupt()
        }
    }
}

/** 从当前工作目录向上找仓库里的相对路径（Gradle 的 test workingDir 是 android/app）。 */
fun repoFile(relative: String): File {
    var current: File? = File(".").absoluteFile
    while (current != null) {
        val candidate = File(current, relative)
        if (candidate.isFile) return candidate
        current = current.parentFile
    }
    return File(relative).absoluteFile
}

fun repoDirectory(relative: String): File {
    var current: File? = File(".").absoluteFile
    while (current != null) {
        val candidate = File(current, relative)
        if (candidate.isDirectory) return candidate
        current = current.parentFile
    }
    return File(relative).absoluteFile
}
