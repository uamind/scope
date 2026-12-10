package com.scope.scanner.proxy

import java.io.IOException
import java.io.OutputStream
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.net.URI
import java.util.Collections

/**
 * 测试用 HTTP 代理（支持 CONNECT 与 absolute-form GET），用来断言请求确实经过代理。
 *
 * - CONNECT：记录方法/目标后回 200 并关闭（调用方用一次 TLS 失败证明「走的是代理」）；
 * - 普通 GET：记录后转发到目标 origin，把响应原样回给客户端；
 * - [requiredAuthorization] 非空时，缺少/错误的 Proxy-Authorization 一律 407。
 */
class LocalHttpProxy(private val requiredAuthorization: String? = null) : AutoCloseable {

    data class Hit(val method: String, val target: String, val authorization: String?)

    private val serverSocket = ServerSocket(0, 64, InetAddress.getByName("127.0.0.1"))

    private val hits: MutableList<Hit> = Collections.synchronizedList(mutableListOf())

    private val worker = Thread({ loop() }, "test-http-proxy").apply { isDaemon = true }

    val port: Int get() = serverSocket.localPort

    val host: String get() = "127.0.0.1"

    fun start() {
        worker.start()
    }

    fun recorded(): List<Hit> = synchronized(hits) { hits.toList() }

    fun clear() {
        hits.clear()
    }

    private fun loop() {
        while (!serverSocket.isClosed) {
            val client = try {
                serverSocket.accept()
            } catch (error: IOException) {
                return
            }
            try {
                client.use { handle(it) }
            } catch (error: IOException) {
                // 客户端断开就忽略
            }
        }
    }

    private fun handle(client: Socket) {
        val reader = client.getInputStream().bufferedReader(Charsets.ISO_8859_1)
        val requestLine = reader.readLine() ?: return
        val parts = requestLine.split(' ')
        if (parts.size < 3) return
        val method = parts[0]
        val target = parts[1]
        var authorization: String? = null
        while (true) {
            val line = reader.readLine() ?: break
            if (line.isEmpty()) break
            if (line.startsWith("Proxy-Authorization:", ignoreCase = true)) {
                authorization = line.substringAfter(':').trim()
            }
        }
        hits.add(Hit(method, target, authorization))
        val output = client.getOutputStream()
        if (!isAuthorized(authorization)) {
            write(output, 407, "Proxy Authentication Required", "Proxy-Authenticate: Basic realm=\"spec-test\"\r\n")
            return
        }
        if (method.equals("CONNECT", ignoreCase = true)) {
            write(output, 200, "Connection Established", "")
            return
        }
        forward(output, target)
    }

    private fun forward(output: OutputStream, absoluteTarget: String) {
        val uri = try {
            URI(absoluteTarget)
        } catch (error: Exception) {
            write(output, 400, "Bad Request", "")
            return
        }
        val hostName = uri.host
        if (hostName == null) {
            write(output, 400, "Bad Request", "")
            return
        }
        val port = if (uri.port > 0) uri.port else 80
        val path = uri.rawPath.ifEmpty { "/" } + (uri.rawQuery?.let { "?" + it } ?: "")
        Socket(hostName, port).use { upstream ->
            val request = "GET " + path + " HTTP/1.1\r\nHost: " + hostName +
                "\r\nConnection: close\r\n\r\n"
            upstream.getOutputStream().apply {
                write(request.toByteArray(Charsets.ISO_8859_1))
                flush()
            }
            upstream.getInputStream().copyTo(output)
        }
        output.flush()
    }

    private fun isAuthorized(authorization: String?): Boolean =
        requiredAuthorization == null || requiredAuthorization == authorization

    private fun write(output: OutputStream, status: Int, reason: String, extraHeaders: String) {
        val header = "HTTP/1.1 " + status + " " + reason + "\r\n" +
            "Content-Length: 0\r\n" +
            "Connection: close\r\n" +
            extraHeaders + "\r\n"
        output.write(header.toByteArray(Charsets.ISO_8859_1))
        output.flush()
    }

    override fun close() {
        try {
            serverSocket.close()
        } catch (ignored: IOException) {
            // 已经关了
        }
        try {
            worker.join(1000)
        } catch (ignored: InterruptedException) {
            Thread.currentThread().interrupt()
        }
    }
}
