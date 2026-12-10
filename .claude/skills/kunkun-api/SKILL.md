---
name: kunkun-api
description: KunKun（万能扫码器）对外 API 与 MCP 的使用说明。当用户要求「跑扫码任务 / 用指纹浏览器访问指定链接 / 取码字链接、出口IP、访问时间、设备信息与 UA / 批量上粉 / 把 KunKun 能力接给 AI（MCP）」时使用。核心口径：先 preview 再 run，任务异步轮询，结果取 results 最小集；鉴权用 Bearer token，并发默认 2，dry_run 用于无浏览器自检。
whenToUse: 需要驱动 KunKun 执行扫码/访问任务、查询任务进度与结果、检查设备池或代理连通性、把 KunKun 挂到 AI 客户端（MCP），或排查 API 服务起不来、任务失败、队列满等问题时。
metadata:
  repo: ~/Works/KunKun
  api_prefix: /api/v1
  default_port: 8787
  entrypoints:
    api: uv run python main.py --api-serve --port 8787
    mcp: uv run python -m api_service.mcp_server --transport stdio
  docs:
    ai: docs/api/kunkun-ai-skill.md
    curl: docs/api/curl-examples.md
    release: docs/releases/v0.2.0-2026-11-23.md
---

# KunKun API 使用

KunKun 提供「移动端指纹浏览器 + 扫码访问」能力，并以**任务**为单位对外。本 Skill 只讲怎么用，不讲实现。

**优先判断**（先选对入口，再动手）：

| 用户要什么 | 用什么 | 是否启浏览器 |
|---|---|---|
| 先看会选哪些设备、代理、预计耗时 | `POST /api/v1/tasks/preview`（同步 200） | 否 |
| 验证链路是否通（无浏览器环境） | `POST /api/v1/tasks` + `dry_run:true`（202 任务） | 否 |
| 真实访问并拿出口 IP / UA / 截图 | `POST /api/v1/tasks`（202 任务） | 是 |
| 只要设备池/代理连通性 | `GET /devices/stats`、`POST /proxies/test` | 否 |
| 让 AI 客户端直接用 | MCP stdio（10 个工具） | 视工具 |

---

## 一、启动与鉴权

```bash
cd ~/Works/KunKun
uv run python main.py --api-serve --port 8787      # 源码
# 打包产物同样支持：./kunkun --api-serve --port 8787

# 首次启动会把引导 token 写到数据目录（默认 ./api_data/api_token.txt）
TOKEN=$(cat api_data/api_token.txt)
curl -s -H "Authorization: Bearer $TOKEN" http://127.0.0.1:8787/healthz | python3 -m json.tool
```

- Token 也可用 `X-API-Key: <token>` 传递；库里只存 hash，**明文只在签发时返回一次**。
- `/healthz`、`/api/v1/version`、`/api/v1/tools.json` 免鉴权；其余按 scope。
- scopes：`read`、`tasks:read`、`tasks:write`、`devices:read`、`proxies:test`、`config:read`、`admin`。
- 签发/吊销子 token（需 `admin`）：`POST /api/v1/admin/tokens`、`GET /api/v1/admin/tokens`、`DELETE /api/v1/admin/tokens/{token_id}`。
- 常用环境变量：

| 变量 | 默认 | 用途 |
|---|---|---|
| `KUNKUN_API_HOST` / `KUNKUN_API_PORT` | `127.0.0.1` / `8787` | 监听地址；对外需 `KUNKUN_API_ALLOW_REMOTE=1` |
| `KUNKUN_API_DATA_DIR` | `<运行目录>/api_data` | DB、token、runs、audit 都在这 |
| `KUNKUN_API_MAX_CONCURRENCY` | `2` | 同时执行任务数 |
| `KUNKUN_API_RATE_LIMIT` | `60` | 每分钟每 token 请求数，0 关闭 |
| `KUNKUN_API_ALLOW_PRIVATE_TARGETS` | 关 | 允许访问内网/回环目标（默认拒绝） |
| `KUNKUN_API_WEBHOOK_SECRET` | 空 | 终态回调 HMAC 密钥，未配则不投递 |

**硬约束**：uvicorn 只能单 worker（队列在进程内），不要加 `--workers`。

---

## 二、5 分钟跑通（真实任务）

```bash
BASE=http://127.0.0.1:8787
H="Authorization: Bearer $(cat api_data/api_token.txt)"

# 1) 预演：看设备、代理、预计耗时（无副作用）
curl -s -H "$H" -H 'Content-Type: application/json' -d '{
  "target": {"url": "https://example.com/landing"},
  "scan_mode": "wechat",
  "visits": {"task_count": 3}
}' $BASE/api/v1/tasks/preview | python3 -m json.tool

# 2) 建任务（202，拿 task_id）
TID=$(curl -s -H "$H" -H 'Content-Type: application/json' \
  -H 'Idempotency-Key: run-20261124-1' -d '{
  "target": {"url": "https://example.com/landing"},
  "scan_mode": "wechat",
  "visits": {"task_count": 3, "scan_count": {"min": 1, "max": 3}, "scan_once_ratio": 0.5},
  "dwell": {"min_seconds": 8, "max_seconds": 20},
  "interval": {"min_seconds": 5, "max_seconds": 15},
  "proxy": {"normal": "1.2.3.4:1080", "test_connectivity": true},
  "browser": {"headless": true, "tag": "ai-run-001"},
  "output": {"report": true, "screenshots": true}
}' $BASE/api/v1/tasks | python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["task_id"])')
echo "task_id=$TID"

# 3) 等终态（也可轮询 GET /tasks/$TID）
curl -s -H "$H" "$BASE/api/v1/tasks/$TID" | python3 -m json.tool

# 4) 取结果最小集
curl -s -H "$H" "$BASE/api/v1/tasks/$TID/results" | python3 -m json.tool
```

无浏览器环境自检（不启浏览器，仅验证链路）：

```bash
curl -s -H "$H" -H 'Content-Type: application/json' -H 'Idempotency-Key: dry-1' -d '{
  "target": {"url": "https://example.com/landing"}, "dry_run": true
}' $BASE/api/v1/tasks          # → 202；轮询到 succeeded，results 为空数组
```

---

## 三、TaskSpec 速查

只列会改行为的字段，未写的用默认值。

| 字段 | 默认 | 说明 |
|---|---|---|
| `target.url` / `target.urls` | 必填 | 二选一；`urls` ≤10 条；仅 http/https |
| `scan_mode` | `wechat` | `wechat` / `browser` / `qq` / `soul` |
| `visits.task_count` | 1 | 1-20，访问轮数（≈设备数） |
| `visits.scan_count.min/max` | 1/3 | 每轮扫码次数，1-20 |
| `visits.scan_once_ratio` | 0.5 | 扫一次的比例（0-1） |
| `dwell.min_seconds/max_seconds` | 8/20 | 每轮停留；**min=0 是无限测试模式**，需 `limits.allow_test_mode=true` |
| `interval.min_seconds/max_seconds` | 5/15 | 轮次间隔 |
| `device.android_ratio` | 0.5 | Android 占比 |
| `device.engine` | `auto` | `auto` = 默认（Firefox 优先，Firefox 不可用才回退 Chromium）；`chromium` = 显式用 Chrome（需系统 Chrome）；`firefox` = 显式 Firefox。**默认不是 Chrome** |
| `device.no_edit_wechat_version` | true | 不改写设备库里的微信版本 |
| `proxy.normal` / `proxy.traffic` | 空 | `ip:port` 默认 SOCKS5；带 scheme 按 HTTP |
| `proxy.no_proxy` | false | 直连（不继承系统代理） |
| `browser.headless` | true | 服务端默认无头 |
| `browser.tag` | `api` | 写 `document.title` 与报告名 |
| `automation.captcha.enabled` | true | 验证码识别；预算由 `limits.max_vision_calls` 控制 |
| `automation.simulate_click.enabled` | true | 拟人点击 |
| `output.callback_url` | 空 | 终态 webhook（需 `KUNKUN_API_WEBHOOK_SECRET` 与主机白名单） |
| `limits.timeout_seconds` | 900 | 60-3600 |
| `limits.max_vision_calls` | 20 | 0-200 |
| `dry_run` | false | true = 只生成计划、不启浏览器，但**仍是任务**（202） |

---

## 四、结果字段（每轮一条）

```json
{
  "visit_index": 1, "status": "succeeded",
  "target_url": "https://example.com/landing", "landing_url": "https://example.com/landing",
  "visited_at": "2026-11-24T14:30:02+08:00", "dwell_seconds": 12,
  "scan_count": 3, "clicked": true, "captcha_solved": false,
  "outbound_ip": "203.0.113.7",
  "user_agent": "Mozilla/5.0 (Linux; Android 14; ...) MicroMessenger/8.0.73 NetType/WIFI",
  "device": {"platform": "Android", "width": 393, "height": 852, "pixel_ratio": 2.75, "renderer": "Adreno (TM) 740"},
  "proxy": {"kind": "socks5", "endpoint": "1.2.3.4:1080"},
  "artifacts": ["art_01J..."]
}
```

字段与业务口径对应：码字链接=`target_url/landing_url`；出口IP=`outbound_ip`；访问时间=`visited_at`+`dwell_seconds`；设备与UA=`device`+`user_agent`。

---

## 五、端点一览

| 方法 | 路径 | scope | 说明 |
|---|---|---|---|
| GET | `/healthz` | — | ready/队列/浏览器/设备库/DB |
| GET | `/api/v1/version` | — | app/包/API 版本 |
| GET | `/api/v1/capabilities` | `read` | 模式、limits、feature_flags |
| GET | `/api/v1/tools.json` | — | 10 个 MCP/function-calling 工具定义 |
| POST | `/api/v1/tasks` | `tasks:write` | 建任务，支持 `?wait=0-30`、`Idempotency-Key`、`dry_run` |
| GET | `/api/v1/tasks` | `tasks:read` | 列表：status（可重复）/tag/created_after/created_before + cursor |
| GET | `/api/v1/tasks/{id}` | `tasks:read` | 状态、progress、summary、error |
| GET | `/api/v1/tasks/{id}/events` | `tasks:read` | SSE（`Last-Event-ID`）或 `?format=json&since_seq=` 增量（含 `next_seq/terminal`） |
| GET | `/api/v1/tasks/{id}/results` | `tasks:read` | 结果分页（limit/cursor=visit_index） |
| POST | `/api/v1/tasks/{id}/cancel` | `tasks:write` | 幂等；`?wait=true` 等落地 |
| POST | `/api/v1/tasks/{id}/retry` | `tasks:write` | 复制 spec 生成新 task_id（不幂等） |
| POST | `/api/v1/tasks/preview` | `tasks:read` | 同步计划（200，无 task_id） |
| GET | `/api/v1/devices/stats` | `devices:read` | 设备池统计；`?mode=`、`?include=ua` |
| POST | `/api/v1/devices/preview` | `devices:read` | 预演设备分配（不启浏览器） |
| POST | `/api/v1/proxies/test` | `proxies:test` | 代理连通 + 出口 IP；失败 409 `proxy_unreachable` |
| GET | `/api/v1/config` | `config:read` | 脱敏只读配置（不写 `setting.ini`） |
| GET | `/api/v1/artifacts/{id}` | `tasks:read` | 产物元信息；`?download=1` 下载 |

统一信封：`{"code":0,"message":"ok","err_code":null,"data":{...},"request_id":"req_..."}`；成功判 `code==0`，失败看 `err_code`。

---

## 六、错误码与处置

| err_code | HTTP | 处置 |
|---|---|---|
| `unauthorized` | 401 | 检查 token 文件/头 |
| `forbidden_scope` | 403 | 换有对应 scope 的 token |
| `rate_limited` | 429 | 按 `Retry-After` 退避，或降并发 |
| `queue_full` | 429 | 队列 100 满，等或减少提交 |
| `invalid_spec` | 422 | 看 `data.fields[].hint` 改字段 |
| `invalid_target_url` | 422 | 仅 http/https；私网/回环默认拒绝 |
| `device_pool_empty` | 409 | 该模式设备池为空或版本过滤后为空 |
| `proxy_unreachable` | 409 | 先 `/proxies/test` 单点验证，确认目标加了白名单 |
| `browser_launch_failed` | 502 | 浏览器不可用（见"常见坑"） |
| `vision_budget_exceeded` | 409 | 提高 `max_vision_calls` 或关验证码 |
| `task_timeout` | 504 | 提高 `limits.timeout_seconds` 或减轮数 |
| `cancelled` | 409 | 已被取消，重跑用 `retry` |
| `not_found` | 404 | task/artifact 不存在 |
| `internal_error` | 500 | 带上 `request_id` 查 `logs/api/` |

---

## 七、MCP：给 AI 直接挂

```bash
# stdio（v1 只支持 stdio；POST /mcp 尚未实现）
uv run python -m api_service.mcp_server --transport stdio
```

客户端配置（环境变量或 token 文件二选一）：

```json
{
  "mcpServers": {
    "kunkun": {
      "command": "uv",
      "args": ["run", "python", "-m", "api_service.mcp_server", "--transport", "stdio"],
      "env": {"KUNKUN_API_BASE_URL": "http://127.0.0.1:8787", "KUNKUN_API_TOKEN": "kk_..."}
    }
  }
}
```

10 个工具：`kunkun_server_status`、`kunkun_preview_task`、`kunkun_run_task`、`kunkun_get_task`、`kunkun_wait_task`、`kunkun_get_results`、`kunkun_cancel_task`、`kunkun_list_devices`、`kunkun_check_proxy`、`kunkun_get_report`。

推荐顺序：`server_status → preview_task → run_task → wait_task → get_results`。
冒烟：`printf '%s\n%s\n' '{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":"2024-11-05","capabilities":{},"clientInfo":{"name":"probe","version":"1"}}}' '{"jsonrpc":"2.0","id":2,"method":"tools/list"}' | uv run python -m api_service.mcp_server --transport stdio` → 两帧 JSON、10 个工具。

---

## 八、常见坑（按踩坑频率）

1. **`dry_run` ≠ `preview`**：`dry_run:true` 走 `POST /tasks`，返回 **202 + task_id**，是真实任务（不启浏览器、results 为空）；`/tasks/preview` 是同步规划（**200、无 task_id**）。想做"先看再跑"用 preview，想验证整链路用 dry_run 任务。
2. **`dwell.min_seconds=0` 会被拒**：这是无限测试循环，必须 `limits.allow_test_mode=true`，否则 422。日常不要开。
3. **浏览器缺失**：本机若无 Playwright 浏览器（`~/Library/Caches/ms-playwright` 不存在），`firefox` 不可用，健康检查里 `firefox_available=false`；此时用 `device.engine="chromium"`（系统 Chrome），否则任务落 `browser_launch_failed`。反向也要注意：**显式 `device.engine="chromium"` 但本机没有系统 Chrome**（`KUNKUN_CHROME_PATH` 未设且自动解析失败）时同样落 `browser_launch_failed(502)`，不会静默回退 Firefox——装 Chrome、设 `KUNKUN_CHROME_PATH`，或把 `engine` 改回 `auto`/`firefox`。桌面 GUI 勾了「使用 Chrome」属于同一个显式入口，桌面选择**不会**串进 API 任务。
4. **并发与队列**：线程默认 2 个任务并发（`KUNKUN_API_MAX_CONCURRENCY`），每 token 1 个；队列 100。批量场景别一次提交几十个，按批 + 退避。
5. **目标 URL 受限**：默认拒私网/回环/云元数据（`127.0.0.0/8`、`169.254.0.0/16` 等）；本地联调要显式 `KUNKUN_API_ALLOW_PRIVATE_TARGETS=1`。
6. **webhook 静默不投**：没配 `KUNKUN_API_WEBHOOK_SECRET` 或 `callback_url` 主机不在白名单时不会投递；投递失败只落 `callback_failed` 事件，不改任务状态。
7. **API 不写配置**：`GET /config` 是脱敏只读；改行为请改 TaskSpec 字段，不要指望改 `setting.ini` 生效。
8. **事件去重**：任务级事件（queued/started/succeeded/failed）各一次，`visit.*` 按轮次重复；SSE 收到终态即结束，续传用 `Last-Event-ID` 或 `since_seq`。

---

## 九、自检清单

- `curl -s $BASE/healthz` → `ready:true`；看 `browser.available`、`device_library.device_count`、`database.ok`。
- `curl -s -H "$H" $BASE/api/v1/capabilities` → `feature_flags` 是否全 true、`limits` 是否符合预期。
- 任务失败先看 `GET /tasks/{id}` 的 `error` 与 `GET /tasks/{id}/events?format=json`。
- 服务端日志：`api_data/../logs/api/<date>.log`（服务级）与 `api_data/runs/<task_id>/logs/`（任务级）。
- 改代码后回归：`uv run pytest -q`（当前基线 920 passed）。

**何时不要用 API**：只想看某个设备 UA 的原始字段 → `GET /devices/stats?include=ua`；只想确认代理是否通 → `POST /proxies/test`；两者都不需要建任务。
