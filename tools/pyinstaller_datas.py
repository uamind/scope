"""PyInstaller data-file helpers for KunKun packaging."""

from __future__ import annotations

from pathlib import Path

EXCLUDED_DATA_FILE_NAMES = {"DeviceDataDecode.json"}

#: 随发行物分发的只读资源目录（相对项目根）。
#: ui_web 是 WebUI（/ui）的静态资源：api_service.main.resolve_ui_web_dir() 会先找
#: RESOURCE_PATH/ui_web（PyInstaller onefile 的 sys._MEIPASS、onedir 的 _internal、
#: macOS .app/Contents/Resources），所以它必须与 ui/、js/ 一起进 datas，
#: 否则打包产物里的 /ui 只会告警「目录缺失」并退化成 404。
#:
#: **浏览器不进包**（计划书 §9.1 / D1 / AC-1）：`firefox/` 已从本清单移除。
#: 那 308MB 的 Windows 构建只作为老用户的 legacy 目录被探测（§10.1），不再随发行物；
#: 运行期由 `libs/browser_provision` 探测本机浏览器，或让用户在首次启动向导里
#: 一键下载到 `<运行期目录>/browsers/`。
PACKAGED_DATA_DIRS = ("ui", "ui_web", "img", "js")

#: 计划书 §9.1 / T12：**必须随包的单文件**，形式 `(项目相对路径, 包内目标目录)`。
#:
#: `browsers.lock.json` 是版本矩阵表（URL / 大小 / sha256 / exe 相对路径全部构建期
#: 固化，附录 B.2）。`libs/browser_provision/lock.resolve_table()` 按
#: 「运行期覆盖 → 打包资源 `<resource>/libs/browser_provision/browsers.lock.json`
#: → 源码树」三处定位，缺了它打包版永远 `lock_missing`、应用内安装永远不可用。
#: 因此「剥离 firefox」与「随包 lock 表」必须同批：只做前者 = 既没内置也下不了。
PACKAGED_SINGLE_FILES: tuple[tuple[str, str], ...] = (
    ("libs/browser_provision/browsers.lock.json", "libs/browser_provision"),
)

#: 永不进包的目录名（负向清单，测试与 review 对照 §9.1）。
#: 命中任意路径段即跳过：即使源码树里还留着 `firefox/`（老仓/开发机），
#: `collect_packaged_datas()` 也不会让一个字节进 `dist`。
EXCLUDED_DATA_DIRS = ("firefox",)


def _is_excluded(relative_path: Path) -> bool:
    """路径里出现被排除的目录名就跳过（按路径段比较，不做子串匹配）。"""
    return any(part in EXCLUDED_DATA_DIRS for part in relative_path.parts)


def collect_packaged_datas(project_root: str | Path = ".") -> list[tuple[str, str]]:
    """Return data files that are safe to include in PyInstaller bundles.

    Keep js/DeviceDataEncode.json and other runtime resources, but never package
    js/DeviceDataDecode.json because it is the raw/debug device database.

    两来源（顺序稳定，便于测试与 review 对照）：

    1. `PACKAGED_DATA_DIRS` 下的目录树（递归；排除 `EXCLUDED_DATA_FILE_NAMES`
       与 `EXCLUDED_DATA_DIRS`）；
    2. `PACKAGED_SINGLE_FILES` 里的单文件（例如版本矩阵表 `browsers.lock.json`），
       文件尚未入库时静默跳过——**打包不因缺表而崩**，但缺表的发行物会被
       `tests/test_packaging_datas.py` 与发版检查拦下（install 会 `lock_missing`）。
    """
    root = Path(project_root)
    datas: list[tuple[str, str]] = []

    for directory_name in PACKAGED_DATA_DIRS:
        if directory_name in EXCLUDED_DATA_DIRS:
            continue
        directory = root / directory_name
        if not directory.exists():
            continue
        for path in sorted(directory.rglob("*")):
            if not path.is_file():
                continue
            if path.name in EXCLUDED_DATA_FILE_NAMES:
                continue
            relative_path = path.relative_to(root)
            if _is_excluded(relative_path):
                continue
            target_dir = str(relative_path.parent)
            datas.append((str(relative_path), target_dir))

    for relative_name, target_dir in PACKAGED_SINGLE_FILES:
        relative_path = Path(relative_name)
        if _is_excluded(relative_path):
            continue
        path = root / relative_path
        if not path.is_file():
            continue
        if path.name in EXCLUDED_DATA_FILE_NAMES:
            continue
        # 源路径统一用 POSIX 写法（跨平台稳定，PyInstaller 在 Windows 上也接受 /）。
        datas.append((relative_name, target_dir))

    return datas
