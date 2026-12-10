---
name: kunkun-cdp
description: KunKun 设备实例（可控浏览器）与 CDP 接入的使用说明。当用户要求「让 AI 自己点页面 / 打开链接后手动操作 / 连 CDP 用 Playwright 或 Puppeteer 控浏览器 / 取实例 ws 地址 / 看实例实时画面与光标 / 在某个设备上保持登录态反复操作」时使用。核心口径：实例固定 engine=chromium + driver=nodriver，Playwright 只是外部 CDP 客户端；先 create、再 GET /cdp 拿票据、操作完 close，不要用实例跑一次性扫码任务（那是 kunkun_run_task）。
whenToUse: 需要一台可反复操作的指纹浏览器（连续导航/点击/输入/截图）、需要把实例的 CDP 地址交给 Playwright/Puppeteer/chrome-remote-interface/chrome-devtools-mcp、需要观察台画面或动作时间线、或排查实例 409/410/429 与 CDP -32601 报错时。
metadata:
  repo: ~/Works/KunKun
  api_prefix: /api/v1
  default_port: 8787
  entrypoints:
    api: uv run python main.py --api-serve --port 8787
    mcp: uv run python -m api_service.mcp_server --transport stdio
  docs:
    cdp: docs/api/cdp-guide.md
    ai: docs/api/kunkun-ai-skill.md
    curl: docs/api/curl-examples.md
---

# KunKun 设备实例 · CDP 操控

KunKun 的「实例」= 一台独立资料目录 / 独立代理 / 独立指纹的 Chromium 进程，对外暴露**实例级 CDP 通道**。本 Skill 只讲怎么用，不讲实现。

**关键口径（先记住这三条）**

1. 实例驱动固定 `engine=chromium` + `driver=nodriver`；**Playwright 只是外部 CDP 客户端**，不是驱动。
2. 票据只从 `GET /api/v1/instances/{id}/cdp`（或创建响应）拿；短时有效、关实例即失效、不要外传。
3. 操作完立刻 `DELETE` 释放：实例占配额（默认全局 2 / 单 token 1 / 同设备 1），空等到 TTL 会一直占着。

---

## 一、先选对入口：实例还是任务

| 用户要什么 | 用什么 | 起浏览器 |
|---|---|---|
| 跑 N 轮扫码访问、取出口 IP / UA / 截图 | `kunkun_run_task`（任务） | 是（每轮一台，用完即弃） |
| 连续操作同一个页面（点、输、滚、导航、取 DOM） | **实例** + `kunkun_instance_act` | 是（一次创建，持续用） |
| 用自己的 Playwright/Puppeteer 脚本控浏览器 | **实例** + `kunkun_instance_cdp` 拿 ws | 是 |
| 给人看实时画面 / 合成光标 / 动作时间线 | **实例** + 观察台 `/ui#/instances` 或 SSE | 是 |
| 保持登录态反复操作同一台设备 | **实例** + `profile="persist"` | 是 |
| 只想知道会用什么设备/代理/耗时 | `kunkun_preview_task` | 否 |
| 只要设备池统计 / 代理连通性 | `kunkun_list_devices` / `kunkun_check_proxy` | 否 |

一句话：**一次性扫码 → 任务；要「自己开浏览器干活」→ 实例**。

---

## 二、5 分钟闭环：create → connect → act → close

### 2.1 准备

```bash
cd ~/Works/KunKun
uv run python main.py --api-serve --port 8787        # 默认只监听 127.0.0.1

export BASE=http://127.0.0.1:8787
export TOKEN=$(cat api_data/api_token.txt)           # 引导 admin token
# AI 侧建议单独签发子 token（四件套就够）：
#   POST /api/v1/admin/tokens  {"name":"agent","scopes":["instances:read","instances:write","instances:cdp","devices:read"]}
```

### 2.2 create

```bash
IID=$(curl -s -X POST "$BASE/api/v1/instances?wait=10" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"device":{"mode":"wechat"},"browser":{"headless":true,"profile":"ephemeral"},"overlay":{"mode":"viewer"}}' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["instance_id"])')
echo "instance_id=$IID"
```

- `?wait=10`：同步等就绪（0-30）。不传就是 `202 preparing`，用 `GET /instances/{id}` 轮询到 `ready`。
- 只想看计划不启动浏览器：`"dry_run": true`（`status=planned`，不占配额）。
- 设备机型/UA/视口全部来自设备库，**不要传 UA/视口**（传了也改不了）。

### 2.3 connect（拿票据 → 连 CDP）

```bash
curl -s -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/instances/$IID/cdp" | python3 -m json.tool
```

`data.cdp` 里有三样东西：

| 字段 | 用途 |
|---|---|
| `ws_url` | 直接连（`?ticket=...&role=controller`）——Playwright `connect_over_cdp` / Puppeteer `browserWSEndpoint` / chrome-remote-interface `{target}` |
| `discovery_url` | 票据基址，给只吃 baseURL 的客户端（Puppeteer `browserURL`、chrome-devtools-mcp `--browserUrl`） |
| `http_url` | 本实例的 CDP 元数据端点（Bearer） |

```python
import os
from playwright.sync_api import sync_playwright

with sync_playwright() as p:                       # 只当 CDP 客户端，不用 playwright install
    browser = p.chromium.connect_over_cdp(os.environ["WS"])
    page = browser.contexts[0].pages[0]
    page.goto("https://example.com/", wait_until="domcontentloaded")
    page.mouse.click(120, 240)                     # 观察台会画光标 + 涟漪
    print(page.title(), page.evaluate("navigator.userAgent"))
    browser.close()                                # 只断连接，实例仍 ready
```

**外部客户端现状（2026-11-26 实测，五个全通过）**：Playwright ✅ · Puppeteer ✅（`connect` 12-29ms、`pages()=1`）· chrome-devtools-mcp ✅（1.14.0、33 工具）· chrome-remote-interface ✅（必须 `CDP({ target: ws_url, local: true })` + `Target.attachToTarget({flatten:true})` 后用 `client.send(method, params, sessionId)`）· curl ✅。详见 `docs/api/cdp-guide.md` §4.0。

`page.add_init_script` / `evaluateOnNewDocument` 也已放行（Playwright 与 Puppeteer 连上都会发 `Page.addScriptToEvaluateOnNewDocument`），每次调用会在动作时间线里留一条 `kind=script`（不回显脚本内容）。

不想写 CDP 客户端就跳过这步，直接用 `act`（下一节）——同一台实例、同一条输入通道。

### 2.4 act（语义动作，不接 CDP 也能操作）

```bash
# 导航
curl -s -X POST "$BASE/api/v1/instances/$IID/actions" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"action":"navigate","url":"https://example.com/"}' | python3 -m json.tool

# 点击（selector 或 x+y）
curl -s -X POST "$BASE/api/v1/instances/$IID/actions" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"action":"click","selector":"a","label":"点击首页链接"}'

# 输入（结果只回长度，不回显明文）
curl -s -X POST "$BASE/api/v1/instances/$IID/actions" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"action":"type","selector":"input[name=q]","text":"kunkun"}'

# 取一段 DOM / 值（上限 64KB）
curl -s -X POST "$BASE/api/v1/instances/$IID/actions" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"action":"evaluate","expression":"document.title"}'

# 截图（推荐用专门的端点）
curl -s -X POST "$BASE/api/v1/instances/$IID/screenshot" \
  -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
  -d '{"format":"jpeg","quality":70}' \
  | python3 -c 'import base64,json,sys; d=json.load(sys.stdin)["data"]; open("/tmp/ins.jpg","wb").write(base64.b64decode(d["image_base64"])); print(d["width"],d["height"])'
```

九种动作：`navigate` / `click` / `hover` / `type` / `press` / `scroll` / `wait_for` / `evaluate` / `screenshot`。坐标是**视口 CSS 像素**。

### 2.5 close

```bash
curl -s -X DELETE -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/instances/$IID"          # 优雅
curl -s -X DELETE -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/instances/$IID?force=true"  # 强杀（打断启动）
```

释放后 CDP 立即断开、票据吊销、临时资料目录删除；`profile="persist"` 的资料目录保留。

### 2.6 走 MCP 工具时的等价链路

```text
kunkun_instance_create  (mode, device_id?, proxy?, headless?, profile?, overlay?, ttl_seconds?, wait_seconds?)
        │  returns instance_id + status + device + cdp（列表/详情里的票据是脱敏的）
        ▼
kunkun_instance_cdp     (instance_id, rotate?)      ← 唯一取票据入口
        ▼
kunkun_instance_act     (instance_id, action, ...)  ← 或自己连 ws_url
kunkun_instance_screenshot / kunkun_instance_actions
        ▼
kunkun_instance_close   (instance_id, force?)
```

`kunkun_instance_list` 的 `status` 支持逗号分隔多状态（`ready,failed`），用来找泄漏的活动实例。

---

## 三、票据怎么拿（只有一个正确入口）

```bash
curl -s -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/instances/$IID/cdp"           # 取/复用
curl -s -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/instances/$IID/cdp?rotate=true"  # 轮换（旧票据立即失效）
curl -s -H "Authorization: Bearer $TOKEN" "$BASE/api/v1/instances/$IID/cdp?role=observer" # 只读旁观票据
```

- 默认 600s；实例级 `cdp.ticket_ttl_seconds` 可设 30-3600。**长任务要续票**：到期前再调一次 `GET /cdp`。
- 票据只出现在**创建响应**与 `GET /cdp`；列表/详情只有 `ticket_available`。日志里也不回显。
- 票据 ≠ API token：换 token 不影响已建实例；关实例会吊销票据。
- 别把票据写进仓库、日志、截图或给用户的链接里；要给人看就让人自己在 WebUI 复制。

---

## 四、被 `-32601` 拦截怎么办

现象：CDP 客户端收到 `{"error":{"code":-32601,"message":"CDP 方法被实例策略拦截 <方法>：<原因>","data":{...}}}`，**连接没断**，其他命令照常。

```json
{"id": 7, "error": {"code": -32601, "message": "CDP 方法被实例策略拦截 Emulation.setUserAgentOverride：改 UA，破坏设备一致性（FR-6.8）",
 "data": {"err_code": "cdp_policy_denied", "method": "Emulation.setUserAgentOverride",
          "reason": "改 UA，破坏设备一致性（FR-6.8）", "hint": "实例的 UA / 视口 / 时区 ... 请改用设备默认指纹",
          "retriable": false, "admin_only": false}}}
```

处置顺序：

1. **先看 `data.method`**：指纹类（`Emulation.setUserAgentOverride` / `setDeviceMetricsOverride` / `setTimezoneOverride` / `setLocaleOverride` / `setGeolocationOverride` / `setTouchEmulationEnabled` / `setAutomationOverride`、`Network.setUserAgentOverride` / `setExtraHTTPHeaders`）是**硬拦截，admin 也放不开** → 改做法：换设备（`device.id` 或 `mode`），不要改 CDP。
2. **`data.admin_only=true`** 才是白名单路：`Fetch.enable`、`Page.addScriptToEvaluateOnLoad`、`Target.createTarget`、`Target.createBrowserContext` / `disposeBrowserContext`、`Target.closeTarget`（关主标签）。
   - 开法：启动服务前 `KUNKUN_INSTANCE_CDP_ADMIN_ALLOW="Fetch.enable,Target.createTarget"`（逗号分隔 `Domain.method`，写错启动即报错）；或用带 `admin` scope 的 token 连 CDP。
   - `Page.addScriptToEvaluateOnNewDocument` **不在白名单里**：它已默认放行（Playwright/Puppeteer 的 utility script 要用），只落一条 `kind=script` 审计动作。
3. **多标签**：`Target.createTarget` 默认被拦是设计（P0 只保证主标签指纹）。确实要新标签：`KUNKUN_INSTANCE_ALLOW_MULTI_TAB=1`（relay 会先给新标签下发指纹再放行；bootstrap 失败会 fail closed）。
4. **不要反复重试同一条被拦命令**：策略是确定性的，重试只会刷审计。

---

## 五、角色、租约与事件

| 概念 | 口径 |
|---|---|
| `role=controller` | 可输入/导航；**同实例同时只 1 个**，第二个连接 `409 instance_lease_held` |
| `role=observer` | 只读旁观；`Input.*` 与 `Page.navigate`/`reload` 等被拦 |
| 租约 | 60s，输入/心跳自动续租，超时自动释放；也可 `POST\|DELETE /instances/{id}/lease?client_id=...` |
| 事件流 | `GET /instances/{id}/events`：`instance.status` / `instance.frame` / `instance.action` / `instance.closed` |
| 轮询兜底 | `?format=json&since_seq=N` → `{events, next_seq, terminal}` |
| 观察台 | `http://127.0.0.1:8787/ui#/instances`（深链 `#/instances/{id}`） |

帧事件 11 字段：`target_id/format/width/height/device_width/device_height/page_scale_factor/scroll_offset_x/scroll_offset_y/data/at`；帧不带 `id`（丢帧不补发），其余事件带 `id` 可 `Last-Event-ID` 续传。

光标：`overlay.mode=viewer`（默认，观察台 DOM 合成，页面里没有节点、截图不含光标）/ `page`（页内注入，**截图含光标**）/ `off`。

---

## 六、常见坑

1. **拿创建响应里的 `cdp.ticket` 当长期凭据**：默认 10 分钟。长任务前重新 `GET /cdp`，或用 `rotate=false` 复用未过期票据。
2. **对着 `/cdp/json/version` 用 `browserURL`**：那条要 Bearer。只吃 baseURL 的客户端（Puppeteer `browserURL`、chrome-devtools-mcp `--browserUrl`）要用 **`discovery_url`（`/cdp/t/{ticket}`）**。
3. **Puppeteer 不写 `defaultViewport: null`**：会用 800×600 覆盖设备视口，后面所有坐标都对不上。
4. **`browser.close()` 当成关实例**：它只断 relay 连接，实例仍 `ready` 继续占配额。要真释放请 `DELETE /instances/{id}`。
5. **`preparing` 阶段就连 CDP / 截图 / 发动作**：`409 instance_not_ready`（`retriable=true`）。轮询到 `ready` 或创建时给 `?wait=5`。
6. **同一设备开两个实例**：`409 instance_conflict`。persist 是永久互斥；ephemeral 只有 `KUNKUN_API_INSTANCE_ALLOW_SHARED_DEVICE=1` 才能共享。
7. **实例开着等 TTL**：默认全局 2 个实例，占满后新建 `429 instance_limit_reached`。用完就关，或用 `kunkun_instance_list?status=ready` 找泄漏。
8. **用实例跑一次性扫码任务**：多花一次创建/销毁，还占实例配额——那是 `kunkun_run_task` 的活。
9. **想改 UA/视口来「更像真机」**：实例的 UA/视口来自设备库，CDP 改法被硬拦；要换就换设备。
10. **`/cdp/json/version` 的版本号不对**：没人连过时是兜底 `Chrome/131.0.0.0`，relay 收到 `Browser.getVersion` 后才变真实版本；先确认是否已有客户端连过。
11. **服务重启后拿旧 id 硬连**：旧实例统一 `closed`，CDP 回 `410 instance_gone`，需要重建。
12. **把票据贴进 issue/聊天**：就当它是密码；泄漏就 `GET /cdp?rotate=true` 立刻作废。
13. **Puppeteer 拿不到页面（`pages()` 为空）**：默认不传 `targetFilter` 就是 1 个主标签；自己加了 `targetFilter: (t) => t.type === 'page'` 反而会把页面标成 ignored。握手本身很快（12-29ms），不需要 admin 白名单。
14. **裸 CDP 客户端直接发 `Page.enable`**：`/cdp/ws` 是浏览器级通道，页域命令必须带 `sessionId`，否则 Chrome 回 `'Page.enable' wasn't found`；CRI 不传 `local: true` 还会去请求 `/json/protocol` → `404 not_found`。
15. **`wait_for` 超时 / 导航中 `evaluate`**：现在都是 `409 instance_not_ready`（`retriable=true`）——`wait_for` 加 `timeout_ms` 或改用 `evaluate` 求 `!!document.querySelector(...)`；导航中的话等 load 完成（或 `navigate` 返回）后 200-500ms 再试。脚本自身抛错是 `422 invalid_spec`（改 `expression`），截图/启动失败是 `502 browser_launch_failed`（可重试一次）。
16. **把 `Page.addScriptToEvaluateOnNewDocument` 加进 admin 白名单**：不用加，它已默认放行；每次调用只留一条 `kind=script` 动作（带摘要，不回显脚本）。

---

## 七、错误码与处置

| err_code | HTTP | 处置 |
|---|---|---|
| `instance_not_ready` | 409（ws 可能 503） | 轮询到 `ready`；relay 未就绪时等 `/healthz.instances.relay_available` 为 true |
| `instance_gone` | 410 | 已关闭/过期/崩溃，重建实例 |
| `instance_conflict` | 409 | 设备被占；先释放占用者或换设备 |
| `instance_limit_reached` | 429 | 按 `Retry-After` 等；先释放空闲实例（含连接数超限） |
| `instance_lease_held` | 409 | 改 `role=observer` 或等 60s 租约过期 |
| `cdp_policy_denied` | CDP `-32601` | 见第四节 |
| `cdp_unauthorized` | 401 | 重新 `GET /cdp` 取票据；确认 token 有 `instances:cdp` |
| `browser_launch_failed` | 502 | Chrome 不可用/崩溃；看 `failure.hint` |
| `proxy_unreachable` | 409 | 先 `POST /api/v1/proxies/test` 验代理 |
| `invalid_spec` / `invalid_target_url` | 422 | 看 `data.fields[].hint`；导航默认只允许 http/https 公网 |
| `unauthorized` / `forbidden_scope` | 401 / 403 | 换 token（`data.missing_scopes` 指出缺哪个） |

---

## 八、自检清单

- `curl -s $BASE/healthz` → `ready:true` 且 `instances.relay_available:true`。
- `curl -s -H "$H" $BASE/api/v1/capabilities` → `feature_flags.instances/cdp=true`、`cdp.protocol="1.3"`。
- 建实例后 `GET /instances/{id}` → `status=ready`、`engine=chromium`、`driver=nodriver`、`device.user_agent` 非空。
- 连上后 `page.evaluate("navigator.webdriver")` → `False`；`navigator.userAgent` 与 `device.user_agent` 逐字一致。
- 被拦时看 `data.admin_only`：`false` 说明这条路没有白名单（换做法），`true` 才去配 `KUNKUN_INSTANCE_CDP_ADMIN_ALLOW`。
- 收尾：`DELETE /instances/{id}` → `status=closed`；`GET /instances?status=ready` 里不应再有你的实例。
- 完整契约与更多示例：`docs/api/cdp-guide.md`；任务链路：`.claude/skills/kunkun-api/SKILL.md`。
