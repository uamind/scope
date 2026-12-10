"""实例启动器：把一个设备记录变成一台独立 Chromium（复用 open_session + LaunchOptions）。

设计口径（需求文档 2026-11-26 §4.1 FR-1.8/1.9/1.10/1.11、§2.3 关键约束）：

- **设备记录同一口径**：设备来自 libs.device_config（resolve_device_config_file /
  load_device_pool / select_devices_for_mode），与任务链路完全同源；实例只读设备库，
  绝不写回 `specs/`；
- **启动参数同一口径**：一律走 libs.browser_driver.open_session + LaunchOptions，
  与 libs.kunkun_engine.session.run_session 保持同样的字段（device_record / proxy /
  headless / user_data_dir / timeout_ms），默认 Chromium 启动参数保持原样
  （不追加 --remote-allow-origins 等调试参数）；
- **P1 加法**：LaunchedSession.direct_endpoint / direct_available 暴露 Chrome 的
  回环调试端点（direct 调试模式，manager 的 cdp 块按同口径取用）；
  init_scripts / bootstrap 保存新标签要重放的 init script 与 Emulation 参数
  （relay 多标签 bootstrap 用，FR-2.11）；
- **指纹下发同一口径**：new_context 之后调用 Ruln.wechatRulnAsync（与任务链路同一
  注入点、同一 fingerprint_seed 拼接规则），再开页面；
- **隔离**：每个实例独立 user_data_dir（ephemeral 临时目录 / persist 设备键目录），
  关闭时 ephemeral 目录整块删除，persist 保留登录态。

本模块不 import PySide6 / libs.KunScan，也不在模块顶层 import nodriver / playwright
（后端只在 open_session 内部延迟导入），因此可在无头 API 进程里安全 import。
"""

from __future__ import annotations

import asyncio
import hashlib
import os
import random
import re
import shutil
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Final
from urllib.parse import urlsplit

from loguru import logger

from api_service.config import APISettings
from api_service.errors import ApiError
from libs import Ruln
from libs.browser_driver import LaunchOptions, open_session
from libs.browser_driver.contract import CdpEndpoint
from libs.device_config import (
    DEVICE_GROUPS,
    DEVICE_MODES,
    load_device_config,
    load_device_pool,
    resolve_device_config_file,
    select_devices_for_mode,
)
from libs.kunkun_engine.errors import ErrCode, FieldError
from libs.kunkun_engine.proxy import query_outbound_ip
from libs.kunkun_engine.spec import validate_proxy_endpoint
from libs.logtools import BASE_PATH

__all__ = [
    "DEVICE_ID_PATTERN",
    "INSTANCE_DRIVER",
    "INSTANCE_ENGINE",
    "DeviceSelection",
    "InstanceLauncher",
    "LaunchPlan",
    "LaunchedSession",
    "browser_ws_url_of",
    "device_bootstrap",
    "direct_endpoint_of",
    "normalize_mode",
    "pid_alive",
    "process_pid_of",
]

#: 实例固定内核与驱动（需求文档 §2.3 约束 4：CDP 只在 Chromium 可用）
INSTANCE_ENGINE: Final[str] = "chromium"
INSTANCE_DRIVER: Final[str] = "nodriver"
#: 关闭时等待 Chrome 进程真正退出的上限与轮询间隔（AC-9 / 资料目录清理实测）
PROCESS_EXIT_TIMEOUT_SECONDS: Final[float] = 3.0
PROCESS_EXIT_POLL_SECONDS: Final[float] = 0.1
#: driver.close() 的上限（浏览器已崩溃时不能把关闭流程挂住）
DRIVER_CLOSE_TIMEOUT_SECONDS: Final[float] = 10.0
#: ephemeral 资料目录删除的重试次数与间隔（Chrome 退出时仍在回写）
PROFILE_DELETE_ATTEMPTS: Final[int] = 3
PROFILE_DELETE_RETRY_SECONDS: Final[float] = 0.2

#: 设备 id 形状：dev_<mode>_<group>_<序号|fp摘要>（与 resources 路由同一合成规则）
DEVICE_ID_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"^dev_(?P<mode>[a-z]+)_(?P<group>android|iphone)_(?P<rest>[A-Za-z0-9]+)$"
)
#: 让 `navigator.webdriver === false` 的补充脚本（需求文档 §4.1 FR-1.3）。
#: Ruln 层把该属性删成 undefined（falsy 但 `!== false`），而真实未受控 Chrome 报告
#: 的正是 false；实例在 Ruln 之后追加这一段，让实例的取值与真实设备一致，
#: 同时不改动任务链路的注入顺序（任务链路仍然只用 Ruln 那一层）。
WEBDRIVER_FALSE_JS: Final[str] = """
(() => {
  try {
    Object.defineProperty(Navigator.prototype, 'webdriver', {
      get: () => false,
      set: () => {},
      configurable: true,
      enumerable: true
    });
  } catch (error) {
    /* best-effort：失败不影响实例启动 */
  }
})()
""".strip()

#: UA 里的网络类型片段（选择设备时会被改写，不算设备身份的一部分）
_NET_TYPE_PATTERN: Final[re.Pattern[str]] = re.compile(r"NetType/[A-Za-z0-9]+")
_SOUL_NET_PATTERN: Final[re.Pattern[str]] = re.compile(
    r"(SoulBegin-iOS-[0-9.]+-)[A-Za-z0-9]+(-SoulEnd)"
)


def normalize_mode(mode: str) -> str:
    """归一并校验扫码模式；非法值抛 422 invalid_spec（字段 device.mode）。"""
    text = str(mode or "").strip().lower()
    if text in DEVICE_MODES:
        return text
    raise ApiError(
        ErrCode.INVALID_SPEC,
        "device.mode 取值不合法",
        hint="可选值：" + ", ".join(DEVICE_MODES),
        retriable=False,
        fields=[
            FieldError(
                field="device.mode",
                message=f"不支持的模式 {mode!r}",
                hint=", ".join(DEVICE_MODES),
            )
        ],
    )


def _invalid_device_id(message: str, detail: str) -> ApiError:
    """422：device.id 不可解析 / 不在设备库里。"""
    return ApiError(
        ErrCode.INVALID_SPEC,
        message,
        hint="可先 GET /api/v1/devices/stats?include=ua 或 POST /api/v1/devices/preview 拿设备 id",
        retriable=False,
        fields=[FieldError(field="device.id", message=detail)],
    )


def _device_pool_error(mode: str, detail: str, exc: BaseException | None = None) -> ApiError:
    """409：设备库不可用 / 该模式设备池为空（沿用既有 device_pool_empty 错误码）。"""
    error = ApiError(
        ErrCode.DEVICE_POOL_EMPTY,
        f"{mode} 模式设备池为空，无法创建实例",
        hint=(
            "检查 KUNKUN_DEVICE_SOURCE=specs|compiled|legacy 与设备库文件；"
            "compiled/specs 里缺 width/height/renderer 的行会被剔除"
        ),
        retriable=False,
        data={"mode": mode, "detail": detail},
    )
    if exc is not None:
        raise error from exc
    raise error


def _group_of(device: Mapping[str, Any]) -> str:
    """判断设备属于 android 还是 iphone（与 device_config 分组口径一致）。"""
    user_agent = str(device.get("userAgent") or "")
    platform = str(device.get("platform") or "")
    if "iPhone" in user_agent or "iPad" in user_agent or "iPod" in user_agent:
        return "iphone"
    return "iphone" if platform in {"iPhone", "iPad"} else "android"


def _mask_net_type(user_agent: str) -> str:
    """抹平 UA 里的网络类型，用于「改写前/改写后」的设备匹配。"""
    text = _SOUL_NET_PATTERN.sub(r"\1*\2", str(user_agent or ""))
    return _NET_TYPE_PATTERN.sub("NetType/*", text)


def _device_id(mode: str, group: str, index: int) -> str:
    """合成设备 id：dev_<模式>_<分组>_<池内序号>（与 resources 路由同一规则）。"""
    return f"dev_{mode}_{group}_{index:03d}"


def _fingerprint_id(mode: str, group: str, user_agent: str) -> str:
    """无法回映射到池内序号时的兜底 id（取 UA 指纹前缀）。"""
    digest = hashlib.sha256(str(user_agent).encode("utf-8")).hexdigest()[:8]
    return f"dev_{mode}_{group}_fp{digest}"


def _device_digest(mode: str, device_id: str, record: Mapping[str, Any]) -> str:
    """设备身份摘要：模式 + 设备 id + UA（抹平网络类型）+ 视口 + 像素比 + 渲染器。

    UA 里的 `NetType/WIFI|4G|5G` 会按代理类型改写（与任务链路同一规则），不算设备身份
    的一部分，因此先抹平再摘要——否则同一台设备换个代理就变成"另一台设备"，
    persist 资料目录与 device_digest 都会漂移。
    """
    identity = "|".join(
        [
            mode,
            device_id,
            _mask_net_type(str(record.get("userAgent") or "")),
            f"{record.get('width')}x{record.get('height')}",
            str(record.get("pixelRatio")),
            str(record.get("renderer") or ""),
        ]
    )
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()


def _match_index(
    pool: Mapping[str, list[dict]], mode: str, device: Mapping[str, Any]
) -> tuple[str, int] | None:
    """把选中的设备回映射到 (分组, 池内序号)：先精确 UA，再抹平网络类型匹配。"""
    user_agent = str(device.get("userAgent") or "")
    for group in DEVICE_GROUPS:
        for index, candidate in enumerate(pool.get(group) or []):
            if str(candidate.get("userAgent") or "") == user_agent:
                return group, index
    masked = _mask_net_type(user_agent)
    for group in DEVICE_GROUPS:
        for index, candidate in enumerate(pool.get(group) or []):
            if _mask_net_type(str(candidate.get("userAgent") or "")) == masked:
                return group, index
    return None


@dataclass(frozen=True, slots=True)
class DeviceSelection:
    """选中的设备：设备库记录 + 对外设备 id + 摘要。"""

    mode: str
    device_id: str
    group: str
    record: dict[str, Any]
    digest: str
    index: int | None = None

    def summary(self) -> dict[str, Any]:
        """对外设备摘要（§5.3 device 字段；不含完整指纹注入脚本）。"""
        record = self.record
        return {
            "device_id": self.device_id,
            "mode": self.mode,
            "group": self.group,
            "model": str(record.get("model") or record.get("device") or ""),
            "platform": str(record.get("platform") or ""),
            "os_version": str(record.get("version") or ""),
            "user_agent": str(record.get("userAgent") or ""),
            "viewport": {
                "width": int(record.get("width") or 0),
                "height": int(record.get("height") or 0),
                "dpr": float(record.get("pixelRatio") or 1.0),
            },
            "renderer": str(record.get("renderer") or ""),
        }


@dataclass(frozen=True, slots=True)
class LaunchPlan:
    """一次实例启动的完整计划（dry_run 也会返回它，便于调用方预检）。"""

    instance_id: str
    device: DeviceSelection
    headless: bool = True
    proxy: str | None = None
    profile_mode: str = "ephemeral"
    profile_key: str | None = None
    profile_dir: Path = Path()
    user_data_dir: str | None = None
    locale: str = "zh-CN"
    navigation_timeout_ms: int = 120_000
    overlay_mode: str = "viewer"
    cdp_mode: str = "relay"
    fingerprint_seed: str = ""

    def summary(self) -> dict[str, Any]:
        """对外启动计划（dry_run 返回；不含绝对路径以外的敏感信息）。"""
        return {
            "engine": INSTANCE_ENGINE,
            "driver": INSTANCE_DRIVER,
            "headless": self.headless,
            "locale": self.locale,
            "navigation_timeout_ms": self.navigation_timeout_ms,
            "profile": {"mode": self.profile_mode, "key": self.profile_key},
            "proxy": {"configured": bool(self.proxy)},
            "cdp": {"mode": self.cdp_mode},
            "overlay": {"mode": self.overlay_mode},
            "device": self.device.summary(),
        }


@dataclass(slots=True)
class LaunchedSession:
    """已启动的实例运行时：驱动 + 上下文 + 主页面 + Chrome 级 ws 地址。"""

    plan: LaunchPlan
    driver: Any
    context: Any
    page: Any
    browser_ws_url: str | None = None
    pid: int | None = None
    closed: bool = False
    #: 新标签 bootstrap 用的 init script（与主标签同一批：Ruln + webdriver=false）
    init_scripts: list[str] = field(default_factory=list)
    #: 新标签 bootstrap 载荷（UA / 视口 / 触摸 / DPR），relay 多标签用（FR-2.11）
    bootstrap: dict[str, Any] = field(default_factory=dict)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    @property
    def direct_endpoint(self) -> CdpEndpoint | None:
        """direct 调试端点（浏览器级 ws + http 基址，仅回环；拿不到返回 None）。

        需求文档 §4.2 FR-2.3：direct 是调试模式，Chrome 的随机 remote-debugging-port
        本来就只监听 127.0.0.1；这里把已启动进程的真实端点暴露出来（不另起端口、
        不改启动参数），实例关闭后随进程一起失效。
        """
        return direct_endpoint_of(self.browser_ws_url)

    @property
    def direct_available(self) -> bool:
        """direct 端点是否可用（只认回环地址；非回环视为不可用）。"""
        endpoint = self.direct_endpoint
        return bool(endpoint and endpoint.websocket_url and endpoint.http_url)

    async def close(self) -> None:
        """关闭页面与浏览器，并删除 ephemeral 资料目录（幂等、best-effort）。

        顺序很关键（AC-9 验收实测）：Chrome 退出时仍在回写 Default/Preferences、
        Local State 等文件，`driver.close()` 返回 ≠ 进程已退出。因此这里先等进程真正
        消失（`pid_alive` 轮询，上限 `PROCESS_EXIT_TIMEOUT_SECONDS`），再删资料目录，
        并且删除失败要重试 + 记 warning，不能静默吞掉（否则 instances/<id>/ 残留）。
        """
        async with self.lock:
            if self.closed:
                return
            self.closed = True
            closer = getattr(self.page, "close", None)
            if closer is not None:
                try:
                    await closer()
                except Exception as exc:  # noqa: BLE001 - 页面可能已随浏览器消失
                    logger.info(
                        "实例页面关闭失败: instance_id={}: {}",
                        self.plan.instance_id,
                        type(exc).__name__,
                    )
            try:
                await asyncio.wait_for(
                    self.driver.close(), timeout=DRIVER_CLOSE_TIMEOUT_SECONDS
                )
            except Exception as exc:  # noqa: BLE001 - 超时/崩溃都要继续收尾
                logger.warning(
                    "实例浏览器关闭失败: instance_id={} {}: {}",
                    self.plan.instance_id,
                    type(exc).__name__,
                    exc,
                )
            await self._wait_process_exit()
            if self.plan.profile_mode == "ephemeral":
                self._remove_profile_dir()

    async def _wait_process_exit(self) -> None:
        """等 Chrome 进程真正退出（浏览器崩溃时 pid 早就没了，这里立刻返回）。"""
        pid = self.pid
        if not pid:
            return
        deadline = asyncio.get_running_loop().time() + PROCESS_EXIT_TIMEOUT_SECONDS
        while asyncio.get_running_loop().time() < deadline:
            if not pid_alive(pid):
                return
            await asyncio.sleep(PROCESS_EXIT_POLL_SECONDS)
        logger.warning(
            "实例浏览器进程未在 {}s 内退出，仍尝试清理资料目录: instance_id={} pid={}",
            int(PROCESS_EXIT_TIMEOUT_SECONDS),
            self.plan.instance_id,
            pid,
        )

    def _remove_profile_dir(self) -> None:
        """删除 ephemeral 资料目录（含空壳父目录）：重试 + leftover 告警。"""
        profile_dir = self.plan.profile_dir
        for attempt in range(1, PROFILE_DELETE_ATTEMPTS + 1):
            shutil.rmtree(profile_dir, ignore_errors=True)
            if not profile_dir.exists():
                break
            logger.info(
                "实例资料目录删除未完成，重试 {}/{}: instance_id={}",
                attempt,
                PROFILE_DELETE_ATTEMPTS,
                self.plan.instance_id,
            )
            time.sleep(PROFILE_DELETE_RETRY_SECONDS)
        if profile_dir.exists():
            logger.warning(
                "实例资料目录残留（Chrome 仍在回写？）: instance_id={} path={}",
                self.plan.instance_id,
                profile_dir,
            )
        # 连 <instances>/<instance_id>/ 空壳一起清掉，避免 instances/ 下留空目录
        try:
            profile_dir.parent.rmdir()
        except OSError:
            pass


def pid_alive(pid: int | None) -> bool:
    """判断进程是否还活着（需求文档 §4.1 FR-1.12 / §8 NFR-5 的崩溃检测原语）。

    用 `os.kill(pid, 0)` 只做权限探测、不真的发信号：

    - `ProcessLookupError`：进程已退出（崩溃 / 被 kill）→ False；
    - `PermissionError`：进程存在但属于别的用户（进程是活的）→ True；
    - pid 缺失/非法：返回 True（未知不等于死亡，避免误杀实例）。
    """
    try:
        resolved = int(pid) if pid is not None else 0
    except (TypeError, ValueError):
        return True
    if resolved <= 0:
        return True
    try:
        os.kill(resolved, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:  # pragma: no cover - 其它平台/权限异常按存活处理
        return True
    return True


def browser_ws_url_of(driver: Any) -> str | None:
    """从驱动对象上取 Chrome 级 CDP ws 地址（缺失时返回 None，不抛异常）。

    nodriver 后端把浏览器级 ws 挂在 `_browser.websocket_url`；需求文档 §12 计划给
    驱动契约加一个可选 `cdp_endpoint` 成员，这里两种形态都兼容，未来后端改造
    不需要改实例层。
    """
    candidates: list[Any] = [driver]
    browser = getattr(driver, "_browser", None)
    if browser is not None:
        candidates.append(browser)
    for candidate in candidates:
        for attribute in ("cdp_endpoint", "websocket_url", "ws_url"):
            value = getattr(candidate, attribute, None)
            if isinstance(value, str) and value.strip():
                return value.strip()
    return None


#: direct 调试端口只允许回环主机（需求文档 §4.2 FR-2.3 / §4.6 FR-6.1）
_DIRECT_LOOPBACK_HOSTS: Final[frozenset[str]] = frozenset(
    {"127.0.0.1", "localhost", "::1", "[::1]"}
)


def direct_endpoint_of(ws_url: str | None) -> CdpEndpoint | None:
    """从浏览器级 ws 反推 direct 调试端点（http 基址 + ws，仅回环）。

    非回环（例如以后改成 0.0.0.0 暴露）一律返回 None，避免 direct 模式把调试端口
    泄露到局域网；调用方据此回落 relay 并给出 direct_unavailable 原因。
    """
    text = str(ws_url or "").strip()
    if not text:
        return None
    try:
        parts = urlsplit(text)
    except ValueError:  # pragma: no cover - 非法 URL 兜底
        return None
    if parts.scheme not in {"ws", "wss"} or not parts.netloc:
        return None
    host = str(parts.hostname or "").strip().lower()
    if host not in _DIRECT_LOOPBACK_HOSTS and not host.startswith("127."):
        return None
    scheme = "https" if parts.scheme == "wss" else "http"
    return CdpEndpoint(websocket_url=text, http_url=scheme + "://" + parts.netloc)


def device_bootstrap(
    selection: DeviceSelection, *, init_scripts: Sequence[str] = ()
) -> dict[str, Any]:
    """新标签 bootstrap 载荷（Emulation + init script），与主标签同一设备口径。

    需求文档 §4.2 FR-2.11：新标签在客户端 attach 前必须完成 UA / 视口 / 触摸 / DPR
    与 init script 下发。这里只产出参数（不碰浏览器），relay 负责下发。
    """
    record = selection.record
    user_agent = str(record.get("userAgent") or "")
    width = int(record.get("width") or 0)
    height = int(record.get("height") or 0)
    # 与驱动层 _resolve_emulation 同一口径：只有 Android 才 mobile=True（iPhone 走
    # 桌面布局 + 触摸），screen* 与屏幕方向必须一起给，否则 Chrome 会把没有
    # viewport meta 的页面按 980px 布局撑开（新标签指纹立即露馅）。
    mobile = "Android" in user_agent
    landscape = width > height
    return {
        "user_agent": user_agent,
        "platform": str(record.get("platform") or ""),
        "accept_language": "zh-CN,zh;q=0.9",
        "viewport": {
            "width": width,
            "height": height,
            "dpr": float(record.get("pixelRatio") or 1.0),
        },
        "mobile": mobile,
        "has_touch": True,
        "max_touch_points": 5,
        "screen_orientation": {
            "type": "landscapePrimary" if landscape else "portraitPrimary",
            "angle": 90 if (mobile and landscape) else 0,
        },
        "init_scripts": [str(item) for item in init_scripts if str(item).strip()],
    }


def process_pid_of(driver: Any) -> int | None:
    """从驱动对象上尽量取 Chrome 主进程 pid（取不到返回 None，持久化列可为空）。"""
    candidates: list[Any] = [driver]
    browser = getattr(driver, "_browser", None)
    if browser is not None:
        candidates.extend([browser, getattr(browser, "_process", None)])
    for candidate in candidates:
        if candidate is None:
            continue
        for attribute in ("pid", "process_pid", "_process_pid"):
            value = getattr(candidate, attribute, None)
            if isinstance(value, int) and value > 0:
                return value
    return None


class InstanceLauncher:
    """实例启动器：设备解析 -> 启动计划 -> 真启动（测试可注入假 open_session）。"""

    def __init__(
        self,
        settings: APISettings,
        *,
        open_session_fn: Callable[..., Any] | None = None,
        proxy_probe: Callable[[str], Any] | None = None,
        ruln_apply: Callable[..., Any] | None = None,
    ) -> None:
        self.settings = settings
        self._open_session = open_session_fn or open_session
        self._proxy_probe = proxy_probe or query_outbound_ip
        self._ruln_apply = ruln_apply or Ruln.wechatRulnAsync

    # ---------------------------------------------------------------- 设备解析
    def device_config_file(self) -> Path:
        """设备库文件路径（运行目录优先，回退内置 js/；只读）。"""
        return resolve_device_config_file(
            self.settings.runtime_dir, self.settings.resource_dir
        )

    def load_pool(self, mode: str) -> dict[str, list[dict]]:
        """读取某模式的设备池（android / iphone 两组）；失败转 409。"""
        mode = normalize_mode(mode)
        config_file = self.device_config_file()
        try:
            load_device_config(config_file)
        except Exception as exc:  # noqa: BLE001
            logger.warning("实例创建读取设备库失败: {}（{}）", type(exc).__name__, exc)
            _device_pool_error(
                mode, f"设备库不可用（{type(exc).__name__}）", exc
            )
        return load_device_pool(mode, config_file)

    def resolve_device(
        self,
        mode: str,
        device_id: str | None = None,
        *,
        android_ratio: float = 0.5,
        seed: int | None = None,
    ) -> DeviceSelection:
        """解析实例绑定的设备：显式 device.id 优先，否则按模式池随机取样。

        参数：
            mode：扫码模式（wechat / browser / qq / soul）。
            device_id：`dev_<模式>_<分组>_<序号>` 或 `dev_<模式>_<分组>_fp<摘要>`；
                None 表示从该模式池随机取样（复用 select_devices_for_mode，与任务同一口径）。
            android_ratio：随机取样时 Android 的占比（0-1）。
            seed：可选随机种子；给了就临时 seed 全局 random 并在返回前还原，
                同一种子可复现同一台设备（§4.1 FR-1.8）。

        抛出：
            ApiError：422 invalid_spec（模式/设备 id 非法）、
                409 device_pool_empty（设备库不可用或该模式为空）。
        """
        mode = normalize_mode(mode)
        pool = self.load_pool(mode)
        total = sum(len(pool.get(group) or []) for group in DEVICE_GROUPS)
        if total <= 0:
            _device_pool_error(mode, "该模式设备池为空（0 台）")

        if device_id:
            return self._device_by_id(mode, device_id, pool)

        config_file = str(self.device_config_file())
        if seed is None:
            # 不指定种子：按任务链路同一口径消耗全局 random（每次取样都可能不同）
            devices, _android_count = select_devices_for_mode(
                mode, 1, float(android_ratio), config_file
            )
        else:
            # 指定种子：临时 seed 全局 random 并在返回前还原，同种子可复现同一台设备，
            # 且不消耗真实任务的随机序列（与 /devices/preview 的做法一致）
            state = random.getstate()
            try:
                random.seed(int(seed))
                devices, _android_count = select_devices_for_mode(
                    mode, 1, float(android_ratio), config_file
                )
            finally:
                random.setstate(state)
        if not devices:
            _device_pool_error(mode, "随机取样未返回设备")
        record = dict(devices[0])
        matched = _match_index(pool, mode, record)
        if matched is None:
            group = _group_of(record)
            resolved_id = _fingerprint_id(mode, group, str(record.get("userAgent") or ""))
            index: int | None = None
        else:
            group, index = matched
            resolved_id = _device_id(mode, group, index)
        return DeviceSelection(
            mode=mode,
            device_id=resolved_id,
            group=group,
            record=record,
            digest=_device_digest(mode, resolved_id, record),
            index=index,
        )

    def _device_by_id(
        self, mode: str, device_id: str, pool: Mapping[str, list[dict]]
    ) -> DeviceSelection:
        """按设备 id 在池内定位设备（支持序号形态与 UA 指纹摘要形态）。"""
        text = str(device_id).strip()
        match = DEVICE_ID_PATTERN.match(text)
        if match is None or match.group("mode") != mode:
            raise _invalid_device_id(
                "device.id 格式不合法",
                f"{text!r} 不是 dev_{mode}_<android|iphone>_<序号> 形态",
            )
        group = match.group("group")
        rest = match.group("rest")
        candidates = list(pool.get(group) or [])
        if rest.isdigit():
            index = int(rest)
            if 0 <= index < len(candidates):
                record = dict(candidates[index])
                return DeviceSelection(
                    mode=mode,
                    device_id=text,
                    group=group,
                    record=record,
                    digest=_device_digest(mode, text, record),
                    index=index,
                )
            raise _invalid_device_id(
                "device.id 不在设备池范围内",
                f"{mode}/{group} 池内只有 {len(candidates)} 台，序号 {index} 越界",
            )
        if rest.startswith("fp"):
            wanted = rest[2:]
            for index, candidate in enumerate(candidates):
                user_agent = str(candidate.get("userAgent") or "")
                digest = hashlib.sha256(user_agent.encode("utf-8")).hexdigest()[:8]
                if digest == wanted:
                    record = dict(candidate)
                    return DeviceSelection(
                        mode=mode,
                        device_id=_device_id(mode, group, index),
                        group=group,
                        record=record,
                        digest=_device_digest(mode, text, record),
                        index=index,
                    )
            raise _invalid_device_id(
                "device.id 在设备池里找不到对应 UA",
                f"没有 UA 指纹摘要为 {wanted} 的设备",
            )
        raise _invalid_device_id(
            "device.id 格式不合法", f"{text!r} 的后缀既不是池内序号也不是 fp<摘要>"
        )

    # ---------------------------------------------------------------- 启动计划
    def build_plan(
        self,
        instance_id: str,
        device: DeviceSelection,
        *,
        headless: bool = True,
        proxy: str | None = None,
        profile_mode: str = "ephemeral",
        locale: str = "zh-CN",
        navigation_timeout_ms: int = 120_000,
        overlay_mode: str = "viewer",
        cdp_mode: str = "relay",
        create_profile: bool = True,
    ) -> LaunchPlan:
        """构造启动计划：资料目录、user_data_dir、指纹 seed 与对外摘要都在这里定。

        `create_profile=False`（dry_run）只计算路径，不在磁盘上建目录。
        """
        resolved_proxy = self.validate_proxy(proxy)
        if profile_mode == "persist":
            key = f"{device.mode}-{device.device_id}-{device.digest[:8]}"
            profile_dir = self.settings.instance_profiles_dir / key
        else:
            key = None
            profile_dir = self.settings.instances_dir / instance_id / "profile"
        if create_profile:
            profile_dir.mkdir(parents=True, exist_ok=True)
        record = device.record
        fingerprint_seed = (
            f"{record.get('userAgent', '')}|"
            f"{record.get('width')}x{record.get('height')}|"
            f"{record.get('pixelRatio')}|"
            f"{record.get('renderer', '')}|{resolved_proxy or 'no-proxy'}"
        )
        return LaunchPlan(
            instance_id=instance_id,
            device=device,
            headless=bool(headless),
            proxy=resolved_proxy,
            profile_mode="persist" if profile_mode == "persist" else "ephemeral",
            profile_key=key,
            profile_dir=profile_dir,
            user_data_dir=str(profile_dir),
            locale=str(locale or "zh-CN"),
            navigation_timeout_ms=int(navigation_timeout_ms),
            overlay_mode=overlay_mode,
            cdp_mode=cdp_mode,
            fingerprint_seed=fingerprint_seed,
        )

    def validate_proxy(self, proxy: str | None) -> str | None:
        """校验实例代理端点（复用引擎校验器，非法值转 422 invalid_spec）。"""
        if proxy is None:
            return None
        text = str(proxy).strip()
        if not text:
            return None
        try:
            return validate_proxy_endpoint(text, field="proxy.endpoint")
        except ValueError as exc:
            raise ApiError(
                ErrCode.INVALID_SPEC,
                "proxy.endpoint 不合法",
                hint="请传 ip:port 或 scheme://host:port（socks5/socks5h/http/https）",
                retriable=False,
                fields=[FieldError(field="proxy.endpoint", message=str(exc))],
            ) from exc

    async def check_proxy(self, proxy: str | None) -> None:
        """代理连通性预检：不可达抛 409 proxy_unreachable，绝不静默直连（FR-1.10）。"""
        if not proxy:
            return
        try:
            result = await asyncio.to_thread(self._proxy_probe, proxy)
        except Exception as exc:
            raise ApiError(
                ErrCode.PROXY_UNREACHABLE,
                f"代理不可达：{type(exc).__name__}",
                hint="检查代理地址/凭据与网络；实例不会降级为直连",
                retriable=True,
                data={"proxy": _mask_proxy(proxy)},
            ) from exc
        outbound_ip = None
        if isinstance(result, (tuple, list)) and result:
            outbound_ip = result[0]
        elif isinstance(result, Mapping):
            outbound_ip = result.get("ip")
        if not outbound_ip:
            raise ApiError(
                ErrCode.PROXY_UNREACHABLE,
                "代理不可达：查询不到出口 IP",
                hint="检查代理地址/凭据与网络；实例不会降级为直连",
                retriable=True,
                data={"proxy": _mask_proxy(proxy)},
            )

    # ---------------------------------------------------------------- 真启动
    async def launch(self, plan: LaunchPlan) -> LaunchedSession:
        """按计划启动浏览器、建上下文、下发指纹并打开 about:blank 主页面。

        抛出：
            ApiError：browser_launch_failed（启动失败，带 hint）。
        """
        options = LaunchOptions(
            engine=INSTANCE_ENGINE,
            kernel=INSTANCE_ENGINE,
            driver=INSTANCE_DRIVER,
            headless=plan.headless,
            proxy=plan.proxy,
            user_data_dir=plan.user_data_dir,
            device_record=dict(plan.device.record),
            timeout_ms=plan.navigation_timeout_ms,
            target_url="about:blank",
            locale=plan.locale,
        )
        try:
            driver = await self._open_session(
                options, target_url="about:blank", firefox_available=False
            )
        except Exception as exc:
            hint = getattr(exc, "hint", None)
            raise ApiError(
                ErrCode.BROWSER_LAUNCH_FAILED,
                f"浏览器启动失败：{type(exc).__name__}: {exc}",
                hint=hint
                or "检查系统 Chrome/Chromium 是否可执行、资料目录是否可写、代理是否可用",
                retriable=True,
                data={"instance_id": plan.instance_id},
            ) from exc

        try:
            context = await driver.new_context()
            context.set_default_navigation_timeout(plan.navigation_timeout_ms)
            await self._ruln_apply(
                context,
                dict(plan.device.record),
                str(BASE_PATH),
                fingerprint_seed=plan.fingerprint_seed,
            )
            # FR-1.3：navigator.webdriver 必须是 false（真实设备口径），
            # 必须在 Ruln 之后注册，才能压过它的 delete 行为。
            await context.add_init_script(WEBDRIVER_FALSE_JS)
            page = await context.new_page()
        except Exception as exc:
            try:
                await driver.close()
            except Exception:  # noqa: BLE001
                logger.info("实例启动失败后回收浏览器失败: {}", plan.instance_id)
            raise ApiError(
                ErrCode.BROWSER_LAUNCH_FAILED,
                f"浏览器上下文初始化失败：{type(exc).__name__}: {exc}",
                hint="检查设备记录是否完整（UA/视口/渲染器）与指纹注入脚本是否可用",
                retriable=True,
                data={"instance_id": plan.instance_id},
            ) from exc

        # 新标签 bootstrap 要重放主标签的 init script：nodriver 的上下文把它们
        # 收在 _scripts 里（Ruln 与 webdriver=false 都走 context.add_init_script），
        # 上下文没有该属性时至少保住 webdriver=false 这一条。
        init_scripts = [
            str(item).strip()
            for item in (getattr(context, "_scripts", None) or [])
            if str(item).strip()
        ]
        if not init_scripts:
            init_scripts = [WEBDRIVER_FALSE_JS.strip()]
        session = LaunchedSession(
            plan=plan,
            driver=driver,
            context=context,
            page=page,
            browser_ws_url=browser_ws_url_of(driver),
            pid=process_pid_of(driver),
            init_scripts=init_scripts,
            bootstrap=device_bootstrap(plan.device, init_scripts=init_scripts),
        )
        logger.info(
            "实例浏览器已启动: instance_id={} device={} headless={} profile={} cdp_ws={}",
            plan.instance_id,
            plan.device.device_id,
            plan.headless,
            plan.profile_mode,
            bool(session.browser_ws_url),
        )
        return session


def _mask_proxy(proxy: str) -> str:
    """代理端点脱敏：抹掉 userinfo，只留 scheme + host:port。"""
    text = str(proxy or "")
    scheme, separator, rest = text.partition("://")
    prefix = f"{scheme}://" if separator else ""
    if "@" in rest:
        rest = f"***@{rest.rsplit('@', 1)[1]}"
    return f"{prefix}{rest}"
