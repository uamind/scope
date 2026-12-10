"""浏览器驱动统一错误语义（计划书 §3.3 / Task 1）。

DriverError 是 libs/browser_driver 对外的唯一异常类型：无论 Playwright 后端还是
nodriver 后端，启动失败、导航失败、脚本执行失败、截图失败、能力不支持，都抛同一
个类型，业务层只需捕获 DriverError，不必认识各自 SDK 的异常。

与引擎错误码的衔接（libs.kunkun_engine.errors.ErrCode）：

- launch → BROWSER_LAUNCH_FAILED（502，可重试）；
- 其余（navigate / evaluate / screenshot / wait / unsupported / closed）→
  INTERNAL_ERROR（500）。

设计约束（沿用引擎包铁律）：本模块顶层只依赖标准库；到引擎错误码的 import 放在
to_engine_error() 内部，既避免驱动层反向耦合引擎包，也保证无 pydantic / 无浏览器
SDK 的进程能直接 import 本模块。
"""

from __future__ import annotations

from enum import Enum
from typing import TYPE_CHECKING, Final

if TYPE_CHECKING:  # pragma: no cover - 仅类型检查期需要
    from libs.kunkun_engine.errors import TaskError

__all__ = [
    "DEFAULT_ENGINE_ERR_CODE",
    "ENGINE_ERR_CODE_BY_KIND",
    "DriverError",
    "DriverErrorKind",
    "engine_err_code_name",
]


class DriverErrorKind(str, Enum):
    """驱动错误分类；与计划书 §3.3「统一 launch/navigation/extract 失败语义」对齐。"""

    LAUNCH = "launch"
    NAVIGATE = "navigate"
    EVALUATE = "evaluate"
    SCREENSHOT = "screenshot"
    WAIT = "wait"
    UNSUPPORTED = "unsupported"
    CLOSED = "closed"


#: 未单独映射的错误类别统一落到 INTERNAL_ERROR。
DEFAULT_ENGINE_ERR_CODE: Final = "internal_error"

#: DriverErrorKind -> ErrCode 的稳定字符串值（不 import 引擎包，纯字符串映射）。
ENGINE_ERR_CODE_BY_KIND: Final[dict[DriverErrorKind, str]] = {
    DriverErrorKind.LAUNCH: "browser_launch_failed",
}


def engine_err_code_name(kind: str | DriverErrorKind) -> str:
    """返回错误类别对应的 ErrCode 字符串值；未知类别抛 ValueError。"""
    normalized = DriverErrorKind(kind)
    return ENGINE_ERR_CODE_BY_KIND.get(normalized, DEFAULT_ENGINE_ERR_CODE)


class DriverError(Exception):
    """浏览器驱动统一异常：类别 + 人类可读信息 + 修正提示。"""

    def __init__(
        self,
        kind: str | DriverErrorKind,
        message: str,
        hint: str | None = None,
        *,
        backend: str | None = None,
        cause: BaseException | None = None,
    ) -> None:
        self.kind = DriverErrorKind(kind)
        self.message = str(message)
        self.hint = hint
        self.backend = backend
        self.cause = cause
        super().__init__(self.message)

    def __str__(self) -> str:
        text = f"[{self.kind.value}] {self.message}"
        if self.backend:
            text = f"{text}（后端: {self.backend}）"
        if self.hint:
            text = f"{text}；提示: {self.hint}"
        return text

    def to_engine_error(self) -> TaskError:
        """映射成引擎稳定错误码：launch → BROWSER_LAUNCH_FAILED，其余 → INTERNAL_ERROR。"""
        from libs.kunkun_engine.errors import ErrCode, TaskError

        return TaskError.from_code(
            ErrCode(engine_err_code_name(self.kind)),
            self.message,
            hint=self.hint,
        )

    @classmethod
    def launch(
        cls,
        message: str,
        hint: str | None = None,
        *,
        backend: str | None = None,
        cause: BaseException | None = None,
    ) -> DriverError:
        """构造启动阶段错误。"""
        return cls(
            DriverErrorKind.LAUNCH,
            message,
            hint,
            backend=backend,
            cause=cause,
        )

    @classmethod
    def navigate(
        cls,
        message: str,
        hint: str | None = None,
        *,
        backend: str | None = None,
        cause: BaseException | None = None,
    ) -> DriverError:
        """构造导航阶段错误。"""
        return cls(
            DriverErrorKind.NAVIGATE,
            message,
            hint,
            backend=backend,
            cause=cause,
        )

    @classmethod
    def evaluate(
        cls,
        message: str,
        hint: str | None = None,
        *,
        backend: str | None = None,
        cause: BaseException | None = None,
    ) -> DriverError:
        """构造脚本执行阶段错误。"""
        return cls(
            DriverErrorKind.EVALUATE,
            message,
            hint,
            backend=backend,
            cause=cause,
        )

    @classmethod
    def screenshot(
        cls,
        message: str,
        hint: str | None = None,
        *,
        backend: str | None = None,
        cause: BaseException | None = None,
    ) -> DriverError:
        """构造截图阶段错误。"""
        return cls(
            DriverErrorKind.SCREENSHOT,
            message,
            hint,
            backend=backend,
            cause=cause,
        )

    @classmethod
    def unsupported(
        cls,
        message: str,
        hint: str | None = None,
        *,
        backend: str | None = None,
    ) -> DriverError:
        """构造能力不支持错误（例如 nodriver 下的 page.pause，见计划书 §4.6）。"""
        return cls(
            DriverErrorKind.UNSUPPORTED,
            message,
            hint,
            backend=backend,
        )
