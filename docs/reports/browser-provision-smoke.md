# 浏览器供给冒烟记录（T13 / 计划书 §13.1）

> 本文件由 `scripts/smoke_browser_provision.py` 生成：每次运行覆盖「最近一次运行」，
> 并在「三平台记录」表里按 `平台/架构/引擎` upsert 本机那一行（其余平台的行保留）。
> 需要写分析请改计划书或 CHANGELOG——手改这里会在下次运行时被覆盖。

## 最近一次运行

| 项 | 值 |
|---|---|
| 时间 | 2026-11-27T14:37:34+08:00 |
| 宿主 | darwin / arm64 / CPython 3.12.12 |
| 引擎口径 | chromium（install=False probe=True task=False） |
| 供给模式 | auto |
| 版本矩阵表 | /Users/crymang/Works/KunKun/libs/browser_provision/browsers.lock.json（2026-11-27） |
| 命令 | uv run python scripts/smoke_browser_provision.py --engine chromium --json |
| 结论 | **通过**（exit 0） |

### 步骤

| 引擎 | 步骤 | 状态 | 详情 |
|---|---|---|---|
| chromium | detect | pass | system stable — /Applications/Google Chrome.app/Contents/MacOS/Google Chrome |
| chromium | probe | pass | 启动成功（chromium, headless, 0.59s）（墙钟 0.72s） |

## 三平台记录

| 平台 | 架构 | 引擎口径 | 结果 | 退出码 | 运行时间 | 关键证据 |
|---|---|---|---|---|---|---|
<!-- smoke:rows:start -->
| darwin | arm64 | chromium | pass | 0 | 2026-11-27T14:37:34+08:00 | chromium:pass(system/— probe=ok) |
| darwin | arm64 | firefox | unavailable | 2 | 2026-11-27T09:29:46+08:00 | firefox:unavailable(playwright_cache/rev1509) |
| linux | x86_64 | all | pass | 0 | 2026-11-27T14:38:58+08:00 | chromium:pass(probe=ok task=ok)；firefox:pass(probe=ok task=ok) |
<!-- smoke:rows:end -->

## 判定口径

- **0 通过**：请求的每个引擎都发生了真实的启动验证（`probe` 通过，或 `--task` 会话通过、内核一致、`engine_mismatch=False`），且没有断言失败；纯净机 `detect=unavailable → --install → 装好再探测` 是正常路径，装上并真的启动成功即记通过；
- **1 断言失败**：产品行为与契约不符（选中路径不存在／装完 manifest 没登记／会话用了别的内核／非环境类错误码），要查代码；
- **2 环境不可用**：缺浏览器、探针起不来（无图形会话、缺系统库）、版本矩阵表缺失、下载失败、`SCOPE_BROWSER_PROVISION=legacy` 回滚模式，或**没有发生任何启动验证**（`--skip-probe`、只装不验、全 skipped）——只是**没有结论**，不是通过。

三平台怎么跑（计划书 §十四 R12）：

```bash
# macOS / Windows：桌面会话里直接跑
uv run python scripts/smoke_browser_provision.py --engine all --json
# Linux：没有 X/Wayland 时套 xvfb
xvfb-run -a -s "-screen 0 1280x1024x24" \
  uv run python scripts/smoke_browser_provision.py --engine all --json
```
