#!/usr/bin/env python3
"""构建期生成 `libs/browser_provision/browsers.lock.json`（计划书 §5.1 / 附录 B.2）。

这张表是**唯一允许的下载来源**（§5.1 / R10）：运行期只按表内 URL 下载、只按表内
sha256 校验，绝不拼接表外地址。因此它的生成必须满足三条：

1. **版本真相来自 Playwright**：revision / browserVersion 从已安装的
   `playwright/driver/package/browsers.json` 读，而不是手抄；Playwright 升级后
   重跑本脚本即可（`--live`）。
2. **sha256 必须来自真实产物**：`--live` 会把每个 zip 流式下载到临时文件、
   边下边算 sha256，并**打开 zip 确认 exe_relpath 真的存在**；任何一项对不上就
   整体失败，不写半张表。
3. **离线可复现**：表生成之后，`--offline`（不发网络）与 `--check`（CI 校验）
   都能独立验证：可解析、四平台×两引擎齐全、exe_relpath 能从 URL 反推、
   https + 64 位 sha256。

生成物固定写到 **`libs/browser_provision/browsers.lock.json`**（随包分发的那一份），
不是运行期的 `<runtime>/browsers/` 目录——运行期只读，覆盖表由运维自己放。

用法::

    python tools/gen_browser_lock.py --live            # 构建期：联网拉取并写入
    python tools/gen_browser_lock.py --offline --print # 离线：按现有表重规范输出
    python tools/gen_browser_lock.py --check           # CI：只校验，退出码 0/1
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
import time
import zipfile
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, replace
from datetime import date
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

REPO_ROOT = Path(__file__).resolve().parents[1]
if str(REPO_ROOT) not in sys.path:  # 允许直接 `python tools/gen_browser_lock.py`
    sys.path.insert(0, str(REPO_ROOT))

from libs.browser_provision import lock as lock_mod  # noqa: E402

#: Playwright 构建 CDN（firefox 等自有构建走这条）。
CDN_BASE: str = "https://cdn.playwright.dev/dbazure/download/playwright"
#: Chrome for Testing CDN（Playwright 的 chromium 在 x64 平台上就是它）。
CFT_BASE: str = "https://cdn.playwright.dev/chrome-for-testing-public"

#: 生成物固定位置（随包分发；运行期只读）。
DEFAULT_OUTPUT: Path = REPO_ROOT / "libs" / "browser_provision" / lock_mod.LOCK_FILE_NAME

#: Playwright 包内的浏览器登记表（revision / browserVersion 的唯一真相）。
PLAYWRIGHT_REGISTRY: Path = Path("playwright") / "driver" / "package" / "browsers.json"

#: 表内条目的来源名（与 lock.py 的 LOCK_SOURCES 对齐）。
SOURCE_PLAYWRIGHT: str = lock_mod.SOURCE_PLAYWRIGHT
SOURCE_CFT: str = lock_mod.SOURCE_CFT

_SSH256 = re.compile(r"^[0-9a-f]{64}$")


@dataclass(frozen=True, slots=True)
class PlatformLayout:
    """一个平台×架构的「怎么拼 URL、exe 在哪」布局。"""

    platform: str
    arch: str
    firefox_zip: str
    cft_platform: str
    firefox_exe: tuple[str, ...]
    chromium_exe: tuple[str, ...]

    @property
    def key(self) -> tuple[str, str]:
        return (self.platform, self.arch)


#: 四个平台×架构（计划书 T5：win64 / mac-arm64 / mac-x64 / linux64）。
#:
#: - firefox 的 zip 名来自 Playwright registry 的平台表（mac / mac-arm64 /
#:   ubuntu-22.04 / win64）；解压后顶层目录统一是 `firefox/`；
#: - chromium 在 x64 平台上是 Chrome for Testing（Playwright 自身也下这个），
#:   zip 顶层目录就是 `chrome-<平台>/`。
PLATFORM_LAYOUTS: tuple[PlatformLayout, ...] = (
    PlatformLayout(
        platform="win32",
        arch="x86_64",
        firefox_zip="firefox-win64.zip",
        cft_platform="win64",
        firefox_exe=("firefox", "firefox.exe"),
        chromium_exe=("chrome-win64", "chrome.exe"),
    ),
    PlatformLayout(
        platform="darwin",
        arch="arm64",
        firefox_zip="firefox-mac-arm64.zip",
        cft_platform="mac-arm64",
        firefox_exe=("firefox", "Nightly.app", "Contents", "MacOS", "firefox"),
        chromium_exe=(
            "chrome-mac-arm64",
            "Google Chrome for Testing.app",
            "Contents",
            "MacOS",
            "Google Chrome for Testing",
        ),
    ),
    PlatformLayout(
        platform="darwin",
        arch="x86_64",
        firefox_zip="firefox-mac.zip",
        cft_platform="mac-x64",
        firefox_exe=("firefox", "Nightly.app", "Contents", "MacOS", "firefox"),
        chromium_exe=(
            "chrome-mac-x64",
            "Google Chrome for Testing.app",
            "Contents",
            "MacOS",
            "Google Chrome for Testing",
        ),
    ),
    PlatformLayout(
        platform="linux",
        arch="x86_64",
        firefox_zip="firefox-ubuntu-22.04.zip",
        cft_platform="linux64",
        firefox_exe=("firefox", "firefox"),
        chromium_exe=("chrome-linux64", "chrome"),
    ),
)


@dataclass(frozen=True, slots=True)
class PlaywrightMeta:
    """从 `browsers.json` 读出的版本真相。"""

    chromium_revision: str
    chromium_version: str
    firefox_revision: str
    firefox_version: str


@dataclass(frozen=True, slots=True)
class FetchResult:
    """一次真实下载的结论（sha256/大小/exe 校验）。"""

    size_bytes: int
    sha256: str
    top_level: str
    exe_found: bool


class GenerationError(RuntimeError):
    """生成期错误：任何一条都不允许写半张表。"""


# ================================================================ 版本真相


def playwright_metadata(
    registry: str | os.PathLike[str] | None = None,
) -> PlaywrightMeta:
    """读 Playwright 的 `browsers.json`（默认从已安装的包定位）。"""
    path = _playwright_registry_path(registry)
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise GenerationError(f"读不到 Playwright 登记表 {path}：{exc}") from exc

    by_name = {item.get("name"): item for item in data.get("browsers", [])}
    chromium = by_name.get("chromium")
    firefox = by_name.get("firefox")
    if not chromium or not firefox:
        raise GenerationError(f"{path} 里缺 chromium/firefox 条目")

    return PlaywrightMeta(
        chromium_revision=str(chromium["revision"]),
        chromium_version=str(chromium.get("browserVersion") or chromium["revision"]),
        firefox_revision=str(firefox["revision"]),
        firefox_version=str(firefox.get("browserVersion") or firefox["revision"]),
    )


def _playwright_registry_path(registry: str | os.PathLike[str] | None) -> Path:
    if registry is not None:
        return Path(registry)
    try:
        import playwright

        return Path(playwright.__file__).resolve().parent / "driver" / "package" / "browsers.json"
    except ImportError as exc:  # pragma: no cover - 构建机一定有 playwright
        raise GenerationError("未安装 playwright，无法读取版本真相；可用 --playwright-json 指定") from exc


def firefox_url(meta: PlaywrightMeta, layout: PlatformLayout) -> str:
    return f"{CDN_BASE}/builds/firefox/{meta.firefox_revision}/{layout.firefox_zip}"


def chromium_url(meta: PlaywrightMeta, layout: PlatformLayout) -> str:
    filename = f"chrome-{layout.cft_platform}.zip"
    return f"{CFT_BASE}/{meta.chromium_version}/{layout.cft_platform}/{filename}"


def build_entries(meta: PlaywrightMeta) -> list[lock_mod.LockEntry]:
    """按四个平台×两引擎展开成 8 条候选（size/sha256 留空，等 --live 填）。"""
    entries: list[lock_mod.LockEntry] = []
    for layout in PLATFORM_LAYOUTS:
        entries.append(
            lock_mod.LockEntry(
                engine="firefox",
                source=SOURCE_PLAYWRIGHT,
                version=meta.firefox_revision,
                browser_version=meta.firefox_version,
                platform=layout.platform,
                arch=layout.arch,
                url=firefox_url(meta, layout),
                exe_relpath="/".join(layout.firefox_exe),
                # 顶层目录（firefox/、chrome-win64/…）属于 exe_relpath 的一部分，
                # 解压时不能剥掉（剥了 manifest 里的相对路径就对不上）。
                strip_top_dir=False,
            )
        )
        entries.append(
            lock_mod.LockEntry(
                engine="chromium",
                source=SOURCE_CFT,
                version=meta.chromium_version,
                browser_version=meta.chromium_version,
                platform=layout.platform,
                arch=layout.arch,
                url=chromium_url(meta, layout),
                exe_relpath="/".join(layout.chromium_exe),
                strip_top_dir=False,
            )
        )
    return entries


# ================================================================ 表级校验


def expected_top_level_dir(url: str) -> str:
    """从 URL 文件名反推压缩包顶层目录（`firefox-win64.zip` → `firefox`）。"""
    name = PurePosixPath(urlsplit(url).path).name
    if not name.endswith(".zip"):
        raise GenerationError(f"不是 zip：{url}")
    stem = name[: -len(".zip")]
    if stem.startswith("firefox"):
        return "firefox"
    if stem.startswith("chrome-"):
        return stem
    raise GenerationError(f"认不出压缩包布局：{name}")


def entry_problems(entry: lock_mod.LockEntry) -> list[str]:
    """单条条目的自证：URL/摘要/exe 路径必须能被独立复核。"""
    problems: list[str] = []
    where = f"{entry.engine}/{entry.platform}/{entry.arch}/{entry.version}"

    if not entry.url.startswith("https://"):
        problems.append(f"{where}: url 必须是 https（{entry.url}）")
    if not _SSH256.match(entry.sha256):
        problems.append(f"{where}: sha256 必须是 64 位小写 hex（{entry.sha256!r}）")
    if entry.size_bytes <= 0:
        problems.append(f"{where}: size_bytes 必须为正（{entry.size_bytes}）")

    relative = PurePosixPath(entry.exe_relpath)
    if relative.is_absolute() or ".." in relative.parts:
        problems.append(f"{where}: exe_relpath 必须是包内相对路径（{entry.exe_relpath}）")
        return problems

    try:
        top = expected_top_level_dir(entry.url)
    except GenerationError as exc:
        problems.append(f"{where}: {exc}")
        return problems

    if relative.parts[0] != top:
        problems.append(
            f"{where}: exe_relpath 顶层应为 {top!r}（{entry.exe_relpath}）"
        )
    if entry.platform == "win32" and not relative.name.lower().endswith(".exe"):
        problems.append(f"{where}: Windows 可执行文件必须以 .exe 结尾（{entry.exe_relpath}）")
    if entry.platform != "win32" and relative.name.lower().endswith(".exe"):
        problems.append(f"{where}: {entry.platform} 上不应出现 .exe（{entry.exe_relpath}）")
    if not entry.browser_version:
        problems.append(f"{where}: browser_version 不能为空")
    return problems


def table_problems(
    table: lock_mod.LockTable,
    *,
    required: tuple[tuple[str, str, str], ...] | None = None,
) -> list[str]:
    """整表校验：四平台齐全 + 每条自证。"""
    problems: list[str] = []
    missing = table.missing(required if required is not None else lock_mod.required_matrix())
    for engine, platform, arch in missing:
        problems.append(f"缺少组合：{engine}/{platform}/{arch}")
    for entry in table.entries:
        problems.extend(entry_problems(entry))
    return problems


def serialize(table: lock_mod.LockTable) -> str:
    """规范化序列化：固定字段顺序、2 空格缩进、行尾换行（`--check` 比对用）。"""
    payload = table.to_dict()
    payload["entries"] = [
        {key: entry[key] for key in _ENTRY_KEYS} for entry in payload["entries"]
    ]
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


_ENTRY_KEYS: tuple[str, ...] = (
    "engine",
    "source",
    "version",
    "browser_version",
    "platform",
    "arch",
    "url",
    "size_bytes",
    "sha256",
    "exe_relpath",
    "strip_top_dir",
)


def sort_entries(entries: list[lock_mod.LockEntry]) -> list[lock_mod.LockEntry]:
    return sorted(entries, key=lambda item: (item.engine, item.platform, item.arch))


def make_table(
    entries: list[lock_mod.LockEntry],
    *,
    generated_at: str | None = None,
) -> lock_mod.LockTable:
    return lock_mod.LockTable(
        schema_version=lock_mod.LOCK_SCHEMA_VERSION,
        generated_at=generated_at or date.today().isoformat(),
        generator="tools/gen_browser_lock.py",
        entries=tuple(sort_entries(entries)),
    )


# ================================================================ 真实下载与自证


def inspect_archive(path: Path, exe_relpath: str) -> tuple[int, str, str]:
    """算文件大小/sha256，并确认 `exe_relpath` 真的在压缩包里。

    返回 `(size_bytes, sha256, top_level)`；顶层目录取条目名的第一段（应唯一）。
    """
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)

    try:
        with zipfile.ZipFile(path) as archive:
            names = archive.namelist()
    except (zipfile.BadZipFile, OSError) as exc:
        raise GenerationError(f"{path} 不是合法 zip：{exc}") from exc

    if exe_relpath not in names:
        raise GenerationError(f"压缩包里没有 {exe_relpath}（{path.name}）")
    tops = {name.split("/", 1)[0] for name in names if name.split("/", 1)[0]}
    if len(tops) != 1:
        raise GenerationError(f"压缩包顶层目录不唯一：{sorted(tops)[:5]}")
    return size, digest.hexdigest(), tops.pop()


def download_artifact(
    url: str,
    dest: Path,
    *,
    timeout: float = 60.0,
    retries: int = 3,
    trust_env: bool = True,
) -> tuple[int, str]:
    """流式下载到 `dest` 并返回 `(size, sha256)`；失败按次重试（整包重下）。"""
    import httpx

    attempts = max(1, retries)
    last_error = "下载失败"
    for attempt in range(1, attempts + 1):
        digest = hashlib.sha256()
        size = 0
        started = time.monotonic()
        try:
            client = _client(httpx, timeout=timeout, trust_env=trust_env)
            with client, client.stream("GET", url) as response:
                if response.status_code >= 400:
                    raise GenerationError(f"HTTP {response.status_code}：{url}")
                expected = response.headers.get("content-length")
                with open(dest, "wb") as handle:
                    for chunk in response.iter_raw(1024 * 1024):
                        handle.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
            if expected is not None and int(expected) != size:
                raise GenerationError(f"大小不符：期望 {expected}，实际 {size}（{url}）")
            elapsed = max(time.monotonic() - started, 1e-6)
            print(
                f"  ✓ {dest.name} {size/1024/1024:.1f} MiB"
                f" @ {size/elapsed/1024/1024:.2f} MiB/s",
                file=sys.stderr,
            )
            return size, digest.hexdigest()
        except GenerationError:
            dest.unlink(missing_ok=True)
            raise
        except Exception as exc:  # noqa: BLE001 - 网络/磁盘异常都按可重试处理
            last_error = f"{type(exc).__name__}: {exc}"
            dest.unlink(missing_ok=True)
            print(f"  ! 第 {attempt}/{attempts} 次失败：{last_error}", file=sys.stderr)
            if trust_env and _proxy_config_broken(exc):
                # 典型场景：NO_PROXY 里写了 [::1] 之类 httpx 解析不了的条目。
                print("  ! 代理环境变量不可用，改为直连重试", file=sys.stderr)
                trust_env = False
                continue
            if attempt < attempts:
                time.sleep(min(2.0 * attempt, 8.0))
    raise GenerationError(f"下载失败（{attempts} 次）：{url}：{last_error}")


def _proxy_config_broken(exc: BaseException) -> bool:
    """判断异常是否来自「代理配置解析失败」（而不是真的网络不通）。"""
    text = str(exc).lower()
    return "invalid port" in text or "proxy" in text and "invalid" in text


def _client(httpx, *, timeout: float, trust_env: bool):
    """构造 httpx.Client；坏代理配置（如 `NO_PROXY=[::1]`）时退回直连。"""
    common = {
        "timeout": httpx.Timeout(connect=20.0, read=timeout, write=60.0, pool=20.0),
        "follow_redirects": True,
        "headers": {"User-Agent": "SCOPE-BrowserProvision-lockgen/1"},
    }
    try:
        return httpx.Client(trust_env=trust_env, **common)
    except (ValueError, httpx.InvalidURL):
        print("  ! 代理配置不可用，改为直连", file=sys.stderr)
        return httpx.Client(trust_env=False, **common)


def fetch_entry(
    entry: lock_mod.LockEntry,
    *,
    timeout: float = 60.0,
    retries: int = 3,
    trust_env: bool = True,
    cache_dir: Path | None = None,
) -> FetchResult:
    """下载并自证一条条目（`--live` 的单条工作单元，测试可注入替换）。"""
    filename = PurePosixPath(urlsplit(entry.url).path).name
    workdir = cache_dir or Path(tempfile.mkdtemp(prefix="browser-lock-"))
    workdir.mkdir(parents=True, exist_ok=True)
    target = workdir / filename
    try:
        if cache_dir is not None and target.is_file():
            size, digest = inspect_archive_size(target)
            print(f"  · 复用缓存 {filename}", file=sys.stderr)
        else:
            size, digest = download_artifact(
                entry.url, target, timeout=timeout, retries=retries, trust_env=trust_env
            )
        checked_size, checked_digest, top_level = inspect_archive(target, entry.exe_relpath)
        if (checked_size, checked_digest) != (size, digest):
            raise GenerationError(f"{filename} 下载后发生变化（并发写？）")
        return FetchResult(
            size_bytes=checked_size,
            sha256=checked_digest,
            top_level=top_level,
            exe_found=True,
        )
    finally:
        if cache_dir is None:
            shutil.rmtree(workdir, ignore_errors=True)


def inspect_archive_size(path: Path) -> tuple[int, str]:
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    return size, digest.hexdigest()


def verify_fetch(entry: lock_mod.LockEntry, result: FetchResult) -> None:
    """把一次真实下载的结论与条目布局对齐（顶层目录/exe 必须对上）。"""
    expected_top = expected_top_level_dir(entry.url)
    if not result.exe_found:
        raise GenerationError(f"压缩包里没有 {entry.exe_relpath}")
    if result.top_level != expected_top:
        raise GenerationError(
            f"顶层目录不符：期望 {expected_top!r}，实际 {result.top_level!r}（{entry.url}）"
        )
    if PurePosixPath(entry.exe_relpath).parts[0] != result.top_level:
        raise GenerationError(f"exe_relpath 与压缩包顶层不一致：{entry.exe_relpath}")


# ================================================================ 三种模式


def generate_live(
    *,
    output: Path,
    registry: str | os.PathLike[str] | None,
    jobs: int = 4,
    timeout: float = 60.0,
    retries: int = 3,
    trust_env: bool = True,
    cache_dir: Path | None = None,
) -> lock_mod.LockTable:
    """`--live`：联网拉 size/sha256，自证后写表；任何一条失败都不写。"""
    meta = playwright_metadata(registry)
    entries = build_entries(meta)
    print(
        f"Playwright：firefox {meta.firefox_revision} ({meta.firefox_version}) / "
        f"chromium {meta.chromium_revision} ({meta.chromium_version})",
        file=sys.stderr,
    )

    fetched: dict[tuple[str, str, str], FetchResult] = {}
    with ThreadPoolExecutor(max_workers=max(1, jobs)) as pool:
        futures = {
            pool.submit(
                fetch_entry,
                entry,
                timeout=timeout,
                retries=retries,
                trust_env=trust_env,
                cache_dir=cache_dir,
            ): entry
            for entry in entries
        }
        for future in as_completed(futures):
            entry = futures[future]
            result = future.result()  # 任何异常直接向上抛，不写半张表
            verify_fetch(entry, result)
            fetched[(entry.engine, entry.platform, entry.arch)] = result

    filled = [
        replace(
            entry,
            size_bytes=fetched[(entry.engine, entry.platform, entry.arch)].size_bytes,
            sha256=fetched[(entry.engine, entry.platform, entry.arch)].sha256,
        )
        for entry in entries
    ]
    table = make_table(filled)
    problems = table_problems(table)
    if problems:
        raise GenerationError("生成的表未通过自证：\n" + "\n".join(problems))
    write_table(table, output)
    return table


def write_table(table: lock_mod.LockTable, output: Path) -> Path:
    """原子写（tmp → os.replace）：构建中断不会留下半张表。"""
    output = Path(output)
    output.parent.mkdir(parents=True, exist_ok=True)
    payload = serialize(table)
    lock_mod.parse_lock(json.loads(payload))  # 写盘前再按运行期口径解析一次
    tmp = output.with_name(output.name + f".tmp-{os.getpid()}")
    try:
        tmp.write_text(payload, encoding="utf-8")
        os.replace(tmp, output)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise
    return output


def load_committed(output: Path) -> lock_mod.LockTable:
    path = Path(output)
    if not path.is_file():
        raise GenerationError(
            f"{path} 不存在：请先在能联网的机器上跑一次 --live 生成并入库"
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except ValueError as exc:
        raise GenerationError(f"{path} 不是合法 JSON：{exc}") from exc
    try:
        return lock_mod.parse_lock(data)
    except lock_mod.LockError as exc:
        raise GenerationError(f"{path} 未通过 lock 表校验：{exc}") from exc


def check_table(output: Path) -> list[str]:
    """`--check`：可解析 + 四平台齐全 + 每条自证 + 规范格式（CI 用）。"""
    path = Path(output)
    problems: list[str] = []
    try:
        table = load_committed(path)
    except GenerationError as exc:
        return [str(exc)]
    problems.extend(table_problems(table))
    canonical = serialize(table)
    try:
        current = path.read_text(encoding="utf-8")
    except OSError as exc:
        return problems + [f"读不到 {path}：{exc}"]
    if current != canonical:
        problems.append(
            f"{path} 不是规范格式（手改过或生成器版本不一致）；"
            f"请跑 --offline --write 重新规范化"
        )
    return problems


def offline_table(output: Path) -> tuple[lock_mod.LockTable, list[str]]:
    """`--offline`：不发网络，读出并校验现有表（可 --write 重规范）。"""
    table = load_committed(output)
    return table, table_problems(table)


# ================================================================ CLI


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gen_browser_lock.py",
        description="生成/校验 libs/browser_provision/browsers.lock.json（计划书 §5.1）",
    )
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT), help="表输出路径")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--live", action="store_true", help="联网拉取 size/sha256 并生成（默认）")
    mode.add_argument("--offline", action="store_true", help="不发网络：只校验现有表")
    mode.add_argument(
        "--check",
        action="store_true",
        help="CI 校验：可解析 + 四平台齐全 + exe 可反推",
    )
    parser.add_argument("--write", action="store_true", help="--offline 时按规范格式重写文件")
    parser.add_argument(
        "--print", dest="print_table", action="store_true", help="把规范 JSON 打到 stdout"
    )
    parser.add_argument("--jobs", type=int, default=4, help="并发下载数（--live）")
    parser.add_argument("--timeout", type=float, default=60.0, help="单次读取超时（秒）")
    parser.add_argument("--retries", type=int, default=3, help="单条下载重试次数")
    parser.add_argument("--cache-dir", default=None, help="产物缓存目录（重跑免重下）")
    parser.add_argument("--playwright-json", default=None, help="指定 browsers.json（默认取已安装包）")
    parser.add_argument("--no-proxy", action="store_true", help="忽略代理环境变量（直连）")
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    output = Path(args.output).expanduser()

    try:
        if args.check:
            problems = check_table(output)
            if problems:
                print("✗ lock 表校验失败：", file=sys.stderr)
                for problem in problems:
                    print(f"  - {problem}", file=sys.stderr)
                return 1
            table = load_committed(output)
            print(
                f"✓ {output} 校验通过：{len(table.entries)} 条，"
                f"覆盖 {len(lock_mod.required_matrix())} 个 engine×platform×arch 组合"
            )
            return 0

        if args.offline:
            table, problems = offline_table(output)
            if problems:
                print("✗ lock 表存在问题：", file=sys.stderr)
                for problem in problems:
                    print(f"  - {problem}", file=sys.stderr)
                return 1
            if args.write:
                write_table(table, output)
                print(f"✓ 已按规范格式重写 {output}")
            if args.print_table:
                sys.stdout.write(serialize(table))
            if not args.write and not args.print_table:
                print(f"✓ {output} 可解析，{len(table.entries)} 条，四平台齐全")
            return 0

        # 默认 = --live
        table = generate_live(
            output=output,
            registry=args.playwright_json,
            jobs=args.jobs,
            timeout=args.timeout,
            retries=args.retries,
            trust_env=not args.no_proxy,
            cache_dir=Path(args.cache_dir) if args.cache_dir else None,
        )
    except GenerationError as exc:
        print(f"✗ {exc}", file=sys.stderr)
        return 2

    if args.print_table:
        sys.stdout.write(serialize(table))
    print(
        f"✓ 已写入 {output}：{len(table.entries)} 条，"
        f"{table.generated_at}，覆盖 {len(lock_mod.required_matrix())} 个组合"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
