"""设备实例（Instance）子包：一台设备 = 一个独立浏览器进程 + 独立 CDP 端点。

模块分工（需求文档 docs/plans/2026-11-26-kunkun-ai-instance-cdp-requirements.md）：

- `launcher`：设备解析（device_config 同一口径）+ 启动计划 + `open_session`/`LaunchOptions`
  真启动（Ruln 指纹注入、about:blank 主页面、ephemeral/persist 资料目录）；
- `manager`：状态机 `preparing -> ready -> closing -> closed`（`failed` / `expired`）、
  全局/单 token/同设备配额、设备锁、TTL 与空闲回收、票据、事件总线、controller 租约，
  以及 `proxy_cdp(websocket, instance_id, ticket, role)` 这个 WS 唯一入口；
- `actions`：语义动作（navigate/click/hover/type/press/scroll/wait_for/evaluate/screenshot）。

**manager ↔ relay 契约**（`api_service/instances/cdp_relay.py` 由 cdp-engineer 交付）：

```python
# api_service/instances/cdp_relay.py
def build_relay(manager) -> "Relay":
    ...

class Relay:
    available: bool                       # False 时 CDP 连接返回 instance_not_ready/503
    async def handle_cdp(self, binding) -> None:   # binding: RelayBinding
        # binding.websocket     客户端 ws（已鉴权、已占租约、**已被 manager accept**，
        #                       relay 不要重复 accept）
        # binding.runtime       InstanceRuntime：driver/context/page/browser_ws_url/
        #                       device/plan/overlay/viewport
        # binding.manager       InstanceManager：publish_action / publish_frame /
        #                       publish_status / touch / renew_lease / verify_ticket
        # binding.role          controller | observer
        ...
```

relay 只要模块路径与工厂名对得上，`InstanceManager.start()` 会自动加载并挂载；
也可以由测试/自定义入口 `manager.attach_relay(relay)` 直接注入。

握手顺序：manager 先校验（实例存在 -> 活动态 -> 票据/角色 -> 连接数 -> controller 租约
-> relay 可用性），拒绝时用 `send_denial_response` 回 HTTP 状态 + 统一信封；
只有全部通过后才 `accept()` 并把已接受的连接交给 relay。

relay 需要上报真实 Chrome 版本时调用 `manager.set_browser_version(instance_id, "Chrome/x.y")`，
发现端点 `/cdp/json/version` 会自动用它（否则回落到兜底常量）。

本包不 import PySide6 / libs.KunScan；只在 `open_session` 内部延迟 import 浏览器后端。
"""

from __future__ import annotations

from api_service.instances.actions import (
    ACTION_NAMES,
    run_semantic_action,
)
from api_service.instances.launcher import (
    DEVICE_ID_PATTERN,
    INSTANCE_DRIVER,
    INSTANCE_ENGINE,
    DeviceSelection,
    InstanceLauncher,
    LaunchedSession,
    LaunchPlan,
    browser_ws_url_of,
    pid_alive,
    process_pid_of,
)
from api_service.instances.manager import (
    ACTIVE_INSTANCE_STATES,
    EVENT_ACTION,
    EVENT_CLOSED,
    EVENT_FRAME,
    EVENT_STATUS,
    INSTANCE_ID_PREFIX,
    INSTANCE_ORDER,
    INSTANCE_TRANSITIONS,
    RELAY_FACTORY_NAME,
    RELAY_MODULE_NAME,
    TICKET_PREFIX,
    CdpRelay,
    DeviceRequest,
    InstanceBrowserRequest,
    InstanceCdpRequest,
    InstanceCreateRequest,
    InstanceEvent,
    InstanceManager,
    InstanceOwner,
    InstanceRuntime,
    InstanceState,
    InstanceSubscription,
    OverlayRequest,
    ProxyRequest,
    RelayBinding,
    image_size_of,
    iterate_events,
)

__all__ = [
    "ACTION_NAMES",
    "ACTIVE_INSTANCE_STATES",
    "DEVICE_ID_PATTERN",
    "EVENT_ACTION",
    "EVENT_CLOSED",
    "EVENT_FRAME",
    "EVENT_STATUS",
    "INSTANCE_DRIVER",
    "INSTANCE_ENGINE",
    "INSTANCE_ID_PREFIX",
    "INSTANCE_ORDER",
    "INSTANCE_TRANSITIONS",
    "RELAY_FACTORY_NAME",
    "RELAY_MODULE_NAME",
    "TICKET_PREFIX",
    "CdpRelay",
    "DeviceRequest",
    "DeviceSelection",
    "InstanceBrowserRequest",
    "InstanceCdpRequest",
    "InstanceCreateRequest",
    "InstanceEvent",
    "InstanceLauncher",
    "InstanceManager",
    "InstanceOwner",
    "InstanceRuntime",
    "InstanceState",
    "InstanceSubscription",
    "LaunchPlan",
    "LaunchedSession",
    "OverlayRequest",
    "ProxyRequest",
    "RelayBinding",
    "browser_ws_url_of",
    "image_size_of",
    "iterate_events",
    "pid_alive",
    "process_pid_of",
    "run_semantic_action",
]
