# -*- mode: python ; coding: utf-8 -*-
import sys
from pathlib import Path

from PyInstaller.utils.hooks import collect_all, collect_submodules

# PyInstaller 执行 spec 时不会把项目根加入 sys.path（也不注入 __file__），
# 这里用 spec 命名空间自带的 SPECPATH 补上，否则下面的 tools.pyinstaller_datas
# 与本项目模块（api_service / libs）都会 ModuleNotFoundError。
PROJECT_ROOT = Path(SPECPATH).resolve()  # SPECPATH 由 PyInstaller 注入
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from tools.pyinstaller_datas import collect_packaged_datas  # noqa: E402

# datas 由 helper 统一收集（ui/、ui_web/、img/、js/ + 单文件 lock 表）。
# ui_web 是 WebUI（/ui）的静态资源，打包后由 api_service.main.resolve_ui_web_dir()
# 从 RESOURCE_PATH/ui_web 解析，缺了它 --api-serve 只会告警并让 /ui 退化成 404。
#
# **浏览器不进包**（计划书 §9.1 / D1 / AC-1）：`firefox/` 已从 PACKAGED_DATA_DIRS
# 移除，发行物不再携带那 308MB 的 Windows 构建；运行期由 libs/browser_provision
# 探测本机浏览器，或让用户在首次启动向导里一键下载到 `<运行期目录>/browsers/`。
# 唯一必须随包的浏览器相关文件是版本矩阵表
# `libs/browser_provision/browsers.lock.json`（PACKAGED_SINGLE_FILES，落
# `_MEIPASS/libs/browser_provision/`）：缺了它打包版 install 永远 lock_missing。
datas = collect_packaged_datas()
binaries = []

# uvicorn 的 loops / protocols / lifespan 是按配置字符串在运行期动态导入的
# （uvicorn.config 用 import_from_string），PyInstaller 静态分析看不到，
# 不显式声明的话 `main.py --api-serve` 在打包产物里会因 ImportError 起不来。
uvicorn_hiddenimports = [
    'uvicorn.loops.auto',
    'uvicorn.loops.asyncio',
    'uvicorn.protocols.http.auto',
    'uvicorn.protocols.http.h11_impl',
    'uvicorn.protocols.websockets.auto',
    'uvicorn.protocols.websockets.websockets_impl',
    'uvicorn.lifespan.on',
    'uvicorn.lifespan.off',
]

# API 服务与 MCP 入口同理由命令行/模块名字符串分发，同样不被静态分析覆盖：
# api_service.mcp_server（stdio MCP Server）与 api_service.tools（工具定义）
# 必须显式收进包，才能用打包产物起服务与挂载 MCP 客户端。
api_hiddenimports = [
    'api_service',
    'api_service.main',
    'api_service.run',
    'api_service.runner_worker',
    'api_service.mcp_server',
    'api_service.tools',
]

# 浏览器驱动后端是按「字符串 -> 模块名」延迟导入的（libs/browser_driver/__init__.py
# 里的 BACKEND_TARGETS + importlib.import_module），PyInstaller 的静态分析看不到这两个
# 模块。缺了它们，打包产物在 open_session() 时会抛 DriverError「后端未就绪：无法导入」，
# 也就是 GUI 一开任务就起不来浏览器。nodriver 是 Chromium 主路径，playwright 是 Firefox
# 内核与 KUNKUN_BROWSER_DRIVER=playwright 回滚通道，两个都必须收进包。
browser_driver_hiddenimports = [
    'libs.browser_driver.nodriver_backend',
    'libs.browser_driver.playwright_backend',
]

# nodriver 的 CDP 域还有一层运行期取用（nodriver/core/util.py:cdp_get_module 先
# getattr(cdp, domain)，回落 importlib.import_module(domain)），而 nodriver/cdp/__init__.py
# 的 from . import (...) 由上游生成器维护。这里用 collect_submodules 把 core.* 与 cdp.*
# 全部显式收进包，避免上游调整生成结果后打包产物在运行期 ModuleNotFoundError。
# nodriver 无非 .py 数据文件，因此不需要 collect_data_files。
nodriver_hiddenimports = [
    'nodriver',
    'nodriver.core',
    'nodriver.cdp',
    *collect_submodules('nodriver.core'),
    *collect_submodules('nodriver.cdp'),
]

hiddenimports = [
    '0deeb2fec52624e647be__mypyc',
    *uvicorn_hiddenimports,
    *api_hiddenimports,
    *browser_driver_hiddenimports,
    *nodriver_hiddenimports,
]
tmp_ret = collect_all('chardet')
datas += tmp_ret[0]
binaries += tmp_ret[1]
hiddenimports += tmp_ret[2]


a = Analysis(
    ['mainbo.py'],
    pathex=[str(PROJECT_ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='scope',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=['img/logo.ico'],
)
