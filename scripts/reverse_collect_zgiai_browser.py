#!/usr/bin/env python3
# ruff: noqa: E402
"""KunKun browser-mode reverse collection for a landing page.

Collects network traffic, JS/resources, runtime browser environment, environment-access
logs, behavior/event registration logs, captcha/landing screenshots, and a markdown report.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import re
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from playwright.async_api import Page, Response, async_playwright  # noqa: E402

from config.configs import DEVICE_CONFIG_DATA_FILE  # noqa: E402
from libs import Ruln, browser_paths, device_config, trace_artifacts  # noqa: E402
from libs.captcha_solver import (
    async_solve_if_present,
    load_config as load_captcha_config,
)  # noqa: E402
from libs.KunScan import normalize_target_url  # noqa: E402
from libs.logtools import BASE_PATH, RUNNING_PATH, logger  # noqa: E402

TARGET_URL = normalize_target_url(
    "https://a.zgiai.cn/content/common/v2/main.html?ck=OG5DLWl4Lnk0LTRtejAuMXd4LzJ1LVhha3JmUVBlb1BSNHpaVzVEVUZMTw%3D%3D"
)
TS = datetime.now().strftime("%Y%m%dT%H%M%S")
OUT_DIR = ROOT / "reports" / f"zgiai_browser_reverse_{TS}"
RAW_DIR = OUT_DIR / "raw"
JS_RAW_DIR = OUT_DIR / "js_raw"
JS_PRETTY_DIR = OUT_DIR / "js_pretty"
JS_ANNOTATED_DIR = OUT_DIR / "js_annotated"
SCREEN_DIR = OUT_DIR / "screenshots"
for directory in (
    OUT_DIR,
    RAW_DIR,
    JS_RAW_DIR,
    JS_PRETTY_DIR,
    JS_ANNOTATED_DIR,
    SCREEN_DIR,
):
    directory.mkdir(parents=True, exist_ok=True)

SENSITIVE_QUERY_KEYS = {
    "ck",
    "token",
    "t",
    "key",
    "sid",
    "session",
    "auth",
    "code",
    "password",
    "passwd",
}
SENSITIVE_HEADERS = {
    "cookie",
    "authorization",
    "proxy-authorization",
    "x-token",
    "token",
    "set-cookie",
}

BROWSER_FALLBACK_DEVICE = {
    "userAgent": "Mozilla/5.0 (Linux; Android 13; V2148A) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/138.0.7204.180 Mobile Safari/537.36",
    "platform": "Linux aarch64",
    "width": 393,
    "height": 873,
    "pixelRatio": 3.0,
    "colorDepth": 24,
    "vendor": "Qualcomm",
    "renderer": "Adreno (TM) 730",
    "angleRenderer": "WebKit WebGL",
    "webkitVendor": "WebKit",
    "webglVersion": "WebGL 1.0 (OpenGL ES 2.0 Chromium)",
    "glslVersion": "WebGL GLSL ES 1.0 (OpenGL ES GLSL ES 1.0 Chromium)",
    "maxTextureSize": 8192,
    "scanMode": "browser",
}

INSTRUMENTATION_JS = r"""
(() => {
  const safeClone = (v) => { try { return JSON.parse(JSON.stringify(v)); } catch (e) { try { return String(v); } catch (_) { return '[unserializable]'; } } };
  const cut = (v, n = 600) => { try { const s = typeof v === 'string' ? v : JSON.stringify(v); return String(s).slice(0, n); } catch(e) { return String(v).slice(0, n); } };
  const logs = [];
  const envLogs = [];
  const listenerLogs = [];
  const log = (type, data) => { try { logs.push({ts: Date.now(), type, data: safeClone(data)}); } catch(e) {} };
  const elog = (type, data) => { try { envLogs.push({ts: Date.now(), type, data: safeClone(data)}); } catch(e) {} };
  Object.defineProperty(window, '__kunkunReverseLogs', {value: logs, configurable: true});
  Object.defineProperty(window, '__kunkunReverseEnvAccess', {value: envLogs, configurable: true});
  Object.defineProperty(window, '__kunkunReverseListenerLog', {value: listenerLogs, configurable: true});

  function wrapGetter(proto, prop, label) {
    try {
      const desc = Object.getOwnPropertyDescriptor(proto, prop);
      if (!desc || typeof desc.get !== 'function') return;
      Object.defineProperty(proto, prop, { configurable: true, enumerable: desc.enumerable, get: function() { const value = desc.get.call(this); elog(label || prop, {value: cut(value, 300)}); return value; } });
    } catch (e) {}
  }
  const navProps = ['userAgent','appVersion','platform','vendor','language','languages','hardwareConcurrency','deviceMemory','maxTouchPoints','webdriver','cookieEnabled','doNotTrack','pdfViewerEnabled','plugins','mimeTypes','connection','userAgentData','getBattery','geolocation','mediaDevices','permissions'];
  navProps.forEach((p) => wrapGetter(Navigator.prototype, p, 'navigator.' + p));
  ['width','height','availWidth','availHeight','colorDepth','pixelDepth','orientation'].forEach((p) => { try { wrapGetter(Screen.prototype, p, 'screen.' + p); } catch(e) {} });
  ['innerWidth','innerHeight','outerWidth','outerHeight','devicePixelRatio','orientation','localStorage','sessionStorage','indexedDB','visualViewport','performance','crypto'].forEach((p) => { try { wrapGetter(Window.prototype, p, 'window.' + p); } catch(e) {} });
  ['hidden','visibilityState','cookie','referrer'].forEach((p) => { try { wrapGetter(Document.prototype, p, 'document.' + p); } catch(e) {} });

  const rawAdd = EventTarget.prototype.addEventListener;
  EventTarget.prototype.addEventListener = function(type, listener, options) {
    try { listenerLogs.push({ts: Date.now(), type: String(type), target: this && (this.constructor && this.constructor.name), options: cut(options, 120), stack: (new Error()).stack.split('\n').slice(1,5).join('\n')}); } catch(e) {}
    return rawAdd.apply(this, arguments);
  };
  ['click','dblclick','mousedown','mouseup','mousemove','pointerdown','pointermove','pointerup','touchstart','touchmove','touchend','keydown','keyup','input','change','submit','scroll','visibilitychange','focus','blur','deviceorientation','devicemotion'].forEach(evt => {
    rawAdd.call(window, evt, (e) => {
      const t = e.target || {};
      log('event:' + evt, {x:e.clientX, y:e.clientY, key:e.key, pointerType:e.pointerType, touches:e.touches && e.touches.length, tag:t.tagName, id:t.id, cls:cut(t.className,120), name:t.name, href:t.href, text:cut(t.innerText||t.value||'',160)});
    }, true);
  });

  const ofetch = window.fetch;
  if (ofetch) window.fetch = function(...args){ log('api:fetch', {args: args.map(a => cut(a, 500))}); return ofetch.apply(this,args).then(r => { log('api:fetch:response', {url:r.url,status:r.status,type:r.type}); return r; }); };
  try { Object.defineProperty(window.fetch, 'toString', {value: () => 'function fetch() { [native code] }'}); } catch(e) {}
  const oxopen = XMLHttpRequest.prototype.open, oxsend = XMLHttpRequest.prototype.send;
  XMLHttpRequest.prototype.open = function(method, url, ...rest){ this.__kkXhr = {method, url:String(url)}; log('api:xhr:open', this.__kkXhr); return oxopen.call(this, method, url, ...rest); };
  XMLHttpRequest.prototype.send = function(body){ log('api:xhr:send', {...(this.__kkXhr||{}), body: body == null ? null : cut(body,500)}); this.addEventListener('loadend',()=>log('api:xhr:done',{...(this.__kkXhr||{}),status:this.status,responseURL:this.responseURL,responseText:cut(this.responseText,500)})); return oxsend.call(this, body); };
  const osb = navigator.sendBeacon && navigator.sendBeacon.bind(navigator);
  if (osb) navigator.sendBeacon = function(url, data){ log('api:sendBeacon', {url:String(url), data:data==null?null:cut(data,500)}); return osb(url, data); };
  const OWS = window.WebSocket;
  if (OWS) { window.WebSocket = function(url, protocols){ log('api:websocket:new', {url:String(url), protocols}); const ws = protocols === undefined ? new OWS(url) : new OWS(url, protocols); ws.addEventListener('open',()=>log('api:websocket:open',{url:String(url)})); ws.addEventListener('message',(e)=>log('api:websocket:message',{url:String(url), data:cut(e.data,500)})); ws.addEventListener('close',(e)=>log('api:websocket:close',{url:String(url), code:e.code, reason:e.reason})); return ws; }; window.WebSocket.prototype = OWS.prototype; }

  function wrapMethod(proto, name, label) { try { const raw = proto && proto[name]; if (typeof raw !== 'function') return; proto[name] = function(...args) { elog(label || name, {args: args.map(a => cut(a, 200))}); return raw.apply(this, args); }; } catch(e) {} }
  wrapMethod(HTMLCanvasElement.prototype, 'toDataURL', 'canvas.toDataURL');
  wrapMethod(HTMLCanvasElement.prototype, 'toBlob', 'canvas.toBlob');
  if (window.CanvasRenderingContext2D) wrapMethod(CanvasRenderingContext2D.prototype, 'getImageData', 'canvas2d.getImageData');
  if (window.WebGLRenderingContext) {
    ['getParameter','getExtension','getSupportedExtensions','readPixels','getContextAttributes'].forEach(m => wrapMethod(WebGLRenderingContext.prototype, m, 'webgl.' + m));
  }
  if (window.AudioBuffer) { wrapMethod(AudioBuffer.prototype, 'getChannelData', 'audio.getChannelData'); wrapMethod(AudioBuffer.prototype, 'copyFromChannel', 'audio.copyFromChannel'); }
  if (window.AnalyserNode) wrapMethod(AnalyserNode.prototype, 'getFloatFrequencyData', 'audio.getFloatFrequencyData');
})();
"""

KEY_PATTERNS = {
    "environment_navigator": [
        r"navigator\.",
        r"userAgent",
        r"platform",
        r"language",
        r"languages",
        r"hardwareConcurrency",
        r"deviceMemory",
        r"maxTouchPoints",
        r"webdriver",
        r"plugins",
        r"mimeTypes",
        r"connection",
        r"userAgentData",
    ],
    "environment_window_screen": [
        r"screen\.",
        r"innerWidth",
        r"innerHeight",
        r"outerWidth",
        r"outerHeight",
        r"devicePixelRatio",
        r"orientation",
        r"visualViewport",
    ],
    "storage_cookie": [
        r"localStorage",
        r"sessionStorage",
        r"indexedDB",
        r"document\.cookie",
        r"cookie",
    ],
    "canvas_webgl_audio_fp": [
        r"toDataURL",
        r"getImageData",
        r"toBlob",
        r"webgl",
        r"getParameter",
        r"WEBGL_debug_renderer_info",
        r"readPixels",
        r"AudioContext",
        r"getChannelData",
    ],
    "behavior_collection": [
        r"addEventListener",
        r"mousemove",
        r"mousedown",
        r"mouseup",
        r"click",
        r"touchstart",
        r"touchmove",
        r"touchend",
        r"keydown",
        r"keyup",
        r"scroll",
        r"visibilitychange",
        r"deviceorientation",
        r"devicemotion",
    ],
    "network_reporting": [
        r"fetch\(",
        r"XMLHttpRequest",
        r"sendBeacon",
        r"WebSocket",
        r"axios",
        r"/api/",
        r"report",
        r"collect",
        r"track",
        r"behavior",
    ],
    "captcha_gate": [
        r"captcha",
        r"verify",
        r"check",
        r"slider",
        r"code",
        r"risk",
        r"token",
    ],
}


def redact_url(url: str) -> str:
    try:
        parts = urlsplit(str(url))
        query = []
        for key, value in parse_qsl(parts.query, keep_blank_values=True):
            query.append(
                (key, "[REDACTED]" if key.lower() in SENSITIVE_QUERY_KEYS else value)
            )
        return urlunsplit(
            (
                parts.scheme,
                parts.netloc,
                parts.path,
                urlencode(query, doseq=True),
                parts.fragment,
            )
        )
    except Exception:
        return re.sub(
            r"([?&](?:ck|token|key|sid|auth|code)=)[^&#]+",
            r"\1[REDACTED]",
            str(url),
            flags=re.I,
        )


def redact_value(value: Any) -> Any:
    if value is None or isinstance(value, (int, float, bool)):
        return value
    if isinstance(value, str):
        text = value
        if re.match(r"^https?://\S+$", text):
            text = redact_url(text)
        else:
            text = re.sub(
                r"(https?://[^\s`'\"<>]*[?&](?:ck|token|key|sid|auth|code)=)[^\s`'\"<>]+",
                r"\1[REDACTED]",
                text,
                flags=re.I,
            )
        text = re.sub(
            r"(authorization\s*[:=]\s*)(bearer\s+)?[^\s&\"'<>]{8,}",
            r"\1\2[REDACTED]",
            text,
            flags=re.I,
        )
        text = re.sub(
            r"((?:cookie|token|password|passwd|secret|session|sid|ck)\s*[=:]\s*)[^&\s`\"'<>]{6,}",
            r"\1[REDACTED]",
            text,
            flags=re.I,
        )
        return text
    if isinstance(value, list):
        return [redact_value(v) for v in value]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            key_text = str(key).lower()
            sensitive_key = key_text in SENSITIVE_HEADERS or bool(
                re.search(
                    r"(^|[_\-])(token|password|passwd|secret|cookie|authorization|session|sid|ck)([_\-]|$)",
                    key_text,
                )
            )
            if sensitive_key:
                out[key] = "[REDACTED]"
            else:
                out[key] = redact_value(item)
        return out
    return str(value)


def write_json(path: Path, data: Any, *, redact: bool = True) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = redact_value(data) if redact else data
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")


def write_text(path: Path, text: str, *, redact: bool = False) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = redact_value(text) if redact else text
    path.write_text(str(payload), encoding="utf-8", errors="ignore")


def safe_name(url: str, suffix: str = "") -> str:
    h = hashlib.sha256(url.encode()).hexdigest()[:12]
    parsed = urlsplit(url)
    host = re.sub(r"[^a-zA-Z0-9._-]+", "_", parsed.netloc or "inline")[:70]
    pth = re.sub(r"[^a-zA-Z0-9._-]+", "_", parsed.path.strip("/") or "root")[:90]
    return f"{host}_{pth}_{h}{suffix}"


def redacted_headers(headers: dict[str, str]) -> dict[str, str]:
    return {
        key: ("[REDACTED]" if key.lower() in SENSITIVE_HEADERS else value)
        for key, value in headers.items()
    }


def pick_browser_device() -> dict[str, Any]:
    config_file = device_config.resolve_device_config_file(
        RUNNING_PATH, BASE_PATH, DEVICE_CONFIG_DATA_FILE
    )
    try:
        pool = device_config.load_device_pool("browser", config_file)
        devices = [*pool.get("android", []), *pool.get("iphone", [])]
        for item in devices:
            ua = str(item.get("userAgent") or "")
            if (
                ua
                and "MicroMessenger" not in ua
                and "QQ/" not in ua
                and "MQQBrowser" not in ua
            ):
                return item
    except Exception as exc:
        logger.warning("读取浏览器模式设备失败，使用 fallback device: {}", exc)
    return dict(BROWSER_FALLBACK_DEVICE)


def extract_inline_scripts(
    html: str, source_name: str, js_index: list[dict[str, Any]]
) -> None:
    for idx, match in enumerate(
        re.finditer(r"<script\b[^>]*>([\s\S]*?)</script>", html, re.I)
    ):
        code = match.group(1).strip()
        if not code:
            continue
        name = f"inline_{source_name}_{idx}_{hashlib.sha256(code.encode()).hexdigest()[:10]}.js"
        rel = JS_RAW_DIR / name
        write_text(rel, code)
        js_index.append(
            {
                "url": f"inline:{source_name}:{idx}",
                "raw_file": str(rel.relative_to(OUT_DIR)),
                "sha256": hashlib.sha256(code.encode()).hexdigest(),
                "bytes": len(code.encode()),
            }
        )


def maybe_prettify_js() -> None:
    prettier_candidates = [
        ROOT / "node_modules" / ".bin" / "prettier",
        ROOT.parent / "node_modules" / ".bin" / "prettier",
    ]
    prettier = next((str(p) for p in prettier_candidates if p.exists()), "npx")
    for src in sorted(JS_RAW_DIR.glob("*.js")):
        out = JS_PRETTY_DIR / (src.stem + ".pretty.js")
        try:
            if prettier == "npx":
                cmd = ["npx", "prettier", "--parser", "babel", str(src)]
            else:
                cmd = [prettier, "--parser", "babel", str(src)]
            result = subprocess.run(
                cmd, cwd=ROOT, text=True, capture_output=True, timeout=30, check=False
            )
            if result.returncode == 0 and result.stdout.strip():
                write_text(out, result.stdout)
            else:
                write_text(out, src.read_text(encoding="utf-8", errors="ignore"))
        except Exception:
            write_text(out, src.read_text(encoding="utf-8", errors="ignore"))


def annotate_js() -> list[dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    for src in sorted(JS_PRETTY_DIR.glob("*.js")):
        text = src.read_text(encoding="utf-8", errors="ignore")
        lines = text.splitlines()
        markers_by_line: dict[int, list[str]] = {}
        file_findings: list[dict[str, Any]] = []
        for category, patterns in KEY_PATTERNS.items():
            for pattern in patterns:
                regex = re.compile(pattern, re.I)
                for line_no, line in enumerate(lines, start=1):
                    if regex.search(line):
                        markers_by_line.setdefault(line_no, []).append(
                            f"KEY:{category}:{pattern}"
                        )
                        ctx = "\n".join(
                            lines[max(0, line_no - 4) : min(len(lines), line_no + 3)]
                        )
                        file_findings.append(
                            {
                                "category": category,
                                "pattern": pattern,
                                "line": line_no,
                                "context": ctx[:1200],
                            }
                        )
                        break
        annotated_lines: list[str] = []
        for line_no, line in enumerate(lines, start=1):
            if line_no in markers_by_line:
                for marker in sorted(set(markers_by_line[line_no])):
                    annotated_lines.append(f"/* {marker} */")
            annotated_lines.append(line)
        out = JS_ANNOTATED_DIR / (src.stem.replace(".pretty", "") + ".annotated.js")
        write_text(out, "\n".join(annotated_lines))
        if file_findings:
            findings.append(
                {
                    "file": str(src.relative_to(OUT_DIR)),
                    "annotated_file": str(out.relative_to(OUT_DIR)),
                    "findings": file_findings[:300],
                    "finding_count": len(file_findings),
                }
            )
    return findings


async def collect_frame_state(page: Page) -> list[dict[str, Any]]:
    frames = []
    for idx, frame in enumerate(page.frames):
        state: dict[str, Any]
        try:
            state = await frame.evaluate(
                """async () => {
                const navKeys = ['userAgent','appVersion','platform','vendor','language','languages','hardwareConcurrency','deviceMemory','maxTouchPoints','webdriver','cookieEnabled','doNotTrack','pdfViewerEnabled','connection','userAgentData'];
                const nav = {};
                for (const key of navKeys) { try { const value = navigator[key]; nav[key] = key === 'connection' && value ? {type:value.type,effectiveType:value.effectiveType,downlink:value.downlink,rtt:value.rtt,saveData:value.saveData} : value; } catch(e) { nav[key] = 'ERR:' + e.message; } }
                const plugins = (() => { try { return Array.from(navigator.plugins || []).map(p => ({name:p.name, filename:p.filename, description:p.description})); } catch(e) { return 'ERR:' + e.message; } })();
                const mimeTypes = (() => { try { return Array.from(navigator.mimeTypes || []).map(m => ({type:m.type, suffixes:m.suffixes, description:m.description})); } catch(e) { return 'ERR:' + e.message; } })();
                const canvas = (() => { try { const c=document.createElement('canvas'); c.width=260; c.height=80; const x=c.getContext('2d'); x.textBaseline='top'; x.font='16px Arial'; x.fillStyle='#f60'; x.fillRect(0,0,260,80); x.fillStyle='#069'; x.fillText('KunKun FP 123 中文', 5, 8); return c.toDataURL().slice(0,180); } catch(e) { return 'ERR:' + e.message; } })();
                const webgl = (() => { try { const c=document.createElement('canvas'); const g=c.getContext('webgl') || c.getContext('experimental-webgl'); if (!g) return null; const ext=g.getExtension('WEBGL_debug_renderer_info'); return {vendor: ext ? g.getParameter(ext.UNMASKED_VENDOR_WEBGL) : g.getParameter(g.VENDOR), renderer: ext ? g.getParameter(ext.UNMASKED_RENDERER_WEBGL) : g.getParameter(g.RENDERER), version:g.getParameter(g.VERSION), shading:g.getParameter(g.SHADING_LANGUAGE_VERSION), maxTextureSize:g.getParameter(g.MAX_TEXTURE_SIZE), exts:g.getSupportedExtensions()}; } catch(e) { return {error:e.message}; } })();
                return {
                  href: location.href, origin: location.origin, title: document.title, readyState: document.readyState, referrer: document.referrer,
                  navigator: {...nav, plugins, mimeTypes},
                  screen: {width:screen.width,height:screen.height,availWidth:screen.availWidth,availHeight:screen.availHeight,colorDepth:screen.colorDepth,pixelDepth:screen.pixelDepth,orientation: screen.orientation && {type:screen.orientation.type, angle:screen.orientation.angle}},
                  window: {innerWidth,innerHeight,outerWidth,outerHeight,devicePixelRatio,orientation:window.orientation,historyLength:history.length,name:window.name,hasTouch:'ontouchstart' in window},
                  timezone: Intl.DateTimeFormat().resolvedOptions(),
                  storage: {localStorage:Object.fromEntries(Object.entries(localStorage||{})), sessionStorage:Object.fromEntries(Object.entries(sessionStorage||{}))},
                  cookies: document.cookie,
                  performanceNavigation: performance.getEntriesByType('navigation').map(e => e.toJSON ? e.toJSON() : e),
                  performanceResources: performance.getEntriesByType('resource').map(e => ({name:e.name, initiatorType:e.initiatorType, duration:e.duration, transferSize:e.transferSize, encodedBodySize:e.encodedBodySize})),
                  canvasSample: canvas, webgl,
                  reverseLogs: window.__kunkunReverseLogs || [], envAccessLog: window.__kunkunReverseEnvAccess || [], listenerLog: window.__kunkunReverseListenerLog || [],
                  bodyText: document.body ? document.body.innerText.slice(0,5000) : '',
                  html: document.documentElement.outerHTML
                };
                }"""
            )
        except Exception as exc:
            state = {"error": str(exc)}
        if isinstance(state, dict) and state.get("html"):
            html_file = RAW_DIR / f"frame_{idx}_{safe_name(frame.url, '.html')}"
            write_text(html_file, str(state["html"]))
            extract_inline_scripts(str(state["html"]), f"frame_{idx}", [])
            state["html_file"] = str(html_file.relative_to(OUT_DIR))
            state["html"] = f"[saved:{html_file.relative_to(OUT_DIR)}]"
        frames.append(
            {
                "index": idx,
                "url": redact_url(frame.url),
                "name": frame.name,
                "state": redact_value(state),
            }
        )
    return frames


async def main() -> None:
    device = pick_browser_device()
    fingerprint_seed = f"browser-reverse|{device.get('userAgent')}|{device.get('width')}x{device.get('height')}|{device.get('pixelRatio')}"
    fingerprint_profile = Ruln.build_fingerprint_profile(device, fingerprint_seed)
    requests: list[dict[str, Any]] = []
    responses: list[dict[str, Any]] = []
    failures: list[dict[str, Any]] = []
    console: list[dict[str, Any]] = []
    page_errors: list[str] = []
    websockets: list[dict[str, Any]] = []
    saved_bodies: list[dict[str, Any]] = []
    js_index: list[dict[str, Any]] = []
    captcha_results: list[dict[str, Any]] = []

    trace_root = OUT_DIR / "trace_artifacts"
    trace_root.mkdir(parents=True, exist_ok=True)

    async with async_playwright() as p:
        firefox_path = browser_paths.resolve_firefox_path(BASE_PATH)
        browser = await p.firefox.launch(
            **browser_paths.launch_kwargs(
                firefox_path,
                headless=True,
                args=["--disable-gpu", "--disable-software-rasterizer"],
                firefox_user_prefs={
                    **Ruln.firefox_fingerprint_prefs(device, fingerprint_profile)
                },
            )
        )
        context = await browser.new_context(
            user_agent=str(device["userAgent"]),
            device_scale_factor=float(device.get("pixelRatio") or 3),
            locale="zh-CN",
            extra_http_headers={
                "Accept-Language": "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7"
            },
            ignore_https_errors=True,
            has_touch=True,
            viewport={
                "width": int(device.get("width") or 393),
                "height": int(device.get("height") or 873),
            },
            is_mobile=False,
            record_har_path=str(OUT_DIR / "network.har"),
            record_har_content="attach",
        )
        await Ruln.wechatRulnAsync(
            context, device, str(BASE_PATH), fingerprint_seed=fingerprint_seed
        )
        await context.add_init_script(INSTRUMENTATION_JS)
        page = await context.new_page()
        trace_artifacts.set_page_trace_dir(page, OUT_DIR / "trace_artifacts")

        page.on(
            "console",
            lambda msg: console.append(
                {
                    "ts": time.time(),
                    "type": msg.type,
                    "text": msg.text,
                    "location": msg.location,
                }
            ),
        )
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))
        page.on(
            "request",
            lambda req: requests.append(
                {
                    "ts": time.time(),
                    "method": req.method,
                    "url": req.url,
                    "resource_type": req.resource_type,
                    "headers": redacted_headers(req.headers),
                    "post_data": redact_value(req.post_data or ""),
                }
            ),
        )
        page.on(
            "requestfailed",
            lambda req: failures.append(
                {
                    "ts": time.time(),
                    "method": req.method,
                    "url": req.url,
                    "resource_type": req.resource_type,
                    "failure": req.failure,
                }
            ),
        )
        page.on(
            "websocket",
            lambda ws: websockets.append({"ts": time.time(), "url": ws.url}),
        )

        async def on_response(resp: Response) -> None:
            entry: dict[str, Any] = {
                "ts": time.time(),
                "status": resp.status,
                "url": resp.url,
                "headers": redacted_headers(resp.headers),
                "request_method": resp.request.method,
                "resource_type": resp.request.resource_type,
            }
            responses.append(entry)
            ctype = resp.headers.get("content-type", "")
            should_save = any(
                x in ctype.lower()
                for x in ["javascript", "json", "text", "html", "xml"]
            ) or any(
                x in resp.url.lower()
                for x in [".js", "/api/", "main.html", "config", "captcha", "verify"]
            )
            if not should_save:
                return
            try:
                body = await resp.text()
            except Exception as exc:
                entry["body_error"] = str(exc)
                return
            suffix = (
                ".json"
                if "json" in ctype.lower()
                else ".js"
                if "javascript" in ctype.lower()
                or re.search(r"\.m?js(?:\?|$)", resp.url, re.I)
                else ".html"
                if "html" in ctype.lower()
                else ".txt"
            )
            body_file = RAW_DIR / safe_name(resp.url, suffix)
            write_text(body_file, body)
            entry["body_file"] = str(body_file.relative_to(OUT_DIR))
            entry["body_sha256"] = hashlib.sha256(
                body.encode(errors="ignore")
            ).hexdigest()
            entry["body_sample"] = redact_value(body[:800])
            saved_bodies.append(
                {
                    "url": resp.url,
                    "file": str(body_file.relative_to(OUT_DIR)),
                    "sha256": entry["body_sha256"],
                    "content_type": ctype,
                    "bytes": len(body.encode()),
                }
            )
            if suffix == ".js":
                js_file = JS_RAW_DIR / (body_file.stem + ".js")
                write_text(js_file, body)
                js_index.append(
                    {
                        "url": resp.url,
                        "raw_file": str(js_file.relative_to(OUT_DIR)),
                        "sha256": entry["body_sha256"],
                        "bytes": len(body.encode()),
                    }
                )
            elif suffix == ".html":
                extract_inline_scripts(body, body_file.stem, js_index)

        page.on("response", lambda resp: asyncio.create_task(on_response(resp)))

        start = time.time()
        await page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=60000)
        try:
            await page.wait_for_load_state("load", timeout=15000)
        except Exception:
            pass
        await page.wait_for_timeout(3000)
        await page.screenshot(
            path=str(SCREEN_DIR / "01_after_initial_load.png"),
            full_page=False,
            scale="css",
        )

        captcha_config = load_captcha_config({"captchaEnabled": True})
        for attempt in range(1, 7):
            result = await async_solve_if_present(page, captcha_config)
            captcha_results.append(
                {
                    "attempt": attempt,
                    "attempted": result.attempted,
                    "solved": result.solved,
                    "captcha_type": result.captcha_type,
                    "error": result.error,
                }
            )
            await page.wait_for_timeout(3000)
            await page.screenshot(
                path=str(SCREEN_DIR / f"captcha_round_{attempt}.png"),
                full_page=False,
                scale="css",
            )
            if not result.attempted or result.solved:
                break
        await page.wait_for_timeout(8000)
        try:
            await page.wait_for_load_state("load", timeout=5000)
        except Exception:
            pass
        await page.screenshot(
            path=str(SCREEN_DIR / "final_landing.png"), full_page=True
        )
        page_text = (
            await page.locator("body").inner_text(timeout=3000).catch(lambda _: "")
            if False
            else ""
        )
        try:
            page_text = await page.locator("body").inner_text(timeout=3000)
        except Exception:
            page_text = ""
        final_html = await page.content()
        write_text(OUT_DIR / "page_final.html", final_html)
        write_text(OUT_DIR / "page_text.txt", page_text, redact=True)
        extract_inline_scripts(final_html, "page_final", js_index)
        frames = await collect_frame_state(page)
        elapsed = time.time() - start
        await context.close()
        await browser.close()

    # Let response save tasks finish.
    await asyncio.sleep(1)

    write_json(
        OUT_DIR / "device_browser_mode.json",
        {
            "mode": "browser",
            "device": device,
            "fingerprint_seed_sha256": hashlib.sha256(
                fingerprint_seed.encode()
            ).hexdigest(),
            "fingerprint_profile": fingerprint_profile,
        },
    )
    write_json(OUT_DIR / "network_requests.json", requests)
    write_json(OUT_DIR / "network_responses.json", responses)
    write_json(OUT_DIR / "network_failures.json", failures)
    write_json(OUT_DIR / "websocket_events.json", websockets)
    write_json(OUT_DIR / "console_events.json", console)
    write_json(OUT_DIR / "page_errors.json", page_errors)
    write_json(OUT_DIR / "saved_bodies.json", saved_bodies)
    write_json(OUT_DIR / "js_index.json", js_index)
    write_json(OUT_DIR / "runtime_frames_environment.json", frames)
    write_json(OUT_DIR / "captcha_results.json", captcha_results)

    maybe_prettify_js()
    key_findings = annotate_js()
    write_json(OUT_DIR / "key_functions.json", key_findings)

    summary = {
        "out_dir": str(OUT_DIR),
        "target_url": redact_url(TARGET_URL),
        "final_url": frames[0]["state"].get("href")
        if frames and isinstance(frames[0].get("state"), dict)
        else "",
        "elapsed_seconds": round(elapsed, 2),
        "request_count": len(requests),
        "response_count": len(responses),
        "failure_count": len(failures),
        "websocket_count": len(websockets),
        "saved_body_count": len(saved_bodies),
        "js_raw_count": len(list(JS_RAW_DIR.glob("*.js"))),
        "js_pretty_count": len(list(JS_PRETTY_DIR.glob("*.js"))),
        "js_annotated_count": len(list(JS_ANNOTATED_DIR.glob("*.js"))),
        "key_function_files": len(key_findings),
        "captcha_results": captcha_results,
        "screenshots": [
            str(p.relative_to(OUT_DIR)) for p in sorted(SCREEN_DIR.glob("*.png"))
        ],
    }
    write_json(OUT_DIR / "summary.json", summary)
    generate_report(
        summary,
        frames,
        key_findings,
        saved_bodies,
        requests,
        responses,
        failures,
        websockets,
        captcha_results,
    )
    print(json.dumps(summary, ensure_ascii=False, indent=2))


def summarize_env(frames: list[dict[str, Any]]) -> list[str]:
    lines: list[str] = []
    for frame in frames:
        state = frame.get("state") if isinstance(frame.get("state"), dict) else {}
        nav = state.get("navigator", {}) if isinstance(state, dict) else {}
        win = state.get("window", {}) if isinstance(state, dict) else {}
        screen = state.get("screen", {}) if isinstance(state, dict) else {}
        lines.append(
            f"- Frame {frame.get('index')} URL: {redact_url(frame.get('url', ''))}"
        )
        lines.append(
            f"  - title={state.get('title')} readyState={state.get('readyState')}"
        )
        lines.append(f"  - navigator.userAgent={redact_value(nav.get('userAgent'))}")
        lines.append(
            f"  - platform={nav.get('platform')} language={nav.get('language')} languages={nav.get('languages')}"
        )
        lines.append(
            f"  - hardwareConcurrency={nav.get('hardwareConcurrency')} deviceMemory={nav.get('deviceMemory')} maxTouchPoints={nav.get('maxTouchPoints')} webdriver={nav.get('webdriver')}"
        )
        lines.append(f"  - screen={screen}")
        lines.append(f"  - window={win}")
        lines.append(f"  - timezone={state.get('timezone')}")
        storage_value = state.get("storage")
        storage = storage_value if isinstance(storage_value, dict) else {}
        local_storage = storage.get("localStorage", {})
        session_storage = storage.get("sessionStorage", {})
        local_keys = (
            list(local_storage.keys()) if isinstance(local_storage, dict) else []
        )
        session_keys = (
            list(session_storage.keys()) if isinstance(session_storage, dict) else []
        )
        lines.append(
            f"  - storage keys: localStorage={local_keys}, sessionStorage={session_keys}"
        )
        lines.append(
            f"  - envAccessLog count={len(state.get('envAccessLog') or [])}, listenerLog count={len(state.get('listenerLog') or [])}, behavior/reverseLogs count={len(state.get('reverseLogs') or [])}"
        )
    return lines


def generate_report(
    summary: dict[str, Any],
    frames: list[dict[str, Any]],
    key_findings: list[dict[str, Any]],
    saved_bodies: list[dict[str, Any]],
    requests: list[dict[str, Any]],
    responses: list[dict[str, Any]],
    failures: list[dict[str, Any]],
    websockets: list[dict[str, Any]],
    captcha_results: list[dict[str, Any]],
) -> None:
    env_access_counts: dict[str, int] = {}
    listener_counts: dict[str, int] = {}
    behavior_counts: dict[str, int] = {}
    for frame in frames:
        state = frame.get("state") if isinstance(frame.get("state"), dict) else {}
        for item in state.get("envAccessLog") or []:
            key = item.get("type", "unknown")
            env_access_counts[key] = env_access_counts.get(key, 0) + 1
        for item in state.get("listenerLog") or []:
            key = item.get("type", "unknown")
            listener_counts[key] = listener_counts.get(key, 0) + 1
        for item in state.get("reverseLogs") or []:
            key = item.get("type", "unknown")
            behavior_counts[key] = behavior_counts.get(key, 0) + 1

    top_env = sorted(env_access_counts.items(), key=lambda kv: kv[1], reverse=True)[:80]
    top_listener = sorted(listener_counts.items(), key=lambda kv: kv[1], reverse=True)[
        :80
    ]
    top_behavior = sorted(behavior_counts.items(), key=lambda kv: kv[1], reverse=True)[
        :80
    ]

    lines = [
        "# KunKun 浏览器模式逆向采集报告",
        "",
        f"- 采集目录: `{OUT_DIR}`",
        f"- 目标地址: `{summary['target_url']}`",
        f"- 最终地址: `{redact_url(str(summary.get('final_url', '')))}`",
        f"- 耗时: {summary['elapsed_seconds']} 秒",
        f"- 网络请求数: {summary['request_count']}",
        f"- 网络响应数: {summary['response_count']}",
        f"- 失败请求数: {summary['failure_count']}",
        f"- WebSocket 事件数: {summary['websocket_count']}",
        f"- 已保存响应体: {summary['saved_body_count']}",
        f"- JS raw/pretty/annotated: {summary['js_raw_count']} / {summary['js_pretty_count']} / {summary['js_annotated_count']}",
        "",
        "## 自动验证码处理结果",
        "",
    ]
    for item in captcha_results:
        lines.append(
            f"- round={item.get('attempt')} attempted={item.get('attempted')} solved={item.get('solved')} type={item.get('captcha_type')} error={item.get('error')}"
        )
    lines += ["", "## 保存的核心文件", ""]
    for name in [
        "network_requests.json",
        "network_responses.json",
        "network.har",
        "runtime_frames_environment.json",
        "key_functions.json",
        "js_index.json",
        "saved_bodies.json",
        "device_browser_mode.json",
        "page_final.html",
        "page_text.txt",
    ]:
        p = OUT_DIR / name
        lines.append(
            f"- `{name}` exists={p.exists()} size={p.stat().st_size if p.exists() else 0}"
        )
    lines += ["", "## 浏览器环境与被读取信息", ""]
    lines.extend(summarize_env(frames))
    lines += ["", "### 页面实际读取过的环境字段 Top", ""]
    lines.extend(
        [f"- {k}: {v}" for k, v in top_env]
        or ["- 未捕获到 getter 读取日志；仍已保存静态 runtime 环境快照。"]
    )
    lines += ["", "### 页面注册的行为监听器 Top", ""]
    lines.extend(
        [f"- {k}: {v}" for k, v in top_listener]
        or ["- 未捕获到 addEventListener 注册日志。"]
    )
    lines += ["", "### 页面运行期间捕获的行为/上报 API 调用 Top", ""]
    lines.extend(
        [f"- {k}: {v}" for k, v in top_behavior]
        or ["- 未捕获到行为事件或 API wrapper 日志。"]
    )
    lines += ["", "## 关键 JS 函数/片段标记", ""]
    for file_item in key_findings:
        lines.append(
            f"- `{file_item['file']}` -> `{file_item['annotated_file']}` findings={file_item['finding_count']}"
        )
        cats: dict[str, int] = {}
        for f in file_item.get("findings", []):
            cats[f["category"]] = cats.get(f["category"], 0) + 1
        for cat, count in sorted(cats.items()):
            lines.append(f"  - {cat}: {count}")
        for f in file_item.get("findings", [])[:12]:
            lines.append(
                f"  - line {f['line']} [{f['category']}] pattern `{f['pattern']}`"
            )
    lines += ["", "## 网络请求概览", ""]
    for req in requests[:250]:
        lines.append(
            f"- {req.get('method')} {redact_url(req.get('url', ''))} type={req.get('resource_type')}"
        )
    if len(requests) > 250:
        lines.append(f"- ... 其余 {len(requests) - 250} 条见 network_requests.json")
    lines += ["", "## 已保存响应体/JS", ""]
    for item in saved_bodies[:250]:
        lines.append(
            f"- `{item.get('file')}` bytes={item.get('bytes')} type={item.get('content_type')} url={redact_url(item.get('url', ''))}"
        )
    if len(saved_bodies) > 250:
        lines.append(f"- ... 其余 {len(saved_bodies) - 250} 条见 saved_bodies.json")
    lines += ["", "## 失败请求与 WebSocket", ""]
    for item in failures[:80]:
        lines.append(
            f"- FAILED {item.get('method')} {redact_url(item.get('url', ''))} failure={item.get('failure')}"
        )
    for item in websockets[:80]:
        lines.append(f"- WS {redact_url(item.get('url', ''))}")
    lines += [
        "",
        "## 说明",
        "",
        "- 对话和 Markdown 报告中已对 ck/token/cookie/authorization 等敏感值做脱敏。",
        "- 原始响应体、pretty JS、annotated JS 均保存在本目录，关键环境/行为相关行前有 `/* KEY:... */` 标记。",
        "- `runtime_frames_environment.json` 保存了每个 frame 的 navigator/screen/window/storage/canvas/webgl/performance 以及运行期读取环境字段、事件监听和 API 调用日志。",
    ]
    write_text(OUT_DIR / "reverse_engineering_report.md", "\n".join(lines), redact=True)


if __name__ == "__main__":
    asyncio.run(main())
