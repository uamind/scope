import importlib.util
import json
import os
import shutil
import subprocess
import tempfile
import threading
import time
from http.server import SimpleHTTPRequestHandler
from pathlib import Path
from socketserver import TCPServer

from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parents[1]
import sys

sys.path.insert(0, str(ROOT))

from libs import Ruln, browser_paths

XPI = ROOT / "docs" / "CanvasBlocker@kkapsner.de.xpi"
REPORT_JSON = ROOT / "docs" / "fingerprint_runtime_comparison_raw.json"
REPORT_MD = ROOT / "docs" / "fingerprint_runtime_comparison_report.md"

QQ_UA = (
    "Mozilla/5.0 (Linux; Android 16; K) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/130.0.0.0 Mobile Safari/537.36 "
    "QQ/9.1.35.28850 MQQBrowser/15.3 Mobile Safari/537.36 "
    "V1_AND_SQ_9.1.35_1028_YYB_D"
)
DEVICE = {
    "userAgent": QQ_UA,
    "platform": "Linux aarch64",
    "vendor": "Qualcomm",
    "renderer": "Adreno (TM) 730",
    "width": 393,
    "height": 873,
    "pixelRatio": 2.75,
    "memory": 8,
    "cores": 8,
}

HTML = """<!doctype html><html><head><meta charset='utf-8'><title>fp probe</title></head><body><main id='app'>fp probe</main></body></html>"""
PROBE_JS = r"""
async () => {
  const sha = async (text) => {
    const data = new TextEncoder().encode(String(text));
    const digest = await crypto.subtle.digest('SHA-256', data);
    return Array.from(new Uint8Array(digest)).map(b => b.toString(16).padStart(2, '0')).join('');
  };
  const checksum = (arr, limit = arr.length) => {
    let n = 0;
    for (let i = 0; i < Math.min(arr.length, limit); i += 1) n = (n + ((i + 1) * Number(arr[i] || 0))) % 1000000007;
    return Number(n.toFixed ? n.toFixed(6) : n);
  };

  const canvas = document.createElement('canvas');
  canvas.width = 240; canvas.height = 80;
  const ctx = canvas.getContext('2d');
  ctx.textBaseline = 'top';
  ctx.font = '16px Arial';
  ctx.fillStyle = '#f60'; ctx.fillRect(0, 0, 240, 80);
  ctx.fillStyle = '#069'; ctx.fillText('KunKun CanvasBlocker Probe 123', 7.25, 11.5);
  const dataUrl1 = canvas.toDataURL();
  const dataUrl2 = canvas.toDataURL();
  const imageData = ctx.getImageData(0, 0, 60, 30).data;
  const blobHash = await new Promise((resolve) => canvas.toBlob(async (blob) => resolve(await sha(await blob.text())), 'image/png'));

  let offscreen = null;
  if (typeof OffscreenCanvas !== 'undefined') {
    const oc = new OffscreenCanvas(120, 40);
    const ocx = oc.getContext('2d');
    ocx.font = '14px Arial'; ocx.fillText('Offscreen', 3, 18);
    if (oc.convertToBlob) {
      const b = await oc.convertToBlob({type: 'image/png'});
      offscreen = {blobHash: await sha(await b.text())};
    }
  }

  const glCanvas = document.createElement('canvas');
  glCanvas.width = 64; glCanvas.height = 64;
  const gl = glCanvas.getContext('webgl') || glCanvas.getContext('experimental-webgl');
  let webgl = null;
  if (gl) {
    const ext = gl.getExtension('WEBGL_debug_renderer_info');
    const pixels = new Uint8Array(4 * 8 * 8);
    gl.clearColor(0.25, 0.5, 0.75, 1.0);
    gl.clear(gl.COLOR_BUFFER_BIT);
    gl.readPixels(0, 0, 8, 8, gl.RGBA, gl.UNSIGNED_BYTE, pixels);
    webgl = {
      vendor: gl.getParameter(gl.VENDOR),
      renderer: gl.getParameter(gl.RENDERER),
      unmaskedVendor: ext ? gl.getParameter(ext.UNMASKED_VENDOR_WEBGL) : null,
      unmaskedRenderer: ext ? gl.getParameter(ext.UNMASKED_RENDERER_WEBGL) : null,
      maxTextureSize: gl.getParameter(gl.MAX_TEXTURE_SIZE),
      pixelChecksum: checksum(pixels),
    };
  }

  let audio = null;
  try {
    const AC = window.OfflineAudioContext || window.webkitOfflineAudioContext;
    if (AC) {
      const ac = new AC(1, 4410, 44100);
      const osc = ac.createOscillator();
      const comp = ac.createDynamicsCompressor();
      osc.type = 'triangle'; osc.frequency.value = 1000;
      osc.connect(comp); comp.connect(ac.destination); osc.start(0);
      const buffer = await ac.startRendering();
      const ch = buffer.getChannelData(0);
      audio = {sample0: ch[0], sample100: ch[100], checksum: checksum(ch, 256)};
    }
  } catch (e) { audio = {error: String(e)}; }

  const div = document.createElement('div');
  div.style.cssText = 'position:absolute;left:10px;top:20px;width:120px;height:40px;font:15.5px Arial;';
  div.textContent = 'rect'; document.body.appendChild(div);
  const ri = div.getBoundingClientRect();
  const div2 = document.createElement('div');
  div2.style.cssText = 'position:absolute;left:10.25px;top:20.5px;width:123.4px;height:45.6px;font:15.5px Arial;';
  div2.textContent = 'rect2'; document.body.appendChild(div2);
  const rf = div2.getBoundingClientRect();
  const tm = ctx.measureText('KunKun CanvasBlocker Probe 123');

  let svg = null;
  try {
    const ns = 'http://www.w3.org/2000/svg';
    const s = document.createElementNS(ns, 'svg');
    s.setAttribute('width', '200'); s.setAttribute('height', '80');
    const path = document.createElementNS(ns, 'path');
    path.setAttribute('d', 'M 5 5 C 30 40, 60 40, 95 5');
    const text = document.createElementNS(ns, 'text');
    text.textContent = 'SVG Probe'; text.setAttribute('x', '5'); text.setAttribute('y', '30');
    s.appendChild(path); s.appendChild(text); document.body.appendChild(s);
    const bbox = text.getBBox();
    const p = path.getPointAtLength(10);
    svg = {
      pathLength: path.getTotalLength(),
      pointX: p.x,
      pointY: p.y,
      textLength: text.getComputedTextLength(),
      bboxX: bbox.x,
      bboxWidth: bbox.width,
    };
  } catch (e) { svg = {error: String(e)}; }

  const storage = navigator.storage && navigator.storage.estimate ? await navigator.storage.estimate() : null;

  return {
    navigator: {
      userAgent: navigator.userAgent,
      appVersion: navigator.appVersion,
      platform: navigator.platform,
      vendor: navigator.vendor,
      appCodeName: navigator.appCodeName,
      appName: navigator.appName,
      product: navigator.product,
      webdriver: navigator.webdriver,
      hardwareConcurrency: navigator.hardwareConcurrency,
      deviceMemory: navigator.deviceMemory,
      maxTouchPoints: navigator.maxTouchPoints,
      hasOscpu: 'oscpu' in navigator,
      oscpu: navigator.oscpu,
      hasBuildID: 'buildID' in navigator,
      buildID: navigator.buildID,
      hasMozConnection: 'mozConnection' in navigator,
      hasMozGetUserMedia: 'mozGetUserMedia' in navigator,
      hasUserAgentData: 'userAgentData' in navigator,
    },
    canvas: {
      dataUrlHash: await sha(dataUrl1),
      dataUrlLength: dataUrl1.length,
      stableRepeat: dataUrl1 === dataUrl2,
      imageDataChecksum: checksum(imageData),
      blobHash,
      toDataURLNative: String(HTMLCanvasElement.prototype.toDataURL).includes('[native code]'),
    },
    offscreen,
    webgl,
    audio,
    geometry: {
      integerRect: {x: ri.x, y: ri.y, width: ri.width, height: ri.height, left: ri.left, right: ri.right, top: ri.top, bottom: ri.bottom, consistent: Math.abs((ri.x + ri.width) - ri.right) < 1e-9 && Math.abs((ri.y + ri.height) - ri.bottom) < 1e-9},
      fractionalRect: {x: rf.x, y: rf.y, width: rf.width, height: rf.height, left: rf.left, right: rf.right, top: rf.top, bottom: rf.bottom, consistent: Math.abs((rf.x + rf.width) - rf.right) < 1e-9 && Math.abs((rf.y + rf.height) - rf.bottom) < 1e-9},
    },
    textMetrics: {
      width: tm.width,
      actualBoundingBoxAscent: tm.actualBoundingBoxAscent,
      actualBoundingBoxDescent: tm.actualBoundingBoxDescent,
      actualBoundingBoxLeft: tm.actualBoundingBoxLeft,
      actualBoundingBoxRight: tm.actualBoundingBoxRight,
    },
    svg,
    storage,
  };
}
"""


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *_args):
        pass


def old_module(commit):
    code = subprocess.check_output(
        ["git", "show", f"{commit}:libs/Ruln.py"], cwd=ROOT, text=True
    )
    tmp = Path(tempfile.mkdtemp(prefix="old-ruln-")) / "Ruln_old.py"
    tmp.write_text(code, encoding="utf-8")
    spec = importlib.util.spec_from_file_location(f"Ruln_{commit}", tmp)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def with_server():
    webroot = Path(tempfile.mkdtemp(prefix="fp-web-"))
    (webroot / "index.html").write_text(HTML, encoding="utf-8")
    old_cwd = Path.cwd()
    os.chdir(webroot)
    server = TCPServer(("127.0.0.1", 0), QuietHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    os.chdir(old_cwd)
    return server, f"http://127.0.0.1:{server.server_address[1]}/index.html"


def run_profile(
    playwright, label, url, module=None, canvasblocker=False, user_agent=None
):
    profile = Path(tempfile.mkdtemp(prefix=f"{label}-"))
    if canvasblocker:
        (profile / "extensions").mkdir(parents=True, exist_ok=True)
        shutil.copy2(XPI, profile / "extensions" / "CanvasBlocker@kkapsner.de.xpi")
    prefs = {
        "xpinstall.signatures.required": False,
        "extensions.autoDisableScopes": 0,
        "extensions.enabledScopes": 15,
        "extensions.startupScanScopes": 15,
    }
    launch_kwargs = browser_paths.launch_kwargs(
        browser_paths.resolve_firefox_path(str(ROOT)), headless=True
    )
    executable_path = launch_kwargs.get("executable_path")
    context = playwright.firefox.launch_persistent_context(
        str(profile),
        executable_path=executable_path,
        headless=True,
        firefox_user_prefs=prefs,
        user_agent=user_agent,
        viewport={"width": 393, "height": 873} if user_agent else None,
        device_scale_factor=2.75 if user_agent else None,
        has_touch=True if user_agent else None,
        locale="zh-CN",
    )
    if module is not None:
        script = (
            module.anti_debug_bypass_js()
            + "\n"
            + module.fingerprint_spoof_js(DEVICE, seed="runtime-compare-fixed-seed")
        )
        context.add_init_script(script)
    page = context.new_page()
    errors = []
    page.on("pageerror", lambda exc: errors.append(str(exc)))
    page.goto(url, wait_until="domcontentloaded", timeout=60_000)
    page.wait_for_timeout(5_000 if canvasblocker else 1_000)
    data = page.evaluate(PROBE_JS)
    context.close()
    return {"label": label, "errors": errors, "data": data}


def changed(value, baseline):
    return value != baseline


def get(dct, path):
    cur = dct
    for part in path.split("."):
        if cur is None:
            return None
        cur = cur.get(part)
    return cur


def summarize(results):
    by_label = {r["label"]: r["data"] for r in results}
    baseline = by_label["firefox_baseline"]
    checks = []

    def add(name, label, ok, detail):
        checks.append({"name": name, "label": label, "ok": bool(ok), "detail": detail})

    for label in ["canvasblocker_xpi", "kunkun_old_f5a4f92", "kunkun_current"]:
        data = by_label[label]
        add(
            "canvas.toDataURL changed",
            label,
            changed(
                get(data, "canvas.dataUrlHash"), get(baseline, "canvas.dataUrlHash")
            ),
            get(data, "canvas.dataUrlHash"),
        )
        add(
            "canvas.toDataURL stable",
            label,
            get(data, "canvas.stableRepeat") is True,
            get(data, "canvas.stableRepeat"),
        )
        add(
            "canvas.getImageData changed",
            label,
            changed(
                get(data, "canvas.imageDataChecksum"),
                get(baseline, "canvas.imageDataChecksum"),
            ),
            get(data, "canvas.imageDataChecksum"),
        )
        add(
            "canvas.toBlob changed",
            label,
            changed(get(data, "canvas.blobHash"), get(baseline, "canvas.blobHash")),
            get(data, "canvas.blobHash"),
        )
        add(
            "webgl vendor/renderer non-baseline",
            label,
            (get(data, "webgl.unmaskedVendor"), get(data, "webgl.unmaskedRenderer"))
            != (
                get(baseline, "webgl.unmaskedVendor"),
                get(baseline, "webgl.unmaskedRenderer"),
            ),
            (get(data, "webgl.unmaskedVendor"), get(data, "webgl.unmaskedRenderer")),
        )
        add(
            "webgl.readPixels changed",
            label,
            changed(
                get(data, "webgl.pixelChecksum"), get(baseline, "webgl.pixelChecksum")
            ),
            get(data, "webgl.pixelChecksum"),
        )
        add(
            "audio checksum changed",
            label,
            changed(get(data, "audio.checksum"), get(baseline, "audio.checksum")),
            get(data, "audio.checksum"),
        )
        add(
            "integer DOMRect changed",
            label,
            changed(
                get(data, "geometry.integerRect"), get(baseline, "geometry.integerRect")
            ),
            get(data, "geometry.integerRect"),
        )
        add(
            "fractional DOMRect changed",
            label,
            changed(
                get(data, "geometry.fractionalRect"),
                get(baseline, "geometry.fractionalRect"),
            ),
            get(data, "geometry.fractionalRect"),
        )
        add(
            "DOMRect internally consistent",
            label,
            get(data, "geometry.integerRect.consistent")
            and get(data, "geometry.fractionalRect.consistent"),
            (
                get(data, "geometry.integerRect.consistent"),
                get(data, "geometry.fractionalRect.consistent"),
            ),
        )
        add(
            "TextMetrics changed",
            label,
            changed(get(data, "textMetrics"), get(baseline, "textMetrics")),
            get(data, "textMetrics"),
        )
        add(
            "SVG readout changed",
            label,
            changed(get(data, "svg"), get(baseline, "svg")),
            get(data, "svg"),
        )
    data = by_label["kunkun_current"]
    add(
        "KunKun keeps original QQ UA",
        "kunkun_current",
        get(data, "navigator.userAgent") == QQ_UA,
        get(data, "navigator.userAgent"),
    )
    add(
        "KunKun webdriver false",
        "kunkun_current",
        get(data, "navigator.webdriver") is False,
        get(data, "navigator.webdriver"),
    )
    add(
        "KunKun hides Firefox-only oscpu/buildID for Chromium UA",
        "kunkun_current",
        not get(data, "navigator.hasOscpu") and not get(data, "navigator.hasBuildID"),
        (get(data, "navigator.hasOscpu"), get(data, "navigator.hasBuildID")),
    )
    add(
        "KunKun hides moz* for Chromium UA",
        "kunkun_current",
        not get(data, "navigator.hasMozConnection")
        and not get(data, "navigator.hasMozGetUserMedia"),
        (
            get(data, "navigator.hasMozConnection"),
            get(data, "navigator.hasMozGetUserMedia"),
        ),
    )

    rates = {}
    for label in sorted({c["label"] for c in checks}):
        subset = [c for c in checks if c["label"] == label]
        rates[label] = {
            "passed": sum(1 for c in subset if c["ok"]),
            "total": len(subset),
            "rate": round(sum(1 for c in subset if c["ok"]) / len(subset) * 100, 2),
        }
    return checks, rates


def main():
    server, url = with_server()
    try:
        old = old_module("f5a4f92")
        with sync_playwright() as p:
            results = [
                run_profile(p, "firefox_baseline", url),
                run_profile(p, "canvasblocker_xpi", url, canvasblocker=True),
                run_profile(p, "kunkun_old_f5a4f92", url, module=old, user_agent=QQ_UA),
                run_profile(p, "kunkun_current", url, module=Ruln, user_agent=QQ_UA),
            ]
        checks, rates = summarize(results)
        payload = {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S %z"),
            "url": url,
            "results": results,
            "checks": checks,
            "rates": rates,
        }
        REPORT_JSON.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )

        by_label = {r["label"]: r["data"] for r in results}
        lines = [
            "# Fingerprint runtime comparison report",
            "",
            f"Generated: {payload['generated_at']}",
            "",
            "## Test matrix",
            "",
            "- firefox_baseline: Playwright Firefox without extension or KunKun injection",
            "- canvasblocker_xpi: Playwright Firefox with docs/CanvasBlocker@kkapsner.de.xpi installed in the Firefox profile extensions directory",
            "- kunkun_old_f5a4f92: previous KunKun Ruln.py from commit f5a4f92 injected via context.add_init_script",
            "- kunkun_current: current KunKun Ruln.py injected via context.add_init_script",
            "",
            "## Pass rates",
            "",
        ]
        for label, rate in rates.items():
            lines.append(
                f"- {label}: {rate['passed']}/{rate['total']} = {rate['rate']}%"
            )
        lines += ["", "## Key raw comparisons", ""]
        key_paths = [
            "navigator.userAgent",
            "navigator.webdriver",
            "navigator.hasOscpu",
            "navigator.oscpu",
            "navigator.hasBuildID",
            "navigator.buildID",
            "navigator.hasMozConnection",
            "navigator.hasMozGetUserMedia",
            "canvas.dataUrlHash",
            "canvas.dataUrlLength",
            "canvas.imageDataChecksum",
            "webgl.unmaskedVendor",
            "webgl.unmaskedRenderer",
            "webgl.pixelChecksum",
            "audio.checksum",
            "geometry.integerRect",
            "geometry.fractionalRect",
            "textMetrics",
            "svg",
        ]
        for path in key_paths:
            lines.append(f"### {path}")
            for label in [
                "firefox_baseline",
                "canvasblocker_xpi",
                "kunkun_old_f5a4f92",
                "kunkun_current",
            ]:
                lines.append(
                    f"- {label}: `{json.dumps(get(by_label[label], path), ensure_ascii=False)}`"
                )
            lines.append("")
        lines += ["## Check details", ""]
        for check in checks:
            lines.append(
                f"- [{'PASS' if check['ok'] else 'FAIL'}] {check['label']} :: {check['name']} :: `{json.dumps(check['detail'], ensure_ascii=False)}`"
            )
        REPORT_MD.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(
            json.dumps(
                {"report": str(REPORT_MD), "raw": str(REPORT_JSON), "rates": rates},
                ensure_ascii=False,
                indent=2,
            )
        )
    finally:
        server.shutdown()


if __name__ == "__main__":
    main()
