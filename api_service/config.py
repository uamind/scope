"""API 服务配置：环境变量优先，路径统一复用 `libs.logtools`。

设计要点（计划书 7.2 / 10.2 节）：

- **禁止 `Path(__file__)`**：PyInstaller 打包后 `__file__` 指向 `_MEIPASS`
  临时目录，写进去的数据会随进程退出丢失；
- 运行期可写目录用 `libs.logtools.get_runtime_output_path()`（开发期为项目
  根目录，打包后为 exe/.app 外层目录），只读资源目录用 `RESOURCE_PATH`；
- 所有路径都从 `APISettings` 派生，测试可直接构造临时数据目录，不必 monkeypatch；
- 默认只绑定 `127.0.0.1:8787`；绑定非回环地址必须同时显式 `--allow-remote`。
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass, replace
from functools import lru_cache
from pathlib import Path
from typing import Final

from config.configs import (
    DETAILED_FILE_FORMAT,
    LOG_DIR_NAME,
    LOG_RETENTION,
    LOG_ROTATION,
)
from libs.logtools import RESOURCE_PATH, RUNNING_PATH, is_task_child_process

#: API 版本号：出现在路径前缀、`/version` 与响应头 `X-Kunkun-Api-Version`
API_VERSION: Final[str] = "1"
#: 对外路径前缀；`/healthz` 是唯一的例外（计划书 5.1 节）
API_PREFIX: Final[str] = "/api/v1"
#: 响应头：API 版本与请求追踪 ID（计划书 5.5 / 5.1 节）
API_VERSION_HEADER: Final[str] = "X-Kunkun-Api-Version"
REQUEST_ID_HEADER: Final[str] = "X-Request-Id"
#: 服务默认监听参数（计划书 12 节确认项 1：127.0.0.1:8787）
DEFAULT_HOST: Final[str] = "127.0.0.1"
DEFAULT_PORT: Final[int] = 8787
#: 数据目录与文件（相对运行期可写目录）；runs/ 供产物路径校验使用（7.4 节）
DEFAULT_DATA_DIR_NAME: Final[str] = "api_data"
DB_FILE_NAME: Final[str] = "kunkun.db"
RUNS_DIR_NAME: Final[str] = "runs"
TOKEN_FILE_NAME: Final[str] = "api_token.txt"
API_LOG_DIR_NAME: Final[str] = "api"
#: 并发与配额默认值（计划书 7.6 节）
DEFAULT_MAX_CONCURRENCY: Final[int] = 2
DEFAULT_TOKEN_CONCURRENCY: Final[int] = 1
DEFAULT_QUEUE_SIZE: Final[int] = 100
DEFAULT_RATE_LIMIT_PER_MINUTE: Final[int] = 60
RATE_LIMIT_WINDOW_SECONDS: Final[float] = 60.0
#: 请求体上限 1MB（7.2 节）
DEFAULT_MAX_REQUEST_BYTES: Final[int] = 1024 * 1024
#: 设备实例默认配额与回收参数（2026-11-26 实例需求 §4.1 / §8 NFR-2）
DEFAULT_MAX_INSTANCES: Final[int] = 2
DEFAULT_INSTANCE_TOKEN_LIMIT: Final[int] = 1
DEFAULT_INSTANCE_TTL_SECONDS: Final[int] = 900
DEFAULT_INSTANCE_IDLE_SECONDS: Final[int] = 300
DEFAULT_INSTANCE_MAX_CONNECTIONS: Final[int] = 4
DEFAULT_INSTANCE_TICKET_TTL_SECONDS: Final[int] = 600
DEFAULT_INSTANCE_LEASE_SECONDS: Final[int] = 60
#: CDP 连接空闲断开阈值（需求文档 §4.2 FR-2.8，默认 120s；relay 读取该字段）
DEFAULT_INSTANCE_CDP_IDLE_SECONDS: Final[int] = 120
#: 多标签开关（需求文档 §4.2 FR-2.7 / FR-2.11，P1 默认关闭：P0 只允许主标签）
DEFAULT_INSTANCE_ALLOW_MULTI_TAB: Final[bool] = False
#: CDP admin 白名单（附录 A.3；逗号分隔的 Domain.method，默认空 = 全部默认拦截）
DEFAULT_INSTANCE_CDP_ADMIN_ALLOW: Final[str] = ""
#: 实例资料目录名（相对 data_dir）：ephemeral 落在 <instances>/<instance_id>/profile/
INSTANCES_DIR_NAME: Final[str] = "instances"
INSTANCE_PROFILES_DIR_NAME: Final[str] = "profiles"
#: 实例 TTL / 空闲 / 连接 / 票据 / 租约的合法区间（越界由 validate_bind 拒绝）
MIN_INSTANCE_TTL_SECONDS: Final[int] = 30
MAX_INSTANCE_TTL_SECONDS: Final[int] = 7200
MAX_INSTANCE_CONNECTIONS: Final[int] = 32
MAX_INSTANCE_TICKET_TTL_SECONDS: Final[int] = 3600
MAX_INSTANCE_LEASE_SECONDS: Final[int] = 600

#: 回环地址白名单；不在其中的 host 视为对外暴露
_LOOPBACK_HOSTS: Final[frozenset[str]] = frozenset({"127.0.0.1", "localhost", "::1", "[::1]"})


@dataclass(frozen=True, slots=True)
class APISettings:
    """API 服务运行配置（不可变；用 `dataclasses.replace` 派生新配置）。

    默认值即计划书确认项的默认方案；环境变量与命令行参数在
    `load_settings` / `api_service.run` 中覆盖。
    """

    # 监听参数：默认只允许本机访问
    host: str = DEFAULT_HOST
    port: int = DEFAULT_PORT
    # 路径：全部从运行期可写目录派生，禁止 Path(__file__)
    runtime_dir: Path = RUNNING_PATH
    data_dir: Path = RUNNING_PATH / DEFAULT_DATA_DIR_NAME
    resource_dir: Path = RESOURCE_PATH
    # 并发与配额
    max_concurrency: int = DEFAULT_MAX_CONCURRENCY
    token_concurrency: int = DEFAULT_TOKEN_CONCURRENCY
    queue_size: int = DEFAULT_QUEUE_SIZE
    rate_limit_per_minute: int = DEFAULT_RATE_LIMIT_PER_MINUTE
    rate_limit_window_seconds: float = RATE_LIMIT_WINDOW_SECONDS
    max_request_bytes: int = DEFAULT_MAX_REQUEST_BYTES
    # 设备实例（2026-11-26 实例需求 §4.1 / §8 NFR-2）：与任务并发池分开计数
    max_instances: int = DEFAULT_MAX_INSTANCES
    instance_token_limit: int = DEFAULT_INSTANCE_TOKEN_LIMIT
    instance_ttl_seconds: int = DEFAULT_INSTANCE_TTL_SECONDS
    instance_idle_seconds: int = DEFAULT_INSTANCE_IDLE_SECONDS
    instance_max_connections: int = DEFAULT_INSTANCE_MAX_CONNECTIONS
    instance_ticket_ttl_seconds: int = DEFAULT_INSTANCE_TICKET_TTL_SECONDS
    instance_lease_seconds: int = DEFAULT_INSTANCE_LEASE_SECONDS
    instance_cdp_idle_seconds: int = DEFAULT_INSTANCE_CDP_IDLE_SECONDS
    instance_allow_shared_device: bool = False
    #: P1：是否允许 CDP 客户端新建标签（默认关闭，P0 只允许主标签）。
    #: 开启后 relay 会先给新标签下发 Emulation/init script 再放行 Target.createTarget。
    instance_allow_multi_tab: bool = DEFAULT_INSTANCE_ALLOW_MULTI_TAB
    #: P1：admin 白名单（附录 A.3，逗号分隔的 Domain.method）。
    #: 命中者按「可配置放行」处理（Page.addScriptToEvaluateOnNewDocument、Fetch.enable、
    #: Target.createTarget 等）；也可用环境变量 KUNKUN_INSTANCE_CDP_ADMIN_ALLOW 设置。
    instance_cdp_admin_allow: str = DEFAULT_INSTANCE_CDP_ADMIN_ALLOW
    # 安全开关
    allow_remote: bool = False
    allow_private_targets: bool = False
    cors_origins: tuple[str, ...] = ()
    # 调试开关：开启后 /healthz 会附带更详细的检查信息（不含路径）
    debug: bool = False

    @property
    def db_path(self) -> Path:
        """SQLite 数据库文件路径。"""
        return Path(self.data_dir) / DB_FILE_NAME

    @property
    def runs_dir(self) -> Path:
        """任务运行目录根：`<data_dir>/runs/<task_id>`（7.4 节路径校验基准）。"""
        return Path(self.data_dir) / RUNS_DIR_NAME

    @property
    def token_file(self) -> Path:
        """首次启动引导 token 的落盘位置（权限 600）。"""
        return Path(self.data_dir) / TOKEN_FILE_NAME

    @property
    def instances_dir(self) -> Path:
        """实例资料目录根：`<data_dir>/instances`（需求文档 §6 资料目录）。"""
        return Path(self.data_dir) / INSTANCES_DIR_NAME

    @property
    def instance_profiles_dir(self) -> Path:
        """persist 资料目录根：`<data_dir>/instances/profiles/<device_key>/`。"""
        return self.instances_dir / INSTANCE_PROFILES_DIR_NAME

    @property
    def log_dir(self) -> Path:
        """API 服务日志目录：`<运行期可写目录>/logs/api`（7.5 节）。"""
        return Path(self.runtime_dir) / LOG_DIR_NAME / API_LOG_DIR_NAME

    @property
    def openapi_url(self) -> str:
        """OpenAPI 3.1 文档路径（计划书 5.2 / 5.4 节）。"""
        return f"{API_PREFIX}/openapi.json"

    def with_overrides(self, **changes: object) -> APISettings:
        """返回覆盖指定字段后的新配置（校验由调用方负责）。"""
        return replace(self, **changes)  # type: ignore[arg-type]


def is_loopback_host(host: str) -> bool:
    """判断监听地址是否为回环地址（决定是否需要 `--allow-remote` 双开关）。"""
    normalized = (host or "").strip().lower()
    if normalized in _LOOPBACK_HOSTS:
        return True
    return normalized.startswith("127.")


def validate_bind(settings: APISettings) -> None:
    """校验监听组合：非回环地址必须显式允许远程访问（计划书 7.2 节）。

    抛出：
        ValueError：绑定 0.0.0.0 / 局域网 IP 但未开启 `allow_remote`。
    """
    if not is_loopback_host(settings.host) and not settings.allow_remote:
        raise ValueError(
            f"监听非回环地址 {settings.host} 必须同时显式指定 --allow-remote"
            "（或 KUNKUN_API_ALLOW_REMOTE=1），并自行承担暴露风险（计划书 7.2 节）"
        )
    if not 1 <= int(settings.port) <= 65535:
        raise ValueError(f"端口必须在 1-65535 之间，当前为 {settings.port}")
    if settings.max_concurrency < 1:
        raise ValueError("KUNKUN_API_MAX_CONCURRENCY 必须 >= 1")
    if settings.token_concurrency < 1:
        raise ValueError("KUNKUN_API_TOKEN_CONCURRENCY 必须 >= 1")
    if settings.queue_size < 1:
        raise ValueError("KUNKUN_API_QUEUE_SIZE 必须 >= 1")
    if settings.rate_limit_per_minute < 0:
        raise ValueError("KUNKUN_API_RATE_LIMIT 必须 >= 0（0 表示关闭限流）")
    if settings.max_instances < 1:
        raise ValueError("KUNKUN_API_MAX_INSTANCES 必须 >= 1")
    if settings.instance_token_limit < 1:
        raise ValueError("KUNKUN_API_INSTANCE_TOKEN_LIMIT 必须 >= 1")
    if not MIN_INSTANCE_TTL_SECONDS <= settings.instance_ttl_seconds <= MAX_INSTANCE_TTL_SECONDS:
        raise ValueError(
            f"KUNKUN_API_INSTANCE_TTL 必须在 "
            f"[{MIN_INSTANCE_TTL_SECONDS}, {MAX_INSTANCE_TTL_SECONDS}] 秒之间，"
            f"当前为 {settings.instance_ttl_seconds}"
        )
    if not 0 <= settings.instance_idle_seconds <= MAX_INSTANCE_TTL_SECONDS:
        raise ValueError(
            "KUNKUN_API_INSTANCE_IDLE_TIMEOUT 必须在 "
            f"[0, {MAX_INSTANCE_TTL_SECONDS}] 秒之间（0 表示关闭空闲回收）"
        )
    if not 1 <= settings.instance_max_connections <= MAX_INSTANCE_CONNECTIONS:
        raise ValueError(
            "KUNKUN_API_INSTANCE_MAX_CONNECTIONS 必须在 "
            f"[1, {MAX_INSTANCE_CONNECTIONS}] 之间"
        )
    if not 30 <= settings.instance_ticket_ttl_seconds <= MAX_INSTANCE_TICKET_TTL_SECONDS:
        raise ValueError(
            "KUNKUN_API_INSTANCE_TICKET_TTL 必须在 "
            f"[30, {MAX_INSTANCE_TICKET_TTL_SECONDS}] 秒之间"
        )
    if not 10 <= settings.instance_lease_seconds <= MAX_INSTANCE_LEASE_SECONDS:
        raise ValueError(
            "KUNKUN_API_INSTANCE_LEASE_TTL 必须在 "
            f"[10, {MAX_INSTANCE_LEASE_SECONDS}] 秒之间"
        )
    if not 30 <= settings.instance_cdp_idle_seconds <= 3600:
        raise ValueError(
            "KUNKUN_API_INSTANCE_CDP_IDLE 必须在 [30, 3600] 秒之间"
            "（CDP 连接空闲断开阈值，§4.2 FR-2.8）"
        )
    validate_cdp_admin_allow(settings.instance_cdp_admin_allow)


def ensure_directories(settings: APISettings) -> None:
    """创建数据目录、任务运行目录、实例资料目录与日志目录（幂等）。"""
    for directory in (
        settings.data_dir,
        settings.runs_dir,
        settings.instances_dir,
        settings.instance_profiles_dir,
        settings.log_dir,
    ):
        Path(directory).mkdir(parents=True, exist_ok=True)


#: CDP 方法名（Domain.method）；admin 白名单逐项校验，避免写错后静默不生效
CDP_METHOD_PATTERN: Final[str] = r"^[A-Za-z][A-Za-z0-9]*\.[A-Za-z][A-Za-z0-9]*$"


def parse_cdp_admin_allow(raw: str | None) -> tuple[str, ...]:
    """把逗号分隔的 CDP 方法白名单解析成元组（去空、去重、保序）。"""
    if not raw:
        return ()
    seen: dict[str, None] = {}
    for item in str(raw).split(","):
        name = item.strip()
        if name:
            seen.setdefault(name, None)
    return tuple(seen)


def validate_cdp_admin_allow(raw: str | None) -> tuple[str, ...]:
    """校验 admin 白名单格式（Domain.method）；非法项抛 ValueError。

    写错的白名单最危险：用户以为放行了、实际仍被拦截，或者反之。这里在启动时就
    拒绝，配合 relay 的拒绝文案（-32601 里带合法示例）一起定位问题。
    """
    import re

    pattern = re.compile(CDP_METHOD_PATTERN)
    entries = parse_cdp_admin_allow(raw)
    for name in entries:
        if not pattern.match(name):
            raise ValueError(
                "KUNKUN_INSTANCE_CDP_ADMIN_ALLOW 里的项必须是 Domain.method 形式"
                f"（例如 Page.addScriptToEvaluateOnNewDocument），当前为 {name!r}"
            )
    return entries


def _env_str(env: Mapping[str, str], name: str, default: str) -> str:
    value = env.get(name)
    if value is None:
        return default
    value = value.strip()
    return value or default


def _env_int(
    env: Mapping[str, str],
    name: str,
    default: int,
    *,
    minimum: int | None = None,
) -> int:
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = int(raw.strip())
    except ValueError as exc:
        raise ValueError(f"环境变量 {name} 必须是整数，当前为 {raw!r}") from exc
    if minimum is not None and value < minimum:
        raise ValueError(f"环境变量 {name} 必须 >= {minimum}，当前为 {value}")
    return value


def _env_float(env: Mapping[str, str], name: str, default: float) -> float:
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default
    try:
        return float(raw.strip())
    except ValueError as exc:
        raise ValueError(f"环境变量 {name} 必须是数字，当前为 {raw!r}") from exc


def _env_bool(env: Mapping[str, str], name: str, default: bool = False) -> bool:
    raw = env.get(name)
    if raw is None or not raw.strip():
        return default
    return raw.strip().lower() in {"1", "true", "yes", "y", "on"}


def _env_list(env: Mapping[str, str], name: str) -> tuple[str, ...]:
    raw = env.get(name)
    if raw is None:
        return ()
    return tuple(item.strip() for item in raw.split(",") if item.strip())


def load_settings(
    env: Mapping[str, str] | None = None, *, base: APISettings | None = None
) -> APISettings:
    """从环境变量构造配置；未设置的项沿用 `base`（默认全默认值）。

    环境变量清单（计划书 7.6 / 12 节）：
    `KUNKUN_API_HOST`、`KUNKUN_API_PORT`、`KUNKUN_API_DATA_DIR`、
    `KUNKUN_API_MAX_CONCURRENCY`、`KUNKUN_API_RATE_LIMIT`、
    `KUNKUN_API_TOKEN_CONCURRENCY`、`KUNKUN_API_QUEUE_SIZE`、
    `KUNKUN_API_ALLOW_REMOTE`、`KUNKUN_API_ALLOW_PRIVATE_TARGETS`、
    `KUNKUN_API_CORS_ORIGINS`、`KUNKUN_API_MAX_REQUEST_BYTES`、`KUNKUN_API_DEBUG`；
    设备实例另有 `KUNKUN_API_MAX_INSTANCES`、`KUNKUN_API_INSTANCE_TOKEN_LIMIT`、
    `KUNKUN_API_INSTANCE_TTL`、`KUNKUN_API_INSTANCE_IDLE_TIMEOUT`、
    `KUNKUN_API_INSTANCE_MAX_CONNECTIONS`、`KUNKUN_API_INSTANCE_TICKET_TTL`、
    `KUNKUN_API_INSTANCE_LEASE_TTL`、`KUNKUN_API_INSTANCE_CDP_IDLE`、
    `KUNKUN_API_INSTANCE_ALLOW_SHARED_DEVICE`；P1 另有
    `KUNKUN_INSTANCE_ALLOW_MULTI_TAB`（多标签，默认 0）与
    `KUNKUN_INSTANCE_CDP_ADMIN_ALLOW`（附录 A.3 admin 白名单，Domain.method 逗号分隔）。
    """
    env_map: Mapping[str, str] = os.environ if env is None else env
    default = base or APISettings()
    data_dir_raw = _env_str(env_map, "KUNKUN_API_DATA_DIR", str(default.data_dir))
    return APISettings(
        host=_env_str(env_map, "KUNKUN_API_HOST", default.host),
        port=_env_int(env_map, "KUNKUN_API_PORT", default.port),
        runtime_dir=default.runtime_dir,
        data_dir=Path(data_dir_raw).expanduser(),
        resource_dir=default.resource_dir,
        max_concurrency=_env_int(
            env_map, "KUNKUN_API_MAX_CONCURRENCY", default.max_concurrency, minimum=1
        ),
        token_concurrency=_env_int(
            env_map, "KUNKUN_API_TOKEN_CONCURRENCY", default.token_concurrency, minimum=1
        ),
        queue_size=_env_int(
            env_map, "KUNKUN_API_QUEUE_SIZE", default.queue_size, minimum=1
        ),
        rate_limit_per_minute=_env_int(
            env_map, "KUNKUN_API_RATE_LIMIT", default.rate_limit_per_minute, minimum=0
        ),
        rate_limit_window_seconds=_env_float(
            env_map, "KUNKUN_API_RATE_LIMIT_WINDOW", default.rate_limit_window_seconds
        ),
        max_request_bytes=_env_int(
            env_map,
            "KUNKUN_API_MAX_REQUEST_BYTES",
            default.max_request_bytes,
            minimum=1024,
        ),
        allow_remote=_env_bool(env_map, "KUNKUN_API_ALLOW_REMOTE", default.allow_remote),
        allow_private_targets=_env_bool(
            env_map, "KUNKUN_API_ALLOW_PRIVATE_TARGETS", default.allow_private_targets
        ),
        cors_origins=_env_list(env_map, "KUNKUN_API_CORS_ORIGINS") or default.cors_origins,
        debug=_env_bool(env_map, "KUNKUN_API_DEBUG", default.debug),
        max_instances=_env_int(
            env_map, "KUNKUN_API_MAX_INSTANCES", default.max_instances, minimum=1
        ),
        instance_token_limit=_env_int(
            env_map,
            "KUNKUN_API_INSTANCE_TOKEN_LIMIT",
            default.instance_token_limit,
            minimum=1,
        ),
        instance_ttl_seconds=_env_int(
            env_map,
            "KUNKUN_API_INSTANCE_TTL",
            default.instance_ttl_seconds,
            minimum=MIN_INSTANCE_TTL_SECONDS,
        ),
        instance_idle_seconds=_env_int(
            env_map,
            "KUNKUN_API_INSTANCE_IDLE_TIMEOUT",
            default.instance_idle_seconds,
            minimum=0,
        ),
        instance_max_connections=_env_int(
            env_map,
            "KUNKUN_API_INSTANCE_MAX_CONNECTIONS",
            default.instance_max_connections,
            minimum=1,
        ),
        instance_ticket_ttl_seconds=_env_int(
            env_map,
            "KUNKUN_API_INSTANCE_TICKET_TTL",
            default.instance_ticket_ttl_seconds,
            minimum=30,
        ),
        instance_lease_seconds=_env_int(
            env_map,
            "KUNKUN_API_INSTANCE_LEASE_TTL",
            default.instance_lease_seconds,
            minimum=10,
        ),
        instance_cdp_idle_seconds=_env_int(
            env_map,
            "KUNKUN_API_INSTANCE_CDP_IDLE",
            default.instance_cdp_idle_seconds,
            minimum=30,
        ),
        instance_allow_shared_device=_env_bool(
            env_map,
            "KUNKUN_API_INSTANCE_ALLOW_SHARED_DEVICE",
            default.instance_allow_shared_device,
        ),
        instance_allow_multi_tab=_env_bool(
            env_map,
            "KUNKUN_INSTANCE_ALLOW_MULTI_TAB",
            _env_bool(
                env_map,
                "KUNKUN_API_INSTANCE_ALLOW_MULTI_TAB",
                default.instance_allow_multi_tab,
            ),
        ),
        instance_cdp_admin_allow=_env_str(
            env_map,
            "KUNKUN_INSTANCE_CDP_ADMIN_ALLOW",
            _env_str(
                env_map,
                "KUNKUN_API_INSTANCE_CDP_ADMIN_ALLOW",
                default.instance_cdp_admin_allow,
            ),
        ),
    )


@lru_cache(maxsize=1)
def get_settings() -> APISettings:
    """返回进程级配置（缓存；测试可用 `reset_settings_cache` 清理）。"""
    return load_settings()


def reset_settings_cache() -> None:
    """清空 `get_settings` 缓存（测试与热重载使用）。"""
    get_settings.cache_clear()


#: API 文件日志的 loguru handler id；None 表示尚未安装
_LOG_SINK_ID: int | None = None


def configure_logging(settings: APISettings) -> int | None:
    """安装 API 服务文件日志 `logs/api/YYYY-MM-DD.log`（loguru，保留 30 天，幂等）。

    只应由服务进程入口（`api_service.run`）调用：测试进程重复调用会叠加 sink。

    T16：只有**服务主进程**才使用 `enqueue=True`；任务子进程（supervisor spawn 时
    设置 `KUNKUN_TASK_CHILD=1`）强制 `enqueue=False`，避免每个子进程都创建
    multiprocessing.Queue/POSIX 信号量，在 macOS 上反复 spawn 累积到 ENOSPC。
    """
    global _LOG_SINK_ID
    if _LOG_SINK_ID is not None:
        return _LOG_SINK_ID
    from loguru import logger

    Path(settings.log_dir).mkdir(parents=True, exist_ok=True)
    _LOG_SINK_ID = logger.add(
        Path(settings.log_dir) / "{time:YYYY-MM-DD}.log",
        level="INFO",
        encoding="utf-8",
        format=DETAILED_FILE_FORMAT,
        rotation=LOG_ROTATION,
        retention=LOG_RETENTION,
        compression="zip",
        enqueue=not is_task_child_process(),
    )
    return _LOG_SINK_ID


def setup_api_logging(settings: APISettings) -> int | None:
    """向后兼容别名（T5 起的命名）：内部委托 `configure_logging`。"""
    return configure_logging(settings)
