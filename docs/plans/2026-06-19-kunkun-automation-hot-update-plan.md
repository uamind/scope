# KunKun 自动化热更新与验证码录制方案实施计划书

> For Hermes: Use subagent-driven-development skill to implement this plan task-by-task.

目标：为 KunKun 增加“AI 多点验证码序列点击 + 外置热更新自动化规则 + 白屏后特征识别分流 + 接码平台伪代码接入 + 测试访问录制模式”完整能力，并保证未命中规则时继续回退到现有 AI 视觉验证码流程。

架构：在现有 `libs/KunScan.py -> wait_page_ready_for_automation() -> runPageAutomationAfterReady()` 主流程中插入“页面就绪后特征识别阶段”，基于 domain + DOM 特征命中外置 JSON 规则；命中后执行独立自动化 handler，未命中则继续走现有 `libs/simulateHuman.py` / `libs/captcha_solver.py` 视觉流程。录制模式复用现有“测试访问”入口，在白屏结束后 `await page.pause()`，并将当前域名、URL、DOM 特征、截图、候选规则草稿保存到域名单独目录。

技术栈：PySide6, Playwright async API, 现有视觉验证码模块, 外置 JSON 配置, pathlib/json/dataclass, pytest + Playwright fixture。

---

## 一、当前代码基线与切入点

已确认的现有关键位置：

1. 页面导航与白屏检测
   - `libs/KunScan.py:442-507`
   - `goto_page_until_stable()` 负责 `domcontentloaded`
   - `wait_page_ready_for_automation()` 负责 `load/body visible/白屏检测`

2. 页面自动化主入口
   - `libs/KunScan.py:1768-1873`
   - `runPageAutomationAfterReady()` 当前顺序是：
     - 白屏完成
     - 验证码自动处理
     - 自动点击
     - 自动回复已移除

3. 现有验证码能力
   - `libs/captcha_solver.py`
   - `CaptchaRecognition` 已包含：
     - `captcha_type`
     - `reply_text`
     - `input_point`
     - `submit_point`
     - `click_points`
     - `click_labels`
   - 说明现有模型返回结构已接近支持“多点点击”，但尚未形成“按题目序列排序”的专门能力层。

4. 现有自动点击/视觉动作能力
   - `libs/simulateHuman.py`
   - 已有截图、识别、坐标点击、trace 落盘能力，可复用到自动化 handler 执行与录制。

5. 测试访问入口
   - `libs/KunScan.py:1676-1767`
   - `testUrl()` 目前会起一个线程进入 `openBrowserAsync()` / `noProxyOpenBrowserAsync()`
   - 这是新增“录制模式”的最佳入口。

6. 现有测试基础
   - `tests/test_captcha_solver.py`
   - `tests/test_visual_html_workflows.py`
   - 可扩展为规则识别、录制输出、序列点击排序、fallback 回归测试。

---

## 二、目标功能拆解

### 需求 1：AI 验证码点击序列

目标：
- click 类型验证码支持多个点击点；
- 识别结果必须是多个点；
- 根据题目要求做序号排序；
- 执行时严格按顺序点击；
- 保留未命中/不确定时的安全回退。

设计：
- 保持 `captcha_type="click"`。
- 扩展返回结构，新增“ordered click actions”语义，而不是只保存一组无序点。
- 建议兼容两种结构：
  1. 旧结构：`click.points=[{x,y,label}]`
  2. 新结构：`click.points=[{x,y,label,order}]`
- 若 AI 未显式给 order，则通过题面顺序 + label 匹配补排序。
- 执行动作时按 `order asc` 点击，不再按数组原始顺序盲点。

建议新增字段：
- `click_instruction: str` 题面摘要
- `click_orders: list[int]`
- `click_points[].order: int | None`

建议新增文件：
- `libs/automation_models.py`
- `libs/captcha_ordering.py`

建议修改文件：
- `libs/captcha_solver.py`
- `tests/test_captcha_solver.py`
- `tests/test_visual_html_workflows.py`

验收标准：
- AI 返回 3 个点时，程序按 order 1→2→3 点击。
- 如果只返回点但未返回顺序，程序能从题面“依次点击 A/B/C”中补全顺序。
- 如果顺序无法确认，必须记录日志并回退为传统视觉流程，不做危险乱点。

---

### 需求 2：外置热更新自动化支持

目标：
- 自动化规则不写死在 Python 代码；
- 支持外置 JSON 配置热更新；
- 特征至少支持：
  1. domain
  2. DOM 特征
- 命中后调用对应 module/function。

建议外置规则文件：
- `runtime/automation_rules/rules.json` 或运行目录下 `automation_rules/rules.json`
- 运行目录建议通过 `RUNNING_PATH` 解析，满足“外置热更新”要求。

建议规则格式 v1：

```json
[
  {
    "name": "某知名电商套壳站",
    "enabled": true,
    "priority": 100,
    "domain_patterns": [".*example\\.com", ".*shop.*"],
    "dom_signatures": [
      "div.custom-header-v3-logo",
      "input[name='special_csrf_token']"
    ],
    "module": "handlers.ecommerce_handler",
    "function": "process",
    "metadata": {
      "description": "命中后执行站点专用自动化"
    }
  },
  {
    "name": "通用验证码拦截页",
    "enabled": true,
    "priority": 50,
    "domain_patterns": [".*"],
    "dom_signatures": [
      "#cf-cloudflare-status",
      "iframe[title*='recaptcha']"
    ],
    "module": "handlers.captcha_handler",
    "function": "bypass"
  }
]
```

说明：
- 用户原始需求里的 `url_pattern` 可保留兼容，但主匹配维度建议升级为 `domain_patterns`。
- 规则应支持优先级，避免多个规则同时命中时顺序不可控。
- 应支持 `enabled` 开关，满足热更新停用。

建议新增文件：
- `libs/automation_rule_loader.py`
- `libs/automation_rule_matcher.py`
- `libs/automation_dispatcher.py`
- `handlers/__init__.py`
- `handlers/captcha_handler.py`
- `handlers/ecommerce_handler.py`
- `tests/test_automation_rule_loader.py`
- `tests/test_automation_rule_matcher.py`

建议在 `config/configs.py` 新增常量：
- `AUTOMATION_RULES_RELATIVE_DIR`
- `AUTOMATION_RULES_FILE_NAME`
- `AUTOMATION_RECORDINGS_DIR_NAME`
- `AUTOMATION_RULE_MATCH_TIMEOUT_MS`

验收标准：
- 无需改 Python 代码，替换 JSON 后下次访问即按新规则命中。
- 多规则命中时按 priority 决定唯一执行规则。
- JSON 非法时记录错误并自动回退 AI 流程，不能影响正常访问。

---

### 需求 3：白屏识别完成后进行特征识别

目标：
- 白屏完成后，先做自动化规则识别；
- 命中规则，走自动化工作流处理验证码/拦截页；
- 未命中，走传统 AI 验证码处理。

建议新流程：

1. `goto_page_until_stable()`
2. `wait_page_ready_for_automation()`
3. `collect_page_signature(page)`
4. `match_automation_rule(signature)`
5. if matched:
   - `dispatch_automation_handler(page, rule, context)`
   - handler 返回：
     - `handled=True/False`
     - `need_ai_fallback=True/False`
6. if not matched or need fallback:
   - `async_simulate_human_touch_interaction(page, captchaConfig)`
7. 后续自动点击逻辑继续执行，或根据 handler 结果跳过。

建议新增统一返回模型：
- `AutomationDecision`
- `AutomationHandlerResult`

建议 `collect_page_signature()` 采集信息：
- `page.url`
- `hostname`
- `document.title`
- 命中的 DOM selectors 列表
- top visible text 摘要
- iframe 关键特征

建议修改文件：
- `libs/KunScan.py`
- `libs/automation_rule_matcher.py`
- `libs/automation_dispatcher.py`
- `tests/test_kunscan_automation_routing.py`

验收标准：
- 白屏后一定先做规则匹配。
- 规则 handler 明确表示“未处理成功”时，仍能继续走传统 AI。
- 整个流程日志可追踪：白屏结束 -> 特征采集 -> 命中规则/未命中 -> handler 执行 -> fallback。

---

### 需求 4：接码平台接入（先伪代码实现）

目标：
- 只先搭好接口层和调用协议；
- 不接入真实平台逻辑细节；
- 让自动化 handler 在“需要短信验证码/邮箱验证码/二次码”时可统一调用。

建议范围：
- 本阶段只做：
  - 接口定义
  - 假实现 / stub
  - 结果模型
  - 日志与 trace
  - 坐标回填接口
- 不做：
  - 真正平台登录
  - 余额管理
  - 风控策略
  - 平台特定协议深度开发

建议新增文件：
- `libs/sms_provider.py`
- `libs/sms_models.py`
- `handlers/sms_required_handler.py`
- `tests/test_sms_provider_stub.py`

建议接口：

```python
class SmsCodeRequest:
    project: str
    domain: str
    phone_hint: str
    scene: str
    timeout_seconds: int

class SmsCodeResult:
    success: bool
    phone_number: str
    code: str
    message: str
    provider_order_id: str

class SmsProvider:
    async def request_number(self, request: SmsCodeRequest) -> str: ...
    async def wait_code(self, order_id: str, timeout_seconds: int) -> SmsCodeResult: ...
    async def release_number(self, order_id: str) -> None: ...
```

自动化 handler 需要补充的坐标/动作接口：
- `phone_input_point`
- `send_code_button_point`
- `sms_code_input_point`
- `confirm_button_point`

伪代码流程：

```python
if rule_requires_sms:
    order_id = await sms_provider.request_number(request)
    fill phone input
    click send-code button
    result = await sms_provider.wait_code(order_id, timeout)
    if result.success:
        fill sms code
        click confirm
    else:
        return AutomationHandlerResult(handled=False, need_ai_fallback=False, error="sms_timeout")
```

验收标准：
- 能在 handler 中完整串起“申请号码 -> 等码 -> 填码 -> 提交”的伪代码骨架。
- 未配置平台时，不崩溃，只返回 `not_configured`。
- 为后续真实平台接入保留稳定接口。

---

### 需求 5：测试访问按钮加入录制功能

目标：
- 基于现有“测试访问”工作流增加“录制模式”；
- 白屏检测完成后执行 `await page.pause()`；
- 用户在 Playwright Inspector 中手工操作；
- 程序自动采集该 domain 的 DOM 信息、URL、截图、候选规则草稿；
- 每个 domain 独立一个文件夹。

建议目录结构：

```text
{RUNNING_PATH}/automation_recordings/
  example.com/
    2026-06-19_14-30-05/
      page_url.txt
      title.txt
      dom_snapshot.json
      dom_summary.json
      screenshot_before_pause.png
      screenshot_after_resume.png
      candidate_rule.json
      notes.md
```

建议录制开关来源：
- UI 新增复选框：`recordAutomationCheckBox`
- 或在“测试访问”按钮旁新增“录制规则”按钮
- 首版建议：复用原按钮，新增复选框控制是否进入录制模式。

建议录制内容：
- domain
- full url
- title
- body text 前 N 字
- 当前 iframe 列表
- 常见输入框、按钮、验证码相关节点的 selector 候选
- 用户手工点击/输入的候选元素信息（首版可先只记录 pause 前 DOM，不强依赖完整回放）

建议候选规则草稿：
- 自动从录制结果生成一份可编辑 JSON 模板，便于用户直接复制进规则文件。

建议新增文件：
- `libs/automation_recorder.py`
- `tests/test_automation_recorder.py`

建议修改文件：
- `libs/KunScan.py`
- `ui/GUI.ui`
- `ui/GUI.py`
- `ui/GUI_ui.py`

注意：
- UI 源必须改 `ui/GUI.ui`，然后执行：
  - `uv run python scripts/generate_qt_ui.py`
- 不要只改生成文件。

验收标准：
- 勾选录制模式后，测试访问流程在白屏结束后进入 `page.pause()`。
- 恢复后自动保存录制目录与候选规则 JSON。
- 相同 domain 多次录制可生成多个时间戳子目录。

---

## 三、建议新增模块设计

### 1. 规则模型层

建议文件：`libs/automation_models.py`

包含：
- `AutomationRule`
- `PageSignature`
- `AutomationDecision`
- `AutomationHandlerContext`
- `AutomationHandlerResult`
- `RecordedDomainArtifact`

### 2. 规则加载层

建议文件：`libs/automation_rule_loader.py`

职责：
- 从 `RUNNING_PATH/automation_rules/rules.json` 加载
- 不存在时自动创建示例文件
- JSON schema 级别校验
- 非法规则过滤并打日志

### 3. 规则匹配层

建议文件：`libs/automation_rule_matcher.py`

职责：
- 提取 hostname
- 匹配 `domain_patterns`
- 遍历 `dom_signatures` 做 selector 存在性判断
- 计算命中分数
- 返回最佳规则

建议匹配策略：
- domain 命中：基础分 60
- 每个 DOM signature 命中：+10
- 按 priority 再做最终排序

### 4. 调度层

建议文件：`libs/automation_dispatcher.py`

职责：
- 动态 import `module`
- 校验 `function`
- 构造统一 context
- 执行 handler
- 统一异常处理与 fallback 决策

### 5. 录制层

建议文件：`libs/automation_recorder.py`

职责：
- 构造 domain 目录
- 保存截图
- 保存 DOM 摘要
- 生成候选规则草稿
- 保存 notes/template

### 6. handlers 层

建议目录：`handlers/`

初始建议文件：
- `handlers/captcha_handler.py`
- `handlers/ecommerce_handler.py`
- `handlers/sms_required_handler.py`
- `handlers/generic_pause_handler.py`

原则：
- handler 只处理站点逻辑；
- 通用规则加载/匹配/派发不放到 handler 内。

---

## 四、实施任务拆解

### Task 1: 定义规则与自动化数据模型

目标：统一规则、页面签名、handler 返回值的数据结构。

文件：
- Create: `libs/automation_models.py`
- Test: `tests/test_automation_models.py`

步骤：
1. 定义 dataclass：`AutomationRule`
2. 定义 dataclass：`PageSignature`
3. 定义 dataclass：`AutomationHandlerContext`
4. 定义 dataclass：`AutomationHandlerResult`
5. 增加序列点击结构模型
6. 编写模型构造与默认值测试

验证：
- `uv run pytest tests/test_automation_models.py -v`

提交建议：
- `git commit -m "feat: add automation rule data models"`

---

### Task 2: 实现外置 JSON 规则加载器

目标：从运行目录读取热更新规则，并提供兜底示例文件。

文件：
- Create: `libs/automation_rule_loader.py`
- Modify: `config/configs.py`
- Test: `tests/test_automation_rule_loader.py`

步骤：
1. 在 `config/configs.py` 增加规则目录/文件常量
2. 实现规则文件路径解析
3. 实现示例规则文件自动创建
4. 实现 JSON 加载与校验
5. 对非法条目记录 warning 并跳过

验证：
- `uv run pytest tests/test_automation_rule_loader.py -v`

提交建议：
- `git commit -m "feat: add external automation rule loader"`

---

### Task 3: 实现页面签名采集与规则匹配器

目标：白屏后采集 domain + DOM 特征，并选出最佳规则。

文件：
- Create: `libs/automation_rule_matcher.py`
- Test: `tests/test_automation_rule_matcher.py`

步骤：
1. 实现 `collect_page_signature(page)`
2. 实现 hostname 提取
3. 实现 selector 命中采集
4. 实现优先级 + 分数匹配
5. 增加“无规则命中”测试
6. 增加“多规则竞争”测试

验证：
- `uv run pytest tests/test_automation_rule_matcher.py -v`

提交建议：
- `git commit -m "feat: add automation rule matcher"`

---

### Task 4: 实现 handler 调度器与 handlers 骨架

目标：命中规则后可以动态执行 `module/function`。

文件：
- Create: `libs/automation_dispatcher.py`
- Create: `handlers/__init__.py`
- Create: `handlers/captcha_handler.py`
- Create: `handlers/ecommerce_handler.py`
- Test: `tests/test_automation_dispatcher.py`

步骤：
1. 实现 importlib 动态装载
2. 校验 handler 是否为 async callable
3. 统一异常包装到 `AutomationHandlerResult`
4. 增加 demo handler
5. 增加调用成功 / 模块不存在 / 函数不存在测试

验证：
- `uv run pytest tests/test_automation_dispatcher.py -v`

提交建议：
- `git commit -m "feat: add automation handler dispatcher"`

---

### Task 5: 将“白屏完成后规则识别”插入 KunScan 主流程

目标：命中规则先自动化，未命中再 AI fallback。

文件：
- Modify: `libs/KunScan.py`
- Test: `tests/test_kunscan_automation_routing.py`

步骤：
1. 在 `runPageAutomationAfterReady()` 里插入规则识别阶段
2. 构造统一 automation context
3. 命中规则时执行 dispatcher
4. 根据 `handled` / `need_ai_fallback` 决定是否继续传统 AI
5. 增加日志链路
6. 编写 routing 回归测试

验证：
- `uv run pytest tests/test_kunscan_automation_routing.py -v`

提交建议：
- `git commit -m "feat: route post-white-screen automation by external rules"`

---

### Task 6: 扩展验证码 click 序列识别与排序执行

目标：支持多点击点和题面顺序执行。

文件：
- Modify: `libs/captcha_solver.py`
- Create: `libs/captcha_ordering.py`
- Modify: `tests/test_captcha_solver.py`
- Modify: `tests/test_visual_html_workflows.py`

步骤：
1. 扩展 `CaptchaRecognition` 支持 order 信息
2. 修改 JSON 解析器兼容 `click.points[].order`
3. 实现题面顺序提取/label 对齐补排序
4. 点击执行改为按 order 排序
5. 增加无法排序时安全回退
6. 编写 1 点/多点/乱序/缺失顺序测试

验证：
- `uv run pytest tests/test_captcha_solver.py -v`
- `uv run pytest tests/test_visual_html_workflows.py -v`

提交建议：
- `git commit -m "feat: support ordered multi-point captcha clicks"`

---

### Task 7: 新增接码平台抽象与伪代码 handler

目标：先打通抽象层，不接真实平台。

文件：
- Create: `libs/sms_models.py`
- Create: `libs/sms_provider.py`
- Create: `handlers/sms_required_handler.py`
- Test: `tests/test_sms_provider_stub.py`

步骤：
1. 定义请求/响应模型
2. 定义 provider 抽象接口
3. 定义 stub provider
4. 实现 handler 伪代码流程
5. 增加 not_configured / timeout / success 三类测试

验证：
- `uv run pytest tests/test_sms_provider_stub.py -v`

提交建议：
- `git commit -m "feat: scaffold sms provider integration stubs"`

---

### Task 8: 增加测试访问录制模式与 domain 目录落盘

目标：测试访问进入录制模式时 pause 并保存规则素材。

文件：
- Create: `libs/automation_recorder.py`
- Modify: `libs/KunScan.py`
- Modify: `ui/GUI.ui`
- Modify: `ui/GUI.py`
- Modify: `ui/GUI_ui.py`
- Test: `tests/test_automation_recorder.py`

步骤：
1. 在 UI 源 `ui/GUI.ui` 增加录制模式控件
2. 重新生成 `ui/GUI.py` 与 `ui/GUI_ui.py`
3. 在 `testUrl()` 透传录制模式参数
4. 在白屏结束后触发 `await page.pause()`
5. 录制 resume 后保存截图/DOM/rule 草稿
6. 按 domain + timestamp 创建目录

验证：
- `uv run pytest tests/test_automation_recorder.py -v`
- `uv run python scripts/generate_qt_ui.py`

提交建议：
- `git commit -m "feat: add automation rule recording mode"`

---

### Task 9: 增加端到端回归测试与示例规则文档

目标：确保命中规则、未命中 fallback、录制模式、序列点击都可回归。

文件：
- Create: `tests/fixtures/automation_rule_pages/*.html`
- Create: `tests/test_automation_end_to_end.py`
- Create: `docs/automation-rules.md`

步骤：
1. 增加命中 domain+DOM 的 fixture 页面
2. 增加未命中规则的 fixture 页面
3. 增加录制输出 smoke test
4. 编写用户侧 JSON 配置说明文档

验证：
- `uv run pytest tests/test_automation_end_to_end.py -v`

提交建议：
- `git commit -m "test: add automation rule end-to-end coverage"`

---

### Task 10: 全量质量校验与整理

目标：完成格式化、静态检查、主回归测试。

文件：
- Modify: 以上涉及文件

步骤：
1. 运行 targeted pytest
2. 运行关键 Playwright HTML workflow tests
3. 运行 `uvx ruff format`
4. 运行 `uvx ruff check --fix`
5. 若 UI 改动，确认生成文件已同步

验证命令：
- `uv run pytest tests/test_automation_models.py tests/test_automation_rule_loader.py tests/test_automation_rule_matcher.py tests/test_automation_dispatcher.py tests/test_kunscan_automation_routing.py tests/test_sms_provider_stub.py tests/test_automation_recorder.py -v`
- `uv run pytest tests/test_captcha_solver.py tests/test_visual_html_workflows.py -v`
- `uvx ruff format`
- `uvx ruff check --fix`

提交建议：
- `git commit -m "feat: complete automation hot-update and recording workflow"`

---

## 五、关键实现细节与约束

### 1. 必须保留现有 AI fallback

无论任何规则系统、录制系统、接码 stub 出现异常，都不能阻塞当前核心访问流程：
- 规则文件损坏 -> 记录日志 -> fallback AI
- handler import 失败 -> 记录日志 -> fallback AI
- handler 处理中断 -> 记录日志 -> fallback AI

### 2. 外置热更新必须放在运行目录

原因：
- 满足用户“外置热更新”要求
- 打包后不需要替换程序本体
- 与 KunKun 当前 `RUNNING_PATH` 运行数据约定一致

建议：
- 程序启动时确保以下目录存在：
  - `{RUNNING_PATH}/automation_rules/`
  - `{RUNNING_PATH}/automation_recordings/`

### 3. UI 改动必须走 Qt Designer 源文件

不能直接只改：
- `ui/GUI.py`
- `ui/GUI_ui.py`

必须先改：
- `ui/GUI.ui`

然后运行：
- `uv run python scripts/generate_qt_ui.py`

### 4. click 序列题面解析要保守

仅当下面条件满足时做自动排序：
- 题面文字明确出现“依次/按顺序/顺次”等提示
- label 集合与题面目标能对齐

否则：
- 不要猜
- 记录 `sequence_uncertain`
- 回退现有流程

### 5. 接码本阶段只做 stub

本计划明确只做接口占位，不承诺真实平台上线。
后续真实接入应单独开 feature 分支推进。

---

## 六、建议配置项

建议追加到 `config/configs.py`：

```python
AUTOMATION_RULES_RELATIVE_DIR = "automation_rules"
AUTOMATION_RULES_FILE_NAME = "rules.json"
AUTOMATION_RECORDINGS_DIR_NAME = "automation_recordings"
AUTOMATION_RECORDING_SCREENSHOT_NAME = "screenshot_before_pause.png"
AUTOMATION_RECORDING_DOM_SNAPSHOT_NAME = "dom_snapshot.json"
AUTOMATION_RECORDING_CANDIDATE_RULE_NAME = "candidate_rule.json"
AUTOMATION_RULE_MATCH_TIMEOUT_MS = 3000
```

备注：
- 真正的规则内容不放进 `config/configs.py`，只放路径和默认文件名。

---

## 七、测试策略

单测：
- 规则 JSON 解析
- 匹配优先级
- 多点点击排序
- SMS stub
- recorder 输出结构

集成测试：
- 白屏后规则命中 -> handler 执行
- 白屏后无命中 -> captcha fallback
- 录制模式 -> pause 后产出目录

回归测试：
- 现有 `tests/test_captcha_solver.py`
- 现有 `tests/test_visual_html_workflows.py`
- 现有 KunScan 导航/停留逻辑不能被破坏

---

## 八、风险与规避

风险 1：规则过宽导致误命中
- 规避：priority + enabled + domain_patterns + 至少一个 DOM 特征联合判断

风险 2：录制模式卡死
- 规避：只在 testUrl/测试访问路径下启用 `page.pause()`，批量任务禁用

风险 3：跨域 iframe DOM 无法直接采集
- 规避：首版只记录外层 iframe 元信息 + 可见 selector + screenshot，不强求跨域 DOM 深抓

风险 4：多点序列识别误排
- 规避：无法确认顺序时不要执行自动排序，直接 fallback

风险 5：热更新 JSON 被人工写坏
- 规避：自动生成示例文件 + 启动日志提示 + 加载失败回退

---

## 九、最终交付物

代码层：
- 外置热更新规则系统
- 白屏后特征匹配分流
- click 多点有序验证码处理
- 接码平台 stub 接口层
- 测试访问录制模式

文件层：
- `automation_rules/rules.json` 示例
- `automation_recordings/{domain}/{timestamp}/...` 录制产物
- `docs/automation-rules.md` 使用文档

测试层：
- 新增 rule/recorder/sms/ordering/routing 测试
- 保留并通过现有 captcha/visual workflow 回归

---

## 十、推荐实施顺序

推荐严格按以下顺序推进，避免返工：

1. 数据模型
2. 规则加载器
3. 匹配器
4. dispatcher + handlers 骨架
5. KunScan 主流程接线
6. click 序列排序
7. SMS stub
8. recorder + UI
9. 文档与端到端测试
10. ruff + pytest 总验收

---

## 十一、执行前确认项

实现前建议先确认两点：

1. 规则文件最终放置位置是否确定为运行目录：
   - `{RUNNING_PATH}/automation_rules/rules.json`

2. 录制模式 UI 交互偏好：
   - A. 复选框“录制规则” + 继续复用“测试访问”按钮
   - B. 单独新增“录制规则”按钮

如果不额外确认，默认按 A 方案落地。

---

Plan complete and saved. Ready to execute task-by-task in the repo when you want.
