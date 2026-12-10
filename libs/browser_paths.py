"""跨平台解析浏览器可执行文件路径——**兼容壳 + 回滚分派**（计划书 §4.4 / §8.2 / §10.2）。

3.0.0 起这里只做三件事：

1. **保留 2.9.0 的公开签名与语义**：resolve_chrome_path(platform_name=None) /
   resolve_firefox_path(base_path, platform_name=None) —— 「文件存在即返回」，
   找不到返回 None；launch_kwargs() 一行不动（驱动后端、OAuth、脚本都在用）。
2. **默认（auto）把探测委托给 libs.browser_provision.api.legacy_executable**：候选
   来源从三条硬编码路径扩到注册表 App Paths / Homebrew Cask / snap / flatpak /
   托管安装（<runtime>/browsers/）/ ini 自定义路径，同时保留 platform_name 注入
   （tests/test_browser_paths.py 靠它在 macOS 上跑 Windows/Linux 分支）。
3. **SCOPE_BROWSER_PROVISION=legacy 时改走 2.9.0 冻结表**：src 计划书 §10.2 / D8 的
   「一键回滚」。回滚分支不 import api（因此不读 manifest、不认 <runtime>/browsers/），
   直接调 libs.browser_provision.legacy.resolve_executable，行为与 2.9.0 逐字一致。

为什么默认分支不直接调用新入口 api.current_executable()：新入口要过八道闸门
（§4.3），而 2.9.0 的调用点（/healthz、引擎 R2 回退、OAuth）与既有测试按「路径存在」
判定（tests/test_browser_paths.py 里用 0 字节假文件断言命中）。闸门口径留给新入口。

既有测试的打桩点必须继续生效：browser_paths.os.path.exists 与
browser_paths.shutil.which 被 monkeypatch.setattr 换过，所以这里把**当前模块属性**
作为探针函数显式传给供给层/回滚层，而不是让它们自己 import os.path——否则测试与
本机行为会分叉。
"""

from __future__ import annotations

import os
import shutil

__all__ = ["launch_kwargs", "resolve_chrome_path", "resolve_firefox_path"]


def _legacy_mode() -> bool:
    """是否处于 SCOPE_BROWSER_PROVISION=legacy 回滚模式（延迟 import，零 IO）。"""
    from libs.browser_provision import legacy

    return legacy.legacy_mode_enabled()


def resolve_firefox_path(
    base_path: str | os.PathLike[str],
    platform_name: str | None = None,
    *,
    settings=None,
) -> str | None:
    """按系统动态返回 Firefox 可执行文件路径；不存在则返回 None。

    settings（可选，关键字-only）：libs.browser_settings.BrowserSettings。**缺省 None
    时行为逐字不变**（2.9.0 的「文件存在即返回」）；显式传入时改用设置感知的新入口
    api.current_executable（过闸门 + 按 browserSource 过滤 + 按 browserPinnedVersion
    钉版），供 headless 调用点按 ini 设置解析。回滚模式（legacy）忽略 settings——
    2.9.0 没有这两个设置项，回滚行为必须冻结。

    auto（默认）解析顺序（与 2.9.0 一致，见 browser_provision.api.LEGACY_SOURCE_ORDER）：
    显式路径（SCOPE_BROWSER_FIREFOX_PATH / 旧名 KUNKUN_FIREFOX_PATH）→ ini 自定义 →
    托管安装 → 随包遗留 <base>/firefox/... → Playwright 缓存。

    与 2.9.0 的唯一差别：auto 下**不再回退 shutil.which("firefox")**（§3.4：系统
    Firefox 不是 Playwright 构建，驱动不了）。回滚模式（legacy）必须与 2.9.0 一致，
    所以那条兜底在回滚分支里保留（见 browser_provision/legacy.py）。

    回滚分支（SCOPE_BROWSER_PROVISION=legacy）：**不 import api、不读 manifest、不认
    <runtime>/browsers/**，直接走 2.9.0 冻结表。
    """
    if _legacy_mode():
        from libs.browser_provision import legacy

        return legacy.resolve_executable(
            legacy.ENGINE_FIREFOX,
            base_path=base_path,
            platform_name=platform_name,
            exists=os.path.exists,
            which=shutil.which,
        )

    # 延迟 import：保持本模块 import 期零依赖（启动链路顶层 import 它）。
    from libs.browser_provision import api

    if settings is not None:
        return api.current_executable(
            api.ENGINE_FIREFOX,
            base_path=base_path,
            platform_name=platform_name,
            source=settings.source,
            pinned=settings.pinned_version or None,
        )

    return api.legacy_executable(
        api.ENGINE_FIREFOX,
        base_path=base_path,
        platform_name=platform_name,
        exists=os.path.exists,
        which=shutil.which,
    )


def resolve_chrome_path(platform_name: str | None = None, *, settings=None) -> str | None:
    """按系统动态返回 Chrome/Chromium/Edge 可执行文件路径；不存在则返回 None。

    settings（可选，关键字-only）：libs.browser_settings.BrowserSettings。缺省 None 时
    行为逐字不变；显式传入时改用设置感知的新入口 api.current_executable（按
    browserSource 过滤、按 browserPinnedVersion 钉版），回滚模式忽略 settings。

    auto（默认）解析顺序（与 2.9.0 一致）：显式路径（SCOPE_BROWSER_CHROME_PATH /
    旧名 KUNKUN_CHROME_PATH）→ ini 自定义 → 托管安装 → 系统安装（PATH / 注册表 /
    /Applications / Caskroom / snap / flatpak）→ Playwright 缓存。

    回滚分支（SCOPE_BROWSER_PROVISION=legacy）：只走 2.9.0 冻结表（环境变量 →
    which → 平台绝对路径 → Playwright 缓存），不读 manifest、不认 <runtime>/browsers/。
    """
    if _legacy_mode():
        from libs.browser_provision import legacy

        return legacy.resolve_executable(
            legacy.ENGINE_CHROMIUM,
            base_path=None,
            platform_name=platform_name,
            exists=os.path.exists,
            which=shutil.which,
        )

    from libs.browser_provision import api

    if settings is not None:
        return api.current_executable(
            api.ENGINE_CHROMIUM,
            platform_name=platform_name,
            source=settings.source,
            pinned=settings.pinned_version or None,
        )

    return api.legacy_executable(
        api.ENGINE_CHROMIUM,
        platform_name=platform_name,
        exists=os.path.exists,
        which=shutil.which,
    )


def launch_kwargs(executable_path: str | None, **kwargs):
    """构造 Playwright launch 参数；路径为空或不存在时不传 executable_path。"""
    launch_options = dict(kwargs)
    if executable_path and os.path.exists(executable_path):
        launch_options["executable_path"] = executable_path
    return launch_options
