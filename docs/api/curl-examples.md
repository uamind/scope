# KunKun API：5 条可直接复制的 curl

配套文档：`docs/api/kunkun-ai-skill.md`（AI 直连与工具映射）、`docs/plans/2026-11-23-kunkun-api-service-plan.md`（契约来源）。

## 前置（一次即可）

```bash
export KUNKUN_API_BASE_URL="http://127.0.0.1:8787"
export KUNKUN_API_TOKEN="$(cat ./api_data/api_token.txt)"   # 首次启动服务时生成，权限 600
```

约定：

- 所有响应都是统一信封 `{"code":0,"message":"ok","err_code":null,"data":{...},"request_id":"req_..."}`；
- 成功判定是 **HTTP 2xx 且 `code == 0`**，AI 只需看 `err_code`；
- 下面示例里的 `tsk_01JB8Q2M4X` 换成你创建任务时返回的 `data.task_id`。

---

## 1. 创建任务（异步，支持幂等键）

```bash
curl -sS -X POST "$KUNKUN_API_BASE_URL/api/v1/tasks" \
  -H "Authorization: Bearer $KUNKUN_API_TOKEN" \
  -H "Content-Type: application/json" \
  -H "Idempotency-Key: 7f3c9a2e-demo-0001" \
  -d '{"target":{"url":"https://example.com/landing"},"scan_mode":"wechat","visits":{"task_count":3},"dwell":{"min_seconds":8,"max_seconds":20},"interval":{"min_seconds":5,"max_seconds":15},"browser":{"headless":true,"tag":"ai-run-001"},"output":{"report":true,"screenshots":true},"limits":{"timeout_seconds":900,"max_vision_calls":20}}'
```

返回 `202`：`data.task_id`、`data.poll_url`、`data.stream_url`、`data.results_url`、`data.cancel_url`、`data.expires_at`。
同一个 `Idempotency-Key` 且 spec 完全一致时，24 小时内重放返回 `200` 与同一 `task_id`。

## 2. 查询任务状态与进度

```bash
curl -sS "$KUNKUN_API_BASE_URL/api/v1/tasks/tsk_01JB8Q2M4X" \
  -H "Authorization: Bearer $KUNKUN_API_TOKEN"
```

看 `data.status`（queued/preparing/running/succeeded/failed/cancelled/timed_out/interrupted）与
`data.progress`（planned_visits/completed_visits/succeeded/failed/current_visit）。

## 3. 等结果（SSE 事件流，终态自动结束）

```bash
curl -sS -N "$KUNKUN_API_BASE_URL/api/v1/tasks/tsk_01JB8Q2M4X/events" \
  -H "Authorization: Bearer $KUNKUN_API_TOKEN" \
  -H "Accept: text/event-stream"
```

帧格式为 `event:` / `id:` / `data:` 三段 + 空行；每 15 秒一次 `event: heartbeat`；
断线重连时把最后的 `id` 放进 `Last-Event-ID` 头即可续传。
不想用 SSE 就轮询增量 JSON：`GET /api/v1/tasks/tsk_01JB8Q2M4X/events?format=json&since_seq=0`，用 `data.next_seq` 继续。

## 4. 取结果（每轮最小集，分页）

```bash
curl -sS "$KUNKUN_API_BASE_URL/api/v1/tasks/tsk_01JB8Q2M4X/results?limit=50&cursor=0" \
  -H "Authorization: Bearer $KUNKUN_API_TOKEN"
```

`data.results[]` 每项字段固定：`visit_index/status/target_url/landing_url/visited_at/dwell_seconds/scan_count/clicked/captcha_solved/outbound_ip/user_agent/device/proxy/artifacts`。
翻页把 `data.next_cursor` 传给下一次 `cursor`；`null` 表示没有更多。

## 5. 取消任务（幂等）

```bash
curl -sS -X POST "$KUNKUN_API_BASE_URL/api/v1/tasks/tsk_01JB8Q2M4X/cancel?wait=false" \
  -H "Authorization: Bearer $KUNKUN_API_TOKEN"
```

排队中的任务立即变 `cancelled`；运行中的任务先登记取消位再走三级取消。
对终态任务重复调用不会报错，返回 `data.already_terminal=true` 与原状态。

---

## 6. 浏览器供给（状态 / 安装 / 进度 / 验证 / 卸载）

发行物不内置浏览器：内核由 GUI 向导或 `--browser-setup` 下载到 `<运行期目录>/browsers/`，接口只做「只读状态 + 异步安装」。

```bash
H="Authorization: Bearer $KUNKUN_API_TOKEN"

# 1) 看两个引擎的候选与选中项（path 只在 token 带 config:read 时回绝对路径）
curl -sS -H "$H" "$KUNKUN_API_BASE_URL/api/v1/browsers" | python3 -m json.tool

# 2) 受理一次托管安装（202；已有安装在跑 → 429 queue_full / reason=install_in_progress）
JOB=$(curl -sS -X POST "$KUNKUN_API_BASE_URL/api/v1/browsers/install" \
  -H "$H" -H 'Content-Type: application/json' \
  -d '{"engine":"firefox","source":"managed"}' \
  | python3 -c 'import json,sys; print(json.load(sys.stdin)["data"]["job_id"])')

# 3) 轮询任务状态（state: precheck → downloading → … → ready）
curl -sS -H "$H" "$KUNKUN_API_BASE_URL/api/v1/browsers/install/$JOB" | python3 -m json.tool

# 4) 订阅进度（SSE：browser.install.progress / succeeded / failed）
curl -sN -H "$H" "$KUNKUN_API_BASE_URL/api/v1/browsers/install/$JOB/events"

# 5) 对已装托管版本真启动一次（失败回写 status=broken）
curl -sS -X POST "$KUNKUN_API_BASE_URL/api/v1/browsers/verify" \
  -H "$H" -H 'Content-Type: application/json' -d '{"engine":"firefox"}'

# 6) 卸载一个托管版本（有租约 → reason=lease_held）
curl -sS -X DELETE -H "$H" \
  "$KUNKUN_API_BASE_URL/api/v1/browsers/firefox/1509"
```

要点：

- 错误码**零新增**：`browser_launch_failed`(502) / `internal_error`(500) / `queue_full`(429)，细节在 `details.reason`。
- `/healthz` 的 `browser` 仍是三字段，浏览器供给的详细状态只在 `/api/v1/browsers`。
- 路径脱敏：`data.paths_masked` 说明本次是否脱敏；scope 表里 `read` 蕴含 `config:read`，所以默认能看到绝对路径。
- 国内网络：`browserMirror` 或 `browserDownloadProxy=system`（默认 `task` 在安装场景等价直连）。

---

## 附：常见错误响应

```json
{
  "code": 422,
  "message": "任务参数校验失败",
  "err_code": "invalid_spec",
  "data": {
    "hint": "请按 data.fields[] 修正对应字段后重试",
    "retriable": false,
    "fields": [{"field": "visits.task_count", "message": "Input should be less than or equal to 20", "hint": "取值超出允许上限"}]
  },
  "request_id": "req_9f1a2b3c4d5e"
}
```

错误码表与处理动作见 `docs/api/kunkun-ai-skill.md` 第四节；契约源码见 `api_service/tools.py` 与 `api_service/mcp_server.py`。
