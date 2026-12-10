package com.scope.scanner.proxy

import java.io.DataInputStream
import java.io.IOException
import java.io.InputStream
import java.io.OutputStream
import java.net.InetAddress
import java.net.ServerSocket
import java.net.Socket
import java.util.Collections

/**
 * 测试用最小 SOCKS5 代理（RFC 1928 + RFC 1929），只支持 CONNECT：
 *
 * - 握手：客户端 `05 NMETHODS METHODS...` → 服务端 `05 METHOD`；
 *   no-auth 模式选 0x00；配置了 [requiredCredentials] 时选 0x02，然后按 RFC1929 读用户名/密码；
 * - 请求：`05 01 00 ATYP ADDR PORT` → `05 00 00 01 0.0.0.0 0`，随后在客户端与目标之间双向转发；
 * - 记录每次会话（协商方法、凭据、是否认证通过、CONNECT 目标），供测试断言「确实经过代理」。
 *
 * 不做 BIND/UDP ASSOCIATE，也不做域名解析（ATYP=3 时直接按域名建连）。
 */
class LocalSocks5Proxy(
    private val requiredCredentials: Pair<String, String>? = null,
) : AutoCloseable {

    data class Session(
        val offeredMethods: List<Int>,
        val selectedMethod: Int,
        val username: String?,
        val password: String?,
        val authenticated: Boolean?,
        val connectTarget: String?,
        val connectAtyp: Int?,
    )

    private val serverSocket = ServerSocket(0, 64, InetAddress.getByName("127.0.0.1"))

    private val sessions: MutableList<Session> = Collections.synchronizedList(mutableListOf())

    private val worker = Thread({ acceptLoop() }, "test-socks5-proxy").apply { isDaemon = true }

    val port: Int get() = serverSocket.localPort

    val host: String get() = "127.0.0.1"

    fun start() {
        worker.start()
    }

    fun recorded(): List<Session> = synchronized(sessions) { sessions.toList() }

    private fun acceptLoop() {
        while (!serverSocket.isClosed) {
            val client = try {
                serverSocket.accept()
            } catch (error: IOException) {
                return
            }
            Thread({ handle(client) }, "test-socks5-conn").apply { isDaemon = true }.start()
        }
    }

    private fun handle(client: Socket) {
        try {
            client.use { socket ->
                val input = DataInputStream(socket.getInputStream())
                val output = socket.getOutputStream()
                if (input.readUnsignedByte() != VERSION) return
                val methodCount = input.readUnsignedByte()
                val offered = IntArray(methodCount) { input.readUnsignedByte() }.toList()

                var username: String? = null
                var password: String? = null
                var authenticated: Boolean? = null
                val required = requiredCredentials
                if (required != null) {
                    if (!offered.contains(METHOD_USERNAME_PASSWORD)) {
                        output.write(bytes(VERSION, METHOD_NONE_ACCEPTABLE))
                        output.flush()
                        record(offered, METHOD_NONE_ACCEPTABLE, null, null, null, null, null)
                        return
                    }
                    output.write(bytes(VERSION, METHOD_USERNAME_PASSWORD))
                    output.flush()
                    val authVersion = input.readUnsignedByte()
                    if (authVersion != 1) return
                    val userLength = input.readUnsignedByte()
                    val userBytes = ByteArray(userLength)
                    input.readFully(userBytes)
                    val passLength = input.readUnsignedByte()
                    val passBytes = ByteArray(passLength)
                    input.readFully(passBytes)
                    username = String(userBytes, Charsets.UTF_8)
                    password = String(passBytes, Charsets.UTF_8)
                    authenticated = username == required.first && password == required.second
                    output.write(bytes(1, if (authenticated) 0 else 1))
                    output.flush()
                    if (!authenticated) {
                        record(offered, METHOD_USERNAME_PASSWORD, username, password, false, null, null)
                        return
                    }
                } else {
                    if (!offered.contains(METHOD_NO_AUTH)) {
                        output.write(bytes(VERSION, METHOD_NONE_ACCEPTABLE))
                        output.flush()
                        record(offered, METHOD_NONE_ACCEPTABLE, null, null, null, null, null)
                        return
                    }
                    output.write(bytes(VERSION, METHOD_NO_AUTH))
                    output.flush()
                }

                val version = input.readUnsignedByte()
                val command = input.readUnsignedByte()
                input.readUnsignedByte() // RSV
                val atyp = input.readUnsignedByte()
                if (version != VERSION || command != COMMAND_CONNECT) {
                    output.write(bytes(VERSION, REPLY_COMMAND_NOT_SUPPORTED, 0, 1, 0, 0, 0, 0, 0, 0))
                    output.flush()
                    record(offered, selectedMethod(required), username, password, authenticated, null, atyp)
                    return
                }
                val targetHost = when (atyp) {
                    ATYP_IPV4 -> {
                        val bytes = ByteArray(4)
                        input.readFully(bytes)
                        InetAddress.getByAddress(bytes).hostAddress
                    }
                    ATYP_DOMAIN -> {
                        val length = input.readUnsignedByte()
                        val bytes = ByteArray(length)
                        input.readFully(bytes)
                        String(bytes, Charsets.UTF_8)
                    }
                    ATYP_IPV6 -> {
                        val bytes = ByteArray(16)
                        input.readFully(bytes)
                        InetAddress.getByAddress(bytes).hostAddress
                    }
                    else -> {
                        output.write(bytes(VERSION, REPLY_ATYP_NOT_SUPPORTED, 0, 1, 0, 0, 0, 0, 0, 0))
                        output.flush()
                        record(offered, selectedMethod(required), username, password, authenticated, null, atyp)
                        return
                    }
                }
                val targetPort = (input.readUnsignedByte() shl 8) or input.readUnsignedByte()
                val target = targetHost + ":" + targetPort
                val upstream = try {
                    Socket(targetHost, targetPort)
                } catch (error: IOException) {
                    output.write(bytes(VERSION, REPLY_HOST_UNREACHABLE, 0, 1, 0, 0, 0, 0, 0, 0))
                    output.flush()
                    record(offered, selectedMethod(required), username, password, authenticated, null, atyp)
                    return
                }
                output.write(bytes(VERSION, REPLY_SUCCESS, 0, ATYP_IPV4, 0, 0, 0, 0, 0, 0))
                output.flush()
                record(offered, selectedMethod(required), username, password, authenticated, target, atyp)

                val toUpstream = Thread({ copy(socket.getInputStream(), upstream.getOutputStream()) }, "socks-c2u")
                    .apply { isDaemon = true }
                toUpstream.start()
                copy(upstream.getInputStream(), socket.getOutputStream())
                upstream.close()
                toUpstream.join(1_000)
            }
        } catch (error: IOException) {
            // 客户端提前断开：结束这条会话
        }
    }

    private fun selectedMethod(required: Pair<String, String>?): Int =
        if (required == null) METHOD_NO_AUTH else METHOD_USERNAME_PASSWORD

    private fun bytes(vararg values: Int): ByteArray = ByteArray(values.size) { values[it].toByte() }

    private fun record(
        offered: List<Int>,
        selected: Int,
        username: String?,
        password: String?,
        authenticated: Boolean?,
        target: String?,
        atyp: Int?,
    ) {
        sessions.add(Session(offered, selected, username, password, authenticated, target, atyp))
    }

    private fun copy(input: InputStream, output: OutputStream) {
        try {
            val buffer = ByteArray(8 * 1024)
            while (true) {
                val read = input.read(buffer)
                if (read < 0) break
                output.write(buffer, 0, read)
                output.flush()
            }
        } catch (error: IOException) {
            // 对端关闭
        } finally {
            try {
                output.close()
            } catch (ignored: IOException) {
                // ignore
            }
        }
    }

    override fun close() {
        try {
            serverSocket.close()
        } catch (ignored: IOException) {
            // 已经关了
        }
        try {
            worker.join(1_000)
        } catch (ignored: InterruptedException) {
            Thread.currentThread().interrupt()
        }
    }

    private companion object {
        const val VERSION = 5
        const val METHOD_NO_AUTH = 0
        const val METHOD_USERNAME_PASSWORD = 2
        const val METHOD_NONE_ACCEPTABLE = 0xFF
        const val COMMAND_CONNECT = 1
        const val ATYP_IPV4 = 1
        const val ATYP_DOMAIN = 3
        const val ATYP_IPV6 = 4
        const val REPLY_SUCCESS = 0
        const val REPLY_HOST_UNREACHABLE = 4
        const val REPLY_COMMAND_NOT_SUPPORTED = 7
        const val REPLY_ATYP_NOT_SUPPORTED = 8
    }
}
