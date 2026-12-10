#!/usr/bin/env python3
"""Firefox 真机冒烟：`engine=auto` 必须真的落到 firefox/playwright（计划书 §三 F4）。

补的是 v0.5.0 的验证缺口：本机 macOS 没有图形会话，Playwright Firefox 起不来
（计划书 §二：`firefox --version` 能跑，`launch` 却卡在 Juggler 握手 35–75s 后被
SIGKILL）。因此「默认 Firefox」这条主链路只能在**有图形会话的机器上**验证，本脚本
就是那台机器上的唯一入口。

脚本做四件事：

1. **环境体检**：`resolve_firefox_path()` 为空 → 缺 Firefox，退出码 2；
2. **可用性探针**：复用 F1 的 `libs/browser_readiness` 真启动一次 Firefox，
   失败/超时 → 退出码 2（本机属于这一档：无可用的图形会话）；
3. **真跑一次引擎会话**：起一个本地单页 HTTP 服务，构造最简 `TaskSpec`
   （`device.engine=auto`、单次访问 `http://127.0.0.1:PORT/`、停留 1s、无代理、
   无自动化、不落盘），调 `libs.kunkun_engine.session.run_session`；
4. **断言**：`kernel == "firefox"`、`backend == "playwright"`、会话成功
   （等价任务终态 succeeded）、`engine_mismatch == False`。

`--engine firefox` 改成显式选择：计划书 §三 F4 要求 auto 与显式各跑一次，结果一致。

执行环境要求（缺一不可）：

- **macOS**：必须在桌面会话（Aqua 登录会话）里运行。SSH / cron / CI / LaunchAgent
  没有窗口服务器，Playwright Firefox 会卡到超时（§二 实测）。
- **Windows**：交互式桌面会话（不要用无桌面的服务会话）。
- **Linux**：没有 X/Wayland 时用
  `xvfb-run -a -s "-screen 0 1280x1024x24" uv run python scripts/smoke_firefox_auto.py`。
- Firefox 必须能被 Playwright 启动：`uv run playwright install firefox`，
  或设 `KUNKUN_FIREFOX_PATH` 指向可执行文件。

用法：

    uv run python scripts/smoke_firefox_auto.py                    # auto → 期望 kernel=firefox
    uv run python scripts/smoke_firefox_auto.py --engine firefox   # 显式 firefox 对照
    uv run python scripts/smoke_firefox_auto.py --headed           # 看窗口（需真实桌面）
    xvfb-run -a uv run python scripts/smoke_firefox_auto.py        # Linux 无显示器

退出码：

- **0** = 通过（kernel=firefox / backend=playwright / succeeded）；
- **1** = 断言失败（能启动但内核/后端/状态不符，属代码缺陷，需要查）；
- **2** = 环境不可用（缺 Firefox / 启动挂起 / 超时），只说明原因，**不伪造结论**。
"""

from __future__ import annotations

import argparse
import asyncio
import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs import browser_paths, browser_readiness
from libs.device_config import (
    load_device_config,
    normalize_device_record,
    resolve_device_config_file,
)
from libs.kunkun_engine import session as engine_session
from libs.kunkun_engine.context import TaskContext
from libs.kunkun_engine.errors import ErrCode
from libs.kunkun_engine.hooks import TaskHooks
from libs.kunkun_engine.spec import TaskSpec

#: 冒烟页：能打开就够，不需要任何业务元素。
SMOKE_PAGE = (
    "<!doctype html><html lang=\"zh-CN\"><head><meta charset=\"utf-8\">"
    "<title>KunKun Firefox smoke</title></head>"
    "<body><h1 id=\"ok\">ok</h1></body></html>"
)

#: 探针超时：冷启动的桌面机可能超过引擎默认 8s，这里放宽到 15s。
DEFAULT_PROBE_TIMEOUT_SECONDS = 15.0

#: 整个会话的兜底超时（含启动 + 导航 + 停留）：正常几秒到几十秒，超了就是挂住。
DEFAULT_SESSION_TIMEOUT_SECONDS = 120.0

#: 「有可执行文件但起不来」时的可读原因（本机就命中这一档）。
NO_GRAPHICAL_SESSION_HINT = (
    "本机属于「Firefox 可执行文件存在、但 Playwright 起不来」的档：\n"
    "最常见原因是没有可用的图形会话（计划书 §二 实测：本机 macOS 无窗口服务器，\n"
    "headless 启动同样卡在 Juggler 握手直到超时）。请换到能提供图形会话的环境重跑：\n"
    "  - macOS：桌面会话（Aqua 登录）里运行，不要在 SSH / cron / CI / LaunchAgent 里跑\n"
    "  - Windows：交互式桌面会话\n"
    '  - Linux：xvfb-run -a -s "-screen 0 1280x1024x24" uv run python scripts/smoke_firefox_auto.py'
)


class _SmokeHandler(BaseHTTPRequestHandler):
    """只回一张最小页面；访问日志静默，脚本输出只留结论。"""

    def log_message(self, format: str, *args: Any) -> None:
        """静默访问日志（覆写 BaseHTTPRequestHandler 钩子）。"""

    def do_GET(self) -> None:
        """只回一张最小页面（覆写 BaseHTTPRequestHandler 钩子）。"""
        body = SMOKE_PAGE.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def local_page_server() -> Iterator[str]:
    """起本地单页服务，返回 `http://127.0.0.1:PORT/`（端口由内核分配）。"""
    server = ThreadingHTTPServer(("127.0.0.1", 0), _SmokeHandler)
    thread = Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        host, port = server.server_address[0], server.server_address[1]
        yield f"http://{host}:{port}/"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def build_parser() -> argparse.ArgumentParser:
    """命令行参数。"""
    parser = argparse.ArgumentParser(
        description="Firefox 真机冒烟：验证 engine=auto 真的落到 firefox/playwright"
    )
    parser.add_argument(
        "--engine",
        choices=("auto", "firefox"),
        default="auto",
        help="设备内核意图：auto（默认，走 R1 选 Firefox）或 firefox（显式对照）",
    )
    parser.add_argument(
        "--headed",
        action="store_true",
        help="有界面运行（默认 headless；无图形会话时 headed 一定失败）",
    )
    parser.add_argument(
        "--url",
        default=None,
        help="访问目标；默认用脚本自起的本地单页 http://127.0.0.1:PORT/",
    )
    parser.add_argument(
        "--probe-timeout",
        type=float,
        default=None,
        help=f"探针硬超时秒数（默认 {DEFAULT_PROBE_TIMEOUT_SECONDS:g}，"
        f"仍可被 {browser_readiness.PROBE_TIMEOUT_ENV} 覆盖）",
    )
    parser.add_argument(
        "--session-timeout",
        type=float,
        default=DEFAULT_SESSION_TIMEOUT_SECONDS,
        help=f"整个会话的兜底超时秒数（默认 {DEFAULT_SESSION_TIMEOUT_SECONDS:g}）",
    )
    parser.add_argument(
        "--skip-probe",
        action="store_true",
        help="跳过独立探针，直接跑会话（排障用；会话启动超时同样按环境不可用处理）",
    )
    return parser


def firefox_problem() -> str | None:
    """启动前的环境体检：缺 Firefox 时给明确提示，而不是等它超时。"""
    if browser_paths.resolve_firefox_path(ROOT):
        return None
    return (
        "未找到 Firefox 可执行文件（libs.browser_paths.resolve_firefox_path() 返回 None）。\n"
        "本脚本需要真实 Firefox 内核才能验证「默认 Firefox」主链路：\n"
        "  - 执行 uv run playwright install firefox，让 Playwright 缓存里有一份 Firefox\n"
        "  - 或设 KUNKUN_FIREFOX_PATH 指向 Firefox 可执行文件\n"
        "  - macOS 也可安装 Firefox 到 /Applications\n"
        "没有浏览器就没有结论，本脚本不会伪造「通过」。"
    )


def load_smoke_device() -> dict[str, Any] | None:
    """取一台真实设备记录（生产设备库优先；取不到返回 None）。"""
    try:
        config_file = resolve_device_config_file(ROOT, ROOT)
        payload = load_device_config(config_file)
    except (OSError, ValueError) as exc:  # 设备库读不出来只算环境问题，不是缺陷
        print(f"[体检] 设备库不可用：{type(exc).__name__}: {exc}", file=sys.stderr)
        return None

    modes = payload.get("modes") or {}
    for mode in ("wechat", "qq", "browser", "soul"):
        pool = modes.get(mode) or {}
        for group in ("android", "iphone"):
            records = list(pool.get(group) or [])
            if records:
                return normalize_device_record(records[0], mode)
    return None


def build_spec(url: str, *, engine: str, headless: bool) -> TaskSpec:
    """最简 spec：单次访问、停留 1s、无代理、无自动化、不落盘。"""
    return TaskSpec.model_validate(
        {
            "target": {"url": url},
            "scan_mode": "wechat",
            "visits": {"task_count": 1, "scan_count": {"min": 1, "max": 1}},
            "dwell": {"min_seconds": 1, "max_seconds": 1},
            "interval": {"min_seconds": 0, "max_seconds": 0},
            "device": {"engine": engine, "random_device": False},
            "browser": {"headless": headless, "tag": "smoke-firefox"},
            "output": {"report": False, "screenshots": False},
            "automation": {
                "captcha": {"enabled": False},
                "simulate_click": {"enabled": False},
                "auto_reply": {"enabled": False},
            },
        }
    )


def _configure_probe_timeout(value: float | None) -> None:
    """给探针设一个适合冷启动的超时（命令行 > 环境变量 > 脚本默认）。"""
    if value is None:
        os.environ.setdefault(
            browser_readiness.PROBE_TIMEOUT_ENV, str(DEFAULT_PROBE_TIMEOUT_SECONDS)
        )
    else:
        os.environ[browser_readiness.PROBE_TIMEOUT_ENV] = str(value)


async def _run_once(
    spec: TaskSpec, device: dict[str, Any], timeout_seconds: float
) -> engine_session.SessionResult:
    """跑一次引擎会话，带整体兜底超时。"""
    return await asyncio.wait_for(
        engine_session.run_session(
            spec,
            device,
            None,
            TaskContext(),
            TaskHooks.empty(),
        ),
        timeout=timeout_seconds,
    )


def _describe_failure(result: engine_session.SessionResult) -> str:
    """把 SessionResult.error 压成一行（没有错误时说明状态不符）。"""
    error = result.error
    if error is None:
        return "会话 ok=false 但没有携带错误"
    return f"{error.code.value}({error.code.name}): {error.message}"


def main(argv: list[str] | None = None) -> int:
    """入口：体检 → 探针 → 真跑一次会话 → 断言。"""
    args = build_parser().parse_args(argv)
    _configure_probe_timeout(args.probe_timeout)

    print("[体检] Firefox 可执行文件…", file=sys.stderr)
    problem = firefox_problem()
    if problem:
        print(f"[未验证] {problem}", file=sys.stderr)
        return 2
    print(f"  {browser_paths.resolve_firefox_path(ROOT)}", file=sys.stderr)

    if not args.skip_probe:
        timeout = browser_readiness.probe_timeout_seconds()
        print(f"[体检] 真启动探针（硬超时 {timeout:g}s）…", file=sys.stderr)
        readiness = browser_readiness.kernel_ready("firefox")
        if not readiness.ok:
            print(f"[未验证] Firefox 无法启动：{readiness.detail}", file=sys.stderr)
            print(NO_GRAPHICAL_SESSION_HINT, file=sys.stderr)
            return 2
        print(f"  探针通过：{readiness.detail}", file=sys.stderr)

    device = load_smoke_device()
    if device is None:
        print(
            "[未验证] 设备库读不到可用设备记录（js/DeviceDataDecode.json），"
            "无法构建设备指纹；请确认仓库完整。",
            file=sys.stderr,
        )
        return 2

    headless = not args.headed
    with local_page_server() as base_url:
        url = args.url or base_url
        spec = build_spec(url, engine=args.engine, headless=headless)
        print(
            f"[冒烟] engine={args.engine} headless={headless} url={url} "
            f"device={device.get('platform') or 'unknown'}",
            file=sys.stderr,
        )
        started = time.monotonic()
        try:
            result = asyncio.run(_run_once(spec, device, args.session_timeout))
        except TimeoutError:
            print(
                f"[未验证] 会话超过 {args.session_timeout:g}s 未完成"
                "（多半是浏览器启动挂起）。",
                file=sys.stderr,
            )
            print(NO_GRAPHICAL_SESSION_HINT, file=sys.stderr)
            return 2
        except KeyboardInterrupt:
            print("已中断", file=sys.stderr)
            return 130
        elapsed = time.monotonic() - started

    state = "succeeded" if result.ok else "failed"
    print(
        f"[结果] kernel={result.kernel} backend={result.backend} state={state} "
        f"engine_mismatch={result.engine_mismatch} elapsed={elapsed:.1f}s",
        file=sys.stderr,
    )
    if not result.ok:
        print(f"  错误：{_describe_failure(result)}", file=sys.stderr)
        if result.error is not None and result.error.code is ErrCode.BROWSER_LAUNCH_FAILED:
            print(NO_GRAPHICAL_SESSION_HINT, file=sys.stderr)
            return 2

    failures: list[str] = []
    if result.kernel != "firefox":
        failures.append(f"kernel={result.kernel!r}，期望 'firefox'")
    if result.backend != "playwright":
        failures.append(f"backend={result.backend!r}，期望 'playwright'")
    if not result.ok:
        failures.append("会话未成功（等价任务终态不是 succeeded）")
    if result.engine_mismatch:
        failures.append("engine_mismatch=True（auto 路径不应产生内核冲突）")
    if failures:
        print("[失败] 断言未通过：", file=sys.stderr)
        for item in failures:
            print(f"  - {item}", file=sys.stderr)
        return 1

    print(
        f"[通过] engine={args.engine} → kernel=firefox backend=playwright "
        f"state=succeeded（{elapsed:.1f}s）"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
