/**
 * SCOPE WebUI · hash 路由 + 登录门（T4 骨架）
 *
 * 职责：
 * 1. 登录门：未登录显示 token 输入；提交前用 GET /api/v1/capabilities 验真假；
 *    验过才写 localStorage（键 kunkun.api.token），刷新后保持登录；
 * 2. hash 路由：#/run #/tasks #/instances #/devices #/proxies #/settings，切换只换主区域，
 *    不整页刷新；未知路由（含空 hash）一律 replace 回 #/run；
 * 3. 视图懒加载：动态 import views/<name>.js，视图文件还没落地时给空状态占位，
 *    不白屏、不抛错；
 * 4. 顶栏状态条：/healthz 的就绪、版本与队列深度，30s 自动刷新。
 *
 * 后续任务（T5-T7）只加 ui_web/js/views/*.js：
 *   导出 function mount(container, ctx)，可选 function unmount() 与 export const title；
 *   ctx = { api, route, params, navigate, setStatus, refreshStatus }。
 * 本文件不需要再改。
 */
import * as api from './api.js';

/** 默认页：未知路由与空 hash 都回退到这里 */
const DEFAULT_ROUTE = 'run';

/** 状态条刷新间隔（毫秒） */
const STATUS_REFRESH_MS = 30000;

/**
 * 视图注册表（6 个页面，后续任务只加文件不改本文件）。
 * module 的相对路径按本文件位置解析 -> /ui/js/views/<name>.js
 */
const VIEW_REGISTRY = Object.freeze({
  run: Object.freeze({ title: '运行台', module: './views/run.js' }),
  tasks: Object.freeze({ title: '任务', module: './views/tasks.js' }),
  // T3：设备实例观察台（需求 §4.4 / §4.5 / §7），深链 #/instances/{instance_id}
  instances: Object.freeze({ title: '实例', module: './views/instances.js' }),
  devices: Object.freeze({ title: '设备池', module: './views/devices.js' }),
  proxies: Object.freeze({ title: '代理', module: './views/proxies.js' }),
  settings: Object.freeze({ title: '设置', module: './views/settings.js' }),
});

/** DOM 句柄（index.html 里都有对应 id；缺失时按可选处理，避免直接崩） */
const nodes = {
  gate: document.getElementById('loginGate'),
  gateForm: document.getElementById('loginForm'),
  gateInput: document.getElementById('loginToken'),
  gateError: document.getElementById('loginError'),
  gateSubmit: document.getElementById('loginSubmit'),
  shell: document.getElementById('appShell'),
  viewRoot: document.getElementById('viewRoot'),
  apiStatus: document.getElementById('apiStatus'),
  versionPill: document.getElementById('versionPill'),
  queuePill: document.getElementById('queuePill'),
  refreshStatus: document.getElementById('refreshStatus'),
  logout: document.getElementById('logoutButton'),
};

/** 路由状态（单页内唯一一份） */
const state = {
  route: '',
  view: null,
  loggedIn: false,
  navigation: 0,
  statusTimer: 0,
  loginBusy: false,
};

/** HTML 转义：视图占位文案里可能带用户输入 */
function escapeHtml(value) {
  const map = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  return String(value === undefined || value === null ? '' : value).replace(/[&<>"']/g, (ch) => map[ch]);
}

/** 解析 hash：#/tasks/tsk_x -> { name: 'tasks', params: ['tsk_x'] } */
function parseHash() {
  let raw = String(window.location.hash || '');
  if (raw.startsWith('#')) raw = raw.slice(1);
  if (raw.startsWith('/')) raw = raw.slice(1);
  const segments = raw.split('/').filter((part) => part !== '');
  const head = String(segments[0] || '').toLowerCase();
  const params = segments.slice(1).map((part) => {
    try {
      return decodeURIComponent(part);
    } catch (error) {
      return part;
    }
  });
  const known = Object.prototype.hasOwnProperty.call(VIEW_REGISTRY, head);
  return { name: known ? head : '', params: params };
}

/** 状态 -> app.css 徽章修饰类（success/warning/danger/info 四种语义） */
const BADGE_CLASS = Object.freeze({
  success: 'badge--ok',
  warning: 'badge--wait',
  danger: 'badge--fail',
  info: 'badge--run',
  neutral: 'badge--wait',
  wait: 'badge--wait',
});

/** 更新一个状态胶囊（badge 修饰类负责上色，文案给用户看） */
function setPill(node, status, text) {
  if (!node) return;
  const key = String(status || 'neutral');
  node.dataset.status = key;
  node.classList.add('badge');
  ['badge--ok', 'badge--fail', 'badge--run'].forEach((name) => node.classList.remove(name));
  node.classList.add(BADGE_CLASS[key] || 'badge--wait');
  node.textContent = text;
}

/** 导航高亮：is-active 给样式，aria-current 给读屏，btn--primary/--ghost 保证无额外 CSS 也看得出当前页 */
function syncNav(activeName) {
  const items = document.querySelectorAll('.app-rail [data-route]');
  items.forEach((item) => {
    const active = item.dataset.route === activeName;
    item.classList.toggle('is-active', active);
    item.classList.toggle('btn--primary', active);
    item.classList.toggle('btn--ghost', !active);
    if (active) item.setAttribute('aria-current', 'page');
    else item.removeAttribute('aria-current');
  });
}

/** 主区域空状态 / 占位（视图未接入、加载中、挂载失败都用它） */
function renderEmpty(title, hint) {
  if (!nodes.viewRoot) return;
  nodes.viewRoot.innerHTML = [
    '<section class="empty" role="status">',
    '  <p class="empty__title">' + escapeHtml(title) + '</p>',
    '  <p class="empty__hint">' + escapeHtml(hint) + '</p>',
    '</section>',
  ].join('\n');
}

/** 跳转（同 hash 时直接重渲染，避免点击无响应） */
function navigate(target) {
  const raw = String(target || '').trim();
  if (!raw) return;
  let hash = raw.startsWith('#') ? raw : '#/' + (raw.startsWith('/') ? raw.slice(1) : raw);
  if (window.location.hash === hash) {
    renderRoute();
    return;
  }
  window.location.hash = hash;
}

/** 视图可用上下文：api 命名空间 + 当前路由参数 + 导航与状态条能力 */
function buildContext(route, params) {
  return {
    api: api,
    route: route,
    params: params,
    navigate: navigate,
    refreshStatus: refreshStatus,
    setStatus(patch) {
      const value = patch || {};
      if (value.api) setPill(nodes.apiStatus, value.api.status || 'neutral', value.api.text || '');
      if (value.version) setPill(nodes.versionPill, value.version.status || 'neutral', value.version.text || '');
      if (value.queue) setPill(nodes.queuePill, value.queue.status || 'neutral', value.queue.text || '');
    },
  };
}

/** 渲染当前 hash 对应的视图（懒加载 + 竞态保护） */
async function renderRoute() {
  if (!state.loggedIn || !nodes.viewRoot) return;
  const parsed = parseHash();
  if (!parsed.name) {
    // 未知路由 / 空 hash：只换 hash 不重载页面，hashchange 会再进来一次
    if (window.location.hash !== '#/' + DEFAULT_ROUTE) {
      window.location.replace('#/' + DEFAULT_ROUTE);
    }
    return;
  }
  const meta = VIEW_REGISTRY[parsed.name];
  const ticket = ++state.navigation;
  state.route = parsed.name;
  document.title = 'SCOPE · ' + meta.title;
  nodes.viewRoot.dataset.route = parsed.name;
  nodes.viewRoot.setAttribute('aria-busy', 'true');
  syncNav(parsed.name);

  // 卸载上一个视图（视图可选实现 unmount，例如清轮询/关 SSE）
  if (state.view && typeof state.view.unmount === 'function') {
    try {
      state.view.unmount();
    } catch (error) {
      console.warn('[router] 卸载视图失败', error);
    }
  }
  state.view = null;
  renderEmpty(meta.title, '正在加载视图…');

  let viewModule = null;
  try {
    viewModule = await import(meta.module);
  } catch (error) {
    if (ticket !== state.navigation) return;
    nodes.viewRoot.setAttribute('aria-busy', 'false');
    console.warn('[router] 视图模块尚未接入', meta.module, error);
    renderEmpty(meta.title, '该视图将在后续任务（T5-T7）接入：' + meta.module);
    return;
  }
  if (ticket !== state.navigation) return;
  nodes.viewRoot.setAttribute('aria-busy', 'false');

  const view = viewModule && typeof viewModule.mount === 'function'
    ? viewModule
    : (viewModule && viewModule.default) || {};
  if (typeof view.mount !== 'function') {
    renderEmpty(meta.title, '视图模块缺少 mount(container, ctx) 导出：' + meta.module);
    return;
  }
  nodes.viewRoot.innerHTML = '';
  try {
    await view.mount(nodes.viewRoot, buildContext(parsed.name, parsed.params));
  } catch (error) {
    if (ticket !== state.navigation) return;
    console.error('[router] 视图挂载失败', error);
    renderEmpty(meta.title, '视图挂载失败：' + (error && error.message ? error.message : String(error)));
    return;
  }
  if (ticket !== state.navigation) return;
  state.view = view;
  if (viewModule && typeof viewModule.title === 'string' && viewModule.title) {
    document.title = 'SCOPE · ' + viewModule.title;
  }
  // T9 S6：路由切换后把焦点交给主区域，键盘/读屏用户不会停留在导航项上
  if (nodes.viewRoot && document.activeElement !== nodes.viewRoot) {
    try {
      nodes.viewRoot.focus({ preventScroll: true });
    } catch (error) {
      nodes.viewRoot.focus();
    }
  }
}

/** 顶栏状态条：/healthz 就绪 + 版本 + 队列深度 */
async function refreshStatus() {
  if (!state.loggedIn) return;
  const now = () => (typeof performance !== 'undefined' ? performance.now() : Date.now());
  const startedAt = now();
  setPill(nodes.apiStatus, 'wait', 'API 检测中');
  try {
    const health = await api.getHealth();
    const cost = Math.max(0, Math.round(now() - startedAt));
    if (health && health.ready) setPill(nodes.apiStatus, 'success', 'API 就绪 · ' + cost + 'ms');
    else setPill(nodes.apiStatus, 'warning', 'API 未就绪');
    if (health) {
      const appVersion = health.app_version || '?';
      const apiVersion = health.api_version || '?';
      setPill(nodes.versionPill, 'neutral', 'v' + appVersion + ' · ' + apiVersion);
      const queueDepth = health.queue_depth === undefined ? 0 : health.queue_depth;
      const running = health.running_tasks === undefined ? 0 : health.running_tasks;
      setPill(nodes.queuePill, Number(running) > 0 ? 'info' : 'neutral', '队列 ' + queueDepth + ' · 运行 ' + running);
    }
  } catch (error) {
    setPill(nodes.apiStatus, 'danger', 'API 离线');
    setPill(nodes.queuePill, 'neutral', '队列 —');
    console.warn('[router] 状态条刷新失败', error);
  }
}

function startStatusTimer() {
  stopStatusTimer();
  state.statusTimer = globalThis.setInterval(() => {
    refreshStatus();
  }, STATUS_REFRESH_MS);
}

function stopStatusTimer() {
  if (state.statusTimer) {
    globalThis.clearInterval(state.statusTimer);
    state.statusTimer = 0;
  }
}

function showLoginError(message) {
  if (!nodes.gateError) return;
  nodes.gateError.textContent = String(message || '');
  nodes.gateError.hidden = !message;
}

function setLoginBusy(busy) {
  state.loginBusy = Boolean(busy);
  if (!nodes.gateSubmit) return;
  nodes.gateSubmit.disabled = state.loginBusy;
  nodes.gateSubmit.textContent = state.loginBusy ? '验证中…' : '进入控制台';
}

/** 回登录门：停状态条、卸视图、隐藏外壳（token 已由调用方处理） */
function showLoginGate(message) {
  state.loggedIn = false;
  stopStatusTimer();
  if (state.view && typeof state.view.unmount === 'function') {
    try {
      state.view.unmount();
    } catch (error) {
      console.warn('[router] 卸载视图失败', error);
    }
  }
  state.view = null;
  if (nodes.shell) nodes.shell.hidden = true;
  if (nodes.gate) nodes.gate.hidden = false;
  if (nodes.viewRoot) {
    nodes.viewRoot.innerHTML = '';
    nodes.viewRoot.removeAttribute('data-route');
    nodes.viewRoot.setAttribute('aria-busy', 'false');
  }
  showLoginError(message || '');
  if (nodes.gateInput) {
    globalThis.setTimeout(() => {
      if (nodes.gateInput && !nodes.gateInput.hidden) nodes.gateInput.focus();
    }, 0);
  }
}

/** 进应用外壳：隐登录门、起状态条、渲染当前路由 */
function enterShell() {
  state.loggedIn = true;
  if (nodes.gate) nodes.gate.hidden = true;
  if (nodes.shell) nodes.shell.hidden = false;
  showLoginError('');
  setLoginBusy(false);
  startStatusTimer();
  refreshStatus();
  const parsed = parseHash();
  if (!parsed.name) {
    // 进入控制台默认落到运行台；hash-only 替换不触发整页刷新
    window.location.replace('#/' + DEFAULT_ROUTE);
    return;
  }
  renderRoute();
}

/** 登录门提交：验 token -> 存 localStorage -> 进外壳 */
async function handleLogin(event) {
  if (event) event.preventDefault();
  if (state.loginBusy) return;
  const token = nodes.gateInput ? nodes.gateInput.value.trim() : '';
  if (!token) {
    showLoginError('请输入 API token（服务端明文见 api_data/api_token.txt）');
    if (nodes.gateInput) nodes.gateInput.focus();
    return;
  }
  setLoginBusy(true);
  showLoginError('');
  try {
    await api.verifyToken(token);
  } catch (error) {
    setLoginBusy(false);
    const message = error instanceof api.ApiError
      ? error.actionText
      : '登录失败：' + (error && error.message ? error.message : String(error));
    showLoginError(message);
    return;
  }
  api.setToken(token);
  if (nodes.gateInput) nodes.gateInput.value = '';
  setLoginBusy(false);
  enterShell();
}

/** 退出登录：清 token 回登录门（hash 保留，重新登录回到同一页） */
function logout() {
  api.clearToken();
  showLoginGate('已退出登录：token 已从 localStorage 清除');
}

function bindEvents() {
  if (nodes.gateForm) nodes.gateForm.addEventListener('submit', handleLogin);
  if (nodes.refreshStatus) {
    nodes.refreshStatus.addEventListener('click', () => {
      refreshStatus();
    });
  }
  if (nodes.logout) nodes.logout.addEventListener('click', logout);
  window.addEventListener('hashchange', () => {
    if (state.loggedIn) renderRoute();
  });
  // 401：api.js 已经清掉本地 token，这里只负责把界面拉回登录门
  document.addEventListener(api.UNAUTHORIZED_EVENT, (event) => {
    const detail = (event && event.detail) || {};
    const hint = detail.hint ? '：' + detail.hint : '';
    showLoginGate('登录已失效，请重新输入 API token' + hint);
  });
}

/** 启动：有 token 就先验一次（假 token 直接回登录门），验过才进外壳 */
async function boot() {
  bindEvents();
  if (!api.hasToken()) {
    showLoginGate('');
    return;
  }
  try {
    await api.verifyToken();
  } catch (error) {
    const unauthorized = error instanceof api.ApiError && (error.status === 401 || error.errCode === 'unauthorized');
    if (unauthorized) {
      api.clearToken();
      showLoginGate('保存的 token 已失效，请重新输入');
      return;
    }
    // 网络不可用：token 保留，照常进外壳，状态条会显示 API 离线
    console.warn('[router] 启动校验失败，按离线处理', error);
  }
  enterShell();
}

/** 测试与调试钩子：Playwright 冒烟用它确认路由切换没有整页刷新 */
globalThis.__kunkunRouter = Object.freeze({
  current: () => state.route,
  routes: () => Object.keys(VIEW_REGISTRY),
  loggedIn: () => state.loggedIn,
});

boot().catch((error) => {
  console.error('[router] 启动失败', error);
});
