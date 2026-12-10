#!/usr/bin/env node
/*
 * Collect Android Chrome remote-debugging evidence via CDP.
 * Output is written under /Users/crymang/Works/KunKun/report/mobile_cdp_<timestamp>/
 */
const fs = require('fs');
const path = require('path');
const { execFileSync } = require('child_process');

const ROOT = '/Users/crymang/Works/KunKun';
const OUT = path.join(ROOT, 'report', `mobile_cdp_${new Date().toISOString().replace(/[-:]/g, '').replace(/\.\d+Z$/, 'Z')}`);
const RAW = path.join(OUT, 'raw');
const JSRAW = path.join(OUT, 'js_raw');
const SNAP = path.join(OUT, 'snapshots');
for (const d of [OUT, RAW, JSRAW, SNAP]) fs.mkdirSync(d, { recursive: true });

const DEVICE = process.env.ADB_SERIAL || 'R5CRC2PDZ2X';
const PORT = Number(process.env.CDP_PORT || 9222);
const WAIT_MS = Number(process.env.COLLECT_WAIT_MS || 20000);

function safeName(s) {
  return String(s || 'empty')
    .replace(/^https?:\/\//, '')
    .replace(/[^a-zA-Z0-9._-]+/g, '_')
    .slice(0, 180) || 'empty';
}
function redact(value) {
  if (value == null) return value;
  if (typeof value === 'string') {
    let v = value;
    v = v.replace(/(authorization\s*[:=]\s*)(bearer\s+)?[A-Za-z0-9._~+\/-]{12,}/ig, '$1$2[REDACTED]');
    v = v.replace(/((?:token|access_token|refresh_token|auth|password|passwd|secret|key|cookie|session|sid)\s*[=:]\s*)[^&\s"'<>]{6,}/ig, '$1[REDACTED]');
    v = v.replace(/([?&](?:token|access_token|refresh_token|auth|password|passwd|secret|key|sid)=)[^&#]+/ig, '$1[REDACTED]');
    v = v.replace(/(Cookie:\s*)[^\n\r]+/ig, '$1[REDACTED]');
    v = v.replace(/([A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,}\.[A-Za-z0-9_-]{16,})/g, '[REDACTED_JWT]');
    return v;
  }
  if (Array.isArray(value)) return value.map(redact);
  if (typeof value === 'object') {
    const out = {};
    for (const [k, v] of Object.entries(value)) {
      if (/authorization|cookie|token|password|passwd|secret|session|sid|key/i.test(k)) out[k] = '[REDACTED]';
      else out[k] = redact(v);
    }
    return out;
  }
  return value;
}
function writeJson(file, data) { fs.writeFileSync(file, JSON.stringify(redact(data), null, 2)); }
function writeText(file, data) { fs.writeFileSync(file, redact(String(data))); }
function sleep(ms) { return new Promise(r => setTimeout(r, ms)); }

try { execFileSync('adb', ['-s', DEVICE, 'forward', `tcp:${PORT}`, 'localabstract:chrome_devtools_remote'], { stdio: 'ignore' }); } catch (e) {}

class CDP {
  constructor(url) { this.url = url; this.id = 0; this.pending = new Map(); this.handlers = []; }
  connect() {
    return new Promise((resolve, reject) => {
      this.ws = new WebSocket(this.url);
      this.ws.onopen = resolve;
      this.ws.onerror = reject;
      this.ws.onmessage = (ev) => {
        const msg = JSON.parse(ev.data);
        if (msg.id && this.pending.has(msg.id)) {
          const { resolve, reject } = this.pending.get(msg.id); this.pending.delete(msg.id);
          if (msg.error) reject(new Error(JSON.stringify(msg.error))); else resolve(msg.result || {});
        } else {
          for (const h of this.handlers) h(msg);
        }
      };
    });
  }
  send(method, params = {}, sessionId) {
    return new Promise((resolve, reject) => {
      const id = ++this.id;
      this.pending.set(id, { resolve, reject });
      const msg = { id, method, params };
      if (sessionId) msg.sessionId = sessionId;
      this.ws.send(JSON.stringify(msg));
    });
  }
  on(fn) { this.handlers.push(fn); }
  close() { try { this.ws.close(); } catch (_) {} }
}

const instrumentation = `(() => {
  const safe = (v) => { try { return JSON.parse(JSON.stringify(v)); } catch(e) { return String(v); } };
  const log = (type, data) => { try { (window.__hermesBehaviorLog ||= []).push({ts: Date.now(), type, data: safe(data)}); } catch(e) {} };
  window.__hermesBehaviorLog = [];
  window.__hermesEnvAccessLog = [];
  ['click','dblclick','mousedown','mouseup','mousemove','touchstart','touchmove','touchend','keydown','keyup','input','change','submit','scroll','visibilitychange','focus','blur'].forEach(evt => {
    window.addEventListener(evt, (e) => {
      const t = e.target || {};
      log('event:'+evt, {x:e.clientX, y:e.clientY, key:e.key, pointerType:e.pointerType, tag:t.tagName, id:t.id, cls:t.className, name:t.name, href:t.href, text:(t.innerText||t.value||'').slice(0,120)});
    }, true);
  });
  const ofetch = window.fetch;
  if (ofetch) window.fetch = function(...args){ log('api:fetch', {args: args.map(a => String(a).slice(0,300))}); return ofetch.apply(this,args).then(r => { log('api:fetch:response', {url:r.url,status:r.status,type:r.type}); return r; }); };
  const oxopen = XMLHttpRequest.prototype.open, oxsend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function(method, url, ...rest){ this.__hermesXhr = {method, url:String(url)}; log('api:xhr:open', this.__hermesXhr); return oxopen.call(this, method, url, ...rest); };
  XMLHttpRequest.prototype.send = function(body){ log('api:xhr:send', {...(this.__hermesXhr||{}), body: body == null ? null : String(body).slice(0,500)}); this.addEventListener('loadend',()=>log('api:xhr:done',{...(this.__hermesXhr||{}),status:this.status,responseURL:this.responseURL})); return oxsend.call(this, body); };
  const osb = navigator.sendBeacon && navigator.sendBeacon.bind(navigator);
  if (osb) navigator.sendBeacon = function(url, data){ log('api:sendBeacon', {url:String(url), data:data==null?null:String(data).slice(0,500)}); return osb(url, data); };
  const OWS = window.WebSocket;
  if (OWS) window.WebSocket = function(url, protocols){ log('api:websocket:new', {url:String(url), protocols}); const ws = protocols === undefined ? new OWS(url) : new OWS(url, protocols); ws.addEventListener('open',()=>log('api:websocket:open',{url:String(url)})); ws.addEventListener('message',(e)=>log('api:websocket:message',{url:String(url), data:String(e.data).slice(0,300)})); ws.addEventListener('close',(e)=>log('api:websocket:close',{url:String(url), code:e.code, reason:e.reason})); return ws; };
})();`;

async function main() {
  const version = await fetch(`http://127.0.0.1:${PORT}/json/version`).then(r => r.json());
  const cdp = new CDP(version.webSocketDebuggerUrl || `ws://127.0.0.1:${PORT}/devtools/browser`);
  await cdp.connect();
  const targets = await cdp.send('Target.getTargets');
  writeJson(path.join(OUT, 'targets_initial.json'), targets);
  const pageTargets = targets.targetInfos.filter(t => t.type === 'page');
  if (!pageTargets.length) throw new Error('No page targets found. Ensure the Android Chrome page is open and debuggable.');
  const target = pageTargets[0];
  const attach = await cdp.send('Target.attachToTarget', { targetId: target.targetId, flatten: true });
  const sid = attach.sessionId;

  const requests = new Map();
  const wsEvents = [];
  const scripts = new Map();
  const consoleEvents = [];
  const lifecycle = [];

  async function S(method, params = {}) { return await cdp.send(method, params, sid); }
  cdp.on(async (msg) => {
    if (msg.sessionId !== sid) return;
    const { method, params } = msg;
    try {
      if (method === 'Network.requestWillBeSent') {
        requests.set(params.requestId, { requestId: params.requestId, redirectChain: [], request: params.request, type: params.type, frameId: params.frameId, initiator: params.initiator, wallTime: params.wallTime, timestamp: params.timestamp });
      } else if (method === 'Network.responseReceived') {
        const r = requests.get(params.requestId) || { requestId: params.requestId };
        r.response = params.response; r.type = params.type; r.frameId = params.frameId; r.timestampResponse = params.timestamp; requests.set(params.requestId, r);
      } else if (method === 'Network.loadingFinished') {
        const r = requests.get(params.requestId) || { requestId: params.requestId };
        r.encodedDataLength = params.encodedDataLength; r.timestampFinished = params.timestamp;
        try {
          const body = await S('Network.getResponseBody', { requestId: params.requestId });
          r.body = body;
          const url = r.response?.url || r.request?.url || params.requestId;
          const ext = /javascript|ecmascript/i.test(r.response?.mimeType || '') || /\.m?js(\?|$)/i.test(url) ? '.js' : /json/i.test(r.response?.mimeType || '') ? '.json' : '.txt';
          writeText(path.join(RAW, `${safeName(params.requestId + '_' + url)}${ext}`), body.base64Encoded ? Buffer.from(body.body, 'base64').toString('utf8') : body.body);
        } catch (e) { r.bodyError = String(e.message || e); }
        requests.set(params.requestId, r);
      } else if (method === 'Network.loadingFailed') {
        const r = requests.get(params.requestId) || { requestId: params.requestId };
        r.failed = params; requests.set(params.requestId, r);
      } else if (method && method.startsWith('Network.webSocket')) {
        wsEvents.push({ method, params });
      } else if (method === 'Debugger.scriptParsed') {
        scripts.set(params.scriptId, params);
        try {
          const src = await S('Debugger.getScriptSource', { scriptId: params.scriptId });
          const name = safeName((params.url || `inline_${params.scriptId}`));
          writeText(path.join(JSRAW, `${name}_${params.scriptId}.js`), src.scriptSource || '');
        } catch (e) {}
      } else if (method === 'Runtime.consoleAPICalled' || method === 'Log.entryAdded' || method === 'Runtime.exceptionThrown') {
        consoleEvents.push({ method, params });
      } else if (method && method.startsWith('Page.')) {
        lifecycle.push({ method, params });
      }
    } catch (e) {}
  });

  await S('Network.enable', { maxTotalBufferSize: 100000000, maxResourceBufferSize: 50000000, maxPostDataSize: 5000000 });
  await S('Network.setCacheDisabled', { cacheDisabled: true });
  await S('Runtime.enable');
  await S('Page.enable');
  await S('Debugger.enable');
  await S('Log.enable');
  await S('Page.addScriptToEvaluateOnNewDocument', { source: instrumentation });

  // Snapshot before reload.
  const pre = await S('Runtime.evaluate', { expression: `({url: location.href, title: document.title, readyState: document.readyState, bodyText: document.body && document.body.innerText.slice(0,1000)})`, returnByValue: true }).catch(e => ({ error: String(e) }));
  writeJson(path.join(SNAP, 'pre_reload_page.json'), pre);

  await S('Page.reload', { ignoreCache: true });
  await sleep(WAIT_MS);

  const envExpr = `(() => {
    const props = ['userAgent','appVersion','platform','vendor','language','languages','hardwareConcurrency','deviceMemory','maxTouchPoints','webdriver','cookieEnabled','doNotTrack','pdfViewerEnabled','plugins','mimeTypes','connection','userAgentData'];
    const nav = {};
    for (const k of props) { try { const v = navigator[k]; nav[k] = k==='plugins'||k==='mimeTypes' ? Array.from(v||[]).map(x=>({name:x.name,type:x.type,description:x.description,filename:x.filename})) : v; } catch(e) { nav[k] = 'ERR:'+e.message; } }
    const canvas = (() => { try { const c=document.createElement('canvas'); c.width=240; c.height=60; const x=c.getContext('2d'); x.textBaseline='top'; x.font='16px Arial'; x.fillStyle='#f60'; x.fillRect(0,0,240,60); x.fillStyle='#069'; x.fillText('Hermes FP 123 中文', 2, 4); return c.toDataURL().slice(0,120); } catch(e) { return 'ERR:'+e.message; } })();
    const gl = (() => { try { const c=document.createElement('canvas'); const g=c.getContext('webgl') || c.getContext('experimental-webgl'); if(!g) return null; const ext=g.getExtension('WEBGL_debug_renderer_info'); return {vendor: ext ? g.getParameter(ext.UNMASKED_VENDOR_WEBGL) : g.getParameter(g.VENDOR), renderer: ext ? g.getParameter(ext.UNMASKED_RENDERER_WEBGL) : g.getParameter(g.RENDERER), version:g.getParameter(g.VERSION), shading:g.getParameter(g.SHADING_LANGUAGE_VERSION), exts:g.getSupportedExtensions()}; } catch(e) { return {error:e.message}; } })();
    return {
      href: location.href, origin: location.origin, title: document.title, referrer: document.referrer, readyState: document.readyState,
      navigator: nav,
      screen: {width:screen.width,height:screen.height,availWidth:screen.availWidth,availHeight:screen.availHeight,colorDepth:screen.colorDepth,pixelDepth:screen.pixelDepth,orientation: screen.orientation && {type:screen.orientation.type, angle:screen.orientation.angle}},
      window: {innerWidth,innerHeight,outerWidth,outerHeight,devicePixelRatio,orientation: window.orientation, historyLength: history.length, name: window.name},
      visualViewport: window.visualViewport && {width:visualViewport.width,height:visualViewport.height,scale:visualViewport.scale,offsetLeft:visualViewport.offsetLeft,offsetTop:visualViewport.offsetTop},
      timezone: Intl.DateTimeFormat().resolvedOptions(),
      storage: {localStorage: Object.fromEntries(Object.entries(localStorage)), sessionStorage: Object.fromEntries(Object.entries(sessionStorage))},
      cookies: document.cookie,
      performance: performance.getEntriesByType('navigation').map(e=>e.toJSON ? e.toJSON() : e),
      resources: performance.getEntriesByType('resource').map(e=>({name:e.name, initiatorType:e.initiatorType, duration:e.duration, transferSize:e.transferSize, encodedBodySize:e.encodedBodySize})),
      canvasSample: canvas, webgl: gl,
      behaviorLog: window.__hermesBehaviorLog || [], envAccessLog: window.__hermesEnvAccessLog || [],
      html: document.documentElement.outerHTML,
      text: document.body ? document.body.innerText : ''
    };
  })()`;
  const env = await S('Runtime.evaluate', { expression: envExpr, returnByValue: true, awaitPromise: true }).catch(e => ({ error: String(e) }));
  writeJson(path.join(OUT, 'browser_environment_runtime.json'), env.result?.value || env);
  if (env.result?.value?.html) writeText(path.join(OUT, 'page_final.html'), env.result.value.html);
  if (env.result?.value?.text) writeText(path.join(OUT, 'page_text.txt'), env.result.value.text);

  const dom = await S('DOM.getDocument', { depth: -1, pierce: true }).catch(e => ({ error: String(e) }));
  writeJson(path.join(OUT, 'dom_document.json'), dom);

  writeJson(path.join(OUT, 'browser_version.json'), version);
  writeJson(path.join(OUT, 'target_selected.json'), target);
  writeJson(path.join(OUT, 'network_requests_full.json'), Array.from(requests.values()));
  writeJson(path.join(OUT, 'websocket_events.json'), wsEvents);
  writeJson(path.join(OUT, 'scripts_parsed.json'), Array.from(scripts.values()));
  writeJson(path.join(OUT, 'console_events.json'), consoleEvents);
  writeJson(path.join(OUT, 'page_lifecycle_events.json'), lifecycle);

  const summary = {
    outDir: OUT,
    target,
    finalUrl: env.result?.value?.href,
    title: env.result?.value?.title,
    requestCount: requests.size,
    scriptCount: scripts.size,
    websocketEventCount: wsEvents.length,
    consoleEventCount: consoleEvents.length,
    jsFiles: fs.readdirSync(JSRAW).length,
    rawFiles: fs.readdirSync(RAW).length,
  };
  writeJson(path.join(OUT, 'summary.json'), summary);
  console.log(JSON.stringify(summary, null, 2));
  cdp.close();
}

main().catch(e => { console.error(e.stack || e); process.exit(1); });
