/**
 * SCOPE WebUI · 设置视图（T7）
 *
 * 三块只读内容（都不落盘、不改服务端状态）：
 * 1. GET /api/v1/config —— setting.ini 白名单 12 键 + 服务自身非敏感配置；
 *    被脱敏的键只显示「键名」（withheld_keys），值永远不出现；
 * 2. GET /api/v1/capabilities —— 版本、scopes、模式/内核、限制与能力开关；
 * 3. GET /api/v1/tools.json —— 10 个 MCP / function-calling 工具定义 + stdio 冒烟命令（可复制）。
 *
 * 安全口径：只渲染下面显式列出的字段（白名单二次收口），即使服务端将来多返回字段，
 * 也不会把路径、Key 之类的东西带到页面上。
 *
 * 视图契约见 router.js：export function mount(container, ctx) / unmount() / title。
 */
import * as api from '../api.js';
import * as sse from '../sse.js';

/** 视图标题 */
export const title = '设置';

/** stdio 冒烟命令：只用模块名，不含任何绝对路径 */
const STDIO_COMMAND = 'uv run python -m api_service.mcp_server';

/** setting.ini 白名单 12 键：显式顺序 + 中文标签（只渲染这些） */
const SETTING_FIELDS = [
  ['scan_mode', '扫码模式'],
  ['task_count', '任务轮数'],
  ['scan_count_min', '扫码次数下限'],
  ['scan_count_max', '扫码次数上限'],
  ['android_ratio', 'Android 占比'],
  ['net_type_wifi', '固定 WIFI 网络'],
  ['no_proxy', '不使用代理'],
  ['enable_net_type', '自动设置网络类型'],
  ['no_edit_wechat_version', '不改写微信版本'],
  ['captcha_enabled', '自动验证码'],
  ['captcha_rate', '验证码触发比例'],
  ['simulate_click_enabled', '自动点击'],
];

/** 服务端非敏感配置：显式顺序 + 中文标签 */
const SERVICE_FIELDS = [
  ['api_version', 'API 版本'],
  ['api_prefix', 'API 前缀'],
  ['host', '监听地址'],
  ['port', '监听端口'],
  ['max_concurrency', '服务并发'],
  ['token_concurrency', '单 token 并发'],
  ['queue_size', '队列长度'],
  ['rate_limit_per_minute', '每分钟限流'],
  ['allow_remote', '允许非回环访问'],
  ['allow_private_targets', '允许私网目标'],
  ['cors_origins', 'CORS 白名单'],
  ['debug', '调试模式'],
];

/** 能力开关的中文标签（未列出的按原始键名显示） */
const FLAG_LABELS = {
  tasks: '任务生命周期',
  events_sse: 'SSE 事件流',
  webhook: '终态 webhook',
  results: '结果查询',
  artifacts: '产物下载',
  resources: '设备/代理/配置',
  mcp: 'MCP 工具',
  preview: '任务预演',
  dry_run: 'dry_run 自检',
};

/** 浏览器引擎标签（与供给层 types.ENGINE_* 一致） */
const ENGINE_LABELS = { chromium: 'Chrome / Chromium', firefox: 'Firefox' };

/** 候选来源标签（与供给层 types.SOURCE_* 一致） */
const SOURCE_LABELS = {
  custom_env: '自定义（环境变量）',
  custom_ini: '自定义（ini）',
  managed: '托管',
  playwright_cache: 'Playwright 缓存',
  system: '系统',
  legacy_bundled: '随包遗留',
};

/**
 * 候选告警码 → 人读文案。
 *
 * 服务端只给机读码（warnings[]，例如 macOS 隔离位 quarantined），文案在前端收口：
 * 「能用但要说一声」的告警必须显示出来，否则用户会在「已就绪但启动被拦」里打转。
 */
const WARNING_LABELS = {
  quarantined: '带隔离位：先右键打开一次',
  arch_mismatch: '架构与宿主不一致（转译运行）',
  world_writable: '所在目录对所有人可写',
  not_playwright_build: '不是 Playwright 构建，驱动不了',
  probe_failed: '真启动探针失败',
};

/** 安装状态机中文标签（§5.2：precheck→downloading→…→ready） */
const INSTALL_STATE_LABELS = {
  idle: '空闲',
  precheck: '预检',
  downloading: '下载中',
  verifying: '校验中',
  extracting: '解压中',
  registering: '登记中',
  probing: '探针中',
  retrying: '重试中',
  ready: '就绪',
  failed: '失败',
  cancelled: '已取消',
};

/** 权限提示：按钮置灰时必须说明「为什么不能点 / 怎么办」 */
const SCOPE_PENDING_TIP = '正在读取当前 token 的权限…';
const SCOPE_ADMIN_TIP = '当前 token 缺少 admin scope：换一个带 admin 的 token 后重试（scope 不足）';
const DESKTOP_ONLY_PATH_TIP =
  '桌面端专有：WebUI 无法访问客户端磁盘，请在 SCOPE 桌面端「设置 → 浏览器 → 指定路径…」指定';
const DESKTOP_ONLY_DIR_TIP =
  '桌面端专有：打开所在目录请用桌面端「设置 → 浏览器 → 打开所在目录」';

/** 当前 token 的 scopes（null = 还没读到，按「无权限」渲染并提示等待） */
let scopes = null;

/** 浏览器安装进度订阅（卸载视图时必须关掉，避免定时器泄漏） */
let installStream = null;

/** 是否正在走一次安装（受理 + 订阅期间禁用重复点击） */
let installBusy = false;

/** 卸载回调 */
let cleanup = null;

/** 挂载设置页。ctx 由 router.js 提供：{ api, route, params, navigate, ... } */
export function mount(container, ctx) {
  const apiClient = ctx && ctx.api ? ctx.api : api;

  const root = document.createElement('div');
  root.className = 'stack settings-view';
  root.dataset.view = 'settings';
  root.innerHTML = buildMarkup();
  container.appendChild(root);

  const els = collect(root);
  const listeners = [];

  // 每次挂载都按「权限未知 + 无安装」重新开始，避免上一个视图的状态泄漏过来。
  scopes = null;
  installStream = null;
  installBusy = false;

  function on(element, type, handler) {
    if (!element) return;
    element.addEventListener(type, handler);
    listeners.push([element, type, handler]);
  }

  // ----------------------------------------------------------- 浏览器内核 --

  /** 权限决定按钮可用性：admin 才能安装/探针；指定路径/打开目录是桌面端专有。 */
  function applyScopePermissions() {
    const canAdmin = Array.isArray(scopes) && scopes.indexOf('admin') >= 0;
    const adminTip = scopes === null ? SCOPE_PENDING_TIP : SCOPE_ADMIN_TIP;
    [els.browserInstall, els.browserVerify].forEach(function (button) {
      if (!button) return;
      button.disabled = !canAdmin || installBusy;
      button.title = canAdmin ? '' : adminTip;
      button.setAttribute('aria-disabled', button.disabled ? 'true' : 'false');
    });
    [
      [els.browserPath, DESKTOP_ONLY_PATH_TIP],
      [els.browserDir, DESKTOP_ONLY_DIR_TIP],
    ].forEach(function (pair) {
      const button = pair[0];
      if (!button) return;
      // WebUI 访问不到客户端磁盘：这两个动作在浏览器里不可能实现，置灰并说明去处。
      button.disabled = true;
      button.title = pair[1];
      button.setAttribute('aria-disabled', 'true');
    });
    if (els.browserReload) els.browserReload.disabled = installBusy;
  }

  function clearBrowserError() {
    if (!els.browserError) return;
    els.browserError.hidden = true;
    els.browserError.textContent = '';
  }

  function showBrowserError(message) {
    if (!els.browserError) return;
    els.browserError.hidden = false;
    els.browserError.textContent = String(message || '浏览器操作失败');
  }

  function setProgress(percent, tone) {
    if (!els.browserProgressBar) return;
    const width = Math.max(0, Math.min(100, Math.round(Number(percent) || 0)));
    els.browserProgressBar.style.width = width + '%';
    const track = els.browserProgressBar.parentNode;
    if (!track) return;
    // 读屏用户也要能知道进度：role=progressbar 的 aria-valuenow 与视觉宽度同步。
    track.setAttribute('aria-valuenow', String(width));
    track.classList.remove('progress--ok', 'progress--err');
    if (tone === 'ok') track.classList.add('progress--ok');
    if (tone === 'err') track.classList.add('progress--err');
  }

  function renderInstallJob(job) {
    if (!job) return;
    if (els.browserProgressWrap) els.browserProgressWrap.hidden = false;
    const state = String(job.state || '');
    const terminal = Boolean(job.terminal);
    if (els.browserInstallState) {
      els.browserInstallState.textContent = INSTALL_STATE_LABELS[state] || state || '进行中';
      els.browserInstallState.className = 'badge ' + (
        state === 'ready' ? 'badge--ok' : (state === 'failed' || state === 'cancelled') ? 'badge--fail' : 'badge--run'
      );
    }
    const percent = Math.round((Number(job.progress) || 0) * 100);
    const parts = [percent + '%'];
    if (job.bytes_total) parts.push(formatBytes(job.bytes_done) + ' / ' + formatBytes(job.bytes_total));
    if (job.message) parts.push(String(job.message));
    if (job.reason) parts.push('原因：' + String(job.reason));
    if (els.browserInstallText) els.browserInstallText.textContent = parts.join(' · ');
    setProgress(
      terminal && state === 'ready' ? 100 : percent,
      state === 'ready' ? 'ok' : (state === 'failed' || state === 'cancelled') ? 'err' : ''
    );
  }

  function finishInstall(job) {
    installStream = null;
    installBusy = false;
    applyScopePermissions();
    if (els.browserInstallMode) els.browserInstallMode.textContent = '订阅已结束';
    if (job && job.ok) {
      clearBrowserError();
      // 装完立刻重新检测：WebUI 也能看到「托管 Firefox（就绪）」而不必刷新页面。
      loadBrowsers();
      return;
    }
    const reason = job && job.reason ? String(job.reason) : '';
    const errCode = job && job.err_code ? String(job.err_code) : '';
    const detail = reason ? '（' + reason + (errCode ? ' / ' + errCode : '') + '）' : '';
    showBrowserError('安装失败：' + ((job && job.message) || '未知原因') + detail);
    // 失败后也刷新一次（保留上面的错误文案）：候选表可能已变成「broken」，用户要能看到。
    loadBrowsers({ preserveError: true });
  }

  function subscribeInstall(jobId) {
    installStream = sse.openBrowserInstallEvents({
      jobId: jobId,
      onProgress: function (job) {
        renderInstallJob(job);
      },
      onTerminal: function (job) {
        renderInstallJob(job);
        finishInstall(job);
      },
      onStatus: function (status) {
        if (!els.browserInstallMode) return;
        const patch = status || {};
        els.browserInstallMode.textContent = '通道：' + (patch.mode || 'sse') +
          (patch.state === 'fallback' ? '（SSE 不可用，已降级轮询）' : '');
      },
    });
  }

  async function startInstall() {
    if (installBusy) return;
    const engine = els.browserEngine && els.browserEngine.value ? els.browserEngine.value : 'firefox';
    installBusy = true;
    applyScopePermissions();
    clearBrowserError();
    if (els.browserProgressWrap) els.browserProgressWrap.hidden = false;
    if (els.browserInstallState) {
      els.browserInstallState.textContent = INSTALL_STATE_LABELS.precheck;
      els.browserInstallState.className = 'badge badge--run';
    }
    if (els.browserInstallText) {
      els.browserInstallText.textContent = engineLabel(engine) + ' · 正在受理安装任务…';
    }
    if (els.browserInstallMode) els.browserInstallMode.textContent = '';
    setProgress(0, '');
    let accepted = null;
    try {
      accepted = await apiClient.postJSON('/browsers/install', { engine: engine, source: 'managed' });
    } catch (error) {
      installBusy = false;
      applyScopePermissions();
      showBrowserError(error && error.actionText ? error.actionText : '安装受理失败：' + String(error && error.message ? error.message : error));
      if (els.browserInstallState) {
        els.browserInstallState.textContent = INSTALL_STATE_LABELS.failed;
        els.browserInstallState.className = 'badge badge--fail';
      }
      setProgress(0, 'err');
      return;
    }
    const jobId = accepted && accepted.job_id ? String(accepted.job_id) : '';
    if (!jobId) {
      installBusy = false;
      applyScopePermissions();
      showBrowserError('安装受理响应缺少 job_id');
      return;
    }
    subscribeInstall(jobId);
    applyScopePermissions();
  }

  async function runVerify() {
    const engine = els.browserEngine && els.browserEngine.value ? els.browserEngine.value : 'firefox';
    clearBrowserError();
    if (els.browserProgressWrap) els.browserProgressWrap.hidden = false;
    if (els.browserInstallState) {
      els.browserInstallState.textContent = INSTALL_STATE_LABELS.probing;
      els.browserInstallState.className = 'badge badge--run';
    }
    if (els.browserInstallText) els.browserInstallText.textContent = engineLabel(engine) + ' · 正在跑真启动探针…';
    let data = null;
    try {
      data = await apiClient.postJSON('/browsers/verify', { engine: engine });
    } catch (error) {
      showBrowserError(error && error.actionText ? error.actionText : '探针失败：' + String(error && error.message ? error.message : error));
      if (els.browserInstallState) {
        els.browserInstallState.textContent = INSTALL_STATE_LABELS.failed;
        els.browserInstallState.className = 'badge badge--fail';
      }
      setProgress(0, 'err');
      return;
    }
    const results = data && Array.isArray(data.results) ? data.results : [];
    if (!results.length) {
      showBrowserError('没有可验证的托管版本：先「下载或更新」装一个');
      if (els.browserInstallState) {
        els.browserInstallState.textContent = INSTALL_STATE_LABELS.failed;
        els.browserInstallState.className = 'badge badge--fail';
      }
      return;
    }
    const ok = Boolean(data && data.ok);
    if (els.browserInstallState) {
      els.browserInstallState.textContent = ok ? INSTALL_STATE_LABELS.ready : INSTALL_STATE_LABELS.failed;
      els.browserInstallState.className = 'badge ' + (ok ? 'badge--ok' : 'badge--fail');
    }
    if (els.browserInstallText) {
      els.browserInstallText.textContent = results.map(function (item) {
        return engineLabel(item.engine) + ' ' + String(item.version) + '：' + (item.ok ? '通过' : '失败') +
          (item.detail ? '（' + String(item.detail) + '）' : '') + ' · ' + String(item.elapsed_ms) + 'ms';
      }).join(' · ');
    }
    setProgress(ok ? 100 : 0, ok ? 'ok' : 'err');
    loadBrowsers();
  }

  function renderEngineRow(engine) {
    const selected = engine && engine.selected && typeof engine.selected === 'object' ? engine.selected : null;
    const warnings = selected && Array.isArray(selected.warnings) ? selected.warnings : [];
    const status = !selected
      ? '<span class="badge badge--fail">未找到</span>'
      : warnings.length
        ? '<span class="badge badge--wait">警告</span> ' + warnings.map(warningChip).join(' ')
        : '<span class="badge badge--ok">就绪</span>';
    const installs = engine && Array.isArray(engine.installs) ? engine.installs : [];
    const installsText = installs.length
      ? installs.map(function (item) {
          const status = String(item && item.status ? item.status : '');
          return escapeHtml(item && item.version ? item.version : '—') +
            (status && status !== 'ok' ? '（' + escapeHtml(status) + '）' : '');
        }).join(' / ')
      : '—';
    const version = selected && selected.version ? String(selected.version) : '版本未知';
    return [
      '<tr data-engine="' + escapeHtml(engine && engine.engine ? engine.engine : '') + '"' +
        ' data-available="' + (engine && engine.available ? 'true' : 'false') + '">',
      '  <td>' + escapeHtml(engineLabel(engine && engine.engine ? engine.engine : '')) + '</td>',
      '  <td>' + escapeHtml(selected ? sourceLabel(selected.source) : '—') + '</td>',
      '  <td class="numeric">' + escapeHtml(version) + '</td>',
      '  <td class="numeric">' + escapeHtml(selected && selected.arch ? String(selected.arch) : '—') + '</td>',
      '  <td data-role="engine-status">' + status + '</td>',
      '  <td class="caption muted">' + installsText + '</td>',
      '</tr>',
    ].join('\n');
  }

  function renderBrowsers(data) {
    const payload = data && typeof data === 'object' ? data : {};
    const host = payload.host && typeof payload.host === 'object' ? payload.host : {};
    const engines = Array.isArray(payload.engines) ? payload.engines : [];

    if (els.browserHost) {
      els.browserHost.textContent = String(host.platform || '?') + '/' + String(host.arch || '?');
      els.browserHost.title = payload.paths_masked
        ? '路径已脱敏：当前 token 没有 config:read scope'
        : '路径未脱敏：当前 token 带 config:read scope';
    }
    // 告警计数：候选全表 + 选中项都算，按 engine|path 去重（selected 通常也在 candidates 里）。
    const warningKeys = new Set();
    engines.forEach(function (engine) {
      const candidates = engine && Array.isArray(engine.candidates) ? engine.candidates : [];
      candidates.forEach(function (item) {
        if (!item || !Array.isArray(item.warnings) || item.warnings.length === 0) return;
        warningKeys.add(String(item.engine || '') + '|' + String(item.path || ''));
      });
      const selected = engine && engine.selected ? engine.selected : null;
      if (!selected || !Array.isArray(selected.warnings) || selected.warnings.length === 0) return;
      warningKeys.add(String(selected.engine || (engine && engine.engine) || '') + '|' + String(selected.path || ''));
    });
    const warningCount = warningKeys.size;
    if (els.browserSummary) {
      els.browserSummary.textContent = payload.available
        ? '可用' + (warningCount ? ' · ' + warningCount + ' 条告警' : '')
        : '未找到可用内核';
      els.browserSummary.className = 'badge ' + (
        payload.available ? (warningCount ? 'badge--wait' : 'badge--ok') : 'badge--fail'
      );
    }
    if (els.browserRows) {
      els.browserRows.innerHTML = engines.length
        ? engines.map(renderEngineRow).join('')
        : '<tr><td colspan="6" class="caption muted">没有引擎信息</td></tr>';
    }
    if (els.browserLock) {
      const lock = payload.lock && typeof payload.lock === 'object' ? payload.lock : {};
      const versions = lock.versions && typeof lock.versions === 'object' ? lock.versions : {};
      const parts = Object.keys(versions).map(function (key) {
        const list = Array.isArray(versions[key]) ? versions[key] : [];
        return engineLabel(key) + ' ' + (list.length ? list.join(' / ') : '无');
      });
      els.browserLock.textContent = lock.found
        ? '版本矩阵：' + (parts.join(' · ') || '空')
        : '版本矩阵缺失（可探测不可装）：' + String(lock.note || '需要 browsers.lock.json');
    }
    if (els.browserExplanation) {
      const lines = engines.map(function (engine) {
        const text = engine && engine.explanation ? String(engine.explanation) : '';
        return text ? engineLabel(engine.engine) + '：' + text : '';
      }).filter(Boolean);
      els.browserExplanation.hidden = lines.length === 0;
      els.browserExplanation.textContent = lines.join(' · ');
    }
    if (els.browserEngine) {
      const missing = engines.filter(function (engine) {
        return engine && engine.available === false;
      });
      const preferred = missing.length ? String(missing[0].engine) : 'firefox';
      if (preferred === 'chromium' || preferred === 'firefox') els.browserEngine.value = preferred;
    }
    applyScopePermissions();
  }

  async function loadBrowsers(options) {
    // 默认清错误；安装失败后又需要刷新候选表，此时用 preserveError 保留失败原因。
    if (!(options && options.preserveError)) clearBrowserError();
    try {
      const data = await apiClient.getJSON('/browsers');
      renderBrowsers(data || {});
    } catch (error) {
      if (els.browserSummary) {
        els.browserSummary.textContent = '读取失败';
        els.browserSummary.className = 'badge badge--fail';
      }
      showBrowserError(
        error && error.actionText
          ? error.actionText
          : '浏览器状态读取失败：' + String(error && error.message ? error.message : error)
      );
    }
  }

  // ----------------------------------------------------------- 配置只读 --

  async function loadConfig() {
    try {
      const data = await apiClient.getJSON('/config');
      renderConfig(els, data || {});
    } catch (error) {
      renderError(els, error);
    }
  }

  function renderConfig(elsRef, data) {
    const settings = data.settings && typeof data.settings === 'object' ? data.settings : {};
    if (elsRef.settingsSource) {
      // 只显示文件名：即使服务端将来把路径塞进 settings_source，也不会泄漏绝对路径
      elsRef.settingsSource.textContent =
        baseName(data.settings_source || 'setting.ini') + (data.settings_available ? '' : '（未找到，展示默认值）');
    }
    if (elsRef.settingsRows) {
      elsRef.settingsRows.innerHTML = SETTING_FIELDS.map(function (entry) {
        const value = settings[entry[0]];
        return [
          '<tr data-setting="' + escapeHtml(entry[0]) + '">',
          '<td class="numeric">' + escapeHtml(entry[0]) + '</td>',
          '<td>' + escapeHtml(entry[1]) + '</td>',
          '<td class="numeric">' + escapeHtml(formatValue(value)) + '</td>',
          '</tr>',
        ].join('');
      }).join('');
    }
    if (elsRef.withheld) {
      const keys = Array.isArray(data.withheld_keys) ? data.withheld_keys : [];
      elsRef.withheld.innerHTML = keys.length
        ? [
            '<span class="caption muted">已脱敏（只显示键名）：</span>',
            keys.map(function (key) { return '<span class="badge badge--wait">' + escapeHtml(key) + '</span>'; }).join(''),
          ].join('')
        : '<span class="caption muted">没有需要脱敏的键</span>';
    }
    if (elsRef.configWarnings) {
      const warnings = Array.isArray(data.warnings) ? data.warnings : [];
      elsRef.configWarnings.innerHTML = warnings
        .map(function (item) { return '<li>' + escapeHtml(item) + '</li>'; })
        .join('');
    }
    if (elsRef.serviceGrid) {
      const service = data.service && typeof data.service === 'object' ? data.service : {};
      elsRef.serviceGrid.innerHTML = SERVICE_FIELDS.map(function (entry) {
        return [
          '<div class="field" data-service="' + escapeHtml(entry[0]) + '">',
          '  <span class="field__label">' + escapeHtml(entry[1]) + '</span>',
          '  <p class="numeric">' + escapeHtml(formatValue(service[entry[0]])) + '</p>',
          '</div>',
        ].join('');
      }).join('');
    }
  }

  // ----------------------------------------------------------- 能力开关 --

  async function loadCapabilities() {
    try {
      const data = await apiClient.getJSON('/capabilities');
      // scopes 决定浏览器卡片的按钮是否可用（admin 才能安装/探针）。
      scopes = data && Array.isArray(data.scopes) ? data.scopes.slice() : [];
      renderCapabilities(els, data || {});
      applyScopePermissions();
    } catch (error) {
      renderError(els, error);
      // 权限读不到就按「无 admin」处理：宁可多一次 tooltip，也不要给假按钮。
      scopes = scopes === null ? [] : scopes;
      applyScopePermissions();
    }
  }

  function renderCapabilities(elsRef, data) {
    if (elsRef.versions) {
      elsRef.versions.textContent = [
        'app ' + (data.app_version || '—'),
        'package ' + (data.package_version || '—'),
        'api ' + (data.api_version || '—'),
      ].join(' · ');
    }
    if (elsRef.flags) {
      const flags = data.feature_flags && typeof data.feature_flags === 'object' ? data.feature_flags : {};
      const keys = Object.keys(flags);
      elsRef.flags.innerHTML = keys.length
        ? keys.map(function (key) {
            const enabled = Boolean(flags[key]);
            return [
              '<div class="card cluster" data-flag="' + escapeHtml(key) + '">',
              '  <span class="badge ' + (enabled ? 'badge--ok' : 'badge--fail') + '">' + (enabled ? '开启' : '关闭') + '</span>',
              '  <span class="caption">' + escapeHtml(FLAG_LABELS[key] || key) + '</span>',
              '  <span class="spacer"></span>',
              '  <span class="caption muted numeric">' + escapeHtml(key) + '</span>',
              '</div>',
            ].join('');
          }).join('')
        : '<p class="caption muted">没有能力开关信息</p>';
    }
    if (elsRef.capabilitiesMeta) {
      const scopes = Array.isArray(data.scopes) ? data.scopes : [];
      const modes = Array.isArray(data.scan_modes) ? data.scan_modes : [];
      const engines = Array.isArray(data.browser_engines) ? data.browser_engines : [];
      const limits = data.limits && typeof data.limits === 'object' ? data.limits : {};
      elsRef.capabilitiesMeta.textContent = [
        'scopes：' + (scopes.join(' / ') || '—'),
        '模式：' + (modes.join(' / ') || '—'),
        '内核：' + (engines.join(' / ') || '—'),
        '上限：轮数 ' + formatValue(limits.max_task_count) +
          ' · 扫码 ' + formatValue(limits.max_scan_count) +
          ' · 超时 ' + formatValue(limits.max_timeout_seconds) + 's',
      ].join(' · ');
    }
  }

  // --------------------------------------------------------------- 工具 --

  async function loadTools() {
    try {
      const data = await apiClient.getJSON('/tools.json');
      renderTools(els, data || {});
    } catch (error) {
      renderError(els, error);
    }
  }

  function renderTools(elsRef, data) {
    const tools = Array.isArray(data.tools) ? data.tools : [];
    if (elsRef.toolCount) elsRef.toolCount.textContent = tools.length + ' 个工具';
    if (!elsRef.toolList) return;
    elsRef.toolList.innerHTML = tools.length
      ? tools.map(renderTool).join('')
      : '<p class="caption muted">没有可用的工具定义</p>';
  }

  function renderTool(tool) {
    const schema = tool.inputSchema && typeof tool.inputSchema === 'object' ? tool.inputSchema : {};
    const properties = schema.properties && typeof schema.properties === 'object' ? schema.properties : {};
    const required = Array.isArray(schema.required) ? schema.required : [];
    const paramNames = Object.keys(properties);
    const params = paramNames.length
      ? paramNames
          .map(function (name) {
            return name + (required.indexOf(name) >= 0 ? '*' : '');
          })
          .join(', ')
      : '无参数';
    return [
      '<details class="group" data-tool="' + escapeHtml(tool.name) + '">',
      '  <summary class="group__title">' + escapeHtml(tool.name) + ' · ' + escapeHtml(tool.title || '') + '</summary>',
      '  <p class="caption">' + escapeHtml(tool.description || '') + '</p>',
      '  <p class="caption muted numeric">参数：' + escapeHtml(params) + '</p>',
      '</details>',
    ].join('');
  }

  // --------------------------------------------------------- stdio 复制 --

  async function copyStdioCommand() {
    const text = STDIO_COMMAND;
    let copied = false;
    try {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        await navigator.clipboard.writeText(text);
        copied = true;
      }
    } catch (error) {
      copied = false;
    }
    if (!copied) {
      // 降级：临时 textarea + execCommand，兼容无剪贴板权限的浏览器
      try {
        const holder = document.createElement('textarea');
        holder.value = text;
        holder.setAttribute('readonly', 'readonly');
        holder.className = 'sr-only';
        document.body.appendChild(holder);
        holder.select();
        copied = document.execCommand('copy');
        document.body.removeChild(holder);
      } catch (error) {
        copied = false;
      }
    }
    showCopyNotice(copied ? '已复制到剪贴板' : '复制失败：请手动选中命令后 Ctrl+C');
  }

  function showCopyNotice(message) {
    if (!els.copyNotice) return;
    els.copyNotice.hidden = false;
    els.copyNotice.textContent = message;
  }

  // ------------------------------------------------------------- 绑定 ----

  on(els.reloadButton, 'click', function () {
    clearError(els);
    loadConfig();
    loadCapabilities();
    loadTools();
    loadBrowsers();
  });
  on(els.copyButton, 'click', copyStdioCommand);
  on(els.browserReload, 'click', function () {
    loadBrowsers();
  });
  on(els.browserInstall, 'click', function () {
    startInstall();
  });
  on(els.browserVerify, 'click', function () {
    runVerify();
  });

  applyScopePermissions();
  loadConfig();
  loadCapabilities();
  loadTools();
  loadBrowsers();

  cleanup = function () {
    if (installStream) {
      try {
        installStream.close();
      } catch (error) {
        console.warn('[settings] 关闭安装进度订阅失败', error);
      }
      installStream = null;
    }
    installBusy = false;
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
    '<section class="card stack" data-role="browser-panel" data-testid="browser-panel">',
    '  <div class="cluster">',
    '    <p class="card__title">浏览器内核</p>',
    '    <span class="badge badge--wait" data-role="browser-host" data-testid="browser-host">宿主机 —</span>',
    '    <span class="badge badge--wait" data-role="browser-summary" data-testid="browser-summary">检查中</span>',
    '    <span class="spacer"></span>',
    '    <label class="caption" for="browserEngineSelect">安装引擎</label>',
    '    <select id="browserEngineSelect" class="select browser-engine-select" data-role="browser-engine" data-testid="browser-engine">',
    '      <option value="firefox">Firefox（托管）</option>',
    '      <option value="chromium">Chrome / Chromium</option>',
    '    </select>',
    '    <button type="button" class="btn btn--ghost btn--sm" data-role="browser-reload" data-testid="browser-reload">重新检测</button>',
    '    <button type="button" class="btn btn--primary btn--sm" data-role="browser-install" data-testid="browser-install" data-requires="admin">下载或更新</button>',
    '    <button type="button" class="btn btn--ghost btn--sm" data-role="browser-verify" data-testid="browser-verify" data-requires="admin">运行探针</button>',
    '    <button type="button" class="btn btn--ghost btn--sm" data-role="browser-path" data-testid="browser-path" data-requires="desktop">指定路径…</button>',
    '    <button type="button" class="btn btn--ghost btn--sm" data-role="browser-dir" data-testid="browser-dir" data-requires="desktop">打开目录</button>',
    '  </div>',
    '  <div class="table-wrap">',
    '    <table class="table" data-testid="browser-engines">',
    '      <thead><tr><th>引擎</th><th>来源</th><th>版本</th><th>架构</th><th>状态</th><th>托管安装</th></tr></thead>',
    '      <tbody data-role="browser-rows" data-testid="browser-rows"></tbody>',
    '    </table>',
    '  </div>',
    '  <p class="caption muted" data-role="browser-lock" data-testid="browser-lock"></p>',
    '  <p class="caption" data-role="browser-explanation" data-testid="browser-explanation" hidden></p>',
    '  <div class="stack stack--tight" data-role="browser-progress-wrap" data-testid="browser-progress-wrap" hidden>',
    '    <div class="cluster">',
    '      <span class="badge badge--run" data-role="browser-install-state" data-testid="browser-install-state">准备中</span>',
    '      <span class="caption muted numeric" role="status" aria-live="polite" data-role="browser-install-text" data-testid="browser-install-text"></span>',
    '      <span class="spacer"></span>',
    '      <span class="caption muted" data-role="browser-install-mode" data-testid="browser-install-mode"></span>',
    '    </div>',
    '    <div class="progress" role="progressbar" aria-label="安装进度" aria-valuemin="0" aria-valuemax="100" aria-valuenow="0" data-role="browser-progress"><div class="progress__bar" data-role="browser-progress-bar" data-testid="browser-progress-bar" style="width:0%"></div></div>',
    '  </div>',
    '  <p class="caption form-error" data-role="browser-error" data-testid="browser-error" role="alert" hidden></p>',
    '</section>',
    '',
    '<section class="card stack" data-role="config-panel" data-testid="config-panel">',
    '  <div class="cluster">',
    '    <p class="card__title">运行期配置（只读）</p>',
    '    <span class="badge badge--wait" data-role="settings-source" data-testid="settings-source">setting.ini</span>',
    '    <span class="spacer"></span>',
    '    <button type="button" class="btn btn--ghost btn--sm" data-role="reload" data-testid="reload-settings">刷新</button>',
    '  </div>',
    '  <div class="table-wrap">',
    '    <table class="table" data-testid="settings-table">',
    '      <thead><tr><th>键</th><th>含义</th><th>值</th></tr></thead>',
    '      <tbody data-role="settings-rows" data-testid="settings-rows"></tbody>',
    '    </table>',
    '  </div>',
    '  <div class="cluster" data-role="withheld" data-testid="withheld"></div>',
    '  <ul class="caption" data-role="config-warnings" data-testid="config-warnings"></ul>',
    '</section>',
    '',
    '<section class="card stack" data-role="service-panel" data-testid="service-panel">',
    '  <p class="card__title">服务配置（无路径、无密钥）</p>',
    '  <div class="grid-4" data-role="service-grid" data-testid="service-grid"></div>',
    '</section>',
    '',
    '<section class="card stack" data-role="capabilities-panel" data-testid="capabilities-panel">',
    '  <div class="cluster">',
    '    <p class="card__title">能力开关</p>',
    '    <span class="spacer"></span>',
    '    <p class="caption muted numeric" data-role="versions" data-testid="versions"></p>',
    '  </div>',
    '  <div class="grid-4" data-role="flags" data-testid="flags"></div>',
    '  <p class="caption muted" data-role="capabilities-meta" data-testid="capabilities-meta"></p>',
    '</section>',
    '',
    '<section class="card stack" data-role="tools-panel" data-testid="tools-panel">',
    '  <div class="cluster">',
    '    <p class="card__title">MCP / function-calling 工具</p>',
    '    <span class="badge badge--run" data-role="tool-count" data-testid="tool-count">0 个工具</span>',
    '    <span class="spacer"></span>',
    '    <button type="button" class="btn btn--ghost btn--sm" data-role="copy" data-testid="copy-stdio">复制 stdio 冒烟命令</button>',
    '    <span class="caption muted" data-role="copy-notice" data-testid="copy-notice" hidden></span>',
    '  </div>',
    '  <p class="caption muted">stdio 冒烟：<span class="numeric" data-role="stdio-command" data-testid="stdio-command">' + STDIO_COMMAND + '</span></p>',
    '  <div class="stack stack--tight" data-role="tool-list" data-testid="tool-list"></div>',
    '</section>',
    '',
    '<p class="caption form-error" data-role="form-error" data-testid="settings-error" role="alert" hidden></p>',
  ].join('\n');
}

function collect(root) {
  const one = function (role) {
    return root.querySelector('[data-role="' + role + '"]');
  };
  return {
    root: root,
    browserHost: one('browser-host'),
    browserSummary: one('browser-summary'),
    browserRows: one('browser-rows'),
    browserLock: one('browser-lock'),
    browserExplanation: one('browser-explanation'),
    browserEngine: one('browser-engine'),
    browserReload: one('browser-reload'),
    browserInstall: one('browser-install'),
    browserVerify: one('browser-verify'),
    browserPath: one('browser-path'),
    browserDir: one('browser-dir'),
    browserProgressWrap: one('browser-progress-wrap'),
    browserInstallState: one('browser-install-state'),
    browserInstallText: one('browser-install-text'),
    browserInstallMode: one('browser-install-mode'),
    browserProgressBar: one('browser-progress-bar'),
    browserError: one('browser-error'),
    settingsSource: one('settings-source'),
    settingsRows: one('settings-rows'),
    withheld: one('withheld'),
    configWarnings: one('config-warnings'),
    serviceGrid: one('service-grid'),
    versions: one('versions'),
    flags: one('flags'),
    capabilitiesMeta: one('capabilities-meta'),
    toolCount: one('tool-count'),
    toolList: one('tool-list'),
    stdioCommand: one('stdio-command'),
    copyButton: one('copy'),
    copyNotice: one('copy-notice'),
    reloadButton: one('reload'),
    formError: one('form-error'),
  };
}

function escapeHtml(value) {
  const map = { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' };
  return String(value === undefined || value === null ? '' : value).replace(/[&<>"']/g, function (ch) {
    return map[ch];
  });
}

/** 引擎名 → 中文标签（未知引擎原样显示） */
function engineLabel(engine) {
  const key = String(engine || '');
  return ENGINE_LABELS[key] || key || '—';
}

/** 来源 → 中文标签（未知来源原样显示，不隐藏信息） */
function sourceLabel(source) {
  const key = String(source || '');
  return SOURCE_LABELS[key] || key || '—';
}

/** 告警码 → 徽章（文案收口在 WARNING_LABELS，未知码原样显示） */
function warningChip(code) {
  const key = String(code || '');
  const text = WARNING_LABELS[key] || key;
  return '<span class="badge badge--wait" data-warning="' + escapeHtml(key) + '">' + escapeHtml(text) + '</span>';
}

/** 字节数 → `12.3 MB`（与服务端进度字段同口径） */
function formatBytes(value) {
  const size = Number(value);
  if (!Number.isFinite(size) || size <= 0) return '0 B';
  const units = ['B', 'KB', 'MB', 'GB'];
  let rest = size;
  let index = 0;
  while (rest >= 1024 && index < units.length - 1) {
    rest /= 1024;
    index += 1;
  }
  return (index === 0 ? Math.round(rest) : rest.toFixed(1)) + ' ' + units[index];
}

/** 取文件名（去掉 Unix/Windows 目录前缀，防御性脱敏） */
function baseName(value) {
  const text = String(value === undefined || value === null ? '' : value);
  return text.replace(/^.*[\\/]/, '');
}

/** 值展示：布尔转「是/否」，null 给「—」，数组用 / 连接 */
function formatValue(value) {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'boolean') return value ? '是' : '否';
  if (Array.isArray(value)) return value.length ? value.join(' / ') : '—';
  if (typeof value === 'object') return JSON.stringify(value);
  return String(value);
}

function renderError(els, error) {
  if (!els.formError) return;
  els.formError.hidden = false;
  els.formError.textContent = error && error.actionText
    ? error.actionText
    : '读取失败：' + String(error && error.message ? error.message : error);
}

function clearError(els) {
  if (!els.formError) return;
  els.formError.hidden = true;
  els.formError.textContent = '';
}
