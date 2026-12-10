/**
 * SCOPE WebUI · 同源 API 客户端（T4 骨架）
 *
 * 约定（计划书 5.1 / 6.1 / 6.4 节）：
 * - 所有请求同源发往 /api/v1，鉴权走 Authorization: Bearer <token>；
 * - token 只存 localStorage（键 kunkun.api.token），不进 URL、不进 Cookie；
 * - 成功判定为 HTTP 2xx 且信封 code === 0，其余一律抛 ApiError；
 * - ApiError.hint 是给用户看的「下一步怎么办」中文提示，err_code 是稳定机器码；
 * - 401 会清掉本地 token 并派发 UNAUTHORIZED_EVENT，由 router.js 回登录门。
 *
 * 本文件零依赖、零构建，直接在浏览器里以 ES Module 加载。
 */

/** 对外 API 前缀（与 api_service/config.py 的 API_PREFIX 保持一致） */
export const API_PREFIX = '/api/v1';

/** token 在 localStorage 里的键名 */
export const TOKEN_STORAGE_KEY = 'kunkun.api.token';

/** 401 事件名：api.js 派发，router.js 监听后回登录门 */
export const UNAUTHORIZED_EVENT = 'kunkun:unauthorized';

/**
 * err_code -> 中文可行动提示（服务端 14 个稳定错误码 + 网络兜底）。
 * 提示里只写「用户接下来该做什么」，不重复服务端 message。
 */
export const ERR_CODE_HINTS = Object.freeze({
  unauthorized: 'token 无效或已吊销：请在登录门重新输入（明文见服务端 api_data/api_token.txt）',
  forbidden_scope: '当前 token 缺少所需 scope：换一个带该权限的 token 后重试，或请管理员签发',
  rate_limited: '请求过于频繁：按 Retry-After 秒数等待后重试，或降低并发/轮询频率',
  queue_full: '任务队列已满：等运行中的任务结束，或减少同时提交的任务数',
  invalid_spec: '参数未通过校验：按返回的 message / data.fields 修正字段后重试',
  invalid_target_url: '目标或回调地址不被接受：只支持 http/https 公网地址，检查拼写与端口',
  device_pool_empty: '该模式的设备池为空：换模式，或补充设备库后重试预演/运行',
  proxy_unreachable: '代理不可用：确认协议、地址、端口与账号密码，或换一条代理',
  browser_launch_failed: '浏览器启动失败：检查内核路径、专注/无头模式与代理设置',
  vision_budget_exceeded: '视觉识别次数超出预算：调低视觉预算或减少自动验证码/自动点击',
  task_timeout: '任务超时：检查目标站点可达性，或调大单任务超时时间',
  cancelled: '任务或资源状态已变更：刷新列表后重试',
  not_found: '目标资源不存在：确认 task_id / token_id 是否正确，产物可能已过期清理',
  internal_error: '服务端内部错误：记录 request_id 后稍后重试，持续出现请查服务端日志',
  network_error: '连不上 API 服务：确认 SCOPE API 正在运行，且本页面与它同源访问',
});

/** HTTP 状态码 -> err_code（与服务端 errors.HTTP_STATUS_ERR_CODE 对齐，用于非信封响应兜底） */
const HTTP_STATUS_ERR_CODE = Object.freeze({
  400: 'invalid_spec',
  401: 'unauthorized',
  403: 'forbidden_scope',
  404: 'not_found',
  405: 'not_found',
  409: 'cancelled',
  413: 'invalid_spec',
  415: 'invalid_spec',
  422: 'invalid_spec',
  429: 'rate_limited',
  500: 'internal_error',
  502: 'browser_launch_failed',
  503: 'internal_error',
  504: 'task_timeout',
});

/**
 * 统一的接口错误对象：status/errCode 给程序判断，hint/actionText 给用户看。
 */
export class ApiError extends Error {
  constructor(message, options) {
    const opts = options || {};
    super(String(message || '接口调用失败'));
    this.name = 'ApiError';
    this.status = Number(opts.status) || 0;
    this.code = Number.isFinite(Number(opts.code)) ? Number(opts.code) : this.status;
    this.errCode = String(opts.errCode || '');
    this.hint = String(opts.hint || ERR_CODE_HINTS[this.errCode] || '');
    this.retriable = Boolean(opts.retriable);
    this.fields = Array.isArray(opts.fields) ? opts.fields : [];
    this.requestId = String(opts.requestId || '');
    this.retryAfter = Number(opts.retryAfter) || 0;
    this.method = String(opts.method || 'GET');
    this.url = String(opts.url || '');
    this.data = opts.data === undefined ? null : opts.data;
  }

  /** 面向用户的一行提示：服务端 message + 下一步动作 */
  get actionText() {
    return this.hint ? this.message + '（' + this.hint + '）' : this.message;
  }
}

/** 读取本地 token（隐私模式等取不到时按未登录处理） */
export function getToken() {
  try {
    return String(window.localStorage.getItem(TOKEN_STORAGE_KEY) || '');
  } catch (error) {
    return '';
  }
}

/** 写入本地 token（登出/401 时必须清掉） */
export function setToken(token) {
  const value = String(token || '').trim();
  if (!value) return;
  try {
    window.localStorage.setItem(TOKEN_STORAGE_KEY, value);
  } catch (error) {
    console.warn('[api] token 写入 localStorage 失败', error);
  }
}

/** 清除本地 token */
export function clearToken() {
  try {
    window.localStorage.removeItem(TOKEN_STORAGE_KEY);
  } catch (error) {
    console.warn('[api] token 清除失败', error);
  }
}

/** 是否已保存 token（仅代表本地有值，真假由 verifyToken 判定） */
export function hasToken() {
  return getToken() !== '';
}

/** 拼 URL：base 为空表示根级端点（/healthz），query 里跳过空值 */
function buildUrl(path, options) {
  const opts = options || {};
  const base = opts.base === undefined ? API_PREFIX : String(opts.base);
  const raw = String(path || '');
  const url = raw.startsWith('/') ? base + raw : base + '/' + raw;
  const query = opts.query;
  if (!query) return url;
  const search = new URLSearchParams();
  Object.keys(query).forEach((key) => {
    const value = query[key];
    if (value === undefined || value === null || value === '') return;
    if (Array.isArray(value)) {
      value.forEach((item) => search.append(key, String(item)));
      return;
    }
    search.append(key, String(value));
  });
  const qs = search.toString();
  return qs ? url + '?' + qs : url;
}

/** 读取响应体为信封；非 JSON（例如 404 的 HTML）时降级成 message 片段 */
async function readEnvelope(response) {
  let text = '';
  try {
    text = await response.text();
  } catch (error) {
    return {};
  }
  if (!text) return {};
  try {
    const parsed = JSON.parse(text);
    return parsed && typeof parsed === 'object' ? parsed : { data: parsed };
  } catch (error) {
    return { message: text.slice(0, 200) };
  }
}

/** 派发 401 事件（路由据此回登录门，api.js 自己不碰 DOM 结构） */
function notifyUnauthorized(detail) {
  if (typeof document === 'undefined' || typeof CustomEvent !== 'function') return;
  document.dispatchEvent(new CustomEvent(UNAUTHORIZED_EVENT, { detail: detail }));
}

/**
 * 发一次请求并返回完整信封（需要 request_id 等元信息时用它）。
 *
 * options：
 *   method/headers/query/body/signal   常规 fetch 语义（body 自动 JSON 序列化）
 *   token        显式 token（登录校验用；此时 401 不改动已保存的 token）
 *   auth=false   免鉴权端点（/healthz、/version、/tools.json）
 *   base=''      根级端点（不要 /api/v1 前缀）
 *   okStatus[]   允许的非 2xx 状态（例如 /healthz 的 503）
 *   allowErrorCode[]  与 okStatus 配套：这些 code 不当作异常
 *   notifyUnauthorized=false  使用已保存 token 且 401 时，不要派发回登录门事件
 *   timeoutMs    超时毫秒（0 = 不设，长任务轮询自己控制）
 */
export async function requestEnvelope(path, options) {
  const opts = options || {};
  const method = String(opts.method || 'GET').toUpperCase();
  const url = buildUrl(path, opts);
  const auth = opts.auth !== false;
  const explicitToken = typeof opts.token === 'string' && opts.token.trim() !== '';
  const token = auth ? (explicitToken ? opts.token.trim() : getToken()) : '';
  if (auth && !token) {
    throw new ApiError('尚未登录：请先输入 API token', {
      status: 401,
      code: 401,
      errCode: 'unauthorized',
      method: method,
      url: url,
    });
  }
  const headers = Object.assign({ Accept: 'application/json' }, opts.headers || {});
  if (token) headers.Authorization = 'Bearer ' + token;
  const payload = opts.body === undefined ? undefined : JSON.stringify(opts.body);
  if (payload !== undefined) headers['Content-Type'] = 'application/json';

  const timeoutMs = Number(opts.timeoutMs) || 0;
  let timer = 0;
  let signal = opts.signal;
  if (timeoutMs > 0 && !signal && typeof AbortController === 'function') {
    const controller = new AbortController();
    signal = controller.signal;
    timer = globalThis.setTimeout(() => controller.abort(), timeoutMs);
  }

  let response;
  try {
    response = await globalThis.fetch(url, {
      method: method,
      headers: headers,
      credentials: 'same-origin',
      body: payload,
      signal: signal,
    });
  } catch (error) {
    const aborted = error && error.name === 'AbortError';
    throw new ApiError(aborted ? '请求超时' : '无法连接 API 服务', {
      status: 0,
      errCode: aborted ? 'task_timeout' : 'network_error',
      method: method,
      url: url,
    });
  } finally {
    if (timer) globalThis.clearTimeout(timer);
  }

  const envelope = await readEnvelope(response);
  const status = Number(response.status) || 0;
  const code = Number.isFinite(Number(envelope.code)) ? Number(envelope.code) : status;
  const okStatus = Array.isArray(opts.okStatus) ? opts.okStatus : [];
  const accepted = response.ok || okStatus.indexOf(status) >= 0;
  const allowErrorCode = Array.isArray(opts.allowErrorCode) ? opts.allowErrorCode : [];
  const tolerated = allowErrorCode.indexOf(code) >= 0;
  if (accepted && code === 0) return envelope;
  if (accepted && tolerated) return envelope;

  const errCode = String(
    envelope.err_code || HTTP_STATUS_ERR_CODE[status] || (status >= 500 ? 'internal_error' : 'invalid_spec')
  );
  const fields = envelope.data && Array.isArray(envelope.data.fields) ? envelope.data.fields : [];
  const error = new ApiError(
    String(envelope.message || method + ' ' + url + ' 失败（HTTP ' + status + '）'),
    {
      status: status,
      code: code,
      errCode: errCode,
      hint: envelope.hint || ERR_CODE_HINTS[errCode] || '',
      retriable: envelope.retriable,
      fields: fields,
      requestId: envelope.request_id || response.headers.get('X-Request-Id') || '',
      retryAfter: Number(response.headers.get('Retry-After')) || 0,
      method: method,
      url: url,
      data: envelope.data === undefined ? null : envelope.data,
    }
  );
  if (status === 401 && !explicitToken) {
    // 只处理「已保存的 token 失效」：显式传 token 的调用方（登录门校验、调试探针）
    // 自己决定怎么反馈，不能把已进控制台的用户踢回登录门。
    clearToken();
    if (opts.notifyUnauthorized !== false) {
      notifyUnauthorized({ errCode: errCode, message: error.message, hint: error.hint });
    }
  }
  throw error;
}

/** 发一次请求并只返回信封里的 data（绝大多数视图只需要 data） */
export async function request(path, options) {
  const envelope = await requestEnvelope(path, options);
  return envelope.data === undefined ? null : envelope.data;
}

/** GET 简写 */
export function getJSON(path, options) {
  return request(path, Object.assign({}, options || {}, { method: 'GET' }));
}

/** POST 简写（body 自动 JSON 序列化） */
export function postJSON(path, body, options) {
  return request(path, Object.assign({}, options || {}, { method: 'POST', body: body }));
}

/** 健康检查（根级 /healthz，免鉴权；503 未就绪也是可用信息，不抛异常） */
export async function getHealth() {
  const envelope = await requestEnvelope('/healthz', {
    base: '',
    auth: false,
    okStatus: [200, 503],
    allowErrorCode: [503],
  });
  return envelope.data === undefined ? null : envelope.data;
}

/** 版本信息（免鉴权） */
export function getVersion(options) {
  return request('/version', Object.assign({}, options || {}, { auth: false }));
}

/** 能力清单（需要 read scope，适合当「token 是否有效」的探针） */
export function getCapabilities(options) {
  return request('/capabilities', Object.assign({}, options || {}, { method: 'GET' }));
}

/**
 * 校验 token：显式带 token 打 /capabilities（read scope）。
 * 不传 token 时校验 localStorage 里保存的那一个（启动时用）。
 */
export function verifyToken(token) {
  return request('/capabilities', {
    method: 'GET',
    token: token,
    notifyUnauthorized: false,
  });
}

/** 便捷命名空间：视图层可以 import { api } 一次拿全 */
export const api = Object.freeze({
  API_PREFIX: API_PREFIX,
  TOKEN_STORAGE_KEY: TOKEN_STORAGE_KEY,
  UNAUTHORIZED_EVENT: UNAUTHORIZED_EVENT,
  ERR_CODE_HINTS: ERR_CODE_HINTS,
  ApiError: ApiError,
  request: request,
  requestEnvelope: requestEnvelope,
  getJSON: getJSON,
  postJSON: postJSON,
  getHealth: getHealth,
  getVersion: getVersion,
  getCapabilities: getCapabilities,
  verifyToken: verifyToken,
  getToken: getToken,
  setToken: setToken,
  clearToken: clearToken,
  hasToken: hasToken,
});
