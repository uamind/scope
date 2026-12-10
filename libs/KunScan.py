import asyncio
import json
import os
import random
import re
import sys
import threading
from datetime import datetime
from functools import lru_cache
from pathlib import Path
from typing import Callable
from urllib.parse import urlsplit

import chardet
import httpx
from PySide6.QtCore import QSize, QThread
from PySide6.QtGui import QAction, QBrush, QColor, QIcon, QIntValidator, Qt
from PySide6.QtWidgets import (
    QAbstractItemView,
    QApplication,
    QCheckBox,
    QComboBox,
    QDockWidget,
    QFrame,
    QGridLayout,
    QGroupBox,
    QHeaderView,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPushButton,
    QSlider,
    QPlainTextEdit,
    QScrollArea,
    QSizePolicy,
    QStackedWidget,
    QTableWidget,
    QTableWidgetItem,
    QVBoxLayout,
    QWidget,
)
from screeninfo import get_monitors

from config.configs import (
    ANTI_DEBUG_JS_RELATIVE_PATH,
    APP_ALTERNATE_NAME_ZH,
    APP_DISPLAY_VERSION,
    APP_NAME,
    APP_NAME_ZH,
    DEFAULT_ASYNC_SLEEP_STEP_SECONDS,
    DEVICE_CONFIG_DATA_FILE,
    PAGE_GOTO_TIMEOUT_MS,
    SETTING_FILE_NAME,
    VISION_KEY_COOLDOWN_SECONDS,
    VISION_KEY_POOL_RPM,
    resolve_browser_driver,
)
from libs import Ruln, browser_paths, browser_settings, device_config, run_paths
from libs.browser_provision import api as browser_provision_api
from libs.auto_reply import AUTO_REPLY_TONE_PRESETS, AutoReplyConfig
from libs.automation_dispatcher import dispatch_automation_handler
from libs.browser_driver import LaunchOptions, open_session
from libs.browser_driver.preflight import (
    engine_mismatch_warnings,
    require_kernel_available,
)
from libs.browser_driver.selector import KERNEL_CHROMIUM, select_engine
from libs.automation_models import AutomationHandlerContext
from libs.automation_rule_loader import load_rules
from libs.automation_rule_matcher import (
    collect_page_signature,
    match_automation_rule,
)
from libs.captcha_solver import load_config as load_captcha_config
from libs.kunkun_engine.automation import (
    AutomationRunner,
    run_automation_rule_routing,
    wait_page_ready_for_automation,
)
from libs.kunkun_engine.context import TaskContext
from libs.kunkun_engine.planner import (
    build_simple_task_plan as _engine_build_simple_task_plan,
    calculate_simple_task_interval_bounds,
    normalize_slider_ratio_pair,
    random_int_values_by_ratio,
    select_devices_for_simple_plan as _engine_select_devices_for_simple_plan,
    select_numbers_with_ratio,
    validate_simple_ratio_pair,
)
from libs.kunkun_engine.proxy import (
    get_proxy_ip,
    parse_proxy_server,  # noqa: F401 - GUI 兼容再导出（tests/test_scan_mode.py 按 KunScan 取用）
    proxy_can_connect_target_url,
    proxy_uses_http,
    query_outbound_ip,
)
from libs.kunkun_engine.visit import (
    VisitDeps,
    async_task_sleep as _engine_async_task_sleep,
    goto_page_until_stable,
    normalize_target_url,
    perform_page_visit_sequence as _engine_perform_page_visit_sequence,
)
from libs.logtools import BASE_PATH, RUNNING_PATH, logger
from libs.simulateHuman import async_simulate_human_touch_interaction
from libs.task_report import build_task_report_path
from libs.theme_manager import install_theme_manager, is_light_theme_active
from ui.GUI_ui import Ui_Widget as GeneratedUiWidget

VERSION = APP_DISPLAY_VERSION


async def async_task_sleep(
    seconds, cancel_event=None, step=DEFAULT_ASYNC_SLEEP_STEP_SECONDS
):
    """异步可取消 sleep，避免关闭程序时任务还卡在长时间等待里。

    实现已下沉到 libs.kunkun_engine.visit；GUI 保留同名 async def 入口，
    既有调用点与 tests/test_kunkun_async_throttle.py 的 AST 约定保持不变。
    """
    return await _engine_async_task_sleep(seconds, cancel_event, step)


def sleep_for_task(seconds, cancel_event=None):
    return asyncio.run(async_task_sleep(seconds, cancel_event))


def parse_bool(value, default=False):
    if value is None:
        return default
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value != 0
    value = str(value).strip().lower()
    if value in {"1", "true", "yes", "on", "y", "是"}:
        return True
    if value in {"0", "false", "no", "off", "n", "否", ""}:
        return False
    return default


def should_use_wifi_net_type(wifi, proxy_select=False, en_net_type=False):
    """自动网络类型 + 第二代理时使用移动网络 UA，避免继续选 WIFI UA。"""
    wifi = parse_bool(wifi, wifi)
    proxy_select = parse_bool(proxy_select, proxy_select)
    en_net_type = parse_bool(en_net_type, en_net_type)
    if en_net_type and proxy_select:
        return False
    return wifi


# ── 方案 A · Ops 控制台外壳（导航 / 抽屉 / 参数分组 / 状态元数据）──────────────
# 说明：GUI.ui 属于纯结构文件，QSS 动态属性（uiRole/variant/badge/status/numeric）
# 统一在 configureShellRoles() 里写入，保证属性先于首次 polish 生效。
SHELL_NAV_ITEMS: tuple[tuple[str, int], ...] = (
    ("运行台", 0),
    ("任务", 1),
    ("设备池", 2),
    ("代理", 3),
    ("日志", 4),
    ("设置", 5),
)
# 56px 导航栏字形图标（与 SHELL_NAV_ITEMS 一一对应）：导航项显示「字形 + 2 字标签」，
# 完整名称仍保留在 item.text()/tooltip 里，避免 3 字标签在 56px 内换行。
SHELL_NAV_GLYPHS: tuple[str, ...] = ("▶", "☰", "⬢", "⇄", "✦", "⚙")

API_PAGE_INDEX = 6

TASK_TABLE_HEADERS: tuple[str, ...] = ("任务", "状态", "进度", "出口IP", "UA", "停留")

# 状态键 → (表格文案, glyph, badge 属性值)
TASK_STATUS_META: dict[str, tuple[str, str, str]] = {
    "wait": ("排队", "·", "wait"),
    "run": ("运行中", "●", "run"),
    "ok": ("成功", "✓", "ok"),
    "fail": ("失败", "✕", "fail"),
}

# 高级态 25 个核心参数按 8 组收纳（组名, 组成控件的 objectName 元组）。
# 口径：能直接决定一次任务取值的 25 个输入控件；随机 UA 等偏好开关与已下线的
# 软路由兼容项保留在原位，但不计入这 25 个。
ADVANCED_PARAM_GROUPS: tuple[tuple[str, str, tuple[str, ...]], ...] = (
    (
        "accessGroupBox",
        "访问与代理",
        ("urlLineEdit", "proxyUrlLineEdit", "proxyUrl2LineEdit", "noProxyCheckBox"),
    ),
    (
        "runtimeGroupBox",
        "任务参数",
        ("scanLowLineEdit", "scanHighLineEdit", "lowRemainLineEdit", "highRemainLineEdit"),
    ),
    (
        "intervalGroupBox",
        "间隔与次数",
        ("lowTaskTimeLineEdit", "highTaskTimeLineEdit", "taskCountLineEdit"),
    ),
    ("ratioGroupBox", "比例与设备", ("scanOneQSlider", "androidNumQSlider")),
    (
        "envGroupBox",
        "设备与环境",
        (
            "scanModeComboBox",
            "autoWindowCheckBox",
            "chromeCheckBox",
            "noEditWechatVerCheckBox",
        ),
    ),
    (
        "networkGroupBox",
        "网络与代理策略",
        (
            "netTypeCheckBox",
            "enNetTypeCheckBox",
            "proxySelectCheckBox",
            "gameModeCheckBox",
        ),
    ),
    (
        "autoReplyGroupBox",
        "自动化",
        ("captchaCheckBox", "simulateClickCheckBox"),
    ),
    ("limitsGroupBox", "标识与限制", ("tagLineEdit", "allowTestModeCheckBox")),
)

# 简易态默认可见的 6 个常用参数（目标 / 模式 / 数量 / 扫码上限 / 停留上限 / 普通代理）。
SIMPLE_PRIMARY_WIDGETS: tuple[str, ...] = (
    "simpleUrlLineEdit",
    "simpleScanModeComboBox",
    "simpleTaskCountLineEdit",
    "simpleScanMultiMaxLineEdit",
    "simpleDwellLongMaxLineEdit",
    "simpleProxyUrlLineEdit",
)

DETAIL_TAB_KEYS: tuple[str, ...] = ("info", "events", "result")


def apply_ui_properties(widget, **properties):
    """写入 QSS 动态属性并立即重新 polish。

    只在值不是 None 时写入，写入后立刻 unpolish/polish，避免“属性设置晚于样式
    计算”导致 QSS 选择器不命中；返回写入的属性名集合，便于测试断言。
    """
    applied = []
    for name, value in properties.items():
        if value is None:
            continue
        widget.setProperty(name, value)
        applied.append(name)
    if applied:
        style = widget.style()
        style.unpolish(widget)
        style.polish(widget)
    return tuple(applied)


@lru_cache(maxsize=2)
def load_shell_palette(theme: str = "dark") -> dict[str, str]:
    """读取 design/tokens.json 中外壳内联样式要用的颜色/圆角。

    导航栏与顶栏「界面模式」胶囊属于方案 A 的一次性细节，js/style_*.qss 是生成物
    （T1 禁止手改），所以这些样式在控件级收敛，颜色仍然只从令牌文件取；
    令牌缺失时返回空表，调用方退回全局 QSS 观感，不猜测色值。
    """
    tokens_file = Path(str(BASE_PATH), "design", "tokens.json")
    try:
        payload = json.loads(tokens_file.read_text(encoding="utf-8"))
        themes = payload["themes"]
        spec = themes.get(theme) or themes["dark"]
        return {
            "surface": str(spec["bg"]["surface"]),
            "base": str(spec["bg"]["base"]),
            "border": str(spec["border"]["subtle"]),
            "text": str(spec["text"]["primary"]),
            "muted": str(spec["text"]["muted"]),
            "accent": str(spec["accent"]["base"]),
            "soft": str(spec["status_soft"]["info"]),
            "hover": str(spec["status_soft"]["neutral"]),
            "radius": str(payload["radius"]["sm"]),
        }
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.info("读取外壳令牌失败，导航/模式控件退回全局 QSS: {}", exc)
        return {}


@lru_cache(maxsize=1)
def load_status_palette() -> dict[str, str]:
    """从 design/tokens.json 读取状态色（唯一来源），读不到就返回空表。

    表格状态列没有伪状态可选中，只能用前景色表达成功/失败；颜色仍取自令牌文件，
    避免桌面 Python 代码里再抄一份调色板。令牌缺失时整列退回纯文本，不做猜测。
    """
    tokens_file = Path(str(BASE_PATH), "design", "tokens.json")
    try:
        payload = json.loads(tokens_file.read_text(encoding="utf-8"))
        status = payload["themes"]["dark"]["status"]
        return {str(key): str(value) for key, value in status.items()}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        logger.info("读取设计令牌失败，任务表状态色退回纯文本: {}", exc)
        return {}


def build_simple_task_plan(*args, **kwargs):
    """GUI 入口：简易模式计划实现在 libs.kunkun_engine.planner。

    随机源固定取本模块 random，保证 tests/test_simple_mode.py 通过
    monkeypatch KunScan.random 注入固定随机数的既有语义不变。
    """
    kwargs.setdefault("rng", random)
    return _engine_build_simple_task_plan(*args, **kwargs)


def select_devices_for_simple_plan(*args, **kwargs):
    """GUI 入口：设备分配实现在 libs.kunkun_engine.planner，随机源同样取本模块 random。"""
    kwargs.setdefault("rng", random)
    return _engine_select_devices_for_simple_plan(*args, **kwargs)


def is_browserscan_url(url) -> bool:
    """BrowserScan 指纹检测站需要专用运行路径，避免通用注入污染检测结果。"""
    try:
        host = urlsplit(str(url or "")).hostname or ""
    except Exception:
        return False
    host = host.lower().strip(".")
    return host == "browserscan.net" or host.endswith(".browserscan.net")


async def perform_page_visit_sequence(
    app,
    context,
    page,
    url,
    link_count,
    low_remain,
    high_remain,
    tag,
    save_img,
    captcha_config,
    auto_reply_config=None,
    cancel_event=None,
    scan_mode="wechat",
    device=None,
    outbound_ip="",
    report_path=None,
):
    """GUI 入口：保持原签名，把当前模块级导航/睡眠实现注入引擎访问编排。

    访问编排的唯一实现位于 libs.kunkun_engine.visit；这里在调用时从本模块命名
    空间解析 goto_page_until_stable / async_task_sleep，保证既有 monkeypatch
    注入点（tests/test_visit_sequence.py）与 GUI 行为保持不变。
    """
    return await _engine_perform_page_visit_sequence(
        app,
        context,
        page,
        url,
        link_count,
        low_remain,
        high_remain,
        tag,
        save_img,
        captcha_config,
        auto_reply_config,
        cancel_event,
        scan_mode,
        device,
        outbound_ip,
        report_path,
        deps=VisitDeps(goto_page=goto_page_until_stable, sleep=async_task_sleep),
    )


def resource_path():
    """获取只读资源目录。

    PyInstaller onefile 使用 sys._MEIPASS；开发环境使用项目根目录。
    统一走 logtools.BASE_PATH，避免 libs/ 与打包资源目录规则不一致。
    """
    return str(BASE_PATH)


def app_data_path():
    """获取可写运行数据目录。

    开发环境和打包环境都统一走 logtools.RUNNING_PATH。
    打包后该路径是用户执行文件所在目录（macOS .app 为 .app 外层目录），
    logs、setting.ini 写在这里；任务产物（上粉记录 JSON、networkLog、截图）写进
    本目录下的 runs/（见 libs/run_paths.py），
    不写入 _MEIPASS、Contents/MacOS 或系统 Application Support。
    """
    return str(RUNNING_PATH)


PATH = resource_path()
FOLDER_PATH = app_data_path()
ANTI_JS_PATH = os.path.join(PATH, str(ANTI_DEBUG_JS_RELATIVE_PATH))

# 浏览器可执行文件路径：**惰性视图**（计划书 §4.4 / 缺口 P7）。
# 2.9.0 在这里写成 `BROWSER_PATH = browser_paths.resolve_firefox_path(PATH)`，导入期
# 求值一次；于是「应用内装好/下载完浏览器」必须重启才能被 GUI 看见（导入期冻结）。
# 惰性化不能只靠 PEP 562 的模块 __getattr__：那只覆盖 `KunScan.CHROME_PATH` 这类
# 属性访问，模块内部 `bool(CHROME_PATH)` 是全局名查找，会直接 NameError。
# 所以这里放一个「每次判断都现取当前值」的视图对象：bool() / str() / os.fspath() /
# 相等比较都会重新走 browser_provision 的新入口（过闸门 + 5s 进程内缓存 +
# 安装完成后 invalidate()），不重启即可用（AC-9）。
# 既有测试对这两个名字 `monkeypatch.setattr(KunScan, ...)` 仍然有效：真实属性被
# 临时替换，monkeypatch undo 时恢复的正是这个视图对象（不会退化成冻结字符串）。
class _LazyExecutablePath:
    """浏览器可执行文件路径的惰性视图（每次取值都重新解析，见上面的说明）。"""

    __slots__ = ("_label", "_resolver")

    def __init__(self, resolver: Callable[[], str | None], label: str = "") -> None:
        self._resolver = resolver
        self._label = label

    def _resolve(self) -> str | None:
        try:
            return self._resolver()
        except Exception:  # noqa: BLE001 - GUI 提示文案不允许因探测失败而崩
            return None

    def __bool__(self) -> bool:
        return bool(self._resolve())

    def __str__(self) -> str:
        return self._resolve() or ""

    def __fspath__(self) -> str:
        return self._resolve() or ""

    def __format__(self, format_spec: str) -> str:
        return format(str(self), format_spec)

    def __repr__(self) -> str:
        return f"<{self._label or 'lazy executable'}: {self._resolve()!r}>"

    def __eq__(self, other: object) -> bool:
        return self._resolve() == other

    def __hash__(self) -> int:
        return hash(self._resolve())


# ── 当前生效的浏览器设置（GUI ⇄ 供给层，t21）────────────────────────────────
# 惰性视图与状态刷新都要把 browserSource / browserPinnedVersion 传给供给层（t19），
# 但它们活在模块级、拿不到 Ui_Widget 实例，所以这里放一份「当前快照」：
# - GUI 在构造与每次 saveIni 时用 `browser_settings.from_attributes(self)` 刷新它；
# - 没有 GUI 的 headless 路径（CLI 之外的 headless 调用点）直接读 setting.ini，
#   按 (路径, mtime_ns, size) 缓存解析结果，改盘即失效。
# 假设：桌面端单窗口（一个 Widget）；测试每构造一个 Widget 都会覆盖快照。
BROWSER_SETTINGS_SNAPSHOT: "browser_settings.BrowserSettings | None" = None
_SETTINGS_FILE_CACHE: "tuple[tuple[str, int, int], browser_settings.BrowserSettings] | None" = (
    None
)


def publish_browser_settings(source: object) -> "browser_settings.BrowserSettings":
    """发布当前九键快照（source 可以是 Ui_Widget 或 BrowserSettings）；返回快照。"""
    global BROWSER_SETTINGS_SNAPSHOT
    if isinstance(source, browser_settings.BrowserSettings):
        snapshot = source
    else:
        snapshot = browser_settings.from_attributes(source, warn=_browser_settings_warn)
    BROWSER_SETTINGS_SNAPSHOT = snapshot
    return snapshot


def read_browser_settings_from_ini(
    path=None,
) -> "browser_settings.BrowserSettings":
    """读 setting.ini 的九键（按 mtime+size 缓存一次解析，改盘即失效）。"""
    global _SETTINGS_FILE_CACHE
    target = Path(cPath if path is None else path)
    try:
        info = target.stat()
        stamp = (str(target), info.st_mtime_ns, info.st_size)
    except OSError:
        stamp = (str(target), 0, 0)
    cached = _SETTINGS_FILE_CACHE
    if cached is not None and cached[0] == stamp:
        return cached[1]
    snapshot = browser_settings.read_ini(target, warn=_browser_settings_warn)
    _SETTINGS_FILE_CACHE = (stamp, snapshot)
    return snapshot


def current_browser_settings() -> "browser_settings.BrowserSettings":
    """当前生效的九键设置：GUI 快照优先，其次读 setting.ini（headless 调用点）。"""
    snapshot = BROWSER_SETTINGS_SNAPSHOT
    if snapshot is not None:
        return snapshot
    return read_browser_settings_from_ini()


def _current_executable(engine: str, *, base_path=None) -> str | None:
    """惰性视图的唯一落点：把 source / pinned 一起传给供给层（t19 签名）。"""
    settings = current_browser_settings()
    return browser_provision_api.current_executable(
        engine,
        base_path=base_path,
        source=settings.source,
        pinned=settings.pinned_version or None,
    )


BROWSER_PATH = _LazyExecutablePath(
    lambda: _current_executable(browser_provision_api.ENGINE_FIREFOX, base_path=PATH),
    label="BROWSER_PATH",
)
CHROME_PATH = _LazyExecutablePath(
    lambda: _current_executable(browser_provision_api.ENGINE_CHROMIUM),
    label="CHROME_PATH",
)


def is_qq_user_agent(user_agent: str | None) -> bool:
    """判断 UA 是否为 QQ/QQ 浏览器内置访问环境。"""
    ua = str(user_agent or "")
    return "QQ/" in ua or "MQQBrowser" in ua or " V1_AND_SQ_" in ua


def should_use_chromium_for_device(chrome: bool | None, device: dict) -> bool:
    """仅用户指定外部浏览器时使用 Chromium，否则 QQ 模式继续使用 Firefox 伪装。"""
    return bool(chrome)


# 内核选择（计划书 §4.2 / §5.2）：ini 与 GUI 共用一份三值枚举，缺省 auto（默认仍为 Firefox）。
BROWSER_ENGINE_AUTO = "auto"
BROWSER_ENGINE_CHROMIUM = "chromium"
BROWSER_ENGINE_FIREFOX = "firefox"
BROWSER_ENGINE_CHOICES = (
    BROWSER_ENGINE_AUTO,
    BROWSER_ENGINE_CHROMIUM,
    BROWSER_ENGINE_FIREFOX,
)
BROWSER_ENGINE_INI_KEY = "browserEngine"
LEGACY_CHROME_INI_KEY = "chrome"

# ── 浏览器供给 ini 九键（计划书 §8.1）─────────────────────────────────────────
# **单一来源**：这些问题在 t20 收敛到 `libs/browser_settings.py`（纯模块，无 Qt）——
# 常量、默认值、归一语义、warning 文案都只在那里写一份，GUI 与 CLI/API 共用，
# 避免「设置页一个默认值、CLI 另一个」这类分叉。
#
# 保留 `KunScan.BROWSER_*_INI_KEY` / `BROWSER_INI_DEFAULTS` 这些名字是刻意的：
# 既有测试与调用点按这个路径 import（见 tests/test_browser_settings.py 的对齐用例），
# 换名会把「谁能 import 谁」的约束扩散到全仓库。默认值用 dict 拷贝，避免有人就地
# 改动共享对象。
BROWSER_CHROME_PATH_INI_KEY = browser_settings.BROWSER_CHROME_PATH_INI_KEY
BROWSER_FIREFOX_PATH_INI_KEY = browser_settings.BROWSER_FIREFOX_PATH_INI_KEY
BROWSER_SOURCE_INI_KEY = browser_settings.BROWSER_SOURCE_INI_KEY
BROWSER_PINNED_VERSION_INI_KEY = browser_settings.BROWSER_PINNED_VERSION_INI_KEY
BROWSER_AUTO_INIT_INI_KEY = browser_settings.BROWSER_AUTO_INIT_INI_KEY
BROWSER_MIRROR_INI_KEY = browser_settings.BROWSER_MIRROR_INI_KEY
BROWSER_DOWNLOAD_PROXY_INI_KEY = browser_settings.BROWSER_DOWNLOAD_PROXY_INI_KEY
BROWSER_SETUP_SEEN_INI_KEY = browser_settings.BROWSER_SETUP_SEEN_INI_KEY

#: 来源（§3.3）：auto 交回默认判定；managed 只用托管安装；system 只用系统安装；
#: custom 只用 ini/环境变量显式指定的路径。
BROWSER_SOURCE_CHOICES: tuple[str, ...] = browser_settings.BROWSER_SOURCE_CHOICES
#: 自动初始化（§8.1）：ask 首次启动询问；always 直接装；never 永不自动装。
BROWSER_AUTO_INIT_CHOICES: tuple[str, ...] = browser_settings.BROWSER_AUTO_INIT_CHOICES
#: 下载走哪个代理（§5.4）：task 跟随任务代理、system 跟随系统代理、none 直连。
BROWSER_DOWNLOAD_PROXY_CHOICES: tuple[str, ...] = (
    browser_settings.BROWSER_DOWNLOAD_PROXY_CHOICES
)

#: 九键默认值：`creIni`（写默认文件）与 `saveIni`（保存白名单）都从这里展开。
BROWSER_INI_DEFAULTS: dict[str, str] = dict(browser_settings.BROWSER_INI_DEFAULTS)
BROWSER_INI_KEYS: tuple[str, ...] = tuple(browser_settings.BROWSER_INI_KEYS)

#: 向导三态（§6.1）：检测 → 选择 → 执行；ready / skipped 是执行后的终态。
BROWSER_WIZARD_DETECT = "detect"
BROWSER_WIZARD_CHOOSE = "choose"
BROWSER_WIZARD_INSTALL = "install"
BROWSER_WIZARD_READY = "ready"
BROWSER_WIZARD_SKIPPED = "skipped"
BROWSER_WIZARD_STATES: tuple[str, ...] = (
    BROWSER_WIZARD_DETECT,
    BROWSER_WIZARD_CHOOSE,
    BROWSER_WIZARD_INSTALL,
    BROWSER_WIZARD_READY,
    BROWSER_WIZARD_SKIPPED,
)
#: 状态 → 向导 QStackedWidget 的页序（检测 / 选择 / 执行三页）。
BROWSER_WIZARD_PAGE_INDEX: dict[str, int] = {
    BROWSER_WIZARD_DETECT: 0,
    BROWSER_WIZARD_CHOOSE: 1,
    BROWSER_WIZARD_INSTALL: 2,
    BROWSER_WIZARD_READY: 2,
    BROWSER_WIZARD_SKIPPED: 0,
}

#: 第 2 步的三个选项（§6.1）；skip 只写 browserSetupSeen，不改内核选择。
BROWSER_KERNEL_MANAGED_FIREFOX = "managed_firefox"
BROWSER_KERNEL_SYSTEM_CHROME = "system_chrome"
BROWSER_KERNEL_SKIP = "skip"
BROWSER_WIZARD_CHOICES: tuple[str, ...] = (
    BROWSER_KERNEL_MANAGED_FIREFOX,
    BROWSER_KERNEL_SYSTEM_CHROME,
    BROWSER_KERNEL_SKIP,
)

#: 顶部提示条八种文案（计划书 §6.3，今天 5 种 + 新增 3 种）。
#: 键集合被 tests/test_browser_provision_gui.py 锁定：改文案可以，增删键要同步计划书。
#: 显式写在模块级而不是散在分支里，是为了让「到底有几种」可数、可断言。
BROWSER_HINT_VARIANTS: dict[str, str] = {
    # 已选 Chrome 且可用：来源可能是系统 / 托管 / 自定义。
    "chrome_ready": "使用{brand} {version}（就绪）",
    # 可用但要提示：带隔离位（右键打开一次）、Edge 指纹差异、Rosetta 降权。
    "chrome_warning": "使用{brand} {version}（警告：{notes}）",
    "chrome_missing": "已选 Chrome · 未检测到 Chrome（将失败）",
    "managed_firefox_ready": "托管 Firefox {version}（就绪）",
    "firefox_ini": "配置文件已指定 Firefox",
    "default_firefox_ready": "默认 Firefox（当前可用）",
    "auto_fallback_chromium": "默认 Firefox · 未检测到 Firefox（自动切 Chrome）",
    "no_kernel": "未找到可用内核 · 点此初始化",
    # 第 9 种（t21）：browserSource 把来源收窄后，本机没有该来源的浏览器。
    # 重装/重启都不会变好，必须让用户看见「来源」这个变量——所以单列一种文案。
    "source_filtered": (
        "未找到{source_label}浏览器 · 当前 browserSource={source}"
        "（改回 auto 或先装一份对应来源的浏览器）"
    ),
}

#: source 取值的显示名（提示条/引擎表共用；auto 不单列，见 source_filtered）。
BROWSER_SOURCE_LABELS: dict[str, str] = {
    "managed": "托管",
    "system": "系统",
    "custom": "自定义",
}

#: 引擎表列（§6.2）：引擎 / 来源 / 版本 / 架构 / 路径 / 状态 / 最近校验。
BROWSER_TABLE_HEADERS: tuple[str, ...] = (
    "引擎",
    "来源",
    "版本",
    "架构",
    "路径",
    "状态",
    "最近校验",
)
#: 向导第 1 步的候选表：一屏看两个引擎的全部候选。
BROWSER_WIZARD_HEADERS: tuple[str, ...] = (
    "引擎",
    "候选（来源 / 版本 / 通道）",
    "路径",
    "状态",
)

#: 「设置」页在 uiPageStack 里的下标（§6.1 向导落点）。跟随 SHELL_NAV_ITEMS 推导，
#: 导航改顺序时不会再出现「向导跳到别的页」这类手抄数字的错。
BROWSER_SETTINGS_PAGE_INDEX: int = dict(SHELL_NAV_ITEMS)["设置"]

#: GUI 的浏览器动作注入点。键：status / manifest / install / probe / cleanup / prompt / version。
#: 缺省（空字典）= 走真实供给层；测试按需替换成假实现，因此 GUI 测试不碰注册表、
#: 不下载、不 fork 浏览器，也不依赖宿主机装了哪个内核。
BROWSER_GUI_HOOKS: dict[str, Callable[..., object]] = {}

#: 安装状态机（§5.2）状态 → 中文文案；GUI 只渲染，不再各写一份。
BROWSER_INSTALL_STATE_LABELS: dict[str, str] = {
    "idle": "空闲",
    "precheck": "预检",
    "downloading": "下载中",
    "verifying": "校验中",
    "extracting": "解压中",
    "registering": "登记中",
    "probing": "探针中",
    "retrying": "重试中",
    "ready": "就绪",
    "failed": "失败",
    "cancelled": "已取消",
}
#: 终态：见到其中之一就不必再补一条「安装结束」事件。
BROWSER_INSTALL_TERMINAL_STATES: tuple[str, ...] = ("ready", "failed", "cancelled")


#: 提示条状态着色：就绪 → success；可用但有告警 → warning；不可用/缺失 → danger。
BROWSER_HINT_STATUS: dict[str, str] = {
    "chrome_ready": "success",
    "chrome_warning": "warning",
    "chrome_missing": "danger",
    "managed_firefox_ready": "success",
    "firefox_ini": "info",
    "default_firefox_ready": "success",
    "auto_fallback_chromium": "warning",
    "no_kernel": "danger",
    "source_filtered": "danger",
}


def probe_browser_version(engine: str, candidate) -> str | None:
    """对单个候选跑闸门⑦（`--version`），返回版本号或 None。

    只在「候选缺版本」且「它是该引擎的选中项」时调用（§4.3：不为没选中的候选 fork）。
    失败一律返回 None —— 版本号是展示信息，不能因为它把可用内核判成不可用。
    """
    hook = BROWSER_GUI_HOOKS.get("version")
    if hook is not None:
        try:
            value = hook(engine, candidate)
        except Exception:  # noqa: BLE001 - 注入的探测失败按「未知」处理
            return None
        text = str(value or "").strip()
        return text or None

    try:
        from libs.browser_provision import types as provision_types
        from libs.browser_provision import validate as validate_mod

        host = provision_types.host_info()
        gate = validate_mod.check_version(
            str(getattr(candidate, "path", "") or ""),
            host.platform_name,
            timeout=2.0,
        )
    except Exception as exc:  # noqa: BLE001 - fork 失败不能把设置页带崩
        logger.debug("版本探测失败（按未知处理）：{}", exc)
        return None
    return gate.version if gate.ok else None


#: 下载类失败的机读原因（§7.2 的 details.reason）。这四类必须把「两条出路」写进文案：
#: 国内网络首次初始化踩的就是它们（verify 报告 §5 F2），只说「失败」等于让用户自己猜。
BROWSER_DOWNLOAD_FAILURE_CODES: tuple[str, ...] = (
    "download_failed",
    "offline_artifact_missing",
    "checksum_mismatch",
    "disk_full",
)

#: 四类下载失败的「缺什么 / 为什么」首段（§1.5 判断三的第一段，逐类给不同解释）。
BROWSER_DOWNLOAD_FAILURE_HEADS: dict[str, str] = {
    "download_failed": "下载 {label} 失败（{target}）：download_failed",
    "offline_artifact_missing": (
        "离线包缺失：{label}（{target}）的安装包不在离线目录：offline_artifact_missing"
    ),
    "checksum_mismatch": (
        "校验失败：{label}（{target}）下载包的摘要与版本矩阵不一致：checksum_mismatch"
    ),
    "disk_full": "磁盘空间不足：{label}（{target}）装不下这个版本：disk_full",
}

#: 下载失败的两条出路（键名与 setting.ini 逐字一致，§5.4 / §8.1）。
#: 这是**文案**，不是新的 ini 键：九键集合不变（见 tests 的 BROWSER_INI_KEYS 断言）。
BROWSER_DOWNLOAD_EXITS: str = (
    "browserMirror=<https 镜像>（国内网络优先；也可在设置页「镜像地址」里填）"
    "；browserDownloadProxy=system（走系统/环境代理；默认 task 在安装场景等价直连）"
)


def browser_failure_hint(
    engine: str,
    reason: str = "",
    *,
    platform_label: str = "",
    arch: str = "",
    code: str = "",
) -> str:
    """§1.5 判断三的三段式失败文案：缺什么 / 一条可执行命令 / 一个界面入口。

    下载失败、探针失败、任务前缺内核三处共用同一份口径——只写「请安装 Chrome」
    等于把用户推回「自己解决」，这是缺口 P9。

    `code` 是机读原因（`download_failed` / `offline_artifact_missing` /
    `checksum_mismatch` / `disk_full` 等）：四类下载失败会换一条首段，并在第二段同时
    给出 `browserMirror` 与 `browserDownloadProxy=system` 两条出路（t26 / F2）；
    其它原因保持原样（仍是「缺少 X」首段 + 命令 + 界面）。
    """
    panel = _browser_panel()
    label = panel.ENGINE_LABELS.get(engine, engine or "内核")
    target = "/".join(part for part in (platform_label, arch) if part) or "当前平台"
    engine_arg = (
        engine
        if engine in (BROWSER_ENGINE_CHROMIUM, BROWSER_ENGINE_FIREFOX)
        else BROWSER_ENGINE_FIREFOX
    )
    detail = str(reason or "").strip()

    if code in BROWSER_DOWNLOAD_FAILURE_CODES:
        head = BROWSER_DOWNLOAD_FAILURE_HEADS[code].format(label=label, target=target)
        # 首段已经点了机读原因，detail 只补人读说明（重复时不再追加）。
        if detail and detail != code:
            head = f"{head}（{detail}）"
        if code == "offline_artifact_missing":
            # 离线场景的唯一可行命令是 --offline-dir（先给镜像只会让人多绕一圈）。
            command = (
                f"python main.py --browser-setup --engine {engine_arg}"
                " --offline-dir <zip 目录>"
            )
        else:
            command = (
                f"python main.py --browser-setup --engine {engine_arg}"
                " --mirror <https 镜像>（离线：--offline-dir <zip 目录>）"
            )
        return " · ".join(
            (
                head,
                f"命令：{command}；设置项：{BROWSER_DOWNLOAD_EXITS}",
                "界面：设置 → 浏览器 → 「下载或更新」或走向导",
            )
        )

    head = f"缺少 {label}（{target}）"
    text = detail
    if code and code not in text:
        text = f"{code}（{text}）" if text else code
    if text:
        head = f"{head}：{text}"
    return " · ".join(
        (
            head,
            f"命令：python main.py --browser-setup --engine {engine_arg}"
            "（离线：--offline-dir <zip 目录>）",
            "界面：设置 → 浏览器 → 「下载或更新」或走向导",
        )
    )


def format_bytes(size: object) -> str:
    """字节数 → `1.2 MB`（进度 / 速度 / 剩余时间共用一份口径）。"""
    try:
        value = float(max(0, int(size or 0)))
    except (TypeError, ValueError):
        return "0 B"
    for unit in ("B", "KB", "MB", "GB"):
        if value < 1024 or unit == "GB":
            return f"{value:.0f} {unit}" if unit == "B" else f"{value:.1f} {unit}"
        value /= 1024
    return f"{value:.1f} GB"


def _browser_settings_warn(message: str) -> None:
    """把 browser_settings 的告警转回 KunScan 的 logger。

    转一手是刻意的：既有测试用 `monkeypatch.setattr(KunScan, "logger", recorder)`
    收集文案，如果让 browser_settings 直接用它自己的 loguru，这些断言会静默失效。
    """
    logger.warning(message)


def _silent_warn(message: str) -> None:  # noqa: ARG001 - 明确丢弃（见 normalize_browser_engine）
    """吞掉一条告警：只用于「调用方已经打过更具体告警」的归一函数。"""


def normalize_browser_source(value: object) -> str:
    """`browserSource` → auto / managed / system / custom（§8.1，委托 browser_settings）。"""
    return browser_settings.normalize_browser_source(value, warn=_browser_settings_warn)


def normalize_browser_auto_init(value: object) -> str:
    """`browserAutoInit` → ask / always / never（§6.1 的触发条件）。"""
    return browser_settings.normalize_browser_auto_init(value, warn=_browser_settings_warn)


def normalize_browser_download_proxy(value: object) -> str:
    """`browserDownloadProxy` → task / system / none（§5.4）。"""
    return browser_settings.normalize_browser_download_proxy(
        value, warn=_browser_settings_warn
    )


def normalize_browser_setup_seen(value: object) -> str:
    """`browserSetupSeen` → "0" / "1"（向导是否已展示）。真值写法统一归一。"""
    return browser_settings.normalize_browser_setup_seen(value, warn=_browser_settings_warn)


def normalize_browser_path(value: object) -> str:
    """`browserChromePath` / `browserFirefoxPath`：仅去空白与包裹引号。"""
    return browser_settings.normalize_browser_path(value)


def normalize_browser_pinned_version(value: object) -> str:
    """`browserPinnedVersion`：留空 = 已装最高；非空按字面比较，不做归一。"""
    return browser_settings.normalize_browser_pinned_version(value)


def normalize_browser_mirror(value: object) -> str:
    """`browserMirror`：只认 http(s) 前缀；非法值回落空（= 官方源）。

    http 镜像保留但打 warning：是否允许由供给层按
    `SCOPE_ALLOW_INSECURE_BROWSER_MIRROR=1` 决定（§5.4），GUI 不替用户拍板。
    """
    return browser_settings.normalize_browser_mirror(value, warn=_browser_settings_warn)


def _browser_panel():
    """惰性取展示层（ui/browser_panel.py 无 Qt / 无 IO，重复 import 无成本）。"""
    from ui import browser_panel

    return browser_panel


class BrowserInstallEventView:
    """GUI 侧的安装事件视图：字段与 T4 的 `InstallEvent` 一致。

    不直接 import `install.InstallEvent` 是刻意的：GUI 顶层不该把下载/解压依赖拉进
    启动链路（与 §3.1「获取层跑在子进程」同一个取舍）。`applyBrowserInstallEvent`
    只用 getattr 读字段，所以真实 InstallEvent 与本视图可以混用。
    """

    __slots__ = ("state", "message", "bytes_done", "bytes_total", "reason", "attempt")

    def __init__(
        self,
        state: str,
        message: str = "",
        bytes_done: int = 0,
        bytes_total: int | None = None,
        reason: str = "",
        attempt: int = 0,
    ) -> None:
        self.state = state
        self.message = message
        self.bytes_done = bytes_done
        self.bytes_total = bytes_total
        self.reason = reason
        self.attempt = attempt

    def __repr__(self) -> str:  # pragma: no cover - 仅日志/调试
        return (
            f"<BrowserInstallEvent {self.state} {self.bytes_done}"
            f"/{self.bytes_total} {self.reason}>"
        )


def collect_browser_status() -> object | None:
    """候选全表（§6.2 引擎表 / §6.3 提示条的数据源）；失败降级为 None。

    只读、零写盘：`api.status()` 本身不缓存、不落盘，GUI 侧再缓存一份实例级副本，
    避免每次刷新提示条都重新枚举（macOS 上实测约 30ms）。
    """
    hook = BROWSER_GUI_HOOKS.get("status")
    try:
        if hook is not None:
            return hook()
        # source / pinned 必须传下去（t19）：否则设置页显示的候选与真实启动判定不一致。
        settings = current_browser_settings()
        return browser_provision_api.status(
            source=settings.source,
            pinned=settings.pinned_version or None,
        )
    except Exception as exc:  # noqa: BLE001 - 枚举失败不能把设置页带崩
        logger.warning("浏览器候选枚举失败（设置页按「未检测」显示）：{}", exc)
        return None


def collect_browser_manifest() -> dict:
    """`browsers/manifest.json` 的只读视图：path / state / installs[]。

    读路径绝不写盘（§3.5）：文件缺失时返回 `state="missing"`，损坏时由
    `manifest.load` 内部降级为空清单（GUI 只显示「未登记」）。
    """
    hook = BROWSER_GUI_HOOKS.get("manifest")
    if hook is not None:
        try:
            return dict(hook() or {})
        except Exception as exc:  # noqa: BLE001 - 注入的目录视图失败按缺失处理
            logger.debug("manifest 视图注入失败：{}", exc)
            return {"path": "", "state": "missing", "installs": []}

    try:
        from libs.browser_provision import manifest as manifest_module
    except Exception as exc:  # noqa: BLE001 - 清单层未落地时按缺失处理
        logger.debug("清单层不可用：{}", exc)
        return {"path": "", "state": "missing", "installs": []}

    try:
        root = manifest_module.browsers_dir()
        path = manifest_module.manifest_path(root)
        data = manifest_module.load(root)
    except Exception as exc:  # noqa: BLE001 - 清单损坏只影响「读到几个版本」
        return {"path": "", "state": "missing", "installs": [], "error": str(exc)}

    installs: list[dict] = []
    for engine in (BROWSER_ENGINE_CHROMIUM, BROWSER_ENGINE_FIREFOX):
        section = data.engine(engine)
        for record in section.installs:
            absolute = ""
            try:
                absolute = str(record.abs_path(root))
            except Exception:  # noqa: BLE001 - 逃逸路径按空处理
                absolute = ""
            installs.append(
                {
                    "engine": engine,
                    "version": record.version,
                    "status": record.status,
                    "verified_at": record.verified_at,
                    "installed_at": record.installed_at,
                    "selected": section.selected == record.version,
                    "path": absolute,
                }
            )
    return {
        "path": str(path),
        "state": "ok" if path.is_file() else "missing",
        "installs": installs,
    }


def default_browser_install(spec: dict, emit: Callable[[object], None]) -> object:
    """真实安装：走 T4 的 `install()` 状态机（缺版本矩阵表 → 失败并在 UI 说明）。"""
    from libs.browser_provision import api as provision_api
    from libs.browser_provision import cli as cli_mod
    from libs.browser_provision import install as install_mod

    table = cli_mod.load_lock_table()
    if table is None:
        raise RuntimeError(
            "缺少版本矩阵表 browsers.lock.json：可以先用 "
            "--browser-setup --dry-run --print-urls 查看将要下载的地址"
        )
    result = install_mod.install(
        install_mod.InstallOptions(
            engine=str(spec.get("engine") or BROWSER_ENGINE_FIREFOX),
            version=spec.get("version") or None,
            mirror=spec.get("mirror") or None,
            offline_dir=spec.get("offline_dir") or None,
            skip_probe=bool(spec.get("skip_probe")),
            download_proxy=normalize_browser_download_proxy(
                spec.get("download_proxy") or "task"
            ),
        ),
        browsers_root=cli_mod.browsers_root(),
        lock_table=table,
        events=emit,
        prober=None if spec.get("skip_probe") else cli_mod.default_prober,
    )
    provision_api.invalidate(str(spec.get("engine") or ""))
    return result


def default_browser_probe(engine: str, path: str) -> object:
    """真启动探针（§4.3 闸门⑧）：与 CLI / /healthz 同源。"""
    from libs.browser_provision import cli as cli_mod

    return cli_mod.default_prober(engine, path)


def default_browser_cleanup() -> tuple:
    """清理旧版本（§5.5）：只删 >24h 的 `*.part` / `*.tmp-*`。"""
    from libs.browser_provision import cli as cli_mod
    from libs.browser_provision import install as install_mod

    return install_mod.cleanup_stale(cli_mod.browsers_root())


def normalize_browser_engine(value: object) -> str:
    """把 ini/GUI 的内核选择归一为 auto/chromium/firefox 三值之一。

    非法值（True、chrome、空串等）一律回落 auto，也就是默认的 Firefox。这里必须
    显式比对枚举，不能写 bool(value)——getIni 写进来的永远是字符串，bool("False")
    是 True，老代码因此把 chrome = False 反切成 Chromium。

    实现委托 `browser_settings.normalize_browser_engine`（单一来源），但 warning 传空实现：
    `getIni` 读到非法值时已经打过一条更具体的告警（带「不会被当成 Chrome 使用」），
    这里再打一遍只会让一个手抖的配置刷两条日志。
    """
    return browser_settings.normalize_browser_engine(value, warn=_silent_warn)


async def open_browser_driver(
    *,
    url,
    proxy,
    device,
    chrome,
    headless,
    window_position=None,
):
    """按计划书 §3.2 选择内核/后端并启动浏览器（GUI 两处启动点共用）。

    - chrome 是 GUI「外部浏览器」勾选框，映射为 engine=chromium，否则 auto；
    - BrowserScan 检测页：auto 下由 select_engine 的 R4 规则强制回退 Firefox，
      显式选择 Chrome 时尊重选择（两种语义各打一条日志，计划书 §4.4 冲突 1）；
    - 启动前用 require_kernel_available 校验选定的内核本机是否可用，缺哪个就报哪个，
      不静默换内核（计划书 §4.4 冲突 3）；显式选择撞上 BrowserScan 站或 iOS 设备时
      额外打 warning（engine_mismatch 语义，计划书 §4.4 冲突 1/2）；
    - 代理原文直接交给驱动层（scheme 解析与归一化都在后端完成），指纹 seed 仍由
      调用方用原始字符串拼接，保证与迁移前一致；
    - GUI 的 --window-position 只追加给 Chromium（迁移前 Firefox 分支没有该参数）。
    """
    target_is_browserscan = is_browserscan_url(url)
    firefox_available = bool(BROWSER_PATH)
    chrome_available = bool(CHROME_PATH)
    kernel, backend = select_engine(
        engine="chromium" if chrome else "auto",
        driver_pref=resolve_browser_driver(),
        chrome_flag=bool(chrome),
        target_url=url,
        proxy=proxy,
        firefox_available=firefox_available,
    )
    # BrowserScan 站两种语义各一条日志：auto 强制 Firefox / 显式选择按用户执行。
    if target_is_browserscan:
        if kernel == KERNEL_CHROMIUM:
            logger.info(
                "BrowserScan 检测页：已按显式选择执行 Chrome（自动模式会强制使用 Firefox）"
            )
        else:
            logger.info(
                "BrowserScan 检测页：自动模式强制使用 Firefox，在指纹浏览器移动版完整伪装基础上检测"
            )
    # 启动前可用性检查：缺哪个内核就报哪个，不静默改内核（计划书 §4.4 冲突 3）。
    require_kernel_available(kernel, chrome_available, firefox_available)
    for warning in engine_mismatch_warnings(
        kernel,
        explicit_chromium=bool(chrome),
        target_is_browserscan=target_is_browserscan,
        user_agent=str((device or {}).get("userAgent") or ""),
    ):
        logger.warning("内核冲突: {}", warning)
    browser_args = ()
    if chrome and not target_is_browserscan and window_position is not None:
        browser_args = (
            f"--window-position={window_position[0]},{window_position[1]}",
        )
    logger.info("浏览器驱动: kernel={} backend={}", kernel, backend)
    return await open_session(
        LaunchOptions(
            engine=kernel,
            kernel=kernel,
            driver=backend,
            headless=bool(headless),
            proxy=proxy,
            browser_args=browser_args,
            device_record=device,
            timeout_ms=PAGE_GOTO_TIMEOUT_MS,
            target_url=url,
        ),
        target_url=url,
        firefox_available=firefox_available,
    )


exe_file_path = sys.argv[0]
ts = {}
tp = {}


def load_stylesheet(app, main_window=None):
    """安装自适应主题管理器，自动跟随系统深浅色模式。"""
    return install_theme_manager(app, PATH, main_window, logger)


def generate_random_number(min_digits, max_digits):
    # 计算最小值和最大值
    min_value = 10 ** (min_digits - 1)
    max_value = 10**max_digits - 1

    # 生成随机数
    return random.randint(min_value, max_value)


def get_screen_size():
    monitor = get_monitors()[0]
    return monitor.width, monitor.height


def calculate_partitions(width=500, height=500):
    screen_width, screen_height = get_screen_size()
    num_partitions_x = screen_width // width + (1 if screen_width % width > 400 else 0)
    num_partitions_y = screen_height // height + (
        1 if screen_height % height > 400 else 0
    )
    return num_partitions_x, num_partitions_y


# 屏幕分区与窗口槽位缓存：模块 import 期不探测显示器，首次真正需要窗口分区时才计算。
# 这样服务进程（无显示器、无 Qt 实例的机器）也能安全 import 本模块并规划任务。
_SCREEN_PARTITIONS_CACHE: tuple[int, int] | None = None
_SCREEN_SLOTS_CACHE: list[bool] | None = None


def get_partition_coordinates(partition_number, width=500, height=500):
    """按分区号换算出窗口左上角坐标。

    默认 500x500 尺寸直接复用惰性分区缓存，保证坐标与窗口槽位数取自同一次屏幕探测；
    自定义尺寸时按原算法现算。屏幕探测失败时回退为单列布局，不抛异常。
    """
    if (width, height) == (500, 500):
        num_partitions_x, _ = get_screen_partitions()
    else:
        try:
            num_partitions_x, _ = calculate_partitions(width, height)
        except Exception as exc:  # noqa: BLE001 - 屏幕探测失败不允许影响任务创建
            logger.warning("屏幕分区探测失败，窗口坐标回退为单列布局: {}", exc)
            num_partitions_x = 1
    x = (partition_number % num_partitions_x) * width
    y = (partition_number // num_partitions_x) * height
    return x, y


def get_screen_partitions() -> tuple[int, int]:
    """惰性获取当前屏幕可容纳的窗口分区数，返回 (x, y)。

    首次调用才探测屏幕并缓存结果；探测失败（无显示器、远程会话、权限受限等）
    时安全回退为 (1, 1)，不抛异常，避免服务进程因环境差异无法启动。
    """
    global _SCREEN_PARTITIONS_CACHE
    if _SCREEN_PARTITIONS_CACHE is None:
        try:
            _SCREEN_PARTITIONS_CACHE = calculate_partitions()
        except Exception as exc:  # noqa: BLE001 - 屏幕探测失败不允许影响服务启动
            logger.warning("屏幕分区探测失败，回退为单窗口分区: {}", exc)
            _SCREEN_PARTITIONS_CACHE = (1, 1)
    return _SCREEN_PARTITIONS_CACHE


def get_screen_slots() -> list[bool]:
    """惰性获取窗口槽位占用表（False 表示空闲），首次调用计算并缓存。

    槽位沿用现有约定比分区总数少一个（0 号位置留给主窗口），且至少保留 1 个槽位；
    屏幕探测失败时即回退为单槽位，不抛异常。
    """
    global _SCREEN_SLOTS_CACHE
    if _SCREEN_SLOTS_CACHE is None:
        num_partitions_x, num_partitions_y = get_screen_partitions()
        slot_count = max(1, num_partitions_x * num_partitions_y - 1)
        _SCREEN_SLOTS_CACHE = [False for _ in range(slot_count)]
    return _SCREEN_SLOTS_CACHE


def reset_screen_caches() -> None:
    """清空屏幕分区/槽位缓存，供测试或运行期分辨率变化后重新探测。"""
    global _SCREEN_PARTITIONS_CACHE, _SCREEN_SLOTS_CACHE
    _SCREEN_PARTITIONS_CACHE = None
    _SCREEN_SLOTS_CACHE = None


class Worker(QThread):
    def __init__(self, parent=None):
        super(Worker, self).__init__(parent)
        self.workerFunction: Callable[["Worker"], None] | None = None
        self.paused = False
        self.running = True
        self.cancel_event = threading.Event()
        self._child_threads = []
        self._child_threads_lock = threading.Lock()

    # 暂停
    def pause(self):
        logger.info("线程暂停")
        self.paused = True

    # 恢复
    def resume(self):
        logger.info("线程恢复")
        self.paused = False

    # 取消
    def cancel(self):
        logger.info("线程取消")
        self.paused = False
        self.running = False
        self.cancel_event.set()

    def register_child_thread(self, thread):
        with self._child_threads_lock:
            self._child_threads.append(thread)

    def join_child_threads(self, timeout=5.0):
        with self._child_threads_lock:
            child_threads = list(self._child_threads)
        for thread in child_threads:
            if thread.is_alive():
                thread.join(timeout)

    def stop_and_wait(self, timeout_ms=130000):
        self.cancel()
        self.quit()
        if self.isRunning() and not self.wait(timeout_ms):
            logger.info("线程等待超时，仍在后台清理资源")
        return not self.isRunning()

    def run(self):
        try:
            if self.workerFunction:
                self.workerFunction(self)
            self.join_child_threads()
        except Exception as e:
            logger.exception("线程执行异常: {}", e)
        finally:
            self.running = False
            self.cancel_event.set()
            logger.info("执行完毕")


class Ui_Widget(QWidget):
    accessGroupBox: QGroupBox
    accessLayout: QGridLayout
    addTaskButton: QPushButton
    androidCountLabel: QLabel
    androidDeviceConutLabel: QLabel
    androidNumQSlider: QSlider
    autoReplyGroupBox: QGroupBox
    autoReplyLayout: QGridLayout
    autoWindowCheckBox: QCheckBox
    recordAutomationCheckBox: QCheckBox
    simulateClickCheckBox: QCheckBox
    simulateClickRateLabel: QLabel
    simulateClickRateQSlider: QSlider
    simulateClickRateTitleLabel: QLabel
    cTimeLabel: QLabel
    captchaCheckBox: QCheckBox
    captchaRateLabel: QLabel
    captchaRateQSlider: QSlider
    captchaRateTitleLabel: QLabel
    captchaReplyInputAbsorbCheckBox: QCheckBox
    chromeCheckBox: QCheckBox
    countLabel: QLabel
    curlButton: QPushButton
    enNetTypeCheckBox: QCheckBox
    envGroupBox: QGroupBox
    envLayout: QGridLayout
    gameModeCheckBox: QCheckBox

    highRemainLineEdit: QLineEdit
    highTaskRemainLabel: QLabel
    highTaskTimeLineEdit: QLineEdit
    lowRemainLabel: QLabel
    lowRemainLineEdit: QLineEdit
    lowTaskRemainLabel: QLabel
    lowTaskTimeLineEdit: QLineEdit
    netTypeCheckBox: QCheckBox
    noEditWechatVerCheckBox: QCheckBox
    noProxyCheckBox: QCheckBox
    numLable: QLabel
    openWrtCheckBox: QCheckBox
    openWrtGroupBox: QGroupBox
    openWrtIDLabel: QLabel
    openWrtIDLineEdit: QLineEdit
    openWrtIPLabel: QLabel
    openWrtIPLineEdit: QLineEdit
    openWrtLayout: QGridLayout
    openWrtTextLabel: QLabel
    openWrtTextLineEdit: QLineEdit
    overLabel: QLabel
    overLabel2: QLabel
    proxySelectCheckBox: QCheckBox
    proxyUrl2Label: QLabel
    proxyUrl2LineEdit: QLineEdit
    proxyUrlLabel: QLabel
    proxyUrlLineEdit: QLineEdit
    randomCheckBox: QCheckBox
    rootLayout: QVBoxLayout
    simpleAccessGroupBox: QGroupBox
    simpleAddTaskButton: QPushButton
    simpleConfigPage: QWidget
    simpleDeviceRatioLabel: QLabel
    simpleDeviceRatioSlider: QSlider
    simpleDeviceRatioValueLabel: QLabel
    simpleDwellLongMaxLineEdit: QLineEdit
    simpleDwellRatioLabel: QLabel
    simpleDwellRatioSlider: QSlider
    simpleDwellRatioValueLabel: QLabel
    simpleGameModeCheckBox: QCheckBox
    simpleMaxIntervalMaxLineEdit: QLineEdit
    simpleMaxIntervalMinLineEdit: QLineEdit
    simpleMinIntervalMaxLineEdit: QLineEdit
    simpleMinIntervalMinLineEdit: QLineEdit
    simpleNoProxyCheckBox: QCheckBox
    simplePageLayout: QVBoxLayout
    simpleProxyRatioLabel: QLabel
    simpleProxyRatioSlider: QSlider
    simpleProxyRatioValueLabel: QLabel
    simpleProxyUrl2Label: QLabel
    simpleProxyUrl2LineEdit: QLineEdit
    simpleProxyUrlLabel: QLabel
    simpleProxyUrlLineEdit: QLineEdit
    simpleQuickGridFrame: QFrame
    simpleRatioGroupBox: QGroupBox
    simpleRatioLayout: QGridLayout
    simpleRunGroupBox: QGroupBox
    simpleScanModeComboBox: QComboBox
    simpleScanMultiMaxLineEdit: QLineEdit
    simpleScanRatioLabel: QLabel
    simpleScanRatioSlider: QSlider
    simpleScanRatioValueLabel: QLabel
    simpleTagLineEdit: QLineEdit
    simpleTaskCountLineEdit: QLineEdit
    simpleTaskIntervalRatioLabel: QLabel
    simpleTaskIntervalRatioSlider: QSlider
    simpleTaskIntervalRatioValueLabel: QLabel
    simpleUrlLineEdit: QLineEdit
    runtimeGroupBox: QGroupBox
    runtimeLayout: QGridLayout
    scanCountLable: QLabel
    scanHighLineEdit: QLineEdit
    scanLowLineEdit: QLineEdit
    scanModeComboBox: QComboBox
    scanModeLabel: QLabel
    scanOneCountLabel: QLabel
    scanOneLabel: QLabel
    scanOneQSlider: QSlider
    secondLabel: QLabel
    secondLabel2: QLabel
    secondLabel3: QLabel

    tableWidget: QTableWidget
    tagLineEdit: QLineEdit
    taskCountLineEdit: QLineEdit
    test2Button: QPushButton
    testButton: QPushButton

    urlLabel: QLabel
    urlLineEdit: QLineEdit
    windowTextLabel: QLabel

    # 方案 A 外壳（T3）：顶部状态条 / 56px 左导航 / 7 页页面栈 / 右侧详情抽屉
    brandLabel: QLabel
    apiStatusBadge: QLabel
    devicePoolBadge: QLabel
    queueBadge: QLabel
    browserHintLabel: QLabel
    topBarFrame: QFrame
    topRunButton: QPushButton
    topPreviewButton: QPushButton
    uiNavRail: QFrame
    uiNavList: QListWidget
    uiPageStack: QStackedWidget
    runPage: QWidget
    tasksPage: QWidget
    devicesPage: QWidget
    proxiesPage: QWidget
    logsPage: QWidget
    settingsPage: QWidget
    apiPage: QWidget
    runScrollArea: QScrollArea
    runScrollContent: QWidget
    runValidationLabel: QLabel
    runModeHintLabel: QLabel
    taskTableWidget: QTableWidget
    taskEmptyState: QLabel
    taskSummaryLabel: QLabel
    allowTestModeCheckBox: QCheckBox
    simpleMoreToggleButton: QPushButton
    uiDetailDock: QDockWidget
    detailDockBody: QWidget
    detailTabStack: QStackedWidget
    detailTabInfoButton: QPushButton
    detailTabEventsButton: QPushButton
    detailTabResultButton: QPushButton
    detailCloseButton: QPushButton
    detailStatusBadge: QLabel
    detailTaskIdLabel: QLabel
    detailTargetLabel: QLabel
    detailProgressLabel: QLabel
    detailExitIpLabel: QLabel
    detailUserAgentLabel: QLabel
    detailDwellLabel: QLabel
    detailStartTimeLabel: QLabel
    detailEventList: QListWidget
    detailEventEmptyLabel: QLabel
    detailResultView: QPlainTextEdit
    detailResultEmptyLabel: QLabel
    _generated_ui: GeneratedUiWidget

    # 参数
    def __init__(self):
        super().__init__()
        self.url = ""
        self.proxyUrl = ""
        self.proxyUrl2 = ""
        self.lowCount = 1  # 访问最小次数
        self.highCount = 3  # 访问最大次数
        self.linkOne = 0.7  # 访问一次比例(0-1)
        self.androidCount = 0.7  # 安卓设备比例(0-1)
        self.lowRemain = 10  # 最小停留时间
        self.highRemain = 30  # 最大停留时间
        self.lowTaskTime = 10  # 最小任务执行间隔
        self.highTaskTime = 15  # 最大任务执行间隔
        self.taskCount = 10  # 执行任务次数
        self.tag = None
        self.autoQueery = True
        self.page = None
        self.wifi = True  # 使用Wifi UA
        self.noProxy = False  # 不使用代理
        self.proxySelect = False
        self.gameMode = False
        self.enNetType = True
        self.androidWechatVer = ""  # 安卓微信版本
        self.iphoneWechatVer = ""  # 苹果微信版本
        self.noEditWechatVer = True  # 不修改微信版本
        self.openWrt = False  # 是否使用软路由
        self.openWrtIP = ""  # 软路由地址
        self.openWrtID = ""  # 软路由节点配置ID
        self.openWrtText = ""  # 软路由访问控制配置备注
        self.token = ""
        self.icon = ""
        self.bs = False
        self.scanMode = "wechat"
        self.setScanMode("wechat")
        # 勾选态的唯一真相是 UI（setChecked 不触发 clicked）；这里与 browserEngine 同步。
        self.chrome = False
        # 内核选择：必须在 getIni 之前声明，否则 getIni 的 hasattr 过滤会静默丢掉 ini 里的值。
        # auto = 默认（Firefox 优先）；chromium = 勾选「使用 Chrome」；firefox = ini 显式指定。
        self.browserEngine = BROWSER_ENGINE_AUTO
        # 浏览器供给九键（§8.1）：默认值与 BROWSER_INI_DEFAULTS 逐字一致，且在 getIni
        # 之前声明——否则 getIni 的 hasattr 过滤会静默丢掉 ini 里的值。
        self.browserChromePath = BROWSER_INI_DEFAULTS[BROWSER_CHROME_PATH_INI_KEY]
        self.browserFirefoxPath = BROWSER_INI_DEFAULTS[BROWSER_FIREFOX_PATH_INI_KEY]
        self.browserSource = BROWSER_INI_DEFAULTS[BROWSER_SOURCE_INI_KEY]
        self.browserPinnedVersion = BROWSER_INI_DEFAULTS[BROWSER_PINNED_VERSION_INI_KEY]
        self.browserAutoInit = BROWSER_INI_DEFAULTS[BROWSER_AUTO_INIT_INI_KEY]
        self.browserMirror = BROWSER_INI_DEFAULTS[BROWSER_MIRROR_INI_KEY]
        self.browserDownloadProxy = BROWSER_INI_DEFAULTS[BROWSER_DOWNLOAD_PROXY_INI_KEY]
        self.browserSetupSeen = BROWSER_INI_DEFAULTS[BROWSER_SETUP_SEEN_INI_KEY]
        self.randomDevice = False
        self.captchaEnabled = 1
        self.captchaRate = 1.0
        self.captchaMaxRetries = 5
        self.captchaTimeout = 20
        self.captchaMinConfidence = 0.65
        self.captchaReplyInputAbsorbEnabled = False
        self.visionKeyPoolRpm = VISION_KEY_POOL_RPM
        self.visionKeyCooldownSeconds = VISION_KEY_COOLDOWN_SECONDS
        self.autoReplyEnabled = False
        self.autoReplyKeywordRules = ""
        self.autoReplyDefaultReply = ""
        self.autoReplyInputSelector = ""
        self.autoReplySendSelector = ""
        self.autoReplyFallbackDetection = True
        self.autoReplyRate = 1.0
        self.autoReplyTonePreset = "default"
        self.simulateClickEnabled = False
        self.recordAutomationEnabled = False
        self.simulateClickRate = 1.0
        self.simpleMode = False
        self.simpleScanOnceRatio = 0.5
        self.simpleScanMultiRatio = 0.5
        self.simpleScanMultiMax = 5
        self.simpleDwellShortRatio = 0.5
        self.simpleDwellLongRatio = 0.5
        self.simpleDwellLongMax = 30
        self.simpleAndroidRatio = 0.7
        self.simpleIphoneRatio = 0.3
        self.simpleTrafficProxyRatio = 0.3
        self.simpleNormalProxyRatio = 0.7
        self.simpleMinIntervalRatio = 0.5
        self.simpleMaxIntervalRatio = 0.5
        self.simpleMinIntervalMin = 5
        self.simpleMinIntervalMax = 30
        self.simpleMaxIntervalMin = 31
        self.simpleMaxIntervalMax = 60
        # 方案 A 外壳状态：select 决定品牌文案，任务抽屉维护自己的任务记录
        self.select = 1
        self.allowTestMode = False
        self.task_records: dict[str, dict] = {}
        self.task_row_ids: list[str] = []
        self.task_events: dict[str, dict[int, dict]] = {}
        self.current_task_id: str | None = None
        self._legacy_row_task_ids: dict[int, str] = {}
        # 窗口内任务序号（1 起）：只用于任务表行号与线程登记，不再决定产物目录名。
        self._task_serial = 0

    def allTimeRandom(self, num, total_sum):
        if num < 1:
            raise ValueError("产生随机数个数的num不能小于1")
        if total_sum < num:
            raise ValueError("产生随机数个数的num不能大于和sum")
        if total_sum <= 0:
            raise ValueError("sum需要为正整数")

        locations = set()
        while len(locations) < num - 1:
            locations.add(random.randint(1, total_sum - 1))

        locations.add(0)
        locations.add(total_sum)

        locations_array = sorted(locations)
        result_array = [locations_array[i + 1] - locations_array[i] for i in range(num)]

        return result_array

    def allTimes(self, num, total_sum):
        result_array = []
        randNum = random.randint(3, 7)
        allTime = (num - 1) * randNum
        Times = allTime + total_sum

        if Times < 170:
            result_array.append(total_sum)
        else:
            result_array.append(total_sum - allTime)
        result_array += [randNum] * (num - 1)
        return result_array

    def checkUrl(self):
        try:
            response = httpx.get(self.proxyUrl)
            if response.status_code == 200:
                return True  # 链接连通
            else:
                return False  # 链接不连通
        except httpx.RequestError as e:
            logger.info(e)
            return False  # 链接不连通

    # 访问次数
    def selectNumbersWithRatio(self, linkOne, lowLink, highLink, allLink):
        """薄委托：扫码次数分配实现在 libs.kunkun_engine.planner.select_numbers_with_ratio。

        随机源注入本模块 random，保持既有 monkeypatch 语义不变。
        """
        return select_numbers_with_ratio(
            linkOne, lowLink, highLink, allLink, rng=random
        )

    def checkProxy(self, proxy):
        try:
            proxy = "http://" + proxy
            response = httpx.get("http://baidu.com", proxy=proxy, timeout=10)
            if response.status_code == 200:
                return True
        except Exception:
            pass
        return False

    def catIP(self, proxy):
        headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
            "Accept-Encoding": "gzip, deflate, br, zstd",
            "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8,zh;q=0.7",
            "Cache-Control": "max-age=0",
            "Connection": "keep-alive",
            "User-Agent": "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36 Edg/125.0.0.0",
            "Host": "api.ip138.com",
        }
        if "socks5" not in proxy:
            proxy = "socks5://" + proxy
        logger.info(proxy)
        catUrl = f"http://api.ip138.com/ipdata/?ip=&datatype=jsonp&token={self.token}"
        try:
            result = httpx.get(
                catUrl,
                headers=headers,
                proxy=proxy,
                timeout=10,
            )
            rData = result.json()
            if rData["ret"] == "ok":
                realIP = rData["ip"]  # 真实IP
                exportType = rData["data"][7]  # 出口类型
                region = rData["data"][0] + rData["data"][1] + rData["data"][2]  # 地区
                operator = rData["data"][4]  # 运营商
                return realIP, exportType, region, operator
        except Exception as e:
            logger.info(f"An error occurred: {e}")
        return "", "", "", ""

    def catRealIP(self, realIP):
        realIP = realIP  # 真实IP
        exportType = "移动网络"  # 出口类型
        region = ""  # 地区
        operator = ""  # 运营商
        return realIP, exportType, region, operator

    def catOpenWrtProxyIP(self):
        headers = {
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7",
            "Accept-Encoding": "gzip, deflate, br, zstd",
            "Accept-Language": "en-US,en;q=0.9,zh-CN;q=0.8,zh;q=0.7",
            "Cache-Control": "max-age=0",
            "Connection": "keep-alive",
            "User-Agent": "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/125.0.0.0 Safari/537.36 Edg/125.0.0.0",
            "Host": "api.ip138.com",
        }

        catUrl = f"http://api.ip138.com/ipdata/?ip=&datatype=jsonp&token={self.token}"
        try:
            result = httpx.get(catUrl, headers=headers, timeout=10)
            rData = result.json()
            if rData["ret"] == "ok":
                realIP = rData["ip"]  # 真实IP
                exportType = rData["data"][7]  # 出口类型
                region = rData["data"][0] + rData["data"][1] + rData["data"][2]  # 地区
                operator = rData["data"][4]  # 运营商
                return realIP, exportType, region, operator
        except Exception as e:
            logger.info(f"An error occurred: {e}")
        return "", "", "", ""

    def is_valid_ip_port(self, input_str):
        # 正则表达式匹配IP地址和端口号
        pattern = re.compile(r"^(?:[0-9]{1,3}\.){3}[0-9]{1,3}:\d+$")

        # 检测输入是否匹配正则表达式
        if pattern.match(input_str):
            return True
        else:
            return False

    def _query_outbound_ip(self, proxy=None):
        """薄委托：查询出口 IP 的实现位于 libs.kunkun_engine.proxy。

        注入本模块的 httpx 与 logger，保证 tests/test_proxy_ip.py 对
        KunScan.httpx 的 monkeypatch 继续生效。
        """
        return query_outbound_ip(proxy, httpx_module=httpx, logger=logger)

    # 获取代理IP
    def getProxyIP(self, proxyUrl, tPath, recursion_limit=5, current=0):
        """薄委托：代理解析/出口 IP 查询实现在 libs.kunkun_engine.proxy。

        注入本模块的 httpx / chardet / logger 与 is_valid_ip_port，
        保证 tests/test_proxy_ip.py 对 KunScan.httpx / chardet 的 monkeypatch
        以及本类的 ip:port 判定行为完全不变。
        """
        return get_proxy_ip(
            proxyUrl,
            tPath,
            recursion_limit=recursion_limit,
            current=current,
            validator=self.is_valid_ip_port,
            httpx_module=httpx,
            chardet_module=chardet,
            logger=logger,
        )

    def random_binary(self, percentage):
        """
        根据给定的百分比随机返回0或1。

        参数:
        percentage (float): 一个在0和1之间的浮点数，表示返回1的概率。

        返回:
        int: 随机的0或1，1的概率为percentage。
        """
        return 1 if random.random() < percentage else 0

    # 随机选择设备
    def selectDevice(
        self,
        androidWechatVer,
        iphoneWechatVer,
        netTypeWifi,
        taskCount,
        androidCount,
        noEditWechatVer,
        scan_mode="wechat",
    ):
        device_config_file = device_config.resolve_device_config_file(
            FOLDER_PATH, PATH, DEVICE_CONFIG_DATA_FILE
        )

        try:
            all_ua, android_num = device_config.select_devices_for_mode(
                scan_mode,
                taskCount,
                androidCount,
                device_config_file,
                android_wechat_ver=androidWechatVer,
                iphone_wechat_ver=iphoneWechatVer,
                net_type_wifi=netTypeWifi,
                no_edit_wechat_ver=noEditWechatVer,
            )
        except FileNotFoundError as exc:
            logger.info("{}", exc)
            all_ua = []
            android_num = 0

        logger.info(f"\n{scan_mode}模式安卓实际数量: {android_num}%")
        return all_ua, android_num

    # 从文件中获取参数并更新类属性
    def getIni(self, filename) -> dict[str, str]:
        params: dict[str, str] = {}
        engine_raw: str | None = None
        legacy_chrome_seen = False
        try:
            with open(filename, "r") as file:
                for line in file:
                    stripped = line.strip()
                    # 注释与空行不参与解析（setting.ini 里有「默认 Firefox」这类说明行）
                    if not stripped or stripped.startswith(("#", ";")):
                        continue
                    # 内核键单独解析：值为空（browserEngine =）也要算「键存在但非法」，
                    # 而通用解析会把它读成键名 browserEngine =，导致归一逻辑收不到信号。
                    raw_key, _, raw_value = stripped.partition("=")
                    raw_key = raw_key.strip()
                    raw_value = raw_value.strip()
                    if raw_key == BROWSER_ENGINE_INI_KEY:
                        engine_raw = raw_value
                        params[BROWSER_ENGINE_INI_KEY] = raw_value
                        continue
                    if raw_key == LEGACY_CHROME_INI_KEY:
                        # 旧键已废弃：不做真值转换，也不落回 self.chrome
                        #（历史行为是把 "False" 字符串 setattr 成真值，反切成 Chromium）。
                        legacy_chrome_seen = True
                        params[LEGACY_CHROME_INI_KEY] = raw_value
                        continue
                    # 拆分行
                    parts = stripped.split(" = ")
                    # 检查拆分结果的长度
                    if len(parts) == 2:
                        key, value = parts
                    elif len(parts) == 1:
                        key = parts[0]
                        value = ""  # 或者设置为其他默认值
                    else:
                        continue  # 如果长度不是1或2，则跳过该行
                    if hasattr(self, key):
                        setattr(self, key, value)
                    params[key] = value

                # 内核选择归一：只认 auto/chromium/firefox，非法值回落 auto 并留 warning；
                # 缺键等价 auto（默认仍为 Firefox），不打扰存量用户。
                if engine_raw is None:
                    self.browserEngine = BROWSER_ENGINE_AUTO
                else:
                    self.browserEngine = normalize_browser_engine(engine_raw)
                    if self.browserEngine != engine_raw.strip().lower():
                        logger.warning(
                            "setting.ini 的 browserEngine 值 {!r} 非法，已回落 auto"
                            "（默认 Firefox），不会被当成 Chrome 使用",
                            engine_raw,
                        )
                if legacy_chrome_seen:
                    logger.warning(
                        "setting.ini 的旧键 chrome 已废弃并被忽略；内核选择请改用 "
                        "browserEngine（auto/chromium/firefox），缺省 auto = 默认 Firefox"
                    )
                self.chrome = self.browserEngine == BROWSER_ENGINE_CHROMIUM
                # 浏览器供给九键（§8.1）：非白名单值一律回落默认并留 warning，
                # 免得一个手抖的值悄悄改掉「用哪套内核 / 从哪下载」。
                self.browserChromePath = normalize_browser_path(
                    params.get(BROWSER_CHROME_PATH_INI_KEY, self.browserChromePath)
                )
                self.browserFirefoxPath = normalize_browser_path(
                    params.get(BROWSER_FIREFOX_PATH_INI_KEY, self.browserFirefoxPath)
                )
                self.browserSource = normalize_browser_source(
                    params.get(BROWSER_SOURCE_INI_KEY, self.browserSource)
                )
                self.browserPinnedVersion = normalize_browser_pinned_version(
                    params.get(BROWSER_PINNED_VERSION_INI_KEY, self.browserPinnedVersion)
                )
                self.browserAutoInit = normalize_browser_auto_init(
                    params.get(BROWSER_AUTO_INIT_INI_KEY, self.browserAutoInit)
                )
                self.browserMirror = normalize_browser_mirror(
                    params.get(BROWSER_MIRROR_INI_KEY, self.browserMirror)
                )
                self.browserDownloadProxy = normalize_browser_download_proxy(
                    params.get(BROWSER_DOWNLOAD_PROXY_INI_KEY, self.browserDownloadProxy)
                )
                self.browserSetupSeen = normalize_browser_setup_seen(
                    params.get(BROWSER_SETUP_SEEN_INI_KEY, self.browserSetupSeen)
                )

                self.proxyUrl = str(self.proxyUrl)
                self.proxyUrl2 = str(self.proxyUrl2)
                self.lowCount = int(self.lowCount)
                self.highCount = int(self.highCount)
                self.linkOne = float(self.linkOne)
                self.androidCount = float(self.androidCount)
                self.lowRemain = int(self.lowRemain)
                self.highRemain = int(self.highRemain)
                self.lowTaskTime = int(self.lowTaskTime)
                self.highTaskTime = int(self.highTaskTime)
                self.taskCount = int(self.taskCount)
                self.androidWechatVer = str(self.androidWechatVer)
                self.iphoneWechatVer = str(self.iphoneWechatVer)
                self.openWrtText = str(self.openWrtText)
                self.openWrtID = str(self.openWrtID)
                self.openWrtIP = str(self.openWrtIP)
                self.setScanMode(str(getattr(self, "scanMode", "wechat")))
                self.wifi = parse_bool(params.get("wifi", self.wifi), self.wifi)
                self.noProxy = parse_bool(
                    params.get("noProxy", self.noProxy), self.noProxy
                )
                self.proxySelect = parse_bool(
                    params.get("proxySelect", self.proxySelect), self.proxySelect
                )
                self.gameMode = parse_bool(
                    params.get("gameMode", self.gameMode), self.gameMode
                )
                self.enNetType = parse_bool(
                    params.get("enNetType", self.enNetType), self.enNetType
                )
                self.noEditWechatVer = parse_bool(
                    params.get("noEditWechatVer", self.noEditWechatVer),
                    self.noEditWechatVer,
                )
                self.captchaEnabled = int(self.captchaEnabled)
                self.captchaRate = max(
                    0.0,
                    min(1.0, float(params.get("captchaRate", self.captchaRate))),
                )
                self.captchaMaxRetries = int(self.captchaMaxRetries)
                self.captchaTimeout = int(self.captchaTimeout)
                self.captchaMinConfidence = float(self.captchaMinConfidence)
                self.captchaReplyInputAbsorbEnabled = parse_bool(
                    params.get(
                        "captchaReplyInputAbsorbEnabled",
                        self.captchaReplyInputAbsorbEnabled,
                    ),
                    self.captchaReplyInputAbsorbEnabled,
                )
                self.visionKeyPoolRpm = int(
                    params.get("visionKeyPoolRpm", self.visionKeyPoolRpm)
                )
                self.visionKeyCooldownSeconds = int(
                    params.get(
                        "visionKeyCooldownSeconds", self.visionKeyCooldownSeconds
                    )
                )
                self.autoReplyEnabled = str(self.autoReplyEnabled).strip().lower() in {
                    "1",
                    "true",
                    "yes",
                    "on",
                }
                self.autoReplyKeywordRules = str(self.autoReplyKeywordRules).replace(
                    "\\n", "\n"
                )
                self.autoReplyDefaultReply = str(self.autoReplyDefaultReply)
                self.autoReplyInputSelector = str(self.autoReplyInputSelector)
                self.autoReplySendSelector = str(self.autoReplySendSelector)
                self.autoReplyFallbackDetection = str(
                    self.autoReplyFallbackDetection
                ).strip().lower() in {"1", "true", "yes", "on"}
                self.autoReplyRate = max(0.0, min(1.0, float(self.autoReplyRate)))
                self.autoReplyTonePreset = str(self.autoReplyTonePreset).strip()
                if self.autoReplyTonePreset not in AUTO_REPLY_TONE_PRESETS:
                    self.autoReplyTonePreset = "default"
                self.simulateClickEnabled = parse_bool(
                    params.get("simulateClickEnabled", self.simulateClickEnabled),
                    self.simulateClickEnabled,
                )
                self.recordAutomationEnabled = parse_bool(
                    params.get("recordAutomationEnabled", self.recordAutomationEnabled),
                    self.recordAutomationEnabled,
                )
                self.simulateClickRate = max(
                    0.0,
                    min(
                        1.0,
                        float(
                            params.get(
                                "simulateClickRate",
                                params.get("autoReplyRate", self.simulateClickRate),
                            )
                        ),
                    ),
                )
                self.simpleMode = parse_bool(
                    params.get("simpleMode", self.simpleMode), self.simpleMode
                )
                self.simpleScanOnceRatio = max(
                    0.0,
                    min(
                        1.0,
                        float(
                            params.get("simpleScanOnceRatio", self.simpleScanOnceRatio)
                        ),
                    ),
                )
                self.simpleScanMultiRatio = max(
                    0.0,
                    min(
                        1.0,
                        float(
                            params.get(
                                "simpleScanMultiRatio", self.simpleScanMultiRatio
                            )
                        ),
                    ),
                )
                self.simpleScanMultiMax = int(
                    params.get("simpleScanMultiMax", self.simpleScanMultiMax)
                )
                self.simpleDwellShortRatio = max(
                    0.0,
                    min(
                        1.0,
                        float(
                            params.get(
                                "simpleDwellShortRatio", self.simpleDwellShortRatio
                            )
                        ),
                    ),
                )
                self.simpleDwellLongRatio = max(
                    0.0,
                    min(
                        1.0,
                        float(
                            params.get(
                                "simpleDwellLongRatio", self.simpleDwellLongRatio
                            )
                        ),
                    ),
                )
                self.simpleDwellLongMax = int(
                    params.get("simpleDwellLongMax", self.simpleDwellLongMax)
                )
                self.simpleAndroidRatio = max(
                    0.0,
                    min(
                        1.0,
                        float(
                            params.get("simpleAndroidRatio", self.simpleAndroidRatio)
                        ),
                    ),
                )
                self.simpleIphoneRatio = max(
                    0.0,
                    min(
                        1.0,
                        float(params.get("simpleIphoneRatio", self.simpleIphoneRatio)),
                    ),
                )
                self.simpleTrafficProxyRatio = max(
                    0.0,
                    min(
                        1.0,
                        float(
                            params.get(
                                "simpleTrafficProxyRatio", self.simpleTrafficProxyRatio
                            )
                        ),
                    ),
                )
                self.simpleNormalProxyRatio = max(
                    0.0,
                    min(
                        1.0,
                        float(
                            params.get(
                                "simpleNormalProxyRatio", self.simpleNormalProxyRatio
                            )
                        ),
                    ),
                )
                self.simpleMinIntervalRatio = max(
                    0.0,
                    min(
                        1.0,
                        float(
                            params.get(
                                "simpleMinIntervalRatio", self.simpleMinIntervalRatio
                            )
                        ),
                    ),
                )
                self.simpleMaxIntervalRatio = max(
                    0.0,
                    min(
                        1.0,
                        float(
                            params.get(
                                "simpleMaxIntervalRatio", self.simpleMaxIntervalRatio
                            )
                        ),
                    ),
                )
                self.simpleMinIntervalMin = int(
                    params.get("simpleMinIntervalMin", self.simpleMinIntervalMin)
                )
                self.simpleMinIntervalMax = int(
                    params.get("simpleMinIntervalMax", self.simpleMinIntervalMax)
                )
                self.simpleMaxIntervalMin = int(
                    params.get("simpleMaxIntervalMin", self.simpleMaxIntervalMin)
                )
                self.simpleMaxIntervalMax = int(
                    params.get("simpleMaxIntervalMax", self.simpleMaxIntervalMax)
                )
                return params

        except Exception as e:
            logger.info("@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@")
            self.creIni(filename)
            logger.info(e)
            logger.info("@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@@")
            return params

    def creIni(self, filename):
        params = {
            "url": "",
            "proxyUrl": "",
            "proxyUrl2": "",
            "lowCount": "1",
            "highCount": "1",
            "linkOne": "0.6",
            "androidCount": "0.7",
            "lowRemain": "2",
            "highRemain": "4",
            "lowTaskTime": "5",
            "highTaskTime": "30",
            "taskCount": "1",
            "androidWechatVer": "8.0.49.2600(0x28003157)",
            "iphoneWechatVer": "8.0.49(0x18003133)",
            "openWrtIP": "192.168.50.2",
            "openWrtID": "v2NtAbm6",
            "openWrtText": "李晃",
            "scanMode": "wechat",
            # 浏览器供给九键（§8.1）：默认值唯一来源是 BROWSER_INI_DEFAULTS，
            # 与 saveIni 的白名单共用同一份元组，避免两处漂移。
            **BROWSER_INI_DEFAULTS,
            "wifi": "1",
            "noProxy": "0",
            "proxySelect": "0",
            "gameMode": "0",
            "enNetType": "1",
            "noEditWechatVer": "1",
            "captchaEnabled": "1",
            "captchaRate": "1.0",
            "captchaMaxRetries": "5",
            "captchaTimeout": "20",
            "captchaMinConfidence": "0.65",
            "captchaReplyInputAbsorbEnabled": "0",
            "visionKeyPoolRpm": str(VISION_KEY_POOL_RPM),
            "visionKeyCooldownSeconds": str(VISION_KEY_COOLDOWN_SECONDS),
            "autoReplyEnabled": "0",
            "autoReplyKeywordRules": "",
            "autoReplyDefaultReply": "",
            "autoReplyInputSelector": "",
            "autoReplySendSelector": "",
            "autoReplyFallbackDetection": "1",
            "autoReplyRate": "1.0",
            "autoReplyTonePreset": "default",
            "simulateClickEnabled": "0",
            "simulateClickRate": "1.0",
            "simpleMode": "0",
            "simpleScanOnceRatio": "0.5",
            "simpleScanMultiRatio": "0.5",
            "simpleScanMultiMax": "5",
            "simpleDwellShortRatio": "0.5",
            "simpleDwellLongRatio": "0.5",
            "simpleDwellLongMax": "30",
            "simpleAndroidRatio": "0.7",
            "simpleIphoneRatio": "0.3",
            "simpleTrafficProxyRatio": "0.3",
            "simpleNormalProxyRatio": "0.7",
            "simpleMinIntervalRatio": "0.5",
            "simpleMaxIntervalRatio": "0.5",
            "simpleMinIntervalMin": "5",
            "simpleMinIntervalMax": "30",
            "simpleMaxIntervalMin": "31",
            "simpleMaxIntervalMax": "60",
        }
        with open(filename, "w") as file:
            for key, value in params.items():
                file.write(f"{key} = {value}\n")

    # 将类属性保存到文件
    def saveIni(self, filename):
        params = {
            "url",
            "proxyUrl",
            "proxyUrl2",
            "lowCount",
            "highCount",
            "linkOne",
            "androidCount",
            "lowRemain",
            "highRemain",
            "lowTaskTime",
            "highTaskTime",
            "taskCount",
            "androidWechatVer",
            "iphoneWechatVer",
            "openWrtIP",
            "openWrtID",
            "openWrtText",
            "scanMode",
            # 内核选择 + 浏览器供给九键（§8.1）：勾选态 / 来源 / 镜像 / 钉版 /
            # 向导是否已展示都跨进程存活；键集合与 creIni 的默认值同源。
            *BROWSER_INI_KEYS,
            "wifi",
            "noProxy",
            "proxySelect",
            "gameMode",
            "enNetType",
            "noEditWechatVer",
            "captchaEnabled",
            "captchaRate",
            "captchaMaxRetries",
            "captchaTimeout",
            "captchaMinConfidence",
            "captchaReplyInputAbsorbEnabled",
            "visionKeyPoolRpm",
            "visionKeyCooldownSeconds",
            "autoReplyEnabled",
            "autoReplyKeywordRules",
            "autoReplyDefaultReply",
            "autoReplyInputSelector",
            "autoReplySendSelector",
            "autoReplyFallbackDetection",
            "autoReplyRate",
            "autoReplyTonePreset",
            "simulateClickEnabled",
            "simulateClickRate",
            "recordAutomationEnabled",
            "simpleMode",
            "simpleScanOnceRatio",
            "simpleScanMultiRatio",
            "simpleScanMultiMax",
            "simpleDwellShortRatio",
            "simpleDwellLongRatio",
            "simpleDwellLongMax",
            "simpleAndroidRatio",
            "simpleIphoneRatio",
            "simpleTrafficProxyRatio",
            "simpleNormalProxyRatio",
            "simpleMinIntervalRatio",
            "simpleMaxIntervalRatio",
            "simpleMinIntervalMin",
            "simpleMinIntervalMax",
            "simpleMaxIntervalMin",
            "simpleMaxIntervalMax",
        }
        with open(filename, "w", encoding="utf-8") as file:
            for key, value in self.__dict__.items():
                if key in params:
                    if key == "autoReplyKeywordRules":
                        value = str(value).replace("\n", "\\n")
                    file.write(f"{key} = {value}\n")
        # 设置落盘后同步「当前快照」并让供给层缓存失效：下一次解析（甚至同一进程内）
        # 就按新的 browserSource / browserPinnedVersion 走，不用等 5s TTL。
        if hasattr(self, "browserSource"):
            self._browser_settings = publish_browser_settings(self)
            try:
                browser_provision_api.invalidate()
            except Exception as exc:  # noqa: BLE001 - 缓存清理失败不影响设置生效
                logger.debug("供给层缓存清理失败：{}", exc)

    # 访问测试
    def testUrl(self, path, task=None):
        devices, num = self.selectDevice(
            self.androidWechatVer,
            self.iphoneWechatVer,
            should_use_wifi_net_type(self.wifi, self.proxySelect, self.enNetType),
            self.taskCount,
            self.androidCount,
            self.noEditWechatVer,
            self.scanMode,
        )
        tPath = path
        if self.randomDevice:
            device = random.choice(devices)
        else:
            device = devices[0]
        # autoReplyList = self.autoReplyList
        proxyCC = self.proxyUrl
        if self.proxySelect:
            proxyCC = self.proxyUrl2

        if self.noProxy:
            autoReplyConfig = self.buildAutoReplyConfig()
            args = (
                device,
                path,
                tPath,
                1,
                0,
                0,
                self.url,
                0,
                0,
                None,
                "",
                self.gameMode,
                self.openWrt,
                proxyCC,
                self.openWrtText,
                self.openWrtID,
                self.openWrtIP,
                self.enNetType,
                self.bs,
                self.chrome,
                autoReplyConfig,
                task.cancel_event if task is not None else None,
            )
            thread = threading.Thread(
                target=lambda: asyncio.run(self.noProxyOpenBrowserAsync(*args))
            )
        else:
            autoReplyConfig = self.buildAutoReplyConfig()
            proxy, realIP, exportType, operator = self.getProxyIP(proxyCC, tPath)
            ipProxy = 1 if proxy_uses_http(proxy) else 0
            enNetType = self.enNetType
            args = (
                device,
                proxy,
                exportType,
                operator,
                enNetType,
                path,
                tPath,
                1,
                0,
                0,
                self.url,
                0,
                0,
                None,
                "",
                self.gameMode,
                self.bs,
                self.chrome,
                ipProxy,
                autoReplyConfig,
                task.cancel_event if task is not None else None,
            )
            thread = threading.Thread(
                target=lambda: asyncio.run(self.openBrowserAsync(*args))
            )
        if task is not None:
            task.register_child_thread(thread)
        thread.daemon = False
        thread.start()
        if task is not None:
            while thread.is_alive() and task.running:
                thread.join(0.2)
            if not task.running:
                task.cancel()
                thread.join(8.0)

    async def _runAutomationRuleRouting(
        self, page, captchaConfig, cancel_event
    ) -> bool:
        """薄委托：路由决策在引擎，依赖从本模块当前命名空间注入（保持 monkeypatch 语义）。"""
        return await run_automation_rule_routing(
            page,
            captchaConfig,
            cancel_event,
            load_rules=load_rules,
            collect_page_signature=collect_page_signature,
            match_automation_rule=match_automation_rule,
            dispatch_automation_handler=dispatch_automation_handler,
            logger=logger,
        )

    async def runPageAutomationAfterReady(
        self,
        page,
        captchaConfig,
        autoReplyConfig=None,
        cancel_event=None,
        dwell_seconds=None,
    ):
        """GUI 薄委托：任务级状态来自 TaskContext，编排由引擎 AutomationRunner 执行。

        wait/sleep/验证码交互/规则路由都在调用时从本模块命名空间解析后注入，
        保证既有 monkeypatch 注入点（tests/test_visit_sequence.py）继续生效；
        白屏判定、规则路由、验证码、模拟点击的顺序与阈值由引擎保持不变。
        """
        self._lastAutomationElapsedSeconds = 0
        self._lastSimulateClickAttempted = False
        context = TaskContext(
            report_path=getattr(self, "_activeTaskReportPath", None),
            scan_mode=getattr(self, "_activeScanMode", "wechat"),
            trace_dir=getattr(self, "_activeTraceDir", None),
            last_automation_elapsed_seconds=getattr(
                self, "_lastAutomationElapsedSeconds", 0
            )
            or 0,
            last_click_attempted=bool(
                getattr(self, "_lastSimulateClickAttempted", False)
            ),
            captcha_rate=float(getattr(self, "captchaRate", 1.0)),
            simulate_click_enabled=bool(getattr(self, "simulateClickEnabled", False)),
            simulate_click_rate=float(getattr(self, "simulateClickRate", 1.0)),
            record_automation=bool(getattr(self, "recordAutomationEnabled", False)),
        )
        runner = AutomationRunner(
            context,
            captcha_config=captchaConfig,
            auto_reply_config=autoReplyConfig,
            logger=logger,
            wait_ready=wait_page_ready_for_automation,
            sleep=async_task_sleep,
            rule_router=self._runAutomationRuleRouting,
            captcha_interaction=async_simulate_human_touch_interaction,
            simulate_click_interaction=async_simulate_human_touch_interaction,
        )
        outcome = await runner.run(
            page, cancel_event=cancel_event, dwell_seconds=dwell_seconds
        )
        self._lastAutomationElapsedSeconds = outcome.elapsed_seconds
        self._lastSimulateClickAttempted = outcome.click_attempted
        return outcome.ok

    # 使用代理打开浏览器
    async def openBrowserAsync(
        self,
        device,
        proxy,
        exportType,
        operator,
        enNetType,
        path,
        tPath,
        linkCount,
        x,
        y,
        url,
        lowRemain,
        highRemain,
        tag,
        saveImg,
        gameMode,
        bs,
        chrome,
        ipProxy,
        autoReplyConfig=None,
        cancel_event=None,
    ):
        if autoReplyConfig is not None:
            self._activeAutoReplyConfig = autoReplyConfig
        self._activeTraceDir = tPath
        captchaConfig = self.buildCaptchaConfig(proxy)
        if cancel_event is not None and cancel_event.is_set():
            return False
        if not proxy:
            return False
        # ok, reason = proxy_can_connect_target_url(proxy, url)
        # logger.info(
        #     "代理目标连通性检测: proxy={}, url={}, ok={}, reason={}",
        #     proxy,
        #     url,
        #     ok,
        #     reason,
        # )
        # if not ok:
        #     logger.info("代理无法访问目标URL，跳过浏览器启动: {}", reason)
        #     return False
        if bs:
            logger.info("浏览器模式保持设备配置原始 User-Agent，不做运行时改写")
        # elif enNetType:
        #     if exportType:
        #         print("网络类型:", exportType)
        #         if "城域网" in exportType:
        #             netType = "WIFI"
        #             if "NetType/4G" in device["userAgent"]:
        #                 device["userAgent"] = device["userAgent"].replace(
        #                     "NetType/4G", f"NetType/{netType}"
        #                 )
        #                 print("4G移动网络修改为WIFI")
        #             if (
        #                 "NetType/5G" in device["userAgent"]
        #             ):  # and ("移动" in operator or "联通" in operator)
        #                 device["userAgent"] = device["userAgent"].replace(
        #                     "NetType/5G", f"NetType/{netType}"
        #                 )
        #                 print("5G移动网络修改为WIFI")
        #         elif "移动网络" in exportType:
        #             netType = random.choice(["5G", "4G"])
        #             if "NetType/WIFI" in device["userAgent"]:
        #                 device["userAgent"] = device["userAgent"].replace(
        #                     "NetType/WIFI", f"NetType/{netType}"
        #                 )
        #                 print(f"WIFI网络修改为{netType}")
        #         elif "家庭宽带" in exportType:
        #             netType = "WIFI"
        #             if "NetType/4G" in device["userAgent"]:
        #                 device["userAgent"] = device["userAgent"].replace(
        #                     "NetType/4G", f"NetType/{netType}"
        #                 )
        #                 print("4G移动网络修改为WIFI")
        #             if "NetType/5G" in device["userAgent"]:
        #                 device["userAgent"] = device["userAgent"].replace(
        #                     "NetType/5G", f"NetType/{netType}"
        #                 )
        #                 print("5G移动网络修改为WIFI")
        #     else:
        #         netType = "WIFI"
        #         if "NetType/4G" in device["userAgent"]:
        #             device["userAgent"] = device["userAgent"].replace(
        #                 "NetType/4G", f"NetType/{netType}"
        #             )
        #             print("4G移动网络修改为WIFI")
        #         if "NetType/5G" in device["userAgent"]:
        #             device["userAgent"] = device["userAgent"].replace(
        #                 "NetType/5G", f"NetType/{netType}"
        #             )
        #             print("5G移动网络修改为WIFI")

        logger.info("{} {}", "代理地址：", proxy)
        logger.info("{} {}", "现在User-Agent;", device["userAgent"])
        data = f"""代理地址：{proxy}
        User-Agent: {device["userAgent"]}
        """
        fingerprint_seed = f"{device.get('userAgent', '')}|{device.get('width')}x{device.get('height')}|{device.get('pixelRatio')}|{device.get('renderer', '')}|{proxy}"
        # 指纹 seed 继续用调用方原始 proxy 字符串拼接（勿换成归一化值），保持与迁移前一致。

        filepath = os.path.join(tPath, "networkLog.txt")
        with open(filepath, "a+") as file:
            file.write(data)
        # GetProxyRealip
        driver = await open_browser_driver(
            url=url,
            proxy=proxy,
            device=device,
            chrome=chrome,
            headless=gameMode,
            window_position=(x, y),
        )
        try:
            if gameMode:
                logger.info(
                    "专注模式已启用：按配置使用 headless=True，并通过 JS/prefs 伪装 headless 检测"
                )
            logger.info(
                f"WindowSize(width: {int(device['width'])}, height: {int(device['height'])})"
            )
            context = await driver.new_context()
            # 迁移前在 new_context 之后单独设置默认导航超时，保持同一调用顺序。
            context.set_default_navigation_timeout(PAGE_GOTO_TIMEOUT_MS)
            await Ruln.wechatRulnAsync(
                context, device, path, fingerprint_seed=fingerprint_seed
            )
            page = await context.new_page()

            try:
                logger.info("*********开始访问****************************")
                logger.info(f"总访问次数：{linkCount}")
                logger.info(url)
                result = await perform_page_visit_sequence(
                    self,
                    context,
                    page,
                    url,
                    linkCount,
                    lowRemain,
                    highRemain,
                    tag,
                    saveImg,
                    captchaConfig,
                    autoReplyConfig,
                    cancel_event,
                    scan_mode=getattr(self, "_activeScanMode", "wechat"),
                    device=device,
                    outbound_ip=proxy,
                    report_path=getattr(self, "_activeTaskReportPath", None),
                )
                logger.info("*********结束访问****************************")
                return result
            except TimeoutError as timeout_err:
                # 超时异常计入成功
                logger.info(f"Timeout occurred: {timeout_err}")
                return True
            except Exception as e:
                logger.info(e)
                return False
            finally:
                return True
        finally:
            await driver.close()

    # 无代理
    async def noProxyOpenBrowserAsync(
        self,
        device,
        path,
        tPath,
        linkCount,
        x,
        y,
        url,
        lowRemain,
        highRemain,
        tag,
        saveImg,
        gameMode,
        openWrt,
        proxyUrl,
        text,
        id,
        openWrtIP,
        enNetType,
        bs,
        chrome,
        autoReplyConfig=None,
        cancel_event=None,
    ):
        if autoReplyConfig is not None:
            self._activeAutoReplyConfig = autoReplyConfig
        self._activeTraceDir = tPath
        captchaConfig = self.buildCaptchaConfig("")
        if cancel_event is not None and cancel_event.is_set():
            return False
        driver = await open_browser_driver(
            url=url,
            proxy=None,
            device=device,
            chrome=chrome,
            headless=gameMode,
            window_position=(x, y),
        )
        try:
            if gameMode:
                logger.info(
                    "专注模式已启用：按配置使用 headless=True，并通过 JS/prefs 伪装 headless 检测"
                )
            realIP = ""
            region = ""
            operator = ""
            if bs:
                logger.info("浏览器模式保持设备配置原始 User-Agent，不做运行时改写")

            data = f"""
            NoProxy User-Agent: {device["userAgent"]}
            RealIP: {realIP}
            Region: {region}
            Operator: {operator}
            """
            filepath = os.path.join(tPath, "networkLog.txt")
            fingerprint_seed = f"{device.get('userAgent', '')}|{device.get('width')}x{device.get('height')}|{device.get('pixelRatio')}|{device.get('renderer', '')}|no-proxy"

            with open(filepath, "a+") as file:
                file.write(data)
            logger.info("{} {}", "无代理的User-Agent;", device["userAgent"])
            logger.info(f"真实IP: {realIP}")
            logger.info(f"运营商: {region}")
            logger.info(f"物理地址: {operator}")
            logger.info(
                f"WindowSize(width: {int(device['width'])}, height: {int(device['height'])})"
            )
            context = await driver.new_context()
            # 迁移前在 new_context 之后单独设置默认导航超时，保持同一调用顺序。
            context.set_default_navigation_timeout(PAGE_GOTO_TIMEOUT_MS)
            await Ruln.wechatRulnAsync(
                context, device, path, fingerprint_seed=fingerprint_seed
            )
            page = await context.new_page()

            try:
                logger.info("*********开始访问****************************")
                logger.info(f"总访问次数：{linkCount}")
                logger.info(url)
                result = await perform_page_visit_sequence(
                    self,
                    context,
                    page,
                    url,
                    linkCount,
                    lowRemain,
                    highRemain,
                    tag,
                    saveImg,
                    captchaConfig,
                    autoReplyConfig,
                    cancel_event,
                    scan_mode=getattr(self, "_activeScanMode", "wechat"),
                    device=device,
                    outbound_ip="",
                    report_path=getattr(self, "_activeTaskReportPath", None),
                )
                logger.info("*********结束访问****************************")
                return result
            except TimeoutError as timeout_err:
                # 超时异常计入成功
                logger.info(f"Timeout occurred: {timeout_err}")
                return True
            except Exception as e:
                logger.info(e)
                return False
            finally:
                return True
        finally:
            await driver.close()

    # 构建访问请求
    def createGet(
        self,
        x,
        y,
        path,
        setPath,
        tag,
        CNumber,
        task,
        tPath,
        wifi,
        noProxy,
        gameMode,
        proxySelect,
        enNetType,
        noEditWechatVer,
        openWrt,
        text,
        id,
        openWrtIP,
    ):
        params = self.getIni(setPath)
        if not params:
            return {}
        url = normalize_target_url(params["url"])
        self.url = url
        lowCount = int(params["lowCount"])
        highCount = int(params["highCount"])
        count = str(lowCount) + "-" + str(highCount)
        linkOne = float(params["linkOne"])
        androidCount = float(params["androidCount"])
        lowRemain = int(params["lowRemain"])
        highRemain = int(params["highRemain"])
        lowTaskTime = int(params["lowTaskTime"])
        highTaskTime = int(params["highTaskTime"])
        taskCount = int(params["taskCount"])
        autoReplyConfig = self.buildAutoReplyConfig()
        scanMode = params.get("scanMode", self.scanMode)
        if scanMode not in {"wechat", "browser", "qq", "soul"}:
            scanMode = "wechat"
        bs = scanMode == "browser"
        wifi = parse_bool(params.get("wifi", wifi), wifi)
        noProxy = parse_bool(params.get("noProxy", noProxy), noProxy)
        proxySelect = parse_bool(params.get("proxySelect", proxySelect), proxySelect)
        gameMode = parse_bool(params.get("gameMode", gameMode), gameMode)
        enNetType = parse_bool(params.get("enNetType", enNetType), enNetType)
        noEditWechatVer = parse_bool(
            params.get("noEditWechatVer", noEditWechatVer), noEditWechatVer
        )
        logger.info(
            "任务配置: scanMode={}, noProxy={}, proxySelect={}, gameMode={}, bs={}",
            scanMode,
            noProxy,
            proxySelect,
            gameMode,
            bs,
        )
        simple_mode = parse_bool(params.get("simpleMode", False), False)
        simple_plan = []
        if simple_mode:
            try:
                simple_plan = build_simple_task_plan(
                    task_count=taskCount,
                    scan_once_ratio=params.get("simpleScanOnceRatio", linkOne),
                    scan_multi_ratio=params.get("simpleScanMultiRatio", 1 - linkOne),
                    scan_multi_min=3,
                    scan_multi_max=params.get("simpleScanMultiMax", highCount),
                    dwell_short_ratio=params.get("simpleDwellShortRatio", 0.5),
                    dwell_long_ratio=params.get("simpleDwellLongRatio", 0.5),
                    dwell_short_min=3,
                    dwell_short_max=10,
                    dwell_long_min=11,
                    dwell_long_max=params.get("simpleDwellLongMax", highRemain),
                    traffic_proxy_ratio=params.get("simpleTrafficProxyRatio", 0),
                    normal_proxy_ratio=params.get("simpleNormalProxyRatio", 1),
                    min_interval_ratio=params.get("simpleMinIntervalRatio", 0.5),
                    max_interval_ratio=params.get("simpleMaxIntervalRatio", 0.5),
                    min_interval_min=params.get("simpleMinIntervalMin", 5),
                    min_interval_max=params.get("simpleMinIntervalMax", lowTaskTime),
                    max_interval_min=params.get("simpleMaxIntervalMin", highTaskTime),
                    max_interval_max=params.get("simpleMaxIntervalMax", highTaskTime),
                )
            except (TypeError, ValueError) as exc:
                logger.info("简易模式任务分布失败，回退高级配置: {}", exc)
                simple_plan = []

        # 得出所有的访问次数

        allTimes = self.selectNumbersWithRatio(linkOne, lowCount, highCount, taskCount)
        # 再随机一次
        random.shuffle(allTimes)
        logger.info("--------所有访问次数--------------")
        logger.info(allTimes)
        # 随机出设备UA

        device_config_file = device_config.resolve_device_config_file(
            FOLDER_PATH, PATH, DEVICE_CONFIG_DATA_FILE
        )
        if simple_mode and simple_plan:
            devices, androidNum = select_devices_for_simple_plan(
                mode=scanMode,
                plan=simple_plan,
                android_count=androidCount,
                config_file=device_config_file,
                android_wechat_ver=self.androidWechatVer,
                iphone_wechat_ver=self.iphoneWechatVer,
                no_edit_wechat_ver=noEditWechatVer,
            )
        else:
            devices, androidNum = self.selectDevice(
                self.androidWechatVer,
                self.iphoneWechatVer,
                should_use_wifi_net_type(wifi, proxySelect, enNetType),
                taskCount,
                androidCount,
                noEditWechatVer,
                scanMode,
            )

        results = {}
        taskCount = len(devices)
        task_report_started_at = datetime.now()
        task_report_path = build_task_report_path(tPath, tag, task_report_started_at)
        self._activeTaskReportPath = task_report_path
        self._activeScanMode = scanMode
        taskSure = 0
        taskFaild = 0
        taskStatus = False
        rows = self.tableWidget.rowCount()
        current = 0
        lock = threading.Lock()
        threads = []

        def proxyTask():
            nonlocal taskSure, taskFaild
            result = asyncio.run(
                self.openBrowserAsync(
                    device,
                    proxy,
                    exportType,
                    operator,
                    enNetType,
                    path,
                    tPath,
                    linkCount,
                    x,
                    y,
                    url,
                    lowRemain,
                    highRemain,
                    tag,
                    saveImg,
                    gameMode,
                    bs,
                    self.chrome,
                    ipProxy,
                    autoReplyConfig,
                    task.cancel_event,
                )
            )
            with lock:
                if result:
                    taskSure += 1
                else:
                    taskFaild += 1
            self.updateTableRowData(rows, current, taskSure, taskFaild, taskStatus)

        def noProxyTask():
            nonlocal taskSure, taskFaild
            result = asyncio.run(
                self.noProxyOpenBrowserAsync(
                    device,
                    path,
                    tPath,
                    linkCount,
                    x,
                    y,
                    url,
                    lowRemain,
                    highRemain,
                    tag,
                    saveImg,
                    gameMode,
                    openWrt,
                    proxyCC,
                    text,
                    id,
                    openWrtIP,
                    enNetType,
                    bs,
                    self.chrome,
                    autoReplyConfig,
                    task.cancel_event,
                )
            )
            with lock:
                if result:
                    taskSure += 1
                else:
                    taskFaild += 1
            self.updateTableRowData(rows, current, taskSure, taskFaild, taskStatus)

        self.populateTableData(
            rows,
            current,
            count,
            taskStatus,
            taskCount,
            taskSure,
            taskFaild,
            androidNum,
            CNumber,
            lowRemain,
            highRemain,
            lowTaskTime,
            highTaskTime,
            linkOne,
            tag,
            proxySelect,
            noProxy,
        )

        for i, device in enumerate(devices):
            if task.running:
                while task.paused:
                    self.updateTableRowData(rows, current, taskSure, taskFaild, 1)
                    logger.info(".")
                    task.msleep(100)
                # 既没有运行状态也没有暂停状态就进行退出
            else:
                logger.info("线程结束")
                self.updateTableRowData(rows, current, taskSure, taskFaild, 2)
                return

            if not task.running:
                logger.info("线程结束")
                self.updateTableRowData(rows, current, taskSure, taskFaild, 2)
                return

            current += 1
            logger.info("{} {}", "当前任务：", current)
            self.updateTableRowData(rows, current, taskSure, taskFaild, taskStatus)

            # 随机次数进行访问
            linkCount = allTimes[i]
            if simple_plan:
                plan_item = simple_plan[i]
                linkCount = plan_item["scan_count"]
                lowRemain, highRemain = plan_item["dwell_range"]
                lowTaskTime = highTaskTime = plan_item["task_interval"]
                proxySelect = plan_item["proxy_select"]
                enNetType = plan_item["en_net_type"]
                wifi = plan_item["wifi"]
            net_suffix = "wifi" if wifi else "lte"
            saveImg = os.path.join(tPath, f"{tag}_{current}_{net_suffix}.jpeg")

            if noProxy:
                proxyCC = ""
            elif proxySelect:
                if "proxyUrl2" not in params:
                    taskStatus = 2
                    self.updateTableRowData(
                        rows, "无2代理", "已关闭", "代理2需设置", taskStatus
                    )
                    return
                proxyCC = params["proxyUrl2"]
            else:
                if "proxyUrl" not in params:
                    taskStatus = 2
                    self.updateTableRowData(
                        rows, "无1代理", "已关闭", "代理1需设置", taskStatus
                    )
                    return
                proxyCC = params["proxyUrl"]

            # 设置代理
            if noProxy:
                thread = threading.Thread(target=noProxyTask)
                thread.daemon = False
                task.register_child_thread(thread)
                thread.start()
                threads.append(thread)

            else:
                proxy = realIP = exportType = operator = False
                for proxy_attempt in range(5):
                    proxy, realIP, exportType, operator = self.getProxyIP(
                        proxyCC, tPath, current=current
                    )
                    ok, reason = proxy_can_connect_target_url(proxy, url)
                    logger.info(
                        "代理目标连通性检测: proxy={}, url={}, ok={}, reason={}",
                        proxy,
                        url,
                        ok,
                        reason,
                    )
                    if ok:
                        break
                    logger.info(
                        "代理无法访问目标域名，丢弃并重新获取: 第{}次",
                        proxy_attempt + 1,
                    )
                    if not sleep_for_task(1, task.cancel_event):
                        break
                else:
                    taskFaild += 1
                    self.updateTableRowData(
                        rows, current, taskSure, taskFaild, taskStatus
                    )
                    continue
                if not proxy_can_connect_target_url(proxy, url)[0]:
                    taskFaild += 1
                    self.updateTableRowData(
                        rows, current, taskSure, taskFaild, taskStatus
                    )
                    continue
                ipProxy = 1 if proxy_uses_http(proxy) else 0
                thread = threading.Thread(target=proxyTask)
                thread.daemon = False
                task.register_child_thread(thread)
                thread.start()
                threads.append(thread)

            self.updateTableRowData(rows, current, taskSure, taskFaild, taskStatus)
            if i == taskCount - 1:
                continue
            # 随机任务执行间隔
            sleep_time = (
                int(lowTaskTime)
                if simple_plan
                else random.randint(lowTaskTime, highTaskTime)
            )
            # 任务执行间隔
            if not sleep_for_task(sleep_time, task.cancel_event):
                logger.info("线程结束")
                self.updateTableRowData(rows, current, taskSure, taskFaild, 2)
                break

        for thread in threads:
            while thread.is_alive() and task.running:
                thread.join(0.2)
            if not task.running:
                task.cancel()
                thread.join(8.0)

        taskStatus = 3
        self.updateTableRowData(rows, current, taskSure, taskFaild, taskStatus)
        return results

    def buildAutoReplyConfig(self):
        return AutoReplyConfig.from_raw(
            enabled=str(int(self.autoReplyEnabled)),
            keyword_rules=self.autoReplyKeywordRules,
            default_reply=self.autoReplyDefaultReply,
            input_selector=self.autoReplyInputSelector,
            send_selector=self.autoReplySendSelector,
            allow_fallback_detection=str(int(self.autoReplyFallbackDetection)),
            reply_rate=str(self.autoReplyRate),
            tone_preset=self.autoReplyTonePreset,
        )

    def isAutoReplyEnabled(self, autoReplyConfig=None):
        active_config = autoReplyConfig or getattr(self, "_activeAutoReplyConfig", None)
        if active_config is not None:
            return bool(active_config.enabled)
        return bool(getattr(self, "autoReplyEnabled", False))

    def buildCaptchaConfig(self, proxy_server=""):
        return load_captcha_config(
            {
                "captchaEnabled": self.captchaEnabled,
                "captchaMaxRetries": 5,
                "captchaTimeout": self.captchaTimeout,
                "captchaMinConfidence": self.captchaMinConfidence,
                "captchaReplyInputAbsorbEnabled": getattr(
                    self, "captchaReplyInputAbsorbEnabled", False
                ),
                "proxyServer": proxy_server,
                "visionKeyPoolRpm": getattr(
                    self, "visionKeyPoolRpm", VISION_KEY_POOL_RPM
                ),
                "visionKeyCooldownSeconds": getattr(
                    self, "visionKeyCooldownSeconds", VISION_KEY_COOLDOWN_SECONDS
                ),
            }
        )

    async def maybeRunAutoReplyAsync(self, page, autoReplyConfig=None):
        logger.info("自动回复功能已移除，跳过")
        return None

    def maybeRunAutoReply(self, page, autoReplyConfig=None):
        logger.info("自动回复功能已移除，跳过")
        return None

    def updateTableRowData(self, row_index, current, taskSure, taskFaild, taskStatus):
        # 更新 current 列数据
        item = self.tableWidget.item(row_index, 5)
        if item:
            item.setText(str(current))
        else:
            logger.info(f"updateTableRowData失败:{row_index}")
        # 更新 taskSure 列数据
        item = self.tableWidget.item(row_index, 7)
        if item:
            item.setText(str(taskSure))
        else:
            logger.info(f"updateTableRowData失败:{row_index}")
        # 更新 taskFaild 列数据
        item = self.tableWidget.item(row_index, 8)
        if item:
            item.setText(str(taskFaild))
        else:
            logger.info(f"updateTableRowData失败:{row_index}")
        # 更新 taskStatus 列数据
        item = self.tableWidget.item(row_index, 13)
        if item:
            if taskStatus == 1:
                item.setText("暂停中")
            elif taskStatus == 2:
                item.setText("失败")
            elif taskStatus == 3:
                item.setText("完成")
            else:
                item.setText("执行中")
        else:
            logger.info(f"updateTableRowData失败:{row_index}")
        self.syncTaskRecordFromLegacyRow(
            row_index,
            status=self._taskStatusKey(taskStatus),
            progress=self._progressFromLegacyRow(current, taskSure, taskFaild),
        )

    def _progressFromLegacyRow(self, current, taskSure, taskFaild):
        """旧表格的当前/成功/失败计数 → 0-1 进度，用于 6 列任务表的进度列。"""
        try:
            current = int(current)
            task_sure = int(taskSure)
            task_faild = int(taskFaild)
        except (TypeError, ValueError):
            return None
        if current <= 0:
            return 0.0
        finished = min(current, task_sure + task_faild)
        return max(0.0, min(1.0, finished / current))

    def updateStatus(self, row_index, taskStatus):
        item = self.tableWidget.item(row_index, 13)
        if item:
            if taskStatus == 1:
                item.setText("暂停中")
            elif taskStatus == 3:
                item.setText("完成")
            else:
                item.setText("执行中")
        self.syncTaskRecordFromLegacyRow(
            row_index, status=self._taskStatusKey(taskStatus)
        )

    def populateTableData(
        self,
        number,
        current,
        count,
        taskStatus,
        taskCount,
        taskSure,
        taskFaild,
        androidNum,
        CNumber,
        lowRemain,
        highRemain,
        lowTaskTime,
        highTaskTime,
        linkOne,
        tag,
        proxyCC,
        noProxy,
    ):
        # 获取self实例的变量值
        number = int(number)
        url = self.url
        remain = str(lowRemain) + "-" + str(highRemain)
        taskTime = str(lowTaskTime) + "-" + str(highTaskTime)
        if taskStatus:
            taskStatus = "成功"
        else:
            taskStatus = "执行中"

        if proxyCC:
            proxyCC = "2"
        else:
            proxyCC = "1"

        if noProxy:
            noProxyStatus = "否"
        else:
            noProxyStatus = "是"

        # 创建一个二维列表，存储变量的值
        display_url = normalize_target_url(url)
        data = [
            str(CNumber),
            str(tag) + ":" + display_url,
            count,
            str(remain),
            str(taskTime),
            str(current),
            str(taskCount),
            str(taskSure),
            str(taskFaild),
            str(androidNum),
            str(linkOne * 100) + "%",
            str(proxyCC),
            str(noProxyStatus),
            str(taskStatus),
        ]
        # 设置表格的行数和列数
        self.tableWidget.setRowCount(number + 1)
        self.tableWidget.setColumnCount(len(data))
        # 将数据填充到表格中
        for col, value in enumerate(data):
            item = QTableWidgetItem(value)
            self.tableWidget.setItem(number, col, item)
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
        # 方案 A：新任务行同步进 6 列任务表，供右侧抽屉查看（只镜像，不改执行逻辑）
        self.syncTaskRecordFromLegacyRow(
            number,
            target=display_url,
            dwell=f"{lowRemain}-{highRemain}s",
        )

    def autoWindowChange(self):
        if self.autoWindowCheckBox.isChecked():
            self.autoQueery = True
        else:
            self.autoQueery = False

    def netTypeChange(self):
        if self.netTypeCheckBox.isChecked():
            self.wifi = True
        else:
            self.wifi = False
        self.saveIni(cPath)

    def noProxyChange(self):
        if self.noProxyCheckBox.isChecked():
            self.noProxy = True
        else:
            self.noProxy = False
        self.saveIni(cPath)

    def onProxySelectChanged(self):
        if self.proxySelectCheckBox.isChecked():
            self.proxySelect = True
        else:
            self.proxySelect = False
        self.saveIni(cPath)

    def gameModeChange(self):
        if self.gameModeCheckBox.isChecked():
            self.gameMode = True
        else:
            self.gameMode = False
        self.saveIni(cPath)

    def enNetTypeChange(self):
        if self.enNetTypeCheckBox.isChecked():
            self.enNetType = True
        else:
            self.enNetType = False
        self.saveIni(cPath)

    def noEditWechatVerChange(self):
        if self.noEditWechatVerCheckBox.isChecked():
            self.noEditWechatVer = True
        else:
            self.noEditWechatVer = False
        self.saveIni(cPath)

    def openWrtChange(self):
        if self.openWrtCheckBox.isChecked():
            self.openWrt = True
        else:
            self.openWrt = False

    def setScanMode(self, scanMode="wechat"):
        scanMode = str(scanMode or "wechat").strip().lower()
        if scanMode not in {"wechat", "browser", "qq", "soul"}:
            scanMode = "wechat"
        self.scanMode = scanMode
        self.bs = self.scanMode == "browser"

    def onScanModeChanged(self, *_):
        self.setScanMode(self.scanModeComboBox.currentData())
        self.saveIni(cPath)

    def normalChange(self):
        self.setScanMode("browser")

    def randomChange(self):
        if self.randomCheckBox.isChecked():
            self.randomDevice = True
        else:
            self.randomDevice = False

    # ── 顶部提示条（计划书 §6.3：今天 5 种，扩到 8 种）─────────────────────────

    def browserStatusReport(self):
        """实例级缓存的候选全表（§6.2 引擎表 / §6.3 提示条共用）。

        供给层的 `api.status()` 本身不缓存、不写盘；GUI 再缓存一份是因为提示条、
        引擎表、向导三处都要读，没必要各枚举一次（macOS 上实测约 30ms）。
        `refreshBrowserSettings()` / `onBrowserRedetect()` 会清掉这份缓存。
        """
        cached = getattr(self, "_browser_status_report", None)
        if cached is None:
            cached = collect_browser_status()
            self._browser_status_report = cached
        return cached

    def invalidateBrowserCache(self) -> None:
        """丢本层缓存 + 让供给层的 5s 缓存失效（装完 / 重新检测时调，§4.4）。"""
        self._browser_status_report = None
        self._browser_manifest_cache = None
        self._browser_version_cache = None
        try:
            browser_provision_api.invalidate()
        except Exception as exc:  # noqa: BLE001 - 供给层不可用时只丢本层缓存
            logger.debug("供给层缓存清理失败：{}", exc)

    @staticmethod
    def browserSelectedCandidate(report, engine: str):
        """从 ProvisionReport 里取某引擎的选中候选；报告缺失/形状不对都返回 None。"""
        if report is None:
            return None
        selection = None
        for_engine = getattr(report, "for_engine", None)
        if callable(for_engine):
            selection = for_engine(engine)
        if selection is None:
            return None
        return getattr(selection, "selected", None)

    @staticmethod
    def renderBrowserHint(key: str, **values: str) -> str:
        """按 BROWSER_HINT_VARIANTS 渲染；缺省槽位用兜底文案（永不 KeyError）。"""
        template = BROWSER_HINT_VARIANTS[key]
        panel = _browser_panel()
        # 所有变体的槽位一次给全：漏一个就会在真实配置（source_filtered）上 KeyError。
        slots = {
            "brand": values.get("brand", "我的 Chrome"),
            "version": values.get("version") or panel.VERSION_UNKNOWN,
            "notes": values.get("notes", ""),
            "source_label": values.get("source_label", "系统"),
            "source": values.get("source", "auto"),
        }
        return template.format(**slots)

    def browserSettings(self):
        """当前九键设置快照（首次取用时构造并发布给惰性视图/供给层，t21）。"""
        settings = getattr(self, "_browser_settings", None)
        if settings is None:
            settings = publish_browser_settings(self)
            self._browser_settings = settings
        return settings

    def browserSelection(self, engine: str):
        """某引擎的 EngineSelection（没有候选/报告缺失时 None）。"""
        report = self.browserStatusReport()
        if report is None:
            return None
        for_engine = getattr(report, "for_engine", None)
        return for_engine(engine) if callable(for_engine) else None

    def browserHintState(self) -> tuple[str, str]:
        """返回（状态键, 文案）：BROWSER_HINT_VARIANTS 的 9 种之一。

        判定只看「当前选择 + 该引擎的首选候选」，不 fork、不写盘；真正的内核仍由
        select_engine 决定——本函数只负责说清楚「现在会用哪个、能不能用、要注意什么」。

        t21：`browserSource` 把来源收窄后，本来可用的候选会被供给层标成
        `source_not_allowed` 并淘汰。这种情况不能再说「没检测到 Chrome」——用户会去
        重装 Chrome 而问题在设置里，所以单列 `source_filtered` 文案。
        """
        engine = normalize_browser_engine(
            getattr(self, "browserEngine", BROWSER_ENGINE_AUTO)
        )
        source_mode = normalize_browser_source(
            getattr(self, "browserSource", "auto")
        )
        report = self.browserStatusReport()
        chromium = self.browserSelectedCandidate(report, BROWSER_ENGINE_CHROMIUM)
        firefox = self.browserSelectedCandidate(report, BROWSER_ENGINE_FIREFOX)

        def _source_filtered() -> tuple[str, str]:
            return "source_filtered", self.renderBrowserHint(
                "source_filtered",
                source_label=BROWSER_SOURCE_LABELS.get(source_mode, source_mode),
                source=source_mode,
            )

        if engine == BROWSER_ENGINE_CHROMIUM:
            if chromium is None:
                if source_mode != "auto":
                    return _source_filtered()
                return "chrome_missing", self.renderBrowserHint("chrome_missing")
            return self._chromiumHint(chromium)

        if engine == BROWSER_ENGINE_FIREFOX:
            if firefox is None and source_mode != "auto":
                return _source_filtered()
            if firefox is not None and getattr(firefox, "source", "") == "managed":
                return self._managedFirefoxHint(firefox)
            return "firefox_ini", self.renderBrowserHint("firefox_ini")

        # auto（默认）：Firefox 优先，缺了才回退 Chromium —— 与 select_engine 的 R2 同序。
        if firefox is not None:
            if getattr(firefox, "source", "") == "managed":
                return self._managedFirefoxHint(firefox)
            return "default_firefox_ready", self.renderBrowserHint("default_firefox_ready")
        if chromium is not None:
            return "auto_fallback_chromium", self.renderBrowserHint(
                "auto_fallback_chromium"
            )
        if source_mode != "auto":
            return _source_filtered()
        return "no_kernel", self.renderBrowserHint("no_kernel")

    def _chromiumHint(self, candidate) -> tuple[str, str]:
        """Chrome/Chromium/Edge 的提示：可用 → 就绪；有告警 → 警告（不吞掉原因）。"""
        panel = _browser_panel()
        channel = str(getattr(candidate, "channel", "") or "")
        brand = "Edge" if channel == "edge" else "我的 Chrome"
        engine = str(getattr(candidate, "engine", "") or BROWSER_ENGINE_CHROMIUM)
        version = panel.format_version(self.browserCandidateVersion(engine, candidate))
        if panel.candidate_status(candidate) == panel.STATUS_WARNING:
            notes = "；".join(panel.candidate_notes(candidate)) or "需要人工确认"
            return "chrome_warning", self.renderBrowserHint(
                "chrome_warning", brand=brand, version=version, notes=notes
            )
        return "chrome_ready", self.renderBrowserHint(
            "chrome_ready", brand=brand, version=version
        )

    def _managedFirefoxHint(self, candidate) -> tuple[str, str]:
        panel = _browser_panel()
        version = panel.format_version(
            self.browserCandidateVersion(BROWSER_ENGINE_FIREFOX, candidate)
        )
        return "managed_firefox_ready", self.renderBrowserHint(
            "managed_firefox_ready", version=version
        )

    def browserHintText(self) -> str:
        """顶部内核提示条的运行时文案（计划书 §6.3 的 8 种之一）。

        只表达「当前选择 + 可用性」，不参与内核判定；真正的内核仍由 select_engine 决定。
        """
        return self.browserHintState()[1]

    def refreshBrowserHint(self, overridden: bool = False) -> str:
        """刷新顶部提示条；overridden=True 时标注「已覆盖配置文件」（计划书 §4.2）。

        状态着色按 §6.3 的八种文案分档：就绪 success、告警 warning、缺失 danger。
        """
        key, text = self.browserHintState()
        if overridden:
            text = f"已覆盖配置文件的 Firefox 选择 · {text}"
        label = getattr(self, "browserHintLabel", None)
        if label is not None:
            label.setText(text)
            apply_ui_properties(label, status=BROWSER_HINT_STATUS.get(key, "warning"))
        return text

    def chromeChange(self):
        """勾选框 ⇄ setting.ini 的接线（计划书 §4.2）。

        勾选 → browserEngine=chromium；取消 → browserEngine=auto（默认仍为 Firefox）。
        ini 显式写 firefox 时界面显示未勾选；用户一点击就视为显式覆盖：写回新值、记一条
        日志并在提示条标注「已覆盖配置文件」，不做静默归一。
        """
        previous = normalize_browser_engine(
            getattr(self, "browserEngine", BROWSER_ENGINE_AUTO)
        )
        if self.chromeCheckBox.isChecked():
            self.chrome = True
            self.browserEngine = BROWSER_ENGINE_CHROMIUM
            # if self.bs == True:
            #     self.chrome = True
            # else:
            #     msgBox = QMessageBox()
            #     msgBox.setWindowIcon(QIcon(self.icon))
            #     msgBox.setWindowTitle("切换浏览器失败")
            #     msgBox.setText(f"需要先切换为非微信浏览器才能使用外部浏览器\n并需要安装chrome且路径为: \n{CHROME_PATH}")
            #     msgBox.exec()
            #     self.chrome = False
            #     self.chromeCheckBox.setChecked(False)
        else:
            self.chrome = False
            self.browserEngine = BROWSER_ENGINE_AUTO
        overridden = previous == BROWSER_ENGINE_FIREFOX
        if overridden:
            logger.info(
                "勾选框已覆盖 setting.ini 的 firefox 选择，browserEngine 改为 {}",
                self.browserEngine,
            )
        self.refreshBrowserHint(overridden=overridden)
        self.saveIni(cPath)

    # ── 设置页「浏览器」区块（计划书 §6.2）+ 首启向导（§6.1）───────────────────

    def configureBrowserSettingsUi(self):
        """把 ui/GUI.ui 的浏览器区块接到逻辑上，并做首次填充（§6.2）。

        只接线 + 填表，不做任何安装动作：向导何时弹由 T8 的触发逻辑决定
        （browserSetupSeen / browserAutoInit 三态）。
        """
        # 首次进入设置页：把九键从 GUI 属性汇总成「当前快照」（t21 单一来源）。
        # 之后 saveIni 会持续刷新它——惰性可执行视图与状态刷新都读这一份。
        self._browser_settings = publish_browser_settings(self)
        for table, headers in (
            (self.browserTable, BROWSER_TABLE_HEADERS),
            (self.browserWizardTable, BROWSER_WIZARD_HEADERS),
        ):
            table.setColumnCount(len(headers))
            table.setHorizontalHeaderLabels(list(headers))
            table.setRowCount(0)
            table.setWordWrap(False)
            table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
            table.verticalHeader().setVisible(False)
        # 路径列拉伸，其余按内容宽度：默认只显示文件名，勾「显示完整路径」才展开。
        header = self.browserTable.horizontalHeader()
        header.setStretchLastSection(True)
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        # 向导里的候选表固定高度：一屏三步，不要和引擎表抢纵向空间。
        self.browserWizardTable.setFixedHeight(120)
        wizard_header = self.browserWizardTable.horizontalHeader()
        wizard_header.setStretchLastSection(True)
        wizard_header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        wizard_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)

        self.browserShowPathCheckBox.setChecked(False)
        self.browserShowPathCheckBox.clicked.connect(self.onBrowserShowPathToggled)

        for button in (
            self.browserRedetectButton,
            self.browserInstallButton,
            self.browserPathButton,
            self.browserOpenDirButton,
            self.browserProbeButton,
            self.browserSetCurrentButton,
            self.browserCleanupButton,
            self.browserWizardRescanButton,
            self.browserWizardBackButton,
            self.browserWizardSkipButton,
            self.browserWizardFoldButton,
            self.browserWizardDoneButton,
            self.browserOpenManifestButton,
            self.browserCopyDiagnosticsButton,
        ):
            apply_ui_properties(button, variant="ghost")
        for button in (self.browserWizardNextButton, self.browserWizardInstallButton):
            apply_ui_properties(button, variant="primary")
        apply_ui_properties(self.browserGroupBox, uiRole="card")
        apply_ui_properties(self.browserStatusLabel, status="info")
        for caption in (
            self.browserWizardHintLabel,
            self.browserTableTitleLabel,
            self.browserManifestCaptionLabel,
            self.browserManifestPathLabel,
        ):
            apply_ui_properties(caption, uiRole="caption")

        self.browserDownloadProxyComboBox.clear()
        for label, value in (
            ("跟随任务代理", "task"),
            ("跟随系统代理", "system"),
            ("直连", "none"),
        ):
            self.browserDownloadProxyComboBox.addItem(label, value)
        self.browserAutoInitComboBox.clear()
        for label, value in (
            ("询问我", "ask"),
            ("总是自动初始化", "always"),
            ("从不自动初始化", "never"),
        ):
            self.browserAutoInitComboBox.addItem(label, value)
        self.syncBrowserAdvancedFields()

        self.browserMirrorLineEdit.editingFinished.connect(
            self.onBrowserMirrorChanged
        )
        self.browserPinnedVersionLineEdit.editingFinished.connect(
            self.onBrowserPinnedVersionChanged
        )
        self.browserDownloadProxyComboBox.currentIndexChanged.connect(
            self.onBrowserDownloadProxyChanged
        )
        self.browserAutoInitComboBox.currentIndexChanged.connect(
            self.onBrowserAutoInitChanged
        )
        for button, slot in (
            (self.browserRedetectButton, self.onBrowserRedetect),
            (self.browserInstallButton, self.onBrowserInstall),
            (self.browserPathButton, self.onBrowserChoosePath),
            (self.browserOpenDirButton, self.onBrowserOpenDir),
            (self.browserProbeButton, self.onBrowserProbe),
            (self.browserSetCurrentButton, self.onBrowserSetCurrent),
            (self.browserCleanupButton, self.onBrowserCleanup),
            (self.browserCopyDiagnosticsButton, self.onBrowserCopyDiagnostics),
            (self.browserOpenManifestButton, self.onBrowserOpenManifest),
            (self.browserWizardRescanButton, self.onBrowserWizardRescan),
            (self.browserWizardNextButton, self.onBrowserWizardNext),
            (self.browserWizardBackButton, self.onBrowserWizardBack),
            (self.browserWizardInstallButton, self.onBrowserWizardInstall),
            (self.browserWizardSkipButton, self.onBrowserWizardSkip),
            (self.browserWizardFoldButton, self.onBrowserWizardFold),
            (self.browserWizardDoneButton, self.onBrowserWizardDone),
        ):
            button.clicked.connect(slot)

        self.browserManifestPathLabel.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
        )
        self.browserHintLabel.setToolTip(
            "内核提示条：托管 Firefox / 使用我的 Chrome（含版本）/ 告警（隔离位、Edge "
            "指纹差异）/ 未找到可用内核 → 点「设置 → 浏览器」初始化。"
        )
        self._browser_install_events: list = []
        self._browser_install_lock = threading.Lock()
        self._browser_install_running = False
        self._browser_install_terminal_pending = False
        self._browser_install_result = None
        self._browser_install_rate_value = 0.0
        self._browser_install_sample = None
        self._browser_wizard_state = BROWSER_WIZARD_DETECT
        self.browserWizardStack.setCurrentIndex(
            BROWSER_WIZARD_PAGE_INDEX[BROWSER_WIZARD_DETECT]
        )
        self.refreshBrowserSettings()

    def syncBrowserAdvancedFields(self) -> None:
        """把 ini 值回填到高级项（只回填，不触发保存、不弹提示）。"""
        self.browserMirrorLineEdit.setText(str(getattr(self, "browserMirror", "") or ""))
        self.browserPinnedVersionLineEdit.setText(
            str(getattr(self, "browserPinnedVersion", "") or "")
        )
        proxy = normalize_browser_download_proxy(
            getattr(self, "browserDownloadProxy", "task")
        )
        index = self.browserDownloadProxyComboBox.findData(proxy)
        self.browserDownloadProxyComboBox.setCurrentIndex(index if index >= 0 else 0)
        auto_init = normalize_browser_auto_init(getattr(self, "browserAutoInit", "ask"))
        index = self.browserAutoInitComboBox.findData(auto_init)
        self.browserAutoInitComboBox.setCurrentIndex(index if index >= 0 else 0)

    # ---- 数据层：候选 / manifest -------------------------------------------

    def browserManifestSnapshot(self) -> dict:
        """manifest 只读视图（实例级缓存）；`state="missing"` 表示还没装过托管版本。"""
        cached = getattr(self, "_browser_manifest_cache", None)
        if cached is None:
            cached = collect_browser_manifest()
            self._browser_manifest_cache = cached
        return cached

    def browserManifestInstalls(self) -> dict[tuple[str, str], dict]:
        """(engine, version) → 安装记录；用来给引擎表补「最近校验」。"""
        snapshot = self.browserManifestSnapshot()
        records = snapshot.get("installs") if isinstance(snapshot, dict) else None
        result: dict[tuple[str, str], dict] = {}
        for record in records or ():
            if not isinstance(record, dict):
                continue
            key = (str(record.get("engine") or ""), str(record.get("version") or ""))
            result[key] = record
        return result

    def browserStatusRows(self, report=None) -> list[dict]:
        """候选 → 表格行（可用优先、其后被淘汰的；顺序沿用 resolve 的 rank）。"""
        report = self.browserStatusReport() if report is None else report
        if report is None:
            return []
        panel = _browser_panel()
        show_full = bool(
            getattr(self, "browserShowPathCheckBox", None) is not None
            and self.browserShowPathCheckBox.isChecked()
        )
        candidates: list = []
        for selection in getattr(report, "selections", ()) or ():
            candidates.extend(getattr(selection, "ranked", ()) or ())
            candidates.extend(getattr(selection, "rejected", ()) or ())
        rows = panel.rows_for_candidates(candidates, show_full_path=show_full)
        overrides = self.browserVersionOverrides(report)
        installs = self.browserManifestInstalls()
        for row, candidate in zip(rows, candidates):
            version = overrides.get(
                (row["engine"], str(getattr(candidate, "path", "") or ""))
            )
            if version:
                row["version"] = version
            record = installs.get((row["engine"], row["version"]))
            if record is not None:
                row["verified_at"] = str(record.get("verified_at") or "—")
        return rows

    def browserVersionOverrides(self, report=None) -> dict[tuple[str, str], str]:
        """缺版本时只对「选中的候选」补跑闸门⑦，结果按 (engine, path) 缓存。"""
        cached = getattr(self, "_browser_version_cache", None)
        if cached is not None:
            return cached
        report = self.browserStatusReport() if report is None else report
        resolved: dict[tuple[str, str], str] = {}
        for engine in (BROWSER_ENGINE_CHROMIUM, BROWSER_ENGINE_FIREFOX):
            candidate = self.browserSelectedCandidate(report, engine)
            if candidate is None:
                continue
            if str(getattr(candidate, "version", "") or "").strip():
                continue
            version = probe_browser_version(engine, candidate)
            if version:
                resolved[(engine, str(getattr(candidate, "path", "") or ""))] = version
        self._browser_version_cache = resolved
        return resolved

    def browserCandidateVersion(self, engine: str, candidate) -> str:
        """候选的展示版本：优先闸门⑦补到的版本，其次候选自带版本。"""
        if candidate is None:
            return ""
        overrides = self.browserVersionOverrides()
        version = overrides.get((engine, str(getattr(candidate, "path", "") or "")))
        if version:
            return version
        return str(getattr(candidate, "version", "") or "").strip()

    def browserWizardRows(self, rows=None) -> list[dict]:
        """向导第 1 步的行：每个引擎的候选各一行；没有候选时给占位行。"""
        panel = _browser_panel()
        rows = self.browserStatusRows() if rows is None else list(rows)
        wizard: list[dict] = []
        for engine in (BROWSER_ENGINE_CHROMIUM, BROWSER_ENGINE_FIREFOX):
            engine_rows = [row for row in rows if row["engine"] == engine]
            if not engine_rows:
                wizard.append(
                    {
                        "engine": engine,
                        "engine_label": panel.ENGINE_LABELS.get(engine, engine),
                        "candidate": "（未找到候选）",
                        "path": "—",
                        "status": "missing",
                        "status_text": "未找到",
                        "tooltip": "",
                    }
                )
                continue
            for row in engine_rows:
                wizard.append(
                    {
                        "engine": engine,
                        "engine_label": row["engine_label"],
                        "candidate": (
                            f"{row['source_label']} · {row['version']} · {row['channel']}"
                        ),
                        "path": row["path"],
                        "status": row["status"],
                        "status_text": row["status_text"],
                        "tooltip": row.get("tooltip", ""),
                    }
                )
        return wizard

    def browserStatusSummary(self, rows=None, snapshot=None) -> str:
        """引擎表下方的一句话：两个引擎各几个候选 + 告警/托管安装状态。"""
        panel = _browser_panel()
        rows = list(getattr(self, "_browser_rows_cache", []) if rows is None else rows)
        snapshot = (
            self.browserManifestSnapshot() if snapshot is None else dict(snapshot or {})
        )
        parts = [
            panel.engine_summary(rows, BROWSER_ENGINE_CHROMIUM),
            panel.engine_summary(rows, BROWSER_ENGINE_FIREFOX),
        ]
        warnings = [row for row in rows if row.get("status") == panel.STATUS_WARNING]
        if warnings:
            first = warnings[0]
            parts.append(
                f"{len(warnings)} 条警告：{first['engine_label']} {first['version']} — "
                + "；".join(first.get("notes") or ())
            )
        if str(snapshot.get("state") or "") == "missing":
            parts.append("尚无托管安装（点「下载或更新」或走向导）")
        # t21：来源被收窄 / 钉版缺失 / 自定义来源没填路径，都要在状态行说清楚，
        # 否则用户只会看到「未找到」，然后把浏览器重装一遍。
        source_mode = normalize_browser_source(getattr(self, "browserSource", "auto"))
        engine = self.browserInstallEngine()
        if source_mode != "auto" and not any(
            row.get("ok") for row in rows if row.get("engine") == engine
        ):
            parts.append(
                f"browserSource={source_mode}：只用"
                f"{BROWSER_SOURCE_LABELS.get(source_mode, source_mode)}来源的浏览器"
                "（其它来源的候选已被过滤）"
            )
        if self.browserPinnedVersionMissing():
            pinned = normalize_browser_pinned_version(
                getattr(self, "browserPinnedVersion", "")
            )
            parts.append(
                f"已钉版 {pinned}，但 {engine} 没有该版本的可用候选："
                "先安装该版本或清空 browserPinnedVersion"
            )
        if self.browserCustomSourceBlocked():
            parts.append("自定义来源需要填路径：点「指定路径…」选一个可执行文件（下载已禁用）")
        return " · ".join(parts)

    def browserCustomSourceBlocked(self) -> bool:
        """source=custom 但两个自定义路径都空：下载必然失败，先拦下来（§6.1 第 2 步）。"""
        if normalize_browser_source(getattr(self, "browserSource", "auto")) != "custom":
            return False
        return not bool(
            normalize_browser_path(getattr(self, "browserChromePath", ""))
            or normalize_browser_path(getattr(self, "browserFirefoxPath", ""))
        )

    def browserPinnedVersionMissing(self) -> bool:
        """`browserPinnedVersion` 指向本机没有的版本（钉版缺失，§3.6）。

        判定依据是供给层的选择结果：选中项的版本不等于钉版，或（没有选中项时）
        explanation 里明确说了「已钉版」——不去猜 manifest 内容，避免两套口径。
        """
        pinned = normalize_browser_pinned_version(
            getattr(self, "browserPinnedVersion", "")
        )
        if not pinned:
            return False
        selection = self.browserSelection(self.browserInstallEngine())
        if selection is None:
            return False
        selected = getattr(selection, "selected", None)
        if selected is not None:
            return str(getattr(selected, "version", "") or "") != pinned
        return "钉" in str(getattr(selection, "explanation", "") or "")

    def applyBrowserActionAvailability(self) -> dict:
        """按「自定义来源是否填了路径」「钉版是否缺失」刷新按钮可用性与 tooltip。"""
        blocked_custom = self.browserCustomSourceBlocked()
        missing_pinned = self.browserPinnedVersionMissing()
        installing = bool(getattr(self, "_browser_install_running", False))
        for button in (
            getattr(self, "browserInstallButton", None),
            getattr(self, "browserWizardInstallButton", None),
        ):
            if button is None:
                continue
            button.setEnabled(not (blocked_custom or installing))
            button.setToolTip(
                "自定义来源需要填路径：先点「指定路径…」选一个可执行文件，再下载"
                if blocked_custom
                else ""
            )
        set_current = getattr(self, "browserSetCurrentButton", None)
        if set_current is not None:
            set_current.setEnabled(not missing_pinned)
            set_current.setToolTip(
                f"已钉版 {normalize_browser_pinned_version(self.browserPinnedVersion)}，"
                "但本机没装该版本：先安装该版本或清空钉版"
                if missing_pinned
                else ""
            )
        return {"custom_blocked": blocked_custom, "pinned_missing": missing_pinned}

    def browserWizardDetectSummary(self, report=None) -> str:
        """向导第 1 步的说明：优先用 resolve 的「为什么没有」明细（§3.3 规则 6）。"""
        report = self.browserStatusReport() if report is None else report
        lines: list[str] = []
        for selection in getattr(report, "selections", ()) or ():
            explanation = str(getattr(selection, "explanation", "") or "").strip()
            if explanation:
                lines.append(explanation)
        if not lines:
            lines.append(
                "两个引擎都有可用候选：下一步选择用哪个，或直接用检测到的 Chrome。"
            )
        return "\n".join(lines)

    def refreshBrowserSettings(self, report=None) -> list[dict]:
        """重填引擎表 / 向导候选表 / manifest 区；返回行（测试直接断言行内容）。"""
        panel = _browser_panel()
        rows = self.browserStatusRows(report)
        self._fillBrowserTable(self.browserTable, rows)
        # 两张引擎卡片（§6.1 第 1 步）：一行一句话说清「这个引擎找到几个」。
        for card, engine in (
            (self.browserWizardChromiumCardLabel, BROWSER_ENGINE_CHROMIUM),
            (self.browserWizardFirefoxCardLabel, BROWSER_ENGINE_FIREFOX),
        ):
            card.setText(panel.engine_summary(rows, engine))
            apply_ui_properties(card, status="info")
        wizard_rows = self.browserWizardRows(rows)
        self._fillBrowserWizardTable(self.browserWizardTable, wizard_rows)
        self.browserWizardDetectHintLabel.setText(self.browserWizardDetectSummary(report))
        snapshot = self.browserManifestSnapshot()
        path = str(snapshot.get("path") or "")
        self.browserManifestPathLabel.setText(path or "未定位（首次安装后生成）")
        self.browserStatusLabel.setText(self.browserStatusSummary(rows, snapshot))
        chromium_ready = any(
            row["engine"] == BROWSER_ENGINE_CHROMIUM and row.get("ok") for row in rows
        )
        self.browserWizardSystemRadio.setEnabled(chromium_ready)
        self.browserWizardSystemRadio.setToolTip(
            ""
            if chromium_ready
            else "未检测到系统 Chrome：可改用「下载托管 Firefox」或「指定路径…」"
        )
        self._browser_rows_cache = rows
        # 状态与按钮可用性必须一起刷新：自定义来源没填路径 / 钉版缺失都会改变按钮。
        self.applyBrowserActionAvailability()
        return rows

    def _fillBrowserTable(self, table, rows) -> None:
        """引擎表（§6.2）：状态列直接显示「警告 · 原因」，不可用行带 reason。"""
        table.setRowCount(0)
        table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            values = (
                (row["engine_label"], row.get("tooltip", "")),
                (row["source_label"], f"通道：{row['channel']}"),
                (row["version"], ""),
                (row["arch"], ""),
                (row["path"], row.get("path_full", "")),
                (row["status_text"], row.get("tooltip", "")),
                (row["verified_at"] or "—", ""),
            )
            for column, (text, tooltip) in enumerate(values):
                item = QTableWidgetItem(str(text))
                item.setFlags(
                    Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled
                )
                if tooltip:
                    item.setToolTip(str(tooltip))
                item.setData(Qt.ItemDataRole.UserRole, row["status"])
                table.setItem(index, column, item)

    def _fillBrowserWizardTable(self, table, wizard_rows) -> None:
        table.setRowCount(0)
        table.setRowCount(len(wizard_rows))
        for index, row in enumerate(wizard_rows):
            values = (
                (row["engine_label"], ""),
                (row["candidate"], ""),
                (row["path"], ""),
                (row["status_text"], row.get("tooltip", "")),
            )
            for column, (text, tooltip) in enumerate(values):
                item = QTableWidgetItem(str(text))
                item.setFlags(
                    Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled
                )
                if tooltip:
                    item.setToolTip(str(tooltip))
                item.setData(Qt.ItemDataRole.UserRole, row["status"])
                table.setItem(index, column, item)

    # ---- 向导三态（§6.1）---------------------------------------------------

    def browserWizardState(self) -> str:
        return str(getattr(self, "_browser_wizard_state", BROWSER_WIZARD_DETECT))

    def setBrowserWizardState(self, state: str) -> str:
        """推进向导三态；非法状态直接 ValueError（静默停在一页比报错更难查）。"""
        text = str(state or "").strip().lower()
        if text not in BROWSER_WIZARD_STATES:
            raise ValueError(
                f"未知向导状态：{state!r}（可选 {BROWSER_WIZARD_STATES}）"
            )
        self._browser_wizard_state = text
        stack = getattr(self, "browserWizardStack", None)
        if stack is not None:
            stack.setCurrentIndex(BROWSER_WIZARD_PAGE_INDEX[text])
            stack.setVisible(True)
        if text == BROWSER_WIZARD_INSTALL:
            self.browserWizardProgressBar.setValue(0)
            self.browserWizardProgressLabel.setText("准备中…")
        elif text == BROWSER_WIZARD_READY:
            self.browserWizardProgressBar.setValue(100)
        return text

    def browserWizardChoice(self) -> str:
        """第 2 步当前选中的选项（默认推荐托管 Firefox）。"""
        if self.browserWizardSystemRadio.isChecked():
            return BROWSER_KERNEL_SYSTEM_CHROME
        if self.browserWizardSkipRadio.isChecked():
            return BROWSER_KERNEL_SKIP
        return BROWSER_KERNEL_MANAGED_FIREFOX

    def chooseBrowserKernel(self, choice: str | None = None) -> dict[str, str]:
        """把向导选择落到 setting.ini（§6.1 第 2 步）：返回写入的键值。

        - 托管 Firefox：browserSource=managed + browserEngine=auto（保持默认 Firefox 口径）；
        - 系统 Chrome：browserSource=system + browserEngine=chromium（= 勾选框）；
        - 先跳过：只写 browserSetupSeen=1，不动内核选择。
        """
        selected = str(choice or self.browserWizardChoice()).strip().lower()
        if selected not in BROWSER_WIZARD_CHOICES:
            raise ValueError(
                f"未知初始化选项：{choice!r}（可选 {BROWSER_WIZARD_CHOICES}）"
            )
        if selected == BROWSER_KERNEL_MANAGED_FIREFOX:
            self.browserSource = "managed"
            self.browserEngine = BROWSER_ENGINE_AUTO
            self.chrome = False
        elif selected == BROWSER_KERNEL_SYSTEM_CHROME:
            self.browserSource = "system"
            self.browserEngine = BROWSER_ENGINE_CHROMIUM
            self.chrome = True
        # 选完就算「已看过向导」；skip 也同理，否则下次启动还会弹同一个向导。
        self.browserSetupSeen = "1"
        checkbox = getattr(self, "chromeCheckBox", None)
        if checkbox is not None:
            # setChecked 不触发 clicked：这里只做显示同步，不会反过来再调 chromeChange。
            checkbox.setChecked(self.chrome)
        self.refreshBrowserHint()
        self.saveIni(cPath)
        return {
            BROWSER_ENGINE_INI_KEY: self.browserEngine,
            BROWSER_SOURCE_INI_KEY: self.browserSource,
            BROWSER_SETUP_SEEN_INI_KEY: self.browserSetupSeen,
        }

    def onBrowserWizardNext(self) -> str:
        return self.setBrowserWizardState(BROWSER_WIZARD_CHOOSE)

    def onBrowserWizardBack(self) -> str:
        return self.setBrowserWizardState(BROWSER_WIZARD_DETECT)

    def onBrowserWizardRescan(self) -> list[dict]:
        self.invalidateBrowserCache()
        rows = self.refreshBrowserSettings()
        self.setBrowserWizardState(BROWSER_WIZARD_DETECT)
        self.browserStatusLabel.setText("已重新检测（含注册表 / Cask / snap / flatpak）")
        return rows

    def onBrowserWizardInstall(self) -> dict:
        """第 3 步：托管 Firefox 走下载；系统 Chrome 不需要下载，直接标就绪。"""
        choice = self.browserWizardChoice()
        if choice == BROWSER_KERNEL_SKIP:
            return dict(self.onBrowserWizardSkip(), started=False)
        written = self.chooseBrowserKernel(choice)
        if choice == BROWSER_KERNEL_SYSTEM_CHROME:
            self.setBrowserWizardState(BROWSER_WIZARD_INSTALL)
            self.browserWizardProgressBar.setValue(100)
            self.browserWizardProgressLabel.setText(
                "已选择系统 Chrome：无需下载，可直接开始任务"
            )
            self.setBrowserWizardState(BROWSER_WIZARD_READY)
            self.browserStatusLabel.setText(
                "已使用系统 Chrome（点「运行探针」可验证真实启动）"
            )
            return {**written, "choice": choice, "started": False}
        started = self.startBrowserInstall(BROWSER_ENGINE_FIREFOX, skip_probe=False)
        return {**written, "choice": choice, "started": bool(started)}

    def onBrowserWizardSkip(self) -> dict[str, str]:
        written = self.chooseBrowserKernel(BROWSER_KERNEL_SKIP)
        self.setBrowserWizardState(BROWSER_WIZARD_SKIPPED)
        self.browserWizardProgressLabel.setText(
            "已跳过：应用仍可启动，任务前会再提示初始化"
        )
        self.browserStatusLabel.setText(
            "已跳过初始化 · 应用可启动，首次任务前会再提示一次"
        )
        return written

    def onBrowserWizardFold(self) -> bool:
        """折叠到后台：安装继续跑（工作线程不受影响），只收起向导页。"""
        self.browserWizardStack.setVisible(False)
        self.browserStatusLabel.setText(
            "安装已在后台继续 · 完成后引擎表会自动刷新"
        )
        return True

    def onBrowserWizardDone(self) -> str:
        self.browserWizardStack.setVisible(True)
        return self.setBrowserWizardState(BROWSER_WIZARD_DETECT)

    # ── 首次启动触发（计划书 §6.1）───────────────────────────────────────────

    def browserKernelAvailability(self, report=None) -> dict:
        """两个引擎各自有没有「能用的候选」；`available` = 任一可用。

        判定口径与 /healthz 一致（有可被驱动的 Firefox / 有可用的 Chromium 候选），
        但数据来自本页的候选全表，所以能同时给出「为什么没有」的原因。
        """
        report = self.browserStatusReport() if report is None else report
        available = {
            BROWSER_ENGINE_CHROMIUM: self.browserSelectedCandidate(
                report, BROWSER_ENGINE_CHROMIUM
            )
            is not None,
            BROWSER_ENGINE_FIREFOX: self.browserSelectedCandidate(
                report, BROWSER_ENGINE_FIREFOX
            )
            is not None,
        }
        return {
            BROWSER_ENGINE_CHROMIUM: available[BROWSER_ENGINE_CHROMIUM],
            BROWSER_ENGINE_FIREFOX: available[BROWSER_ENGINE_FIREFOX],
            "available": any(available.values()),
        }

    def showBrowserOnboarding(self) -> dict:
        """把界面切到「设置 → 浏览器」并停在向导检测页（§6.1 第 1 步）。"""
        switched = False
        set_active_page = getattr(self, "setActivePage", None)
        if callable(set_active_page):
            switched = bool(set_active_page(BROWSER_SETTINGS_PAGE_INDEX))
        stack = getattr(self, "browserWizardStack", None)
        if stack is not None:
            stack.setVisible(True)
        self.setBrowserWizardState(BROWSER_WIZARD_DETECT)
        self.refreshBrowserSettings()
        apply_ui_properties(self.browserStatusLabel, status="warning")
        return {"settings_page": BROWSER_SETTINGS_PAGE_INDEX, "switched": switched}

    def startFirstRunOnboarding(self, *, interactive: bool = True) -> dict:
        """首次启动触发（§6.1）：任一引擎无可用候选且 browserSetupSeen != 1 时进向导。

        三态（browserAutoInit，§8.1）：

        - `ask`（默认）：停在检测页等用户选（推荐托管 Firefox / 用我的 Chrome / 先跳过）；
        - `always`：直接按「托管 Firefox」执行——写 browserSource=managed、setupSeen=1
          并起安装（与用户手点「开始初始化」同一条路径，不搞第二套逻辑）；
        - `never`：不弹向导，只把状态行/提示条置成「未找到可用内核」，留给用户手动点。

        `interactive=False` 只做判定与状态机切换、不导航（供启动自检/测试用）。
        返回决策 dict，GUI 启动与测试共用同一份判定，避免「测试里一套、真启动另一套」。
        """
        availability = self.browserKernelAvailability()
        decision = {
            "show": False,
            "mode": "ready",
            "reason": "",
            "available": availability,
            "started": False,
            "settings_page": None,
            "wizard_state": self.browserWizardState(),
        }
        if availability["available"]:
            decision["reason"] = "已有可用内核，不打扰"
            return decision

        if str(getattr(self, "browserSetupSeen", "0")) == "1":
            decision["mode"] = "skipped"
            decision["reason"] = "browserSetupSeen=1：向导已看过，不再自动弹"
            return decision

        auto_init = normalize_browser_auto_init(
            getattr(self, "browserAutoInit", "ask")
        )
        if auto_init == "never":
            decision["mode"] = "never"
            decision["reason"] = "browserAutoInit=never：只提示，不自动初始化"
            self.browserStatusLabel.setText(
                "未找到可用内核 · browserAutoInit=never：未自动初始化；"
                "可用「下载或更新」或「指定路径…」手动处理"
            )
            self.refreshBrowserHint()
            self._promptBrowser("onboarding", decision)
            return decision

        if interactive:
            shown = self.showBrowserOnboarding()
            decision["settings_page"] = shown["settings_page"]
        else:
            self.setBrowserWizardState(BROWSER_WIZARD_DETECT)
        decision["show"] = True
        decision["mode"] = "ask" if auto_init == "ask" else "always"
        decision["reason"] = f"browserAutoInit={auto_init}"
        if auto_init == "always":
            # 「直接进执行态」= 走用户点「开始初始化」的同一条路径（含 setupSeen=1）。
            self.chooseBrowserKernel(BROWSER_KERNEL_MANAGED_FIREFOX)
            decision["started"] = bool(self.startBrowserInstall(BROWSER_ENGINE_FIREFOX))
        decision["wizard_state"] = self.browserWizardState()
        self._promptBrowser("onboarding", decision)
        return decision

    def _promptBrowser(self, kind: str, payload: dict) -> None:
        """提示统一走注入点；缺省只写日志（GUI 不弹阻塞模态框，避免启动被卡住）。"""
        hook = BROWSER_GUI_HOOKS.get("prompt")
        if hook is not None:
            try:
                hook(kind, payload)
            except Exception as exc:  # noqa: BLE001 - 提示失败不能影响启动/任务
                logger.debug("浏览器提示钩子失败：{}", exc)
                return
        logger.info(
            "浏览器提示[{}]：{}",
            kind,
            str(payload.get("mode") or payload.get("message") or ""),
        )

    def browserTaskGate(self, report=None) -> dict:
        """任务启动前的前置检查（§6.1：先跳过不阻断启动，但任务前要提示）。

        - 有任一可用内核 → ok=True；
        - 用户**明确拒绝**过自动初始化（`browserSetupSeen=1` 或 `browserAutoInit=never`）
          且没有可用内核 → ok=False + 三段式文案（缺什么 / 一条命令 / 界面入口）；
        - 其余情况（还没看过向导）→ ok=True：启动时已进向导，任务失败仍由既有的
          `browser_launch_failed` 路径兜底，不在这里重复拦一次。
        """
        availability = self.browserKernelAvailability(report)
        if availability["available"]:
            return {"ok": True, "reason": "", "message": "", "mode": "ready"}
        skipped = str(getattr(self, "browserSetupSeen", "0")) == "1"
        never = (
            normalize_browser_auto_init(getattr(self, "browserAutoInit", "ask"))
            == "never"
        )
        if not (skipped or never):
            return {
                "ok": True,
                "reason": "onboarding_pending",
                "message": "",
                "mode": "pending",
            }
        reason = "skipped" if skipped else "auto_init_never"
        detail = "已跳过浏览器初始化" if skipped else "browserAutoInit=never"
        return {
            "ok": False,
            "reason": reason,
            "mode": "blocked",
            "message": browser_failure_hint(self.browserInstallEngine(), detail),
        }

    def notifyBrowserTaskBlocked(self, gate: dict | None = None) -> bool:
        """任务被浏览器前置检查拦下：红字提示 + 状态行 + 提示钩子（都已可注入）。"""
        gate = dict(self.browserTaskGate() if gate is None else gate)
        if gate.get("ok"):
            return False
        message = str(
            gate.get("message")
            or "未找到可用内核 · 请先在「设置 → 浏览器」初始化"
        )
        self.runValidationLabel.setText("无法运行 · " + message)
        apply_ui_properties(self.runValidationLabel, status="danger")
        self.runValidationLabel.setVisible(True)
        self.browserStatusLabel.setText(message)
        logger.warning("任务被浏览器前置检查拦下：{}", message)
        self._promptBrowser("task_blocked", gate)
        return True

    # ---- 七个按钮（§6.2）---------------------------------------------------

    def browserInstallEngine(self) -> str:
        """当前要操作/安装的引擎：显式 Chrome 才算 chromium，其余按默认 Firefox。"""
        engine = normalize_browser_engine(
            getattr(self, "browserEngine", BROWSER_ENGINE_AUTO)
        )
        return (
            BROWSER_ENGINE_CHROMIUM
            if engine == BROWSER_ENGINE_CHROMIUM
            else BROWSER_ENGINE_FIREFOX
        )

    def browserSelectedPath(self, engine: str | None = None) -> str:
        engine = str(engine or self.browserInstallEngine())
        candidate = self.browserSelectedCandidate(self.browserStatusReport(), engine)
        return str(getattr(candidate, "path", "") or "")

    def onBrowserRedetect(self) -> list[dict]:
        """「重新检测」：清两层缓存后重填表（注册表 / Cask / snap / flatpak 全重扫）。"""
        self.invalidateBrowserCache()
        rows = self.refreshBrowserSettings()
        self.browserStatusLabel.setText(f"已重新检测 · {self.browserStatusSummary(rows)}")
        return rows

    def onBrowserShowPathToggled(self, *_args) -> list[dict]:
        """「显示完整路径」：只改渲染粒度，不重新探测。"""
        return self.refreshBrowserSettings()

    def onBrowserInstall(self) -> bool:
        """「下载或更新」：按当前内核 + 钉版起一次后台安装。"""
        return self.startBrowserInstall(self.browserInstallEngine())

    def onBrowserChoosePath(self) -> str:
        """「指定路径…」：弹一次文件选择，写进 browserChromePath/browserFirefoxPath。"""
        from PySide6.QtWidgets import QFileDialog

        selected, _filter = QFileDialog.getOpenFileName(
            self, "选择浏览器可执行文件"
        )
        if not selected:
            return ""
        written = self.setBrowserCustomPath(selected)
        return str(next(iter(written.values()), ""))

    def setBrowserCustomPath(self, path: str, *, engine: str | None = None) -> dict[str, str]:
        """写入自定义路径（不弹对话框：测试与「拖进来」的入口都走这里）。"""
        target = str(engine or self.browserInstallEngine())
        value = normalize_browser_path(path)
        if target == BROWSER_ENGINE_CHROMIUM:
            self.browserChromePath = value
            key = BROWSER_CHROME_PATH_INI_KEY
        else:
            self.browserFirefoxPath = value
            key = BROWSER_FIREFOX_PATH_INI_KEY
        self.browserSource = "custom"
        self.saveIni(cPath)
        self.invalidateBrowserCache()
        self.refreshBrowserSettings()
        self.refreshBrowserHint()
        self.browserStatusLabel.setText(
            f"已指定自定义路径：{value or '（已清空）'}"
        )
        return {key: value, BROWSER_SOURCE_INI_KEY: self.browserSource}

    def onBrowserOpenDir(self) -> bool:
        """「打开所在目录」：优先当前内核所在目录，没有就用 browsers/。"""
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        target = self.browserSelectedPath() or str(Path(RUNNING_PATH) / "browsers")
        directory = os.path.dirname(target) or target
        opened = bool(QDesktopServices.openUrl(QUrl.fromLocalFile(directory)))
        self.browserStatusLabel.setText(
            f"{'已打开' if opened else '无法打开'}目录：{directory}"
        )
        return opened

    def onBrowserProbe(self) -> dict:
        """「运行探针」：对当前内核跑闸门⑧（注入点优先，测试不 fork 浏览器）。"""
        engine = self.browserInstallEngine()
        path = self.browserSelectedPath(engine)
        if not path:
            self.browserStatusLabel.setText(
                browser_failure_hint(engine, "没有可用内核")
            )
            return {"engine": engine, "ok": False, "detail": "没有可用内核"}
        prober = BROWSER_GUI_HOOKS.get("probe") or default_browser_probe
        try:
            result = prober(engine, path)
        except Exception as exc:  # noqa: BLE001 - 探针异常等价于「起不来」
            logger.warning("浏览器探针异常：{}", exc)
            result = {"ok": False, "detail": str(exc)}
        if isinstance(result, dict):
            ok = bool(result.get("ok"))
            detail = str(result.get("detail") or "")
        else:
            ok = bool(getattr(result, "ok", False))
            detail = str(getattr(result, "detail", "") or "")
        if ok:
            self.browserStatusLabel.setText(
                f"探针通过（{engine} {detail or '无附加信息'}）"
            )
        else:
            self.browserStatusLabel.setText(
                "探针失败 · "
                + browser_failure_hint(engine, detail or "真启动没通过")
            )
        return {"engine": engine, "ok": ok, "detail": detail}

    def onBrowserSetCurrent(self) -> dict[str, str]:
        """「设为当前」：把选中版本写进 browserPinnedVersion（§3.6）。"""
        engine = self.browserInstallEngine()
        candidate = self.browserSelectedCandidate(self.browserStatusReport(), engine)
        version = self.browserCandidateVersion(engine, candidate)
        if not version:
            self.browserStatusLabel.setText(
                "没有可设为当前的版本：先安装，或检测到一个带版本号的内核"
            )
            return {}
        self.browserPinnedVersion = version
        self.syncBrowserAdvancedFields()
        self.saveIni(cPath)
        self.browserStatusLabel.setText(f"已设为当前：{engine} {version}")
        return {BROWSER_PINNED_VERSION_INI_KEY: version}

    def onBrowserCleanup(self) -> tuple:
        """「清理旧版本」：只删 >24h 的临时产物，已登记安装绝不动（§5.5）。"""
        runner = BROWSER_GUI_HOOKS.get("cleanup") or default_browser_cleanup
        try:
            removed = tuple(runner() or ())
        except Exception as exc:  # noqa: BLE001 - 清理失败不该弹异常框
            logger.warning("清理旧版本失败：{}", exc)
            self.browserStatusLabel.setText(f"清理旧版本失败：{exc}")
            return ()
        # 先刷新表（会把状态行改回摘要），再落清理结果文案。
        self.invalidateBrowserCache()
        self.refreshBrowserSettings()
        self.browserStatusLabel.setText(
            f"已清理 {len(removed)} 个临时产物（已登记的安装不动）"
        )
        return removed

    def onBrowserMirrorChanged(self) -> str:
        value = normalize_browser_mirror(self.browserMirrorLineEdit.text())
        self.browserMirror = value
        # 非法值回显为空 = 官方源：不把用户写错的地址悄悄留着。
        self.browserMirrorLineEdit.setText(value)
        self.saveIni(cPath)
        return value

    def onBrowserPinnedVersionChanged(self) -> str:
        self.browserPinnedVersion = normalize_browser_pinned_version(
            self.browserPinnedVersionLineEdit.text()
        )
        self.browserPinnedVersionLineEdit.setText(self.browserPinnedVersion)
        self.saveIni(cPath)
        return self.browserPinnedVersion

    def onBrowserDownloadProxyChanged(self, *_args) -> str:
        self.browserDownloadProxy = normalize_browser_download_proxy(
            self.browserDownloadProxyComboBox.currentData()
        )
        self.saveIni(cPath)
        return self.browserDownloadProxy

    def onBrowserAutoInitChanged(self, *_args) -> str:
        self.browserAutoInit = normalize_browser_auto_init(
            self.browserAutoInitComboBox.currentData()
        )
        self.saveIni(cPath)
        return self.browserAutoInit

    def onBrowserOpenManifest(self) -> bool:
        from PySide6.QtCore import QUrl
        from PySide6.QtGui import QDesktopServices

        snapshot = self.browserManifestSnapshot()
        path = str(snapshot.get("path") or "")
        if not path:
            self.browserStatusLabel.setText(
                "还没有 manifest：首次安装托管浏览器后生成"
            )
            return False
        opened = bool(QDesktopServices.openUrl(QUrl.fromLocalFile(path)))
        self.browserStatusLabel.setText(
            f"{'已打开' if opened else '无法打开'} manifest：{path}"
        )
        return opened

    def browserDiagnosticsText(self) -> str:
        """「复制诊断信息」（§6.2 只读区）：平台 / manifest / 候选全表。"""
        panel = _browser_panel()
        snapshot = self.browserManifestSnapshot()
        rows = getattr(self, "_browser_rows_cache", None)
        if rows is None:
            rows = self.browserStatusRows()
        selected: list[tuple[str, str]] = []
        for engine in (BROWSER_ENGINE_CHROMIUM, BROWSER_ENGINE_FIREFOX):
            candidate = self.browserSelectedCandidate(self.browserStatusReport(), engine)
            if candidate is not None:
                selected.append(
                    (engine, panel.format_version(self.browserCandidateVersion(engine, candidate)))
                )
        host_arch = ""
        try:
            from libs.browser_provision import types as provision_types

            host = provision_types.host_info()
            host_arch = f"{host.platform_name}/{host.arch}"
        except Exception as exc:  # noqa: BLE001 - 诊断信息不该因为取宿主信息失败而空
            logger.debug("取宿主信息失败：{}", exc)
        return panel.diagnostics_text(
            rows,
            platform_name=sys.platform,
            host_arch=host_arch,
            manifest_path=str(snapshot.get("path") or ""),
            manifest_state={
                "ok": "已生成",
                "missing": "未生成（首次安装后出现）",
            }.get(str(snapshot.get("state") or ""), str(snapshot.get("state") or "")),
            selected=selected,
        )

    def onBrowserCopyDiagnostics(self) -> str:
        text = self.browserDiagnosticsText()
        clipboard = QApplication.clipboard()
        if clipboard is not None:
            clipboard.setText(text)
        self.browserStatusLabel.setText(
            f"诊断信息已复制（{len(text.splitlines())} 行）"
        )
        return text

    # ---- 安装：工作线程 + 事件队列（§6.1 第 3 步）---------------------------

    def startBrowserInstall(
        self,
        engine: str | None = None,
        version: str | None = None,
        *,
        offline_dir: str | None = None,
        mirror: str | None = None,
        skip_probe: bool = False,
    ) -> bool:
        """起一次后台安装；已有安装在进行时返回 False（.install.lock 也拦得住）。

        GUI 主线程只做「起线程 + 刷控件」：下载/解压/校验全在 T4 的状态机里，
        事件经队列回到主线程（见 `drainBrowserInstallEvents`）。
        """
        if getattr(self, "_browser_install_running", False):
            self.browserStatusLabel.setText(
                "已有安装在进行（.install.lock 未释放），稍后再试"
            )
            return False
        target = str(engine or self.browserInstallEngine())
        if target not in (BROWSER_ENGINE_CHROMIUM, BROWSER_ENGINE_FIREFOX):
            raise ValueError(
                f"未知引擎：{engine!r}"
                f"（可选 {BROWSER_ENGINE_CHROMIUM}/{BROWSER_ENGINE_FIREFOX}）"
            )
        spec = {
            "engine": target,
            "version": normalize_browser_pinned_version(
                version if version is not None else getattr(self, "browserPinnedVersion", "")
            ),
            "mirror": normalize_browser_mirror(
                mirror if mirror is not None else getattr(self, "browserMirror", "")
            ),
            # t21：下载代理（task/system/none）必须传给 InstallOptions，否则设置里
            # 选了 system/none 也不会影响真实下载的网络路径（§5.4）。
            "download_proxy": normalize_browser_download_proxy(
                getattr(self, "browserDownloadProxy", "task")
            ),
            "offline_dir": str(offline_dir or ""),
            "skip_probe": bool(skip_probe),
        }
        with self._browser_install_lock:
            self._browser_install_events = []
        self._browser_install_terminal_pending = False
        self._browser_install_result = None
        self._browser_install_rate_value = 0.0
        self._browser_install_sample = None
        self._browser_install_running = True
        self._browser_install_engine = target
        self.setBrowserWizardState(BROWSER_WIZARD_INSTALL)
        self.browserWizardProgressLabel.setText(f"准备安装 {target}…")
        worker = Worker(self)
        self._browser_install_worker = worker
        worker.workerFunction = lambda _worker: self.runBrowserInstallJob(spec)
        self.startBrowserInstallPoller()
        worker.start()
        logger.info("浏览器安装已开始：{}（后台线程）", target)
        return True

    def startBrowserInstallPoller(self) -> None:
        """起 120ms 轮询把工作线程的事件搬回 GUI；没有事件时自动停。"""
        timer = getattr(self, "_browser_install_timer", None)
        if timer is None:
            from PySide6.QtCore import QTimer

            timer = QTimer(self)
            timer.setInterval(120)
            timer.timeout.connect(self.drainBrowserInstallEvents)
            self._browser_install_timer = timer
        if not timer.isActive():
            timer.start()

    def stopBrowserInstallPoller(self) -> None:
        timer = getattr(self, "_browser_install_timer", None)
        if timer is not None and timer.isActive():
            timer.stop()

    def queueBrowserInstallEvent(self, event) -> None:
        """线程安全入队（工作线程调用）：只追加，绝不直接碰控件。"""
        queue = getattr(self, "_browser_install_events", None)
        lock = getattr(self, "_browser_install_lock", None)
        if queue is None or lock is None:
            return
        state = str(getattr(event, "state", "") or "")
        if state in BROWSER_INSTALL_TERMINAL_STATES:
            self._browser_install_terminal_pending = True
        with lock:
            queue.append(event)

    def runBrowserInstallJob(self, spec: dict) -> dict:
        """工作线程主体：跑 T4 的 install()（注入点优先），结果写回实例。"""
        runner = BROWSER_GUI_HOOKS.get("install") or default_browser_install
        engine = str(spec.get("engine") or "")
        try:
            result = runner(spec, self.queueBrowserInstallEvent)
        except Exception as exc:  # noqa: BLE001 - 安装失败只发事件，不把线程炸掉
            reason = str(getattr(exc, "reason", "") or "install_failed")
            detail = str(getattr(exc, "detail", "") or exc)
            self.queueBrowserInstallEvent(
                BrowserInstallEventView(
                    state="failed",
                    message=detail,
                    reason=reason,
                )
            )
            summary = {
                "engine": engine,
                "ok": False,
                "state": "failed",
                "version": "",
                "path": "",
                "reason": reason,
                "detail": detail,
            }
            self._browser_install_result = summary
            self._browser_install_running = False
            return summary

        summary = {
            "engine": str(getattr(result, "engine", engine) or engine),
            "ok": bool(getattr(result, "ok", True)),
            "state": str(getattr(result, "state", "ready") or "ready"),
            "version": str(getattr(result, "version", "") or ""),
            "path": str(getattr(result, "path", "") or ""),
            "reason": str(getattr(result, "reason", "") or ""),
            "detail": str(getattr(result, "detail", "") or ""),
        }
        if not getattr(self, "_browser_install_terminal_pending", False):
            self.queueBrowserInstallEvent(
                BrowserInstallEventView(
                    state="ready" if summary["ok"] else "failed",
                    message=summary["detail"],
                    reason="" if summary["ok"] else summary["reason"],
                )
            )
        self._browser_install_result = summary
        self._browser_install_running = False
        return summary

    def drainBrowserInstallEvents(self) -> int:
        """把排队的事件搬到控件上（QTimer 周期调用；测试也可直接调）。"""
        queue = getattr(self, "_browser_install_events", None)
        lock = getattr(self, "_browser_install_lock", None)
        if queue is None or lock is None:
            return 0
        with lock:
            batch = list(queue)
            queue.clear()
        for event in batch:
            self.applyBrowserInstallEvent(event)
        if not batch and not getattr(self, "_browser_install_running", False):
            self.stopBrowserInstallPoller()
        return len(batch)

    def applyBrowserInstallEvent(self, event) -> str:
        """单个安装事件 → 进度条 / 文案 / 状态行；返回显示文案（测试直接断言）。"""
        state = str(getattr(event, "state", "") or "")
        message = str(getattr(event, "message", "") or "")
        reason = str(getattr(event, "reason", "") or "")
        done = int(getattr(event, "bytes_done", 0) or 0)
        total = getattr(event, "bytes_total", None)

        text = BROWSER_INSTALL_STATE_LABELS.get(state, state or "进行中")
        if total:
            total_int = max(1, int(total))
            percent = max(0, min(100, int(done * 100 / total_int)))
            self.browserWizardProgressBar.setValue(percent)
            text = f"{text} {percent}%（{format_bytes(done)} / {format_bytes(total_int)}"
            rate = self._browserInstallRate(done)
            if rate > 0:
                text += f" · {format_bytes(int(rate))}/s"
                eta = self._browserInstallEta(done, total_int)
                if eta:
                    text += f" · 剩余 {eta}"
            text += "）"
        elif state == "ready":
            self.browserWizardProgressBar.setValue(100)
        elif state == "failed":
            self.browserWizardProgressBar.setValue(0)
        if message:
            text = f"{text}：{message}"
        if reason and state == "failed":
            text = f"{text}（{reason}）"
        self.browserWizardProgressLabel.setText(text)

        if state == "ready":
            self.invalidateBrowserCache()
            self.refreshBrowserSettings()
            # 装完不重启即可用（AC-9）：提示条也要跟着换成「托管 Firefox <ver>（就绪）」。
            self.refreshBrowserHint()
            self.setBrowserWizardState(BROWSER_WIZARD_READY)
            self.browserWizardProgressLabel.setText(text)
            self.browserStatusLabel.setText(
                "安装完成 · 已登记到 manifest，引擎表已刷新（无需重启）"
            )
        elif state == "failed":
            logger.warning("浏览器安装失败：{}", text)
            # §1.5 判断三：失败要给三段式（缺什么 / 命令 / 界面入口），不是一句「失败」。
            self.browserStatusLabel.setText(
                "安装失败 · "
                + browser_failure_hint(
                    getattr(self, "_browser_install_engine", "")
                    or self.browserInstallEngine(),
                    message or "",
                    # 机读原因单独传：四类下载失败要换首段并补 browserMirror /
                    # browserDownloadProxy=system 两条出路（t26 / F2）。
                    code=reason,
                )
            )
        else:
            self.browserStatusLabel.setText(text)
        return text

    def _browserInstallRate(self, done: int) -> float:
        """下载速度（字节/秒）：用相邻两次进度事件的时间差估算，够用即可。"""
        now = datetime.now()
        previous = getattr(self, "_browser_install_sample", None)
        self._browser_install_sample = (int(done), now)
        if not previous:
            return 0.0
        last_done, last_time = previous
        elapsed = (now - last_time).total_seconds()
        delta = int(done) - int(last_done)
        if elapsed <= 0 or delta <= 0:
            return float(getattr(self, "_browser_install_rate_value", 0.0) or 0.0)
        value = delta / elapsed
        self._browser_install_rate_value = value
        return value

    def _browserInstallEta(self, done: int, total: int) -> str:
        rate = float(getattr(self, "_browser_install_rate_value", 0.0) or 0.0)
        if rate <= 0 or total <= done:
            return ""
        seconds = int((total - done) / rate)
        if seconds <= 0:
            return ""
        if seconds < 60:
            return f"{seconds} 秒"
        minutes, rest = divmod(seconds, 60)
        return f"{minutes} 分 {rest} 秒"

    def captchaChange(self):
        self.captchaEnabled = 1 if self.captchaCheckBox.isChecked() else 0
        self.saveIni(cPath)

    def captchaReplyInputAbsorbChange(self):
        self.captchaReplyInputAbsorbEnabled = (
            self.captchaReplyInputAbsorbCheckBox.isChecked()
        )
        self.saveIni(cPath)

    def onCaptchaRateChanged(self, value):
        value1 = str(value) + "%"
        self.captchaRateLabel.setText(value1)
        self.captchaRate = float(int(value) / 100)
        self.saveIni(cPath)

    def simulateClickChange(self):
        self.simulateClickEnabled = self.simulateClickCheckBox.isChecked()
        self.saveIni(cPath)

    def recordAutomationChange(self):
        self.recordAutomationEnabled = self.recordAutomationCheckBox.isChecked()
        self.saveIni(cPath)

    def onValueChangedLabe_20(self, value):
        # 当滑动条的值改变时，更新标签的文本
        value1 = str(value) + "%"
        self.scanOneCountLabel.setText(value1)
        self.linkOne = int(value) / 100
        self.linkOne = float(self.linkOne)
        self.saveIni(cPath)

    def onValueChangedLabe_21(self, value):
        # 当滑动条的值改变时，更新标签的文本
        value1 = str(value) + "%"
        self.androidDeviceConutLabel.setText(value1)
        self.androidCount = int(value) / 100
        self.androidCount = float(self.androidCount)
        self.saveIni(cPath)

    def onSimulateClickRateChanged(self, value):
        value1 = str(value) + "%"
        self.simulateClickRateLabel.setText(value1)
        self.simulateClickRate = int(value) / 100
        self.simulateClickRate = float(self.simulateClickRate)
        self.autoReplyRate = self.simulateClickRate
        self.saveIni(cPath)

    def onCurlButtonClicked(self):
        old_worker = getattr(self, "work1", None)
        if isinstance(old_worker, Worker) and old_worker.isRunning():
            old_worker.stop_and_wait()
        self.work1 = Worker(self)
        self.work1.workerFunction = lambda _task: self.testUrl(PATH, _task)
        self.work1.start()

    def onTestButtonClicked(self):
        tPath = None
        result, realIP, exportType, operator = self.getProxyIP(self.proxyUrl, tPath)
        # 创建消息框
        msgBox = QMessageBox()
        msgBox.setWindowIcon(QIcon(self.icon))
        msgBox.setWindowTitle("第1代理测试正常")
        if result:
            msgBox.setText(f"代理{result},真实地址:{realIP},出口:{exportType}")
        else:
            msgBox.setWindowTitle("第1代理测试异常")
            msgBox.setText("代理异常，清检查IP白名单")
        msgBox.exec()

    def onButtonClicked_22(self):
        tPath = None
        result, realIP, exportType, operator = self.getProxyIP(self.proxyUrl2, tPath)
        # 创建消息框
        msgBox = QMessageBox()
        msgBox.setWindowIcon(QIcon(self.icon))
        msgBox.setWindowTitle("第2代理测试正常")
        if result:
            msgBox.setText(f"代理{result},真实地址:{realIP},出口:{exportType}")
        else:
            msgBox.setWindowTitle("第2代理测试异常")
            msgBox.setText("代理异常，清检查IP白名单")
        msgBox.exec()

    def nextTaskSerial(self):
        """取窗口内任务序号（1 起）：任务表行号与线程登记共用，重跑不复用旧序号。

        它只决定「第几个任务」，不再决定产物目录名——目录名归 libs/run_paths.py。
        """
        self._task_serial = int(getattr(self, "_task_serial", 0) or 0) + 1
        return self._task_serial

    # 创建线程按钮
    def onAddTaskButtonClicked(self):
        # 高级态三条校验（必填/互斥/停留为 0）命中时不进入任务线程
        if not self.validateAdvancedParams():
            return
        # §6.1：用户「先跳过」过初始化且当前没有可用内核时，任务前提示一次再放行。
        gate = self.browserTaskGate()
        if not gate["ok"]:
            self.notifyBrowserTaskBlocked(gate)
            return
        task_serial = self.nextTaskSerial()
        self.work = Worker(self)
        # 序号按任务绑定，线程启动后再点一次不会串到下一个任务的行号/目录序号。
        self.work.workerFunction = lambda _task, seq=task_serial: self.changeAndStart(
            _task, seq
        )
        ts[task_serial] = self.work
        self.work.finished.connect(lambda key=task_serial: ts.pop(key, None))
        self.work.start()

    def changeAndStart(self, task, task_serial=None):
        tag = self.tag
        # 产物目录的唯一真相在 libs/run_paths.py（计划书 §3.1 / D1 / D3）：
        # <运行期目录>/runs/gui-<YYYYMMDD>-<HHMMSS>-<模式>-<序号>/。
        # 同名冲突只按序号 +1 新建，绝不「先删后建」：老写法用全局计数拼接裸数字
        # 目录再删除同名路径，多窗口/多实例会互删别人的产物（计划书 §1.2 / D3）。
        started_at = datetime.now()
        task_serial = self.nextTaskSerial() if task_serial is None else int(task_serial)
        try:
            task_dir = run_paths.new_gui_task_dir(
                getattr(self, "scanMode", ""), started_at, task_serial
            )
        except OSError as exc:
            # 候选名全被占用时宁可这一轮不跑，也不删已有目录（计划书 D3）。
            logger.info("任务产物目录创建失败，本轮任务未启动: {}", exc)
            return
        tPath = str(task_dir)
        logger.info("任务产物目录：{}", tPath)
        setPath = RUNNING_PATH / SETTING_FILE_NAME
        if hasattr(self, "netTypeCheckBox"):
            self.wifi = self.netTypeCheckBox.isChecked()
        if hasattr(self, "noProxyCheckBox"):
            self.noProxy = self.noProxyCheckBox.isChecked()
        if self.simpleMode and hasattr(self, "simpleNoProxyCheckBox"):
            self.noProxy = self.simpleNoProxyCheckBox.isChecked()
        if hasattr(self, "gameModeCheckBox"):
            self.gameMode = self.gameModeCheckBox.isChecked()
        if hasattr(self, "proxySelectCheckBox"):
            self.proxySelect = self.proxySelectCheckBox.isChecked()
        if hasattr(self, "enNetTypeCheckBox"):
            self.enNetType = self.enNetTypeCheckBox.isChecked()
        if self.simpleMode:
            self.applySimpleModeToAdvancedFields(save=False)
        if hasattr(self, "noEditWechatVerCheckBox"):
            self.noEditWechatVer = self.noEditWechatVerCheckBox.isChecked()
        self.saveIni(setPath)
        tag = self.tag
        wifi = self.wifi
        noProxy = self.noProxy
        useNumber = None
        gameMode = self.gameMode
        proxySelect = self.proxySelect
        enNetType = self.enNetType
        noEditWechatVer = self.noEditWechatVer
        x = 0
        y = 0
        if self.autoQueery and not gameMode:
            x = 0
            y = 0
            # 惰性取用窗口槽位：第一次创建任务时才探测屏幕，模块 import 期不再触碰显示器
            scrList = get_screen_slots()
            for i in range(len(scrList)):
                if not scrList[i]:  # 如果元素为 False
                    scrList[i] = True  # 将其设置为 True
                    useNumber = i
                    x, y = get_partition_coordinates(i)
                    break  # 找到第一个 False 后就退出循环
        logger.info(f"---------线程{task_serial}：窗口启动位置---------")
        logger.info("{} {} {}", x, "与", y)
        allTask = self.createGet(
            x,
            y,
            PATH,
            setPath,
            tag,
            task_serial,
            task,
            tPath,
            wifi,
            noProxy,
            gameMode,
            proxySelect,
            enNetType,
            noEditWechatVer,
            self.openWrt,
            self.openWrtText,
            self.openWrtID,
            self.openWrtIP,
        )
        logger.info(f"---所有任务结果-----{allTask}-------")
        # 计划书 §八：完成时把产物目录打出来（报告/networkLog/截图都在里面），
        # 只写日志与既有「结果」页，不新增任何 GUI 控件。
        logger.info("任务完成，产物目录：{}", tPath)
        self.syncTaskRecordFromLegacyRow(task_serial, result=f"产物目录：{tPath}")
        if self.autoQueery and useNumber is not None:
            # 复用同一份缓存槽位表把占位释放，避免刷新出副本
            get_screen_slots()[useNumber] = False

    def onUrlTextChanged(self):
        text = normalize_target_url(self.urlLineEdit.displayText(), for_input=True)
        self.url = text
        if text != self.urlLineEdit.displayText():
            self.urlLineEdit.setText(text)
            return
        self.saveIni(cPath)

    def onProxyUrlTextChanged(self):
        text = self.proxyUrlLineEdit.displayText()
        self.proxyUrl = text
        self.saveIni(cPath)

    def onProxyUrl2TextChanged(self):
        text = self.proxyUrl2LineEdit.displayText()
        self.proxyUrl2 = text
        self.saveIni(cPath)

    def onScanLowTextChanged(self):
        text = self.scanLowLineEdit.displayText()
        if text.isdigit():
            text = int(text)
        self.lowCount = text
        self.saveIni(cPath)

    def onScanHighTextChanged(self):
        text = self.scanHighLineEdit.displayText()
        if text.isdigit():
            text = int(text)
        self.highCount = text
        self.saveIni(cPath)

    def onLowRemainTextChanged(self):
        text = self.lowRemainLineEdit.displayText()
        if text.isdigit():
            text = int(text)
        self.lowRemain = text
        self.saveIni(cPath)

    def onHighRemainTextChanged(self):
        text = self.highRemainLineEdit.displayText()
        if text.isdigit():
            text = int(text)
        self.highRemain = text
        self.saveIni(cPath)

    def onLowTaskTimeTextChanged(self):
        text = self.lowTaskTimeLineEdit.displayText()
        if text.isdigit():
            text = int(text)
        self.lowTaskTime = text
        self.saveIni(cPath)

    def onHighTaskTimeTextChanged(self):
        text = self.highTaskTimeLineEdit.displayText()
        if text.isdigit():
            text = int(text)
        self.highTaskTime = text
        self.saveIni(cPath)

    def onTaskCountTextChanged(self):
        text = self.taskCountLineEdit.displayText()
        if text.isdigit():
            text = int(text)
        self.taskCount = text
        self.saveIni(cPath)

    def onTagTextChanged(self):
        text = self.tagLineEdit.displayText()
        self.tag = text
        self.saveIni(cPath)

    def onOpenWrtTextChanged(self):
        text = self.openWrtTextLineEdit.displayText().strip()
        self.openWrtText = text
        self.saveIni(cPath)

    def onOpenWrtIDTextChanged(self):
        text = self.openWrtIDLineEdit.displayText().strip()
        self.openWrtID = text
        self.saveIni(cPath)

    def onOpenWrtIPTextChanged(self):
        text = self.openWrtIPLineEdit.displayText().strip()
        self.openWrtIP = text
        self.saveIni(cPath)

    def showContextMenu(self, pos):
        contextMenu = QMenu(self.tableWidget)

        pauseAction = QAction("暂停任务", self.tableWidget)
        pauseAction.triggered.connect(self.pauseTask)
        contextMenu.addAction(pauseAction)

        resumeAction = QAction("继续执行", self.tableWidget)
        resumeAction.triggered.connect(self.resumeTask)
        contextMenu.addAction(resumeAction)

        deleteAction = QAction("删除任务", self.tableWidget)
        deleteAction.triggered.connect(self.deleteTask)
        contextMenu.addAction(deleteAction)

        contextMenu.exec_(self.tableWidget.mapToGlobal(pos))

    def pauseTask(self):
        processID = self.getFirstColumnText()
        taskStatus = 1
        rows = self.tableWidget.currentRow()
        self.updateStatus(rows, taskStatus)
        if processID in ts:
            task = ts[processID]
            task.pause()

    def resumeTask(self):
        processID = self.getFirstColumnText()
        taskStatus = 0
        rows = self.tableWidget.currentRow()
        self.updateStatus(rows, taskStatus)
        if processID in ts:
            task = ts[processID]
            task.resume()

    def deleteTask(self):
        rows = self.tableWidget.currentRow()
        processID = self.getFirstColumnText()
        taskStatus = 2
        if processID in ts:
            task = ts[processID]
            logger.info(f"{task}")
            task.cancel()
        self.updateStatus(rows, taskStatus)
        self.tableWidget.hideRow(rows)

    # Add code to delete the selected task here
    def getFirstColumnText(self):
        current_row = self.tableWidget.currentRow()
        if current_row != -1:  # 确保有选中的行
            item = self.tableWidget.item(current_row, 0)  # 第一列索引为0
            if item is not None:
                text = item.text()
                return int(text)
            else:
                return None

    def apply_accessibility(self) -> None:
        """T9 S10/S13：显式可访问名与关键路径 Tab 顺序。

        Qt 默认按控件创建顺序生成 Tab 链，读屏与键盘用户会在低频控件间跳转；
        这里只对关键路径做显式接线，缺失控件（简易页/测试替身）静默跳过。
        """
        named = (
            ("uiNavList", "主导航"),
            ("urlLineEdit", "目标地址"),
            ("proxyUrlLineEdit", "普通代理"),
            ("proxyUrl2LineEdit", "流量代理"),
            ("tagLineEdit", "窗口标识"),
            ("scanModeComboBox", "访问模式"),
        )
        for attr, label in named:
            widget = getattr(self, attr, None)
            if widget is not None and hasattr(widget, "setAccessibleName"):
                widget.setAccessibleName(label)
        order = (
            "urlLineEdit",
            "scanModeComboBox",
            "scanLowLineEdit",
            "scanHighLineEdit",
            "lowRemainLineEdit",
            "highRemainLineEdit",
            "addTaskButton",
        )
        widgets = [getattr(self, name, None) for name in order]
        for first, second in zip(widgets, widgets[1:]):
            if first is None or second is None:
                continue
            try:
                QWidget.setTabOrder(first, second)
            except (TypeError, RuntimeError):
                logger.warning("设置 Tab 顺序失败，跳过: {}", order)

    def setupUi(self, Widget, select=1):
        """从 Qt Designer 生成的 ui/GUI.py 创建控件，再在后端绑定动态逻辑。

        select 沿用启动参数（1 主品牌 / 2 备用品牌），只影响外壳品牌文案与初始页，
        不参与任务执行逻辑。
        """
        self.select = select
        self._generated_ui = GeneratedUiWidget()
        self._generated_ui.setupUi(Widget)
        for name, value in vars(self._generated_ui).items():
            if not name.startswith("_"):
                setattr(self, name, value)
        self.configureGeneratedUi()

    def configureGeneratedUi(self):
        """配置由 ui/GUI.ui 生成的控件；不要把业务逻辑写进 ui/GUI.py。"""
        self.configureShellRoles()
        self.configureShellNavigation()
        self.configureSimpleModeUi()
        # 勾选态由 ini 读回的 browserEngine 决定：chromium → 勾选；auto/缺键 → 不勾选
        # （ini 显式 firefox 同样不勾选，靠顶部提示条标注「配置文件已指定 Firefox」）。
        chrome_checked = (
            normalize_browser_engine(
                getattr(self, "browserEngine", BROWSER_ENGINE_AUTO)
            )
            == BROWSER_ENGINE_CHROMIUM
        )
        checkbox_configs = [
            (self.autoWindowCheckBox, True, self.autoWindowChange),
            (self.netTypeCheckBox, self.wifi, self.netTypeChange),
            (self.noProxyCheckBox, self.noProxy, self.noProxyChange),
            (self.randomCheckBox, False, self.randomChange),
            (self.chromeCheckBox, chrome_checked, self.chromeChange),
            (self.noEditWechatVerCheckBox, True, self.noEditWechatVerChange),
            (self.enNetTypeCheckBox, True, self.enNetTypeChange),
            (self.gameModeCheckBox, self.gameMode, self.gameModeChange),
            (self.proxySelectCheckBox, self.proxySelect, self.onProxySelectChanged),
            (self.openWrtCheckBox, self.openWrt, self.openWrtChange),
            (self.captchaCheckBox, bool(self.captchaEnabled), self.captchaChange),
            (
                self.captchaReplyInputAbsorbCheckBox,
                self.captchaReplyInputAbsorbEnabled,
                self.captchaReplyInputAbsorbChange,
            ),
            (
                self.simulateClickCheckBox,
                self.simulateClickEnabled,
                self.simulateClickChange,
            ),
            (
                self.recordAutomationCheckBox,
                self.recordAutomationEnabled,
                self.recordAutomationChange,
            ),
            (self.allowTestModeCheckBox, self.allowTestMode, self.allowTestModeChange),
        ]
        for checkbox, checked, slot in checkbox_configs:
            checkbox.setChecked(checked)
            checkbox.clicked.connect(slot)
        # setChecked 不触发 clicked，所以这里把勾选态同步回属性，并按 ini 值刷新提示条。
        self.chrome = bool(self.chromeCheckBox.isChecked())
        self.refreshBrowserHint()
        # 设置页「浏览器」区块 + 三步向导（§6.1 / §6.2）：只接线与填表，不启动安装。
        self.configureBrowserSettingsUi()

        # 自适应布局：Qt Designer 负责控件结构，这里只补充运行时拉伸策略。
        if hasattr(self, "rootLayout"):
            for widget, stretch in (
                (getattr(self, "tableWidget", None), 1),
                (getattr(self, "autoReplyGroupBox", None), 0),
                (getattr(self, "openWrtGroupBox", None), 0),
            ):
                if widget is not None:
                    index = self.rootLayout.indexOf(widget)
                    if index >= 0:
                        self.rootLayout.setStretch(index, stretch)
        if hasattr(self, "runPageLayout"):
            # 运行台：参数滚动区与任务表/空状态各占一份纵向拉伸，动作条始终贴底可见。
            self.runPageLayout.setStretch(0, 3)
            self.runPageLayout.setStretch(3, 3)
            self.runPageLayout.setStretch(4, 0)
        # 简易页右列（比例分配）默认收起，只给左列拉伸；展开时由 onSimpleMoreToggled 补回。
        for layout, stretch_map in (
            (getattr(self, "advancedGroupsLayout", None), (0, 1)),
            (getattr(self, "simpleQuickGridLayout", None), (0,)),
        ):
            if layout is None:
                continue
            for column in stretch_map:
                layout.setColumnStretch(column, 1)
        for layout, stretch_map in (
            (getattr(self, "accessLayout", None), {1: 1}),
            (getattr(self, "runtimeLayout", None), {10: 1}),
            (getattr(self, "autoReplyLayout", None), {3: 1, 5: 1}),
        ):
            if layout is not None:
                for column, stretch in stretch_map.items():
                    layout.setColumnStretch(column, stretch)

        int_validator = QIntValidator()
        line_edit_configs = [
            (self.urlLineEdit, self.url, self.onUrlTextChanged, None),
            (self.proxyUrlLineEdit, self.proxyUrl, self.onProxyUrlTextChanged, None),
            (self.proxyUrl2LineEdit, self.proxyUrl2, self.onProxyUrl2TextChanged, None),
            (
                self.scanLowLineEdit,
                str(self.lowCount),
                self.onScanLowTextChanged,
                int_validator,
            ),
            (
                self.scanHighLineEdit,
                str(self.highCount),
                self.onScanHighTextChanged,
                int_validator,
            ),
            (
                self.lowRemainLineEdit,
                str(self.lowRemain),
                self.onLowRemainTextChanged,
                int_validator,
            ),
            (
                self.highRemainLineEdit,
                str(self.highRemain),
                self.onHighRemainTextChanged,
                int_validator,
            ),
            (
                self.lowTaskTimeLineEdit,
                str(self.lowTaskTime),
                self.onLowTaskTimeTextChanged,
                int_validator,
            ),
            (
                self.highTaskTimeLineEdit,
                str(self.highTaskTime),
                self.onHighTaskTimeTextChanged,
                int_validator,
            ),
            (
                self.taskCountLineEdit,
                str(self.taskCount),
                self.onTaskCountTextChanged,
                int_validator,
            ),
            (self.tagLineEdit, "", self.onTagTextChanged, None),
            (self.openWrtIPLineEdit, self.openWrtIP, self.onOpenWrtIPTextChanged, None),
            (
                self.openWrtTextLineEdit,
                self.openWrtText,
                self.onOpenWrtTextChanged,
                None,
            ),
            (self.openWrtIDLineEdit, self.openWrtID, self.onOpenWrtIDTextChanged, None),
        ]
        for line_edit, text, slot, validator in line_edit_configs:
            line_edit.setText(text)
            if validator:
                line_edit.setValidator(validator)
            line_edit.textChanged.connect(slot)

        self.scanOneQSlider.setValue(int(round(float(self.linkOne) * 100)))
        self.scanOneQSlider.valueChanged.connect(self.onValueChangedLabe_20)
        self.androidNumQSlider.setValue(int(round(float(self.androidCount) * 100)))
        self.androidNumQSlider.valueChanged.connect(self.onValueChangedLabe_21)
        self.captchaRateQSlider.setValue(int(round(float(self.captchaRate) * 100)))
        self.captchaRateLabel.setText(f"{int(round(float(self.captchaRate) * 100))}%")
        self.captchaRateQSlider.valueChanged.connect(self.onCaptchaRateChanged)
        self.simulateClickRateTitleLabel.setText("点击比例")
        self.simulateClickRateQSlider.setValue(
            int(round(float(self.simulateClickRate) * 100))
        )
        self.simulateClickRateLabel.setText(
            f"{int(round(float(self.simulateClickRate) * 100))}%"
        )
        self.simulateClickRateQSlider.valueChanged.connect(
            self.onSimulateClickRateChanged
        )

        self.scanModeComboBox.clear()
        self.scanModeComboBox.addItem("微信模式", "wechat")
        self.scanModeComboBox.addItem("浏览器模式", "browser")
        self.scanModeComboBox.addItem("QQ模式", "qq")
        self.scanModeComboBox.addItem("Soul模式", "soul")
        scan_mode_index = self.scanModeComboBox.findData(self.scanMode)
        self.scanModeComboBox.setCurrentIndex(
            scan_mode_index if scan_mode_index >= 0 else 0
        )
        self.scanModeComboBox.currentIndexChanged.connect(self.onScanModeChanged)

        self.tableWidget.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.tableWidget.customContextMenuRequested.connect(self.showContextMenu)
        self.tableWidget.verticalHeader().setVisible(False)
        self.tableWidget.setMinimumHeight(280)
        self.tableWidget.setColumnCount(14)
        headers_config = [
            "序号",
            "窗口标识：目标链接",
            "扫码次数",
            "停留时间",
            "任务间隔",
            "当前任务",
            "总任务数",
            "成功访问",
            "失败访问",
            "安卓数量",
            "扫码一次",
            "代理选择",
            "代理状态",
            "任务结果",
        ]
        for idx, header in enumerate(headers_config):
            item = QTableWidgetItem()
            item.setFlags(Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled)
            self.tableWidget.setHorizontalHeaderItem(idx, item)
            item.setText(header)
        horizontal_header = self.tableWidget.horizontalHeader()
        horizontal_header.setStretchLastSection(True)
        horizontal_header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        horizontal_header.setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        horizontal_header.setSectionResizeMode(13, QHeaderView.ResizeMode.Stretch)
        self.tableWidget.setWordWrap(False)
        self.tableWidget.resizeColumnsToContents()

        self.scanOneCountLabel.setText(f"{self.scanOneQSlider.value()}%")
        self.androidDeviceConutLabel.setText(f"{self.androidNumQSlider.value()}%")
        self.simulateClickRateLabel.setText(f"{self.simulateClickRateQSlider.value()}%")
        self.configureTaskDrawer()
        self._refreshModeHint()

    def configureSimpleModeUi(self):
        self.configureSimpleModeVisualStyle()
        self.uiModeComboBox.clear()
        self.uiModeComboBox.addItem("高级模式", "advanced")
        self.uiModeComboBox.addItem("简易模式", "simple")
        self.uiModeComboBox.setCurrentIndex(1 if self.simpleMode else 0)
        self.uiModeComboBox.currentIndexChanged.connect(self.onUiModeChanged)
        self.configStackedWidget.setCurrentIndex(1 if self.simpleMode else 0)

        self.simpleUrlLineEdit.setText(self.url)
        self.simpleProxyUrlLineEdit.setText(self.proxyUrl)
        self.simpleProxyUrl2LineEdit.setText(self.proxyUrl2)
        self.simpleScanMultiMaxLineEdit.setText(str(self.simpleScanMultiMax))
        self.simpleDwellLongMaxLineEdit.setText(str(self.simpleDwellLongMax))
        self.simpleMinIntervalMinLineEdit.setText(str(self.simpleMinIntervalMin))
        self.simpleMinIntervalMaxLineEdit.setText(str(self.simpleMinIntervalMax))
        self.simpleMaxIntervalMinLineEdit.setText(str(self.simpleMaxIntervalMin))
        self.simpleMaxIntervalMaxLineEdit.setText(str(self.simpleMaxIntervalMax))
        self.simpleTagLineEdit.setText(str(self.tag or ""))
        self.simpleTaskCountLineEdit.setText(str(self.taskCount))
        self.simpleGameModeCheckBox.setChecked(bool(self.gameMode))
        self.simpleNoProxyCheckBox.setChecked(bool(self.noProxy))
        self.simpleScanRatioSlider.setValue(int(round(self.simpleScanOnceRatio * 100)))
        self.simpleDwellRatioSlider.setValue(
            int(round(self.simpleDwellShortRatio * 100))
        )
        self.simpleDeviceRatioSlider.setValue(int(round(self.simpleAndroidRatio * 100)))
        self.simpleProxyRatioSlider.setValue(
            int(round(self.simpleTrafficProxyRatio * 100))
        )
        self.simpleTaskIntervalRatioSlider.setValue(
            int(round(self.simpleMinIntervalRatio * 100))
        )
        self.updateSimpleRatioLabels()

        self.simpleScanModeComboBox.clear()
        self.simpleScanModeComboBox.addItem("微信模式", "wechat")
        self.simpleScanModeComboBox.addItem("浏览器模式", "browser")
        self.simpleScanModeComboBox.addItem("QQ模式", "qq")
        self.simpleScanModeComboBox.addItem("Soul模式", "soul")
        simple_mode_index = self.simpleScanModeComboBox.findData(self.scanMode)
        self.simpleScanModeComboBox.setCurrentIndex(
            simple_mode_index if simple_mode_index >= 0 else 1
        )
        self.simpleScanModeComboBox.currentIndexChanged.connect(
            self.onSimpleScanModeChanged
        )
        for line_edit, slot in (
            (self.simpleUrlLineEdit, self.onSimpleUrlTextChanged),
            (self.simpleProxyUrlLineEdit, self.onSimpleProxyUrlTextChanged),
            (self.simpleProxyUrl2LineEdit, self.onSimpleProxyUrl2TextChanged),
            (self.simpleTagLineEdit, self.onSimpleTagTextChanged),
            (self.simpleTaskCountLineEdit, self.onSimpleTaskCountTextChanged),
            (self.simpleScanMultiMaxLineEdit, self.onSimpleRatioTextChanged),
            (self.simpleDwellLongMaxLineEdit, self.onSimpleRatioTextChanged),
            (self.simpleMinIntervalMinLineEdit, self.onSimpleRatioTextChanged),
            (self.simpleMinIntervalMaxLineEdit, self.onSimpleRatioTextChanged),
            (self.simpleMaxIntervalMinLineEdit, self.onSimpleRatioTextChanged),
            (self.simpleMaxIntervalMaxLineEdit, self.onSimpleRatioTextChanged),
        ):
            line_edit.textChanged.connect(slot)
        for slider in (
            self.simpleScanRatioSlider,
            self.simpleDwellRatioSlider,
            self.simpleDeviceRatioSlider,
            self.simpleProxyRatioSlider,
            self.simpleTaskIntervalRatioSlider,
        ):
            slider.valueChanged.connect(self.onSimpleRatioSliderChanged)
        self.simpleGameModeCheckBox.clicked.connect(self.onSimpleGameModeChanged)
        self.simpleNoProxyCheckBox.clicked.connect(self.onSimpleNoProxyChanged)
        self.simpleAddTaskButton.clicked.connect(self.onAddTaskButtonClicked)
        self.curlButton.clicked.connect(self.onCurlButtonClicked)
        self.testButton.clicked.connect(self.onTestButtonClicked)
        self.test2Button.clicked.connect(self.onButtonClicked_22)
        self.addTaskButton.clicked.connect(self.onAddTaskButtonClicked)
        self.simpleMoreToggleButton.toggled.connect(self.onSimpleMoreToggled)
        self.onSimpleMoreToggled(False)


    # ── 方案 A 外壳：角色属性 / 导航 / 任务抽屉 / 参数校验 ────────────────────
    def configureShellRoles(self):
        """写入 QSS 角色属性（uiRole / variant / badge / status / numeric）。

        必须在首次 polish 之前完成：apply_ui_properties() 内部会 unpolish + polish，
        所以即使控件已经被 Qt 计算过一次样式，这里也能立刻生效。
        """
        apply_ui_properties(self.topBarFrame, uiRole="topbar")
        apply_ui_properties(self.topBarDivider, uiRole="divider")
        apply_ui_properties(self.uiNavRail, uiRole="sidebar")
        apply_ui_properties(self.runScrollContent, uiRole="panel")
        for page in (
            self.runPage,
            self.tasksPage,
            self.devicesPage,
            self.proxiesPage,
            self.logsPage,
            self.settingsPage,
            self.apiPage,
        ):
            apply_ui_properties(page, uiRole="page")

        apply_ui_properties(self.brandLabel, uiRole="title")
        apply_ui_properties(self.apiStatusBadge, badge="ok")
        apply_ui_properties(self.devicePoolBadge, status="info")
        apply_ui_properties(self.queueBadge, numeric="true")
        apply_ui_properties(self.browserHintLabel, status="warning")
        apply_ui_properties(self.modeSwitchLabel, uiRole="caption")
        apply_ui_properties(self.navFooterLabel, status="muted")
        apply_ui_properties(self.taskSummaryLabel, status="muted")
        apply_ui_properties(self.taskSummaryLabel, numeric="true")
        apply_ui_properties(self.runModeHintLabel, uiRole="caption")
        apply_ui_properties(self.limitsHintLabel, uiRole="caption")

        for group_name, _, _ in ADVANCED_PARAM_GROUPS:
            apply_ui_properties(getattr(self, group_name), uiRole="card")
        apply_ui_properties(self.openWrtGroupBox, uiRole="card")

        for page_title in (
            self.tasksPageTitleLabel,
            self.devicesPageTitleLabel,
            self.proxiesPageTitleLabel,
            self.logsPageTitleLabel,
            self.settingsPageTitleLabel,
            self.apiPageTitleLabel,
            self.taskSectionTitleLabel,
        ):
            apply_ui_properties(page_title, uiRole="title")
        apply_ui_properties(self.simpleHeadLabel, uiRole="caption")
        for page_hint in (
            self.tasksPageHintLabel,
            self.devicesPageHintLabel,
            self.proxiesPageHintLabel,
            self.logsPageHintLabel,
            self.settingsPageHintLabel,
            self.apiPageHintLabel,
        ):
            apply_ui_properties(page_hint, uiRole="caption")
        for empty_label in (
            self.taskEmptyState,
            self.devicesPageEmptyLabel,
            self.proxiesPageEmptyLabel,
            self.logsPageEmptyLabel,
            self.apiPageEmptyLabel,
        ):
            apply_ui_properties(empty_label, uiRole="empty-state")
        apply_ui_properties(self.detailEventEmptyLabel, uiRole="empty-hint")
        apply_ui_properties(self.detailResultEmptyLabel, uiRole="empty-hint")

        # 主要动作：主色填充；次要动作：ghost 描边。variant 只认这四个值。
        for button in (self.topRunButton, self.addTaskButton, self.simpleAddTaskButton):
            apply_ui_properties(button, variant="primary")
        apply_ui_properties(self.topPreviewButton, variant="secondary")
        for button in (
            self.curlButton,
            self.testButton,
            self.test2Button,
            self.detailCloseButton,
            self.simpleMoreToggleButton,
            self.openApiPageButton,
        ):
            apply_ui_properties(button, variant="ghost")

        apply_ui_properties(self.uiDetailDock, uiRole="drawer")
        apply_ui_properties(self.detailDockBody, uiRole="drawer-body")
        apply_ui_properties(self.runValidationLabel, status="danger")
        apply_ui_properties(self.detailStatusBadge, badge="wait")

        for numeric_label in (
            self.scanOneCountLabel,
            self.androidDeviceConutLabel,
            self.captchaRateLabel,
            self.simulateClickRateLabel,
            self.detailTaskIdLabel,
            self.detailProgressLabel,
            self.detailExitIpLabel,
            self.detailDwellLabel,
            self.detailStartTimeLabel,
        ):
            apply_ui_properties(numeric_label, numeric="true")
        for caption in (
            self.detailTaskCaptionLabel,
            self.detailStatusCaptionLabel,
            self.detailTargetCaptionLabel,
            self.detailProgressCaptionLabel,
            self.detailExitIpCaptionLabel,
            self.detailUserAgentCaptionLabel,
            self.detailDwellCaptionLabel,
            self.detailStartCaptionLabel,
        ):
            apply_ui_properties(caption, uiRole="caption")

    def configureShellNavigation(self):
        """装好 6 项左侧导航与 7 页页面栈，初始停在运行台且抽屉收起。"""
        # select 决定品牌文案：1 = 主品牌，2 = 备用品牌（沿用启动参数，不影响执行逻辑）
        self.brandLabel.setText(
            APP_NAME if self.select != 2 else f"{APP_NAME} · {APP_ALTERNATE_NAME_ZH}"
        )
        self.brandLabel.setToolTip(
            APP_NAME_ZH if self.select != 2 else APP_ALTERNATE_NAME_ZH
        )
        self.nav_chips: list[tuple[QWidget, QLabel, QLabel]] = []
        self.nav_chip_palette: dict[str, str] = {}
        self.uiNavList.clear()
        for label, page_index in SHELL_NAV_ITEMS:
            item = QListWidgetItem(label)
            item.setData(Qt.ItemDataRole.UserRole, page_index)
            item.setSizeHint(QSize(46, 40))
            item.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            item.setToolTip(label)
            self.uiNavList.addItem(item)
        self.uiNavList.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.uiNavList.setViewportMargins(0, 0, 0, 0)
        self.uiNavList.setCurrentRow(0)
        self.uiNavList.currentRowChanged.connect(self.onNavItemChanged)
        self.uiNavList.currentRowChanged.connect(self.refreshNavChipState)
        self.uiPageStack.setCurrentIndex(0)
        self.openApiPageButton.clicked.connect(
            lambda _checked=False: self.setActivePage(API_PAGE_INDEX)
        )
        self.topPreviewButton.clicked.connect(self.onPreviewButtonClicked)
        self.topRunButton.clicked.connect(self.onAddTaskButtonClicked)
        self.uiDetailDock.setFeatures(
            QDockWidget.DockWidgetFeature.NoDockWidgetFeatures
        )
        self.uiDetailDock.setVisible(False)
        # 先套内联样式再建芯片：芯片依赖令牌色，避免首帧闪烁成透明
        self.applyShellInlineStyles()
        self.buildNavChips()
        self.refreshNavChipState()

    def applyShellInlineStyles(self):
        """按当前主题令牌生成导航栏与顶栏「界面模式」胶囊的内联样式。

        js/style_*.qss 是 T1 生成物不能手改，方案 A 的这两处细节用控件级样式收敛；
        色值仍只来自 design/tokens.json，令牌缺失时整段跳过，退回全局 QSS。
        """
        theme = "light" if is_light_theme_active(QApplication.instance()) else "dark"
        palette = load_shell_palette(theme)
        self.nav_chip_palette = palette
        if not palette:
            return
        radius = palette["radius"]
        self.uiNavList.setStyleSheet(
            "QListWidget { background: transparent; border: 0; }"
            "QListWidget::item { background: transparent; border: 0; padding: 0px; }"
            "QListWidget::item:selected { background: transparent; }"
            "QListWidget::item:hover { background: transparent; }"
            'QWidget[navActive="true"] {'
            f" background-color: {palette['soft']};"
            f" border-left: 3px solid {palette['accent']};"
            f" border-radius: {radius}px; }}"
            'QWidget[navActive="false"] {'
            f" background-color: {palette['surface']};"
            f" border-left: 3px solid {palette['surface']};"
            f" border-radius: {radius}px; }}"
            'QWidget[navActive="false"]:hover {'
            f" background-color: {palette['hover']};"
            f" border-left: 3px solid {palette['border']}; }}"
            "QLabel { background: transparent; }"
        )
        # 顶栏「界面模式」：固定 132x32、右侧对齐、去掉下拉箭头做成胶囊
        self.uiModeComboBox.setMinimumSize(QSize(132, 32))
        self.uiModeComboBox.setMaximumSize(QSize(132, 32))
        self.uiModeComboBox.setSizePolicy(
            QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed
        )
        self.uiModeComboBox.setStyleSheet(
            "QComboBox {"
            f" background-color: {palette['surface']};"
            f" color: {palette['text']};"
            f" border: 1px solid {palette['border']};"
            " border-radius: 16px; padding: 0 10px; min-height: 30px; font-size: 12px; }"
            f"QComboBox:hover, QComboBox:focus {{ border-color: {palette['accent']}; }}"
            "QComboBox::drop-down { border: 0; width: 14px; }"
            "QComboBox::down-arrow { image: none; width: 0; height: 0; }"
            "QComboBox QAbstractItemView {"
            f" background-color: {palette['surface']};"
            f" color: {palette['text']};"
            f" border: 1px solid {palette['border']}; outline: 0; }}"
        )

    def buildNavChips(self):
        """把 6 个导航项换成「字形图标 + ≤2 字标签」的芯片。

        56px 宽度放不下 3 字标签（会竖排换行），所以显示层用字形 + 前两字；
        完整名称仍保留在 item.text() 与 tooltip 里，导航顺序与 objectName 不变。
        """
        self.nav_chips = []
        if not getattr(self, "nav_chip_palette", {}):
            return
        for row, (label, _page_index) in enumerate(SHELL_NAV_ITEMS):
            item = self.uiNavList.item(row)
            if item is None:
                continue
            chip = QWidget()
            chip_layout = QVBoxLayout(chip)
            chip_layout.setContentsMargins(0, 3, 0, 3)
            chip_layout.setSpacing(0)
            glyph_label = QLabel(SHELL_NAV_GLYPHS[row % len(SHELL_NAV_GLYPHS)])
            glyph_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            text_label = QLabel(label[:2])
            text_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            apply_ui_properties(text_label, uiRole="caption")
            chip_layout.addWidget(glyph_label)
            chip_layout.addWidget(text_label)
            self.uiNavList.setItemWidget(item, chip)
            self.nav_chips.append((chip, glyph_label, text_label))

    def refreshNavChipState(self, *_):
        """选中项：主色底 + 左侧高亮条；其余项回到面板底色。"""
        active_row = self.uiNavList.currentRow()
        for row, (chip, glyph_label, text_label) in enumerate(
            getattr(self, "nav_chips", [])
        ):
            active = row == active_row
            apply_ui_properties(chip, navActive="true" if active else "false")
            state = "info" if active else "muted"
            apply_ui_properties(glyph_label, status=state)
            apply_ui_properties(text_label, status=state)

    def onNavItemChanged(self, row):
        """左侧导航切换页面；row 越界时保持当前页，避免空选中导致白屏。"""
        if row is None or row < 0 or row >= len(SHELL_NAV_ITEMS):
            return
        self.setActivePage(SHELL_NAV_ITEMS[row][1])

    def setActivePage(self, page_index):
        """切到指定页面，并让导航高亮与页面保持同步。"""
        if page_index is None or not (0 <= int(page_index) < self.uiPageStack.count()):
            return False
        page_index = int(page_index)
        self.uiPageStack.setCurrentIndex(page_index)
        for row, (_, mapped) in enumerate(SHELL_NAV_ITEMS):
            if mapped == page_index:
                self.uiNavList.setCurrentRow(row)
                break
        return True

    def _refreshModeHint(self):
        """动作条右侧提示当前视图暴露了多少参数。"""
        if not hasattr(self, "runModeHintLabel"):
            return
        if getattr(self, "simpleMode", False):
            self.runModeHintLabel.setText(
                f"简易参数 · {len(SIMPLE_PRIMARY_WIDGETS)} 个"
            )
            # 简易页自带主按钮，动作条不再重复「添加任务」
            self.addTaskButton.setVisible(False)
        else:
            self.addTaskButton.setVisible(True)
            total = sum(len(params) for _, _, params in ADVANCED_PARAM_GROUPS)
            self.runModeHintLabel.setText(
                f"高级参数 · {len(ADVANCED_PARAM_GROUPS)} 组 / {total} 个"
            )

    def configureTaskDrawer(self):
        """配置 6 列任务表、右侧抽屉与三个 tab 的初始状态。"""
        self.taskTableWidget.setColumnCount(len(TASK_TABLE_HEADERS))
        self.taskTableWidget.setHorizontalHeaderLabels(list(TASK_TABLE_HEADERS))
        self.taskTableWidget.verticalHeader().setVisible(False)
        self.taskTableWidget.setWordWrap(False)
        self.taskTableWidget.setSelectionBehavior(
            QAbstractItemView.SelectionBehavior.SelectRows
        )
        self.taskTableWidget.setSelectionMode(
            QAbstractItemView.SelectionMode.SingleSelection
        )
        self.taskTableWidget.setEditTriggers(
            QAbstractItemView.EditTrigger.NoEditTriggers
        )
        task_header = self.taskTableWidget.horizontalHeader()
        task_header.setStretchLastSection(False)
        task_header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        task_header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        task_header.setSectionResizeMode(4, QHeaderView.ResizeMode.Stretch)
        self.taskTableWidget.itemSelectionChanged.connect(self.onTaskRowSelected)

        self.detailTabStack.setCurrentIndex(0)
        self.detailTabInfoButton.clicked.connect(
            lambda _checked=False: self.setDetailTab("info")
        )
        self.detailTabEventsButton.clicked.connect(
            lambda _checked=False: self.setDetailTab("events")
        )
        self.detailTabResultButton.clicked.connect(
            lambda _checked=False: self.setDetailTab("result")
        )
        self.detailCloseButton.clicked.connect(self.hideDetailDock)
        self.setDetailTab("info")
        self.resetTaskRecords()

    def resetTaskRecords(self):
        """清空任务抽屉模型（任务行、事件、当前选中项）。"""
        self.task_records.clear()
        self.task_events.clear()
        self.task_row_ids.clear()
        self._legacy_row_task_ids.clear()
        self.current_task_id = None
        self.taskTableWidget.clearContents()
        self.taskTableWidget.setRowCount(0)
        self._renderTaskDetail(None)
        self._refreshTaskEmptyState()
        self._refreshTaskSummary()

    def showDetailDock(self):
        self.uiDetailDock.setVisible(True)
        return True

    def hideDetailDock(self):
        self.uiDetailDock.setVisible(False)
        return True

    def toggleDetailDock(self):
        # 用 isHidden() 判断显式收起状态：窗口还没 show 时 isVisible() 恒为 False
        if self.uiDetailDock.isHidden():
            return self.showDetailDock()
        return self.hideDetailDock()

    def setDetailTab(self, key):
        """切换抽屉的三个 tab：详情 / 事件 / 结果。"""
        if key not in DETAIL_TAB_KEYS:
            key = DETAIL_TAB_KEYS[0]
        self.detailTabStack.setCurrentIndex(DETAIL_TAB_KEYS.index(key))
        for name, button in (
            ("info", self.detailTabInfoButton),
            ("events", self.detailTabEventsButton),
            ("result", self.detailTabResultButton),
        ):
            active = name == key
            button.setChecked(active)
            apply_ui_properties(button, variant="primary" if active else "ghost")

    def _taskStatusKey(self, task_status):
        """旧表格的任务状态码 → 抽屉状态键。"""
        if task_status == 3:
            return "ok"
        if task_status == 2:
            return "fail"
        if task_status == 1:
            return "wait"
        return "run"

    def upsertTaskRecord(self, task_id, **fields):
        """新增或更新一条任务记录；字段只允许覆盖已知键，未知键忽略。"""
        task_id = str(task_id)
        record = self.task_records.get(task_id)
        if record is None:
            record = {
                "task_id": task_id,
                "target": "",
                "status": "wait",
                "progress": 0.0,
                "exit_ip": "—",
                "user_agent": "—",
                "dwell": "—",
                "start_time": datetime.now().strftime("%H:%M:%S"),
                "result": "",
                "error": "",
            }
            self.task_records[task_id] = record
            self.task_row_ids.append(task_id)
        for key, value in fields.items():
            if key in record and value is not None:
                record[key] = value
        self._refreshTaskTableRow(task_id)
        self._refreshTaskEmptyState()
        self._refreshTaskSummary()
        if self.current_task_id == task_id:
            self._renderTaskDetail(record)
        return record

    def _taskStatusBrush(self, status_key):
        palette = load_status_palette()
        color_name = {
            "ok": "success",
            "fail": "danger",
            "run": "info",
            "wait": "neutral",
        }.get(status_key)
        color = palette.get(color_name or "", "")
        return QBrush(QColor(color)) if color else None

    @staticmethod
    def _shortenUserAgent(user_agent, limit=46):
        text = str(user_agent or "—")
        return text if len(text) <= limit else text[: limit - 1] + "…"

    def _refreshTaskTableRow(self, task_id):
        """把一条记录写进 6 列任务表（任务/状态/进度/出口IP/UA/停留）。"""
        if task_id not in self.task_row_ids:
            return
        row = self.task_row_ids.index(task_id)
        record = self.task_records[task_id]
        status_text, glyph, status_key = TASK_STATUS_META.get(
            record["status"], ("未知", "·", "wait")
        )
        try:
            progress_text = f"{float(record['progress']):.0%}"
        except (TypeError, ValueError):
            progress_text = "—"
        values = (
            record["task_id"],
            f"{glyph} {status_text}",
            progress_text,
            str(record["exit_ip"] or "—"),
            self._shortenUserAgent(record["user_agent"]),
            str(record["dwell"] or "—"),
        )
        if self.taskTableWidget.rowCount() <= row:
            self.taskTableWidget.setRowCount(row + 1)
        for column, value in enumerate(values):
            item = self.taskTableWidget.item(row, column)
            if item is None:
                item = QTableWidgetItem()
                item.setFlags(
                    Qt.ItemFlag.ItemIsSelectable | Qt.ItemFlag.ItemIsEnabled
                )
                self.taskTableWidget.setItem(row, column, item)
            item.setText(value)
            alignment = (
                Qt.AlignmentFlag.AlignLeft
                if column in (0, 4)
                else Qt.AlignmentFlag.AlignRight
            )
            item.setTextAlignment(alignment | Qt.AlignmentFlag.AlignVCenter)
        status_item = self.taskTableWidget.item(row, 1)
        brush = self._taskStatusBrush(status_key)
        if status_item is not None and brush is not None:
            status_item.setForeground(brush)

    def _refreshTaskEmptyState(self):
        """没有任务时展示空状态提示，有任务时把空间让给表格。"""
        empty = not self.task_row_ids
        self.taskEmptyState.setVisible(empty)
        self.taskTableWidget.setVisible(not empty)

    def _refreshTaskSummary(self):
        total = len(self.task_row_ids)
        running = sum(1 for rid in self.task_row_ids if self.task_records[rid]["status"] == "run")
        failed = sum(1 for rid in self.task_row_ids if self.task_records[rid]["status"] == "fail")
        done = sum(1 for rid in self.task_row_ids if self.task_records[rid]["status"] == "ok")
        self.taskSummaryLabel.setText(
            f"{total} 条 · 运行 {running} / 成功 {done} / 失败 {failed}"
        )

    def onTaskRowSelected(self):
        """任务表选中行 → 打开右侧抽屉并填充详情。"""
        if getattr(self, "_selecting_task_row", False):
            return
        row = self.taskTableWidget.currentRow()
        if row is None or not (0 <= row < len(self.task_row_ids)):
            return
        self.selectTaskRecord(self.task_row_ids[row])

    def selectTaskRecord(self, task_id):
        record = self.task_records.get(str(task_id))
        if record is None:
            return False
        self.current_task_id = str(task_id)
        self._renderTaskDetail(record)
        self._renderTaskEvents(str(task_id))
        # 让表格高亮与抽屉保持一致（重入保护，避免 selectionChanged 打转）
        row = self.task_row_ids.index(str(task_id))
        if self.taskTableWidget.currentRow() != row:
            self._selecting_task_row = True
            try:
                self.taskTableWidget.selectRow(row)
            finally:
                self._selecting_task_row = False
        self.showDetailDock()
        return True

    def _renderTaskDetail(self, record):
        """填充抽屉「详情」与「结果」两页；record 为空时回到占位文案。"""
        record = record or {}
        status_key = record.get("status", "wait")
        status_text, _, badge_key = TASK_STATUS_META.get(status_key, ("—", "·", "wait"))
        self.detailTaskIdLabel.setText(str(record.get("task_id", "—")))
        self.detailStatusBadge.setText(status_text)
        apply_ui_properties(self.detailStatusBadge, badge=badge_key)
        self.detailTargetLabel.setText(str(record.get("target") or "—"))
        progress = record.get("progress")
        try:
            self.detailProgressLabel.setText(f"{float(progress):.0%}" if progress is not None else "—")
        except (TypeError, ValueError):
            self.detailProgressLabel.setText("—")
        self.detailExitIpLabel.setText(str(record.get("exit_ip") or "—"))
        self.detailUserAgentLabel.setText(str(record.get("user_agent") or "—"))
        self.detailDwellLabel.setText(str(record.get("dwell") or "—"))
        self.detailStartTimeLabel.setText(str(record.get("start_time") or "—"))
        result_text = str(record.get("result") or "").strip()
        self.detailResultView.setPlainText(result_text)
        self.detailResultEmptyLabel.setVisible(not result_text)

    def _renderTaskEvents(self, task_id):
        """按 seq 升序渲染事件流；无事件时保留空状态提示。"""
        self.detailEventList.clear()
        events = self.task_events.get(str(task_id), {})
        for seq in sorted(events):
            event = events[seq]
            self.detailEventList.addItem(
                f"{event['ts']}  {event['kind']}  {event['message']}".strip()
            )
        self.detailEventEmptyLabel.setVisible(not events)
        self.detailEventList.setVisible(bool(events))

    def appendTaskEvent(self, task_id, seq, kind, message="", ts=None):
        """追加一条事件；同一 seq 重复到达时丢弃并返回 False（SSE 续传去重）。"""
        task_id = str(task_id)
        try:
            seq = int(seq)
        except (TypeError, ValueError):
            return False
        events = self.task_events.setdefault(task_id, {})
        if seq in events:
            return False
        events[seq] = {
            "seq": seq,
            "kind": str(kind),
            "message": str(message or ""),
            "ts": str(ts or datetime.now().strftime("%H:%M:%S")),
        }
        if self.current_task_id == task_id:
            self._renderTaskEvents(task_id)
        return True

    def _legacyTaskId(self, row_index):
        """旧 14 列表格的行号 → 抽屉任务 ID（稳定映射，跨多次更新复用）。"""
        row_index = int(row_index)
        task_id = self._legacy_row_task_ids.get(row_index)
        if task_id is None:
            task_id = f"tsk_{row_index + 1:03d}"
            self._legacy_row_task_ids[row_index] = task_id
        return task_id

    def syncTaskRecordFromLegacyRow(self, row_index, **fields):
        """旧表格写入行数据后同步到 6 列抽屉模型（只镜像展示，不改执行逻辑）。"""
        return self.upsertTaskRecord(self._legacyTaskId(row_index), **fields)

    def allowTestModeChange(self):
        self.allowTestMode = self.allowTestModeCheckBox.isChecked()

    def collectAdvancedValidationIssues(self):
        """高级态三条校验：必填、focus 与外部浏览器互斥、停留为 0 需测试模式。"""
        issues = []
        url_text = (self.urlLineEdit.displayText() or self.url or "").strip()
        if not url_text:
            issues.append("必填：目标地址不能为空")
        if self.gameModeCheckBox.isChecked() and self.chromeCheckBox.isChecked():
            issues.append("冲突：专注模式（focus）与外部浏览器互斥")
        try:
            low_dwell = int(self.lowRemainLineEdit.displayText() or self.lowRemain)
        except (TypeError, ValueError):
            low_dwell = int(self.lowRemain)
        try:
            high_dwell = int(self.highRemainLineEdit.displayText() or self.highRemain)
        except (TypeError, ValueError):
            high_dwell = int(self.highRemain)
        if (low_dwell == 0 or high_dwell == 0) and not self.allowTestModeCheckBox.isChecked():
            issues.append("限制：停留为 0 需勾选「允许测试模式」")
        return issues

    def showValidationIssues(self, issues):
        """把校验结果写进可见提示条：命中时红字常显，通过时收起。"""
        if issues:
            self.runValidationLabel.setText("无法运行 · " + "；".join(issues))
            apply_ui_properties(self.runValidationLabel, status="danger")
            self.runValidationLabel.setVisible(True)
            return False
        self.runValidationLabel.setText("")
        self.runValidationLabel.setVisible(False)
        return True

    def validateAdvancedParams(self):
        """校验通过返回 True；命中问题时显示提示并阻止运行。"""
        return self.showValidationIssues(self.collectAdvancedValidationIssues())

    def buildPreviewSummary(self):
        """预演只描述本次将要下发的参数，不启动浏览器。"""
        mode_text = self.scanModeComboBox.currentText() or self.scanMode
        return (
            f"预演 · {mode_text} · 扫码 {self.scanLowLineEdit.displayText() or self.lowCount}"
            f"-{self.scanHighLineEdit.displayText() or self.highCount} 次"
            f" · 停留 {self.lowRemainLineEdit.displayText() or self.lowRemain}"
            f"-{self.highRemainLineEdit.displayText() or self.highRemain} 秒"
            f" · 数量 {self.taskCountLineEdit.displayText() or self.taskCount} 个"
        )

    def onPreviewButtonClicked(self):
        """预演：先跑同一套校验，通过后只在提示条里给出参数摘要。"""
        if not self.validateAdvancedParams():
            return False
        self.runValidationLabel.setText(self.buildPreviewSummary())
        apply_ui_properties(self.runValidationLabel, status="success")
        self.runValidationLabel.setVisible(True)
        return True

    def onSimpleMoreToggled(self, checked=None):
        """简易态「更多参数」：默认收起，保证首屏可见参数不超过 6 个。"""
        expanded = (
            self.simpleMoreToggleButton.isChecked() if checked is None else bool(checked)
        )
        self.simpleAccessGroupBox.setVisible(expanded)
        self.simpleRatioGroupBox.setVisible(expanded)
        # 收起时让「常用参数」占满整行，展开后再把右列让给比例分配
        if hasattr(self, "simpleQuickGridLayout"):
            self.simpleQuickGridLayout.setColumnStretch(1, 1 if expanded else 0)
        self.simpleMoreToggleButton.setText("收起参数" if expanded else "更多参数")

    def onUiModeChanged(self, *_):
        self.simpleMode = self.uiModeComboBox.currentData() == "simple"
        self.configStackedWidget.setCurrentIndex(1 if self.simpleMode else 0)
        self._refreshModeHint()
        self.saveIni(cPath)

    def onSimpleScanModeChanged(self, *_):
        self.setScanMode(self.simpleScanModeComboBox.currentData())
        scan_mode_index = self.scanModeComboBox.findData(self.scanMode)
        self.scanModeComboBox.setCurrentIndex(
            scan_mode_index if scan_mode_index >= 0 else 0
        )
        self.saveIni(cPath)

    def onSimpleUrlTextChanged(self):
        self.url = normalize_target_url(
            self.simpleUrlLineEdit.displayText(), for_input=True
        )
        if self.url != self.simpleUrlLineEdit.displayText():
            self.simpleUrlLineEdit.setText(self.url)
            return
        self.urlLineEdit.setText(self.url)

    def onSimpleProxyUrlTextChanged(self):
        self.proxyUrl = self.simpleProxyUrlLineEdit.displayText()
        self.proxyUrlLineEdit.setText(self.proxyUrl)

    def onSimpleProxyUrl2TextChanged(self):
        self.proxyUrl2 = self.simpleProxyUrl2LineEdit.displayText()
        self.proxyUrl2LineEdit.setText(self.proxyUrl2)

    def onSimpleTagTextChanged(self):
        self.tag = self.simpleTagLineEdit.displayText()
        self.tagLineEdit.setText(self.tag)

    def onSimpleTaskCountTextChanged(self):
        text = self.simpleTaskCountLineEdit.displayText()
        if text.isdigit():
            self.taskCount = int(text)
            self.taskCountLineEdit.setText(text)
            self.applySimpleModeToAdvancedFields(save=False)

    def onSimpleGameModeChanged(self):
        self.gameMode = self.simpleGameModeCheckBox.isChecked()
        self.gameModeCheckBox.setChecked(self.gameMode)
        self.saveIni(cPath)

    def onSimpleNoProxyChanged(self):
        self.noProxy = self.simpleNoProxyCheckBox.isChecked()
        self.noProxyCheckBox.setChecked(self.noProxy)
        self.applySimpleModeToAdvancedFields(save=False)
        self.saveIni(cPath)

    def onSimpleRatioTextChanged(self):
        self.applySimpleModeToAdvancedFields(save=False)

    def onSimpleRatioSliderChanged(self, *_):
        self.updateSimpleRatioLabels()
        self.applySimpleModeToAdvancedFields(save=False)

    def configureSimpleModeVisualStyle(self):
        simple_widgets = [
            self.simpleConfigPage,
            self.simpleQuickGridFrame,
            self.simpleAccessGroupBox,
            self.simpleRatioGroupBox,
            self.simpleRunGroupBox,
        ]
        for widget, role in zip(
            simple_widgets,
            [
                "simple-page",
                "simple-quick-grid",
                "simple-card",
                "simple-card",
                "simple-card",
            ],
            strict=False,
        ):
            widget.setProperty("uiRole", role)
            widget.style().unpolish(widget)
            widget.style().polish(widget)

        self.simpleQuickGridFrame.setFrameShape(QFrame.Shape.NoFrame)

        self.simpleAddTaskButton.setProperty("uiRole", "simple-primary-button")
        for label in (
            self.simpleScanRatioValueLabel,
            self.simpleDwellRatioValueLabel,
            self.simpleDeviceRatioValueLabel,
            self.simpleProxyRatioValueLabel,
            self.simpleTaskIntervalRatioValueLabel,
        ):
            label.setProperty("uiRole", "simple-ratio-value")
        for line_edit in (
            self.simpleUrlLineEdit,
            self.simpleProxyUrlLineEdit,
            self.simpleProxyUrl2LineEdit,
            self.simpleScanMultiMaxLineEdit,
            self.simpleDwellLongMaxLineEdit,
            self.simpleTagLineEdit,
            self.simpleTaskCountLineEdit,
            self.simpleMinIntervalMinLineEdit,
            self.simpleMinIntervalMaxLineEdit,
            self.simpleMaxIntervalMinLineEdit,
            self.simpleMaxIntervalMaxLineEdit,
        ):
            line_edit.setProperty("uiRole", "simple-input")
        self.simpleScanModeComboBox.setProperty("uiRole", "simple-input")
        self.simpleNoProxyCheckBox.setProperty("uiRole", "simple-option")
        self.refreshSimpleModeThemeStyle()

    def refreshSimpleModeThemeStyle(self):
        # 主题切换时同步刷新导航/模式控件的内联令牌色（这两处不在生成 QSS 里）
        if hasattr(self, "uiNavList"):
            self.applyShellInlineStyles()
            if not getattr(self, "nav_chips", None):
                self.buildNavChips()
            self.refreshNavChipState()
        if is_light_theme_active(QApplication.instance()):
            self.simpleConfigPage.setStyleSheet(
                """
                QWidget[uiRole="simple-page"] {
                    background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                        stop:0 #f8fafc, stop:0.55 #eef6ff, stop:1 #ffffff);
                    border-radius: 14px;
                    color: #0f172a;
                    font-family: 'Inter', 'SF Pro Display', 'PingFang SC', 'Microsoft YaHei', sans-serif;
                }
                QGroupBox[uiRole="simple-card"] {
                    background: #ffffff;
                    border: 1px solid #dbe3ef;
                    border-radius: 16px;
                    margin-top: 12px;
                    color: #0f172a;
                    font-size: 14px;
                    font-weight: 650;
                }
                QGroupBox[uiRole="simple-card"]::title {
                    subcontrol-origin: margin;
                    subcontrol-position: top left;
                    left: 14px;
                    padding: 0 8px;
                    color: #2563eb;
                    background: #f8fafc;
                    border-radius: 7px;
                }
                QLabel {
                    color: #334155;
                    font-size: 12px;
                }
                QLabel[uiRole="simple-ratio-value"] {
                    color: #1e3a8a;
                    background: #eff6ff;
                    border: 1px solid #bfdbfe;
                    border-radius: 10px;
                    padding: 5px 8px;
                    font-weight: 600;
                    min-width: 128px;
                }
                QLineEdit[uiRole="simple-input"], QComboBox[uiRole="simple-input"] {
                    background: #ffffff;
                    color: #0f172a;
                    border: 1px solid #cbd5e1;
                    border-radius: 10px;
                    padding: 7px 10px;
                    selection-background-color: #bfdbfe;
                }
                QLineEdit[uiRole="simple-input"]:focus, QComboBox[uiRole="simple-input"]:focus {
                    border: 1px solid #2563eb;
                    background: #ffffff;
                }
                QCheckBox {
                    color: #1e3a8a;
                    spacing: 8px;
                }
                QPushButton[uiRole="simple-primary-button"] {
                    background: #2563eb;
                    color: white;
                    border: 0;
                    border-radius: 12px;
                    padding: 9px 16px;
                    font-weight: 700;
                }
                QPushButton[uiRole="simple-primary-button"]:hover {
                    background: #3b82f6;
                }
                QSlider::groove:horizontal {
                    height: 8px;
                    border-radius: 4px;
                    background: #dbe3ef;
                }
                QSlider::sub-page:horizontal {
                    border-radius: 4px;
                    background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                        stop:0 #2563eb, stop:1 #60a5fa);
                }
                QSlider::handle:horizontal {
                    width: 20px;
                    height: 20px;
                    margin: -7px 0;
                    border-radius: 10px;
                    background: #ffffff;
                    border: 2px solid #2563eb;
                }
                """
            )
            return

        self.simpleConfigPage.setStyleSheet(
            """
            QWidget[uiRole="simple-page"] {
                background: qlineargradient(x1:0, y1:0, x2:1, y2:1,
                    stop:0 #0b0f19, stop:0.55 #101522, stop:1 #080a10);
                border-radius: 14px;
                color: #f7f8f8;
                font-family: 'Inter', 'SF Pro Display', 'PingFang SC', 'Microsoft YaHei', sans-serif;
            }
            QGroupBox[uiRole="simple-card"] {
                background: rgba(255, 255, 255, 18);
                border: 1px solid rgba(255, 255, 255, 24);
                border-radius: 16px;
                margin-top: 12px;
                color: #f7f8f8;
                font-size: 14px;
                font-weight: 650;
            }
            QGroupBox[uiRole="simple-card"]::title {
                subcontrol-origin: margin;
                subcontrol-position: top left;
                left: 14px;
                padding: 0 8px;
                color: #f7f8f8;
                background: #101522;
                border-radius: 7px;
            }
            QLabel {
                color: #d0d6e0;
                font-size: 12px;
            }
            QLabel[uiRole="simple-ratio-value"] {
                color: #f7f8f8;
                background: rgba(255, 255, 255, 18);
                border: 1px solid rgba(255, 255, 255, 24);
                border-radius: 10px;
                padding: 5px 8px;
                font-weight: 600;
                min-width: 128px;
            }
            QLineEdit[uiRole="simple-input"], QComboBox[uiRole="simple-input"] {
                background: rgba(8, 10, 16, 190);
                color: #f7f8f8;
                border: 1px solid rgba(255, 255, 255, 30);
                border-radius: 10px;
                padding: 7px 10px;
                selection-background-color: #5e6ad2;
            }
            QLineEdit[uiRole="simple-input"]:focus, QComboBox[uiRole="simple-input"]:focus {
                border: 1px solid #7170ff;
                background: rgba(15, 18, 28, 230);
            }
            QCheckBox {
                color: #d0d6e0;
                spacing: 8px;
            }
            QPushButton[uiRole="simple-primary-button"] {
                background: #5e6ad2;
                color: white;
                border: 0;
                border-radius: 12px;
                padding: 9px 16px;
                font-weight: 700;
            }
            QPushButton[uiRole="simple-primary-button"]:hover {
                background: #7170ff;
            }
            QSlider::groove:horizontal {
                height: 8px;
                border-radius: 4px;
                background: rgba(255, 255, 255, 26);
            }
            QSlider::sub-page:horizontal {
                border-radius: 4px;
                background: qlineargradient(x1:0, y1:0, x2:1, y2:0,
                    stop:0 #5e6ad2, stop:1 #8ea0ff);
            }
            QSlider::handle:horizontal {
                width: 20px;
                height: 20px;
                margin: -7px 0;
                border-radius: 10px;
                background: #f7f8f8;
                border: 2px solid #7170ff;
            }
            """
        )

    def updateSimpleRatioLabels(self):
        scan_once, scan_multi = normalize_slider_ratio_pair(
            self.simpleScanRatioSlider.value()
        )
        dwell_short, dwell_long = normalize_slider_ratio_pair(
            self.simpleDwellRatioSlider.value()
        )
        android, iphone = normalize_slider_ratio_pair(
            self.simpleDeviceRatioSlider.value()
        )
        traffic, normal = normalize_slider_ratio_pair(
            self.simpleProxyRatioSlider.value()
        )
        min_interval, max_interval = normalize_slider_ratio_pair(
            self.simpleTaskIntervalRatioSlider.value()
        )
        self.simpleScanRatioValueLabel.setText(
            f"1-2次 {scan_once:.0%} / 3-N次 {scan_multi:.0%}"
        )
        self.simpleDwellRatioValueLabel.setText(
            f"3-10秒 {dwell_short:.0%} / 11-N秒 {dwell_long:.0%}"
        )
        self.simpleDeviceRatioValueLabel.setText(
            f"安卓 {android:.0%} / 苹果 {iphone:.0%}"
        )
        self.simpleProxyRatioValueLabel.setText(
            f"流量 {traffic:.0%} / 普通代理 {normal:.0%}"
        )
        self.simpleTaskIntervalRatioValueLabel.setText(
            f"最小间隔 {min_interval:.0%} / 最大间隔 {max_interval:.0%}"
        )

    def _read_simple_mode_values(self):
        scan_once_ratio, scan_multi_ratio = normalize_slider_ratio_pair(
            self.simpleScanRatioSlider.value()
        )
        dwell_short_ratio, dwell_long_ratio = normalize_slider_ratio_pair(
            self.simpleDwellRatioSlider.value()
        )
        android_ratio, iphone_ratio = normalize_slider_ratio_pair(
            self.simpleDeviceRatioSlider.value()
        )
        traffic_proxy_ratio, normal_proxy_ratio = normalize_slider_ratio_pair(
            self.simpleProxyRatioSlider.value()
        )
        min_interval_ratio, max_interval_ratio = normalize_slider_ratio_pair(
            self.simpleTaskIntervalRatioSlider.value()
        )
        values = {
            "scan_once_ratio": scan_once_ratio,
            "scan_multi_ratio": scan_multi_ratio,
            "scan_multi_max": int(self.simpleScanMultiMaxLineEdit.displayText() or 3),
            "dwell_short_ratio": dwell_short_ratio,
            "dwell_long_ratio": dwell_long_ratio,
            "dwell_long_max": int(self.simpleDwellLongMaxLineEdit.displayText() or 11),
            "android_ratio": android_ratio,
            "iphone_ratio": iphone_ratio,
            "traffic_proxy_ratio": traffic_proxy_ratio,
            "normal_proxy_ratio": normal_proxy_ratio,
            "min_interval_ratio": min_interval_ratio,
            "max_interval_ratio": max_interval_ratio,
            "min_interval_min": int(
                self.simpleMinIntervalMinLineEdit.displayText() or 5
            ),
            "min_interval_max": int(
                self.simpleMinIntervalMaxLineEdit.displayText() or 30
            ),
            "max_interval_min": int(
                self.simpleMaxIntervalMinLineEdit.displayText() or 31
            ),
            "max_interval_max": int(
                self.simpleMaxIntervalMaxLineEdit.displayText() or 60
            ),
            "task_count": int(self.simpleTaskCountLineEdit.displayText() or 1),
        }
        validate_simple_ratio_pair(
            "扫码次数", values["scan_once_ratio"], values["scan_multi_ratio"]
        )
        validate_simple_ratio_pair(
            "停留时长", values["dwell_short_ratio"], values["dwell_long_ratio"]
        )
        validate_simple_ratio_pair(
            "设备", values["android_ratio"], values["iphone_ratio"]
        )
        validate_simple_ratio_pair(
            "代理", values["traffic_proxy_ratio"], values["normal_proxy_ratio"]
        )
        validate_simple_ratio_pair(
            "任务间隔", values["min_interval_ratio"], values["max_interval_ratio"]
        )
        return values

    def applySimpleModeToAdvancedFields(self, save=True):
        try:
            values = self._read_simple_mode_values()
        except (TypeError, ValueError) as exc:
            logger.info("简易模式配置暂未生效: {}", exc)
            return False
        low_task_time, high_task_time = calculate_simple_task_interval_bounds(
            min_interval_seconds=values["min_interval_min"],
            max_interval_seconds=values["max_interval_max"],
        )
        self.simpleScanOnceRatio = values["scan_once_ratio"]
        self.simpleScanMultiRatio = values["scan_multi_ratio"]
        self.simpleScanMultiMax = values["scan_multi_max"]
        self.simpleDwellShortRatio = values["dwell_short_ratio"]
        self.simpleDwellLongRatio = values["dwell_long_ratio"]
        self.simpleDwellLongMax = values["dwell_long_max"]
        self.simpleAndroidRatio = values["android_ratio"]
        self.simpleIphoneRatio = values["iphone_ratio"]
        self.simpleTrafficProxyRatio = values["traffic_proxy_ratio"]
        self.simpleNormalProxyRatio = values["normal_proxy_ratio"]
        self.simpleMinIntervalRatio = values["min_interval_ratio"]
        self.simpleMaxIntervalRatio = values["max_interval_ratio"]
        self.simpleMinIntervalMin = values["min_interval_min"]
        self.simpleMinIntervalMax = values["min_interval_max"]
        self.simpleMaxIntervalMin = values["max_interval_min"]
        self.simpleMaxIntervalMax = values["max_interval_max"]
        self.lowCount = 1
        self.highCount = max(3, values["scan_multi_max"])
        self.linkOne = values["scan_once_ratio"]
        self.androidCount = values["android_ratio"]
        self.lowRemain = 3
        self.highRemain = max(11, values["dwell_long_max"])
        self.lowTaskTime = low_task_time
        self.highTaskTime = high_task_time
        self.taskCount = values["task_count"]
        self.wifi = values["traffic_proxy_ratio"] < 0.5
        self.proxySelect = values["traffic_proxy_ratio"] >= 0.5
        self.enNetType = self.proxySelect
        if hasattr(self, "simpleNoProxyCheckBox"):
            self.noProxy = self.simpleNoProxyCheckBox.isChecked()
        self.scanLowLineEdit.setText(str(self.lowCount))
        self.scanHighLineEdit.setText(str(self.highCount))
        self.lowRemainLineEdit.setText(str(self.lowRemain))
        self.highRemainLineEdit.setText(str(self.highRemain))
        self.lowTaskTimeLineEdit.setText(str(self.lowTaskTime))
        self.highTaskTimeLineEdit.setText(str(self.highTaskTime))
        self.taskCountLineEdit.setText(str(self.taskCount))
        self.scanOneQSlider.setValue(int(round(self.linkOne * 100)))
        self.androidNumQSlider.setValue(int(round(self.androidCount * 100)))
        self.netTypeCheckBox.setChecked(self.wifi)
        self.proxySelectCheckBox.setChecked(self.proxySelect)
        self.noProxyCheckBox.setChecked(self.noProxy)
        self.enNetTypeCheckBox.setChecked(self.enNetType)
        self.updateSimpleRatioLabels()
        if save:
            self.saveIni(cPath)
        return True

    def iterWorkers(self):
        """返回仍可能存活的 Qt 工作线程，关闭窗口时统一取消/等待。"""
        workers = []
        for worker in (getattr(self, "work1", None), getattr(self, "work", None)):
            if isinstance(worker, Worker) and worker not in workers:
                workers.append(worker)
        for worker in list(ts.values()):
            if isinstance(worker, Worker) and worker not in workers:
                workers.append(worker)
        return workers

    def stopAllWorkers(self, timeout_ms=130000):
        # 安装轮询与安装线程（§6.1）：下载可能长达数分钟，只请求取消并短暂等待，
        # 不把关窗卡在 130s 上——真正的收尾由 T4 的状态机负责。
        self.stopBrowserInstallPoller()
        install_worker = getattr(self, "_browser_install_worker", None)
        if isinstance(install_worker, Worker) and install_worker.isRunning():
            install_worker.cancel()
            if not install_worker.wait(min(2000, max(0, int(timeout_ms)))):
                logger.info("浏览器安装线程未在 2s 内退出，交给进程退出清理")
        workers = self.iterWorkers()
        for worker in workers:
            worker.cancel()
        for worker in workers:
            if worker.isRunning():
                worker.stop_and_wait(timeout_ms)
        ts.clear()


class Widget(QWidget):
    def __init__(self, parent=None, select=1):
        super().__init__(parent)
        self.select = select
        self.ui = Ui_Widget()
        self.ui.getIni(cPath)
        self.ui.setupUi(self, select)
        self.ui.apply_accessibility()

    def closeEvent(self, event):
        self.ui.stopAllWorkers()
        super().closeEvent(event)


# 检查当前用户是否为管理员
def is_admin(select):
    title = f"{APP_NAME_ZH} V{VERSION}"
    token = os.environ.get("IP138_TOKEN", "")  # 开源版不内置 token
    icon = os.path.join(PATH, "img/logo.ico")
    if select == 2:
        title = f"{APP_ALTERNATE_NAME_ZH}V{VERSION}"
        token = os.environ.get("IP138_TOKEN_ALT", "")  # 开源版不内置 token
        icon = os.path.join(PATH, "img/logo2.ico")

    app = QApplication(sys.argv)
    widget = Widget(select=select)
    load_stylesheet(app, widget)
    widget.ui.token = token
    widget.ui.icon = icon
    widget.setWindowTitle(title)
    widget.setWindowIcon(QIcon(icon))
    widget.show()
    # §6.1 首次启动向导：干净机（任一引擎都不可用）且没看过向导时，
    # 直接停在「设置 → 浏览器」的检测页；browserAutoInit 决定 ask/always/never。
    try:
        widget.ui.startFirstRunOnboarding()
    except Exception as exc:  # noqa: BLE001 - 首启向导失败不该阻止应用启动
        logger.warning("首次启动向导触发失败（应用照常启动）：{}", exc)
    app.aboutToQuit.connect(widget.ui.stopAllWorkers)

    sys.exit(app.exec())
    # else:
    #     #申请管理员权限
    #     ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, __file__, None, 1)


cPath = RUNNING_PATH / SETTING_FILE_NAME


def main(select):
    is_admin(select)

    # result = getLanIP.overDel(exe_file_path)
    # if not result:
    #     sys.exit(1)
