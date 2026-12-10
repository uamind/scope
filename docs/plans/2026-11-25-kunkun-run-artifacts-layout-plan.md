# KunKun 运行产物目录重构计划书（报告归入专属任务文件夹）

> **计划编号**：PLAN-20261125-ARTIFACTS
> **关联需求（用户原话）**：「是不是可以优化下报告，直接放入到专属的文件夹中 然后文件夹里又有专属 的任务文件夹 出个计划书」
> **基线版本**：App `2.8.1` / Python 包 `0.5.1`（`master`，HEAD `5f17541`）
> **目标版本**：App `2.9.0` / Python 包 `0.6.0`（minor：产物路径是对外可见的布局变更，见 §九）
> **一句话方案**：把「一个任务一个目录」这条**已经存在于 API 链路**的约定铺到 GUI 链路——所有产物统一落到 `<运行期目录>/runs/<任务目录>/`，目录内再放 `上粉记录.json`、`networkLog.txt`、`screenshots/` 与任务图片；同时删掉 GUI 侧全局 `CountNumber` 计数与 `shutil.rmtree` 的老写法。
> **编写时间**：2026-11-25
> **本计划书不含实现**：改动以 T1–T5 拆解（§六）。

---

## 一、背景与目标

### 1.1 触发点

仓库根曾经堆了 **38 个数字目录**（`1/`…`38/`），共 89 个文件、7.01 MB：22 份上粉记录 JSON、35 个 `networkLog.txt`、32 张截图。已在本轮清理，但**生成它们的代码还在**，下次跑还会继续生成。

### 1.2 根因

`libs/KunScan.py:2764-2780`（GUI 任务启动）：

```python
global CountNumber
CountNumber = CountNumber + 1                          # 全局计数器
tPath = os.path.join(FOLDER_PATH, str(CountNumber))    # FOLDER_PATH = 运行期目录
if os.path.exists(tPath):
    if os.path.isdir(tPath):
        shutil.rmtree(tPath)                           # 先删后建
    else:
        os.remove(tPath)
os.makedirs(tPath, exist_ok=True)
```

三个问题：

1. **目录名是裸序号**：`1`、`2`… 无业务含义，用户与下游都无法从名字看出是哪次任务、什么时间、什么模式；
2. **层级不一致**：同一任务的报告与 networkLog 平铺在目录里，截图却在 `screenshots/` 子目录；
3. **`shutil.rmtree` 先删后建**：全局计数器 + 删除已存在路径，多窗口/多实例会互删——API 链路的计划书 §4.3 已把这条列为风险 R6 并重构过（见 §2.1）。

### 1.3 目标

| 编号 | 目标 | 可验证口径 |
|---|---|---|
| G1 | 产物集中到一个专属根目录 | 跑完一轮后运行期根目录只新增 `runs/` 一项；根目录不再出现裸数字目录 |
| G2 | 每任务一个专属文件夹，内部再分类 | 目录内含 `上粉记录.json`、`networkLog.txt`、`screenshots/`、任务图片 |
| G3 | 目录名自解释且唯一 | 名字含任务模式与开始时间；冲突时新建加序号，**不删已有目录** |
| G4 | 不破坏既有读取方 | API `/tasks/{id}/results` 的 artifacts、WebUI 展示、`tests/test_task_report.py` 全绿 |
| G5 | 可迁移 | 提供 `--dry-run` 的迁移脚本，把历史数字目录归档进 `runs/legacy/`（默认不自动执行） |

### 1.4 非目标

- 不改报告 JSON 字段（`tests/test_task_report.py` 冻结的结构不动）。
- 不改 API 的 `<data_dir>/runs/<task_id>/run-<n>/` 布局（它已经是对的，本册以它为基准）。
- 不改截图/追踪的**文件名**规则，只改它们所在的父目录。
- 不动 `logs/`（程序日志与任务产物是两回事）。

---

## 二、现状盘点

### 2.1 三条链路，三套布局

| 链路 | 产物根 | 每任务目录 | 证据 |
|---|---|---|---|
| GUI（PySide6） | `FOLDER_PATH` = 运行期目录（开发=项目根） | `<FOLDER_PATH>/<CountNumber>/` | `libs/KunScan.py:401`、`:2773` |
| 引擎（`kunkun_engine`） | `<运行期目录>/runs` | `run-<n>`（默认带 spec_digest 前缀） | `libs/kunkun_engine/runner.py:167`、`:462` |
| API 服务 | `<data_dir>/runs` | `<task_id>/run-<n>/` | `api_service/runner_worker.py:252-254`、`:262-266` |

**API 链路的 docstring 已把 GUI 老写法点名为风险**：`api_service/runner_worker.py:262-264` 写着「风险 R6：旧实现用全局 CountNumber 计数 + rmtree，多实例会互删」。本册就是把这条结论回灌到 GUI 链路。

### 2.2 产物写入点（要一起改）

| 产物 | 当前落点 | 写入点 |
|---|---|---|
| 上粉记录 JSON | `<tPath>/<tag>---<YYYY-MM-DD_HH-MM>_上粉记录.json` | `libs/task_report.py:29-38` 的 `build_task_report_path`，被 `libs/KunScan.py:2124` 调用 |
| networkLog | `<tPath>/networkLog.txt` | `libs/KunScan.py:1824`、`:1945` |
| 截图 | `<tPath>/screenshots/` | `libs/trace_artifacts.py:12`（`TRACE_SCREENSHOT_DIR_NAME`） |
| 单轮截图 `<tag>_<n>.jpeg` | `<tPath>/` | 引擎 `save_img`（`libs/kunkun_engine/session.py` 的 `trace_dir`） |
| trace / run 元数据 | `<runs>/…` | `libs/kunkun_engine/{runner,context,automation}.py` |

### 2.3 读取方（不能破）

| 读取方 | 依赖 | 风险 |
|---|---|---|
| `tests/test_task_report.py`（3 处引用） | 文件名规则 + 传入的 `report_dir` | 只要 `build_task_report_path` 签名不变，测试可保持绿 |
| `tests/test_kunscan_async_throttle.py` | KunKun 任务启动路径 | 受 `tPath` 计算方式影响 |
| API `/tasks/{id}/results` artifacts | 引擎 run 目录相对路径 | 本册不改 API 布局，理论无影响 |
| WebUI 任务详情 | 展示 artifacts 名字 | 同上 |
| 用户手工找报告 | 运行期根目录 | **本册要改的行为**，需发版说明 |

---

## 三、目标目录结构

### 3.1 布局

```text
<运行期目录>/                      # 开发=项目根；Windows onefile=exe 目录；macOS=.app 外层
└── runs/                          # 唯一的产物根（新增）
    ├── gui-20261125-114502-wechat-3/     # 每任务一个专属文件夹
    │   ├── 上粉记录.json
    │   ├── networkLog.txt
    │   ├── screenshots/
    │   │   ├── click_before_1.jpeg
    │   │   └── click_after_1.jpeg
    │   └── wechat_1.jpeg
    ├── gui-20261125-115130-qq-4/
    └── api-<task_id>/                     # API 链路既有布局保持不变
        └── run-1/
```

### 3.2 目录命名规则（GUI 链路）

`gui-<YYYYMMDD>-<HHMMSS>-<scan_mode>-<序号>`

| 段 | 来源 | 例 |
|---|---|---|
| `gui-` | 固定前缀，与 API 的 `<task_id>` 区分 | `gui-` |
| 日期时间 | 任务开始时刻（精确到秒） | `20261125-114502` |
| `scan_mode` | wechat / browser / qq / soul | `wechat` |
| 序号 | 同名冲突兜底（从 1 起，最多重试 50 次） | `3` |

### 3.3 与既有命名的关系

- 报告文件名**不变**（`<tag>---<YYYY-MM-DD_HH-MM>_上粉记录.json`），仍是 `libs/task_report.py` 的唯一职责；
- `screenshots/` 子目录名**不变**；
- 变的只有「这些文件放在哪个父目录」。

---

## 四、设计决策

| # | 决策 | 选择 | 理由 | 被拒方案 |
|---|---|---|---|---|
| D1 | 产物根 | `<运行期目录>/runs` | 与引擎/API 一致；沿用既有 `RUNNING_PATH` 语义 | 新建 `reports/`（与 `runs` 分叉，两套布局继续漂移）；落 `logs/`（清理策略不同） |
| D2 | 目录名 | `gui-<时间戳>-<mode>-<n>` | 自解释、可排序、不依赖全局计数器 | 纯 `task_id`（GUI 无此 ID）；纯时间戳（同秒并发会撞） |
| D3 | 冲突处理 | 新建加序号，**不删已有目录** | 去掉 `shutil.rmtree` 这条危险路径 | 保留「先删后建」 |
| D4 | 全局 `CountNumber` | 删除，改「窗口内序号 + 时间戳」 | 全局可变状态是并发问题根源 | 保留（多实例仍撞） |
| D5 | 历史数字目录 | 提供脚本，默认 `--dry-run`，归档进 `runs/legacy/`，**不自动执行** | 那是真实运行记录，不能替用户决定删除 | 启动时自动搬迁 |
| D6 | `.gitignore` | 保留 `/[0-9]*/` 兜底 + 新增 `/runs/` | 老目录可能残留，双保险 | 只加 `/runs/` |

---

## 五、迁移

1. **不自动迁移**：升级后新任务直接写 `runs/`，历史数字目录原地不动（已被 gitignore）。
2. `scripts/migrate_run_dirs.py`：

```bash
uv run python scripts/migrate_run_dirs.py --dry-run   # 打印将搬迁的目录与文件数
uv run python scripts/migrate_run_dirs.py             # 搬迁到 runs/legacy/<原名>/
```

3. 规则：只处理「名字纯数字且位于运行期根目录」的目录；目标已存在则加后缀；**不删除任何文件**。
4. 迁移前后打印清单（目录数、文件数、总字节），与 README「数据与日志」一节对齐。

---

## 六、实施任务拆解

| Task | 内容 | 改动点 | 依赖 | 成本 | 验收 |
|---|---|---|---|---|---|
| **T1** | 目录构造收成单一函数 | 新增 `libs/run_paths.py`：`runs_root()`、`new_gui_task_dir(scan_mode, started_at, index)`（含冲突加序号）、常量 | — | 0.5d | 单测覆盖唯一性、冲突 +1、非法 mode 兜底 |
| **T2** | GUI 写入点切到新目录 | `libs/KunScan.py:2764-2780` 用 `new_gui_task_dir` 替换全局计数 + rmtree；`:1824`/`:1945` 的 networkLog 与 `:2124` 的报告目录跟随 `tPath` | T1 | 0.5d | 跑一次任务 → 产物落 `runs/gui-…/`，根目录无新数字目录 |
| **T3** | 引擎默认根对齐 | `libs/kunkun_engine/runner.py` 默认 `run_root` 确认指向 `runs_root()`，避免 `runs/runs` 嵌套 | T1 | 0.25d | 引擎任务目录无重复前缀 |
| **T4** | 迁移脚本 + .gitignore | 新增 `scripts/migrate_run_dirs.py`；`.gitignore` 加 `/runs/` | T1 | 0.25d | `--dry-run` 出清单；真跑后 `git status` 干净 |
| **T5** | 文档与发版 | README「数据与日志」、`config/configs.py` 注记、CHANGELOG、发版报告（含 breaking 提示与迁移命令） | T2、T4 | 0.5d | 文档与实现一致；报告写明「升级后报告去哪找」 |

合计 **2.0 人日**。顺序：T1 →（T2 ∥ T3 ∥ T4）→ T5。

---

## 七、测试与验收

**回归基线**：当前 `uv run pytest -q` = **1413 passed / 0 failed**；改完必须 `failed==0`，`collected ≥ 1413 + 新增`。

```bash
uv run pytest -q                                        # 全量
uv run pytest tests/test_task_report.py -q              # 报告文件名规则不动
uv run pytest tests/test_kunscan_async_throttle.py -q   # GUI 启动路径
uv run python scripts/migrate_run_dirs.py --dry-run     # 迁移清单（不落盘）
cmp ui/GUI_ui.py ui/GUI.py                              # 本轮不动 UI，仍须相同
uvx ruff check libs api_service tests                   # 相对 HEAD 只减不增
```

**新增用例（T1 交付）**

| 用例 | 断言 |
|---|---|
| `test_runs_root_is_single_source` | GUI 与引擎解析到同一个 `runs/` |
| `test_task_dir_name_has_mode_and_timestamp` | 名字含 `gui-`、`YYYYMMDD-HHMMSS`、scan_mode |
| `test_task_dir_conflict_appends_index` | 预建同名目录 → 新目录序号 +1，**旧目录内容不丢** |
| `test_no_rmtree_on_existing_dir` | 源码级断言：`changeAndStart` 不再出现 `shutil.rmtree` |
| `test_migrate_script_dry_run_does_not_move` | `--dry-run` 前后目录与文件数不变 |

**破坏性验证（≥2 条）**：① 把 `new_gui_task_dir` 退回裸序号 → 名字断言必红；② 冲突处理退回「删了再建」→ 旧目录内容丢失用例必红。

---

## 八、风险与规避

| 风险 | 影响 | 规避 |
|---|---|---|
| 用户/下游按旧路径找报告 | 升级后找不到 | 发版说明写清新路径 + 提供迁移脚本；任务完成提示打印产物目录 |
| `runs/` 无限增长 | 磁盘占用 | 本轮不做自动清理，README 给「按目录年龄清理」一条命令 |
| 与 API artifacts 混用 | 跨链路覆盖 | 两套根同在 `runs/` 下但前缀不同（`gui-…` vs `<task_id>`），互不覆盖 |
| Windows 路径长度 | 260 上限 | 目录名 ≤ ~40 字符；总深度 ≤ 4 |
| 打包后可写性 | macOS .app 外层 | 沿用 `RUNNING_PATH` 既有语义（`config/configs.py:94` 已记录） |

**回滚**：T1–T4 各自独立提交，可单独 revert；revoke T2 即回到数字目录（gitignore 仍覆盖）。

---

## 九、发版衔接

- **版本**：App `2.8.1 → 2.9.0`、Python 包 `0.5.1 → 0.6.0`（minor：用户可见的布局变更）。
- **CHANGELOG 首句口径**：`运行产物统一到 runs/：GUI 任务从「运行目录下的裸数字目录」改为「runs/gui-<时间戳>-<模式>-<序号>/」，报告、networkLog、截图同目录归档；API 链路布局不变。`
- **发版说明必须含三条**：① 新路径与示例树；② 迁移命令（`--dry-run` 先行）；③ 旧数字目录不会自动删除。
- **需同步**：`config/configs.py`（三元组 + `RELEASE_NOTES[0]`）、`pyproject.toml`、`uv.lock`、`CHANGELOG.md`、`docs/releases/v0.6.0-<日期>.md`、`README.md`「数据与日志」。
- `uv run pytest tests/test_version_consistency.py -q` 必须绿。

---

## 十、执行前确认项（含默认方案）

| # | 待确认 | 默认方案 |
|---|---|---|
| 1 | 产物根名字 | `runs/`（与 API 一致） |
| 2 | 目录名是否含窗口号 | **不含**；时间戳 + 模式 + 冲突序号，窗口号属内部实现 |
| 3 | 历史数字目录处置 | 不自动迁移；`--dry-run` 优先的脚本 |
| 4 | 是否加「一键打开产物目录」 | **不做**（GUI 改动另立项），完成提示里打印路径 |
| 5 | `runs/` 是否进包分发 | 不进，运行期生成 |
| 6 | 版本节奏 | 2.9.0 / 0.6.0（minor） |
