/**
 * SCOPE WebUI · 运行台轻量状态（T5）
 *
 * 三件事：
 * 1. 表单状态：扁平点号键（target.url / visits.task_count / ...），键名就是 TaskSpec 路径，
 *    简易态与高级态共用同一份，切换不丢值；
 * 2. 组装 TaskSpec：buildSpec() 把扁平键还原成 POST /api/v1/tasks 需要的嵌套结构，
 *    空字符串归一化成 null，区间值保证 min <= max；
 * 3. 轮询器：createPoller() 只负责「按间隔拉详情、到终态就停」，不碰 DOM，
 *    也不自己发请求（load 由视图注入，便于 mock 与复用）。
 *
 * 本文件零依赖、零构建；不存 token、不碰 localStorage。
 */

/** 表单默认值：与 libs/kunkun_engine/spec.py 的 TaskSpec 默认值保持一致 */
export const DEFAULT_SPEC = Object.freeze({
  'target.url': '',
  'scan_mode': 'wechat',
  'visits.task_count': 1,
  'visits.scan_count.min': 1,
  'visits.scan_count.max': 3,
  'visits.scan_once_ratio': 0.5,
  'dwell.min_seconds': 8,
  'dwell.max_seconds': 20,
  'interval.min_seconds': 5,
  'interval.max_seconds': 15,
  'device.android_ratio': 0.5,
  'device.random_device': true,
  'device.engine': 'auto',
  'device.no_edit_wechat_version': false,
  'proxy.normal': '',
  'proxy.traffic': '',
  'proxy.traffic_ratio': 0,
  'proxy.no_proxy': false,
  'proxy.test_connectivity': true,
  'browser.headless': true,
  'browser.tag': 'api',
  'browser.record_automation': false,
  'automation.captcha.enabled': true,
  'automation.captcha.rate': 1,
  'automation.simulate_click.enabled': true,
  'automation.simulate_click.rate': 1,
  'output.report': true,
  'output.screenshots': true,
  'output.callback_url': '',
  'output.include_user_agent': true,
  'limits.timeout_seconds': 900,
  'limits.max_vision_calls': 20,
  'limits.allow_test_mode': false,
});

/** 任务终态（4.2 节）：轮询到这些状态就停 */
export const TERMINAL_STATES = Object.freeze([
  'succeeded',
  'failed',
  'cancelled',
  'timed_out',
  'interrupted',
]);

/** 状态机内部状态（单页内唯一一份） */
const state = {
  mode: 'simple',
  spec: Object.assign({}, DEFAULT_SPEC),
  taskId: '',
  task: null,
  preview: null,
};

/** 当前界面模式：simple | advanced */
export function getMode() {
  return state.mode;
}

/** 切换界面模式（只影响渲染，不改表单值） */
export function setMode(mode) {
  state.mode = mode === 'advanced' ? 'advanced' : 'simple';
  return state.mode;
}

/** 读单个扁平键 */
export function getValue(key) {
  return state.spec[key];
}

/** 写单个扁平键（未知键直接忽略，避免手误注入垃圾字段） */
export function setValue(key, value) {
  if (!Object.prototype.hasOwnProperty.call(DEFAULT_SPEC, key)) return;
  state.spec[key] = value;
}

/** 批量写（简易态的合成控件用：扫码区间 -> min/max，停留 -> min/max） */
export function setValues(patch) {
  const source = patch || {};
  Object.keys(source).forEach((key) => setValue(key, source[key]));
}

/** 当前任务 ID（空串表示还没创建任务） */
export function getTaskId() {
  return state.taskId;
}

/** 记录/清空当前任务 ID */
export function setTaskId(taskId) {
  state.taskId = taskId ? String(taskId) : '';
  return state.taskId;
}

/** 最近一次详情（GET /tasks/{id} 的 data） */
export function getTask() {
  return state.task;
}

/** 记录最近一次详情 */
export function setTask(task) {
  state.task = task || null;
  return state.task;
}

/** 最近一次预演结果（POST /tasks/preview 的 data） */
export function getPreview() {
  return state.preview;
}

/** 记录预演结果 */
export function setPreview(preview) {
  state.preview = preview || null;
  return state.preview;
}

/** 数字兜底 + 取整 */
function toInt(value, fallback) {
  const number = Number(value);
  if (!Number.isFinite(number)) return fallback;
  return Math.round(number);
}

/** 数字夹在 [min, max] 区间内 */
function clampInt(value, min, max, fallback) {
  const number = toInt(value, fallback);
  return Math.min(max, Math.max(min, number));
}

/** 比例值夹在 [0, 1]（UI 用百分比，store 存 0-1） */
function ratio(key, fallback) {
  const number = Number(state.spec[key]);
  if (!Number.isFinite(number)) return fallback;
  return Math.min(1, Math.max(0, number));
}

/** 文本字段：去空白，空串返回 null（TaskSpec 里代理/回调空值必须是 null） */
function text(key) {
  const raw = state.spec[key];
  const value = raw === null || raw === undefined ? '' : String(raw).trim();
  return value === '' ? null : value;
}

/** 布尔字段 */
function bool(key) {
  return Boolean(state.spec[key]);
}

/**
 * 组装 POST /api/v1/tasks 与 /tasks/preview 的请求体（TaskSpec）。
 *
 * 只带 UI 真正收集的字段；target 为空时不写 target（由 validateSpec 先拦下，
 * 避免把空字符串发给服务端换来一个 422）。
 */
export function buildSpec(options) {
  const opts = options || {};
  const scanMin = clampInt(state.spec['visits.scan_count.min'], 1, 20, 1);
  const scanMax = Math.max(scanMin, clampInt(state.spec['visits.scan_count.max'], 1, 20, 3));
  const dwellMin = clampInt(state.spec['dwell.min_seconds'], 0, 600, 8);
  const dwellMax = Math.max(dwellMin, clampInt(state.spec['dwell.max_seconds'], 0, 600, 20));
  const intervalMin = clampInt(state.spec['interval.min_seconds'], 0, 600, 5);
  const intervalMax = Math.max(
    intervalMin,
    clampInt(state.spec['interval.max_seconds'], 0, 600, 15)
  );
  const spec = {
    scan_mode: String(state.spec['scan_mode'] || 'wechat'),
    visits: {
      task_count: clampInt(state.spec['visits.task_count'], 1, 20, 1),
      scan_count: { min: scanMin, max: scanMax },
      scan_once_ratio: ratio('visits.scan_once_ratio', 0.5),
    },
    dwell: { min_seconds: dwellMin, max_seconds: dwellMax },
    interval: { min_seconds: intervalMin, max_seconds: intervalMax },
    device: {
      android_ratio: ratio('device.android_ratio', 0.5),
      engine: String(state.spec['device.engine'] || 'auto'),
      random_device: bool('device.random_device'),
      no_edit_wechat_version: bool('device.no_edit_wechat_version'),
    },
    proxy: {
      normal: text('proxy.normal'),
      traffic: text('proxy.traffic'),
      traffic_ratio: ratio('proxy.traffic_ratio', 0),
      no_proxy: bool('proxy.no_proxy'),
      test_connectivity: bool('proxy.test_connectivity'),
    },
    browser: {
      headless: bool('browser.headless'),
      tag: text('browser.tag') || 'api',
      record_automation: bool('browser.record_automation'),
    },
    automation: {
      captcha: {
        enabled: bool('automation.captcha.enabled'),
        rate: ratio('automation.captcha.rate', 1),
      },
      simulate_click: {
        enabled: bool('automation.simulate_click.enabled'),
        rate: ratio('automation.simulate_click.rate', 1),
      },
    },
    output: {
      report: bool('output.report'),
      screenshots: bool('output.screenshots'),
      callback_url: text('output.callback_url'),
      include_user_agent: bool('output.include_user_agent'),
    },
    limits: {
      timeout_seconds: clampInt(state.spec['limits.timeout_seconds'], 60, 3600, 900),
      max_vision_calls: clampInt(state.spec['limits.max_vision_calls'], 0, 200, 20),
      allow_test_mode: bool('limits.allow_test_mode'),
    },
    dry_run: Boolean(opts.dry_run),
  };
  const targetUrl = text('target.url');
  if (targetUrl) spec.target = { url: targetUrl };
  return spec;
}

/** 目标/回调地址只接受 http(s)：与服务的 SSRF 规则保持一致的前端预检 */
function looksLikeHttpUrl(value) {
  return /^https?:\/\//i.test(value);
}

/**
 * 表单校验：返回 [{param, message}]，空数组表示可以提交。
 * 只挡「一定的错」（必填、越界、区间倒挂、URL 协议），不做服务端已经做得更好的深度校验。
 */
export function validateSpec() {
  const issues = [];
  const targetUrl = text('target.url');
  if (!targetUrl) {
    issues.push({ param: 'target.url', message: '目标地址必填：填写要访问的 http(s) 链接' });
  } else if (!looksLikeHttpUrl(targetUrl)) {
    issues.push({ param: 'target.url', message: '目标地址必须以 http:// 或 https:// 开头' });
  }
  const taskCount = toInt(state.spec['visits.task_count'], 1);
  if (taskCount < 1 || taskCount > 20) {
    issues.push({ param: 'visits.task_count', message: '轮数必须是 1-20 的整数' });
  }
  const scanMin = toInt(state.spec['visits.scan_count.min'], 1);
  const scanMax = toInt(state.spec['visits.scan_count.max'], 3);
  if (scanMin < 1 || scanMax > 20) {
    issues.push({ param: 'visits.scan_count', message: '扫码次数必须在 1-20 之间' });
  }
  if (scanMin > scanMax) {
    issues.push({ param: 'visits.scan_count', message: '扫码次数下限不能大于上限' });
  }
  const dwellMin = toInt(state.spec['dwell.min_seconds'], 8);
  const dwellMax = toInt(state.spec['dwell.max_seconds'], 20);
  if (dwellMin > dwellMax) {
    issues.push({ param: 'dwell', message: '停留下限不能大于上限' });
  }
  if (dwellMax > 600) {
    issues.push({ param: 'dwell', message: '停留上限不能超过 600 秒' });
  }
  const intervalMin = toInt(state.spec['interval.min_seconds'], 5);
  if (intervalMin > 600) {
    issues.push({ param: 'interval', message: '任务间隔不能超过 600 秒' });
  }
  const timeout = toInt(state.spec['limits.timeout_seconds'], 900);
  if (timeout < 60 || timeout > 3600) {
    issues.push({ param: 'limits.timeout_seconds', message: '单任务超时必须为 60-3600 秒' });
  }
  const vision = toInt(state.spec['limits.max_vision_calls'], 20);
  if (vision < 0 || vision > 200) {
    issues.push({ param: 'limits.max_vision_calls', message: '视觉预算必须为 0-200 次' });
  }
  const callback = text('output.callback_url');
  if (callback && !looksLikeHttpUrl(callback)) {
    issues.push({ param: 'output.callback_url', message: '回调 URL 必须以 http:// 或 https:// 开头' });
  }
  return issues;
}

/**
 * 创建轮询器：按 intervalMs 拉 GET /tasks/{id}，到终态回调 onDone 并停止。
 *
 * options:
 *   load(taskId) -> Promise<detail>   必填，视图注入（一般是 api.getJSON('/tasks/' + id)）
 *   onTick(detail)                    每次拿到的详情（含运行中）
 *   onDone(detail)                    终态详情
 *   onError(error)                    拉取失败（网络/401 等），此时也停止轮询
 *   intervalMs                        轮询间隔，默认 800ms
 */
export function createPoller(options) {
  const opts = options || {};
  const intervalMs = Number(opts.intervalMs) > 0 ? Number(opts.intervalMs) : 800;
  let timer = 0;
  let active = false;
  let currentId = '';

  function stop() {
    active = false;
    if (timer) {
      globalThis.clearTimeout(timer);
      timer = 0;
    }
  }

  async function tick() {
    if (!active) return;
    let detail = null;
    try {
      detail = await opts.load(currentId);
    } catch (error) {
      if (!active) return;
      stop();
      if (opts.onError) opts.onError(error);
      return;
    }
    if (!active) return;
    if (opts.onTick) opts.onTick(detail);
    const status = detail && detail.status ? String(detail.status) : '';
    if (TERMINAL_STATES.indexOf(status) >= 0) {
      stop();
      if (opts.onDone) opts.onDone(detail);
      return;
    }
    timer = globalThis.setTimeout(tick, intervalMs);
  }

  return {
    /** 开始轮询某个任务（会先停掉上一个） */
    start(taskId) {
      const next = String(taskId || '');
      if (!next) return;
      stop();
      currentId = next;
      active = true;
      tick();
    },
    /** 停止轮询（卸载视图、切任务、401 时都要调） */
    stop: stop,
    /** 是否正在轮询 */
    running() {
      return active;
    },
    /** 正在轮询的任务 ID */
    taskId() {
      return currentId;
    },
  };
}
