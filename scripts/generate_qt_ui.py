"""Regenerate PySide6 code from Qt Designer .ui files.

Usage:
    uv run python scripts/generate_qt_ui.py

This keeps the editable UI source in ui/main_window.ui and writes the generated
Python module to ui/GUI.py. Do not put business logic in ui/GUI.py; wire signals,
default values and validators in libs/KunScan.py.
"""

from __future__ import annotations

import re
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from libs.logtools import logger  # noqa: E402

UI_FILE = ROOT / "ui" / "GUI.ui"
PY_FILE = ROOT / "ui" / "GUI_ui.py"

TOOLTIPS = {
    "uiModeComboBox": "切换高级/简易模式；高级保留全部参数，简易只显示常用配置。",
    "configStackedWidget": "高级和简易配置页。",
    "simpleUrlLineEdit": "简易模式目标地址，同步到目标地址。",
    "simpleProxyUrlLineEdit": "简易模式普通代理；普通代理任务按 WiFi 网络类型执行。",
    "simpleProxyUrl2LineEdit": "简易模式流量代理；流量任务使用第二代理并自动设置网络类型。",
    "simpleNoProxyCheckBox": "勾选后简易模式任务全部直连，不使用普通代理或流量代理。",
    "simpleScanRatioSlider": "拖动设置扫码比例：左侧为扫码 1-2 次，右侧自动补足为扫码 3-N 次。",
    "simpleScanRatioValueLabel": "显示当前扫码比例，两个比例自动相加为 1。",
    "simpleScanMultiMaxLineEdit": "扫码 3-N 次中的最大 N。",
    "simpleDwellRatioSlider": "拖动设置停留比例：左侧为停留 3-10 秒，右侧自动补足为停留 11-N 秒。",
    "simpleDwellRatioValueLabel": "显示当前停留比例，两个比例自动相加为 1。",
    "simpleDwellLongMaxLineEdit": "停留 11-N 秒中的最大 N。",
    "simpleDeviceRatioSlider": "拖动设置设备比例：左侧为安卓，右侧自动补足为苹果。",
    "simpleDeviceRatioValueLabel": "显示当前设备比例，两个比例自动相加为 1。",
    "simpleProxyRatioSlider": "拖动设置代理比例：左侧为流量代理并自动设置网络类型，右侧自动补足为普通代理/WiFi。",
    "simpleProxyRatioValueLabel": "显示当前代理比例，两个比例自动相加为 1。",
    "simpleTaskIntervalRatioSlider": "拖动设置任务间隔比例：左侧为最小任务间隔区间，右侧自动补足为最大任务间隔区间。",
    "simpleTaskIntervalRatioValueLabel": "显示当前任务间隔比例，两个比例自动相加为 1。",
    "simpleMinIntervalMinLineEdit": "最小任务间隔区间的起始秒数。",
    "simpleMinIntervalMaxLineEdit": "最小任务间隔区间的结束秒数。",
    "simpleMaxIntervalMinLineEdit": "最大任务间隔区间的起始秒数。",
    "simpleMaxIntervalMaxLineEdit": "最大任务间隔区间的结束秒数。",
    "simpleScanModeComboBox": "简易模式访问模式：QQ、微信、浏览器。",
    "simpleGameModeCheckBox": "简易模式专注模式。",
    "simpleTagLineEdit": "简易模式窗口标识。",
    "simpleTaskCountLineEdit": "简易模式执行数量。",
    "simpleAddTaskButton": "按简易模式配置添加任务。",
    "urlLineEdit": "需要访问的目标链接，支持 http/https。",
    "curlButton": "使用当前地址直接打开一次访问。",
    "proxyUrlLineEdit": "第一代理地址；未写协议时默认按 SOCKS5 处理，例如 127.0.0.1:1080。",
    "testButton": "检测第一代理是否可以连通当前目标地址。",
    "proxyUrl2LineEdit": "第二代理地址；勾选“使用第二代理”后任务会使用该代理。",
    "test2Button": "检测第二代理是否可以连通当前目标地址。",
    "scanLowLineEdit": "单个任务最少扫码/访问次数，只能输入数字。",
    "scanHighLineEdit": "单个任务最多扫码/访问次数，只能输入数字。",
    "lowRemainLineEdit": "页面最小停留时间，单位秒。",
    "highRemainLineEdit": "页面最大停留时间，单位秒。",
    "tagLineEdit": "窗口标识，用于区分不同任务窗口。",
    "scanOneQSlider": "扫码一次任务占比，0 到 100%。",
    "androidNumQSlider": "安卓设备 UA 占比，0 到 100%。",
    "lowTaskTimeLineEdit": "两个任务之间的最小间隔，单位秒。",
    "highTaskTimeLineEdit": "两个任务之间的最大间隔，单位秒。",
    "taskCountLineEdit": "本次添加的任务数量，只能输入数字。",
    "addTaskButton": "按当前配置添加任务到下方任务表格。",
    "scanModeComboBox": "选择访问模式：微信、浏览器或 QQ。",
    "autoWindowCheckBox": "自动排列新打开的浏览器窗口位置。",
    "randomCheckBox": "随机选择设备 UA 进行测试。",
    "chromeCheckBox": "勾选即使用系统 Chrome/Chromium，而不是默认 Firefox；勾选状态会写入 setting.ini，重启后保持。",
    "noEditWechatVerCheckBox": "不自动改写微信版本字段。",
    "netTypeCheckBox": "勾选表示网络类型按 WiFi 处理。",
    "noProxyCheckBox": "勾选后 Playwright 直连，不继承系统代理或环境变量代理。",
    "enNetTypeCheckBox": "自动设置网络类型相关字段。",
    "gameModeCheckBox": "专注/无头模式，打开后使用 headless 并启用无头伪装。",
    "proxySelectCheckBox": "任务使用代理地址_2。",
    "tableWidget": "任务列表，可右键操作任务。",
    "captchaCheckBox": "启用验证码自动处理。",
    "captchaRateQSlider": "自动验证码处理触发比例，0 到 100%。",
    "captchaReplyInputAbsorbCheckBox": "开启后 reply 类型验证码输入点击会吸附到页面可编辑输入框；默认关闭，避免验证码框加载前误吸附到聊天框。",
    "simulateClickCheckBox": "启用后页面停留时间达到 7 秒会先滑动到底部，再用 AI 视觉自动点击。",
    "recordAutomationCheckBox": "仅在测试访问时启用：白屏结束后保存页面 DOM、截图和候选规则草稿到 automation_recordings 目录，便于人工补充自动化规则。",
    "simulateClickRateQSlider": "自动点击触发比例，0 到 100%。",
    "openWrtCheckBox": "旧软路由功能开关；当前默认隐藏，保留兼容。",
    "openWrtIPLineEdit": "旧软路由 IP，当前默认不展示。",
    "openWrtTextLineEdit": "旧软路由策略备注，当前默认不展示。",
    "openWrtIDLineEdit": "旧软路由节点 ID，当前默认不展示。",
}

TOOLTIPS |= {
    # 方案 A 外壳（T3）：顶部状态条 / 左导航 / 页面栈 / 右侧抽屉
    "brandLabel": "当前品牌；启动参数 select=2 时显示备用品牌。",
    "apiStatusBadge": "API 服务状态；服务未启动时保持离线提示。",
    "devicePoolBadge": "设备池可用设备数量。",
    "queueBadge": "队列占用与并发上限。",
    "browserHintLabel": "内核选择提示：不勾选为默认 Firefox（auto），勾选为 Chrome（chromium）；ini 显式写 firefox 时界面不勾选，并在本提示标注。",
    "uiModeComboBox": "切换高级/简易模式；高级保留全部参数，简易只显示 6 个常用参数。",
    "topPreviewButton": "预演：只校验参数并给出摘要，不启动浏览器。",
    "topRunButton": "按当前参数添加任务并开始执行。",
    "uiNavList": "一级导航：运行台 / 任务 / 设备池 / 代理 / 日志 / 设置。",
    "uiPageStack": "页面容器：7 页，最后一页为 API 与 MCP。",
    "uiDetailDock": "任务详情抽屉：详情 / 事件 / 结果三个 tab。",
    "detailTabInfoButton": "查看当前任务的目标、进度、出口 IP 与 UA。",
    "detailTabEventsButton": "查看按 seq 去重后的事件流。",
    "detailTabResultButton": "查看任务结果与码字链接。",
    "detailCloseButton": "收起右侧详情抽屉。",
    "taskTableWidget": "任务概览表：任务 / 状态 / 进度 / 出口IP / UA / 停留。",
    "taskEmptyState": "还没有任务时的空状态提示。",
    "taskSummaryLabel": "任务总数与运行 / 成功 / 失败计数。",
    "runValidationLabel": "参数校验提示：命中必填、互斥或停留为 0 时阻止运行。",
    "allowTestModeCheckBox": "停留为 0 的测试任务必须显式允许测试模式。",
    "simpleMoreToggleButton": "展开比例分配与更多设置；默认收起保证首屏 6 个参数。",
    "openApiPageButton": "跳到 API 与 MCP 页面（第 7 页）。",
    "detailEventList": "事件流列表，按 seq 升序展示。",
    "detailResultView": "任务结果文本。",
    "limitsHintLabel": "队列与并发说明。",
}

ASSIGNMENT_RE = re.compile(r"^\s*self\.(\w+) = (Q\w+)\(")
CLASS_RE = re.compile(r"^class Ui_Widget\(object\):$")
SETUP_RETRANSLATE_RE = re.compile(r"^(\s*)self\.retranslateUi\(Widget\)$")
RETRANSLATE_RE = re.compile(r"^\s*def retranslateUi\(self, Widget\):$")


def _collect_widget_annotations(source: str) -> dict[str, str]:
    annotations: dict[str, str] = {}
    for line in source.splitlines():
        match = ASSIGNMENT_RE.match(line)
        if match:
            annotations[match.group(1)] = match.group(2)
    return annotations


def _annotation_block(annotations: dict[str, str]) -> str:
    lines = [
        f"    {name}: {class_name}" for name, class_name in sorted(annotations.items())
    ]
    return "\n".join(lines) + "\n"


def _tooltip_method() -> str:
    lines = [
        "    def _apply_generated_tooltips(self, Widget):",
        "        _translate = QCoreApplication.translate",
    ]
    for object_name, tooltip in sorted(TOOLTIPS.items()):
        lines.append(
            f'        self.{object_name}.setToolTip(_translate("Widget", {tooltip!r}, None))'
        )
    lines.append("")
    return "\n".join(lines)


def postprocess_generated_ui(path: Path) -> None:
    source = path.read_text(encoding="utf-8")
    annotations = _collect_widget_annotations(source)
    if not annotations:
        return

    if "# ruff: noqa: F401" not in source:
        source = source.replace(
            "# -*- coding: utf-8 -*-\n",
            "# -*- coding: utf-8 -*-\n# ruff: noqa: F401\n",
            1,
        )

    lines = source.splitlines()
    output: list[str] = []
    inserted_annotations = False
    inserted_tooltip_call = False
    inserted_tooltip_method = False

    for line in lines:
        output.append(line)
        if CLASS_RE.match(line) and not inserted_annotations:
            output.append(_annotation_block(annotations).rstrip("\n"))
            inserted_annotations = True
            continue
        match = SETUP_RETRANSLATE_RE.match(line)
        if match and not inserted_tooltip_call:
            output.append(f"{match.group(1)}self._apply_generated_tooltips(Widget)")
            inserted_tooltip_call = True
            continue
        if RETRANSLATE_RE.match(line) and not inserted_tooltip_method:
            output.insert(len(output) - 1, _tooltip_method().rstrip("\n"))
            inserted_tooltip_method = True

    path.write_text("\n".join(output) + "\n", encoding="utf-8")


def main() -> int:
    uic = shutil.which("pyside6-uic") or shutil.which("pyuic6")
    if not uic:
        logger.error(
            "pyside6-uic/pyuic6 not found. Install PySide6 tools in this env first."
        )
        return 1
    subprocess.run([uic, str(UI_FILE), "-o", str(PY_FILE)], check=True)
    postprocess_generated_ui(PY_FILE)
    legacy_py_file = ROOT / "ui" / "GUI.py"
    shutil.copyfile(PY_FILE, legacy_py_file)
    logger.info("generated {} and {} from {}", PY_FILE, legacy_py_file, UI_FILE)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
