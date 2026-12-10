"""浏览器驱动启动参数（计划书 §3.3 / §4.1）。

LaunchOptions 收敛两个后端共用的启动参数：内核与驱动意图、headless、代理、
浏览器参数、视口/移动仿真、UA、语言、设备记录、user_data_dir 与导航超时。

约定：

- engine 是「调用方想要的内核」，取值 auto / chromium / firefox；
- driver 是「调用方想要的驱动」，取值 auto / nodriver / playwright，默认读取环境
  变量 KUNKUN_BROWSER_DRIVER，缺省 nodriver（计划书 §5.1）；
- kernel 是 select_engine 解析出的实际内核；open_session 会把解析结果写进传给后端
  的副本（engine/kernel 同为实际内核、driver 为实际后端），后端不应再自行判定；
- 所有字段在 __post_init__ 做合法性校验，非法值抛 ValueError，错误信息带字段名。

本模块只依赖标准库与 selector（纯函数），不 import playwright / nodriver / PySide6。
"""

from __future__ import annotations

import os
from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Final
from urllib.parse import urlsplit

from libs.browser_driver.selector import (
    ALLOWED_ENGINES,
    BACKEND_NODRIVER,
    DRIVER_AUTO,
    ENGINE_AUTO,
    normalize_driver,
    normalize_engine,
)

__all__ = [
    "ALLOWED_PROXY_SCHEMES",
    "DEFAULT_DRIVER",
    "DEFAULT_NAVIGATION_TIMEOUT_MS",
    "DEFAULT_PROXY_SCHEME",
    "DRIVER_ENV_VAR",
    "MAX_TIMEOUT_MS",
    "MAX_VIEWPORT_DIMENSION",
    "LaunchOptions",
    "Viewport",
    "default_driver",
]

#: 导航超时默认值，与 config/configs.py 的 PAGE_GOTO_TIMEOUT_MS 对齐（120 秒）。
DEFAULT_NAVIGATION_TIMEOUT_MS: Final = 120_000

#: 驱动偏好环境变量与缺省值（计划书 §5.1）。
DRIVER_ENV_VAR: Final = "KUNKUN_BROWSER_DRIVER"
DEFAULT_DRIVER: Final = BACKEND_NODRIVER

#: 支持的代理协议；无协议的 ip:port 按下面 DEFAULT_PROXY_SCHEME 处理。
ALLOWED_PROXY_SCHEMES: Final[frozenset[str]] = frozenset(
    {"http", "https", "socks4", "socks4a", "socks5", "socks"}
)

#: 裸 ip:port 代理的默认协议；与 config/configs.py 的 DEFAULT_PROXY_SCHEME 对齐。
DEFAULT_PROXY_SCHEME: Final = "socks5"

#: 视口单边上限与超时上限（防止把明显错误的数值带进浏览器启动）。
MAX_VIEWPORT_DIMENSION: Final = 10_000
MAX_TIMEOUT_MS: Final = 3_600_000

_WIDTH_KEYS: Final = ("width", "viewport_width")
_HEIGHT_KEYS: Final = ("height", "viewport_height")
_SCALE_KEYS: Final = ("device_scale_factor", "deviceScaleFactor", "pixelRatio")
_MOBILE_KEYS: Final = ("is_mobile", "isMobile")
_TOUCH_KEYS: Final = ("has_touch", "hasTouch")


def default_driver() -> str:
    """返回驱动偏好默认值：环境变量 KUNKUN_BROWSER_DRIVER，缺省 nodriver。"""
    raw = os.environ.get(DRIVER_ENV_VAR)
    if raw is None or not raw.strip():
        return DEFAULT_DRIVER
    return normalize_driver(raw)


def _normalize_kernel(kernel: str | None) -> str:
    """归一化已解析内核字段；错误信息用 kernel 而不是 engine，便于定位调用方。"""
    try:
        return normalize_engine(kernel)
    except ValueError as exc:
        raise ValueError(
            f"kernel 取值不合法: {kernel!r}，可选值: {', '.join(ALLOWED_ENGINES)}"
        ) from exc


def _coerce_int(
    name: str,
    value: Any,
    *,
    minimum: int,
    maximum: int,
) -> int:
    """把整数类字段归一化成 int 并做范围校验；bool / 小数 / 非数字字符串一律拒绝。"""
    if isinstance(value, bool):
        # 保持「选项校验统一抛 ValueError」的对外语义（pydantic 亦以 ValueError 子类报类型错误）
        raise ValueError(f"{name} 必须是整数，实际为布尔值 {value!r}")  # noqa: TRY004
    if isinstance(value, int):
        number = value
    elif isinstance(value, float) and value.is_integer():
        number = int(value)
    elif isinstance(value, str) and value.strip().lstrip("+-").isdigit():
        number = int(value.strip())
    else:
        raise ValueError(f"{name} 必须是整数，实际为 {value!r}")
    if not minimum <= number <= maximum:
        raise ValueError(
            f"{name} 必须在 [{minimum}, {maximum}] 之间，实际为 {number}"
        )
    return number


def _coerce_bool(name: str, value: Any) -> bool:
    """把布尔类字段归一化成 bool；字符串只接受 true/false/1/0。"""
    if isinstance(value, bool):
        return value
    if isinstance(value, int) and value in (0, 1):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in {"true", "1"}:
            return True
        if text in {"false", "0"}:
            return False
    raise ValueError(f"{name} 必须是布尔值，实际为 {value!r}")


def _first_present(source: Mapping[str, Any], keys: Iterable[str], default: Any) -> Any:
    """按候选键顺序取第一个存在的值，用于兼容 camelCase / snake_case 两种写法。"""
    for key in keys:
        if key in source:
            return source[key]
    return default


@dataclass(frozen=True)
class Viewport:
    """视口与移动仿真参数（对应 Playwright new_context 的 viewport / is_mobile / has_touch）。"""

    width: int
    height: int
    device_scale_factor: float = 1.0
    is_mobile: bool = False
    has_touch: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(
            self,
            "width",
            _coerce_int(
                "viewport.width",
                self.width,
                minimum=1,
                maximum=MAX_VIEWPORT_DIMENSION,
            ),
        )
        object.__setattr__(
            self,
            "height",
            _coerce_int(
                "viewport.height",
                self.height,
                minimum=1,
                maximum=MAX_VIEWPORT_DIMENSION,
            ),
        )
        scale = self.device_scale_factor
        if isinstance(scale, bool) or not isinstance(scale, (int, float)):
            raise ValueError(  # noqa: TRY004 - 选项校验统一抛 ValueError
                f"viewport.device_scale_factor 必须是数字，实际为 {scale!r}"
            )
        if not 0 < float(scale) <= 10:
            raise ValueError(
                f"viewport.device_scale_factor 必须在 (0, 10] 之间，实际为 {scale}"
            )
        object.__setattr__(self, "device_scale_factor", float(scale))
        object.__setattr__(
            self,
            "is_mobile",
            _coerce_bool("viewport.is_mobile", self.is_mobile),
        )
        object.__setattr__(
            self,
            "has_touch",
            _coerce_bool("viewport.has_touch", self.has_touch),
        )

    @classmethod
    def from_any(
        cls,
        value: Viewport | Mapping[str, Any] | tuple[int, int] | list[int] | None,
    ) -> Viewport | None:
        """把 Viewport / dict / (width, height) 归一化成 Viewport；None 原样返回。"""
        if value is None or isinstance(value, Viewport):
            return value
        if isinstance(value, Mapping):
            width = _first_present(value, _WIDTH_KEYS, None)
            height = _first_present(value, _HEIGHT_KEYS, None)
            if width is None or height is None:
                raise ValueError("viewport 映射必须包含 width 与 height")
            return cls(
                width=_coerce_int(
                    "viewport.width",
                    width,
                    minimum=1,
                    maximum=MAX_VIEWPORT_DIMENSION,
                ),
                height=_coerce_int(
                    "viewport.height",
                    height,
                    minimum=1,
                    maximum=MAX_VIEWPORT_DIMENSION,
                ),
                device_scale_factor=_first_present(value, _SCALE_KEYS, 1.0),
                is_mobile=_first_present(value, _MOBILE_KEYS, False),
                has_touch=_first_present(value, _TOUCH_KEYS, False),
            )
        if isinstance(value, (tuple, list)):
            if len(value) != 2:
                raise ValueError("viewport 序列必须是 (width, height)")
            return cls(
                width=_coerce_int(
                    "viewport.width",
                    value[0],
                    minimum=1,
                    maximum=MAX_VIEWPORT_DIMENSION,
                ),
                height=_coerce_int(
                    "viewport.height",
                    value[1],
                    minimum=1,
                    maximum=MAX_VIEWPORT_DIMENSION,
                ),
            )
        raise ValueError(
            "viewport 必须是 Viewport / 映射 / (width, height)，实际为 "
            f"{type(value).__name__}"
        )


def _normalize_proxy(proxy: str | None) -> str | None:
    """校验代理字符串并把空值归一化成 None。

    裸 ip:port 是项目既有格式（setting.ini 实存格式，README 与
    config/configs.py:185 均规定按 SOCKS5 处理），按 DEFAULT_PROXY_SCHEME 校验并
    接受；带协议头的输入只做校验。**原文一律保留**：代理的归一化由后端用
    kunkun_engine.proxy.parse_proxy_server 完成，调用方的原始字符串还要参与指纹
    seed 拼接（session.py 的 |proxy 段），在这里改写会改变指纹 profile。
    """
    if proxy is None:
        return None
    text = str(proxy).strip()
    if not text:
        return None
    if "://" in text:
        scheme = text.split("://", 1)[0].strip().lower()
        candidate = text
    else:
        scheme = DEFAULT_PROXY_SCHEME
        candidate = f"{scheme}://{text}"
    if scheme not in ALLOWED_PROXY_SCHEMES:
        raise ValueError(
            f"proxy 协议不支持: {scheme!r}，可选值: "
            f"{', '.join(sorted(ALLOWED_PROXY_SCHEMES))}"
        )
    try:
        parsed = urlsplit(candidate)
        port = parsed.port
    except ValueError as exc:
        raise ValueError(f"proxy 解析失败: {proxy!r}（{exc}）") from exc
    if not parsed.hostname:
        raise ValueError(f"proxy 缺少主机名: {proxy!r}")
    if port is None:
        raise ValueError(f"proxy 缺少端口: {proxy!r}")
    return text


def _normalize_browser_args(args: Iterable[str] | str | None) -> tuple[str, ...]:
    """把浏览器参数归一化成非空字符串元组；单个字符串按一个参数处理。"""
    if args is None:
        return ()
    if isinstance(args, str):
        items: tuple[Any, ...] = (args,)
    else:
        try:
            items = tuple(args)
        except TypeError as exc:
            raise ValueError(
                f"browser_args 必须是字符串序列，实际为 {type(args).__name__}"
            ) from exc
    normalized: list[str] = []
    for item in items:
        text = str(item).strip()
        if not text:
            raise ValueError("browser_args 不能包含空参数")
        normalized.append(text)
    return tuple(normalized)


def _normalize_optional_text(
    name: str,
    value: str | os.PathLike[str] | None,
) -> str | None:
    """把可选文本字段归一化成去空白字符串；空值归一化成 None。"""
    if value is None:
        return None
    text = os.fspath(value) if isinstance(value, os.PathLike) else str(value)
    if isinstance(text, bytes):
        text = text.decode("utf-8", "replace")
    text = text.strip()
    return text or None


def _normalize_required_text(name: str, value: str | None) -> str:
    """必填文本字段校验：去空白后不能为空。"""
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{name} 不能为空")
    return text


def _normalize_device_record(
    record: Mapping[str, Any] | None,
) -> dict[str, Any] | None:
    """设备记录必须是映射；拷贝成普通 dict，避免调用后外部改字典影响驱动。"""
    if record is None:
        return None
    if not isinstance(record, Mapping):
        raise ValueError(  # noqa: TRY004 - 选项校验统一抛 ValueError
            f"device_record 必须是映射，实际为 {type(record).__name__}"
        )
    return dict(record)


@dataclass
class LaunchOptions:
    """两个后端共用的启动参数（计划书 §4.1 的 launch(options)）。"""

    engine: str = ENGINE_AUTO
    driver: str = field(default_factory=default_driver)
    kernel: str = ENGINE_AUTO
    headless: bool = True
    proxy: str | None = None
    browser_args: tuple[str, ...] = ()
    viewport: Viewport | None = None
    user_agent: str | None = None
    locale: str = "zh-CN"
    device_record: dict[str, Any] | None = None
    user_data_dir: str | None = None
    timeout_ms: int = DEFAULT_NAVIGATION_TIMEOUT_MS
    target_url: str | None = None

    def __post_init__(self) -> None:
        self.engine = normalize_engine(self.engine)
        self.driver = normalize_driver(self.driver)
        self.kernel = _normalize_kernel(self.kernel)
        if not isinstance(self.headless, bool):
            raise ValueError(  # noqa: TRY004 - 选项校验统一抛 ValueError
                f"headless 必须是布尔值，实际为 {self.headless!r}"
            )
        self.proxy = _normalize_proxy(self.proxy)
        self.browser_args = _normalize_browser_args(self.browser_args)
        self.viewport = Viewport.from_any(self.viewport)
        self.user_agent = _normalize_optional_text("user_agent", self.user_agent)
        self.locale = _normalize_required_text("locale", self.locale)
        self.device_record = _normalize_device_record(self.device_record)
        self.user_data_dir = _normalize_optional_text(
            "user_data_dir", self.user_data_dir
        )
        self.timeout_ms = _coerce_int(
            "timeout_ms",
            self.timeout_ms,
            minimum=1,
            maximum=MAX_TIMEOUT_MS,
        )
        self.target_url = _normalize_optional_text("target_url", self.target_url)

    def with_resolution(self, kernel: str, backend: str) -> LaunchOptions:
        """返回解析后的副本：engine/kernel 为实际内核，driver 为实际后端。

        调用方原对象保持不变；open_session 传给后端的就是这份副本，后端不需要
        （也不应该）再自行判定内核与后端。
        """
        resolved_kernel = normalize_engine(kernel)
        if resolved_kernel == ENGINE_AUTO:
            raise ValueError("kernel 必须解析为具体值（chromium / firefox），不能是 auto")
        resolved_backend = normalize_driver(backend)
        if resolved_backend == DRIVER_AUTO:
            raise ValueError("backend 必须解析为具体值（nodriver / playwright），不能是 auto")
        return replace(
            self,
            engine=resolved_kernel,
            kernel=resolved_kernel,
            driver=resolved_backend,
        )
