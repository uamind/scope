/**
 * SCOPE WebUI · 设备池视图（T7）
 *
 * 两块能力：
 * 1. GET /api/v1/devices/stats —— 四模式统计卡（数量、Android/iPhone 比例、版本分布）；
 *    设备池为空时服务端返回 409 device_pool_empty，这里渲染可行动提示而不是白屏；
 * 2. POST /api/v1/devices/preview —— 按模式/轮数/Android 占比预演设备分配，
 *    结果表给出设备 id、分组、平台版本、视口与 UA（不启动浏览器、不消耗代理）。
 *
 * 视图契约见 router.js：export function mount(container, ctx) / unmount() / title。
 */
import * as api from '../api.js';

/** 视图标题 */
export const title = '设备池';

/** 四种扫码模式（与 ScanMode 枚举一致） */
const MODES = [
  { value: 'wechat', label: '微信 wechat' },
  { value: 'browser', label: '浏览器 browser' },
  { value: 'qq', label: 'QQ qq' },
  { value: 'soul', label: 'Soul soul' },
];

/** 卸载回调 */
let cleanup = null;

/**
 * 挂载设备池页。
 *
 * ctx 由 router.js 提供：{ api, route, params, navigate, setStatus, refreshStatus }。
 */
export function mount(container, ctx) {
  const apiClient = ctx && ctx.api ? ctx.api : api;
  const state = { mode: '', busy: '', stats: null, preview: null };

  const root = document.createElement('div');
  root.className = 'stack devices-view';
  root.dataset.view = 'devices';
  root.innerHTML = buildMarkup();
  container.appendChild(root);

  const els = collect(root);
  const listeners = [];

  function on(element, type, handler) {
    if (!element) return;
    element.addEventListener(type, handler);
    listeners.push([element, type, handler]);
  }

  function setBusy(name) {
    state.busy = name || '';
    if (els.refreshButton) els.refreshButton.disabled = state.busy !== '';
    if (els.previewButton) {
      els.previewButton.disabled = state.busy !== '';
      els.previewButton.textContent = state.busy === 'preview' ? '预演中…' : '预演分配';
    }
  }

  // ---------------------------------------------------------------- 统计 --

  async function loadStats() {
    clearError(els);
    if (els.emptyState) els.emptyState.hidden = true;
    if (els.refreshButton) els.refreshButton.disabled = true;
    try {
      const query = {};
      if (state.mode) query.mode = state.mode;
      const data = await apiClient.getJSON('/devices/stats', { query: query });
      state.stats = data;
      renderStats(els, data);
    } catch (error) {
      renderStatsError(els, error);
    } finally {
      if (els.refreshButton) els.refreshButton.disabled = false;
    }
  }

  function renderStats(elsRef, data) {
    if (!data) return;
    const modes = Array.isArray(data.modes) ? data.modes : [];
    if (elsRef.statsMeta) {
      elsRef.statsMeta.textContent =
        '设备库 ' + baseName(data.source_file || '—') + ' · 统计于 ' + formatTime(data.checked_at);
    }
    if (elsRef.statsTotal) elsRef.statsTotal.textContent = '设备 ' + number(data.total_devices);
    if (elsRef.statsAndroid) {
      elsRef.statsAndroid.textContent =
        'Android ' + number(data.android) + '（' + percent(data.android_ratio) + '）';
    }
    if (elsRef.statsIphone) {
      elsRef.statsIphone.textContent =
        'iPhone ' + number(data.iphone) + '（' + percent(data.iphone_ratio) + '）';
    }
    if (elsRef.modeCards) {
      elsRef.modeCards.innerHTML = modes.length
        ? modes.map(renderModeCard).join('')
        : '<div class="empty" role="status"><p class="empty__title">没有匹配的模式</p><p class="empty__hint">换个模式或清空过滤后重试</p></div>';
      // 进度条宽度只能用 CSSOM 赋值（CSP 禁内联样式）
      Array.prototype.forEach.call(elsRef.modeCards.querySelectorAll('[data-bar]'), function (bar) {
        bar.style.width = bar.getAttribute('data-bar') + '%';
      });
    }
  }

  function renderModeCard(mode) {
    const label = modeLabel(mode.mode);
    const total = number(mode.total);
    const android = number(mode.android);
    const iphone = number(mode.iphone);
    const androidPercent = Math.round(Number(mode.android_ratio || 0) * 1000) / 10;
    // 微信池有版本信息就展示微信版本，否则回落到系统版本分布
    const wechatVersions = mode.wechat_versions || {};
    const platformVersions = mode.platform_versions || {};
    const useWechat = Object.keys(wechatVersions).length > 0;
    const versions = topEntries(useWechat ? wechatVersions : platformVersions, 3);
    const versionsLabel = useWechat ? '微信版本：' : '系统版本：';
    return [
      '<article class="card stack stack--tight" data-mode="' + escapeHtml(mode.mode) + '" data-role="mode-card">',
      '  <div class="cluster">',
      '    <p class="card__title">' + escapeHtml(label) + '</p>',
      '    <span class="spacer"></span>',
      '    <span class="badge badge--run">' + total + ' 台</span>',
      '  </div>',
      '  <p class="caption numeric">Android ' + android + ' · iPhone ' + iphone + ' · 安卓 ' + androidPercent + '%</p>',
      '  <div class="progress"><div class="progress__bar" data-bar="' + escapeHtml(String(androidPercent)) + '"></div></div>',
      '  <p class="caption muted">' + escapeHtml(versionsLabel + versionsText(versions)) + '</p>',
      '</article>',
    ].join('\n');
  }

  function renderStatsError(elsRef, error) {
    const isPoolEmpty = error && error.errCode === 'device_pool_empty';
    if (elsRef.modeCards) elsRef.modeCards.innerHTML = '';
    if (elsRef.emptyState) {
      elsRef.emptyState.hidden = false;
      elsRef.emptyTitle.textContent = isPoolEmpty ? '设备池为空（409 device_pool_empty）' : '设备统计读取失败';
      elsRef.emptyHint.textContent = error && error.actionText
        ? error.actionText
        : '请求失败：' + String(error && error.message ? error.message : error);
    }
  }

  // ---------------------------------------------------------------- 预演 --

  async function runPreview() {
    clearError(els);
    const scanMode = els.previewMode ? els.previewMode.value : 'wechat';
    const taskCount = toInt(els.previewCount ? els.previewCount.value : 1, 1);
    const ratioPercent = Number(els.previewRatio ? els.previewRatio.value : 50);
    if (!(taskCount >= 1 && taskCount <= 20)) {
      renderError(els, '轮数必须是 1-20 的整数');
      return;
    }
    if (!(ratioPercent >= 0 && ratioPercent <= 100)) {
      renderError(els, 'Android 占比必须在 0-100 之间');
      return;
    }
    setBusy('preview');
    try {
      const data = await apiClient.postJSON('/devices/preview', {
        scan_mode: scanMode,
        task_count: taskCount,
        android_ratio: Math.round(ratioPercent) / 100,
      });
      state.preview = data;
      renderPreview(els, data);
    } catch (error) {
      if (els.previewResult) els.previewResult.hidden = true;
      const text = error && error.actionText
        ? error.actionText
        : '预演失败：' + String(error && error.message ? error.message : error);
      renderError(els, text);
    } finally {
      setBusy('');
    }
  }

  function renderPreview(elsRef, data) {
    if (!elsRef.previewResult) return;
    elsRef.previewResult.hidden = false;
    const devices = Array.isArray(data.devices) ? data.devices : [];
    if (elsRef.previewBadges) {
      elsRef.previewBadges.innerHTML = [
        badge('badge--ok', modeLabel(data.scan_mode) + ' · ' + number(data.task_count) + ' 轮'),
        badge('badge--run', 'Android ' + number(data.android_count) + ' 台'),
        badge('badge--wait', 'iPhone ' + number(data.iphone_count) + ' 台'),
        badge('badge--wait', '池 ' + number((data.pool || {}).android) + ' + ' + number((data.pool || {}).iphone)),
      ].join('');
    }
    if (elsRef.previewMeta) {
      elsRef.previewMeta.textContent =
        '预演于 ' + formatTime(data.checked_at) +
        (data.random_state_preserved ? ' · 随机状态已还原' : '');
    }
    if (elsRef.previewRows) {
      elsRef.previewRows.innerHTML = devices.length
        ? devices.map(renderPreviewRow).join('')
        : '<tr><td colspan="6"><div class="table__empty">该模式没有可用设备</div></td></tr>';
    }
  }

  function renderPreviewRow(device, index) {
    const ua = String(device.user_agent || '');
    const viewport = [device.width, device.height].filter(Boolean).join('×') +
      (device.pixel_ratio ? '@' + device.pixel_ratio : '');
    const platform = [device.platform, device.version].filter(Boolean).join(' ');
    return [
      '<tr data-device-id="' + escapeHtml(device.id) + '">',
      '<td class="numeric">#' + (index + 1) + '</td>',
      '<td class="numeric">' + escapeHtml(device.id) + '</td>',
      '<td>' + escapeHtml(device.group || '—') + '</td>',
      '<td>' + escapeHtml(platform || '—') + '</td>',
      '<td class="numeric">' + escapeHtml(viewport || '—') + '</td>',
      '<td title="' + escapeHtml(ua) + '">' + escapeHtml(shorten(ua, 46) || '—') + '</td>',
      '</tr>',
    ].join('');
  }

  // ---------------------------------------------------------------- 绑定 --

  on(els.refreshButton, 'click', function () {
    loadStats();
  });
  on(els.modeSelect, 'change', function () {
    state.mode = els.modeSelect.value;
    loadStats();
  });
  on(els.previewButton, 'click', runPreview);

  loadStats();

  cleanup = function () {
    listeners.forEach(function (item) {
      item[0].removeEventListener(item[1], item[2]);
    });
    listeners.length = 0;
    if (root.parentNode) root.parentNode.removeChild(root);
  };
}

/** 卸载 */
export function unmount() {
  if (!cleanup) return;
  try {
    cleanup();
  } finally {
    cleanup = null;
  }
}

// ---------------------------------------------------------------------------
// DOM
// ---------------------------------------------------------------------------

function buildMarkup() {
  return [
    '<section class="card cluster" data-role="toolbar">',
    '  <div class="field">',
    '    <label class="field__label" for="devices-mode">统计模式</label>',
    '    <select id="devices-mode" class="select" data-role="mode-select" data-testid="stats-mode">',
    '      <option value="">全部模式</option>',
    MODES.map(function (mode) {
      return '      <option value="' + mode.value + '">' + escapeHtml(mode.label) + '</option>';
    }).join(''),
    '    </select>',
    '  </div>',
    '  <button type="button" class="btn btn--secondary btn--sm" data-action="refresh" data-role="refresh" data-testid="refresh-stats">刷新统计</button>',
    '  <span class="spacer"></span>',
    '  <p class="caption muted" data-role="stats-meta" data-testid="stats-meta">—</p>',
    '</section>',
    '',
    '<section class="stack" data-role="stats">',
    '  <div class="cluster">',
    '    <p class="card__title">设备池统计</p>',
    '    <span class="spacer"></span>',
    '    <span class="badge badge--run" data-role="stats-total" data-testid="stats-total">设备 0</span>',
    '    <span class="badge badge--ok" data-role="stats-android" data-testid="stats-android">Android 0</span>',
    '    <span class="badge badge--wait" data-role="stats-iphone" data-testid="stats-iphone">iPhone 0</span>',
    '  </div>',
    '  <div class="grid-4" data-role="mode-cards" data-testid="mode-cards"></div>',
    '</section>',
    '',
    '<section class="card stack" data-role="empty-state" data-testid="empty-state" role="status" hidden>',
    '  <p class="card__title" data-role="empty-title">设备池为空</p>',
    '  <p class="caption form-error" data-role="empty-hint" data-testid="empty-hint"></p>',
    '</section>',
    '',
    '<section class="card stack" data-role="preview-panel">',
    '  <div class="cluster">',
    '    <p class="card__title">设备预演</p>',
    '    <span class="spacer"></span>',
    '    <p class="caption muted">按比例分配设备，不启动浏览器、不消耗代理</p>',
    '  </div>',
    '  <div class="grid-3">',
    '    <div class="field">',
    '      <label class="field__label" for="preview-mode">模式</label>',
    '      <select id="preview-mode" class="select" data-role="preview-mode" data-testid="preview-mode">',
    MODES.map(function (mode) {
      return '        <option value="' + mode.value + '">' + escapeHtml(mode.label) + '</option>';
    }).join(''),
    '      </select>',
    '    </div>',
    '    <div class="field">',
    '      <label class="field__label" for="preview-count">轮数</label>',
    '      <input id="preview-count" class="input" type="number" min="1" max="20" step="1" value="4" data-role="preview-count" data-testid="preview-count" />',
    '    </div>',
    '    <div class="field">',
    '      <label class="field__label" for="preview-ratio">Android 占比（%）</label>',
    '      <input id="preview-ratio" class="input" type="number" min="0" max="100" step="1" value="50" data-role="preview-ratio" data-testid="preview-ratio" />',
    '    </div>',
    '  </div>',
    '  <div class="cluster">',
    '    <button type="button" class="btn btn--primary btn--sm" data-action="preview" data-role="preview" data-testid="run-preview">预演分配</button>',
    '    <span class="spacer"></span>',
    '    <p class="caption muted" data-role="preview-meta" data-testid="preview-meta"></p>',
    '  </div>',
    '  <div class="stack stack--tight" data-role="preview-result" data-testid="preview-result" hidden>',
    '    <div class="cluster" data-role="preview-badges" data-testid="preview-badges"></div>',
    '    <div class="table-wrap">',
    '      <table class="table" data-testid="preview-table">',
    '        <thead><tr><th>#</th><th>设备</th><th>分组</th><th>平台/版本</th><th>视口</th><th>UA</th></tr></thead>',
    '        <tbody data-role="preview-rows" data-testid="preview-rows"></tbody>',
    '      </table>',
    '    </div>',
    '  </div>',
    '</section>',
    '',
    '<p class="caption form-error" data-role="form-error" data-testid="form-error" role="alert" hidden></p>',
  ].join('\n');
}

function collect(root) {
  const one = function (role) {
    return root.querySelector('[data-role="' + role + '"]');
  };
  return {
    root: root,
    modeSelect: one('mode-select'),
    refreshButton: one('refresh'),
    statsMeta: one('stats-meta'),
    statsTotal: one('stats-total'),
    statsAndroid: one('stats-android'),
    statsIphone: one('stats-iphone'),
    modeCards: one('mode-cards'),
    emptyState: one('empty-state'),
    emptyTitle: one('empty-title'),
    emptyHint: one('empty-hint'),
    previewMode: one('preview-mode'),
    previewCount: one('preview-count'),
    previewRatio: one('preview-ratio'),
    previewButton: one('preview'),
    previewMeta: one('preview-meta'),
    previewResult: one('preview-result'),
    previewBadges: one('preview-badges'),
    previewRows: one('preview-rows'),
    formError: one('form-error'),
  };
}

// ---------------------------------------------------------------------------
// 小工具
// ---------------------------------------------------------------------------

function escapeHtml(value) {
  const map = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  return String(value === undefined || value === null ? '' : value).replace(/[&<>"']/g, function (ch) {
    return map[ch];
  });
}

function badge(className, text) {
  return '<span class="badge ' + className + '">' + escapeHtml(text) + '</span>';
}

function number(value) {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : 0;
}

function toInt(value, fallback) {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? Math.round(parsed) : fallback;
}

function percent(ratio) {
  const value = Number(ratio || 0) * 100;
  return (Math.round(value * 10) / 10) + '%';
}

function modeLabel(mode) {
  const found = MODES.filter(function (item) {
    return item.value === mode;
  });
  return found.length ? found[0].label : String(mode || '—');
}

function topEntries(bucket, limit) {
  return Object.keys(bucket || {})
    .map(function (key) {
      return [key, Number(bucket[key]) || 0];
    })
    .sort(function (left, right) {
      return right[1] - left[1];
    })
    .slice(0, limit);
}

function versionsText(entries) {
  if (!entries.length) return '—';
  return entries
    .map(function (item) {
      return item[0] + '×' + item[1];
    })
    .join(' / ');
}

function shorten(value, limit) {
  const text = String(value === undefined || value === null ? '' : value);
  if (!limit || text.length <= limit) return text;
  const head = Math.max(8, Math.floor(limit * 0.45));
  const tail = Math.max(8, limit - head - 1);
  return text.slice(0, head) + '…' + text.slice(text.length - tail);
}

/** 取文件名（去掉 Unix/Windows 目录前缀，防御性脱敏） */
function baseName(value) {
  const text = String(value === undefined || value === null ? '' : value);
  return text.replace(/^.*[\\/]/, '');
}

function formatTime(value) {
  if (!value) return '—';
  const date = new Date(String(value));
  if (Number.isNaN(date.getTime())) return String(value);
  const pad = function (item) {
    return String(item).padStart(2, '0');
  };
  return (
    pad(date.getMonth() + 1) + '-' + pad(date.getDate()) + ' ' +
    pad(date.getHours()) + ':' + pad(date.getMinutes()) + ':' + pad(date.getSeconds())
  );
}

function renderError(els, message) {
  if (!els.formError) return;
  els.formError.hidden = false;
  els.formError.textContent = String(message || '');
}

function clearError(els) {
  if (!els.formError) return;
  els.formError.hidden = true;
  els.formError.textContent = '';
}
