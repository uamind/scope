# api_service：SCOPE 对外 API 与 MCP 直连层

把「扫码任务」变成可被脚本与 AI 直接调用的 HTTP 能力（计划书 docs/plans/2026-11-23-kunkun-api-service-plan.md）。
GUI 既有行为不变：API 只在独立进程里驱动无头执行内核 libs/kunkun_engine/。

- API 版本：api_version=1（路径前缀 /api/v1）
- 应用版本：App 2.9.0 / Python 包 0.6.0（以 /api/v1/version 为准）
- 默认监听：127.0.0.1:8787（绑定非回环地址必须同时加 --allow-remote 双开关）
- 单 worker：队列与并发信号量在进程内，不要多 worker 部署

## 1. 启动

源码运行（开发/本机）：

    uv run python main.py --api-serve --port 8787

打包产物（PyInstaller，入口 mainbo.py）与源码入口共用同一份 CLI 分派（main.dispatch_cli），
同样支持 --api-serve；不带参数时仍是 GUI：

    ./dist/scope --api-serve --port 8787

可选参数：

    --host 127.0.0.1        # 默认只允许本机访问
    --port 8787             # 端口
    --data-dir <目录>       # 数据目录（SQLite / runs / api_token.txt / 审计 JSONL）
    --allow-remote          # 允许绑定非回环地址（配合 --host 0.0.0.0）
    --log-level info        # uvicorn 日志级别

环境变量（与命令行等价，命令行优先）：

| 变量 | 默认 | 说明 |
|---|---|---|
| KUNKUN_API_HOST / KUNKUN_API_PORT | 127.0.0.1 / 8787 | 监听地址 |
| KUNKUN_API_DATA_DIR | <运行期目录>/api_data | 数据目录 |
| KUNKUN_API_MAX_CONCURRENCY | 2 | 服务级并发任务上限 |
| KUNKUN_API_TOKEN_CONCURRENCY | 1 | 单 token 并发任务上限 |
| KUNKUN_API_QUEUE_SIZE | 100 | 队列上限（超出 429 queue_full） |
| KUNKUN_API_RATE_LIMIT | 60 | 每分钟每 token 请求数（0=关闭） |
| KUNKUN_API_ALLOW_PRIVATE_TARGETS | 0 | 允许目标/回调指向内网（默认拒绝 SSRF） |
| KUNKUN_API_ALLOWED_CALLBACK_HOSTS | 空 | 回调域名白名单（支持 *.example.com 通配） |
| KUNKUN_API_WEBHOOK_SECRET | 空 | 终态 webhook 签名 secret；未配置时不投递 |
| KUNKUN_API_DEBUG | 0 | 健康检查附带更详细（不含路径）信息 |
| KUNKUN_API_MAX_INSTANCES | 2 | 设备实例全局上限（超限 429 instance_limit_reached） |
| KUNKUN_API_INSTANCE_TOKEN_LIMIT | 1 | 单 token 实例上限 |
| KUNKUN_API_INSTANCE_TTL | 900 | 实例默认硬存活上限（秒，30-7200） |
| KUNKUN_API_INSTANCE_IDLE_TIMEOUT | 300 | 空闲回收阈值（秒，0=关闭） |
| KUNKUN_API_INSTANCE_TICKET_TTL | 600 | 实例 CDP 票据默认有效期（秒，30-3600） |
| KUNKUN_API_INSTANCE_LEASE_TTL | 60 | controller 租约 TTL（秒） |
| KUNKUN_API_INSTANCE_MAX_CONNECTIONS | 4 | 单实例 CDP 连接上限（1-32） |
| KUNKUN_API_INSTANCE_CDP_IDLE | 120 | CDP 连接空闲断开（秒，30-3600） |
| KUNKUN_API_INSTANCE_ALLOW_SHARED_DEVICE | 0 | 允许 ephemeral 实例共享同一台设备（persist 仍互斥） |
| KUNKUN_INSTANCE_CDP_ADMIN_ALLOW | 空 | admin 白名单（`Domain.method` 逗号分隔，如 `Fetch.enable,Target.createTarget`）；`Page.addScriptToEvaluateOnNewDocument` 已默认放行并记 `kind=script` 审计 |
| KUNKUN_INSTANCE_ALLOW_MULTI_TAB | 0 | 允许 CDP 新建标签（默认 P0 单主标签） |

启动后：

    GET  /healthz                 # 存活 + 就绪（浏览器/设备库/SQLite），未就绪 503
    GET  /api/v1/version          # app / package / api 三版本（免鉴权）
    GET  /api/v1/openapi.json     # OpenAPI 3.1
    GET  /api/v1/browsers         # 浏览器供给：候选全表 / 选中项 / 托管安装（路径按 config:read 脱敏）
    GET  /docs                    # 交互式文档
    GET  /ui/                     # WebUI 控制台（同源静态页面，见 1.1）

### 1.1 WebUI 控制台 /ui（零构建）

`/ui` 与 `/api/v1` **同源**挂载，只是一堆静态文件（原生 ES Modules + 两份 CSS），
没有 npm、没有构建步骤、没有外链 CDN：

- 打开：`http://127.0.0.1:8787/ui/`（不带斜杠的 `/ui` 会 307 到 `/ui/`）。
- 登录：首屏是登录门，把 token 粘进「API Token」（`<data_dir>/api_token.txt` 里的值，或 admin 签发的 token）后回车。
  token 只写本机 `localStorage`（键 `kunkun.api.token`），**不进 URL、不进 Cookie、不发往任何第三方**；
  顶栏「退出登录」会清掉它，401 也会自动回登录门。
- 页面（左侧 7 项导航 = 6 个 hash 页面 + API 文档外链；切页只换主区域，刷新保持登录）：

| 页面 | 地址 | 内容 |
|---|---|---|
| 运行台 | `#/run` | 简易/高级双模、预演、dry_run 自检、运行与终态轮询 |
| 任务 | `#/tasks` | 状态/标签/时间过滤 + cursor 分页 + 右侧抽屉（详情 / 事件 / 结果）、SSE 实时事件、取消 / 重试 |
| 实例 | `#/instances` | 设备实例列表、观察台 JPEG 帧 + 合成光标 + 动作时间线、CDP 地址复制、创建与释放 |
| 设备池 | `#/devices` | 四模式统计卡、设备预演；409 `device_pool_empty` 会给可行动提示 |
| 代理 | `#/proxies` | 连通性单点测试、出口 IP、延迟、失败原因与下一步 |
| 设置 | `#/settings` | `/config` 白名单（脱敏键只显示键名）、`/capabilities` 能力开关、`/tools.json` 工具清单与 stdio 冒烟命令 |

- 移动端：≤960px 时左侧图标栏转横向、详情抽屉落到下方，同一套样式自适应，不另维护移动版。
- 定位：`/ui` 只是 `api_service/tools.py` 那套能力的可视化壳——所有读写仍走 `/api/v1`
  （Bearer + scopes + 限流 + SSRF 校验），页面本身不存业务数据，也不写 `setting.ini`。
- 打包：`ui_web/` 随 `tools/pyinstaller_datas.py` 的 `PACKAGED_DATA_DIRS` 进 datas，
  打包产物 `--api-serve` 后同样能开 `/ui/`（资源目录按 `RESOURCE_PATH/ui_web` 解析）。

## 2. 鉴权

首次启动若库里没有 token，会自动生成一个 admin token：

- 打印到日志（一次性明文）；
- 写入 <data_dir>/api_token.txt（权限 600）。

请求头二选一：

    Authorization: Bearer kk_...
    X-API-Key: kk_...

scopes：read / tasks:read / tasks:write / devices:read / proxies:test / config:read / admin
+ 设备实例三件套：instances:read（列表/详情/截图/动作历史/事件流）、instances:write（创建/释放/续命/语义动作）、
instances:cdp（取票据与连 CDP）。
（read 蕴含所有只读 scope 含 instances:read；admin 蕴含全部，并可签发/吊销 token、放开 CDP admin 白名单。）
AI 侧建议只签发这四个：instances:read / instances:write / instances:cdp / devices:read。

签发与吊销（需要 admin token）：

    POST   /api/v1/admin/tokens            # 签发：明文 token 只在响应里出现一次
    GET    /api/v1/admin/tokens            # 列表：不回显明文/hash/salt
    DELETE /api/v1/admin/tokens/{token_id} # 吊销：即时生效、重复吊销幂等

## 3. curl 速查

设置环境变量：

    export KK=http://127.0.0.1:8787
    export TOKEN=$(cat api_data/api_token.txt)

健康检查与能力：

    curl -s $KK/healthz | python -m json.tool
    curl -s $KK/api/v1/version | python -m json.tool
    curl -s -H "Authorization: Bearer $TOKEN" $KK/api/v1/capabilities | python -m json.tool
    curl -s $KK/api/v1/tools.json | python -m json.tool   # AI 工具定义（免鉴权）

预演（不启动浏览器、不消耗代理）：

    curl -s -X POST $KK/api/v1/tasks/preview \
      -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
      -d '{"target":{"url":"https://example.com/landing"},"scan_mode":"wechat",
           "visits":{"task_count":1},"dwell":{"min_seconds":1,"max_seconds":2},
           "proxy":{"no_proxy":true}}' | python -m json.tool

dry_run 任务（落任务行、不启动浏览器，可轮询）：

    curl -s -X POST $KK/api/v1/tasks \
      -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
      -H 'Idempotency-Key: demo-001' \
      -d '{"target":{"url":"https://example.com/landing"},"dry_run":true}' | python -m json.tool

真实任务（会启动指纹浏览器、按次消耗代理流量与视觉调用）：

    curl -s -X POST $KK/api/v1/tasks \
      -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
      -d '{"target":{"url":"https://example.com/landing"},"scan_mode":"wechat",
           "visits":{"task_count":3,"scan_count":{"min":1,"max":3}},
           "dwell":{"min_seconds":8,"max_seconds":20},
           "browser":{"headless":true,"tag":"ai-run-001"},
           "output":{"report":true,"screenshots":true},
           "limits":{"timeout_seconds":900,"max_vision_calls":20}}' | python -m json.tool

查询 / 事件 / 结果 / 取消：

    curl -s -H "Authorization: Bearer $TOKEN" $KK/api/v1/tasks/tsk_xxx | python -m json.tool
    curl -s -N -H "Authorization: Bearer $TOKEN" $KK/api/v1/tasks/tsk_xxx/events          # SSE
    curl -s -H "Authorization: Bearer $TOKEN" "$KK/api/v1/tasks/tsk_xxx/events?format=json&since_seq=0"
    curl -s -H "Authorization: Bearer $TOKEN" $KK/api/v1/tasks/tsk_xxx/results | python -m json.tool
    curl -s -X POST -H "Authorization: Bearer $TOKEN" $KK/api/v1/tasks/tsk_xxx/cancel

资源接口：

    curl -s -H "Authorization: Bearer $TOKEN" $KK/api/v1/devices/stats | python -m json.tool
    curl -s -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
      -d '{"scan_mode":"wechat","task_count":3}' $KK/api/v1/devices/preview | python -m json.tool
    curl -s -X POST -H "Authorization: Bearer $TOKEN" -H 'Content-Type: application/json' \
      -d '{"endpoint":"1.2.3.4:1080","target_url":"https://example.com"}' $KK/api/v1/proxies/test
    curl -s -H "Authorization: Bearer $TOKEN" $KK/api/v1/config | python -m json.tool

实例接口（设备实例 + CDP，需求 2026-11-26 §4.1 / §4.2）：

    # 创建并同步等就绪（?wait=0-30；dry_run=true 只出计划、不启浏览器、不占配额）
    curl -s -X POST "$KK/api/v1/instances?wait=10" -H "Authorization: Bearer $TOKEN" \
      -H 'Content-Type: application/json' -d '{"device":{"mode":"wechat"}}' | python -m json.tool

    # 列表（status 逗号分隔多值）/ 详情（票据默认脱敏）
    curl -s -H "Authorization: Bearer $TOKEN" "$KK/api/v1/instances?status=ready,failed" | python -m json.tool
    curl -s -H "Authorization: Bearer $TOKEN" "$KK/api/v1/instances/ins_xxx" | python -m json.tool

    # CDP 地址与票据（唯一取票据入口；?rotate=true 轮换、?role=observer 只读票据）
    curl -s -H "Authorization: Bearer $TOKEN" "$KK/api/v1/instances/ins_xxx/cdp" | python -m json.tool
    curl -s -H "Authorization: Bearer $TOKEN" "$KK/api/v1/instances/ins_xxx/cdp/json/version"
    curl -s -H "Authorization: Bearer $TOKEN" "$KK/api/v1/instances/ins_xxx/cdp/json/list"

    # 语义动作（九种：navigate/click/hover/type/press/scroll/wait_for/evaluate/screenshot）
    curl -s -X POST "$KK/api/v1/instances/ins_xxx/actions" -H "Authorization: Bearer $TOKEN" \
      -H 'Content-Type: application/json' -d '{"action":"navigate","url":"https://example.com/"}'
    curl -s -H "Authorization: Bearer $TOKEN" "$KK/api/v1/instances/ins_xxx/actions?limit=20"

    # 截图（base64 + 像素尺寸 + 设备视口）
    curl -s -X POST "$KK/api/v1/instances/ins_xxx/screenshot" -H "Authorization: Bearer $TOKEN" \
      -H 'Content-Type: application/json' -d '{"format":"jpeg","quality":70}'

    # 观察台事件流（SSE；?format=json&since_seq= 轮询兜底）
    curl -s -N -H "Authorization: Bearer $TOKEN" "$KK/api/v1/instances/ins_xxx/events"

    # 续命（只重置空闲计时） / 释放（?force=true 强杀）
    curl -s -X POST -H "Authorization: Bearer $TOKEN" "$KK/api/v1/instances/ins_xxx/keepalive"
    curl -s -X DELETE -H "Authorization: Bearer $TOKEN" "$KK/api/v1/instances/ins_xxx"

    # 连 CDP：ws_url 里已带 ?ticket=...&role=controller，外部客户端只是 CDP 客户端
    #   Playwright            p.chromium.connect_over_cdp(ws_url)
    #   Puppeteer             puppeteer.connect({browserWSEndpoint: ws_url})
    #   chrome-remote-interface CDP({target: ws_url})
    #   chrome-devtools-mcp   npx chrome-devtools-mcp@latest --browserUrl <discovery_url>

口径：实例固定 engine=chromium / driver=nodriver；Playwright 只是外部 CDP 客户端，不是驱动。
五段可复制示例（含策略 -32601、票据、租约、admin 白名单）见 [../docs/api/cdp-guide.md](../docs/api/cdp-guide.md)；AI 口诀见 [../.claude/skills/kunkun-cdp/SKILL.md](../.claude/skills/kunkun-cdp/SKILL.md)。

### 3.1 浏览器供给（`/api/v1/browsers*`，6 项操作）

发行物不内置浏览器（计划书 §9.1）：内核来自「本机安装 / Playwright 缓存 / 应用内托管下载 / 老用户随包目录」四路，接口只做「只读状态 + 异步安装」。

| 方法 | 路径 | scope | 说明 |
|---|---|---|---|
| GET | `/browsers` | `read` | 两引擎候选全表、选中项、托管安装记录、版本矩阵表状态 |
| POST | `/browsers/install` | `admin` | 受理安装任务（202 + `job_id`）；已有安装在跑 → 429 `queue_full`（`reason=install_in_progress`） |
| GET | `/browsers/install/{job_id}` | `read` | 安装任务状态机快照（state / progress / bytes / reason） |
| GET | `/browsers/install/{job_id}/events` | `read` | SSE 进度流（`browser.install.progress` / `succeeded` / `failed`） |
| POST | `/browsers/verify` | `admin` | 对已装托管版本真启动一次（默认 8s 硬超时），失败回写 `status=broken` |
| DELETE | `/browsers/{engine}/{version}` | `admin` | 卸载一个托管版本（有租约 → `reason=lease_held`） |

```bash
H="Authorization: Bearer $TOKEN"
curl -s -H "$H" "$BASE/api/v1/browsers" | python3 -m json.tool          # 状态 + 选中项
curl -s -X POST -H "$H" -H 'Content-Type: application/json' \
  -d '{"engine":"firefox","source":"managed"}' "$BASE/api/v1/browsers/install"
```

- **路径脱敏**：`path` 字段只有在 token 带 `config:read` 时才回绝对路径，否则 `<redacted-path>`；`data.paths_masked` 明确本次是否脱敏。**注意 scope 表里 `read` 蕴含 `config:read`**，因此当前能调 `/browsers` 的 token 都能看到绝对路径——这是刻意写进文档的事实，不要据此假设「看不到路径」。
- **错误码零新增**：复用 `browser_launch_failed`(502) / `internal_error`(500) / `queue_full`(429)，细节在 `details.reason`（`lock_missing` / `unsupported_platform` / `download_failed` / `checksum_mismatch` / `disk_full` / `offline_artifact_missing` / `invalid_artifact` / `probe_failed` / `lease_held` / `install_in_progress`）。
- **`/healthz` 不变**：`browser` 仍是 `firefox_available` / `chromium_available` / `available` 三字段，`ready` 判定不变。
- **MCP 对应**：`kunkun_browser_status`（只读；模型侧**永不返回本机路径**）与 `kunkun_browser_install`（异步安装）。
- **CLI 等价**：`uv run python main.py --browser-status --json` / `--browser-setup --engine all --yes` / `--browser-verify` / `--browser-forget`。

## 4. MCP 直连（v1 只交付 stdio）

**传输口径**：v1 只交付 stdio（本地单机最稳）；HTTP POST /mcp（Streamable HTTP）**推迟到 v2**，
现在调用 POST /mcp 会得到 404 not_found。远程/多客户端场景请先用 stdio + 进程内转接。

客户端配置（Claude Desktop / Cursor / DSH 等 mcpServers 格式）：

    {
      "mcpServers": {
        "kunkun": {
          "command": "uv",
          "args": ["run", "python", "-m", "api_service.mcp_server", "--transport", "stdio",
                   "--base-url", "http://127.0.0.1:8787"],
          "env": {"KUNKUN_API_TOKEN": "kk_..."}
        }
      }
    }

也可以先启动 API 服务再单独起 MCP Server（stdio 进程需要 API 服务在跑）：

    uv run python -m api_service.mcp_server --transport stdio --base-url http://127.0.0.1:8787

MCP Server 支持的方法：initialize / notifications/initialized / tools/list / tools/call / ping；
工具共 **20 个**，与 GET /api/v1/tools.json 是同一份定义（同一份 `api_service/tools.py`）：

- 任务（10）：kunkun_server_status、kunkun_preview_task、kunkun_run_task、kunkun_get_task、
  kunkun_wait_task、kunkun_get_results、kunkun_cancel_task、kunkun_list_devices、
  kunkun_check_proxy、kunkun_get_report；
- 实例（8）：kunkun_instance_create、kunkun_instance_list、kunkun_instance_get、
  kunkun_instance_cdp、kunkun_instance_act、kunkun_instance_screenshot、
  kunkun_instance_actions、kunkun_instance_close；
- 浏览器供给（2）：kunkun_browser_status（只读状态，永不返回本机路径）、
  kunkun_browser_install（异步安装，返回 job_id）。

stdio 冒烟（一次握手 + 列出工具，不需要 API 服务在跑也能看到 tools/list）：

    printf '%s\n%s\n%s\n' \
      '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"smoke","version":"0.0.1"}}}' \
      '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
      '{"jsonrpc":"2.0","id":2,"method":"tools/list","params":{}}' \
      | uv run python -m api_service.mcp_server --transport stdio

预期输出两行 JSON-RPC 响应（initialize 的 result.serverInfo.name=kunkun-api，
tools/list 的 result.tools 长度 20）。

调用工具（需要 API 服务在跑）：

    printf '%s\n%s\n%s\n' \
      '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"smoke","version":"0.0.1"}}}' \
      '{"jsonrpc":"2.0","method":"notifications/initialized"}' \
      '{"jsonrpc":"2.0","id":2,"method":"tools/call","params":{"name":"kunkun_server_status","arguments":{}}}' \
      | KUNKUN_API_TOKEN=kk_... uv run python -m api_service.mcp_server --transport stdio

## 5. 常见故障

| 现象 | 首查 | 处置 |
|---|---|---|
| 401 unauthorized | 请求头是否带 Bearer/X-API-Key；token 是否被吊销 | 重新读取 api_token.txt 或用 admin 重新签发 |
| 403 forbidden_scope | token 的 scopes | 换带对应 scope 的 token（data.missing_scopes 指出缺哪个） |
| 429 rate_limited / queue_full | Retry-After、队列深度 | 降频；调 KUNKUN_API_MAX_CONCURRENCY / QUEUE_SIZE |
| 409 device_pool_empty | 设备库文件是否存在、scan_mode 是否拼错 | 确认 js/DeviceDataEncode.json 或运行期 DeviceDataDecode.json |
| 502 browser_launch_failed | 浏览器是否可解析 | `uv run python main.py --browser-status`；`--browser-setup --engine all --yes`（或装系统 Chrome） |
| 502 browser_launch_failed（浏览器供给） | `/api/v1/browsers` 的 `selected` 是否为空、版本矩阵表是否命中 | 看 `lock_table_origin` 与 `details.reason`（`lock_missing` / `unsupported_platform` / `probe_failed`）；设置页或 `POST /browsers/install` |
| 409 proxy_unreachable | 代理是否加白/可用 | 先用 POST /api/v1/proxies/test 单点验证 |
| 504 task_timeout | limits.timeout_seconds 与任务规模 | 拆任务或放宽 timeout（上限 3600） |
| 422 invalid_spec / invalid_target_url | data.fields[].hint | 按提示改字段；目标 URL 默认拒绝内网/回环 |
| 任务卡 queued | /healthz 的 queue_depth、并发上限 | 检查是否有长任务占槽位；必要时取消或提高并发 |
| 服务重启后任务丢 | 是否被标 interrupted | 用 POST /tasks/{id}/retry 重跑，不要改建 spec |
| webhook 没收到 | callback_url、KUNKUN_API_WEBHOOK_SECRET、回调域名白名单 | 确认 secret 已配置、域名在白名单；看 task_events 里的 callback_failed |
| 实例 CDP 连不上（401 cdp_unauthorized） | 票据是否过期/被 rotate、ws 是否带 `?ticket=`、token 是否有 `instances:cdp` | 重新 `GET /instances/{id}/cdp` 取票据 |
| CDP 连接 409 instance_lease_held | 该实例已有 controller 连接（同时只允许 1 个） | 改 `role=observer` 旁观，或等 60s 租约过期 |
| CDP 命令回 -32601 cdp_policy_denied | 方法是否在策略拦截表（指纹类硬拦 / admin 白名单） | 指纹类改不了（换设备）；`admin_only=true` 的配 `KUNKUN_INSTANCE_CDP_ADMIN_ALLOW` 或用 admin token |
| 实例 409 instance_not_ready | 还在 `preparing`，或 relay 未就绪（ws 回 503） | 轮询 `GET /instances/{id}` 到 ready；看 `/healthz.instances.relay_available` |
| 实例 410 instance_gone | 实例已 `closed`/`expired`/`failed`（崩溃会秒级转 failed） | 实例不可复活，重新创建 |
| 实例 429 instance_limit_reached | 全局/单 token/同设备/单实例连接数上限 | 先释放空闲实例；或调 `KUNKUN_API_MAX_INSTANCES` 等 |
| 实例 409 instance_conflict | 同一台设备已有实例（persist 永久互斥） | 先释放占用者，或换设备（`device.id`） |

## 6. 运行期产物（已加入 .gitignore）

    api_data/            # 默认数据目录：kunkun.db、runs/、api_token.txt、audit/
    runs/                # 引擎默认运行目录（GUI/命令行直跑时）
    api_token.txt        # 引导 admin token 明文（权限 600）
    *.db / *.jsonl       # SQLite 与审计 JSONL
    logs/api/            # API 服务日志

## 7. 测试与自检

    uv run pytest -q                                  # 全量回归
    uv run pytest api_service/tests -q                # API 层
    uvx ruff check api_service libs/kunkun_engine     # 风格自检

发版契约测试：api_service/tests/test_api_contract.py（OpenAPI 快照）、
api_service/tests/test_api_end_to_end_dry_run.py（真实 HTTP dry_run / 取消 / webhook / 真实浏览器冒烟）、
tests/test_version_consistency.py（版本三处一致 + 发版文档）、
api_service/tests/test_cli_dispatch.py（main.py 与打包入口 mainbo.py 的 CLI 分派一致性）。

### ruff 存量告警口径（T15）

ruff 0.17 的默认规则集下，`uvx ruff check api_service libs/kunkun_engine` 仍报 105 处**不可自动修复**的告警
（T15 已执行 `ruff check --fix` 自动修复 51 处，自动可修复项已清零）。剩余项按规则分类保留，
均为显式设计或工具误报，未为消警改动任何行为：

| 规则 | 数量 | 典型位置 | 保留理由 |
|---|---|---|---|
| B008 | 38 | routers/*.py 的 `Depends(...)` / `Query(...)` 默认值 | FastAPI 官方依赖注入写法；改 `Annotated[...]` 需整体重写路由签名，不属于本任务范围 |
| BLE001 | 26 | supervisor / runner_worker / events / automation / proxy 的错误边界 | 调度器与子进程入口**必须**兜底所有异常（否则任务悬挂或进程崩溃），每处都有中文注释说明 |
| PLE1205 | 20 | loguru 日志 `"...{}...", arg` | loguru 用 `{}` 占位，PLE1205 按 stdlib logging 的 `%` 风格检查，属于误报 |
| RUF046 | 13 | `int(round(...))` 之类 | ruff 标记为 unsafe fix（可能改变返回类型/精度），按"不为消警改行为"保留 |
| 其他 | 8 | UP046 / SIM118 / SIM103 / S110 / TRY203 / PIE810 / ISC004 / FURB162 各 1 | 单点风格建议（泛型写法、`in dict.keys()`、try-except-pass 等），语义等价改写不在自动修复范围内 |

配套：`config/configs.py` 的版本常量、`kunkun.spec` 的 hiddenimports 与 docs/releases/ 的发版报告保持一致；
新增/修改代码要求 `ruff check` 通过（本任务新增的 api_service/tests/test_cli_dispatch.py 与
api_service/run.py 的预加载函数均为 0 告警）。
