# 设备实例 · CDP 接入指南

> 2026-11-26 · 对应需求 [2026-11-26-kunkun-ai-instance-cdp-requirements.md](../plans/2026-11-26-kunkun-ai-instance-cdp-requirements.md) §4.2 / §4.3 / §5 / §7
> 读者：要让 AI（或脚本）**自己操控浏览器**的工程师。只想跑一次扫码任务请看 [kunkun-ai-skill.md](kunkun-ai-skill.md)。
> 一句话口径：**实例驱动固定 `engine=chromium` / `driver=nodriver`**；Playwright、Puppeteer、chrome-remote-interface、chrome-devtools-mcp 都只是**外部 CDP 客户端**，不是驱动。

---

## 0. 30 秒总览

```text
POST /api/v1/instances?wait=5      → instance_id（status=ready）
        │
        ├─ GET /api/v1/instances/{id}/cdp   → ws_url（带 ticket）+ discovery_url（票据基址）
        │        │
        │        └─ 外部 CDP 客户端连上去：Playwright / Puppeteer / chrome-remote-interface / chrome-devtools-mcp
        │
        ├─ POST /api/v1/instances/{id}/actions      → 9 种语义动作（不接 CDP 也能点）
        ├─ POST /api/v1/instances/{id}/screenshot   → base64 截图
        └─ GET  /api/v1/instances/{id}/events       → SSE：status / frame / action / closed（观察台光标）
        │
DELETE /api/v1/instances/{id}      → closed（票据立刻失效、浏览器退出）
```

状态机：`preparing → ready → closing → closed`；异常 `failed`，超时 `expired`。**`ready` 之前连 CDP 会被驳回**（`409 instance_not_ready`）。

| 能力 | 端点 | scope |
|---|---|---|
| 创建 / 释放 / 续命 / 语义动作 | `POST /instances`、`DELETE /instances/{id}`、`POST /instances/{id}/keepalive`、`POST /instances/{id}/actions` | `instances:write` |
| 列表 / 详情 / 截图 / 动作历史 / 事件流 | `GET /instances`、`GET /instances/{id}`、`POST /instances/{id}/screenshot`、`GET /instances/{id}/actions`、`GET /instances/{id}/events` | `instances:read` |
| CDP 地址 / 发现端点 / ws 中转 / 租约 | `GET /instances/{id}/cdp`、`/cdp/json/*`、`/cdp/t/{ticket}/json/*`、`WS /cdp/ws`、`POST\|DELETE /instances/{id}/lease` | `instances:cdp` |

统一响应信封：`{"code":0,"message":"ok","err_code":null,"data":{...},"request_id":"req_..."}`。
成功判 `code==0`；失败判 `err_code` + `data.hint` + `data.retriable` + `data.fields[]`。

---

## 1. 前置：服务、token、能力自检

```bash
cd ~/Works/KunKun
uv run python main.py --api-serve --port 8787     # 默认只监听 127.0.0.1

export BASE=http://127.0.0.1:8787
export TOKEN=$(cat api_data/api_token.txt)        # 首启生成的 admin token（权限 600）
```

**给 AI 单独签发子 token**（不要把你的 admin token 交给 AI）：

```bash
curl -s -X POST "$BASE/api/v1/admin/tokens" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"name":"agent-browser","scopes":["instances:read","instances:write","instances:cdp","devices:read"]}'
# data.token（kk_...）明文只返回这一次
```

scopes：`instances:read`（列表/详情/截图/动作历史/事件流）、`instances:write`（创建/释放/续命/语义动作）、`instances:cdp`（取票据与连 CDP）；`read` 蕴含 `instances:read`，`admin` 蕴含全部。

**先看能力再动手**（AI 不需要读文档就能判断边界）：

```bash
curl -s "$BASE/healthz" | python3 -m json.tool
# data.ready=true；data.instances={"active":0,"max_instances":2,"relay_available":true,...}

curl -s -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/capabilities" | python3 -m json.tool
# feature_flags.instances / feature_flags.cdp = true
# limits.max_instances=2、instance_token_limit=1、instance_ttl_seconds=900、
# limits.instance_idle_seconds=300、limits.instance_max_connections=4
# cdp.protocol="1.3"、cdp.transports=["relay","direct"]
```

`relay_available=false` 或 `feature_flags.instances=false` 时不要建实例：所有 CDP 连接会落到 `instance_not_ready`。

---

## 2. 创建实例

### 2.1 最小请求（同步等就绪）

```bash
curl -s -X POST "$BASE/api/v1/instances?wait=5" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"device":{"mode":"wechat"}}' | python3 -m json.tool
```

- `?wait=0`（默认）：`202`，`data.status=preparing`，之后用 `GET /instances/{id}` 轮询到 `ready`（本机实测 0.9-1.0s，p50 ≤ 8s）。
- `?wait=5`（0-30）：`200`，`message` = 最终状态；到点仍未就绪也返回 `200` + 当前 `status`，继续轮询即可。
- `dry_run=true`：`200`，只返回设备摘要与启动计划（`status=planned`、`instance_id=null`），**不启动 Chrome、不占配额**。

### 2.2 完整请求

```bash
curl -s -X POST "$BASE/api/v1/instances?wait=8" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: agent-20261126-001' \
  -d '{
    "device": {"mode": "wechat", "id": null, "android_ratio": 0.5, "seed": 7},
    "proxy": {"endpoint": "socks5://1.2.3.4:1080", "test_connectivity": true},
    "browser": {"engine": "chromium", "headless": true, "profile": "ephemeral",
                "locale": "zh-CN", "navigation_timeout_ms": 120000},
    "cdp": {"mode": "relay", "role": "controller", "ticket_ttl_seconds": 600},
    "overlay": {"mode": "viewer", "label": "AI", "show_input": false},
    "ttl_seconds": 900,
    "idle_timeout_seconds": 300,
    "tags": {"agent": "reviewer-1"}
  }' | python3 -m json.tool
```

| 字段 | 取值 | 说明 |
|---|---|---|
| `device.mode` | `wechat` / `browser` / `qq` / `soul` | 必填；决定用哪个设备池 |
| `device.id` | `dev_wechat_android_0042` 这类 | 省略 = 从该池随机取样；`seed` 可复现 |
| `proxy.endpoint` | `ip:port` 或 `scheme://host:port` | 实例独占，不继承系统代理；失败不降级直连 |
| `browser.engine` | 只能 `chromium` | 传别的值 `422 invalid_spec` |
| `browser.profile` | `ephemeral`（默认）/ `persist` | persist 见 §8.3 |
| `browser.headless` | `true` / `false` | 有头时按设备视口开窗并置顶 |
| `cdp.mode` | `relay`（默认）/ `direct` | direct 是调试模式，见 §7.6 |
| `cdp.role` | `controller` / `observer` | 该实例票据默认角色 |
| `overlay.mode` | `viewer` / `page` / `off` | 光标呈现，见 §6.3 |
| `ttl_seconds` | 30-7200（默认 900） | 硬存活上限；到期 `expired` |
| `idle_timeout_seconds` | 0-7200（默认 300；0=关闭空闲回收） | 空闲回收 |
| `dry_run` | `true` / `false` | 只出计划 |

### 2.3 响应要点

```json
{
  "code": 0, "message": "ready", "err_code": null, "request_id": "req_9f1a2b3c4d5e",
  "data": {
    "instance_id": "ins_01jg8xk2ab",
    "status": "ready",
    "engine": "chromium",
    "driver": "nodriver",
    "headless": true,
    "mode": "wechat",
    "device": {"device_id": "dev_wechat_android_0042", "model": "PLS120", "platform": "Android",
               "os_version": "16", "user_agent": "Mozilla/5.0 (Linux; Android 16; PLS120 ...",
               "viewport": {"width": 393, "height": 873, "dpr": 2.75}},
    "profile": {"mode": "ephemeral", "key": null},
    "proxy": {"configured": true, "digest": "1f3c9a0b7d2e"},
    "cdp": {"mode": "relay", "role": "controller", "protocol": "1.3",
            "http_url": "http://127.0.0.1:8787/api/v1/instances/ins_01jg8xk2ab/cdp",
            "discovery_url": "http://127.0.0.1:8787/api/v1/instances/ins_01jg8xk2ab/cdp/t/tk_xxx",
            "ws_url": "ws://127.0.0.1:8787/api/v1/instances/ins_01jg8xk2ab/cdp/ws?ticket=tk_xxx&role=controller",
            "ticket": "tk_xxx",
            "ticket_expires_at": "2026-11-26T10:22:03+08:00"},
    "overlay": {"mode": "viewer", "label": "AI", "show_input": false},
    "stats": {"frames": 0, "actions": 0, "messages_in": 0, "messages_out": 0},
    "created_at": "2026-11-26T10:12:03+08:00",
    "ready_at": "2026-11-26T10:12:04+08:00",
    "expires_at": "2026-11-26T10:27:03+08:00",
    "links": {"self": "/api/v1/instances/ins_01jg8xk2ab",
              "events": "/api/v1/instances/ins_01jg8xk2ab/events",
              "screenshot": "/api/v1/instances/ins_01jg8xk2ab/screenshot",
              "actions": "/api/v1/instances/ins_01jg8xk2ab/actions",
              "cdp": "/api/v1/instances/ins_01jg8xk2ab/cdp"}
  }
}
```

- **创建响应是唯一带票据明文的视图**（与 `GET /cdp` 一样）；列表与详情只有 `ticket_available`。
- 就绪定义：Chrome 已启动、指纹与 UA 已下发、`about:blank` 可访问、relay 已连上、票据已签发。连上后 `navigator.userAgent` 与设备记录逐字一致、`navigator.webdriver === false`。
- 幂等：同 `Idempotency-Key` + 同请求体（10 分钟内）返回同一实例，`data.replayed=true`，不会起第二个 Chrome。

---

## 3. 取 CDP 地址与票据

```bash
IID=ins_01jg8xk2ab

# 取（或复用）票据：这是 AI 侧拿票据的唯一正确入口
curl -s -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/instances/$IID/cdp" | python3 -m json.tool

# 立刻轮换（旧票据立即作废，旧连接不受影响）
curl -s -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/instances/$IID/cdp?rotate=true" | python3 -m json.tool

# 要一张 observer 票据（只读旁观，不会抢 controller 租约）
curl -s -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/instances/$IID/cdp?role=observer" | python3 -m json.tool
```

响应 `data`：`{instance_id, status, cdp:{mode,role,protocol,http_url,discovery_url,ws_url,ticket,ticket_expires_at}}`。
`status != ready` 时 `409 instance_not_ready`；终态时 `410 instance_gone`。

**票据规则**

| 项 | 值 |
|---|---|
| 默认有效期 | 600s（10 分钟）；实例级 `cdp.ticket_ttl_seconds` 可设 30-3600，服务默认可用 `KUNKUN_API_INSTANCE_TICKET_TTL` 改 |
| 存储 | 32 字节随机，库里只存 hash；constant-time 比较 |
| 吊销 | 实例关闭 / 过期 / 崩溃即失效；`rotate=true` 立刻作废旧票据 |
| 回显 | 只出现在**创建响应**与 `GET /cdp`；列表/详情/日志都不回显（`/cdp/t/{ticket}` 访问日志按路径段脱敏） |
| 与 token 的关系 | 票据 ≠ API token：换 token 不影响已建实例；关实例会吊销票据 |

**三种鉴权形态**

| 场景 | 怎么带凭证 | 说明 |
|---|---|---|
| WebSocket | `?ticket=tk_xxx` | 浏览器 WebSocket 不能自定义头，所以票据走查询参数 |
| WebSocket（无票据） | `Authorization: Bearer kk_...` | 需要 `instances:cdp` 或 `admin` scope；API token 只走 Header，不进 URL |
| HTTP 发现 | Header，或路径段 `/cdp/t/{ticket}/json/version` | 路径票据版供只吃 base URL 的客户端 |

> 票据是短时凭据：**不要写进仓库、日志、截图或聊天记录**；也不要把它拼进给用户的 URL。

---

## 4. 五段可复制示例

统一准备（下面四段都假设这两个变量已就绪）：

```bash
export BASE=http://127.0.0.1:8787
export TOKEN=$(cat api_data/api_token.txt)

IID=$(curl -s -X POST "$BASE/api/v1/instances?wait=10" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"device":{"mode":"wechat"}}' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["instance_id"])')
CDP=$(curl -s -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/instances/$IID/cdp")
WS=$(echo "$CDP"  | python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["cdp"]["ws_url"])')
DISC=$(echo "$CDP" | python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["cdp"]["discovery_url"])')
echo "instance_id=$IID"
echo "ws_url=$WS"          # 含 ticket，别外传
echo "discovery_url=$DISC" # 票据基址，给只吃 baseURL 的客户端
```

### 4.0 客户端兼容矩阵（2026-11-26 实测）

环境：macOS · Chrome 158.0.8127.37 · Playwright 1.58.0 · puppeteer-core 25.19.0 · chrome-devtools-mcp 1.14.0 · chrome-remote-interface latest · Node 26.13.1。各段代码本身就是复现脚本。

| 客户端 | 握手方式 | 状态 | 实测 |
|---|---|---|---|
| curl（纯 REST） | `/cdp/json/*` + `/actions` + `/screenshot` | ✅ 通过 | 语义动作、截图、动作历史、事件流全部 200 |
| Playwright | `connect_over_cdp(ws_url)` | ✅ 通过 | 1 context / 1 page（主标签）、UA 逐字一致、`navigator.webdriver=False`、click/evaluate/screenshot 通过；`add_init_script` 已放行并记脚本审计（§7.2） |
| Puppeteer | `connect({browserWSEndpoint})` / `{browserURL}` | ✅ 通过 | `connect` **12-29ms**、`pages()=1`、goto/click/evaluate/screenshot 全通过；默认配置，不需要开 admin 白名单 |
| chrome-devtools-mcp | `--browserUrl <discovery_url>` | ✅ 通过 | 1.14.0：initialize **~420ms**、`tools/list` **33** 个、`list_pages`/`navigate_page`/`take_snapshot`/`take_screenshot` 全部成功 |
| chrome-remote-interface | `CDP({target: ws_url, local: true})` + `sessionId` | ✅ 通过 | 必须 `local: true`（relay 无 `/json/protocol`），页域命令必须带 sessionId（§4.4） |

> 五个客户端都能用。不想接 CDP 就直接走 REST 语义动作（§5）。
>
> **为什么 Puppeteer 能连**：Chrome 158 把页面挂在 `tab` 子目标下，Puppeteer 25 的浏览器级 `Target.setAutoAttach` 会显式「排除 page、只订阅 tab」；relay 对客户端**隐藏 tab 目标**，并把客户端 `setAutoAttach`/`setDiscoverTargets` 里的「排除 page」过滤器改写成「排除 tab」，让页面直接在浏览器级 attach（等价老版 Chrome 语义）。所以 Puppeteer 的 tab 等待立即收敛，锚点 tab 仍然不可见。

### 4.1 curl：确认端点 + 语义动作 + 截图（完全不接 CDP）

```bash
# Chrome 形状的发现端点（Bearer）：Browser / Protocol-Version / webSocketDebuggerUrl
curl -s -H "Authorization: Bearer $TOKEN" \
  "$BASE/api/v1/instances/$IID/cdp/json/version" | python3 -m json.tool

# 目标列表：Chrome 形状的静态快照（只有主标签，title/url 固定 about:blank，附 deviceWidth/Height/ScaleFactor）
# 真实页面状态请用 /actions 的 evaluate 或 /screenshot，不要指望这里更新 url
curl -s -H "Authorization: Bearer $TOKEN" \
  "$BASE/api/v1/instances/$IID/cdp/json/list" | python3 -m json.tool

# 导航 → 点击 → 取值：全部走语义动作，不用写 CDP 客户端
curl -s -X POST "$BASE/api/v1/instances/$IID/actions" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"action":"navigate","url":"https://example.com/","wait_until":"domcontentloaded"}' | python3 -m json.tool

# 取页面状态（放在点击之前：点击可能触发导航，导航中的 evaluate 可能撞上已销毁的上下文）
curl -s -X POST "$BASE/api/v1/instances/$IID/actions" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"action":"evaluate","expression":"document.title"}' | python3 -m json.tool

# 点第一个链接（selector 命不中就改成你自己页面的选择器；也可以直接给 x/y）
curl -s -X POST "$BASE/api/v1/instances/$IID/actions" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"action":"click","selector":"a","label":"点击首页链接"}' | python3 -m json.tool

# 截图（base64，不带 data: 前缀）
curl -s -X POST "$BASE/api/v1/instances/$IID/screenshot" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"format":"jpeg","quality":70}' \
  | python3 -c 'import base64,json,sys; d=json.load(sys.stdin)["data"]; open("/tmp/ins.jpg","wb").write(base64.b64decode(d["image_base64"])); print(d["width"], d["height"], d["bytes"])'
```

### 4.2 Python（Playwright，`connect_over_cdp`）

```python
# pip install playwright（不需要 playwright install：这里只当 CDP 客户端用）
import os
from playwright.sync_api import sync_playwright

WS = os.environ["WS"]  # 形如 ws://127.0.0.1:8787/api/v1/instances/ins_x/cdp/ws?ticket=tk_y&role=controller

with sync_playwright() as p:
    browser = p.chromium.connect_over_cdp(WS)
    ctx = browser.contexts[0]                 # relay 只暴露主标签
    page = ctx.pages[0] if ctx.pages else ctx.new_page()
    page.goto("https://example.com/", wait_until="domcontentloaded")
    page.mouse.move(120, 240)
    page.mouse.click(120, 240)                # 观察台会画光标 + 涟漪
    page.fill("input[name=q]", "kunkun")      # 真实输入（isTrusted=true）
    print("title:", page.title())
    print("ua:", page.evaluate("navigator.userAgent"))       # 与设备记录逐字一致
    print("webdriver:", page.evaluate("navigator.webdriver"))  # False
    browser.close()                            # 只断开 relay 连接，实例仍 ready
```

> **`page.add_init_script` / `context.add_init_script` 现在默认放行**：Playwright 与 Puppeteer 连上后都会用 `Page.addScriptToEvaluateOnNewDocument` 安装各自的 utility script（Puppeteer 还会在 connect 阶段同步等待它），所以该方法不再需要 admin 白名单；每次调用会落一条 `kind=script` 的 `instance.action`（只存摘要，不回显脚本内容，见 §7.2）。指纹类 CDP 方法仍然硬拦（§7.1）。

### 4.3 Node（Puppeteer）— 已验证（connect 12-29ms，`pages()=1`）

puppeteer-core 25.19.0 实测：`connect({browserWSEndpoint})` **12ms**、`connect({browserURL})` **17ms**；`browser.pages()` 返回 1 个主标签，goto / click / evaluate / screenshot 全部通过。**默认配置即可，不需要开 admin 白名单。**

```js
// npm i puppeteer-core
const puppeteer = require('puppeteer-core');

const WS = process.env.WS;        // 含 ticket 的 ws 地址
const DISC = process.env.DISC;    // 票据基址：http://127.0.0.1:8787/api/v1/instances/ins_x/cdp/t/tk_y

// 方式 A：直接给 ws（ticket 已在查询参数里）
const browser = await puppeteer.connect({ browserWSEndpoint: WS, defaultViewport: null });
// 方式 B：只给 base URL（Puppeteer 会自己请求 <DISC>/json/version 拿 webSocketDebuggerUrl）
// const browser = await puppeteer.connect({ browserURL: DISC, defaultViewport: null });

const pages = await browser.pages();
const page = pages[0];
await page.goto('https://example.com/', { waitUntil: 'domcontentloaded' });
await page.mouse.click(120, 240);
console.log('title:', await page.title());
console.log('ua:', await page.evaluate(() => navigator.userAgent));
await browser.disconnect();       // 只断连接，不关实例
```

`defaultViewport: null` 很关键：不设它 Puppeteer 会用自己默认的 800×600 覆盖视口（这正是「坐标对不上」的常见原因）。

- `page.evaluateOnNewDocument(fn)` / `page.addScriptTag()` 现在都能用（走 `Page.addScriptToEvaluateOnNewDocument`，每次记一条 `kind=script` 动作）。
- **多标签已知边界**（P1 开关打开时）：`browser.newPage()` 之后再去点「原先那个页面」会超时——直接连 Chrome 调试端口（绕开 relay）同样复现，属 Puppeteer/Chrome 的背景标签行为，不是 relay 限制；新标签自身的 evaluate / screenshot 正常。Playwright 路径没有这个问题。

### 4.4 Node（chrome-remote-interface）— 已验证（`local: true` + sessionId）

两个硬要求（都是实测踩出来的）：

1. **`local: true`**：relay 不提供 `/json/protocol`（那是 Chrome 的端点），不传这个参数 CRI 会去 `http://<host>:<port>/json/protocol` 抓协议表 → 收到 `404 not_found`；
2. **页域命令带 sessionId**：relay 暴露的是**浏览器级** ws（与真实 Chrome 的 `/devtools/browser/...` 同性质），`Page.*` / `Runtime.*` / `Input.*` 必须先 `Target.attachToTarget({flatten:true})` 拿 session；直接 `client.Page.enable()` 会被 Chrome 回 `'Page.enable' wasn't found`。

```js
// npm i chrome-remote-interface
const CDP = require('chrome-remote-interface');

const WS = process.env.WS;   // 含 ticket 的 ws 地址

const client = await CDP({ target: WS, local: true });   // ← local: true 必须
try {
  // 1) 找主标签并 attach（flatten 才会返回 sessionId）
  await client.Target.setDiscoverTargets({ discover: true });
  const { targetInfos } = await client.Target.getTargets();
  const page = targetInfos.find((t) => t.type === 'page');
  const { sessionId } = await client.Target.attachToTarget({ targetId: page.targetId, flatten: true });
  const send = (method, params = {}) => client.send(method, params, sessionId);

  // 2) 页域命令全部带 sessionId
  await send('Page.enable');
  await send('Page.navigate', { url: 'https://example.com/' });
  await new Promise((resolve) => setTimeout(resolve, 1500));   // 或监听 Page.loadEventFired
  const title = await send('Runtime.evaluate', { expression: 'document.title', returnByValue: true });
  console.log('title:', title.result.value);

  // 3) 真实输入（观察台会画光标 + 涟漪）
  await send('Input.dispatchMouseEvent', { type: 'mousePressed', x: 120, y: 240, button: 'left', clickCount: 1 });
  await send('Input.dispatchMouseEvent', { type: 'mouseReleased', x: 120, y: 240, button: 'left', clickCount: 1 });

  // 4) 策略：指纹类方法回 -32601，连接不断
  try {
    await send('Emulation.setUserAgentOverride', { userAgent: 'curl/8' });
    console.log('policy: NOT BLOCKED（不该出现）');
  } catch (err) {
    const error = (err.response && err.response.error) || {};
    console.log('policy:', error.code, error.data && error.data.err_code, error.data && error.data.method);
    // → -32601 cdp_policy_denied Emulation.setUserAgentOverride
  }
} finally {
  await client.close();
}
```

实测输出：`CRI connected` → `targets: browser_ui:chrome://omnibox-popup… | page:about:blank` → `title: Example Domain` → `ua: Mozilla/5.0 (iPhone; …)` → `input ok` → 策略拦截命中。

### 4.5 chrome-devtools-mcp — 已验证（1.14.0，initialize ~420ms）

`chrome-devtools-mcp` 底层是 puppeteer-core，握手路径与 §4.3 相同。实测 1.14.0：`initialize` **~420ms**、`tools/list` **33 个工具**、`list_pages` 返回 `1: about:blank [selected]`、`navigate_page` / `take_snapshot` / `take_screenshot` 全部成功。

```bash
# 用「票据基址」当 --browserUrl（它会自己拼 /json/version，无需鉴权头）
npx chrome-devtools-mcp@latest --browserUrl "$DISC"
```

MCP 客户端配置片段：

```json
{
  "mcpServers": {
    "kunkun-instance": {
      "command": "npx",
      "args": ["chrome-devtools-mcp@latest", "--browserUrl",
               "http://127.0.0.1:8787/api/v1/instances/ins_01jg8xk2ab/cdp/t/tk_xxx"]
    }
  }
}
```

> 只吃 Bearer 的客户端不要用 `--browserUrl` 指向 `/cdp/json/version`：那条端点要 Header，而工具只发匿名 GET。票据基址 `/cdp/t/{ticket}` 就是为这类客户端准备的。

---

## 5. 不接 CDP：语义动作与截图

九种动作（`POST /api/v1/instances/{id}/actions`，scope `instances:write`）：

| action | 参数 | 返回（`data` 里除 `instance_id/action/seq` 外） |
|---|---|---|
| `navigate` | `url`、`wait_until`=`domcontentloaded`/`load`/`networkidle` | `{url, title}` |
| `click` | `selector` 或 `x`+`y`、`label?` | `{clicked:true, x, y}` |
| `hover` | `selector` 或 `x`+`y` | `{hovered:true, x, y}` |
| `type` | `selector`、`text`、`clear?`（默认 true） | `{length}`（**不回显明文**） |
| `press` | `key`（`Enter` / `Escape` / `Meta+A`） | `{pressed:true, key}` |
| `scroll` | `selector` 或 `delta_x`/`delta_y` | `{scrolled:true, delta_x?, delta_y?}` |
| `wait_for` | `selector`、`state?`=`attached`/`visible`/`hidden`/`detached`、`timeout_ms?` | `{found:true, selector}` |
| `evaluate` | `expression`、`await_promise?` | `{value, truncated}`（上限 64KB，超出截断） |
| `screenshot` | `format`、`quality`、`full_page` | `{image_base64, format, width, height, bytes}` |

- 坐标是**视口 CSS 像素**（与设备视口同尺度，不含 DPR 缩放）。
- `click`/`hover` 用 `selector` 时会先 `scrollIntoView` 再取元素中心点；选择器没命中 → `422 invalid_spec`（`fields[0].field=selector`，`retriable=true`）。
**失败语义（P1 起收敛为 4xx；2026-11-26 实测）**：

| 情形 | HTTP | `err_code` | `retriable` | 怎么做 |
|---|---|---|---|---|
| `wait_for` 在 `timeout_ms` 内没等到元素 | 409 | `instance_not_ready` | true | 加大 `timeout_ms` 重试；判存在改用 `evaluate` 求 `!!document.querySelector(...)` |
| 页面正在导航 / 上下文已重建（导航中 `evaluate`、frame detached、target closed） | 409 | `instance_not_ready` | true | 等 load 完成（或 `navigate` 返回）后 200-500ms 再试 |
| 脚本自身抛错（`expression` 写错、跨域帧不可访问） | 422 | `invalid_spec` | false | 按 `data.fields[].field=expression` 改脚本 |
| 截图 / 启动类失败 | 502 | `browser_launch_failed` | true | 先重试一次；持续失败重建实例 |
| 其它未分类异常 | 500 | `internal_error` | true | 重试一次；持续失败带 `request_id` 反馈 |

hint 会直接写在 `data.hint` 里，例如 `wait_for` 超时是「元素在 timeout_ms 内未出现：可加大 timeout_ms 重试，或改用 action=evaluate 判断元素是否存在」。
- 每个动作都产生一条 `instance.action` 事件（观察台画光标）并落库；`GET /actions` 可回放。
- `navigate` 与任务链路共用 SSRF 规则：默认只允许 http/https 公网目标，内网/回环需要 `KUNKUN_API_ALLOW_PRIVATE_TARGETS=1`。

```bash
# 动作历史（最近 N 条，seq 升序；limit 1-500，默认 200；落库保留 7 天）
curl -s -H "Authorization: Bearer $TOKEN" \
  "$BASE/api/v1/instances/$IID/actions?limit=20" | python3 -m json.tool

# 单独截图端点（推荐；动作里的 screenshot 也回 base64，但这条语义更清晰）
curl -s -X POST "$BASE/api/v1/instances/$IID/screenshot" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"format":"png","full_page":true}'
```

---

## 6. 观察台、光标与事件流

### 6.1 SSE

```bash
curl -s -N -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/instances/$IID/events"          # SSE
curl -s -H "Authorization: Bearer $TOKEN" \
  "$BASE/api/v1/instances/$IID/events?format=json&since_seq=0" | python3 -m json.tool      # 轮询兜底
```

四种事件：

```text
event: instance.status
id: 1
data: {"type":"instance.status","instance_id":"ins_x","seq":1,"status":"ready","at":"2026-11-26T10:12:04+08:00"}

event: instance.frame
data: {"type":"instance.frame","instance_id":"ins_x","seq":0,"target_id":"ins_x-main","format":"jpeg",
       "width":393,"height":873,"device_width":393,"device_height":873,"page_scale_factor":2.75,
       "scroll_offset_x":0.0,"scroll_offset_y":0.0,"data":"/9j/4AAQSkZJRg...","at":"..."}

event: instance.action
id: 2
data: {"type":"instance.action","instance_id":"ins_x","seq":2,"source":"ai","kind":"click",
       "x":120.0,"y":240.0,"label":"点击 (120, 240)","target_id":"ins_x-main",
       "method":"Input.dispatchMouseEvent","at":"..."}

event: instance.closed
id: 3
data: {"type":"instance.closed","instance_id":"ins_x","seq":3,"status":"closed","reason":"client_request","at":"..."}
```

- `instance.frame` **不带 id**（丢帧不补发，只保证最新帧）；其余事件带 `id`，支持 `Last-Event-ID` / `?since_seq=` 续传。
- 心跳是注释帧 `: keep-alive`（15s 一次），客户端可忽略。
- `?format=json` 的 `data`：`{instance_id, events[], count, since_seq, next_seq, terminal}`；轮询用 `next_seq` 推进，`terminal=true` 后不用再轮。
- 帧的 11 个字段就是坐标换算的全部输入：`width/height`（图像像素）、`device_width/device_height`（CSS 视口）、`page_scale_factor`、`scroll_offset_x/y`。
- 背压：只保留最新帧（队列上限 2）；页面不可见时降到 1fps、空闲 5s 暂停；screencast 起不来时降级为 500ms 一次的 `Page.captureScreenshot`，字段形状完全一致。

### 6.2 观察台

浏览器打开 `http://127.0.0.1:8787/ui#/instances`（深链 `#/instances/{instance_id}`）：左侧实例列表 + 右侧 JPEG 画面、合成光标、动作时间线、设备与 CDP 元数据、CDP 地址一键复制。

观察台自己也是一条 SSE 订阅：**多个标签页同时观看互不影响**，关页面自动退订。

### 6.3 光标呈现（`overlay.mode`）

| 模式 | 行为 | 适用 |
|---|---|---|
| `viewer`（默认） | 观察台 DOM 合成：页面 DOM 里**没有**光标节点，截图也不含光标 | 给人看，零页面影响 |
| `page` | 页内注入（`position:fixed`、`pointer-events:none`、`z-index:2147483647`、`aria-hidden`、内联样式 + WAAPI，绕 CSP），**截图含光标** | 要录屏/截图带光标 |
| `off` | 不绘制 | 纯自动化，减少开销 |

- `page` 模式用 `Runtime.evaluate` 注入，渲染失败静默吞掉，绝不影响操作；导航后自动重置。
- 输入默认只显示「输入 N 个字符」，密码框永不明文；动作标签带来源前缀 `[AI]` / `[手动]` / `[脚本]`，2.2s 淡出、最大宽 280px。
- 清光标：观察台提供本地「清除光标」；服务端 `DELETE /instances/{id}/cursor` 仍属需求 §5.1 的 P1 项，**尚未提供**。

---

## 7. 策略层：哪些 CDP 方法会被拦

被拦截**不会断开连接**：只拒那一条命令，回 CDP error `code=-32601`，其余照常。

```json
{"id": 7, "error": {"code": -32601,
  "message": "CDP 方法被实例策略拦截 Emulation.setUserAgentOverride：改 UA，破坏设备一致性（FR-6.8）",
  "data": {"err_code": "cdp_policy_denied", "method": "Emulation.setUserAgentOverride",
           "reason": "改 UA，破坏设备一致性（FR-6.8）", "hint": "...", "retriable": false, "admin_only": false}}}
```

### 7.1 默认拦截（admin 也不能放开）

| 方法 | 原因 |
|---|---|
| `Emulation.setUserAgentOverride` / `Network.setUserAgentOverride` | 改 UA，破坏设备一致性 |
| `Emulation.setDeviceMetricsOverride` | 改视口 / DPR / 触摸 |
| `Emulation.setTimezoneOverride` / `setLocaleOverride` / `setGeolocationOverride` | 改时区 / 语言 / 地理位置 |
| `Emulation.setTouchEmulationEnabled` | 触摸能力与设备记录不一致 |
| `Emulation.setAutomationOverride` | 会暴露 `navigator.webdriver` |
| `Network.setExtraHTTPHeaders` | 可伪造 UA / Sec-CH-UA 相关请求头 |
| `Browser.close` / `Browser.crash` | 会直接关掉/崩掉实例浏览器 |
| `Page.setBypassCSP` / `Security.setIgnoreCertificateErrors` | 风险外溢 |

指纹由设备库统一注入：想换 UA/视口请换设备（`device.id` 或 `mode`），不要改 CDP。

### 7.2 admin 白名单（默认拦截，可配置放行）

| 方法 | 用途 | 放开后 |
|---|---|---|
| `Page.addScriptToEvaluateOnLoad` | 注入页面脚本（`OnNewDocument` 已默认放行，见下方说明） | — |
| `Fetch.enable` | 拦截 / 改写全部请求 | 需要抓包改写时 |
| `Target.createTarget` | 新建标签（P0 单主标签） | 多标签见 §7.4 |
| `Target.createBrowserContext` / `Target.disposeBrowserContext` | 新建 / 销毁上下文 | 少见 |
| `Target.closeTarget` | 关闭目标；**关主标签**需要放开（关副标签默认放行） | — |

> **P1 变更：`Page.addScriptToEvaluateOnNewDocument` 已移出白名单，默认放行。** Playwright 与 Puppeteer 连上后都会用它安装各自的 utility script（Puppeteer 还会在 `connect` 阶段同步等待），默认拦截会让 puppeteer-core / chrome-devtools-mcp 直接连不上。它只能注入页面 JS（`Runtime.evaluate` 本来就放行），改不了指纹；relay 对每次调用落一条 `kind=script` 的 `instance.action`（`label=注入新文档脚本`，带脚本 sha256 前 16 位的 `digest`，**不回显脚本内容**），在动作时间线与审计里可见。所以 `page.add_init_script` / `evaluateOnNewDocument` 不需要任何配置。

开启方式（任选其一，优先级从高到低）：

```bash
# 1) 环境变量：逗号分隔的 Domain.method，启动时校验格式（写错启动即报错）
KUNKUN_INSTANCE_CDP_ADMIN_ALLOW="Fetch.enable,Target.createTarget" \
  uv run python main.py --api-serve --port 8787

# 2) 配置字段 instance_cdp_admin_allow（同上格式）

# 3) 用 admin scope 的 token 连 CDP：该连接的 admin 白名单方法一律放行（票据连接不享受）
```

写错格式（例如 `Page` 没有方法名）服务启动即失败并提示合法格式——不要在生产上猜。

### 7.3 角色与租约（controller / observer）

- `controller`：可输入、可导航。**同一实例同时只允许 1 个 controller**；第二个连接在握手阶段被拒：`409 instance_lease_held`（`retriable=true`，`hint` 建议改 observer 或等租约过期）。
- `observer`：只读旁观。`Input.*` 与 `Page.navigate` / `reload` / `navigateToHistoryEntry` / `setDocumentContent` / `setWebLifecycleState` / `Target.activateTarget` 会被拦；`Page.captureScreenshot` / `DOM.*` / `Runtime.evaluate` 放行。
- 租约 TTL 60s（`KUNKUN_API_INSTANCE_LEASE_TTL`，10-600），输入或心跳自动续租，超时自动释放。
- 也可以显式管租约：

```bash
curl -s -X POST  -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/instances/$IID/lease?client_id=my-agent"
curl -s -X DELETE -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/instances/$IID/lease?client_id=my-agent"
```

### 7.4 多标签（P1，默认关闭）

默认 `Target.createTarget` 被拦（P0 只保证主标签的指纹一致性）。确实需要新标签时：

```bash
KUNKUN_INSTANCE_ALLOW_MULTI_TAB=1 uv run python main.py --api-serve --port 8787
```

- 开启后 `Target.createTarget` 放行，但 relay 会**先把响应挂起**：给新标签下发 UA / 视口 / DPR / 触摸 + 主标签同一批 init script（`Ruln` + `webdriver=false`），完成后再把响应交回客户端——客户端 attach 时新标签已经是设备指纹。
- bootstrap 任一步失败 → 关掉新标签、回 `-32601`（带原因）、该实例后续 `createTarget` 直接本地拦截（fail closed），重启实例或把开关设回 `0` 才恢复。
- Playwright 的 `new_page()` 会发 `Page.addScriptToEvaluateOnNewDocument`：该方法已默认放行（只记一条 `kind=script` 审计），不需要再开白名单。

### 7.5 连接与协议限制

| 项 | 默认 | 调整 |
|---|---|---|
| 单实例并发连接 | 4 | `KUNKUN_API_INSTANCE_MAX_CONNECTIONS`（1-32）；超限 `429 instance_limit_reached` |
| 每连接消息速率 | 200 msg/s | 超限断开（close 1008） |
| 单条消息 | 8MB | 超限断开（close 1009） |
| CDP 空闲断开 | 120s | `KUNKUN_API_INSTANCE_CDP_IDLE`（30-3600）；客户端断开后实例仍 `ready` |
| 客户端断开 | 不影响实例 | 重连会拿到新的 target 列表 |

sessionId 原样透传，relay 只回传**你自己 session** 的事件；relay 自己的 screencast / bootstrap session 不会发给客户端。

### 7.6 传输模式：relay（默认）与 direct（调试）

| 模式 | 说明 |
|---|---|
| `relay` | 默认。经 KunKun 中转：票据鉴权 + 策略 + 审计 + 观察台帧与光标。所有输入都产生 `instance.action`。 |
| `direct` | P1 调试模式。实例确实暴露了回环调试端口时，`GET /cdp` 返回 Chrome 回环的 `ws_url`/`http_url`（`ticket=null`，带 `warning`）。**无票据 / 无策略 / 无审计 / 无观察台光标**；端口只监听 127.0.0.1，实例关闭随进程失效。拿不到端点（非回环 / 未暴露）时自动回落 relay 形状地址，绝不假装 direct 生效。 |

结论：除本机排障外一律用 `relay`；要观察台/光标/策略保护就只有 relay 一条路。

---

## 8. 生命周期与运维

### 8.1 轮询、续命、释放

```bash
curl -s -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/instances/$IID" | python3 -m json.tool
curl -s -X POST -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/instances/$IID/keepalive"
curl -s -X DELETE -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/instances/$IID"          # 优雅
curl -s -X DELETE -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/instances/$IID?force=true"  # 强杀
```

- `keepalive` 只重置**空闲计时**，不延长 `ttl_seconds` 硬上限（到点仍 `expired`）。
- `DELETE` 幂等：已终态直接回视图；释放后 CDP 立即断开、票据吊销、ephemeral 资料目录整块删除。
- 列表：`GET /api/v1/instances?status=ready,failed&mode=wechat&limit=20&cursor=...`（`status` 逗号分隔多值；含已关闭历史实例；票据不回显）。

### 8.2 配额

| 维度 | 默认 | 环境变量 | 超限 |
|---|---|---|---|
| 全局实例数 | 2 | `KUNKUN_API_MAX_INSTANCES` | `429 instance_limit_reached` + `Retry-After` |
| 单 token 实例数 | 1 | `KUNKUN_API_INSTANCE_TOKEN_LIMIT` | 同上（`data.scope=token`） |
| 同设备并发 | 1 | 打开 `KUNKUN_API_INSTANCE_ALLOW_SHARED_DEVICE=1` 可让 ephemeral 共享设备 | `409 instance_conflict` |

### 8.3 资料目录：ephemeral 与 persist

| 模式 | 路径 | 关闭后 |
|---|---|---|
| `ephemeral`（默认） | `<data_dir>/instances/<instance_id>/profile/` | 整块删除（先等 Chrome 进程真正退出，失败重试 + warning） |
| `persist` | `<data_dir>/instances/profiles/<mode>-<device_id>-<digest8>/` | **保留**，下次同一设备复用 cookie / 登录态 |

- `persist` 同一设备**永久互斥**：第二个实例 `409 instance_conflict`（`data.device_id` / `instance_id` 指出占用者）。
- 实例之间互相隔离：独立 profile、cookie、缓存、下载目录、代理；实例 A 的登录态在 B 里不存在。

### 8.4 崩溃、重启与终态

- Chrome 崩溃 / relay 断开：**秒级**转 `failed`（本机实测 0.06s），推 `instance.closed`（`status=failed`、`reason=browser_crashed`、`err_code=browser_launch_failed`），不自动复活。
- 服务重启：实例不持久化，旧 id 统一 `closed`（`reason=service_restart`），`/healthz` 的 `instances.active=0`；旧 id 仍可查，CDP 连接 `410 instance_gone`。
- `expired`：TTL 到点；`closed`：主动释放或空闲回收（`reason=idle_timeout`）。终态都不可复活。

---

## 9. 错误码与排查

| err_code | HTTP | retriable | 场景与处置 |
|---|---|---|---|
| `instance_limit_reached` | 429 | true | 全局/单 token/同设备/连接数超限；按 `Retry-After` 重试或先释放空闲实例 |
| `instance_conflict` | 409 | false | 设备已被占用（persist 永久互斥）；换设备或先释放占用者 |
| `instance_not_ready` | 409 | true | preparing 阶段取 CDP/截图/动作；轮询到 `ready` 再试（relay 未就绪时 ws 回 503） |
| `instance_gone` | 410 | false | 已关闭 / 已过期 / 已崩溃；重新创建 |
| `instance_lease_held` | 409 | true | 已有 controller；改 `role=observer` 或等租约过期 |
| `cdp_policy_denied` | —（CDP error `-32601`） | false | 方法被策略拦截；按 `data.hint` 改做法或配 admin 白名单 |
| `cdp_unauthorized` | 401 | false | 票据无效/过期、角色非法、缺 `instances:cdp`；重新取票据 |
| `browser_launch_failed` | 502 | true | Chrome 起不来 / 崩溃；看 `failure.hint`（装系统 Chrome、`KUNKUN_CHROME_PATH`） |
| `proxy_unreachable` | 409 | true | 代理不可达；先用 `POST /api/v1/proxies/test` 验证 |
| `invalid_spec` | 422 | false | 参数非法（`engine=firefox`、`action` 缺参、坐标非数字…）；看 `data.fields[]` |
| `invalid_target_url` | 422 | false | 导航目标不是 http/https 公网地址；需要内网加 `KUNKUN_API_ALLOW_PRIVATE_TARGETS=1` |
| `unauthorized` / `forbidden_scope` | 401 / 403 | false | token 缺失或 scope 不足；`data.missing_scopes` 指出缺哪个 |

WS 握手的拒绝走 HTTP 状态 + 统一信封（`send_denial_response`），拿不到时退化为 close `1008` + `reason=err_code`。

排查清单：

1. `GET /healthz` 看 `instances.relay_available`；false 时 CDP 一律 503。
2. `GET /instances/{id}` 看 `status` / `failure` / `close_reason` / `stats` / `clients`。
3. `/cdp/json/version` 的 `Browser` 在没人连过时是兜底值 `Chrome/131.0.0.0`，relay 收到 `Browser.getVersion` 后才变真实版本——版本号对不上先确认是否已经有客户端连过。
4. `-32601` 先看 `data.method` 与 `data.admin_only`：`admin_only=true` 才有白名单路可走。
5. 服务端日志：`logs/api/<date>.log`（实例状态推进、策略拒绝、崩溃原因都在里面，票据不入日志）。

---

## 10. 能力边界（避免照文档写出不存在的功能）

- **引擎固定**：实例只有 `engine=chromium` / `driver=nodriver`，没有 Firefox 实例，也没有 Playwright 驱动实例。Playwright 只是外部 CDP 客户端（`connect_over_cdp`）。
- **外部客户端现状（2026-11-26 实测）**：curl ✅、Playwright ✅、Puppeteer ✅（connect 12-29ms、pages()=1）、chrome-devtools-mcp ✅（1.14.0、33 工具）、chrome-remote-interface ✅（`local: true` + sessionId）。见 §4.0。
- **tab target 对客户端隐藏**：relay 把 `type=tab` 的目标过滤掉，并把客户端 `setAutoAttach` / `setDiscoverTargets` 里的「排除 page」过滤器改写成「排除 tab」，页面因此直接在浏览器级 attach（等价老版 Chrome 语义）——这是 Puppeteer 系能连上的原因，也是「客户端只看到 page」的原因。
- **relay 无 `/json/protocol`**：它是 Chrome 的端点，实例只提供 `/cdp/json/version`、`/cdp/json/list` 与票据基址版；CRI 这类要协议表的客户端必须走 `local: true`。
- **浏览器级 ws**：`/cdp/ws` 是浏览器级通道，页域命令要带 sessionId（Playwright/Puppeteer 自动处理，裸客户端要自己 attach）。
- **多标签 + Puppeteer 的已知边界**：开 `KUNKUN_INSTANCE_ALLOW_MULTI_TAB=1` 后，`browser.newPage()` 再操作「原先那个页面」会超时——直连 Chrome 调试端口同样复现，属 Puppeteer/Chrome 的背景标签行为；新标签自身的 evaluate/screenshot 正常（§4.3）。
- **主标签**：P0/P1 默认只暴露主标签；`Target.createTarget` 需 `KUNKUN_INSTANCE_ALLOW_MULTI_TAB=1`（§7.4）。
- **票据不是无限**：默认 10 分钟，长任务记得 `GET /cdp` 续票（或在到期前重连）。
- **direct 不是第二套能力**：调试用，没有票据/策略/审计/光标（§7.6）。
- **`DELETE /instances/{id}/cursor` 尚未提供**（需求 §5.1 的 P1 项）；清光标目前是观察台本地行为。
- **没有 `target list` 之外的多标签发现**：`/cdp/json/list` 只列主标签。
- **观察台帧不是视频流**：5fps JPEG、只保最新帧、不补发；要精确复核请用 `/screenshot`。
- **实例与任务配额分开**：实例不占任务队列（`max_instances` 与 `max_concurrency` 各自计数），但同一台 Chrome 起来后照样吃内存与代理流量。

---

## 11. 一小时内的最小闭环（复制粘贴版）

```bash
set -e
export BASE=http://127.0.0.1:8787
export TOKEN=$(cat api_data/api_token.txt)

IID=$(curl -s -X POST "$BASE/api/v1/instances?wait=10" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"device":{"mode":"wechat"}}' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["instance_id"])')
echo "IID=$IID"

curl -s -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/instances/$IID" | python3 -m json.tool | head -30

curl -s -X POST "$BASE/api/v1/instances/$IID/actions" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"action":"navigate","url":"https://example.com/"}' | python3 -m json.tool

curl -s -X POST "$BASE/api/v1/instances/$IID/screenshot" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"format":"jpeg","quality":60}' \
  | python3 -c 'import base64,json,sys; d=json.load(sys.stdin)["data"]; open("/tmp/kunkun-instance.jpg","wb").write(base64.b64decode(d["image_base64"])); print("saved", d["bytes"], "bytes")'

curl -s -X DELETE -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/instances/$IID" | python3 -m json.tool
```

要 CDP 客户端就再接 §4.2/4.3/4.4/4.5 任一段；三处口径固定：**先 create、再 `GET /cdp` 拿票据、最后 `DELETE` 释放**。
