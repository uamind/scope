/**
 * SCOPE WebUI · 代理视图（T7）
 *
 * POST /api/v1/proxies/test 单点测试：
 * - 成功：返回 ok / outbound_ip / latency_ms / kind / connected / warnings；
 * - 失败：服务端返回 409 proxy_unreachable，data 里仍带结构化 ProxyTestData
 *   （ok=false、error、latency_ms），并在 hint 里说明下一步——这里两种都渲染，
 *   提示直接用 api.js 给的中文可行动文案，不吞掉服务端的失败细节。
 *
 * 视图契约见 router.js：export function mount(container, ctx) / unmount() / title。
 */
import * as api from '../api.js';

/** 视图标题 */
export const title = '代理';

/** 卸载回调 */
let cleanup = null;

/** 挂载代理页。ctx 由 router.js 提供：{ api, route, params, navigate, ... } */
export function mount(container, ctx) {
  const apiClient = ctx && ctx.api ? ctx.api : api;
  const state = { busy: '' };

  const root = document.createElement('div');
  root.className = 'stack proxies-view';
  root.dataset.view = 'proxies';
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
    if (!els.testButton) return;
    els.testButton.disabled = state.busy !== '';
    els.testButton.textContent = state.busy === 'test' ? '测试中…' : '测试连通性';
  }

  async function runTest() {
    clearError(els);
    const endpoint = els.endpoint ? els.endpoint.value.trim() : '';
    if (!endpoint) {
      renderError(els, '请填写代理端点：ip:port、scheme://ip:port 或返回 ip:port 的代理 API URL');
      if (els.endpoint) els.endpoint.focus();
      return;
    }
    const body = { endpoint: endpoint };
    const target = els.target ? els.target.value.trim() : '';
    if (target) body.target_url = target;

    setBusy('test');
    try {
      const data = await apiClient.postJSON('/proxies/test', body);
      renderResult(els, data, { failed: false });
    } catch (error) {
      // 409 proxy_unreachable：ApiError.data 里是结构化测试结果，hint 是下一步建议
      const payload = error && error.data && typeof error.data === 'object' ? error.data : null;
      if (payload) {
        renderResult(els, payload, {
          failed: true,
          hint: error.hint || error.message || '',
          errCode: error.errCode || '',
        });
      } else {
        if (els.result) els.result.hidden = true;
        renderError(els, error && error.actionText
          ? error.actionText
          : '测试失败：' + String(error && error.message ? error.message : error));
      }
    } finally {
      setBusy('');
    }
  }

  function renderResult(elsRef, data, options) {
    const opts = options || {};
    if (!elsRef.result) return;
    elsRef.result.hidden = false;
    const ok = Boolean(data.ok) && !opts.failed;
    if (elsRef.badge) {
      elsRef.badge.className = 'badge ' + (ok ? 'badge--ok' : 'badge--fail');
      elsRef.badge.dataset.status = ok ? 'ok' : 'fail';
      elsRef.badge.textContent = ok ? '连通' : '不可用';
    }
    if (elsRef.time) elsRef.time.textContent = data.checked_at ? '测试于 ' + formatTime(data.checked_at) : '';
    if (elsRef.endpointText) elsRef.endpointText.textContent = data.endpoint || '—';
    if (elsRef.ipText) elsRef.ipText.textContent = data.outbound_ip || '—';
    if (elsRef.latencyText) {
      elsRef.latencyText.textContent =
        data.latency_ms === undefined || data.latency_ms === null ? '—' : String(data.latency_ms) + ' ms';
    }
    if (elsRef.kindText) {
      elsRef.kindText.textContent = [data.kind || '—', data.connected ? '已连通目标' : '仅验出口'].join(' · ');
    }
    if (elsRef.errorText) {
      if (data.error) {
        elsRef.errorText.hidden = false;
        elsRef.errorText.textContent = '失败原因：' + String(data.error);
      } else {
        elsRef.errorText.hidden = true;
        elsRef.errorText.textContent = '';
      }
    }
    if (elsRef.warnings) {
      const warnings = Array.isArray(data.warnings) ? data.warnings : [];
      elsRef.warnings.innerHTML = warnings
        .map(function (item) {
          return '<li>' + escapeHtml(item) + '</li>';
        })
        .join('');
    }
    if (elsRef.hint) {
      const hint = opts.hint || '';
      if (hint) {
        elsRef.hint.hidden = false;
        elsRef.hint.textContent = '下一步：' + hint;
        elsRef.hint.dataset.errCode = opts.errCode || '';
      } else {
        elsRef.hint.hidden = true;
        elsRef.hint.textContent = '';
        delete elsRef.hint.dataset.errCode;
      }
    }
  }

  function renderError(elsRef, message) {
    if (!elsRef.formError) return;
    elsRef.formError.hidden = false;
    elsRef.formError.textContent = String(message || '');
  }

  function clearError(elsRef) {
    if (!elsRef.formError) return;
    elsRef.formError.hidden = true;
    elsRef.formError.textContent = '';
  }

  on(els.testButton, 'click', runTest);
  if (els.endpoint) {
    on(els.endpoint, 'keydown', function (event) {
      if (event.key === 'Enter') {
        event.preventDefault();
        runTest();
      }
    });
  }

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
    '<section class="card stack" data-role="form" data-testid="proxy-form">',
    '  <div class="cluster">',
    '    <p class="card__title">代理连通性测试</p>',
    '    <span class="spacer"></span>',
    '    <p class="caption muted">单点测试：口令会被脱敏，失败返回结构化 409 结果</p>',
    '  </div>',
    '  <div class="grid-3">',
    '    <div class="field">',
    '      <label class="field__label" for="proxy-endpoint">代理端点</label>',
    '      <input id="proxy-endpoint" class="input" data-role="endpoint" data-testid="proxy-endpoint" placeholder="ip:port 或 socks5://user:pass@ip:port" autocomplete="off" spellcheck="false" />',
    '    </div>',
    '    <div class="field">',
    '      <label class="field__label" for="proxy-target">目标 URL（可选）</label>',
    '      <input id="proxy-target" class="input" data-role="target" data-testid="proxy-target" placeholder="https://example.com/landing" autocomplete="off" spellcheck="false" />',
    '    </div>',
    '    <div class="field">',
    '      <span class="field__label">&nbsp;</span>',
    '      <button type="button" class="btn btn--primary" data-action="test" data-role="test" data-testid="run-proxy-test">测试连通性</button>',
    '    </div>',
    '  </div>',
    '  <p class="caption form-error" data-role="form-error" data-testid="proxy-form-error" role="alert" hidden></p>',
    '</section>',
    '',
    '<section class="card stack" data-role="result" data-testid="proxy-result" hidden>',
    '  <div class="cluster">',
    '    <p class="card__title">测试结果</p>',
    '    <span class="badge badge--wait" data-role="badge" data-testid="proxy-badge" data-status="wait">—</span>',
    '    <span class="spacer"></span>',
    '    <p class="caption muted" data-role="time" data-testid="proxy-time"></p>',
    '  </div>',
    '  <div class="grid-4">',
    '    <div class="field"><span class="field__label">端点（脱敏）</span><p class="numeric" data-role="endpoint-text" data-testid="proxy-endpoint-text">—</p></div>',
    '    <div class="field"><span class="field__label">出口 IP</span><p class="numeric" data-role="ip-text" data-testid="proxy-ip">—</p></div>',
    '    <div class="field"><span class="field__label">延迟</span><p class="numeric" data-role="latency-text" data-testid="proxy-latency">—</p></div>',
    '    <div class="field"><span class="field__label">类型</span><p data-role="kind-text" data-testid="proxy-kind">—</p></div>',
    '  </div>',
    '  <p class="caption form-error" data-role="error-text" data-testid="proxy-error" role="alert" hidden></p>',
    '  <ul class="caption" data-role="warnings" data-testid="proxy-warnings"></ul>',
    '  <p class="caption" data-role="hint" data-testid="proxy-hint" hidden></p>',
    '</section>',
  ].join('\n');
}

function collect(root) {
  const one = function (role) {
    return root.querySelector('[data-role="' + role + '"]');
  };
  return {
    root: root,
    endpoint: one('endpoint'),
    target: one('target'),
    testButton: one('test'),
    formError: one('form-error'),
    result: one('result'),
    badge: one('badge'),
    time: one('time'),
    endpointText: one('endpoint-text'),
    ipText: one('ip-text'),
    latencyText: one('latency-text'),
    kindText: one('kind-text'),
    errorText: one('error-text'),
    warnings: one('warnings'),
    hint: one('hint'),
  };
}

function escapeHtml(value) {
  const map = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  return String(value === undefined || value === null ? '' : value).replace(/[&<>"']/g, function (ch) {
    return map[ch];
  });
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
