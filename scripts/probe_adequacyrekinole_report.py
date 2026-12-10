#!/usr/bin/env python3
"""Capture and reverse adequacyrekinole.garden wrapper/chat traffic evidence."""
from __future__ import annotations

import asyncio
import hashlib
import json
import re
import time
import sys
from datetime import datetime
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from playwright.async_api import async_playwright, Response

from libs import browser_paths
from libs.logtools import BASE_PATH

TARGET_URL = "https://adequacyrekinole.garden/?d=2pzp0_r0vwik_ju/ZpZH2DrQE"
WECHAT_UA = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) "
    "AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 "
    "MicroMessenger/8.0.73(0x1800492f) NetType/WIFI Language/zh_CN"
)
OUT_DIR = Path("docs/reverse/adequacyrekinole_20260609")
ALPHABET = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"

INIT_JS = r"""
(() => {
  const defineValue = (obj, prop, value) => {
    try { Object.defineProperty(obj, prop, { configurable: true, enumerable: true, get: () => value }); } catch (e) {}
  };
  defineValue(Navigator.prototype, 'webdriver', undefined);
  defineValue(navigator, 'webdriver', undefined);
  defineValue(Navigator.prototype, 'maxTouchPoints', 5);
  defineValue(navigator, 'maxTouchPoints', 5);
  defineValue(Navigator.prototype, 'userAgent', 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.73(0x1800492f) NetType/WIFI Language/zh_CN');
  defineValue(navigator, 'userAgent', 'Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.73(0x1800492f) NetType/WIFI Language/zh_CN');
  defineValue(Navigator.prototype, 'platform', 'iPhone');
  defineValue(navigator, 'platform', 'iPhone');
  defineValue(Navigator.prototype, 'vendor', 'Apple Computer, Inc.');
  defineValue(navigator, 'vendor', 'Apple Computer, Inc.');
  defineValue(Navigator.prototype, 'languages', ['zh-CN', 'zh']);
  defineValue(navigator, 'languages', ['zh-CN', 'zh']);
  defineValue(Navigator.prototype, 'language', 'zh-CN');
  defineValue(navigator, 'language', 'zh-CN');
  defineValue(Navigator.prototype, 'connection', { effectiveType: '4g', type: 'wifi', downlink: 10, rtt: 50, saveData: false });
  defineValue(navigator, 'connection', { effectiveType: '4g', type: 'wifi', downlink: 10, rtt: 50, saveData: false });
  window.orientation = 0;
  window.ontouchstart = null;
  window.__wxjs_environment = 'miniprogram';
  const bridge = {
    invoke(name, opts, cb) {
      const data = name === 'getNetworkType' ? { err_msg: 'getNetworkType:ok', networkType: 'wifi' } : { err_msg: `${name}:ok` };
      if (typeof cb === 'function') setTimeout(() => cb(data), 0);
      return data;
    },
    call(name) { return name === 'getNetworkType' ? 'wifi' : undefined; },
    on() {},
    off() {}
  };
  window.WeixinJSBridge = bridge;
  window.wx = {
    config() {}, ready(cb) { if (typeof cb === 'function') setTimeout(cb, 0); }, error() {},
    checkJsApi(opts) { opts && opts.success && opts.success({ checkResult: {}, errMsg: 'checkJsApi:ok' }); },
    miniProgram: { getEnv(cb) { cb && cb({ miniprogram: false }); }, navigateTo() {}, navigateBack() {}, postMessage() {} }
  };
  setTimeout(() => {
    try { document.dispatchEvent(new Event('WeixinJSBridgeReady')); window.dispatchEvent(new Event('WeixinJSBridgeReady')); } catch (e) {}
  }, 0);
})();
"""


def decode_d(value: str) -> dict[str, Any]:
    candidates = []
    for shift in range(62):
        out = "".join(ALPHABET[(ALPHABET.index(ch) - shift) % 62] if ch in ALPHABET else ch for ch in value).replace("_", ".")
        candidates.append({"shift": shift, "decoded": out})
    chosen = next((c for c in candidates if c["decoded"].startswith("visit.") and "/" in c["decoded"]), candidates[7])
    parts = chosen["decoded"].split("/", 1)
    chosen["iframe_url"] = f"https://{parts[0]}/1/{parts[1]}/1" if len(parts) == 2 else None
    return {"input": value, "chosen": chosen, "candidates": candidates}


def safe_name(url: str, suffix: str = "") -> str:
    h = hashlib.sha256(url.encode()).hexdigest()[:12]
    parsed = urlparse(url)
    host = re.sub(r"[^a-zA-Z0-9._-]+", "_", parsed.netloc or "unknown")
    path = re.sub(r"[^a-zA-Z0-9._-]+", "_", parsed.path.strip("/") or "root")[:60]
    return f"{host}_{path}_{h}{suffix}"


def redact_headers(headers: dict[str, str]) -> dict[str, str]:
    sensitive = {"cookie", "authorization", "x-token", "token", "set-cookie"}
    return {k: ("<redacted>" if k.lower() in sensitive else v) for k, v in headers.items()}


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", errors="ignore")


async def main() -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    raw_dir = OUT_DIR / "raw"
    js_dir = OUT_DIR / "js"
    raw_dir.mkdir(exist_ok=True)
    js_dir.mkdir(exist_ok=True)
    parsed = urlparse(TARGET_URL)
    d_value = parse_qs(parsed.query)["d"][0]
    decode_info = decode_d(d_value)
    write_text(OUT_DIR / "decoded_d.json", json.dumps(decode_info, ensure_ascii=False, indent=2))

    requests: list[dict[str, Any]] = []
    responses: list[dict[str, Any]] = []
    websockets: list[dict[str, Any]] = []
    console: list[dict[str, Any]] = []
    page_errors: list[str] = []
    saved_bodies: list[dict[str, str]] = []

    async with async_playwright() as p:
        firefox_path = browser_paths.resolve_firefox_path(BASE_PATH)
        browser = await p.firefox.launch(**browser_paths.launch_kwargs(firefox_path, headless=True))
        context = await browser.new_context(
            user_agent=WECHAT_UA,
            viewport={"width": 390, "height": 844},
            device_scale_factor=3,
            is_mobile=False,
            has_touch=True,
            locale="zh-CN",
            extra_http_headers={"Accept-Language": "zh-CN,zh;q=0.9"},
            ignore_https_errors=True,
            record_har_path=str(OUT_DIR / "network.har"),
            record_har_content="attach",
        )
        await context.add_init_script(INIT_JS)
        page = await context.new_page()

        page.on("console", lambda msg: console.append({"type": msg.type, "text": msg.text, "location": msg.location}))
        page.on("pageerror", lambda exc: page_errors.append(str(exc)))
        page.on("request", lambda req: requests.append({
            "ts": time.time(), "method": req.method, "url": req.url, "resource_type": req.resource_type,
            "headers": redact_headers(req.headers), "post_data": req.post_data,
        }))
        page.on("websocket", lambda ws: websockets.append({"url": ws.url, "ts": time.time()}))

        async def on_response(resp: Response) -> None:
            entry: dict[str, Any] = {
                "ts": time.time(), "status": resp.status, "url": resp.url,
                "headers": redact_headers(resp.headers), "request_method": resp.request.method,
                "resource_type": resp.request.resource_type,
            }
            responses.append(entry)
            ctype = resp.headers.get("content-type", "")
            should_save = any(x in ctype for x in ["javascript", "json", "text", "html"]) or any(x in resp.url for x in ["/api/", "API.php", ".js"])
            if should_save:
                try:
                    body = await resp.text()
                except Exception as exc:
                    entry["body_error"] = str(exc)
                    return
                suffix = ".json" if "json" in ctype else ".js" if "javascript" in ctype or resp.url.endswith(".js") else ".html" if "html" in ctype else ".txt"
                rel = Path("raw") / safe_name(resp.url, suffix)
                write_text(OUT_DIR / rel, body)
                entry["body_file"] = str(rel)
                entry["body_sha256"] = hashlib.sha256(body.encode(errors="ignore")).hexdigest()
                entry["body_sample"] = body[:500]
                saved_bodies.append({"url": resp.url, "file": str(rel), "sha256": entry["body_sha256"]})

        page.on("response", lambda resp: asyncio.create_task(on_response(resp)))

        await page.goto(TARGET_URL, wait_until="domcontentloaded", timeout=60000)
        try:
            await page.wait_for_load_state("load", timeout=20000)
        except Exception:
            pass
        await page.wait_for_timeout(9000)
        await page.screenshot(path=str(OUT_DIR / "screenshot.png"), full_page=True)
        outer_html = await page.content()
        write_text(raw_dir / "outer_final.html", outer_html)
        frames_info = []
        for frame in page.frames:
            try:
                body_text = await frame.locator("body").inner_text(timeout=3000)
            except Exception as exc:
                body_text = f"<body text error: {exc}>"
            try:
                html = await frame.content()
                rel = Path("raw") / f"frame_{len(frames_info)}_{safe_name(frame.url, '.html')}"
                write_text(OUT_DIR / rel, html)
            except Exception:
                rel = Path("")
            state = None
            try:
                state = await frame.evaluate("""() => ({
                    href: location.href,
                    ua: navigator.userAgent,
                    webdriver: navigator.webdriver,
                    maxTouchPoints: navigator.maxTouchPoints,
                    hasWx: !!window.wx,
                    hasBridge: !!window.WeixinJSBridge,
                    connection: navigator.connection ? {type:navigator.connection.type, effectiveType:navigator.connection.effectiveType, downlink:navigator.connection.downlink, rtt:navigator.connection.rtt} : null,
                    vueRoots: Array.from(document.querySelectorAll('[data-server-rendered], #app, .el-dialog, .verifybox, [class*=verify]')).map(e => ({tag:e.tagName, id:e.id, cls:e.className, text:(e.innerText||'').slice(0,300)})),
                    localStorageKeys: Object.keys(localStorage || {}),
                    sessionStorageKeys: Object.keys(sessionStorage || {})
                })""")
            except Exception as exc:
                state = {"error": str(exc)}
            frames_info.append({"url": frame.url, "name": frame.name, "body_text": body_text[:3000], "html_file": str(rel), "runtime_state": state})

        await context.close()
        await browser.close()

    # wait for pending response saves triggered near close
    await asyncio.sleep(1)
    evidence = {
        "target_url": TARGET_URL,
        "captured_at": datetime.now().isoformat(),
        "wechat_ua": WECHAT_UA,
        "decoded_d": decode_info["chosen"],
        "requests": requests,
        "responses": responses,
        "websockets": websockets,
        "frames": frames_info,
        "console": console,
        "page_errors": page_errors,
        "saved_bodies": saved_bodies,
    }
    write_text(OUT_DIR / "evidence.json", json.dumps(evidence, ensure_ascii=False, indent=2))

    # Extract JS files and create readable copies with key markers.
    key_terms = ["captcha", "/api/visitor/captcha", "WebSocket", "ws", "axios", "fetch", "XMLHttpRequest", "shortCode", "checkPass", "verifyType", "token", "userAgent", "isMobile"]
    js_reports = []
    for item in saved_bodies:
        if item["file"].endswith(".js"):
            src = OUT_DIR / item["file"]
            text = src.read_text(encoding="utf-8", errors="ignore")
            marked = text
            for term in key_terms:
                marked = marked.replace(term, f"/* KEY:{term} */{term}")
            out = js_dir / (src.stem + ".marked.js")
            write_text(out, marked)
            hits = []
            for term in key_terms:
                if term in text:
                    for m in re.finditer(re.escape(term), text):
                        hits.append({"term": term, "offset": m.start(), "context": text[max(0, m.start()-120):m.start()+180]})
                        break
            js_reports.append({"url": item["url"], "raw_file": item["file"], "marked_file": str(out.relative_to(OUT_DIR)), "sha256": item["sha256"], "key_hits": hits})
    write_text(OUT_DIR / "js_index.json", json.dumps(js_reports, ensure_ascii=False, indent=2))

    api_lines = []
    for r in requests:
        if any(x in r["url"] for x in ["/api/", "/ws", "API.php", "captcha", "visit."]):
            api_lines.append(f"REQUEST {r['method']} {r['url']} [{r['resource_type']}] post={r.get('post_data')!r}")
    for r in responses:
        if any(x in r["url"] for x in ["/api/", "/ws", "API.php", "captcha", "visit."]):
            sample = (r.get("body_sample") or "").replace("\n", " ")[:300]
            api_lines.append(f"RESPONSE {r['status']} {r['url']} body_file={r.get('body_file')} sample={sample}")
    for ws in websockets:
        api_lines.append(f"WEBSOCKET {ws['url']}")
    write_text(OUT_DIR / "network_key_requests.txt", "\n".join(api_lines))

    report = f"""# adequacyrekinole.garden 逆向报告（微信模式）

## 结论摘要

- 外层入口：`{TARGET_URL}`
- `d` 参数解码：`{d_value}` -> `{decode_info['chosen']['decoded']}`
- 真实 iframe 目标：`{decode_info['chosen']['iframe_url']}`
- 关键业务层：`visit.ktopbd.cn` Vue 客服/访客系统。
- 重点回传接口：优先看 `GET /api/visitor/captcha/SiSAv6kJ7`，这是进入后第一条业务 API/访客校验接口；后续通常会接 WebSocket（`/ws`）或验证码成功后的连接接口。
- 本次用微信 UA 采集，所有请求/响应已保留在 `evidence.json`、`network.har` 和 `raw/`。

## 关键文件

- 完整证据 JSON：`evidence.json`
- HAR：`network.har`
- 关键网络请求清单：`network_key_requests.txt`
- JS 索引与关键命中：`js_index.json`
- 原始 HTML/JS/API 响应：`raw/`
- 标记关键函数/关键字符串的 JS：`js/`
- 截图：`screenshot.png`

## 外层 d 参数解码函数（关键函数）

```javascript
const alphabet = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz';
function decodeD(input) {{
  let result = '';
  for (const ch of input) {{
    const idx = alphabet.indexOf(ch);
    if (idx === -1) {{ result += ch; continue; }}
    let shifted = (idx - 7) % 62;
    if (shifted < 0) shifted += 62;
    result += alphabet[shifted];
  }}
  return result.replaceAll('_', '.');
}}
```

## 网络请求摘要

```text
{chr(10).join(api_lines[:80])}
```

## Frame 摘要

```json
{json.dumps(frames_info, ensure_ascii=False, indent=2)[:12000]}
```

## JS 文件和关键函数标记

见 `js_index.json`。`js/*.marked.js` 中已用 `/* KEY:... */` 标出关键字符串/函数附近位置：

- `captcha`、`/api/visitor/captcha`：入口校验/验证码配置接口。
- `shortCode`：从路径中提取的业务码，本链接为 `SiSAv6kJ7`。
- `isMobile`：移动端/微信 UA 校验状态。
- `checkPass`：验证码/校验是否通过。
- `verifyType`：验证码类型，常见 `1` 为滑块。
- `token`：访客会话/后续通信令牌。
- `WebSocket`/`ws`：后续聊天长连接。
- `axios`/`fetch`/`XMLHttpRequest`：HTTP 通信封装。

## 注意

- `networkidle` 不适合该类页面，WebSocket/长连接会导致等待卡死；采集使用 `domcontentloaded + load + settle`。
- 如需证明“回传访问量/新增访客”是否计数，需要额外对后台统计口径或同一 shortCode 多次访问前后计数做差分；本报告已保留浏览器侧所有可见请求。
"""
    write_text(OUT_DIR / "REPORT.md", report)
    print(str(OUT_DIR.resolve()))

if __name__ == "__main__":
    asyncio.run(main())
