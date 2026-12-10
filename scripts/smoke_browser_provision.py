#!/usr/bin/env python3
"""浏览器供给三平台冒烟（计划书 §13.1 / T13）。

一句话：在这台机器上按**产品的真实路径**验证「探测 →（可选）安装 → 真启动 →
（可选）一次最小任务」，并把结论写进 `docs/reports/browser-provision-smoke.md`。

为什么要有这个脚本（不要用单测代替）：

- 单测用假目录树与假探针，证明的是「代码按设计走」；本脚本证明的是「这台机器、
  这个平台、这个浏览器真的能起来」。计划书 §十四 R12 把「三平台各跑一次」列为
  发版门禁，本脚本就是那三次运行的唯一入口。
- 因此脚本**绝不伪造结论**：缺浏览器、探针起不来、装不上，都如实记成「未验证」并
  给出可直接执行的命令；只有真的启动（或真的跑完一次会话）才退出 0。

四步（`--engine chromium|firefox|all`，默认 `chromium`）：

1. **探测**：`api.status()` 走闸门①-⑥，打印候选全表、选中项与「为什么没有」；
2. **安装**（`--install`，可选）：`install.install()` 按随包 lock 表从官方源下载
   （`--offline-dir` 可离线）；缺表 / 平台不支持 / 网络失败记「环境不可用」；
3. **真启动探针**（默认执行）：与 `/healthz`、`--browser-setup` 同一份实现
   （`cli.default_prober` → `browser_readiness` 的硬超时启动），拉起**选中的那个
   可执行文件**，headless 启动后立即关闭；`--skip-probe` 只做探测，退出码记 2
   （未验证，不等于通过）；
4. **最小任务**（`--task`，可选）：起本地单页 HTTP 服务，用最简 `TaskSpec` 走
   `libs.kunkun_engine.session.run_session`，断言内核与 `--engine` 一致、且
   `engine_mismatch=False`（计划书 §4.6 的内核审计）——这是「能起来」之上的
   端到端证据。

退出码（与 `scripts/smoke_firefox_auto.py` 同口径）：

- **0 = 通过**：每个请求的引擎都发生了**真实的启动验证**（`probe` 通过，或
  `--task` 的会话通过且内核一致），且没有任何断言失败。**纯净机
  `detect=unavailable` → `--install` → 装好后再探测**是正常路径：装上并真的启动
  成功就记通过，不需要一开始就有浏览器（这正是 AC-2「干净机一键可用」的口径）；
- **1 = 断言失败**：产品行为与契约不符（选中路径不存在、装完清单没登记、会话用了
  别的内核…）——这一档**要查代码**，不是环境问题；
- **2 = 环境不可用**：缺浏览器 / 探针起不来（无图形会话、缺系统库）/ 版本矩阵表
  缺失 / 下载失败 / 回滚模式开启 / **没有发生任何启动验证**（`--skip-probe`、只装不验、
  全 skipped）。**没有结论**，只给原因与命令。

用法：

    uv run python scripts/smoke_browser_provision.py --engine chromium --json
    uv run python scripts/smoke_browser_provision.py --engine all
    uv run python scripts/smoke_browser_provision.py --engine firefox --install
    uv run python scripts/smoke_browser_provision.py --engine chromium --task
    xvfb-run -a uv run python scripts/smoke_browser_provision.py --engine chromium

平台注意（计划书 §十四 R12 / 本仓既有实测）：

- **macOS**：Playwright Firefox 需要桌面会话（SSH / cron 里会卡在 Juggler 握手直到
  超时）；Chromium 不受此限。
- **Windows**：交互式桌面会话；无桌面的服务会话里 Firefox 起不来（记 2）。
- **Linux**：没有 X/Wayland 时套 `xvfb-run -a`；缺 `libnss3` 等系统库时探针会给出
  原因，按发行版装或 `uv run playwright install-deps`。

报告：默认写 `docs/reports/browser-provision-smoke.md`（`--report PATH` 覆盖，
`--no-report` 关闭）。「三平台记录」表按 `平台/架构/引擎口径` upsert，其余平台的
行原样保留；「最近一次运行」每次覆盖。**这份文件是生成的**，要写分析请改计划书或
CHANGELOG。

本脚本是开发/CI 工具：不进 `PACKAGED_DATA_DIRS`，也不在打包入口里（发行物只带
`mainbo.py`）。
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.browser_provision import api, cli, legacy  # noqa: E402
from libs.browser_provision import errors as errors_mod  # noqa: E402
from libs.browser_provision import install as install_mod  # noqa: E402
from libs.browser_provision import lock as lock_mod  # noqa: E402
from libs.browser_provision import manifest as manifest_mod  # noqa: E402
from libs.browser_provision import types as bp  # noqa: E402

# ---------------------------------------------------------------- 退出码 / 状态

EXIT_PASS: int = 0
EXIT_FAILED: int = 1
EXIT_UNAVAILABLE: int = 2

STATUS_PASS: str = "pass"
STATUS_FAIL: str = "fail"
STATUS_UNAVAILABLE: str = "unavailable"
STATUS_SKIPPED: str = "skipped"

#: 真正「拉起过浏览器」的步骤：只有它们通过，一次运行才算「验证过」（§13.1）。
#: 没有它们通过时，引擎一律按「未验证」（unavailable）处理——哪怕 install 成功：
#: 装上 ≠ 能跑，这也是 §13.1 要求「真启动探针」而不是只看文件存在的原因。
LAUNCH_STEPS: frozenset = frozenset({"probe", "task"})

#: 只在这些错误码上把会话失败归为「环境不可用」（起不来 / 超时）；
#: 其余错误码（invalid_spec / device_pool_empty / internal_error…）都是产品断言失败。
ENVIRONMENT_ERROR_CODES: frozenset = frozenset({"browser_launch_failed", "task_timeout"})

ENGINE_CHOICES: tuple = ("chromium", "firefox", "all")

#: 默认报告路径（相对仓库根；写作用域见任务 t13）。
DEFAULT_REPORT: Path = Path("docs/reports/browser-provision-smoke.md")

#: 报告里保留其它平台记录的标记（只 upsert 本机这一行）。
ROWS_START: str = "<!-- smoke:rows:start -->"
ROWS_END: str = "<!-- smoke:rows:end -->"

#: 冒烟页（能打开就够，与 scripts/smoke_firefox_auto.py 同一份页面）。
SMOKE_PAGE: str = (
    '<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
    "<title>KunKun provision smoke</title></head>"
    '<body><h1 id="ok">ok</h1></body></html>'
)

#: 最小任务的兜底超时（含启动 + 导航 + 停留）：正常几秒到几十秒，超了就是挂住。
DEFAULT_SESSION_TIMEOUT_SECONDS: float = 180.0

NO_GRAPHICAL_SESSION_HINT: str = (
    "「有可执行文件但起不来」最常见的原因（计划书 §二 实测 / §十四 R9）：\n"
    "  - 没有可用的图形会话：macOS 用桌面会话（不要 SSH/cron/LaunchAgent），\n"
    "    Windows 用交互式桌面会话，Linux 套 xvfb-run -a\n"
    "  - Linux 缺系统库（libnss3/libatk/libgbm…）：按发行版安装，或\n"
    "    uv run playwright install-deps\n"
)


# ---------------------------------------------------------------- 数据结构


@dataclass
class Step:
    """一个冒烟步骤的结果（status 取 pass / fail / unavailable / skipped）。"""

    name: str
    status: str
    detail: str = ""
    data: dict = field(default_factory=dict)

    def as_dict(self) -> dict:
        payload = {"step": self.name, "status": self.status, "detail": self.detail}
        if self.data:
            payload["data"] = self.data
        return payload


@dataclass
class EngineReport:
    """一个引擎一次冒烟的全部步骤与建议命令。"""

    engine: str
    steps: list = field(default_factory=list)
    commands: list = field(default_factory=list)

    @property
    def status(self) -> str:
        """本引擎的判定：**fail 优先 → 真实启动验证通过 → 未验证**。

        三条规则（顺序即优先级）：

        1. 任何一步 `fail` → `fail`：产品行为与契约不符，不该被「别的步骤通过」掩盖；
        2. 任一 `LAUNCH_STEPS`（`probe` / `task`）`pass` → `pass`：
           「真的把浏览器拉起来过」就是本脚本要的验证（§13.1）；
        3. 否则 `unavailable`：没有发生启动验证（`--skip-probe`、只装不验、
           全 skipped、空列表）——**未验证不是通过**。

        为什么 `unavailable` 不参与第 2 条之前的短路（Linux 真机踩过的坑）：

        - 纯净机上 `detect=unavailable` 是 `--install` 的**正常触发条件**（本机没有
          浏览器 → 走托管安装），它描述的是「探测阶段没找到」，不是「这台机器不可用」；
        - 如果「任一步 unavailable 就整引擎 unavailable」，detect 的这一条会把紧随其后的
          `install / detect-after-install / probe / task` 全 pass 淹没，AC-2 的
          「干净机下载 → 探针 → 跑一次任务」永远记成 exit=2，与「记录真实结论」的目的相反；
        - 反过来，只要没有 launch 验证兜住，unavailable 依然成立（规则 3）。
        """
        statuses = {step.status for step in self.steps}
        if STATUS_FAIL in statuses:
            return STATUS_FAIL
        verified = any(
            step.name in LAUNCH_STEPS and step.status == STATUS_PASS for step in self.steps
        )
        if verified:
            return STATUS_PASS
        # 没有 launch 验证：unavailable 成立；全 skipped / 空列表同样算未验证。
        return STATUS_UNAVAILABLE

    def as_dict(self) -> dict:
        return {
            "engine": self.engine,
            "status": self.status,
            "steps": [step.as_dict() for step in self.steps],
            "commands": list(self.commands),
        }


# ---------------------------------------------------------------- 小工具


def _eprint(message: str = "") -> None:
    """人读信息一律走 stderr：--json 时 stdout 只留一个 JSON 对象。"""
    print(message, file=sys.stderr)


def _now_iso() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _candidate_payload(candidate: bp.BrowserCandidate) -> dict:
    return {
        "source": candidate.source,
        "channel": candidate.channel,
        "version": candidate.version,
        "arch": candidate.arch,
        "ok": candidate.ok,
        "reason": candidate.reason,
        "path": candidate.path,
    }


def _missing_commands(engine: str) -> list:
    """缺浏览器时给**可执行**的三条路（计划书 §1.5 判断三：不只说「请安装」）。"""
    return [
        f"uv run python main.py --browser-setup --engine {engine} --yes",
        f"uv run python main.py --browser-setup --engine {engine} "
        "--offline-dir /path/to/browser-zips",
        "uv run python main.py --browser-status --json   # 看候选与「为什么没有」",
    ]


def _command_line(argv: list | None) -> str:
    args = sys.argv[1:] if argv is None else argv
    return "uv run python scripts/smoke_browser_provision.py" + "".join(
        f" {item}" for item in args
    )


# ---------------------------------------------------------------- 步骤：探测


def _detect_step(selection: Any) -> Step:
    """闸门①-⑥ 之后的结果：有选中 = pass；没有 = 环境不可用（附逐条原因）。"""
    if selection is None:
        return Step("detect", STATUS_FAIL, "未知引擎（内部错误：status() 没返回该引擎）")
    if selection.available:
        candidate = selection.selected
        detail = (
            f"{candidate.source} {candidate.channel} "
            f"{candidate.version or '—'}  {candidate.path}"
        )
        return Step(
            "detect",
            STATUS_PASS,
            detail,
            {
                "selected": _candidate_payload(candidate),
                "ranked": [_candidate_payload(item) for item in selection.ranked],
                "rejected": [_candidate_payload(item) for item in selection.rejected],
            },
        )
    return Step(
        "detect",
        STATUS_UNAVAILABLE,
        selection.explanation or "未发现可用候选",
        {
            "reason": selection.reason,
            "ranked": [_candidate_payload(item) for item in selection.ranked],
            "rejected": [_candidate_payload(item) for item in selection.rejected],
        },
    )


# ---------------------------------------------------------------- 步骤：安装


def _install_step(
    engine: str,
    *,
    offline_dir: str | None,
    mirror: str | None,
    warnings: list,
) -> Step:
    """--install：走 T4 的 install 状态机（lock 表 + 官方源 + 校验 + 登记）。"""
    table = cli.load_lock_table(warnings=warnings)
    if table is None:
        return Step(
            "install",
            STATUS_UNAVAILABLE,
            "缺少版本矩阵表（browsers.lock.json）：探测可用，应用内安装不可用",
            {"searched": [str(path) for path in cli.lock_search_paths()]},
        )

    events = cli.EventPrinter(sys.stderr)
    try:
        result = install_mod.install(
            install_mod.InstallOptions(
                engine=engine,
                offline_dir=offline_dir,
                mirror=mirror,
            ),
            browsers_root=cli.browsers_root(),
            lock_table=table,
            events=events,
            environ=os.environ,
        )
    except errors_mod.ProvisionError as exc:
        # 下载/磁盘/平台不支持：没有拿到浏览器 = 本机没验证成，不是产品缺陷。
        return Step(
            "install",
            STATUS_UNAVAILABLE,
            f"{exc.reason}：{exc.detail}",
            {"reason": exc.reason},
        )

    api.invalidate(engine)
    data = {
        "state": result.state,
        "ok": result.ok,
        "version": result.version,
        "path": result.path,
    }
    if not result.ok or result.state != "ready":
        return Step("install", STATUS_FAIL, f"安装返回 {result.state}（ok={result.ok}）", data)

    # 断言：装完必须能在 manifest 里查到 ok 记录（§5.2 / AC-9 的前置）。
    try:
        loaded = manifest_mod.load(cli.browsers_root())
        record = manifest_mod.find_install(loaded, engine, result.version or "")
    except Exception as exc:  # noqa: BLE001 - 清单读不出来就是断言失败
        return Step(
            "install",
            STATUS_FAIL,
            f"安装成功但清单读不出来：{type(exc).__name__}: {exc}",
            data,
        )
    if record is None or not record.ok:
        return Step("install", STATUS_FAIL, "安装成功但 manifest 没有 ok 记录", data)
    data["manifest_path"] = record.path
    return Step(
        "install",
        STATUS_PASS,
        f"{result.version} → {record.path}（{result.detail or result.state}）",
        data,
    )


# ---------------------------------------------------------------- 步骤：探针


def _probe_step(engine: str, executable: str) -> Step:
    """真启动选中的那个可执行文件（headless），与 /healthz 同一份实现。"""
    path = Path(executable)
    if not path.is_file():
        # 闸门①-⑥ 应该已经拦掉「不存在」；走到这里说明选中结果与磁盘不一致。
        return Step("probe", STATUS_FAIL, f"选中的可执行文件不存在：{executable}")

    started = time.monotonic()
    try:
        result = cli.default_prober(engine, str(path))
    except ImportError as exc:
        return Step(
            "probe",
            STATUS_UNAVAILABLE,
            f"探针依赖不可用（playwright 未安装？）：{exc}",
        )
    except Exception as exc:  # noqa: BLE001 - 探针实现抛异常就是缺陷
        return Step("probe", STATUS_FAIL, f"探针抛异常：{type(exc).__name__}: {exc}")
    elapsed = time.monotonic() - started

    ok = bool(getattr(result, "ok", result))
    detail = str(getattr(result, "detail", "") or "")
    data = {"ok": ok, "detail": detail, "elapsed_seconds": round(elapsed, 2)}

    if ok:
        return Step("probe", STATUS_PASS, f"{detail}（墙钟 {elapsed:.2f}s）", data)
    return Step("probe", STATUS_UNAVAILABLE, f"{detail}\n{NO_GRAPHICAL_SESSION_HINT}", data)



# ---------------------------------------------------------------- 步骤：最小任务


class _SmokeHandler(BaseHTTPRequestHandler):
    """只回一张最小页面；访问日志静默，脚本输出只留结论。"""

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002 - 覆写钩子
        """静默访问日志。"""

    def do_GET(self) -> None:  # noqa: N802 - 覆写 HTTP 方法钩子
        body = SMOKE_PAGE.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


@contextmanager
def _local_page_server() -> Iterator[str]:
    """起本地单页服务，返回 http://127.0.0.1:PORT/（端口由内核分配）。"""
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


def _load_device() -> dict | None:
    """取一台真实设备记录（生产设备库优先；取不到返回 None）。"""
    try:
        from libs.device_config import (
            load_device_config,
            normalize_device_record,
            resolve_device_config_file,
        )

        config_file = resolve_device_config_file(ROOT, ROOT)
        payload = load_device_config(config_file)
    except (OSError, ValueError, ImportError) as exc:
        _eprint(f"[体检] 设备库不可用：{type(exc).__name__}: {exc}")
        return None

    modes = payload.get("modes") or {}
    for mode in ("wechat", "qq", "browser", "soul"):
        pool = modes.get(mode) or {}
        for group in ("android", "iphone"):
            records = list(pool.get(group) or [])
            if records:
                return normalize_device_record(records[0], mode)
    return None


def _build_spec(url: str, *, engine: str, headless: bool) -> Any:
    """最简 spec：单次访问、停留 1s、无代理、无自动化、不落盘。"""
    from libs.kunkun_engine.spec import TaskSpec

    return TaskSpec.model_validate(
        {
            "target": {"url": url},
            "scan_mode": "wechat",
            "visits": {"task_count": 1, "scan_count": {"min": 1, "max": 1}},
            "dwell": {"min_seconds": 1, "max_seconds": 1},
            "interval": {"min_seconds": 0, "max_seconds": 0},
            "device": {"engine": engine, "random_device": False},
            "browser": {"headless": headless, "tag": "smoke-provision"},
            "output": {"report": False, "screenshots": False},
            "automation": {
                "captcha": {"enabled": False},
                "simulate_click": {"enabled": False},
                "auto_reply": {"enabled": False},
            },
        }
    )


def _task_step(
    engine: str,
    *,
    url: str | None,
    headed: bool,
    timeout: float,
) -> Step:
    """可选：跑一次真实的最小会话，断言内核与 --engine 一致（§4.6 审计值）。"""
    try:
        from libs.kunkun_engine import session as engine_session
        from libs.kunkun_engine.context import TaskContext
        from libs.kunkun_engine.hooks import TaskHooks
    except Exception as exc:  # noqa: BLE001 - 引擎模块本身不可用 = 环境问题
        return Step("task", STATUS_UNAVAILABLE, f"引擎模块不可用：{type(exc).__name__}: {exc}")

    device = _load_device()
    if device is None:
        return Step(
            "task",
            STATUS_UNAVAILABLE,
            "设备库读不到可用设备记录（js/DeviceDataDecode.json），无法构建设备指纹",
        )

    headless = not headed
    with _local_page_server() as base_url:
        target = url or base_url
        _eprint(
            f"[冒烟] engine={engine} headless={headless} url={target} "
            f"device={device.get('platform') or 'unknown'}"
        )
        spec = _build_spec(target, engine=engine, headless=headless)
        try:
            result = asyncio.run(
                asyncio.wait_for(
                    engine_session.run_session(
                        spec,
                        device,
                        None,
                        TaskContext(),
                        TaskHooks.empty(),
                    ),
                    timeout=timeout,
                )
            )
        except TimeoutError:
            return Step(
                "task",
                STATUS_UNAVAILABLE,
                f"会话超过 {timeout:g}s 未完成（多半是浏览器启动挂起）\n"
                f"{NO_GRAPHICAL_SESSION_HINT}",
            )
        except Exception as exc:  # noqa: BLE001 - 会话抛异常记断言失败，附类型
            return Step("task", STATUS_FAIL, f"会话抛异常：{type(exc).__name__}: {exc}")

    error = result.error
    code = ""
    message = ""
    if error is not None:
        code = str(getattr(getattr(error, "code", ""), "value", "") or "")
        message = str(getattr(error, "message", "") or "")
    data = {
        "ok": result.ok,
        "kernel": result.kernel,
        "backend": result.backend,
        "engine_mismatch": result.engine_mismatch,
        "error_code": code,
        "error_message": message,
        "landing_url": result.landing_url,
    }

    if not result.ok:
        detail = f"{code or 'unknown'}: {message or '会话 ok=false 但没有携带错误'}"
        if code in ENVIRONMENT_ERROR_CODES:
            return Step("task", STATUS_UNAVAILABLE, f"{detail}\n{NO_GRAPHICAL_SESSION_HINT}", data)
        return Step("task", STATUS_FAIL, detail, data)

    # 断言：显式 --engine 的会话必须真的用该内核，且没有内核冲突（§4.6）。
    if result.kernel != engine:
        return Step(
            "task",
            STATUS_FAIL,
            f"内核不一致：期望 {engine}，实际 {result.kernel or '未选择'}",
            data,
        )
    if result.engine_mismatch:
        return Step(
            "task",
            STATUS_FAIL,
            "engine_mismatch=True：选中的内核与设备/站点冲突",
            data,
        )
    return Step("task", STATUS_PASS, f"kernel={result.kernel} backend={result.backend}", data)



# ---------------------------------------------------------------- 报告


def _cell(value: object, *, limit: int = 160) -> str:
    """表格单元格：压掉换行与竖线，限长（Markdown 表格不能断行）。"""
    text = str(value or "").replace("\r", " ").replace("\n", " ").replace("|", "/")
    text = " ".join(text.split())
    return text[:limit]


def _read_rows(path: Path) -> dict:
    """读「三平台记录」表里已有的行（按 平台/架构/引擎 去重，key 为前三列）。"""
    if not path.is_file():
        return {}
    try:
        text = path.read_text(encoding="utf-8")
    except OSError:
        return {}
    if ROWS_START not in text or ROWS_END not in text:
        return {}
    block = text.split(ROWS_START, 1)[1].split(ROWS_END, 1)[0]
    rows: dict = {}
    for line in block.splitlines():
        stripped = line.strip()
        if not stripped.startswith("|"):
            continue
        cells = [cell.strip() for cell in stripped.strip("|").split("|")]
        if len(cells) < 7 or cells[0] in {"平台", "---"}:
            continue
        if all(not cell or set(cell) <= {"-", ":"} for cell in cells):
            continue
        rows["|".join(cells[:3])] = cells
    return rows


def _render_report(payload: dict, rows: dict) -> str:
    """渲染报告：最近一次运行 + 累积的三平台记录表。"""
    host = payload["host"]
    mode = payload["mode"]
    exit_code = int(payload["exit_code"])
    verdict = {0: "通过", 1: "断言失败", 2: "环境不可用（未验证）"}.get(exit_code, "未知")
    lock = payload.get("lock_table")
    if lock:
        lock_text = f"{lock.get('path') or '未知'}（{lock.get('generated_at') or '无日期'}）"
    else:
        lock_text = "缺失"

    lines: list = [
        "# 浏览器供给冒烟记录（T13 / 计划书 §13.1）",
        "",
        "> 本文件由 `scripts/smoke_browser_provision.py` 生成：每次运行覆盖「最近一次运行」，",
        "> 并在「三平台记录」表里按 `平台/架构/引擎` upsert 本机那一行（其余平台的行保留）。",
        "> 需要写分析请改计划书或 CHANGELOG——手改这里会在下次运行时被覆盖。",
        "",
        "## 最近一次运行",
        "",
        "| 项 | 值 |",
        "|---|---|",
        f"| 时间 | {_cell(payload['generated_at'])} |",
        f"| 宿主 | {_cell(host['platform'])} / {_cell(host['arch'])} / "
        f"CPython {_cell(host['python'])} |",
        f"| 引擎口径 | {_cell(mode['engine'])}"
        f"（install={mode['install']} probe={mode['probe']} task={mode['task']}） |",
        f"| 供给模式 | {_cell(payload['provision_mode'])} |",
        f"| 版本矩阵表 | {_cell(lock_text)} |",
        f"| 命令 | {_cell(payload.get('command', ''), limit=240)} |",
        f"| 结论 | **{verdict}**（exit {exit_code}） |",
        "",
        "### 步骤",
        "",
        "| 引擎 | 步骤 | 状态 | 详情 |",
        "|---|---|---|---|",
    ]
    for engine_payload in payload["engines"]:
        for step in engine_payload["steps"]:
            lines.append(
                f"| {_cell(engine_payload['engine'])} | {_cell(step['step'])} | "
                f"{_cell(step['status'])} | {_cell(step['detail'])} |"
            )
    commands: list = []
    for engine_payload in payload["engines"]:
        commands.extend(engine_payload.get("commands") or [])
    if commands:
        lines.extend(["", "### 本机可直接执行的下一步", "", "```bash"])
        lines.extend(dict.fromkeys(commands))
        lines.append("```")

    lines.extend(
        [
            "",
            "## 三平台记录",
            "",
            "| 平台 | 架构 | 引擎口径 | 结果 | 退出码 | 运行时间 | 关键证据 |",
            "|---|---|---|---|---|---|---|",
            ROWS_START,
        ]
    )
    for key in sorted(rows):
        cells = rows[key]
        lines.append("| " + " | ".join(_cell(cell, limit=200) for cell in cells[:7]) + " |")
    lines.extend(
        [
            ROWS_END,
            "",
            "## 判定口径",
            "",
            "- **0 通过**：请求的每个引擎都发生了真实的启动验证（`probe` 通过，或"
            " `--task` 会话通过、内核一致、`engine_mismatch=False`），且没有断言失败；"
            "纯净机 `detect=unavailable → --install → 装好再探测` 是正常路径，装上并真的"
            "启动成功即记通过；",
            "- **1 断言失败**：产品行为与契约不符（选中路径不存在／装完 manifest 没登记／"
            "会话用了别的内核／非环境类错误码），要查代码；",
            "- **2 环境不可用**：缺浏览器、探针起不来（无图形会话、缺系统库）、"
            "版本矩阵表缺失、下载失败、`SCOPE_BROWSER_PROVISION=legacy` 回滚模式，"
            "或**没有发生任何启动验证**（`--skip-probe`、只装不验、全 skipped）"
            "——只是**没有结论**，不是通过。",
            "",
            "三平台怎么跑（计划书 §十四 R12）：",
            "",
            "```bash",
            "# macOS / Windows：桌面会话里直接跑",
            "uv run python scripts/smoke_browser_provision.py --engine all --json",
            "# Linux：没有 X/Wayland 时套 xvfb",
            'xvfb-run -a -s "-screen 0 1280x1024x24" \\',
            "  uv run python scripts/smoke_browser_provision.py --engine all --json",
            "```",
            "",
        ]
    )
    return "\n".join(lines)


def _write_report(path: Path, payload: dict) -> dict:
    """写报告（upsert 本机那一行）；失败只记一条，不影响冒烟结论。"""
    rows = _read_rows(path)
    engine_mode = payload["mode"]["engine"]
    evidence_parts: list = []
    for engine_payload in payload["engines"]:
        status = engine_payload["status"]
        evidence = ""
        for step in engine_payload["steps"]:
            data = step.get("data") or {}
            if step["step"] == "detect" and data.get("selected"):
                chosen = data["selected"]
                evidence = f"{chosen['source']}/{chosen['version'] or '—'}"
            if step["step"] in LAUNCH_STEPS and step["status"] == STATUS_PASS:
                evidence = f"{evidence} {step['step']}=ok".strip()
        evidence_parts.append(f"{engine_payload['engine']}:{status}({evidence})")
    row = [
        payload["host"]["platform"],
        payload["host"]["arch"],
        engine_mode,
        payload["result"],
        str(payload["exit_code"]),
        payload["generated_at"],
        "；".join(evidence_parts),
    ]
    rows["|".join(row[:3])] = row

    target = path if path.is_absolute() else ROOT / path
    try:
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(_render_report(payload, rows), encoding="utf-8")
    except OSError as exc:
        _eprint(f"[报告] 写入失败：{target}：{type(exc).__name__}: {exc}")
        return {"path": str(target), "written": False, "error": str(exc)}
    return {"path": str(target), "written": True}



# ---------------------------------------------------------------- 主流程


def build_parser() -> argparse.ArgumentParser:
    """命令行参数（默认 chromium：大多数机器有系统 Chrome，是最短的成功路径）。"""
    parser = argparse.ArgumentParser(
        description="浏览器供给三平台冒烟（探测 →（可选）安装 → 真启动 →（可选）最小任务）",
    )
    parser.add_argument(
        "--engine",
        choices=ENGINE_CHOICES,
        default="chromium",
        help="要冒烟的引擎（默认 chromium；all = 两个都跑）",
    )
    parser.add_argument("--json", action="store_true", help="stdout 只输出一个 JSON 对象")
    parser.add_argument(
        "--install",
        action="store_true",
        help="探测不到可用候选时先用应用内安装器装一份托管构建（需要网络或 --offline-dir）",
    )
    parser.add_argument(
        "--force-install",
        action="store_true",
        help="即使探测到可用候选也走一次托管安装（验证下载/校验/登记链路本身）",
    )
    parser.add_argument("--offline-dir", default=None, help="离线 zip 目录（配合 --install）")
    parser.add_argument("--mirror", default=None, help="镜像 base（https；配合 --install）")
    parser.add_argument(
        "--skip-probe",
        action="store_true",
        help="只做探测，不真启动（结论记为未验证，退出码 2）",
    )
    parser.add_argument(
        "--task",
        action="store_true",
        help="再跑一次最小任务（本地单页 + run_session，断言内核一致）",
    )
    parser.add_argument("--url", default=None, help="--task 的访问目标（默认脚本自起的本地页）")
    parser.add_argument("--headed", action="store_true", help="--task 有界面运行（默认 headless）")
    parser.add_argument(
        "--probe-timeout",
        type=float,
        default=None,
        help="真启动探针硬超时秒数（默认沿用 browser_readiness 的 8s）",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_SESSION_TIMEOUT_SECONDS,
        help=f"最小任务的兜底超时秒数（默认 {DEFAULT_SESSION_TIMEOUT_SECONDS:g}）",
    )
    parser.add_argument(
        "--report",
        default=str(DEFAULT_REPORT),
        help=f"报告路径（默认 {DEFAULT_REPORT}）",
    )
    parser.add_argument("--no-report", action="store_true", help="不写报告")
    return parser


def _aggregate(engine_reports: list) -> int:
    """0/1/2 聚合：有断言失败 → 1；有环境不可用（含未验证）→ 2；每个引擎都真的验证过 → 0。"""
    statuses = {report.status for report in engine_reports}
    if STATUS_FAIL in statuses:
        return EXIT_FAILED
    if STATUS_UNAVAILABLE in statuses or not engine_reports:
        return EXIT_UNAVAILABLE
    return EXIT_PASS


def _print_human(payload: dict) -> None:
    """人读输出：每步一行 + 结论 +（缺浏览器时）可执行命令。"""
    host = payload["host"]
    print(
        f"[smoke] 浏览器供给冒烟：{host['platform']}/{host['arch']}"
        f"  供给模式={payload['provision_mode']}"
    )
    lock = payload.get("lock_table")
    lock_text = (lock or {}).get("path") if lock else None
    print(f"[smoke] 版本矩阵表：{lock_text or '缺失'}")
    for engine_payload in payload["engines"]:
        for step in engine_payload["steps"]:
            detail = step["detail"].splitlines()[0] if step["detail"] else ""
            print(
                f"[{step['step']}] {engine_payload['engine']}: "
                f"{step['status']} — {detail}"
            )
            for extra in step["detail"].splitlines()[1:]:
                print(f"    {extra}")
        for command in engine_payload.get("commands") or []:
            print(f"  下一步：{command}")
    verdict = {0: "通过", 1: "断言失败", 2: "环境不可用（未验证）"}.get(
        payload["exit_code"], "未知"
    )
    print(f"结论：{verdict}（exit {payload['exit_code']}）")


def _finish(payload: dict, args: argparse.Namespace) -> int:
    """统一收尾：写报告 → 打印（人读或 JSON）→ 返回退出码。"""
    if not args.no_report:
        payload["report"] = _write_report(Path(args.report), payload)

    if args.json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        _print_human(payload)
    return int(payload["exit_code"])


def _legacy_mode_payload(engines: list) -> dict:
    """回滚模式：产品走 2.9.0 老链路，新供给层没被启用——如实记「不适用」。"""
    message = (
        "SCOPE_BROWSER_PROVISION=legacy：回滚模式下产品不使用新供给链路，"
        "本脚本没有可验证的对象。取消该环境变量后重跑。"
    )
    reports = [
        EngineReport(
            engine=engine,
            steps=[Step("probe", STATUS_SKIPPED, message)],
            commands=[
                "unset SCOPE_BROWSER_PROVISION   # Windows: Remove-Item Env:SCOPE_BROWSER_PROVISION"
            ],
        )
        for engine in engines
    ]
    return {
        "engines": [report.as_dict() for report in reports],
        "result": STATUS_UNAVAILABLE,
        "exit_code": EXIT_UNAVAILABLE,
    }


def main(argv: list | None = None) -> int:
    """入口：探测 →（可选）安装 → 真启动 →（可选）最小任务 → 写报告。"""
    args = build_parser().parse_args(argv)
    if args.probe_timeout is not None:
        # 与 sibling 脚本同口径：命令行 > 环境变量 > browser_readiness 默认。
        # 新旧两个名字都写：browser_readiness 读旧名，改名后的部署脚本读新名，
        # 都写等于「不依赖 config.env_compat 是否已在这个进程里跑过」。
        os.environ["SCOPE_BROWSER_PROBE_TIMEOUT"] = str(args.probe_timeout)
        os.environ["KUNKUN_BROWSER_PROBE_TIMEOUT"] = str(args.probe_timeout)

    host = bp.host_info()
    engines = list(bp.ENGINES) if args.engine == "all" else [args.engine]
    command_line = _command_line(argv)

    if not args.json:
        _eprint(f"[smoke] 命令：{command_line}")

    payload: dict = {
        "script": "smoke_browser_provision",
        "schema_version": 1,
        "generated_at": _now_iso(),
        "command": command_line,
        "host": {
            "platform": host.platform_name,
            "arch": host.arch,
            "python": host.python,
            "frozen": bool(getattr(sys, "frozen", False)),
        },
        "mode": {
            "engine": args.engine,
            "engines": engines,
            "install": bool(args.install or args.force_install),
            "probe": not args.skip_probe,
            "task": bool(args.task),
            "offline_dir": args.offline_dir,
            "mirror": args.mirror,
        },
        "provision_mode": legacy.provision_mode(),
        "lock_table": None,
        "lock_table_searched": [str(path) for path in cli.lock_search_paths()],
        "engines": [],
        "result": STATUS_UNAVAILABLE,
        "exit_code": EXIT_UNAVAILABLE,
        "report": {"path": "", "written": False},
    }

    if legacy.legacy_mode_enabled():
        payload.update(_legacy_mode_payload(engines))
        return _finish(payload, args)

    # 只读表：报告里要写清「能不能装」；缺失不阻断探测（§13.1 的降级语义）。
    warnings: list = []
    table = cli.load_lock_table(warnings=warnings)
    if table is None:
        for line in warnings:
            _eprint(f"[lock] {line}")
    else:
        # LockTable 自己不带路径；实际命中的位置由 resolve_table() 三级探测给出。
        location = lock_mod.resolve_table()
        payload["lock_table"] = {
            "path": str(location.path),
            "origin": location.origin,
            "generated_at": getattr(table, "generated_at", "") or "",
            "entries": len(getattr(table, "entries", ()) or ()),
        }

    status_report = api.status()
    engine_reports: list = []

    for engine in engines:
        report = EngineReport(engine=engine)
        selection = status_report.for_engine(engine)
        detect = _detect_step(selection)
        report.steps.append(detect)
        _eprint(f"[detect] {engine}: {detect.status} — {detect.detail.splitlines()[0]}")

        # 默认只在缺浏览器时安装；--force-install 用来验证「下载/校验/登记」链路本身。
        wants_install = args.install or args.force_install
        if wants_install and (detect.status != STATUS_PASS or args.force_install):
            install_step = _install_step(
                engine,
                offline_dir=args.offline_dir,
                mirror=args.mirror,
                warnings=warnings,
            )
            report.steps.append(install_step)
            _eprint(f"[install] {engine}: {install_step.status} — {install_step.detail}")

            status_report = api.status()
            selection = status_report.for_engine(engine)
            recheck = _detect_step(selection)
            recheck.name = "detect-after-install"
            if install_step.status == STATUS_PASS and recheck.status != STATUS_PASS:
                recheck = Step(
                    "detect-after-install",
                    STATUS_FAIL,
                    "安装报告成功，但重新探测仍没有可用候选（manifest/闸门不一致）",
                    recheck.data,
                )
            report.steps.append(recheck)
            _eprint(
                f"[detect] {engine}（安装后）: {recheck.status} — "
                f"{recheck.detail.splitlines()[0]}"
            )

        if selection is not None and selection.available:
            if args.skip_probe:
                report.steps.append(
                    Step(
                        "probe",
                        STATUS_SKIPPED,
                        "按 --skip-probe 跳过真启动：本次没有验证「能否启动」",
                    )
                )
            else:
                probe = _probe_step(engine, selection.selected.path)
                report.steps.append(probe)
                _eprint(f"[probe] {engine}: {probe.status} — {probe.detail.splitlines()[0]}")

            if args.task:
                task = _task_step(
                    engine,
                    url=args.url,
                    headed=args.headed,
                    timeout=args.timeout,
                )
                report.steps.append(task)
                _eprint(f"[task] {engine}: {task.status} — {task.detail.splitlines()[0]}")

        if report.status != STATUS_PASS:
            report.commands = _missing_commands(engine)
        engine_reports.append(report)

    payload["engines"] = [report.as_dict() for report in engine_reports]
    payload["exit_code"] = _aggregate(engine_reports)
    payload["result"] = {
        EXIT_PASS: STATUS_PASS,
        EXIT_FAILED: STATUS_FAIL,
        EXIT_UNAVAILABLE: STATUS_UNAVAILABLE,
    }[payload["exit_code"]]
    return _finish(payload, args)


if __name__ == "__main__":
    raise SystemExit(main())

