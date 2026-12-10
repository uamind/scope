"""KunKun 无头执行内核的对外任务契约（Pydantic v2）。

本模块是 API 层、MCP 工具层、子进程执行器与执行内核之间唯一的任务契约：

- 字段名、默认值与取值范围对齐
  docs/plans/2026-11-23-kunkun-api-service-plan.md 第 4.1 节的 TaskSpec 表格；
- 所有模型 extra="forbid"：未知字段直接判为非法，避免 AI 传错字段被静默忽略；
- 校验失败统一抛 pydantic.ValidationError，并携带字段路径（如
  ("visits", "task_count")），供 API 层转换成 invalid_spec 的 data.fields[]；
- 本模块不 import PySide6，也不 import libs.KunScan，
  因此可以在无显示器、无 Qt 实例的服务器进程里安全 import。

契约冻结约定：本文件的任何字段/默认值/范围变更都属于破坏性契约变更，
必须同步更新 tests/test_engine_spec.py 里的 SPEC_DIGEST_GOLDEN 黄金摘要。
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import datetime
from enum import Enum
from typing import Any, Final, Self
from urllib.parse import urlsplit

from loguru import logger
from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    ValidationInfo,
    field_validator,
    model_validator,
)

from libs.kunkun_engine.errors import TaskError

# ---------------------------------------------------------------------------
# 常量：与计划书 4.1 / 6.5 / 7.6 的硬性上限保持一致
# ---------------------------------------------------------------------------

#: 单请求最多 20 轮访问（6.5 节 visits.task_count 上限 20）
MAX_TASK_COUNT: Final[int] = 20
#: target.urls 单请求最多 10 条（7.2 节单请求 URL 数上限 10）
MAX_TARGET_URLS: Final[int] = 10
#: 停留/间隔秒数上限（4.1 节 dwell / interval 取值 0-600）
MAX_RANGE_SECONDS: Final[int] = 600
#: 扫码次数区间上下限（4.1 节 scan_count 取值 1-20）
MAX_SCAN_COUNT: Final[int] = 20
#: 任务超时区间（4.1 节 limits.timeout_seconds 取值 60-3600）
MIN_TIMEOUT_SECONDS: Final[int] = 60
MAX_TIMEOUT_SECONDS: Final[int] = 3600
#: 视觉调用预算上限（4.1 节 limits.max_vision_calls 取值 0-200）
MAX_VISION_CALLS: Final[int] = 200
#: 验证码最大处理轮数（4.1 节正文明确上限 5）
MAX_CAPTCHA_ROUNDS: Final[int] = 5
#: 单任务结果条数上限（4.5 节单任务结果上限 500 条）
MAX_VISIT_RESULTS: Final[int] = 500
#: 允许的目标 URL / 回调 URL 协议
ALLOWED_URL_SCHEMES: Final[frozenset[str]] = frozenset({"http", "https"})
#: 代理端点允许的协议；不带 scheme 的 ip:port 按 SOCKS5 处理（4.1 节）
ALLOWED_PROXY_SCHEMES: Final[frozenset[str]] = frozenset(
    {"socks5", "socks5h", "http", "https"}
)

_PROXY_ENDPOINT_RE: Final[re.Pattern[str]] = re.compile(
    r"^(?:(?P<scheme>[A-Za-z][A-Za-z0-9+.\-]*)://)?"
    r"(?:(?P<userinfo>[^@/\s]+)@)?"
    r"(?P<host>\[[0-9A-Fa-f:.]+\]|[^:/\s@]+)"
    r":(?P<port>\d{1,5})/?$"
)


# ---------------------------------------------------------------------------
# 枚举
# ---------------------------------------------------------------------------


class ScanMode(str, Enum):
    """扫码模式，与 libs/device_config.DEVICE_MODES 对齐。"""

    WECHAT = "wechat"
    BROWSER = "browser"
    QQ = "qq"
    SOUL = "soul"


class BrowserEngine(str, Enum):
    """浏览器内核选择；auto 复用 should_use_chromium_for_device 规则。"""

    AUTO = "auto"
    CHROMIUM = "chromium"
    FIREFOX = "firefox"


class BrowserDriverKind(str, Enum):
    """浏览器驱动实现选择（计划书 §5.2）。

    auto 跟随 configs.BROWSER_DRIVER（环境变量 KUNKUN_BROWSER_DRIVER 优先）；
    显式值只对 Chromium 生效，Firefox 内核始终由 Playwright 后端驱动。
    """

    AUTO = "auto"
    NODRIVER = "nodriver"
    PLAYWRIGHT = "playwright"


class TaskState(str, Enum):
    """任务状态机（计划书 4.2 节）。"""

    QUEUED = "queued"
    PREPARING = "preparing"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    TIMED_OUT = "timed_out"
    INTERRUPTED = "interrupted"

    @property
    def is_terminal(self) -> bool:
        """是否为终态（终态不可变，重跑必须生成新 task_id）。"""
        return self in TERMINAL_TASK_STATES

    @property
    def is_active(self) -> bool:
        """是否为服务重启后需要标记 interrupted 的活动态。"""
        return self in ACTIVE_TASK_STATES


#: 终态集合（4.2 节终态不可变；interrupted 由重启恢复写入，同样不再推进）
TERMINAL_TASK_STATES: Final[frozenset[TaskState]] = frozenset(
    {
        TaskState.SUCCEEDED,
        TaskState.FAILED,
        TaskState.CANCELLED,
        TaskState.TIMED_OUT,
        TaskState.INTERRUPTED,
    }
)
#: 活动态集合（4.2 节重启恢复时统一标记为 interrupted）
ACTIVE_TASK_STATES: Final[frozenset[TaskState]] = frozenset(
    {TaskState.QUEUED, TaskState.PREPARING, TaskState.RUNNING}
)


class TaskPhase(str, Enum):
    """任务阶段；visits 为访问轮次阶段（对齐 5.3 节详情样例的 phase）。"""

    PREPARING = "preparing"
    RUNNING = "running"
    VISITS = "visits"
    FINALIZING = "finalizing"


class TaskEventType(str, Enum):
    """事件类型（计划书 4.4 节）。"""

    TASK_QUEUED = "task.queued"
    TASK_STARTED = "task.started"
    TASK_PHASE = "task.phase"
    VISIT_STARTED = "visit.started"
    VISIT_COMPLETED = "visit.completed"
    VISIT_FAILED = "visit.failed"
    TASK_SUCCEEDED = "task.succeeded"
    TASK_FAILED = "task.failed"
    TASK_CANCELLED = "task.cancelled"
    TASK_TIMED_OUT = "task.timed_out"
    CALLBACK_FAILED = "callback_failed"
    HEARTBEAT = "heartbeat"


class VisitStatus(str, Enum):
    """单轮访问状态（结果最小集 4.5 节的 status 字段）。"""

    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"
    SKIPPED = "skipped"


# ---------------------------------------------------------------------------
# 通用校验工具
# ---------------------------------------------------------------------------


def _now_tz() -> datetime:
    """返回带本地时区的当前时间（API 契约要求 RFC3339 带时区）。"""
    return datetime.now().astimezone()


def _ensure_aware(value: datetime) -> datetime:
    """把 naive datetime 补成本地时区，保证对外时间字段始终带时区。"""
    if value.tzinfo is None:
        return value.astimezone()
    return value


def validate_http_url(value: str, *, field: str = "url") -> str:
    """校验并返回 http/https URL 文本。

    只做「协议 + 非空主机」校验，不做归一化：归一化（提取第一个链接、
    去末尾标点）由 T4 计划器 / 服务层完成，避免契约层改变调用方传入的 URL。
    """
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{field} 不能为空")
    if any(char.isspace() for char in text):
        raise ValueError(f"{field} 不能包含空白字符")
    try:
        parsed = urlsplit(text)
    except ValueError as exc:  # 例如端口不是数字
        raise ValueError(f"{field} 不是合法 URL：{exc}") from exc
    if parsed.scheme.lower() not in ALLOWED_URL_SCHEMES:
        raise ValueError(
            f"{field} 协议必须是 http 或 https，当前为 {parsed.scheme or '(空)'}"
        )
    if not parsed.netloc or not parsed.hostname:
        raise ValueError(f"{field} 必须包含非空主机名")
    return text


def validate_proxy_endpoint(value: str, *, field: str = "proxy") -> str:
    """校验并返回代理端点文本（ip:port 或 scheme://ip:port）。

    与 4.1 节一致：不带 scheme 的 ip:port 视为 SOCKS5；解析（返回
    scheme/host/port）由 T4 的 engine/proxy.py 负责，本函数只做契约校验。
    """
    text = str(value or "").strip()
    if not text:
        raise ValueError(f"{field} 不能为空")
    match = _PROXY_ENDPOINT_RE.match(text)
    if not match:
        raise ValueError(f"{field} 必须形如 ip:port 或 scheme://ip:port")
    scheme = (match.group("scheme") or "socks5").lower()
    if scheme not in ALLOWED_PROXY_SCHEMES:
        raise ValueError(
            f"{field} 协议必须是 socks5/socks5h/http/https 之一，当前为 {scheme}"
        )
    port = int(match.group("port"))
    if not 1 <= port <= 65535:
        raise ValueError(f"{field} 端口必须在 1-65535 之间，当前为 {port}")
    return text


# ---------------------------------------------------------------------------
# 子模型：target / visits / dwell / interval / device / proxy / browser /
# automation / output / limits（顺序与 4.1 节表格一致）
# ---------------------------------------------------------------------------


class TargetSpec(BaseModel):
    """访问目标：url 与 urls 二选一（4.1 节）。"""

    model_config = ConfigDict(extra="forbid")

    url: str | None = Field(
        default=None,
        description="单个目标 URL，必须 http/https；与 urls 二选一",
    )
    urls: list[str] | None = Field(
        default=None,
        description="批量目标 URL，1-10 条，每项必须 http/https；与 url 二选一",
    )

    @field_validator("url", mode="before")
    @classmethod
    def _validate_url(cls, value: Any) -> str | None:
        """校验单个目标 URL。"""
        if value is None:
            return None
        text = str(value).strip()
        if not text:
            raise ValueError("target.url 不能为空字符串，可省略该字段")
        return validate_http_url(text, field="target.url")

    @field_validator("urls", mode="before")
    @classmethod
    def _validate_urls(cls, value: Any) -> list[str] | None:
        """校验批量目标 URL：不超过 10 条、每项 http/https。"""
        if value is None:
            return None
        if not isinstance(value, (list, tuple)):
            # pydantic 校验器必须抛 ValueError 才能被包装成 ValidationError
            raise ValueError("target.urls 必须是字符串数组")  # noqa: TRY004
        items = [str(item).strip() for item in value]
        if len(items) > MAX_TARGET_URLS:
            raise ValueError(
                f"target.urls 最多 {MAX_TARGET_URLS} 条，当前 {len(items)} 条"
            )
        return [validate_http_url(item, field="target.urls[]") for item in items]

    @model_validator(mode="after")
    def _check_target_choice(self) -> Self:
        """强制「url / urls 二选一」。"""
        has_url = bool(self.url)
        has_urls = bool(self.urls)
        if has_url and has_urls:
            raise ValueError("target.url 与 target.urls 只能二选一，不能同时提供")
        if not has_url and not has_urls:
            raise ValueError("target 必须提供 url 或 urls 之一")
        return self

    def all_urls(self) -> list[str]:
        """返回解析后的目标 URL 列表（url 优先，其次 urls）。"""
        if self.url:
            return [self.url]
        return list(self.urls or [])


class ScanCountSpec(BaseModel):
    """每轮访问的扫码次数区间（4.1 节 scan_count.min/max，1-20 且 min<=max）。"""

    model_config = ConfigDict(extra="forbid")

    min: int = Field(default=1, ge=1, le=MAX_SCAN_COUNT, description="最少扫码次数")
    max: int = Field(default=3, ge=1, le=MAX_SCAN_COUNT, description="最多扫码次数")

    @field_validator("max")
    @classmethod
    def _check_scan_count_order(cls, value: int, info: ValidationInfo) -> int:
        """max 不得小于 min。"""
        minimum = info.data.get("min")
        if isinstance(minimum, int) and value < minimum:
            raise ValueError(
                f"visits.scan_count.max 必须 >= min，当前 min={minimum} max={value}"
            )
        return value


class VisitSpec(BaseModel):
    """访问轮次配置（4.1 节 visits 分组）。"""

    model_config = ConfigDict(extra="forbid")

    task_count: int = Field(
        default=1, ge=1, le=MAX_TASK_COUNT, description="访问轮数，1-20"
    )
    scan_count: ScanCountSpec = Field(
        default_factory=ScanCountSpec, description="每轮扫码次数区间"
    )
    scan_once_ratio: float = Field(
        default=0.5, ge=0.0, le=1.0, description="单次扫码比例，0-1"
    )


class DwellSpec(BaseModel):
    """停留时长区间（4.1 节 dwell，0-600 秒，min<=max）。"""

    model_config = ConfigDict(extra="forbid")

    min_seconds: int = Field(
        default=8, ge=0, le=MAX_RANGE_SECONDS, description="最短停留秒数"
    )
    max_seconds: int = Field(
        default=20, ge=0, le=MAX_RANGE_SECONDS, description="最长停留秒数"
    )

    @field_validator("max_seconds")
    @classmethod
    def _check_dwell_order(cls, value: int, info: ValidationInfo) -> int:
        """max 不得小于 min。"""
        minimum = info.data.get("min_seconds")
        if isinstance(minimum, int) and value < minimum:
            raise ValueError(
                "dwell.max_seconds 必须 >= dwell.min_seconds，"
                f"当前 min={minimum} max={value}"
            )
        return value


class IntervalSpec(BaseModel):
    """任务间隔区间（4.1 节 interval，0-600 秒，min<=max）。"""

    model_config = ConfigDict(extra="forbid")

    min_seconds: int = Field(
        default=5, ge=0, le=MAX_RANGE_SECONDS, description="最短间隔秒数"
    )
    max_seconds: int = Field(
        default=15, ge=0, le=MAX_RANGE_SECONDS, description="最长间隔秒数"
    )

    @field_validator("max_seconds")
    @classmethod
    def _check_interval_order(cls, value: int, info: ValidationInfo) -> int:
        """max 不得小于 min。"""
        minimum = info.data.get("min_seconds")
        if isinstance(minimum, int) and value < minimum:
            raise ValueError(
                "interval.max_seconds 必须 >= interval.min_seconds，"
                f"当前 min={minimum} max={value}"
            )
        return value


class DeviceSpec(BaseModel):
    """设备池选择策略（4.1 节 device 分组）。"""

    model_config = ConfigDict(extra="forbid")

    android_ratio: float = Field(
        default=0.5, ge=0.0, le=1.0, description="Android 设备占比，0-1"
    )
    engine: BrowserEngine = Field(
        default=BrowserEngine.AUTO,
        description=(
            "浏览器内核：auto（默认）= Firefox 优先，只有 Firefox 不可用才回退 "
            "Chromium；chromium = 显式使用系统 Chrome；firefox = 显式使用 Firefox。"
            "默认不是 Chrome；桌面 GUI 的勾选态不进入 API/MCP，API 任务的"
            "内核只由本字段决定"
        ),
    )
    random_device: bool = Field(default=True, description="是否随机选择设备")
    no_edit_wechat_version: bool = Field(
        default=True, description="是否禁止改写微信版本"
    )
    android_wechat_version: str | None = Field(
        default=None, description="指定 Android 微信版本；None/空 表示不指定"
    )
    iphone_wechat_version: str | None = Field(
        default=None, description="指定 iPhone 微信版本；None/空 表示不指定"
    )

    @field_validator(
        "android_wechat_version", "iphone_wechat_version", mode="before"
    )
    @classmethod
    def _normalize_version(cls, value: Any) -> str | None:
        """空字符串归一化为 None；非空版本号限长 32。"""
        if value is None:
            return None
        text = str(value).strip()
        if not text:
            return None
        if len(text) > 32:
            raise ValueError("微信版本号长度不能超过 32 个字符")
        return text


class ProxySpec(BaseModel):
    """代理配置（4.1 节 proxy 分组）。"""

    model_config = ConfigDict(extra="forbid")

    normal: str | None = Field(
        default=None, description="普通代理端点，ip:port 默认 SOCKS5"
    )
    traffic: str | None = Field(
        default=None, description="流量代理端点，ip:port 默认 SOCKS5"
    )
    traffic_ratio: float = Field(
        default=0.0, ge=0.0, le=1.0, description="流量代理比例，0-1"
    )
    no_proxy: bool = Field(default=False, description="true 时忽略以上代理配置")
    test_connectivity: bool = Field(
        default=True, description="任务开始前是否测试代理连通目标 URL"
    )

    @field_validator("normal", "traffic", mode="before")
    @classmethod
    def _validate_endpoint(cls, value: Any) -> str | None:
        """校验代理端点格式；空字符串归一化为 None。"""
        if value is None:
            return None
        text = str(value).strip()
        if not text:
            return None
        return validate_proxy_endpoint(text, field="proxy")


class BrowserSpec(BaseModel):
    """浏览器配置（4.1 节 browser 分组）。"""

    model_config = ConfigDict(extra="forbid")

    headless: bool = Field(default=True, description="是否无头运行；服务端默认 true")
    tag: str = Field(
        default="api",
        min_length=1,
        max_length=32,
        description="窗口标识（1-32 字符），写入 document.title 与报告名",
    )
    record_automation: bool = Field(default=False, description="是否录制自动化规则")
    driver: BrowserDriverKind = Field(
        default=BrowserDriverKind.AUTO,
        description="驱动实现；auto 跟随 configs.BROWSER_DRIVER（环境变量优先）",
    )

    @field_validator("tag", mode="before")
    @classmethod
    def _normalize_tag(cls, value: Any) -> str:
        """去掉首尾空白并拒绝空标识。"""
        text = str(value if value is not None else "").strip()
        if not text:
            raise ValueError("browser.tag 不能为空")
        if len(text) > 32:
            raise ValueError("browser.tag 长度必须为 1-32 个字符")
        return text


class CaptchaSpec(BaseModel):
    """验证码处理配置（4.1 节 automation.captcha）。"""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=True, description="是否启用自动验证码")
    rate: float = Field(default=1.0, ge=0.0, le=1.0, description="处理比例，0-1")
    timeout_seconds: int = Field(
        default=20, ge=1, le=120, description="单轮验证码处理超时秒数"
    )
    max_rounds: int = Field(
        default=MAX_CAPTCHA_ROUNDS,
        ge=0,
        le=MAX_CAPTCHA_ROUNDS,
        description="验证码最大处理轮数，上限 5",
    )


class SimulateClickSpec(BaseModel):
    """自动点击配置（4.1 节 automation.simulate_click）。"""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=True, description="是否启用自动点击")
    rate: float = Field(default=1.0, ge=0.0, le=1.0, description="点击比例，0-1")


class AutoReplySpec(BaseModel):
    """自动回复配置；v1 兼容字段，未接通任何实现（4.1 节）。"""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = Field(default=False, description="是否启用自动回复；v1 不接通")


class AutomationSpec(BaseModel):
    """自动化能力开关（4.1 节 automation 分组）。"""

    model_config = ConfigDict(extra="forbid")

    captcha: CaptchaSpec = Field(
        default_factory=CaptchaSpec, description="验证码处理配置"
    )
    simulate_click: SimulateClickSpec = Field(
        default_factory=SimulateClickSpec, description="自动点击配置"
    )
    auto_reply: AutoReplySpec = Field(
        default_factory=AutoReplySpec, description="自动回复配置（v1 未接通）"
    )


class OutputSpec(BaseModel):
    """输出与回调配置（4.1 节 output 分组）。"""

    model_config = ConfigDict(extra="forbid")

    report: bool = Field(default=True, description="是否落盘上粉记录 JSON 报告")
    screenshots: bool = Field(default=True, description="是否保存截图产物")
    callback_url: str | None = Field(
        default=None, description="终态 webhook 回调地址，http/https"
    )
    include_user_agent: bool = Field(
        default=True, description="结果是否包含完整 UA"
    )

    @field_validator("callback_url", mode="before")
    @classmethod
    def _validate_callback_url(cls, value: Any) -> str | None:
        """校验回调地址；空字符串归一化为 None。"""
        if value is None:
            return None
        text = str(value).strip()
        if not text:
            return None
        return validate_http_url(text, field="output.callback_url")


class LimitsSpec(BaseModel):
    """任务级安全阀（4.1 节 limits 分组）。"""

    model_config = ConfigDict(extra="forbid")

    timeout_seconds: int = Field(
        default=900,
        ge=MIN_TIMEOUT_SECONDS,
        le=MAX_TIMEOUT_SECONDS,
        description="任务总超时秒数，60-3600",
    )
    max_vision_calls: int = Field(
        default=20,
        ge=0,
        le=MAX_VISION_CALLS,
        description="视觉调用预算，0-200",
    )
    allow_test_mode: bool = Field(
        default=False,
        description="必须显式 true 才允许 dwell.min_seconds=0 的无限测试模式",
    )


# ---------------------------------------------------------------------------
# 顶层任务契约
# ---------------------------------------------------------------------------


class TaskSpec(BaseModel):
    """对外唯一的任务契约（计划书 4.1 节）。

    dry_run=true 只生成执行计划、不启动浏览器（4.1 节 dry_run）。

    validate_default=True 让 limits 的校验器在 limits 未显式提供时也会执行，
    从而保证「dwell.min_seconds=0 必须 allow_test_mode=true」对默认值同样生效。
    """

    model_config = ConfigDict(extra="forbid", validate_default=True)

    target: TargetSpec = Field(description="访问目标（url 或 urls 二选一）")
    scan_mode: ScanMode = Field(default=ScanMode.WECHAT, description="扫码模式")
    visits: VisitSpec = Field(default_factory=VisitSpec, description="访问轮次配置")
    dwell: DwellSpec = Field(default_factory=DwellSpec, description="停留时长区间")
    interval: IntervalSpec = Field(
        default_factory=IntervalSpec, description="任务间隔区间"
    )
    device: DeviceSpec = Field(default_factory=DeviceSpec, description="设备选择策略")
    proxy: ProxySpec = Field(default_factory=ProxySpec, description="代理配置")
    browser: BrowserSpec = Field(default_factory=BrowserSpec, description="浏览器配置")
    automation: AutomationSpec = Field(
        default_factory=AutomationSpec, description="自动化能力开关"
    )
    output: OutputSpec = Field(default_factory=OutputSpec, description="输出与回调配置")
    limits: LimitsSpec = Field(default_factory=LimitsSpec, description="任务安全阀")
    dry_run: bool = Field(default=False, description="true 只生成计划，不启动浏览器")

    @field_validator("limits")
    @classmethod
    def _check_allow_test_mode(
        cls, value: LimitsSpec, info: ValidationInfo
    ) -> LimitsSpec:
        """dwell.min_seconds=0 是无限测试循环，必须显式开启 allow_test_mode。"""
        dwell = info.data.get("dwell")
        if isinstance(dwell, DwellSpec) and dwell.min_seconds == 0:
            if not value.allow_test_mode:
                raise ValueError(
                    "dwell.min_seconds=0 表示无限测试循环，"
                    "必须显式设置 limits.allow_test_mode=true"
                )
            logger.warning(
                "任务启用测试模式：dwell.min_seconds=0 将按无限测试循环运行，"
                "请勿在生产环境使用"
            )
        return value

    @property
    def resolved_urls(self) -> list[str]:
        """返回本任务的目标 URL 列表（未归一化，归一化由计划器完成）。"""
        return self.target.all_urls()

    def canonical_json(self) -> str:
        """返回规范 JSON 文本（键排序、紧凑分隔符、中文不转义）。"""
        return canonical_spec_json(self)

    def digest(self) -> str:
        """返回本 spec 的 sha256 契约摘要，用于幂等与审计。"""
        return spec_digest(self)


def canonical_spec_json(spec: TaskSpec) -> str:
    """把 TaskSpec 序列化为规范 JSON：sort_keys + 紧凑分隔符 + 不转义中文。

    规范 JSON 是 spec_digest 的唯一输入，任何序列化细节变化都会改变摘要，
    因此这里显式固定 sort_keys=True、separators=(",", ":")、ensure_ascii=False。
    """
    if not isinstance(spec, TaskSpec):
        raise TypeError("canonical_spec_json 仅接受 TaskSpec 实例")
    payload = spec.model_dump(mode="json")
    return json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    )


def spec_digest(spec: TaskSpec) -> str:
    """返回 spec 的 sha256 十六进制摘要（64 位小写）。

    同一 spec 任意构造顺序得到相同摘要；任意字段变化都会改变摘要，
    供 Idempotency-Key 与审计 spec_digest 使用（4.2 / 7.5 节）。
    """
    canonical = canonical_spec_json(spec)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


# ---------------------------------------------------------------------------
# 执行计划（planner 输出，4.3 节 / 5.3 节预览）
# ---------------------------------------------------------------------------


class PlannedDevice(BaseModel):
    """计划选中的具体设备（对应 5.3 节 device_plan[]）。"""

    model_config = ConfigDict(extra="forbid")

    id: str = Field(min_length=1, description="设备唯一标识，例如 wx-android-014")
    platform: str = Field(default="", description="设备平台，例如 Android / iPhone")
    user_agent: str = Field(default="", description="设备完整 UA")
    engine: BrowserEngine = Field(
        default=BrowserEngine.AUTO, description="该设备实际使用的浏览器内核"
    )


class PlannedProxy(BaseModel):
    """计划使用的代理（对应 5.3 节 proxy_plan[]）。"""

    model_config = ConfigDict(extra="forbid")

    kind: str = Field(default="socks5", description="代理协议：socks5 / http")
    endpoint: str = Field(default="", description="脱敏后的代理端点 ip:port")
    reachable: bool | None = Field(
        default=None, description="连通性预检结果；None 表示未预检"
    )
    outbound_ip: str | None = Field(default=None, description="预检得到的出口 IP")


class PlannedVisit(BaseModel):
    """计划中的一轮访问（planner 输出，runner 按序执行）。"""

    model_config = ConfigDict(extra="forbid")

    visit_index: int = Field(ge=1, description="轮次序号，从 1 开始")
    target_url: str = Field(description="本轮目标 URL（已归一化）")
    device: PlannedDevice = Field(description="本轮选中的设备")
    proxy: PlannedProxy | None = Field(default=None, description="本轮代理；None 直连")
    scan_count: int = Field(ge=0, description="本轮扫码次数")
    dwell_seconds: int = Field(
        ge=0, le=MAX_RANGE_SECONDS, description="本轮实际停留秒数"
    )
    interval_seconds: int = Field(
        ge=0, le=MAX_RANGE_SECONDS, description="本轮结束后的间隔秒数（最后一轮为 0）"
    )

    @field_validator("target_url", mode="before")
    @classmethod
    def _validate_target_url(cls, value: Any) -> str:
        """校验计划目标 URL。"""
        return validate_http_url(str(value or ""), field="PlannedVisit.target_url")


class TaskPlan(BaseModel):
    """spec -> plan 的执行计划（4.3 节 planner）。

    spec_digest 必须等于 spec_digest(spec)，防止计划与 spec 漂移。
    """

    model_config = ConfigDict(extra="forbid")

    spec: TaskSpec = Field(description="生成该计划的原始 spec")
    spec_digest: str = Field(
        pattern=r"^[0-9a-f]{64}$", description="spec 的 sha256 摘要"
    )
    scan_mode: ScanMode = Field(description="冗余的扫码模式，必须与 spec 一致")
    targets: list[str] = Field(
        default_factory=list, description="本轮计划覆盖的目标 URL 列表（已归一化）"
    )
    visits: list[PlannedVisit] = Field(
        default_factory=list, description="按顺序执行的访问计划"
    )
    estimated_duration_seconds: int = Field(
        default=0, ge=0, description="预计耗时秒数"
    )
    dry_run: bool = Field(default=False, description="是否仅预览（不启动浏览器）")
    warnings: list[str] = Field(
        default_factory=list, description="计划期告警（给 AI 的人读提示）"
    )
    created_at: datetime = Field(default_factory=_now_tz, description="计划生成时间")

    @field_validator("targets", mode="before")
    @classmethod
    def _validate_targets(cls, value: Any) -> list[str]:
        """逐条校验计划目标 URL。"""
        if value is None:
            return []
        if not isinstance(value, (list, tuple)):
            # pydantic 校验器必须抛 ValueError 才能被包装成 ValidationError
            raise ValueError("plan.targets 必须是字符串数组")  # noqa: TRY004
        return [
            validate_http_url(str(item).strip(), field="plan.targets[]")
            for item in value
        ]

    @field_validator("created_at")
    @classmethod
    def _normalize_created_at(cls, value: datetime) -> datetime:
        """补时区，保证对外 RFC3339 带时区。"""
        return _ensure_aware(value)

    @model_validator(mode="after")
    def _check_plan_consistency(self) -> Self:
        """校验计划与 spec 的一致性（摘要 / 模式）。"""
        expected = spec_digest(self.spec)
        if self.spec_digest != expected:
            raise ValueError(
                "plan.spec_digest 与 plan.spec 不一致，请使用 spec_digest(spec) 生成摘要"
            )
        if self.scan_mode != self.spec.scan_mode:
            raise ValueError("plan.scan_mode 必须与 spec.scan_mode 一致")
        return self

    @property
    def visit_count(self) -> int:
        """计划中的访问轮数。"""
        return len(self.visits)


# ---------------------------------------------------------------------------
# 结果与摘要（4.5 节 / 5.3 节）
# ---------------------------------------------------------------------------


class DeviceInfo(BaseModel):
    """结果里的设备信息最小集（4.5 节 device）。"""

    model_config = ConfigDict(extra="forbid")

    platform: str = Field(default="", description="平台，例如 Android")
    width: int = Field(default=0, ge=0, description="视口宽度 CSS 像素")
    height: int = Field(default=0, ge=0, description="视口高度 CSS 像素")
    pixel_ratio: float = Field(default=1.0, ge=0.0, description="设备像素比")
    renderer: str | None = Field(default=None, description="WebGL 渲染器字符串")


class ProxyInfo(BaseModel):
    """结果里的代理解析信息（4.5 节 proxy，已脱敏）。"""

    model_config = ConfigDict(extra="forbid")

    kind: str = Field(default="socks5", description="代理协议：socks5 / http")
    endpoint: str = Field(default="", description="脱敏后的代理端点 ip:port")


class VisitResult(BaseModel):
    """单轮访问结果最小集（4.5 节，字段固定、英文键、单位后缀明确）。

    共 18 字段：前 15 个是 4.5 节的结果最小集，末尾三个是本版新增的可观测字段
    （计划书 §4.6）——kernel / backend / engine_mismatch 记录「这一轮到底用了哪个
    内核、哪个驱动后端、选择是否与设备或站点冲突」，让「显式选了 Chrome 却静默
    跑成 Firefox」这类偷偷回退可被审计。三个字段都带默认值，旧构造（不传新字段）
    仍然可用；失败轮同样要带 kernel/backend，否则回退痕迹会消失。
    """

    model_config = ConfigDict(extra="forbid")

    visit_index: int = Field(ge=1, description="轮次序号，从 1 开始")
    status: VisitStatus = Field(
        default=VisitStatus.SUCCEEDED, description="本轮状态"
    )
    target_url: str = Field(description="码字链接：本轮目标 URL")
    landing_url: str | None = Field(
        default=None, description="落地页 URL（iframe 包装页取最终 URL）"
    )
    visited_at: datetime = Field(
        default_factory=_now_tz, description="访问时间（RFC3339 带时区）"
    )
    dwell_seconds: int = Field(default=0, ge=0, description="停留秒数")
    scan_count: int = Field(default=0, ge=0, description="扫码次数")
    clicked: bool = Field(default=False, description="是否发生自动点击")
    captcha_solved: bool = Field(default=False, description="是否处理过验证码")
    outbound_ip: str | None = Field(default=None, description="出口 IP")
    user_agent: str | None = Field(
        default=None, description="完整 UA；include_user_agent=false 时为 None"
    )
    device: DeviceInfo | None = Field(default=None, description="设备信息")
    proxy: ProxyInfo | None = Field(default=None, description="代理信息")
    artifacts: list[str] = Field(
        default_factory=list, description="本轮产物 artifact_id 列表"
    )
    error: TaskError | None = Field(default=None, description="本轮失败错误")
    kernel: str | None = Field(
        default=None,
        description=(
            "本轮实际使用的内核：firefox / chromium；"
            "None 表示还没走到内核选择（提前取消、代理不可达等）"
        ),
    )
    backend: str | None = Field(
        default=None,
        description=(
            "本轮实际使用的驱动后端：playwright / nodriver；"
            "None 表示还没走到内核选择"
        ),
    )
    engine_mismatch: bool = Field(
        default=False,
        description=(
            "显式选择的内核与设备/站点家族冲突时为 True"
            "（显式 chromium × iPhone、× BrowserScan）；auto 路径恒为 False"
        ),
    )

    @field_validator("target_url", mode="before")
    @classmethod
    def _validate_target_url(cls, value: Any) -> str:
        """校验结果目标 URL。"""
        return validate_http_url(str(value or ""), field="VisitResult.target_url")

    @field_validator("landing_url", mode="before")
    @classmethod
    def _validate_landing_url(cls, value: Any) -> str | None:
        """落地页 URL 为空时归一化为 None。"""
        if value is None:
            return None
        text = str(value).strip()
        if not text:
            return None
        return validate_http_url(text, field="VisitResult.landing_url")

    @field_validator("visited_at")
    @classmethod
    def _normalize_visited_at(cls, value: datetime) -> datetime:
        """补时区，保证对外 RFC3339 带时区。"""
        return _ensure_aware(value)


class TaskSummary(BaseModel):
    """任务摘要：EngineRunner 的返回值，也是终态事件的 summary（4.4 节）。"""

    model_config = ConfigDict(extra="forbid")

    status: TaskState = Field(default=TaskState.SUCCEEDED, description="任务终态")
    phase: TaskPhase = Field(
        default=TaskPhase.FINALIZING, description="结束时所在阶段"
    )
    planned_visits: int = Field(default=0, ge=0, description="计划访问轮数")
    completed_visits: int = Field(default=0, ge=0, description="已完成访问轮数")
    succeeded: int = Field(default=0, ge=0, description="成功轮数")
    failed: int = Field(default=0, ge=0, description="失败轮数")
    outbound_ips: list[str] = Field(
        default_factory=list, description="去重后的出口 IP 列表"
    )
    clicked: int = Field(default=0, ge=0, description="发生点击的轮数")
    captcha_solved: int = Field(default=0, ge=0, description="处理验证码的轮数")
    started_at: datetime | None = Field(default=None, description="开始时间")
    finished_at: datetime | None = Field(default=None, description="结束时间")
    duration_seconds: int | None = Field(
        default=None, ge=0, description="总耗时秒数"
    )
    visit_results: list[VisitResult] = Field(
        default_factory=list,
        description=f"全部访问结果，最多 {MAX_VISIT_RESULTS} 条",
    )
    error: TaskError | None = Field(default=None, description="任务级失败错误")
    dry_run: bool = Field(default=False, description="是否为 dry_run 摘要")

    @field_validator("started_at", "finished_at")
    @classmethod
    def _normalize_times(cls, value: datetime | None) -> datetime | None:
        """补时区，保证对外 RFC3339 带时区。"""
        if value is None:
            return None
        return _ensure_aware(value)

    @model_validator(mode="after")
    def _check_visit_results_limit(self) -> Self:
        """结果条数不得超过 4.5 节的上限。"""
        if len(self.visit_results) > MAX_VISIT_RESULTS:
            raise ValueError(
                f"summary.visit_results 最多 {MAX_VISIT_RESULTS} 条，"
                f"当前 {len(self.visit_results)} 条"
            )
        return self


class TaskEvent(BaseModel):
    """任务事件（4.4 节事件表；SSE 的 data 即本模型的 JSON）。

    seq 由服务层数据库自增分配；引擎本地生成事件时保持 0，由
    ProgressSink 实现方回填真实序号。
    """

    model_config = ConfigDict(extra="forbid")

    seq: int = Field(default=0, ge=0, description="事件序号，服务端自增；本地生成为 0")
    task_id: str = Field(default="", description="任务 ID，服务端创建后回填")
    at: datetime = Field(default_factory=_now_tz, description="事件时间（带时区）")
    type: TaskEventType = Field(description="事件类型，见 4.4 节")
    data: dict[str, Any] = Field(
        default_factory=dict, description="事件载荷（按事件类型定义）"
    )

    @field_validator("task_id", mode="before")
    @classmethod
    def _normalize_task_id(cls, value: Any) -> str:
        """任务 ID 去掉首尾空白。"""
        return str(value or "").strip()

    @field_validator("at")
    @classmethod
    def _normalize_at(cls, value: datetime) -> datetime:
        """补时区，保证对外 RFC3339 带时区。"""
        return _ensure_aware(value)


__all__ = [
    "ACTIVE_TASK_STATES",
    "ALLOWED_PROXY_SCHEMES",
    "ALLOWED_URL_SCHEMES",
    "MAX_CAPTCHA_ROUNDS",
    "MAX_RANGE_SECONDS",
    "MAX_SCAN_COUNT",
    "MAX_TARGET_URLS",
    "MAX_TASK_COUNT",
    "MAX_TIMEOUT_SECONDS",
    "MAX_VISION_CALLS",
    "MAX_VISIT_RESULTS",
    "MIN_TIMEOUT_SECONDS",
    "TERMINAL_TASK_STATES",
    "AutoReplySpec",
    "AutomationSpec",
    "BrowserDriverKind",
    "BrowserEngine",
    "BrowserSpec",
    "CaptchaSpec",
    "DeviceInfo",
    "DeviceSpec",
    "DwellSpec",
    "IntervalSpec",
    "LimitsSpec",
    "OutputSpec",
    "PlannedDevice",
    "PlannedProxy",
    "PlannedVisit",
    "ProxyInfo",
    "ProxySpec",
    "ScanCountSpec",
    "ScanMode",
    "SimulateClickSpec",
    "TargetSpec",
    "TaskEvent",
    "TaskEventType",
    "TaskPhase",
    "TaskPlan",
    "TaskSpec",
    "TaskState",
    "TaskSummary",
    "VisitResult",
    "VisitSpec",
    "VisitStatus",
    "canonical_spec_json",
    "spec_digest",
    "validate_http_url",
    "validate_proxy_endpoint",
]
