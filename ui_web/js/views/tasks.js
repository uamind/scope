/**
 * SCOPE WebUI · 任务页视图（T6）
 *
 * 布局对齐方案 A（Ops 控制台）：左侧任务表 + 右侧 340px 详情抽屉。
 * 抽屉挂到 #viewRoot 的父节点（.app-main）上，正好复用 app.css 里
 * 「.app-content + .drawer」的 flex 布局；卸载时一并移除。
 *
 * 能力：
 * 1. 列表：状态/标签/创建时间过滤 + cursor 分页（keyset），6 列 + 状态徽章；
 * 2. 抽屉：详情 / 事件 / 结果 三个 tab；
 * 3. 事件：sse.js 的 openTaskEvents（先 SSE，失败降级 JSON 轮询），按 seq 去重追加；
 * 4. 结果：4.5 节最小集（target_url / outbound_ip / visited_at / device / user_agent）；
 * 5. 取消 / 重试：POST /tasks/{id}/cancel、/tasks/{id}/retry，操作后刷新列表。
 *
 * 视图契约见 router.js：export function mount(container, ctx) / unmount() / title。
 */
import * as api from '../api.js';
import { openTaskEvents, isTerminalEventType } from '../sse.js';

/** 视图标题（router 用它更新 document.title） */
export const title = '任务';

/** 列表每页条数（与服务端默认一致，显式传便于用户理解） */
const PAGE_LIMIT = 20;

/** 状态 -> 文案与徽章配色（与 4.2 节状态机一致） */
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

/** 状态过滤下拉的选项 */
const STATUS_OPTIONS = [
  { value: '', label: '全部状态' },
  { value: 'queued', label: '排队' },
  { value: 'running', label: '运行中' },
  { value: 'succeeded', label: '成功' },
  { value: 'failed', label: '失败' },
  { value: 'cancelled', label: '已取消' },
];

/** 事件 -> 徽章配色（终态用成功/失败色） */
function eventBadge(type) {
  if (type === 'task.succeeded') return 'badge--ok';
  if (type === 'task.failed' || type === 'task.timed_out') return 'badge--fail';
  if (type === 'task.cancelled') return 'badge--wait';
  if (type === 'heartbeat') return 'badge--wait';
  return 'badge--run';
}

/** 卸载回调 */
let cleanup = null;

/**
 * 挂载任务页。
 *
 * ctx 由 router.js 提供：{ api, route, params, navigate, setStatus, refreshStatus }；
 * params[0] 支持深链 #/tasks/{task_id} 直接打开某个任务抽屉。
 */
export function mount(container, ctx) {
  const state = {
    filters: { status: '', tag: '', created_after: '', created_before: '' },
    items: [],
    nextCursor: null,
    selectedId: '',
    tab: 'detail',
    detail: null,
    events: [],
    eventSeqs: {},
    results: [],
    resultsNext: null,
    stream: null,
    busy: '',
    // 已收到终态事件的任务：不再重开事件流，避免服务端状态短暂滞后导致重连空转
    terminalTasks: {},
  };

  const root = document.createElement('div');
  root.className = 'stack tasks-view';
  root.dataset.view = 'tasks';
  root.innerHTML = buildMarkup();
  container.appendChild(root);

  const els = collect(root);
  const listeners = [];

  // 抽屉挂到 .app-main（#viewRoot 的父节点），与 .app-content 并排
  const drawer = buildDrawer();
  const drawerEls = collectDrawer(drawer);
  const host = container.parentElement || container;
  host.appendChild(drawer);

  const apiClient = ctx && ctx.api ? ctx.api : api;
  const openedFromRoute = ctx && ctx.params && ctx.params[0] ? String(ctx.params[0]) : '';

  function on(element, type, handler) {
    if (!element) return;
    element.addEventListener(type, handler);
    listeners.push([element, type, handler]);
  }

  // ------------------------------------------------------------------ 列表 --

  function buildQuery() {
    const query = { limit: PAGE_LIMIT };
    if (state.filters.status) query.status = state.filters.status;
    if (state.filters.tag.trim()) query.tag = state.filters.tag.trim();
    const after = dateToStartIso(state.filters.created_after);
    if (after) query.created_after = after;
    const before = dateToEndIso(state.filters.created_before);
    if (before) query.created_before = before;
    return query;
  }

  async function loadList(options) {
    const opts = options || {};
    const append = Boolean(opts.append) && Boolean(state.nextCursor);
    els.formError.hidden = true;
    try {
      const query = buildQuery();
      if (append) query.cursor = state.nextCursor;
      const data = await apiClient.getJSON('/tasks', { query: query });
      const items = data && Array.isArray(data.items) ? data.items : [];
      state.items = append ? state.items.concat(items) : items;
      state.nextCursor = data ? data.next_cursor : null;
      renderRows();
      if (els.listMeta) {
        const total = data && data.total !== undefined ? data.total : state.items.length;
        els.listMeta.textContent = '共 ' + total + ' 条 · 已加载 ' + state.items.length + ' 条';
      }
      if (els.moreButton) els.moreButton.hidden = !state.nextCursor;
      return data;
    } catch (error) {
      renderApiError(error);
      return null;
    }
  }

  function renderRows() {
    if (!els.taskRows) return;
    if (!state.items.length) {
      els.taskRows.innerHTML = [
        '<tr><td colspan="6"><div class="table__empty">还没有任务：去「运行台」建一条，或调整过滤条件</div></td></tr>',
      ].join('');
      return;
    }
    els.taskRows.innerHTML = state.items.map(renderRow).join('');
    Array.prototype.forEach.call(els.taskRows.querySelectorAll('tr[data-task-id]'), function (row) {
      const selected = row.getAttribute('data-task-id') === state.selectedId;
      row.setAttribute('aria-selected', selected ? 'true' : 'false');
      if (selected) row.classList.add('is-selected');
    });
  }

  function renderRow(item) {
    const meta = STATUS_META[item.status] || { text: item.status || '未知', badge: 'badge--wait' };
    const dry = item.dry_run ? ' <span class="badge badge--wait">dry</span>' : '';
    return [
      '<tr data-task-id="' + escapeHtml(item.task_id) + '" tabindex="0" aria-selected="false">',
      '<td class="numeric">' + escapeHtml(item.task_id) + '</td>',
      '<td><span class="badge ' + meta.badge + '">' + escapeHtml(meta.text) + '</span>' + dry + '</td>',
      '<td>' + escapeHtml(item.phase || '—') + '</td>',
      '<td>' + escapeHtml(item.tag || '—') + '</td>',
      '<td class="numeric">' + escapeHtml(formatTime(item.created_at)) + '</td>',
      '<td class="numeric">' + escapeHtml(item.finished_at ? formatTime(item.finished_at) : '—') + '</td>',
      '</tr>',
    ].join('');
  }

  // ------------------------------------------------------------------ 抽屉 --

  function openDrawer(taskId) {
    if (!taskId) return;
    stopStream();
    state.selectedId = String(taskId);
    state.events = [];
    state.eventSeqs = {};
    state.results = [];
    state.resultsNext = null;
    drawer.hidden = false;
    setTab('detail');
    drawerEls.id.textContent = state.selectedId;
    drawerEls.notice.textContent = '';
    renderRows();
    loadDetail(state.selectedId);
    loadResults(state.selectedId, { reset: true });
  }

  function closeDrawer() {
    stopStream();
    drawer.hidden = true;
    state.selectedId = '';
    state.detail = null;
    renderRows();
  }

  async function loadDetail(taskId) {
    try {
      const detail = await apiClient.getJSON('/tasks/' + encodeURIComponent(taskId));
      if (state.selectedId !== taskId) return;
      state.detail = detail;
      renderDetail(detail);
      // 未终态才开事件流；终态（或已经收到过终态事件）直接显示「已结束」
      const finished = state.terminalTasks[taskId] || isTerminalEventType(terminalEventOf(detail && detail.status));
      if (finished) {
        renderStreamStatus('closed', '终态已结束');
      } else {
        startStream(taskId);
      }
    } catch (error) {
      if (state.selectedId !== taskId) return;
      renderApiError(error);
    }
  }

  function renderDetail(detail) {
    if (!detail || !drawerEls.panelDetail) return;
    const meta = STATUS_META[detail.status] || { text: detail.status || '未知', badge: 'badge--wait' };
    drawerEls.status.className = 'badge ' + meta.badge;
    drawerEls.status.textContent = meta.text;
    const progress = detail.progress || {};
    const planned = Number(progress.planned_visits || 0);
    const completed = Number(progress.completed_visits || 0);
    const percent = planned > 0 ? Math.min(100, Math.round((completed / planned) * 100)) : 0;
    if (drawerEls.detailBar) drawerEls.detailBar.style.width = percent + '%';
    if (drawerEls.detailProgress) {
      drawerEls.detailProgress.classList.toggle('progress--ok', detail.status === 'succeeded');
      drawerEls.detailProgress.classList.toggle('progress--err', detail.status === 'failed' || detail.status === 'timed_out');
    }
    if (drawerEls.detailProgressText) {
      drawerEls.detailProgressText.textContent =
        '进度 ' + completed + '/' + planned + ' 轮 · ' + percent + '% · 成功 ' +
        Number(progress.succeeded || 0) + ' / 失败 ' + Number(progress.failed || 0);
    }
    const summary = detail.summary || null;
    const parts = [];
    if (summary) {
      if (summary.duration_seconds !== null && summary.duration_seconds !== undefined) {
        parts.push('用时 ' + summary.duration_seconds + ' 秒');
      }
      if (Array.isArray(summary.outbound_ips) && summary.outbound_ips.length) {
        parts.push('出口 ' + summary.outbound_ips.join(', '));
      }
      if (summary.dry_run) parts.push('dry_run（未启动浏览器）');
    }
    if (drawerEls.detailSummary) drawerEls.detailSummary.textContent = parts.join(' · ');
    const error = detail.error || (summary && summary.error) || null;
    if (drawerEls.detailError) {
      if (error && (error.message || error.code)) {
        drawerEls.detailError.hidden = false;
        drawerEls.detailError.textContent =
          '失败原因：' + (error.code ? error.code + ' · ' : '') + String(error.message || '') +
          (error.hint ? '（' + error.hint + '）' : '');
      } else {
        drawerEls.detailError.hidden = true;
        drawerEls.detailError.textContent = '';
      }
    }
    if (drawerEls.detailMeta) {
      drawerEls.detailMeta.textContent = [
        '阶段 ' + (detail.phase || '—'),
        '标签 ' + (detail.tag || '—'),
        '创建 ' + formatTime(detail.created_at),
        '开始 ' + formatTime(detail.started_at),
        '结束 ' + formatTime(detail.finished_at),
        '摘要 ' + (detail.spec_digest ? String(detail.spec_digest).slice(0, 18) : '—'),
      ].join(' · ');
    }
  }

  // ------------------------------------------------------------- 事件流 ----

  function startStream(taskId) {
    stopStream();
    state.stream = openTaskEvents({
      taskId: taskId,
      sinceSeq: 0,
      onEvent: function (event) {
        if (state.selectedId !== taskId) return;
        appendEvent(event);
      },
      onTerminal: function (event) {
        if (state.selectedId !== taskId) return;
        state.terminalTasks[taskId] = true;
        appendEvent(event);
        renderStreamStatus('closed', '收到终态 ' + event.type);
        loadDetail(taskId);
        loadList({ reset: true });
      },
      onStatus: function (status) {
        if (state.selectedId !== taskId) return;
        const stateName = status && status.state ? status.state : '';
        if (stateName === 'fallback') renderStreamStatus('fallback', 'SSE 不可用，已降级 JSON 轮询');
        else if (stateName === 'reconnecting') renderStreamStatus('wait', '断线重连中…');
        else if (stateName === 'open' && status && status.mode === 'json') renderStreamStatus('fallback', 'SSE 已降级 · JSON 轮询中');
        else if (stateName === 'open') renderStreamStatus('run', '实时连接中');
        else if (stateName === 'connecting') renderStreamStatus('wait', '连接中…');
        else if (stateName === 'error') renderStreamStatus('fail', '事件流中断');
        else if (stateName === 'closed') renderStreamStatus('closed', '已结束');
      },
      onHeartbeat: function () {
        if (state.selectedId !== taskId) return;
        if (drawerEls.streamMeta) drawerEls.streamMeta.textContent = '心跳 ' + formatTime(new Date().toISOString());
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

  function appendEvent(event) {
    if (!event || !event.seq) return;
    if (state.eventSeqs[event.seq]) return; // 兜底去重：SSE 层已按 seq 去重
    state.eventSeqs[event.seq] = true;
    state.events.push(event);
    if (!drawerEls.eventList) return;
    drawerEls.eventList.insertAdjacentHTML('beforeend', renderEvent(event));
    if (drawerEls.streamMeta) {
      drawerEls.streamMeta.textContent = '已收 ' + state.events.length + ' 条 · last_seq ' + event.seq;
    }
  }

  function renderEvent(event) {
    return [
      '<li class="cluster" data-role="event-row" data-seq="' + escapeHtml(String(event.seq)) + '" data-type="' + escapeHtml(event.type) + '">',
      '<span class="caption numeric">' + escapeHtml(formatTime(event.at)) + '</span>',
      '<span class="badge ' + eventBadge(event.type) + '">' + escapeHtml(event.type) + '</span>',
      '<span class="caption muted">' + escapeHtml(describeEvent(event)) + '</span>',
      '</li>',
    ].join('');
  }

  function renderStreamStatus(kind, text) {
    if (!drawerEls.streamStatus) return;
    const map = {
      run: 'badge--run',
      wait: 'badge--wait',
      fail: 'badge--fail',
      closed: 'badge--ok',
      fallback: 'badge--wait',
    };
    drawerEls.streamStatus.className = 'badge ' + (map[kind] || 'badge--wait');
    drawerEls.streamStatus.dataset.state = kind;
    drawerEls.streamStatus.textContent = text;
  }

  // --------------------------------------------------------------- 结果 ----

  async function loadResults(taskId, options) {
    const opts = options || {};
    const reset = Boolean(opts.reset) || !state.resultsNext;
    try {
      const query = { limit: PAGE_LIMIT };
      if (!reset && state.resultsNext) query.cursor = state.resultsNext;
      const data = await apiClient.getJSON('/tasks/' + encodeURIComponent(taskId) + '/results', {
        query: query,
      });
      if (state.selectedId !== taskId) return;
      const rows = data && Array.isArray(data.results) ? data.results : [];
      state.results = reset ? rows : state.results.concat(rows);
      state.resultsNext = data ? data.next_cursor : null;
      renderResults();
      if (drawerEls.resultsMeta && data) {
        drawerEls.resultsMeta.textContent = '共 ' + data.total + ' 条结果 · 已加载 ' + state.results.length + ' 条';
      }
      if (drawerEls.moreResults) drawerEls.moreResults.hidden = !state.resultsNext;
    } catch (error) {
      renderApiError(error);
    }
  }

  function renderResults() {
    if (!drawerEls.resultRows) return;
    if (!state.results.length) {
      drawerEls.resultRows.innerHTML = [
        '<tr><td colspan="6"><div class="table__empty">还没有结果：任务终态后这里会按轮次列出最小集</div></td></tr>',
      ].join('');
      return;
    }
    drawerEls.resultRows.innerHTML = state.results.map(renderResultRow).join('');
  }

  function renderResultRow(item) {
    const device = item.device || {};
    const deviceText = [
      device.platform || '—',
      device.width && device.height ? device.width + '×' + device.height : '',
      device.pixel_ratio ? '@' + device.pixel_ratio : '',
    ].filter(Boolean).join(' ');
    const ua = item.user_agent ? String(item.user_agent) : '';
    return [
      '<tr data-visit-index="' + escapeHtml(String(item.visit_index)) + '">',
      '<td class="numeric">#' + escapeHtml(String(item.visit_index)) + '</td>',
      '<td class="numeric" title="' + escapeHtml(item.target_url || '') + '">' + escapeHtml(truncate(item.target_url, 34)) + '</td>',
      '<td class="numeric">' + escapeHtml(item.outbound_ip || '—') + '</td>',
      '<td class="numeric">' + escapeHtml(formatTime(item.visited_at)) + '</td>',
      '<td>' + escapeHtml(deviceText) + '</td>',
      '<td title="' + escapeHtml(ua) + '">' + escapeHtml(shortenUserAgent(ua, 40) || '—') + '</td>',
      '</tr>',
    ].join('');
  }

  // ------------------------------------------------------------- 动作 -----

  async function cancelTask() {
    if (!state.selectedId || state.busy) return;
    state.busy = 'cancel';
    drawerEls.notice.textContent = '提交取消请求…';
    try {
      await apiClient.postJSON('/tasks/' + encodeURIComponent(state.selectedId) + '/cancel', {});
      drawerEls.notice.textContent = '已提交取消请求，状态会实时更新';
      await loadDetail(state.selectedId);
      await loadList({ reset: true });
    } catch (error) {
      renderApiError(error);
      drawerEls.notice.textContent = '';
    } finally {
      state.busy = '';
    }
  }

  async function retryTask() {
    if (!state.selectedId || state.busy) return;
    state.busy = 'retry';
    drawerEls.notice.textContent = '复制原 spec 重跑…';
    try {
      const created = await apiClient.postJSON('/tasks/' + encodeURIComponent(state.selectedId) + '/retry', {});
      const newId = created && created.task_id ? String(created.task_id) : '';
      const notice = newId ? '已生成新任务 ' + newId : '已提交重试';
      await loadList({ reset: true });
      if (newId) {
        openDrawer(newId);
        // openDrawer 会清空提示，这里在切完抽屉后把结果写回去
        drawerEls.notice.textContent = notice;
      } else {
        drawerEls.notice.textContent = notice;
      }
    } catch (error) {
      renderApiError(error);
      drawerEls.notice.textContent = '';
    } finally {
      state.busy = '';
    }
  }

  function renderApiError(error) {
    if (!els.formError) return;
    const text = error && error.actionText
      ? error.actionText
      : '请求失败：' + String(error && error.message ? error.message : error);
    els.formError.hidden = false;
    els.formError.textContent = text;
  }

  function setTab(tab) {
    state.tab = tab;
    [[drawerEls.tabDetail, 'detail'], [drawerEls.tabEvents, 'events'], [drawerEls.tabResults, 'results']].forEach(function (item) {
      const button = item[0];
      if (!button) return;
      const active = item[1] === tab;
      button.classList.toggle('btn--primary', active);
      button.classList.toggle('btn--ghost', !active);
      button.setAttribute('aria-selected', active ? 'true' : 'false');
      // T9 S7：roving tabindex，键盘只在当前 tab 上停一次
      button.tabIndex = active ? 0 : -1;
    });
    [[drawerEls.panelDetail, 'detail'], [drawerEls.panelEvents, 'events'], [drawerEls.panelResults, 'results']].forEach(
      function (item) {
        if (!item[0]) return;
        item[0].hidden = item[1] !== tab;
      }
    );
  }

  // ------------------------------------------------------------- 绑定 -----

  on(els.applyButton, 'click', function () {
    readFilters();
    loadList({ reset: true });
  });
  on(els.resetButton, 'click', function () {
    state.filters = { status: '', tag: '', created_after: '', created_before: '' };
    writeFilters();
    loadList({ reset: true });
  });
  on(els.reloadButton, 'click', function () {
    loadList({ reset: true });
  });
  on(els.moreButton, 'click', function () {
    loadList({ append: true });
  });
  on(els.statusSelect, 'change', function () {
    readFilters();
    loadList({ reset: true });
  });
  on(els.taskRows, 'click', function (event) {
    const row = event.target && event.target.closest ? event.target.closest('tr[data-task-id]') : null;
    if (!row) return;
    openDrawer(row.getAttribute('data-task-id'));
  });
  on(els.taskRows, 'keydown', function (event) {
    if (event.key !== 'Enter' && event.key !== ' ') return;
    const row = event.target && event.target.closest ? event.target.closest('tr[data-task-id]') : null;
    if (!row) return;
    event.preventDefault();
    openDrawer(row.getAttribute('data-task-id'));
  });

  on(drawerEls.tabDetail, 'click', function () {
    setTab('detail');
  });
  on(drawerEls.tabEvents, 'click', function () {
    setTab('events');
  });
  on(drawerEls.tabResults, 'click', function () {
    setTab('results');
  });

  // T9 S7：tablist 的左右方向键 / Home / End 切换
  const tablistEl = drawerEls.tabDetail && drawerEls.tabDetail.closest
    ? drawerEls.tabDetail.closest('[role="tablist"]')
    : null;
  const tabOrder = [
    ['detail', drawerEls.tabDetail],
    ['events', drawerEls.tabEvents],
    ['results', drawerEls.tabResults],
  ];
  on(tablistEl, 'keydown', function (event) {
    if (['ArrowRight', 'ArrowLeft', 'Home', 'End'].indexOf(event.key) < 0) return;
    event.preventDefault();
    let index = 0;
    tabOrder.forEach(function (item, i) {
      if (item[0] === state.tab) index = i;
    });
    if (event.key === 'ArrowRight') index = (index + 1) % tabOrder.length;
    if (event.key === 'ArrowLeft') index = (index - 1 + tabOrder.length) % tabOrder.length;
    if (event.key === 'Home') index = 0;
    if (event.key === 'End') index = tabOrder.length - 1;
    const target = tabOrder[index];
    setTab(target[0]);
    if (target[1]) target[1].focus();
  });

  on(drawerEls.closeButton, 'click', closeDrawer);
  on(drawerEls.cancelButton, 'click', cancelTask);
  on(drawerEls.retryButton, 'click', retryTask);
  on(drawerEls.moreResults, 'click', function () {
    if (state.selectedId) loadResults(state.selectedId, { reset: false });
  });

  function readFilters() {
    state.filters.status = els.statusSelect ? els.statusSelect.value : '';
    state.filters.tag = els.tagInput ? els.tagInput.value : '';
    state.filters.created_after = els.afterInput ? els.afterInput.value : '';
    state.filters.created_before = els.beforeInput ? els.beforeInput.value : '';
  }

  function writeFilters() {
    if (els.statusSelect) els.statusSelect.value = state.filters.status;
    if (els.tagInput) els.tagInput.value = state.filters.tag;
    if (els.afterInput) els.afterInput.value = state.filters.created_after;
    if (els.beforeInput) els.beforeInput.value = state.filters.created_before;
  }

  // 首屏：先拉列表，再按深链打开抽屉
  loadList({ reset: true }).then(function () {
    if (openedFromRoute) openDrawer(openedFromRoute);
  });

  cleanup = function () {
    stopStream();
    listeners.forEach(function (item) {
      item[0].removeEventListener(item[1], item[2]);
    });
    listeners.length = 0;
    if (drawer.parentNode) drawer.parentNode.removeChild(drawer);
    if (root.parentNode) root.parentNode.removeChild(root);
  };
}

/** 卸载：停事件流、解绑、移除列表与抽屉 */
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
    '<section class="card cluster" data-role="toolbar">',
    '  <div class="field">',
    '    <label class="field__label" for="tasks-status">状态</label>',
    '    <select id="tasks-status" class="select" data-filter="status">',
    STATUS_OPTIONS.map(function (option) {
      return '<option value="' + option.value + '">' + escapeHtml(option.label) + '</option>';
    }).join(''),
    '    </select>',
    '  </div>',
    '  <div class="field">',
    '    <label class="field__label" for="tasks-tag">标签</label>',
    '    <input id="tasks-tag" class="input" data-filter="tag" placeholder="精确匹配，如 api" autocomplete="off" />',
    '  </div>',
    '  <div class="field">',
    '    <label class="field__label" for="tasks-after">创建起</label>',
    '    <input id="tasks-after" class="input" type="date" data-filter="created_after" />',
    '  </div>',
    '  <div class="field">',
    '    <label class="field__label" for="tasks-before">创建止</label>',
    '    <input id="tasks-before" class="input" type="date" data-filter="created_before" />',
    '  </div>',
    '  <button type="button" class="btn btn--primary btn--sm" data-action="apply" data-testid="apply-filters">查询</button>',
    '  <button type="button" class="btn btn--ghost btn--sm" data-action="reset">重置</button>',
    '  <span class="spacer"></span>',
    '  <p class="caption muted" data-role="list-meta" data-testid="list-meta">共 0 条</p>',
    '  <button type="button" class="btn btn--ghost btn--sm" data-action="reload" data-testid="reload">刷新</button>',
    '</section>',
    '',
    '<div class="cluster cluster--between">',
    '  <p class="card__title">任务列表</p>',
    '  <p class="caption muted">点行打开右侧抽屉：详情 / 事件 / 结果</p>',
    '</div>',
    '',
    '<section class="card stack" data-role="list">',
    '  <div class="table-wrap">',
    '    <table class="table" data-testid="task-table">',
    '      <thead><tr><th>任务</th><th>状态</th><th>阶段</th><th>标签</th><th>创建时间</th><th>结束时间</th></tr></thead>',
    '      <tbody data-role="task-rows" data-testid="task-rows"></tbody>',
    '    </table>',
    '  </div>',
    '  <div class="cluster">',
    '    <button type="button" class="btn btn--ghost btn--sm" data-action="more" data-testid="load-more" hidden>加载更多</button>',
    '    <span class="spacer"></span>',
    '    <p class="caption muted" data-role="list-hint">keyset 分页：上一页的 next_cursor 作为下一页的 cursor</p>',
    '  </div>',
    '</section>',
    '',
    '<p class="caption form-error" data-role="form-error" data-testid="form-error" role="alert" hidden></p>',
  ].join('\n');
}

function buildDrawer() {
  const drawer = document.createElement('aside');
  drawer.className = 'drawer';
  drawer.hidden = true;
  drawer.dataset.role = 'drawer';
  drawer.setAttribute('data-testid', 'task-drawer');
  drawer.setAttribute('aria-label', '任务详情抽屉');
  drawer.innerHTML = [
    '<div class="drawer__header">',
    '  <p class="drawer__title numeric" data-role="drawer-id" data-testid="drawer-id">—</p>',
    '  <span class="badge badge--wait" data-role="drawer-status" data-testid="drawer-status">—</span>',
    '  <span class="spacer"></span>',
    '  <button type="button" class="btn btn--ghost btn--sm" data-action="close-drawer" data-testid="close-drawer">关闭</button>',
    '</div>',
    '<div class="cluster">',
    '  <button type="button" class="btn btn--sm btn--secondary" data-action="cancel" data-testid="cancel-task">取消任务</button>',
    '  <button type="button" class="btn btn--sm btn--ghost" data-action="retry" data-testid="retry-task">重试</button>',
    '  <span class="spacer"></span>',
    '  <p class="caption muted" data-role="drawer-notice" data-testid="drawer-notice"></p>',
    '</div>',
    '<div class="cluster" role="tablist" aria-label="任务详情分页">',
    '  <button type="button" id="task-tab-detail" class="btn btn--sm btn--primary" data-tab="detail" role="tab" aria-selected="true" aria-controls="task-panel-detail" tabindex="0" data-testid="tab-detail">详情</button>',
    '  <button type="button" id="task-tab-events" class="btn btn--sm btn--ghost" data-tab="events" role="tab" aria-selected="false" aria-controls="task-panel-events" tabindex="-1" data-testid="tab-events">事件</button>',
    '  <button type="button" id="task-tab-results" class="btn btn--sm btn--ghost" data-tab="results" role="tab" aria-selected="false" aria-controls="task-panel-results" tabindex="-1" data-testid="tab-results">结果</button>',
    '</div>',
    '<div class="drawer__body">',
    '  <section class="stack stack--tight" id="task-panel-detail" role="tabpanel" aria-labelledby="task-tab-detail" data-tab-panel="detail" data-testid="panel-detail">',
    '    <div class="progress" data-role="detail-progress"><div class="progress__bar" data-role="detail-bar"></div></div>',
    '    <p class="caption numeric" data-role="detail-progress-text" data-testid="detail-progress">—</p>',
    '    <p class="caption" data-role="detail-summary" data-testid="detail-summary"></p>',
    '    <p class="caption form-error" data-role="detail-error" data-testid="detail-error" role="alert" hidden></p>',
    '    <p class="caption muted" data-role="detail-meta" data-testid="detail-meta"></p>',
    '  </section>',
    '  <section class="stack stack--tight" id="task-panel-events" role="tabpanel" aria-labelledby="task-tab-events" data-tab-panel="events" data-testid="panel-events" hidden>',
    '    <div class="cluster">',
    '      <span class="badge badge--wait" data-role="stream-status" data-testid="stream-status" data-state="idle">未连接</span>',
    '      <span class="spacer"></span>',
    '      <p class="caption muted" data-role="stream-meta" data-testid="stream-meta"></p>',
    '    </div>',
    '    <ol class="stack stack--tight" data-role="event-list" data-testid="event-list"></ol>',
    '  </section>',
    '  <section class="stack stack--tight" id="task-panel-results" role="tabpanel" aria-labelledby="task-tab-results" data-tab-panel="results" data-testid="panel-results" hidden>',
    '    <div class="table-wrap">',
    '      <table class="table" data-testid="result-table">',
    '        <thead><tr><th>轮次</th><th>目标 URL</th><th>出口 IP</th><th>访问时间</th><th>设备</th><th>UA</th></tr></thead>',
    '        <tbody data-role="result-rows" data-testid="result-rows"></tbody>',
    '      </table>',
    '    </div>',
    '    <div class="cluster">',
    '      <button type="button" class="btn btn--ghost btn--sm" data-action="more-results" data-testid="more-results" hidden>加载更多结果</button>',
    '      <span class="spacer"></span>',
    '      <p class="caption muted" data-role="results-meta" data-testid="results-meta"></p>',
    '    </div>',
    '  </section>',
    '</div>',
  ].join('\n');
  return drawer;
}

function collect(root) {
  const one = function (role) {
    return root.querySelector('[data-role="' + role + '"]');
  };
  return {
    root: root,
    statusSelect: root.querySelector('[data-filter="status"]'),
    tagInput: root.querySelector('[data-filter="tag"]'),
    afterInput: root.querySelector('[data-filter="created_after"]'),
    beforeInput: root.querySelector('[data-filter="created_before"]'),
    applyButton: root.querySelector('[data-action="apply"]'),
    resetButton: root.querySelector('[data-action="reset"]'),
    reloadButton: root.querySelector('[data-action="reload"]'),
    moreButton: root.querySelector('[data-action="more"]'),
    listMeta: one('list-meta'),
    taskRows: one('task-rows'),
    formError: one('form-error'),
  };
}

function collectDrawer(drawer) {
  const one = function (role) {
    return drawer.querySelector('[data-role="' + role + '"]');
  };
  return {
    id: one('drawer-id'),
    status: one('drawer-status'),
    notice: one('drawer-notice'),
    closeButton: drawer.querySelector('[data-action="close-drawer"]'),
    cancelButton: drawer.querySelector('[data-action="cancel"]'),
    retryButton: drawer.querySelector('[data-action="retry"]'),
    tabDetail: drawer.querySelector('[data-tab="detail"]'),
    tabEvents: drawer.querySelector('[data-tab="events"]'),
    tabResults: drawer.querySelector('[data-tab="results"]'),
    panelDetail: drawer.querySelector('[data-tab-panel="detail"]'),
    panelEvents: drawer.querySelector('[data-tab-panel="events"]'),
    panelResults: drawer.querySelector('[data-tab-panel="results"]'),
    detailProgress: one('detail-progress'),
    detailBar: one('detail-bar'),
    detailProgressText: one('detail-progress-text'),
    detailSummary: one('detail-summary'),
    detailError: one('detail-error'),
    detailMeta: one('detail-meta'),
    streamStatus: one('stream-status'),
    streamMeta: one('stream-meta'),
    eventList: one('event-list'),
    resultRows: one('result-rows'),
    resultsMeta: one('results-meta'),
    moreResults: drawer.querySelector('[data-action="more-results"]'),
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

/** UA 缩写：保留开头（Mozilla/5.0 …）与结尾（MicroMessenger/8.0.73），中间省略 */
function shortenUserAgent(value, limit) {
  const text = String(value === undefined || value === null ? '' : value);
  if (!limit || text.length <= limit) return text;
  const head = Math.max(8, Math.floor(limit * 0.45));
  const tail = Math.max(8, limit - head - 1);
  return text.slice(0, head) + '…' + text.slice(text.length - tail);
}

/** 日期字符串（YYYY-MM-DD）-> 当天 00:00 的 RFC3339（UTC 表达，带 Z） */
function dateToStartIso(value) {
  if (!value) return '';
  const date = new Date(value + 'T00:00:00');
  if (Number.isNaN(date.getTime())) return '';
  return date.toISOString();
}

/** 日期字符串（YYYY-MM-DD）-> 当天 23:59:59.999 的 RFC3339 */
function dateToEndIso(value) {
  if (!value) return '';
  const date = new Date(value + 'T23:59:59.999');
  if (Number.isNaN(date.getTime())) return '';
  return date.toISOString();
}

/** RFC3339 -> 本地 MM-DD HH:mm:ss（空值给 —） */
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

/** 任务状态 -> 终态事件类型（用于判断是否还需要开事件流） */
function terminalEventOf(status) {
  const map = {
    succeeded: 'task.succeeded',
    failed: 'task.failed',
    cancelled: 'task.cancelled',
    timed_out: 'task.timed_out',
  };
  return map[status] || '';
}

/** 事件摘要：优先挑最有信息量的几个字段 */
function describeEvent(event) {
  const data = event && event.data ? event.data : {};
  const parts = [];
  if (data.visit_index !== undefined) parts.push('第 ' + data.visit_index + ' 轮');
  if (data.ip || data.outbound_ip) parts.push('ip ' + (data.ip || data.outbound_ip));
  if (data.status) parts.push('状态 ' + data.status);
  if (data.message) parts.push(String(data.message));
  if (data.error && data.error.message) parts.push(String(data.error.message));
  if (data.device_id) parts.push(String(data.device_id));
  if (data.target_url) parts.push(truncate(data.target_url, 40));
  return parts.join(' · ') || '—';
}
