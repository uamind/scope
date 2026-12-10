"""流式下载 + Range 续传 + 摘要校验（计划书 §5.2 / §5.4 / §5.5）。

状态机里的 `downloading`/`verifying` 两步都在这里实现，但**失败语义**分开：

- `download()` 只负责「把字节弄到磁盘」：流式写 `*.part`、中断保留、`Range`
  续传、5xx/超时按指数退避重试（3 次尝试），4xx 直接失败；
- `verify_artifact()` 负责「这份字节对不对」：大小 + sha256 流式计算
  （不整文件进内存），**摘要不符直接删除产物**（坏包既不进 manifest，也不
  留着让下次续传出错）。

设计取舍（改动前先读）：

- **同步 httpx.Client**：计划书写的是 `AsyncClient`。本层按 §3.1 的约定在
  **独立子进程**里跑（GUI 主线程不被百兆下载卡住），同步实现少一层 event loop
  生命周期，行为口径（Range/退避/流式/超时）与计划书完全一致；
- **只重试 5xx 与超时/网络错误**（§5.2）：4xx 是配置问题，重试没有意义；
  416 单独处理——只有「本地 `.part` 恰好等于期望大小」时才当成功；
- **可注入一切外部依赖**：`transport`（httpx.MockTransport）、`sleep`（测试
  不真的等 1s/2s）、`timeout`、`chunk_size`；文件系统用显式路径，测试用
  `tmp_path` 即可，无需全局 monkeypatch；
- **代理只有一个开关**：`trust_env`（由 `browserDownloadProxy` 决定，见
  `install.download_trust_env`），客户端统一由 `build_client()` 构造；需要断言
  或替换客户端时注入 `client_factory`，不要在别处直接 `httpx.Client(...)`；
- **中断保留 `.part`**（§5.2：取消/超时保留 .part 供下次续传），失败清理只
  允许删 `*.part` 与 `>24h` 的 `*.tmp-*`（§5.5，见 `install.cleanup_stale`）；
- **进度回调异常不外溢**：进度用于 UI，回调抛错不应该让下载失败（吞掉并继续）。
"""

from __future__ import annotations

import hashlib
import os
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

import httpx

from . import errors
from . import types as bp

__all__ = [
    "BACKOFF_BASE_SECONDS",
    "CHUNK_SIZE",
    "DEFAULT_TIMEOUT",
    "MAX_ATTEMPTS",
    "PART_SUFFIX",
    "PROXY_ENV_KEYS",
    "USER_AGENT",
    "WININET_KEY",
    "ArtifactInfo",
    "ClientFactory",
    "DownloadProgress",
    "DownloadResult",
    "backoff_seconds",
    "build_client",
    "detect_system_proxy",
    "download",
    "environment_proxy",
    "sha256_file",
    "verify_artifact",
]

#: 单次读取的块大小：256KB 在「进度够细」与「syscall 够少」之间取平衡。
CHUNK_SIZE: int = 256 * 1024

#: 总尝试次数（初试 + 2 次退避重试）；§5.2「3 次指数退避」按此口径实现。
MAX_ATTEMPTS: int = 3

#: 退避基数（秒）：第 n 次失败后等待 `BACKOFF_BASE * 2**(n-1)`，即 1s、2s。
BACKOFF_BASE_SECONDS: float = 1.0

#: 断点续传文件后缀（§3.5：`downloads/*.part`）。
PART_SUFFIX: str = ".part"

USER_AGENT: str = "SCOPE-BrowserProvision/1"

#: 默认超时：连接 15s、读 60s、写 30s（大包在慢网下也不至于 30s 就断）。
DEFAULT_TIMEOUT = httpx.Timeout(connect=15.0, read=60.0, write=30.0, pool=15.0)

ProgressCallback = Callable[["DownloadProgress"], None]
RetryCallback = Callable[[int, str], None]
SleepFn = Callable[[float], None]
#: 客户端工厂签名：测试注入它来断言 `trust_env`（`browserDownloadProxy` 的执行点）。
ClientFactory = Callable[..., httpx.Client]


@dataclass(frozen=True, slots=True)
class DownloadProgress:
    """一次进度回调；`total` 未知时为 None（服务端没给 Content-Length）。"""

    downloaded: int
    total: int | None
    attempt: int
    resumed_from: int = 0

    @property
    def fraction(self) -> float | None:
        if not self.total or self.total <= 0:
            return None
        return min(self.downloaded / self.total, 1.0)


@dataclass(frozen=True, slots=True)
class DownloadResult:
    """下载完成（此时文件已在 `path`，没有 `.part` 残留）。"""

    path: Path
    size_bytes: int
    attempts: int
    resumed_from: int = 0


@dataclass(frozen=True, slots=True)
class ArtifactInfo:
    """校验结果：大小与流式计算出的 sha256。"""

    path: Path
    size_bytes: int
    sha256: str


class _Retryable(Exception):
    """内部信号：本次失败值得退避重试（5xx / 超时 / 中途断流 / 416 需重下）。"""


class _AlreadyComplete(Exception):
    """内部信号：服务端 416 且本地 `.part` 已等于期望大小。"""


def build_client(
    *,
    transport: httpx.BaseTransport | None = None,
    timeout: httpx.Timeout | float | None = None,
    trust_env: bool = True,
    headers: Mapping[str, str] | None = None,
    proxy: str | None = None,
) -> httpx.Client:
    """构造下载用 `httpx.Client`——**本模块唯一的客户创建点**。

    `trust_env` 直接对应 `setting.ini: browserDownloadProxy`（计划书 §5.4）：
    `system` 交给 httpx 读环境变量（True），`none` 与「无任务上下文的 task」
    走直连（False）。测试通过替换本函数断言取值，生产侧不需要 monkeypatch httpx。

    `proxy` 是 Windows 的补丁入口：`trust_env=True` 只读环境变量，读不到
    IE/WinINET 里的系统代理（真机验证：`ProxyEnable=1` + 无 `HTTPS_PROXY` 时
    `system` 模式照样直连并被重置）。install 层探测到 WinINET 代理后从这里显式传入，
    httpx 会用它覆盖所有请求的代理。
    """
    kwargs: dict[str, object] = {
        "transport": transport,
        "timeout": timeout if timeout is not None else DEFAULT_TIMEOUT,
        "follow_redirects": True,
        "trust_env": trust_env,
        "headers": {"User-Agent": USER_AGENT, **dict(headers or {})},
    }
    if proxy:
        kwargs["proxy"] = proxy
    return httpx.Client(**kwargs)  # type: ignore[arg-type]


# ---------------------------------------------------------------- 系统代理

#: 代理环境变量（顺序 = 优先级）：httpx 的 `trust_env=True` 只读这些，
#: 而 Windows 上真正的「系统代理」在 IE/WinINET 的注册表里——这正是真机
#: 100% 失败的原因（`WinError 10054` 直连被重置，环境变量却是空的）。
PROXY_ENV_KEYS: tuple[str, ...] = (
    "HTTPS_PROXY",
    "https_proxy",
    "HTTP_PROXY",
    "http_proxy",
    "ALL_PROXY",
    "all_proxy",
)

#: IE/WinINET 代理设置的注册表项（HKCU）：`ProxyEnable`/`ProxyServer`/`ProxyOverride`。
WININET_KEY: str = r"Software\Microsoft\Windows\CurrentVersion\Internet Settings"

#: 注册表读取签名：`值名 -> 字符串值或 None`；测试注入字典，不需要真注册表。
RegistryReader = Callable[[str], "str | None"]


def environment_proxy(environ: Mapping[str, str] | None = None) -> str | None:
    """环境变量里的代理（https 变体优先）；空白按未设置处理。"""
    env = os.environ if environ is None else environ
    for key in PROXY_ENV_KEYS:
        value = (env.get(key) or "").strip()
        if value:
            return value
    return None


def _read_wininet_value(name: str) -> str | None:
    """默认注册表读取（只读 HKCU\\...\\Internet Settings）；任何异常按「没有」处理。"""
    try:
        import winreg
    except ImportError:  # 非 Windows
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, WININET_KEY) as key:
            value, _ = winreg.QueryValueEx(key, name)
    except OSError:  # 键不存在 / 权限不足
        return None
    if isinstance(value, int):  # ProxyEnable 是 DWORD
        return str(value)
    return str(value).strip() if value is not None else None


def _parse_proxy_server(raw: str) -> str | None:
    r"""`host:port` / `http=host:port;https=host:port` → `http://host:port`。

    多协议形式按「https → http → 第一个」取一个：我们只下载 https 资源，
    但 httpx 的 `proxy=` 只接受单个 proxy，挑 https 项最贴合实际链路。
    """
    text = (raw or "").strip()
    if not text:
        return None
    if "=" in text:
        mapping: dict[str, str] = {}
        for part in text.split(";"):
            scheme, separator, value = part.partition("=")
            if not separator:
                continue
            scheme, value = scheme.strip().lower(), value.strip()
            if scheme and value:
                mapping[scheme] = value
        chosen = mapping.get("https") or mapping.get("http") or next(iter(mapping.values()), None)
        if not chosen:
            return None
        text = chosen
    if "://" in text:
        return text
    return f"http://{text}"


def _matches_proxy_override(host: str, override: str) -> bool:
    """`ProxyOverride` 匹配：精确主机、`*.suffix` 通配、`<local>`（无点主机名）。"""
    target = host.strip().lower()
    for pattern in (item.strip().lower() for item in override.split(";")):
        if not pattern:
            continue
        if pattern == "<local>":
            if "." not in target:
                return True
            continue
        if pattern.startswith("*."):
            if target.endswith(pattern[1:]):
                return True
            continue
        if pattern == target:
            return True
    return False


def detect_system_proxy(
    platform_name: str | None = None,
    environ: Mapping[str, str] | None = None,
    registry_reader: RegistryReader | None = None,
    *,
    target_host: str | None = None,
) -> str | None:
    """探测本次下载可用的「系统代理」URL；纯函数（除注入的注册表读取外零 IO）。

    优先级与口径（真机验证：Windows 上 `trust_env=True` 读不到 IE 代理）：

    1. **环境变量优先**（`HTTPS_PROXY` 等）：命中就原样返回——httpx 的
       `trust_env=True` 本来就会读它，这里复用同一个值只为日志与失败提示；
    2. **Windows**：环境变量缺失时读 `HKCU\\...\\Internet Settings` 的
       `ProxyEnable`/`ProxyServer`。`ProxyEnable` 必须为 1；`ProxyServer`
       支持 `host:port` 与 `http=host:port;https=host:port` 两种写法；
    3. **macOS / Linux 只认环境变量**：macOS 的系统代理在 SystemConfiguration、
       Linux 在 GNOME/KDE 的 gsettings 里，读取它们属于另一项工作（本轮不碰）；
       所以非 Windows 平台在环境变量缺失时返回 None——**别误以为
       `browserDownloadProxy=system` 在 macOS 上会读「系统设置里的代理」**；
    4. `ProxyOverride`：只有传了 `target_host` 才匹配（精确名 / `*.suffix` /
       `<local>`）；不传时忽略——调用点只需要知道「有没有可用代理」。
    """
    env_proxy = environment_proxy(environ)
    if env_proxy:
        return env_proxy

    platform = bp.normalize_platform(platform_name)
    if platform != "win32":
        return None

    reader = registry_reader or _read_wininet_value
    enabled = (reader("ProxyEnable") or "").strip().lower()
    if enabled not in {"1", "true", "yes"}:
        return None
    proxy = _parse_proxy_server(reader("ProxyServer") or "")
    if not proxy:
        return None

    override = (reader("ProxyOverride") or "").strip()
    if target_host and override and _matches_proxy_override(target_host, override):
        return None
    return proxy


def backoff_seconds(attempt: int) -> float:
    """第 `attempt` 次失败后的等待秒数（指数退避，1s、2s、4s…）。"""
    return BACKOFF_BASE_SECONDS * (2 ** max(attempt - 1, 0))


def _safe_size(path: Path) -> int:
    try:
        return path.stat().st_size
    except OSError:
        return 0


def _content_length(response: httpx.Response) -> int | None:
    raw = response.headers.get("content-length")
    if not raw:
        return None
    try:
        value = int(raw)
    except ValueError:
        return None
    return value if value >= 0 else None


def _notify(callback: ProgressCallback | None, progress: DownloadProgress) -> None:
    """进度回调是 UI 的事，抛错不能把下载带崩（只影响本次回调）。"""
    if callback is None:
        return
    try:
        callback(progress)
    except Exception:  # noqa: BLE001 - 故意吞掉 UI 回调异常
        pass


def _iter_body(response: httpx.Response, chunk_size: int):
    """按「尽量不缓冲」的方式迭代响应体。

    `httpx.Response.iter_bytes(chunk_size)` 内部有 `ByteChunker`：不足一块的数据
    会一直留在内存里，**中途断流时已收到的字节会丢**（续传因此退化为从 0 开始）。
    这里对未压缩响应改用 `iter_raw(chunk_size=None)` 逐块落盘；只有响应真的带
    `Content-Encoding` 时才退回 `iter_bytes`（压缩流必须先解压，最多丢一块进度）。
    """
    encoding = (response.headers.get("content-encoding") or "").strip().lower()
    already_buffered = response.is_stream_consumed  # 例如 MockTransport 用 content= 构造
    if already_buffered or encoding not in {"", "identity"}:
        # 已经读进内存 / 压缩响应：只能走 iter_bytes（它同时支持这两种情况）。
        yield from response.iter_bytes(chunk_size)
        return
    yield from response.iter_raw(chunk_size=None)


def _fetch(
    client: httpx.Client,
    url: str,
    part: Path,
    offset: int,
    expected_size: int,
    *,
    chunk_size: int,
    attempt: int,
    on_progress: ProgressCallback | None,
) -> int:
    """一次下载尝试；返回最终字节数，失败按类型抛 `_Retryable` 或 `DownloadError`。"""
    headers: dict[str, str] = {"Range": f"bytes={offset}-"} if offset > 0 else {}
    try:
        with client.stream("GET", url, headers=headers) as response:
            status = response.status_code

            if status == 416:
                if expected_size and offset == expected_size:
                    raise _AlreadyComplete()
                if offset > 0:
                    # 本地 .part 与服务端不一致：丢掉它，下一轮从头下。
                    part.unlink(missing_ok=True)
                    raise _Retryable("HTTP 416：丢弃 .part 后重下")
                raise errors.DownloadError("HTTP 416 且没有可续传的 .part")

            if status >= 500:
                raise _Retryable(f"HTTP {status}")
            if status >= 400:
                raise errors.DownloadError(f"HTTP {status}（{url}）")

            if status == 206:
                mode = "ab"
                base = offset
            elif status == 200:
                mode = "wb"  # 服务端忽略 Range：从头写，避免重复字节
                base = 0
            else:
                raise errors.DownloadError(f"意外的 HTTP {status}")

            length = _content_length(response)
            total = expected_size or (base + length if length is not None else None)
            written = base
            with open(part, mode) as handle:
                for chunk in _iter_body(response, chunk_size):
                    if not chunk:
                        continue
                    handle.write(chunk)
                    handle.flush()
                    written += len(chunk)
                    _notify(
                        on_progress,
                        DownloadProgress(
                            downloaded=written,
                            total=total,
                            attempt=attempt,
                            resumed_from=base,
                        ),
                    )
                handle.flush()
                os.fsync(handle.fileno())
            return written
    except (httpx.TimeoutException, httpx.NetworkError, httpx.RemoteProtocolError) as exc:
        raise _Retryable(f"网络/超时：{exc.__class__.__name__}: {exc}") from exc
    except OSError as exc:  # 本地磁盘/权限问题不是「等一等就好」，不重试
        raise errors.DownloadError(f"本地写入失败：{exc}") from exc


def download(
    url: str,
    dest: str | os.PathLike[str],
    *,
    expected_size: int = 0,
    transport: httpx.BaseTransport | None = None,
    timeout: httpx.Timeout | float | None = None,
    headers: Mapping[str, str] | None = None,
    on_progress: ProgressCallback | None = None,
    on_retry: RetryCallback | None = None,
    sleep: SleepFn | None = None,
    max_attempts: int = MAX_ATTEMPTS,
    chunk_size: int = CHUNK_SIZE,
    client: httpx.Client | None = None,
    trust_env: bool = True,
    proxy: str | None = None,
    client_factory: ClientFactory | None = None,
) -> DownloadResult:
    """把 `url` 流式下载到 `dest`（`*.part` 续传，成功后原子改名）。

    参数：
        expected_size：lock 表里的大小；已知时用于 416 判定与完成校验。
        transport：`httpx.MockTransport` 等，测试注入。
        on_retry：`(第几次失败, 原因)`，安装层用它发 `retrying` 事件。

    异常：
        `errors.DownloadError`（download_failed）：4xx、重试耗尽、大小不符。
    """
    target = Path(dest)
    target.parent.mkdir(parents=True, exist_ok=True)
    part = Path(str(target) + PART_SUFFIX)
    sleep_fn = sleep or time.sleep

    owns_client = client is None
    if client is None:
        factory = client_factory or build_client
        client = factory(
            transport=transport,
            timeout=timeout,
            trust_env=trust_env,
            headers=headers,
            proxy=proxy,
        )

    attempts = 0
    resumed_from = 0
    last_error = "下载失败"
    #: 最后一次失败是否属于「连接类」（5xx/超时/断流/截断）：install 用它决定
    #: 要不要提示「检测到系统代理…用 browserDownloadProxy=system 重试」。
    network_failure = False
    try:
        while attempts < max(1, max_attempts):
            attempts += 1
            offset = _safe_size(part)
            if expected_size and offset > expected_size:
                # 本地 .part 比期望还大：只能是坏数据，丢掉重下。
                part.unlink(missing_ok=True)
                offset = 0
            if attempts == 1:
                resumed_from = offset
            try:
                _fetch(
                    client,
                    url,
                    part,
                    offset,
                    expected_size,
                    chunk_size=chunk_size,
                    attempt=attempts,
                    on_progress=on_progress,
                )
            except _AlreadyComplete:
                pass  # 本地 .part 已经完整，直接进校验
            except _Retryable as exc:
                last_error = str(exc)
                network_failure = True
                if attempts >= max_attempts:
                    break
                if on_retry is not None:
                    on_retry(attempts, last_error)
                sleep_fn(backoff_seconds(attempts))
                continue

            size = _safe_size(part)
            if expected_size and size != expected_size:
                # 服务端提前收尾（截断）：保留 .part，用 Range 续传补齐。
                last_error = f"大小不符：期望 {expected_size}，实际 {size}"
                network_failure = True  # 截断传输同样值得提示「换代理试试」
                if attempts >= max_attempts:
                    break
                if on_retry is not None:
                    on_retry(attempts, last_error)
                sleep_fn(backoff_seconds(attempts))
                continue

            os.replace(part, target)
            return DownloadResult(
                path=target,
                size_bytes=size,
                attempts=attempts,
                resumed_from=resumed_from,
            )
    finally:
        if owns_client:
            client.close()

    raise errors.DownloadError(
        last_error,
        extra={"attempts": attempts, "network": network_failure},
    )


def sha256_file(path: str | os.PathLike[str], *, chunk_size: int = CHUNK_SIZE) -> tuple[str, int]:
    """流式算 sha256（返回 (hex, 字节数)）；不把整包读进内存。"""
    digest = hashlib.sha256()
    size = 0
    with open(path, "rb") as handle:
        while True:
            chunk = handle.read(chunk_size)
            if not chunk:
                break
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def verify_artifact(
    path: str | os.PathLike[str],
    *,
    expected_size: int = 0,
    expected_sha256: str = "",
) -> ArtifactInfo:
    """校验大小与 sha256；不符**删除产物**并抛错（坏包不进 manifest，也不留着续传）。

    `expected_sha256` 为空时只算摘要不比对（CfT 走 TOFU，由 install 写回 manifest）。
    """
    target = Path(path)
    if not target.is_file():
        raise errors.DownloadError(f"产物不存在：{target}", reason="artifact_missing")

    size = _safe_size(target)
    if expected_size and size != expected_size:
        target.unlink(missing_ok=True)
        raise errors.DownloadError(f"大小不符：期望 {expected_size}，实际 {size}")

    digest, size = sha256_file(target)
    if expected_sha256 and digest != expected_sha256.strip().lower():
        target.unlink(missing_ok=True)
        raise errors.ChecksumMismatch(
            f"sha256 不符：期望 {expected_sha256[:12]}…，实际 {digest[:12]}…"
        )
    return ArtifactInfo(path=target, size_bytes=size, sha256=digest)
