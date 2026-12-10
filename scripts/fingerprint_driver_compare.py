#!/usr/bin/env python3
"""nodriver 与 Playwright-Chromium 真机指纹对照（计划书 §六 Task 7 / §7.2 验收 3）。

同一台设备、同一个 URL，分别用 nodriver 与 Playwright-Chromium 各跑一次，采集
docs/fingerprint_runtime_comparison_report.md 里已定义的维度：

- navigator.userAgent / navigator.platform / navigator.maxTouchPoints
- WebGL vendor + renderer（含 WEBGL_debug_renderer_info 的 unmasked 值）
- Canvas 指纹（toDataURL 的稳定哈希 + 长度）
- 时区（Intl 时区名 + Date.getTimezoneOffset）
- navigator.webdriver
- 额外采集：HTTP 请求头里的 User-Agent（服务端侧读，JS 伪装盖不住）、
  screen / devicePixelRatio / innerWidth / language / hardwareConcurrency

并记录启动耗时、会话 RSS、close 之后的残留 Chrome 进程数（计划书 §7.3 性能关注点）。

口径（刻意与产品链路一致，避免「把驱动层差异洗掉」）：

1. 设备记录取自 js/DeviceDataDecode.json，按 modes × (android|iphone) 分 8 组固定取样，
   同一 --limit 永远选到同一批设备；
2. LaunchOptions 只传 device_record（与 libs/KunScan.py、libs/kunkun_engine/session.py、
   libs/oauth_login.py 三处入口一致），不额外传 viewport / user_agent；
3. 默认注入 Ruln.wechatRulnAsync（产品链路真实注入路径）；--injection none 可看驱动裸差异；
4. 内核固定 chromium，驱动分别是 nodriver（CDP 直连）与 playwright（回滚通道）。

另有一段「驱动语义自检」（--skip-semantics 可关）：用同一页面验证 evaluate 的三种调用形态、
无参函数形态的滚动副作用、以及 page.frames() 对 about:srcdoc / about:blank 同源帧的可见性。
这三项不体现在指纹数值里，但会静默改变业务行为，因此单列。

用法：

    uv run python scripts/fingerprint_driver_compare.py --help
    uv run python scripts/fingerprint_driver_compare.py --limit 8
    uv run python scripts/fingerprint_driver_compare.py --injection none --limit 2
    uv run python scripts/fingerprint_driver_compare.py --url https://example.com --limit 2
    uv run python scripts/fingerprint_driver_compare.py --probe-frame-refresh

退出码：0 = 对照跑完（无论是否发现差异）；2 = 环境不可用（缺 Chrome 可执行文件 /
全部后端启动失败），此时脚本只说明原因，不产出任何「伪造数据」。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any
from urllib.parse import parse_qs, urlparse

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from config.configs import PAGE_GOTO_TIMEOUT_MS
from libs import Ruln, browser_paths
from libs.browser_driver import LaunchOptions, open_session
from libs.device_config import normalize_device_record

#: 明文设备库（js/DeviceDataEncode.json 是加密运行时库，对照脚本用明文库便于核对）。
DEVICE_DB = ROOT / "js" / "DeviceDataDecode.json"

#: 固定 8 组：Android / iPhone × 微信 / QQ / browser / Soul（计划书 §六 Task 7）。
DEVICE_GROUPS: tuple[tuple[str, str], ...] = (
    ("wechat", "android"),
    ("wechat", "iphone"),
    ("qq", "android"),
    ("qq", "iphone"),
    ("browser", "android"),
    ("browser", "iphone"),
    ("soul", "android"),
    ("soul", "iphone"),
)

BACKENDS: tuple[str, ...] = ("nodriver", "playwright")

#: 指纹对照维度（与 docs/fingerprint_runtime_comparison_report.md 对齐；
#: httpUserAgent 为服务端侧采集的请求头，用于识别 JS 伪装盖不住的网络层差异）。
COMPARE_KEYS: tuple[tuple[str, str], ...] = (
    ("userAgent", "UA"),
    ("httpUserAgent", "HTTP 请求 UA（服务端）"),
    ("platform", "platform"),
    ("maxTouchPoints", "maxTouchPoints"),
    ("webglVendor", "WebGL vendor"),
    ("webglRenderer", "WebGL renderer"),
    ("webglUnmaskedVendor", "WebGL unmaskedVendor"),
    ("webglUnmaskedRenderer", "WebGL unmaskedRenderer"),
    ("canvasHash", "Canvas hash"),
    ("canvasDataUrlLength", "Canvas dataURL 长度"),
    ("timeZone", "时区"),
    ("timezoneOffsetMinutes", "时区偏移(分钟)"),
    ("webdriver", "navigator.webdriver"),
    ("screenWidth", "screen.width"),
    ("screenHeight", "screen.height"),
    ("devicePixelRatio", "devicePixelRatio"),
    ("innerWidth", "innerWidth"),
    ("language", "navigator.language"),
    ("hardwareConcurrency", "hardwareConcurrency"),
)

PROBE_PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>KunKun driver fingerprint probe</title>
<meta name="viewport" content="width=device-width, initial-scale=1"></head>
<body><main id="probe" style="height:3000px">driver fingerprint probe</main></body></html>
"""

#: 语义自检页：矮页面里放两种同源 iframe（src + srcdoc），并留出足够高度测滚动。
SEMANTICS_PAGE = """<!doctype html>
<html lang="zh-CN"><head><meta charset="utf-8"><title>semantics probe</title></head>
<body>
<div style="height:3000px">tall body</div>
<iframe id="same" src="/frame.html" width="200" height="100"></iframe>
<iframe id="inline" srcdoc="<p>inline</p>" width="200" height="100"></iframe>
</body></html>
"""

FRAME_PAGE = """<!doctype html><html><head><meta charset="utf-8"></head><body><p>child frame</p></body></html>"""

#: 指纹探针：IIFE 表达式形态。两个后端对「表达式」的语义一致（Playwright 求值、
#: nodriver 原样下发 Runtime.evaluate），不依赖函数形态的调用约定。
PROBE_JS = """(() => {
  const fnv = (text) => {
    let h = 0x811c9dc5;
    for (let i = 0; i < text.length; i += 1) {
      h ^= text.charCodeAt(i);
      h = Math.imul(h, 0x01000193) >>> 0;
    }
    return h.toString(16).padStart(8, '0');
  };
  const canvas = document.createElement('canvas');
  canvas.width = 240;
  canvas.height = 80;
  const ctx = canvas.getContext('2d');
  ctx.textBaseline = 'top';
  ctx.font = '16px Arial';
  ctx.fillStyle = '#f60';
  ctx.fillRect(0, 0, 240, 80);
  ctx.fillStyle = '#069';
  ctx.fillText('KunKun driver probe 123', 7.25, 11.5);
  const dataUrl = canvas.toDataURL();

  const glCanvas = document.createElement('canvas');
  glCanvas.width = 64;
  glCanvas.height = 64;
  const gl = glCanvas.getContext('webgl') || glCanvas.getContext('experimental-webgl');
  let webgl = { vendor: null, renderer: null, unmaskedVendor: null, unmaskedRenderer: null };
  if (gl) {
    const ext = gl.getExtension('WEBGL_debug_renderer_info');
    webgl = {
      vendor: gl.getParameter(gl.VENDOR),
      renderer: gl.getParameter(gl.RENDERER),
      unmaskedVendor: ext ? gl.getParameter(ext.UNMASKED_VENDOR_WEBGL) : null,
      unmaskedRenderer: ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : null,
    };
  }

  const tz = (() => {
    try {
      return Intl.DateTimeFormat().resolvedOptions().timeZone || null;
    } catch (error) {
      return null;
    }
  })();

  return {
    userAgent: navigator.userAgent,
    platform: navigator.platform,
    maxTouchPoints: navigator.maxTouchPoints,
    webglVendor: webgl.vendor,
    webglRenderer: webgl.renderer,
    webglUnmaskedVendor: webgl.unmaskedVendor,
    webglUnmaskedRenderer: webgl.unmaskedRenderer,
    canvasHash: fnv(dataUrl),
    canvasDataUrlLength: dataUrl.length,
    timeZone: tz,
    timezoneOffsetMinutes: new Date().getTimezoneOffset(),
    webdriver: navigator.webdriver === undefined ? 'undefined' : navigator.webdriver,
    screenWidth: window.screen ? window.screen.width : null,
    screenHeight: window.screen ? window.screen.height : null,
    devicePixelRatio: window.devicePixelRatio,
    innerWidth: window.innerWidth,
    language: navigator.language,
    hardwareConcurrency: navigator.hardwareConcurrency,
  };
})()"""


# ---------------------------------------------------------------------------
# 本地探针服务（两个后端都需要真实可导航 URL；服务端同时记录请求头）
# ---------------------------------------------------------------------------


class _ProbeHandler(SimpleHTTPRequestHandler):
    """只读地服务探针页面，并把每个 run 的请求头记到 server.records。"""

    def log_message(
        self, format: str, *args: Any
    ) -> None:  # 覆写日志钩子（静默访问日志）
        """静默访问日志：对照脚本自己的输出更可读。"""

    def do_GET(self) -> None:  # 覆写 BaseHTTPRequestHandler 钩子
        parsed = urlparse(self.path)
        run_id = (parse_qs(parsed.query).get("run") or [""])[0]
        if run_id:
            records = getattr(self.server, "records", None)
            if records is not None:
                records[run_id] = {
                    "userAgent": self.headers.get("User-Agent"),
                    "acceptLanguage": self.headers.get("Accept-Language"),
                    "secChUa": self.headers.get("sec-ch-ua"),
                    "path": parsed.path,
                }
        super().do_GET()


@contextmanager
def probe_page_server() -> Iterator[tuple[str, dict[str, dict[str, Any]]]]:
    """起本地探针服务，返回 (base_url, run_id -> 请求头记录)。"""
    temp_dir = tempfile.mkdtemp(prefix="kunkun-fp-probe-")
    Path(temp_dir, "index.html").write_text(PROBE_PAGE, encoding="utf-8")
    Path(temp_dir, "semantics.html").write_text(SEMANTICS_PAGE, encoding="utf-8")
    Path(temp_dir, "frame.html").write_text(FRAME_PAGE, encoding="utf-8")
    handler = partial(_ProbeHandler, directory=temp_dir)
    server = ThreadingHTTPServer(("127.0.0.1", 0), handler)
    server.records = {}
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[0], server.server_address[1]
        yield f"http://{host}:{port}", server.records
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


# ---------------------------------------------------------------------------
# 进程 / RSS 观测
# ---------------------------------------------------------------------------


def _ps_rows() -> list[tuple[int, int, int, str]]:
    """返回 (pid, ppid, rss_kb, comm) 快照；ps 不可用时返回空列表。"""
    try:
        proc = subprocess.run(
            ["ps", "-axo", "pid=,ppid=,rss=,comm="],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return []
    rows: list[tuple[int, int, int, str]] = []
    for line in proc.stdout.splitlines():
        parts = line.split(None, 3)
        if len(parts) < 4:
            continue
        try:
            pid, ppid, rss = int(parts[0]), int(parts[1]), int(parts[2])
        except ValueError:
            continue
        rows.append((pid, ppid, rss, parts[3]))
    return rows


def _chrome_tree(root_pid: int) -> tuple[float, list[str]]:
    """统计 root_pid 进程树下 Chrome/Chromium 子进程：RSS 合计(MB) + 进程标识列表。"""
    rows = _ps_rows()
    children: dict[int, list[int]] = {}
    rss_by_pid: dict[int, int] = {}
    comm_by_pid: dict[int, str] = {}
    for pid, ppid, rss, comm in rows:
        children.setdefault(ppid, []).append(pid)
        rss_by_pid[pid] = rss
        comm_by_pid[pid] = comm
    stack = list(children.get(root_pid, []))
    total_kb = 0
    found: list[str] = []
    seen: set[int] = set()
    while stack:
        pid = stack.pop()
        if pid in seen:
            continue
        seen.add(pid)
        name = comm_by_pid.get(pid, "")
        if any(
            token in name.lower() for token in ("chrome", "chromium", "headless_shell")
        ):
            total_kb += rss_by_pid.get(pid, 0)
            found.append(f"{pid}:{name}")
        stack.extend(children.get(pid, []))
    return round(total_kb / 1024.0, 1), found


# ---------------------------------------------------------------------------
# 设备选取
# ---------------------------------------------------------------------------


def load_devices(limit: int) -> list[dict[str, Any]]:
    """按固定顺序从 8 个分组里取样设备记录（同一 --limit 结果稳定）。"""
    payload = json.loads(DEVICE_DB.read_text(encoding="utf-8"))
    modes = payload.get("modes") or {}
    per_group = max(1, limit // len(DEVICE_GROUPS))
    remainder = max(0, limit - per_group * len(DEVICE_GROUPS))
    selected: list[dict[str, Any]] = []
    for index, (mode, group) in enumerate(DEVICE_GROUPS):
        records = list((modes.get(mode) or {}).get(group) or [])
        if not records:
            continue
        take = per_group + (1 if index < remainder else 0)
        stride = max(1, len(records) // max(1, take))
        for record in records[::stride][:take]:
            device = normalize_device_record(record, mode)
            device["scanMode"] = mode
            selected.append(
                {
                    "mode": mode,
                    "group": group,
                    "label": f"{mode}/{group}#{len(selected)}",
                    "device": device,
                }
            )
            if len(selected) >= limit:
                return selected
    return selected


def fingerprint_seed(device: dict[str, Any]) -> str:
    """与 KunScan / engine.session 完全一致的 seed 公式（无代理）。"""
    return (
        f"{device.get('userAgent', '')}|"
        f"{device.get('width')}x{device.get('height')}|"
        f"{device.get('pixelRatio')}|"
        f"{device.get('renderer', '')}|no-proxy"
    )


# ---------------------------------------------------------------------------
# 单次测量
# ---------------------------------------------------------------------------


@dataclass
class Measurement:
    """一次（设备 × 后端）会话的原始观测。"""

    backend: str
    injection: str
    device_label: str
    device_mode: str
    device_group: str
    device_user_agent: str
    probe: dict[str, Any] = field(default_factory=dict)
    http_user_agent: str | None = None
    http_accept_language: str | None = None
    launch_seconds: float | None = None
    navigate_seconds: float | None = None
    probe_seconds: float | None = None
    close_seconds: float | None = None
    rss_mb_after_launch: float | None = None
    rss_mb_peak: float | None = None
    chrome_process_count: int | None = None
    leftover_chrome: list[str] = field(default_factory=list)
    error: str | None = None

    def as_dict(self) -> dict[str, Any]:
        """导出成可直接 json.dumps 的 dict（含服务端采集的请求头）。"""
        return dict(self.__dict__)


def _new_options(
    backend: str,
    device: dict[str, Any],
    *,
    headless: bool,
    timeout_ms: int,
) -> LaunchOptions:
    """构造与三处产品入口一致的 LaunchOptions（只传 device_record）。"""
    return LaunchOptions(
        engine="chromium",
        kernel="chromium",
        driver=backend,
        headless=headless,
        proxy=None,
        device_record=device,
        timeout_ms=timeout_ms,
    )


async def measure(
    backend: str,
    device_entry: dict[str, Any],
    *,
    run_id: str,
    nav_url: str,
    injection: str,
    headless: bool,
    timeout_ms: int,
    firefox_available: bool,
    request_log: dict[str, dict[str, Any]],
) -> Measurement:
    """用指定后端跑一次会话并采集指纹与性能数据；任何失败都收敛成 error 字段。"""
    device = device_entry["device"]
    result = Measurement(
        backend=backend,
        injection=injection,
        device_label=device_entry["label"],
        device_mode=device_entry["mode"],
        device_group=device_entry["group"],
        device_user_agent=str(device.get("userAgent") or ""),
    )
    driver = None
    started = time.perf_counter()
    try:
        driver = await open_session(
            _new_options(backend, device, headless=headless, timeout_ms=timeout_ms),
            target_url=nav_url,
            firefox_available=firefox_available,
        )
        result.launch_seconds = round(time.perf_counter() - started, 3)
        rss, found = _chrome_tree(os.getpid())
        result.rss_mb_after_launch = rss
        result.chrome_process_count = len(found)

        context = await driver.new_context()
        context.set_default_navigation_timeout(PAGE_GOTO_TIMEOUT_MS)
        if injection == "ruln":
            await Ruln.wechatRulnAsync(
                context, device, str(ROOT), fingerprint_seed=fingerprint_seed(device)
            )
        page = await context.new_page()

        navigate_started = time.perf_counter()
        await page.navigate(nav_url)
        await page.wait_body_visible(timeout_ms)
        result.navigate_seconds = round(time.perf_counter() - navigate_started, 3)

        probe_started = time.perf_counter()
        probe = await page.evaluate(PROBE_JS)
        result.probe_seconds = round(time.perf_counter() - probe_started, 3)
        result.probe = dict(probe) if isinstance(probe, dict) else {"raw": probe}
        peak_rss, _found = _chrome_tree(os.getpid())
        result.rss_mb_peak = peak_rss
        headers = request_log.get(run_id) or {}
        result.http_user_agent = headers.get("userAgent")
        result.http_accept_language = headers.get("acceptLanguage")
    except Exception as exc:  # noqa: BLE001 - 对照脚本要把失败如实记录成「未验证」
        result.error = f"{type(exc).__name__}: {exc}"
    finally:
        if driver is not None:
            close_started = time.perf_counter()
            try:
                await driver.close()
            except Exception as exc:  # noqa: BLE001 - 关闭失败也要落盘
                result.error = (
                    f"{result.error or ''} | close: {type(exc).__name__}: {exc}"
                )
            result.close_seconds = round(time.perf_counter() - close_started, 3)
            await asyncio.sleep(0.6)  # 给浏览器进程回收留一点时间
            _rss, leftovers = _chrome_tree(os.getpid())
            result.leftover_chrome = leftovers
    return result


# ---------------------------------------------------------------------------
# 驱动语义自检（evaluate 调用形态 / 滚动副作用 / 同源帧可见性）
# ---------------------------------------------------------------------------


async def semantics_check(
    backend: str,
    *,
    run_id: str,
    nav_url: str,
    headless: bool,
    timeout_ms: int,
    firefox_available: bool,
    request_log: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    """用同一页面验证两个后端的 evaluate 与 frames 语义是否等价。"""
    payload: dict[str, Any] = {"backend": backend, "error": None, "checks": {}}
    probe_device = {
        "userAgent": "semantics-probe",
        "platform": "Linux aarch64",
        "width": 393,
        "height": 873,
        "pixelRatio": 3.0,
    }
    driver = None
    try:
        driver = await open_session(
            _new_options(
                backend, probe_device, headless=headless, timeout_ms=timeout_ms
            ),
            target_url=nav_url,
            firefox_available=firefox_available,
        )
        context = await driver.new_context()
        page = await context.new_page()
        await page.navigate(nav_url)
        await page.wait_for_load_state("load")

        payload["checks"]["arrowNoArg"] = await page.evaluate("() => 40 + 2")
        payload["checks"]["arrowWithArg"] = await page.evaluate(
            "(arg) => arg.x + 1", {"x": 41}
        )
        payload["checks"]["iife"] = await page.evaluate("(() => 40 + 2)()")
        payload["checks"]["arrowNoArgTitle"] = await page.evaluate(
            "() => document.title"
        )
        await page.evaluate("() => { window.scrollBy(0, 500); }")
        await page.wait(300)
        payload["checks"]["scrollYAfterArrowScroll"] = await page.evaluate(
            "(() => window.scrollY)()"
        )
        payload["checks"]["frames"] = [frame.url for frame in page.frames()]
        headers = request_log.get(run_id) or {}
        payload["checks"]["httpUserAgent"] = headers.get("userAgent")
        payload["checks"]["httpAcceptLanguage"] = headers.get("acceptLanguage")
    except Exception as exc:  # noqa: BLE001 - 自检失败同样如实记录
        payload["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if driver is not None:
            try:
                await driver.close()
            except Exception as exc:  # noqa: BLE001
                payload["error"] = (
                    f"{payload['error'] or ''} | close: {type(exc).__name__}: {exc}"
                )
            await asyncio.sleep(0.4)
    return payload


#: 语义自检的期望值（与迁移前 Playwright 行为对齐）。
SEMANTICS_EXPECTATIONS: tuple[tuple[str, str, Any], ...] = (
    ("arrowNoArg", "evaluate('() => 40 + 2') 返回值", 42),
    ("arrowWithArg", "evaluate('(arg) => arg.x + 1', {x:41}) 返回值", 42),
    ("iife", "evaluate('(() => 40 + 2)()') 返回值", 42),
    ("arrowNoArgTitle", "evaluate('() => document.title') 返回值", "semantics probe"),
    (
        "scrollYAfterArrowScroll",
        "evaluate('() => scrollBy(0,500)') 后 window.scrollY",
        500,
    ),
)


# ---------------------------------------------------------------------------
# 比对与渲染
# ---------------------------------------------------------------------------


def _same(left: Any, right: Any) -> bool:
    """值相等判定：按 JSON 文本比较，避免 None 与字符串 "None" 混淆。"""
    return json.dumps(left, ensure_ascii=False, sort_keys=True) == json.dumps(
        right, ensure_ascii=False, sort_keys=True
    )


def _frames_key(urls: Any) -> Any:
    """把帧 URL 列表归一化后再比较：去掉 query 与 fragment。

    两后端跑的是同一张自检页面，但 URL 上带着 run=semantics-playwright /
    run=semantics-nodriver 这类运行期标记。直接比原始 URL 会把「参数不同」误报成
    「帧列表不同」，掩盖真正的 F3 类回归（srcdoc / about:blank 帧丢失）。
    """
    if not isinstance(urls, list):
        return urls
    normalized = []
    for item in urls:
        text = str(item or "")
        normalized.append(text.split("#", 1)[0].split("?", 1)[0])
    return normalized


def _field_entry(left: Any, right: Any) -> dict[str, Any]:
    """单个维度的比对条目。"""
    return {"same": _same(left, right), "nodriver": left, "playwright": right}


def compare_device(
    nodriver_result: Measurement | None,
    playwright_result: Measurement | None,
) -> dict[str, Any]:
    """逐字段比对同一台设备在两个后端下的取值。"""
    fields: dict[str, Any] = {}
    if nodriver_result is None or playwright_result is None:
        return {"status": "未验证", "reason": "缺少任一后端结果", "fields": fields}
    if nodriver_result.error or playwright_result.error:
        reason = "; ".join(
            f"{item.backend}: {item.error}"
            for item in (nodriver_result, playwright_result)
            if item.error
        )
        return {"status": "未验证", "reason": reason, "fields": fields}
    mismatched: list[str] = []
    for key, _label in COMPARE_KEYS:
        if key == "httpUserAgent":
            left: Any = nodriver_result.http_user_agent
            right: Any = playwright_result.http_user_agent
        else:
            left = nodriver_result.probe.get(key)
            right = playwright_result.probe.get(key)
        fields[key] = _field_entry(left, right)
        if not fields[key]["same"]:
            mismatched.append(key)
    return {
        "status": "一致" if not mismatched else "差异",
        "reason": "" if not mismatched else "字段不一致: " + ", ".join(mismatched),
        "fields": fields,
    }


def _short(value: Any, limit: int = 46) -> str:
    """表格单元里把长值截断，避免 Markdown 表格被 UA 撑爆。"""
    text = "" if value is None else str(value)
    text = text.replace("|", "\\|").replace("\n", " ")
    return text if len(text) <= limit else text[: limit - 1] + "…"


def _cell(fields: dict[str, Any], key: str) -> str:
    """把一个维度渲染成「一致」或「差异（nd=… / pw=…）」。"""
    entry = fields.get(key)
    if not entry:
        return "—"
    if entry["same"]:
        return "一致"
    return f"差异（nd={_short(entry['nodriver'], 22)} / pw={_short(entry['playwright'], 22)}）"


def _aggregate(field_key: str, devices: list[dict[str, Any]]) -> tuple[int, int, int]:
    """统计某维度的 (一致, 差异, 未验证)。"""
    same = 0
    diff = 0
    unknown = 0
    for item in devices:
        entry = (item["comparison"].get("fields") or {}).get(field_key)
        if entry is None:
            unknown += 1
        elif entry["same"]:
            same += 1
        else:
            diff += 1
    return same, diff, unknown


def render_markdown(report: dict[str, Any]) -> str:
    """把对照结果渲染成 Markdown（报告正文可直接粘贴）。"""
    devices = report["devices"]
    lines: list[str] = []
    lines.append("#### 逐设备对照（nodriver vs Playwright-Chromium）")
    lines.append("")
    lines.append(
        "| # | 设备 | UA(JS) | UA(HTTP) | platform | 触摸点 | WebGL | Canvas | 时区 | webdriver | 结论 |"
    )
    lines.append("|---|---|---|---|---|---|---|---|---|---|---|")
    for index, item in enumerate(devices, start=1):
        fields = item["comparison"].get("fields") or {}
        lines.append(
            f"| {index} | {item['device']['label']} | {_cell(fields, 'userAgent')} | "
            f"{_cell(fields, 'httpUserAgent')} | {_cell(fields, 'platform')} | "
            f"{_cell(fields, 'maxTouchPoints')} | {_cell(fields, 'webglUnmaskedRenderer')} | "
            f"{_cell(fields, 'canvasHash')} | {_cell(fields, 'timeZone')} | "
            f"{_cell(fields, 'webdriver')} | **{item['comparison']['status']}** |"
        )
    lines.append("")
    lines.append("#### 逐维度汇总")
    lines.append("")
    lines.append("| 维度 | 一致 | 差异 | 未验证 | 一致率 |")
    lines.append("|---|---|---|---|---|")
    for key, label in COMPARE_KEYS:
        same, diff, unknown = _aggregate(key, devices)
        total = same + diff
        rate = f"{(same / total * 100):.0f}%" if total else "—"
        lines.append(f"| {label} | {same} | {diff} | {unknown} | {rate} |")
    lines.append("")
    semantics = report.get("semantics") or {}
    if semantics:
        lines.append("#### 驱动语义自检（evaluate / frames）")
        lines.append("")
        lines.append("| 检查项 | Playwright | nodriver | 期望 | 结论 |")
        lines.append("|---|---|---|---|---|")
        for key, label, expected in SEMANTICS_EXPECTATIONS:
            pw_value = (semantics.get("playwright") or {}).get("checks", {}).get(key)
            nd_value = (semantics.get("nodriver") or {}).get("checks", {}).get(key)
            verdict = "一致" if _same(nd_value, pw_value) else "差异"
            lines.append(
                f"| {label} | {_short(pw_value, 60)} | {_short(nd_value, 60)} | "
                f"{_short(expected, 30)} | **{verdict}** |"
            )
        pw_frames = (semantics.get("playwright") or {}).get("checks", {}).get("frames")
        nd_frames = (semantics.get("nodriver") or {}).get("checks", {}).get("frames")
        # 比较前剥掉 run= 这类运行期参数，否则参数差异会被误报成帧列表差异。
        frame_verdict = (
            "一致" if _same(_frames_key(nd_frames), _frames_key(pw_frames)) else "差异"
        )
        lines.append(
            f"| page.frames() 列表 | {_short(pw_frames, 70)} | {_short(nd_frames, 70)} | "
            f"含 main + same-origin + srcdoc | **{frame_verdict}** |"
        )
        lines.append("")
    lines.append("#### 性能（启动耗时 / 会话 RSS，计划书 §7.3）")
    lines.append("")
    lines.append(
        "| 后端 | 会话数 | 启动耗时均值(s) | 启动耗时最大(s) | 会话 RSS 均值(MB) | close 后残留 Chrome |"
    )
    lines.append("|---|---|---|---|---|---|")
    for backend in BACKENDS:
        runs = [
            run
            for item in devices
            for run in item["runs"]
            if run["backend"] == backend and not run["error"]
        ]
        if not runs:
            lines.append(f"| {backend} | 0 | — | — | — | — |")
            continue
        launches = [
            run["launch_seconds"] for run in runs if run["launch_seconds"] is not None
        ]
        rss = [run["rss_mb_peak"] for run in runs if run["rss_mb_peak"] is not None]
        leftovers = sum(len(run["leftover_chrome"]) for run in runs)
        avg_launch = sum(launches) / len(launches) if launches else 0.0
        max_launch = max(launches) if launches else 0.0
        avg_rss = sum(rss) / len(rss) if rss else 0.0
        lines.append(
            f"| {backend} | {len(runs)} | {avg_launch:.2f} | {max_launch:.2f} | "
            f"{avg_rss:.1f} | {leftovers} |"
        )
    lines.append("")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    """命令行参数。"""
    parser = argparse.ArgumentParser(
        prog="fingerprint_driver_compare.py",
        description=(
            "同一台设备、同一个 URL，分别用 nodriver 与 Playwright-Chromium 各跑一次，"
            "对照 UA / platform / 触摸点 / WebGL / Canvas / 时区 / navigator.webdriver，"
            "并统计启动耗时与会话 RSS（计划书 §六 Task 7）。"
        ),
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "示例：\n"
            "  uv run python scripts/fingerprint_driver_compare.py --limit 8\n"
            "  uv run python scripts/fingerprint_driver_compare.py --injection none --limit 2\n"
            "  uv run python scripts/fingerprint_driver_compare.py --url https://example.com\n"
            "\n缺少 Chrome/Chromium 可执行文件时退出码为 2，并在 stderr 说明缺什么。\n"
        ),
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=20,
        help="设备台数（默认 20；按 8 个分组固定取样，同一 limit 结果稳定）",
    )
    parser.add_argument(
        "--url",
        default=None,
        help="对照 URL（默认用内置探针页，本地 127.0.0.1 临时 HTTP 服务）",
    )
    parser.add_argument(
        "--injection",
        choices=("ruln", "none", "both"),
        default="ruln",
        help="是否注入 Ruln 指纹（默认 ruln：与产品链路一致；none：看驱动裸差异；both：两种都跑）",
    )
    parser.add_argument(
        "--headed", action="store_true", help="以有头模式运行（默认 headless）"
    )
    parser.add_argument(
        "--timeout-ms",
        type=int,
        default=60_000,
        help="单次导航 / 等待超时（毫秒，默认 60000）",
    )
    parser.add_argument(
        "--json",
        default=None,
        help="原始结果 JSON 落盘路径（默认 docs/reports/nodriver_fingerprint_compare_<日期>.json）",
    )
    parser.add_argument(
        "--skip-semantics",
        action="store_true",
        help="跳过驱动语义自检（evaluate / frames）",
    )
    parser.add_argument(
        "--quiet", action="store_true", help="只打印汇总表，不打印每台设备的进度行"
    )
    parser.add_argument(
        "--probe-frame-refresh",
        action="store_true",
        help=(
            "T21 帧刷新计数探针：真机跑 100 次 page.evaluate，统计 Page.getFrameTree "
            "调用次数并打印 JSON（不跑指纹对照，退出码 0）"
        ),
    )
    return parser


def _resolve_json_path(value: str | None) -> Path:
    """原始结果 JSON 路径。"""
    if value:
        return Path(value).expanduser().resolve()
    stamp = datetime.now().strftime("%Y-%m-%d")
    return ROOT / "docs" / "reports" / f"nodriver_fingerprint_compare_{stamp}.json"


def _environment_problem() -> str | None:
    """启动前的环境体检：缺 Chrome 时给出明确提示而不是崩溃。"""
    if browser_paths.resolve_chrome_path():
        return None
    return (
        "未找到 Chrome/Chromium 可执行文件（libs.browser_paths.resolve_chrome_path() 返回 None）。\n"
        "本脚本需要真实 Chromium 内核才能对比 nodriver 与 Playwright-Chromium：\n"
        "  - macOS：安装 Google Chrome 到 /Applications\n"
        "  - Windows：安装 Google Chrome 或 Chromium\n"
        "  - 或执行 uv run playwright install chromium 让 Playwright 缓存里有一份 Chromium\n"
        "没有浏览器就没有数据，本脚本不会伪造对照结果。"
    )


async def _probe_frame_refresh(
    *, device: dict[str, Any], headless: bool, timeout_ms: int, count: int = 100
) -> int:
    """T21：真机统计 100 次 evaluate 触发的 Page.getFrameTree 次数（可复现）。

    通过替换 cdp.page.get_frame_tree 计数（后端每次帧刷新恰好调用一次）；同时验证
    「JS 动态插入 iframe → evaluate 返回后 frames() 可见」，确保按需刷新没有把
    t13/t15/t17 修复的动态帧窗口变成漏帧。
    """
    from nodriver import cdp

    original_get_frame_tree = cdp.page.get_frame_tree
    counter = {"calls": 0}

    def _counting_get_frame_tree(*args: Any, **kwargs: Any) -> Any:
        counter["calls"] += 1
        return original_get_frame_tree(*args, **kwargs)

    cdp.page.get_frame_tree = _counting_get_frame_tree
    driver: Any = None
    try:
        driver = await open_session(
            LaunchOptions(
                engine="chromium",
                kernel="chromium",
                driver="nodriver",
                headless=headless,
                device_record=device,
                timeout_ms=timeout_ms,
            ),
            target_url="about:blank",
        )
        context = await driver.new_context()
        page = await context.new_page()
        await page.evaluate("() => 1 + 1")  # 预热（导航/注入可能产生的首刷不计入）
        counter["calls"] = 0
        started = time.perf_counter()
        for _ in range(count):
            await page.evaluate("() => 1 + 1")
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        calls_for_100 = counter["calls"]
        frames_before = len(page.frames())
        await page.evaluate(
            "() => { const f = document.createElement('iframe');"
            " f.srcdoc = '<p>probe</p>'; document.body.appendChild(f); return true; }"
        )
        frames_after = len(page.frames())
        result = {
            "backend": "nodriver",
            "evaluates": count,
            "get_frame_tree_calls": calls_for_100,
            "get_frame_tree_calls_after_dynamic_insert": counter["calls"],
            "elapsed_ms": round(elapsed_ms, 2),
            "per_evaluate_ms": round(elapsed_ms / max(count, 1), 3),
            "dynamic_frame_visible": frames_after > frames_before,
            "frames_before_insert": frames_before,
            "frames_after_insert": frames_after,
        }
        print(json.dumps(result, ensure_ascii=False))
        return 0
    finally:
        cdp.page.get_frame_tree = original_get_frame_tree
        if driver is not None:
            await driver.close()


async def _run(args: argparse.Namespace) -> int:
    problem = _environment_problem()
    if problem:
        print(f"[未验证] {problem}", file=sys.stderr)
        return 2

    if args.probe_frame_refresh:
        probe_devices = load_devices(1)
        if not probe_devices:
            print(f"[未验证] {DEVICE_DB} 里没有可用设备记录", file=sys.stderr)
            return 2
        return await _probe_frame_refresh(
            device=probe_devices[0]["device"],
            headless=not args.headed,
            timeout_ms=args.timeout_ms,
        )

    devices = load_devices(max(1, args.limit))
    if not devices:
        print(f"[未验证] {DEVICE_DB} 里没有可用设备记录", file=sys.stderr)
        return 2

    injections = ("ruln", "none") if args.injection == "both" else (args.injection,)
    firefox_available = browser_paths.resolve_firefox_path(str(ROOT)) is not None
    headless = not args.headed

    with probe_page_server() as (base_url, request_log):
        url = args.url or f"{base_url}/index.html"
        internal = args.url is None
        print(
            f"对照设备 {len(devices)} 台 × 后端 {len(BACKENDS)} 个 × 注入 {len(injections)} 种，URL={url}",
            file=sys.stderr,
        )
        report: dict[str, Any] = {
            "generatedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
            "url": url,
            "internalProbePage": internal,
            "injection": args.injection,
            "headless": headless,
            "chromeExecutable": browser_paths.resolve_chrome_path(),
            "firefoxAvailable": firefox_available,
            "semantics": {},
            "devices": [],
        }

        if not args.skip_semantics and internal:
            for backend in BACKENDS:
                semantic_run_id = f"semantics-{backend}"
                report["semantics"][backend] = await semantics_check(
                    backend,
                    run_id=semantic_run_id,
                    nav_url=f"{base_url}/semantics.html?run={semantic_run_id}",
                    headless=headless,
                    timeout_ms=args.timeout_ms,
                    firefox_available=firefox_available,
                    request_log=request_log,
                )
                if not args.quiet:
                    print(f"  [语义自检] {backend} 完成", file=sys.stderr)

        for index, entry in enumerate(devices):
            runs: list[Measurement] = []
            for injection in injections:
                for backend in BACKENDS:
                    run_id = f"{backend}-{index}-{injection}"
                    nav_url = f"{url}?run={run_id}" if internal else url
                    measurement = await measure(
                        backend,
                        entry,
                        run_id=run_id,
                        nav_url=nav_url,
                        injection=injection,
                        headless=headless,
                        timeout_ms=args.timeout_ms,
                        firefox_available=firefox_available,
                        request_log=request_log,
                    )
                    runs.append(measurement)
                    if not args.quiet:
                        state = "失败" if measurement.error else "完成"
                        detail = f" — {measurement.error}" if measurement.error else ""
                        print(
                            f"  [{backend:<10}] {entry['label']:<22} injection={injection:<5}"
                            f" {state}{detail}",
                            file=sys.stderr,
                        )
            comparisons: dict[str, Any] = {}
            for injection in injections:
                nd_run = next(
                    (
                        run
                        for run in runs
                        if run.backend == "nodriver" and run.injection == injection
                    ),
                    None,
                )
                pw_run = next(
                    (
                        run
                        for run in runs
                        if run.backend == "playwright" and run.injection == injection
                    ),
                    None,
                )
                comparisons[injection] = compare_device(nd_run, pw_run)
            report["devices"].append(
                {
                    "device": {
                        "label": entry["label"],
                        "mode": entry["mode"],
                        "group": entry["group"],
                        "userAgent": entry["device"].get("userAgent"),
                        "width": entry["device"].get("width"),
                        "height": entry["device"].get("height"),
                        "pixelRatio": entry["device"].get("pixelRatio"),
                    },
                    "runs": [run.as_dict() for run in runs],
                    "comparison": comparisons[injections[0]],
                    "comparisons": comparisons,
                }
            )

    json_path = _resolve_json_path(args.json)
    json_path.parent.mkdir(parents=True, exist_ok=True)
    json_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2, default=str), encoding="utf-8"
    )

    print(render_markdown(report))
    print(f"原始结果：{json_path}")

    all_runs = [run for item in report["devices"] for run in item["runs"]]
    failed = [run for run in all_runs if run["error"]]
    if all_runs and len(failed) == len(all_runs):
        print(
            "[未验证] 所有会话都启动失败，对照没有数据；请检查 Chrome 可执行文件与代理设置。",
            file=sys.stderr,
        )
        return 2
    return 0


def main(argv: list[str] | None = None) -> int:
    """入口：解析参数并跑对照。"""
    args = build_parser().parse_args(argv)
    try:
        return asyncio.run(_run(args))
    except KeyboardInterrupt:
        print("已中断", file=sys.stderr)
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
