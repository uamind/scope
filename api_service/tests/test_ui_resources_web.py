"""WebUI 设备 / 代理 / 设置页验收测试（T7）。

覆盖验收口径：

1. 设备页：四模式统计卡（数量 + Android/iPhone 比例 + 版本分布）+ 预演结果表；
   设备池为空（409 device_pool_empty）时给出可行动提示；
2. 代理页：成功（ok/outbound_ip/latency_ms）与失败（409 proxy_unreachable）两态都有下一步提示；
3. 设置页：/config 白名单只读表 + withheld_keys 键名提示、/capabilities 能力开关、
   /tools.json 10 个工具与 stdio 冒烟命令复制；页面文本不得出现 sk- 或绝对路径；
4. 截图落盘运行时目录 docs/design/ui-preview/.runtime/impl-web-resources.png（≥1280×800）；
   已提交基线 docs/design/ui-preview/impl-web-resources.png 只读，测试结束后其 (size, mtime_ns) 必须不变，
   基线仍由 tests/test_ui_visual_baseline.py 校验已提交文件。

浏览器用系统 Chrome（channel="chrome"），没装就 pytest.skip 并写明原因。
API 全部由注入页面的 fetch mock 提供，静态文件仍由真实 uvicorn 托管。
"""

from __future__ import annotations

import asyncio
import json
import re
import socket
import subprocess
import threading
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image

from api_service import storage
from api_service.config import APISettings
from api_service.main import create_app

#: 仓库根目录
REPO_ROOT = Path(__file__).resolve().parents[2]
#: 已提交的 Web 视觉基线：本套件只读（T8 视觉基线按 impl-web-*.png ≥1280×800 复核它）
BASELINE_PATH = REPO_ROOT / "docs" / "design" / "ui-preview" / "impl-web-resources.png"
#: 截图落盘位置：运行时目录（.gitignore 已忽略），跑测试不再改写被跟踪的基线
SCREENSHOT_PATH = BASELINE_PATH.parent / ".runtime" / BASELINE_PATH.name


def baseline_stamp() -> tuple[int, int]:
    """已提交基线的 (字节数, mtime_ns)：跑测试前后必须一字不差。"""
    assert BASELINE_PATH.is_file(), f"缺少已提交基线：{BASELINE_PATH}"
    stat = BASELINE_PATH.stat()
    return stat.st_size, stat.st_mtime_ns


def assert_screenshot_is_runtime_only() -> None:
    """截图目标必须是「不在被跟踪文件集合里」的运行时路径，否则跑测试就会改脏基线。"""
    assert ".runtime" in SCREENSHOT_PATH.parts, f"截图应落运行时目录：{SCREENSHOT_PATH}"
    ignored = subprocess.run(
        ["git", "check-ignore", "-q", str(SCREENSHOT_PATH)],
        cwd=str(REPO_ROOT),
        check=False,
    )
    reason = f"运行时截图路径未被 .gitignore 忽略：{SCREENSHOT_PATH}"
    assert ignored.returncode == 0, reason


#: RFC3339 样例
NOW = "2026-11-24T17:30:00+08:00"

#: 裸色值（Web 端只允许 tokens.css 变量与 app.css 组件类）
BARE_HEX = re.compile(r"#[0-9a-fA-F]{3,8}\b")


class _NoopSupervisor:
    """不启子进程的调度器替身：本测试只需要 /ui 静态托管。"""

    def __init__(self, settings: APISettings) -> None:
        self.settings = settings

    async def start(self) -> None:
        """模拟启动。"""
        return

    async def stop(self) -> None:
        """模拟停止。"""
        return


def free_port() -> int:
    """向内核要一个空闲端口。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def mode_stats(mode: str, android: int, iphone: int, wechat_versions: dict) -> dict:
    """单模式统计样例（DeviceModeStats）。"""
    total = android + iphone
    return {
        "mode": mode,
        "total": total,
        "android": android,
        "iphone": iphone,
        "android_ratio": round(android / total, 4) if total else 0.0,
        "iphone_ratio": round(iphone / total, 4) if total else 0.0,
        "platforms": {"Android": android, "iPhone": iphone},
        "platform_versions": {"14": android} if android else {"17.5": iphone},
        "wechat_versions": wechat_versions,
    }


UA_ANDROID = (
    "Mozilla/5.0 (Linux; Android 14; Pixel 8) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Version/4.0 Chrome/120.0 Mobile Safari/537.36 MicroMessenger/8.0.73"
)
UA_IPHONE = (
    "Mozilla/5.0 (iPhone; CPU iPhone OS 17_5 like Mac OS X) AppleWebKit/605.1.15 "
    "(KHTML, like Gecko) Mobile/15E148 MicroMessenger/8.0.72"
)


def preview_device(index: int, android: bool) -> dict:
    """预演选中的一台设备（PreviewDevice）。"""
    return {
        "id": ("wx-android-0" if android else "wx-iphone-0") + str(index + 1),
        "group": "android" if android else "iphone",
        "user_agent": UA_ANDROID if android else UA_IPHONE,
        "platform": "Android" if android else "iPhone",
        "version": "14" if android else "17.5",
        "width": 393 if android else 390,
        "height": 852 if android else 844,
        "pixel_ratio": 2.75 if android else 3.0,
    }


def build_scenario() -> dict:
    """设备/代理/设置三页共用的 mock 数据。"""
    tools = []
    names = [
        ("task_create", "创建扫码任务", ["spec", "idempotency_key"]),
        ("task_preview", "预演执行计划", ["spec"]),
        ("task_get", "查询任务详情", ["task_id"]),
        ("task_list", "任务列表", ["status", "tag", "limit", "cursor"]),
        ("task_cancel", "取消任务", ["task_id"]),
        ("task_retry", "重试任务", ["task_id"]),
        ("task_results", "任务结果最小集", ["task_id", "limit", "cursor"]),
        ("devices_stats", "设备池统计", ["mode", "include"]),
        ("proxies_test", "代理连通性测试", ["endpoint", "target_url"]),
        ("config_get", "脱敏配置视图", []),
    ]
    for name, title, params in names:
        properties = {key: {"type": "string"} for key in params}
        tools.append(
            {
                "name": name,
                "title": title,
                "description": title + "：示例工具说明。",
                "inputSchema": {
                    "type": "object",
                    "properties": properties,
                    "required": params[:1],
                },
                "annotations": {"readOnlyHint": title in {"任务列表", "设备池统计", "脱敏配置视图"}},
            }
        )
    return {
        "devicesStats": {
            "modes": [
                mode_stats("wechat", 40, 21, {"8.0.73": 30, "8.0.72": 20}),
                mode_stats("browser", 90, 30, {}),
                mode_stats("qq", 25, 20, {}),
                mode_stats("soul", 6, 12, {}),
            ],
            "total_devices": 244,
            "android": 161,
            "iphone": 83,
            "android_ratio": 0.6598,
            "iphone_ratio": 0.3402,
            "include_ua": False,
            "ua_total": None,
            "ua_returned": None,
            "ua_truncated": False,
            "devices": None,
            "source_file": "DeviceDataEncode.json",
            "checked_at": NOW,
        },
        "emptyPool": {
            "message": "设备池为空，无法提供设备统计",
            "data": {
                "mode": None,
                "detail": "所选模式的 android + iphone 设备数均为 0",
                "hint": "先导入设备库，或改用有设备的模式",
            },
        },
        "preview": {
            "scan_mode": "wechat",
            "task_count": 4,
            "android_count": 2,
            "iphone_count": 2,
            "android_ratio": 0.5,
            "devices": [
                preview_device(0, True),
                preview_device(1, False),
                preview_device(2, True),
                preview_device(3, False),
            ],
            "pool": {"android": 61, "iphone": 27},
            "random_state_preserved": True,
            "checked_at": NOW,
        },
        "proxySuccess": {
            "ok": True,
            "endpoint": "1.2.3.4:1080",
            "kind": "socks5",
            "target_url": "https://example.com/landing",
            "connected": True,
            "outbound_ip": "203.0.113.7",
            "latency_ms": 182,
            "error": None,
            "warnings": ["目标域名未在回调白名单内，仅验证出口"],
            "checked_at": NOW,
        },
        "proxyFailure": {
            "code": 409,
            "message": "代理连通性测试失败",
            "err_code": "proxy_unreachable",
            "hint": "请确认代理可用、目标域名已加白，或先用无代理任务验证目标本身可达",
            "data": {
                "ok": False,
                "endpoint": "1.2.3.4:1080",
                "kind": "socks5",
                "target_url": "https://example.com/landing",
                "connected": False,
                "outbound_ip": None,
                "latency_ms": 1500,
                "error": "connect timeout",
                "warnings": [],
                "checked_at": NOW,
            },
        },
        "config": {
            "settings": {
                "scan_mode": "wechat",
                "task_count": 3,
                "scan_count_min": 1,
                "scan_count_max": 3,
                "android_ratio": 0.5,
                "net_type_wifi": True,
                "no_proxy": False,
                "enable_net_type": True,
                "no_edit_wechat_version": False,
                "captcha_enabled": True,
                "captcha_rate": 1.0,
                "simulate_click_enabled": True,
            },
            "settings_available": True,
            "settings_source": "setting.ini",
            "withheld_keys": ["proxyUrl", "visionKey", "firefoxPath"],
            "service": {
                "api_version": "1",
                "api_prefix": "/api/v1",
                "host": "127.0.0.1",
                "port": 8787,
                "max_concurrency": 2,
                "token_concurrency": 1,
                "queue_size": 100,
                "rate_limit_per_minute": 60,
                "allow_remote": False,
                "allow_private_targets": False,
                "cors_origins": [],
                "debug": False,
            },
            "redacted": True,
            "warnings": [],
            "checked_at": NOW,
        },
        "capabilities": {
            "api_version": "1",
            "app_name": "SCOPE",
            "app_version": "2.7.0",
            "package_version": "0.4.0",
            "scopes": ["read", "tasks:read", "tasks:write", "devices:read", "proxies:test", "config:read", "admin"],
            "scan_modes": ["wechat", "browser", "qq", "soul"],
            "browser_engines": ["auto", "chromium", "firefox"],
            "task_states": ["queued", "running", "succeeded", "failed", "cancelled", "timed_out", "interrupted"],
            "limits": {
                "max_task_count": 20,
                "max_scan_count": 20,
                "max_target_urls": 10,
                "min_timeout_seconds": 60,
                "max_timeout_seconds": 3600,
                "max_vision_calls": 200,
                "max_concurrency": 2,
                "token_concurrency": 1,
                "queue_size": 100,
                "rate_limit_per_minute": 60,
            },
            "feature_flags": {
                "tasks": True,
                "events_sse": True,
                "webhook": True,
                "results": True,
                "artifacts": True,
                "resources": True,
                "mcp": True,
                "preview": True,
                "dry_run": True,
            },
            "deprecations": [],
        },
        "tools": {"tools": tools},
    }


#: 注入页面的 fetch mock（记录调用；支持 devicesEmpty / proxyFail 两个开关）
MOCK_TEMPLATE = r"""
(() => {
  const SCENARIO = __SCENARIO__;
  const calls = [];
  const state = { devicesEmpty: false, proxyFail: false };
  window.localStorage.setItem('kunkun.api.token', 'kk_resources_web_test');
  window.__mock = { calls: calls, state: state };

  function envelope(data, status, errCode, message) {
    const code = status && status !== 200 ? status : 0;
    return new Response(
      JSON.stringify({
        code: code,
        message: message || (code ? 'error' : 'ok'),
        err_code: code ? (errCode || 'internal_error') : null,
        data: data,
        request_id: 'req_mock',
      }),
      { status: status || 200, headers: { 'content-type': 'application/json' } }
    );
  }

  window.fetch = async function (input, init) {
    const url = String(typeof input === 'string' ? input : input.url);
    const method = (init && init.method) || 'GET';
    const parts = url.split('?');
    const path = parts[0].replace(location.origin, '');
    const query = parts.length > 1 ? parts[1] : '';
    const rawBody = init && init.body ? String(init.body) : '';
    calls.push({ method: method, path: path, query: query, body: rawBody });

    if (path === '/healthz') {
      return envelope({ ready: true, app_version: '2.7.0', api_version: '1', queue_depth: 0, running_tasks: 0 });
    }
    if (path === '/api/v1/capabilities') return envelope(SCENARIO.capabilities);
    if (path === '/api/v1/config') return envelope(SCENARIO.config);
    if (path === '/api/v1/tools.json') return envelope(SCENARIO.tools);
    if (path === '/api/v1/devices/stats') {
      if (state.devicesEmpty) {
        return envelope(SCENARIO.emptyPool.data, 409, 'device_pool_empty', SCENARIO.emptyPool.message);
      }
      return envelope(SCENARIO.devicesStats);
    }
    if (path === '/api/v1/devices/preview' && method === 'POST') {
      return envelope(SCENARIO.preview);
    }
    if (path === '/api/v1/proxies/test' && method === 'POST') {
      if (state.proxyFail) {
        return envelope(SCENARIO.proxyFailure.data, 409, 'proxy_unreachable', SCENARIO.proxyFailure.message);
      }
      return envelope(SCENARIO.proxySuccess);
    }
    return envelope({}, 404, 'not_found', '未 mock 的接口');
  };
})();
"""


def build_mock_script() -> str:
    """把场景渲染进 mock 脚本。"""
    return MOCK_TEMPLATE.replace("__SCENARIO__", json.dumps(build_scenario(), ensure_ascii=False))


def _serve(server: Any) -> None:
    """在独立线程里跑 uvicorn.Server，并显式收尾自己创建的 loop（计划书 §三 F2）。

    不用 ``threading.Thread(target=server.run)``：那会把 loop 的生命周期交给
    ``uvicorn.Server.run()`` 内部的 ``asyncio.run``，收尾是否 cancel 得干净取决于
    uvicorn 与 Python 的版本组合。这里由夹具自己持有 loop：serve() 返回后先 cancel 全部
    未完成任务并 gather 掉，再 shutdown_asyncgens() / shutdown_default_executor()，
    最后才 close()——收尾顺序确定，不依赖上游实现，也就不会在已关闭的 loop 上留下回调
    （``RuntimeError: Event loop is closed`` 打到 stderr）。"""

    loop = asyncio.new_event_loop()
    asyncio.set_event_loop(loop)
    try:
        loop.run_until_complete(server.serve())
    finally:
        pending = [task for task in asyncio.all_tasks(loop) if not task.done()]
        for task in pending:
            task.cancel()
        loop.run_until_complete(asyncio.gather(*pending, return_exceptions=True))
        loop.run_until_complete(loop.shutdown_asyncgens())
        # 与 asyncio.run 的收尾顺序对齐：默认线程池也要收，否则它会在 loop.close() 后
        # 继续存活（旧实现走 asyncio.run，本来就会关它）。
        loop.run_until_complete(loop.shutdown_default_executor())
        loop.close()
        asyncio.set_event_loop(None)


@pytest.fixture(scope="module")
def live_server(tmp_path_factory: pytest.TempPathFactory) -> Iterator[str]:
    """真实 uvicorn（随机端口 + 临时数据目录）：只提供 /ui 静态文件。"""
    import uvicorn

    tmp = tmp_path_factory.mktemp("ui-resources-web")
    settings = APISettings(data_dir=tmp / "api", runtime_dir=tmp)
    application = create_app(settings, supervisor_factory=_NoopSupervisor)
    port = free_port()
    server = uvicorn.Server(
        uvicorn.Config(
            application,
            host="127.0.0.1",
            port=port,
            log_level="warning",
            access_log=False,
            lifespan="on",
        )
    )
    thread = threading.Thread(target=_serve, args=(server,), name="kunkun-ui-resources-smoke", daemon=True)
    thread.start()
    base_url = "http://127.0.0.1:" + str(port)
    deadline = time.monotonic() + 20.0
    ready = False
    while time.monotonic() < deadline:
        try:
            if httpx.get(base_url + "/ui/js/views/devices.js", timeout=0.5).status_code == 200:
                ready = True
                break
        except httpx.HTTPError:
            time.sleep(0.05)
    if not ready:
        server.should_exit = True
        thread.join(timeout=10)
        pytest.fail("uvicorn 20s 内未就绪：" + base_url + "/ui/")
    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=10)
        storage.close_connections()


@pytest.fixture(scope="module")
def chrome(live_server: str):
    """系统 Chrome（channel=chrome）一个 module 一个浏览器；没装就 skip。"""
    try:
        from playwright.sync_api import sync_playwright
    except ModuleNotFoundError as exc:  # pragma: no cover - 依赖缺失时的显式跳过
        pytest.skip("未安装 playwright（" + str(exc) + "），跳过 WebUI 资源页冒烟")
    with sync_playwright() as playwright:
        try:
            browser = playwright.chromium.launch(channel="chrome", headless=True)
        except Exception as exc:  # noqa: BLE001 - 系统 Chrome 缺失/不可启动都按跳过处理
            pytest.skip("未安装系统 Chrome（channel=chrome），跳过 WebUI 资源页冒烟：" + str(exc))
        try:
            yield browser
        finally:
            browser.close()


@pytest.fixture
def resources_page(chrome: Any, live_server: str):
    """按路由开页面：注入 mock + token，落到 #/devices、#/proxies 或 #/settings。"""
    opened: list[Any] = []

    def factory(route: str = "devices") -> Any:
        page = chrome.new_page(viewport={"width": 1440, "height": 900})
        page.context.grant_permissions(["clipboard-write", "clipboard-read"])
        page.add_init_script(build_mock_script())
        page.goto(live_server + "/ui/#/" + route, wait_until="load")
        page.wait_for_selector("[data-view='" + route + "']", timeout=15000)
        opened.append(page)
        return page

    try:
        yield factory
    finally:
        for page in opened:
            page.close()


def mock_calls(page: Any) -> list[dict]:
    """读取页面里记录的 mock 调用。"""
    return page.evaluate("() => window.__mock.calls")


# --------------------------------------------------------------------------- #
# 1. 设备页：四模式统计 + 预演（并落盘截图）
# --------------------------------------------------------------------------- #


def test_devices_stats_and_preview_with_screenshot(resources_page) -> None:
    """四模式统计卡齐全，预演渲染设备表；截图落盘。"""
    page = resources_page("devices")
    page.wait_for_selector('[data-role="mode-card"]', timeout=15000)
    cards = page.locator('[data-role="mode-card"]')
    assert cards.count() == 4
    all_text = page.locator('[data-role="mode-cards"]').inner_text()
    for label in ("微信 wechat", "浏览器 browser", "QQ qq", "Soul soul"):
        assert label in all_text
    assert "61 台" in all_text
    assert "8.0.73" in all_text
    assert page.locator('[data-testid="stats-total"]').inner_text() == "设备 244"
    assert "Android 161" in page.locator('[data-testid="stats-android"]').inner_text()
    assert "iPhone 83" in page.locator('[data-testid="stats-iphone"]').inner_text()
    assert "DeviceDataEncode.json" in page.locator('[data-testid="stats-meta"]').inner_text()

    # 预演：4 轮 / 50% Android
    page.fill('[data-testid="preview-count"]', "4")
    page.fill('[data-testid="preview-ratio"]', "50")
    page.click('[data-testid="run-preview"]')
    page.wait_for_selector('[data-testid="preview-result"]:not([hidden])', timeout=15000)

    preview_calls = [
        call for call in mock_calls(page) if call["method"] == "POST" and call["path"] == "/api/v1/devices/preview"
    ]
    assert len(preview_calls) == 1
    body = json.loads(preview_calls[0]["body"])
    assert body["scan_mode"] == "wechat"
    assert body["task_count"] == 4
    assert body["android_ratio"] == 0.5

    badges = page.locator('[data-testid="preview-badges"]').inner_text()
    assert "4 轮" in badges
    assert "Android 2 台" in badges
    assert "iPhone 2 台" in badges
    rows = page.locator('[data-testid="preview-rows"] tr[data-device-id]')
    assert rows.count() == 4
    first = rows.nth(0)
    first_text = first.inner_text()
    assert "wx-android-01" in first_text
    assert "Android" in first_text and "393×852@2.75" in first_text
    assert "MicroMessenger" in first.locator("td").nth(5).get_attribute("title")
    assert "wx-iphone-02" in rows.nth(1).inner_text()

    # 截图：四模式卡 + 预演结果
    assert_screenshot_is_runtime_only()
    baseline_before = baseline_stamp()
    SCREENSHOT_PATH.parent.mkdir(parents=True, exist_ok=True)
    page.screenshot(path=str(SCREENSHOT_PATH), full_page=True)
    assert SCREENSHOT_PATH.is_file() and SCREENSHOT_PATH.stat().st_size > 0
    with Image.open(SCREENSHOT_PATH) as image:
        assert image.width >= 1280
        assert image.height >= 800
    # 防回归：写盘不得碰已提交基线（否则跑完测试 git 工作区变脏、基线被悄悄替换）
    assert baseline_stamp() == baseline_before, "测试写盘污染了已提交的视觉基线"


# --------------------------------------------------------------------------- #
# 2. 设备页：空池 409 的可行动提示
# --------------------------------------------------------------------------- #


def test_devices_empty_pool_shows_actionable_hint(resources_page) -> None:
    """409 device_pool_empty：给出错误码、原因与下一步，而不是空表格。"""
    page = resources_page("devices")
    page.evaluate("() => { window.__mock.state.devicesEmpty = true; }")
    page.click('[data-testid="refresh-stats"]')
    page.wait_for_selector('[data-testid="empty-state"]:not([hidden])', timeout=15000)

    title = page.locator('[data-role="empty-title"]').inner_text()
    hint = page.locator('[data-testid="empty-hint"]').inner_text()
    assert "409" in title and "device_pool_empty" in title
    assert "设备池" in hint
    assert page.locator('[data-role="mode-card"]').count() == 0


# --------------------------------------------------------------------------- #
# 3. 代理页：成功与失败两态
# --------------------------------------------------------------------------- #


def test_proxies_success_and_failure_states(resources_page) -> None:
    """成功展示出口 IP 与延迟；失败（409）展示结构化错误 + 下一步提示。"""
    page = resources_page("proxies")
    page.fill('[data-testid="proxy-endpoint"]', "socks5://1.2.3.4:1080")
    page.fill('[data-testid="proxy-target"]', "https://example.com/landing")
    page.click('[data-testid="run-proxy-test"]')
    page.wait_for_selector('[data-testid="proxy-result"]:not([hidden])', timeout=15000)
    page.wait_for_function(
        "() => document.querySelector('[data-testid=proxy-badge]').getAttribute('data-status') === 'ok'"
    )
    assert "连通" in page.locator('[data-testid="proxy-badge"]').inner_text()
    assert page.locator('[data-testid="proxy-ip"]').inner_text() == "203.0.113.7"
    assert page.locator('[data-testid="proxy-latency"]').inner_text() == "182 ms"
    assert page.locator('[data-testid="proxy-endpoint-text"]').inner_text() == "1.2.3.4:1080"
    assert "socks5" in page.locator('[data-testid="proxy-kind"]').inner_text()

    proxy_calls = [
        call for call in mock_calls(page) if call["method"] == "POST" and call["path"] == "/api/v1/proxies/test"
    ]
    assert len(proxy_calls) == 1
    body = json.loads(proxy_calls[0]["body"])
    assert body["endpoint"] == "socks5://1.2.3.4:1080"
    assert body["target_url"] == "https://example.com/landing"

    # 切到失败态：409 proxy_unreachable，仍渲染结构化结果 + 下一步
    page.evaluate("() => { window.__mock.state.proxyFail = true; }")
    page.click('[data-testid="run-proxy-test"]')
    page.wait_for_function(
        "() => document.querySelector('[data-testid=proxy-badge]').getAttribute('data-status') === 'fail'"
    )
    assert "不可用" in page.locator('[data-testid="proxy-badge"]').inner_text()
    error_text = page.locator('[data-testid="proxy-error"]').inner_text()
    assert "connect timeout" in error_text
    assert page.locator('[data-testid="proxy-latency"]').inner_text() == "1500 ms"
    hint = page.locator('[data-testid="proxy-hint"]').inner_text()
    assert "下一步" in hint
    assert "代理" in hint
    assert page.locator('[data-testid="proxy-hint"]').get_attribute("data-err-code") == "proxy_unreachable"


# --------------------------------------------------------------------------- #
# 4. 设置页：只读配置 + 能力开关 + 10 个工具 + stdio 复制
# --------------------------------------------------------------------------- #


def test_settings_readonly_config_flags_tools(resources_page) -> None:
    """配置白名单只读、脱敏键只显示键名、能力开关、10 个工具与复制命令；无敏感串。"""
    page = resources_page("settings")
    page.wait_for_selector('[data-testid="settings-rows"] tr[data-setting]', timeout=15000)

    setting_rows = page.locator('[data-testid="settings-rows"] tr[data-setting]')
    assert setting_rows.count() == 12
    rows_text = page.locator('[data-testid="settings-rows"]').inner_text()
    assert "scan_mode" in rows_text
    assert "wechat" in rows_text
    assert "是" in rows_text

    withheld = page.locator('[data-testid="withheld"]').inner_text()
    assert "proxyUrl" in withheld and "visionKey" in withheld and "firefoxPath" in withheld
    assert "已脱敏" in withheld

    service_text = page.locator('[data-testid="service-grid"]').inner_text()
    assert "API 版本" in service_text and "监听端口" in service_text and "8787" in service_text

    page.wait_for_selector("[data-flag]", timeout=15000)
    assert page.locator("[data-flag]").count() == 9
    assert page.locator("[data-flag='tasks'] .badge--ok").count() == 1
    assert "app 2.7.0" in page.locator('[data-testid="versions"]').inner_text()

    page.wait_for_selector("[data-tool]", timeout=15000)
    # 本用例用自带 mock 的 10 个工具（真实 tools.json 现在是 18 个，页面动态渲染）
    assert page.locator("[data-tool]").count() == 10
    assert page.locator('[data-testid="tool-count"]').inner_text() == "10 个工具"
    tools_text = page.locator('[data-testid="tool-list"]').inner_text()
    assert "task_create" in tools_text and "proxies_test" in tools_text
    # 明细在折叠的 details 里：展开一台工具看参数清单（含必填星号）
    first_tool = page.locator('[data-tool="task_create"]')
    assert "参数：" in first_tool.evaluate("el => el.textContent")
    first_tool.locator("summary").click()
    assert "spec*" in first_tool.inner_text()

    command = page.locator('[data-testid="stdio-command"]').inner_text()
    assert command == "uv run python -m api_service.mcp_server"

    # 复制：权限已授予，应写进剪贴板并给出提示
    page.click('[data-testid="copy-stdio"]')
    page.wait_for_selector('[data-testid="copy-notice"]:not([hidden])', timeout=10000)
    assert "复制" in page.locator('[data-testid="copy-notice"]').inner_text()
    clipboard = page.evaluate("() => navigator.clipboard.readText()")
    assert clipboard == "uv run python -m api_service.mcp_server"

    # 无敏感串：页面文本不得出现 Key 前缀或绝对路径
    body_text = page.locator("body").inner_text()
    assert "sk-" not in body_text
    assert "/Users/" not in body_text
    assert "/private/" not in body_text


# --------------------------------------------------------------------------- #
# 5. 静态资源：三份视图由 /ui 托管且无裸色值
# --------------------------------------------------------------------------- #


def test_resources_views_assets_served(tmp_path: Path) -> None:
    """devices.js / proxies.js / settings.js 走 /ui 可下载，且不含裸 hex。"""
    settings = APISettings(data_dir=tmp_path / "api", runtime_dir=tmp_path)
    application = create_app(settings, supervisor_factory=_NoopSupervisor)
    try:
        with TestClient(application, raise_server_exceptions=False) as client:
            responses = {
                name: client.get("/ui/js/views/" + name + ".js")
                for name in ("devices", "proxies", "settings")
            }
    finally:
        storage.close_connections()
    for name, response in responses.items():
        assert response.status_code == 200, name
        assert "javascript" in response.headers["content-type"]
        assert "export function mount" in response.text
        assert BARE_HEX.search(response.text) is None, name + " 出现裸色值"
