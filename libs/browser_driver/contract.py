"""浏览器驱动契约（计划书 §4.1，唯一新增抽象）。

四个 Protocol 按「浏览器 → 上下文 → 页面 → 帧」分层，业务层（visit / automation /
captcha_solver / simulateHuman / automation_recorder / automation_rule_matcher / Ruln）
只 import 本模块，不 import playwright 或 nodriver（计划书 §3.4 依赖方向铁律）。

成员集合以 §4.1 表格（23 行去重后 21 个成员名，close 同时属于浏览器与页面两行）
为基础，并在 T9 追回两个被迁移丢失的成员（表格之外、但既有调用点真实需要）：

- type_text(text, delay_ms=0)：迁移前验证码答案用 page.keyboard.type(text, delay=40)
  写入，是 CDP 可信按键事件；evaluate + 原生 setter 赋值产生 isTrusted=false 的合成
  事件，自动化检测面更大，必须保留真实逐字输入能力；
- wheel(dx, dy)：迁移前分段滚动用 page.mouse.wheel(0, 1000)，window.scrollBy 只是
  JS 滚动、不产生真实滚轮事件。

完整成员清单：

============================  ==================================================
协议                          成员
============================  ==================================================
BrowserDriver                 launch / new_context / close
DriverContext                 new_page / add_init_script /
                              set_default_navigation_timeout
DriverPage                    navigate / evaluate / screenshot / wait_for_load_state /
                              wait_for_selector / wait / wait_body_visible / frames /
                              main_frame / mouse_move / mouse_click / touch_tap /
                              press / type_text / wheel / url / pause / close
DriverFrame                   evaluate / url
============================  ==================================================

刻意不做（§4.1 注）：不实现 locator 完整链、不实现 route / expect /
query_selector_all；业务层唯一用到的 locator("body").wait_for 已由
wait_body_visible 取代。

后端实现约定：后端类必须提供 classmethod launch(options) -> BrowserDriver，
open_session() 以 await 后端类.launch(options) 调用，并在返回后做 isinstance
契约校验。frames() 声明为同步方法（与 page.frames 的现有调用方式一致），
后端需在每个异步原语的入口与返回前刷新帧缓存（T13/B3）。

后端支持面（T13 复核记录，文档化差异而不是让调用方猜）：

- 两个后端都实现全部 23 个成员，没有「仅 Playwright」的方法；
- 超时异常类型不同：Playwright 后端保持 Playwright 原生 TimeoutError（迁移前业务
  except TimeoutError 语义），nodriver 后端包装为 DriverError(kind=wait|navigate)；
- press 支持组合键（Meta+A / Control+Shift+Enter），两个后端语义一致；组合键的
  keyDown 不插入文本；
- frames() 顺序与 DOM / Playwright 一致：跨域帧保留为占位（url 可读、索引对齐），
  跨域帧 evaluate 抛 DriverError(kind=evaluate)（计划书 §4.6 降级）；
- navigate 的 wait_until 两个后端都支持 domcontentloaded / load / networkidle，
  不支持 commit（Playwright 的 commit 语义不在本契约内）。
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Final, Protocol, runtime_checkable

from libs.browser_driver.options import LaunchOptions

__all__ = [
    "CONTRACT_METHOD_NAMES",
    "CONTRACT_PROTOCOLS",
    "BrowserDriver",
    "CdpEndpoint",
    "CdpEndpointProvider",
    "DriverContext",
    "DriverFrame",
    "DriverPage",
    "protocol_members",
]


@runtime_checkable
class DriverFrame(Protocol):
    """帧级能力：验证码 / simulateHuman / recorder 的 iframe 脚本都走 evaluate。"""

    @property
    def url(self) -> str:
        """该帧的 URL（跨域占位帧返回已知 URL，见计划书 §4.6 与 T13/B3）。"""
        ...

    async def evaluate(self, js: str, arg: dict[str, Any] | None = None) -> Any:
        """在该帧内执行脚本并返回可序列化结果；arg 由后端安全序列化（§4.3）。

        跨域帧不会被 frames() 删除（否则业务 frames()[index + 1] 映射会漂移），而是
        保留为占位：url 可读，evaluate 抛 DriverError(kind=evaluate)（§4.6 降级）。
        调用方遍历 frames() 时应按帧 try/except，与 Playwright 下的行为一致。
        """
        ...


@runtime_checkable
class DriverPage(Protocol):
    """页面级能力：导航、脚本、截图、等待、鼠标/触摸/键盘与帧列表。"""

    @property
    def url(self) -> str:
        """当前页面 URL（对应 page.url / Tab.target.url）。"""
        ...

    async def navigate(
        self,
        url: str,
        wait_until: str = "domcontentloaded",
        timeout_ms: int | None = None,
    ) -> None:
        """导航到 url；timeout_ms 为 None 时使用启动选项里的导航超时。"""
        ...

    async def evaluate(self, js: str, arg: dict[str, Any] | None = None) -> Any:
        """执行脚本并返回可序列化结果；arg 由后端安全序列化（计划书 §4.3）。"""
        ...

    async def screenshot(
        self,
        path: str | None = None,
        type: str = "png",
        quality: int | None = None,
        full_page: bool = False,
        scale: str = "device",
    ) -> bytes:
        """截图并返回字节；path 非空时同时落盘（jpeg 才传 quality）。

        scale 为 "css" 时要求返回图像素尺寸等于 CSS 视口尺寸：高 DPR 设备上视觉
        模型给出的坐标是 CSS 坐标，用 CSS 像素截图可避免设备像素→CSS 的缩放偏移
        （captcha_solver / simulateHuman 依赖该语义）。默认 "device" 表示按设备
        像素输出，与 Playwright page.screenshot 的默认行为一致。
        """
        ...

    async def wait_for_load_state(
        self,
        state: str = "load",
        timeout_ms: int | None = None,
    ) -> None:
        """等待加载状态（load / domcontentloaded / networkidle）。"""
        ...

    async def wait_for_selector(
        self,
        selector: str,
        state: str = "visible",
        timeout_ms: int | None = None,
    ) -> Any | None:
        """等待选择器达到指定状态；返回后端元素句柄（业务层不应依赖具体类型）。"""
        ...

    async def wait(self, ms: int) -> None:
        """短暂等待毫秒数（对应 wait_for_timeout / asyncio.sleep）。"""
        ...

    async def wait_body_visible(self, timeout_ms: int | None = None) -> None:
        """等待 body 可见；取代业务层唯一用到的 locator("body").wait_for。"""
        ...

    def frames(self) -> list[DriverFrame]:
        """返回当前页面全部帧（同步方法，与 page.frames 的调用方式一致）。

        顺序与 DOM / Playwright 的 page.frames 一致，且包含跨域占位帧（T13/B3）。
        同步方法意味着返回的是缓存快照：后端在每个异步原语的入口与返回前刷新缓存，
        因此「click / wait / evaluate 之后再取 frames()」能看到期间动态插入的 iframe。
        """
        ...

    @property
    def main_frame(self) -> DriverFrame:
        """主帧（对应 page.main_frame）。"""
        ...

    async def mouse_move(self, x: float, y: float, steps: int = 1) -> None:
        """移动鼠标到 (x, y)，steps 控制插值步数。"""
        ...

    async def mouse_click(
        self,
        x: float,
        y: float,
        *,
        button: str = "left",
        click_count: int = 1,
        delay_ms: int = 0,
    ) -> None:
        """在 (x, y) 点击；button 为 left / right / middle。"""
        ...

    async def touch_tap(self, x: float, y: float) -> None:
        """在 (x, y) 派发一次触摸点击。"""
        ...

    async def press(self, key: str) -> None:
        """按下并释放一个按键（例如 Enter / Escape；支持 Meta+A 这类组合键）。"""
        ...

    async def type_text(self, text: str, delay_ms: int = 0) -> None:
        """逐字写入文本，产生真实按键事件（ASCII 与中文都要能过）。

        每个字符都必须是可信的键盘输入（对应 Playwright keyboard.type /
        CDP Input.dispatchKeyEvent），不能用 JS 原生 setter + 合成 input/change
        代替：后者 isTrusted=false，会放大自动化检测面。delay_ms 为字符间延迟。
        """
        ...

    async def wheel(self, dx: float = 0, dy: float = 0) -> None:
        """派发一次真实滚轮事件（deltaX / deltaY，单位 CSS 像素）。

        对应 Playwright mouse.wheel / CDP Input.dispatchMouseEvent(mouseWheel)；
        分段滚动必须走这里，而不是 window.scrollBy 的纯 JS 滚动。
        """
        ...

    async def pause(self) -> None:
        """人工介入暂停（nodriver 不支持，抛 DriverError(kind=unsupported)，见 §4.6）。"""
        ...

    async def close(self) -> None:
        """关闭页面。"""
        ...


@runtime_checkable
class DriverContext(Protocol):
    """上下文级能力：建页面、注入脚本、设置默认导航超时。"""

    async def new_page(self) -> DriverPage:
        """新建页面（对应 context.new_page / Browser.get(new_tab=True)）。"""
        ...

    async def add_init_script(self, js: str) -> None:
        """注入新文档脚本；必须早于首个业务脚本生效（计划书 C4）。"""
        ...

    def set_default_navigation_timeout(self, ms: int) -> None:
        """设置默认导航超时（同步，对应 context.set_default_navigation_timeout）。"""
        ...


@runtime_checkable
class BrowserDriver(Protocol):
    """浏览器级能力：启动、建上下文、关闭。"""

    @classmethod
    async def launch(cls, options: LaunchOptions) -> BrowserDriver:
        """按启动参数拉起浏览器；失败抛 DriverError(kind=launch)。"""
        ...

    async def new_context(
        self,
        options: LaunchOptions | None = None,
    ) -> DriverContext:
        """创建上下文；OAuth 持久化上下文场景由后端忽略 options 返回已有上下文。"""
        ...

    async def close(self) -> None:
        """关闭浏览器并释放进程。"""
        ...


# --------------------------------------------------------------------------- #
# 可选能力：CDP 端点（需求文档 2026-11-26 §4.2 FR-2.1 / FR-7.3，只做加法）
# --------------------------------------------------------------------------- #


@dataclass(frozen=True, slots=True)
class CdpEndpoint:
    """浏览器级 CDP 端点（实例 relay 的上游连接与 HTTP 发现用）。

    - websocket_url：Chrome 的浏览器级 ws，形如
      ws://127.0.0.1:PORT/devtools/browser/<id>；
    - http_url：等价的 HTTP 基址（http://127.0.0.1:PORT），给 /json/version
      形状的探活与调试用；取不到时为空串。

    两个端点都只出现在回环地址上（§4.6 FR-6.1），不对外暴露。
    """

    websocket_url: str
    http_url: str = ""

    @property
    def available(self) -> bool:
        """是否拿到了可用的浏览器级 ws 地址。"""
        return bool(self.websocket_url)

    def __str__(self) -> str:
        """字符串形态就是 ws 地址（旧代码按字符串取用时保持兼容）。"""
        return self.websocket_url


@runtime_checkable
class CdpEndpointProvider(Protocol):
    """可选能力：后端暴露浏览器级 CDP 端点。

    刻意**不**放进 CONTRACT_PROTOCOLS / CONTRACT_METHOD_NAMES：契约成员仍是
    §4.1 表格的 23 个（FR-7.3「只做加法」）。没有该能力的后端，实例层回落到
    「无 relay」路径（CDP 连接返回 instance_not_ready），既有后端行为不变。
    """

    @property
    def cdp_endpoint(self) -> CdpEndpoint | None:
        """返回浏览器级 CDP 端点；后端不支持或尚未启动时返回 None。"""
        ...


#: 契约包含的全部协议（顺序即文档顺序）。
CONTRACT_PROTOCOLS: Final[tuple[type, ...]] = (
    BrowserDriver,
    DriverContext,
    DriverPage,
    DriverFrame,
)


def protocol_members(protocol: type) -> frozenset[str]:
    """返回协议在本模块声明的公开成员名（方法 + property），用于契约一致性断言。"""
    names: set[str] = set()
    for klass in protocol.__mro__:
        if klass.__module__ != __name__:
            continue
        names.update(name for name in vars(klass) if not name.startswith("_"))
    return frozenset(names)


#: 契约冻结的成员名集合（四个协议去重后的并集，共 23 个）。
CONTRACT_METHOD_NAMES: Final[frozenset[str]] = frozenset().union(
    *(protocol_members(protocol) for protocol in CONTRACT_PROTOCOLS)
)
