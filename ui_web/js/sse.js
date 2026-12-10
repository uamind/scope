/**
 * SCOPE WebUI · 事件流（SSE）客户端（T6 任务流 / T3 实例流）
 *
 * 为什么不是原生 EventSource：
 * - 本服务用 Authorization: Bearer 鉴权，而 EventSource 不支持自定义请求头；
 * - 项目约束写明「token 不放 URL」，所以不能退化成 ?access_token=；
 * - 这里用 fetch + ReadableStream 读取同一份 SSE 线格式（event/id/data 三段帧），
 *   因此「带 Last-Event-ID 续传」这件事反而能显式做出来并被测试断言。
 *
 * 能力：
 * 1. 增量解析 SSE 帧（跨 chunk 边界安全），按 seq 升序去重追加（重复 seq 丢弃）；
 * 2. 断线指数退避重连（400ms → 800ms → 1.6s …，封顶 8s），续传带 Last-Event-ID 头
 *    与 ?since_seq=，服务端取两者较大值；
 * 3. 终态事件（task.succeeded/failed/cancelled/timed_out）立刻关闭，不再重连；
 * 4. SSE 连续失败达上限后自动降级为 ?format=json 轮询兜底；
 * 5. 401 清 token 并派发 api.js 的 kunkun:unauthorized，由路由回登录门。
 *
 * 本文件零依赖（只 import api.js 的常量与 token 辅助函数），零构建。
 */
import { API_PREFIX, UNAUTHORIZED_EVENT, clearToken, getToken } from './api.js';

/** 终态事件类型（与 api_service/events.py 的 TERMINAL_EVENT_TYPES 一致） */
export const TERMINAL_EVENT_TYPES = Object.freeze([
  'task.succeeded',
  'task.failed',
  'task.cancelled',
  'task.timed_out',
]);

/** 是否为终态事件 */
export function isTerminalEventType(type) {
  return TERMINAL_EVENT_TYPES.indexOf(String(type || '')) >= 0;
}

/**
 * 解析一个 SSE 帧（不含结尾空行）：
 *   event: task.started
 *   id: 3
 *   data: {"seq":3,...}
 * 返回 { event, id, data }；纯注释帧（心跳分隔）返回 null。
 */
export function parseSseFrame(raw) {
  const text = String(raw || '');
  if (!text.trim()) return null;
  const frame = { event: 'message', id: '', data: '' };
  text.split('\n').forEach((line) => {
    if (!line || line.charAt(0) === ':') return; // 以冒号开头是注释/心跳占位
    const colon = line.indexOf(':');
    const field = colon >= 0 ? line.slice(0, colon) : line;
    let value = colon >= 0 ? line.slice(colon + 1) : '';
    if (value.charAt(0) === ' ') value = value.slice(1);
    if (field === 'event') frame.event = value;
    else if (field === 'id') frame.id = value;
    else if (field === 'data') frame.data = frame.data ? frame.data + '\n' + value : value;
  });
  if (!frame.data && frame.event === 'message') return null;
  return frame;
}

/** 增量帧解析器：push(chunk) 里按空行切帧，flush() 处理结尾残帧 */
export function createSseParser(onFrame) {
  let buffer = '';
  function drain() {
    let index = buffer.indexOf('\n\n');
    while (index >= 0) {
      const raw = buffer.slice(0, index);
      buffer = buffer.slice(index + 2);
      const frame = parseSseFrame(raw);
      if (frame) onFrame(frame);
      index = buffer.indexOf('\n\n');
    }
  }
  return {
    push(chunk) {
      buffer += String(chunk || '');
      drain();
    },
    flush() {
      const rest = buffer;
      buffer = '';
      const frame = parseSseFrame(rest);
      if (frame) onFrame(frame);
    },
  };
}

/** 把事件 JSON 统一成 { seq, type, at, data }，容忍脏数据 */
function normalizeEvent(payload, fallbackSeq) {
  const source = payload && typeof payload === 'object' ? payload : {};
  const seq = Number(
    source.seq === undefined || source.seq === null ? fallbackSeq : source.seq
  );
  return {
    seq: Number.isFinite(seq) ? seq : 0,
    taskId: source.task_id ? String(source.task_id) : '',
    type: String(source.type || 'message'),
    at: source.at ? String(source.at) : '',
    data: source.data && typeof source.data === 'object' ? source.data : {},
  };
}

/** 401 处理：清 token + 通知路由回登录门 */
function handleUnauthorized(hint) {
  clearToken();
  if (typeof document !== 'undefined' && typeof CustomEvent === 'function') {
    document.dispatchEvent(
      new CustomEvent(UNAUTHORIZED_EVENT, {
        detail: { errCode: 'unauthorized', hint: hint || '事件流鉴权失败，请重新登录' },
      })
    );
  }
}

/**
 * SSE 传输内核（任务流与实例观察台共用）。
 *
 * 只负责「连上、读帧、断线退避重连、收尾」这四件事；事件怎么归一化、
 * 怎么去重、哪种事件算终态，全部由调用方的 accept(frame, payload) 决定。
 *
 * config：
 *   url()                     每次连接时计算的地址（含续传参数；空串=直接报错）
 *   lastSeq()                 当前已收到的最大 seq（用于 Last-Event-ID 与状态上报）
 *   accept(frame, payload)    返回 {progress, terminal, event}
 *                             progress=true 表示这条连接确实在干活（退避计数归零）
 *   onStatus/onError/onTerminal、maxAttempts/baseDelayMs/maxDelayMs/fetchImpl 同旧接口
 *
 * 返回 { close(), attempt(), lastEventId(), isClosed() }
 */
function createEventStreamCore(config) {
  const opts = config || {};
  const fetchImpl = opts.fetchImpl || function () {
    return globalThis.fetch.apply(globalThis, arguments);
  };
  const maxAttempts = Number(opts.maxAttempts) > 0 ? Number(opts.maxAttempts) : 6;
  const baseDelayMs = Number(opts.baseDelayMs) > 0 ? Number(opts.baseDelayMs) : 400;
  const maxDelayMs = Number(opts.maxDelayMs) > 0 ? Number(opts.maxDelayMs) : 8000;

  let attempt = 0;
  let closed = false;
  let timer = 0;
  let controller = null;
  let terminalSeen = false;

  function lastSeq() {
    return typeof opts.lastSeq === 'function' ? Number(opts.lastSeq()) || 0 : 0;
  }

  function status(state) {
    if (!opts.onStatus) return;
    opts.onStatus({ state: state, attempt: attempt, lastEventSeq: lastSeq() });
  }

  function stop() {
    closed = true;
    if (timer) {
      globalThis.clearTimeout(timer);
      timer = 0;
    }
    if (controller) {
      try {
        controller.abort();
      } catch (error) {
        /* AbortController 已取消，忽略 */
      }
      controller = null;
    }
  }

  /** 一条新事件 = 这条连接真的通了：退避计数归零（只在 200 响应上归零会被坏网关骗住） */
  function acceptFrame(frame) {
    let payload = null;
    try {
      payload = JSON.parse(frame.data);
    } catch (error) {
      payload = null;
    }
    const outcome = (opts.accept && opts.accept(frame, payload)) || {};
    if (outcome.progress) attempt = 0;
    if (outcome.terminal && !terminalSeen) {
      terminalSeen = true;
      stop();
      status('closed');
      if (opts.onTerminal) opts.onTerminal(outcome.event);
    }
    return outcome;
  }

  function scheduleReconnect() {
    if (closed || terminalSeen) return;
    if (attempt >= maxAttempts) {
      status('error');
      if (opts.onError) {
        opts.onError({ reason: 'retry_exhausted', attempt: attempt });
      }
      return;
    }
    const delayMs = Math.min(maxDelayMs, baseDelayMs * Math.pow(2, attempt));
    attempt += 1;
    status('reconnecting');
    timer = globalThis.setTimeout(function () {
      timer = 0;
      connect();
    }, delayMs);
  }

  async function connect() {
    if (closed) return;
    const url = typeof opts.url === 'function' ? String(opts.url() || '') : '';
    if (!url) {
      status('error');
      return;
    }
    status('connecting');
    controller = typeof AbortController === 'function' ? new AbortController() : null;
    const headers = Object.assign(
      { Accept: 'text/event-stream', 'Cache-Control': 'no-cache' },
      typeof opts.headers === 'function' ? opts.headers() || {} : {}
    );
    const token = getToken();
    if (token) headers.Authorization = 'Bearer ' + token;
    const since = lastSeq();
    if (since > 0) headers['Last-Event-ID'] = String(since);

    let response;
    try {
      response = await fetchImpl(url, {
        method: 'GET',
        headers: headers,
        credentials: 'same-origin',
        cache: 'no-store',
        signal: controller ? controller.signal : undefined,
      });
    } catch (error) {
      if (closed) return;
      scheduleReconnect();
      return;
    }

    if (response.status === 401) {
      handleUnauthorized('事件流鉴权失效，请重新登录');
      stop();
      status('error');
      return;
    }
    if (response.status === 404) {
      stop();
      status('error');
      if (opts.onError) opts.onError({ reason: 'not_found', attempt: attempt });
      return;
    }
    if (!response.ok || !response.body) {
      scheduleReconnect();
      return;
    }

    status('open');
    const parser = createSseParser(acceptFrame);
    const reader = response.body.getReader();
    const decoder = new TextDecoder('utf-8');
    try {
      for (;;) {
        const chunk = await reader.read();
        if (chunk.done) break;
        parser.push(decoder.decode(chunk.value, { stream: true }));
      }
      parser.flush();
    } catch (error) {
      if (closed) return;
      scheduleReconnect();
      return;
    }
    if (closed) return;
    // 服务端正常结束但没给终态：按断线处理，继续续传（终态才会 stop）
    scheduleReconnect();
  }

  connect();

  return {
    close() {
      stop();
      status('closed');
    },
    attempt() {
      return attempt;
    },
    lastEventId() {
      return lastSeq();
    },
    isClosed() {
      return closed;
    },
  };
}

/** 组装事件流地址（since_seq 只在续传时带，首连保持干净 URL） */
function eventsUrl(taskId, sinceSeq, query) {
  const base = API_PREFIX + '/tasks/' + encodeURIComponent(taskId) + '/events';
  const params = [];
  if (query) params.push(query);
  if (sinceSeq > 0) params.push('since_seq=' + encodeURIComponent(String(sinceSeq)));
  return params.length ? base + '?' + params.join('&') : base;
}

/**
 * 打开任务事件流。
 *
 * options：
 *   taskId          必填
 *   sinceSeq        起始 seq（默认 0；断线重连由内部维护）
 *   onEvent(event)  去重后的新事件（{seq,type,at,data}）
 *   onTerminal(event) 终态事件（收到后自动关闭，不再重连）
 *   onStatus(status) {state: 'connecting'|'open'|'reconnecting'|'closed'|'error', attempt, delayMs}
 *   onHeartbeat()   心跳（可选，用于界面显示「刚刚有活动」）
 *   maxAttempts     SSE 连续失败上限（默认 6，超过后由 openTaskEvents 决定是否降级）
 *   baseDelayMs     退避基数（默认 400ms）
 *   maxDelayMs      退避上限（默认 8000ms）
 *   fetchImpl       注入 fetch（测试用，默认 globalThis.fetch）
 *
 * 返回 { close(), lastEventId(), attempt(), mode() }
 */
export function openTaskEventStream(options) {
  const opts = options || {};
  const taskId = String(opts.taskId || '');
  let lastSeq = Number(opts.sinceSeq) > 0 ? Number(opts.sinceSeq) : 0;

  /**
   * 事件入口：按 seq 去重后交给调用方；终态立即关流。
   * 语义与 T6 完全一致，只是把「建连 / 读流 / 重连」交给了 createEventStreamCore。
   */
  function accept(frame, payload) {
    const event = normalizeEvent(payload, frame.id);
    if (!event) return { progress: false };
    if (event.seq > 0 && event.seq <= lastSeq) return { progress: false }; // 重复事件（重连补发）直接丢
    if (event.seq > 0) lastSeq = event.seq;
    // 收到新事件 = 这条连接真的通了，退避计数归零（只在 200 响应上归零会被
    // 「连上就断」的坏网关骗住，导致永远重试而不降级）
    const progress = event.seq > 0;
    if (event.type === 'heartbeat') {
      if (opts.onHeartbeat) opts.onHeartbeat(event);
      return { progress: progress };
    }
    if (opts.onEvent) opts.onEvent(event);
    if (isTerminalEventType(event.type)) {
      return { progress: true, terminal: true, event: event };
    }
    return { progress: progress };
  }

  const core = createEventStreamCore({
    url: function () {
      return taskId ? eventsUrl(taskId, lastSeq, 'format=sse') : '';
    },
    lastSeq: function () {
      return lastSeq;
    },
    accept: accept,
    onStatus: opts.onStatus,
    onError: opts.onError,
    onTerminal: opts.onTerminal,
    maxAttempts: opts.maxAttempts,
    baseDelayMs: opts.baseDelayMs,
    maxDelayMs: opts.maxDelayMs,
    fetchImpl: opts.fetchImpl,
  });

  return {
    close() {
      core.close();
    },
    lastEventId() {
      return lastSeq;
    },
    attempt() {
      return core.attempt();
    },
    mode() {
      return 'sse';
    },
  };
}

// ---------------------------------------------------------------------------
// 实例观察台事件（T3 · 需求 §4.4 / §5.6）
//
// 与任务流共用同一套传输内核，差异只有三点：
// 1. 事件名来自 SSE 帧的 event 字段（data 里没有 type），四种事件见 INSTANCE_EVENT_TYPES；
// 2. instance.frame 不带 id、不参与 seq 去重与续传，只保留最新帧（丢帧不补发）；
// 3. instance.closed 是终态：收到即关流，不再重连。
// ---------------------------------------------------------------------------

/** 观察台的四种事件（§5.6） */
export const INSTANCE_EVENT_TYPES = Object.freeze([
  'instance.status',
  'instance.frame',
  'instance.action',
  'instance.closed',
]);

/** 帧事件名（唯一没有 id / seq 的事件） */
export const INSTANCE_FRAME_EVENT = 'instance.frame';

/** 实例关闭事件名（终态） */
export const INSTANCE_CLOSED_EVENT = 'instance.closed';

/**
 * 把 instance.frame 的 data 归一化成渲染层直接可用的帧对象（§4.4 FR-4.5 元数据）。
 *
 * 输入（§5.6）：
 *   {target_id, format, width, height, device_width, device_height,
 *    page_scale_factor, scroll_offset_x, scroll_offset_y, data(base64)}
 * 输出：
 *   {targetId, format, mime, dataUrl, data, width, height,
 *    viewportWidth, viewportHeight, dpr, scrollX, scrollY, bytes, at}
 *
 * 缺省口径：视口宽高回落到帧自身尺寸、DPR 回落 1、滚动偏移回落 0；
 * 观察台坐标换算只用这些字段（帧自然尺寸 + 视口 CSS 尺寸，§7.8）。
 */
export function parseInstanceFrame(payload) {
  const source = payload && typeof payload === 'object' ? payload : {};
  const width = Number(source.width) > 0 ? Number(source.width) : 0;
  const height = Number(source.height) > 0 ? Number(source.height) : 0;
  const viewportWidth = Number(source.device_width) > 0 ? Number(source.device_width) : width;
  const viewportHeight = Number(source.device_height) > 0 ? Number(source.device_height) : height;
  const format = String(source.format || 'jpeg').toLowerCase();
  const mime = format === 'png' ? 'image/png' : 'image/jpeg';
  const data = String(source.data || '');
  const dpr = Number(source.page_scale_factor) > 0 ? Number(source.page_scale_factor) : 1;
  return {
    targetId: source.target_id ? String(source.target_id) : '',
    format: format,
    mime: mime,
    dataUrl: data ? 'data:' + mime + ';base64,' + data : '',
    data: data,
    width: width,
    height: height,
    viewportWidth: viewportWidth,
    viewportHeight: viewportHeight,
    dpr: dpr,
    scrollX: Number(source.scroll_offset_x) || 0,
    scrollY: Number(source.scroll_offset_y) || 0,
    // base64 每 4 个字符 3 字节：只用来说明「这一帧多大」，不参与渲染
    bytes: data ? Math.round((data.length * 3) / 4) : 0,
    at: source.at ? String(source.at) : '',
  };
}

/**
 * 归一化一条实例事件：event 名取 SSE 帧的 event 字段，seq 取 data.seq 或 SSE id。
 * 返回 null 表示这条帧没有可用信息（例如没有 payload 的纯注释帧）。
 *
 * instance.frame 的 data 换成了 parseInstanceFrame 的结果，且 seq 恒为 0；
 * 其余事件 data 原样透传（status / action / closed 的字段由服务端定义）。
 */
export function normalizeInstanceEvent(frame, payload) {
  const sseFrame = frame && typeof frame === 'object' ? frame : {};
  const source = payload && typeof payload === 'object' ? payload : {};
  const type = String(
    sseFrame.event && sseFrame.event !== 'message' ? sseFrame.event : source.type || 'message'
  );
  if (type === INSTANCE_FRAME_EVENT) {
    const data = parseInstanceFrame(source);
    if (!data.data) return null;
    return {
      type: type,
      seq: 0, // 帧不带 seq：不参与去重与续传（§5.6 约定）
      instanceId: source.instance_id ? String(source.instance_id) : '',
      at: data.at,
      data: data,
    };
  }
  const seq = Number(
    source.seq === undefined || source.seq === null ? sseFrame.id : source.seq
  );
  return {
    type: type,
    seq: Number.isFinite(seq) ? seq : 0,
    instanceId: source.instance_id ? String(source.instance_id) : '',
    at: source.at ? String(source.at) : '',
    data: source,
  };
}

/** 实例事件轮询间隔（§4.4 FR-4.2 兜底：1500ms 增量轮询） */
export const INSTANCE_POLL_INTERVAL_MS = 1500;

/**
 * 组装实例事件流地址：
 *   format=sse  实时流（默认）
 *   format=json 增量轮询兜底（与 SSE 的 data 同形）
 * 续传只对带 seq 的事件生效，帧永远只取最新。
 */
function instanceEventsUrl(instanceId, sinceSeq, format) {
  const base = API_PREFIX + '/instances/' + encodeURIComponent(instanceId) + '/events';
  const params = ['format=' + (format === 'json' ? 'json' : 'sse')];
  if (sinceSeq > 0) params.push('since_seq=' + encodeURIComponent(String(sinceSeq)));
  return base + '?' + params.join('&');
}

/**
 * 打开实例事件流（§5.6）：instance.status / instance.frame / instance.action / instance.closed。
 *
 * options：
 *   instanceId        必填
 *   sinceSeq          起始 seq（默认 0；断线重连由内部维护）
 *   onFrame(frame)    instance.frame（已归一化；只保留最新帧由调用方决定）
 *   onEvent(event)    status / action / closed（已按 seq 去重）
 *   onClosed(event)   instance.closed（收到后自动关流，不再重连）
 *   onStatus(status)  {state, attempt, lastEventSeq}
 *   maxAttempts / baseDelayMs / maxDelayMs / fetchImpl   同任务流
 *
 * 返回 { close(), lastEventId(), attempt(), mode() }
 */
export function openInstanceEventStream(options) {
  const opts = options || {};
  const instanceId = String(opts.instanceId || '');
  let lastSeq = Number(opts.sinceSeq) > 0 ? Number(opts.sinceSeq) : 0;

  function accept(frame, payload) {
    const event = normalizeInstanceEvent(frame, payload);
    if (!event) return { progress: false };
    if (event.type === INSTANCE_FRAME_EVENT) {
      // 帧不参与 seq 去重：每次到达都交给调用方，由它只保留最新一帧
      if (opts.onFrame) opts.onFrame(event.data, event);
      return { progress: true };
    }
    if (event.seq > 0 && event.seq <= lastSeq) return { progress: false };
    if (event.seq > 0) lastSeq = event.seq;
    if (opts.onEvent) opts.onEvent(event);
    if (event.type === INSTANCE_CLOSED_EVENT) {
      if (opts.onClosed) opts.onClosed(event);
      return { progress: true, terminal: true, event: event };
    }
    return { progress: event.seq > 0 };
  }

  const core = createEventStreamCore({
    url: function () {
      return instanceId ? instanceEventsUrl(instanceId, lastSeq, 'sse') : '';
    },
    lastSeq: function () {
      return lastSeq;
    },
    accept: accept,
    onStatus: opts.onStatus,
    onError: opts.onError,
    maxAttempts: opts.maxAttempts,
    baseDelayMs: opts.baseDelayMs,
    maxDelayMs: opts.maxDelayMs,
    fetchImpl: opts.fetchImpl,
  });

  return {
    close() {
      core.close();
    },
    lastEventId() {
      return lastSeq;
    },
    attempt() {
      return core.attempt();
    },
    mode() {
      return 'sse';
    },
  };
}

/**
 * 实例事件流降级：JSON 增量轮询（§5.1 GET /instances/{id}/events?format=json&since_seq=）。
 *
 * 服务端返回 {events:[{type,instance_id,seq,...}], count, since_seq, next_seq, terminal}，
 * 事件 data 与 SSE 同形（都带 type）；这里把每条 event 当成一帧 SSE 交给同一个
 * normalizeInstanceEvent，因此帧/去重/终态语义与 SSE 完全一致，调用方无需分支。
 *
 * options：
 *   instanceId        必填
 *   sinceSeq          起始 seq（默认 0）
 *   intervalMs        轮询间隔（默认 1500ms；连续失败按倍数退避，封顶 8s）
 *   onFrame(frame)    instance.frame（已归一化）
 *   onEvent(event)    status / action / closed（已按 seq 去重）
 *   onClosed(event)   instance.closed 或服务端 terminal=true（收到后停止轮询）
 *   onStatus(status)  {state:'open'|'closed'|'error', mode:'json', attempt, lastEventSeq}
 *   onError(error)    {reason:'not_found'|'retry_exhausted', attempt}
 *   maxFailures       连续失败上限（默认 6）
 *   fetchImpl         注入 fetch（测试用）
 *
 * 返回 { close(), lastEventId(), attempt(), mode() }
 */
export function pollInstanceEvents(options) {
  const opts = options || {};
  const instanceId = String(opts.instanceId || '');
  const fetchImpl = opts.fetchImpl || function () {
    return globalThis.fetch.apply(globalThis, arguments);
  };
  const intervalMs = Number(opts.intervalMs) > 0 ? Number(opts.intervalMs) : INSTANCE_POLL_INTERVAL_MS;
  const maxFailures = Number(opts.maxFailures) > 0 ? Number(opts.maxFailures) : 6;

  let lastSeq = Number(opts.sinceSeq) > 0 ? Number(opts.sinceSeq) : 0;
  let closed = false;
  let timer = 0;
  let failures = 0;
  let terminalSeen = false;

  function status(state) {
    if (!opts.onStatus) return;
    opts.onStatus({
      state: state,
      mode: 'json',
      attempt: failures,
      lastEventSeq: lastSeq,
      intervalMs: intervalMs,
    });
  }

  function stop() {
    closed = true;
    if (timer) {
      globalThis.clearTimeout(timer);
      timer = 0;
    }
  }

  /** 一条增量事件：与 SSE 帧走同一条归一化 + 去重路径 */
  function acceptPayload(payload) {
    if (!payload || typeof payload !== 'object') return;
    const frame = {
      event: payload.type ? String(payload.type) : 'message',
      id: payload.seq === undefined || payload.seq === null ? '' : String(payload.seq),
      data: '',
    };
    const event = normalizeInstanceEvent(frame, payload);
    if (!event) return;
    if (event.type === INSTANCE_FRAME_EVENT) {
      if (opts.onFrame) opts.onFrame(event.data, event);
      return;
    }
    if (event.seq > 0 && event.seq <= lastSeq) return;
    if (event.seq > 0) lastSeq = event.seq;
    if (opts.onEvent) opts.onEvent(event);
    if (event.type === INSTANCE_CLOSED_EVENT && !terminalSeen) {
      terminalSeen = true;
      stop();
      status('closed');
      if (opts.onClosed) opts.onClosed(event);
    }
  }

  function schedule() {
    if (closed) return;
    if (failures > maxFailures) {
      status('error');
      if (opts.onError) opts.onError({ reason: 'retry_exhausted', attempt: failures });
      return;
    }
    const delay = failures > 0 ? Math.min(8000, intervalMs * failures) : intervalMs;
    timer = globalThis.setTimeout(function () {
      timer = 0;
      tick();
    }, delay);
  }

  async function tick() {
    if (closed || !instanceId) return;
    const headers = { Accept: 'application/json', 'Cache-Control': 'no-cache' };
    const token = getToken();
    if (token) headers.Authorization = 'Bearer ' + token;
    let response;
    try {
      response = await fetchImpl(instanceEventsUrl(instanceId, lastSeq, 'json'), {
        method: 'GET',
        headers: headers,
        credentials: 'same-origin',
        cache: 'no-store',
      });
    } catch (error) {
      failures += 1;
      schedule();
      return;
    }
    if (response.status === 401) {
      handleUnauthorized('事件轮询鉴权失效，请重新登录');
      stop();
      status('error');
      return;
    }
    if (response.status === 404) {
      stop();
      status('error');
      if (opts.onError) opts.onError({ reason: 'not_found', attempt: failures });
      return;
    }
    if (!response.ok) {
      failures += 1;
      schedule();
      return;
    }
    failures = 0;
    let body = null;
    try {
      body = await response.json();
    } catch (error) {
      body = null;
    }
    const data = body && body.data ? body.data : null;
    const events = data && Array.isArray(data.events) ? data.events : [];
    events.forEach(acceptPayload);
    if (!closed && data) {
      const nextSeq = Number(data.next_seq);
      if (Number.isFinite(nextSeq) && nextSeq > lastSeq) lastSeq = nextSeq;
      if (data.terminal && !terminalSeen) {
        terminalSeen = true;
        stop();
        status('closed');
      }
    }
    schedule();
  }

  status('open');
  tick();

  return {
    close() {
      stop();
      status('closed');
    },
    lastEventId() {
      return lastSeq;
    },
    attempt() {
      return failures;
    },
    mode() {
      return 'json';
    },
  };
}

/**
 * 实例事件入口：先 SSE，连续失败后自动降级为 1.5s JSON 增量轮询。
 *
 * 语义与任务流 openTaskEvents 一致（SSE 优先、失败降级、降级后不再切回），
 * 只是实例流的帧事件仍然只交给 onFrame，由观察台决定「只保留最新一帧」。
 *
 * options：instanceId / sinceSeq / onFrame / onEvent / onClosed / onStatus /
 *          sseMaxAttempts(默认 3) / pollIntervalMs(默认 1500) / fetchImpl /
 *          baseDelayMs / maxDelayMs
 * 返回 { close(), mode(), lastEventId(), pollIntervalMs() }
 */
export function openInstanceEvents(options) {
  const opts = options || {};
  let fallback = null;
  let closed = false;
  let lastSeq = Number(opts.sinceSeq) > 0 ? Number(opts.sinceSeq) : 0;
  const pollIntervalMs = Number(opts.pollIntervalMs) > 0
    ? Number(opts.pollIntervalMs)
    : INSTANCE_POLL_INTERVAL_MS;

  const stream = openInstanceEventStream({
    instanceId: opts.instanceId,
    sinceSeq: lastSeq,
    fetchImpl: opts.fetchImpl,
    baseDelayMs: opts.baseDelayMs,
    maxDelayMs: opts.maxDelayMs,
    maxAttempts: opts.sseMaxAttempts || 3,
    onFrame(frame) {
      if (opts.onFrame) opts.onFrame(frame);
    },
    onEvent(event) {
      lastSeq = Math.max(lastSeq, Number(event.seq) || 0);
      if (opts.onEvent) opts.onEvent(event);
    },
    onClosed(event) {
      if (opts.onClosed) opts.onClosed(event);
    },
    onStatus(status) {
      // 降级之后 SSE 的收尾状态不再覆盖轮询状态
      if (fallback || closed) return;
      if (opts.onStatus) opts.onStatus(status);
    },
    onError(error) {
      if (closed || fallback) return;
      if (opts.onStatus) {
        opts.onStatus({
          state: 'fallback',
          mode: 'json',
          reason: error && error.reason,
          intervalMs: pollIntervalMs,
        });
      }
      fallback = pollInstanceEvents({
        instanceId: opts.instanceId,
        sinceSeq: lastSeq,
        intervalMs: pollIntervalMs,
        fetchImpl: opts.fetchImpl,
        onFrame(frame) {
          if (opts.onFrame) opts.onFrame(frame);
        },
        onEvent(event) {
          lastSeq = Math.max(lastSeq, Number(event.seq) || 0);
          if (opts.onEvent) opts.onEvent(event);
        },
        onClosed(event) {
          if (opts.onClosed) opts.onClosed(event);
        },
        onStatus: opts.onStatus,
      });
    },
  });

  return {
    close() {
      closed = true;
      stream.close();
      if (fallback) fallback.close();
    },
    mode() {
      return fallback ? 'json' : 'sse';
    },
    lastEventId() {
      return Math.max(lastSeq, fallback ? fallback.lastEventId() : 0);
    },
    pollIntervalMs() {
      return pollIntervalMs;
    },
  };
}

/**
 * JSON 增量轮询兜底（服务端 ?format=json 与 SSE 同形）。
 * options：taskId / sinceSeq / intervalMs(默认 1500) / onEvent / onTerminal / onStatus / fetchImpl
 * 返回 { close(), lastEventId(), mode() }
 */
export function pollTaskEvents(options) {
  const opts = options || {};
  const taskId = String(opts.taskId || '');
  const fetchImpl = opts.fetchImpl || function () {
    return globalThis.fetch.apply(globalThis, arguments);
  };
  const intervalMs = Number(opts.intervalMs) > 0 ? Number(opts.intervalMs) : 1500;
  let lastSeq = Number(opts.sinceSeq) > 0 ? Number(opts.sinceSeq) : 0;
  let closed = false;
  let timer = 0;
  let failures = 0;

  function status(state) {
    if (!opts.onStatus) return;
    opts.onStatus({ state: state, mode: 'json', lastEventSeq: lastSeq });
  }

  function stop() {
    closed = true;
    if (timer) {
      globalThis.clearTimeout(timer);
      timer = 0;
    }
  }

  function accept(payload) {
    const event = normalizeEvent(payload, 0);
    if (!event.seq || event.seq <= lastSeq) return false;
    lastSeq = event.seq;
    if (opts.onEvent) opts.onEvent(event);
    if (isTerminalEventType(event.type)) {
      stop();
      status('closed');
      if (opts.onTerminal) opts.onTerminal(event);
      return true;
    }
    return false;
  }

  async function tick() {
    if (closed || !taskId) return;
    let response;
    try {
      response = await fetchImpl(eventsUrl(taskId, lastSeq, 'format=json'), {
        method: 'GET',
        headers: {
          Accept: 'application/json',
          ...(function () {
            const token = getToken();
            return token ? { Authorization: 'Bearer ' + token } : {};
          })(),
        },
        credentials: 'same-origin',
        cache: 'no-store',
      });
    } catch (error) {
      failures += 1;
      schedule();
      return;
    }
    if (response.status === 401) {
      handleUnauthorized('事件轮询鉴权失效，请重新登录');
      stop();
      return;
    }
    if (!response.ok) {
      failures += 1;
      schedule();
      return;
    }
    failures = 0;
    let body = null;
    try {
      body = await response.json();
    } catch (error) {
      body = null;
    }
    const data = body && body.data ? body.data : null;
    const events = data && Array.isArray(data.events) ? data.events : [];
    let terminalHit = false;
    events.forEach(function (payload) {
      if (accept(payload)) terminalHit = true;
    });
    if (terminalHit || (data && data.terminal && events.length === 0)) {
      stop();
      if (terminalHit === false && !closed) {
        status('closed');
      }
      return;
    }
    schedule();
  }

  function schedule() {
    if (closed) return;
    const delay = Math.min(8000, intervalMs * Math.max(1, failures));
    timer = globalThis.setTimeout(function () {
      timer = 0;
      tick();
    }, delay);
  }

  status('open');
  tick();

  return {
    close() {
      stop();
      status('closed');
    },
    lastEventId() {
      return lastSeq;
    },
    mode() {
      return 'json';
    },
  };
}

/**
 * 高层入口：先走 SSE，连续失败（默认 3 次）后自动降级为 JSON 轮询。
 * 返回 { close(), mode(), lastEventId() }，close() 会同时关掉两条通道与重连定时器。
 */
export function openTaskEvents(options) {
  const opts = options || {};
  let fallback = null;
  let closed = false;
  let lastSeq = Number(opts.sinceSeq) > 0 ? Number(opts.sinceSeq) : 0;

  const stream = openTaskEventStream({
    taskId: opts.taskId,
    sinceSeq: lastSeq,
    fetchImpl: opts.fetchImpl,
    baseDelayMs: opts.baseDelayMs,
    maxDelayMs: opts.maxDelayMs,
    maxAttempts: opts.sseMaxAttempts || 3,
    onHeartbeat: opts.onHeartbeat,
    onEvent(event) {
      lastSeq = event.seq || lastSeq;
      if (opts.onEvent) opts.onEvent(event);
    },
    onTerminal(event) {
      if (opts.onTerminal) opts.onTerminal(event);
    },
    onStatus(status) {
      if (opts.onStatus) opts.onStatus(status);
    },
    onError(error) {
      if (closed) return;
      // SSE 重试耗尽：降级 JSON 轮询（代理不支持长连接时仍能拿到事件）
      if (opts.onStatus) {
        opts.onStatus({ state: 'fallback', reason: error && error.reason });
      }
      fallback = pollTaskEvents({
        taskId: opts.taskId,
        sinceSeq: lastSeq,
        intervalMs: opts.pollIntervalMs,
        fetchImpl: opts.fetchImpl,
        onEvent(event) {
          lastSeq = event.seq || lastSeq;
          if (opts.onEvent) opts.onEvent(event);
        },
        onTerminal(event) {
          if (opts.onTerminal) opts.onTerminal(event);
        },
        onStatus: opts.onStatus,
      });
    },
  });

  return {
    close() {
      closed = true;
      stream.close();
      if (fallback) fallback.close();
    },
    mode() {
      return fallback ? 'json' : 'sse';
    },
    lastEventId() {
      return Math.max(lastSeq, stream.lastEventId(), fallback ? fallback.lastEventId() : 0);
    },
  };
}


/* ==========================================================================
 * 浏览器安装进度流（T11 · 计划书 §6.5 / §7.1）
 *
 * 端点：GET /api/v1/browsers/install/{job_id}/events（SSE，browser.install.*）
 *
 * 与任务流 / 实例流的差别（所以不复用 openTaskEvents）：
 * - **没有 seq / id**：服务端只在状态快照变化时发一帧，重连后重发当前快照，
 *   因此不做 Last-Event-ID 续传，也不按 seq 去重；
 * - 事件名是独立命名空间 browser.install.*，不混进 task.* / instance.*；
 * - 终态（succeeded / failed）后服务端关闭连接，这里不再重连；
 * - SSE 重试耗尽后降级为 1.5s 轮询 GET /browsers/install/{job_id}（data 同形）。
 *
 * 鉴权口径与任务流一致：Authorization: Bearer（EventSource 不支持自定义头），
 * token 不进 URL。
 * ========================================================================== */

/** 安装进度事件名（与 api_service/routers/browsers.py 的 SSE_EVENT_* 一致） */
export const BROWSER_INSTALL_EVENTS = Object.freeze({
  progress: 'browser.install.progress',
  succeeded: 'browser.install.succeeded',
  failed: 'browser.install.failed',
  heartbeat: 'heartbeat',
});

/** 安装事件流地址：job_id 走 encodeURIComponent（服务端按 bjob_ 前缀校验） */
export function browserInstallEventsUrl(jobId) {
  return API_PREFIX + '/browsers/install/' + encodeURIComponent(String(jobId || '')) + '/events';
}

/** 安装任务快照地址（轮询兜底与终态复查共用） */
export function browserInstallJobUrl(jobId) {
  return API_PREFIX + '/browsers/install/' + encodeURIComponent(String(jobId || ''));
}

/** 是否安装终态事件（succeeded / failed 都算） */
export function isBrowserInstallTerminalEvent(type) {
  return type === BROWSER_INSTALL_EVENTS.succeeded || type === BROWSER_INSTALL_EVENTS.failed;
}

/**
 * JSON 轮询兜底：每 intervalMs 打一次 GET /browsers/install/{job_id}。
 * options：jobId / intervalMs(默认 1500) / onJob(job) / onTerminal(job, {event}) /
 *          onStatus / fetchImpl
 * 返回 { close(), mode() }
 */
export function pollBrowserInstallJob(options) {
  const opts = options || {};
  const jobId = String(opts.jobId || '');
  const fetchImpl = opts.fetchImpl || function () {
    return globalThis.fetch.apply(globalThis, arguments);
  };
  const intervalMs = Number(opts.intervalMs) > 0 ? Number(opts.intervalMs) : 1500;
  let closed = false;
  let timer = 0;
  let failures = 0;

  function status(state) {
    if (!opts.onStatus) return;
    opts.onStatus({ state: state, mode: 'json' });
  }

  function stop() {
    closed = true;
    if (timer) {
      globalThis.clearTimeout(timer);
      timer = 0;
    }
  }

  function schedule() {
    if (closed) return;
    const delay = Math.min(8000, intervalMs * Math.max(1, failures));
    timer = globalThis.setTimeout(function () {
      timer = 0;
      tick();
    }, delay);
  }

  async function tick() {
    if (closed || !jobId) return;
    let response;
    try {
      response = await fetchImpl(browserInstallJobUrl(jobId), {
        method: 'GET',
        headers: (function () {
          const headers = { Accept: 'application/json' };
          const token = getToken();
          if (token) headers.Authorization = 'Bearer ' + token;
          return headers;
        })(),
        credentials: 'same-origin',
        cache: 'no-store',
      });
    } catch (error) {
      failures += 1;
      schedule();
      return;
    }
    if (response.status === 401) {
      handleUnauthorized('安装进度轮询鉴权失效，请重新登录');
      stop();
      return;
    }
    if (!response.ok) {
      failures += 1;
      schedule();
      return;
    }
    failures = 0;
    let body = null;
    try {
      body = await response.json();
    } catch (error) {
      body = null;
    }
    const job = body && body.data ? body.data : null;
    if (!job) {
      failures += 1;
      schedule();
      return;
    }
    if (opts.onJob) opts.onJob(job);
    if (job.terminal) {
      stop();
      status('closed');
      if (opts.onTerminal) {
        const type = String(job.state) === 'ready'
          ? BROWSER_INSTALL_EVENTS.succeeded
          : BROWSER_INSTALL_EVENTS.failed;
        opts.onTerminal(job, { event: type, job: job });
      }
      return;
    }
    schedule();
  }

  status('open');
  tick();

  return {
    close() {
      stop();
      status('closed');
    },
    mode() {
      return 'json';
    },
  };
}

/**
 * 高层入口：先 SSE，重试耗尽后降级 JSON 轮询。
 * options：jobId / onProgress(job, eventName) / onTerminal(job, {event, job}) /
 *          onStatus({state, mode, reason}) / fetchImpl / pollIntervalMs /
 *          maxAttempts(默认 3) / baseDelayMs / maxDelayMs
 * 返回 { close(), mode(), lastEventId()（恒 0，保持与任务流相同的形状） }
 */
export function openBrowserInstallEvents(options) {
  const opts = options || {};
  const jobId = String(opts.jobId || '');
  let closed = false;
  let fallback = null;

  const stream = createEventStreamCore({
    url() {
      return jobId ? browserInstallEventsUrl(jobId) : '';
    },
    lastSeq() {
      return 0;
    },
    accept(frame, payload) {
      if (frame.event === BROWSER_INSTALL_EVENTS.heartbeat) {
        return { progress: true };
      }
      if (payload && opts.onProgress) opts.onProgress(payload, frame.event);
      const terminal =
        Boolean(payload && payload.terminal) || isBrowserInstallTerminalEvent(frame.event);
      return {
        progress: true,
        terminal: terminal,
        event: { event: frame.event, job: payload },
      };
    },
    fetchImpl: opts.fetchImpl,
    baseDelayMs: opts.baseDelayMs,
    maxDelayMs: opts.maxDelayMs,
    maxAttempts: opts.maxAttempts || 3,
    onStatus(status) {
      if (closed || fallback) return;
      if (opts.onStatus) opts.onStatus(status);
    },
    onTerminal(terminalEvent) {
      const detail = terminalEvent || {};
      if (opts.onTerminal) opts.onTerminal(detail.job || null, detail);
    },
    onError(error) {
      if (closed || fallback) return;
      if (opts.onStatus) {
        opts.onStatus({ state: 'fallback', mode: 'json', reason: error && error.reason });
      }
      fallback = pollBrowserInstallJob({
        jobId: jobId,
        intervalMs: opts.pollIntervalMs,
        fetchImpl: opts.fetchImpl,
        onJob(job) {
          if (opts.onProgress) opts.onProgress(job, 'poll');
        },
        onTerminal(job, detail) {
          if (opts.onTerminal) opts.onTerminal(job, detail);
        },
        onStatus: opts.onStatus,
      });
    },
  });

  return {
    close() {
      closed = true;
      stream.close();
      if (fallback) fallback.close();
    },
    mode() {
      return fallback ? 'json' : 'sse';
    },
    lastEventId() {
      return 0;
    },
  };
}
