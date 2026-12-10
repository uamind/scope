# SCOPE · 巡界 —— 改名契约与验收口径（T1）

> 编号：T1 ｜ 状态：**锁定**（本轮改名的唯一判分依据）｜ 日期：2026-11-26
> 适用：t2（核心标识）· t3（桌面与 Web 外壳）· t4（服务与打包）· t5–t7（质量门）· t8（整体验证）
> 范围：标识、文案、桌面与 Web 外壳、API 与打包、文档一致性、测试回归。
> **不含图标工作**：`img/` 已在上一轮换成「纸白 Paper」，本轮任何人不得再改。

---

## 0 怎么用这份文档

| 你的角色 | 读哪节 |
| --- | --- |
| 实现者（t2/t3/t4） | §2 决策 → §3 映射表 → §4/§5 规格 → §6 冻结项（红线）→ §7 豁免 → §9 自检命令 |
| 质量门（t5/t6/t7） | §10 判分口径 + 对应实现者的 §9 命令（**必须重跑，不许只读 diff**） |
| 整体验证（t8） | §11 命令清单 + §7.4 残留自查脚本 |

**冲突处理**：任务卡负责分工，本文档负责契约。任务卡描述与本文档冲突时，以本文档为准（已在下文逐处标注「任务卡字面被本文档覆盖」的位置，共 3 处：D13、§6.6、§8.2）。

**验收对照（t1 的五条 acceptance → 本文档落点）**

| acceptance | 落点 |
| --- | --- |
| 存在且含完整标识映射表 | §3（26 行全量映射：定值 / 文件:行 / owner / 验收命令编号） |
| setup.py 必须用小写包名常量、不得直接用 APP_NAME | §4.1 硬要求 4 条 + §4.2 参考实现 + §4.3 理由 + §9.1 C3 断言 |
| 三个 KUNKUN_* 兼容读取、旧名仍生效 | §5.1 对照表 + §5.2 实现规格（双向别名 / 新名优先 / 迁移提示文案）+ §5.3 E1–E3 可执行验收 |
| SPEC_DIGEST_GOLDEN 与 API 契约（14 错误码 / 14 字段 / schema）不得变 | §6 F1–F5（逐条给位置与验证命令）+ §11 V2/V3/V4 |
| kunkun 残留 allowlist 并说明每条例外理由 | §7.1 判定标准 + §7.2 目录级 10 条（逐条理由）+ §7.3 文件级 8 条（逐条理由）+ §7.4 自查脚本与基线 37/135 |

---

## 1 三条总则

- **G1 只改标识与文案**：字符串 / 常量 / 名称 / 标题 / 描述。不改逻辑、默认值、数据结构、API 字段、spec 字段、DB schema、依赖版本。
- **G2 生成物只由生成器产出**：`ui/GUI.py`、`ui/GUI_ui.py` 出自 `scripts/generate_qt_ui.py`；`ui_web/tokens.css` 与 `js/style*.qss` 出自 `scripts/build_theme.py`。手改生成物 = 直接判 needs_revision。
- **G3 冻结项先于美观**：与 §6 冲突的改名一律不做，记入 §13 backlog。

---

## 2 决策清单（D1–D13）

| 编号 | 决策 | 理由 |
| --- | --- | --- |
| D1 | 品牌名：展示 `SCOPE`，正文可写 `Scope`，中文 `巡界`，包名 `scope` | 与 `design/branding/scope/README.md` 定稿一致，避免正文里出现全大写长句 |
| D2 | Python 包名 / 项目名 = `scope`；但**模块路径 `libs/kunkun_engine` 本轮不动** | 目录名 = import 路径 = 全仓 100+ 引用点；改名属结构性变更，与「只改标识」冲突，单独排期 |
| D3 | `setup.py` 不得复用大写 `APP_NAME`，改用小写 `PACKAGE_NAME = "scope"` | setuptools 包名规范要求规范化小写；大写常量只承担展示职责，详见 §4 |
| D4 | 三个环境变量（driver / probe / probe timeout）做**双向兼容读取**：新名 `SCOPE_*` 优先，旧名 `KUNKUN_*` 仍生效并打迁移提示；其余 `KUNKUN_API_*`、`KUNKUN_TASK_CHILD`、`KUNKUN_INSTANCE_*` 本轮**不改** | 部署脚本已写死旧名；API 侧变量属部署契约，改名会静默失效，详见 §5 / §6.7 |
| D5 | **不 bump 版本**：`APP_VERSION=2.9.0`、`PYPROJECT_PACKAGE_VERSION=0.6.0`、`[project].version=0.6.0` 原样不动 | `tests/test_version_consistency.py` 把版本三处 + CHANGELOG 首节 + RELEASE_NOTES 同文 + `docs/releases/v0.6.0-*.md` 冻成 6 条断言；bump 会连锁炸 6 条且这些测试不在任何实现任务作用域内 |
| D6 | `pyproject.toml` 的 `[tool.kunkun.release]` **段名冻结**，只改 `[project]` | 唯一读取方是 `tests/test_version_consistency.py`（`data["tool"]["kunkun"]["release"]`），改段名必炸且 tests/ 无人可改 |
| D7 | MCP `serverInfo.name = "kunkun-mcp"` **冻结** | `tests/test_instances_p1_acceptance.py:957/1127` 断言它；该测试在根 tests/，不在任何实现任务作用域 |
| D8 | webhook 出站 UA 改 `SCOPE-API/1 webhook`，并同步 `api_service/tests/test_api_end_to_end_dry_run.py:513` 的断言 | UA 是出站品牌，属「文案」；断言测试在 t4 自己的作用域内，可同批同步。**不得**改签名头、事件名、投递语义 |
| D9 | WebUI 的 localStorage 键 `kunkun.api.token` **冻结** | 改名会让所有已登录会话掉线；键名不可见，零收益 |
| D10 | 生成物一律由生成器重跑（G2）；`ui_web/tokens.css` 与 `js/style*.qss` 的 `KunKun` 头注释本轮**保留** | 生成器 `scripts/build_theme.py` 不在任何实现任务作用域；手改会让 `tests/test_theme_tokens.py` 的 `--check` 复现性断言变红 |
| D11 | **无 owner 区域本轮延后**：`libs/`、`probe_service/`、`scripts/`、`tools/`、`specs/`、`js/`、`.claude/`、`docs/`、`design/` | 三个实现任务的作用域都不含它们；硬塞进去会让质量门判越界。逐条理由见 §7.2 与 §13 |
| D12 | 测试分层：根 `tests/` **只读**（除 t4 的 `tests/test_packaging_datas.py`）；`api_service/tests/` 由 t4 同步 | 根 tests 里的旧名多为**夹具**（虚构 exe 名、UA、验收页 title），改了是无意义 diff；`api_service/tests` 断言的却是真实文案，必须跟实现同批 |
| D13 | **幂等判定 = 连续两次生成的文件哈希一致**，不是 `git diff --exit-code` | 任务卡 t3 的 `git diff --exit-code -- ui/GUI.py ui/GUI_ui.py` 在「刚改了 title」时必然非空，字面执行会误导；要证明的性质是「再生成一次不变」。命令见 §9.2 |

---

## 3 标识映射表（全量，逐条可验收）

| # | 标识 | 定值 | 落点（文件:行） | owner | 验收 |
| --- | --- | --- | --- | --- | --- |
| 1 | `APP_NAME`（展示名） | `"SCOPE"` | `config/configs.py:24` | t2 | §9.1 C1 |
| 2 | `APP_NAME_ZH` | `"巡界"` | `config/configs.py:25` | t2 | §9.1 C1 |
| 3 | `PACKAGE_NAME`（新增，小写） | `"scope"` | `config/configs.py`（紧邻 `APP_NAME`） | t2 | §9.1 C1 |
| 4 | `APP_ALTERNATE_NAME_ZH` | `"然专用"` **不动** | `config/configs.py:26` | t2 | 冻结（见 §6.9） |
| 5 | `[project].name` | `"scope"` | `pyproject.toml:2` | t2 | §9.1 C2 |
| 6 | `[project].description` | `SCOPE 巡界 —— 基于 PySide6 的移动端指纹浏览器任务自动化平台（nodriver/Chromium + Playwright/Firefox 双驱动）。` | `pyproject.toml:4` | t2 | §9.1 C2 |
| 7 | `uv.lock` 自引用包名 | `name = "scope"` | `uv.lock` 内 `[[package]] name = "kunkun"`（约 463 行） | t2 | §9.1 C4 |
| 8 | `setup.py` 包名 | `name=PACKAGE_NAME` | `setup.py:5,15` | t2 | §9.1 C3 |
| 9 | README 首段 / 全文品牌 | `SCOPE 巡界` 三档文案 | `README.md:3`、`:267` | t2 | §9.1 C5 |
| 10 | CHANGELOG 条目 | 追加到既有 `## [Unreleased]` 段内 | `CHANGELOG.md`（第 5 行起的 Unreleased 段） | t2 | §9.1 C6 |
| 11 | 桌面窗口标题 | `SCOPE 巡界` | `ui/GUI.ui:20` → 生成 `ui/GUI.py:1724`、`ui/GUI_ui.py:1724` | t3 | §9.2 C1–C3 |
| 12 | Web 标题 | `SCOPE · Ops 控制台` | `ui_web/index.html:8` | t3 | §9.2 C4 |
| 13 | Web 登录页文案 | `连接到 SCOPE API`；品牌字标 `SCO` + `PE` | `ui_web/index.html:30-31`、顶栏字标 | t3 | §9.2 C5 |
| 14 | Web 路由标题前缀 | `'SCOPE · ' + 页面名` | `ui_web/js/router.js:178,226` | t3 | §9.2 C5 |
| 15 | Web 客户端错误文案 | `连不上 API 服务：确认 SCOPE API 正在运行……` | `ui_web/js/api.js:42` | t3 | §9.2 C5 |
| 16 | Web 文件头注释 | `SCOPE WebUI · ……` | `ui_web/js/*.js`、`ui_web/js/views/*.js`、`ui_web/app.css` | t3 | §9.2 C5 |
| 17 | **API title** | `SCOPE 对外 API` | `api_service/main.py:275` | t4 | §9.3 C1 |
| 18 | API 描述 / 日志前缀 | `SCOPE 对外 API……` | `api_service/main.py:129,251,272`、`api_service/run.py` | t4 | §9.3 C1 |
| 19 | MCP 描述与 CLI 文案 | `SCOPE MCP Server……` | `api_service/mcp_server.py`、`api_service/tools.py`、`api_service/README.md`、`api_service/__init__.py` | t4 | §9.3 C1 |
| 20 | webhook UA | `SCOPE-API/1 webhook` | `api_service/events.py:110` + 其断言 | t4 | §9.3 C4 |
| 21 | **打包产物（主程序）** | `name='scope'` | `kunkun.spec:105`、`build.ps1:14`（`--name scope`） | t4 | §9.3 C2 |
| 22 | **打包产物（设备管理器）** | `scope-device-manager` | `build_device_manager.ps1:14`、`build_device_manager.sh:8`、`tests/test_packaging_datas.py` | t4 | §9.3 C3 |
| 23 | 设备管理器窗口标题 | `SCOPE 设备版本管理` | `main_device_manager.py:121,152`（+ `:117` docstring） | t4（§8.2 追加授权） | §9.3 C5 |
| 24 | 登录入口窗口标题 / 文案 | `SCOPE 登录`、`登录成功，正在启动 SCOPE...` | `main_app_control.py:107,227,273,279,1-4,432,457` | t4 | §9.3 C5 |
| 25 | 统一启动入口 docstring | `SCOPE 统一启动入口……` | `main.py:2` | t4（§8.2 追加授权） | §9.3 C5 |
| 26 | 配置包 docstring | `SCOPE centralized configuration package.` | `config/__init__.py:1`、`config/configs.py:1` | t2 | §9.1 C7 |

**不在这张表里的 = 本轮不改**（例如 token 前缀 `kk_`、报告文件名、DB 路径 `api_data/`、`libs/KunScan.py` 的窗口标题派生逻辑——它读 `APP_NAME_ZH`，随 #2 自动生效，**不需要改 libs/**）。

---

## 4 setup.py 与小写包名常量

### 4.1 规范（硬要求）

1. `APP_NAME` 只用于**展示**（窗口标题、API title、README）。
2. 新增 `PACKAGE_NAME = "scope"`，作为**唯一的打包/安装名**来源。
3. `setup.py` 里 `name=PACKAGE_NAME`，且文件内**不得**再出现 `APP_NAME`。
4. 也不接受「在 setup.py 里临时 `APP_NAME.lower()`」：常量必须显式声明在 `config/configs.py`，否则验收无法一次性定位。

### 4.2 改造后形态（参考实现，可照抄）

```python
# config/configs.py
APP_NAME = "SCOPE"          # 展示名，只用于 UI / API title / 文档
APP_NAME_ZH = "巡界"
PACKAGE_NAME = "scope"      # 安装名 / 打包名：必须小写，供 setup.py 与 pyproject 对齐
```

```python
# setup.py
from config.configs import APP_AUTHOR, APP_VERSION, PACKAGE_NAME

setup(
    name=PACKAGE_NAME,
    version=APP_VERSION,
    author=APP_AUTHOR,
    ext_modules=cythonize([...]),
)
```

### 4.3 为什么不能直接复用 `APP_NAME`

- setuptools / wheel 的分发包名会做 PEP 503 规范化（`SCOPE` → `scope`），元数据里一旦出现大写，`pip show`、`uv.lock`、`[project].name` 三处会出现大小写不一致的「第三个名字」。
- 打包名是**机器标识**，与展示名耦合会让以后改展示名（或做副品牌 `SCOPE Ops`）时顺手改坏安装名。
- 与本仓既有约定一致：`PYPROJECT_PACKAGE_VERSION` 早就把「包」和「App」的版本分开了，包名同理。

---

## 5 环境变量兼容层（D4）

### 5.1 三个变量

| 新名（目标态） | 旧名（必须仍生效） | 现有读点 | 迁移提示 |
| --- | --- | --- | --- |
| `SCOPE_BROWSER_DRIVER` | `KUNKUN_BROWSER_DRIVER` | `config/configs.py:210,475`（`resolve_browser_driver`）、`libs/browser_driver/options.py:52,76`（`default_driver`） | 有 |
| `SCOPE_BROWSER_PROBE` | `KUNKUN_BROWSER_PROBE` | `libs/browser_readiness.py:70,130`（`probe_enabled`） | 有 |
| `SCOPE_BROWSER_PROBE_TIMEOUT` | `KUNKUN_BROWSER_PROBE_TIMEOUT` | `libs/browser_readiness.py:73,135`（`probe_timeout_seconds`） | 有 |

### 5.2 实现规格（t2 负责，全部落在 `config/`，**不动 `libs/`**）

1. 新增 `config/env_compat.py`：

```python
ENV_ALIASES: tuple[tuple[str, str], ...] = (
    ("SCOPE_BROWSER_DRIVER", "KUNKUN_BROWSER_DRIVER"),
    ("SCOPE_BROWSER_PROBE", "KUNKUN_BROWSER_PROBE"),
    ("SCOPE_BROWSER_PROBE_TIMEOUT", "KUNKUN_BROWSER_PROBE_TIMEOUT"),
)

def install_env_aliases(env=None, *, warn=None) -> list[str]:
    # 双向补齐：只设旧名 -> 回填新名并 warn；只设新名 -> 回填旧名（不 warn）
    # 两边都有值 -> 以新名为准，用新名覆盖旧名（保证「新名优先」）
    # 幂等：已经相等就不动，不重复写、不重复告警
```

2. `config/configs.py` 顶部导入并在模块级调用一次：`install_env_aliases()`；同时
   - `BROWSER_DRIVER_ENV = "SCOPE_BROWSER_DRIVER"`（改为目标态）
   - 新增 `BROWSER_DRIVER_ENV_LEGACY = "KUNKUN_BROWSER_DRIVER"`
   - `resolve_browser_driver()` 的 docstring 优先级说明改为：显式值 > `SCOPE_BROWSER_DRIVER` > `KUNKUN_BROWSER_DRIVER`（兼容）> 常量
3. 迁移提示文案（固定，便于 grep 验收）：
   `环境变量 KUNKUN_BROWSER_PROBE 已弃用，请改用 SCOPE_BROWSER_PROBE（本轮旧名仍生效）`
   三条变量各一条，用 `loguru`（`libs/logtools.py` 的 logger）打一次 warning，不刷屏。
4. **为何不用改 libs/**：`libs/` 的读点读的是旧名；兼容层在 `config.configs` 导入时把「新名的值」回填到旧名，旧读点自然读到新值。所有真实入口（`main.py`、`api_service/run.py`、`libs/KunScan.py`）都先 import `config`，顺序有保证。
   已知边界（写进 README/CHANGELOG，不掩盖）：直接 `import libs.browser_readiness` 而不 import `config` 的裸脚本，只认旧名。这类脚本见 §13 backlog。
5. **兼容窗口**：旧名至少保留到下一个 minor 之后；删除旧名属单独任务（需同步 `libs/` 三个读点 + README）。

### 5.3 验收命令（t2 必须逐条跑过，输出贴进 task 报告）

```bash
# E1 旧名生效 + 抬升到新名
.venv/bin/python - <<'PY'
import os
for k in ("SCOPE_BROWSER_DRIVER","KUNKUN_BROWSER_DRIVER"):
    os.environ.pop(k, None)
os.environ["KUNKUN_BROWSER_DRIVER"] = "playwright"
from config import configs
assert configs.resolve_browser_driver() == "playwright", "旧名没生效"
assert os.environ.get("SCOPE_BROWSER_DRIVER") == "playwright", "旧名没有回填到新名"
print("E1 ok")
PY

# E2 新名生效，且 libs 旧读点读到新值
.venv/bin/python - <<'PY'
import os
os.environ.pop("KUNKUN_BROWSER_PROBE", None)
os.environ["SCOPE_BROWSER_PROBE"] = "1"
import config.configs  # 触发兼容层
from libs import browser_readiness as br
assert br.probe_enabled() is True, "旧读点没读到新变量"
assert os.environ["KUNKUN_BROWSER_PROBE"] == "1", "新名没有回填到旧名"
print("E2 ok")
PY

# E3 新名优先于旧名
.venv/bin/python - <<'PY'
import os, importlib
os.environ["KUNKUN_BROWSER_PROBE_TIMEOUT"] = "99"
os.environ["SCOPE_BROWSER_PROBE_TIMEOUT"] = "3"
import config.configs
importlib.reload(config.configs)
from libs import browser_readiness as br
assert br.probe_timeout_seconds() == 3.0, br.probe_timeout_seconds()
print("E3 ok")
PY
```

---

## 6 冻结项（红线，任何人不得改）

| 编号 | 冻结内容 | 位置 | 验证 |
| --- | --- | --- | --- |
| F1 | `SPEC_DIGEST_GOLDEN = "6cb4f72b5eb73c823c116440ac9e1906974f5d9ae2625a8c2e43bf3c3e098126"` 逐字不变，且 golden 用例通过 | `tests/test_engine_spec.py:34,465-467` | `.venv/bin/python -m pytest tests/test_engine_spec.py -q` |
| F2 | **14 个稳定错误码**的名称、顺序、HTTP 状态不变（另有 7 个实例/CDP 扩展码，同样不动） | `libs/kunkun_engine/errors.py:34-71`、`ERR_CODE_HTTP_STATUS` | `.venv/bin/python -m pytest api_service/tests/test_api_contract.py -q` |
| F3 | **结果最小集 14 字段**：`visit_index/status/target_url/landing_url/visited_at/dwell_seconds/scan_count/clicked/captcha_solved/outbound_ip/user_agent/device/proxy/artifacts` | `api_service/routers/tasks.py:1152`（`_serialize_result_row`）、`docs/api/curl-examples.md:57` | `.venv/bin/python -m pytest api_service/tests/test_api_results.py -q` |
| F4 | 数据库 schema：`SCHEMA_VERSION = 2`，10 张表（schema_meta / tasks / task_events / task_results / artifacts / api_tokens / audit_log / instances / instance_clients / instance_actions）DDL 逐字不变 | `api_service/storage.py:43,64-266` | 见 §11 V3 |
| F5 | API 契约：`/api/v1` 前缀、统一信封（`code/message/data/request_id/err_code`）、Bearer + scopes 矩阵、`Idempotency-Key`、keyset 分页字段名、SSE 帧格式、`/api/v1/tools.json` 工具数（18）、OpenAPI 快照 | `api_service/main.py`、`models.py`、`routers/`、`api_service/tests/test_api_contract.py` | `.venv/bin/python -m pytest api_service/tests/test_api_contract.py tests/test_engine_spec.py -q` |
| F6 | 版本：`APP_VERSION=2.9.0`、`PYPROJECT_PACKAGE_VERSION=0.6.0`、`[project].version=0.6.0`、`[tool.kunkun.release].app_version/package_version` 原值；`RELEASE_NOTES[0]` 与 `update_notes[0]` 保持同文 | `config/configs.py`、`pyproject.toml:29-32` | `.venv/bin/python -m pytest tests/test_version_consistency.py -q` |
| F7 | `[tool.kunkun.release]` 段名不变 | `pyproject.toml:29` | 同上 |
| F8 | `libs/kunkun_engine` 目录名/包名不变；`kunkun.spec` **文件名**不变（只改内部 `name=`） | — | `git status --porcelain libs/` 为空 |
| F9 | MCP `serverInfo.name = "kunkun-mcp"`；token 前缀 `kk_`；报告文件名规则；localStorage 键 `kunkun.api.token` | `api_service/mcp_server.py:90`、`ui_web/js/api.js:18` | `.venv/bin/python -m pytest tests/test_instances_p1_acceptance.py -q -k mcp`（或 §11 V4） |
| F10 | `img/` 与 `design/tokens.json` 零改动（图标已换好） | — | `git status --porcelain img/ design/tokens.json` 为空 |

### 6.6 CHANGELOG 写法（覆盖任务卡字面「追加条目」）

- **只在既有 `## [Unreleased]` 段内**追加一个子节，例如
  `### Changed — 品牌改名：KunKun / 万能扫码器 → SCOPE / 巡界`，正文列 5–8 条要点。
- **不得**新增 `## [x.y.z]` 形式的小节，也不得调整既有版本小节顺序——`tests/test_version_consistency.py` 把第一个数字小节当作「最新版本」，新增即炸（F6）。
- 历史条目里的 `KunKun` **逐字保留**（见 §7.3）。

### 6.7 环境变量冻结清单（D4 的边界）

本轮**只**允许新增/改动这 6 个名字（3 新 + 3 旧别名）：
`SCOPE_BROWSER_DRIVER`、`SCOPE_BROWSER_PROBE`、`SCOPE_BROWSER_PROBE_TIMEOUT` 及 3 个 `KUNKUN_BROWSER_*` 旧名。
以下**一律不动**（部署契约，改了线上脚本静默失效）：
`KUNKUN_API_HOST/PORT/DATA_DIR/MAX_CONCURRENCY/RATE_LIMIT/TOKEN_CONCURRENCY/QUEUE_SIZE/ALLOW_REMOTE/ALLOW_PRIVATE_TARGETS/CORS_ORIGINS/MAX_REQUEST_BYTES/DEBUG`、
`KUNKUN_API_MAX_INSTANCES/INSTANCE_*`、`KUNKUN_API_BASE_URL`、`KUNKUN_API_TOKEN`、`KUNKUN_API_TOKEN_FILE`、`KUNKUN_INSTANCE_ALLOW_MULTI_TAB`、`KUNKUN_INSTANCE_CDP_ADMIN_ALLOW`、`KUNKUN_TASK_CHILD`。

### 6.8 文件名与产物名冻结

`kunkun.spec`、`superScan.spec` 的文件名不改；`superScan.spec` 的 `name='superScan'` 也不改（另一款产品，非本次品牌面）。只改**主程序与设备管理器**的产物名（§3 #21/#22）。

### 6.9 其他显式「不动」

`APP_ALTERNATE_NAME_ZH = "然专用"`（模式名，非品牌）、`APP_CONTACT`、`APP_AUTHOR`、`APP_DISPLAY_VERSION` 格式、`setting.ini` 键名、设备库文件名、`runs/` 布局、`screenshots/` 子目录名、`networkLog.txt`。

---

## 7 allowlist（允许保留 kunkun 字样的例外）

### 7.1 判定标准

一条残留只有同时满足下面两点才允许保留：
1. **不在本轮改名面**（用户可见标识 = 桌面标题 / Web 标题 / API title / 打包产物名 / 包名 / README / CHANGELOG），或**改动的破坏性大于收益**（测试夹具、生成物、wire 契约、历史记录）；
2. **有明确 owner 之外的现实约束**：无实现任务拥有该路径，或改动会踩 §6 冻结项。

不满足上述两点的残留 = offender，必须改。

### 7.2 目录级豁免

| 前缀 | 为什么允许 | 下一轮 |
| --- | --- | --- |
| `design/` | 品牌选型材料、旧图标备份 `backup-old-icons/`、预览图与 `proposals.md`。历史素材，不回溯改写（团队目标明确「不含图标工作」） | 不计划 |
| `docs/` | 历史计划书 / 发版报告 / 验收证据 / 逆向报告。**历史记录按原样保留**，改写会让报告与当时的事实不符 | 新文档用新名即可 |
| `libs/` | 库层本轮**无实现任务拥有**；且 `libs/kunkun_engine/` 包名本身冻结（F8）。残留仅为 docstring（`theme_manager.py`、`proto_bypass.py`、`browser_driver/__init__.py`、`kunkun_engine/*`） | 与引擎目录改名同批 |
| `probe_service/` | 独立诊断服务（自带 README / dashboard / 探针 API），不属于主产品桌面·Web·API 三壳；本轮无 owner | 独立任务 |
| `scripts/` | 运维 / 研究 / 生成器脚本。其中 `build_theme.py` 是 QSS 与 `tokens.css` 头注释的**生成源**（D10） | 与生成物同批 |
| `tools/` | 构建辅助（`pyinstaller_datas.py`、`build_device_config.py`）的 docstring，非用户可见 | 顺手 |
| `specs/` | 规范 schema 的 `title` 与历史探针证据 `evidence/probe/*.jsonl`（**证据不可改写**） | 顺手 |
| `js/` | 生成的 `style*.qss`（G2/D10，手改会让 `--check` 变红）+ 离线指纹探针页 `probe/probe.html`（内部调试资产） | 与生成器同批 |
| `.claude/` | AI 技能包，目录名即注册名（`kunkun-api` / `kunkun-cdp`），改名会打断既有引用 | 视需要 |
| `.agent-teams/` | 团队协作状态与任务卡原文（只读诊断区，不得手改） | 自动过期 |

### 7.3 文件级豁免

| 路径 | 为什么允许 |
| --- | --- |
| `CHANGELOG.md` | 历史版本条目必须逐字保留；且 `tests/test_version_consistency.py` 读它做版本一致性断言（§6.6） |
| `THIRD_PARTY_NOTICES.md` | 许可证披露的历史记录，改写会动到合规文本的原始表述 |
| `.gitignore` | 仅命名分组注释（`# --- KunKun 运行/逆向调试产物 ---`），无功能影响；改它只会制造 diff 噪音 |
| `ui_web/tokens.css` | 由 `scripts/build_theme.py` 生成（D10/G2）；手改即破坏 `tests/test_theme_tokens.py` 的逐字节复现断言 |
| `tests/test_runtime_paths.py` | 虚构 exe 名（`KunKun.exe` / `KunKun.app`），只验证路径推导，与品牌无关 |
| `tests/test_driver_nodriver.py` | 夹具 UA（`Mozilla/5.0 (iPhone) KunKun/1.0`）与假 title，与品牌无关 |
| `tests/test_instances_acceptance.py` | 本地验收页 `<title>KunKun 验收页</title>` 与其断言（同一夹具内自洽） |
| `tests/test_instances_p1_acceptance.py` | 同上（P1 验收页）+ 冻结项 F9 的 `serverInfo.name == "kunkun-mcp"` 断言 |

**根 `tests/` 其余文件零 exemption**：只要出现真实品牌文案断言，说明实现漏改（例如 `api_service` 把错误文案改了却没同步 `api_service/tests`），必须回到 §9 修。

### 7.4 残留自查脚本（实现者自检、t8 判分共用）

```bash
.venv/bin/python - <<'PY'
"""扫描 KunKun / 万能扫码器 残留；offender 必须为 0。"""
import pathlib, sys

NEEDLES = ("KunKun", "万能扫码器")
SKIP_DIRS = {".git", ".venv", "__pycache__", ".ruff_cache", ".pytest_cache",
             "screenshots", "logs", "api_data", "node_modules"}
BINARY_SUFFIX = {".pyc", ".png", ".jpg", ".jpeg", ".ico", ".gif", ".webp",
                 ".xlsx", ".ods", ".zip", ".xpi", ".pdf"}

DIR_ALLOW = {
    "design/": "品牌选型与旧图标备份，历史素材（不含图标工作）",
    "docs/": "历史计划/报告/验收证据，不改写历史",
    "libs/": "库层本轮无 owner；kunkun_engine 包名冻结（F8）",
    "probe_service/": "独立诊断服务，不属于三壳，本轮无 owner",
    "scripts/": "运维/研究/生成器脚本；build_theme 是生成头来源（D10）",
    "tools/": "构建辅助 docstring，非用户可见",
    "specs/": "规范 schema title 与历史探针证据（证据不可改写）",
    "js/": "生成的 QSS（G2）与离线探针页",
    ".claude/": "AI 技能注册名，改名会打断引用",
    ".agent-teams/": "团队协作状态，只读",
}
FILE_ALLOW = {
    "CHANGELOG.md": "历史版本条目（并参与版本一致性断言）",
    "THIRD_PARTY_NOTICES.md": "许可证历史记录",
    ".gitignore": "命名分组注释，无功能",
    "ui_web/tokens.css": "生成物，手改会破坏 --check 复现（D10）",
    "tests/test_runtime_paths.py": "虚构 exe 名的路径夹具",
    "tests/test_driver_nodriver.py": "夹具 UA / title",
    "tests/test_instances_acceptance.py": "本地验收页夹具 title",
    "tests/test_instances_p1_acceptance.py": "P1 验收页夹具 + F9 断言",
}

root = pathlib.Path(".").resolve()
offenders, allowed = [], []
for path in sorted(root.rglob("*")):
    if not path.is_file():
        continue
    rel = path.relative_to(root).as_posix()
    if any(part in SKIP_DIRS for part in rel.split("/")[:-1]):
        continue
    if path.suffix in BINARY_SUFFIX:
        continue
    try:
        text = path.read_text(encoding="utf-8")
    except (UnicodeDecodeError, OSError):
        continue
    hits = [(n, line.strip()) for n, line in enumerate(text.splitlines(), 1)
            if any(needle in line for needle in NEEDLES)]
    if not hits:
        continue
    reason = next((why for pre, why in DIR_ALLOW.items() if rel.startswith(pre)), None)
    if reason is None:
        reason = FILE_ALLOW.get(rel)
    if reason is None:
        offenders.append((rel, hits))
    else:
        allowed.append((rel, len(hits), reason))

for rel, hits in offenders:
    print("[OFFENDER] " + rel)
    for n, line in hits[:3]:
        print("    L" + str(n) + ": " + line[:110])
for rel, count, why in allowed:
    print("[allowed] " + rel + " (" + str(count) + ") <- " + why)
print()
print("offender 文件数 = " + str(len(offenders)) + "，allowlist 命中文件数 = " + str(len(allowed)))
sys.exit(1 if offenders else 0)
PY
```

**基线（实现前，2026-11-26 本机实测）**：offender 文件 **37** 个（t2 4 个 / t3 15 个 / t4 18 个，与 §14 附录 A 完全对齐，无未归属文件），allowlist 命中 135 个文件。
实现完成后必须是 **offender 文件数 = 0**；allowlist 命中数只允许减少（说明顺手清了豁免区），不允许新增未登记路径。

---

## 8 分工、写作用域与追加授权

### 8.1 三个实现任务（作用域互不相交，可并行）

| 任务 | 授权写作用域 | 主要改动（附录 A） | 明确禁止 |
| --- | --- | --- | --- |
| **t2** 核心标识 | `config/`（含**新增** `config/env_compat.py`）、`pyproject.toml`、`setup.py`、`uv.lock`、`README.md`、`CHANGELOG.md` | §3 #1–10、#26；§4；§5；§6.6 | `ui/`、`ui_web/`、`api_service/`、`libs/`、`tests/`、`kunkun.spec`、`img/`、`design/tokens.json` |
| **t3** 桌面与 Web 外壳 | `ui/`、`ui_web/`（**`ui_web/tokens.css` 除外**） | §3 #11–16 | `config/`、`api_service/`、`kunkun.spec`、`tests/`、`ui_web/tokens.css`（手改）、`img/` |
| **t4** 服务与打包 | `api_service/`、`kunkun.spec`、`superScan.spec`（只核对）、`build.ps1`、`build_device_manager.ps1`、`build_device_manager.sh`、`main_app_control.py`、`tests/test_packaging_datas.py` | §3 #17–25；§6.8；D8 | `config/`、`ui/`、`ui_web/`、`libs/`、根 `tests/`（除 `test_packaging_datas.py`）、`img/`、F9 的 `SERVER_NAME` |

### 8.2 追加授权（T1 覆盖任务卡字面，t7 不得据此判越界）

任务卡给 t4 的 `inScope` 不含下面两个入口文件，但**没有任何实现任务拥有它们**，而它们属于用户可见的品牌面：

- `main.py` —— 全仓统一启动入口（`GUI` / `--oauth-launch` / `--api-serve`），只改 docstring 里的品牌名；
- `main_device_manager.py` —— 随 `scope-device-manager` 一起发行的设备版本管理工具，窗口标题与标签直接显示品牌（§3 #23）。

**授权边界**：只允许改这两个文件里的**品牌字符串**（docstring / `setWindowTitle` / `QLabel` 文案 / argparse description），不得改任何逻辑、布局、参数。

### 8.3 并行注意

- t3 / t4 的验证请一律用 `.venv/bin/python`，**不要**用 `uv run`：t2 会重写 `uv.lock`，并行 `uv run` 可能触发重新解析并与 t2 的写入竞争。
- t2 改 `configs.APP_NAME` 后，`api_service/routers/meta.py` 的 `/capabilities`、`/version` 会自动输出新名（运行时读取，无需 t4 改代码）；`api_service/tests/test_api_meta.py` 断言的是 `configs.APP_NAME` 本身，也会自动成立。
- t3 必须**先改 `ui/GUI.ui` 再跑生成器**，不能反向。

---

## 9 每个实现任务的验收命令（可直接复制执行）

> 全部在仓库根执行；每条都要在 task 报告里贴「命令 + 结果」。失败即未完成。

### 9.1 t2（核心标识与元数据）

```bash
# C1 三大常量
.venv/bin/python -c "from config.configs import APP_NAME, APP_NAME_ZH, PACKAGE_NAME; assert (APP_NAME, APP_NAME_ZH, PACKAGE_NAME) == ('SCOPE', '巡界', 'scope'), (APP_NAME, APP_NAME_ZH, PACKAGE_NAME); print('C1 ok')"

# C2 pyproject：项目名 + 描述 + 未碰 F6/F7
.venv/bin/python -c "import tomllib; d = tomllib.load(open('pyproject.toml','rb')); p = d['project']; r = d['tool']['kunkun']['release']; assert p['name'] == 'scope', p['name']; assert 'SCOPE' in p['description'], p['description']; assert p['version'] == '0.6.0'; assert r['app_version'] == '2.9.0' and r['package_version'] == '0.6.0'; print('C2 ok')"

# C3 setup.py 只用小写常量
grep -q 'name=PACKAGE_NAME' setup.py && ! grep -q 'APP_NAME' setup.py && echo 'C3 ok'

# C4 uv.lock 与 pyproject 一致
uv lock --check && .venv/bin/python - <<'PY'
import pathlib
s = pathlib.Path('uv.lock').read_text(encoding='utf-8')
assert 'name = "scope"' in s, 'uv.lock 未重锁到 scope'
assert 'name = "kunkun"' not in s, 'uv.lock 仍有旧包名'
print('C4 ok')
PY

# C5 README 首段
.venv/bin/python -c "import pathlib; s = pathlib.Path('README.md').read_text(encoding='utf-8'); head = s[:400]; assert 'SCOPE' in head and '巡界' in head, head[:120]; print('C5 ok')"

# C6 CHANGELOG：有改名条目，且未新增 [x.y.z] 小节
.venv/bin/python - <<'PY'
import pathlib
s = pathlib.Path('CHANGELOG.md').read_text(encoding='utf-8')
heads = [ln for ln in s.splitlines() if ln.startswith('## [') and ln[4].isdigit()]
assert heads and heads[0].startswith('## [2.9.0]'), heads[:2]
assert 'SCOPE' in s.split('## [2.9.0]')[0], 'Unreleased 段缺改名条目'
print('C6 ok')
PY

# C7 编译 + 全量冻结回归（含版本一致性 / golden）
.venv/bin/python -m py_compile config/configs.py config/env_compat.py config/__init__.py setup.py
.venv/bin/python -m pytest tests/test_version_consistency.py tests/test_engine_spec.py tests/test_packaging_datas.py -q
```

**期望**：C1–C6 全打印 ok；pytest 无 failed。**失败含义**：C2 失败多为误 bump 版本 / 改了段名（回 §6.6、F6/F7）；C4 失败说明只改了 pyproject 没重锁（`uv lock` 后重试；离线不可解析时只允许把 `uv.lock` 里自引用那段 `name = "kunkun"` 改成 `"scope"`，其余字节不动，再跑 `uv lock --check`）。

### 9.2 t3（桌面与 Web 外壳）

```bash
# C1 GUI.ui 标题
.venv/bin/python - <<'PY'
import pathlib
s = pathlib.Path('ui/GUI.ui').read_text(encoding='utf-8')
i = s.index('name="windowTitle"')
assert '<string>SCOPE 巡界</string>' in s[i:i + 200], s[i:i + 200]
print('C1 ok')
PY

# C2 生成物已重跑且含新标题（未手改的证据：下一条幂等检查）
# 注意：pyside6-uic 对非 ASCII 做 \uXXXX 转义，故同时接受字面与转义两种形态。
PATH="$PWD/.venv/bin:$PATH" .venv/bin/python scripts/generate_qt_ui.py
.venv/bin/python - <<'PY'
import pathlib
forms = ('SCOPE 巡界', 'SCOPE \\u5de1\\u754c')
for p in ('ui/GUI.py', 'ui/GUI_ui.py'):
    s = pathlib.Path(p).read_text(encoding='utf-8')
    assert any(f in s for f in forms), p
    assert 'KUNKUN' not in s and 'KunKun' not in s, p
print('C2 ok')
PY

# C3 幂等：连续两次生成的哈希必须一致（D13 覆盖任务卡里的 git diff --exit-code）
shasum ui/GUI.py ui/GUI_ui.py > /tmp/scope-gen1.sha
PATH="$PWD/.venv/bin:$PATH" .venv/bin/python scripts/generate_qt_ui.py
shasum ui/GUI.py ui/GUI_ui.py > /tmp/scope-gen2.sha
diff -u /tmp/scope-gen1.sha /tmp/scope-gen2.sha && echo 'C3 ok（生成链幂等）'

# C4 Web 标题
.venv/bin/python -c "import pathlib, re; s = pathlib.Path('ui_web/index.html').read_text(encoding='utf-8'); assert '<title>SCOPE · Ops 控制台</title>' in s, re.search(r'<title>.*?</title>', s).group(0); print('C4 ok')"

# C5 Web 其余品牌面已同步（登录页 / 路由标题 / 错误文案 / 文件头）
grep -q '连接到 SCOPE API' ui_web/index.html
grep -q "'SCOPE · '" ui_web/js/router.js
grep -q 'SCOPE API 正在运行' ui_web/js/api.js
# ui_web/tokens.css 由 design/tokens.json 生成且本轮冻结（§7.4），显式排除后命中必须为 0
! grep -rIn -e 'KunKun' ui_web/*.html ui_web/app.css ui_web/js
echo 'C5 ok'

# C6 外观零回归（令牌与 QSS 生成链不被破坏）
.venv/bin/python -m pytest tests/test_theme_tokens.py tests/test_ui_shell.py tests/test_ui_visual_baseline.py -q
```

**期望**：C1–C6 全 ok。**失败含义**：C3 失败 = 手改了生成物或生成器不幂等（回滚手改，重跑）；C6 失败 = 动了 `ui_web/tokens.css` 或 `design/tokens.json`（重跑 `scripts/build_theme.py` 前先确认未手改）。

### 9.3 t4（服务与打包）

```bash
# C1 API title 与描述
.venv/bin/python -c "import api_service.main as m; assert m.app.title == 'SCOPE 对外 API', m.app.title; assert 'SCOPE' in (m.app.description or ''); print('C1 ok')"

# C2 主程序产物名（AST 解析 spec，不靠裸 grep）
.venv/bin/python - <<'PY'
import ast, pathlib
tree = ast.parse(pathlib.Path("kunkun.spec").read_text(encoding="utf-8"))
names = [kw.value.value for node in ast.walk(tree)
         if isinstance(node, ast.Call) for kw in node.keywords
         if kw.arg == "name" and isinstance(kw.value, ast.Constant)]
assert "scope" in names, names
print("C2 ok:", names)
PY
grep -q -- '--name scope' build.ps1 && echo 'C2b ok'

# C3 设备管理器产物名 + 打包断言同步
grep -q -- '--name scope-device-manager' build_device_manager.ps1
grep -q -- '--name scope-device-manager' build_device_manager.sh
.venv/bin/python -m pytest tests/test_packaging_datas.py -q

# C4 webhook UA 与断言同批（D8）
grep -q 'SCOPE-API/1 webhook' api_service/events.py
grep -q 'SCOPE-API/1 webhook' api_service/tests/test_api_end_to_end_dry_run.py

# C5 入口与工具的品牌文案（含 §8.2 追加授权文件）
grep -q 'SCOPE 设备版本管理' main_device_manager.py
grep -q 'SCOPE 登录' main_app_control.py
grep -q 'SCOPE 统一启动入口' main.py

# C6 服务层回归（契约 + 资源 + MCP + 端到端 dry_run）
.venv/bin/python -m pytest api_service/tests/test_api_contract.py api_service/tests/test_api_meta.py api_service/tests/test_api_results.py api_service/tests/test_api_end_to_end_dry_run.py api_service/tests/test_tools_instances.py api_service/tests/test_mcp_tools.py api_service/tests/test_ui_resources_web.py -q

# C7 冻结项未被顺手改：SERVER_NAME / 工具数 / 错误码
.venv/bin/python -c "from api_service.mcp_server import SERVER_NAME; assert SERVER_NAME == 'kunkun-mcp', SERVER_NAME; print('C7 ok')"
grep -c 'kunkun-mcp' tests/test_instances_p1_acceptance.py   # 期望 2：F9 的两处断言仍在
```

**期望**：C1–C7 全 ok。**失败含义**：C7 失败 = 把 `SERVER_NAME` 改成 `scope-mcp`（F9 冻结，回滚）；C3 失败 = 改了产物名却没同步 `tests/test_packaging_datas.py`（不许删断言，改期望值）。

---

## 10 质量门判分口径（t5 / t6 / t7）

### 10.1 通用（三张门都查）

1. **逐条**核对对应任务的 acceptance：一条一条写「命令 / 输出 / 结论」，不许合并成一句「已核对」。
2. **必须重跑**该任务 §9 的命令（以及任务卡 verify 里的命令）；只读 diff = 无效复核。
3. **越界检查**：`git status --porcelain` 里出现不在 §8.1/§8.2 授权范围的路径 → needs_revision（`img/`、`design/tokens.json` 出现改动 = 直接 reject）。
4. **半改名检查**：同一文件内新旧名混用且无 §7 理由（例如 `ui_web/index.html` 标题改了、登录页还写 `连接到 KunKun API`）→ needs_revision。
5. **禁止踩冻结项**：§6 每条抽验一次（至少 F1/F2/F3/F6）。
6. **不许删断言换绿**：`git diff -- tests/` 里出现删除 `assert` 的改动 → needs_revision。

### 10.2 各门专属

| 门 | 必查 |
| --- | --- |
| **t5（t2）** | `PACKAGE_NAME` 真的存在且为小写（不是 `APP_NAME.lower()` 临时糊）；`uv.lock` 真的重锁过（不是只改 pyproject）；`CHANGELOG` 未新增 `## [x.y.z]`；三个 `SCOPE_*` 新名 + 旧名双向生效（§5.3 E1–E3 必须自己跑） |
| **t6（t3）** | 生成物由生成器产出（幂等 §9.2 C3 亲自跑）；`ui_web/tokens.css` 未被手改（`git diff -- ui_web/tokens.css` 应为空）；Web 五处品牌面全部同步（§9.2 C5） |
| **t7（t4）** | spec `name` 与 build 脚本产物名一致（§9.3 C2/C2b）；`tests/test_packaging_datas.py` 是**改期望值**不是删断言；`SERVER_NAME` 未改（F9）；`superScan.spec` 未被顺手改名（§6.8）；§8.2 两个追加文件只动品牌字符串（逐 hunk 看） |

### 10.3 verdict 规则

- 全部满足 → `verdict=pass`，并把「跑了哪些命令 + 关键输出」写进 `acceptanceResults` / `commandsRun`。
- 任一条不满足 → `verdict=needs_revision` + `findings`（每条含 `id` / `severity` / `problem` / `requiredFix` / 可选 `file`+`line`），并把任务标 `failed`。
- 出现「手改生成物」「删断言」「改 `img/`」「改冻结项」任一 → `severity=blocker`。

---

## 11 整体验证（t8）命令清单

| 编号 | 命令 | 判定 |
| --- | --- | --- |
| V1 | `.venv/bin/python -m pytest tests api_service/tests -q` | 记录既有失败；与本改动相关的失败必须为 0 |
| V2 | `.venv/bin/python -m pytest tests/test_engine_spec.py -q` 且 `grep -n SPEC_DIGEST_GOLDEN tests/test_engine_spec.py` 与 §6.F1 逐字一致 | 必须通过且常量未变 |
| V3 | `.venv/bin/python - <<'PY'` 读 `api_service/storage.py`：`SCHEMA_VERSION == 2`，`CREATE TABLE` 计数 == 10 `PY` | 与改动前一致 |
| V4 | `.venv/bin/python -m pytest api_service/tests/test_api_contract.py tests/test_instances_p1_acceptance.py -q` | 通过（F2/F3/F5/F9） |
| V5 | §7.4 残留脚本 | offender 文件数 = 0 |
| V6 | `.venv/bin/python -c "import config.configs, api_service.main; print('import ok')"` | 无异常 |
| V7 | `git status --porcelain img/ design/tokens.json` | 空（F10） |
| V8 | `git status --porcelain` 与 §8.1/§8.2 授权范围比对 | 无越界文件 |

---

## 12 风险与处置

| 编号 | 风险 | 处置 |
| --- | --- | --- |
| R1 | 有人「顺手」把 `[tool.kunkun.release]` 改成 `[tool.scope.release]`，`tests/test_version_consistency.py` KeyError | D6 冻结；t5 抽验；失败即改回段名 |
| R2 | 有人顺手 bump 版本，连锁炸 6 条版本断言 + 缺发版报告 | D5 冻结；§9.1 C2 已断言三个版本号原值 |
| R3 | 只改 `pyproject` 不改 `uv.lock` | §9.1 C4（`uv lock --check` + 自引用包名断言） |
| R4 | 手改 `ui_web/tokens.css` / `js/style*.qss` 的 `KunKun` 头注释，破坏字节复现 | D10 + t6 必查 `git diff -- ui_web/tokens.css` 为空 |
| R5 | 改 localStorage 键导致所有 Web 会话掉线 | D9 冻结；t6 检查 `ui_web/js/api.js` 的 `TOKEN_STORAGE_KEY` 未变 |
| R6 | 改 `SERVER_NAME` 导致根 `tests/test_instances_p1_acceptance.py` 两处断言红 | D7/F9 冻结；§9.3 C7 断言；注意残留脚本抓不到（`kunkun-mcp` 是小写），必须靠这条命令 |
| R7 | 改设备管理器产物名却漏同步打包断言 | §9.3 C3 |
| R8 | 环境兼容层顺序问题（裸脚本先 import libs） | §5.2 第 4 条已写明边界并写入 README/CHANGELOG；本轮不覆盖裸脚本，列入 §13 |
| R9 | 三个实现并发时 `uv run` 与 t2 的 `uv lock` 竞争 | §8.3：t3/t4 一律 `.venv/bin/python` |
| R10 | 误以为「`libs/KunScan.py` 只读 `APP_NAME_ZH`，改 `.ui` 就够了」，实际 `configureShellNavigation()` 用硬编码 `"KUNKUN"` 覆盖顶栏 `brandLabel`，运行期把生成物里的 SCOPE 写回旧名 | 已由 t9 修复（改用 `APP_NAME` 拼接，离屏实测 select=1/2 两分支）；判据：`libs/KunScan.py` 全文无 `KUNKUN`/`KunKun` 字面。**教训：`.ui` 里的文案不等于运行期最终值，任何 `setText` 覆盖都要单独查** |

---

## 13 第二轮 backlog（本轮明确不做，复核者不得据此判失败）

1. `libs/kunkun_engine` → `libs/scope_engine`（目录 + 全仓 import 重写 + `tests/` 白名单同步）。
2. `libs/` 各模块 docstring 品牌化。
3. `probe_service/`（README / dashboard / 探针 API）品牌化。
4. `scripts/`（`build_theme.py` 生成头、探针与对照脚本）品牌化 → 同批重生成 `js/style*.qss` 与 `ui_web/tokens.css`。
5. `tools/`、`specs/schema` 的 `title`、`js/probe/probe.html`。
6. `KUNKUN_API_*` / `KUNKUN_INSTANCE_*` / `KUNKUN_TASK_CHILD` → `SCOPE_*`（需部署脚本迁移方案 + 兼容层 + 文档）。
7. 旧环境变量 `KUNKUN_BROWSER_*` 下线（必须同步 `libs/browser_driver/options.py:52`、`libs/browser_readiness.py:70,73`）。
8. `[tool.kunkun.release]` → `[tool.scope.release]` + `tests/test_version_consistency.py` 同批。
9. MCP `SERVER_NAME` → `scope-mcp` + `tests/test_instances_p1_acceptance.py` 两处断言 + `api_service/tests`。
10. 发版：bump 版本 → 新增 `## [x.y.z]` 小节 → `RELEASE_NOTES`/`update_notes` 同批 → `docs/releases/v0.7.0-<date>.md`（含 pytest / ruff 记录）。

---

## 14 附录 A：逐文件改动清单（复核者逐文件打勾）

| 文件 | owner | 改什么 |
| --- | --- | --- |
| `config/configs.py` | t2 | 品牌常量（#1/#2/#3）、`BROWSER_DRIVER_ENV` 改新名 + legacy 常量、docstring、接入 `install_env_aliases()` |
| `config/env_compat.py` | t2 | **新增**：`ENV_ALIASES` + `install_env_aliases()` |
| `config/__init__.py` | t2 | docstring |
| `pyproject.toml` | t2 | `[project].name` / `.description`；**其余不动** |
| `setup.py` | t2 | 导入与 `name=` 改 `PACKAGE_NAME` |
| `uv.lock` | t2 | 自引用包名（其余字节不变） |
| `README.md` | t2 | 首段三档文案 + 第 267 行品牌名 + 三条环境变量说明 |
| `CHANGELOG.md` | t2 | `## [Unreleased]` 内追加改名子节；历史条目不动 |
| `ui/GUI.ui` | t3 | `windowTitle` → `SCOPE 巡界` |
| `ui/GUI.py` / `ui/GUI_ui.py` | t3 | 生成器重跑产物 |
| `ui_web/index.html` | t3 | `<title>`、登录页标题与字标、顶栏字标、注释里的品牌名 |
| `ui_web/js/router.js` | t3 | 两处 `document.title` 前缀 + 文件头注释 |
| `ui_web/js/api.js` | t3 | `network_error` 文案 + 文件头注释（**不动 `TOKEN_STORAGE_KEY`**） |
| `ui_web/js/{store,sse}.js`、`ui_web/js/views/*.js` | t3 | 文件头注释 + `instances.js` 假帧文字 |
| `ui_web/app.css` | t3 | 文件头注释（组件样式文件是手写的） |
| `api_service/main.py` | t4 | `title`、`description`、模块 docstring、两处日志文案 |
| `api_service/run.py` | t4 | CLI description / 启动打印 |
| `api_service/mcp_server.py` | t4 | CLI description / 帮助 / 日志（**不动 `SERVER_NAME`**） |
| `api_service/tools.py` | t4 | 工具描述与错误文案 |
| `api_service/events.py` | t4 | **只改** `WEBHOOK_USER_AGENT` 常量 |
| `api_service/__init__.py`、`README.md` | t4 | docstring / 标题段 |
| `api_service/instances/{overlay,cdp_relay,manager}.py`、`api_service/routers/instances.py` | t4 | 注释文案 |
| `api_service/tests/*` | t4 | 同步真实文案断言与夹具（页 title / stub `app_name` / redact 夹具路径） |
| `kunkun.spec` | t4 | `name='scope'`（`icon` 仍为 `img/logo.ico`） |
| `build.ps1` | t4 | `--name scope` |
| `build_device_manager.ps1` / `.sh` | t4 | `--name scope-device-manager` |
| `tests/test_packaging_datas.py` | t4 | 产物名期望值同步（不删断言） |
| `main_app_control.py` | t4 | 窗口标题 / 状态文案 / argparse 文案（`1=巡界`，去掉 `万能扫码器` 字样） |
| `main_device_manager.py` | t4（§8.2） | docstring + 窗口标题 + 标签 |
| `main.py` | t4（§8.2） | docstring 品牌名 |

**未列出 = 本轮不改**。任何未列出的路径出现在 diff 里，质量门按 §10.1 第 3 条处理。
