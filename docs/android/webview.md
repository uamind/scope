# 内置 WebView：时序、指纹注入与协议白名单（t16）

本文件说明 `com.scope.scanner.browser` 这一层怎么用、为什么这么切，以及哪些行为被测试钉死。
设计依据是计划书 §6.1（WebView 配置）、§6.2（注入清单）、§6.3（时序陷阱）、§6.5（协议白名单）。

| 文件 | 职责 | 依赖 Android？ |
|---|---|---|
| `browser/UrlPolicy.kt` | 协议分流：内置打开 / 二次确认外跳 / 只展示 | 否（纯 Kotlin，可 JVM 单测） |
| `browser/Fingerprint.kt` | 指纹数据模型 + 从机型规范推导 | 否 |
| `browser/FingerprintScript.kt` | 生成 document-start 注入脚本 | 否 |
| `browser/WebViewConfig.kt` | 安全开关数据 + 违规自检 | 否 |
| `browser/WebViewHost.kt` | 编排层：固定时序 + 导航拦截（`WebViewPort` 抽象） | 否 |
| `browser/AndroidWebViewPort.kt` | `WebViewPort` 的真实实现（WebSettings / CookieManager / WebViewClient） | 是 |
| `browser/ScopeWebView.kt` | Compose 容器（`AndroidView`），t17 直接摆进页面 | 是 |

分层的目的只有一个：**时序与白名单必须能在 JVM 单测里断言**，不用 Robolectric、不用真机。

## 1. 时序契约（§6.3）

`WebViewHost.open(page)` 的调用顺序是写死的，改顺序就是 bug：

```text
1. port.applyConfig(config)        // 安全开关先落地，加载后不再改
2. port.setUserAgent(ua)           // §6.3-1：UA 必须先于任何 load（含 about:blank）
3. 注入：
   ├─ 支持 DOCUMENT_START_SCRIPT → port.setDocumentStartScript(js)
   └─ 不支持 → port.evaluateOnPageStarted(js) + 日志「降级」
4. port.loadUrl(url)               // 前三步全部完成后才允许开始加载
```

- `reloadWith(page)` 同理：`applyConfig → setUserAgent → 注入 → reload()`，**不重新 loadUrl**，
  换机型/换壳只重算 UA 与脚本、保留页面状态。
- 非 http(s) 的 URL 在 `open` 入口就被 `require` 拒绝——它根本不该走到 WebView。
- 配置有安全违规（[WebViewConfig.violations]）时 `open` 直接抛错，不静默降级。

时序由 `WebViewHostTimingTest` 用「记录型 `WebViewPort`」断言（调用序列 + 「UA 索引 < loadUrl 索引」），
注释与测试同源；`BrowserSourceGuardTest` 还会检查注释没有被删。

## 2. 注入清单（§6.2）

`FingerprintScript.build(fingerprint)` 生成一段 IIFE，规矩是：**只覆写 getter、每块单独 try/catch、
确定性、幂等**（脚本头用不可枚举的 `__scopeFp` 标记，重复注入直接返回）。

| 注入项 | 来源 | 缺数据时 |
|---|---|---|
| `navigator.userAgent` / `appVersion` | 合成 UA（与 `settings.userAgentString` 同源） | 不会缺 |
| `navigator.platform` | 固定 `Linux armv8l` | — |
| `navigator.hardwareConcurrency` | SoC 档位（缺省 8） | 用 8 |
| `navigator.deviceMemory` | 规范无内存字段 → 缺省 6 | 用 6 |
| `navigator.maxTouchPoints` | 手机 5 / 平板 10（`display.form_factor`） | 用 5 |
| `screen.width/height/availWidth/availHeight` | `display.css`，缺失时 `physical ÷ dpr` | **整块跳过**（不编） |
| `window.devicePixelRatio` | `display.css.pixel_ratio` 或 `density_dpi/160` | 跳过 |
| `Intl…timeZone` + `Date#getTimezoneOffset` | `Asia/Shanghai` / -480（可配） | 用默认 |
| WebGL `UNMASKED_VENDOR/RENDERER`、`MAX_TEXTURE_SIZE` | `webgl.*` | 跳过该字段 |
| `navigator.connection.type/effectiveType` | 网络类型映射（WIFI→wifi/4g…） | **对象不存在就不注入** |
| Canvas 噪声 | profileId 派生的固定种子，只动 1 个像素 | 种子恒有 |

> 种子数据里 24 个机型只有 11 个带 `display.physical`、1 个带 `webgl.renderer`，
> 所以「缺就跳过」不是偷懒，是**避免自己造出与真实视口矛盾的指纹**（计划书 §6.4 已说明
> `innerWidth` 与注入 `screen` 可能矛盾，这类矛盾比不伪装更容易被识别）。

## 3. 协议白名单（§6.5）

`UrlPolicy.classify(raw)` 是唯一分流入口，返回 `UrlDecision`：

| 扫码内容 | 结论 |
|---|---|
| `http(s)://…` | `OpenInternal`（内置 WebView） |
| 无 scheme 的域名（`example.com`、`localhost:8080`、`//example.com`） | `OpenInternal` + `schemeCompleted=true`（结果页提示「已补全协议」） |
| `tel:` / `sms:` / `smsto:` / `mailto:` | `OpenExternal`（DIALER / SMS / MAIL），二次确认 |
| `weixin://` | `OpenExternal(WECHAT)`，二次确认 |
| `javascript:` `vbscript:` `file:` `content:` `intent:` `data:` `blob:` `about:` `chrome:` | `ShowOnly(UNSAFE_SCHEME)`，**只展示 + 复制** |
| 纯文本 / 纯数字（条码）/ 中文 | `ShowOnly(PLAIN_TEXT)` |
| 超长（> `ScanResult.MAX_AUTO_OPEN_CHARS`） | `ShowOnly(TOO_LONG)`（危险协议优先判） |
| 空 / `https://` 这种没有 host 的 | `ShowOnly(MALFORMED)` |

WebView 侧第二层（§6.5 末段）：`AndroidWebViewPort` 的 `shouldOverrideUrlLoading` 里，
**只有 http(s) 放行**（`UrlPolicy.isWebNavigable`），其余一律 `return true` 拦下并把
`UrlPolicy.navigationDecision(url)` 的结论交给 UI（`onBlockedNavigation`）。

## 4. 安全开关（§6.1）

`WebViewConfig.Incognito`（默认，扫码即一次性会话）与 `Persistent`（保留 Cookie 的站内会话）
**安全项完全一致**，只有 Cookie/缓存不同：

| 项 | 值 |
|---|---|
| `javaScriptEnabled` / `domStorageEnabled` | true / true |
| `allowFileAccess` / `allowContentAccess` | false / false |
| `allowFileAccessFromFileURLs` / `allowUniversalAccessFromFileURLs` | false / false |
| `mixedContentMode` | `NEVER_ALLOW` |
| `setSupportMultipleWindows` | false |
| `safeBrowsingEnabled` | true |
| `mediaPlaybackRequiresUserGesture` | false |
| `addJavascriptInterface` | **从不调用**（`BrowserSourceGuardTest` 扫源码） |
| Cookie（无痕） | `setAcceptCookie(false)` + `removeAllCookies`；退出 `loadUrl("about:blank")` 后 `destroy()` |
| 缓存（无痕） | `LOAD_NO_CACHE` + 打开前 `clearCache(true)` |

## 5. 与 UI 的分工（t17）

```kotlin
// 1) 结果页按钮：先分流，再决定打开方式
when (val decision = UrlPolicy.classify(result.raw)) {
    is UrlDecision.OpenInternal -> showWebView = decision.url      // 交给 ScopeWebView
    is UrlDecision.OpenExternal -> confirmExternal(decision)       // 二次确认后 startActivity
    is UrlDecision.ShowOnly -> showTextAndCopy(decision.reason)    // 只展示 + 复制
}

// 2) 打开：UA 与指纹来自设置 + 快照（t11 UaCatalog / t15 选择）
val page = WebViewHost.Page(
    url = decision.url,
    userAgent = ua,
    fingerprint = Fingerprint.fromModel(model, ua, settings.netType, settings.profileId!!),
    config = WebViewConfig.forIncognito(settings.incognito),
)
ScopeWebView(page = page, modifier = Modifier.fillMaxSize(), onBlockedNavigation = { /* 提示 */ })
```

UI 不许自己解析 URL、不许自己 `loadUrl`：分流与加载都在这层。

## 6. 测试

| 用例 | 覆盖 |
|---|---|
| `UrlPolicyTest` | §6.5 全表（http/https、补 https、tel/sms/mailto/weixin、五个危险协议、纯文本、超长、畸形）、`isWebNavigable`、`navigationDecision` |
| `WebViewHostTimingTest` | 调用顺序、UA 先于 loadUrl、document-start 先于 loadUrl、降级路径与日志、非 http 拒绝、坏配置拒绝、`reloadWith` 不 loadUrl、导航拦截 |
| `FingerprintScriptTest` | 脚本形态（IIFE/配平）、getter 覆写、时区配套、WebGL 参数号、缺数据跳过、确定性、幂等、转义（引号 / `</script>` / 换行）、`fromModel` 推导与降级 |
| `WebViewConfigTest` | §6.1 每一项的默认值 + 放松一项就要报违规 |
| `BrowserSourceGuardTest` | 源码里没有 `addJavascriptInterface` / 没有开文件访问 / 混合内容映射 / Cookie 由配置驱动 / 时序注释仍在 |

运行：`cd android && ./gradlew :app:testDebugUnitTest --tests 'com.scope.scanner.browser.*'`

## 7. 已知边界（不假装做了）

与计划书 §6.4 一致：UA-CH 请求头（`Sec-CH-UA-*`）、WebView 内核版本、TLS 指纹、字体枚举、
真实视口与注入 `screen` 的差值、电池/传感器 API —— **都不处理**。Service Worker 注册的请求
不继承页面 UA（内核行为，§6.3-3）。这些写进设置页「关于 → 伪装边界」，不靠文档糊。

### 8. 仪器测试与评审项修复（R3 / R5）

### 8.1 `WebViewUaInstrumentedTest`（R3）—— 源码完成、**待真机执行**

`app/src/androidTest/java/com/scope/scanner/browser/WebViewUaInstrumentedTest.kt`，3 条用例：

| 用例 | 断言 |
|---|---|
| `userAgentIsSetBeforeLoadAndPageReportsComposedValue` | 加载前 `settings.userAgentString` 已是合成 UA；加载后页面 `navigator.userAgent` 与预设**逐字节相等**、`appVersion` = UA 去掉 `Mozilla/`、`screen.width/height`、`devicePixelRatio` 都是注入值 |
| `fingerprintedGlAndTimeZoneReachThePage` | `Intl` 时区 + `getTimezoneOffset` 配套；WebGL `UNMASKED_VENDOR/RENDERER_WEBGL` 是注入值（设备没有该扩展时 `assume` 跳过，不伪造） |
| `pageWithoutFingerprintStillGetsComposedUserAgentOnly` | 只传 UA 不传指纹时，页面不该出现注入的 screen（缺数据不编造） |

设备要求：Android 8.0+（minSdk 26）、System WebView 内核 ≥ 74（`DOCUMENT_START_SCRIPT`，不满足时
`assumeTrue` 跳过）；**不需要网络**——本地页面由 `shouldInterceptRequest` 直接返回。

```bash
cd android
./gradlew :app:assembleDebugAndroidTest     # CI 里跑这条：能编译即达标（无设备）
# 真机 / 模拟器：
./gradlew :app:connectedDebugAndroidTest \
  -Pandroid.testInstrumentationRunnerArguments.class=com.scope.scanner.browser.WebViewUaInstrumentedTest
```

> 现状（t23）：**源码完成、待真机执行**。CI 只保证 `assembleDebugAndroidTest` 通过；
> 计划书 `10.3 的真机矩阵（Redmi Note 11 / Samsung S23 / API 26 模拟器）尚未跑，G5 在签收前
> 仍需一次真机证据。

### 8.2 拦截日志脱敏（R5）

被拦下的导航一律走 `UrlRedaction.forLog(url)`：只写 `scheme://host[:port]`（http(s)）或
`scheme:`（`javascript:/data:/intent:/tel:` 只留协议名），且**不写 `UrlDecision.toString()`**
（它带 `raw` 原文），改写成 `UrlRedaction.decisionKind(decision)` → `show_only:UNSAFE_SCHEME` /
`open_external:DIALER` 这种类型串。对应 `UrlRedactionTest`（7 条）与
`WebViewHostTimingTest.blocked navigation log is redacted`。

仪器测试需要模拟器或真机，按计划书 `10.3 的手工矩阵跑，不在 JVM CI 里。

## 9. WebView 代理接线（`6.7 / t27）

领域模型是 `com.scope.scanner.proxy.ProxyConfig`（t26：设置页、DataStore、规格更新通道共用），
本层只负责把它落到 androidx.webkit 的 `ProxyController` 上：

| 文件 | 作用 |
|---|---|
| `browser/WebViewProxy.kt` | 门槛判定 + 状态映射（纯 Kotlin，可 JVM 单测） |
| `browser/ProxyControllerProxyGateway.kt` | `ProxyController.setProxyOverride / clearProxyOverride` 的真实调用 + `AndroidWebViewProxy` 生产入口 |

### 9.1 门槛与状态

| 平台 / 配置 | 状态 | 是否调用 ProxyController |
|---|---|---|
| API 26–28（任何配置） | `Unsupported`，文案「不支持给 WebView 设置代理（需要 Android 10+）…请改用系统代理或升级系统」 | **否** |
| API 29+ 但 System WebView 缺 `PROXY_OVERRIDE` | `Unsupported(featureMissing=true)`，文案提示升级 WebView 78+ | **否** |
| 配置校验失败（`ProxyConfig.validate`） | `Invalid(reason)` | 否 |
| 带用户名/密码 | `AuthUnsupported`：ProxyController 不支持 407 认证，只对规格更新通道可用 | **否** |
| `mode = OFF` 或传 null | `Cleared` → `clearProxyOverride` | 是 |
| 开启（HTTP / SOCKS5） | `Applied(endpoint)` → `setProxyOverride([ProxyConfig.Builder().addProxyRule(endpoint)])` | 是 |
| gateway 抛错 / 超时（默认 5s） | `Failed(message)` | 是（失败） |

规则字符串来自 `ProxyConfig.endpoint()`：`http://host:port` / `socks5://host:port`，与设置页、
规格更新通道是**同一份配置**，不会出现两套地址。

### 9.2 时序与生效范围

- 代理是**进程级**：配好之后新开的 WebView 立即走新出口；**已打开的页面需要重新加载**
  （`WebViewProxy.reloadHint(status)` 返回提示文案，UI 直接展示）。
- 与 `WebViewHost.open` 的 `applyConfig → setUserAgent → 注入 → loadUrl` 时序**互不干扰**：
  代理应在打开页面前配好（`WebViewProxyTest.proxy configuration does not disturb the webview open order`
  把这条钉住了）。
- 线程：`ProxyControllerProxyGateway` 会阻塞等内核回调，**必须在 IO/后台线程调用**；
  `AndroidWebViewProxy.supportsProxyOverride(apiLevel)` 用短路求值，API < 29 时不探测内核能力。

```kotlin
// t17 接线（示意）：设置页保存后先落代理，再打开页面
val proxy = AndroidWebViewProxy.create()                  // apiLevel / feature 取自真实平台
withContext(Dispatchers.IO) { proxy.configure(config) }   // 阻塞调用，别放主线程
proxy.lastStatus?.let { status ->
    banner = status.message()                             // 26–28 这里一定是「系统代理/升级系统」
    if (status.requiresReload()) hint = WebViewProxy.reloadHint(status)
}
```

### 9.3 测试

| 用例 | 覆盖 |
|---|---|
| `WebViewProxyTest`（13） | API 26/27/28 不碰 gateway、老内核缺 feature、API 29/30/34 生效、SOCKS5 规则、`mode=OFF`/null 清理、认证拒绝、配置非法、失败映射、lastStatus、reloadHint、不破坏 WebViewHost 时序 |
| `WebViewProxyRobolectricTest`（3） | 真实 `Build.VERSION.SDK_INT`（26 / 28 / 33）走 `AndroidWebViewProxy.create`，确认 26–28 不调用、33 生效并清理 |
