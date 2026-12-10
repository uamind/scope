/**
 * SCOPE WebUI · 实例观察台（T3 · 需求 §4.4 / §4.5 / §7）
 *
 * 一屏两段：
 * 1. 实例列表：创建 / 刷新 / 选中（深链 #/instances/{instance_id}）；
 * 2. 观察台：JPEG 帧 + 合成光标 + 动作时间线 + 设备 / CDP 元数据。
 *
 * 数据来源（§5 契约，backend-core 并行实现；真实端点不可用时自动回落到 mock）：
 *   GET    /instances                列表
 *   GET    /instances/{id}           详情
 *   POST   /instances                创建（§5.2 请求体）
 *   DELETE /instances/{id}?force=    关闭
 *   GET    /instances/{id}/cdp       取 ws / http 地址
 *   DELETE /instances/{id}/cursor    清除光标（P1；服务端没实现时只清本地）
 *   GET    /instances/{id}/events    SSE：status / frame / action / closed
 *
 * 纯逻辑（坐标换算、丢帧、去重、光标状态机、动作叙述）全部具名导出，
 * 浏览器与 node 都能直接 import：tests/test_ui_instances.py 用 node 跑这些函数，
 * 不需要 DOM，也不需要新增前端依赖或构建步骤。
 *
 * 视图契约见 router.js：export function mount(container, ctx) / unmount() / title。
 */
import * as api from '../api.js';
import {
  INSTANCE_CLOSED_EVENT,
  openInstanceEvents,
  parseInstanceFrame,
} from '../sse.js';

/** 视图标题（router 用它更新 document.title） */
export const title = '实例';

/** 合成光标尺寸：22×22 CSS px，热点在左上尖角（§7.2） */
export const CURSOR_SIZE = 22;

/** 光标移动时长（§7.3） */
export const MOVE_MS = 190;

/** 点击涟漪时长（§7.3） */
export const RIPPLE_MS = 550;

/** 动作标签存活时长（§7.3） */
export const LABEL_MS = 2200;

/** 动作标签最大宽度（§4.5 FR-5.8 / §7.2 气泡） */
export const LABEL_MAX_WIDTH = 280;

/** 标签文本截断长度（约 280px 宽度，超出省略） */
export const LABEL_MAX_CHARS = 48;

/** 帧队列上限：只保留最新（§4.4 FR-4.3 / §7.9） */
export const FRAME_QUEUE_LIMIT = 2;

/** 时间线最多保留的动作条数（与服务端 /actions 的 200 条对齐） */
export const ACTION_LIMIT = 200;

/** 来源前缀（§4.5 FR-5.8）：多客户端同时操作时能区分是谁动的 */
export const SOURCE_PREFIX = Object.freeze({
  ai: '[AI]',
  api: '[AI]',
  agent: '[AI]',
  manual: '[手动]',
  user: '[手动]',
  human: '[手动]',
  script: '[脚本]',
  cdp: '[脚本]',
  action: '[脚本]',
});

/** 滚动方向箭头（§7.4 滚动指示） */
const INDICATOR_ARROW = Object.freeze({ up: '↑', down: '↓', left: '←', right: '→' });

/** 实例状态 -> 文案与徽章配色（§5.3 状态机） */
const STATUS_META = Object.freeze({
  preparing: { text: '准备中', badge: 'badge--run' },
  ready: { text: '就绪', badge: 'badge--ok' },
  closing: { text: '关闭中', badge: 'badge--wait' },
  closed: { text: '已关闭', badge: 'badge--wait' },
  failed: { text: '失败', badge: 'badge--fail' },
  expired: { text: '已过期', badge: 'badge--wait' },
});

/** 观察台只对这些状态继续订阅事件流 */
const LIVE_STATUS = Object.freeze(['preparing', 'ready', 'closing']);

/**
 * 设备模式选项：与 libs/device_config.DEVICE_MODES 严格一致
 * （wechat / browser / qq / soul）。后端对其它取值返回 422 invalid_spec，
 * 所以这里既是下拉项，也是 buildCreateBody 的白名单。
 */
export const DEVICE_MODE_OPTIONS = Object.freeze([
  Object.freeze({ value: 'wechat', label: '微信（wechat）' }),
  Object.freeze({ value: 'browser', label: '浏览器（browser）' }),
  Object.freeze({ value: 'qq', label: 'QQ（qq）' }),
  Object.freeze({ value: 'soul', label: 'Soul（soul）' }),
]);

/** 把任意输入收敛到合法设备模式；未知值回落 wechat（与后端默认一致） */
export function deviceModeValue(raw) {
  const value = String(raw === undefined || raw === null ? '' : raw).trim().toLowerCase();
  for (let index = 0; index < DEVICE_MODE_OPTIONS.length; index += 1) {
    if (DEVICE_MODE_OPTIONS[index].value === value) return value;
  }
  return 'wechat';
}

/**
 * 资料模式（§4.1 FR-1.9，后端 Literal["ephemeral","persist"]）：
 * ephemeral=临时目录（默认，关闭即删）；persist=按设备键持久化，可复用登录态。
 */
export const PROFILE_MODES = Object.freeze(['ephemeral', 'persist']);

/** 资料模式说明：persist 要讲清「复用登录态 + 同一设备互斥」 */
export const PROFILE_HINTS = Object.freeze({
  ephemeral: 'ephemeral：临时资料目录，实例关闭即删除（默认）。',
  persist: 'persist：资料目录按设备键持久化（<data_dir>/instances/profiles/<device_key>/），复用登录态；'
    + '同一设备同一时刻只能有一个实例，被占用时创建返回 409 instance_conflict。',
});

/** page 模式的可见性代价（§4.5 FR-5.9 / §7.11） */
export const PAGE_MODE_HINT = 'page 模式会把光标 DOM 注入页面（有头窗口可见、截图含光标），'
  + '页面脚本可检测；指纹敏感场景请用 viewer。';

/** 把任意输入收敛到合法资料模式；未知值回落 ephemeral（与后端默认一致） */
export function profileValue(raw) {
  const value = String(raw === undefined || raw === null ? '' : raw).trim().toLowerCase();
  return value === 'persist' ? 'persist' : 'ephemeral';
}

/** mock 帧 / mock 动作共用的目标 id（模拟一个标签页） */
export const MOCK_TARGET_ID = 'A1B2';

/** mock 实例：真实端点还没落地时的演示数据（字段与 §5.3 一致） */
export const MOCK_INSTANCES = Object.freeze([
  Object.freeze({
    instance_id: 'ins_mock_a1b2c3',
    status: 'ready',
    engine: 'chromium',
    driver: 'nodriver',
    headless: true,
    device: {
      device_id: 'dev_wechat_android_0042',
      mode: 'wechat',
      model: 'PLS120',
      platform: 'Android',
      os_version: '16',
      viewport: { width: 393, height: 873, dpr: 2.75 },
      user_agent: 'Mozilla/5.0 (Linux; Android 16; PLS120) MicroMessenger/8.0.73',
    },
    profile: { mode: 'ephemeral', key: '' },
    // 后端 InstanceProxyView：只回是否配置 + 脱敏摘要，不回显 endpoint / 口令
    proxy: { configured: true, digest: 'socks5://127.0.0.1:1080#9f2a' },
    cdp: {
      mode: 'relay',
      http_url: 'http://127.0.0.1:8787/api/v1/instances/ins_mock_a1b2c3/cdp',
      discovery_url: 'http://127.0.0.1:8787/api/v1/instances/ins_mock_a1b2c3/cdp/t/tk_mock',
      ws_url: 'ws://127.0.0.1:8787/api/v1/instances/ins_mock_a1b2c3/cdp/ws?ticket=tk_mock&role=controller',
      protocol: '1.3',
      ticket_expires_at: '2026-11-26T10:22:03+08:00',
    },
    overlay: { mode: 'viewer', label: 'AI', show_input: false },
    clients: [
      { client_id: 'cli_mock_ai', role: 'controller', connected_at: '2026-11-26T10:12:05+08:00', user_agent: 'kunkun-mock' },
    ],
    stats: { frames: 42, actions: 7, messages_in: 12, messages_out: 9 },
    created_at: '2026-11-26T10:12:03+08:00',
    ready_at: '2026-11-26T10:12:06+08:00',
    last_active_at: '2026-11-26T10:12:09+08:00',
    expires_at: '2026-11-26T10:27:03+08:00',
  }),
  Object.freeze({
    instance_id: 'ins_mock_d4e5f6',
    status: 'preparing',
    engine: 'chromium',
    driver: 'nodriver',
    headless: true,
    device: {
      device_id: 'dev_browser_android_0007',
      mode: 'browser',
      model: 'V2284A',
      platform: 'Android',
      os_version: '15',
      viewport: { width: 412, height: 915, dpr: 2.625 },
      user_agent: 'Mozilla/5.0 (Linux; Android 15; V2284A)',
    },
    profile: { mode: 'ephemeral', key: '' },
    proxy: { configured: false, digest: null },
    cdp: { mode: 'relay', http_url: '', discovery_url: '', ws_url: '', protocol: '1.3', ticket_expires_at: '' },
    overlay: { mode: 'viewer', label: 'AI', show_input: false },
    clients: [],
    stats: { frames: 0, actions: 0, messages_in: 0, messages_out: 0 },
    created_at: '2026-11-26T10:13:41+08:00',
    ready_at: '',
    last_active_at: '2026-11-26T10:13:41+08:00',
    expires_at: '2026-11-26T10:28:41+08:00',
  }),
]);

/** mock 动作脚本：循环播放，用来手工验证光标 / 涟漪 / 标签 / 时间线 */
export const MOCK_ACTIONS = Object.freeze([
  Object.freeze({ kind: 'click', x: 120, y: 240, label: '点击登录' }),
  Object.freeze({ kind: 'type', length: 12, label: '填写手机号' }),
  Object.freeze({ kind: 'scroll', direction: 'down', delta_y: 480 }),
  Object.freeze({ kind: 'click', x: 196, y: 512, label: '提交' }),
  Object.freeze({ kind: 'navigate', url: 'https://example.com/landing' }),
  Object.freeze({ kind: 'evaluate', label: '读取结果' }),
]);

// ---------------------------------------------------------------------------
// 纯逻辑 0：设备模式、设备摘要、代理摘要（对齐 backend-core 的字段形状）
// ---------------------------------------------------------------------------

/**
 * 系统版本标签：按 platform 区分 Android / iOS，未知平台只显示版本号。
 * 后端 device.os_version 只是版本号（"16" / "18.2"），前缀不能写死 Android，
 * 否则 iPhone 记录会显示成 "Android 18.2"。
 */
export function osVersionLabel(platform, osVersion) {
  const version = String(osVersion === undefined || osVersion === null ? '' : osVersion).trim();
  if (!version) return '';
  const name = String(platform === undefined || platform === null ? '' : platform).trim();
  if (!name) return version;
  // 版本号里已经带平台名（"Android 16" / "iOS 18.2"）就直接用，避免 "Android Android 16"
  if (/^android\b/i.test(version) || /^ios\b/i.test(version)) return version;
  if (/ios|iphone|ipad/i.test(name)) return 'iOS ' + version;
  if (/android/i.test(name)) return 'Android ' + version;
  return name + ' ' + version;
}

/**
 * 设备摘要（§5.3 device）：机型 / 系统 / device_id。
 * 返回 {model, platform, osLabel, deviceId, summary}，summary 给观察台元数据栏。
 */
export function describeDevice(device) {
  const source = device && typeof device === 'object' ? device : {};
  const model = source.model ? String(source.model) : '';
  const platform = source.platform ? String(source.platform) : '';
  const osLabel = osVersionLabel(platform, source.os_version);
  const deviceId = source.device_id ? String(source.device_id) : '';
  const parts = [];
  if (model) parts.push(model);
  if (osLabel) parts.push(osLabel);
  else if (platform) parts.push(platform);
  if (deviceId) parts.push('(' + deviceId + ')');
  return {
    model: model,
    platform: platform,
    osLabel: osLabel,
    deviceId: deviceId,
    summary: parts.length ? parts.join(' / ') : '—',
  };
}

/**
 * 代理摘要：后端 InstanceProxyView 只有 {configured, digest}（脱敏，不回显 endpoint）。
 * configured=false 显示「直连」；configured=true 显示 digest。
 */
export function describeProxy(proxy) {
  const source = proxy && typeof proxy === 'object' ? proxy : {};
  if (!source.configured) return '直连';
  const digest = source.digest === undefined || source.digest === null
    ? ''
    : String(source.digest).trim();
  return digest || '已配置（摘要不可用）';
}

/**
 * 详情里持有 controller 的客户端（§5.3 clients / §4.2 FR-2.6）。
 * 只有 role=controller 的连接能输入；observer 只能旁观。
 */
export function leaseHolderClient(detail) {
  const clients = detail && Array.isArray(detail.clients) ? detail.clients : [];
  for (let index = 0; index < clients.length; index += 1) {
    const client = clients[index];
    if (client && String(client.role || '') === 'controller') return client;
  }
  return null;
}

/**
 * 租约徽章与提示（§4.2 FR-2.6）：
 * - owned：本页刚通过 POST /instances/{id}/lease 拿到 controller 租约（默认 60s）；
 * - held：详情 clients 里已有别人的 controller 连接，接管会 409 instance_lease_held；
 * - free：没人持有，可直接接管。
 * 返回 {state, text, hint}，state 同时写进徽章的 data-state 便于样式与测试。
 */
export function describeLease(lease, holder) {
  const source = lease && typeof lease === 'object' ? lease : null;
  const own = source && source.client_id && !source.released ? source : null;
  if (own) {
    return {
      state: 'owned',
      text: '本页持有租约 · 至 ' + formatClock(own.lease_expires_at),
      hint: '本页是 controller：输入或心跳会续租（默认 60s）；释放后其他客户端才能接管。',
    };
  }
  if (holder) {
    return {
      state: 'held',
      text: '租约 ' + String(holder.client_id || 'controller'),
      hint: '已有 controller：接管会返回 409 instance_lease_held（可稍后重试），'
        + '或改用 role=observer 旁观；observer 的输入方法会被策略拦截。',
    };
  }
  return {
    state: 'free',
    text: '租约空闲',
    hint: '当前没有 controller：可直接接管；observer 连接只能旁观，输入会被策略拦截。',
  };
}

// ---------------------------------------------------------------------------
// 纯逻辑 1：来源前缀与动作叙述
// ---------------------------------------------------------------------------

/** 动作来源 -> 前缀（未知来源按脚本处理：CDP 直连多半是脚本） */
export function sourcePrefix(source) {
  const key = String(source === undefined || source === null ? '' : source).trim().toLowerCase();
  return SOURCE_PREFIX[key] || '[脚本]';
}

/** 从 URL 取主机名做标签；取不到时退回原串（导航标签只显示域名，§4.5 FR-5.9） */
function urlHost(value) {
  const text = String(value === undefined || value === null ? '' : value);
  if (!text) return '页面';
  try {
    const parsed = new URL(text, 'http://placeholder.invalid');
    return parsed.host || text;
  } catch (error) {
    return text;
  }
}

/** 滚动方向：显式 direction 优先，否则按 delta 较大的一轴判断 */
function scrollDirection(action) {
  const named = String(action.direction || '').toLowerCase();
  if (['up', 'down', 'left', 'right'].indexOf(named) >= 0) return named;
  const dx = Number(action.delta_x || action.deltaX || 0) || 0;
  const dy = Number(action.delta_y || action.deltaY || 0) || 0;
  if (Math.abs(dy) >= Math.abs(dx) && dy !== 0) return dy > 0 ? 'down' : 'up';
  if (dx !== 0) return dx > 0 ? 'right' : 'left';
  return 'down';
}

/** 滚动距离（取绝对值，单位与 CDP 的 delta 一致） */
function scrollDistance(action) {
  const dx = Number(action.delta_x || action.deltaX || 0) || 0;
  const dy = Number(action.delta_y || action.deltaY || 0) || 0;
  const fallback = Number(action.distance) || 0;
  return Math.round(Math.max(Math.abs(dx), Math.abs(dy))) || Math.round(Math.abs(fallback));
}

/**
 * 把一条动作事件翻译成「视觉计划 + 时间线文案」（§7.4 动作 → 视觉映射）。
 *
 * 返回：
 *   {kind, source, prefix, x, y, hasPoint, label, at,
 *    text, line, ripple, standby, centerPulse, indicator}
 * 其中 text 只写动作叙述：输入类永远只报字数，不回显明文（FR-5.6）。
 */
export function describeAction(input) {
  const action = input && typeof input === 'object' ? input : {};
  const kind = String(action.kind || action.action || 'unknown').toLowerCase();
  const source = String(action.source || 'script').toLowerCase();
  const prefix = sourcePrefix(source);
  const hasX = action.x !== undefined && action.x !== null && action.x !== '';
  const hasY = action.y !== undefined && action.y !== null && action.y !== '';
  const rawX = Number(action.x);
  const rawY = Number(action.y);
  const hasPoint = hasX && hasY && Number.isFinite(rawX) && Number.isFinite(rawY);
  const x = hasPoint ? rawX : 0;
  const y = hasPoint ? rawY : 0;
  const label = action.label ? String(action.label) : '';
  const at = action.at ? String(action.at) : '';

  let text = kind;
  let ripple = false;
  let standby = false;
  let centerPulse = false;
  let indicator = null;

  if (kind === 'click' || kind === 'tap') {
    ripple = true;
    text = hasPoint ? '点击 (' + x + ', ' + y + ')' : '点击';
  } else if (kind === 'hover' || kind === 'move' || kind === 'mousemove') {
    text = hasPoint ? '悬停 (' + x + ', ' + y + ')' : '悬停';
  } else if (kind === 'drag') {
    ripple = true;
    text = hasPoint ? '拖拽到 (' + x + ', ' + y + ')' : '拖拽';
  } else if (kind === 'scroll' || kind === 'wheel') {
    const dir = scrollDirection(action);
    const distance = scrollDistance(action);
    indicator = { dir: dir, distance: distance };
    text = { up: '向上滚动', down: '向下滚动', left: '向左滚动', right: '向右滚动' }[dir] + ' ' + distance;
  } else if (kind === 'key' || kind === 'press' || kind === 'keydown') {
    text = '按键 ' + String(action.key || '—');
  } else if (kind === 'type' || kind === 'insert_text' || kind === 'inserttext' || kind === 'fill') {
    const explicit = Number(action.length);
    const length = Number.isFinite(explicit) && action.length !== null && action.length !== undefined
      ? explicit
      : String(action.text || '').length || Number(action.text_length) || 0;
    text = '输入 ' + Math.max(0, length) + ' 个字符';
  } else if (kind === 'navigate' || kind === 'goto' || kind === 'open') {
    standby = true;
    text = '打开 ' + urlHost(action.url || action.target_url || '');
  } else if (kind === 'evaluate' || kind === 'script' || kind === 'runtime.evaluate') {
    centerPulse = true;
    text = '执行脚本';
  } else if (kind === 'activate_target' || kind === 'switch_target' || kind === 'activatetarget' || kind === 'switchtarget') {
    text = '切换标签';
  } else if (kind === 'close' || kind === 'closed') {
    text = '关闭实例';
  }

  const line = prefix + ' ' + text + (label && label !== text ? ' ' + label : '');
  return {
    kind: kind,
    source: source,
    prefix: prefix,
    x: x,
    y: y,
    hasPoint: hasPoint,
    label: label,
    at: at,
    text: text,
    line: line,
    ripple: ripple,
    standby: standby,
    centerPulse: centerPulse,
    indicator: indicator,
  };
}

// ---------------------------------------------------------------------------
// 纯逻辑 2：坐标换算（§7.8）
//   frameX = cssX / viewportCssWidth  * frameNaturalWidth
//   frameY = cssY / viewportCssHeight * frameNaturalHeight
// 显示位置再把帧自然坐标按「渲染尺寸 / 自然尺寸」缩一次。
// ---------------------------------------------------------------------------

/** 兼容归一化帧（parseInstanceFrame 的输出）与原始帧 payload */
export function normalizeFrameMeta(meta) {
  const source = meta && typeof meta === 'object' ? meta : {};
  const width = Number(source.width) > 0 ? Number(source.width) : 0;
  const height = Number(source.height) > 0 ? Number(source.height) : 0;
  const deviceWidth = Number(source.viewportWidth) > 0 ? Number(source.viewportWidth) : Number(source.device_width);
  const deviceHeight = Number(source.viewportHeight) > 0 ? Number(source.viewportHeight) : Number(source.device_height);
  const dpr = Number(source.dpr) > 0 ? Number(source.dpr) : Number(source.page_scale_factor);
  const targetId = source.targetId || source.target_id || '';
  return {
    width: width,
    height: height,
    viewportWidth: deviceWidth > 0 ? deviceWidth : width,
    viewportHeight: deviceHeight > 0 ? deviceHeight : height,
    dpr: dpr > 0 ? dpr : 1,
    scrollX: Number(source.scrollX || source.scroll_offset_x) || 0,
    scrollY: Number(source.scrollY || source.scroll_offset_y) || 0,
    targetId: targetId ? String(targetId) : '',
  };
}

/** 视口 CSS 坐标 -> 帧自然像素坐标（滚动偏移不参与：视口坐标本身不随滚动变化） */
export function viewportToFramePoint(x, y, meta) {
  const frame = normalizeFrameMeta(meta);
  const cssX = Number(x);
  const cssY = Number(y);
  const safeX = Number.isFinite(cssX) ? cssX : 0;
  const safeY = Number.isFinite(cssY) ? cssY : 0;
  if (!frame.viewportWidth || !frame.viewportHeight || !frame.width || !frame.height) {
    return { x: safeX, y: safeY };
  }
  return {
    x: (safeX / frame.viewportWidth) * frame.width,
    y: (safeY / frame.viewportHeight) * frame.height,
  };
}

/** 帧自然像素坐标 -> 观察台里 <img> 的 CSS 坐标（按渲染尺寸等比缩放） */
export function frameToDisplayPoint(point, meta, display) {
  const frame = normalizeFrameMeta(meta);
  const displayWidth = Number(display && display.width) > 0 ? Number(display.width) : frame.width;
  const displayHeight = Number(display && display.height) > 0 ? Number(display.height) : frame.height;
  const px = Number(point && point.x);
  const py = Number(point && point.y);
  if (!frame.width || !frame.height) return { x: Number(px) || 0, y: Number(py) || 0 };
  return {
    x: ((Number.isFinite(px) ? px : 0) / frame.width) * displayWidth,
    y: ((Number.isFinite(py) ? py : 0) / frame.height) * displayHeight,
  };
}

/** 视口 CSS 坐标一步到位映射到观察台的显示坐标 */
export function projectViewportPoint(point, meta, display) {
  const frame = viewportToFramePoint(point && point.x, point && point.y, meta);
  return frameToDisplayPoint(frame, meta, display);
}

/**
 * 动作 -> 观察台显示坐标：click/drag/hover 用事件坐标；evaluate 用视口中心；
 * navigate 回左上待命；纯滚动不移动光标（返回 null，只出方向指示）。
 */
export function projectActionPoint(action, meta, display) {
  const described = describeAction(action);
  if (described.standby) return projectViewportPoint({ x: 0, y: 0 }, meta, display);
  if (described.hasPoint) return projectViewportPoint({ x: described.x, y: described.y }, meta, display);
  if (described.centerPulse) {
    const frame = normalizeFrameMeta(meta);
    return projectViewportPoint(
      { x: frame.viewportWidth / 2, y: frame.viewportHeight / 2 },
      meta,
      display
    );
  }
  return null;
}

// ---------------------------------------------------------------------------
// 纯逻辑 3：去重、丢帧、光标状态机
// ---------------------------------------------------------------------------

/** seq 去重器：无 seq（=0）的事件永远放行（帧走这条），重复 seq 丢弃 */
export function createSeqTracker() {
  let last = 0;
  return {
    accept(seq) {
      const value = Number(seq);
      if (!Number.isFinite(value) || value <= 0) return true;
      if (value <= last) return false;
      last = value;
      return true;
    },
    last() {
      return last;
    },
    reset() {
      last = 0;
    },
  };
}

/** 帧队列：最多 limit 帧，超出丢最旧（§4.4 背压：只保留最新） */
export function pushFrame(queue, frame, limit) {
  const size = Number(limit) > 0 ? Number(limit) : FRAME_QUEUE_LIMIT;
  const next = Array.isArray(queue) ? queue.slice() : [];
  if (frame) next.push(frame);
  while (next.length > size) next.shift();
  return next;
}

/** 取队列里最新的一帧（没有则 null） */
export function latestFrame(queue) {
  if (!Array.isArray(queue) || !queue.length) return null;
  return queue[queue.length - 1];
}

/**
 * 观察台光标状态机（纯逻辑，不碰 DOM、不碰时间）。
 *
 * - applyFrame(frame)：目标切换时清空上一目标的光标（§7.8）；
 * - applyAction(action)：返回视觉计划，调用方负责移动 / 涟漪 / 标签；
 *   同位置同文案的重复动作返回 {deduped:true}，不重绘（FR-5.2 不抖动）；
 * - clear(reason)：清空 + generation+1，卸载与「清除光标」共用。
 */
export function createViewerModel(options) {
  const opts = options || {};
  let targetId = String(opts.targetId || '');
  let cursor = { visible: false, x: 0, y: 0 };
  let label = { visible: false, text: '', prefix: '', source: '' };
  let indicator = null;
  let lastKey = '';
  let generation = 0;

  function snapshot() {
    return {
      targetId: targetId,
      generation: generation,
      cursor: { visible: cursor.visible, x: cursor.x, y: cursor.y },
      label: {
        visible: label.visible,
        text: label.text,
        prefix: label.prefix,
        source: label.source,
      },
      indicator: indicator ? { dir: indicator.dir, distance: indicator.distance } : null,
    };
  }

  function clear(reason) {
    cursor = { visible: false, x: 0, y: 0 };
    label = { visible: false, text: '', prefix: '', source: '' };
    indicator = null;
    lastKey = '';
    generation += 1;
    const result = snapshot();
    result.reason = String(reason || 'clear');
    return result;
  }

  function applyFrame(frame) {
    const next = frame && (frame.targetId || frame.target_id) ? String(frame.targetId || frame.target_id) : '';
    if (next && targetId && next !== targetId) {
      targetId = next;
      clear('target_switch');
      return { cleared: true, reason: 'target_switch', targetId: targetId };
    }
    if (next && !targetId) targetId = next;
    return null;
  }

  function applyAction(action) {
    const described = describeAction(action);
    const key = [described.kind, described.x, described.y, described.text, described.label].join('|');
    if (key === lastKey && !described.standby) {
      return { deduped: true, move: null, ripple: null, centerPulse: false, label: null, indicator: null };
    }
    lastKey = key;

    if (described.standby) {
      cursor = { visible: true, x: 0, y: 0 };
      indicator = null;
    } else if (described.hasPoint) {
      cursor = { visible: true, x: described.x, y: described.y };
    }

    label = {
      visible: true,
      text: described.text,
      prefix: described.prefix,
      source: described.source,
    };
    indicator = described.indicator
      ? { dir: described.indicator.dir, distance: described.indicator.distance }
      : null;

    return {
      deduped: false,
      move: described.standby || described.hasPoint ? { x: cursor.x, y: cursor.y } : null,
      ripple: described.ripple && described.hasPoint ? { x: described.x, y: described.y } : null,
      centerPulse: Boolean(described.centerPulse),
      label: {
        text: described.text,
        prefix: described.prefix,
        source: described.source,
        line: described.line,
      },
      indicator: indicator ? { dir: indicator.dir, distance: indicator.distance } : null,
    };
  }

  return {
    applyFrame: applyFrame,
    applyAction: applyAction,
    clear: clear,
    snapshot: snapshot,
    generation: function () {
      return generation;
    },
  };
}

/** 动效参数表：prefers-reduced-motion 下位移与涟漪动画关闭（§7.10） */
export function motionProfile(reduced) {
  const off = Boolean(reduced);
  return {
    reduced: off,
    animate: !off,
    moveMs: off ? 0 : MOVE_MS,
    rippleMs: RIPPLE_MS,
    labelMs: LABEL_MS,
  };
}

/** 读系统偏好：不支持 matchMedia 的环境（node / 老浏览器）按「不降级」处理 */
export function prefersReducedMotion() {
  try {
    if (typeof globalThis.matchMedia !== 'function') return false;
    return Boolean(globalThis.matchMedia('(prefers-reduced-motion: reduce)').matches);
  } catch (error) {
    return false;
  }
}

// ---------------------------------------------------------------------------
// mock：本地生成 JPEG 帧（canvas）与循环动作，手工验收不依赖后端
// ---------------------------------------------------------------------------

/** 读设计令牌；取不到时给中性灰兜底（只用于 mock 画布） */
function readToken(name, fallback) {
  try {
    if (typeof getComputedStyle !== 'function' || typeof document === 'undefined') return fallback;
    const value = getComputedStyle(document.documentElement).getPropertyValue(name);
    return value && value.trim() ? value.trim() : fallback;
  } catch (error) {
    return fallback;
  }
}

/**
 * 生成一帧 mock JPEG（393×873，与 mock 设备视口一致）。
 * 返回与 §5.6 instance.frame payload 同形的对象，调用方走同一条归一化路径。
 */
export function makeMockFrame(step) {
  if (typeof document === 'undefined' || typeof document.createElement !== 'function') return null;
  const width = 393;
  const height = 873;
  const canvas = document.createElement('canvas');
  canvas.width = width;
  canvas.height = height;
  const ctx = canvas.getContext ? canvas.getContext('2d') : null;
  if (!ctx) return null;
  const bg = readToken('--bg-base', '#0b0e14');
  const surface = readToken('--bg-elevated', '#141a24');
  const text = readToken('--text-primary', '#d7dce6');
  const accent = readToken('--primary', '#2f6fe0');
  const muted = readToken('--text-weak', '#7f8a9d');

  ctx.fillStyle = bg;
  ctx.fillRect(0, 0, width, height);
  ctx.fillStyle = surface;
  ctx.fillRect(24, 96, width - 48, 220);
  ctx.fillStyle = accent;
  ctx.fillRect(24, 356, width - 48, 44);
  ctx.fillStyle = surface;
  ctx.fillRect(24, 440, width - 48, 120);
  ctx.fillStyle = text;
  ctx.font = '600 18px sans-serif';
  ctx.fillText('SCOPE mock frame', 40, 140);
  ctx.fillStyle = muted;
  ctx.font = '14px sans-serif';
  ctx.fillText('step ' + String(step || 0) + ' · 393×873 @2.75', 40, 168);
  ctx.fillText('观察台合成光标：demo', 40, 470);

  const dataUrl = canvas.toDataURL('image/jpeg', 0.6);
  const comma = dataUrl.indexOf(',');
  return {
    target_id: MOCK_TARGET_ID,
    format: 'jpeg',
    width: width,
    height: height,
    device_width: width,
    device_height: height,
    page_scale_factor: 2.75,
    scroll_offset_x: 0,
    scroll_offset_y: 0,
    data: comma >= 0 ? dataUrl.slice(comma + 1) : '',
  };
}

// ---------------------------------------------------------------------------
// 视图挂载
// ---------------------------------------------------------------------------

/** 卸载回调（router 切走时调用） */
let cleanup = null;

/**
 * 挂载实例观察台。
 * ctx = { api, route, params, navigate, setStatus, refreshStatus }
 * params[0] 支持深链 #/instances/{instance_id}。
 */
export function mount(container, ctx) {
  const state = {
    items: [],
    selectedId: '',
    detail: null,
    frames: [],
    frame: null,
    frameCount: 0,
    stream: null,
    streamState: 'idle',
    streamMode: 'sse',
    lease: null,
    leaseBusy: '',
    // 租约按 client_id 归属：一次挂载固定一个，申请/释放必须传同一个
    leaseClientId: 'cli_ui_' + Math.random().toString(36).slice(2, 10),
    actions: [],
    seq: createSeqTracker(),
    model: createViewerModel(),
    cursorPoint: null,
    mock: false,
    mockTimer: 0,
    mockStep: 0,
    mockSeq: 0,
    raf: 0,
    rafIsTimeout: false,
    labelTimer: 0,
    rippleTimer: 0,
    copyTimer: 0,
    resizeObserver: null,
    motionQuery: null,
    closedSeen: false,
    busy: '',
  };

  const root = document.createElement('div');
  root.className = 'stack instances-view';
  root.dataset.view = 'instances';
  root.innerHTML = buildMarkup();
  container.appendChild(root);

  const els = collect(root);
  const listeners = [];
  const apiClient = ctx && ctx.api ? ctx.api : api;
  const openedFromRoute = ctx && ctx.params && ctx.params[0] ? String(ctx.params[0]) : '';
  let motion = motionProfile(prefersReducedMotion());

  function on(element, type, handler) {
    if (!element) return;
    element.addEventListener(type, handler);
    listeners.push([element, type, handler]);
  }

  // ------------------------------------------------------------ 列表 ----

  function setDataSource(kind) {
    if (!els.dataSource) return;
    if (kind === 'mock') {
      els.dataSource.className = 'badge badge--wait';
      els.dataSource.dataset.source = 'mock';
      els.dataSource.textContent = '数据源 mock';
      return;
    }
    if (kind === 'api') {
      els.dataSource.className = 'badge badge--ok';
      els.dataSource.dataset.source = 'api';
      els.dataSource.textContent = '数据源 API';
      return;
    }
    els.dataSource.className = 'badge badge--wait';
    els.dataSource.dataset.source = 'unknown';
    els.dataSource.textContent = '数据源 —';
  }

  /** 端点还没实现 / 服务没起来：回落到 mock，保证观察台永远能打开 */
  function isMissingEndpoint(error) {
    if (!error) return true;
    if (error.status === 0) return true;
    if (error.status === 404) return true;
    if (error.errCode === 'not_found' || error.errCode === 'network_error') return true;
    return false;
  }

  function useMockList() {
    state.mock = true;
    state.items = MOCK_INSTANCES.slice();
    setDataSource('mock');
    renderRows();
  }

  async function loadList() {
    els.formError.hidden = true;
    try {
      const data = await apiClient.getJSON('/instances', { query: { limit: 50 } });
      const items = data && Array.isArray(data.items) ? data.items : [];
      state.mock = false;
      state.items = items;
      setDataSource('api');
      renderRows();
      return items;
    } catch (error) {
      if (isMissingEndpoint(error)) {
        useMockList();
        return state.items;
      }
      renderApiError(error);
      return null;
    }
  }

  function renderRows() {
    if (!els.rows) return;
    if (!state.items.length) {
      els.rows.innerHTML = [
        '<tr><td colspan="7"><div class="table__empty">还没有实例：点「创建实例」起一个，或打开「演示数据」看观察台</div></td></tr>',
      ].join('');
    } else {
      els.rows.innerHTML = state.items.map(renderRow).join('');
    }
    if (els.listMeta) {
      els.listMeta.textContent = '共 ' + state.items.length + ' 个' + (state.mock ? '（mock）' : '');
    }
  }

  function renderRow(item) {
    const meta = STATUS_META[item.status] || { text: item.status || '未知', badge: 'badge--wait' };
    const device = item.device || {};
    const viewport = device.viewport || {};
    const viewportText = viewport.width && viewport.height
      ? viewport.width + '×' + viewport.height + (viewport.dpr ? ' @' + viewport.dpr : '')
      : '—';
    const clients = Array.isArray(item.clients) ? item.clients : [];
    const selected = item.instance_id === state.selectedId;
    return [
      '<tr data-instance-id="' + escapeHtml(item.instance_id) + '" tabindex="0"',
      selected ? ' aria-selected="true" class="is-selected"' : ' aria-selected="false"',
      '>',
      '<td class="numeric">' + escapeHtml(item.instance_id || '—') + '</td>',
      '<td><span class="badge ' + meta.badge + '">' + escapeHtml(meta.text) + '</span></td>',
      '<td>' + escapeHtml([device.model || '', device.platform || '', device.os_version || ''].filter(Boolean).join(' / ') || '—') + '</td>',
      '<td class="numeric">' + escapeHtml(viewportText) + '</td>',
      '<td>' + escapeHtml(((item.overlay && item.overlay.mode) || 'viewer')) + '</td>',
      '<td class="numeric">' + escapeHtml(formatTime(item.created_at)) + '</td>',
      '<td class="numeric">' + escapeHtml(String(clients.length)) + '</td>',
      '</tr>',
    ].join('');
  }

  // ------------------------------------------------------------ 详情 ----

  function showDetail(visible) {
    if (!els.detail) return;
    els.detail.hidden = !visible;
  }

  async function openDetail(instanceId) {
    const id = String(instanceId || '');
    if (!id) return;
    stopStream();
    stopMockFeed();
    state.selectedId = id;
    state.detail = null;
    state.frames = [];
    state.frame = null;
    state.frameCount = 0;
    state.actions = [];
    state.cursorPoint = null;
    state.closedSeen = false;
    state.lease = null;
    state.leaseBusy = '';
    state.seq.reset();
    state.model = createViewerModel();
    if (els.frame) {
      els.frame.hidden = true;
      els.frame.removeAttribute('src');
    }
    if (els.empty) els.empty.hidden = false;
    resetViewerDom();
    showDetail(true);
    renderRows();
    renderMeta();
    renderTimeline();
    setNotice('');
    renderStatus('preparing');

    const detail = await loadDetail(id);
    if (state.selectedId !== id) return;
    if (state.mock || !detail) {
      startMockFeed();
      return;
    }
    startStream(id);
  }

  async function loadDetail(instanceId) {
    if (state.mock) {
      const found = findMock(instanceId);
      state.detail = found;
      renderMeta();
      renderStatus(found.status, found.overlay && found.overlay.mode);
      return found;
    }
    try {
      const detail = await apiClient.getJSON('/instances/' + encodeURIComponent(instanceId));
      if (state.selectedId !== instanceId) return null;
      state.detail = detail;
      renderMeta();
      renderStatus(detail && detail.status, detail && detail.overlay && detail.overlay.mode);
      return detail;
    } catch (error) {
      if (isMissingEndpoint(error)) {
        useMockList();
        const found = findMock(instanceId);
        state.detail = found;
        renderMeta();
        return found;
      }
      renderApiError(error);
      return null;
    }
  }

  /** mock 详情查找：先看本页列表（含刚创建的），再回落到内置演示实例 */
  function findMock(instanceId) {
    const merged = state.items.concat(MOCK_INSTANCES);
    for (let index = 0; index < merged.length; index += 1) {
      if (merged[index] && merged[index].instance_id === instanceId) return merged[index];
    }
    return state.items[0] || MOCK_INSTANCES[0];
  }

  function renderStatus(status, overlayMode) {
    if (els.detailStatus) {
      const meta = STATUS_META[status] || { text: status || '未知', badge: 'badge--wait' };
      els.detailStatus.className = 'badge ' + meta.badge;
      els.detailStatus.textContent = meta.text;
    }
    if (els.detailController) {
      const holder = leaseHolderClient(state.detail);
      els.detailController.className = 'badge ' + (holder ? 'badge--run' : 'badge--wait');
      els.detailController.textContent = holder ? 'AI 控制中' : '观察';
    }
    const mode = String(overlayMode || (state.detail && state.detail.overlay && state.detail.overlay.mode) || 'viewer');
    if (els.viewer) {
      els.viewer.dataset.overlayMode = mode;
      els.viewer.hidden = mode === 'off';
    }
    if (els.detailId && state.detail) els.detailId.textContent = state.detail.instance_id || state.selectedId;
    updateOverlayHint(mode);
    renderLease();
  }

  /** 资料模式提示（创建表单）：persist 讲清登录态复用与同设备互斥 */
  function updateProfileHint() {
    const value = profileValue(els.profile ? els.profile.value : '');
    if (els.profile) els.profile.dataset.profile = value;
    if (els.profileHint) els.profileHint.textContent = PROFILE_HINTS[value] || PROFILE_HINTS.ephemeral;
  }

  /** page 模式「可被页面检测」提示：表单侧与详情侧各一份（§4.5 FR-5.9） */
  function updateOverlayHint(formMode) {
    const value = String(formMode || (els.overlayMode ? els.overlayMode.value : '') || 'viewer');
    if (els.overlayHint) {
      els.overlayHint.hidden = value !== 'page';
      els.overlayHint.textContent = value === 'page' ? PAGE_MODE_HINT : '';
    }
    if (els.detailOverlayHint) {
      const detailMode = String((state.detail && state.detail.overlay && state.detail.overlay.mode) || 'viewer');
      els.detailOverlayHint.hidden = detailMode !== 'page';
      els.detailOverlayHint.textContent = detailMode === 'page' ? PAGE_MODE_HINT : '';
    }
  }

  /** 租约徽章 / 提示 / 按钮可用性（§4.2 FR-2.6） */
  function renderLease() {
    const holder = leaseHolderClient(state.detail);
    const described = describeLease(state.lease, holder);
    if (els.leaseBadge) {
      const badge = described.state === 'owned'
        ? 'badge--ok'
        : (described.state === 'held' ? 'badge--run' : 'badge--wait');
      els.leaseBadge.className = 'badge ' + badge;
      els.leaseBadge.dataset.state = described.state;
      els.leaseBadge.textContent = described.text;
    }
    if (els.leaseHint) els.leaseHint.textContent = described.hint;
    if (els.leaseAcquire) els.leaseAcquire.disabled = Boolean(state.leaseBusy);
    if (els.leaseRelease) els.leaseRelease.disabled = Boolean(state.leaseBusy);
  }

  function renderMeta() {
    const detail = state.detail;
    if (!detail) {
      ['metaDevice', 'metaViewport', 'metaProxy', 'metaFrame', 'metaActions', 'metaClients'].forEach(function (key) {
        if (els[key]) els[key].textContent = '—';
      });
      return;
    }
    const device = detail.device || {};
    const viewport = device.viewport || {};
    if (els.detailId) els.detailId.textContent = detail.instance_id || state.selectedId;
    if (els.metaDevice) els.metaDevice.textContent = describeDevice(device).summary;
    if (els.metaViewport) {
      els.metaViewport.textContent = viewport.width && viewport.height
        ? viewport.width + '×' + viewport.height + ' @' + (viewport.dpr || 1)
        : '—';
    }
    if (els.metaProxy) els.metaProxy.textContent = describeProxy(detail.proxy);
    if (els.metaFrame) {
      const stats = detail.stats || {};
      const frames = Math.max(Number(stats.frames) || 0, state.frameCount);
      const current = state.frame;
      els.metaFrame.textContent = current
        ? frames + ' 帧 · ' + current.width + '×' + current.height + ' · ' + Math.max(1, Math.round(current.bytes / 1024)) + 'KB'
        : frames + ' 帧';
    }
    if (els.metaActions) {
      const stats = detail.stats || {};
      els.metaActions.textContent = Math.max(Number(stats.actions) || 0, state.actions.length) + ' 条';
    }
    if (els.metaClients) {
      const clients = Array.isArray(detail.clients) ? detail.clients : [];
      els.metaClients.textContent = clients.length
        ? clients.map(function (client) {
          return (client.role || 'observer') + ':' + (client.client_id || '—');
        }).join(' / ')
        : '无';
    }
  }

  function setNotice(text) {
    if (!els.notice) return;
    els.notice.textContent = String(text || '');
  }

  function renderApiError(error) {
    if (!els.formError) return;
    const text = error && error.actionText
      ? error.actionText
      : '请求失败：' + String(error && error.message ? error.message : error);
    els.formError.hidden = false;
    els.formError.textContent = text;
  }

  // ------------------------------------------------------------ 帧流 ----

  function requestFrame(callback) {
    if (typeof requestAnimationFrame === 'function') {
      state.rafIsTimeout = false;
      return requestAnimationFrame(callback);
    }
    state.rafIsTimeout = true;
    return globalThis.setTimeout(callback, 16);
  }

  function cancelFrame(handle) {
    if (!handle) return;
    if (state.rafIsTimeout) globalThis.clearTimeout(handle);
    else if (typeof cancelAnimationFrame === 'function') cancelAnimationFrame(handle);
  }

  function scheduleRenderFrame() {
    if (state.raf) return;
    state.raf = requestFrame(flushFrame);
  }

  /** 每帧只渲染最新的一帧（队列上限 2，超出丢旧；rAF 合并同一时间片的多次到达） */
  function flushFrame() {
    state.raf = 0;
    const frame = latestFrame(state.frames);
    state.frames = [];
    if (!frame) return;
    const cleared = state.model.applyFrame(frame);
    if (cleared) resetViewerDom();
    state.frame = frame;
    state.frameCount += 1;
    if (els.frame && frame.dataUrl) {
      els.frame.src = frame.dataUrl;
      els.frame.hidden = false;
    }
    if (els.empty) els.empty.hidden = true;
    renderMeta();
  }

  function enqueueFrame(frame) {
    if (!frame) return;
    state.frames = pushFrame(state.frames, frame, FRAME_QUEUE_LIMIT);
    scheduleRenderFrame();
  }

  function startStream(instanceId) {
    stopStream();
    // SSE 优先；连续失败由 sse.js 自动降级为 1.5s JSON 轮询（§4.4 FR-4.2）
    state.stream = openInstanceEvents({
      instanceId: instanceId,
      onFrame: function (frame) {
        if (state.selectedId !== instanceId) return;
        enqueueFrame(frame);
      },
      onEvent: function (event) {
        if (state.selectedId !== instanceId) return;
        if (!state.seq.accept(event.seq)) return; // 兜底去重：sse 层已按 seq 去重
        if (event.type === INSTANCE_CLOSED_EVENT) {
          handleClosed(event);
          return;
        }
        if (event.type === 'instance.status') {
          const status = event.data && event.data.status ? String(event.data.status) : '';
          renderStatus(status);
          if (!isLiveStatus(status)) stopStream();
          return;
        }
        if (event.type === 'instance.action') {
          handleAction(event.data && typeof event.data === 'object' ? event.data : {});
        }
      },
      onClosed: function (event) {
        if (state.selectedId !== instanceId) return;
        handleClosed(event);
      },
      onStatus: function (status) {
        if (state.selectedId !== instanceId) return;
        if (status && status.mode) state.streamMode = String(status.mode);
        renderStreamStatus(status);
      },
    });
  }

  function stopStream() {
    if (!state.stream) return;
    try {
      state.stream.close();
    } catch (error) {
      /* 关闭失败不影响后续流程 */
    }
    state.stream = null;
  }

  function isLiveStatus(status) {
    return LIVE_STATUS.indexOf(String(status || '')) >= 0;
  }

  function renderStreamStatus(status) {
    const name = status && status.state ? String(status.state) : 'idle';
    state.streamState = name;
    if (!els.streamStatus) return;
    const map = {
      idle: ['badge--wait', '未连接'],
      connecting: ['badge--wait', '连接中…'],
      open: ['badge--ok', '实时连接中'],
      reconnecting: ['badge--wait', '断线重连中…'],
      fallback: ['badge--wait', '轮询兜底'],
      closed: ['badge--wait', '已结束'],
      error: ['badge--fail', '事件流中断'],
    };
    let meta = map[name] || map.idle;
    const polling = name === 'fallback' || (name === 'open' && (status && status.mode === 'json' || state.streamMode === 'json'));
    if (polling) {
      const interval = Number(status && status.intervalMs);
      meta = ['badge--wait', '轮询兜底' + (Number.isFinite(interval) && interval > 0 ? ' · ' + Math.round(interval) + 'ms' : '')];
      state.streamMode = 'json';
    }
    els.streamStatus.className = 'badge ' + meta[0];
    els.streamStatus.dataset.state = polling && name === 'open' ? 'fallback' : name;
    els.streamStatus.textContent = meta[1];
  }

  function handleClosed(event) {
    // onEvent 与 onClosed 都会走到这里：只处理第一次
    if (state.closedSeen) return;
    state.closedSeen = true;
    const reason = event && event.data && event.data.reason ? String(event.data.reason) : 'closed';
    renderStatus('closed');
    renderStreamStatus({ state: 'closed' });
    setNotice('实例已关闭：' + reason);
    stopStream();
    resetViewerDom();
    state.detail = Object.assign({}, state.detail || {}, { status: 'closed' });
    renderMeta();
  }

  // -------------------------------------------------------- 光标 / 时间线 ----

  function displaySize() {
    const img = els.frame;
    if (!img) return null;
    const width = img.clientWidth || 0;
    const height = img.clientHeight || 0;
    if (width > 0 && height > 0) return { width: width, height: height };
    return null;
  }

  /** 没有帧时用设备视口兜底：此时帧自然尺寸 = 视口尺寸，等于 1:1 */
  function currentMeta() {
    if (state.frame) return state.frame;
    const viewport = state.detail && state.detail.device && state.detail.device.viewport;
    if (!viewport || !viewport.width || !viewport.height) return null;
    return {
      width: viewport.width,
      height: viewport.height,
      viewportWidth: viewport.width,
      viewportHeight: viewport.height,
      dpr: viewport.dpr || 1,
    };
  }

  function round(value) {
    return Math.round(Number(value) || 0);
  }

  function placeCursor(viewportPoint) {
    const meta = currentMeta();
    const display = displaySize();
    if (!meta || !display || !els.cursor) return;
    const point = projectViewportPoint(viewportPoint, meta, display);
    els.cursor.style.transform = 'translate3d(' + round(point.x) + 'px, ' + round(point.y) + 'px, 0)';
    els.cursor.hidden = false;
    els.cursor.classList.add('is-visible');
    positionLabel(viewportPoint);
  }

  function positionLabel(viewportPoint) {
    const meta = currentMeta();
    const display = displaySize();
    if (!meta || !display || !els.label) return;
    const point = projectViewportPoint(viewportPoint, meta, display);
    els.label.style.left = round(point.x + CURSOR_SIZE * 0.7) + 'px';
    els.label.style.top = round(point.y + CURSOR_SIZE * 0.75) + 'px';
  }

  function restartAnimation(element, className) {
    if (!element) return;
    element.classList.remove(className);
    // 读一次 offsetWidth 强制重排：连续两次点击也能重放动画
    void element.offsetWidth;
    element.classList.add(className);
  }

  function pulseRipple(viewportPoint) {
    const meta = currentMeta();
    const display = displaySize();
    if (!meta || !display || !els.ripple) return;
    const point = projectViewportPoint(viewportPoint, meta, display);
    els.ripple.style.left = round(point.x) + 'px';
    els.ripple.style.top = round(point.y) + 'px';
    els.ripple.hidden = false;
    if (motion.animate) restartAnimation(els.ripple, 'is-active');
    else els.ripple.classList.add('is-static');
    if (state.rippleTimer) globalThis.clearTimeout(state.rippleTimer);
    state.rippleTimer = globalThis.setTimeout(function () {
      state.rippleTimer = 0;
      if (!els.ripple) return;
      els.ripple.classList.remove('is-active');
      els.ripple.classList.remove('is-static');
      els.ripple.hidden = true;
    }, motion.rippleMs);
  }

  function showLabel(text) {
    if (!els.label) return;
    els.label.textContent = truncate(text, LABEL_MAX_CHARS);
    els.label.title = String(text || '');
    els.label.style.maxWidth = LABEL_MAX_WIDTH + 'px';
    els.label.hidden = false;
    if (motion.animate) restartAnimation(els.label, 'is-visible');
    else els.label.classList.add('is-visible');
    if (state.labelTimer) globalThis.clearTimeout(state.labelTimer);
    state.labelTimer = globalThis.setTimeout(function () {
      state.labelTimer = 0;
      if (!els.label) return;
      els.label.classList.remove('is-visible');
      els.label.hidden = true;
    }, motion.labelMs);
  }

  function showIndicator(indicator) {
    if (!els.scroll || !indicator) return;
    els.scroll.textContent = (INDICATOR_ARROW[indicator.dir] || '↓') + ' ' + indicator.distance;
    els.scroll.dataset.dir = indicator.dir;
    els.scroll.hidden = false;
  }

  function hideIndicator() {
    if (!els.scroll) return;
    els.scroll.hidden = true;
  }

  /** 清空光标 / 涟漪 / 标签 / 滚动指示（target 切换、关闭、清除光标、卸载共用） */
  function resetViewerDom() {
    state.cursorPoint = null;
    if (state.labelTimer) {
      globalThis.clearTimeout(state.labelTimer);
      state.labelTimer = 0;
    }
    if (state.rippleTimer) {
      globalThis.clearTimeout(state.rippleTimer);
      state.rippleTimer = 0;
    }
    if (els.cursor) {
      els.cursor.hidden = true;
      els.cursor.classList.remove('is-visible');
      els.cursor.style.transform = 'translate3d(0, 0, 0)';
    }
    if (els.ripple) {
      els.ripple.hidden = true;
      els.ripple.classList.remove('is-active');
      els.ripple.classList.remove('is-static');
    }
    if (els.label) {
      els.label.hidden = true;
      els.label.classList.remove('is-visible');
      els.label.textContent = '';
    }
    hideIndicator();
  }

  /** 把纯状态机给出的视觉计划落到 DOM 上 */
  function applyVisualPlan(plan) {
    if (!plan || plan.deduped) return;
    if (plan.move) {
      state.cursorPoint = { x: plan.move.x, y: plan.move.y };
      placeCursor(state.cursorPoint);
    }
    if (plan.ripple) {
      pulseRipple({ x: plan.ripple.x, y: plan.ripple.y });
    } else if (plan.centerPulse) {
      const meta = currentMeta();
      if (meta) pulseRipple({ x: meta.viewportWidth / 2, y: meta.viewportHeight / 2 });
    }
    if (plan.label) showLabel(plan.label.line);
    if (plan.indicator) showIndicator(plan.indicator);
    else hideIndicator();
    if (!plan.move && state.cursorPoint) positionLabel(state.cursorPoint);
    if (!plan.move && !state.cursorPoint) {
      // 还没有任何带坐标的动作：标签落在画面上方居中，不要贴死在左上角
      const meta = currentMeta();
      if (meta) positionLabel({ x: meta.viewportWidth / 2, y: meta.viewportHeight * 0.12 });
    }
  }

  function handleAction(action) {
    const plan = state.model.applyAction(action);
    appendTimeline(action, plan);
    applyVisualPlan(plan);
  }

  function appendTimeline(action, plan) {
    if (!els.timeline) return;
    const described = describeAction(action);
    state.actions.push(described);
    const row = document.createElement('li');
    row.className = 'timeline__row';
    row.dataset.kind = described.kind;
    if (action && action.seq !== undefined) row.dataset.seq = String(action.seq);
    row.innerHTML = [
      '<span class="timeline__time numeric">' + escapeHtml(formatClock(described.at)) + '</span>',
      '<span class="timeline__source" data-source="' + escapeHtml(described.source) + '">' + escapeHtml(described.prefix) + '</span>',
      '<span class="timeline__text">' + escapeHtml(described.text) + '</span>',
      described.label && described.label !== described.text
        ? '<span class="timeline__label">' + escapeHtml(truncate(described.label, 40)) + '</span>'
        : '<span></span>',
    ].join('');
    els.timeline.appendChild(row);
    while (els.timeline.children.length > ACTION_LIMIT) {
      els.timeline.removeChild(els.timeline.firstChild);
    }
    renderMeta();
    if (plan && plan.deduped) row.dataset.deduped = 'true';
  }

  function renderTimeline() {
    if (els.timeline) els.timeline.innerHTML = '';
    if (els.timelineMeta) els.timelineMeta.textContent = 'role=log · 最多 ' + ACTION_LIMIT + ' 条';
  }

  // ------------------------------------------------------------ mock ----

  function startMockFeed() {
    stopMockFeed();
    state.mock = true;
    setDataSource('mock');
    renderStatus('ready');
    renderStreamStatus({ state: 'open' });
    pushMockFrame();
    state.mockTimer = globalThis.setInterval(function () {
      if (!state.selectedId) return;
      state.mockStep += 1;
      state.mockSeq += 1;
      const action = MOCK_ACTIONS[state.mockStep % MOCK_ACTIONS.length];
      handleAction(Object.assign(
        { seq: state.mockSeq, at: new Date().toISOString(), source: 'ai', target_id: MOCK_TARGET_ID },
        action
      ));
      if (state.mockStep % 2 === 0) pushMockFrame();
    }, 1500);
  }

  function stopMockFeed() {
    if (!state.mockTimer) return;
    globalThis.clearInterval(state.mockTimer);
    state.mockTimer = 0;
  }

  function pushMockFrame() {
    const raw = makeMockFrame(state.mockStep);
    if (!raw) return;
    // 与真实 SSE 帧走同一条归一化路径，避免 mock 与联调两套代码
    enqueueFrame(parseInstanceFrame(raw));
  }

  // ------------------------------------------------------------ 动作 ----

  function buildCreateBody() {
    // 只可能是 wechat/browser/qq/soul：下拉项与后端 DEVICE_MODES 同源，
    // 这里再收敛一次，避免 DOM 被脚本改成非法值时打 422
    const mode = deviceModeValue(els.mode ? els.mode.value : '');
    const overlay = els.overlayMode ? String(els.overlayMode.value || 'viewer') : 'viewer';
    // §4.1 FR-1.9：ephemeral（默认）/ persist（按设备键复用登录态，同设备互斥）
    const profile = profileValue(els.profile ? els.profile.value : '');
    const ttl = els.ttl ? Number(els.ttl.value) || 900 : 900;
    const headless = els.headless ? Boolean(els.headless.checked) : true;
    return {
      device: { mode: mode, id: null, android_ratio: 0.5 },
      browser: {
        engine: 'chromium',
        headless: headless,
        profile: profile,
        locale: 'zh-CN',
        navigation_timeout_ms: 120000,
      },
      cdp: { mode: 'relay', role: 'controller', ticket_ttl_seconds: 600 },
      overlay: { mode: overlay, label: 'AI', show_input: false },
      ttl_seconds: ttl,
      idle_timeout_seconds: 300,
      tags: { page: 'ui' },
    };
  }

  async function createInstance() {
    if (state.busy) return;
    state.busy = 'create';
    els.formError.hidden = true;
    setNotice('正在创建实例…');
    const body = buildCreateBody();
    try {
      if (state.mock) {
        const created = mockCreate(body);
        state.items = [created].concat(state.items);
        renderRows();
        openDetail(created.instance_id);
        // openDetail 会先清空提示，这里在它之后写回来
        setNotice('mock 模式：已在本地创建 ' + created.instance_id);
        return;
      }
      const created = await apiClient.postJSON('/instances', body, { query: { wait: 5 } });
      const id = created && (created.instance_id || created.id) ? String(created.instance_id || created.id) : '';
      await loadList();
      if (id) openDetail(id);
      setNotice(id ? '已创建 ' + id : '已提交创建请求');
    } catch (error) {
      if (isMissingEndpoint(error)) {
        useMockList();
        const created = mockCreate(body);
        state.items = [created].concat(state.items);
        renderRows();
        openDetail(created.instance_id);
        setNotice('端点不可用，已用 mock 实例演示：' + created.instance_id);
        return;
      }
      // §4.1 FR-1.9：persist / 同设备并发 409 instance_conflict（不可重试，换设备或先释放）
      if (error && (error.errCode === 'instance_conflict' || error.status === 409)) {
        renderApiError(error);
        setNotice(
          '创建失败：该设备已被占用（409 instance_conflict）'
          + (error.hint ? ' · ' + error.hint : '')
          + '；可改用 ephemeral 或先释放占用该设备的实例'
        );
        return;
      }
      renderApiError(error);
      setNotice('');
    } finally {
      state.busy = '';
    }
  }

  async function closeInstance() {
    const id = state.selectedId;
    if (!id || state.busy) return;
    state.busy = 'close';
    setNotice('正在关闭 ' + id + '…');
    try {
      if (!state.mock) {
        await apiClient.request('/instances/' + encodeURIComponent(id), {
          method: 'DELETE',
          query: { force: true },
        });
      }
      state.items = state.items.filter(function (item) {
        return item.instance_id !== id;
      });
      stopStream();
      stopMockFeed();
      resetViewerDom();
      state.model.clear('closed');
      state.selectedId = '';
      state.detail = null;
      showDetail(false);
      renderRows();
      setNotice('已关闭 ' + id);
      if (!state.mock) await loadList();
    } catch (error) {
      if (isMissingEndpoint(error)) {
        setNotice('端点不可用：已在本页移除 ' + id);
        state.items = state.items.filter(function (item) {
          return item.instance_id !== id;
        });
        stopStream();
        stopMockFeed();
        resetViewerDom();
        state.selectedId = '';
        state.detail = null;
        showDetail(false);
        renderRows();
        return;
      }
      renderApiError(error);
      setNotice('');
    } finally {
      state.busy = '';
    }
  }

  async function copyCdp() {
    const id = state.selectedId;
    if (!id) return;
    try {
      const cdp = state.mock
        ? (state.detail && state.detail.cdp) || {}
        : await apiClient.getJSON('/instances/' + encodeURIComponent(id) + '/cdp');
      const url = cdp && (cdp.ws_url || cdp.http_url) ? String(cdp.ws_url || cdp.http_url) : '';
      if (!url) {
        setNotice('CDP 地址还没就绪：实例 ready 后再试');
        return;
      }
      if (els.cdp) {
        els.cdp.value = url;
        els.cdp.hidden = false;
      }
      const copied = await writeClipboard(url);
      setNotice(copied ? '已复制 CDP 地址' : 'CDP 地址已展开，请手动复制');
      if (copied && els.copyButton) {
        els.copyButton.textContent = '已复制';
        if (state.copyTimer) globalThis.clearTimeout(state.copyTimer);
        state.copyTimer = globalThis.setTimeout(function () {
          state.copyTimer = 0;
          if (els.copyButton) els.copyButton.textContent = '复制 CDP 地址';
        }, 1600);
      }
    } catch (error) {
      if (isMissingEndpoint(error)) {
        setNotice('CDP 端点还没实现（backend-core 并行开发中）');
        return;
      }
      renderApiError(error);
    }
  }

  async function writeClipboard(text) {
    try {
      if (typeof navigator !== 'undefined' && navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(String(text));
        return true;
      }
    } catch (error) {
      /* 权限被拒 / 非安全上下文：走选中兜底 */
    }
    try {
      if (els.cdp && typeof els.cdp.select === 'function') {
        els.cdp.hidden = false;
        els.cdp.select();
        if (typeof document.execCommand === 'function') return document.execCommand('copy') === true;
      }
    } catch (error) {
      return false;
    }
    return false;
  }

  async function clearCursor() {
    const id = state.selectedId;
    state.model.clear('manual_clear');
    resetViewerDom();
    setNotice('观察台光标已清除');
    if (!id || state.mock) return;
    try {
      await apiClient.request('/instances/' + encodeURIComponent(id) + '/cursor', { method: 'DELETE' });
    } catch (error) {
      if (!isMissingEndpoint(error)) renderApiError(error);
    }
  }

  /** 接管：POST /instances/{id}/lease?client_id=…（§4.2 FR-2.6） */
  async function acquireLease() {
    const id = state.selectedId;
    if (!id || state.leaseBusy) return;
    if (state.mock) {
      state.lease = {
        instance_id: id,
        role: 'controller',
        client_id: state.leaseClientId,
        lease_expires_at: new Date(Date.now() + 60000).toISOString(),
        released: false,
      };
      renderLease();
      setNotice('mock：已在本页接管（60s 租约，仅演示）');
      return;
    }
    state.leaseBusy = 'acquire';
    renderLease();
    setNotice('正在申请 controller 租约…');
    try {
      const lease = await apiClient.postJSON(
        '/instances/' + encodeURIComponent(id) + '/lease',
        {},
        { query: { client_id: state.leaseClientId } }
      );
      state.lease = Object.assign({ released: false }, lease || {});
      setNotice(
        '已接管：client_id=' + (state.lease.client_id || state.leaseClientId)
        + ' · 租约至 ' + formatClock(state.lease.lease_expires_at)
      );
      await loadDetail(id);
    } catch (error) {
      handleLeaseError(error, '接管');
    } finally {
      state.leaseBusy = '';
      renderLease();
    }
  }

  /** 释放：DELETE /instances/{id}/lease?client_id=…（只释放自己持有的，幂等） */
  async function releaseLease() {
    const id = state.selectedId;
    if (!id || state.leaseBusy) return;
    if (state.mock) {
      state.lease = null;
      renderLease();
      setNotice('mock：已释放本页租约');
      return;
    }
    state.leaseBusy = 'release';
    renderLease();
    setNotice('正在释放 controller 租约…');
    try {
      const lease = await apiClient.request('/instances/' + encodeURIComponent(id) + '/lease', {
        method: 'DELETE',
        query: { client_id: state.leaseClientId },
      });
      state.lease = null;
      setNotice(lease && lease.released ? '已释放 controller 租约' : '本页没有持有租约（释放是幂等空操作）');
      await loadDetail(id);
    } catch (error) {
      handleLeaseError(error, '释放');
    } finally {
      state.leaseBusy = '';
      renderLease();
    }
  }

  /** 租约错误分流：409 lease_held 可重试，403 缺 scope，410 已关闭 */
  function handleLeaseError(error, action) {
    const code = error && error.errCode ? String(error.errCode) : '';
    const hint = error && error.hint ? String(error.hint) : '';
    const message = error && error.message ? String(error.message) : '';
    if (code === 'instance_lease_held') {
      setNotice(
        action + '失败：已有 controller 持有租约，可稍后重试或改用 role=observer'
        + (hint ? '（' + hint + '）' : '')
      );
      return;
    }
    if (code === 'instance_not_ready') {
      setNotice(action + '失败：实例还没就绪，稍后重试（' + (hint || '409 instance_not_ready') + '）');
      return;
    }
    if (code === 'instance_gone') {
      setNotice(action + '失败：实例已关闭或过期，无法再接管');
      return;
    }
    if (code === 'forbidden_scope') {
      setNotice(action + '失败：当前 token 缺少 instances:cdp scope');
      return;
    }
    renderApiError(error);
    setNotice(action + '失败：' + (hint || message || '未知错误'));
  }

  function clearTimeline() {
    state.actions = [];
    renderTimeline();
    setNotice('动作时间线已清空（服务端历史仍保留）');
  }

  function mockCreate(body) {
    const ttl = Number(body && body.ttl_seconds) || 900;
    const id = 'ins_mock_' + Math.random().toString(36).slice(2, 8);
    const now = new Date();
    const expires = new Date(now.getTime() + ttl * 1000);
    const device = body && body.device ? body.device : {};
    return {
      instance_id: id,
      status: 'ready',
      engine: 'chromium',
      driver: 'nodriver',
      headless: Boolean(body && body.browser && body.browser.headless),
      device: {
        device_id: 'dev_mock_' + id.slice(-4),
        mode: deviceModeValue(device.mode),
        model: 'PLS120',
        platform: 'Android',
        os_version: '16',
        viewport: { width: 393, height: 873, dpr: 2.75 },
        user_agent: 'Mozilla/5.0 (Linux; Android 16; PLS120) MicroMessenger/8.0.73',
      },
      profile: { mode: 'ephemeral', key: '' },
      proxy: { configured: false, digest: null },
      cdp: {
        mode: 'relay',
        http_url: 'http://127.0.0.1:8787/api/v1/instances/' + id + '/cdp',
        discovery_url: 'http://127.0.0.1:8787/api/v1/instances/' + id + '/cdp/t/tk_mock',
        ws_url: 'ws://127.0.0.1:8787/api/v1/instances/' + id + '/cdp/ws?ticket=tk_mock&role=controller',
        protocol: '1.3',
        ticket_expires_at: expires.toISOString(),
      },
      overlay: { mode: (body && body.overlay && body.overlay.mode) || 'viewer', label: 'AI', show_input: false },
      clients: [{ client_id: 'cli_mock_ai', role: 'controller', connected_at: now.toISOString(), user_agent: 'kunkun-mock' }],
      stats: { frames: 0, actions: 0, messages_in: 0, messages_out: 0 },
      created_at: now.toISOString(),
      ready_at: now.toISOString(),
      last_active_at: now.toISOString(),
      expires_at: expires.toISOString(),
    };
  }

  function toggleMock() {
    if (state.mock) {
      state.mock = false;
      stopMockFeed();
      stopStream();
      resetViewerDom();
      loadList().then(function () {
        if (state.selectedId) openDetail(state.selectedId);
      });
      return;
    }
    useMockList();
    const first = state.items[0];
    if (first) openDetail(first.instance_id);
  }

  // ------------------------------------------------------------ 绑定 ----

  on(els.createButton, 'click', function () {
    createInstance();
  });
  on(els.reloadButton, 'click', function () {
    state.mock ? useMockList() : loadList();
  });
  on(els.mockButton, 'click', toggleMock);
  on(els.profile, 'change', updateProfileHint);
  on(els.overlayMode, 'change', function () {
    updateOverlayHint();
  });
  on(els.leaseAcquire, 'click', function () {
    acquireLease();
  });
  on(els.leaseRelease, 'click', function () {
    releaseLease();
  });
  on(els.rows, 'click', function (event) {
    const row = event.target && event.target.closest ? event.target.closest('tr[data-instance-id]') : null;
    if (!row) return;
    openDetail(row.getAttribute('data-instance-id'));
  });
  on(els.rows, 'keydown', function (event) {
    if (event.key !== 'Enter' && event.key !== ' ') return;
    const row = event.target && event.target.closest ? event.target.closest('tr[data-instance-id]') : null;
    if (!row) return;
    event.preventDefault();
    openDetail(row.getAttribute('data-instance-id'));
  });
  on(els.closeButton, 'click', closeInstance);
  on(els.copyButton, 'click', copyCdp);
  on(els.clearCursorButton, 'click', clearCursor);
  on(els.clearTimelineButton, 'click', clearTimeline);

  if (typeof ResizeObserver === 'function' && els.frame) {
    state.resizeObserver = new ResizeObserver(function () {
      if (state.cursorPoint) {
        placeCursor(state.cursorPoint);
        positionLabel(state.cursorPoint);
      }
    });
    state.resizeObserver.observe(els.frame);
  } else if (typeof window !== 'undefined') {
    const onResize = function () {
      if (state.cursorPoint) {
        placeCursor(state.cursorPoint);
        positionLabel(state.cursorPoint);
      }
    };
    window.addEventListener('resize', onResize);
    listeners.push([window, 'resize', onResize]);
  }

  try {
    if (typeof globalThis.matchMedia === 'function') {
      state.motionQuery = globalThis.matchMedia('(prefers-reduced-motion: reduce)');
      const onMotionChange = function (event) {
        motion = motionProfile(event && event.matches);
      };
      if (state.motionQuery.addEventListener) state.motionQuery.addEventListener('change', onMotionChange);
      listeners.push([state.motionQuery, 'change', onMotionChange]);
    }
  } catch (error) {
    /* 老浏览器没有 matchMedia 的 addEventListener：忽略即可 */
  }

  // 首屏：先拉列表，再按深链打开观察台
  renderTimeline();
  setDataSource('unknown');
  updateProfileHint();
  updateOverlayHint();
  loadList().then(function () {
    if (openedFromRoute) openDetail(openedFromRoute);
    else if (state.mock && state.items[0]) openDetail(state.items[0].instance_id);
  });

  // 手工验收钩子：控制台里能直接切实例 / 切 mock，不用清缓存
  if (typeof globalThis !== 'undefined') {
    globalThis.__kunkunInstances = {
      open: function (instanceId) {
        openDetail(instanceId);
      },
      setMock: function (enabled) {
        if (Boolean(enabled) !== state.mock) toggleMock();
      },
      snapshot: function () {
        return {
          mock: state.mock,
          selectedId: state.selectedId,
          streamState: state.streamState,
          streamMode: state.streamMode,
          lease: state.lease ? state.lease.client_id : null,
          leaseClientId: state.leaseClientId,
          frameCount: state.frameCount,
          actions: state.actions.length,
          viewer: state.model.snapshot(),
        };
      },
    };
  }

  cleanup = function () {
    stopStream();
    stopMockFeed();
    cancelFrame(state.raf);
    state.raf = 0;
    if (state.labelTimer) globalThis.clearTimeout(state.labelTimer);
    if (state.rippleTimer) globalThis.clearTimeout(state.rippleTimer);
    if (state.copyTimer) globalThis.clearTimeout(state.copyTimer);
    state.labelTimer = 0;
    state.rippleTimer = 0;
    state.copyTimer = 0;
    if (state.resizeObserver && typeof state.resizeObserver.disconnect === 'function') {
      state.resizeObserver.disconnect();
    }
    state.resizeObserver = null;
    listeners.forEach(function (item) {
      item[0].removeEventListener(item[1], item[2]);
    });
    listeners.length = 0;
    state.model.clear('unmount');
    state.detail = null;
    state.frames = [];
    if (typeof globalThis !== 'undefined' && globalThis.__kunkunInstances) {
      delete globalThis.__kunkunInstances;
    }
    if (root.parentNode) root.parentNode.removeChild(root);
  };
}

/** 卸载：停事件流 / mock 定时器 / rAF / 监听器，清空观察台并移除 DOM */
export function unmount() {
  if (!cleanup) return;
  try {
    cleanup();
  } finally {
    cleanup = null;
  }
}

// ---------------------------------------------------------------------------
// DOM 构建
// ---------------------------------------------------------------------------

function buildMarkup() {
  return [
    '<section class="card cluster cluster--between" data-role="toolbar" data-testid="instance-toolbar">',
    '  <div class="cluster">',
    '    <div class="field">',
    '      <label class="field__label" for="instance-mode">设备模式</label>',
    '      <select id="instance-mode" class="select" data-field="mode" data-testid="instance-mode">',
    DEVICE_MODE_OPTIONS.map(function (option) {
      return '        <option value="' + option.value + '">' + option.label + '</option>';
    }).join('\n'),
    '      </select>',
    '    </div>',
    '    <div class="field">',
    '      <label class="field__label" for="instance-overlay">光标模式</label>',
    '      <select id="instance-overlay" class="select" data-field="overlay" data-testid="instance-overlay">',
    '        <option value="viewer">viewer（观察台合成）</option>',
    '        <option value="page">page（页内注入）</option>',
    '        <option value="off">off（不绘制）</option>',
    '      </select>',
    '    </div>',
    '    <div class="field">',
    '      <label class="field__label" for="instance-profile">资料模式</label>',
    '      <select id="instance-profile" class="select" data-field="profile" data-testid="instance-profile">',
    '        <option value="ephemeral">ephemeral（临时，关闭即删）</option>',
    '        <option value="persist">persist（持久，复用登录态）</option>',
    '      </select>',
    '    </div>',
    '    <div class="field">',
    '      <label class="field__label" for="instance-ttl">TTL（秒）</label>',
    '      <input id="instance-ttl" class="input numeric" data-field="ttl" type="number" min="60" max="3600" step="60" value="900" />',
    '    </div>',
    '    <label class="cluster caption" for="instance-headless">',
    '      <input id="instance-headless" type="checkbox" data-field="headless" checked /> 无头',
    '    </label>',
    '  </div>',
    '  <div class="cluster">',
    '    <span class="badge badge--wait" data-role="data-source" data-testid="data-source" data-source="unknown">数据源 —</span>',
    '    <button type="button" class="btn btn--ghost btn--sm" data-action="toggle-mock" data-testid="toggle-mock">演示数据</button>',
    '    <button type="button" class="btn btn--ghost btn--sm" data-action="reload" data-testid="instance-reload">刷新</button>',
    '    <button type="button" class="btn btn--primary btn--sm" data-action="create" data-testid="instance-create">创建实例</button>',
    '  </div>',
    '</section>',
    '<p class="caption muted" data-role="profile-hint" data-testid="profile-hint"></p>',
    '<p class="caption" data-role="overlay-hint" data-testid="overlay-hint" hidden></p>',
    '<p class="caption form-error" data-role="form-error" data-testid="instance-error" role="alert" hidden></p>',
    '<section class="card stack" data-role="list-card">',
    '  <div class="cluster cluster--between">',
    '    <p class="card__title">实例列表</p>',
    '    <p class="caption muted" data-role="list-meta" data-testid="instance-list-meta">共 0 个</p>',
    '  </div>',
    '  <div class="table-wrap">',
    '    <table class="table" data-testid="instance-table">',
    '      <thead><tr><th>实例</th><th>状态</th><th>设备</th><th>视口</th><th>光标模式</th><th>创建时间</th><th>客户端</th></tr></thead>',
    '      <tbody data-role="rows" data-testid="instance-rows"></tbody>',
    '    </table>',
    '  </div>',
    '</section>',
    '<section class="panel stack instances-detail" data-role="detail" data-testid="instance-detail" hidden>',
    '  <header class="cluster cluster--between instances-detail__header">',
    '    <div class="cluster">',
    '      <p class="card__title numeric" data-role="detail-id" data-testid="instance-id">—</p>',
    '      <span class="badge badge--wait" data-role="detail-status" data-testid="instance-status">—</span>',
    '      <span class="badge badge--wait" data-role="detail-controller" data-testid="instance-controller">观察</span>',
    '      <span class="badge badge--wait" data-role="lease" data-testid="instance-lease" data-state="free">租约 —</span>',
    '      <span class="badge badge--wait" data-role="stream-status" data-testid="stream-status" data-state="idle">未连接</span>',
    '    </div>',
    '    <div class="cluster">',
    '      <button type="button" class="btn btn--secondary btn--sm" data-action="lease-acquire" data-testid="lease-acquire">接管</button>',
    '      <button type="button" class="btn btn--ghost btn--sm" data-action="lease-release" data-testid="lease-release">释放</button>',
    '      <button type="button" class="btn btn--secondary btn--sm" data-action="copy-cdp" data-testid="copy-cdp">复制 CDP 地址</button>',
    '      <button type="button" class="btn btn--ghost btn--sm" data-action="clear-cursor" data-testid="clear-cursor">清除光标</button>',
    '      <button type="button" class="btn btn--ghost btn--sm" data-action="clear-timeline" data-testid="clear-timeline">清空时间线</button>',
    '      <button type="button" class="btn btn--danger btn--sm" data-action="close" data-testid="close-instance">关闭实例</button>',
    '    </div>',
    '  </header>',
    '  <p class="caption muted" data-role="notice" data-testid="instance-notice"></p>',
    '  <p class="caption muted" data-role="lease-hint" data-testid="lease-hint"></p>',
    '  <p class="caption" data-role="detail-overlay-hint" data-testid="detail-overlay-hint" hidden></p>',
    '  <div class="instances-detail__body">',
    '    <div class="instance-stage" data-role="stage" data-testid="instance-stage">',
    '      <div class="instance-frame" data-role="frame-box">',
    '        <img class="instance-frame__img" data-role="frame" data-testid="frame-img" alt="实例实时画面" hidden />',
    '        <div class="viewer-layer" data-role="viewer" data-testid="viewer-layer" aria-hidden="true">',
    '          <span class="viewer-ripple" data-role="ripple"></span>',
    '          <span class="viewer-cursor" data-role="cursor" hidden>',
    '            <svg class="viewer-cursor__svg" viewBox="0 0 22 22" width="22" height="22" focusable="false" aria-hidden="true">',
    '              <path class="viewer-cursor__arrow" d="M1.6 1.2 20 9.4l-8.3 1.7-3.3 8.4Z" />',
    '            </svg>',
    '          </span>',
    '          <span class="viewer-label" data-role="label" hidden></span>',
    '          <span class="viewer-scroll" data-role="scroll" hidden></span>',
    '        </div>',
    '        <p class="instance-stage__empty caption" data-role="stage-empty" data-testid="stage-empty">等待首帧…（演示数据会在本地生成 mock 帧与光标）</p>',
    '      </div>',
    '    </div>',
    '    <aside class="stack instances-meta" data-testid="instance-meta">',
    '      <dl class="instances-meta__list">',
    '        <div><dt>设备</dt><dd data-role="meta-device">—</dd></div>',
    '        <div><dt>视口</dt><dd class="numeric" data-role="meta-viewport">—</dd></div>',
    '        <div><dt>代理</dt><dd class="numeric" data-role="meta-proxy">—</dd></div>',
    '        <div><dt>帧</dt><dd class="numeric" data-role="meta-frame">—</dd></div>',
    '        <div><dt>动作</dt><dd class="numeric" data-role="meta-actions">—</dd></div>',
    '        <div><dt>客户端</dt><dd data-role="meta-clients">—</dd></div>',
    '      </dl>',
    '      <div class="field">',
    '        <label class="field__label" for="instance-cdp">CDP 地址</label>',
    '        <input id="instance-cdp" class="input numeric" data-role="cdp" data-testid="cdp-url" readonly placeholder="点「复制 CDP 地址」取 ws / http 地址" />',
    '      </div>',
    '    </aside>',
    '  </div>',
    '  <section class="stack stack--tight">',
    '    <div class="cluster cluster--between">',
    '      <p class="card__title">动作时间线</p>',
    '      <p class="caption muted" data-role="timeline-meta">role=log · 读屏可获知最近动作</p>',
    '    </div>',
    '    <ol class="timeline" data-role="timeline" data-testid="action-timeline" role="log" aria-live="polite" aria-relevant="additions text" aria-label="实例动作时间线"></ol>',
    '  </section>',
    '</section>',
  ].join('\n');
}

function collect(root) {
  const one = function (role) {
    return root.querySelector('[data-role="' + role + '"]');
  };
  return {
    root: root,
    mode: root.querySelector('[data-field="mode"]'),
    overlayMode: root.querySelector('[data-field="overlay"]'),
    profile: root.querySelector('[data-field="profile"]'),
    profileHint: one('profile-hint'),
    overlayHint: one('overlay-hint'),
    leaseBadge: one('lease'),
    leaseAcquire: root.querySelector('[data-action="lease-acquire"]'),
    leaseRelease: root.querySelector('[data-action="lease-release"]'),
    leaseHint: one('lease-hint'),
    detailOverlayHint: one('detail-overlay-hint'),
    ttl: root.querySelector('[data-field="ttl"]'),
    headless: root.querySelector('[data-field="headless"]'),
    createButton: root.querySelector('[data-action="create"]'),
    reloadButton: root.querySelector('[data-action="reload"]'),
    mockButton: root.querySelector('[data-action="toggle-mock"]'),
    closeButton: root.querySelector('[data-action="close"]'),
    copyButton: root.querySelector('[data-action="copy-cdp"]'),
    clearCursorButton: root.querySelector('[data-action="clear-cursor"]'),
    clearTimelineButton: root.querySelector('[data-action="clear-timeline"]'),
    dataSource: one('data-source'),
    formError: one('form-error'),
    rows: one('rows'),
    listMeta: one('list-meta'),
    detail: one('detail'),
    detailId: one('detail-id'),
    detailStatus: one('detail-status'),
    detailController: one('detail-controller'),
    streamStatus: one('stream-status'),
    notice: one('notice'),
    stage: one('stage'),
    frame: one('frame'),
    frameBox: one('frame-box'),
    viewer: one('viewer'),
    cursor: one('cursor'),
    ripple: one('ripple'),
    label: one('label'),
    scroll: one('scroll'),
    empty: one('stage-empty'),
    cdp: one('cdp'),
    metaDevice: one('meta-device'),
    metaViewport: one('meta-viewport'),
    metaProxy: one('meta-proxy'),
    metaFrame: one('meta-frame'),
    metaActions: one('meta-actions'),
    metaClients: one('meta-clients'),
    timeline: one('timeline'),
    timelineMeta: one('timeline-meta'),
  };
}

// ---------------------------------------------------------------------------
// 小工具
// ---------------------------------------------------------------------------

/** HTML 转义 */
function escapeHtml(value) {
  const map = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  return String(value === undefined || value === null ? '' : value).replace(/[&<>"']/g, function (ch) {
    return map[ch];
  });
}

/** 截断长文本（保留前 n 个字符 + 省略号） */
function truncate(value, limit) {
  const text = String(value === undefined || value === null ? '' : value);
  if (!limit || text.length <= limit) return text;
  return text.slice(0, limit) + '…';
}

/** RFC3339 -> 本地 MM-DD HH:mm:ss */
function formatTime(value) {
  if (!value) return '—';
  const date = new Date(String(value));
  if (Number.isNaN(date.getTime())) return String(value);
  const pad = function (number) {
    return String(number).padStart(2, '0');
  };
  return (
    pad(date.getMonth() + 1) + '-' + pad(date.getDate()) + ' ' +
    pad(date.getHours()) + ':' + pad(date.getMinutes()) + ':' + pad(date.getSeconds())
  );
}

/** RFC3339 -> 本地 HH:mm:ss（时间线用；缺时间戳时退回「现在」） */
function formatClock(value) {
  const date = value ? new Date(String(value)) : new Date();
  const safe = Number.isNaN(date.getTime()) ? new Date() : date;
  const pad = function (number) {
    return String(number).padStart(2, '0');
  };
  return pad(safe.getHours()) + ':' + pad(safe.getMinutes()) + ':' + pad(safe.getSeconds());
}
