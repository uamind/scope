import logging
import os
import sys
import warnings
from pathlib import Path

import platformdirs
from loguru import logger

from config.configs import (
    DETAILED_FILE_FORMAT,
    LOG_DIR_NAME,
    LOG_RETENTION,
    LOG_ROTATION,
    SIMPLE_CONSOLE_FORMAT,
    TASK_DEFAULT_NAME,
)


def get_platform() -> str:
    platform_map = {
        "win32": "win",
        "darwin": "mac",
        "linux": "linux",
    }

    return platform_map.get(sys.platform, "unknown")


SYSTEM = get_platform()

#: 任务子进程标记环境变量：supervisor 在 multiprocessing spawn 前设置，
#: 子进程 import 本模块时据此禁用 loguru enqueue=True sink（T16）。
#: 背景：loguru 的 enqueue sink 内部创建 multiprocessing.Queue/Event，也就是一套
#: POSIX 信号量；macOS 上每个任务子进程都新建一套、退出后信号量不回收，反复 spawn
#: 会累积到 ENOSPC（OSError: [Errno 28] No space left on device）。
TASK_CHILD_ENV = "KUNKUN_TASK_CHILD"
#: CLI 同步日志开关（SCOPE_LOG_SYNC=1）：打包产物的 browser CLI 用同步 sink。
#: 背景（t29）：loguru 的 enqueue=True sink 会创建 multiprocessing.Queue，进而拉起
#: resource_tracker；frozen onefile 下 tracker 不会被 freeze_support() 接管，解释器
#: 退出阶段会卡在 Py_FinalizeEx → waitpid（CLI 打印完不退出）。CLI 不需要异步 sink，
#: 所以由入口在 import 本模块之前置位；GUI/任务链路不设置，行为逐字不变。
LOG_SYNC_ENV = "SCOPE_LOG_SYNC"
_TRUTHY_ENV_VALUES = frozenset({"1", "true", "yes", "y", "on"})


def is_task_child_process() -> bool:
    """当前进程是否为任务子进程（由 supervisor spawn 时设置 KUNKUN_TASK_CHILD=1）。"""
    return os.environ.get(TASK_CHILD_ENV, "").strip().lower() in _TRUTHY_ENV_VALUES


def sync_log_mode_enabled() -> bool:
    """是否处于 CLI 同步日志模式（SCOPE_LOG_SYNC=1；缺省 False = 原行为）。"""
    return os.environ.get(LOG_SYNC_ENV, "").strip().lower() in _TRUTHY_ENV_VALUES


# 自动识别任务名称 (从命令行参数中提取)
def get_task_name() -> str:
    # 假设你的 pm2 args 是 "yxt_main cron ..."
    # sys.argv[0] 是脚本名，sys.argv[1] 通常是你的任务标识
    if len(sys.argv) > 1:
        # 取第一个参数并过滤掉非法路径字符
        name = sys.argv[1].split()[0].replace("{", "").replace("'", "")
        return name
    return TASK_DEFAULT_NAME


def get_project_root_path() -> Path:
    return Path(__file__).resolve().parent.parent


def get_current_working_path() -> Path:
    return Path.cwd()


def get_frozen_executable_dir() -> Path:
    return Path(sys.executable).resolve().parent


def get_runtime_output_path() -> Path:
    """获取运行期可写输出根目录。

    开发环境使用项目根目录；PyInstaller 打包后统一使用用户看到的运行文件
    所在目录。Windows/普通 onefile/onedir 为 exe 所在目录；macOS .app 内部
    可执行文件位于 Contents/MacOS，需要上溯到 .app 所在目录，避免 logs、
    任务目录和截图写进 .app 包内部或 _MEIPASS 临时目录。
    """
    if not getattr(sys, "frozen", False):
        return get_project_root_path()

    exe_dir = get_frozen_executable_dir()
    if sys.platform == "darwin" and exe_dir.name == "MacOS":
        app_dir = exe_dir.parent.parent
        if app_dir.suffix == ".app":
            return app_dir.parent
    return exe_dir


def get_program_path() -> Path:
    if getattr(sys, "frozen", False):
        return get_frozen_executable_dir()

    return get_project_root_path()


def get_resource_base_path() -> Path:
    """
    获取只读资源基础路径 (UI、图片、配置等)。
    - 打包模式: 自动适配 --onefile / --onedir / macOS .app
    - 开发模式: 自动向上追溯至项目根目录
    """
    if getattr(sys, "frozen", False):
        # 1. --onefile 临时解压目录
        if hasattr(sys, "_MEIPASS"):
            return Path(sys._MEIPASS)

        exe_dir = Path(sys.executable).parent

        # 2. --onedir (PyInstaller >=5.0 使用 _internal 目录)
        internal_dir = exe_dir / "_internal"
        if internal_dir.is_dir():
            return internal_dir

        # 3. macOS .app 包资源目录
        # macOS 结构: AppName.app/Contents/MacOS/executable 和 AppName.app/Contents/Resources/
        if sys.platform == "darwin" and exe_dir.name == "MacOS":
            resources_dir = exe_dir.parent / "Resources"  # 修改处: 改为 .parent
            if resources_dir.is_dir():
                return resources_dir

        return exe_dir
    else:
        # 开发模式：动态定位项目根目录 (由于此文件在 libs/logtools.py，向上两层即为根目录)
        return get_project_root_path()


def get_writable_data_path(app_name: str = "MyApp") -> Path:
    """获取系统规范的应用数据目录。

    仅保留给后续需要用户配置/缓存隔离的场景；任务输出、logs、截图和
    setting.ini 统一使用 RUNNING_PATH，避免打包后 macOS 写入
    ~/Library/Application Support 而 Windows 写入 exe 目录的行为不一致。
    """
    try:
        data_dir = Path(platformdirs.user_data_dir(app_name, appauthor=False))
    except ImportError:
        if sys.platform == "win32":
            base = Path(os.environ.get("APPDATA", Path.home() / "AppData" / "Roaming"))
        elif sys.platform == "darwin":
            base = Path.home() / "Library" / "Application Support"
        else:
            base = Path(
                os.environ.get("XDG_DATA_HOME", Path.home() / ".local" / "share")
            )
        data_dir = base / app_name

    data_dir.mkdir(parents=True, exist_ok=True)
    return data_dir


RUNNING_PATH = get_runtime_output_path()
CWD_PATH = RUNNING_PATH
PROGRAM_PATH = get_program_path()
RESOURCE_PATH = get_resource_base_path()
WRITABLE_PATH = RUNNING_PATH
BASE_PATH = RESOURCE_PATH
SCRIPT_PATH = RUNNING_PATH


LOG_DIR = CWD_PATH / LOG_DIR_NAME

TASK_NAME = get_task_name()

TASK_LOG_DIR = LOG_DIR / TASK_NAME
TASK_LOG_DIR.mkdir(parents=True, exist_ok=True)


logger.remove()


def get_console_log_sink():
    """返回可用控制台日志 sink；PyInstaller --noconsole 下 sys.stderr 可能为 None。"""
    stderr = getattr(sys, "stderr", None)
    if stderr is not None and hasattr(stderr, "write"):
        return stderr
    stdout = getattr(sys, "stdout", None)
    if stdout is not None and hasattr(stdout, "write"):
        return stdout
    return None


CONSOLE_LOG_SINK = get_console_log_sink()
if CONSOLE_LOG_SINK is not None:
    logger.add(CONSOLE_LOG_SINK, level="INFO", format=SIMPLE_CONSOLE_FORMAT)

#: 全局文件日志 sink 是否使用 loguru enqueue（multiprocessing.Queue + POSIX 信号量）。
#: 主进程（GUI / API 服务）保持 True，日志行为与之前完全一致；任务子进程用 False，
#: 避免每次 spawn 都新建一套信号量并在 macOS 上累积到 ENOSPC（T16）。
TASK_FILE_LOG_ENQUEUE = not is_task_child_process()

#: 本进程实际的日志同步模式（import 期一次判定；测试/诊断可读）。
LOG_SYNC_MODE: bool = sync_log_mode_enabled()

#: 真正传给 loguru 的 enqueue：任务子进程或 CLI 同步模式都不排队。
#: 后者是 t29 的根因修复——browser CLI 不创建 multiprocessing.Queue，frozen 产物
#: 退出时就不会再去 waitpid 一个没被接管的 resource_tracker。
FILE_LOG_ENQUEUE: bool = TASK_FILE_LOG_ENQUEUE and not LOG_SYNC_MODE

logger.add(
    TASK_LOG_DIR / "{time:YYYY-MM-DD}.log",  # 🔧 动态文件名
    level="INFO",
    encoding="utf-8",
    format=DETAILED_FILE_FORMAT,
    rotation=LOG_ROTATION,
    retention=LOG_RETENTION,
    compression="zip",
    enqueue=FILE_LOG_ENQUEUE,
)
# logger.add(log_store, level="INFO")
logger.enable("httpx")
logging.getLogger("httpx").setLevel(logging.ERROR)
warnings.filterwarnings("ignore")
