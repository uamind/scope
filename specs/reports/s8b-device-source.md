# S8b 设备源默认回退、显式源优先级与加载过滤（t21/t25）

## 默认源

- KUNKUN_DEVICE_SOURCE 未设置或非法：**legacy**（今天的路径优先级：运行目录 > 内置 js/ > 加密配置）。
- 显式 KUNKUN_DEVICE_SOURCE=compiled|specs：**压过运行目录同名 DeviceDataDecode.json**；
  即使仓库根存在 legacy 库，也读 generated/device_config.v2.json 或 specs/。
- 显式源不可用（compiled 缺 generated / specs 缺 specs/）：WARNING 并回退 legacy，
  不静默。
- 非法值告警并回落 legacy。

## 实际生效源 source_effective

- resolve_device_config_with_source() 返回 (path, source_effective)；
  resolve_device_config_file() 保留旧签名。
- 每次解析写 INFO：source_effective=<specs|compiled|legacy> path=<具体路径>。
- load_device_pool_with_stats() 的 stats 同样带 source / source_effective；
  回退后的 legacy 路径不会被误标成 compiled 再过滤。

## 加载过滤（防 int(None)）

source ∈ {compiled, specs} 时，load_device_pool 在 normalize 前按原始字段丢弃缺少
width / height / renderer 的行（Playwright/KunScan 对这三个字段硬取 int）。legacy
不过滤，保持今天行为。

过滤计数通过 load_device_pool_with_stats() 返回并写 WARNING 日志：
candidates / kept / removed / removed_by_group / removed_by_field。

当前 generated/device_config.v2.json（t7 产物，S3/S4 未合入）实测：

| 模式 | candidates | kept | removed | 缺 width | 缺 height | 缺 renderer |
|---|---:|---:|---:|---:|---:|---:|
| wechat | 924 | 0 | 924 | 834 | 834 | 924 |
| browser | 760 | 0 | 760 | 670 | 670 | 760 |
| qq | 495 | 0 | 495 | 405 | 405 | 495 |
| soul | 924 | 0 | 924 | 834 | 834 | 924 |

因此默认 compiled 会让池为空并走既有 device_pool_empty；不会再把 null 交给
int()。API hint 与 planner hint 已说明「该源缺指纹字段，等 S3/S4 采集或改用 legacy」。

## 何时可以把默认切回 compiled

同时满足以下条件后再把 DEFAULT_DEVICE_SOURCE 改回 compiled：

1. 重新运行编译器后，generated/device_config.v2.json 的每个目标行
   width/height/renderer 均非 null（S3/S4 采集字段已合入 specs 并编译）；
2. 对 wechat/browser/qq/soul 调 load_device_pool_with_stats()，removed 全为 0；
3. 默认内核（Firefox）与 Chromium 的引擎冒烟/真实 Chrome 用例用 compiled 跑绿；
4. scripts/compile_specs.py --check 与两次 --write cmp 一致；
5. 仍保留 legacy 回滚开关与测试。

## 验收

- 默认 legacy：现有设备/fallback 用例通过，三档开关用例通过。
- 显式优先级：env=compiled + 仓库根 DeviceDataDecode.json → 必须读 generated/；
  env=specs 同理读 specs/；env=legacy/未设置 → 运行目录文件仍优先；
  env=compiled 且 generated 缺失 → WARNING + 回退运行目录/内置，不静默。
- compiled：不完整行剔除计数正确；全空池 select 返回空、不触发 int(None)；
  repo 产物过滤后为空；specs 同样剔除并返回空池。
- 全量 pytest 回归；未改生成器/编译器、数据、契约、错误码。
