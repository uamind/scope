# Chrome 主浏览器 · 指纹一致性与 iOS/Android 路由策略（T2 调研笔记）

- 作者：fp（T2）
- 日期：2026-11-24
- 仓库：/Users/crymang/Works/KunKun（master，HEAD=f408989，工作区干净）
- 本文件位置：docs/plans/notes/chrome-primary-02-fingerprint.md（本任务唯一产出）
- 证据标记：**[实测]** 本机 2026-11-24 亲跑（命令与环境见 §9）；**[代码]** 读码核实到行；**[常识]** 公开事实/规范，本机未复测真机

---

## 0. 结论先行（5 条，全部可直接抄进主计划书）

1. **UA-CH 这条轴对 iOS 是安全的，但安全是「巧合」，不是设计。** 实测 Chromium 内核 + iPhone Safari UA 下，`sec-ch-ua` / `sec-ch-ua-mobile` / `sec-ch-ua-platform` **一个都不发**，`navigator.userAgentData` 也不存在 —— 与真实 Safari 一致 **[实测]**。原因不是代码有意为之：`nodriver_backend._read_kernel_client_hints()` 在 `about:blank` 上读 UA-CH，而 `about:blank` 的 `isSecureContext === false`、`navigator.userAgentData === undefined`，兜底必然拿到 `None`，metadata 退化为空 → Chrome 整个 Client Hints 家族静默不发 **[实测+代码]**。`nodriver_backend.py:736-738` 的注释「保证 sec-ch-ua* 一定存在」**与实测相反**，必须改注释而不是改行为。
2. **Android 侧现在有一处自伤，必须在迁移时一并修掉**：`libs/Ruln.py:2166-2168` 无条件 `delete Navigator.prototype.userAgentData`。Android + nodriver 的请求头带 `sec-ch-ua: "Chromium";v="138"` 并与设备 UA 的 `Chrome/138` 完全对齐，而 JS 侧该对象被删掉 → 正是 `Ruln.py:1050-1053` 注释担心的「头里有、JS 里没有」矛盾 **[实测]**。不删时实测完全自洽（brands/fullVersionList/platform/mobile 全部对齐 138）**[实测]**。
3. **iOS（Safari UA）换到 Chromium 的真实新增矛盾有且只有 4 条**（其余是两内核共有的老账）：`window.chrome` 存在、`navigator.deviceMemory` 存在、`navigator.oscpu`/`buildID` 被我们自己的注入层塞进 Blink、Chromium 的 WebGL 扩展表（含 `WEBGL_debug_shaders`/`EXT_clip_control`）**[实测]**。4 条全部可补且补完能自洽；代价是「删除原生属性」本身就是可探测的篡改。
4. **iOS 伪装的真正硬伤两个内核都躲不掉**：`CSS.supports('-webkit-touch-callout')`、`CSS.supports('-webkit-overflow-scrolling')`、`window.webkit`、`navigator.standalone` **[实测：Chromium 全 false/缺失；Firefox 侧未取得数值，原因见 §9]**。也就是说 **A 方案（iPhone→Firefox）并不能让 iPhone 变得「像 Safari」，只是换一套破绽** —— 这一点决定了第 5 条的口径：选 A 的理由不是「更像」，而是「新增风险为零 + 老账已有现场证据」。
5. **唯一建议：按 OS 家族路由。** `iPhone`/`iPad`/`iPod` 的 UA → Firefox/Playwright；其余（Android/桌面/无 UA）→ Chromium（nodriver 优先，Playwright 仅回退）。即 **(i-b) UA 家族优先**，但它与 `libs/oauth_login.py:324-331` **一致而非推翻**（把「按浏览器 token 判定」收敛为「按 OS 判定」，唯一分歧是 2 条 CriOS 记录，占 0.08%）**[代码+实测计数]**。**iPhone 20.09%（497/2474）的处置结论：留在 Firefox 内核，不做全量 iOS 伪装补丁，不降权、不过滤。**（理由与补偿清单见 §2.5、§5）

---

## 1. 现状：注入层结构与两内核分支

### 1.1 注入通道与顺序（`libs/Ruln.py: wechatRulnAsync`）

产品链路只有一条注入入口 `Ruln.wechatRulnAsync(context, device, path, seed)`，内部**固定 4 次 `add_init_script`，顺序敏感**：

| # | 注入内容 | 代码位置 | 为什么必须在这个位置 |
|---|---|---|---|
| 1 | `anti_debug_bypass_js()` | `libs/Ruln.py:2150` | 必须早于页面业务 JS：webdriver/headless/console/定时器/`location` 反调试拦截、`window.chrome` shell、plugins/mimeTypes、微信/QQ 桥对象 |
| 2 | 「大删除」脚本（约 290 行 `delete`） | `libs/Ruln.py:2158-2452` | 删掉约 120 个 Blink/Gecko 专有属性（`userAgentData`、`gpu`/`hid`/`usb`/`serial`/`bluetooth`/`clipboard`/`credentials`/`mediaDevices`/`serviceWorker`/`pdfViewerEnabled`、`window.GPU*`/`USB*`/`MIDI*`/`Navigation*` 等） |
| 3 | `editGPU(vendor, renderer, angleRenderer, webkit, webglVersion, glslVersion, maxTextureSize, mediaType, eValue, hValue)` | `libs/Ruln.py:2587-2599` | 旧版零散 WebGL + 媒体 codec 表；iOS/Android/桌面三分支各自算字符串（`Ruln.py:2469-2562`） |
| 4 | `fingerprint_spoof_js(device, seed)` | `libs/Ruln.py:2601-2604` | **最后注入**，统一覆盖前 3 步：navigator 全套、screen/DPR、orientation、Intl/时区、connection、WebGL 参数表+readPixels、Canvas clone-noise |

> 关键事实：**这 4 段 JS 与内核无关**（`Ruln.py:2148` 注释：「JS 脚本本身与内核无关」）。换内核不改变注入内容，只改变「注入后被谁的原生值兜底/遮蔽」。所有 iOS/Android 分叉都在**脚本内部按 `device` 判断**（`build_fingerprint_profile` 的 `is_ios`/`is_android`，`Ruln.py:723-770`），不是按内核判断。

### 1.2 Firefox 独有分支（Chromium 没有对应物）

| Firefox 通道 | 代码位置 | Chromium 的替代物 | 差异后果 |
|---|---|---|---|
| `firefox_fingerprint_prefs()` 全量 prefs（`general.useragent.override`、`general.platform.override`、`intl.accept_languages`、`dom.webdriver.enabled=False`、`marionette.enabled=False`、`privacy.resistFingerprinting=False`、`general.deviceMemory.override`、`general.maxTouchPoints.override`） | `libs/Ruln.py:1909-1943`，由 `playwright_backend._firefox_launch_kwargs` 注入 `firefox_user_prefs`（`libs/browser_driver/playwright_backend.py:169-193`） | CDP `Emulation.setUserAgentOverride` + `Emulation.setDeviceMetricsOverride` + `Emulation.setTouchEmulationEnabled`（`nodriver_backend._apply_emulation`，`nodriver_backend.py:2192-2260`） | Firefox 的 UA/平台/语言**在进程启动前**写进 prefs（对首个文档也生效）；Chromium 靠 CDP override，**首帧有竞态**（`nodriver_backend.py` 用 `_reload_once()` 补一次 reload，`2262-2291`） |
| `firefox_webrtc_prefs()` 直接关 `media.peerconnection.enabled` | `Ruln.py:1897-1906` | `chromium_webrtc_args()` 只加 `--force-webrtc-ip-handling-policy=disable_non_proxied_udp` 等 5 个参数（`Ruln.py:1886-1894`） | **Chromium 的 RTCPeerConnection 仍存在且可用**，只是限制非代理 UDP；Firefox 是直接不存在。JS 侧明确保留原生 RTCPeerConnection（`Ruln.py:1453-1456`）→ 这条差异外显为「能力差异」，两内核都不自洽 VS Safari，但不是新增项 |

### 1.3 信号 → 由谁注入 → 在哪个内核生效（三列表）

| 信号 | 由谁注入（代码位置） | 两内核各自的实际结果 |
|---|---|---|
| `navigator.userAgent` / `appVersion` | 4 号（`Ruln.py:1031,1040-1048`）+ 驱动 UA override（`nodriver_backend.py:2240-2246` / `playwright_backend.py:214`）+ Firefox prefs（`Ruln.py:1915`） | 两内核都等于设备 UA **[实测]** |
| `navigator.platform` | 4 号（`profile.platform`：iOS→`iPhone`）；Firefox 另有 `general.platform.override` | Chromium 实测 `iPhone` **[实测]**；Firefox 按代码同为 `iPhone` **[代码]** |
| `navigator.vendor` | 4 号（`build_fingerprint_profile:729` iOS→`Apple Computer, Inc.`） | Chromium 实测 `Apple Computer, Inc.` **[实测]**（无注入时是 `Google Inc.`，见 §3） |
| `navigator.product` / `productSub` | 4 号（`navigatorExtras`：`product=Gecko`、`productSub=20030107`，`Ruln.py:976-985`） | 两内核都被改成 Gecko 值（Safari 真机也是 `Gecko`/`20030107`，这条合规）**[代码+常识]** |
| `navigator.oscpu` / `buildID` | 4 号（`navigatorExtras`，iOS 下 `oscpu=Intel Mac OS X`、`buildID=20181001000000`） | **Chromium 实测两者都被定义出来**（`hasOscpu=true`、`hasBuildID=true`）**[实测]**；Firefox 原生也有（真 Gecko 属性），Chromium 里是**凭空造 Gecko** ← 新增矛盾 |
| `navigator.userAgentData` | 2 号**无条件删除**（`Ruln.py:2166-2168`）；4 号明确不再补（`Ruln.py:1050-1053`） | Chromium：删掉后 `undefined` **[实测]**；不删时 iOS 是空对象（`brands=""`、`mobile=false`、`platform=""`）、Android 完全对齐 **[实测]**。Firefox 本来就没有 **[代码]** |
| `sec-ch-ua` / `-mobile` / `-platform` | 驱动层 `Emulation.setUserAgentOverride(userAgentMetadata=…)`（`_build_user_agent_metadata`，`nodriver_backend.py:727-778`）；Playwright **无此能力** | nodriver+Android：`"Chromium";v="138", "Google Chrome";v="138", "Not.A/Brand";v="99"` / `?1` / `"Android"`，与 UA 对齐 **[实测]**；nodriver+iOS：**全缺**（与 Safari 一致）**[实测]**；playwright+任意：固定 `v="158"`（Android UA 写 138 → **错配**），iOS 仍发 `platform="iOS"` **[实测]** |
| `window.chrome` | 1 号只在 `shouldExposeChromeShell`（非移动端）时补 `app/csi/loadTimes`（`Ruln.py:200-213`）；4 号 `exposeChromeRuntimeShell` 同样只在 `shouldExposeChromium` 时动作（`Ruln.py:1097-1115`） | iOS：两处都不补也不删 → **Chromium 原生 `window.chrome` 原样外露**（实测 keys=`app,csi,loadTimes`）**[实测]**；Firefox 本来没有 → 无泄漏 **[代码]** |
| `navigator.deviceMemory` | 4 号：`isSafariLike` 时**主动删掉自己的伪造值**（`Ruln.py:1032`），不覆盖内核值 | Chromium 外露 `16` **[实测]**；Firefox 无该属性 → 无泄漏 **[代码]** |
| `navigator.maxTouchPoints` | 4 号（iOS=5）+ 驱动 `setTouchEmulationEnabled(maxTouchPoints=5)`（`nodriver_backend.py:2228-2234`） | Chromium 实测 5 **[实测]** |
| `navigator.hardwareConcurrency` | 4 号（iOS `_pick([4,6])`，seed 稳定） | Chromium 实测 4（seed=UA+尺寸+DPR+renderer）**[实测]** |
| `screen.*` / `devicePixelRatio` | 4 号（`Ruln.py:1394-1399`）+ `Emulation.setDeviceMetricsOverride`（`nodriver_backend.py:2213-2227`） | 390x844@3 **[实测]** |
| `screen.orientation` | 4 号伪造 `portrait-primary`（`Ruln.py:1401-1415`）；**驱动层同时下发 `landscapePrimary`**（`_screen_orientation:837`，非 Android 一律 landscape） | JS 侧被 4 号盖成 `portrait-primary`，CDP 侧 `landscapePrimary`；对外只暴露 JS 侧，暂不外显；**测试把这个 bug 写成了期望**（`tests/test_driver_nodriver.py:1116-1138`）**[代码]** |
| 时区 / 语言 | 4 号（`Intl.*.resolvedOptions`、`Date.getTimezoneOffset`，`1437-1447`）+ 驱动 accept-language（`nodriver_backend.py:2209-2210,2247-2252`） | JS：`Asia/Shanghai`、`zh-CN,zh,en-US,en` **[实测]**；HTTP 头：nodriver `zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7`，playwright `zh-CN` **[实测]** |
| WebGL vendor / renderer | 4 号参数表（`Ruln.py:1495-1506`）+ 3 号 legacy | iOS：`Apple Inc.` / `Apple GPU`（含 unmasked）**[实测]**，与真机 Safari 同族 |
| WebGL `VERSION` / `SHADING_LANGUAGE_VERSION` | `build_fingerprint_profile:829-832`（iOS `VERSION=WebGL 1.0`，但 **glslVersion 恒为 `WebGL GLSL ES 1.0 (OpenGL ES GLSL ES 1.0 Chromium)`**） | 实测 `webglVersion="WebGL 1.0"` + `glslVersion=…(OpenGL ES GLSL ES 1.0 Chromium)` → **注入层自己内部打架**（版本行伪装 WebKit，GLSL 行写着 Chromium）**[实测+代码]** |
| WebGL 扩展表 | 只在 `is_android` 时伪造（`Ruln.py:896-927`），iOS 直接透传内核 | Chromium 透传 39 个扩展，含 `WEBGL_debug_shaders`、`EXT_clip_control`、`EXT_depth_clamp` **[实测]**（Safari 无这些）← 新增矛盾 |
| WebGL `readPixels` | 4 号噪声（`Ruln.py:1507-1526`） | 实测首 8 字节 `0,1,1,0,0,1,1,0`（Android 相同），无注入时 `0,0,0,0…` **[实测]** → 可作「注入生效」断言 |
| Canvas `toDataURL/toBlob/getImageData` | 4 号 clone-noise（`Ruln.py:1601-1690`）+ CanvasBlocker 注册表（`1694-1830`） | iPhone 实测 `canvasLen=6042`、hash 稳定；无注入 `6018` **[实测]** → 换内核后**同一设备同一 seed 的 canvas hash 必变**，可接受但必须进对照表并标注「允许漂移」 |
| 字体 | **无人伪造**（注入层完全不碰字体） | 三内核都外露宿主 macOS 字体集；实测 `PingFang SC`/`Segoe UI`/`Roboto`/`Noto Color Emoji` 四组测宽在 Chromium 全部「命中」 **[实测，探针口径粗糙]** |
| headless 痕迹 | 1 号（`HeadlessChrome`→`Chrome`、删 `webdriver`/`cdc_`/`$cdc_`/`__playwright`/`__pw_manual`，`Ruln.py:143-196,277-285`）+ `--disable-blink-features=AutomationControlled`（`nodriver_backend.py:186`） | 裸 Chrome 头里是 `HeadlessChrome/158.0.0.0` **[实测]**；注入+UA override 后不再出现，`navigator.webdriver` = undefined（注入）/ false（不注入）**[实测]** |

### 1.4 iOS 与 Android 走的不是同一条注入路径

| 分支 | vendor | webglVendor | maxTexture | WebGL 扩展表 | deviceMemory | UA-CH 兜底 |
|---|---|---|---|---|---|---|
| `is_ios`（`Ruln.py:727-737`） | `Apple Computer, Inc.` | `Apple Inc.` | 16384 | **不伪造**（透传内核） | 自己的值被删 → 透传内核 | 无 Chrome 版本 → 读内核 hints → **实测拿到 None** |
| `is_android`（`738-756`） | `Google Inc.` | `Qualcomm`/`ARM` | 8192 | 伪造 29 条 | 4/8 档位 | 有 `Chrome/xxx` → 主版本对齐 |

> 这张表就是「Android 迁 Chromium 天然合身、iOS 迁 Chromium 天然别扭」的根源：Android 分支的假设全建立在 Chromium 语义上（`deviceMemory` 2 的幂档位、`WebGL 1.0 (OpenGL ES 2.0 Chromium)`、扩展表），iOS 分支的假设全建立在 WebKit 语义上。

---
## 2. §auto 取值规则（供主计划书直接抄）

### 2.1 一行结论

**取 (i-b)：按 UA 家族路由 —— `iPhone`/`iPad`/`iPod` 的 UA（含 iOS 上的 CriOS/FxiOS/微信/QQ/SoulApp 壳）→ Firefox/Playwright；其余一切（Android 各壳、桌面 Chrome、无 UA）→ Chromium（nodriver 优先）。**

### 2.2 与 `libs/oauth_login.py:324-339` 的关系：**细化，不是推翻**

- 现码 `device_kernel_family()` 判定序：Firefox token（`_FIREFOX_UA_MARKERS`，`libs/oauth_login.py:68`）→ Chromium token（`_CHROMIUM_UA_MARKERS:69`）→ `browser` 字段名（`_CHROMIUM_BROWSER_NAMES = {chrome, chromium, edge}:80`）→ **兜底 firefox**。注释（`327-330`）写得很清楚：「避免出现 Safari UA + Chromium」。
- 我的规则把依据从「浏览器 token」上移到「OS 家族」，因为**真实约束在内核而非浏览器品牌**：iOS 上所有浏览器（含 Chrome for iOS、微信、QQ、SoulApp）都是 WebKit；Android 上所有壳（微信 X5/XWEB、QQ、华为浏览器、SoulApp）都是 Blink。token 只是代理变量，OS 才是真因。
- 唯一分歧：**2 条 iPhone `CriOS/148` 记录**（`js/DeviceDataDecode.json` browser/iphone，2/2474 = 0.08%）。旧规则判 chromium，新规则判 firefox。判 firefox 更正确：真实 CriOS 是 WebKit，不该有 `window.chrome`（Blink 专有）、不该有 UA-CH。
- 与 (i-a) 一刀切的代价对照：走 (i-a) 等于把 497 台 iOS（20.09%）推到「Blink 冒充 WebKit」，必须新增 §3 的删除型补丁，而**每一条删除都是可探测篡改**；同时与 `oauth_login.py:327-330` 的既有意图直接对冲，属于「自己推翻自己」。

### 2.3 UA 家族 → 内核 判定表（可直接实现）

| 判定序 | 条件（按顺序短路） | 内核/后端 | 命中设备数（当前设备库） |
|---|---|---|---|
| 1 | UA 含 `iPhone` / `iPad` / `iPod` | **Firefox / Playwright** | **497**（20.09%） |
| 2 | `device.platform` ∈ {`iPhone`,`iPad`} 且 UA 为空 | Firefox / Playwright | 0（当前无空 UA 记录） |
| 3 | UA 含 `Firefox/`（桌面/安卓 Firefox） | Firefox / Playwright | 0 |
| 4 | 其余（`Chrome/`、`Chromium/`、`CriOS`、`Edg`、`HuaweiBrowser`、微信/QQ/SoulApp 壳、无 UA） | **Chromium / nodriver**（`driver=playwright` 时用 playwright） | **1977**（79.91%） |

统计口径（实测计数，`js/DeviceDataDecode.json`，`schemaVersion=2`）：`android 1977 / iphone 497`，合计 2474；按 UA token 分：iPhone 里 495 条无 Chrome token、2 条 `CriOS`；Android 里 1975 条带 Chrome token、2 条无 **[实测计数]**。

补充口径（建议写进 Spec 字段说明）：
- `engine=chromium` / `engine=firefox` 显式指定时**仍以显式值为准**（覆盖本表）；
- `engine=auto` 时才走本表；
- **R5（Firefox + http(s) 代理 → 回退 Chromium）保留**：它解决的是 Firefox prefs 配不了 http 代理的工程问题（`selector.py:185-187`）。但回退后的 iOS 设备会落到 Chromium，必须按 §3.1 打补丁 —— 建议把 R5 只作用于驱动层，不改「内核家族」口径，并在验收里给 iOS + http 代理单独一条用例（§7.2 B8）。

### 2.4 「Firefox 内核取不到 UA-CH」的鸡生蛋怎么绕

**不绕，因为不需要。** 三点：

1. **路由不需要 UA-CH**：判定输入是设备库里的静态 UA 字符串（`js/DeviceDataDecode.json` → `normalize_device_record`），在浏览器启动前就有，零运行时依赖，不存在「要先起浏览器才知道起哪个」。
2. **Firefox 没有 UA-CH 恰好是 iOS 的目标态**：Safari 不实现 Client Hints **[常识]**，实测 Chromium+iOS 也是「全缺」**[实测]**。所以「Firefox 发不出 sec-ch-ua」不是缺陷。
3. **真正的代价在另一头**：若某天必须伪装「Chrome for iOS（CriOS）」，Firefox 补不出 UA-CH（那是 Chrome 家族才有的头）。**接受这个缺口**，把 CriOS 记录固定在 Firefox（2 条），写进风险表即可，不提前实现。

### 2.5 若坚持 (i-a)（不推荐）时 iPhone 20.09% 的补偿清单

| 补偿项 | 做法 | 补后自洽？ | 补不了的部分 |
|---|---|---|---|
| `window.chrome` | Safari 家族 UA 下 `delete window.chrome` | 近似（`'chrome' in window` 变 false，但「原生属性消失」是篡改痕迹） | 无法消除「Blink 里没有 chrome 对象」这一反常规事实 |
| `navigator.deviceMemory` | `delete Navigator.prototype.deviceMemory` | 是 | — |
| `navigator.oscpu` / `buildID` | iOS 分支不再注入这两个 Gecko 键（改 `navigatorExtras`） | 是 | — |
| WebGL 扩展表 | 对 iOS 伪造 WebKit 形状清单（去 `WEBGL_debug_shaders`/`EXT_clip_control`/`EXT_depth_clamp`…）并同步 `getExtension()` 返回 null | 是（工程量大，需真机 Safari 清单做基线） | 清单与声称的 iOS 版本是否匹配无法证伪 |
| `glslVersion` | 与 `webglVersion` 一起按 WebKit 形状重写 | 是 | 真机 Safari 的 GLSL 串取值需真机采样，当前没有 |
| `Accept` 头 / `Sec-Fetch-*` | `Network.setExtraHTTPHeaders` 覆盖 `Accept`；`Sec-Fetch-*` 只能加不能删 | **否** | `Sec-Fetch-Site/Mode/Dest/User` 是 Chromium 加的，Safari 不发；HTTP 层删不掉 |
| `-webkit-touch-callout` / `-webkit-overflow-scrolling` / `window.webkit` / `navigator.standalone` | JS 补（包 `CSS.supports` + 造 `window.webkit` + 造 `standalone`） | 表面自洽 | 包 `CSS.supports` 本身是公开检测点；造不出真机 `webkit.messageHandlers` |
| 字体 | 不补 | — | 宿主 macOS 字体集外露，两内核相同，与内核选择无关 |

**结论**：(i-a) 的补偿清单里有一项（`Sec-Fetch-*`）**补不了**，两项（`CSS.supports`/`window.webkit`）**只能表面自洽**。收益（「内核统一」）是纸面收益，代价是 497 台设备进入「已知不自洽且部分不可修」状态。**唯一建议仍是 (i-b)。**

---

## 3. 关键矛盾：iPhone Safari UA 跑在 Chromium 上，第三方站点能拿到什么

采集环境：本机 system Chrome **158.0.8127.36** + nodriver（`_resolve_browser_executable()` → `/Applications/Google Chrome.app/…`），设备记录 = `js/DeviceDataDecode.json` `modes.browser.iphone[0]`（iOS 18.0.1 Safari/604.1，390x844@3），注入 = `Ruln.wechatRulnAsync`。命令见 §9。

### 3.1 判定表（取值 / 是否与 UA 矛盾 / 能否补 / 补后自洽 / 检测概率 / 依据）

| 信号 | Chromium+Safari UA 实测取值 | 与 UA 矛盾？ | 能否用 CDP/JS 补 | 补完自洽？ | 被检测概率 | 依据 |
|---|---|---|---|---|---|---|
| `sec-ch-ua` | **不发**（头不存在） | 否（Safari 也不发） | 不需要 | 是 | 低 | **[实测]** + Safari 无 CH **[常识]** |
| `sec-ch-ua-mobile` | **不发** | 否 | 不需要 | 是 | 低 | **[实测]** |
| `sec-ch-ua-platform` | **不发** | 否 | 不需要 | 是 | 低 | **[实测]** |
| `navigator.userAgentData` | `undefined`（被 2 号删） | 否（Safari 无） | 不需要 | 是 | 低 | **[实测]** |
| 同上（若不删） | 对象存在但 `brands=""`、`mobile=false`、`platform=""` | **是**（异常空对象） | 可（继续删） | 是 | **高** | **[实测]** |
| `navigator.vendor` | `Apple Computer, Inc.` | 否 | — | 是 | 低 | **[实测]** |
| `window.chrome` | **存在**，keys=`app,csi,loadTimes` | **是**（Safari 无） | 可（`delete window.chrome`） | 近似（删原生属性留痕） | **高** | **[实测]** |
| `navigator.deviceMemory` | **`16`** | **是**（Safari 无） | 可（删原型 getter） | 是 | **高** | **[实测]** |
| `navigator.oscpu` / `buildID` | `Intel Mac OS X` / `20181001000000` | **是**（Safari 无，且 Gecko 专有） | 可（iOS 分支不注入） | 是 | 中 | **[实测]** |
| `navigator.mozConnection` / `webkitConnection` | 两者都存在 | **是**（Safari 无） | 可（`connectionKeys` 分支，`Ruln.py:1450`） | 是 | 中 | **[实测]** |
| `navigator.standalone` | **缺失**（`'standalone' in navigator === false`） | **是**（iOS Safari 必有） | 可（一行定义） | 是 | 中 | **[实测]** + **[常识]** |
| WebGL `VENDOR`/`RENDERER`（含 unmasked） | `Apple Inc.` / `Apple GPU` | 否 | — | 是 | 低 | **[实测]** |
| WebGL `VERSION` vs `SHADING_LANGUAGE_VERSION` | `WebGL 1.0` vs `WebGL GLSL ES 1.0 (OpenGL ES GLSL ES 1.0 Chromium)` | **是（注入层内部打架）** | 可（`Ruln.py:832` 一处改） | 是 | 中（GLSL 串里的 `Chromium` 字样刺眼） | **[实测+代码]** |
| WebGL 扩展表 | 39 个，含 `WEBGL_debug_shaders` / `EXT_clip_control` / `EXT_depth_clamp` | **是**（WebKit 无） | 可（iOS 分支伪造清单，`Ruln.py:896-927` 有 android 版可照抄） | 是（需真机清单基线） | 中 | **[实测]** + WebKit 不实现 debug_shaders **[常识]** |
| `maxTouchPoints` | `5` | 否 | — | 是 | 低 | **[实测]** |
| `devicePixelRatio` / `screen` | `3` / `390x844` | 否 | — | 是 | 低 | **[实测]** |
| `screen.orientation`（CDP 侧） | `landscapePrimary`（`_screen_orientation:837` 对非 Android 一律 landscape） | 内部不一致（JS 侧被 4 号盖成 portrait-primary） | 可（按 width<height 判 portrait） | 是 | 低（对外只暴露 JS 侧） | **[代码]** |
| 字体（PingFang/SegoeUI/Roboto/NotoEmoji） | 四组测宽在 Chromium 全部「命中」 | **是**（iPhone 不该有 Segoe UI/Roboto） | 不可靠（注入层不碰字体） | 否 | 中 | **[实测，口径粗糙]**；两内核相同 |
| Canvas hash / 长度 | 6042 / 稳定 hash（不注入 6018） | 否 | — | 是（同 seed 稳定） | 低 | **[实测]** |
| `CSS.supports('-webkit-touch-callout')` | `false` | **是**（iOS Safari true） | 只能包 `CSS.supports` | 表面自洽 | **高**（一行就能判） | **[实测]** + **[常识]** |
| `CSS.supports('-webkit-overflow-scrolling')` | `false` | **是** | 同上 | 表面自洽 | **高** | **[实测]** |
| `window.webkit` | **不存在** | **是**（iOS Safari 有） | 可造，但造不出真机 `messageHandlers` | 表面自洽 | 中-高 | **[实测]** |
| HTTP `Accept` | `…image/jxl,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7` | **是**（Safari 头形状不同） | 可（`Network.setExtraHTTPHeaders` 覆盖） | 是 | **高**（服务端一行就能判） | **[实测]** + **[常识]** |
| HTTP `Sec-Fetch-Site/Mode/Dest/User` | 四个头全在 | **是**（Safari 不发） | **删不掉**（只能加不能删） | 否 | **高** | **[实测]** + Safari 不实现 Fetch Metadata **[常识]** |
| `navigator.webdriver` | `undefined`（注入）/ `false`（不注入） | 否 | — | 是 | 低 | **[实测]** |
| 裸内核 headless UA | 未注入时 `HeadlessChrome/158.0.0.0`；注入后无 | — | 已由 1 号处理 | 是 | 低 | **[实测]** |
| WebGL `readPixels` | 首 8 字节 `0,1,1,0,0,1,1,0` | 否 | — | 是 | 低 | **[实测]** |

### 3.2 归类：换内核「新增」的 vs「两内核都有的老账」

**新增（只在 Chromium 出现，换内核才需要处理）——4 条**
1. `window.chrome` 外露（实测 keys `app,csi,loadTimes`）
2. `navigator.deviceMemory` 外露 `16`
3. `navigator.oscpu` / `buildID` 被注入层塞进 Blink
4. Chromium 的 WebGL 扩展表（`WEBGL_debug_shaders` 等）+ `Sec-Fetch-*` + Chromium 形状的 `Accept` 头（前一条 JS 可补，后两条 HTTP 层基本补不掉）

**老账（Firefox 主路径今天就有，与内核选择无关）——5 条**
1. `navigator.mozConnection` / `webkitConnection` 被注入层无条件造出来
2. `navigator.standalone` 缺失
3. `CSS.supports('-webkit-touch-callout'/'-webkit-overflow-scrolling')` 为 false、`window.webkit` 不存在
4. `glslVersion` 里写着 `Chromium` 字样（伪装 WebKit 却留 Chromium 串）
5. 字体集外露宿主 macOS 字体；Canvas hash 与真机无关

> **这一节是决策的全部重量所在**：iPhone→Chromium 能补掉 4 条新增里的大部分，但补不掉老账 3/4/5；而老账在 Firefox 上**已有现场证据（v0.3.0 起跑过的落地页链路）**。换内核 = 拿「4 条可修的新增」去换「Firefox 那套已验证的老账」，还要额外承担「删除原生属性」的篡改风险。**不划算，这就是不把 iPhone 迁 Chromium 的核心理由。**

---
## 4. UA-CH 一致性规则（可直接写成实现约束）

### 4.1 有 Chrome 版本时（Android / 桌面 Chrome UA）

- 规则：`_chrome_version_from_ua()`（`nodriver_backend.py:651-654`）取 `Chrome/([0-9][0-9.]*)` 的完整版本 → `_brand_versions()`（`700-709`）只保留主版本 → `fullVersionList` 用完整版本（`746-749`）→ `sec-ch-ua-*` 与 `navigator.userAgentData` **同源同值**。
- 实测对照（设备 UA `Chrome/138.0.7204.180`，无注入时最干净）：头 `"Chromium";v="138", "Google Chrome";v="138", "Not.A/Brand";v="99"`；JS `brands` 同值、`fullVersionList = 138.0.7204.180`、`platform="Android"`、`mobile=true`、`platformVersion="13.0.0"`、`arch="arm"` **[实测]**。
- **必须修的一处**：`Ruln.py:2166-2168` 的无条件删除会让「头里有、JS 里没有」。**改成只有 Safari 家族 UA 才删**（或删除后按 metadata 重建），否则 Android 迁 Chromium 后自造矛盾。
- 顺带发现的次要 bug：`_ua_client_hint_model()`（`693-697`）对 `Mozilla/5.0 (Linux; Android 13; HarmonyOS; V2148A; …)` 这类无 `Build/` 的 UA 会把 `HarmonyOS` 当机型 **[实测]**（真机型是 `V2148A`），需补一条「跳过已知 OS 名」的过滤。

### 4.2 无 Chrome 版本时（iPhone Safari / 微信 / QQ / SoulApp iOS UA）——当前走哪条兜底

代码路径（逐行核实）：

1. `_apply_emulation` → `_build_ua_metadata`（`nodriver_backend.py:2175-2190`）：`_chrome_version_from_ua(ua) is None` → 调 `_read_kernel_client_hints()`。
2. `_read_kernel_client_hints`（`2151-2173`）在 **`about:blank`** 上执行 `_KERNEL_CLIENT_HINTS_JS`（`228-237`，即 `navigator.userAgentData.getHighEntropyValues([...])`）。
3. 实测 `about:blank`：`isSecureContext === false`、`'userAgentData' in navigator === false` → 脚本里 `if (!uaData …) return null` → **返回 `None`** **[实测]**。（同一会话导航到 `http://127.0.0.1` 后 `isSecureContext === true`、`brands = Chromium/158 | Not.A/Brand/24 | Google Chrome/158`，证明不是永不可用，而是「读得太早」）
4. `_build_user_agent_metadata`（`727-778`）：`full_version` 为空 → `brands = _hint_brand_versions(None.get("brands"))` = `[]` → `if not brands: return None` → **metadata = None**。
5. `Emulation.setUserAgentOverride(user_agent=<Safari UA>, accept_language=…, user_agent_metadata=None)`。
6. **结果（实测）**：所有 `sec-ch-ua*` 头**一个都不发**；`navigator.userAgentData` 是 `undefined`（被 2 号删掉；不删也只是空对象）。

**结论与要求**：
- 这个兜底分支**产出的正是「像 Safari」的结果**，但**不是代码想做的事**（`736-738` 注释说要「保证一定存在」）。要么改注释承认「iOS 目标态就是不发」，要么把读取时机挪到首个 http(s) 文档之后 —— **建议前者**（后者会让 iOS 反而发出 `platform="iOS"` 的 Chromium CH，比现在糟）。
- 必须落一条**回归断言**：iOS 设备 `sec-ch-ua*` 必须缺、`navigator.userAgentData` 必须 `undefined`；Android 设备 `sec-ch-ua` 主版本必须等于 UA 里的 Chrome 主版本，且 `navigator.userAgentData.brands` 与之相同。

### 4.3 驱动能力差异（决定「主浏览器 Chrome」必须选 nodriver）

| 能力 | nodriver | Playwright(chromium) | 依据 |
|---|---|---|---|
| 自定义 `sec-ch-ua` 家族 | 支持（`setUserAgentOverride.userAgentMetadata`） | **不支持**（只能给 `user_agent` 字符串） | **[代码]** `playwright_backend._context_kwargs:196-222` 无 metadata；**[实测]** Playwright+Android 发 `v="158"` 而 UA 写 `Chrome/138` |
| iOS 下「不发 CH」 | 天然（metadata=None） | **做不到**：仍发 `v="158"` + `platform="iOS"` + `mobile=?0` | **[实测]** |
| `Accept-Language` 精确控制 | 支持（`acceptLanguage` 去 q 列表，`nodriver_backend.py:591-601`） | 只给短值 `zh-CN` | **[实测]** nodriver `zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7` vs playwright `zh-CN` |
| `is_mobile` 语义 | `"Android" in ua`（`nodriver_backend.py:822`） | 同规则（`playwright_backend.py:211`） | **[代码]**（两条路径都把 iPhone 当 `mobile=false`） |

> **可直接抄的结论**：主浏览器 Chrome 的默认驱动必须是 **nodriver**；Playwright(chromium) 只能作为 Android 的回退，且回退时 UA-CH 必然错配（v0.3.0 发布说明 `docs/releases/v0.3.0-2026-11-23.md:110,262` 已记录同一现象，本节把它从「已知风险」升级为「驱动选型依据」）。

---

## 5. 三种路由策略对比与唯一建议

### 5.1 对比表

| 维度 | (A) 按设备族路由：iPhone→Firefox/Playwright，Android→Chrome/nodriver | (B) 单内核 Chrome + 全量 iOS 伪装补丁 | (C) 主浏览器 Chrome、iPhone 过滤/降权 |
|---|---|---|---|
| 指纹自洽性（iOS） | 与今天**完全一致**（零新增矛盾）；老账 5 条 | 4 条新增里 3 条可补，HTTP 层 2 条（`Sec-Fetch-*`）补不掉；老账 5 条照旧 | 同 (B)；若干脆不跑则 iOS 业务消失 |
| 指纹自洽性（Android） | **完全自洽**（实测头/JS/UA 三方对齐 138，只需修 1 处自伤） | 同 (A) | 同 (A) |
| 工程量 | 小：改 `select_engine` 的 auto 分支 + 收敛 `device_kernel_family` + 1 处 userAgentData 分支 + 注释 | **大**：iOS 分支重写 deviceMemory/chrome/oscpu/扩展表/GLSL + 包 `CSS.supports` + 造 `window.webkit` + 真机 Safari 基线采样（当前没有） | 中：过滤/降权逻辑 + 空池兜底 + 业务告知 |
| 回归风险 | 低（iOS 链路不动） | 高（iOS 链路全部重跑，每台设备进入「篡改态」） | 中（iOS 池被抽空后 20.09% 任务无处可跑或静默降质） |
| 对 20.09% iPhone 的影响 | 无变化（继续 Firefox） | 全部进入「新增 4 条矛盾、部分不可修」状态 | 业务缩水 20.09%，或等价于 (B) |
| 与「主浏览器统一」的偏离度 | **中**：Chrome 成为默认内核（79.91% 设备 + 所有新任务），Firefox 保留为 iOS 专用通道，「主力」语义成立 | 零偏离（单内核）但以不可修矛盾为代价 | 低偏离，但把技术问题转成业务损失 |
| 关键证据 | §3.2 新增/老账归类；§4.1 Android 实测自洽 | §3.1 `Sec-Fetch-*` 删不掉、`CSS.supports` 只能表面自洽 | 无技术收益 |

### 5.2 唯一建议：**选 (A)**

1. **Android 迁 Chromium 是纯收益**：实测头/JS/UA 三方在 `Chrome/138` 上完全对齐，`window.chrome`/`deviceMemory` 由「伪造」变「真实」，省掉一层伪装 **[实测]**。
2. **iOS 迁 Chromium 是纯成本**：4 条新增里 2 条（`Sec-Fetch-*`、`Accept` 形状）在 HTTP 层补不掉，另外 3 条老账（`CSS.supports`、`window.webkit`、字体）两个内核都躲不掉 —— 迁过去也不能让 iPhone 变「像 Safari」**[实测+常识]**。
3. **「主浏览器」的定义可以成立**：Chrome 成为默认/新装/新任务的内核，Firefox 只在「UA 声称 iOS」时按需启动。这与「Firefox 降级为可选/回退内核」不冲突，冲突的只是「单内核」这个更强的主张。

### 5.3 拒绝另两条的理由

- **拒绝 (B)**：为 497 台设备新增 4 条矛盾，其中 `Sec-Fetch-*`（Chromium 加头、Safari 不发）在 HTTP 层**删不掉**，`CSS.supports`/`window.webkit` 只能「表面自洽」（包装 `CSS.supports` 本身就是检测点）。工程量大、回归覆盖 iOS 全链路、**没有任何一条能把 iPhone 变真**。**[实测为主]**
- **拒绝 (C)**：不解决技术问题，只把 20.09% 排除。设备库里 qq 25.6%（177/692）、soul 34.1%（207/607）、wechat 22.7%（56/247）的 iPhone 占比都高于全局 20.09% **[实测计数]**，降权直接打击最依赖 iOS 的三个业务模式。

---

## 6. R4（BrowserScan 强制 Firefox）的处置

**建议：把 R4 从「按 URL 强制 Firefox」改为「按设备 UA 家族判定」，即 R4 并入 §2.3 第 1 条，作为站点规则删除。**

1. **R4 的真正自变量是设备族，不是站点。** BrowserScan 当年必须 Firefox，是因为当时**所有**设备都跑 Firefox（R1）；「BrowserScan 必须 Firefox」其实是「iOS 必须 Firefox」的近似。设备族一分流，URL 规则就变成「同一台 Android 设备访问 BrowserScan 被切 Firefox、访问别的站走 Chrome」——**同一设备在不同站点指纹不同，本身就是跨站可关联信号**，比它想规避的风险更糟。**[代码 + 推理，依据 `selector.py` R1-R5 表]**
2. **Android + Chromium 在 BrowserScan 类检测下更自洽**：实测 UA/头/JS 三方对齐；反观 Android + Firefox 是「Gecko 引擎 + Android Chrome UA」，family 矛盾结构性存在。**[实测 + 常识]**
3. **「BrowserScan 必须 Firefox」目前没有当期证据**：T1 已指出既有对照报告是在 `firefoxAvailable=false` 环境采集（`docs/reports/nodriver_fingerprint_compare_2026-11-24.json` 的 `firefoxAvailable: false`），v0.3.0 发布说明 §6.4 #1 也承认「本机无 Firefox 可执行文件，Firefox 行为由既有测试覆盖」。**没有同机基线的规则不该继续当硬约束。** **[代码/文档]**
4. **不建议「按需临时起 Firefox」**：为一个检测站再维护一条「双内核同时在场」的路径，成本高于收益；BrowserScan 的检测项（UA-CH、`window.chrome`、`deviceMemory`、WebGL、字体、`Sec-Fetch`）与 §3.1 完全重叠，**用同一套验收（§7）覆盖即可，不需要站点特判**。

**落地写法**：`selector.select_engine` 删除 `is_browserscan_url` 分支；`is_browserscan_url()` 保留但只用于日志/告警（「该站点为指纹检测站，建议用 Android 设备 + Chromium 自检」）。若 owner 坚持保留 R4，**最小保留形式**是「`is_browserscan_url` 且设备为 iOS → Firefox」（此时与 §2.3 第 1 条等价，属冗余规则，可留可删）。

---
## 7. 指纹不退化验收指标（可直接写成测试断言）

### 7.1 单元/契约级（pytest，不需要真浏览器）

| # | 断言 | 判据/落点 |
|---|---|---|
| A1 | `select_engine(engine="auto", firefox_available=False, …)`：iPhone UA → `(firefox, playwright)`；Android UA → `(chromium, nodriver)` | 新增 `tests/test_driver_selector.py` 用例，覆盖 §2.3 四条判定 |
| A2 | `Ruln.fingerprint_spoof_js(iOS_device)` **不含** `buildID`/`oscpu` 注入键；Android device 仍含 | 字符串断言（现状两者都含，A2 是修复后断言） |
| A3 | `build_fingerprint_profile(iOS)["glslVersion"]` 不再出现子串 `Chromium` | 修 `Ruln.py:832` |
| A4 | iOS profile 的 `webglSupportedExtensions` 非空且不含 `WEBGL_debug_shaders`（若决定补该轴） | 与 android 分支（`Ruln.py:896-927`）同构 |
| A5 | `_build_user_agent_metadata(iOS_record, ua, mobile=False, kernel_hints=None)` 返回 `None`（不抛错、不返回半空对象） | 固化 §4.2 兜底语义 |
| A6 | `_ua_client_hint_model("…Android 13; HarmonyOS; V2148A; …")` 不返回 `HarmonyOS` | 修 §4.1 次要 bug |
| A7 | `_screen_orientation(mobile=False, landscape=False).type_ == "portraitPrimary"`，并同步改 `tests/test_driver_nodriver.py:1116-1138` | 修 §1.3 被写成期望的 bug |
| A8 | `Ruln.wechatRulnAsync` 的 `add_init_script` 次数恒为 4，且顺序为 anti_debug → 删除表 → editGPU → fingerprint | 用 fake context 记录调用（防止后续插入改变顺序） |

### 7.2 真机对照级（复用 `scripts/fingerprint_driver_compare.py`，两内核各跑一次）

| # | 检查项 | 通过条件 |
|---|---|---|
| B1 | **同设备同内核可复现**：同一设备记录连跑 2 次（nodriver），19 个 `COMPARE_KEYS` 全部 same | 100%（脚本已输出 `comparison.status`） |
| B2 | **iOS 不退化**：iOS 设备在 Firefox 下的 19 维取值与迁移前基线逐项相等 | 逐项 diff = 0；`canvasHash`/`canvasDataUrlLength` 允许漂移（需在基线文件里显式标注） |
| B3 | **Android 不退化**：Android 设备在 Chromium 下 `userAgent`/`httpUserAgent`/`platform`/`maxTouchPoints`/`webgl*`/`canvas*`/`timeZone`/`webdriver`/`screen*`/`devicePixelRatio`/`language`/`hardwareConcurrency` 与设备记录一致 | 19/19 一致（对齐 v0.3.0 §10.5 口径） |
| B4 | **UA-CH 三方对齐（Android）**：`http.sec-ch-ua` 主版本 == UA 的 `Chrome/x` == `navigator.userAgentData.brands[Google Chrome].version` | 三项相等，且 `'userAgentData' in navigator === true` |
| B5 | **UA-CH 全缺（iOS）**：`sec-ch-ua`/`-mobile`/`-platform` 头全缺，且 `'userAgentData' in navigator === false` | 四条全真 |
| B6 | **Chromium 专属面清零（仅走 (B) 时需要）**：`'chrome' in window === false`、`'deviceMemory' in navigator === false`、`'oscpu' in navigator === false`、`'buildID' in navigator === false` | 四条全真 |
| B7 | **headless 与 headed 同设备同内核 19 维一致** | 差异为 0（脚本支持 `--headless/--headed`） |
| B8 | **代理不破形**：iOS + `http://` 代理（触发 R5 落到 Chromium）时，19 维必须与 B6 同样通过 | 不许「代理一开就露」 |
| B9 | **跨站一致**：同一设备访问两个不同域名，`navigator.*` 取样逐项相等 | diff = 0（用于验证 R4 删除后不再出现站点特判分叉） |

### 7.3 站点级冒烟（人工/半自动）

| # | 检查 | 通过条件 |
|---|---|---|
| C1 | BrowserScan（Android 设备 + Chromium/nodriver）：UA 与 UA-CH 不再报 `UserAgent is different` | 页面结论 + 截图留档 |
| C2 | BrowserScan（iOS 设备 + Firefox）：与迁移前同设备结论逐项一致 | 截图对比 |
| C3 | 微信落地页/客服站（`visit.*.cn` 类）在 iOS/Firefox 与 Android/Chromium 下都能进业务 iframe | 两次都到业务页 |
| C4 | `navigator.userAgentData` 在 Android 下可被页面 `getHighEntropyValues` 正常 resolve（不能只「存在」不「可用」） | Promise resolve 且字段非空 |

---

## 8. 风险与规避（本主题相关）

| 风险 | 触发条件 | 规避 |
|---|---|---|
| iOS 被误路由到 Chromium | 新增 iPhone 记录 UA 缺 `iPhone` 字样；或显式 `engine=chromium` | 判定同时看 UA 的 `iPhone/iPad/iPod` **与** `platform` 字段（§2.3 第 2 条兜底）；显式 chromium 时打 WARN |
| Chrome 版本升级改变 UA-CH 隐式行为 | 现依赖「metadata=None → 不发头」这一未文档化行为 | B5 写成真机断言，进 nightly（非每次提交） |
| `_read_kernel_client_hints` 被「修好」后 iOS 反而变差 | 有人把读取时机挪到导航后 | A5 断言锁死 iOS 返回 `None`；代码注释写清「有意为之」 |
| 删除原生属性被判定为篡改 | 走 (B) 时必然 | 本方案不走 (B) |
| Firefox 通道缺当期实测 | 本机 Firefox 首次真机对照尚未成功（§9 R6） | 把「Firefox 基线补测」列为 iOS 通道的**开工前置项**，不作为可选项 |
| 依赖 nodriver（AGPL-3.0） | 主浏览器改用 nodriver 后 AGPL 组件从「可选」变「默认链路」 | 沿用 v0.3.0 决策（`docs/releases/v0.3.0-2026-11-23.md:96-99`：接受 AGPL-3.0、随附 LICENSE、不 fork），但需在计划书发版衔接章节复核一次 |

---

## 9. 复跑记录与未复跑项

**环境**：macOS（Apple Silicon，宿主 WebGL 渲染器 `ANGLE (Apple, ANGLE Metal Renderer: Apple M1 Pro, Unspecified Version)`），`/Applications/Google Chrome.app` = **158.0.8127.36**，`playwright firefox` = `~/Library/Caches/ms-playwright/firefox-1509/…/Nightly.app`，venv = `.venv/bin/python`（playwright 1.58.0 / nodriver 0.50.8）。

**已复跑（2026-11-24，脚本全部写在 /tmp，未入库）**：

| # | 命令 | 结论 |
|---|---|---|
| R1 | `.venv/bin/python /tmp/fp_kernel_probe.py` | iPhone/微信 iPhone/Android 三种记录 × Chromium/nodriver；Firefox 首跑失败（`Executable doesn't exist at …firefox-1509…`） |
| R2 | `.venv/bin/python /tmp/fp_kernel_probe2.py` | iPhone Safari @ Chromium 的完整信号表（§3.1 主数据源）+ 无注入对照 |
| R3 | `.venv/bin/python /tmp/fp_kernel_probe3.py` | ⓐ `about:blank` vs `http://127.0.0.1` 的 `userAgentData` 可用性（证明 §4.2 兜底失效机理）；ⓑ Chromium/**playwright** 的 UA-CH 错配（`v=158` vs UA `Chrome/138`；iOS 仍发 `platform="iOS"`） |
| R4 | `.venv/bin/python /tmp/fp_kernel_probe4.py` | 无注入时 UA override 后的 `userAgentData`：iOS = 空对象（`brands=""`/`mobile=false`/`platform=""`），Android = 完全对齐 138（`platformVersion 13.0.0`、`model` 误取 `HarmonyOS`） |
| R5 | `.venv/bin/python -m playwright install firefox` | 安装 firefox-1509 成功；此后 `browser_paths.resolve_firefox_path('/Users/crymang/Works/KunKun')` 由 `None` 变为该路径 |
| R6 | `.venv/bin/python /tmp/fp_kernel_probe5.py`（A/B：Firefox/playwright vs Chromium/nodriver，同注入同设备） | **未取得结果**：Firefox 会话在导航/求值阶段挂起 >150s（残留 `firefox`/`plugin-container` 进程），脚本被超时截断、`/tmp/fp5.json` 为空。原因未定位（怀疑注入层某条语句在 Firefox 下导致页面脚本阻塞或 `wait_body_visible` 不满足）。→ **本文所有「Firefox 侧取值」均按 [代码] 或 [常识] 标注，没有一条写成 [实测]。** |

**未复跑项（明确声明）**：
1. **真机 iOS Safari / Android Chrome 基线**：本机无真机与远程调试链路 → §3.1 中「Safari 侧应有取值」一律标 [常识]。
2. **Firefox 内核的同机数值**：R6 失败 → §1.3、§3.2 中 Firefox 结论全部来自代码阅读。
3. **BrowserScan 站点级结论**：需网络与人工确认 → §6 判据只到「实测信号层」，不含站点打分。
4. **有头模式**：本文所有实测均为 `headless=True`（与产品默认一致）。

**复跑可复现的关键原始值（供复核）**：
- iPhone Safari UA / Chromium+nodriver：`hasUserAgentData=false`、`window.chrome` keys=`app,csi,loadTimes`、`deviceMemory=16`、`oscpu="Intel Mac OS X"`、`buildID="20181001000000"`、`webglVersion="WebGL 1.0"`、`glslVersion="WebGL GLSL ES 1.0 (OpenGL ES GLSL ES 1.0 Chromium)"`、`webglExtCount=39`、`canvasLen=6042`、`dpr=3`、`screen="390x844"`、`sec-ch-ua*=全缺`。
- Android（HuaweiBrowser UA，`Chrome/138.0.7204.180`）/ Chromium+nodriver：`sec-ch-ua="Chromium";v="138", "Google Chrome";v="138", "Not.A/Brand";v="99"`、`sec-ch-ua-mobile=?1`、`sec-ch-ua-platform="Android"`；无注入时 JS `brands` 同值、`fullVersionList` 全为 `138.0.7204.180`。
- `about:blank`：`isSecureContext=false`、`userAgentData` 缺失；`http://127.0.0.1`：`isSecureContext=true`、`brands=Chromium/158 | Not.A/Brand/24 | Google Chrome/158`。

---

## 10. 给主计划书的 5 条硬约束（可直接抄）

1. **主浏览器 = Chrome（nodriver 优先）**，但 `engine=auto` 的解析规则改为**按 OS 家族路由**（§2.3 表），不得改用「一刀切 Chromium」。
2. **iPhone 20.09%（497/2474）留在 Firefox/Playwright，不做全量 iOS 伪装补丁、不降权、不过滤**；Firefox 的定位从「主力内核」降为「iOS 专属通道 + 全局回退」。
3. **`Ruln.py:2166-2168` 的 `userAgentData` 删除必须按家族分支**（Safari 家族删、Chrome 家族保留），否则 Android 迁 Chromium 会自造「头有 JS 无」矛盾；顺带修 `_ua_client_hint_model` 的 `HarmonyOS` 误判。
4. **Playwright(chromium) 不能作为 iOS 的回退驱动**（会发 `v=158` + `platform="iOS"` 的 UA-CH，比 nodriver 的「全缺」糟得多）；只能作为 Android 的回退。
5. **R4（BrowserScan 强制 Firefox）按 §6 并入 UA 家族判定**，不再按 URL 特判；若无同机 Firefox 基线，「必须 Firefox」不作为硬约束。
