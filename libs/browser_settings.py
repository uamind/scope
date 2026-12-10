"""浏览器供给设置的纯读取层（计划书 §8.1 / §6.4）。

这是 headless 可用的唯一设置口径：**不 import PySide6/Qt，也不 import libs.KunScan**。
CLI、API、安装子进程都从这里读同一份 setting.ini；GUI 侧（libs/KunScan.py）由 t8 改为
委托本模块，所以这里的常量/默认值/归一函数与 KunScan 现行实现逐字一致。

设计约束（改动前先读）：

- **纯模块**：import 期零 IO、零第三方依赖（loguru 也只在真正要打 warning 时延迟
  import），因此可以被启动链路、CLI、子进程安全地顶层 import；
- **归一语义以 KunScan 为参考**：枚举值空白 → 默认（静默）；非法 → 默认 + 一条
  warning（文案与 KunScan 一致）；browserSetupSeen 只认 0/1（含 true/false 写法）；
  browserMirror 只认 http(s)（http 保留但告警，由供给层按
  SCOPE_ALLOW_INSECURE_BROWSER_MIRROR 决定是否接受）；路径只去空白与包裹引号；
  pinned 版本按字面保留（不做归一）；
- **warning 可注入**：read_ini/from_attributes/各 normalize_* 都接受 warn 回调，
  测试可以收集文案而不依赖 loguru sink；
- **读文件只读九键**：setting.ini 里其余键（代理、任务参数……）不属于本模块，
  交给原读取方，避免两个模块抢同一份文件的解释权。
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from pathlib import Path
from urllib.parse import urlsplit

__all__ = [
    "BROWSER_AUTO_INIT_CHOICES",
    "BROWSER_AUTO_INIT_INI_KEY",
    "BROWSER_CHROME_PATH_INI_KEY",
    "BROWSER_DOWNLOAD_PROXY_CHOICES",
    "BROWSER_DOWNLOAD_PROXY_INI_KEY",
    "BROWSER_ENGINE_AUTO",
    "BROWSER_ENGINE_CHOICES",
    "BROWSER_ENGINE_CHROMIUM",
    "BROWSER_ENGINE_FIREFOX",
    "BROWSER_ENGINE_INI_KEY",
    "BROWSER_FIREFOX_PATH_INI_KEY",
    "BROWSER_INI_DEFAULTS",
    "BROWSER_INI_KEYS",
    "BROWSER_MIRROR_INI_KEY",
    "BROWSER_PINNED_VERSION_INI_KEY",
    "BROWSER_SETUP_SEEN_INI_KEY",
    "BROWSER_SOURCE_CHOICES",
    "BROWSER_SOURCE_INI_KEY",
    "BrowserSettings",
    "from_attributes",
    "is_valid_source",
    "normalize_browser_auto_init",
    "normalize_browser_download_proxy",
    "normalize_browser_engine",
    "normalize_browser_mirror",
    "normalize_browser_path",
    "normalize_browser_pinned_version",
    "normalize_browser_setup_seen",
    "normalize_browser_source",
    "read_ini",
]

# ---------------------------------------------------------------- 键与默认值

BROWSER_ENGINE_AUTO: str = "auto"
BROWSER_ENGINE_CHROMIUM: str = "chromium"
BROWSER_ENGINE_FIREFOX: str = "firefox"
BROWSER_ENGINE_CHOICES: tuple[str, ...] = (
    BROWSER_ENGINE_AUTO,
    BROWSER_ENGINE_CHROMIUM,
    BROWSER_ENGINE_FIREFOX,
)
BROWSER_ENGINE_INI_KEY: str = "browserEngine"
#: 已废弃的旧键（KunScan.getIni 会告警并忽略；这里只登记键名，供调用方识别）。
LEGACY_CHROME_INI_KEY: str = "chrome"

BROWSER_CHROME_PATH_INI_KEY: str = "browserChromePath"
BROWSER_FIREFOX_PATH_INI_KEY: str = "browserFirefoxPath"
BROWSER_SOURCE_INI_KEY: str = "browserSource"
BROWSER_PINNED_VERSION_INI_KEY: str = "browserPinnedVersion"
BROWSER_AUTO_INIT_INI_KEY: str = "browserAutoInit"
BROWSER_MIRROR_INI_KEY: str = "browserMirror"
BROWSER_DOWNLOAD_PROXY_INI_KEY: str = "browserDownloadProxy"
BROWSER_SETUP_SEEN_INI_KEY: str = "browserSetupSeen"

BROWSER_SOURCE_CHOICES: tuple[str, ...] = ("auto", "managed", "system", "custom")
BROWSER_AUTO_INIT_CHOICES: tuple[str, ...] = ("ask", "always", "never")
BROWSER_DOWNLOAD_PROXY_CHOICES: tuple[str, ...] = ("task", "system", "none")

#: 九键默认值（唯一一份；GUI 的 creIni/saveIni 与 CLI 都从这里展开）。
BROWSER_INI_DEFAULTS: dict[str, str] = {
    BROWSER_ENGINE_INI_KEY: BROWSER_ENGINE_AUTO,
    BROWSER_CHROME_PATH_INI_KEY: "",
    BROWSER_FIREFOX_PATH_INI_KEY: "",
    BROWSER_SOURCE_INI_KEY: "auto",
    BROWSER_PINNED_VERSION_INI_KEY: "",
    BROWSER_AUTO_INIT_INI_KEY: "ask",
    BROWSER_MIRROR_INI_KEY: "",
    BROWSER_DOWNLOAD_PROXY_INI_KEY: "task",
    BROWSER_SETUP_SEEN_INI_KEY: "0",
}
BROWSER_INI_KEYS: tuple[str, ...] = tuple(BROWSER_INI_DEFAULTS)

_SETUP_SEEN_TRUTHY: frozenset[str] = frozenset({"1", "true", "yes", "on"})
_SETUP_SEEN_FALSY: frozenset[str] = frozenset({"0", "false", "no", "off"})

WarnFn = Callable[[str], None]


def _warn(warn: WarnFn | None, message: str) -> None:
    """打一条 warning：注入回调优先，否则延迟 import loguru（保持本模块纯）。"""
    if warn is not None:
        warn(message)
        return
    from loguru import logger

    logger.warning(message)


def _text(value: object) -> str:
    return str(value if value is not None else "")


def _normalize_choice(
    value: object,
    choices: tuple[str, ...],
    default: str,
    *,
    key: str,
    warn: WarnFn | None = None,
) -> str:
    """枚举型 ini 值归一：空白 → 默认（静默）；非法 → 默认 + 一条 warning。

    与 KunScan._normalize_browser_choice 逐字一致（含告警文案）。
    """
    text = _text(value).strip().lower()
    if not text:
        return default
    if text in choices:
        return text
    _warn(
        warn,
        f"setting.ini 的 {key} 值 {value!r} 非法（可选 {'/'.join(choices)}），已回落 {default}",
    )
    return default


def normalize_browser_engine(value: object, *, warn: WarnFn | None = None) -> str:
    """browserEngine → auto/chromium/firefox；非法值回落 auto（默认 Firefox）。

    与 KunScan.normalize_browser_engine 一致：空值静默回落 auto；非空非法值再补一条
    warning（KunScan.getIni 在读取时也会打同义的一条）。
    """
    text = _text(value).strip().lower()
    if not text or text in BROWSER_ENGINE_CHOICES:
        return text or BROWSER_ENGINE_AUTO
    _warn(
        warn,
        f"setting.ini 的 {BROWSER_ENGINE_INI_KEY} 值 {value!r} 非法，已回落 auto"
        "（默认 Firefox），不会被当成 Chrome 使用",
    )
    return BROWSER_ENGINE_AUTO


def normalize_browser_source(value: object, *, warn: WarnFn | None = None) -> str:
    """browserSource → auto/managed/system/custom（§8.1）。"""
    return _normalize_choice(
        value, BROWSER_SOURCE_CHOICES, "auto", key=BROWSER_SOURCE_INI_KEY, warn=warn
    )


def normalize_browser_auto_init(value: object, *, warn: WarnFn | None = None) -> str:
    """browserAutoInit → ask/always/never（§6.1 的触发条件）。"""
    return _normalize_choice(
        value, BROWSER_AUTO_INIT_CHOICES, "ask", key=BROWSER_AUTO_INIT_INI_KEY, warn=warn
    )


def normalize_browser_download_proxy(value: object, *, warn: WarnFn | None = None) -> str:
    """browserDownloadProxy → task/system/none（§5.4）。"""
    return _normalize_choice(
        value,
        BROWSER_DOWNLOAD_PROXY_CHOICES,
        "task",
        key=BROWSER_DOWNLOAD_PROXY_INI_KEY,
        warn=warn,
    )


def normalize_browser_setup_seen(value: object, *, warn: WarnFn | None = None) -> str:
    """browserSetupSeen → "0" / "1"；非法写法回落 0 并告警（含 0/1 与真假值写法）。"""
    text = _text(value).strip().lower()
    if not text or text in _SETUP_SEEN_FALSY:
        return "0"
    if text in _SETUP_SEEN_TRUTHY:
        return "1"
    _warn(
        warn,
        f"setting.ini 的 {BROWSER_SETUP_SEEN_INI_KEY} 值 {value!r} 非法（只认 0/1），已回落 0",
    )
    return "0"


def normalize_browser_path(value: object, *, warn: WarnFn | None = None) -> str:
    """browserChromePath / browserFirefoxPath：只去空白与包裹引号。"""
    text = _text(value).strip()
    if len(text) > 1 and text[0] == text[-1] and text[0] in {'"', "'"}:
        return text[1:-1].strip()
    return text


def normalize_browser_pinned_version(value: object, *, warn: WarnFn | None = None) -> str:
    """browserPinnedVersion：留空 = 已装最高；非空按字面比较，不做归一。"""
    return _text(value).strip()


def normalize_browser_mirror(value: object, *, warn: WarnFn | None = None) -> str:
    """browserMirror：只认 http(s) 前缀；非法值回落空（= 官方源）。

    http 镜像保留但告警：是否允许由供给层按 SCOPE_ALLOW_INSECURE_BROWSER_MIRROR=1
    决定（§5.4），本模块不替用户拍板。
    """
    text = normalize_browser_path(value).rstrip("/")
    if not text:
        return ""
    parsed = urlsplit(text)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        _warn(
            warn,
            f"setting.ini 的 {BROWSER_MIRROR_INI_KEY} 值 {value!r} 不是合法 http(s) 地址，已回落官方源",
        )
        return ""
    if parsed.scheme != "https":
        _warn(
            warn,
            "镜像使用 http：仅限内网可信环境，并需设置 "
            "SCOPE_ALLOW_INSECURE_BROWSER_MIRROR=1 才会被供给层接受",
        )
    return text


def is_valid_source(value: object) -> bool:
    """source 取值是否合法（不告警、不回落；供 CLI 拒绝非法显式覆盖）。"""
    return _text(value).strip().lower() in BROWSER_SOURCE_CHOICES


@dataclass(frozen=True, slots=True)
class BrowserSettings:
    """setting.ini 九键的归一结果（字段名 snake_case，键名用常量表映射）。

    frozen：读出来的设置是快照，改设置请构造新对象（with_overrides / replace），
    避免一份对象在解析过程中被别处改掉。
    """

    engine: str = BROWSER_ENGINE_AUTO
    chrome_path: str = ""
    firefox_path: str = ""
    source: str = "auto"
    pinned_version: str = ""
    auto_init: str = "ask"
    mirror: str = ""
    download_proxy: str = "task"
    setup_seen: str = "0"

    def to_dict(self) -> dict[str, str]:
        """按 ini 键名回写全部九键（GUI 保存/诊断用）。"""
        return {
            BROWSER_ENGINE_INI_KEY: self.engine,
            BROWSER_CHROME_PATH_INI_KEY: self.chrome_path,
            BROWSER_FIREFOX_PATH_INI_KEY: self.firefox_path,
            BROWSER_SOURCE_INI_KEY: self.source,
            BROWSER_PINNED_VERSION_INI_KEY: self.pinned_version,
            BROWSER_AUTO_INIT_INI_KEY: self.auto_init,
            BROWSER_MIRROR_INI_KEY: self.mirror,
            BROWSER_DOWNLOAD_PROXY_INI_KEY: self.download_proxy,
            BROWSER_SETUP_SEEN_INI_KEY: self.setup_seen,
        }

    def summary(self) -> dict[str, str]:
        """CLI --json 的 settings 块：只放排障要看的四项。"""
        return {
            "engine": self.engine,
            "source": self.source,
            "pinned": self.pinned_version,
            "download_proxy": self.download_proxy,
        }

    def with_overrides(self, **overrides: str | None) -> "BrowserSettings":
        """按字段覆盖（None 表示不覆盖）；CLI 的显式开关用它盖掉 ini 值。"""
        changes = {key: value for key, value in overrides.items() if value is not None}
        return replace(self, **changes) if changes else self


_FIELD_BY_INI_KEY: dict[str, str] = {
    BROWSER_ENGINE_INI_KEY: "engine",
    BROWSER_CHROME_PATH_INI_KEY: "chrome_path",
    BROWSER_FIREFOX_PATH_INI_KEY: "firefox_path",
    BROWSER_SOURCE_INI_KEY: "source",
    BROWSER_PINNED_VERSION_INI_KEY: "pinned_version",
    BROWSER_AUTO_INIT_INI_KEY: "auto_init",
    BROWSER_MIRROR_INI_KEY: "mirror",
    BROWSER_DOWNLOAD_PROXY_INI_KEY: "download_proxy",
    BROWSER_SETUP_SEEN_INI_KEY: "setup_seen",
}

#: GUI 的属性名（KunScan 的 Ui_Widget 用 camelCase 属性，from_attributes 只认这一套）。
_ATTRIBUTE_BY_FIELD: dict[str, str] = {
    "engine": BROWSER_ENGINE_INI_KEY,
    "chrome_path": BROWSER_CHROME_PATH_INI_KEY,
    "firefox_path": BROWSER_FIREFOX_PATH_INI_KEY,
    "source": BROWSER_SOURCE_INI_KEY,
    "pinned_version": BROWSER_PINNED_VERSION_INI_KEY,
    "auto_init": BROWSER_AUTO_INIT_INI_KEY,
    "mirror": BROWSER_MIRROR_INI_KEY,
    "download_proxy": BROWSER_DOWNLOAD_PROXY_INI_KEY,
    "setup_seen": BROWSER_SETUP_SEEN_INI_KEY,
}


def _normalize_values(
    values: Mapping[str, object], *, warn: WarnFn | None = None
) -> BrowserSettings:
    """把「ini 键 → 原始值」归一成 BrowserSettings（缺键取默认）。"""
    defaults = BROWSER_INI_DEFAULTS
    return BrowserSettings(
        engine=normalize_browser_engine(
            values.get(BROWSER_ENGINE_INI_KEY, defaults[BROWSER_ENGINE_INI_KEY]), warn=warn
        ),
        chrome_path=normalize_browser_path(
            values.get(BROWSER_CHROME_PATH_INI_KEY, defaults[BROWSER_CHROME_PATH_INI_KEY]),
            warn=warn,
        ),
        firefox_path=normalize_browser_path(
            values.get(BROWSER_FIREFOX_PATH_INI_KEY, defaults[BROWSER_FIREFOX_PATH_INI_KEY]),
            warn=warn,
        ),
        source=normalize_browser_source(
            values.get(BROWSER_SOURCE_INI_KEY, defaults[BROWSER_SOURCE_INI_KEY]), warn=warn
        ),
        pinned_version=normalize_browser_pinned_version(
            values.get(
                BROWSER_PINNED_VERSION_INI_KEY,
                defaults[BROWSER_PINNED_VERSION_INI_KEY],
            ),
            warn=warn,
        ),
        auto_init=normalize_browser_auto_init(
            values.get(BROWSER_AUTO_INIT_INI_KEY, defaults[BROWSER_AUTO_INIT_INI_KEY]),
            warn=warn,
        ),
        mirror=normalize_browser_mirror(
            values.get(BROWSER_MIRROR_INI_KEY, defaults[BROWSER_MIRROR_INI_KEY]), warn=warn
        ),
        download_proxy=normalize_browser_download_proxy(
            values.get(
                BROWSER_DOWNLOAD_PROXY_INI_KEY,
                defaults[BROWSER_DOWNLOAD_PROXY_INI_KEY],
            ),
            warn=warn,
        ),
        setup_seen=normalize_browser_setup_seen(
            values.get(BROWSER_SETUP_SEEN_INI_KEY, defaults[BROWSER_SETUP_SEEN_INI_KEY]),
            warn=warn,
        ),
    )


def read_ini(
    path: str | os.PathLike[str],
    *,
    warn: WarnFn | None = None,
) -> BrowserSettings:
    """读 setting.ini 的九键；文件缺失 → 全默认（正常状态，不告警）。

    setting.ini 是**扁平键值表**（无 section；# 与 ; 开头是注释）。这里只认九键，
    其余键（代理、任务参数……）留给原读取方，避免两个模块解释同一份文件。

    非法值 → 回默认 + 一条 warning；warn 可注入（缺省走 loguru）。
    """
    target = Path(path)
    values: dict[str, object] = {}
    try:
        text = target.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return _normalize_values({}, warn=warn)

    for line in text.splitlines():
        stripped = line.strip()
        if not stripped or stripped.startswith(("#", ";")):
            continue
        raw_key, _, raw_value = stripped.partition("=")
        key = raw_key.strip()
        if key in _FIELD_BY_INI_KEY:
            values[key] = raw_value.strip()
    return _normalize_values(values, warn=warn)


def from_attributes(obj: object, *, warn: WarnFn | None = None) -> BrowserSettings:
    """把已有对象（GUI 的 Ui_Widget 属性）转成同一结构。

    认 camelCase 属性名（browserEngine / browserSource ...）；缺属性按默认真空处理。
    非法值与 read_ini 同样回落默认 + 一条 warning（GUI 侧通常已经归一过，不会告警）。
    """
    values: dict[str, object] = {}
    for _field_name, attribute in _ATTRIBUTE_BY_FIELD.items():
        if hasattr(obj, attribute):
            values[attribute] = getattr(obj, attribute)
    return _normalize_values(values, warn=warn)
