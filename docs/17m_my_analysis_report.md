# 17m.my 逆向分析报告

> **目标**：`http://17m.my`（重定向至 `https://u4n8zpe.hdcbip.com`）  
> **代理**：`st01.glorycloud.cn:50212`（长效 IP）  
> **分析时间**：2026-10-19  
> **分析工具**：静态 JS 源码提取 + REA MCP

---

## 一、网络拓扑与跳转链路

```
http://17m.my
  └─ 302 → https://u4n8zpe.hdcbip.com/?gid=c2ILgt1QKQv8bRQ0zTbQePEq&m=b
              └─ 200 OK → 前端 SPA（Vue 3 + Vite 打包）
```

- `17m.my` 域名仅是一个跳转中继，每次请求携带不同的 `gid` 和 `m` 参数
- 目标真实域名 `hdcbip.com`（Let's Encrypt 证书，90天有效期，频繁换域）
- Server: `nginx` via `Caddy` 反代

---

## 二、前端工程结构（Vite 打包）

| 文件 | 大小 | 说明 |
|------|------|------|
| `er6mpkw58-mOgToMiD.js` | 50KB | 主入口：Vue3 + Axios + Router |
| `cr6mpkw58-C-gvOAeA.js` | 235KB | **核心业务 Chunk（混淆）**：Chat SPA 完整逻辑 |
| `cr6mpkw58-DFjQ1ift.js` | 105KB | Vue Router、状态管理 |
| `cr6mpkw58-BxVTKY0e.js` | 43KB | Axios HTTP 库 |
| `cr6mpkw58-DAwwMJAW.js` | 30KB | Vant UI 组件库 |
| `cr6mpkw58-6nuOcVho.js` | 9.9KB | SHA256 加密工具 |
| `constid-js.js`（CDN） | 135KB | **鼎象（DingXiang）设备指纹 SDK** |

> [!IMPORTANT]
> 核心业务逻辑（`C-gvOAeA.js`）使用了 **JavaScript Obfuscator** 进行混淆，使用了字符串数组 + 位移校验 + 多重字符串解码（`_0x8119(idx, salt)` 模式）。`Soul` 等明文字符串**未出现**于代码，推断是因混淆字符串化或通过服务端 API 下发。

---

## 三、HTML 内联脚本检测逻辑（`index.html`）

### 3.1 Script 1：视口自救（跨域 iframe 场景）

```javascript
// ⭐ 2026-09-22 · P0 · viewport 自救 v3
(function(){
  try {
    if(window.self === window.top) return; // 直连场景不处理
    var pd = window.parent.document;
    // 注入或修正 parent 的 viewport meta
    var pvp = pd.querySelector('meta[name="viewport"]');
    var content = 'width=device-width,initial-scale=1,maximum-scale=1,...';
    if(!pvp) { /* 创建并追加 */ } else { pvp.setAttribute('content', content); }
  } catch(e) { /* 跨域静默 */ }
})();
```

**作用**：当页面被嵌入 `iframe`（如 Soul/微信内嵌 Webview）时，修正父 frame 的 viewport，防止缩放错乱。

---

### 3.2 Script 2：腾讯文档来源检测

```javascript
// ⭐ 2026-09-13 · P4 · tdoc 早期检测
(function(){
  try {
    var s = window.location.search || '', h = window.location.hash || '';
    var r = document.referrer || '';
    var q = (new URLSearchParams(s)).get('_src') === 'tdoc';
    var hp = h.indexOf('_src=tdoc') >= 0;
    var rp = /docs\.qq\.com/i.test(r);   // referrer = 腾讯文档
    if(q || hp || rp) {
      document.documentElement.className += ' is-tdoc';
      window.__isTdoc = 1;
    }
  } catch(e) {}
})();
```

**作用**：检测来源是否为腾讯文档（`docs.qq.com`），打上 `is-tdoc` CSS class，为后续 UI 分支做标记。

---

### 3.3 Script 3：⭐ 微信环境检测 + Referrer 伪造 + Console 禁用

```javascript
(function(){
  try {
    var _u = (navigator.userAgent || '').toLowerCase();
    // ① UA 检测：判断是否在微信内置浏览器
    if (!/micromessenger|wechat|weixin/.test(_u)) return;

    // ② Referrer 伪造：随机替换为大厂域名（绕过 referrer 风控）
    var _s = ['baidu','sina','qq','163','sohu','ifeng','jd','pinduoduo','taobao','weibo'];
    var _f = 'https://www.' + _s[Math.floor(Math.random() * _s.length)] + '.com/';
    try {
      Object.defineProperty(Document.prototype, 'referrer', {
        get: function(){ return _f; }, configurable: true
      });
    } catch (_e1) {
      try { Object.defineProperty(document, 'referrer', {
        get: function(){ return _f; }, configurable: true
      }); } catch (_e2) {}
    }

    // ③ Console 禁用（反调试，仅 debug=1 时豁免）
    if (location.search.indexOf('debug=1') >= 0) return;
    var _m = ['log','debug','info','warn','error','trace','table','dir',
              'group','groupEnd','time','timeEnd','count','assert'];
    var _n = function(){};
    for (var _i = 0; _i < _m.length; _i++) {
      try { if (window.console && typeof console[_m[_i]] === 'function') {
        console[_m[_i]] = _n;
      }} catch (_e) {}
    }
  } catch (_) {}
})();
```

**关键行为**：
1. 仅在微信 UA 下触发（`micromessenger|wechat|weixin`）
2. `document.referrer` 被 Object.defineProperty 劫持为大厂域名，规避平台风控
3. Console 全部置为空函数，防止逆向调试（`debug=1` 可绕过）

---

## 四、核心 JS 业务逻辑（`cr6mpkw58-C-gvOAeA.js`）

### 4.1 渠道类型枚举（`cardType`）

通过函数 `Nn(cardType)` 返回渠道名称字符串（已混淆，以下是逆向推断）：

| cardType 值 | 渠道 | UA 检测要求 |
|------------|------|------------|
| `0x1` (1) | 通用/直链 | 无限制 |
| `0x2` (2) | 不明 | 无限制 |
| `0x3` (3) | 微信公众号/文章 | 必须含 `micromessenger\|wechat\|weixin` |
| `0x4` (4) | 微信小程序/服务号 | 必须含 `micromessenger\|wechat\|weixin` |
| `0x5` (5) | QQ/QQ浏览器 | 必须含 `\bqq\b\|mqqbrowser`，且**不能**是微信 |
| `0x6` (6) | 不明（无需校验） | 无限制 |
| `0x7` (7) | 抖音/头条 | 必须含 `bytedancewebview\|toutiaomicroapp\|aweme\|douyin` |

---

### 4.2 ⭐ 核心 UA 环境检测函数 `Un(cardType, ua)`

```javascript
// 三个正则常量（明文，未混淆）
const Pn = /micromessenger|wechat|weixin/i;  // 微信系 UA 特征
const Dn = /\bqq\b|mqqbrowser/i;            // QQ系 UA 特征
const On = /bytedancewebview|toutiaomicroapp|aweme|douyin/i;  // 抖音/字节系

function Un(cardType, ua) {
  const type = Number(cardType) || 1;
  const uaLower = (ua || '').toLowerCase();

  // case 1, 2, 6：无需 UA 校验，直接放行
  if (type === 1 || type === 2 || type === 6)
    return { wrong: false, message: '' };

  const isWechat  = Pn.test(uaLower);
  const isQQ      = Dn.test(uaLower) && !isWechat;  // QQ且非微信
  const isBytedance = On.test(uaLower);

  switch (type) {
    case 3:
    case 4:
      // 微信渠道 → UA 必须包含微信特征
      if (!isWechat) return fail('请使用微信打开', 'type:' + type);
      break;
    case 5:
      // QQ渠道 → UA 必须包含QQ特征（非微信）
      if (!isQQ) return fail('请使用QQ打开', 'type:' + type);
      break;
    case 7:
      // 抖音渠道 → UA 必须包含字节/抖音特征
      if (!isBytedance) return fail('请使用抖音打开', 'type:' + type);
      break;
    default:
      return { wrong: false, message: '' };
  }
  return { wrong: false, message: '' };
}

function fail(message, reason) {
  return { wrong: true, message: message, reason: reason };
}
```

> [!NOTE]
> `wrong: true` 时，上层 `_0x414043`（computed）会将 `wrongApp: 1` 上报给统计接口，并终止 chat 会话启动流程，展示错误提示页。

---

### 4.3 UA 来源优先级（`outerUA` 机制）

UA 检测使用的 `ua` 参数**不一定**是 `navigator.userAgent`。系统存在 `outerUA` 注入机制：

```javascript
// 主入口 (er6mpkw58-mOgToMiD.js) 中的 postMessage 监听
window.addEventListener('message', (e) => {
  const t = e.data;
  if (!t.type) return;
  const session = useSessionStore();
  switch (t.type) {
    case 'traceContext':
      // 父 frame 注入 traceId + token + fanDevice
      session.applyTraceContext({ traceId: t.traceId, token: t.token });
      if (t.fanDevice) window.__ENTRY_FAN_DEVICE__ = t.fanDevice;
      break;
    case 'outerUserAgent':
      // 父 frame 注入真实的 UA（绕过 iframe 内 navigator.userAgent 的限制）
      if (t.ua) {
        session.setOuterUA(t.ua);
        window.__OUTER_UA__ = t.ua;
      }
      break;
  }
});

// 子 frame 主动请求 outerUA
const bridge = {
  requestOuterUA() { parent.postMessage({ type: 'requestOuterUA' }, '*'); }
};
```

**UA 来源优先级**（在 `_0x414043` computed 中）：
```javascript
const ua = sessionData.outerUA  // 1️⃣ 父 frame 注入的真实 UA（最高优先）
         || navigator.userAgent; // 2️⃣ 当前页面自身的 navigator.userAgent（兜底）
```

> [!IMPORTANT]
> 这意味着：当页面被 Soul / 微信 / 抖音 等 APP 以 **iframe** 嵌套时，父 frame（kali-entry-wechat）会通过 `postMessage` 将外层 APP 的真实 UA 注入进来，确保 UA 检测准确。

---

### 4.4 wrongApp 状态上报流程

```javascript
// 渠道校验 computed
const _0x414043 = computed(() => {
  if (!sessionData.cardConfig) return { wrong: false, message: '' };
  const cardType = sessionData.cardConfig.type;  // 从服务端 /portal/init 返回
  const ua = sessionData.outerUA || navigator.userAgent;
  return Un(cardType, ua);  // 调用核心检测函数
});

// 入口检测（onMounted）
if (isClosed || isLimitReached || isInvalidLink || _0x414043.value.wrong) {
  // 上报统计（wrongApp 字段）
  analytics.emit('blocked', {
    closed:   isClosed   ? 1 : 0,
    limit:    isLimitReached ? 1 : 0,
    invalid:  isInvalidLink  ? 1 : 0,
    wrongApp: _0x414043.value.wrong ? 1 : 0,  // ← Soul/错误APP
  });
  return; // 中断启动，显示错误页
}
```

---

### 4.5 鼎象设备指纹（`constid-js`）

```html
<script src="https://cdn.dingxiang-inc.com/ctu-group/constid-js/index.js" async defer></script>
```

在 visit 上报时，会携带 `dxToken` 字段：

```javascript
await postVisit({
  token,
  deviceId,
  visitName,
  userAgent: session.outerUA || navigator.userAgent,
  networkType,       // 通过 NetworkInformation API 或 UA 解析
  clientIp,          // 通过 /portal/n 接口获取
  isProxyIp,         // IP 归属风控
  isNotChinaIp,      // 非中国 IP 标记
  dxToken,           // 鼎象设备指纹 token
});
```

上报接口为 `POST /work/api/portal/v?token=...&deviceId=...&visitName=...&userAgent=...&...`（参数拼接到 URL，body 可选加密）。

---

## 五、API 接口清单

| 接口 | 方法 | 说明 |
|------|------|------|
| `GET /work/api/portal/init?sc={shortCode}` | GET | 用 shortCode 初始化，返回 token（需通过人机验证） |
| `GET /work/api/portal/init?token={token}` | GET | 用 token 初始化，返回卡片配置（含 cardType） |
| `GET /work/api/portal/preset?token={token}` | GET | 获取预设内容 |
| `GET /work/api/portal/q?token={token}` | GET | 消息队列查询 |
| `GET /work/api/portal/tt?token={token}` | GET | 未知（可能是 trace） |
| `GET /work/api/portal/n?token={token}` | GET | 获取客户端 IP 归属 |
| `POST /work/api/portal/v{params}` | GET/POST | **访问上报**（visit，含 UA、IP、dxToken） |
| `POST /work/api/portal/u` | POST | 用户发送消息 |
| `POST /work/api/portal/d` | POST | 下载/点击事件 |
| `POST /work/api/landing/chat-error` | POST | 前端错误上报 |
| `POST /u/captcha/issue` | POST | 验证码下发 |
| `POST /u/captcha/verify` | POST | 验证码校验 |

---

## 六、Soul 浏览器环境检测分析

> [!WARNING]
> **关键结论**：本站代码中**没有对 Soul APP 的专项明文字符串检测**（未找到 `soul`、`SoulApp`、`soul_browser` 等关键词）。

Soul 的判断是**通过 cardType 渠道机制间接实现**的，逻辑如下：

### Soul 落地页的架构推断

```
Soul APP 内嵌 Webview
  └─ kali-entry-* (父 frame / Layer 0)  ← 由 17m.my 跳转到此
       └─ postMessage 注入: {
            type: 'traceContext',
            traceId: ...,
            token: ...,
            fanDevice: {  // Soul 设备信息
              platform: 'soul',
              ...
            }
          }
       └─ postMessage 注入: {
            type: 'outerUserAgent',
            ua: 'Soul App UA string'
          }
       └─ chat SPA iframe (Layer 1 = u4n8zpe.hdcbip.com)
            └─ 接收 outerUA → 校验 cardType → 启动 chat
```

### Soul 不是 cardType 直接识别的原因

1. Soul 的 `cardType` 很可能是 `1`（通用）或 `2`（不明），**UA 校验被跳过**
2. Soul 设备信息通过 `__ENTRY_FAN_DEVICE__` 全局变量传入，不影响 UA 渠道校验
3. Soul 环境识别可能在**服务端** `/portal/init` 接口处完成（根据 `gid` 或 HTTP Headers 判断来源）

### Soul Webview 的 UA 特征（外部已知）

Soul Android Webview 的 UA 通常包含：
```
Mozilla/5.0 (Linux; Android ...) ... SoulApp/... Mobile Safari/537.36
```

由于 `Un()` 函数的 case 中没有 `soul` 正则，说明：
- **Soul 渠道不做 UA 限制**（cardType=1 或 2），任意 UA 均可通过
- 或者 Soul 的限制放在了**服务端校验**层面（referrer、IP 等）

---

## 七、安全机制汇总

| 机制 | 描述 | 对抗方法 |
|------|------|---------|
| **UA 渠道校验** | `Un(cardType, ua)` 正则检测 | 伪造对应 APP 的 UA |
| **Referrer 伪造** | 微信环境下随机伪造大厂 referrer | 已自动伪造，无需处理 |
| **Console 禁用** | 微信内置浏览器禁止 console | URL 加 `?debug=1` 恢复 |
| **鼎象设备指纹** | `constid-js.js` 采集设备特征 | 需要注入一致的 dxToken |
| **人机验证** | `/portal/init` 前需完成验证 | AI 视觉验证码（`/u/ai-verify/*`） |
| **IP 风控** | `isProxyIp`、`isNotChinaIp` 上报 | 使用长效住宅 IP（本次已用） |
| **outerUA 机制** | postMessage 父 frame 注入真实 UA | 需模拟 iframe 通信 |
| **JS 混淆** | `_0x8119` 字符串数组混淆 | 需要运行时解码 |

---

## 八、对 KunKun 的绕过建议

### 8.1 UA 伪造策略

根据目标卡片的 `cardType`，选择对应 UA：

```python
CARDTYPE_UA = {
    1: "Mozilla/5.0 (iPhone; ...) Mobile/15E148",  # 通用，随意
    3: "Mozilla/5.0 ... MicroMessenger/8.0.50 ...",  # 微信公众号
    4: "Mozilla/5.0 ... MicroMessenger/8.0.50 ...",  # 微信服务号
    5: "Mozilla/5.0 ... QQ/8.9.85.12345 ...",        # QQ
    7: "Mozilla/5.0 ... BytedanceWebview/d8a...",    # 抖音
}
```

### 8.2 Soul 渠道处理

- Soul 落地页 cardType 为 1 或 2，**无需特殊 UA**
- 需要模拟 postMessage iframe 通信机制注入 `outerUA` 和 `fanDevice`
- 或直接以 Playwright 打开，让 JS 自然执行 `requestOuterUA()`

### 8.3 关键全局变量注入

```javascript
// 在页面加载前注入（或通过 Playwright addInitScript）
window.__OUTER_UA__ = "目标 APP 的真实 UA";
window.__ENTRY_FAN_DEVICE__ = {
    platform: 'soul',  // 或 wechat / qq 等
    // ... 其他 Soul 设备字段
};
```

---

## 九、关键文件路径

| 文件 | 路径 |
|------|------|
| 主入口 JS | `/tmp/17m_files/er6mpkw58-mOgToMiD.js` |
| 核心业务 JS（混淆） | `/tmp/17m_files/cr6mpkw58-C-gvOAeA.js` |
| 抓取的 HTML | `/tmp/17m_index.html` |
| 鼎象指纹 SDK | `/tmp/17m_files/constid-js.js` |
