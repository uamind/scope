"""资源路由：设备池统计/预演、代理连通测试、脱敏配置视图（计划书 4.6 / 5.2 节）。

覆盖四类**只读**资源能力（PATCH /config 按计划书 4.6 节留到 v2，本模块不实现）：

- GET  /api/v1/devices/stats（devices:read）：各模式设备池数量、Android/iPhone
  比例、版本分布；默认只给聚合，?include=ua 才返回设备 UA 明细（同样要
  devices:read，实现上额外显式断言一次，避免将来放宽基础 scope 时漏掉 UA 保护）；
- POST /api/v1/devices/preview（devices:read）：给 scan_mode/task_count/
  android_ratio，由 libs.device_config.select_devices_for_mode 预演会被选中的
  device.id + user_agent；**不启动浏览器**、不写文件，并快照/还原 random
  全局状态，保证预演不消耗真实任务的随机序列（4.6 节"不消耗随机种子"）；
- POST /api/v1/proxies/test（proxies:test）：复用 libs.kunkun_engine.proxy
  的 query_outbound_ip / get_proxy_ip / proxy_can_connect_target_url，
  返回 {ok, outbound_ip, latency_ms, error}；网络不可用时返回 409
  proxy_unreachable 结构化失败，绝不让 socket/HTTP 异常冒成 500；
- GET  /api/v1/config（config:read）：白名单 12 个非敏感键（来自
  setting.ini，只读解析）+ 服务自身配置，全部过 redact()；**不返回** 代理、
  Key 与本机绝对路径，且绝不写 setting.ini。

安全约定（计划书 9.2 节第 7 项"无泄密"）：

- 响应文本不允许出现 sk- 开头的视觉 Key、代理口令与 /Users/ 之类绝对路径；
- 设备库文件只读：本模块只 read_text/json.load，不落盘、不改 js/；
- 设备记录没有稳定主键，本模块用"模式 + 分组 + 池内序号"合成 device.id
  （形如 dev_wechat_android_007）：同一台设备在统计与预演里 id 一致；同一台设备
  在一次预演中被重复选中时 id 相同（select_devices_for_mode 本身允许重复抽样）。

脱敏实现说明（T14 收口）：本模块不再自带第二份脱敏实现，统一委托
`api_service.audit.redact`（审计、响应、日志共用同一套规则，避免规则漂移）。
"""

from __future__ import annotations

import random
import re
import time
from collections import Counter
from collections.abc import Mapping
from hashlib import sha256
from pathlib import Path
from typing import Any, Final, Literal

from fastapi import APIRouter, Depends, Query, Request
from loguru import logger
from pydantic import BaseModel, ConfigDict, Field, field_validator

from api_service.audit import redact
from api_service.auth import AuthContext, get_request_settings, require_scopes
from api_service.config import API_PREFIX, API_VERSION, APISettings
from api_service.errors import ApiError
from api_service.models import Envelope, envelope, now_rfc3339, request_id_of
from libs.device_config import (
    DEVICE_GROUPS,
    DEVICE_MODES,
    load_device_config,
    load_device_pool_with_stats,
    resolve_device_config_file,
    select_devices_for_mode,
)
from libs.kunkun_engine.errors import ErrCode, FieldError
from libs.kunkun_engine.proxy import (
    get_proxy_ip,
    parse_proxy_server,
    proxy_can_connect_target_url,
    query_outbound_ip,
)
from libs.kunkun_engine.spec import (
    MAX_TASK_COUNT,
    ScanMode,
    validate_http_url,
    validate_proxy_endpoint,
)

#: 资源路由直接挂在 /api/v1 下（设备/代理/配置是三类不同资源，不共用子前缀）
router = APIRouter(prefix=API_PREFIX, tags=["resources"])

#: include=ua 单次最多回多少条设备明细（防止一次拖走整库 UA）
MAX_UA_ROWS: Final[int] = 200
#: include=ua 的默认条数
DEFAULT_UA_ROWS: Final[int] = 50
#: 代理端点最大长度（计划书 7.2 节请求体上限 1MB，这里再收一层）
MAX_ENDPOINT_LENGTH: Final[int] = 512
#: 允许统计/预演的扫码模式（与 device_config.DEVICE_MODES 一致）
RESOURCE_MODES: Final[tuple[str, ...]] = tuple(DEVICE_MODES)


# --------------------------------------------------------------------------- #
# 脱敏工具：统一委托 api_service.audit.redact（T14 收口，不再保留第二份实现）
# --------------------------------------------------------------------------- #


def mask_endpoint(endpoint: str) -> str:
    """代理端点脱敏：抹掉 userinfo（user:password@），保留 scheme 与 host:port。

    参数：
        endpoint：调用方传入的代理端点或代理 API URL。

    返回：
        已脱敏的端点文本（query 里的 Key 再由 redact() 兜一层）。
    """
    text = str(endpoint or "")
    scheme, separator, rest = text.partition("://")
    prefix = f"{scheme}://" if separator else ""
    if "@" in rest:
        rest = f"***@{rest.rsplit('@', 1)[1]}"
    return redact(f"{prefix}{rest}")


# --------------------------------------------------------------------------- #
# 设备库读取与设备 id 合成
# --------------------------------------------------------------------------- #

#: UA 里的网络类型片段（选择设备时会被改写，不算设备身份的一部分）
_NET_TYPE_PATTERN: Final[re.Pattern[str]] = re.compile(r"NetType/[A-Za-z0-9]+")
#: Soul 模式把网络类型写在 SoulBegin-iOS-<版本>-<网络>-SoulEnd 里
_SOUL_NET_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(SoulBegin-iOS-[0-9.]+-)[A-Za-z0-9]+(-SoulEnd)"
)
#: UA 里的微信版本片段（只用于版本分布统计）
_WECHAT_VERSION_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"MicroMessenger/([0-9.]+)"
)
#: ip:port 形态的代理端点
_IP_PORT_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^(?:[0-9]{1,3}\.){3}[0-9]{1,3}:\d{1,5}$"
)
#: scheme://host:port 形态的代理端点（带路径的按代理 API URL 处理）
_PROXY_SCHEME_URL_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^(?P<scheme>socks5h?|http|https)://(?:(?P<userinfo>[^@/\s]+)@)?"
    r"(?P<host>\[[0-9A-Fa-f:.]+\]|[^:/\s@]+):(?P<port>\d{1,5})/?$",
    re.IGNORECASE,
)
#: http(s) 代理 API URL（返回 ip:port 文本）
_HTTP_URL_PATTERN: Final[re.Pattern[str]] = re.compile(r"^https?://", re.IGNORECASE)


def _device_id(mode: str, group: str, index: int) -> str:
    """合成设备 id：dev_<模式>_<分组>_<池内序号>（设备库没有稳定主键）。"""
    return f"dev_{mode}_{group}_{index:03d}"


def _fingerprint_id(mode: str, group: str, user_agent: str) -> str:
    """预演无法回映射到池内序号时的兜底 id（取 UA 指纹前缀）。"""
    digest = sha256(str(user_agent).encode("utf-8")).hexdigest()[:8]
    return f"dev_{mode}_{group}_fp{digest}"


def _mask_net_type(user_agent: str) -> str:
    """把 UA 里的网络类型抹平，用于改写前/改写后的设备匹配。"""
    text = _SOUL_NET_PATTERN.sub(r"\1*\2", str(user_agent or ""))
    return _NET_TYPE_PATTERN.sub("NetType/*", text)


def _wechat_version_of(user_agent: str) -> str | None:
    """从 UA 抽取微信版本（MicroMessenger/8.0.73(0x...) -> 8.0.73）。"""
    match = _WECHAT_VERSION_PATTERN.search(str(user_agent or ""))
    return match.group(1) if match else None


def _group_of(device: Mapping[str, Any]) -> str:
    """判断设备属于 android 还是 iphone（与 device_config 的分组口径一致）。"""
    user_agent = str(device.get("userAgent") or "")
    platform = str(device.get("platform") or "")
    if "iPhone" in user_agent or "iPad" in user_agent or "iPod" in user_agent:
        return "iphone"
    return "iphone" if platform in {"iPhone", "iPad"} else "android"


def _resolve_device_config_file(settings: APISettings) -> Path:
    """解析设备库文件路径（运行目录优先，回退内置 js/），只读使用。"""
    return resolve_device_config_file(settings.runtime_dir, settings.resource_dir)


def _empty_pool_error(
    message: str, *, mode: str | None = None, detail: str | None = None
) -> ApiError:
    """构造 409 device_pool_empty（计划书 5.1 节错误码表）。"""
    data: dict[str, Any] = {"mode": mode}
    if detail:
        data["detail"] = detail
    return ApiError(
        ErrCode.DEVICE_POOL_EMPTY,
        message,
        hint=(
            "请检查 KUNKUN_DEVICE_SOURCE=specs|compiled|legacy 与对应设备库；"
            "显式 compiled/specs 会压过运行目录同名文件，compiled/specs 里缺 "
            "width/height/renderer 的行会被剔除，请等 S3/S4 采集指纹字段或改用 legacy"
        ),
        retriable=False,
        data=data,
    )


def load_device_pools(
    settings: APISettings,
) -> tuple[Path, dict[str, dict[str, list[dict]]]]:
    """一次性读出全部模式的规范化设备池（只读，不写回设备库）。

    参数：
        settings：当前请求的 API 配置（用于定位运行目录与资源目录）。

    返回：
        (设备库文件路径, {模式: {"android": [...], "iphone": [...]}})，模式顺序
        固定为 DEVICE_MODES（wechat/browser/qq/soul）。

    抛出：
        ApiError：设备库缺失/损坏/为空时抛 409 device_pool_empty（细节只进日志）。
    """
    config_file = _resolve_device_config_file(settings)
    try:
        config = load_device_config(config_file)
    except Exception as exc:
        logger.warning("读取设备库失败: {}（{}）", type(exc).__name__, exc)
        raise _empty_pool_error(
            "设备库不可用，无法提供设备资源",
            detail=f"设备库不可用（{type(exc).__name__}）",
        ) from exc

    pools: dict[str, dict[str, list[dict]]] = {}
    for mode in RESOURCE_MODES:
        pool, _stats = load_device_pool_with_stats(mode, config_file, config=config)
        pools[mode] = pool
    return config_file, pools


def _pool_size(pool: Mapping[str, list[dict]]) -> int:
    """设备池总台数（android + iphone）。"""
    return sum(len(pool.get(group) or []) for group in DEVICE_GROUPS)


# --------------------------------------------------------------------------- #
# 响应模型（只读资源视图；计划书 4.6 / 5.1 节）
# --------------------------------------------------------------------------- #


class DeviceModeStats(BaseModel):
    """单个模式的设备池统计。"""

    model_config = ConfigDict(extra="forbid")

    mode: str = Field(description="扫码模式：wechat/browser/qq/soul")
    total: int = Field(description="该模式设备总数")
    android: int = Field(description="Android 设备数")
    iphone: int = Field(description="iPhone 设备数")
    android_ratio: float = Field(description="Android 占比（0-1，保留 4 位）")
    iphone_ratio: float = Field(description="iPhone 占比（0-1，保留 4 位）")
    platforms: dict[str, int] = Field(
        default_factory=dict, description="平台分布（platform 字段计数）"
    )
    platform_versions: dict[str, int] = Field(
        default_factory=dict, description="系统版本分布（device.version 计数）"
    )
    wechat_versions: dict[str, int] = Field(
        default_factory=dict, description="UA 中的微信版本分布（仅微信 UA 有值）"
    )


class DeviceUaRow(BaseModel):
    """include=ua 返回的单台设备明细（含原始 UA）。"""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(description="合成设备 id：dev_<模式>_<分组>_<池内序号>")
    mode: str = Field(description="扫码模式")
    group: Literal["android", "iphone"] = Field(description="设备分组")
    index: int = Field(description="该分组内的池内序号（0 起）")
    user_agent: str = Field(description="设备库里的原始 UA")
    platform: str | None = Field(default=None, description="platform 字段")
    version: str | None = Field(default=None, description="系统版本字段")
    width: int | None = Field(default=None, description="视口宽度")
    height: int | None = Field(default=None, description="视口高度")
    pixel_ratio: float | None = Field(default=None, description="设备像素比")


class DeviceStatsData(BaseModel):
    """GET /api/v1/devices/stats 的 data。"""

    model_config = ConfigDict(extra="forbid")

    modes: list[DeviceModeStats] = Field(description="各模式统计（按请求的 mode 过滤）")
    total_devices: int = Field(description="参与统计的设备总数")
    android: int = Field(description="Android 总数")
    iphone: int = Field(description="iPhone 总数")
    android_ratio: float = Field(description="整体 Android 占比（0-1）")
    iphone_ratio: float = Field(description="整体 iPhone 占比（0-1）")
    include_ua: bool = Field(description="是否返回了 UA 明细")
    ua_total: int | None = Field(
        default=None, description="可返回的 UA 明细总条数（未请求时为 null）"
    )
    ua_returned: int | None = Field(default=None, description="实际返回的 UA 明细条数")
    ua_truncated: bool = Field(default=False, description="UA 明细是否被 limit 截断")
    devices: list[DeviceUaRow] | None = Field(
        default=None, description="UA 明细（include=ua 时返回）"
    )
    source_file: str = Field(description="命中的设备库文件名（不含目录）")
    checked_at: str = Field(description="统计时间（RFC3339 带时区）")


class DevicePreviewRequest(BaseModel):
    """POST /api/v1/devices/preview 的请求体（计划书 4.6 节）。"""

    model_config = ConfigDict(extra="forbid")

    scan_mode: ScanMode = Field(description="扫码模式：wechat/browser/qq/soul")
    task_count: int = Field(ge=1, le=MAX_TASK_COUNT, description="预演任务轮数，1-20")
    android_ratio: float = Field(
        default=0.5, ge=0.0, le=1.0, description="Android 设备占比，0-1"
    )


class PreviewDevice(BaseModel):
    """预演中被选中的一台设备。"""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(description="设备 id（与 devices/stats?include=ua 同口径）")
    group: Literal["android", "iphone"] = Field(description="设备分组")
    user_agent: str = Field(description="本次任务实际会使用的 UA")
    platform: str | None = Field(default=None, description="platform 字段")
    version: str | None = Field(default=None, description="系统版本字段")
    width: int | None = Field(default=None, description="视口宽度")
    height: int | None = Field(default=None, description="视口高度")
    pixel_ratio: float | None = Field(default=None, description="设备像素比")


class DevicePreviewData(BaseModel):
    """POST /api/v1/devices/preview 的 data。"""

    model_config = ConfigDict(extra="forbid")

    scan_mode: str = Field(description="扫码模式")
    task_count: int = Field(description="预演任务轮数")
    android_count: int = Field(description="按比例算出的 Android 设备台数")
    iphone_count: int = Field(description="按比例算出的 iPhone 设备台数")
    android_ratio: float = Field(description="请求里的 Android 占比")
    devices: list[PreviewDevice] = Field(description="预演选中的设备（顺序即任务顺序）")
    pool: dict[str, int] = Field(description="该模式可用设备数：android / iphone")
    random_state_preserved: bool = Field(
        description="是否已还原 random 全局状态（true 表示未消耗真实任务的随机序列）"
    )
    checked_at: str = Field(description="预演时间（RFC3339 带时区）")


class ProxyTestRequest(BaseModel):
    """POST /api/v1/proxies/test 的请求体（计划书 4.6 节）。"""

    model_config = ConfigDict(extra="forbid")

    endpoint: str = Field(
        min_length=1,
        max_length=MAX_ENDPOINT_LENGTH,
        description="代理端点：ip:port、scheme://ip:port 或返回 ip:port 的代理 API URL",
    )
    target_url: str | None = Field(
        default=None,
        max_length=2048,
        description="要验证连通性的目标 URL（http/https）；省略时只验证出口 IP 可达",
    )

    @field_validator("endpoint")
    @classmethod
    def _check_endpoint(cls, value: str) -> str:
        """去掉首尾空白并拒绝含空白的端点（避免畸形串进入日志/命令）。"""
        text = str(value or "").strip()
        if not text:
            raise ValueError("endpoint 不能为空")
        if any(char.isspace() for char in text):
            raise ValueError("endpoint 不能包含空白字符")
        return text

    @field_validator("target_url", mode="before")
    @classmethod
    def _normalize_target(cls, value: Any) -> str | None:
        """空字符串归一化为 None；协议校验在端点里做（落到 invalid_target_url）。"""
        if value is None:
            return None
        text = str(value).strip()
        return text or None


class ProxyTestData(BaseModel):
    """POST /api/v1/proxies/test 的 data（失败时同形状塞进错误信封）。"""

    model_config = ConfigDict(extra="forbid")

    ok: bool = Field(description="代理是否可用")
    endpoint: str = Field(description="脱敏后的代理端点（口令/Key 已抹掉）")
    kind: str = Field(description="代理类型：socks5/http/https/provider")
    target_url: str | None = Field(default=None, description="本次验证的目标 URL")
    connected: bool = Field(
        description="是否能连通目标（无 target_url 时为出口 IP 可达性）"
    )
    outbound_ip: str | None = Field(default=None, description="出口 IP；查不到为 null")
    latency_ms: int = Field(description="本次测试耗时（毫秒）")
    error: str | None = Field(default=None, description="失败原因（已脱敏）")
    warnings: list[str] = Field(default_factory=list, description="非致命提示")
    checked_at: str = Field(description="测试时间（RFC3339 带时区）")


#: 配置白名单：(setting.ini 键名, 对外字段名, 取值类型)，共 12 个非敏感键（4.6 节）
CONFIG_WHITELIST: Final[tuple[tuple[str, str, str], ...]] = (
    ("scanMode", "scan_mode", "mode"),
    ("taskCount", "task_count", "int"),
    ("lowCount", "scan_count_min", "int"),
    ("highCount", "scan_count_max", "int"),
    ("androidCount", "android_ratio", "ratio"),
    ("wifi", "net_type_wifi", "bool"),
    ("noProxy", "no_proxy", "bool"),
    ("enNetType", "enable_net_type", "bool"),
    ("noEditWechatVer", "no_edit_wechat_version", "bool"),
    ("captchaEnabled", "captcha_enabled", "bool"),
    ("captchaRate", "captcha_rate", "ratio"),
    ("simulateClickEnabled", "simulate_click_enabled", "bool"),
)

#: 白名单键名集合（用于计算存在但被脱敏的键）
_WHITELISTED_KEYS: Final[frozenset[str]] = frozenset(
    item[0] for item in CONFIG_WHITELIST
)


class RuntimeSettingsView(BaseModel):
    """setting.ini 白名单 12 键的只读视图（解析失败为 null）。"""

    model_config = ConfigDict(extra="forbid")

    scan_mode: str | None = Field(default=None, description="扫码模式 scanMode")
    task_count: int | None = Field(default=None, description="任务轮数 taskCount")
    scan_count_min: int | None = Field(
        default=None, description="扫码次数下限 lowCount"
    )
    scan_count_max: int | None = Field(
        default=None, description="扫码次数上限 highCount"
    )
    android_ratio: float | None = Field(
        default=None, description="Android 占比 androidCount"
    )
    net_type_wifi: bool | None = Field(
        default=None, description="是否固定 WIFI 网络类型 wifi"
    )
    no_proxy: bool | None = Field(default=None, description="是否不使用代理 noProxy")
    enable_net_type: bool | None = Field(
        default=None, description="是否自动设置网络类型 enNetType"
    )
    no_edit_wechat_version: bool | None = Field(
        default=None, description="是否不改写微信版本 noEditWechatVer"
    )
    captcha_enabled: bool | None = Field(
        default=None, description="是否启用自动验证码 captchaEnabled"
    )
    captcha_rate: float | None = Field(
        default=None, description="验证码触发比例 captchaRate"
    )
    simulate_click_enabled: bool | None = Field(
        default=None, description="是否启用自动点击 simulateClickEnabled"
    )


class ServiceConfigView(BaseModel):
    """API 服务自身的非敏感配置（**不含**任何目录/文件路径）。"""

    model_config = ConfigDict(extra="forbid")

    api_version: str = Field(description="API 版本")
    api_prefix: str = Field(description="API 路径前缀")
    host: str = Field(description="监听地址")
    port: int = Field(description="监听端口")
    max_concurrency: int = Field(description="服务级并发上限")
    token_concurrency: int = Field(description="单 token 并发上限")
    queue_size: int = Field(description="队列长度上限")
    rate_limit_per_minute: int = Field(
        description="控制面限流（每分钟每 token，0 表示关闭）"
    )
    allow_remote: bool = Field(description="是否允许非回环地址访问")
    allow_private_targets: bool = Field(
        description="是否允许私网目标地址（SSRF 开关，T11 生效）"
    )
    cors_origins: list[str] = Field(
        default_factory=list, description="CORS 白名单（默认空）"
    )
    debug: bool = Field(description="调试模式")


class ConfigData(BaseModel):
    """GET /api/v1/config 的 data：白名单设置 + 服务配置，全部经 redact()。"""

    model_config = ConfigDict(extra="forbid")

    settings: RuntimeSettingsView = Field(description="白名单 12 键的只读视图")
    settings_available: bool = Field(description="运行目录下是否找到 setting.ini")
    settings_source: str = Field(description="配置来源文件名（只有文件名，不含目录）")
    withheld_keys: list[str] = Field(
        default_factory=list,
        description="存在于 setting.ini 但被脱敏的键名（只有名字，无值）",
    )
    service: ServiceConfigView = Field(description="API 服务自身非敏感配置")
    redacted: bool = Field(description="响应是否已过 redact()（恒为 true）")
    warnings: list[str] = Field(
        default_factory=list, description="解析提示（不含敏感值）"
    )
    checked_at: str = Field(description="读取时间（RFC3339 带时区）")


# --------------------------------------------------------------------------- #
# 1. GET /devices/stats
# --------------------------------------------------------------------------- #


def _ratio(count: int, total: int) -> float:
    """计算占比并保留 4 位小数（total 为 0 时返回 0.0）。"""
    if total <= 0:
        return 0.0
    return round(count / total, 4)


def _mode_stats(mode: str, pool: Mapping[str, list[dict]]) -> DeviceModeStats:
    """汇总单个模式的设备池统计（纯计算，不读盘）。"""
    android_devices = list(pool.get("android") or [])
    iphone_devices = list(pool.get("iphone") or [])
    total = len(android_devices) + len(iphone_devices)
    all_devices = [*android_devices, *iphone_devices]

    platforms = Counter(
        str(device.get("platform")) for device in all_devices if device.get("platform")
    )
    platform_versions = Counter(
        str(device.get("version")) for device in all_devices if device.get("version")
    )
    wechat_versions = Counter(
        version
        for device in all_devices
        if (version := _wechat_version_of(str(device.get("userAgent") or "")))
        is not None
    )
    return DeviceModeStats(
        mode=mode,
        total=total,
        android=len(android_devices),
        iphone=len(iphone_devices),
        android_ratio=_ratio(len(android_devices), total),
        iphone_ratio=_ratio(len(iphone_devices), total),
        platforms=dict(platforms.most_common()),
        platform_versions=dict(platform_versions.most_common()),
        wechat_versions=dict(wechat_versions.most_common()),
    )


def _optional_text(value: Any) -> str | None:
    """把任意值转成可空字符串（空串视为 None）。"""
    if value is None:
        return None
    text = str(value).strip()
    return text or None


def _optional_int(value: Any) -> int | None:
    """把任意值转成可空整数（无法转换时为 None）。"""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    try:
        return int(str(value))
    except (TypeError, ValueError):
        return None


def _optional_float(value: Any) -> float | None:
    """把任意值转成可空浮点数（无法转换时为 None）。"""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value)
    try:
        return float(str(value))
    except (TypeError, ValueError):
        return None


#: include 参数允许的取值（计划书 4.6 节目前只有 ua）
ALLOWED_INCLUDES: Final[frozenset[str]] = frozenset({"ua"})


def _resolve_include(include: str | None, include_ua: bool) -> bool:
    """解析 include=ua 与 include_ua=true 两种写法，返回是否要回 UA 明细。

    参数：
        include：计划书 4.6 节的字符串写法（可英文逗号分隔多个值）。
        include_ua：布尔别名（等价于 include=ua）。

    返回：
        是否返回设备 UA 明细。

    抛出：
        ApiError：include 取值不在白名单时抛 422 invalid_spec（字段级提示）。
    """
    if include is None or not str(include).strip():
        return bool(include_ua)
    values = {item.strip().lower() for item in str(include).split(",") if item.strip()}
    unknown = sorted(values - ALLOWED_INCLUDES)
    if unknown:
        raise ApiError(
            ErrCode.INVALID_SPEC,
            "include 取值不支持",
            hint="include 目前只支持 ua（多个值用英文逗号分隔）",
            retriable=False,
            fields=[
                FieldError(
                    field="include",
                    message=f"不支持的取值：{', '.join(unknown)}",
                    hint="可选值：ua",
                )
            ],
        )
    return bool(include_ua or "ua" in values)


def _ua_rows(
    modes: list[str], pools: Mapping[str, Mapping[str, list[dict]]], limit: int
) -> tuple[list[DeviceUaRow], int, bool]:
    """按 limit 收集 UA 明细，返回 (行, 可用总数, 是否截断)。"""
    rows: list[DeviceUaRow] = []
    available = 0
    truncated = False
    for mode in modes:
        pool = pools[mode]
        for group in DEVICE_GROUPS:
            for index, device in enumerate(pool.get(group) or []):
                available += 1
                if len(rows) >= limit:
                    truncated = True
                    continue
                rows.append(
                    DeviceUaRow(
                        id=_device_id(mode, group, index),
                        mode=mode,
                        group=group,  # type: ignore[arg-type]
                        index=index,
                        user_agent=str(device.get("userAgent") or ""),
                        platform=_optional_text(device.get("platform")),
                        version=_optional_text(device.get("version")),
                        width=_optional_int(device.get("width")),
                        height=_optional_int(device.get("height")),
                        pixel_ratio=_optional_float(device.get("pixelRatio")),
                    )
                )
    return rows, available, truncated


@router.get(
    "/devices/stats",
    response_model=Envelope[DeviceStatsData],
    summary="设备池统计：各模式数量/比例/版本分布（需要 devices:read）",
    description=(
        "只读统计设备库（不改文件、不启动浏览器）。默认只返回聚合数字；"
        "?include=ua 额外返回设备 UA 明细（最多 200 条，需 devices:read；"
        "include_ua=true 是等价别名）。?mode= 可只看某个模式；"
        "该模式设备池为空时返回 409 device_pool_empty。"
    ),
    responses={409: {"description": "该模式设备池为空（device_pool_empty）"}},
)
def devices_stats(
    request: Request,
    mode: ScanMode | None = Query(default=None, description="只统计某个扫码模式"),
    include: str | None = Query(
        default=None,
        max_length=32,
        description="附加数据开关：ua 表示返回设备 UA 明细（计划书 4.6 节的 include=ua）",
    ),
    include_ua: bool = Query(
        default=False,
        description="include=ua 的布尔别名（true 等价于 include=ua），供只支持布尔参数的客户端使用",
    ),
    limit: int = Query(
        default=DEFAULT_UA_ROWS,
        ge=1,
        le=MAX_UA_ROWS,
        description=f"UA 明细条数上限（1-{MAX_UA_ROWS}）",
    ),
    _context: AuthContext = Depends(require_scopes("devices:read")),
) -> dict[str, Any]:
    """返回设备池统计（聚合 + 可选 UA 明细）。"""
    want_ua = _resolve_include(include, include_ua)
    if want_ua and "devices:read" not in _context.scopes:
        # 防御性双检：即便将来放宽基础 scope，UA 明细仍必须 devices:read
        raise ApiError(
            ErrCode.FORBIDDEN_SCOPE,
            "返回设备 UA 明细需要 devices:read scope",
            hint="请改用具备 devices:read 的 token",
            retriable=False,
            data={
                "required_scopes": ["devices:read"],
                "missing_scopes": ["devices:read"],
            },
        )
    settings = get_request_settings(request)
    config_file, pools = load_device_pools(settings)

    modes = [mode.value] if mode is not None else list(RESOURCE_MODES)
    total_devices = sum(_pool_size(pools[item]) for item in modes)
    if total_devices <= 0:
        raise _empty_pool_error(
            "设备池为空，无法提供设备统计",
            mode=mode.value if mode is not None else None,
            detail="所选模式的 android + iphone 设备数均为 0",
        )

    statistics = [_mode_stats(item, pools[item]) for item in modes]
    android_total = sum(item.android for item in statistics)
    iphone_total = sum(item.iphone for item in statistics)
    rows: list[DeviceUaRow] | None = None
    available: int | None = None
    truncated = False
    if want_ua:
        rows, available, truncated = _ua_rows(modes, pools, limit)

    data = DeviceStatsData(
        modes=statistics,
        total_devices=total_devices,
        android=android_total,
        iphone=iphone_total,
        android_ratio=_ratio(android_total, total_devices),
        iphone_ratio=_ratio(iphone_total, total_devices),
        include_ua=want_ua,
        ua_total=available,
        ua_returned=len(rows) if rows is not None else None,
        ua_truncated=truncated,
        devices=rows,
        source_file=config_file.name,
        checked_at=now_rfc3339(),
    )
    logger.info(
        "设备池统计: mode={} total={} include_ua={} request_id={}",
        mode.value if mode is not None else "all",
        total_devices,
        want_ua,
        request_id_of(request),
    )
    return envelope(data.model_dump(), request_id=request_id_of(request))


# --------------------------------------------------------------------------- #
# 2. POST /devices/preview
# --------------------------------------------------------------------------- #


def _match_selected_devices(
    mode: str, pool: Mapping[str, list[dict]], devices: list[dict]
) -> list[tuple[str, str, int | None]]:
    """把预演选中的设备映射回 (分组, 设备 id, 池内序号)。

    select_devices_for_mode 会改写 UA 里的网络类型（WIFI/4G/5G），因此先按原始
    UA 精确匹配，再按抹平网络类型的键匹配；都匹配不上时回退到 UA 指纹 id
    （预演结果依然可用，只是无法与统计里的池内序号对齐）。
    """
    exact: dict[str, list[tuple[str, int]]] = {}
    masked: dict[str, list[tuple[str, int]]] = {}
    for group in DEVICE_GROUPS:
        for index, device in enumerate(pool.get(group) or []):
            user_agent = str(device.get("userAgent") or "")
            exact.setdefault(user_agent, []).append((group, index))
            masked.setdefault(_mask_net_type(user_agent), []).append((group, index))

    used: set[tuple[str, int]] = set()

    def take(candidates: list[tuple[str, int]]) -> tuple[str, int] | None:
        """取第一个未被占用的候选；都被占用时复用第一个（同一台设备被重复选中）。"""
        for candidate in candidates:
            if candidate not in used:
                used.add(candidate)
                return candidate
        return candidates[0] if candidates else None

    result: list[tuple[str, str, int | None]] = []
    for device in devices:
        user_agent = str(device.get("userAgent") or "")
        matched = take(exact.get(user_agent, [])) or take(
            masked.get(_mask_net_type(user_agent), [])
        )
        if matched is not None:
            group, index = matched
            result.append((group, _device_id(mode, group, index), index))
            continue
        group = _group_of(device)
        result.append((group, _fingerprint_id(mode, group, user_agent), None))
    return result


@router.post(
    "/devices/preview",
    response_model=Envelope[DevicePreviewData],
    summary="预演设备分配：返回将被选中的设备 id + UA（不启动浏览器）",
    description=(
        "复用 libs.device_config.select_devices_for_mode 预演设备分配，供 AI 发送前预检："
        "只读设备库、不启动浏览器、不写文件，并快照/还原 random 全局状态，"
        "因此不会消耗真实任务的随机序列。该模式设备池为空时返回 409 device_pool_empty。"
    ),
    responses={409: {"description": "该模式设备池为空（device_pool_empty）"}},
)
def devices_preview(
    payload: DevicePreviewRequest,
    request: Request,
    _context: AuthContext = Depends(require_scopes("devices:read")),
) -> dict[str, Any]:
    """预演一次设备分配，返回设备 id 与本次实际会使用的 UA。"""
    settings = get_request_settings(request)
    config_file, pools = load_device_pools(settings)
    mode = payload.scan_mode.value
    pool = pools[mode]
    if _pool_size(pool) <= 0:
        raise _empty_pool_error(f"{mode} 模式设备池为空，无法预演设备分配", mode=mode)

    # 快照全局 random 状态：预演不消耗真实任务的随机序列（4.6 节）
    state = random.getstate()
    try:
        devices, android_count = select_devices_for_mode(
            mode,
            payload.task_count,
            payload.android_ratio,
            str(config_file),
            android_wechat_ver="",
            iphone_wechat_ver="",
            net_type_wifi=True,
            no_edit_wechat_ver=False,
        )
    finally:
        random.setstate(state)

    matched = _match_selected_devices(mode, pool, devices)
    preview_devices: list[PreviewDevice] = []
    for device, (group, device_id, _index) in zip(devices, matched, strict=True):
        preview_devices.append(
            PreviewDevice(
                id=device_id,
                group=group,  # type: ignore[arg-type]
                user_agent=str(device.get("userAgent") or ""),
                platform=_optional_text(device.get("platform")),
                version=_optional_text(device.get("version")),
                width=_optional_int(device.get("width")),
                height=_optional_int(device.get("height")),
                pixel_ratio=_optional_float(device.get("pixelRatio")),
            )
        )

    data = DevicePreviewData(
        scan_mode=mode,
        task_count=payload.task_count,
        android_count=int(android_count),
        iphone_count=len(preview_devices) - int(android_count),
        android_ratio=payload.android_ratio,
        devices=preview_devices,
        pool={
            "android": len(pool.get("android") or []),
            "iphone": len(pool.get("iphone") or []),
        },
        random_state_preserved=True,
        checked_at=now_rfc3339(),
    )
    logger.info(
        "设备预演: mode={} task_count={} android={} iphone={} request_id={}",
        mode,
        payload.task_count,
        data.android_count,
        data.iphone_count,
        request_id_of(request),
    )
    return envelope(
        data.model_dump(), message="preview", request_id=request_id_of(request)
    )


# --------------------------------------------------------------------------- #
# 3. POST /proxies/test
# --------------------------------------------------------------------------- #

#: 端点格式错误时的统一提示（避免把畸形串回显给调用方）
_ENDPOINT_HINT: Final[str] = (
    "请传 ip:port、scheme://ip:port 或返回 ip:port 的代理 API URL，例如 "
    "1.2.3.4:1080 / socks5://1.2.3.4:1080 / https://api.example.com/get_ip"
)


def _invalid_endpoint(message: str, detail: str | None = None) -> ApiError:
    """构造 422 invalid_spec：endpoint 字段级错误。"""
    return ApiError(
        ErrCode.INVALID_SPEC,
        message,
        hint=_ENDPOINT_HINT,
        retriable=False,
        fields=[
            FieldError(
                field="endpoint",
                message=detail or message,
                hint=_ENDPOINT_HINT,
            )
        ],
    )


def _classify_endpoint(endpoint: str) -> tuple[str, str]:
    """判定代理端点形态，返回 (kind, 规范化端点)。

    - ip:port：不带 scheme 按 SOCKS5（计划书 4.1 节）；
    - scheme://host:port：按对应协议（socks5/socks5h/http/https）；
    - http(s)://...（返回 ip:port 文本的代理 API）：kind=provider。

    抛出：
        ApiError：端点既不是合法 ip:port 也不是 http(s) URL 时抛 422 invalid_spec。
    """
    text = str(endpoint or "").strip()
    if _IP_PORT_PATTERN.match(text) or _PROXY_SCHEME_URL_PATTERN.match(text):
        try:
            validate_proxy_endpoint(text, field="endpoint")
        except ValueError as exc:
            raise _invalid_endpoint("endpoint 不是合法代理端点", str(exc)) from exc
        scheme_match = _PROXY_SCHEME_URL_PATTERN.match(text)
        if scheme_match is not None:
            return scheme_match.group("scheme").lower(), text
        return "socks5", text

    if _HTTP_URL_PATTERN.match(text):
        try:
            validate_http_url(text, field="endpoint")
        except ValueError as exc:
            raise _invalid_endpoint(
                "endpoint 不是合法的代理 API URL", str(exc)
            ) from exc
        return "provider", text

    raise _invalid_endpoint(
        "endpoint 格式不支持",
        "既不是 ip:port，也不是 scheme://ip:port，也不是 http(s) URL",
    )


def probe_proxy(
    endpoint: str,
    *,
    target_url: str | None = None,
    resolve_provider: Any = None,
    probe_outbound: Any = None,
    probe_target: Any = None,
) -> ProxyTestData:
    """测试代理可用性：解析端点 -> 查出口 IP -> （可选）验证目标连通性。

    所有网络函数都通过关键字参数注入（默认取模块级 import，便于单测替换）；
    除端点格式错误（422）外，任何异常都在本函数内收敛成 ok=False 的结果，
    绝不冒成 500。

    参数：
        endpoint：代理端点（ip:port / scheme://ip:port / 代理 API URL）。
        target_url：可选目标 URL；给了就验证代理能否连到该目标。
        resolve_provider：代理 API URL 解析函数（默认 get_proxy_ip）。
        probe_outbound：出口 IP 查询函数（默认 query_outbound_ip）。
        probe_target：目标连通性函数（默认 proxy_can_connect_target_url）。

    返回：
        ProxyTestData（成功与失败同形状）。
    """
    resolve_provider = resolve_provider or get_proxy_ip
    probe_outbound = probe_outbound or query_outbound_ip
    probe_target = probe_target or proxy_can_connect_target_url

    started = time.perf_counter()
    warnings: list[str] = []
    outbound_ip: str | None = None
    error: str | None = None
    connected = False
    kind, normalized = _classify_endpoint(endpoint)
    resolved_proxy = normalized

    try:
        if kind == "provider":
            resolved, real_ip, _export, _operator = resolve_provider(normalized)
            if not resolved:
                error = "代理 API 未返回可用的 ip:port"
            else:
                resolved_proxy = str(resolved)
                outbound_ip = real_ip if isinstance(real_ip, str) and real_ip else None
        else:
            try:
                scheme, host, port, _server = parse_proxy_server(resolved_proxy)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"代理端点解析失败：{exc}") from exc
            kind = (scheme or "socks5").lower()
            if not host or not port:
                error = "代理端点缺少主机或端口"
            else:
                found_ip, _query_url = probe_outbound(resolved_proxy)
                outbound_ip = (
                    found_ip if isinstance(found_ip, str) and found_ip else None
                )

        if error is None:
            if target_url:
                connected, reason = probe_target(resolved_proxy, target_url)
                if not connected:
                    error = str(reason or "代理无法连通目标")
            else:
                connected = bool(outbound_ip)
                if not connected:
                    error = (
                        "出口 IP 查询失败（未提供 target_url 时以出口 IP 可达性判定）"
                    )
    except ApiError:
        raise
    except Exception as exc:  # noqa: BLE001 - 网络/解析异常一律结构化，不抛 500
        logger.warning("代理测试异常: {}（{}）", type(exc).__name__, exc)
        connected = False
        error = f"代理测试异常：{type(exc).__name__}"

    latency_ms = max(0, int(round((time.perf_counter() - started) * 1000)))
    return ProxyTestData(
        ok=bool(connected and error is None),
        endpoint=mask_endpoint(endpoint),
        kind=kind,
        target_url=target_url,
        connected=bool(connected),
        outbound_ip=outbound_ip,
        latency_ms=latency_ms,
        error=redact(error) if error else None,
        warnings=[redact(item) for item in warnings],
        checked_at=now_rfc3339(),
    )


@router.post(
    "/proxies/test",
    response_model=Envelope[ProxyTestData],
    summary="代理连通性与出口 IP 测试（需要 proxies:test）",
    description=(
        "复用引擎的代理工具：ip:port 与 scheme://ip:port 直接测，http(s) 代理 API URL "
        "会先解析出 ip:port 再测。给了 target_url 就验证代理能否连到该目标，"
        "否则以出口 IP 是否可查判定。响应里的 endpoint 已脱敏（口令与 Key 全部抹掉）。"
        "网络不可用/代理连不上时返回 409 proxy_unreachable（结构化失败，不是 500）。"
    ),
    responses={
        409: {"description": "代理不可用（proxy_unreachable，data 内含结构化测试结果）"}
    },
)
def proxies_test(
    payload: ProxyTestRequest,
    request: Request,
    _context: AuthContext = Depends(require_scopes("proxies:test")),
) -> dict[str, Any]:
    """测试代理连通性并返回出口 IP。"""
    target_url = payload.target_url
    if target_url:
        try:
            target_url = validate_http_url(target_url, field="target_url")
        except ValueError as exc:
            raise ApiError(
                ErrCode.INVALID_TARGET_URL,
                "target_url 不合法",
                hint="target_url 必须是 http/https 且包含主机名",
                retriable=False,
                fields=[FieldError(field="target_url", message=str(exc))],
            ) from exc

    probe = probe_proxy(payload.endpoint, target_url=target_url)
    logger.info(
        "代理测试: kind={} ok={} latency_ms={} request_id={}",
        probe.kind,
        probe.ok,
        probe.latency_ms,
        request_id_of(request),
    )
    if not probe.ok:
        raise ApiError(
            ErrCode.PROXY_UNREACHABLE,
            "代理连通性测试失败",
            hint="请确认代理可用、目标域名已加白，或先用无代理任务验证目标本身可达",
            retriable=True,
            data=probe.model_dump(),
        )
    return envelope(probe.model_dump(), message="ok", request_id=request_id_of(request))


# --------------------------------------------------------------------------- #
# 4. GET /config
# --------------------------------------------------------------------------- #


def _parse_setting_ini(path: Path) -> dict[str, str]:
    """只读解析 setting.ini（无 section 头的 key = value 行）。

    与 GUI 的解析口径一致：按第一个 = 切分，忽略空行/注释/section 行，
    因此 proxyUrl = https://...?key=abc 这类带 = 的值不会被截断。
    """
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        logger.warning("读取运行期配置失败: {}（{}）", type(exc).__name__, exc)
        return {}
    values: dict[str, str] = {}
    for raw_line in text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith(("#", ";", "[")):
            continue
        key, separator, value = line.partition("=")
        if not separator:
            continue
        values[key.strip()] = value.strip()
    return values


def _parse_bool_text(raw: str) -> bool:
    """把 ini 里的布尔文本（1/true/yes/on）解析成 bool。"""
    return str(raw).strip().lower() in {"1", "true", "yes", "y", "on"}


def _coerce_setting(kind: str, raw: str) -> tuple[Any, str | None]:
    """按白名单类型强转一个 ini 值，返回 (值, 警告)；失败时值为 None。

    警告文案里绝不回显原始值，避免畸形配置反向泄漏。
    """
    text = str(raw).strip()
    if not text:
        return None, None
    if kind == "bool":
        return _parse_bool_text(text), None
    if kind == "int":
        try:
            return int(text), None
        except ValueError:
            return None, "取值无法解析为整数，已忽略"
    if kind == "ratio":
        try:
            return max(0.0, min(1.0, float(text))), None
        except ValueError:
            return None, "取值无法解析为比例（0-1），已忽略"
    if kind == "mode":
        if text in RESOURCE_MODES:
            return text, None
        return None, "不是受支持的扫码模式，已忽略"
    return text, None


def read_runtime_settings(
    path: Path,
) -> tuple[RuntimeSettingsView, dict[str, str], list[str]]:
    """解析 setting.ini 并只取白名单 12 键。

    参数：
        path：setting.ini 路径（不存在时返回全 None 视图与空原始值）。

    返回：
        (白名单视图, 原始 ini 键值, 警告列表)；警告里绝不回显配置值。
    """
    values = _parse_setting_ini(path) if path.is_file() else {}
    warnings: list[str] = []
    resolved: dict[str, Any] = {}
    for ini_key, field_name, kind in CONFIG_WHITELIST:
        raw = values.get(ini_key)
        if raw is None:
            resolved[field_name] = None
            continue
        value, warning = _coerce_setting(kind, raw)
        if warning:
            warnings.append(f"{ini_key}: {warning}")
        resolved[field_name] = value
    return RuntimeSettingsView(**resolved), values, warnings


def service_config_view(settings: APISettings) -> ServiceConfigView:
    """构造服务自身配置视图（不含任何目录/文件路径）。"""
    return ServiceConfigView(
        api_version=API_VERSION,
        api_prefix=API_PREFIX,
        host=settings.host,
        port=settings.port,
        max_concurrency=settings.max_concurrency,
        token_concurrency=settings.token_concurrency,
        queue_size=settings.queue_size,
        rate_limit_per_minute=settings.rate_limit_per_minute,
        allow_remote=settings.allow_remote,
        allow_private_targets=settings.allow_private_targets,
        cors_origins=list(settings.cors_origins),
        debug=settings.debug,
    )


@router.get(
    "/config",
    response_model=Envelope[ConfigData],
    summary="脱敏配置视图：白名单 12 键 + 服务配置（需要 config:read）",
    description=(
        "只读脱敏视图：setting.ini 只取 12 个非敏感键（其余键只回键名不回值），"
        "服务配置只回并发/限流/监听等非敏感项。响应不含代理、Key 与任何绝对路径；"
        "本接口绝不写入 setting.ini（计划书 4.6 节：PATCH 留到 v2）。"
    ),
)
def get_config(
    request: Request,
    _context: AuthContext = Depends(require_scopes("config:read")),
) -> dict[str, Any]:
    """返回脱敏后的运行期配置与 API 服务配置。"""
    settings = get_request_settings(request)
    settings_path = Path(settings.runtime_dir) / "setting.ini"
    runtime_settings, raw_values, warnings = read_runtime_settings(settings_path)
    withheld = sorted(key for key in raw_values if key not in _WHITELISTED_KEYS)
    if not settings_path.is_file():
        warnings.append("运行目录下未找到 setting.ini，白名单配置全部为 null")

    data = ConfigData(
        settings=runtime_settings,
        settings_available=settings_path.is_file(),
        settings_source=settings_path.name,
        withheld_keys=withheld,
        service=service_config_view(settings),
        redacted=True,
        warnings=warnings,
        checked_at=now_rfc3339(),
    )
    # 兜底脱敏：即便白名单里将来混进可疑值，也在这里统一抹掉
    payload = redact(data.model_dump())
    return envelope(payload, request_id=request_id_of(request))
