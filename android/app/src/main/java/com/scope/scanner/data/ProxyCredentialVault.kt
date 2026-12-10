@file:Suppress("DEPRECATION") // EncryptedSharedPreferences 在 1.1.0 被标记 deprecated，但仍是 Keystore 包装的最小实现

package com.scope.scanner.data

import android.content.Context
import android.content.SharedPreferences
import androidx.security.crypto.EncryptedSharedPreferences
import androidx.security.crypto.MasterKey

/**
 * 代理密码的存取抽象（计划书 §6.7「DataStore 只存加密后的密文」）。
 *
 * 非敏感字段（mode/host/port/username/wifiOnly）走 DataStore；
 * 密码只经过这里：生产实现用 Keystore 包装的 EncryptedSharedPreferences，
 * 单测注入内存实现即可验证「DataStore 里没有明文密码」。
 */
interface ProxyCredentialVault {
    fun read(): String?

    fun store(password: String?)

    fun clear()
}

/** Keystore 不可用时的退路：只在内存里保存（会话级），绝不降级成明文落盘。 */
class SessionProxyCredentialVault : ProxyCredentialVault {

    private var password: String? = null

    override fun read(): String? = password

    override fun store(password: String?) {
        this.password = password?.takeIf { it.isNotEmpty() }
    }

    override fun clear() {
        password = null
    }
}

/** EncryptedSharedPreferences（AES256-GCM，MasterKey 走 Android Keystore）实现。 */
class EncryptedProxyCredentialVault private constructor(
    private val preferences: SharedPreferences,
) : ProxyCredentialVault {

    override fun read(): String? = preferences.getString(KEY_PASSWORD, null)

    override fun store(password: String?) {
        val editor = preferences.edit()
        if (password.isNullOrEmpty()) editor.remove(KEY_PASSWORD) else editor.putString(KEY_PASSWORD, password)
        editor.apply()
    }

    override fun clear() = store(null)

    companion object {
        private const val FILE_NAME = "proxy_credentials"
        private const val KEY_PASSWORD = "password"

        /** 应用入口；Keystore/加密初始化失败时退回 [SessionProxyCredentialVault]（不落盘）。 */
        fun create(context: Context): ProxyCredentialVault = try {
            val masterKey = MasterKey.Builder(context)
                .setKeyScheme(MasterKey.KeyScheme.AES256_GCM)
                .build()
            val preferences = EncryptedSharedPreferences.create(
                context,
                FILE_NAME,
                masterKey,
                EncryptedSharedPreferences.PrefKeyEncryptionScheme.AES256_SIV,
                EncryptedSharedPreferences.PrefValueEncryptionScheme.AES256_GCM,
            )
            EncryptedProxyCredentialVault(preferences)
        } catch (error: Exception) {
            SessionProxyCredentialVault()
        }
    }
}
