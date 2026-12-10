"""nodriver 后端：Chromium 走 CDP 直连（计划书 §4.2 / §4.3 / §4.6 / Task 4）。

本模块是 libs/browser_driver 里唯一允许 import nodriver 的文件（计划书 §3.4 铁律），
也不 import playwright；playwright_backend.py 与本文件互不 import。

实现要点（与计划书章节一一对应）：

1. 启动（§4.2）：通过 _start_browser() 调用 nodriver.start(Config(
   browser_executable_path=..., user_data_dir=..., headless=..., browser_args=[...],
   lang="zh-CN"))；可执行文件复用 libs.browser_paths.resolve_chrome_path()，profile
   目录由调用方通过 LaunchOptions.user_data_dir 注入，未提供时用临时目录，close()
   时清理。
2. 视口 / 移动仿真 / UA / 语言（§4.2）：从 LaunchOptions.device_record 派生
   width / height / pixelRatio / userAgent / has_touch / is_mobile（规则与
   playwright_backend 的 _prepare_device_record + _context_kwargs 一致；显式
   options.viewport / options.user_agent 优先），再下发
   Emulation.setDeviceMetricsOverride（含 screenWidth / screenHeight /
   screenOrientation）+ Emulation.setTouchEmulationEnabled +
   Emulation.setUserAgentOverride + Network.setExtraHTTPHeaders。三处产品入口只传
   device_record，这里必须以它为主来源（T10/F1：曾只读 viewport/user_agent，导致
   HTTP UA 与 innerWidth 是宿主桌面值）。
3. 注入时序（C4 硬要求）：new_page() 创建目标标签页后，先对每个 init script 下发
   Page.addScriptToEvaluateOnNewDocument，再 Page.reload 一次，最后才刷新帧缓存；
   首个业务 navigate 之前注入已经生效。add_init_script 在页面已创建后调用时只对
   「下一次文档」生效（与 Playwright context.add_init_script 语义一致，不触发
   reload）。
4. evaluate 参数序列化（§4.3）：arg 用 json.dumps(ensure_ascii=False) 写成 JS
   字面量。arg 非空时：函数 / 箭头 / function 形态（允许前置注释）拼成
   (js)(literal)，其余语句形态包成 (() => { const __arg = literal; js })()。
   arg 为空时也要识别函数形态并立即调用（T10/F2：Runtime.evaluate 只求值、不会
   调用函数，业务层 () => {...} 形式的滚动 / iframe 矩形 / 聚焦 / 回车 / 录制
   标题曾静默失效）：明确的函数形态包成 (js)()，括号包裹的完整表达式用 typeof
   运行时判定，已经是 IIFE / 普通表达式 / 语句块的原样下发。
5. 帧（C5）：DriverFrame = (page, frame_id)。Page.getFrameTree 过滤跨域帧时按
   「子帧有独立 securityOrigin 且与主帧不同」判断：about:srcdoc / about:blank
   帧的 securityOrigin 实测是 '://'（继承主帧），必须保留（T10/F3）；只有真正
   独立的异源帧才跳过（§4.6）。evaluate 按 Runtime.executionContextCreated /
   executionContextDestroyed / executionContextsCleared 事件维护
   frameId -> executionContextId 映射，导航后整体失效并重绑，绝不复用旧 context。
6. 截图：直接下发 Page.captureScreenshot（返回 base64）再解码为 bytes。不用
   Tab.save_screenshot：它在每次截图前固定 await self.sleep()（内部
   browser.update_targets() + 1 秒 asyncio.sleep），且不暴露 quality 参数；两者
   下发的是同一条 CDP 命令、返回语义一致。scale="css" 时按真实
   window.devicePixelRatio 用 Pillow 降采样到 CSS 像素（业务侧 captcha_solver /
   simulateHuman 硬传 scale="css"，否则高 DPR 设备上坐标映射会整体偏移）。
7. 页面级 evaluate 同样走 Runtime.evaluate(returnByValue=True)，不用
   Tab.evaluate：后者固定下发 serializationOptions，会覆盖 returnByValue 把对象
   结果变成 deepSerializedValue 结构，与 Playwright evaluate 的返回值语义不一致。
8. pause()（§4.6）：nodriver 没有等价能力。记录告警后抛
   DriverError(kind=unsupported)（与 contract.py 的 docstring 一致），业务层
   （automation 录制）捕获后降级为 dwell 等待。
9. 代理：一律走 libs.kunkun_engine.proxy.parse_proxy_server() 解析（支持裸
   ip:port，按 configs.DEFAULT_PROXY_SCHEME 补 socks5），只把 scheme://host:port
   交给 --proxy-server；CDP 无法携带用户名口令。
10. 鼠标 / 触摸 / 键盘：直接下发 Input.* 原语。不用 Tab.mouse_move——它在结尾
    无条件派发 mouseReleased（会打断按下 / 拖拽状态），也不满足 steps 语义；
    Tab.mouse_click 同样不支持 click_count / delay。触摸走 dispatchTouchEvent
    （touchStart + touchEnd），press 走 dispatchKeyEvent（keyDown + keyUp），
    type_text 逐字符下发 keyDown（不带 text）+ char（带 text）+ keyUp 三连
    （ASCII 与中文都走 char 插入，避免 keyDown 与 char 重复插入），wheel 走
    dispatchMouseEvent(mouseWheel) 并带 deltaX / deltaY。
11. 事件循环（C3）：所有状态都挂在当前事件循环上，open_session() 的 asyncio.run
    结束时由调用方 close()（内部 Browser.stop()）。
12. 资源占用（T7 真机对照观测，非本任务验收项，记录在此避免丢失）：nodriver
    每会话常驻 RSS 约 1059MB / 8.8 个进程，Playwright 约 625MB / 5.0 个进程；
    nodriver 每个会话会多开渲染 / 网络进程，功能等价性不受影响。
13. 启动参数（T13/B1）：_chromium_launch_args() 与
    playwright_backend._chromium_launch_kwargs 的 args 逐项一致（_CHROMIUM_BASE_ARGS
    + Ruln.chromium_webrtc_args() + --disable-geolocation / --no-sandbox /
    --disable-web-security / --allow-running-insecure-content / --disable-infobars
    + options.browser_args），避免 MITM 代理 TLS 失败、WebRTC 直连泄漏与跨域 iframe
    兼容性回退。
14. 带认证代理（T13/B2）：Chrome 的 --proxy-server 不支持内联凭据。检测到
    user:pass 时用 nodriver.core.util.ProxyForwarder 起本地转发器，把本地无认证
    地址交给 --proxy-server（http/https/socks5 上游均支持）；技术上不支持的协议
    组合（例如 socks4 认证）显式抛 DriverError(launch)，绝不静默剥离凭据后出网。
15. 帧缓存与跨域帧（T13/B3）：DriverPage 每个异步原语在入口与返回前刷新帧缓存，
    覆盖「页面 load 后由页面自身 JS 动态插入 iframe」的窗口；frames() 保留跨域帧
    占位（与 DOM / Playwright 的索引对齐），跨域帧 evaluate 抛 DriverError(evaluate)
    （§4.6 降级），而不是让帧从列表中消失。
16. UA-CH / Accept-Language（T13/H1/H2）：set_user_agent_override 传
    user_agent_metadata（brands 主版本对齐设备 UA；设备 UA 没有 Chrome 版本时用真实
    内核 UA-CH 兜底）。Accept-Language 通过 UA override 的 acceptLanguage 下发，
    但输入必须是**去掉 q 的语言列表** "zh-CN,zh,en-US,en"——Chrome 规范后正好等于
    playwright_backend 的 "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7"（真机实测）。
    带 q 的输入会被二次追加 q 成畸形头；单靠 Network.setExtraHTTPHeaders 设置
    Accept-Language 会被 Chrome 忽略（实测回落宿主默认 en-US,en;q=0.9）。
17. 跨站 OOPIF 帧（T15/B1）：跨站 iframe 是独立 target，真机实测不在
    Page.getFrameTree 里；bootstrap 时下发 Target.setAutoAttach(flatten=True) +
    Target.setDiscoverTargets，用 targetId（实测等于 frameId）/ TargetInfo.parentFrameId
    维护占位帧，按创建顺序（FrameAttached / targetCreated）与本地帧树合并成 pre-order。
    浏览器 UI（chrome-untrusted:// 等）与父帧不在本页面的 iframe target 会被过滤；
    占位帧 evaluate 抛 DriverError（§4.6）。边界：OOPIF 内部再嵌的子帧不展开、
    insertBefore 重排与无 Target 事件的老版本会退化为 frame tree 顺序。
18. 会话内存（T21）：关闭 Chrome 自带的扩展后台页（--disable-extensions +
    --disable-component-extensions-with-background-pages），并在首个业务页创建后关闭
    about:blank / chrome://newtab 初始标签页（会话恢复的真实页面不动）。实测会话
    954→607MB、renderer 7–8→3，与 Playwright 约 627MB 基本持平；WebGL / Canvas /
    字体渲染参数一律未动。
19. 帧刷新按需（T21）：frameAttached/frameDetached/frameNavigated、导航入口与
    OOPIF target 变化才置脏；异步原语入口/出口仅在脏时调用 Page.getFrameTree。
    100 次 evaluate 的 getFrameTree 调用由 200 降到 0（动态插入 iframe 时 1 次），
    且真机验证 frameAttached 在 evaluate 返回前送达，动态帧仍立即可见。
20. 锚点 tab（T25）：Chrome 在零 tab 时会退出；t21 关掉初始空白页后业务页一 close
    就会让下一轮 new_page 报 "no browser is open"（scan_count>1 必失败）。现在首个
    业务页创建后补一个 about:blank 锚点（不进入 context.pages），再把业务页切回前台、
    关闭初始 newtab；任何时刻浏览器至少有一个 tab。实测会话 682–685MB（≤750），
    --disable-extensions 等 t21 内存参数全部保留。
"""

from __future__ import annotations

import asyncio
import base64
import functools
import io
import json
import logging
import re
import shutil
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Final, NamedTuple
from urllib.parse import quote, unquote, urlsplit, urlunsplit

import nodriver
from nodriver import cdp

from libs.browser_driver.contract import CdpEndpoint
from libs.browser_driver.errors import DriverError, DriverErrorKind
from libs.browser_driver.options import LaunchOptions
from libs.browser_paths import resolve_chrome_path

__all__ = [
    "NodriverDriver",
    "build_evaluate_expression",
    "cdp_endpoint_of",
    "serialize_evaluate_arg",
]

logger = logging.getLogger(__name__)

#: 后端名（与 selector.BACKEND_NODRIVER / BACKEND_TARGETS 的键一致）。
BACKEND_NAME: Final = "nodriver"

#: nodriver 只支持 Chromium 内核（C1）；Firefox 由 playwright 后端承担。
SUPPORTED_KERNEL: Final = "chromium"

#: wait_until / wait_for_load_state 的 state -> Page.lifecycleEvent 的 name。
_LIFECYCLE_BY_STATE: Final[dict[str, str]] = {
    "domcontentloaded": "DOMContentLoaded",
    "load": "load",
    "networkidle": "networkIdle",
}

#: Runtime.enable 后等待 executionContextCreated 的上限（秒）。
_CONTEXT_BIND_TIMEOUT_S: Final = 2.0

#: 初始化 reload 的等待上限（秒）；about:blank 可能不产生生命周期事件，超时只记日志。
_BOOTSTRAP_RELOAD_TIMEOUT_S: Final = 10.0

#: 生命周期事件缓冲区上限（超出时丢弃较早的一半）。
_LIFECYCLE_BUFFER_LIMIT: Final = 64

#: 触摸点上限（与移动端 Playwright has_touch 的常见取值一致）。
_TOUCH_MAX_POINTS: Final = 5

#: 元素可见性轮询间隔（秒）。
_VISIBILITY_POLL_S: Final = 0.1

#: Playwright 后端 _prepare_device_record 的默认设备尺寸 / 像素比，保持一致。
_DEFAULT_DEVICE_WIDTH: Final = 393
_DEFAULT_DEVICE_HEIGHT: Final = 873
_DEFAULT_PIXEL_RATIO: Final = 3.0

#: CDP 对 about:srcdoc / about:blank 帧报告的 securityOrigin（继承父帧，不是跨域）。
_INHERITED_FRAME_ORIGINS: Final[frozenset[str]] = frozenset({"", "://", "null"})

#: 无括号单参箭头函数（x => ... / async x => ...），用于函数形态识别。
_BARE_ARROW_RE: Final = re.compile("^[A-Za-z_$][A-Za-z0-9_$]*[ \t]*=>")

#: Chromium 启动参数：与 playwright_backend._CHROMIUM_BASE_ARGS 逐项一致（T13/B1）。
_CHROMIUM_BASE_ARGS: Final[tuple[str, ...]] = (
    "--keep-alive-for-test",
    "--disable-hardware-acceleration",
    "--ignore-certificate-errors",
    "--disable-application-cache",
    "--disk-cache-size=0",
    "--media-cache-size=0",
    "--disable-gpu-shader-disk-cache",
    "--disable-blink-features=AutomationControlled",
)

#: Chromium 兼容 / 反检测追加参数（顺序与 playwright_backend._chromium_launch_kwargs 一致）。
_CHROMIUM_EXTRA_ARGS: Final[tuple[str, ...]] = (
    "--disable-geolocation",
    "--no-sandbox",
    "--disable-web-security",
    "--allow-running-insecure-content",
    "--disable-infobars",
)

#: nodriver 专属启动参数（T21 内存优化）：关闭 Chrome 自带扩展后台页。
#: 实测会话 renderer 从 8 个（669MB）降到 5 个（442MB）；Playwright 默认也不加载
#: 这些扩展后台页，因此不引入指纹差异（渲染/WebGL/字体相关参数一律不动）。
_NODRIVER_ONLY_ARGS: Final[tuple[str, ...]] = (
    "--disable-extensions",
    "--disable-component-extensions-with-background-pages",
)

#: Chrome 启动时自带的空白标签页 URL（T21：创建业务页面后关闭，省一个 renderer）。
_INITIAL_BLANK_TAB_URLS: Final[frozenset[str]] = frozenset(
    {
        "",
        "about:blank",
        "chrome://newtab/",
        "chrome://welcome/",
        "chrome://startpage/",
    }
)

#: Accept-Language 期望头：与 playwright_backend._ACCEPT_LANGUAGE 逐字一致（T13/H2）。
_ACCEPT_LANGUAGE: Final = "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7"

#: CDP Emulation.setUserAgentOverride 的 acceptLanguage 输入必须去掉 q：
#: Chrome 对 "zh-CN,zh,en-US,en" 会规范成上面那行长列表；带 q 的输入会被
#: 二次追加 q（实测 "zh-CN,zh;q=0.9;q=0.9,..."），而单独靠
#: Network.setExtraHTTPHeaders 设置 Accept-Language 会被 Chrome 忽略（实测回落宿主
#: 默认 "en-US,en;q=0.9"）。
_ACCEPT_LANGUAGE_OVERRIDE: Final = "zh-CN,zh,en-US,en"

#: 读取真实内核 UA-CH 的脚本（设备 UA 无 Chrome 版本时用其兜底，T13/H1）。
_KERNEL_CLIENT_HINTS_JS: Final = """
(() => {
  const uaData = navigator.userAgentData;
  if (!uaData || !uaData.getHighEntropyValues) { return null; }
  return uaData.getHighEntropyValues(
    ['fullVersionList', 'platform', 'platformVersion', 'architecture',
     'bitness', 'model', 'mobile']
  );
})()
"""

#: 主帧 DOM 里的 iframe 列表（sameOrigin=false 即跨站，需要 OOPIF 占位；T17）。
_DOM_CROSS_IFRAMES_JS: Final = """
(() => {
  return Array.from(document.querySelectorAll('iframe')).map((frame, index) => {
    let sameOrigin = false;
    try { sameOrigin = !!(frame.contentWindow && frame.contentDocument); } catch (error) {}
    return {index: index, src: frame.src || '', sameOrigin: sameOrigin};
  });
})()
"""

#: 带认证代理支持的上游协议（ProxyForwarder 的实测支持面，T13/B2）。
_AUTH_PROXY_SCHEMES: Final[frozenset[str]] = frozenset(
    {"http", "https", "socks5", "socks5h", "socks"}
)

#: Chrome 内部 / 浏览器 UI 的 iframe target（不属于业务页面 DOM，不得进 frames()）。
_INTERNAL_FRAME_URL_PREFIXES: Final[tuple[str, ...]] = (
    "chrome://",
    "chrome-untrusted://",
    "devtools://",
    "chrome-extension://",
)

#: 元素可见性判定脚本：语句形态，由 build_evaluate_expression 包进 IIFE 注入 __arg。
_VISIBILITY_JS: Final = """
const el = document.querySelector(__arg.selector);
if (!el) { return false; }
const rect = el.getBoundingClientRect();
if (!rect || rect.width <= 0 || rect.height <= 0) { return false; }
const style = window.getComputedStyle(el);
if (!style) { return true; }
return style.visibility !== 'hidden' && style.display !== 'none' && style.opacity !== '0';
"""

#: JS 里属于行终止符的字符 -> 其转义写法（chr(92) 即反斜杠，避免源码里出现裸反斜杠）。
_LINE_SEPARATOR_ESCAPES: Final[dict[str, str]] = {
    chr(0x2028): chr(92) + "u2028",
    chr(0x2029): chr(92) + "u2029",
}

#: 支持 CSS 像素截图缩放的 scale 取值。
_ALLOWED_SCALES: Final[frozenset[str]] = frozenset({"css", "device"})


class _KeySpec(NamedTuple):
    """一个按键的 CDP 描述（key / code / windowsVirtualKeyCode / 输入文本）。"""

    key: str
    code: str
    virtual_key: int
    text: str = ""


_KEY_SPECS: Final[dict[str, _KeySpec]] = {
    "Enter": _KeySpec("Enter", "Enter", 13, chr(13)),
    "Escape": _KeySpec("Escape", "Escape", 27),
    "Tab": _KeySpec("Tab", "Tab", 9, chr(9)),
    "Backspace": _KeySpec("Backspace", "Backspace", 8),
    "Delete": _KeySpec("Delete", "Delete", 46),
    "ArrowUp": _KeySpec("ArrowUp", "ArrowUp", 38),
    "ArrowDown": _KeySpec("ArrowDown", "ArrowDown", 40),
    "ArrowLeft": _KeySpec("ArrowLeft", "ArrowLeft", 37),
    "ArrowRight": _KeySpec("ArrowRight", "ArrowRight", 39),
    "Home": _KeySpec("Home", "Home", 36),
    "End": _KeySpec("End", "End", 35),
    "PageUp": _KeySpec("PageUp", "PageUp", 33),
    "PageDown": _KeySpec("PageDown", "PageDown", 34),
    "Space": _KeySpec(" ", "Space", 32, " "),
    " ": _KeySpec(" ", "Space", 32, " "),
}

#: press() 支持的修饰键位掩码（CDP Input.dispatchKeyEvent.modifiers）。
_MODIFIER_BITS: Final[dict[str, int]] = {
    "Alt": 1,
    "Control": 2,
    "Ctrl": 2,
    "Meta": 4,
    "Cmd": 4,
    "Command": 4,
    "Shift": 8,
}


def _split_modifiers(key: str) -> tuple[int, str]:
    """把 Meta+A / Control+Shift+Enter 拆成 (modifiers 位掩码, 主键)。"""
    text = str(key or "").strip()
    modifiers = 0
    parts = text.split("+")
    while len(parts) > 1 and parts[0].strip() in _MODIFIER_BITS:
        modifiers |= _MODIFIER_BITS[parts[0].strip()]
        parts = parts[1:]
    return modifiers, "+".join(parts).strip()


# ---------------------------------------------------------------------------
# 脚本序列化（计划书 §4.3）
# ---------------------------------------------------------------------------


def serialize_evaluate_arg(arg: Any) -> str:
    """把 evaluate 的参数序列化成合法 JS 字面量（中文 / 引号 / 反斜杠安全转义）。

    用 json.dumps(ensure_ascii=False) 得到 JSON 字面量：JSON 是 JS 的表达式子集，
    因此字符串转义（双引号、反斜杠、控制字符）天然合法；额外把 JS 里会成为行终止
    符的 U+2028 / U+2029 换成对应的转义写法，避免老引擎把字符串截断。不可 JSON
    序列化的参数抛 DriverError(kind=evaluate)，而不是把 TypeError 泄漏给业务层。
    """
    try:
        literal = json.dumps(arg, ensure_ascii=False, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise DriverError.evaluate(
            f"evaluate 参数无法序列化为 JS 字面量: {exc}",
            "arg 必须是可 JSON 序列化的 dict（不能含自定义对象 / bytes / set）",
            backend=BACKEND_NAME,
            cause=exc,
        ) from exc
    for raw, escaped in _LINE_SEPARATOR_ESCAPES.items():
        literal = literal.replace(raw, escaped)
    return literal


def _skip_js_string(text: str, start: int) -> int:
    """跳过从 start 开始的字符串字面量，返回其后一位下标；未闭合返回 -1。"""
    quote = text[start]
    index = start + 1
    while index < len(text):
        char = text[index]
        if char == chr(92):  # 反斜杠转义
            index += 2
            continue
        if char == quote:
            return index + 1
        index += 1
    return -1


def _skip_leading_noise(text: str) -> str:
    """去掉脚本前置的空白与注释（/* */、//），返回真正的脚本起点。"""
    index = 0
    length = len(text)
    while index < length:
        char = text[index]
        if char.isspace():
            index += 1
        elif text.startswith("//", index):
            newline = text.find(chr(10), index)
            if newline < 0:
                return ""
            index = newline + 1
        elif text.startswith("/*", index):
            end = text.find("*/", index + 2)
            if end < 0:
                return ""
            index = end + 2
        else:
            break
    return text[index:]


def _matching_paren(text: str) -> int | None:
    """返回 text[0] 处 '(' 的配对 ')' 下标；跳过字符串与注释，未闭合返回 None。"""
    if not text.startswith("("):
        return None
    depth = 0
    index = 0
    while index < len(text):
        char = text[index]
        if char in {'"', "'", "`"}:
            index = _skip_js_string(text, index)
            if index < 0:
                return None
            continue
        if text.startswith("//", index):
            newline = text.find(chr(10), index)
            if newline < 0:
                return None
            index = newline + 1
            continue
        if text.startswith("/*", index):
            end = text.find("*/", index + 2)
            if end < 0:
                return None
            index = end + 2
            continue
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return None


def _starts_with_function_keyword(text: str) -> bool:
    """判断 text 是否以 function 关键字开头（排除 functionCall() 这种普通调用）。"""
    if not text.startswith("function"):
        return False
    rest = text[len("function") :]
    return bool(rest) and (rest[0].isspace() or rest[0] in "(*")


def _function_invocation(script: str, argument_literal: str | None) -> str | None:
    """把函数 / 箭头形态脚本包成立即调用；不是函数形态时返回 None。

    T10/F2：Runtime.evaluate 对 () => {...} 只求值得到函数对象，不会调用它，
    返回值与副作用都会丢。这里识别三类函数形态（允许前置注释）：

    - function ... / async function ... / async (...) => ... / async x => ...；
    - 括号包裹的完整表达式（(...) => ...，或 (function(){...}) / ((x) => x)）：
      尾随 => 时直接调用，其余用 typeof 运行时判定再决定是否调用，避免把
      (1 + 2) 这类普通表达式误当函数；
    - 无括号单参箭头：x => ...。

    已经是 IIFE（(() => 1)()）或普通表达式 / 语句块的一律返回 None（原样下发）。
    argument_literal 为 None 表示无参调用，否则把 JS 字面量作为唯一实参传入。
    """
    text = _skip_leading_noise(str(script))
    if not text:
        return None
    call_arguments = "" if argument_literal is None else argument_literal

    def _call() -> str:
        return f"({script})({call_arguments})"

    if _starts_with_function_keyword(text):
        return _call()
    if text.startswith("async"):
        rest = _skip_leading_noise(text[len("async") :])
        if _starts_with_function_keyword(rest) or rest.startswith("("):
            return _call()
        if _BARE_ARROW_RE.match(rest):
            return _call()
        return None
    if _BARE_ARROW_RE.match(text):
        return _call()
    if not text.startswith("("):
        return None
    end = _matching_paren(text)
    if end is None:
        return None
    tail = _skip_leading_noise(text[end + 1 :])
    if tail.startswith("=>"):
        return _call()
    if tail and not tail.startswith(";"):
        return None
    # 配对括号后已经结束：可能是 (function(){...}) / ((x) => x)，也可能只是
    # (1 + 2)。用 typeof 运行时判定，是函数才调用（普通表达式原样返回）。
    return (
        "(() => { const __value = ("
        + script
        + "); "
        + 'return typeof __value === "function" ? __value('
        + call_arguments
        + ") : __value; })()"
    )


def build_evaluate_expression(js: str, arg: dict[str, Any] | None = None) -> str:
    """按计划书 §4.3 + T10/F2 把 js 与 arg 拼成可直接下发的 Runtime.evaluate 表达式。

    - 函数 / 箭头 / function 形态：(js)(literal)；arg 为空时 (js)()；
    - 括号包裹的完整表达式：typeof 运行时判定后再调用（见 _function_invocation）；
    - 其余语句形态：(() => { const __arg = literal; js })()（自带 return 才有返回值）；
    - arg 为空且不是函数形态：原样下发（IIFE / 普通表达式 / 语句块零改动）。
    """
    expression = str(js)
    if arg is None:
        invoked = _function_invocation(expression, None)
        return expression if invoked is None else invoked
    literal = serialize_evaluate_arg(arg)
    invoked = _function_invocation(expression, literal)
    if invoked is not None:
        return invoked
    return f"(() => {{ const __arg = {literal}; {expression} }})()"


def _exception_text(details: Any) -> str:
    """把 Runtime.evaluate 的 ExceptionDetails 压成一行可读文本。"""
    text = str(getattr(details, "text", "") or "脚本执行异常")
    exception = getattr(details, "exception", None)
    description = getattr(exception, "description", None)
    if description:
        return f"{text}: {description}"
    return text


def _coerce_unserializable(value: Any) -> Any:
    """把 RemoteObject.unserializableValue（NaN / Infinity / -0）还原成 Python 值。"""
    text = str(value)
    if text == "NaN":
        return float("nan")
    if text in {"Infinity", "-Infinity"}:
        return float(text)
    if text == "-0":
        return -0.0
    return text


def _remote_object_value(remote_object: Any) -> Any:
    """返回 returnByValue 结果里的 Python 值（undefined / null 都归一成 None）。"""
    if remote_object is None:
        return None
    value = getattr(remote_object, "value", None)
    if value is not None:
        return value
    unserializable = getattr(remote_object, "unserializable_value", None)
    if unserializable is not None:
        return _coerce_unserializable(unserializable)
    return None


def _lifecycle_name(state: str) -> str:
    """把 §4.1 的 state 归一化成 Page.lifecycleEvent 的 name；非法值抛 DriverError。"""
    normalized = str(state or "").strip().lower()
    name = _LIFECYCLE_BY_STATE.get(normalized)
    if name is None:
        allowed = ", ".join(sorted(_LIFECYCLE_BY_STATE))
        raise DriverError(
            DriverErrorKind.WAIT,
            f"不支持的加载状态: {state!r}",
            f"可选值: {allowed}",
            backend=BACKEND_NAME,
        )
    return name


def _timeout_seconds(timeout_ms: int | None, default_ms: int) -> float:
    """毫秒超时归一化成秒；None 用调用方默认值，负数按 0 处理。"""
    value = default_ms if timeout_ms is None else timeout_ms
    try:
        millis = float(value)
    except (TypeError, ValueError) as exc:
        raise DriverError(
            DriverErrorKind.WAIT,
            f"超时必须是数字（毫秒），实际为 {value!r}",
            backend=BACKEND_NAME,
            cause=exc,
        ) from exc
    return max(millis, 0.0) / 1000.0


def _accept_language(locale: str) -> str:
    """Accept-Language 期望头：zh 系列用与 Playwright 相同的长列表，其他 locale 按主语言展开。"""
    text = str(locale or "").strip() or "zh-CN"
    if text.lower().startswith("zh"):
        return _ACCEPT_LANGUAGE
    primary = text.split("-")[0]
    return text if primary == text else f"{text},{primary};q=0.9"


def _accept_language_override(locale: str) -> str:
    """CDP acceptLanguage 输入：期望头去掉 q 参数后的语言列表（T13/H2）。

    Chrome 会把 "zh-CN,zh,en-US,en" 规范成
    "zh-CN,zh;q=0.9,en-US;q=0.8,en;q=0.7"（即 _accept_language 的结果），
    这正是真机抓包里 nodriver 必须与 Playwright 一致的那行头。
    """
    text = str(locale or "").strip() or "zh-CN"
    if text.lower().startswith("zh"):
        return _ACCEPT_LANGUAGE_OVERRIDE
    return ",".join(item.split(";")[0] for item in _accept_language(text).split(","))


class _EmulationTargets(NamedTuple):
    """一次页面仿真的目标值（等价 Playwright new_context 的 viewport / UA / 触摸参数）。"""

    width: int | None
    height: int | None
    device_scale_factor: float
    is_mobile: bool
    has_touch: bool
    user_agent: str | None


def _positive_int(value: Any) -> int | None:
    """把设备记录里的数值字段归一成正整数；非法 / 非正值返回 None。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number <= 0:
        return None
    return int(number)


def _positive_float(value: Any) -> float | None:
    """把设备记录里的数值字段归一成正浮点；非法 / 非正值返回 None。"""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    return number if number > 0 else None


def _record_user_agent(options: LaunchOptions) -> str | None:
    """UA 取显式 options.user_agent 优先，其次 device_record.userAgent。"""
    if options.user_agent:
        return options.user_agent
    record = options.device_record or {}
    text = str(record.get("userAgent") or "").strip()
    return text or None


_CHROME_VERSION_RE: Final = re.compile("Chrome/([0-9][0-9.]*)")
_ANDROID_VERSION_RE: Final = re.compile("Android ([0-9][0-9._]*)")
_IOS_VERSION_RE: Final = re.compile("OS ([0-9]+)[._]([0-9]+)")
_ANDROID_MODEL_RE: Final = re.compile("Android [^;]*; ([^)]*)")
#: 分号段里不是机型的已知 OS / 渠道标记：华为/荣耀 UA 会在机型前多一个 HarmonyOS
#: （缺陷 B，计划书 §4.5）；其余是各平台 UA 里可能出现在机型位的 OS 名与 wv 标记。
_UA_MODEL_NOISE_TOKENS: Final = frozenset(
    {"harmonyos", "android", "linux", "ios", "macos", "windows", "wv", "mobile"}
)


def _chrome_version_from_ua(user_agent: str) -> str | None:
    """从设备 UA 提取 Chrome 完整版本（Chrome/146.0.7680.178 -> 146.0.7680.178）。"""
    match = _CHROME_VERSION_RE.search(str(user_agent or ""))
    return match.group(1) if match else None


def _android_platform_version(user_agent: str) -> str:
    """Android 16 -> 16.0.0；缺失返回空串。"""
    match = _ANDROID_VERSION_RE.search(str(user_agent or ""))
    if not match:
        return ""
    parts = re.split("[._]", match.group(1))
    while len(parts) < 3:
        parts.append("0")
    return ".".join(parts[:3])


def _ios_platform_version(user_agent: str) -> str:
    """CPU iPhone OS 18_7 -> 18.7.0；缺失返回空串。"""
    match = _IOS_VERSION_RE.search(str(user_agent or ""))
    if not match:
        return ""
    return f"{match.group(1)}.{match.group(2)}.0"


def _ua_client_hint_platform(user_agent: str, record: dict[str, Any]) -> str:
    """UA-CH platform：Android / iOS / Linux / Windows / macOS。"""
    text = str(user_agent or "")
    if "Android" in text:
        return "Android"
    if "iPhone" in text or "iPad" in text:
        return "iOS"
    platform = str(record.get("platform") or "")
    if platform.startswith("Linux"):
        return "Linux"
    if platform.startswith("Win"):
        return "Windows"
    if platform.startswith("Mac"):
        return "macOS"
    return platform


def _ua_client_hint_model(user_agent: str) -> str:
    """Android UA 里的机型（Android 16; PLS120 Build/... -> PLS120）。

    缺陷 B（计划书 §4.5）：华为/荣耀 UA 在机型前多插一个 OS 名
    （Android 13; HarmonyOS; V2148A; HMSCore ...）。旧实现取第一个分号段，
    于是把 HarmonyOS 当机型发给 UA-CH，与 UA 自相矛盾。这里按分号切段，
    跳过已知 OS / 渠道标记，取第一个真实机型段。
    """
    text = str(user_agent or "")
    match = _ANDROID_MODEL_RE.search(text)
    if not match:
        return ""
    for raw in match.group(1).split(";"):
        candidate = raw.split(" Build")[0].strip()
        if not candidate or candidate.lower() in _UA_MODEL_NOISE_TOKENS:
            continue
        return candidate
    return ""


def _brand_versions(
    full_version: str,
) -> list[cdp.emulation.UserAgentBrandVersion]:
    """按 Chrome 的形状生成 brands（主版本对齐设备 UA）。"""
    major = full_version.split(".")[0]
    return [
        cdp.emulation.UserAgentBrandVersion(brand="Chromium", version=major),
        cdp.emulation.UserAgentBrandVersion(brand="Google Chrome", version=major),
        cdp.emulation.UserAgentBrandVersion(brand="Not.A/Brand", version="99"),
    ]


def _hint_brand_versions(items: Any) -> list[cdp.emulation.UserAgentBrandVersion]:
    """把 JS / CDP 返回的 [{brand,version}] 转成 UserAgentBrandVersion 列表。"""
    result: list[cdp.emulation.UserAgentBrandVersion] = []
    for item in items or []:
        if not isinstance(item, dict):
            continue
        brand = str(item.get("brand") or "")
        version = str(item.get("version") or "")
        if brand and version:
            result.append(
                cdp.emulation.UserAgentBrandVersion(brand=brand, version=version)
            )
    return result


def _build_user_agent_metadata(
    record: dict[str, Any],
    user_agent: str,
    *,
    mobile: bool,
    kernel_hints: dict[str, Any] | None,
) -> cdp.emulation.UserAgentMetadata | None:
    """构造 UA-CH metadata（T13/H1）。

    brands 主版本优先取设备 UA 里的 Chrome 版本（Android 微信 UA 带 Chrome/146），
    设备 UA 没有版本（iPhone 微信 / Safari UA）时用真实内核 UA-CH 兜底。

    缺陷 D（计划书 §4.5）：兜底**不保证** sec-ch-ua* 一定存在——兜底来源
    _read_kernel_client_hints() 在 about:blank 上读 high-entropy 值，那里
    isSecureContext=false，必然返回 None；此时 brands 为空 → 本函数返回 None →
    Chrome 静默不发 sec-ch-ua*。这正是期望行为：与真实 Safari 不发 UA-CH 一致，
    不要「修好」它，否则 iPhone 会开始发 platform="iOS" 的 Chromium Client Hints，
    比不发更可疑。
    """
    if not user_agent:
        return None
    hints = kernel_hints or {}
    full_version = _chrome_version_from_ua(user_agent)
    if full_version:
        brands = _brand_versions(full_version)
        full_version_list = [
            cdp.emulation.UserAgentBrandVersion(brand=item.brand, version=full_version)
            for item in brands
        ]
    else:
        brands = _hint_brand_versions(hints.get("brands"))
        full_version_list = _hint_brand_versions(hints.get("fullVersionList"))
        full_version = str(hints.get("fullVersion") or "")
        if not full_version and full_version_list:
            full_version = full_version_list[0].version
        if not brands and full_version_list:
            brands = full_version_list
    if not brands:
        return None
    platform = _ua_client_hint_platform(user_agent, record)
    platform_version = (
        _android_platform_version(user_agent)
        or _ios_platform_version(user_agent)
        or str(hints.get("platformVersion") or "")
    )
    architecture = str(hints.get("architecture") or ("arm" if mobile else "x86"))
    return cdp.emulation.UserAgentMetadata(
        platform=platform,
        platform_version=platform_version,
        architecture=architecture,
        model=_ua_client_hint_model(user_agent) or str(hints.get("model") or ""),
        mobile=bool(mobile),
        brands=brands,
        full_version_list=full_version_list,
        full_version=full_version or None,
        bitness=str(hints.get("bitness") or "64"),
        wow64=False,
    )


def _resolve_emulation(options: LaunchOptions) -> _EmulationTargets | None:
    """从 device_record 派生仿真参数（T10/F1；规则对齐 playwright_backend）。

    - 显式 options.viewport 优先：width / height / device_scale_factor / is_mobile /
      has_touch 全部取自 Viewport；
    - 否则用 device_record 的 width / height / pixelRatio，缺字段回落到 Playwright
      后端的默认值 393x873@3.0；is_mobile 与 Playwright 一致（Chromium + Android UA），
      has_touch 与 Playwright 一致固定 True；
    - device_record 与 viewport 都没有时不做布局 / 触摸仿真（保持无设备场景的旧行为），
      但显式 UA 仍会下发。
    """
    user_agent = _record_user_agent(options)
    viewport = options.viewport
    if viewport is not None:
        return _EmulationTargets(
            width=int(viewport.width),
            height=int(viewport.height),
            device_scale_factor=float(viewport.device_scale_factor),
            is_mobile=bool(viewport.is_mobile),
            has_touch=bool(viewport.has_touch),
            user_agent=user_agent,
        )
    record = options.device_record
    if not record:
        if not user_agent:
            return None
        return _EmulationTargets(
            width=None,
            height=None,
            device_scale_factor=1.0,
            is_mobile=False,
            has_touch=False,
            user_agent=user_agent,
        )
    width = _positive_int(record.get("width")) or _DEFAULT_DEVICE_WIDTH
    height = _positive_int(record.get("height")) or _DEFAULT_DEVICE_HEIGHT
    ratio = _positive_float(record.get("pixelRatio")) or _DEFAULT_PIXEL_RATIO
    return _EmulationTargets(
        width=width,
        height=height,
        device_scale_factor=ratio,
        is_mobile="Android" in (user_agent or ""),
        has_touch=True,
        user_agent=user_agent,
    )


def _screen_orientation(
    *, mobile: bool, landscape: bool
) -> cdp.emulation.ScreenOrientation:
    """按视口宽高判定屏幕方向（缺陷 C，计划书 §4.5）。

    旧实现对非移动端一律返回 landscapePrimary：iPhone / 桌面竖屏视口
    （width < height）会被标成横屏，与 JS 侧 screen.orientation / matchMedia 的
    portrait 判定互相矛盾。现在方向只由 landscape 决定，angle 沿用
    Playwright setDeviceMetricsOverride 的口径（只有移动端横屏给 90）。
    """
    if landscape:
        return cdp.emulation.ScreenOrientation(
            type_="landscapePrimary", angle=90 if mobile else 0
        )
    return cdp.emulation.ScreenOrientation(type_="portraitPrimary", angle=0)


def _parse_proxy(proxy: str) -> tuple[str, str, int]:
    """按项目统一口径解析代理（支持裸 ip:port，按 configs.DEFAULT_PROXY_SCHEME 补全）。

    延迟 import libs.kunkun_engine.proxy：驱动层模块顶层保持轻量（不拉 httpx /
    chardet / 引擎 spec），只有在真正配置了代理的启动路径上才加载。
    """
    from libs.kunkun_engine.proxy import parse_proxy_server

    try:
        scheme, host, port, _server = parse_proxy_server(proxy)
    except (TypeError, ValueError) as exc:
        raise DriverError.launch(
            f"代理地址解析失败: {proxy!r}（{exc}）",
            "代理应为 ip:port 或 scheme://[user:pass@]host:port",
            backend=BACKEND_NAME,
            cause=exc,
        ) from exc
    if not scheme or not host or not port:
        raise DriverError.launch(
            f"代理地址不完整: {proxy!r}",
            "代理必须包含主机与端口（例如 socks5://1.2.3.4:1080）",
            backend=BACKEND_NAME,
        )
    return scheme, host, int(port)


def _decode_credential(value: str) -> str:
    """把代理 URL 里的凭据解码成明文（幂等，T15/B2）。

    ProxyForwarder 直接对 self.username / self.password 做 base64 / SOCKS5 认证，
    不会自行 unquote；URL 里只应编码一次。这里把可能被多重编码的凭据还原成明文：
    p@ss / p%40ss / p%2540ss 三种输入都得到 p@ss，避免二次编码成 p%2540ss 导致 407。
    """
    text = str(value or "")
    for _ in range(4):
        decoded = unquote(text)
        if decoded == text:
            break
        text = decoded
    return text


def _proxy_credentials(proxy: str) -> tuple[str, str, int, str, str]:
    """解析代理为 (scheme, host, port, username, password)；用户名口令是解码后的明文。"""
    scheme, host, port = _parse_proxy(proxy)
    text = str(proxy or "").strip()
    candidate = text if "://" in text else f"{scheme}://{text}"
    parsed = urlsplit(candidate)
    return (
        scheme,
        host,
        port,
        _decode_credential(parsed.username or ""),
        _decode_credential(parsed.password or ""),
    )


def _proxy_with_credentials(
    scheme: str, host: str, port: int, username: str, password: str
) -> str:
    """把凭据百分号编码后拼回代理 URL（交给 ProxyForwarder 解析）。"""
    userinfo = f"{quote(username, safe='')}:{quote(password, safe='')}@"
    return urlunsplit((scheme, f"{userinfo}{host}:{port}", "", "", ""))


def _proxy_server_argument(proxy: str) -> str:
    """把 proxy 转成 --proxy-server 参数（不含凭据；带认证代理必须先走本地转发器）。"""
    scheme, host, port, username, password = _proxy_credentials(proxy)
    if username or password:
        raise DriverError.launch(
            "带认证的代理不能直接写进 --proxy-server",
            "nodriver 后端会先启动本地转发器；若此处被调用说明认证代理分支未生效",
            backend=BACKEND_NAME,
        )
    return f"{scheme}://{host}:{port}"


def _auth_proxy_target_error(
    url: str, proxy: str | None, *, stage: str
) -> DriverError | None:
    """带认证代理 + http:// 目标：ProxyForwarder 只实现 CONNECT，必须显式拒绝（T15/B2）。

    绝不允许静默失败或退回直连：http absolute-form 转发未实现，直接给明确 hint。
    """
    if not proxy or not str(url or "").strip().lower().startswith("http://"):
        return None
    try:
        _scheme, _host, _port, username, password = _proxy_credentials(proxy)
    except DriverError:
        return None
    if not (username or password):
        return None
    factory = DriverError.launch if stage == "launch" else DriverError.navigate
    return factory(
        f"带认证代理不支持 http:// 目标: {url}",
        "认证代理目前只支持 HTTPS 目标（ProxyForwarder 仅实现 CONNECT）；"
        "请改用 https:// 目标，或切到 playwright 后端",
        backend=BACKEND_NAME,
    )


async def _start_proxy_forwarder(proxy: str) -> tuple[Any, str]:
    """为带认证代理启动 nodriver 本地转发器，返回 (forwarder, 本地 --proxy-server 地址)。

    T13/B2：Chrome 的 --proxy-server 不支持内联 user:pass；nodriver 的 ProxyForwarder
    在本地监听一个无认证代理，转发时向上游补 Proxy-Authorization / SOCKS5 认证。
    技术上不支持的协议组合直接抛 DriverError(launch)，绝不静默剥离凭据后出网。
    """
    scheme, host, port, username, password = _proxy_credentials(proxy)
    if scheme not in _AUTH_PROXY_SCHEMES:
        raise DriverError.launch(
            f"nodriver 后端不支持带认证的 {scheme} 代理",
            "带认证代理目前支持 http/https/socks5；socks4/socks4a 请改用 playwright 后端",
            backend=BACKEND_NAME,
        )
    from nodriver.core.util import ProxyForwarder

    upstream = _proxy_with_credentials(scheme, host, port, username, password)
    try:
        forwarder = ProxyForwarder(upstream)
    except Exception as exc:
        raise DriverError.launch(
            f"启动带认证代理的本地转发器失败: {exc}",
            "确认代理协议与凭据格式（user:pass@host:port）",
            backend=BACKEND_NAME,
            cause=exc,
        ) from exc
    # ProxyForwarder 用 urlparse 的原始（百分号编码）凭据做 base64 / SOCKS5 认证，
    # 这里用解码后的明文覆盖，保证全链只编码一次、上游收到解码后的 user:pass（T15/B2）。
    if username or password:
        forwarder.username = username
        forwarder.password = password
    local = getattr(forwarder, "proxy_server", None)
    if not local:
        raise DriverError.launch(
            "代理转发器没有返回本地监听地址",
            "确认 nodriver 版本支持 ProxyForwarder（nodriver>=0.50,<0.51）",
            backend=BACKEND_NAME,
        )
    # ProxyForwarder.__init__ 用 asyncio.ensure_future(self.listen()) 异步起监听
    for _ in range(200):
        if getattr(forwarder, "server", None) is not None:
            break
        await asyncio.sleep(0.01)
    if getattr(forwarder, "server", None) is None:
        raise DriverError.launch(
            "代理转发器监听超时",
            "确认本地 127.0.0.1 临时端口可绑定",
            backend=BACKEND_NAME,
        )
    logger.warning(
        "nodriver 后端检测到带认证代理（scheme=%s host=%s:%s），已启动本地转发器 %s；"
        "浏览器侧不会接触明文凭据",
        scheme,
        host,
        port,
        local,
    )
    return forwarder, str(local)


async def _stop_proxy_forwarder(forwarder: Any) -> None:
    """关闭带认证代理的本地转发器（close() 收尾）。"""
    server = getattr(forwarder, "server", None)
    if server is None:
        return
    try:
        server.close()
        await server.wait_closed()
    except Exception as exc:  # noqa: BLE001 - 收尾阶段失败只记日志
        logger.debug("关闭代理转发器失败（忽略）: %s", exc)


def _resolve_browser_executable() -> str | None:
    """解析本机 Chrome / Chromium 可执行文件；解析不到时交给 nodriver 自动发现。"""
    try:
        path = resolve_chrome_path()
    except Exception as exc:  # noqa: BLE001 - 路径解析失败不应阻断启动
        logger.debug("resolve_chrome_path() 失败，交给 nodriver 自动发现: %s", exc)
        return None
    return str(path) if path else None


def _resolve_profile_dir(user_data_dir: str | None) -> tuple[str, bool]:
    """返回 (profile 目录, 是否由本后端创建——close() 时需要清理)。"""
    if user_data_dir:
        return str(user_data_dir), False
    return tempfile.mkdtemp(prefix="kunkun-nodriver-profile-"), True


def _chromium_launch_args(options: LaunchOptions) -> list[str]:
    """Chromium 启动参数：与 playwright_backend._chromium_launch_kwargs 的 args 逐项一致。

    T13/B1：nodriver 曾只传 browser_args，真机 ps 证实缺 --ignore-certificate-errors /
    --disable-blink-features=AutomationControlled / --disable-web-security /
    --no-sandbox / --allow-running-insecure-content / Ruln.chromium_webrtc_args()，
    导致 MITM 代理 TLS 失败、WebRTC 直连泄漏与跨域 iframe 兼容性回退。
    """
    from libs import Ruln

    return [
        *_CHROMIUM_BASE_ARGS,
        *Ruln.chromium_webrtc_args(),
        *_CHROMIUM_EXTRA_ARGS,
        *_NODRIVER_ONLY_ARGS,
        *options.browser_args,
    ]


def _build_browser_config(
    options: LaunchOptions, profile_dir: str, *, proxy_server: str | None = None
) -> nodriver.Config:
    """把 LaunchOptions 映射成 nodriver Config（计划书 §4.2；args 对齐 Playwright）。

    proxy_server 由 launch() 解析：无认证代理直接 scheme://host:port，带认证代理是
    ProxyForwarder 的本地监听地址（T13/B2）。
    """
    browser_args = _chromium_launch_args(options)
    if proxy_server:
        browser_args.append(f"--proxy-server={proxy_server}")
    return nodriver.Config(
        user_data_dir=profile_dir,
        headless=bool(options.headless),
        browser_executable_path=_resolve_browser_executable(),
        browser_args=browser_args,
        lang=options.locale,
    )


async def _start_browser(config: nodriver.Config) -> Any:
    """启动浏览器；单测 monkeypatch 本函数注入 fake CDP 传输，不依赖真实 Chrome。"""
    return await nodriver.start(config)


def _iter_frame_tree(tree: Any) -> Iterator[Any]:
    """深度优先遍历 FrameTree，产出每个子帧的 cdp.page.Frame。"""
    for child_tree in getattr(tree, "child_frames", None) or []:
        frame = getattr(child_tree, "frame", None)
        if frame is not None:
            yield frame
        yield from _iter_frame_tree(child_tree)


def _is_cross_origin_frame(frame_origin: str, main_origin: str) -> bool:
    """判断子帧是否真正的跨域帧（T10/F3）。

    CDP 的 Page.getFrameTree 对 about:srcdoc / about:blank 帧报告的
    securityOrigin 是 '://'（继承父帧的占位值，实测），按「字符串不同即跨域」
    会把这类实际同源、可求值的帧丢掉，验证码挂在 srcdoc iframe 时整段跳过。
    这里只在「子帧有独立 securityOrigin（非空 / 非 '://' / 非 'null'）且与主帧
    不同」时才判定跨域；主帧自身没有有效 origin 时一律按同源处理。
    """
    origin = str(frame_origin or "").strip().lower()
    if not origin or origin in _INHERITED_FRAME_ORIGINS:
        return False
    main = str(main_origin or "").strip().lower()
    if not main or main in _INHERITED_FRAME_ORIGINS:
        return False
    return origin != main


def _decode_base64_image(payload: Any) -> bytes:
    """把 Page.captureScreenshot 的 base64 结果解码成 bytes。"""
    if isinstance(payload, (bytes, bytearray)):
        return bytes(payload)
    text = "".join(str(payload or "").split())
    if not text:
        raise DriverError.screenshot(
            "截图接口返回空数据",
            "确认页面已经渲染完成（about:blank 也会返回空白图）",
            backend=BACKEND_NAME,
        )
    try:
        return base64.b64decode(text, validate=True)
    except ValueError as exc:
        raise DriverError.screenshot(
            f"截图数据不是合法的 base64: {exc}",
            "确认 Page.captureScreenshot 返回的是 base64 字符串",
            backend=BACKEND_NAME,
            cause=exc,
        ) from exc


def _downscale_to_css_pixels(
    data: bytes,
    *,
    ratio: float,
    image_format: str,
    quality: int | None,
) -> bytes:
    """按 devicePixelRatio 把设备像素截图降采样成 CSS 像素（scale="css"）。

    Pillow 按需 import：只有显式要求 CSS 像素时才需要它，避免把 PIL 变成后端模块
    的 import 期硬依赖（打包时也更可控）。
    """
    try:
        from PIL import Image
    except ImportError as exc:  # pragma: no cover - Pillow 是本项目直接依赖
        raise DriverError.screenshot(
            "scale=css 需要 Pillow（PIL）依赖",
            "确认已执行 uv sync（pillow>=12）",
            backend=BACKEND_NAME,
            cause=exc,
        ) from exc
    try:
        with Image.open(io.BytesIO(data)) as image:
            target_size = (
                max(round(image.width / ratio), 1),
                max(round(image.height / ratio), 1),
            )
            resampler = getattr(Image, "Resampling", Image).LANCZOS
            resized = image.resize(target_size, resampler)
            buffer = io.BytesIO()
            if image_format == "jpeg":
                resized.convert("RGB").save(
                    buffer,
                    format="JPEG",
                    quality=int(quality) if quality is not None else 90,
                )
            else:
                resized.save(buffer, format="PNG")
            return buffer.getvalue()
    except OSError as exc:
        raise DriverError.screenshot(
            f"按 CSS 像素缩放截图失败: {exc}",
            "确认截图数据是合法的 PNG / JPEG",
            backend=BACKEND_NAME,
            cause=exc,
        ) from exc


def _refreshes_frames(method: Any) -> Any:
    """在 DriverPage 异步原语入口与返回前按需刷新帧缓存（T13/B3 + T21）。

    帧事件（frameAttached/frameDetached/frameNavigated）、导航入口与 OOPIF target
    变化会把缓存置脏；未脏时入口/出口都跳过 Page.getFrameTree。真机验证
    frameAttached 在 evaluate 返回前已送达，因此「JS 动态插入 iframe → 立即 frames()」
    这条业务路径仍能拿到新帧；纯 asyncio.sleep 期间不刷新（t18 判 low 的既有窗口）。
    刷新失败只记 debug，不打断业务原语。
    """

    @functools.wraps(method)
    async def _wrapper(self: Any, *args: Any, **kwargs: Any) -> Any:
        await self._refresh_frames_quietly()
        try:
            return await method(self, *args, **kwargs)
        finally:
            await self._refresh_frames_quietly()

    return _wrapper


class NodriverFrame:
    """DriverFrame 的 nodriver 实现：绑定 (page, frame_id)。

    url 是同步 property，因此帧树刷新时把 url 快照进对象（contract.py 要求 frames()
    为同步方法，不能现场 await getFrameTree）。跨域帧保留为占位（url 可读、索引与
    DOM / Playwright 对齐），evaluate 抛 DriverError(evaluate)（计划书 §4.6 降级，
    T13/B3）。
    """

    __slots__ = ("_cross_origin", "_frame_id", "_page", "_url")

    def __init__(
        self,
        page: NodriverPage,
        frame_id: str,
        url: str,
        *,
        cross_origin: bool = False,
    ) -> None:
        self._page = page
        self._frame_id = str(frame_id)
        self._url = str(url or "")
        self._cross_origin = bool(cross_origin)

    @property
    def frame_id(self) -> str:
        """该帧的 CDP frameId（供日志与断言使用，不属于契约）。"""
        return self._frame_id

    @property
    def cross_origin(self) -> bool:
        """是否是跨域占位帧（不属于契约，供诊断与断言）。"""
        return self._cross_origin

    @property
    def url(self) -> str:
        """该帧的 URL（跨域占位帧同样返回已知 URL，保证索引对齐）。"""
        return self._url

    async def evaluate(self, js: str, arg: dict[str, Any] | None = None) -> Any:
        """在该帧的 executionContext 内执行脚本（跨域占位帧抛 DriverError 降级）。"""
        if self._cross_origin:
            logger.debug(
                "跨域帧求值降级：frame_id=%s url=%s（计划书 §4.6）",
                self._frame_id,
                self._url,
            )
            raise DriverError.evaluate(
                f"跨域帧不可求值（frame_id={self._frame_id}）",
                "计划书 §4.6：跨域帧保留占位以保证索引对齐，evaluate 降级；"
                "请在主帧 / 同源帧内执行脚本",
                backend=BACKEND_NAME,
            )
        expression = build_evaluate_expression(js, arg)
        return await self._page._evaluate_in_frame(self._frame_id, expression)

    def __repr__(self) -> str:
        return (
            f"<NodriverFrame {self._frame_id} url={self._url!r}"
            f" cross_origin={self._cross_origin}>"
        )


class NodriverPage:
    """DriverPage 的 nodriver 实现（一个 nodriver Tab + 帧缓存 + 事件绑定）。"""

    def __init__(
        self,
        context: NodriverContext,
        tab: Any,
        options: LaunchOptions,
        scripts: list[str] | None = None,
    ) -> None:
        self._context = context
        self._tab = tab
        self._options = options
        self._closed = False
        self._page_enabled = False
        self._runtime_enabled = False
        self._handlers_installed = False
        self._scripts: list[str] = list(scripts or ())
        self._script_ids: list[str] = []
        self._frames: list[NodriverFrame] = []
        self._frame_urls: dict[str, str] = {}
        self._main_frame: NodriverFrame | None = None
        self._contexts: dict[str, int] = {}
        self._contexts_signal = asyncio.Event()
        self._lifecycle_events: list[tuple[str, str]] = []
        self._lifecycle_signal = asyncio.Event()
        self._navigation_timeout_ms = int(options.timeout_ms)
        self._fallback_url = ""
        self._last_mouse = (0.0, 0.0)
        # T15/B1：跨站 OOPIF 是独立 target，不在 Page.getFrameTree 里，单独跟踪。
        self._oopif_info: dict[str, dict[str, str]] = {}
        self._frame_parents: dict[str, str] = {}
        self._frame_order: dict[str, int] = {}
        self._frame_seq = 0
        self._target_discovery_enabled = False
        # T17：OOPIF 占位需要按当前文档重建；该标记表示「下一次刷新要枚举 targets」。
        self._oopif_probe = False
        # T21：帧缓存按需刷新——只有帧事件/导航/目标变化才置脏，原语入口/出口仅在脏时拉取。
        self._frames_dirty = True

    # -- 构造 ---------------------------------------------------------------

    @classmethod
    async def create(
        cls,
        context: NodriverContext,
        tab: Any,
        options: LaunchOptions,
        scripts: list[str],
    ) -> NodriverPage:
        """创建页面包装并完成 bootstrap：事件订阅 -> 注入 -> 仿真 -> reload -> 帧缓存。"""
        page = cls(context, tab, options, scripts)
        await page._bootstrap()
        return page

    async def _bootstrap(self) -> None:
        self._install_event_handlers()
        await self._ensure_page_enabled()
        await self._ensure_runtime()
        # T15/B1：先打开 iframe target 发现，才能跟踪跨站 OOPIF（不阻塞后续步骤）
        await self._enable_target_discovery()
        for script in list(self._scripts):
            await self._install_init_script(script)
        await self._apply_emulation()
        await self._reload_once()
        await self._refresh_frames()

    # -- 基本属性 -----------------------------------------------------------

    @property
    def url(self) -> str:
        """当前页面 URL（优先 target.url；about:blank 用最近一次导航地址兜底）。"""
        target = getattr(self._tab, "target", None)
        url = getattr(target, "url", "") if target is not None else ""
        text = str(url or "")
        if text and text != "about:blank":
            return text
        # target.url 可能因未开启 auto_attach 而停留在 about:blank：优先用帧树里的
        # 主帧 URL（导航后已刷新，能反映重定向后的最终地址），再退回导航请求地址。
        if self._main_frame is not None:
            frame_url = self._main_frame.url
            if frame_url and frame_url != "about:blank":
                return frame_url
        if self._fallback_url:
            return self._fallback_url
        return text

    def frames(self) -> list[NodriverFrame]:
        """返回帧缓存的副本（同步方法）。

        T13/B3 + T15/B1：列表包含全部子帧（同站跨域帧与跨站 OOPIF 都保留为占位，
        顺序与 DOM / Playwright 的 frames 一致，业务 frames()[index + 1] 映射不漂移）；
        缓存由 DriverPage 每个异步原语的入口与返回前自动刷新，动态插入的 iframe 也能
        在操作结束后立即看到。跨站 OOPIF 不在 Page.getFrameTree 里，由 iframe target
        事件跟踪后合并；其 evaluate 抛 DriverError（§4.6 降级）。
        """
        return list(self._frames)

    @property
    def main_frame(self) -> NodriverFrame:
        """主帧（帧缓存第一项）。"""
        if self._main_frame is None:
            raise DriverError(
                DriverErrorKind.EVALUATE,
                "主帧尚未就绪",
                "页面创建失败或帧缓存为空；确认 new_page() 成功返回",
                backend=BACKEND_NAME,
            )
        return self._main_frame

    # -- 导航 ---------------------------------------------------------------

    async def navigate(
        self,
        url: str,
        wait_until: str = "domcontentloaded",
        timeout_ms: int | None = None,
    ) -> None:
        """导航到 url，并等待 wait_until 对应的 Page.lifecycleEvent（超时抛 navigate 错误）。"""
        self._require_open()
        target_error = _auth_proxy_target_error(
            str(url), self._options.proxy, stage="navigate"
        )
        if target_error is not None:
            raise target_error
        # T17：主动导航入口先清空旧 OOPIF 占位，刷新时按 target 列表重建。
        self._oopif_info.clear()
        self._oopif_probe = True
        self._mark_frames_dirty()
        lifecycle = _lifecycle_name(wait_until)
        timeout_s = _timeout_seconds(timeout_ms, self._navigation_timeout_ms)
        await self._ensure_page_enabled()
        await self._ensure_runtime()
        self._lifecycle_events.clear()
        try:
            result = await self._tab.send(cdp.page.navigate(str(url)))
        except Exception as exc:
            raise DriverError.navigate(
                f"导航失败: {exc}",
                "检查目标地址、代理与网络连通性",
                backend=BACKEND_NAME,
                cause=exc,
            ) from exc
        _frame_id, _loader_id, error_text, _is_download = self._unpack_navigate_result(
            result
        )
        if error_text:
            raise DriverError.navigate(
                f"导航到 {url} 失败: {error_text}",
                "检查目标地址是否可解析 / 可连接",
                backend=BACKEND_NAME,
            )
        self._fallback_url = str(url)
        await self._await_lifecycle_or_readiness(
            lifecycle,
            timeout_s,
            action="导航",
            kind=DriverErrorKind.NAVIGATE,
        )
        await self._refresh_frames()

    @_refreshes_frames
    async def wait_for_load_state(
        self,
        state: str = "load",
        timeout_ms: int | None = None,
    ) -> None:
        """等待加载状态：先查 document.readyState 快路径，再等 Page.lifecycleEvent。"""
        self._require_open()
        lifecycle = _lifecycle_name(state)
        timeout_s = _timeout_seconds(timeout_ms, self._navigation_timeout_ms)
        await self._ensure_page_enabled()
        await self._ensure_runtime()
        if not await self._readiness_satisfied(lifecycle):
            await self._await_lifecycle_or_readiness(
                lifecycle,
                timeout_s,
                action=f"等待加载状态 {state}",
                kind=DriverErrorKind.WAIT,
            )
        await self._refresh_frames()

    # -- 脚本 ---------------------------------------------------------------

    @_refreshes_frames
    async def evaluate(self, js: str, arg: dict[str, Any] | None = None) -> Any:
        """在主帧内执行脚本（委托 main_frame.evaluate，保持与帧级同一套语义）。"""
        self._require_open()
        return await self.main_frame.evaluate(js, arg)

    async def _evaluate_in_frame(self, frame_id: str, expression: str) -> Any:
        """在指定 frame 的 executionContext 里下发 Runtime.evaluate(returnByValue)。"""
        self._require_open()
        self._require_live_frame(frame_id)
        context_id = await self._frame_context_id(frame_id)
        try:
            result = await self._tab.send(
                cdp.runtime.evaluate(
                    expression=expression,
                    context_id=cdp.runtime.ExecutionContextId(context_id),
                    return_by_value=True,
                    await_promise=True,
                    user_gesture=True,
                    allow_unsafe_eval_blocked_by_csp=True,
                )
            )
        except Exception as exc:
            raise DriverError.evaluate(
                f"执行脚本失败: {exc}",
                "检查页面是否仍在加载，或帧是否已被销毁",
                backend=BACKEND_NAME,
                cause=exc,
            ) from exc
        remote_object, exception_details = self._unpack_evaluate_result(result)
        if exception_details is not None:
            raise DriverError.evaluate(
                f"脚本执行异常: {_exception_text(exception_details)}",
                "检查脚本语法与页面上下文（跨域帧不可访问）",
                backend=BACKEND_NAME,
            )
        return _remote_object_value(remote_object)

    # -- 截图 ---------------------------------------------------------------

    @_refreshes_frames
    async def screenshot(
        self,
        path: str | None = None,
        type: str = "png",
        quality: int | None = None,
        full_page: bool = False,
        scale: str = "device",
    ) -> bytes:
        """截图并返回 bytes；path 非空时同时落盘。

        scale="device"（默认）返回设备像素图；scale="css" 按真实
        window.devicePixelRatio 降采样，使图片像素宽高等于 CSS 视口宽高（业务侧
        captcha_solver / simulateHuman 硬传 scale="css"，避免高 DPR 下坐标偏移）。
        quality 仅 jpeg 生效。
        """
        self._require_open()
        scale_name = str(scale or "device").strip().lower()
        if scale_name not in _ALLOWED_SCALES:
            raise DriverError.screenshot(
                f"不支持的截图 scale: {scale!r}",
                "可选值: device, css",
                backend=BACKEND_NAME,
            )
        image_format = (
            "jpeg" if str(type or "png").strip().lower() in {"jpeg", "jpg"} else "png"
        )
        params: dict[str, Any] = {
            "format_": image_format,
            "capture_beyond_viewport": bool(full_page),
        }
        if image_format == "jpeg" and quality is not None:
            params["quality"] = int(quality)
        elif quality is not None:
            logger.debug("screenshot: PNG 不支持 quality，已忽略 quality=%s", quality)
        try:
            payload = await self._tab.send(cdp.page.capture_screenshot(**params))
        except Exception as exc:
            raise DriverError.screenshot(
                f"截图失败: {exc}",
                "确认页面已经完成渲染，且浏览器进程仍在运行",
                backend=BACKEND_NAME,
                cause=exc,
            ) from exc
        data = _decode_base64_image(payload)
        if scale_name == "css":
            ratio = await self._device_pixel_ratio()
            if ratio > 0 and abs(ratio - 1.0) > 0.01:
                data = _downscale_to_css_pixels(
                    data,
                    ratio=ratio,
                    image_format=image_format,
                    quality=quality,
                )
        if path:
            target = Path(str(path))
            try:
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(data)
            except OSError as exc:
                raise DriverError.screenshot(
                    f"截图落盘失败: {exc}",
                    "检查截图目录是否存在且可写",
                    backend=BACKEND_NAME,
                    cause=exc,
                ) from exc
        return data

    async def _device_pixel_ratio(self) -> float:
        """读取真实 devicePixelRatio；读取失败时退回 LaunchOptions.viewport 的取值。"""
        value: Any = None
        try:
            value = await self.evaluate("window.devicePixelRatio")
        except DriverError:
            value = None
        try:
            ratio = float(value)
        except (TypeError, ValueError):
            ratio = 0.0
        if ratio > 0:
            return ratio
        viewport = self._options.viewport
        if viewport is not None:
            return float(viewport.device_scale_factor)
        return 1.0

    # -- 等待 ---------------------------------------------------------------

    @_refreshes_frames
    async def wait_for_selector(
        self,
        selector: str,
        state: str = "visible",
        timeout_ms: int | None = None,
    ) -> Any | None:
        """等待选择器状态（attached / visible / hidden）；返回后端元素句柄或 None。"""
        self._require_open()
        text = str(selector or "").strip()
        if not text:
            raise DriverError(
                DriverErrorKind.WAIT,
                "wait_for_selector 需要非空 selector",
                backend=BACKEND_NAME,
            )
        state_name = str(state or "visible").strip().lower()
        if state_name not in {"attached", "visible", "hidden"}:
            raise DriverError(
                DriverErrorKind.WAIT,
                f"不支持的等待状态: {state!r}",
                "可选值: attached, visible, hidden",
                backend=BACKEND_NAME,
            )
        timeout_s = _timeout_seconds(timeout_ms, self._navigation_timeout_ms)
        if state_name in {"attached", "visible"}:
            element = await self._wait_present(text, timeout_s)
            if state_name == "attached":
                return element
            await self._wait_visibility(text, visible=True, timeout_s=timeout_s)
            return element
        await self._wait_visibility(text, visible=False, timeout_s=timeout_s)
        return None

    @_refreshes_frames
    async def wait(self, ms: int) -> None:
        """短暂等待毫秒数（等价 Playwright wait_for_timeout）。"""
        await asyncio.sleep(_timeout_seconds(ms, 0))

    async def wait_body_visible(self, timeout_ms: int | None = None) -> None:
        """等待 body 可见；取代业务层唯一用到的 locator("body").wait_for。"""
        await self.wait_for_selector("body", state="visible", timeout_ms=timeout_ms)

    # -- 鼠标 / 触摸 / 键盘 -------------------------------------------------

    @_refreshes_frames
    async def mouse_move(self, x: float, y: float, steps: int = 1) -> None:
        """移动鼠标到 (x, y)，steps 控制插值步数（只派发 mouseMoved，不打扰按下状态）。"""
        self._require_open()
        count = max(int(steps or 1), 1)
        start_x, start_y = self._last_mouse
        target_x, target_y = float(x), float(y)
        for index in range(1, count + 1):
            ratio = index / count
            await self._dispatch_mouse(
                "mouseMoved",
                start_x + (target_x - start_x) * ratio,
                start_y + (target_y - start_y) * ratio,
            )
        self._last_mouse = (target_x, target_y)

    @_refreshes_frames
    async def mouse_click(
        self,
        x: float,
        y: float,
        *,
        button: str = "left",
        click_count: int = 1,
        delay_ms: int = 0,
    ) -> None:
        """在 (x, y) 单击 / 多击；delay_ms 为每次 mousedown 与 mouseup 之间的等待。"""
        self._require_open()
        button_name = str(button or "left").strip().lower()
        if button_name not in {"left", "right", "middle"}:
            raise DriverError.unsupported(
                f"不支持的鼠标按键: {button!r}",
                "可选值: left, right, middle",
                backend=BACKEND_NAME,
            )
        buttons_mask = {"left": 1, "right": 2, "middle": 4}[button_name]
        count = max(int(click_count or 1), 1)
        delay_s = _timeout_seconds(delay_ms, 0)
        target_x, target_y = float(x), float(y)
        await self.mouse_move(target_x, target_y)
        for index in range(count):
            await self._dispatch_mouse(
                "mousePressed",
                target_x,
                target_y,
                button=button_name,
                buttons=buttons_mask,
                click_count=index + 1,
            )
            if delay_s:
                await asyncio.sleep(delay_s)
            await self._dispatch_mouse(
                "mouseReleased",
                target_x,
                target_y,
                button=button_name,
                buttons=0,
                click_count=index + 1,
            )

    @_refreshes_frames
    async def touch_tap(self, x: float, y: float) -> None:
        """在 (x, y) 派发一次触摸点击（touchStart + touchEnd）。"""
        self._require_open()
        touch_point = cdp.input_.TouchPoint(x=float(x), y=float(y), id_=1.0)
        await self._dispatch_touch("touchStart", [touch_point])
        await self._dispatch_touch("touchEnd", [])

    @_refreshes_frames
    async def press(self, key: str) -> None:
        """按下并释放一个按键（Enter / Escape / Tab / 方向键 / 单字符键 / 组合键）。

        T13（低危 finding）：支持 Meta+A / Control+A / Shift+Enter 这类 CDP 组合键，
        组合键的 keyDown 不携带 text（避免 Ctrl+A 之类被插入字符），与 Playwright
        keyboard.press 的行为一致，auto_reply 恢复时不会再踩坑。
        """
        self._require_open()
        modifiers, base = _split_modifiers(key)
        spec = _key_spec(base)
        await self._dispatch_key(
            "keyDown", spec, modifiers=modifiers, text="" if modifiers else None
        )
        await self._dispatch_key("keyUp", spec, modifiers=modifiers, text="")

    @_refreshes_frames
    async def type_text(self, text: str, delay_ms: int = 0) -> None:
        """逐字符输入：keyDown（不带 text）+ char（带 text）+ keyUp 三连。

        ASCII 与中文（非 BMP 之外的常见字符）都通过 char 事件插入，避免 keyDown
        携带 text 时再发 char 造成同一字符插入两次；每个字符都是可信键盘事件，
        isTrusted=true（对应 Playwright keyboard.type 的 CDP 语义）。
        """
        self._require_open()
        content = str(text or "")
        if not content:
            return
        delay_s = _timeout_seconds(delay_ms, 0)
        for char in content:
            spec = _char_key_spec(char)
            await self._dispatch_key("keyDown", spec, text="")
            await self._dispatch_key("char", spec, text=char)
            await self._dispatch_key("keyUp", spec, text="")
            if delay_s:
                await asyncio.sleep(delay_s)

    @_refreshes_frames
    async def wheel(self, dx: float = 0, dy: float = 0) -> None:
        """在最近一次鼠标位置派发真实滚轮事件（Input.dispatchMouseEvent: mouseWheel）。"""
        self._require_open()
        await self._dispatch_wheel(float(dx), float(dy))

    # -- 人工暂停 / 关闭 ----------------------------------------------------

    async def pause(self) -> None:
        """nodriver 不支持人工介入暂停（§4.6）：记录告警并抛 unsupported。"""
        logger.warning(
            "nodriver 后端不支持 page.pause()（计划书 §4.6），录制/人工介入降级为 dwell "
            "等待；调用方应捕获 DriverError(kind=unsupported) 后继续"
        )
        raise DriverError.unsupported(
            "nodriver 不支持 page.pause()（人工介入）",
            "需要人工介入请使用 playwright 后端（KUNKUN_BROWSER_DRIVER=playwright）",
            backend=BACKEND_NAME,
        )

    async def close(self) -> None:
        """关闭页面（Tab.close）并清空帧缓存。"""
        if self._closed:
            return
        self._closed = True
        self._frames = []
        self._frame_urls = {}
        self._main_frame = None
        self._contexts.clear()
        tab = self._tab
        try:
            await tab.close()
        except Exception as exc:  # noqa: BLE001 - 关闭失败不应影响调用方收尾
            logger.debug("关闭 nodriver 页面失败（忽略）: %s", exc)

    # -- 内部：状态 ---------------------------------------------------------

    def _require_open(self) -> None:
        if self._closed:
            raise DriverError(
                DriverErrorKind.CLOSED,
                "页面已关闭",
                "页面 close() 之后不能再执行操作",
                backend=BACKEND_NAME,
            )

    def _require_live_frame(self, frame_id: str) -> None:
        if frame_id in self._frame_urls:
            return
        raise DriverError.evaluate(
            f"帧已失效（frame_id={frame_id}）",
            "页面已导航 / iframe 已重建：请重新读取 page.frames() 或 page.main_frame",
            backend=BACKEND_NAME,
        )

    def set_navigation_timeout(self, timeout_ms: int) -> None:
        """更新本页默认导航超时（由 context.set_default_navigation_timeout 传播）。"""
        self._navigation_timeout_ms = int(timeout_ms)

    # -- 内部：事件绑定 -----------------------------------------------------

    def _install_event_handlers(self) -> None:
        if self._handlers_installed:
            return
        self._handlers_installed = True
        try:
            self._tab.add_handler(cdp.page.LifecycleEvent, self._on_lifecycle_event)
            self._tab.add_handler(
                cdp.runtime.ExecutionContextCreated, self._on_context_created
            )
            self._tab.add_handler(
                cdp.runtime.ExecutionContextDestroyed, self._on_context_destroyed
            )
            self._tab.add_handler(
                cdp.runtime.ExecutionContextsCleared, self._on_contexts_cleared
            )
            # T15/B1：跨站 OOPIF 帧跟踪（iframe target + 帧归属）
            self._tab.add_handler(cdp.page.FrameAttached, self._on_frame_attached)
            self._tab.add_handler(cdp.page.FrameDetached, self._on_frame_detached)
            self._tab.add_handler(cdp.page.FrameNavigated, self._on_frame_navigated)
            self._tab.add_handler(cdp.target.TargetCreated, self._on_target_created)
            self._tab.add_handler(
                cdp.target.TargetInfoChanged, self._on_target_info_changed
            )
            self._tab.add_handler(
                cdp.target.TargetDestroyed, self._on_target_destroyed
            )
        except AttributeError as exc:  # 非 nodriver Tab（误用的假对象）
            raise DriverError.launch(
                f"Tab 不支持事件订阅: {exc}",
                "nodriver_backend 需要真实的 nodriver Tab",
                backend=BACKEND_NAME,
                cause=exc,
            ) from exc

    def _on_lifecycle_event(self, event: Any, _connection: Any = None) -> None:
        name = str(getattr(event, "name", "") or "")
        if not name:
            return
        frame_id = str(getattr(event, "frame_id", "") or "")
        self._lifecycle_events.append((name, frame_id))
        if len(self._lifecycle_events) > _LIFECYCLE_BUFFER_LIMIT:
            del self._lifecycle_events[: _LIFECYCLE_BUFFER_LIMIT // 2]
        self._lifecycle_signal.set()

    def _on_context_created(self, event: Any, _connection: Any = None) -> None:
        context = getattr(event, "context", None)
        if context is None:
            return
        aux_data = getattr(context, "aux_data", None) or {}
        frame_id = aux_data.get("frameId") or aux_data.get("frame_id")
        if not frame_id:
            return
        # 只绑主世界（default world）；隔离世界里的变量与业务脚本无关
        if aux_data.get("isDefault") is False:
            return
        try:
            context_id = int(context.id_)
        except (TypeError, ValueError):
            return
        self._contexts[str(frame_id)] = context_id
        self._contexts_signal.set()

    def _on_context_destroyed(self, event: Any, _connection: Any = None) -> None:
        context_id = getattr(event, "execution_context_id", None)
        if context_id is None:
            return
        try:
            destroyed = int(context_id)
        except (TypeError, ValueError):
            return
        for frame_id, mapped in list(self._contexts.items()):
            if mapped == destroyed:
                self._contexts.pop(frame_id, None)

    def _on_contexts_cleared(self, _event: Any, _connection: Any = None) -> None:
        self._contexts.clear()

    # -- 内部：OOPIF 帧跟踪（T15/B1）----------------------------------------

    def _mark_frames_dirty(self) -> None:
        """标记帧缓存需要重建（T21：按需刷新）。"""
        self._frames_dirty = True

    def _has_unresolved_oopif_frame(self) -> bool:
        """缓存里是否残留「空 url 本地占位 + 同 id OOPIF target 已有 url」（T23）。

        这是 T21 按需刷新引入的持久化错误状态：target 事件被上一轮刷新消费后
        _frames_dirty=False，空占位不再自愈。发现该不一致时强制刷新一次即可修复；
        正常路径（无 OOPIF / url 已对齐）不会触发，100 次 evaluate 仍是 0 次帧树。
        """
        for frame in self._frames:
            if frame.url:
                continue
            info = self._oopif_info.get(frame.frame_id)
            if info and info.get("url"):
                return True
        return False

    def _note_frame_order(self, frame_id: str) -> None:
        """按首次出现顺序给帧编号（FrameAttached / OOPIF targetCreated 共用）。"""
        if frame_id and frame_id not in self._frame_order:
            self._frame_seq += 1
            self._frame_order[frame_id] = self._frame_seq

    def _on_frame_attached(self, event: Any, _connection: Any = None) -> None:
        frame_id = str(getattr(event, "frame_id", "") or "")
        parent_id = str(getattr(event, "parent_frame_id", "") or "")
        if not frame_id:
            return
        self._note_frame_order(frame_id)
        self._mark_frames_dirty()
        if parent_id:
            self._frame_parents[frame_id] = parent_id

    def _on_frame_detached(self, event: Any, _connection: Any = None) -> None:
        frame_id = str(getattr(event, "frame_id", "") or "")
        reason = str(getattr(event, "reason", "") or "")
        if not frame_id:
            return
        self._mark_frames_dirty()
        if reason == "swap":
            # 跨站 iframe 迁移到独立 target（OOPIF）：本地帧树移除，但占位必须保留。
            return
        self._oopif_info.pop(frame_id, None)
        self._frame_parents.pop(frame_id, None)

    def _on_frame_navigated(self, event: Any, _connection: Any = None) -> None:
        """主帧文档切换：OOPIF 占位立即失效（T17），不依赖 targetDestroyed 及时到达。"""
        frame = getattr(event, "frame", None)
        if frame is None:
            return
        if getattr(frame, "parent_id", None) is not None:
            return  # 子帧（含 OOPIF 内部导航）不影响本页 OOPIF 归属
        if self._oopif_info:
            logger.debug(
                "主帧导航 frame=%s url=%s：清空 %d 个旧 OOPIF 占位（T17）",
                getattr(frame, "id_", ""),
                getattr(frame, "url", ""),
                len(self._oopif_info),
            )
        self._oopif_info.clear()
        self._oopif_probe = True
        self._mark_frames_dirty()

    def _track_iframe_target(self, target_info: Any) -> None:
        """把 type=iframe 的 target 记录成 OOPIF 占位（targetId 实测等于 frameId）。"""
        if str(getattr(target_info, "type_", "")) != "iframe":
            return
        frame_id = str(getattr(target_info, "target_id", "") or "")
        if not frame_id:
            return
        entry = self._oopif_info.setdefault(frame_id, {})
        url = str(getattr(target_info, "url", "") or "")
        if url:
            if url.startswith(_INTERNAL_FRAME_URL_PREFIXES):
                # chrome-untrusted / devtools 之类浏览器 UI 帧不属于业务页面
                self._oopif_info.pop(frame_id, None)
                self._oopif_probe = True
                self._mark_frames_dirty()
                return
            entry["url"] = url
        else:
            entry.setdefault("url", "")
        parent = str(getattr(target_info, "parent_frame_id", "") or "")
        if parent:
            entry["parent"] = parent
            self._frame_parents[frame_id] = parent
        self._note_frame_order(frame_id)
        self._oopif_probe = True
        self._mark_frames_dirty()

    def _on_target_created(self, event: Any, _connection: Any = None) -> None:
        self._track_iframe_target(getattr(event, "target_info", None))

    def _on_target_info_changed(self, event: Any, _connection: Any = None) -> None:
        self._track_iframe_target(getattr(event, "target_info", None))

    def _on_target_destroyed(self, event: Any, _connection: Any = None) -> None:
        frame_id = str(getattr(event, "target_id", "") or "")
        if not frame_id:
            return
        self._oopif_info.pop(frame_id, None)
        self._frame_parents.pop(frame_id, None)
        self._oopif_probe = True
        self._mark_frames_dirty()

    async def _sync_oopif_with_targets(self) -> None:
        """按当前 iframe target 列表重建 OOPIF 占位（T17）。

        不依赖 Target.targetDestroyed 的及时性：主帧导航后旧 OOPIF 可能仍留在事件
        流里，但 Target.getTargets 已不再返回它；以该列表为准即可清掉 ghost，同时把
        当前文档里仍存在的 OOPIF（含 reload 后重建的）按最新 url/parent 重新加入。
        """
        if not (self._oopif_info or self._oopif_probe):
            return
        self._oopif_probe = False
        try:
            targets = await self._tab.send(cdp.target.get_targets())
        except Exception as exc:  # noqa: BLE001 - 探测失败保留现状
            logger.debug("枚举 target 失败（保留现有 OOPIF 占位）: %s", exc)
            return
        current: dict[str, Any] = {}
        for info in targets or []:
            if str(getattr(info, "type_", "")) != "iframe":
                continue
            frame_id = str(getattr(info, "target_id", "") or "")
            url = str(getattr(info, "url", "") or "")
            if not frame_id or url.startswith(_INTERNAL_FRAME_URL_PREFIXES):
                continue
            current[frame_id] = info
        updated: dict[str, dict[str, str]] = {}
        for frame_id, info in current.items():
            old = self._oopif_info.get(frame_id) or {}
            url = str(getattr(info, "url", "") or "") or old.get("url", "")
            parent = str(
                getattr(info, "parent_frame_id", "") or ""
            ) or old.get("parent", "")
            updated[frame_id] = {"url": url, "parent": parent}
        removed = set(self._oopif_info) - set(updated)
        added = set(updated) - set(self._oopif_info)
        if removed:
            logger.debug(
                "清理 %d 个不属于当前文档的 OOPIF 占位: %s",
                len(removed),
                sorted(removed),
            )
        if added:
            for frame_id in added:
                self._note_frame_order(frame_id)
        self._oopif_info = updated

    async def _dom_cross_iframe_srcs(self) -> list[str] | None:
        """主帧 DOM 里跨站 iframe 的 src 列表（按 DOM 顺序）；查询失败返回 None。"""
        try:
            result = await self._tab.send(
                cdp.runtime.evaluate(
                    expression=_DOM_CROSS_IFRAMES_JS,
                    return_by_value=True,
                    await_promise=True,
                    user_gesture=False,
                    allow_unsafe_eval_blocked_by_csp=True,
                )
            )
        except Exception as exc:  # noqa: BLE001 - 查询失败保留现状
            logger.debug("查询 DOM iframe 失败（保留现有 OOPIF 占位）: %s", exc)
            return None
        remote_object, exception_details = self._unpack_evaluate_result(result)
        if exception_details is not None:
            return None
        value = _remote_object_value(remote_object)
        if not isinstance(value, list):
            return None
        srcs: list[str] = []
        for item in value:
            if not isinstance(item, dict):
                continue
            if bool(item.get("sameOrigin")):
                continue
            srcs.append(str(item.get("src") or ""))
        return srcs

    async def _reconcile_oopif_with_dom(self) -> None:
        """用当前文档的跨站 iframe 数/URL 校正 OOPIF 占位（T17）。

        - 文档里没有跨站 iframe → 占位全部作废（即使 target 列表暂时仍返回旧 target）；
        - 占位数量超过 DOM 跨站 iframe 数 → 按创建顺序保留前 N 个（去 ghost）；
        - 占位 url 为空时用 DOM src 兜底，避免随机空串（url 一旦可用就填）。
        """
        if not self._oopif_info:
            return
        srcs = await self._dom_cross_iframe_srcs()
        if srcs is None:
            return
        ordered = sorted(
            self._oopif_info,
            key=lambda frame_id: (self._frame_order.get(frame_id, 0), frame_id),
        )
        if not srcs:
            logger.debug("当前文档没有跨站 iframe，清空 %d 个 OOPIF 占位", len(ordered))
            self._oopif_info.clear()
            return
        if len(ordered) > len(srcs):
            for frame_id in ordered[len(srcs) :]:
                logger.debug(
                    "移除多余 OOPIF 占位 frame_id=%s（DOM 跨站 iframe 数=%d）",
                    frame_id,
                    len(srcs),
                )
                self._oopif_info.pop(frame_id, None)
            ordered = ordered[: len(srcs)]
        for frame_id, src in zip(ordered, srcs):
            info = self._oopif_info.get(frame_id)
            if info is not None and not info.get("url") and src:
                info["url"] = src

    async def _enable_target_discovery(self) -> None:
        """跟踪跨站 OOPIF（T15/B1）：iframe 是独立 target，帧树里看不到。

        在页面 bootstrap 时下发一次 autoAttach + discoverTargets；失败只记 debug，
        退化为「OOPIF 不可见」（与 t13 行为一致），不影响其它能力。
        """
        if self._target_discovery_enabled:
            return
        self._target_discovery_enabled = True
        try:
            await self._tab.send(
                cdp.target.set_auto_attach(
                    auto_attach=True,
                    wait_for_debugger_on_start=False,
                    flatten=True,
                )
            )
            await self._tab.send(cdp.target.set_discover_targets(discover=True))
        except Exception as exc:  # noqa: BLE001 - 老版本 Chrome 可能不支持
            logger.debug("启用 Target 发现失败（OOPIF 帧将不可见）: %s", exc)

    # -- 内部：启动期命令 ---------------------------------------------------

    async def _ensure_page_enabled(self) -> None:
        if self._page_enabled:
            return
        try:
            await self._tab.send(cdp.page.enable())
            await self._tab.send(cdp.page.set_lifecycle_events_enabled(enabled=True))
        except Exception as exc:
            raise DriverError.launch(
                f"启用 Page 域失败: {exc}",
                "确认目标标签页仍然存活",
                backend=BACKEND_NAME,
                cause=exc,
            ) from exc
        self._page_enabled = True

    async def _ensure_runtime(self) -> None:
        if self._runtime_enabled:
            return
        try:
            await self._tab.send(cdp.runtime.enable())
        except Exception as exc:
            raise DriverError.launch(
                f"启用 Runtime 域失败: {exc}",
                "确认目标标签页仍然存活",
                backend=BACKEND_NAME,
                cause=exc,
            ) from exc
        self._runtime_enabled = True

    async def _install_init_script(self, script: str) -> None:
        """下发 Page.addScriptToEvaluateOnNewDocument（注入时序的关键一步）。"""
        try:
            identifier = await self._tab.send(
                cdp.page.add_script_to_evaluate_on_new_document(source=script)
            )
        except Exception as exc:
            raise DriverError.evaluate(
                f"注入 init script 失败: {exc}",
                "确认标签页仍然存活",
                backend=BACKEND_NAME,
                cause=exc,
            ) from exc
        if identifier:
            self._script_ids.append(str(identifier))
        if script not in self._scripts:
            self._scripts.append(script)

    async def _add_init_script(self, script: str) -> None:
        """已创建页面追加注入：只对下一次文档生效（不 reload，保持 Playwright 语义）。"""
        if self._closed:
            return
        if script in self._scripts:
            return
        await self._install_init_script(script)

    async def _read_kernel_client_hints(self) -> dict[str, Any] | None:
        """读取真实内核 UA-CH（必须在 set_user_agent_override 之前调用，T13/H1）。"""
        try:
            result = await self._tab.send(
                cdp.runtime.evaluate(
                    expression=_KERNEL_CLIENT_HINTS_JS,
                    return_by_value=True,
                    await_promise=True,
                    user_gesture=False,
                    allow_unsafe_eval_blocked_by_csp=True,
                )
            )
        except Exception as exc:  # noqa: BLE001 - 兜底失败只影响 metadata
            logger.debug("读取真实内核 UA-CH 失败（跳过 metadata 兜底）: %s", exc)
            return None
        remote_object, exception_details = self._unpack_evaluate_result(result)
        if exception_details is not None:
            logger.debug(
                "读取真实内核 UA-CH 返回异常: %s", _exception_text(exception_details)
            )
            return None
        value = _remote_object_value(remote_object)
        return value if isinstance(value, dict) else None

    async def _build_ua_metadata(
        self, targets: _EmulationTargets
    ) -> cdp.emulation.UserAgentMetadata | None:
        """构造 UA-CH metadata；设备 UA 无 Chrome 版本时读真实内核品牌兜底。"""
        user_agent = targets.user_agent or ""
        if not user_agent:
            return None
        kernel_hints: dict[str, Any] | None = None
        if _chrome_version_from_ua(user_agent) is None:
            kernel_hints = await self._read_kernel_client_hints()
        return _build_user_agent_metadata(
            dict(self._options.device_record or {}),
            user_agent,
            mobile=targets.is_mobile,
            kernel_hints=kernel_hints,
        )

    async def _apply_emulation(self) -> None:
        """下发视口 / 触摸 / UA / 语言仿真（都在首次 reload 之前）。

        T10/F1：产品入口只传 device_record，因此仿真目标一律先经
        _resolve_emulation() 从 device_record 派生（显式 viewport / UA 优先），
        再下发 Emulation.* / Network.*。screenWidth / screenHeight /
        screenOrientation 与 Playwright setDeviceMetricsOverride 的参数保持一致。
        每条新页面都会重新下发一遍，保证业务新开的标签页同样生效。
        T13/H1/H2：UA override 同时传 user_agent_metadata（sec-ch-ua* 三个头的来源；
        设备 UA 无 Chrome 版本且 about:blank 读不到内核 UA-CH 时为 None → Chrome 不
        发 sec-ch-ua*，与 Safari 一致，见缺陷 D）；
        Accept-Language 只由 Network.setExtraHTTPHeaders 下发（长列表常量），UA
        override 刻意不设 acceptLanguage，否则会压过 extra header 变成 locale 短值
        （t12 真机实测）。
        """
        targets = _resolve_emulation(self._options)
        metadata = (
            await self._build_ua_metadata(targets) if targets is not None else None
        )
        accept_language = _accept_language(self._options.locale)
        accept_language_override = _accept_language_override(self._options.locale)
        try:
            if targets is not None:
                if targets.width is not None and targets.height is not None:
                    await self._tab.send(
                        cdp.emulation.set_device_metrics_override(
                            width=targets.width,
                            height=targets.height,
                            device_scale_factor=targets.device_scale_factor,
                            mobile=targets.is_mobile,
                            screen_width=targets.width,
                            screen_height=targets.height,
                            screen_orientation=_screen_orientation(
                                mobile=targets.is_mobile,
                                landscape=targets.width > targets.height,
                            ),
                        )
                    )
                if targets.has_touch:
                    await self._tab.send(
                        cdp.emulation.set_touch_emulation_enabled(
                            enabled=True,
                            max_touch_points=_TOUCH_MAX_POINTS,
                        )
                    )
                if targets.user_agent:
                    # T13/H2（真机实测）：Accept-Language 只能靠 UA override 下发——
                    # 单靠 extra header 会被 Chrome 忽略并回落宿主默认。acceptLanguage
                    # 必须传「去掉 q 的语言列表」，Chrome 规范后正好等于
                    # playwright_backend 的长列表；带 q 的输入会被二次追加 q。
                    await self._tab.send(
                        cdp.emulation.set_user_agent_override(
                            user_agent=targets.user_agent,
                            accept_language=accept_language_override,
                            user_agent_metadata=metadata,
                        )
                    )
            await self._tab.send(
                cdp.network.set_extra_http_headers(
                    headers=cdp.network.Headers(
                        {"Accept-Language": accept_language}
                    )
                )
            )
        except Exception as exc:
            raise DriverError.launch(
                f"下发视口 / UA 仿真失败: {exc}",
                "确认标签页仍然存活，且 device_record / viewport / user_agent 取值合法",
                backend=BACKEND_NAME,
                cause=exc,
            ) from exc

    async def _reload_once(self) -> None:
        """注入完成后 reload 一次，确保首个业务脚本执行前注入已生效（C4）。

        T17：reload 入口同样清空 OOPIF 占位，刷新时按 target 列表重建（不能把
        reload 后合法的跨站 OOPIF 一起抹掉）。
        """
        self._oopif_info.clear()
        self._oopif_probe = True
        self._mark_frames_dirty()
        timeout_s = min(
            max(self._navigation_timeout_ms / 1000.0, 1.0), _BOOTSTRAP_RELOAD_TIMEOUT_S
        )
        try:
            await self._tab.send(cdp.page.reload())
        except Exception as exc:
            raise DriverError.launch(
                f"初始化注入后 reload 失败: {exc}",
                "确认标签页仍然存活",
                backend=BACKEND_NAME,
                cause=exc,
            ) from exc
        try:
            await self._wait_for_lifecycle("DOMContentLoaded", timeout_s)
        except TimeoutError:
            logger.debug(
                "初始化 reload 未在 %.1fs 内收到 DOMContentLoaded，继续（about:blank 可能"
                "不产生生命周期事件）",
                timeout_s,
            )

    # -- 内部：生命周期等待 -------------------------------------------------

    async def _wait_for_lifecycle(self, name: str, timeout_s: float) -> None:
        """等待一个生命周期事件；超时抛 TimeoutError。"""
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(float(timeout_s), 0.0)
        while True:
            if self._consume_lifecycle(name):
                return
            remaining = deadline - loop.time()
            if remaining <= 0:
                raise TimeoutError(name)
            self._lifecycle_signal.clear()
            try:
                await asyncio.wait_for(self._lifecycle_signal.wait(), remaining)
            except TimeoutError:
                if self._consume_lifecycle(name):
                    return
                raise

    def _consume_lifecycle(self, name: str) -> bool:
        """从缓冲区取出一个符合条件的生命周期事件（优先主帧，其次任意帧）。"""
        main_frame_id = self._main_frame.frame_id if self._main_frame else None
        fallback_index: int | None = None
        for index, (event_name, frame_id) in enumerate(self._lifecycle_events):
            if event_name != name:
                continue
            if main_frame_id is not None and frame_id == main_frame_id:
                self._lifecycle_events.pop(index)
                return True
            if fallback_index is None:
                fallback_index = index
        if fallback_index is not None:
            self._lifecycle_events.pop(fallback_index)
            return True
        return False

    async def _await_lifecycle_or_readiness(
        self,
        lifecycle: str,
        timeout_s: float,
        *,
        action: str,
        kind: DriverErrorKind,
    ) -> None:
        """等待生命周期事件；超时前再用 document.readyState 兜底判定一次。"""
        try:
            await self._wait_for_lifecycle(lifecycle, timeout_s)
            return
        except TimeoutError:
            pass
        if await self._readiness_satisfied(lifecycle):
            return
        raise DriverError(
            kind,
            f"{action}超时：{timeout_s:.2f}s 内未等到 {lifecycle}（页面可能未真正加载）",
            "检查目标地址 / 网络 / 代理；必要时调大 timeout_ms",
            backend=BACKEND_NAME,
        )

    async def _readiness_satisfied(self, lifecycle: str) -> bool:
        """用 document.readyState 判断加载状态是否已经达成（networkIdle 无法判断）。"""
        if lifecycle == "networkIdle":
            return False
        try:
            state = await self.evaluate("document.readyState")
        except DriverError:
            # 导航后帧缓存可能已过期（frameId 变更）：刷新一次再判定
            try:
                await self._refresh_frames()
                state = await self.evaluate("document.readyState")
            except DriverError:
                return False
        state_text = str(state or "")
        if lifecycle == "load":
            return state_text == "complete"
        return state_text in {"interactive", "complete"}

    # -- 内部：帧与执行上下文 ----------------------------------------------

    async def _refresh_frames(self) -> None:
        """重建帧缓存：同源帧 + srcdoc/blank + 跨站 OOPIF 占位（T13/B3 + T15/B1）。

        - 本地帧来自 Page.getFrameTree；srcdoc/blank 的 securityOrigin 是 '://'，
          按「继承主帧」处理（T10/F3）；
        - 跨站 iframe 是独立 target（OOPIF），真机实测**不在 frame tree 里**，
          由 Target.targetCreated / targetInfoChanged / targetDestroyed 跟踪，按
          parent_frame_id 挂回树里，作为 cross_origin 占位保留（url 可读、索引与
          DOM / Playwright 对齐；evaluate 抛 DriverError 降级，§4.6）；
        - 合并顺序按「帧创建顺序」（FrameAttached / OOPIF targetCreated 事件），
          静态 DOM 与 appendChild 动态插入都与 DOM / Playwright 的 pre-order 对齐；
          insertBefore 重排或浏览器不提供 Target 事件时降级为 frame tree 顺序。
        - 已知边界：OOPIF 内部再嵌的子帧需要 attach 到 OOPIF target 才能枚举，这里
          不展开（保持占位），不属于 t12 场景。
        """
        try:
            tree = await self._tab.send(cdp.page.get_frame_tree())
        except Exception as exc:
            raise DriverError.evaluate(
                f"读取帧树失败: {exc}",
                "确认标签页仍然存活",
                backend=BACKEND_NAME,
                cause=exc,
            ) from exc
        root = getattr(tree, "frame", None)
        if root is None:
            self._frames = []
            self._frame_urls = {}
            self._main_frame = None
            self._frames_dirty = False
            return
        main_id = str(getattr(root, "id_", "") or "")
        main_origin = str(getattr(root, "security_origin", "") or "")
        self._note_frame_order(main_id)

        # T17：先按当前 iframe target 列表 + DOM 跨站 iframe 重建占位，再做合并。
        await self._sync_oopif_with_targets()
        await self._reconcile_oopif_with_dom()

        # 1) 本地帧（srcdoc / 同源 / 同站跨端口）：parent -> [(id, url, cross)]
        local_children: dict[str, list[tuple[str, str, bool]]] = {}
        local_ids: set[str] = {main_id}
        tree_order: dict[str, int] = {}
        for index, frame in enumerate(_iter_frame_tree(tree)):
            frame_id = str(getattr(frame, "id_", "") or "")
            if not frame_id:
                continue
            frame_url = str(getattr(frame, "url", "") or "")
            if not frame_url and frame_id in self._oopif_info:
                # T23：本地帧树里的空 url 占位已迁移成 OOPIF target——必须让位给
                # target 元数据，否则两边互斥（local_ids 跳过 OOPIF）会把 frames()
                # 永久卡在 url='' / cross=False。
                logger.debug(
                    "本地帧 %s url 为空且存在同 id OOPIF target，改用 target 占位（T23）",
                    frame_id,
                )
                continue
            parent_id = str(getattr(frame, "parent_id", "") or main_id)
            origin = str(getattr(frame, "security_origin", "") or "")
            cross_origin = _is_cross_origin_frame(origin, main_origin)
            local_ids.add(frame_id)
            tree_order[frame_id] = index
            self._frame_parents.setdefault(frame_id, parent_id)
            local_children.setdefault(parent_id, []).append(
                (frame_id, frame_url, cross_origin)
            )

        # 2) OOPIF 占位：不在本地树里的 iframe target，按 parent 挂回（父帧缺失挂主帧）
        oopif_children: dict[str, list[tuple[str, str, bool]]] = {}
        oopif_ids: list[str] = []
        for frame_id, info in self._oopif_info.items():
            if frame_id in local_ids:
                continue
            url = info.get("url") or ""
            if url.startswith(_INTERNAL_FRAME_URL_PREFIXES):
                continue
            raw_parent = str(
                info.get("parent") or self._frame_parents.get(frame_id) or ""
            )
            if raw_parent and raw_parent not in local_ids and raw_parent not in self._oopif_info:
                # 父帧不在本页面帧集合里：属于其它页面 / 浏览器 UI 的 target，跳过
                logger.debug(
                    "跳过不属于本页面的 iframe target frame_id=%s parent=%s url=%s",
                    frame_id,
                    raw_parent,
                    url,
                )
                continue
            parent_id = raw_parent or main_id
            oopif_children.setdefault(parent_id, []).append((frame_id, url, True))
            oopif_ids.append(frame_id)
            logger.debug(
                "OOPIF 跨站帧占位 frame_id=%s url=%s parent=%s（T15/B1）",
                frame_id,
                url,
                parent_id,
            )

        # 3) 合并 + 按创建顺序排序（无顺序信息的帧按 frame tree 顺序排在后面）
        children: dict[str, list[tuple[str, str, bool]]] = {}
        for parent_id in set(local_children) | set(oopif_children):
            merged = list(local_children.get(parent_id, [])) + list(
                oopif_children.get(parent_id, [])
            )

            def _sort_key(
                item: tuple[str, str, bool],
                *,
                _order: dict[str, int] = self._frame_order,
                _tree: dict[str, int] = tree_order,
            ) -> tuple[int, int]:
                frame_id = item[0]
                order = _order.get(frame_id)
                if order is None:
                    return (1, _tree.get(frame_id, 0))
                return (0, order)

            merged.sort(key=_sort_key)
            children[parent_id] = merged

        # 4) pre-order 展开（main 在前）
        frames: list[NodriverFrame] = []
        seen: set[str] = set()

        def _walk(frame_id: str, url: str, cross_origin: bool) -> None:
            if frame_id in seen:
                return
            seen.add(frame_id)
            frames.append(
                NodriverFrame(self, frame_id, url, cross_origin=cross_origin)
            )
            for child_id, child_url, child_cross in children.get(frame_id, []):
                _walk(child_id, child_url, child_cross)

        _walk(main_id, str(getattr(root, "url", "") or ""), False)
        # 兜底：父帧不在已知集合里的 OOPIF 挂到末尾，保证不丢帧
        for frame_id in oopif_ids:
            info = self._oopif_info.get(frame_id) or {}
            _walk(frame_id, str(info.get("url") or ""), True)

        self._frames = frames
        self._main_frame = frames[0] if frames else None
        self._frame_urls = {frame.frame_id: frame.url for frame in frames}
        # T23：若仍有「空 url 占位 + 同 id OOPIF target 已有 url」的不一致，保留脏标记，
        # 让下一个原语再自愈一次（正常路径下一轮即清零，不会退化成每次强制刷新）。
        self._frames_dirty = self._has_unresolved_oopif_frame()

    async def _refresh_frames_quietly(self, *, force: bool = False) -> None:
        """按需刷新帧缓存；失败只记 debug（帧刷新是增强，不应让业务原语失败）。

        T21：只有帧事件 / 导航 / OOPIF target 变化才置脏；未脏时不发 Page.getFrameTree。
        """
        if self._closed:
            return
        if (
            not force
            and not self._frames_dirty
            and not self._has_unresolved_oopif_frame()
        ):
            return
        try:
            await self._refresh_frames()
        except Exception as exc:  # noqa: BLE001 - 保留旧缓存继续业务
            logger.debug("刷新帧缓存失败（忽略，保留旧缓存）: %s", exc)

    async def _frame_context_id(self, frame_id: str) -> int:
        """返回 frame_id 对应的 executionContextId；缺失时短暂等待并重试一次。"""
        for attempt in range(2):
            context_id = self._contexts.get(frame_id)
            if context_id is not None:
                return context_id
            if attempt == 1:
                try:
                    await self._tab.send(cdp.runtime.enable())
                except Exception as exc:
                    raise DriverError.evaluate(
                        f"绑定帧执行上下文失败: {exc}",
                        "确认帧仍然存活（跨域帧 / 已销毁的 iframe 无法求值）",
                        backend=BACKEND_NAME,
                        cause=exc,
                    ) from exc
            if await self._wait_for_context(frame_id, _CONTEXT_BIND_TIMEOUT_S):
                return int(self._contexts[frame_id])
        # F3 要求：确实无法建立 executionContext 的帧，跳过时要留下可诊断的 debug 日志
        logger.debug(
            "帧没有可绑定的 executionContext，跳过求值：frame_id=%s"
            "（跨域 / 沙箱隔离 / 已销毁的 iframe）",
            frame_id,
        )
        raise DriverError.evaluate(
            f"找不到 frame_id={frame_id} 的执行上下文",
            "确认帧是 same-origin 且已完成加载；跨域 iframe 无法绑定（计划书 §4.6）",
            backend=BACKEND_NAME,
        )

    async def _wait_for_context(self, frame_id: str, timeout_s: float) -> bool:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(float(timeout_s), 0.0)
        while frame_id not in self._contexts:
            remaining = deadline - loop.time()
            if remaining <= 0:
                return False
            self._contexts_signal.clear()
            try:
                await asyncio.wait_for(self._contexts_signal.wait(), remaining)
            except TimeoutError:
                return frame_id in self._contexts
        return True

    # -- 内部：CDP 结果解包 -------------------------------------------------

    @staticmethod
    def _unpack_evaluate_result(result: Any) -> tuple[Any, Any]:
        """Runtime.evaluate 的结果是 (RemoteObject, ExceptionDetails|None)。"""
        if isinstance(result, tuple) and len(result) == 2:
            return result
        return result, None

    @staticmethod
    def _unpack_navigate_result(result: Any) -> tuple[Any, Any, Any, Any]:
        """Page.navigate 的结果是 (frameId, loaderId, errorText, isDownload)。"""
        if isinstance(result, tuple):
            padded = list(result) + [None] * (4 - len(result))
            return padded[0], padded[1], padded[2], padded[3]
        return None, None, None, None

    # -- 内部：事件发送 -----------------------------------------------------

    async def _dispatch_mouse(
        self,
        type_: str,
        x: float,
        y: float,
        *,
        button: str | None = None,
        buttons: int = 0,
        click_count: int = 1,
    ) -> None:
        params: dict[str, Any] = {
            "x": float(x),
            "y": float(y),
            "buttons": buttons,
            "click_count": click_count,
        }
        if button is not None:
            params["button"] = cdp.input_.MouseButton(button)
        try:
            await self._tab.send(cdp.input_.dispatch_mouse_event(type_, **params))
        except Exception as exc:
            raise DriverError.evaluate(
                f"派发鼠标事件失败: {exc}",
                "确认标签页仍然存活",
                backend=BACKEND_NAME,
                cause=exc,
            ) from exc

    async def _dispatch_touch(self, type_: str, points: list[Any]) -> None:
        try:
            await self._tab.send(cdp.input_.dispatch_touch_event(type_, points))
        except Exception as exc:
            raise DriverError.evaluate(
                f"派发触摸事件失败: {exc}",
                "确认标签页仍然存活",
                backend=BACKEND_NAME,
                cause=exc,
            ) from exc

    async def _dispatch_wheel(self, dx: float, dy: float) -> None:
        """派发 mouseWheel 事件；坐标沿用最近一次鼠标位置（与 Playwright 一致）。"""
        x, y = self._last_mouse
        try:
            await self._tab.send(
                cdp.input_.dispatch_mouse_event(
                    "mouseWheel",
                    x=float(x),
                    y=float(y),
                    delta_x=dx,
                    delta_y=dy,
                )
            )
        except Exception as exc:
            raise DriverError.evaluate(
                f"派发滚轮事件失败: {exc}",
                "确认标签页仍然存活",
                backend=BACKEND_NAME,
                cause=exc,
            ) from exc

    async def _dispatch_key(
        self,
        type_: str,
        spec: _KeySpec,
        *,
        text: str | None = None,
        modifiers: int = 0,
    ) -> None:
        """派发键盘事件。

        text=None 表示沿用 CDP 默认语义（keyDown 携带 spec.text，用于 press）；
        显式给 text 时按该值下发（type_text 用 text="" 抑制 keyDown 的文本插入，
        只让随后的 char 事件插入字符，避免重复插入）。modifiers 为 CDP 修饰键掩码
        （Alt=1 / Ctrl=2 / Meta=4 / Shift=8），组合键 press 使用。
        """
        params: dict[str, Any] = {
            "key": spec.key,
            "code": spec.code,
            "windows_virtual_key_code": spec.virtual_key,
            "native_virtual_key_code": spec.virtual_key,
            "modifiers": modifiers,
        }
        payload = spec.text if text is None else text
        if payload and type_ in {"keyDown", "char"}:
            params["text"] = payload
            params["unmodified_text"] = payload
        try:
            await self._tab.send(cdp.input_.dispatch_key_event(type_, **params))
        except Exception as exc:
            raise DriverError.evaluate(
                f"派发键盘事件失败: {exc}",
                "确认标签页仍然存活",
                backend=BACKEND_NAME,
                cause=exc,
            ) from exc

    # -- 内部：等待元素 -----------------------------------------------------

    async def _wait_present(self, selector: str, timeout_s: float) -> Any:
        try:
            return await self._tab.wait_for(selector=selector, timeout=timeout_s)
        except TimeoutError as exc:
            raise DriverError(
                DriverErrorKind.WAIT,
                f"等待元素出现超时（{timeout_s:.2f}s）: {selector}",
                "确认选择器正确、页面已经加载",
                backend=BACKEND_NAME,
                cause=exc,
            ) from exc
        except DriverError:
            raise
        except Exception as exc:
            raise DriverError(
                DriverErrorKind.WAIT,
                f"等待元素失败: {exc}",
                "确认选择器是合法的 CSS 选择器",
                backend=BACKEND_NAME,
                cause=exc,
            ) from exc

    async def _wait_visibility(
        self, selector: str, *, visible: bool, timeout_s: float
    ) -> None:
        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(float(timeout_s), 0.0)
        while True:
            if await self._is_visible(selector) is visible:
                return
            remaining = deadline - loop.time()
            if remaining <= 0:
                wanted = "可见" if visible else "隐藏"
                raise DriverError(
                    DriverErrorKind.WAIT,
                    f"等待元素{wanted}超时（{timeout_s:.2f}s）: {selector}",
                    "确认元素已经挂载且样式生效",
                    backend=BACKEND_NAME,
                )
            await asyncio.sleep(min(_VISIBILITY_POLL_S, remaining))

    async def _is_visible(self, selector: str) -> bool:
        try:
            return bool(await self.evaluate(_VISIBILITY_JS, {"selector": selector}))
        except DriverError:
            raise
        except Exception as exc:
            raise DriverError(
                DriverErrorKind.WAIT,
                f"判断元素可见性失败: {exc}",
                backend=BACKEND_NAME,
                cause=exc,
            ) from exc


def _char_key_spec(char: str) -> _KeySpec:
    """逐字输入用的按键描述：ASCII 复用 _key_spec，非 ASCII（中文等）只带 text。"""
    try:
        return _key_spec(char)
    except DriverError:
        return _KeySpec(char, "", 0, char)


def _key_spec(key: str) -> _KeySpec:
    """把 Playwright 风格按键名映射成 CDP 按键描述；未知多字符键抛 unsupported。"""
    text = str(key or "")
    spec = _KEY_SPECS.get(text)
    if spec is not None:
        return spec
    if len(text) == 1:
        upper = text.upper()
        if upper.isalpha():
            return _KeySpec(text, f"Key{upper}", ord(upper), text)
        if upper.isdigit():
            return _KeySpec(text, f"Digit{upper}", ord(upper), text)
        return _KeySpec(text, "", ord(upper), text)
    raise DriverError.unsupported(
        f"不支持的按键: {key!r}",
        "支持 Enter/Escape/Tab/Backspace/Delete/方向键/Home/End/PageUp/PageDown/Space 与单字符键",
        backend=BACKEND_NAME,
    )


async def _activate_tab(tab: Any) -> None:
    """把 tab 切回前台（nodriver Tab.activate；fake/旧版本没有则跳过）。"""
    for name in ("activate", "bring_to_front"):
        method = getattr(tab, name, None)
        if method is None:
            continue
        try:
            result = method()
            if hasattr(result, "__await__"):
                await result
            return
        except Exception as exc:  # noqa: BLE001 - 前台切换失败不影响页面可用
            logger.debug("切换 tab 前台失败 method=%s error=%s", name, exc)


class NodriverContext:
    """DriverContext 的 nodriver 实现：建页面、注入脚本、设置默认导航超时。"""

    def __init__(
        self,
        browser: Any,
        options: LaunchOptions,
        *,
        initial_tabs: list[Any] | None = None,
    ) -> None:
        self._browser = browser
        self._options = options
        # T21：Chrome 启动自带的 newtab/about:blank 标签页；创建业务页面后关闭，
        # 省下 1 个 newtab renderer + 它的 one-google-bar OOPIF（实测约 217MB）。
        self._initial_tabs: list[Any] = list(initial_tabs or [])
        # T25：about:blank 锚点 tab，保证业务页 close 后浏览器不退出（多轮扫码）。
        self._anchor_tab: Any | None = None
        self._scripts: list[str] = []
        self._pages: list[NodriverPage] = []
        self._navigation_timeout_ms = int(options.timeout_ms)
        self._closed = False

    async def new_page(self) -> NodriverPage:
        """创建新标签页（about:blank）并完成注入 / 仿真 / reload / 帧缓存。"""
        if self._closed:
            raise DriverError(
                DriverErrorKind.CLOSED,
                "上下文已关闭",
                "浏览器 close() 之后不能再创建页面",
                backend=BACKEND_NAME,
            )
        try:
            tab = await self._browser.get("about:blank", new_tab=True)
        except Exception as exc:
            raise DriverError(
                DriverErrorKind.LAUNCH,
                f"创建新页面失败: {exc}",
                "确认浏览器进程仍在运行，且 Chrome 允许创建新标签页",
                backend=BACKEND_NAME,
                cause=exc,
            ) from exc
        page = await NodriverPage.create(self, tab, self._options, list(self._scripts))
        if self._navigation_timeout_ms != int(self._options.timeout_ms):
            page.set_navigation_timeout(self._navigation_timeout_ms)
        self._pages.append(page)
        await self._ensure_anchor_tab(page)
        return page

    async def _ensure_anchor_tab(self, page: NodriverPage) -> None:
        """保证浏览器始终至少有一个 about:blank 锚点 tab（T25）。

        t21 为省内存关闭了 Chrome 自带空白 tab，浏览器只剩业务页；业务页 close
        后 Chrome 直接退出，下一轮 new_page 报 "no browser is open"（scan_count>1
        的核心路径必失败）。这里在业务页创建后补一个 about:blank 锚点（不进入
        context.pages，业务不可见），切回业务页前台，再关闭初始空白页——任何时刻
        浏览器都至少有一个 tab。锚点创建失败时保留初始空白页，绝不关到零 tab。
        """
        if self._anchor_tab is None:
            try:
                self._anchor_tab = await self._browser.get(
                    "about:blank", new_tab=True
                )
            except Exception as exc:  # noqa: BLE001 - 无锚点则保留初始 tab
                logger.debug(
                    "创建 about:blank 锚点失败，保留初始空白页作为最后 tab: %s",
                    exc,
                )
                self._initial_tabs.clear()
                return
        await _activate_tab(page._tab)
        await self._close_initial_blank_tabs(page._tab)

    async def _close_initial_blank_tabs(self, keep: Any) -> None:
        """关闭 Chrome 启动自带的空白标签页（T21 内存优化）。

        只关 about:blank / chrome://newtab 等空白页；带真实 URL 的会话恢复页保持不动
        （OAuth user_data_dir 场景不能误关用户页面）。Playwright 启动不会留下
        newtab 渲染进程，这里对齐它的进程结构。
        """
        for tab in list(self._initial_tabs):
            if tab is keep:
                continue
            target = getattr(tab, "target", None)
            url = str(getattr(target, "url", "") or "")
            if url not in _INITIAL_BLANK_TAB_URLS:
                continue
            try:
                await tab.close()
            except Exception as exc:  # noqa: BLE001 - 关不掉不影响业务
                logger.debug("关闭初始空白标签页失败（忽略）: %s", exc)
                continue
            try:
                self._initial_tabs.remove(tab)
            except ValueError:
                pass
            logger.debug("已关闭启动初始空白标签页 url=%s（T21）", url)

    async def add_init_script(self, js: str) -> None:
        """注入新文档脚本；已有页面在「下一次文档」生效（不 reload，同 Playwright）。"""
        text = str(js)
        if not text.strip():
            raise DriverError(
                DriverErrorKind.EVALUATE,
                "add_init_script 的脚本不能为空",
                backend=BACKEND_NAME,
            )
        if text not in self._scripts:
            self._scripts.append(text)
        for page in list(self._pages):
            if page._closed:  # 已关闭的页面跳过，避免收尾阶段报 closed
                continue
            await page._add_init_script(text)

    def set_default_navigation_timeout(self, ms: int) -> None:
        """设置默认导航超时（同步）；对已创建页面与新页面都生效。"""
        try:
            timeout = int(ms)
        except (TypeError, ValueError) as exc:
            raise DriverError(
                DriverErrorKind.WAIT,
                f"导航超时必须是整数毫秒，实际为 {ms!r}",
                backend=BACKEND_NAME,
                cause=exc,
            ) from exc
        if timeout <= 0:
            raise DriverError(
                DriverErrorKind.WAIT,
                f"导航超时必须大于 0，实际为 {timeout}",
                "传正整数毫秒（例如 PAGE_GOTO_TIMEOUT_MS）",
                backend=BACKEND_NAME,
            )
        self._navigation_timeout_ms = timeout
        for page in list(self._pages):
            page.set_navigation_timeout(timeout)

    async def _close_pages(self) -> None:
        """关闭上下文内的全部页面（driver.close() 收尾用，逐页容错）。"""
        self._closed = True
        for page in list(self._pages):
            try:
                await page.close()
            except Exception as exc:  # noqa: BLE001 - 收尾阶段只记日志
                logger.debug("关闭页面失败（忽略）: %s", exc)
        self._pages.clear()


def cdp_endpoint_of(browser: Any) -> CdpEndpoint | None:
    """从 nodriver Browser 上取浏览器级 CDP 端点（取不到返回 None）。

    nodriver 把浏览器级 ws 挂在 Browser.websocket_url（形如
    ws://127.0.0.1:PORT/devtools/browser/<id>）；HTTP 基址由同一 host:port 派生。
    这是可选加法能力（需求文档 2026-11-26 §4.2 FR-2.1 / §4.7 FR-7.3）：默认启动参数、
    _CHROMIUM_BASE_ARGS 与既有调用点完全不变，只是多一个可读属性。
    """
    if browser is None:
        return None
    for attribute in ("websocket_url", "ws_url"):
        try:
            value = getattr(browser, attribute, None)
        except Exception as exc:  # noqa: BLE001 - 取不到等价于不支持
            logger.debug("读取 %s 失败（忽略）: %s", attribute, exc)
            continue
        if isinstance(value, str) and value.strip():
            url = value.strip()
            return CdpEndpoint(websocket_url=url, http_url=_http_base_of(url))
    return None


def _http_base_of(ws_url: str) -> str:
    """ws://127.0.0.1:9222/devtools/browser/<id> -> http://127.0.0.1:9222。"""
    try:
        parts = urlsplit(ws_url)
    except ValueError:
        return ""
    if parts.scheme not in {"ws", "wss"} or not parts.netloc:
        return ""
    scheme = "https" if parts.scheme == "wss" else "http"
    return scheme + "://" + parts.netloc


class NodriverDriver:
    """BrowserDriver 的 nodriver 实现（Chromium / CDP 直连）。"""

    backend_name = BACKEND_NAME

    def __init__(
        self,
        browser: Any,
        options: LaunchOptions,
        *,
        profile_dir: str | None = None,
        owned_profile_dir: bool = False,
        proxy_forwarder: Any = None,
        initial_tabs: list[Any] | None = None,
    ) -> None:
        self._browser = browser
        self._options = options
        self._profile_dir = profile_dir
        self._owned_profile_dir = owned_profile_dir
        self._proxy_forwarder = proxy_forwarder
        self._initial_tabs: list[Any] = list(initial_tabs or [])
        self._context: NodriverContext | None = None
        self._closed = False

    @classmethod
    async def launch(cls, options: LaunchOptions) -> NodriverDriver:
        """按 LaunchOptions 拉起 Chromium；失败抛 DriverError(kind=launch)。"""
        if not isinstance(options, LaunchOptions):
            raise TypeError(
                f"options 必须是 LaunchOptions，实际为 {type(options).__name__}"
            )
        kernel = str(options.kernel or options.engine or "").strip().lower()
        if not kernel or kernel == "auto":
            # 直接调用 launch() 且未经过 select_engine 解析时，本后端本身就是
            # Chromium，按 chromium 处理（不重复做内核选择，见 T1 冻结口径 #3）。
            logger.debug("nodriver 后端收到未解析的内核 auto，按 chromium 处理")
            kernel = SUPPORTED_KERNEL
        if kernel != SUPPORTED_KERNEL:
            raise DriverError.launch(
                f"nodriver 后端只支持 {SUPPORTED_KERNEL} 内核，收到 {kernel!r}",
                "Firefox 请使用 playwright 后端（计划书 §1.4 / §4.6）",
                backend=BACKEND_NAME,
            )
        target_error = _auth_proxy_target_error(
            options.target_url or "", options.proxy, stage="launch"
        )
        if target_error is not None:
            raise target_error
        # T13/B2：带认证代理先起本地转发器（--proxy-server 不支持内联凭据）。
        forwarder: Any = None
        proxy_server: str | None = None
        if options.proxy:
            _scheme, _host, _port, username, password = _proxy_credentials(
                options.proxy
            )
            if username or password:
                forwarder, proxy_server = await _start_proxy_forwarder(options.proxy)
            else:
                proxy_server = _proxy_server_argument(options.proxy)
        profile_dir, owned = _resolve_profile_dir(options.user_data_dir)

        async def _drop_forwarder() -> None:
            if forwarder is not None:
                await _stop_proxy_forwarder(forwarder)

        try:
            config = _build_browser_config(
                options, profile_dir, proxy_server=proxy_server
            )
        except Exception:
            await _drop_forwarder()
            if owned:
                shutil.rmtree(profile_dir, ignore_errors=True)
            raise
        try:
            browser = await _start_browser(config)
        except DriverError:
            await _drop_forwarder()
            if owned:
                shutil.rmtree(profile_dir, ignore_errors=True)
            raise
        except Exception as exc:
            await _drop_forwarder()
            if owned:
                shutil.rmtree(profile_dir, ignore_errors=True)
            raise DriverError.launch(
                f"nodriver 启动浏览器失败: {exc}",
                "检查 Chrome 可执行文件、代理配置与 user_data_dir 是否可写",
                backend=BACKEND_NAME,
                cause=exc,
            ) from exc
        if browser is None:
            await _drop_forwarder()
            if owned:
                shutil.rmtree(profile_dir, ignore_errors=True)
            raise DriverError.launch(
                "nodriver.start() 返回了空浏览器对象",
                "确认 nodriver 版本与 Chrome 可执行文件匹配（nodriver>=0.50,<0.51）",
                backend=BACKEND_NAME,
            )
        initial_tabs: list[Any] = []
        try:
            update_targets = getattr(browser, "update_targets", None)
            if update_targets is not None:
                await update_targets()
            for tab in list(getattr(browser, "tabs", [])):
                target = getattr(tab, "target", None)
                if str(getattr(target, "type_", "")) == "page":
                    initial_tabs.append(tab)
        except Exception as exc:  # noqa: BLE001 - 捕获失败只是少一项内存优化
            logger.debug("捕获启动初始标签页失败（忽略）: %s", exc)
        return cls(
            browser,
            options,
            profile_dir=profile_dir,
            owned_profile_dir=owned,
            proxy_forwarder=forwarder,
            initial_tabs=initial_tabs,
        )

    async def new_context(
        self, options: LaunchOptions | None = None
    ) -> NodriverContext:
        """创建（或复用）上下文。

        nodriver 的浏览器进程只有一个默认 profile，OAuth 持久化上下文场景由调用方
        通过 user_data_dir 在启动时注入，因此这里直接复用已有上下文（计划书 §4.1
        允许后端忽略 options 返回已有上下文）。
        """
        self._require_open()
        if self._context is not None:
            if options is not None:
                logger.debug("nodriver 后端复用已有上下文，忽略 new_context 的 options")
            return self._context
        self._context = NodriverContext(
            self._browser,
            options or self._options,
            initial_tabs=self._initial_tabs,
        )
        return self._context

    @property
    def cdp_endpoint(self) -> CdpEndpoint | None:
        """浏览器级 CDP 端点（可选能力：实例 relay 的上游连接用）。

        未启动 / 已关闭 / 老版本 nodriver 没有 websocket_url 时返回 None，
        调用方（实例层）据此回落到「无 relay」路径。
        """
        if self._closed:
            return None
        return cdp_endpoint_of(self._browser)

    async def close(self) -> None:
        """关闭全部页面并停止浏览器；临时 profile 目录一并清理。"""
        if self._closed:
            return
        self._closed = True
        context = self._context
        self._context = None
        if context is not None:
            await context._close_pages()
        try:
            self._browser.stop()
        except Exception as exc:  # noqa: BLE001 - 进程可能已经退出
            logger.debug("停止 nodriver 浏览器失败（忽略）: %s", exc)
        # Browser.stop() 内部用 create_task(aclose())，让出一个调度点让它跑起来
        await asyncio.sleep(0)
        forwarder = self._proxy_forwarder
        self._proxy_forwarder = None
        if forwarder is not None:
            await _stop_proxy_forwarder(forwarder)
        if self._owned_profile_dir and self._profile_dir:
            shutil.rmtree(self._profile_dir, ignore_errors=True)

    def _require_open(self) -> None:
        if self._closed:
            raise DriverError(
                DriverErrorKind.CLOSED,
                "浏览器已关闭",
                "driver.close() 之后不能再创建上下文",
                backend=BACKEND_NAME,
            )
