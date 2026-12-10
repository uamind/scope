# 能力边界（Known Limits）

> 口径来源：[计划书](../plans/2026-11-30-scope-android-scanner-plan.md) §2.1（APK 是「一台独立的手机浏览器」，不是微信）、
> §2.3（伪装分层与已知边界）、§6.4（已知识别面）。本文把这些口径落到**当前实现**上：
> 哪一层是真的、哪一层认了、怎么自己验证、对外怎么说。
>
> 相关：[architecture.md](architecture.md)（实现位置）、[README.md](README.md) §3（隐私清单与遥测依据）。

## 0. 一句话

APK 承诺 **UA 字符串层**与**部分 JS 指纹层**可逐字节复现；视口「尽量贴近」；
**UA-CH、WebView 内核、TLS 指纹、字体列表、微信 JS-SDK 明确不做，也不假装做了**。
验收标准是「页面读到的 UA / 指纹与配置一致」，不是「通过任何平台的风控」。

## 1. 承诺分级

| 级别 | 含义 | 本项目内容 | 怎么验 |
|---|---|---|---|
| **A 承诺** | 同一配置两次打开逐字节一致，可回归 | UA 字符串（200 条 golden 对拍）、`UrlPolicy` 协议分流、WebView 安全开关、UA 先于 `loadUrl` | JVM 单测（`--tests 'com.scope.scanner.profile.*'`）+ 代码时序断言 |
| **B 尽力** | 有实现，但受内核/数据限制可能露馅 | `navigator.*` / `screen.*` / `devicePixelRatio` / 时区 / WebGL vendor-renderer / canvas 噪声 / `navigator.connection` | 本地头回显页（§4）对照表 |
| **C 认了** | 不做，写进设置页「关于 → 伪装边界」 | UA-CH 请求头、`navigator.userAgentData`、内核版本、TLS/JA3、HTTP/2 指纹、字体枚举、微信 JS-SDK、Service Worker 上下文、传感器/电池 | 本文 §3；不需要「验证能过」，需要「验证我们没吹」 |

## 2. 能力矩阵

| 层 | 能伪装 | 不能伪装 | 实现位置 | 露馅的判定方式 |
|---|---|---|---|---|
| UA 字符串 | 完全（`MicroMessenger`/`XWEB`/`MMWEBSDK`/`REV`/`WeChat/arm64` 都能写） | — | `profile/UaComposer` + `android.webkit.WebSettings.userAgentString` | 服务端读 `User-Agent`：与预设一致 ✅ |
| JS 指纹 | `navigator.userAgent/appVersion/platform/hardwareConcurrency/deviceMemory/maxTouchPoints`、`screen.*`、`devicePixelRatio`、时区、WebGL vendor/renderer/maxTextureSize、canvas 取像素 | `innerWidth/innerHeight`、`visualViewport`、CSS 媒体查询、`navigator.userAgentData`、字体列表、传感器/电池、`WebGLRenderingContext.getParameter` 之外的方法 | `browser/Fingerprint` + `browser/FingerprintScript`（document-start 注入） | JS 读 `screen.width` 与 `innerWidth` 对比 |
| 视口 | ⚠️ 只注入 `screen` 数值（**没有**做 `setInitialScale` 缩放 hack） | 布局视口由内核按真实屏宽算 | 同上 | 按 `device-width` 写的 CSS 仍按真机宽度渲染 |
| UA-CH（请求头） | ❌ | `Sec-CH-UA`、`Sec-CH-UA-Platform`、`Sec-CH-UA-Model` 等由内核生成 | — | 服务端 `print(request.headers)` 直接看 |
| UA-CH（JS） | ❌ | `navigator.userAgentData.brands/.platform/.getHighEntropyValues()` | — | 页面 JS 读 `userAgentData` |
| 内核 | ❌ | WebView 版本、TLS/JA3、HTTP/2 指纹、JS 引擎细节 | — | TLS 指纹采集 / `chrome` 能力探测 |
| 微信生态 | ❌ | `WeixinJSBridge`、`wx.config` 签名、`scanQRCode`、支付/登录授权 | —（不注入假桥） | 页面检测 `window.WeixinJSBridge` 是否存在 |
| 网络 | 部分（`navigator.connection` 若能拿到） | 出口 IP、真实网络栈、DNS | `browser/Fingerprint.connectionOf` | 服务端看源 IP / `RTCPeerConnection` 候选 |

## 3. 逐条边界

### L1 UA-CH 请求头（最高频的识别面）

- **现象**：页面 UA 是小米 14 + MicroMessenger，但服务端 `Sec-CH-UA-Model` 是 `"Pixel 8"` 或 `""`；
  `Sec-CH-UA-Platform` 可能是真实的 `"Android"` + 真实版本。
- **原因**：这些头在 **Chromium 网络层**生成，`WebSettings` 没有接口改写，JS 也管不到请求头。
- **我们的做法**：只保证 `User-Agent` 字符串正确；不注入假值，不伪造 `Sec-CH-UA-*`。
- **为什么消除不了**：要改请求头就得换内核（桌面端用真浏览器 + CDP 可以做到，APK 不行）。
- **怎么验证**：见 §4 的头回显页，`headers["sec-ch-ua-model"]` 会露。
- **对外话术**：「UA 字符串完全可控；Client Hints 请求头由系统 WebView 生成，改不了。」

### L2 UA-CH 的 JS 侧（`navigator.userAgentData`）

- **现象**：页面用 `navigator.userAgentData.brands` 读到的品牌/版本是真实 Chromium，与注入的 UA 矛盾。
- **原因**：`userAgentData` 由内核提供，我们**没有覆写**（覆写它还能被 `Object.getOwnPropertyDescriptor` 等
  检测手段抓到，且高熵值 `getHighEntropyValues()` 返回的是 Promise，伪造成本与收益不成比例）。
- **我们的做法**：不做。设置页「关于 → 伪装边界」写明。
- **怎么验证**：控制台执行 `navigator.userAgentData?.brands`。
- **注意**：这里和 L1 是两件事——L1 是 HTTP 头，L2 是 JS API，可能同时露馅。

### L3 内核版本与 TLS / HTTP2 指纹

- **现象**：UA 里写 `Chrome/1xx`，但 `navigator.userAgentData.brands` 或 TLS 指纹暴露真实 WebView 版本；
  某些站点会做 JS 能力探测（`CSS.supports`、`Intl` 行为差异）反推内核。
- **原因**：内核由设备系统的 Android System WebView（或 OEM 分支）提供，与机型规范无关。
- **我们的做法**：不改内核；不承诺「像 Chrome 1xx」。
- **怎么验证**：`adb shell dumpsys webviewupdate | head -20` 看设备真实 WebView 包与版本；
  UA 里的 `Chrome/<pool.chrome>` 只是字符串（来自版本池条目，见 [ua-composer.md](ua-composer.md)）。

### L4 真实视口与注入 `screen` 的差值

- **现象**：`screen.width` 报 1080×2400 档位，但 `innerWidth` 仍是真实 CSS 宽度；按 `device-width` 的
  媒体查询、`visualViewport.width` 全部按真机算。
- **原因**：`screen` 是 JS 可覆写的属性；布局视口由渲染引擎按真实屏幕与缩放决定。
- **我们的做法**：只注入 `screen.width/height/avail*` 与 `devicePixelRatio`（规范有屏参才注入，
  没有就整块跳过，见 L8）；**不做** `viewport` meta 或 `setInitialScale` 的篡改——那会改变页面布局，
  比「screen 与 innerWidth 有小差」更容易被看出来。
- **为什么消除不了**：要让 `innerWidth` 也一致，只能真的按目标机型的屏幕渲染（改分辨率），
  那是系统级能力，App 做不到。
- **怎么验证**：头回显页里的 `sw/sh/iw/ih/dpr` 四项并排看。

### L5 document-start 注入的降级路径

- **现象**：极老的系统 WebView 不支持 `WebViewFeature.DOCUMENT_START_SCRIPT` 时，注入退到
  `onPageStarted + evaluateJavascript`，理论上首屏脚本有极短竞态（页面自己的内联脚本可能先跑）。
- **原因**：`androidx.webkit` 的能力探测结果取决于设备 WebView 版本。
- **我们的做法**：自动降级并在 `WebViewHost.Opened.injection` 里标成 `PAGE_STARTED_FALLBACK`，
  可显示在诊断页；不静默假装成功。
- **怎么验证**：`WebViewHost` 的返回值（`Injection` 枚举）；真机上看 `/about` 类页面的
  `navigator.userAgent` 是否首屏就是伪装值。

### L6 Service Worker 上下文读不到注入

- **现象**：页面注册的 Service Worker 里 `navigator.userAgent`、`screen` 是真实值；
  SW 里生成的 canvas/WebGL 指纹不受注入影响。
- **原因**：document-start 脚本只注入**文档**上下文，进不了 SW 的 worker 全局。
- **注意区分**：**HTTP 请求头仍然带着我们设的 UA**——`userAgentString` 是内核级设置，
  SW `fetch()` 发出的请求也会带上；露馅的是 SW 内部的 JS 环境。
- **我们的做法**：不做（进不了 SW）；无痕模式默认关 Cookie/缓存，多数一次性扫码场景不会注册 SW。

### L7 微信 JS-SDK / WeixinJSBridge（计划书 §2.1 的核心）

- **现象**：`wechat` 模式下页面检测 `typeof window.WeixinJSBridge` 为 `undefined`，
  `wx.config` 失败，`scanQRCode`/`chooseImage`/支付授权不可用。
- **原因**：这些能力由真微信客户端注入，需要公众号后台签名与域名白名单；UA 字符串不产生任何桥对象。
- **我们的做法**：**不注入假桥**（假桥会把页面带进错误分支，常见结果是白屏或一直转圈）。
  需要真微信能力的场景走「交给微信打开」出口（`UrlDecision.OpenExternal(target=WECHAT)`，
  `UrlPolicy` 对外跳协议要求二次确认）。
- **对外话术**：「wechat 模式 = 微信壳的 UA + 视口指纹，在系统 WebView 里打开；不是微信客户端。」

### L8 指纹里的「缺省档位」与缺数据不注入

- **现象**：`navigator.hardwareConcurrency` 恒为 8、`deviceMemory` 恒为 6；某些机型 `screen` 不注入。
- **原因**：机型规范里没有「CPU 核心数」「内存 GiB」两列，只能按缺省值；
  屏幕参数缺失时（`display.css` 与 `display.physical.width_px` 都为 null）宁可不注入。
- **我们的做法**：`Fingerprint.fromModel` 只取规范里有值的字段，缺省就留默认/null，
  `FingerprintScript` 对 null 直接跳过整块——**不编造**。
- **代价**：同一机型可能「UA 说 12 核、JS 说 8 核」这类内部不一致；相比编一个假值，
  我们认为少注入更安全（编造的值还会与真实 `WebGL` 参数打架）。
- **怎么验证**：对比 `specs/models/android.jsonl` 里该机型有没有 `soc`/`display.css` 字段，
  与页面读到的值是否一致。

### L9 字体、其它 canvas/WebGL 细节

- **现象**：字体枚举（`document.fonts`、测量宽度法）、`getSupportedExtensions()`、
  `MAX_VIEWPORT_DIMS` 等仍是真机值。
- **我们的做法**：只覆写 `getParameter(37445/37446/3379)`（UNMASKED_VENDOR/RENDERER/MAX_TEXTURE_SIZE）；
  canvas 只对 `getImageData` 的**一个像素**加固定种子的扰动（同机两次一致，可回归）。
- **为什么不做更多**：改太多会破坏页面自身的 canvas 使用（图生图、验证码类页面），
  且「像素级一致」本身就可能被判为异常。

### L10 时区与出口 IP 的自洽

- **现象**：注入 `Asia/Shanghai` + `getTimezoneOffset = -480`，但设备真实时区可能不同、
  出口 IP 可能在境外。
- **我们的做法**：注入时把 `Intl.DateTimeFormat().resolvedOptions().timeZone` 与
  `Date.prototype.getTimezoneOffset` **成对改写**（只改一个会立刻自相矛盾）；
  出口 IP 由网络决定，App 不管。
- **注意**：这属于「注入值之间要自洽」的设计原则，不是「能骗过 IP 归属地」。

### L11 无痕语义

- **现象**：页面写入的 Cookie 在会话内可用，但退出即丢；没有持久登录态；不读缓存。
- **原因**：`WebViewConfig.Incognito`（默认）强制 `acceptCookies=false`、`acceptThirdPartyCookies=false`、
  `cacheMode=NO_CACHE`，且 `violations()` 会拒绝任何违反这三条的配置。
- **取舍**：扫码是「一次性会话」；需要站内多页登录的场景把「无痕」关掉（`WebViewConfig.Persistent`，
  安全项一致，只是保留 Cookie/缓存）。

### L12 只发 `arm64-v8a`

- **现象**：32 位设备（`armeabi-v7a`）、x86 模拟器装不上。
- **原因**：`ndk.abiFilters = ["arm64-v8a"]`（计划书 §9.2 的取舍；AGP 不允许它与 `splits.abi` 同时声明）。
- **怎么验证**：`aapt2 dump badging … | grep native-code` → `native-code: 'arm64-v8a'`。

### L13 机型数据的现实

- **现象**：首装只有 **24 条种子机型 / 41 变体**；在线更新后才有全量 671 机型；
  部分机型没有市场名（`marketname`），列表只能显示型号；iOS 壳不参与 Android 合成。
- **原因**：数据现实（计划书 §4.6）：全量库里 `marketname` 覆盖有限；iOS 走另一套壳，
  Android 端的 `qq` 壳还需要 `display.physical.width_px`，缺字段的机型直接拒绝合成而不是编值。
- **我们的做法**：缺数据即拒绝（`UaBuildException` 带错误码），UI 不静默兜底；
  设置页显示当前 `data_version` 与条目数。
- **怎么验证**：`jq '.counts' android/app/src/main/assets/spec-seed/manifest.seed.json`；
  更新后看设置页「数据 · N 机型」。

### L14 相机与权限降级

- **现象**：无相机设备（模拟器）扫码页不出图；权限被拒后不能扫，只能相册/手输。
- **原因**：`CAMERA` 是 dangerous 权限；`uses-feature camera required=false` 允许无相机设备安装。
- **我们的做法**：三态权限（未决/已拒/永久拒）+ 相册兜底 +「去设置」（计划书 §5.4）；
  无相机时隐藏扫码 CTA。

### L15 明文 http 目标页（t19 决策：已允许）

- **现象**：扫到 `http://…` 的目标页，未配置时 WebView 会直接报 `net::ERR_CLEARTEXT_NOT_PERMITTED`。
- **原因**：`targetSdk 35` 下默认禁明文（`usesCleartextTraffic` 默认 false）。
- **现状（已允许）**：新增 `res/xml/network_security_config.xml`，`base-config` 显式
  `cleartextTrafficPermitted="true"`，并保留系统 trust anchors（https 证书校验不回退）；
  `AndroidManifest` 用 `android:networkSecurityConfig` 引用，**不依赖** `android:usesCleartextTraffic`。
- **风险说明**：http 页面内容可被中间人读取/篡改，只应在用户主动扫码后打开；https 页面仍走
  系统证书校验。**规格更新链路不放宽**：`SpecUrlPolicy` 只允许 https，仅 loopback
  （127.0.0.1 / localhost / ::1）允许 http，公网 http base URL 直接拒绝为 `spec.network`。
- **结果页确认（t24 / R7）**：扫到 `http://` 目标时，结果页在内置 WebView 加载**之前**弹一次
  「明文连接，继续打开？」——文案与本条一致（「页面内容可能被中间人读取、篡改或劫持」，并说明
  https 仍走系统证书校验）；确认后才 `loadUrl`，取消则既不加载也不写 opened。`https` 目标直接打开，
  不弹框。判定在协议层：`UrlDecision.OpenInternal.requiresConfirm`（`UrlPolicy.classify` 对 `http` 置 true）。
- **怎么验证**：`aapt2 dump xmltree --file AndroidManifest.xml` 看 `networkSecurityConfig`；
  `CleartextHttpIntegrationTest`（Robolectric）断言配置内容与一次 `http://` 目标 loadUrl 记录；
  `ResultScreenTest`（Robolectric）的 `cleartextHttpNeedsConfirmationBeforeLoading` /
  `cancelingCleartextConfirmationKeepsPageClosed` 断言 http 确认与取消、`httpsOpensWithoutConfirmation` 断言 https 直开；
  真机扫 http 二维码看是否先弹确认（失败看 `adb logcat | grep chromi`）。

### L16 无 GMS 设备与遥测

- **无 GMS**：ML Kit 用 **bundled** 变体，模型与 `libbarhopper_v3.so` 随 APK（实测在包内，
  见 [scan-pipeline.md](scan-pipeline.md) §9），不依赖 Play 商店下载模型；华为/鸿蒙真机尚未跑矩阵（L17）。
- **遥测**：`ACCESS_NETWORK_STATE` 是 ML Kit 传递依赖（`datatransport`）注入的普通权限；
  本项目**没有配置任何上报通道**（无 `google_app_id`、无 analytics SDK、代码无上报调用）。
  完整依据与自查命令见 [README.md](README.md) §3.1。若将来接入崩溃/分析 SDK，必须回来改这一条。

### L17 未经真机矩阵与仪器测试

- **现状**：`WebViewUaInstrumentedTest` 已落地（t23：真 WebView 断言 `navigator.userAgent` /
  `appVersion` / `screen` / dpr / 时区 / WebGL，`assembleDebugAndroidTest` 通过），但**尚未在真机上执行**；
  §10.3 的 5 台真机矩阵同样**尚未执行**（详见 [webview.md](webview.md) §8.1）。
- **意味着**：「JVM 全绿」只覆盖纯逻辑（UA 合成、状态机、协议分流、WebView 时序、存储）；
  真机上的 CameraX 取流、WebView 首屏注入、OEM 权限弹窗差异**都还没被验证过**。
- **纪律**：对外不说「真机验证通过」，只说「单测覆盖 + 待真机矩阵」。补测时优先补
  `WebViewUaInstrumentedTest`（G5 的唯一硬证据）。

### L18 代理的 API 与认证边界（t27）

- **API 门槛**：给内置 WebView 设进程级代理要用 androidx.webkit 的 `ProxyController`，要求
  **Android 10（API 29）+ System WebView 78**。API 26–28 **无法**让内置 WebView 走进程代理，
  只能依赖系统代理；设置页与状态栏必须明示（`ProxyStatus.Unsupported` 的文案就是
  「请改用系统代理或升级系统」），**不允许假装生效**。
- **认证**：`ProxyController` 不支持代理认证，带账号密码的代理会让 WebView 直接收 407。
  这类代理只对**规格更新通道**有效（`java.net.Proxy` + `Authenticator`）；WebView 侧返回
  `ProxyStatus.AuthUnsupported`。
- **生效范围**：代理是进程级的——切换后新开的 WebView 立即生效，**已打开的页面需要重新加载**
  （`WebViewProxy.reloadHint`）。系统浏览器 / 微信 Intent 出口不受本 App 控制。
- **不做的**：VpnService 全局转发 / tun2socks、每任务多代理（属于桌面端范围）。
- **实现与测试**：[webview.md](webview.md) §9；`WebViewProxyTest`(13) + `WebViewProxyRobolectricTest`(3)。

## 4. 怎么自己验证（头回显页）

目的：一次看到「服务端看到的请求头」与「页面里 JS 读到的值」，对不上就是上表的某一条。

```python
# 保存成任意临时文件跑起来；把端口通过 https 隧道暴露给手机（明文 http 已放行，见 L15，但仍建议 https 隧道）
#   cloudflared tunnel --url http://localhost:8000     # 会给一个 https URL
import http.server

class H(http.server.BaseHTTPRequestHandler):
    def do_GET(self):
        print({k.lower(): v for k, v in self.headers.items()})   # ← 服务端视角（含 Sec-CH-UA-*）
        page = """<!doctype html><meta charset=utf-8><pre id=o></pre><script>
        document.getElementById('o').textContent = JSON.stringify({
          ua: navigator.userAgent, appVersion: navigator.appVersion,
          platform: navigator.platform, cores: navigator.hardwareConcurrency,
          mem: navigator.deviceMemory, touch: navigator.maxTouchPoints,
          screen: [screen.width, screen.height, screen.availWidth, screen.availHeight],
          dpr: devicePixelRatio, inner: [innerWidth, innerHeight],
          tz: Intl.DateTimeFormat().resolvedOptions().timeZone,
          tzOffset: new Date().getTimezoneOffset(),
          webgl: (() => { try { const g = document.createElement('canvas')
            .getContext('webgl'); const d = g.getExtension('WEBGL_debug_renderer_info')
            return [g.getParameter(d.UNMASKED_VENDOR_WEBGL), g.getParameter(d.UNMASKED_RENDERER_WEBGL)]
          } catch (e) { return null } })(),
          uaData: navigator.userAgentData ? navigator.userAgentData.brands : null,
          hasBridge: typeof window.WeixinJSBridge !== 'undefined'
        }, null, 1)</script>"""
        self.send_response(200)
        self.send_header('Content-Type', 'text/html; charset=utf-8')
        self.end_headers()
        self.wfile.write(page.encode('utf-8'))

http.server.HTTPServer(('0.0.0.0', 8000), H).serve_forever()
```

对照表：

| 字段 | 期望（A/B 级） | 露馅时对应条目 |
|---|---|---|
| `User-Agent` / `ua` / `appVersion` | 与预设逐字节一致 | —（不一致就是 bug，先查 UA 合成） |
| `screen` / `dpr` | 与目标机型规范的屏参一致 | L4、L8 |
| `inner` | 真机 CSS 宽度（**不会被伪装**） | L4 |
| `cores` / `mem` | 8 / 6（缺省档位） | L8 |
| `tz` / `tzOffset` | `Asia/Shanghai` / `-480` | L10 |
| `webgl` | 与规范 `webgl.vendor/renderer` 一致 | L9 |
| `sec-ch-ua-model`（服务端） | **不会一致** | L1 |
| `uaData` | **真实 Chromium 品牌** | L2 |
| `hasBridge` | `false` | L7 |

## 5. 设置页「关于 → 伪装边界」建议文案（计划书 §6.4）

短句、无术语、可直接上屏：

1. 「UA 字符串按机型合成，可与桌面端逐字节比对。」
2. 「屏幕、时区、WebGL 等 JS 指纹尽力贴近，个别字段用缺省值。」
3. 「页面的真实视口宽度由系统决定，可能与伪装机型不同。」
4. 「Client Hints（`Sec-CH-UA-*`）与浏览器内核版本由系统 WebView 决定，本应用无法修改。」
5. 「微信模式只是微信壳的 UA 与指纹，不提供微信 JS-SDK、支付或登录授权；这些场景请用『交给微信打开』。」
6. 「扫码结果只做展示、打开、留痕，不自动提交任何表单。」

## 6. 与桌面端的差异

| 能力 | 桌面端（真浏览器 + CDP） | 本 APK | 原因 |
|---|---|---|---|
| 改`Sec-CH-UA-*`请求头 | ✅ 拦截/改写 | ❌ | 内核级，WebView 无接口 |
| 换内核/版本 | ✅ 自带 Chromium | ❌ | 用系统 WebView |
| 精确视口 | ✅ `setDeviceMetricsOverride` | ⚠️ 只能注入 `screen` | 无渲染层覆盖能力 |
| 真微信 JS-SDK | ❌（桌面也做不到） | ❌ | 需要真微信客户端 |
| 真实相机扫码 | ❌ | ✅ | 本机硬件 |

## 7. 什么时候必须回来改本文

- 新增/删除注入字段 → 改 §2 与 L8；
- 内部内核/依赖升级（WebView 能力、`androidx.webkit`）→ 复核 L5；
- 接入任何上报 SDK 或崩溃采集 → 改 L16 与 [README.md](README.md) §3.1；
- 调整明文 `http` 策略 → 改 L15、`network_security_config.xml` 与 `SpecUrlPolicy`；
- 真机矩阵 / 仪器测试跑完 → 改 L17 并把结论写进 [ci.md](ci.md) §8。