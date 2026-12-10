"""浏览器供给层的数据契约（计划书 §3.2 / §4.2 / 附录 B）。

本模块只放**数据结构与常量**，不做任何 IO，也不 import 其它供给层模块，
因此 `candidates` / `validate` / `resolve` 可以任意顺序 import 而不成环。

设计约束（改动前先读计划书 §4.2）：

- `BrowserCandidate` 的字段与计划书 §4.2 逐字一致；加字段会同时让 manifest、
  API（`/api/v1/browsers`）、GUI 三处契约漂移，必须先改计划书与契约测试；
- `ok` 的语义是「**通过全部硬闸门**」。`arch_mismatch`（Rosetta 可跑）与
  macOS 隔离位属于**降权/告警**，不算淘汰——见 `validate.py` 的闸门注释；
- `reason` 在 `ok=False` 时取 §4.2 枚举值（机读、进 API `details.reason`）；
  `REASON_UNVALIDATED` 是本层内部状态（`candidates` 产物还没过闸门），
  不属于闸门失败原因；
- `detail` 只进日志/UI，**不进 API 契约**：可以写中文、可以随时改；
- 引擎名/来源名/通道名用字符串常量而不是 Enum：ini、manifest、API、lock 表
  四处都按字面量对齐，Enum 只会多出一层 `.value` 转换点。
"""

from __future__ import annotations

import platform
import sys
from dataclasses import dataclass

__all__ = [
    "CHANNELS",
    "CHANNEL_BETA",
    "CHANNEL_DEV",
    "CHANNEL_EDGE",
    "CHANNEL_LEGACY",
    "CHANNEL_RANK",
    "CHANNEL_STABLE",
    "CHANNEL_UNKNOWN",
    "DEFAULT_CHANNEL_RANK",
    "ENGINES",
    "ENGINE_CHROMIUM",
    "ENGINE_FIREFOX",
    "INSTALL_STATES",
    "REASONS",
    "REASON_ARCH_MISMATCH",
    "REASON_BAD_MAGIC",
    "REASON_NOT_EXECUTABLE",
    "REASON_NOT_FOUND",
    "REASON_NOT_PLAYWRIGHT_BUILD",
    "REASON_OK",
    "REASON_PROBE_FAILED",
    "REASON_QUARANTINED",
    "REASON_SOURCE_NOT_ALLOWED",
    "REASON_UNVALIDATED",
    "REASON_VERSION_NOT_INSTALLED",
    "REASON_VERSION_UNPARSABLE",
    "REASON_WORLD_WRITABLE",
    "SELECTION_ALL_REJECTED",
    "SELECTION_NO_CANDIDATE",
    "SOURCES",
    "SOURCE_CUSTOM_ENV",
    "SOURCE_CUSTOM_INI",
    "SOURCE_LEGACY_BUNDLED",
    "SOURCE_MANAGED",
    "SOURCE_PLAYWRIGHT_CACHE",
    "SOURCE_RANK",
    "SOURCE_SYSTEM",
    "BrowserCandidate",
    "BrowserRecord",
    "EngineStatus",
    "HostInfo",
    "InstallRequest",
    "InstallResult",
    "host_info",
    "normalize_arch",
    "normalize_platform",
]

# ---------------------------------------------------------------- 引擎

#: Chromium 家族（Chrome / Chromium / Edge / Brave，走 nodriver + CDP）。
ENGINE_CHROMIUM: str = "chromium"
#: Firefox（**只认应用托管的 Playwright 专用构建**，见计划书 §3.4）。
ENGINE_FIREFOX: str = "firefox"
ENGINES: tuple[str, ...] = (ENGINE_CHROMIUM, ENGINE_FIREFOX)

# ---------------------------------------------------------------- 来源

#: 环境变量显式指定（`SCOPE_BROWSER_CHROME_PATH` / `..._FIREFOX_PATH`，旧名仍生效）。
SOURCE_CUSTOM_ENV: str = "custom_env"
#: `setting.ini` 的 `browserChromePath` / `browserFirefoxPath`。
SOURCE_CUSTOM_INI: str = "custom_ini"
#: 应用托管安装（`<runtime>/browsers/<engine>/<version>/...`，manifest 登记）。
SOURCE_MANAGED: str = "managed"
#: Playwright 浏览器缓存（`ms-playwright/{chromium,firefox}-<rev>`，可复用可迁移）。
SOURCE_PLAYWRIGHT_CACHE: str = "playwright_cache"
#: 系统安装（Chrome > Chromium > Edge；stable > beta > dev）。
SOURCE_SYSTEM: str = "system"
#: 老用户 exe 旁的随包 `firefox/`（只读兼容，UI 提示迁移）。
SOURCE_LEGACY_BUNDLED: str = "legacy_bundled"
SOURCES: tuple[str, ...] = (
    SOURCE_CUSTOM_ENV,
    SOURCE_CUSTOM_INI,
    SOURCE_MANAGED,
    SOURCE_PLAYWRIGHT_CACHE,
    SOURCE_SYSTEM,
    SOURCE_LEGACY_BUNDLED,
)

#: 来源优先级（计划书 §3.3，数字越小越优先）。未知来源排在最后而不是报错：
#: 未来新增来源时旧版本仍能给出确定顺序（排在末尾），不会打乱既有选择。
SOURCE_RANK: dict[str, int] = {
    SOURCE_CUSTOM_ENV: 1,
    SOURCE_CUSTOM_INI: 2,
    SOURCE_MANAGED: 3,
    SOURCE_PLAYWRIGHT_CACHE: 4,
    SOURCE_SYSTEM: 5,
    SOURCE_LEGACY_BUNDLED: 6,
}

#: 未知来源的排序位次（排在所有已知来源之后，且彼此同分）。
DEFAULT_SOURCE_RANK: int = len(SOURCE_RANK) + 1

# ---------------------------------------------------------------- 通道

CHANNEL_STABLE: str = "stable"
CHANNEL_UNKNOWN: str = "unknown"
CHANNEL_EDGE: str = "edge"
CHANNEL_BETA: str = "beta"
CHANNEL_DEV: str = "dev"
CHANNEL_LEGACY: str = "legacy"
CHANNELS: tuple[str, ...] = (
    CHANNEL_STABLE,
    CHANNEL_UNKNOWN,
    CHANNEL_EDGE,
    CHANNEL_BETA,
    CHANNEL_DEV,
    CHANNEL_LEGACY,
)

#: 通道排序（计划书 §3.3 规则 3 的 stable 0 / unknown 1 / beta 2 / dev 3 原样保留，
#: 只是给 §4.2 里额外的两个取值补位置）：
#:
#: - `edge` 插在 unknown 之后、beta 之前：Edge 是稳定的正式版，但语义上让位给
#:   「未知通道的 Chromium」，从而得到 §4.1 要求的 Chrome > Chromium > Edge；
#: - `legacy` 排最后：随包遗留只是兼容通道，永远不该盖过真正的安装。
CHANNEL_RANK: dict[str, int] = {
    CHANNEL_STABLE: 0,
    CHANNEL_UNKNOWN: 1,
    CHANNEL_EDGE: 2,
    CHANNEL_BETA: 3,
    CHANNEL_DEV: 4,
    CHANNEL_LEGACY: 5,
}

#: 未知通道字符串按 `unknown` 处理（新增通道名不会让候选被排到最前）。
DEFAULT_CHANNEL_RANK: int = CHANNEL_RANK[CHANNEL_UNKNOWN]

# ---------------------------------------------------------------- 原因（§4.2）

REASON_OK: str = "ok"
#: 本层内部状态：`candidates` 刚枚举出来、还没过闸门（不属于闸门失败原因）。
REASON_UNVALIDATED: str = "unvalidated"
REASON_NOT_FOUND: str = "not_found"
REASON_NOT_EXECUTABLE: str = "not_executable"
REASON_BAD_MAGIC: str = "bad_magic"
REASON_ARCH_MISMATCH: str = "arch_mismatch"
REASON_QUARANTINED: str = "quarantined"
REASON_VERSION_UNPARSABLE: str = "version_unparsable"
REASON_NOT_PLAYWRIGHT_BUILD: str = "not_playwright_build"
REASON_WORLD_WRITABLE: str = "world_writable"
REASON_PROBE_FAILED: str = "probe_failed"

#: 候选级原因：被 `browserSource` 过滤掉（**不是** §4.2 闸门原因，**不进**错误码表）。
#: 过滤发生在判定之后、选择之前：候选本身是好的，只是当前设置不允许用它。
REASON_SOURCE_NOT_ALLOWED: str = "source_not_allowed"

#: 候选级原因：与 `browserPinnedVersion` 不符（复用 manifest.resolve_version 的
#: `version_not_installed` 词表；同样**不属于** §4.2 闸门原因）。
REASON_VERSION_NOT_INSTALLED: str = "version_not_installed"

#: 闸门/探针失败原因全集（与计划书 §4.2 的枚举逐字对齐）。
REASONS: frozenset[str] = frozenset(
    {
        REASON_NOT_FOUND,
        REASON_NOT_EXECUTABLE,
        REASON_BAD_MAGIC,
        REASON_ARCH_MISMATCH,
        REASON_QUARANTINED,
        REASON_VERSION_UNPARSABLE,
        REASON_NOT_PLAYWRIGHT_BUILD,
        REASON_WORLD_WRITABLE,
        REASON_PROBE_FAILED,
    }
)

#: 选择层原因（**不是**候选原因）：一个候选都没有。
SELECTION_NO_CANDIDATE: str = "no_candidate"
#: 选择层原因：有候选但全部被闸门淘汰。
SELECTION_ALL_REJECTED: str = "all_rejected"

# ---------------------------------------------------------------- 安装状态机（§5.2）

#: 安装状态机的合法状态值；T4 的 `install.py` 只能在这些值之间迁移。
INSTALL_STATES: tuple[str, ...] = (
    "idle",
    "precheck",
    "downloading",
    "verifying",
    "extracting",
    "registering",
    "probing",
    "retrying",
    "ready",
    "failed",
    "cancelled",
)

# ---------------------------------------------------------------- 平台与架构归一


def normalize_platform(platform_name: str | None = None) -> str:
    """把 `sys.platform` 一类的平台名归一到 `win32` / `darwin` / `linux`。

    其它值原样返回（例如 `freebsd13`），调用方据此走「不支持」分支而不是
    猜一个最像的平台——猜错的代价是拿 Windows 的路径表去判 Linux。
    """
    name = platform_name or sys.platform
    if name.startswith("win"):
        return "win32"
    if name.startswith("linux"):
        return "linux"
    return name


def normalize_arch(machine: str | None = None) -> str:
    """把 CPU 架构名归一到 `arm64` / `x86_64` / `x86`；无法识别返回空串。

    归一表覆盖三平台的实际写法：`arm64`/`aarch64`、`AMD64`/`x86_64`/`x64`、
    `i386`/`x86`/`i686`。空串表示「未知」，`resolve` 把它当同分处理（不降权）。
    """
    value = (machine or "").strip().lower()
    if not value:
        return ""
    if value in {"arm64", "aarch64", "arm64e"}:
        return "arm64"
    if value in {"x86_64", "amd64", "x64", "x86-64"}:
        return "x86_64"
    if value in {"x86", "i386", "i486", "i586", "i686", "ia32", "win32"}:
        return "x86"
    return value


@dataclass(frozen=True, slots=True)
class HostInfo:
    """宿主信息：判定层需要的一切平台事实都必须从这里注入（纯函数约定）。

    `arch` 是归一后的值（见 `normalize_arch`）；测试注入 `platform_name="win32"`
    就能在 macOS 上跑 Windows 分支，不需要真的换机器。
    """

    platform_name: str
    arch: str
    python: str = ""

    @property
    def is_windows(self) -> bool:
        return self.platform_name == "win32"

    @property
    def is_macos(self) -> bool:
        return self.platform_name == "darwin"

    @property
    def is_posix(self) -> bool:
        return self.platform_name != "win32"


def host_info(
    platform_name: str | None = None,
    arch: str | None = None,
) -> HostInfo:
    """构造宿主信息；两个参数都可注入（缺省取本机真实值）。"""
    return HostInfo(
        platform_name=normalize_platform(platform_name),
        arch=normalize_arch(arch or platform.machine()),
        python=platform.python_version(),
    )


# ---------------------------------------------------------------- 候选（§4.2）


@dataclass(frozen=True, slots=True)
class BrowserCandidate:
    """一个「可能能用」的浏览器可执行文件（探测层产物，判定层消费）。

    字段与计划书 §4.2 逐字一致，顺序也一致（测试里常用位置参数构造）。
    `ok/reason/detail` 三个字段由 `validate.py` 覆写；`candidates.py` 只填
    `ok=False, reason=REASON_UNVALIDATED`。
    """

    engine: str
    source: str
    path: str
    channel: str
    version: str | None = None
    arch: str | None = None
    ok: bool = False
    reason: str = REASON_UNVALIDATED
    detail: str = ""

    @property
    def label(self) -> str:
        """日志/UI 用的短标识：`system stable 145.0.7632.46` 这类。"""
        return f"{self.source} {self.channel} {self.version or '未知版本'}"


# ---------------------------------------------------------------- 清单（附录 B.1）


@dataclass(frozen=True, slots=True)
class BrowserRecord:
    """manifest 里一条安装记录（附录 B.1 的 `installs[]`）。

    `path` 在 manifest 里是**相对 `browsers/` 的路径**（便于整目录搬家），
    由 `manifest.py` 负责拼绝对路径；本层只搬运字符串，不碰文件系统。
    """

    version: str
    path: str
    browser_version: str | None = None
    source: str = SOURCE_MANAGED
    sha256: str = ""
    size_bytes: int = 0
    installed_at: str = ""
    verified_at: str = ""
    status: str = "ok"
    leases: tuple[str, ...] = ()

    @property
    def ok(self) -> bool:
        """只有 status=ok 的记录才允许被启动链路选中。"""
        return self.status == "ok"


@dataclass(frozen=True, slots=True)
class EngineStatus:
    """一个引擎的清单视图（`status()` / `GET /api/v1/browsers` 的数据源）。"""

    engine: str
    selected: str | None = None
    installs: tuple[BrowserRecord, ...] = ()

    def find(self, version: str) -> BrowserRecord | None:
        for record in self.installs:
            if record.version == version:
                return record
        return None


# ---------------------------------------------------------------- 安装请求/结果（§5.2 / §7.1）


@dataclass(frozen=True, slots=True)
class InstallRequest:
    """一次安装请求（CLI/API/GUI 共用的入参形状）。"""

    engine: str
    source: str = SOURCE_MANAGED
    version: str | None = None
    mirror: str | None = None
    offline_dir: str | None = None
    skip_probe: bool = False


@dataclass(frozen=True, slots=True)
class InstallResult:
    """一次安装的结果（成功也可能带 `detail`，例如探针警告）。"""

    engine: str
    state: str
    ok: bool
    version: str | None = None
    path: str | None = None
    reason: str = ""
    detail: str = ""

    def __post_init__(self) -> None:
        if self.state not in INSTALL_STATES:
            raise ValueError(f"未知安装状态：{self.state}")
