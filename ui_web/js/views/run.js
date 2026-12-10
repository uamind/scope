/**
 * SCOPE WebUI · 运行台视图（T5）
 *
 * 一个视图两种密度，共用 store（ui_web/js/store.js）里的同一份表单值：
 * - 简易态：目标 / 模式 / 轮数 / 扫码区间 / 停留 / 普通代理，正好 6 个控件；
 * - 高级态：8 组 25 项参数，覆盖 TaskSpec 的 target/visits/dwell/interval/device/
 *   proxy/browser/automation/output/limits 全部子模型。
 *
 * 动作三个：
 * - 预演：POST /api/v1/tasks/preview，展示预计耗时、设备计划、代理计划与 warnings；
 * - dry_run 自检：POST /api/v1/tasks（dry_run=true），轮询到终态确认链路可用；
 * - 运行任务：POST /api/v1/tasks，然后按 800ms 轮询 GET /tasks/{id} 到终态并给摘要。
 *
 * 视图契约见 router.js：export function mount(container, ctx) / unmount() / title。
 * 颜色与圆角全部来自 tokens.css 与 app.css 组件类，本文件不写任何色值。
 */
import * as store from '../store.js';

/** router.js 用它更新 document.title */
export const title = '运行台';

/** 扫码模式选项（与 ScanMode 枚举一致） */
const SCAN_MODE_OPTIONS = [
  { value: 'wechat', label: '微信 wechat' },
  { value: 'browser', label: '浏览器 browser' },
  { value: 'qq', label: 'QQ qq' },
  { value: 'soul', label: 'Soul soul' },
];

/** 内核选项（与 BrowserEngine 枚举一致） */
const ENGINE_OPTIONS = [
  { value: 'auto', label: '自动（默认 Firefox）' },
  { value: 'chromium', label: 'Chromium' },
  { value: 'firefox', label: 'Firefox' },
];

/** 简易态的扫码区间预设（对应 visits.scan_count.min/max） */
const SCAN_RANGE_PRESETS = [
  { value: '1-3', label: '1–3 次' },
  { value: '1-5', label: '1–5 次' },
  { value: '2-6', label: '2–6 次' },
  { value: '3-8', label: '3–8 次' },
  { value: '5-10', label: '5–10 次' },
];

/** 任务状态 -> 徽章文案与配色（4.2 节状态机） */
const STATUS_META = {
  queued: { text: '排队', badge: 'badge--wait' },
  preparing: { text: '准备中', badge: 'badge--run' },
  running: { text: '运行中', badge: 'badge--run' },
  succeeded: { text: '成功', badge: 'badge--ok' },
  failed: { text: '失败', badge: 'badge--fail' },
  cancelled: { text: '已取消', badge: 'badge--wait' },
  timed_out: { text: '超时', badge: 'badge--fail' },
  interrupted: { text: '已中断', badge: 'badge--fail' },
};

/**
 * 高级态 8 组 25 项参数：每项一个 data-param（= store 扁平键），
 * 测试与本文件都按这个清单核对「8 组 / 25 项」。
 */
const ADVANCED_GROUPS = [
  {
    slug: 'access',
    title: '访问与代理',
    params: [
      { key: 'target.url', label: '访问地址', type: 'text', placeholder: 'https://example.com/landing' },
      { key: 'proxy.normal', label: '普通代理', type: 'text', placeholder: 'ip:port（默认 socks5）' },
      { key: 'proxy.traffic', label: '流量代理', type: 'text', placeholder: 'ip:port' },
      { key: 'proxy.no_proxy', label: '不使用代理', type: 'checkbox' },
    ],
  },
  {
    slug: 'visits',
    title: '任务参数',
    params: [
      { key: 'scan_mode', label: '模式', type: 'select', options: SCAN_MODE_OPTIONS },
      { key: 'visits.scan_count.min', label: '扫码下限', type: 'number', min: 1, max: 20 },
      { key: 'visits.scan_count.max', label: '扫码上限', type: 'number', min: 1, max: 20 },
      { key: 'visits.scan_once_ratio', label: '扫码一次比例', type: 'number', min: 0, max: 100, percent: true },
    ],
  },
  {
    slug: 'timing',
    title: '间隔与次数',
    params: [
      { key: 'visits.task_count', label: '轮数', type: 'number', min: 1, max: 20 },
      { key: 'dwell.min_seconds', label: '停留下限（秒）', type: 'number', min: 0, max: 600 },
      { key: 'dwell.max_seconds', label: '停留上限（秒）', type: 'number', min: 0, max: 600 },
      { key: 'interval.min_seconds', label: '任务间隔（秒）', type: 'number', min: 0, max: 600 },
    ],
  },
  {
    slug: 'device',
    title: '设备与环境',
    params: [
      { key: 'device.android_ratio', label: '安卓比例', type: 'number', min: 0, max: 100, percent: true },
      { key: 'device.random_device', label: '随机设备', type: 'checkbox' },
      { key: 'browser.headless', label: '专注（无头）模式', type: 'checkbox' },
    ],
  },
  {
    slug: 'network',
    title: '网络与代理策略',
    params: [
      { key: 'proxy.traffic_ratio', label: '流量代理比例', type: 'number', min: 0, max: 100, percent: true },
      { key: 'proxy.test_connectivity', label: '预检代理连通性', type: 'checkbox' },
      { key: 'device.engine', label: '内核', type: 'select', options: ENGINE_OPTIONS },
    ],
  },
  {
    slug: 'automation',
    title: '自动化',
    params: [
      { key: 'automation.captcha.enabled', label: '自动验证码', type: 'checkbox' },
      { key: 'automation.captcha.rate', label: '验证码比例', type: 'number', min: 0, max: 100, percent: true },
      { key: 'automation.simulate_click.rate', label: '点击比例', type: 'number', min: 0, max: 100, percent: true },
    ],
  },
  {
    slug: 'output',
    title: '输出与回调',
    params: [
      { key: 'output.report', label: '生成报告', type: 'checkbox' },
      { key: 'output.callback_url', label: '回调 URL', type: 'text', placeholder: 'https://inner.example.com/hook' },
    ],
  },
  {
    slug: 'limits',
    title: '队列与限制',
    params: [
      { key: 'limits.timeout_seconds', label: '单任务超时（秒）', type: 'number', min: 60, max: 3600 },
      { key: 'limits.max_vision_calls', label: '视觉预算（次）', type: 'number', min: 0, max: 200 },
    ],
  },
];

/** 卸载回调：挂载时登记，路由切页或 401 回登录门时执行 */
let cleanup = null;

/** 预演数字是否已过期（改过表单就置 true；单实例视图，模块级即可） */
let previewStale = false;

/**
 * 挂载运行台：建 DOM、绑事件、按 store 回填、按当前模式渲染。
 *
 * ctx 由 router.js 提供：{ api, route, params, navigate, setStatus, refreshStatus }。
 */
export function mount(container, ctx) {
  const root = document.createElement('div');
  root.className = 'stack run-view';
  root.dataset.view = 'run';
  root.innerHTML = buildMarkup();
  container.appendChild(root);

  const els = collect(root);
  const listeners = [];
  let busy = '';
  // 预演数字只对当时的表单有效：改过任何参数就回到本地预估，避免展示过期耗时
  previewStale = false;

  // 轮询器：详情接口由 ctx.api 提供，401 时 api.js 会派发事件回登录门
  const poller = store.createPoller({
    intervalMs: 700,
    load(taskId) {
      return ctx.api.getJSON('/tasks/' + encodeURIComponent(taskId));
    },
    onTick(detail) {
      renderTask(els, detail);
    },
    onDone(detail) {
      renderTask(els, detail);
    },
    onError(error) {
      renderApiError(els, error);
    },
  });

  function on(element, type, handler) {
    if (!element) return;
    element.addEventListener(type, handler);
    listeners.push([element, type, handler]);
  }

  function setBusy(name) {
    busy = name || '';
    const buttons = [
      [els.previewButton, 'preview', '预演', '预演中…'],
      [els.dryRunButton, 'dry-run', 'dry_run 自检', '提交中…'],
      [els.runButton, 'run', '运行任务', '提交中…'],
    ];
    buttons.forEach((item) => {
      const button = item[0];
      if (!button) return;
      button.disabled = busy !== '';
      button.textContent = busy === item[1] ? item[3] : item[2];
    });
  }

  // 双模切换
  on(els.modeSimple, 'click', () => {
    applyMode(els, 'simple');
  });
  on(els.modeAdvanced, 'click', () => {
    applyMode(els, 'advanced');
  });

  // 参数输入：单一绑定入口，按 data-param 写回 store
  root.querySelectorAll('[data-param]').forEach((element) => {
    const key = element.dataset.param;
    const eventName = element.type === 'checkbox' || element.tagName === 'SELECT' ? 'change' : 'input';
    on(element, eventName, () => {
      previewStale = true;
      onParamInput(els, key, element);
    });
  });

  // 三个动作
  on(els.previewButton, 'click', () => {
    runPreview(els, ctx, setBusy);
  });
  on(els.dryRunButton, 'click', () => {
    createTask(els, ctx, poller, setBusy, true);
  });
  on(els.runButton, 'click', () => {
    createTask(els, ctx, poller, setBusy, false);
  });

  writeInputs(els);
  applyMode(els, store.getMode());
  renderValidation(els, []);
  renderEstimate(els);

  // 从别的页面切回来时恢复现场：上次的预演结果、任务卡继续显示，未终态任务继续轮询
  const savedPreview = store.getPreview();
  if (savedPreview) renderPreview(els, savedPreview);
  const savedTask = store.getTask();
  if (savedTask && savedTask.task_id) renderTask(els, savedTask);
  const savedTaskId = store.getTaskId();
  if (savedTaskId) poller.start(savedTaskId);

  cleanup = () => {
    poller.stop();
    listeners.forEach((item) => item[0].removeEventListener(item[1], item[2]));
    listeners.length = 0;
    if (root.parentNode) root.parentNode.removeChild(root);
  };
}

/** 卸载：停轮询、解绑事件、移除节点（router 切页时调用） */
export function unmount() {
  if (!cleanup) return;
  try {
    cleanup();
  } finally {
    cleanup = null;
  }
}

// ---------------------------------------------------------------------------
// 动作：预演 / dry_run 自检 / 运行
// ---------------------------------------------------------------------------

/** 预演：POST /tasks/preview，渲染预计耗时与设备计划 */
async function runPreview(els, ctx, setBusy) {
  clearError(els);
  const issues = store.validateSpec();
  renderValidation(els, issues);
  if (issues.length) return;
  setBusy('preview');
  try {
    const data = await ctx.api.postJSON('/tasks/preview', store.buildSpec());
    store.setPreview(data);
    previewStale = false;
    renderPreview(els, data);
    renderEstimate(els, data);
  } catch (error) {
    renderApiError(els, error);
  } finally {
    setBusy('');
  }
}

/** 创建任务（dryRun=true 即 dry_run 自检），创建后立刻开轮询 */
async function createTask(els, ctx, poller, setBusy, dryRun) {
  clearError(els);
  const issues = store.validateSpec();
  renderValidation(els, issues);
  if (issues.length) return;
  setBusy(dryRun ? 'dry-run' : 'run');
  try {
    const created = await ctx.api.postJSON('/tasks', store.buildSpec({ dry_run: dryRun }));
    const taskId = created && created.task_id ? String(created.task_id) : '';
    store.setTaskId(taskId);
    store.setTask(created);
    renderTask(els, created);
    if (!taskId) {
      renderApiError(els, new Error('创建任务成功但响应里没有 task_id'));
      return;
    }
    poller.start(taskId);
  } catch (error) {
    renderApiError(els, error);
  } finally {
    setBusy('');
  }
}

// ---------------------------------------------------------------------------
// 输入回填与写回
// ---------------------------------------------------------------------------

/** 把 store 的值写回所有控件（切模式、首次挂载时调用） */
function writeInputs(els) {
  els.root.querySelectorAll('[data-param]').forEach((element) => {
    const key = element.dataset.param;
    if (key === 'scan_range') {
      writeScanRange(element);
      return;
    }
    if (key === 'dwell_seconds') {
      element.value = String(store.getValue('dwell.min_seconds'));
      return;
    }
    const value = store.getValue(key);
    if (element.type === 'checkbox') {
      element.checked = Boolean(value);
      return;
    }
    if (element.dataset.percent === '1') {
      element.value = String(Math.round(Number(value) * 100));
      return;
    }
    element.value = value === null || value === undefined ? '' : String(value);
  });
}

/** 简易态的扫码区间下拉：命中预设就选预设，否则补一个「自定义」项 */
function writeScanRange(select) {
  const min = Number(store.getValue('visits.scan_count.min'));
  const max = Number(store.getValue('visits.scan_count.max'));
  const current = min + '-' + max;
  let matched = false;
  Array.prototype.forEach.call(select.options, (option) => {
    if (option.dataset.preset === '1' && option.value === current) matched = true;
  });
  if (!matched) {
    let custom = select.querySelector('option[data-custom="1"]');
    if (!custom) {
      custom = document.createElement('option');
      custom.dataset.custom = '1';
      select.appendChild(custom);
    }
    custom.value = current;
    custom.textContent = '自定义 ' + min + '–' + max + ' 次（高级）';
  }
  select.value = current;
}

/** 单个控件输入 -> store（简易态两个合成控件在这里换算） */
function onParamInput(els, key, element) {
  if (key === 'scan_range') {
    const parts = String(element.value).split('-');
    store.setValues({
      'visits.scan_count.min': toInt(parts[0], 1),
      'visits.scan_count.max': toInt(parts[1], 3),
    });
    writeScanRange(element);
  } else if (key === 'dwell_seconds') {
    const seconds = toInt(element.value, 8);
    store.setValues({ 'dwell.min_seconds': seconds, 'dwell.max_seconds': seconds });
  } else if (element.type === 'checkbox') {
    store.setValue(key, element.checked);
  } else if (element.dataset.percent === '1') {
    const percent = Number(element.value);
    store.setValue(key, Number.isFinite(percent) ? Math.min(1, Math.max(0, percent / 100)) : 0);
  } else if (element.type === 'number') {
    store.setValue(key, toInt(element.value, 0));
  } else {
    store.setValue(key, element.value);
  }
  renderEstimate(els);
}

/** 切换简易/高级：只切面板与按钮态，值来自 store，所以不会丢 */
function applyMode(els, mode) {
  const next = store.setMode(mode);
  if (els.simplePanel) els.simplePanel.hidden = next !== 'simple';
  if (els.advancedPanel) els.advancedPanel.hidden = next !== 'advanced';
  [[els.modeSimple, 'simple'], [els.modeAdvanced, 'advanced']].forEach((item) => {
    const button = item[0];
    if (!button) return;
    const active = item[1] === next;
    button.classList.toggle('btn--primary', active);
    button.classList.toggle('btn--ghost', !active);
    button.setAttribute('aria-pressed', active ? 'true' : 'false');
  });
  if (els.modeHint) {
    els.modeHint.textContent = next === 'simple' ? '简易模式 · 6 项常用参数' : '高级模式 · 8 组 25 参数';
  }
  writeInputs(els);
  renderEstimate(els);
}

// ---------------------------------------------------------------------------
// 渲染：校验 / 预估 / 预演结果 / 任务详情 / 错误
// ---------------------------------------------------------------------------

/** 校验提示：有冲突就逐条列出，没有就显示「无阻塞项」 */
function renderValidation(els, issues) {
  const list = issues || [];
  if (els.validationItems) {
    els.validationItems.hidden = list.length === 0;
    els.validationItems.innerHTML = list
      .map((issue) => '<li>' + escapeHtml(issue.message) + '</li>')
      .join('');
  }
  if (els.validationOk) els.validationOk.hidden = list.length > 0;
}

/** 预估：预演数字与当前表单一致时用服务端数字，否则用本地表单粗略算 */
function renderEstimate(els, preview) {
  if (!els.estimate) return;
  const source = preview || (previewStale ? null : store.getPreview());
  if (source && source.estimated_duration_seconds !== undefined) {
    const visits = source.estimated_visits === undefined ? 0 : source.estimated_visits;
    els.estimate.textContent = '服务端预估：' + source.estimated_duration_seconds + ' 秒 · ' + visits + ' 轮';
    return;
  }
  const spec = store.buildSpec();
  const visits = spec.visits ? spec.visits.task_count : 0;
  const scan = spec.visits && spec.visits.scan_count ? spec.visits.scan_count : { min: 0, max: 0 };
  const dwell = spec.dwell ? spec.dwell.min_seconds + '–' + spec.dwell.max_seconds + ' 秒' : '—';
  const proxyText = spec.proxy && (spec.proxy.normal || spec.proxy.traffic) ? '指定代理' : '直连';
  els.estimate.textContent =
    '本地预估：' + visits + ' 轮 · 扫码 ' + scan.min + '–' + scan.max + ' 次 · 停留 ' + dwell + ' · 代理 ' + proxyText;
}

/** 渲染预演结果：预计耗时 / 轮数 / 设备计划 / 代理计划 / warnings */
function renderPreview(els, data) {
  if (!els.preview || !data) return;
  els.preview.hidden = false;
  const devices = Array.isArray(data.device_plan) ? data.device_plan : [];
  const proxies = Array.isArray(data.proxy_plan) ? data.proxy_plan : [];
  const warnings = Array.isArray(data.warnings) ? data.warnings : [];

  if (els.previewBadges) {
    els.previewBadges.innerHTML = [
      badge('badge--ok', '预计 ' + toInt(data.estimated_duration_seconds, 0) + ' 秒'),
      badge('badge--wait', toInt(data.estimated_visits, 0) + ' 轮'),
      badge('badge--run', devices.length + ' 台设备'),
      badge('badge--wait', proxies.length + ' 条代理'),
    ].join('');
  }
  if (els.previewNote) {
    els.previewNote.textContent = data.note || '预演只生成计划，不创建任务、不启动浏览器';
  }
  if (els.previewDevices) {
    els.previewDevices.innerHTML = devices.length
      ? [
          '<div class="table-wrap">',
          '<table class="table">',
          '<thead><tr><th>设备</th><th>平台</th><th>内核</th></tr></thead>',
          '<tbody>' + devices.map(renderDeviceRow).join('') + '</tbody>',
          '</table>',
          '</div>',
        ].join('')
      : '<p class="caption muted">设备计划为空</p>';
  }
  if (els.previewProxies) {
    els.previewProxies.textContent = proxies.length
      ? '代理计划：' + proxies.map(renderProxyText).join(' / ')
      : '代理计划：直连（未配置代理）';
  }
  if (els.previewWarnings) {
    els.previewWarnings.innerHTML = warnings
      .map((warning) => '<li>' + escapeHtml(warning) + '</li>')
      .join('');
  }
}

/** 渲染任务卡：状态徽章 / 进度条 / 摘要 / 失败原因 */
function renderTask(els, detail) {
  if (!els.task || !detail) return;
  els.task.hidden = false;
  const status = String(detail.status || 'unknown');
  const meta = STATUS_META[status] || { text: status || '未知', badge: 'badge--wait' };
  if (els.taskStatus) {
    els.taskStatus.className = 'badge ' + meta.badge;
    els.taskStatus.dataset.status = status;
    els.taskStatus.textContent = meta.text;
  }
  if (els.taskId) els.taskId.textContent = detail.task_id ? String(detail.task_id) : '—';
  if (els.taskPhase) els.taskPhase.textContent = detail.phase ? '阶段 ' + detail.phase : '';

  const progress = detail.progress || {};
  const planned = toInt(progress.planned_visits, 0);
  const completed = toInt(progress.completed_visits, 0);
  const percent = planned > 0 ? Math.min(100, Math.round((completed / planned) * 100)) : status === 'succeeded' ? 100 : 0;
  if (els.taskProgressBar) els.taskProgressBar.style.width = percent + '%';
  if (els.taskProgress) {
    els.taskProgress.classList.toggle('progress--ok', status === 'succeeded');
    els.taskProgress.classList.toggle('progress--err', status === 'failed' || status === 'timed_out');
  }
  if (els.taskProgressText) els.taskProgressText.textContent = completed + '/' + planned + ' 轮 · ' + percent + '%';

  const summary = detail.summary || null;
  const parts = [];
  if (summary) {
    parts.push('成功 ' + toInt(summary.succeeded, 0) + ' / 失败 ' + toInt(summary.failed, 0));
    if (summary.duration_seconds !== null && summary.duration_seconds !== undefined) {
      parts.push('用时 ' + summary.duration_seconds + ' 秒');
    }
    if (Array.isArray(summary.outbound_ips) && summary.outbound_ips.length) {
      parts.push('出口 ' + summary.outbound_ips.join(', '));
    }
    if (summary.dry_run) parts.push('dry_run（未启动浏览器）');
  } else if (status === 'queued' || status === 'preparing' || status === 'running') {
    parts.push('轮询中，等待终态…');
  }
  if (els.taskSummary) els.taskSummary.textContent = parts.join(' · ');

  const error = detail.error || (summary && summary.error) || null;
  if (els.taskError) {
    if (error && (error.message || error.code)) {
      els.taskError.hidden = false;
      els.taskError.textContent =
        '失败原因：' + (error.code ? error.code + ' · ' : '') + String(error.message || '') +
        (error.hint ? '（' + error.hint + '）' : '');
    } else {
      els.taskError.hidden = true;
      els.taskError.textContent = '';
    }
  }
}

/** 接口错误：直接展示 api.js 给的中文可行动提示 */
function renderApiError(els, error) {
  if (!els.formError) return;
  const text = error && error.actionText
    ? error.actionText
    : '请求失败：' + String(error && error.message ? error.message : error);
  els.formError.hidden = false;
  els.formError.textContent = text;
}

/** 清掉上一次的错误提示 */
function clearError(els) {
  if (!els.formError) return;
  els.formError.hidden = true;
  els.formError.textContent = '';
}

// ---------------------------------------------------------------------------
// DOM 构建
// ---------------------------------------------------------------------------

/** 整页骨架：工具条 + 校验卡 + 简易面板 + 高级面板 + 预演卡 + 任务卡 + 错误行 */
function buildMarkup() {
  return [
    '<section class="card cluster" data-role="toolbar">',
    '  <div class="cluster" role="group" aria-label="界面模式">',
    '    <button type="button" class="btn btn--sm btn--primary" data-mode="simple" data-testid="mode-simple" aria-pressed="true">简易</button>',
    '    <button type="button" class="btn btn--sm btn--ghost" data-mode="advanced" data-testid="mode-advanced" aria-pressed="false">高级</button>',
    '  </div>',
    '  <span class="badge badge--wait" data-role="mode-hint" data-testid="mode-hint">简易模式 · 6 项常用参数</span>',
    '  <span class="spacer"></span>',
    '  <button type="button" class="btn btn--secondary" data-action="preview" data-testid="preview">预演</button>',
    '  <button type="button" class="btn btn--ghost" data-action="dry-run" data-testid="dry-run">dry_run 自检</button>',
    '  <button type="button" class="btn btn--primary" data-action="run" data-testid="run">运行任务</button>',
    '</section>',
    '',
    '<section class="card stack" data-role="validation" data-testid="validation">',
    '  <div class="cluster">',
    '    <p class="card__title">参数校验与预估</p>',
    '    <span class="spacer"></span>',
    '    <p class="caption muted" data-role="estimate" data-testid="estimate">本地预估：—</p>',
    '  </div>',
    '  <ul class="caption form-error" data-role="validation-items" data-testid="validation-items" role="alert" hidden></ul>',
    '  <p class="caption muted" data-role="validation-ok" data-testid="validation-ok">无阻塞项：可直接预演或运行</p>',
    '</section>',
    '',
    '<section class="card stack" data-mode-panel="simple" data-testid="simple-panel">',
    '  <div class="cluster">',
    '    <p class="card__title">简易运行</p>',
    '    <span class="spacer"></span>',
    '    <p class="caption muted">目标 / 模式 / 轮数 / 扫码区间 / 停留 / 普通代理（其余 19 项在高级里）</p>',
    '  </div>',
    '  <div class="grid-3">',
    renderSimpleFields(),
    '  </div>',
    '</section>',
    '',
    '<section class="stack" data-mode-panel="advanced" data-testid="advanced-panel" hidden>',
    '  <div class="cluster">',
    '    <p class="card__title">高级参数</p>',
    '    <span class="spacer"></span>',
    '    <p class="caption muted">8 组 25 项，全部映射 TaskSpec；与简易态共用同一份值</p>',
    '  </div>',
    '  <div class="grid-4" data-role="param-groups" data-testid="param-groups">',
    ADVANCED_GROUPS.map(renderGroup).join('\n'),
    '  </div>',
    '</section>',
    '',
    '<section class="card stack" data-role="preview" data-testid="preview-result" hidden>',
    '  <div class="cluster">',
    '    <p class="card__title">预演结果</p>',
    '    <span class="spacer"></span>',
    '    <p class="caption muted" data-role="preview-note"></p>',
    '  </div>',
    '  <div class="cluster" data-role="preview-badges" data-testid="preview-badges"></div>',
    '  <div data-role="preview-devices" data-testid="preview-devices"></div>',
    '  <p class="caption muted" data-role="preview-proxies"></p>',
    '  <ul class="caption" data-role="preview-warnings" data-testid="preview-warnings"></ul>',
    '</section>',
    '',
    '<section class="card stack" data-role="task" data-testid="task-card" hidden>',
    '  <div class="cluster">',
    '    <p class="card__title">当前任务</p>',
    '    <span class="badge badge--wait" data-role="task-status" data-testid="task-status">未知</span>',
    '    <span class="numeric" data-role="task-id" data-testid="task-id">—</span>',
    '    <span class="spacer"></span>',
    '    <p class="caption muted" data-role="task-phase"></p>',
    '  </div>',
    '  <div class="progress" data-role="task-progress"><div class="progress__bar" data-role="task-progress-bar"></div></div>',
    '  <div class="cluster">',
    '    <p class="caption numeric" data-role="task-progress-text" data-testid="task-progress-text">0/0 轮</p>',
    '    <span class="spacer"></span>',
    '    <p class="caption" data-role="task-summary" data-testid="task-summary"></p>',
    '  </div>',
    '  <p class="caption form-error" data-role="task-error" data-testid="task-error" role="alert" hidden></p>',
    '</section>',
    '',
    '<p class="caption form-error" data-role="form-error" data-testid="form-error" role="alert" hidden></p>',
  ].join('\n');
}

/** 简易态 6 个控件：每个都带 data-param，测试按这个数量核对 */
function renderSimpleFields() {
  return [
    '    <div class="field">',
    '      <label class="field__label" for="run-target">目标地址</label>',
    '      <input id="run-target" class="input" type="url" data-param="target.url" placeholder="https://example.com/landing" autocomplete="off" spellcheck="false" />',
    '    </div>',
    '    <div class="field">',
    '      <label class="field__label" for="run-mode-select">模式</label>',
    '      <select id="run-mode-select" class="select" data-param="scan_mode">',
    SCAN_MODE_OPTIONS.map(function (option) {
      return '        <option value="' + option.value + '">' + escapeHtml(option.label) + '</option>';
    }).join('\n'),
    '      </select>',
    '    </div>',
    '    <div class="field">',
    '      <label class="field__label" for="run-count">轮数</label>',
    '      <input id="run-count" class="input" type="number" min="1" max="20" step="1" data-param="visits.task_count" />',
    '    </div>',
    '    <div class="field">',
    '      <label class="field__label" for="run-scan-range">扫码区间</label>',
    '      <select id="run-scan-range" class="select" data-param="scan_range">',
    SCAN_RANGE_PRESETS.map(function (preset) {
      return '        <option value="' + preset.value + '" data-preset="1">' + escapeHtml(preset.label) + '</option>';
    }).join('\n'),
    '      </select>',
    '    </div>',
    '    <div class="field">',
    '      <label class="field__label" for="run-dwell">停留（秒）</label>',
    '      <input id="run-dwell" class="input" type="number" min="0" max="600" step="1" data-param="dwell_seconds" />',
    '    </div>',
    '    <div class="field">',
    '      <label class="field__label" for="run-proxy">普通代理</label>',
    '      <input id="run-proxy" class="input" type="text" data-param="proxy.normal" placeholder="ip:port（默认 socks5），留空=直连" autocomplete="off" spellcheck="false" />',
    '    </div>',
  ].join('\n');
}

/** 一个高级参数组（原生 details/summary，零 JS 折叠） */
function renderGroup(group) {
  return [
    '<details class="group param-group" data-group="' + escapeHtml(group.slug) + '" open>',
    '  <summary class="group__title">' + escapeHtml(group.title) + '</summary>',
    '  <div class="stack stack--tight">',
    group.params.map(renderField).join(''),
    '  </div>',
    '</details>',
  ].join('\n');
}

/** 单个参数控件：text / number / checkbox / select / percent */
function renderField(param) {
  const id = 'adv-' + String(param.key).replace(/[.]/g, '-');
  const label = '<label class="field__label" for="' + id + '">' + escapeHtml(param.label) + '</label>';
  if (param.type === 'checkbox') {
    // 勾选项做成「一行 label + 方框」，避免单独一个裸复选框在栅格里居中飘着
    return (
      '<label class="field__label cluster" for="' + id + '">' +
      '<input id="' + id + '" type="checkbox" data-param="' + escapeHtml(param.key) + '" />' +
      '<span>' + escapeHtml(param.label) + '</span></label>'
    );
  }
  if (param.type === 'select') {
    const options = (param.options || [])
      .map(function (option) {
        return '<option value="' + escapeHtml(option.value) + '">' + escapeHtml(option.label) + '</option>';
      })
      .join('');
    return (
      '<div class="field">' + label +
      '<select id="' + id + '" class="select" data-param="' + escapeHtml(param.key) + '">' + options + '</select></div>'
    );
  }
  const attrs = ['step="1"'];
  if (param.min !== undefined) attrs.push('min="' + param.min + '"');
  if (param.max !== undefined) attrs.push('max="' + param.max + '"');
  if (param.percent) attrs.push('data-percent="1"');
  const placeholder = param.placeholder ? ' placeholder="' + escapeHtml(param.placeholder) + '"' : '';
  return (
    '<div class="field">' + label +
    '<input id="' + id + '" class="input" type="' + (param.type || 'text') + '" ' + attrs.join(' ') +
    ' data-param="' + escapeHtml(param.key) + '"' + placeholder +
    ' autocomplete="off" spellcheck="false" /></div>'
  );
}

/** 采集所有需要反复读写的节点 */
function collect(root) {
  const one = function (role) {
    return root.querySelector('[data-role="' + role + '"]');
  };
  return {
    root: root,
    modeSimple: root.querySelector('[data-mode="simple"]'),
    modeAdvanced: root.querySelector('[data-mode="advanced"]'),
    modeHint: one('mode-hint'),
    simplePanel: root.querySelector('[data-mode-panel="simple"]'),
    advancedPanel: root.querySelector('[data-mode-panel="advanced"]'),
    previewButton: root.querySelector('[data-action="preview"]'),
    dryRunButton: root.querySelector('[data-action="dry-run"]'),
    runButton: root.querySelector('[data-action="run"]'),
    validation: one('validation'),
    validationItems: one('validation-items'),
    validationOk: one('validation-ok'),
    estimate: one('estimate'),
    preview: one('preview'),
    previewBadges: one('preview-badges'),
    previewDevices: one('preview-devices'),
    previewProxies: one('preview-proxies'),
    previewWarnings: one('preview-warnings'),
    previewNote: one('preview-note'),
    task: one('task'),
    taskStatus: one('task-status'),
    taskId: one('task-id'),
    taskPhase: one('task-phase'),
    taskProgress: one('task-progress'),
    taskProgressBar: one('task-progress-bar'),
    taskProgressText: one('task-progress-text'),
    taskSummary: one('task-summary'),
    taskError: one('task-error'),
    formError: one('form-error'),
  };
}

// ---------------------------------------------------------------------------
// 小工具
// ---------------------------------------------------------------------------

/** HTML 转义（标签/提示里可能混入服务端文本） */
function escapeHtml(value) {
  const map = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  return String(value === undefined || value === null ? '' : value).replace(/[&<>"']/g, function (ch) {
    return map[ch];
  });
}

/** 整数兜底 */
function toInt(value, fallback) {
  const number = Number(value);
  if (!Number.isFinite(number)) return fallback;
  return Math.round(number);
}

/** 状态徽章片段 */
function badge(className, text) {
  return '<span class="badge ' + className + '">' + escapeHtml(text) + '</span>';
}

/** 预演设备表的一行 */
function renderDeviceRow(device) {
  return (
    '<tr><td class="numeric">' + escapeHtml(device.id) + '</td>' +
    '<td>' + escapeHtml(device.platform || '—') + '</td>' +
    '<td class="numeric">' + escapeHtml(device.engine || 'auto') + '</td></tr>'
  );
}

/** 预演代理的一行文本 */
function renderProxyText(proxy) {
  const kind = proxy && proxy.kind ? String(proxy.kind) : 'socks5';
  const endpoint = proxy && proxy.endpoint ? String(proxy.endpoint) : '—';
  return kind + ' ' + endpoint;
}
