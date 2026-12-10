# KunKun 浏览器内核可选化计划书（Firefox 默认 + Chrome 可选）

> **计划编号**：PLAN-20261124-ENGINE-CHOICE
> **关联需求**（用户原话，逐字引用）：「错误 是扩展主浏览器支持 不是切换为chrome 默认还是firefox。可以选 chrome 和 firefox」
> **技术选型**：沿用现有双层驱动——Chromium 走 nodriver（Playwright 仅作回退）、Firefox 恒走 Playwright；不新增内核、不新增驱动
> **一句话方案**：把 Chrome 从「藏在勾选框里、且勾了也记不住」升级为**一等可选内核**——`select_engine` 的默认行为一个字不改（**默认仍为 Firefox**，`auto` 等价 R1），只补三件事：选择可持久化（`setting.ini` 新键 + 白名单归一 + 旧 `chrome` 键迁移）、选择可审计（`VisitResult` 增 `kernel/backend/engine_mismatch`）、冲突有唯一处置（BrowserScan / iPhone / Chrome 缺失各一条），回滚就是把 GUI 选回默认。
> **基线版本**：App `2.7.0` / Python 包 `0.4.0`（分支 `master`，HEAD `f408989`）
> **目标版本**：App `2.8.0` / Python 包 `0.5.0`
> **编写时间**：2026-11-24
> **本文档不含实现**：所有改动以 Task 形式拆解（第六章），本文只定义「改成什么样、为什么、怎么验收、怎么回滚」。
> **取代关系**：本文件取代 `2026-11-24-kunkun-chrome-primary-browser-plan.md`（该文件按「把默认内核翻转为 Chrome」写成，前提被用户否定，现已删除）。被废弃的结论集中列在 §2.6「作废项」。

**证据来源**（四份调研笔记，结论已在本机复核）：

| 分册 | 文件 | 本册复用了什么 |
|---|---|---|
| T1 | `docs/plans/notes/chrome-primary-01-recon.md` | 判定链、三入口、Firefox 依赖面、设备池 |
| T2 | `docs/plans/notes/chrome-primary-02-fingerprint.md` | UA-CH 实测、iOS/Android 差异、驱动能力对比 |
| T3 | `docs/plans/notes/chrome-primary-03-contract.md` | 桌面 UI / 持久化 / Spec / API / 打包契约 |
| T4 | `docs/plans/notes/chrome-primary-04-tests.md` | 测试影响面、冒烟矩阵、验收口径 |

## 决策摘要（四个必答项的唯一结论）

| # | 决策 | 结论 | 一句话理由 | 详见 |
|---|---|---|---|---|
| E1 | 「可选内核」的产品形态 | **不新增控件类型**：保留 `chromeCheckBox`（勾选=用 Chrome，取消=默认 Firefox），只把它的值持久化并可审计 | 保 widget 名就保住了 5 处 `setChecked` 老调用与互斥校验测试，改动面最小；用户要的就是「两个能选」 | §4.1 |
| E2 | 选择存在哪、怎么读回 | 新增 `setting.ini` 键 `browserEngine`（`auto/chromium/firefox`），`getIni` 读 + 白名单归一 + `saveIni` 写；旧 `chrome` 键迁移后忽略 | 现成的启动读取链（`Ui_Widget()` → `getIni` → `setupUi`）就在那里，只差一个键进白名单 | §4.2、§5.2 |
| E3 | Chrome 用哪个驱动 | **nodriver**；Playwright(chromium) 仅作回退 | 实测 Playwright 下发不了 `userAgentMetadata`（发 `v=158` 而 UA 写 `Chrome/138`，iOS 还发 `platform:iOS`） | §4.3 |
| E4 | 显式选 Chrome 撞上冲突怎么办 | 三类各有唯一处置：BrowserScan → 尊重选择 + warning（`auto` 时仍强制 Firefox）；iPhone → 允许 + warning + `engine_mismatch=true`；Chrome 缺失 → 失败 + hint，**不回退 Firefox** | 「显式选择必须被尊重，但必须被看见」——尊重+告警优于静默改内核，也优于直接拒绝 | §4.4 |

**与上一版的根本差异（一句话）**：上一版改的是 **默认值**（把 `auto` 翻成 Chrome），本版改的是 **可选项的面**（默认仍为 Firefox，只让 Chrome 可选、可记、可审、可回滚）。两者共享的只有「Chrome 走 nodriver」「三条指纹缺陷」「持久化链」这些技术事实，产品语义完全不同。

---

## 一、背景与目标

### 1.1 用户原话与纠偏

需求原话：「错误 是扩展主浏览器支持 不是切换为chrome 默认还是firefox。可以选 chrome 和 firefox」。

这句话直接否定了上一版计划书的两条前提：

| 上一版的前提 | 用户要的 | 本版做法 |
|---|---|---|
| 「把主浏览器从 Firefox 翻转成 Chrome」 | 不是翻转，是**扩展支持** | **默认仍为 Firefox**；Chrome 成为与 Firefox 平级的可选项 |
| 「`auto` 的语义改成 Chrome 优先 / 按 UA 家族路由」 | 默认行为不要变 | `auto` 保持今天的 R1：Firefox 可用就走 Firefox |

因此本计划书**不改判定表的默认分支、不删 R4、不做 UA 家族默认路由、不引入任何降级链**。判定表里唯一要动的一处是 R4 的适用条件（只在 `auto` 时强制 Firefox，见 §4.4）——那是「尊重用户显式选择」的必然结果，不是默认值变更。

### 1.2 现状：Chrome 今天已经「可选」，但不可靠

| 事实 | 证据 | 影响 |
|---|---|---|
| 勾选「使用外部浏览器」→ `engine="chromium"` → Chromium + nodriver | `libs/KunScan.py:436-443`、`libs/browser_driver/selector.py:173-177` | 能力已存在，缺的是「可靠」 |
| 勾选态**不落盘**：`saveIni` 白名单里没有 `chrome` | `libs/KunScan.py:1399-1461` | 重启即回到未勾选，用户以为坏了 |
| 手写 ini 的 `chrome = False` 会被 `getIni` 裸 `setattr` 成字符串，truthy → **反切成 Chromium** | `libs/KunScan.py:1100-1101` | 越「修」越错，必须用枚举归一 |
| 运行期实际用了哪个内核只进日志 | `libs/kunkun_engine/session.py:264-271` | 事后无法审计「这单到底走的哪条」 |
| Chrome 缺失时只在 launch 阶段失败，hint 泛泛 | `libs/browser_driver/__init__.py:206-216` | 用户不知道该装什么 |

结论：需求不是「造新能力」，是**把已有能力做成可用的产品**。

### 1.3 目标（可验证）

| # | 目标 | 验收口径 |
|---|---|---|
| G1 | 默认行为零变化：不选时 `auto` 仍解析为 Firefox | `select_engine()` 全默认仍返回 `(firefox, playwright)`（现有用例不改即绿）；planner 预览仍显示 Firefox |
| G2 | 选择可持久化：勾选/取消跨进程存活 | 勾选后重启仍勾选，且实跑 `kernel=chromium`；取消后回到 `kernel=firefox`（Firefox 可用时） |
| G3 | 选择可审计：结果里能看出「实际内核 + 是否与设备/站点冲突」 | `VisitResult` 三字段可读；报告能统计内核分布与 mismatch 占比 |
| G4 | 冲突有唯一处置且可见 | §4.4 三类各有用例；warning 文案可读 |
| G5 | 垃圾配置不制造事故 | ini 写非法值时回落 `auto`（默认仍为 Firefox）+ warning，不抛异常、不反切 |
| G6 | 回归不倒退 | `uv run pytest -q` 的 `failed == 0`、`collected ≥ 1339` + 新增、`skipped` 不高于基线 |

### 1.4 非目标（本版明确不做）

- **不翻转默认**：`auto` 不改语义，不做「Chrome 优先」。
- **不删 R4**：BrowserScan 强制 Firefox 保留，只改适用条件（§4.4）。
- **不做 UA 家族默认路由**：不为 iOS/Gecko 另开分支；显式选择与设备族的冲突改用 warning + `engine_mismatch` 表达。
- **不引入降级链**：不做「Chrome 缺→Firefox」「Firefox 缺→Chromium」这类自动换内核；缺哪个就报哪个（§4.4 第三条）。
- **不新增 spec 字段、不改 OpenAPI/MCP schema**：`DeviceSpec.engine` 已有三值，够用。
- **不改设备库**：`js/DeviceDataDecode.json` 一条不动。

### 1.5 「可选内核」契约表（本节即契约）

| 问题 | 结论 |
|---|---|
| 默认内核是什么 | **Firefox**。`auto` 仍等价今天的 R1（Firefox 可用 → Firefox/Playwright；不可用才 Chromium），**默认仍为 Firefox** |
| 用户能选什么 | 两态：**默认（Firefox）** / **Chrome**。GUI 勾选框即这两态的控件；三者枚举（`auto/chromium/firefox`）另外对 ini 与 API 开放 |
| 用户能在哪几处做选择 | ① **GUI 全局（桌面偏好）**：`chromeCheckBox` 勾选=Chrome、取消=默认，写回 `setting.ini`；② **setting.ini 持久化**：`browserEngine = auto\|chromium\|firefox`，只在**桌面 GUI 启动任务时**读回并驱动控件；③ **API/MCP 逐任务**：`spec.device.engine`（`auto/chromium/firefox`），不改 schema。**桌面偏好不跨层**：API/MCP/CLI 任务不读桌面的 ini |
| 显式选择与 auto 谁优先 | **显式优先**：`chromium`/`firefox` 直接生效（只受可用性约束）；`auto` 才走默认判定（R1）。两条链路的优先级各自独立：**GUI 链路**＝GUI 勾选 > `setting.ini` > 内置默认（Firefox）；**引擎链路**＝`spec.device.engine` > 内置默认（`auto` → R1 → Firefox），不读桌面 ini |
| 两条链路各自的优先级 | 两条链路各自独立：**GUI 链路**用 GUI/ini 偏好（`auto` 时回落内置默认）；**引擎链路**只看 `spec.device.engine`，`auto` 时直接走内置默认（R1），**不读**桌面的 `browserEngine`。不存在「API 任务被桌面偏好改内核」的情况 |
| 桌面选择会影响 API 任务吗 | **不会**。要让 API 走 Chrome，显式传 `device.engine=chromium`（能力早已存在）；分层理由是「同一份 spec 在桌面机与服务器上必须行为一致」 |
| 显式选 Chrome 但 Chrome 不可用 | **失败**（`browser_launch_failed 502`）+ hint（安装 Chrome / 设 `KUNKUN_CHROME_PATH` / 或改回默认），**不回退 Firefox**（不回退才叫尊重选择） |
| 显式选 Firefox 但 Firefox 不可用 | 同样失败 + hint（装 Playwright Firefox / 设 `KUNKUN_FIREFOX_PATH`），不静默换内核 |
| 选择能被审计吗 | 能：`VisitResult.kernel`/`backend`/`engine_mismatch` 三字段（§4.6），报告可统计分布与 mismatch 占比 |
| 怎么回滚 | GUI 取消勾选（或 ini 写 `auto`）即回到原行为；运维层另有强制项（§8.3） |

### 1.6 术语

- **意图（intent）**：`auto`/`chromium`/`firefox` 三值之一，来自 spec、GUI 或 ini。
- **内核（kernel）× 后端（backend）**：`chromium`/`firefox` × `nodriver`/`playwright`，由 `select_engine` 决定。
- **mismatch**：显式选择与设备 UA 家族或站点规则不一致（§4.4），只在显式选择时可能出现。

---

## 二、现状基线与约束

### 2.1 判定链现状（本版**不改**默认分支）

`libs/browser_driver/selector.py` 是纯函数（`tests/test_driver_selector.py:332-347` 断言其中不得出现 `open(`/`getenv`/`os.environ`/`socket`，且模块级无可变全局）。现状：

| 规则 | 条件 | 结果 | 实现 | 本版是否动 |
|---|---|---|---|---|
| R4 | 目标站命中 `browserscan.net` | firefox / playwright | `selector.py:168-170` | **只改适用条件**：`auto` 时保留强制；显式 `chromium` 时尊重选择（§4.4） |
| R3a | `engine="firefox"` | firefox / playwright | `selector.py:178-180` | 不动 |
| R3b | `engine="chromium"`，或 `auto` + `chrome_flag` | chromium / 驱动偏好 | `selector.py:173-177` | 不动 |
| R2 | `auto` 且 `firefox_available=False` | chromium / 驱动偏好 | `selector.py:183` | 不动 |
| R1 | `auto`（默认） | firefox / playwright | `selector.py:181-183`、`:189-190` | **不动**——这就是「默认仍为 Firefox」的实现 |
| R5 | 已定 Firefox 且代理是 `http(s)://` | chromium / 驱动偏好 | `selector.py:185-187` | 不动（Firefox prefs 只能配 socks，是工程限制） |

> 一句话：本版**唯一**要动的规则是 R4 的适用条件。改完之后，`select_engine()` 的全默认返回值仍是 `(firefox, playwright)`，现有 R1/R2/R5 与 R4（auto 路径）用例全部保持绿。

### 2.2 三个入口现状（都不改判定，只改「意图从哪来」）

| 入口 | 意图来源 | 传给 `select_engine` | 本版要不要动 |
|---|---|---|---|
| GUI | `chromeCheckBox` 勾选态（`self.chrome`） | `engine="chromium" if chrome else "auto"`（`libs/KunScan.py:437`） | **要**：`self.chrome` 改为由 ini 读回（`browserEngine`），其余表达式不变 |
| 引擎 | `spec.device.engine`（`libs/kunkun_engine/session.py:257`） | 直接透传 | **不动**：引擎不读桌面 ini；`auto` 就走内置默认（R1） |
| OAuth | 设备 UA 家族（`libs/oauth_login.py:324-347`） | 不调用 `select_engine` 做内核决策 | **不动**：OAuth 保持第三套独立判定（`should_launch_chromium`），本版不并入，也不调 preflight |

### 2.3 持久化链：能读、能写，但键不在白名单

| 环节 | 现状 | 证据 |
|---|---|---|
| 启动顺序 | `Ui_Widget()` → `getIni(cPath)` → `setupUi()` → `apply_accessibility()`，**ini 值在建立控件之前就进了属性** | `libs/KunScan.py:4281-4287` |
| 读取 | 按 `hasattr(self, key)` 过滤后**裸 `setattr`，写入的是字符串** | `libs/KunScan.py:1100-1101` |
| 写入 | 按白名单从 `self.__dict__` 过滤写盘；`chrome` **不在白名单** | `libs/KunScan.py:1399-1467` |
| 默认值 | `self.chrome = None`（`libs/KunScan.py:826`），启动时 `setChecked(False)` 不触发槽函数 | `libs/KunScan.py:2903-2908`、`:2932-2934` |
| 互斥 | 「专注模式（focus）」与「外部浏览器」互斥 | `libs/KunScan.py:3751-3752` |

> 由此得出本版的关键判断：**能力不缺，缺的是「键进白名单 + 类型归一」这两步**。字符串 truthy 的坑（手写 `chrome = False` 反切成 Chromium）必须在归一里解决，否则「让用户能选」会变成「用户一改 ini 就翻车」。

### 2.4 设备池与指纹事实（只作为风险与验收依据，不驱动默认值）

| 事实 | 数据 | 证据 |
|---|---|---|
| 设备池规模 | 2474 条（android 1977 / iphone 497 = 20.09%） | `js/DeviceDataDecode.json`，本次复核 |
| UA 引擎家族 | chromium 1979（80.0%）/ firefox 495（20.0%） | 复用 `libs/oauth_login.py` 的标记表全量求值 |
| iPhone 里的 Chromium token | 4 条（2 条 `CriOS/148` + 2 条 `UCBrowser`），0.16% | 逐条实测 |
| iPhone Safari UA 跑 Chromium | `sec-ch-ua*` 全不发、`userAgentData` 不存在（与 Safari 一致）；`window.chrome`、`deviceMemory=16`、`oscpu/buildID` 外露 | T2 实测 |
| Android 跑 Chromium | UA/头/JS 三方对齐 `Chrome/138`——前提是先修掉无条件删 `userAgentData` 的自伤 | T2 实测 |
| 驱动差异 | Playwright(chromium) 发 `v=158` 对 UA `Chrome/138` 错配；iOS 仍发 `platform="iOS"` | T2 实测 |

这些事实在本版里的用途只有两个：**决定「显式选 Chrome 撞上 iPhone 时怎么提示」**（§4.4）和**决定 Chrome 的默认驱动**（§4.3）。它们**不再**用来改默认值——默认仍为 Firefox。

### 2.5 六个硬约束

| # | 约束 | 证据 | 对本版的含义 |
|---|---|---|---|
| C1 | `select_engine` 不得读环境变量/IO | `tests/test_driver_selector.py:332-336` | 桌面偏好只在 **GUI 调用点**（`KunScan`）读取；引擎入口（`session`）不读 ini，只认 `spec.device.engine`。判定函数只收意图与可用性 |
| C2 | `libs/KunScan.py` 与 `libs/kunkun_engine/session.py` 源码不得出现 `playwright` 字样 | `tests/test_scan_mode.py:312-317` | 任何 Playwright 相关文案（含 warning）都不许写进这两个文件 |
| C3 | spec 字段面与黄金摘要冻结 | `libs/kunkun_engine/spec.py:13-14`、`tests/test_engine_spec.py:34` | 不新增字段、不改默认值 → `SPEC_DIGEST_GOLDEN` 不变 |
| C4 | 14 个错误码冻结 | `api_service/tests/test_api_contract.py:60-76` | Chrome 缺失继续用 `browser_launch_failed(502)` + hint，不新增码 |
| C5 | 结果最小集 14 字段冻结 | `api_service/tests/test_api_contract.py:126-141` | 新字段只能进 `VisitResult`（内部/ payload_json），不得投影到 `TaskResultItem` |
| C6 | 路径解析不得抛异常 | `libs/KunScan.py:396-399` 在 import 期解析；`tests/test_engine_import.py` 要求无显示器可 import | `resolve_chrome_path` 保持「查不到返回 None」，失败判定留在 launch 前 |

### 2.6 作废项（上一版被推翻的结论，本版明确不做）

> 这一节是为了防止后来者把旧文档里的结论当现行事实。旧文件 `2026-11-24-kunkun-chrome-primary-browser-plan.md` 已按用户纠偏**删除**，其结论一律作废。

| # | 旧结论（翻转假设下） | 为什么作废 | 本版对应做法 |
|---|---|---|---|
| X1 | 把 `auto` 从「Firefox 优先」改成「Chrome 优先」 | 用户明确说默认还是 Firefox | `auto` 语义不动（§2.1 R1） |
| X2 | 删除 R4（BrowserScan 不再强制 Firefox） | 用户要的是「扩展选择」，不是「删除既有保护」 | R4 保留，只把适用条件收窄到 `auto`（§4.4） |
| X3 | 按 UA 家族（iOS/Gecko → Firefox，其余 → Chromium）作为 **auto 的默认路由** | 那是翻转方案的配套；用户没要求改默认路由 | 不做默认路由；家族只用于判断「显式 Chrome + iPhone」是否要 warning 与打标（§4.4） |
| X4 | R6 / R6-iOS 自动降级链（Chrome 缺→Firefox、Firefox 缺→Chromium） | 降级链是为「默认翻转后保证可用」设计的；本版没有翻转，也就不需要自动换内核，反而应让缺哪个报哪个 | 不做降级；不可用即失败 + hint（§4.4 第三条） |
| X5 | `KUNKUN_BROWSER_KERNEL` 一键把全局意图翻成 Firefox（回滚开关） | 回滚 = 用户把选择改回默认，不需要一个能压过显式配置的环境变量 | 不引入该开关；回滚见 §8.3 |
| X6 | 用三值下拉 `browserEngineComboBox` 顶替勾选框（并把勾选框隐藏作垫片） | 会牵动 5 处 `setChecked` 老调用与互斥校验测试；而两态勾选框本来就够表达「默认 / Chrome」 | 保留 `chromeCheckBox`，只做持久化（§4.1） |
| X7 | `VisitResult.engine_degraded`（降级标记） | 降级链不存在了，标记无意义 | 改为 `engine_mismatch`（显式选择与设备/站点冲突），语义更准（§4.6） |
| X8 | 「硬红 13 条 + 17 格互斥矩阵」的测试口径 | 那套口径建立在「翻转 + 家族默认路由 + 降级链」之上 | 按本版改动重算：硬红 2 条 + 条件红 6 条（§7.2） |
| X9 | 把 `firefox/` 从发行物移除作为下一版目标（因翻转后 Firefox 降级） | 默认仍为 Firefox，Firefox 仍是主路径，移除没有依据 | 本版不提移除；打包 datas 与两版无关，保持现状 |

---

## 三、总体架构

### 3.1 分层：判定表不动，前面加一层「选择解析」

```text
① GUI 勾选框 ⇄ setting.ini 的 browserEngine（桌面偏好，仅 GUI 链路）
② spec.device.engine（API/MCP，逐任务；引擎链路只认这一个）
③ 内置默认（auto → R1：Firefox 优先）
            │
            ▼
   resolve_intent(spec_engine, gui_engine)   ← 薄解析（纯函数；GUI 链路传 gui_engine，引擎链路只传 spec_engine）
            │  返回 auto / chromium / firefox
            ▼
   select_engine(engine, driver_pref, chrome_flag, target_url,
                 proxy, firefox_available)        ← 现有纯函数，签名不变
            │  规则 R1/R2/R3/R4（仅收窄适用条件）/R5
            ▼
   (kernel, backend) → open_session → 后端 launch
            │
            ▼
   mismatch 计算（显式 chromium × iPhone / × BrowserScan）→ VisitResult.engine_mismatch
```

三条原则：

1. **默认路径零改动**。`auto` 仍然走 R1，因此「不选」的用户体验与今天逐字节相同；本版所有新增逻辑都在「用户显式选了 Chrome」这条支线上。
2. **判定仍然只有一处**。`select_engine` 仍是唯一决定 `(kernel, backend)` 的地方；`resolve_intent` 只做「本条链路里意图取哪一个」——GUI 链路是「桌面偏好 vs 默认」，引擎链路是「spec vs 默认」，不碰可用性、不碰内核规则。
3. **冲突不改内核、只做标注**。显式选 Chrome 撞上 iPhone 或 BrowserScan 时，内核按用户选择执行，冲突以 warning + `engine_mismatch` 表达（§4.4），避免「偷偷换内核」这种最难排查的行为。

### 3.2 优先级与数据流（两条链路各自的口径）

| 优先级 | 来源 | 取值 | 何时生效 | 落在哪 |
|---|---|---|---|---|
| 1 | **引擎链路**：`spec.device.engine`（API / MCP 逐任务） | `auto/chromium/firefox` | 恒生效（引擎不读桌面 ini） | `libs/kunkun_engine/session.py:257` |
| 1 | **GUI 链路**：`chromeCheckBox` ⇄ `setting.ini` 的 `browserEngine` | `chromium`（勾选）/ `auto`（取消）/ 手写可到 `firefox` | 只影响 GUI 启动的任务 | `libs/KunScan.py:437`（勾选态来自 ini 读回） |
| 2 | 内置默认（两条链路都一样） | `auto` → R1 | 该链路上游都是 `auto` | `libs/browser_driver/selector.py:181-183` |

冲突规则（按链路分开）：

- **两条链路不交叉**：引擎链路只看 `spec.device.engine`（`auto` 就走 R1）；GUI 链路看桌面偏好。因此「桌面选了 Chrome」不会让 API 任务换内核，反之亦然。
- **GUI 与 ini 是同一层**：ini 是落盘载体、GUI 是编辑器；启动时 ini → GUI，用户操作时 GUI → ini。不存在「GUI 压 ini」的第三方规则。
- **谁都不改可用性**：这两条链路都只决定「意图」，`chrome_available`/`firefox_available` 由磁盘探测决定，不受选择影响。

### 3.3 与 `select_engine` 的接口约定

| 项 | 约定 | 理由 |
|---|---|---|
| 签名 | **不变**（`engine, driver_pref, chrome_flag, target_url, proxy, firefox_available`） | `tests/test_driver_selector.py:130-137` 是位置传参，本版没有必须改签名的理由 |
| `chrome_flag` | 保留：`True` 等价于显式 `chromium`（GUI 链路继续传） | 现状兼容，避免同时改 GUI 与判定表两处 |
| R4 的新条件 | 仅当 `kernel_engine == auto`（且未 `chrome_flag`）时，BrowserScan 仍强制 Firefox；显式 `chromium` 时跳过 R4 | 「自动时保护、显式时尊重」 |
| 新返回值 | 无。冲突信息由调用点根据「意图 + 设备 UA + 是否 BrowserScan」自行计算并写进结果 | 判定函数保持纯、可穷举，不引入结果对象 |

### 3.4 依赖方向铁律（不得破）

- `libs/browser_driver/` 不得静态 import `playwright` / `nodriver` / PySide6 / `libs.KunScan`（`tests/test_driver_contract.py` 锁死）。
- `libs/KunScan.py` 与 `libs/kunkun_engine/session.py` 不得出现 `playwright` 字样（C2）——本版的 warning 文案也必须避开这个词。
- `libs/oauth_login.py` 的 `device_kernel_family` / `should_launch_chromium` **保持原实现、不删不改**（`tests/test_oauth_login.py:326-350` 参数表 + `:353-357` 断言直接依赖它们）；本版不动 OAuth，也不给它接 preflight。

---

## 四、核心设计

### 4.1 E1｜「可选内核」的产品形态：保留勾选框，只把值做实

**建议**：不动控件类型与名字。`chromeCheckBox`（文案「使用外部浏览器」）语义定型为 **勾选 = 用 Chrome / 取消 = 默认（Firefox）**；新增一行说明性提示（tooltip 与 `browserHintLabel` 运行时文案），让用户知道「不勾就是 Firefox」。

**理由**：

1. **保住既有测试与老调用**：`tests/test_ui_advanced_params.py` 的 `_reset`（`:32-38`）与互斥校验（`:55-67`）直接操作 `ui.chromeCheckBox` 并调用 `setChecked`/`isChecked()`，改控件类型会连锁改 `tests/test_ui_advanced_params.py`、`tests/test_ui_run_view.py`、`tests/test_ui_shell.py` 三处 UI 断言；保留控件则零改动。
2. **`ADVANCED_PARAM_GROUPS` 的「8 组 / 25 参数」断言不必碰**（`tests/test_ui_run_view.py:102-117`）。
3. **两态本来就够表达需求**：用户原话是「可以选 chrome 和 firefox」——勾选框就是这两个的选择器，不必再造三值下拉。

**仍要改的三处**（都是「值」而不是「形」）：

| 改动 | 现状 | 改后 | 兼容手段 |
|---|---|---|---|
| 勾选态来源 | `self.chrome = None`（`libs/KunScan.py:826`），启动恒 `setChecked(False)` | 由 ini 的 `browserEngine` 读回：`chromium → True`，`auto/firefox → False` | 见 §4.2 三步落点；`self.chrome` 初值改为 `False`（不再用 `None`） |
| 勾选态写回 | `chromeChange` 只改 `self.chrome`，不调 `saveIni`（`libs/KunScan.py:2514-2528`） | 改 `self.chrome` 后写 `browserEngine` 并调 `saveIni` | 各 UI 测试已 monkeypatch `saveIni`，不会真写盘 |
| 提示条 | 文案写死「Firefox 可用」（`ui/GUI.ui:119-121`），运行时只涂 `status="warning"`（`libs/KunScan.py:3208`） | 运行时计算四种：`默认 Firefox（当前可用）` / `已选 Chrome（当前可用）` / `已选 Chrome · 未检测到 Chrome（将失败）` / `配置文件已指定 Firefox`（ini 显式 firefox 且勾选框未勾选时显示） | 仅文案，测试只断言 `status` 属性 |

**互斥（必须保留）**：`collectAdvancedValidationIssues`（`libs/KunScan.py:3751-3752`）的「专注模式 × 外部浏览器」冲突提示保持原样——本版只是让选择能被记住，不改变互斥规则。

### 4.2 E2｜持久化：新键 `browserEngine`，读 + 写 + 归一 + 迁移

**三步落点（缺一不可）**：

1. **声明**：`Ui_Widget.__init__`（`libs/KunScan.py:792-871`）新增 `self.browserEngine = "auto"`，**必须在 `getIni` 之前**——`getIni` 按 `hasattr` 过滤，属性不存在时 ini 值会被静默丢弃。
2. **读取 + 归一**：`getIni`（`libs/KunScan.py:1085-1102`）里对 `browserEngine` 显式归一：只接受 `auto/chromium/firefox`，其它值回落 `"auto"` 并记 warning；**不能**沿用裸 `setattr`（否则 `"False"` 之类字符串会被 bool 当真）。同一处显式忽略已废弃的 `chrome` 键（见下表迁移）。
3. **写回 + 初始化控件**：`saveIni` 的 `params`（`libs/KunScan.py:1399-1461`）加 `browserEngine`；`setupUi` 用它设置 `chromeCheckBox` 的勾选态（`chromium → True`）；`chromeChange` 里改值后调 `saveIni`。

**迁移语义**：

| ini 场景 | 行为 | 是否变化点 |
|---|---|---|
| 无 `browserEngine`（全部存量用户） | 视为 `auto` → **默认仍为 Firefox** | 否（与今天一致） |
| `browserEngine = auto` | 同上 | 否 |
| `browserEngine = chromium` | GUI 勾选、实跑 Chromium | 与老「手工勾选」等价，但**现在能记住** |
| `browserEngine = firefox` | 勾选框显示**未勾选**，提示条标注「配置文件已指定 Firefox」；实跑 Firefox | 新增表达能力。**不静默归一**：GUI 只有两态，用户一点击勾选框即显式写 `chromium`（勾）或 `auto`（取消），并提示「已覆盖配置文件」；要长期保留显式 Firefox 请只用 ini/API |
| 非法值（`chrome`、`True`、空串等） | 回落 `auto` + warning，不抛异常 | 修既有坑（老 `chrome` 键字符串 truthy 反切） |
| 手工写了旧键 `chrome` | **忽略**该键 + 记一条「旧键已废弃，请用 browserEngine」提示；不参与任何判定 | **修 bug**：老行为会被 setattr 成 truthy 并反切成 Chromium |
| `browserEngine` 与 `chrome` 同时存在 | 以 `browserEngine` 为准，`chrome` 仍忽略 | 明确优先级，避免二义 |

**API 只读白名单不动**：`api_service/routers/resources.py:402-416` 的 12 键与 `api_service/tests/test_api_resources.py:797` 的 `len(CONFIG_WHITELIST) == 12` 断言都不改——GUI 能记住选择，API 视图看不到它，这是刻意取舍（CI 建议再加键时另立条目）。

---

### 4.3 E3｜Chrome 用哪个驱动：nodriver（Playwright 仅回退）

**建议**：显式选 Chrome 时，Chromium 一律走 nodriver；仅当调用方显式要求（`spec.browser.driver=playwright` 或 `KUNKUN_BROWSER_DRIVER=playwright`）才用 Playwright(chromium) 作回退。Firefox 恒走 Playwright（nodriver 不支持 Gecko）。

**理由**（每条都有实测或代码支撑）：

1. **UA-CH 能力差异是决定性的**：Playwright(chromium) 无法下发 `userAgentMetadata`（`libs/browser_driver/playwright_backend.py:196-222` 的 `_context_kwargs` 只有 `user_agent` 字符串）——实测 Android UA 写 `Chrome/138`、头里却发 `v="158"`（错配），iOS 设备仍发 `platform="iOS"`。而 nodriver 走 `Emulation.setUserAgentOverride(userAgentMetadata=…)`（`libs/browser_driver/nodriver_backend.py:727-778`）。
2. **对「显式选 Chrome 的 iPhone 用户」尤其重要**：Playwright 回退会主动发出 `platform="iOS"` 的 Chromium Client Hints，比 nodriver 的「一个都不发」更可疑。所以 Playwright **不得**作为 iOS 设备的 Chrome 回退（§4.4 会允许这类组合，但驱动只能是 nodriver）。
3. **`Accept-Language` 精度**：nodriver 可下发 `zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7`，Playwright 只给 `zh-CN`。
4. **性能不构成反对理由**：启动 0.89s（nodriver）/0.93s（playwright），RSS 687.2MB / 608.0MB——nodriver 内存高约 13% 但启动略快；且 nodriver 侧已做过内存优化（会话 RSS 1032–1055MB → 711.6MB，见 `config/configs.py:39`）。

**被拒方案**：把 Chrome 的默认驱动设成 Playwright（理由是「一条后端」）——代价是所有选 Chrome 的 Android 设备 UA-CH 错配、iPhone 组合失去可用驱动。不选。

### 4.4 E4｜显式选 Chrome 的三类冲突：各一条唯一处置

**总原则**：显式选择必须被尊重，但必须被看见。三类冲突都**不改变内核**（除了「根本跑不起来」那类），只产出 warning 与 `engine_mismatch=true`。

| # | 冲突 | 唯一处置 | warning 文案要点 | `engine_mismatch` |
|---|---|---|---|---|
| 1 | **BrowserScan 站 + 显式 Chrome**（原 R4 场景） | **尊重选择**：走 Chromium；`auto` 时仍按 R4 强制 Firefox（现状保留） | 「目标站为指纹检测站，自动模式会强制 Firefox；你显式选择了 Chrome，已按你的选择执行」 | **true** |
| 2 | **iPhone/iPad 设备 + 显式 Chrome** | **允许**：走 Chromium/nodriver；必须 warning 并在结果打标 | 「设备 UA 声称 iOS，Chrome 内核与 UA 家族不一致，可能被站点识别」 | **true** |
| 3 | **显式 Chrome 但 Chrome 不可用** | **失败**：`browser_launch_failed(502)` + hint（安装 Chrome / 设 `KUNKUN_CHROME_PATH` / 或改回默认），**不回退 Firefox** | hint 三选一，写清楚下一步做什么 | 不产出结果（任务失败） |
| （对照） | 显式 Firefox 但 Firefox 不可用 | 失败 + hint（装 Playwright Firefox / 设 `KUNKUN_FIREFOX_PATH`） | 同上 | — |

**实现落点（裁定）**：可用性检查是一个独立的启动前函数（建议 `libs/browser_driver/` 下的 `preflight.py`，函数名 `require_kernel_available`），由**两个**调用点各调一次：`libs/KunScan.py` 的 `open_browser_driver`、`libs/kunkun_engine/session.py` 启动前。**OAuth 本版不动、不调 preflight**：它有自己的 `should_launch_chromium` 分支，且 `tests/test_oauth_login.py` 的 5 例参数化（`:326-350` 参数表 + `:353-357` 断言）直接依赖那两个符号，动它会连带改测试。**不放进** `select_engine`——那里是纯函数、禁 IO，而且「用户是不是故意选的」属于产品策略而非内核规则；**也不放进** `open_session`——驱动层不该关心用户意图，本版不改它的形参。三段 hint 固定为：① 安装系统 Chrome/Chromium；② 设置 `KUNKUN_CHROME_PATH` 指向可执行文件；③ 把内核改回默认（Firefox）。

**覆盖面（谁抛哪种失败）**：preflight 只判「意图内核是否可用」，共三种：① **显式 `chromium` 且 `chrome_available=False`** → 抛 `DriverError(LAUNCH)`，hint 三段（安装 Chrome / 设 `KUNKUN_CHROME_PATH` / 改回默认）；② **`auto` 且 Chrome、Firefox 都不可用** → 也抛同一错误（`R2` 只负责把 `auto` 选成 chromium，选出来能不能跑由 preflight 判；两个内核都缺时它就是唯一出口）；③ **显式 `firefox` 且 `firefox_available=False`** → 抛同一错误，hint 换成（安装 Playwright Firefox / 设 `KUNKUN_FIREFOX_PATH` / 改回默认）。`open_session` 的通用 launch 失败 hint（`libs/browser_driver/__init__.py:206-216`）只在「内核可用但启动仍失败」（代理、user_data_dir 权限等）时兜底，**不承担「选错内核」的解释职责**。

**为什么不用「静默改内核」**：静默改内核会让「我明明选了 Chrome」与「实际跑的是 Firefox」同时为真，事后只能翻日志；而 warning + mismatch 标记让它在结果里一眼可见。**为什么不用「直接拒绝」**：用户选 Chrome 是他对一个具体站点的判断（比如该站不检测 UA-CH），拒绝等于替他做决定。

**R4 的条件化实现（唯一一处判定表改动）**：`libs/browser_driver/selector.py:168-170` 的早返回改为「仅当 `kernel_engine == auto` 且未 `chrome_flag` 时强制 Firefox」，否则继续走 R3b/R1 的正常路径。这样：

- `auto + browserscan → firefox`（与今天完全一致，`tests/test_driver_selector.py` 的 `R4-browserscan-outranks-r2` 与 priority_edges 那条仍绿）；
- `chromium + browserscan → chromium`（显式优先，一条用例会红，见 §7.2）。

### 4.5 Chrome 路径上四条必修缺陷（不改就会「选了 Chrome 反而更假」）

| # | 缺陷 | 位置 | 修法 | 不修的后果 |
|---|---|---|---|---|
| A | 无条件 `delete Navigator.prototype.userAgentData` | `libs/Ruln.py:2166-2168` | 改为按家族：Safari/iOS 家族删；Chrome 家族**保留**并与驱动 metadata 同源 | 选 Chrome 的 Android 设备出现「HTTP 头有 `sec-ch-ua=138`、JS 里没有」的自伤——正是 `libs/Ruln.py:1050-1053` 注释自己担心的矛盾 |
| B | `_ua_client_hint_model` 把 `HarmonyOS` 当机型 | `libs/browser_driver/nodriver_backend.py:693-697` | 补「跳过已知 OS 名」过滤（真机型是 `V2148A`） | 选 Chrome 后机型字段错，UA-CH 与 UA 对不上 |
| C | `_screen_orientation` 对非 Android 一律 `landscapePrimary` | `libs/browser_driver/nodriver_backend.py:830-837` | 按 `width<height` 判 `portrait`；同步改 `tests/test_driver_nodriver.py` 里把该 bug 写成期望的断言 | JS 侧 portrait / CDP 侧 landscape 内部不一致 |
| D | 注释断言「保证 `sec-ch-ua*` 一定存在」，与实测相反 | `libs/browser_driver/nodriver_backend.py:736-738` | 只改注释/文档：iPhone Safari UA 在 Chromium 下**本来就不发**（`_read_kernel_client_hints` 在 `about:blank` 上读、`isSecureContext=false` 必然返回 `None`，`:2151-2173`） | 后人「修好」它，iOS 反而开始发 `platform="iOS"` 的 Chromium CH，比现在糟 |

> 缺陷 A 的修法要写清边界：`shouldExposeChromium`/`isSafariLike`（`libs/Ruln.py:1029-1038`）已经给出了「这条 UA 是 Safari 家族还是 Chrome 家族」的判据，A 直接复用它，不要再造第二套判断。

### 4.6 可观测性：让「实际用了哪个内核」可查

| 层次 | 现状 | 方案 |
|---|---|---|
| 日志 | `会话启动: kernel=… backend=…`（`libs/kunkun_engine/session.py:264-271`） | 保留（唯一现存证据） |
| 结果 | `VisitResult`（`libs/kunkun_engine/spec.py:834-863`）**15 字段**，无内核信息 | 增 `kernel`/`backend`/`engine_mismatch: bool = False` → **18 字段**（都带默认值，向后兼容） |
| API | `TaskResultItem` **14 字段**被 `api_service/tests/test_api_contract.py:126-141` 冻结 | **不动**：API 是显式投影（`api_service/routers/tasks.py:1152-1214` 逐字段构造），新字段只落 `payload_json`；`api_service/tests/test_api_results.py:272` 保持绿 |
| 任务级统计 | 无 | 报告/导出按 `payload_json` 统计内核分布与 mismatch 占比；发版报告贴一次真实分布 |

**两条契约影响必须先说清，避免误以为要改 schema**：

1. `spec_digest` 的输入是 `canonical_spec_json(TaskSpec)`（`libs/kunkun_engine/spec.py:663-674`），而 `TaskSpec` 的 12 个字段（target/scan_mode/visits/dwell/interval/device/proxy/browser/automation/output/limits/dry_run）**不含 `VisitResult`** → 加字段不影响 `SPEC_DIGEST_GOLDEN`。
2. 对外结果最小集是 `TaskResultItem`（14 字段投影），不是 `VisitResult` → 加字段不破坏 `api_service/tests/test_api_contract.py`。

---

## 五、配置与开关

### 5.1 桌面控件（`ui/GUI.ui` + 生成器，保 widget 名与既有测试）

| 项 | 现状 | 改法 | 破坏面 | 兼容手段 |
|---|---|---|---|---|
| 控件 | `QCheckBox chromeCheckBox`（「使用外部浏览器」），`envGroupBox` 的 row=1 col=1（`ui/GUI.ui:712-718`） | **不改类型、不改名**；只改文案为「使用 Chrome（默认 Firefox）」并补 tooltip | 零（`tests/test_ui_shell.py:164` 的 `legacy_names` 仍 `hasattr` 通过） | 保留 `objectName`；生成器文案表同步（`scripts/generate_qt_ui.py:76` 现在是「而不是默认 Firefox」，与新版语义**恰好同向**，只需补「默认」二字） |
| 勾选态初值 | 恒 `False`（`libs/KunScan.py:2908`、`:2932-2934`） | 由 ini 读回的 `browserEngine` 决定（`chromium → True`） | 低 | 缺失键 = `auto` = 不勾选，与今天一致 |
| 提示条 | 写死「Firefox 可用」（`ui/GUI.ui:119-121`） | 运行时四种文案（§4.1），含「配置文件已指定 Firefox」 | 低 | 只改文案与 `status` |
| 互斥校验 | focus × 外部浏览器（`libs/KunScan.py:3751-3752`） | **保留不动** | 零 | 既有测试 `tests/test_ui_advanced_params.py:55-67` 继续绿 |
| 生成链 | 改 .ui 必须重跑 `scripts/generate_qt_ui.py` | 同批重生成 `ui/GUI_ui.py` 与 `ui/GUI.py`（二者必须逐字节相同，`tests/test_ui_shell.py:236-250`） | 中（漏跑即红） | 生成后跑 `tests/test_ui_shell.py` |

### 5.2 setting.ini（getIni 与 saveIni 都补）

| 项 | 结论 |
|---|---|
| 键名 | `browserEngine`（camelCase，与其它键一致） |
| 取值 | `auto` / `chromium` / `firefox`；缺省 `auto` |
| 写入 | `saveIni` 白名单加一行；勾选态变化时写 |
| 读取 | `getIni` 白名单归一（枚举校验 + 非法值回落 `auto` + warning） |
| 旧键迁移 | `chrome` 键**忽略**并提示（不再让字符串 truthy 反切）；`browserEngine` 与 `chrome` 并存时以前者为准 |
| API 只读视图 | **不加**第 13 键（12 键契约冻结） |

### 5.3 spec 与 API（不新增字段）

| 对象 | 现状 | 本版动作 | 证据 |
|---|---|---|---|
| `DeviceSpec.engine` | `auto/chromium/firefox`，默认 `auto` | **不动**（三值已够表达「逐任务选内核」） | `libs/kunkun_engine/spec.py:89-94`、`:406-408` |
| `SPEC_DIGEST_GOLDEN` | `6cb4f72b…` | **不动** | `tests/test_engine_spec.py:34` |
| OpenAPI 快照 | `DeviceSpec` 六字段 | **不动** | `api_service/tests/test_api_contract.py:95-108` |
| 错误码 | 14 个 | **不动**；Chrome 缺失继续 `browser_launch_failed(502)` + hint | `api_service/tests/test_api_contract.py:60-76` |
| `/healthz.ready` | `ready = browser.available and …` | **不动**（本版不改变可用性语义；任一内核可用即就绪） | `api_service/routers/meta.py:138` |

### 5.4 MCP 工具参数（零改动）

- `kunkun_run_task` 的 `inputSchema` 由 `TaskSpec` 生成（`api_service/tools.py:285-315`、`:1189`），`device.engine` 的三值枚举已经在里面 → **不需要新参数**。
- 需要改的只是**字段说明**：把 `device.engine` 的描述补一句「`auto` = 默认（Firefox 优先）；`chromium` = 显式用 Chrome；`firefox` = 显式用 Firefox」，让 AI 调用方知道默认不是 Chrome。
- `kunkun_preview_task` 的 `warnings` 会带上 §4.4 的冲突提示（`api_service/routers/tasks.py:446` 透传 `plan.warnings`），属于提示文本变化，不是 schema 变化。

### 5.5 优先级与回滚（一页说清）

**优先级矩阵**（与 §3.2 同源，此处给「谁压谁」的判定顺序）：

| 场景 | 最终意图 | 说明 |
|---|---|---|
| **API 任务** spec = `chromium` | chromium | 引擎链路唯一来源 |
| **API 任务** spec = `firefox` | firefox | 同上 |
| **API 任务** spec = `auto` | auto → R1 | **不读桌面 ini**；桌面选了 Chrome 也不影响 API 任务 |
| **GUI 任务** 勾选「使用 Chrome」 | chromium | 桌面偏好 |
| **GUI 任务** 未勾选 | auto → R1 | **默认仍为 Firefox** |

**回滚**（三档，从最轻到最重）：

1. **用户级**：GUI 取消勾选「使用 Chrome」→ 立即回到默认（Firefox 优先），并写回 ini。
2. **配置级**：把 `setting.ini` 的 `browserEngine` 改为 `auto`（或删掉该键）→ 下次启动即默认。
3. **运维级强制**（不需要，但给需要的人）：本章节**不引入**环境变量开关（见 §2.6 X5）；如确需机器级强制，用 `KUNKUN_BROWSER_DRIVER=playwright` 只能换后端不换内核，不能当回滚用——真正的强制手段是「部署时不写 `browserEngine` 键」+ 必要时把 GUI 降级为只读。回滚的验证命令见 §8.3。

### 5.6 文档面清单（需同步的 8 处）

| # | 位置 | 现状 | 改成 |
|---|---|---|---|
| 1 | `README.md:55-69` | 只讲 `KUNKUN_BROWSER_DRIVER` 驱动开关，未讲内核选择 | 补一段「内核可选：默认 Firefox；勾选『使用 Chrome』即切换，选择会被记住」 |
| 2 | `README.md:69` | 内核规则一句（auto=Firefox；勾选=Chromium；BrowserScan 强制 Firefox） | 补「显式选 Chrome 时 BrowserScan 不再强制」这半句 |
| 3 | `README.md:37-38` | 系统 Chrome 是可选依赖 | 明确「只有选 Chrome 才需要系统 Chrome；Chrome 缺失时选 Chrome 会失败并提示」 |
| 4 | `.claude/skills/kunkun-api/SKILL.md:123` | 「本机无 Playwright 浏览器时用 chromium」 | 改为「`auto` = 默认 Firefox；要 Chrome 显式传 `chromium`」 |
| 5 | 同文件 `:237` | 只讲 Firefox 缺失 | 补「显式 `chromium` 但系统无 Chrome → `browser_launch_failed`」 |
| 6 | `ui_web/js/views/run.js:31-35` | 内核下拉三项，标签「自动 auto」 | 文案改「自动（默认 Firefox）」 |
| 7 | `config/configs.py:151` | 「QQ模式默认继续使用 Firefox…只有勾选外部浏览器时才切换 Chrome/Chromium」 | 加注记「2026-11-24 起：勾选态可持久化，语义不变」 |
| 8 | `setting.ini`（示例） | 无内核键 | 加一行 `browserEngine = auto` 并注释「默认 Firefox」 |

---

## 六、实施任务拆解

> **本计划书不含实现**。下表以「扩展点」为轴：每行写清改哪个符号、破坏面、兼容手段、验收点。每个 Task 都可独立提交、独立回滚。

### 6.1 任务表

| Task | 扩展点 | 改哪个符号（文件:行） | 破坏面 | 兼容手段 | 验收点 | 依赖 | 工作量 |
|---|---|---|---|---|---|---|---|
| **T0** | 持久化链 | `libs/KunScan.py`：`Ui_Widget.__init__`（`:792-871`）加 `self.browserEngine`；`getIni`（`:1085-1102`）加枚举归一 + 忽略旧 `chrome` 键；`saveIni` 的 `params`（`:1399-1461`）加键 | 低：新增键，不动既有键语义 | 缺键 = `auto`；非法值回落 `auto` + warning；旧键忽略并提示 | ini 写 `chromium` → 读回字符串仍是 `chromium`；写 `True/ chrome / 空串` → 回落 `auto` 且有 warning；旧 `chrome` 键不再反切 | — | 0.75d |
| **T1** | 桌面控件接线 | `libs/KunScan.py`：`setupUi` 用 `browserEngine` 设 `chromeCheckBox` 勾选态（`:2903-2908`、`:2932-2934`）；`chromeChange`（`:2514-2528`）改值后写 ini；`browserHintLabel`（`:3208`）改运行时文案；`ui/GUI.ui` 文案与 `scripts/generate_qt_ui.py:76` tooltip；重生成 `ui/GUI_ui.py`/ `ui/GUI.py` | **中**：要重跑生成器，且 `tests/test_ui_shell.py:236-250` 要求两份生成物逐字节相同 | 保 widget 名与类型；不动 `ADVANCED_PARAM_GROUPS`（仍 8 组/25 参数）；不动互斥校验 | 勾选 → 重启仍勾选且 `kernel=chromium`；取消 → 回到 `kernel=firefox`；提示条三种文案正确；`GUI.py == GUI_ui.py` | T0 | 1.0d |
| **T2** | 判定表（唯一一处） | `libs/browser_driver/selector.py:168-170`：R4 早返回加条件「仅 `auto` 且未 `chrome_flag`」 | **中**：一条既有用例会红（§7.2 硬红 1） | `auto` 路径完全不变（R4 仍强制 Firefox）；显式 `chromium` 跳过 R4 | `auto + browserscan → firefox`；`chromium + browserscan → chromium`；`select_engine` 仍零 IO（`tests/test_driver_selector.py:332-336`） | — | 0.5d |
| **T3** | 冲突处置 + 启动前可用性检查 | ① 新增共享检查（建议 `libs/browser_driver/` 下的 `preflight.py`，函数 `require_kernel_available(kernel, chrome_available, firefox_available)`）：纯函数，显式 `chromium` 但 Chrome 缺失时抛 `DriverError(LAUNCH)`，hint 三段（安装系统 Chrome / 设置 `KUNKUN_CHROME_PATH` / 把内核改回默认）；② **两个**调用点各调一次：`libs/KunScan.py` 的 `open_browser_driver`（传 `bool(CHROME_PATH)`）、`libs/kunkun_engine/session.py` 启动前（传 `resolve_chrome_path() is not None`）；**OAuth 不接**（见 §2.2、§4.4）；③ `libs/KunScan.py:430-434` 的 BrowserScan 日志改成两种文案（auto 强制 / 显式尊重）；④ mismatch 计算（显式 chromium × iPhone / × BrowserScan） | 低：新增一个模块 + 日志；**不动** `select_engine` 与 `open_session` 的签名 | 检查函数只依赖标准库与 `libs/browser_driver/errors.py`；warning 文案不得出现 `playwright` 字样（C2） | ① 显式 `chromium` + 无 Chrome → 502 + 三段 hint；② `firefox_available` 取 True/False 行为一致（都失败、同一条 hint）；③ BrowserScan 日志同时含「自动模式强制」与「已按显式选择执行」；④ `auto` 路径不产生 mismatch；⑤ `auto` + Chrome 与 Firefox 都不可用 → 502 + 三段 hint（`R2` 只选内核，可行性由 preflight 判），与「显式 chromium 无 Chrome」共用同一出口 | T2 | 0.75d |
| **T4** | 结果可观测 | `libs/kunkun_engine/spec.py:834-863` 增 `kernel/backend/engine_mismatch`（15→18）；`libs/kunkun_engine/session.py` 写入；报告/导出统计 | 低（带默认值）；**不得**投影到 `TaskResultItem` | 只落 `payload_json`；`spec_digest` 输入是 `TaskSpec`（12 字段）不受影响 | `visit_result.kernel/backend/engine_mismatch` 可读；`api_service/tests/test_api_results.py:272` 仍绿；`tests/test_engine_spec.py:34` 仍绿 | T3 | 0.5d |
| **T5** | Chrome 指纹自洽 | `libs/Ruln.py:2166-2168`（缺陷 A）；`libs/browser_driver/nodriver_backend.py:693-697`（B）、`:830-837`（C）、`:736-738`（D） | 中：A 的改动影响所有内核的 `userAgentData` 行为 | A 只对 Safari/iOS 家族删、Chrome 家族保留（复用 `libs/Ruln.py:1029-1038` 的判据）；B/C 有既有断言要同步改 | Android+Chrome 三方对齐；iOS+Chrome 不下发 `sec-ch-ua*`；`HarmonyOS` 不再是机型；portrait 判定修正 | — | 1.0d |
| **T6** | 测试与验收 | 新增用例（§7.3）+ 改 2 条硬红 | 中：改测试期望而非实现 | 每条硬红都在 §7.2 写明为什么红、怎么改 | 全量 `failed==0`、`collected ≥ 1339+新增`、冒烟矩阵全过 | T0–T5 | 1.25d |
| **T7** | 文档 8 处 | 见 §5.6 | 低 | 逐条对照 | 文档与行为一致 | T1–T5 | 0.5d |
| **T8** | 发版串联 | 版本号、CHANGELOG、发版报告（§10） | 低 | — | 三处版本号一致；CHANGELOG 有口径条目 | T6 | 0.25d |

合计 **6.5 人日**（0.75+1+0.5+0.75+0.5+1+1.25+0.5+0.25）。

### 6.2 执行顺序与配比

1. **T0 → T1 必须同批**：只加 ini 键不改控件，等于「键存在但没人读」；只改控件不加白名单，等于「勾了还是不记得」。
2. **T2 与 T3 同批**：R4 条件化后若不算 mismatch，用户会看到「显式选 Chrome 跑了 Chromium」但不知道为什么，也没有可审计痕迹。
3. **T4 与 T5 可并行**，但都必须在 T6 之前落地——否则验收只能靠人工看日志。
4. **本版没有「默认值变更」步骤**，因此不存在「先备份、再翻默认」这类顺序要求。

---

## 七、测试与验收

### 7.1 回归基线

| 项 | 数值 | 复现 |
|---|---|---|
| 收集数 | `1339 tests collected`（本轮实测 3.04s；耗时随机器浮动，回归基线只看收集数） | `uv run pytest --collect-only -q | tail -1` |
| 通过口径 | `failed == 0`；`collected ≥ 1339` + 新增用例数（本版 11 条）；`skipped` 不高于基线 | `uv run pytest -q 2>&1 | tail -3` |
| 三数一起报 | `passed / skipped / failed`，并注明 skip 原因（缺 Chrome / 缺 Firefox / 需代理） | 只报 `passed` 会被 skip 掩盖 |

### 7.2 受影响测试（按「不翻转默认」重算）

> **为什么不是上一版的 13 条**：那 13 条红的前提是「`auto` 翻成 Chrome / 删 R4 / 家族默认路由」。本版默认仍为 Firefox，`auto` 路径的用例全部照旧，所以真正的硬红只有 **2 条**，其余是「改法不同才红」的条件红。

**硬红 2 条（一定红，必须改期望或改文档串）**

| # | 用例 | 位置 | 会红的原因 | 处理 |
|---|---|---|---|---|
| 1 | `matrix[R4-browserscan-forces-firefox]` | `tests/test_driver_selector.py:82-85`（`engine="chromium"` + `https://www.browserscan.net/` → 期望 `(firefox, playwright)`） | R4 条件化后，显式 `chromium` 不再被强制回 Firefox → 返回 `(chromium, nodriver)` | 改期望为 `(chromium, nodriver)`，**并新增**一条 `auto + browserscan → firefox` 的对照（§7.3 #5） |
| 2 | `test_browserscan_forces_firefox_but_keeps_original_ua_and_full_fingerprint` | `tests/test_scan_mode.py:192-211`（`:200` 断言源码含「BrowserScan 检测页强制使用 Firefox」，`:203` 断言 `target_url=url,`） | 日志要改成「auto 强制 / 显式尊重」两种语义，原字符串不再成立 | 改为断言新文案（例如含「自动模式下强制 Firefox」与「已按显式选择执行」），`target_url=url,` 保留 |

**条件红 6 条（改法不同才会红，逐条给条件与处置）**

| # | 用例 | 触发条件 | 处置 |
|---|---|---|---|
| 1 | `test_chromium_launch_only_depends_on_external_browser_checkbox`（`tests/test_scan_mode.py:93-106`，`:98` 断言字面量 `engine="chromium" if chrome else "auto"`） | 若 GUI 改成「传解析后的 engine」而不是沿用该表达式 | **本版沿用原表达式**（`self.chrome` 只是来源变了），保持绿；若将来重构成解析层，需同步改这条字面量断言 |
| 2 | `test_qq_user_agent_uses_firefox_unless_chrome_checked`（`:81-90`） | 若改 `should_use_chromium_for_device` 语义 | 本版不动该函数（仍是 `bool(chrome)`），保持绿 |
| 3 | `test_entry_points_no_longer_use_async_playwright`（`:312-317`，禁 `playwright` 字样） | 若 warning/注释在 `KunScan.py` 或 `session.py` 里出现 `playwright` | warning 文案一律写「回退驱动」而不写库名；保持绿 |
| 4 | `test_result_min_set_is_frozen`（`api_service/tests/test_api_contract.py`：字段集 `:126-141` + 用例 `:392-394`） | 若把新字段投影进 `TaskResultItem` | 本版只进 `VisitResult` / `payload_json`；保持绿 |
| 5 | `test_spec_digest_golden_is_frozen`（`tests/test_engine_spec.py:465-467`） | 若新增 spec 字段或改默认值 | 本版不动 spec；保持绿 |
| 6 | `tests/test_ui_advanced_params.py:32-38`、`:55-67` 与 `tests/test_ui_run_view.py` 的控件断言 | 若换控件类型/改名（例如改成三值下拉） | 本版保留 `chromeCheckBox`，保持绿 |

**必须保持绿（本版最需要盯的免费安全网）**

| 用例 | 位置 | 为什么它是安全网 |
|---|---|---|
| `test_select_engine_returns_two_strings`（全默认 == `(firefox, playwright)`） | `tests/test_driver_selector.py:240-246` | **默认仍为 Firefox 的直接证据**，它一红就说明默认被改了 |
| R4 的 auto 路径（`R4-browserscan-outranks-r2`、priority_edges 里那条） | `tests/test_driver_selector.py` | 证明「auto 时仍强制 Firefox」 |
| R1/R2/R3a/R3b/R5 全部矩阵与边界 | `tests/test_driver_selector.py` | 判定表其余部分未被动过 |
| `test_build_task_plan_supports_no_proxy_dry_run_and_engine_choice` | `tests/test_engine_planner.py:264-281` | 预览仍把 `auto` 显示为 Firefox |
| `test_kernel_family_matches_ua` 的 5 例参数化 | `tests/test_oauth_login.py`（参数表 `:326-350`、断言 `:353-357`） | OAuth 未动，符号保留 |
| UI 的 8 组 / 25 参数 / 互斥校验 | `tests/test_ui_run_view.py:102-117`、`tests/test_ui_advanced_params.py` | 证明控件形态没变 |

### 7.3 新增用例（11 条）

| # | 用例名 | 落点 | 断言 |
|---|---|---|---|
| 1 | `test_browser_engine_ini_roundtrip` | `tests/test_scan_mode.py` | ini 写 `chromium` → 构造 `Widget` 后 `chromeCheckBox.isChecked() is True`；写 `auto` → False；往返写盘后键只出现一次 |
| 2 | `test_chrome_choice_persists_and_drives_kernel` | `tests/test_scan_mode.py` | 勾选 → 捕获 `open_browser_driver` 的 `engine=="chromium"` 且 `kernel=="chromium"`；取消 → `engine=="auto"` 且（Firefox 可用时）`kernel=="firefox"` |
| 3 | `test_invalid_browser_engine_falls_back_to_auto` | `tests/test_scan_mode.py` | ini 写 `chrome` / `True` / 空串 → 归一为 `auto`，有 warning，**不**变成 chromium |
| 4 | `test_legacy_chrome_key_is_ignored` | `tests/test_scan_mode.py` | ini 只有 `chrome = False` → 不反切（`kernel=firefox`），且有一条「旧键已废弃」提示 |
| 5 | `test_browserscan_respects_explicit_chromium` | `tests/test_driver_selector.py` | `auto + browserscan → (firefox, playwright)`；`chromium + browserscan → (chromium, nodriver)` |
| 6 | `test_iphone_with_explicit_chromium_warns_and_marks_mismatch` | 引擎结果用例 | iPhone UA + `device.engine=chromium` → `kernel=="chromium"`、`engine_mismatch is True`、`warnings` 有 iOS 不一致提示 |
| 7 | `test_explicit_chromium_without_chrome_fails_with_hint` | `tests/test_driver_contract.py` | `engine=chromium + chrome_available=False` → `DriverError(LAUNCH)`，hint 含「安装 Chrome」「`KUNKUN_CHROME_PATH`」「改回默认」；**不**回退 Firefox（`firefox_available` 两种取值都抛） |
| 8 | `test_engine_mismatch_is_false_on_normal_path` | 引擎结果用例 | Android UA + `chromium` → `engine_mismatch is False`；`auto` 路径也恒为 False |
| 9 | `test_kernel_is_observable_in_result` | 引擎结果用例 | `visit_result.kernel/backend` 可读；`TaskResultItem` 仍 14 字段 |
| 10 | `test_gui_choice_does_not_leak_into_api_task` | `tests/test_scan_mode.py` | 桌面 ini 写 `chromium`（GUI 已选 Chrome）时，`spec.device.engine=auto` 走引擎链路 → 捕获的 `engine` 仍是 "auto"；**`kernel` 断言分两分支**：① Firefox 可用 → `kernel` 为 "firefox"、`engine_mismatch` 为 False；② Firefox 不可用 → `kernel` 为 "chromium"（这是 R2 的既有回退，**不是**桌面偏好生效），`engine_mismatch` 仍为 False、`warnings` 不含「GUI 选择」类提示。两分支用同一份 ini 与 spec，只切换 `firefox_available`，用来区分「不跨层」与「无 Firefox 回退」两件事 |
| 11 | `test_api_task_with_explicit_chromium_uses_chrome` | `tests/test_scan_mode.py` | 同一台机器（ini 为 `auto`）`device.engine=chromium` → `kernel` 为 "chromium"：要 Chrome 就走显式入口 |

### 7.4 命令级口径（可直接粘贴）

```bash
# 0) 基线
cd /Users/crymang/Works/KunKun
uv run pytest --collect-only -q | tail -1
uv run python -c "from libs import browser_paths as b; print('chrome', b.resolve_chrome_path()); print('firefox', b.resolve_firefox_path('.'))"

# 1) 判定表（R4 条件化 + 默认未变）
uv run pytest tests/test_driver_selector.py tests/test_browser_paths.py -q

# 2) GUI 接线与互斥（选择持久化相关）
uv run pytest tests/test_scan_mode.py tests/test_ui_advanced_params.py tests/test_ui_run_view.py tests/test_ui_shell.py -q

# 3) 引擎契约 / spec / planner（默认未变 + spec 未动）
uv run pytest tests/test_engine_spec.py tests/test_engine_planner.py tests/test_engine_import.py -q

# 4) 驱动契约与两端后端（含指纹缺陷修复后的真机用例）
uv run pytest tests/test_driver_contract.py tests/test_driver_playwright.py tests/test_driver_nodriver.py -q

# 5) API / MCP 契约（结果最小集仍是 14 字段）
uv run pytest api_service/tests/test_api_contract.py api_service/tests/test_mcp_tools.py api_service/tests/test_api_results.py -q

# 6) 全量
uv run pytest -q 2>&1 | tail -3
```

### 7.5 真实浏览器冒烟矩阵

| 维度 | 覆盖点 | 需真浏览器 | 缺浏览器时 | 本次是否已实测 |
|---|---|---|---|---|
| 默认路径（不勾选） | `kernel=firefox backend=playwright`，页面可进业务 iframe | 是 | 缺 Firefox 时 `pytest.skip` | 未实测（本机 Firefox 由 T2 安装后才可用，需另一台机对照） |
| 显式 Chrome（勾选） | `kernel=chromium backend=nodriver`，UA/头/JS 三方对齐 | 是 | 缺 Chrome 时失败并给 hint | 部分（nodriver 真机用例已覆盖引擎路径） |
| Chrome 缺失 + 显式 Chrome | 失败 + hint，不静默回退 Firefox | 是 | — | 未实测（需临时改 `KUNKUN_CHROME_PATH` 指向不存在路径） |
| iPhone + 显式 Chrome | 能起、warning 出现、`engine_mismatch=true` | 是 | 缺 Chrome 时 skip | 未实测（需真 Chrome） |
| BrowserScan + 显式 Chrome | 不再被强制回 Firefox，且 warning 可见 | 是 | 需网络 | 未实测 |
| 默认 vs 显式 两次跑同设备 | 只有内核不同，指纹其余项不劣化（Android 三方对齐；iOS 不发 CH） | 是 | — | 部分（T2 已有 iPhone/Android 对照数据） |

### 7.6 发版门

1. `uv run pytest -q`：`failed == 0`，`collected ≥ 1339 + 11`，`skipped` 不高于基线。
2. 默认路径未被改动：`test_select_engine_returns_two_strings` 与 planner 用例仍绿（这是本版最重要的一条门）。
3. 选择持久化：§7.3 #1/#2 绿（ini 往返 + 勾选驱动内核）。
4. 冲突可见：§7.3 #5/#6/#7 绿（BrowserScan 显式优先、iPhone warning、Chrome 缺失失败）。
5. 指纹不劣化：Android + Chrome 三方对齐、iOS + Chrome 不下发 `sec-ch-ua*`（人工按 T2 的口径抽检 1 台）。

---

## 八、风险与规避

### 8.1 风险表

| # | 风险 | 触发 | 规避 |
|---|---|---|---|
| 1 | 有人把「可选」又理解成「默认改成 Chrome」 | 后续迭代看错文档 | 本册 §1.4、§2.6 明写不做；发版说明第一句写「默认不变」；`test_select_engine_returns_two_strings` 作为守门用例长期保留 |
| 2 | ini 归一写漏，垃圾值把内核翻成 Chromium | 只做 `saveIni` 不做 `getIni` 归一 | T0 的三步落点缺一不可；§7.3 #3/#4 两条用例锁死「不反切」 |
| 3 | 勾选态与 ini 不一致（GUI 显示勾了、实际跑 Firefox） | 只在 `chromeChange` 写值，没在 `setupUi` 读回 | T1 的两向接线（读回 + 写回）同批；§7.3 #1/#2 覆盖 |
| 4 | R4 条件化把 auto 路径也改坏 | 条件写成「只要有 engine 就跳过 R4」 | 条件必须是「`kernel_engine == auto` 且未 `chrome_flag`」；`R4-browserscan-outranks-r2` 与 priority_edges 两条 auto 用例必须保持绿 |
| 5 | warning 文案触发 C2（`KunScan.py`/`session.py` 禁 `playwright` 字样） | 顺手写了「回退到 Playwright」 | 文案统一写「回退驱动」；`tests/test_scan_mode.py:312-317` 会直接抓 |
| 6 | 新字段被误投影到 API | 有人图省事把 `VisitResult` 直接序列化 | API 由 `_serialize_result_row` 显式构造 14 字段（`api_service/routers/tasks.py:1152-1214`）；`test_api_results.py:272` 守门 |
| 7 | 指纹缺陷 A 改动波及非 Chrome 路径 | 把「删 `userAgentData`」整体删掉 | A 只改「按家族删除」，Firefox 路径本来就没有该属性，等价于不变；T5 的验收要同时跑 Android + Chrome 与 iOS + Chrome 两组 |
| 8 | 用户以为「选 Chrome 就一定更好」 | 没有提示 | §4.4 的 warning + `engine_mismatch` 就是答案；文档 §5.6 第 3 条也写明「Chrome 缺失时会失败」 |

### 8.2 三个陷阱

1. **`getIni` 的 `hasattr` 过滤**：新属性必须在 `Ui_Widget.__init__` 里先声明，否则 ini 里的值会被静默丢弃——这是「键加了但读不到」的最常见原因（`libs/KunScan.py:1100-1101`）。
2. **字符串 truthy**：`getIni` 写入的永远是字符串，`bool("False") is True`。任何新的布尔/枚举键都必须显式归一，不能靠 `bool()`。
3. **WebUI 与产品链路的「Chrome 可用」不是同一套判定**：WebUI 测试用 `playwright.chromium.launch(channel="chrome")`，产品链路用 `resolve_chrome_path()` + `executable_path`。WebUI 冒烟绿 ≠ 产品链路能找到 Chrome。

### 8.3 回滚与验证

**回滚（三档）**

```bash
# 1) 用户级：GUI 取消勾选「使用 Chrome」——立即回默认，并写回 ini
#    （无命令，界面操作；等价于 ini 里 browserEngine = auto）

# 2) 配置级：直接改 ini（重启生效）
#    setting.ini
#    browserEngine = auto        # 默认：Firefox 优先
#    （删掉这一行等价于 auto）

# 3) 运维级：部署模板不写 browserEngine 键（= auto），需要临时强制时只改这一行
grep -n "^browserEngine" setting.ini || echo "browserEngine 缺省 = auto（默认仍为 Firefox）"
```

**验证回滚是否生效（可粘贴）**

```bash
# 默认路径：不勾选时内核应为 firefox（Firefox 可用时）
uv run python - <<'PY'
from libs.browser_driver.selector import select_engine
print(select_engine())            # 期望: ('firefox', 'playwright')
print(select_engine(engine="chromium"))  # 期望: ('chromium', 'nodriver')
PY

# 选择持久化：写 ini → 重启 → 勾选态与内核都应对上
uv run pytest tests/test_scan_mode.py -q -k "browser_engine or persists"
```

> 本版**没有**「一键把全局翻成 Firefox」的环境变量，也不应该有：默认就是 Firefox，回滚等于「什么都不选」。运维若需要机器级固定，请固定 `browserEngine` 这一行，而不是引入第二套开关（§2.6 X5）。

---

## 九、里程碑

| 里程碑 | 内容 | 依赖 | 预估 | 出口判据 |
|---|---|---|---|---|
| M0 | 持久化链（T0） | — | 0.75d | ini 往返 + 垃圾值回落两条用例绿 |
| M1 | 控件接线 + 判定表条件化（T1/T2） | M0 | 1.5d | 勾选态跨进程存活；auto 路径 R4 仍强制 Firefox |
| M2 | 冲突与可观测 + 指纹四修（T3/T4/T5，T5 可与 M1 并行） | M1 | 2.25d | 三类冲突各有用例；三字段可读；Android/iOS + Chrome 抽检通过 |
| M3 | 测试与验收（T6） | M1–M2 | 1.25d | §7.2 两条硬红处理完毕、§7.6 五道门全过 |
| M4 | 文档与发版（T7/T8） | M3 | 0.75d | 8 处文档对齐；版本号三处一致 |

关键路径：M0 → M1 → M2 → M3 → M4，合计 **6.5 人日**；T5 与 M1 并行，日历上约 5.5 天。

---

## 十、发版衔接

### 10.1 版本推进

| 项 | 现值 | 目标 | 落点 |
|---|---|---|---|
| App 版本 | `2.7.0` | **`2.8.0`** | `config/configs.py:31` 的 `APP_VERSION`、`pyproject.toml` 的 `[tool.kunkun.release] app_version` |
| Python 包版本 | `0.4.0` | **`0.5.0`** | `config/configs.py:34` 的 `PYPROJECT_PACKAGE_VERSION`、`pyproject.toml` 的 `version` |
| 变更说明 | `APP_VERSION_NOTE` / `RELEASE_NOTES` | 追加一条「内核可选：默认 Firefox，可持久选择 Chrome」 | `config/configs.py:32`、`:37-38` |
| 发版报告 | — | 新增 `docs/releases/v0.5.0-<日期>.md`（照 `docs/releases/TEMPLATE.md`） | — |

### 10.2 必须同步的文件清单

1. `config/configs.py`（版本三元组 + 一条历史决策句注记）
2. `pyproject.toml`（`version`、`[tool.kunkun.release]`）
3. `README.md`（§5.6 第 1–3 条）
4. `CHANGELOG.md`（§10.3）
5. `.claude/skills/kunkun-api/SKILL.md`（§5.6 第 4–5 条）
6. `ui/GUI.ui` + `ui/GUI_ui.py` + `ui/GUI.py`（生成链三件同批）
7. `setting.ini`（示例加一行 `browserEngine = auto`）
8. `ui_web/js/views/run.js`（内核下拉文案）

### 10.3 CHANGELOG 口径

```markdown
## [2.8.0] - 2026-11-25

浏览器内核可选化（App 2.8.0 / Python 包 0.5.0）：**默认内核不变，仍为 Firefox**；Chrome 从「藏在勾选框里、
且重启就丢」升级为一等可选项——选择会被记住、冲突会被提示、实际内核可审计。spec 字段、SPEC_DIGEST_GOLDEN、
14 个错误码、OpenAPI/MCP schema、结果最小集 14 字段全部未变。

### Changed
- 桌面「使用外部浏览器」勾选框改文案为「使用 Chrome（默认 Firefox）」；勾选状态写入 setting.ini 的
  browserEngine 键，重启后仍生效（旧版从未落盘，勾了等于没勾）。
- setting.ini 新增 browserEngine（auto/chromium/firefox，缺省 auto）；非法值回落 auto；旧 chrome 键
  已废弃并被忽略（旧版手写 chrome = False 会被当成真值反切成 Chromium，本次修掉）。
- BrowserScan 站：自动模式仍强制 Firefox；用户显式选择 Chrome 时改为尊重选择并给出提示。
- 显式选 Chrome 但系统无 Chrome：任务失败并给出可执行提示，不再静默改用其它内核。
### Added
- VisitResult 新增 kernel/backend/engine_mismatch（15 → 18 字段；API 结果最小集仍 14 字段）。
- 显式选 Chrome 遇到 iPhone/iPad 设备时给出指纹不一致提示，并在结果标记 engine_mismatch。
### Fixed
- Android 设备在 Chrome 内核下 navigator.userAgentData 被无条件删除，造成「HTTP 头有 sec-ch-ua、JS 里没有」。
- _ua_client_hint_model 把 HarmonyOS 当机型；screen.orientation 在非 Android 下误判 landscape；
  nodriver 后端关于 sec-ch-ua 必然存在的错误注释。
### Notes
- 默认行为零变化：不勾选「使用 Chrome」时仍是 Firefox 优先（R1 未改），无迁移动作。
```

---

## 十一、执行前确认项（含默认方案）

| # | 确认项 | 默认方案（不额外确认即按此执行） |
|---|---|---|
| 1 | GUI 是两态勾选框还是三值下拉 | **两态勾选框**（勾=Chrome，不勾=默认 Firefox）；三值只对 ini 与 API 开放。理由：保 widget 名与既有测试（§4.1） |
| 2 | 取消勾选写 `auto` 还是写 `firefox` | **写 `auto`**——这样 Firefox 缺失时仍能落到 Chromium，不会因一次取消勾选制造失败；要显式 Firefox 请手写 ini 或走 API。另：ini 显式 `firefox` 时界面显示「未勾选」+ 提示条标注「配置文件已指定 Firefox」，用户点击勾选框即写 `chromium`/`auto` 并提示「已覆盖配置文件」（GUI 两态，不静默归一） |
| 3 | ini 键名 | `browserEngine`（与 `BrowserEngine` 枚举同名，避免第二套词汇） |
| 4 | 旧 `chrome` 键怎么处理 | **忽略 + 提示**，不做真值转换（转换会重演字符串 truthy 的坑） |
| 5 | 显式选 Chrome 撞 BrowserScan | 尊重选择 + warning；auto 时仍强制 Firefox（§4.4 #1） |
| 6 | iPhone + 显式 Chrome | 允许 + warning + `engine_mismatch=true`（§4.4 #2） |
| 7 | Chrome 缺失但用户选了 Chrome | 失败 + hint，不回退 Firefox（§4.4 #3） |
| 8 | 是否引入机器级强制开关 | **不引入**（默认已是 Firefox，回滚=取消选择；引入第二套开关只会制造优先级混乱） |
| 9 | 新字段命名 | `kernel`/`backend`/`engine_mismatch`（不用 `engine_degraded`——本版没有降级链） |
| 10 | 是否同步改 OAuth 的内核选择 | **不改**（OAuth 是登录辅助入口，与扫码主链路解耦；其符号与测试保持原样） |
| 11 | 是否未来提供「机器级默认」（让 API 任务也跟随桌面偏好） | **不做**：API/MCP 走显式 `device.engine`，桌面偏好不跨层（§1.5、§3.2）；确有需要时由客户端传参 |

---

## 附：与既有文档的衔接

- **旧文件已删除**：`2026-11-24-kunkun-chrome-primary-browser-plan.md`（按「翻转」假设写成）已被本文件取代并删除；如在他处看到引用它的链接，以本文件为准。
- 被废弃的结论集中列在 §2.6「作废项」（X1–X9），包含「删除 R4」「UA 家族默认路由」「R6/R6-iOS 降级链」「`KUNKUN_BROWSER_KERNEL`」「三值下拉」「`engine_degraded`」「硬红 13 条 / 17 格矩阵」等，后来者不必再翻旧文档。
- 与 `docs/plans/2026-11-23-kunkun-nodriver-migration-plan.md` 的关系：那份计划把 Chromium 的驱动定为 nodriver，本册沿用（§4.3），没有推翻它。
- 与 `docs/plans/2026-11-23-kunkun-api-service-plan.md` 的关系：API 形状零改动；本册只补 `device.engine` 的字段说明（§5.4）。
- 四份调研笔记（`docs/plans/notes/`）仍然有效，可继续作为证据源；但其中「翻转默认内核」的建议部分随本册一并作废。
