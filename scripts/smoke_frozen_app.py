#!/usr/bin/env python3
"""打包产物的**硬门禁**冒烟：起服务 → healthz → 提交任务 → 到终态 → 无子进程 Traceback。

为什么必须有这道门禁：kunkun.spec 出来的是 PyInstaller onefile 产物，任务执行走
`multiprocessing` spawn 子进程。曾经出现过两类只有「真跑产物」才会暴露的问题：

1. 子进程 `ModuleNotFoundError: No module named '_contextvars'`（父进程退出后 onefile
   的 _MEI 解压目录被删，子进程再 import 就找不到内置扩展）；
2. 进程链爆炸：`resource_tracker` 子进程把整个 app 又跑了一遍，它自己再建队列再起
   tracker，一路递归（`ps` 能看到一条 scope 进程链）。

所以冒烟不能只看「进程活着」，必须走到子进程、看到终态，并扫描日志里的
`ModuleNotFoundError` / `Traceback` / `[PYI-`。

断言（任何一条失败 → 退出码 1）：
1. 产物能起 `--api-serve --port P --data-dir D`，60s 内 `/healthz` 返回 200；
2. `POST /api/v1/tasks`（dry_run=true：不依赖外网、不依赖真浏览器）返回 202 与 task_id；
3. 轮询到**终态**，且状态是 `succeeded`；
4. 子进程真的跑过：`<data-dir>/runs/<task_id>/logs/runner.log` 存在且非空；
5. 服务日志与子进程日志里没有 `ModuleNotFoundError` / `Traceback` / `[PYI-` /
   `Failed to execute script`。

用法::

    python scripts/smoke_frozen_app.py --app dist/scope
    python scripts/smoke_frozen_app.py --app dist/scope.exe --port 8799 --timeout 120
"""

from __future__ import annotations

import argparse
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from pathlib import Path

#: 服务日志里出现这些子串即视为子进程/打包坏了（不是「CI 无桌面」那种软告警）。
FATAL_MARKERS: tuple[str, ...] = (
    "ModuleNotFoundError",
    "Traceback (most recent call last)",
    "[PYI-",
    "Failed to execute script",
    "ImportError",
)

TERMINAL_STATES: frozenset[str] = frozenset(
    {"succeeded", "failed", "cancelled", "timed_out", "interrupted"}
)

#: 允许同时存在的「本 app 可执行文件」进程数上限。
#:
#: 正常形态是 2~3 个：服务主进程 + multiprocessing 的 resource_tracker（+ 正在跑的任务子进程）。
#: 一旦 `multiprocessing.freeze_support()` 没在 import 期接管，resource_tracker 子进程会把
#: 整个 app 再跑一遍、再建自己的队列与 tracker，**进程链爆炸**（实测 8 秒 37 个）。
#: 留到 8 是给 spawn 抖动留余量，同时远小于爆炸时的量级。
MAX_APP_PROCESSES: int = 8


class SmokeFailure(RuntimeError):
    """冒烟断言失败（携带可读原因）。"""


def _free_port() -> int:
    """让内核挑一个空闲端口（避免 CI 上 8787 被占）。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _http_json(url: str, *, method: str = "GET", token: str | None = None,
               payload: dict | None = None, timeout: float = 10.0) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8") if payload is not None else None
    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
        headers["Idempotency-Key"] = "smoke-frozen-0001"
    request = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.status, json.loads(response.read().decode("utf-8") or "{}")
    except urllib.error.HTTPError as exc:  # 4xx/5xx 也要能读到信封
        body = exc.read().decode("utf-8", "replace")
        try:
            return exc.code, json.loads(body)
        except json.JSONDecodeError:
            return exc.code, {"raw": body}


def _dump_log(path: Path, label: str, limit: int = 40) -> None:
    """把日志尾巴打到 stdout —— CI 失败时这是唯一的现场（临时目录不会保留）。"""
    if not path.is_file():
        print(f"[smoke] {label} 不存在：{path}", flush=True)
        return
    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
    print(f"[smoke] ---- {label}（{path}，共 {len(lines)} 行）----", flush=True)
    for line in lines[-limit:]:
        print(f"[smoke] {line}", flush=True)
    print(f"[smoke] ---- {label} 结束 ----", flush=True)


def _wait_healthz(
    base_url: str, deadline: float, log_path: Path, process: subprocess.Popen[bytes]
) -> dict:
    last = ""
    while time.monotonic() < deadline:
        # 产物自己先退出了就别再空等：把退出码与日志尾巴直接抛出去（CI 一轮几分钟，省时间）。
        exit_code = process.poll()
        if exit_code is not None:
            raise SmokeFailure(
                f"产物在 /healthz 之前就退出了（exit={exit_code}），服务日志见 {log_path}"
            )
        try:
            status, body = _http_json(f"{base_url}/healthz", timeout=5.0)
            if status == 200 and body.get("code") == 0:
                return body
            last = f"status={status} body={body}"
        except Exception as exc:  # noqa: BLE001 - 起服务期间连不上是正常的
            last = f"{type(exc).__name__}: {exc}"
        time.sleep(1.0)
    raise SmokeFailure(f"/healthz 在期限内没有返回 200（最后错误：{last}），服务日志见 {log_path}")


def _read_token(data_dir: Path) -> str:
    token_path = data_dir / "api_token.txt"
    if not token_path.is_file():
        raise SmokeFailure(f"没有生成 admin token：{token_path} 不存在")
    token = token_path.read_text(encoding="utf-8").strip()
    if not token:
        raise SmokeFailure(f"admin token 是空文件：{token_path}")
    return token


def _assert_clean_log(path: Path, label: str) -> None:
    if not path.is_file():
        return
    text = path.read_text(encoding="utf-8", errors="replace")
    hits = [marker for marker in FATAL_MARKERS if marker in text]
    if hits:
        tail = "\n".join(text.splitlines()[-40:])
        raise SmokeFailure(f"{label} 里出现致命标记 {hits}：\n{tail}")


def _count_app_processes(app: Path) -> int:
    """数当前有多少个「本 app」进程；数不出来返回 -1（平台工具缺失时不算失败）。"""
    try:
        if os.name == "nt":
            completed = subprocess.run(
                ["tasklist", "/FI", f"IMAGENAME eq {app.name}", "/FO", "CSV", "/NH"],
                capture_output=True,
                text=True,
                timeout=30,
            )
            return sum(
                1 for line in completed.stdout.splitlines() if app.name.lower() in line.lower()
            )
        completed = subprocess.run(
            ["pgrep", "-f", str(app)], capture_output=True, text=True, timeout=30
        )
        return len([line for line in completed.stdout.splitlines() if line.strip()])
    except Exception:  # noqa: BLE001 - 计数只是附加证据，工具缺失不应让门禁误红
        return -1


def _terminate(process: subprocess.Popen[bytes], log_handle: object) -> None:
    if process.poll() is None:
        process.terminate()
        try:
            process.wait(timeout=30)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=30)
    try:
        log_handle.close()  # type: ignore[attr-defined]
    except Exception:  # noqa: BLE001 - 关闭失败不影响结论
        pass


def run_smoke(*, app: Path, port: int, timeout_seconds: float, keep_data_dir: bool) -> dict:
    # 产物路径必须绝对化：下面会用 cwd=临时目录启动，相对路径会解析到临时目录里。
    app = app.resolve()
    if not app.is_file():
        raise SmokeFailure(f"找不到打包产物：{app}")
    workdir = Path(tempfile.mkdtemp(prefix="scope-smoke-"))
    data_dir = workdir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    server_log = workdir / "server.log"
    base_url = f"http://127.0.0.1:{port}"

    env = dict(os.environ)
    # 无头 runner 上跑 Qt 相关 import 不要真去连显示服务器；--api-serve 不需要窗口。
    env.setdefault("QT_QPA_PLATFORM", "offscreen")

    print(f"[smoke] app={app} port={port} data_dir={data_dir}", flush=True)
    log_handle = server_log.open("wb")
    process = subprocess.Popen(
        [str(app), "--api-serve", "--port", str(port), "--data-dir", str(data_dir)],
        cwd=str(workdir),
        stdout=log_handle,
        stderr=subprocess.STDOUT,
        env=env,
    )
    try:
        deadline = time.monotonic() + timeout_seconds
        health = _wait_healthz(base_url, deadline, server_log, process)
        print(f"[smoke] /healthz 200：alive={health['data'].get('alive')} "
              f"ready={health['data'].get('ready')}", flush=True)

        # 先量一次进程数：进程链爆炸在提交任务之前就已经在滚了。
        peak = _count_app_processes(app)
        token = _read_token(data_dir)
        status, created = _http_json(
            f"{base_url}/api/v1/tasks",
            method="POST",
            token=token,
            payload={
                # dry_run：只做规划、不启动浏览器，仍然会走到任务子进程（这是本门禁的重点）。
                "target": {"url": "https://example.com/landing"},
                "visits": {"task_count": 1},
                "dry_run": True,
                "limits": {"timeout_seconds": 60},
            },
        )
        if status != 202:
            raise SmokeFailure(f"创建任务没有返回 202（{status}）：{created}")
        task_id = (created.get("data") or {}).get("task_id")
        if not task_id:
            raise SmokeFailure(f"创建任务没有返回 task_id：{created}")
        print(f"[smoke] 任务已入队：{task_id}", flush=True)

        state = ""
        code = None
        while time.monotonic() < deadline:
            _, detail = _http_json(f"{base_url}/api/v1/tasks/{task_id}", token=token)
            data = detail.get("data") or {}
            state = str(data.get("status") or "")
            error = data.get("error") or {}
            code = error.get("code")
            peak = max(peak, _count_app_processes(app))
            if state in TERMINAL_STATES:
                break
            time.sleep(1.0)
        print(f"[smoke] 终态：{state}（error_code={code}）", flush=True)
        if state not in TERMINAL_STATES:
            raise SmokeFailure(f"任务在期限内没有到终态，最后状态 {state!r}")
        if state != "succeeded":
            raise SmokeFailure(f"dry_run 任务应当 succeeded，实际 {state}（error_code={code}）")

        # 子进程真的跑过：每个任务一个 runner.log，由子进程自己写。
        runner_log = data_dir / "runs" / task_id / "logs" / "runner.log"
        if not runner_log.is_file():
            raise SmokeFailure(f"没有子进程日志（说明任务没走到子进程）：{runner_log}")
        runner_text = runner_log.read_text(encoding="utf-8", errors="replace")
        if "任务子进程启动" not in runner_text:
            raise SmokeFailure(f"子进程日志里没有启动标记：{runner_log}")
        print(f"[smoke] 子进程日志：{runner_log}（{len(runner_text)} 字节）", flush=True)

        # 进程链爆炸：resource_tracker 每层把整个 app 重跑一遍，靠进程数才看得出来
        # （日志里一片正常，任务甚至能跑完）。
        print(f"[smoke] 进程峰值：{peak}（上限 {MAX_APP_PROCESSES}）", flush=True)
        if peak > MAX_APP_PROCESSES:
            raise SmokeFailure(
                f"app 进程数峰值 {peak} 超过上限 {MAX_APP_PROCESSES}：疑似 "
                "multiprocessing.freeze_support() 没有在 import 期接管，resource_tracker "
                "子进程把整个 app 又跑了一遍（进程链爆炸）"
            )
        _assert_clean_log(runner_log, "子进程日志")
        return {
            "task_id": task_id,
            "state": state,
            "peak_processes": peak,
            "app": str(app),
            "data_dir": str(data_dir),
            "server_log": str(server_log),
        }
    except Exception:
        # 失败现场（产物自己的 stdout/stderr 全在这里）——临时目录随 job 消失，必须当场打出来。
        _dump_log(server_log, "服务日志")
        raise
    finally:
        _terminate(process, log_handle)
        # 关服务之后再扫一遍：子进程 Traceback 常常出现在这里（父进程退出、_MEI 被删）。
        try:
            _assert_clean_log(server_log, "服务日志")
        finally:
            if not keep_data_dir:
                print(f"[smoke] 服务日志：{server_log}", flush=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="SCOPE 打包产物硬门禁冒烟")
    parser.add_argument("--app", required=True, help="打包产物路径（dist/scope 或 dist/scope.exe）")
    parser.add_argument("--port", type=int, default=0, help="监听端口（0 = 让内核挑）")
    parser.add_argument("--timeout", type=float, default=120.0, help="整轮冒烟预算（秒）")
    parser.add_argument("--keep-data-dir", action="store_true", help="保留临时目录便于排障")
    args = parser.parse_args(argv)

    port = args.port or _free_port()
    try:
        result = run_smoke(
            app=Path(args.app),
            port=port,
            timeout_seconds=args.timeout,
            keep_data_dir=args.keep_data_dir,
        )
    except SmokeFailure as exc:
        print(f"::error::冒烟失败：{exc}", flush=True)
        return 1
    print(f"[smoke] PASS：{json.dumps(result, ensure_ascii=False)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
