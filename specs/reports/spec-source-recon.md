# 机型规格与浏览器指纹采集源侦察报告（S3，50 机型抽样）

- 日期：2026-11-25（Asia/Shanghai）
- 计划书：docs/plans/2026-11-25-kunkun-device-spec-registry-plan.md §6.1 / §6.3 / §十一 开放问题 3
- 结论口径：本报告回答一个开放问题——规格采集该用哪些源。数字全部实测，不是估计；
  拿不到出处的字段一律 null，不进池、不猜。
- 原始数据：specs/evidence/spec_db/20261125.recon.json（50 机型 × 各源逐条结论 + sha256）
  与 specs/evidence/spec_db/20261125.jsonl（逐字段证据行，带 source/ref/sha256/fetched_at）

---

## 一、结论（先看这个）

1. **规格字段（分辨率 / SoC / GPU）只有一个源真正可用：PhoneDB**。
   50 机型抽样里 35 台能解析出设备页（70%），四类字段命中率 70%（GPU 40%）。
   其余公开规格站全部被自动化防线挡住：GSMArena 50/50 命中 Cloudflare Turnstile，
   Kimovil 50/50 返回 403，DeviceSpecifications 50/50 是 JS 壳。
2. **物理密度 dpi 没有任何公开网页源**。PhoneDB 只给物理 PPI（Pixel Density 526 PPI），
   那不是 Android 的逻辑密度（ro.sf.lcd_density）。所以采集器把 density_dpi 一律落
   status=missing / detail=source_reports_ppi_only，**不拿 PPI 四舍五入成密度桶**；
   这个字段只能由真机 props（S4）或厂商设备树 system.prop 补。
3. **身份字段**用 device_faker_config（MIT，44% 命中）与 Google Play supported_devices.csv
   （64% 命中）互补；两者都不含任何屏幕/SoC 数据，别当规格库用。
4. **许可**：device_faker_config 是 MIT，可放心取；PhoneDB/GSMArena/Kimovil/
   DeviceSpecifications 都是站点版权内容，**只能做一次性本地证据（ref + sha256 留痕），
   不进发行物、不批量镜像**。wikipedia（CC BY-SA）许可最干净但 0% 命中。
5. **矩阵回填**：min_sdk_matrix.json 已升级为双向区间，chrome_max 覆盖
   **Android 8.0.0 / 8.1.0 / 9**（值 143），其余版本按官方文档仍受支持或缺乏出处，
   写 null（不拦，不产生假阳性）。

---

## 二、抽样方法（可复现）

- 机型池：现有设备库 js/DeviceDataDecode.json 的 Android UA，按
  「(Linux; Android {n}; …) 去掉 Build/… 后的最后一个有效段」抽机型串，
  得到 600 个唯一机型；按机型串稳定排序后用 seed=20261125 抽 50 个（sort 后再回排）。
- 抽样命令（结果落 specs/evidence/spec_db/20261125.recon.json）：

  ~~~bash
  uv run python scripts/collect_device_specs.py --recon \
      --sample-from-library js/DeviceDataDecode.json --recon-sample 50 \
      --sources phonedb,device_faker_config,play_catalog \
      --rate 4 --timeout 25 --recon-json specs/evidence/spec_db/20261125.recon.json
  ~~~

- 判据（各源同一把尺子）：能解析到「这台机」的页面/记录 → resolved；
  页面里出现 resolution 正则、PPI 正则、SoC 品牌词、GPU 品牌词 → 该字段命中。
  反爬标记（Turnstile / cf-browser-verification / Just a moment）→ 记 blocked，
  与「查不到这台机」分开计数。
- 频控：每域名 4 请求/秒（--rate 4）；缓存命中 227 次，实际新请求 61 次。

---

## 三、覆盖率实测（50 机型）

| 源 | 许可 | 可自动化 | 身份命中 | 解析成功 | 分辨率 w/h | PPI | SoC | GPU | 主要失败原因 |
|---|---|---|---:|---:|---:|---:|---:|---:|---|
| PhoneDB | 站点版权（禁止再分发） | 是（POST 搜索 + 设备页） | 35/50 (70%) | 35/50 (70%) | 70% | 70% | 70% | 40% | 14 台型号不在索引；1 次 TLS 连接被断 |
| device_faker_config | **MIT** | 是（单文件 bundle） | 22/50 (44%) | 22/50 | 0% | 0% | 0% | 0% | 只有身份字段；28 台型号不在模板库 |
| Google Play 设备目录 CSV | Google 公开数据集 | 是（1 个文件） | 32/50 (64%) | — | 0% | 0% | 0% | 0% | 只有身份字段（Retail Branding / Marketing Name / Device / Model） |
| GSMArena | 站点版权（禁止抓取/再分发） | **否** | 0 | 0 | 0% | 0% | 0% | 0% | 50/50 命中 Cloudflare Turnstile 人机校验 |
| DeviceSpecifications | 站点版权（禁止抓取/再分发） | **否** | 0 | 0 | 0% | 0% | 0% | 0% | 50/50 搜索页是 JS 壳，服务端无结果 |
| Kimovil | 站点版权（禁止抓取/再分发） | **否** | 0 | 0 | 0% | 0% | 0% | 0% | 50/50 返回 HTTP 403（Cloudflare） |
| Wikipedia（MediaWiki API） | CC BY-SA 4.0 | 是 | 0 | 0 | 0% | 0% | 0% | 0% | 37 台无条目、13 台条目名对不上机型串 |

补充：**正式采集链路（不是侦察）**在 specs/models/android.jsonl 的真实机型上跑通：
12 台机型 → PhoneDB 10 台解析成功（83%），分辨率/PPI/SoC 10/10 命中，
GPU 7/10，density_dpi 10/10 明确落 missing。证据见
specs/evidence/spec_db/20261125.jsonl（144 行，逐字段带 ref + sha256）。

---

## 四、许可与合规要点（决定能不能进发行物）

| 源 | 结论 | 落地做法 |
|---|---|---|
| device_faker_config（MIT，pin commit） | 可再分发（保留版权声明） | S2 身份源；本仓只在 specs/pinned.json 记 commit + sha256 |
| PhoneDB / GSMArena / Kimovil / DeviceSpecifications | 站点版权，禁止抓取与再分发 | 只作一次性本地证据：ref 存 URL、sha256 存原始响应摘要，证据文件不随发行物打包 |
| Google Play supported_devices.csv | 公开数据集，用途不明示 | 只用于交叉核对身份，不落盘再分发 |
| Wikipedia | CC BY-SA 4.0（需署名、同许可） | 命中率太低，只作补充 |

采集合规动作：默认 UA 自称 KunKun-spec-collector（不伪装浏览器）；按域名限速；
命中缓存不再请求；遇到人机校验直接记 blocked 并停止该源，不绕。

---

## 五、字段级结论

| 字段 | 能从网页源拿到吗 | 说明 |
|---|---|---|
| display.physical.width_px / height_px | 能（PhoneDB 70%） | Resolution 1440x3200 按原样落，不做旋转/归一 |
| display.physical.ppi | 能（PhoneDB 70%） | 物理 PPI，单独成字段，不参与 DPR 判定 |
| display.physical.density_dpi | **不能** | 逻辑密度只在真机（ro.sf.lcd_density）或厂商设备树里；缺就是 null |
| soc.chipset | 能（PhoneDB 70%） | 取 PhoneDB 的 CPU 字段，规范到去掉年份/位数后的营销名 |
| soc.gpu | 部分（PhoneDB 40%） | 取 Graphical Controller 串；WebGL renderer 串（Adreno (TM) 750）仍需真机探针 |
| display.css / pixel_ratio | 不能（推导） | 由 physical ÷ DPR 推导，需通过 §七 不变量，不属于采集 |

---

## 六、Chrome × Android 双向兼容矩阵（min_sdk_matrix.json 升级）

### 6.1 为什么必须双向

原来的表只有 Chrome 下限，所以「Android 10 + Chrome 148」这种旧系统配新 Chrome
拦不住——而这正是库内 42 行（Android ≤10 配 Chrome ≥130）的真实缺陷形态。
现在每条值升级为 {chrome_min, chrome_max} 对象，数字形态仍向后兼容（= chrome_min）。

### 6.2 两个方向的出处

| 方向 | 语义 | 数据来源 | 粒度 / 偏宽方向 |
|---|---|---|---|
| chrome_min | 该 Android 版本上最低可能出现的 Chrome 主版本 | chromiumdash（Chrome for Android 稳定版首发日期）× Android 开发者文档（各版本 SDK Revision 1 年月） | 取平台 SDK 发布月起第一个 Chrome 稳定版；偏宽（宁可少拦） |
| chrome_max | 该版本最后一个仍被官方文档列为支持的 Chrome 主版本 | Google「Chrome browser system requirements」页的 Wayback 月度快照（官方页在快照日期写 Android X or later / Android 8.0 Oreo） | 取「官方文档已抬高最低要求」那天的最新 Chrome；偏宽（宁可少拦） |
| 取不到 | — | — | 写 null；null 只让判定不拦，不产生假阳性 |

每条 (版本, 方向) 的 URL 与 sha256 都落在
specs/evidence/spec_db/20261125.jsonl（field = os.min_sdk_matrix.<版本>.<方向>），
另有三条来源清单行（chromiumdash / android_platforms / chrome_requirements_wayback）。

### 6.3 落地值（2026-11-25 采）

| Android | chrome_min | chrome_max | 出处摘要 |
|---|---:|---:|---|
| 8.0.0 | 61 | 143 | 首发 2017-08 → M61；2026-01 官方要求已抬到 Android 10+ → 上界 M143 |
| 8.1.0 | 63 | 143 | 2017-12 → M63；上界同上 |
| 9 | 69 | 143 | 2018-08 → M69；上界同上 |
| 10 | 84 | null | 2020-07（Revision 5）→ M84；当前官方文档仍支持 Android 10+ |
| 11 | 84 | null | 2020-07 → M84 |
| 12 | 99 | null | 2022-03 → M99 |
| 13 | 103 | null | 2022-06 → M103 |
| 14 | 115 | null | 2023-06 → M115 |
| 15 | 126 | null | 2024-06 → M126 |
| 16 | 135 | null | 2025-03 → M135 |
| 17 | null | null | Android 17 尚无平台发布记录（未发布），两端都留空 |

### 6.4 覆盖率四分类（按 specs/models/android.jsonl 实际用到的版本）

| 分类 | Android 版本 | 条数 |
|---|---|---:|
| 有 min + 有 max（双向都拦） | 8.0.0, 8.1.0, 9 | 3 |
| 只有 min（只拦太旧的 Chrome） | 10, 11, 12, 13, 14, 15, 16 | 7 |
| 只有 max | — | 0 |
| 都缺（不拦） | 17 | 1 |

**chrome_max 覆盖了哪些 Android 版本**：8.0.0 / 8.1.0 / 9（值均为 143）。
这三档正是「旧系统配新 Chrome」缺陷的高发区：Android 9 + Chrome 148 现在会被
chrome_max=143 拦下；Android 10 及以上按当前官方文档仍受支持，chrome_max 留 null，
不会误杀合法组合。

### 6.5 复现

~~~bash
uv run python scripts/collect_chrome_matrix.py \
    --out specs/os/min_sdk_matrix.json \
    --evidence specs/evidence/spec_db/$(date +%Y%m%d).jsonl
# 只看计划、不联网不写盘
uv run python scripts/collect_chrome_matrix.py --dry-run
~~~

### 6.6 已知限制（必须写进下游任务）

- 快照粒度是**月**：chrome_max 记的是「官方文档已经抬高要求」那天的最新 Chrome，
  比真实下线版本可能高 1–2 个里程碑（偏宽、不误杀）。要做到单里程碑精度，需要
  Chrome 逐版本发布说明或 APK minSdk 记录，目前没有可自动化的官方出处。
- chrome_min 用 SDK Revision 1 年月（比消费者开卖日早），因此同样偏宽。
- Android 17 未发布，两端留空；等平台页出现 17 的 Revision 表后再采一次即可。

---

## 七、源偏好建议（回答计划书 §十一 开放问题 3）

1. **规格（分辨率 / SoC / GPU）：PhoneDB 作为唯一自动化证据源，但只做本地证据。**
   命中率 70%、字段规整、POST 搜索稳定；代价是站点版权——所以 evidence 里只留
   ref + sha256 + fetched_at，值进 specs 前必须过 §七 不变量（这条链路本仓不发行它）。
   覆盖不到的 30%（型号不在 PhoneDB 索引）就是 null，不补、不猜，对应机型不进需要
   这些字段的壳（如 QQ 安卓需要 Pixel/）。
2. **身份（marketname / device / product）：device_faker_config（MIT）为主，
   Play 设备目录 CSV 为补。** 两者字段不重叠，合并后覆盖 22/50 + 32/50（交集内互补），
   许可证也都允许本地留存。
3. **密度 dpi：不指望网页源。** 走 S4 的真机 props（ro.sf.lcd_density）或厂商设备树
   system.prop；网页端只采 PPI 作为交叉核对量。
4. **不推荐**：GSMArena / Kimovil / DeviceSpecifications（人机校验 + 版权双重不可用）；
   Wikipedia 可用于人工核对，但命中率 0%，不进自动化链路。
5. **厂商官网**：许可最友好（事实性规格），但每家一套页面结构、型号映射需人工维护；
   建议只在 PhoneDB 缺口最大的 TOP 20 机型上做人工/半自动补录，不建全量采集器。

---

## 八、本次采集的工程细节（下游复现需要）

- 采集器：scripts/collect_device_specs.py（规格）与 scripts/collect_chrome_matrix.py（矩阵）。
- 缓存：specs/evidence/spec_db/cache/<source>/<sha1>.json（原始字节 + sha256 + fetched_at；
  命中不再请求，重复运行证据行逐字节相同）。
- 频控：按域名令牌间隔，--rate 默认 1.0 请求/秒；本次侦察用 4。
- --dry-run：零网络零写盘（缓存只读，未命中只打印「本来会请求的 URL」）。
- 冲突：同一 (机型, 字段) 两个源给出不同规范值 → 写 conflict 行（value=null + candidates）
  并追加进 specs/evidence/spec_db/conflicts-<date>.jsonl，人工裁决，不自动挑。
- TLS：phonedb.net 服务端只发叶子证书（缺 RapidSSL 中间证书），采集器用证书的
  AIA CA Issuers 补回中间证书后**继续开启证书校验**，不关校验、不降级。


---

## 九、四张查表落表与覆盖（S3b，2026-11-25）

落表前 Registries.missing() 返回 4 张缺失（sdk_map / build_prefix_family /
density_buckets / soc_gpu），真实库上「DPR 密度桶、SoC↔GPU、Build 前缀族、SDK 登记」
四条不变量整体跳过。本节记录落表结果、真实库覆盖与仍未覆盖的项。

### 9.1 落表清单

| 文件 | 条目 | 出处（写进 _meta.sources） |
|---|---|---|
| specs/os/sdk_map.json | 13 个版本（6.0.1→23 … 16→36） | Android Developers「SDK Platform release notes / platforms」API level 表 |
| specs/hardware/density_buckets.json | 11 档 dpi→DPR | 计划书 §3.1 的 8 档 + Android DisplayMetrics 常量（400/420/440 = 2.5/2.625/2.75） |
| specs/hardware/soc_gpu.json | 29 个 chipset 键（15 个 SoC 型号/部件号，12 组 GPU 值） | Wikipedia Snapdragon / MediaTek 型号表（revid 1386177649 / 1383869787，各带 sha256）+ PhoneDB 实测设备页 6 张（各带 ref + sha256） |
| specs/os/build_prefix_family.json | 13 个厂商 × 72 个版本条目 | 逐条扫 specs/models/android.jsonl 的 os.variants[].build.id 首字母（实测） |

生成器：scripts/build_lookup_tables.py（--check 逐字节比对，--stats 打印真实库覆盖）。
JSON 不含时间戳，同一份机型库重跑逐字节一致。

### 9.2 真实库覆盖（671 机型 / 851 个 os.variants）

| 不变量 | 真正执行的次数 | 说明 |
|---|---:|---|
| Build 前缀族 os.build_prefix_mismatch | **806** | 644 台机型有 build.id，全部落在表内 (厂商, 版本) 组合，0 条 mismatch |
| DPR 密度桶 display.dpr_not_in_bucket | 0 | 真实库 display.css.pixel_ratio **671/671 全为 null**（尚未采集）→ 检查按「null = 未采集」跳过 |
| SoC↔GPU webgl.renderer_not_in_soc_gpu | 0 | 真实库 soc.chipset / webgl.renderer **671/671 全为 null** → 同上 |
| SDK 登记 os.sdk_unregistered | 0 | 真实库 os.variants[].sdk_int **851/851 全为 null** → 同上 |

> 结论必须写清楚：**表已经生效，但这三条在真实库上暂时没有数据可校验**。
> 它们不是「表没落」，而是 S2/S3 还没把 pixel_ratio / chipset / renderer / sdk_int 填进
> 机型记录（S3 采集器已能产出 chipset/GPU 证据，见 specs/evidence/spec_db/）。

### 9.3 表确实会拦：夹具与「真实库 + S3 证据回填」

| 数据集 | DPR 桶检查 | SoC↔GPU 检查 | 结果 |
|---|---:|---:|---|
| specs/models/sample.*.jsonl（有完整 display/soc） | 2 条 | 2 条 | 全部通过（Snapdragon 8 Gen 3→Adreno (TM) 750、Kirin 9000S→Maleoon 910 都在白名单） |
| 真实库 + specs/evidence/spec_db 的 chipset/GPU 证据（内存回填，不改机型库） | — | 9 条 | 7 条 renderer 与白名单一致；2 条证据本身 GPU 缺值（Dimensity 920 / 778G+ 的页面没解析出 GPU），按缺值跳过而不是判错 |

### 9.4 未覆盖项与跳过的检查

- **sdk_map**：17 未发布不登记；6.1 不是官方 Android 版本（库里有 1 条，UA 写法异常），不登记。
  未登记版本 + sdk_int=null → 该变体的 SDK 检查跳过（不猜）。
- **min_sdk_matrix（t3 产物）一致性自检**：11 个版本键（8.0.0/8.1.0/9 + 10…17），
  chrome_min_for("9")=69、chrome_min_for("15")=126、chrome_min_for("17")=None；
  库里的 6.0.1 / 6.1 不在矩阵范围（矩阵只覆盖 Android ≥8），这两个版本的 Chrome 上下限
  检查跳过——已登记为已知缺口。
- **soc_gpu**：只登记有公开出处的 15 个 SoC。S3 证据里还有 Dimensity 920 (MT6877V/TZA)
  未登记（Wikipedia 的 MediaTek 表里该行没抓到 GPU 列），因此该 chipset 的 GPU 检查跳过。
- **density_buckets**：只登记 Android DisplayMetrics 里有常量的 11 档；
  280/360 这类厂商自定密度不登记，遇到即报「不在桶内」（预期行为，不是漏项）。
- **build_prefix_family**：27 台机型没有 build.id（build.id=null）→ 前缀检查跳过；
  (厂商, 版本) 未观测到的组合不写，出现即报 mismatch。

### 9.5 复现

~~~bash
uv run python scripts/build_lookup_tables.py            # 重新生成四张表
uv run python scripts/build_lookup_tables.py --check    # 与磁盘逐字节比对（CI 用）
uv run python scripts/build_lookup_tables.py --stats    # 打印真实库覆盖/跳过统计
uv run pytest -q tests/test_lookup_tables.py tests/test_spec_registry.py
~~~

