"""浏览器供给 CLI（计划书 §6.4 / 附录 C）：四条命令的唯一实现。

main.py 的 dispatch_cli 只按开关分派到这里；源码入口与打包入口（mainbo.py）因此
自动共享同一套行为。四条命令：

    main.py --browser-status [--json]
    main.py --browser-setup [--engine all|chromium|firefox] [--yes]
                            [--offline-dir DIR] [--mirror URL] [--skip-probe]
    main.py --browser-setup --dry-run --print-urls
    main.py --browser-verify [--engine all|chromium|firefox]
    main.py --browser-forget --engine ENGINE --version VERSION [--force]

退出码（captain 复核口径）：0 = 成功/至少一个候选；1 = 失败（安装/校验/卸载失败、
缺版本矩阵表、非交互环境缺 --yes）；2 = --browser-status 一个候选都没有。

两条硬约束（改动前先读）：

1. --dry-run --print-urls 只读版本矩阵表（browser_provision.lock），打印将要下载的
   URL 与 sha256，不发任何网络请求；表缺失时输出一行「缺少版本矩阵表：<查找过的
   路径>」并退出 1，不抛 traceback。
2. 版本矩阵表缺失对 --browser-status 是可降级状态：能探测本机浏览器，只是不能安装；
   打一条 warning，仍按 0/2 返回。

--json 对四条命令都有效：事件/结果按行输出 JSON（机器可读），人读模式对齐附录 C。
"""

from __future__ import annotations

import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

from . import types as bp

__all__ = [
    "BROWSER_CLI_FLAGS",
    "BROWSER_FORGET_FLAG",
    "BROWSER_SETUP_FLAG",
    "BROWSER_STATUS_FLAG",
    "BROWSER_VERIFY_FLAG",
    "EXIT_FAILED",
    "EXIT_NO_CANDIDATE",
    "EXIT_OK",
    "EventPrinter",
    "Options",
    "USAGE",
    "dispatch",
    "load_lock_table",
    "lock_search_paths",
    "parse_args",
    "run_forget",
    "run_setup",
    "run_status",
    "run_verify",
]

# ---------------------------------------------------------------- 开关与退出码

BROWSER_STATUS_FLAG: str = "--browser-status"
BROWSER_SETUP_FLAG: str = "--browser-setup"
BROWSER_VERIFY_FLAG: str = "--browser-verify"
BROWSER_FORGET_FLAG: str = "--browser-forget"
BROWSER_CLI_FLAGS: tuple[str, ...] = (
    BROWSER_STATUS_FLAG,
    BROWSER_SETUP_FLAG,
    BROWSER_VERIFY_FLAG,
    BROWSER_FORGET_FLAG,
)

EXIT_OK: int = 0
EXIT_FAILED: int = 1
EXIT_NO_CANDIDATE: int = 2

ENGINE_LABELS: dict[str, str] = {
    bp.ENGINE_CHROMIUM: "Chrome / Chromium",
    bp.ENGINE_FIREFOX: "Firefox",
}

#: --browser-setup 不带 --engine 时的默认值：计划书 §1.5 判断一推荐托管 Firefox
#: （保持既有指纹口径）；all 表示两个引擎都装。
DEFAULT_SETUP_ENGINE: str = bp.ENGINE_FIREFOX
ENGINE_CHOICES: tuple[str, ...] = ("all", *bp.ENGINES)

USAGE: str = """用法：
  main.py --browser-status [--json] [--source auto|managed|system|custom]
  main.py --browser-setup [--engine all|chromium|firefox] [--source auto|managed] [--yes]
                          [--version V] [--offline-dir DIR] [--mirror URL] [--skip-probe]
  main.py --browser-setup --dry-run --print-urls
  main.py --browser-verify [--engine all|chromium|firefox]
  main.py --browser-forget --engine ENGINE --version VERSION [--force]

设置来源：<运行期目录>/setting.ini 的 browserEngine / browserSource /
browserPinnedVersion / browserDownloadProxy；命令行显式参数优先。"""

_VALUE_OPTIONS: tuple[str, ...] = (
    "--engine",
    "--version",
    "--offline-dir",
    "--mirror",
    "--source",
)

_FLAG_OPTIONS: tuple[str, ...] = (
    "--json",
    "--yes",
    "--dry-run",
    "--print-urls",
    "--skip-probe",
    "--force",
    "--help",
)


# ---------------------------------------------------------------- 参数解析


@dataclass(frozen=True, slots=True)
class Options:
    """一次浏览器子命令的解析结果（未知开关收进 unknown，由调用方报错）。"""

    engine: str | None = None
    version: str | None = None
    offline_dir: str | None = None
    mirror: str | None = None
    source: str | None = None
    json: bool = False
    yes: bool = False
    dry_run: bool = False
    print_urls: bool = False
    skip_probe: bool = False
    force: bool = False
    help: bool = False
    unknown: tuple[str, ...] = field(default_factory=tuple)


def parse_args(argv: list[str] | tuple[str, ...]) -> Options:
    """解析浏览器子命令参数；支持 --opt value 与 --opt=value 两种写法。"""
    values: dict[str, str] = {}
    flags: set[str] = set()
    unknown: list[str] = []
    tokens = list(argv)
    index = 0
    while index < len(tokens):
        token = tokens[index]
        matched = next(
            (name for name in _VALUE_OPTIONS if token == name or token.startswith(name + "=")),
            None,
        )
        if matched is not None:
            if "=" in token:
                values[matched] = token.split("=", 1)[1]
            else:
                index += 1
                if index >= len(tokens):
                    unknown.append(token)
                    break
                values[matched] = tokens[index]
        elif token in _FLAG_OPTIONS:
            flags.add(token)
        elif token in BROWSER_CLI_FLAGS:
            pass
        else:
            unknown.append(token)
        index += 1

    return Options(
        engine=values.get("--engine"),
        version=values.get("--version"),
        offline_dir=values.get("--offline-dir"),
        mirror=values.get("--mirror"),
        source=values.get("--source"),
        json="--json" in flags,
        yes="--yes" in flags,
        dry_run="--dry-run" in flags,
        print_urls="--print-urls" in flags,
        skip_probe="--skip-probe" in flags,
        force="--force" in flags,
        help="--help" in flags,
        unknown=tuple(unknown),
    )


# ---------------------------------------------------------------- 版本矩阵表定位


def browsers_root(path: str | os.PathLike[str] | None = None) -> Path:
    """browsers/ 目录：显式入参优先，否则 <运行期目录>/browsers（§3.5）。"""
    from . import manifest as manifest_mod

    if path is not None:
        return Path(path)
    return manifest_mod.browsers_dir()


def lock_search_paths(
    browsers_root_path: str | os.PathLike[str] | None = None,
) -> tuple[Path, ...]:
    """版本矩阵表的三处查找位置（① 运行期覆盖 → ② 打包资源 → ③ 源码树）。

    **不去重**：开发环境下运行期目录/资源目录/源码树可能指向同一处，但三者是三个
    不同的查找档位；排障时要能看到「三处都找过了」，所以按顺序原样列出。
    """
    from libs import logtools

    from . import lock as lock_mod

    return (
        browsers_root(browsers_root_path) / lock_mod.LOCK_FILE_NAME,
        Path(logtools.RESOURCE_PATH).joinpath(*lock_mod.TABLE_RELATIVE_PATH),
        lock_mod.SOURCE_TABLE_DIR / lock_mod.LOCK_FILE_NAME,
    )


#: 命中位置 → 对外口径（计划书 §5.1；JSON 的 lock_table_origin 用这套词）。
_LOCK_ORIGIN_NAMES: dict[str, str] = {
    "runtime": "runtime",
    "packaged": "resource",
    "source": "source_tree",
}
_LOCK_ORIGIN_MISSING: str = "missing"


@dataclass(frozen=True, slots=True)
class LockTableInfo:
    """版本矩阵表的**唯一真相**：命中的位置 + origin + generated_at + 表对象。

    人读输出、JSON、setup 的「能不能装」判定都从这里取，避免两套实现各说各话
    （t22 的回归就是 JSON 分支自己拼路径、只判第一处）。
    """

    path: Path | None
    origin: str
    exists: bool
    generated_at: str
    table: object | None
    searched: tuple[Path, ...]
    #: 缺失时的提示文案（与 lock.load_resolved_lock 的 warning 同文；命中时为空）。
    warning: str = ""


def lock_table_info(
    browsers_root_path: str | os.PathLike[str] | None = None,
    *,
    loader=None,
) -> LockTableInfo:
    """定位并加载版本矩阵表（lock.resolve_table 是唯一来源）。

    - 命中：path 为绝对路径，origin ∈ runtime / resource / source_tree；
    - 缺失：path=None、origin=missing、table=None（可探测但不可装）；
    - 表存在但读不出来（schema 错等）：exists=True、table=None、generated_at=""，
      调用方按「不可装」处理，但排障信息仍能看到命中位置。

    loader：测试注入点（root -> LockTable | None），绕过 resolve_table；
    searched 始终按 lock_search_paths 的查找顺序给出（排障用）。
    """
    from . import lock as lock_mod

    root = browsers_root(browsers_root_path)
    searched = lock_search_paths(root)

    if loader is not None:
        table = loader(root)
        if table is None:
            return LockTableInfo(
                None,
                _LOCK_ORIGIN_MISSING,
                False,
                "",
                None,
                searched,
                _missing_table_line(root),
            )
        return LockTableInfo(
            root / lock_mod.LOCK_FILE_NAME,
            "runtime",
            True,
            str(getattr(table, "generated_at", "") or ""),
            table,
            searched,
        )

    location = lock_mod.resolve_table(str(root))
    exists = bool(getattr(location, "exists", False))
    if not exists:
        return LockTableInfo(
            None,
            _LOCK_ORIGIN_MISSING,
            False,
            "",
            None,
            searched,
            f"{lock_mod.LOCK_MISSING_WARNING}（期望位置：{getattr(location, 'path', '')}）",
        )

    path = Path(getattr(location, "path"))
    origin = _LOCK_ORIGIN_NAMES.get(str(getattr(location, "origin", "")), _LOCK_ORIGIN_MISSING)
    try:
        table = lock_mod.load_lock(path)
    except Exception:  # noqa: BLE001 - 坏表按「不可装」处理，排障信息仍保留
        table = None
    return LockTableInfo(
        path,
        origin,
        True,
        str(getattr(table, "generated_at", "") or ""),
        table,
        searched,
    )


def load_lock_table(
    browsers_root_path: str | os.PathLike[str] | None = None,
    *,
    warnings: list[str] | None = None,
    resolver=None,
):
    """只读加载版本矩阵表；缺失返回 None（提示写进 warnings）。返回 lock.LockTable。

    这是 lock_table_info 的薄包装（setup 用）；resolver 是测试注入点。
    """
    info = lock_table_info(browsers_root_path, loader=resolver)
    if info.table is None:
        collected: list[str] = warnings if warnings is not None else []
        collected.append(info.warning or _missing_table_line(browsers_root_path))
        return None
    return info.table


def _missing_table_line(browsers_root_path: str | os.PathLike[str] | None) -> str:
    paths = " / ".join(str(path) for path in lock_search_paths(browsers_root_path))
    return f"缺少版本矩阵表：{paths}"


# ---------------------------------------------------------------- setting.ini（九键）

def setting_ini_path() -> Path:
    """<运行期目录>/setting.ini（与 GUI 同源：libs.logtools.RUNNING_PATH）。"""
    from config.configs import SETTING_FILE_NAME
    from libs import logtools

    return Path(logtools.RUNNING_PATH) / SETTING_FILE_NAME


def load_browser_settings(*, warn=None):
    """读 setting.ini 的九键（缺失 → 全默认）；warn 可注入（缺省 loguru）。"""
    from libs.browser_settings import read_ini

    return read_ini(setting_ini_path(), warn=warn)


def _effective_source(options: Options, settings) -> str | None:
    """生效来源：显式 --source 优先，否则 ini 的 browserSource；非法显式值返回 None。"""
    from libs.browser_settings import is_valid_source

    if options.source is None:
        return settings.source
    if not is_valid_source(options.source):
        return None
    return options.source.strip().lower()


def _source_label(options: Options) -> str:
    return "--source" if options.source is not None else "browserSource"


def _settings_line(settings, source: str) -> str:
    pinned = settings.pinned_version or "（未钉版）"
    return (
        f"设置：engine={settings.engine} source={source} "
        f"pinned={pinned} download_proxy={settings.download_proxy}"
    )


# ---------------------------------------------------------------- 输出工具


def _stream(out: TextIO | None) -> TextIO:
    return sys.stdout if out is None else out


def _err_stream(err: TextIO | None) -> TextIO:
    return sys.stderr if err is None else err


class EventPrinter:
    """把 InstallEvent 打成行式进度（人读）或 JSON 行；下载进度按 10% 节流。"""

    def __init__(self, out: TextIO, *, as_json: bool = False) -> None:
        self._out = out
        self._as_json = as_json
        self._last_state = ""
        self._next_percent = 10

    def __call__(self, event: object) -> None:
        state = str(getattr(event, "state", ""))
        message = str(getattr(event, "message", ""))
        done = int(getattr(event, "bytes_done", 0) or 0)
        total = getattr(event, "bytes_total", None)
        reason = str(getattr(event, "reason", ""))
        attempt = int(getattr(event, "attempt", 0) or 0)

        if self._as_json:
            payload: dict[str, object] = {"state": state}
            if message:
                payload["message"] = message
            if reason:
                payload["reason"] = reason
            if attempt:
                payload["attempt"] = attempt
            if done:
                payload["bytes_done"] = done
            if total:
                payload["bytes_total"] = int(total)
            print(json.dumps(payload, ensure_ascii=False), file=self._out)
            return

        if state == "downloading" and total:
            percent = int(done * 100 / int(total))
            if percent >= self._next_percent:
                print(f"  下载 {percent}%（{done}/{int(total)} 字节）", file=self._out)
                self._next_percent = (percent // 10 + 1) * 10
            return
        if state != self._last_state or message:
            print(f"[{state}] {message}".rstrip(), file=self._out)
        self._last_state = state


def default_prober(engine: str, executable: str) -> object:
    """真启动探针：走 libs.browser_readiness.kernel_ready(executable=...) 公开入口。

    计划书 §4.3 闸门⑧：CLI 不依赖任何私有实现。kernel_ready 现在支持显式 executable
    （缓存按 `(kernel, realpath(executable))` 单独成键），超时策略与 /healthz 同源
    （KUNKUN_BROWSER_PROBE_TIMEOUT），所以安装完成后的校验与健康检查不会各说各话。
    """
    from libs import browser_readiness

    return browser_readiness.kernel_ready(engine, executable=executable)


# ---------------------------------------------------------------- status


#: legacy 回滚模式在 --browser-status 里的可见标识（计划书 §10.2 / D8）。
LEGACY_MODE_BANNER: str = "回滚模式 legacy：解析走 2.9.0 冻结表，安装/升级不可用"


def _provision_mode() -> str:
    """当前供给模式（auto / legacy）；status 的人读输出与 JSON 都带上它。"""
    from . import legacy

    return legacy.provision_mode()


def _format_status(
    report, info: LockTableInfo, root: Path, *, legacy: bool = False
) -> list[str]:
    if legacy:
        # 回滚模式根本不读这张表：显示真实生成时间只会误导排障。
        lines = ["版本矩阵表：不使用（回滚模式走 2.9.0 冻结表）"]
    elif info.table is None:
        lines = ["版本矩阵表：缺失（--browser-setup 暂不可用，可降级探测）"]
    else:
        generated = info.generated_at or "已加载"
        lines = [f"版本矩阵表：{generated}（{info.origin}）"]
    lines.append(f"宿主架构：{report.host_arch or '未知'}")
    for selection in report.selections:
        lines.append("")
        lines.append(ENGINE_LABELS.get(selection.engine, selection.engine))
        rows = [("ok", candidate) for candidate in selection.ranked]
        rows += [("skip", candidate) for candidate in selection.rejected]
        if not rows:
            lines.append("  (none)")
        for tag, candidate in rows:
            version = candidate.version or "—"
            suffix = (
                ""
                if candidate.ok
                else f"（{candidate.reason}：{candidate.detail or '无附加信息'}）"
            )
            lines.append(
                f"  [{tag}] {candidate.source} {candidate.channel} {version}  "
                f"{candidate.path}{suffix}"
            )
        if not rows and selection.explanation:
            lines.extend(f"  {line}" for line in selection.explanation.splitlines())
    return lines


def _status_payload(report, info: LockTableInfo, root: Path) -> dict:
    return {
        # 命中时为绝对路径；只有真的三处都没有才是空串（CI 用它判断「能不能装」）。
        "lock_table": "" if info.path is None else str(info.path),
        "lock_table_origin": info.origin,
        "lock_table_generated_at": info.generated_at,
        "lock_table_searched": [str(path) for path in info.searched],
        "host_arch": report.host_arch,
        "engines": [
            {
                "engine": selection.engine,
                "selected": selection.selected.path if selection.selected else None,
                "reason": selection.reason,
                "explanation": selection.explanation,
                "candidates": [
                    {
                        "source": candidate.source,
                        "channel": candidate.channel,
                        "version": candidate.version,
                        "ok": candidate.ok,
                        "reason": candidate.reason,
                        "path": candidate.path,
                        "detail": candidate.detail,
                    }
                    for candidate in (*selection.ranked, *selection.rejected)
                ],
            }
            for selection in report.selections
        ],
    }


def run_status(
    argv: list[str] | tuple[str, ...],
    *,
    root: str | os.PathLike[str] | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
    report=None,
) -> int:
    """--browser-status [--json]：只读、零网络；0 = 有候选，2 = 一个都没有。"""
    stdout = _stream(out)
    stderr = _err_stream(err)
    options = parse_args(argv)
    if options.help:
        print(USAGE, file=stdout)
        return EXIT_OK
    if options.unknown:
        print(f"无法识别的参数：{' '.join(options.unknown)}\n{USAGE}", file=stderr)
        return EXIT_FAILED

    browsers_root_path = browsers_root(root)
    mode = _provision_mode()
    # 单一真相：lock.resolve_table() 一次定位；人读与 JSON 都从这份 info 取状态。
    info = lock_table_info(root)
    if info.table is None and mode != "legacy":
        # 表缺失/不可读是可降级状态：能探测本机浏览器，只是不能安装。
        # 回滚模式不使用该表，报「缺表」只会误导排障。
        print(_missing_table_line(browsers_root_path), file=stderr)

    # setting.ini 九键：source/pinned 决定「看哪些候选、只认哪个版本」；缺文件全默认。
    settings = load_browser_settings(
        warn=lambda message: print(f"警告：{message}", file=stderr)
    )
    source = _effective_source(options, settings)
    if source is None:
        print(
            f"未知来源：{options.source!r}（可选 auto/managed/system/custom）",
            file=stderr,
        )
        return EXIT_FAILED
    pinned = settings.pinned_version or None

    if report is None:
        from . import api

        report = api.status(source=source, pinned=pinned)

    if options.json:
        payload = _status_payload(report, info, browsers_root_path)
        payload["provision_mode"] = mode
        payload["settings"] = settings.summary()
        print(json.dumps(payload, ensure_ascii=False, indent=2), file=stdout)
    else:
        lines = _format_status(
            report, info, browsers_root_path, legacy=(mode == "legacy")
        )
        settings_line = _settings_line(settings, source)
        if mode == "legacy":
            # 回滚模式必须一眼可见：解析走 2.9.0 冻结表，安装/升级不可用。
            lines.insert(0, LEGACY_MODE_BANNER)
            lines.insert(1, settings_line)
        else:
            lines.insert(0, settings_line)
        print("\n".join(lines), file=stdout)

    has_candidate = any(
        selection.ranked or selection.rejected for selection in report.selections
    )
    return EXIT_OK if has_candidate else EXIT_NO_CANDIDATE


# ---------------------------------------------------------------- setup


def _confirm(*, assume_yes: bool, out: TextIO, err: TextIO) -> bool:
    if assume_yes:
        return True
    if not sys.stdin.isatty():
        print(
            "需要确认：非交互环境下请显式加 --yes"
            "（例如 --browser-setup --engine firefox --yes）",
            file=err,
        )
        return False
    print("即将下载并安装托管浏览器，继续？[y/N] ", end="", file=out, flush=True)
    return input().strip().lower() in {"y", "yes", "是"}


def _targets(options: Options, *, default: str | None, err: TextIO) -> list[str] | None:
    engine = (options.engine or default or "all").strip().lower()
    if engine not in ENGINE_CHOICES:
        print(f"未知引擎：{engine!r}（可选 {', '.join(ENGINE_CHOICES)}）", file=err)
        return None
    return list(bp.ENGINES) if engine == "all" else [engine]


#: 下载/离线相关失败：CLI 必须同时给出三条可执行出路（验证报告 F2）。
_DOWNLOAD_FAILURE_REASONS: frozenset[str] = frozenset(
    {"download_failed", "checksum_mismatch", "offline_artifact_missing"}
)


def _setup_failure_lines(engine: str, reason: str, detail: str) -> list[str]:
    """安装失败的文案：下载类失败给三段式出路（镜像 / 系统代理 / 离线），其余原样。"""
    lines = [f"失败：{engine} {reason}（{detail}）"]
    if reason not in _DOWNLOAD_FAILURE_REASONS:
        return lines
    lines.extend(
        (
            "  ① 配置镜像：setting.ini 的 browserMirror = https://<镜像前缀>"
            "（或命令行 --mirror URL）",
            "  ② 走系统代理：setting.ini 的 browserDownloadProxy = system",
            f"  ③ 离线安装：main.py --browser-setup --engine {engine} "
            "--offline-dir <zip 目录>（可先用 --dry-run --print-urls 拿 URL 与 sha256）",
        )
    )
    return lines


def _print_setup_failure(engine: str, exc, err: TextIO) -> None:
    """把一条安装失败按三段式打到 stderr（reason 决定是否补下载出路）。"""
    for line in _setup_failure_lines(engine, str(exc.reason), str(exc.detail)):
        print(line, file=err)


def run_setup(
    argv: list[str] | tuple[str, ...],
    *,
    root: str | os.PathLike[str] | None = None,
    lock_table=None,
    prober=None,
    out: TextIO | None = None,
    err: TextIO | None = None,
    environ=None,
    events_enabled: bool = True,
) -> int:
    """--browser-setup：dry-run 只读表打印；真安装走 T4 的 install 状态机。"""
    stdout = _stream(out)
    stderr = _err_stream(err)
    options = parse_args(argv)
    if options.help:
        print(USAGE, file=stdout)
        return EXIT_OK
    if options.unknown:
        print(f"无法识别的参数：{' '.join(options.unknown)}\n{USAGE}", file=stderr)
        return EXIT_FAILED

    browsers_root_path = browsers_root(root)
    targets = _targets(options, default=DEFAULT_SETUP_ENGINE, err=stderr)
    if targets is None:
        return EXIT_FAILED
    if options.version and len(targets) > 1:
        print("--version 只能与单个 --engine 一起用（all 会装两个引擎）", file=stderr)
        return EXIT_FAILED

    # setting.ini 九键：source 决定「允不允许装」（system/custom 只读本机，不能装）；
    # pinned 决定默认装哪个版本（--version 优先；all 不套用钉版，避免两个引擎错配）。
    settings = load_browser_settings(
        warn=lambda message: print(f"警告：{message}", file=stderr)
    )
    source = _effective_source(options, settings)
    if source is None:
        print(
            f"未知来源：{options.source!r}（可选 auto/managed/system/custom）",
            file=stderr,
        )
        return EXIT_FAILED
    if source in {"system", "custom"}:
        print(
            f"{_source_label(options)}={source}：该来源只允许使用本机已有浏览器，"
            "不能安装托管版本。请把 setting.ini 的 browserSource 改为 auto/managed，"
            "或在命令行加 --source managed 覆盖。",
            file=stderr,
        )
        return EXIT_FAILED
    install_version = options.version
    if install_version is None and len(targets) == 1:
        # 空串不是合法版本号：没有钉版时保持 None（= lock 表里的最高版本）。
        install_version = settings.pinned_version or None
    if options.version is None and install_version:
        print(
            f"提示：按 setting.ini 的 browserPinnedVersion={install_version} 安装该版本",
            file=stderr,
        )

    # 与 status 共用同一份 lock_table_info 真相；显式注入的 lock_table 优先（测试/API）。
    table = lock_table
    if table is None:
        info = lock_table_info(root)
        table = info.table
    if table is None:
        print(_missing_table_line(browsers_root_path), file=stderr)
        return EXIT_FAILED

    from . import errors as errors_mod
    from . import install as install_mod

    env = dict(os.environ if environ is None else environ)
    dry_run = options.dry_run or options.print_urls

    if options.json:
        print(
            json.dumps({"settings": settings.summary()}, ensure_ascii=False),
            file=stdout,
        )
    else:
        print(_settings_line(settings, source), file=stdout)

    if dry_run:
        plans = []
        for engine in targets:
            try:
                plan = install_mod.plan_install(
                    install_mod.InstallOptions(
                        engine=engine,
                        version=install_version,
                        mirror=options.mirror,
                        offline_dir=options.offline_dir,
                        skip_probe=options.skip_probe,
                        dry_run=True,
                        download_proxy=settings.download_proxy,
                    ),
                    browsers_root=browsers_root_path,
                    lock_table=table,
                    environ=env,
                )
            except errors_mod.ProvisionError as exc:
                _print_setup_failure(engine, exc, stderr)
                return EXIT_FAILED
            plans.append(plan)
        if options.json:
            for plan in plans:
                print(
                    json.dumps(
                        {
                            "engine": plan.engine,
                            "version": plan.version,
                            "platform": plan.platform,
                            "arch": plan.arch,
                            "url": plan.url,
                            "sha256": plan.sha256,
                            "size_bytes": plan.size_bytes,
                            "mode": plan.mode,
                        },
                        ensure_ascii=False,
                    ),
                    file=stdout,
                )
        else:
            print(
                f"版本矩阵表：{getattr(table, 'generated_at', '') or '已加载'}",
                file=stdout,
            )
            for plan in plans:
                print(
                    f"  {plan.engine} {plan.version} {plan.platform}({plan.arch})  "
                    f"{plan.url}  sha256={plan.sha256 or '（TOFU）'}",
                    file=stdout,
                )
            print(f"共 {len(plans)} 条（未发起任何网络请求）", file=stdout)
        return EXIT_OK

    if not _confirm(assume_yes=options.yes, out=stdout, err=stderr):
        return EXIT_FAILED

    probe = None if options.skip_probe else (prober or default_prober)
    failures: list[str] = []
    completed = 0
    for engine in targets:
        events = EventPrinter(stdout, as_json=options.json) if events_enabled else None
        try:
            result = install_mod.install(
                install_mod.InstallOptions(
                    engine=engine,
                    version=install_version,
                    mirror=options.mirror,
                    offline_dir=options.offline_dir,
                    skip_probe=options.skip_probe,
                    force=options.force,
                    download_proxy=settings.download_proxy,
                ),
                browsers_root=browsers_root_path,
                lock_table=table,
                events=events,
                prober=probe,
                environ=env,
            )
        except errors_mod.ProvisionError as exc:
            failures.append(f"{engine}:{exc.reason}")
            if options.json:
                print(
                    json.dumps(
                        {"engine": engine, "state": "failed", "reason": exc.reason},
                        ensure_ascii=False,
                    ),
                    file=stdout,
                )
            else:
                _print_setup_failure(engine, exc, stderr)
            continue

        from . import api

        api.invalidate(engine)
        completed += 1
        if options.json:
            print(
                json.dumps(
                    {
                        "engine": result.engine,
                        "state": result.state,
                        "ok": result.ok,
                        "version": result.version,
                        "path": result.path,
                        "detail": result.detail,
                    },
                    ensure_ascii=False,
                ),
                file=stdout,
            )
        else:
            print(
                f"就绪：{ENGINE_LABELS.get(result.engine, result.engine)} "
                f"{result.version}（{result.detail or result.state}）",
                file=stdout,
            )

    if failures or completed != len(targets):
        return EXIT_FAILED
    return EXIT_OK


# ---------------------------------------------------------------- verify


def _installed_versions(browsers_root_path: Path, engines: list[str]) -> list[tuple[str, str]]:
    from . import manifest as manifest_mod

    data = manifest_mod.load(browsers_root_path)
    targets: list[tuple[str, str]] = []
    for engine in engines:
        for record in data.installs(engine):
            targets.append((engine, record.version))
    return targets


def run_verify(
    argv: list[str] | tuple[str, ...],
    *,
    root: str | os.PathLike[str] | None = None,
    prober=None,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """--browser-verify [--engine ...]：对已登记版本跑真启动探针并回写状态。"""
    stdout = _stream(out)
    stderr = _err_stream(err)
    options = parse_args(argv)
    if options.help:
        print(USAGE, file=stdout)
        return EXIT_OK
    if options.unknown:
        print(f"无法识别的参数：{' '.join(options.unknown)}\n{USAGE}", file=stderr)
        return EXIT_FAILED

    browsers_root_path = browsers_root(root)
    targets = _targets(options, default="all", err=stderr)
    if targets is None:
        return EXIT_FAILED

    items = _installed_versions(browsers_root_path, targets)
    if not items:
        print(
            "没有可校验的托管版本：先跑 --browser-setup"
            "（或用 --browser-status 看本机候选）",
            file=stderr,
        )
        return EXIT_FAILED

    from . import api
    from . import errors as errors_mod
    from . import install as install_mod

    probe = prober or default_prober
    failures = 0
    for engine, version in items:
        try:
            result = install_mod.verify(
                engine, version, browsers_root=browsers_root_path, prober=probe
            )
        except errors_mod.ProvisionError as exc:
            failures += 1
            if options.json:
                print(
                    json.dumps(
                        {
                            "engine": engine,
                            "version": version,
                            "ok": False,
                            "reason": exc.reason,
                        },
                        ensure_ascii=False,
                    ),
                    file=stdout,
                )
            else:
                print(f"失败：{engine} {version} {exc.reason}（{exc.detail}）", file=stderr)
            continue

        api.invalidate(engine)
        if options.json:
            print(
                json.dumps(
                    {
                        "engine": engine,
                        "version": version,
                        "ok": result.ok,
                        "state": result.state,
                        "path": result.path,
                        "reason": result.reason,
                    },
                    ensure_ascii=False,
                ),
                file=stdout,
            )
        else:
            status = "就绪" if result.ok else f"起不来（{result.reason or 'probe_failed'}）"
            suffix = "" if not result.path else "  " + result.path
            print(
                f"{ENGINE_LABELS.get(engine, engine)} {version}：{status}{suffix}",
                file=stdout,
            )
        if not result.ok:
            failures += 1
    return EXIT_OK if failures == 0 else EXIT_FAILED


# ---------------------------------------------------------------- forget


def run_forget(
    argv: list[str] | tuple[str, ...],
    *,
    root: str | os.PathLike[str] | None = None,
    out: TextIO | None = None,
    err: TextIO | None = None,
) -> int:
    """--browser-forget --engine E --version V [--force]：卸载一个托管版本。"""
    stdout = _stream(out)
    stderr = _err_stream(err)
    options = parse_args(argv)
    if options.help:
        print(USAGE, file=stdout)
        return EXIT_OK
    if options.unknown:
        print(f"无法识别的参数：{' '.join(options.unknown)}\n{USAGE}", file=stderr)
        return EXIT_FAILED

    engine = (options.engine or "").strip().lower()
    version = (options.version or "").strip()
    if engine not in bp.ENGINES or not version:
        print(
            "卸载需要 --engine（chromium|firefox）与 --version"
            "（例如 --version 145.0.7632.46）",
            file=stderr,
        )
        return EXIT_FAILED

    from . import api
    from . import errors as errors_mod
    from . import install as install_mod

    try:
        result = install_mod.forget(
            engine,
            version,
            browsers_root=browsers_root(root),
            force=options.force,
        )
    except errors_mod.ProvisionError as exc:
        if options.json:
            print(
                json.dumps(
                    {
                        "engine": engine,
                        "version": version,
                        "ok": False,
                        "reason": exc.reason,
                    },
                    ensure_ascii=False,
                ),
                file=stdout,
            )
        else:
            print(f"失败：{engine} {version} {exc.reason}（{exc.detail}）", file=stderr)
        return EXIT_FAILED

    api.invalidate(engine)
    if options.json:
        print(
            json.dumps(
                {
                    "engine": result.engine,
                    "version": result.version,
                    "ok": result.ok,
                    "state": result.state,
                },
                ensure_ascii=False,
            ),
            file=stdout,
        )
    else:
        print(f"已卸载：{engine} {version}", file=stdout)
    return EXIT_OK


# ---------------------------------------------------------------- 分派


def dispatch(flag: str, argv: list[str] | tuple[str, ...]) -> int:
    """按命中的开关分派；任何异常都转成失败退出码（不把堆栈抛给最终用户）。"""
    handlers = {
        BROWSER_STATUS_FLAG: run_status,
        BROWSER_SETUP_FLAG: run_setup,
        BROWSER_VERIFY_FLAG: run_verify,
        BROWSER_FORGET_FLAG: run_forget,
    }
    handler = handlers.get(flag)
    if handler is None:
        print(f"未知的浏览器命令：{flag}", file=sys.stderr)
        return EXIT_FAILED
    try:
        return int(handler(list(argv)))
    except Exception as exc:  # noqa: BLE001 - CLI 不把堆栈抛给最终用户
        print(f"浏览器命令失败：{type(exc).__name__}: {exc}", file=sys.stderr)
        return EXIT_FAILED
