# 代理（规格更新通道 + 设置模型）

> 计划书 [§6.7 代理](../../docs/plans/2026-11-30-scope-android-scanner-plan.md) 的 APK 落地（t26）。
> 代码：`android/app/src/main/java/com/scope/scanner/proxy/`；用例：`android/app/src/test/java/com/scope/scanner/proxy/`。

## 1. 作用域

| 通道 | 是否走代理 | 实现 |
|---|---|---|
| 规格更新（manifest / 分片 / 签名） | ✅ 全版本 | `HttpUrlTransport(proxyConfig = { ... })` → `java.net.Proxy` + `Authenticator` |
| 内置 WebView | ✅ Android 10+ | 由 t28/t16 的 `WebViewProxy` / ProxyController 应用（本包只提供模型与校验） |
| 系统浏览器 / 微信 Intent | ❌ | 外部应用，本 App 无法控制 |
| 相机 / 解码 / 本地存储 | — | 无网络 |

**代理只改出口，不改 TLS**：URL 仍是 `https`，证书校验照旧；`SpecUrlPolicy` 仍然强制 https（loopback 例外），
代理在地址策略之后才生效（公网 http 在连代理之前就被拒）。

## 2. 两套模型与边界

| 模型 | 位置 | 用途 |
|---|---|---|
| `ProxySettings`（设置页模型） | `data/ProxySettings.kt`（t28） | DataStore 持久化、设置页草稿/校验/文案 |
| `ProxyConfig`（运行时模型） | `proxy/ProxyConfig.kt`（t26） | 传输层/WebView 应用：`javaProxy`、`Authenticator`、`endpoint()` |

两者在边界用 `ProxySettingsBridge.kt` 的 `toProxyConfig()` / `toProxySettings()` 转换一次，
禁止在传输层或 UI 各自解析 host/port。

### ProxyConfig 校验（`validate()`）

- 关闭模式恒通过（host/port 可保留上次输入）；
- host 非空、不含空白/斜杠/反斜杠/内嵌账号；IPv6 必须带方括号；
- port 1–65535；
- 用户名/密码必须成对（只填密码 → `proxy.credentials_incomplete`）；
- `fromInput()`：HTTP 接受 `host:port` / `http://host:port`；SOCKS5 接受 `socks5://host:port`，
  **收到 http(s):// 前缀直接报 `proxy.scheme_not_allowed`**；
- `endpoint()` 只输出 `scheme://host:port`；`toString()` 对用户名/密码打码。

## 3. 存储（密码不落明文）

| 数据 | 位置 |
|---|---|
| mode / host / port / username / wifiOnly | DataStore Preferences（`proxy` 文件 / `SettingsStore` 的 proxy 键） |
| password | `ProxyCredentialVault` → `EncryptedProxyCredentialVault`（EncryptedSharedPreferences + Android Keystore，AES256-GCM） |

- DataStore **没有 password 键**；`proxyPassword` 只是历史明文键，写入时顺手删除（`SettingsStore.writeSettings`）。
- Keystore 不可用时退回 `SessionProxyCredentialVault`（仅内存、会话级），绝不降级成明文落盘。
- `ProxyStore`（t28 设置页使用）：`config: Flow<ProxyConfig>` / `save(config)`，密码交给 vault。

## 4. 传输层接线

```kotlin
val transport = HttpUrlTransport(
    connectTimeoutMs = 10_000,
    readTimeoutMs = 30_000,
    proxyConfig = { currentProxyConfig }, // 每次请求读取；null/关闭/非法 = 直连
)
```

- `ProxySupport.javaProxy(config)`：HTTP → `Proxy.Type.HTTP`，SOCKS5 → `Proxy.Type.SOCKS`；
- `ProxySupport.apply(config)`：幂等安装进程级 `Authenticator`，只回答 `RequestorType.PROXY` 的质询；
  关闭/非法配置时清除，避免凭据留在进程里；
- `ProxySupport.proxySelector(config)`：自建 `ProxySelector`（Android 没有 `ProxySelector.of`）；
- 关闭代理时 `proxyConfig = { null }`：不设置 Proxy、不进代理分支，行为与引入代理前完全一致；
- `ScopeGraph` 用 `AtomicReference` 订阅设置流，把 `ProxySettings` 转成 `ProxyConfig` 提供给它。

## 5. 测试连接（ProxyTester）

```kotlin
val tester = ProxyTester(transportFactory = { config -> HttpUrlTransport(proxyConfig = { config }) })
val result = tester.test(config, probeUrl)   // 经代理真实请求 manifest
```

`ProxyTestResult(success, code, elapsedMs, httpStatus, message)`：

| code | 含义 |
|---|---|
| `proxy.ok` | 2xx/3xx/404 = 代理链路可达 |
| `proxy.disabled` | 关闭模式，不发起网络 |
| `proxy.invalid_config` | 配置校验失败，不发起网络 |
| `proxy.auth_required` | 代理返回 407（缺凭据/凭据错误） |
| `proxy.connect_failed` | 连不上代理（拒绝/域名解析失败/无路由） |
| `proxy.tls_failed` | TLS 握手失败 |
| `proxy.timeout` | 连接/读取超时 |
| `proxy.http_error` | 代理可达但响应异常 |
| `proxy.network_error` | 其他网络错误 |

`message` 只含 `scheme://host:port` 与结果码描述：**不含完整 URL、用户名、密码**。

## 6. 边界（不在本任务范围）

- `wifiOnly` 只是配置位；真正的「切移动网络暂停代理」由 UI/网络监听在应用层执行，传输层不重复判断。
- WebView 代理需要 Android 10（API 29）+ WebView 78，且 **ProxyController 不支持代理认证**；
  API 26–28 与带认证代理的限制必须由设置页文案明示（t28）。
- 不做 VpnService / tun2socks 全局转发，也不做「每任务多代理」（桌面端与后续版本范围）。


## 7. 设置页（t28 已落地）

设置 →「代理」组（`ui/screens/SettingsScreen.kt` 的 `ProxyGroup`）：

| 字段 / 动作 | 行为 |
|---|---|
| 模式（关闭 / HTTP / SOCKS5） | 关闭 = 直连；切到 HTTP/SOCKS5 才显示其余字段 |
| 主机 / 端口 | 端口逐字符输入；错误就地显示在字段下方，文案直接取 `ProxyConfigError.message`（不在 UI 重写） |
| 用户名 / 密码 | 可选；密码用 `PasswordVisualTransformation` 遮罩，状态区与测试结果都不含凭据 |
| 仅 Wi-Fi | 配置位（「切移动网络暂停」由后续网络监听实现，传输层不重复判断） |
| 测试连接 | 经代理请求一次探针地址（`ProxyTester` + 规格 manifest URL）：检测中 / 连接成功·耗时 / 失败·稳定码（`proxy.*`），文本已脱敏 |
| 保存 | 校验通过才写；密码由 `SettingsStore` 交给 `ProxyCredentialVault`（DataStore 里没有 password 键） |
| 当前生效状态 | 关闭 = 「直连：未使用代理」；开启 = 最近一次 `WebViewProxy` 的 `ProxyStatus.message()`（API<29 / 认证代理 / 失败原因全部来自 t27 文案），并提示「已打开的页面需要重新加载」 |

数据流：`ScopeRoot` 在 `settings.proxy` 变化（含冷启动）时调 `ScopeViewModel.applyProxy` →
`ScopeProxyPort.apply`（Android 实现 `AndroidProxyPort` 包 `WebViewProxy`，切 IO）→ 结论进
`ScopeUiState.proxyStatus`；「测试连接」走 `ScopeProxyPort.test` → `ScopeUiState.proxyTest`。

边界：`ScopeProxyPort`（`ui/state/ScopePorts.kt`）是 UI 与 t26/t27 的唯一接缝；
设置页不 import `ProxyController`，也不复制任何校验/限制文案。
## 8. 测试

```bash
source android/toolchain.env.sh && cd android && ./gradlew :app:testDebugUnitTest
```

| 用例类 | 覆盖 |
|---|---|
| `ProxyConfigTest` | 默认值、host/port/凭据校验、SOCKS5 拒绝 http scheme、端点解析、toString/endpoint 打码、与 ProxySettings 双向转换 |
| `ProxySupportTest` | java.net.Proxy 类型/地址、ProxySelector、Authenticator 只答 PROXY、全局安装/清除、**真实请求经代理命中** |
| `ProxyStoreTest` | DataStore 只存非敏感字段、密码只进 vault、开关切换、跨实例持久化、未知模式回落 |
| `ProxyTesterTest` | 关闭/非法配置不联网、经代理成功+耗时、407→auth_required、代理断连→connect_failed、文案脱敏 |
| `ProxyRoutingTest` | 关闭代理=直连；HTTP 请求经代理（absolute-form）；https 先发 CONNECT（代理侧命中）；407 后带认证重试成功；公网 http 在连代理前被拒 |
| `ProxySettingsPersistenceTest` | SettingsStore 写入代理密码只进 vault、DataStore 无 password 键、历史明文键被清理 |
| `SettingsProxyScreenTest`（11，Robolectric） | 关闭=直连且隐藏字段、保存 HTTP/SOCKS5 草稿、端口缺失就地报错且禁用保存、切到关闭后保存为直连、测试按钮传当前草稿、检测中/成功+耗时/失败+稳定码、API<29 与认证代理的限制文案、密码遮罩且不以明文文本出现 |
| `ProxyDraftTest`（7） | 表单草稿 → `ProxyConfig.validate()` 的字段映射（主机/端口/凭据）、合法草稿转 `ProxySettings` 往返、无效草稿不可保存 |

本机 HTTP 代理（`LocalHttpProxy`）与 SOCKS5 代理（`LocalSocks5Proxy`，RFC1928/RFC1929）都是测试替身，
记录 CONNECT/absolute-form/认证结果，不依赖外网。

SOCKS5 覆盖（t30）：

- no-auth：真实 `05 NMETHODS` → `05 00` 握手 + CONNECT，`HttpUrlTransport` 经代理拿到本地目标 200；
- RFC1929：服务端选 0x02，客户端发送从 `ProxyCredentialVault` 取出的用户名/密码，认证通过后 CONNECT；
- 错误密码：服务端回 `01 01`，传输层抛 `spec.network`，代理侧记录认证失败且未发 CONNECT、目标未被访问；
- `ProxyTester` 经 SOCKS5 测试连接返回 `proxy.ok`。

> 兼容性备注：JDK 的 SOCKS5 质询调用 `Authenticator.requestPasswordAuthentication(..., protocol="SOCKS5")`，
> `requestorType` 是 SERVER。`ProxyAuthenticator` 因此对「PROXY 类型」或「protocol 以 socks 开头」作答；
> 其他服务器质询仍返回 null，代理密码不会泄漏给目标服务器。
