"""SCOPE 巡界 项目集中配置常量。

项目名称、版本、路径文件名、运行阈值、日志格式、AI 提示词等需要经常调整的
常量统一放在这里，业务代码只引用本文件，避免多处硬编码。
"""

from __future__ import annotations

import os
from pathlib import Path

from config.env_compat import install_env_aliases

# 品牌改名过渡层（计划书 §5）：新名 SCOPE_* 优先、旧名 KUNKUN_* 仍生效。
# 导入本模块即补齐一次（幂等，不重复写、不重复告警），保证 libs/ 的旧读点同步。
install_env_aliases()

# 视觉 AI 中转站配置：默认走云雾 OpenAI Chat 兼容识图接口。
# 如需内置固定 Key，可把多个 Key 用逗号/分号/换行分隔写入 VISION_API_KEYS。
VISION_API_BASE_URL = "https://api.zhongzhuan.chat/v1"
VISION_API_MODEL = "gpt-5.4-mini"  # "gpt-5.4-mini"
VISION_API_MODE = "chat_completions"
VISION_API_KEYS = os.environ.get("VISION_API_KEYS", "")  # 开源版不内置 Key，走环境变量注入
VISION_KEY_POOL_RPM = 2000
VISION_KEY_COOLDOWN_SECONDS = 60
VISION_SCREENSHOT_FORMAT = "jpeg"
VISION_SCREENSHOT_QUALITY = 80

# 基础项目信息
APP_NAME = "SCOPE"             # 展示名：窗口标题 / API title / 文档，只用于展示
APP_NAME_ZH = "巡界"
PACKAGE_NAME = "scope"         # 安装名 / 打包名：必须小写，setup.py 与 pyproject 对齐
APP_ALTERNATE_NAME_ZH = "然专用"
APP_AUTHOR = "CryMang"
APP_CONTACT = "t.me/BurialBl"

# 版本信息：每次功能变更请同步更新这里，并按需同步 pyproject.toml 的包版本。
APP_VERSION = "3.0.0"
APP_VERSION_NOTE = "浏览器供给改造（App 3.0.0 / Python 包 0.7.0，用户可见的获取方式变更：发行物不再内置浏览器，首次使用需下载一次或显式选择本机浏览器）：打包剥离 firefox/（PACKAGED_DATA_DIRS 去掉 firefox、build.ps1 删除 --add-data=firefox，省 ≈308MB），同时把版本矩阵表 libs/browser_provision/browsers.lock.json 作为随包单文件（缺了它应用内安装永远 lock_missing）；新增 libs/browser_provision/ 供给层（三平台候选枚举 + 八道闸门 + 六条排序 + manifest/lock/文件锁 + Range 续传下载 + zip-slip 防护解压 + 安装状态机）；Chromium 用 Playwright 映射的 Chrome for Testing（source=cft 145.0.7632.6，zip 162–173 MiB）、Firefox 用 Playwright 补丁构建（source=playwright rev1509 / 146.0.1，zip 93–110 MiB），表内 sha256 为真实摘要（非 TOFU）；GUI 首次启动向导（browserAutoInit=ask/always/never）+ 设置页浏览器区块 + 老用户 firefox/ 一键迁移（同盘 rename、跨盘复制校验后删源、失败保留原目录）；CLI 四条命令 --browser-status / --browser-setup / --browser-verify / --browser-forget（--dry-run --print-urls 零网络）；API 新增 /api/v1/browsers* 6 项操作（错误码零新增，/healthz 三字段与 ready 判定未变，SPEC_DIGEST_GOLDEN 因 TaskSpec 未改而保持不变）；MCP 工具 18→20；设置项 browserSource（managed/system/custom/auto 过滤）、browserPinnedVersion（钉版，缺失明确报错）、browserDownloadProxy（system→trust_env=True、none→直连、默认 task 在安装场景等价直连）全部有执行期语义；SCOPE_BROWSER_PROVISION=legacy 一键回滚到 2.9.0 冻结表（不下载、不读 manifest、不认 browsers/）；验证见 docs/reports/browser-provision-verification.md（AC-1~AC-10 全 PASS，AC-1 发行物未构建 / AC-2 无干净机为等价证据）与 docs/reports/browser-provision-smoke.md（Windows/Linux 行待真机补）。"
APP_DISPLAY_VERSION = f"{APP_VERSION} By:{APP_CONTACT}"
PYPROJECT_PACKAGE_VERSION = "0.7.0"

# 发布说明，供 pyproject.toml 的 [tool.kunkun.release] 同步参考。
# 注意（tests/test_version_consistency.py）：RELEASE_NOTES[0] 必须与 pyproject.toml 的
# [tool.kunkun.release].update_notes[0] **同文**。3.0.0 / 0.7.0 切版时，浏览器供给这条
# 已与 pyproject 一起上抬到 [0]；更早的条目顺延，历史一条不删。
RELEASE_NOTES = [
    # [0] 必须与 pyproject.toml [tool.kunkun.release].update_notes[0] 同文（3.0.0 / 0.7.0 切版）。
    "浏览器供给改造（App 3.0.0 / Python 包 0.7.0，用户可见的获取方式变更：发行物不再内置浏览器，首次使用需下载一次或显式选择本机浏览器）：打包剥离 firefox/（PACKAGED_DATA_DIRS 去掉 firefox、build.ps1 删除 --add-data=firefox，省 ≈308MB），同时把版本矩阵表 libs/browser_provision/browsers.lock.json 作为随包单文件（缺了它应用内安装永远 lock_missing）；新增 libs/browser_provision/ 供给层（三平台候选枚举 + 八道闸门 + 六条排序 + manifest/lock/文件锁 + Range 续传下载 + zip-slip 防护解压 + 安装状态机）；Chromium 用 Playwright 映射的 Chrome for Testing（source=cft 145.0.7632.6，zip 162–173 MiB）、Firefox 用 Playwright 补丁构建（source=playwright rev1509 / 146.0.1，zip 93–110 MiB），表内 sha256 为真实摘要（非 TOFU）；GUI 首次启动向导（browserAutoInit=ask/always/never）+ 设置页浏览器区块 + 老用户 firefox/ 一键迁移（同盘 rename、跨盘复制校验后删源、失败保留原目录）；CLI 四条命令 --browser-status / --browser-setup / --browser-verify / --browser-forget（--dry-run --print-urls 零网络）；API 新增 /api/v1/browsers* 6 项操作（错误码零新增，/healthz 三字段与 ready 判定未变，SPEC_DIGEST_GOLDEN 因 TaskSpec 未改而保持不变）；MCP 工具 18→20；设置项 browserSource（managed/system/custom/auto 过滤）、browserPinnedVersion（钉版，缺失明确报错）、browserDownloadProxy（system→trust_env=True、none→直连、默认 task 在安装场景等价直连）全部有执行期语义；SCOPE_BROWSER_PROVISION=legacy 一键回滚到 2.9.0 冻结表（不下载、不读 manifest、不认 browsers/）；验证见 docs/reports/browser-provision-verification.md（AC-1~AC-10 全 PASS，AC-1 发行物未构建 / AC-2 无干净机为等价证据）与 docs/reports/browser-provision-smoke.md（Windows/Linux 行待真机补）。",
    "运行产物目录重构（App 2.9.0 / Python 包 0.6.0，minor：用户可见的布局变更，API 契约不变）：GUI 任务产物由运行期根目录下的裸数字目录（1/2/3…，全局 CountNumber + 先删后建）改为 runs/gui-<YYYYMMDD>-<HHMMSS>-<scan_mode>-<序号>/，报告、networkLog.txt 与 screenshots/ 同目录归档，起任务与收尾各打一条产物目录日志、任务表抽屉「结果」页同步显示路径；目录构造收成单一真相 libs/run_paths.py（runs_root / normalize_scan_mode / gui_task_dir_name / new_gui_task_dir），同名冲突按序号 +1 新建、全程不删已有目录，KunScan.py 移除 shutil.rmtree 与模块级 CountNumber（窗口内序号只用于任务表行号与线程登记）；引擎默认 run_root 复用同一 runs_root()，不产生 runs/runs 嵌套；新增 scripts/migrate_run_dirs.py（默认 --dry-run，历史纯数字目录搬到 runs/legacy/<原名>/，只 rename 不删除、目标已存在加后缀）与 .gitignore 的 /runs/；报告文件名规则、screenshots/ 子目录名、UI、API 布局（<data_dir>/runs/<task_id>/）、spec 与 SPEC_DIGEST_GOLDEN、14 个错误码、结果最小集 14 字段、数据库 schema 均未变。",
    "v0.5.0 遗留问题修复（App 2.8.1 / Python 包 0.5.1，默认行为不变）：新增 libs/browser_readiness.py 内核可用性探针——真启动一次 Playwright 内核（launch + 立即 close）、硬超时 8s（KUNKUN_BROWSER_PROBE_TIMEOUT 可覆盖）、进程内 TTL 缓存 600s，仅 KUNKUN_BROWSER_PROBE=1 时启用；/healthz 的 resolve_browser_status 与引擎 _firefox_available 两处同源接入，未设开关时与 2.8.0 逐字一致（只判路径、零真实启动、不 import playwright），BrowserStatus 三字段与 ready 判定未改；探针失败只降级为 firefox_available=false 并打一条 warning，auto 因此能正常回退 Chromium；preflight 的 KERNEL_UNAVAILABLE_HINT 第三段由「或把内核改回默认（Firefox）」改为「或改用本机已安装的另一个内核」（原句在显式 firefox 缺失出口自相矛盾），三个出口仍共用同一常量、hint 仍逐字符相等，README 与相关断言同步；三个 WebUI 测试夹具改为模块级 _serve 显式持有并收尾事件循环（cancel → gather → shutdown_asyncgens → shutdown_default_executor → close），属健壮性改造、零行为变化；新增 scripts/smoke_firefox_auto.py 供换环境做 Firefox 真机冒烟（退出码 0 通过 / 1 断言失败 / 2 环境不可用，不伪造结论）；API 端点、spec 与 SPEC_DIGEST_GOLDEN、14 个错误码、结果最小集 14 字段、数据库 schema 均未变。",
    "浏览器内核可选（App 2.8.0 / Python 包 0.5.0，默认内核不变、仍为 Firefox）：桌面「使用外部浏览器」勾选框改文案「使用 Chrome（默认 Firefox）」，勾选态写入 setting.ini 的 browserEngine（auto/chromium/firefox，缺省 auto）并跨重启保留，非法值回落 auto 并告警、旧 chrome 键忽略并提示；BrowserScan 检测站仅在 auto 下强制 Firefox，显式选 Chrome 时尊重选择并提示；新增 libs/browser_driver/preflight.py 启动前可用性检查（require_kernel_available，三种缺失出口共用同一条 hint），GUI 的 open_browser_driver 与引擎 run_session 两个调用点都接上，显式内核缺失即 browser_launch_failed(502) 且不静默回退；显式 Chrome 撞 BrowserScan 站或 iPhone/iPad UA 时给 warning 并在结果标记 engine_mismatch；VisitResult 15→18 增 kernel/backend/engine_mismatch（API 结果最小集仍 14 字段、spec 与 SPEC_DIGEST_GOLDEN 未变），新增内核分布汇总并在任务收尾打一条日志；Chrome 指纹四修（仅 Safari/iOS 家族删 navigator.userAgentData、机型按分号切段不再出现 HarmonyOS、screen.orientation 方向判定修正、sec-ch-ua 注释纠偏）；ui/GUI.ui 文案与生成链三件同批，桌面提示条五种运行时文案。",
    "UI/WebUI 重设计（方案 A · Ops 控制台）：桌面改为深色高密度外壳（52px 顶栏状态胶囊 + 56px 左导航 + 7 页 + 右侧详情抽屉 + 6 列任务表），简易/高级双模（桌面 6 项常用 / 25 项 8 组，Web 同步）；新增同源 WebUI /ui（原生 ES Modules，零 npm 零构建，token 只存 localStorage 不进 URL），含运行台双模与预演/运行/终态轮询、任务页 SSE 实时事件（按 seq 去重、Last-Event-ID 续传、终态关闭、连续失败降级 JSON 轮询）、设备/代理/设置页；新增 design/tokens.json 单一令牌来源与生成链（QSS + tokens.css，--check 逐字节可复现）、scripts/check_visual_tokens.py（颜色来源 + WCAG 对比度基线）、docs/design/a11y-report.md 与截图基线；打包把 ui_web 纳入 datas，打包产物 --api-serve 后 /ui 可用；执行引擎与 API 契约不变。",
    "优化会话内存与帧刷新：会话 RSS 从 1032–1055 MB 降到 711.6 MB（约 1.14× Playwright），做法是关掉 Chrome 自带扩展后台页与初始 newtab、并以 about:blank 锚点保活；100 次 evaluate 的 Page.getFrameTree 从 ~200 次降到 0–1 次，单次 evaluate 驱动开销 2.5ms → 0.38–0.53ms。",
    "修复本轮优化引入的两处回归：① 按需刷新导致动态跨站 iframe 元数据长期卡在空 URL / cross=false（占位淘汰 + 自愈 + 刷新后仍置脏修复，真机 6/6）；② 关闭初始空白页导致 close 最后一页后 Chrome 退出、多轮 scan_count 必失败（about:blank 锚点 tab 修复，真实引擎 scan_count=2/3 两后端通过）。",
    "修复 OOPIF（跨站 iframe）帧可见性与索引对齐：Target.setAutoAttach(flatten) + target 事件与 Page.getFrameTree 本地帧按创建顺序合并，nodriver 与 Playwright 的 page.frames() 列表与 srcdoc 索引完全一致；跨站帧保留占位、求值抛 DriverError。",
    "修复 OOPIF 跨导航幽灵帧：以 Target.getTargets 当前结果重建 + 主帧导航/reload 清空 + 主帧 DOM 跨站 iframe 兜底，连续导航后不再残留旧 target，占位帧 url 不再为空串。",
    "修复认证代理特殊字符凭据：凭据只编码一次、解码幂等（p@ss / p%40ss / p%2540ss 归一），ProxyForwarder 用明文凭据上游；http:// 目标与 socks4 等不支持协议均显式 DriverError，不静默失败或直连。",
    "修复真机对照发现的 3 个 nodriver 后端缺陷并完成复核：① 设备仿真改为从 device_record 派生 UA / 视口 / 触摸 / 语言（HTTP 请求 UA 与 innerWidth 恢复一致）；② evaluate 无参函数形态按函数调用（验证码滚动 / iframe 矩形 / 聚焦 / 回车 / 录制标题恢复）；③ about:srcdoc / about:blank 同源帧不再被误判跨域。修复后 20 台设备 × 19 维度指纹对照 100% 一致。",
    "新增浏览器驱动抽象层 libs/browser_driver/：BrowserDriver / DriverContext / DriverPage / DriverFrame 四个契约 + LaunchOptions / DriverError + select_engine 纯函数 + open_session 统一入口；业务层（visit / automation / captcha_solver / simulateHuman / automation_recorder / rule_matcher / Ruln）只依赖契约，白名单测试锁定 libs/ 除 browser_driver/ 外零 playwright / nodriver import。",
    "新增 nodriver 后端（Chromium，CDP 直连）：Page.addScriptToEvaluateOnNewDocument + 首次 reload 的注入时序、参数化脚本序列化（含 U+2028/2029）、同源帧 executionContext 绑定与消散降级、截图 base64 解码、鼠标/触摸/键盘走 Input.*；唯一 import nodriver 的文件，与 playwright_backend 互不 import。",
    "新增 Playwright 后端（Firefox 内核 + Chromium 回滚通道）：launch / new_context 参数与迁移前逐项一致（user_agent、device_scale_factor、has_touch、is_mobile、locale、Accept-Language、socks prefs、firefox_user_prefs），KUNKUN_BROWSER_DRIVER=playwright 可整链路回滚迁移前行为。",
    "三处入口统一接入 open_session：libs/KunScan.py（open_browser_driver）、libs/kunkun_engine/session.py（run_session）、libs/oauth_login.py；新增 KUNKUN_BROWSER_DRIVER 灰度开关（nodriver 默认 / playwright 回滚）与 spec.browser.driver（auto / nodriver / playwright），内核与驱动解耦：Firefox 恒走 Playwright，BrowserScan 检测页强制 Firefox 的既有规则保留。",
    "契约补齐受信输入：DriverPage 新增 type_text（逐字真实按键）与 wheel（真实滚轮），验证码答案写入与分段滚动恢复真实事件主路径（isTrusted=true），JS 原生 setter 与 window.scrollBy 降级为兜底（captcha_solver / simulateHuman）。",
    "依赖与打包：pyproject 新增 nodriver>=0.50,<0.51（Playwright 保留，Firefox 内核与回滚通道仍需要）；kunkun.spec 与 build.ps1 补齐 nodriver 子模块与两个延迟导入后端的 hidden-import（模块图已验证入包），tests/test_packaging_datas.py 增加 spec AST 解析与 spec↔build.ps1 一致性断言。",
    "许可证披露：本次首次引入 AGPL-3.0 组件 nodriver（此前发行物仅含 Apache-2.0 的 playwright）；项目定位开源，copyleft 义务与开源分发相容。新增 THIRD_PARTY_NOTICES.md 逐组件记录（Playwright Apache-2.0 / nodriver AGPL-3.0 / mss MIT / websockets BSD-3-Clause / deprecated MIT / wrapt BSD-2-Clause）。",
    "新增真机对照与验收资产：scripts/fingerprint_driver_compare.py（20 台设备 × nodriver/Playwright 的指纹、驱动语义与启动耗时/内存对照）、docs/reports/nodriver_migration_2026-11-23.md（逐维度结论、差异原因与未验证项）、tests/test_driver_contract.py / test_driver_selector.py / test_driver_playwright.py / test_driver_nodriver.py。",
    "文档：README 浏览器自动化描述改为「nodriver（Chromium）+ Playwright（Firefox）」，新增 KUNKUN_BROWSER_DRIVER 说明与环境要求（系统 Chrome/Chromium）；docs/plans/ 新增 nodriver 迁移计划书。",
    "新增对外 API 服务入口 main.py --api-serve（FastAPI + uvicorn，单 worker，默认 127.0.0.1:8787）：统一响应信封、请求追踪 request_id、14 个稳定错误码与 OpenAPI 3.1 对外契约，GUI 既有行为完全不变。",
    "新增无头执行内核 libs/kunkun_engine/：TaskSpec 契约、planner 计划器、TaskRunner/SessionRunner/VisitHost、代理与错误码、事件 hooks；API 与 GUI 共用同一套执行能力，import 期无 GUI 副作用。",
    "新增任务能力：创建（Idempotency-Key 幂等、?wait=N、dry_run）/列表（过滤 + keyset 分页）/详情/事件流（SSE + JSON 增量）/结果最小集/取消/重试/预览/产物下载，任务在子进程中执行、终态不可变。",
    "新增资源能力：设备池统计与设备预演、代理连通测试与出口 IP、脱敏配置视图（白名单 12 键，绝不写 setting.ini）。",
    "新增 AI 直连层 api_service/tools.py（10 个 MCP / function-calling 工具定义）与 api_service/mcp_server.py（内置 JSON-RPC 2.0 over stdio 最小 MCP Server），并新增免鉴权 GET /api/v1/tools.json；v1 只交付 stdio，HTTP POST /mcp 推迟。",
    "新增安全加固：scopes 矩阵（read/tasks:read/tasks:write/devices:read/proxies:test/config:read/admin）、每分钟限流、SSRF 与回调白名单校验、审计 SQLite + JSONL 双写、统一 redact 脱敏、admin token 签发/列表/吊销。",
    "新增终态 webhook 自动投递与事件 exactly-once：任务落 succeeded/failed/cancelled/timed_out 且配置 spec.output.callback_url 时投递一次（HMAC 签名，失败只追加 callback_failed 事件、不改 tasks 行）；任务级事件按任务去重，SSE 不再重复推送终态。",
    "打包与发版：kunkun.spec 补齐 uvicorn 动态导入 hiddenimports（loops/protocols/lifespan）与 api_service.mcp_server/api_service.tools 入口；.gitignore 覆盖 api_data/、runs/、api_token.txt 等 API 运行期产物。",
    "新增发版契约测试：OpenAPI 契约快照、真实 HTTP dry_run 端到端冒烟、系统 Chrome 真实浏览器冒烟、版本三处一致性测试。",
    "设备库运行时回退链：打包发行版缺明文 DeviceDataDecode.json 时自动回退解密读取 DeviceDataEncode.json，解密失败明确报错，调用方零改动，开发环境行为不变。",
    "修复 11 个既有测试失败：恢复 is_browserscan_url 与 BrowserScan 强制 Firefox、恢复 _is_iframe_wrapper_url 包装页 iframe 等待、截图仅 .jpg/.jpeg 目标才传 jpeg 参数、Soul nativeSoulPageTrackId 回退改 seed 派生（移除 Math.random）、Battery guard 恢复嵌套结构、write_encrypted_device_config 与明文读取对齐、截图进视觉前归一化 PNG、DeviceDataDecode.json 按冻结断言重烘焙（微信 Android 76/95/10/10、token 恢复 4A36）、重新生成并纳入 js/DeviceDataEncode.json、build.ps1 主程序打包改用 Encode、设备管理工具包同时打包 Decode+Encode。",
    "新增 OAuth 登录入口模式：新增 libs/oauth_login.py 与 main.py --oauth-launch 分发，支持指定授权 URL、代理、账号 profile-id、device-mode 和 user-data-dir，复用既有设备配置、内核判定、browser_paths 与 Ruln 指纹注入，按 OAUTH_STATUS:completed/failed/closed 契约输出状态并退出；不实例化 KunScan 扫码任务类，也不改动既有 GUI/任务链路。",
    "新增 Soul 浏览器访问模式：基于 5000 条真实访客日志清洗并烘焙 400 台 Android + 207 台 iPhone 独立设备池，支持动态切换 WIFI/5G/4G 网络类型，完善 Soul 内嵌 Webview 反检测指纹、__OUTER_UA__ 与 postMessage 握手伪装。",
    "修复设备管理工具烘焙设备库时 REV/ 重复：微信 Android 自动随机生成唯一 REV，微信 iPhone、浏览器、QQ 设备池移除误带 REV，并确保导出的 DeviceDataDecode.json 各设备池 UA/REV 均不重复。",
    "修复设备管理工具烘焙微信设备库时 REV/ 重复：微信 Android 自动随机生成唯一 REV，微信 iPhone 移除误带 REV，并确保导出的 DeviceDataDecode.json UA/REV 均不重复。",
    "修复数字暗号验证码识别失败：涂抹兜底策略从顶底各20%改为顶底各40%（保留中间20%），确保背景人物被遮掉而非遮掉弹层外无关区域；同步优化识别提示词隔离占位文字干扰，二次识别与兜底涂抹仅在前轮失败后触发。",
    "设备指纹库更新：使用 docs/访客IP数据 - 2026-06-09T015516.276.xlsx 重建并烘焙微信设备库，生成 61 条 Android 微信设备、27 条 iPhone 微信设备，并保留既有 QQ/浏览器设备池。",
    "导入真实访客设备脚本增强：tools/import_realdata_device_config.py 在新 Excel 未覆盖的模式/分组上自动保留现有 DeviceDataDecode/Encode 数据，避免仅含微信样本的导入误清空 QQ 与浏览器设备池。",
    "修复firefox没有使用底层代理的问题：Firefox 代理配置改为直接设置 network.proxy.socks，删除之前的 proxyLaunchServer 中转配置，确保 Firefox 直接使用系统/任务代理。",
    "统一 URL 导航逻辑：删除 BrowserScan 固定域名特判与 visit.*.cn 包装页 ?d= 特殊等待分支，所有 URL 跳转统一走 normalize_target_url + domcontentloaded，避免代理模式下误判普通参数页面导致额外等待。",
    "白屏检测增强：wait_page_ready_for_automation 在 body 可见后继续等待 body 实际内容，最长 15 秒，避免页面仍为空时过早触发验证码/自动化流程。",
    "访问地址输入框实时清洗改为输入友好模式：高级/简易访问地址输入时不再删除英文点号 . 和逗号 ,，只在实际执行/保存清洗时裁剪末尾标点，同时仍保留 None: 前缀与重复粘贴 URL 的自动提取。",
    "视觉 AI 支持云雾中转站 Chat 识图接口：新增 VISION_API_BASE_URL、VISION_API_MODEL、VISION_API_MODE、VISION_API_KEYS 常量，默认使用 https://yunwu.ai/v1 + gpt-5.4 + chat.completions 的 image_url base64 识图格式，同时保留 Responses 兼容模式、多 Key 池和当前任务代理出站；Key、base_url、model、mode 只从 config/configs.py 常量或环境变量读取，不写入 setting.ini。",
    "自动验证码和自动点击 AI 视觉请求支持多 Key 池：setting.ini 可配置 visionApiKeys、visionKeyPoolRpm、visionKeyCooldownSeconds，按分钟计数平均分配请求，429/401/403 自动冷却故障 Key 并切换下一个 Key，同时继续跟随当前任务代理。",
    "自动验证码和自动点击 AI 视觉请求跟随当前任务代理：代理任务中验证码识别、验证码复查和自动点击识别调用 yxai.chat 时使用本次任务代理出站；无代理任务保持直连且不继承系统代理。",
    "自动验证码最大处理次数调整为 5 次：验证码处理固定最多五轮动作，自动点击仍保持最多两轮视觉识别，避免 stale 配置扩大动作次数。",
    "修复 iframe 验证码输入坐标转发：浏览器模式下视觉验证码答案框位于 iframe 内时，将外层截图坐标转换为 iframe 局部坐标再做输入框纠偏和 JS touch/click 派发，解决 vvetah.cn/search.html 验证码识别正确但没有真正聚焦输入框的问题。",
    "取消自动验证码和自动点击截图前滑动到底部：验证码识别和自动点击都保持当前可视区域截图，仅读取滚动状态用于日志，不再执行 touch/mouse 拖拽、JS scrollTo 或 wheel 滚动到底部。",
    "新增设备版本管理工具 main_device_manager.py：使用 PySide6 GUI 加载 DeviceDataDecode.json，支持分别选择/输入微信与 QQ 的 Android/iPhone 目标版本，并在导出时仅替换 UA 中对应版本片段，保留其它设备指纹字段不变。",
    "新增设备管理工具独立打包命令 build_device_manager.ps1 / build_device_manager.sh：生成 kunkun-device-manager，包含明文设备库用于版本管理；主程序打包仍只包含加密 DeviceDataEncode.json。",
    "微信设备库重建：微信模式 Android/iPhone 仅保留 8.0.73、8.0.72、8.0.71 最新版本为主，并按约 10% 保留低版本设备信息；同步更新 js/DeviceDataDecode.json、js/DeviceDataEncode.json 和统计文件。",
    "微信模式落地页兼容修复：补齐 Ruln 微信运行环境注入语法与 Navigator 实例属性覆盖，确保 maxTouchPoints、wx、WeixinJSBridge 等移动微信特征在 Firefox 指纹浏览器中稳定生效。",
    "访问地址自动清洗：输入框、简易模式、任务创建和实际 page.goto 前统一提取第一个 http/https 链接，自动处理 None: 前缀和重复粘贴 URL，避免 c3mdpi.beer 等外层入口因污染字符串无法进入 iframe 落地页。",
    "全局导航改用 domcontentloaded：goto_page_until_stable 和 wait_page_ready_for_automation 不再使用 networkidle（会被 WebSocket/长轮询/SSE 阻塞最长 120s），统一用 domcontentloaded + load + body visible 作为页面就绪条件，所有页面导航速度显著提升。",
    "randrange 空范围保护：selectNumbersWithRatio 当 lowLink=1 且 highLink=1 时 min_num 会超过 max_num 导致 randint 崩溃，加入 min_num > max_num 修正。",
    "客服包装页(visit.*.cn)导航规则：检测带 ?d= 参数的伪装新闻包装页，改用 domcontentloaded 替代 networkidle 避免 iframe WebSocket 长连接阻塞导航超时，并等待 iframe 出现后再继续自动化流程。",
    "微信模式移动端环境补全：anti_debug_bypass_js 和指纹层 exposeWechatRuntime 均新增 window.orientation、ontouchstart、navigator.connection(4g/cellular)、navigator.getBattery 模拟，使 visit.*.cn 等客服系统的服务端+客户端移动端检测均通过。",
    "打包命令统一走 kunkun.spec，并通过安全资源收集 helper 展开 ui/img/js/firefox 文件；打包时保留运行必需的 js/DeviceDataEncode.json，但排除 js/DeviceDataDecode.json 明文设备库，避免原始设备信息进入发行包。",
    "打包运行目录统一：开发环境使用项目根目录，Windows/onefile 使用 exe 所在目录，macOS .app 使用 .app 外层目录；logs、setting.ini、任务数字目录、上粉记录 JSON、任务图片和 screenshots 均写入该运行目录，避免写入 _MEIPASS、Contents/MacOS 或系统 Application Support。",
    "路径日志只在 multiprocessing 主进程打印一次，避免 macOS 打包后子进程重入 main 模块导致 CWD_PATH/PROGRAM_PATH/RESOURCE_PATH/WRITABLE_PATH 无限刷屏。",
    "恢复 img/logo.ico 与 img/logo2.ico 打包图标，并新增可追踪的 PNG/SVG 源资源和 deterministic 生成脚本，避免必需图标资源被当作临时文件丢失。",
    "简易模式比例分配 UI 优化：比例滑条最小宽度提升到 260px，数字输入框压缩到 48-56px，减少比例区占用并提升拖动精度。",
    "简易模式访问与代理区新增“不使用代理”控件，并与高级模式 noProxy 配置同步，勾选后任务直连且不继承系统代理。",
    "简易模式实际运行路径修正：任务设备 UA 按每个计划任务的代理类型分别写入 NetType/WIFI 或 NetType/4G/5G，避免先按全局 proxySelect 一次性选设备导致 50/50 任务仍全部是移动网络 UA。",
    "恢复内置三模式设备配置文件 js/DeviceDataEncode.json，并保留 js/DeviceDataDecode.json 便于核对和重建，避免启动时报未找到设备配置文件。",
    "简易模式比例分配修正：扫码次数、停留区间、设备类型、代理类型和任务间隔均先按总任务数严格计算数量，再随机排列到具体任务，避免 50/50 出现全流量或全普通代理。",
    "任务设备选择修正：单任务场景也按总任务数比例取整，不再对设备类型做逐次随机抽样。",
    "简易模式任务分布增加回归测试，覆盖代理、扫码、停留、间隔和设备数量严格匹配比例。",
    "简易模式任务间隔比例随机算法：新增任务间隔比例滑条和最小/最大任务间隔 N 秒设置，添加任务时按比例随机生成每个任务之间的等待时间。",
    "任务日志报告保存：每个运行 task 在运行目录自动生成一份 `{窗口标识}---YYYY-MM-DD_HH:MM_上粉记录.json`，内容按 docs 示例保存时间戳、窗口标识、访问地址、访问模式、停留时间、点击状态、UA、扫码次数、出口地址、自动验证码和设备信息。",
    "简易模式浅色主题完整适配：简易页面不再固定使用深色渐变和深色输入框，浅色系统主题下切换为浅色卡片、输入框、比例标签和滑条样式。",
    "验证码截图前触摸拖拽释放修正：截图前滚动增加 touch/鼠标双通道上滑，Chromium/CDP touchEnd 和 mouse.up 均放入 finally 保证释放，避免移动页只响应触摸或按下状态残留导致没有滚动。",
    "验证码截图前拟真拖拽到底：验证码识别截图前改用 Playwright mouse.move/down/move/up 多次上滑到底部，之后再读取主页面和同源 iframe scroll trace，避免目标页忽略纯 JS scrollTo。",
    "验证码截图前滑动到底：验证码识别截图前先执行主页面和同源 iframe 滑动到底部，保存滑动 trace 日志后再截图识别，确保多段式问答优先识别当前底部最新问题。",
    "验证码点选正向标签纠偏：保留 AI 返回的 click.points[].label 并传入 DOM 纠偏，单字正向答案采用精确匹配，避免‘能/是’被模糊匹配到‘不能/否’等负向按钮。",
    "验证码门禁正向按钮识别修正：强化 CAPTCHA_RECOGNITION_PROMPT，明确‘能否接受只进入身体，不介入生活’等二选一门禁必须点击‘能/是/接受/可以/同意’正向按钮，禁止点击‘不能/否/拒绝’负向按钮。",
    "微信模式 JSBridge 注入补全：早期 anti-debug 注入与 Ruln 指纹层都补齐 WeixinJSBridge 事件 API、wx.checkJsApi、wx.miniProgram.getEnv/navigateTo/navigateBack/postMessage 和 WeixinJSBridgeReady 事件，只在 MicroMessenger/WeChat 原始 UA 下启用，不修改 UA。",
    "自动点击异步修正：simulateHuman 的异步流程改用 await 兼容 Playwright async API，新增 scroll_to_bottom 循环滚动到页面真实底部后再执行既有主文档/同源 iframe 滚动追踪，避免截图未到最底部。",
    "简易模式空间优化：删除顶部 SIMPLE WORKFLOW 说明容器，减少首屏占用，页面直接显示访问/比例/运行卡片。",
    "简易模式视觉优化：新增深色渐变 Hero 区、卡片化访问/比例/运行配置、圆角输入框、强化主按钮与滑条样式，让简易页面更聚焦、更易读。",
    "简易模式比例交互优化：扫码、停留、设备、代理四组比例改为 0-100 可拖动滑条，右侧实时显示两端比例并自动补足到 1，避免手动输入比例。",
    "界面新增高级/简易模式切换：简易模式保留目标地址、普通代理、流量代理、扫码/停留/设备/代理比例、访问模式、专注模式、窗口标识、执行数量和任务执行总时长；比例组要求相加为 1，并按总时长自动计算任务分布间隔。",
    "自动网络类型修正：勾选自动设置网络类型且使用第二代理时，设备 UA 选择改为 NetType/4G 或 NetType/5G，不再继续按 WIFI UA 分配；手动网络类型关闭时仍保留用户勾选的 WIFI 设置。",
    "自动点击追踪增强：每轮识别前强制用 JS 滚动主文档和同源 iframe 到底部，记录 page/iframe scrollY、maxY、视口高度与截图路径；验证码截图、AI 输入截图、点击前截图、点击后截图按当前任务分别保存到 1/、2/、3/ 等运行目录下的 screenshots 子目录，方便复盘坐标偏差。",
    "自动点击修正：当 AI 视觉坐标位于同源全屏 iframe 内时，将点击事件转发到 iframe document.elementFromPoint 命中的真实元素，解决外层 page.mouse 坐标点击未触发 iframe 内 Vue 按钮的问题；同时完成 live.jgakyyso.living/lzbr 落地页网络/脚本逆向报告。",
    "设备指纹库更新：使用 docs/realData/访客IP数据*.xlsx 的有效、非异常、非模拟真实访客 UA 重建 js/DeviceDataDecode.json 和 js/DeviceDataEncode.json，旧设备库备份为 js/oldDeviceDataDecode.json 与 js/oldDeviceDataEncode.json，并输出 docs/realData/deviceData_stats.json 统计各平台数据量。",
    "浏览器模式设备库清理：从 js/DeviceDataDecode.json 的 modes.browser 中移除包含 MicroMessenger、QQ/MQQBrowser/V1_AND_SQ 标记的微信/QQ UA，并同步加密运行时 js/DeviceDataEncode.json；构建设备配置时也阻止微信/QQ UA 混入 browser 模式。",
    "专注/无头模式修正：打开专注模式时继续使用 Playwright headless=True，未打开时 headless=False；通过页面加载前 JS 注入隐藏 navigator.webdriver、window.chrome 缺失、plugins/languages/permissions 异常、cdc_/__webdriver_ 等自动化变量，并通过 Firefox firefox_user_prefs 保持 UA/平台/WebRTC/WebGL/权限偏好一致。",
    "自动点击规则更新：AI 视觉识别到需要点击的坐标后只单击一次，并循环重新截图识别，直到页面跳转/疑似进入聊天页或 AI 不再要求点击，避免同一坐标三连击触发异常。",
    "设备指纹库更新：使用 exports/cha_fen_export_20260515_201613.ods 的有效、非异常、非模拟访客 UA 重建 js/DeviceDataDecode.json，并同步加密运行时 js/DeviceDataEncode.json，移除旧设备信息。",
    "目标 qmxsportseducation/mryy 落地页逆向：入口动态加载 mryy.pb-st.com/ty.js，再 document.open 写入客服页；登录链路使用 FingerprintJS 4.6.1、PoW powCounter 与 visitor/loginNew。",
    "专注/无头模式修正：anti_debug_bypass_js 不再无条件同时注入微信与 QQ bridge；按完整原始 UA 仅暴露 QQ 或微信运行时，避免 QQ UA 同时出现 WeixinJSBridge/wx 的环境矛盾。",
    "移除注入层 [KunBypass] console.debug 输出，降低页面通过 console 日志/调试副作用识别自动化环境的风险。",
    "Ruln 指纹层补齐 QQ/微信/Chromium JS 运行环境模拟：按完整原始 UA 识别 QQ/微信模式，注入 mqq/QQJSBridge/qbrowser、WeixinJSBridge/wx 与 chrome.runtime/app shell，避免只保留 UA 但 JS 环境缺失。",
    "BrowserScan WebGL 主指纹修正：追踪 WebGL canvas 上下文，toDataURL/toBlob 时用 readPixels 重建 2D 输出并应用稳定扰动；同时保证 Canvas/WebGL 噪声至少一个 RGB 通道非 0，避免 WebGL Hash 仍保持 5eba799c 不变。",
    "BrowserScan 指纹修正：Playwright 请求头 Accept-Language 与 JS languages 对齐；deviceMemory 只使用 Chromium 可见档位 4/8；WebGL readPixels 加强 seed 稳定扰动，并补齐 getSupportedExtensions/getContextAttributes 伪装，避免 WebGL 指纹看起来不变。",
    "修正 CanvasBlocker 风格 DOMRect getter 包装：继承属性不再返回 undefined，并保证 left/right/top/bottom 与 x/y/width/height 一致；Chromium/QQ/微信 UA 下隐藏 Firefox-only 的 buildID/oscpu/moz* 暴露，避免 UA 与 JS 内核特征不一致。",
    "Ruln 指纹层按 CanvasBlocker changedFunctions/changedGetters 重构为统一 registry/intercept 风格，补齐 DOMRect、SVG、TextMetrics、Window、History、StorageManager 与 visualViewport readout 伪装。",
    "Navigator 伪装补齐 CanvasBlocker 覆盖的 appCodeName/appName/buildID/oscpu/product/vendorSub 等只读属性，继续严格保留设备配置原始 userAgent。",
    "Ruln 指纹层吸收 CanvasBlocker@kkapsner.de.xpi 技术：WebGL 改为参数表驱动，并补齐 WEBGL_debug_renderer_info/getExtension/readPixels readout 伪装。",
    "Canvas readout 改为 CanvasBlocker 风格的 clone/fake 输出，补齐 OffscreenCanvas.convertToBlob/toBlob，避免只改 HTMLCanvasElement 路径导致检测页绕过。",
    "Audio 指纹按 CanvasBlocker 思路增加 WeakMap 防重复、缓存、固定 index、极轻 seed 噪声，并覆盖 AudioBuffer/AnalyserNode/BiquadFilterNode/IIRFilterNode 多 API。",
    "BrowserScan 检测页强制使用 Firefox，不再切换 Chromium；继续使用通用移动指纹浏览器伪装链路注入 Ruln 指纹。",
    "QQ/微信/浏览器模式均严格保留设备配置 userAgent，不再新增 originalUserAgent 或按模式/域名改写 UA；环境差异只通过 JS 注入模拟。",
    "浏览器模式代理/无代理路径不再运行时拆分或改写 Android/iPhone userAgent，避免短 UA 触发 IndexError，并保持设备配置原始 UA。",
    "Ruln 指纹层严格使用设备配置中的完整 userAgent；QQ/微信/浏览器模式均不再按域名或落地页规则清理、降级或补写 UA。",
    "运行时设备配置只读取统一三模式 DeviceDataEncode.json，优先使用 exe/程序同目录文件，缺失时回退内置 js/DeviceDataEncode.json。",
    "移除 QQ 模式运行时 CSV/外部目录读取分支，QQ/微信/浏览器三模式统一走加密设备配置。",
    "日志初始化在 PyInstaller --noconsole 环境下跳过缺失的 stderr/stdout 控制台 sink，避免启动崩溃。",
    "任务表格右键菜单改用 tableWidget 作为父对象，移除旧 tab 容器引用。",
    "自动回复配置控件从 Qt Designer 源文件和生成 UI 中彻底移除，不再运行时隐藏占位。",
    "验证码与自动点击控件改为同一行紧凑布局，自动点击比例控件重命名为 simulateClickRate。",
    "移除自动回复运行入口，保留验证码和自动点击两类自动化。",
    "自动点击增加比例控制，执行前先滑动到底部，再由 AI 视觉识别输入框文字和点击坐标。",
    "自动点击识别到 苹果点击/华为点击/小米点击 时跳过点击。",
    "自动点击停留阈值调整为 7 秒以上，自动验证码停留阈值调整为 6 秒以上。",
    "验证码自动填写改用 600-890ms 拟人输入间隔，适配会检测快速输入的新验证码形态。",
    "QQ模式默认继续使用 Firefox 伪装访问，只有勾选外部浏览器时才切换 Chrome/Chromium。（2026-11-24 起：该勾选框文案为「使用 Chrome（默认 Firefox）」；勾选态可持久化到 setting.ini 的 browserEngine，语义不变——未勾选仍是默认 Firefox。）",
    "QQ UA 不再剥离 QQ/V1_AND_SQ 等标记，保持统一设备配置中的原始 UA 注入到 Playwright context。",
    "自动验证码增加独立比例滑块，按比例决定是否处理验证码。",
    "移除任务列表外层执行任务页签，保留 tableWidget 直接展示以释放界面空间。",
]

# 路径/文件名配置
SETTING_FILE_NAME = "setting.ini"
LOG_DIR_NAME = "logs"
TASK_DEFAULT_NAME = "default_task"
TASK_RUNTIME_SCREENSHOT_NAME = "None_1.png"
TASK_NETWORK_LOG_NAME = "networkLog.txt"
ANDROID_DEVICE_DATA_FILE = "AndroidDataEncode.json"
IPHONE_DEVICE_DATA_FILE = "iPhoneDataEncode.json"
DEVICE_CONFIG_DATA_FILE = "DeviceDataDecode.json"
ANTI_DEBUG_JS_RELATIVE_PATH = Path("js") / "anti_debug.js"
AUTOMATION_RULES_DIR_NAME = (
    "automation_rules"  # 热更新自动化规则目录名（位于运行目录下）
)
AUTOMATION_RULES_FILE_NAME = "rules.json"  # 自动化规则文件名
AUTOMATION_RECORDINGS_DIR_NAME = (
    "automation_recordings"  # 录制模式输出目录名（位于运行目录下）
)
AUTOMATION_RECORDING_SCREENSHOT_BEFORE_NAME = (
    "screenshot_before_pause.png"  # pause 前截图
)
AUTOMATION_RECORDING_SCREENSHOT_AFTER_NAME = (
    "screenshot_after_resume.png"  # resume 后截图
)
AUTOMATION_RECORDING_DOM_SNAPSHOT_NAME = "dom_snapshot.json"  # DOM 快照文件名
AUTOMATION_RECORDING_DOM_SUMMARY_NAME = "dom_summary.json"  # DOM 摘要文件名
AUTOMATION_RECORDING_CANDIDATE_RULE_NAME = "candidate_rule.json"  # 候选规则草稿文件名
AUTOMATION_RECORDING_PAGE_URL_NAME = "page_url.txt"
AUTOMATION_RECORDING_TITLE_NAME = "title.txt"
AUTOMATION_RECORDING_NOTES_NAME = "notes.md"
AUTOMATION_RECORDING_ALL_DOM_NAME = "all_dom.html"  # 白屏后完整 DOM（含 iframe）

QQ_XLSX_PATH = Path("/Users/crymang/Works/catFen/realData/qqxlsx")

# Playwright/页面运行配置
PAGE_GOTO_TIMEOUT_MS = 120_000
# 验证码处理最大重试次数
CAPTCHA_MAX_RETRIES = 6
# 白屏检测：截图白色像素占比超过此值视为白屏（0.0~1.0）
WHITE_SCREEN_THRESHOLD = 0.95
CAPTCHA_DWELL_THRESHOLD_SECONDS = 6
SIMULATE_CLICK_DWELL_THRESHOLD_SECONDS = 7
AUTO_REPLY_DWELL_THRESHOLD_SECONDS = 15
DEFAULT_ASYNC_SLEEP_STEP_SECONDS = 0.25
MIN_ASYNC_SLEEP_STEP_SECONDS = 0.05
TEST_MODE_SLEEP_SECONDS = 180
DEFAULT_PROXY_SCHEME = "socks5"

# 浏览器内核驱动：nodriver=Chromium 走 CDP 直连；playwright=全部走 Playwright（回滚通道）
BROWSER_DRIVER = "nodriver"           # 环境变量 SCOPE_BROWSER_DRIVER 优先
BROWSER_DRIVER_ALLOWED = ("nodriver", "playwright")
BROWSER_DRIVER_ENV = "SCOPE_BROWSER_DRIVER"
#: 改名前的旧名：过渡窗口内仍生效（经 config.env_compat 双向补齐）。
BROWSER_DRIVER_ENV_LEGACY = "KUNKUN_BROWSER_DRIVER"
OUTBOUND_IP_QUERY_URL = "https://myip.ipip.net"
OUTBOUND_IP_QUERY_TIMEOUT_SECONDS = 15.0
OUTBOUND_IP_QUERY_USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"
)

# OAuth 登录入口配置（--oauth-launch，供外部程序以子进程调用）
OAUTH_LAUNCH_FLAG = "--oauth-launch"
# 与冻结的跨仓库 CLI 契约保持一致：浏览器 / 微信 / QQ 三选一。
OAUTH_DEVICE_MODES = ("browser", "wechat", "qq")
OAUTH_DEFAULT_DEVICE_MODE = "browser"
# "-" 表示不使用代理；其它值必须是带协议的代理 URL，裸 ip:port 按项目约定补 socks5。
OAUTH_NO_PROXY_SENTINEL = "-"
OAUTH_PROXY_SCHEMES = ("http", "https", "socks5", "socks5h", "socks4")
# stdout 状态行：OAUTH_STATUS:completed / OAUTH_STATUS:failed / OAUTH_STATUS:closed。
OAUTH_STATUS_PREFIX = "OAUTH_STATUS:"
OAUTH_STATUS_COMPLETED = "completed"
OAUTH_STATUS_FAILED = "failed"
OAUTH_STATUS_CLOSED = "closed"
# 整体等待用户手动完成授权的预算（秒）。略早于外部驱动默认 5 分钟回收，留出退出余量。
OAUTH_LAUNCH_TIMEOUT_SECONDS = 270
# 单次浏览器启动超时（凭证获取期允许超时）。
OAUTH_BROWSER_LAUNCH_TIMEOUT_MS = 60_000
# 命中回调后短暂等待，确保本地回调服务先处理完请求再关闭浏览器。
OAUTH_COMPLETED_GRACE_SECONDS = 0.5
# 与既有 KunScan 上下文保持一致的语言请求头。
OAUTH_ACCEPT_LANGUAGE = "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7"

# API 服务入口配置（--api-serve，供外部程序以常驻进程调用；其余配置放 api_service/config.py）
API_SERVE_FLAG = "--api-serve"

# 日志配置
MAX_STORE_ERROR_MESSAGES = 1000
MAX_ERROR_MESSAGES_TO_REPORT = 10
LOG_RETENTION = "30 days"
LOG_ROTATION = "00:00"
SIMPLE_CONSOLE_FORMAT = (
    "<green>{time:YYYY-MM-DD HH:mm:ss.SSS}</green> | "
    "<level>{level: <8}</level> | "
    "<cyan>{function}</cyan> - {message}\n"
)
DETAILED_FILE_FORMAT = (
    "{time:YYYY-MM-DD HH:mm:ss.SSS} | {level: <8} | "
    "{name}:{function}:{line} - {message}\n"
)

# UI/主题配置
DARK_THEME_FILE = "style_dark.qss"
LIGHT_THEME_FILE = "style_light.qss"
FALLBACK_THEME_FILE = "style.qss"

# 自动回复配置
AUTO_REPLY_TONE_PRESETS = {
    "default": {
        "label": "默认",
        "prefix": "",
        "suffix": "",
    },
    "friendly": {
        "label": "亲和",
        "prefix": "您好呀，",
        "suffix": " 有需要可以随时问我。",
    },
    "professional": {
        "label": "专业",
        "prefix": "您好，",
        "suffix": "。如需更多信息，我可以继续为您说明。",
    },
    "concise": {
        "label": "简洁",
        "prefix": "",
        "suffix": "。",
    },
    "warm": {
        "label": "热情",
        "prefix": "您好，很高兴为您解答：",
        "suffix": " 如果方便的话，我们可以继续沟通细节。",
    },
}

AUTO_REPLY_VISUAL_SYSTEM_PROMPT = """你是网页视觉操作识别器。只能根据截图判断，不要假设 DOM、CSS 选择器或固定结构。返回 JSON only，不要 markdown。坐标必须是截图像素坐标。"""

AUTO_REPLY_VISUAL_PROMPT_TEMPLATE = """请查看截图，决定下一步需要的鼠标/键盘动作。

目标：
1. 本模块只做普通自动回复、年龄确认和普通继续按钮点击；验证码由独立验证码模块处理。
   - 如果截图里主要是验证码/图形验证码/数字字母验证码/滑块验证码/点击验证码，必须返回 action=none。
2. 如果页面询问是否满24、年满24、24岁/24周岁，必须点击“是/已满/确认/确定”等正向按钮。
3. 如果页面要求填写年龄/年纪/age，填写年龄：{age}。
4. 如果页面要求“点击”某按钮/区域继续，点击正确的按钮/区域。
5. 如果页面是普通聊天/留言/评论回复界面，找到视觉上最合适的输入框，输入回复内容并提交。

普通回复由程序发送前统一套用语气；你在 reply_text 中只返回规则/默认回复的原始文本，不要加入问候语、语气前缀或后缀。
可用回复规则：
{reply_rules}
默认回复：{default_reply}
程序发送前套用语气后的预览：{toned_default_reply}

页面上下文文字（用于判断应该回复哪一句，不是选择器）：
{page_context}

注意：如果截图里有输入框，而且是已经有文字的输入框/用户问题/占位提示，也要结合这些文字判断是否需要普通回复；不要因为输入框已有内容就返回 none。

返回 JSON 形状：
{{
  "action": "reply | click | input_age | none",
  "confidence": 0.0,
  "reply_text": "需要输入的文字，普通回复或验证码答案或年龄；click/none 可为空",
  "input_point": {{"x": 0, "y": 0}},
  "submit_point": {{"x": 0, "y": 0}},
  "click_points": [{{"x": 0, "y": 0, "label": "说明"}}],
  "reason": "简短说明"
}}

要求：
- 不要返回选择器。
- input_point、submit_point、click_points 必须是截图坐标。
- click 类型按 click_points 顺序点击。
- 普通回复时 action=reply，reply_text 使用上面的规则/默认回复，不要自己乱编。
- 自动回复不处理验证码；识别到验证码时 action=none。
- 年龄输入时 action=input_age，reply_text 填 {age}。
- 页面没有需要处理的验证码、确认、年龄、点击或回复输入区域时 action=none，confidence=0。
"""


CAPTCHA_SYSTEM_PROMPT = """
You are an expert web CAPTCHA and UI gate visual recognition agent. Rely ONLY on screenshot pixels. Do not use DOM, CSS selectors, or assumed HTML structures.
OUTPUT FORMAT: Return raw JSON only. Do not include markdown formatting or explanations.

TEXT CAPTCHA SPECIFIC RULES:
- Standard image CAPTCHAs usually contain 4 or 6 characters.
- If you recognize exactly 3 characters, assume one character was misrecognized due to layout/spacing.
- If the missing character cannot be visually deduced, prepend '0' to the left to ensure a 4-digit output (e.g., if you recognize "788", output "0788").
"""

CAPTCHA_RECOGNITION_PROMPT = """
Analyze this full-page viewport screenshot to identify CAPTCHAs, age gates, or binary confirmation dialogues.

CATEGORIES:
1. "reply": Requires typing text into an input box (e.g., image text captcha, math captcha). The "text" field MUST contain the answer visually shown on the page (the digits, letters, or word displayed in the captcha image or question). NEVER leave "text" empty for a "reply" type — if you can see numbers or characters to type, put them in "text".
2. "click": Requires clicking elements in order. This includes image selection, Yes/No gates, age confirmations, and button-based Q&A.
3. "none": No matching captcha or challenge is visible at all. Do NOT use "none" just because you are uncertain — if you can see any gate, prompt, or interactive element that might be a captcha, classify it as "reply" or "click" with your best guess.

EXPECTED JSON SCHEMA:
{
  "captcha_type": "reply | click | none",
  "confidence": 0.0,
  "reply": {
    "text": "string",
    "input_point": {"x": 0, "y": 0},
    "submit_point": {"x": 0, "y": 0} // null if no submit button
  },
  "click": {
    "points": [{"x": 0, "y": 0, "label": "string"}],
    "submit_point": {"x": 0, "y": 0} // null if no submit button
  },
  "captcha_region": {"x": 0, "y": 0, "width": 0, "height": 0}
}

CRITICAL RULES:
- COORDINATES: Must be absolute screenshot pixel coordinates. Target the visual center of elements. For "reply", "input_point" must be the center of the editable input box itself.
- TEXT/IMAGE CAPTCHA OVERRIDE: If the page shows a visible empty input field with placeholder/label like "数字暗号", "暗号", "验证码", "输入下方暗号", and a small captcha image/code beside it, this is ALWAYS captcha_type "reply". Put the code shown in the small image into reply.text, put the input box center into reply.input_point, and set reply.submit_point to null when no separate submit button is visible. NEVER classify the input box, the placeholder text, or the captcha image itself as a click target.
- CAPTCHA IMAGE ISOLATION PROCEDURE: Before reading reply.text, visually isolate the candidate code image: a small rectangular/boxed/high-contrast/noisy/distorted text area near the input field; ignore background photos, avatars, decorative images, product photos, skin/hair/face regions, ads, placeholder text, instruction text, labels, and surrounding UI chrome. Read only the characters inside the candidate code image, not the input placeholder or surrounding instruction.
- CRITICAL IMAGE CODE READING: For layouts like "输入下方暗号进入专属约爱通道" + left input placeholder "数字暗号" + right/nearby white captcha image, reply.text MUST be the characters inside the nearby/right candidate code image. Never return "数字", "暗号", "数字暗号", "验证码", or any instruction/placeholder word as reply.text. If you cannot read the candidate code image, return captcha_type "reply" with reply.text="" rather than guessing a Chinese placeholder.
- AFFIRMATIVE ACTION OVERRIDE (NON-NEGOTIABLE): For ANY binary gate, confirmation, or multi-step Q&A (e.g., Yes/No, Confirm/Cancel), you MUST ALWAYS click the affirmative/positive option.
  * TARGETS TO CLICK: "能", "是", "接受", "可以", "同意", "确认", "确定", "满/已满", "继续".
  * TARGETS TO IGNORE: "不能", "否", "拒绝", "取消", "不满/未满".
  * Edge Case Handling: For complex questions (e.g., "能否接受只进入身体，不介入生活"), locate and return the coordinate for the affirmative button ("能" or "接受").
- STRICT TYPING: Button-based questions are ALWAYS "click". Do NOT use "reply" for buttons. "reply" is strictly for typing characters into an empty input field.
"""

CAPTCHA_VERIFY_PROMPT = """
Verify if the previous CAPTCHA, age gate, or challenge has been resolved based on the new screenshot.
- If the challenge is GONE, return exactly: {"captcha_type": "none", "confidence": 0.0}
- If a challenge REMAINS or a NEW step appears, return the actionable JSON matching the CAPTCHA_RECOGNITION_PROMPT schema so the solver can handle the next step.
Return raw JSON only. Do not include markdown formatting or text explanations.
"""

# # 验证码配置
# CAPTCHA_SYSTEM_PROMPT = """你是网页验证码视觉识别与坐标定位器，只能根据截图判断，不要使用 DOM、CSS 选择器或固定网页结构。Return JSON only. Do not include markdown. Coordinates must use screenshot pixel coordinates. If no captcha is visible, return captcha_type none with confidence 0.
# 验证码图片识别部分, 图片验证码不存在4位以下的验证码 应该是4位或6位。当出现识别成3位的情况时, 应该优先考虑是4位验证码中的一个字符识别错误,而不是直接判断为4位验证码缺失了一个字符。请根据验证码图片的整体布局、字符间距和常见的验证码设计规律来判断是否可能存在一个未被正确识别的字符, 如果实在识别不出来就用0从左边补足到4位数字。当识别为 788 时, 应该补到 0788 进行返回。
# """
# CAPTCHA_RECOGNITION_PROMPT = """CRITICAL RULE — ALWAYS SELECT POSITIVE/AFFIRMATIVE: For ANY binary gate question (\"能否接受...\", \"是否同意...\", \"请问能否...\", yes/no, confirm/cancel), you MUST click the POSITIVE button (\"能\"/\"是\"/\"接受\"/\"可以\"/\"同意\"/\"确认\"/\"满\"). NEVER click \"不能\"/\"否\"/\"拒绝\"/\"取消\". This is non-negotiable.

# Analyze this full-page viewport screenshot visually. Supported captcha types:
# 1. reply: a visible code/question/answer must be typed into an input box (e.g. math captcha, text captcha code).
# 2. click: the instruction asks the user to click characters, images, shapes, buttons, or regions in order. This includes yes/no confirmation buttons, age gates, and multi-step Q&A where each step has clickable answer buttons (e.g. "是"/"否", "确认"/"取消", "能"/"不能", "接受"/"不接受").
# Return exactly this JSON shape:
# {
#   "captcha_type": "reply | click | none",
#   "confidence": 0.0,
#   "reply": {
#     "text": "string",
#     "input_point": {"x": 0, "y": 0},
#     "submit_point": {"x": 0, "y": 0}
#   },
#   "click": {
#     "points": [{"x": 0, "y": 0, "label": "string"}],
#     "submit_point": {"x": 0, "y": 0}
#   },
#   "captcha_region": {"x": 0, "y": 0, "width": 0, "height": 0}
# }
# Rules:
# - Use only visual recognition from the screenshot; never return selectors.
# - Coordinates must be screenshot pixel coordinates, not CSS selectors or relative percentages.
# - For click captchas, return every click point in the exact required order. If a visible confirm/verify/continue button is required after selecting the points, return it as click.submit_point; otherwise set it to null.
# - For reply captchas, return the answer text plus visual input and submit coordinates. input_point must be the center of the visible editable input box itself, not the label, border, captcha text, page background, or nearby empty area. If no submit button is visible, set submit_point to null.
# - Use captcha_type none if no matching captcha is visible or if confidence is low.
# - IMPORTANT: Chinese binary gate disambiguation is strict. If buttons include a positive/negative pair, click the positive one only: "能" over "不能", "是" over "否", "满/已满" over "不满/未满", "接受/可以/同意/确认/确定/继续" over "不接受/不可以/拒绝/取消". The exact gate "能否接受只进入身体，不介入生活" must return captcha_type "click" with the coordinate of the "能" button in click.points; do not click "不能".
# - IMPORTANT: When the page shows a question with clickable answer buttons (like "是"/"否", yes/no, confirm/cancel, "能"/"不能", "满"/"不满"), always use captcha_type "click" and put the affirmative/positive button ("是", "确认", "yes", "能", "满", "接受", "可以", "同意") coordinates in click.points. Do NOT use captcha_type "reply" for button-based Q&A — reply is only for text input boxes where you must type characters.
# - For multi-step Q&A gates (questions appear one after another), always click the affirmative answer "是".
# """
# CAPTCHA_VERIFY_PROMPT = """Compare whether the captcha challenge, age confirmation, safety verification, or required question-answer gate is still visible after the attempted action. Return JSON only. If everything is gone, return {"captcha_type":"none","confidence":0.0}. If another visible challenge/gate remains, return the same actionable JSON shape as CAPTCHA_RECOGNITION_PROMPT, including click.points or reply fields, so the solver can continue handling it before automatic clicking runs."""


# 自动点击 AI 视觉配置
SIMULATE_CLICK_VISUAL_SYSTEM_PROMPT = """你是网页自动点击视觉识别器。只能根据截图判断，不要使用 DOM、CSS 选择器或固定网页结构。返回 JSON only，不要 markdown。坐标必须是截图像素坐标。"""

SIMULATE_CLICK_VISUAL_PROMPT = """请查看当前网页可视区域截图，识别当前输入框/按钮区域中文字，并决定自动点击坐标。

要求：
1. 优先读取视觉上当前聊天框的列表需要点击的位置具有序号的就是需要点击的目标，返回 text 字段。
    如：‘我猜你想问的：
        1: 这是干嘛的👉点击问我
        2: 有什么样的小姐姐👉点击问我
        3: 平台可靠性👉点击问
        4: 约炮案例 1👉点击问我
        5: 约炮案例 2👉点击问我
        6: 约炮案例 3👉点击问我
        7: 约炮需要收费吗？👉点击问我
        8: 怎么约小姐姐👉点击问我
        9: 怎么下载【获取下载链接】👉 点击问我
        10: 苹果/安卓手机用什么浏览器打开 👉点击问我
        11: 苹果用户下载安装信任教程（请用指南针自带浏览器 safari）1👉 点击问我
        12: 苹果用户安装不了《APP受信安装教程》2👉点击问我
        13: 华为手机不会关纯净模式👉点击问我
        14: 小米手机安装不了怎么办 👉点击问我
        15: 链接打不开 ？👉点我回复
        16: 无法下载安装不了 👉点击问’
2. 如果文字包含“苹果点击”“华为点击”“小米点击”，不要点击含有这三种文字的行，截图是多行的，需要避免含有这种文字的行坐标。
3. 如果页面存在明确可点击的继续、确认、按钮、输入框相关点击目标，返回 action=click 和截图像素坐标。
4. 没有明确可以点击目标时返回 action=none。
5. 如果碰到验证码、安全验证、年龄确认、是否满24岁、是否接受约炮这类问答进行返回点击坐标。
6. 不要返回选择器。

返回 JSON 形状：
{
  "action": "click | none",
  "confidence": 0.0,
  "text": "当前输入框/按钮/提示区可见文字",
  "click_points": [{"x": 0, "y": 0, "label": "说明"}],
  "reason": "简短说明"
}
"""


def resolve_browser_driver(value: str | None = None) -> str:
    """解析浏览器驱动实现（计划书 §5.1）。

    优先级：显式值 > 环境变量 SCOPE_BROWSER_DRIVER > KUNKUN_BROWSER_DRIVER（兼容）
    > BROWSER_DRIVER 常量。
    非法值按「未配置」处理并回退默认，避免一个笔误让 GUI / 引擎启动直接崩溃；
    spec.browser.driver 的非法值由 pydantic 在 TaskSpec 校验阶段拒绝（invalid_spec）。
    """
    for candidate in (
        value,
        os.environ.get(BROWSER_DRIVER_ENV),
        os.environ.get(BROWSER_DRIVER_ENV_LEGACY),
    ):
        text = str(candidate or "").strip().lower()
        if text in BROWSER_DRIVER_ALLOWED:
            return text
    return BROWSER_DRIVER
