import ast
from pathlib import Path

import pytest

from tools.pyinstaller_datas import (
    EXCLUDED_DATA_DIRS,
    PACKAGED_DATA_DIRS,
    PACKAGED_SINGLE_FILES,
    collect_packaged_datas,
)

#: 浏览器驱动后端只在 libs/browser_driver/__init__.py 的 BACKEND_TARGETS 里以字符串出现，
#: 由 importlib.import_module 延迟导入，因此两个打包入口都必须显式 hidden-import 收进包，
#: 否则打包产物 open_session() 才会抛 DriverError「后端未就绪」。
BACKEND_HIDDENIMPORTS = (
    "libs.browser_driver.nodriver_backend",
    "libs.browser_driver.playwright_backend",
)

#: nodriver 的 CDP 域按字符串在运行期取用（nodriver/core/util.py:cdp_get_module），
#: 子模块必须整包收集，不能只依赖 cdp/__init__.py 的 from . import (...) 静态分析。
NODRIVER_SUBMODULE_PACKAGES = ("nodriver.core", "nodriver.cdp")


def test_pyinstaller_datas_excludes_raw_device_decode_but_keeps_encoded():
    root = Path(__file__).resolve().parents[1]
    datas = collect_packaged_datas(root)
    sources = {source for source, _target in datas}

    assert "js/DeviceDataEncode.json" in sources
    assert "ui_web/index.html" in sources  # WebUI 静态资源必须进包
    assert "ui_web/app.css" in sources
    assert "js/DeviceDataDecode.json" not in sources
    assert not any(source.endswith("DeviceDataDecode.json") for source in sources)


def test_windows_build_uses_powershell_core_script_with_direct_pyinstaller_command():
    root = Path(__file__).resolve().parents[1]
    build_ps1 = root / "build.ps1"
    build_bat = root / "build.bat"
    pyinstaller_txt = root / "pyinstaller.txt"

    assert build_ps1.exists()
    assert not build_bat.exists()

    script = build_ps1.read_text(encoding="utf-8")
    docs = pyinstaller_txt.read_text(encoding="utf-8")

    assert "#requires -Version 7.0" in script
    assert "$PSVersionTable.PSEdition -ne 'Core'" in script
    assert "uv sync" in script
    assert ". .\\.venv\\Scripts\\Activate.ps1" in script
    assert "pyinstaller `" in script
    assert "uv run pyinstaller" not in script
    assert "kunkun.spec" not in script
    assert "--add-data=js/DeviceDataEncode.json:js" in script
    # Windows 包必须带 ui_web，否则打包版 /ui 会 404（T10 已知问题收口）
    assert "--add-data=ui_web:ui_web" in script
    assert "--collect-all chardet" in script
    assert '--hidden-import="0deeb2fec52624e647be__mypyc"' in script
    assert "--add-data=js/DeviceDataDecode.json:js" not in script
    assert "--add-data=js:js" not in script
    assert "--add-data=js;js" not in script
    assert "mainbo.py" in script

    device_script = (root / "build_device_manager.ps1").read_text(encoding="utf-8")
    device_shell_script = (root / "build_device_manager.sh").read_text(encoding="utf-8")
    assert "main_device_manager.py" in device_script
    assert "main_device_manager.py" in device_shell_script
    assert "--name scope-device-manager" in device_script
    assert "--name scope-device-manager" in device_shell_script
    assert ". .\\.venv\\Scripts\\Activate.ps1" in device_script
    assert "source .venv/bin/activate" in device_shell_script
    assert "uv run pyinstaller" not in device_script
    assert "uv run pyinstaller" not in device_shell_script
    assert "--add-data=js/DeviceDataDecode.json:js" in device_script
    assert "--add-data=js/DeviceDataDecode.json:js" in device_shell_script
    assert "--add-data=js/DeviceDataEncode.json:js" in device_script
    assert "--add-data=js/DeviceDataEncode.json:js" in device_shell_script

    assert "PowerShell Core 7" in docs
    assert "./build.ps1" in docs
    assert "uv run pyinstaller kunkun.spec" not in docs
    assert "激活 `.venv` 虚拟环境" in docs


def test_pyinstaller_spec_parses_as_python() -> None:
    """kunkun.spec 是给 PyInstaller 执行的 Python 源码，语法必须可解析。"""
    root = Path(__file__).resolve().parents[1]
    ast.parse((root / "kunkun.spec").read_text(encoding="utf-8"))


def _spec_exe_name(spec_text: str) -> str:
    """取 kunkun.spec 里 EXE(...) 的 name 常量（AST 解析，不靠裸 grep）。"""
    tree = ast.parse(spec_text)
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        for keyword in node.keywords:
            if keyword.arg != "name":
                continue
            value = keyword.value
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                return value.value
    raise AssertionError("kunkun.spec 里找不到 EXE(name='...') 常量")


def test_product_artifact_name_matches_build_script() -> None:
    """产物名只有一份来源：spec 的 name 与 build.ps1 的 --name 必须一致（品牌 SCOPE）。"""
    root = Path(__file__).resolve().parents[1]
    spec_text = (root / "kunkun.spec").read_text(encoding="utf-8")
    script = (root / "build.ps1").read_text(encoding="utf-8")

    name = _spec_exe_name(spec_text)
    assert name == "scope", f"kunkun.spec 的产物名应为 scope，实际 {name!r}"
    assert f"--name {name}" in script, f"build.ps1 的 --name 与 spec 不一致：{name!r}"
    # 图标已换成「纸白 Paper」，改名不得顺手换图标（img/ 不在本轮改名前）
    assert "img/logo.ico" in spec_text, "kunkun.spec 的图标应仍是 img/logo.ico"


def test_pyinstaller_spec_and_windows_build_collect_nodriver_and_lazy_backends() -> None:
    """spec 与 build.ps1 都要收 nodriver 子模块与两个延迟导入的驱动后端（契约一致性）。"""
    root = Path(__file__).resolve().parents[1]
    spec = (root / "kunkun.spec").read_text(encoding="utf-8")
    script = (root / "build.ps1").read_text(encoding="utf-8")

    for module in BACKEND_HIDDENIMPORTS:
        assert f"'{module}'" in spec, f"kunkun.spec 未收延迟导入的驱动后端：{module}"
        assert f'--hidden-import="{module}"' in script, (
            f"build.ps1 未收延迟导入的驱动后端：{module}"
        )

    for package in NODRIVER_SUBMODULE_PACKAGES:
        assert f"collect_submodules('{package}')" in spec, (
            f"kunkun.spec 未整包收集 {package} 子模块"
        )
        assert f"--collect-submodules {package}" in script, (
            f"build.ps1 未整包收集 {package} 子模块"
        )

    # nodriver 无非 .py 数据文件，datas 里不应出现 nodriver（出现说明有人误加资源收集）
    assert "collect_data_files('nodriver')" not in spec


# ================================================================ 浏览器剥离与 lock 表随包（§9.1 / T12）


def test_packaged_data_dirs_do_not_include_bundled_firefox():
    """发行物不内置浏览器（§9.1 / D1 / AC-1）：清单里不能再有 firefox。"""
    assert "firefox" not in PACKAGED_DATA_DIRS
    assert "firefox" in EXCLUDED_DATA_DIRS
    # ui_web 等既有资源不能被顺手删掉（T10 的 /ui 回归）
    for name in ("ui", "ui_web", "img", "js"):
        assert name in PACKAGED_DATA_DIRS


def test_collect_packaged_datas_never_ships_firefox(tmp_path):
    """即使源码树里还留着 `firefox/`，datas 也一个文件都不收（dist 内命中数 = 0）。"""
    root = tmp_path / "project"
    (root / "ui_web").mkdir(parents=True)
    (root / "ui_web" / "index.html").write_text("<html></html>", encoding="utf-8")
    bundled = root / "firefox" / "browser"
    bundled.mkdir(parents=True)
    (root / "firefox" / "firefox.exe").write_bytes(b"MZ")
    (bundled / "omni.ja").write_bytes(b"x")

    sources = [source for source, _target in collect_packaged_datas(root)]

    assert "ui_web/index.html" in sources
    assert not any(source.startswith("firefox/") for source in sources)
    assert not any("firefox" in Path(source).parts for source in sources)


def test_collect_packaged_datas_ships_browsers_lock_table(tmp_path):
    """版本矩阵表必须随包（T12 补强①）：缺了它打包版 install 永远 lock_missing。"""
    root = tmp_path / "project"
    lock_table = root / "libs" / "browser_provision" / "browsers.lock.json"
    lock_table.parent.mkdir(parents=True)
    lock_table.write_text('{"schema_version": 1, "entries": []}', encoding="utf-8")
    (root / "ui").mkdir()
    (root / "ui" / "main.ui").write_text("", encoding="utf-8")

    datas = collect_packaged_datas(root)

    assert (
        "libs/browser_provision/browsers.lock.json",
        "libs/browser_provision",
    ) in datas


def test_packaged_lock_table_path_matches_runtime_lookup():
    """打包目标目录与 `lock.resolve_table()` 的查找路径不得漂移。"""
    from libs.browser_provision import lock

    declared = dict(PACKAGED_SINGLE_FILES)
    relative = "libs/browser_provision/browsers.lock.json"
    assert relative in declared
    assert declared[relative] == "libs/browser_provision"
    assert Path(*lock.TABLE_RELATIVE_PATH) == Path(relative)
    assert Path(declared[relative]).parts == lock.TABLE_RELATIVE_PATH[:-1]


def test_repo_lock_table_is_packaged_once_it_lands():
    """真实仓库里已经有 lock 表时，它必须出现在 datas（T5 入库后自动生效）。"""
    root = Path(__file__).resolve().parents[1]
    relative = "libs/browser_provision/browsers.lock.json"
    if not (root / relative).is_file():
        pytest.skip("browsers.lock.json 尚未入库（T5 生成器 / 首次入库未完成）")
    sources = {source for source, _target in collect_packaged_datas(root)}
    assert relative in sources


def test_windows_build_strips_firefox_and_ships_lock_table():
    """build.ps1：删 firefox 那一行，ui_web/js/img 三行不动，补上 lock 表。"""
    root = Path(__file__).resolve().parents[1]
    script = (root / "build.ps1").read_text(encoding="utf-8")

    assert script.count("--add-data=firefox") == 0
    assert "--add-data=firefox:firefox" not in script
    assert (
        "--add-data=libs/browser_provision/browsers.lock.json:libs/browser_provision"
        in script
    )
    for line in (
        "--add-data=ui:ui",
        "--add-data=ui_web:ui_web",
        "--add-data=img:img",
        "--add-data=js/DeviceDataEncode.json:js",
    ):
        assert line in script


def test_pyinstaller_spec_documents_browser_stripping():
    """kunkun.spec 走 helper 自动生效，但必须留下「浏览器不进包」的注释（§9.1）。"""
    root = Path(__file__).resolve().parents[1]
    spec = (root / "kunkun.spec").read_text(encoding="utf-8")

    assert "collect_packaged_datas()" in spec
    assert "浏览器不进包" in spec
    assert "browsers.lock.json" in spec
    # 清单只有一处来源：tools/pyinstaller_datas.py（spec 里不得自己再列一份）
    assert "PACKAGED_DATA_DIRS =" not in spec
    assert "add-data" not in spec

