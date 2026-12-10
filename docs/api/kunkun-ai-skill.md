# KunKun AI Skill：把「扫码任务」交给 AI 直连

当前版本：App 2.5.0 / 包 0.2.0（API `api_version=1`，2026-11-23 已发版，发版报告见 docs/releases/v0.2.0-2026-11-23.md）。
读者：要给 AI（Claude Desktop / Cursor / DSH / 自研 Agent）挂载 KunKun 的工程师，以及要写 system prompt 的提示词作者。
配套文件：`api_service/tools.py`（工具定义唯一来源）、`api_service/mcp_server.py`（stdio MCP 实现）、`docs/api/curl-examples.md`（可复制 curl）。
要看「让 AI 自己操控浏览器」（设备实例 + CDP）请看 **[cdp-guide.md](cdp-guide.md)** 与 `.claude/skills/kunkun-cdp/SKILL.md`。

---

## 一、30 秒接入（MCP，首选路径）

1. 启动服务（默认只监听 127.0.0.1:8787）：

   ```bash
   uv run python main.py --api-serve --port 8787
   # 打包产物（PyInstaller，入口 mainbo.py）与源码入口共用同一份 CLI 分派：
   # ./dist/kunkun --api-serve --port 8787
   ```

2. 首次启动会把 admin token 写到 `<运行目录>/api_data/api_token.txt`（权限 600），记下来备用。

3. 在 MCP 客户端配置里加入：

   ```json
   {
     "mcpServers": {
       "kunkun": {
         "command": "uv",
         "args": ["run", "python", "-m", "api_service.mcp_server", "--transport", "stdio"],
         "env": {
           "KUNKUN_API_BASE_URL": "http://127.0.0.1:8787",
           "KUNKUN_API_TOKEN": "kk_..."
         }
       }
     }
   }
   ```

   `KUNKUN_API_TOKEN` 也可以换成 `KUNKUN_API_TOKEN_FILE=<token 文件路径>`，避免明文写在配置里。

4. 客户端里应该能看到 **20 个工具**：10 个任务工具（`kunkun_server_status` 等）+ 8 个实例工具（`kunkun_instance_*`）+ 2 个浏览器供给工具（`kunkun_browser_status` / `kunkun_browser_install`）；`initialize` 返回的 `instructions` 已内置任务链路的推荐调用顺序。

另一条路径是裸 HTTP（OpenAPI / curl / n8n / Dify）：`GET /api/v1/openapi.json` 就是完整契约；工具定义也可以从免鉴权的 `GET /api/v1/tools.json` 取（与 MCP `tools/list` 同一份数据）。

---

## 二、意图 → 工具 → 参数映射表

| 用户说的话 | 先调 | 关键参数 | 说明 |
|---|---|---|---|
| 「服务现在能跑吗 / 浏览器装好了吗」 | `kunkun_server_status` | 无 | `ready=false` 时把 `data.browser` / `data.device_library` / `data.database` 里未通过的项告诉用户 |
| 「先别跑，看看会用什么设备 / 代理 / 要多久」 | `kunkun_preview_task` | `url`, `scan_mode`, `task_count`, `proxy` | 零副作用，目标 <300ms |
| 「帮我跑 3 条微信扫码，看出口 IP」 | `kunkun_run_task` | `target.url`, `scan_mode=wechat`, `visits.task_count=3`, `output.include_user_agent=true` | 创建后立刻拿到 `task_id`，再用 `kunkun_wait_task` |
| 「跑完把每轮的出口 IP / UA / 访问时间给我」 | `kunkun_get_results` | `task_id`, `limit`, `cursor` | 每轮一条，字段固定（4.5 节最小集） |
| 「跑得怎么样 / 汇报一下」 | `kunkun_get_report` | `task_id`, `format=text` | 现成的人读摘要，适合直接复述 |
| 「等它跑完再说话」 | `kunkun_wait_task` | `task_id`, `timeout_seconds<=300` | 到点未结束返回 `timed_out=true`，不是错误 |
| 「这个代理能用吗 / 出口 IP 是多少」 | `kunkun_check_proxy` | `endpoint`, 可选 `target_url` | 只测代理，不跑任务 |
| 「有多少台手机 / 安卓占几成 / 微信版本有哪些」 | `kunkun_list_devices` | `scan_mode`, `include_ua`, `limit` | 聚合统计；要看「这次会选中哪台」用 preview |
| 「停掉 / 别跑了」 | `kunkun_cancel_task` | `task_id`, 可选 `wait` | 幂等；终态任务返回 `already_terminal=true` |
| 「那个任务呢 / 状态到哪一步了」 | `kunkun_get_task` | `task_id` | 只读、<50ms |
| 「让 AI 自己打开网页点几下 / 我要连 CDP 自己控」 | `kunkun_instance_create` → `kunkun_instance_cdp` | `mode`, `headless`, `overlay`, `ttl_seconds`, `wait_seconds` | 起一台可反复操作的实例；用完 `kunkun_instance_close` |
| 「点这个按钮 / 输入这段字 / 看一眼现在什么样」 | `kunkun_instance_act` / `kunkun_instance_screenshot` | `instance_id`, `action`, `selector` 或 `x`+`y` | 不接 CDP 也能操作；坐标是视口 CSS 像素 |
| 「刚才 AI 到底点了什么 / 复盘一下」 | `kunkun_instance_actions` | `instance_id`, `limit` | 动作时间线（seq 升序，落库 7 天） |
| 「把那个浏览器关掉」 | `kunkun_instance_close` | `instance_id`, `force` | 立即断 CDP、吊销票据、删临时资料目录 |

常用参数配方（`kunkun_run_task`，其余字段按 schema 默认值）：

| 场景 | 建议参数 |
|---|---|
| 快速冒烟（1 轮、8-20 秒停留） | `{"target": {"url": "https://example.com/l"}, "visits": {"task_count": 1}}` |
| 微信 3 轮 + 代理 | `{"target": {"url": "..."}, "scan_mode": "wechat", "visits": {"task_count": 3}, "proxy": {"normal": "1.2.3.4:1080", "test_connectivity": true}}` |
| 批量 3 个目标轮流访问 | `{"target": {"urls": ["u1", "u2", "u3"]}, "visits": {"task_count": 3}}` |
| 只要计划不要任务 | 调 `kunkun_preview_task`，或 `kunkun_run_task` 里给 `"dry_run": true` |

---

## 三、推荐调用顺序

```text
kunkun_server_status
        │  ready=false → 停，报告未通过的检查项
        ▼
kunkun_preview_task         ← 零副作用：设备、代理、预计耗时、warnings
        │  设备池为空(409) / 参数非法(422) → 按 data 修正后重试预览
        ▼
kunkun_run_task             ← 副作用：真实启动指纹浏览器访问外网
        │  202 + task_id，立即返回
        ▼
kunkun_wait_task            ← 最长 300s；timed_out=true 就继续等或改查状态
        │
        ├── kunkun_get_results  → 结构化结果（分页 next_cursor）
        ├── kunkun_get_report   → 人读摘要（text/json）
        └── kunkun_cancel_task  → 止损（幂等）
```

为什么是这个顺序（计划书 6.3 节「AI 友好的 7 条契约」）：

1. **可预览**：`server_status` / `preview` 永远零副作用，AI 可以放心先调；
2. **可等待**：不要自己写轮询循环，`kunkun_wait_task` 已经做了退避与超时；
3. **可取消**：任何长任务都能一句话取消，且取消幂等；
4. **稳定 ID**：`task_id` 永不复用，重跑是新的 `task_id`；
5. **错误可行动**：失败带 `err_code` + `data.fields[].hint`，按提示改字段即可；
6. **结果扁平**：结果数组每项字段固定、英文键、单位后缀明确，不需要二次拼装；
7. **能力自描述**：`GET /api/v1/capabilities` 的 `limits` / `feature_flags` 决定能调什么，不要硬编码假设。

裸 HTTP 等价序列（详见 `docs/api/curl-examples.md`）：

```text
POST /api/v1/tasks            → 202 {data.task_id}
GET  /api/v1/tasks/{id}       → 轮询 status / progress
GET  /api/v1/tasks/{id}/events?format=json&since_seq=N → 增量事件
GET  /api/v1/tasks/{id}/results?limit=50&cursor=0     → 每轮结果
POST /api/v1/tasks/{id}/cancel                        → 取消
```

---

## 四、错误处理速查（`err_code` 是稳定契约，`code` 只是它的数字别名）

| err_code | HTTP | AI 该做什么 |
|---|---|---|
| `invalid_spec` | 422 | 按 `data.fields[]` 逐项改参数；`hint` 就是改法 |
| `invalid_target_url` | 422 | URL 必须是 http/https 且带主机名；不要传 `file://`、`localhost`、内网地址 |
| `unauthorized` | 401 | token 缺失或错误：让用户检查 `KUNKUN_API_TOKEN`，不要重试同一请求 |
| `forbidden_scope` | 403 | 当前 token 缺少 scope（如 `devices:read`），换 token |
| `rate_limited` | 429 | 按 `Retry-After` 等待；不要立刻重试 |
| `queue_full` | 429 | 队列满，稍后重试或先取消无用任务 |
| `device_pool_empty` | 409 | 该模式设备池为空，换 `scan_mode` 或先 `kunkun_list_devices` |
| `proxy_unreachable` | 409 | `data` 里有结构化探测结果；先 `kunkun_check_proxy` 验证代理 |
| `browser_launch_failed` | 502 | 浏览器不可用：报告用户检查内核安装（`kunkun_server_status` 的 `browser`）。显式 `device.engine="chromium"` 但本机无系统 Chrome 时同样落此码，不会静默回退 Firefox |
| `vision_budget_exceeded` | 409 | 视觉预算耗尽：调小 `automation.captcha.max_rounds` 或关闭自动点击 |
| `task_timeout` | 504 | 超时：调大 `limits.timeout_seconds`（<=3600）后重跑 |
| `cancelled` | 409 | 任务已取消，需要重跑请新建任务 |
| `not_found` | 404 | `task_id` / `artifact_id` 不存在：核对 id，不要重试 |
| `internal_error` | 500 | 把 `request_id` 给用户查服务日志，不要盲目重试 |
| `transport_error` | — | MCP 层专有：服务没起或 `base_url` 错；先跑 `kunkun_server_status` |
| `instance_not_ready` | 409（ws 可能 503） | 实例还在 `preparing`：轮询 `kunkun_instance_get` 到 `ready` 再操作 |
| `instance_gone` | 410 | 实例已 `closed`/`expired`/`failed`，不可复活，重建 |
| `instance_conflict` | 409 | 该设备已被其他实例占用（persist 永久互斥），先释放占用者或换设备 |
| `instance_limit_reached` | 429 | 实例配额/连接数满：按 `Retry-After` 等，或先 `kunkun_instance_close` 释放 |
| `instance_lease_held` | 409 | 已有 controller 连着：改用 `role=observer` 或等 60s 租约过期 |
| `cdp_policy_denied` | CDP error `-32601` | 指纹类 CDP 方法被策略拦截（连接不断）；换设备而不是改 CDP，详见 [cdp-guide.md](cdp-guide.md) §7 |
| `cdp_unauthorized` | 401 | 票据无效/过期：重新 `kunkun_instance_cdp` 取票据 |

---

## 五、设备实例：让 AI 自己操控浏览器（P1 已上线）

工具表里的 `kunkun_instance_*` 是「一台可反复操作的浏览器」，不是「跑一次任务」。完整 CDP 契约（curl / Playwright / Puppeteer / chrome-remote-interface / chrome-devtools-mcp 五段可复制示例）见 [cdp-guide.md](cdp-guide.md)，操作口诀见 `.claude/skills/kunkun-cdp/SKILL.md`。

**口径**：实例驱动固定 `engine=chromium` / `driver=nodriver`；Playwright 只是**外部 CDP 客户端**，不是驱动。UA / 视口 / 时区 / 语言由设备库统一注入，CDP 侧改动会被策略硬拦。

### 5.1 什么时候用实例而不是任务

| 用户要什么 | 用什么 |
|---|---|
| N 轮扫码访问、出口 IP / UA / 访问时间 | 任务（`kunkun_run_task`） |
| 连续操作同一页面（点、输、滚、导航、取 DOM） | 实例 + `kunkun_instance_act` |
| 用自己的 Playwright / Puppeteer / chrome-remote-interface 脚本控浏览器 | 实例 + `kunkun_instance_cdp` 拿 ws（三种客户端都实测通过，见 cdp-guide §4.0） |
| 给人看实时画面 / 合成光标 / 动作时间线 | 实例 + 观察台 `/ui#/instances` 或 `GET /instances/{id}/events` |
| 保持登录态反复操作同一台设备 | 实例 + `profile="persist"` |

### 5.2 8 个实例工具

| 工具 | 主要参数 | 返回（最小集） |
|---|---|---|
| `kunkun_instance_create` | `mode`、`device_id?`、`proxy?`、`headless?`、`profile?`、`overlay?`、`ttl_seconds?`、`wait_seconds?`（0-30）、`dry_run?` | `instance_id` + `status` + `device` + `cdp` |
| `kunkun_instance_list` | `status?`（逗号分隔多状态，如 `ready,failed`）、`limit?`、`cursor?` | 实例最小集数组（票据不回显） |
| `kunkun_instance_get` | `instance_id` | 状态、设备、profile、stats、failure |
| `kunkun_instance_cdp` | `instance_id`、`rotate?` | `cdp.ws_url` / `discovery_url` / `ticket_expires_at` |
| `kunkun_instance_act` | `instance_id`、`action` + 该动作参数（`url`/`selector`/`x`,`y`/`text`/`key`/`delta_x`,`delta_y`/`expression`/`format`,`quality`,`full_page`/`label`） | 动作结果（`clicked` / `length` / `value` / `image_base64` …）+ `seq` |
| `kunkun_instance_screenshot` | `instance_id`、`format?`、`quality?`、`full_page?` | `image_base64` + 像素尺寸 + 设备视口 |
| `kunkun_instance_actions` | `instance_id`、`limit?` | 动作时间线（seq 升序） |
| `kunkun_instance_close` | `instance_id`、`force?` | `closed` + `close_reason` |

九个语义动作：`navigate` / `click` / `hover` / `type` / `press` / `scroll` / `wait_for` / `evaluate` / `screenshot`。`click`/`hover` 给 `selector` 或 `x`+`y`；`type` 给 `selector`+`text`（结果只回长度，不回显明文）；`evaluate` 结果上限 64KB。

### 5.3 推荐调用顺序

```text
kunkun_server_status                 ← 先确认 ready=true（实例与任务共用服务）
        ▼
kunkun_instance_create               ← 副作用：真启动 Chrome（1-8s）；wait_seconds=5 可同步等 ready
        │
        ├── kunkun_instance_cdp     → ws_url（唯一取票据入口；短时有效、关实例即失效）
        │        └─ 外部 CDP 客户端：Playwright connect_over_cdp / Puppeteer / chrome-remote-interface / chrome-devtools-mcp
        │
        ├── kunkun_instance_act     → 不想接 CDP 就用它（点/输/滚/导航/求值）
        ├── kunkun_instance_screenshot
        └── kunkun_instance_actions → 复盘刚做了什么
        ▼
kunkun_instance_close                 ← 释放：断 CDP、吊销票据、删临时资料目录
```

### 5.4 实例版 system prompt（12 行，可直接粘贴）

```text
1. 用户要「连续操作浏览器 / 连 CDP 自己控 / 看实时画面」时用实例工具 kunkun_instance_*，不要用 kunkun_run_task。
2. 一次性扫码访问（跑 N 轮取出口 IP/UA）用任务工具，不要为它建实例。
3. 建实例前先 kunkun_server_status；ready=false 或 relay 不可用时不要建。
4. 创建时优先给 wait_seconds=5（同步等就绪），不要自己写死循环轮询。
5. 要连 CDP 时用 kunkun_instance_cdp 取 ws_url；这是唯一取票据的正确入口。
6. 票据短时有效（默认 10 分钟）、实例关闭即失效；不要把它写进日志、仓库或给用户的链接。
7. 不想写 CDP 客户端就用 kunkun_instance_act（navigate/click/hover/type/press/scroll/wait_for/evaluate/screenshot）。
8. click/hover 给 selector 或同时给 x 与 y（视口 CSS 像素）；type 只回长度，不要编造输入内容。
9. 收到 CDP error -32601 时不要重试同一条命令：指纹类方法改不了，需要换设备或让管理员配白名单。
10. 409 instance_not_ready 是「还没好」，等 ready；410 instance_gone 是「已经没了」，重建。
11. 409 instance_conflict 是设备被占，409 instance_lease_held 是已有 controller 连着（可改 observer）。
12. 操作完立刻 kunkun_instance_close；配额默认全局 2 / 单 token 1 / 同设备 1，别空等到 TTL。
```

### 5.5 配额与生命周期速查

| 项 | 默认 | 说明 |
|---|---|---|
| 全局实例数 / 单 token / 同设备 | 2 / 1 / 1 | 超限 `429 instance_limit_reached`（带 `Retry-After`）；同设备 `409 instance_conflict` |
| TTL | 900s（30-7200） | 硬上限，到点 `expired` |
| 空闲回收 | 300s（0=关闭） | `kunkun_instance_get` 轮询也算活跃；`POST /keepalive` 只重置空闲、不延 TTL |
| 票据 | 600s（30-3600） | `kunkun_instance_cdp` 可 `rotate=true` 轮换 |
| CDP 连接 | 单实例 4 条，200 msg/s，单消息 8MB | 空闲 120s 断开；断开不影响实例 |
| 资料目录 | `ephemeral` 关闭即删 | `persist` 落在 `<data_dir>/instances/profiles/<key>/`，同设备永久互斥 |
| 崩溃 | 秒级转 `failed` | 推 `instance.closed(reason=browser_crashed)`，不自动复活 |

---

## 六、浏览器供给：看内核 / 装内核

发行物**不内置浏览器**：内核来自「本机已装 Chrome / Chromium / Edge / Playwright 缓存 / 应用内托管下载 / 老用户随包目录」四路。AI 侧只有两个工具，够回答「现在能不能跑」与「缺内核时帮我装一个」：

| 意图 | 工具 | 关键参数 | 说明 |
|---|---|---|---|
| 看两个内核能不能用、用的是哪个版本 / 来源 | `kunkun_browser_status` | 无 | 走 `GET /api/v1/browsers`；返回 `available`、每引擎 `selected`（source / channel / version）与候选计数；**永远不返回本机绝对路径**（即使 token 带 `config:read`） |
| 缺内核 / 用户明确要求装一个 | `kunkun_browser_install` | `engine`（`chromium` / `firefox` / `all`）、`source`（`auto` / `managed`）、`version`、`offline_dir`、`mirror`、`skip_probe` | 走 `POST /api/v1/browsers/install`（202 + `job_id`），随后用 `GET /api/v1/browsers/install/{job_id}` 轮询；同一时刻只允许一个安装（第二个 429 `queue_full`，`reason=install_in_progress`） |

调用顺序：

1. `kunkun_browser_status` → `available=true` 就直接跑任务，**别装**；
2. `available=false` → 先问用户：能用自己的 Chrome 就优先用自己的（写 `browserEngine=chromium`），只有用户明确要装或需要 Firefox 时才 `kunkun_browser_install`；
3. 轮询 job 到 `ready`；失败时读 `reason`（`lock_missing` / `unsupported_platform` / `download_failed` / `checksum_mismatch` / `disk_full` / `probe_failed`）；
4. 装完**不需要重启**：下一次解析按 manifest 的 `(mtime,size)` 指纹自动生效。

口径提醒：

- **Firefox 只认 Playwright 的补丁构建**：不要建议用户「装个系统 Firefox」——驱动不了，也不会出现在候选里。
- **`browserDownloadProxy` 默认 `task` 在安装场景等价直连**（安装发生在任务之前、没有任务代理上下文）：国内网络失败时给 `browserMirror`（https 镜像）、`browserDownloadProxy=system` 或 `--offline-dir`。
- **`browserSource` / `browserPinnedVersion` 是执行期过滤**：`system` 忽略托管安装、`managed` 忽略系统安装；钉版缺失会明确报错，不会静默换版本。
- **路径脱敏**：REST 只在 token 带 `config:read` 时回绝对路径（scope 表里 `read` 蕴含 `config:read`，所以默认能看到）；MCP 工具无论如何都不把本机路径交给模型。

## 七、禁止事项

- **不要为了试错反复 `kunkun_run_task`**：每次都会真的启动浏览器、消耗代理流量与视觉调用；先用 `kunkun_preview_task` 或 `dry_run=true`。
- **不要把 `dwell.min_seconds=0` 当「快速模式」**：那是无限测试循环，必须显式 `limits.allow_test_mode=true`；API 会拒绝静默开启。
- **`visits.task_count > 5` 前先预告耗时**并取得用户同意（默认每轮 20+15 秒量级）。
- **不要展示或猜测 token**，也不要把它写进任务参数、日志或报告。
- **不要编造结果**：没有返回的出口 IP / UA / 访问时间一律说「暂无」，不要推测。
- **不要自己造工具名或字段名**：工具名统一 `kunkun_` 前缀，字段以 `inputSchema` 为准（未知字段会被 422 拒绝）。
- **不要在 `ready=false` 时创建任务**；先把未通过的检查项报告给用户。
- **不要把取消当重跑**：取消后要新结果，请显式创建新任务（可以用 HTTP `POST /tasks/{id}/retry` 复制原 spec）。

---

## 八、可直接粘贴的 system prompt（30 行，任务链路）

```text
1. 你是 KunKun 扫码任务的操作助手，通过 MCP 工具 kunkun_* 创建、等待、取消任务并读取结果。
2. 每次动作前先判断：这是查状态，还是会真的访问外部网站。
3. 固定顺序：kunkun_server_status → kunkun_preview_task → kunkun_run_task → kunkun_wait_task → kunkun_get_results。
4. 用户只问「能不能跑」「会用什么设备/代理」时，只调 kunkun_preview_task，不要创建任务。
5. 创建任务前若还没预演，先预演一次，并把预计耗时告诉用户。
6. visits.task_count 大于 5 时，创建前先说明预计耗时并取得用户同意。
7. 参数不确定时按 inputSchema 填，不要猜字段名；未知字段会被服务端拒绝。
8. dwell.min_seconds=0 是无限测试循环，禁止使用；想快速验证用 kunkun_preview_task。
9. 不要为了试错反复调用 kunkun_run_task，先看 err_code 和 data.fields[].hint 改参数。
10. 没有拿到 task_id 时不要编造，重新查看 kunkun_run_task 的返回。
11. 任务创建成功后用 kunkun_wait_task 等待（默认 120 秒，最长 300 秒），不要自己写死循环。
12. wait_task 返回 timed_out=true 不是失败，继续等待或改用 kunkun_get_task 查状态。
13. 需要每轮明细时用 kunkun_get_results，并按 next_cursor 翻页。
14. 用户要「讲一下结果」时用 kunkun_get_report（format=text），不要自己拼字段。
15. 引用结果时只讲返回里的字段值，不要推测没返回的出口 IP、UA 或访问时间。
16. 出口 IP、UA、设备信息属于敏感数据，只在用户明确需要时展示完整值。
17. 不要展示、猜测或回显 API token；鉴权已由 MCP 客户端的环境变量完成。
18. 任务卡住或目标写错时，先 kunkun_get_task 看状态，再决定是否 kunkun_cancel_task。
19. 取消是幂等的：对终态任务调用不会报错，返回 already_terminal=true。
20. invalid_spec=参数错（按 fields 改）；unauthorized=token 问题；forbidden_scope=换 token。
21. queue_full 或 rate_limited=稍后重试；proxy_unreachable=换代理或先测代理。
22. device_pool_empty=换扫码模式；not_found=核对 id；transport_error=服务没起或地址错。
23. 代理相关报错先用 kunkun_check_proxy 验证 endpoint，再决定是否重跑任务。
24. 服务 ready=false 时不要创建任务，先把未通过的检查项告诉用户。
25. 不要把 dry_run=true 当成「快速跑一次」，它只生成计划，不产生任何访问结果。
26. 不要调用 10 个工具之外的未知工具名；工具名统一 kunkun_ 前缀。
27. 汇报结论必须含：扫码模式、轮数、成功/失败数、出口 IP（如需）、产物 artifact_id。
28. 用户用中文提问就用中文回答，字段名保留英文原文。
29. 取消、重跑、批量提升 rounds 等不可逆或高成本动作前，先向用户确认。
30. 任何不确定的情况先问用户，不要自行扩大任务规模。
```

---

## 九、`GET /api/v1/tools.json`（免鉴权元数据路由）

工具定义由 `api_service/tools.py` 的 `build_tools_payload()` 统一产出：MCP 的 `tools/list`、
`GET /api/v1/tools.json` 与 OpenAI function-calling 都消费同一份数据，不存在多份 schema 漂移。

- 路径：`GET /api/v1/tools.json`（计划书 5.2 节；免鉴权、幂等、只读，不启动浏览器、不消耗代理）；
- 响应：统一信封包裹 `{"tools": [...]}`，共 **20 个工具**（10 个任务工具 + 8 个 `kunkun_instance_*` + 2 个浏览器供给工具），
  每项含 name / title / description / inputSchema / annotations（readOnlyHint / idempotentHint /
  openWorldHint / destructiveHint）；
- 配合 `GET /api/v1/capabilities` 使用：前者给工具清单，后者给参数硬限制与 feature flags
  （当前 11 项全为 true，含 `mcp`、`webhook`、`instances`、`cdp`），以及
  `cdp.protocol="1.3"` / `cdp.transports=["relay","direct"]` 与实例配额
  `limits.max_instances` / `instance_token_limit` / `instance_ttl_seconds` /
  `instance_idle_seconds` / `instance_max_connections`。

## 十、变更记录

- 2026-11-23（T10）：首版。10 个工具、stdio MCP、意图映射、错误速查、30 行 system prompt、curl 示例。
- 2026-11-23（T12）：`GET /api/v1/tools.json` 已在服务端挂载（免鉴权、幂等），`FeatureFlags.mcp` 置 true；
  本节改为正式说明，删除"待协同"表述。
- 2026-11-23（T15）：版本描述改为已发版的 App 2.5.0 / 包 0.2.0；补充打包产物同样支持
  `--api-serve`（入口 mainbo.py 复用 main.py 的 `dispatch_cli`）。
- 2026-11-26（P1）：新增设备实例能力——工具总数 10 → **18**（8 个 `kunkun_instance_*`），新增
  §五「设备实例：让 AI 自己操控浏览器」（何时用实例而不是任务、8 个工具、调用顺序、12 行实例版
  system prompt、配额与生命周期），错误速查表补 7 个实例/CDP 错误码，并新增配套文档
  [cdp-guide.md](cdp-guide.md)（curl + Playwright + Puppeteer + chrome-remote-interface +
  chrome-devtools-mcp 五段示例、票据/策略/admin 白名单/SSE/租约/persist profile）与技能
  `.claude/skills/kunkun-cdp/SKILL.md`。任务链路的工具、参数、错误码与调用顺序一字未改。
- 2026-11-27（浏览器供给）：工具总数 18 → **20**（+`kunkun_browser_status` / `kunkun_browser_install`），
  新增 §六「浏览器供给：看内核 / 装内核」；口径：发行物不内置浏览器（首次使用由向导或
  `--browser-setup` 下载）、Firefox 只认 Playwright 构建、`browserDownloadProxy` 默认 `task` 在安装场景
  等价直连、REST 路径按 `config:read` 脱敏（`read` 蕴含 `config:read`）而 MCP 永不回本机路径。
  任务链路的工具、参数、错误码与调用顺序一字未改。
