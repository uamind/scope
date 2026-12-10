"""SCOPE app_control GUI 登录测试入口。

目标场景是打包后的 PySide 程序：启动后先弹出登录窗口，登录通过
Nexora app_control 后再进入 SCOPE 主界面。

支持两种登录方式：
1. 卡密登录：调用 /api/app_control/login/license
2. 账号密码登录：调用 /api/app_control/login/password

登录 GUI 只暴露用户凭证输入；服务器地址、产品代码和设备标识均由程序内部配置。
"""

from __future__ import annotations

import argparse
import asyncio
import multiprocessing
import os
import platform
import socket
import sys
import uuid
from dataclasses import dataclass
from typing import Any

import httpx
from PySide6.QtCore import QThread, Signal
from PySide6.QtGui import QIcon
from PySide6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QFormLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMessageBox,
    QPushButton,
    QVBoxLayout,
    QWidget,
)

from config.configs import APP_ALTERNATE_NAME_ZH, APP_NAME_ZH, APP_VERSION
from libs import KunScan
from libs.logtools import CWD_PATH, PROGRAM_PATH, RESOURCE_PATH, WRITABLE_PATH, logger
from libs.theme_manager import install_theme_manager

APP_CONTROL_API_PREFIX = "/api/app_control"
DEFAULT_APP_CODE = "kunkun"
DEFAULT_SERVER_URL = "http://127.0.0.1:8000"
DEFAULT_TIMEOUT_SECONDS = 15.0


class AppControlLoginError(RuntimeError):
    """app_control 登录失败。"""


@dataclass(slots=True)
class AppControlLoginConfig:
    """app_control 登录配置。"""

    server_url: str
    app_code: str
    login_mode: str
    license_key: str
    username: str
    password: str
    device_id: str
    timeout: float


class AppControlLoginWorker(QThread):
    """在后台线程执行 app_control 登录，避免冻结登录窗口。"""

    success = Signal(dict)
    failure = Signal(str)

    def __init__(self, config: AppControlLoginConfig, parent: QWidget | None = None):
        super().__init__(parent)
        self.config = config

    def run(self) -> None:
        """执行异步登录。"""
        try:
            data = asyncio.run(login_app_control(self.config))
        except Exception as exc:  # noqa: BLE001 - 需要把所有后台异常转成 GUI 提示
            self.failure.emit(str(exc))
            return
        self.success.emit(data)


class AppControlLoginDialog(QDialog):
    """app_control 登录弹窗。"""

    def __init__(
        self,
        defaults: AppControlLoginConfig,
        select: int,
        parent: QWidget | None = None,
    ):
        super().__init__(parent)
        self.defaults = defaults
        self.select = select
        self.login_data: dict[str, Any] | None = None
        self.worker: AppControlLoginWorker | None = None

        self.setWindowTitle("SCOPE 登录")
        self.setMinimumWidth(420)
        icon = get_window_icon(select)
        if icon:
            self.setWindowIcon(QIcon(icon))

        self.loginModeComboBox = QComboBox()
        self.loginModeComboBox.addItem("卡密登录", "license")
        self.loginModeComboBox.addItem("账号密码登录", "password")
        mode_index = self.loginModeComboBox.findData(defaults.login_mode)
        self.loginModeComboBox.setCurrentIndex(max(0, mode_index))

        self.licenseKeyLineEdit = QLineEdit(defaults.license_key)
        self.licenseKeyLineEdit.setPlaceholderText("请输入卡密")
        self.licenseKeyLineEdit.setEchoMode(QLineEdit.EchoMode.Password)

        self.usernameLineEdit = QLineEdit(defaults.username)
        self.usernameLineEdit.setPlaceholderText("请输入账号")

        self.passwordLineEdit = QLineEdit(defaults.password)
        self.passwordLineEdit.setPlaceholderText("请输入密码")
        self.passwordLineEdit.setEchoMode(QLineEdit.EchoMode.Password)

        self.statusLabel = QLabel("请输入登录信息")
        self.statusLabel.setWordWrap(True)

        self.loginButton = QPushButton("登录并启动")
        self.cancelButton = QPushButton("退出")

        form = QFormLayout()
        form.addRow("登录方式", self.loginModeComboBox)
        form.addRow("卡密", self.licenseKeyLineEdit)
        form.addRow("账号", self.usernameLineEdit)
        form.addRow("密码", self.passwordLineEdit)

        button_layout = QHBoxLayout()
        button_layout.addStretch(1)
        button_layout.addWidget(self.cancelButton)
        button_layout.addWidget(self.loginButton)

        layout = QVBoxLayout(self)
        layout.addLayout(form)
        layout.addWidget(self.statusLabel)
        layout.addLayout(button_layout)

        self.loginModeComboBox.currentIndexChanged.connect(self.refresh_login_mode)
        self.loginButton.clicked.connect(self.start_login)
        self.cancelButton.clicked.connect(self.reject)
        self.refresh_login_mode()

    def refresh_login_mode(self) -> None:
        """根据登录方式切换输入控件状态。"""
        mode = self.current_login_mode()
        license_mode = mode == "license"
        self.licenseKeyLineEdit.setEnabled(license_mode)
        self.usernameLineEdit.setEnabled(not license_mode)
        self.passwordLineEdit.setEnabled(not license_mode)

    def current_login_mode(self) -> str:
        """返回当前选择的登录方式。"""
        return str(self.loginModeComboBox.currentData())

    def collect_config(self) -> AppControlLoginConfig:
        """从 GUI 收集登录配置。"""
        return AppControlLoginConfig(
            server_url=self.defaults.server_url,
            app_code=self.defaults.app_code,
            login_mode=self.current_login_mode(),
            license_key=self.licenseKeyLineEdit.text().strip(),
            username=self.usernameLineEdit.text().strip(),
            password=self.passwordLineEdit.text().strip(),
            device_id=self.defaults.device_id,
            timeout=self.defaults.timeout,
        )

    def validate_config(self, config: AppControlLoginConfig) -> str | None:
        """校验 GUI 登录输入，返回错误文本。"""
        if not config.server_url:
            return "登录服务未配置，请联系管理员"
        if config.login_mode == "license" and not config.license_key:
            return "请输入卡密"
        if config.login_mode == "password" and (
            not config.username or not config.password
        ):
            return "请输入账号和密码"
        return None

    def set_inputs_enabled(self, enabled: bool) -> None:
        """启用/禁用登录输入。"""
        for widget in (
            self.loginModeComboBox,
            self.licenseKeyLineEdit,
            self.usernameLineEdit,
            self.passwordLineEdit,
            self.loginButton,
            self.cancelButton,
        ):
            widget.setEnabled(enabled)
        if enabled:
            self.refresh_login_mode()

    def start_login(self) -> None:
        """点击登录后开始后台认证。"""
        config = self.collect_config()
        error_message = self.validate_config(config)
        if error_message:
            QMessageBox.warning(self, "登录信息不完整", error_message)
            return

        self.set_inputs_enabled(False)
        self.statusLabel.setText("正在连接 app_control，请稍候...")
        self.worker = AppControlLoginWorker(config, self)
        self.worker.success.connect(self.on_login_success)
        self.worker.failure.connect(self.on_login_failure)
        self.worker.finished.connect(self.worker.deleteLater)
        self.worker.start()

    def on_login_success(self, data: dict) -> None:
        """登录成功，关闭弹窗并进入主程序。"""
        self.login_data = data
        self.statusLabel.setText("登录成功，正在启动 SCOPE...")
        logger.info(
            "app_control 登录成功: token_type={} expires_in_hours={}",
            data.get("token_type", "bearer"),
            data.get("expires_in_hours", ""),
        )
        self.accept()

    def on_login_failure(self, message: str) -> None:
        """登录失败，恢复输入并提示错误。"""
        self.set_inputs_enabled(True)
        self.statusLabel.setText("登录失败，请检查信息后重试")
        QMessageBox.critical(self, "登录失败", message)


def log_runtime_paths_once() -> None:
    """只在主进程打印一次路径，避免 macOS 打包 multiprocessing 子进程重复刷屏。"""
    process_name = multiprocessing.current_process().name
    if process_name != "MainProcess":
        return
    logger.info("CWD_PATH: {}", CWD_PATH)
    logger.info("PROGRAM_PATH: {}", PROGRAM_PATH)
    logger.info("RESOURCE_PATH: {}", RESOURCE_PATH)
    logger.info("WRITABLE_PATH: {}", WRITABLE_PATH)


def get_device_id() -> str:
    """生成与 Nexora app_control SDK 兼容的稳定设备 ID。"""
    mac = uuid.getnode()
    hostname = socket.gethostname()
    raw = f"{mac}-{hostname}"
    return uuid.uuid5(uuid.NAMESPACE_DNS, raw).hex[:16].upper()


def get_os_info() -> str:
    """获取当前系统信息，随登录请求上报给 app_control。"""
    return f"{platform.system()} {platform.release()} ({platform.machine()})"


def env_or_empty(name: str) -> str:
    """读取环境变量并清理空白。"""
    return os.getenv(name, "").strip()


def build_parser() -> argparse.ArgumentParser:
    """构建 app_control GUI 测试入口命令行参数。"""
    parser = argparse.ArgumentParser(description="SCOPE app_control GUI 登录测试入口")
    parser.add_argument(
        "--select",
        type=int,
        choices=(1, 2),
        default=int(env_or_empty("KUNKUN_MAIN_SELECT") or "1"),
        help="KunScan 原入口选择：1=巡界，2=然专用；默认 1",
    )
    parser.add_argument(
        "--login-mode",
        choices=("license", "password"),
        default=env_or_empty("KUNKUN_LOGIN_MODE") or "license",
        help="登录窗口默认方式：license=卡密，password=账号密码",
    )
    parser.add_argument(
        "--license-key",
        default=env_or_empty("KUNKUN_LICENSE_KEY"),
        help="登录窗口卡密默认值，也可用 KUNKUN_LICENSE_KEY",
    )
    parser.add_argument(
        "--username",
        default=env_or_empty("KUNKUN_USERNAME"),
        help="登录窗口账号默认值，也可用 KUNKUN_USERNAME",
    )
    parser.add_argument(
        "--password",
        default=env_or_empty("KUNKUN_PASSWORD"),
        help="登录窗口密码默认值，也可用 KUNKUN_PASSWORD",
    )

    parser.add_argument(
        "--timeout",
        type=float,
        default=float(
            env_or_empty("KUNKUN_APP_CONTROL_TIMEOUT") or DEFAULT_TIMEOUT_SECONDS
        ),
        help=f"请求超时时间，默认 {DEFAULT_TIMEOUT_SECONDS}s",
    )
    parser.add_argument(
        "--smoke-login-dialog",
        action="store_true",
        help="仅实例化登录窗口后退出，供 offscreen 冒烟测试使用",
    )
    parser.add_argument(
        "--internal-server-url",
        default=env_or_empty("KUNKUN_APP_CONTROL_URL") or DEFAULT_SERVER_URL,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--internal-app-code",
        default=env_or_empty("KUNKUN_APP_CODE") or DEFAULT_APP_CODE,
        help=argparse.SUPPRESS,
    )
    return parser


def defaults_from_args(args: argparse.Namespace) -> AppControlLoginConfig:
    """把命令行/环境变量转换为登录窗口默认值。"""
    return AppControlLoginConfig(
        server_url=args.internal_server_url,
        app_code=args.internal_app_code,
        login_mode=args.login_mode,
        license_key=args.license_key,
        username=args.username,
        password=args.password,
        device_id=get_device_id(),
        timeout=args.timeout,
    )


def parse_response_error(body: dict[str, Any], status_code: int, raw_text: str) -> str:
    """从 Nexora 标准响应中提取可读错误信息。"""
    message = body.get("message") or body.get("detail") or raw_text or "未知错误"
    err_code = body.get("err_code")
    code = body.get("code")
    suffix_parts = []
    if code not in (None, 0):
        suffix_parts.append(f"code={code}")
    if err_code:
        suffix_parts.append(f"err_code={err_code}")
    suffix_parts.append(f"http={status_code}")
    return f"{message} ({', '.join(suffix_parts)})"


async def login_app_control(config: AppControlLoginConfig) -> dict[str, Any]:
    """调用 Nexora app_control 登录接口，成功时返回 token 数据。"""
    server_url = config.server_url.rstrip("/")
    common_payload = {
        "app_code": config.app_code,
        "device_id": config.device_id,
        "hostname": socket.gethostname(),
        "os_info": get_os_info(),
        "app_version": APP_VERSION,
    }

    if config.login_mode == "license":
        endpoint = f"{APP_CONTROL_API_PREFIX}/login/license"
        payload = {**common_payload, "license_key": config.license_key}
    else:
        endpoint = f"{APP_CONTROL_API_PREFIX}/login/password"
        payload = {
            **common_payload,
            "username": config.username,
            "password": config.password,
        }

    try:
        async with httpx.AsyncClient(
            base_url=server_url, timeout=config.timeout
        ) as client:
            logger.info(
                "正在连接 app_control: mode={}",
                config.login_mode,
            )
            response = await client.post(endpoint, json=payload)
    except httpx.RequestError as exc:
        raise AppControlLoginError(f"无法连接 app_control 服务: {exc}") from exc

    try:
        body = response.json()
    except ValueError as exc:
        raise AppControlLoginError(
            f"app_control 返回非 JSON 响应: http={response.status_code} body={response.text[:300]}"
        ) from exc

    if response.status_code != 200 or body.get("code", 0) != 0:
        raise AppControlLoginError(
            parse_response_error(body, response.status_code, response.text)
        )

    data = body.get("data")
    if not isinstance(data, dict) or not data.get("access_token"):
        raise AppControlLoginError(f"app_control 登录响应缺少 access_token: {body}")
    return data


def get_window_icon(select: int) -> str:
    """根据原入口选择返回窗口图标路径。"""
    if select == 2:
        return os.path.join(KunScan.PATH, "img/logo2.ico")
    return os.path.join(KunScan.PATH, "img/logo.ico")


def configure_main_widget(widget: KunScan.Widget, select: int) -> None:
    """复用 KunScan.is_admin 中的主窗口标题、token、图标配置。"""
    title = f"{APP_NAME_ZH} V{KunScan.VERSION}"
    token = os.environ.get("IP138_TOKEN", "")  # 开源版不内置 token
    icon = get_window_icon(select)
    if select == 2:
        title = f"{APP_ALTERNATE_NAME_ZH}V{KunScan.VERSION}"
        token = os.environ.get("IP138_TOKEN_ALT", "")  # 开源版不内置 token

    widget.ui.token = token
    widget.ui.icon = icon
    widget.setWindowTitle(title)
    widget.setWindowIcon(QIcon(icon))


def run_gui(args: argparse.Namespace) -> int:
    """启动登录 GUI，登录成功后进入 SCOPE 主窗口。"""
    app = QApplication(sys.argv)
    defaults = defaults_from_args(args)
    login_dialog = AppControlLoginDialog(defaults, args.select)

    if args.smoke_login_dialog:
        logger.info("app_control 登录窗口冒烟测试通过")
        login_dialog.close()
        app.quit()
        return 0

    if login_dialog.exec() != QDialog.DialogCode.Accepted:
        logger.info("用户取消 app_control 登录")
        return 1

    widget = KunScan.Widget()
    KunScan.load_stylesheet(app, widget)
    configure_main_widget(widget, args.select)
    install_theme_manager(app, KunScan.PATH, widget, logger)
    widget.show()
    app.aboutToQuit.connect(widget.ui.stopAllWorkers)
    return app.exec()


def main() -> None:
    """显示 app_control 登录窗口，认证成功后启动 SCOPE。"""
    multiprocessing.freeze_support()
    parser = build_parser()
    args = parser.parse_args()
    log_runtime_paths_once()
    sys.exit(run_gui(args))


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        logger.warning("用户取消启动")
        sys.exit(130)
