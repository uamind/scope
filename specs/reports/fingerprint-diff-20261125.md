# 指纹差异报告 2026-11-25

- 通道：local:chromium
- 通道类型：本机内核（Chromium / Firefox）
- 目标：model:android:xiaomi:24117rk2cc
- 生成时间：2026-11-25T17:02:35+08:00
- 探针页：js/probe/probe.html sha256=f617c117df2c40fc36eede5b75e64cf7aed5bc54a86b1ff09305797ac7a2fb2f
- 复现命令：uv run python scripts/collect_fingerprint.py --engine chromium --driver playwright --models specs/models/sample.android.jsonl --model-id android:xiaomi:24117rk2cc
- 参与判定字段：display.css.pixel_ratio、display.css.width、display.css.height、display.physical.width_px、display.physical.height_px、webgl.max_texture_size
- 不参与判定字段：webgl.renderer、webgl.vendor、soc.gpu、identity.model（本机 GPU/SoC 与目标机型天然不同，桌面 UA-CH 也没有 model；按预期差异计，不计失败）
- 退出码：real_mismatch=0 → 0（0=只有预期差异/缺值；1=有真缺陷；2=环境不可用）
- 实测 UA：Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) HeadlessChrome/158.0.0.0 Safari/537.36（platform=MacIntel）
- 实测 WebGL：VENDOR=Google Inc. (Apple) · RENDERER=ANGLE (Apple, ANGLE Metal Renderer: Apple M1 Pro, Unspecified Version) · MAX_TEXTURE_SIZE=16384

判定汇总：预期差异（不计失败） 3 · 一致 6 · 实测缺值 1

| 目标 | 字段 | 规范期望 | 实测 | 判定 | 说明 |
|---|---|---|---|---|---|
| model:android:xiaomi:24117rk2cc | display.css.pixel_ratio | 3 | 3 | 一致 | 容差 ±0.01 · 目标 model:android:xiaomi:24117rk2cc |
| model:android:xiaomi:24117rk2cc | display.css.width | 407 | 407 | 一致 | CSS 视口宽度 vs innerWidth（容差 1px） · 目标 model:android:xiaomi:24117rk2cc |
| model:android:xiaomi:24117rk2cc | display.css.height | 904 | 904 | 一致 | CSS 视口高度 vs innerHeight（容差 1px） · 目标 model:android:xiaomi:24117rk2cc |
| model:android:xiaomi:24117rk2cc | display.physical.width_px | 1220 | 1221 | 一致 | 推导值 = screen.width × devicePixelRatio（容差 2px） · 目标 model:android:xiaomi:24117rk2cc |
| model:android:xiaomi:24117rk2cc | display.physical.height_px | 2712 | 2712 | 一致 | 推导值 = screen.height × devicePixelRatio（容差 2px） · 目标 model:android:xiaomi:24117rk2cc |
| model:android:xiaomi:24117rk2cc | webgl.renderer | Adreno (TM) 750 | ANGLE (Apple, ANGLE Metal Renderer: Apple M1 Pro, Unspecified Version) | 预期差异（不计失败） | 归一化去 (TM)/Corporation 后比较（含包含关系） · 目标 model:android:xiaomi:24117rk2cc |
| model:android:xiaomi:24117rk2cc | webgl.vendor | Qualcomm | Google Inc. (Apple) | 预期差异（不计失败） | 归一化比较 · 目标 model:android:xiaomi:24117rk2cc |
| model:android:xiaomi:24117rk2cc | webgl.max_texture_size | 16384 | 16384 | 一致 | 精确比较 · 目标 model:android:xiaomi:24117rk2cc |
| model:android:xiaomi:24117rk2cc | soc.gpu | Adreno (TM) 750 | ANGLE (Apple, ANGLE Metal Renderer: Apple M1 Pro, Unspecified Version) | 预期差异（不计失败） | SoC 规范里的 GPU 名 vs WebGL renderer · 目标 model:android:xiaomi:24117rk2cc |
| model:android:xiaomi:24117rk2cc | identity.model | 24117RK2CC | null | 实测缺值 | Chromium 的 userAgentData.model（Firefox 无该字段 → missing_measured） · 目标 model:android:xiaomi:24117rk2cc |

## 预期差异（不计失败）

本机通道只对屏幕/DPR/视口/纹理上限负责一致；下列字段的差异属于预期（本机是 Mac 的 ANGLE/Metal，目标机型是手机的 Adreno/Mali），**不计失败**：
- webgl.renderer：规范 Adreno (TM) 750 ≠ 实测 ANGLE (Apple, ANGLE Metal Renderer: Apple M1 Pro, Unspecified Version)（归一化去 (TM)/Corporation 后比较（含包含关系） · 目标 model:android:xiaomi:24117rk2cc）
- webgl.vendor：规范 Qualcomm ≠ 实测 Google Inc. (Apple)（归一化比较 · 目标 model:android:xiaomi:24117rk2cc）
- soc.gpu：规范 Adreno (TM) 750 ≠ 实测 ANGLE (Apple, ANGLE Metal Renderer: Apple M1 Pro, Unspecified Version)（SoC 规范里的 GPU 名 vs WebGL renderer · 目标 model:android:xiaomi:24117rk2cc）

## 不一致明细（可直接当回归用例）

- 无：没有真缺陷（real_mismatch=0）。
