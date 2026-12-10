"""启动前内核可用性检查与内核冲突提示（计划书 §4.4 / T3）。

本模块只有两个纯函数：不读环境变量、不访问磁盘、不做网络请求，所有输入显式传入。
可用性由调用方用 libs/browser_paths 解析浏览器路径后以布尔值传入（C1：判定层零 IO）。

require_kernel_available 负责「缺哪个就报哪个」：三种失败出口共用同一条 hint
（KERNEL_UNAVAILABLE_HINT），不静默改用另一个内核（计划书 §2.6 X4）：

1. 显式 chromium，但本机没有 Chrome/Chromium；
2. auto 且 Chrome / Firefox 都不可用（R2 会把内核选成 Chromium，能不能跑由本函数判，
   因此与第 1 条天然同一条出口）；
3. 显式 firefox，但本机没有 Firefox。

engine_mismatch_warnings 负责「显式选择必须被尊重，但必须被看见」：显式选 Chromium
撞上 iPhone/iPad 设备 UA 或 BrowserScan 指纹检测站时给出可读 warning；auto 路径恒为空
元组（计划书 §4.4：mismatch 只在显式选择时可能出现）。

为什么放在 select_engine 之外（计划书 §4.4「实现落点（裁定）」）：

- select_engine 是纯判定表、禁 IO；「用户是不是故意选的」属于产品策略而非内核规则；
- open_session 是驱动层，不该关心用户意图（签名不动）。

warning 文案刻意不出现具体驱动库名：GUI 与引擎两条链路都会直接展示它。
"""

from __future__ import annotations

from typing import Final

from libs.browser_driver.errors import DriverError
from libs.browser_driver.selector import KERNEL_CHROMIUM, KERNEL_FIREFOX

__all__ = [
    "BROWSERSCAN_MISMATCH_WARNING",
    "IOS_MISMATCH_WARNING",
    "KERNEL_UNAVAILABLE_HINT",
    "UNAVAILABLE_KERNEL_MESSAGE",
    "engine_mismatch_warnings",
    "require_kernel_available",
]

#: 三种失败出口（显式 chromium 缺 Chrome / auto 双缺 / 显式 firefox 缺 Firefox）
#: 共用的同一条 hint：安装浏览器、用环境变量指向可执行文件、或改用本机已安装的另一个内核。
KERNEL_UNAVAILABLE_HINT: Final = (
    "安装 Chrome/Chromium 或 Firefox；"
    "设置 KUNKUN_CHROME_PATH（Firefox 用 KUNKUN_FIREFOX_PATH）指向可执行文件；"
    "或改用本机已安装的另一个内核"
)

#: 内核缺失时的统一消息前缀：具体内核名由调用方拼进来，hint 共用一份。
UNAVAILABLE_KERNEL_MESSAGE: Final = "本机未检测到可用的浏览器内核"

#: 显式选 Chromium 撞上 BrowserScan 指纹检测站的 warning（计划书 §4.4 冲突 1）。
BROWSERSCAN_MISMATCH_WARNING: Final = (
    "目标站为 BrowserScan 指纹检测站：自动模式会强制 Firefox；"
    "你显式选择了 Chrome，已按你的选择执行"
)

#: 显式选 Chromium 撞上 iOS 设备 UA 的 warning（计划书 §4.4 冲突 2）。
IOS_MISMATCH_WARNING: Final = (
    "设备 UA 声称 iOS，Chrome 内核与 UA 家族不一致，可能被站点识别"
)

#: iOS 设备 UA 标记：与 libs/device_config.py 的 _is_ios_ua 同语义（此处自带一份，
#: 避免 preflight 依赖设备库，保持「纯函数 + 零 IO」）。
_IO_DEVICE_UA_MARKERS: Final = ("iPhone", "iPad", "iPod")


def _ua_is_ios(user_agent: str | None) -> bool:
    """设备 UA 是否声称 iOS（iPhone / iPad / iPod）。"""
    text = str(user_agent or "")
    return any(marker in text for marker in _IO_DEVICE_UA_MARKERS)


def require_kernel_available(
    kernel: str,
    chrome_available: bool,
    firefox_available: bool,
) -> None:
    """启动前校验：选定的内核必须有可执行文件，缺哪个就报哪个。

    参数：
        kernel：select_engine 选定的目标内核（chromium / firefox）。
        chrome_available：Chrome/Chromium 是否可用（调用方解析浏览器路径后传入）。
        firefox_available：Firefox 是否可用（同上）。

    返回：
        None：目标内核可用。

    异常：
        DriverError：kind=launch（映射 browser_launch_failed / 502），hint 固定为
            KERNEL_UNAVAILABLE_HINT，三种失败出口完全一致（不做静默降级）。
        ValueError：kernel 不是 chromium / firefox（调用方传错内核名）。
    """
    normalized = str(kernel or "").strip().lower()
    if normalized == KERNEL_CHROMIUM:
        if bool(chrome_available):
            return
        raise DriverError.launch(
            f"{UNAVAILABLE_KERNEL_MESSAGE}: Chrome/Chromium（目标内核 chromium）",
            KERNEL_UNAVAILABLE_HINT,
        )
    if normalized == KERNEL_FIREFOX:
        if bool(firefox_available):
            return
        raise DriverError.launch(
            f"{UNAVAILABLE_KERNEL_MESSAGE}: Firefox（目标内核 firefox）",
            KERNEL_UNAVAILABLE_HINT,
        )
    raise ValueError(
        f"kernel 取值不合法: {kernel!r}，可选值: {KERNEL_CHROMIUM}, {KERNEL_FIREFOX}"
    )


def engine_mismatch_warnings(
    kernel: str,
    *,
    explicit_chromium: bool,
    target_is_browserscan: bool = False,
    user_agent: str | None = None,
) -> tuple[str, ...]:
    """显式选 Chromium 撞上 BrowserScan 站或 iOS 设备时给出的 warning 文本。

    参数：
        kernel：select_engine 选定的目标内核。
        explicit_chromium：本次是否为显式选择（engine=chromium，或 GUI 勾选了
            «使用 Chrome»）。auto 路径必须传 False——auto 不会产生 mismatch。
        target_is_browserscan：目标站是否命中 browserscan.net。
        user_agent：本轮设备的 UA，用于判断是否 iOS 家族。

    返回：
        warning 文本元组；没有冲突时为空元组（调用方据此打日志 / 标 mismatch）。
    """
    if str(kernel or "").strip().lower() != KERNEL_CHROMIUM:
        return ()
    if not explicit_chromium:
        return ()
    warnings: list[str] = []
    if target_is_browserscan:
        warnings.append(BROWSERSCAN_MISMATCH_WARNING)
    if _ua_is_ios(user_agent):
        warnings.append(IOS_MISMATCH_WARNING)
    return tuple(warnings)
