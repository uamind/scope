# S9 验收报告：A4 / A8 反例集（负向用例）

- 任务：t9 反例与不变量测试（≥8 个反例必须被拦）
- 计划书：[2026-11-25-kunkun-device-spec-registry-plan.md](../plans/2026-11-25-kunkun-device-spec-registry-plan.md)（§五、§七、§九 A4/A8）
- 被测模块：`libs/spec_registry.py`（S1 交付，t1）
- 用例文件：`tests/test_spec_registry_negative.py`（51 个用例：10 例必测反例 + 20 条 §七/§五 补充反例 + 11 条**真实表**反例 + 5 条机件不变量 + 2 条 F1 收口 + 1 条真实库端到端 + 1 条真实表完整性 + 1 条 420dpi 反证；t24 新增真实表 13 例）
- 结论：**A4 / A8 的反例侧通过**；10 条必测反例全部可拦、code 与 path 可定位；F1 已收口（t10）：改用「Android 9 + Chrome/148」上限反例 + 真实库命中上限 1 行的端到端断言

## 复现

```bash
uv run pytest -q tests/test_spec_registry_negative.py   # 51 passed
uvx ruff check tests/test_spec_registry_negative.py      # All checks passed
uvx ruff format --check tests/test_spec_registry_negative.py
```

## A4 / A8 必测 10 例（每条都断言 code 命中 + path 精确匹配 + message 非空）

| # | 反例 | 断言 code | 断言 path |
|---|---|---|---|
| ① | UA `Pixel/1080` vs `width_px=1220` | `ua.pixel_width_mismatch` | `$` |
| ② | 420dpi / `pixel_ratio=2.625`（dpi/160 自洽但不在桶内） | `display.dpr_not_in_bucket` | `$.display.css.pixel_ratio` |
| ③ | Snapdragon 8 Gen 3 + `Mali-G715 Immortalis MC11` | `webgl.renderer_not_in_soc_gpu` | `$.webgl.renderer` |
| ④ | Android 16 + Chrome/120（夹具下限 130；真实表 135） | `ua.chrome_below_min_sdk` | `$` |
| ④b | Android 9 + Chrome/148（真实表 `chrome_max=143`） | `ua.chrome_above_max_sdk` | `$` |
| ④c | Android 10 + Chrome/148（**合法组合**，反证） | 零 Issue | — |
| ⑤ | Xiaomi/15 + `HP1A.250301.001`（`H*` 配 AOSP 厂商） | `os.build_prefix_mismatch` | `$.os.variants[0].build.id` |
| ⑥ | support 15–17 的机型塞 14 / 18 | `os.variant_out_of_support` | `$.os.variants[2].version` |
| ⑦ | 同轮四个壳 variant_index 1,1,1,2 | `round.variant_inconsistent` | `$[3]` |
| ⑧ | Windows NT 桌面 UA（`validate_ua` 与 `validate_model(ua_samples=…)` 两条路） | `ua.desktop_in_mobile_pool` | `$` / `$.ua_samples[0]` |
| ⑨ | 权重 0.44+0.58+0.08=1.10 | `os.variant_weight_sum` | `$.os.variants` |
| ⑩ | 微信 pool[1] 缺 `hex` | `version.hex_missing`（warning，该版本不参与合成） | `$.android.pool[1].hex` |

补充反例（20 条参数化，覆盖 §七 其余规则与 §五/壳/轮内）：屏幕高度自洽、平板三向一致（tag / 对角线上下界）、
`sdk_map` 未登记与 `sdk_int` 不符、variant 重复、`Device/Apple` 不符、UA 系统版本不在 variants、
缺规格时的 `Pixel/` 告警、非法 platform、template 证据不进生产池、版本占比合计/未登记键/版本重复/四元组缺口/app 非法、
壳模板槽位未声明、轮内 `variant_index` 与 `device_id` 缺失。

机件不变量（5 条）：反例起点零 Issue、`_patched` 只改一处、同一反例两次校验逐项相同且有序、
缺查表文件时四条查表规则整体跳过且 `Registries.missing()` 显式列出、反例只在该 variant 上留痕。

## 发现

### F1（已收口，t10 执行）：A8 反例改成双向区间

- t11 把 Chrome×Android 改成双向判定：`Registries.chrome_range_for()` → `(chrome_min, chrome_max)`，
  新增 `ua.chrome_above_max_sdk`；t3 落真实 `specs/os/min_sdk_matrix.json`（8.0.0 / 8.1.0 / 9 的 `chrome_max=143`，
  10–16 的 `chrome_max=null`，16 的 `chrome_min=135`）。
- 结论修正（计划书 §九 A8 已同步）：「Android 10 + Chrome 148」是**合法组合**（10 仍受支持），不得再当反例；
  真实反例是「Android 9 + Chrome/148」→ `ua.chrome_above_max_sdk`。
- 用例变更：`test_reject_04b_android10_chrome148_is_blocked_by_min_sdk_matrix`（xfail）删除，替换为
  `test_reject_04b_android9_chrome148_hits_upper_bound`（夹具表 + 真实表双断言）与
  `test_reject_04c_android10_chrome148_is_legal`（反证：真实表 `chrome_range_for("10") == (84, None)`）；
  新增 `test_real_library_chrome_upper_bound_is_one_row`：legacy 2,474 行命中上限**恰 1 行**
  （browser/android，Android 9，Chrome/144.0.7559.86，MI 6X，Quark/10.9.0.1065）。
- 用例数 36 → 38（t10）→ 51（t24 加真实表 13 例），全绿、无 xfail；验收结果见 [acceptance-20261125.md](./acceptance-20261125.md) 的 A4/A8 段。

## 未做 / 边界

- 未改任何产品代码、schema、任务/结果/API 契约与 14 个错误码；未执行 git commit / push。
- 反例里的查表数据是本文件内的夹具（不依赖 `specs/os`、`specs/hardware` 是否已落盘）；
  S3 落表后 `test_table_rules_skip_without_registries` 仍只证明「缺表不臆造」，不会误判生产表。
- 桌面 UA 的判定沿用 `libs/spec_registry.py` 现有分类（`Windows NT` / `Intel Mac OS X` / `X11; Linux x86_64`），
  未新增用户代理分类口径。
